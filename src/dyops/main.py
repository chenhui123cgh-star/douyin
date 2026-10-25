from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from .browser import EdgeBrowserService
from .config import AppConfig
from .database import Database
from .fonts import load_chinese_ui_font
from .kauth_client import KauthClient
from .security import CredentialStore
from .styles import APP_STYLESHEET
from .ui import MainWindow
from .ui_activation import ActivationWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("抖鲸私信助手")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    app.setStyleSheet(APP_STYLESHEET)

    icon_path = Path(__file__).parent / "assets" / "whale.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    config = AppConfig()
    edge_path = config.resolved_edge_executable()
    if not edge_path:
        QMessageBox.critical(
            None,
            "未找到 Microsoft Edge",
            "请安装 Microsoft Edge 后重新启动程序。",
        )
        return 2

    # ---- 网络验证：未配置 programId 时跳过（开发模式） ----
    kauth = KauthClient(config)
    if config.kauth_program_id and not kauth.available():
        QMessageBox.critical(
            None,
            "验证服务未就绪",
            kauth.last_error + "\n请联系开发者获取正确的 SDK 与配置。",
        )
        return 3

    expire_text = ""
    if kauth.available():
        act = ActivationWindow(kauth, str(icon_path) if icon_path.exists() else None)
        dev_mode = {"on": False}
        act.dev_mode.connect(lambda: dev_mode.update(on=True))
        result = act.exec()
        if result != 1 and not dev_mode["on"]:
            return 0
        if not dev_mode["on"]:
            ok, msg = kauth.check_server_time()
            if not ok:
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(None, "时间异常", msg)
            info = kauth.fetch_expire_info()
            upd = kauth.check_update()
            if upd.get("has_update"):
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.information(
                    None,
                    "发现新版本",
                    "新版本 {}：\n{}\n\n请联系作者获取更新。".format(
                        upd.get("version", ""),
                        upd.get("description", ""),
                    ),
                )
            if info.get("expire_time"):
                expire_text = "有效期至 " + info["expire_time"]
            elif info.get("remain_count"):
                expire_text = "剩余次数 " + str(info["remain_count"])
    # ---------------------------------------------------

    try:
        database = Database(config.database_path)
        database.initialize()
        credentials = CredentialStore()
    except Exception as error:
        QMessageBox.critical(
            None,
            "初始化失败",
            str(error).splitlines()[0][:500],
        )
        return 1

    browser_service = EdgeBrowserService(config)
    window = MainWindow(
        database=database,
        credentials=credentials,
        browser_service=browser_service,
        edge_path=str(edge_path),
    )
    _style_all_comboboxes(window)
    window.show()
    if kauth.available() and not dev_mode["on"]:
        window.user_name_label.setText(kauth.current_username or "已登录")
        if expire_text:
            window.user_expire_label.setText(expire_text)

        from PySide6.QtCore import QTimer
        def _check_expire():
            info = kauth.fetch_expire_info()
            if info.get("expire_time"):
                window.user_expire_label.setText("有效期至 " + info["expire_time"])
            # 检查是否过期：SDK会在接口返回过期时success=False
            # 这里简单判断：如果fetch_expire_info返回空且之前有有效期，可能已过期
            # 实际过期时下次操作会被服务器拒绝
        QTimer.singleShot(60000, _check_expire)

    return app.exec()


def _style_all_comboboxes(root) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QComboBox
    for combo in root.findChildren(QComboBox):
        view = combo.view()
        view.setStyleSheet(
            "QListView { background: #ffffff; border: none; outline: 0; }"
            "QListView::item { min-height: 30px; padding: 6px 12px; border-radius: 6px; }"
            "QListView::item:hover { background: #eff6ff; color: #1e3a8a; }"
            "QListView::item:selected { background: #2563eb; color: #ffffff; }"
        )
        win = view.window()
        win.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        win.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        win.setStyleSheet("background: #ffffff; border: none;")


if __name__ == "__main__":
    raise SystemExit(main())
