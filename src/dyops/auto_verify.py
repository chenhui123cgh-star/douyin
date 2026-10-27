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
    "向右拖动",
    "完成验证",
    "安全验证",
    "请完成验证",
    "滑块验证",
    "验证码",
)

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
    "button",
)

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
    while attempts < max_attempts:
        if _stopped(stop_event):
            return AutoVerifyOutcome(False, "任务已停止", attempts)
        attempts += 1
        info = _locate_verify_frame(page)
        if info is None:
            return AutoVerifyOutcome(True, "验证码已不存在", attempts)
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
                    "自动验证：未识别到拼图滑块组件（可能是点选/短信/扫码验证），"
                    "不尝试自动处理。"
                )
            return AutoVerifyOutcome(False, "未识别到可拖动的拼图滑块", attempts)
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
        end_x = start[0] + gap_x
        if on_log:
            on_log(
                "自动验证：第 {} 次尝试，拖动距离约 {}px...".format(
                    attempts, int(round(abs(gap_x)))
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
        if _locate_verify_frame(page) is None:
            return AutoVerifyOutcome(True, "滑块验证通过", attempts)
        if on_log:
            on_log("自动验证：第 {} 次未通过，准备重试。".format(attempts))
        if _pause(random.uniform(1.2, 2.4), stop_event):
            return AutoVerifyOutcome(False, "任务已停止", attempts)
    return AutoVerifyOutcome(False, "多次尝试后仍未通过滑块验证", attempts)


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
    """返回包含验证码文本或验证 URL 的 frame；未找到返回 None。"""
    frames = []
    try:
        frames = list(page.frames)
    except (PlaywrightError, PlaywrightTimeoutError):
        return None
    for frame in frames:
        try:
            url = frame.url or ""
        except (PlaywrightError, PlaywrightTimeoutError):
            url = ""
        low = url.lower()
        if "captcha" in low or "verify" in low:
            return (frame, "url", url)
        try:
            body_text = frame.locator("body").inner_text(timeout=150)
        except (PlaywrightError, PlaywrightTimeoutError):
            continue
        if any(marker in body_text for marker in VERIFY_TEXT_MARKERS):
            return (frame, "text", url)
    return None


def _find_slider_parts(frame):
    """在 frame 内定位 背景图、滑块按钮、验证容器。

    返回 (bg_locator, handle_locator, container_locator)；任一关键元素缺失返回 None。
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

    handle_element = _first_visible(frame, HANDLE_SELECTORS)
    if handle_element is None:
        return None

    # 滑块手柄应当是一个小尺寸元素；若匹配到的按钮过大，改为按容器启发式查找
    try:
        box = handle_element.bounding_box()
        if box and box["width"] > 160:
            handle_element = _find_small_handle(frame, container)
    except (PlaywrightError, PlaywrightTimeoutError):
        handle_element = _find_small_handle(frame, container)
    if handle_element is None:
        return None

    return bg_element, handle_element, container


def _first_visible(frame, selectors: Tuple[str, ...]):
    for selector in selectors:
        try:
            locator = frame.locator(selector).first
            if locator.count() > 0 and locator.is_visible():
                return locator
        except (PlaywrightError, PlaywrightTimeoutError):
            continue
    return None


def _find_small_handle(frame, container) -> Optional[object]:
    """退化方案：在容器内找 20-110px 左右、位于下半区的小块元素。"""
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
                    return candidate
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
    except (PlaywrightError, PlaywrightTimeoutError):
        return None
    return None


def _locate_gap_x(page, bg_element, handle_element, on_log: Optional[VerifyLog]) -> Optional[float]:
    """匹配缺口，返回在页面坐标下需要拖动的水平距离。"""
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
        if bg_gray is None or piece_gray is None:
            return None
        bg_h, bg_w = bg_gray.shape
        piece_h, piece_w = piece_gray.shape
        if piece_h >= bg_h or piece_w >= bg_w:
            return None

        matched = _match_coarse_fine(bg_gray, piece_gray)
        if matched is None:
            return None
        gap_center_img, score = matched

        scale = 1.0
        try:
            if bg_w > 0:
                scale = float(bg_box["width"]) / float(bg_w)
        except (TypeError, ValueError, ZeroDivisionError):
            scale = 1.0
        if on_log:
            confidence = "较高" if score >= 0.5 else "较低"
            on_log(
                "自动验证：缺口匹配置信度{}（{:.2f}）。".format(confidence, score)
            )
        return gap_center_img * scale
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