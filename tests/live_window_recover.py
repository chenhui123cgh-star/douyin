"""真机验收：把浏览器窗口丢到屏幕外，再点「找回窗口」，必须能搬回来。

对应现场问题：验证/登录窗口跑到屏幕外或被最小化后，用户用鼠标也拖不回来。
本脚本走真实 Chromium 窗口 + 真实 Win32 调用，验证顺序：

1. 起一个可见 Chromium，打开抖音首页（标题里含「抖音」）；
2. 主动把窗口挪到屏幕外（模拟副屏拔掉后的残留坐标）；
3. 调 window_layout.bring_windows_back()（= GUI 上的「找回窗口」）；
4. 读回窗口坐标，必须完整落在主屏内；
5. 再最小化一次，调同一个接口，必须还原。

用法（真机，不要 offscreen）：

    python tests/live_window_recover.py
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from playwright.sync_api import sync_playwright

from dyops import window_layout
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig


def report(text: str) -> None:
    print(text, flush=True)


def find_our_window(keyword: str = "抖音"):
    for item in window_layout.list_browser_windows():
        if keyword in item.title:
            return item
    return None


def main() -> int:
    service = EdgeBrowserService(AppConfig())
    executable = service.require_edge()
    report("内核：{}".format(executable))
    report("主屏：{}".format(window_layout.primary_screen()))

    failures = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**service.launch_options(executable, False))
        try:
            context = service._new_context(browser, None)
            page = context.new_page()
            try:
                page.goto("https://www.douyin.com/?recommend=1", wait_until="commit", timeout=30000)
            except Exception as error:  # noqa: BLE001 - 网慢不影响窗口测试
                report("打开抖音首页失败（不影响窗口测试）：{}".format(str(error).splitlines()[0][:80]))
            page.wait_for_timeout(2500)

            item = find_our_window()
            if item is None:
                report("失败：没有枚举到标题含「抖音」的浏览器窗口")
                return 1
            report("找到窗口：{}｜初始 rect={}".format(item.title[:30], item.rect))

            # 1) 丢到屏幕外
            window_layout.move_window(item.handle, (4200, 2600, 1200, 800), foreground=False)
            time.sleep(0.6)
            dumped = find_our_window()
            report("挪到屏幕外后 rect={}".format(dumped.rect if dumped else "窗口丢失"))
            if dumped and window_layout.is_reachable(dumped.rect, window_layout.virtual_screen()):
                failures.append("窗口没有被挪到屏幕外，测试无效")

            # 2) 点「找回窗口」
            handled = window_layout.bring_windows_back()
            time.sleep(0.6)
            back = find_our_window()
            if back is None:
                failures.append("找回后找不到窗口")
            else:
                reachable = window_layout.is_reachable(back.rect, window_layout.virtual_screen())
                report("找回窗口：处理 {} 个｜rect={}｜可点={}".format(handled, back.rect, reachable))
                if not reachable:
                    failures.append("窗口仍然在屏幕外（rect={}）".format(back.rect))
                screen = window_layout.primary_screen()
                if back.left + back.width > screen[0] or back.top + back.height > screen[1]:
                    failures.append("窗口超出主屏右/下边界（rect={}）".format(back.rect))

            # 3) 最小化后再找回
            import ctypes

            ctypes.windll.user32.ShowWindow(item.handle, 6)  # SW_MINIMIZE
            time.sleep(0.6)
            minimized = find_our_window()
            report("最小化后 minimized={}".format(minimized.minimized if minimized else "窗口丢失"))
            window_layout.bring_windows_back()
            time.sleep(0.8)
            restored = find_our_window()
            if restored is None:
                failures.append("最小化后找不回窗口")
            else:
                report("还原后 minimized={}｜rect={}".format(restored.minimized, restored.rect))
                if restored.minimized:
                    failures.append("最小化后没有被还原")
        finally:
            try:
                browser.close()
            except Exception:
                pass

    if failures:
        report("结果：失败")
        for line in failures:
            report("  - {}".format(line))
        return 1
    report("结果：通过（屏幕外窗口能搬回、最小化能还原）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
