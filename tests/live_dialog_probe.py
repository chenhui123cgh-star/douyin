"""实机检查各页弹窗：打开、读控件、改值、保存/取消。

不触发任何联网操作（登录、采集都不点）。
跑法：python tests/live_dialog_probe.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QPushButton  # noqa: E402

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import APP_STYLESHEET  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402
from dyops.ui_private_message import PrivateMessagePage  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)


def click_text(dialog, texts):
    for button in dialog.findChildren(QPushButton):
        if button.text().strip() in texts and button.isVisible():
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            return button.text().strip()
    return None


def main():
    tmp = tempfile.TemporaryDirectory()
    PrivateMessagePage.SETTINGS_OVERRIDE = QSettings(
        os.path.join(tmp.name, "params.ini"), QSettings.IniFormat
    )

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

    # ---------- 1) 私信任务：配置参数弹窗 ----------
    page = window.private_message_page
    window._select_page(4)
    app.processEvents()
    state = {}

    def inspect_params():
        dialog = page.parameters_dialog
        state["visible"] = dialog.isVisible()
        print("[1] 参数弹窗可见 = {}，尺寸 = {}x{}".format(
            dialog.isVisible(), dialog.width(), dialog.height()))
        print("    单账号上限={} 全局上限={} 间隔={}~{} 秒 每日上限={}".format(
            page.account_limit.value(), page.global_limit.value(),
            page.interval_min_seconds.value(), page.interval_max_seconds.value(),
            page.daily_limit.value()))
        print("    关注/点赞/收藏 勾选 = {} / {} / {}".format(
            page.follow_option.isChecked(), page.like_option.isChecked(),
            page.favorite_option.isChecked()))
        dialog.grab().save(str(OUT / "dialog-params.png"))
        # 改一个值再点「完成」
        page.account_limit.setValue(7)
        clicked = click_text(dialog, {"完成"})
        print("    点按钮 ->", clicked)

    QTimer.singleShot(500, inspect_params)
    QTest.mouseClick(page.configure_params_button, Qt.MouseButton.LeftButton)
    app.processEvents()
    print("[1] 弹窗关闭后 account_limit = {}（QSettings 里 = {}）".format(
        page.account_limit.value(),
        PrivateMessagePage.SETTINGS_OVERRIDE.value("private_message/account_limit")))
    restored = PrivateMessagePage()
    restored._restore_task_parameters()
    print("[1] 新建页面重新读取 account_limit = {}".format(restored.account_limit.value()))

    # ---------- 2) 评论采集：配置筛选弹窗 ----------
    comment = window.comment_page
    window._select_page(3)
    app.processEvents()

    def inspect_filter():
        dialog = comment.filter_dialog
        print("[2] 筛选弹窗可见 = {}，尺寸 = {}x{}".format(
            dialog.isVisible(), dialog.width(), dialog.height()))
        print("    时间={!r} 性别={!r} 手机号={!r} IP={!r} 排除IP={!r}".format(
            comment.time_filter.currentText(), comment.gender_filter.currentText(),
            comment.phone_filter.currentText(), comment.ip_filter.text(),
            comment.exclude_ip_filter.text()))
        dialog.grab().save(str(OUT / "dialog-filter.png"))
        print("    点按钮 ->", click_text(dialog, {"关闭", "取消", "完成"}))

    QTimer.singleShot(500, inspect_filter)
    QTest.mouseClick(comment.configure_filter_button, Qt.MouseButton.LeftButton)
    app.processEvents()

    # ---------- 3) 私信内容：空内容点保存 ----------
    content = window.private_message_content_page
    window._select_page(5)
    app.processEvents()
    QTest.mouseClick(content.save_button, Qt.MouseButton.LeftButton)
    app.processEvents()
    print("[3] 空内容点「保存模板」：页面仍为 {!r}，模板数 = {}".format(
        content.name_input.text(), len(db.list_private_message_templates())))

    window.close()
    PrivateMessagePage.SETTINGS_OVERRIDE = None
    tmp.cleanup()
    app.quit()


if __name__ == "__main__":
    main()
