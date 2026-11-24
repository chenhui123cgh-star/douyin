"""抖鲸私信助手 自解压启动器。

exe 尾部附加一个 zip（完整 run_app.dist 目录），首次运行解压到
%LOCALAPPDATA%\\抖鲸私信助手\\app，之后直接启动 run_app.exe。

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
    "抖鲸私信助手",
    "app",
)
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


class _Splash:
    """圆角启动卡片：徽标 + 应用名 + 一句状态 + 光带进度，不抢焦点、不占任务栏。"""

    WIDTH = 400
    HEIGHT = 100
    RADIUS = 14
    # COLORREF = 0x00BBGGRR
    C_BG = 0x00FFFFFF
    C_BORDER = 0x00E9E4E1
    C_TITLE = 0x0029231F
    C_SUB = 0x0099908A
    C_TRACK = 0x00F4F2F0
    C_ACCENT = 0x001A6EEB      # #EB6E1A 品牌橙
    DC_BRUSH = 18
    PS_SOLID = 0
    PS_NULL = 5  # PS_NULL 是 5；写 8 会让 CreatePen 失败并回退成默认黑笔
    CYCLE_MS = 1500

    def __init__(self) -> None:
        self.hwnd = None
        self.text = "正在启动中"
        self.percent = -1
        self._phase = 0.0
        self._alpha = 0
        self._t0 = kernel32.GetTickCount64()
        self._proc = WNDPROC(self._on_message)
        self._font_title = gdi32.CreateFontW(
            -15, 0, 0, 0, 600, 0, 0, 0, 0x86, 0, 0, 5, 0, "Microsoft YaHei UI"
        )
        self._font_sub = gdi32.CreateFontW(
            -12, 0, 0, 0, 400, 0, 0, 0, 0x86, 0, 0, 5, 0, "Microsoft YaHei UI"
        )
        self._font_logo = gdi32.CreateFontW(
            -15, 0, 0, 0, 700, 0, 0, 0, 0x86, 0, 0, 5, 0, "Microsoft YaHei UI"
        )
        self._br_white = gdi32.CreateSolidBrush(self.C_BG)
        self._br_border = gdi32.CreateSolidBrush(self.C_BORDER)
        self._br_accent = gdi32.CreateSolidBrush(self.C_ACCENT)
        self._br_track = gdi32.CreateSolidBrush(self.C_TRACK)

    # ---------------------------------------------------------------- 生命周期
    def show(self) -> None:
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001 - 老系统没有这个 API
            pass
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = WND_CLASS
        wc.hbrBackground = self._br_white
        user32.RegisterClassW(ctypes.byref(wc))
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        x = max(0, (screen_w - self.WIDTH) // 2)
        y = max(0, int(screen_h * 0.33))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
            WND_CLASS, "抖鲸私信助手", WS_POPUP | WS_VISIBLE,
            x, y, self.WIDTH, self.HEIGHT, None, None, hinst, None,
        )
        if self.hwnd:
            radius = self.RADIUS * 2
            region = gdi32.CreateRoundRectRgn(0, 0, self.WIDTH + 1, self.HEIGHT + 1,
                                              radius, radius)
            if region:
                user32.SetWindowRgn(self.hwnd, region, True)
            user32.SetLayeredWindowAttributes(self.hwnd, 0, 0, LWA_ALPHA)
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            user32.SetTimer(self.hwnd, 1, 33, None)

    def update(self, text: str, percent: int = -1) -> None:
        """worker 线程调用：只改状态 + 请求重绘，绝不在这里碰消息循环。"""
        self.text = text
        self.percent = percent
        if self.hwnd:
            user32.InvalidateRect(self.hwnd, None, True)

    def pump(self, seconds: float = 0.02) -> None:
        """主线程心跳：处理窗口消息，worker 干活时窗口保持响应。"""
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
        """让拥有窗口的线程自己收掉窗口（DestroyWindow 不能跨线程调）。"""
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_CLOSE, 0, 0)

    def close(self) -> None:
        if self.hwnd:
            user32.KillTimer(self.hwnd, 1)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
        for obj in (self._br_white, self._br_border, self._br_accent,
                    self._br_track, self._font_title, self._font_sub,
                    self._font_logo):
            try:
                gdi32.DeleteObject(obj)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 绘制
    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            self._paint(hwnd)
            user32.ValidateRect(hwnd, None)
            return 0
        if msg == WM_TIMER:
            now = kernel32.GetTickCount64()
            self._phase = ((now - self._t0) % self.CYCLE_MS) / float(self.CYCLE_MS)
            if self._alpha < 255:
                self._alpha = min(255, self._alpha + 45)
                user32.SetLayeredWindowAttributes(hwnd, 0, self._alpha, LWA_ALPHA)
            user32.InvalidateRect(hwnd, None, True)
            return 0
        if msg == WM_APP_CLOSE:
            user32.KillTimer(hwnd, 1)
            self.hwnd = None
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_CLOSE:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _paint(self, hwnd) -> None:
        hdc = user32.GetDC(hwnd)
        if not hdc:
            return
        mem = None
        bmp = None
        try:
            mem = gdi32.CreateCompatibleDC(hdc)
            bmp = gdi32.CreateCompatibleBitmap(hdc, self.WIDTH, self.HEIGHT)
            gdi32.SelectObject(mem, bmp)
            full = wt.RECT(0, 0, self.WIDTH, self.HEIGHT)
            user32.FillRect(mem, ctypes.byref(full), self._br_white)

            # 1px 圆角描边：给白卡片一道浅边，跟桌面分开
            pen = gdi32.CreatePen(self.PS_SOLID, 1, self.C_BORDER)
            old_pen = gdi32.SelectObject(mem, pen)
            old_brush = gdi32.SelectObject(mem, gdi32.GetStockObject(NULL_BRUSH))
            gdi32.RoundRect(mem, 0, 0, self.WIDTH, self.HEIGHT,
                            self.RADIUS * 2, self.RADIUS * 2)
            gdi32.SelectObject(mem, old_brush)
            gdi32.SelectObject(mem, old_pen)
            gdi32.DeleteObject(pen)

            gdi32.SetBkMode(mem, TRANSPARENT)

            # 徽标：品牌色圆角方块 + 白色「鲸」字
            null_pen = gdi32.CreatePen(self.PS_NULL, 0, 0)
            old_pen = gdi32.SelectObject(mem, null_pen)
            old_brush = gdi32.SelectObject(mem, self._br_accent)
            gdi32.RoundRect(mem, 20, 22, 50, 52, 20, 20)
            gdi32.SelectObject(mem, old_brush)
            gdi32.SelectObject(mem, old_pen)
            gdi32.DeleteObject(null_pen)

            gdi32.SetTextColor(mem, 0x00FFFFFF)
            old_font = gdi32.SelectObject(mem, self._font_logo)
            r = wt.RECT(20, 22, 50, 52)
            user32.DrawTextW(mem, "鲸", -1, ctypes.byref(r),
                             DT_CENTER | DT_SINGLELINE | DT_VCENTER)
            gdi32.SelectObject(mem, old_font)

            gdi32.SetTextColor(mem, self.C_TITLE)
            old_font = gdi32.SelectObject(mem, self._font_title)
            r = wt.RECT(62, 18, self.WIDTH - 20, 42)
            user32.DrawTextW(mem, "抖鲸私信助手", -1, ctypes.byref(r),
                             DT_LEFT | DT_SINGLELINE | DT_VCENTER)
            gdi32.SelectObject(mem, old_font)

            gdi32.SetTextColor(mem, self.C_SUB)
            old_font = gdi32.SelectObject(mem, self._font_sub)
            r = wt.RECT(62, 42, self.WIDTH - 20, 62)
            user32.DrawTextW(mem, self.text, -1, ctypes.byref(r),
                             DT_LEFT | DT_SINGLELINE | DT_VCENTER)
            gdi32.SelectObject(mem, old_font)

            # 进度：胶囊槽 + 一条两端渐隐的光带横向扫过（无硬边、无跳变）
            bar_l, bar_r, bar_t, bar_b = 20, self.WIDTH - 20, 74, 82
            null_pen = gdi32.CreatePen(self.PS_NULL, 0, 0)
            old_pen = gdi32.SelectObject(mem, null_pen)
            old_brush = gdi32.SelectObject(mem, self._br_track)
            gdi32.RoundRect(mem, bar_l, bar_t, bar_r, bar_b, 8, 8)
            gdi32.SelectObject(mem, old_brush)
            gdi32.SelectObject(mem, old_pen)

            seg = 120.0
            start = bar_l - seg + self._phase * ((bar_r - bar_l) + seg)
            brush = gdi32.GetStockObject(self.DC_BRUSH)
            old_brush = gdi32.SelectObject(mem, brush)
            tr, tg, tb = 0xF2, 0xF3, 0xF5          # 槽底色
            ar, ag, ab = 0xEB, 0x6E, 0x1A          # 品牌橙
            x = int(start)
            while x < start + seg:
                left = max(x, bar_l + 3)
                right = min(x + 2, bar_r - 3)
                if right > left:
                    t = max(0.0, min(1.0, (x + 1 - start) / seg))
                    # 两端线性渐隐、中段实心，看着像一束光扫过去
                    if t < 0.22:
                        k = t / 0.22
                    elif t > 0.78:
                        k = (1.0 - t) / 0.22
                    else:
                        k = 1.0
                    k = k ** 0.75
                    # 扫到槽两端时溶解掉，避免出现被硬切的断口
                    edge = min(1.0, (left - bar_l) / 18.0, (bar_r - right) / 18.0)
                    k *= max(0.0, edge)
                    color = (int(tr + (ar - tr) * k)
                             | int(tg + (ag - tg) * k) << 8
                             | int(tb + (ab - tb) * k) << 16)
                    gdi32.SetDCBrushColor(mem, color)
                    part = wt.RECT(left, bar_t + 1, right, bar_b - 1)
                    user32.FillRect(mem, ctypes.byref(part), brush)
                x += 2
            gdi32.SelectObject(mem, old_brush)
            gdi32.DeleteObject(null_pen)

            gdi32.BitBlt(hdc, 0, 0, self.WIDTH, self.HEIGHT, mem, 0, 0, 0x00CC0020)
        finally:
            if bmp:
                gdi32.DeleteObject(bmp)
            if mem:
                gdi32.DeleteDC(mem)
            user32.ReleaseDC(hwnd, hdc)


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

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception as error:  # noqa: BLE001 - 缺少密码库时按失败处理，不能放行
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
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY_B64))
        public_key.verify(base64.b64decode(signature), hashlib.sha256(payload).digest())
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
             "ExecutablePath like '%AppData%\\抖鲸私信助手\\app\\%'", "delete"],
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


def _run(splash: "_Splash") -> int:
    """真正的启动逻辑（跑在 worker 线程里，主线程负责刷新进度窗）。"""
    _log("start executable=%s argv0=%s" % (sys.executable, sys.argv[0] if sys.argv else ""))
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
    subprocess.Popen([target], cwd=APP_DIR, close_fds=True)
    _log("launched " + target)
    # 主程序自己还要初始化 Qt/内核（实测 8~18 秒才出窗口），这里多停 1 秒
    # 让「正在启动主程序」被看见，别有 0.1 秒闪一下就没了的突兀感。
    time.sleep(1.0)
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
