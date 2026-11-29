from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import sys
from typing import Iterable, Optional


def is_frozen() -> bool:
    """源码运行返回 False；PyInstaller / Nuitka 编译产物返回 True。

    PyInstaller 会设置 ``sys.frozen``；Nuitka 不设它，而是在每个被编译模块里
    注入 ``__compiled__``。两者都要认，否则数据目录和启动闸门会判断错。
    """
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def _project_root() -> Path:
    """源码运行时用项目根目录；打包成 exe 后用 exe 所在目录。

    这样数据库、日志等可写数据始终落在 exe 旁边，不会随临时解包目录一起消失。
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = _project_root()
DATA_DIR = PROJECT_ROOT / "data"
DATABASE_PATH = DATA_DIR / "dyops.db"

EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)

# 系统安装的 Chrome（用户自己装的）。作为内置 Chromium 不可用时的第二选择。
CHROME_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
)

PLAYWRIGHT_BROWSER_DIR_NAME = "ms-playwright"

# 随包内核目录（相对程序目录）。打包后形如：
#   dist/抖鲸私信助手/runtime/browser/chrome-win64/chrome.exe
# 独立于 %LOCALAPPDATA%\ms-playwright，也独立于用户自己装的 Chrome/Edge，
# 三条路径互不影响——这是「内置一份但不跟已有环境冲突」的实现方式。
BUNDLED_BROWSER_DIR = "runtime/browser"


def find_edge_executable(candidates: Iterable[Path] = EDGE_CANDIDATES) -> Optional[Path]:
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def playwright_browser_root() -> Path:
    """Playwright 下载浏览器的根目录（Windows 默认在 %LOCALAPPDATA%\\ms-playwright）。"""
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""
    if base:
        return Path(base)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / PLAYWRIGHT_BROWSER_DIR_NAME


def bundle_browser_root() -> Path:
    """随包内核根目录：<程序目录>/runtime/browser。

    源码运行时是项目根下的 `runtime/browser`（构建脚本会把内核拷进来），
    打包后是 exe 旁边的 `runtime/browser`。
    """
    return PROJECT_ROOT / BUNDLED_BROWSER_DIR


def find_packaged_chromium() -> Optional[Path]:
    """找**随包**的完整 Chromium（优先于本机 ms-playwright 缓存）。

    兼容两种布局，构建脚本按第一种放：
    1. `runtime/browser/chrome-win64/chrome.exe`（直接拷 chrome-win64 目录）
    2. `runtime/browser/chromium-<rev>/chrome-win64/chrome.exe`（整个 revision 目录）

    注意排除 `chrome-headless-shell.exe` / `chromium_headless_shell-*`：
    旧无头壳的 UA 天生带 Headless，且渲染路径与真实浏览器不同。
    """
    root = bundle_browser_root()
    if not root.is_dir():
        return None
    # 布局 1
    for subdir in ("chrome-win64", "chrome-win"):
        executable = root / subdir / "chrome.exe"
        if executable.is_file():
            return executable
    # 布局 2：挑 revision 最大的
    best_revision = -1
    best_path: Optional[Path] = None
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        match = re.fullmatch(r"chromium-(\d+)", entry.name)
        if not match:
            continue
        revision = int(match.group(1))
        for subdir in ("chrome-win64", "chrome-win"):
            executable = entry / subdir / "chrome.exe"
            if executable.is_file() and revision > best_revision:
                best_revision = revision
                best_path = executable
    return best_path


def find_bundled_chromium() -> Optional[Path]:
    """取 Playwright 自带的**完整** Chromium（chrome.exe），不是 headless_shell。

    目录形如 `chromium-<rev>\\chrome-win64\\chrome.exe`（新版）或
    `chromium-<rev>\\chrome-win\\chrome.exe`（旧版）；`chromium_headless_shell-*`
    是旧无头壳，UA 天生带 Headless，必须排除。
    同一个机器上可能装着多个 revision（不同 Playwright 版本装的），取 revision 最大的。
    """
    root = playwright_browser_root()
    if not root.is_dir():
        return None
    best_revision = -1
    best_path: Optional[Path] = None
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        match = re.fullmatch(r"chromium-(\d+)", entry.name)
        if not match:
            continue
        revision = int(match.group(1))
        for subdir in ("chrome-win64", "chrome-win"):
            executable = entry / subdir / "chrome.exe"
            if executable.is_file() and revision > best_revision:
                best_revision = revision
                best_path = executable
    return best_path


def find_chrome_executable() -> Optional[Path]:
    return find_packaged_chromium() or find_bundled_chromium() or _first_existing(CHROME_CANDIDATES)


def _first_existing(candidates: Iterable[Path]) -> Optional[Path]:
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def browser_kind(executable: Optional[Path]) -> str:
    """返回 `chrome` / `edge`，用于决定 UA 的品牌后缀与 UA-CH 期望值。"""
    if not executable:
        return "chrome"
    return "edge" if executable.name.lower() == "msedge.exe" else "chrome"


def _env_flag(name: str, default: bool) -> bool:
    """环境变量开关：空值用默认，其余按 1/true/yes/on 判定。"""
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    """环境变量整数：非法值退回默认，不让配置问题挡住启动。"""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _read_sealed(name: str, env_name: str, default: str = "") -> str:
    """从密封模块读一条授权配置；环境变量优先（临时排障、CI 构建）。

    密封模块由 ``tools/seal_kauth_secret.py`` 生成，已被 .gitignore 排除。
    读不到就退回 ``default``——调用方（``KauthClient.available()``）会给出明确提示，
    不会带着空配置去发请求。
    """
    env = os.environ.get(env_name, "").strip()
    if env:
        return env
    try:
        from ._kauth_secret import reveal
    except Exception:  # noqa: BLE001 - 没生成过密封模块属于正常情况
        return default
    try:
        return str(reveal(name))
    except Exception:  # noqa: BLE001 - 条目缺失或内容损坏时退回默认值
        return default


def _read_program_secret() -> str:
    """商户密钥：源码里不写明文。"""
    return _read_sealed("secret", "DYOPS_KAUTH_SECRET")


def _read_api_domain() -> str:
    """接口域名：源码里不写明文，避免静态检索一眼看出对接的是哪家验证。

    注意这只是提高检索成本——TLS 握手的 SNI 仍会把域名暴露给中间人，
    要彻底隐藏只能自建中转。
    """
    return _read_sealed("domain", "DYOPS_KAUTH_DOMAIN")


def _read_program_id() -> str:
    return _read_sealed("program_id", "DYOPS_KAUTH_PROGRAM_ID")


def _read_public_key() -> str:
    """商户验签公钥：源码里不写明文，避免静态检索看到公钥特征。

    公钥本身不是秘密（RSA 公钥天然公开、只用于验签，推不出私钥），
    但把它和域名一起藏掉，静态检索就再也看不出对接的是哪家验证。
    """
    return _read_sealed("public_key", "DYOPS_KAUTH_PUBLIC_KEY")


@dataclass(frozen=True)
class AppConfig:
    database_path: Path = DATABASE_PATH
    home_url: str = "https://www.douyin.com/"
    login_timeout_seconds: int = 300
    validation_timeout_seconds: int = 45
    cookie_poll_interval_seconds: float = 1.5
    edge_executable: Optional[Path] = None
    # 显式指定浏览器内核（留空则按「内置 Chromium → 系统 Chrome → 系统 Edge」自动找）
    browser_executable: Optional[Path] = None

    # 网络验证配置：域名 / 程序 ID / 商户密钥 / 验签公钥都不进源码，
    # 统一由 _kauth_secret 密封模块提供（见 _read_sealed）。
    kauth_api_domain: str = field(default_factory=_read_api_domain)
    kauth_program_id: str = field(default_factory=_read_program_id)
    kauth_program_secret: str = field(default_factory=_read_program_secret)
    kauth_merchant_public_key: str = field(default_factory=_read_public_key)
    kauth_platform_type: str = "python_pc"
    # 报文签名算法：默认用 V2 强签名（实测服务端各类算法都返回 200）。
    # 后台把 v1 算法关掉后，只有这个客户端还能登录，相当于多一道版本闸。
    kauth_sign_type: str = "RSA_SHA256_V2"
    # Kauth 远程函数实测无法接收调用参数（Lua argc=0 / JS arguments=0），
    # 所以远程签票默认关闭；等接了自建后端（Worker/服务器）再打开。
    kauth_remote_ticket: bool = False
    # 与 Kauth 后台「最新版本」保持一致（后台当前 1.0.2），低于它会被强制更新闸门拦下。
    app_version: str = "1.0.3"

    # 运行期授权校验（任务启动前二次核对会话）。打包产物恒为开启。
    # 源码运行时可用环境变量 DYOPS_ACCESS_GUARD=0 临时关闭，方便本地排障；
    # 打包后不再读取该变量，避免一个环境变量就能绕过第二道校验。
    access_guard_enabled: bool = field(
        default_factory=lambda: (
            True if is_frozen() else _env_flag("DYOPS_ACCESS_GUARD", True)
        )
    )
    # 凭据有效期（小时）。会话仍有效时到期会自动续期，不会打断使用。
    access_guard_ttl_hours: int = field(
        default_factory=lambda: _env_int("DYOPS_ACCESS_TTL_HOURS", 6)
    )

    def resolved_edge_executable(self) -> Optional[Path]:
        if self.edge_executable and self.edge_executable.is_file():
            return self.edge_executable
        return find_edge_executable()

    def resolved_browser_executable(self) -> Optional[Path]:
        """当前实际使用的浏览器内核。

        顺序：显式配置 → 随包内核 → 本机 Playwright 缓存 → 系统 Chrome → 系统 Edge。
        用完整 Chromium 而不是 `channel="msedge"`：channel 走系统 Edge，版本随用户升级
        而变且与 UA/UA-CH 品牌不一致；自带包的版本由依赖锁定，可控。
        """
        if self.browser_executable and self.browser_executable.is_file():
            return self.browser_executable
        return find_chrome_executable() or self.resolved_edge_executable()

    def browser_source(self) -> str:
        """内核来源，用于设置页展示与排障（不是硬编码猜测，逐个真实探测）。"""
        if self.browser_executable and self.browser_executable.is_file():
            return "配置指定"
        if find_packaged_chromium():
            return "随包内核"
        if find_bundled_chromium():
            return "本机 Playwright 缓存"
        if _first_existing(CHROME_CANDIDATES):
            return "系统 Chrome"
        if self.resolved_edge_executable():
            return "系统 Edge"
        return "未找到"

    def resolved_browser_kind(self) -> str:
        return browser_kind(self.resolved_browser_executable() or self.resolved_edge_executable())

