from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .models import (
    AccountRecord,
)
from .ui_common import (
    STATUS_COLORS,
    STATUS_LABELS,
)


class AccountsPage(QWidget):
    login_requested = Signal()
    validate_requested = Signal(str)
    validate_all_requested = Signal()
    verification_requested = Signal(str)
    note_requested = Signal(str)
    delete_requested = Signal(str)
    refresh_requested = Signal()
    stop_requested = Signal()

    def __init__(self, edge_path: str, parent=None) -> None:
        super().__init__(parent)
        self._accounts: List[AccountRecord] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(14)

        heading = QLabel("账号管理")
        heading.setObjectName("pageTitle")
        subtitle = QLabel("使用 Microsoft Edge 登录、校验会话并处理人工验证。")
        subtitle.setObjectName("pageSubtitle")
        root.addWidget(heading)
        root.addWidget(subtitle)

        toolbar = QFrame()
        toolbar.setObjectName("collectionControls")
        toolbar_layout = QVBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(14, 12, 14, 12)
        toolbar_layout.setSpacing(10)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.login_button = QPushButton("登录账号")
        self.login_button.setObjectName("primaryButton")
        self.login_button.clicked.connect(self._request_login)
        self.validate_button = QPushButton("校验选中")
        self.validate_button.clicked.connect(self._request_validation)
        self.validate_all_button = QPushButton("校验全部")
        self.validate_all_button.clicked.connect(self.validate_all_requested)
        self.verify_button = QPushButton("打开验证窗口")
        self.verify_button.clicked.connect(self._request_verification)
        self.delete_button = QPushButton("删除账号")
        self.delete_button.clicked.connect(self._request_delete)
        self.stop_button = QPushButton("停止当前操作")
        self.stop_button.clicked.connect(self.stop_requested)
        self.stop_button.setVisible(False)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setToolTip("刷新账号列表")
        self.refresh_button.setAccessibleName("刷新账号列表")
        self.refresh_button.clicked.connect(self.refresh_requested)

        button_widths = (
            (self.login_button, 96),
            (self.validate_button, 92),
            (self.validate_all_button, 92),
            (self.verify_button, 116),
            (self.delete_button, 92),
            (self.stop_button, 116),
            (self.refresh_button, 68),
        )
        for button, width in button_widths:
            button.setFixedSize(width, 34)

        for button in (
            self.login_button,
            self.validate_button,
            self.validate_all_button,
            self.verify_button,
            self.delete_button,
            self.stop_button,
        ):
            action_row.addWidget(button)
        action_row.addStretch(1)
        action_row.addWidget(self.refresh_button)
        toolbar_layout.addLayout(action_row)

        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        self.operation_status = QLabel("空闲")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        edge_label = QLabel("Edge：{}".format(edge_path))
        edge_label.setObjectName("mutedLabel")
        edge_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_row.addWidget(self.operation_status)
        status_row.addWidget(edge_label)
        toolbar_layout.addLayout(status_row)
        root.addWidget(toolbar)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(1, 1, 1, 1)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["账号名称", "UID", "SecUID", "账号类型", "会话状态", "最后校验", "备注"]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(0, 150)
        header.resizeSection(1, 130)
        header.resizeSection(2, 170)
        self.table.itemSelectionChanged.connect(self._sync_action_state)
        self.table.cellDoubleClicked.connect(self._handle_cell_double_click)
        panel_layout.addWidget(self.table)
        root.addWidget(panel, 1)
        self._sync_action_state()

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        selected_id = self.selected_account_id()
        self._accounts = accounts
        self.table.setRowCount(len(accounts))
        row_to_select = -1
        for row, account in enumerate(accounts):
            full_name = account.nickname or "资料待完善"
            name_item = QTableWidgetItem(full_name)
            name_item.setData(Qt.ItemDataRole.UserRole, account.id)
            uid_item = QTableWidgetItem(self._compact_identifier(account.uid))
            sec_uid_item = QTableWidgetItem(self._compact_identifier(account.sec_uid))
            name_item.setToolTip(full_name)
            if account.uid:
                uid_item.setToolTip(account.uid)
            if account.sec_uid:
                sec_uid_item.setToolTip(account.sec_uid)
            account_type_item = QTableWidgetItem(self._account_type_label(account.account_type))
            status_item = QTableWidgetItem(STATUS_LABELS.get(account.session_status, account.session_status))
            status_item.setForeground(STATUS_COLORS.get(account.session_status, QColor("#64748b")))
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            checked_item = QTableWidgetItem(self._format_time(account.last_checked_at))
            note_item = QTableWidgetItem(account.note)
            for column, item in enumerate(
                (
                    name_item,
                    uid_item,
                    sec_uid_item,
                    account_type_item,
                    status_item,
                    checked_item,
                    note_item,
                )
            ):
                self.table.setItem(row, column, item)
            if account.id == selected_id:
                row_to_select = row
        if row_to_select >= 0:
            self.table.selectRow(row_to_select)
        elif accounts:
            self.table.selectRow(0)
        self._sync_action_state()

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.login_button.setEnabled(not busy)
        self.refresh_button.setEnabled(not busy)
        self.validate_all_button.setEnabled(bool(self._accounts) and not busy)
        self.stop_button.setVisible(busy)
        self.operation_status.setText(message or ("正在执行..." if busy else "空闲"))
        self._sync_action_state(busy=busy)

    def selected_account_id(self) -> Optional[str]:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _request_login(self) -> None:
        self.login_requested.emit()

    def _request_validation(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self.validate_requested.emit(account_id)

    def _request_verification(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self.verification_requested.emit(account_id)

    def _request_note_edit(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self.note_requested.emit(account_id)

    def _request_delete(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self.delete_requested.emit(account_id)

    def _handle_cell_double_click(self, row: int, column: int) -> None:
        if column == 6 and row >= 0:
            self.table.selectRow(row)
            self._request_note_edit()

    def _sync_action_state(self, busy: bool = False) -> None:
        has_selection = self.selected_account_id() is not None
        self.validate_button.setEnabled(has_selection and not busy)
        self.verify_button.setEnabled(has_selection and not busy)
        self.delete_button.setEnabled(has_selection and not busy)
        self.validate_all_button.setEnabled(bool(self._accounts) and not busy)

    @staticmethod
    def _account_type_label(value: str) -> str:
        return {
            "enterprise": "企业号",
            "personal": "个人号",
            "unknown": "待确认",
        }.get(value, "待确认")

    @staticmethod
    def _format_time(value: Optional[str]) -> str:
        if not value:
            return "-"
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return value

    @staticmethod
    def _compact_identifier(value: str) -> str:
        if not value:
            return "待完善"
        if len(value) <= 12:
            return value
        return "{}...{}".format(value[:6], value[-4:])
