"""真实点击账号页「代理」下拉的每个选项，验证交互（含手动输入 / 取消 / 输错）。

模拟用户手点：展开下拉 -> 选中某一项 -> 检查弹窗与落库结果。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QInputDialog, QLineEdit, QPushButton

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.security import CredentialStore
from dyops.styles import build_stylesheet
from dyops.ui_main import MainWindow


def find_modal():
    return QApplication.activeModalWidget()


def click_button(dialog, texts):
    for button in dialog.findChildren(QPushButton):
        if button.text().strip() in texts:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            return button.text().strip()
    return None


def main():
    os.environ.pop("QT_QPA_PLATFORM", None)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet("light"))

    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    db.delete_proxies([r["address"] for r in db.list_proxies()])
    for acc in db.list_accounts():
        db.set_account_proxy(acc.id, "")
    db.set_global_proxy("")

    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path="",
    )
    window.resize(1360, 880)
    window.show()
    window._select_page(1)
    app.processEvents()

    page = window.accounts_page
    account = db.list_accounts()[0]
    print("测试账号:", account.display_name)

    def combo_of(row=0):
        widget = page.table.cellWidget(row, 6)
        return widget if isinstance(widget, QComboBox) else None

    def pick(combo, data):
        """按 data 找到那一项，改成当前项（等价于用户在下拉里点它）。"""
        index = combo.findData(data)
        combo.setCurrentIndex(index)
        app.processEvents()
        return index

    def current_row_of(account_id):
        for row in range(page.table.rowCount()):
            item = page.table.item(row, 0)
            if item is not None and str(item.data(Qt.ItemDataRole.UserRole)) == account_id:
                return row
        return -1

    combo = combo_of(0)
    items = [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]
    print("下拉项:", items)

    # ---------- 1) 选「不使用代理」 ----------
    pick(combo, "direct")
    print("[1] 选「不使用代理」-> 库内 proxy = {!r}".format(db.get_account(account.id).proxy))

    # ---------- 2) 选「跟随全局」 ----------
    pick(combo, "")
    print("[2] 选「跟随全局」-> 库内 proxy = {!r}".format(db.get_account(account.id).proxy))

    # ---------- 3) 手动输入一个合法地址 ----------
    def fill_good():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            line = dialog.findChild(QLineEdit)
            if line is not None:
                line.setText("8.8.8.8:8888")
            click_button(dialog, {"OK", "确定", "Ok"})
            print("[3] 弹出输入框，填 8.8.8.8:8888 并确定")
        else:
            print("[3] 没弹输入框！实际:", type(dialog))

    QTimer.singleShot(400, fill_good)
    pick(combo, "__manual__")
    app.processEvents()
    print("[3] 库内 proxy = {!r}".format(db.get_account(account.id).proxy))
    print("[3] 代理池 =", [r["address"] for r in db.list_proxies()])
    row3 = current_row_of(account.id)
    combo3 = combo_of(row3)
    print("[3] 下拉当前显示 = {!r}".format(combo3.currentText() if combo3 else "（没有下拉）"))

    # ---------- 4) 手动输入非法地址 ----------
    row = current_row_of(account.id)
    combo = combo_of(row)

    def fill_bad():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            line = dialog.findChild(QLineEdit)
            if line is not None:
                line.setText("随便写点什么")
            click_button(dialog, {"OK", "确定", "Ok"})
            print("[4] 弹出输入框，填非法内容并确定")

    QTimer.singleShot(400, fill_bad)
    pick(combo, "__manual__")
    app.processEvents()
    print("[4] 库内 proxy = {!r}（应仍是 8.8.8.8:8888）".format(db.get_account(account.id).proxy))
    print("[4] 下拉显示 = {!r}".format(combo.currentText()))

    # ---------- 5) 手动输入时点「取消」 ----------
    row = current_row_of(account.id)
    combo = combo_of(row)

    def cancel_input():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            click_button(dialog, {"Cancel", "取消"})
            print("[5] 弹出输入框，点「取消」")

    QTimer.singleShot(400, cancel_input)
    pick(combo, "__manual__")
    app.processEvents()
    print("[5] 库内 proxy = {!r}（应不变）".format(db.get_account(account.id).proxy))

    # ---------- 6) 刷新账号表后，手动填的地址还能正确回显 ----------
    window.refresh_accounts()
    app.processEvents()
    QTest.qWait(300)
    app.processEvents()
    row = current_row_of(account.id)
    combo = combo_of(row)
    print("[6] 刷新后下拉显示 = {!r}（应为 http://8.8.8.8:8888）".format(combo.currentText()))

    # 复位
    for acc in db.list_accounts():
        db.set_account_proxy(acc.id, "")
    db.delete_proxies([r["address"] for r in db.list_proxies()])
    db.set_global_proxy("")
    print("\n已复位：代理池={} 账号代理={}".format(
        db.list_proxies(), [(a.display_name, a.proxy) for a in db.list_accounts()]))
    window.close()


if __name__ == "__main__":
    main()
