from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from .browser import EdgeBrowserService
from .config import AppConfig
from .database import Database
from .fonts import load_chinese_ui_font
from .kauth_client import KauthClient
from .remote import RemoteGuard, RemoteSession
from .security import CredentialStore
from .selector_keys import bootstrap as bootstrap_selectors
from . import selector_keys
from .ui import MainWindow
from .ui_activation import ActivationWindow


def _print_remote_probe(guard) -> None:
    """把三项远程能力的连通情况打到控制台。

    后台没开通、key 名写错、函数不存在，表现都是同一句「连不上」，
    这里把每项的真实状态和原因分开打出来，排查时不用再猜。
    """
    try:
        rows = guard.probe()
    except Exception:  # noqa: BLE001 - 自检失败不能影响启动
        return
    parts = ["{}={}({})".format(name, state, detail) for name, state, detail in rows]
    try:
        print("[远程自检] " + " | ".join(parts), flush=True)
    except (OSError, UnicodeError):
        pass


def _print_selector_probe() -> None:
    """打一行选择器表状态，排查「表没装好导致找不到元素」时直接看这里。"""
    try:
        print(
            "[选择器] 状态={} 明细={} 条数={}".format(
                selector_keys.status(),
                selector_keys.detail() or "-",
                selector_keys.counts() or "-",
            ),
            flush=True,
        )
    except (OSError, UnicodeError):
        pass


SINGLE_INSTANCE_NAME = "dyops-single-instance-v1"


def _activate_running_instance(name: str = SINGLE_INSTANCE_NAME) -> bool:
    """通知已经在跑的那个窗口「有人又点了一次图标」，返回是否通知到。

    第二个进程连上本地管道就说明前一个还活着，写一句 ACTIVATE 让它自己
    跳到前面，然后本进程立刻退出 —— 用户看到的效果跟微信、QQ 一样：
    双击图标只会把已有窗口叫出来，不会多开、也不弹「程序已在运行」。
    """
    from PySide6.QtNetwork import QLocalSocket

    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(400):
        return False
    try:
        socket.write(b"ACTIVATE")
        socket.flush()
        socket.waitForBytesWritten(400)
        socket.disconnectFromServer()
    except Exception:  # noqa: BLE001 - 通知失败也不影响「已有实例」这个结论
        pass
    return True


def _claim_single_instance(app, name: str = SINGLE_INSTANCE_NAME):
    """占住单实例管道：本进程是第一个就返回监听对象，否则返回 None。

    多开时后登录的会话会把前一个顶掉（服务端 token 失效），前台表现就是
    「用着用着弹账号已过期」，所以必须只跑一个。用本地管道而不是共享内存：
    管道本身既能当锁、又能顺手把旧窗口叫到前面，不需要额外弹窗提示。
    进程退出（含崩溃）时管道由系统回收，不会留下死锁。
    """
    from PySide6.QtNetwork import QLocalServer

    if _activate_running_instance(name):
        return None
    server = QLocalServer()
    # 上次异常退出可能残留同名管道文件，先清掉再监听
    QLocalServer.removeServer(name)
    if not server.listen(name):
        # 两个实例同时启动时会撞在这里：能连上就说明另一个抢先了
        if _activate_running_instance(name):
            return None
        # 连不上又监不了（权限等）：不阻塞启动
    app._activation_server = server
    return server


def _bind_activation(server, window) -> None:
    """把「又启动了一次」的信号绑到窗口上：还原 → 提到最前 → 闪烁任务栏。"""

    def _on_new_connection() -> None:
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            if socket is not None:
                try:
                    socket.close()
                except Exception:  # noqa: BLE001
                    pass
        try:
            restore = getattr(window, "_restore_from_tray", None)
            if callable(restore):
                # 窗口可能被收进托盘了（hide 起来），走窗口自己的还原逻辑
                restore(None)
            else:
                if not window.isVisible():
                    window.show()
                window.showNormal()
                window.raise_()
                window.activateWindow()
            # Windows 上窗口被别的程序挡住时，activateWindow 不一定能抢到焦点，
            # 再闪一下任务栏按钮，用户至少知道程序在哪儿。
            QApplication.alert(window, 0)
        except Exception:  # noqa: BLE001 - 叫不醒窗口不该影响主流程
            pass

    server.newConnection.connect(_on_new_connection)
    # 激活窗口（登录框）期间就有人点过图标的，这里把积压的连接收掉
    if server.hasPendingConnections():
        _on_new_connection()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("抖鲸私信助手")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    # 按持久化的主题应用样式（夜间/白天）。没存过就用夜间。
    from . import theme as _theme
    from .styles import build_stylesheet as _build_stylesheet
    app.setStyleSheet(_build_stylesheet(_theme.current_theme()))

    icon_path = Path(__file__).parent / "assets" / "whale.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    activation_server = _claim_single_instance(app)
    if activation_server is None:
        # 已经有一个在跑：刚才那句 ACTIVATE 已经把它叫到前面了，这里直接退出。
        # 不弹窗、不报错，用户视角就是「点一下就打开了那个窗口」。
        return 0

    config = AppConfig()
    browser_path = config.resolved_browser_executable()
    if not browser_path:
        QMessageBox.critical(
            None,
            "未找到可用的浏览器内核",
            "请安装 Chrome，或在项目环境里执行\n"
            "python -m playwright install chromium\n"
            "下载随程序使用的 Chromium 后重新启动。",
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
    notice_text = ""
    access_guard = None
    remote_guard = None
    if kauth.available():
        act = ActivationWindow(kauth, str(icon_path) if icon_path.exists() else None)
        if act.exec() != 1:
            return 0
        # 启动窗口抓到的公告，主窗口侧边栏顶部接着滚同一条
        notice_text = getattr(act, "notice_text", "") or ""
        ok, msg = kauth.check_server_time()
        if not ok:
            QMessageBox.warning(None, "时间异常", msg)
        info = kauth.fetch_expire_info()
        if info.get("expire_time"):
            expire_text = "有效期至 " + info["expire_time"]
        elif info.get("remain_count"):
            expire_text = "剩余次数 " + str(info["remain_count"])

        # 启动心跳保活
        def _on_heartbeat_fail(reason):
            # 心跳回调在 kauth 的子线程里，必须把弹窗/退出切回主线程
            from PySide6.QtCore import QTimer

            def _show():
                QMessageBox.critical(
                    None, "连接已断开",
                    "心跳检测失败：{}，程序即将退出。".format(reason),
                )
                app.quit()

            QTimer.singleShot(0, _show)
        kauth.start_heartbeat(_on_heartbeat_fail, max_fail=3)

        # 任务级第二道校验的凭据：登录成功后才有，进程重启即失效。
        if config.access_guard_enabled:
            access_guard = kauth.access_guard(config.access_guard_ttl_hours)

        # 远程策略 / 远程函数准入：登录后先看云端是否停机、是否要求更高版本。
        # 这两项不合格直接退出，不进入主界面。
        if config.remote_enabled:
            remote_guard = RemoteGuard(
                RemoteSession(
                    kauth,
                    cache_path=config.remote_cache_path,
                    ttl_seconds=config.remote_cache_ttl_minutes * 60,
                ),
                app_version=config.app_version,
                device_id=kauth.device_id(),
                user_id=kauth.remote_user(),
            )
            ok, remote_msg = remote_guard.preflight()
            if not ok:
                QMessageBox.critical(None, "无法启动", remote_msg)
                return 0
            _print_remote_probe(remote_guard)
    # ---------------------------------------------------

    # 页面定位数据：源码环境用明文表，打包产物里只有密文，
    # 必须用远程变量 dyops.key 的密钥解开。解不开不是弹窗拦截——
    # 是查表全部落空，采集/私信/养号都找不到页面元素。
    # 放在登录分支之外：未接 Kauth 的开发环境也要能装明文表。
    selector_state = bootstrap_selectors(
        kauth.remote_var if config.remote_enabled else None
    )
    _print_selector_probe()
    if selector_state not in ("plain", "cipher"):
        QMessageBox.critical(
            None,
            "功能未解锁",
            "页面定位数据没有解开，采集、私信、养号都无法工作。\n\n"
            "原因：{}\n\n请检查网络和授权状态后重新登录。".format(
                selector_keys.detail() or "未知"
            ),
        )
        return 4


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
        edge_path=str(browser_path),
        notice_text=notice_text,
        access=access_guard,
        remote=remote_guard,
    )
    _style_all_comboboxes(window)
    window.show()
    _bind_activation(activation_server, window)
    # 手动检查更新（不管是否dev模式都连接）
    def _manual_check_update():
        window.check_update_btn.setText("检查中…")
        window.check_update_btn.setEnabled(False)
        app.processEvents()
        try:
            if kauth.available():
                upd = kauth.check_update()
            else:
                upd = {"has_update": False}
        except Exception as e:
            upd = {"has_update": False, "error": str(e)}
        window.check_update_btn.setText("检查更新")
        window.check_update_btn.setEnabled(True)
        if upd.get("error"):
            QMessageBox.critical(None, "检查更新", "错误：" + upd["error"])
            return
        if upd.get("has_update"):
            import webbrowser
            box = QMessageBox(None)
            box.setWindowTitle("发现新版本")
            box.setIcon(QMessageBox.Icon.NoIcon)
            box.setText("新版本 {}，是否立即下载更新？".format(upd.get("version", "")))
            description = str(upd.get("description") or "").strip()
            if description:
                box.setInformativeText("更新内容：\n" + description[:800])
            else:
                box.setInformativeText("（Kauth 后台未填写更新内容）")
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.button(QMessageBox.StandardButton.Yes).setText("立即更新")
            box.button(QMessageBox.StandardButton.No).setText("稍后")
            ret = box.exec()
            if ret == QMessageBox.StandardButton.Yes:
                url = kauth.get_update_download_url(upd.get("version", ""))
                if url:
                    webbrowser.open(url)
                else:
                    QMessageBox.information(None, "提示", "Kauth后台尚未配置下载地址，请联系开发者。")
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

    if kauth.available():
        window.user_name_label.setText(kauth.current_username or "已登录")
        if expire_text:
            window.user_expire_label.setText(expire_text)
        # 根据到期时间设置套餐标签
        if info.get("expire_time"):
            try:
                from datetime import datetime
                exp_str = info["expire_time"]
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                    try:
                        exp_dt = datetime.strptime(exp_str[:19] if len(exp_str) >= 19 else exp_str, fmt)
                        break
                    except Exception:
                        exp_dt = None
                if exp_dt:
                    days = (exp_dt - datetime.now()).days
                    if days <= 1:
                        tag, color, bg = "天卡", "#fca5a5", "rgba(239,68,68,0.2)"
                    elif days <= 7:
                        tag, color, bg = "周卡", "#fdba74", "rgba(249,115,22,0.2)"
                    elif days <= 31:
                        tag, color, bg = "月卡", "#93c5fd", "rgba(59,130,246,0.2)"
                    else:
                        tag, color, bg = "年卡", "#6ee7b7", "rgba(16,185,129,0.2)"
                    window.plan_label.setText(tag)
                    window.plan_label.setStyleSheet(
                        "background:%s;color:%s;font-size:10px;padding:2px 8px;"
                        "border-radius:8px;font-weight:600;" % (bg, color)
                    )
            except Exception:
                pass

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

        # 连续失败次数：网络抖动不能当成到期处理（以前一超时就弹「已过期」并强退）
        expire_net_fail = [0]

        def _check_expire():
            info = kauth.fetch_expire_info()
            if info.get("expired"):
                QMessageBox.warning(
                    None, "账号已到期",
                    "您的账号已过期，请续费后重新登录。\n\n服务端返回：{}".format(
                        info.get("message") or "未说明原因"
                    ),
                )
                kauth.logout()
                app.quit()
                return
            if info.get("network_error"):
                expire_net_fail[0] += 1
                # 前两次按短间隔重试，之后回到正常节奏，全程不退出、不注销
                QTimer.singleShot(15000 if expire_net_fail[0] < 3 else 60000, _check_expire)
                return
            expire_net_fail[0] = 0
            if info.get("expire_time"):
                window.user_expire_label.setText("有效期至 " + info["expire_time"])
            QTimer.singleShot(60000, _check_expire)
        QTimer.singleShot(60000, _check_expire)

        # 每小时静默检查更新
        def _ask_update(upd) -> bool:
            """更新弹窗只有「立即更新」和关闭；点关闭视为不更新，直接退出程序。

            返回 True 表示点了立即更新，False 表示用户关闭了弹窗（调用方需停止循环）。
            """
            import webbrowser
            box = QMessageBox(None)
            box.setWindowTitle("发现新版本")
            box.setIcon(QMessageBox.Icon.NoIcon)
            box.setText("发现新版本 {}，请更新后再使用".format(upd.get("version", "")))
            description = str(upd.get("description") or "").strip()
            if description:
                box.setInformativeText("更新内容：\n" + description[:800])
            box.setStandardButtons(QMessageBox.StandardButton.Yes)
            box.button(QMessageBox.StandardButton.Yes).setText("立即更新")
            if box.exec() == QMessageBox.StandardButton.Yes:
                url = kauth.get_update_download_url(upd.get("version", ""))
                if url:
                    webbrowser.open(url)
                else:
                    QMessageBox.information(None, "提示", "Kauth后台尚未配置下载地址，请联系开发者。")
                return True
            # 点右上角关闭 / 按 Esc：强制退出
            app.quit()
            return False

        def _hourly_update_check():
            keep_running = True
            try:
                upd = kauth.check_update()
                if upd.get("has_update"):
                    keep_running = _ask_update(upd)
            except Exception:
                pass
            finally:
                if keep_running:
                    QTimer.singleShot(3600000, _hourly_update_check)
        QTimer.singleShot(3600000, _hourly_update_check)

    return app.exec()


def _style_all_comboboxes(root) -> None:
    from . import theme

    theme.style_comboboxes(root)


if __name__ == "__main__":
    raise SystemExit(main())
