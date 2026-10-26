from __future__ import annotations

import os
from pathlib import Path
import io
import random
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import auto_verify
from dyops.auto_verify import AutoVerifyOutcome, _human_track, solve_captcha
from dyops.database import Database

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None


class FakeLocator:
    def __init__(self, text: str = "", count: int = 0) -> None:
        self._text = text
        self._count = count

    @property
    def first(self) -> "FakeLocator":
        return self

    def count(self) -> int:
        return self._count

    def is_visible(self) -> bool:
        return self._count > 0

    def inner_text(self, timeout: int = 0) -> str:
        return self._text


class FakeFrame:
    def __init__(self, text: str = "", url: str = "https://www.douyin.com/", elements: int = 0) -> None:
        self.url = url
        self._text = text
        self._elements = elements

    def locator(self, selector: str) -> FakeLocator:
        # 验证文本查询走 body；其它选择器按 elements 模拟"找不到组件"
        if selector == "body":
            return FakeLocator(self._text)
        return FakeLocator("", count=self._elements)


class FakePage:
    def __init__(self, frames) -> None:
        self.frames = frames


class SettingsDatabaseTests(unittest.TestCase):
    def test_setting_round_trip_and_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "settings.db")
            database.initialize()
            self.assertEqual(database.get_setting("auto_solve_captcha", "0"), "0")
            database.set_setting("auto_solve_captcha", "1")
            self.assertEqual(database.get_setting("auto_solve_captcha", "0"), "1")
            database.set_setting("auto_solve_captcha", "0")
            self.assertEqual(database.get_setting("auto_solve_captcha", "0"), "0")

    def test_unknown_setting_falls_back_to_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "settings.db")
            database.initialize()
            self.assertEqual(database.get_setting("missing_key", "fallback"), "fallback")


class AutoVerifySolverTests(unittest.TestCase):
    def test_no_captcha_frame_reports_solved(self) -> None:
        outcome = solve_captcha(FakePage([]), on_log=None)
        self.assertIsInstance(outcome, AutoVerifyOutcome)
        self.assertTrue(outcome.solved)

    def test_missing_image_deps_degrades_without_raising(self) -> None:
        page = FakePage([FakeFrame("请拖动滑块完成验证")])
        with patch.object(auto_verify, "_IMAGE_DEPS_AVAILABLE", False):
            outcome = solve_captcha(page)
        self.assertFalse(outcome.solved)
        self.assertIn("numpy", outcome.reason)
        self.assertEqual(outcome.attempts, 1)

    def test_captcha_detected_by_url(self) -> None:
        page = FakePage([FakeFrame("", url="https://verify.douyin.com/captcha/index")])
        with patch.object(auto_verify, "_IMAGE_DEPS_AVAILABLE", False):
            outcome = solve_captcha(page)
        self.assertFalse(outcome.solved)
        self.assertIn("numpy", outcome.reason)

    def test_unrecognized_verification_degrades_to_manual(self) -> None:
        """有验证文本但找不到滑块组件（点选/短信等）时，不尝试拖动，交由人工处理。"""
        page = FakePage([FakeFrame("请完成安全验证")])
        logs = []
        outcome = solve_captcha(page, on_log=logs.append)
        self.assertFalse(outcome.solved)
        self.assertTrue(
            "未识别到" in outcome.reason or "numpy" in outcome.reason,
            outcome.reason,
        )
        self.assertTrue(any("未识别到" in line or "numpy" in line for line in logs))


@unittest.skipIf(np is None, "numpy 未安装，跳过缺口定位算法测试")
class GapMatchingTests(unittest.TestCase):
    """缺口定位算法：合成图验证定位精度与耗时。"""

    def _make_case(self, bg_h=150, bg_w=320, piece_h=40, piece_w=40, gap=200, noise=0, seed=7):
        rng = np.random.RandomState(seed)
        bg = np.full((bg_h, bg_w), 245, np.float32)
        piece = rng.randint(0, 255, (piece_h, piece_w)).astype(np.float32)
        bg[60 : 60 + piece_h, gap : gap + piece_w] = piece
        if noise:
            bg = np.clip(bg + rng.randint(-noise, noise + 1, bg.shape), 0, 255).astype(np.float32)
        return bg, piece

    def test_matches_known_gap_on_plain_background(self) -> None:
        bg, piece = self._make_case(gap=200)
        center, score = auto_verify._match_coarse_fine(bg, piece)
        self.assertAlmostEqual(center, 220.0, delta=2.0)
        self.assertGreater(score, 0.9)

    def test_matches_known_gap_with_noise(self) -> None:
        bg, piece = self._make_case(gap=120, noise=20)
        center, _score = auto_verify._match_coarse_fine(bg, piece)
        self.assertAlmostEqual(center, 140.0, delta=3.0)

    def test_matches_on_wide_background_and_larger_piece(self) -> None:
        bg, piece = self._make_case(bg_h=200, bg_w=560, piece_h=50, piece_w=50, gap=400)
        center, _score = auto_verify._match_coarse_fine(bg, piece)
        self.assertAlmostEqual(center, 425.0, delta=3.0)

    def test_small_image_falls_back_to_full_search(self) -> None:
        bg, piece = self._make_case(bg_h=90, bg_w=140, piece_h=20, piece_w=20, gap=80)
        center, _score = auto_verify._match_coarse_fine(bg, piece)
        self.assertAlmostEqual(center, 90.0, delta=3.0)

    def test_match_is_fast_enough(self) -> None:
        bg, piece = self._make_case(bg_h=200, bg_w=480, gap=350)
        started = time.monotonic()
        auto_verify._match_coarse_fine(bg, piece)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0, "单次缺口匹配应在 1 秒内完成")


class FakeElement:
    """模拟 Playwright 元素：可截图、可读 bounding_box、可执行 JS。"""

    def __init__(self, png_bytes: bytes, box) -> None:
        self._png = png_bytes
        self._box = box
        self.visibility = ""

    def bounding_box(self):
        return self._box

    def screenshot(self) -> bytes:
        return self._png

    def evaluate(self, _script, *args):
        # 简化：忽略可见性切换，直接返回 None
        return None


@unittest.skipIf(np is None, "numpy 未安装，跳过截图解码链路测试")
class ScreenshotPipelineTests(unittest.TestCase):
    """完整链路：PNG 截图 → 灰度解码 → 缺口定位。"""

    def _png(self, array) -> bytes:
        from PIL import Image as PILImage

        image = PILImage.fromarray(array.astype("uint8"), mode="L")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_full_pipeline_locates_gap(self) -> None:
        rng = np.random.RandomState(3)
        bg = np.full((150, 320), 245, np.float32)
        piece = rng.randint(0, 255, (40, 40)).astype(np.float32)
        bg[60:100, 200:240] = piece

        bg_element = FakeElement(self._png(bg), {"x": 0, "y": 0, "width": 320, "height": 150})
        handle_element = FakeElement(
            self._png(piece), {"x": 0, "y": 110, "width": 40, "height": 40}
        )
        logs = []
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, logs.append)
        self.assertIsNotNone(gap)
        self.assertAlmostEqual(gap, 220.0, delta=3.0)
        self.assertTrue(any("置信度" in line for line in logs))

    def test_scale_applied_when_dom_width_differs(self) -> None:
        """截图是设备像素、DOM 是 CSS 像素时，需按比例换算。"""
        rng = np.random.RandomState(5)
        bg = np.full((150, 640), 245, np.float32)
        piece = rng.randint(0, 255, (40, 40)).astype(np.float32)
        bg[60:100, 400:440] = piece

        # DOM 宽度 320，截图宽 640 → scale=0.5，缺口 420 * 0.5 = 210
        bg_element = FakeElement(self._png(bg), {"x": 0, "y": 0, "width": 320, "height": 75})
        handle_element = FakeElement(
            self._png(piece), {"x": 0, "y": 55, "width": 20, "height": 20}
        )
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, None)
        self.assertIsNotNone(gap)
        self.assertAlmostEqual(gap, 210.0, delta=4.0)

    def test_broken_png_returns_none_instead_of_raising(self) -> None:
        bg_element = FakeElement(b"not-a-png", {"x": 0, "y": 0, "width": 320, "height": 150})
        handle_element = FakeElement(b"not-a-png", {"x": 0, "y": 0, "width": 40, "height": 40})
        self.assertIsNone(auto_verify._locate_gap_x(None, bg_element, handle_element, None))


class HeartbeatTests(unittest.TestCase):
    def test_wait_emits_periodic_logs_so_ui_looks_alive(self) -> None:
        logs = []
        stopped = auto_verify._wait_with_ticks(
            2.2, None, logs.append, "自动验证：等待验证结果，"
        )
        self.assertFalse(stopped)
        self.assertGreaterEqual(len(logs), 2, "等待期间应持续输出心跳日志")
        self.assertTrue(all("剩余约" in line for line in logs))

    def test_wait_returns_fast_when_stopped(self) -> None:
        import threading

        event = threading.Event()
        threading.Timer(0.15, event.set).start()
        started = time.monotonic()
        stopped = auto_verify._wait_with_ticks(10.0, event, None, "")
        self.assertTrue(stopped)
        self.assertLess(time.monotonic() - started, 1.5)


class StopResponsivenessTests(unittest.TestCase):
    def test_stop_event_aborts_before_any_attempt(self) -> None:
        import threading

        event = threading.Event()
        event.set()
        page = FakePage([FakeFrame("请拖动滑块完成验证")])
        started = time.monotonic()
        outcome = solve_captcha(page, stop_event=event)
        elapsed = time.monotonic() - started
        self.assertFalse(outcome.solved)
        self.assertIn("停止", outcome.reason)
        self.assertLess(elapsed, 0.5, "停止后应立即返回，不应等待重试")

    def test_pause_is_interruptible(self) -> None:
        import threading

        event = threading.Event()
        threading.Timer(0.15, event.set).start()
        started = time.monotonic()
        stopped = auto_verify._pause(5.0, event)
        elapsed = time.monotonic() - started
        self.assertTrue(stopped)
        self.assertLess(elapsed, 1.5, "可中断等待应在停止后很快返回")


class InterruptibleWaitTests(unittest.TestCase):
    """评论采集里的长等待必须能被打断，否则点停止要等好几秒。"""

    class _FakePage:
        def __init__(self, on_wait=None):
            self.waits = []
            self._on_wait = on_wait

        def wait_for_timeout(self, ms: int) -> None:
            self.waits.append(ms)
            if self._on_wait:
                self._on_wait(len(self.waits))

    def test_does_not_wait_at_all_when_already_stopped(self) -> None:
        import threading

        from dyops.browser import BrowserTaskCancelled, _wait_interruptible

        event = threading.Event()
        event.set()
        page = self._FakePage()
        with self.assertRaises(BrowserTaskCancelled):
            _wait_interruptible(page, event, 2500)
        self.assertEqual(page.waits, [], "已停止时不应再等待")

    def test_long_wait_is_split_into_chunks(self) -> None:
        import threading

        from dyops.browser import _wait_interruptible

        page = self._FakePage()
        _wait_interruptible(page, threading.Event(), 2500, chunk_ms=200)
        self.assertEqual(sum(page.waits), 2500, "总等待时长不应改变")
        self.assertTrue(all(ms <= 200 for ms in page.waits), "必须切成小段")
        self.assertGreaterEqual(len(page.waits), 12)

    def test_stop_mid_wait_returns_within_one_chunk(self) -> None:
        import threading

        from dyops.browser import BrowserTaskCancelled, _wait_interruptible

        event = threading.Event()
        page = self._FakePage(on_wait=lambda count: event.set() if count == 3 else None)
        with self.assertRaises(BrowserTaskCancelled):
            _wait_interruptible(page, event, 2500, chunk_ms=200)
        self.assertEqual(page.waits, [200, 200, 200], "停止后最多再等一个分段")


class HumanTrackTests(unittest.TestCase):
    def test_track_stays_near_target_and_is_smooth(self) -> None:
        rng = random.Random(20261026)
        start, end = 100.0, 340.0
        points = _human_track(start, end, rng=rng)
        self.assertGreaterEqual(len(points), 40)
        self.assertLessEqual(len(points), 70)
        xs = [point[0] for point in points]
        # 轨迹整体单调向右推进（允许极小的抖动回退）
        for previous, current in zip(xs, xs[1:]):
            self.assertGreater(current, previous - 3.0)
        self.assertLess(abs(points[-1][0] - end), 8.0)
        for _x, y in points:
            self.assertLess(abs(y), 4.0)


if __name__ == "__main__":
    unittest.main()
