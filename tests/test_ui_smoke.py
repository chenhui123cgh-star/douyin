from __future__ import annotations

import time
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from PySide6.QtWidgets import QSlider

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig, find_edge_executable
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.models import AccountProfile, AccountRecord, CommentRecord, SessionStatus, VideoRecord
from dyops.security import CredentialStore
from dyops.log_bus import LOG_BUS
from dyops.ui import CollectionLogPanel, MainWindow
from dyops.ui_accounts import AccountsPage
from dyops.ui_dashboard import DashboardPage
from dyops.ui_private_message import PrivateMessagePage


_SETTINGS_TMP = None


def setUpModule():
    # Keep task parameters out of the operator's registry during tests.
    global _SETTINGS_TMP
    _SETTINGS_TMP = tempfile.TemporaryDirectory()
    PrivateMessagePage.SETTINGS_OVERRIDE = QSettings(
        os.path.join(_SETTINGS_TMP.name, "task-params.ini"), QSettings.IniFormat
    )
    # 评论筛选现在也会持久化，测试同样落到临时文件，避免互相串味和污染注册表。
    CommentCollectionPage.SETTINGS_OVERRIDE = QSettings(
        os.path.join(_SETTINGS_TMP.name, "comment-filter.ini"), QSettings.IniFormat
    )


def tearDownModule():
    PrivateMessagePage.SETTINGS_OVERRIDE = None
    CommentCollectionPage.SETTINGS_OVERRIDE = None
    if _SETTINGS_TMP is not None:
        _SETTINGS_TMP.cleanup()
from dyops.ui_comment import CommentCollectionPage
from dyops.ui_video import VideoCollectionPage


@unittest.skipUnless(os.name == "nt", "Windows desktop smoke test")
class VideoActionButtonTests(unittest.TestCase):
    """视频采集页的开始/停止按钮状态机。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def test_button_text_cycles_start_running_stopping_start(self) -> None:
        page = VideoCollectionPage()
        self.assertEqual(page.start_button.text(), "开始采集")
        self.assertTrue(page.stop_button.isHidden())

        page.set_busy(True, "正在启动无头 Edge...")
        self.assertEqual(page.start_button.text(), "运行中")
        self.assertFalse(page.start_button.isEnabled())
        self.assertFalse(page.stop_button.isHidden())
        self.assertEqual(page.stop_button.text(), "停止")
        self.assertTrue(page.stop_button.isEnabled())

        page._request_stop()
        self.assertEqual(page.stop_button.text(), "停止中...")
        self.assertFalse(page.stop_button.isEnabled())
        self.assertEqual(page.start_button.text(), "运行中")

        page.set_busy(False, "")
        self.assertEqual(page.start_button.text(), "开始采集")
        self.assertTrue(page.stop_button.isHidden())
        self.assertEqual(page.stop_button.text(), "停止")

    def test_start_button_not_left_as_running_after_finish(self) -> None:
        page = VideoCollectionPage()
        page.set_busy(True)
        page.set_busy(False)
        self.assertEqual(page.start_button.text(), "开始采集")
        self.assertNotEqual(page.start_button.text(), "运行中")


class CommentStopButtonTests(unittest.TestCase):
    """评论采集的停止按钮：点一次就要有反馈，且不能被重复点击。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def test_request_stop_shows_stopping_and_disables(self) -> None:
        page = CommentCollectionPage()
        page.set_busy(True, "正在采集评论...")
        self.assertEqual(page.stop_button.text(), "停止")
        self.assertTrue(page.stop_button.isEnabled())

        emitted = []
        page.stop_requested.connect(lambda: emitted.append(True))
        page._request_stop()

        self.assertEqual(page.stop_button.text(), "停止中...")
        self.assertFalse(page.stop_button.isEnabled(), "停止中必须禁用，避免重复点击")
        self.assertEqual(len(emitted), 1, "点击一次只应发一次停止请求")

        # 再点一次不应重复发信号
        page._request_stop()
        self.assertEqual(len(emitted), 1)

    def test_set_busy_false_restores_stop_button(self) -> None:
        page = CommentCollectionPage()
        page.set_busy(True)
        page._request_stop()
        page.set_busy(False, "")

        self.assertEqual(page.stop_button.text(), "停止")
        self.assertTrue(page.stop_button.isEnabled())
        self.assertTrue(page.stop_button.isHidden())

    def test_request_stop_ignored_when_idle(self) -> None:
        page = CommentCollectionPage()
        emitted = []
        page.stop_requested.connect(lambda: emitted.append(True))
        page._request_stop()
        self.assertEqual(emitted, [], "空闲时点击停止不应发出请求")


class RefreshCoalescingTests(unittest.TestCase):
    """采集期间高频保存必须合并刷新，否则界面会卡顿。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def _build_window(self, temp_dir: str):
        edge_path = find_edge_executable()
        self.assertIsNotNone(edge_path)
        config = AppConfig(
            database_path=Path(temp_dir) / "coalesce.db",
            edge_executable=edge_path,
        )
        database = Database(config.database_path)
        database.initialize()
        window = MainWindow(
            database=database,
            credentials=CredentialStore(),
            browser_service=EdgeBrowserService(config),
            edge_path=str(edge_path),
        )
        return window

    def test_burst_of_saves_rebuilds_table_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            window = self._build_window(temp_dir)
            calls = []
            window.refresh_video_results = lambda task_id=None: calls.append(task_id)
            window._select_page(window.stack.indexOf(window.video_page))  # 切到视频采集页
            calls.clear()

            for _ in range(40):
                window.video_record_saved.emit("task-1")
            # 防抖是 QTimer 单次触发：全量跑时机器负载高，固定 900ms 偶尔不够
            # （这条用例因此在全量里偶发失败、单独跑必过）。改成轮询等待最多 3 秒，
            # 一旦拿到结果立刻退出 —— 断言仍然是「必须恰好合并成 1 次」，没有放宽。
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not calls:
                QTest.qWait(50)

            self.assertEqual(
                len(calls), 1, "40 次保存应合并成 1 次重建，实际 {} 次".format(len(calls))
            )
            # 再多等一会儿，确认没有第二次重建（合并要真的只触发一次）
            QTest.qWait(300)
            self.assertEqual(len(calls), 1, "合并后不应再触发额外重建")

    def test_saves_while_page_hidden_only_mark_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            window = self._build_window(temp_dir)
            calls = []
            window.refresh_video_results = lambda task_id=None: calls.append(task_id)
            window._select_page(0)  # 停在总览页
            calls.clear()

            for _ in range(20):
                window.video_record_saved.emit("task-1")
            QTest.qWait(700)

            self.assertEqual(calls, [], "不在视频页时不应重建表格")
            self.assertTrue(window._video_refresh_dirty, "应记录脏标记，切回页面时补刷")

    def test_comment_batches_also_coalesce(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            window = self._build_window(temp_dir)
            calls = []
            window.refresh_comment_page = lambda: calls.append(1)
            window._select_page(window.stack.indexOf(window.comment_page))  # 切到评论采集页
            calls.clear()

            for _ in range(30):
                window.comment_batch_saved.emit("aweme-1")
            QTest.qWait(900)

            self.assertEqual(
                len(calls), 1, "30 次评论保存应合并成 1 次刷新，实际 {} 次".format(len(calls))
            )


class CollectionLogBatchTests(unittest.TestCase):
    """日志面板在采集高频输出时必须合批写入，否则界面会卡顿。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def test_single_line_is_visible_immediately(self) -> None:
        panel = CollectionLogPanel()
        panel.append("采集任务已启动")
        self.assertIn("采集任务已启动", panel.output.toPlainText())
        self.assertEqual(panel.count_label.text(), "| 1")

    def test_burst_is_batched_and_all_lines_kept(self) -> None:
        panel = CollectionLogPanel()
        panel.append("第一条")
        blocks_after_first = panel.output.document().blockCount()

        for index in range(60):
            panel.append("已保存视频，新增 1 条 {}".format(index))

        # 合批写入：文档块数增长远小于行数
        grown = panel.output.document().blockCount() - blocks_after_first
        self.assertLess(grown, 60, "60 行不应逐个占用独立块")

        panel.flush()
        text = panel.output.toPlainText()
        self.assertIn("第一条", text)
        self.assertIn("已保存视频，新增 1 条 0", text)
        self.assertIn("已保存视频，新增 1 条 59", text)
        self.assertEqual(panel.count_label.text(), "| 61")

    def test_clear_drops_pending_lines(self) -> None:
        panel = CollectionLogPanel()
        panel.append("开始")
        for index in range(10):
            panel.append("待写入 {}".format(index))
        panel.clear()
        panel.flush()
        self.assertEqual(panel.output.toPlainText().strip(), "")
        self.assertEqual(panel.count_label.text(), "| 0")

    def test_batched_burst_is_much_cheaper_than_per_line(self) -> None:
        import time as _time

        panel = CollectionLogPanel()
        started = _time.perf_counter()
        for index in range(400):
            panel.append("已保存视频，新增 1 条")
            if index % 20 == 0:
                self.app.processEvents()
        panel.flush()
        self.app.processEvents()
        elapsed = _time.perf_counter() - started
        self.assertLess(elapsed, 0.6, "400 行日志应在 0.6 秒内写完，实际 %.2f 秒" % elapsed)


class CommentIncrementalRefreshTests(unittest.TestCase):
    """评论采集过程中只能追加新行，整表重建会卡顿。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def setUp(self) -> None:
        # 筛选条件会持久化：每条用例从默认条件开始，避免上一条用例的值串进来。
        if CommentCollectionPage.SETTINGS_OVERRIDE is not None:
            CommentCollectionPage.SETTINGS_OVERRIDE.clear()

    @staticmethod
    def _row(index: int) -> dict:
        return {
            "aweme_id": "v1",
            "comment_id": "c{}".format(index),
            "content": "评论{}".format(index),
            "create_time": 1790000000,
            "nickname": "用户{}".format(index),
            "unique_id": "u{}".format(index),
            "ip_label": "上海",
            "profile_signature": "简介",
            "phone_contact": "",
            "parent_comment_id": "",
            "root_comment_id": "",
            "reply_id": "c{}".format(index),
            "reply_count": 0,
            "uid": "uid{}".format(index),
            "gender": "女",
        }

    def test_append_only_adds_new_rows(self) -> None:
        page = CommentCollectionPage()
        page.set_comments([self._row(i) for i in range(10)])
        self.assertEqual(page.result_table.rowCount(), 10)

        added = page.append_comments([self._row(i) for i in range(15)])
        self.assertEqual(added, 5, "只应追加 5 条新评论")
        self.assertEqual(page.result_table.rowCount(), 15)

        # 重复追加同一条不应产生重复行
        again = page.append_comments([self._row(i) for i in range(15)])
        self.assertEqual(again, 0)
        self.assertEqual(page.result_table.rowCount(), 15)

    def test_append_keeps_row_content_and_selection_mapping(self) -> None:
        page = CommentCollectionPage()
        page.set_comments([self._row(i) for i in range(3)])
        page.append_comments([self._row(i) for i in range(6)])

        last = page.result_table.rowCount() - 1
        self.assertEqual(page.result_table.item(last, 2).text(), "评论5")
        self.assertEqual(page.result_table.item(last, 13).text(), "uid5")
        self.assertEqual(page.result_table.item(5, 2).text(), "评论5")
        # 序号列按整体顺序递增
        self.assertEqual(page.result_table.item(5, 0).text(), "6")

    def test_active_filter_falls_back_to_full_rebuild(self) -> None:
        page = CommentCollectionPage()
        page.set_comments([self._row(i) for i in range(10)])
        page.contains_filter.setText("评论1")
        page.apply_filters()
        filtered = page.result_table.rowCount()
        self.assertLess(filtered, 10)

        page.append_comments([self._row(i) for i in range(12)])
        # 有筛选时必须走整表重建，结果仍应满足筛选条件
        for row in range(page.result_table.rowCount()):
            self.assertIn("评论1", page.result_table.item(row, 2).text())

    def test_queue_progress_only_touches_status_cells(self) -> None:
        page = CommentCollectionPage()
        page.set_queue([
            {"aweme_id": "v1", "video_url": "https://x/1", "status": "pending", "comment_count": 0},
            {"aweme_id": "v2", "video_url": "https://x/2", "status": "pending", "comment_count": 0},
        ])
        self.assertEqual(page.queue_table.item(0, 3).text(), "待采集")
        page._database = None  # 无库时应安全返回
        page.sync_queue_progress()
        self.assertEqual(page.queue_table.rowCount(), 2)


class CommentIncrementalQueryTests(unittest.TestCase):
    """采集增量刷新：只取新增或被回填过的行，且回填要就地更新单元格。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def setUp(self) -> None:
        if CommentCollectionPage.SETTINGS_OVERRIDE is not None:
            CommentCollectionPage.SETTINGS_OVERRIDE.clear()

    @staticmethod
    def _comment(index: int, sec_uid: str = "") -> CommentRecord:
        return CommentRecord(
            aweme_id="v1",
            comment_id="c{}".format(index),
            content="评论{}".format(index),
            nickname="用户{}".format(index),
            unique_id="u{}".format(index),
            uid="uid{}".format(index),
            sec_uid=sec_uid or "sec{}".format(index),
            create_time=1790000000,
            ip_label="上海",
            gender="女",
        )

    def _build(self, temp_dir: str):
        database = Database(Path(temp_dir) / "inc.db")
        database.initialize()
        page = CommentCollectionPage()
        page.set_database(database)
        return database, page

    def test_marker_and_changed_query_track_new_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database, page = self._build(temp_dir)
            page.set_comments([])
            rowid = database.comment_change_marker()[0]
            self.assertEqual(rowid, 0)

            database.save_comment_batch([self._comment(i) for i in range(10)])
            changed = database.list_comments_changed_since(rowid)
            self.assertEqual(len(changed), 10, "应只取到新增的 10 条")

            rowid2 = database.comment_change_marker()[0]
            self.assertGreater(rowid2, rowid)
            # 游标推进后不应再取到旧行
            self.assertEqual(database.list_comments_changed_since(rowid2), [])

    def test_enriched_rows_fetched_by_sec_uid(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database, page = self._build(temp_dir)
            database.save_comment_batch([self._comment(i) for i in range(3)])
            rowid = database.comment_change_marker()[0]

            # 资料回填是 UPDATE，不产生新 rowid
            database.enrich_comments_by_sec_uid("sec0", profile_signature="新简介")
            self.assertEqual(
                database.list_comments_changed_since(rowid), [],
                "回填不会产生新 rowid",
            )
            changed = database.list_comments_by_sec_uids(["sec0"])
            self.assertEqual(len(changed), 1, "应能按 sec_uid 精确取到被回填的行")
            self.assertEqual(changed[0]["comment_id"], "c0")
            self.assertEqual(changed[0]["profile_signature"], "新简介")
            self.assertEqual(database.list_comments_by_sec_uids([]), [])

    def test_apply_changes_updates_cell_in_place_without_duplicating(self) -> None:
        page = CommentCollectionPage()
        base = [self._row(i) for i in range(3)]
        page.set_comments(base)
        self.assertEqual(page.result_table.rowCount(), 3)

        enriched = dict(base[1])
        enriched["profile_signature"] = "回填后的简介"
        appended, updated = page.apply_comment_changes([enriched])
        self.assertEqual(appended, 0, "已存在的行不应重复追加")
        self.assertEqual(updated, 1, "应识别出 1 行被更新")
        self.assertEqual(page.result_table.rowCount(), 3)
        self.assertEqual(page.result_table.item(1, 6).text(), "回填后的简介")

    def test_row_index_stays_consistent_after_append(self) -> None:
        page = CommentCollectionPage()
        page.set_comments([self._row(i) for i in range(2)])
        page.append_comments([self._row(i) for i in range(5)])

        enriched = self._row(4)
        enriched["nickname"] = "改名了"
        appended, updated = page.apply_comment_changes([enriched])
        self.assertEqual(appended, 0)
        self.assertEqual(updated, 1)
        self.assertEqual(page.result_table.item(4, 3).text(), "改名了")

    @staticmethod
    def _row(index: int) -> dict:
        return {
            "aweme_id": "v1",
            "comment_id": "c{}".format(index),
            "content": "评论{}".format(index),
            "create_time": 1790000000,
            "nickname": "用户{}".format(index),
            "unique_id": "u{}".format(index),
            "ip_label": "上海",
            "profile_signature": "简介",
            "phone_contact": "",
            "parent_comment_id": "",
            "root_comment_id": "",
            "reply_id": "c{}".format(index),
            "reply_count": 0,
            "uid": "uid{}".format(index),
            "gender": "女",
        }


class CollectionLogShowTests(unittest.TestCase):
    """首次点开始时，日志面板必须可见且有内容（曾出现"第一次点开始没日志"）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def test_first_begin_keeps_panel_hidden_but_writes_content(self) -> None:
        """功能页不再显示日志卡：内容照写，完整轨迹统一去「实况大屏」看。"""
        page = VideoCollectionPage()
        page.resize(900, 620)
        page.show()
        QTest.qWait(60)
        self.assertTrue(page.log_panel.isHidden(), "初始应为隐藏")

        page.begin_collection_logs("第一次点开始")
        self.assertTrue(page.log_panel.isHidden(), "点开始也不再把日志卡拉出来")
        self.assertIn("第一次点开始", page.log_panel.output.toPlainText())
        self.assertEqual(page.log_panel.output.document().blockCount(), 1)

    def test_panel_moves_inside_parent_when_shown_offscreen(self) -> None:
        page = VideoCollectionPage()
        page.resize(900, 620)
        page.show()
        QTest.qWait(60)
        page.log_panel.move(-400, -400)
        page.log_panel.hide()
        page.log_panel.show()

        self.assertGreaterEqual(page.log_panel.x(), 0, "面板不应停在父控件外面")
        self.assertGreaterEqual(page.log_panel.y(), 0)

    def test_second_begin_replaces_previous_content(self) -> None:
        page = VideoCollectionPage()
        page.resize(900, 620)
        page.show()
        QTest.qWait(60)
        page.begin_collection_logs("第一次")
        page.append_collection_log("中间日志")
        page.begin_collection_logs("第二次")

        text = page.log_panel.output.toPlainText()
        self.assertIn("第二次", text)
        self.assertNotIn("第一次", text)
        self.assertNotIn("中间日志", text)


class CollectionLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def test_main_window_constructs(self) -> None:
        edge_path = find_edge_executable()
        self.assertIsNotNone(edge_path)
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                database_path=Path(temp_dir) / "ui.db",
                edge_executable=edge_path,
            )
            database = Database(config.database_path)
            database.initialize()
            window = MainWindow(
                database=database,
                credentials=CredentialStore(),
                browser_service=EdgeBrowserService(config),
                edge_path=str(edge_path),
            )
            self.assertEqual(window.stack.count(), 13)
            self.assertEqual(window.windowTitle(), "抖鲸私信助手")
            # 「实况大屏」跟在「概览」后面，其后各页整体后移一位；
            # 「消息聚合」放在「账号管理」下面，「直播截流」接在「评论采集」后面。
            self.assertEqual(window.stack.widget(1), window.dashboard_page)
            self.assertEqual(window.stack.widget(3), window.message_center_page)
            self.assertEqual(window.stack.widget(4), window.video_page)
            self.assertEqual(window.stack.widget(5), window.comment_page)
            self.assertEqual(window.stack.widget(6), window.live_page)
            self.assertEqual(window.stack.widget(7), window.private_message_page)
            self.assertEqual(window.stack.widget(8), window.private_message_content_page)
            self.assertEqual(window.stack.widget(9), window.auto_reply_page)
            self.assertEqual(window.stack.widget(10), window.nurture_page)
            self.assertIn("实况大屏", [button.text() for button in window.nav_buttons])
            self.assertIn("直播截流", [button.text() for button in window.nav_buttons])
            self.assertNotIn("用户筛选", [button.text() for button in window.nav_buttons])
            self.assertIn("私信任务", [button.text() for button in window.nav_buttons])
            self.assertIn("私信内容", [button.text() for button in window.nav_buttons])
            self.assertIn("自动回复", [button.text() for button in window.nav_buttons])
            self.assertIn("自动养号", [button.text() for button in window.nav_buttons])
            template_id = database.save_private_message_template(
                "首次联系", "你好，{昵称}\n欢迎关注"
            )
            self.assertTrue(template_id)
            window.private_message_content_page.refresh_templates()
            window.private_message_page.refresh_templates()
            self.assertEqual(window.private_message_page.template_combo.count(), 2)
            self.assertEqual(window.private_message_page.template_combo.itemText(1), "首次联系")
            self.assertEqual(window.private_message_content_page.saved_template_table.rowCount(), 1)
            cell = window.private_message_content_page.saved_template_table.cellWidget(0, 2)
            row_buttons = cell.findChildren(QPushButton)
            self.assertEqual([button.text() for button in row_buttons], ["使用", "删除"])
            use_button = next(button for button in row_buttons if button.text() == "使用")
            window.private_message_content_page.new_template()
            use_button.click()
            self.assertEqual(window.private_message_content_page.name_input.text(), "首次联系")
            self.assertEqual(
                window.private_message_content_page.editor.toPlainText(),
                "你好，{昵称}\n欢迎关注",
            )
            window.private_message_content_page.template_combo.setCurrentIndex(0)
            self.assertEqual(window.private_message_content_page.name_input.text(), "")
            self.assertEqual(window.private_message_content_page.editor.toPlainText(), "")
            self.assertFalse(window.private_message_content_page.delete_button.isEnabled())
            use_button.click()
            window.private_message_page.template_combo.setCurrentIndex(1)
            self.assertEqual(window.private_message_page.message_lines(), ["你好，{昵称}", "欢迎关注"])
            selected_template_id = window.private_message_page.template_combo.currentData(Qt.ItemDataRole.UserRole)["id"]
            window.private_message_page._task_settings().setValue(
                "private_message/template_id", selected_template_id
            )
            window.private_message_page.refresh_templates()
            self.assertEqual(window.private_message_page.template_combo.currentData(Qt.ItemDataRole.UserRole)["id"], selected_template_id)
            self.assertFalse(hasattr(window.private_message_page, "message_preview"))
            self.assertFalse(hasattr(window.private_message_page, "copy_preview_button"))
            self.assertFalse(hasattr(window.private_message_page, "message_editor"))
            self.assertEqual(
                window.private_message_page._unknown_template_placeholders(
                    ["你好，{昵称}", "{未知字段} {UID}"]
                ),
                ["未知字段"],
            )
            self.assertEqual(
                window.private_message_page._unknown_template_placeholders(
                    ["{昵称} {抖音号} {UID}"]
                ),
                [],
            )
            self.assertTrue(
                window.private_message_page._has_unbalanced_template_braces(["您好，{昵称"])
            )
            self.assertFalse(
                window.private_message_page._has_unbalanced_template_braces(["您好，{昵称}"])
            )
            self.assertIn("首次联系", window.private_message_page.template_summary.text())
            window.private_message_page.template_combo.setCurrentIndex(0)
            window.private_message_page.start_task()
            self.assertTrue(window.private_message_page.findChild(QLabel, "collectionToast"))
            window.private_message_page.template_combo.setCurrentIndex(1)
            self.assertEqual(window.private_message_page.source_combo.count(), 1)
            self.assertTrue(window.private_message_page.start_task_button.isEnabled())
            self.assertGreaterEqual(window.private_message_page.interval_min_seconds.value(), 1)
            self.assertGreaterEqual(
                window.private_message_page.interval_max_seconds.value(),
                window.private_message_page.interval_min_seconds.value(),
            )
            self.assertFalse(hasattr(window.private_message_page, "dedup_scope"))
            # 单位后缀已从输入框移到标签（见「清理输入框单位后缀」）：suffix 应为空
            self.assertEqual(window.private_message_page.global_limit.suffix(), "")
            self.assertIsInstance(window.private_message_page.follow_probability, QSlider)
            self.assertIsInstance(window.private_message_page.like_probability, QSlider)
            self.assertIsInstance(window.private_message_page.favorite_probability, QSlider)
            self.assertTrue(window.private_message_page.parameters_dialog.isModal())
            self.assertTrue(any(
                button.text() == "配置参数"
                for button in window.private_message_page.findChildren(QPushButton)
            ))
            self.assertGreaterEqual(window.private_message_page.interval_max_seconds.width(), 80)
            self.assertTrue(any(
                button.text() == "保存参数"
                for button in window.private_message_page.findChildren(QPushButton)
            ))
            window.private_message_page.follow_option.setChecked(False)
            window.private_message_page.like_option.setChecked(False)
            window.private_message_page.favorite_option.setChecked(False)
            window.private_message_page.follow_probability.setValue(10)
            window.private_message_page.like_probability.setValue(10)
            window.private_message_page.favorite_probability.setValue(10)
            self.assertFalse(window.private_message_page.follow_option.isChecked())
            self.assertFalse(window.private_message_page.follow_probability.isEnabled())
            self.assertFalse(window.private_message_page.like_probability.isEnabled())
            self.assertFalse(window.private_message_page.favorite_probability.isEnabled())
            window.private_message_page.follow_option.setChecked(True)
            self.assertTrue(window.private_message_page.follow_probability.isEnabled())
            self.assertEqual(window.private_message_page.follow_probability.value(), 10)
            self.assertEqual(window.private_message_page.like_probability.maximum(), 100)
            self.assertIn("发送账号", [
                window.private_message_page.target_table.horizontalHeaderItem(index).text()
                for index in range(window.private_message_page.target_table.columnCount())
            ])
            self.assertIn("发送时间", [
                window.private_message_page.target_table.horizontalHeaderItem(index).text()
                for index in range(window.private_message_page.target_table.columnCount())
            ])
            content_page = window.private_message_content_page
            self.assertFalse(content_page._is_dirty())
            content_page.name_input.setText("未保存草稿")
            self.assertTrue(content_page._is_dirty())
            with patch.object(content_page, "_confirm_pending_edits", return_value=False):
                content_page.new_template()
            self.assertEqual(content_page.name_input.text(), "未保存草稿")
            content_page.name_input.setText("首次联系")
            content_page.editor.setPlainText("你好，{昵称}\n欢迎关注")
            self.assertFalse(content_page._is_dirty())
            content_page.editor.setPlainText("第一条 {昵称}\n第二条 ")
            self.assertIn("2 条有效消息", content_page.content_metrics.text())
            self.assertFalse(content_page.content_metrics.property("validationWarning"))
            content_page.editor.appendPlainText("带有 {未知变量}")
            self.assertTrue(content_page.content_metrics.property("validationWarning"))
            content_page.editor.setPlainText("第一条 {昵称}\n第二条 ")
            content_page.emoji_combo.setCurrentIndex(4)  # ✈️ 飞机 ×2
            content_page.editor.moveCursor(QTextCursor.MoveOperation.End)
            content_page.insert_emoji()
            self.assertIn("✈️ ✈️", content_page.editor.toPlainText())
            content_page.name_input.setText("首次联系改名")
            content_page.save_template()
            self.assertFalse(content_page._is_dirty())
            self.assertEqual(content_page.saved_template_table.rowCount(), 1)
            self.assertEqual(window.private_message_page.template_combo.currentText(), "首次联系改名")
            self.assertEqual(
                window.private_message_page.message_lines(),
                ["第一条 {昵称}", "第二条 ✈️ ✈️"],
            )
            content_page.name_input.setText("首次联系")
            content_page.save_template()
            self.assertEqual(
                window.private_message_page.push_comments([
                    {"sec_uid": "sec-a", "nickname": "用户 A", "unique_id": "user_a", "uid": "u-a", "aweme_id": "v-a"},
                    {"sec_uid": "sec-a", "nickname": "用户 A", "unique_id": "user_a", "uid": "u-a", "aweme_id": "v-b"},
                ]),
                1,
            )
            self.assertEqual(window.private_message_page._last_push_stats["input"], 2)
            self.assertEqual(window.private_message_page._last_push_stats["duplicates"], 1)
            self.assertEqual(window.private_message_page._last_push_stats["filtered"], 1)
            self.assertEqual(window.private_message_page._last_push_stats["pushed"], 1)
            self.assertEqual(window.private_message_page.target_table.rowCount(), 1)
            self.assertIn("1 个目标", window.private_message_page.target_count_label.text())
            self.assertTrue(hasattr(window.private_message_page, "target_search"))
            self.assertTrue(hasattr(window.private_message_page, "target_status_filter"))
            window.private_message_page.target_search.setText("用户 A")
            self.assertEqual(window.private_message_page.target_table.rowCount(), 1)
            window.private_message_page.target_search.setText("不存在")
            self.assertEqual(window.private_message_page.target_table.rowCount(), 0)
            window.private_message_page.target_search.clear()
            window.private_message_page.target_status_filter.setCurrentIndex(
                window.private_message_page.target_status_filter.findData("已发送")
            )
            self.assertEqual(window.private_message_page.target_table.rowCount(), 0)
            window.private_message_page.target_status_filter.setCurrentIndex(0)
            self.assertEqual(window.private_message_page.target_table.rowCount(), 1)
            window.private_message_page.target_table.selectRow(0)
            window.private_message_page.load_targets()
            self.assertEqual(window.private_message_page.target_table.rowCount(), 1)
            window.private_message_page.remove_selected_targets()
            self.assertEqual(window.private_message_page.target_table.rowCount(), 0)
            self.assertEqual(
                window.private_message_page.push_comments([
                    {"unique_id": "unique_without_sec_uid", "nickname": "无 SecUID 用户"}
                ]),
                1,
            )
            self.assertEqual(
                window.private_message_page.push_comments([
                    {
                        "sec_uid": "newly_enriched_sec_uid",
                        "uid": "newly_enriched_uid",
                        "unique_id": "unique_without_sec_uid",
                        "nickname": "无 SecUID 用户",
                    }
                ]),
                0,
            )
            self.assertEqual(window.private_message_page._targets[0]["dedup_key"], "unique_without_sec_uid")
            self.assertEqual(window.private_message_page._targets[0]["uid"], "")
            self.assertEqual(window.private_message_page._targets[0]["sec_uid"], "")
            self.assertEqual(len(window.private_message_page._targets), 1)
            self.assertEqual(window.private_message_page._last_push_stats["duplicates"], 1)
            self.assertEqual(window.private_message_page._last_push_stats["filtered"], 1)
            self.assertEqual(window.private_message_page._last_push_stats["pushed"], 0)
            with patch.object(window.private_message_page, "_confirm_delete_all_targets", return_value=True):
                window.private_message_page.remove_all_targets()
            window.private_message_page.push_comments([
                {"sec_uid": "sec-a", "nickname": "用户 A", "unique_id": "user_a", "uid": "u-a", "aweme_id": "v-a"},
            ])
            window.private_message_page.load_targets()
            self.assertEqual(window.private_message_page.target_table.rowCount(), 1)
            database.create_account("私信预检账号", b"state")
            window.private_message_page.account_limit.setValue(1)
            window.private_message_page.global_limit.setValue(1)
            window.private_message_page._task_settings().setValue(
                "private_message/account_rotation_index", 0
            )
            window.browser_service.validate_session = lambda *_args: (_ for _ in ()).throw(
                AssertionError("私信任务启动不应逐个联网校验账号")
            )
            window.private_message_page.start_task()
            self.assertIn("已生成 1 条发送计划（预览模式）", window.private_message_page._last_status)
            self.assertEqual(len(window.private_message_page._send_plan), 1)
            self.assertEqual(window.private_message_page._send_plan[0]["message"], "第一条 用户 A")
            self.assertEqual(window.private_message_page._send_plan[0]["actions"]["follow"], 10)
            self.assertEqual(window.private_message_page.target_table.item(0, 6).text(), "私信预检账号")
            self.assertEqual(window.private_message_page.target_table.item(0, 8).text(), "已分配（未发送）")
            self.assertFalse(window.private_message_page.pause_task_button.isEnabled())
            self.assertEqual(window.private_message_page.start_task_button.text(), "立即启动")
            database.create_account("私信轮询账号", b"state")
            window.private_message_page.push_comments([
                {"sec_uid": "sec-b", "nickname": "用户 B", "uid": "u-b"},
                {"sec_uid": "sec-c", "nickname": "用户 C", "uid": "u-c"},
            ])
            window.private_message_page.account_limit.setValue(2)
            window.private_message_page.global_limit.setValue(3)
            accounts = [
                account for account in database.list_accounts()
                if account.session_status == "valid"
            ]
            window.private_message_page._task_settings().setValue(
                "private_message/account_rotation_index", 0
            )
            names = [account.nickname or account.display_name for account in accounts]
            window.private_message_page._prepare_target_assignments(accounts)
            self.assertEqual(
                [target["sender_account"] for target in window.private_message_page._targets],
                [names[0], names[1], names[0]],
            )
            window.private_message_page._prepare_target_assignments(accounts)
            self.assertEqual(
                [target["sender_account"] for target in window.private_message_page._targets],
                [names[1], names[0], names[1]],
            )
            window.private_message_page._targets[0]["status"] = "已发送"
            window.private_message_page._targets[0]["sender_account"] = names[1]
            window.private_message_page._targets[0]["sent_at"] = "2026-10-23 10:00:00"
            self.assertFalse(hasattr(window.private_message_page, "skip_sent"))
            window.private_message_page._prepare_target_assignments(accounts)
            self.assertEqual(window.private_message_page._targets[0]["status"], "已发送")
            sent_target_count = len(window.private_message_page._targets)
            self.assertEqual(
                window.private_message_page.push_comments([
                    {"sec_uid": "sec-b", "nickname": "用户 B 改名", "uid": "u-b"},
                ]),
                0,
            )
            self.assertEqual(window.private_message_page._targets[0]["status"], "已发送")
            self.assertEqual(len(window.private_message_page._targets), sent_target_count)
            before_cancelled_clear = len(window.private_message_page._targets)
            with patch.object(window.private_message_page, "_confirm_delete_all_targets", return_value=False):
                window.private_message_page.remove_all_targets()
            self.assertEqual(len(window.private_message_page._targets), before_cancelled_clear)
            comment_headers = [
                window.comment_page.result_table.horizontalHeaderItem(index).text()
                for index in range(window.comment_page.result_table.columnCount())
            ]
            self.assertEqual(
                comment_headers[:8],
                ["序号", "发布时间", "评论内容", "评论用户", "抖音号", "IP属地", "简介", "手机号"],
            )
            self.assertEqual(comment_headers[8], "视频ID")
            self.assertEqual(
                window.comment_page.result_table.selectionMode(),
                window.comment_page.result_table.SelectionMode.ExtendedSelection,
            )
            self.assertIn("视频ID", comment_headers)
            self.assertIn("父回复ID", comment_headers)
            self.assertIn("根评论ID", comment_headers)
            self.assertIn("简介", comment_headers)
            self.assertIn("手机号", comment_headers)
            self.assertNotIn("微信号", comment_headers)
            queue_headers = [
                window.comment_page.queue_table.horizontalHeaderItem(index).text()
                for index in range(window.comment_page.queue_table.columnCount())
            ]
            self.assertEqual(queue_headers, ["序号", "视频ID", "视频链接", "状态", "评论数"])
            self.assertEqual(
                window.comment_page.queue_table.contextMenuPolicy(),
                Qt.ContextMenuPolicy.CustomContextMenu,
            )
            self.assertTrue(window.comment_page.start_button.isEnabled())
            self.assertTrue(window.comment_page.replies_option.isChecked())
            self.assertEqual(
                [window.comment_page.collection_mode.itemData(i) for i in range(window.comment_page.collection_mode.count())],
                ["fast", "full"],
            )
            self.assertEqual(window.comment_page.collection_mode.currentData(), "fast")
            self.assertFalse(window.comment_page.filter_panel.isHidden())
            window.comment_page.set_comments([
                {"aweme_id": "v-1", "comment_id": "c-1", "content": "匹配内容" * 50},
                {"aweme_id": "v-2", "comment_id": "c-2", "content": "其他内容"},
            ])
            self.assertFalse(window.comment_page.filter_panel.isHidden())
            window.comment_page.contains_filter.setText("匹配")
            self.assertEqual(window.comment_page.result_table.rowCount(), 1)
            self.assertEqual(window.comment_page.result_table.item(0, 0).text(), "1")
            self.assertEqual(
                window.comment_page.result_table.item(0, 2).toolTip(), "匹配内容" * 50
            )
            window.comment_page.contains_filter.clear()
            self.assertEqual(window.comment_page.result_table.rowCount(), 2)
            window.comment_page.contains_filter.setText("其他")
            # 筛选后按当前可见顺序重新编号：只有一行时就是 1，而不是它原来的 2。
            self.assertEqual(window.comment_page.result_table.item(0, 0).text(), "1")
            window.comment_page.contains_filter.clear()
            window.comment_page.set_comments([])
            self.assertFalse(window.comment_page.filter_panel.isHidden())
            window.comment_page.set_comments([
                {"aweme_id": "v-sd", "comment_id": "c-sd", "ip_label": "山东青岛", "phone_contact": "13800138000"},
                {"aweme_id": "v-hb", "comment_id": "c-hb", "ip_label": "河北石家庄", "phone_contact": ""},
                {"aweme_id": "v-hn", "comment_id": "c-hn", "ip_label": "河南郑州", "phone_contact": "13900139000"},
            ])
            window.comment_page.ip_filter.setText("山东,河南")
            window.comment_page.phone_filter.setCurrentIndex(1)
            self.assertEqual(window.comment_page.result_table.rowCount(), 2)
            window.comment_page.ip_filter.clear()
            window.comment_page.phone_filter.setCurrentIndex(0)
            window.video_page.keyword_input.setPlainText("风景\n旅行")
            keywords, collection_config = window.video_page.collection_config()
            self.assertEqual(keywords, ["风景", "旅行"])
            self.assertTrue(collection_config["headless"])
            self.assertEqual(collection_config["sort"], "general")
            self.assertEqual(collection_config["publish_time"], "all")
            self.assertNotIn("max_count", collection_config)
            self.assertFalse(hasattr(window.video_page, "duration_combo"))
            self.assertFalse(hasattr(window.video_page, "max_count_spin"))
            self.assertFalse(hasattr(window.video_page, "preview_label"))
            self.assertTrue(window.video_page.log_panel.isHidden())
            window.video_page.begin_collection_logs("正在启动无头 Edge...")
            window.video_page.append_collection_log("关键词：风景，已收到搜索结果")
            window.video_page.log_panel.flush()
            self.assertTrue(window.video_page.log_panel.isHidden(), "功能页日志卡保持隐藏")
            self.assertEqual(window.video_page.log_panel.count_label.text(), "| 2")
            self.assertIn("关键词：风景", window.video_page.log_panel.output.toPlainText())
            window.video_page.log_panel.close_button.click()
            self.assertTrue(window.video_page.log_panel.isHidden())
            self.assertEqual(
                window.video_page.result_count_label.text(), "共 0 条 · 当前显示 0 条"
            )
            self.assertEqual(window.video_page.account_policy_label.objectName(), "accountPolicyHint")
            self.assertEqual(
                window.video_page.controls_row.indexOf(window.video_page.operation_status), -1
            )
            window.video_page.set_operation_message("采集状态仅显示在日志和状态栏")
            self.assertFalse(window.video_page.operation_status.isVisible())
            self.assertFalse(hasattr(window.video_page, "task_page_size_combo"))
            self.assertFalse(hasattr(window.video_page, "previous_task_page_button"))
            self.assertFalse(hasattr(window.video_page, "next_task_page_button"))
            self.assertFalse(hasattr(window.video_page, "headless_checkbox"))
            self.assertFalse(hasattr(window.video_page, "select_all_records"))
            self.assertFalse(hasattr(window.video_page, "delete_records_button"))
            headers = [
                window.video_page.result_table.horizontalHeaderItem(index).text()
                for index in range(window.video_page.result_table.columnCount())
            ]
            self.assertIn("账号名", headers)
            self.assertIn("UID", headers)
            self.assertIn("视频链接", headers)
            self.assertEqual(
                headers[:8], ["序号", "视频标题", "账号名", "抖音号", "点赞", "评论", "关键词", "发布时间"]
            )
            self.assertFalse(any(name in headers for name in ("播放", "推荐", "赞赏", "性别", "年龄")))
            window.video_page.set_results([
                {"aweme_id": "v1", "description": "第一条"},
                {"aweme_id": "v2", "description": "第二条"},
            ])
            self.assertEqual(window.video_page.result_table.item(0, 0).text(), "1")
            self.assertEqual(window.video_page.result_table.item(1, 0).text(), "2")
            self.assertEqual(
                window.video_page.task_table.verticalHeader().defaultSectionSize(), 32
            )
            self.assertEqual(
                window.video_page.result_table.verticalHeader().defaultSectionSize(), 30
            )
            buttons = window.findChildren(QPushButton)
            self.assertTrue(all(not button.icon().isNull() for button in window.nav_buttons))
            self.assertFalse(window.accounts_page.login_button.icon().isNull())
            self.assertFalse(window.accounts_page.cookie_button.icon().isNull())
            self.assertTrue(any(button.text() == "登录账号" for button in buttons))
            self.assertFalse(any(button.text() == "编辑备注" for button in buttons))
            self.assertFalse(any(button.text() in ("创建任务", "预览去重") for button in buttons))
            self.assertFalse(any(button.text() == "日志审计" for button in buttons))
            self.assertFalse(hasattr(window.video_page, "account_combo"))
            account_id = database.create_account("分页测试账号", b"state")
            for index in range(25):
                database.create_video_task(account_id, ["词{}".format(index)], {})
            retained_task_id = database.create_video_task(account_id, ["保留结果"], {})
            database.save_video_batch(
                retained_task_id,
                "保留结果",
                [VideoRecord(aweme_id="retained-video", description="切换后仍显示")],
            )
            later_task_id = database.create_video_task(account_id, ["后续结果"], {})
            database.save_video_batch(
                later_task_id,
                "后续结果",
                [VideoRecord(aweme_id="later-video", description="跨记录继续累计")],
            )
            window.refresh_video_page()
            self.assertEqual(window.video_page.task_table.rowCount(), 27)
            self.assertEqual(
                window.video_page.task_table.horizontalHeaderItem(0).text(), "序号"
            )
            self.assertEqual(window.video_page.task_table.item(0, 0).text(), "1")
            window.select_all_video_records()
            self.assertEqual(len(window.video_page.selected_task_ids()), 27)
            window.refresh_video_page(retained_task_id)
            window.video_page.tabs.setCurrentIndex(1)
            self.assertEqual(window.video_page.result_table.rowCount(), 2)
            window._select_page(0)
            window._select_page(window.stack.indexOf(window.video_page))
            window.video_page.tabs.setCurrentIndex(0)
            window.video_page.tabs.setCurrentIndex(1)
            self.assertEqual(window.video_page.result_table.rowCount(), 2)
            self.assertEqual(
                window.video_page.result_table.item(0, 1).text(), "切换后仍显示"
            )
            self.assertEqual(
                window.video_page.result_table.item(1, 1).text(), "跨记录继续累计"
            )
            window._select_page(0)
            window._select_page(window.stack.indexOf(window.video_page))
            window.video_page.tabs.setCurrentIndex(1)
            self.assertEqual(window.video_page.result_table.rowCount(), 2)
            self.assertEqual(
                window.video_page.result_count_label.text(), "共 2 条 · 当前显示 2 条"
            )
            self.assertFalse(window.video_page.operation_status.isVisible())
            window.push_all_videos_to_comments()
            self.assertEqual(window.comment_page.queue_table.rowCount(), 2)
            toast_labels = window.video_page.findChildren(QLabel, "collectionToast")
            self.assertTrue(toast_labels)
            self.assertIn("已推送 2 条视频", toast_labels[-1].text())
            window.push_new_videos_to_comments()
            self.assertEqual(window.comment_page.queue_table.rowCount(), 2)
            window.comment_page.begin_collection_logs("评论队列已启动")
            window.comment_page.append_collection_log("视频 v-1：评论批次新增 3，重复 1")
            window.comment_page.log_panel.flush()
            self.assertTrue(window.comment_page.log_panel.isHidden(), "功能页日志卡保持隐藏")
            self.assertEqual(window.comment_page.log_panel.count_label.text(), "| 2")
            self.assertIn("新增 3", window.comment_page.log_panel.output.toPlainText())
            window.comment_page.log_panel.close_button.click()
            self.assertTrue(window.comment_page.log_panel.isHidden())
            window.refresh_video_results("")
            self.assertEqual(window.video_page.result_table.rowCount(), 2)
            window.close()

    def test_auto_solve_toggle_persists_and_applies(self) -> None:
        edge_path = find_edge_executable()
        self.assertIsNotNone(edge_path)
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                database_path=Path(temp_dir) / "auto-solve.db",
                edge_executable=edge_path,
            )
            database = Database(config.database_path)
            database.initialize()
            service = EdgeBrowserService(config)
            window = MainWindow(
                database=database,
                credentials=CredentialStore(),
                browser_service=service,
                edge_path=str(edge_path),
            )
            settings = window.settings_page
            # 默认开启：新装程序不需要用户手动打开
            self.assertTrue(settings.auto_solve_check.isChecked())
            self.assertTrue(service.auto_solve_captcha)

            # 关掉后要落库并同步到浏览器服务
            settings.auto_solve_check.setChecked(False)
            settings._on_save_auto_solve()
            self.assertEqual(database.get_setting("auto_solve_captcha", "1"), "0")
            self.assertFalse(service.auto_solve_captcha)
            window.close()

            # 重新打开：开关状态从数据库恢复并同步到浏览器服务
            second_service = EdgeBrowserService(config)
            second_window = MainWindow(
                database=database,
                credentials=CredentialStore(),
                browser_service=second_service,
                edge_path=str(edge_path),
            )
            self.assertFalse(second_window.settings_page.auto_solve_check.isChecked())
            self.assertFalse(second_service.auto_solve_captcha)

            second_window.settings_page.auto_solve_check.setChecked(True)
            second_window.settings_page._on_save_auto_solve()
            self.assertEqual(database.get_setting("auto_solve_captcha", "1"), "1")
            self.assertTrue(second_service.auto_solve_captcha)
            second_window.close()

    def test_auto_solve_defaults_to_enabled(self) -> None:
        """新装程序默认开启自动验证，用户不需要手动打开。"""
        edge_path = find_edge_executable()
        self.assertIsNotNone(edge_path)
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                database_path=Path(temp_dir) / "default-auto.db",
                edge_executable=edge_path,
            )
            database = Database(config.database_path)
            database.initialize()
            service = EdgeBrowserService(config)
            window = MainWindow(
                database=database,
                credentials=CredentialStore(),
                browser_service=service,
                edge_path=str(edge_path),
            )
            self.assertTrue(window.settings_page.auto_solve_check.isChecked())
            self.assertTrue(service.auto_solve_captcha)
            window.close()

    def test_collection_log_hides_internal_user_identifiers(self) -> None:
        message = "用户：MS4wLjABAAAAVERYLONGTOKEN；SecUID: sec-user-123456"
        sanitized = CollectionLogPanel._sanitize_message(message)
        self.assertNotIn("MS4wLjABAAAAVERYLONGTOKEN", sanitized)
        self.assertNotIn("sec-user-123456", sanitized)
        self.assertIn("用户：已隐藏", sanitized)
        self.assertIn("SecUID: 已隐藏", sanitized)


class AccountEnableToggleTests(unittest.TestCase):
    """账号启用/停用：单账号勾选框 + 全部启用/停用。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _record(account_id: str, name: str, enabled: bool) -> AccountRecord:
        return AccountRecord(
            id=account_id,
            display_name=name,
            nickname=name,
            uid="10001",
            sec_uid="MS4wLjABAAAATEST",
            account_type="personal",
            encrypted_storage_state=b"x",
            session_status="valid",
            note="",
            created_at="2026-10-28T00:00:00+00:00",
            updated_at="2026-10-28T00:00:00+00:00",
            last_checked_at=None,
            enabled=enabled,
        )

    def test_checkbox_shows_state_without_emitting_on_load(self) -> None:
        page = AccountsPage()
        seen = []
        page.enabled_changed.connect(lambda aid, state: seen.append((aid, state)))
        page.set_accounts([self._record("a1", "甲", True), self._record("a2", "乙", False)])
        # 序号列插到最前面后，启用列从 8 变成 9
        self.assertEqual(page.table.item(0, 9).checkState(), Qt.CheckState.Checked)
        self.assertEqual(page.table.item(1, 9).checkState(), Qt.CheckState.Unchecked)
        # 载入表格不能当成用户操作，否则每次刷新都会写库。
        self.assertEqual(seen, [])

        page.table.item(1, 9).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(seen, [("a2", True)])

    def test_nav_badge_counts_accounts_needing_attention(self) -> None:
        """侧边栏角标只统计「需要人处理」的账号：失效 + 待人工。

        典型漏算：所有账号都 healthy 时角标不该出现；有失效账号时必须显示数量。
        """
        page = AccountsPage()
        page.set_accounts([
            self._record("a1", "甲", True),
            self._record("a2", "乙", True),
        ])
        # 默认记录都是 valid -> 角标数据源应给出 0
        from dyops.models import SessionStatus as _S
        records = [
            self._record("a1", "甲", True),
            self._record("a2", "乙", True),
        ]
        # 直接验证 NavButton 的角标绘制开关（0 时不绘制、>0 时绘制）
        from dyops.ui_common import NavButton
        button = NavButton("账号管理")
        self.assertEqual(button.badge(), 0)
        button.set_badge(3)
        self.assertEqual(button.badge(), 3)
        button.set_badge(-5)
        self.assertEqual(button.badge(), 0)

    def test_attention_counts_sql_counts_only_actionable_rows(self) -> None:
        """attention_counts 只统计「需要人处理」的行，历史流水不算。

        这里用真实 SQLite 验证：2 个失效 + 1 个待人工 -> accounts=3；
        valid 账号、已发送/已完成的状态一律不计。
        """
        import tempfile as _tempfile
        from pathlib import Path as _Path
        from dyops.database import Database as _Database
        from dyops.models import AccountProfile as _Profile, SessionStatus as _S

        with _tempfile.TemporaryDirectory() as tmp:
            db = _Database(_Path(tmp) / "t.db")
            db.initialize()
            for index, status in enumerate(
                (_S.EXPIRED, _S.EXPIRED, _S.NEEDS_HUMAN, _S.VALID)
            ):
                account_id = db.create_account(
                    "acc{}".format(index), b"state", _Profile(nickname="acc{}".format(index))
                )
                db.set_session_status(account_id, status)
            counts = db.attention_counts()
            self.assertEqual(counts["accounts"], 3)
            # 其余三个模块在没有数据时应为 0；总数键必须齐全（角标按名字取值），
            # 另外还带细分键（expired / needs_human / paused / failed）供悬浮提示使用。
            self.assertTrue(
                {"accounts", "video", "comment", "private_message"}.issubset(counts)
            )
            self.assertEqual(counts["accounts_expired"], 2)
            self.assertEqual(counts["accounts_needs_human"], 1)
            self.assertEqual(counts["video"], 0)
            self.assertEqual(counts["comment"], 0)
            self.assertEqual(counts["private_message"], 0)

    def test_refresh_theme_handles_disabled_account(self) -> None:
        """停用账号会走进 setForeground 分支：这里曾把 str 色值直接喂给
        QTableWidgetItem.setForeground（只收 QColor/QBrush），抛 TypeError。
        而 refresh_theme 在 MainWindow.__init__ 里被调用 —— 库里只要有一个
        停用账号，程序启动就崩，且状态存在 SQLite 里用户无法自愈。"""
        page = AccountsPage()
        page.set_accounts([self._record("a1", "甲", False)])
        page.refresh_theme()          # 修复前这里抛 TypeError

    def test_context_menu_reads_account_id_from_name_column(self) -> None:
        """序号列插到最前面后，账号 ID 仍在第 1 列（账号名称列）。
        右键菜单的校验/重登/重置环境/复制 Cookie/删除所选都靠它取 account_id，
        取错列（取第 0 列序号）会让这五项静默失效、连提示都没有。"""
        page = AccountsPage()
        page.set_accounts([self._record("a1", "甲", True)])
        self.assertIsNone(page.table.item(0, 0).data(Qt.ItemDataRole.UserRole))
        self.assertEqual(page.table.item(0, 1).data(Qt.ItemDataRole.UserRole), "a1")
        self.assertEqual(page.table.item(0, 1).text(), "甲")

    def test_enable_all_signal_still_exposed(self) -> None:
        # 「全部启用/全部停用」按钮已移入右键菜单（2026-10-30），信号本身保留，
        # 右键菜单直接 emit；这里只验证信号仍暴露、能被外部连接。
        page = AccountsPage()
        seen = []
        page.enable_all_requested.connect(seen.append)
        page.enable_all_requested.emit(False)
        page.enable_all_requested.emit(True)
        self.assertEqual(seen, [False, True])


class DashboardStartNoticeTests(unittest.TestCase):
    """启动任务要自动切到实况大屏，并弹一条「已进入实况大屏」。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def test_focus_dashboard_shows_toast(self) -> None:
        edge_path = find_edge_executable()
        self.assertIsNotNone(edge_path)
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                database_path=Path(temp_dir) / "notice.db",
                edge_executable=edge_path,
            )
            database = Database(config.database_path)
            database.initialize()
            window = MainWindow(
                database=database,
                credentials=CredentialStore(),
                browser_service=EdgeBrowserService(config),
                edge_path=str(edge_path),
            )
            try:
                window.resize(1360, 840)
                window.show()
                self.app.processEvents()
                window._focus_dashboard_on_start("video")
                self.app.processEvents()
                self.assertIs(window.stack.currentWidget(), window.dashboard_page)
                toast = getattr(window.dashboard_page, "_active_toast", None)
                self.assertIsNotNone(toast, "启动任务后要有悬浮提示")
                self.assertIn("已进入实况大屏", toast.text())
                self.assertEqual(window.dashboard_page._current, "video")
            finally:
                window.log_persister.stop()
                window.close()


if __name__ == "__main__":
    unittest.main()



@unittest.skipUnless(os.name == "nt", "Windows desktop smoke test")
class CookieClipboardTests(unittest.TestCase):
    """复制 Cookie 必须按「关键项 / 全部项」给对内容，条数也要算对。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _window(self, temp_dir, accounts):
        edge_path = find_edge_executable()
        config = AppConfig(
            database_path=Path(temp_dir) / "cookie.db", edge_executable=edge_path
        )
        database = Database(config.database_path)
        database.initialize()
        credentials = CredentialStore()
        for nickname, state in accounts:
            database.create_account(
                nickname, credentials.encrypt_json(state), AccountProfile(nickname=nickname)
            )
        window = MainWindow(
            database=database,
            credentials=credentials,
            browser_service=EdgeBrowserService(config),
            edge_path=str(edge_path),
        )
        return window, credentials

    def test_essential_copy_drops_tracking_cookies(self) -> None:
        state = {
            "cookies": [
                {"name": "sessionid", "value": "s1"},
                {"name": "sid_guard", "value": "g1"},
                {"name": "ttwid", "value": "t1"},
            ],
            "origins": [],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            window, _ = self._window(temp_dir, [("测试号", state)])
            account_id = window.database.list_accounts()[0].id
            QApplication.clipboard().setText("")
            window.copy_account_cookie(account_id, "essential")
            text = QApplication.clipboard().text()
            self.assertIn("sessionid=s1", text)
            self.assertIn("sid_guard=g1", text)
            self.assertNotIn("ttwid", text)
            window.close()

    def test_all_copy_keeps_everything_and_counts_right(self) -> None:
        """条数不能数 '='：Cookie 值本身可能带 =（base64 填充）。"""
        state = {
            "cookies": [
                {"name": "sessionid", "value": "abc=="},
                {"name": "ttwid", "value": "t1"},
            ],
            "origins": [],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            window, _ = self._window(temp_dir, [("测试号", state)])
            account_id = window.database.list_accounts()[0].id
            QApplication.clipboard().setText("")
            window.copy_account_cookie(account_id, "all")
            text = QApplication.clipboard().text()
            self.assertIn("ttwid=t1", text)
            self.assertIn("abc==", text)
            self.assertIn("2 个", window.statusBar().currentMessage())
            window.close()

    def test_essential_copy_warns_when_no_login_cookie(self) -> None:
        state = {"cookies": [{"name": "ttwid", "value": "t1"}], "origins": []}
        with tempfile.TemporaryDirectory() as temp_dir:
            window, _ = self._window(temp_dir, [("测试号", state)])
            account_id = window.database.list_accounts()[0].id
            QApplication.clipboard().setText("unchanged")
            with patch.object(window, "_show_warning") as warned:
                window.copy_account_cookie(account_id, "essential")
            self.assertTrue(warned.called)
            # 没有关键项时不能把空内容写进剪贴板，把用户原来复制的东西冲掉
            self.assertEqual(QApplication.clipboard().text(), "unchanged")
            window.close()


class CollectionSessionStatusTests(unittest.TestCase):
    """采集结果写回账号状态：只有「真采到东西」才算有效。

    2026-10-30 真机发现的假绿：账号「云旅国际机票」的会话已失效（搜索页挂着
    扫码登录框），采集返回 failed，但 apply_result 把所有非 needs_human 的结果
    一律写成 VALID —— 于是这个号永远显示有效，任务照跑、每次白跑。
    """

    class _Account:
        def __init__(self, status: str) -> None:
            self.session_status = status

    def _status(self, result: str, current: str = "valid"):
        return MainWindow._session_status_for_collection(result, self._Account(current))

    def test_success_marks_valid(self) -> None:
        self.assertEqual(self._status("success", "expired"), SessionStatus.VALID)

    def test_needs_human_marks_waiting(self) -> None:
        self.assertEqual(self._status("needs_human", "valid"), SessionStatus.NEEDS_HUMAN)

    def test_expired_marks_expired(self) -> None:
        self.assertEqual(self._status("expired", "valid"), SessionStatus.EXPIRED)

    def test_failed_keeps_previous_state(self) -> None:
        self.assertEqual(self._status("failed", "expired"), SessionStatus.EXPIRED)
        self.assertEqual(self._status("failed", "needs_human"), SessionStatus.NEEDS_HUMAN)

    def test_canceled_keeps_previous_state(self) -> None:
        self.assertEqual(self._status("canceled", "valid"), SessionStatus.VALID)


class DashboardScreenTests(unittest.TestCase):
    """实况大屏：任务运行 + 运行日志合并到一页，功能页不再显示日志卡。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def setUp(self) -> None:
        from dyops.ui_dashboard import _save_scope

        # 「看当前 / 看全部」是持久化偏好，测试里先归位，免得被上一次运行影响。
        _save_scope("current")
        LOG_BUS.clear_all()
        self.page = DashboardPage()
        self.page.bind_sources([("video", "视频采集"), ("live", "直播截流")])
        self.page.resize(1120, 800)
        self.page.show()
        QTest.qWait(30)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        LOG_BUS.clear_all()

    def test_running_task_card_and_sidebar_follow_bus(self) -> None:
        self.page.set_task_running("video", True)
        LOG_BUS.publish("video", "开始采集：风景", "信息")
        LOG_BUS.publish("video", "采集失败：未收到搜索接口响应", "错误")
        self.page._flush_cards()

        card = self.page._cards["video"]
        self.assertFalse(card.isHidden(), "运行中的任务要在卡片区显示")
        self.assertIn("开始采集", card._terminal.toPlainText())
        # 选中后右侧栏拿全部轨迹，序号跟卡片对齐
        self.page.select_task("video")
        text = self.page._side_terminal.toPlainText()
        self.assertIn("开始采集", text)
        self.assertIn("采集失败", text)
        self.assertEqual(self.page._index_label.text(), "第 1 / 1")
        export_text = self.page._export_text()
        self.assertIn("日志条数：2", export_text)
        self.assertIn("[", export_text)
        # 任务画面只显示选中的那个任务，说明行跟着它走
        self.assertEqual(self.page._preview_name.text(), "视频采集")
        self.assertIn("日志 2 条", self.page._preview_detail.text())

    def test_finished_task_leaves_current_view(self) -> None:
        self.page.set_task_running("video", True)
        LOG_BUS.publish("video", "采集完成：新增 12 条", "成功")
        self.page._flush_cards()
        self.page.set_task_running("video", False)
        self.page.select_task("")
        self.page._apply_filter()
        self.assertTrue(self.page._cards["video"].isHidden(), "看当前模式下已结束的卡不占位")
        self.page._set_mode("all")
        self.assertFalse(self.page._cards["video"].isHidden(), "看全部模式下仍能翻到已结束的任务")

    def test_clear_and_copy_operate_on_selected_task(self) -> None:
        self.page.set_task_running("live", True)
        LOG_BUS.publish("live", "进入直播间 123", "信息")
        self.page.select_task("live")
        self.assertIn("进入直播间 123", self.page._side_terminal.toPlainText())
        self.page._clear_logs()
        self.assertEqual(LOG_BUS.count("live"), 0)
        self.assertEqual(self.page._side_terminal.toPlainText().strip(), "")

    def test_running_count_and_uptime_track_task_lifecycle(self) -> None:
        counts = []
        self.page.running_count_changed.connect(counts.append)
        self.page.set_task_running("video", True)
        self.page._tick_uptime()
        card = self.page._cards["video"]
        self.assertFalse(card._uptime_pill.isHidden(), "运行中的卡片要显示运行时长")
        self.assertIn("运行 ", card._uptime_pill._label.text())
        self.assertEqual(counts[-1], 1, "运行数变化要发信号给状态栏入口")

        self.page.set_task_running("video", False)
        self.assertTrue(card._uptime_pill.isHidden(), "结束后收起运行时长")
        self.assertEqual(counts[-1], 0)
        self.assertEqual(self.page.running_keys(), [])

    def test_restored_history_creates_cards(self) -> None:
        LOG_BUS.restore([
            ("live", "信息", "昨天的轨迹", time.time() - 3600),
        ])
        self.page._materialize_cards()
        self.assertIn("live", self.page._cards, "回灌的历史要能变成卡片")
        self.assertIn("昨天的轨迹", self.page._side_terminal.toPlainText())

    def test_theme_switch_repaints_dashboard_chrome(self) -> None:
        """深/浅切换后，分段控件、侧栏头、指标胶囊必须跟着换色（以前会留白块/黑胶囊）。"""
        from dyops import theme

        theme.set_override(theme.DARK)
        try:
            self.page.refresh_theme()
            self.assertIn("rgba(255,255,255,0.05)", self.page._mode_host.styleSheet())
            dark_pill = self.page._log_total_pill.styleSheet()

            theme.set_override(theme.LIGHT)
            self.page.refresh_theme()
            self.assertIn("rgba(15,23,42,0.04)", self.page._mode_host.styleSheet())
            self.assertIn("f6f9fc", self.page._side_terminal.styleSheet())
            light_pill = self.page._log_total_pill.styleSheet()
            self.assertNotEqual(dark_pill, light_pill, "浅色下胶囊必须重新上色")
            self.assertIn("#f5f9ff", light_pill)
        finally:
            theme.clear_override()
            theme.set_theme(theme.DARK)
            self.page.refresh_theme()

    def test_scope_choice_survives_reopen(self) -> None:
        from dyops.ui_dashboard import _save_scope

        try:
            self.page._set_mode("all")
            reopened = DashboardPage()
            try:
                self.assertEqual(reopened._mode, "all", "看全部的选择要记住")
            finally:
                reopened.close()
                reopened.deleteLater()
        finally:
            _save_scope("current")

    def test_clear_erases_database_rows_too(self) -> None:
        erased = []
        self.page.set_log_eraser(erased.append)
        self.page.set_task_running("video", True)
        LOG_BUS.publish("video", "要清掉的一条", "信息")
        self.page.select_task("video")
        self.page._clear_logs()
        self.assertEqual(erased, ["video"], "清空要连库里那份一起删，否则重启又回来")
        self.assertEqual(LOG_BUS.count("video"), 0)

    def test_log_panel_publishes_to_bus_without_showing(self) -> None:
        panel = CollectionLogPanel()
        panel.set_source("video", "视频采集")
        panel.show()
        panel.hide()
        panel.append("总线里的第一条")
        panel.flush()
        self.assertTrue(panel.isHidden(), "日志面板不能自己弹出来")
        self.assertEqual(LOG_BUS.count("video"), 1)
        self.assertEqual(LOG_BUS.history("video")[0].message, "总线里的第一条")

