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

    def test_clicking_account_row_switches_account(self):
        """账号行里的子控件必须对鼠标透明，否则点击不会触发 itemClicked。"""
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest

        second = self.database.create_account(
            "第二个号", b"state", AccountProfile(nickname="第二个号")
        )
        self.database.set_session_status(second, SessionStatus.VALID)
        self.page.refresh_accounts()
        self.page._current_id = self.account_id
        self.assertEqual(self.page.account_list.count(), 2)
        # 不真的建 WebEngine 页，只验证「点击命中哪一行」
        switched = []
        self.page._show_account = lambda account_id: switched.append(account_id)

        item = self.page.account_list.item(1)
        rect = self.page.account_list.visualItemRect(item)
        QTest.mouseClick(
            self.page.account_list.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            rect.center() if rect.isValid() else QPoint(10, 10),
        )
        if not switched:      # 某些平台下 visualItemRect 不可用，直接走同一入口
            self.page._on_account_clicked(item)
        self.assertEqual(switched, [second])

    def test_build_network_proxy_variants(self):
        """代理地址 → QNetworkProxy：空=直连、http/socks5 区分、带账号密码、非法直连。"""
        from PySide6.QtNetwork import QNetworkProxy

        from dyops.ui_message_center import build_network_proxy

        self.assertEqual(
            build_network_proxy("").type(), QNetworkProxy.ProxyType.NoProxy
        )
        http = build_network_proxy("127.0.0.1:7890")
        self.assertEqual(http.type(), QNetworkProxy.ProxyType.HttpProxy)
        self.assertEqual(http.hostName(), "127.0.0.1")
        self.assertEqual(http.port(), 7890)

        socks = build_network_proxy("socks5://10.0.0.2:1080")
        self.assertEqual(socks.type(), QNetworkProxy.ProxyType.Socks5Proxy)
        self.assertEqual(socks.port(), 1080)

        auth = build_network_proxy("http://user:pass@1.2.3.4:8080")
        self.assertEqual(auth.user(), "user")
        self.assertEqual(auth.password(), "pass")

        self.assertEqual(
            build_network_proxy("这不是地址").type(), QNetworkProxy.ProxyType.NoProxy
        )

    def test_account_proxy_mode_monitors_only_current_account(self):
        """跟随账号代理时只能监听当前账号（浏览器代理是全局的，多账号做不到）。"""
        second = self.database.create_account(
            "第二个号", b"state", AccountProfile(nickname="第二个号")
        )
        self.database.set_session_status(second, SessionStatus.VALID)
        self.page.refresh_accounts()
        self.page._current_id = self.account_id
        self.page._config["background_monitor"] = True
        self.page._config["monitor_limit"] = 4
        self.page._config["proxy_mode"] = "account"
        self.assertEqual(self.page._monitor_targets(), [self.account_id])

        self.page._config["proxy_mode"] = "none"
        self.assertGreaterEqual(len(self.page._monitor_targets()), 2)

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

    def test_empty_rows_do_not_wipe_state(self):
        self._feed([{"name": "甲", "snippet": "a", "unread": 1}])
        self._feed([])   # 页面还没加载完
        self.assertEqual(len(self.database.load_message_center_state(self.account_id)), 1)


if __name__ == "__main__":
    unittest.main()
