"""实机截图：账号管理页的「代理 IP」下拉（含「手动输入…」项）。

产出：data/diagnostics/accounts-proxy-<theme>.png
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox

from dyops import theme
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.main import load_chinese_ui_font
from dyops.security import CredentialStore
from dyops.styles import build_stylesheet
from dyops.ui_main import MainWindow

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)


def main() -> None:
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
    window._select_page(1)  # 账号管理

    page = window.accounts_page

    def report():
        combos = [
            page.table.cellWidget(row, 6)
            for row in range(page.table.rowCount())
        ]
        for index, combo in enumerate(combos):
            if isinstance(combo, QComboBox):
                items = [combo.itemText(i) for i in range(combo.count())]
                print("第 {} 行代理下拉: {}".format(index + 1, items))
                print("   当前选中:", combo.currentText())

    def shoot(mode: str, name: str):
        def action():
            window.grab().save(str(OUT / "accounts-proxy-{}.png".format(mode)))
            # 展开第一行的代理下拉，单独截弹窗
            combos = [page.table.cellWidget(r, 6) for r in range(page.table.rowCount())]
            combo = next((c for c in combos if isinstance(c, QComboBox)), None)
            if combo is not None:
                combo.showPopup()

                def grab_popup():
                    popup = combo.view().window()
                    popup.grab().save(str(OUT / "accounts-proxy-popup-{}.png".format(mode)))
                    combo.hidePopup()
                    QTimer.singleShot(200, finish)

                QTimer.singleShot(450, grab_popup)
            else:
                finish()

        def finish():
            if mode == "light":
                theme.set_theme("dark")
                window._apply_theme("dark")
                QTimer.singleShot(600, lambda: shoot("dark", name)())
            else:
                theme.set_theme("light")
                app.quit()

        return action

    def start():
        report()
        shoot("light", "accounts")()

    QTimer.singleShot(1200, start)
    QTimer.singleShot(30000, app.quit)
    app.exec()
    print("截图完成：")
    for path in sorted(OUT.glob("accounts-proxy*.png")):
        print("  ", path.name)


if __name__ == "__main__":
    main()
