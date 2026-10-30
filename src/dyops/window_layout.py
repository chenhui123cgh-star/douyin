"""把「跑到屏幕外 / 被压到后面 / 被最小化」的浏览器窗口搬回可见位置。

为什么需要：扫码登录和人工验证都必须让操作员真的点到那个窗口。Chromium 会记住
上次窗口位置，一旦出现下面任一情况，新窗口就落在用户看不见的地方，用鼠标也拖不
回来（现象就是「窗口搬不回来」）：

- 上次把窗口拖到了副屏，副屏拔掉/换分辨率后窗口坐标仍是旧值（甚至是负坐标）；
- 远程桌面、缩放比例变化导致窗口尺寸大于屏幕；
- 窗口被最小化后程序还在里面跑，用户在桌面上找不到它。

这里直接调 Win32 窗口 API 处理，**不经过 Playwright**：Playwright 的 Browser 对象
绑定在创建工作线程上，GUI 线程碰它会直接抛错，而这个功能必须能随时手动触发。

全部 API 都是「尽力而为」：调用失败只返回 0/False，绝不抛异常影响主流程。

实测踩坑（2026-10-30，真机窗口 API 对过）：
- **最小化窗口的坐标是 `-32000` 哨兵值**、尺寸退化成 160×28。既不能拿它
  `SetWindowPos`（会把窗口还原成屏幕外的一条），也不能用 `height > 80` 过滤
  （会被当成不存在，用户点「找回窗口」永远找不到）。
- **`ShowWindow(SW_RESTORE)` 是异步的**，紧跟着 `SetWindowPos` 打在仍最小化的
  窗口上不会生效；必须等 `IsIconic` 变假再摆位置。
- **最大化的窗口** `GetWindowRect` 比屏幕还大（本机 `-8,-8,1936,1048`），对它
  重设尺寸会覆盖掉「还原尺寸」，所以只置前、不动几何。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

# 窗口类名：Chromium / Chrome / Edge 都是这个（Edge 可能带后缀，用前缀匹配）
CHROMIUM_WINDOW_CLASS_PREFIX = "Chrome_WidgetWin"
# 只认这些标题里的窗口，避免把用户自己开着的普通 Chrome 也搬来搬去。
# 不要加 tiktok：那是国际版，本工具根本不会开，加进来只会误伤。
DEFAULT_TITLE_KEYWORDS: Tuple[str, ...] = (
    "抖音", "douyin", "Douyin", "DOUYIN",
    "验证码", "安全验证", "captcha", "Captcha",
)

SW_RESTORE = 9
SW_SHOW = 5
SWP_SHOWWINDOW = 0x0040
HWND_TOP = 0

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# 可见判据：窗口与虚拟屏幕的重叠区域小于这个尺寸，就认为用户根本点不到
MIN_VISIBLE_WIDTH = 160
MIN_VISIBLE_HEIGHT = 100
# 最小化窗口的哨兵坐标（Windows 用 -32000 表示「图标化位置」）
MINIMIZED_COORD = -30000


@dataclass
class WindowInfo:
    handle: int
    title: str
    left: int
    top: int
    width: int
    height: int
    minimized: bool = False
    visible: bool = True
    maximized: bool = False

    @property
    def rect(self) -> Tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)


# ------------------------------------------------------------------ 纯计算（可测）


def intersect_size(rect: Sequence[int], area: Sequence[int]) -> Tuple[int, int]:
    """两个矩形的重叠宽高；无重叠返回 (0, 0)。"""
    left, top, width, height = (int(v) for v in rect)
    aleft, atop, awidth, aheight = (int(v) for v in area)
    right = min(left + width, aleft + awidth)
    bottom = min(top + height, atop + aheight)
    overlap_width = max(0, right - max(left, aleft))
    overlap_height = max(0, bottom - max(top, atop))
    if overlap_width <= 0 or overlap_height <= 0:
        return (0, 0)
    return (overlap_width, overlap_height)


def is_reachable(rect: Sequence[int], virtual: Sequence[int], minimized: bool = False) -> bool:
    """窗口此刻是否能被用户点到（最小化、或几乎全在屏幕外 → 否）。"""
    if minimized:
        return False
    overlap = intersect_size(rect, virtual)
    return overlap[0] >= MIN_VISIBLE_WIDTH and overlap[1] >= MIN_VISIBLE_HEIGHT


def is_minimized_placeholder(rect: Sequence[int]) -> bool:
    """Windows 把最小化窗口的坐标写成 -32000 哨兵值，尺寸退化成 160×28。

    这种坐标不能直接拿去 SetWindowPos：会把「还原」变成「挪到屏幕外并缩成一条」。
    """
    left, top = int(rect[0]), int(rect[1])
    return left <= MINIMIZED_COORD or top <= MINIMIZED_COORD


def target_rect(
    screen: Sequence[int],
    width: int = 1180,
    height: int = 820,
    margin: int = 40,
) -> Tuple[int, int, int, int]:
    """在给定屏幕（宽, 高）里算一个完整可见、居中偏上的窗口矩形。"""
    screen_width, screen_height = (int(v) for v in screen)
    width = max(480, min(int(width), screen_width - margin * 2))
    height = max(360, min(int(height), screen_height - margin * 2))
    left = max(margin // 2, (screen_width - width) // 2)
    # 偏上一点：下方常常被任务栏/输入法挡住
    top = max(margin // 2, (screen_height - height) // 2 - margin)
    return (left, top, width, height)


def fit_rect(
    rect: Sequence[int],
    screen: Sequence[int],
    margin: int = 20,
    recenter: bool = False,
) -> Tuple[int, int, int, int]:
    """保持原尺寸，只把位置挪进屏幕内；尺寸本身就比屏幕大时才缩（绝不放大）。

    关键：**不要顺手改尺寸**。Playwright 的 viewport 是按窗口内区域算的，
    把窗口从 1456×988 改成 1180×820 会让页面重新布局，元素坐标全部变掉，
    后面的点击/截图就可能落到错位置。所以只在窗口比屏幕还大时才缩。
    """
    left, top, width, height = (int(v) for v in rect)
    screen_width, screen_height = (int(v) for v in screen)
    limit_width = max(320, screen_width - margin * 2)
    limit_height = max(240, screen_height - margin * 2)
    if width <= 0:
        width = limit_width
    if height <= 0:
        height = limit_height
    # 只缩不放：小窗口被「放大」同样会改掉页面布局
    width = min(width, limit_width)
    height = min(height, limit_height)
    if recenter:
        left = (screen_width - width) // 2
        top = (screen_height - height) // 2
    half = margin // 2
    left = min(max(left, half), max(half, screen_width - width - half))
    top = min(max(top, half), max(half, screen_height - height - half))
    return (left, top, width, height)


def visible_window_args(screen: Optional[Sequence[int]] = None) -> List[str]:
    """可见窗口的启动参数：让新窗口第一次就出现在屏幕内。

    为什么还要启动参数：CDP/SetWindowPos 只能处理「已经出现的窗口」，而 Chromium
    记住的旧位置会让它在启动瞬间就跑到屏幕外（用户在动画里根本看不到）。
    """
    rect = target_rect(screen or primary_screen())
    return ["--window-position={},{}".format(rect[0], rect[1]),
            "--window-size={},{}".format(rect[2], rect[3])]


# ------------------------------------------------------------------ Win32 封装


def _is_windows() -> bool:
    return sys.platform.startswith("win")


_USER32 = None


def _user32():
    """懒加载并声明参数/返回类型。

    不声明 `argtypes` 时 ctypes 会把 Python int 按 32 位 `c_int` 传，
    x64 上句柄一旦超过 2^31 就会被截断（作用到别的窗口或静默失败）。
    """
    global _USER32
    if _USER32 is not None:
        return _USER32
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    _USER32 = user32
    return user32


def primary_screen() -> Tuple[int, int]:
    """主屏分辨率（像素）；拿不到时退回 1920x1080。"""
    if not _is_windows():
        return (1920, 1080)
    try:
        user32 = _user32()
        width = int(user32.GetSystemMetrics(SM_CXSCREEN))
        height = int(user32.GetSystemMetrics(SM_CYSCREEN))
        if width > 0 and height > 0:
            return (width, height)
    except Exception:
        pass
    return (1920, 1080)


def virtual_screen() -> Tuple[int, int, int, int]:
    """整个虚拟桌面（多显示器合并）的 (left, top, width, height)。"""
    if not _is_windows():
        return (0, 0, 1920, 1080)
    try:
        user32 = _user32()
        left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if width > 0 and height > 0:
            return (left, top, width, height)
    except Exception:
        pass
    return (0, 0, 1920, 1080)


def _window_title(user32, handle: int) -> str:
    import ctypes

    length = int(user32.GetWindowTextLengthW(handle))
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 2)
    user32.GetWindowTextW(handle, buffer, length + 2)
    return buffer.value or ""


def _window_class(user32, handle: int) -> str:
    import ctypes

    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(handle, buffer, 256)
    return buffer.value or ""


def _window_rect(user32, handle: int) -> Tuple[int, int, int, int]:
    from ctypes import wintypes

    rect = wintypes.RECT()
    if not user32.GetWindowRect(handle, rect):
        return (0, 0, 0, 0)
    return (int(rect.left), int(rect.top),
            int(rect.right - rect.left), int(rect.bottom - rect.top))


def list_browser_windows(
    keywords: Optional[Iterable[str]] = None,
    include_all_chromium: bool = False,
) -> List[WindowInfo]:
    """列出属于本程序场景的 Chromium 窗口（抖音/验证页）。

    ``include_all_chromium=True`` 时不看标题，把所有可见 Chromium 窗口都列出来
    （仅在按标题找不到东西时作为兜底，正常不要用，会误伤用户自己的浏览器）。
    """
    if not _is_windows():
        return []
    wanted = tuple(keywords) if keywords is not None else DEFAULT_TITLE_KEYWORDS
    lowered = tuple(word.lower() for word in wanted)
    found: List[WindowInfo] = []
    try:
        import ctypes

        user32 = _user32()
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def collect(handle, _param):
            try:
                if not user32.IsWindow(handle):
                    return True
                # 先看类名（不发跨进程消息），再看标题：桌面窗口多时能省一半开销
                class_name = _window_class(user32, handle)
                if not class_name.startswith(CHROMIUM_WINDOW_CLASS_PREFIX):
                    return True
                title = _window_title(user32, handle)
                if not title:
                    return True
                if not include_all_chromium:
                    probe = title.lower()
                    if not any(word in probe for word in lowered):
                        return True
                left, top, width, height = _window_rect(user32, handle)
                found.append(
                    WindowInfo(
                        handle=int(handle),
                        title=title,
                        left=left,
                        top=top,
                        width=width,
                        height=height,
                        minimized=bool(user32.IsIconic(handle)),
                        visible=bool(user32.IsWindowVisible(handle)),
                        maximized=bool(user32.IsZoomed(handle)),
                    )
                )
            except Exception:
                pass
            return True

        callback = callback_type(collect)  # 持有引用，避免被 GC
        user32.EnumWindows(callback, 0)
    except Exception:
        return []
    # 无标题的、尺寸为 0 的（隐藏的 DevTools 等）不要。
    # 注意：**最小化的窗口**在 Windows 里坐标是 (-32000,-32000)、尺寸退化成
    # 160×28，高度判据不能写成 > 80，否则「被最小化的验证窗口」会被当成不存在，
    # 用户点「找回窗口」永远找不到它（实测 2026-10-30 踩到）。
    return [item for item in found if item.visible and item.width > 120 and item.height > 20]


def bring_to_front(handle: int) -> bool:
    """只置前，不动几何（给最大化窗口用的）。"""
    if not _is_windows():
        return False
    try:
        user32 = _user32()
        user32.BringWindowToTop(handle)
        try:
            user32.SetForegroundWindow(handle)
        except Exception:
            # 前台锁可能拒绝，位置已经没问题就够了
            pass
        return True
    except Exception:
        return False


def move_window(
    handle: int,
    rect: Sequence[int],
    restore_first: bool = True,
    foreground: bool = True,
) -> bool:
    """把指定窗口还原并摆到 rect，同时置前。"""
    if not _is_windows():
        return False
    try:
        user32 = _user32()
        if restore_first and user32.IsIconic(handle):
            user32.ShowWindow(handle, SW_RESTORE)
            _wait_restored(user32, handle)
        left, top, width, height = (int(v) for v in rect)
        # 不传 SWP_NOZORDER：HWND_TOP 只有在允许改 z 序时才生效，
        # 否则「置前」只剩 SetForegroundWindow，而它经常被前台锁拒绝。
        ok = bool(user32.SetWindowPos(handle, HWND_TOP, left, top, width, height, SWP_SHOWWINDOW))
        if foreground:
            try:
                user32.SetForegroundWindow(handle)
            except Exception:
                pass
        return ok
    except Exception:
        return False


def restore_window(handle: int, foreground: bool = True) -> bool:
    """只还原（不碰坐标）：给 -32000 哨兵坐标的最小化窗口用的。"""
    if not _is_windows():
        return False
    try:
        user32 = _user32()
        user32.ShowWindow(handle, SW_RESTORE)
        _wait_restored(user32, handle)
        if foreground:
            try:
                user32.SetForegroundWindow(handle)
            except Exception:
                pass
        return True
    except Exception:
        return False


def _wait_restored(user32, handle: int, timeout: float = 0.3) -> None:
    """等 SW_RESTORE 真正生效（它是异步投递的，紧接着 SetWindowPos 会打空）。"""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if not user32.IsIconic(handle):
                return
        except Exception:
            return
        time.sleep(0.02)


def _settle_window(user32, handle: int) -> Tuple[int, int, int, int]:
    """还原后重新读一次真实坐标（-32000 是哨兵值，不能直接用）。"""
    return _window_rect(user32, handle)


def _process_windows(keywords: Optional[Iterable[str]]) -> Tuple[int, bool]:
    """处理所有匹配窗口；返回 (处理数, 是否至少发现一个)。"""
    windows = list_browser_windows(keywords)
    if not windows:
        return (0, False)
    screen = primary_screen()
    virtual = virtual_screen()
    user32 = _user32()
    moved = 0
    for item in windows:
        if item.maximized:
            # 最大化窗口的 rect 比屏幕还大，重设尺寸会覆盖「还原尺寸」，只置前
            bring_to_front(item.handle)
            moved += 1
            continue
        if is_minimized_placeholder(item.rect) or item.minimized:
            # 最小化：先还原，再按还原后的真实坐标决定要不要挪
            restore_window(item.handle, foreground=False)
            rect = _settle_window(user32, item.handle)
        else:
            rect = item.rect
        if is_reachable(rect, virtual):
            # 位置本来就正常：只置前，不动坐标（否则每次点「找回窗口」都会重排）
            bring_to_front(item.handle)
        else:
            # 跑到屏幕外：保持原尺寸挪回屏幕内，绝不为「好看」而改尺寸
            move_window(item.handle, fit_rect(rect, screen, recenter=True))
        moved += 1
    return (moved, True)


def bring_windows_back(keywords: Optional[Iterable[str]] = None) -> int:
    """把所有「搬不回来」的浏览器窗口拉回主屏并置前；返回处理的窗口数。

    已经是正常可见的窗口**不动位置**（只置前），否则用户自己摆好的窗口每次都被重置。
    """
    if not _is_windows():
        return 0
    try:
        return _process_windows(keywords)[0]
    except Exception:
        return 0


def focus_verification_window(
    keywords: Optional[Iterable[str]] = None,
    wait_seconds: float = 0.0,
) -> bool:
    """新开的验证/登录窗口出现后调一次：位置不正就摆正，然后置前。

    ``wait_seconds`` > 0 时在该时间内**持续**处理：窗口从进程启动到真正出界面有
    0.3~1.5 秒延迟，只看第一眼会漏掉新窗口（也可能只看到上一个还开着的抖音窗口
    就以为完事了）。
    """
    if not _is_windows():
        return False
    import time

    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    found = False
    while True:
        try:
            if _process_windows(keywords)[1]:
                found = True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return found
        time.sleep(0.3)
