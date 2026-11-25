"""渲染方案6胶囊的三帧（含阴影留白），纵向拼图，仅用于肉眼核对。"""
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
rect = wt.RECT()
u.GetWindowRect(s.hwnd, ctypes.byref(rect))
print("window", rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

big = wt.RECT(rect.left - 16, rect.top - 16, rect.right + 16, rect.bottom + 16)

frames = []
for _ in range(3):
    for _ in range(14):
        s.pump(0.02)
    frames.append(grab(big))
s.close()

from PIL import Image

gap, pad = 16, 22
w, h = frames[0].width, frames[0].height
board = Image.new("RGB", (w + pad * 2, pad * 2 + h * 3 + gap * 2), (240, 241, 243))
y = pad
for f in frames:
    board.paste(f, (pad, y))
    y += h + gap
board.save("E:/抖鲸私信助手/_splash_v3.png")
print("saved", board.size)
