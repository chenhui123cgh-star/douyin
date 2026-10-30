"""真实环境指纹体检：把浏览器实际暴露的值打出来，找自相矛盾的地方。

直接用线上那条路径（EdgeBrowserService._new_context）建 context，
所以测到的就是任务运行时真正暴露的指纹，不是另写一份配置来对照。

除了 JS 侧的值，还会起一个本地回显服务器读请求头，确认 `Sec-CH-UA` 与
`navigator.userAgentData.brands`、UA 字符串三处说的是同一个浏览器。

运行：python tests/live_fingerprint_probe.py
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from playwright.sync_api import sync_playwright

from dyops import fingerprint
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig


class _Echo(BaseHTTPRequestHandler):
    seen_headers: dict = {}

    def do_GET(self):  # noqa: N802 - http.server 的约定
        _Echo.seen_headers = {k.lower(): v for k, v in self.headers.items()}
        body = b"<!doctype html><title>echo</title><h1>echo</h1>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def start_echo() -> tuple:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:{}/".format(server.server_address[1])


def main() -> int:
    config = AppConfig()
    service = EdgeBrowserService(config)
    executable = config.resolved_browser_executable()
    account_id = "probe-account-001"
    version = service.browser_version()
    device = service.profile_manager.device(account_id, version)
    print("内核来源:", config.browser_source())
    print("内核路径:", executable)
    print("内核版本:", version)
    print("设备档案:", json.dumps(device, ensure_ascii=False))

    server, echo_url = start_echo()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**service.launch_options(executable, headless=True))
            context = service._new_context(browser, None, account_id=account_id)
            page = context.new_page()
            page.goto(echo_url, wait_until="domcontentloaded", timeout=20000)
            values = page.evaluate(fingerprint.audit_script(device))
            headers = dict(_Echo.seen_headers)

            print("\n=== 实际暴露值 ===")
            for key, value in values.items():
                print("  {:20s} {}".format(key, value))
            print("  {:20s} {}".format("sec-ch-ua(请求头)", headers.get("sec-ch-ua")))
            print("  {:20s} {}".format("sec-ch-ua-platform", headers.get("sec-ch-ua-platform")))
            print("  {:20s} {}".format("accept-language", headers.get("accept-language")))

            print("\n=== 一致性检查 ===")
            problems = []
            ua = str(values.get("user_agent") or "")
            if "HeadlessChrome" in ua:
                problems.append("UA 里带 HeadlessChrome（最直接的无头特征）")
            if values.get("webdriver"):
                problems.append("navigator.webdriver 为 true")
            if values.get("plugins", 0) < 3:
                problems.append("plugins 数量 {} 偏少（完整 Chromium 是 5）".format(values.get("plugins")))
            if not values.get("chrome_runtime"):
                problems.append("window.chrome.runtime 缺失（真 Chrome 有）")
            if values.get("language") != "zh-CN":
                problems.append("language 与 locale 不一致: {}".format(values.get("language")))
            if values.get("timezone") not in ("Asia/Shanghai", "Asia/Chongqing"):
                problems.append("时区不是中国时区: {}".format(values.get("timezone")))
            renderer = str(values.get("webgl") or "")
            if "SwiftShader" in renderer:
                problems.append("WebGL 落到软件渲染 SwiftShader（无 GPU 特征）")

            # 三处品牌必须一致：UA 字符串 / UA-CH 请求头 / JS userAgentData
            expected_major = str(device.get("ua_major") or "")
            if "Chrome/{}".format(expected_major) not in ua:
                problems.append("UA 主版本与内核不一致: {} vs {}".format(ua, expected_major))
            uad = values.get("user_agent_data") or {}
            brands = {b.get("brand"): b.get("version") for b in (uad.get("brands") or [])}
            if brands.get("Google Chrome") != expected_major:
                problems.append("JS brands 不是 Google Chrome {}: {}".format(expected_major, brands))
            header_brand = str(headers.get("sec-ch-ua") or "")
            if 'Google Chrome";v="{}"'.format(expected_major) not in header_brand:
                problems.append("Sec-CH-UA 请求头没对齐: {}".format(header_brand))

            # 硬件档案必须落地
            if values.get("hardware_concurrency") != device.get("hardware_concurrency"):
                problems.append(
                    "hardwareConcurrency 未按档案生效: {} vs {}".format(
                        values.get("hardware_concurrency"), device.get("hardware_concurrency")
                    )
                )
            if values.get("device_memory") != device.get("device_memory"):
                problems.append(
                    "deviceMemory 未按档案生效: {} vs {}".format(
                        values.get("device_memory"), device.get("device_memory")
                    )
                )

            screen = values.get("screen") or [0, 0]
            window = values.get("viewport") or [0, 0]
            if window[0] > screen[0] or window[1] > screen[1]:
                problems.append("窗口比屏幕还大: window={} screen={}".format(window, screen))

            if problems:
                for item in problems:
                    print("  [问题]", item)
            else:
                print("  未发现自相矛盾项")

            # 同账号第二次：所有指纹项必须一模一样（跨会话稳定）
            context2 = service._new_context(browser, None, account_id=account_id)
            page2 = context2.new_page()
            page2.goto(echo_url, wait_until="domcontentloaded", timeout=20000)
            values2 = page2.evaluate(fingerprint.audit_script(device))
            keys = (
                "user_agent",
                "hardware_concurrency",
                "device_memory",
                "screen",
                "viewport",
                "dpr",
                "timezone",
                "languages",
                "canvas_tail",
                "webgl",
                "user_agent_data",
            )
            diffs = [k for k in keys if values.get(k) != values2.get(k)]
            print("同账号两次启动指纹一致:", "是" if not diffs else "否 -> {}".format(diffs))
            context2.close()
            context.close()
            browser.close()
    finally:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
