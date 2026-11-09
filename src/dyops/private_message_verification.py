"""Headless-first verification handoff, without replaying message submissions."""
from __future__ import annotations

import json
import math
import queue
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

from .browser import has_authenticated_session
from .private_message_runtime import MessageCancelled
from .selector_keys import sel


# The reference tool hides the "save login info?" dialog permanently through CSS
# and only keeps a short watcher as a fallback. Without it the dialog can sit on
# top of the message editor or a CAPTCHA and swallow the click.
def _trust_login_css():
    """运行时拼样式：选择器本身不在代码里。"""
    return sel("pm.trust_login") + (
        "{display:none !important;visibility:hidden !important;pointer-events:none !important;}"
    )


def hide_trust_login(context):
    context.add_init_script(
        "document.addEventListener('DOMContentLoaded',()=>{"
        "if(document.getElementById('dyops-hide-trust-login'))return;"
        "const s=document.createElement('style');s.id='dyops-hide-trust-login';"
        "s.textContent=" + json.dumps(_trust_login_css()) + ";"
        "(document.head||document.documentElement).appendChild(s);});"
    )


class VerificationRestart(Exception):
    def __init__(self, storage):
        super().__init__("验证完成，重新核对账号和目标")
        self.storage = storage


class VerificationRequired(Exception):
    pass


class MessageVerificationMixin:
    @staticmethod
    def _body_text(page):
        # Redirects/SPA navigation can briefly remove body. This is not proof
        # of either a challenge or a successful verification; callers deciding
        # readiness require nonempty content separately.
        body = page.locator(sel("pm.body"))
        if not body.count():
            return ""
        try:
            return body.inner_text(timeout=1000).strip()
        except PlaywrightTimeoutError:
            return ""

    @staticmethod
    def _visible(locator):
        """当前可见的定位器列表（上限 100）。

        挑「可见元素」是各传输层共用的动作，放在 mixin 里，
        自动回复 / 养号的传输层只要继承本 mixin 就不会再缺这个方法
        （曾因为只在私信传输层里实现，导致 _has_challenge 抛 AttributeError）。
        """
        try:
            count = min(locator.count(), 100)
        except Exception:
            return []
        items = []
        for index in range(count):
            node = locator.nth(index)
            try:
                if node.is_visible():
                    items.append(node)
            except Exception:
                continue
        return items

    def _has_challenge(self, page):
        # Provider SDK/storage/preload frames can have "verifycenter" in their
        # URL without presenting a CAPTCHA. Inspect rendered challenge UI, not
        # frame URLs, document titles, or arbitrary chat/video text.
        selectors = sel("pm.captcha")
        prompts = ("请完成验证", "拖动滑块", "完成安全验证", "请进行安全验证", "向右拖动")
        for frame in page.frames:
            try:
                if frame != page.main_frame:
                    element = frame.frame_element()
                    box = element.bounding_box()
                    if not element.is_visible() or not box or box["width"] < 80 or box["height"] < 40:
                        continue
                for root in self._visible(frame.locator(selectors)):
                    text = root.inner_text(timeout=1000).strip()
                    if any(marker in text for marker in prompts) or self._visible(root.locator(
                        sel("pm.captcha_media")
                    )):
                        return True
                text = self._body_text(frame)
                # Plain full-page challenge fallback, not a substring search of
                # homepage feeds, old messages or hidden preloaded SDK frames.
                if text in prompts:
                    return True
                if any(marker in text for marker in prompts) and self._visible(frame.locator(
                    sel("pm.captcha_slider")
                )):
                    return True
            except PlaywrightError:
                if page.is_closed():
                    raise
                # A detached/loading iframe provides no visible challenge proof.
                continue
        return False

    def _login_visible(self, page):
        """是否已经落到登录态：弹窗登录框，或整页登录页。

        实测踩坑：sessionid cookie 还在（服务端可能已作废），打开 /chat 时
        抖音直接把整页渲染成「扫码登录 / 验证码登录 / 密码登录」，此时没有
        login-dialog 弹窗，只看弹窗会把失效登录态误判成「暂无会话」。这里再
        加一道整页登录文案的兜底。
        """
        if self._visible(page.locator(sel("pm.login_dialog"))):
            return True
        try:
            text = self._body_text(page) or ""
        except PlaywrightError:
            return False
        if not text:
            return False
        # 整页登录态的特征文案（登录页必然出现，正常聊天/视频页不会同时出现这些组合）
        markers = ("登录后免费畅享", "扫码登录", "验证码登录", "登录即代表同意用户协议")
        if sum(1 for marker in markers if marker in text) >= 2:
            return True
        return False

    def _wait_login_check(self, page, timeout: float = 7.0) -> bool:
        """轮询检测登录态（最多 timeout 秒）：登录页是 SPA 异步渲染的，
        commit 后立刻查会漏判。一旦确认登录失效立即返回 True，超时返回 False。

        正常登录时，页面很快出现正常内容（无登录文案），`_login_visible` 始终
        False，会在轮询中尽早退出，不会拖慢启动。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._login_visible(page):
                return True
            page.wait_for_timeout(250)
        return False

    def _check_gate(self, page):
        gate = getattr(self, "_active_gate", None)
        if gate:
            gate(page)

    def _resolve_verification(self, account, page, stop, pause, progress):
        pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
        if not self._has_challenge(page):
            return None
        if getattr(self.service, "auto_solve_captcha", False):
            progress("无头私信检测到验证码，先按系统设置尝试自动验证...")
            try:
                def verification_log(message):
                    # The shared solver treats "no recognised frame" as solved.
                    # Only this transport's rendered-UI recheck may declare the
                    # challenge cleared. Do not emit contradictory success logs.
                    if "自动验证通过" in message:
                        progress("自动验证尝试结束，正在复核验证码是否确实消失...")
                    else:
                        progress(message)
                self.service._try_auto_solve(page, verification_log, "私信发送", stop)
            except Exception:
                if stop.is_set():
                    raise MessageCancelled("验证码处理已停止")
                progress("自动验证出现异常，转入人工验证")
            if stop.is_set():
                raise MessageCancelled("验证码处理已停止")
            if not self._has_challenge(page):
                progress("自动验证已通过，继续无头私信；未打开可见浏览器")
                return None
            progress("自动验证未通过，正在显示原会话的验证码画面..." if getattr(self, "manual_view_factory", None)
                     else "自动验证未通过，正在打开可见浏览器供人工处理...")
        else:
            progress("验证码自动处理未开启，正在显示原会话的验证码画面..." if getattr(self, "manual_view_factory", None)
                     else "验证码自动处理未开启，正在打开可见浏览器供人工处理...")
        if getattr(self, "manual_view_factory", None):
            self._manual_same_page(account, page, stop, pause, progress)
            return None
        raise VerificationRestart(self._manual_verification(account, page, stop, pause, progress))

    def _challenge_clip(self, page):
        """Only capture the challenge surface, never the surrounding chat."""
        selector = sel("pm.challenge_clip")
        viewport = page.viewport_size or page.evaluate("() => ({width:innerWidth,height:innerHeight})")
        for frame in page.frames:
            try:
                roots = self._visible(frame.locator(selector))
                if frame == page.main_frame:
                    if not roots:
                        continue
                    box = roots[0].bounding_box()
                else:
                    element = frame.frame_element()
                    if not element.is_visible() or not roots:
                        continue
                    box = element.bounding_box()
                if not box:
                    continue
                x, y = max(0, box["x"]), max(0, box["y"])
                right = min(viewport["width"], box["x"] + box["width"])
                bottom = min(viewport["height"], box["y"] + box["height"])
                if right > x and bottom > y:
                    return {"x": x, "y": y, "width": right - x, "height": bottom - y}
            except PlaywrightError:
                continue
        return None

    def _manual_same_page(self, account, page, stop, pause, progress):
        """Operator-only input on the original headless page; no session replay.

        Screenshots/actions cross the thread boundary as data. Every Playwright
        call stays on this worker, and input is accepted only while the original
        challenge remains visible. No solver, guessed motion or automatic
        challenge clicks are part of this handoff.
        """
        view = self.manual_view_factory()
        deadline = time.monotonic() + self.manual_timeout_seconds
        healthy_since, last_frame, pressed = None, 0.0, False
        progress("正在显示原无头会话的验证码画面，请直接在人工验证窗口操作；不再新建浏览器或复制会话")
        try:
            while time.monotonic() < deadline:
                if stop.is_set():
                    raise MessageCancelled("人工验证已停止，未提交项保留")
                if view.cancelled.is_set():
                    raise VerificationRequired("原会话人工验证已取消，任务已停止；未自动提交消息")
                if page.is_closed():
                    raise VerificationRequired("原验证页面已关闭，未确认验证成功")
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
                visible = self._has_challenge(page)
                if not visible:
                    healthy = (not self._login_visible(page)
                               and has_authenticated_session(page.context.cookies([self.origin]))
                               and self._body_text(page))
                    if healthy:
                        healthy_since = healthy_since or time.monotonic()
                        if time.monotonic() - healthy_since >= 1.0:
                            self.saved_states[account.id] = page.context.storage_state()
                            progress("原会话人工验证已通过，关闭验证画面并继续同一个无头会话；未重建浏览器")
                            return
                    else:
                        healthy_since = None
                    # Never apply a queued CAPTCHA click to the chat underneath.
                    while not view.actions.empty():
                        try:
                            view.actions.get_nowait()
                        except queue.Empty:
                            break
                    if pressed:
                        page.mouse.up()
                        pressed = False
                    page.wait_for_timeout(100)
                    continue
                healthy_since = None
                clip = self._challenge_clip(page)
                if not clip:
                    raise VerificationRequired("检测到验证要求，但原验证码画面尚未就绪；未确认通过或发送")
                geometry = tuple(round(clip[k], 2) for k in ("x", "y", "width", "height"))
                if time.monotonic() - last_frame >= 0.15:
                    png = page.screenshot(type="png", clip=clip, scale="css", timeout=3000)
                    view.publish(png, math.ceil(clip["width"]), math.ceil(clip["height"]), geometry)
                    last_frame = time.monotonic()
                for _ in range(100):
                    try:
                        kind, x, y, source_geometry, text = view.actions.get_nowait()
                    except queue.Empty:
                        break
                    if not self._has_challenge(page):
                        break
                    if kind in ("down", "move", "up"):
                        if source_geometry != geometry or not (-0.1 <= x <= 1.1 and -0.1 <= y <= 1.1):
                            if kind == "up" and pressed:
                                page.mouse.up()
                                pressed = False
                            continue
                        page.mouse.move(clip["x"] + max(0, min(1, x)) * clip["width"],
                                        clip["y"] + max(0, min(1, y)) * clip["height"])
                        if kind == "down" and not pressed:
                            page.mouse.down()
                            pressed = True
                        elif kind == "up" and pressed:
                            page.mouse.up()
                            pressed = False
                    elif kind == "text" and text and text.isprintable() and self._challenge_has_focus(page, clip):
                        page.keyboard.insert_text(text)
                    elif kind == "key" and text in ("Backspace", "Delete", "Tab", "Enter", "ArrowLeft", "ArrowRight") and self._challenge_has_focus(page, clip):
                        page.keyboard.press(text)
                page.wait_for_timeout(40)
            raise VerificationRequired("等待原会话人工验证超时，未确认通过；任务已停止")
        finally:
            if pressed and not page.is_closed():
                try:
                    page.mouse.up()
                except PlaywrightError:
                    pass
            view.close()

    @staticmethod
    def _challenge_has_focus(page, clip):
        # In particular, never forward Enter to a message editor which happened
        # to retain keyboard focus behind the verification overlay.
        return page.evaluate("""clip => {
            const el = document.activeElement;
            if (!el || el === document.body || el === document.documentElement) return false;
            if (el.tagName === 'IFRAME') {
                const r=el.getBoundingClientRect();
                return Math.abs(r.x-clip.x)<2 && Math.abs(r.y-clip.y)<2
                    && Math.abs(r.width-clip.width)<2 && Math.abs(r.height-clip.height)<2;
            }
            return !!el.closest("#captcha_container,.secsdk-captcha-wrapper,[class*='captcha-verify'],[class*='captcha_verify'],[data-e2e='captcha']");
        }""", clip)

    def _launch_manual_browser(self):
        # 人工验证必须可见：走统一 launch_options 的 headless=False 分支，
        # 这样反自动化参数与 UA 派生和其它启动点保持一致。
        return self._playwright.chromium.launch(
            **self.service.launch_options(self.service.require_edge(), False)
        )

    def _refresh_blank_captcha(self, page) -> None:
        """验证图一直是空的就刷新一次（抖音这种空图不会自己恢复）。"""
        try:
            from .auto_verify import wait_captcha_ready
        except Exception:  # noqa: BLE001 - 自动验证模块缺失不影响人工流程
            return
        try:
            if not self._has_challenge(page):
                return
            if wait_captcha_ready(page, timeout=5.0):
                return
            page.reload(wait_until="domcontentloaded", timeout=max(self.timeout_ms, 10000))
        except Exception:  # noqa: BLE001 - 刷新失败也继续交给人工
            return

    def _manual_verification(self, account, original_page, stop, pause, progress):
        """Chromium headless cannot be toggled in-place: hand state to a temporary window."""
        storage = original_page.context.storage_state()
        url = original_page.url
        expected_host = urlsplit(self.origin).hostname
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not (
            parsed.hostname == expected_host or (parsed.hostname or "").endswith(".douyin.com")
        ):
            raise VerificationRequired("验证码页面来源未识别，请在账号管理中人工处理")
        # sessionStorage is not in Playwright storage_state; carry only the current origin.
        session_storage = original_page.evaluate("() => Object.fromEntries(Object.entries(sessionStorage))")
        source_origin = "{}://{}".format(parsed.scheme, parsed.netloc)
        chat_was_open = bool(self._visible(original_page.locator(sel("pm.dialog"))))
        browser = context = page = None
        try:
            if stop.is_set():
                raise MessageCancelled("验证已停止")
            browser = self._launch_manual_browser()
            # 人工验证窗口必须沿用账号自己的代理与设备档案：漏传 account_id 会
            # 走全局代理/default 指纹，验证请求与无头会话不同源，验证码在新窗口
            # 经常不复现，整轮私信最后以 needs_human 停下。
            context = self.service._new_context(browser, storage, account_id=account.id)
            context.set_default_timeout(min(self.timeout_ms, 5000))
            hide_trust_login(context)
            context.add_init_script(
                "if (location.origin === " + json.dumps(source_origin) + ") {"
                "const values = " + json.dumps(session_storage) + ";"
                "for (const [k,v] of Object.entries(values)) sessionStorage.setItem(k,v);}"
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=max(self.timeout_ms, 10000))
            # 验证图空着不会自己恢复：等不到就刷新一次，别让用户对着转圈按 F5。
            self._refresh_blank_captcha(page)
            # Reopen only the chat UI if the challenge originated there. Never fill
            # an editor or replay the send click in the verification browser.
            if chat_was_open and not self._has_challenge(page):
                buttons = self._visible(page.get_by_role("button", name=sel("pm.entry_label"), exact=True))
                if len(buttons) == 1:
                    buttons[0].click()
            page.bring_to_front()
            saw_challenge = self._has_challenge(page)
            progress("请在弹出的浏览器窗口中完成验证码；验证通过后会关闭此窗口并恢复无头运行，可随时点停止")
            if not saw_challenge:
                progress("当前人工窗口未显示验证码，尚未确认验证成功；窗口保持打开，不会自动报告通过，请检查页面或点停止")
            timeout = self.manual_timeout_seconds
            deadline, healthy_since = time.monotonic() + timeout, None
            while time.monotonic() < deadline:
                if stop.is_set():
                    raise MessageCancelled("人工验证已停止，未提交项保留")
                if not browser.is_connected() or page.is_closed():
                    raise VerificationRequired("人工验证窗口已关闭，当前目标保留待处理")
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
                challenge_visible = self._has_challenge(page)
                saw_challenge = saw_challenge or challenge_visible
                healthy = (
                    saw_challenge and not challenge_visible and not self._login_visible(page)
                    and has_authenticated_session(context.cookies([self.origin]))
                    and self._body_text(page)
                )
                if healthy:
                    healthy_since = healthy_since or time.monotonic()
                    if time.monotonic() - healthy_since >= 1.0:
                        state = context.storage_state()
                        self.saved_states[account.id] = state
                        parsed_verified = urlsplit(page.url)
                        self._verified_session_storage[account.id] = {
                            "origin": "{}://{}".format(parsed_verified.scheme, parsed_verified.netloc),
                            "values": page.evaluate("() => Object.fromEntries(Object.entries(sessionStorage))"),
                        }
                        progress("人工验证已通过，关闭验证窗口，恢复无头并重新核对账号及会话")
                        return state
                else:
                    healthy_since = None
                page.wait_for_timeout(200)
            if not saw_challenge:
                raise VerificationRequired("人工窗口始终未显示验证码，未确认通过；已停止当前任务，请在账号管理中检查会话")
            raise VerificationRequired("等待人工验证超时，任务已暂停，请完成验证后重试")
        except (MessageCancelled, VerificationRequired):
            raise
        except Exception:
            raise VerificationRequired("人工验证窗口中断或打开失败，请检查窗口后重试")
        finally:
            if context:
                try:
                    self.saved_states[account.id] = context.storage_state()
                except Exception:
                    pass
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass
