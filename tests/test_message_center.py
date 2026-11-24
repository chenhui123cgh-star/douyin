"""消息聚合的通知判定：只推「新会话 / 未读变大」，首次只建基线。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_push_text_leads_with_message_body(self):
        """推送首行必须是客户说的话：手机通知只显示第一行，固定标题等于看不到正文。"""
        self.page._config = dict(
            self.page._config, webhook_type="feishu", webhook_url_feishu="https://example.invalid"
        )
        sent = []

        def fake_send(config, title, lines):
            sent.append((title, list(lines)))
            return True, "ok"

        self._feed([{"name": "甲", "snippet": "老内容", "unread": 0}])
        with patch("dyops.ui_message_center.notify.send_message", fake_send):
            self._feed([
                {"name": "甲", "snippet": "多少钱", "unread": 2},
                {"name": "乙", "snippet": "我也要一份", "unread": 1},
            ])
        title, lines = sent[0]
        self.assertIn("甲", title)
        self.assertIn("多少钱", title)
        self.assertTrue(any("我也要一份" in line for line in lines))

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

    # ------------------------------------------------ 接口轮询（纯 HTTP）的推送判定
    def _poll_row(self, message_id, at, inbound=True, text="在吗", cid="0:1:1:2"):
        return {
            "conversation_id": cid, "peer_uid": 123456, "peer_sec_uid": "",
            "last_message_id": message_id, "last_at": at,
            "last_inbound": inbound, "last_text": text, "last_kind": "text",
        }

    def test_http_poll_first_snapshot_is_baseline(self):
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000)])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_http_poll_new_conversation_notifies_after_baseline(self):
        """新客户第一次私信必须推：以前新会话一律当基线吃掉，最该提醒的一条被静默。"""
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000, cid="c-old")])
        self.page._on_poll_rows(self.account_id, [
            self._poll_row("m1", 1000, cid="c-old"),
            self._poll_row("n1", 2000, text="第一次来问价", cid="c-new"),
        ])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_http_poll_first_round_new_conversation_is_silent(self):
        """启动后的第一轮只建基线，不能把历史会话一次全推出来。"""
        self.page._on_poll_rows(self.account_id, [
            self._poll_row("m1", 1000, cid="c-1"),
            self._poll_row("m2", 1100, cid="c-2"),
        ])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_http_poll_outgoing_new_conversation_is_silent(self):
        """我方发起的新会话（最后一条是自己发的）不算收到私信。"""
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000, cid="c-old")])
        self.page._on_poll_rows(self.account_id, [
            self._poll_row("m1", 1000, cid="c-old"),
            self._poll_row("n1", 2000, inbound=False, text="您好，需要机票吗", cid="c-new"),
        ])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_http_poll_notifies_inbound_message_with_body(self):
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000)])
        self.page._on_poll_rows(self.account_id, [self._poll_row("m2", 2000, text="多少钱")])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_http_poll_skips_own_outgoing_message(self):
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000)])
        self.page._on_poll_rows(self.account_id, [self._poll_row("m2", 2000, inbound=False, text="我发的广告")])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_http_poll_same_message_not_pushed_twice(self):
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000)])
        self.page._on_poll_rows(self.account_id, [self._poll_row("m2", 2000)])
        self.page._on_poll_rows(self.account_id, [self._poll_row("m2", 2000)])
        self.assertEqual(self.page.footer_label.text().count("收到新私信"), 1)

    def _alive_http(self, healthy: bool = True, started_ago: float = 0.0) -> None:
        class _Alive:
            def is_alive(self):
                return True

            def request_stop(self):
                pass

        self.page._poll_thread = _Alive()
        self.page._poll_started_at = time.monotonic() - started_ago
        if healthy:
            self.page._poll_healthy[self.account_id] = True

    def test_dom_push_is_silent_while_http_poll_runs(self):
        self._alive_http()
        self._feed([{"name": "甲", "snippet": "你好", "unread": 1}])
        self._feed([{"name": "甲", "snippet": "你好", "unread": 3}])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_dom_push_resumes_when_http_poll_keeps_failing(self):
        """线程活着但每轮都报错：不能再压着页面检测，否则全局推送静默。"""
        self._alive_http()
        self.page._on_poll_error(self.account_id, "HTTP 502")
        self._feed([{"name": "甲", "snippet": "你好", "unread": 1}])
        self._feed([{"name": "甲", "snippet": "客户新问题", "unread": 3}])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_dom_push_resumes_when_http_never_succeeded(self):
        """启动 2 分钟还没成功过一轮（凭据/代理问题）：让页面检测接手。"""
        self._alive_http(healthy=False, started_ago=600.0)
        self._feed([{"name": "甲", "snippet": "你好", "unread": 1}])
        self._feed([{"name": "甲", "snippet": "客户新问题", "unread": 3}])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_dom_push_stays_silent_during_startup_grace(self):
        """刚启动的 2 分钟内接口还没回：先别让页面检测跟着推，避免同一条推两次。"""
        self._alive_http(healthy=False, started_ago=5.0)
        self._feed([{"name": "甲", "snippet": "你好", "unread": 1}])
        self._feed([{"name": "甲", "snippet": "客户新问题", "unread": 3}])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_dom_push_resumes_while_account_is_cooled(self):
        """接口轮询把某个账号限流冷却时，页面检测必须接回来，否则这几分钟会漏推。"""
        self._alive_http()
        self.page._on_poll_cooled(self.account_id, 300)
        self._feed([{"name": "甲", "snippet": "你好", "unread": 1}])
        self._feed([{"name": "甲", "snippet": "客户新问题", "unread": 3}])
        self.assertIn("收到新私信", self.page.footer_label.text())

    def test_http_recovery_round_does_not_replay_new_conversations(self):
        """接口报错恢复后第一轮只重建基线，避免和页面检测重复推同一批。"""
        self.page._on_poll_rows(self.account_id, [self._poll_row("m1", 1000, cid="c-old")])
        self.page._on_poll_error(self.account_id, "HTTP 502")
        self.page._on_poll_rows(self.account_id, [
            self._poll_row("m1", 1000, cid="c-old"),
            self._poll_row("n1", 2000, cid="c-new"),
        ])
        self.assertNotIn("收到新私信", self.page.footer_label.text())

    def test_seen_baseline_is_trimmed(self):
        """会话只增不减，基线要按最后活动时间裁剪，不能无限写库。"""
        self.page._poll_seen = {
            "a|{}".format(i): ["m{}".format(i), i] for i in range(10)
        }
        with patch.object(self.page, "MAX_SEEN_ENTRIES", 5), \
                patch.object(self.page, "MAX_SEEN_KEEP", 3):
            self.page._save_seen()
        self.assertEqual(len(self.page._poll_seen), 3)
        self.assertIn("a|9", self.page._poll_seen)   # 保留最近活跃的
        self.assertNotIn("a|0", self.page._poll_seen)

    def test_new_account_joins_poll_without_restart(self):
        """新增账号后刷新账号列表，轮询快照要跟着变，不用重启程序。"""
        started = []

        class _FakeThread:
            def __init__(self, *args, **kwargs):
                started.append(self)

            def start(self):
                pass

            def is_alive(self):
                return True

            def request_stop(self):
                pass

        self.page._http_accounts_snapshot = lambda: [
            {"id": account.id, "uid": str(account.uid or ""), "storage_state": {}, "proxy": ""}
            for account in self.page._usable_accounts()
        ]
        self.page._config = dict(self.page._config, http_monitor=True)
        with patch("dyops.ui_message_center.poll.MessagePollThread", _FakeThread):
            self.page._sync_http_monitor()
            first_thread = self.page._poll_thread
            self.assertEqual(len(self.page._poll_accounts), 1)

            new_id = self.database.create_account(
                "新号", b"state", AccountProfile(nickname="新号")
            )
            self.database.set_session_status(new_id, SessionStatus.VALID)
            self.page.refresh_accounts()

        self.assertEqual(len(self.page._poll_accounts), 2)
        self.assertIs(self.page._poll_thread, first_thread)  # 线程没被重建
        self.assertEqual(len(started), 1)


if __name__ == "__main__":
    unittest.main()
