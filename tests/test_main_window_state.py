"""主窗口位置记忆的单元测试。

覆盖三条用户可见的行为：
1. 第一次启动（没有任何记录）→ 居中，不最大化；
2. 用户把窗口挪到哪，重启后就在哪（不许自动拉回主屏）；
3. 位置要真的写进 QSettings —— 退出走 os._exit(0)，不 sync 就白存。

用带无边框标志的 QMainWindow 模拟主窗口，不构造真的 MainWindow
（那要拖起数据库、浏览器服务，跑不起来也不该为测一个坐标去拖）。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication, QMainWindow

from dyops.ui_main import (
    _WIN_SETTINGS_APP,
    _WIN_SETTINGS_ORG,
    _center_window,
    _restore_window_state,
    _save_window_state,
)


class _FakeMainWindow(QMainWindow):
    """无边框 + 固定初始尺寸，模拟真正的主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.resize(1200, 800)
        self.show()
        QApplication.processEvents()


class MainWindowStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.settings = QSettings(_WIN_SETTINGS_ORG, _WIN_SETTINGS_APP)
        self._backup = {
            "window_geometry": self.settings.value("window_geometry"),
            "window_pos": self.settings.value("window_pos"),
        }
        self.settings.clear()
        self.settings.sync()
        self.window = _FakeMainWindow()

    def tearDown(self) -> None:
        self.window.close()
        self.settings.clear()
        for key, value in self._backup.items():
            if value is not None:
                self.settings.setValue(key, value)
        self.settings.sync()

    def test_first_launch_centers_window(self) -> None:
        expected = QApplication.primaryScreen().availableGeometry().center()
        _restore_window_state(self.window)
        center = self.window.frameGeometry().center()
        self.assertLessEqual(abs(center.x() - expected.x()), 2)
        self.assertLessEqual(abs(center.y() - expected.y()), 2)

    def test_first_launch_does_not_maximize(self) -> None:
        _restore_window_state(self.window)
        self.assertFalse(self.window.isMaximized())

    def test_saved_position_is_restored_exactly(self) -> None:
        self.window.move(300, 180)
        QApplication.processEvents()
        _save_window_state(self.window)

        self.window.move(0, 0)
        _restore_window_state(self.window)
        self.assertEqual((self.window.pos().x(), self.window.pos().y()), (300, 180))

    def test_offscreen_position_is_not_snapped_back(self) -> None:
        """用户自己挪到的位置一律保留——包括屏幕边缘以外，绝不自动拉回。"""
        self.window.move(4000, 2600)
        QApplication.processEvents()
        _save_window_state(self.window)

        self.window.move(0, 0)
        _restore_window_state(self.window)
        self.assertEqual((self.window.pos().x(), self.window.pos().y()), (4000, 2600))

    def test_save_writes_position_to_settings(self) -> None:
        self.window.move(640, 360)
        QApplication.processEvents()
        _save_window_state(self.window)

        self.assertIsNotNone(self.settings.value("window_geometry"))
        pos = self.settings.value("window_pos")
        self.assertEqual([int(pos[0]), int(pos[1])], [640, 360])

    def test_center_window_uses_primary_screen(self) -> None:
        _center_window(self.window)
        area = QApplication.primaryScreen().availableGeometry()
        center = self.window.frameGeometry().center()
        self.assertLessEqual(abs(center.x() - area.center().x()), 2)
        self.assertLessEqual(abs(center.y() - area.center().y()), 2)


if __name__ == "__main__":
    unittest.main()
