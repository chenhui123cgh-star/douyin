"""自动养号调度器。

一个账号一个循环：按配置决定「重新点推荐/重新搜索」的节奏，看完一条再下滑，
中途按概率点赞、收藏、看评论、进主页，累积到一定条数休息一段时间，直到达到
刷视频数量上限或被用户停止。

行为来源（挖客云「自动养号引流」）在 :mod:`dyops.nurture_browser` 的模块注释里
列出了页面链路；参数默认值来自「养号配置」弹窗，见 :mod:`dyops.nurture_store`。

与参考实现的差异（有意为之，会在分析报告里写明）：
- 参考实现的矩阵模式给每个账号开独立私信专窗并行养号；这里用无头 Edge 的独立
  context，**串行**跑多个账号，避免同时开多个浏览器进程把机器拖死。
  「同一账号勿与自动回复同时开」的互斥提示保留。
"""

from __future__ import annotations

import random
from typing import Dict, List

from .account_quota import (
    DEFAULT_NURTURE_WINDOW,
    NURTURE_RUN,
    describe_release,
    describe_wait,
    seconds_until,
    window_from_config,
)
from .models import SessionStatus
from .nurture_store import parse_nurture_keywords
from .private_message_runtime import MessageCancelled, PauseControl

# 连续几次「进到直播间又出不来」就进入「休息 + 换源」流程。给 3 次：第一次是
# 偶发（推荐流偶尔推直播，正常看完就能继续），连三次都拿不到播放页说明当下的
# 流量确实全是直播，继续原地耗只是空转 —— 但这时**不能结束任务**：先休息一段
# 时间再重取内容源，抖音的推荐流是随时间变化的。
LIVE_LEAVE_LIMIT = 3

# 「休息 + 换源」最多重试几轮。超过之后才跳过这个账号（state=live_skipped，
# 不是 failed —— 一个视频都没看成不代表程序坏了，任务继续跑下一个账号）。
LIVE_REBLOCK_LIMIT = 6

# 一次「取内容源」最多试几个关键词。一个关键词打不开（搜索页超时、被风控、
# 结果为空）不代表整轮没戏，换下一个关键词接着来；全都不行再退回推荐页。
KEYWORD_OPEN_TRIES = 3

# 连续换了几次内容源还没看到一条**新**视频，就判定本轮真的走不动了。
# 这不是「关键词刷完」的判据：只要换源之后还能刷到新视频，计数会清零，
# 关键词刷完了就一路换下去，直到达到刷视频数量上限。
REOPEN_LIMIT = 6


class NurtureRunner:
    def __init__(
        self, database, credentials, transport, pause=None, rng=None, ticket_check=None,
    ) -> None:
        self.database = database
        self.credentials = credentials
        self.transport = transport
        self.pause = pause or PauseControl()
        self.rng = rng or random.Random()
        self.ticket_check = ticket_check

    # ------------------------------------------------------------------ 主循环

    def run(self, jobs: List[Dict[str, object]], stop_event, progress) -> Dict[str, object]:
        summary = {
            "accounts": 0, "videos": 0, "likes": 0, "skipped": 0,
            "live_skipped": 0, "state": "completed",
        }
        failed = 0
        done = 0
        try:
            with self.transport:
                for index, job in enumerate(jobs, start=1):
                    if stop_event.is_set():
                        break
                    self.pause.checkpoint(stop_event)
                    self._check_ticket()
                    # 多账号串行时，日志里要能一眼看出「现在轮到谁」——
                    # 否则第一个账号配成无限刷，用户会以为只有它在养。
                    progress("当前使用账号：{}（本轮第 {}/{} 个）".format(
                        job.get("account_name") or job.get("account_id"), index, len(jobs),
                    ))
                    stats = self._run_account(job, stop_event, progress)
                    state = stats.get("state")
                    summary["accounts"] += 1
                    summary["videos"] += stats.get("videos", 0)
                    summary["likes"] += stats.get("likes", 0)
                    if state == "skipped":
                        summary["skipped"] += 1
                    elif state == "live_skipped":
                        summary["live_skipped"] += 1
                    elif state == "failed":
                        failed += 1
                    elif state == "completed":
                        done += 1
                    elif state == "stopped":
                        summary["state"] = "stopped"
                        return summary
        except MessageCancelled as error:
            progress("养号已停止：{}".format(error))
            summary["state"] = "stopped"
            return summary
        if failed:
            summary["state"] = "partial" if done else "failed"
        elif done:
            summary["state"] = "completed"
        elif summary["live_skipped"]:
            summary["state"] = "live_skipped"
        elif summary["skipped"]:
            summary["state"] = "skipped"
        return summary

    # ------------------------------------------------------------------ 单账号

    def _run_account(self, job: Dict[str, object], stop_event, progress) -> Dict[str, object]:
        account_id = str(job.get("account_id") or "")
        account_name = str(job.get("account_name") or account_id)
        config = dict(job.get("config") or {})
        mode = str(config.get("mode") or "recommend")
        keywords = parse_nurture_keywords(config.get("keywords"))
        counters = {
            "videos": 0, "likes": 0, "collects": 0, "comments": 0,
            "profiles": 0, "live_skipped": 0, "live_streak": 0, "live_block": 0,
            "live_leave_ok": 0, "live_leave_fail": 0, "repeat_same": 0, "repeat_reopen": 0,
            "reopen_streak": 0,
        }
        # 本轮打不开的关键词：记下来，后面取内容源就别再一个个等超时了
        dead_keywords: set = set()

        account = self.database.get_account(account_id)
        if not account:
            progress("[{}] 账号已删除，跳过".format(account_name))
            return dict(counters, state="failed")
        if account.session_status != SessionStatus.VALID.value:
            progress("[{}] 会话状态不是有效，请先在账号管理校验后再养号".format(account_name))
            return dict(counters, state="failed")
        try:
            storage = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            progress("[{}] 账号会话解密失败，跳过".format(account_name))
            return dict(counters, state="failed")

        # 账号级频率配额：每次「启动一次养号」算一次动作，跨任务累计。
        # 超限就跳过这个账号（不排队：养号本来是一次长动作，等一轮窗口没意义）。
        if not self._reserve_quota(account_id, account_name, config, progress):
            return dict(counters, state="skipped")

        try:
            session = self.transport.ensure_session(
                account, storage, stop_event, self.pause, progress
            )
        except MessageCancelled:
            raise
        except Exception as error:  # noqa: BLE001 - 单账号失败不能拖垮整条通道
            # ensure_session 里除了 goto 之外都没有兜底（_new_context / new_page /
            # add_init_script / context.cookies 页面一关就抛）。以前它在 try 之外，
            # 一次 Playwright 报错就冲出 _run_account，让整条通道的 bucket 一起判
            # failed：该通道剩余账号一个都不跑、没有 nurture_runs 记录、界面只留
            # 一句「通道异常」。
            detail = (
                str(error).splitlines()[0][:160] if str(error) else error.__class__.__name__
            )
            progress("[{}] 打开浏览器失败：{}".format(account_name, detail))
            self._log(account_id, account_name, "error", detail)
            return dict(counters, state="failed")
        if not session.get("ok"):
            progress("[{}] {}".format(account_name, session.get("error") or "登录态不可用"))
            self._log(account_id, account_name, "error", str(session.get("error") or ""))
            return dict(counters, state="failed")

        if mode == "keyword" and not keywords:
            progress("[{}] 关键词养号但关键词为空，按推荐页养号继续".format(account_name))
            mode = "recommend"

        run_id = self.database.start_nurture_run(
            account_id, account_name, mode, "\n".join(keywords),
        )
        self._log(account_id, account_name, "start", _mode_label(mode))
        progress("[{}] 开始养号（{}）".format(account_name, _mode_label(mode)))

        video_limit = int(config.get("video_limit") or 0)
        reseed_every = max(1, int(config.get("reseed_every") or 20))
        rest_every = int(config.get("rest_every") or 0)
        watch_min = int(config.get("watch_seconds_min") or 5)
        watch_max = max(watch_min, int(config.get("watch_seconds_max") or 20))
        keyword_cursor = 0
        need_source = True
        last_signature = ""
        reason = "正常结束"
        state = "completed"

        try:
            while not stop_event.is_set():
                self.pause.checkpoint(stop_event)
                self._check_ticket()
                # 循环头 600ms 喘息（参考实现的节奏），避免连续动作过于机械。
                self.pause.wait(0.6, stop_event)
                if video_limit and counters["videos"] >= video_limit:
                    reason = "达到刷视频数量上限 {}".format(video_limit)
                    break

                # 每一轮先看页面是不是被验证码拦住了（之前只在启动时查，运行中弹了不知道）
                if hasattr(self.transport, "challenge_present") and self.transport.challenge_present(account_id):
                    progress("[{}] 检测到验证码，正在处理（自动滑块 → 必要时转人工接管）…".format(account_name))
                    self._log(account_id, account_name, "error", "检测到验证码，正在处理")
                    if not self.transport.resolve_challenge_now(account_id, stop_event, self.pause, progress):
                        reason, state = "验证码未通过，本轮结束", "failed"
                        self._log(account_id, account_name, "error", reason)
                        progress("[{}] 验证未通过，养号结束".format(account_name))
                        break
                    progress("[{}] 验证处理完成，继续养号".format(account_name))

                # 首次一定取一次内容源；之后只在「每刷 reseed_every 条」的节点重取。
                # 原来写的是 videos % reseed_every == 0，videos 为 0 时恒真 ——
                # 开头一旦落进直播间，每轮都重新打开首页，一步也走不出去。
                reseed_due = bool(counters["videos"]) and counters["videos"] % reseed_every == 0
                if need_source or reseed_due:
                    opened = self._open_source(
                        account_id, account_name, mode, keywords, keyword_cursor, stop_event, progress,
                        dead_keywords,
                    )
                    if not opened.get("ok"):
                        error = str(opened.get("error") or "打开内容源失败")
                        progress("[{}] {}，养号结束".format(account_name, error))
                        self._log(account_id, account_name, "error", error)
                        reason, state = error, "failed"
                        break
                    keyword_cursor = int(opened.get("cursor", keyword_cursor))
                    counters["page_empty"] = 0
                    counters["switch_fail"] = 0
                    need_source = False

                if self.transport.live_current(account_id):
                    counters["live_skipped"] += 1
                    counters["live_streak"] = counters.get("live_streak", 0) + 1
                    streak = counters["live_streak"]
                    marker = ""
                    if hasattr(self.transport, "live_reason"):
                        marker = str(self.transport.live_reason(account_id) or "")[:120]
                    self._log(account_id, account_name, "skip", "跳过直播", detail=marker)
                    if streak > LIVE_LEAVE_LIMIT:
                        counters["live_block"] = int(counters.get("live_block") or 0) + 1
                        blocks = counters["live_block"]
                        leave_fail = int(counters.get("live_leave_fail") or 0)
                        if blocks <= LIVE_REBLOCK_LIMIT:
                            # 不结束任务：休息一会儿再重取内容源。抖音推荐流
                            # 随时间变化，刚才全是直播不代表一直全是；硬停在
                            # 直播间只会让用户看到「任务莫名结束」。
                            reason = "连续 {} 次进到直播间，休息后重取内容源（{}/{}）".format(
                                streak, blocks, LIVE_REBLOCK_LIMIT,
                            )
                            self._log(account_id, account_name, "skip", reason,
                                      detail="block:{}".format(blocks))
                            progress("[{}] {}，先休息再继续".format(account_name, reason))
                            counters["live_streak"] = 0
                            self._wait_with_ticket(self.rng.uniform(60, 120), stop_event)
                            opened = self._open_source(
                                account_id, account_name, mode, keywords, keyword_cursor,
                                stop_event, progress, dead_keywords,
                            )
                            if not opened.get("ok"):
                                progress("[{}] 重取内容源失败（{}），稍后重试".format(
                                    account_name, opened.get("error") or "未知原因"))
                            keyword_cursor = int(opened.get("cursor", keyword_cursor))
                            continue
                        # 多轮休息 + 换源仍全是直播：跳过这个账号、继续下一个，
                        # 不能把整轮标成 failed（一个视频都没看成不代表程序坏了）。
                        reason = "连续 {} 次进到直播间，{} 轮休息换源后仍拿不到播放页".format(
                            streak, LIVE_REBLOCK_LIMIT)
                        if leave_fail:
                            reason += "（离开直播间失败 {} 次）".format(leave_fail)
                        state = "live_skipped"
                        self._log(account_id, account_name, "skip", reason)
                        progress("[{}] {}，本账号本轮跳过（任务继续）".format(account_name, reason))
                        break
                    progress("[{}] 当前是直播，离开直播间（第 {}/{} 次）".format(
                        account_name, streak, LIVE_LEAVE_LIMIT))
                    # 直播间里滚轮/方向键都不生效，原地重试只会每 7~8 秒刷一行
                    # 「跳过直播」，必须换页面出去（详见 leave_live）。
                    if self._leave_live(account_id, account_name, stop_event, progress):
                        counters["live_leave_ok"] = int(counters.get("live_leave_ok") or 0) + 1
                    else:
                        counters["live_leave_fail"] = int(counters.get("live_leave_fail") or 0) + 1
                    # 直播挡在两条视频中间时，离开后本来就会回到同一条视频 ——
                    # 那是直播造成的回滑，不是页面卡住，不算进「连续换源」次数。
                    counters["repeat_same"] = 0
                    counters["repeat_reopen"] = 0
                    continue

                # 先确认画面上真的有在播的视频；没有就别谎报「看了一条」
                if hasattr(self.transport, "has_playable_video") and not self.transport.has_playable_video(account_id):
                    counters["page_empty"] = counters.get("page_empty", 0) + 1
                    counters["reopen_streak"] = int(counters.get("reopen_streak") or 0) + 1
                    self._log(account_id, account_name, "skip", "页面没有在播放的视频，重新取内容源")
                    progress("[{}] 当前页面没有在播放的视频（不是作品播放页），重新取内容源".format(account_name))
                    if counters["reopen_streak"] > REOPEN_LIMIT:
                        reason = "连续 {} 次换内容源都拿不到可播放的作品页".format(REOPEN_LIMIT)
                        state = "failed"
                        self._log(account_id, account_name, "error", reason)
                        break
                    opened = self._open_source(
                        account_id, account_name, mode, keywords, keyword_cursor, stop_event, progress,
                        dead_keywords,
                    )
                    if not opened.get("ok"):
                        reason, state = str(opened.get("error") or "打开内容源失败"), "failed"
                        break
                    keyword_cursor = int(opened.get("cursor", keyword_cursor))
                    counters["page_empty"] = 0
                    continue
                counters["page_empty"] = 0
                # 同一条视频不能重复计数。实测：直播挡在两条视频中间时，后退
                # 离开直播会回到**同一条**视频上，再前进又撞进直播 —— 来回几次
                # 就把一条算成十条（日志里连着 9 条同样的文案）。
                signature = str(
                    getattr(self.transport, "video_signature", lambda _a: "")(account_id) or ""
                )
                if signature and signature == last_signature:
                    counters["repeat_same"] = int(counters.get("repeat_same") or 0) + 1
                    self._log(account_id, account_name, "skip", "还是同一条，不重复计数",
                              detail=signature)
                    if counters["repeat_same"] >= 2:
                        counters["repeat_same"] = 0
                        counters["repeat_reopen"] = int(counters.get("repeat_reopen") or 0) + 1
                        if counters["repeat_reopen"] >= 3:
                            # 连续三次都滑不动：再耗下去就是空转，收尾
                            reason = "连续 3 次换内容源都回到同一条视频，本轮结束"
                            state = "failed"
                            self._log(account_id, account_name, "error", reason)
                            progress("[{}] {}，养号结束".format(account_name, reason))
                            break
                        progress("[{}] 连续两次滑回同一条视频，重新取内容源（第 {}/3 次）".format(
                            account_name, counters["repeat_reopen"]))
                        opened = self._open_source(
                            account_id, account_name, mode, keywords, keyword_cursor,
                            stop_event, progress, dead_keywords,
                        )
                        if not opened.get("ok"):
                            reason, state = str(opened.get("error") or "打开内容源失败"), "failed"
                            break
                        keyword_cursor = int(opened.get("cursor", keyword_cursor))
                    else:
                        progress("[{}] 还是上一条视频（不算新的一条），往下滑一条".format(account_name))
                        self.transport.next_video(account_id, stop_event, self.pause)
                    continue
                counters["repeat_same"] = 0
                # 「连续」是字面意思：只要成功看到一条新视频，之前的卡顿次数就清零。
                # 原来这个计数只加不减，一轮里三次零星卡顿会累加成「连续 3 次」，
                # 整轮养号被误判失败（真机：18 条视频、12 分钟，只因三次零星回滑就结束）。
                counters["repeat_reopen"] = 0
                last_signature = signature
                if signature:
                    counters["videos"] += 1
                    counters["unsigned_streak"] = 0
                else:
                    # 推荐流把 id/src/文案都藏起来时签名是空串：无法判断是不是新的
                    # 一条，以前照样 +1，同一条会被反复累加（实测日志里连着 9 条同样
                    # 的文案）。这里不写库，但必须留一条退出路径 —— 循环靠 videos
                    # 收口，连续取不到身份时 videos 永远不增加，不结束就是死循环。
                    counters["unsigned_streak"] = int(counters.get("unsigned_streak") or 0) + 1
                    if not counters.get("unsigned_warned"):
                        counters["unsigned_warned"] = 1
                        progress(
                            "[{}] 当前页面取不到视频身份，无法判断是否为新视频，条数会偏少".format(
                                account_name
                            )
                        )
                    if counters["unsigned_streak"] >= 5:
                        reason = "连续 5 条都取不到视频身份（页面可能没渲染出作品），本轮结束"
                        state = "failed"
                        self._log(account_id, account_name, "error", reason)
                        progress("[{}] {}，养号结束".format(account_name, reason))
                        break
                counters["live_streak"] = 0
                counters["reopen_streak"] = 0
                watch_seconds = self.rng.uniform(watch_min, watch_max)
                video_id = signature
                desc = self.transport.current_video_desc(account_id)
                self._check_ticket()
                skip_reason = self._filter_skip_reason(account_id, config, desc)
                if skip_reason:
                    # 低于点赞/评论阈值，或作者昵称命中跳过词：不看不互动，直接下一条。
                    self._log(account_id, account_name, "skip", skip_reason, detail=video_id)
                    progress("[{}] {}，跳过这条".format(account_name, skip_reason))
                else:
                    progress("[{}] 观看第 {} 条 {:.0f} 秒{}".format(
                        account_name, counters["videos"], watch_seconds,
                        "（{}）".format(desc[:24]) if desc else "",
                    ))
                    self.transport.watch(account_id, watch_seconds, stop_event, self.pause)
                    self._log(account_id, account_name, "video", "观看 {:.0f}s".format(watch_seconds),
                              detail="{}|{}".format(video_id, desc))

                    # 看完再确认一次：停留期间滑到直播就跳过，不再做互动动作。
                    # 这里不自己按方向键/滚轮（直播间里滑不动），统一交给下一轮
                    # 循环头的 live 分支处理，避免同一场景两套退出逻辑。
                    if self.transport.live_current(account_id):
                        self._log(account_id, account_name, "skip", "观看后确认是直播，跳过互动")
                        progress("[{}] 这条其实是直播，跳过互动".format(account_name))
                        continue

                    self._maybe_actions(account_id, account_name, config, counters, stop_event, progress)

                # 切下一条：切不动就重新取内容源，别把同一条重复算成两条
                if not self.transport.next_video(account_id, stop_event, self.pause):
                    counters["switch_fail"] = counters.get("switch_fail", 0) + 1
                    counters["reopen_streak"] = int(counters.get("reopen_streak") or 0) + 1
                    self._log(account_id, account_name, "skip", "没能切到下一条，重新取内容源")
                    progress("[{}] 没能切到下一条（这个关键词的作品刷完了），重新取内容源".format(account_name))
                    if counters["reopen_streak"] > REOPEN_LIMIT:
                        reason, state = "连续 {} 次切不到下一条".format(REOPEN_LIMIT), "failed"
                        self._log(account_id, account_name, "error", reason)
                        break
                    opened = self._open_source(
                        account_id, account_name, mode, keywords, keyword_cursor, stop_event, progress,
                        dead_keywords,
                    )
                    if not opened.get("ok"):
                        reason, state = str(opened.get("error") or "打开内容源失败"), "failed"
                        break
                    keyword_cursor = int(opened.get("cursor", keyword_cursor))
                    counters["switch_fail"] = 0
                    continue
                counters["switch_fail"] = 0

                if rest_every and counters["videos"] and counters["videos"] % rest_every == 0:
                    minutes = self.rng.uniform(
                        int(config.get("rest_minutes_min") or 10),
                        max(int(config.get("rest_minutes_min") or 10), int(config.get("rest_minutes_max") or 20)),
                    )
                    progress("[{}] 已刷 {} 条，休息 {:.0f} 分钟".format(
                        account_name, counters["videos"], minutes))
                    self._log(account_id, account_name, "rest", "休息 {:.0f} 分钟".format(minutes))
                    self._wait_with_ticket(minutes * 60, stop_event)
                else:
                    # 每条之间 0.8~1.8 秒随机停顿（参考实现同款抖动）
                    self.pause.wait(self.rng.uniform(0.8, 1.8), stop_event)
        except MessageCancelled as error:
            state, reason = "stopped", str(error)
            progress("[{}] 养号停止：{}".format(account_name, error))
        except Exception as error:  # noqa: BLE001 - 单账号异常不影响其它账号
            detail = str(error).splitlines()[0][:200] if str(error) else error.__class__.__name__
            state, reason = "failed", detail
            progress("[{}] 养号异常：{}".format(account_name, detail))
            self._log(account_id, account_name, "error", detail)
        finally:
            # 账号跑完就释放它的浏览器上下文：以前只有「登录失效」那条路径会调
            # close_account，一条通道串行 N 个账号就会留 N 个仍在解码视频的 headless
            # context，多通道时按「通道数 × 账号数」叠加，把机器拖慢、goto/页面操作
            # 更容易超时。close_account 会把 storage_state 存进 saved_states，
            # 不影响收尾时 _persist_transport_states 写回登录态。
            close = getattr(self.transport, "close_account", None)
            if callable(close):
                try:
                    close(account_id)
                except Exception:  # noqa: BLE001 - 关不掉也不能影响写库与日志
                    pass
            try:
                self.database.finish_nurture_run(run_id, state, reason, counters)
            except Exception:
                pass
            self._log(account_id, account_name, "stop", reason)
            progress("[{}] 养号结束：{} 条视频，点赞 {}，收藏 {}，评论 {}，主页 {}（{}）".format(
                account_name, counters["videos"], counters["likes"], counters["collects"],
                counters["comments"], counters["profiles"], reason,
            ))
        return dict(counters, state=state)

    # ------------------------------------------------------------------ 细节

    def _check_ticket(self) -> None:
        if self.ticket_check is None:
            return
        error = self.ticket_check()
        if error:
            raise MessageCancelled(error)

    def _wait_with_ticket(self, seconds: float, stop_event) -> None:
        """分段等待并续期票据。

        养号里的「撞直播休息 1-2 分钟」「刷够 N 条休息 10-20 分钟」都是长等待，
        只在检查点验票据会把票据整段等过期，任务被迫停止。这里每 15 秒续一次。
        """
        remaining = float(seconds)
        while remaining > 0:
            step = min(remaining, 15.0)
            self.pause.wait(step, stop_event)
            remaining -= step
            if stop_event.is_set():
                return
            self._check_ticket()

    def _reserve_quota(self, account_id, account_name, config, progress) -> bool:
        """占一个「养号一次」的配额位；返回 False 表示本次跳过。

        与视频采集一致：超限直接跳过，不排队 —— 养号一次十几分钟起，「等窗口」
        不如换账号或换时间。配额表读写异常时不阻断（只留痕），否则一次偶发
        数据库错误就会让养号彻底动不了。
        """
        maximum, minutes = window_from_config(config, DEFAULT_NURTURE_WINDOW)
        if maximum <= 0 or minutes <= 0:
            return True
        try:
            available_at = self.database.reserve_account_usage(
                account_id, NURTURE_RUN, maximum, minutes,
            )
        except Exception as error:  # noqa: BLE001 - 偶发 DB 异常不阻断任务
            detail = str(error).splitlines()[0][:120] if str(error) else error.__class__.__name__
            progress("[{}] 频率配额检查失败（{}），本次不限额继续".format(account_name, detail))
            self._log(account_id, account_name, "error", "频率配额检查失败：{}".format(detail))
            return True
        if not available_at:
            return True
        message = "该账号 {} 分钟内已养号 {} 次，本次跳过（{} 后可继续）".format(
            minutes, maximum,
            describe_release(available_at) or describe_wait(seconds_until(available_at)),
        )
        progress("[{}] {}".format(account_name, message))
        self._log(account_id, account_name, "skip", message)
        return False

    def _open_source(self, account_id, account_name, mode, keywords, cursor, stop_event, progress,
                     dead=None):
        """取一个内容源，返回的 `cursor` 是下一轮该用的关键词下标。

        关键词养号的搜索结果不是无限的：一个关键词能刷到的作品刷完之后
        `next_video` 就切不动了，这时候要换下一个关键词接着刷；所有关键词都
        打不开才退回推荐页（推荐流是无限的，养号可以一直刷到数量上限）。
        「这个关键词刷完了」不是失败，不能整轮直接结束 —— 之前就是这么判的，
        实测 160 条之后一次搜索页没加载出来，整轮 73 分钟白跑。

        `dead` 是本轮已经打不开的关键词集合，调用方持有；命中的关键词不再重试，
        否则每重取一次内容源都要白等一整套 goto 超时。
        """
        if mode == "keyword" and keywords:
            dead = dead if dead is not None else set()
            order = [(cursor + i) % len(keywords) for i in range(len(keywords))]
            order = [index for index in order if keywords[index] not in dead][:KEYWORD_OPEN_TRIES]
            errors: List[str] = []
            next_cursor = cursor
            for step, index in enumerate(order):
                keyword = keywords[index]
                next_cursor = (index + 1) % len(keywords)
                result = self.transport.search_and_open_first(
                    account_id, keyword, stop_event, self.pause, progress,
                )
                if result.get("ok"):
                    progress("[{}] 关键词「{}」已打开作品".format(account_name, keyword))
                    return dict(result, cursor=next_cursor)
                if result.get("need_human"):
                    # 要人工过验证：换关键词也没用，直接交给调用方提示
                    return dict(result, cursor=next_cursor)
                detail = str(result.get("error") or "搜索失败")
                errors.append("「{}」{}".format(keyword, detail))
                dead.add(keyword)
                progress("[{}] 关键词「{}」没打开（{}），换下一个关键词".format(
                    account_name, keyword, detail))
                if step + 1 < len(order):
                    self.pause.wait(self.rng.uniform(1.5, 3.0), stop_event)
            self._log(
                account_id, account_name, "skip", "关键词都没打开，改刷推荐页",
                detail="; ".join(errors)[:300],
            )
            progress("[{}] 关键词都打不开，改刷推荐页（养号继续）".format(account_name))
            result = self.transport.open_recommend(account_id, stop_event, self.pause, progress)
            if result.get("ok"):
                progress("[{}] 已回到推荐页".format(account_name))
            return dict(result, cursor=next_cursor, fallback="recommend")
        result = self.transport.open_recommend(account_id, stop_event, self.pause, progress)
        if result.get("ok"):
            progress("[{}] 已回到推荐页".format(account_name))
        return result

    def _leave_live(self, account_id, account_name, stop_event, progress) -> bool:
        """让 transport 离开直播间，返回是否真的离开了。

        浏览器层有 leave_live（点关闭 → 导航回推荐页 → 复查是否还在直播）；
        老 transport 只有 skip_live 时退回到它，保证测试替身和旧实现不炸。
        """
        leave = getattr(self.transport, "leave_live", None)
        try:
            if leave is not None:
                return bool(leave(account_id, stop_event, self.pause, progress))
            return bool(self.transport.skip_live(account_id, stop_event, self.pause))
        except MessageCancelled:
            raise
        except Exception as error:  # noqa: BLE001 - 离开失败要计数，不能中断整轮
            detail = str(error).splitlines()[0][:160] if str(error) else error.__class__.__name__
            self._log(account_id, account_name, "error", "离开直播间失败：{}".format(detail))
            progress("[{}] 离开直播间出错：{}".format(account_name, detail))
            return False

    def _filter_skip_reason(self, account_id, config, desc: str = "") -> str:
        """按配置判断当前这条要不要整体跳过；返回原因，空串表示放行。

        - 作者昵称含 ``skip_nicknames`` 任一关键词 → 跳过；
        - 作品描述/话题含 ``skip_topics`` 任一关键词 → 跳过；
        - 点赞数 / 评论数已知且低于阈值 → 跳过；取不到数字（-1）一律放行，
          免得页面改版读不到数就把所有视频误杀。
        """
        nicknames = parse_nurture_keywords(config.get("skip_nicknames"))
        stats = {}
        if hasattr(self.transport, "current_video_stats"):
            stats = self.transport.current_video_stats(account_id) or {}
        author = str(stats.get("author") or "")
        for keyword in nicknames:
            if keyword and keyword in author:
                return "作者昵称含「{}」".format(keyword)
        for keyword in parse_nurture_keywords(config.get("skip_topics")):
            if keyword and desc and keyword in desc:
                return "话题/文案含「{}」".format(keyword)
        min_like = int(config.get("min_like_count") or 0)
        min_comment = int(config.get("min_comment_count") or 0)
        like = int(stats.get("like", -1))
        comment = int(stats.get("comment", -1))
        if min_like > 0 and 0 <= like < min_like:
            return "点赞 {} 低于 {}".format(like, min_like)
        if min_comment > 0 and 0 <= comment < min_comment:
            return "评论 {} 低于 {}".format(comment, min_comment)
        return ""

    def _maybe_actions(self, account_id, account_name, config, counters, stop_event, progress) -> None:
        """按概率抽签出本条的互动动作，然后打乱顺序执行（参考实现同款）。"""
        self.pause.checkpoint(stop_event)
        if hasattr(self.transport, "challenge_present") and self.transport.challenge_present(account_id):
            progress("[{}] 互动前检测到验证码，先处理验证".format(account_name))
            self._log(account_id, account_name, "error", "互动前检测到验证码")
            if not self.transport.resolve_challenge_now(account_id, stop_event, self.pause, progress):
                raise MessageCancelled("验证码未通过，暂停养号")
        planned: List[str] = []
        if self.rng.random() * 100 < int(config.get("comment_chance") or 0):
            planned.append("comment")
        if self.rng.random() * 100 < int(config.get("like_chance") or 0):
            planned.append("like")
        if self.rng.random() * 100 < int(config.get("collect_chance") or 0):
            planned.append("collect")
        if self.rng.random() * 100 < int(config.get("profile_chance") or 0):
            planned.append("profile")
        if not planned:
            return
        # 点赞/收藏会互相随机（模拟人），但「看评论」「进主页」放最后：
        # 它们会把页面带离播放器，先做会让后面的点赞/收藏找不到按钮。
        front = [action for action in planned if action in ("like", "collect")]
        back = [action for action in planned if action in ("comment", "profile")]
        self.rng.shuffle(front)
        order = {"comment": 0, "profile": 1}
        back.sort(key=lambda action: order.get(action, 9))
        planned = front + back
        for action in planned:
            self.pause.checkpoint(stop_event)
            self._check_ticket()
            if action == "comment":
                scrolls = self.rng.randint(
                    int(config.get("comment_scroll_min") or 1),
                    max(int(config.get("comment_scroll_min") or 1), int(config.get("comment_scroll_max") or 4)),
                )
                done = self.transport.open_comments(account_id, scrolls, stop_event, self.pause)
                if done:
                    counters["comments"] += 1
                    self._log(account_id, account_name, "comment", "看评论 {} 屏".format(done))
                    progress("[{}] 看评论区 {} 屏".format(account_name, done))
                else:
                    self._log(account_id, account_name, "skip", "评论区没打开")
                    progress("[{}] 评论区没打开（没找到评论容器），已跳过".format(account_name))
            elif action == "like":
                if self.transport.like(account_id):
                    counters["likes"] += 1
                    self._log(account_id, account_name, "like", "点赞")
                    progress("[{}] 点赞".format(account_name))
                else:
                    self._log(account_id, account_name, "skip", "点赞未生效（按钮状态没变化）")
                    progress("[{}] 点赞未生效：按钮状态没变化，已跳过".format(account_name))
            elif action == "collect":
                if self.transport.collect(account_id):
                    counters["collects"] += 1
                    self._log(account_id, account_name, "collect", "收藏")
                    progress("[{}] 收藏".format(account_name))
                else:
                    self._log(account_id, account_name, "skip", "收藏未生效（按钮状态没变化）")
                    progress("[{}] 收藏未生效：按钮状态没变化，已跳过".format(account_name))
            elif action == "profile":
                profile_scrolls = self.rng.randint(
                    int(config.get("profile_scroll_min") or 1),
                    max(int(config.get("profile_scroll_min") or 1), int(config.get("profile_scroll_max") or 4)),
                )
                stay = self.rng.uniform(
                    int(config.get("profile_stay_min") or 2),
                    max(int(config.get("profile_stay_min") or 2), int(config.get("profile_stay_max") or 6)),
                )
                if self.transport.visit_profile(account_id, profile_scrolls, stay, stop_event, self.pause):
                    counters["profiles"] += 1
                    self._log(account_id, account_name, "profile", "进主页 {:.0f}s".format(stay))
                    progress("[{}] 进主页停留 {:.0f} 秒".format(account_name, stay))
                else:
                    self._log(account_id, account_name, "skip", "没能进入作者主页")
                    progress("[{}] 没能进入作者主页，已跳过".format(account_name))

    def _log(self, account_id: str, account_name: str, kind: str, message: str, detail: str = "") -> None:
        try:
            self.database.append_nurture_event(account_id, account_name, kind, message, detail)
            limit = int(self.database.get_setting("log_retain_limit", "2000") or 2000)
            if self.database.count_nurture_events() >= limit:
                self.database.trim_nurture_history(limit)
        except Exception:
            pass


def _mode_label(mode: str) -> str:
    return "关键词养号" if mode == "keyword" else "推荐页养号"


def build_jobs(database, account_ids) -> List[Dict[str, object]]:
    jobs: List[Dict[str, object]] = []
    for account_id in account_ids:
        account = database.get_account(account_id)
        if not account:
            continue
        jobs.append(
            {
                "account_id": account.id,
                "account_name": account.nickname or account.id,
                "config": database.get_nurture_config(account.id),
            }
        )
    return jobs
