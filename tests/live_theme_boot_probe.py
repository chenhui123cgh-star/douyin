"""复现：持久化夜间模式下「启动后概览页/侧边栏底部发白，切换一次主题才正常」。

跑法：python tests/live_theme_boot_probe.py
产出：data/diagnostics/boot-dark-1-start.png（启动态）
      data/diagnostics/boot-dark-2-after-toggle.png（切换一次后）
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

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import build_stylesheet  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)


def shoot(window, name):
    path = OUT / name
    window.grab().save(str(path))
    print("已保存:", path)


def main():
    # 1) 模拟上次退出时是白天模式，接着用户手动切到夜间
    theme.set_theme("light")
    app = QApplication(sys.argv)
    load_chinese_ui_font(app)
    app.setStyle("Fusion")
    # 2) 照 main.py 启动顺序：先按持久化主题设全局 QSS
    app.setStyleSheet(build_stylesheet(theme.current_theme()))

    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path="",
    )
    window.resize(1360, 860)
    window.show()

    def step_light():
        shoot(window, "boot-light-0.png")
        # 用户点一下主题按钮：白天 → 夜间
        window._apply_theme("dark")
        QTimer.singleShot(700, step_dark_after)

    def step_dark_after():
        shoot(window, "boot-toggle-dark-1.png")
        # 再切白天
        window._apply_theme("light")
        QTimer.singleShot(700, step_light_again)

    def step_light_again():
        shoot(window, "boot-toggle-light-2.png")
        # 再切回夜间（第二次进夜间，检验是否幂等）
        window._apply_theme("dark")
        QTimer.singleShot(700, step_dark_again)

    def step_dark_again():
        shoot(window, "boot-toggle-dark-3.png")
        theme.set_theme("light")
        app.quit()

    QTimer.singleShot(1200, step_light)
    QTimer.singleShot(20000, app.quit)
    app.exec()


if __name__ == "__main__":
    main()
