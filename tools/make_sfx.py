"""把 dist_nuitka\\run_app.dist 打包成单文件自解压 exe。

用法（项目根目录）：
    python tools\\make_sfx.py

产物：dist_nuitka\\抖鲸私信助手.exe
原理：tools\\launcher.exe + 压缩后的 run_app.dist（排除 data）拼接成一个文件，
      首次运行由 launcher 解压到 %LOCALAPPDATA%\\抖鲸私信助手\\app 再启动。
"""
from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "dist_nuitka" / "run_app.dist"
LAUNCHER = ROOT / "tools" / "launcher.exe"
OUT = ROOT / "dist_nuitka" / "抖鲸私信助手.exe"
PAYLOAD = ROOT / "dist_nuitka" / "_payload.zip"
SKIP_DIRS = {"data"}
# 未加壳版和加壳工程只用于重新加壳，不进分发包。
SKIP_FILES = {"run_app_orig.exe", "run_app_orig.exe.vmp"}

# 版本标记：launcher 用它对比「已解压版本」和「新 exe 版本」，
# 不一致才重新解压，否则升级后客户端会一直跑旧代码。
VERSION_MARKER = ".release_version"


def _payload_marker() -> str:
    """用 run_app.exe 的 SHA256 作升级标记。

    任何代码改动都会让加壳后的 exe 变，hash 随之变，从而触发重新解压；
    不再依赖 app_version（改代码不改版本号也不会漏升级）。
    """
    import hashlib

    exe = SRC / "run_app.exe"
    if not exe.is_file():
        return ""
    digest = hashlib.sha256()
    with open(exe, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


PRIVATE_KEY = ROOT / "data" / "release_signing_key.pem"


def _payload_signature() -> bytes:
    """给 run_app.exe 的 sha256 签名；私钥缺失直接报错，不产出无签名包。"""
    import base64
    import hashlib

    from cryptography.hazmat.primitives import serialization

    if not PRIVATE_KEY.is_file():
        raise SystemExit("缺少签名私钥：{}（不能产出未签名安装包）".format(PRIVATE_KEY))
    key = serialization.load_pem_private_key(PRIVATE_KEY.read_bytes(), password=None)
    exe = SRC / "run_app.exe"
    digest = hashlib.sha256(exe.read_bytes()).digest()
    return base64.b64encode(key.sign(digest))


def pack_payload() -> int:
    count = 0
    with zipfile.ZipFile(PAYLOAD, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for folder, dirs, files in os.walk(SRC):
            dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
            rel = os.path.relpath(folder, SRC)
            for name in files:
                if name in SKIP_FILES:
                    continue
                path = os.path.join(folder, name)
                arc = name if rel == "." else os.path.join(rel, name)
                archive.write(path, arc)
                count += 1
        # 版本标记随包：launcher 解压后它落在 app 目录，下次对比用。
        archive.writestr(VERSION_MARKER, _payload_marker())
        # 载荷签名：私钥签 sha256(run_app.exe)，launcher 用内置公钥验签。
        archive.writestr("_release.sig", _payload_signature())
    return count


def merge(stub: Path, payload: Path, out: Path) -> None:
    with open(stub, "rb") as handle, open(payload, "rb") as body, open(out, "wb") as target:
        shutil.copyfileobj(handle, target)
        shutil.copyfileobj(body, target, length=1024 * 1024)


def main() -> int:
    if not SRC.is_dir():
        print("找不到 %s，先跑一次 build_release.bat" % SRC)
        return 1
    if not LAUNCHER.is_file():
        print("找不到 %s" % LAUNCHER)
        return 1
    if PAYLOAD.exists():
        PAYLOAD.unlink()
    print("压缩 %s ..." % SRC)
    count = pack_payload()
    payload_mb = PAYLOAD.stat().st_size / 1024 / 1024
    print("payload: %d 个文件, %.1f MB" % (count, payload_mb))
    print("合并 launcher + payload ...")
    merge(LAUNCHER, PAYLOAD, OUT)
    PAYLOAD.unlink()
    print("完成: %s (%.1f MB)" % (OUT, OUT.stat().st_size / 1024 / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
