"""消息聚合的通知判定：只推「新会话 / 未读变大」，首次只建基线。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)

from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.models import AccountProfile, SessionStatus  # noqa: E402
from dyops.ui_message_center import MessageCenterPage  # noqa: E402


class MessageCenterNotifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        config = AppConfig(database_path=os.path.join(self._temp.name, "mc.db"))
        self.database = Database(config.database_path)
        self.database.initialize()
        self.account_id = self.database.create_account(
            "测试号", b"state", AccountProfile(nickname="测试号")
        )
        self.database.set_session_status(self.account_id, SessionStatus.VALID)
        self.page = MessageCenterPage()
        self.page.set_database(self.database)
        self.page._current_id = self.account_id
        # 不联动真实网络/声音，只验证判定逻辑
        self.page._config = {
            "sound_enabled": False, "sound_file": "", "webhook_type": "none",
            "poll_seconds": 20, "background_monitor": False, "monitor_limit": 1,
        }

    def tearDown(self) -> None:
        self.page.shutdown()
        self.page.deleteLater()
        self._temp.cleanup()

    def _feed(self, rows):
        self.page._on_conversations(self.account_id, rows)

    def test_first_snapshot_is_baseline_and_does_not_notify(self):
        self._feed([
            {"name": "甲", "snippet": "你好", "unread": 1},
            {"name": "乙", "snippet": "在吗", "unread": 0},
        ])
        self.assertEqual(len(self.database.load_message_center_state(self.account_id)), 2)
        # 基线不推送、也不该出现新私信提示
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_unread_increase_notifies(self):
        self._feed([{"name": "甲", "snippet": "你好", "unread": 1}])
        self._feed([{"name": "甲", "snippet": "你好", "unread": 3}])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_new_conversation_notifies(self):
        self._feed([{"name": "甲", "snippet": "你好", "unread": 0}])
        self._feed([
            {"name": "甲", "snippet": "你好", "unread": 0},
            {"name": "丙", "snippet": "新来的", "unread": 2},
        ])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_unchanged_snapshot_does_not_notify_again(self):
        rows = [
            {"name": "甲", "snippet": "你好", "unread": 3},
            {"name": "乙", "snippet": "在吗", "unread": 0},
        ]
        self._feed(rows)
        self._feed(rows)   # 与基线一致：不应推
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_unread_total_written_to_database(self):
        self._feed([
            {"name": "甲", "snippet": "a", "unread": 3},
            {"name": "乙", "snippet": "b", "unread": 2},
        ])
        self.assertEqual(self.database.message_center_unread_total(), 5)

    def test_account_combo_mirrors_usable_accounts_and_switches(self):
        """顶部账号下拉：只列可用账号，且与左侧列表联动。"""
        second = self.database.create_account(
            "第二个号", b"state", AccountProfile(nickname="第二个号")
        )
        self.database.set_session_status(second, SessionStatus.VALID)
        expired = self.database.create_account(
            "过期号", b"state", AccountProfile(nickname="过期号")
        )
        self.database.set_session_status(expired, SessionStatus.EXPIRED)
        self.page.refresh_accounts()

        ids = [self.page.account_combo.itemData(i) for i in range(self.page.account_combo.count())]
        self.assertEqual(len(ids), 2)
        self.assertIn(self.account_id, ids)
        self.assertIn(second, ids)
        self.assertNotIn(expired, ids)

        switched = []
        self.page._show_account = lambda account_id: switched.append(account_id)
        index = self.page.account_combo.findData(second)
        self.page.account_combo.setCurrentIndex(index)
        self.assertEqual(switched, [second])

    def test_monitor_targets_respect_limit_and_status(self):
        """后台监听只挑「启用 + 会话有效」的账号，且不超过上限。"""
        ids = []
        for index in range(4):
            account_id = self.database.create_account(
                "号{}".format(index), b"state", AccountProfile(nickname="号{}".format(index))
            )
            self.database.set_session_status(account_id, SessionStatus.VALID)
            ids.append(account_id)
        expired = self.database.create_account(
            "过期号", b"state", AccountProfile(nickname="过期号")
        )
        self.database.set_session_status(expired, SessionStatus.EXPIRED)
        self.page.refresh_accounts()
        self.page._current_id = self.account_id

        self.page._config["background_monitor"] = False
        self.assertEqual(self.page._monitor_targets(), [self.account_id])

        self.page._config["background_monitor"] = True
        self.page._config["monitor_limit"] = 3
        # 跟随账号代理时只监听当前账号，这里验证的是「上限/有效性」本身
        self.page._config["proxy_mode"] = "none"
        targets = self.page._monitor_targets()
        self.assertEqual(len(targets), 3)
        self.assertEqual(targets[0], self.account_id)
        self.assertNotIn(expired, targets)

    def test_settings_dialog_exposes_monitor_options(self):
        from dyops.ui_message_center import MessageCenterSettingsDialog

        dialog = MessageCenterSettingsDialog({
            "poll_seconds": 15, "background_monitor": True, "monitor_limit": 3,
            "sound_enabled": True, "sound_file": "/tmp/a.wav",
            "webhook_type": "feishu", "webhook_url_feishu": "https://x",
            "webhook_url_dingtalk": "", "webhook_secret_dingtalk": "",
        })
        try:
            values = dialog.values()
            self.assertEqual(values["poll_seconds"], 15)
            self.assertTrue(values["background_monitor"])
            self.assertEqual(values["monitor_limit"], 3)
            self.assertEqual(values["sound_file"], "/tmp/a.wav")
        finally:
            dialog.deleteLater()

    def test_disappeared_conversation_is_dropped_from_state(self):
        """会话在页面上消失了，未读不能继续累加（否则角标永久虚高）。"""
        self._feed([
            {"name": "甲", "snippet": "a", "unread": 3},
            {"name": "乙", "snippet": "b", "unread": 2},
        ])
        self.assertEqual(self.database.message_center_unread_total(), 5)

        self._feed([{"name": "甲", "snippet": "a", "unread": 1}])
        state = self.database.load_message_center_state(self.account_id)
        self.assertEqual(sorted(state), ["甲"])
        self.assertEqual(self.database.message_center_unread_total(), 1)

    def test_empty_rows_do_not_wipe_state(self):
        self._feed([{"name": "甲", "snippet": "a", "unread": 1}])
        self._feed([])   # 页面还没加载完
        self.assertEqual(len(self.database.load_message_center_state(self.account_id)), 1)


if __name__ == "__main__":
    unittest.main()
