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
            database_path=Path(temp_dir) / "render_settings.db",
            edge_executable=edge_path,
        )
        database = Database(config.database_path)
        database.initialize()
        window = MainWindow(
            database=database,
            credentials=CredentialStore(),
            browser_service=EdgeBrowserService(config),
            edge_path=str(edge_path),
        )
        window.resize(1180, 760)
        window.show()
        app.processEvents()
        settings_index = len(window.nav_buttons) - 1
        window._select_page(settings_index)
        app.processEvents()
        output = PROJECT_ROOT / "data" / "ui-settings.png"
        if not window.grab().save(str(output), "PNG"):
            raise RuntimeError("Failed to save UI screenshot")
        window.close()
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
