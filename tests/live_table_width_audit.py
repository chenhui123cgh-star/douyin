"""遍历所有页面、所有表格，报告列宽合计与视口宽度的关系（只读）。

同时按「所有可见控件」检查顶部参数行里有没有被子布局压扁的控件
（QCheckBox 也要算，上一版探针只看了 QLabel/QPushButton，漏了勾选框）。
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "src")
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QPushButton,
    QTableWidget,
    QWidget,
)

app = QApplication([])
app.setStyle("Fusion")
from dyops.styles import APP_STYLESHEET  # noqa: E402

app.setStyleSheet(APP_STYLESHEET)

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

database = Database(Path(tempfile.mkdtemp()) / "audit.db")
database.initialize()
with database.connect() as conn:
    conn.execute(
        "insert into nurture_runs(account_id, account_name, mode, state, started_at, reason,"
        " videos_watched, likes, collects, comments_opened, profiles_visited)"
        " values('a1','云旅国际机票','browse','stopped',datetime('now'),'养号已停止',12,7,3,2,5)"
    )
    conn.commit()

for width in (1180, 1024):
    window = MainWindow(
        database=database,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(AppConfig()),
        edge_path="",
    )
    window.resize(width, 700)
    window.show()
    app.processEvents()
    print("\n================ 窗口 {}x700 ================".format(width))
    for index in range(window.stack.count()):
        page = window.stack.widget(index)
        window._select_page(index)
        app.processEvents()
        name = type(page).__name__
        print("\n[{}] {}".format(index, name))
        for table in page.findChildren(QTableWidget):
            if table.columnCount() == 0:
                continue
            widths = [table.columnWidth(i) for i in range(table.columnCount())]
            hidden = [i for i in range(table.columnCount()) if table.isColumnHidden(i)]
            visible_total = sum(w for i, w in enumerate(widths) if i not in hidden)
            label = table.objectName() or "未命名表"
            over = visible_total - table.viewport().width()
            flag = "  <== 超宽 {}px".format(over) if over > 0 else ""
            print("  表[{}] {}行 {}列 合计={} 视口={}{}".format(
                label, table.rowCount(), len(widths) - len(hidden),
                visible_total, table.viewport().width(), flag))
            if over > 0:
                print("     列宽={} 隐藏={}".format(widths, hidden))
        squeezed = []
        for widget in page.findChildren(QWidget):
            if not isinstance(widget, (QLabel, QPushButton, QCheckBox, QComboBox)):
                continue
            if not widget.isVisible():
                continue
            text = widget.text() if hasattr(widget, "text") else (widget.currentText() or "")
            if not str(text).strip():
                continue
            need, have = widget.sizeHint().width(), widget.width()
            if have + 2 < need:
                squeezed.append((str(text)[:16], have, need))
        for text, have, need in squeezed:
            print("  压扁：{!r} {}px/需要{}px".format(text, have, need))
    window.close()
    app.processEvents()
print("\n完成")
