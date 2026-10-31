"""实机审计：逐个打开各页右键菜单，打印菜单项与可用状态。

危险项（删除类）不真点，只看是否存在确认框逻辑（由单测覆盖）。
跑法：python tests/live_context_menu_audit.py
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

from PySide6.QtCore import QPoint, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import APP_STYLESHEET  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)


def audit(label, opener):
    """在 opener 弹出菜单的瞬间抓取菜单项，打印后关闭。"""
    result = {}

    def grab():
        menu = QApplication.activePopupWidget()
        if not isinstance(menu, QMenu):
            print("[{}] !! 没有弹出菜单（{}）".format(label, type(menu)))
            result["ok"] = False
            return
        items = []
        for action in menu.actions():
            if action.isSeparator():
                continue
            items.append("{}{}".format(action.text(), "" if action.isEnabled() else "（灰）"))
        print("[{}] {} 项：{}".format(label, len(items), " / ".join(items)))
        result["ok"] = True
        menu.close()

    QTimer.singleShot(300, grab)
    opener()
    return result.get("ok", False)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)

    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path=str(config.resolved_browser_executable() or ""),
    )
    window.resize(1180, 820)
    window.show()
    app.processEvents()

    accounts = window.accounts_page
    accounts.table.selectRow(0)
    app.processEvents()
    audit("账号管理·选中一行",
          lambda: accounts._show_context_menu(QPoint(30, 30)))

    accounts.table.clearSelection()
    app.processEvents()
    audit("账号管理·未选中",
          lambda: accounts._show_context_menu(QPoint(30, 30)))

    video = window.video_page
    window._select_page(2)
    app.processEvents()
    video.task_table.selectRow(0)
    app.processEvents()
    audit("视频·采集记录", lambda: video._show_task_context_menu(QPoint(30, 30)))
    audit("视频·结果表", lambda: video._show_result_context_menu(QPoint(30, 30)))

    comment = window.comment_page
    window._select_page(3)
    app.processEvents()
    comment.queue_table.selectRow(0)
    app.processEvents()
    audit("评论·队列表", lambda: comment._show_queue_context_menu(QPoint(30, 30)))
    audit("评论·结果表", lambda: comment._show_comment_context_menu(QPoint(30, 30)))

    private = window.private_message_page
    window._select_page(4)
    app.processEvents()
    private.target_table.selectRow(0)
    app.processEvents()
    audit("私信·目标表", lambda: private._target_context_menu(QPoint(30, 30)))

    window.close()
    app.quit()


if __name__ == "__main__":
    main()
