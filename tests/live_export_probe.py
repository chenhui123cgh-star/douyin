"""实机验证：评论导出 CSV（全部 / 筛选后），检查行数与内容。

跑法：python tests/live_export_probe.py
"""
from __future__ import annotations

import csv
import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.styles import build_stylesheet  # noqa: E402
from dyops.ui_comment import CommentCollectionPage  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"


def auto_confirm():
    """弹「导出完成/失败」时自动点确定。"""
    def action():
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            return
        for button in dialog.findChildren(QPushButton):
            if button.text().strip() in ("确定", "OK"):
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                return
    QTimer.singleShot(300, action)


def read_rows(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.reader(handle))


def main():
    theme.set_theme("light")
    app = QApplication(sys.argv)
    app.setStyleSheet(build_stylesheet(theme.current_theme()))
    page = CommentCollectionPage()
    page.resize(1180, 720)
    page.show()
    app.processEvents()

    rows = []
    for index in range(6):
        rows.append({
            "aweme_id": "v{}".format(index // 3),
            "comment_id": "c{}".format(index),
            "content": "内容{}".format(index),
            "nickname": "用户{}".format(index),
            "unique_id": "u{}".format(index),
            "ip_label": "北京" if index < 3 else "上海",
            "create_time": 1760000000 + index,
            "gender": "男",
        })
    page.set_comments(rows)
    app.processEvents()

    tmpdir = Path(tempfile.mkdtemp(prefix="dyops-export-"))
    targets = {"path": tmpdir / "all.csv"}

    # ---- 1) 导出全部 ----
    original = page.export_comments_to_csv.__func__  # 只为确保方法存在
    import dyops.ui_comment as module
    real_get = module.QFileDialog.getSaveFileName
    module.QFileDialog.getSaveFileName = staticmethod(
        lambda *args, **kwargs: (str(targets["path"]), "CSV 文件 (*.csv)")
    )
    auto_confirm()
    QTest.mouseClick(page.export_button, Qt.MouseButton.LeftButton)
    app.processEvents()
    data = read_rows(targets["path"]) if targets["path"].exists() else []
    print("[1] 导出全部：文件{}存在，{} 行（含表头），表头={}".format(
        "" if targets["path"].exists() else "未", len(data),
        data[0][:4] if data else "—"))

    # ---- 2) 筛选后导出 ----
    page.ip_filter.setText("北京")
    page.apply_filters()
    app.processEvents()
    targets["path"] = tmpdir / "bj.csv"
    auto_confirm()
    QTest.mouseClick(page.export_button, Qt.MouseButton.LeftButton)
    app.processEvents()
    data = read_rows(targets["path"]) if targets["path"].exists() else []
    print("[2] 筛选北京后导出：{} 行（含表头），序号列={}，IP列={}".format(
        len(data), [row[0] for row in data[1:]], [row[5] for row in data[1:]]))

    module.QFileDialog.getSaveFileName = real_get
    print("临时目录：", tmpdir)
    page.close()
    app.quit()


if __name__ == "__main__":
    main()
