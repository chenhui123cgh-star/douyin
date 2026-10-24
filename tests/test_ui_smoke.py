from __future__ import annotations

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

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from PySide6.QtWidgets import QSlider

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig, find_edge_executable
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.models import VideoRecord
from dyops.security import CredentialStore
from dyops.ui import CollectionLogPanel, MainWindow


@unittest.skipUnless(os.name == "nt", "Windows desktop smoke test")
class UiSmokeTests(unittest.TestCase):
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
            self.assertEqual(window.stack.count(), 9)
            self.assertEqual(window.windowTitle(), "抖鲸私信助手")
            self.assertEqual(window.stack.widget(2), window.video_page)
            self.assertEqual(window.stack.widget(3), window.comment_page)
            self.assertEqual(window.stack.widget(4), window.private_message_page)
            self.assertEqual(window.stack.widget(5), window.private_message_content_page)
            self.assertNotIn("用户筛选", [button.text() for button in window.nav_buttons])
            self.assertIn("私信任务", [button.text() for button in window.nav_buttons])
            self.assertIn("私信内容", [button.text() for button in window.nav_buttons])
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
            self.assertEqual(window.private_message_page.global_limit.suffix(), " 条")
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
            content_page.emoji_combo.setCurrentIndex(2)
            content_page.emoji_count.setValue(2)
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
            self.assertIn("已生成 1 条发送计划（预览模式）", window.private_message_page.operation_status.text())
            self.assertEqual(len(window.private_message_page._send_plan), 1)
            self.assertEqual(window.private_message_page._send_plan[0]["message"], "第一条 用户 A")
            self.assertEqual(window.private_message_page._send_plan[0]["actions"]["follow"], 10)
            self.assertEqual(window.private_message_page.target_table.item(0, 5).text(), "私信预检账号")
            self.assertEqual(window.private_message_page.target_table.item(0, 7).text(), "已分配（未发送）")
            self.assertFalse(window.private_message_page.pause_task_button.isEnabled())
            self.assertFalse(window.private_message_page.stop_task_button.isEnabled())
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
            self.assertTrue(window.comment_page.phone_option.isEnabled())
            self.assertFalse(window.comment_page.phone_option.isChecked())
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
            self.assertEqual(window.comment_page.result_table.item(0, 0).text(), "2")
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
            self.assertFalse(window.video_page.log_panel.isHidden())
            self.assertEqual(window.video_page.log_panel.count_label.text(), "| 2")
            self.assertIn("关键词：风景", window.video_page.log_panel.output.toPlainText())
            window.video_page.log_panel.close_button.click()
            self.assertTrue(window.video_page.log_panel.isHidden())
            self.assertEqual(window.video_page.result_count_label.text(), "累计 0 条")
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
            self.assertTrue(window.accounts_page.login_button.icon().isNull())
            self.assertTrue(window.accounts_page.validate_button.icon().isNull())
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
            window._select_page(2)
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
            window._select_page(2)
            window.video_page.tabs.setCurrentIndex(1)
            self.assertEqual(window.video_page.result_table.rowCount(), 2)
            self.assertEqual(window.video_page.result_count_label.text(), "累计 2 条")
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
            self.assertFalse(window.comment_page.log_panel.isHidden())
            self.assertEqual(window.comment_page.log_panel.count_label.text(), "| 2")
            self.assertIn("新增 3", window.comment_page.log_panel.output.toPlainText())
            window.comment_page.log_panel.close_button.click()
            self.assertTrue(window.comment_page.log_panel.isHidden())
            window.refresh_video_results("")
            self.assertEqual(window.video_page.result_table.rowCount(), 2)
            window.close()

    def test_collection_log_hides_internal_user_identifiers(self) -> None:
        message = "用户：MS4wLjABAAAAVERYLONGTOKEN；SecUID: sec-user-123456"
        sanitized = CollectionLogPanel._sanitize_message(message)
        self.assertNotIn("MS4wLjABAAAAVERYLONGTOKEN", sanitized)
        self.assertNotIn("sec-user-123456", sanitized)
        self.assertIn("用户：已隐藏", sanitized)
        self.assertIn("SecUID: 已隐藏", sanitized)


if __name__ == "__main__":
    unittest.main()

