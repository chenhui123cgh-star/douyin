from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Iterable, Optional


def _project_root() -> Path:
    """源码运行时用项目根目录；打包成 exe 后用 exe 所在目录。

    这样数据库、日志等可写数据始终落在 exe 旁边，不会随临时解包目录一起消失。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = _project_root()
DATA_DIR = PROJECT_ROOT / "data"
DATABASE_PATH = DATA_DIR / "dyops.db"

EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)


def find_edge_executable(candidates: Iterable[Path] = EDGE_CANDIDATES) -> Optional[Path]:
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


@dataclass(frozen=True)
class AppConfig:
    database_path: Path = DATABASE_PATH
    home_url: str = "https://www.douyin.com/"
    login_timeout_seconds: int = 300
    validation_timeout_seconds: int = 45
    cookie_poll_interval_seconds: float = 1.5
    edge_executable: Optional[Path] = None

    # Kauth 网络验证配置（从商户后台获取后填入）
    kauth_api_domain: str = "https://api.kauth.cn"
    kauth_program_id: str = "2114227220760637442"
    kauth_program_secret: str = "0utYmvaBhdxznhqK"
    kauth_merchant_public_key: str = "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCJ0rKQXVRd6bYr+mUA7lk1/bBlbQTwMhhWuyklgTeft83Y1VoLIMo4DobM6U+s/yS25G6HF0SN9FCWJuPGk+D5av5XKhCqeM/2/bYRrR/WA+aJI1UGLHDGLSbT4ZMBQlnaz/uQIYfuUTzGHWclV8tUf9bBjB86SA6wEmM4yOdl2QIDAQAB"
    kauth_platform_type: str = "python_pc"
    app_version: str = "1.0.0"  # 本地版本号，与Kauth后台版本号对比，小于则提示更新

    def resolved_edge_executable(self) -> Optional[Path]:
        if self.edge_executable and self.edge_executable.is_file():
            return self.edge_executable
        return find_edge_executable()

