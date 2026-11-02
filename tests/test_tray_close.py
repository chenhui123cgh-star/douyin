"""关闭窗口 = 收进托盘的行为测试（off screen，不碰真实托盘）。

要求：点 ✕ 不退出、只隐藏，任务继续跑；只有托盘菜单「退出程序」才真的退出。
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtWidgets import QApplication

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig, find_edge_executable
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.security import CredentialStore
from dyops.ui import MainWindow


class FakeTray:
    """替身托盘：只记调用，不真的往系统托盘里塞图标。"""

    def __init__(self) -> None:
        self.messages = []
        self.menu = None
        self.visible = False

    def showMessage(self, title, message, icon=None, timeout=0):
        self.messages.append((title, message))

    def contextMenu(self):
        return self.menu

    def setContextMenu(self, menu):
        self.menu = menu

    def isVisible(self):
        return self.visible

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


@unittest.skipUnless(os.name == "nt", "Windows desktop tray test")
class TrayCloseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        load_chinese_ui_font(cls.app)

    def _build_window(self, temp_dir: str):
        edge_path = find_edge_executable()
        self.assertIsNotNone(edge_path)
        config = AppConfig(
            database_path=Path(temp_dir) / "tray.db",
            edge_executable=edge_path,
        )
        database = Database(config.database_path)
        database.initialize()
        return MainWindow(
            database=database,
            credentials=CredentialStore(),
            browser_service=EdgeBrowserService(config),
            edge_path=str(edge_path),
        )

    def test_close_hides_to_tray_and_keeps_running(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            window = self._build_window(temp_dir)
            tray = FakeTray()
            window._ensure_tray_icon = lambda: tray
            window.show()
            self.assertTrue(window.isVisible())

            self.assertFalse(window.close(), "点关闭不该真的关掉窗口")
            self.assertFalse(window.isVisible())
            self.assertEqual(len(tray.messages), 1)
            self.assertIn("托盘", tray.messages[0][1])
            # 菜单里有「显示主窗口」和「退出程序」两条路
            labels = [action.text() for action in tray.menu.actions() if not action.isSeparator()]
            self.assertEqual(labels, ["显示主窗口", "退出程序"])

            # 再关一次不再重复打扰
            window.show()
            window.close()
            self.assertEqual(len(tray.messages), 1)

            # 托盘菜单「显示主窗口」把窗口叫回来
            window._restore_from_tray(None)
            self.assertTrue(window.isVisible())

    def test_quit_from_tray_really_exits(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            window = self._build_window(temp_dir)
            tray = FakeTray()
            window._ensure_tray_icon = lambda: tray
            window._tray_icon = tray
            window.show()

            window._force_quit = True
            self.assertTrue(window.close(), "确认退出时应该真的关掉")
            self.assertFalse(tray.isVisible(), "退出后托盘图标要收掉")

    def test_without_tray_close_still_exits(self) -> None:
        """极少数环境没有系统托盘：这时关闭窗口还是老行为，不能把窗口藏掉却退不出去。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            window = self._build_window(temp_dir)
            window._ensure_tray_icon = lambda: None
            window.show()
            self.assertTrue(window.close())


if __name__ == "__main__":
    unittest.main()
