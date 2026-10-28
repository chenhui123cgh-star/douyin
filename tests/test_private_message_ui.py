from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QFrame
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPoint, QSettings, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.models import AccountProfile
from dyops.private_message_runtime import SendOutcome, MessageCancelled
from dyops.private_message_handoff import VerificationViewSession
from dyops.ui_main import MainWindow
from dyops.ui_private_message import PrivateMessagePage
from tests.test_private_message_runtime import Credentials, Transport


_SETTINGS_TMP = None


def setUpModule():
    # Never read or write the operator's saved task parameters during a test run.
    global _SETTINGS_TMP
    _SETTINGS_TMP = tempfile.TemporaryDirectory()
    PrivateMessagePage.SETTINGS_OVERRIDE = QSettings(
        os.path.join(_SETTINGS_TMP.name, "task-params.ini"), QSettings.IniFormat
    )


def tearDownModule():
    PrivateMessagePage.SETTINGS_OVERRIDE = None
    if _SETTINGS_TMP is not None:
        _SETTINGS_TMP.cleanup()


class MessageUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "ui.sqlite")
        self.db.initialize()
        self.db.create_account("测试账号", b"state", profile=AccountProfile(uid="100"))
        self.template = self.db.save_private_message_template("模板", "你好{昵称}")
        self.window = MainWindow(self.db, Credentials(), EdgeBrowserService(AppConfig()), "fixture")
        self.page = self.window.private_message_page
        self.page.template_combo.setCurrentIndex(1)
        self.page.account_limit.setValue(1)
        self.page.global_limit.setValue(1)
        self.page.push_comments([{"uid": "200", "sec_uid": "sec200", "nickname": "本地用户"}])
        self.page.follow_option.setChecked(False)
        self.page.like_option.setChecked(False)
        self.page.favorite_option.setChecked(False)
        self.window._show_warning = lambda *_: None

    def tearDown(self):
        if self.window.worker:
            self.window.worker.request_stop()
            self.wait_until(lambda: self.window.worker is None)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def wait_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.01)
        self.fail("等待后台状态超时")

    def test_start_button_reaches_worker_and_persists_confirmed_result(self):
        fake = Transport()
        self.window.private_message_content_page.name_input.setText("未保存草稿")
        self.window.private_message_content_page.editor.setPlainText("保留这段内容")
        with patch("dyops.ui_main.PrivateMessageBrowserTransport", return_value=fake) as constructor:
            self.page.start_task_button.click()
            self.assertIsNotNone(self.window.worker)
            # The primary button stays clickable while running so it can stop.
            self.assertTrue(self.page.start_task_button.isEnabled())
            self.assertEqual(self.page.start_task_button.text(), "运行中")
            self.assertTrue(self.page.pause_task_button.isEnabled())
            self.wait_until(lambda: self.window.worker is None)
            self.assertTrue(constructor.call_args[1]["headless"])
            # Challenges now hand off to a real visible Edge window; the Qt
            # screenshot dialog is an opt-in fallback, never the default.
            self.assertIsNone(constructor.call_args[1].get("manual_view_factory"))
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][1]["message"], "你好本地用户")
        self.assertEqual(self.db.list_private_message_targets()[0]["status"], "已发送")
        self.assertTrue(self.page.start_task_button.isEnabled())
        self.assertEqual(self.page.start_task_button.text(), "立即启动")
        self.assertEqual(self.window.private_message_content_page.editor.toPlainText(), "保留这段内容")
        self.assertEqual(self.window.private_message_content_page.name_input.text(), "未保存草稿")

    def test_stale_probe_defaults_migrate_once_then_respect_operator(self):
        original = PrivateMessagePage.SETTINGS_OVERRIDE
        store = QSettings(os.path.join(self.temp.name, "legacy.ini"), QSettings.IniFormat)
        store.setValue("private_message/account_limit", 1)
        store.setValue("private_message/global_limit", 1)
        store.setValue("private_message/interval_min_seconds", 30)
        store.setValue("private_message/interval_max_seconds", 120)
        PrivateMessagePage.SETTINGS_OVERRIDE = store
        try:
            self.page._restore_task_parameters()
            self.assertEqual(self.page.account_limit.value(), 20)
            self.assertEqual(self.page.global_limit.value(), 0)
            self.assertEqual(self.page.interval_max_seconds.value(), 90)
            # After migration the operator's own edits must survive a restart.
            self.page.account_limit.setValue(5)
            self.page.save_task_parameters()
            self.page._restore_task_parameters()
            self.assertEqual(self.page.account_limit.value(), 5)
        finally:
            PrivateMessagePage.SETTINGS_OVERRIDE = original

    def test_pause_resume_stop_and_running_delete_guard(self):
        started = threading.Event()
        def handler(snapshot, commit, stop):
            started.set()
            while not stop.wait(.02):
                pass
            raise MessageCancelled("已停止")
        with patch("dyops.ui_main.PrivateMessageBrowserTransport", return_value=Transport(handler)):
            self.page.start_task_button.click()
            self.wait_until(started.is_set)
            self.page.pause_task_button.click()
            self.assertTrue(self.window._private_pause.paused.is_set())
            self.assertEqual(self.page.pause_task_button.text(), "继续")
            self.page.remove_all_targets()
            self.assertEqual(len(self.db.list_private_message_targets()), 1)
            self.page.pause_task_button.click()
            self.assertFalse(self.window._private_pause.paused.is_set())
            self.assertEqual(self.page.start_task_button.text(), "运行中")
            self.page.start_task_button.click()
            self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(self.db.list_private_message_targets()[0]["status"], "待发送")

    def test_only_saved_template_snapshot_used_and_preview_has_no_usage(self):
        self.db.save_private_message_template("模板", "已更新{UID}", self.template)
        self.page.start_task(execute=False)
        self.assertEqual(self.page._send_plan[0]["message"], "已更新200")
        self.assertEqual(self.db.list_private_message_attempts(), [])
        self.assertFalse(self.db.list_private_message_templates()[0]["call_stats"])

    def test_failed_and_unknown_targets_not_automatically_assigned(self):
        with self.db.connect() as conn:
            conn.execute("UPDATE private_message_targets SET status='结果未知'")
            conn.commit()
        self.page.start_task(execute=False)
        self.assertEqual(self.page._send_plan, [])
        self.assertIn("没有待发送目标", self.page.operation_status.text())

    def test_nested_and_reversed_braces_rejected(self):
        for text in ("{昵称}}{", "{{昵称}}", "}{"):
            self.assertTrue(self.page._has_unbalanced_template_braces([text]))

    def test_original_verification_view_forwards_coordinates_and_closes_on_finish(self):
        session = VerificationViewSession()
        image = QImage(200, 100, QImage.Format.Format_RGB32)
        image.fill(QColor("white"))
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        buffer.close()
        geometry = (10.0, 20.0, 200.0, 100.0)
        session.publish(bytes(data), 200, 100, geometry)
        self.window._open_private_verification_dialog(session)
        dialog = self.window._private_verification_dialog
        dialog.refresh_frame()
        self.assertTrue(session.ready.is_set())
        QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=QPoint(50, 25))
        commands = [session.actions.get_nowait(), session.actions.get_nowait()]
        self.assertEqual([row[0] for row in commands], ["down", "up"])
        self.assertEqual(commands[0][1:4], (0.25, 0.25, geometry))
        session.close()
        dialog.refresh_frame()
        self.assertIsNone(self.window._private_verification_dialog)
        self.assertFalse(session.cancelled.is_set())

    def test_closing_original_verification_view_cancels_not_confirms(self):
        session = VerificationViewSession()
        self.window._open_private_verification_dialog(session)
        self.window._private_verification_dialog.reject()
        self.assertTrue(session.cancelled.is_set())
        self.assertFalse(session.finished.is_set())
        self.assertIsNone(self.window._private_verification_dialog)

    def test_bottom_cards_share_height_and_step_down_on_short_pages(self):
        """底部两卡片等高；页面变矮时自动退回紧凑高度，保证不顶出屏幕。"""
        page = self.page
        with patch.object(page, "height", return_value=800):
            page._sync_bottom_card_height()
        self.assertEqual(page.task_log_panel.maximumHeight(), page.BOTTOM_CARD_HEIGHT)
        with patch.object(page, "height", return_value=520):
            page._sync_bottom_card_height()
        self.assertEqual(page.task_log_panel.maximumHeight(), page.BOTTOM_CARD_HEIGHT_COMPACT)

        # 真实布局下两张卡片等高：左侧配置卡片跟着日志卡片走
        self.window.resize(1360, 840)
        self.window.show()
        self.app.processEvents()
        log_height = page.task_log_panel.height()
        self.assertGreaterEqual(log_height, page.BOTTOM_CARD_HEIGHT_COMPACT)
        config_card = next(
            widget for widget in page.findChildren(QFrame)
            if widget.objectName() == "panel" and abs(widget.y() - page.task_log_panel.y()) <= 2
        )
        self.assertEqual(config_card.height(), log_height)


class _FakeTray:
    """只记录 showMessage 的假托盘，避免测试依赖真实系统托盘。"""

    def __init__(self) -> None:
        self.messages = []

    def showMessage(self, title, message, icon=None, timeout=0) -> None:
        self.messages.append((title, message))


class TaskFinishedNoticeTests(unittest.TestCase):
    """任务结束提醒：只有窗口不在前台时才闪任务栏 + 弹托盘气泡。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "notice.sqlite")
        self.db.initialize()
        self.db.create_account("测试账号", b"state", profile=AccountProfile(uid="100"))
        self.window = MainWindow(self.db, Credentials(), EdgeBrowserService(AppConfig()), "fixture")

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.temp.cleanup()

    def test_active_window_gets_no_extra_popup(self):
        tray = _FakeTray()
        with patch.object(self.window, "isActiveWindow", return_value=True), \
                patch.object(self.window, "isMinimized", return_value=False), \
                patch.object(self.window, "_ensure_tray_icon", return_value=tray), \
                patch("dyops.ui_main.QApplication.alert") as alert:
            self.window._notify_private_task_finished(
                {"sent": 3, "failed": 1, "unknown": 0, "needs_human": 0}
            )
        self.assertEqual(tray.messages, [])
        alert.assert_not_called()

    def test_background_window_is_alerted_with_run_summary(self):
        tray = _FakeTray()
        with patch.object(self.window, "isActiveWindow", return_value=False), \
                patch.object(self.window, "_ensure_tray_icon", return_value=tray), \
                patch("dyops.ui_main.QApplication.alert") as alert:
            self.window._notify_private_task_finished(
                {"sent": 3, "failed": 1, "unknown": 2, "needs_human": 4}
            )
        alert.assert_called_once()
        self.assertEqual(len(tray.messages), 1)
        title, message = tray.messages[0]
        self.assertEqual(title, "私信任务已结束")
        for expected in ("已发送 3", "失败 1", "结果未知 2", "待人工 4"):
            self.assertIn(expected, message)

    def test_tray_icon_is_optional_when_the_platform_has_none(self):
        """系统托盘不可用（无桌面 / 被禁用）时必须安静返回 None，不能抛异常。"""
        with patch("dyops.ui_main.QSystemTrayIcon.isSystemTrayAvailable", return_value=False):
            self.assertIsNone(self.window._ensure_tray_icon())


if __name__ == "__main__":
    unittest.main()
