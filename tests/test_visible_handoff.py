"""人工接管可见窗口的单元测试（用假 Playwright，不真开浏览器）。"""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import visible_handoff


class FakePage:
    def __init__(self, closed=False):
        self._closed = closed
        self.url = "https://www.douyin.com/"
        self.goto_calls = []

    def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append(url)

    def is_closed(self):
        return self._closed


class FakeContext:
    def __init__(self, page):
        self._page = page
        self.closed = False
        self.cookies_added = []

    def new_page(self):
        return self._page

    def storage_state(self):
        return {"cookies": [{"name": "sessionid", "value": "x"}], "origins": []}

    def add_cookies(self, cookies):
        self.cookies_added.extend(cookies)


class FakeBrowser:
    def __init__(self, context):
        self._context = context
        self.closed = False

    def new_context(self, **kwargs):
        return self._context

    def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, browser, launches):
        self._browser = browser
        self.launches = launches

    def launch(self, executable_path=None, headless=True, args=None):
        self.launches.append({"executable_path": executable_path, "headless": headless,
                              "args": list(args or [])})
        return self._browser


class FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium
        self.stopped = False

    def stop(self):
        self.stopped = True


class FakeStarter:
    def __init__(self, playwright):
        self._pw = playwright

    def start(self):
        return self._pw


class FakeService:
    def require_edge(self):
        return "msedge.exe"


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self._original_playwright = visible_handoff.sync_playwright
        self._original_stable = visible_handoff.STABLE_SECONDS
        self._original_poll = visible_handoff.POLL_SECONDS
        self._original_focus = visible_handoff.window_layout.focus_verification_window
        visible_handoff.STABLE_SECONDS = 0.01
        visible_handoff.POLL_SECONDS = 0.01
        # 打桩：真实现会枚举系统窗口并等 1.5 秒，测试里既慢又会误碰真实窗口
        self.focus_calls = []
        visible_handoff.window_layout.focus_verification_window = (
            lambda keywords=None, wait_seconds=0.0, width=1180, height=820: (
                self.focus_calls.append(wait_seconds) or True
            )
        )
        self.logs = []
        self.launches = []

    def tearDown(self):
        visible_handoff.sync_playwright = self._original_playwright
        visible_handoff.STABLE_SECONDS = self._original_stable
        visible_handoff.POLL_SECONDS = self._original_poll
        visible_handoff.window_layout.focus_verification_window = self._original_focus

    def _install(self, page):
        context = FakeContext(page)
        browser = FakeBrowser(context)
        chromium = FakeChromium(browser, self.launches)
        playwright = FakePlaywright(chromium)
        visible_handoff.sync_playwright = lambda: FakeStarter(playwright)
        return browser, playwright

    def test_returns_new_state_when_challenge_clears(self):
        page = FakePage()
        browser, playwright = self._install(page)
        answers = {"n": 0}

        def has_challenge(_page):
            answers["n"] += 1
            return answers["n"] <= 2  # 前两次还在验证，之后通过

        state = visible_handoff.handoff_verification(
            FakeService(), {"cookies": []}, "https://www.douyin.com/?recommend=1",
            has_challenge, threading.Event(), self.logs.append,
            timeout_seconds=5, label="养号",
        )
        self.assertIsNotNone(state)
        self.assertEqual(state["cookies"][0]["name"], "sessionid")
        self.assertTrue(browser.closed)
        self.assertTrue(playwright.stopped)
        # 必须用可见窗口（headless=False）
        self.assertFalse(self.launches[0]["headless"])
        self.assertTrue(any("请完成验证" in line or "完成验证" in line for line in self.logs))
        # 开窗后必须尝试把窗口摆回屏幕内并置前（否则用户看不到验证码）
        self.assertEqual(len(self.focus_calls), 1)

    def test_timeout_returns_none_and_closes(self):
        page = FakePage()
        browser, playwright = self._install(page)
        state = visible_handoff.handoff_verification(
            FakeService(), None, "https://www.douyin.com/",
            lambda _page: True, threading.Event(), self.logs.append,
            timeout_seconds=0.3, label="养号",
        )
        self.assertIsNone(state)
        self.assertTrue(browser.closed)
        self.assertTrue(playwright.stopped)

    def test_stop_event_aborts(self):
        page = FakePage()
        browser, playwright = self._install(page)
        stop = threading.Event()
        stop.set()
        state = visible_handoff.handoff_verification(
            FakeService(), None, "https://www.douyin.com/",
            lambda _page: True, stop, self.logs.append, timeout_seconds=5, label="自动回复",
        )
        self.assertIsNone(state)
        self.assertTrue(browser.closed)

    def test_closed_window_gives_up(self):
        page = FakePage(closed=True)
        browser, playwright = self._install(page)
        state = visible_handoff.handoff_verification(
            FakeService(), None, "https://www.douyin.com/",
            lambda _page: True, threading.Event(), self.logs.append,
            timeout_seconds=5, label="养号",
        )
        self.assertIsNone(state)
        self.assertTrue(browser.closed)

    def test_adopt_mode_keeps_window_open_for_caller(self):
        """验证通过后接管：窗口不能在这里关掉（会话和窗口指纹绑定）。"""
        page = FakePage()
        browser, playwright = self._install(page)
        state = visible_handoff.handoff_verification(
            FakeService(), None, "https://www.douyin.com/",
            lambda _page: False, threading.Event(), self.logs.append,
            timeout_seconds=5, label="养号", adopt=True,
        )
        self.assertIsNotNone(state)
        adopted = state["__adopted__"]
        self.assertIs(adopted["browser"], browser)
        self.assertIs(adopted["page"], page)
        self.assertFalse(browser.closed)
        self.assertFalse(playwright.stopped)


if __name__ == "__main__":
    unittest.main()
