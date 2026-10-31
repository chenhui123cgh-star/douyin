"""逐页点击导航，打印每页关键数据与控件状态，并截图。

用来确认「页面切过去之后数据是不是还在、控件是否可用」。
跑法：python tests/live_nav_probe.py
产出：data/diagnostics/nav-*.png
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

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import APP_STYLESHEET  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)


def describe(window, name):
    try:
        _describe(window, name)
    except Exception as error:  # 探针本身别把巡检打断
        print("   !! 读取失败：{}: {}".format(type(error).__name__, error))


def _describe(window, name):
    if name == "概览":
        print("   账号总数={} 有效={} 待验证={}".format(
            window.overview_page.pill_total.value.text(),
            window.overview_page.pill_valid.value.text(),
            window.overview_page.pill_waiting.value.text()))
        print("   今日视频={} 累计视频={} 今日评论={} 累计评论={} 今日私信={}".format(
            window.overview_page.stat_video_today.value.text(),
            window.overview_page.stat_video_total.value.text(),
            window.overview_page.stat_comment_today.value.text(),
            window.overview_page.stat_comment_total.value.text(),
            window.overview_page.stat_sent_today.value.text()))
    elif name == "账号管理":
        table = window.accounts_page.table
        print("   账号表 {} 行，第一行={!r}，代理控件={}".format(
            table.rowCount(),
            table.item(0, 0).text() if table.item(0, 0) else None,
            type(table.cellWidget(0, 6)).__name__ if table.rowCount() else "—"))
    elif name == "视频采集":
        page = window.video_page
        print("   任务表 {} 行，结果表 {} 行，开始按钮={}".format(
            page.task_table.rowCount(), page.result_table.rowCount(),
            page.start_button.isEnabled()))
    elif name == "评论采集":
        page = window.comment_page
        print("   队列表 {} 行，结果表 {} 行（可见 {}），开始按钮={}".format(
            page.queue_table.rowCount(), page.result_table.rowCount(),
            len(page._visible_rows), page.start_button.isEnabled()))
    elif name == "私信任务":
        page = window.private_message_page
        print("   目标表 {} 行，模板下拉 {} 项，当前模板={!r}，启动按钮={}".format(
            page.target_table.rowCount(), page.template_combo.count(),
            page.template_combo.currentText(), page.start_task_button.text()))
    elif name == "私信内容":
        page = window.private_message_content_page
        print("   模板名={!r} 正文长度={} 保存按钮={}".format(
            page.name_input.text(), len(page.editor.toPlainText()),
            page.save_button.isEnabled()))
    elif name == "自动回复":
        page = window.auto_reply_page
        print("   模板下拉 {} 项，记录表 {} 行，账号表 {} 行".format(
            page.template_combo.count(), page.record_table.rowCount(),
            getattr(page, "account_table", None).rowCount()
            if getattr(page, "account_table", None) is not None else "—"))
    elif name == "自动养号":
        page = window.nurture_page
        print("   运行记录 {} 行".format(page.run_table.rowCount()))
    elif name == "系统设置":
        page = window.settings_page
        print("   页签 {} 个：{}，全局代理下拉 {} 项".format(
            page.tabs.count(), [page.tabs.tabText(i) for i in range(page.tabs.count())],
            page.global_proxy_combo.count()))


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("抖鲸私信助手")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)

    config = AppConfig()
    database = Database(config.database_path)
    database.initialize()
    window = MainWindow(
        database=database,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path=str(config.resolved_browser_executable() or ""),
    )
    window.resize(1180, 820)
    window.show()
    app.processEvents()

    buttons = {b.text(): b for b in window.nav_buttons}
    order = list(buttons)
    index = {"i": 0}

    def step():
        if index["i"] >= len(order):
            window.close()
            app.quit()
            return
        name = order[index["i"]]
        QTest.mouseClick(buttons[name], Qt.MouseButton.LeftButton)
        app.processEvents()

        def after():
            print("[{}] 当前 stack 页 = {}".format(name, window.stack.currentIndex()))
            describe(window, name)
            window.grab().save(str(OUT / "nav-{:02d}-{}.png".format(index["i"], name)))
            index["i"] += 1
            QTimer.singleShot(150, step)

        QTimer.singleShot(500, after)

    QTimer.singleShot(800, step)
    QTimer.singleShot(40000, app.quit)
    app.exec()


if __name__ == "__main__":
    main()
