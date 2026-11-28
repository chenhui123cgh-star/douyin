"""自动回复（私信监控回复）调度器。

设计对齐项目既有的私信任务链路：数据库（:mod:`dyops.auto_reply_store`）＋
浏览器传输（:mod:`dyops.auto_reply_browser`）＋这里的编排，三者互不跨线程传递
Qt 对象；``progress`` 回调只负责把一行日志交回界面线程。

参考实现（挖客云「自动回复」）的行为在这里逐条落地：

- 一个监控周期 = 依次检查每个勾选账号（账号之间等 ``interval_seconds`` 秒）；
- 每个账号只做一遍「扫会话列表 → 逐条判定 → 回复」，然后进入下一个账号；
- 判定顺序：未勾选 → 摘要像自己的话术 → 关键词不命中 → 本轮达单会话上限 →
  指纹没变（没有新消息）→ 系统会话；全部通过才回复；
- 「第一次扫出的用户不回复」按会话粒度落库：第一次见到的会话只记指纹不回，
  之后指纹变化（对方发了新内容）才回；账号从没扫过时，第一轮整体作为基线；
- 回复内容从所选模板的**有效行**里随机取（同一账号不连续重复同一行）；
- 开「发送卡片」时先发话术、等 ``card_delay_seconds`` 秒再发「标题 链接」两条；
- 验证码 / 掉登录只停当前账号并登记事件，其它账号继续；停止与暂停随时生效。
"""

from __future__ import annotations

import random
import time
from typing import Dict, List

from .auto_reply_store import (
    REPLY_STATE_FAILED,
    REPLY_STATE_HALTED,
    REPLY_STATE_SENT,
    REPLY_STATE_SKIPPED,
    REPLY_STATE_UNKNOWN,
    parse_keyword_lines,
)
from .auto_reply_browser import snippet_looks_like_own_text
from .models import SessionStatus
from .peer_directory import (
    NicknameCache,
    build_directory,
    cookies_header,
    is_group_conversation_id,
)
from .private_message_runtime import MESSAGE_LIMIT, MessageCancelled, PauseControl
from .sensitive_words import strip_zero_width


SYSTEM_NAME_MARKERS = ("系统消息", "系统通知", "抖音小助手", "创作者小助手")

# 会话目录的复用时长（秒）。账号间隔只有 5 秒，每轮都重拉会话列表会把这个
# 接口打得比消息聚合还频繁（两个功能叠加容易触发限流）。30 秒内的会话变化
# 很小；真碰上「刚到的会话没进目录」，它不会被点开、未读还在，缓存过期后
# 下一轮就能正常处理。
DIRECTORY_TTL_SECONDS = 30.0


def template_lines(content: str) -> List[str]:
    """模板一行一条话术；空行忽略（与私信任务的行轮换规则一致）。"""
    lines: List[str] = []
    for line in str(content or "").splitlines():
        cleaned = strip_zero_width(line).strip()
        if not cleaned:
            continue
        if len(cleaned.encode("utf-16-le")) // 2 > MESSAGE_LIMIT:
            continue
        lines.append(cleaned)
    return lines


class AutoReplyRunner:
    """一个运行期跑一个账号池；run() 一直循环到 stop_event 置位。"""

    def __init__(self, database, credentials, transport, pause=None, rng=None, ticket_check=None) -> None:
        self.database = database
        self.credentials = credentials
        self.transport = transport
        self.pause = pause or PauseControl()
        self.rng = rng or random.Random()
        self.ticket_check = ticket_check
        # account_id -> (取到时间, SessionDirectory)：见 DIRECTORY_TTL_SECONDS
        self._directory_cache: Dict[str, tuple] = {}

    def _check_message_ticket(self, stop_event) -> None:
        if not self.ticket_check:
            return
        ticket_error = self.ticket_check()
        if ticket_error:
            stop_event.set()
            raise MessageCancelled(ticket_error)

    def _wait_with_ticket(self, seconds: float, stop_event) -> None:
        """分段等待并续期票据。

        账号间隔/轮次间隔常有 100 秒以上，只在「检查下一个账号前」验一次票据，
        会让票据整段等过期，任务被迫停止。这里每 15 秒续一次。
        """
        remaining = float(seconds)
        while remaining > 0:
            step = min(remaining, 15.0)
            self.pause.wait(step, stop_event)
            remaining -= step
            if stop_event.is_set():
                return
            self._check_message_ticket(stop_event)

    # ------------------------------------------------------------------ 主循环

    def run(self, jobs: List[Dict[str, object]], stop_event, progress) -> Dict[str, object]:
        """jobs: [{account_id, account_name, config, template_lines}]；返回本轮统计。"""
        counts = {"replied": 0, "skipped": 0, "failed": 0, "rounds": 0}
        halted: List[str] = []
        try:
            with self.transport:
                # 参考实现点「开始」后有 800ms 启动延迟，给页面首帧留时间。
                self.pause.wait(0.8, stop_event)
                # 单会话「本轮最多 N 次」按整次运行计价：只在启动时清零。
                # 每轮循环都清会让上限永远不生效（每轮 reply_count 都是 0）。
                # 但只能清本通道负责的账号：run_in_channels 每条通道各建一个 runner，
                # 传空参是清全表 —— 后起步的通道会把先起步通道已经累加的回复数
                # 一并抹掉，单会话上限就变成「看谁先启动浏览器」，不可复现。
                try:
                    for job in jobs:
                        account_id = str(job.get("account_id") or "")
                        if account_id:
                            self.database.reset_auto_reply_conversation_counters(account_id)
                except Exception:
                    pass
                while not stop_event.is_set():
                    rounds_done = 0
                    for index, job in enumerate(jobs):
                        if stop_event.is_set():
                            break
                        self.pause.checkpoint(stop_event)
                        account_id = str(job.get("account_id") or "")
                        if account_id in halted:
                            continue
                        # 多账号错峰 min(800, i*300)ms，避免同时打到会话列表接口
                        stagger = min(0.8, index * 0.3)
                        if stagger > 0:
                            self.pause.wait(stagger, stop_event)
                        try:
                            stats = self._run_account(job, stop_event, progress)
                        except MessageCancelled:
                            raise
                        except Exception as error:  # noqa: BLE001 - 单账号异常不拖垮整轮
                            progress("「{}」本轮异常：{}".format(
                                job.get("account_name") or account_id,
                                str(error).splitlines()[0][:200] if str(error) else error.__class__.__name__,
                            ))
                            stats = {"replied": 0, "skipped": 0, "failed": 1, "halt": False}
                        counts["replied"] += stats.get("replied", 0)
                        counts["skipped"] += stats.get("skipped", 0)
                        counts["failed"] += stats.get("failed", 0)
                        if stats.get("halt"):
                            halted.append(account_id)
                        rounds_done += 1
                        if stop_event.is_set():
                            break
                        interval = max(3, int(job.get("config", {}).get("interval_seconds") or 5))
                        # 参考实现是「查完一个账号等 N 秒再查下一个」，这里保留少量抖动。
                        wait = interval + self.rng.uniform(0.0, 2.0)
                        progress("账号间隔：等待 {:.0f} 秒后检查下一个账号".format(wait))
                        self._wait_with_ticket(wait, stop_event)
                    counts["rounds"] += 1
                    if halted and len(halted) >= len(jobs):
                        progress("所有监控账号都需要人工处理，自动回复已暂停运行")
                        break
                    if not rounds_done:
                        break
                    if stop_event.is_set():
                        break
                    progress("本轮监控完成，{:.0f} 秒后开始下一轮".format(self._cycle_wait(jobs)))
                    self._wait_with_ticket(self._cycle_wait(jobs), stop_event)
        except MessageCancelled as error:
            progress("自动回复已停止：{}".format(error))
            counts["state"] = "stopped"
            return counts
        counts["state"] = "completed"
        return counts

    def _cycle_wait(self, jobs: List[Dict[str, object]]) -> float:
        intervals = [int(job.get("config", {}).get("interval_seconds") or 5) for job in jobs] or [5]
        return float(max(5, min(60, min(intervals) * 2)))

    # ------------------------------------------------------------------ 单账号

    def _build_directory(self, account, storage, account_name, progress):
        """构建「会话名 → conversation_id」目录，用来零点击区分群聊。

        私信列表的 DOM 行上取不到 id，只有会话名；而首屏接口能给出每个会话的
        conversation_id 与参与者 sec_uid，再换成昵称就能反查。没有这份目录，
        群聊只能靠「点开看 id」判断——而点开本身会把群标成已读。

        失败返回 None：调用方退回老路（点开后看 id），仍不会把回复发进群里。
        """
        try:
            from .message_center_poll import poll_account

            cache = NicknameCache(self.database.load_peer_nicknames(account.id))
            known_groups = self.database.load_group_peers(account.id)
            rows = poll_account(
                storage,
                self_uid=int(getattr(account, "uid", 0) or 0),
                proxy=str(getattr(account, "proxy", "") or ""),
            )
            directory = build_directory(
                rows, cookies_header(storage.get("cookies") or []), cache, known_groups
            )
            fresh = cache.drain()
            if fresh:
                self.database.save_peer_nicknames(account.id, fresh)
        except Exception as error:  # noqa: BLE001 - 目录建不起来不该停掉整轮回复
            progress("「{}」群聊识别未就绪（{}），本轮按单聊处理".format(
                account_name, str(error).splitlines()[0][:120]))
            return None
        if directory.has_group:
            detail = "，其中群聊 {} 个".format(len(directory.group_ids))
        else:
            detail = "，没有群聊"
        if directory.complete:
            progress("「{}」群聊识别就绪：单聊 {} 个{}（昵称命中 {}/{}）".format(
                account_name, directory.private_total, detail,
                directory.private_named, directory.private_total))
        else:
            # 昵称没拿全时不做「对不上即群」的推断：那会把拉不到昵称的单聊
            # 误判成群直接跳过，客户就永远等不到回复。
            progress("「{}」会话目录不完整（昵称 {}/{}）：认不出的会话按单聊处理".format(
                account_name, directory.private_named, directory.private_total))
        return directory

    def _run_account(self, job: Dict[str, object], stop_event, progress) -> Dict[str, object]:
        account_id = str(job.get("account_id") or "")
        account_name = str(job.get("account_name") or account_id)
        config = dict(job.get("config") or {})
        lines = list(job.get("template_lines") or [])
        stats = {"replied": 0, "skipped": 0, "failed": 0, "halt": False}

        account = self.database.get_account(account_id)
        if not account:
            progress("「{}」账号已删除，跳过".format(account_name))
            return dict(stats, halt=True)
        if account.session_status != SessionStatus.VALID.value:
            progress("「{}」会话状态不是有效，跳过（请先在账号管理校验）".format(account_name))
            return dict(stats, halt=True)
        try:
            storage = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            progress("「{}」账号会话解密失败，跳过".format(account_name))
            return dict(stats, halt=True)

        progress("「{}」开始扫描私信会话（上限 {} 个）".format(account_name, config.get("scan_limit")))
        scan = self.transport.scan_conversations(
            account, storage, int(config.get("scan_limit") or 50), stop_event, self.pause, progress,
        )
        if not scan.get("ok"):
            outcome = scan.get("outcome")
            if outcome is not None:
                progress("「{}」{}".format(account_name, outcome.error or "扫描被平台拦截"))
                self._mark_account_attention(account_id, outcome.error, outcome.session_status)
                stats["halt"] = True
            else:
                progress("「{}」{}".format(account_name, scan.get("error") or "扫描失败"))
            return stats

        items = list(scan.get("items") or [])
        # 群聊识别：勾选「回复群聊」时根本不需要区分，省掉这轮接口请求。
        reply_group = bool(int(config.get("reply_group") or 0))
        directory = None
        if not reply_group:
            cached = self._directory_cache.get(account_id)
            if cached and time.monotonic() - cached[0] < DIRECTORY_TTL_SECONDS:
                directory = cached[1]
            else:
                directory = self._build_directory(account, storage, account_name, progress)
                if directory is not None:
                    self._directory_cache[account_id] = (time.monotonic(), directory)
        states = self.database.list_auto_reply_conversations(account_id)
        baseline = not states
        if baseline:
            progress("「{}」首次扫描：本轮只建立基线，不回复历史消息（共 {} 个会话）".format(
                account_name, len(items)))
        else:
            progress("「{}」扫到 {} 个会话，其中未读 {} 个".format(
                account_name, len(items), sum(1 for item in items if int(item.get("unread") or 0) > 0)))

        keywords = parse_keyword_lines(config.get("keywords"))
        # 本轮内「刚回复过」的记录：防止把自己发出去的话当成新消息再回一次
        replied_snippets: Dict[str, str] = {}
        replied_texts: Dict[str, str] = {}
        # 「引导文案」也是自己发出去的话：列表摘要会变成它，不认出来就会对自己回一句。
        card_text = ""
        if int(config.get("send_card") or 0):
            title = str(config.get("card_title") or "").strip()
            extra = str(config.get("card_url") or "").strip()
            card_text = (title if not extra else "{} {}".format(title, extra)).strip()
        own_texts = list(lines) + ([card_text] if card_text else [])
        max_replies = int(config.get("max_replies_per_conversation") or 30)
        # 「回复对象」页签已移除，没有勾选入口，这里不再按勾选过滤：
        # 否则老配置里残留的 only_checked=1 会让新会话全被跳过、一条都不回。
        only_checked = False
        skip_first_scan = bool(int(config.get("skip_first_scan") or 0))

        for item in items:
            if stop_event.is_set():
                raise MessageCancelled("自动回复已停止")
            self.pause.checkpoint(stop_event)
            name = str(item.get("name") or "")
            snippet = str(item.get("snippet") or "")
            fingerprint = str(item.get("fingerprint") or "")
            unread = int(item.get("unread") or 0)
            # 目录里能查到 id 就带上：页面扫描阶段拿不到（DOM 行没有 id），
            # 而这张表的 conversation_id 一直因此是空的，事后没法按 id 追溯。
            known_id = directory.conversation_id(name) if directory is not None else ""
            # 会话键优先用 conversation_id：昵称会重名，同名客户会互相串状态。
            conversation_key = str(item.get("conversation_id") or name)
            state = states.get(conversation_key) or states.get(name) or {}
            seen = bool(state)
            reply_count = int(state.get("reply_count") or 0)
            last_fingerprint = str(state.get("last_fingerprint") or "")
            last_replied_fingerprint = str(state.get("last_replied_fingerprint") or "")

            # --- 基线：第一次见到的会话只登记，不回复 ——
            # 首轮把历史会话全部建基线、不回复，是为了防止对几十个历史消息挨个
            # 自动回复（骚扰）。「对方有没有新消息」从第二轮起用未读角标 + 摘要
            # 变化判断，而不是首轮就回复所有带未读角标的历史会话。
            if baseline or (not seen and skip_first_scan and unread <= 0):
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=False, unread=unread, baseline_done=True,
                    # 基线也要写 replied_fingerprint：否则下一轮 baseline=False 时
                    # 这些「历史未读」会话会满足 unread>0，被一次性批量回复。
                    replied_fingerprint=fingerprint,
                )
                stats["skipped"] += 1
                continue

            skip_reason = ""
            # 参考实现「没有未读就不回」：未读角标是第一门槛。
            # 角标识别不到时，用「摘要有变化」兜底一次，并在日志里说明，
            # 否则站点改版后整个监控会静默不回复。
            changed = seen and fingerprint != last_fingerprint
            fallback_new = unread <= 0 and changed
            # has_new 只认「有未读」或「摘要有变化」：`not seen`（第一次扫到）本身
            # 不等于有新消息——skip_first_scan 关闭时，若把 not seen 当成新消息，
            # 会对一批零未读的历史会话挨个自动回复（骚扰历史消息）。
            has_new = unread > 0 or changed
            # 这条摘要已经回过了：列表里的未读角标常常要等页面刷新才消失，
            # 只认角标会让同一会话每轮都再回一遍（实测 34 秒内连回两次）。
            already_replied = bool(fingerprint) and fingerprint == last_replied_fingerprint
            if already_replied and unread > int(state.get("last_unread") or 0):
                # 对方把同一句话又发了一遍：摘要一个字都不差，但未读数涨了。
                # 只认摘要会把这条新消息永久漏掉（实测连发两次「多少钱」只回一次）。
                # 未读数增加说明确实又来了消息，本轮按新消息处理。
                already_replied = False
                progress("「{}」{}：摘要与上次相同但未读数 {}→{}，按新消息处理".format(
                    account_name, name, int(state.get("last_unread") or 0), unread))
            if any(marker in name for marker in SYSTEM_NAME_MARKERS):
                skip_reason = "系统会话"
            elif directory is not None and directory.classify(name) is True:
                # 群聊：不点开、不发送。点开会把群标成已读，等于替用户「看过了」，
                # 用户反而不会再去翻这个群。
                # 万一碰上「刚到达、还没进目录」的新单聊被误判成群：它没被点开，
                # 未读还在，下一轮已经进了昵称白名单，就会正常回复——错一轮，
                # 比错发一条安全得多。
                skip_reason = "群聊（未开启「回复群聊」）"
            elif already_replied:
                skip_reason = "这条已经回过了，等对方发新消息"
            elif not has_new:
                skip_reason = "没有未读"
            elif fallback_new and snippet and snippet == replied_snippets.get(name):
                # 兜底分支最容易把「自己刚发出去的话」当成新消息，先按去重挡一层
                skip_reason = "刚回复过（摘要未变）"
            elif int(config.get("skip_self_snippet") or 0) and snippet and snippet_looks_like_own_text(
                snippet, own_texts + [replied_texts.get(name, "")]
            ):
                # 摘要就是我们自己的话术/引导文案：对方没说新话，没什么可回。
                # 这里不能只在「无未读」时判断——回完之后未读角标常常还亮着，
                # 那时就会对着自己刚发的消息再回一遍。
                skip_reason = "摘要是自己刚发的（防循环）"
            elif only_checked and seen and not int(state.get("checked", 1) or 0):
                skip_reason = "未勾选该会话"
            elif keywords and not any(keyword in snippet or keyword in name for keyword in keywords):
                skip_reason = "未命中关键词"
            elif reply_count >= max_replies:
                skip_reason = "本轮已回 {}/{} 次，达单会话上限".format(reply_count, max_replies)
            elif fallback_new:
                progress("「{}」{}：未读角标未识别，按摘要变化判定为有新消息".format(account_name, name))

            if skip_reason:
                # 只有「本来有未读、却被规则挡掉」的才逐条写日志，
                # 否则每轮把几十个无未读的会话都打一遍会把日志刷满。
                if unread > 0:
                    progress("「{}」{}：跳过（{}）".format(account_name, name, skip_reason))
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=False, unread=unread,
                )
                stats["skipped"] += 1
                continue

            if not lines:
                progress("「{}」回复话术为空，请在「私信内容」里准备模板后重试".format(account_name))
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=False, unread=unread,
                )
                stats["skipped"] += 1
                break

            outcome, reply_text = self._reply_one(
                account, account_name, config, lines, item, stop_event, progress,
            )
            if outcome == REPLY_STATE_SENT:
                stats["replied"] += 1
                replied_snippets[name] = snippet
                replied_texts[name] = str(reply_text or "")
                try:
                    self.database.remember_auto_reply_conversation(
                        account_id, conversation_key, peer_name=name,
                        conversation_id=known_id or str(item.get("conversation_id") or ""),
                        fingerprint=fingerprint, replied=True, unread=unread,
                        replied_fingerprint=fingerprint,
                    )
                except Exception as error:  # noqa: BLE001 - 写库失败会触发重复发送
                    # 消息已经发出去了，但状态没写进去：下一轮会把它当新消息再发一遍。
                    # 宁可停本轮，也不能对客户重复发送。
                    detail = str(error).splitlines()[0][:120] if str(error) else error.__class__.__name__
                    progress("「{}」{}：已发送但状态写入失败（{}），已停止本轮".format(
                        account_name, name, detail))
                    raise MessageCancelled("自动回复状态写入失败，已停止以避免重复发送")
                states[conversation_key] = self.database.list_auto_reply_conversations(account_id).get(conversation_key, {})
                self._trim_logs()
            elif outcome == REPLY_STATE_FAILED:
                stats["failed"] += 1
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=False, unread=unread,
                )
            elif outcome == REPLY_STATE_HALTED:
                # 发送被平台拦截（验证码/限流）：只停当前账号，其它账号继续监控。
                stats["failed"] += 1
                stats["halt"] = True
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=False, unread=unread,
                )
                break
            elif outcome == REPLY_STATE_UNKNOWN:
                # 消息可能已经发出去了：写回指纹，避免下一轮把它当新消息重发；
                # 统计单列，别混进「已回复」或「失败」。
                stats["unknown"] = int(stats.get("unknown") or 0) + 1
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=True, unread=unread,
                    replied_fingerprint=fingerprint,
                )
            else:
                stats["skipped"] += 1
                # 「最后一条是自己发的」走的是这里的 SKIPPED 分支：不写库的话，
                # 下一轮未读角标还亮着、摘要又是新的，会再打开一次会话（3~5 秒），
                # 打开后才看出是自己发的，周而复始。把这条摘要记成「已处理」，
                # 下一轮就能在列表层直接跳过。
                self.database.remember_auto_reply_conversation(
                    account_id, name, peer_name=name,
                    conversation_id=known_id or str(item.get("conversation_id") or ""),
                    fingerprint=fingerprint, replied=False, unread=unread,
                    replied_fingerprint=fingerprint,
                )
            _ = reply_text
            # 会话之间 700ms（参考实现同款间隔），避免连续点击被判为脚本。
            self.pause.wait(0.7, stop_event)
        return stats

    # ------------------------------------------------------------------ 单条回复

    def _reply_one(self, account, account_name, config, lines, item, stop_event, progress):
        self._check_message_ticket(stop_event)
        name = str(item.get("name") or "")
        snippet = str(item.get("snippet") or "")
        account_id = account.id

        opened = self.transport.open_conversation(account_id, name, stop_event, self.pause)
        # 会话键优先 conversation_id：昵称会重名，同名客户会互相串状态。
        conversation_key = str(opened.get("conversation_id") or name)
        if not opened.get("ok"):
            error = str(opened.get("error") or "会话打不开")
            progress("「{}」{} → 跳过（{}）".format(account_name, name, error))
            self.database.record_auto_reply(
                account_id, account_name, name, snippet, "", REPLY_STATE_FAILED, error,
                conversation_key=conversation_key,
            )
            return REPLY_STATE_FAILED, ""

        # 二次校验：目录可能漏判（昵称没拉到、会话刚改名），而点开后的 id 是
        # 平台给的真值——纯数字就是群。命中就立刻停，不读消息、不发送，
        # 并把群名记下来，下一轮连点开都省了。
        opened_id = str(opened.get("conversation_id") or "")
        if (opened_id and is_group_conversation_id(opened_id)
                and not int(config.get("reply_group") or 0)):
            progress("「{}」{}：确认是群聊，已跳过（未开启「回复群聊」）".format(account_name, name))
            try:
                self.database.remember_group_peer(account_id, name, opened_id)
            except Exception:  # noqa: BLE001 - 记不住也不影响这次跳过
                pass
            self.database.record_auto_reply(
                account_id, account_name, name, snippet, "", REPLY_STATE_SKIPPED,
                "群聊（未开启「回复群聊」）",
                conversation_key=conversation_key, conversation_id=opened_id,
            )
            return REPLY_STATE_SKIPPED, ""

        messages = self.transport.read_last_messages(account_id, stop_event, self.pause)
        last_peer = ""
        if messages.get("ok"):
            last_peer = str(messages.get("last_peer") or "")
            ordered = list(messages.get("messages") or [])
            if ordered and ordered[-1].get("isSelf"):
                # 最后一条是我们自己发的：对方还没接着说，没什么可回的。
                # 这里原来还要求「对方此前没说过话」才跳过，于是「对方说过话、我们
                # 回完、列表未读角标还没刷掉」时，会对着自己的话再回一遍
                # （真机复现：云旅国际机票-小李，最后一条是我方，重复回了 2 条）。
                progress("「{}」{}：最后一条是自己发的，不用回复".format(account_name, name))
                return REPLY_STATE_SKIPPED, ""

        reply_text = self._pick_line(lines)
        self._check_message_ticket(stop_event)
        outcome = self.transport.send_text(account_id, reply_text, stop_event, self.pause, progress)
        if outcome.state == "unknown":
            # 已点击发送但没等到回显：既不能当失败重试（客户会收到两条），
            # 也不能当成功。单独记「结果未知」，由主循环写回指纹避免自动重发。
            progress("「{}」{}：结果未知（{}），已停止自动重试，请人工核实".format(
                account_name, name, outcome.error or "未收到回显"))
            self.database.record_auto_reply(
                account_id, account_name, name, last_peer or snippet, reply_text,
                REPLY_STATE_UNKNOWN, outcome.error,
                conversation_key=conversation_key, conversation_id=str(opened.get("conversation_id") or ""),
            )
            if outcome.session_status:
                self._mark_account_attention(account_id, outcome.error, outcome.session_status)
            return REPLY_STATE_UNKNOWN, reply_text
        if outcome.state != "sent":
            progress("「{}」{}：回复失败（{}）".format(account_name, name, outcome.error or "未说明原因"))
            self.database.record_auto_reply(
                account_id, account_name, name, last_peer or snippet, reply_text,
                REPLY_STATE_FAILED, outcome.error,
                conversation_key=conversation_key, conversation_id=str(opened.get("conversation_id") or ""),
            )
            if outcome.session_status:
                self._mark_account_attention(account_id, outcome.error, outcome.session_status)
            if outcome.halt:
                # 只停当前账号：其它账号继续监控（以前 raise 会把整轮监控停掉）。
                return REPLY_STATE_HALTED, reply_text
            return REPLY_STATE_FAILED, reply_text

        progress("「{}」已回复 {}：{}".format(account_name, name, reply_text[:40]))

        card_text = ""
        card_error = ""
        card_halted = False
        ticket_stop_reason = ""
        if int(config.get("send_card") or 0) and (config.get("card_title") or config.get("card_url")):
            # 引导文案：正文 + 可选补充（空行不需要多余空格）
            title = str(config.get("card_title") or "").strip()
            extra = str(config.get("card_url") or "").strip()
            card_text = title if not extra else "{} {}".format(title, extra)
            card_text = card_text.strip()
            if card_text:
                # 参考实现是固定 1100ms 后再发一条「卡片链接文本」（不是原生卡片）
                self.pause.wait(float(config.get("card_delay_seconds") or 1.1), stop_event)
                ticket_stop_reason = self.ticket_check() if self.ticket_check else ""
                if ticket_stop_reason:
                    card_error = "消息发送授权失效，未发送引导文案：{}".format(ticket_stop_reason)
                    progress("　└ " + card_error)
                else:
                    card = self.transport.send_text(account_id, card_text, stop_event, self.pause, progress)
                    if card.state == "sent":
                        progress("　└ 引导文案已发送：{}".format(card_text[:60]))
                    else:
                        card_error = "引导文案发送失败：{}".format(card.error or "未说明原因")
                        progress("　└ " + card_error)
                        # 正文失败时会按 session_status / halt 处理账号与整轮，引导文案
                        # 以前把这两个字段整个丢掉：风控或掉登录发生在第二条消息上时，
                        # 账号 session_status 仍是 valid，下一轮继续挨个发、每条都失败。
                        if card.session_status:
                            self._mark_account_attention(
                                account_id, card.error, card.session_status
                            )
                        if card.halt:
                            card_halted = True

        self.database.record_auto_reply(
            account_id, account_name, name, last_peer or snippet, reply_text,
            REPLY_STATE_SENT, card_error,
            conversation_key=conversation_key, conversation_id=str(opened.get("conversation_id") or ""),
            card_text=card_text,
        )
        if ticket_stop_reason:
            stop_event.set()
            raise MessageCancelled(ticket_stop_reason)
        if card_halted:
            # 引导文案这一步被判为需要停下（风控/掉登录）：和正文一样返回 HALTED，
            # 让调用方 break 并置 stats["halt"]，而不是继续挨个会话发。
            return REPLY_STATE_HALTED, reply_text
        return REPLY_STATE_SENT, reply_text

    def _pick_line(self, lines: List[str]) -> str:
        """参考实现是纯随机取一条（无轮换、无最近去重）。"""
        return self.rng.choice(lines)

    def _trim_logs(self) -> None:
        """按「系统设置 → 日志保留」的条数裁剪历史，避免库无限膨胀。"""
        try:
            limit = int(self.database.get_setting("log_retain_limit", "2000") or 2000)
        except (TypeError, ValueError):
            limit = 2000
        try:
            self.database.trim_auto_reply_history(limit)
        except Exception:
            pass

    def _mark_account_attention(self, account_id: str, reason: str, session_status: str = "") -> None:
        status = None
        try:
            status = SessionStatus(session_status) if session_status else SessionStatus.NEEDS_HUMAN
        except ValueError:
            status = SessionStatus.NEEDS_HUMAN
        try:
            self.database.set_session_status(account_id, status)
            if status == SessionStatus.NEEDS_HUMAN:
                self.database.open_verification_incident(account_id, reason or "自动回复需要人工处理")
        except Exception:
            pass


def build_jobs(database, account_ids, configs: Dict[str, Dict[str, object]]) -> List[Dict[str, object]]:
    """把界面选择转成运行期作业列表（一次构建，线程里只读）。"""
    jobs: List[Dict[str, object]] = []
    templates = {item["id"]: item for item in database.list_private_message_templates()}
    for account_id in account_ids:
        account = database.get_account(account_id)
        if not account:
            continue
        config = dict(configs.get(account_id) or {})
        template = templates.get(str(config.get("template_id") or ""))
        lines = template_lines(template["content"]) if template else []
        jobs.append(
            {
                "account_id": account.id,
                "account_name": account.nickname or account.id,
                "config": config,
                "template_lines": lines,
                "template_name": template["name"] if template else "",
            }
        )
    return jobs
