"""实机验证：设置页两处下拉 + 代理手动输入 + 提示语移除。

用**临时数据库**，不碰 data/dyops.db。
跑法：python tests/live_settings_dropdown_verify.py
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
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
)

from dyops.database import Database  # noqa: E402
from dyops.ui_settings import SettingsPage  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)


def log(text):
    print(text, flush=True)


def find_modal():
    return QApplication.activeModalWidget()


def click_button(dialog, texts):
    for button in dialog.findChildren(QPushButton):
        if button.text().strip() in texts:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            return button.text().strip()
    return None


def main() -> None:
    app = QApplication(sys.argv)
    tmpdir = tempfile.mkdtemp(prefix="dyops-verify-")
    db = Database(Path(tmpdir) / "verify.db")
    db.initialize()

    page = SettingsPage()
    page.set_database(db)
    page.resize(960, 720)
    page.show()
    app.processEvents()

    # ---------- 1) 空池时全局下拉有哪些选项 ----------
    combo = page.global_proxy_combo
    log("[1] 空代理池 -> 全局下拉 {} 项：{}".format(
        combo.count(), [combo.itemText(i) for i in range(combo.count())]))

    # ---------- 2) 选「手动输入代理…」，弹框里填一个合法地址 ----------
    manual_index = combo.findData("__manual__")
    log("[2] 「手动输入代理…」索引 = {}".format(manual_index))

    def fill_good():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            line = dialog.findChild(QLineEdit)
            if line is not None:
                line.setText("4.4.4.4:8080")
            log("[2] 弹出输入框，填入 4.4.4.4:8080")
            click_button(dialog, {"OK", "确定", "Ok"})
        else:
            log("[2] 没弹输入框！实际 = {}".format(type(dialog)))

    QTimer.singleShot(400, fill_good)
    combo.setCurrentIndex(manual_index)
    app.processEvents()
    log("[2] 填完后下拉 {} 项：{}".format(
        combo.count(), [combo.itemText(i) for i in range(combo.count())]))
    log("[2] 当前选中 = {!r}；库内代理 = {}；已存全局 = {!r}（未点保存，应仍为空）".format(
        combo.currentText(), [r["address"] for r in db.list_proxies()], db.global_proxy()))

    # ---------- 3) 点「保存全局设置」 ----------
    QTest.mouseClick(page.save_global_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[3] 点保存后 库内全局 = {!r}".format(db.global_proxy()))

    # ---------- 4) 再选「手动输入…」但点取消，应退回原选择 ----------
    def cancel_input():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            log("[4] 弹出输入框，点「取消」")
            click_button(dialog, {"Cancel", "取消"})
        else:
            log("[4] 没弹输入框！")

    QTimer.singleShot(400, cancel_input)
    combo.setCurrentIndex(combo.findData("__manual__"))
    app.processEvents()
    log("[4] 取消后当前选中 = {!r}（不应停在「手动输入代理…」）".format(combo.currentText()))

    # ---------- 5) 填错地址，应拒绝且退回 ----------
    def fill_bad():
        dialog = find_modal()
        if isinstance(dialog, QInputDialog):
            line = dialog.findChild(QLineEdit)
            if line is not None:
                line.setText("这不是一个地址")
            log("[5] 填入非法内容「这不是一个地址」")
            click_button(dialog, {"OK", "确定", "Ok"})

    QTimer.singleShot(400, fill_bad)
    combo.setCurrentIndex(combo.findData("__manual__"))
    app.processEvents()
    log("[5] 非法输入后当前选中 = {!r}；库内代理 = {}".format(
        combo.currentText(), [r["address"] for r in db.list_proxies()]))

    page.grab().save(str(OUT / "settings-dropdown-proxy.png"))

    # ---------- 6) 运行页两个并行下拉 ----------
    page.tabs.setCurrentIndex(1)
    app.processEvents()
    for label, widget in (
        ("自动回复同时运行", page.auto_reply_channels_combo),
        ("自动养号同时运行", page.nurture_channels_combo),
    ):
        assert isinstance(widget, QComboBox)
        log("[6] {} -> {} 项：{}，当前 = {!r}（data={}）".format(
            label, widget.count(), [widget.itemText(i) for i in range(widget.count())],
            widget.currentText(), widget.currentData()))

    page.auto_reply_channels_combo.setCurrentIndex(
        page.auto_reply_channels_combo.findData(3))
    page.nurture_channels_combo.setCurrentIndex(page.nurture_channels_combo.findData(2))
    QTest.mouseClick(page.save_parallel_btn, Qt.MouseButton.LeftButton)
    app.processEvents()
    log("[6] 选 3 路/2 路并保存 -> 库内 auto_reply_channels={!r} nurture_channels={!r}".format(
        db.get_setting("auto_reply_channels", ""), db.get_setting("nurture_channels", "")))

    # reload 一次，确认选中的值能从库里恢复
    page.load_settings()
    app.processEvents()
    log("[6] 重新加载后 自动回复={!r} 自动养号={!r}".format(
        page.auto_reply_channels_combo.currentText(),
        page.nurture_channels_combo.currentText()))
    page.grab().save(str(OUT / "settings-dropdown-run.png"))

    # ---------- 7) 提示语是否真的没了 ----------
    texts = [w.text() for w in page.findChildren(QLabel) if w.text().strip()]
    leftovers = [t for t in texts if "代理 IP =" in t or "所有未单独绑定代理" in t]
    log("[7] 残留提示语 = {}".format(leftovers or "无"))
    log("[7] 空表占位文字 = {!r}".format(page.proxy_empty_hint.text()))

    page.close()
    log("\n完成：临时库 {}".format(tmpdir))


if __name__ == "__main__":
    main()
