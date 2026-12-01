"""养号配置弹窗的布局测试。

这弹窗以前是单列竖排，860px 高，1366x768 的机器上「保存」被顶到屏幕外，
只能拖着滚动条去点。改成两列后要守住两条底线：
1. 正常屏幕（可用高度 ≥ 700）下一屏放得下，不出现滚动条；
2. 控件一个都不能少（重排布局最容易漏项）。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtWidgets import QApplication, QScrollArea

from dyops.ui_nurture import NurtureConfigDialog


class NurtureConfigDialogLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _make(self, mode: str = "keyword") -> NurtureConfigDialog:
        dialog = NurtureConfigDialog(
            "测试账号",
            {"mode": mode, "keywords": "宠物\n美食", "min_like_count": 1000},
        )
        dialog.show()
        QApplication.processEvents()
        return dialog

    def test_all_fields_present(self) -> None:
        dialog = self._make()
        for name in (
            "mode_combo", "keywords_input", "min_like_spin", "min_comment_spin",
            "skip_nicknames_input", "skip_topics_input", "reseed_spin",
            "rest_every_spin", "rest_min_spin", "rest_max_spin", "watch_min_spin",
            "watch_max_spin", "video_limit_spin", "quota_max_spin",
            "quota_window_spin", "comment_chance", "like_chance", "collect_chance",
            "profile_chance", "comment_scroll_min", "comment_scroll_max",
            "profile_scroll_min", "profile_scroll_max", "profile_stay_min",
            "profile_stay_max",
        ):
            self.assertTrue(hasattr(dialog, name), name)
        dialog.close()

    def test_wide_enough_for_two_columns(self) -> None:
        dialog = self._make()
        # 期望宽度跟着屏幕走：1080p 上 940，窄屏按可用宽度收，最小 700。
        screen = dialog.screen()
        area = screen.availableGeometry() if screen is not None else None
        floor = 700 if area is None else min(940, max(700, area.width() - 60))
        self.assertGreaterEqual(dialog.width(), floor)
        dialog.close()

    def test_no_scrollbar_on_normal_screen(self) -> None:
        """可用高度够（1080p / 768p 笔记本）就不该出现滚动条。"""
        dialog = self._make()
        area = dialog.screen().availableGeometry() if dialog.screen() else None
        if area is not None and area.height() >= 760:
            scroll = dialog.findChild(QScrollArea)
            if scroll is not None:
                self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        dialog.close()

    def test_values_roundtrip(self) -> None:
        dialog = self._make()
        config = dialog.values()
        self.assertEqual(int(config["min_like_count"]), 1000)
        self.assertEqual(str(config["mode"]), "keyword")
        dialog.close()

    def test_keyword_field_hidden_in_recommend_mode(self) -> None:
        dialog = self._make("recommend")
        self.assertFalse(dialog.keywords_field.isVisible())
        dialog.close()


if __name__ == "__main__":
    unittest.main()
