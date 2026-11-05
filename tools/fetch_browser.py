"""从 GitHub Releases 下载随包浏览器内核到 `runtime/browser/`。

为什么需要它：
仓库里**不放浏览器内核**（Chromium 143 解压后 337 MB，其中 chrome.dll 就有 254 MB，
超过 GitHub 单文件 100 MB 的硬限制，裸提交会被服务端拒绝）。内核作为 Release 附件
分发，clone 之后跑一次本脚本即可补齐，效果和"放在仓库里"一样。

和 `tools/bundle_browser.py` 的分工：
- `bundle_browser.py`：从**本机 Playwright 缓存**拷内核（开发机常用，build.spec 会自动调）
- `fetch_browser.py` ：从**Releases 附件**下载（新机器 / 客户机 / CI 用）

用法：
    python tools/fetch_browser.py                 # 下载默认附件并解压
    python tools/fetch_browser.py --force         # 已存在也重新下载覆盖
    python tools/fetch_browser.py --sha256 <哈希>  # 顺便校验下载完整性
    python tools/fetch_browser.py --token <token>  # 私有仓库下载附件必须带（或先 set GITHUB_TOKEN）
    python tools/fetch_browser.py --url <地址>     # 换成别的下载地址（支持 http/https/file）

已存在内核时默认跳过，不会覆盖你本地已经拷好的版本。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET_DIR = PROJECT_ROOT / "runtime" / "browser"

# 默认附件地址：走 releases/latest，换版本时只替换附件名，不用改代码。
# 仓库是私有的，匿名下载会 404，需要带 token：
#   set GITHUB_TOKEN=ghp_xxx            （或 --token ghp_xxx）
DEFAULT_URL = (
    "https://github.com/chenhui123cgh-star/douyin/releases/latest/download/browser-chromium143.zip"
)

URL_ENV = "DYOPS_BROWSER_URL"
# 私有仓库下载附件必须带 token；按优先级取环境变量
TOKEN_ENVS = ("DYOPS_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")


def _token_from_env() -> str:
    for name in TOKEN_ENVS:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _human(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return "{:.1f} {}".format(size, unit)
        size /= 1024
    return "{:.1f} GB".format(size)


def _download(url: str, destination: Path, expected_sha256: str = "", token: str = "") -> None:
    """下载到 destination，边下边报进度；给了 sha256 就校验。"""
    print("[info] 下载 {} -> {}".format(url, destination.name))
    request = urllib.request.Request(url)
    # 私有仓库：Release 附件匿名访问返回 404，必须带 Authorization
    if token:
        request.add_header("Authorization", "Bearer " + token)
        request.add_header("Accept", "application/octet-stream")
    digest = hashlib.sha256()
    downloaded = 0
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 404) and not token:
            raise RuntimeError(
                "HTTP {}：仓库是私有的，下载附件需要 token。\n"
                "       先设环境变量再跑：set GITHUB_TOKEN=你的token\n"
                "       或者用 --token 传；也可以直接 python tools\\bundle_browser.py 从本机缓存拷"
                .format(error.code)
            ) from None
        raise
    with response:
        total = int(response.headers.get("Content-Length") or 0)
        with destination.open("wb") as handle:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                if total:
                    percent = downloaded * 100.0 / total
                    sys.stdout.write(
                        "\r       已下载 {} / {}（{:.0f}%）".format(
                            _human(downloaded), _human(total), percent
                        )
                    )
                    sys.stdout.flush()
    sys.stdout.write("\r       已下载 {}                    \n".format(_human(downloaded)))

    if expected_sha256:
        actual = digest.hexdigest()
        if actual.lower() != expected_sha256.strip().lower():
            raise ValueError("sha256 不匹配：期望 {}，实际 {}".format(expected_sha256, actual))
        print("[ok] sha256 校验通过")


def _safe_extract(archive: Path, target: Path) -> None:
    """解压到 target，拒绝 `..` 之类的越界路径（zip slip）。"""
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            resolved = (target / name).resolve()
            if not str(resolved).startswith(str(target.resolve())):
                raise ValueError("压缩包里有越界路径，拒绝解压：{}".format(name))
        bundle.extractall(target)


def _locate_root(target: Path) -> Path:
    """附件里既可能是 `chrome-win64/`，也可能是解压后才出现这一层，两种都认。"""
    direct = target / "chrome-win64" / "chrome.exe"
    if direct.is_file():
        return target
    nested = target / "browser" / "chrome-win64" / "chrome.exe"
    if nested.is_file():
        return target / "browser"
    for entry in target.iterdir():
        if entry.is_dir() and (entry / "chrome-win64" / "chrome.exe").is_file():
            return entry
    raise ValueError("压缩包里没找到 chrome-win64/chrome.exe，附件结构不对")


def install(url: str, force: bool, expected_sha256: str = "", target: Path = TARGET_DIR,
            token: str = "") -> int:
    if (target / "chrome-win64" / "chrome.exe").is_file() and not force:
        print("[skip] 已存在内核：{}（要重下加 --force）".format(
            (target / "chrome-win64" / "chrome.exe").relative_to(PROJECT_ROOT)
            if str(target).startswith(str(PROJECT_ROOT)) else target / "chrome-win64" / "chrome.exe"))
        return 0

    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dyops-browser-") as workdir:
        archive = Path(workdir) / "browser.zip"
        _download(url, archive, expected_sha256, token)

        staging = Path(workdir) / "unpacked"
        staging.mkdir()
        print("[info] 解压中…")
        _safe_extract(archive, staging)
        root = _locate_root(staging)

        if (target / "chrome-win64").is_dir():
            shutil.rmtree(target / "chrome-win64")
        shutil.copytree(root / "chrome-win64", target / "chrome-win64")

        version_file = root / "VERSION"
        if version_file.is_file():
            shutil.copy2(version_file, target / "VERSION")

    count = sum(1 for _ in (target / "chrome-win64").rglob("*") if _.is_file())
    size_mb = sum(_.stat().st_size for _ in (target / "chrome-win64").rglob("*") if _.is_file()) / (1024 * 1024)
    print("[ok] 内核已就位：{}（{} 个文件，{:.0f} MB）".format(target, count, size_mb))
    return count


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 Releases 下载随包浏览器内核")
    parser.add_argument("--url", default=os.environ.get(URL_ENV, "") or DEFAULT_URL,
                        help="下载地址（默认读环境变量 {} 或内置默认值）".format(URL_ENV))
    parser.add_argument("--sha256", default="", help="附件 sha256，给了就校验")
    parser.add_argument("--force", action="store_true", help="已存在也重新下载覆盖")
    parser.add_argument("--target", default="", help="解压目标目录（默认 runtime/browser）")
    parser.add_argument("--token", default="", help="私有仓库下载用的 GitHub token（也可设 GITHUB_TOKEN）")
    args = parser.parse_args(argv)

    target = Path(args.target).resolve() if args.target else TARGET_DIR
    token = (args.token or "").strip() or _token_from_env()
    try:
        install(args.url, args.force, args.sha256, target, token)
    except Exception as error:  # noqa: BLE001 - 下载失败要给可读提示，不抛栈
        message = str(error)
        print("[fail] {}".format(message), file=sys.stderr)
        if "bundle_browser" not in message:
            print("       也可以改用本机缓存拷贝：python tools\\bundle_browser.py", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
