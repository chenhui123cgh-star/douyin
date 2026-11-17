"""消息聚合页：左侧账号，右侧内嵌的真实抖音私信页（QtWebEngine）。"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from . import theme as _theme
from .chat_embed import ChatEmbedView
from .models import AccountRecord, SessionStatus

_STATUS_TEXT = {
    SessionStatus.VALID.value: "可用",
    SessionStatus.EXPIRED.value: "未登录",
    SessionStatus.NEEDS_HUMAN.value: "待人工",
    SessionStatus.UNKNOWN.value: "未知",
    SessionStatus.ERROR.value: "异常",
}


class MessageCenterPage(QWidget):
    """消息聚合：选账号 -> 右侧显示该账号的真实抖音私信页。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._database = None
        self._credentials = None
        self._accounts: List[AccountRecord] = []
        self._views: Dict[str, ChatEmbedView] = {}
        self._current_id = ""
        self._chat_profile_root: Optional[Path] = None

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
        self.close_button = QPushButton("关闭页面")
        self.close_button.setObjectName("secondaryButton")
        self.close_button.setToolTip("关掉该账号的页面并释放内存；再选一次即可重开")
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
        self.account_list.setFixedWidth(212)
        self.account_list.currentRowChanged.connect(self._on_row_changed)
        left_layout.addWidget(self.account_list, 1)
        self.account_hint = QLabel("")
        self.account_hint.setObjectName("cardNote")
        self.account_hint.setWordWrap(True)
        left_layout.addWidget(self.account_hint)
        body.addWidget(left_card, 0)

        right_card = QFrame()
        right_card.setObjectName("card")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self.host = QWidget()
        self.host.setObjectName("mcHost")
        self.host.setMinimumSize(420, 320)
        host_layout = QVBoxLayout(self.host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        self.host_hint = QLabel("选择左侧账号后，这里会显示该账号的真实抖音私信页")
        self.host_hint.setObjectName("cardNote")
        self.host_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        host_layout.addWidget(self.host_hint)
        self.view_strip = QWidget()
        self.view_strip.setLayout(QVBoxLayout())
        self.view_strip.layout().setContentsMargins(0, 0, 0, 0)
        host_layout.addWidget(self.view_strip, 1)
        right_layout.addWidget(self.host, 1)
        body.addWidget(right_card, 1)
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        self.footer_label = QLabel("未启动")
        self.footer_label.setObjectName("cardNote")
        bottom.addWidget(self.footer_label)
        bottom.addStretch(1)
        root.addLayout(bottom)

    # ------------------------------------------------------------------ 依赖
    def set_database(self, database) -> None:  # noqa: ANN001 - 与其它页面一致
        self._database = database
        try:
            # 页面缓存放数据目录下，跟账号 profile 分开，避免互相影响
            self._chat_profile_root = Path(database.path).parent / "chat-profiles"
        except Exception:  # noqa: BLE001
            self._chat_profile_root = None
        self.refresh_accounts()

    def set_credentials(self, credentials) -> None:  # noqa: ANN001
        self._credentials = credentials

    def set_browser_executable(self, executable) -> None:  # noqa: ANN001 - 兼容旧调用
        return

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
        self._update_footer()

    def shutdown(self) -> None:
        for view in list(self._views.values()):
            view.deleteLater()
        self._views.clear()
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
        old = self._views.get(self._current_id)
        if old is not None:
            old.hide()
        self._current_id = account_id
        view = self._views.get(account_id)
        if view is None:
            view = self._create_view(account_id)
            if view is None:
                return
            self._views[account_id] = view
        self.host_hint.hide()
        self.view_strip.layout().addWidget(view)
        view.show()
        self._set_status("已打开：{}".format(self._name_of(account_id)))
        self._update_footer()

    def _create_view(self, account_id: str) -> Optional[ChatEmbedView]:
        if self._chat_profile_root is None:
            self._set_status("找不到缓存目录，无法打开消息页")
            return None
        view = ChatEmbedView(
            self._chat_profile_root / account_id,
            cookie_provider=lambda account_id=account_id: self._cookies_of(account_id),
            parent=self.view_strip,
        )
        view.load_finished_hook = lambda ok, account_id=account_id: self._on_loaded(ok, account_id)
        self._set_status("正在加载该账号的消息页…")
        view.open_chat()
        return view

    def _cookies_of(self, account_id: str) -> List[Dict[str, object]]:
        """取该账号最新的 cookie（数据库里的 storage_state 注入到本页）。"""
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
        except Exception:  # noqa: BLE001 - 解不开就当没登录
            return []
        return list(state.get("cookies") or [])

    def _on_loaded(self, ok: bool, account_id: str) -> None:
        if account_id != self._current_id:
            return
        if ok:
            self._set_status("已打开：{}".format(self._name_of(account_id)))
        else:
            self._set_status("消息页加载失败，请点「刷新页面」重试")

    def _reload_current(self) -> None:
        view = self._views.get(self._current_id)
        if view is None:
            return
        view.refresh()
        self._set_status("正在刷新：{}".format(self._name_of(self._current_id)))

    def _close_current(self) -> None:
        view = self._views.pop(self._current_id, None)
        if view is not None:
            view.hide()
            view.deleteLater()
        self._current_id = ""
        self.host_hint.show()
        self._set_status("页面已关闭（再选一次即可重开，登录态不变）")
        self._update_footer()

    # ------------------------------------------------------------------ 文案
    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        if not self._current_id:
            account_id = str(self.account_combo.currentData() or "")
            if account_id:
                self._show_account(account_id)

    def _set_status(self, message: str) -> None:
        self.status_label.setText(str(message or ""))
        self._update_footer()

    def _update_footer(self) -> None:
        self.footer_label.setText(
            "已打开 {} 个消息页 · 切换账号不会重复登录".format(len(self._views))
        )

    def _name_of(self, account_id: str) -> str:
        for account in self._accounts:
            if account.id == account_id:
                return account.display_name or account.nickname or account_id[:8]
        return account_id[:8]

