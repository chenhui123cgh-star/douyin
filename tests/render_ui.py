from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile


os.environ["QT_QPA_PLATFORM"] = "offscreen"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtWidgets import QApplication

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig, find_edge_executable
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.models import AccountProfile, VideoRecord
from dyops.security import CredentialStore
from dyops.styles import APP_STYLESHEET
from dyops.ui import MainWindow


def main() -> int:
    edge_path = find_edge_executable()
    if not edge_path:
        raise RuntimeError("Microsoft Edge is required")
    app = QApplication([])
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)
    with tempfile.TemporaryDirectory() as temp_dir:
        config = AppConfig(
            database_path=Path(temp_dir) / "render.db",
            edge_executable=edge_path,
        )
        database = Database(config.database_path)
        database.initialize()
        account_id = database.create_account(
            "测试账号",
            b"render-only",
            AccountProfile(
                nickname="测试企业账号",
                uid="1234567890123456",
                sec_uid="MS4wLjABAAAAabcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH",
                account_type="enterprise",
            ),
        )
        task_id = database.create_video_task(
            account_id,
            ["风景", "旅行"],
            {"mode": "n3", "headless": True, "max_count": 0},
        )
        database.save_video_batch(
            task_id,
            "风景",
            [
                VideoRecord(
                    aweme_id="7500123456789012345",
                    description="城市夜景与旅行路线示例",
                    create_time=1792560000,
                    nickname="城市观察员",
                    uid="1234567890123456789",
                    sec_uid="MS4wLjABAAAAabcdefghijklmnopqrstuvwxyz0123456789",
                    unique_id="city_view_2026",
                    ip_label="上海",
                    gender="女",
                    age="28",
                    recommend_count=341,
                    admire_count=12,
                    digg_count=12800,
                    comment_count=326,
                    collect_count=1880,
                    share_count=460,
                    play_count=230000,
                )
            ],
        )
        window = MainWindow(
            database=database,
            credentials=CredentialStore(),
            browser_service=EdgeBrowserService(config),
            edge_path=str(edge_path),
        )
        window.resize(1180, 760)
        window.show()
        app.processEvents()
        window._select_page(2)
        window.video_page.keyword_input.setPlainText("风景\n旅行")
        window.refresh_video_page(task_id)
        window.video_page.tabs.setCurrentIndex(1)
        window.video_page.begin_collection_logs("正在启动无头 Edge...")
        window.video_page.append_collection_log("正在采集第 1/2 个关键词：风景")
        window.video_page.append_collection_log("风景：新增 1，去重 0")
        app.processEvents()
        output = PROJECT_ROOT / "data" / "ui-smoke.png"
        if not window.grab().save(str(output), "PNG"):
            raise RuntimeError("Failed to save UI screenshot")
        window.close()
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

