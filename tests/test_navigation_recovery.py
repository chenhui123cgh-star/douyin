"""私信 goto 超时的兜底：服务端迟迟不 commit 时，脚本跳转要能把页面接过去。"""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.config import AppConfig
from dyops.private_message_browser import PrivateMessageBrowserTransport

DELAY_SECONDS = 1.5


class _SlowHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server 约定
        time.sleep(DELAY_SECONDS)
        body = "<html><body><h1>慢页面</h1></body></html>".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):  # noqa: A003 - 静音
        pass


class NavigationRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _transport(self):
        transport = PrivateMessageBrowserTransport.__new__(PrivateMessageBrowserTransport)
        transport.origin = "http://127.0.0.1:{}".format(self.port)
        transport.timeout_ms = 15000
        return transport

    def test_probe_proxy_reports_direct_and_dead_proxy(self) -> None:
        transport = self._transport()

        class _Direct:
            def proxy_for(self, _account_id):
                return ""

        transport.service = _Direct()
        self.assertEqual(transport._probe_proxy("a")["proxy"], "direct")

        class _Dead:
            def proxy_for(self, _account_id):
                return "http://127.0.0.1:9"

        transport.service = _Dead()
        out = transport._probe_proxy("a")
        self.assertEqual(out["proxy"], "127.0.0.1:9")
        self.assertIn("proxy_tcp_error", out, "代理连不上要能在诊断里看出来")

    def test_recover_navigation_when_commit_is_slow(self) -> None:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright

        url = "http://127.0.0.1:{}/user/abc".format(self.port)
        transport = self._transport()
        exe = AppConfig().resolved_browser_executable()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=str(exe), headless=False,
                args=["--headless=new", "--no-sandbox", "--disable-gpu"],
            )
            page = browser.new_page()
            try:
                # 600ms 不够服务端 1.5s 才响应 → goto 必然超时
                with self.assertRaises(PlaywrightTimeoutError):
                    page.goto(url, wait_until="commit", timeout=600)
                self.assertTrue(
                    transport._recover_navigation(
                        page, url, None, None, timeout_ms=6000, allow_any_origin=True
                    ),
                    "脚本跳转应该能把页面接过去",
                )
                self.assertTrue(page.url.startswith(url))
                self.assertIn("慢页面", page.content())
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
