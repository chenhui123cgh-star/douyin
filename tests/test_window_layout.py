"""窗口归位（把跑出屏幕的验证/登录窗口搬回来）的单元测试。

只测纯计算 + 分支决策；真正的 SetWindowPos 调用用打桩替换，测试里不开窗口。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import window_layout


class GeometryTests(unittest.TestCase):
    def test_intersect_size_handles_no_overlap(self):
        self.assertEqual(window_layout.intersect_size((0, 0, 100, 100), (200, 200, 50, 50)), (0, 0))
        self.assertEqual(window_layout.intersect_size((-500, 0, 100, 100), (0, 0, 800, 600)), (0, 0))

    def test_intersect_size_partial(self):
        self.assertEqual(
            window_layout.intersect_size((700, 500, 400, 400), (0, 0, 1080, 700)), (380, 200)
        )

    def test_window_offscreen_is_not_reachable(self):
        virtual = (0, 0, 1920, 1080)
        # 整个窗口在屏幕右侧外面（副屏拔掉后的典型残留坐标）
        self.assertFalse(window_layout.is_reachable((3000, 100, 1200, 800), virtual))
        # 负坐标（窗口标题栏跑到屏幕上方外）
        self.assertFalse(window_layout.is_reachable((100, -900, 1200, 800), virtual))

    def test_minimized_window_is_not_reachable(self):
        self.assertFalse(window_layout.is_reachable((100, 100, 1200, 800), (0, 0, 1920, 1080), minimized=True))

    def test_window_inside_screen_is_reachable(self):
        self.assertTrue(window_layout.is_reachable((100, 100, 1200, 800), (0, 0, 1920, 1080)))

    def test_target_rect_always_inside_small_screen(self):
        left, top, width, height = window_layout.target_rect((1366, 768), width=1180, height=820)
        self.assertGreaterEqual(left, 0)
        self.assertGreaterEqual(top, 0)
        self.assertLessEqual(left + width, 1366)
        self.assertLessEqual(top + height, 768)

    def test_target_rect_keeps_requested_size_on_big_screen(self):
        self.assertEqual(window_layout.target_rect((1920, 1080), width=1180, height=820)[2:], (1180, 820))

    def test_visible_window_args_contain_position_and_size(self):
        args = window_layout.visible_window_args((1920, 1080))
        self.assertTrue(any(a.startswith("--window-position=") for a in args))
        self.assertTrue(any(a.startswith("--window-size=") for a in args))
        size = [a for a in args if a.startswith("--window-size=")][0].split("=")[1]
        width, height = (int(v) for v in size.split(","))
        self.assertLessEqual(width, 1920)
        self.assertLessEqual(height, 1080)


class FitRectTests(unittest.TestCase):
    """搬回窗口时不能改尺寸：Playwright 的 viewport 按窗口内区域算，改尺寸会重排页面。"""

    def test_keeps_original_size_when_only_position_is_bad(self):
        rect = window_layout.fit_rect((4200, 2600, 1456, 988), (1920, 1080), recenter=True)
        self.assertEqual(rect[2:], (1456, 988))
        self.assertGreaterEqual(rect[0], 0)
        self.assertGreaterEqual(rect[1], 0)
        self.assertLessEqual(rect[0] + rect[2], 1920)
        self.assertLessEqual(rect[1] + rect[3], 1080)

    def test_shrinks_only_when_bigger_than_screen(self):
        rect = window_layout.fit_rect((100, 100, 3000, 2000), (1920, 1080))
        self.assertLess(rect[2], 3000)
        self.assertLess(rect[3], 2000)
        self.assertLessEqual(rect[0] + rect[2], 1920)
        self.assertLessEqual(rect[1] + rect[3], 1080)

    def test_never_enlarges_small_window(self):
        rect = window_layout.fit_rect((100, 100, 200, 150), (1920, 1080))
        self.assertEqual(rect[2:], (200, 150))

    def test_offsets_negative_position_inside_without_recenter(self):
        rect = window_layout.fit_rect((-800, -600, 1200, 800), (1920, 1080))
        self.assertGreaterEqual(rect[0], 0)
        self.assertGreaterEqual(rect[1], 0)


class BringBackTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            "list": window_layout.list_browser_windows,
            "move": window_layout.move_window,
            "restore": window_layout.restore_window,
            "front": window_layout.bring_to_front,
            "screen": window_layout.primary_screen,
            "virtual": window_layout.virtual_screen,
            "settle": window_layout._settle_window,
            "user32": window_layout._user32,
        }
        self.moves = []
        self.restores = []
        self.fronts = []
        self.settled = {}
        window_layout.primary_screen = lambda: (1920, 1080)
        window_layout.virtual_screen = lambda: (0, 0, 1920, 1080)
        window_layout._user32 = lambda: None
        window_layout.move_window = lambda handle, rect, restore_first=True, foreground=True: (
            self.moves.append((handle, tuple(rect))) or True
        )
        window_layout.restore_window = lambda handle, foreground=True: (
            self.restores.append(handle) or True
        )
        window_layout.bring_to_front = lambda handle: (self.fronts.append(handle) or True)
        window_layout._settle_window = lambda _user32, handle: self.settled.get(
            handle, (100, 100, 1200, 800)
        )

    def tearDown(self):
        window_layout.list_browser_windows = self._saved["list"]
        window_layout.move_window = self._saved["move"]
        window_layout.restore_window = self._saved["restore"]
        window_layout.bring_to_front = self._saved["front"]
        window_layout.primary_screen = self._saved["screen"]
        window_layout.virtual_screen = self._saved["virtual"]
        window_layout._settle_window = self._saved["settle"]
        window_layout._user32 = self._saved["user32"]

    def test_offscreen_window_gets_moved_inside_keeping_size(self):
        window_layout.list_browser_windows = lambda keywords=None: [
            window_layout.WindowInfo(11, "抖音-记录美好生活", 4200, 2600, 1456, 988),
        ]
        handled = window_layout.bring_windows_back()
        self.assertEqual(handled, 1)
        self.assertEqual(len(self.moves), 1)
        _, rect = self.moves[0]
        self.assertEqual(rect[2:], (1456, 988))
        self.assertLessEqual(rect[0] + rect[2], 1920)
        self.assertLessEqual(rect[1] + rect[3], 1080)

    def test_healthy_window_is_only_brought_to_front(self):
        window_layout.list_browser_windows = lambda keywords=None: [
            window_layout.WindowInfo(13, "抖音-记录美好生活", 300, 200, 1200, 800),
        ]
        window_layout.bring_windows_back()
        self.assertEqual(self.fronts, [13])
        self.assertEqual(self.moves, [])

    def test_minimized_sentinel_window_is_restored_then_placed(self):
        """-32000 哨兵坐标不能直接 SetWindowPos：先还原，再按还原后的真实坐标摆。"""
        self.settled[14] = (4300, 2500, 1200, 800)  # 还原后仍在屏幕外
        window_layout.list_browser_windows = lambda keywords=None: [
            window_layout.WindowInfo(14, "抖音-记录美好生活", -32000, -32000, 160, 28, minimized=True),
        ]
        self.assertTrue(window_layout.is_minimized_placeholder((-32000, -32000, 160, 28)))
        window_layout.bring_windows_back()
        self.assertEqual(self.restores, [14])
        self.assertEqual(len(self.moves), 1)
        handle, rect = self.moves[0]
        self.assertEqual(handle, 14)
        self.assertLessEqual(rect[0] + rect[2], 1920)

    def test_minimized_window_restored_inside_is_not_moved(self):
        self.settled[15] = (200, 150, 1200, 800)
        window_layout.list_browser_windows = lambda keywords=None: [
            window_layout.WindowInfo(15, "抖音-记录美好生活", -32000, -32000, 160, 28, minimized=True),
        ]
        window_layout.bring_windows_back()
        self.assertEqual(self.restores, [15])
        self.assertEqual(self.moves, [])
        self.assertEqual(self.fronts, [15])

    def test_maximized_window_is_not_resized(self):
        window_layout.list_browser_windows = lambda keywords=None: [
            window_layout.WindowInfo(16, "抖音-记录美好生活", -8, -8, 1936, 1048, maximized=True),
        ]
        window_layout.bring_windows_back()
        self.assertEqual(self.fronts, [16])
        self.assertEqual(self.moves, [])

    def test_no_window_returns_zero(self):
        window_layout.list_browser_windows = lambda keywords=None: []
        self.assertEqual(window_layout.bring_windows_back(), 0)
        self.assertEqual(self.moves, [])


class FocusWindowTests(unittest.TestCase):
    """focus_verification_window 会持续重试；这里只验证它不抛、返回值正确。"""

    def setUp(self):
        self._saved = {
            "list": window_layout.list_browser_windows,
            "move": window_layout.move_window,
            "front": window_layout.bring_to_front,
            "screen": window_layout.primary_screen,
            "virtual": window_layout.virtual_screen,
            "user32": window_layout._user32,
        }
        window_layout.primary_screen = lambda: (1920, 1080)
        window_layout.virtual_screen = lambda: (0, 0, 1920, 1080)
        window_layout._user32 = lambda: None
        window_layout.move_window = lambda *args, **kwargs: True
        window_layout.bring_to_front = lambda handle: True

    def tearDown(self):
        window_layout.list_browser_windows = self._saved["list"]
        window_layout.move_window = self._saved["move"]
        window_layout.bring_to_front = self._saved["front"]
        window_layout.primary_screen = self._saved["screen"]
        window_layout.virtual_screen = self._saved["virtual"]
        window_layout._user32 = self._saved["user32"]

    def test_returns_false_without_windows_and_does_not_raise(self):
        window_layout.list_browser_windows = lambda keywords=None: []
        self.assertFalse(window_layout.focus_verification_window(wait_seconds=0.05))

    def test_returns_true_when_window_found(self):
        window_layout.list_browser_windows = lambda keywords=None: [
            window_layout.WindowInfo(21, "抖音-记录美好生活", 100, 100, 1200, 800),
        ]
        self.assertTrue(window_layout.focus_verification_window(wait_seconds=0.05))

    def test_swallows_enumeration_errors(self):
        def boom(keywords=None):
            raise RuntimeError("EnumWindows failed")

        window_layout.list_browser_windows = boom
        self.assertFalse(window_layout.focus_verification_window(wait_seconds=0.05))


if __name__ == "__main__":
    unittest.main()
