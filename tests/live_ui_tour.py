"""真机巡览所有页面并截图，用于检查布局/文案问题。

用法（真机，不要 offscreen）：
    python tests/live_ui_tour.py --width 1180 --height 820
截图落在 data/diagnostics/tour-*.png。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.security import CredentialStore
from dyops.styles import APP_STYLESHEET
from dyops.ui import MainWindow

DIAG = PROJECT_ROOT / "data" / "diagnostics"


class Tour:
    def __init__(self, app: QApplication, window: MainWindow, width: int, height: int) -> None:
        self.app = app
        self.window = window
        self.width = width
        self.height = height
        self.lines: list = []
        self.index = 0
        self.pages: list = []

    def log(self, text: str) -> None:
        self.lines.append(text)
        print(text, flush=True)

    def run(self) -> int:
        self.window.resize(self.width, self.height)
        self.window.show()
        self.app.processEvents()
        self.log("主窗口 {}x{} 显示={}".format(self.width, self.height, self.window.isVisible()))
        nav = {b.text(): b for b in self.window.nav_buttons}
        self.log("导航项：{}".format(list(nav.keys())))
        self.pages = [(name, btn) for name, btn in nav.items()]
        QTimer.singleShot(1500, self._next)
        return self.app.exec()

    def _next(self) -> None:
        if self.index >= len(self.pages):
            return self._finish()
        name, button = self.pages[self.index]
        QTest.mouseClick(button, Qt.LeftButton)
        self.app.processEvents()
        QTimer.singleShot(700, lambda: self._snap(name))

    def _snap(self, name: str) -> None:
        DIAG.mkdir(parents=True, exist_ok=True)
        safe = name.replace("/", "_").replace(" ", "")
        path = DIAG / "tour-{:02d}-{}.png".format(self.index + 1, safe)
        ok = self.window.grab().save(str(path))
        self.log("截图 {} -> {}".format(name, "ok" if ok else "FAILED"))
        self.index += 1
        QTimer.singleShot(300, self._next)

    def _finish(self) -> None:
        (DIAG / "ui-tour.log").write_text("\n".join(self.lines), encoding="utf-8")
        self.window.quit_from_tray()
        self.app.quit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--width", type=int, default=1180)
    parser.add_argument("--height", type=int, default=820)
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setApplicationName("抖鲸私信助手")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)
    icon = Path(SRC_ROOT) / "dyops" / "assets" / "whale.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    config = AppConfig()
    database = Database(config.database_path)
    database.initialize()
    credentials = CredentialStore()
    service = EdgeBrowserService(config)
    window = MainWindow(
        database=database,
        credentials=credentials,
        browser_service=service,
        edge_path=str(config.resolved_browser_executable() or ""),
    )
    tour = Tour(app, window, args.width, args.height)
    return tour.run()


if __name__ == "__main__":
    raise SystemExit(main())
