"""把启动卡片在三个动画相位上各画一帧，纵向拼接成一张图（仅用于肉眼核对）。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import launcher  # noqa: E402

u = ctypes.windll.user32
g = ctypes.windll.gdi32

u.GetDC.restype = wt.HDC
u.GetDC.argtypes = [wt.HWND]
g.CreateCompatibleDC.restype = wt.HDC
g.CreateCompatibleDC.argtypes = [wt.HDC]
g.CreateCompatibleBitmap.restype = wt.HBITMAP
g.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
g.SelectObject.restype = wt.HGDIOBJ
g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
g.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                     wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]


class BIH(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


g.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, wt.LPVOID,
                        ctypes.POINTER(BIH), wt.UINT]


def grab(rect):
    from PIL import Image

    w, h = rect.right - rect.left, rect.bottom - rect.top
    hdc = u.GetDC(0)
    mem = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    g.SelectObject(mem, bmp)
    g.BitBlt(mem, 0, 0, w, h, hdc, rect.left, rect.top, 0x00CC0020)
    bi = BIH()
    bi.biSize = ctypes.sizeof(BIH)
    bi.biWidth, bi.biHeight = w, -h
    bi.biPlanes, bi.biBitCount = 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    g.DeleteObject(bmp)
    g.DeleteDC(mem)
    u.ReleaseDC(0, hdc)
    return img


s = launcher._Splash()
s.show()
for _ in range(25):
    s.pump(0.02)
s._alpha = 255
u.SetLayeredWindowAttributes(s.hwnd, 0, 255, launcher.LWA_ALPHA)

rect = wt.RECT()
u.GetWindowRect(s.hwnd, ctypes.byref(rect))
print("window", rect.right - rect.left, rect.bottom - rect.top)

frames = []
for phase in (0.12, 0.45, 0.78):
    # 直接改 _phase 会被 WM_TIMER 覆盖，改成把起点往前挪，让 timer 算出的相位就是目标值
    now = launcher.kernel32.GetTickCount64()
    s._t0 = now - int(phase * s.CYCLE_MS)
    u.InvalidateRect(s.hwnd, None, True)
    for _ in range(6):
        s.pump(0.02)
    frames.append(grab(rect))
s.close()

from PIL import Image

gap, pad = 14, 18
w = frames[0].width
total_h = pad * 2 + frames[0].height * len(frames) + gap * (len(frames) - 1)
board = Image.new("RGB", (w + pad * 2, total_h), (233, 236, 240))
y = pad
for f in frames:
    board.paste(f, (pad, y))
    y += f.height + gap
board.save("E:/抖鲸私信助手/_splash_v2.png")
print("saved", board.size)
