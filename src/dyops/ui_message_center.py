"""消息聚合页：顶部下拉选一个账号，右侧显示它的真实抖音私信页（QtWebEngine）。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from . import message_center_notify as notify
from . import message_center_poll as poll
from . import theme as _theme
from .avatars import AvatarService
from .models import AccountRecord, SessionStatus
from .peer_directory import is_group_conversation_id
from .proxy import parse as parse_proxy
from .message_center_sound import SoundPlayer
from .sensitive_words import strip_zero_width
from .ui_common import show_floating_toast

_SETTING_POLL = "mc_poll_seconds"
_SETTING_SOUND = "mc_sound_enabled"
_SETTING_SOUND_FILE = "mc_sound_file"
_SETTING_WEBHOOK_TYPE = "mc_webhook_type"
_SETTING_FEISHU = "mc_webhook_url_feishu"
_SETTING_DINGTALK = "mc_webhook_url_dingtalk"
_SETTING_DINGTALK_SECRET = "mc_webhook_secret_dingtalk"
_SETTING_BACKGROUND = "mc_background_monitor"
_SETTING_LIMIT = "mc_monitor_limit"
_SETTING_PROXY_MODE = "mc_proxy_mode"
_SETTING_PROXY_CUSTOM = "mc_proxy_custom"
_SETTING_HTTP = "mc_http_monitor"
# 是否把群聊消息也一起监控推送。默认 0：群里消息量大、多数与自己的业务无关，
# 混进推送里会把真正要跟的客户私信淹掉。
_SETTING_MONITOR_GROUP = "mc_monitor_group"
_SETTING_SEEN = "mc_poll_seen"


def row_is_group(row: Dict[str, object]) -> bool:
    """接口返回的会话是不是群聊。

    单聊的 conversation_id 是 ``0:1:<自己uid>:<对方uid>``，participants 恰好
    两个人（自己和对方）；群聊是 19 位纯数字，participants 是全部成员。
    两个判据取「或」：id 形态最直接，成员数是报文改版后的兜底。
    """
    if is_group_conversation_id(row.get("conversation_id")):
        return True
    participants = row.get("participants")
    return isinstance(participants, dict) and len(participants) > 2


def build_network_proxy(raw: str) -> QNetworkProxy:
    """把项目里的代理地址转成 Qt 的 QNetworkProxy（空串=直连）。

    QtWebEngine 只认应用级代理（没有按 profile 设置的 API），所以这个对象会被
    QNetworkProxy.setApplicationProxy 全局生效——也正因如此，跟随账号代理时
    只能同时监听一个账号。
    """
    text = str(raw or "").strip()
    if not text:
        return QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
    parsed = parse_proxy(text)
    if not parsed:
        return QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
    server = str(parsed.get("server") or "")
    scheme, _, hostport = server.partition("://")
    host, _, port_text = hostport.rpartition(":")
    try:
        port = int(port_text)
    except ValueError:
        return QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
    kind = (
        QNetworkProxy.ProxyType.Socks5Proxy
        if scheme.lower().startswith("socks")
        else QNetworkProxy.ProxyType.HttpProxy
    )
    proxy = QNetworkProxy(kind, host, port)
    if parsed.get("username"):
        proxy.setUser(str(parsed.get("username")))
        proxy.setPassword(str(parsed.get("password") or ""))
    return proxy


class _AccountRow(QWidget):
    """左栏账号行：圆形头像（昵称首字）+ 名称 + 未读胶囊。"""

    def __init__(self, name: str, unread: int, avatar_path: str = "",
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(40)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)
        self.avatar = QLabel()
        self.avatar.setObjectName("mcAvatar")
        self.avatar.setFixedSize(26, 26)
        self.avatar.setPixmap(_avatar_pixmap(name, 26, avatar_path))
        layout.addWidget(self.avatar)
        self.name_label = QLabel(name)
        self.name_label.setObjectName("mcAccountName")
        layout.addWidget(self.name_label, 1)
        self.badge = QLabel(str(unread))
        self.badge.setObjectName("mcAccountBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setVisible(unread > 0)
        layout.addWidget(self.badge)
        self.setToolTip("{}（未读 {}）".format(name, unread) if unread else name)

    def set_unread(self, unread: int) -> None:
        self.badge.setText(str(unread))
        self.badge.setVisible(unread > 0)
        name = self.name_label.text()
        self.setToolTip("{}（未读 {}）".format(name, unread) if unread else name)


_AVATAR_COLORS = (
    "#2563eb", "#0f8a5f", "#a9600a", "#7c3aed",
    "#0891b2", "#c0392b", "#4b5563", "#0d7fa8",
)


def _avatar_pixmap(name: str, size: int, avatar_path: str = ""):
    """按昵称生成一个固定配色的人形剪影头像（不用首字，也不请求网络）。"""
    from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPixmap

    if avatar_path:
        cached = QPixmap(avatar_path)
        if not cached.isNull():
            rounded = QPixmap(size, size)
            rounded.fill(Qt.GlobalColor.transparent)
            painter = QPainter(rounded)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            path = QPainterPath()
            path.addEllipse(0, 0, size, size)
            painter.setClipPath(path)
            scaled = cached.scaled(
                size, size,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(0, 0, scaled)
            painter.end()
            return rounded

    index = sum(ord(char) for char in str(name or "")) % len(_AVATAR_COLORS)
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(_AVATAR_COLORS[index])))
    painter.drawEllipse(0, 0, size, size)
    painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
    head = size * 0.30
    painter.drawEllipse((size - head) / 2, size * 0.20, head, head)
    body = QPainterPath()
    body.addRoundedRect(size * 0.20, size * 0.56, size * 0.60, size * 0.44, size * 0.28, size * 0.28)
    painter.drawPath(body)
    painter.end()
    return pixmap


class MessageCenterSettingsDialog(QDialog):
    """提醒设置：轮询间隔、后台监听、代理、声音、Webhook。"""

    def __init__(self, config: Dict[str, object], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("消息聚合 · 提醒设置")
        self.setMinimumWidth(560)
        self._config = dict(config)
        self._player = SoundPlayer()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)
        self.poll_input = QSpinBox()
        self.poll_input.setRange(5, 600)
        self.poll_input.setSuffix(" 秒")
        self.poll_input.setValue(int(self._config.get("poll_seconds") or 20))
        form.addRow("读取未读间隔", self.poll_input)

        self.background_box = QCheckBox("离开本页后仍后台监听其它账号")
        self.background_box.setChecked(bool(self._config.get("background_monitor")))
        form.addRow("后台监听", self.background_box)

        self.http_box = QCheckBox("用私信接口轮询所有账号（低内存，不用开页面）")
        self.http_box.setChecked(bool(self._config.get("http_monitor", True)))
        self.http_box.setToolTip(
            "直接调用网页版私信首屏接口读取会话与最后一条消息，"
            "全部账号共用一条 HTTP 连接，内存几乎不增长；"
            "报文里带发送方，自己发出的消息不会被当成新消息推送。"
        )
        form.addRow("接口轮询", self.http_box)

        self.group_box = QCheckBox("同时监控群聊消息（不勾选＝只推送个人私信）")
        self.group_box.setChecked(bool(self._config.get("monitor_group")))
        self.group_box.setToolTip(
            "群聊按私信接口里的 conversation_id 判断：纯数字是群聊，"
            "0:1:自己uid:对方uid 是单聊。\n"
            "不勾选时群消息不推送、不计入未读；勾选后群消息和个人私信一起推。"
        )
        form.addRow("群聊消息", self.group_box)

        self.limit_input = QSpinBox()
        self.limit_input.setRange(1, 8)
        self.limit_input.setSuffix(" 个账号")
        self.limit_input.setValue(int(self._config.get("monitor_limit") or 4))
        form.addRow("监听账号上限", self.limit_input)

        self.proxy_combo = QComboBox()
        for value, label in (
            ("account", "跟随当前账号"),
            ("none", "不使用代理"),
            ("custom", "指定代理"),
        ):
            self.proxy_combo.addItem(label, value)
        index = self.proxy_combo.findData(str(self._config.get("proxy_mode") or "account"))
        self.proxy_combo.setCurrentIndex(max(0, index))
        self.proxy_combo.currentIndexChanged.connect(self._sync_rows)
        form.addRow("代理", self.proxy_combo)

        self.proxy_input = QLineEdit(str(self._config.get("proxy_custom") or ""))
        self.proxy_input.setPlaceholderText("http://user:pass@host:port 或 socks5://host:port")
        form.addRow("指定代理地址", self.proxy_input)

        self.sound_box = QCheckBox("有新私信时播放提示音")
        self.sound_box.setChecked(bool(self._config.get("sound_enabled")))
        form.addRow("声音提醒", self.sound_box)

        sound_row = QHBoxLayout()
        sound_row.setSpacing(8)
        self.sound_input = QLineEdit(str(self._config.get("sound_file") or ""))
        self.sound_input.setPlaceholderText("留空用系统提示音（建议 .wav）")
        sound_row.addWidget(self.sound_input, 1)
        browse = QPushButton("选择…")
        browse.setObjectName("secondaryButton")
        browse.clicked.connect(self._browse_sound)
        sound_row.addWidget(browse)
        preview = QPushButton("试听")
        preview.setObjectName("secondaryButton")
        preview.clicked.connect(self._preview_sound)
        sound_row.addWidget(preview)
        form.addRow("提示音文件", sound_row)

        self.type_combo = QComboBox()
        for value, label in (("none", "不推送"), ("feishu", "飞书"), ("dingtalk", "钉钉")):
            self.type_combo.addItem(label, value)
        index = self.type_combo.findData(str(self._config.get("webhook_type") or "none"))
        self.type_combo.setCurrentIndex(max(0, index))
        self.type_combo.currentIndexChanged.connect(self._sync_rows)
        form.addRow("推送平台", self.type_combo)

        self.feishu_input = QLineEdit(str(self._config.get("webhook_url_feishu") or ""))
        self.feishu_input.setPlaceholderText("https://open.feishu.cn/open-apis/bot/v2/hook/…")
        form.addRow("飞书地址", self.feishu_input)

        self.dingtalk_input = QLineEdit(str(self._config.get("webhook_url_dingtalk") or ""))
        self.dingtalk_input.setPlaceholderText("https://oapi.dingtalk.com/robot/send?access_token=…")
        form.addRow("钉钉地址", self.dingtalk_input)

        self.secret_input = QLineEdit(str(self._config.get("webhook_secret_dingtalk") or ""))
        self.secret_input.setPlaceholderText("机器人启用加签时填写")
        form.addRow("钉钉加签密钥", self.secret_input)
        layout.addLayout(form)

        tip = QLabel(
            "接口轮询：所有已启用账号由后台直接读私信接口，自己发出的消息不推送；\n"
            "首次运行只建立基线（记住每个会话最后一条消息），之后只推新收到的消息。\n"
            "群聊按接口里的 conversation_id 区分（纯数字＝群聊），不勾选时群消息不推送。\n"
            "浏览器内嵌页的代理是全局的：选「跟随当前账号」时同一时间只能看一个账号的页面，"
            "接口轮询不受这个限制。"
        )
        tip.setObjectName("cardNote")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.test_button = QPushButton("测试推送")
        self.test_button.setObjectName("secondaryButton")
        self.test_button.clicked.connect(self._test)
        buttons.addWidget(self.test_button)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = QPushButton("保存")
        save.setObjectName("primaryButton")
        save.clicked.connect(self.accept)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self._sync_rows()

    def _sync_rows(self) -> None:
        mode = str(self.proxy_combo.currentData() or "account")
        self.proxy_input.setEnabled(mode == "custom")
        # 跟随账号代理时浏览器只能有一个出口，后台监听多账号做不到
        self.background_box.setEnabled(mode != "account")
        self.background_box.setToolTip(
            "「跟随当前账号」代理时无法后台监听多个账号（浏览器代理是全局的）"
            if mode == "account" else ""
        )
        kind = str(self.type_combo.currentData() or "none")
        self.feishu_input.setEnabled(kind == "feishu")
        self.dingtalk_input.setEnabled(kind == "dingtalk")
        self.secret_input.setEnabled(kind == "dingtalk")

    def _browse_sound(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "选择提示音", "", "音频文件 (*.wav *.mp3);;所有文件 (*.*)"
        )
        if path:
            self.sound_input.setText(path)

    def _preview_sound(self) -> None:
        path = self.sound_input.text().strip()
        if not path:
            self._player.play("")
            show_floating_toast(self, "已播放系统提示音", "info")
            return
        if self._player.preview(path):
            show_floating_toast(self, "正在试听所选提示音", "info")
        else:
            show_floating_toast(self, "这个文件放不了（建议 .wav），已播放系统提示音", "warning")

    def _test(self) -> None:
        ok, detail = notify.send_test(self.values())
        show_floating_toast(
            self,
            "测试推送成功" if ok else "测试推送失败：{}".format(detail),
            "success" if ok else "warning",
        )

    def values(self) -> Dict[str, object]:
        return {
            "poll_seconds": int(self.poll_input.value()),
            "background_monitor": bool(self.background_box.isChecked()),
            "http_monitor": bool(self.http_box.isChecked()),
            "monitor_group": bool(self.group_box.isChecked()),
            "monitor_limit": int(self.limit_input.value()),
            "proxy_mode": str(self.proxy_combo.currentData() or "account"),
            "proxy_custom": self.proxy_input.text().strip(),
            "sound_enabled": bool(self.sound_box.isChecked()),
            "sound_file": self.sound_input.text().strip(),
            "webhook_type": str(self.type_combo.currentData() or "none"),
            "webhook_url_feishu": self.feishu_input.text().strip(),
            "webhook_url_dingtalk": self.dingtalk_input.text().strip(),
            "webhook_secret_dingtalk": self.secret_input.text().strip(),
        }


class _PollBridge(QObject):
    """把后台轮询线程的结果搬回界面线程（跨线程只能用信号）。"""

    rows = Signal(str, object)
    error = Signal(str, str)
    cooled = Signal(str, int)


class MessageCenterPage(QWidget):
    """消息聚合：顶部下拉选账号，右侧就是该账号的真实抖音私信页。"""

    unread_changed = Signal(int)
    # 「已见消息」基线的上限：超过就按最后活动时间裁掉最老的
    MAX_SEEN_ENTRIES = 3000
    MAX_SEEN_KEEP = 2000

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._database = None
        self._credentials = None
        self._accounts: List[AccountRecord] = []
        self._views: Dict[str, object] = {}
        # 不在这个页面时冻结内嵌私信页：QtWebEngine 一直渲染抖音页很吃 CPU
        self._backgrounded = False
        self._current_id = ""
        self._chat_profile_root: Optional[Path] = None
        self._config: Dict[str, object] = {}
        self._unread_total = 0
        self._player = SoundPlayer()
        self._proxy_provider = None
        self._applied_proxy = ""
        self._proxy_desc = ""
        self._unread_by_account: Dict[str, int] = {}
        self._avatar_service: Optional[AvatarService] = None
        # 接口轮询：线程 + 信号桥 + 已见消息基线（key 为「账号|会话」，值是消息 id/时间）
        self._poll_thread: Optional[poll.MessagePollThread] = None
        self._poll_bridge: Optional[_PollBridge] = None
        self._poll_accounts: List[Dict[str, object]] = []
        self._retired_threads: List[object] = []
        self._poll_seen: Dict[str, List[object]] = {}
        self._peer_names: Dict[str, str] = {}
        self._last_poll_error: Dict[str, str] = {}
        # 进入冷却的账号：这期间接口不覆盖它，界面那套检测要接回来，否则会漏推
        self._poll_cooled: Dict[str, float] = {}
        # 接口轮询的真实健康度：「线程活着」不等于「在读消息」——代理不支持、
        # 登录态失效、接口改版时会一直报错，这时不能再压着页面检测。
        # 用布尔标记最近一次是成功还是失败，不用时间戳比较（Windows 时钟分辨率
        # 会让连续的成功/失败落在同一 tick，时间戳判断会误判成「仍然健康」）。
        self._poll_healthy: Dict[str, bool] = {}
        self._poll_ready: set = set()
        self._poll_resync: set = set()
        self._poll_started_at = 0.0
        self._poll_unavailable_noted = False
        self._dom_empty_streak: Dict[str, int] = {}
        self._dom_empty_warned: set = set()
        self._shutting_down = False

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("消息聚合")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addSpacing(14)
        current_label = QLabel("当前账号")
        current_label.setObjectName("fieldLabel")
        head.addWidget(current_label)
        self.account_combo = QComboBox()
        self.account_combo.setMinimumWidth(240)
        self.account_combo.currentIndexChanged.connect(self._on_combo_changed)
        head.addWidget(self.account_combo)
        head.addStretch(1)
        self.reload_button = QPushButton("刷新")
        self.reload_button.setObjectName("secondaryButton")
        self.reload_button.setToolTip("重新加载该账号的消息页")
        self.reload_button.clicked.connect(self._reload_current)
        head.addWidget(self.reload_button)
        self.settings_button = QPushButton("提醒设置")
        self.settings_button.setObjectName("secondaryButton")
        self.settings_button.clicked.connect(self._open_settings)
        head.addWidget(self.settings_button)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(10)

        side_card = QFrame()
        side_card.setObjectName("card")
        side_card.setFixedWidth(196)
        side_layout = QVBoxLayout(side_card)
        side_layout.setContentsMargins(8, 8, 8, 8)
        side_layout.setSpacing(6)
        self.account_search = QLineEdit()
        self.account_search.setPlaceholderText("搜索账号")
        self.account_search.setClearButtonEnabled(True)
        self.account_search.textChanged.connect(lambda _text: self._rebuild_account_list())
        side_layout.addWidget(self.account_search)
        self.account_list = QListWidget()
        self.account_list.setObjectName("mcAccounts")
        self.account_list.setFrameShape(QFrame.Shape.NoFrame)
        self.account_list.viewport().setAutoFillBackground(False)
        self.account_list.setStyleSheet("QListWidget{background:transparent;border:none;}")
        self.account_list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.account_list.itemClicked.connect(self._on_account_clicked)
        side_layout.addWidget(self.account_list, 1)
        self.account_count = QLabel("")
        self.account_count.setObjectName("cardNote")
        side_layout.addWidget(self.account_count)
        body.addWidget(side_card, 0)

        self.host = QWidget()
        self.host.setObjectName("mcHost")
        self.host.setMinimumSize(560, 320)
        host_layout = QVBoxLayout(self.host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        self.view_stack = QStackedWidget()
        host_layout.addWidget(self.view_stack, 1)
        # 遮罩：切换账号/首次加载时盖住还没画出内容的白底，加载完再隐藏
        self.overlay = QLabel("")
        self.overlay.setObjectName("mcOverlay")
        self.overlay.setParent(self.host)
        self.overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overlay.hide()
        body.addWidget(self.host, 1)
        root.addLayout(body, 1)

        self.footer_label = QLabel("")
        self.footer_label.setObjectName("cardNote")
        root.addWidget(self.footer_label)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_once)
        # 接口轮询起不来（凭据解密失败等）时定期重试：只在设置页/刷新账号时试一次，
        # 失败后就永远不推了，用户只会觉得「有消息但不推送」。
        self._poll_retry_timer = QTimer(self)
        self._poll_retry_timer.setSingleShot(True)
        self._poll_retry_timer.timeout.connect(self._sync_http_monitor)

    # ------------------------------------------------------------------ 依赖
    def set_database(self, database) -> None:  # noqa: ANN001
        self._database = database
        try:
            self._chat_profile_root = Path(database.path).parent / "chat-profiles"
        except Exception:  # noqa: BLE001
            self._chat_profile_root = None
        self._config = self._load_config()
        self.refresh_accounts()

    def set_credentials(self, credentials) -> None:  # noqa: ANN001
        self._credentials = credentials
        self._sync_http_monitor()

    def set_avatar_service(self, service) -> None:  # noqa: ANN001
        self._avatar_service = service
        if service is not None:
            service.ready.connect(lambda _account_id: self._rebuild_account_list())

    def set_proxy_provider(self, provider) -> None:  # noqa: ANN001
        self._proxy_provider = provider

    # -------------------------------------------------------------- 接口轮询
    def _http_accounts_snapshot(self) -> List[Dict[str, object]]:
        """在主线程里解密一次 cookie；后台线程只读这份内存快照，不碰数据库。"""
        snapshot: List[Dict[str, object]] = []
        if self._credentials is None:
            return snapshot
        for account in self._usable_accounts():
            try:
                state = self._credentials.decrypt_json(account.encrypted_storage_state)
            except Exception:  # noqa: BLE001 - 单个账号解不开就跳过
                continue
            snapshot.append(
                {
                    "id": str(account.id),
                    "uid": str(account.uid or ""),
                    "storage_state": state,
                    "proxy": self._proxy_for_account(str(account.id)),
                }
            )
        return snapshot

    def _load_seen(self) -> None:
        if self._database is None:
            return
        try:
            raw = self._database.get_setting(_SETTING_SEEN, "") or ""
        except Exception:  # noqa: BLE001
            raw = ""
        if not raw:
            return
        try:
            data = json.loads(raw)
        except ValueError:
            return
        if isinstance(data, dict):
            self._poll_seen = {
                str(key): list(value) for key, value in data.items() if isinstance(value, (list, tuple))
            }

    def _save_seen(self) -> None:
        if self._database is None:
            return
        # 会话只增不减：不设上限的话，跑上几个月基线会涨到几千条，每轮都整份写库。
        # 只留最近活跃的 3000 条，被清掉的老会话下次出现时按「首次」重建基线，不影响推送。
        if len(self._poll_seen) > self.MAX_SEEN_ENTRIES:
            keep = sorted(
                self._poll_seen.items(),
                key=lambda item: int(item[1][1] if len(item[1]) > 1 else 0),
                reverse=True,
            )[: self.MAX_SEEN_KEEP]
            self._poll_seen = dict(keep)
        try:
            self._database.set_setting(
                _SETTING_SEEN,
                json.dumps(self._poll_seen, ensure_ascii=False, separators=(",", ":")),
            )
        except Exception:  # noqa: BLE001 - 记不住基线只影响重启后的去重
            pass

    def _sync_http_monitor(self) -> None:
        if self._shutting_down:
            return
        wanted = bool(self._config.get("http_monitor", True))
        accounts = self._http_accounts_snapshot() if wanted else []
        if not accounts:
            self._stop_http_monitor()
            self._poll_accounts = []
            # 有可用账号却拿不到 cookie（凭据读不出来）＝接口轮询根本没跑。
            # 不提示也不重试的话，推送就永久静默失效了。
            if wanted and self._usable_accounts():
                if not self._poll_unavailable_noted:
                    self._poll_unavailable_noted = True
                    self._append_footer(
                        "接口轮询未启动：读取不到账号登录凭据，请检查授权或重新登录"
                    )
                if not self._poll_retry_timer.isActive():
                    self._poll_retry_timer.start(30000)
            return
        self._poll_unavailable_noted = False
        self._poll_retry_timer.stop()
        self._poll_accounts = accounts
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        # 上一轮改设置留下的线程可能还在收尾：等它退干净再起新的，避免两个线程同时请求
        for old in list(self._retired_threads):
            if old.is_alive():
                QTimer.singleShot(1500, self._sync_http_monitor)
                return
            self._retired_threads.remove(old)
        self._load_seen()
        bridge = _PollBridge(self)
        bridge.rows.connect(self._on_poll_rows)
        bridge.error.connect(self._on_poll_error)
        bridge.cooled.connect(self._on_poll_cooled)
        thread = poll.MessagePollThread(
            lambda: self._poll_accounts,
            bridge.rows.emit,
            bridge.error.emit,
            interval_seconds=int(self._config.get("poll_seconds") or 20),
            on_cooled=bridge.cooled.emit,
        )
        self._poll_bridge = bridge
        self._poll_thread = thread
        self._poll_started_at = time.monotonic()
        thread.start()

    def _stop_http_monitor(self) -> None:
        thread = self._poll_thread
        self._poll_thread = None
        if thread is not None:
            thread.request_stop()
            self._retired_threads.append(thread)

    def _http_monitor_running(self) -> bool:
        thread = self._poll_thread
        return thread is not None and thread.is_alive()

    def _peer_name(self, row: Dict[str, object]) -> str:
        # 群聊没有「对方 uid」（conversation_id 是纯数字），不特殊处理的话所有群
        # 都会显示成「客户」，推送里根本分不出是哪个群。用 id 尾号做区分。
        if row_is_group(row):
            conversation_id = str(row.get("conversation_id") or "")
            return "群聊·{}".format(conversation_id[-4:]) if conversation_id else "群聊"
        uid = str(row.get("peer_uid") or "")
        sec_uid = str(row.get("peer_sec_uid") or "")
        cache_key = uid or sec_uid
        if not cache_key:
            return "客户"
        cached = self._peer_names.get(cache_key)
        if cached:
            return cached
        name = self._lookup_peer_name(uid, sec_uid)
        if not name:
            name = "客户{}".format(uid[-6:]) if uid else "客户"
        self._peer_names[cache_key] = name
        return name

    def _lookup_peer_name(self, uid: str, sec_uid: str) -> str:
        """用本机已采集的数据补昵称（视频/评论/直播观众），查不到返回空。"""
        if self._database is None:
            return ""
        queries = []
        if uid:
            queries.append(("accounts", "uid", uid))
            queries.append(("videos", "uid", uid))
            queries.append(("comments", "uid", uid))
            queries.append(("live_messages", "user_id", uid))
        if sec_uid:
            queries.append(("videos", "sec_uid", sec_uid))
            queries.append(("comments", "sec_uid", sec_uid))
            queries.append(("live_messages", "sec_uid", sec_uid))
        try:
            with self._database.connect() as conn:
                for table, column, value in queries:
                    row = conn.execute(
                        "SELECT nickname FROM {} WHERE {} = ? AND nickname <> '' LIMIT 1".format(table, column),
                        (value,),
                    ).fetchone()
                    if row and row[0]:
                        return str(row[0])
        except Exception:  # noqa: BLE001 - 补昵称失败不该影响推送
            return ""
        return ""

    @staticmethod
    def _kind_label(kind: object) -> str:
        return {
            "image": "（图片）",
            "video": "（视频/卡片）",
            "emoji": "（表情）",
            "card": "（卡片消息）",
        }.get(str(kind or ""), "（非文本消息）")

    def _on_poll_rows(self, account_id: str, rows: object) -> None:
        if not isinstance(rows, list):
            return
        # 这一轮读成功了：清掉上次的报错记录，下次再出同类错误时还能提示一次
        self._last_poll_error.pop(account_id, None)
        self._poll_cooled.pop(account_id, None)
        self._poll_healthy[str(account_id)] = True
        # 启动后（或接口报错恢复后）的第一轮只建基线：否则会把历史会话全推一遍。
        # 但「新会话」必须在之后真正推送，那是客户第一次私信，最该提醒的一条。
        first_round = account_id not in self._poll_ready or account_id in self._poll_resync
        self._poll_ready.add(account_id)
        self._poll_resync.discard(account_id)
        changed: List[Dict[str, object]] = []
        dirty = False
        monitor_group = bool(self._config.get("monitor_group"))
        ordered = sorted(rows, key=lambda row: -int(row.get("last_at") or 0))
        for row in ordered:
            conversation_id = str(row.get("conversation_id") or "")
            if not conversation_id:
                continue
            key = "{}|{}".format(account_id, conversation_id)
            current = [str(row.get("last_message_id") or ""), int(row.get("last_at") or 0)]
            previous = self._poll_seen.get(key)
            if not monitor_group and row_is_group(row):
                # 不监控群聊：只维护基线，不推送、不计入未读。
                # 基线必须照常写——否则用户以后勾上「监控群聊」，历史群消息会
                # 被当成新消息一次性全推一遍。
                if previous != current:
                    self._poll_seen[key] = current
                    dirty = True
                continue
            if previous is None:
                self._poll_seen[key] = current
                dirty = True
                if first_round or not row.get("last_inbound"):
                    continue
                # 新出现的会话 + 最后一条是客户发的 = 新客户来私信，要推。
                text = str(row.get("last_text") or "").strip() or self._kind_label(row.get("last_kind"))
                changed.append({"name": self._peer_name(row), "snippet": text, "unread": 1})
                continue
            if current == previous:
                continue
            self._poll_seen[key] = current
            dirty = True
            if not row.get("last_inbound"):
                continue  # 自己发出的消息：只更新基线，不推送
            if current[1] < int(previous[1] or 0):
                continue  # 更旧的会话（乱序返回）不推
            text = str(row.get("last_text") or "").strip() or self._kind_label(row.get("last_kind"))
            changed.append({"name": self._peer_name(row), "snippet": text, "unread": 1})
        if dirty:
            self._save_seen()
        if changed:
            self._notify(account_id, changed, from_poll=True)

    def _on_poll_error(self, account_id: str, message: str) -> None:
        if account_id:
            account_id = str(account_id)
            self._poll_healthy[account_id] = False
            # 下一轮成功时按「重建基线」处理：报错期间漏掉的消息由页面检测负责推，
            # 恢复后不要再把同一批消息推第二遍。
            self._poll_resync.add(account_id)
        text = "接口轮询 {}：{}".format(self._name_of(account_id) if account_id else "全部账号", message)
        if self._last_poll_error.get(account_id) == text:
            return
        self._last_poll_error[account_id] = text
        self._append_footer(text)

    def _on_poll_cooled(self, account_id: str, seconds: int) -> None:
        """该账号被接口轮询暂停：这期间页面检测必须接回来，否则消息会漏推。"""
        until = time.monotonic() + max(1, int(seconds or 0))
        self._poll_cooled[str(account_id)] = until
        self._append_footer(
            "{} 接口轮询暂停 {} 分钟，期间改由页面检测（不漏推）".format(
                self._name_of(str(account_id)), max(1, int(seconds or 0)) // 60
            )
        )

    def _poll_cooled_now(self, account_id: str) -> bool:
        return time.monotonic() < self._poll_cooled.get(str(account_id), 0.0)

    def _http_covers_account(self, account_id: str) -> bool:
        """接口轮询这一轮是否真的在覆盖这个账号。

        线程活着不等于在读消息：代理不支持、登录态失效、接口改版时它会一直报错。
        以前只看线程是否存活就压掉页面检测，等于接口一坏、全局推送就完全静默。
        """
        account_id = str(account_id)
        thread = self._poll_thread
        if thread is None or not thread.is_alive():
            return False
        if self._poll_cooled_now(account_id):
            return False
        last_ok = self._poll_healthy.get(account_id)
        if last_ok is None:
            # 还没有任何一轮结果：启动初期给接口一个窗口，避免和页面检测重复推；
            # 窗口过后仍没成功，说明这条链有问题，页面检测必须接回来。
            return (time.monotonic() - self._poll_started_at) < 120.0
        return last_ok

    # ------------------------------------------------------------------ 账号
    def _usable_accounts(self) -> List[AccountRecord]:
        return [
            account for account in self._accounts
            if account.enabled and str(account.session_status) == SessionStatus.VALID.value
        ]

    def set_backgrounded(self, backgrounded: bool) -> None:
        """离开消息聚合页就冻结所有内嵌私信页，省 CPU；回来再激活。"""
        backgrounded = bool(backgrounded)
        if backgrounded == self._backgrounded:
            return
        self._backgrounded = backgrounded
        for view in list(self._views.values()):
            setter = getattr(view, "set_backgrounded", None)
            if callable(setter):
                try:
                    setter(backgrounded)
                except Exception:  # noqa: BLE001 - 单个页面出错不影响其它账号
                    pass

    def refresh_accounts(self) -> None:
        if self._database is None:
            return
        try:
            self._accounts = list(self._database.list_accounts())
        except Exception:  # noqa: BLE001
            self._accounts = []
        self._fill_combo()
        self._emit_unread()
        self._sync_http_monitor()

    def _fill_combo(self) -> None:
        try:
            self._unread_by_account = (
                self._database.message_center_unread_by_account()
                if self._database is not None else {}
            )
        except Exception:  # noqa: BLE001
            self._unread_by_account = {}
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for account in self._usable_accounts():
            self.account_combo.addItem(
                self._combo_text(account), account.id
            )
        if self._current_id:
            index = self.account_combo.findData(self._current_id)
            if index >= 0:
                self.account_combo.setCurrentIndex(index)
        self.account_combo.blockSignals(False)
        self._rebuild_account_list()
        if not self.account_combo.count():
            self._show_overlay("没有可用账号，先去账号管理登录")

    def _combo_text(self, account: AccountRecord) -> str:
        name = account.display_name or account.nickname or account.id[:8]
        unread = int(self._unread_by_account.get(account.id, 0))
        return "{}　未读 {}".format(name, unread) if unread else name

    def _rebuild_account_list(self) -> None:
        """按搜索词过滤后重建左栏（头像/名称/未读）。"""
        keyword = self.account_search.text().strip().lower() if hasattr(self, "account_search") else ""
        current = self._current_id
        self.account_list.blockSignals(True)
        self.account_list.clear()
        shown = 0
        for account in self._usable_accounts():
            name = account.display_name or account.nickname or account.id[:8]
            if keyword and keyword not in name.lower() and keyword not in str(account.id).lower():
                continue
            shown += 1
            avatar_path = self._avatar_path(account.id)
            if not avatar_path and self._avatar_service is not None:
                self._avatar_service.request(account)
            widget = _AccountRow(
                name, int(self._unread_by_account.get(account.id, 0)), avatar_path
            )
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            item = QListWidgetItem(self.account_list)
            item.setData(Qt.ItemDataRole.UserRole, account.id)
            item.setSizeHint(QSize(180, 42))
            self.account_list.addItem(item)
            self.account_list.setItemWidget(item, widget)
            if account.id == current:
                self.account_list.setCurrentItem(item)
        self.account_list.blockSignals(False)
        total = len(self._usable_accounts())
        self.account_count.setText(
            "共 {} 个账号".format(total) if not keyword
            else "匹配 {} / 共 {} 个".format(shown, total)
        )

    def _avatar_path(self, account_id: str) -> str:
        service = self._avatar_service
        return service.cached(account_id) if service is not None else ""

    def _ensure_avatar(self, account_id: str) -> None:
        """没有本地头像就后台抓一次（不阻塞界面；抓完 AvatarService 发 ready）。"""
        service = self._avatar_service
        if service is None or service.cached(account_id):
            return
        account = next((item for item in self._accounts if item.id == account_id), None)
        if account is not None:
            service.request(account)

    def _on_account_clicked(self, item: QListWidgetItem) -> None:
        account_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if account_id and account_id != self._current_id:
            self._show_account(account_id)

    def _select_row(self, account_id: str) -> None:
        for row in range(self.account_list.count()):
            item = self.account_list.item(row)
            if item and str(item.data(Qt.ItemDataRole.UserRole) or "") == account_id:
                self.account_list.blockSignals(True)
                self.account_list.setCurrentRow(row)
                self.account_list.blockSignals(False)
                return

    def _refresh_combo_texts(self) -> None:
        try:
            self._unread_by_account = self._database.message_center_unread_by_account()
        except Exception:  # noqa: BLE001
            return
        for index, account in enumerate(self._usable_accounts()):
            if index < self.account_combo.count():
                self.account_combo.blockSignals(True)
                self.account_combo.setItemText(index, self._combo_text(account))
                self.account_combo.blockSignals(False)
        for row in range(self.account_list.count()):
            item = self.account_list.item(row)
            widget = self.account_list.itemWidget(item) if item else None
            if isinstance(widget, _AccountRow) and item is not None:
                account_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
                widget.set_unread(int(self._unread_by_account.get(account_id, 0)))

    # ------------------------------------------------------------------ 页面
    def _on_combo_changed(self, index: int) -> None:
        account_id = str(self.account_combo.itemData(index) or "")
        if account_id and account_id != self._current_id:
            self._show_account(account_id)

    def _show_account(self, account_id: str) -> None:
        proxy_desc, proxy_changed = self._apply_proxy(account_id)
        self._current_id = account_id
        # 先建视图并切到前台，再开始加载：QWebEngineView 在隐藏状态下创建时
        # 拿不到可用表面，加载完也可能一片黑（实测第二账号切换后黑屏）。
        view, created = self._ensure_view(account_id, load=False)
        if view is None:
            return
        self.view_stack.setCurrentWidget(view)
        view.show()
        if created or proxy_changed:
            self._show_overlay("正在打开：{}".format(self._name_of(account_id)))
            if created:
                view.open_chat()
            else:
                # 代理是进程级设置：已加载过的页面必须重载才会走新出口
                view.refresh()
        else:
            # 已经加载过的页面（例如启动预热时载入过）：不会再有 loadFinished，
            # 必须主动撤掉遮罩，否则会一直停在「正在打开」。
            self._hide_overlay()
            # 预热是在「窗口透明」时创建的，合成表面没被真正绘制过，
            # 直接显示会是一片黑（实测）；隐藏再显示可以强制它重新合成一帧。
            view.hide()
            view.show()
            view.update()
        self._select_row(account_id)
        self._sync_monitors()
        self._start_polling()
        self._update_footer()

    def _ensure_view(self, account_id: str, load: bool = True) -> tuple:
        """返回 (视图, 是否新建)。load=False 时不立刻加载，交给调用方先显示。"""
        view = self._views.get(account_id)
        if view is not None:
            return view, False
        if self._chat_profile_root is None:
            self._show_overlay("找不到缓存目录，无法打开消息页")
            return None, False
        # 延迟导入：QtWebEngine 一旦 import 就会初始化内核，其它页面用不到它
        from .chat_embed import ChatEmbedView

        view = ChatEmbedView(
            self._chat_profile_root / account_id,
            cookie_provider=lambda account_id=account_id: self._cookies_of(account_id),
            parent=self.view_stack,
        )
        # 页面首帧之前用主题底色打底，避免切换账号时闪一下白
        try:
            view.page().setBackgroundColor(QColor(_theme.color("bg")))
        except Exception:  # noqa: BLE001
            pass
        view.load_finished_hook = (
            lambda ok, account_id=account_id: self._on_loaded(ok, account_id)
        )
        self.view_stack.addWidget(view)
        self._views[account_id] = view
        if load:
            view.open_chat()
        return view, True

    def _cookies_of(self, account_id: str) -> List[Dict[str, object]]:
        if self._database is None or self._credentials is None:
            return []
        account = next((item for item in self._accounts if item.id == account_id), None)
        if account is None:
            try:
                account = self._database.get_account(account_id)
            except Exception:  # noqa: BLE001
                account = None
        if account is None:
            return []
        try:
            state = self._credentials.decrypt_json(account.encrypted_storage_state) or {}
        except Exception:  # noqa: BLE001
            return []
        return list(state.get("cookies") or [])

    def _on_loaded(self, ok: bool, account_id: str) -> None:
        if account_id != self._current_id:
            return
        if ok:
            self._ensure_avatar(account_id)
            self._hide_overlay()
            self._append_footer("已打开：{}".format(self._name_of(account_id)))
            self._poll_once()
        else:
            self._show_overlay("消息页加载失败，点「刷新」重试")

    def _reload_current(self) -> None:
        view = self._views.get(self._current_id)
        if view is None:
            return
        self._show_overlay("正在刷新：{}".format(self._name_of(self._current_id)))
        view.refresh()

    # ------------------------------------------------------------------ 遮罩
    def _show_overlay(self, text: str) -> None:
        self.overlay.setStyleSheet(
            "background: {}; color: {}; font-size: 12.5px;".format(
                _theme.color("bg"), _theme.color("muted")
            )
        )
        self.overlay.setText(str(text or ""))
        self.overlay.resize(self.host.size())
        self.overlay.show()
        self.overlay.raise_()

    def _hide_overlay(self) -> None:
        self.overlay.hide()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt
        super().resizeEvent(event)
        if self.overlay.isVisible():
            self.overlay.resize(self.host.size())

    # ------------------------------------------------------------------ 监听
    def _monitor_targets(self) -> List[str]:
        targets: List[str] = []
        if self._current_id:
            targets.append(self._current_id)
        if str(self._config.get("proxy_mode") or "account") == "account":
            # 代理是全局的：同时监听多个账号只会共用一个出口，
            # 所以「跟随账号代理」模式下只监听当前账号，保证 IP 与该账号一致。
            return targets
        if not self._config.get("background_monitor"):
            return targets
        limit = max(1, int(self._config.get("monitor_limit") or 4))
        for account in self._usable_accounts():
            if len(targets) >= limit:
                break
            if account.id in targets:
                continue
            targets.append(account.id)
        return targets

    def _sync_monitors(self) -> None:
        targets = set(self._monitor_targets())
        for account_id in list(self._views.keys()):
            if account_id in targets or account_id == self._current_id:
                continue
            view = self._views.pop(account_id)
            self.view_stack.removeWidget(view)
            view.deleteLater()
        for account_id in targets:
            self._ensure_view(account_id)

        self._update_footer()

    def _start_polling(self) -> None:
        interval = int(self._config.get("poll_seconds") or 20)
        self._poll_timer.start(max(5, interval) * 1000)

    def _poll_once(self) -> None:
        for account_id in list(self._monitor_targets()):
            view = self._views.get(account_id)
            if view is None:
                continue
            view.read_conversations(
                lambda rows, account_id=account_id: self._on_conversations(account_id, rows)
            )

    def _on_conversations(self, account_id: str, rows: List[Dict[str, object]]) -> None:
        if self._database is None:
            return
        if not rows:
            self._note_dom_empty(account_id)
            return
        self._dom_empty_streak.pop(account_id, None)
        self._dom_empty_warned.discard(account_id)
        prepared = [
            {
                "peer_key": str(row.get("name") or ""),
                "name": str(row.get("name") or ""),
                "snippet": str(row.get("snippet") or ""),
                "unread": int(row.get("unread") or 0),
            }
            for row in rows
            if str(row.get("name") or "").strip()
        ]
        try:
            previous = self._database.load_message_center_state(account_id)
        except Exception:  # noqa: BLE001
            previous = {}
        baseline = not previous
        # 我方刚发出去的文案：私信任务发出后会话摘要会变成它，不认出来就会推自己。
        own_texts = self._recent_own_texts(account_id)
        changed: List[Dict[str, object]] = []
        for row in prepared:
            old = previous.get(str(row["peer_key"]))
            unread = int(row["unread"])
            if old is None:
                # 会话第一次出现不等于「收到私信」：我方发起的新会话也是第一次出现，
                # 且未读为 0。只有带回未读角标的才算候选新消息。
                if unread <= 0:
                    continue
            elif unread <= int(old.get("unread") or 0):
                continue
            if self._looks_like_own_text(str(row["snippet"]), own_texts):
                continue
            changed.append(row)
        try:
            self._database.save_message_center_state(account_id, prepared)
        except Exception:  # noqa: BLE001
            pass
        self._emit_unread()
        self._refresh_combo_texts()
        if account_id == self._current_id:
            total = sum(int(row["unread"]) for row in prepared)
            self._append_footer(
                "{} · 未读 {} · 会话 {}".format(self._name_of(account_id), total, len(prepared))
            )
        if baseline:
            return
        if changed:
            self._notify(account_id, changed)

    def _note_dom_empty(self, account_id: str) -> None:
        """页面连续读不到会话列表时提示一次：未读状态全靠它刷新，读不到就永远不掉。"""
        streak = self._dom_empty_streak.get(account_id, 0) + 1
        self._dom_empty_streak[account_id] = streak
        if streak < 3 or account_id in self._dom_empty_warned:
            return
        self._dom_empty_warned.add(account_id)
        self._append_footer(
            "{}：连续 {} 次读不到会话列表，未读角标可能不刷新（页面可能改版或登录失效）".format(
                self._name_of(account_id), streak
            )
        )

    def _recent_own_texts(self, account_id: str) -> List[str]:
        """最近该账号已确认发出的私信正文；读失败按空处理，不影响推送主流程。"""
        if self._database is None:
            return []
        try:
            return list(self._database.recent_sent_message_texts(account_id))
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _looks_like_own_text(snippet: str, own_texts: List[str]) -> bool:
        """摘要是不是我们自己刚发出去的话。

        列表摘要通常带「刚刚/时间」前缀，所以用包含判断；短于 8 字的文案不参与
        比对，避免把客户回的同一句「在吗」误判成自己发的而漏推。
        """
        cleaned = strip_zero_width(snippet or "").strip()
        if not cleaned:
            return False
        for text in own_texts:
            candidate = strip_zero_width(text or "").strip()
            if len(candidate) >= 8 and candidate in cleaned:
                return True
        return False

    def _notify(self, account_id: str, changed: List[Dict[str, object]], from_poll: bool = False) -> None:
        if (
            not from_poll
            and self._http_covers_account(account_id)
        ):
            # 接口轮询确实在这个账号上正常工作时，推送统一由它发（它知道消息是
            # 收到的还是自己发的），内嵌页这套按未读数判断的逻辑只负责刷新界面，
            # 避免同一条推两次。接口报错/限流/掉登录时页面检测必须接回来。
            return
        account_name = self._name_of(account_id)
        # 飞书/钉钉的手机通知只显示第一行：把第一会话的真实内容放到首行，
        # 后面的会话作为明细。以前首行固定是「收到新私信（N 个会话）」，
        # 通知栏里看不到客户到底说了什么。
        first = changed[0]
        title = "{} · {}：{}".format(
            account_name, first["name"], first["snippet"] or "（图片/表情等非文本消息）"
        )
        lines = [
            "· {}：{}".format(row["name"], row["snippet"] or "（图片/表情等非文本消息）")
            for row in changed[1:10]
        ]
        # 多会话时先给个总数，再列明细；超过 10 条只列 9 条 + 剩余数量。
        if len(changed) > 1:
            lines.insert(0, "共 {} 个会话有新消息".format(len(changed)))
        if len(changed) > 10:
            lines.append("…另有 {} 个会话有变化".format(len(changed) - 10))
        if self._config.get("sound_enabled"):
            self._player.play(str(self._config.get("sound_file") or ""))
        if str(self._config.get("webhook_type") or "none") != "none":
            ok, detail = notify.send_message(self._config, title, lines)
            self._append_footer("推送{}：{}".format("成功" if ok else "失败", detail[:60]))
        else:
            self._append_footer("{} 收到新私信（{} 个会话）".format(account_name, len(changed)))

    def _emit_unread(self) -> None:
        total = 0
        if self._database is not None:
            try:
                total = int(self._database.message_center_unread_total())
            except Exception:  # noqa: BLE001
                total = 0
        if total != self._unread_total:
            self._unread_total = total
            self.unread_changed.emit(total)
        self._update_footer()

    # ------------------------------------------------------------------ 代理
    def _proxy_for_account(self, account_id: str) -> str:
        mode = str(self._config.get("proxy_mode") or "account")
        if mode == "none":
            return ""
        if mode == "custom":
            return str(self._config.get("proxy_custom") or "")
        if self._proxy_provider is None:
            return ""
        try:
            return str(self._proxy_provider(account_id) or "").strip()
        except Exception:  # noqa: BLE001 - 取代理失败按直连处理
            return ""

    def _apply_proxy(self, account_id: str) -> tuple:
        raw = self._proxy_for_account(account_id)
        proxy = build_network_proxy(raw)
        try:
            QNetworkProxy.setApplicationProxy(proxy)
        except Exception:  # noqa: BLE001
            return "代理设置失败", False
        changed = raw != self._applied_proxy
        self._applied_proxy = raw
        if not raw:
            desc = "代理：直连"
        elif proxy.type() == QNetworkProxy.ProxyType.NoProxy:
            desc = "代理地址无效，已按直连打开"
        else:
            desc = "代理：{}".format(raw)
        self._proxy_desc = desc
        return desc, changed

    def shutdown(self) -> None:
        self._shutting_down = True
        self._poll_timer.stop()
        self._poll_retry_timer.stop()
        self._stop_http_monitor()
        self._retired_threads.clear()
        for view in list(self._views.values()):
            view.deleteLater()
        self._views.clear()
        self._current_id = ""

    # ------------------------------------------------------------------ 设置
    def _load_config(self) -> Dict[str, object]:
        def get(key: str, default: str) -> str:
            try:
                return str(self._database.get_setting(key, default) or default)
            except Exception:  # noqa: BLE001
                return default

        return {
            "poll_seconds": int(get(_SETTING_POLL, "20") or 20),
            "background_monitor": get(_SETTING_BACKGROUND, "1") == "1",
            "http_monitor": get(_SETTING_HTTP, "1") == "1",
            "monitor_group": get(_SETTING_MONITOR_GROUP, "0") == "1",
            "monitor_limit": int(get(_SETTING_LIMIT, "4") or 4),
            "proxy_mode": get(_SETTING_PROXY_MODE, "account"),
            "proxy_custom": get(_SETTING_PROXY_CUSTOM, ""),
            "sound_enabled": get(_SETTING_SOUND, "1") == "1",
            "sound_file": get(_SETTING_SOUND_FILE, ""),
            "webhook_type": get(_SETTING_WEBHOOK_TYPE, "none"),
            "webhook_url_feishu": get(_SETTING_FEISHU, ""),
            "webhook_url_dingtalk": get(_SETTING_DINGTALK, ""),
            "webhook_secret_dingtalk": get(_SETTING_DINGTALK_SECRET, ""),
        }

    def _open_settings(self) -> None:
        if self._database is None:
            return
        dialog = MessageCenterSettingsDialog(self._config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        for key, name in (
            (_SETTING_POLL, "poll_seconds"),
            (_SETTING_BACKGROUND, "background_monitor"),
            (_SETTING_HTTP, "http_monitor"),
            (_SETTING_MONITOR_GROUP, "monitor_group"),
            (_SETTING_LIMIT, "monitor_limit"),
            (_SETTING_PROXY_MODE, "proxy_mode"),
            (_SETTING_PROXY_CUSTOM, "proxy_custom"),
            (_SETTING_SOUND, "sound_enabled"),
            (_SETTING_SOUND_FILE, "sound_file"),
            (_SETTING_WEBHOOK_TYPE, "webhook_type"),
            (_SETTING_FEISHU, "webhook_url_feishu"),
            (_SETTING_DINGTALK, "webhook_url_dingtalk"),
            (_SETTING_DINGTALK_SECRET, "webhook_secret_dingtalk"),
        ):
            value = values.get(name)
            text = ("1" if value else "0") if isinstance(value, bool) else str(value)
            try:
                self._database.set_setting(key, text)
            except Exception:  # noqa: BLE001
                pass
        self._config = self._load_config()
        if self._current_id:
            proxy_desc, proxy_changed = self._apply_proxy(self._current_id)
            view = self._views.get(self._current_id)
            if proxy_changed and view is not None:
                view.refresh()
            self._update_footer()
        self._sync_monitors()
        # 开关或间隔变了要重开：旧线程按旧间隔跑着就停掉，下一轮按新配置起
        self._stop_http_monitor()
        self._sync_http_monitor()
        if self._current_id:
            self._start_polling()
        show_floating_toast(self, "提醒设置已保存", "success")

    # ------------------------------------------------------------------ 文案
    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        self._fill_combo()
        usable = self._usable_accounts()
        if not self._current_id:
            if usable:
                self._show_account(usable[0].id)
        elif getattr(self, "_needs_first_compose", False):
            # 启动预热是在「主窗口还不可见」时把视图建出来的，渲染表面没真正合成过，
            # 第一次真正显示时走一遍 _show_account：它会 hide/show 强制重新合成一帧，
            # 否则用户点进来是一片黑（老问题）。
            self._needs_first_compose = False
            self._show_account(self._current_id)
        self._start_polling()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt
        super().hideEvent(event)
        # 只有用户真的开了「后台监听」且不是「跟随账号代理」时才继续轮询，
        # 否则离开页面就停掉，避免无谓的后台请求。
        if (
            self._config.get("background_monitor")
            and str(self._config.get("proxy_mode") or "account") != "account"
        ):
            self._start_polling()
        else:
            self._poll_timer.stop()

    def _append_footer(self, message: str) -> None:
        self._update_footer(suffix=message)

    def _update_footer(self, suffix: str = "") -> None:
        text = "监听 {} 个账号 · 未读 {}".format(len(self._monitor_targets()), self._unread_total)
        if self._proxy_desc:
            text = "{} · {}".format(text, self._proxy_desc)
        if suffix:
            text = "{} · {}".format(text, suffix)
        self.footer_label.setText(text)

    def _name_of(self, account_id: str) -> str:
        for account in self._accounts:
            if account.id == account_id:
                return account.display_name or account.nickname or account_id[:8]
        return account_id[:8]
