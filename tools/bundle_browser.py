"""把完整 Chromium 内核拷进 `runtime/browser/`，随程序一起打包。

为什么需要这一步：
Playwright 默认把浏览器下到 `%LOCALAPPDATA%\\ms-playwright`，那是**开发机上的缓存**。
用户机器上不一定有，也不会因为我们打包 exe 就自动出现，所以必须把内核抄进产物目录。
参考的同类软件（迪迦抖音综合）也是这么做的：它自己目录下带一份 `browsers/chromium-1200`（387 MB）。

为什么放在 `runtime/browser` 而不是直接改 `PLAYWRIGHT_BROWSERS_PATH`：
- 不写用户 `%LOCALAPPDATA%`，不污染、不覆盖用户已有的 Playwright 缓存；
- 不碰用户自己安装的 Chrome / Edge，三条路径完全独立；
- 目录就在 exe 旁边，卸载=删目录，不留残渣。

用法：
    python tools/bundle_browser.py            # 从本机缓存拷（已存在且版本一致则跳过）
    python tools/bundle_browser.py --force    # 强制重拷
    python tools/bundle_browser.py --source <chrome-win64 目录或 chrome.exe>
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET_DIR = PROJECT_ROOT / "runtime" / "browser" / "chrome-win64"
VERSION_STAMP = PROJECT_ROOT / "runtime" / "browser" / "VERSION"

# 只保留这几种语言的 pak，其余 200 多个语言包能省约 38 MB。
KEEP_LOCALES = {"zh-CN.pak", "zh-TW.pak", "en-US.pak", "en-GB.pak"}

# 这些是安装器/调试用的可执行文件，运行内核用不到。
SKIP_FILES = {"setup.exe", "elevated_tracing_service.exe", "elevation_service.exe"}


def playwright_cache_root() -> Path:
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""
    if base:
        return Path(base)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "ms-playwright"


def find_source() -> Path | None:
    """从本机 Playwright 缓存里挑 revision 最大的完整 Chromium（排除 headless_shell）。"""
    root = playwright_cache_root()
    if not root.is_dir():
        return None
    best_revision, best = -1, None
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        match = re.fullmatch(r"chromium-(\d+)", entry.name)
        if not match:
            continue
        revision = int(match.group(1))
        for sub in ("chrome-win64", "chrome-win"):
            candidate = entry / sub
            if (candidate / "chrome.exe").is_file() and revision > best_revision:
                best_revision, best = revision, candidate
    return best


def read_exe_version(executable: Path) -> str:
    """读 chrome.exe 的 PE 版本资源；读不到就看同目录的 `<version>.manifest`。"""
    try:
        import ctypes
        from ctypes import wintypes

        size = ctypes.windll.version.GetFileVersionInfoSizeW(str(executable), None)
        if size:
            buffer = ctypes.create_string_buffer(size)
            if ctypes.windll.version.GetFileVersionInfoW(str(executable), 0, size, buffer):
                pointer = ctypes.c_void_p()
                length = wintypes.UINT()
                if ctypes.windll.version.VerQueryValueW(
                    buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
                ) and pointer and length.value:
                    raw = ctypes.string_at(pointer, length.value)
                    if len(raw) >= 16:
                        ms = int.from_bytes(raw[8:12], "little")
                        ls = int.from_bytes(raw[12:16], "little")
                        parts = (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
                        if any(parts):
                            return ".".join(str(value) for value in parts)
    except Exception:
        pass
    for manifest in executable.parent.glob("*.manifest"):
        head = manifest.name.split(".")[0]
        if head.isdigit():
            return manifest.name[: -len(".manifest")]
    return ""


def copy_tree(source: Path, force: bool) -> int:
    """拷 chrome-win64；返回拷贝的文件数（0 表示跳过）。"""
    version = read_exe_version(source / "chrome.exe")
    if not force and (TARGET_DIR / "chrome.exe").is_file():
        existing = VERSION_STAMP.read_text(encoding="utf-8").strip() if VERSION_STAMP.is_file() else ""
        if existing and existing == version:
            print("[skip] 已存在同版本内核 {}，加 --force 可强制重拷".format(version or "未知"))
            return 0
        print("[warn] 已存在内核版本 {} 与源 {} 不一致，重新拷贝".format(existing or "未知", version))

    if TARGET_DIR.exists():
        shutil.rmtree(TARGET_DIR)
    TARGET_DIR.mkdir(parents=True, exist_ok=True)

    copied = 0
    for item in source.iterdir():
        target = TARGET_DIR / item.name
        if item.is_dir():
            if item.name == "locales":
                target.mkdir(parents=True, exist_ok=True)
                for pak in item.iterdir():
                    if pak.is_file() and pak.name in KEEP_LOCALES:
                        shutil.copy2(pak, target / pak.name)
                        copied += 1
                continue
            shutil.copytree(item, target)
            copied += sum(1 for _ in target.rglob("*") if _.is_file())
        elif item.is_file():
            if item.name in SKIP_FILES:
                continue
            shutil.copy2(item, target)
            copied += 1

    VERSION_STAMP.write_text(version or "unknown", encoding="utf-8")
    print("[ok] 内核已拷到 {}（{} 个文件，版本 {}）".format(
        TARGET_DIR.relative_to(PROJECT_ROOT), copied, version or "未知"))
    return copied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把完整 Chromium 内核拷进 runtime/browser")
    parser.add_argument("--source", help="chrome-win64 目录或 chrome.exe 路径")
    parser.add_argument("--force", action="store_true", help="跳过版本判断，强制重拷")
    args = parser.parse_args(argv)

    if args.source:
        source = Path(args.source).resolve()
        if source.is_file():
            source = source.parent
    else:
        source = find_source()

    if not source or not (source / "chrome.exe").is_file():
        print("[fail] 没找到可用的完整 Chromium。", file=sys.stderr)
        print("       先在本机执行：python -m playwright install chromium", file=sys.stderr)
        print("       或用 --source 指定已有的 chrome-win64 目录", file=sys.stderr)
        return 2

    print("[info] 源内核：{}".format(source))
    copy_tree(source, args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
