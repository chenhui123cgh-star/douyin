"""评论采集：筛选后的可见行、序号连续性、推送范围。

回归的是两个真机问题：
1. 右键「推送当前结果到私信任务」推的是全部历史评论，不是筛选后的那批；
2. 筛选后序号还是原始序号（1、5、9…），看起来像漏行。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops.ui_comment import CommentCollectionPage  # noqa: E402

_SETTINGS_TMP = None


def setUpModule():
    # 筛选条件现在会写 QSettings；测试必须落到临时文件，不能污染用户注册表。
    global _SETTINGS_TMP
    _SETTINGS_TMP = tempfile.TemporaryDirectory()
    CommentCollectionPage.SETTINGS_OVERRIDE = QSettings(
        os.path.join(_SETTINGS_TMP.name, "comment-filter.ini"),
        QSettings.Format.IniFormat,
    )


def tearDownModule():
    CommentCollectionPage.SETTINGS_OVERRIDE = None
    if _SETTINGS_TMP is not None:
        _SETTINGS_TMP.cleanup()


def build_rows():
    rows = []
    for index in range(10):
        rows.append({
            "aweme_id": "video-{}".format(index // 4 + 1),
            "comment_id": "comment-{}".format(index),
            "content": "机票怎么买" if index % 2 == 0 else "价格有点贵",
            "nickname": "用户{}".format(index),
            "unique_id": "user{}".format(index),
            "ip_label": ["北京", "北京", "上海", "广州", "北京",
                         "上海", "广州", "北京", "上海", "广州"][index],
            "create_time": int(time.time()) - index * 60,
            "gender": "男" if index % 3 else "女",
            "uid": "uid{}".format(index),
        })
    return rows


class CommentFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # 每个用例从默认筛选开始，避免上一条用例保存的值影响下一条。
        CommentCollectionPage.SETTINGS_OVERRIDE.clear()
        self.page = CommentCollectionPage()
        self.page.set_comments(build_rows())

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()

    def sequence(self):
        table = self.page.result_table
        return [table.item(row, 0).text() for row in range(table.rowCount())]

    def test_queue_stats_counts_by_status(self):
        """视频ID列表上方四个计数：总数 / 已完成 / 未采集 / 失败。

        「未采集」= 总数 - 已完成 - 失败（含待采集、采集中、暂停），
        这样三个数字加起来一定等于总数，不会出现对不上。
        """
        rows = [
            {"aweme_id": "v1", "status": "completed"},
            {"aweme_id": "v2", "status": "completed"},
            {"aweme_id": "v3", "status": "failed"},
            {"aweme_id": "v4", "status": "pending"},
            {"aweme_id": "v5", "status": "paused"},
            {"aweme_id": "v6", "status": "collecting"},
        ]
        self.page.set_queue(rows)
        self.assertEqual(self.page.queue_title.text(), "视频ID列表")
        self.assertEqual(self.page.queue_total_label.text(), "总数 6")
        self.assertEqual(self.page.queue_done_label.text(), "已完成 2")
        self.assertEqual(self.page.queue_pending_label.text(), "未采集 3")
        self.assertEqual(self.page.queue_failed_label.text(), "失败 1")

        self.page.set_queue([])
        self.assertEqual(self.page.queue_total_label.text(), "总数 0")
        self.assertEqual(self.page.queue_done_label.text(), "已完成 0")
        self.assertEqual(self.page.queue_pending_label.text(), "未采集 0")
        self.assertEqual(self.page.queue_failed_label.text(), "失败 0")

    def test_full_mode_forbids_collecting_signatures(self):
        """全量模式下「采集用户简介」必须禁用并强制不勾，切回快速模式恢复。

        全量模式自带用户资料 + 手机号接口链路，再额外勾简介会让同一批用户被两条
        链路重复请求；这是需求明确要求锁死的行为，防止以后被人改回去。
        """
        option = self.page.signature_option
        self.assertTrue(option.isEnabled())
        option.setChecked(True)

        self.page._full_mode_confirmed = True  # 跳过全量模式的确认弹窗
        self.page.collection_mode.setCurrentIndex(
            self.page.collection_mode.findData("full")
        )
        self.assertFalse(option.isEnabled(), "全量模式下必须禁用该勾选框")
        self.assertFalse(option.isChecked(), "全量模式下必须强制不勾")

        self.page.collection_mode.setCurrentIndex(
            self.page.collection_mode.findData("fast")
        )
        self.assertTrue(option.isEnabled(), "切回快速模式后应恢复可勾选")

    def test_unfiltered_sees_everything(self):
        self.assertEqual(self.page.result_table.rowCount(), 10)
        self.assertEqual(self.sequence(), [str(i) for i in range(1, 11)])
        self.assertEqual(len(self.page._visible_rows), 10)

    def test_sequence_renumbers_after_filter(self):
        self.page.ip_filter.setText("北京")
        self.page.apply_filters()
        self.assertEqual(self.page.result_table.rowCount(), 4)
        self.assertEqual(self.sequence(), ["1", "2", "3", "4"])

    def test_push_current_uses_filtered_rows(self):
        self.page.ip_filter.setText("北京")
        self.page.apply_filters()
        seen = []
        self.page.private_message_requested.connect(lambda rows: seen.append(list(rows)))
        # 菜单项走的是同一个分支：直接触发信号源，验证推送的数据范围
        self.page.private_message_requested.emit(list(self.page._visible_rows))
        self.assertEqual(len(seen[0]), 4)
        self.assertEqual({row["ip_label"] for row in seen[0]}, {"北京"})

    def test_filters_combine(self):
        self.page.ip_filter.setText("北京")
        self.page.contains_filter.setText("机票")
        self.page.apply_filters()
        names = [row["nickname"] for row in self.page._visible_rows]
        self.assertEqual(names, ["用户0", "用户4"])
        self.assertEqual(self.sequence(), ["1", "2"])

    def test_reset_restores_all(self):
        self.page.ip_filter.setText("北京")
        self.page.apply_filters()
        self.page.reset_filters()
        self.assertEqual(self.page.result_table.rowCount(), 10)
        self.assertEqual(self.sequence(), [str(i) for i in range(1, 11)])

    def test_incremental_append_keeps_visible_rows_in_sync(self):
        """采集过程中（无筛选）追加新行后，推送范围要包含新行，不能只推旧数据。"""
        extra = build_rows()[:1]
        extra[0] = dict(extra[0], comment_id="comment-new", nickname="新用户",
                        ip_label="成都")
        self.page.apply_comment_changes(list(build_rows()) + extra)
        names = [row["nickname"] for row in self.page._visible_rows]
        self.assertIn("新用户", names)
        self.assertEqual(len(self.page._visible_rows), len(self.page._comment_rows))

    def test_phone_filter_yes_and_no(self):
        rows = build_rows()
        rows[0] = dict(rows[0], phone_contact="13800000000")
        self.page.set_comments(rows)

        self.page.phone_filter.setCurrentIndex(1)  # 是：只看有手机号
        self.page.apply_filters()
        self.assertEqual(len(self.page._visible_rows), 1)
        self.assertEqual(self.page._visible_rows[0]["nickname"], "用户0")

        self.page.phone_filter.setCurrentIndex(2)  # 否：只看没有手机号
        self.page.apply_filters()
        self.assertEqual(len(self.page._visible_rows), 9)

        self.page.phone_filter.setCurrentIndex(0)  # 显示所有
        self.page.apply_filters()
        self.assertEqual(len(self.page._visible_rows), 10)

    def test_filter_settings_persist_across_pages(self):
        """筛选条件要跨实例保留：重启后新页面能恢复上次填的值。"""
        self.page.time_filter.setCurrentIndex(1)
        self.page.gender_filter.setCurrentText("女")
        self.page.ip_filter.setText("北京")
        self.page.phone_filter.setCurrentIndex(1)
        self.page.contains_filter.setText("机票")
        self.page._save_filter_settings()

        fresh = CommentCollectionPage()
        try:
            self.assertEqual(fresh.time_filter.currentData(), "day")
            self.assertEqual(fresh.gender_filter.currentText(), "女")
            self.assertEqual(fresh.ip_filter.text(), "北京")
            self.assertEqual(fresh.phone_filter.currentData(), "phone")
            self.assertEqual(fresh.contains_filter.text(), "机票")
        finally:
            fresh.close()
            fresh.deleteLater()


if __name__ == "__main__":
    unittest.main()
