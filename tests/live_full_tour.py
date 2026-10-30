"""真机全页面巡览探针：遍历所有页面 + 两种主题，逐页截图供人工/视觉检查。

用法：python tests/live_full_tour.py
产出：data/diagnostics/tour-{theme}-{page}.png
"""
import os
import sys
import tempfile

for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(k, None)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

from dyops.database import Database
from dyops.security import CredentialStore
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.ui import MainWindow
from dyops import theme

OUT = os.path.join(os.path.dirname(__file__), "..", "data", "diagnostics")
os.makedirs(OUT, exist_ok=True)

PAGES = [
    ("overview", 0, "概览"),
    ("accounts", 1, "账号管理"),
    ("video", 2, "视频采集"),
    ("comment", 3, "评论采集"),
    ("message", 4, "私信任务"),
    ("autoreply", 6, "自动回复"),
    ("nurture", 7, "自动养号"),
    ("settings", 8, "系统设置"),
]


def main():
    app = QApplication.instance() or QApplication([])
    tmp = tempfile.TemporaryDirectory()
    db = Database(os.path.join(tmp.name, "t.sqlite"))
    db.initialize()
    try:
        db.create_account("测试账号1", "test1", "13800000001", "")
        db.create_account("测试账号2", "test2", "13800000002", "")
    except Exception:
        pass

    w = MainWindow(db, CredentialStore(), EdgeBrowserService(AppConfig()), "fixture")
    w.resize(1360, 840)
    w.show()
    app.processEvents()

    for mode in (theme.LIGHT, theme.DARK):
        theme.set_theme(mode)
        w._apply_theme(mode)
        app.processEvents()
        for name, idx, label in PAGES:
            w._select_page(idx)
            app.processEvents()
            app.processEvents()
            path = os.path.join(OUT, f"tour-{mode}-{idx}-{name}.png")
            w.grab().save(path)
            print(f"[{mode}] {idx} {label} -> {path}")
    print("DONE")


if __name__ == "__main__":
    main()
