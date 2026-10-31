"""真实点击代理页每个按钮，验证交互链路（含弹窗内容）。

不是调函数，是用 QTest 模拟鼠标点击，跟用户手点一模一样。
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
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QLineEdit,
    QPushButton,
    QTableWidget,
)

from dyops.config import AppConfig
from dyops.database import Database
from dyops.ui_settings import SettingsPage

LOG = []


def log(text):
    LOG.append(text)
    print(text, flush=True)


def find_modal():
    return QApplication.activeModalWidget()


def click_button(dialog, texts):
    """在弹窗里找到指定文字的按钮并点它。"""
    for button in dialog.findChildren(QPushButton):
        if button.text().strip() in texts:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            return button.text().strip()
    return None


def main():
    app = QApplication(sys.argv)
    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    db.delete_proxies([r["address"] for r in db.list_proxies()])
    for acc in db.list_accounts():
        db.set_account_proxy(acc.id, "")
    db.set_global_proxy("")

    page = SettingsPage()
    page.set_database(db)
    page.proxy_timeout.setValue(3)   # 测活别等太久
    page.resize(900, 700)
    page.show()
    app.processEvents()

    # ---------- 1) 空链接点「提取 IP」 ----------
    page.proxy_api_url.setText("")
    QTest.mouseClick(page.fetch_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[1] 空链接点「提取 IP」：没有崩溃，当前库内代理 {} 个".format(len(db.list_proxies())))

    # ---------- 2) 手动添加（弹输入框，填一个地址） ----------
    def fill_input():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            line = dialog.findChild(QLineEdit)
            if line is not None:
                line.setText("10.9.9.9:6666")
            log("[2] 弹出「手动添加代理」输入框，填入 10.9.9.9:6666")
            click_button(dialog, {"OK", "确定", "Ok"})
        else:
            log("[2] 没有弹出输入框！实际是: {}".format(type(dialog)))

    QTimer.singleShot(400, fill_input)
    QTest.mouseClick(page.add_proxy_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    rows_after_add = page.proxy_table.rowCount()
    log("[2] 添加后表格行数 = {}，库内 = {}".format(
        rows_after_add, [r["address"] for r in db.list_proxies()]))

    # ---------- 3) 无效地址输入 ----------
    def fill_bad():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            line = dialog.findChild(QLineEdit)
            if line is not None:
                line.setText("这不是一个地址")
            log("[3] 弹出输入框，填入非法内容「这不是一个地址」")
            click_button(dialog, {"OK", "确定", "Ok"})

    QTimer.singleShot(400, fill_bad)
    QTest.mouseClick(page.add_proxy_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[3] 非法输入后表格行数 = {}（应与上一步一致）".format(page.proxy_table.rowCount()))

    # ---------- 4) 无可用代理时点「自动分配给账号」 ----------
    before = [(a.display_name, a.proxy) for a in db.list_accounts()]
    QTest.mouseClick(page.assign_proxy_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    after = [(a.display_name, a.proxy) for a in db.list_accounts()]
    log("[4] 没有可用代理时点「自动分配给账号」：账号代理 {} -> {}（应无变化）".format(
        before, after))

    # ---------- 5) 选中一行点「删除选中」，弹确认，点「删除」 ----------
    page.proxy_table.selectRow(0)
    app.processEvents()
    log("[5] 选中第 1 行: {}".format(page._selected_proxy_addresses()))

    def confirm_delete():
        dialog = find_modal()
        if dialog is None:
            log("[5] 没弹确认框！")
            return
        title = getattr(dialog, "windowTitle", lambda: "")()
        texts = [b.text() for b in dialog.findChildren(QPushButton)]
        log("[5] 弹出确认框 标题={!r} 按钮={}".format(title, texts))
        click_button(dialog, {"删除"})

    QTimer.singleShot(500, confirm_delete)
    QTest.mouseClick(page.delete_proxy_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[5] 确认删除后行数 = {}，库内 = {}".format(
        page.proxy_table.rowCount(), [r["address"] for r in db.list_proxies()]))

    # ---------- 6) 点「删除选中」但不选行 ----------
    page.proxy_table.clearSelection()
    app.processEvents()
    QTest.mouseClick(page.delete_proxy_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[6] 未选中点删除：没有崩溃，行数仍为 {}".format(page.proxy_table.rowCount()))

    # ---------- 7) 加两个「可用」代理，测自动分配 ----------
    db.add_proxies(["10.10.10.1:8001", "10.10.10.2:8002"], "http")
    db.set_proxy_status("10.10.10.1:8001", "alive", 80)
    db.set_proxy_status("10.10.10.2:8002", "alive", 95)
    page._load_proxies()
    app.processEvents()
    log("[7] 准备 2 个可用代理，表格行数 = {}，各状态 = {}".format(
        page.proxy_table.rowCount(),
        [(r["address"], r["status"]) for r in db.list_proxies()]))

    def confirm_assign():
        dialog = find_modal()
        if dialog is None:
            log("[7] 没弹确认框！")
            return
        texts = [b.text() for b in dialog.findChildren(QPushButton)]
        log("[7] 弹出确认框 按钮={}".format(texts))
        click_button(dialog, {"开始分配"})

    QTimer.singleShot(500, confirm_assign)
    QTest.mouseClick(page.assign_proxy_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[7] 分配后账号代理 = {}".format([(a.display_name, a.proxy) for a in db.list_accounts()]))

    # ---------- 8) 点「验证全部」（真发请求，用必然失败的地址） ----------
    log("[8] 点「验证全部」（会真发请求，这几个地址不可用，应全变「失效」）")
    QTest.mouseClick(page.verify_all_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    states = [(r["address"], r["status"]) for r in db.list_proxies()]
    log("[8] 验证后状态 = {}".format(states))

    # ---------- 9) 点「清空失效」 ----------
    before_count = page.proxy_table.rowCount()
    QTest.mouseClick(page.clear_dead_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[9] 清空失效：{} 行 -> {} 行，库内 = {}".format(
        before_count, page.proxy_table.rowCount(),
        [r["address"] for r in db.list_proxies()]))

    # 复位
    for acc in db.list_accounts():
        db.set_account_proxy(acc.id, "")
    db.delete_proxies([r["address"] for r in db.list_proxies()])
    db.set_global_proxy("")
    log("\n已复位：代理池={} 全局={!r}".format(db.list_proxies(), db.global_proxy()))
    page.close()


if __name__ == "__main__":
    main()
