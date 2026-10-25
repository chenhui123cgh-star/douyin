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
    need_update = False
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
            if info.get("expire_time"):
                expire_text = "有效期至 " + info["expire_time"]
            elif info.get("remain_count"):
                expire_text = "剩余次数 " + str(info["remain_count"])

            # 启动心跳保活
            def _on_heartbeat_fail(reason):
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.critical(None, "连接已断开", "心跳检测失败：{}，程序即将退出。".format(reason))
                app.quit()
            kauth.start_heartbeat(_on_heartbeat_fail, max_fail=3)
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
    # 手动检查更新（不管是否dev模式都连接）
    def _manual_check_update():
        with open("D:/抖鲸私信助手/debug_update.txt", "w", encoding="utf-8") as f:
            f.write("clicked\n")
        window.check_update_btn.setText("检查中…")
        window.check_update_btn.setEnabled(False)
        app.processEvents()
        try:
            with open("D:/抖鲸私信助手/debug_update.txt", "a", encoding="utf-8") as f:
                f.write("checking, available={}\n".format(kauth.available()))
            if kauth.available():
                upd = kauth.check_update()
            else:
                upd = {"has_update": False}
            with open("D:/抖鲸私信助手/debug_update.txt", "a", encoding="utf-8") as f:
                f.write("upd={}\n".format(upd))
        except Exception as e:
            import traceback
            upd = {"has_update": False, "error": str(e)}
            with open("D:/抖鲸私信助手/debug_update.txt", "a", encoding="utf-8") as f:
                f.write("error: {}\n{}".format(e, traceback.format_exc()))
        window.check_update_btn.setText("检查更新")
        window.check_update_btn.setEnabled(True)
        from PySide6.QtWidgets import QMessageBox
        if upd.get("error"):
            QMessageBox.critical(None, "检查更新", "错误：" + upd["error"])
            return
        if upd.get("has_update"):
            import webbrowser
            from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QHBoxLayout
            from PySide6.QtCore import Qt
            dlg = QDialog(None)
            dlg.setWindowTitle("发现新版本")
            dlg.setFixedSize(340, 180)
            dlg.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
            lay = QVBoxLayout(dlg); lay.setContentsMargins(24,24,24,20); lay.setSpacing(10)
            title = QLabel("发现新版本")
            title.setStyleSheet("font-size:16px;font-weight:700;color:#0f172a;")
            lay.addWidget(title)
            msg = QLabel("新版本 {}，是否立即下载更新？".format(upd.get("version","")))
            msg.setStyleSheet("font-size:13px;color:#64748b;")
            lay.addWidget(msg)
            lay.addStretch(1)
            btn_row = QHBoxLayout(); btn_row.addStretch(1)
            btn_no = QPushButton("稍后")
            btn_no.setFixedHeight(36); btn_no.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_no.setStyleSheet("QPushButton{border:1px solid #e2e8f0;background:white;color:#64748b;border-radius:8px;padding:0 20px;font-size:13px;}QPushButton:hover{background:#f1f5f9;}")
            btn_no.clicked.connect(dlg.reject)
            btn_yes = QPushButton("立即更新")
            btn_yes.setFixedHeight(36); btn_yes.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_yes.setStyleSheet("QPushButton{background:#2563eb;color:white;border:none;border-radius:8px;padding:0 20px;font-size:13px;font-weight:600;}QPushButton:hover{background:#1d4ed8;}")
            def _go():
                url = kauth.get_update_download_url(upd.get("version",""))
                if url: webbrowser.open(url)
                dlg.accept()
            btn_yes.clicked.connect(_go)
            btn_row.addWidget(btn_no); btn_row.addWidget(btn_yes)
            lay.addLayout(btn_row)
            dlg.exec()
        else:
            from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout
            from PySide6.QtCore import Qt, QTimer
            toast = QFrame(None)
            toast.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.ToolTip | Qt.WindowType.WindowStaysOnTopHint)
            toast.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            tl = QVBoxLayout(toast); tl.setContentsMargins(24,14,24,14)
            msg = QLabel("已是最新版本")
            msg.setStyleSheet("color:white;font-size:13px;font-weight:600;background:transparent;")
            msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tl.addWidget(msg)
            toast.setStyleSheet("QFrame{background:rgba(15,23,42,0.92);border-radius:10px;}")
            toast.adjustSize()
            from PySide6.QtGui import QGuiApplication
            screen = QGuiApplication.primaryScreen().geometry()
            toast.move(screen.center().x()-toast.width()//2, screen.center().y()-toast.height()//2)
            toast.show()
            QTimer.singleShot(2000, toast.close)
    window.check_update_btn.clicked.connect(_manual_check_update)

    if kauth.available() and not dev_mode["on"]:
        window.user_name_label.setText(kauth.current_username or "已登录")
        if expire_text:
            window.user_expire_label.setText(expire_text)

        if need_update:
            from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout
            from PySide6.QtCore import Qt
            overlay = QFrame(window._active_surface.parentWidget())
            overlay.setStyleSheet("background:rgba(15,23,42,0.92);")
            ol = QVBoxLayout(overlay); ol.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lock = QLabel("🔒")
            lock.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lock.setStyleSheet("font-size:48px;color:#94a3b8;")
            msg = QLabel("请更新后再使用")
            msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
            msg.setStyleSheet("color:white;font-size:16px;font-weight:600;margin-top:12px;")
            sub = QLabel("点击右上角立即更新下载新版本")
            sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sub.setStyleSheet("color:#94a3b8;font-size:12px;margin-top:6px;")
            ol.addWidget(lock); ol.addWidget(msg); ol.addWidget(sub)
            overlay.setGeometry(window.rect())
            overlay.show()
            overlay.raise_()

        from PySide6.QtCore import QTimer
        def _check_expire():
            info = kauth.fetch_expire_info()
            if info.get("expire_time"):
                window.user_expire_label.setText("有效期至 " + info["expire_time"])
        QTimer.singleShot(60000, _check_expire)

        # 每小时静默检查更新
        def _hourly_update_check():
            upd = kauth.check_update()
            if upd.get("has_update"):
                from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton
                from PySide6.QtCore import Qt
                import webbrowser
                dlg = QDialog()
                dlg.setWindowTitle("需要更新")
                dlg.setFixedSize(360, 200)
                dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
                dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                lay = QVBoxLayout(dlg); lay.setContentsMargins(0,0,0,0)
                card = QFrame(); card.setStyleSheet("background:white;border-radius:16px;")
                lay.addWidget(card)
                cl = QVBoxLayout(card); cl.setContentsMargins(28,28,28,24); cl.setSpacing(12)
                title = QLabel("发现新版本")
                title.setStyleSheet("font-size:16px;font-weight:700;color:#0f172a;")
                cl.addWidget(title)
                msg = QLabel("新版本 {}，建议更新后继续使用。".format(upd.get("version","")))
                msg.setStyleSheet("font-size:13px;color:#64748b;")
                cl.addWidget(msg)
                cl.addStretch(1)
                btn = QPushButton("立即更新")
                btn.setFixedHeight(40); btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet("QPushButton{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #2563eb,stop:1 #3b82f6);color:white;border:none;border-radius:10px;font-size:14px;font-weight:600;}QPushButton:hover{background:#1d4ed8;}")
                btn.clicked.connect(lambda: (webbrowser.open(upd["download_url"]) if upd.get("download_url") else None, dlg.accept()))
                cl.addWidget(btn)
                dlg.exec()
        QTimer.singleShot(3600000, _hourly_update_check)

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
