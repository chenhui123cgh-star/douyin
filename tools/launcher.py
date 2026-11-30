"""AI客信通 自解压启动器。

exe 尾部附加一个 zip（完整 run_app.dist 目录），首次运行解压到
%LOCALAPPDATA%\\AI客信通\\app，之后直接启动 run_app.exe。

双击到主界面之间有一段「什么都不显示」的时间（校验 475MB 安装包 + 解压几百个
文件，实测 30~90 秒）。用户看不到任何反馈就会以为没反应，反复双击。所以这里
画一个原生 Win32 小窗（纯 ctypes，不带 tkinter 之类的大依赖）：
只显示一句「正在启动中…」+ 一条走动的进度条（不给用户看解压/百分比这类
技术细节）；校验/解压都在 worker 线程里跑，窗口一直能刷新、不抢焦点、不占任务栏。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import zipfile


APP_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local"),
    "AI客信通",
    "app",
)
# 旧版数据目录名（抖鲸私信助手），首次启动时自动迁移到 AI客信通
OLD_DATA_DIR_NAME = "抖鲸私信助手"
NEW_DATA_DIR_NAME = "AI客信通"
LOG = os.path.join(os.environ.get("TEMP") or ".", "dyops_launcher.log")
MARKER = "run_app.exe"
VERSION_MARKER = ".release_version"
# 载荷签名校验：make_sfx 打包时用私钥给 run_app.exe 的 sha256 签名，
# 这里用内置公钥验签；改包/换 exe 但没有私钥 → 验签失败，拒绝启动。
SIG_ENTRY = "_release.sig"
PAYLOAD_ENTRY = "run_app.exe"
PUBLIC_KEY_B64 = "R/GhqVBSnAiCUciQz1NqTnMJ72NWokT/EGQ+uEvvt/8="


def _log(message: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


def _candidates() -> list:
    seen = []
    for value in (sys.executable, sys.argv[0] if sys.argv else "", getattr(sys, "orig_argv", [""])[0] if getattr(sys, "orig_argv", None) else ""):
        if not value:
            continue
        path = os.path.abspath(value)
        if path not in seen:
            seen.append(path)
    return seen


# ---------------------------------------------------------------- Win32 签名
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.InvalidateRect.argtypes = [wt.HWND, wt.LPVOID, wt.BOOL]
user32.ValidateRect.argtypes = [wt.HWND, wt.LPVOID]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
user32.SetProcessDPIAware.argtypes = []
# 等主程序窗口出现用
ENUM_WND_PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [ENUM_WND_PROC, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int

gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreateSolidBrush.argtypes = [wt.DWORD]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.CreateFontW.restype = wt.HFONT
gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
    wt.DWORD, wt.LPCWSTR,
]
gdi32.SetTextColor.argtypes = [wt.HDC, wt.DWORD]
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
gdi32.SetDCBrushColor.argtypes = [wt.HDC, wt.DWORD]
gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
# FillRect / FrameRect / DrawTextW 都在 user32，不在 gdi32（写错会直接 AttributeError）
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.FrameRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]
# 圆角卡片与淡入所需
gdi32.CreatePen.restype = wt.HGDIOBJ
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.GetStockObject.restype = wt.HGDIOBJ
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.RoundRect.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int]
gdi32.CreateRoundRectRgn.restype = wt.HRGN
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int]
user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.DWORD, wt.BYTE, wt.DWORD]
kernel32.GetTickCount64.restype = ctypes.c_ulonglong
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.Sleep.argtypes = [wt.DWORD]

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002
NULL_BRUSH = 5
DT_CENTER = 0x0001
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_TIMER = 0x0113
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_APP_CLOSE = 0x8000 + 1
DT_LEFT = 0x0000
DT_RIGHT = 0x0002
DT_SINGLELINE = 0x0020
DT_VCENTER = 0x0004
TRANSPARENT = 1

WND_CLASS = "DyopsSetupProgress"
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    """ctypes.wintypes 里没有 WNDCLASSW，自己声明（lpfnWndProc 直接用回调类型）。"""

    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HANDLE),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte)]


gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFOHEADER), wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
gdi32.Arc.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.SetArcDirection.argtypes = [wt.HDC, ctypes.c_int]
gdi32.Ellipse.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT),
                                       ctypes.POINTER(wt.SIZE), wt.HDC,
                                       ctypes.POINTER(wt.POINT), wt.DWORD,
                                       ctypes.POINTER(BLENDFUNCTION), wt.DWORD]


class _Splash:
    """底部深色胶囊：半透明卡面 + 软阴影 + 橙色呼吸圆弧。

    分层窗口逐像素 alpha（UpdateLayeredWindow）：圆角与阴影都是我们自己算的
    alpha 蒙版，所以边缘平滑、没有 1bit 抠图的毛刺；不抢焦点、不占任务栏。
    """

    PS_SOLID = 0
    PS_NULL = 5

    PILL_W = 460
    PILL_H = 56
    RADIUS = 28
    MARGIN = 20                       # 四周留给阴影（必须 > SHADOW_SPREAD）
    WIDTH = PILL_W + MARGIN * 2
    HEIGHT = PILL_H + MARGIN * 2

    C_CARD = 0x00262421               # 卡片 #212426
    C_EDGE = 0x004C4741               # 顶部一道玻璃高光 #41474C
    C_TEXT = 0x00F5F3F2               # #F2F3F5
    C_TRACK = 0x00655F59              # 环底 #595F65
    C_ACCENT = 0x002F7AFF             # 品牌橙 #FF7A2F
    C_SHADOW = 0x00000000             # 阴影底色（黑）
    A_CARD = 236                      # 卡片不透明度
    A_SHADOW = 62                     # 阴影最大不透明度
    SHADOW_SPREAD = 18.0

    def __init__(self) -> None:
        self.hwnd = None
        self.text = "正在启动中，请稍等！"
        self.percent = -1
        self._t0 = kernel32.GetTickCount64()
        self._proc = WNDPROC(self._on_message)
        self._dc = None
        self._mem = None
        self._hbmp = None
        self._bits = None
        self._base_pm = b""           # 静态层（渐变/高光/环底/文案）预乘后的像素
        self._base_raw = b""          # 同一层的未预乘版本，供圆弧局部重绘
        self._mask = b""
        self._shape = b""             # 胶囊本体覆盖率，0 = 属于投影区域
        self._font = gdi32.CreateFontW(
            -14, 0, 0, 0, 500, 0, 0, 0, 0x86, 0, 0, 5, 0, "Microsoft YaHei UI"
        )
        self._br_card = gdi32.CreateSolidBrush(self.C_CARD)
        self._br_edge = gdi32.CreateSolidBrush(self.C_EDGE)
        self._br_black = gdi32.CreateSolidBrush(self.C_SHADOW)
        self._pen_ring = gdi32.CreatePen(self.PS_SOLID, 2, self.C_TRACK)
        self._pen_arc = gdi32.CreatePen(self.PS_SOLID, 2, self.C_ACCENT)

    # ---------------------------------------------------------------- 生命周期
    def show(self) -> None:
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = WND_CLASS
        wc.hbrBackground = None
        user32.RegisterClassW(ctypes.byref(wc))

        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        # 屏幕正中：用户要求不要停在"中间偏下"（底部会贴着任务栏，看着像被裁掉）。
        x = max(0, (screen_w - self.WIDTH) // 2)
        y = max(0, (screen_h - self.HEIGHT) // 2)
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
            WND_CLASS, "AI客信通", WS_POPUP | WS_VISIBLE,
            x, y, self.WIDTH, self.HEIGHT, None, None, hinst, None,
        )
        if not self.hwnd:
            return
        self._init_surface()
        self._build_mask()
        self._render()
        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        user32.SetTimer(self.hwnd, 1, 33, None)

    def _init_surface(self) -> None:
        self._dc = user32.GetDC(0)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = self.WIDTH
        bmi.biHeight = -self.HEIGHT
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits = ctypes.c_void_p()
        self._hbmp = gdi32.CreateDIBSection(
            self._dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
        )
        self._bits = bits
        self._mem = gdi32.CreateCompatibleDC(self._dc)
        gdi32.SelectObject(self._mem, self._hbmp)

    def _build_mask(self) -> None:
        """预先算出每个像素的不透明度：胶囊内部实心，外侧一圈软阴影。"""
        w, h, m = self.WIDTH, self.HEIGHT, self.MARGIN
        cx, cy = m + self.PILL_W / 2.0, m + self.PILL_H / 2.0
        hx, hy = self.PILL_W / 2.0 - self.RADIUS, self.PILL_H / 2.0 - self.RADIUS
        mask = bytearray(w * h)
        shape = bytearray(w * h)        # 只算胶囊本体的覆盖率，用来把阴影涂成纯黑
        offsets = (0.25, 0.75)          # 2x2 超采样，圆角边缘才不会有台阶
        spread = self.SHADOW_SPREAD
        card = float(self.A_CARD)
        shadow = float(self.A_SHADOW)
        radius = float(self.RADIUS)
        i = 0
        for y in range(h):
            for x in range(w):
                acc = 0.0
                cover = 0.0
                for oy in offsets:
                    dy = abs(y + oy - cy) - hy
                    dy2 = dy * dy if dy > 0 else 0.0
                    for ox in offsets:
                        dx = abs(x + ox - cx) - hx
                        dx = dx if dx > 0 else 0.0
                        d = (dx * dx + dy2) ** 0.5 - radius
                        if d <= 0.0:
                            acc += card
                            cover += 1.0
                        else:
                            t = d / spread
                            if t < 1.0:
                                acc += shadow * (1.0 - t) ** 2.6
                mask[i] = int(acc / 4.0 + 0.5)
                shape[i] = int(cover / 4.0 * 255.0 + 0.5)
                i += 1
        self._mask = bytes(mask)
        self._shape = bytes(shape)

    def update(self, text: str, percent: int = -1) -> None:
        # 文案固定，不给用户看解压/百分比这类技术细节。
        self.text = "正在启动中，请稍等！"

    def pump(self, seconds: float = 0.02) -> None:
        if not self.hwnd:
            time.sleep(seconds)
            return
        msg = wt.MSG()
        end = time.monotonic() + seconds
        while True:
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if time.monotonic() >= end:
                return
            kernel32.Sleep(8)

    def hide_soon(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_CLOSE, 0, 0)

    def close(self) -> None:
        if self.hwnd:
            user32.KillTimer(self.hwnd, 1)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
        for obj in (self._br_card, self._br_edge, self._br_black,
                    self._pen_ring, self._pen_arc, self._font):
            try:
                gdi32.DeleteObject(obj)
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._hbmp:
                gdi32.DeleteObject(self._hbmp)
            if self._mem:
                gdi32.DeleteDC(self._mem)
            if self._dc:
                user32.ReleaseDC(0, self._dc)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 绘制
    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            self._render()
            user32.ValidateRect(hwnd, None)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_TIMER:
            self._render()
            return 0
        if msg == WM_APP_CLOSE:
            user32.KillTimer(hwnd, 1)
            self.hwnd = None
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_CLOSE:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _arc(self, cx: float, cy: float, radius: float,
             start_deg: float, sweep_deg: float) -> None:
        a1 = math.radians(start_deg)
        a2 = math.radians(start_deg + sweep_deg)
        x1 = int(round(cx + radius * math.cos(a1)))
        y1 = int(round(cy + radius * math.sin(a1)))
        x2 = int(round(cx + radius * math.cos(a2)))
        y2 = int(round(cy + radius * math.sin(a2)))
        r = int(radius)
        gdi32.SetArcDirection(self._mem, 1)      # 顺时针
        gdi32.Arc(self._mem, int(cx) - r, int(cy) - r, int(cx) + r, int(cy) + r,
                  x1, y1, x2, y2)

    def _render(self) -> None:
        """每帧：先铺回预乘好的静态层，只重画会动的圆弧那一小块。"""
        if not (self.hwnd and self._mem and self._bits):
            return
        if not self._base_pm:
            self._build_base()
        size = self.WIDTH * self.HEIGHT * 4
        ctypes.memmove(self._bits.value, self._base_pm, size)
        self._draw_arc()
        self._submit()

    def _build_base(self) -> None:
        """画一次不动的部分（渐变 / 高光 / 环底 / 文案），预乘后缓存。"""
        mem = self._mem
        m = self.MARGIN

        # 上浅下深的竖向渐变：形状完全交给 alpha 蒙版表达，避免圆角描边锯齿
        brush = gdi32.GetStockObject(18)          # DC_BRUSH
        old_brush = gdi32.SelectObject(mem, brush)
        t_r, t_g, t_b = 0x2E, 0x31, 0x36          # 顶部 #36312E
        b_r, b_g, b_b = 0x1B, 0x1D, 0x20          # 底部 #201D1B
        rows = self.HEIGHT
        for y in range(rows):
            k = y / float(rows - 1)
            gdi32.SetDCBrushColor(mem, (int(t_r + (b_r - t_r) * k)
                                        | int(t_g + (b_g - t_g) * k) << 8
                                        | int(t_b + (b_b - t_b) * k) << 16))
            row = wt.RECT(0, y, self.WIDTH, y + 1)
            user32.FillRect(mem, ctypes.byref(row), brush)
        gdi32.SelectObject(mem, old_brush)

        # 顶部一道 1px 玻璃高光
        edge = wt.RECT(m + self.RADIUS, m + 1, m + self.PILL_W - self.RADIUS, m + 2)
        user32.FillRect(mem, ctypes.byref(edge), self._br_edge)

        # 左侧圆环底（圆弧每帧再叠上去）
        cx = m + 28.0
        cy = m + self.PILL_H / 2.0
        radius = 10.0
        old_pen = gdi32.SelectObject(mem, self._pen_ring)
        old_brush = gdi32.SelectObject(mem, gdi32.GetStockObject(NULL_BRUSH))
        gdi32.Ellipse(mem, int(cx - radius), int(cy - radius),
                      int(cx + radius), int(cy + radius))
        gdi32.SelectObject(mem, old_brush)
        gdi32.SelectObject(mem, old_pen)

        # 文案
        gdi32.SetBkMode(mem, TRANSPARENT)
        gdi32.SetTextColor(mem, self.C_TEXT)
        old_font = gdi32.SelectObject(mem, self._font)
        r = wt.RECT(m + 58, m, m + self.PILL_W - 24, m + self.PILL_H)
        user32.DrawTextW(mem, self.text, -1, ctypes.byref(r),
                         DT_LEFT | DT_SINGLELINE | DT_VCENTER)
        gdi32.SelectObject(mem, old_font)

        size = self.WIDTH * self.HEIGHT * 4
        # 圆弧那一小块每帧要从"未预乘"的原样重画，否则会二次预乘、越叠越暗
        self._base_raw = ctypes.string_at(self._bits.value, size)
        self._premultiply()
        self._base_pm = ctypes.string_at(self._bits.value, size)

    def _draw_arc(self) -> None:
        m = self.MARGIN
        cx = m + 28.0
        cy = m + self.PILL_H / 2.0
        radius = 10.0
        pad = 3
        x0 = int(cx - radius) - pad
        y0 = int(cy - radius) - pad
        x1 = int(cx + radius) + pad + 1
        y1 = int(cy + radius) + pad + 1
        self._restore_raw(x0, y0, x1, y1)
        elapsed = kernel32.GetTickCount64() - self._t0
        start_deg = (elapsed * 0.36) % 360.0
        sweep = 130.0 + 75.0 * math.sin(elapsed / 1400.0 * 2.0 * math.pi)
        old_pen = gdi32.SelectObject(self._mem, self._pen_arc)
        old_brush = gdi32.SelectObject(self._mem, gdi32.GetStockObject(NULL_BRUSH))
        self._arc(cx, cy, radius, start_deg, sweep)
        gdi32.SelectObject(self._mem, old_brush)
        gdi32.SelectObject(self._mem, old_pen)
        # GDI 画线会把 alpha 写成 0，这块必须重新套蒙版 + 预乘
        self._premultiply(x0, y0, x1, y1)

    def _restore_raw(self, x0: int, y0: int, x1: int, y1: int) -> None:
        """把指定矩形从静态层（未预乘版）拷回来。"""
        base = self._base_raw
        if not base:
            return
        w = self.WIDTH
        dst = self._bits.value
        for y in range(y0, y1):
            off = (y * w + x0) * 4
            n = (x1 - x0) * 4
            ctypes.memmove(dst + off, base[off:off + n], n)

    def _premultiply(self, x0: int = 0, y0: int = 0,
                     x1: int = -1, y1: int = -1) -> None:
        """套 alpha 蒙版并预乘（RGB × alpha）。

        UpdateLayeredWindow 要求源像素已是预乘格式：只改 alpha 不乘 RGB 时，
        透明区域的颜色会被 DWM 直接加到桌面上，表现为胶囊外一圈灰白矩形。
        """
        if x1 < 0:
            x1 = self.WIDTH
        if y1 < 0:
            y1 = self.HEIGHT
        w = self.WIDTH
        size = w * self.HEIGHT * 4
        data = bytearray(ctypes.string_at(self._bits.value, size))
        mask = self._mask
        shape = self._shape
        for y in range(y0, y1):
            row = y * w
            for x in range(x0, x1):
                i = (row + x) * 4
                a = mask[row + x]
                if shape[row + x] == 0:
                    # 投影区：RGB 必须是纯黑，预乘后才是"变暗"而不是"变亮"
                    data[i] = data[i + 1] = data[i + 2] = 0
                elif a == 0:
                    data[i] = data[i + 1] = data[i + 2] = 0
                elif a != 255:
                    data[i] = data[i] * a // 255
                    data[i + 1] = data[i + 1] * a // 255
                    data[i + 2] = data[i + 2] * a // 255
                data[i + 3] = a
        ctypes.memmove(self._bits.value, bytes(data), size)

    def _submit(self) -> None:
        blend = BLENDFUNCTION(0, 0, 255, 1)
        pt_src = wt.POINT(0, 0)
        sz = wt.SIZE(self.WIDTH, self.HEIGHT)
        user32.UpdateLayeredWindow(self.hwnd, None, None, ctypes.byref(sz),
                                   self._mem, ctypes.byref(pt_src), 0,
                                   ctypes.byref(blend), 2)


# ---------------------------------------------------------------- 解压 / 校验
def _extract(progress=None) -> None:
    os.makedirs(APP_DIR, exist_ok=True)
    root = os.path.abspath(APP_DIR)
    last_error = None
    for exe in _candidates():
        if not os.path.exists(exe):
            continue
        try:
            with zipfile.ZipFile(exe) as archive:
                infos = archive.infolist()
                total = sum(info.file_size for info in infos) or 1
                done = 0
                for info in infos:
                    target = os.path.abspath(os.path.join(root, info.filename))
                    # 防目录穿越：包里的路径必须落在 app 目录内
                    if target != root and not target.startswith(root + os.sep):
                        continue
                    if info.is_dir():
                        os.makedirs(target, exist_ok=True)
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with archive.open(info) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 256)
                    done += info.file_size
                    if progress is not None:
                        progress(min(99, done * 100 // total))
            _log("extracted from " + exe)
            return
        except (zipfile.BadZipFile, OSError) as error:
            last_error = error
            _log("bad zip %s: %s" % (exe, error))
    raise RuntimeError("no zip payload found: %s" % (last_error,))


def _payload_version(exe: str) -> str:
    """读 exe 尾部 zip 里的版本标记（不完整解压）。"""
    try:
        with zipfile.ZipFile(exe) as archive:
            return archive.read(VERSION_MARKER).decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001 - 旧包没有标记 / 读不到，按空处理
        return ""


def _installed_version() -> str:
    try:
        with open(os.path.join(APP_DIR, VERSION_MARKER), encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _verify_payload(exe: str) -> bool:
    """校验 exe 尾部 zip 里的载荷签名；失败返回 False（调用方拒绝启动）。"""
    try:
        import base64
        import hashlib

        # 只用本地纯 Python 的 Ed25519 验签：不引入 cryptography 整条依赖链，
        # 打包时少编译 70 多个 C 模块（本机 8GB 内存下这部分要 20 分钟以上）。
        # 等价性由 tools/_test_ed25519.py 对 cryptography 做差分测试保证。
        from ed25519_pure import verify as _ed25519_verify
    except Exception as error:  # noqa: BLE001 - 缺少验签实现时按失败处理，不能放行
        _log("verify import failed: {}".format(error))
        return False
    try:
        with zipfile.ZipFile(exe) as archive:
            signature = archive.read(SIG_ENTRY)
            payload = archive.read(PAYLOAD_ENTRY)
    except KeyError as error:
        _log("signature missing: {}".format(error))
        return False
    except Exception as error:  # noqa: BLE001 - 读取失败同样拒绝
        _log("signature read failed: {}".format(error))
        return False
    try:
        if not _ed25519_verify(
            base64.b64decode(PUBLIC_KEY_B64),
            base64.b64decode(signature),
            hashlib.sha256(payload).digest(),
        ):
            _log("payload signature invalid: digest mismatch")
            return False
        _log("payload signature ok")
        return True
    except Exception as error:  # noqa: BLE001 - 验签失败不放行
        _log("payload signature invalid: {}".format(error))
        return False


def _find_payload_exe() -> str:
    for exe in _candidates():
        if not os.path.exists(exe):
            continue
        try:
            with zipfile.ZipFile(exe):
                return exe
        except (zipfile.BadZipFile, OSError):
            continue
    return ""


def _app_running() -> bool:
    """app 目录里的主程序是否正在运行（升级时不能打断用户正在跑的任务）。"""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq run_app.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "run_app.exe" in (out.stdout or "")
    except Exception:  # noqa: BLE001 - 查不到就当没在跑
        return False


def _kill_orphan_browsers() -> None:
    """清理 app 目录下的孤儿 chrome 进程。

    上一版退出后 Playwright 的 chrome 子进程可能残留，占着 chrome.dll 让新版
    解压报 Permission denied（实测会卡成「双击没反应」）。按路径精确匹配，
    不误杀用户自己的浏览器。优先 wmic；Windows 11 已移除 wmic（实测 WinError 2），
    退回 PowerShell 按可执行文件路径过滤。
    """
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["wmic", "process", "where",
             "ExecutablePath like '%AppData%\\AI客信通\\app\\%'", "delete"],
            capture_output=True, timeout=25, creationflags=flag,
        )
        if result.returncode == 0:
            _log("orphan browsers cleaned (wmic)")
            return
        _log("wmic returned {}".format(result.returncode))
    except Exception as error:  # noqa: BLE001 - wmic 缺失就换 PowerShell
        _log("wmic unavailable: {}".format(error))
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.ExecutablePath -like '*\\app\\runtime\\browser\\*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=40, creationflags=flag,
        )
        _log("orphan browsers cleaned (powershell)")
    except Exception as error:  # noqa: BLE001 - 仍失败就交给解压失败的提示兜底
        _log("orphan cleanup failed: {}".format(error))


def _alert(title: str, message: str) -> None:
    """noconsole 启动器也要让用户看到提示，否则「双击没反应」无从排查。"""
    try:
        user32.MessageBoxW(None, message, title, 0x10)
    except Exception:  # noqa: BLE001
        pass


WM_GETTEXT = 0x000D
user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t,
                                       ctypes.c_void_p, wt.UINT, wt.UINT,
                                       ctypes.POINTER(ctypes.c_size_t)]
user32.SendMessageTimeoutW.restype = ctypes.c_size_t


def _window_title(hwnd, limit: int = 64) -> str:
    """读窗口标题，带 30ms 超时。

    直接 GetWindowTextW 会跨线程发消息：对方 UI 线程卡住时，调用方会被
    一直挂到对方恢复（实测 30~60 秒），启动提示跟着冻住。这里超时就放弃。
    """
    buffer = ctypes.create_unicode_buffer(limit)
    out = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(
        hwnd, WM_GETTEXT, limit, ctypes.cast(buffer, ctypes.c_void_p),
        0x0001 | 0x0002,      # SMTO_BLOCK | SMTO_ABORTIFHUNG
        30, ctypes.byref(out),
    )
    return buffer.value if ok else ""


def _main_window_shown(splash, pid: int = 0) -> bool:
    """主程序自己的大窗口是否已经可见（决定什么时候收起启动提示）。

    优先认我们自己拉起来的那个进程号，标题匹配只作兜底。
    """
    found = []

    def callback(hwnd, _lparam):
        try:
            if hwnd == splash.hwnd or not user32.IsWindowVisible(hwnd):
                return True
            rect = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            if rect.right - rect.left < 300 or rect.bottom - rect.top < 250:
                return True
            owner = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if pid and owner.value == pid:
                found.append(hwnd)
                return True
            if _window_title(hwnd) == "AI客信通":
                found.append(hwnd)
        except Exception:  # noqa: BLE001 - 枚举失败不影响启动
            pass
        return True

    user32.EnumWindows(ENUM_WND_PROC(callback), 0)
    return bool(found)


def _wait_main_window(splash, timeout: float = 45.0, pid: int = 0) -> bool:
    """等主程序真正画出窗口再收提示。

    旧实现只 sleep 1 秒就关，而主程序要 8~18 秒才建窗口，用户会觉得
    「提示一闪就没了」。这里轮询到窗口可见为止，超时也照常放行。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _main_window_shown(splash, pid):
            time.sleep(0.4)          # 让窗口画完第一帧再收提示
            return True
        splash.pump(0.15)
    _log("main window not visible after %.0fs" % timeout)
    return False


def _migrate_old_data_dir() -> None:
    """把旧数据目录（抖鲸私信助手）整体迁移到新目录（AI客信通）。

    只在旧目录存在、新目录不存在时执行一次；os.rename 同盘是秒级操作，
    不复制文件，profiles / chat-profiles / app\\data 全量数据都保留。
    迁移失败（如旧目录被占用）不阻塞启动，旧数据留在旧目录，下次再试。
    """
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    old = os.path.join(local, OLD_DATA_DIR_NAME)
    new = os.path.join(local, NEW_DATA_DIR_NAME)
    try:
        if os.path.isdir(old) and not os.path.exists(new):
            os.rename(old, new)
            _log("migrated data dir: %s -> %s" % (old, new))
    except OSError as error:
        _log("migrate data dir failed: %s" % error)


def _run(splash: "_Splash") -> int:
    """真正的启动逻辑（跑在 worker 线程里，主线程负责刷新进度窗）。"""
    _log("start executable=%s argv0=%s" % (sys.executable, sys.argv[0] if sys.argv else ""))
    _migrate_old_data_dir()
    target = os.path.join(APP_DIR, MARKER)

    splash.update("正在启动中…")
    payload_exe = _find_payload_exe()
    if payload_exe and not _verify_payload(payload_exe):
        _log("refused: payload signature invalid")
        splash.hide_soon()
        _alert(
            "文件校验失败",
            "安装包完整性校验未通过（文件可能被修改或损坏）。\n\n"
            "请从官方渠道重新下载完整安装包。\n\n"
            "详细日志：%TEMP%\\dyops_launcher.log",
        )
        return 4
    # 首次运行，或 payload 版本与已解压版本不一致 → 重新解压（升级）。
    # 解压只覆盖 payload 里的文件，data 目录不在 payload 里，自动保留。
    need_extract = not os.path.exists(target)
    if not need_extract and payload_exe:
        splash.update("正在启动中…")
        need_extract = _payload_version(payload_exe) != _installed_version()
    if need_extract:
        _log("extract needed (first=%s)" % (not os.path.exists(target)))
        # 旧版还在跑：不覆盖、不杀进程（杀进程会打断正在发的私信/采集）
        if _app_running():
            _log("refused: run_app.exe still running")
            splash.hide_soon()
            _alert(
                "程序正在运行",
                "检测到旧版本还在运行。\n\n"
                "请先用托盘菜单「退出程序」完全退出，再双击本文件更新。\n\n"
                "你的账号数据、发送记录都不会丢失。",
            )
            return 2
        splash.update("正在启动中…")
        _kill_orphan_browsers()
        splash.update("正在启动中…", 0)
        _log("extract start")
        try:
            _extract(progress=lambda pct: splash.update("正在启动中…", pct))
        except Exception as error:  # noqa: BLE001 - 失败要让人看得见
            _log("extract failed: {}".format(error))
            splash.hide_soon()
            _alert(
                "更新失败",
                "文件被占用，无法写入新版本。\n\n"
                "请在任务管理器里确认没有 run_app.exe / chrome.exe 在跑后重试。\n\n"
                "详细日志：%TEMP%\\dyops_launcher.log",
            )
            return 3
    if not os.path.exists(target):
        _log("missing target after extract")
        return 1
    splash.update("正在启动中…", 100)
    child = subprocess.Popen([target], cwd=APP_DIR, close_fds=True)
    _log("launched " + target)
    # 等主程序真的画出窗口再收提示（实测要 8~18 秒初始化 Qt/内核）
    _wait_main_window(splash, 45.0, child.pid)
    return 0


def main() -> int:
    splash = _Splash()
    try:
        splash.show()
    except Exception:  # noqa: BLE001 - 画不出窗口也不能拦住启动
        _log("splash failed: " + traceback.format_exc().splitlines()[0])

    result = {"code": 1, "done": False}

    def _worker() -> None:
        try:
            result["code"] = _run(splash)
        except Exception:  # noqa: BLE001
            _log(traceback.format_exc())
            result["code"] = 1
        finally:
            result["done"] = True

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    # 主线程只做一件事：让窗口有响应，直到 worker 收工
    while not result["done"]:
        splash.pump(0.03)
    try:
        splash.hide_soon()
        splash.pump(0.05)
        splash.close()
    except Exception:  # noqa: BLE001
        pass
    return int(result["code"])


if __name__ == "__main__":
    sys.exit(main())
