"""DOM adapter based on reference evidence; changed/unrecognised live DOM fails closed."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import socket
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

from playwright.sync_api import sync_playwright
from playwright.sync_api import Error as PlaywrightError

from .browser import (
    DOUYIN_ORIGIN, has_authenticated_session, profile_from_payload, profile_from_storage_state,
)
from .models import AccountProfile
from .private_message_runtime import SendOutcome, MessageCancelled, validate_message
from .private_message_verification import (
    MessageVerificationMixin, VerificationRequired, VerificationRestart, hide_trust_login,
)
from .private_message_identity import (
    href_identity, evaluate_chat_evidence, collect_chat_evidence,
)
from .selector_keys import sel
from .frame_bus import capture as capture_frame


def identity_matches(payload, target):
    """sec_uid is the anchor; uid only decides when no sec_uid is available.

    The same account can answer with a 16-digit uid on newer endpoints and an
    11-digit legacy uid elsewhere, so a uid mismatch on its own must not fail a
    session that is provably the same person. A different sec_uid always fails.
    """
    observed_sec_uid = str(payload.get("sec_uid") or "")
    target_sec_uid = str(target.get("sec_uid") or "")
    if observed_sec_uid and target_sec_uid:
        return observed_sec_uid == target_sec_uid
    observed_uid = str(payload.get("uid") or "")
    target_uid = str(target.get("uid") or "")
    return bool(observed_uid and target_uid and observed_uid == target_uid)


ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"

# 会话面板里「这条消息没发出去」的可见证据。
# 抖音遇到拒收（对方关闭私信、内容被判违规、账号被限制）时，接口可能返回 200，
# 但面板上会给这条消息挂一个可点的「重新发送 / 发送失败」。
# 只认这几个整句，避免把普通聊天内容里的「重试」当证据。
SEND_FAILURE_PANEL_MARKERS = (
    "重新发送",
    "发送失败",
    "消息未发送",
    "发送未成功",
    "对方开启了朋友验证",
)


def normalize_message(text):
    """Compare editor output with the send plan without fighting zero-width variants.

    The sensitive-word panel deliberately inserts zero-width characters, while a
    rich-text editor may normalise them away. Comparing raw inner_text() against
    the plan therefore fails on text the operator never changed.
    """
    if not isinstance(text, str):
        return ""
    cleaned = "".join(ch for ch in text if ch not in ZERO_WIDTH)
    return re.sub(r"[ \t\u00a0]+", " ", cleaned).strip()


# 登录/验证类：账号身份真的不能用，必须人工重新登录。
SESSION_FATAL_MARKERS = ("登录", "验证", "captcha", "verify", "会话")
# 限流类：今天发多了而已，登录态是好的。这类只暂停账号到明天，不能判死。
RATE_LIMIT_MARKERS = ("频繁", "限制", "上限", "稍后再试", "过多", "rate limit", "too many")


def decode_send_receipt(http_status, payload):
    if http_status in (401, 403, 429):
        return SendOutcome("needs_human", "发送受限 HTTP {}，请人工检查账号".format(http_status),
                           halt=True, session_status="expired" if http_status == 401 else "needs_human")
    if http_status >= 500:
        return SendOutcome("unknown", "服务端异常，消息结果需人工核实", halt=True)
    if not isinstance(payload, dict):
        return SendOutcome("unknown", "发送回执格式未识别，需人工核实", halt=True)
    code = payload.get("status_code", payload.get("code"))
    message = str(payload.get("status_msg") or payload.get("message") or payload.get("msg") or "")[:240]
    if any(marker in message.lower() for marker in SESSION_FATAL_MARKERS):
        return SendOutcome("needs_human", message, halt=True, session_status="needs_human")
    if any(marker in message.lower() for marker in RATE_LIMIT_MARKERS):
        # 实测这类提示出现时登录态仍然正常，写 needs_human 会让账号永久不可用。
        return SendOutcome("needs_human", message, halt=True, pause_account=True)
    if 400 <= http_status < 500:
        return SendOutcome("failed", message or "HTTP {}".format(http_status))
    code_ok = (type(code) is int and code == 0) or (type(code) is str and code == "0")
    if type(code) in (int, str) and not code_ok:
        return SendOutcome("failed", message or "平台拒绝消息：{}".format(code))
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    nested = data.get("message") if isinstance(data.get("message"), dict) else {}
    message_id = next((str(value) for value in (
        payload.get("server_message_id"), payload.get("message_id"), payload.get("msg_id"),
        data.get("server_message_id"), data.get("message_id"), data.get("msg_id"),
        nested.get("server_message_id"), nested.get("message_id"),
    ) if value and str(value) != "0"), "")
    if code_ok and message_id and 200 <= http_status < 300:
        return SendOutcome("sent", message_id=message_id)
    return SendOutcome("unknown", "缺少明确成功状态或消息 ID，需人工核实", halt=True)


# Confirmed from a live sample: POST /v1/message/send answers HTTP 200 with
# Content-Type application/x-protobuf, so neither json() nor a JSON regex can
# read it. Only readable rejection text is trusted; a clean 200 counts as accepted.
PROTOBUF_REJECT_MARKERS = (
    "失败", "限制", "频繁", "验证", "禁止", "不能", "错误", "拒绝", "拉黑", "上限",
)


def decode_binary_receipt(http_status, body):
    if http_status in (401, 403, 429):
        return SendOutcome(
            "needs_human", "发送受限 HTTP {}，请人工检查账号".format(http_status),
            halt=True, session_status="expired" if http_status == 401 else "needs_human",
        )
    if http_status >= 500:
        return SendOutcome("unknown", "服务端异常，消息结果需人工核实", halt=True)
    if not body:
        return SendOutcome("unknown", "发送回执为空，需人工核实", halt=True)
    # Only contiguous CJK runs are trusted as rejection text. Random protobuf
    # bytes decoded with errors="ignore" must not be mistaken for a message.
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", body.decode("utf-8", "ignore")):
        for marker in PROTOBUF_REJECT_MARKERS:
            if marker not in chunk:
                continue
            if any(hint in chunk for hint in SESSION_FATAL_MARKERS):
                return SendOutcome("needs_human", "平台拒收：{}".format(chunk[:60]),
                                   halt=True, session_status="needs_human")
            if any(hint in chunk for hint in RATE_LIMIT_MARKERS):
                return SendOutcome("needs_human", "平台限流：{}".format(chunk[:60]),
                                   halt=True, pause_account=True)
            return SendOutcome("needs_human", "平台拒收：{}".format(chunk[:60]),
                               halt=True, session_status="needs_human")
    if 200 <= http_status < 300:
        # No platform message id is exposed by this protocol. The digest proves
        # which response confirmed this send; it is not a Douyin message id.
        digest = hashlib.sha1(body).hexdigest()[:12]
        return SendOutcome("sent", message_id="pb:" + digest)
    if 400 <= http_status < 500:
        return SendOutcome("failed", "HTTP {}".format(http_status))
    return SendOutcome("unknown", "发送回执状态未识别，需人工核实", halt=True)


def _request_body(request):
    """Read both views of the body without ever raising a decode error.

    Douyin's /message/send body is not UTF-8 text. Reading request.post_data on
    such a payload raises UnicodeDecodeError, which previously aborted receipt
    correlation and reported a delivered message as "unknown".
    """
    try:
        raw_bytes = request.post_data_buffer or b""
    except Exception:
        raw_bytes = b""
    try:
        raw = request.post_data or ""
    except Exception:
        raw = ""
    return raw, raw_bytes


def _binary_body_matches(raw_bytes, target, text):
    """True only on positive evidence; None means "cannot decide, do not reject"."""
    if not raw_bytes:
        return None
    if text and text.encode("utf-8") in raw_bytes:
        return True
    for key in ("uid", "sec_uid"):
        value = str(target.get(key) or "")
        if value and value.encode("utf-8") in raw_bytes:
            return True
    return None


def request_matches(request, target, text, conversation_id=""):
    """Correlate with target AND available text, not an unrelated background POST.

    Returns True (matched), False (proves another recipient/body), or None
    (binary body, no usable evidence). Callers must not treat None as a mismatch.
    """
    raw, raw_bytes = _request_body(request)
    payload = None
    if raw:
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            try:
                payload = {key: values[-1] for key, values in parse_qs(raw).items()}
            except Exception:
                payload = None
    if not isinstance(payload, dict):
        return _binary_body_matches(raw_bytes, target, text)
    for field in ("body", "data"):
        if isinstance(payload.get(field), dict):
            payload = dict(payload, **payload[field])
    recipient = next((str(payload[k]) for k in ("receiver_uid", "receiver_id", "to_user_id", "to_uid") if payload.get(k)), "")
    sec_uid = str(payload.get("receiver_sec_uid") or "")
    conversation = str(payload.get("conversation_short_id") or payload.get("conversation_id") or "")
    if recipient:
        matched = bool(target.get("uid")) and recipient == str(target["uid"])
    elif sec_uid:
        matched = bool(target.get("sec_uid")) and sec_uid == str(target["sec_uid"])
    else:
        matched = bool(conversation_id) and conversation == conversation_id
    if not matched:
        return False
    content = payload.get("content", payload.get("text"))
    if content is not None:
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
            if isinstance(parsed, dict):
                content = parsed.get("text", parsed.get("content"))
        except ValueError:
            pass
        if content is not None and str(content) != text:
            return False
    return True


class PrivateMessageBrowserTransport(MessageVerificationMixin):
    # Identity is proved once per headless context. The home feed used to answer
    # this with its own /user/profile/self/ request, but / now redirects to
    # /jingxuan, which never asks who is logged in -- so the old check timed out
    # on every run. Evidence now comes cheapest first: the stored session, then
    # the profile page that always issues the request.
    IDENTITY_PAGES = ("/user/self", "/jingxuan")

    def __init__(self, browser_service, headless=True, origin=DOUYIN_ORIGIN, timeout_ms=15000, rng=None,
                 manual_timeout_seconds=None, manual_view_factory=None, account_store=None,
                 follow_cooldown_seconds=None):
        self.service, self.headless = browser_service, headless
        self.origin, self.timeout_ms = origin.rstrip("/"), timeout_ms
        self.rng = rng or random.Random()
        self._playwright = self._browser = None
        # 本次启动的浏览器实例标记，见 __enter__：看门狗按它精准解卡。
        self.instance_tag = ""
        # 当前执行到哪一步 / 哪一页。纯字符串，只存内存，看门狗直接读（不调 Playwright，
        # 跨线程碰 Page 对象会挂）。页面卡死时 Playwright 调用永远不返回、日志里也没有
        # 任何进展，事后分不清卡在打开主页还是等回执；有了这两项才能定位。
        self.last_phase = ""
        self.last_url = ""
        self._contexts = {}
        self._verified_accounts = set()
        self.saved_states = {}
        self._verified_session_storage = {}
        self._identity_corrections = {}
        self.account_store = account_store
        self._active_gate = None
        self._attempt = None
        self.manual_view_factory = manual_view_factory
        # A captcha on one secondary action blocks only that action: DM delivery
        # is the primary job and must keep running.
        # 一轮任务里可以换多个发送账号（build_send_plan 按 sender_account_id 分配），
        # 所以阻断必须按 (账号, 动作) 区分：否则 A 账号被抖音拒了之后，轮到 B 账号时
        # 关注/点赞会被静默跳过，outcome.actions 里还写着「已处理」。
        self._blocked_actions = {}
        # Douyin answers a restricted follow with HTTP 403 + a captcha image and
        # no visible challenge, so a single refusal is not proof the account is
        # blocked forever: retry once after a cooldown before giving up.
        self.follow_cooldown_seconds = follow_cooldown_seconds or (45.0, 75.0)
        self._follow_cooldown_used = set()
        self._manual_prompts = 0
        # 回执为成功后再观察面板多久（平台挂「重新发送」比 HTTP 回执晚几百毫秒到 2 秒）。
        # 0 表示不做二次确认（测试里用）。
        self.panel_settle_seconds = 1.5
        self.manual_timeout_seconds = (
            self.service.config.login_timeout_seconds if manual_timeout_seconds is None else manual_timeout_seconds
        )

    def __enter__(self):
        edge = self.service.require_edge()
        self._playwright = sync_playwright().start()
        try:
            # 每次启动给浏览器打唯一标记：看门狗强制解卡时只结束带这个标记的进程，
            # 不会连带杀掉同机其它 Playwright 浏览器（实测同一个 exe、同样的
            # --headless=new，命令行里唯一能区分实例的就是这个标记）。
            self.instance_tag = uuid4().hex
            self._browser = self._playwright.chromium.launch(
                **self.service.launch_options(edge, self.headless, instance_tag=self.instance_tag)
            )
        except Exception:
            self._playwright.stop()
            raise
        return self

    def __exit__(self, *_args):
        try:
            for account_id, (context, page) in self._contexts.items():
                try:
                    self.saved_states[account_id] = context.storage_state()
                except Exception:
                    pass
            if self._browser:
                self._browser.close()
        finally:
            if self._playwright:
                self._playwright.stop()

    def restart_browser(self):
        """卡死解卡后重建浏览器：旧进程已被看门狗结束，这里重新拉起。

        看门狗跨线程不能碰 Playwright 对象，只能结束进程；挂起的调用随即抛错返回，
        由运行时层调用本方法重建。``instance_tag`` 会换成新的，看门狗下一轮仍能按
        标记精准结束，不会误杀自动回复/养号用的浏览器。

        context 已随进程死亡，能落盘的 storage 尽力保存；取不到就交给下一次
        ``_new_session`` 用已存会话重新建 context。
        """
        for account_id, (context, _page) in list(self._contexts.items()):
            try:
                self.saved_states[account_id] = context.storage_state()
            except Exception:  # noqa: BLE001 - 进程已死，取不到就跳过
                pass
        self._contexts.clear()
        self._verified_accounts.clear()
        self._browser = None
        playwright, self._playwright = self._playwright, None
        if playwright:
            try:
                playwright.stop()
            except Exception:  # noqa: BLE001 - 旧句柄可能已随进程失效
                pass
        self.__enter__()

    # ---- 卡死定位：阶段信标 + 现场快照 ----

    def _phase(self, name: str, url: str = "") -> None:
        """标记当前阶段。只写内存，不碰页面、不写日志。

        看门狗在另一个线程里读这两个字段；必须保持「赋值字符串」这种最轻的写法，
        任何 Playwright 调用放到这里都会在页面卡死时把看门狗一起拖住。
        """
        self.last_phase = name
        if url:
            self.last_url = url

    def dump_stall_snapshot(self, idle_seconds: float, threshold_seconds: float) -> str:
        """把卡死现场写成 JSON 文件，返回路径（失败返回空串）。

        只记「卡在哪一步 + 机器负担」，不含聊天正文、账号、Cookie 或任何凭据。
        写文件放在这里而不是运行时模块，是因为诊断目录的规则已经在本模块统一处理。
        """
        snapshot = {
            "kind": "private-message-stall",
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "phase": self.last_phase,
            "phase_url": self.last_url[:200],
            "idle_seconds": round(float(idle_seconds), 1),
            "threshold_seconds": round(float(threshold_seconds), 1),
        }
        try:
            snapshot["memory"] = self._memory_snapshot()
        except Exception as error:  # noqa: BLE001
            snapshot["memory"] = {"error": type(error).__name__}
        try:
            snapshot["browsers"] = self._browser_snapshot()
        except Exception as error:  # noqa: BLE001
            snapshot["browsers"] = {"error": type(error).__name__}
        try:
            directory = Path(self.service.config.database_path).parent / "diagnostics"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / ("private-message-stall-" + uuid4().hex[:12] + ".json")
            path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
            return str(path)
        except Exception:  # noqa: BLE001 - 诊断写不进去也不能影响解卡
            return ""

    @staticmethod
    def _memory_snapshot() -> dict:
        """系统与本体内存（ctypes 读，标准库，不依赖 psutil）。"""
        import ctypes

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32),
                ("memory_load", ctypes.c_uint32),
                ("total_phys", ctypes.c_uint64),
                ("avail_phys", ctypes.c_uint64),
                ("total_page_file", ctypes.c_uint64),
                ("avail_page_file", ctypes.c_uint64),
                ("total_virtual", ctypes.c_uint64),
                ("avail_virtual", ctypes.c_uint64),
                ("avail_extended_virtual", ctypes.c_uint64),
            ]

        status = _MemoryStatus()
        status.length = ctypes.sizeof(_MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        return {
            "avail_mb": round(status.avail_phys / 1048576),
            "total_mb": round(status.total_phys / 1048576),
            "load_percent": int(status.memory_load),
        }

    @staticmethod
    def _browser_snapshot() -> dict:
        """本机 chrome 进程规模。用 tasklist 计数，避免在卡死时刻拉起 PowerShell。"""
        import subprocess

        output = subprocess.run(
            ["tasklist", "/fi", "imagename eq chrome.exe", "/fo", "csv", "/nh"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout or ""
        rows = [line for line in output.splitlines() if line.strip().startswith('"')]
        total_kb = 0
        for line in rows:
            fields = [part.strip('"') for part in line.split('","')]
            if len(fields) >= 5:
                digits = "".join(ch for ch in fields[4] if ch.isdigit())
                total_kb += int(digits or 0)
        return {"chrome_processes": len(rows), "chrome_mem_mb": round(total_kb / 1024)}

    @staticmethod
    def _visible(locator):
        """可见元素列表；页面正在导航时返回空，而不是把异常抛上去。

        实测（2026-10-30）真机发私信偶发失败在 `Locator.count: Execution context
        was destroyed, most likely because of a navigation`：`goto(wait_until=
        "commit")` 只保证「开始收到响应」，此时抖音还在做整页替换，任何定位器调用
        都可能落在一个刚被销毁的 execution context 上。这类异常是瞬时的（下一次
        轮询就好了），当成「暂时看不到」才对；当成失败会把一条本来能发出去的消息
        判死。
        """
        try:
            count = min(locator.count(), 100)
        except PlaywrightError:
            return []
        visible = []
        for index in range(count):
            try:
                node = locator.nth(index)
                if node.is_visible():
                    visible.append(node)
            except PlaywrightError:
                continue
        return visible

    def _wait_document_ready(self, page, stop, pause, timeout_ms=None):
        """等文档真的可交互（readyState >= interactive），避免刚 commit 就操作 DOM。"""
        window = self.timeout_ms if timeout_ms is None else min(self.timeout_ms, timeout_ms)
        deadline = time.monotonic() + window / 1000

        def ready():
            try:
                return page.evaluate("() => document.readyState") in ("interactive", "complete")
            except PlaywrightError:
                return False

        return bool(self._poll(page, ready, stop, pause, timeout_ms=int(window)))

    def _one(self, locator, description):
        visible = self._visible(locator)
        if len(visible) != 1:
            raise ValueError("{}应唯一可见，当前 {} 个".format(description, len(visible)))
        return visible[0]

    def _poll(self, page, predicate, stop, pause=None, timeout_ms=None):
        window = self.timeout_ms if timeout_ms is None else min(self.timeout_ms, timeout_ms)
        deadline = time.monotonic() + window / 1000
        # Scanning every frame for a challenge is far heavier than the predicate
        # itself. Keep it responsive but not on every 100 ms tick.
        next_gate = 0.0
        while time.monotonic() < deadline:
            if stop.is_set():
                raise MessageCancelled("私信任务已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
            value = predicate()
            if value:
                self._check_gate(page)
                return value
            now = time.monotonic()
            if now >= next_gate:
                self._check_gate(page)
                next_gate = now + 0.5
            page.wait_for_timeout(100)
        return None

    def _restricted(self, page):
        if self._has_challenge(page):
            # 验证码是页面渲染出来的，可能在 gate 刚检查完的瞬间才变可见
            # （换内核后页面渲染更快，实测踩到过这个窗口）。这里再走一次统一处置：
            # 自动滑块 → 失败转人工接管；真正处理不了才判 needs_human。
            self._check_gate(page)
            if not self._has_challenge(page):
                return None
            return SendOutcome("needs_human", "页面要求验证，请在账号管理中人工处理", halt=True, session_status="needs_human")
        if self._login_visible(page):
            return SendOutcome("needs_human", "登录已失效，请重新登录", halt=True, session_status="expired")
        return None

    def _new_session(self, account, storage, stop, pause):
        # 浏览器可能已被看门狗结束、自己崩掉、或被系统回收。不先确认就往下走，只会稳定抛
        # "Target page, context or browser has been closed"：这类失败秒级返回，触发不了
        # 卡死看门狗，从那一刻起每条都失败直到任务结束（11-26 19:22 起连废 179 条）。
        # restart_browser 会换新的实例标记，看门狗下一轮仍只结束本任务的浏览器。
        if self._browser is None or not self._browser.is_connected():
            self.restart_browser()
        session = self._contexts.get(account.id)
        if session and not session[1].is_closed():
            context, page = session
            if account.id in self._verified_accounts:
                # Same live headless context, same immutable account id, already
                # verified in this run. Re-navigating the home feed cost several
                # seconds per target and added request volume for no identity gain.
                # Target identity is still re-proved per target in _send_once.
                return (context, page), None
        else:
            context = self.service._new_context(
                self._browser, self.saved_states.get(account.id, storage), account_id=account.id
            )
            session_values = self._verified_session_storage.get(account.id)
            if session_values:
                context.add_init_script(
                    "if(location.origin === " + json.dumps(session_values["origin"]) + "){"
                    "for(const [k,v] of Object.entries(" + json.dumps(session_values["values"]) + "))"
                    "sessionStorage.setItem(k,v);}"
                )
            context.set_default_timeout(min(self.timeout_ms, 5000))
            hide_trust_login(context)
            page = context.new_page()
            self._contexts[account.id] = (context, page)

        expected = {"uid": account.uid, "sec_uid": account.sec_uid}
        if not has_authenticated_session(context.cookies([self.origin])):
            context.close()
            return None, SendOutcome("needs_human", "未检测到有效登录态，请重新登录", halt=True, session_status="expired")
        profile, source = self._prove_identity(context, page, expected, stop, pause)
        if not profile:
            context.close()
            return None, SendOutcome(
                "needs_human",
                "当前浏览器账号身份未核实（{}），请重新校验会话".format(source),
                halt=True,
            )
        note = self._record_identity(account, profile)
        if note:
            self._identity_corrections[account.id] = note
        self._contexts[account.id] = (context, page)
        self._verified_accounts.add(account.id)
        return (context, page), None

    def recycle_page(self, account_id: str) -> bool:
        """换掉某个账号的 page，但保留 context（登录态不丢）。

        抖音私信页反复导航到不同目标主页，渲染进程内存只增不减：实测一个实例
        跑了不到 2 小时，单个 renderer 涨到 504MB、另一个 226MB，而同期两路
        自动回复实例合计只有 155MB。内存被页面吃满后 Chrome 会慢到「打开目标
        主页」8 分钟不返回，看门狗只能靠杀浏览器解卡。
        这里只关页面不关 context：Cookie/storage 都挂在 context 上，换页后仍是
        同一登录态，不需要重新扫码；`_verified_accounts` 也保留，不用再验身份。
        """
        session = self._contexts.get(account_id)
        if not session:
            return False
        context, page = session
        try:
            if page is not None and not page.is_closed():
                page.close()
        except Exception:  # noqa: BLE001 - 页面已随进程消失，继续换新页
            pass
        try:
            new_page = context.new_page()
        except Exception:  # noqa: BLE001 - context 也坏了，交给下次 _new_session 重建
            self._contexts.pop(account_id, None)
            return False
        self._contexts[account_id] = (context, new_page)
        return True

    def _prove_identity(self, context, page, expected, stop, pause):
        """(profile, source) for the signed-in account; source explains a miss.

        The stored session is checked first: storage_state already carries
        localStorage ``user_info``, whose uid field is really the sec_uid, so a
        fresh context can prove identity in milliseconds without a navigation.
        Only when that evidence is absent does the page get visited.

        A stored legacy uid (11 digits) no longer forces a page visit: the live
        self-profile request can take 8-11 seconds to arrive here, and making
        every send wait on it was exactly the stall this change removes. The
        stored uid is repaired by the account's session check instead, which is
        a deliberate, user-initiated wait.
        """
        try:
            stored = profile_from_storage_state(context.storage_state())
        except Exception:
            stored = None
        if stored and stored.has_identity and identity_matches(
            {"uid": stored.uid, "sec_uid": stored.sec_uid}, expected
        ):
            return stored, "本地会话"

        observed = []

        def observe(response):
            if "/user/profile/self/" in response.url:
                try:
                    profile = profile_from_payload(response.json(), expected.get("sec_uid", ""))
                    if profile.has_identity:
                        observed.append({"uid": profile.uid, "sec_uid": profile.sec_uid})
                except Exception:
                    pass

        page.on("response", observe)
        try:
            for path in self.IDENTITY_PAGES:
                if stop.is_set():
                    # 停止统一走 MessageCancelled：break 出去会按「身份未核实」返回
                    # needs_human，把一条其实没发出的目标写成「待人工处理」，
                    # 运行记录也会被标成 attention 而不是 stopped。
                    raise MessageCancelled("私信任务已停止")
                try:
                    page.goto(self.origin + path, wait_until="commit", timeout=self.timeout_ms)
                except Exception:
                    continue
                self._wait_document_ready(page, stop, pause)
                self._check_gate(page)
                restriction = self._restricted(page)
                if restriction:
                    return None, restriction.error
                found = self._poll(
                    page,
                    lambda: next((item for item in observed if identity_matches(item, expected)), None),
                    stop,
                    pause,
                    timeout_ms=6000,
                )
                if found:
                    return AccountProfile(uid=found.get("uid", ""), sec_uid=found.get("sec_uid", "")), path
            return None, "本地会话、{} 均未返回本人身份".format("、".join(self.IDENTITY_PAGES))
        finally:
            if not page.is_closed():
                page.remove_listener("response", observe)

    def _record_identity(self, account, profile):
        """Correct a stale uid instead of failing a session that is the same person.

        Older account rows carry an 11-digit legacy uid while the profile
        endpoint answers with a 16-digit one; sec_uid proved it is the same
        account, so the stored uid is repaired and the run continues.
        """
        if not profile.uid or not account.uid or profile.uid == account.uid:
            return ""
        sec_uid = profile.sec_uid or account.sec_uid
        if self.account_store is not None:
            try:
                self.account_store.update_account_identity(account.id, profile.uid, sec_uid)
            except Exception:
                return "账号 UID 与抖音不一致（记录 {}，实际 {}），但未能写回数据库".format(account.uid, profile.uid)
        return "已按 sec_uid 确认是同一账号，UID 由 {} 纠正为 {}".format(account.uid, profile.uid)

    @staticmethod
    def _href_matches(href, target, origin):
        return href_identity(href, target, origin) == "matched"

    def _verify_dialog(self, dialog, target, page=None):
        # The background profile URL does not identify the active chat recipient.
        # Only strong evidence from the header/selected conversation is accepted.
        return evaluate_chat_evidence(collect_chat_evidence(dialog, self._visible), target, self.origin)["ok"]

    def _dialog_failure(self, dialog, target, progress):
        evidence = collect_chat_evidence(dialog, self._visible)
        result = evaluate_chat_evidence(evidence, target, self.origin)
        loading = bool(self._visible(dialog.locator(sel("pm.loading"))))
        has_input = bool(self._visible(dialog.locator(sel("pm.msg_input"))))
        reason = (
            "私信面板仍停留在加载状态，未读取到会话；请检查网络后重试，尚未发送"
            if loading else
            "私信面板仅显示会话列表，尚未进入目标聊天；未输入或发送"
            if not has_input else
            "当前会话身份与目标不匹配，已阻止误发"
            if result["reason"] == "mismatch" else
            "私信窗口已打开，但标题/选中会话未暴露可核对的 UID/SecUID；尚未发送"
        )
        progress("会话诊断：强身份字段 {} 项，匹配 {} 项，冲突 {} 项".format(
            len(evidence), result["matched"], result["conflicts"],
        ))
        # Do not dump page HTML/cookies/chat contents. Only structural allowlisted
        # metadata is stored locally for adapting the actual website DOM.
        if self.origin == DOUYIN_ORIGIN:
            try:
                directory = Path(self.service.config.database_path).parent / "diagnostics"
                directory.mkdir(parents=True, exist_ok=True)
                nodes = dialog.locator(sel("pm.header") + ", " + sel("pm.active"))
                structure = [
                    {"tag": node.evaluate("(el) => el.tagName"),
                     "class": (node.get_attribute("class") or "")[:240],
                     "data-e2e": node.get_attribute("data-e2e") or ""}
                    for node in self._visible(nodes)[:20]
                ]
                path = directory / ("private-message-dialog-" + uuid4().hex[:12] + ".json")
                path.write_text(json.dumps(
                    {"result": result, "loading": loading, "evidence": evidence, "structure": structure},
                    ensure_ascii=False, indent=2,
                ), encoding="utf-8")
                progress("会话结构诊断已保存（不含聊天正文或登录凭据）：{}".format(path))
            except Exception:
                progress("会话结构诊断未写入，目标仍未发送")
        return SendOutcome("failed", reason)

    @staticmethod
    def _probe_network(host: str, port: int = 443) -> dict:
        """独立于浏览器的网络探测，用来区分「浏览器/页面问题」和「本机网络问题」。"""
        out: dict = {}
        try:
            started = time.monotonic()
            socket.getaddrinfo(host, port)
            out["dns_ms"] = int((time.monotonic() - started) * 1000)
        except Exception as error:  # noqa: BLE001 - 探测失败本身就是结论
            out["dns_error"] = "{}: {}".format(type(error).__name__, str(error)[:60])
        try:
            started = time.monotonic()
            probe = socket.create_connection((host, port), timeout=3)
            probe.close()
            out["tcp443_ms"] = int((time.monotonic() - started) * 1000)
        except Exception as error:  # noqa: BLE001
            out["tcp443_error"] = "{}: {}".format(type(error).__name__, str(error)[:60])
        return out

    def _probe_proxy(self, account_id: str = "") -> dict:
        """账号实际走的代理能不能连上：直连 DNS/TCP 正常但代理挂了，goto 一样会卡死。"""
        out: dict = {}
        try:
            address = self.service.proxy_for(account_id or "")
        except Exception as error:  # noqa: BLE001
            out["proxy_error"] = "{}: {}".format(type(error).__name__, str(error)[:60])
            return out
        if not address:
            out["proxy"] = "direct"
            return out
        parsed = urlsplit(address if "://" in address else "http://" + address)
        host = parsed.hostname or ""
        default_port = 1080 if parsed.scheme.startswith("socks") else 8080
        port = parsed.port or default_port
        out["proxy"] = "{}:{}".format(host, port)   # 不带账号密码，日志可外发
        try:
            started = time.monotonic()
            probe = socket.create_connection((host, port), timeout=3)
            probe.close()
            out["proxy_tcp_ms"] = int((time.monotonic() - started) * 1000)
        except Exception as error:  # noqa: BLE001
            out["proxy_tcp_error"] = "{}: {}".format(type(error).__name__, str(error)[:60])
        return out

    def _goto_diagnostics(self, page, url: str, error: BaseException, elapsed: float, account_id: str = "") -> dict:
        """goto 失败时的现场快照。

        只收集不会二次阻塞的信息：页面 URL / 浏览器连接状态 / 独立 DNS+TCP 探测。
        刻意不调 page.title() / page.evaluate()——页面卡住时它们会再挂一遍超时。
        """
        diag = {
            "url": url[:200],
            "error": "{}: {}".format(type(error).__name__, str(error)[:160]),
            "elapsed_s": round(elapsed, 1),
            "timeout_ms": self.timeout_ms,
        }
        try:
            diag["cur_url"] = page.url[:200]
        except Exception as exc:  # noqa: BLE001
            diag["cur_url"] = "unavailable:{}".format(type(exc).__name__)
        try:
            browser = page.context.browser
            diag["browser_connected"] = bool(browser.is_connected()) if browser else None
        except Exception:  # noqa: BLE001
            diag["browser_connected"] = None
        host = urlsplit(url).hostname or "www.douyin.com"
        diag.update(self._probe_network(host))
        diag.update(self._probe_proxy(account_id))
        return diag

    def _record_goto_failure(
        self, page, url: str, error: BaseException, elapsed: float, progress, account_id: str = ""
    ) -> None:
        """把 goto 失败的现场落盘；界面只留一句人话（技术细节进文件）。"""
        diag = self._goto_diagnostics(page, url, error, elapsed, account_id=account_id)
        # 以前这里把 url、耗时、DNS、代理、连接状态整串打进界面日志，普通用户只看到
        # 一屏看不懂的字，真正要排查时又已被后续日志刷掉。现在细节只进诊断文件。
        progress("打开目标主页没有响应，正在保存现场信息（这条会自动重试）")
        if self.origin != DOUYIN_ORIGIN:
            return
        try:
            directory = Path(self.service.config.database_path).parent / "diagnostics"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / ("private-message-goto-" + uuid4().hex[:12] + ".json")
            path.write_text(json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8")
            progress("现场已保存：{}".format(path))
        except Exception:  # noqa: BLE001 - 诊断写不进去也不能影响主流程
            pass

    def _recover_navigation(
        self, page, url: str, stop, pause, timeout_ms: int = 0, allow_any_origin: bool = False
    ) -> bool:
        """goto 卡在 commit 时的兜底：改用 CDP 导航，再轮询等 URL 就位。

        抖音偶发「响应迟迟不 commit」（代理慢 / 服务端限速 / HTTP2 连接卡住），
        这时 Playwright 的 goto 会一直等到超时，而浏览器本身还能跳过去。
        CDP 的 Page.navigate 不参与 Playwright 的导航等待，实测能在这种状态下把页面推过去；
        CDP 不可用时退回脚本跳转。返回 True 表示已经到这个地址。
        """
        if stop is not None and stop.is_set():
            return False
        # 只在真·抖音上做这套兜底：本地测试/自建服务走不到"慢 commit"，
        # 兜一次要多等 8 秒，会把测试和本地验证拖成龟速。
        if not allow_any_origin and self.origin != DOUYIN_ORIGIN:
            return False
        wait_ms = timeout_ms or max(8000, min(self.timeout_ms, 20000))
        started = False
        try:
            cdp = page.context.new_cdp_session(page)
            try:
                cdp.send("Page.navigate", {"url": url})
                started = True
            finally:
                try:
                    cdp.detach()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 - 老内核 / 页面已关
            started = False
        if not started:
            try:
                page.evaluate("(u) => { window.location.href = u; }", url)
            except Exception:  # noqa: BLE001 - 上一个导航还没结束 / 上下文已销毁
                return False
        deadline = time.monotonic() + wait_ms / 1000.0
        while time.monotonic() < deadline:
            try:
                if str(page.url or "").startswith(url):
                    return True
            except Exception:  # noqa: BLE001
                return False
            try:
                page.wait_for_timeout(150)
            except Exception:  # noqa: BLE001
                return False
        return False

    def _classify_unreachable(self, page) -> SendOutcome:
        """私信按钮找不到时做分类，**只在有明确证据时**判目标侧终态。

        实测（2026-11-14）抖音被限速/降级时会返回只剩导航栏的空壳页
        （body 只有 104~114 字符），此时既没有「用户不存在」也没有「未开放私信」。
        那种情况下判成终态会把一个正常用户永久标成「已注销」，彻底发不了；
        所以空壳先等一下让页面渲染，仍拿不到证据就返回 failed 交给重试。
        """
        body = ""
        for wait_ms in (0, 1500):
            if wait_ms:
                try:
                    page.wait_for_timeout(wait_ms)
                except Exception:  # noqa: BLE001
                    pass
            try:
                body = page.locator("body").inner_text(timeout=2000)
            except Exception:  # noqa: BLE001
                body = ""
            if len(body) >= 150:
                break
        if "用户不存在" in body or "账号已注销" in body or "该用户不存在" in body:
            return SendOutcome("gone", "目标账号已注销（页面显示「用户不存在」），无法发送")
        for marker in ("未开放私信", "私密账号", "仅互关", "关注后才能"):
            if marker in body:
                return SendOutcome(
                    "private", "对方已关闭私信或为私密账号（{}），无法发送".format(marker)
                )
        if len(body) >= 150:
            # 页面渲染完整（有用户资料/作品）却确实没有私信按钮 → 对方关闭了私信。
            return SendOutcome(
                "private", "对方主页没有「私信」按钮（已关闭私信或私密账号），无法发送"
            )
        # 空壳/未渲染完（多半是限速降级）：按可重试失败处理，不判终态。
        return SendOutcome(
            "failed", "目标未开放私信或未找到私信按钮（页面可能未加载完整，可重试）"
        )

    def _prepare_dialog(self, page, stop, pause, progress):
        """One UI-only reopen for the observed list-only IM initialization race.

        This never retries a message submission. Unknown close controls and
        login/challenge UI fail closed rather than clicking guessed elements.
        """
        dialogs = page.locator(sel("pm.dialog"))
        dialog = self._one(dialogs, "私信会话")
        # A list-only panel never grows the editor, so waiting the full validation
        # timeout (45 s) only delays the single reopen that fixes it.
        timeout = self.timeout_ms
        self.timeout_ms = min(timeout, 8000)
        try:
            ready = self._poll(page, lambda: self._visible(dialog.locator(sel("pm.msg_input"))), stop, pause)
        finally:
            self.timeout_ms = timeout
        if ready:
            return dialog
        if self._visible(dialog.locator(sel("pm.loading"))):
            return dialog
        controls = self._visible(dialog.locator(sel("pm.titlebar")))
        if len(controls) != 2:
            return dialog
        progress("私信只打开了会话列表，重新打开目标聊天一次；未输入或发送")
        self._check_gate(page)
        pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
        controls[-1].click()
        if not self._poll(page, lambda: not self._visible(dialogs), stop, pause):
            return self._one(dialogs, "私信会话")
        buttons = page.get_by_role("button", name="私信", exact=True)
        self._one(buttons, "私信按钮").click()
        if not self._poll(page, lambda: self._visible(dialogs), stop, pause):
            raise ValueError("重新打开目标聊天失败；未输入或发送")
        dialog = self._one(dialogs, "私信会话")
        self._poll(page, lambda: self._visible(dialog.locator(sel("pm.msg_input"))), stop, pause)
        return dialog

    def send(self, account, storage, snapshot, before_dispatch, stop, pause, progress):
        self._attempt = {"dispatched": False, "verification_count": 0}
        current_storage = storage

        def gate(page):
            if self._has_challenge(page):
                self._attempt["verification_count"] += 1
                if self._attempt["verification_count"] > 2:
                    raise VerificationRequired("验证码反复出现，已停止当前任务，请人工检查账号")
                self._phase("处理验证码")
                self._resolve_verification(account, page, stop, pause, progress)
            if self._login_visible(page):
                raise VerificationRequired("登录已失效，请在账号管理中重新登录")

        self._active_gate = gate
        try:
            while True:
                try:
                    return self._send_once(account, current_storage, snapshot, before_dispatch, stop, pause, progress)
                except VerificationRestart as restart:
                    self._replace_verified_session(account.id, restart.storage)
                    if self._attempt["dispatched"]:
                        return SendOutcome("unknown", "提交后出现验证码，已完成验证但发送结果仍需人工核实；不会重发", halt=True)
                    current_storage = restart.storage
                    progress("验证完成，重新准备当前未提交消息（不会重复发送）")
                except VerificationRequired as error:
                    return SendOutcome(
                        "unknown" if self._attempt["dispatched"] else "needs_human",
                        str(error), halt=True, session_status="needs_human",
                    )
        finally:
            self._active_gate = None
            self._attempt = None

    def reset_session(self, account_id: str) -> None:
        """关掉该账号缓存的浏览器会话，下次发送时重建。

        goto 连续超时时，页面/连接可能已经卡死（实测 cur_url 一直停在同一个
        地址不动）；不重建的话重试还在同一个死页面上，必然再次超时。
        """
        self._verified_accounts.discard(account_id)
        session = self._contexts.pop(account_id, None)
        if session:
            try:
                session[0].close()
            except Exception:  # noqa: BLE001 - 关闭失败也要清掉引用
                pass

    def _replace_verified_session(self, account_id, storage):
        self._verified_accounts.discard(account_id)
        session = self._contexts.pop(account_id, None)
        if session:
            try:
                session[0].close()
            except Exception:
                pass
        self.saved_states[account_id] = storage

    def _send_once(self, account, storage, snapshot, before_dispatch, stop, pause, progress):
        validate_message(snapshot["message"])
        dispatched = False
        try:
            # Verify sender again for every target; a visible browser may be logged
            # out or switched manually even while a cached context still exists.
            self._phase("准备浏览器会话")
            session, failure = self._new_session(account, storage, stop, pause)
            if failure:
                return failure
            context, page = session
            # 私信这条链路对时延敏感（发送确认有硬超时），画面用低频截图，不开屏幕流。
            # 截图点必须放在「页面已经有内容」之后：在这里截到的是还没导航的
            # about:blank，一张纯白图，大屏从此就停在白屏上（画面只有一帧）。
            correction = self._identity_corrections.pop(account.id, "")
            if correction:
                progress(correction)
            pause.checkpoint(stop)
            target = dict(snapshot)
            identifier = str(target.get("sec_uid") or target.get("uid") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
                return SendOutcome("failed", "目标标识缺失或格式不正确")
            profiles = []

            def observe_profile(response):
                if "/user/profile/other/" in response.url:
                    try:
                        profile = profile_from_payload(response.json())
                        profiles.append({"uid": profile.uid, "sec_uid": profile.sec_uid})
                    except Exception:
                        pass

            page.on("response", observe_profile)
            try:
                path = "/user/" if target.get("sec_uid") else "/user/profile/"
                profile_url = self.origin + path + quote(identifier, safe="")
                goto_started = time.monotonic()
                self._phase("打开目标主页", profile_url)
                try:
                    page.goto(profile_url, wait_until="commit", timeout=self.timeout_ms)
                except Exception as goto_error:
                    # 先兜一次脚本跳转：真机上有相当一部分是「响应迟迟不 commit」，
                    # 页面本身没坏；兜失败再记录现场并抛出（上层会转 failed 重试）。
                    if self._recover_navigation(page, profile_url, stop, pause):
                        progress("[私信] 主页首次跳转超时，已改用脚本跳转接管，继续执行")
                    else:
                        self._record_goto_failure(
                            page, profile_url, goto_error,
                            time.monotonic() - goto_started, progress,
                            account_id=account.id,
                        )
                        raise
                # commit 只代表开始收到响应；抖音是 SPA，整页替换期间任何定位器调用
                # 都可能撞上已销毁的 execution context。先等文档可交互再判断。
                self._phase("等待主页加载")
                self._wait_document_ready(page, stop, pause)
                self._check_gate(page)
                restriction = self._restricted(page)
                if restriction:
                    return restriction
                # 主页已经画出来了：这里补一帧，大屏的私信任务画面才有内容。
                # 一帧只花几百毫秒，放在等接口之前，不挤占发送确认的时间窗。
                capture_frame("private", page, min_interval=1.5)
                self._phase("确认目标身份")
                profile = self._poll(page, lambda: next((p for p in profiles if identity_matches(p, target)), None), stop, pause)
                if not profile:
                    return SendOutcome("failed", "主页接口未确认目标 UID/SecUID，已阻止发送")
                for field in ("uid", "sec_uid"):
                    target[field] = target.get(field) or profile.get(field)
            finally:
                page.remove_listener("response", observe_profile)
            buttons = page.get_by_role("button", name=sel("pm.entry_label"), exact=True)
            self._phase("查找私信入口")
            if not self._poll(page, lambda: self._visible(buttons), stop, pause):
                # 找不到私信按钮 = 目标侧终态（账号注销 / 关闭私信）。
                # 返回专用状态而不是 failed：failed 会被自动重试重新排队，白耗配额和时间。
                unreachable = self._classify_unreachable(page)
                progress("目标不可达：{}".format(unreachable.error))
                return unreachable
            self._phase("打开私信会话")
            self._one(buttons, "私信按钮").click()
            dialogs = page.locator(sel("pm.dialog"))
            self._phase("等待会话窗口")
            if not self._poll(page, lambda: self._visible(dialogs), stop, pause, timeout_ms=20000):
                # 真机实测约 1/3 次「点了没反应」：点击被页面渲染或浮层吃掉。
                # 只在面板**完全没出现**时才补点一次；面板已存在（只是不可见）
                # 说明其实已经打开了，再点会把面板切关掉。
                if dialogs.count() == 0:
                    progress("私信入口第一次点击后没有出现会话窗口，补点一次；未输入或发送")
                    self._check_gate(page)
                    if self._poll(page, lambda: self._visible(buttons), stop, pause, timeout_ms=8000):
                        try:
                            self._one(buttons, "私信按钮").click()
                        except PlaywrightError:
                            pass
                if not self._poll(page, lambda: self._visible(dialogs), stop, pause, timeout_ms=20000):
                    return SendOutcome("failed", "私信会话窗口未出现（已补点一次，仍未打开）")
            dialog = self._prepare_dialog(page, stop, pause, progress)
            self._phase("确认会话对象")
            if not self._poll(page, lambda: self._verify_dialog(dialog, target, page), stop, pause):
                return self._dialog_failure(dialog, target, progress)
            # 会话窗口已确认是目标本人：再补一帧，大屏能看到「正在给谁发、发什么」。
            capture_frame("private", page, min_interval=1.5)
            editor = self._one(dialog.locator(sel("pm.editor")), "消息输入框")
            self._check_gate(page)
            expected = normalize_message(snapshot["message"])
            # 记下「发之前面板上本来就有几处失败标记」：历史消息里挂着的
            # 「重新发送」不能算到这一条头上。正文本身也从标记统计里剔掉。
            failure_baseline = self._panel_failure_state(dialog, expected)[2]
            self._phase("输入私信内容")
            editor.fill(snapshot["message"])
            if normalize_message(editor.inner_text()) != expected:
                # Rich-text editors occasionally swallow fill(). Retype once through
                # the keyboard and re-check; still zero submissions at this point.
                editor.click()
                editor.press("Control+A")
                editor.press("Delete")
                page.keyboard.insert_text(snapshot["message"])
                if normalize_message(editor.inner_text()) != expected:
                    return SendOutcome("failed", "输入内容与发送计划不一致")
            self._check_gate(page)
            restriction = self._restricted(page)
            if restriction:
                return restriction
            conversation_id = dialog.get_attribute("data-conversation-short-id") or dialog.get_attribute("data-conversation-id") or ""
            responses = []

            def capture(response):
                parsed = urlsplit(response.url)
                host = parsed.hostname or ""
                allowed_host = host == urlsplit(self.origin).hostname or host.endswith(".douyin.com")
                if allowed_host and response.request.method == "POST" and re.search(r"/message/send/?$", parsed.path):
                    responses.append(response)
                    self._dump_receipt(response, progress)

            send_buttons = self._visible(dialog.locator(sel("pm.send_btn")))
            if len(send_buttons) > 1:
                return SendOutcome("failed", "发送按钮不唯一")
            page.on("response", capture)
            try:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
                self._check_gate(page)
                if (not self._verify_dialog(dialog, target, page)
                        or normalize_message(editor.inner_text()) != expected):
                    return SendOutcome("failed", "提交前会话目标或正文发生变化")
                before_dispatch()
                dispatched = True
                self._attempt["dispatched"] = True
                self._phase("点击发送")
                if send_buttons:
                    send_buttons[0].click()
                else:
                    editor.press("Enter")  # exactly once, never click-then-Enter retry
                # Check receipt before challenge handling: an accepted message must
                # remain confirmed even if a later action opens verification UI.
                active_gate, self._active_gate = self._active_gate, None
                self._phase("等待发送回执")
                try:
                    self._poll(page, lambda: responses or self._has_challenge(page), stop)
                finally:
                    self._active_gate = active_gate
                if not responses:
                    self._check_gate(page)
                    return SendOutcome("unknown", "已提交但未收到发送回执；请人工核实，不自动重发", halt=True)
                decisions = [
                    (item, request_matches(item.request, target, snapshot["message"], conversation_id))
                    for item in responses
                ]
                matching = [item for item, verdict in decisions if verdict is True]
                undecided = [item for item, verdict in decisions if verdict is None]
                if not matching and len(undecided) == 1 and len(responses) == 1:
                    # Binary body: one click produced exactly one /message/send
                    # response, so attribute it and let the payload decide success.
                    matching = undecided
                    progress("请求体为二进制协议，按本次单条 /message/send 回执关联目标；成败仍以响应体为准")
                if len(matching) != 1:
                    return SendOutcome("unknown", "回执未唯一关联目标/正文（含未支持的二进制协议），请人工核实", halt=True)
                response = matching[0]
                payload = None
                try:
                    payload = response.json()
                except Exception:
                    # Some bodies carry a prefix before the JSON object; the reference
                    # tool also extracts with a regex before parsing.
                    try:
                        found = re.search(r"\{.*\}", response.text(), re.S)
                        payload = json.loads(found.group(0)) if found else None
                    except Exception:
                        payload = None
                if isinstance(payload, dict):
                    outcome = decode_send_receipt(response.status, payload)
                elif "protobuf" in (response.headers.get("content-type") or "").lower():
                    try:
                        body = response.body()
                    except Exception:
                        body = b""
                    outcome = decode_binary_receipt(response.status, body)
                else:
                    # Unreadable body that is not the known protobuf contract keeps
                    # the original fail-closed result instead of counting as sent.
                    outcome = decode_send_receipt(response.status, None)
                if outcome.state != "sent":
                    # A verification response/UI is not permission to replay send.
                    self._check_gate(page)
            finally:
                page.remove_listener("response", capture)
            if outcome.state == "sent":
                # 平台把「重新发送」挂到面板上比 HTTP 回执晚几百毫秒到 2 秒：
                # 回执一到就读面板，等于在面板还没渲染完时下结论，会把「其实没送达」
                # 判成 sent；而 sent 不再重发，客户就永远收不到。所以这里给一小段
                # 观察窗口（有标记立刻返回，没标记才等满）。
                failure_marker = self._wait_panel_failure(
                    dialog, failure_baseline, expected, page, stop
                )
                if failure_marker:
                    # 接口说成功、面板却挂了「重新发送」：以面板为准，这条没送达。
                    # 不自动重发（容易连着发两条一样的），交给人工重置判断。
                    progress(
                        "发送回执为成功，但会话面板出现「{}」，判定为未送达。".format(
                            failure_marker
                        )
                    )
                    outcome = SendOutcome(
                        "failed", "面板显示「{}」，消息未送达".format(failure_marker)
                    )
                else:
                    # 送出之后截一帧（气泡已经在面板上），这是大屏最有信息量的一帧；
                    # 截完再关面板，否则下一帧就只剩主页了。
                    capture_frame("private", page, min_interval=1.5)
                    # Close the conversation first, like the reference tool: the next
                    # target then starts from a clean panel instead of a stale chat.
                    self._close_chat_panel(page, dialog)
                    self._run_actions(
                        page, target, snapshot.get("actions", {}), outcome, stop, pause,
                        progress, account,
                    )
            return outcome
        except (MessageCancelled, VerificationRestart, VerificationRequired):
            raise
        except Exception as error:
            return SendOutcome("unknown" if dispatched else "failed", str(error).splitlines()[0][:240], halt=dispatched)

    def _dump_receipt(self, response, progress):
        """Opt-in evidence capture for adapting a changed /message/send contract.

        Enabled only through DYOPS_PM_DIAG=1. Stores structure, never cookies or
        message text, so a real sample can be inspected without leaking accounts.
        """
        if os.environ.get("DYOPS_PM_DIAG") != "1":
            return
        try:
            raw, raw_bytes = _request_body(response.request)
            try:
                parsed = json.loads(raw)
                shape = sorted(parsed)[:40] if isinstance(parsed, dict) else [type(parsed).__name__]
            except (ValueError, TypeError):
                shape = ["non-json", "body_bytes={}".format(len(raw_bytes))]
            head = ""
            try:
                head = response.text()[:512]
            except Exception:
                head = ""
            body_hex = ""
            try:
                body_hex = response.body()[:256].hex()
            except Exception:
                body_hex = ""
            directory = Path(self.service.config.database_path).parent / "diagnostics"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / ("message-send-{}.json".format(uuid4().hex[:12]))
            path.write_text(json.dumps({
                "url": response.url, "status": response.status,
                "content_type": response.headers.get("content-type", ""),
                "request_fields": shape, "body_bytes": len(raw_bytes),
                "body_decodes_as_utf8": bool(raw), "response_head": head,
                "response_hex_first_256": body_hex,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            progress("发送回执诊断已保存（不含正文与凭据）：{}".format(path))
        except Exception:
            progress("发送回执诊断未写入；不影响发送结果判定")

    POST_HREF_RE = re.compile(r"(?:^|/)(?:video|note)/(\d+)")
    POST_MODAL_RE = re.compile(r"[?&]modal_id=(\d+)")
    POST_ID_ATTRS = ("data-aweme-id", "data-awemeid", "data-item-id", "data-id")

    @staticmethod
    def _post_item_selectors():
        """作品列表的候选选择器。

        运行时要现取：类属性在模块导入时求值，那时选择器表还没装好。
        """
        return (
            sel("pm.post_item_1"),
            sel("pm.post_item_2"),
            sel("pm.post_item_3"),
            sel("pm.post_item_4"),
        )

    # 点赞/收藏只从最新这几条作品里随机挑一条，不往下翻。
    RECENT_POST_COUNT = 3
    # 最多看主页顶部这几格：留一点余量，跳过置顶合集/广告位，但绝不滚动加载。
    RECENT_SCAN_LIMIT = 6

    @classmethod
    def _post_target(cls, href):
        """Resolve one profile link to ("video" | "note", id) or None.

        Profile grids link to /video/<id> for videos and /note/<id> for image
        posts; some builds only carry the id in ?modal_id=. All three forms are
        accepted so a first item that is not a plain video link still resolves.
        """
        if not href:
            return None
        found = cls.POST_HREF_RE.search(href)
        if found:
            return ("note" if "note/" in found.group(0) else "video"), found.group(1)
        found = cls.POST_MODAL_RE.search(href)
        if found:
            return "video", found.group(1)
        return None

    @classmethod
    def _item_post_target(cls, item):
        try:
            target = cls._post_target(item.get_attribute("href"))
            if target:
                return target
            for name in cls.POST_ID_ATTRS:
                value = item.get_attribute(name)
                if value and re.fullmatch(r"\d+", value):
                    return "video", value
            inner = item.locator(sel("pm.post_link")).first
            if inner.count():
                return cls._post_target(inner.get_attribute("href"))
        except Exception:
            return None
        return None

    @classmethod
    def _post_candidates(cls, locator, want=None, scan=None):
        """Collect up to `want` posts from the top of the profile grid.

        Only the first `scan` grid cells are inspected: the newest posts sit at
        the top, so there is no scrolling and no lazy-load wait. Unusable cells
        (collection links, ads, anchors whose href is filled in later) are
        skipped rather than aborting the whole action.
        """
        want = want or cls.RECENT_POST_COUNT
        scan = scan or cls.RECENT_SCAN_LIMIT
        found = []
        seen = set()
        for index in range(min(locator.count(), scan)):
            item = locator.nth(index)
            try:
                if not item.is_visible():
                    continue
            except Exception:
                continue
            target = cls._item_post_target(item)
            if not target or target[1] in seen:
                continue
            seen.add(target[1])
            found.append(target)
            if len(found) >= want:
                break
        return found

    def _recent_posts(self, page, stop, pause):
        """Newest posts visible at the top of the profile, without scrolling."""
        combined = page.locator(", ".join(self._post_item_selectors()))
        found = self._poll(
            page,
            lambda: self._post_candidates(combined),
            stop,
            pause,
        )
        if found:
            return found
        # A virtualised grid can still be filling in after the first sweep; one
        # extra pass per selector covers late rendering without another full wait.
        for selector in self._post_item_selectors():
            found = self._post_candidates(page.locator(selector))
            if found:
                return found
        return []

    @staticmethod
    def _recent_post_reason(page):
        """Report what the grid actually contained, so a miss stays diagnosable."""
        try:
            total = page.locator(sel("pm.post_count")).count()
        except Exception:
            total = 0
        if not total:
            try:
                # The container itself is the render signal: an absent container
                # means the profile never painted, an empty one means no posts.
                rendered = page.locator(sel("pm.post_list")).count() > 0
            except Exception:
                rendered = False
            return "这个号没有能点开的作品" if rendered else "主页没加载出来，找不到作品"
        samples = []
        try:
            anchors = page.locator(sel("pm.post_links"))
            for index in range(min(anchors.count(), 3)):
                href = anchors.nth(index).get_attribute("href")
                if href:
                    samples.append(href[:48])
        except Exception:
            samples = []
        detail = "作品项 {} 个".format(total)
        detail += ("，链接样例 " + " / ".join(samples)) if samples else "，作品项内没有可解析的链接或作品 ID"
        return "作品地址未识别（{}）".format(detail)

    def _open_recent_post(self, page, target, stop, pause):
        """Open one of the author's newest posts, picked at random.

        Follow -> dm -> open one recent post -> like/collect, matching the
        reference pipeline. Only the top few cells are read, so the action stays
        fast instead of paging down to the very first published post.
        Returns (url, kind, reason); kind drives the button set.
        """
        identifier = str(target.get("sec_uid") or target.get("uid") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            return None, "", "目标标识缺失或格式不正确"
        path = "/user/" if target.get("sec_uid") else "/user/profile/"
        url = self.origin + path + quote(identifier, safe="")
        candidates, reason = [], ""
        # The grid is client-rendered, and a slow first paint used to cost the
        # whole like/collect pair ("主页未渲染完成"). One reload is a cheap
        # second chance. A profile that really has no posts reports an empty
        # grid, so it is not retried — that would only waste a full timeout.
        for attempt in (1, 2):
            try:
                if attempt == 1:
                    try:
                        page.goto(url, wait_until="commit", timeout=self.timeout_ms)
                    except Exception:
                        # 同 _send_once：先试脚本跳转，成功就不算这次失败
                        if not self._recover_navigation(page, url, stop, pause):
                            return None, "", "用户主页打开失败"
                else:
                    page.reload(wait_until="commit", timeout=self.timeout_ms)
            except Exception:
                return None, "", "用户主页打开失败"
            self._wait_document_ready(page, stop, pause)
            self._check_gate(page)
            restriction = self._restricted(page)
            if restriction:
                return None, "", restriction.error
            # Waiting for the container first keeps the scan from reading an
            # empty shell.
            try:
                page.wait_for_selector(sel("pm.post_list"), timeout=self.timeout_ms)
            except Exception:
                pass
            candidates = self._recent_posts(page, stop, pause)
            if candidates:
                break
            reason = self._recent_post_reason(page)
            # 只有「主页容器本身都不存在」（真的没渲染出来）才值得 reload 一次；
            # 「有容器但没作品」重试也没用。原来比较的是「主页未渲染完成，无法定位作品」，
            # 而 _recent_post_reason 从来不返回这句话 —— 整个 reload 分支是死代码，
            # 首屏没渲染时点赞/收藏会被直接跳过并记成「主页没加载出来」。
            try:
                painted = page.locator(sel("pm.post_list")).count() > 0
            except Exception:  # noqa: BLE001 - 读不到就按已渲染处理，不再 reload
                painted = True
            if painted:
                break
        if not candidates:
            return None, "", reason
        kind, post_id = self.rng.choice(candidates)
        try:
            page.goto(self.origin + "/" + kind + "/" + post_id,
                      wait_until="commit", timeout=self.timeout_ms)
        except Exception:
            return None, "", "未能打开作品"
        return page.url, kind, ""

    def _close_chat_panel(self, page, dialog):
        """Close the chat panel like the reference tool's closeImPage click.

        Leaving it open made the next target reuse a stale conversation and burn a
        full initialization cycle.
        """
        for selector in (
            sel("pm.close_primary"),
            sel("pm.close_secondary"),
        ):
            try:
                button = page.locator(selector).first
                if button.count() and button.is_visible():
                    button.click(timeout=2000)
                    return True
            except Exception:
                continue
        return False

    DONE_STATES = (
        "true", "active", "followed", "collected",
        "video-player-is-digged", "video-player-digged", "video-player-collected",
    )
    PENDING_STATES = (
        "false", "inactive", "unfollowed",
        "video-player-no-digged", "video-player-no-collect",
        "video-player-not-collect", "video-player-no-collected",
    )
    FOLLOW_DONE_LABELS = ("已关注", "互相关注")
    FOLLOW_PENDING_LABELS = ("关注", "+ 关注")

    def _wait_control(self, page, selectors, stop, pause, timeout_ms=10000):
        """Wait for an action control to render.

        The profile page needs ~5 s before the follow button exists, and the post
        page mounts its action bar asynchronously; a one-shot check always missed
        both and reported "Unable to confirm" for actions that never ran.
        """
        def find():
            for selector in selectors:
                visible = self._visible(page.locator(selector))
                if visible:
                    return visible[0]
            return None

        return self._poll(page, find, stop, pause, timeout_ms=timeout_ms)

    def _bar_control(self, page, action):
        """Fallback control from the post page's bottom action bar.

        That bar carries no data-e2e on the like/collect items: only the share
        button is tagged, so the siblings are addressed by position
        (like=1, comment=2, collect=3).
        """
        share = page.locator(sel("pm.share_icon"))
        if not self._visible(share):
            return None
        index = 1 if action == "like" else 3
        return share.locator("xpath=..").locator("xpath=./*[{}]".format(index))

    @staticmethod
    def _control_state(control):
        """(state, label, counter) for one action control.

        `counter` is the numeric text next to like/collect; it is the only proof
        available on the bottom bar, where the elements carry no state attribute.
        """
        state = ""
        for attribute in ("data-e2e-state", "aria-pressed", "data-state"):
            try:
                state = state or (control.get_attribute(attribute) or "")
            except Exception:
                continue
        try:
            label = (control.inner_text() or "").strip()
        except Exception:
            label = ""
        found = re.search(r"\d[\d,]*", label)
        return state, label, (found.group(0) if found else None)

    @classmethod
    def _control_changed(cls, control, before_state, before_counter, action):
        """True once the control reports the action as done.

        Like/collect on the current post page expose no state attribute, so the
        counter next to the icon is the observable: it moves by one when the
        click actually reached the server, and stays put when it did not.
        """
        try:
            state, label, counter = cls._control_state(control)
        except Exception:
            return False
        if action == "follow":
            return state in cls.DONE_STATES or label in cls.FOLLOW_DONE_LABELS
        if before_counter is not None and counter is not None and counter != before_counter:
            return True
        return state in cls.DONE_STATES

    @classmethod
    def _action_verdict(cls, action, receipts):
        """Verdict from the network receipt, or "" when nothing was captured."""
        if not receipts:
            return ""
        response = receipts[0]
        if response.status in (401, 403, 429):
            # Douyin answers a rate-limited follow with 403 and a captcha image.
            return "触发验证（验证码），未执行"
        try:
            payload = response.json()
        except Exception:
            payload = None
        if isinstance(payload, dict) and payload.get("status_code") not in (None, 0):
            return "接口拒绝（status_code={}）".format(payload.get("status_code"))
        # 接口 200 = 这次点赞/收藏确实写进去了；用动作本身说话，别再让用户读「接口已确认」。
        return {"like": "已点赞", "favorite": "已收藏"}.get(action, "已完成")

    FOLLOW_MAX_ROUNDS = 3
    # Clicking a freshly hydrated button can stall past the 5 s context default
    # without failing; give the click room before treating it as "no reaction".
    CLICK_TIMEOUT_MS = 15000

    def _settle_control(self, page, stop, pause, seconds=(1.6, 2.4)):
        """Wait for the page to hydrate before clicking a control.

        Douyin ships the follow button inside the server-rendered HTML and binds
        its click handler only after hydration. A click in that window produces
        no network request at all -- which is exactly the "clicked, unconfirmed"
        that the follow action used to report for every target.
        """
        page.wait_for_timeout(int(self.rng.uniform(*seconds) * 1000))
        pause.checkpoint(stop)

    def _panel_failure_state(self, dialog, ignore_text=""):
        """数一数面板上出现了几次失败标记，返回 (marker, 该标记次数, 所有标记总次数)。

        必须**排除本次发送的正文**：运营完全可能发一句「刚才发送失败了吗？」，
        那串字就躺在面板 DOM 里。而且它有两种位置——提交前在输入框里，提交后
        变成气泡——只盯输入框是堵不住的（2026-10-30 真机：发送后编辑框已清空，
        正文变成气泡，于是回执成功、消息真发出去了，却被自己的正文判成失败）。
        所以按「我们要发的这段文字」**全部**剔除：同一个号给同一个目标发两次
        相同正文时，面板里会有两份该文本，只剔一份还会剩一份误判成失败。

        第三个返回值是「所有标记出现次数之和」。baseline 必须用总数比较：
        只看单个标记的最大次数，会让「历史挂 1 个重新发送 + 本次新挂 1 个发送失败」
        被算成没变化（两者各 1 次），真失败被判成功、永不重发。
        """
        try:
            text = dialog.inner_text(timeout=1200)
        except Exception:
            return "", 0, 0
        packed = "".join(str(text or "").split())
        ignored = "".join(str(ignore_text or "").split())
        if ignored:
            packed = packed.replace(ignored, "")
        try:
            editor = dialog.locator(sel("pm.msg_input"))
            if editor.count():
                editor_text = "".join(str(editor.first.inner_text(timeout=500) or "").split())
                if editor_text:
                    packed = packed.replace(editor_text, "")
        except Exception:
            pass
        best, best_count, total = "", 0, 0
        for marker in SEND_FAILURE_PANEL_MARKERS:
            count = packed.count(marker)
            total += count
            if count > best_count:
                best, best_count = marker, count
        return best, best_count, total

    def _wait_panel_failure(self, dialog, baseline=None, ignore_text="", page=None, stop=None):
        """回执成功后，再给面板一点时间把「重新发送」挂出来。

        为什么必须有这一步：平台把失败标记挂到气泡上是在 HTTP 回执之后（实测
        几百毫秒到 2 秒）。回执一到就读面板，等于在面板没渲染完时下结论 ——
        会把「接口 200、实际没送达」判成 sent，而 sent 不再重发，客户永远收不到。
        有标记立刻返回（不白等）；没有才等满 `panel_settle_seconds`。
        """
        marker = self._panel_send_failed(dialog, baseline, ignore_text)
        if marker:
            return marker
        settle = float(getattr(self, "panel_settle_seconds", 0) or 0)
        if settle <= 0 or page is None:
            return ""
        deadline = time.monotonic() + settle
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                break
            try:
                page.wait_for_timeout(300)
            except Exception:
                break
            marker = self._panel_send_failed(dialog, baseline, ignore_text)
            if marker:
                return marker
        return ""

    def _panel_send_failed(self, dialog, baseline=None, ignore_text=""):
        """发送后回读会话面板，返回**新增的**失败标记（空串表示没有）。

        抖音遇到「对方关闭私信 / 内容被判违规 / 该号被限制私信」时，接口有时照样
        返回 200，但会在面板上给这条消息挂一个可点的「重新发送」。
        这里只认整句标记，不猜；没读到就返回空串，不改原有结论
        （面板没渲染完就回读，误判成品会比漏判更糟）。

        `baseline` 是发送前同一个面板上的失败标记数量：只有数量**变多**才算这次
        发送失败。否则同一会话里历史消息挂着的一枚「重新发送」，会让后面每次发送
        都被判失败（那些消息其实都送达了）。

        边界：真·静默丢弃（接口 200、面板也显示正常、只有对方收不到）在客户端侧
        无法可靠检测，这一层抓不到 —— 那种情况只能靠控频和内容治理去避免。
        """
        marker, _count, total = self._panel_failure_state(dialog, ignore_text)
        if not marker:
            return ""
        if baseline is not None and total <= int(baseline):
            return ""
        return marker

    @staticmethod
    def _page_notice(page):
        """Douyin often explains a refused follow only through a toast.

        Reading it turns "HTTP 403" into the sentence the operator actually saw
        on screen (e.g. 服务器打瞌睡了), which is the difference between a code
        bug and a platform-side refusal.
        """
        try:
            text = page.evaluate(
                "(sel) => {const n = document.querySelectorAll(sel);"
                "for (const e of n) {const t = (e.innerText || '').trim();"
                "if (t && t.length <= 40 && !t.includes('\\n')) return t;} return '';}",
                sel("pm.toast"),
            )
        except Exception:
            return ""
        return (text or "").strip()

    def _click(self, control):
        """Click without letting a stalled actionability check kill the run.

        Douyin rebinds handlers after hydration, so a click can hang until the
        locator timeout while the request still goes out. Callers decide the
        outcome from the captured receipts, so a raised timeout is not a failure
        by itself — swallowing it keeps one slow button from aborting a batch.
        """
        try:
            control.click(timeout=self.CLICK_TIMEOUT_MS)
            return True
        except Exception:
            return False

    def _follow_once(self, page, target, stop, pause):
        """Click follow once and classify the result.

        Douyin has two very different refusals that both arrive as HTTP 403:
        a real challenge (its UI is on screen, so it can be solved) and a silent
        account-level restriction (only a captcha image in the body, nothing to
        solve). They must not share one verdict, because only the second one
        justifies a cooldown retry.
        """
        identifier = target.get("sec_uid") or target["uid"]
        path = "/user/" if target.get("sec_uid") else "/user/profile/"
        try:
            page.goto(self.origin + path + quote(str(identifier), safe=""),
                      wait_until="commit", timeout=self.timeout_ms)
        except Exception:
            return "missing", "用户主页打开失败"
        self._wait_document_ready(page, stop, pause)
        self._check_gate(page)
        restriction = self._restricted(page)
        if restriction:
            return ("challenge" if self._has_challenge(page) else "rejected"), restriction.error
        control = self._wait_control(
            page, (sel("pm.follow_1"), sel("pm.follow_2")),
            stop, pause, timeout_ms=10000,
        )
        if control is None:
            return "missing", "关注按钮未渲染"
        state, label, counter = self._control_state(control)
        if state in self.DONE_STATES or label in self.FOLLOW_DONE_LABELS:
            return "already", ""
        if (state and state not in self.PENDING_STATES) and label not in self.FOLLOW_PENDING_LABELS:
            return "rejected", "按钮状态未识别（{}）".format(state[:24])
        self._settle_control(page, stop, pause)
        receipts = []

        def capture(response):
            if "/follow/" in urlsplit(response.url).path and response.request.method == "POST":
                receipts.append(response)

        for click_index in range(2):
            receipts.clear()
            page.on("response", capture)
            try:
                self._click(control)
                self._poll(page, lambda: receipts or self._control_changed(control, state, counter, "follow"),
                           stop, timeout_ms=10000)
            finally:
                page.remove_listener("response", capture)
            if self._control_changed(control, state, counter, "follow"):
                return "done", ""
            if receipts:
                break
            # No request at all: the click landed before the handler was bound.
            # Re-clicking is safe because the account is still un-followed here.
            if click_index == 0:
                page.wait_for_timeout(int(self.rng.uniform(1.0, 1.8) * 1000))
        if not receipts:
            return "unconfirmed", ""
        response = receipts[0]
        status = response.status
        if status in (401, 403, 429):
            if status == 401:
                return "rejected", "登录态失效（HTTP 401）"
            if self._has_challenge(page):
                return "challenge", "HTTP {}".format(status)
            # The refusal often arrives together with a toast; waiting briefly
            # lets the text reach the DOM so the log can quote it.
            page.wait_for_timeout(700)
            notice = self._page_notice(page)
            detail = "HTTP {}".format(status)
            if notice:
                detail += "，页面提示「{}」".format(notice)
            return "limited", detail
        try:
            payload = response.json()
        except Exception:
            payload = None
        if isinstance(payload, dict) and payload.get("status_code") not in (None, 0):
            return "rejected", "接口拒绝（status_code={}）".format(payload.get("status_code"))
        return ("done", "") if 200 <= status < 300 else ("unconfirmed", "HTTP {}".format(status))

    def _run_follow(self, page, target, outcome, stop, pause, progress, account):
        """Follow with recovery: solve a real challenge first, retry a silent
        restriction once after a cooldown, and keep the rest of the run alive.
        """
        for round_index in range(self.FOLLOW_MAX_ROUNDS):
            verdict, detail = self._follow_once(page, target, stop, pause)
            if verdict == "already":
                outcome.actions["follow"] = "已完成，未重复点击"
                return
            if verdict == "done":
                outcome.actions["follow"] = "已关注成功"
                return
            if verdict == "challenge":
                # Same order as everywhere else: automatic solver first, and only
                # a failed solve hands the frame to the operator. One prompt per
                # run keeps a batch from turning into a stack of windows.
                if self._manual_prompts >= 1:
                    outcome.actions["follow"] = "待人工验证（本次运行已提示过一次）"
                    return
                self._manual_prompts += 1
                progress("关注被要求验证：先尝试自动验证，自动失败才转人工")
                self._resolve_verification(account, page, stop, pause, progress)
                progress("验证已处理，重试一次关注")
                continue
            if verdict == "limited":
                account_key = str(getattr(account, "id", "") or "")
                if round_index == 0 and account_key not in self._follow_cooldown_used:
                    self._follow_cooldown_used.add(account_key)
                    delay = self.rng.uniform(*self.follow_cooldown_seconds)
                    if delay > 0:
                        progress("关注被抖音拒绝（{}，页面未出现验证码框），冷却 {:.0f} 秒后重试一次".format(
                            detail or "403", delay))
                        pause.wait(delay, stop)
                    continue
                self._blocked_actions[(account_key, "follow")] = "抖音拒绝关注（{}）".format(detail or "未说明原因")
                progress(
                    "关注没成功：抖音拒绝了关注请求（{}）；本次运行不再尝试关注，"
                    "私信与点赞收藏照常".format(detail or "未说明原因")
                )
                outcome.actions["follow"] = "没关注上（{}）；本次不再尝试，下次运行自动重试".format(
                    detail or "抖音拒绝")
                return
            if verdict == "missing":
                outcome.actions["follow"] = "未执行：{}".format(detail)
                return
            if verdict == "unconfirmed":
                outcome.actions["follow"] = "已点击，结果未确认（不重试）"
                return
            outcome.actions["follow"] = "未成功：{}".format(detail or verdict)

    def _run_actions(self, page, target, probabilities, outcome, stop, pause, progress, account=None):
        # One recent post is picked per target: like and collect act on the same
        # post, so the second action reuses it instead of reloading the page.
        chosen = {}
        delay_range = target.get("action_delay") or {}
        try:
            delay_low = max(0.0, float(delay_range.get("min") or 0))
            delay_high = max(delay_low, float(delay_range.get("max") or delay_low))
        except (TypeError, ValueError):
            delay_low = delay_high = 0.0
        for action, probability in probabilities.items():
            if not probability or self.rng.random() * 100 >= probability:
                outcome.actions[action] = "未抽中"
                continue
            account_key = str(getattr(account, "id", "") or "")
            if (account_key, action) in self._blocked_actions:
                outcome.actions[action] = "跳过：{}".format(
                    self._blocked_actions[(account_key, action)]
                )
                continue
            try:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
                if delay_high > 0:
                    # 私信确认之后隔几秒再动手，连续快速点关注/点赞很像机器
                    pause.wait(self.rng.uniform(delay_low, delay_high), stop)
                if action == "follow":
                    self._run_follow(page, target, outcome, stop, pause, progress, account)
                    continue
                if action in ("like", "favorite"):
                    if "url" not in chosen:
                        url, kind, reason = self._open_recent_post(page, target, stop, pause)
                        chosen.update(url=url, kind=kind, reason=reason)
                    if not chosen["url"]:
                        outcome.actions[action] = "未执行：{}".format(chosen["reason"])
                        continue
                    selectors = (
                        (sel("pm.like_video"), sel("pm.like_note"))
                        if action == "like"
                        else (sel("pm.favorite_video"), sel("pm.favorite_note"))
                    )
                    marker = "/commit/item/digg/" if action == "like" else "/collect/"
                else:
                    outcome.actions[action] = "未支持"
                    continue
                self._check_gate(page)
                restriction = self._restricted(page)
                if restriction:
                    outcome.halt, outcome.session_status, outcome.error = True, restriction.session_status, restriction.error
                    outcome.actions[action] = "待人工处理"
                    break
                control = self._wait_control(page, selectors, stop, pause, timeout_ms=10000)
                if control is None and action in ("like", "favorite"):
                    # Tagged control hidden: use the bottom bar's positional one.
                    control = self._bar_control(page, action)
                if control is None:
                    outcome.actions[action] = "未执行：{}按钮未渲染".format(
                        "关注" if action == "follow" else ("点赞" if action == "like" else "收藏"))
                    continue
                state, label, counter = self._control_state(control)
                if state in self.DONE_STATES or (
                        action == "follow" and label in self.FOLLOW_DONE_LABELS):
                    outcome.actions[action] = "已完成，未重复点击"
                    continue
                if (state and state not in self.PENDING_STATES and state not in self.DONE_STATES) and not (
                        action == "follow" and label in self.FOLLOW_PENDING_LABELS):
                    outcome.actions[action] = "未执行：按钮状态未识别（{}）".format(state[:24])
                    continue
                self._phase("执行附加动作：{}".format(action))
                progress("执行附加动作：{}".format(action))
                receipts = []

                def capture(response):
                    if marker in urlsplit(response.url).path and response.request.method == "POST":
                        receipts.append(response)

                page.on("response", capture)
                try:
                    self._click(control)
                    self._poll(
                        page,
                        lambda: receipts or self._control_changed(control, state, counter, action),
                        stop,
                        timeout_ms=8000,
                    )
                    verdict = self._action_verdict(action, receipts)
                    if verdict:
                        outcome.actions[action] = verdict
                        if verdict == "触发验证（验证码），未执行":
                            # Block this action only; the run keeps sending DMs.
                            self._blocked_actions[(account_key, action)] = "本次运行已触发抖音验证，后续跳过"
                            progress("附加动作 {} 触发抖音验证，本次运行不再尝试该动作".format(action))
                    elif self._control_changed(control, state, counter, action):
                        outcome.actions[action] = "已完成"
                    else:
                        outcome.actions[action] = "已点击，结果未确认（不重试）"
                finally:
                    page.remove_listener("response", capture)
            except VerificationRestart as restart:
                # DM has already been acknowledged. Only the next target's context
                # may be refreshed; never replay DM or an ancillary click.
                self._replace_verified_session(target["sender_account_id"], restart.storage)
                outcome.actions[action] = "验证已通过，当前附加动作未重试；私信已确认"
                break
            except VerificationRequired as error:
                outcome.halt, outcome.session_status, outcome.error = True, "needs_human", str(error)
                outcome.actions[action] = "待人工处理；私信已确认"
                break
            except MessageCancelled:
                outcome.actions[action] = "已停止，私信已确认"
                break
            except Exception as error:
                # The reason matters: a swallowed exception is what made every
                # failed action read as a bare "unconfirmed" with no next step.
                detail = str(error).splitlines()[0][:60] if str(error) else type(error).__name__
                outcome.actions[action] = "未确认（{}），私信已确认；不重试".format(detail)