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

class FakeLocator:
    def __init__(self, text: str = "", count: int = 0, box=None) -> None:
        self._text = text
        self._count = count
        self._box = box or {"x": 0, "y": 0, "width": 320, "height": 200}

    @property
    def first(self) -> "FakeLocator":
        return self

    def count(self) -> int:
        return self._count

    def is_visible(self) -> bool:
        return self._count > 0

    def inner_text(self, timeout: int = 0) -> str:
        return self._text

    def bounding_box(self):
        return dict(self._box) if self._count > 0 else None

    def nth(self, index: int) -> "FakeLocator":
        return self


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
    def test_no_captcha_frame_reports_not_solved(self) -> None:
        """页面上没有验证码就如实返回 False。

        曾经这里返回 solved=True：上层只要误判成验证码，就会被告知「已自动通过」
        而跳过人工，验证码还在、任务继续往下跑。
        """
        outcome = solve_captcha(FakePage([]), on_log=None)
        self.assertIsInstance(outcome, AutoVerifyOutcome)
        self.assertFalse(outcome.solved)
        self.assertIn("未检测到", outcome.reason)

    def test_missing_detector_degrades_without_raising(self) -> None:
        page = FakePage([FakeFrame("请拖动滑块完成验证")])
        with patch.object(auto_verify, "_slide_detector", return_value=None):
            outcome = solve_captcha(page)
        self.assertFalse(outcome.solved)
        self.assertIn("ddddocr", outcome.reason)
        self.assertEqual(outcome.attempts, 1)

    def test_captcha_detected_by_url_with_visible_widget(self) -> None:
        page = FakePage(
            [FakeFrame("", url="https://verify.douyin.com/captcha/index", elements=1)]
        )
        with patch.object(auto_verify, "_slide_detector", return_value=None):
            outcome = solve_captcha(page)
        self.assertFalse(outcome.solved)
        self.assertIn("ddddocr", outcome.reason)

    def test_empty_verify_iframe_is_not_a_captcha(self) -> None:
        """抖音正常页面常驻一个地址带 verify、内部为空的 iframe。

        2026-10-29 实测：首页/精选/搜索 3 个正常页面全被旧逻辑误判成验证码页。
        """
        page = FakePage(
            [
                FakeFrame(
                    "",
                    url="https://lf-rc1.yhgfb-cn-static.com/obj/rc-verifycenter/rmc-nocaptcha/1.0.0.52/index.html",
                )
            ]
        )
        self.assertIsNone(auto_verify._locate_verify_frame(page))

    def test_unrecognized_verification_degrades_to_manual(self) -> None:
        """有验证文本但找不到滑块组件（点选/短信等）时，不尝试拖动，交由人工处理。"""
        page = FakePage([FakeFrame("请完成安全验证")])
        logs = []
        outcome = solve_captcha(page, on_log=logs.append)
        self.assertFalse(outcome.solved)
        self.assertTrue(
            "不是拼图滑块" in outcome.reason or "ddddocr" in outcome.reason,
            outcome.reason,
        )
        self.assertTrue(
            any("不是拼图滑块" in line or "ddddocr" in line for line in logs)
        )


class VerifyPersistenceTests(unittest.TestCase):
    """「验证码消失」必须连续确认，不能查一次就当成通过。"""

    def test_flickering_captcha_is_not_solved(self) -> None:
        class FlakyPage:
            def __init__(self, presence):
                self._presence = list(presence)
                self._index = 0

            @property
            def frames(self):
                value = self._presence[min(self._index, len(self._presence) - 1)]
                self._index += 1
                return [FakeFrame("请完成安全验证")] if value else []

        # 第一次查不到、随后又弹回来：抖音失败时会先关浮层再弹新图
        page = FlakyPage([False, True, False])
        self.assertFalse(auto_verify._gone_persistently(page, None, checks=3, gap=0))

        always_gone = FlakyPage([False, False, False, False])
        self.assertTrue(auto_verify._gone_persistently(always_gone, None, checks=3, gap=0))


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


class _FakeDetector:
    """替身 ddddocr：返回固定匹配框，或按需抛异常。"""

    def __init__(self, box=None, error=None):
        self._box = box
        self._error = error
        self.calls = []

    def slide_match(self, target, background, simple_target=True):
        self.calls.append((len(target), len(background), simple_target))
        if self._error is not None:
            raise self._error
        if self._box is None:
            return {}
        return {"target": list(self._box), "target_x": self._box[0], "target_y": self._box[1]}


def _png(width, height, color=200):
    from PIL import Image as PILImage

    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height), (color, color, color)).save(buffer, format="PNG")
    return buffer.getvalue()


class DdddocrGapTests(unittest.TestCase):
    """缺口定位改为 ddddocr：只验「框 → 拖动距离」的换算与降级，不测模型精度。"""

    def setUp(self) -> None:
        self._saved = auto_verify._SLIDE_DETECTOR
        self._saved_error = auto_verify._SLIDE_DETECTOR_ERROR

    def tearDown(self) -> None:
        auto_verify._SLIDE_DETECTOR = self._saved
        auto_verify._SLIDE_DETECTOR_ERROR = self._saved_error

    def _elements(self, shot_w=320, shot_h=150, bg_w=320, handle_x=0, handle_w=40):
        bg_element = FakeElement(
            _png(shot_w, shot_h), {"x": 0, "y": 0, "width": bg_w, "height": shot_h}
        )
        handle_element = FakeElement(
            _png(handle_w, handle_w),
            {"x": handle_x, "y": 110, "width": handle_w, "height": handle_w},
        )
        return bg_element, handle_element

    def test_distance_uses_box_center_and_offset(self) -> None:
        auto_verify._SLIDE_DETECTOR = _FakeDetector(box=[200, 60, 240, 100])
        bg_element, handle_element = self._elements()
        logs = []
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, logs.append)
        self.assertIsNotNone(gap)
        # 框中心 220，滑块中心相对背景左边缘 20 → 需拖动 200
        self.assertAlmostEqual(gap, 200.0, delta=0.5)
        self.assertTrue(any("ddddocr" in line for line in logs), logs)

    def test_scale_applied_when_screenshot_wider_than_dom(self) -> None:
        auto_verify._SLIDE_DETECTOR = _FakeDetector(box=[400, 60, 440, 100])
        bg_element, handle_element = self._elements(
            shot_w=640, shot_h=150, bg_w=320, handle_w=20
        )
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, None)
        self.assertIsNotNone(gap)
        # 框中心 420 × 0.5 = 210，滑块中心 10 → 200
        self.assertAlmostEqual(gap, 200.0, delta=0.5)

    def test_missing_detector_returns_none_with_hint(self) -> None:
        auto_verify._SLIDE_DETECTOR = None
        auto_verify._SLIDE_DETECTOR_ERROR = "No module named 'ddddocr'"
        with patch.object(auto_verify, "_slide_detector", return_value=None):
            bg_element, handle_element = self._elements()
            logs = []
            gap = auto_verify._locate_gap_x(None, bg_element, handle_element, logs.append)
        self.assertIsNone(gap)
        self.assertTrue(any("ddddocr" in line for line in logs), logs)

    def test_detector_error_is_swallowed(self) -> None:
        auto_verify._SLIDE_DETECTOR = _FakeDetector(error=RuntimeError("onnx boom"))
        bg_element, handle_element = self._elements()
        logs = []
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, logs.append)
        self.assertIsNone(gap)
        self.assertTrue(any("onnx boom" in line for line in logs), logs)

    def test_empty_result_returns_none(self) -> None:
        auto_verify._SLIDE_DETECTOR = _FakeDetector(box=None)
        bg_element, handle_element = self._elements()
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, None)
        self.assertIsNone(gap)

    def test_blank_piece_is_not_ready(self) -> None:
        """纯白拼图块（实测 279 字节）要判成「没就绪」，不能拿它去拖。"""
        from PIL import Image as PILImage
        from PIL import ImageDraw

        blank = FakeElement(_png(40, 40, 255), {"x": 0, "y": 0, "width": 40, "height": 40})
        self.assertFalse(auto_verify._piece_ready(blank))

        drawn = PILImage.new("RGB", (40, 40), (255, 255, 255))
        ImageDraw.Draw(drawn).ellipse((6, 6, 34, 34), fill=(10, 10, 10))
        buffer = io.BytesIO()
        drawn.save(buffer, format="PNG")
        filled = FakeElement(buffer.getvalue(), {"x": 0, "y": 0, "width": 40, "height": 40})
        self.assertTrue(auto_verify._piece_ready(filled))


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


class _Box:
    """一个可见元素的替身：只提供 bounding_box / is_visible / locator。"""

    def __init__(self, box=None, visible=True, children=None) -> None:
        self._box = box
        self._visible = visible
        self._children = children or []

    @property
    def first(self):
        return self

    def count(self) -> int:
        return 1 if self._box else 0

    def nth(self, index: int):
        return self

    def is_visible(self) -> bool:
        return self._visible

    def bounding_box(self):
        return dict(self._box) if self._box else None

    def locator(self, selector: str):
        return _Boxes(self._children)


class _Boxes:
    def __init__(self, nodes) -> None:
        self._nodes = list(nodes)

    @property
    def first(self):
        return self._nodes[0] if self._nodes else _Box(None)

    def count(self) -> int:
        return len(self._nodes)

    def nth(self, index: int):
        return self._nodes[index] if index < len(self._nodes) else _Box(None)


class _StubFrame:
    """按选择器返回不同元素，用来模拟「滑块题」和「点选题」两种 DOM。"""

    def __init__(self, mapping) -> None:
        self._mapping = mapping

    def locator(self, selector: str):
        value = self._mapping.get(selector)
        if value is None:
            return _Boxes([])
        if isinstance(value, _Boxes):
            return value
        return _Boxes([value])


class SliderGeometryTests(unittest.TestCase):
    """滑块题和点选题必须分得开。

    抖音用的是字节 RMC（rmc-nocaptcha）统一验证组件，题型除了拼图滑块，
    还有文字点选、旋转、拖拽图片。旧实现拿裸 `button` 当滑块候选，
    遇到点选题会把底部「刷新/确认」按钮当滑块，对着它连拖 3 次：
    拖不动，还把验证失败次数刷高、把风控等级抬上去。
    """

    def _frame(self, nodes, bg):
        mapping = {selector: _Boxes([bg]) for selector in auto_verify.BG_SELECTORS}
        mapping["#vc_captcha_box"] = _Box(nodes and {"x": 0, "y": 0, "width": 400, "height": 400})
        mapping["#vc_captcha_box .dragger-item"] = nodes.get("dragger")
        mapping["#vc_captcha_box [class*='dragger']"] = nodes.get("dragger")
        frame = _StubFrame(mapping)
        # 容器内候选元素（轨道/小块）挂在容器自身
        mapping["#vc_captcha_box"] = _Box(
            {"x": 0, "y": 0, "width": 400, "height": 400},
            children=nodes.get("children", []),
        )
        return frame

    def test_slider_with_track_is_recognised(self) -> None:
        bg = _Box({"x": 0, "y": 0, "width": 400, "height": 300})
        handle = _Box({"x": 0, "y": 322, "width": 40, "height": 40})
        track = _Box({"x": 0, "y": 320, "width": 400, "height": 48})
        frame = self._frame({"dragger": _Boxes([handle]), "children": [track]}, bg)
        parts = auto_verify._find_slider_parts(frame)
        self.assertIsNotNone(parts)

    def test_click_captcha_with_bottom_button_is_not_a_slider(self) -> None:
        """点选题：图片下方有个尺寸很像滑块的「确认」按钮，但没有轨道。"""
        bg = _Box({"x": 0, "y": 0, "width": 400, "height": 300})
        button = _Box({"x": 180, "y": 312, "width": 44, "height": 44})
        frame = self._frame({"children": [button]}, bg)
        self.assertIsNone(auto_verify._find_slider_parts(frame))

    def test_rotate_captcha_is_not_a_slider(self) -> None:
        """旋转题：只有一张图和「顺时针/逆时针」按钮，都在图内，没有轨道。"""
        bg = _Box({"x": 0, "y": 0, "width": 300, "height": 300})
        inner = _Box({"x": 120, "y": 130, "width": 48, "height": 48})
        frame = self._frame({"dragger": _Boxes([inner]), "children": [inner]}, bg)
        self.assertIsNone(auto_verify._find_slider_parts(frame))

    def test_handle_far_above_track_is_rejected(self) -> None:
        """强选择器命中了图片中间的元素：几何校验必须拒掉。"""
        bg = _Box({"x": 0, "y": 0, "width": 400, "height": 300})
        wrong = _Box({"x": 100, "y": 60, "width": 40, "height": 40})
        track = _Box({"x": 0, "y": 320, "width": 400, "height": 48})
        frame = self._frame({"dragger": _Boxes([wrong]), "children": [track]}, bg)
        self.assertIsNone(auto_verify._find_slider_parts(frame))

    def test_track_found_below_background(self) -> None:
        bg = _Box({"x": 20, "y": 10, "width": 360, "height": 240})
        track = _Box({"x": 20, "y": 258, "width": 360, "height": 46})
        container = _Box(
            {"x": 0, "y": 0, "width": 400, "height": 400}, children=[track]
        )
        self.assertIsNotNone(
            auto_verify._find_track_box(_StubFrame({}), container, bg.bounding_box())
        )


if __name__ == "__main__":
    unittest.main()
