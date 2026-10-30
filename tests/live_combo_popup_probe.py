"""夜间/白天主题下，下拉选择器弹出列表的实际配色（全屏截图取证）。

跑法：python tests/live_combo_popup_probe.py
产出：data/diagnostics/combo-popup-{dark,light}.png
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
from PySide6.QtWidgets import QApplication, QComboBox  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

OUT_DIR = PROJECT_ROOT / "data" / "diagnostics"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def shoot(app, window, name):
    screen = app.primaryScreen()
    # popup 是独立窗口，grab 主窗口截不到，必须抓整个屏幕
    pixmap = screen.grabWindow(0)
    path = OUT_DIR / "combo-popup-{}.png".format(name)
    pixmap.save(str(path))
    print("已保存:", path)


def main():
    app = QApplication(sys.argv)
    load_chinese_ui_font(app)
    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path="",
    )
    window.resize(1360, 860)
    window.show()

    steps = []

    def run(name):
        def action():
            window._apply_theme(name)
            window._select_page(6)  # 自动回复页：有多个下拉选择器
            app.processEvents()
            combo = window.findChild(QComboBox)
            if combo is None:
                print("没找到下拉框")
                return
            combo.showPopup()
            QTimer.singleShot(900, lambda: (shoot(app, window, name), combo.hidePopup(), next_step()))

        return action

    def next_step():
        if not steps:
            theme.set_theme("light")
            app.quit()
            return
        steps.pop(0)()

    steps.extend([run("dark"), run("light")])
    QTimer.singleShot(1200, next_step)
    QTimer.singleShot(20000, app.quit)
    app.exec()


if __name__ == "__main__":
    main()
