"""系统设置四个页签实机截图（白天/夜间各一轮）。

跑法：python tests/live_settings_probe.py
产出：data/diagnostics/settings-<theme>-<tab>.png
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import build_stylesheet  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)
TABS = ["proxy", "global", "verify", "perf"]


def main():
    theme.set_theme("light")
    app = QApplication(sys.argv)
    load_chinese_ui_font(app)
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet(theme.current_theme()))

    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path="",
    )
    window.resize(1360, 880)
    window.show()
    window._select_page(8)  # 系统设置

    steps = []

    def shoot_tab(mode: str, index: int, name: str):
        def action():
            window.settings_page.tabs.setCurrentIndex(index)
            app.processEvents()
            QTimer.singleShot(350, lambda: (window.grab().save(
                str(OUT / "settings-{}-{}.png".format(mode, name))), next_step()))
        return action

    def next_step():
        if not steps:
            theme.set_theme("light")
            app.quit()
            return
        steps.pop(0)()

    def start_dark():
        window._apply_theme("dark")
        QTimer.singleShot(400, next_step)

    for i, name in enumerate(TABS):
        steps.append(shoot_tab("light", i, name))
    steps.append(start_dark)
    for i, name in enumerate(TABS):
        steps.append(shoot_tab("dark", i, name))

    QTimer.singleShot(1000, next_step)
    QTimer.singleShot(25000, app.quit)
    app.exec()
    print("截图完成：", sorted(p.name for p in OUT.glob("settings-*.png")))


if __name__ == "__main__":
    main()
