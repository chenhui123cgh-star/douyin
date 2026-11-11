"""视频采集筛选 + 按筛选结果推送（离线，不联网）。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops.database import Database  # noqa: E402
from dyops.ui_video import VideoCollectionPage  # noqa: E402


def _row(index: int, comments: int) -> dict:
    return {
        "aweme_id": "73000000000000{:04d}".format(index),
        "description": "第 {} 条作品".format(index),
        "nickname": "作者{}".format(index),
        "comment_count": comments,
        "digg_count": comments * 10,
        "create_time": 1700000000,
    }


class VideoFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.page = VideoCollectionPage()
        # 评论数：0/0/3/40/120
        self.rows = [_row(0, 0), _row(1, 0), _row(2, 3), _row(3, 40), _row(4, 120)]
        self.page.set_results(self.rows)

    def test_no_filter_shows_everything(self):
        self.assertEqual(self.page.result_table.rowCount(), 5)
        self.assertEqual(len(self.page.visible_result_ids()), 5)
        self.assertIn("共 5 条 · 当前显示 5 条", self.page.result_count_label.text())

    def test_threshold_1_drops_zero_comment_videos(self):
        self.page.min_comment_spin.setValue(1)
        self.assertEqual(self.page.result_table.rowCount(), 3)
        # 序号按当前顺序重排，不跳号
        self.assertEqual(
            [self.page.result_table.item(row, 0).text() for row in range(3)],
            ["1", "2", "3"],
        )
        self.assertEqual(len(self.page.visible_result_ids()), 3)
        self.assertIn("共 5 条 · 当前显示 3 条", self.page.result_count_label.text())

    def test_threshold_filters_by_comment_count(self):
        self.page.min_comment_spin.setValue(50)
        self.assertEqual(self.page.result_table.rowCount(), 1)
        self.assertEqual(self.page.visible_result_ids(), [self.rows[4]["aweme_id"]])

    def test_reset_restores_all_rows(self):
        self.page.min_comment_spin.setValue(50)
        self.page.reset_filter_button.click()
        self.assertEqual(self.page.min_comment_spin.value(), 0)
        self.assertEqual(self.page.result_table.rowCount(), 5)

    def test_empty_filter_result_gives_empty_ids(self):
        self.page.min_comment_spin.setValue(99999)
        self.assertEqual(self.page.result_table.rowCount(), 0)
        self.assertEqual(self.page.visible_result_ids(), [])


class VideoPushTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "push.db")
        self.database.initialize()
        with self.database.connect() as connection:
            for index, comments in enumerate((0, 3, 40)):
                connection.execute(
                    "INSERT INTO videos(aweme_id, description, comment_count, first_collected_at, updated_at)"
                    " VALUES(?,?,?, datetime('now'), datetime('now'))",
                    ("73000000000000{:04d}".format(index), "作品{}".format(index), comments),
                )
            connection.commit()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_enqueue_only_given_ids(self):
        added, existing = self.database.enqueue_comment_videos(
            ["730000000000000001", "730000000000000002"]
        )
        self.assertEqual((added, existing), (2, 0))
        queued = {row["aweme_id"] for row in self.database.list_comment_queue()}
        self.assertEqual(queued, {"730000000000000001", "730000000000000002"})
        self.assertNotIn("730000000000000000", queued)

    def test_enqueue_new_respects_given_ids(self):
        # 先入队一条，再按「筛选结果」推新：只补没进过队列的那条
        self.database.enqueue_comment_videos(["730000000000000001"])
        added, existing = self.database.enqueue_new_comment_videos(
            ["730000000000000001", "730000000000000002"]
        )
        self.assertEqual(added, 1)
        self.assertEqual(existing, 0)
        queued = {row["aweme_id"] for row in self.database.list_comment_queue()}
        self.assertEqual(queued, {"730000000000000001", "730000000000000002"})


if __name__ == "__main__":
    unittest.main()
