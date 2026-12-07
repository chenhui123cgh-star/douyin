from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from .browser import EdgeBrowserService
from .config import AppConfig, PROJECT_ROOT, is_frozen
from .database import Database
from .fonts import load_chinese_ui_font
from .kauth_client import (
    KauthClient,
    evaluate_startup_gate,
    looks_like_session_invalid,
    with_silent_relogin,
)
from .security import CredentialStore
from .selector_keys import bootstrap as bootstrap_selectors
from . import selector_keys
from .ticket_gate import build_ticket_gate
from .ui import MainWindow
from .ui_activation import ActivationWindow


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


def _other_instance_alive() -> bool:
    """真的还有别的 run_app 进程吗？

    上次崩溃/被强杀后，命名管道可能被残留的浏览器子进程继承，导致管道还在、
    进程却没了的假象；只凭「能连上管道」就退出会让用户点图标毫无反应。
    """
    import os
    import subprocess

    script = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "($_.Name -eq 'run_app.exe' -or $_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe') "
        "-and $_.CommandLine -like '*run_app*' } | Select-Object -ExpandProperty ProcessId"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = (result.stdout or b"").decode("utf-8", "ignore")
        pids = {int(item) for item in text.split() if item.strip().isdigit()}
    except Exception:  # noqa: BLE001 - 查不到就当没有，别把用户挡在外面
        return False
    pids.discard(os.getpid())
    return bool(pids)


def _resolve_app_icon() -> Optional[Path]:
    """找程序图标：先 ico，再 png；打包后按 exe 目录找，源码按包目录找。"""
    roots = [PROJECT_ROOT / "dyops" / "assets"] if is_frozen() else [Path(__file__).parent / "assets"]
    roots.append(Path(__file__).parent / "assets")
    for root in roots:
        for name in ("whale.ico", "whale_256.png"):
            candidate = root / name
            if candidate.exists():
                return candidate
    return None


def _claim_single_instance(app, name: str = SINGLE_INSTANCE_NAME):
    """占住单实例管道：本进程是第一个就返回监听对象，否则返回 None。

    多开时后登录的会话会把前一个顶掉（服务端 token 失效），前台表现就是
    「用着用着弹账号已过期」，所以必须只跑一个。用本地管道而不是共享内存：
    管道本身既能当锁、又能顺手把旧窗口叫到前面，不需要额外弹窗提示。
    进程退出（含崩溃）时管道由系统回收，不会留下死锁。
    """
    from PySide6.QtNetwork import QLocalServer

    if _activate_running_instance(name):
        if _other_instance_alive():
            return None
        # 管道是上次强杀留下的僵尸：清掉继续启动
        print("[启动] 清理上一次残留的实例管道", flush=True)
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


def _setup_auth_logging(log_dir: Path) -> None:
    """授权日志落到 data/logs/auth.log。

    打包后 console=False，stdout 不可见；日志只能写文件，出问题才查得到。
    重复调用不会挂多个 handler。
    """
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        target = str(log_dir / "auth.log")
        logger = logging.getLogger("dyops.auth")
        for handler in logger.handlers:
            if isinstance(handler, logging.FileHandler) and handler.baseFilename == target:
                return
        handler = logging.FileHandler(target, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    logger.propagate = False


def _log_gate_block(policy, reason, local_version: str, tag: str = "") -> None:
    """记录启动闸门拦截的完整依据：只记 blocked 没法排查是哪个条件触发的。"""
    logging.getLogger("dyops.auth").info(
        "[启动闸门] blocked tag=%s local=%s min=%s latest=%s force=%s kill=%s reason=%s",
        tag, local_version,
        policy.get("min_version"), policy.get("latest_version"),
        policy.get("force_update"), policy.get("kill_switch"),
        reason,
    )


def _forced_update_dialog(update_url: str, reason: str = "") -> None:
    """强制更新/熔断弹窗：只有「立即更新」或「确定」，没有继续使用的入口。

    文案用闸门返回的 reason：熔断（服务端暂停）和版本停用是两种原因，
    以前一律写「当前版本已停用」，用户会误以为更新就能解决。
    """
    import webbrowser

    box = QMessageBox(None)
    box.setWindowTitle("程序已暂停" if "暂停" in reason else "需要更新")
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(reason or "当前版本已停用，请更新到最新版本后再使用。")
    # 去掉右上角关闭按钮，不给“先关掉再说”的入口。
    box.setWindowFlags(
        Qt.WindowType.Dialog
        | Qt.WindowType.CustomizeWindowHint
        | Qt.WindowType.WindowTitleHint
    )
    if update_url:
        box.setStandardButtons(QMessageBox.StandardButton.Yes)
        box.button(QMessageBox.StandardButton.Yes).setText("立即更新")
        box.exec()
        webbrowser.open(update_url)
    else:
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.button(QMessageBox.StandardButton.Ok).setText("确定")
        box.exec()


def main() -> int:
    # 加完壳的原生门禁模块有 10MB 以上，冷加载约 1.7 秒。这里先在后台预热，
    # 用户输卡密的时间足够跑完；等登录后真要解选择器时就不用再等。
    from . import native_gate

    native_gate.prewarm()
    # QtWebEngine（消息聚合里内嵌的真实抖音私信页）要求在 QApplication 之前
    # 设置 AA_ShareOpenGLContexts，并把 --disable-gpu/--no-sandbox 补进内核参数，
    # 否则部分机器（虚拟机 / 远程桌面）会白屏。
    from .chat_embed import prepare_webengine_environment

    prepare_webengine_environment()
    # 显式设置 AppUserModelID：Win10/11 任务栏按它决定图标，不设置会用 exe
    # 默认图标甚至空白块。设置后配合窗口 setWindowIcon 才能正确显示程序 logo。
    try:
        import ctypes as _ctypes

        _ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LocalTools.AI客信通")
    except Exception:  # noqa: BLE001 - 非 Windows 或调用失败不影响启动
        pass
    app = QApplication(sys.argv)
    app.setApplicationName("AI客信通")
    app.setOrganizationName("LocalTools")
    app.setStyle("Fusion")
    load_chinese_ui_font(app)
    # 启动窗口固定浅色皮肤，不跟随主界面保存的夜间主题。
    # 登录完成后再恢复用户主题，主界面仍按原偏好显示。
    from . import theme as _theme
    from .styles import build_stylesheet as _build_stylesheet
    _theme.set_override(_theme.LIGHT)
    app.setStyleSheet(_build_stylesheet(_theme.LIGHT))

    icon_path = _resolve_app_icon()
    icon = QIcon(str(icon_path)) if icon_path is not None else QIcon()
    if icon.isNull() and icon_path is not None:
        # 有的打包环境里 .ico 解不出来，PNG 一般能读：再兜底一次
        png = icon_path.with_name("whale_256.png")
        if png.exists():
            icon = QIcon(str(png))
            icon_path = png
    if not icon.isNull():
        app.setWindowIcon(icon)

    activation_server = _claim_single_instance(app)
    if activation_server is None:
        # 已经有一个在跑：刚才那句 ACTIVATE 已经把它叫到前面了，这里直接退出。
        # 不弹窗、不报错，用户视角就是「点一下就打开了那个窗口」。
        return 0

    config = AppConfig()
    # 上次异常退出（崩溃/被强杀）会留下无头浏览器；启动时先清干净，避免越积越多
    try:
        cleaned = EdgeBrowserService(config).cleanup_orphan_browsers()
        if cleaned:
            print("[启动] 清理残留浏览器进程: {}".format(cleaned), flush=True)
    except Exception:  # noqa: BLE001 - 清理失败不影响启动
        pass
    _setup_auth_logging(config.database_path.parent / "logs")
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

    # ---- 网络验证：任何情况下都必须先通过授权登录，配置缺失不再放行 ----
    kauth = KauthClient(config)
    if not kauth.available():
        QMessageBox.critical(
            None,
            "验证服务未就绪",
            "授权服务配置异常或组件缺失，请重新安装程序后再试。\n\n{}".format(
                kauth.last_error or "请稍后重新打开程序。"
            ),
        )
        return 3

    expire_text = ""
    notice_text = ""
    access_guard = None
    # 心跳可能在主窗口创建之前就失败：这里先占位，创建后再指向窗口，
    # 重登逻辑据此判断有没有界面可刷新。
    main_window = None
    if kauth.available():
        act = ActivationWindow(kauth, icon if not icon.isNull() else None)
        if act.exec() != 1:
            return 0
        # 登录结束，恢复主界面用户保存的日夜主题。
        _theme.clear_override()
        app.setStyleSheet(_build_stylesheet(_theme.current_theme()))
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

        # 启动闸门：强制更新 / 最低版本 / 紧急开关。远程没配置时一律放行；
        # 只在打包产物里拦截，源码运行不受影响。
        gate_policy = kauth.startup_policy()
        gate_ok, gate_reason = evaluate_startup_gate(gate_policy, config.app_version)
        if not gate_ok:
            _log_gate_block(gate_policy, gate_reason, config.app_version, "startup")
            _forced_update_dialog(str(gate_policy.get("download_url") or "").strip(), gate_reason)
            return 6

        # 启动心跳保活
        # 心跳回调运行在 kauth 的子线程里：普通 threading.Thread 没有 Qt 事件
        # 分发器，QTimer.singleShot 排进去根本不会执行（实测回调 0 次）。这里用
        # QObject 信号桥接到主线程，Qt 会自动走 QueuedConnection。
        from PySide6.QtCore import QObject, Signal

        class _HeartbeatBridge(QObject):
            failed = Signal(str)

        heartbeat_bridge = _HeartbeatBridge()
        # 挂到 app 上，避免局部对象被回收后信号断掉。
        app._heartbeat_bridge = heartbeat_bridge

        # 会话失效（token 被顶掉/过期/未登录）不是到期：不注销、不退出，就地重新登录。
        # 两条触发路径共用这里：每 60 秒的到期探测、每 2 分钟的心跳。
        relogin_busy = [False]

        def _restart_program() -> None:
            """关掉当前进程并重启，让用户回到登录流程重新登录。

            数据都在磁盘（data/），重启不丢账号/目标/任务记录；正在跑的任务会中断，
            由启动时的 _close_abandoned_run_state 兜底标成 interrupted。
            打包成 exe 时 sys.executable 就是 run_app.exe；源码运行时用解释器 + run_app.py。
            """
            import os
            import subprocess

            if is_frozen():
                exe = Path(sys.executable)
                if not exe.is_file():
                    return
                # 先启动新进程，再退出当前进程，避免「退出即无窗口」的空档。
                try:
                    subprocess.Popen(
                        [str(exe)], cwd=str(exe.parent),
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except Exception:  # noqa: BLE001 - 起不来就只退出，不阻塞
                    pass
            else:
                script = Path(__file__).resolve()
                try:
                    subprocess.Popen(
                        [sys.executable, str(script)], cwd=str(PROJECT_ROOT),
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except Exception:  # noqa: BLE001
                    pass

        def _resolve_session_lost(reason: str) -> None:
            if relogin_busy[0]:
                return
            relogin_busy[0] = True
            try:
                box = QMessageBox(None)
                box.setWindowTitle("登录状态已失效")
                box.setIcon(QMessageBox.Icon.Warning)
                box.setText("与授权服务器的登录状态已失效，这不是账号到期，续费无效。")
                box.setInformativeText(
                    "服务端返回：{}\n\n重新登录会关闭当前程序并重新启动，"
                    "账号、目标与任务数据都会保留（正在跑的任务会中断）。".format(
                        reason or "未说明原因"
                    )
                )
                relogin_button = box.addButton("重新登录", QMessageBox.ButtonRole.AcceptRole)
                box.addButton("退出程序", QMessageBox.ButtonRole.RejectRole)
                box.setDefaultButton(relogin_button)
                box.exec()
                if box.clickedButton() is not relogin_button:
                    kauth.logout()
                    app.quit()
                    return
                # 重新登录 = 关进程重启，回到启动时的登录流程，避免旧进程残留。
                kauth.logout()
                _restart_program()
                app.quit()
            finally:
                relogin_busy[0] = False

        def _show_heartbeat_failure(reason: str) -> None:
            # 心跳业务失败最常见的原因是 token 被顶掉/过期，不是到期也不该直接退出。
            # 24 小时长任务没人值守，先自己用「记住密码」静默重登并把心跳接回去；
            # 实在登不上才弹窗让人处理。
            if looks_like_session_invalid(reason):
                session = kauth.relogin_saved()
                if session.success:
                    _after_silent_relogin()
                    kauth.start_heartbeat(_on_heartbeat_fail, max_fail=3)
                    if main_window is not None:
                        main_window.statusBar().showMessage(
                            "登录状态已自动恢复，长任务继续运行", 10000
                        )
                    return
            _resolve_session_lost(reason)

        heartbeat_bridge.failed.connect(_show_heartbeat_failure)

        def _on_heartbeat_fail(reason):
            heartbeat_bridge.failed.emit(str(reason))

        kauth.start_heartbeat(_on_heartbeat_fail, max_fail=3)

        # 任务级第二道校验的凭据：登录成功后才有，进程重启即失效。
        if config.access_guard_enabled:
            access_guard = kauth.access_guard(config.access_guard_ttl_hours)
    # ---------------------------------------------------

    # 页面定位数据：源码环境用明文表，打包产物里只有密文，
    # 必须用远程变量 dyops.key 的密钥解开。解不开不是弹窗拦截——
    # 是查表全部落空，采集/私信/养号都找不到页面元素。
    # 放在登录分支之外：未接 Kauth 的开发环境也要能装明文表。
    selector_state = bootstrap_selectors(kauth.remote_var)
    # 关键选择器由服务端下发；打包产物本地不再保存这几项，取不到就是静默失灵。
    remote_rows = kauth.fetch_remote_selectors() if kauth.available() else {}
    installed = selector_keys.install_remote(remote_rows)
    print("[选择器] 远程关键项={}".format(installed), flush=True)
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
        # 常驻只读连接：留住的 -wal/-shm 能让后续每次连接从 ~28ms 降到 ~3ms
        # （本机实测），界面切页与后台任务查询都跟着快。
        database.open_keeper()
        credentials = CredentialStore()
    except Exception as error:
        QMessageBox.critical(
            None,
            "初始化失败",
            str(error).splitlines()[0][:500],
        )
        return 1

    browser_service = EdgeBrowserService(config)

    # 票据落库签名器：本地 HMAC + 服务端签名凭证，两层都过才认（见 ticket_gate.py）。
    ticket_signer, ticket_verifier = build_ticket_gate(config, kauth, database)

    def _after_silent_relogin() -> None:
        """静默重登后同步「任务级第二道校验」的凭据。

        注意：这段在发送线程里执行，只能改普通属性；碰控件（setText/状态栏）会跨线程
        操作界面，可能直接崩，所以有效期标签留给下次进入页面时刷新。
        """
        if main_window is None or not config.access_guard_enabled:
            return
        try:
            main_window._access = kauth.access_guard(config.access_guard_ttl_hours)
        except Exception:  # noqa: BLE001 - 取凭据失败不该影响任务继续
            pass

    def _ticket_provider(fetch):
        """票据取用统一加一层静默重登：会话失效时自己续上，别让长任务半夜停。"""
        if not kauth.available():
            return None
        return with_silent_relogin(fetch, kauth.relogin_saved, on_relogin=_after_silent_relogin)

    window = MainWindow(
        database=database,
        credentials=credentials,
        browser_service=browser_service,
        edge_path=str(browser_path),
        notice_text=notice_text,
        access=access_guard,
        video_ticket_provider=_ticket_provider(kauth.fetch_video_ticket),
        comment_ticket_provider=_ticket_provider(kauth.fetch_comment_ticket),
        message_ticket_provider=_ticket_provider(kauth.fetch_message_ticket),
        nurture_ticket_provider=_ticket_provider(kauth.fetch_nurture_ticket),
        ticket_signer=ticket_signer,
        ticket_verifier=ticket_verifier,
    )
    main_window = window
    _style_all_comboboxes(window)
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
        if kauth.available():
            policy = kauth.startup_policy()
            gate_allowed, gate_reason = evaluate_startup_gate(policy, config.app_version)
            logging.getLogger("dyops.auth").info(
                "[gate-debug] allowed=%r reason=%r policy=%r local=%r",
                gate_allowed, gate_reason, policy, config.app_version,
            )
            if not gate_allowed:
                _log_gate_block(policy, gate_reason, config.app_version, "manual")
                _forced_update_dialog(str(policy.get("download_url") or "").strip(), gate_reason)
                app.quit()
                return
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
                box.setInformativeText("（本次更新暂无说明）")
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.button(QMessageBox.StandardButton.Yes).setText("立即更新")
            box.button(QMessageBox.StandardButton.No).setText("稍后")
            ret = box.exec()
            if ret == QMessageBox.StandardButton.Yes:
                # 下载地址优先用程序详情里配的（download_url），没有再去脚本管理
                # 里按版本取；否则后台配了下载地址，点「立即更新」还提示没有地址。
                url = str(upd.get("download_url") or "").strip() or kauth.get_update_download_url(
                    upd.get("version", "")
                )
                if url:
                    webbrowser.open(url)
                else:
                    QMessageBox.information(None, "提示", "暂未提供下载地址，请稍后再试。")
        else:
            # 用页面统一的 floating toast：手写的 ToolTip 窗口在主屏/多屏环境下
            # 不稳定，用户反馈「没有提示」。
            from .ui_common import show_floating_toast
            show_floating_toast(window, "已是最新版本", "success", duration=2600)
    window.check_update_btn.clicked.connect(_manual_check_update)

    if kauth.available():
        window.user_name_label.setText(kauth.current_username or "已登录")
        if expire_text:
            window.user_expire_label.setText(expire_text)
        window._apply_sidebar_styles()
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
                        tag = "天卡"
                    elif days <= 7:
                        tag = "周卡"
                    elif days <= 31:
                        tag = "月卡"
                    elif days <= 183:
                        tag = "半年卡"
                    else:
                        tag = "年卡"
                    window.plan_label.setText(tag)
                    window._apply_sidebar_styles()
            except Exception:
                pass

        from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal

        # 到期检查：HTTP 请求放后台线程，避免每 60 秒把界面卡住几秒。
        class _ExpireSignals(QObject):
            checked = Signal(dict)

        class _ExpireTask(QRunnable):
            def __init__(self, signals: _ExpireSignals) -> None:
                super().__init__()
                self._signals = signals

            def run(self) -> None:
                try:
                    info = kauth.fetch_expire_info()
                except Exception as error:  # noqa: BLE001 - 探测失败按网络异常处理
                    info = {"network_error": True, "message": str(error)}
                self._signals.checked.emit(info)

        expire_signals = _ExpireSignals()
        # 连续失败次数：网络抖动不能当成到期处理（以前一超时就弹「已过期」并强退）
        expire_net_fail = [0]

        def _on_expire_checked(info: dict) -> None:
            # token 失效/被顶号：重新登录即可，不是到期，不能弹「请续费」并强退。
            if info.get("session_invalid"):
                _resolve_session_lost(info.get("message") or "")
                QTimer.singleShot(60000, _schedule_expire_check)
                return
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
                QTimer.singleShot(15000 if expire_net_fail[0] < 3 else 60000, _schedule_expire_check)
                return
            expire_net_fail[0] = 0
            if info.get("expire_time"):
                window.user_expire_label.setText("有效期至 " + info["expire_time"])
                window._apply_sidebar_styles()
            QTimer.singleShot(60000, _schedule_expire_check)

        def _schedule_expire_check() -> None:
            QThreadPool.globalInstance().start(_ExpireTask(expire_signals))

        expire_signals.checked.connect(_on_expire_checked)
        QTimer.singleShot(60000, _schedule_expire_check)

        # 每小时静默复查一次：强制更新 / 最低版本 / 紧急开关。
        # 与启动闸门用同一套判断，不再单独看脚本版本，避免两套标准打架。
        def _hourly_update_check():
            try:
                policy = kauth.startup_policy()
                gate_allowed, gate_reason = evaluate_startup_gate(policy, config.app_version)
            except Exception:
                # 网络/服务异常不能当成「被拦截」，也不能让这个定时器断掉：
                # 跳过本轮，下一小时继续查。
                QTimer.singleShot(3600000, _hourly_update_check)
                return
            if not gate_allowed:
                _log_gate_block(policy, gate_reason, config.app_version, "hourly")
                _forced_update_dialog(str(policy.get("download_url") or "").strip(), gate_reason)
                app.quit()
                return
            QTimer.singleShot(3600000, _hourly_update_check)
        QTimer.singleShot(3600000, _hourly_update_check)

    # 账号信息、套餐标签、有效期都回填完再显示窗口，避免主界面先露出空账号占位。
    window.prewarm_message_center()  # 窗口不可见时先把 WebEngine 起起来
    window.show()
    _bind_activation(activation_server, window)
    return app.exec()


def _style_all_comboboxes(root) -> None:
    from . import theme

    theme.style_comboboxes(root)


if __name__ == "__main__":
    raise SystemExit(main())
