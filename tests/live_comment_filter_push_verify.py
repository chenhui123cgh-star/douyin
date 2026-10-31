"""实机验证：评论采集筛选后的序号 + 右键「推送当前结果」到底推几条。

真的弹出右键菜单、真的点菜单项，不是直接调函数。
跑法：python tests/live_comment_filter_push_verify.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.styles import build_stylesheet  # noqa: E402
from dyops.ui_comment import CommentCollectionPage  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)

ROWS = []
for index in range(10):
    ip = ["北京", "北京", "上海", "广州", "北京", "上海", "广州", "北京", "上海", "广州"][index]
    content = "这个机票怎么买" if index % 2 == 0 else "价格有点贵"
    ROWS.append({
        "aweme_id": "video-{}".format(index // 4 + 1),
        "comment_id": "comment-{}".format(index),
        "content": content,
        "nickname": "用户{}".format(index),
        "unique_id": "user{}".format(index),
        "ip_label": ip,
        "create_time": int(time.time()) - index * 60,
        "gender": "男" if index % 3 else "女",
        "uid": "uid{}".format(index),
        "reply_count": 0,
    })


def pick_menu_item(text: str) -> None:
    """右键菜单弹出来后，用鼠标点指定项（exec 会把它作为返回值）。"""
    def action():
        menu = QApplication.activePopupWidget()
        if not isinstance(menu, QMenu):
            print("  !! 没有弹出右键菜单，实际 = {}".format(type(menu)))
            return
        for item in menu.actions():
            if item.text() == text:
                center = menu.actionGeometry(item).center()
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=center)
                print("  点了菜单项：{}".format(text))
                return
        print("  !! 菜单里没有 {!r}，实际有：{}".format(
            text, [i.text() for i in menu.actions() if not i.isSeparator()]))
    QTimer.singleShot(350, action)


def main() -> None:
    theme.set_theme("light")
    app = QApplication(sys.argv)
    app.setStyleSheet(build_stylesheet(theme.current_theme()))
    page = CommentCollectionPage()
    page.resize(1200, 760)
    page.show()
    app.processEvents()

    pushed = []
    page.private_message_requested.connect(lambda rows: pushed.append(list(rows)))

    page.set_comments(list(ROWS))
    app.processEvents()
    print("[1] 未筛选：表格 {} 行，序号列 = {}".format(
        page.result_table.rowCount(),
        [page.result_table.item(r, 0).text() for r in range(page.result_table.rowCount())]))
    print("[1] 底层数据 {} 条，可见 {} 条".format(len(page._comment_rows), len(page._visible_rows)))

    # ---- 筛选：IP 属地包含「北京」 ----
    page.ip_filter.setText("北京")
    page.apply_filters()
    app.processEvents()
    seq = [page.result_table.item(r, 0).text() for r in range(page.result_table.rowCount())]
    print("[2] 筛选 IP=北京：表格 {} 行，序号列 = {}".format(page.result_table.rowCount(), seq))
    print("    可见行 IP = {}，底层仍是 {} 条".format(
        [row["ip_label"] for row in page._visible_rows], len(page._comment_rows)))
    page.grab().save(str(OUT / "comment-filter-seq.png"))

    # ---- 右键「推送当前结果到私信任务」 ----
    pushed.clear()
    pick_menu_item("推送当前结果到私信任务")
    page._show_comment_context_menu(QPoint(40, 40))
    app.processEvents()
    print("[3] 推送当前结果：收到 {} 条 -> {}".format(
        len(pushed[-1]) if pushed else 0,
        [row["nickname"] for row in pushed[-1]] if pushed else []))

    # ---- 右键「推送选中」，只选第 2 行 ----
    page.result_table.selectRow(1)
    app.processEvents()
    pushed.clear()
    pick_menu_item("推送选中到私信任务")
    page._show_comment_context_menu(QPoint(40, 40))
    app.processEvents()
    print("[4] 推送选中（第 2 行）：收到 {} 条 -> {}".format(
        len(pushed[-1]) if pushed else 0,
        [row["nickname"] for row in pushed[-1]] if pushed else []))

    # ---- 叠加内容筛选：含「机票」+ 北京 ----
    page.contains_filter.setText("机票")
    page.apply_filters()
    app.processEvents()
    seq = [page.result_table.item(r, 0).text() for r in range(page.result_table.rowCount())]
    print("[5] 北京 + 内容含「机票」：{} 行，序号 = {}".format(page.result_table.rowCount(), seq))
    pushed.clear()
    pick_menu_item("推送当前结果到私信任务")
    page._show_comment_context_menu(QPoint(40, 40))
    app.processEvents()
    print("[5] 推送当前结果：收到 {} 条 -> {}".format(
        len(pushed[-1]) if pushed else 0,
        [row["nickname"] for row in pushed[-1]] if pushed else []))

    # ---- 清空筛选后恢复全量 ----
    page.reset_filters()
    app.processEvents()
    seq = [page.result_table.item(r, 0).text() for r in range(page.result_table.rowCount())]
    print("[6] 重置筛选：{} 行，序号 = {}".format(page.result_table.rowCount(), seq))

    page.close()


if __name__ == "__main__":
    main()
