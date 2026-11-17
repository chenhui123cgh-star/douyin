"""消息聚合页：账号列表 + 会话列表 + 内嵌的真实抖音私信页（QtWebEngine）。

阶段 3：多账号后台监听（上限可配）、会话列表点开定位、自定义提示音。
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSpinBox,
    QStackedWidget, QVBoxLayout, QWidget,
)

from . import message_center_notify as notify
from . import theme as _theme
from .chat_embed import ChatEmbedView
from .message_center_sound import SoundPlayer
from .models import AccountRecord, SessionStatus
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


class MessageCenterSettingsDialog(QDialog):
    """提醒设置：轮询间隔、后台监听、声音、Webhook。"""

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
        self.limit_input.setToolTip("同时在后台监听的账号上限；每个账号约占一个网页的内存")
        form.addRow("监听账号上限", self.limit_input)

        self.sound_box = QCheckBox("有新私信时播放提示音")
        self.sound_box.setChecked(bool(self._config.get("sound_enabled")))
        form.addRow("声音提醒", self.sound_box)

        sound_row = QHBoxLayout()
        sound_row.setSpacing(8)
        self.sound_input = QLineEdit(str(self._config.get("sound_file") or ""))
        self.sound_input.setPlaceholderText("留空则用系统提示音（建议选 .wav 文件）")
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
        self.type_combo.currentIndexChanged.connect(self._sync_platform_rows)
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
            "首次打开某账号只建立基线，不会把历史未读当成新消息推；之后只推新出现的会话或未读变大。"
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
        self._sync_platform_rows()

    def _sync_platform_rows(self) -> None:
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
            show_floating_toast(self, "这个文件放不了（建议用 .wav），已播放系统提示音", "warning")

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
            "sound_enabled": bool(self.sound_box.isChecked()),
            "sound_file": self.sound_input.text().strip(),
            "webhook_type": str(self.type_combo.currentData() or "none"),
            "webhook_url_feishu": self.feishu_input.text().strip(),
            "webhook_url_dingtalk": self.dingtalk_input.text().strip(),
            "webhook_secret_dingtalk": self.secret_input.text().strip(),
        }


class MessageCenterPage(QWidget):
    """消息聚合：选账号 -> 右侧显示该账号的真实抖音私信页。"""

    unread_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._database = None
        self._credentials = None
        self._accounts: List[AccountRecord] = []
        self._views: Dict[str, ChatEmbedView] = {}
        self._conversations: Dict[str, List[Dict[str, object]]] = {}
        self._current_id = ""
        self._chat_profile_root: Optional[Path] = None
        self._config: Dict[str, object] = {}
        self._unread_total = 0
        self._player = SoundPlayer()

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("消息聚合")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        subtitle = QLabel("右侧是该账号的真实抖音私信页，可直接回复")
        subtitle.setObjectName("pageSubtitle")
        head.addWidget(subtitle)
        head.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        root.addLayout(head)

        top_card = QFrame()
        top_card.setObjectName("card")
        top_row = QHBoxLayout(top_card)
        top_row.setContentsMargins(16, 12, 16, 12)
        top_row.setSpacing(10)
        label = QLabel("账号")
        label.setObjectName("fieldLabel")
        top_row.addWidget(label)
        self.account_combo = QComboBox()
        self.account_combo.setMinimumWidth(240)
        self.account_combo.currentIndexChanged.connect(self._on_combo_changed)
        top_row.addWidget(self.account_combo)
        self.status_label = QLabel("请选择账号")
        self.status_label.setObjectName("mutedLabel")
        top_row.addWidget(self.status_label)
        top_row.addStretch(1)
        self.reload_button = QPushButton("刷新页面")
        self.reload_button.setObjectName("secondaryButton")
        self.reload_button.clicked.connect(self._reload_current)
        top_row.addWidget(self.reload_button)
        self.settings_button = QPushButton("提醒设置")
        self.settings_button.setObjectName("secondaryButton")
        self.settings_button.clicked.connect(self._open_settings)
        top_row.addWidget(self.settings_button)
        self.close_button = QPushButton("关闭页面")
        self.close_button.setObjectName("secondaryButton")
        self.close_button.clicked.connect(self._close_current)
        top_row.addWidget(self.close_button)
        root.addWidget(top_card)

        body = QHBoxLayout()
        body.setSpacing(12)

        left_card = QFrame()
        left_card.setObjectName("card")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)
        left_title = QLabel("账号列表")
        left_title.setObjectName("panelTitle")
        left_layout.addWidget(left_title)
        self.account_list = QListWidget()
        self.account_list.setObjectName("mcNav")
        self.account_list.setFrameShape(QFrame.Shape.NoFrame)
        self.account_list.viewport().setAutoFillBackground(False)
        self.account_list.setStyleSheet(
            "QListWidget{background:transparent;border:none;}"
            "QListWidget::item{padding:6px 8px;border-radius:8px;}"
        )
        self.account_list.setFixedWidth(200)
        self.account_list.currentRowChanged.connect(self._on_row_changed)
        left_layout.addWidget(self.account_list, 1)
        self.account_hint = QLabel("")
        self.account_hint.setObjectName("cardNote")
        self.account_hint.setWordWrap(True)
        left_layout.addWidget(self.account_hint)
        body.addWidget(left_card, 0)

        conv_card = QFrame()
        conv_card.setObjectName("card")
        conv_layout = QVBoxLayout(conv_card)
        conv_layout.setContentsMargins(12, 12, 12, 12)
        conv_layout.setSpacing(8)
        conv_title = QLabel("会话列表")
        conv_title.setObjectName("panelTitle")
        conv_layout.addWidget(conv_title)
        self.conv_list = QListWidget()
        self.conv_list.setObjectName("mcNav")
        self.conv_list.setFrameShape(QFrame.Shape.NoFrame)
        self.conv_list.viewport().setAutoFillBackground(False)
        self.conv_list.setStyleSheet(
            "QListWidget{background:transparent;border:none;}"
            "QListWidget::item{padding:5px 8px;border-radius:8px;}"
        )
        self.conv_list.setFixedWidth(230)
        self.conv_list.itemClicked.connect(self._on_conversation_clicked)
        conv_layout.addWidget(self.conv_list, 1)
        self.conv_hint = QLabel("点会话可在右侧打开")
        self.conv_hint.setObjectName("cardNote")
        self.conv_hint.setWordWrap(True)
        conv_layout.addWidget(self.conv_hint)
        body.addWidget(conv_card, 0)

        right_card = QFrame()
        right_card.setObjectName("card")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self.host = QWidget()
        self.host.setObjectName("mcHost")
        self.host.setMinimumSize(380, 320)
        host_layout = QVBoxLayout(self.host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        self.host_hint = QLabel("选择左侧账号后，这里会显示该账号的真实抖音私信页")
        self.host_hint.setObjectName("cardNote")
        self.host_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        host_layout.addWidget(self.host_hint)
        self.view_stack = QStackedWidget()
        host_layout.addWidget(self.view_stack, 1)
        right_layout.addWidget(self.host, 1)
        body.addWidget(right_card, 1)
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        self.footer_label = QLabel("未启动")
        self.footer_label.setObjectName("cardNote")
        bottom.addWidget(self.footer_label)
        bottom.addStretch(1)
        root.addLayout(bottom)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_once)

    # ------------------------------------------------------------------ 依赖
    def set_database(self, database) -> None:  # noqa: ANN001 - 与其它页面一致
        self._database = database
        try:
            self._chat_profile_root = Path(database.path).parent / "chat-profiles"
        except Exception:  # noqa: BLE001
            self._chat_profile_root = None
        self._config = self._load_config()
        self.refresh_accounts()

    def set_credentials(self, credentials) -> None:  # noqa: ANN001
        self._credentials = credentials

    def set_browser_executable(self, executable) -> None:  # noqa: ANN001 - 兼容旧调用
        return

    # ------------------------------------------------------------------ 账号
    def refresh_accounts(self) -> None:
        if self._database is None:
            return
        try:
            self._accounts = list(self._database.list_accounts())
        except Exception:  # noqa: BLE001
            self._accounts = []
        self.account_combo.blockSignals(True)
        self.account_list.blockSignals(True)
        self.account_combo.clear()
        self.account_list.clear()
        enabled = 0
        for account in self._accounts:
            if not account.enabled:
                continue
            enabled += 1
            status = _STATUS_TEXT.get(str(account.session_status), "未知")
            name = account.display_name or account.nickname or account.id[:8]
            self.account_combo.addItem("{}（{}）".format(name, status), account.id)
            item = QListWidgetItem("{}　{}".format(name, status))
            item.setData(Qt.ItemDataRole.UserRole, account.id)
            if str(account.session_status) != SessionStatus.VALID.value:
                item.setForeground(QColor(_theme.color("muted")))
            self.account_list.addItem(item)
        if enabled:
            self.account_combo.setCurrentIndex(0)
            self.account_list.setCurrentRow(0)
            self.status_label.setText("进入本页后自动加载所选账号的消息页")
        else:
            self.status_label.setText("没有可用账号")
        self.account_combo.blockSignals(False)
        self.account_list.blockSignals(False)
        self.account_hint.setText(
            "共 {} 个可用账号（未登录/停用的不显示）".format(enabled)
            if enabled else "还没有可用账号，请先去账号管理登录"
        )
        self._emit_unread()

    def shutdown(self) -> None:
        self._poll_timer.stop()
        for view in list(self._views.values()):
            view.deleteLater()
        self._views.clear()
        self._conversations.clear()
        self._current_id = ""

    # ------------------------------------------------------------------ 交互
    def _on_combo_changed(self, index: int) -> None:
        account_id = str(self.account_combo.itemData(index) or "")
        if not account_id or account_id == self._current_id:
            return
        row = self._row_of(account_id)
        if row >= 0:
            self.account_list.blockSignals(True)
            self.account_list.setCurrentRow(row)
            self.account_list.blockSignals(False)
        self._show_account(account_id)

    def _on_row_changed(self, row: int) -> None:
        if row < 0:
            return
        item = self.account_list.item(row)
        account_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if not account_id or account_id == self._current_id:
            return
        index = self.account_combo.findData(account_id)
        if index >= 0:
            self.account_combo.blockSignals(True)
            self.account_combo.setCurrentIndex(index)
            self.account_combo.blockSignals(False)
        self._show_account(account_id)

    def _row_of(self, account_id: str) -> int:
        for row in range(self.account_list.count()):
            item = self.account_list.item(row)
            if item and str(item.data(Qt.ItemDataRole.UserRole) or "") == account_id:
                return row
        return -1

    def _show_account(self, account_id: str) -> None:
        self._current_id = account_id
        view = self._ensure_view(account_id)
        if view is None:
            return
        self.host_hint.hide()
        self.view_stack.setCurrentWidget(view)
        self._set_status("已打开：{}".format(self._name_of(account_id)))
        self._render_conversations(account_id)
        self._sync_monitors()
        self._start_polling()

    def _ensure_view(self, account_id: str) -> Optional[ChatEmbedView]:
        view = self._views.get(account_id)
        if view is not None:
            return view
        if self._chat_profile_root is None:
            self._set_status("找不到缓存目录，无法打开消息页")
            return None
        view = ChatEmbedView(
            self._chat_profile_root / account_id,
            cookie_provider=lambda account_id=account_id: self._cookies_of(account_id),
            parent=self.view_stack,
        )
        view.load_finished_hook = (
            lambda ok, account_id=account_id: self._on_loaded(ok, account_id)
        )
        self.view_stack.addWidget(view)
        self._views[account_id] = view
        view.open_chat()
        return view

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
        self._set_status(
            "已打开：{}".format(self._name_of(account_id))
            if ok else "消息页加载失败，请点「刷新页面」重试"
        )
        if ok:
            self._poll_once()

    def _reload_current(self) -> None:
        view = self._views.get(self._current_id)
        if view is None:
            return
        view.refresh()
        self._set_status("正在刷新：{}".format(self._name_of(self._current_id)))

    def _close_current(self) -> None:
        view = self._views.pop(self._current_id, None)
        if view is not None:
            self.view_stack.removeWidget(view)
            view.deleteLater()
        self._conversations.pop(self._current_id, None)
        self._current_id = ""
        self.conv_list.clear()
        self.host_hint.show()
        self._set_status("页面已关闭（再选一次即可重开，登录态不变）")
        self._update_footer()

    # ------------------------------------------------------------------ 会话
    def _render_conversations(self, account_id: str) -> None:
        rows = self._conversations.get(account_id) or []
        self.conv_list.blockSignals(True)
        self.conv_list.clear()
        for row in rows:
            name = str(row.get("name") or "")
            unread = int(row.get("unread") or 0)
            label = "{}{}".format(name, "  ({})".format(unread) if unread else "")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, name)
            if unread:
                item.setForeground(QColor("#dc2626"))
            self.conv_list.addItem(item)
        self.conv_list.blockSignals(False)
        self.conv_hint.setText(
            "共 {} 个会话 · 点一条在右侧打开".format(len(rows)) if rows else "暂无会话（等一次轮询）"
        )

    def _on_conversation_clicked(self, item: QListWidgetItem) -> None:
        name = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        view = self._views.get(self._current_id)
        if not name or view is None:
            return
        view.open_conversation(name)
        self._set_status("已定位会话：{}".format(name[:20]))

    # ------------------------------------------------------------------ 监听
    def _monitor_targets(self) -> List[str]:
        targets: List[str] = []
        if self._current_id:
            targets.append(self._current_id)
        if not self._config.get("background_monitor"):
            return targets
        limit = max(1, int(self._config.get("monitor_limit") or 4))
        for account in self._accounts:
            if len(targets) >= limit:
                break
            if not account.enabled or account.id == self._current_id:
                continue
            if str(account.session_status) != SessionStatus.VALID.value:
                continue
            targets.append(account.id)
        return targets

    def _sync_monitors(self) -> None:
        """按上限补建后台视图，并把超出上限的多余视图释放掉（省内存）。"""
        targets = set(self._monitor_targets())
        for account_id in list(self._views.keys()):
            if account_id in targets or account_id == self._current_id:
                continue
            if self._views[account_id].isVisible():
                continue
            view = self._views.pop(account_id)
            self.view_stack.removeWidget(view)
            view.deleteLater()
            self._conversations.pop(account_id, None)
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
        self._conversations[account_id] = prepared
        if account_id == self._current_id:
            self._render_conversations(account_id)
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
        if account_id == self._current_id:
            total = sum(int(row["unread"]) for row in prepared)
            self._set_status(
                "已打开：{} · 未读 {} · 会话 {}".format(
                    self._name_of(account_id), total, len(prepared)
                )
            )
        if baseline:
            if account_id == self._current_id:
                self._append_footer(
                    "首次打开该账号，已建立基线（{} 个会话）".format(len(prepared))
                )
            return
        if not changed:
            return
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
        self._sync_monitors()
        if self._current_id:
            self._start_polling()
        show_floating_toast(self, "提醒设置已保存", "success")

    # ------------------------------------------------------------------ 文案
    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        if not self._current_id:
            account_id = str(self.account_combo.currentData() or "")
            if account_id:
                self._show_account(account_id)
        self._start_polling()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt
        super().hideEvent(event)
        # 离开本页仍保留后台监听（页面本身照常轮询），只是不再占前台
        self._start_polling()

    def _set_status(self, message: str) -> None:
        self.status_label.setText(str(message or ""))

    def _append_footer(self, message: str) -> None:
        self._update_footer(suffix=message)

    def _update_footer(self, suffix: str = "") -> None:
        text = "监听 {} 个账号 · 已打开 {} 个页面 · 未读 {}".format(
            len(self._monitor_targets()), len(self._views), self._unread_total
        )
        if suffix:
            text = "{} · {}".format(text, suffix)
        self.footer_label.setText(text)

    def _name_of(self, account_id: str) -> str:
        for account in self._accounts:
            if account.id == account_id:
                return account.display_name or account.nickname or account_id[:8]
        return account_id[:8]
