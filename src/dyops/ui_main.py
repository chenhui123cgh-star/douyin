from __future__ import annotations

import json
import os
import random
import shutil
import time
from pathlib import Path

from datetime import datetime
from datetime import timezone
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QPointF, QRectF, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
    QRadialGradient,
)
from playwright.sync_api import sync_playwright

from PySide6.QtWidgets import QApplication, QFileDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QSizeGrip, QStackedWidget, QSystemTrayIcon, QTabWidget, QTableWidget, QVBoxLayout, QWidget

from .backup import create_backup, read_manifest, restore_backup
from .browser import (
    BrowserTaskCancelled,
    EdgeBrowserService,
    cookie_string_from_storage_state,
    essential_cookie_string_from_storage_state,
    parse_cookie_string,
)
from .auto_reply_browser import AutoReplyBrowserTransport
from .auto_reply_runtime import AutoReplyRunner, build_jobs as build_auto_reply_jobs
from .nurture_browser import NurtureBrowserTransport
from .nurture_runtime import NurtureRunner, build_jobs as build_nurture_jobs
from .database import (
    Database,
)
from .models import (
    BatchCheckItem,
    BatchCheckResult,
    CapturedSession,
    CommentCollectionResult,
    SessionCheckResult,
    SessionStatus,
    VideoCollectionResult,
)
from .security import CredentialStore
from .styles import build_stylesheet
from . import theme
from . import hardware
from . import ai_keywords
from .concurrency import run_in_channels
from .config import is_frozen
from .workers import BrowserTaskThread
from .private_message_browser import PrivateMessageBrowserTransport
from .private_message_runtime import PauseControl, PrivateMessageRunner
from .private_message_handoff import VerificationViewSession
from .ui_private_verification import PrivateVerificationDialog
from .ui_common import (
    ConfirmDialog,
    FramelessTitleBar,
    NavButton,
    NoticeTicker,
    PlaceholderPage,
    StatusBadgeDelegate,
    UserCellDelegate,
    navigation_icon,
    line_icon,
    show_confirm_dialog,
    show_floating_toast,
    show_info_dialog,
    NAVIGATION_ICONS,
    style_menu,
)
from .avatars import AvatarService
from .ui_accounts import AccountsPage
from .ui_auto_reply import AutoReplyPage
from .ui_comment import CommentCollectionPage
from .ui_dashboard import DashboardPage
from .frame_bus import stop_screencast
from .log_persist import LogPersister
from .ui_guide import GuidePage
from .ui_live import LivePage
from . import live_accounts
from . import live_engine
from . import live_rules
from . import live_store
from .ui_message_center import MessageCenterPage
from .ui_nurture import NurturePage
from .ui_overview import OverviewPage
from .ui_private_message import PrivateMessageContentPage, PrivateMessagePage
from .ui_settings import SettingsPage
from .ui_video import VideoCollectionPage
from .video_ticket import VideoTicketLease


class _PersistingRunner:
    """把「跑完把刷新过的登录态写回库」这一步包进 runner，供并行通道使用。

    并行时每条通道各建一套 transport，谁跑完谁自己落库，互不影响。
    """

    def __init__(self, runner, transport, persist) -> None:
        self._runner = runner
        self._transport = transport
        self._persist = persist

    def run(self, jobs, stop_event, progress):
        try:
            return self._runner.run(jobs, stop_event, progress)
        finally:
            try:
                self._persist(self._transport)
            except Exception:
                pass


class WorkspaceSurface(QWidget):
    """B · 雾面白昼的工作区底层：垂直雾面渐变 + 三处冷蓝环境光。

    HTML 预览里的 ambient 是 ``radial-gradient``；Qt 没有 ``backdrop-filter``，
    但 QPainter 可以画出同样的「底层光晕」，再让上层的半透明侧栏/卡片透出来，
    这就是桌面端能做到的最接近雾面玻璃的近似。
    """

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 虚函数名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        width = max(rect.width(), 1)
        height = max(rect.height(), 1)
        dark = theme.is_dark()

        base = QLinearGradient(0.0, 0.0, 0.0, float(height))
        if dark:
            base.setColorAt(0.0, QColor("#0C1828"))
            base.setColorAt(0.58, QColor("#0A1421"))
            base.setColorAt(1.0, QColor("#08111C"))
        else:
            base.setColorAt(0.0, QColor("#F5F9FF"))
            base.setColorAt(0.58, QColor("#EDF3FB"))
            base.setColorAt(1.0, QColor("#EAF1FA"))
        painter.fillRect(rect, QBrush(base))

        # (中心 x 比例, 中心 y 比例, 半径比例, 颜色)；位置和 HTML 的 ambient 对齐
        glows = (
            (0.06, -0.12, 0.55, QColor(37, 99, 235, 56) if dark else QColor(147, 197, 253, 140)),
            (0.96, 0.04, 0.50, QColor(56, 189, 248, 33) if dark else QColor(191, 219, 254, 153)),
            (0.46, 1.12, 0.66, QColor(37, 99, 235, 26) if dark else QColor(96, 165, 250, 41)),
        )
        for cx, cy, radius, color in glows:
            radial = QRadialGradient(
                QPointF(width * cx, height * cy), width * radius
            )
            radial.setColorAt(0.0, color)
            end_color = QColor(color)
            end_color.setAlpha(0)
            radial.setColorAt(1.0, end_color)
            painter.fillRect(rect, QBrush(radial))

        painter.end()


class _CardSheen(QWidget):
    """B 卡片顶部高光层：只画 sheen，不接管鼠标，压在卡片内容下面。"""

    RADIUS = 14.0

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAutoFillBackground(False)
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.show()
        self.lower()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 虚函数名
        parent = self.parentWidget()
        if obj is parent and event.type() == QEvent.Type.Resize:
            self.setGeometry(parent.rect())
        return super().eventFilter(obj, event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 虚函数名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        sheen = QLinearGradient(0.0, 0.0, 0.0, float(rect.height()))
        if theme.is_dark():
            sheen.setColorAt(0.0, QColor(255, 255, 255, 15))
            sheen.setColorAt(0.46, QColor(255, 255, 255, 3))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 3))
        else:
            sheen.setColorAt(0.0, QColor(255, 255, 255, 166))
            sheen.setColorAt(0.46, QColor(255, 255, 255, 26))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 26))
        painter.setClipPath(path)
        painter.fillPath(path, QBrush(sheen))
        painter.end()


# QSS 负责底色的内容卡：给它们补 B 的投影与顶部高光
_CARD_DEPTH_NAMES = frozenset(
    {
        "panel",
        "commentControlsCard",
        "embeddedPanel",
        "collectionControls",
        "collectionLogPanel",
    }
)


def _window_icon() -> QIcon:
    """取程序图标：优先 assets/whale.ico，退回应用级图标。

    主窗口是无边框窗口，自身不设图标时任务栏按钮只能退回系统默认图标
    （表现为浅色空白方块），所以显式设一次。
    """
    candidate = Path(__file__).parent / "assets" / "whale.ico"
    if candidate.exists():
        icon = QIcon(str(candidate))
        if not icon.isNull():
            return icon
    return QApplication.windowIcon()


_WIN_SETTINGS_ORG = "LocalTools"
_WIN_SETTINGS_APP = "DataOperationsConsole"


def _center_window(window) -> None:
    screen = QApplication.primaryScreen()
    if screen is None:
        return
    area = screen.availableGeometry()
    window.move(area.center() - window.rect().center())


def _restore_window_state(window) -> None:
    """恢复上次窗口位置/大小；没有记录时（第一次启动）居中打开。

    规则只有一条：用户把窗口挪到哪，下次就在哪。不做任何「自动拉回」——
    挪到副屏、挪到屏幕边缘、挪到只剩一条边，都按用户的意思还原，绝不
    自作主张居中。只有从来没存过位置（真第一次启动）才居中。
    """
    settings = QSettings(_WIN_SETTINGS_ORG, _WIN_SETTINGS_APP)
    restored = False
    try:
        geometry = settings.value("window_geometry")
        if geometry is not None:
            # 必须用 saveGeometry() 的字节串喂 restoreGeometry()，存 QRect 是不认的
            restored = bool(window.restoreGeometry(geometry))
    except Exception:  # noqa: BLE001 - 老版本留下的脏值不该拦住启动
        restored = False
    if not restored:
        _center_window(window)
        return
    if window.windowState() & Qt.WindowState.WindowMaximized:
        return
    # restoreGeometry 会按窗口边框做补偿，实测无边框窗口会偏移几个像素
    # （80,60 → 80,51）。这里用存下来的坐标再对齐一次，保证原位。
    try:
        pos = settings.value("window_pos")
        if pos is not None:
            window.move(int(pos[0]), int(pos[1]))
    except Exception:  # noqa: BLE001 - 老格式没有这个键，restoreGeometry 的结果就够用
        pass


def _save_window_state(window) -> None:
    settings = QSettings(_WIN_SETTINGS_ORG, _WIN_SETTINGS_APP)
    try:
        # saveGeometry 自带最大化/普通态标记，restoreGeometry 会一并还原
        settings.setValue("window_geometry", window.saveGeometry())
        # 位置单独存一份：restoreGeometry 会做边框补偿，无边框窗口会偏几像素
        pos = window.pos()
        settings.setValue("window_pos", [pos.x(), pos.y()])
        # 必须显式落盘一次：Windows 注册表后端是即写的，但换成 ini 等其它后端
        # 时 QSettings 有缓冲，而退出走 os._exit(0)，不会给析构写盘的机会。
        settings.sync()
    except Exception:  # noqa: BLE001 - 存不下只是下次回默认，不该影响退出
        pass


class MainWindow(QMainWindow):
    # 直播监控跑在 worker 线程里，界面刷新必须走信号回主线程；
    # 直接改控件会偶发崩溃（Qt 不允许跨线程更新 UI）。
    live_status_changed = Signal(str, str, str)
    live_refresh_tick = Signal()

    video_record_saved = Signal(str)
    comment_batch_saved = Signal(str)
    private_verification_requested = Signal(object)

    def __init__(
        self,
        database: Database,
        credentials: CredentialStore,
        browser_service: EdgeBrowserService,
        edge_path: str,
        notice_text: str = "",
        access: Optional[object] = None,
        video_ticket_provider: Optional[Callable[[], dict]] = None,
        comment_ticket_provider: Optional[Callable[[], dict]] = None,
        message_ticket_provider: Optional[Callable[[], dict]] = None,
        nurture_ticket_provider: Optional[Callable[[], dict]] = None,
        ticket_signer: Optional[Callable[[float], str]] = None,
        ticket_verifier: Optional[Callable[[float, str], bool]] = None,
    ) -> None:
        super().__init__()
        self.database = database
        # 运行期授权凭据。None 表示不启用任务级校验（开发模式 / 未接入 Kauth）。
        self._access = access
        self._video_ticket_provider = video_ticket_provider
        self._comment_ticket_provider = comment_ticket_provider
        self._message_ticket_provider = message_ticket_provider
        self._nurture_ticket_provider = nurture_ticket_provider
        # 票据落库签名：正常环境由 main 注入，源码/无密钥时保持 None（不签名也不校验）。
        self._ticket_signer = ticket_signer
        self._ticket_verifier = ticket_verifier
        self._message_ticket_lease = None
        if message_ticket_provider is not None:
            ticket_setting = "kauth.message_ticket_expires_at"

            def persist_message_ticket(seconds):
                expires_at = datetime.now(timezone.utc).timestamp() + seconds
                self.database.set_setting(ticket_setting, str(expires_at))
                self.database.set_setting(
                    ticket_setting + ".sig",
                    self._ticket_signer(expires_at) if self._ticket_signer else "",
                )

            self._message_ticket_lease = VideoTicketLease(
                message_ticket_provider,
                label="消息发送",
                on_lease=persist_message_ticket,
            )
            try:
                saved_expiry = float(self.database.get_setting(ticket_setting, "0"))
                saved_sig = self.database.get_setting(ticket_setting + ".sig", "")
                if self._ticket_verifier and not self._ticket_verifier(saved_expiry, saved_sig):
                    # 签名对不上（手改了到期时间）→ 当作没有票据，重新取票。
                    saved_expiry = 0.0
                remaining = saved_expiry - datetime.now(timezone.utc).timestamp()
                self._message_ticket_lease.restore(remaining)
            except (TypeError, ValueError):
                pass
        self._nurture_ticket_lease = None
        if nurture_ticket_provider is not None:
            ticket_setting = "kauth.nurture_ticket_expires_at"

            def persist_nurture_ticket(seconds):
                expires_at = datetime.now(timezone.utc).timestamp() + seconds
                self.database.set_setting(ticket_setting, str(expires_at))
                self.database.set_setting(
                    ticket_setting + ".sig",
                    self._ticket_signer(expires_at) if self._ticket_signer else "",
                )

            self._nurture_ticket_lease = VideoTicketLease(
                nurture_ticket_provider,
                label="自动养号",
                on_lease=persist_nurture_ticket,
            )
            try:
                saved_expiry = float(self.database.get_setting(ticket_setting, "0"))
                saved_sig = self.database.get_setting(ticket_setting + ".sig", "")
                if self._ticket_verifier and not self._ticket_verifier(saved_expiry, saved_sig):
                    saved_expiry = 0.0
                remaining = saved_expiry - datetime.now(timezone.utc).timestamp()
                self._nurture_ticket_lease.restore(remaining)
            except (TypeError, ValueError):
                pass
        self.database.recover_private_message_runs()
        # 同上：上次被强关的话，养号记录会永远停在「运行中、计数全 0」。
        try:
            self.database.recover_nurture_runs()
        except Exception:  # noqa: BLE001 - 恢复失败不该挡住启动
            pass
        self.credentials = credentials
        self.browser_service = browser_service
        # 启动窗口里拿到的公告，原样搬到侧边栏顶部（拿不到就显示「暂无公告」）
        self._notice_text = (notice_text or "").strip()
        # 让浏览器层能按账号取代理（设置里的「代理IP / 全局代理」真正生效）。
        # 没配置代理时返回空串，加代理参数的行为与以前完全一致。
        self.browser_service.set_proxy_provider(
            lambda account_id="": self.database.resolve_proxy_for_account(account_id)
        )
        self.worker: Optional[BrowserTaskThread] = None
        self._success_handler: Optional[Callable[[object], None]] = None
        self._active_surface: Optional[QWidget] = None
        # 自动回复独立槽位：允许和主任务（采集/私信）同时跑，状态必须分开，
        # 否则两边的进度与结果会互相串到对方页面。自动养号仍然独占，启动时同时检查两个槽。
        self.auto_reply_worker: Optional[BrowserTaskThread] = None
        self._auto_reply_success_handler: Optional[Callable[[object], None]] = None
        self._auto_reply_surface: Optional[QWidget] = None
        # 账号操作独立槽位：登录/校验/重新验证/Cookie 重登不再被采集任务阻塞，
        # 有账号需要重新登录时，其他任务在跑也能对这个账号操作。
        self.accounts_worker: Optional[BrowserTaskThread] = None
        self._accounts_success_handler: Optional[Callable[[object], None]] = None
        self._accounts_surface: Optional[QWidget] = None
        self._pending_video_restart: Optional[str] = None
        self._pending_video_verification: Optional[str] = None
        self._pending_comment_verification: Optional[str] = None
        self._private_pause = None
        # 当前私信 run 的 id：停止看门狗强杀 worker 时 runner 的 finally 不会执行，
        # 需要靠它把 run 从 running 补写成终态（owner_pid 是本进程时，recover 恒判
        # 活着、回收不了，此后每次启动都会报「已有私信任务运行中」）。
        self._current_private_run_id: Optional[str] = None
        self._auto_reply_pause = None
        self._nurture_pause = None
        self._private_verification_dialog = None
        # 任务结束提醒用的托盘图标，首次需要时再建，保持引用避免被回收
        self._tray_icon: Optional[QSystemTrayIcon] = None
        # 点关闭只收进托盘：只有托盘菜单「退出程序」或外部 app.quit() 才真的退出
        self._force_quit = False
        self._tray_hint_shown = False
        self.private_verification_requested.connect(self._open_private_verification_dialog)

        # 采集期间的刷新合并：避免每条记录都重查全库并重建整张表造成卡顿
        self._video_refresh_dirty = False
        self._comment_refresh_dirty = False
        # 评论增量刷新游标：已渲染的最大 rowid
        self._comment_cursor_rowid = None
        # 采集线程回填过资料的 sec_uid，供界面就地刷新对应行
        self._pending_profile_secs = set()
        self._video_refresh_timer = QTimer(self)
        self._video_refresh_timer.setSingleShot(True)
        self._video_refresh_timer.setInterval(400)
        self._video_refresh_timer.timeout.connect(self._flush_video_refresh)
        self._comment_refresh_timer = QTimer(self)
        self._comment_refresh_timer.setSingleShot(True)
        self._comment_refresh_timer.setInterval(400)
        self._comment_refresh_timer.timeout.connect(self._flush_comment_refresh)

        self.setWindowTitle("AI客信通")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setWindowIcon(_window_icon())
        self.setMinimumSize(1120, 700)
        # 卡片 + 任务画面 + 日志侧栏一起看时 840 太矮，默认拉高到 980；
        # 宽度默认 1400（比旧 1360 略宽，概览三列更舒展）；
        # 但在 1366x768 这类屏幕仍要按可用区域收（否则标题栏/状态栏被切掉）。
        default_width, default_height = 1400, 980
        screen = QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.resize(
                min(default_width, max(1120, available.width() - 80)),
                min(default_height, max(700, available.height() - 40)),
            )
        else:
            self.resize(default_width, default_height)

        # 位置/大小在首次显示时恢复（见 showEvent）：这里改窗口状态会触发
        # changeEvent，而那时标题栏还没建好，会把启动搞崩。
        self._window_state_restored = False

        central = WorkspaceSurface()
        central.setObjectName("workspace")
        central.setObjectName("workspace")
        root_v = QVBoxLayout(central)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        self.title_bar = FramelessTitleBar(self, "")
        root_v.addWidget(self.title_bar)
        # 公告条要贴住窗口最左边：标题栏默认左内边距 20px，这里收窄到 8px。
        self.title_bar.layout().setContentsMargins(8, 0, 6, 0)

        # 公告条贴在窗口最顶部那一行（标题栏左侧空白处），贴着最左边：
        # 一行文字，太长就向左滚动。
        self.notice_bar = NoticeTicker(self._notice_text, self.title_bar)
        self.notice_bar.setFixedHeight(26)
        # 鼠标穿透：公告条铺在标题栏上，不穿透的话按住它拖不动窗口。
        self.notice_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.title_bar.set_center_widget(self.notice_bar)

        # 顶部状态标签（浏览器状态/账号/有效/待验证）已移除，标题栏右侧只保留
        # 主题切换按钮与窗口控制按钮。
        self.title_bar.status_host.setLayout(
            QHBoxLayout(self.title_bar.status_host)
        )
        self.title_bar.status_host.layout().setContentsMargins(0, 0, 0, 0)
        self.title_bar.status_host.layout().setSpacing(0)

        # 主题切换按钮：仅图标（月亮/太阳），放在标题栏右上角、最小化按钮之前
        self.theme_toggle_btn = QPushButton()
        self.theme_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_toggle_btn.setFixedSize(30, 30)
        self.theme_toggle_btn.setCheckable(True)
        self.theme_toggle_btn.clicked.connect(self._toggle_theme)
        tb_layout = self.title_bar.layout()
        tb_layout.insertWidget(tb_layout.indexOf(self.title_bar.min_button), self.theme_toggle_btn)

        shell = QHBoxLayout()
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self.setCentralWidget(central)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(232)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 0, 12, 12)
        sidebar_layout.setSpacing(2)

        brand_area = QFrame()
        brand_area.setObjectName("brandArea")
        brand_layout = QHBoxLayout(brand_area)
        brand_layout.setContentsMargins(8, 12, 8, 12)
        brand_layout.setSpacing(10)
        brand_logo = QLabel()
        brand_logo.setObjectName("brandLogo")
        brand_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_logo.setFixedSize(34, 34)
        _logo_path = Path(__file__).parent / "assets" / "whale_64.png"
        if _logo_path.exists():
            brand_logo.setPixmap(
                QPixmap(str(_logo_path)).scaled(
                    34, 34,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        brand = QLabel("AI客信通")
        brand.setObjectName("brandLabel")
        brand_subtitle = QLabel("抖音私信营销工作台")
        brand_subtitle.setObjectName("brandSubtitle")
        brand_text.addWidget(brand)
        brand_text.addWidget(brand_subtitle)
        brand_layout.addWidget(brand_logo)
        brand_layout.addLayout(brand_text)
        brand_layout.addStretch(1)
        sidebar_layout.addWidget(brand_area)

        self.stack = QStackedWidget()
        self.overview_page = OverviewPage(database=database)
        # 实况大屏：任务运行 + 运行日志合到一页，各功能页的日志卡不再显示。
        self.dashboard_page = DashboardPage()
        self.accounts_page = AccountsPage()
        self.video_page = VideoCollectionPage(keyword_suggester=self._suggest_keywords)
        self.comment_page = CommentCollectionPage()
        self.comment_page.set_database(database)
        self.live_page = LivePage()
        self.live_page.set_database(database)
        self.private_message_page = PrivateMessagePage()
        self.private_message_page.set_database(database)
        self.private_message_content_page = PrivateMessageContentPage()
        self.private_message_content_page.set_database(database)
        # 启动私信任务前要检查私信内容页的模板有没有未保存的修改。
        self.private_message_page.set_content_page(self.private_message_content_page)
        self.settings_page = SettingsPage()
        self.settings_page.set_database(database)
        self.settings_page.auto_solve_changed.connect(self.browser_service.set_auto_solve)
        self.browser_service.set_auto_solve(
            database.get_setting("auto_solve_captcha", "1") == "1"
        )
        self.browser_service.set_mute_audio(
            database.get_setting("mute_browser_audio", "1") == "1"
        )
        self.settings_page.mute_audio_changed.connect(self.browser_service.set_mute_audio)
        self.settings_page.log_retention_changed.connect(self._apply_log_retention)
        self.auto_reply_page = AutoReplyPage()
        self.auto_reply_page.set_database(database)
        self.nurture_page = NurturePage()
        self.guide_page = GuidePage()
        self.message_center_page = MessageCenterPage()
        self.nurture_page.set_database(database)
        self.message_center_page.set_database(database)
        # 内嵌页面靠注入该账号的最新 cookie 拿到登录态
        self.message_center_page.set_credentials(credentials)
        # 真实头像：账号管理 + 消息聚合共用一套缓存/后台抓取
        self.avatar_service = AvatarService(database, credentials, self)
        self.accounts_page.set_avatar_service(self.avatar_service)
        self.message_center_page.set_avatar_service(self.avatar_service)
        self._wire_avatar_providers()
        # 聚合页跟随账号代理：用与浏览器服务同一套解析（含代理池/全局代理）
        self.message_center_page.set_proxy_provider(
            lambda account_id="": self.database.resolve_proxy_for_account(account_id)
        )
        self.message_center_page.unread_changed.connect(self._on_message_center_unread)
        pages: List[Tuple[str, QWidget]] = [
            ("概览", self.overview_page),
            ("实况大屏", self.dashboard_page),
            ("账号管理", self.accounts_page),
            ("消息聚合", self.message_center_page),
            ("视频采集", self.video_page),
            ("评论采集", self.comment_page),
            ("直播截流", self.live_page),
            ("私信任务", self.private_message_page),
            ("私信内容", self.private_message_content_page),
            ("自动回复", self.auto_reply_page),
            ("自动养号", self.nurture_page),
            ("使用教程", self.guide_page),
            ("系统设置", self.settings_page),
        ]
        # 分组标题按页面名挂靠：这样以后插入/删除页面不用再改索引常量。
        section_before = {
            "概览": "工作台",
            "视频采集": "采集流程",
            "自动回复": "互动运营",
                }

        self.nav_buttons: List[QPushButton] = []
        for index, (label, page) in enumerate(pages):
            section_text = section_before.get(label)
            if section_text:
                section = QLabel(section_text)
                section.setObjectName("navSection")
                sidebar_layout.addWidget(section)
            button = NavButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setIcon(navigation_icon(NAVIGATION_ICONS[label]))
            button.setIconSize(QSize(20, 20))
            button.clicked.connect(lambda checked=False, i=index: self._select_page(i))
            sidebar_layout.addWidget(button)
            self.nav_buttons.append(button)
            self.stack.addWidget(page)

        # 页面根容器透明，让底层 WorkspaceSurface 的雾面渐变透出来；
        # 卡片/表格/输入框各自有自己的底色，不受影响。
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            if page is not None:
                page.setProperty("pageRoot", True)

        # 页面都建好后再把「日志保留条数」套到各页面日志面板。
        # 这里不要在外面 int()：设置值被写脏（旧版本写入 / 手动改库 / 同步盘弄坏）
        # 就会在 MainWindow.__init__ 里抛 ValueError，整个程序起不来，
        # 连「设置坏了请重置」的提示都给不出 —— 交给 _apply_log_retention 内部兜底。
        self._apply_log_retention(None, trim=False)
        # 页面都建好后把各页日志挂到统一总线，并让实况大屏知道有哪几个任务。
        self._register_dashboard_sources()
        self.dashboard_page.stop_requested.connect(self._on_dashboard_stop)
        self.dashboard_page.pause_requested.connect(self._on_dashboard_pause)
        # 实况大屏的运行状态直接挂在侧边栏菜单右侧（运行中 / 未运行）。
        self.dashboard_page.running_count_changed.connect(self._on_dashboard_running_state)
        self._on_dashboard_running_state(len(self.dashboard_page.running_keys()))
        # 进度条：从各页面已有的计数里取（不动 runner 接口），2.5 秒同步一次
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(2500)
        self._progress_timer.timeout.connect(self._sync_task_progress)
        self._progress_timer.start()
        # 运行日志落库：默认保留 2 天；启动时先清过期、再把最近两天回灌给大屏。
        self.log_persister = LogPersister(database, parent=self)
        self.log_persister.start()
        app_instance = QApplication.instance()
        if app_instance is not None:
            app_instance.aboutToQuit.connect(self.log_persister.stop)

        sidebar_layout.addStretch(1)

        # 账号名 / 卡类型 / 有效期 / 检查更新已挪到「概览」页顶部（见 ui_overview
        # 的 _build_account）。这里保留同名属性指向那边的控件，main.py 里回填
        # 账号信息、套餐标签、有效期的四处调用不用改。
        self.user_name_label = self.overview_page.account_name_label
        self.plan_label = self.overview_page.plan_label
        self.user_expire_label = self.overview_page.user_expire_label
        self.check_update_btn = self.overview_page.check_update_btn

        shell.addWidget(sidebar)
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        right_col.addWidget(self.stack, 1)
        bottom_bar = QFrame()
        bottom_bar.setObjectName("bottomBar")
        bottom_row = QHBoxLayout(bottom_bar)
        bottom_row.setContentsMargins(0, 0, 0, 0)
        self._size_grip = QSizeGrip(bottom_bar)
        self._size_grip.setFixedSize(12, 12)
        bottom_row.addStretch(1)
        bottom_row.addWidget(self._size_grip)
        right_col.addWidget(bottom_bar)
        shell.addLayout(right_col, 1)
        root_v.addLayout(shell, 1)
        self.statusBar().hide()

        self.accounts_page.login_requested.connect(self.start_login)
        self.accounts_page.cookie_import_requested.connect(self.start_cookie_import)
        self.accounts_page.cookie_relogin_requested.connect(self.start_cookie_relogin)
        self.accounts_page.cookie_copy_requested.connect(self.copy_account_cookie)
        self.accounts_page.validate_requested.connect(self.start_validation)
        self.accounts_page.validate_all_requested.connect(self.start_validate_all)
        self.accounts_page.verification_requested.connect(self.start_verification)
        self.accounts_page.note_requested.connect(self.edit_account_note)
        self.accounts_page.wechat_requested.connect(self.edit_account_wechat)
        self.accounts_page.delete_requested.connect(self.delete_account)
        self.accounts_page.delete_selected_confirmed.connect(self.delete_accounts_confirmed)
        self.accounts_page.delete_all_requested.connect(self.delete_all_accounts)
        self.accounts_page.enabled_changed.connect(self.set_account_enabled)
        self.accounts_page.proxy_changed.connect(self.set_account_proxy)
        self.accounts_page.reset_env_requested.connect(self.reset_account_browser_env)
        self.accounts_page.enable_all_requested.connect(self.set_all_accounts_enabled)
        self.accounts_page.refresh_requested.connect(self.refresh_accounts)
        self.accounts_page.stop_requested.connect(lambda: self.stop_current_task("accounts"))
        self.video_page.start_requested.connect(self.quick_start_video_collection)
        self.video_page.stop_requested.connect(self.stop_current_task)
        self.video_page.refresh_requested.connect(self.refresh_video_page)
        self.video_page.task_selected.connect(self.refresh_video_results)
        self.video_page.verification_requested.connect(self.start_video_verification)
        self.video_page.delete_requested.connect(self.delete_video_records)
        self.video_page.select_all_requested.connect(self.select_all_video_records)
        self.video_page.result_delete_requested.connect(self.delete_video_results)
        self.video_page.resume_requested.connect(self.resume_video_task)
        self.video_page.tabs.currentChanged.connect(self._video_tab_changed)
        self.video_record_saved.connect(self._video_record_saved)
        self.comment_batch_saved.connect(self._comment_batch_saved)
        self.comment_page.start_requested.connect(self.start_comment_collection)
        self.comment_page.stop_requested.connect(self.stop_current_task)
        self.comment_page.refresh_requested.connect(self.refresh_comment_page)
        self.comment_page.queue_remove_requested.connect(self.remove_comment_queue)
        self.comment_page.comments_delete_requested.connect(self.delete_comments)
        self.comment_page.private_message_requested.connect(self.push_comments_to_private_message)
        self.live_page.collect_requested.connect(self.start_live_collect)
        self.live_page.collect_stop_requested.connect(self.stop_current_task)
        self.live_page.links_requested.connect(self.start_live_links)
        self.live_page.monitor_start_requested.connect(self.start_live_monitor)
        self.live_page.monitor_stop_requested.connect(self.stop_current_task)
        self.live_page.push_requested.connect(self.push_live_to_private_message)
        self.live_page.enrich_requested.connect(self.start_live_enrich)
        self.live_page.refresh_requested.connect(self.refresh_live_page)
        self.live_status_changed.connect(self.live_page.update_room_status)
        self.live_refresh_tick.connect(self.refresh_live_page)
        self.private_message_content_page.templates_changed.connect(
            self.private_message_page.refresh_templates
        )
        self.private_message_page.start_requested.connect(self.start_private_message_task)
        self.private_message_page.pause_requested.connect(self.pause_private_message_task)
        self.private_message_page.stop_requested.connect(self.stop_current_task)
        self.auto_reply_page.start_requested.connect(self.start_auto_reply_task)
        self.auto_reply_page.pause_requested.connect(self.pause_auto_reply_task)
        self.auto_reply_page.stop_requested.connect(
            lambda: self.stop_current_task("auto_reply")
        )
        self.auto_reply_page.refresh_requested.connect(self.refresh_auto_reply_page)
        self.nurture_page.start_requested.connect(self.start_nurture_task)
        self.nurture_page.pause_requested.connect(self.pause_nurture_task)
        self.nurture_page.stop_requested.connect(self.stop_current_task)
        self.nurture_page.refresh_requested.connect(self.refresh_nurture_page)
        self.overview_page.backup_requested.connect(self.export_data_backup)
        self.overview_page.restore_requested.connect(self.import_data_backup)
        self.settings_page.proxy_list_changed.connect(self.accounts_page.set_proxy_options)
        self.settings_page.accounts_proxy_assigned.connect(self.refresh_accounts)
        self.video_page.push_all_requested.connect(self.push_all_videos_to_comments)
        self.video_page.push_new_requested.connect(self.push_new_videos_to_comments)

        self.statusBar().showMessage("就绪")
        self._select_page(0)
        self.refresh_accounts()
        self.refresh_video_page()
        self.refresh_comment_page()
        self.refresh_live_page()
        # 启动时也要把「组件级」颜色刷一遍（侧边栏用户卡、概览页卡片、下拉弹窗）。
        # 之前启动只刷了侧边栏，概览页保留构造时的颜色，于是夜间模式下会出现
        # 「概览页/侧边栏底部发白，手动切一次主题才正常」。
        # 这里不动全局 QSS（全局样式由 main.py 启动时统一应用，避免覆盖测试环境样式）。
        self._apply_component_theme()
        self._theme_bootstrapped = False
        # 启动即驻留托盘（图标用项目 logo）。以前只在「点关闭」时才建，
        # 用户会以为窗口开着时程序没有托盘入口；幂等，不影响关闭收托盘与任务提醒。
        self._ensure_tray_icon()

    def showEvent(self, event) -> None:
        """首次显示后再刷一次组件级配色。

        QSS 是在窗口 show 之前设置的，个别子控件要等真正上屏后才会重新计算样式，
        启动瞬间可能残留旧主题的颜色。这里补一次，保证第一次看到的就是对的。
        """
        super().showEvent(event)
        if not getattr(self, "_theme_bootstrapped", False):
            self._theme_bootstrapped = True
            self._apply_component_theme()

    def _apply_component_theme(self) -> None:
        """刷新所有「组件级」颜色（内联 stylesheet 的那部分，全局 QSS 管不到）。

        启动与切换主题必须走同一个入口，否则两条路径刷新范围不一致，
        就会出现「切一下才正常」的观感问题。
        """
        self._sync_theme_button()
        self._apply_sidebar_styles()
        self.notice_bar.refresh_theme()
        self.overview_page.refresh_theme()
        self.dashboard_page.refresh_theme()
        self.accounts_page.refresh_theme()
        self.video_page.refresh_theme()
        self.auto_reply_page.refresh_theme()
        self.comment_page.refresh_theme()
        self.nurture_page.refresh_theme()
        self.private_message_page.refresh_theme()
        self.private_message_content_page.refresh_theme()
        self.settings_page.refresh_theme()
        # 下拉列表是独立弹窗，全局 QSS 覆盖不到，要单独按主题上色
        theme.style_comboboxes(self)
        self._apply_card_depth()
        self._apply_table_surfaces()
        self._apply_tab_surfaces()
        self._repolish_all()
        central = self.centralWidget()
        if central is not None:
            central.update()

    def _apply_card_depth(self) -> None:
        """给 QSS 卡片补 B 的投影与 sheen（后台自绘卡片在自己的 paintEvent 里画）。"""
        dark = theme.is_dark()
        for widget in self.findChildren(QFrame):
            if widget.objectName() not in _CARD_DEPTH_NAMES:
                continue
            effect = widget.graphicsEffect()
            if not isinstance(effect, QGraphicsDropShadowEffect):
                effect = QGraphicsDropShadowEffect(widget)
                widget.setGraphicsEffect(effect)
            effect.setBlurRadius(30 if dark else 26)
            effect.setOffset(0, 10 if dark else 8)
            effect.setColor(
                QColor(0, 0, 0, 78) if dark else QColor(23, 63, 128, 34)
            )
            if not any(
                isinstance(child, _CardSheen) for child in widget.children()
            ):
                _CardSheen(widget)

    def _avatar_provider(self):
        """给用户列 delegate 用：按账号 ID 取真实头像（没有就返回 None → 画首字）。"""
        service = getattr(self, "avatar_service", None)
        if service is None:
            return None
        return lambda account_id: service.pixmap(account_id, 20)

    def _wire_avatar_providers(self) -> None:
        """把真实头像接到已经建好的用户列 delegate；抓到新头像时重绘表格。"""
        provider = self._avatar_provider()
        if provider is None:
            return
        for table in self.findChildren(QTableWidget):
            for column in range(table.columnCount()):
                delegate = table.itemDelegateForColumn(column)
                if isinstance(delegate, UserCellDelegate):
                    delegate.set_avatar_provider(provider)
        self.avatar_service.ready.connect(
            lambda _account_id: [
                table.viewport().update() for table in self.findChildren(QTableWidget)
            ]
        )

    def _apply_table_surfaces(self) -> None:
        """表格 viewport 走 B 的 table-wrap 面板色。

        QTableWidget 的 viewport 是独立 QWidget，全局 QSS 的 background
        在夜间会落到 palette 黑底，导致表格区域成为一块纯黑矩形。
        """
        color = (
            "#1b3049"
            if theme.is_dark()
            else "#f6faff"
        )
        for table in self.findChildren(QTableWidget):
            viewport = table.viewport()
            viewport.setObjectName("tableSurface")
            viewport.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            viewport.setStyleSheet("QWidget#tableSurface { background: %s; }" % color)
            header_texts = {
                item.text()
                for item in (
                    table.horizontalHeaderItem(column)
                    for column in range(table.columnCount())
                )
                if item is not None
            }
            has_mode_column = "模式" in header_texts
            is_reply_table = "回复内容" in header_texts and "对方消息" in header_texts
            for column in range(table.columnCount()):
                header = table.horizontalHeaderItem(column)
                if header is None:
                    continue
                header_text = header.text()
                if header_text in ("状态", "会话状态"):
                    if not isinstance(
                        table.itemDelegateForColumn(column), StatusBadgeDelegate
                    ):
                        table.setItemDelegateForColumn(
                            column, StatusBadgeDelegate(table)
                        )
                elif (
                    header_text in ("账号名称", "会话用户", "评论用户")
                    or (header_text == "账号" and (has_mode_column or is_reply_table))
                ):
                    if not isinstance(
                        table.itemDelegateForColumn(column), UserCellDelegate
                    ):
                        table.setItemDelegateForColumn(
                            column, UserCellDelegate(table, avatar_provider=self._avatar_provider())
                        )

    def _apply_tab_surfaces(self) -> None:
        """页签内容直接铺在页面/外层卡片上，不再叠一层卡片背景。"""
        for tabs in self.findChildren(QTabWidget):
            # Qt 默认在未选中页签下方画一条 base line，会把圆角下缘切平。
            tabs.tabBar().setDrawBase(False)
            for index in range(tabs.count()):
                page = tabs.widget(index)
                if page is None:
                    continue
                page.setObjectName("tabSurface")
                page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                page.setStyleSheet(
                    "QWidget#tabSurface { background: transparent; border-radius: 0; }"
                )

    def _repolish_all(self) -> None:
        """强制控件按新样式重新计算并重绘。

        setStyleSheet 之后，部分子控件不会立刻重绘（尤其带 palette 依赖的），
        表现为「切换了主题但某些区域还是旧颜色，再切一次才对」。
        unpolish/polish 是 Qt 里让样式重新生效的标准做法。

        只处理可见控件：实测主窗口 1608 个控件里只有 135 个可见，
        遍历全部要 280ms，其中大部分是隐藏页面的控件——它们在下次 show 时
        Qt 会自己 polish，这里重刷纯属浪费（主题切换因此慢 2 秒）。
        """
        app = QApplication.instance()
        if app is None:
            return
        for widget in app.allWidgets():
            try:
                if not widget.isVisible():
                    continue
                style = widget.style()
                style.unpolish(widget)
                style.polish(widget)
                # QHeaderView 之类重写了 update() 且要求参数，这里兜住
                try:
                    widget.update()
                except TypeError:
                    pass
            except RuntimeError:
                # 控件可能在遍历过程中被销毁，跳过即可
                continue

    def _sync_theme_button(self) -> None:
        """按当前主题更新切换按钮的图标与提示（仅图标，不带文字）。"""
        dark = theme.is_dark()
        self.theme_toggle_btn.setChecked(dark)
        self.theme_toggle_btn.setIcon(self._theme_icon(dark))
        self.theme_toggle_btn.setText("")
        self.theme_toggle_btn.setToolTip("切换到白天模式" if dark else "切换到夜间模式")

    def _apply_sidebar_styles(self) -> None:
        """刷新组件级硬编码样式（标题栏按钮 + 概览页账号条），随主题切换。

        账号名 / 卡类型 / 有效期 / 检查更新都不在侧边栏了，样式统一交给
        概览页的 ``refresh_theme`` 处理，这里只负责标题栏那颗主题按钮。
        """
        hover_bg = theme.palette().get("sidebar_hover", "")
        try:
            self.overview_page.refresh_theme()
        except Exception:  # noqa: BLE001 - 主题刷新失败不能挡住界面
            pass
        # 主题切换按钮在标题栏，用透明背景（仅图标），hover 时微亮
        self.theme_toggle_btn.setStyleSheet(
            "QPushButton{background:transparent;border:0;border-radius:6px;}"
            f"QPushButton:hover{{background:{hover_bg};}}"
        )

    def _theme_icon(self, dark: bool) -> QIcon:
        """生成月亮/太阳图形图标（纯 SVG 绘制，非表情符号）。"""
        from PySide6.QtGui import QPainter
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtCore import QByteArray
        if dark:
            # 太阳：表示当前是夜间模式，点击切到白天
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
                '<circle cx="12" cy="12" r="4" fill="#fbbf24"/>'
                '<g stroke="#fbbf24" stroke-width="2" stroke-linecap="round">'
                '<line x1="12" y1="2" x2="12" y2="5"/><line x1="12" y1="19" x2="12" y2="22"/>'
                '<line x1="2" y1="12" x2="5" y2="12"/><line x1="19" y1="12" x2="22" y2="12"/>'
                '<line x1="4.9" y1="4.9" x2="7" y2="7"/><line x1="17" y1="17" x2="19.1" y2="19.1"/>'
                '<line x1="4.9" y1="19.1" x2="7" y2="17"/><line x1="17" y1="7" x2="19.1" y2="4.9"/>'
                '</g></svg>'
            )
        else:
            # 月亮：表示当前是白天模式，点击切到夜间
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
                '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" fill="#93c5fd"/>'
                '</svg>'
            )
        data = QByteArray(svg.encode("utf-8"))
        renderer = QSvgRenderer(data)
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        return QIcon(pixmap)

    def _apply_theme(self, mode: str) -> None:
        """应用主题（用户切换时调用）：先让主窗口立刻换色，再补齐全局样式。

        实测 app.setStyleSheet 会把 1608 个控件全部重新 polish（约 780ms），
        而窗口级只需约 440ms。所以切换时先给主窗口设样式（含其子对话框），
        界面立刻变；全局样式推迟一帧再设，供之后新建的无父窗口弹窗继承。
        """
        theme.set_theme(mode)  # 先持久化，组件级 refresh_theme 读的就是当前主题
        app = QApplication.instance()
        qss = build_stylesheet(mode)
        # 切换期间挂起重绘：避免每设一次样式就重画一轮，露出「半新半旧」中间帧
        self.setUpdatesEnabled(False)
        try:
            self.setStyleSheet(qss)
            self._apply_component_theme()
        finally:
            self.setUpdatesEnabled(True)
            self.update()
        if app is not None:
            QTimer.singleShot(0, lambda: app.setStyleSheet(qss))

    def _toggle_theme(self, _checked: bool = False) -> None:
        mode = theme.LIGHT if theme.is_dark() else theme.DARK
        self._apply_theme(mode)

    def _select_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        # 消息聚合页内嵌的是真抖音页面，一直渲染很吃 CPU：
        # 切走就冻结，回来再激活（数据在服务端，回来会刷新）。
        try:
            self.message_center_page.set_backgrounded(
                self.stack.widget(index) is not self.message_center_page
            )
        except Exception:  # noqa: BLE001 - 省电失败不能影响切页
            pass
        if self.stack.widget(index) is self.overview_page:
            # 概览页只在切进来时重算一次；后台靠它自己的 60 秒定时器，
            # 页面不可见时定时器不查库。
            self.overview_page.refresh()
        elif self.stack.widget(index) is self.video_page:
            task_id = self.video_page.active_result_task_id()
            if task_id or self._video_refresh_dirty:
                self.refresh_video_results(task_id)
                self._video_refresh_dirty = False
        elif self.stack.widget(index) is self.comment_page:
            self.refresh_comment_page()
            self._comment_refresh_dirty = False
        elif self.stack.widget(index) is self.private_message_page:
            # 只刷表格，不写「已加载 N 个目标」——每切一次页就往日志里塞一条，
            # 真正的运行日志会被这些噪音冲掉。
            self.private_message_page.load_targets(preserve_status=True)
        elif self.stack.widget(index) is self.auto_reply_page:
            self.auto_reply_page.refresh_records()
            self.auto_reply_page.refresh_template_choices()
        elif self.stack.widget(index) is self.nurture_page:
            self.nurture_page.refresh_records()

    def _video_tab_changed(self, index: int) -> None:
        if index != 1:
            return
        self.refresh_video_results()

    def refresh_accounts(self) -> None:
        accounts = self.database.list_accounts()
        # 代理下拉选项要在建表之前准备好：主窗口构造时 settings 先加载、
        # proxy_list_changed 的信号还没连上，这里补一次就不会漏。
        try:
            self.accounts_page.set_proxy_options(
                [str(row.get("address") or "") for row in self.database.list_proxies()]
            )
        except Exception:  # noqa: BLE001 - 代理读失败不该影响账号列表
            pass
        self.accounts_page.set_accounts(accounts)
        self.video_page.set_accounts(accounts)
        self.auto_reply_page.set_accounts(accounts)
        self.nurture_page.set_accounts(accounts)
        self.live_page.set_accounts(accounts)
        # 新增/删除账号后立刻纳入（或移出）接口轮询，不用重启程序
        try:
            self.message_center_page.refresh_accounts()
        except Exception:  # noqa: BLE001 - 消息页刷新失败不该影响账号列表
            pass
        self._refresh_nav_badges()

    def _refresh_nav_badges(self) -> None:
        """把各模块「待处理」的数量挂到侧边栏菜单右上角。

        只挂真正需要操作员动手的项：账号（失效 + 待人工）、视频采集（paused 任务）、
        评论采集（paused/failed 队列）、私信任务（发送失败 + 待人工目标）。
        自动回复和养号不加：它们的失败记录是历史流水，不是待办，挂上去只会变成噪音。
        """
        try:
            counts = self.database.attention_counts()
        except Exception:  # noqa: BLE001 - 角标算不出来不能影响主界面
            return
        mapping = {
            "账号管理": counts.get("accounts", 0),
            "视频采集": counts.get("video", 0),
            "评论采集": counts.get("comment", 0),
            "私信任务": counts.get("private_message", 0),
            "消息聚合": self._message_center_unread(),
        }
        hints = {
            "账号管理": "{} 项待处理：{} 个会话失效、{} 个待人工验证\n点进去处理".format(
                mapping["账号管理"],
                counts.get("accounts_expired", 0),
                counts.get("accounts_needs_human", 0),
            ),
            "视频采集": "{} 个采集任务已暂停，点进去可以继续".format(mapping["视频采集"]),
            "评论采集": "{} 个视频待采（{} 暂停 / {} 失败）".format(
                mapping["评论采集"],
                counts.get("comment_paused", 0),
                counts.get("comment_failed", 0),
            ),
            "私信任务": "{} 个目标需处理（{} 发送失败 / {} 待人工）".format(
                mapping["私信任务"],
                counts.get("private_failed", 0),
                counts.get("private_needs_human", 0),
            ),
            "消息聚合": "{} 条未读私信".format(mapping["消息聚合"]),
        }
        for button in self.nav_buttons:
            setter = getattr(button, "set_badge", None)
            if callable(setter):
                label = button.text()
                setter(mapping.get(label, 0), hints.get(label, ""))

    def refresh_video_page(self, selected_id: Optional[str] = None) -> None:
        total = self.database.count_video_tasks()
        tasks = self.database.list_video_tasks()
        target_id = selected_id or self.video_page.active_result_task_id()
        if target_id and not any(task.id == target_id for task in tasks):
            target_id = None
        self.video_page.set_tasks(tasks, total=total, selected_id=target_id)
        self.refresh_video_results()

    def refresh_video_results(self, task_id: Optional[str] = None) -> None:
        rows = self.database.list_video_results()
        self.video_page.set_results(rows)

    def refresh_comment_page(self) -> None:
        self.comment_page.set_queue(self.database.list_comment_queue())
        self.comment_page.refresh_comments()
        # 整表渲染后重置增量游标，保证后续只取变化的行
        self._comment_cursor_rowid = self.database.comment_change_marker()[0]
        self._pending_profile_secs = set()

    def push_comments_to_private_message(self, rows: object) -> None:
        if not isinstance(rows, list):
            return
        self._select_page(self.nav_buttons.index(next(
            button for button in self.nav_buttons if button.text() == "私信任务"
        )))
        added = self.private_message_page.push_comments(rows)
        stats = self.private_message_page._last_push_stats
        summary = "推送完成：重复 {} 条已跳过，成功推送 {} 条。".format(
            stats["duplicates"], added
        )
        self.private_message_page.append_task_log(summary + "选择模板后可直接启动。")
        show_floating_toast(self.private_message_page, summary)

    # ---------------------------------------------------------------- 直播截流
    def refresh_live_page(self) -> None:
        """把直播间列表与命中弹幕刷进「直播截流」页。"""
        try:
            rooms = self.database.list_live_rooms()
            counters = self.database.live_room_counters()
            matched_total = self.database.count_live_messages(only_matched=True)
            messages = self.database.list_live_messages(only_matched=True, limit=500)
        except Exception as error:  # noqa: BLE001 - 刷新失败不能把界面刷崩
            self.live_page.append_collection_log("刷新直播数据失败：{}".format(str(error)[:120]))
            return
        # 历史遗留：房间被清过、弹幕还留着。补一条占位房间，别让数据“凭空消失”。
        known = {str(room.get("room_id") or "") for room in rooms}
        orphans = sorted(
            {str(row.get("room_id") or "") for row in messages} - known - {""}
        )
        if orphans:
            self.database.upsert_live_rooms([
                {"room_id": room_id, "anchor_name": room_id,
                 "title": "历史直播间（房间记录已删除）", "status": "stopped"}
                for room_id in orphans
            ])
            rooms = self.database.list_live_rooms()
            self.live_page.append_collection_log(
                "补回 {} 个历史直播间（弹幕还在，房间记录之前被删了）".format(len(orphans))
            )
        for room in rooms:
            counter = counters.get(str(room.get("room_id") or ""), {})
            room["message_count"] = int(counter.get("messages") or 0)
            room["matched_count"] = int(counter.get("matched") or 0)
        self.live_page.set_accounts(self.database.list_accounts())
        self.live_page.set_rooms(rooms)
        self.live_page.set_messages(messages, matched_total)

    def _live_rules_for_room(self, room_id: str):
        """单房间规则优先，没配就继承全局规则。"""
        try:
            data = self.database.live_room_rules(room_id)
            if not data:
                raw = self.database.get_setting("live/rules_global", "")
                data = json.loads(raw) if raw else {}
        except Exception:  # noqa: BLE001 - 规则坏了按默认（全收）跑
            data = {}
        return live_rules.normalize(data)

    def _live_storage_state(self, account):
        """解密该账号的登录态；解不开返回 None（引擎退回 profile 里的会话）。"""
        try:
            return self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:  # noqa: BLE001 - 换个 Windows 用户解不开属于正常情况
            return None

    def _live_idle_account(self, progress):
        """挑一个当前没在监控的可用账号；找不到就退回普通挑号逻辑。"""
        try:
            busy = {
                str(room.get("account_id") or "")
                for room in self.database.list_live_rooms()
                if str(room.get("status") or "") == "monitoring"
            }
        except Exception:  # noqa: BLE001
            busy = set()
        idle = [
            account for account in self.database.list_accounts()
            if account.enabled
            and str(account.session_status) == "valid"
            and str(account.id) not in busy
        ]
        if idle:
            chosen = idle[0]
            progress("补资料使用空闲账号「{}」".format(chosen.nickname))
            return chosen
        progress("所有账号都在监控中，退回默认挑号")
        return self._live_pick_account(progress)

    def _live_pick_account(self, progress=None):
        """规则词表 + AI 判定昵称营销属性，挑一个能上号的账号；全被排除返回 None。"""
        accounts = self.database.list_accounts()
        use_ai = live_accounts.setting_bool(self.database, live_accounts.SETTING_AI, True)
        chosen, _excluded = live_accounts.pick_accounts(
            self.database, accounts, want=1, use_ai=use_ai, log=progress,
        )
        return chosen[0] if chosen else None

    def _live_target_row(self, row) -> dict:
        # 弹幕事件用的是驼峰 secUid，库里读出来是 sec_uid，两边都要认，
        # 否则私信目标会丢 secUid（推送去重退化成昵称，发送时也定位不到人）。
        return {
            "nickname": str(row.get("nickname") or ""),
            "sec_uid": str(row.get("sec_uid") or row.get("secUid") or ""),
            # 库里列名是 user_id / display_id，事件里是 uid / displayId，都要认
            "uid": str(row.get("user_id") or row.get("uid") or ""),
            "unique_id": str(row.get("unique_id") or row.get("display_id")
                             or row.get("displayId") or ""),
            "status": "待发送",
        }

    def push_live_to_private_message(self, rows: object) -> None:
        """直播间线索 → 私信任务目标（复用评论采集那条推送链）。"""
        if not isinstance(rows, list) or not rows:
            return
        all_rows = [self._live_target_row(row) for row in rows if isinstance(row, dict)]
        # 没 secUid 也没 UID 的，私信根本定位不到人，直接跳过并如实报数
        payload = [item for item in all_rows if item["sec_uid"] or item["uid"]]
        skipped = len(all_rows) - len(payload)
        if not payload:
            self._show_warning(
                "没有可推送的用户",
                "这批弹幕都没有 secUid/UID（平台未返回），私信定位不到人。",
            )
            return
        added = self.database.upsert_private_message_targets(payload)
        self.private_message_page.load_targets(preserve_status=True)
        message = "推送完成：新增 {} 条，重复 {} 条已跳过{}。".format(
            added, len(payload) - added,
            "，{} 条没有 secUid 无法私信".format(skipped) if skipped else "",
        )
        self.live_page.append_collection_log(message)
        show_floating_toast(self.live_page, message)
        self._select_page(self.nav_buttons.index(next(
            button for button in self.nav_buttons if button.text() == "私信任务"
        )))

    def _live_auto_push(self, event, msg_key: str, progress) -> None:
        """命中线索自动入私信队列（开关打开才生效；跑在 worker 线程里，只碰库）。"""
        if not live_accounts.setting_bool(self.database, live_accounts.SETTING_AUTO_PUSH, False):
            return
        row = self._live_target_row(event)
        if not row["nickname"] and not row["sec_uid"]:
            return
        try:
            added = self.database.upsert_private_message_targets([row])
        except Exception as error:  # noqa: BLE001 - 单条推送失败不能拖垮监控
            progress("自动推送失败：{}".format(str(error)[:100]))
            return
        if added:
            progress("自动推送私信：{}".format(row["nickname"] or row["sec_uid"][:12]))
        try:
            self.database.mark_live_messages_pushed([(str(event.get("room_id") or ""), msg_key)])
        except Exception:  # noqa: BLE001
            pass

    def start_live_enrich(self, sec_uids: object) -> None:
        """按 secUid 补用户资料（性别/年龄/简介），回填到弹幕行。"""
        if not isinstance(sec_uids, list) or not sec_uids:
            return
        wanted = [str(item) for item in sec_uids][:50]
        profile_api = self.live_page.profile_api()

        def task(stop, progress):
            # 补资料只派「没在监控」的号：监控窗口占着账号 profile，抢同一个必崩
            account = self._live_idle_account(progress)
            if account is None:
                return {"state": "failed", "message": "没有空闲账号可补资料（都在监控中）"}
            engine = live_engine.LiveEngine(self.browser_service, progress)
            storage_state = self._live_storage_state(account)
            with sync_playwright() as playwright:
                found = engine.fetch_user_profiles(
                    playwright, account, wanted, stop, progress,
                    storage_state=storage_state, api=profile_api,
                )
            updated = 0
            # 查过就记账：平台没给数据的也别每次重查
            self.database.mark_live_profile_checked(wanted)
            for sec_uid, profile in found.items():
                updated += self.database.update_live_user_profile(
                    sec_uid,
                    gender=str(profile.get("gender") or ""),
                    age=int(profile.get("age") or 0),
                    signature=str(profile.get("signature") or ""),
                    region=str(profile.get("region") or ""),
                    display_id=str(profile.get("display_id") or ""),
                    uid=str(profile.get("uid") or ""),
                    nickname=str(profile.get("nickname") or ""),
                )
            self.live_refresh_tick.emit()
            return {
                "state": "success",
                "message": "补资料完成：命中 {} 个用户，回填 {} 条弹幕".format(len(found), updated),
            }

        def done(result):
            message = str((result or {}).get("message") or "补资料完成")
            self.live_page.append_collection_log(message)
            show_floating_toast(self.live_page, message)
            self.refresh_live_page()

        self._start_worker(task, done, "正在按 secUid 补用户资料...", surface=self.live_page)

    def start_live_collect(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        keywords = [str(item).strip() for item in payload.get("keywords") or [] if str(item).strip()]
        if not keywords:
            self._show_warning("没有关键词", "请先填写至少一个关键词。")
            return
        try:
            per_keyword = max(1, int(payload.get("per_keyword") or 50))
        except (TypeError, ValueError):
            per_keyword = 50

        def task(stop, progress):
            account = self._live_pick_account(progress)
            if account is None:
                return {"state": "failed", "message": "没有可用账号：请先在账号管理登录并确保会话有效"}
            engine = live_engine.LiveEngine(self.browser_service, progress)
            storage_state = self._live_storage_state(account)
            total = failed = 0
            with sync_playwright() as playwright:
                for keyword in keywords:
                    if stop.is_set():
                        break
                    try:
                        rooms = engine.search_rooms(
                            playwright, account, keyword, per_keyword, stop, progress,
                            storage_state=storage_state,
                        )
                    except Exception as error:  # noqa: BLE001 - 单个关键词失败继续下一个
                        message = str(error).splitlines()[0][:120]
                        if "verify_check" not in message:
                            failed += 1
                            progress("关键词「{}」失败：{}".format(keyword, message))
                            continue
                        # 风控拦截：开可见窗口让操作员过验证，过了重试同一个关键词
                        if not engine.resolve_verification(
                            playwright, account, keyword, stop, progress,
                            storage_state=storage_state,
                        ):
                            failed += 1
                            progress("关键词「{}」未通过验证，已跳过".format(keyword))
                            continue
                        try:
                            rooms = engine.search_rooms(
                                playwright, account, keyword, per_keyword, stop, progress,
                                storage_state=storage_state,
                            )
                        except Exception as retry_error:  # noqa: BLE001
                            failed += 1
                            progress("关键词「{}」验证后仍未采到：{}".format(
                                keyword, str(retry_error).splitlines()[0][:100]))
                            continue
                    for room in rooms:
                        room["account_id"] = account.id
                    existing = 0
                    if rooms:
                        known = {
                            str(item.get("room_id") or "")
                            for item in self.database.list_live_rooms()
                        }
                        existing = sum(1 for room in rooms if str(room.get("room_id")) in known)
                    inserted = self.database.upsert_live_rooms(rooms) if rooms else 0
                    total += inserted
                    # 边采边刷：每个关键词入库后立刻回显，不用等整批跑完
                    self.live_refresh_tick.emit()
                    progress("关键词「{}」拿到 {} 个直播间：新增 {}，已存在 {}".format(
                        keyword, len(rooms), inserted, existing))
                    # 连着打接口很容易被限流，关键词之间随机歇一口气
                    if keyword != keywords[-1] and not stop.wait(random.uniform(1.5, 3.5)):
                        continue
            message = "直播采集完成：新增 {} 个直播间{}".format(
                total, "，{} 个关键词失败".format(failed) if failed else ""
            )
            return {"state": "success", "message": message}

        def done(result):
            message = str((result or {}).get("message") or "直播采集完成")
            self.live_page.append_collection_log(message)
            show_floating_toast(self.live_page, message)
            self.refresh_live_page()

        self._start_worker(task, done, "正在按关键词采集直播间...", surface=self.live_page)

    def start_live_links(self, links: object) -> None:
        if not isinstance(links, list) or not links:
            return
        room_ids = live_accounts.parse_room_ids("\n".join(str(item) for item in links))
        if not room_ids:
            self._show_warning("没有识别到直播间", "这些链接里没有直播间号，请检查格式。")
            return

        def task(stop, progress):
            account = self._live_pick_account(progress)
            if account is None:
                return {"state": "failed", "message": "没有可用账号：请先在账号管理登录并确保会话有效"}
            engine = live_engine.LiveEngine(self.browser_service, progress)
            storage_state = self._live_storage_state(account)
            added = failed = 0
            with sync_playwright() as playwright:
                for room_id in room_ids:
                    if stop.is_set():
                        break
                    try:
                        info = engine.parse_room(
                            playwright, account, room_id, stop, storage_state=storage_state
                        )
                    except Exception as error:  # noqa: BLE001
                        failed += 1
                        progress("直播间 {} 解析失败：{}".format(
                            room_id, str(error).splitlines()[0][:100]))
                        continue
                    if info.get("error"):
                        failed += 1
                        progress("直播间 {}：{}".format(room_id, info["error"]))
                        continue
                    info["account_id"] = account.id
                    info["status"] = "pending"
                    added += self.database.upsert_live_rooms([info])
                    progress("已添加直播间：{}".format(info.get("room_id")))
            return {
                "state": "success",
                "message": "链接添加完成：新增 {} 个，失败 {} 个".format(added, failed),
            }

        def done(result):
            message = str((result or {}).get("message") or "链接添加完成")
            self.live_page.append_collection_log(message)
            show_floating_toast(self.live_page, message)
            self.refresh_live_page()

        self._start_worker(task, done, "正在解析直播间链接...", surface=self.live_page)

    def start_live_monitor(self, room_ids: object) -> None:
        if not isinstance(room_ids, list) or not room_ids:
            return
        wanted = {str(item) for item in room_ids}
        rooms = [
            room for room in self.database.list_live_rooms()
            if str(room.get("room_id") or "") in wanted
        ]
        if not rooms:
            self._show_warning("没有直播间", "请先采集或添加直播间。")
            return

        # 控件只能在主线程读：worker 里读 QComboBox/QCheckBox 属于跨线程访问，会偶发崩溃
        ui_settings = {
            "ai_intent": self.live_page.ai_intent_enabled(),
            "auto_enrich": self.live_page.auto_enrich_enabled(),
            "profile_api": self.live_page.profile_api(),
            "max_parallel": self.live_page.max_parallel(),
            "room_minutes": self.live_page.room_minutes(),
        }

        def task(stop, progress):
            groups = {}
            for room in rooms:
                groups.setdefault(str(room.get("account_id") or ""), []).append(room)
            counter = {"events": 0, "matched": 0, "last_tick": time.time()}
            ai_intent_enabled = ui_settings["ai_intent"]
            self._live_ai_flush_hooks = []
            with sync_playwright() as playwright:
                for account_id, group in groups.items():
                    if stop.is_set():
                        break
                    account = self.database.get_account(account_id) if account_id else None
                    if account is None:
                        account = self._live_pick_account(progress)
                    if account is None:
                        progress("没有可用账号，跳过 {} 个直播间".format(len(group)))
                        continue
                    engine = live_engine.LiveEngine(self.browser_service, progress)
                    storage_state = self._live_storage_state(account)
                    # 自动补资料：先收集 secUid，监控结束后用同一个引擎统一补。
                    # 之前用后台线程另开浏览器，实测在监控运行中拿不到资料（返回空 user）。
                    enrich_uids: List[str] = []
                    push_queue: List[Tuple[Dict[str, str], str]] = []
                    auto_enrich = ui_settings["auto_enrich"]
                    profile_api = ui_settings["profile_api"]
                    if auto_enrich:
                        progress("自动补资料已开启：监控结束后按 secUid 补抖音号/UID/地区")

                    # ---- AI 实时判意向：弹幕先攒批，再一次性问模型 ----
                    ai_intent = ai_intent_enabled and live_accounts.setting_bool(
                        self.database, live_accounts.SETTING_AI_INTENT, False
                    )
                    buffer: List[Tuple[Dict[str, str], str]] = []
                    ai_state = {"last": time.time(), "kept": 0, "dropped": 0}
                    marketing_cache = live_accounts._load_cache(self.database)

                    def store(event, key, matched):
                        room_id = str(event.get("room_id") or "")
                        inserted, _dup = self.database.save_live_messages(
                            room_id, [event],
                            matched_keys=[key] if matched else [], account_id=account.id,
                        )
                        counter["events"] += int(inserted)
                        # 入库之后记下 secUid（去重），监控结束统一补资料
                        sec_uid = str(event.get("secUid") or "")
                        if auto_enrich and sec_uid and sec_uid not in enrich_uids:
                            enrich_uids.append(sec_uid)
                        if matched:
                            counter["matched"] += 1
                            self.database.touch_live_room_matched(room_id)
                            if auto_enrich and live_accounts.setting_bool(
                                self.database, live_accounts.SETTING_AUTO_PUSH, False
                            ):
                                # 先等补资料补完再推：否则推过去的目标没有抖音号/UID
                                push_queue.append((event, key))
                            else:
                                self._live_auto_push(event, key, progress)
                        # 按时间刷新（每 3 秒），别按条数：条数不固定，界面就会「一会儿多一会儿不动」
                        if time.time() - counter["last_tick"] >= 3.0:
                            counter["last_tick"] = time.time()
                            self.live_refresh_tick.emit()

                    def flush_ai(force: bool = False) -> None:
                        if not buffer:
                            return
                        if not force and len(buffer) < 12 and time.time() - ai_state["last"] < 15:
                            return
                        items = list(buffer)
                        buffer.clear()
                        ai_state["last"] = time.time()
                        try:
                            config = ai_keywords.load_config(self.database)
                            nicknames = sorted({
                                str(item.get("nickname") or "")
                                for item, _key in items if item.get("nickname")
                            })
                            pending = [n for n in nicknames if n not in marketing_cache]
                            if pending:
                                verdict = set(
                                    ai_keywords.classify_marketing_nicknames(pending, config)
                                )
                                for name in pending:
                                    marketing_cache[name] = 1 if name in verdict else 0
                                live_accounts._save_cache(self.database, marketing_cache)
                            result = ai_keywords.classify_lead_intent(
                                [str(item.get("content") or "") for item, _key in items], config
                            )
                            buy = set(result.get("buy") or [])
                            noise = set(result.get("noise") or [])
                        except Exception as error:  # noqa: BLE001 - AI 挂了按规则收
                            progress("AI 判意向不可用（{}），本批按规则收下".format(
                                str(error).splitlines()[0][:60]))
                            for item, key in items:
                                store(item, key, True)
                            return
                        for index, (item, key) in enumerate(items):
                            nickname = str(item.get("nickname") or "")
                            if marketing_cache.get(nickname) == 1 or index in noise or index not in buy:
                                ai_state["dropped"] += 1
                                continue
                            ai_state["kept"] += 1
                            store(item, key, True)
                        progress("AI 判意向：本批 {} 条，收 {} 条，丢 {} 条（累计收 {} 丢 {}）".format(
                            len(items), len(buy & set(range(len(items)))), len(items) - len(buy & set(range(len(items)))),
                            ai_state["kept"], ai_state["dropped"],
                        ))

                    def on_event(_room, event, account=account):
                        room_id = str(event.get("room_id") or "")
                        key = live_store.live_message_key(event)
                        if ai_intent and str(event.get("type")) == "chat":
                            buffer.append((event, key))
                            flush_ai(False)
                            return
                        store(event, key, bool(event.get("matched")))

                    # 监控结束前把剩下的攒批冲掉
                    self._live_ai_flush_hooks.append(lambda: flush_ai(True))

                    def on_status(room_id, status, note):
                        if status in ("monitoring", "stopped", "ended", "error"):
                            if status == "error" and note:
                                self.database.update_live_room(
                                    room_id, status="error", last_error=str(note)[:120]
                                )
                            else:
                                self.database.update_live_room(room_id, status=status)
                        # 状态实时回显到房间表（信号回主线程）
                        self.live_status_changed.emit(
                            str(room_id), str(status), str(note or "")
                        )
                        if note:
                            progress("{}：{}".format(room_id, note))

                    # 开跑前先清旧状态：上一次留下的「异常」不会赖在表里
                    for room in group:
                        self.database.update_live_room(
                            str(room.get("room_id")), status="pending", last_error="",
                            account_id=account.id,
                        )
                    def on_resolved(room_id, web_rid):
                        # reflow 跳转后拿到真实桌面房间号，回写库，下次直接开
                        try:
                            self.database.update_live_room(room_id, web_rid=str(web_rid))
                            progress("直播间 {} 房间号：{}".format(room_id, web_rid))
                        except Exception:  # noqa: BLE001
                            pass

                    engine.monitor_rooms(
                        playwright, account, group, self._live_rules_for_room,
                        on_event, on_status, stop, progress,
                        storage_state=storage_state, on_resolved=on_resolved,
                        max_parallel=int(ui_settings["max_parallel"]),
                        room_limit_seconds=max(0, int(ui_settings["room_minutes"])) * 60.0,
                    )
                    if auto_enrich and push_queue and not enrich_uids:
                        # 没有可补的（都补过或没 secUid）也要把攒下的推送掉
                        for event, key in push_queue:
                            self._live_auto_push(event, key, progress)
                        progress("自动推送私信：{} 条（无需补资料）".format(len(push_queue)))
                        push_queue = []
                    if auto_enrich and enrich_uids:
                        known = self.database.live_profiles_known(enrich_uids)
                        if known:
                            progress("已补过资料的用户 {} 个，跳过".format(len(known)))
                            enrich_uids = [uid for uid in enrich_uids if uid not in known]
                        progress("开始补资料：{} 个用户（最多 50 个/轮）".format(len(enrich_uids)))
                        total_rows = 0
                        # 用「没在监控的号」补，并等 2 秒让监控窗口彻底释放 profile
                        enrich_account = self._live_idle_account(progress) or account
                        enrich_state = self._live_storage_state(enrich_account)
                        enrich_engine = live_engine.LiveEngine(self.browser_service, progress)
                        time.sleep(2)
                        # 刚点过「停止监控」，stop 还是置位状态；不清掉补资料一步都跑不了
                        try:
                            stop.clear()
                        except Exception:  # noqa: BLE001
                            pass
                        for start in range(0, min(len(enrich_uids), 50), 10):
                            batch = enrich_uids[start:start + 10]
                            if stop.is_set():
                                break
                            try:
                                profiles = enrich_engine.fetch_user_profiles(
                                    playwright, enrich_account, batch, stop, progress,
                                    storage_state=enrich_state, api=profile_api,
                                )
                                progress("补资料返回 {} 个用户资料".format(len(profiles)))
                            except Exception as error:  # noqa: BLE001
                                progress("补资料失败：{}".format(
                                    str(error).splitlines()[0][:80]))
                                break
                            self.database.mark_live_profile_checked(batch)
                            for sec_uid, profile in profiles.items():
                                one = self.database.update_live_user_profile(
                                    sec_uid,
                                    gender=str(profile.get("gender") or ""),
                                    age=int(profile.get("age") or 0),
                                    signature=str(profile.get("signature") or ""),
                                    region=str(profile.get("region") or ""),
                                    display_id=str(profile.get("display_id") or ""),
                                    uid=str(profile.get("uid") or ""),
                                    nickname=str(profile.get("nickname") or ""),
                                )
                                total_rows += one
                                if one:
                                    progress("补资料：{} → 回填 {} 行（抖音号 {} / {}）".format(
                                        sec_uid[:12], one,
                                        profile.get("display_id") or "无",
                                        profile.get("region") or "无地区"))
                                else:
                                    progress("补资料：{} 没有公开资料（抖音号/地区都隐藏）".format(
                                        sec_uid[:12]))
                            progress("补资料进度：{}/{} 个用户，已回填 {} 条".format(
                                min(start + 10, len(enrich_uids)),
                                min(len(enrich_uids), 50), total_rows))
                        progress("自动补资料结束：回填 {} 条弹幕".format(total_rows))
                        if push_queue:
                            # 补完再推：这时目标已经带上抖音号/UID/地区
                            pushed = 0
                            seen = set()
                            for event, key in push_queue:
                                identity = str(event.get("secUid") or event.get("nickname") or "")
                                if identity and identity in seen:
                                    continue
                                seen.add(identity)
                                self._live_auto_push(event, key, progress)
                                pushed += 1
                            progress("自动推送私信：{} 条（已补完资料）".format(pushed))
                            push_queue = []
            for hook in self._live_ai_flush_hooks:
                try:
                    hook()
                except Exception:  # noqa: BLE001
                    pass
            self._live_ai_flush_hooks = []
            return {
                "state": "success",
                "message": "直播监控结束：入库 {} 条弹幕，命中 {} 条".format(
                    counter["events"], counter["matched"]
                ),
            }

        def done(result):
            message = str((result or {}).get("message") or "直播监控结束")
            self.live_page.append_collection_log(message)
            show_floating_toast(self.live_page, message)
            self.refresh_live_page()

        self._start_worker(task, done, "正在启动直播监控...", surface=self.live_page)

    def start_private_message_task(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        if self.worker and self.worker.isRunning():
            self.private_message_page._set_status("已有浏览器任务运行中，请先停止或等待完成")
            return
        # 上一轮 run 若因线程被强杀而没落终态，会一直挂在 running 把新任务拦住。
        # worker 此刻确定没在跑，所以这里补写不会误伤正在执行的任务；补成功才建新 run。
        if self._current_private_run_id:
            self._close_abandoned_run_state()
        plan, config = payload.get("plan") or [], payload.get("config") or {}
        try:
            run_id = self.database.create_private_message_run(plan, config)
            self._private_pause = PauseControl()
            self._current_private_run_id = run_id
        except Exception as error:
            message = str(error).splitlines()[0][:300]
            self.private_message_page.append_task_log("启动失败：{}".format(message))
            show_floating_toast(self.private_message_page, message, "error")
            return

        def task(stop_event, progress):
            # A challenge opens a real visible Edge window. The operator works in
            # that native window (slider, tap-to-select, SMS, QR all work), and the
            # verified storage state is written back before the single uncommitted
            # target is retried. Screenshot forwarding into a Qt dialog remains
            # available through manual_view_factory, but it cannot reach controls
            # outside the challenge frame and loses drags when the pointer leaves
            # the canvas, so it is not the default path.
            transport = PrivateMessageBrowserTransport(
                self.browser_service, headless=True, account_store=self.database
            )
            ticket_check = None
            if self._message_ticket_lease is not None:
                ticket_error = self._message_ticket_lease.start()
                if ticket_error:
                    progress(ticket_error)
                    self.database.close_private_message_run(
                        run_id, "failed", ticket_error
                    )
                    return {"state": "failed", "reason": ticket_error}
                ticket_check = self._message_ticket_lease.check
            runner = PrivateMessageRunner(
                self.database, self.credentials, transport,
                pause=self._private_pause, ticket_check=ticket_check,
            )
            return runner.run(run_id, stop_event, progress)

        account_cap = config.get("account_limit") or 0
        global_cap = config.get("global_limit") or 0
        self.private_message_page.append_task_log(
            "私信任务已启动：本次计划 {} 条；单账号上限 {}，全局上限 {}，间隔 {}-{} 秒。".format(
                len(plan),
                "不限" if not account_cap else account_cap,
                "不限" if not global_cap else global_cap,
                config.get("interval_min"), config.get("interval_max"),
            )
        )
        started = self._start_worker(
            task,
            self.private_message_page.apply_run_result,
            "正在启动无头浏览器私信发送...",
            surface=self.private_message_page,
        )
        if not started:
            # 任务没能真正启动（授权未就绪 / 已有任务在跑）：run 已经落库成 running 了。
            # 不关掉它，之后每次启动都会报「已有私信任务运行中」；而 recover 只回收
            # owner_pid 已死的 run，_process_alive 对「本进程 pid」恒返回 True，
            # 所以这一行永远清不掉，用户只能重启程序。这里当场回滚。
            self.database.close_private_message_run(run_id, "failed", "任务未能启动")
            self._private_pause = None
            self.private_message_page.append_task_log("私信任务未能启动，已清理本轮运行记录。")

    def _apply_log_retention(self, limit: Optional[int] = None, trim: bool = True) -> None:
        """把「日志保留条数」应用到各页面日志面板；trim=True 时顺手裁剪数据库历史。

        limit=None 表示从设置里读。设置值被写脏（旧版本写入 / 手动改库）时兜底 2000，
        绝不让界面因为一个日志条数起不来。
        """
        try:
            raw = (
                limit
                if limit is not None
                else self.database.get_setting("log_retain_limit", "2000")
            )
            keep = max(100, int(raw))
        except (TypeError, ValueError):
            keep = 2000
        for page in (
            self.video_page, self.comment_page, self.private_message_page,
            self.auto_reply_page, self.nurture_page,
        ):
            panel = getattr(page, "log_panel", None) or getattr(page, "task_log_panel", None)
            if panel is not None and hasattr(panel, "set_max_lines"):
                try:
                    panel.set_max_lines(keep)
                except Exception:
                    pass
        # 大屏的日志侧栏与统一总线用同一个上限。
        try:
            self.dashboard_page.set_max_lines(keep)
        except Exception:
            pass
        if not trim or self.database is None:
            return
        try:
            self.database.trim_auto_reply_history(keep)
        except Exception:
            pass
        try:
            self.database.trim_nurture_history(keep)
        except Exception:
            pass

    def _open_private_verification_dialog(self, session: VerificationViewSession) -> None:
        if session.finished.is_set():
            session.ready.set()
            return
        dialog = PrivateVerificationDialog(session, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._private_verification_dialog = dialog
        session.ready.set()
        def clear_dialog(*_args):
            if self._private_verification_dialog is dialog:
                self._private_verification_dialog = None
        dialog.finished.connect(clear_dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def pause_private_message_task(self) -> None:
        if not self.worker or not self.worker.isRunning() or not self._private_pause:
            self.private_message_page._set_status("当前没有运行中的私信任务")
            return
        if self._private_pause.paused.is_set():
            self._private_pause.paused.clear()
            self.private_message_page.pause_task_button.setText("暂停")
            self.private_message_page._set_status("私信任务已继续")
        else:
            self._private_pause.paused.set()
            self.private_message_page.pause_task_button.setText("继续")
            self.private_message_page._set_status("私信任务已暂停；当前发送项会完成回执核验")
        # 从功能页触发时，大屏卡片上的按钮文字也要跟着变
        self.dashboard_page.set_task_paused("private", self._private_pause.paused.is_set())

    # ------------------------------------------------------------ 自动回复

    def refresh_auto_reply_page(self) -> None:
        self.refresh_accounts()
        self.auto_reply_page.refresh_template_choices()
        self.auto_reply_page.refresh_records()

    def _reject_busy(self, page, label: str) -> None:
        """任务无法启动：把占用者说清楚（自动回复独立并行，自动养号独占）。"""
        message = (
            "{} 无法启动：已有任务在运行（采集 / 私信任务 / 自动养号 同一时间只能跑一个；"
            "自动回复可与它们并行，但自动养号必须独占），请先停止它"
        ).format(label)
        try:
            page.operation_status.setText(message)
            page.operation_status.setVisible(True)
        except Exception:
            pass
        if hasattr(page, "append_collection_log"):
            page.append_collection_log(message)
        show_floating_toast(page, message, "error")

    def start_auto_reply_task(self, payload: object) -> None:
        """启动私信自动回复监控：账号池 + 每账号配置 → 浏览器扫描与回复循环。"""
        if not isinstance(payload, dict):
            return
        # 自动回复走独立槽位：主任务（采集/私信）在跑时也允许启动，两边并行。
        if self.auto_reply_worker and self.auto_reply_worker.isRunning():
            self._reject_busy(self.auto_reply_page, "自动回复")
            return
        # 但自动养号是独占的（它要长时间占用浏览器做浏览行为）：养号走主槽，
        # 用 _active_surface 精确判断当前主任务是不是养号，而不是一刀切禁止并行。
        if (self.worker and self.worker.isRunning()
                and self._active_surface is self.nurture_page):
            self._reject_busy(self.auto_reply_page, "自动回复")
            return
        account_ids = [str(value) for value in (payload.get("account_ids") or [])]
        configs = payload.get("configs") or {}
        if not account_ids:
            self.auto_reply_page.operation_status.setText("请先勾选监控账号")
            self.auto_reply_page.operation_status.setVisible(True)
            return
        jobs = build_auto_reply_jobs(self.database, account_ids, configs)
        if not jobs:
            self.auto_reply_page.operation_status.setText("勾选的账号在库里已不存在，请刷新账号列表")
            self.auto_reply_page.operation_status.setVisible(True)
            return
        # 启动前过滤失效账号：和养号一致，别为了失效账号白起一次浏览器。
        invalid_names = []
        valid_jobs = []
        for job in jobs:
            account = self.database.get_account(job["account_id"])
            if account is not None and account.session_status == SessionStatus.VALID.value:
                valid_jobs.append(job)
            else:
                invalid_names.append(job["account_name"])
        if invalid_names:
            self.auto_reply_page.append_collection_log(
                "以下账号会话不是有效，已跳过：{}".format("、".join(invalid_names))
            )
        if not valid_jobs:
            self.auto_reply_page.operation_status.setText("所选账号会话都已失效，请先在账号管理重新登录")
            self.auto_reply_page.operation_status.setVisible(True)
            show_floating_toast(self.auto_reply_page, "所选账号会话都已失效，无法自动回复", "warning")
            return
        empty = [job["account_name"] for job in valid_jobs if not job.get("template_lines")]
        if empty:
            message = "以下账号没有可用话术（模板为空或未选择）：" + "、".join(empty[:4])
            self.auto_reply_page.append_collection_log(message)
            show_floating_toast(self.auto_reply_page, message, "error")
            return
        self._auto_reply_pause = PauseControl()
        # 通道数在 UI 线程先算好：worker 线程里再读设置会多一次库访问，
        # 而且用户运行中改设置不该影响正在跑的这一轮。
        auto_reply_channels = self._parallel_channels("auto_reply")

        def make_runner(ticket_check=None):
            transport = AutoReplyBrowserTransport(
                self.browser_service, headless=True,
            )
            runner = AutoReplyRunner(
                self.database, self.credentials, transport, pause=self._auto_reply_pause,
                ticket_check=ticket_check,
            )
            return _PersistingRunner(runner, transport, self._persist_transport_states)

        def task(stop_event, progress):
            ticket_check = None
            if self._message_ticket_lease is not None:
                ticket_error = self._message_ticket_lease.start()
                if ticket_error:
                    progress(ticket_error)
                    return {"state": "failed", "reason": ticket_error}
                ticket_check = self._message_ticket_lease.check
            # 并行：每个账号分到一条通道，各开自己的浏览器同时跑；通道数=1 时等价串行。
            # 自动回复是常驻监控，join_timeout=None 表示不限总时长，靠停止按钮退出。
            return run_in_channels(
                valid_jobs, lambda: make_runner(ticket_check),
                auto_reply_channels, stop_event, progress, join_timeout=None,
            )

        first = valid_jobs[0]["config"]
        channels_text = (
            "{} 路并行".format(auto_reply_channels) if auto_reply_channels > 1 else "串行"
        )
        startup_summary = (
            "自动回复已启动：{} 个监控账号，{}；账号间隔 {} 秒，每账号最多扫 {} 个会话，"
            "单会话上限 {} 次；首轮只建立基线，不回复历史消息。".format(
                len(valid_jobs), channels_text, first.get("interval_seconds"), first.get("scan_limit"),
                first.get("max_replies_per_conversation"),
            )
        )
        self._start_worker(
            task,
            self.auto_reply_page.apply_run_result,
            "正在启动浏览器扫描私信会话…",
            surface=self.auto_reply_page,
            slot="auto_reply",
        )
        # set_busy 会清空日志面板，启动说明放在 start_worker 之后写，才不会被冲掉。
        self.auto_reply_page.append_collection_log(startup_summary)

    def pause_auto_reply_task(self) -> None:
        if (
            not self.auto_reply_worker
            or not self.auto_reply_worker.isRunning()
            or not self._auto_reply_pause
        ):
            self.auto_reply_page.operation_status.setText("当前没有运行中的自动回复")
            self.auto_reply_page.operation_status.setVisible(True)
            return
        paused = self._auto_reply_pause.paused
        if paused.is_set():
            paused.clear()
            self.auto_reply_page.pause_toggle_label(False)
            self.auto_reply_page.append_collection_log("自动回复已继续")
        else:
            paused.set()
            self.auto_reply_page.pause_toggle_label(True)
            self.auto_reply_page.append_collection_log("自动回复已暂停；当前这条回复会先做完")
        self.dashboard_page.set_task_paused("auto_reply", paused.is_set())

    def pause_nurture_task(self) -> None:
        """养号暂停/继续：PauseControl 在循环里 checkpoint 处生效，当前这条视频会先看完。"""
        if not self.worker or not self.worker.isRunning() or not self._nurture_pause:
            self.nurture_page.operation_status.setText("当前没有运行中的养号任务")
            self.nurture_page.operation_status.setVisible(True)
            return
        paused = self._nurture_pause.paused
        if paused.is_set():
            paused.clear()
            self.nurture_page.pause_toggle_label(False)
            self.nurture_page.append_collection_log("养号已继续")
        else:
            paused.set()
            self.nurture_page.pause_toggle_label(True)
            self.nurture_page.append_collection_log("养号已暂停；当前这条视频会先看完再停")
        self.dashboard_page.set_task_paused("nurture", paused.is_set())

    # ------------------------------------------------------------ 自动养号

    def refresh_nurture_page(self) -> None:
        self.refresh_accounts()
        self.nurture_page.refresh_records()

    def start_nurture_task(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        # 自动养号独占：主任务和自动回复都不允许在跑（养号要长时间占用浏览器做浏览行为）。
        if (self.worker and self.worker.isRunning()) or (
            self.auto_reply_worker and self.auto_reply_worker.isRunning()
        ):
            self._reject_busy(self.nurture_page, "自动养号")
            return
        account_ids = [str(value) for value in (payload.get("account_ids") or [])]
        if not account_ids:
            self.nurture_page.operation_status.setText("请先勾选养号账号")
            self.nurture_page.operation_status.setVisible(True)
            return
        jobs = build_nurture_jobs(self.database, account_ids)
        if not jobs:
            self.nurture_page.operation_status.setText("勾选的账号在库里已不存在，请刷新账号列表")
            self.nurture_page.operation_status.setVisible(True)
            return
        # 启动前把失效账号挑出来：它们在 runner 里会直接跳过，但浏览器已经白起了一次，
        # 用户看到「一直显示正在启动浏览器」其实是等失效账号被逐个处理。
        invalid_names = []
        valid_jobs = []
        for job in jobs:
            account = self.database.get_account(job["account_id"])
            if account is not None and account.session_status == SessionStatus.VALID.value:
                valid_jobs.append(job)
            else:
                invalid_names.append(job["account_name"])
        if invalid_names:
            self.nurture_page.append_collection_log(
                "以下账号会话不是有效，已跳过养号：{}".format("、".join(invalid_names))
            )
        if not valid_jobs:
            self.nurture_page.operation_status.setText("所选账号会话都已失效，请先在账号管理重新登录")
            self.nurture_page.operation_status.setVisible(True)
            show_floating_toast(self.nurture_page, "所选账号会话都已失效，无法养号", "warning")
            return
        keyword_jobs = [
            job for job in valid_jobs
            if str(job["config"].get("mode")) == "keyword"
            and not str(job["config"].get("keywords") or "").strip()
        ]
        if keyword_jobs:
            message = "以下账号选了关键词养号但关键词为空：" + "、".join(
                job["account_name"] for job in keyword_jobs[:4]
            )
            self.nurture_page.append_collection_log(message)
            show_floating_toast(self.nurture_page, message, "error")
            return
        self._nurture_pause = PauseControl()
        nurture_channels = self._parallel_channels("nurture")

        def make_runner(ticket_check=None):
            # 用 channel=msedge 的新版无头，搜索页/推荐页都能正常加载；验证码时才弹可见窗口
            transport = NurtureBrowserTransport(self.browser_service, headless=True)
            runner = NurtureRunner(
                self.database, self.credentials, transport, pause=self._nurture_pause,
                ticket_check=ticket_check,
            )
            return _PersistingRunner(runner, transport, self._persist_transport_states)

        def task(stop_event, progress):
            ticket_check = None
            if self._nurture_ticket_lease is not None:
                ticket_error = self._nurture_ticket_lease.start()
                if ticket_error:
                    progress(ticket_error)
                    return {
                        "accounts": 0, "videos": 0, "likes": 0, "skipped": 0,
                        "live_skipped": 0, "state": "failed",
                    }
                ticket_check = self._nurture_ticket_lease.check
            # 养号同样是长跑任务：不限总时长，靠停止按钮退出。
            return run_in_channels(
                valid_jobs, lambda: make_runner(ticket_check),
                nurture_channels, stop_event, progress, join_timeout=None,
            )

        startup_summary = (
            "养号已启动：{} 个账号，{}"
            "（每个通道独立浏览器，账号之间互不占用）。".format(
                len(valid_jobs),
                "{} 路并行".format(nurture_channels) if nurture_channels > 1 else "串行执行",
            )
        )
        self._start_worker(
            task,
            self.nurture_page.apply_run_result,
            "正在启动浏览器…",
            surface=self.nurture_page,
        )
        # set_busy 会清空日志面板，启动说明放在 start_worker 之后写。
        self.nurture_page.append_collection_log(startup_summary)

    # ------------------------------------------------------------ 数据备份
    def export_data_backup(self) -> None:
        """把数据库、头像与账号配置导出成一个 zip，用于换电脑恢复。"""
        from .config import AppConfig

        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        default_path = Path.home() / "Desktop" / "AI客信通数据备份_{}.zip".format(stamp)
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出数据备份", str(default_path), "备份文件 (*.zip)"
        )
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            manifest = create_backup(
                self.database.path, Path(path), app_version=AppConfig().app_version
            )
        except Exception as error:  # noqa: BLE001 - 导出失败只提示，不弹栈
            detail = str(error).splitlines()[0][:200] if str(error) else error.__class__.__name__
            self._show_warning("导出失败", detail)
            return
        counts = manifest.get("counts") or {}
        # 记下这次备份的摘要，概览页据此显示「上次何时备份 / 之后新增多少」。
        # 只落库不动备份格式；记录失败不影响已经导出的文件。
        try:
            self.database.set_setting("backup.last_at", str(manifest.get("created_at") or ""))
            self.database.set_setting("backup.last_path", str(path))
            try:
                self.database.set_setting("backup.last_size", str(Path(path).stat().st_size))
            except OSError:
                self.database.set_setting("backup.last_size", "")
            self.database.set_setting(
                "backup.last_counts", json.dumps(counts, ensure_ascii=False)
            )
        except Exception:  # noqa: BLE001 - 摘要写不进去不应该让备份失败
            pass
        self.overview_page.refresh_backup_state(force=True)
        message = (
            "已导出到：\n{}\n\n"
            "账号 {} 个 · 视频 {} 条 · 评论 {} 条 · 私信记录 {} 条\n\n"
            "账号登录态无法跨电脑恢复，导入后需要重新登录。"
        ).format(
            path,
            len(manifest.get("accounts") or []),
            counts.get("videos", 0),
            counts.get("comments", 0),
            counts.get("private_message_attempts", 0),
        )
        show_info_dialog(self, "备份完成", message)
        show_floating_toast(self.overview_page, "数据备份已导出", "success")

    def import_data_backup(self) -> None:
        """从备份文件恢复数据库与附件；恢复后必须重启程序。"""
        if self.worker and self.worker.isRunning():
            self._show_warning("有任务在运行", "请先停止当前任务，再恢复数据。")
            return
        path, _selected = QFileDialog.getOpenFileName(
            self, "选择备份文件", str(Path.home() / "Desktop"), "备份文件 (*.zip)"
        )
        if not path:
            return
        try:
            manifest = read_manifest(Path(path))
        except Exception as error:  # noqa: BLE001 - 文件损坏/选错文件都走同一条提示
            self._show_warning(
                "无法读取备份",
                str(error).splitlines()[0][:200] if str(error) else "文件不是有效的备份",
            )
            return
        counts = manifest.get("counts") or {}
        if not show_confirm_dialog(
            self,
            "确认恢复数据",
            "备份时间：{}\n账号：{} 个\n视频：{} 条 · 评论：{} 条 · 私信记录：{} 条\n\n"
            "恢复会覆盖当前数据库（当前数据会先自动另存一份备份）。\n"
            "账号登录态无法跨电脑恢复，导入后需要重新登录。".format(
                manifest.get("created_at") or "未知",
                len(manifest.get("accounts") or []),
                counts.get("videos", 0),
                counts.get("comments", 0),
                counts.get("private_message_attempts", 0),
            ),
            confirm_text="开始恢复",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            # 常驻只读连接会占住 dyops.db，Windows 上 os.replace 会失败
            self.database.close_keeper()
            result = restore_backup(Path(path), self.database.path)
        except Exception as error:  # noqa: BLE001 - 恢复失败不能污染现场
            detail = str(error).splitlines()[0][:200] if str(error) else error.__class__.__name__
            self._show_warning("恢复失败", detail)
            return
        previous = result.get("previous_database") or ""
        show_info_dialog(
            self,
            "恢复完成",
            "已恢复 {} 个账号的数据与配置{}。\n\n"
            "程序需要重启才能使用恢复后的数据，即将退出，请重新打开程序。".format(
                result.get("accounts", 0),
                "\n恢复前的数据库已另存为：\n{}".format(previous) if previous else "",
            ),
        )
        self._force_quit = True
        QApplication.quit()

    def _video_record_saved(self, task_id: str) -> None:
        """采集过程中合并刷新，避免每条记录都重建整张表。"""
        self._schedule_video_refresh()
    def _comment_batch_saved(self, aweme_id: str) -> None:
        self._schedule_comment_refresh()

    def _schedule_video_refresh(self) -> None:
        """把短时间内的多次保存合并成一次重建；不在当前页时只记脏标记。"""
        if self.stack.currentWidget() is not self.video_page:
            self._video_refresh_dirty = True
            return
        if not self._video_refresh_timer.isActive():
            self._video_refresh_timer.start()

    def _flush_video_refresh(self) -> None:
        if self.stack.currentWidget() is not self.video_page:
            self._video_refresh_dirty = True
            return
        self._video_refresh_dirty = False
        self.refresh_video_results()

    def _schedule_comment_refresh(self) -> None:
        if self.stack.currentWidget() is not self.comment_page:
            self._comment_refresh_dirty = True
            return
        if not self._comment_refresh_timer.isActive():
            self._comment_refresh_timer.start()

    def _flush_comment_refresh(self) -> None:
        if self.stack.currentWidget() is not self.comment_page:
            self._comment_refresh_dirty = True
            return
        self._comment_refresh_dirty = False
        collecting = bool(self.worker and self.worker.isRunning())
        if not collecting or not self.comment_page.can_apply_changes():
            self.refresh_comment_page()
            return
        self.comment_page.sync_queue_progress()
        if self._comment_cursor_rowid is None:
            self.refresh_comment_page()
            return
        # 只取新增的行；被回填过资料的行按 sec_uid 单独取，两者都很便宜
        changed = self.database.list_comments_changed_since(self._comment_cursor_rowid)
        # 原子换出待刷新集合，避免与采集线程并发写入互相覆盖
        pending_secs = self._pending_profile_secs
        self._pending_profile_secs = set()
        if pending_secs:
            changed.extend(self.database.list_comments_by_sec_uids(pending_secs))
        if not changed:
            return
        self.comment_page.apply_comment_changes(changed)
        max_rowid = self._comment_cursor_rowid
        for row in changed:
            try:
                max_rowid = max(max_rowid, int(row.get("_rowid") or 0))
            except (TypeError, ValueError):
                pass
        self._comment_cursor_rowid = max_rowid

    def push_all_videos_to_comments(self, aweme_ids: object = None) -> None:
        """把视频页「当前筛选结果」推到评论采集队列。

        aweme_ids 由视频页给出（就是表格里看得见的那批）；没给就退回全部视频。
        """
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        ids = [str(item) for item in aweme_ids] if isinstance(aweme_ids, list) else []
        if isinstance(aweme_ids, list) and not ids:
            self.video_page.show_toast("当前筛选结果为空，没有可推送的视频")
            return
        if ids:
            added, existing = self.database.enqueue_comment_videos(ids)
        else:
            added, existing = self.database.enqueue_all_comment_videos()
        self.refresh_comment_page()
        self.comment_page.operation_status.setText(
            "已推送 {} 条视频；{} 条已在队列中。".format(added, existing)
        )
        self.video_page.show_toast(
            "已推送 {} 条视频，{} 条已在队列中".format(added, existing)
        )

    def push_new_videos_to_comments(self, aweme_ids: object = None) -> None:
        """只把「还没进过评论队列」的推过去；给了筛选结果就只在这些里挑。"""
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        if isinstance(aweme_ids, list):
            ids = [str(item) for item in aweme_ids]
            if not ids:
                self.video_page.show_toast("当前筛选结果为空，没有可推送的视频")
                return
            added, existing = self.database.enqueue_new_comment_videos(ids)
        else:
            added, existing = self.database.enqueue_new_comment_videos()
        self.refresh_comment_page()
        self.comment_page.operation_status.setText(
            "已推送 {} 条尚未入队的视频；{} 条已在队列中。".format(added, existing)
        )
        self.video_page.show_toast("已推送 {} 条新视频到评论采集".format(added))

    def remove_comment_queue(self, aweme_ids: object) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        selected = [str(item) for item in aweme_ids] if isinstance(aweme_ids, list) else []
        if not selected:
            return
        choice = self._confirm_destructive(
            "移出采集列表",
            "将从评论采集列表移除 {} 条视频，是否继续？".format(len(selected)),
            confirm_text="移除",
        )
        if not choice:
            return
        removed = self.database.remove_comment_queue_items(selected)
        self.refresh_comment_page()
        self.comment_page.operation_status.setText("已从队列移除 {} 条视频。".format(removed))

    def delete_comments(self, keys: object) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        if keys == "all":
            count = self.database.count_comments()
            if not count:
                return
            choice = self._confirm_destructive(
                "清空评论",
                "将永久删除全部 {} 条评论数据，此操作不可恢复。".format(count),
                confirm_text="全部删除",
            )
            if not choice:
                return
            deleted = self.database.delete_all_comments()
        else:
            selected = list(keys) if isinstance(keys, (list, tuple)) else []
            if not selected:
                return
            choice = self._confirm_destructive(
                "删除评论",
                "将永久删除选中的 {} 条评论数据，此操作不可恢复。".format(len(selected)),
            )
            if not choice:
                return
            deleted = self.database.delete_comments(selected)
        # 必须走 refresh_comment_page：它会重置 _comment_cursor_rowid。
        # 清空后新插入的 rowid 会从 1 重新开始，而 delete_comments 只调
        # refresh_comments() 的话游标还停在清空前的最大值，之后这一轮采集的
        # 增量刷新一条都取不到（界面整轮看着没采到，数据其实一直在涨）。
        self.refresh_comment_page()
        self.comment_page.operation_status.setText("已删除 {} 条评论数据。".format(deleted))

    @staticmethod
    def _session_status_for_collection(status: str, account: object):
        """采集结果 → 账号会话状态。

        只有「真的采到东西（success）」才敢写 VALID；needs_human 记待验证；
        expired 直接标失效；failed / canceled 一律保持原状态。

        旧实现只区分 needs_human 一种情况，其余全部写 VALID —— 于是采集失败
        反而把账号洗白一次，一个明确失效的号可以永远显示「有效」
        （2026-10-30 真机：云旅国际机票搜索页挂着扫码登录框，采集 0 条，
        账号状态却一直是 valid，所有任务照跑照白跑）。
        """
        if status == "needs_human":
            return SessionStatus.NEEDS_HUMAN
        if status == "expired":
            return SessionStatus.EXPIRED
        if status == "success":
            return SessionStatus.VALID
        try:
            return SessionStatus(getattr(account, "session_status", ""))
        except ValueError:
            return None

    def start_comment_collection(self, max_count: int) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        account = next(
            (item for item in self.database.list_accounts()
             if item.session_status == SessionStatus.VALID.value and item.enabled),
            None,
        )
        if not account:
            self._show_warning("没有有效账号", "请先在账号管理中登录并校验会话。")
            return
        try:
            storage_state = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            self._show_warning("会话读取失败", "当前 Windows 用户无法解密该账号会话。")
            return

        video_ids = self.database.list_pending_comment_video_ids()
        if not video_ids:
            self._show_warning("队列为空", "请先从视频结果推送视频到评论采集。")
            return
        include_replies = self.comment_page.replies_option.isChecked()
        collection_mode = str(
            self.comment_page.collection_mode.currentData() or "fast"
        )
        full_mode = collection_mode == "full"
        # 是否额外读取每个评论用户的公开简介（勾选才请求资料接口，默认不勾）。
        # 全量模式下一律不采：界面上那个勾选框已被禁用，这里再兜一层，
        # 防止旧状态或程序化改动绕过界面。
        fetch_signature = (
            False if full_mode else self.comment_page.signature_option.isChecked()
        )
        # 记录本轮采集开始时的 rowid 游标：右键「推送本次采集新增的」靠它取增量。
        try:
            self.comment_page.set_batch_start_rowid(self.database.comment_change_marker()[0])
        except Exception:  # noqa: BLE001 - 拿不到游标只是禁用该菜单项，不影响采集
            self.comment_page.set_batch_start_rowid(None)
        def task(stop, progress):
            progress("当前使用账号：{}".format(account.display_name or account.id))
            total_inserted = total_duplicates = 0
            failed_videos = 0
            last_state = None
            final_status = "success"
            messages = []
            ticket_check = None
            if self._comment_ticket_provider is not None:
                ticket_lease = VideoTicketLease(
                    self._comment_ticket_provider, label="评论采集"
                )
                ticket_error = ticket_lease.start()
                if ticket_error:
                    return CommentCollectionResult("failed", ticket_error)
                ticket_check = ticket_lease.check
            progress(
                "采集方式：{}。".format(
                    "全量模式（较慢，包含用户资料和手机号接口链路）"
                    if full_mode else "快速模式（一般）"
                )
            )
            progress(
                "采集用户简介：{}。".format(
                    "是（每批评论用户额外读取资料接口）" if fetch_signature
                    else "否（只采评论正文，简介列留空）"
                )
            )
            for index, aweme_id in enumerate(video_ids, start=1):
                if stop.is_set():
                    final_status = "canceled"
                    break
                ticket_error = ticket_check() if ticket_check else None
                if ticket_error:
                    final_status = "canceled"
                    messages.append(ticket_error)
                    break
                self.database.update_comment_queue_status(aweme_id, "collecting")
                self.comment_batch_saved.emit(aweme_id)
                progress("正在处理第 {}/{} 个视频：{}".format(index, len(video_ids), aweme_id))

                def save_incrementally(batch):
                    counts = self.database.save_comment_batch(batch)
                    if counts[0]:
                        self.comment_batch_saved.emit(aweme_id)
                    signatures = sum(bool(item.profile_signature) for item in batch)
                    progress(
                        "视频 {}：评论批次新增 {}，重复 {}；含简介 {}。".format(
                            aweme_id, counts[0], counts[1], signatures
                        )
                    )
                    return counts

                def save_profile_detail(
                    sec_uid, nickname, profile_signature, phone_contact,
                    wechat_contact, unique_id,
                ):
                    # Douyin's comment response contains the commenter and
                    # IDs, but the public signature is returned by the
                    # profile endpoint.  Dija reads that endpoint in the
                    # same collection pass.  Persist and refresh each batch
                    # as soon as it arrives so the 简介 column fills while
                    # collection is still running.
                    updated = self.database.enrich_comments_by_sec_uid(
                        sec_uid,
                        nickname,
                        profile_signature,
                        phone_contact,
                        wechat_contact,
                        unique_id,
                    )
                    if updated:
                        # 记下被回填的用户，界面刷新时只更新这些行
                        self._pending_profile_secs.add(str(sec_uid or ""))
                        self.comment_batch_saved.emit(aweme_id)
                    return updated

                try:
                    result = self.browser_service.collect_video_comments(
                        storage_state=last_state or storage_state,
                        account_id=account.id,
                        aweme_id=aweme_id,
                        max_count=max_count,
                        stop_event=stop,
                        progress=progress,
                        on_batch=save_incrementally,
                        # The comment response supplies IDs and basic fields;
                        # the public signature is returned by the profile
                        # endpoint.  Read it in the same batched collection
                        # pass, as the reference application does.
                        on_user_detail=save_profile_detail,
                        get_cached_user_detail=self.database.get_cached_comment_profile,
                        fetch_user_detail=fetch_signature,
                        extract_phone=False,
                        extract_wechat=False,
                        include_replies=include_replies,
                        ticket_check=ticket_check,
                    )
                except BrowserTaskCancelled:
                    result = CommentCollectionResult(
                        "canceled", "评论采集已停止，已保存的数据不会丢失。"
                    )
                except Exception as error:
                    result = CommentCollectionResult(
                        "failed", str(error).splitlines()[0][:400]
                    )
                last_state = result.storage_state or last_state

                # 全量模式的手机号步骤不再要求评论采集必须 success：评论是边采
                # 边入库的，采集失败或中途被打断时库里同样留着待查用户，跳过
                # 就等于这一轮白采（2026-11-03 定位：全量模式采集完却一个手机号
                # 都没有，attempts 全为 0）。只有「用户主动停止」和「会话需人工/
                # 已失效」才真的跳过——那两种情况下请求也是白费。
                if (
                    full_mode
                    and result.status != "canceled"
                    and not stop.is_set()
                    and result.status not in ("canceled", "needs_human", "expired")
                ):
                    # The full 8.0 flow resolves phones after the comment
                    # pages have produced SecUIDs.  Reuse the same reference,
                    # desktop and public-page fallbacks as the standalone
                    # phone collector, while updating this video's rows.
                    # 手机号补采跟随「评论采集」页当前的筛选条件：用户在界面上筛了
                    # 「只看德国」，就不该把国内评论的号码也补进来。
                    # 以前这里直接拿 list_comments(aweme_id) 全量去抓，于是补回来的号码
                    # 和界面上的筛选对不上（看着像"筛选没生效"）。
                    comment_rows = self.comment_page.filter_rows(
                        self.database.list_comments(aweme_id)
                    )
                    if not comment_rows:
                        progress(
                            "全量模式：当前筛选条件下没有可补采的评论，跳过手机号读取"
                        )
                    sec_uids = list(dict.fromkeys(
                        str(row.get("sec_uid") or "").strip()
                        for row in comment_rows
                        if str(row.get("sec_uid") or "").strip()
                        and not str(row.get("phone_contact") or "").strip()
                        and str(row.get("phone_status") or "pending") in {"pending", "failed"}
                    ))
                    if sec_uids:
                        progress(
                            "全量模式：按正式版 8.0 接口链路读取 {} 个评论用户手机号...".format(
                                len(sec_uids)
                            )
                        )

                        remaining_uids = []
                        local_matched = 0
                        for sec_uid in sec_uids:
                            local_phone = self.database.find_local_phone_for_sec_uid(sec_uid)
                            if local_phone:
                                updated = self.database.enrich_comments_by_sec_uid(
                                    sec_uid, phone_contact=local_phone
                                )
                                self.database.mark_phone_attempt(sec_uid, "matched")
                                local_matched += 1
                                if updated:
                                    self.comment_batch_saved.emit("")
                            else:
                                remaining_uids.append(sec_uid)
                        if local_matched:
                            progress(
                                "全量模式：从已有昵称、评论和简介中命中 {} 个手机号。".format(
                                    local_matched
                                )
                            )

                        def save_full_phone(sec_uid, phone):
                            updated = self.database.enrich_comments_by_sec_uid(
                                sec_uid, phone_contact=phone
                            )
                            if updated:
                                self.comment_batch_saved.emit("")
                            return updated

                        try:
                            phone_result = self.browser_service.collect_user_phones(
                                storage_state=last_state or storage_state,
                                sec_uids=remaining_uids,
                                stop_event=stop,
                                progress=progress,
                                on_phone=save_full_phone,
                                # 必须带账号 ID：否则补采手机号时用的是 "default"
                                # 设备档案，同一账号在评论采集和补采里变成两台不同机器。
                                account_id=account.id,
                                on_result=lambda sec_uid, status, error: self.database.mark_phone_attempt(
                                    sec_uid, status, error
                                ),
                            )
                            last_state = phone_result.storage_state or last_state
                            progress(
                                "全量模式手机号处理完成：本地命中 {} 个，接口识别 {} 个，更新 {} 条。".format(
                                    local_matched,
                                    phone_result.matched_count,
                                    phone_result.updated_count,
                                )
                            )
                            if phone_result.status == "canceled":
                                result = CommentCollectionResult(
                                    "canceled", phone_result.message,
                                    result.collected_count,
                                    result.duplicate_count,
                                    last_state,
                                )
                        except Exception as error:
                            progress(
                                "全量模式手机号读取失败，评论数据已保留：{}".format(
                                    str(error).splitlines()[0][:300]
                                )
                            )
                total_inserted += result.collected_count
                total_duplicates += result.duplicate_count
                status = {
                    "success": "completed", "needs_human": "paused",
                    "canceled": "paused", "failed": "failed",
                    # 采集被时长上限截断时返回 paused：必须真的落成 paused，
                    # 否则会退化成 failed（.get 的默认值），或者被当成 completed 之后
                    # 再也进不了待采列表。
                    "paused": "paused",
                }.get(result.status, "failed")
                # paused 也要写原因：截断续采和「需要验证」都落成 paused，
                # 不带 error_message 就分不清这一条为什么暂停。
                self.database.update_comment_queue_status(
                    aweme_id, status,
                    result.message if status in ("failed", "paused") else "",
                )
                messages.append("{}：{}".format(aweme_id, result.message))
                progress("视频 {}：{}".format(aweme_id, result.message))
                if result.status == "failed":
                    failed_videos += 1
                    progress("当前视频失败，继续处理队列中的下一个视频。")
                    continue
                if result.status == "paused":
                    # paused 只有一个来源：被采集时长上限截断（needs_human 是「验证」，
                    # 两者是不同的 status）。这不是账号问题，必须继续处理队列里的下一个
                    # 视频 —— 否则一条大视频被截断就把整轮采集停掉。
                    progress("当前视频被采集时长上限截断，继续处理下一个视频。")
                    continue
                if result.status != "success":
                    final_status = result.status
                    break
            # 只有还没被更强结论覆盖时才降级成 failed：needs_human / expired 必须
            # 原样传出去，否则 apply_result 不会开验证事件、也不会把账号状态写成
            # 待人工处理（实测 20:11 那次：5 个视频失败 + 1 个视频验证 → 仍报 failed，
            # 于是账号一直显示有效、验证窗口也不弹）。
            if failed_videos and final_status == "success":
                final_status = "failed"
            return CommentCollectionResult(
                final_status,
                "队列处理结束：新增 {} 条，重复 {} 条，失败视频 {} 个。{}".format(
                    total_inserted, total_duplicates, failed_videos,
                    " ".join(messages[-3:])
                ),
                total_inserted,
                total_duplicates,
                last_state,
            )

        def apply_result(value: object) -> None:
            if not isinstance(value, CommentCollectionResult):
                raise TypeError("Unexpected comment collection result")
            if value.storage_state:
                status = self._session_status_for_collection(value.status, account)
                if status is not None:
                    self.database.update_session(
                        account.id,
                        self.credentials.encrypt_json(value.storage_state),
                        status,
                    )
            if value.status == "needs_human":
                self.database.open_verification_incident(account.id, value.message)
                self._pending_comment_verification = account.id
            elif value.status == "success":
                self.database.resolve_verification_incidents(account.id)
            self.refresh_accounts()
            self.refresh_comment_page()
            # 结果汇总只进日志面板：operation_status 在「采集参数」卡里，
            # 写进去会让参数区冒出一行日志（用户已反馈）。
            self.comment_page.append_collection_log(value.message)
            self.statusBar().showMessage(value.message, 10000)

        self._start_worker(
            task,
            apply_result,
            "正在读取所选视频的公开评论...",
            surface=self.comment_page,
        )

    def delete_video_results(self, request: object) -> None:
        if not isinstance(request, dict):
            return
        aweme_ids = request.get("aweme_ids")
        if aweme_ids is not None and not isinstance(aweme_ids, list):
            return
        if isinstance(aweme_ids, list) and not aweme_ids:
            return
        if self.worker and self.worker.isRunning():
            self._show_warning("无法删除", "请先停止或等待当前采集完成。")
            return
        # 删除全部时提示的条数必须是「全部结果」，不能用筛选后表格的可见行数：
        # 用户勾的是全部结果，写 3 条却删 5 条会被当成删错。
        total_results = len(getattr(self.video_page, "_result_rows", []) or [])
        count = (
            len(aweme_ids)
            if aweme_ids is not None
            else (total_results or self.video_page.result_table.rowCount())
        )
        prompt = (
            "确定从累计视频结果中永久删除选中的 {} 条视频吗？".format(count)
            if aweme_ids is not None
            else "确定从累计视频结果中永久删除全部 {} 条视频吗？".format(count)
        )
        if not self._confirm_destructive(
            "删除视频结果", prompt + "\n\n删除后将从结果库及其关键词关联中移除。"
        ):
            return
        deleted = self.database.delete_all_video_results(aweme_ids)
        self.refresh_video_results()
        self.refresh_video_page()
        message = "已永久删除 {} 条视频结果".format(deleted)
        self.video_page.operation_status.setText(message)
        self.statusBar().showMessage(message, 6000)

    def delete_video_records(self, task_ids: object) -> None:
        selected_ids = [str(item) for item in task_ids] if isinstance(task_ids, list) else []
        if not selected_ids:
            return
        if self.worker and self.worker.isRunning():
            self._show_warning("无法删除", "请先停止或等待当前采集完成。")
            return
        if not self._confirm_destructive(
            "删除采集记录",
            "确定删除选中的 {} 条采集记录吗？\n\n视频基础数据仍保留用于全库去重。".format(
                len(selected_ids)
            ),
        ):
            return
        deleted = self.database.delete_video_tasks(selected_ids)
        self.video_page.set_selected_task_ids([])
        self.refresh_video_page()
        message = "已删除 {} 条采集记录".format(deleted)
        self.video_page.operation_status.setText(message)
        self.statusBar().showMessage(message, 6000)

    def select_all_video_records(self) -> None:
        self.video_page.set_selected_task_ids(self.database.list_video_task_ids())
        message = "已选择全部 {} 条采集记录".format(
            len(self.video_page.selected_task_ids())
        )
        self.video_page.operation_status.setText(message)
        self.statusBar().showMessage(message, 5000)

    def quick_start_video_collection(self) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("正在采集", "请先停止或等待当前采集完成。")
            return
        try:
            keywords, config = self.video_page.collection_config()
            previous_counts = self.database.previously_collected_keyword_counts(keywords)
            if previous_counts:
                details = "\n".join(
                    "{}：历史累计 {} 条视频".format(keyword, previous_counts[keyword])
                    for keyword in keywords
                    if keyword in previous_counts
                )
                if not show_confirm_dialog(
                    self,
                    "关键词已有采集记录",
                    "以下关键词以前采集过：\n\n{}\n\n是否继续？继续后新结果会追加到累计结果中，并按视频 ID 去重。".format(
                        details
                    ),
                    confirm_text="继续采集",
                    cancel_text="取消",
                    danger=False,
                ):
                    return
            account_id, available_at = self.database.reserve_available_account_usage(
                "keyword_video",
                int(config.get("account_window_max", 10)),
                int(config.get("account_window_minutes", 30)),
            )
            if not account_id:
                if available_at:
                    try:
                        local_time = datetime.fromisoformat(available_at).astimezone().strftime(
                            "%H:%M:%S"
                        )
                    except ValueError:
                        local_time = available_at
                    raise ValueError(
                        "所有有效账号均已达到使用上限，预计 {} 后可继续。".format(
                            local_time
                        )
                    )
                raise ValueError("没有可用的登录账号，请先在账号管理中登录或校验会话。")
            task_id = self.database.create_video_task(account_id, keywords, config)
        except ValueError as error:
            self._show_warning("无法开始采集", str(error))
            return
        self.refresh_video_page(task_id)
        self.start_video_task(task_id, usage_reserved=True)

    def resume_video_task(self, task_id: str) -> None:
        video_task = self.database.get_video_task(task_id)
        if not video_task or video_task.status not in ("paused", "canceled"):
            self._show_warning("无法继续", "只有已暂停或已停止的采集记录可以继续。")
            return
        remaining = self.database.list_unfinished_video_keywords(task_id)
        if not remaining:
            self.database.finish_video_task(task_id, "success", "")
            self.refresh_video_page(task_id)
            return
        self.video_page.append_collection_log(
            "继续已暂停记录，仅重跑未完成关键词；当前关键词会从搜索页重新开始。"
        )
        self.start_video_task(task_id, keywords=remaining)

    def start_video_task(
        self,
        task_id: str,
        usage_reserved: bool = False,
        keywords: Optional[List[str]] = None,
    ) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        video_task = self.database.get_video_task(task_id)
        if not video_task or not video_task.account_id:
            self._show_warning("无法启动", "采集记录关联的账号不存在，请重新开始采集。")
            return
        account = self.database.get_account(video_task.account_id)
        if not account:
            self._show_warning("无法启动", "采集记录关联的账号不存在，请重新开始采集。")
            return
        if account.session_status != SessionStatus.VALID.value:
            self._show_warning("账号不可用", "请先在账号管理中重新登录或校验会话。")
            return

        try:
            storage_state = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            self._show_warning("会话读取失败", "当前 Windows 用户无法解密该账号会话。")
            return
        if not usage_reserved:
            available_at = self.database.reserve_account_usage(
                account.id,
                "keyword_video",
                int(video_task.config.get("account_window_max", 10)),
                int(video_task.config.get("account_window_minutes", 30)),
            )
            if available_at:
                try:
                    local_time = datetime.fromisoformat(available_at).astimezone().strftime(
                        "%H:%M:%S"
                    )
                except ValueError:
                    local_time = available_at
                self._show_warning(
                    "账号使用次数已满",
                    "该账号已达到 30 分钟内 10 次的限制，预计 {} 后可用。".format(
                        local_time
                    ),
                )
                return

        self.database.mark_video_task_running(task_id)
        self.video_page.set_active_result_task(task_id)
        self.refresh_video_page(task_id)
        task_keywords = list(keywords or video_task.keywords)

        def task(stop, progress):
            progress("当前使用账号：{}".format(account.display_name or account.id))
            ticket_check = None
            if self._video_ticket_provider is not None:
                ticket_lease = VideoTicketLease(self._video_ticket_provider)
                ticket_error = ticket_lease.start()
                if ticket_error:
                    return VideoCollectionResult(
                        status="failed",
                        message=ticket_error,
                    )
                ticket_check = ticket_lease.check

            def save_incrementally(keyword, batch):
                records = list(batch)
                if not records:
                    return 0, 0
                # 整批一次写库、一次通知刷新，避免逐条写库 + 逐条重建表格造成卡顿
                inserted, duplicate = self.database.save_video_batch(
                    task_id, keyword, records
                )
                self.video_record_saved.emit(task_id)
                return inserted, duplicate

            try:
                return self.browser_service.collect_keyword_videos(
                    storage_state=storage_state,
                    keywords=task_keywords,
                    config=video_task.config,
                    stop_event=stop,
                    progress=progress,
                    on_batch=save_incrementally,
                    on_keyword_status=lambda keyword, status, message: self.database.update_video_keyword(
                        task_id, keyword, status, message
                    ),
                    account_id=video_task.account_id,
                    ticket_check=ticket_check,
                )
            except Exception as error:
                message = str(error).splitlines()[0][:400]
                return VideoCollectionResult(status="failed", message=message)

        def apply_result(value: object) -> None:
            if not isinstance(value, VideoCollectionResult):
                raise TypeError("Unexpected video collection result")
            if value.storage_state:
                account_status = self._session_status_for_collection(value.status, account)
                if account_status is not None:
                    self.database.update_session(
                        account.id,
                        self.credentials.encrypt_json(value.storage_state),
                        account_status,
                    )
            if value.status == "needs_human":
                self.database.open_verification_incident(account.id, value.message)
                self._pending_video_verification = task_id
            elif value.status == "success":
                self.database.resolve_verification_incidents(account.id)
            self.database.finish_video_task(task_id, value.status, value.message)
            self.refresh_accounts()
            self.refresh_video_page(task_id)
            self.video_page.tabs.setCurrentIndex(1 if value.collected_count else 0)
            self.video_page.set_operation_message(value.message)
            self.video_page.append_collection_log(value.message)
            self.statusBar().showMessage(value.message, 10000)

        started = self._start_worker(
            task,
            apply_result,
            "正在启动浏览器并打开搜索页...；视频结果仅属于本次采集记录，历史数据可在采集记录中切换查看。",
            surface=self.video_page,
        )
        if not started:
            # 和私信同样的坑：mark_video_task_running 已经把这条落库成 running，
            # 但 worker 没起来（授权未就绪 / 已有任务在跑）。不补终态的话，
            # resume_video_task 只放行 paused / canceled —— 这条记录既不能继续
            # 也不能重采，只能删掉重建。用 canceled 是为了让它还能被「继续」。
            self.database.finish_video_task(task_id, "canceled", "任务未能启动，可再次点击继续")
            self.refresh_video_page(task_id)

    def start_video_verification(self, task_id: str) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        video_task = self.database.get_video_task(task_id)
        if not video_task or not video_task.account_id or not video_task.keywords:
            self._show_warning("无法验证", "采集记录或关联账号不存在。")
            return
        account = self.database.get_account(video_task.account_id)
        if not account:
            self._show_warning("无法验证", "采集账号不存在。")
            return
        try:
            storage_state = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            self._show_warning("会话读取失败", "当前 Windows 用户无法解密该账号会话。")
            return
        task = lambda stop, progress: self.browser_service.resolve_search_verification(
            storage_state, video_task.keywords[0], stop, progress, account_id=account.id
        )

        def apply_result(value: object) -> None:
            if not isinstance(value, SessionCheckResult):
                raise TypeError("Unexpected verification result")
            if value.storage_state:
                self.database.update_session(
                    account.id,
                    self.credentials.encrypt_json(value.storage_state),
                    value.status,
                )
            if value.status == SessionStatus.VALID:
                self.database.resolve_verification_incidents(account.id)
                headless_config = dict(video_task.config)
                headless_config["headless"] = True
                self.database.update_video_task_config(task_id, headless_config)
                self.database.finish_video_task(task_id, "paused", "")
                self._pending_video_restart = task_id
            self.refresh_accounts()
            self.refresh_video_page(task_id)
            message = (
                "验证完成，正在自动继续采集..."
                if value.status == SessionStatus.VALID
                else value.message
            )
            self.video_page.set_operation_message(message)
            self.statusBar().showMessage(message, 10000)

        self._start_worker(
            task,
            apply_result,
            "等待人工验证...",
            surface=self.video_page,
        )

    def _reassign_after_new_account(self) -> None:
        """新增账号成功后按新账号池重排待发送目标：先问一次，避免打断手工分配。"""
        page = self.private_message_page
        try:
            pending = page.pending_target_count()
        except Exception:  # noqa: BLE001 - 计数失败不影响登录结果
            pending = 0
        if not pending:
            return
        if not show_confirm_dialog(
            self,
            "重新分配待发送目标",
            "已新增账号，是否把 {} 个待发送目标按新账号池重新分配？\n\n"
            "已有分配会被覆盖；点「取消」则保持现在的分配。".format(pending),
            confirm_text="重新分配",
        ):
            page.append_task_log("新增账号：已跳过重分配，保持原分配")
            return
        try:
            page.on_accounts_changed("新增账号")
        except Exception as error:  # noqa: BLE001 - 重分配失败不能影响登录结果
            page.append_task_log("新增账号后重分配失败：{}".format(error))

    def start_login(self) -> None:
        task = lambda stop, progress: self.browser_service.interactive_login(stop, progress)

        def save_new(result: object) -> None:
            session = self._require_captured_session(result)
            encrypted = self.credentials.encrypt_json(session.storage_state)
            self.database.save_login(encrypted, session.profile)
            self.refresh_accounts()
            # 新增账号后把私信任务里已分配的数据按新账号池重排（先问一次）
            self._reassign_after_new_account()
            message = "登录成功"
            self.accounts_page.operation_status.setText(message)
            self.statusBar().showMessage(message, 8000)

        self._start_worker(task, save_new, "等待 Edge 登录...", slot="accounts")

    def start_cookie_import(self, cookie_text: str) -> None:
        """用粘贴的 Cookie 登录：先无头校验，确认有效再入库。"""
        task = lambda stop, progress: self.browser_service.import_cookie_session(
            cookie_text, stop, progress
        )

        def save_imported(result: object) -> None:
            session = self._require_captured_session(result)
            encrypted = self.credentials.encrypt_json(session.storage_state)
            self.database.save_login(encrypted, session.profile)
            self.refresh_accounts()
            self._reassign_after_new_account()
            # 抖音网页版本来就有 60~90 条 Cookie（设备ID、签名、埋点、AB 分流等），
            # 粘贴的往往只是一小段。这里说清「校验后浏览器里一共多少条」，避免
            # 用户以为「我只粘了几条，怎么冒出 80 个」。
            name = (session.profile.nickname if session.profile else "") or "新账号"
            message = "Cookie 导入成功（{}）：浏览器内共 {} 条登录凭证，属正常".format(
                name, session.cookie_count
            )
            self.accounts_page.operation_status.setText(message)
            self.accounts_page.operation_status.setVisible(True)
            self.statusBar().showMessage(message, 8000)

        self._start_worker(task, save_imported, "正在校验 Cookie...", slot="accounts")

    def start_cookie_relogin(self, account_id: str, cookie_text: str) -> None:
        """用 Cookie 给已有账号找回登录态（免扫码重登）。

        和「导入 Cookie」的区别：这里明确指定账号，保存时只覆盖这一条记录。
        如果粘贴的 Cookie 属于另一个号，import_cookie_session 会拒绝，
        避免把别的账号的会话写进来、后面用错身份发消息。
        """
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        task = lambda stop, progress: self.browser_service.import_cookie_session(
            cookie_text, stop, progress, expect=account
        )

        def save_relogin(result: object) -> None:
            session = self._require_captured_session(result)
            encrypted = self.credentials.encrypt_json(session.storage_state)
            self.database.update_session(
                account_id, encrypted, SessionStatus.VALID, session.profile
            )
            self.refresh_accounts()
            message = "已用 Cookie 重登：{}".format(
                session.profile.nickname or account.display_name
            )
            self.accounts_page.operation_status.setText(message)
            self.accounts_page.operation_status.setVisible(True)
            self.statusBar().showMessage(message, 8000)

        self._start_worker(task, save_relogin, "正在校验 Cookie...", slot="accounts")

    def copy_account_cookie(self, account_id: str, mode: str = "all") -> None:
        """把账号当前的 Cookie 拼成 `k=v; k2=v2` 放到剪贴板。

        mode="essential" 只复制 sessionid / sid_guard 等 6 项（对标挖客云的
        「关键项」视图），mode="all" 是全部项。
        """
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        try:
            state = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            self._show_warning("读取失败", "该账号的会话数据无法解密，请重新登录一次。")
            return
        if mode == "essential":
            text = essential_cookie_string_from_storage_state(state)
            if not text:
                self._show_warning(
                    "没有可复制的关键 Cookie",
                    "这个账号的会话里没有 sessionid / sid_guard 一类登录凭证，"
                    "请重新登录一次，或改用「复制全部 Cookie」。",
                )
                return
        else:
            text = cookie_string_from_storage_state(state)
        if not text:
            self._show_warning("没有可复制的 Cookie", "该账号还没有保存登录态，请先登录。")
            return
        QApplication.clipboard().setText(text)
        # 条数按解析结果算，不能数 '='：Cookie 值本身可能含 =（base64 填充）
        count = len(parse_cookie_string(text))
        label = "关键 Cookie" if mode == "essential" else "Cookie"
        message = "已复制 {} 个{}到剪贴板（{} 字符）".format(count, label, len(text))
        self.statusBar().showMessage(message, 6000)

    def edit_account_note(self, account_id: str) -> None:
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        note, accepted = QInputDialog.getText(
            self,
            "编辑备注",
            "备注：",
            text=account.note,
        )
        if not accepted:
            return
        note = note.strip()
        if len(note) > 500:
            self._show_warning("备注过长", "备注最多支持 500 个字符。")
            return
        if not self.database.update_account_note(account_id, note):
            self._show_warning("保存失败", "账号不存在，请刷新列表后重试。")
            return
        self.refresh_accounts()
        self.accounts_page.operation_status.setText("备注已保存")
        self.statusBar().showMessage("备注已保存", 5000)

    def edit_account_wechat(self, account_id: str) -> None:
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        wechat, accepted = QInputDialog.getText(
            self,
            "编辑微信号",
            "微信号：",
            text=account.wechat,
        )
        if not accepted:
            return
        wechat = wechat.strip()
        if len(wechat) > 100:
            self._show_warning("微信号过长", "微信号最多支持 100 个字符。")
            return
        if not self.database.update_account_wechat(account_id, wechat):
            self._show_warning("保存失败", "账号不存在，请刷新列表后重试。")
            return
        self.refresh_accounts()
        self.accounts_page.operation_status.setText("微信号已保存")
        self.statusBar().showMessage("微信号已保存", 5000)

    def set_account_proxy(self, account_id: str, choice: str) -> None:
        """账号页选了代理：写库。'' = 跟随全局，direct = 不用代理，其它 = 具体地址。"""
        try:
            self.database.set_account_proxy(str(account_id), str(choice or ""))
            # 手动输入的地址顺手收进代理库：否则下次刷新账号表，
            # 这个地址不在候选里，下拉会显示成「已删除」。
            if choice and choice not in ("", "direct"):
                if not any(
                    str(row.get("address") or "") == choice
                    for row in self.database.list_proxies()
                ):
                    self.database.add_proxies([choice], "http")
                    addresses = [
                        str(row.get("address") or "")
                        for row in self.database.list_proxies()
                    ]
                    # 只刷新下拉候选，不重建整张账号表：
                    # 重建会把用户刚操作的那个下拉框销毁，手感上会闪一下。
                    self.accounts_page.set_proxy_options(addresses)
                    try:
                        self.settings_page._load_proxies()
                    except Exception:  # noqa: BLE001 - 设置页同步失败不影响账号保存
                        pass
        except Exception as error:  # noqa: BLE001 - 写库失败只提示
            self.statusBar().showMessage("保存代理失败：{}".format(error), 6000)

    def reset_account_browser_env(self, account_id: str) -> None:
        """重置某账号的浏览器环境目录（原来在系统设置里，属于针对单账号的操作）。

        登录态存在账号表里、不在环境目录，所以删环境不会掉登录；
        下次运行会重新建档（屏幕档案 / 指纹种子）。
        """
        account = self.database.get_account(account_id)
        label = (
            (account.display_name or account.nickname or account_id)
            if account is not None
            else account_id
        )
        if not self._confirm_destructive(
            "重置浏览器环境",
            "将删除「{}」的浏览器环境目录（缓存、指纹种子）。\n"
            "账号登录态不受影响，下次运行会重新建立环境。".format(label),
            confirm_text="重置",
        ):
            return
        try:
            manager = getattr(self.browser_service, "profile_manager", None)
            removed = manager.reset(account_id) if manager is not None else False
            # 持久化浏览器 user-data 在数据库旁的 profiles/<id>，与 ProfileManager
            # 的 %LOCALAPPDATA% 目录是两处；这里要一起清，否则「重置」只删了指纹
            # 种子，Cookie/缓存/登录态仍留在 data/profiles 里。
            safe = "".join(
                char for char in str(account_id) if char.isalnum() or char in ("-", "_")
            ) or "default"
            persistent = self.database.path.parent / "profiles" / safe
            if persistent.is_dir():
                shutil.rmtree(persistent, ignore_errors=True)
                removed = True
        except Exception as error:  # noqa: BLE001 - 删目录失败只提示
            show_floating_toast(self, "重置失败：{}".format(error), "error")
            return
        show_floating_toast(
            self,
            "已重置「{}」的浏览器环境".format(label)
            if removed
            else "该账号还没有环境目录，无需重置",
        )

    def set_account_enabled(self, account_id: str, enabled: bool) -> None:
        account = self.database.get_account(account_id)
        if not account:
            self.accounts_page.operation_status.setText("账号不存在，请刷新列表")
            return
        if not self.database.set_account_enabled(account_id, enabled):
            self._show_warning("保存失败", "账号不存在，请刷新列表后重试。")
            return
        label = account.nickname or account.display_name or "账号"
        message = "{} 已{}".format(label, "启用" if enabled else "停用")
        self.refresh_accounts()
        self.accounts_page.operation_status.setText(message)
        self.statusBar().showMessage(message, 4000)

    def set_all_accounts_enabled(self, enabled: bool) -> None:
        if not self.database.list_accounts():
            self.accounts_page.operation_status.setText("没有账号可操作")
            return
        count = self.database.set_all_accounts_enabled(enabled)
        message = "已{} {} 个账号".format("启用" if enabled else "停用", count)
        self.refresh_accounts()
        self.accounts_page.operation_status.setText(message)
        self.statusBar().showMessage(message, 4000)

    def delete_account(self, account_id: str) -> None:
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        account_label = account.nickname or account.uid or "资料待完善账号"
        dlg = ConfirmDialog(
            self,
            title="删除账号",
            message="确定删除“{}”吗？\n\n该账号保存在本机的登录会话和验证记录也会一并删除。".format(account_label),
            buttons=[("删除", "destructive"), ("取消", "cancel")],
            danger=True,
        )
        dlg.exec()
        if dlg.result_role() != "destructive":
            return
        if not self.database.delete_account(account_id):
            self._show_warning("删除失败", "账号不存在，请刷新列表后重试。")
            return
        self.refresh_accounts()
        self.accounts_page.operation_status.setText("账号已删除")
        self.statusBar().showMessage("账号已删除", 5000)

    def delete_all_accounts(self) -> None:
        count = self.database.delete_all_accounts()
        self.refresh_accounts()
        self.accounts_page.operation_status.setText("已删除全部 {} 个账号".format(count))
        self.statusBar().showMessage("已删除全部账号", 5000)

    def delete_accounts_confirmed(self, account_ids: object) -> None:
        """右键批量删除：已在账号页弹过确认，这里直接删，不再二次弹窗。"""
        if not isinstance(account_ids, (list, tuple)):
            return
        deleted = 0
        for account_id in account_ids:
            if self.database.delete_account(str(account_id)):
                deleted += 1
        self.refresh_accounts()
        self.accounts_page.operation_status.setText("已删除 {} 个账号".format(deleted))
        self.statusBar().showMessage("已删除 {} 个账号".format(deleted), 5000)

    def start_validation(self, account_id: str) -> None:
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        try:
            storage_state = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            self.database.set_session_status(account_id, SessionStatus.ERROR)
            self.refresh_accounts()
            self._show_warning("会话读取失败", "当前 Windows 用户无法解密该账号会话。")
            return

        task = lambda stop, progress: self.browser_service.validate_session(
            storage_state, stop, progress, account_id=account_id
        )

        def apply_result(value: object) -> None:
            if not isinstance(value, SessionCheckResult):
                raise TypeError("Unexpected validation result")
            if value.status == SessionStatus.VALID and value.storage_state:
                encrypted = self.credentials.encrypt_json(value.storage_state)
                self.database.update_session(
                    account_id, encrypted, SessionStatus.VALID, value.profile
                )
                self.database.resolve_verification_incidents(account_id)
            else:
                self.database.set_session_status(account_id, value.status)
                if value.status == SessionStatus.NEEDS_HUMAN:
                    self.database.open_verification_incident(account_id, value.message)
            self.refresh_accounts()
            status_tone = {
                SessionStatus.VALID: "ok",
                SessionStatus.NEEDS_HUMAN: "warn",
                SessionStatus.EXPIRED: "warn",
                SessionStatus.ERROR: "bad",
            }.get(value.status, "info")
            self.accounts_page.finish_validation(value.message, status_tone)
            if value.status == SessionStatus.NEEDS_HUMAN:
                self.accounts_page.operation_status.setText(value.message)
            else:
                self.accounts_page.operation_status.setText(value.message)
                self.statusBar().showMessage(value.message, 6000)

        if not self._start_worker(task, apply_result, "正在校验会话...", slot="accounts"):
            return
        # 启动成功后才接管横幅；失败（已有任务在跑）直接返回，不动正在进行的横幅。
        self.accounts_page.begin_validation(1, "正在校验会话...")

    def start_validate_all(self) -> None:
        accounts = self.database.list_accounts()
        prepared = []
        immediate_results = []
        for account in accounts:
            try:
                state = self.credentials.decrypt_json(account.encrypted_storage_state)
            except Exception:
                immediate_results.append(
                    BatchCheckItem(
                        account.id,
                        SessionCheckResult(SessionStatus.ERROR, "会话读取失败。"),
                    )
                )
            else:
                prepared.append((account.id, state))

        def task(stop, progress):
            items = list(immediate_results)
            total = len(prepared)
            for index, (account_id, state) in enumerate(prepared, start=1):
                if stop.is_set():
                    break
                progress("正在校验第 {}/{} 个账号...".format(index, total))
                result = self.browser_service.validate_session(
                    state, stop, progress, account_id=account_id
                )
                items.append(BatchCheckItem(account_id, result))
            return BatchCheckResult(tuple(items))

        def apply_batch(value: object) -> None:
            if not isinstance(value, BatchCheckResult):
                raise TypeError("Unexpected batch validation result")
            valid = expired = human = errors = 0
            for item in value.items:
                result = item.result
                if result.status == SessionStatus.VALID and result.storage_state:
                    encrypted = self.credentials.encrypt_json(result.storage_state)
                    self.database.update_session(
                        item.account_id,
                        encrypted,
                        SessionStatus.VALID,
                        result.profile,
                    )
                    self.database.resolve_verification_incidents(item.account_id)
                    valid += 1
                else:
                    self.database.set_session_status(item.account_id, result.status)
                    if result.status == SessionStatus.NEEDS_HUMAN:
                        self.database.open_verification_incident(
                            item.account_id, result.message
                        )
                        human += 1
                    elif result.status == SessionStatus.EXPIRED:
                        expired += 1
                    else:
                        errors += 1
            self.refresh_accounts()
            message = "校验完成：有效 {}，失效 {}，待验证 {}，失败 {}".format(
                valid, expired, human, errors
            )
            self.accounts_page.operation_status.setText(message)
            batch_tone = "bad" if errors else ("warn" if (expired or human) else "ok")
            self.accounts_page.finish_validation(message, batch_tone)
            self.statusBar().showMessage(message, 10000)

        if not self._start_worker(task, apply_batch, "正在依次校验全部账号...", slot="accounts"):
            return
        self.accounts_page.begin_validation(max(1, len(prepared)), "正在依次校验全部账号...")

    def start_verification(self, account_id: str, resume_collection: bool = False) -> None:
        """打开可见浏览器让操作员过验证。

        resume_collection=True 表示这次验证是「评论采集中撞到验证码」触发的：
        过完验证就自动接着采（和视频采集一致）。操作员自己在账号管理里点
        「重新验证」时是 False，不能替他擅自开始采集。
        """
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        try:
            storage_state = self.credentials.decrypt_json(account.encrypted_storage_state)
        except Exception:
            storage_state = None

        task = lambda stop, progress: self.browser_service.interactive_login(
            stop, progress, existing_state=storage_state
        )

        def save_existing(result: object) -> None:
            session = self._require_captured_session(result)
            encrypted = self.credentials.encrypt_json(session.storage_state)
            self.database.update_session(
                account_id, encrypted, SessionStatus.VALID, session.profile
            )
            self.database.resolve_verification_incidents(account_id)
            self.refresh_accounts()
            # 和视频采集保持一致：验证通过就自动接着采，不用手动再点一次「开始」。
            # 队列里没采完的视频是 paused（截断）或还在 pending，
            # list_pending_comment_video_ids 会把它们一起带上，所以重新开始只采剩下的。
            try:
                limit = int(self.comment_page.limit_input.text().strip())
            except (AttributeError, ValueError):
                limit = 0
            message = (
                "验证完成，正在自动继续采集..."
                if resume_collection and limit >= 1
                else "验证完成，账号会话已恢复。"
            )
            self.accounts_page.operation_status.setText(message)
            self.statusBar().showMessage(message, 8000)
            if resume_collection and limit >= 1:
                QTimer.singleShot(0, lambda: self.start_comment_collection(limit))

        try:
            original_status = SessionStatus(str(account.session_status or ""))
        except ValueError:
            original_status = SessionStatus.VALID
        self.database.set_session_status(account_id, SessionStatus.NEEDS_HUMAN)
        self.database.open_verification_incident(account_id, "操作员打开验证窗口")
        self.refresh_accounts()
        started = self._start_worker(task, save_existing, "等待人工验证...", slot="accounts")
        if not started:
            # 验证窗口没能打开（授权未就绪 / 已有任务在跑）：把刚写进去的
            # NEEDS_HUMAN 和 incident 回滚，否则账号会被标成「待人工处理」却
            # 没有任何窗口可操作，用户只能莫名其妙地再点一次「重新验证」。
            try:
                self.database.set_session_status(account_id, original_status)
                self.database.resolve_verification_incidents(account_id)
            except Exception:  # noqa: BLE001 - 回滚失败也不能把异常抛给界面
                pass
            self.refresh_accounts()

    def _parallel_channels(self, kind: str) -> int:
        """读设置决定并行通道数；0 表示「按本机配置推荐」。

        kind: "auto_reply" | "nurture"。设置项缺省/异常都退回 1（串行），
        宁可慢一点，也不要因为配置读不出来就突然开一堆浏览器把机器拖死。
        """
        try:
            raw_flag = str(self.database.get_setting("parallel_enabled", "1")).strip().lower()
            if raw_flag in ("0", "false", "off", "no"):
                return 1
            key = "auto_reply_channels" if kind == "auto_reply" else "nurture_channels"
            value = int(str(self.database.get_setting(key, "0")).strip() or 0)
        except Exception:
            return 1
        if value > 0:
            return max(1, value)
        try:
            return hardware.recommend_auto_reply() if kind == "auto_reply" else hardware.recommend_nurture()
        except Exception:
            return 1

    def _persist_transport_states(self, transport) -> None:
        """把长任务运行期间浏览器刷新过的登录态写回数据库。

        自动回复 / 养号是长任务，抖音在运行中会刷新 sessionid 等 cookie。若只在
        结束时关浏览器而不写回，下次启动用的还是旧的 storage_state，表现出来就是
        「暂停/停止后重新启动，账号登录状态就失效了」。所以每次任务收尾必须落库。
        """
        states = getattr(transport, "saved_states", None) or {}
        for account_id, state in list(states.items()):
            if not state:
                continue
            try:
                account = self.database.get_account(account_id)
                if account is None:
                    continue
                # 只更新登录态，不要把运行期刚标出的 needs_human / expired 洗白：
                # auto_reply_runtime 撞验证码时已经把账号写成 needs_human 并开了
                # verification_incident，这里无条件写 VALID 会让死会话继续被派单，
                # 界面上「待人工处理」也会凭空变回「有效」。
                try:
                    status = SessionStatus(str(account.session_status or ""))
                except ValueError:
                    status = SessionStatus.VALID
                self.database.update_session(
                    account_id,
                    self.credentials.encrypt_json(state),
                    status,
                )
            except Exception:
                continue

    # ------------------------------------------------------------ 实况大屏
    # 任务键 → 页面属性 → 显示名。大屏的卡片、日志分组、停止按钮都按这张表走。
    _DASHBOARD_SOURCES = (
        ("video", "video_page", "视频采集"),
        ("comment", "comment_page", "评论采集"),
        ("live", "live_page", "直播截流"),
        ("private", "private_message_page", "私信任务"),
        ("auto_reply", "auto_reply_page", "自动回复"),
        ("nurture", "nurture_page", "自动养号"),
    )

    def _register_dashboard_sources(self) -> None:
        """把各页日志面板挂到统一总线上，并告诉大屏有哪些任务键。"""
        sources = []
        for key, attr, label in self._DASHBOARD_SOURCES:
            page = getattr(self, attr, None)
            if page is None:
                continue
            panel = getattr(page, "log_panel", None) or getattr(page, "task_log_panel", None)
            if panel is not None and hasattr(panel, "set_source"):
                panel.set_source(key, label)
            sources.append((key, label))
        self.dashboard_page.bind_sources(sources)
        # 大屏上「清空」= 内存 + 库里同一任务的记录一起清，避免重启又冒出来。
        self.dashboard_page.set_log_eraser(self.database.delete_runtime_logs)
        # 只有这三个任务真有暂停能力，其余任务卡上不显示「暂停」
        self.dashboard_page.set_pause_keys({"private", "auto_reply", "nurture"})

    def _dashboard_key_for(self, surface: object) -> str:
        for key, attr, _label in self._DASHBOARD_SOURCES:
            if getattr(self, attr, None) is surface:
                return key
        return ""

    def _on_dashboard_stop(self, key: str) -> None:
        """大屏卡片上的「停止」：自动回复走自己的槽，其余走主任务槽。"""
        self.stop_current_task("auto_reply" if key == "auto_reply" else "main")

    def _on_dashboard_pause(self, key: str) -> None:
        """大屏卡片上的「暂停 / 继续」：转发到各任务自己的暂停开关，再把状态回显。"""
        handlers = {
            "private": self.pause_private_message_task,
            "auto_reply": self.pause_auto_reply_task,
            "nurture": self.pause_nurture_task,
        }
        handler = handlers.get(str(key or ""))
        if handler is None:
            return
        handler()
        control = {
            "private": self._private_pause,
            "auto_reply": self._auto_reply_pause,
            "nurture": self._nurture_pause,
        }.get(str(key or ""))
        self.dashboard_page.set_task_paused(
            key, bool(control is not None and control.paused.is_set())
        )

    def _open_dashboard(self) -> None:
        """状态栏入口：切到实况大屏，优先选中正在跑的那个任务。"""
        for index, button in enumerate(self.nav_buttons):
            if button.text() == "实况大屏":
                self._select_page(index)
                break
        running = self.dashboard_page.running_keys()
        if running:
            self.dashboard_page.select_task(running[0])

    def _focus_dashboard_on_start(self, key: str) -> None:
        """任务一启动就切到实况大屏，并给一条悬浮提示，别让人找不到日志。"""
        label = next(
            (text for source_key, _attr, text in self._DASHBOARD_SOURCES if source_key == key),
            key,
        )
        self._open_dashboard()
        self.dashboard_page.select_task(key)
        show_floating_toast(
            self.dashboard_page,
            "已进入实况大屏：{} 的运行轨迹都在这里".format(label),
            "info",
        )

    def _sync_task_progress(self) -> None:
        """把各页面自己算出来的「第几个 / 共几个」喂给实况大屏的进度条。"""
        for key, attr in (
            ("comment", "comment_page"),
            ("private", "private_message_page"),
            ("live", "live_page"),
        ):
            if not self.dashboard_page.is_running(key):
                continue
            page = getattr(self, attr, None)
            getter = getattr(page, "task_progress", None)
            if not callable(getter):
                continue
            try:
                done, total = getter()
            except Exception:  # noqa: BLE001 - 单页取不到不影响其它任务
                continue
            self.dashboard_page.set_task_progress(key, int(done), int(total))

    def _on_dashboard_running_state(self, count: int) -> None:
        """侧边栏「实况大屏」右侧显示运行中 / 未运行。"""
        for button in self.nav_buttons:
            if button.text() == "实况大屏":
                set_state = getattr(button, "set_state_badge", None)
                if callable(set_state):
                    set_state("运行中" if count else "未运行", "ok" if count else "neutral")
                break

    def stop_current_task(self, slot: str = "main") -> None:
        if slot == "auto_reply":
            worker = self.auto_reply_worker
            surface = self._auto_reply_surface or self.auto_reply_page
            if not worker or not worker.isRunning():
                return
            worker.request_stop()
            mark = getattr(surface, "mark_stopping", None)
            if callable(mark):
                mark()
            append_log = getattr(surface, "append_collection_log", None)
            if callable(append_log):
                append_log("正在停止自动回复，请稍候...")
            self.statusBar().showMessage("正在停止自动回复...")
            return
        if slot == "accounts":
            worker = self.accounts_worker
            if not worker or not worker.isRunning():
                return
            worker.request_stop()
            self.statusBar().showMessage("正在停止账号操作...")
            return
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            if self._active_surface is self.private_message_page:
                self.private_message_page.start_task_button.setText("停止中")
                self.private_message_page.start_task_button.setEnabled(False)
                self.private_message_page.pause_task_button.setEnabled(False)
                self.private_message_page._set_status("正在停止私信任务；已提交项仍需确认回执，未提交项保留")
            elif self._active_surface in (self.auto_reply_page, self.nurture_page):
                self._active_surface.mark_stopping()
                self._active_surface.append_collection_log("正在停止当前任务，请稍候...")
            self.statusBar().showMessage("正在停止当前浏览器操作...")
            # 停止看门狗：worker 阻塞在不响应 stop 的调用（浏览器进程被杀、CDP 断连）
            # 时 run() 永不返回，界面会永远停在「正在停止…」。超时后强制终止并恢复 UI。
            self._arm_stop_watchdog()

    def _arm_stop_watchdog(self, timeout_ms: int = 30_000) -> None:
        """停止后若 worker 在超时内没退出，强制终止并恢复界面可操作。"""
        if getattr(self, "_stop_watchdog", None) is not None:
            self._stop_watchdog.stop()
        self._stop_watchdog = QTimer(self)
        self._stop_watchdog.setSingleShot(True)
        self._stop_watchdog.setInterval(timeout_ms)
        self._stop_watchdog.timeout.connect(self._on_stop_watchdog)
        self._stop_watchdog.start()

    def _on_stop_watchdog(self) -> None:
        worker = self.worker
        if worker is None or not worker.isRunning():
            return
        # 30 秒还停不下来，说明 worker 卡在某个不响应 stop 的底层调用里。
        # 先给 3 秒自然退出：绝大多数卡顿会在这段时间内因为底层调用自带超时返回，
        # 就不必走到 terminate。QThread.terminate() 在 Windows 上是 TerminateThread，
        # 被杀的线程可能正持 GIL、或在 SQLite 写事务里 —— 会导致整个进程永久阻塞
        # 或留下半提交数据，所以只把它当最后手段。
        # terminate 之后必须等线程真正结束再 deleteLater：QThread 在运行中被销毁
        # 会让 Qt 直接 abort（之前 terminate 后立刻走 _on_worker_finished 就崩过）。
        try:
            if not worker.wait(3000):
                worker.terminate()
                if not worker.wait(2000):
                    # 线程仍未退出：绝不能 deleteLater（运行中线程被销毁会让 Qt abort）。
                    # 保留 worker 引用、锁住槽位，提示重启，不冒崩溃或双开的风险。
                    self._close_abandoned_run_state()
                    self.statusBar().showMessage("任务线程未能结束，请重启程序", 15000)
                    return
        except Exception:
            pass
        # 强杀路径下 runner 的 finally 不会执行：把可能残留的运行态就地补写终态，
        # 否则私信 run 会永远停在 running，而 recover 对「本进程 pid」恒判活着。
        self._close_abandoned_run_state()
        self.statusBar().showMessage("任务未能正常停止，已强制结束并清理运行记录", 8000)
        surface = self._active_surface
        append_log = getattr(surface, "append_collection_log", None) if surface is not None else None
        if callable(append_log):
            try:
                append_log("任务超时未响应，已强制结束")
            except Exception:
                pass
        try:
            self._on_worker_finished()
        except Exception:
            # 看门狗自身任何异常都不能让界面卡在「正在停止」。
            self.worker = None
            self._active_surface = None

    def _close_abandoned_run_state(self) -> bool:
        """补写仍挂在 running 的私信 run 终态；写成功才丢弃 run id。

        私信 runner 的唯一终态写入点是 PrivateMessageRunner.run 的 finally。看门狗
        走 terminate 时那个 finally 不会执行；而 terminate 恰好可能落在持 SQLite 写
        事务的调用里，此时补写会报 database is locked（实测：线程持 BEGIN IMMEDIATE
        被 TerminateThread 后，补写连续 2 次均失败，每次等满 5 秒 busy_timeout）。
        旧实现先把 _current_private_run_id 清空再写，写失败就永久丢了 id：run 停在
        running，而 recover_private_message_runs 只回收 owner_pid 已死的行，
        _process_alive 对「本进程 pid」恒为 True，于是此后每次启动都报
        「已有私信任务运行中」，用户只能重启程序。
        因此写失败必须保留 id，留到下一次机会（worker 结束 / 下次点开始）再补写。
        """
        run_id = getattr(self, "_current_private_run_id", None)
        if not run_id:
            return True
        try:
            self.database.close_private_message_run(
                run_id, "interrupted", "任务被强制结束后清理；已提交项为结果未知"
            )
        except Exception:  # noqa: BLE001 - 写不进去就保留 id，等下次机会再补
            return False
        self._current_private_run_id = None
        return True

    def prewarm_message_center(self, budget_ms: int = 8000) -> None:
        """在窗口还看不见的时候把 WebEngine 初始化掉，避免首次点开消息聚合时重建窗口。

        实测（Qt 6.6.3）：窗口显示之后再第一次创建 WebEngine 控件，Qt 必须把顶层
        窗口切成 OpenGL 合成，会**销毁并重建原生句柄**——外在表现就是任务栏按钮
        连着闪、窗口像从任务栏「放大」好几次（用户看到的「小窗口闪好几下」）。
        所以顺序必须是「先建视图，再 show 窗口」：窗口第一次显示时已经是 OpenGL
        合成，句柄只创建一次（实测：旧顺序 2 个 HWND，新顺序 1 个）。

        以前用「show + setWindowOpacity(0)」把这步藏起来，实测在打包版上不成立：
        句柄重建时 WS_EX_LAYERED 会丢，窗口以完全不透明状态直接露出来，再叠上
        show/重建触发的系统放大动画，就是「闪好几次」的直接来源。
        """
        page = self.message_center_page
        try:
            usable = page._usable_accounts()
        except Exception:  # noqa: BLE001 - 预热失败不能拦住启动
            return
        if not usable:
            return
        import time as _time

        original = self.stack.currentWidget()
        # 关键：全程不 show 主窗口，只往还不可见的控件树里塞 WebEngine 视图。
        self.stack.setCurrentWidget(page)
        QApplication.processEvents()
        try:
            page._show_account(usable[0].id)
        except Exception:  # noqa: BLE001
            pass
        # 视图是在窗口不可见时建的，没真正合成过：标记一下，等用户第一次
        # 打开消息聚合时让它自己重合成一帧（否则会黑屏）。
        page._needs_first_compose = True
        # 只要「视图已经建出来」就够，页面内容等用户真正点开时再加载。
        deadline = _time.monotonic() + budget_ms / 1000.0
        settle = 0.0
        while _time.monotonic() < deadline:
            QApplication.processEvents()
            if page._views.get(page._current_id) is not None:
                settle += 0.02
                if settle >= 0.35:
                    break
            _time.sleep(0.02)
        QApplication.processEvents()
        if original is not None:
            self.stack.setCurrentWidget(original)
        self.setWindowOpacity(1.0)
        QApplication.processEvents()

    def _message_center_unread(self) -> int:
        """消息聚合的未读合计（读库，页面刷新后由信号推送最新值）。"""
        try:
            return int(self.database.message_center_unread_total())
        except Exception:  # noqa: BLE001 - 读不到就当 0，不影响角标其它项
            return 0

    def _on_message_center_unread(self, total: int) -> None:
        """页面读到新未读时，立刻更新侧栏角标，不用等下次 refresh_accounts。"""
        for button in self.nav_buttons:
            if button.text() != "消息聚合":
                continue
            setter = getattr(button, "set_badge", None)
            if callable(setter):
                setter(int(total or 0), "{} 条未读私信".format(int(total or 0)))
            break

    def _suggest_keywords(self, industry: str) -> List[str]:
        """视频采集页「推荐关键词」：读设置里的 DeepSeek 配置并发起请求。"""
        config = ai_keywords.load_config(self.database)
        return ai_keywords.recommend_keywords(industry, config)

    def _slot_worker(self, slot: str) -> Optional[BrowserTaskThread]:
        """按槽位取对应的浏览器任务线程。"""
        if slot == "auto_reply":
            return self.auto_reply_worker
        if slot == "accounts":
            return self.accounts_worker
        return self.worker

    def _surface_for_slot(self, slot: str) -> Optional[QWidget]:
        if slot == "auto_reply":
            return self._auto_reply_surface
        if slot == "accounts":
            return self._accounts_surface
        return self._active_surface

    def _handler_for_slot(self, slot: str):
        if slot == "auto_reply":
            return self._auto_reply_success_handler
        if slot == "accounts":
            return self._accounts_success_handler
        return self._success_handler

    def _start_worker(
        self,
        task,
        success_handler: Callable[[object], None],
        initial_message: str,
        surface: Optional[QWidget] = None,
        slot: str = "main",
    ) -> bool:
        # 第二道校验：启动时那次登录判断之外，任务真正要跑之前再核一次会话。
        # 只补一处跳转不足以让任务跑起来。打包产物里校验对象缺失一律按未授权处理。
        # 返回 False 表示任务没真正启动：调用方必须回滚自己已经落库的 running 状态，
        # 否则 owner_pid 是本进程的 run 永远回收不了（_process_alive 对同 pid 恒 True）。
        if self._access is None:
            if is_frozen():
                self._show_warning("无法启动任务", "授权校验未就绪，请重新登录后再试。")
                return False
        else:
            allowed, reason = self._access.allow()
            if not allowed:
                self._show_warning("无法启动任务", reason)
                return False
        running_worker = self._slot_worker(slot)
        if running_worker and running_worker.isRunning():
            self._show_warning("任务正在运行", "请先停止或等待当前浏览器操作完成。")
            return False
        return self._launch_worker(task, success_handler, initial_message, surface, slot)

    def _launch_worker(
        self,
        task,
        success_handler: Callable[[object], None],
        initial_message: str,
        surface: Optional[QWidget] = None,
        slot: str = "main",
    ) -> bool:
        running_worker = self._slot_worker(slot)
        if running_worker and running_worker.isRunning():
            self._show_warning("任务正在运行", "请先停止或等待当前浏览器操作完成。")
            return False
        if slot == "auto_reply":
            self._auto_reply_success_handler = success_handler
            self._auto_reply_surface = surface or self.auto_reply_page
            active_surface = self._auto_reply_surface
        elif slot == "accounts":
            self._accounts_success_handler = success_handler
            self._accounts_surface = surface or self.accounts_page
            active_surface = self._accounts_surface
        else:
            self._success_handler = success_handler
            self._active_surface = surface or self.accounts_page
            active_surface = self._active_surface
        worker = BrowserTaskThread(task, self)
        if slot == "auto_reply":
            self.auto_reply_worker = worker
        elif slot == "accounts":
            self.accounts_worker = worker
        else:
            self.worker = worker
        # 信号带上槽位：不同任务同时跑时，进度/结果必须只落到各自的页面。
        worker.progress.connect(lambda message, s=slot: self._on_progress(message, s))
        worker.succeeded.connect(lambda result, s=slot: self._on_success(result, s))
        worker.failed.connect(lambda message, s=slot: self._on_failure(message, s))
        worker.cancelled.connect(lambda message, s=slot: self._on_cancelled(message, s))
        worker.finished.connect(lambda s=slot: self._on_worker_finished(s))
        active_surface.set_busy(True, initial_message)
        dashboard_key = self._dashboard_key_for(active_surface)
        if dashboard_key:
            self.dashboard_page.set_task_running(dashboard_key, True)
            self._focus_dashboard_on_start(dashboard_key)
        if active_surface in (self.video_page, self.comment_page, self.live_page):
            active_surface.begin_collection_logs(initial_message)
        self.statusBar().showMessage(initial_message)
        worker.start()
        return True

    def _on_progress(self, message: str, slot: str = "main") -> None:
        surface = self._surface_for_slot(slot)
        if surface:
            if surface in (self.video_page, self.comment_page, self.live_page):
                if surface is self.video_page:
                    self.video_page.set_operation_message(message)
                surface.append_collection_log(message)
            elif surface is self.private_message_page:
                self.private_message_page.reload_progress(message)
            elif surface in (self.auto_reply_page, self.nurture_page):
                surface.append_collection_log(message)
            else:
                surface.operation_status.setText(message)
                surface.operation_status.setVisible(True)
                if surface is self.accounts_page:
                    surface.update_validation(message)
        self.statusBar().showMessage(message)

    def _on_success(self, result: object, slot: str = "main") -> None:
        handler = self._handler_for_slot(slot)
        surface = self._surface_for_slot(slot)
        try:
            if handler:
                handler(result)
        except Exception as error:
            self._show_warning("保存失败", str(error).splitlines()[0][:300])
        if surface is self.private_message_page:
            self._notify_private_task_finished(result)

    def _on_failure(self, message: str, slot: str = "main") -> None:
        surface = self._surface_for_slot(slot)
        if surface:
            if surface in (self.video_page, self.comment_page, self.live_page):
                if surface is self.video_page:
                    self.video_page.set_operation_message("操作失败")
                surface.append_collection_log("操作失败：{}".format(message))
            elif surface is self.private_message_page:
                self.private_message_page.reload_progress("操作失败：" + message)
                self._task_finished_notice("私信任务中断", message[:150])
            elif surface in (self.auto_reply_page, self.nurture_page):
                surface.append_collection_log("操作失败：" + message)
                surface.set_busy(False)
            else:
                surface.operation_status.setText("操作失败")
                surface.operation_status.setVisible(True)
                if surface is self.accounts_page and surface.validation_running():
                    surface.finish_validation("操作失败", "bad")
        self._show_warning("浏览器操作失败", message)

    def _on_cancelled(self, message: str, slot: str = "main") -> None:
        surface = self._surface_for_slot(slot)
        if surface in (self.video_page, self.comment_page, self.live_page):
            surface.append_collection_log(message or "操作已停止")
        elif surface in (self.auto_reply_page, self.nurture_page):
            surface.append_collection_log(message or "操作已停止")
            surface.set_busy(False)
        elif surface is self.private_message_page:
            # append_task_log 已经是唯一出口，别再调一次会重复写一条。
            self.private_message_page.append_task_log(message or "私信任务已停止")
        elif surface is self.accounts_page:
            # 账号页（登录/校验/验证被取消）：operation_status 给「已取消」反馈，
            # 否则一直停在「等待…」直到 finished 才清空，用户不知道已经停了。
            surface.operation_status.setText(message or "操作已取消")
            surface.operation_status.setVisible(True)
            if surface.validation_running():
                surface.finish_validation(message or "操作已取消", "warn")
        self.statusBar().showMessage(message or "操作已取消", 5000)

    def _notify_private_task_finished(self, result: object) -> None:
        data = result if isinstance(result, dict) else {}
        self._task_finished_notice(
            "私信任务已结束",
            "已发送 {}，失败 {}，结果未知 {}，待人工 {}".format(
                data.get("sent", 0), data.get("failed", 0),
                data.get("unknown", 0), data.get("needs_human", 0),
            ),
        )

    def _task_finished_notice(self, title: str, message: str) -> None:
        """批量任务结束提醒。

        私信任务动辄跑几十分钟，用户不会守在屏幕前。窗口已经在前台时页内
        状态就够看，不再额外打扰；窗口在后台或最小化时才闪任务栏 + 弹托盘气泡。
        """
        if self.isActiveWindow() and not self.isMinimized():
            return
        QApplication.alert(self, 0)
        tray = self._ensure_tray_icon()
        if tray is not None:
            tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 10000)

    def _ensure_tray_icon(self) -> Optional[QSystemTrayIcon]:
        if self._tray_icon is not None and self._tray_icon.isVisible():
            return self._tray_icon
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        # 托盘图标固定用项目 logo：脚本直建窗口时窗口图标可能为空，
        # 而 logo 才是产品识别度来源；拿不到才逐级退回窗口/应用图标。
        asset = Path(__file__).parent / "assets" / "whale.ico"
        icon = QIcon(str(asset)) if asset.exists() else QIcon()
        if icon.isNull():
            icon = QApplication.windowIcon()
        if icon.isNull():
            icon = self.windowIcon()
        if icon.isNull():
            return None
        self._tray_icon = QSystemTrayIcon(icon, self)
        self._tray_icon.setToolTip("AI客信通")
        self._tray_icon.activated.connect(self._restore_from_tray)
        self._install_tray_menu(self._tray_icon)
        self._tray_icon.show()
        return self._tray_icon

    def _install_tray_menu(self, tray: QSystemTrayIcon) -> None:
        """托盘右键菜单：显示主窗口 / 退出程序。

        窗口关掉之后只剩托盘图标，没有这个菜单用户就没法把窗口叫回来，
        也没法真的退出（任务管理器以外没有路）。
        """
        if tray.contextMenu() is not None:
            return
        menu = QMenu(self)
        style_menu(menu)
        show_action = menu.addAction("显示主窗口")
        show_action.triggered.connect(lambda *_: self._restore_from_tray(None))
        menu.addSeparator()
        quit_action = menu.addAction("退出程序")
        quit_action.triggered.connect(lambda *_: self.quit_from_tray())
        tray.setContextMenu(menu)

    def _hide_to_tray(self) -> bool:
        """点关闭 → 收进托盘（程序继续在后台跑），返回是否成功收进去了。"""
        tray = self._ensure_tray_icon()
        if tray is None:
            return False
        # 托盘图标可能来自「任务结束提醒」那条路径，菜单要确认装过（幂等）
        self._install_tray_menu(tray)
        _save_window_state(self)
        self.hide()
        # 收进托盘就冻结内嵌私信页，别在后台空转
        try:
            self.message_center_page.set_backgrounded(True)
        except Exception:  # noqa: BLE001
            pass
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            # 只提示一次：Win11 默认把托盘图标折叠进「^」里，不提示用户会以为程序退出了
            tray.showMessage(
                "AI客信通",
                "程序已缩小到托盘，仍在后台运行。\n右键托盘图标可以显示窗口或退出程序。",
                QSystemTrayIcon.MessageIcon.Information,
                6000,
            )
        return True

    def quit_from_tray(self) -> None:
        """托盘菜单「退出程序」：真正退出的唯一入口，点了就退。

        退不干净的老问题：只调 QApplication.quit() 只结束事件循环，工作线程还在
        网络/浏览器调用里出不来时 Python 进程不退出——托盘图标没了、任务还在后台
        跑。这里改为「通知线程收手 → 给 0.6 秒收尾 → 无论停没停都结束进程」，
        用户点击到进程消失不超过 0.6 秒。被中断的浏览器由下次启动的
        cleanup_orphan_browsers() 清理（与崩溃强制退出走同一条兜底）。
        """
        self._force_quit = True
        workers = (
            (self.worker, "主任务"),
            (self.auto_reply_worker, "自动回复"),
            (self.accounts_worker, "账号操作"),
        )
        running = [name for worker, name in workers if worker and worker.isRunning()]
        if running and not show_confirm_dialog(
            self,
            "任务正在运行",
            "{} 正在运行，退出会立即中断当前任务。仍要退出吗？".format("、".join(running)),
            confirm_text="立即退出",
            cancel_text="取消",
            danger=True,
        ):
            self._force_quit = False
            return

        for worker, _name in workers:
            if worker and worker.isRunning():
                worker.request_stop()

        # 先把窗口和托盘撤掉：用户点完立刻看到程序消失，不用等线程收尾
        # 记位置要在 hide 之前：退出路径不走 _hide_to_tray，不存的话下次启动
        # 又会回到居中（用户挪过的位置白挪）。
        _save_window_state(self)
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.hide()
        QApplication.processEvents()

        # 只留很短一段收尾时间，够线程把浏览器关掉就行，不再逐线程等 5 秒
        deadline = time.monotonic() + 0.6
        for worker, _name in workers:
            if worker and worker.isRunning():
                left = deadline - time.monotonic()
                if left > 0:
                    worker.wait(int(left * 1000))

        # 退出前把还没写库的那批日志刷掉（单例上还有 aboutToQuit 兜底）
        try:
            self.log_persister.stop()
        except Exception:  # noqa: BLE001
            pass
        QApplication.quit()
        # 线程仍未结束就硬退，否则进程会残留（托盘没了、任务还在跑）
        os._exit(0)

    def _restore_from_tray(self, reason) -> None:
        """点托盘图标 / 菜单「显示主窗口」：把窗口还原到前台。

        reason 传 None 表示从菜单点进来的（不区分单击/双击）。
        """
        if reason is not None and reason not in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            return
        if not self.isVisible():
            self.show()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        # 从托盘回来：只有当前就在「消息聚合」才恢复渲染，其它页面继续冻结
        try:
            self.message_center_page.set_backgrounded(
                self.stack.currentWidget() is not self.message_center_page
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_worker_finished(self, slot: str = "main") -> None:
        # worker 已结束：停掉停止看门狗，避免它误把下一个任务当「卡死」。
        # 看门狗只针对主任务，自动回复 / 账号操作结束都不要动它。
        if slot == "main" and getattr(self, "_stop_watchdog", None) is not None:
            self._stop_watchdog.stop()
            self._stop_watchdog = None
        surface = self._surface_for_slot(slot)
        # 槽位引用已被上一次清理清空时不回退到账号页——否则二次清理会把正在跑
        # 校验/登录的账号页误置为空闲（看门狗手动清理 + finished 信号双重触发）。
        if surface is not None:
            status_widget = getattr(surface, "operation_status", None)
            current_message = status_widget.text() if status_widget is not None else ""
            transient_prefixes = ("正在", "等待", "浏览器已打开")
            if current_message.startswith(transient_prefixes):
                current_message = ""
                self.statusBar().showMessage("就绪", 3000)
            surface.set_busy(False, current_message)
        dashboard_key = self._dashboard_key_for(surface) if surface is not None else ""
        if dashboard_key:
            self.dashboard_page.set_task_running(dashboard_key, False)
            # 任务结束就停掉屏幕流（最后一张画面留在界面上）
            stop_screencast(dashboard_key)
        if slot == "auto_reply":
            # 自动回复槽结束：只清理自己的引用，主任务（可能正在并行跑）不受影响。
            if self.auto_reply_worker:
                self.auto_reply_worker.deleteLater()
            self.auto_reply_worker = None
            self._auto_reply_success_handler = None
            self._auto_reply_surface = None
            return
        if slot == "accounts":
            # 校验状态条若还停在进度中（异常路径没走到结束回调），这里收尾，
            # 避免横幅永远卡在“正在校验”。
            if self.accounts_page.validation_running():
                self.accounts_page.finish_validation("校验已结束", "info")
            # 账号操作槽结束：只清理自己的引用，采集/自动回复照常并行。
            if self.accounts_worker:
                self.accounts_worker.deleteLater()
            self.accounts_worker = None
            self._accounts_success_handler = None
            self._accounts_surface = None
            return
        if surface is self.private_message_page:
            self.private_message_page.load_targets(preserve_status=True)
            self.private_message_page.refresh_templates()
            self.private_message_content_page.refresh_templates()
            self.refresh_accounts()
        if self.worker:
            self.worker.deleteLater()
        self.worker = None
        self._private_pause = None
        # worker 已结束，但 runner 的 finally 未必落过终态（线程被强杀 / 中途抛出）。
        # 这里必须补写一次，且不能反手清 id：清掉就再也没机会修，run 会永远停在
        # running。写失败时 id 保留，下次点「开始」还会再补（见 start_private_message_task）。
        self._close_abandoned_run_state()
        self._success_handler = None
        self._active_surface = None
        restart_task_id = self._pending_video_restart
        self._pending_video_restart = None
        if restart_task_id:
            QTimer.singleShot(
                0,
                lambda task_id=restart_task_id: self.start_video_task(
                    task_id,
                    usage_reserved=True,
                    keywords=self.database.list_unfinished_video_keywords(task_id),
                ),
            )
            return
        verification_task_id = self._pending_video_verification
        self._pending_video_verification = None
        if verification_task_id:
            QTimer.singleShot(
                0,
                lambda task_id=verification_task_id: self.start_video_verification(
                    task_id
                ),
            )
            return
        comment_verification_account = self._pending_comment_verification
        self._pending_comment_verification = None
        if comment_verification_account:
            QTimer.singleShot(
                0,
                lambda account_id=comment_verification_account: self.start_verification(
                    account_id, resume_collection=True
                ),
            )
            return

    @staticmethod
    def _require_captured_session(result: object) -> CapturedSession:
        if not isinstance(result, CapturedSession):
            raise TypeError("Unexpected login result")
        return result

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 首次显示前恢复上次窗口位置/大小；没有记录（第一次启动）就居中，
        # 不最大化。放在这里而不是 __init__：设窗口状态会触发 changeEvent，
        # 那时标题栏还没建。
        if not getattr(self, "_window_state_restored", True):
            self._window_state_restored = True
            _restore_window_state(self)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            title_bar = getattr(self, "title_bar", None)
            if title_bar is not None:
                title_bar._sync_maximize_icon()

    def closeEvent(self, event: QCloseEvent) -> None:
        # 点 ✕ / Alt+F4：收进托盘继续跑（养号、采集动辄几十分钟，关掉窗口
        # 不该把任务一起掐死）。真要退出走托盘菜单「退出程序」。
        if not self._force_quit and self._hide_to_tray():
            event.ignore()
            return
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            if not self.worker.wait(5000):
                show_floating_toast(self, "Edge 操作仍在结束，请稍后再次关闭窗口。", "warning")
                event.ignore()
                return
        if self.auto_reply_worker and self.auto_reply_worker.isRunning():
            self.auto_reply_worker.request_stop()
            if not self.auto_reply_worker.wait(5000):
                show_floating_toast(self, "自动回复仍在结束，请稍后再次关闭窗口。", "warning")
                event.ignore()
                return
        if self.accounts_worker and self.accounts_worker.isRunning():
            self.accounts_worker.request_stop()
            if not self.accounts_worker.wait(5000):
                show_floating_toast(self, "账号操作仍在结束，请稍后再次关闭窗口。", "warning")
                event.ignore()
                return
        if self._tray_icon is not None:
            self._tray_icon.hide()
        _save_window_state(self)
        # 释放消息聚合里嵌入的 Chromium 进程，绝不留孤儿
        try:
            self.message_center_page.shutdown()
        except Exception:  # noqa: BLE001 - 收尾失败也要能退出
            pass
        event.accept()

    def _show_information(self, title: str, message: str) -> None:
        show_floating_toast(self, message, "info")

    def _show_warning(self, title: str, message: str) -> None:
        show_floating_toast(self, message, "warning")

    def _confirm_destructive(
        self,
        title: str,
        message: str,
        confirm_text: str = "删除",
    ) -> bool:
        """所有「删除 / 清空 / 不可恢复」操作统一走这里。

        以前一半用 QMessageBox.question（系统弹窗、方角、和界面主题不搭），
        一半用 ConfirmDialog，同一个软件里两套删除弹窗，很掉档次。
        现在统一成无边框圆角的 ConfirmDialog + 危险样式。
        """
        return show_confirm_dialog(
            self,
            title,
            message,
            confirm_text=confirm_text,
            cancel_text="取消",
            danger=True,
        )


