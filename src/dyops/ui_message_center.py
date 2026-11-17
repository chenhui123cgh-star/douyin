"""消息聚合页：顶部下拉选一个账号，右侧显示它的真实抖音私信页（QtWebEngine）。"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from . import message_center_notify as notify
from . import theme as _theme
from .models import AccountRecord, SessionStatus
from .proxy import parse as parse_proxy
from .message_center_sound import SoundPlayer
from .ui_common import show_floating_toast

_STATUS_TEXT = {
    SessionStatus.VALID.value: "可用",
    SessionStatus.EXPIRED.value: "未登录",
    SessionStatus.NEEDS_HUMAN.value: "待人工",
    SessionStatus.UNKNOWN.value: "未知",
    SessionStatus.ERROR.value: "异常",
}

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
            "首次打开某账号只建立基线，之后只推新会话或未读变大。\n"
            "浏览器代理是全局的：选「跟随当前账号」时只能同时监听当前账号（保证 IP 与该账号一致）；"
            "要多账号后台监听请选「不使用代理」或「指定代理」（共用同一个出口）。"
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


class MessageCenterPage(QWidget):
    """消息聚合：顶部下拉选账号，右侧就是该账号的真实抖音私信页。"""

    unread_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._database = None
        self._credentials = None
        self._accounts: List[AccountRecord] = []
        self._views: Dict[str, object] = {}
        self._current_id = ""
        self._chat_profile_root: Optional[Path] = None
        self._config: Dict[str, object] = {}
        self._unread_total = 0
        self._player = SoundPlayer()
        self._proxy_provider = None
        self._applied_proxy = ""
        self._proxy_desc = ""
        self._unread_by_account: Dict[str, int] = {}
        self._avatar_root: Optional[Path] = None
        self._avatar_tried: set = set()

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

    # ------------------------------------------------------------------ 依赖
    def set_database(self, database) -> None:  # noqa: ANN001
        self._database = database
        try:
            self._chat_profile_root = Path(database.path).parent / "chat-profiles"
            self._avatar_root = Path(database.path).parent / "avatars"
        except Exception:  # noqa: BLE001
            self._chat_profile_root = None
            self._avatar_root = None
        self._config = self._load_config()
        self.refresh_accounts()

    def set_credentials(self, credentials) -> None:  # noqa: ANN001
        self._credentials = credentials

    def set_proxy_provider(self, provider) -> None:  # noqa: ANN001
        self._proxy_provider = provider

    def set_browser_executable(self, executable) -> None:  # noqa: ANN001 - 兼容旧调用
        return

    # ------------------------------------------------------------------ 账号
    def _usable_accounts(self) -> List[AccountRecord]:
        return [
            account for account in self._accounts
            if account.enabled and str(account.session_status) == SessionStatus.VALID.value
        ]

    def refresh_accounts(self) -> None:
        if self._database is None:
            return
        try:
            self._accounts = list(self._database.list_accounts())
        except Exception:  # noqa: BLE001
            self._accounts = []
        self._fill_combo()
        self._emit_unread()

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
            widget = _AccountRow(
                name, int(self._unread_by_account.get(account.id, 0)),
                self._avatar_file(account.id),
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

    def _avatar_file(self, account_id: str) -> str:
        if self._avatar_root is None:
            return ""
        path = self._avatar_root / "{}.img".format(account_id)
        return str(path) if path.exists() else ""

    def _ensure_avatar(self, account_id: str) -> None:
        """没有本地头像就取一次：调 /user/profile/other，下载后缓存到 data/avatars。"""
        if self._avatar_root is None or account_id in self._avatar_tried:
            return
        if self._avatar_file(account_id):
            return
        view = self._views.get(account_id)
        account = next((item for item in self._accounts if item.id == account_id), None)
        sec_uid = str(getattr(account, "sec_uid", "") or "") if account else ""
        if view is None or not sec_uid:
            return
        self._avatar_tried.add(account_id)
        view.fetch_self_avatar(
            sec_uid, lambda url, account_id=account_id: self._on_avatar_url(account_id, url)
        )

    def _on_avatar_url(self, account_id: str, url: str) -> None:
        if not url or self._avatar_root is None:
            return
        try:
            import urllib.request

            self._avatar_root.mkdir(parents=True, exist_ok=True)
            request = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.douyin.com/"}
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = response.read()
            if payload:
                (self._avatar_root / "{}.img".format(account_id)).write_bytes(payload)
                self._rebuild_account_list()
        except Exception:  # noqa: BLE001 - 取头像失败就继续用剪影
            pass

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
        if self._database is None or not rows:
            return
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
        changed: List[Dict[str, object]] = []
        for row in prepared:
            old = previous.get(str(row["peer_key"]))
            if old is None or int(row["unread"]) > int(old.get("unread") or 0):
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

    def _notify(self, account_id: str, changed: List[Dict[str, object]]) -> None:
        lines = ["· {}：{}".format(row["name"], row["snippet"] or "新消息") for row in changed[:10]]
        if len(changed) > 10:
            lines.append("…另有 {} 个会话有变化".format(len(changed) - 10))
        title = "{} 收到新私信（{} 个会话）".format(self._name_of(account_id), len(changed))
        if self._config.get("sound_enabled"):
            self._player.play(str(self._config.get("sound_file") or ""))
        if str(self._config.get("webhook_type") or "none") != "none":
            ok, detail = notify.send_message(self._config, title, lines)
            self._append_footer("推送{}：{}".format("成功" if ok else "失败", detail[:60]))
        else:
            self._append_footer(title)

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
        self._poll_timer.stop()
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
        if self._current_id:
            self._start_polling()
        show_floating_toast(self, "提醒设置已保存", "success")

    # ------------------------------------------------------------------ 文案
    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        self._fill_combo()
        if not self._current_id:
            usable = self._usable_accounts()
            if usable:
                self._show_account(usable[0].id)
        self._start_polling()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt
        super().hideEvent(event)
        self._start_polling()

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
