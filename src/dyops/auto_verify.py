"""滑块验证码本地自动尝试（ddddocr 缺口识别 + 人类轨迹模拟）。

设计约束：
- 仅在显式开启时由上层调用；任何失败都返回 False，由上层走原有“人工验证”流程。
- 缺口识别用 ddddocr 内置模型（onnxruntime），不再自己算 NCC。
- 不上传任何截图数据，识别全程在本机完成。
"""

from __future__ import annotations

import io
import math
import random
import threading
import time
from collections import deque
from typing import Callable, List, Optional, Tuple

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

try:  # pragma: no cover - 可选依赖
    from PIL import Image, ImageDraw, ImageStat

    _PIL_AVAILABLE = True
    _PIL_ERROR = ""
except Exception as _import_error:  # pragma: no cover
    Image = None
    ImageStat = None
    _PIL_AVAILABLE = False
    _PIL_ERROR = str(_import_error)


VerifyLog = Callable[[str], None]

VERIFY_TEXT_MARKERS = (
    "拖动滑块",
    "拖动下方滑块",
    "向右拖动",
    "完成下列验证",
    "完成验证",
    "安全验证",
    "请完成验证",
    "滑块验证",
    "验证未通过",
    "验证失败",
)

# 抖音正常页面就常驻一个「无感验证」iframe：
#   https://lf-rc1.yhgfb-cn-static.com/obj/rc-verifycenter/rmc-nocaptcha/.../index.html
# 它的地址里带 verify，但内部是空的；只看地址会把每个正常页面都判成验证码页
# （2026-10-29 实测：首页/精选/搜索三次全被误判）。所以地址命中后，
# 必须再确认 iframe 里真的有可见的验证组件或验证文案才算数。
VERIFY_FRAME_URL_HINTS = ("captcha", "verify")

CONTAINER_SELECTORS = (
    "#vc_captcha_box",
    "#captcha_container",
    ".captcha-verify-container",
    "[id*='captcha']",
    "[class*='captcha']",
    "[class*='verify']",
    "[id*='verify']",
    "[class*='secsdk']",
)

BG_SELECTORS = (
    # Douyin's current slider puzzle: the background (with the gap) is this id.
    "#captcha_verify_image",
    "#captcha_container img",
    "[class*='captcha-verify-image']",
    "[class*='captcha-bg']",
    "[class*='captcha_bg']",
    "[class*='bg'] img",
    "img[class*='bg']",
    "canvas[class*='bg']",
    "img[class*='background']",
    "[class*='puzzle'] img",
    "[class*='captcha-image']",
    "canvas",
)

HANDLE_SELECTORS = (
    # Current Douyin handle lives inside #vc_captcha_box as .dragger-item.
    "#vc_captcha_box .dragger-item",
    "#vc_captcha_box [class*='dragger']",
    ".captcha_verify_slide--button",
    ".secsdk-captcha-drag-icon",
    "[class*='drag-icon']",
    "[class*='drag-btn']",
    "[class*='slide-btn']",
    "[class*='slide'] [class*='btn']",
    "[class*='drag'] [class*='btn']",
    "[class*='handle']",
    "[class*='piece']",
    "[role='slider']",
    "[class*='slider']",
)

# 抖音用的是字节 RMC（rmc-nocaptcha）统一验证组件，题型不止拼图滑块：
# 还有文字点选、旋转、拖拽图片等。它们的公共特征是「有 canvas/img + 有按钮」，
# 所以拿裸 `button` 当滑块去找，会把「刷新」「确认」这类按钮当成滑块，
# 对着点选题连拖 3 次 —— 既拖不动，又会把验证失败次数刷高、把风控等级抬上去。
# 现在改成：只有在容器里真的找到「背景图下方的横向轨道」时，才认定为滑块题。

class AutoVerifyOutcome:
    """自动验证结果。solved=True 表示验证码容器已消失。"""

    __slots__ = ("solved", "reason", "attempts")

    def __init__(self, solved: bool, reason: str, attempts: int = 0) -> None:
        self.solved = solved
        self.reason = reason
        self.attempts = attempts

    def __repr__(self) -> str:  # pragma: no cover - 调试输出
        return "AutoVerifyOutcome(solved={}, reason={!r}, attempts={})".format(
            self.solved, self.reason, self.attempts
        )


def solve_captcha(
    page: Page,
    max_attempts: int = 3,
    on_log: Optional[VerifyLog] = None,
    stop_event: Optional[object] = None,
) -> AutoVerifyOutcome:
    """尝试自动完成当前页面上的滑块验证。

    只处理拼图滑块；点选、短信、扫码等类型返回 False。
    每次拖动后等待几秒并重新检查验证容器，最多尝试 max_attempts 次。
    stop_event 被置位时立即中止，保证“停止”按钮不因自动验证而延迟生效。
    """
    attempts = 0
    # 进入前先确认页面上真的有验证码容器。
    # 这里以前直接返回 solved=True：上层只要因为任何原因（标题沾了「验证」、
    # 常驻 iframe 被误判）判定成验证码，就会被告知「已自动通过」而跳过人工，
    # 结果是验证码还在、任务继续往下跑。现在改成确认没有就如实返回 False。
    if _locate_verify_frame(page) is None:
        _pause(0.6, stop_event)
        if _locate_verify_frame(page) is None:
            return AutoVerifyOutcome(False, "页面上未检测到验证码容器", 0)
    # 容器在、图却是空的：抖音这种首屏空图不会自己恢复，必须刷新一次。
    # 以前不刷新就直接截图匹配，于是 3 次尝试全打空（每次都验不到）。
    info = _locate_verify_frame(page)
    if info is not None and _puzzle_blank(info[0], stop_event):
        if on_log:
            on_log("自动验证：验证图一直是空的，先自动刷新一次再识别。")
        _reload_captcha_page(page, on_log)
        if _pause(1.2, stop_event):
            return AutoVerifyOutcome(False, "任务已停止", 0)
    while attempts < max_attempts:
        if _stopped(stop_event):
            return AutoVerifyOutcome(False, "任务已停止", attempts)
        attempts += 1
        info = _locate_verify_frame(page)
        if info is None:
            return AutoVerifyOutcome(True, "验证码已自行消失", attempts)
        frame, _frame_id, _url = info
        if _slide_detector() is None:
            return AutoVerifyOutcome(
                False,
                "缺少 ddddocr 依赖，自动验证不可用",
                attempts,
            )
        parts = _find_slider_parts(frame)
        if parts is None:
            if on_log:
                on_log(
                    "自动验证：这题不是拼图滑块（抖音点选/旋转/拖图类验证不做自动处理），"
                    "直接转人工。"
                )
            return AutoVerifyOutcome(False, "验证题不是拼图滑块，已转人工", attempts)
        bg_element, handle_element, container = parts
        if not _wait_puzzle_ready(bg_element, handle_element, stop_event, on_log):
            if on_log:
                on_log(
                    "自动验证：验证图 {:.0f} 秒内仍未加载，不再空拖，转人工处理。".format(
                        READY_TIMEOUT_SECONDS
                    )
                )
            return AutoVerifyOutcome(False, "验证图未加载完成", attempts)
        gap_x = _locate_gap_x(page, bg_element, handle_element, on_log)
        if gap_x is None:
            if on_log:
                on_log("自动验证：缺口定位失败，跳过本次尝试。")
            if _pause(random.uniform(1.2, 2.4), stop_event):
                return AutoVerifyOutcome(False, "任务已停止", attempts)
            continue
        start = _handle_center(handle_element)
        if start is None:
            if on_log:
                on_log("自动验证：滑块位置不可见，跳过本次尝试。")
            if _pause(random.uniform(1.2, 2.4), stop_event):
                return AutoVerifyOutcome(False, "任务已停止", attempts)
            continue
        distance = gap_x
        if abs(distance) < 2.0:
            # 零位移会被前端当成没操作，给一个最小位移
            distance = 2.0 if distance >= 0 else -2.0
        end_x = start[0] + distance
        if on_log:
            on_log(
                "自动验证：第 {} 次尝试，拖动距离约 {}px...".format(
                    attempts, int(round(abs(distance)))
                )
            )
        ok = _drag_slider(page, start[0], end_x, start[1], on_log)
        if not ok:
            if on_log:
                on_log("自动验证：拖动过程中元素失效，跳过本次尝试。")
            if _pause(random.uniform(1.2, 2.4), stop_event):
                return AutoVerifyOutcome(False, "任务已停止", attempts)
            continue
        if _wait_with_ticks(
            random.uniform(2.4, 3.6), stop_event, on_log, "自动验证：等待验证结果，"
        ):
            return AutoVerifyOutcome(False, "任务已停止", attempts)
        if _gone_persistently(page, stop_event):
            return AutoVerifyOutcome(True, "滑块验证通过", attempts)
        if on_log:
            on_log("自动验证：第 {} 次未通过，准备重试。".format(attempts))
        if _pause(random.uniform(1.2, 2.4), stop_event):
            return AutoVerifyOutcome(False, "任务已停止", attempts)
    return AutoVerifyOutcome(False, "多次尝试后仍未通过滑块验证", attempts)


def _gone_persistently(
    page: Page,
    stop_event: Optional[object] = None,
    checks: int = 3,
    gap: float = 0.7,
) -> bool:
    """验证码容器「连续多次都检测不到」才算真通过。

    抖音在滑块没通过时会先把浮层关掉、再弹一张新图，只查一次会把失败记成通过
    （实测 6 次里至少 2 次是这样）。所以这里要连续确认。
    """
    for _ in range(max(1, checks)):
        if _pause(gap, stop_event):
            return False
        if _locate_verify_frame(page) is not None:
            return False
    return True


def _stopped(stop_event: Optional[object]) -> bool:
    try:
        return stop_event is not None and bool(stop_event.is_set())
    except Exception:
        return False


def _pause(seconds: float, stop_event: Optional[object] = None) -> bool:
    """可中断等待；返回 True 表示期间被停止。"""
    if stop_event is None:
        time.sleep(seconds)
        return False
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if _stopped(stop_event):
            return True
        time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))
    return _stopped(stop_event)


READY_POLL_SECONDS = 0.4
READY_TIMEOUT_SECONDS = 6.0


def _element_ready(element) -> bool:
    """背景图/画布是否真的渲染出内容。

    抖音验证组件在 iframe 里异步加载，首屏经常是一张空图（``<img src="">``
    的 ``naturalWidth`` 为 0），而且不刷新就一直空着。这时直接截图匹配只会
    得到「没找到有效图形」，白做一次尝试。读不到状态（测试桩、元素已脱离）
    时按「就绪」处理，保持原有行为不阻塞。
    """
    evaluate = getattr(element, "evaluate", None)
    if evaluate is None:
        return True
    try:
        result = evaluate(
            "(el) => {"
            "  if (!el) { return true; }"
            "  if (el.tagName === 'IMG') {"
            "    return el.complete && el.naturalWidth > 1 && el.naturalHeight > 1;"
            "  }"
            "  if (el.tagName === 'CANVAS') {"
            "    return el.width > 1 && el.height > 1;"
            "  }"
            "  return true;"
            "}"
        )
    except (PlaywrightError, PlaywrightTimeoutError):
        return True
    if result is None:
        return True
    return bool(result)


PIECE_MIN_STDDEV = 3.0


def _piece_ready(piece_element) -> bool:
    """拼图块里是否已经有可识别的图形。

    实机抓到过的空图形态是：背景图有尺寸（``naturalWidth`` 正常），但拼图块
    截出来是一整块白（实测只有 279 字节的纯白 PNG）。纯白图的灰度标准差接近 0，
    这里用它判断「有没有内容」，把空拖变成「先等 / 先刷新」。
    """
    screenshot = getattr(piece_element, "screenshot", None)
    if screenshot is None:
        return True
    try:
        data = screenshot()
    except (PlaywrightError, PlaywrightTimeoutError):
        return True
    if not data:
        return False
    if not _PIL_AVAILABLE:
        return True
    try:
        with Image.open(io.BytesIO(data)) as image:
            stat = ImageStat.Stat(image.convert("L"))
            return float(stat.stddev[0]) >= PIECE_MIN_STDDEV
    except Exception:  # noqa: BLE001 - 判断不了就按就绪处理
        return True


def _wait_puzzle_ready(
    bg_element,
    piece_element=None,
    stop_event: Optional[object] = None,
    on_log: Optional[VerifyLog] = None,
    timeout: float = READY_TIMEOUT_SECONDS,
) -> bool:
    """等验证图真正渲染好再动手；返回 False 表示超时仍未就绪。"""
    deadline = time.monotonic() + max(0.5, float(timeout))
    told = False
    while True:
        if _element_ready(bg_element) and (
            piece_element is None or _piece_ready(piece_element)
        ):
            return True
        if time.monotonic() >= deadline:
            return False
        if not told and on_log is not None:
            on_log("自动验证：验证图还没加载出来，先等它渲染完成再试。")
            told = True
        if _pause(READY_POLL_SECONDS, stop_event):
            return False


def _reload_captcha_page(page: Page, on_log: Optional[VerifyLog] = None) -> bool:
    """验证图一直是空的时候刷新一次页面——这也是人工手段里唯一有效的动作。"""
    try:
        page.reload(wait_until="domcontentloaded", timeout=30000)
        return True
    except (PlaywrightError, PlaywrightTimeoutError) as error:
        if on_log is not None:
            on_log("自动验证：刷新验证页失败（{}）。".format(str(error).splitlines()[0][:120]))
        return False


def _puzzle_blank(frame, stop_event: Optional[object] = None, timeout: float = 4.0) -> bool:
    """容器在、但验证图始终没有内容。非滑块题一律返回 False。"""
    try:
        parts = _find_slider_parts(frame)
    except Exception:  # noqa: BLE001 - 结构不认识就按「非滑块题」处理
        return False
    if parts is None:
        return False
    return not _wait_puzzle_ready(parts[0], parts[1], stop_event, None, timeout)


def wait_captcha_ready(
    page: Page,
    timeout: float = READY_TIMEOUT_SECONDS,
    stop_event: Optional[object] = None,
) -> bool:
    """给人工接管窗口用：验证图是否已经渲染好。

    返回 False 有两种含义：页面上没有验证码，或者图在 ``timeout`` 内都没出来；
    调用方据此决定要不要刷新一次。
    """
    deadline = time.monotonic() + max(0.5, float(timeout))
    while True:
        info = _locate_verify_frame(page)
        if info is None:
            return False
        try:
            parts = _find_slider_parts(info[0])
        except Exception:  # noqa: BLE001 - 结构不认识时按「可交给人工」处理
            return True
        if parts is None:
            # 点选/旋转等题型没有背景图可等，直接交给人工，别误刷新
            return True
        if _element_ready(parts[0]) and _piece_ready(parts[1]):
            return True
        if time.monotonic() >= deadline:
            return False
        if _pause(READY_POLL_SECONDS, stop_event):
            return False


def _wait_with_ticks(
    seconds: float,
    stop_event: Optional[object] = None,
    on_log: Optional[VerifyLog] = None,
    label: str = "",
) -> bool:
    """分段等待并每秒输出一次心跳，避免界面看起来像卡住。

    返回 True 表示期间收到停止信号。
    """
    remaining = max(0.0, seconds)
    tick = 1.0
    while remaining > 0:
        if _stopped(stop_event):
            return True
        step = min(tick, remaining)
        if on_log and label:
            on_log("{}剩余约 {:.0f} 秒...".format(label, max(1.0, remaining)))
        if _pause(step, stop_event):
            return True
        remaining -= step
    return _stopped(stop_event)


def _locate_verify_frame(page: Page) -> Optional[Tuple[object, str, str]]:
    """返回真的在要求验证的 frame；没有则返回 None。

    判定顺序（缺一不可）：
    1. frame 里有整句验证文案（「拖动滑块完成拼图」这类），或
    2. frame 地址带 captcha/verify **且** frame 内确实有可见的验证组件。

    只按地址判定会把抖音常驻的无感验证 iframe 当成验证码页（见
    VERIFY_FRAME_URL_HINTS 的说明），这是必须走第 2 步的原因。
    """
    try:
        frames = list(page.frames)
    except (PlaywrightError, PlaywrightTimeoutError):
        return None
    for frame in frames:
        try:
            url = frame.url or ""
        except (PlaywrightError, PlaywrightTimeoutError):
            url = ""
        reason = ""
        if _frame_has_verify_text(frame):
            reason = "text"
        elif any(hint in url.lower() for hint in VERIFY_FRAME_URL_HINTS):
            if _frame_has_verify_widget(frame):
                reason = "widget"
        if reason:
            return (frame, reason, url)
    return None


def _frame_has_verify_text(frame) -> bool:
    try:
        body_text = frame.locator("body").inner_text(timeout=150)
    except (PlaywrightError, PlaywrightTimeoutError):
        return False
    return any(marker in body_text for marker in VERIFY_TEXT_MARKERS)


def _frame_has_verify_widget(frame) -> bool:
    """frame 内是否存在尺寸像样的可见验证容器（过滤掉常驻的空壳 div）。"""
    for selector in CONTAINER_SELECTORS:
        try:
            locator = frame.locator(selector).first
            if locator.count() <= 0 or not locator.is_visible():
                continue
            box = locator.bounding_box()
            if box and box["width"] >= 120 and box["height"] >= 60:
                return True
        except (PlaywrightError, PlaywrightTimeoutError):
            continue
    return False


def _find_slider_parts(frame):
    """在 frame 内定位 背景图、滑块按钮、验证容器。

    返回 (bg_locator, handle_locator, container_locator)；任一关键元素缺失返回 None。
    返回 None 的含义是「这题不是拼图滑块」——上层会如实转人工，不乱拖。
    """
    container = None
    for selector in CONTAINER_SELECTORS:
        try:
            locator = frame.locator(selector).first
            if locator.count() > 0 and locator.is_visible():
                container = locator
                break
        except (PlaywrightError, PlaywrightTimeoutError):
            continue

    bg_element = _first_visible(frame, BG_SELECTORS)
    if bg_element is None:
        return None
    try:
        bg_box = bg_element.bounding_box()
    except (PlaywrightError, PlaywrightTimeoutError):
        bg_box = None
    if not bg_box or bg_box["width"] < 60 or bg_box["height"] < 40:
        return None

    # 轨道是滑块题的硬特征：背景图正下方那条横向长条。
    # 点选/旋转/拖拽图片没有这条轨道，靠它把它们挡在自动流程之外。
    track_box = _find_track_box(frame, container, bg_box)

    handle_element = _first_visible(frame, HANDLE_SELECTORS)
    if handle_element is not None:
        try:
            box = handle_element.bounding_box()
        except (PlaywrightError, PlaywrightTimeoutError):
            box = None
        # 强选择器也可能命中「同类名但尺寸不对」的元素，一律走几何复核。
        if box and not _handle_geometry_ok(box, bg_box):
            handle_element = None

    if handle_element is None:
        # 只有确认存在横向轨道时，才允许按尺寸去猜滑块；
        # 没有轨道的验证题（点选/旋转/拖图）到这里就停下。
        if track_box is None:
            return None
        handle_element = _find_small_handle(frame, container, bg_box)
    if handle_element is None:
        return None

    return bg_element, handle_element, container


def _handle_geometry_ok(handle_box, bg_box) -> bool:
    """滑块在几何上是否说得通：小方块、位于背景图下沿、水平方向不越界。"""
    if not handle_box or not bg_box:
        return False
    width = handle_box.get("width") or 0
    height = handle_box.get("height") or 0
    if not (14 <= width <= 90 and 14 <= height <= 90):
        return False
    # 滑块要比背景窄得多，否则是把整张图/整个容器当成了滑块
    if width > bg_box["width"] * 0.55:
        return False
    # 滑轨在背景图下方，滑块纵向必须落在下沿一带
    lower_edge = bg_box["y"] + bg_box["height"] * 0.7
    if handle_box["y"] + height < lower_edge:
        return False
    # 滑块不能跑到背景图左右之外
    if handle_box["x"] + width < bg_box["x"] - 4:
        return False
    if handle_box["x"] > bg_box["x"] + bg_box["width"] + 4:
        return False
    return True


def _find_track_box(frame, container, bg_box):
    """找背景图下方那条横向轨道，返回它的 bounding_box；找不到返回 None。

    轨道特征：宽度接近背景图（>=70%）、高度不大（<=90px）、顶边在背景图中线以下。
    找不到轨道的验证题一律按「非滑块」处理，不猜、不拖。
    """
    root = container or frame.locator("body")
    try:
        candidates = root.locator("div, [class*='slide'], [class*='drag'], [class*='track']")
        count = min(candidates.count(), 120)
    except (PlaywrightError, PlaywrightTimeoutError):
        return None
    for index in range(count):
        node = candidates.nth(index)
        try:
            if not node.is_visible():
                continue
            box = node.bounding_box()
        except (PlaywrightError, PlaywrightTimeoutError):
            continue
        if not box:
            continue
        if box["width"] < bg_box["width"] * 0.7:
            continue
        if box["height"] > 90:
            continue
        if box["y"] < bg_box["y"] + bg_box["height"] * 0.5:
            continue
        return box
    return None


def _first_visible(frame, selectors: Tuple[str, ...]):
    for selector in selectors:
        try:
            locator = frame.locator(selector).first
            if locator.count() > 0 and locator.is_visible():
                return locator
        except (PlaywrightError, PlaywrightTimeoutError):
            continue
    return None


def _find_small_handle(frame, container, bg_box=None) -> Optional[object]:
    """退化方案：在容器内找 20-110px 左右、位于背景图下沿的小块元素。"""
    root = container or frame.locator("body")
    try:
        candidates = root.locator("div, button, img, span, i")
        count = min(candidates.count(), 80)
        for index in range(count):
            candidate = candidates.nth(index)
            try:
                if not candidate.is_visible():
                    continue
                box = candidate.bounding_box()
                if not box:
                    continue
                if 20 <= box["width"] <= 110 and 20 <= box["height"] <= 110:
                    if bg_box is not None and not _handle_geometry_ok(box, bg_box):
                        continue
                    return candidate
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
    except (PlaywrightError, PlaywrightTimeoutError):
        return None
    return None


_SLIDE_DETECTOR = None
_SLIDE_DETECTOR_ERROR = ""
_SLIDE_DETECTOR_LOCK = threading.Lock()


def _slide_detector():
    """ddddocr 滑块识别器：模型只加载一次（初始化约 0.7 秒），之后复用。

    换成 ddddocr 是为了替换原来那套 numpy 归一化互相关（NCC）。NCC 只能比
    灰度纹理，遇到抖音这种「两个坑里选一个」的月牙题，位置算准也不一定过。
    """
    global _SLIDE_DETECTOR, _SLIDE_DETECTOR_ERROR
    if _SLIDE_DETECTOR is not None:
        return _SLIDE_DETECTOR
    with _SLIDE_DETECTOR_LOCK:
        if _SLIDE_DETECTOR is not None:
            return _SLIDE_DETECTOR
        try:
            import ddddocr

            _SLIDE_DETECTOR = ddddocr.DdddOcr(det=False, ocr=False, show_ad=False)
        except Exception as error:  # noqa: BLE001 - 依赖缺失不能让主流程崩
            _SLIDE_DETECTOR_ERROR = str(error)
            _SLIDE_DETECTOR = None
        return _SLIDE_DETECTOR


def _background_scale(bg_bytes: bytes, bg_box) -> float:
    """截图像素宽度 -> CSS 像素宽度的比例（DPR 不为 1 时必须换算）。"""
    try:
        with Image.open(io.BytesIO(bg_bytes)) as shot:
            if shot.width > 0:
                return float(bg_box["width"]) / float(shot.width)
    except Exception:  # noqa: BLE001 - 解不开就按 1:1 处理
        pass
    return 1.0


def _erase_self_patch(bg_bytes: bytes, bg_box, handle_box) -> bytes:
    """把「拼图块当前所在位置」从背景截图里抹掉。

    抖音会把拼图块直接画在背景图上（滑块在左端时就是它自己的位置），ddddocr
    拿它当模板去匹配，命中自己、位移算出来是 0 —— 实机日志里就是
    「定位缺口中心 x≈34px，需拖动 0px」。旧实现用 numpy 抹这片区域，换成
    ddddocr 后同样必须抹，否则每次都在原地自匹配。
    """
    if not _PIL_AVAILABLE:
        return bg_bytes
    scale = _background_scale(bg_bytes, bg_box)
    try:
        with Image.open(io.BytesIO(bg_bytes)) as shot:
            image = shot.convert("RGB")
        left = int(max(0, (handle_box["x"] - bg_box["x"]) / scale))
        top = int(max(0, (handle_box["y"] - bg_box["y"]) / scale))
        right = int(min(image.width, left + handle_box["width"] / scale))
        bottom = int(min(image.height, top + handle_box["height"] / scale))
        if right - left < 2 or bottom - top < 2:
            return bg_bytes
        ring = image.crop(
            (
                max(0, left - 6),
                max(0, top - 6),
                min(image.width, right + 6),
                min(image.height, bottom + 6),
            )
        )
        colors = sorted(ring.getdata(), key=lambda color: color[0] + color[1] + color[2])
        fill = colors[len(colors) // 2]
        ImageDraw.Draw(image).rectangle((left, top, right, bottom), fill=fill)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    except Exception:  # noqa: BLE001 - 抹不掉就按原图继续，不让识别崩
        return bg_bytes


def _locate_gap_x(page, bg_element, handle_element, on_log: Optional[VerifyLog]) -> Optional[float]:
    """用 ddddocr 匹配缺口，返回**滑块需要拖动的水平距离**（不是缺口坐标）。

    ddddocr 的 ``slide_match`` 返回匹配框 ``[x1, y1, x2, y2]``（背景图像素坐标），
    取框中心再换算成 CSS 像素，减去「滑块中心相对背景左边缘的偏移」才是真正要拖的距离。
    """
    detector = _slide_detector()
    if detector is None:
        if on_log:
            on_log("自动验证：ddddocr 不可用（{}），转人工。".format(_SLIDE_DETECTOR_ERROR[:120]))
        return None
    try:
        bg_box = bg_element.bounding_box()
        handle_box = handle_element.bounding_box()
        if not bg_box or not handle_box:
            return None
        # 先把滑块从背景里藏起来，免得 ddddocr 匹配到滑块自己
        _hide_handle(handle_element, True)
        try:
            bg_bytes = bg_element.screenshot()
        finally:
            _hide_handle(handle_element, False)
        piece_bytes = handle_element.screenshot()
        if not bg_bytes or not piece_bytes:
            return None
        # 隐藏不一定生效（拼图块可能画在背景 canvas 上），再把那片区域直接抹掉
        bg_bytes = _erase_self_patch(bg_bytes, bg_box, handle_box)

        result = detector.slide_match(piece_bytes, bg_bytes, simple_target=True)
        box = (result or {}).get("target") if isinstance(result, dict) else None
        if not box or len(box) < 4:
            if on_log:
                on_log("自动验证：ddddocr 没有给出缺口位置，跳过本次尝试。")
            return None
        x1, y1 = float(box[0]), float(box[1])
        x2, y2 = float(box[2]), float(box[3])
        scale = _background_scale(bg_bytes, bg_box)
        gap_center_css = (x1 + x2) / 2.0 * scale
        box_width_css = max(1.0, (x2 - x1) * scale)
        # 滑块中心相对背景左边缘的偏移（CSS 像素）
        start_offset = (handle_box["x"] + handle_box["width"] / 2.0) - bg_box["x"]
        distance = gap_center_css - start_offset
        if on_log:
            on_log(
                "自动验证：ddddocr 定位缺口中心 x≈{:.0f}px（框宽 {:.0f}px），"
                "需拖动 {:.0f}px。".format(gap_center_css, box_width_css, distance)
            )
        return distance
    except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError, RuntimeError) as error:
        if on_log:
            on_log("自动验证：ddddocr 识别出错（{}）。".format(str(error).splitlines()[0][:120]))
        return None


def _hide_handle(handle_element, hidden: bool) -> None:
    try:
        handle_element.evaluate(
            """(el, h) => {
                if (h) {
                    el.dataset.autoVerifyPrev = el.style.visibility;
                    el.style.visibility = 'hidden';
                } else {
                    el.style.visibility = el.dataset.autoVerifyPrev || '';
                    delete el.dataset.autoVerifyPrev;
                }
            }""",
            hidden,
        )
    except (PlaywrightError, PlaywrightTimeoutError):
        pass


def _handle_center(handle_element) -> Optional[Tuple[float, float]]:
    try:
        box = handle_element.bounding_box()
    except (PlaywrightError, PlaywrightTimeoutError):
        return None
    if not box:
        return None
    return (box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0)


def _drag_slider(
    page: Page,
    start_x: float,
    end_x: float,
    start_y: float,
    on_log: Optional[VerifyLog],
) -> bool:
    try:
        page.mouse.move(start_x, start_y)
        page.mouse.down()
        time.sleep(random.uniform(0.08, 0.18))
        track = _human_track(start_x, end_x)
        for x, y in track:
            page.mouse.move(x, y)
            time.sleep(random.uniform(0.004, 0.03))
        page.mouse.move(end_x, start_y + random.uniform(-1.2, 1.2), steps=2)
        time.sleep(random.uniform(0.06, 0.18))
        page.mouse.up()
        return True
    except (PlaywrightError, PlaywrightTimeoutError):
        return False


def _human_track(start: float, end: float, rng: Optional[random.Random] = None) -> List[Tuple[float, float]]:
    """生成带随机抖动的人类化拖动轨迹：先慢-中段加速-末端减速，随机轻微回拉。"""
    rnd = rng or random
    distance = end - start
    sign = 1.0 if distance >= 0 else -1.0
    steps = rnd.randint(40, 68)
    points: List[Tuple[float, float]] = []
    last_x = start
    for index in range(steps):
        t = (index + 1) / float(steps)
        eased = 1.0 - math.pow(1.0 - t, 3.0)
        target = start + sign * abs(distance) * eased
        x = target + rnd.uniform(-1.4, 1.4)
        y = math.sin(t * math.pi * rnd.uniform(2.0, 4.0)) * rnd.uniform(-1.6, 1.6) + rnd.uniform(-0.8, 0.8)
        last_x = x
        points.append((x, y))
    if rnd.random() < 0.55:
        overshoot = min(6.0, abs(distance) * 0.04)
        points.append((last_x + sign * rnd.uniform(2.0, overshoot), rnd.uniform(-1.0, 1.0)))
        points.append((end, rnd.uniform(-0.5, 0.5)))
    return points