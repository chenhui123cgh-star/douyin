from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


PROJECT_ROOT = Path(__file__).resolve().parents[2]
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

    def resolved_edge_executable(self) -> Optional[Path]:
        if self.edge_executable and self.edge_executable.is_file():
            return self.edge_executable
        return find_edge_executable()

