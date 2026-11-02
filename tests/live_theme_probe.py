"""真机验证夜间/白天主题切换：分别截图两种主题下的概览页、账号页、弹窗。

用法（真机，不要 offscreen）：
    python tests/live_theme_probe.py
截图落在 data/diagnostics/theme-*.png。
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.security import CredentialStore
from dyops.styles import build_stylesheet
from dyops import theme
from dyops.ui import MainWindow
from dyops.ui_common import ConfirmDialog

DIAG = PROJECT_ROOT / "data" / "diagnostics"


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("抖鲸私信助手")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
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
    window.resize(1360, 840)
    window.show()
    app.processEvents()

    DIAG.mkdir(parents=True, exist_ok=True)
    results = []

    def snap(name):
        path = DIAG / "theme-{}.png".format(name)
        ok = window.grab().save(str(path))
        results.append((name, ok))
        print("截图 {} -> {}".format(name, "ok" if ok else "FAILED"), flush=True)

    def confirm_snap(name):
        dlg = ConfirmDialog(window, title="确认删除", message="确定要删除这个账号吗？此操作不可恢复。",
                            buttons=[("删除", "destructive"), ("取消", "cancel")], danger=True)
        dlg.show()
        app.processEvents()
        QTimer.singleShot(200, lambda: _snap_dialog(name, dlg))

    def _snap_dialog(name, dlg):
        path = DIAG / "theme-{}.png".format(name)
        ok = dlg.grab().save(str(path))
        results.append((name, ok))
        print("截图 {} -> {}".format(name, "ok" if ok else "FAILED"), flush=True)
        dlg.close()

    # 浅色：概览 + 账号页
    window._apply_theme(theme.LIGHT)
    window._select_page(0)
    app.processEvents()
    snap("light-overview")
    window._select_page(1)
    app.processEvents()
    snap("light-accounts")

    # 深色：概览 + 账号页
    window._apply_theme(theme.DARK)
    window._select_page(0)
    app.processEvents()
    snap("dark-overview")
    window._select_page(1)
    app.processEvents()
    snap("dark-accounts")

    # 深色下的确认弹窗
    confirm_snap("dark-confirm")

    def finish():
        for name, ok in results:
            print("  {} {}".format("OK " if ok else "FAIL", name), flush=True)
        window.quit_from_tray()
        app.quit()

    QTimer.singleShot(300, finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
