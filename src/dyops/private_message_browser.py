"""DOM adapter based on reference evidence; changed/unrecognised live DOM fails closed."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

from playwright.sync_api import sync_playwright

from .browser import DOUYIN_ORIGIN, has_authenticated_session, profile_from_payload
from .private_message_runtime import SendOutcome, MessageCancelled, validate_message
from .private_message_verification import (
    MessageVerificationMixin, VerificationRequired, VerificationRestart, hide_trust_login,
)
from .private_message_identity import (
    HEADER_SELECTOR, ACTIVE_SELECTOR, href_identity, evaluate_chat_evidence, collect_chat_evidence,
)


def identity_matches(payload, target):
    """All shared strong identifiers must agree; nickname is not identity proof."""
    shared = [str(payload[k]) == str(target[k]) for k in ("uid", "sec_uid") if payload.get(k) and target.get(k)]
    return bool(shared) and all(shared)


ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"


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
    if any(marker in message.lower() for marker in ("验证", "频繁", "限制", "登录", "captcha", "verify", "rate limit")):
        return SendOutcome("needs_human", message, halt=True, session_status="needs_human")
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
    "失败", "限制", "频繁", "验证", "禁止", "不能", "错误", "拒绝", "拉黑",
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
            if marker in chunk:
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
    def __init__(self, browser_service, headless=True, origin=DOUYIN_ORIGIN, timeout_ms=15000, rng=None,
                 manual_timeout_seconds=None, manual_view_factory=None):
        self.service, self.headless = browser_service, headless
        self.origin, self.timeout_ms = origin.rstrip("/"), timeout_ms
        self.rng = rng or random.Random()
        self._playwright = self._browser = None
        self._contexts = {}
        self._verified_accounts = set()
        self.saved_states = {}
        self._verified_session_storage = {}
        self._active_gate = None
        self._attempt = None
        self.manual_view_factory = manual_view_factory
        self.manual_timeout_seconds = (
            self.service.config.login_timeout_seconds if manual_timeout_seconds is None else manual_timeout_seconds
        )

    def __enter__(self):
        edge = self.service.require_edge()
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(executable_path=str(edge), headless=self.headless)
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

    @staticmethod
    def _visible(locator):
        return [locator.nth(i) for i in range(min(locator.count(), 100)) if locator.nth(i).is_visible()]

    def _one(self, locator, description):
        visible = self._visible(locator)
        if len(visible) != 1:
            raise ValueError("{}应唯一可见，当前 {} 个".format(description, len(visible)))
        return visible[0]

    def _poll(self, page, predicate, stop, pause=None):
        deadline = time.monotonic() + self.timeout_ms / 1000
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
            return SendOutcome("needs_human", "页面要求验证，请在账号管理中人工处理", halt=True, session_status="needs_human")
        if self._login_visible(page):
            return SendOutcome("needs_human", "登录已失效，请重新登录", halt=True, session_status="expired")
        return None

    def _new_session(self, account, storage, stop, pause):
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
            context = self.service._new_context(self._browser, self.saved_states.get(account.id, storage))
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
        observed = []

        def observe(response):
            if "/user/profile/self/" in response.url:
                try:
                    profile = profile_from_payload(response.json())
                    observed.append({"uid": profile.uid, "sec_uid": profile.sec_uid})
                except Exception:
                    pass

        page.on("response", observe)
        try:
            page.goto(self.origin + "/", wait_until="commit", timeout=self.timeout_ms)
            self._check_gate(page)
            restriction = self._restricted(page)
            if restriction:
                context.close()
                return None, restriction
            if not has_authenticated_session(context.cookies([self.origin])):
                context.close()
                return None, SendOutcome("needs_human", "未检测到有效登录态，请重新登录", halt=True, session_status="expired")
            expected = {"uid": account.uid, "sec_uid": account.sec_uid}
            if not self._poll(page, lambda: any(identity_matches(item, expected) for item in observed), stop, pause):
                context.close()
                return None, SendOutcome("needs_human", "当前浏览器账号身份未核实，请重新校验会话并补齐 UID", halt=True)
            self._contexts[account.id] = (context, page)
            self._verified_accounts.add(account.id)
            return (context, page), None
        finally:
            if not page.is_closed():
                page.remove_listener("response", observe)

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
        loading = bool(self._visible(dialog.locator("[class*='commonPageLoading'], [data-e2e='im-loading']")))
        has_input = bool(self._visible(dialog.locator("[data-e2e='msg-input']")))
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
                nodes = dialog.locator(HEADER_SELECTOR + ", " + ACTIVE_SELECTOR)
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

    def _prepare_dialog(self, page, stop, pause, progress):
        """One UI-only reopen for the observed list-only IM initialization race.

        This never retries a message submission. Unknown close controls and
        login/challenge UI fail closed rather than clicking guessed elements.
        """
        dialogs = page.locator("[data-e2e='im-dialog']")
        dialog = self._one(dialogs, "私信会话")
        # A list-only panel never grows the editor, so waiting the full validation
        # timeout (45 s) only delays the single reopen that fixes it.
        timeout = self.timeout_ms
        self.timeout_ms = min(timeout, 8000)
        try:
            ready = self._poll(page, lambda: self._visible(dialog.locator("[data-e2e='msg-input']")), stop, pause)
        finally:
            self.timeout_ms = timeout
        if ready:
            return dialog
        if self._visible(dialog.locator("[class*='commonPageLoading'], [data-e2e='im-loading']")):
            return dialog
        controls = self._visible(dialog.locator("[class*='StackTitleBarrightArea'] > svg"))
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
        self._poll(page, lambda: self._visible(dialog.locator("[data-e2e='msg-input']")), stop, pause)
        return dialog

    def send(self, account, storage, snapshot, before_dispatch, stop, pause, progress):
        self._attempt = {"dispatched": False, "verification_count": 0}
        current_storage = storage

        def gate(page):
            if self._has_challenge(page):
                self._attempt["verification_count"] += 1
                if self._attempt["verification_count"] > 2:
                    raise VerificationRequired("验证码反复出现，已停止当前任务，请人工检查账号")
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
            session, failure = self._new_session(account, storage, stop, pause)
            if failure:
                return failure
            context, page = session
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
                page.goto(self.origin + path + quote(identifier, safe=""), wait_until="commit", timeout=self.timeout_ms)
                self._check_gate(page)
                restriction = self._restricted(page)
                if restriction:
                    return restriction
                profile = self._poll(page, lambda: next((p for p in profiles if identity_matches(p, target)), None), stop, pause)
                if not profile:
                    return SendOutcome("failed", "主页接口未确认目标 UID/SecUID，已阻止发送")
                for field in ("uid", "sec_uid"):
                    target[field] = target.get(field) or profile.get(field)
            finally:
                page.remove_listener("response", observe_profile)
            buttons = page.get_by_role("button", name="私信", exact=True)
            if not self._poll(page, lambda: self._visible(buttons), stop, pause):
                return SendOutcome("failed", "目标未开放私信或未找到私信按钮")
            self._one(buttons, "私信按钮").click()
            dialogs = page.locator("[data-e2e='im-dialog']")
            if not self._poll(page, lambda: self._visible(dialogs), stop, pause):
                return SendOutcome("failed", "私信会话窗口未出现")
            dialog = self._prepare_dialog(page, stop, pause, progress)
            if not self._poll(page, lambda: self._verify_dialog(dialog, target, page), stop, pause):
                return self._dialog_failure(dialog, target, progress)
            editor = self._one(dialog.locator("[data-e2e='msg-input'] [contenteditable='true']"), "消息输入框")
            self._check_gate(page)
            expected = normalize_message(snapshot["message"])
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

            send_buttons = self._visible(dialog.locator(".e2e-send-msg-btn"))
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
                if send_buttons:
                    send_buttons[0].click()
                else:
                    editor.press("Enter")  # exactly once, never click-then-Enter retry
                # Check receipt before challenge handling: an accepted message must
                # remain confirmed even if a later action opens verification UI.
                active_gate, self._active_gate = self._active_gate, None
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
                # Close the conversation first, like the reference tool: the next
                # target then starts from a clean panel instead of a stale chat.
                self._close_chat_panel(page, dialog)
                self._run_actions(page, target, snapshot.get("actions", {}), outcome, stop, pause, progress)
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

    def _open_first_video(self, page, target, stop, pause):
        """Open the target's first post, mirroring the reference pipeline.

        The reference tool runs follow -> dm -> open_first_video -> like/collect,
        so the interaction object is the author's first post, not the comment's
        source video.
        """
        identifier = str(target.get("sec_uid") or target.get("uid") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            return None, "目标标识缺失或格式不正确"
        path = "/user/" if target.get("sec_uid") else "/user/profile/"
        try:
            page.goto(self.origin + path + quote(identifier, safe=""),
                      wait_until="commit", timeout=self.timeout_ms)
        except Exception:
            return None, "用户主页打开失败"
        self._check_gate(page)
        restriction = self._restricted(page)
        if restriction:
            return None, restriction.error
        posts = page.locator("[data-e2e='user-post-list'] a")
        if not self._poll(page, lambda: bool(self._visible(posts)), stop, pause):
            return None, "该用户没有可打开的作品"
        visible = self._visible(posts)
        if not visible:
            return None, "该用户没有可打开的作品"
        found = re.search(r"/video/(\d+)", visible[0].get_attribute("href") or "")
        if not found:
            return None, "第一作品地址未识别"
        try:
            page.goto(self.origin + "/video/" + found.group(1),
                      wait_until="commit", timeout=self.timeout_ms)
        except Exception:
            return None, "未能打开第一作品"
        return page.url, ""

    def _close_chat_panel(self, page, dialog):
        """Close the chat panel like the reference tool's closeImPage click.

        Leaving it open made the next target reuse a stale conversation and burn a
        full initialization cycle.
        """
        for selector in (
            "[data-e2e='im-dialog'] [class*='closeImPage']",
            "[data-e2e='im-dialog'] [class*='RightPanelHeader'] [class*='close']",
        ):
            try:
                button = page.locator(selector).first
                if button.count() and button.is_visible():
                    button.click(timeout=2000)
                    return True
            except Exception:
                continue
        return False

    def _run_actions(self, page, target, probabilities, outcome, stop, pause, progress):
        for action, probability in probabilities.items():
            if not probability or self.rng.random() * 100 >= probability:
                outcome.actions[action] = "未抽中"
                continue
            try:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
                if action == "follow":
                    identifier = target.get("sec_uid") or target["uid"]
                    path = "/user/" if target.get("sec_uid") else "/user/profile/"
                    page.goto(self.origin + path + quote(str(identifier), safe=""), wait_until="commit", timeout=self.timeout_ms)
                    selector, marker = "[data-e2e='user-follow-button']", "/follow/"
                elif action in ("like", "favorite"):
                    video_url, reason = self._open_first_video(page, target, stop, pause)
                    if not video_url:
                        outcome.actions[action] = "未执行：{}".format(reason)
                        continue
                    selector, marker = (
                        ("[data-e2e='video-player-digg']", "/commit/item/digg/")
                        if action == "like" else ("[data-e2e='video-player-collect']", "/collect/")
                    )
                else:
                    outcome.actions[action] = "未支持"
                    continue
                self._check_gate(page)
                restriction = self._restricted(page)
                if restriction:
                    outcome.halt, outcome.session_status, outcome.error = True, restriction.session_status, restriction.error
                    outcome.actions[action] = "待人工处理"
                    break
                button = self._one(page.locator(selector), "附加动作按钮")
                if action == "follow":
                    state = (button.get_attribute("aria-pressed")
                             or button.get_attribute("data-state") or "")
                else:
                    state = (button.get_attribute("data-e2e-state")
                             or button.get_attribute("aria-pressed") or "")
                label = button.inner_text()
                if state in ("true", "active", "followed", "video-player-is-digged") or (
                        action == "follow" and label in ("已关注", "互相关注")):
                    outcome.actions[action] = "已完成，未重复点击"
                    continue
                if state not in ("false", "inactive", "unfollowed", "video-player-no-digged") and not (
                        action == "follow" and label in ("关注", "+ 关注")):
                    outcome.actions[action] = "未执行：按钮状态未识别"
                    continue
                progress("执行附加动作：{}".format(action))
                receipts = []

                def capture(response):
                    if marker in urlsplit(response.url).path and response.request.method == "POST":
                        receipts.append(response)

                page.on("response", capture)
                try:
                    button.click()
                    self._poll(page, lambda: receipts, stop)
                    if len(receipts) == 1:
                        response = receipts[0]
                        payload = response.json()
                        if response.status in (401, 403, 429):
                            outcome.halt, outcome.session_status = True, "needs_human"
                            outcome.error = "附加动作触发账号限制，请人工处理"
                        outcome.actions[action] = "接口已确认" if response.ok and payload.get("status_code") == 0 else "接口未确认"
                    else:
                        outcome.actions[action] = "已点击，结果未知（不重试）"
                finally:
                    page.remove_listener("response", capture)
                if outcome.halt:
                    break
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
            except Exception:
                outcome.actions[action] = "未确认，私信已确认；不重试"
