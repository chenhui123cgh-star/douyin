"""实机截图：各种「删除/清空」确认弹窗，确认全站只有一套样式。

产出：data/diagnostics/dialog-<name>-<theme>.png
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
from PySide6.QtWidgets import QApplication

from dyops import theme
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.main import load_chinese_ui_font
from dyops.security import CredentialStore
from dyops.styles import build_stylesheet
from dyops.ui_common import show_confirm_dialog
from dyops.ui_main import MainWindow

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)

CASES = [
    ("delete-records", "删除回复记录", "确定删除选中的 3 条回复记录吗？", "删除", True),
    ("clear-all", "清空养号记录", "确定清空全部养号记录吗？此操作不可恢复。", "全部清空", True),
    ("delete-account", "删除全部账号", "确定删除全部 2 个账号？此操作不可恢复！", "全部删除", True),
    ("info-confirm", "关键词已有采集记录", "以下关键词以前采集过：\n\n美白：历史累计 120 条视频\n\n是否继续？", "继续采集", False),
]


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

    modes = ["light", "dark"]
    state = {"mode": 0, "case": 0}

    def shoot_current():
        mode = modes[state["mode"]]
        name, title, message, confirm_text, danger = CASES[state["case"]]

        def close_later():
            dialog = app.activeModalWidget()
            if dialog is not None:
                dialog.grab().save(str(OUT / "dialog-{}-{}.png".format(name, mode)))
                dialog.reject()

        QTimer.singleShot(450, close_later)
        show_confirm_dialog(
            window, title, message,
            confirm_text=confirm_text, cancel_text="取消", danger=danger,
        )
        QTimer.singleShot(120, next_step)

    def next_step():
        state["case"] += 1
        if state["case"] >= len(CASES):
            state["case"] = 0
            state["mode"] += 1
            if state["mode"] >= len(modes):
                theme.set_theme("light")
                app.quit()
                return
            window._apply_theme(modes[state["mode"]])
            QTimer.singleShot(500, shoot_current)
            return
        shoot_current()

    QTimer.singleShot(900, shoot_current)
    QTimer.singleShot(30000, app.quit)
    app.exec()
    print("截图完成：")
    for path in sorted(OUT.glob("dialog-*.png")):
        print("  ", path.name)


if __name__ == "__main__":
    main()
