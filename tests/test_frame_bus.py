"""实况大屏的浏览器画面：抓帧节流、帧总线、页面贴图。"""
from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from dyops import frame_bus
from dyops.frame_bus import FRAME_BUS
from dyops.log_bus import LOG_BUS
from dyops.ui_dashboard import DashboardPage


def _jpeg_bytes(width: int = 64, height: int = 40) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(0x3366CC)
    # QByteArray 必须留在这个作用域里：QBuffer 只持有指针，临时对象被回收会直接崩。
    storage = QByteArray()
    buffer = QBuffer(storage)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPEG")
    buffer.close()
    return bytes(storage)


class _FakePage:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.calls = 0

    def screenshot(self, **kwargs):
        self.calls += 1
        return self.payload


class _BrokenPage:
    def screenshot(self, **kwargs):
        raise RuntimeError("页面已关闭")


class FrameCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        FRAME_BUS.clear()
        frame_bus.reset_throttle()
        frame_bus.set_enabled(True)

    def tearDown(self) -> None:
        frame_bus.set_enabled(True)

    def test_capture_publishes_and_throttles(self) -> None:
        payload = _jpeg_bytes()
        page = _FakePage(payload)
        self.assertTrue(frame_bus.capture("video", page, min_interval=60))
        self.assertEqual(FRAME_BUS.latest("video"), payload)
        # 同一个来源在间隔内再抓一次要被节流掉
        self.assertFalse(frame_bus.capture("video", page, min_interval=60))
        self.assertEqual(page.calls, 1)
        # 换个来源不受影响
        self.assertTrue(frame_bus.capture("live", page, min_interval=60))
        self.assertEqual(page.calls, 2)

    def test_capture_swallows_page_errors(self) -> None:
        self.assertFalse(frame_bus.capture("video", _BrokenPage(), min_interval=0))
        self.assertIsNone(FRAME_BUS.latest("video"))

    def test_disabled_does_not_capture(self) -> None:
        frame_bus.set_enabled(False)
        page = _FakePage(_jpeg_bytes())
        self.assertFalse(frame_bus.capture("video", page, min_interval=0))
        self.assertEqual(page.calls, 0)


class DashboardFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from dyops.ui_dashboard import _save_dismissed, _save_show_frames, _save_scope

        # 画面开关 / 看当前看全部 / 删过的任务都是持久化偏好，测试里先归位
        _save_show_frames(True)
        _save_scope("current")
        _save_dismissed(set())
        FRAME_BUS.clear()
        LOG_BUS.clear_all()
        frame_bus.reset_throttle()
        self.page = DashboardPage()
        self.page.bind_sources([("video", "视频采集")])
        self.page.show()
        self.app.processEvents()

    def tearDown(self) -> None:
        from dyops.ui_dashboard import _save_dismissed, _save_show_frames

        self.page.close()
        self.page.deleteLater()
        FRAME_BUS.clear()
        LOG_BUS.clear_all()
        _save_show_frames(True)
        _save_dismissed(set())

    def _settle(self, ms: int = 400) -> None:
        """等后台解码跑完再断言（解码已经挪到线程池）。"""
        QTest.qWait(ms)
        self.app.processEvents()

    def test_selected_task_shows_frame(self) -> None:
        self.page.set_task_running("video", True)
        self.page.select_task("video")
        self.page._refresh_canvas()
        self.assertEqual(self.page._preview_key, "video")
        self.assertTrue(self.page._preview.pixmap().isNull(), "还没帧的时候应该是占位文案")

        FRAME_BUS.publish("video", _jpeg_bytes())
        self.page._flush_frames()
        self._settle()
        pixmap = self.page._preview.pixmap()
        self.assertFalse(pixmap.isNull(), "收到帧之后要贴上画面")
        self.assertGreater(pixmap.width(), 0)

    def test_preview_only_follows_the_selected_task(self) -> None:
        self.page.bind_sources([("live", "直播截流")])
        self.page.set_task_running("video", True)
        self.page.set_task_running("live", True)
        self.page.select_task("video")
        self.page._refresh_canvas()
        self.assertEqual(self.page._preview_key, "video", "画面只跟选中的任务走，不铺多格")

        FRAME_BUS.publish("live", _jpeg_bytes(80, 50))
        self.page._flush_frames()
        self.assertEqual(self.page._preview_key, "video", "别的任务推帧不改当前画面")

        self.page.select_task("live")
        self.page._refresh_canvas()
        self.assertEqual(self.page._preview_key, "live", "点了另一个任务，画面切过去")

    def test_clicking_card_log_bubble_switches_preview(self) -> None:
        self.page.bind_sources([("live", "直播截流")])
        self.page.set_task_running("video", True)
        self.page.set_task_running("live", True)
        self.page.select_task("video")
        self.assertEqual(self.page._preview_key, "video")
        # 点卡里的日志气泡（不是卡片空白处）也要能切过去
        QTest.mouseClick(self.page._cards["live"]._terminal, Qt.MouseButton.LeftButton)
        self.assertEqual(self.page._current, "live")
        self.assertEqual(self.page._preview_key, "live")

    def test_finished_task_clears_its_frame(self) -> None:
        self.page.set_task_running("video", True)
        FRAME_BUS.publish("video", _jpeg_bytes())
        self.page._flush_frames()
        self._settle()
        self.assertFalse(self.page._preview.pixmap().isNull())

        self.page.set_task_running("video", False)
        self.assertTrue(self.page._preview.pixmap().isNull(), "任务结束就不要再显示画面")
        self.assertIn("任务已结束", self.page._preview.text())

    def test_dismissed_task_stays_gone_until_restart(self) -> None:
        self.page.set_task_running("video", True)
        LOG_BUS.publish("video", "采集完成", "成功")
        self.page.set_task_running("video", False)
        self.page._dismiss("video")
        self.assertNotIn("video", self.page._cards)

        # 切走再切回来（会按历史重建卡片）：删掉的不能复活
        self.page._materialize_cards()
        self.assertNotIn("video", self.page._cards, "删过的任务不该被日志历史拉回来")

        # 重新启动这个任务 = 新的一轮，允许重新出现
        self.page.set_task_running("video", True)
        self.assertIn("video", self.page._cards)

    def test_cannot_dismiss_running_task(self) -> None:
        self.page.set_task_running("video", True)
        card = self.page._cards["video"]
        # 按钮必须点得动：点了给提示，什么都不发生才叫 bug
        self.assertTrue(card._close_button.isEnabled())
        QTest.mouseClick(card._close_button, Qt.MouseButton.LeftButton)
        self.assertIn("video", self.page._cards, "运行中的任务不允许移除")
        toast = getattr(self.page, "_active_toast", None)
        self.assertIsNotNone(toast, "点 × 要有反馈")
        self.assertIn("运行中不能移除", toast.text())

    def test_dismiss_does_not_auto_select_next(self) -> None:
        self.page.bind_sources([("live", "直播截流")])
        self.page.set_task_running("video", True)
        self.page.set_task_running("live", True)
        self.page.select_task("video")
        self.page.set_task_running("video", False)
        self.page.set_task_running("live", False)
        self.page._dismiss("video")
        self.assertIsNone(self.page._current, "删完不要自动跳到下一张，否则看着像没删掉")

    def test_dismissal_survives_reopen(self) -> None:
        self.page.set_task_running("video", True)
        LOG_BUS.publish("video", "采集完成", "成功")
        self.page.set_task_running("video", False)
        self.page._dismiss("video")

        reopened = DashboardPage()
        try:
            reopened.bind_sources([("video", "视频采集")])
            reopened._materialize_cards()
            self.assertNotIn("video", reopened._cards, "删过的任务重启后也不该回来")
        finally:
            reopened.close()
            reopened.deleteLater()

    def test_pause_button_only_for_pause_capable_tasks(self) -> None:
        self.page.set_pause_keys({"private"})
        self.page.set_task_running("private", True)
        self.page.set_task_running("video", True)
        private = self.page._cards["private"]
        video = self.page._cards["video"]
        self.assertFalse(private._pause_button.isHidden(), "私信任务有暂停，就该显示按钮")
        self.assertEqual(private._pause_button.text(), "暂停")
        self.assertTrue(video._pause_button.isHidden(), "视频采集没有暂停，不许摆假按钮")

        got = []
        self.page.pause_requested.connect(got.append)
        QTest.mouseClick(private._pause_button, Qt.MouseButton.LeftButton)
        self.assertEqual(got, ["private"], "卡片暂停要能通知主窗口")

        self.page.set_task_paused("private", True)
        self.assertEqual(private._pause_button.text(), "继续")
        self.page.set_task_running("private", False)
        self.assertTrue(private._pause_button.isHidden(), "任务结束后收起暂停按钮")

    def test_progress_bar_follows_page_numbers(self) -> None:
        self.page.set_task_running("video", True)
        self.page.set_task_progress("video", 3, 10)
        card = self.page._cards["video"]
        self.assertFalse(card._progress.isHidden(), "有总数就显示进度条")
        self.assertEqual(card._progress.value(), 3)
        self.assertEqual(card._progress.maximum(), 10)

        self.page.set_task_progress("video", 0, 0)
        self.assertTrue(card._progress.isHidden(), "给不出总数就不显示")

    def test_live_page_reports_progress(self) -> None:
        from dyops.ui_live import LivePage

        page = LivePage()
        page._rooms = [
            {"room_id": "1", "status": "done"},
            {"room_id": "2", "status": "done"},
            {"room_id": "3", "status": "collecting"},
        ]
        self.assertEqual(page.task_progress(), (2, 3))
        page.close()
        page.deleteLater()

    def test_frames_toggle_hides_and_restores(self) -> None:
        self.page.set_task_running("video", True)
        self.page.select_task("video")
        FRAME_BUS.publish("video", _jpeg_bytes())
        self.page._flush_frames()
        self._settle()
        self.assertFalse(self.page._preview.pixmap().isNull())

        self.page._frames_button.click()      # 关掉画面
        self.assertTrue(self.page._preview.pixmap().isNull())
        self.assertIn("画面已关闭", self.page._preview.text())

        self.page._frames_button.click()      # 再打开：最近一帧还在，立刻回来
        self.assertFalse(self.page._preview.pixmap().isNull())


class _FakeCdp:
    def __init__(self) -> None:
        self.handlers = {}
        self.sent = []
        self.detached = False

    def on(self, name, handler):
        self.handlers[name] = handler

    def send(self, name, params=None):
        self.sent.append((name, params or {}))
        return {}

    def detach(self):
        self.detached = True


class _FakeContext:
    def __init__(self, cdp) -> None:
        self.cdp = cdp
        self.raise_on_session = False

    def new_cdp_session(self, page):
        if self.raise_on_session:
            raise RuntimeError("CDP 不可用")
        return self.cdp


class _CastPage:
    def __init__(self, cdp, payload=b"") -> None:
        self.context = _FakeContext(cdp)
        self.payload = payload

    def screenshot(self, **kwargs):
        return self.payload


class ScreencastTests(unittest.TestCase):
    """实时画面：CDP 屏幕流 + 兜底截图。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        FRAME_BUS.clear()
        frame_bus.stop_all()
        frame_bus.reset_throttle()
        frame_bus.set_enabled(True)

    def tearDown(self) -> None:
        frame_bus.stop_all()
        frame_bus.set_enabled(True)

    def test_attach_starts_screencast(self) -> None:
        cdp = _FakeCdp()
        page = _CastPage(cdp, _jpeg_bytes())
        self.assertTrue(frame_bus.attach("video", page))
        names = [name for name, _params in cdp.sent]
        self.assertIn("Page.startScreencast", names)
        started = dict(cdp.sent)["Page.startScreencast"]
        self.assertEqual(started["format"], "jpeg")
        self.assertEqual(started["maxWidth"], frame_bus.SCREENCAST_MAX_WIDTH)
        # 开流时不再同步截图（少 100ms 抖动），第一帧由浏览器推过来
        self.assertIsNone(FRAME_BUS.latest("video"))
        import base64

        cdp.handlers["Page.screencastFrame"](
            {"data": base64.b64encode(b"first-frame").decode("ascii"), "sessionId": 3}
        )
        self.assertEqual(FRAME_BUS.latest("video"), b"first-frame")

    def test_screencast_frame_is_published_and_acked(self) -> None:
        payload = _jpeg_bytes()
        cdp = _FakeCdp()
        page = _CastPage(cdp, b"prime")
        frame_bus.attach("video", page)
        handler = cdp.handlers["Page.screencastFrame"]
        import base64

        handler({"data": base64.b64encode(payload).decode("ascii"), "sessionId": 11})
        self.assertEqual(FRAME_BUS.latest("video"), payload)
        acks = [params for name, params in cdp.sent if name == "Page.screencastFrameAck"]
        self.assertEqual(acks, [{"sessionId": 11}], "每一帧都要 ack，否则浏览器会停发")

    def test_frames_are_rate_limited_but_still_acked(self) -> None:
        import base64

        cdp = _FakeCdp()
        page = _CastPage(cdp, b"prime")
        frame_bus.attach("video", page)
        handler = cdp.handlers["Page.screencastFrame"]
        published = []
        FRAME_BUS.frame_ready.connect(lambda key, data: published.append(data))
        handler({"data": base64.b64encode(b"first").decode(), "sessionId": 1})
        handler({"data": base64.b64encode(b"second").decode(), "sessionId": 2})
        self.assertEqual(published, [b"first"], "80ms 内的第二帧只 ack 不重绘")
        acks = [params["sessionId"] for name, params in cdp.sent if name == "Page.screencastFrameAck"]
        self.assertEqual(acks, [1, 2])

    def test_stop_screencast_closes_session(self) -> None:
        cdp = _FakeCdp()
        frame_bus.attach("video", _CastPage(cdp, b"prime"))
        frame_bus.stop_screencast("video")
        names = [name for name, _params in cdp.sent]
        self.assertIn("Page.stopScreencast", names)
        self.assertTrue(cdp.detached)

    def test_attach_falls_back_to_screenshot(self) -> None:
        payload = _jpeg_bytes()
        cdp = _FakeCdp()
        page = _CastPage(cdp, payload)
        page.context.raise_on_session = True
        self.assertTrue(frame_bus.attach("live", page))
        self.assertEqual(FRAME_BUS.latest("live"), payload, "开不了屏幕流就退回截图")
        self.assertNotIn("Page.startScreencast", [name for name, _p in cdp.sent])

    def test_disable_stops_every_screencast(self) -> None:
        cdp = _FakeCdp()
        frame_bus.attach("video", _CastPage(cdp, b"prime"))
        frame_bus.set_enabled(False)
        self.assertTrue(cdp.detached)
        self.assertFalse(frame_bus.attach("video", _CastPage(_FakeCdp(), b"x")))


if __name__ == "__main__":
    unittest.main()
