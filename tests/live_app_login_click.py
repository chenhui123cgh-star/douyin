"""真机启动程序并点击「登录账号」的自动化验收脚本。

用途：每次改完代码，真实拉起主窗口（与 run_app.py 同一条装配路径，只是跳过卡密激活），
用真实鼠标点击事件点一次「登录账号」，确认：
1. 主窗口能正常显示、不崩；
2. 点击后能起浏览器、日志出现「浏览器已打开」；
3. 停止后线程能干净退出。

用法（真机，不要 QT_QPA_PLATFORM=offscreen）：

    python tests/live_app_login_click.py --click-login

截图落在 data/diagnostics/ui-login-*.png，日志文本落在 ui-login.log。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.fonts import load_chinese_ui_font
from dyops.security import CredentialStore
from dyops.styles import APP_STYLESHEET
from dyops.ui import MainWindow

DIAG = PROJECT_ROOT / "data" / "diagnostics"


class Harness:
    def __init__(self, app: QApplication, window: MainWindow, click: bool, hold: float) -> None:
        self.app = app
        self.window = window
        self.click = click
        self.hold = hold
        self.shots: list = []
        self.lines: list = []
        self._started = time.monotonic()

    # ------------------------------------------------------------------ 工具
    def log(self, text: str) -> None:
        stamp = "{:6.2f}s".format(time.monotonic() - self._started)
        line = "[{}] {}".format(stamp, text)
        self.lines.append(line)
        print(line, flush=True)

    def shot(self, name: str) -> None:
        DIAG.mkdir(parents=True, exist_ok=True)
        path = DIAG / "ui-login-{}.png".format(name)
        ok = self.window.grab().save(str(path))
        self.shots.append((path, ok))
        self.log("截图 {} -> {}".format(name, "ok" if ok else "FAILED"))

    def status_text(self) -> str:
        page = self.window.accounts_page
        try:
            return page.operation_status.text()
        except Exception:
            return ""

    # ------------------------------------------------------------------ 流程
    def run(self) -> int:
        self.window.resize(1180, 820)
        self.window.show()
        self.app.processEvents()
        self.log("主窗口已显示：{}｜标题={}".format(self.window.isVisible(), self.window.windowTitle()))
        self.log("账号页按钮：{}".format(
            [b.text() for b in self.window.accounts_page.findChildren(type(self.window.accounts_page.login_button))]
        ))

        QTimer.singleShot(2500, self._after_show)
        return self.app.exec()

    def _after_show(self) -> None:
        self.shot("01-idle")
        # 先真的点一下左侧「账号管理」，把登录按钮所在页面切到前台，
        # 这样后面点「登录账号」是一次可见控件上的真实点击。
        nav = {button.text(): button for button in self.window.nav_buttons}
        accounts_nav = nav.get("账号管理")
        if accounts_nav is not None:
            QTest.mouseClick(accounts_nav, Qt.LeftButton)
            self.log("已点击导航：账号管理｜当前页可见={}".format(self.window.accounts_page.isVisible()))
        self.shot("02-accounts")
        if not self.click:
            self.log("未指定 --click-login，结束")
            return self._finish()
        button = self.window.accounts_page.login_button
        self.log("准备点击按钮：{}｜可见={}｜可点={}".format(button.text(), button.isVisible(), button.isEnabled()))
        QTest.mouseClick(button, Qt.LeftButton)
        self.log("已发送鼠标点击事件")
        self._poll_start = time.monotonic()
        QTimer.singleShot(1500, self._poll)

    def _poll(self) -> None:
        status = self.status_text()
        running = bool(self.window.worker and self.window.worker.isRunning())
        elapsed = time.monotonic() - self._poll_start
        if self._shot2_done is False and ("浏览器已打开" in status or elapsed > 6):
            self.shot("02-clicked")
            self._shot2_done = True
            self.log("点击后状态：{}｜worker运行中={}".format(status or "(空)", running))
        if elapsed < 25 and not (self._shot2_done and ("浏览器已打开" in status or elapsed > 12)):
            QTimer.singleShot(800, self._poll)
            return
        self.log("最终状态：{}｜worker运行中={}".format(status or "(空)", running))
        self.shot("03-waiting")
        self.log("停止当前任务…")
        try:
            self.window.stop_current_task()
        except Exception as error:
            self.log("停止异常：{}".format(error))
        QTimer.singleShot(4000, self._after_stop)

    _shot2_done = False

    def _after_stop(self) -> None:
        running = bool(self.window.worker and self.window.worker.isRunning())
        self.log("停止后 worker 运行中={}".format(running))
        self.shot("04-stopped")
        self._finish()

    def _finish(self) -> None:
        DIAG.mkdir(parents=True, exist_ok=True)
        (DIAG / "ui-login.log").write_text("\n".join(self.lines), encoding="utf-8")
        self.window.quit_from_tray()
        self.app.quit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--click-login", action="store_true")
    parser.add_argument("--hold", type=float, default=0.0)
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setApplicationName("抖鲸私信助手")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)
    icon = Path(SRC_ROOT) / "dyops" / "assets" / "whale.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    config = AppConfig()
    database = Database(config.database_path)
    database.initialize()
    credentials = CredentialStore()
    service = EdgeBrowserService(config)
    window = MainWindow(
        database=database,
        credentials=credentials,
        browser_service=service,
        edge_path=str(config.resolved_browser_executable() or ""),
    )
    harness = Harness(app, window, args.click_login, args.hold)
    return harness.run()


if __name__ == "__main__":
    raise SystemExit(main())
