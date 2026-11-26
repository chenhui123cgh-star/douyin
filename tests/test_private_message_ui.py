from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QFrame, QLabel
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


def unsaved_dialog(role="cancel"):
    """不阻塞的确认弹窗替身：固定返回指定角色，并记录弹出次数。"""
    calls = []

    class _Dialog:
        def __init__(self, parent=None, title="", message="", buttons=None, danger=False):
            calls.append({"title": title, "buttons": [button[0] for button in (buttons or [])]})

        def exec(self):
            return 0

        def result_role(self):
            return role

    _Dialog.calls = calls
    return _Dialog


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

    def test_reassign_targets_redistributes_after_new_account(self):
        """右键重分配 + 新增账号自动重分配：未发送目标按账号池重排。"""
        page = self.page
        page.account_limit.setValue(0)
        page.global_limit.setValue(0)
        page.push_comments([
            {"uid": "201", "sec_uid": "sec201", "nickname": "用户A"},
            {"uid": "202", "sec_uid": "sec202", "nickname": "用户B"},
            {"uid": "203", "sec_uid": "sec203", "nickname": "用户C"},
        ])
        self.assertTrue(page.reassign_targets("测试重分配"))
        pending = [t for t in page._targets if t.get("status") == "已分配（未发送）"]
        self.assertGreaterEqual(len(pending), 4)
        self.assertEqual({t["sender_account"] for t in pending}, {"测试账号"})

        self.db.create_account("第二账号", b"state2", profile=AccountProfile(uid="101"))
        page.on_accounts_changed("新增账号")
        names = {t["sender_account"] for t in page._targets if t.get("status") == "已分配（未发送）"}
        self.assertIn("第二账号", names)

    def test_start_preparation_keeps_existing_assignment(self):
        """启动检查保留仍有效的旧分配；以前每启动一次就把分配重排一遍。"""
        page = self.page
        page.account_limit.setValue(0)
        page.global_limit.setValue(0)
        page.push_comments([
            {"uid": "211", "sec_uid": "sec211", "nickname": "用户D"},
            {"uid": "212", "sec_uid": "sec212", "nickname": "用户E"},
        ])
        account = self.db.list_accounts()[0]
        page._prepare_target_assignments([account], keep_existing=True)
        first = {t["dedup_key"]: t["sender_account_id"] for t in page._targets if t.get("sender_account_id")}
        self.assertGreaterEqual(len(first), 2)
        # 再跑一次（等价于重启后的启动检查）：分配必须原样保留
        page._prepare_target_assignments([account], keep_existing=True)
        second = {t["dedup_key"]: t["sender_account_id"] for t in page._targets if t.get("sender_account_id")}
        self.assertEqual(first, second)

    def test_reassign_targets_refused_while_busy(self):
        """任务运行中不允许重分配，避免把正在发的目标改派。"""
        page = self.page
        page._busy = True
        try:
            self.assertFalse(page.reassign_targets("运行中"))
        finally:
            page._busy = False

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
        with patch("dyops.ui_private_message.ConfirmDialog", unsaved_dialog("destructive")), \
                patch("dyops.ui_main.PrivateMessageBrowserTransport", return_value=fake) as constructor:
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

    def test_finish_message_is_written_once(self):
        """运行线程已经写过结束语时，界面不能再补一条，也不能插「已加载 N 个目标」。

        真机日志原来会出现「私信任务完成 → 已加载 5 个评论用户目标 → 私信任务结束」，
        看起来像任务结束又重启了一次。
        """
        page = self.page
        page.task_log_panel.clear()
        page.reload_progress("私信任务完成：1 条消息均收到确认回执。")
        page.apply_run_result({"sent": 1, "failed": 0, "unknown": 0, "needs_human": 0, "reason": ""})
        page.task_log_panel.flush()
        text = page.task_log_panel.output.toPlainText()
        self.assertEqual(text.count("私信任务完成"), 1, text)
        self.assertNotIn("私信任务结束", text)
        self.assertNotIn("已加载", text)

        # 运行线程没说结束（例如异常路径）时，界面仍要补一句收尾。
        page.task_log_panel.clear()
        page._last_status = ""
        page.apply_run_result({"sent": 3, "failed": 1, "unknown": 0, "needs_human": 0, "reason": ""})
        page.task_log_panel.flush()
        text = page.task_log_panel.output.toPlainText()
        self.assertEqual(text.count("私信任务结束"), 1, text)
        self.assertIn("已发送 3", text)

    def test_new_parameters_persist_and_restore(self):
        """每日上限、轮换方式、重试与熔断参数都要能存下来并读回来。"""
        page = self.page
        page.daily_limit.setValue(80)
        page.message_rotation.setCurrentIndex(page.message_rotation.findData("random"))
        page.retry_times.setValue(3)
        page.retry_delay_seconds.setValue(45)
        page.breaker_failures.setValue(4)
        page.breaker_pause_minutes.setValue(25)
        page.action_delay_min.setValue(3)
        page.action_delay_max.setValue(7)
        page.save_task_parameters(notify=False)

        page.daily_limit.setValue(0)
        page.retry_times.setValue(0)
        page.message_rotation.setCurrentIndex(0)
        page._restore_task_parameters()
        self.assertEqual(page.daily_limit.value(), 80)
        self.assertEqual(page.message_rotation.currentData(), "random")
        self.assertEqual(page.retry_times.value(), 3)
        self.assertEqual(page.retry_delay_seconds.value(), 45)
        self.assertEqual(page.breaker_failures.value(), 4)
        self.assertEqual(page.breaker_pause_minutes.value(), 25)
        self.assertEqual(page.action_delay_min.value(), 3)
        self.assertEqual(page.action_delay_max.value(), 7)

    def test_daily_limit_caps_account_assignment(self):
        """今天已发 2 条、每日上限 3 条，本次只能再分配 1 个目标。"""
        page = self.page
        account = self.db.list_accounts()[0]
        page.daily_limit.setValue(3)
        page.account_limit.setValue(0)
        page.global_limit.setValue(0)
        page.push_comments([
            {"uid": str(300 + i), "sec_uid": "sec{}".format(300 + i), "nickname": "目标{}".format(i)}
            for i in range(4)
        ])
        with patch.object(page._database, "count_private_message_sent_today",
                          return_value={str(account.id): 2}):
            page._prepare_target_assignments([account])
        assigned = [t for t in page._targets if t.get("sender_account")]
        self.assertEqual(len(assigned), 1)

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
        # 停止后保留原分配：以前统一写回「待发送」，重启后用户看到分配没了、要再分配一次。
        self.assertEqual(self.db.list_private_message_targets()[0]["status"], "已分配（未发送）")

    def test_unsaved_content_blocks_start_until_resolved(self):
        """私信内容页有未保存修改时，启动前必须问清楚，不能拿旧模板直接发。"""
        content = self.window.private_message_content_page
        content.editor.setPlainText("改过但还没保存的文案")
        fake = unsaved_dialog("cancel")
        with patch("dyops.ui_private_message.ConfirmDialog", fake):
            self.page.start_task(execute=True)
        self.assertEqual(fake.calls[0]["title"], "私信内容有未保存的修改")
        self.assertEqual(fake.calls[0]["buttons"], ["保存并继续", "用已保存内容继续", "取消启动"])
        self.assertIsNone(self.window.worker)
        self.assertEqual(self.page._send_plan, [])
        self.wait_until(
            lambda: "未保存" in self.page.task_log_panel.output.toPlainText()
        )

    def test_unsaved_content_saved_before_start(self):
        """选“保存并继续”时，本轮发送用的就是刚保存的文案。"""
        content = self.window.private_message_content_page
        content.name_input.setText("新模板")
        content.editor.setPlainText("保存后的文案")
        fake = unsaved_dialog("accept")
        with patch("dyops.ui_private_message.ConfirmDialog", fake):
            self.page.start_task(execute=False)
        self.assertIn("新模板", [row["name"] for row in self.db.list_private_message_templates()])
        self.assertEqual(self.page._send_plan[0]["message"], "保存后的文案")
        self.assertFalse(content.has_unsaved_changes())

    def test_multi_line_template_continues_rotation_across_runs(self):
        """顺序轮换跨任务续轮：上一轮停在第 3 行，下一轮从第 3 行接着发。"""
        template_id = self.db.save_private_message_template(
            "四行", "第一条\n第二条\n第三条\n第四条", self.template
        )
        self.page.refresh_templates()
        self.page.select_template(template_id)
        self.page.message_rotation.setCurrentIndex(self.page.message_rotation.findData("sequence"))
        self.page._task_settings().remove("private_message/line_rotation_cursor")
        self.page.account_limit.setValue(0)
        self.page.global_limit.setValue(0)
        self.page.push_comments([
            {"uid": str(400 + i), "sec_uid": "sec{}".format(400 + i), "nickname": "轮换{}".format(i)}
            for i in range(2)
        ])
        self.page.start_task(execute=False)
        first = self.page.build_send_plan(advance_rotation=True)
        self.assertEqual([row["line_index"] for row in first], [0, 1, 2])
        second = self.page.build_send_plan(advance_rotation=True)
        self.assertEqual([row["line_index"] for row in second], [3, 0, 1])
        # 预览不推进游标，否则看一眼就白白消耗一行
        self.page.build_send_plan()
        third = self.page.build_send_plan(advance_rotation=True)
        self.assertEqual([row["line_index"] for row in third], [2, 3, 0])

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
        self.wait_until(
            lambda: "没有待发送目标" in self.page.task_log_panel.output.toPlainText()
        )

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

    def test_log_card_steps_down_on_short_pages(self):
        """底部只剩任务日志卡：铺满整行宽度，页面变矮时退回紧凑高度。"""
        page = self.page
        with patch.object(page, "height", return_value=800):
            page._sync_bottom_card_height()
        self.assertEqual(page.task_log_panel.maximumHeight(), page.BOTTOM_CARD_HEIGHT)
        with patch.object(page, "height", return_value=520):
            page._sync_bottom_card_height()
        self.assertEqual(page.task_log_panel.maximumHeight(), page.BOTTOM_CARD_HEIGHT_COMPACT)

        # 日志卡不再显示：目标表自己铺满，运行轨迹统一在「实况大屏」看
        self.window.resize(1360, 840)
        self.window.show()
        self.window._select_page(
            self.window.stack.indexOf(self.window.private_message_page)
        )  # 切到私信任务页，让布局真实计算
        self.app.processEvents()
        page._sync_bottom_card_height()
        self.app.processEvents()
        self.assertFalse(hasattr(page, "config_panel"))
        self.assertTrue(page.task_log_panel.isHidden(), "私信任务页不再显示任务日志卡")
        page.append_task_log("测试写入")
        page.task_log_panel.flush()
        self.assertTrue(page.task_log_panel.isHidden())
        self.assertIn("测试写入", page.task_log_panel.output.toPlainText())

    def test_action_buttons_live_in_the_filter_row(self):
        """搜索框收窄；配置参数/立即启动/暂停跟状态下拉框同一水平线、位于其右侧。"""
        self.window.resize(1360, 840)
        self.window.show()
        self.window._select_page(
            self.window.stack.indexOf(self.window.private_message_page)
        )  # 切到私信任务页，让布局真实计算
        self.app.processEvents()
        page = self.page
        self.assertFalse(hasattr(page, "config_panel"))
        self.assertLessEqual(page.target_search.width(), 420)
        status = page.target_status_filter
        for button in (page.configure_params_button, page.start_task_button, page.pause_task_button):
            # 按钮比下拉框高，比较中心线是否在同一水平线上
            button_center = button.y() + button.height() / 2
            status_center = status.y() + status.height() / 2
            self.assertAlmostEqual(button_center, status_center, delta=4)
            self.assertGreater(button.x(), status.x() + status.width())
        # 按钮自左向右依次排开，不重叠
        self.assertGreater(page.start_task_button.x(), page.configure_params_button.x())
        self.assertGreater(page.pause_task_button.x(), page.start_task_button.x())

    def test_progress_does_not_echo_log_lines_on_the_card(self):
        """运行进度只写任务日志，参数卡上不再另开一块显示同样的日志。"""
        page = self.page
        # 参数卡上不再有状态徽章
        self.assertFalse(hasattr(page, "operation_status"))
        page.reload_progress("准备发送 3/20：本地用户")
        page.reload_progress("私信只打开了会话列表，重新打开目标聊天一次；未输入或发送")
        # 日志面板成批写入，等它把这两行刷出来
        self.wait_until(
            lambda: "未输入或发送" in page.task_log_panel.output.toPlainText()
        )
        log_text = page.task_log_panel.output.toPlainText()
        self.assertIn("准备发送 3/20", log_text)
        self.assertIn("未输入或发送", log_text)

    def test_saved_template_row_shows_full_content(self):
        """内容预览要显示全部条目：每条一行，不截断、不打省略号。"""
        self.db.save_private_message_template("多行", "第一条内容\n第二条内容\n第三条内容")
        page = self.window.private_message_content_page
        page.refresh_templates()
        self.app.processEvents()
        table = page.saved_template_table
        row = next(
            index for index in range(table.rowCount())
            if table.item(index, 0).text() == "多行"
        )
        self.assertEqual(table.item(row, 1).text(), "第一条内容\n第二条内容\n第三条内容")
        self.assertIn("第三条内容", table.item(row, 1).toolTip())
        # 多行内容要换行展示，行高必须够放下三行，不能压成一行。
        self.assertTrue(table.wordWrap())
        self.assertGreaterEqual(table.rowHeight(row), 44)

    def test_sent_at_column_renders_local_time_without_iso_t(self):
        """发送时间列显示成本地“年-月-日 时:分”，不能把库里的 ISO 串原样贴出来。"""
        page = self.page
        page._targets = [
            {
                "uid": "200", "sec_uid": "s2", "nickname": "用户甲", "aweme_id": "123",
                "sender_account": "账号A", "status": "已发送",
                "sent_at": "2026-10-28T08:24:53+00:00",
            },
            {
                "uid": "201", "sec_uid": "s3", "nickname": "用户乙", "aweme_id": "124",
                "sender_account": "账号A", "status": "待发送", "sent_at": "",
            },
        ]
        page._render_targets()
        self.app.processEvents()
        table = page.target_table
        first = table.item(0, 7).text()
        self.assertNotIn("T", first)
        self.assertNotIn("+00:00", first)
        # 按本机时区换算，避免测试绑死在 UTC+8
        expected = datetime.fromisoformat("2026-10-28T08:24:53+00:00").astimezone().strftime("%Y-%m-%d %H:%M")
        self.assertEqual(first, expected)
        self.assertEqual(table.item(1, 7).text(), "—")
        # 历史数据是不带时区的旧格式时按本地时间原样显示，只去掉秒
        self.assertEqual(page._format_sent_at("2026-10-23 10:00:00"), "2026-10-23 10:00")
        self.assertEqual(page._format_sent_at("坏数据"), "坏数据")

    def test_save_parameters_toast_is_visible_above_the_open_dialog(self):
        """弹窗开着时保存参数，提示要挂在弹窗里，否则会被弹窗整个盖住。"""
        page = self.page
        page.parameters_dialog.show()
        self.app.processEvents()
        page.save_task_parameters()
        self.app.processEvents()
        toast = page.parameters_dialog.findChild(QLabel, "collectionToast")
        self.assertIsNotNone(toast, "弹窗打开时提示应出现在弹窗内")
        self.assertIs(toast.parent(), page.parameters_dialog, "提示要挂在弹窗上，不能挂在被遮住的页面上")
        page.parameters_dialog.close()

    def test_finish_button_saves_parameters_before_closing(self):
        """点「完成」等于保存并关闭，不会白改一场。"""
        page = self.page
        page.parameters_dialog.show()
        page.account_limit.setValue(37)
        page.close_params_button.click()
        self.app.processEvents()
        self.assertFalse(page.parameters_dialog.isVisible())
        stored = page._task_settings().value("private_message/account_limit")
        self.assertEqual(int(stored), 37)

    def test_content_page_cards_fill_the_window_without_overflow(self):
        """私信内容页：卡片吃满剩余高度，整页不出滚动条、不顶出窗口。"""
        content = self.window.private_message_content_page
        for index in range(self.window.stack.count()):
            if self.window.stack.widget(index) is content:
                self.window._select_page(index)
        self.window.resize(1360, 840)
        self.window.show()
        self.app.processEvents()

        viewport = content.content_scroll.viewport()
        self.assertEqual(content.content_scroll.verticalScrollBar().maximum(), 0)
        editor_card = content.editor.parentWidget()
        self.assertEqual(editor_card.objectName(), "panel")
        bottom = editor_card.mapTo(viewport, editor_card.rect().bottomLeft()).y()
        self.assertLessEqual(bottom, viewport.height())
        # 卡片吃满高度，不留一条空带
        self.assertGreater(editor_card.height(), 400)
        # 敏感词处理独立成标签页，切过去要能完整看到，且同样不需要滚动
        self.assertEqual(content.content_tabs.count(), 2)
        content.content_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertTrue(content.sensitive_panel.isVisible())
        self.assertEqual(content.content_scroll.verticalScrollBar().maximum(), 0)
        content.content_tabs.setCurrentIndex(0)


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


class AbandonedRunStateTests(unittest.TestCase):
    """停止时线程卡死被强杀后，run 必须仍能被补写成终态。

    否则 run 永远停在 running，recover 又只回收 owner_pid 已死的行，此后每次启动
    私信都报「已有私信任务运行中」，用户只能重启程序（2026-11-26 15:45 实机发生）。
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "recover.sqlite")
        self.db.initialize()
        self.window = MainWindow(
            self.db, Credentials(), EdgeBrowserService(AppConfig()), "fixture"
        )

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.temp.cleanup()

    def _insert_running_run(self):
        run_id = "run-abandoned"
        now = "2026-01-01T00:00:00+00:00"
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO private_message_runs"
                "(id,status,owner_pid,config_json,error,created_at,updated_at)"
                " VALUES(?, 'running', ?, '{}', '', ?, ?)",
                (run_id, os.getpid(), now, now),
            )
            conn.commit()
        return run_id

    def _status(self, run_id):
        with self.db.connect() as conn:
            return conn.execute(
                "SELECT status FROM private_message_runs WHERE id=?", (run_id,)
            ).fetchone()[0]

    def test_failed_cleanup_keeps_run_id_for_next_attempt(self):
        """写库失败（实测会被 database is locked 挡住）时必须保留 run id。"""
        run_id = self._insert_running_run()
        self.window._current_private_run_id = run_id
        with patch.object(
            self.db, "close_private_message_run",
            side_effect=RuntimeError("database is locked"),
        ):
            self.assertFalse(self.window._close_abandoned_run_state())
        self.assertEqual(self.window._current_private_run_id, run_id)
        self.assertEqual(self._status(run_id), "running")
        # 下一次机会重试成功
        self.assertTrue(self.window._close_abandoned_run_state())
        self.assertIsNone(self.window._current_private_run_id)
        self.assertEqual(self._status(run_id), "interrupted")

    def test_worker_finished_writes_terminal_state_when_finally_never_ran(self):
        """worker 结束但 runner 的 finally 没落终态时，由界面兜底补写。"""
        run_id = self._insert_running_run()
        self.window._current_private_run_id = run_id
        self.window.worker = None
        self.window._on_worker_finished()
        self.assertEqual(self._status(run_id), "interrupted")
        self.assertIsNone(self.window._current_private_run_id)

    def test_start_self_heals_stale_running_row(self):
        """带残留 running 行时点开始：先补写，不再直接报「已有私信任务运行中」。"""
        run_id = self._insert_running_run()
        self.window._current_private_run_id = run_id
        self.window.worker = None
        shown = []
        with patch("dyops.ui_main.show_floating_toast",
                   side_effect=lambda _p, message, _k="": shown.append(message)):
            self.window.start_private_message_task(
                {"plan": [{"message": "hi"}], "config": {"interval_min": 1, "interval_max": 2}}
            )
        self.assertEqual(self._status(run_id), "interrupted")
        self.assertTrue(shown, "启动失败应给出提示")
        self.assertNotIn("已有私信任务运行中", shown[0])


if __name__ == "__main__":
    unittest.main()
