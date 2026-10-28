"""Render an isolated UI after a real Edge/local-fixture send (never production DB)."""
from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.models import AccountProfile
from dyops.private_message_browser import PrivateMessageBrowserTransport
from dyops.styles import APP_STYLESHEET
from dyops.ui_main import MainWindow
from dyops.ui_private_message import PrivateMessagePage
from tests.test_private_message_browser import LocalBrowserTests


def main():
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)
    LocalBrowserTests.setUpClass()
    try:
        origin = LocalBrowserTests.origin
        storage = {"cookies": [{"name": "sessionid", "value": "fixture", "url": origin, "expires": -1}], "origins": []}
        class Credentials:
            def decrypt_json(self, _):
                return storage
            def encrypt_json(self, _):
                return b"fixture-only"
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "preview.sqlite")
            db.initialize()
            db.create_account("本地测试发送账号", b"fixture", profile=AccountProfile(uid="100", sec_uid="self"))
            db.save_private_message_template("本地端到端验收", "你好，{昵称} 🙂")
            db.upsert_private_message_targets([{"uid": "200", "sec_uid": "sec200", "nickname": "本地测试接收者", "aweme_id": "123"}])
            settings = QSettings(str(Path(tmp) / "pm.ini"), QSettings.Format.IniFormat)
            service = EdgeBrowserService(AppConfig())
            with patch.object(PrivateMessagePage, "_task_settings", lambda self: settings):
                window = MainWindow(db, Credentials(), service, str(service.require_edge()))
                window.resize(1420, 900)
                window.show()
                window._select_page(4)
                page = window.private_message_page
                page.template_combo.setCurrentIndex(1)
                page.account_limit.setValue(1)
                page.global_limit.setValue(1)
                page.follow_option.setChecked(False)
                page.like_option.setChecked(False)
                page.favorite_option.setChecked(False)
                factory = lambda *_args, **_kwargs: PrivateMessageBrowserTransport(service, headless=True, origin=origin, timeout_ms=3000)
                with patch("dyops.ui_main.PrivateMessageBrowserTransport", side_effect=factory):
                    page.start_task_button.click()
                    deadline = time.monotonic() + 40
                    while window.worker and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(.02)
                    if window.worker:
                        window.worker.request_stop()
                        raise RuntimeError("fixture UI task timed out")
                assert db.list_private_message_targets()[0]["status"] == "已发送"
                page.append_task_log("验收环境：127.0.0.1 本地模拟页面，未向真实用户发送。")
                app.processEvents()
                window.grab().save(str(output / "private-message-verified.png"))
                window._select_page(5)
                window.private_message_content_page.content_tabs.setCurrentIndex(1)
                panel = window.private_message_content_page.sensitive_panel
                panel.input.setPlainText("你好，{昵称}\n欢迎交流，UID：{UID}")
                panel.apply_preset("ultra")
                panel.process()
                panel.show_invisible.setChecked(True)
                window.private_message_content_page.content_scroll.ensureWidgetVisible(panel)
                app.processEvents()
                window.grab().save(str(output / "sensitive-verified.png"))
                window.close()
                print(output / "private-message-verified.png")
                print(output / "sensitive-verified.png")
    finally:
        LocalBrowserTests.tearDownClass()


if __name__ == "__main__":
    main()
