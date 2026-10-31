"""端到端验证「提取 IP」：本地起一个假的服务商接口，点按钮看能不能入库。

覆盖三种服务商常见返回格式：
  1. 纯文本，一行一个 ip:port
  2. JSON 数组，ip / port 分成两个字段（大多数国内服务商）
  3. JSON 对象，只有一个 proxy 字段
"""
from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dyops import proxy as proxy_module
from dyops.config import AppConfig
from dyops.database import Database
from dyops.ui_settings import SettingsPage

CASES = {
    "/plain": ("text", "1.1.1.1:8001\n1.1.1.2:8002\n1.1.1.3:8003\n"),
    "/json": (
        "json",
        json.dumps(
            {
                "code": 0,
                "data": [
                    {"ip": "2.2.2.1", "port": 9101},
                    {"ip": "2.2.2.2", "port": 9102, "username": "u", "password": "p"},
                ],
            }
        ),
    ),
    "/single": ("json", json.dumps({"proxy": "3.3.3.1:9201", "expire": 3600})),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        entry = CASES.get(self.path)
        if entry is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ctype, body = entry          # CASES 里是 (类型, 正文)
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8" if ctype == "json"
            else "text/plain; charset=utf-8",
        )
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # 静音，别刷屏
        pass


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("假服务商接口已启动: http://127.0.0.1:{}".format(port))

    app = QApplication(sys.argv)
    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    db.delete_proxies([r["address"] for r in db.list_proxies()])

    page = SettingsPage()
    page.set_database(db)
    page.proxy_timeout.setValue(5)
    page.show()
    app.processEvents()

    for path, (kind, body) in CASES.items():
        url = "http://127.0.0.1:{}{}".format(port, path)
        before = page.proxy_table.rowCount()
        page.proxy_api_url.setText(url)
        QTest.mouseClick(page.fetch_btn, Qt.MouseButton.LeftButton)
        app.processEvents()
        after = page.proxy_table.rowCount()
        added = [r["address"] for r in db.list_proxies()]
        print("\n{} -> 返回格式 {}\n  原始内容: {!r}".format(path, kind, body[:70]))
        print("  表格 {} -> {} 行".format(before, after))
        print("  库内: {}".format(added))

    # 无效链接
    page.proxy_api_url.setText("http://127.0.0.1:{}/nothing".format(port))
    before = page.proxy_table.rowCount()
    QTest.mouseClick(page.fetch_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    print("\n无效链接 -> 表格 {} -> {} 行（应不变，且弹出错误提示）".format(
        before, page.proxy_table.rowCount()))

    # 直接测 fetch 的解析结果
    print("\n=== 直接调 fetch 校验解析 ===")
    for path in CASES:
        url = "http://127.0.0.1:{}{}".format(port, path)
        print("  {} -> {}".format(path, proxy_module.fetch(url, "http", 5)))

    db.delete_proxies([r["address"] for r in db.list_proxies()])
    print("\n已清理：{}".format(db.list_proxies()))
    server.shutdown()
    page.close()


if __name__ == "__main__":
    main()
