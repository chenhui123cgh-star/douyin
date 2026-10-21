from __future__ import annotations

from datetime import datetime
import re
from html import escape
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QByteArray, QEvent, QItemSelectionModel, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCloseEvent, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .browser import EdgeBrowserService
from .database import Database
from .models import (
    AccountRecord,
    BatchCheckItem,
    BatchCheckResult,
    CapturedSession,
    SessionCheckResult,
    SessionStatus,
    VideoCollectionResult,
    VideoTaskRecord,
)
from .security import CredentialStore
from .workers import BrowserTaskThread


STATUS_LABELS: Dict[str, str] = {
    SessionStatus.UNKNOWN.value: "未校验",
    SessionStatus.VALID.value: "有效",
    SessionStatus.EXPIRED.value: "已失效",
    SessionStatus.NEEDS_HUMAN.value: "等待人工验证",
    SessionStatus.ERROR.value: "校验失败",
}

STATUS_COLORS: Dict[str, QColor] = {
    SessionStatus.UNKNOWN.value: QColor("#6c7782"),
    SessionStatus.VALID.value: QColor("#237a4b"),
    SessionStatus.EXPIRED.value: QColor("#b03b37"),
    SessionStatus.NEEDS_HUMAN.value: QColor("#9a6500"),
    SessionStatus.ERROR.value: QColor("#b03b37"),
}

NAVIGATION_ICONS = {
    "概览": '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
    "账号管理": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "视频采集": '<path d="m16 13 5 3V8l-5 3"/><rect width="13" height="12" x="3" y="6" rx="2"/>',
    "评论采集": '<path d="M21 15a4 4 0 0 1-4 4H8l-5 3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4z"/><path d="M8 9h8"/><path d="M8 13h6"/>',
    "用户筛选": '<path d="M3 6h18"/><path d="M7 12h10"/><path d="M10 18h4"/>',
    "私信任务": '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
    "任务中心": '<path d="m3 7 2 2 4-4"/><path d="M13 6h8"/><path d="m3 17 2 2 4-4"/><path d="M13 18h8"/><path d="M13 12h8"/>',
    "数据结果": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.7 4 3 9 3s9-1.3 9-3V5"/><path d="M3 12c0 1.7 4 3 9 3s9-1.3 9-3"/>',
    "系统设置": '<path d="M4 21v-7"/><path d="M4 10V3"/><path d="M12 21v-9"/><path d="M12 8V3"/><path d="M20 21v-5"/><path d="M20 12V3"/><path d="M1 14h6"/><path d="M9 8h6"/><path d="M17 16h6"/>',
}


def navigation_icon(svg_body: str) -> QIcon:
    icon = QIcon()
    for state, color in (
        (QIcon.State.Off, "#9aa6b2"),
        (QIcon.State.On, "#f5f8fa"),
    ):
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.GlobalColor.transparent)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
            'viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round">{}</svg>'
        ).format(color, svg_body)
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, pixmap.rect())
        painter.end()
        icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
    return icon


class PlaceholderPage(QWidget):
    def __init__(self, title: str, description: str, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.addStretch(1)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        description_label = QLabel(description)
        description_label.setObjectName("mutedLabel")
        description_label.setWordWrap(True)
        description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)
        layout.addSpacing(8)
        layout.addWidget(description_label)
        layout.addStretch(1)


class OverviewPage(QWidget):
    open_accounts = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        heading = QLabel("第一阶段运行状态")
        heading.setObjectName("pageTitle")
        subheading = QLabel("先完成 Edge 登录和会话闭环，再接入视频采集。")
        subheading.setObjectName("pageSubtitle")
        root.addWidget(heading)
        root.addWidget(subheading)

        band = QFrame()
        band.setObjectName("statusBand")
        band_layout = QHBoxLayout(band)
        band_layout.setContentsMargins(16, 12, 16, 12)
        self.account_count = QLabel("账号 0")
        self.valid_count = QLabel("有效会话 0")
        self.human_count = QLabel("等待验证 0")
        for label in (self.account_count, self.valid_count, self.human_count):
            band_layout.addWidget(label)
        band_layout.addStretch(1)
        open_button = QPushButton("前往账号管理")
        open_button.clicked.connect(self.open_accounts)
        band_layout.addWidget(open_button)
        root.addWidget(band)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(18, 18, 18, 18)
        panel_title = QLabel("当前范围")
        panel_title.setObjectName("panelTitle")
        panel_layout.addWidget(panel_title)
        details = QLabel(
            "已实现：账号数据库、DPAPI 加密、Microsoft Edge 登录、会话校验和关键词视频采集。\n\n"
            "尚未实现：评论采集、用户筛选和私信任务。"
        )
        details.setWordWrap(True)
        details.setObjectName("mutedLabel")
        panel_layout.addWidget(details)
        panel_layout.addStretch(1)
        root.addWidget(panel, 1)

    def update_counts(self, accounts: List[AccountRecord]) -> None:
        valid = sum(1 for account in accounts if account.session_status == SessionStatus.VALID.value)
        human = sum(
            1 for account in accounts if account.session_status == SessionStatus.NEEDS_HUMAN.value
        )
        self.account_count.setText("账号 {}".format(len(accounts)))
        self.valid_count.setText("有效会话 {}".format(valid))
        self.human_count.setText("等待验证 {}".format(human))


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

        heading_row = QHBoxLayout()
        heading_box = QVBoxLayout()
        heading = QLabel("账号管理")
        heading.setObjectName("pageTitle")
        subtitle = QLabel("使用 Microsoft Edge 登录、校验会话并处理人工验证。")
        subtitle.setObjectName("pageSubtitle")
        heading_box.addWidget(heading)
        heading_box.addWidget(subtitle)
        heading_row.addLayout(heading_box)
        heading_row.addStretch(1)
        root.addLayout(heading_row)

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
            (self.login_button, 92),
            (self.validate_button, 88),
            (self.validate_all_button, 88),
            (self.verify_button, 112),
            (self.delete_button, 88),
            (self.stop_button, 112),
            (self.refresh_button, 64),
        )
        for button, width in button_widths:
            button.setFixedSize(width, 34)

        action_row = QHBoxLayout()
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
        root.addLayout(action_row)

        status_band = QFrame()
        status_band.setObjectName("statusBand")
        status_layout = QHBoxLayout(status_band)
        status_layout.setContentsMargins(14, 10, 14, 10)
        self.operation_status = QLabel("空闲")
        self.operation_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        edge_label = QLabel("Edge：{}".format(edge_path))
        edge_label.setObjectName("mutedLabel")
        edge_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_layout.addWidget(self.operation_status)
        status_layout.addWidget(edge_label)
        root.addWidget(status_band)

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
            status_item.setForeground(STATUS_COLORS.get(account.session_status, QColor("#6c7782")))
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


VIDEO_TASK_STATUS_LABELS = {
    "pending": "待启动",
    "running": "采集中",
    "paused": "已暂停",
    "needs_human": "等待验证",
    "success": "已完成",
    "failed": "失败",
    "canceled": "已停止",
}


class CollectionLogPanel(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("collectionLogPanel")
        self.setFixedSize(340, 300)
        self._count = 0
        self._collapsed = False
        self._drag_offset = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(7)
        self.header = QWidget()
        self.header.setObjectName("collectionLogHeader")
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = QLabel("采集日志")
        self.title_label.setObjectName("collectionLogTitle")
        self.count_label = QLabel("0")
        self.count_label.setObjectName("collectionLogCount")
        self.auto_scroll = QCheckBox("自动滚动")
        self.auto_scroll.setChecked(True)
        self.clear_button = QPushButton("清空")
        self.toggle_button = QPushButton("收起")
        self.close_button = QPushButton("关闭")
        for button in (self.clear_button, self.toggle_button, self.close_button):
            button.setObjectName("collectionLogButton")
            button.setFixedHeight(24)
        header.addWidget(self.title_label)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(self.auto_scroll)
        header.addWidget(self.clear_button)
        header.addWidget(self.toggle_button)
        header.addWidget(self.close_button)
        layout.addWidget(self.header)
        self.header.installEventFilter(self)
        self.title_label.installEventFilter(self)
        self.count_label.installEventFilter(self)

        self.output = QTextBrowser()
        self.output.setObjectName("collectionLogOutput")
        self.output.setReadOnly(True)
        self.output.setOpenExternalLinks(False)
        self.output.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
        self.output.document().setMaximumBlockCount(5000)
        self.output.installEventFilter(self)
        layout.addWidget(self.output, 1)
        self.output.viewport().installEventFilter(self)
        self.installEventFilter(self)
        self.clear_button.clicked.connect(self.clear)
        self.toggle_button.clicked.connect(self.toggle_collapsed)
        self.close_button.clicked.connect(self.hide)
        self.hide()

    def append(self, message: str) -> None:
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
        lowered = message.lower()
        if any(word in lowered for word in ("失败", "错误", "异常", "error", "failed")):
            color, level = "#ff8d91", "异常"
        elif any(word in message for word in ("验证", "等待")):
            color, level = "#f3c77b", "等待"
        elif any(word in message for word in ("新增", "完成", "成功", "已收到")):
            color, level = "#88d6b0", "进度"
        else:
            color, level = "#c4d0d9", "信息"
        formatted = escape(message)
        formatted = re.sub(
            r"新增\s*\d+",
            lambda match: '<span style="color:#64b5f6">{}</span>'.format(
                match.group(0)
            ),
            formatted,
        )
        formatted = re.sub(
            r"去重\s*\d+",
            lambda match: '<span style="color:#ff7277">{}</span>'.format(
                match.group(0)
            ),
            formatted,
        )
        self.output.append(
            '<span style="color:#81909b">{}</span> '
            '<span style="color:{}">{}</span> '
            '<span style="color:#d2dce3">{}</span>'.format(
                timestamp, color, level, formatted
            )
        )
        self._count += 1
        self.count_label.setText(str(self._count))
        if self.auto_scroll.isChecked():
            self.output.verticalScrollBar().setValue(
                self.output.verticalScrollBar().maximum()
            )

    def clear(self) -> None:
        self.output.clear()
        self._count = 0
        self.count_label.setText("0")

    def toggle_collapsed(self) -> None:
        self._collapsed = not self._collapsed
        self.output.setVisible(not self._collapsed)
        self.setFixedHeight(48 if self._collapsed else 300)
        self.toggle_button.setText("展开" if self._collapsed else "收起")

    def eventFilter(self, watched, event) -> bool:
        if watched in (
            self, self.header, self.title_label, self.count_label,
            self.output, self.output.viewport(),
        ):
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = self.mapFromGlobal(
                    event.globalPosition().toPoint()
                )
                return True
            if event.type() == QEvent.Type.MouseMove and self._drag_offset is not None:
                parent = self.parentWidget()
                if parent:
                    position = parent.mapFromGlobal(
                        event.globalPosition().toPoint()
                    ) - self._drag_offset
                    position.setX(max(0, min(position.x(), parent.width() - self.width())))
                    position.setY(max(0, min(position.y(), parent.height() - self.height())))
                else:
                    position = self.pos()
                self.move(position)
                return True
            if event.type() == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                return True
        return super().eventFilter(watched, event)


class VideoCollectionPage(QWidget):
    start_requested = Signal()
    stop_requested = Signal()
    refresh_requested = Signal()
    task_selected = Signal(str)
    verification_requested = Signal(str)
    delete_requested = Signal(object)
    select_all_requested = Signal()
    result_delete_requested = Signal(object)
    resume_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._tasks: List[VideoTaskRecord] = []
        self._busy = False
        self._valid_account_count = 0
        self.task_total = 0
        self._selected_task_ids = set()
        self._active_result_task_id: Optional[str] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 18)
        root.setSpacing(10)

        form_surface = QFrame()
        form_surface.setObjectName("collectionControls")
        form = QVBoxLayout(form_surface)
        form.setContentsMargins(14, 12, 14, 12)
        form.setSpacing(9)

        heading_row = QHBoxLayout()
        heading_row.setSpacing(12)
        heading = QLabel("视频采集")
        heading.setObjectName("pageTitle")
        heading_row.addWidget(heading)
        self.account_policy_label = QLabel("自动调度：暂无有效账号")
        self.account_policy_label.setObjectName("accountPolicyHint")
        heading_row.addStretch(1)
        heading_row.addWidget(self.account_policy_label)
        form.addLayout(heading_row)

        keyword_row = QHBoxLayout()
        keyword_row.setSpacing(10)
        keyword_label = QLabel("关键词")
        keyword_label.setMinimumWidth(52)
        keyword_label.setObjectName("fieldLabel")
        self.keyword_input = QPlainTextEdit()
        self.keyword_input.setPlaceholderText("每行一个关键词，也可用逗号分隔")
        self.keyword_input.setFixedHeight(54)
        self.keyword_input.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.keyword_input.textChanged.connect(self._sync_action_state)
        keyword_row.addWidget(keyword_label)
        keyword_row.addWidget(self.keyword_input, 1)
        form.addLayout(keyword_row)

        controls_row = QHBoxLayout()
        self.controls_row = controls_row
        controls_row.setSpacing(7)
        controls_row.setAlignment(Qt.AlignmentFlag.AlignLeft)
        sort_label = QLabel("排序")
        sort_label.setObjectName("fieldLabel")
        sort_label.setFixedWidth(32)
        controls_row.addWidget(sort_label)
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("综合", "general")
        self.sort_combo.addItem("最多点赞", "likes")
        self.sort_combo.addItem("最新发布", "latest")
        self.sort_combo.setFixedWidth(112)
        controls_row.addWidget(self.sort_combo)
        publish_label = QLabel("发布时间")
        publish_label.setObjectName("fieldLabel")
        publish_label.setFixedWidth(56)
        controls_row.addWidget(publish_label)
        self.publish_combo = QComboBox()
        self.publish_combo.addItem("不限", "all")
        self.publish_combo.addItem("一天内", "day")
        self.publish_combo.addItem("一周内", "week")
        self.publish_combo.addItem("半年内", "half_year")
        self.publish_combo.setFixedWidth(105)
        controls_row.addWidget(self.publish_combo)
        interval_label = QLabel("翻页间隔")
        interval_label.setObjectName("fieldLabel")
        interval_label.setFixedWidth(58)
        interval_label.setToolTip("每次滚动加载下一批结果后的等待时间")
        controls_row.addWidget(interval_label)
        interval_surface = QWidget()
        interval_surface.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        interval_row = QHBoxLayout(interval_surface)
        interval_row.setContentsMargins(0, 0, 0, 0)
        interval_row.setSpacing(6)
        self.min_interval_input = QLineEdit()
        self.min_interval_input.setFixedWidth(66)
        self.min_interval_input.setPlaceholderText("最小秒")
        self.min_interval_input.setToolTip("下一批结果加载后的随机等待时间下限")
        self.max_interval_input = QLineEdit()
        self.max_interval_input.setFixedWidth(66)
        self.max_interval_input.setPlaceholderText("最大秒")
        self.max_interval_input.setToolTip("下一批结果加载后的随机等待时间上限")
        interval_row.addWidget(self.min_interval_input)
        interval_row.addWidget(QLabel("至"))
        interval_row.addWidget(self.max_interval_input)
        controls_row.addWidget(interval_surface)
        controls_row.addSpacing(12)
        self.start_button = QPushButton("开始采集")
        self.start_button.setObjectName("primaryButton")
        self.start_button.setFixedSize(92, 32)
        self.stop_button = QPushButton("停止")
        self.stop_button.setFixedSize(68, 32)
        self.stop_button.setVisible(False)
        self.verify_button = QPushButton("继续验证")
        self.verify_button.setFixedSize(84, 32)
        self.verify_button.setVisible(False)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setFixedSize(60, 32)
        controls_row.addWidget(self.start_button)
        controls_row.addWidget(self.stop_button)
        controls_row.addWidget(self.verify_button)
        controls_row.addWidget(self.refresh_button)
        controls_row.addStretch(1)
        self.operation_status = QLabel("")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setVisible(False)
        form.addLayout(controls_row)
        self.start_button.clicked.connect(self._request_start)
        self.stop_button.clicked.connect(self.stop_requested)
        self.verify_button.clicked.connect(self._request_verification)
        self.refresh_button.clicked.connect(self.refresh_requested)
        root.addWidget(form_surface)

        self.tabs = QTabWidget()
        task_tab = QWidget()
        task_layout = QVBoxLayout(task_tab)
        task_layout.setContentsMargins(0, 4, 0, 0)
        self.task_table = QTableWidget(0, 7)
        self.task_table.setHorizontalHeaderLabels(
            ["序号", "状态", "关键词", "账号", "新增", "去重", "创建时间"]
        )
        self._configure_table(self.task_table)
        self.task_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.task_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.task_table.itemSelectionChanged.connect(self._task_selection_changed)
        self.task_table.customContextMenuRequested.connect(self._show_task_context_menu)
        task_header = self.task_table.horizontalHeader()
        task_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        task_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 48), (1, 72), (3, 130), (4, 64), (5, 64), (6, 142)):
            self.task_table.setColumnWidth(column, width)
        self.task_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.task_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.task_table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.task_table.verticalHeader().setDefaultSectionSize(32)
        task_layout.addWidget(self.task_table)
        self.tabs.addTab(task_tab, "采集记录")

        result_tab = QWidget()
        result_layout = QVBoxLayout(result_tab)
        result_layout.setContentsMargins(0, 8, 0, 0)
        count_row = QHBoxLayout()
        count_row.addStretch(1)
        self.result_count_label = QLabel("共 0 条")
        self.result_count_label.setObjectName("resultCountLabel")
        self.result_count_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        count_row.addWidget(self.result_count_label)
        self.result_table = QTableWidget(0, 15)
        self.result_table.setObjectName("denseResultTable")
        self.result_table.setHorizontalHeaderLabels(
            [
                "序号", "视频标题", "账号名", "抖音号", "点赞", "评论", "关键词",
                "发布时间", "UID", "SecUID", "视频链接", "视频 ID", "IP属地",
                "收藏", "分享",
            ]
        )
        self._configure_table(self.result_table)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.result_table.customContextMenuRequested.connect(
            self._show_result_context_menu
        )
        self.result_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.result_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.result_table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        result_header = self.result_table.horizontalHeader()
        result_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate(
            (48, 180, 100, 100, 64, 64, 78, 122, 105, 138, 170, 124,
             78, 64, 64)
        ):
            self.result_table.setColumnWidth(column, width)
        self.result_table.verticalHeader().setDefaultSectionSize(30)
        result_layout.addWidget(self.result_table)
        count_row.addStretch(1)
        result_layout.addLayout(count_row)
        self.tabs.addTab(result_tab, "视频结果")
        root.addWidget(self.tabs, 1)
        self.log_panel = CollectionLogPanel(self)
        self._sync_action_state()

    def begin_collection_logs(self, message: str = "采集任务已启动") -> None:
        self.log_panel.clear()
        self.log_panel.append(message)
        self.log_panel.show()
        self.log_panel.raise_()

    def append_collection_log(self, message: str) -> None:
        self.log_panel.append(message)
        if not self.log_panel.isVisible():
            self.log_panel.show()
        self.log_panel.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        margin = 18
        self.log_panel.move(
            max(margin, self.width() - self.log_panel.width() - margin),
            max(margin, self.height() - self.log_panel.height() - margin),
        )

    @staticmethod
    def _configure_table(table: QTableWidget) -> None:
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(32)

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        self._valid_account_count = sum(
            1 for account in accounts if account.session_status == SessionStatus.VALID.value
        )
        if self._valid_account_count:
            self.account_policy_label.setText(
                "账号自动调度：{} 个有效账号 · 单账号 30 分钟内最多 10 次".format(
                    self._valid_account_count
                )
            )
        else:
            self.account_policy_label.setText("账号自动调度：暂无有效账号")
        self._sync_action_state()

    def normalized_keywords(self) -> List[str]:
        parts = re.split(r"[\r\n,，]+", self.keyword_input.toPlainText())
        return list(dict.fromkeys(item.strip() for item in parts if item.strip()))

    def collection_config(self) -> Tuple[List[str], Dict[str, object]]:
        keywords = self.normalized_keywords()
        if not keywords:
            raise ValueError("请至少输入一个关键词")
        min_text = self.min_interval_input.text().strip()
        max_text = self.max_interval_input.text().strip()
        if bool(min_text) != bool(max_text):
            raise ValueError("最小和最大间隔必须同时填写")
        try:
            min_interval = float(min_text) if min_text else 0.0
            max_interval = float(max_text) if max_text else 0.0
        except ValueError:
            raise ValueError("采集间隔必须是数字")
        if min_interval < 0 or max_interval < min_interval:
            raise ValueError("最大间隔不能小于最小间隔")
        config: Dict[str, object] = {
            "mode": "n3",
            "sort": self.sort_combo.currentData(),
            "publish_time": self.publish_combo.currentData(),
            "min_interval": min_interval,
            "max_interval": max_interval,
            "headless": True,
            "account_window_max": 10,
            "account_window_minutes": 30,
            "account_max_concurrent": 1,
            "dedupe_scope": "database",
        }
        return keywords, config

    def set_tasks(
        self,
        tasks: List[VideoTaskRecord],
        total: Optional[int] = None,
        selected_id: Optional[str] = None,
    ) -> None:
        selected_id = selected_id or self.selected_task_id()
        self._tasks = tasks
        self.task_total = len(tasks) if total is None else total
        self.task_table.blockSignals(True)
        self.task_table.setRowCount(len(tasks))
        selected_row = -1
        for row, task in enumerate(tasks):
            status_item = QTableWidgetItem(VIDEO_TASK_STATUS_LABELS.get(task.status, task.status))
            status_item.setData(Qt.ItemDataRole.UserRole, task.id)
            if task.error_message:
                status_item.setToolTip(task.error_message)
            keyword_text = "、".join(task.keywords[:3])
            if len(task.keywords) > 3:
                keyword_text += " 等{}个".format(len(task.keywords))
            values = (
                QTableWidgetItem(str(row + 1)),
                status_item,
                QTableWidgetItem(keyword_text),
                QTableWidgetItem(task.account_name or "账号已删除"),
                QTableWidgetItem(str(task.collected_count)),
                QTableWidgetItem(str(task.duplicate_count)),
                QTableWidgetItem(self._format_time(task.created_at)),
            )
            for column, item in enumerate(values):
                self.task_table.setItem(row, column, item)
            if task.id == selected_id:
                selected_row = row
        for row, task in enumerate(tasks):
            if task.id in self._selected_task_ids:
                self._select_table_row(row)
        if selected_row >= 0:
            self._select_table_row(selected_row)
        elif tasks and not self.task_table.selectionModel().selectedRows():
            self._select_table_row(0)
        self.task_table.blockSignals(False)
        self._task_selection_changed()
        self._sync_action_state()

    def set_results(self, rows: List[Dict[str, object]]) -> None:
        self.result_count_label.setText("累计 {} 条".format(len(rows)))
        self.result_table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            description = str(item.get("description") or "-")
            aweme_id = str(item.get("aweme_id") or "")
            douyin_id = str(item.get("unique_id") or item.get("short_id") or "-")
            uid = str(item.get("uid") or "-")
            sec_uid = str(item.get("sec_uid") or "-")
            video_url = "https://www.douyin.com/video/{}".format(aweme_id)
            values = (
                QTableWidgetItem(str(row + 1)),
                QTableWidgetItem(description),
                QTableWidgetItem(str(item.get("nickname") or "-")),
                QTableWidgetItem(douyin_id),
                QTableWidgetItem(str(item.get("digg_count") or 0)),
                QTableWidgetItem(str(item.get("comment_count") or 0)),
                QTableWidgetItem(str(item.get("keyword") or "-")),
                QTableWidgetItem(self._format_timestamp(item.get("create_time"))),
                QTableWidgetItem(uid),
                QTableWidgetItem(sec_uid),
                QTableWidgetItem(video_url),
                QTableWidgetItem(aweme_id),
                QTableWidgetItem(str(item.get("ip_label") or "-")),
                QTableWidgetItem(str(item.get("collect_count") or 0)),
                QTableWidgetItem(str(item.get("share_count") or 0)),
            )
            values[1].setToolTip(description)
            values[11].setData(Qt.ItemDataRole.UserRole, aweme_id)
            for column in (8, 9, 10, 11):
                values[column].setToolTip(values[column].text())
            for column, cell in enumerate(values):
                self.result_table.setItem(row, column, cell)

    def set_active_result_task(self, task_id: Optional[str]) -> None:
        self._active_result_task_id = task_id or None

    def active_result_task_id(self) -> Optional[str]:
        return self._active_result_task_id

    def selected_task_id(self) -> Optional[str]:
        row = self.task_table.currentRow()
        item = self.task_table.item(row, 1) if row >= 0 else None
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def selected_task_ids(self) -> List[str]:
        return sorted(self._selected_task_ids)

    def set_selected_task_ids(self, task_ids: List[str]) -> None:
        self._selected_task_ids = {str(item) for item in task_ids if item}
        self.task_table.blockSignals(True)
        self.task_table.clearSelection()
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 1)
            if item and str(item.data(Qt.ItemDataRole.UserRole)) in self._selected_task_ids:
                self._select_table_row(row)
        self.task_table.blockSignals(False)
        self._sync_action_state()

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self.stop_button.setVisible(busy)
        status_text = message or ("正在采集..." if busy else "")
        self.operation_status.setText(status_text)
        self.operation_status.hide()
        self._sync_action_state()

    def set_operation_message(self, message: str) -> None:
        self.operation_status.setText(message)
        self.operation_status.hide()

    def _request_start(self) -> None:
        self.start_requested.emit()

    def _select_table_row(self, row: int) -> None:
        model_index = self.task_table.model().index(row, 0)
        self.task_table.selectionModel().select(
            model_index,
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        self.task_table.setCurrentCell(
            row, 0, QItemSelectionModel.SelectionFlag.NoUpdate
        )

    def _task_selection_changed(self) -> None:
        current_page_ids = {
            str(self.task_table.item(row, 1).data(Qt.ItemDataRole.UserRole))
            for row in range(self.task_table.rowCount())
            if self.task_table.item(row, 1)
        }
        selected_page_ids = {
            str(self.task_table.item(index.row(), 1).data(Qt.ItemDataRole.UserRole))
            for index in self.task_table.selectionModel().selectedRows(1)
            if self.task_table.item(index.row(), 1)
        }
        self._selected_task_ids.difference_update(current_page_ids)
        self._selected_task_ids.update(selected_page_ids)
        task_id = self.selected_task_id()
        if task_id:
            self._active_result_task_id = task_id
            self.task_selected.emit(task_id)
        self._sync_action_state()

    def _request_delete_records(self) -> None:
        task_ids = self.selected_task_ids()
        if task_ids:
            self.delete_requested.emit(task_ids)

    def _show_task_context_menu(self, position) -> None:
        if self._busy:
            return
        row = self.task_table.rowAt(position.y())
        if row >= 0 and not self.task_table.item(row, 1).isSelected():
            self.task_table.clearSelection()
            self.task_table.selectRow(row)
        menu = QMenu(self.task_table)
        select_all_action = menu.addAction("全选全部记录")
        continue_action = menu.addAction("继续采集未完成关键词")
        delete_action = menu.addAction("删除选中记录")
        clear_action = menu.addAction("取消选择")
        select_all_action.setEnabled(self.task_total > 0)
        delete_action.setEnabled(bool(self._selected_task_ids))
        clear_action.setEnabled(bool(self._selected_task_ids))
        task_id = self.selected_task_id()
        selected_task = next((task for task in self._tasks if task.id == task_id), None)
        continue_action.setEnabled(bool(selected_task and selected_task.status == "paused"))
        chosen = menu.exec(self.task_table.viewport().mapToGlobal(position))
        if chosen == select_all_action:
            self.select_all_requested.emit()
        elif chosen == continue_action and task_id:
            self.resume_requested.emit(task_id)
        elif chosen == delete_action:
            self._request_delete_records()
        elif chosen == clear_action:
            self.set_selected_task_ids([])

    def _show_result_context_menu(self, position) -> None:
        if self._busy:
            return
        row = self.result_table.rowAt(position.y())
        if row >= 0 and not self.result_table.item(row, 0).isSelected():
            self.result_table.clearSelection()
            self.result_table.selectRow(row)
        selected_rows = self.result_table.selectionModel().selectedRows()
        menu = QMenu(self.result_table)
        select_all_action = menu.addAction("全选全部结果")
        delete_selected_action = menu.addAction("删除选中结果")
        delete_all_action = menu.addAction("删除全部结果")
        select_all_action.setEnabled(self.result_table.rowCount() > 0)
        delete_selected_action.setEnabled(bool(selected_rows))
        delete_all_action.setEnabled(self.result_table.rowCount() > 0)
        chosen = menu.exec(self.result_table.viewport().mapToGlobal(position))
        if chosen == select_all_action:
            self.result_table.selectAll()
        elif chosen == delete_selected_action:
            aweme_ids = []
            for index in self.result_table.selectionModel().selectedRows():
                item = self.result_table.item(index.row(), 11)
                if item:
                    aweme_ids.append(str(item.data(Qt.ItemDataRole.UserRole) or ""))
            self.result_delete_requested.emit(
                {"aweme_ids": aweme_ids}
            )
        elif chosen == delete_all_action:
            self.result_delete_requested.emit(
                {"aweme_ids": None}
            )

    def _request_verification(self) -> None:
        task_id = self.selected_task_id()
        if task_id:
            self.verification_requested.emit(task_id)

    def _sync_action_state(self) -> None:
        task_id = self.selected_task_id()
        selected = next((item for item in self._tasks if item.id == task_id), None)
        self.start_button.setEnabled(
            bool(self.normalized_keywords())
            and self._valid_account_count > 0
            and not self._busy
        )
        self.refresh_button.setEnabled(not self._busy)

    @staticmethod
    def _format_time(value: str) -> str:
        try:
            return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return value

    @staticmethod
    def _compact_identifier(value: str) -> str:
        if len(value) <= 12:
            return value
        return "{}...{}".format(value[:6], value[-4:])

    @staticmethod
    def _format_timestamp(value: object) -> str:
        try:
            timestamp = int(value or 0)
            return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S") if timestamp else "-"
        except (TypeError, ValueError, OSError):
            return "-"


class MainWindow(QMainWindow):
    video_record_saved = Signal(str)

    def __init__(
        self,
        database: Database,
        credentials: CredentialStore,
        browser_service: EdgeBrowserService,
        edge_path: str,
    ) -> None:
        super().__init__()
        self.database = database
        self.credentials = credentials
        self.browser_service = browser_service
        self.worker: Optional[BrowserTaskThread] = None
        self._success_handler: Optional[Callable[[object], None]] = None
        self._active_surface: Optional[QWidget] = None
        self._pending_video_restart: Optional[str] = None
        self._pending_video_verification: Optional[str] = None

        self.setWindowTitle("数据运营台")
        self.setMinimumSize(980, 640)
        self.resize(1180, 760)

        central = QWidget()
        central.setObjectName("workspace")
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self.setCentralWidget(central)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(224)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 10, 12, 12)
        sidebar_layout.setSpacing(4)
        brand = QLabel("数据运营台")
        brand.setObjectName("brandLabel")
        sidebar_layout.addWidget(brand)

        self.stack = QStackedWidget()
        self.overview_page = OverviewPage()
        self.accounts_page = AccountsPage(edge_path=edge_path)
        self.video_page = VideoCollectionPage()
        pages: List[Tuple[str, QWidget]] = [
            ("概览", self.overview_page),
            ("账号管理", self.accounts_page),
            ("视频采集", self.video_page),
            ("评论采集", PlaceholderPage("评论采集", "视频采集完成后独立实现。")),
            ("用户筛选", PlaceholderPage("用户筛选", "评论数据入库后独立实现。")),
            ("私信任务", PlaceholderPage("私信任务", "操作员选择目标后独立创建和启动。")),
            ("任务中心", PlaceholderPage("任务中心", "后续阶段实现统一任务状态。")),
            ("数据结果", PlaceholderPage("数据结果", "后续阶段实现保存视图和导出。")),
            ("系统设置", PlaceholderPage("系统设置", "后续阶段实现浏览器和采集参数。")),
        ]

        self.nav_buttons: List[QPushButton] = []
        for index, (label, page) in enumerate(pages):
            if index in (0, 2, 6):
                section_text = {0: "工作台", 2: "采集流程", 6: "系统"}[index]
                section = QLabel(section_text)
                section.setObjectName("navSection")
                sidebar_layout.addWidget(section)
            button = QPushButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setIcon(navigation_icon(NAVIGATION_ICONS[label]))
            button.setIconSize(QSize(20, 20))
            button.clicked.connect(lambda checked=False, i=index: self._select_page(i))
            sidebar_layout.addWidget(button)
            self.nav_buttons.append(button)
            self.stack.addWidget(page)

        sidebar_layout.addStretch(1)
        sidebar_footer = QFrame()
        sidebar_footer.setObjectName("sidebarFooter")
        footer_layout = QVBoxLayout(sidebar_footer)
        footer_layout.setContentsMargins(12, 12, 12, 4)
        footer_layout.setSpacing(5)
        footer_title = QLabel("连接状态")
        footer_title.setObjectName("sidebarFooterTitle")
        self.sidebar_edge_status = QLabel("Microsoft Edge  已就绪")
        self.sidebar_edge_status.setObjectName("sidebarEdgeStatus")
        self.sidebar_account_status = QLabel("账号 0    有效 0")
        self.sidebar_account_status.setObjectName("sidebarMetric")
        self.sidebar_verification_status = QLabel("待验证 0")
        self.sidebar_verification_status.setObjectName("sidebarMetricMuted")
        footer_layout.addWidget(footer_title)
        footer_layout.addWidget(self.sidebar_edge_status)
        footer_layout.addSpacing(3)
        footer_layout.addWidget(self.sidebar_account_status)
        footer_layout.addWidget(self.sidebar_verification_status)
        sidebar_layout.addWidget(sidebar_footer)

        shell.addWidget(sidebar)
        shell.addWidget(self.stack, 1)

        self.overview_page.open_accounts.connect(lambda: self._select_page(1))
        self.accounts_page.login_requested.connect(self.start_login)
        self.accounts_page.validate_requested.connect(self.start_validation)
        self.accounts_page.validate_all_requested.connect(self.start_validate_all)
        self.accounts_page.verification_requested.connect(self.start_verification)
        self.accounts_page.note_requested.connect(self.edit_account_note)
        self.accounts_page.delete_requested.connect(self.delete_account)
        self.accounts_page.refresh_requested.connect(self.refresh_accounts)
        self.accounts_page.stop_requested.connect(self.stop_current_task)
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

        self.statusBar().showMessage("就绪")
        self._select_page(0)
        self.refresh_accounts()
        self.refresh_video_page()

    def _select_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        if self.stack.widget(index) is self.video_page:
            task_id = self.video_page.active_result_task_id()
            if task_id:
                self.refresh_video_results(task_id)

    def _video_tab_changed(self, index: int) -> None:
        if index != 1:
            return
        self.refresh_video_results()

    def refresh_accounts(self) -> None:
        accounts = self.database.list_accounts()
        self.accounts_page.set_accounts(accounts)
        self.video_page.set_accounts(accounts)
        self.overview_page.update_counts(accounts)
        valid = sum(1 for item in accounts if item.session_status == SessionStatus.VALID.value)
        waiting = sum(
            1 for item in accounts if item.session_status == SessionStatus.NEEDS_HUMAN.value
        )
        self.sidebar_edge_status.setText("Microsoft Edge  已就绪")
        self.sidebar_account_status.setText(
            "账号 {}    有效 {}".format(len(accounts), valid)
        )
        self.sidebar_verification_status.setText("待验证 {}".format(waiting))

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

    def _video_record_saved(self, task_id: str) -> None:
        self.refresh_video_results()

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
        count = len(aweme_ids) if aweme_ids is not None else self.video_page.result_table.rowCount()
        prompt = (
            "确定从累计视频结果中永久删除选中的 {} 条视频吗？".format(count)
            if aweme_ids is not None
            else "确定从累计视频结果中永久删除全部 {} 条视频吗？".format(count)
        )
        choice = QMessageBox.question(
            self,
            "删除视频结果",
            prompt + "\n\n删除后将从结果库及其关键词关联中移除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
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
        choice = QMessageBox.question(
            self,
            "删除采集记录",
            "确定删除选中的 {} 条采集记录吗？\n\n视频基础数据仍保留用于全库去重。".format(
                len(selected_ids)
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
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
                choice = QMessageBox.question(
                    self,
                    "关键词已有采集记录",
                    "以下关键词以前采集过：\n\n{}\n\n是否继续？继续后新结果会追加到累计结果中，并按视频 ID 去重。".format(
                        details
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if choice != QMessageBox.StandardButton.Yes:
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
        if not video_task or video_task.status != "paused":
            self._show_warning("无法继续", "只有已暂停的采集记录可以继续。")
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
            def save_incrementally(keyword, batch):
                inserted_total = duplicate_total = 0
                for record in batch:
                    inserted, duplicate = self.database.save_video_batch(
                        task_id, keyword, [record]
                    )
                    inserted_total += inserted
                    duplicate_total += duplicate
                    self.video_record_saved.emit(task_id)
                return inserted_total, duplicate_total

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
                )
            except Exception as error:
                message = str(error).splitlines()[0][:400]
                return VideoCollectionResult(status="failed", message=message)

        def apply_result(value: object) -> None:
            if not isinstance(value, VideoCollectionResult):
                raise TypeError("Unexpected video collection result")
            if value.storage_state:
                encrypted = self.credentials.encrypt_json(value.storage_state)
                account_status = (
                    SessionStatus.NEEDS_HUMAN
                    if value.status == "needs_human"
                    else SessionStatus.VALID
                )
                self.database.update_session(
                    account.id, encrypted, account_status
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

        self._start_worker(
            task,
            apply_result,
            "正在启动 Edge 并打开搜索页...；视频结果仅属于本次采集记录，历史数据可在采集记录中切换查看。",
            surface=self.video_page,
        )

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
            storage_state, video_task.keywords[0], stop, progress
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

    def start_login(self) -> None:
        task = lambda stop, progress: self.browser_service.interactive_login(stop, progress)

        def save_new(result: object) -> None:
            session = self._require_captured_session(result)
            encrypted = self.credentials.encrypt_json(session.storage_state)
            self.database.save_login(encrypted, session.profile)
            self.refresh_accounts()
            message = "登录成功"
            self.accounts_page.operation_status.setText(message)
            self.statusBar().showMessage(message, 8000)

        self._start_worker(task, save_new, "等待 Edge 登录...")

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

    def delete_account(self, account_id: str) -> None:
        account = self.database.get_account(account_id)
        if not account:
            self._show_warning("账号不存在", "请刷新列表后重试。")
            return
        account_label = account.nickname or account.uid or "资料待完善账号"
        choice = QMessageBox.question(
            self,
            "删除账号",
            "确定删除“{}”吗？\n\n该账号保存在本机的登录会话和验证记录也会一并删除。".format(
                account_label
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
            return
        if not self.database.delete_account(account_id):
            self._show_warning("删除失败", "账号不存在，请刷新列表后重试。")
            return
        self.refresh_accounts()
        self.accounts_page.operation_status.setText("账号已删除")
        self.statusBar().showMessage("账号已删除", 5000)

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
            storage_state, stop, progress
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
            if value.status == SessionStatus.NEEDS_HUMAN:
                self.accounts_page.operation_status.setText(value.message)
            else:
                self.accounts_page.operation_status.setText(value.message)
                self.statusBar().showMessage(value.message, 6000)

        self._start_worker(task, apply_result, "正在校验会话...")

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
                result = self.browser_service.validate_session(state, stop, progress)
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
            self.statusBar().showMessage(message, 10000)

        self._start_worker(task, apply_batch, "正在依次校验全部账号...")

    def start_verification(self, account_id: str) -> None:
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
            message = "验证完成，账号会话已恢复。"
            self.accounts_page.operation_status.setText(message)
            self.statusBar().showMessage(message, 8000)

        self.database.set_session_status(account_id, SessionStatus.NEEDS_HUMAN)
        self.database.open_verification_incident(account_id, "操作员打开验证窗口")
        self.refresh_accounts()
        self._start_worker(task, save_existing, "等待人工验证...")

    def stop_current_task(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            self.statusBar().showMessage("正在停止当前浏览器操作...")

    def _start_worker(
        self,
        task,
        success_handler: Callable[[object], None],
        initial_message: str,
        surface: Optional[QWidget] = None,
    ) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("任务正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        self._success_handler = success_handler
        self._active_surface = surface or self.accounts_page
        self.worker = BrowserTaskThread(task, self)
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(self._on_success)
        self.worker.failed.connect(self._on_failure)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.finished.connect(self._on_worker_finished)
        self._active_surface.set_busy(True, initial_message)
        if self._active_surface is self.video_page:
            self.video_page.begin_collection_logs(initial_message)
        self.statusBar().showMessage(initial_message)
        self.worker.start()

    def _on_progress(self, message: str) -> None:
        if self._active_surface:
            if self._active_surface is self.video_page:
                self.video_page.set_operation_message(message)
                self.video_page.append_collection_log(message)
            else:
                self._active_surface.operation_status.setText(message)
                self._active_surface.operation_status.setVisible(True)
        self.statusBar().showMessage(message)

    def _on_success(self, result: object) -> None:
        try:
            if self._success_handler:
                self._success_handler(result)
        except Exception as error:
            self._show_warning("保存失败", str(error).splitlines()[0][:300])

    def _on_failure(self, message: str) -> None:
        if self._active_surface:
            if self._active_surface is self.video_page:
                self.video_page.set_operation_message("操作失败")
                self.video_page.append_collection_log("操作失败：{}".format(message))
            else:
                self._active_surface.operation_status.setText("操作失败")
                self._active_surface.operation_status.setVisible(True)
        self._show_warning("浏览器操作失败", message)

    def _on_cancelled(self, message: str) -> None:
        if self._active_surface is self.video_page:
            self.video_page.append_collection_log(message or "操作已停止")
        self.statusBar().showMessage(message or "操作已取消", 5000)

    def _on_worker_finished(self) -> None:
        surface = self._active_surface or self.accounts_page
        current_message = surface.operation_status.text()
        transient_prefixes = ("正在", "等待", "Edge 已打开")
        if current_message.startswith(transient_prefixes):
            current_message = ""
            self.statusBar().showMessage("就绪", 3000)
        surface.set_busy(False, current_message)
        if self.worker:
            self.worker.deleteLater()
        self.worker = None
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

    @staticmethod
    def _require_captured_session(result: object) -> CapturedSession:
        if not isinstance(result, CapturedSession):
            raise TypeError("Unexpected login result")
        return result

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            if not self.worker.wait(5000):
                QMessageBox.information(
                    self,
                    "正在停止",
                    "Edge 操作仍在结束，请稍后再次关闭窗口。",
                )
                event.ignore()
                return
        event.accept()

    def _show_information(self, title: str, message: str) -> None:
        QMessageBox.information(self, title, message)

    def _show_warning(self, title: str, message: str) -> None:
        QMessageBox.warning(self, title, message)

