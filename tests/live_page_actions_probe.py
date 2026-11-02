"""实机：私信内容页模板「使用/保存/删除」与自动回复、养号的按钮状态。

全程用临时库，不碰真实模板。
跑法：python tests/live_page_actions_probe.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import APP_STYLESHEET  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402


def find_button(widget, text):
    for button in widget.findChildren(QPushButton):
        if button.text().strip() == text and button.isVisible():
            return button
    return None


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLESHEET)

    tmp = tempfile.mkdtemp(prefix="dyops-actions-")
    db = Database(Path(tmp) / "t.db")
    db.initialize()
    template_id = db.save_private_message_template("测试模板", "第一行内容\n第二行内容")
    template_id = template_id.get("id") if isinstance(template_id, dict) else template_id
    db.create_account("测试账号", b"state")

    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(AppConfig()),
        edge_path="",
    )
    window.resize(1180, 820)
    window.show()
    app.processEvents()

    # ---------- 1) 私信内容页：点「使用」载入模板 ----------
    content = window.private_message_content_page
    window._select_page(5)
    app.processEvents()
    table = content.saved_template_table
    print("[1] 已保存模板表 {} 行".format(table.rowCount()))
    used = False
    for row in range(table.rowCount()):
        cell = table.cellWidget(row, 2)
        if cell is None:
            continue
        for button in cell.findChildren(QPushButton):
            if button.text().strip() == "使用":
                print("    第 {} 行点「使用」".format(row + 1))
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                used = True
                break
        if used:
            break
    app.processEvents()
    print("[1] 点「使用」：{}，名称={!r}，正文={!r}".format(
        "找到并点击" if used else "没找到按钮",
        content.name_input.text(), content.editor.toPlainText()[:30]))

    # ---------- 2) 改正文后保存 ----------
    content.editor.setPlainText("第一行内容\n第二行内容\n新加一行")
    app.processEvents()
    save = find_button(content, "保存模板")
    if save:
        QTest.mouseClick(save, Qt.MouseButton.LeftButton)
        app.processEvents()
    saved = [row for row in db.list_private_message_templates() if row["id"] == template_id]
    print("[2] 点保存后库里正文 = {!r}".format(saved[0]["content"] if saved else None))

    # ---------- 3) 自动回复页：没选模板时按钮状态 ----------
    auto = window.auto_reply_page
    window._select_page(6)
    app.processEvents()
    print("[3] 自动回复 开始监控 enabled={} 状态文字={!r} 模板={!r}".format(
        auto.start_button.isEnabled(), auto.status_label.text(),
        auto.template_combo.currentText()))

    # ---------- 4) 养号页：账号勾选情况 ----------
    nurture = window.nurture_page
    window._select_page(7)
    app.processEvents()
    print("[4] 养号 开始按钮 enabled={} 选中账号={} 模式={!r}".format(
        nurture.start_button.isEnabled(),
        len(getattr(nurture, "selected_account_ids", lambda: [])()),
        nurture.mode_combo.currentText()))

    window.quit_from_tray()
    QTimer.singleShot(100, app.quit)
    app.exec()


if __name__ == "__main__":
    main()
