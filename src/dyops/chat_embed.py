"""把该账号的真实抖音私信页嵌进主窗口。

为什么不用 QWebEngineView：那是另一套内核，内核版本比项目自带的 Chromium 旧，
登录态要重新搬运 cookie、UA/UA-CH/视口指纹也和自动化不一致，反而更容易触发验证。
这里直接拉起项目自带的同一个 Chromium（kiosk + --app），复用该账号已有的 profile，
再用 Win32 SetParent 把它的窗口塞进 Qt 容器 —— 页面是真的、登录态是真的、指纹也一致。

已实测：嵌入后页面铺满容器、可滚动可输入；窗口变子窗口后不再出现在桌面顶层。
"""
from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable, List, Optional, Tuple

CHAT_URL = "https://www.douyin.com/chat"

_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_WS_SYSMENU = 0x00080000
_WS_POPUP = 0x80000000
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020


class _Api:
    """user32 的最小封装（只用标准库 ctypes，不引第三方依赖）。"""

    def __init__(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        u = self.user32
        u.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
        u.SetParent.restype = wintypes.HWND
        u.GetParent.argtypes = [wintypes.HWND]
        u.GetParent.restype = wintypes.HWND
        u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        u.SetWindowLongW.restype = wintypes.LONG
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = wintypes.LONG
        u.MoveWindow.argtypes = [
            wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL,
        ]
        u.MoveWindow.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        u.SetWindowPos.restype = wintypes.BOOL
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL

    # -- 直接转发，避免调用处写 self.user32.xxx 到处散着 ------------------
    def SetParent(self, hwnd: int, parent: Optional[int]) -> int:  # noqa: N802 - Win32 命名
        return int(self.user32.SetParent(
            wintypes.HWND(hwnd),
            wintypes.HWND(parent) if parent else None,
        ) or 0)

    def GetParent(self, hwnd: int) -> int:  # noqa: N802 - Win32 命名
        return int(self.user32.GetParent(wintypes.HWND(hwnd)) or 0)

    def GetWindowLongW(self, hwnd: int, index: int) -> int:  # noqa: N802 - Win32 命名
        return int(self.user32.GetWindowLongW(wintypes.HWND(hwnd), index))

    def SetWindowLongW(self, hwnd: int, index: int, value: int) -> int:  # noqa: N802
        return int(self.user32.SetWindowLongW(wintypes.HWND(hwnd), index, value))

    def MoveWindow(self, hwnd: int, x: int, y: int, width: int, height: int, repaint: bool) -> bool:  # noqa: N802
        return bool(self.user32.MoveWindow(
            wintypes.HWND(hwnd), x, y, width, height, bool(repaint)
        ))

    def SetWindowPos(self, hwnd: int, x: int, y: int, width: int, height: int, flags: int) -> bool:  # noqa: N802
        return bool(self.user32.SetWindowPos(
            wintypes.HWND(hwnd), wintypes.HWND(0), x, y, width, height, flags
        ))

    def chrome_windows(self) -> List[Tuple[int, bool, int, int, int, int]]:
        """枚举所有 Chrome 顶层窗口：(hwnd, 可见, left, top, 宽, 高)。"""
        out: List[Tuple[int, bool, int, int, int, int]] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):  # noqa: ANN001 - ctypes 回调
            cls = ctypes.create_unicode_buffer(128)
            self.user32.GetClassNameW(hwnd, cls, 128)
            if cls.value == "Chrome_WidgetWin_1":
                rect = wintypes.RECT()
                self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
                out.append((
                    hwnd, bool(self.user32.IsWindowVisible(hwnd)),
                    rect.left, rect.top,
                    rect.right - rect.left, rect.bottom - rect.top,
                ))
            return True

        self.user32.EnumWindows(callback_type(_cb), 0)
        return out


class ChatEmbed:
    """一个账号的嵌入窗口（kiosk Chromium + Win32 SetParent）。"""

    #: Chrome 顶部那条提示条的兜底高度（真实高度运行时实测，测不到才用这个）
    INFO_BAR_HEIGHT = 34
    #: 等窗口出现的上限（秒）
    START_TIMEOUT = 20.0

    def __init__(
        self,
        executable: Path,
        profile_dir: Path,
        url: str = CHAT_URL,
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.executable = Path(executable)
        self.profile_dir = Path(profile_dir)
        self.url = url
        self._log = logger or (lambda _m: None)
        self._api = _Api()
        self._offset = self.INFO_BAR_HEIGHT
        self._debug_port = 0
        self._process: Optional[subprocess.Popen] = None
        self._hwnd: Optional[int] = None
        self._host_hwnd: Optional[int] = None
        self._error = ""

    # ------------------------------------------------------------------ 状态
    @property
    def hwnd(self) -> Optional[int]:
        return self._hwnd

    @property
    def error(self) -> str:
        return self._error

    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    # ------------------------------------------------------------------ 启停
    def start(self) -> bool:
        """拉起 kiosk Chromium 并等窗口出现。成功返回 True。"""
        if self.is_running() and self._hwnd:
            return True
        if not self.executable.is_file():
            self._error = "未找到浏览器内核：{}".format(self.executable)
            return False
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        before = {item[0] for item in self._api.chrome_windows()}
        self._debug_port = self._free_port()
        args = [
            str(self.executable),
            "--kiosk",
            "--remote-debugging-port={}".format(self._debug_port),
            "--app={}".format(self.url),
            "--user-data-dir={}".format(self.profile_dir),
            "--no-first-run",
            "--no-default-browser-check",
            "--test-type",
            "--disable-features=Translate",
            # 先放在屏幕外，嵌进容器时再摆正：避免闪一下独立窗口
            "--window-position=-32000,-32000",
        ]
        try:
            self._process = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            self._error = "启动浏览器失败：{}".format(error)
            return False
        deadline = time.monotonic() + self.START_TIMEOUT
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                self._error = "浏览器启动后立即退出（profile 可能被其它任务占用）"
                return False
            fresh = [
                item for item in self._api.chrome_windows()
                if item[0] not in before and item[4] > 200 and item[5] > 200
            ]
            if fresh:
                # 兜底：优先挑「可见」且面积最大的那个
                fresh.sort(key=lambda item: (item[1], item[4] * item[5]), reverse=True)
                self._hwnd = fresh[0][0]
                self._measure_top_bar()
                return True
            time.sleep(0.25)
        self._error = "等待消息窗口超时（页面没打开）"
        return False

    def attach(self, host_hwnd: int, width: int, height: int) -> bool:
        """把浏览器窗口塞进 host_hwnd 并铺满。"""
        if not self._hwnd:
            self._error = "消息窗口尚未打开"
            return False
        if width <= 0 or height <= 0:
            return False
        api = self._api
        style = api.GetWindowLongW(self._hwnd, _GWL_STYLE)
        style = (style & ~_WS_POPUP & ~_WS_CAPTION & ~_WS_THICKFRAME & ~_WS_SYSMENU)
        api.SetWindowLongW(self._hwnd, _GWL_STYLE, style | _WS_CHILD | _WS_VISIBLE)
        api.SetParent(self._hwnd, host_hwnd)
        self._host_hwnd = host_hwnd
        moved = self._place(width, height)
        if api.GetParent(self._hwnd) != host_hwnd:
            self._error = "嵌入失败（SetParent 未生效），已退回独立窗口"
            api.SetParent(self._hwnd, None)
            return False
        return moved

    def resize(self, width: int, height: int) -> None:
        if self._hwnd and self._host_hwnd and width > 0 and height > 0:
            self._place(width, height)

    def detach(self) -> None:
        """从容器摘下来并挪出屏幕（不销毁，切回来秒显示、不用重登）。"""
        if not self._hwnd:
            return
        api = self._api
        api.SetParent(self._hwnd, None)
        style = api.GetWindowLongW(self._hwnd, _GWL_STYLE)
        api.SetWindowLongW(
            self._hwnd, _GWL_STYLE, (style | _WS_POPUP) & ~_WS_CHILD
        )
        api.SetWindowPos(
            self._hwnd, -32000, -32000, 1024, 768,
            _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        )
        self._host_hwnd = None

    def close(self) -> None:
        """关掉这个账号的浏览器进程（不留孤儿）。"""
        if self._process is not None:
            try:
                if self._process.poll() is None:
                    self._process.terminate()
                    try:
                        self._process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._process.kill()
            except Exception:  # noqa: BLE001 - 关不掉也不能抛给界面
                pass
        self._process = None
        self._hwnd = None
        self._host_hwnd = None

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _free_port() -> int:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def _measure_top_bar(self) -> None:
        """实测 Chrome 顶部提示条高度：outerHeight - innerHeight。

        kiosk 下没有系统边框，这个差值就是那条「仅用于自动测试」提示条的高度；
        写死像素在不同缩放/版本下会裁不干净（实测 32 裁不掉）。
        """
        try:
            from playwright.sync_api import sync_playwright
        except Exception:  # noqa: BLE001 - 没装 playwright 就用兜底值
            return
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.connect_over_cdp(
                    "http://127.0.0.1:{}".format(self._debug_port)
                )
                contexts = browser.contexts
                if not contexts or not contexts[0].pages:
                    return
                diff = contexts[0].pages[0].evaluate(
                    "() => Math.max(0, (window.outerHeight || 0) - (window.innerHeight || 0))"
                )
                if isinstance(diff, (int, float)) and 0 < diff < 200:
                    self._offset = int(diff)
                # 注意：不要调 browser.close()，CDP 连接下调它会真把浏览器关掉。
                # with 块退出时 pw.stop() 只断开连接，浏览器继续跑。
        except Exception:  # noqa: BLE001 - 量不到就沿用兜底值，不影响嵌入
            return

    def _place(self, width: int, height: int) -> bool:
        """摆正子窗口：向上偏移 INFO_BAR_HEIGHT 把 Chrome 自带提示条裁到容器外。"""
        if not self._hwnd:
            return False
        offset = self._offset
        api = self._api
        api.SetWindowPos(
            self._hwnd, 0, -offset, width, height + offset,
            _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        )
        api.MoveWindow(self._hwnd, 0, -offset, width, height + offset, True)
        return True
