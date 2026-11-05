"""验证码人工接管：弹出一个可见浏览器让操作员过验证，再把新会话交回后台流程。

为什么需要：无头环境遇到「点选图」类验证时，本项目的本地滑块求解无能为力，
后台只能一直等或静默失败。这里的做法是——检测到验证 → 开一个可见窗口 → 由人完成 →
把可见窗口的 storage_state（含风控放行 Cookie）写回后台上下文 → 继续原任务。

设计约束：
- 只在工作线程里用（Playwright 同步 API）；
- 窗口关闭、停止按钮、超时三种情况都要能干净退出；
- 验证"通过"的判据是：连续 2 秒检测不到验证 UI（避免刚过又被弹）；
- 不写任何凭据到日志。
"""

from __future__ import annotations

import time
from typing import Callable, Dict, Optional

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from . import window_layout


STABLE_SECONDS = 2.0
POLL_SECONDS = 1.0


def _refresh_blank_captcha(page, has_challenge, stop_event, progress, label: str) -> None:
    """验证图空着不会自己好：等不到就自动刷新一次，省得操作员自己按 F5。

    抖音验证组件在 iframe 里异步加载，首屏经常是空图，而且不刷新就一直空着。
    这里只在「确实有验证码、且验证图 5 秒内没出来」时刷新一次，其它题型不碰。
    """
    try:
        from .auto_verify import wait_captcha_ready
    except Exception:  # noqa: BLE001 - 自动验证模块缺失不影响人工流程
        return
    try:
        if not has_challenge(page):
            return
        if wait_captcha_ready(page, timeout=5.0, stop_event=stop_event):
            return
        progress("{}：验证图没有加载出来，自动刷新一次...".format(label))
        try:
            page.reload(wait_until="domcontentloaded", timeout=30000)
        except (PlaywrightError, PlaywrightTimeoutError):
            progress("{}：自动刷新失败，请手动刷新窗口。".format(label))
            return
        if wait_captcha_ready(page, timeout=8.0, stop_event=stop_event):
            progress("{}：刷新后验证图已显示。".format(label))
        else:
            progress("{}：刷新后验证图仍未显示，请手动刷新窗口。".format(label))
    except Exception as error:  # noqa: BLE001 - 这一步失败也不能挡住人工验证
        progress(
            "{}：检查验证图时出错（{}）。".format(label, str(error).splitlines()[0][:120])
        )


def handoff_verification(
    browser_service,
    storage_state: Optional[Dict[str, object]],
    url: str,
    has_challenge: Callable[[object], bool],
    stop_event,
    progress: Callable[[str], None],
    timeout_seconds: float = 180.0,
    label: str = "验证",
    playwright=None,
    adopt: bool = False,
) -> Optional[Dict[str, object]]:
    """开可见窗口等人工过验证；成功返回新的 storage_state，否则返回 None。

    ``playwright``：调用方已经启动的 Playwright 实例。同一个线程里**不能**再
    ``sync_playwright().start()`` 一次（会报 "Sync API inside the asyncio loop"），
    所以优先复用调用方的实例；只有在没人给的时候才自己起一个、并在结束时关掉。
    """
    edge = browser_service.require_edge()
    own_playwright = False
    if playwright is None:
        playwright = sync_playwright().start()
        own_playwright = True
    browser = None
    keep_open = False
    try:
        options = {"executable_path": str(edge), "headless": False,
                   "args": getattr(browser_service, "launch_args", lambda: [])()}
        if hasattr(browser_service, "launch_options"):
            options = dict(browser_service.launch_options(edge, False))
        browser = playwright.chromium.launch(**options)
        options: Dict[str, object] = {"viewport": {"width": 1280, "height": 800}, "locale": "zh-CN"}
        if storage_state:
            options["storage_state"] = storage_state
        context = browser.new_context(**options)
        page = context.new_page()
        try:
            page.goto(url, wait_until="commit", timeout=45000)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        # 首屏验证图常是空的（而且不会自己恢复）：先刷新一次再交给人工，
        # 否则用户看到的就是一直转圈、必须自己按 F5。
        _refresh_blank_captcha(page, has_challenge, stop_event, progress, label)
        # 窗口可能被 Chromium 记忆的旧坐标丢到屏幕外／被最小化：摆回主屏并置前，
        # 否则用户看不到验证码，也就无从「人工验证」（表现为窗口搬不回来）。
        window_layout.focus_verification_window(wait_seconds=1.5)
        progress(
            "{}：已打开可见浏览器窗口，请在窗口里完成验证（最多 {:.0f} 秒），"
            "通过后会自动继续；关闭窗口或停止任务即可放弃。".format(label, timeout_seconds)
        )
        deadline = time.monotonic() + max(15.0, float(timeout_seconds))
        cleared_at = None
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                progress("{}：已取消人工验证".format(label))
                return None
            try:
                if page.is_closed():
                    progress("{}：可见窗口被关闭，视为放弃验证".format(label))
                    return None
                challenged = bool(has_challenge(page))
            except PlaywrightError:
                challenged = True
            if challenged:
                cleared_at = None
            else:
                if cleared_at is None:
                    cleared_at = time.monotonic()
                elif time.monotonic() - cleared_at >= STABLE_SECONDS:
                    break
            time.sleep(POLL_SECONDS)
        else:
            progress("{}：人工验证超时，本轮放弃".format(label))
            return None
        state = context.storage_state()
        if adopt:
            # 抖音把验证绑定在浏览器指纹上：把 Cookie 搬到新的无头上下文往往又被拦。
            # 所以直接把「已通过验证的这个会话」交回调用方继续用。
            state = dict(state)
            state["__adopted__"] = {"browser": browser, "context": context, "page": page}
            progress("{}：验证完成，已接管该窗口继续后续动作（窗口保持打开）".format(label))
            keep_open = True  # 交给调用方管理，finally 里不关
            return state
        progress("{}：验证完成，已把新的会话状态带回后台，继续原任务".format(label))
        return state
    except Exception as error:  # noqa: BLE001 - 人工接管失败不影响主流程的失败处理
        progress("{}：人工接管异常（{}）".format(label, str(error).splitlines()[0][:160]))
        return None
    finally:
        try:
            if browser is not None and not keep_open:
                browser.close()
        finally:
            if own_playwright and playwright is not None and not keep_open:
                playwright.stop()
