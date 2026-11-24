"""临时验证：新版启动器的进度窗是否正常显示 + 解压是否成功。

做法：造一个小载荷（签名用真私钥签，能过验签），拼到新编译的 launcher 后面，
在临时 LOCALAPPDATA 里跑一遍，期间截屏。
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = Path(r"E:/dyops_build/launcher_src/build_out/launcher_new.exe")
KEY = ROOT / "data" / "release_signing_key.pem"


def build_case(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    project = ROOT.parent.name  # 占位
    payload_zip = base / "payload.zip"
    dummy_exe = os.urandom(1024) * 8
    with zipfile.ZipFile(payload_zip, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("run_app.exe", dummy_exe)
        archive.writestr(".release_version", "test-version-1")
        # 30 个 1MB 文件，让解压耗时足够看到进度条
        for i in range(30):
            archive.writestr("runtime/blob_%02d.bin" % i, os.urandom(1024 * 1024))
        from cryptography.hazmat.primitives import serialization

        key = serialization.load_pem_private_key(KEY.read_bytes(), password=None)
        archive.writestr("_release.sig", base64.b64encode(key.sign(hashlib.sha256(dummy_exe).digest())))
    exe = base / "setup_test.exe"
    with open(LAUNCHER, "rb") as stub, open(payload_zip, "rb") as body, open(exe, "wb") as out:
        shutil.copyfileobj(stub, out)
        shutil.copyfileobj(body, out)
    return exe


def shot(path: Path, rect) -> None:
    from PIL import Image

    u = ctypes.windll.user32
    g = ctypes.windll.gdi32
    x, y, w, h = rect
    hdc = u.GetDC(0)
    mdc = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    g.SelectObject(mdc, bmp)
    g.BitBlt(mdc, 0, 0, w, h, hdc, x, y, 0x00CC0020)

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    bi = BIH()
    bi.biSize = ctypes.sizeof(BIH)
    bi.biWidth = w
    bi.biHeight = -h
    bi.biPlanes = 1
    bi.biBitCount = 32
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    g.DeleteObject(bmp)
    g.DeleteDC(mdc)
    u.ReleaseDC(0, hdc)


def main() -> int:
    import tempfile

    base = Path(tempfile.mkdtemp(prefix="dyops_setup_test_"))
    exe = build_case(base)
    local = base / "localappdata"
    local.mkdir()
    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(local)
    print("test exe:", exe, exe.stat().st_size, flush=True)
    proc = subprocess.Popen([str(exe)], env=env, cwd=str(base))
    # 窗口在屏幕正中偏上：430x140，y≈1080*0.33
    rect = (745, 356, 430, 140)
    frames = []
    for i in range(14):
        time.sleep(0.18)
        path = base / ("shot_%02d.png" % i)
        shot(path, rect)
        frames.append(path)
    code = proc.wait(timeout=120)
    print("exit code:", code, flush=True)
    target = local / "抖鲸私信助手" / "app"
    files = list(target.rglob("*")) if target.exists() else []
    print("extracted entries:", len([f for f in files if f.is_file()]), flush=True)
    print("frames:", frames[3], frames[8], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
