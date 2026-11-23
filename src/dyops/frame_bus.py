"""实况大屏的浏览器画面：CDP 屏幕流（实时）+ 低频截图（兜底）。

Playwright 的同步 API 只能在创建它的线程里用，所以取帧必须发生在任务线程：
- 首选 Page.startScreencast：浏览器合成器主动推帧，不用一次一张地截，延迟低、开销小；
- 浏览器不支持 CDP / 页面刚重建时，退回 capture() 的低频截图，画面不至于空着。

帧只在「线程正好停在 Playwright 调用里」时送达（同步 API 的事件泵特性），
自动化在跑的时候正好一直在等待，所以看着就是连续的。
"""
from __future__ import annotations

import base64
import threading
import time
from typing import Dict, Optional

from PySide6.QtCore import QObject, Signal

# 兜底截图：同一个来源多少秒最多抓一帧。
DEFAULT_INTERVAL = 1.5
# JPEG 质量：要看得清页面文字，40 太糊，60 起步。
QUALITY = 60

# 屏幕流参数：1080p 才够看清抖音页面上的小字（窗口最大化也不糊）；
# 80ms 内只发一帧（≈12fps 上限），按 10fps 算每秒约 300-500KB。
SCREENCAST_MAX_WIDTH = 1920
SCREENCAST_MAX_HEIGHT = 1080
SCREENCAST_QUALITY = 55
MIN_PUBLISH_INTERVAL = 0.08
# 静态页面（没有重绘）浏览器不会推帧；超过这个秒数没新帧就补一张截图。
STALE_REFRESH_SECONDS = 3.0

_ENABLED = True
_LAST: Dict[str, float] = {}
_LOCK = threading.Lock()


class FrameBus(QObject):
    """按任务键分发画面帧。"""

    frame_ready = Signal(str, bytes)   # (key, JPEG bytes)

    def __init__(self) -> None:
        super().__init__()
        self._latest: Dict[str, bytes] = {}

    def publish(self, key: str, data: bytes) -> None:
        key = str(key or "")
        if not key or not data:
            return
        self._latest[key] = data
        self.frame_ready.emit(key, data)

    def latest(self, key: str) -> Optional[bytes]:
        return self._latest.get(str(key or ""))

    def clear(self, key: str = "") -> None:
        if key:
            self._latest.pop(str(key), None)
        else:
            self._latest.clear()


FRAME_BUS = FrameBus()


class _Screencast:
    """一个页面的屏幕流会话。"""

    __slots__ = ("key", "page", "cdp", "last_publish", "attach_at")

    def __init__(self, key: str, page, cdp) -> None:
        self.key = key
        self.page = page
        self.cdp = cdp
        self.last_publish = 0.0     # 0 表示还没推过帧，第一帧照发
        self.attach_at = time.monotonic()


_CASTS: Dict[str, _Screencast] = {}


def _on_screencast_frame(key: str, params: dict) -> None:
    """浏览器推来一帧：先 ack（不 ack 会停发），再按节流决定要不要发到界面。"""
    record = _CASTS.get(key)
    if record is None:
        return
    session_id = params.get("sessionId")
    try:
        record.cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
    except Exception:  # noqa: BLE001 - 页面正在关，ack 失败无所谓
        pass
    now = time.monotonic()
    if now - record.last_publish < MIN_PUBLISH_INTERVAL:
        return
    record.last_publish = now
    try:
        data = base64.b64decode(params.get("data") or "")
    except (ValueError, TypeError):
        return
    if data:
        FRAME_BUS.publish(key, data)


def start_screencast(
    key: str,
    page,
    max_width: int = SCREENCAST_MAX_WIDTH,
    max_height: int = SCREENCAST_MAX_HEIGHT,
    quality: int = SCREENCAST_QUALITY,
) -> bool:
    """给这个页面开实时画面；同一页面重复调用是幂等的。"""
    if not _ENABLED or page is None:
        return False
    key = str(key or "")
    if not key:
        return False
    existing = _CASTS.get(key)
    if existing is not None and existing.page is page:
        # 纯静态页（没重绘）浏览器不推帧：超过几秒没新帧就补一张，画面别停死。
        reference = existing.last_publish or existing.attach_at
        if time.monotonic() - reference > STALE_REFRESH_SECONDS:
            capture(key, page, min_interval=STALE_REFRESH_SECONDS)
        return True
    stop_screencast(key)
    try:
        cdp = page.context.new_cdp_session(page)
        cdp.on(
            "Page.screencastFrame",
            lambda params, k=key: _on_screencast_frame(k, params),
        )
        cdp.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": int(quality),
                "maxWidth": int(max_width),
                "maxHeight": int(max_height),
                "everyNthFrame": 1,
            },
        )
    except Exception:  # noqa: BLE001 - 老浏览器/页面已关：退回截图
        return capture(key, page)
    _CASTS[key] = _Screencast(key, page, cdp)
    # 不在这里同步截一张：开流本身已经要 ~1 秒，第一帧很快就到；
    # 纯静态页靠 attach() 里的 3 秒过期补帧兜底。
    return True


def stop_screencast(key: str) -> None:
    """停掉某个来源的实时画面（页面切换 / 任务结束时调用）。"""
    key = str(key or "")
    record = _CASTS.pop(key, None)
    if record is None:
        return
    try:
        record.cdp.send("Page.stopScreencast", {})
    except Exception:  # noqa: BLE001
        pass
    try:
        record.cdp.detach()
    except Exception:  # noqa: BLE001
        pass


def stop_all() -> None:
    for key in list(_CASTS.keys()):
        stop_screencast(key)


def set_enabled(enabled: bool) -> None:
    global _ENABLED
    _ENABLED = bool(enabled)
    if not _ENABLED:
        stop_all()


def is_enabled() -> bool:
    return _ENABLED


def reset_throttle() -> None:
    with _LOCK:
        _LAST.clear()


def capture(key: str, page, min_interval: float = DEFAULT_INTERVAL) -> bool:
    """兜底：在任务线程里截一张图（低频，页面不支持屏幕流时用）。

    返回 True 表示这一帧真的发出去了。
    """
    if not _ENABLED or page is None:
        return False
    key = str(key or "")
    if not key:
        return False
    now = time.monotonic()
    with _LOCK:
        last = _LAST.get(key, 0.0)
        if now - last < min_interval:
            return False
        _LAST[key] = now
    try:
        data = page.screenshot(
            type="jpeg",
            quality=QUALITY,
            timeout=2000,
            animations="disabled",
            caret="hide",
        )
    except Exception:  # noqa: BLE001 - 页面正在跳转 / 已被关掉，跳过这一帧
        return False
    if not data:
        return False
    FRAME_BUS.publish(key, bytes(data))
    return True


def attach(key: str, page) -> bool:
    """任务侧统一入口：能开实时流就开，开不了就抓一张兜底图。"""
    if not _ENABLED or page is None:
        return False
    if start_screencast(key, page):
        return True
    return capture(key, page)
