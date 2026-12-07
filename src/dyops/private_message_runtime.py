"""Durable private-message queue. No browser/UI objects cross thread boundaries."""
from __future__ import annotations

from dataclasses import dataclass, field
import random
import sqlite3
import subprocess
import threading
import time
from typing import Dict

from .account_quota import (
    DEFAULT_PRIVATE_MESSAGE_WINDOW,
    PRIVATE_MESSAGE_SEND,
    describe_release,
    describe_wait,
    seconds_until,
    window_from_config,
)
from .models import AccountProfile, SessionStatus
from .sensitive_words import strip_zero_width


READY_STATUSES = {"待发送", "已分配（未发送）", "未分配（超出上限）"}
STATE_LABELS = {
    "pending": "待发送", "preparing": "准备发送", "dispatching": "发送中",
    "sent": "已发送", "failed": "发送失败", "unknown": "结果未知",
    "needs_human": "待人工处理",
    # 目标侧终态：不是「我们发失败了」，而是这个目标永远发不了，不参与自动重试。
    "gone": "目标已注销",
    "private": "私密用户",
}
# Local conservative bound (UTF-16 units), not a promise about platform limits.
MESSAGE_LIMIT = 1000


def validate_message(message: str) -> None:
    if not strip_zero_width(message).strip():
        raise ValueError("消息正文为空或只有零宽字符")
    if len(message.encode("utf-16-le")) // 2 > MESSAGE_LIMIT:
        raise ValueError("消息超过本地发送上限 1000 字符（含零宽字符，表情按 2 字符计）")
    if "\n" in message or "\r" in message:
        raise ValueError("每个发送项应只有一行正文")


class MessageCancelled(RuntimeError):
    pass


class QuotaStalled(RuntimeError):
    """账号频率配额长时间不放行（例如数据库里的时间被改坏），宁可停下也不越过限额。"""


class PauseControl:
    def __init__(self):
        self.paused = threading.Event()

    def checkpoint(self, stop_event, pump=None):
        if stop_event.is_set():
            raise MessageCancelled("私信任务已停止")
        while self.paused.is_set():
            if stop_event.wait(0.1):
                raise MessageCancelled("私信任务已停止")
            if pump:
                pump()

    def wait(self, seconds, stop_event):
        remaining = max(0.0, seconds)
        while remaining > 0:
            self.checkpoint(stop_event)
            started = time.monotonic()
            stop_event.wait(min(0.1, remaining))
            remaining -= time.monotonic() - started
        self.checkpoint(stop_event)


@dataclass
class SendOutcome:
    state: str
    error: str = ""
    message_id: str = ""
    halt: bool = False
    session_status: str = ""
    actions: Dict[str, str] = field(default_factory=dict)
    # 平台限流（今日发太多）与登录失效是两回事：前者只暂停账号到明天，后者才要人工重登。
    pause_account: bool = False


class PrivateMessageRunner:
    """Transport is injected; commit 'dispatching' BEFORE the single send click."""

    # 本机杀毒、同步盘、备份软件会短暂锁住 sqlite 文件；写一次失败就整轮中止太脆。
    DB_RETRY_ATTEMPTS = 4
    DB_RETRY_DELAY = 0.5
    # 授权服务短暂不可用时（502/断网/续期被拒），先暂停发送等它恢复，别把整批任务判死。
    # 等待期间一条都不发，所以不是放宽授权；只是把「失败即停」改成「失败即等」。
    LEASE_RETRY_SECONDS = 60.0
    LEASE_WAIT_SECONDS = 900.0
    # 单条发送最长允许多久没有返回。实测正常一条 20~90 秒（含 goto、验证、输入），
    # 但 2026-11-25 抓到过 236 秒的慢速成功（目标主页接口迟迟不返回 UID）。
    # 阈值必须明显高于「正常但慢」的上限，否则会把正在成功的发送误判成卡死。
    # 想再往下压，得先拿到每个阶段的实际耗时（现成手段：卡死现场 JSON 里的 phase）。
    SEND_STALL_SECONDS = 480.0
    # 卡住后的处置：不再「一条卡住就停整批」，而是结束本次任务的浏览器把挂起的
    # 调用打断，主线程重启浏览器后重试当前目标。实测同一条重启后往往就能发出去。
    # 连续重启 STALL_RETRY_LIMIT 次仍无响应，才判定为真卡死并停任务
    # （2026-11-26 用户定的策略：重试 2 次没效果再停）。
    STALL_RETRY_LIMIT = 2
    # 重启浏览器后等一会儿再发，给新进程起来的余量。
    STALL_RETRY_DELAY = 5.0
    # 结束浏览器后等多久发送线程还没返回，就判定「杀进程也解不开」，直接停任务。
    SEND_STALL_KILL_SECONDS = 60.0
    # 每发送这么多条就换一次私信页面（只换 page，context 保留，登录态不变）。
    # 实测不换页时单个渲染进程不到 2 小时涨到 504MB，页面吃到内存上限后
    # 「打开目标主页」会慢到 8 分钟不返回。50 条约相当于 1 小时的发送量。
    PAGE_RECYCLE_EVERY = 50
    # 看门狗多久检查一次。
    STALL_CHECK_INTERVAL = 10.0

    def __init__(self, database, credentials, transport, pause=None, rng=None, ticket_check=None):
        self.database = database
        self.credentials = credentials
        self.transport = transport
        self.pause = pause or PauseControl()
        self.rng = rng or random.Random()
        self.ticket_check = ticket_check
        # 当前这一条开始发送的时刻（None = 没在发送）。看门狗只看这个，
        # 配额等待、暂停、重试间隔都不算卡死。
        self._send_started_at = None
        self._watchdog_stop = threading.Event()
        # 当前目标因卡死已重启浏览器的次数（看门狗加，_deliver 每换一个目标清零）。
        self._stall_retries = 0
        # 看门狗刚结束过浏览器：发送线程随后的异常要按「卡死恢复」处理，而不是普通失败。
        self._stall_hit = False

    def _write(self, call, *args, **kwargs):
        """数据库「只读/被锁/忙」这类瞬时错误重试几次；语句本身没执行成功，重试不会重复写入。"""
        for attempt in range(self.DB_RETRY_ATTEMPTS):
            try:
                return call(*args, **kwargs)
            except sqlite3.OperationalError as error:
                text = str(error).lower()
                transient = any(key in text for key in ("readonly", "read-only", "locked", "busy"))
                if not transient or attempt == self.DB_RETRY_ATTEMPTS - 1:
                    raise
                time.sleep(self.DB_RETRY_DELAY * (attempt + 1))

    # 这些一旦出现就不是「等一会儿会好」：登录态没了要人工重登，账号到期要续费，
    # 授权被关闭等不回来。等下去只会反复登录、反复被拒（登录风暴最容易招验证码）。
    LEASE_HARD_STOP = (
        "账号已到期", "账号已过期", "已到期", "到期，请续费",
        "关闭授权", "授权已关闭", "未获得", "永久",
        "登录已失效", "登录失效", "未登录", "请重新登录", "会话已失效",
    )
    # 这些是链路/服务端抖动：票据到期瞬间碰上 502 也属于这里，等一会儿就能续上。
    # 注意不要放「票据已过期」——那条只在服务端明确拒绝续期时出现，等也没用。
    LEASE_SOFT_HINT = (
        "通讯失败", "网络", "超时", "timed out", "502", "503", "504",
        "续期失败", "续期暂时失败", "票据到期", "请求失败", "连接",
    )

    @classmethod
    def _lease_waitable(cls, reason) -> bool:
        """这次授权失败值不值得等一下（链路抖动），还是立即停（需要人工）。

        注意顺序：先判硬停。``票据已过期`` 与 ``账号已过期`` 都含「已过期」，
        按账号口径关键词判硬停，票据口径（到期瞬间续不上）才允许等待。
        """
        text = str(reason or "")
        if not text:
            return False
        if any(hint in text for hint in cls.LEASE_HARD_STOP):
            return False
        return any(hint in text for hint in cls.LEASE_SOFT_HINT)

    def _wait_for_lease(self, stop_event, progress, reason):
        """授权服务短暂不可用：暂停发送等它恢复（一条都不发），恢复后从断点继续。

        返回 None 表示已恢复；否则返回最终失败原因，由调用方收尾。
        """
        if not self._lease_waitable(reason):
            return reason
        budget = max(1.0, float(self.LEASE_WAIT_SECONDS))
        step = max(0.01, float(self.LEASE_RETRY_SECONDS))
        deadline = time.monotonic() + budget
        progress(
            "发送授权暂时不可用，已暂停发送，最多等待 {:.0f} 分钟后重试：{}".format(
                budget / 60.0, reason
            )
        )
        while time.monotonic() < deadline:
            if stop_event.is_set():
                return reason
            self.pause.wait(step, stop_event)
            if stop_event.is_set():
                return reason
            error = self.ticket_check() if self.ticket_check else None
            if not error:
                progress("发送授权已恢复，继续发送")
                return None
            reason = error
            if not self._lease_waitable(reason):
                return reason
        progress("等待授权超时（{:.0f} 分钟），本次任务停止；已发结果保留".format(budget / 60.0))
        return reason

    def _kill_stalled_browser(self, progress=None):
        """只结束本次任务自己启动的那个无头浏览器。

        2026-11-25 事故：上一版按「chrome.exe + --headless=new + playwright」全局匹配，
        把同机自动回复/养号用的浏览器一起杀了 —— 它们和私信用的是同一个 exe、
        同样的 --headless=new，命令行完全一样，路径上区分不出来。现在启动时给
        自己打 `--dyops-instance=<tag>`，这里只按这个 tag 定位主进程。

        2026-11-30 修复：标记只出现在**主进程**命令行，GPU/渲染/网络等子进程一个
        都不带（实测某实例 14 个进程里只有 1 个命中）。上一版直接对命中项
        Stop-Process，等于只杀主进程，子进程失去父进程后继续驻留：账号 04:04 的
        旧浏览器被杀后，仍有 3 个 crashpad/renderer/utility 进程挂在临时目录下不退。
        改为先按标记取主进程 PID，再 `taskkill /F /T` 结束整棵进程树，并在杀完后
        复查是否清空，避免「杀了等于没杀还谎报成功」。
        """
        tag = str(getattr(self.transport, "instance_tag", "") or "").strip()
        if not tag:
            # 拿不到标记就不动手：解不了卡最多让用户手动重启，
            # 误杀会把其它正在跑的任务一起打瘫，代价更大。
            if progress:
                progress("发送线程仍未恢复，但取不到本次任务的浏览器标记，未自动结束（避免误杀其它浏览器）；请手动重启程序")
            return False
        if progress:
            progress("正在结束本次任务的浏览器进程，以打断卡住的发送调用…")
        # /T 必须带：子进程不带标记，只有沿着父进程树才能一并结束。
        # taskkill 返回后进程并不会立刻从 Win32_Process 里消失（实测 0.9 秒后仍能
        # 查到 1 个），一次性复查会把「已经杀干净」误报成残留。改成最多等 4 秒轮询。
        script = (
            "$marker = '*--dyops-instance=" + tag + "*'; "
            "$mains = @(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
            "Where-Object { $_.CommandLine -like $marker } | "
            "Select-Object -ExpandProperty ProcessId); "
            "foreach ($p in $mains) { & taskkill.exe /F /T /PID $p 2>&1 | Out-Null }; "
            "$left = @(); "
            "for ($i = 0; $i -lt 10; $i++) { "
            "  Start-Sleep -Milliseconds 400; "
            "  $left = @(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
            "  Where-Object { $_.CommandLine -like $marker }); "
            "  if ($left.Count -eq 0) { break } "
            "}; "
            "if ($left.Count -eq 0) { 'CLEARED' } else { 'LEFT=' + $left.Count }"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:  # noqa: BLE001 - 杀不掉也要让看门狗正常退出
            return False
        output = ""
        try:
            output = (result.stdout or b"").decode("utf-8", "ignore").strip()
        except Exception:  # noqa: BLE001 - 取不到输出就按未清空处理
            output = ""
        if "CLEARED" in output:
            return True
        # 没清空：主线程仍会尝试重启，但把实情写进日志，别让人以为已经处理干净。
        if progress:
            progress("浏览器进程未能全部结束（{}），仍尝试重启".format(output or "无输出"))
        return False

    def _dump_stall(self, idle: float) -> str:
        """把卡死现场交给传输层落盘；取不到就返回空串，绝不影响解卡流程。"""
        try:
            dump = getattr(self.transport, "dump_stall_snapshot", None)
            if not callable(dump):
                return ""
            return str(dump(idle, self.SEND_STALL_SECONDS) or "")
        except Exception:  # noqa: BLE001 - 诊断失败不能拖累看门狗
            return ""

    def _intervene_stall(self, progress, idle: float) -> None:
        """卡住后的第一次处置：结束本次任务的浏览器，让主线程重启后重试当前目标。

        看门狗不能直接操作 Playwright（Page/Browser 对象跨线程用会挂），
        唯一安全的打断方式就是结束进程：挂起的调用随即抛错返回，
        ``_deliver`` 据此重启浏览器并重试同一条。
        """
        self._stall_retries += 1
        phase = str(getattr(self.transport, "last_phase", "") or "")
        where = "（卡在「{}」）".format(phase) if phase else ""
        progress(
            "当前这条私信已 {:.0f} 分钟没有响应{}，正在重启浏览器并重试该目标"
            "（第 {}/{} 次）".format(
                idle / 60, where, self._stall_retries, self.STALL_RETRY_LIMIT,
            )
        )
        # 技术现场（卡在哪一步、机器负担）只落盘，不往用户日志里塞进程数和内存。
        path = self._dump_stall(idle)
        if path:
            progress("卡死现场已保存：{}".format(path))
        self._stall_hit = True
        if getattr(self.transport, "headless", True):
            self._kill_stalled_browser(progress)
        else:
            # 可见浏览器是给人看的，自动杀掉会把用户正在操作的窗口一起关掉。
            progress("当前是可见浏览器模式，未自动结束；请手动关闭卡住的窗口")

    def _stop_for_stall(self, run_id, stop_event, progress, idle: float) -> None:
        """重试用尽（或结束浏览器也打断不了）：判定真卡死，按原来的方式停任务。"""
        # 先撤掉「卡死恢复」标记：这次不是要给主线程重试，是要收尾。
        self._stall_hit = False
        phase = str(getattr(self.transport, "last_phase", "") or "")
        where = "（卡在「{}」）".format(phase) if phase else ""
        message = (
            "当前这条私信已 {:.0f} 分钟没有响应{}，已重启浏览器重试 {} 次仍无响应，任务已停止。"
            "已发送的记录都已保存；重新启动任务会从剩余目标继续。"
        ).format(idle / 60, where, self.STALL_RETRY_LIMIT)
        progress(message)
        path = self._dump_stall(idle)
        if path:
            progress("卡死现场已保存：{}".format(path))
        # 主线程还卡在 Playwright 调用里，不结束浏览器它就退不出来。
        if getattr(self.transport, "headless", True):
            self._kill_stalled_browser(progress)
        else:
            progress("当前是可见浏览器模式，未自动结束；请手动关闭卡住的窗口")
        # 终态由 run() 的 finally 统一写入：卡死时主线程被 _kill_stalled_browser
        # 打断后会走 MessageCancelled → stopped。这里不提前写库——原来调的
        # finish_private_message_run 根本不存在，是无效调用（异常被吞），删掉即可。
        stop_event.set()

    def _stall_watchdog(self, run_id, stop_event, progress):
        """盯住单条发送：卡住时先重启浏览器重试该目标，重试无效才停任务。

        2026-11-24 实测：22:49 那条卡在「重新打开目标聊天」之后，整整 8 小时
        既不发也不报错——Playwright 的 locator 调用没有超时，页面卡死时线程永久阻塞。
        2026-11-26 00:16 又遇到一次（browser_connected=false、DNS/TCP 正常）：
        当时直接停任务，一条卡住就废掉整批。现在改成「结束浏览器 → 主线程重启 →
        重试当前目标」，只有连续 STALL_RETRY_LIMIT 次重启仍无响应才停。
        配额等待、暂停、重试间隔都不看（只看「正在发送」这段），避免误判。
        """
        soft_deadline = None
        started = None
        # 用独立的事件退出看门狗：停任务时会 set(stop_event)，不能拿它当循环条件，
        # 否则收尾那一刻看门狗自己就退出了，永远走不到后面的「结束浏览器」。
        while not self._watchdog_stop.wait(self.STALL_CHECK_INTERVAL):
            current = self._send_started_at
            if soft_deadline is not None:
                # 干预之后：发送线程已经退出这次卡住的调用（回到重试流程）→ 重新计时。
                if current is None or current != started:
                    soft_deadline = None
                    continue
                if time.monotonic() - soft_deadline < self.SEND_STALL_KILL_SECONDS:
                    continue
                # 结束浏览器也没能让发送线程返回：再杀一次并停任务，别无限挂着。
                self._stop_for_stall(run_id, stop_event, progress, time.monotonic() - current)
                return
            if current is None:
                continue
            idle = time.monotonic() - current
            if idle < self.SEND_STALL_SECONDS:
                continue
            if self._stall_retries >= self.STALL_RETRY_LIMIT:
                self._stop_for_stall(run_id, stop_event, progress, idle)
                return
            self._intervene_stall(progress, idle)
            started = current
            soft_deadline = time.monotonic()

    def _account_display(self, account_id: str) -> str:
        """发送账号的显示名；每条私信都查一次库太浪费，按账号 ID 缓存。"""
        cache = self.__dict__.setdefault("_account_name_cache", {})
        if account_id not in cache:
            account = self.database.get_account(account_id) if account_id else None
            if account is not None:
                cache[account_id] = account.display_name or account.nickname or account.id
            else:
                cache[account_id] = (account_id[:8] or "未知账号")
        return cache[account_id]

    def run(self, run_id, stop_event, progress):
        # gone/private 是目标侧终态，必须一起计数：缺键会让 counts[state] 抛 KeyError，
        # 一次「用户不存在」就能把整轮任务打断（实测 15 条被连累成 cancelled）。
        counts = {
            "sent": 0, "failed": 0, "unknown": 0, "needs_human": 0,
            "gone": 0, "private": 0,
        }
        reason = ""
        final_state = "completed"
        run = self.database.get_private_message_run(run_id)
        config = run["config"]
        entries = self.database.list_private_message_attempts(run_id)
        # 失败重试只作用于「还没提交、确定没发出去」的项；已提交的一律不重试，
        # 否则会变成重复私信。熔断用于连续撞墙时自动歇一段时间再继续。
        retry_times = max(0, int(config.get("retry_times") or 0))
        retry_delay = max(0.0, float(config.get("retry_delay_seconds") or 30))
        breaker_failures = max(0, int(config.get("breaker_failures") or 0))
        breaker_pause = max(0.0, float(config.get("breaker_pause_seconds") or 600))
        # 账号级频率配额：跨任务累计（按 account_usage_events 滚动窗口），
        # 上限 0 表示不限。这里只读配置，真正的占用在每次发送前。
        quota = window_from_config(config, DEFAULT_PRIVATE_MESSAGE_WINDOW)
        consecutive_failures = 0
        # goto 超时单独计数：熔断默认关闭时，连续「目标页打不开」如果也不管，
        # 只会一条条轮流超时（实测每条卡 45 秒），白耗时间。
        goto_timeout_streak = 0
        goto_timeouts_total = 0
        # 本轮内失效的发送账号：登录过期 / 要求人工验证时只停这一个账号，其它账号照常发。
        # 以前只要有一台账号掉登录就 halt 整个任务，3 个账号跑通宵时等于随时可能全停。
        disabled_accounts = set()
        plan_accounts = {
            str((entry.get("snapshot") or {}).get("sender_account_id") or "") for entry in entries
        }
        plan_accounts.discard("")
        threading.Thread(
            target=self._stall_watchdog, args=(run_id, stop_event, progress), daemon=True,
        ).start()
        # 多账号任务里按「发送账号变化」输出一行，日志才能看出当前轮到谁。
        last_sender_id = ""
        try:
            with self.transport:
                for index, entry in enumerate(entries):
                    self.pause.checkpoint(stop_event)
                    if self.ticket_check:
                        ticket_error = self.ticket_check()
                        if ticket_error:
                            ticket_error = self._wait_for_lease(stop_event, progress, ticket_error)
                        if ticket_error:
                            final_state, reason = "stopped", ticket_error
                            progress("发送授权已停止后续私信：{}".format(ticket_error))
                            break
                    snapshot = entry["snapshot"]
                    label = snapshot.get("nickname") or snapshot["dedup_key"]
                    sender_id = str(snapshot.get("sender_account_id") or "")
                    if sender_id != last_sender_id:
                        last_sender_id = sender_id
                        progress("当前使用账号：{}".format(self._account_display(sender_id)))
                    # 长任务里私信页的渲染内存只增不减（实测 2 小时 504MB），定期换页
                    # 把它收回。此时上一条已经发完，换页不会打断任何进行中的调用；
                    # context 保留，登录态与身份校验都不受影响。
                    if (
                        index
                        and sender_id
                        and sender_id not in disabled_accounts
                        and index % self.PAGE_RECYCLE_EVERY == 0
                    ):
                        recycler = getattr(self.transport, "recycle_page", None)
                        if callable(recycler) and recycler(sender_id):
                            progress("已回收私信页面，释放渲染内存（累计处理 {} 条）".format(index))
                    if sender_id in disabled_accounts:
                        progress("跳过（发送账号已失效，待重新分配）：{}".format(label))
                        continue
                    progress("准备发送 {}/{}：{}".format(index + 1, len(entries), label))
                    outcome, account = self._deliver(
                        entry, snapshot, stop_event, progress,
                        retry_times, retry_delay, label, quota,
                    )
                    if outcome is None:
                        continue
                    self._write(self.database.finish_private_message_attempt, entry["id"], outcome)
                    counts[outcome.state] = counts.get(outcome.state, 0) + 1
                    progress("{}：{}{}".format(
                        label,
                        STATE_LABELS[outcome.state], "，" + outcome.error if outcome.error else "",
                    ))
                    if outcome.actions:
                        # 一条动作一行：日志面板窄，挤在一行会被横向截断，
                        # 「点赞成功、关注失败」这种差异反而看不清。
                        labels = {"follow": "关注", "like": "点赞", "favorite": "收藏"}
                        for key, value in outcome.actions.items():
                            progress("附加动作 · {}：{}".format(labels.get(key, key), value))
                    if account and outcome.pause_account:
                        # 平台限流是「这个账号今天发太多了」，不是登录失效：不动 session_status，
                        # 否则账号会被永久判死（下次建任务直接「发送账号会话已失效」）。
                        # 只暂停到明天，到点自动恢复；剩余目标本轮跳过，明天原样可发。
                        account_id = str(getattr(account, "id", "") or sender_id)
                        disabled_accounts.add(account_id)
                        resume_at = self.database.set_account_pause(account_id, outcome.error)
                        progress(
                            "账号「{}」触发平台发送限制，已暂停到 {}，剩余目标届时继续：{}".format(
                                self._account_display(account_id), resume_at, outcome.error or "发送频率受限",
                            )
                        )
                        continue
                    if account and outcome.session_status:
                        status = SessionStatus(outcome.session_status)
                        self.database.set_session_status(account.id, status)
                        self.database.open_verification_incident(account.id, outcome.error or "私信需要人工处理")
                    if outcome.halt or outcome.state in ("unknown", "needs_human"):
                        if self._account_level_issue(outcome):
                            # 账号级故障：注销这一个账号的后续目标，其它账号继续跑。
                            # 这条不能停整批——用户要的是 24 小时不断发，不是一停全停。
                            account_id = str(getattr(account, "id", "") or sender_id)
                            disabled_accounts.add(account_id)
                            progress(
                                "账号「{}」已失效，跳过它剩余的目标，其它账号继续：{}".format(
                                    getattr(account, "display_name", "")
                                    or getattr(account, "nickname", "")
                                    or account_id[:8],
                                    outcome.error or "登录状态异常",
                                )
                            )
                            continue
                        final_state, reason = "attention", outcome.error
                        break
                    # 熔断按「累计失败」判定（变量名沿用 consecutive_failures）：
                    # 实测会「超时-成功-超时」交替，「连续」判定每次成功就归零，
                    # 用户配了 3 次熔断也从来没休息过。gone/private 不算我们的失败。
                    if outcome.state in ("failed", "unknown", "needs_human"):
                        consecutive_failures += 1
                    # 连续 3 条「打开目标页超时」= 抖音服务端没响应（诊断显示 DNS/TCP 都正常），
                    # 继续跑只会一条条超时；直接停下并说明原因，让用户换网络/降频/换 IP。
                    is_goto_timeout = (
                        outcome.state == "failed"
                        and "goto" in (outcome.error or "")
                        and "Timeout" in (outcome.error or "")
                    )
                    if is_goto_timeout:
                        goto_timeout_streak += 1
                        goto_timeouts_total += 1
                    else:
                        goto_timeout_streak = 0
                    # 累计 4 次（不必连续）：实测会「超时-成功-超时」交替，
                    # 只看连续次数永远不会触发，任务就一直一条条卡 45 秒。
                    if goto_timeouts_total >= 4:
                        final_state = "attention"
                        reason = (
                            "本轮已有 {} 条目标页打开超时（DNS/TCP 均正常，抖音 15 秒未响应），"
                            "疑似服务端限速；请稍后重试或更换网络/IP".format(goto_timeouts_total)
                        )
                        progress("已暂停：{}".format(reason))
                        break
                    if goto_timeout_streak >= 3:
                        final_state = "attention"
                        reason = (
                            "连续 {} 条目标页打开超时（DNS/TCP 均正常，抖音 15 秒未响应），"
                            "疑似服务端限速；请稍后重试或更换网络/IP".format(goto_timeout_streak)
                        )
                        progress("已暂停：{}".format(reason))
                        break
                    if (breaker_failures and consecutive_failures >= breaker_failures
                            and index < len(entries) - 1):
                        progress("已累计 {} 次失败，自动暂停 {:.0f} 分钟后继续（可随时停止）".format(
                            consecutive_failures, breaker_pause / 60))
                        self.pause.wait(breaker_pause, stop_event)
                        consecutive_failures = 0
                        continue
                    if index < len(entries) - 1:
                        seconds = self.rng.uniform(config["interval_min"], config["interval_max"])
                        progress("发送间隔：等待 {:.1f} 秒（可暂停或停止）".format(seconds))
                        # 等待期间分段续期票据：间隔常有 100 秒以上，只在「下一条发送前」
                        # 才 check 会把票据整段等过期，任务被迫暂停（实测 14:44 那次）。
                        lease_error = None
                        remaining = float(seconds)
                        while remaining > 0 and not lease_error:
                            step = min(remaining, 15.0)
                            self.pause.wait(step, stop_event)
                            remaining -= step
                            if self.ticket_check:
                                lease_error = self.ticket_check()
                        if lease_error:
                            lease_error = self._wait_for_lease(stop_event, progress, lease_error)
                        if lease_error:
                            final_state, reason = "stopped", lease_error
                            progress("发送授权已停止后续私信：{}".format(lease_error))
                            break
            if final_state == "completed" and plan_accounts and disabled_accounts >= plan_accounts:
                final_state = "attention"
                reason = "所有发送账号都已失效，请重新登录账号后再继续"
                progress("已暂停：{}".format(reason))
        except MessageCancelled as error:
            final_state, reason = "stopped", str(error)
        except QuotaStalled as error:
            final_state, reason = "attention", str(error)
            progress("已停止：{}".format(error))
        except Exception as error:
            detail = str(error).splitlines()[0][:200] if str(error) else error.__class__.__name__
            final_state, reason = "failed", "任务中断（{}）；已提交项请核实，未提交项保留".format(detail)
            raise
        finally:
            self._watchdog_stop.set()   # 本轮结束，看门狗收工
            for account_id, storage in getattr(self.transport, "saved_states", {}).items():
                try:
                    account = self.database.get_account(account_id)
                    if account:
                        self.database.update_session(
                            account_id, self.credentials.encrypt_json(storage),
                            SessionStatus(account.session_status),
                            AccountProfile(
                                nickname=account.nickname, uid=account.uid,
                                sec_uid=account.sec_uid, account_type=account.account_type,
                            ),
                        )
                except Exception:
                    progress("账号会话更新未保存；已记录的消息状态保持不变")
            try:
                self._write(self.database.close_private_message_run, run_id, final_state, reason)
            except Exception as error:
                progress("任务状态写入失败：{}；重启后请检查该轮运行记录".format(
                    str(error).splitlines()[0][:160]))
        if final_state == "completed" and not any(counts[key] for key in ("failed", "unknown", "needs_human")):
            progress("私信任务完成：成功发送 {} 条。".format(counts["sent"]))
        else:
            progress(
                "私信任务结束：已发送 {sent}，失败 {failed}，结果未知 {unknown}，待人工 {needs_human}，"
                "目标已注销 {gone}，私密用户 {private}。{reason}".format(reason=reason, **counts)
            )
        return dict(counts, state=final_state, reason=reason)

    def _await_quota(self, account_id, quota, stop_event, progress, label):
        """发送前先占一个配额位；占不到就等到窗口释放（可暂停、可停止）。

        放在认领发送项之前：等待期间不持有任何发送项，停止后不会留下「发送中」的假状态。
        等待不是失败：这是「按人的节奏发」，等完照常发。
        """
        if not account_id or not quota:
            return
        maximum, minutes = quota
        if maximum <= 0 or minutes <= 0:
            return
        for _ in range(30):
            available_at = self._write(
                self.database.reserve_account_usage,
                str(account_id), PRIVATE_MESSAGE_SEND, maximum, minutes,
            )
            if not available_at:
                return
            seconds = seconds_until(available_at)
            if seconds <= 0:
                # 边界情况：最早那条记录正好卡在窗口起点（`started_at >= window_start`
                # 算在窗口内），此刻它还没过期，但算出来的释放时间已经过去了。
                # 这里必须真的过一秒让时钟越过边界，否则会在毫秒内空转烧光重试次数。
                self.pause.wait(1.2, stop_event)
                continue
            progress("{}：该账号 {} 分钟内已发满 {} 条，等待 {} 后继续（预计 {} 释放，可暂停或停止）".format(
                label, minutes, maximum, describe_wait(seconds), describe_release(available_at),
            ))
            self.pause.wait(seconds + 0.5, stop_event)
        raise QuotaStalled(
            "账号 {} 的频率配额等待超过 30 轮仍未释放，已停止发送（未越过限额）".format(account_id)
        )

    @staticmethod
    def _account_level_issue(outcome) -> bool:
        """这条失败是「这个账号不能用了」，还是「整个任务都该停」。

        登录失效、页面要求验证、平台拒收都是账号级：停这个账号、其它继续发；
        429 限流、结果未知仍按任务级处理，避免明显被限流时还硬发。
        """
        if outcome.state != "needs_human":
            return False
        if outcome.pause_account:
            return True
        if str(outcome.session_status or "") in ("expired", "needs_human"):
            return True
        text = str(outcome.error or "")
        return any(hint in text for hint in ("登录", "会话", "账号已删除", "验证"))

    def _restart_transport_browser(self, progress) -> bool:
        """让传输层重建浏览器（旧进程已被看门狗结束）。失败返回 False。

        复用 ``transport.restart_browser``：它会换一个新的实例标记，
        看门狗下一轮仍能按标记精准结束，不会误杀自动回复/养号的浏览器。
        """
        restart = getattr(self.transport, "restart_browser", None)
        if not callable(restart):
            return False
        try:
            restart()
            return True
        except Exception as error:  # noqa: BLE001 - 重启失败要能收尾，不能把整轮打成异常
            detail = str(error).splitlines()[0][:160] if str(error) else error.__class__.__name__
            progress("浏览器重启失败：{}".format(detail))
            return False

    def _deliver(self, entry, snapshot, stop_event, progress, retry_times, retry_delay, label, quota=None):
        """认领一条并发送；未提交的失败按配置重试。返回 (outcome, account)，认领失败返回 (None, None)。"""
        attempt_no = 0
        # 卡死重试按「当前目标」独立计预算：换下一个目标时重新有 STALL_RETRY_LIMIT 次机会。
        self._stall_retries = 0
        self._stall_hit = False
        while True:
            attempt_no += 1
            # 每次真正尝试发送（含重试）都算一次账号动作，重试前也要重新占配额位。
            self._await_quota(
                snapshot.get("sender_account_id"), quota, stop_event, progress, label,
            )
            if not self._write(self.database.claim_private_message_attempt, entry["id"]):
                return None, None
            dispatched = False
            account = None

            def before_dispatch():
                nonlocal dispatched
                self.pause.checkpoint(stop_event)
                if self.ticket_check:
                    ticket_error = self.ticket_check()
                    if ticket_error:
                        raise MessageCancelled(ticket_error)
                if not self._write(self.database.dispatch_private_message_attempt, entry["id"]):
                    raise RuntimeError("发送项状态已改变，停止提交")
                dispatched = True

            try:
                validate_message(snapshot["message"])
                account = self.database.get_account(snapshot["sender_account_id"])
                if not account or account.session_status != SessionStatus.VALID.value:
                    outcome = SendOutcome("needs_human", "发送账号已删除或会话待校验", halt=True)
                else:
                    try:
                        storage = self.credentials.decrypt_json(account.encrypted_storage_state)
                    except Exception:
                        outcome = SendOutcome("needs_human", "账号会话解密失败，请重新登录", halt=True)
                    else:
                        # 只把「真正在发」的这段时间交给看门狗，其他的等待都不算卡死。
                        self._send_started_at = time.monotonic()
                        try:
                            outcome = self.transport.send(
                                account, storage, snapshot, before_dispatch,
                                stop_event, self.pause, progress,
                            )
                        finally:
                            self._send_started_at = None
                        if outcome.state == "sent" and (not dispatched or not outcome.message_id):
                            outcome = SendOutcome("unknown", "缺少已提交记录或明确的消息回执", halt=True)
            except MessageCancelled:
                if not dispatched:
                    self._write(self.database.release_private_message_attempt, entry["id"])
                    raise
                outcome = SendOutcome("unknown", "发送提交后停止，需人工核实送达状态", halt=True)
            except Exception as error:
                if stop_event.is_set():
                    # 停止信号已置（用户停止 / 看门狗判定真卡死）：别再进重试流程。
                    if not dispatched:
                        self._write(self.database.release_private_message_attempt, entry["id"])
                    raise MessageCancelled("任务已停止")
                stalled = self._stall_hit
                if dispatched:
                    # 已提交就不能再发一次：卡死标记在此作废，只保留「结果未知」等人工核实。
                    self._stall_hit = False
                detail = str(error).splitlines()[0][:240] if str(error) else error.__class__.__name__
                if stalled:
                    reason = (
                        "发送时浏览器卡死，已提交但结果需人工核实"
                        if dispatched else "浏览器卡死，等待重启后重试"
                    )
                else:
                    reason = "浏览器操作异常：{}".format(detail)
                outcome = SendOutcome("unknown" if dispatched else "failed", reason, halt=dispatched)
            if outcome.state not in ("sent", "failed", "unknown", "needs_human", "gone", "private"):
                outcome = SendOutcome("unknown" if dispatched else "failed", "发送器返回了未识别状态", halt=True)
            # 卡死恢复：看门狗已经结束本次任务的浏览器，这里重建浏览器后重试当前目标。
            # 预算独立于用户配的 retry_times；只在「没提交」时走，绝不会重复私信。
            if outcome.state == "failed" and not dispatched and self._stall_hit:
                self._stall_hit = False
                self._write(self.database.release_private_message_attempt, entry["id"])
                if self._restart_transport_browser(progress):
                    progress("浏览器已重启，重试当前目标（第 {}/{} 次）".format(
                        self._stall_retries, self.STALL_RETRY_LIMIT))
                    self.pause.wait(self.STALL_RETRY_DELAY, stop_event)
                    continue
                outcome = SendOutcome("failed", "浏览器卡死后重启失败，任务停止", halt=True)
            is_goto_timeout = (
                outcome.state == "failed"
                and "goto" in (outcome.error or "")
                and "Timeout" in (outcome.error or "")
            )
            # goto 超时至少重试一次：实测是抖音服务端把连接挂起，重建会话后新连接
            # 往往就能通。用户没配「失败重试」时也要给这一次机会，否则一条超时就废掉。
            retry_limit = max(retry_times, 1) if is_goto_timeout else retry_times
            if outcome.state == "failed" and not dispatched and attempt_no <= retry_limit:
                # 退回待发送 → 等一会儿 → 重新走一遍同样的流程
                self._write(self.database.release_private_message_attempt, entry["id"])
                # 浏览器页面/连接可能已卡死：重试前重建会话，否则还在同一个死页面上
                reset = getattr(self.transport, "reset_session", None)
                if callable(reset):
                    try:
                        reset(snapshot.get("sender_account_id"))
                    except Exception:  # noqa: BLE001 - 重建失败不影响重试
                        pass
                progress("{}：第 {} 次尝试失败（{}），{:.0f} 秒后自动重试".format(
                    label, attempt_no, outcome.error or "未说明原因", retry_delay))
                self.pause.wait(retry_delay, stop_event)
                continue
            return outcome, account
