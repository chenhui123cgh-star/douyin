"""滑块验证码本地自动尝试（numpy 归一化互相关缺口识别 + 人类轨迹模拟）。

设计约束：
- 仅在显式开启时由上层调用；任何失败都返回 False，由上层走原有“人工验证”流程。
- 依赖只有 numpy + Pillow（解码截图），不用 OpenCV，便于打包成单 exe 控制体积。
- 不上传任何截图数据，识别全程在本机完成。
"""

from __future__ import annotations

import io
import math
import random
import time
from collections import deque
from typing import Callable, List, Optional, Tuple

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

try:  # pragma: no cover - 可选依赖
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view
    from PIL import Image

    _IMAGE_DEPS_AVAILABLE = True
    _IMAGE_DEPS_ERROR = ""
except Exception as _import_error:  # pragma: no cover
    np = None
    sliding_window_view = None
    Image = None
    _IMAGE_DEPS_AVAILABLE = False
    _IMAGE_DEPS_ERROR = str(_import_error)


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
    while attempts < max_attempts:
        if _stopped(stop_event):
            return AutoVerifyOutcome(False, "任务已停止", attempts)
        attempts += 1
        info = _locate_verify_frame(page)
        if info is None:
            return AutoVerifyOutcome(True, "验证码已自行消失", attempts)
        frame, _frame_id, _url = info
        if not _IMAGE_DEPS_AVAILABLE:
            return AutoVerifyOutcome(
                False,
                "缺少 numpy/Pillow 图像依赖，自动验证不可用",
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


def _locate_gap_x(page, bg_element, handle_element, on_log: Optional[VerifyLog]) -> Optional[float]:
    """匹配缺口，返回**滑块需要拖动的水平距离**（不是缺口坐标）。

    这里曾经直接返回缺口在背景图里的中心 x，于是 end_x = 滑块中心 + 缺口中心，
    每次都多拖了「滑块中心相对背景左边缘的偏移」（抖音是半个滑块宽，约 34px）。
    实测 A/B：多拖 2/6 通过，扣掉偏移 3/6 通过。所以现在统一换算成位移量。
    """
    if not _IMAGE_DEPS_AVAILABLE:
        return None
    try:
        bg_box = bg_element.bounding_box()
        handle_box = handle_element.bounding_box()
        if not bg_box or not handle_box:
            return None
        # 先把滑块从背景图上藏起来，避免模板匹配命中滑块自身
        _hide_handle(handle_element, True)
        try:
            bg_bytes = bg_element.screenshot()
        finally:
            _hide_handle(handle_element, False)
        piece_bytes = handle_element.screenshot()
        if not bg_bytes or not piece_bytes:
            return None

        bg_gray = _decode_gray(bg_bytes)
        piece_gray = _decode_gray(piece_bytes)
        piece_rgb = _decode_rgb(piece_bytes)
        if bg_gray is None or piece_gray is None or piece_rgb is None:
            return None
        bg_h, bg_w = bg_gray.shape
        piece_h, piece_w = piece_gray.shape
        if piece_h >= bg_h or piece_w >= bg_w:
            return None

        scale = 1.0
        try:
            if bg_w > 0:
                scale = float(bg_box["width"]) / float(bg_w)
        except (TypeError, ValueError, ZeroDivisionError):
            scale = 1.0

        # 关键：把滑块自己所占的那块从背景截图里抹掉。
        # 只把 handle 设成 visibility:hidden 是不够的——拼图块很多时候并不在
        # handle 元素里，截图上还留着它，模板于是命中「自己」，算出来的位移接近 0
        # （实测失败样本里 gap 全是 0.1~6px）。
        _erase_region(
            bg_gray,
            (handle_box["x"] - bg_box["x"]) / scale,
            (handle_box["y"] - bg_box["y"]) / scale,
            handle_box["width"] / scale,
            handle_box["height"] / scale,
        )

        # 滑块截图是白底（不是透明），白底会在匹配里占掉一半权重，把结果拉到
        # 亮区/平滑区去。这里把块外的像素填成块内均值：不贡献方差，也就不再干扰。
        body = _body_mask(piece_rgb)
        if int(body.sum()) < 600:
            if on_log:
                on_log("自动验证：滑块图里没找到有效图形，跳过本次尝试。")
            return None
        piece_filled = np.where(body, piece_gray, float(piece_gray[body].mean()))

        matched = _match_coarse_fine(bg_gray, piece_filled)
        if matched is None:
            return None
        gap_center_img, score = matched

        gap_center_css = gap_center_img * scale
        # 滑块中心相对背景左边缘的偏移（CSS 像素）
        start_offset = (handle_box["x"] + handle_box["width"] / 2.0) - bg_box["x"]
        distance = gap_center_css - start_offset
        if on_log:
            confidence = "较高" if score >= 0.5 else "较低"
            on_log(
                "自动验证：缺口匹配置信度{}（{:.2f}），定位缺口 x≈{:.0f}px，"
                "需拖动 {:.0f}px。".format(
                    confidence, score, gap_center_css, distance
                )
            )
        return distance
    except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError, RuntimeError):
        return None


def _decode_gray(data: bytes):
    """把 PNG 截图解码成 float32 灰度矩阵。"""
    try:
        with Image.open(io.BytesIO(data)) as image:
            gray = image.convert("L")
            return np.asarray(gray, dtype=np.float32)
    except Exception:
        return None


def _decode_rgb(data: bytes):
    try:
        with Image.open(io.BytesIO(data)) as image:
            return np.asarray(image.convert("RGB"), dtype=np.uint8)
    except Exception:
        return None


def _erase_region(gray, x: float, y: float, width: float, height: float) -> None:
    """把背景截图里的一块按左右两侧的颜色插值抹平（原地改写）。

    用来消掉「滑块自身」：否则模板匹配会命中它自己，算出的位移接近 0。
    """
    h, w = gray.shape
    x0 = int(max(0, min(w - 1, round(x))))
    y0 = int(max(0, min(h - 1, round(y))))
    x1 = int(max(x0 + 1, min(w, round(x + width))))
    y1 = int(max(y0 + 1, min(h, round(y + height))))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    left = gray[y0:y1, max(0, x0 - 2) : min(w, x0 + 1)]
    right = gray[y0:y1, max(0, x1 - 1) : min(w, x1 + 2)]
    if left.size == 0 and right.size == 0:
        return
    if left.size == 0:
        left = right
    if right.size == 0:
        right = left
    left_col = left.mean(axis=1, keepdims=True)
    right_col = right.mean(axis=1, keepdims=True)
    ramp = np.linspace(0.0, 1.0, x1 - x0).reshape(1, -1)
    gray[y0:y1, x0:x1] = left_col * (1.0 - ramp) + right_col * ramp


def _body_mask(rgb, white_threshold: int = 244):
    """把白底 flood fill 掉，返回拼图块本体的布尔 mask。

    Playwright 的元素截图会把透明背景合成成白色，So 模板里会有一大块 255。
    """
    if rgb is None or rgb.size == 0:
        return None
    near_white = (rgb >= white_threshold).all(axis=2)
    h, w = near_white.shape
    background = np.zeros((h, w), dtype=bool)
    queue = deque()
    for x in range(w):
        for y in (0, h - 1):
            if near_white[y, x] and not background[y, x]:
                background[y, x] = True
                queue.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if near_white[y, x] and not background[y, x]:
                background[y, x] = True
                queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and near_white[ny, nx] and not background[ny, nx]:
                background[ny, nx] = True
                queue.append((ny, nx))
    return ~background


def _ncc_map(array, template):
    """归一化互相关（NCC）匹配图，返回形状 (H-ph+1, W-pw+1)。"""
    template_h, template_w = template.shape
    array_h, array_w = array.shape
    if template_h > array_h or template_w > array_w:
        return None
    t_zero = template - template.mean()
    t_norm = float(np.sqrt((t_zero ** 2).sum()))
    if t_norm <= 1e-6:
        return None
    windows = sliding_window_view(array, (template_h, template_w))
    w_zero = windows - windows.mean(axis=(2, 3), keepdims=True)
    w_norm = np.sqrt((w_zero ** 2).sum(axis=(2, 3)))
    numerator = (w_zero * t_zero).sum(axis=(2, 3))
    with np.errstate(divide="ignore", invalid="ignore"):
        scores = numerator / np.maximum(w_norm * t_norm, 1e-6)
    return np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)


def _match_coarse_fine(array, template, factor: int = 4):
    """先降采样粗定位，再在全分辨率局部精修；返回 (缺口中心x, 分数)。"""
    array_h, array_w = array.shape
    template_h, template_w = template.shape

    def _full_search():
        scores = _ncc_map(array, template)
        if scores is None:
            return None
        index_y, index_x = np.unravel_index(int(np.argmax(scores)), scores.shape)
        return (index_x + template_w / 2.0, float(scores[index_y, index_x]))

    if min(array_h, array_w) < 160 or min(template_h, template_w) < factor * 2:
        return _full_search()

    coarse_h, coarse_w = array_h // factor, array_w // factor
    if coarse_h < 8 or coarse_w < 8:
        return _full_search()
    coarse = array[: coarse_h * factor, : coarse_w * factor].reshape(
        coarse_h, factor, coarse_w, factor
    ).mean(axis=(1, 3))

    piece_h, piece_w = max(1, template_h // factor), max(1, template_w // factor)
    if piece_h >= coarse_h or piece_w >= coarse_w:
        return _full_search()
    piece_coarse = template[: piece_h * factor, : piece_w * factor].reshape(
        piece_h, factor, piece_w, factor
    ).mean(axis=(1, 3))

    coarse_scores = _ncc_map(coarse, piece_coarse)
    if coarse_scores is None:
        return _full_search()
    coarse_y, coarse_x = np.unravel_index(int(np.argmax(coarse_scores)), coarse_scores.shape)
    approx_x = coarse_x * factor

    radius = factor * 3
    x_low = max(0, approx_x - radius)
    x_high = min(array_w - template_w, approx_x + radius)
    if x_high <= x_low:
        return (approx_x + template_w / 2.0, float(coarse_scores[coarse_y, coarse_x]))

    window = array[:, x_low : x_high + template_w]
    scores = _ncc_map(window, template)
    if scores is None:
        return (approx_x + template_w / 2.0, float(coarse_scores[coarse_y, coarse_x]))
    index_y, index_x = np.unravel_index(int(np.argmax(scores)), scores.shape)
    return (x_low + index_x + template_w / 2.0, float(scores[index_y, index_x]))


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