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

    def test_missing_image_deps_degrades_without_raising(self) -> None:
        page = FakePage([FakeFrame("请拖动滑块完成验证")])
        with patch.object(auto_verify, "_IMAGE_DEPS_AVAILABLE", False):
            outcome = solve_captcha(page)
        self.assertFalse(outcome.solved)
        self.assertIn("numpy", outcome.reason)
        self.assertEqual(outcome.attempts, 1)

    def test_captcha_detected_by_url_with_visible_widget(self) -> None:
        page = FakePage(
            [FakeFrame("", url="https://verify.douyin.com/captcha/index", elements=1)]
        )
        with patch.object(auto_verify, "_IMAGE_DEPS_AVAILABLE", False):
            outcome = solve_captcha(page)
        self.assertFalse(outcome.solved)
        self.assertIn("numpy", outcome.reason)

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
            "不是拼图滑块" in outcome.reason or "numpy" in outcome.reason,
            outcome.reason,
        )
        self.assertTrue(
            any("不是拼图滑块" in line or "numpy" in line for line in logs)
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
        # 缺口中心 220，滑块中心相对背景左边缘 20 → 需要拖动 200
        self.assertAlmostEqual(gap, 200.0, delta=3.0)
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
        # 缺口中心 420*0.5=210，滑块中心 10 → 需要拖动 200
        self.assertAlmostEqual(gap, 200.0, delta=4.0)

    def test_white_padded_piece_still_locates_gap(self) -> None:
        """真实滑块截图是白底（透明被合成成白色），白底不能主导匹配。

        旧实现直接用整张白底截图当模板，结果老往亮区/平滑区跑；
        实测真实页面 6 次只过 2 次，多数是「原地自匹配」。
        """
        rng = np.random.RandomState(11)
        core = rng.randint(0, 255, (30, 30)).astype(np.float32)
        bg = np.full((150, 320), 245, np.float32)
        bg[60:90, 200:230] = core
        piece = np.full((40, 40), 255, np.float32)
        piece[5:35, 5:35] = core

        bg_element = FakeElement(self._png(bg), {"x": 0, "y": 0, "width": 320, "height": 150})
        handle_element = FakeElement(
            self._png(piece), {"x": 0, "y": 110, "width": 40, "height": 40}
        )
        gap = auto_verify._locate_gap_x(None, bg_element, handle_element, None)
        self.assertIsNotNone(gap)
        # 缺口中心 215，滑块中心 20 → 需要拖动 195
        self.assertAlmostEqual(gap, 195.0, delta=4.0)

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
