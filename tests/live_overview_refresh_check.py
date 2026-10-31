"""确认概览统计是否只在启动时算一次（切页不回算）。

用临时库，不碰真实数据。
跑法：python tests/live_overview_refresh_check.py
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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import APP_STYLESHEET  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLESHEET)

    tmp = tempfile.mkdtemp(prefix="dyops-overview-")
    db = Database(Path(tmp) / "t.db")
    db.initialize()
    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(AppConfig()),
        edge_path="",
    )
    window.resize(1180, 820)
    window.show()
    app.processEvents()
    overview = window.overview_page

    print("启动后 累计视频 =", overview.stat_video_total.value.text())

    with db.connect() as conn:
        conn.execute(
            "insert into videos(aweme_id,first_collected_at,updated_at) "
            "values('v-test',datetime('now'),datetime('now'))"
        )
        conn.commit()
    with db.connect() as conn:
        print("库里视频数 =", conn.execute("select count(*) from videos").fetchone()[0])

    buttons = {b.text(): b for b in window.nav_buttons}
    QTest.mouseClick(buttons["评论采集"], Qt.MouseButton.LeftButton)
    app.processEvents()
    QTest.mouseClick(buttons["概览"], Qt.MouseButton.LeftButton)
    app.processEvents()
    print("切走再切回 累计视频 =", overview.stat_video_total.value.text())

    overview.refresh()
    app.processEvents()
    print("手动 refresh 累计视频 =", overview.stat_video_total.value.text())

    window.close()
    app.quit()


if __name__ == "__main__":
    main()
