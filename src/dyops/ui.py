from __future__ import annotations

from datetime import datetime
import re
from html import escape
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QByteArray, QEvent, QItemSelectionModel, QSize, QSettings, Qt, QTimer, Signal, QUrl
from PySide6.QtGui import QColor, QCloseEvent, QDesktopServices, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QSizePolicy,
    QSpinBox,
    QSlider,
    QStyle,
    QStyleOptionButton,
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
    CommentCollectionResult,
    PhoneCollectionResult,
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
    "私信内容": '<path d="M4 4h16v12H5.5L4 17.5Z"/><path d="M8 8h8M8 12h5"/>',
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


def show_floating_toast(parent: QWidget, message: str) -> None:
    toast = QLabel(message, parent)
    toast.setObjectName("collectionToast")
    toast.setStyleSheet(
        "QLabel#collectionToast { background: #26333b; color: #f5f8fa; "
        "border: 1px solid #52616b; border-radius: 5px; padding: 9px 14px; }"
    )
    toast.adjustSize()
    toast.move(max(12, (parent.width() - toast.width()) // 2), 14)
    toast.raise_()
    toast.show()
    QTimer.singleShot(2600, toast.deleteLater)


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


class _TickCheckBox(QCheckBox):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        option.initFrom(self)
        rect = self.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator, option, self
        ).adjusted(1, 1, -1, -1)
        tick = QPainterPath()
        tick.moveTo(rect.left() + 3, rect.center().y())
        tick.lineTo(rect.left() + 6, rect.center().y() + 3)
        tick.lineTo(rect.right() - 3, rect.center().y() - 3)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(
            QColor("#ffffff"), 1.8,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        ))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(tick)
        painter.end()


class CommentCollectionPage(QWidget):
    start_requested = Signal(int)
    phone_start_requested = Signal()
    stop_requested = Signal()
    refresh_requested = Signal()
    push_all_requested = Signal()
    push_new_requested = Signal()
    queue_remove_requested = Signal(object)
    comments_delete_requested = Signal(object)
    private_message_requested = Signal(object)
    video_selected = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._busy = False
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(8)
        heading = QLabel("评论采集")
        heading.setObjectName("pageTitle")
        root.addWidget(heading)
        self.result_table = QTableWidget(0, 15)
        self.result_table.setHorizontalHeaderLabels(
            ["序号", "发布时间", "评论内容", "评论用户", "抖音号", "IP属地", "简介", "手机号",
             "视频ID", "父回复ID", "根评论ID", "子评论ID", "子评论数",
             "评论用户UID", "性别"]
        )
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.result_table.customContextMenuRequested.connect(self._show_comment_context_menu)
        self.result_table.setAlternatingRowColors(True)
        self.result_table.verticalHeader().hide()
        self.result_table.horizontalHeader().setStretchLastSection(True)
        self.result_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for column, width in {
            0: 52, 1: 132, 3: 145, 4: 125, 5: 105, 6: 190, 7: 130,
            8: 150, 9: 135, 10: 135, 11: 135, 12: 76, 13: 145, 14: 62,
        }.items():
            self.result_table.setColumnWidth(column, width)
        self.result_table.verticalHeader().setDefaultSectionSize(28)
        self.result_table.horizontalHeaderItem(7).setToolTip(
            "按已有用户 ID 单独采集手机号后填写"
        )
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        queue_panel = QFrame()
        queue_panel.setObjectName("panel")
        queue_panel.setFixedHeight(220)
        queue_panel.setMinimumWidth(470)
        queue_layout = QVBoxLayout(queue_panel)
        queue_layout.setContentsMargins(9, 8, 9, 8)
        queue_title_row = QHBoxLayout()
        self.queue_title = QLabel("视频ID列表  |  0")
        self.queue_title.setObjectName("queueTitle")
        queue_title_row.addWidget(self.queue_title)
        queue_title_row.addStretch(1)
        queue_layout.addLayout(queue_title_row)
        self.queue_table = QTableWidget(0, 5)
        self.queue_table.setHorizontalHeaderLabels(["序号", "视频ID", "视频链接", "状态", "评论数"])
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queue_table.verticalHeader().hide()
        self.queue_table.horizontalHeader().setStretchLastSection(True)
        self.queue_table.setColumnWidth(0, 42)
        # Keep the identifier and URL compact so status and comment count
        # remain visible in the queue card at the normal window width.
        self.queue_table.setColumnWidth(1, 120)
        self.queue_table.setColumnWidth(2, 170)
        self.queue_table.setColumnWidth(3, 82)
        self.queue_table.setColumnWidth(4, 72)
        self.queue_table.cellDoubleClicked.connect(self._open_queue_video)
        queue_layout.addWidget(self.queue_table)
        controls_panel = QFrame()
        controls_panel.setObjectName("embeddedPanel")
        controls_layout = QHBoxLayout(controls_panel)
        controls_layout.setContentsMargins(8, 4, 8, 4)
        controls_layout.setSpacing(8)
        controls_title = QLabel("采集参数")
        controls_title.setObjectName("compactSectionTitle")
        controls_layout.addWidget(controls_title)
        limit_row = QHBoxLayout()
        limit_row.setSpacing(7)
        limit_row.addWidget(QLabel("评论上限"))
        self.limit_input = QLineEdit("300")
        self.limit_input.setFixedWidth(64)
        limit_row.addWidget(self.limit_input)
        self.replies_option = _TickCheckBox("采集二级评论")
        self.replies_option.setChecked(True)
        self.replies_option.setToolTip("展开评论下的回复并采集已加载的回复记录")
        self.phone_option = _TickCheckBox("采集手机号")
        self.phone_option.setToolTip(
            "仅供“开始采集手机号”按钮使用；评论采集时请取消勾选"
        )
        options_column = QVBoxLayout()
        options_column.setContentsMargins(0, 0, 0, 0)
        options_column.setSpacing(0)
        options_column.addWidget(self.replies_option)
        options_column.addWidget(self.phone_option)
        limit_row.addLayout(options_column)
        controls_layout.addLayout(limit_row)
        self.configure_filter_button = QPushButton("配置筛选")
        self.configure_filter_button.setObjectName("secondaryButton")
        self.configure_filter_button.setToolTip("打开评论结果和推送条件配置")
        controls_layout.addWidget(self.configure_filter_button)
        controls_layout.addWidget(QLabel("采集方式"))
        self.collection_mode = QComboBox()
        self.collection_mode.addItem("快速模式（一般）", "fast")
        self.collection_mode.addItem("全量模式（较慢）", "full")
        self.collection_mode.setFixedWidth(142)
        self.collection_mode.setToolTip(
            "快速模式保留当前评论采集流程；全量模式按正式版 8.0 的评论、用户资料和手机号接口链路执行，速度较慢。"
        )
        controls_layout.addWidget(self.collection_mode)
        controls_layout.addStretch(1)
        self.operation_status = QLabel("等待推送视频")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setWordWrap(True)
        self.operation_status.hide()
        action_row = QHBoxLayout()
        self.start_button = QPushButton("开始运行")
        self.start_button.setObjectName("primaryButton")
        self.phone_start_button = QPushButton("开始采集手机号")
        self.phone_start_button.setObjectName("secondaryButton")
        self.stop_button = QPushButton("停止")
        self.stop_button.setVisible(False)
        self.refresh_button = QPushButton("刷新")
        action_row.addWidget(self.start_button)
        action_row.addWidget(self.phone_start_button)
        action_row.addWidget(self.stop_button)
        action_row.addWidget(self.refresh_button)
        controls_layout.addLayout(action_row)

        self.filter_dialog = QDialog(self)
        self.filter_dialog.setObjectName("filterDialog")
        self.filter_dialog.setWindowTitle("结果与推送筛选")
        self.filter_dialog.setModal(True)
        self.filter_dialog.setMinimumWidth(660)
        filter_dialog_layout = QVBoxLayout(self.filter_dialog)
        filter_dialog_layout.setContentsMargins(16, 14, 16, 14)
        filter_dialog_layout.setSpacing(10)
        filter_heading = QLabel("结果与推送筛选")
        filter_heading.setObjectName("dialogTitle")
        filter_dialog_layout.addWidget(filter_heading)
        self.filter_panel = QFrame()
        self.filter_panel.setObjectName("embeddedPanel")
        filter_layout = QVBoxLayout(self.filter_panel)
        filter_layout.setContentsMargins(10, 8, 10, 8)
        filter_title = QLabel("结果与推送筛选")
        filter_title.setObjectName("panelTitle")
        filter_layout.addWidget(filter_title)
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(5)
        self.time_filter = QComboBox()
        self.time_filter.addItem("不限时间", "all")
        self.time_filter.addItem("24小时", "day")
        self.time_filter.addItem("7天", "week")
        self.gender_filter = QComboBox()
        self.gender_filter.addItems(["不限", "男", "女", "未知"])
        self.start_date_filter = QLineEdit()
        self.start_date_filter.setPlaceholderText("YYYY-MM-DD")
        self.end_date_filter = QLineEdit()
        self.end_date_filter.setPlaceholderText("YYYY-MM-DD")
        self.ip_filter = QLineEdit()
        self.ip_filter.setPlaceholderText("IP属地包含")
        self.phone_filter = QComboBox()
        self.phone_filter.addItem("否", False)
        self.phone_filter.addItem("是", True)
        self.phone_filter.setToolTip("仅显示已识别手机号的评论；可与 IP 属地条件同时使用")
        self.exclude_ip_filter = QLineEdit()
        self.exclude_ip_filter.setPlaceholderText("排除IP")
        self.contains_filter = QLineEdit()
        self.contains_filter.setPlaceholderText("评论包含")
        self.excludes_filter = QLineEdit()
        self.excludes_filter.setPlaceholderText("评论不含")
        filter_fields = [
            ("时间", self.time_filter), ("性别", self.gender_filter),
            ("日期起", self.start_date_filter), ("日期止", self.end_date_filter),
            ("IP属地", self.ip_filter), ("仅有手机号", self.phone_filter),
            ("排除IP", self.exclude_ip_filter),
            ("包含", self.contains_filter), ("排除", self.excludes_filter),
        ]
        for index, (label, widget) in enumerate(filter_fields):
            row = index // 4
            column = (index % 4) * 2
            grid.addWidget(QLabel(label), row, column)
            grid.addWidget(widget, row, column + 1)
            grid.setColumnStretch(column + 1, 1)
        filter_layout.addLayout(grid)
        filter_actions = QHBoxLayout()
        self.apply_filter_button = QPushButton("应用筛选")
        self.reset_filter_button = QPushButton("重置")
        filter_actions.addStretch(1)
        filter_actions.addWidget(self.apply_filter_button)
        filter_actions.addWidget(self.reset_filter_button)
        self.close_filter_button = QPushButton("完成")
        filter_actions.addWidget(self.close_filter_button)
        filter_layout.addLayout(filter_actions)
        filter_dialog_layout.addWidget(self.filter_panel)
        # Keep the filter frame explicitly shown for existing integrations;
        # the dialog itself remains closed until the user presses the button.
        self.filter_panel.show()
        top_card = QFrame()
        top_card.setObjectName("commentControlsCard")
        top_card_layout = QHBoxLayout(top_card)
        top_card_layout.setContentsMargins(8, 6, 8, 6)
        top_card_layout.setSpacing(6)
        top_card_layout.addWidget(controls_panel)
        root.addWidget(top_card, 0)

        root.addWidget(self.result_table, 1)

        self.log_panel = CollectionLogPanel(self, draggable=False)
        self.log_panel.show()
        bottom.addWidget(queue_panel, 2)
        bottom.addWidget(self.log_panel, 3)
        root.addLayout(bottom, 0)

        self._database = None
        self._comment_rows: List[Dict[str, object]] = []
        self._queue_rows: List[Dict[str, object]] = []
        self.start_button.clicked.connect(self._request_start)
        self.phone_start_button.clicked.connect(self._request_phone_start)
        self.stop_button.clicked.connect(self.stop_requested)
        self.refresh_button.clicked.connect(self.refresh_requested)
        self.configure_filter_button.clicked.connect(
            lambda _checked=False: self.filter_dialog.exec()
        )
        self.queue_table.currentCellChanged.connect(self._queue_selection_changed)
        self.queue_table.customContextMenuRequested.connect(self._show_queue_context_menu)
        self.apply_filter_button.clicked.connect(self.apply_filters)
        self.reset_filter_button.clicked.connect(self.reset_filters)
        self.close_filter_button.clicked.connect(self.filter_dialog.accept)
        self.time_filter.currentIndexChanged.connect(self.apply_filters)
        self.gender_filter.currentIndexChanged.connect(self.apply_filters)
        self.phone_filter.currentIndexChanged.connect(self.apply_filters)
        for widget in (
            self.start_date_filter, self.end_date_filter, self.ip_filter,
            self.exclude_ip_filter, self.contains_filter, self.excludes_filter,
        ):
            widget.textChanged.connect(self.apply_filters)

    def _request_start(self) -> None:
        try:
            limit = int(self.limit_input.text().strip())
        except ValueError:
            self.operation_status.setText("采集上限必须是正整数")
            return
        if limit < 1:
            self.operation_status.setText("采集上限必须是正整数")
            return
        if self.phone_option.isChecked():
            self._show_phone_collection_guard()
            return
        if not self._queue_rows:
            self.operation_status.setText("请先从视频结果推送视频到评论采集")
            return
        self.start_requested.emit(limit)

    def _request_phone_start(self) -> None:
        if not self.phone_option.isChecked():
            self.operation_status.setText("请先勾选“采集手机号”")
            self.operation_status.show()
            return
        self.phone_start_requested.emit()

    def _show_phone_collection_guard(self) -> None:
        dialog = QMessageBox(self)
        dialog.setObjectName("phoneCollectionGuard")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle("采集方式提示")
        dialog.setText("请取消“采集手机号”后，再开始评论采集")
        dialog.setInformativeText(
            "“采集手机号”仅供“开始采集手机号”按钮使用。\n"
            "评论采集和手机号采集是两个独立流程，请先取消勾选。"
        )
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.setDefaultButton(QMessageBox.StandardButton.Ok)
        dialog.setMinimumWidth(470)
        dialog.setStyleSheet(
            "QMessageBox#phoneCollectionGuard { background: #f7f9fb; }"
            "QMessageBox#phoneCollectionGuard QLabel { color: #1f2d38; }"
            "QMessageBox#phoneCollectionGuard QLabel#qt_msgbox_label "
            "{ font-size: 15px; font-weight: 600; }"
            "QMessageBox#phoneCollectionGuard QLabel#qt_msgbox_informativelabel "
            "{ color: #63727d; font-size: 13px; line-height: 1.4; }"
            "QMessageBox#phoneCollectionGuard QPushButton "
            "{ min-width: 86px; min-height: 30px; padding: 0 18px; "
            "color: #ffffff; background: #2f7eaa; border: 0; border-radius: 5px; }"
            "QMessageBox#phoneCollectionGuard QPushButton:hover { background: #25698d; }"
        )
        dialog.exec()

    def set_queue(self, rows: List[Dict[str, object]]) -> None:
        selected = self.current_video_id()
        self._queue_rows = rows
        self.queue_title.setText("视频ID列表  |  {}".format(len(rows)))
        self.queue_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            aweme_id = str(row.get("aweme_id") or "")
            status = str(row.get("status") or "pending")
            labels = {"pending": "待采集", "collecting": "采集中", "completed": "已完成",
                      "failed": "失败", "paused": "暂停"}
            video_url = str(row.get("video_url") or "https://www.douyin.com/video/{}".format(aweme_id))
            for column, value in enumerate([
                str(row_index + 1), aweme_id, video_url, labels.get(status, status),
                str(row.get("comment_count") or 0),
            ]):
                item = QTableWidgetItem(value)
                if column == 3:
                    item.setToolTip(str(row.get("error_message") or labels.get(status, status)))
                if column == 1:
                    item.setData(Qt.ItemDataRole.UserRole, aweme_id)
                if column == 2:
                    item.setToolTip("双击在 Edge 中打开\n" + video_url)
                self.queue_table.setItem(row_index, column, item)
        target_row = next(
            (index for index, row in enumerate(rows) if row.get("aweme_id") == selected),
            0 if rows else -1,
        )
        if target_row >= 0:
            self.queue_table.selectRow(target_row)
        else:
            self.result_table.setRowCount(0)

    def _open_queue_video(self, row: int, column: int) -> None:
        item = self.queue_table.item(row, 2)
        if item and item.text().strip():
            QDesktopServices.openUrl(QUrl(item.text().strip()))

    def refresh_comments(self) -> None:
        self.set_comments(self._database.list_comments() if self._database else [])

    def current_video_id(self) -> str:
        row = self.queue_table.currentRow()
        if row < 0:
            return ""
        item = self.queue_table.item(row, 1)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def select_video(self, aweme_id: str) -> None:
        for row in range(self.queue_table.rowCount()):
            item = self.queue_table.item(row, 1)
            if item and item.data(Qt.ItemDataRole.UserRole) == aweme_id:
                self.queue_table.selectRow(row)
                self.queue_table.setCurrentCell(row, 1)
                self.refresh_comments()
                return

    def _queue_selection_changed(self, row: int, _column: int, *_args) -> None:
        aweme_id = self.current_video_id()
        if aweme_id:
            self.video_selected.emit(aweme_id)
        self.refresh_comments()

    def _request_remove_queue(self) -> None:
        rows = self.queue_table.selectionModel().selectedRows()
        ids = [str(self.queue_table.item(row.row(), 1).text()) for row in rows]
        if ids:
            self.queue_remove_requested.emit(ids)

    def _show_queue_context_menu(self, position) -> None:
        clicked = self.queue_table.indexAt(position)
        if clicked.isValid() and not self.queue_table.selectionModel().isRowSelected(
            clicked.row(), self.queue_table.rootIndex()
        ):
            self.queue_table.selectRow(clicked.row())
        menu = QMenu(self)
        open_video = menu.addAction("在 Edge 中打开")
        copy_link = menu.addAction("复制视频链接")
        menu.addSeparator()
        select_all = menu.addAction("全选")
        delete_selected = menu.addAction("删除选中")
        delete_selected.setEnabled(bool(self.queue_table.selectionModel().selectedRows()))
        delete_all = menu.addAction("全部删除")
        delete_all.setEnabled(self.queue_table.rowCount() > 0)
        action = menu.exec(self.queue_table.viewport().mapToGlobal(position))
        if action is open_video and clicked.isValid():
            row = clicked.row()
            item = self.queue_table.item(row, 2)
            if item:
                QDesktopServices.openUrl(QUrl(item.text().strip()))
        elif action is copy_link and clicked.isValid():
            item = self.queue_table.item(clicked.row(), 2)
            if item:
                QApplication.clipboard().setText(item.text().strip())
        elif action is select_all:
            self.queue_table.selectAll()
        elif action is delete_selected:
            self._request_remove_queue()
        elif action is delete_all:
            self.queue_remove_requested.emit([
                str(row.get("aweme_id") or "") for row in self._queue_rows
            ])

    def _show_comment_context_menu(self, position) -> None:
        clicked = self.result_table.indexAt(position)
        if clicked.isValid() and not self.result_table.selectionModel().isRowSelected(
            clicked.row(), self.result_table.rootIndex()
        ):
            self.result_table.selectRow(clicked.row())
        menu = QMenu(self)
        push_selected = menu.addAction("推送选中到私信任务")
        push_all = menu.addAction("推送当前结果到私信任务")
        push_selected.setEnabled(bool(self.result_table.selectionModel().selectedRows()))
        push_all.setEnabled(bool(self._comment_rows))
        menu.addSeparator()
        select_all = menu.addAction("全选")
        delete_selected = menu.addAction("删除选中")
        delete_selected.setEnabled(bool(self.result_table.selectionModel().selectedRows()))
        delete_all = menu.addAction("删除全部")
        delete_all.setEnabled(self.result_table.rowCount() > 0)
        action = menu.exec(self.result_table.viewport().mapToGlobal(position))
        if action is push_selected:
            self.private_message_requested.emit(self._selected_comment_rows())
        elif action is push_all:
            self.private_message_requested.emit(list(self._comment_rows))
        elif action is select_all:
            self.result_table.selectAll()
        elif action is delete_selected:
            selected = []
            for index in self.result_table.selectionModel().selectedRows():
                row = self.result_table.item(index.row(), 8)
                comment = self.result_table.item(index.row(), 2)
                if row and comment:
                    selected.append((str(row.data(Qt.ItemDataRole.UserRole) or row.text()),
                                     str(comment.data(Qt.ItemDataRole.UserRole) or "")))
            self.comments_delete_requested.emit(selected)
        elif action is delete_all:
            self.comments_delete_requested.emit("all")

    def _selected_comment_rows(self) -> List[Dict[str, object]]:
        selected_keys = set()
        for index in self.result_table.selectionModel().selectedRows():
            video_item = self.result_table.item(index.row(), 8)
            comment_item = self.result_table.item(index.row(), 2)
            if video_item and comment_item:
                selected_keys.add((
                    str(video_item.data(Qt.ItemDataRole.UserRole) or video_item.text()),
                    str(comment_item.data(Qt.ItemDataRole.UserRole) or ""),
                ))
        return [
            row for row in self._comment_rows
            if (str(row.get("aweme_id") or ""), str(row.get("comment_id") or "")) in selected_keys
        ]

    def set_comments(self, rows: List[Dict[str, object]]) -> None:
        self._comment_rows = rows
        self.apply_filters()

    def apply_filters(self) -> None:
        rows = list(self._comment_rows)
        sequence_by_key = {
            (str(row.get("aweme_id") or ""), str(row.get("comment_id") or "")): index
            for index, row in enumerate(self._comment_rows, start=1)
        }
        now = datetime.now().timestamp()
        time_filter = str(self.time_filter.currentData() or "all")
        if time_filter == "day":
            rows = [row for row in rows if int(row.get("create_time") or 0) >= now - 86400]
        elif time_filter == "week":
            rows = [row for row in rows if int(row.get("create_time") or 0) >= now - 604800]
        gender = self.gender_filter.currentText()
        if gender != "不限":
            rows = [row for row in rows if str(row.get("gender") or "未知") == gender]
        start_date = self.start_date_filter.text().strip()
        end_date = self.end_date_filter.text().strip()
        if start_date:
            rows = [row for row in rows if datetime.fromtimestamp(int(row.get("create_time") or 0)).strftime("%Y-%m-%d") >= start_date]
        if end_date:
            rows = [row for row in rows if datetime.fromtimestamp(int(row.get("create_time") or 0)).strftime("%Y-%m-%d") <= end_date]
        ip_text = self.ip_filter.text().strip().casefold()
        ip_terms = [
            term for term in re.split(r"[,，|、;；\s]+", ip_text) if term
        ]
        excluded_ip = self.exclude_ip_filter.text().strip().casefold()
        contains = self.contains_filter.text().strip().casefold()
        excludes = self.excludes_filter.text().strip().casefold()
        if ip_terms:
            rows = [
                row for row in rows
                if any(
                    term in str(row.get("ip_label") or "").casefold()
                    for term in ip_terms
                )
            ]
        if bool(self.phone_filter.currentData()):
            rows = [row for row in rows if str(row.get("phone_contact") or "").strip()]
        if excluded_ip:
            rows = [row for row in rows if excluded_ip not in str(row.get("ip_label") or "").casefold()]
        if contains:
            rows = [row for row in rows if contains in str(row.get("content") or "").casefold()]
        if excludes:
            rows = [row for row in rows if excludes not in str(row.get("content") or "").casefold()]
        self.result_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            timestamp = row.get("create_time") or 0
            try:
                created_label = datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m-%d %H:%M")
            except (TypeError, ValueError, OSError):
                created_label = ""
            values = (
                str(sequence_by_key.get((
                    str(row.get("aweme_id") or ""),
                    str(row.get("comment_id") or ""),
                ), row_index + 1)), created_label, str(row.get("content") or ""),
                str(row.get("nickname") or ""), str(row.get("unique_id") or ""),
                str(row.get("ip_label") or ""), str(row.get("profile_signature") or ""),
                str(row.get("phone_contact") or ""), str(row.get("aweme_id") or ""),
                str(row.get("parent_comment_id") or ""), str(row.get("root_comment_id") or ""),
                str(row.get("reply_id") or row.get("comment_id") or ""),
                str(row.get("reply_count") or 0), str(row.get("uid") or ""),
                str(row.get("gender") or "未知"),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 8:
                    item.setData(Qt.ItemDataRole.UserRole, str(row.get("aweme_id") or ""))
                if column == 2:
                    item.setData(Qt.ItemDataRole.UserRole, str(row.get("comment_id") or ""))
                self.result_table.setItem(row_index, column, item)

    def reset_filters(self) -> None:
        self.time_filter.setCurrentIndex(0)
        self.gender_filter.setCurrentIndex(0)
        self.phone_filter.setCurrentIndex(0)
        for widget in (self.start_date_filter, self.end_date_filter, self.ip_filter,
                       self.exclude_ip_filter, self.contains_filter, self.excludes_filter):
            widget.clear()
        self.apply_filters()

    def set_database(self, database: Database) -> None:
        self._database = database

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self.start_button.setVisible(not busy)
        self.phone_start_button.setVisible(not busy)
        self.phone_option.setEnabled(not busy)
        self.stop_button.setVisible(busy)
        self.refresh_button.setEnabled(not busy)
        if message:
            self.operation_status.setText(message)

    def begin_collection_logs(self, message: str = "评论采集已启动") -> None:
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


class OverviewPage(QWidget):
    open_accounts = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        heading = QLabel("采集流程运行状态")
        heading.setObjectName("pageTitle")
        subheading = QLabel("账号会话、关键词视频和公开评论分开运行。")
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
            "评论采集现已可从累计视频中单独启动；私信任务已进入目标预览和任务配置阶段。"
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


class PrivateMessageContentPage(QWidget):
    """Saved multi-line private-message template editor."""

    templates_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database = None
        self._template_id = ""
        self._saved_snapshot = ("", "")
        self._changing_template = False
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 18)
        root.setSpacing(10)
        title = QLabel("私信内容")
        title.setObjectName("pageTitle")
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title.setFixedHeight(28)
        subtitle = QLabel("配置可复用的多行私信模板，私信任务会直接调用已保存内容。")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        subtitle.setFixedHeight(22)
        root.addWidget(title)
        root.addWidget(subtitle)

        panel = QFrame()
        panel.setObjectName("panel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        panel.setMinimumHeight(300)
        panel.setMaximumHeight(330)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(7)

        template_row = QHBoxLayout()
        template_row.setSpacing(7)
        template_row.addWidget(QLabel("已保存模板"))
        self.template_combo = QComboBox()
        self.template_combo.addItem("选择模板", "")
        self.template_combo.currentIndexChanged.connect(self._load_selected)
        template_row.addWidget(self.template_combo, 1)
        self.new_button = QPushButton("新建模板")
        template_row.addWidget(self.new_button)
        layout.addLayout(template_row)

        name_row = QHBoxLayout()
        name_row.setSpacing(7)
        name_row.addWidget(QLabel("模板名称"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：首次联系")
        name_row.addWidget(self.name_input, 1)
        layout.addLayout(name_row)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("messageEditor")
        self.editor.setPlaceholderText("每行输入一条私信内容；发送时按行顺序轮换。")
        self.editor.setMinimumHeight(85)
        self.editor.setMaximumHeight(110)
        layout.addWidget(self.editor)
        self.content_metrics = QLabel("0 条有效消息 · 0 字")
        self.content_metrics.setObjectName("mutedLabel")
        layout.addWidget(self.content_metrics)

        emoji_row = QHBoxLayout()
        emoji_row.setSpacing(7)
        emoji_row.addWidget(QLabel("插入表情"))
        self.emoji_combo = QComboBox()
        for label, value in (("选择表情", ""), ("微笑", "🙂"), ("飞机", "✈️"), ("太阳", "☀️"), ("地球", "🌍"), ("庆祝", "🎉"), ("点赞", "👍"), ("爱心", "❤️")):
            self.emoji_combo.addItem(label, value)
        emoji_row.addWidget(self.emoji_combo)
        emoji_row.addWidget(QLabel("数量"))
        self.emoji_count = QSpinBox()
        self.emoji_count.setRange(1, 20)
        self.emoji_count.setValue(1)
        self.emoji_count.setFixedWidth(62)
        emoji_row.addWidget(self.emoji_count)
        self.insert_button = QPushButton("插入到当前行")
        self.insert_button.setObjectName("secondaryButton")
        self.insert_button.clicked.connect(self.insert_emoji)
        emoji_row.addWidget(self.insert_button)
        emoji_row.addStretch(1)
        layout.addLayout(emoji_row)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.save_button = QPushButton("保存模板")
        self.save_button.setObjectName("primaryButton")
        self.delete_button = QPushButton("删除模板")
        self.delete_button.setEnabled(False)
        actions.addWidget(self.save_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        self.status = QLabel("请选择模板或新建模板")
        self.status.setObjectName("mutedLabel")
        actions.addWidget(self.status)
        layout.addLayout(actions)
        self.name_input.textChanged.connect(self._update_dirty_status)
        self.editor.textChanged.connect(self._update_dirty_status)
        self.editor.textChanged.connect(self._update_content_metrics)
        hint = QLabel("每行一条私信，空行会忽略；模板保存后可在私信任务的消息模板中直接调用。")
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        root.addWidget(panel, 0)
        saved_panel = QFrame()
        saved_panel.setObjectName("panel")
        saved_layout = QVBoxLayout(saved_panel)
        saved_layout.setContentsMargins(14, 12, 14, 12)
        saved_layout.setSpacing(7)
        saved_title_row = QHBoxLayout()
        saved_title = QLabel("已保存模板")
        saved_title.setObjectName("panelTitle")
        saved_title_row.addWidget(saved_title)
        saved_title_row.addStretch(1)
        self.saved_template_count = QLabel("0 个")
        self.saved_template_count.setObjectName("mutedLabel")
        saved_title_row.addWidget(self.saved_template_count)
        saved_layout.addLayout(saved_title_row)
        self.saved_template_table = QTableWidget(0, 3)
        self.saved_template_table.setHorizontalHeaderLabels(["模板名称", "模板内容", "操作"])
        self.saved_template_table.verticalHeader().hide()
        self.saved_template_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.saved_template_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.saved_template_table.setAlternatingRowColors(True)
        self.saved_template_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.saved_template_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.saved_template_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.saved_template_table.setMinimumHeight(130)
        self.saved_template_table.setMaximumHeight(250)
        saved_layout.addWidget(self.saved_template_table)
        root.addWidget(saved_panel, 1)
        root.addStretch(1)
        self.new_button.clicked.connect(self.new_template)
        self.save_button.clicked.connect(self.save_template)
        self.delete_button.clicked.connect(self.delete_template)

    def set_database(self, database) -> None:
        self._database = database
        self.refresh_templates()

    def refresh_templates(self) -> None:
        if not self._database:
            return
        current = self._template_id
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("选择模板", "")
        for row in self._database.list_private_message_templates():
            self.template_combo.addItem(str(row.get("name") or ""), row)
        selected_index = 0
        for index in range(1, self.template_combo.count()):
            row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
            if str(row.get("id") or "") == current:
                selected_index = index
                break
        self.template_combo.setCurrentIndex(selected_index)
        self.template_combo.blockSignals(False)
        if not current:
            self._load_template_values("", "")
        self._render_saved_templates()

    def _current_snapshot(self) -> Tuple[str, str]:
        return (self.name_input.text().strip(), self.editor.toPlainText())

    def _is_dirty(self) -> bool:
        return self._current_snapshot() != self._saved_snapshot

    def _update_dirty_status(self, *_args) -> None:
        if self._changing_template:
            return
        if self._is_dirty():
            self.status.setText("有未保存的修改")

    def _update_content_metrics(self, *_args) -> None:
        content = self.editor.toPlainText()
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        placeholders = {
            match.group(1).strip()
            for match in re.finditer(r"\{([^{}]+)\}", content)
        }
        unsupported = sorted(placeholders - {"昵称", "抖音号", "UID"})
        unbalanced_braces = any(line.count("{") != line.count("}") for line in content.splitlines())
        text = "{} 条有效消息 · {} 字符".format(len(lines), len(content))
        if unsupported:
            text += " · 未识别变量：{}".format("、".join("{{{}}}".format(item) for item in unsupported))
        elif unbalanced_braces:
            text += " · 大括号不成对"
        self.content_metrics.setText(text)
        self.content_metrics.setProperty("validationWarning", bool(unsupported) or unbalanced_braces)
        self.content_metrics.style().unpolish(self.content_metrics)
        self.content_metrics.style().polish(self.content_metrics)

    def _confirm_pending_edits(self) -> bool:
        if not self._is_dirty():
            return True
        dialog = QMessageBox(self)
        dialog.setObjectName("templateUnsavedDialog")
        dialog.setWindowTitle("模板尚未保存")
        dialog.setText("当前模板有未保存的修改。要先保存再继续吗？")
        save_button = dialog.addButton("保存并继续", QMessageBox.ButtonRole.AcceptRole)
        discard_button = dialog.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = dialog.addButton("留在当前页", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel_button)
        dialog.setStyleSheet(
            "QMessageBox#templateUnsavedDialog { background: #f7f9fb; }"
            "QMessageBox#templateUnsavedDialog QLabel { color: #20313d; min-width: 300px; }"
            "QMessageBox#templateUnsavedDialog QPushButton { min-width: 96px; padding: 7px 10px; }"
        )
        dialog.exec()
        clicked = dialog.clickedButton()
        if clicked is save_button:
            self.save_template()
            return not self._is_dirty()
        return clicked is discard_button

    def _load_template_values(self, name: str, content: str) -> None:
        self._changing_template = True
        self.name_input.setText(name)
        self.editor.setPlainText(content)
        self._saved_snapshot = (name.strip(), content)
        self._changing_template = False
        self._update_content_metrics()

    def _render_saved_templates(self) -> None:
        if not self._database:
            return
        rows = self._database.list_private_message_templates()
        self.saved_template_count.setText("{} 个".format(len(rows)))
        self.saved_template_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            template_id = str(row.get("id") or "")
            name = str(row.get("name") or "")
            content = str(row.get("content") or "")
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(name)
            content_item = QTableWidgetItem(content)
            content_item.setToolTip(content)
            self.saved_template_table.setItem(index, 0, name_item)
            self.saved_template_table.setItem(index, 1, content_item)
            lines = max(1, content.count("\n") + 1)
            self.saved_template_table.setRowHeight(index, min(84, max(48, 20 * lines + 12)))
            button = QPushButton("使用此模板")
            button.setObjectName("secondaryButton")
            button.setFixedWidth(90)
            button.clicked.connect(
                lambda _checked=False, selected_id=template_id: self.use_saved_template(selected_id)
            )
            self.saved_template_table.setCellWidget(index, 2, button)

    def use_saved_template(self, template_id: str) -> None:
        if not self._database:
            return
        if str(template_id) != self._template_id and not self._confirm_pending_edits():
            return
        row = next((
            item for item in self._database.list_private_message_templates()
            if str(item.get("id") or "") == str(template_id)
        ), None)
        if not row:
            self.status.setText("模板已不存在，请刷新列表")
            self.refresh_templates()
            return
        self._template_id = str(row.get("id") or "")
        self._load_template_values(str(row.get("name") or ""), str(row.get("content") or ""))
        self.delete_button.setEnabled(True)
        self.template_combo.blockSignals(True)
        for index in range(1, self.template_combo.count()):
            item = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
            if str(item.get("id") or "") == self._template_id:
                self.template_combo.setCurrentIndex(index)
                break
        self.template_combo.blockSignals(False)
        self.status.setText("已载入模板，可直接编辑或保存")

    def _load_selected(self, index: int) -> None:
        if self._changing_template:
            return
        row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
        target_id = str(row.get("id") or "")
        if target_id != self._template_id and not self._confirm_pending_edits():
            self.template_combo.blockSignals(True)
            restore_index = next((
                item_index for item_index in range(self.template_combo.count())
                if str((self.template_combo.itemData(item_index, Qt.ItemDataRole.UserRole) or {}).get("id") or "") == self._template_id
            ), 0)
            self.template_combo.setCurrentIndex(restore_index)
            self.template_combo.blockSignals(False)
            return
        # Saving during the guard refreshes the combo; restore the requested
        # selection before applying the target row that triggered this change.
        selected_id = str(
            (self.template_combo.currentData(Qt.ItemDataRole.UserRole) or {}).get("id") or ""
        )
        if target_id != selected_id:
            self.template_combo.blockSignals(True)
            requested_index = next((
                item_index for item_index in range(self.template_combo.count())
                if str((self.template_combo.itemData(item_index, Qt.ItemDataRole.UserRole) or {}).get("id") or "") == target_id
            ), -1)
            if requested_index >= 0:
                self.template_combo.setCurrentIndex(requested_index)
            self.template_combo.blockSignals(False)
        if not row:
            self._template_id = ""
            self._load_template_values("", "")
            self.delete_button.setEnabled(False)
            self.status.setText("请选择模板或新建模板")
            return
        self._template_id = str(row.get("id") or "")
        self._load_template_values(str(row.get("name") or ""), str(row.get("content") or ""))
        self.delete_button.setEnabled(bool(self._template_id))
        self.status.setText("已加载模板")

    def new_template(self) -> None:
        if not self._confirm_pending_edits():
            return
        self._template_id = ""
        self.template_combo.blockSignals(True)
        self.template_combo.setCurrentIndex(0)
        self.template_combo.blockSignals(False)
        self._load_template_values("", "")
        self.delete_button.setEnabled(False)
        self.status.setText("请输入名称和多行内容")

    def save_template(self) -> None:
        if not self._database:
            return
        try:
            self._template_id = self._database.save_private_message_template(
                self.name_input.text(), self.editor.toPlainText(), self._template_id
            )
        except ValueError as error:
            self.status.setText(str(error))
            return
        saved = next((
            row for row in self._database.list_private_message_templates()
            if str(row.get("id") or "") == self._template_id
        ), None)
        if saved:
            self._load_template_values(str(saved.get("name") or ""), str(saved.get("content") or ""))
        self.status.setText("模板已保存")
        self.delete_button.setEnabled(True)
        self.refresh_templates()
        self.templates_changed.emit()

    def delete_template(self) -> None:
        if self._database and self._template_id:
            dialog = QMessageBox(self)
            dialog.setObjectName("deleteTemplateDialog")
            dialog.setWindowTitle("删除模板")
            dialog.setText("确定删除模板“{}”吗？此操作不可撤销。".format(self.name_input.text().strip()))
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            dialog.setStyleSheet(
                "QMessageBox#deleteTemplateDialog { background: #f7f9fb; }"
                "QMessageBox#deleteTemplateDialog QLabel { color: #20313d; min-width: 280px; }"
                "QMessageBox#deleteTemplateDialog QPushButton { min-width: 82px; padding: 7px 10px; }"
            )
            if dialog.exec() != QMessageBox.StandardButton.Yes:
                return
            self._database.delete_private_message_template(self._template_id)
            self.status.setText("模板已删除")
            # Deleting a template explicitly also discards its unsaved local edits.
            self._saved_snapshot = self._current_snapshot()
            self.new_template()
            self.refresh_templates()
            self.templates_changed.emit()

    def insert_emoji(self) -> None:
        emoji = str(self.emoji_combo.currentData() or "")
        if not emoji:
            self.status.setText("请先选择表情")
            return
        cursor = self.editor.textCursor()
        cursor.insertText(" ".join([emoji] * self.emoji_count.value()))
        self.editor.setTextCursor(cursor)


class PrivateMessagePage(QWidget):
    """Private-message task design surface.

    The page follows a direct flow: choose targets and a saved template, configure
    the rate limits, then start. The transport runner is deliberately kept behind these controls so
    the page never presents a preview as a sent message.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database = None
        self._targets: List[Dict[str, object]] = []
        self._send_plan: List[Dict[str, object]] = []
        self._last_push_stats = {"input": 0, "duplicates": 0, "filtered": 0, "pushed": 0}

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 18)
        root.setSpacing(10)

        heading = QLabel("私信任务")
        heading.setObjectName("pageTitle")
        heading.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        heading.setFixedHeight(28)
        subtitle = QLabel("从已采集结果中选择目标，配置模板与发送参数后启动。")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        subtitle.setFixedHeight(22)
        root.addWidget(heading)
        root.addWidget(subtitle)

        body = QHBoxLayout()
        body.setSpacing(12)

        config_panel = QFrame()
        config_panel.setObjectName("panel")
        config_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        config_panel.setMinimumHeight(66)
        config_panel.setMaximumHeight(78)
        config_layout = QVBoxLayout(config_panel)
        config_layout.setContentsMargins(14, 10, 14, 10)
        config_layout.setSpacing(6)

        self.parameters_dialog = QDialog(self)
        self.parameters_dialog.setWindowTitle("私信任务参数")
        self.parameters_dialog.setModal(True)
        self.parameters_dialog.setMinimumWidth(560)
        dialog_layout = QVBoxLayout(self.parameters_dialog)
        dialog_layout.setContentsMargins(20, 18, 20, 16)
        dialog_layout.setSpacing(12)
        config_title = QLabel("任务参数")
        config_title.setObjectName("panelTitle")
        dialog_layout.addWidget(config_title)
        self.source_combo = QComboBox()
        self.source_combo.addItem("评论采集结果", "comments")
        self.source_combo.setVisible(False)
        template_row = QHBoxLayout()
        template_row.setSpacing(7)
        template_row.addWidget(QLabel("消息模板"))
        self.template_combo = QComboBox()
        self.template_combo.addItem("未配置模板", "")
        self.template_combo.currentIndexChanged.connect(self._template_changed)
        self.template_combo.setFixedWidth(148)
        template_row.addWidget(self.template_combo)
        template_row.addSpacing(5)
        template_row.addWidget(QLabel("单账号上限"))
        self.account_limit = QSpinBox()
        self.account_limit.setRange(0, 99999)
        self.account_limit.setSpecialValueText("不限")
        self.account_limit.setValue(20)
        self.account_limit.setFixedWidth(66)
        self.account_limit.setSuffix(" 条")
        template_row.addWidget(self.account_limit)
        template_row.addSpacing(5)
        template_row.addWidget(QLabel("全局上限"))
        self.global_limit = QSpinBox()
        self.global_limit.setRange(0, 999999)
        self.global_limit.setSpecialValueText("不限")
        self.global_limit.setValue(0)
        self.global_limit.setFixedWidth(78)
        self.global_limit.setSuffix(" 条")
        template_row.addWidget(self.global_limit)
        template_row.addSpacing(5)
        template_row.addWidget(QLabel("间隔（秒）"))
        self.interval_min_seconds = QSpinBox()
        self.interval_min_seconds.setRange(1, 86400)
        self.interval_min_seconds.setValue(30)
        self.interval_min_seconds.setFixedWidth(82)
        template_row.addWidget(self.interval_min_seconds)
        template_row.addWidget(QLabel("–"))
        self.interval_max_seconds = QSpinBox()
        self.interval_max_seconds.setRange(1, 86400)
        self.interval_max_seconds.setValue(120)
        self.interval_max_seconds.setFixedWidth(82)
        template_row.addWidget(self.interval_max_seconds)
        self.interval_min_seconds.valueChanged.connect(
            lambda value: self.interval_max_seconds.setMinimum(value)
        )
        self.interval_max_seconds.valueChanged.connect(
            lambda value: self.interval_min_seconds.setMaximum(value)
        )
        template_row.addStretch(1)
        dialog_layout.addLayout(template_row)

        limits_row = QHBoxLayout()
        limits_row.setSpacing(6)
        self.skip_sent = _TickCheckBox("跳过已发送目标")
        self.skip_sent.setChecked(True)
        limits_row.addWidget(self.skip_sent)
        self.start_task_button = QPushButton("启动任务")
        self.start_task_button.setObjectName("primaryButton")
        self.start_task_button.setEnabled(True)
        self.pause_task_button = QPushButton("暂停")
        self.pause_task_button.setEnabled(False)
        self.stop_task_button = QPushButton("停止")
        self.stop_task_button.setEnabled(False)
        for button, width in (
            (self.start_task_button, 78),
            (self.pause_task_button, 54),
            (self.stop_task_button, 54),
        ):
            button.setFixedWidth(width)
        self.operation_status = QLabel("等待加载目标")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setWordWrap(True)
        self.operation_status.setMinimumWidth(0)
        self.operation_status.hide()
        self.save_params_button = QPushButton("保存参数")
        self.save_params_button.setObjectName("secondaryButton")
        self.save_params_button.setFixedWidth(72)
        self.close_params_button = QPushButton("完成")
        self.close_params_button.setObjectName("primaryButton")
        self.close_params_button.setFixedWidth(72)
        parameter_actions = QHBoxLayout()
        parameter_actions.addStretch(1)
        parameter_actions.addWidget(self.save_params_button)
        parameter_actions.addWidget(self.close_params_button)

        actions_title = QLabel("附加动作及概率")
        actions_title.setObjectName("panelTitle")
        dialog_layout.addWidget(actions_title)
        actions_grid = QGridLayout()
        actions_grid.setHorizontalSpacing(12)
        actions_grid.setVerticalSpacing(8)
        self.follow_option = _TickCheckBox("关注目标")
        self.like_option = _TickCheckBox("点赞来源视频")
        self.favorite_option = _TickCheckBox("收藏来源视频")
        self.follow_probability = self._probability_slider()
        self.like_probability = self._probability_slider()
        self.favorite_probability = self._probability_slider()
        for row, (option, slider) in enumerate((
            (self.follow_option, self.follow_probability),
            (self.like_option, self.like_probability),
            (self.favorite_option, self.favorite_probability),
        )):
            value_label = QLabel("10%")
            value_label.setMinimumWidth(40)
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            slider.valueChanged.connect(lambda value, label=value_label: label.setText("{}%".format(value)))
            slider.setEnabled(False)
            option.toggled.connect(slider.setEnabled)
            actions_grid.addWidget(option, row, 0)
            actions_grid.addWidget(slider, row, 1)
            actions_grid.addWidget(value_label, row, 2)
            setattr(self, "{}_probability_label".format(("follow", "like", "favorite")[row]), value_label)
        dialog_layout.addLayout(actions_grid)
        dialog_layout.addWidget(self.skip_sent)
        dialog_layout.addLayout(parameter_actions)

        top_actions = QHBoxLayout()
        self.configure_params_button = QPushButton("配置参数")
        self.configure_params_button.setObjectName("secondaryButton")
        self.configure_params_button.setFixedWidth(88)
        self.template_summary = QLabel("未选择模板")
        self.template_summary.setObjectName("mutedLabel")
        top_actions.addWidget(self.template_summary)
        top_actions.addStretch(1)
        top_actions.addWidget(self.configure_params_button)
        for button, width in (
            (self.start_task_button, 78),
            (self.pause_task_button, 54),
            (self.stop_task_button, 54),
        ):
            button.setFixedWidth(width)
            top_actions.addWidget(button)
        config_layout.addLayout(top_actions)
        body.addWidget(config_panel, 1)
        root.addLayout(body, 0)

        target_panel = QFrame()
        target_panel.setObjectName("panel")
        target_layout = QVBoxLayout(target_panel)
        target_layout.setContentsMargins(12, 10, 12, 12)
        target_title_row = QHBoxLayout()
        target_title = QLabel("目标预览")
        target_title.setObjectName("panelTitle")
        target_title_row.addWidget(target_title)
        target_title_row.addStretch(1)
        self.target_count_label = QLabel("0 个目标")
        self.target_count_label.setObjectName("mutedLabel")
        target_title_row.addWidget(self.target_count_label)
        target_layout.addLayout(target_title_row)
        self.target_table = QTableWidget(0, 9)
        self.target_table.setHorizontalHeaderLabels(
            ["序号", "评论用户", "抖音号", "UID", "来源视频", "发送账号", "发送时间", "状态", "去重键"]
        )
        self.target_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.target_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.target_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.target_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.target_table.verticalHeader().hide()
        self.target_table.setAlternatingRowColors(True)
        self.target_table.horizontalHeader().setStretchLastSection(True)
        for column, width in {0: 48, 1: 140, 2: 120, 3: 140, 4: 130, 5: 120, 6: 145, 7: 82}.items():
            self.target_table.setColumnWidth(column, width)
        target_layout.addWidget(self.target_table, 1)
        root.addWidget(target_panel, 1)

        self.source_combo.currentIndexChanged.connect(lambda _index: self.load_targets())
        self.target_table.customContextMenuRequested.connect(self._target_context_menu)
        self.start_task_button.clicked.connect(self.start_task)
        self.save_params_button.clicked.connect(self.save_task_parameters)
        self.close_params_button.clicked.connect(self.parameters_dialog.accept)
        self.configure_params_button.clicked.connect(
            lambda: self.parameters_dialog.exec()
        )
        self.pause_task_button.clicked.connect(self.pause_task)
        self.stop_task_button.clicked.connect(self.stop_task)
        self.refresh_templates()
        self._restore_task_parameters()

    @staticmethod
    def _probability_slider() -> QSlider:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(10)
        slider.setMinimumWidth(220)
        slider.setTickPosition(QSlider.TickPosition.NoTicks)
        return slider

    def _task_settings(self) -> QSettings:
        return QSettings("LocalTools", "DataOperationsConsole")

    def _restore_task_parameters(self) -> None:
        settings = self._task_settings()
        self.account_limit.setValue(int(settings.value("private_message/account_limit", 20)))
        self.global_limit.setValue(int(settings.value("private_message/global_limit", 0)))
        minimum = int(settings.value("private_message/interval_min_seconds", 30))
        maximum = int(settings.value("private_message/interval_max_seconds", 120))
        if maximum < minimum:
            maximum = minimum
        self.interval_min_seconds.setValue(minimum)
        self.interval_max_seconds.setValue(maximum)
        self.skip_sent.setChecked(settings.value("private_message/skip_sent", True, type=bool))
        for key, option, probability in (
            ("follow", self.follow_option, self.follow_probability),
            ("like", self.like_option, self.like_probability),
            ("favorite", self.favorite_option, self.favorite_probability),
        ):
            option.setChecked(settings.value("private_message/{}_enabled".format(key), False, type=bool))
            probability.setValue(int(settings.value("private_message/{}_probability".format(key), 10)))

    def save_task_parameters(self) -> None:
        settings = self._task_settings()
        settings.setValue("private_message/account_limit", self.account_limit.value())
        settings.setValue("private_message/global_limit", self.global_limit.value())
        settings.setValue("private_message/interval_min_seconds", self.interval_min_seconds.value())
        settings.setValue("private_message/interval_max_seconds", self.interval_max_seconds.value())
        settings.setValue("private_message/skip_sent", self.skip_sent.isChecked())
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        if isinstance(template, dict) and str(template.get("id") or "").strip():
            settings.setValue("private_message/template_id", str(template.get("id")))
        for key, option, probability in (
            ("follow", self.follow_option, self.follow_probability),
            ("like", self.like_option, self.like_probability),
            ("favorite", self.favorite_option, self.favorite_probability),
        ):
            settings.setValue("private_message/{}_enabled".format(key), option.isChecked())
            settings.setValue("private_message/{}_probability".format(key), probability.value())
        settings.sync()
        if self.window() and hasattr(self.window(), "statusBar"):
            self.window().statusBar().showMessage("私信任务参数已保存", 4000)

    def set_database(self, database) -> None:
        self._database = database
        self.refresh_templates()
        self.load_targets()

    def refresh_templates(self) -> None:
        if not self._database:
            return
        selected = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        selected_id = str(selected.get("id") or "") if isinstance(selected, dict) else ""
        if not selected_id:
            selected_id = str(self._task_settings().value("private_message/template_id", "") or "")
        rows = self._database.list_private_message_templates()
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("未配置模板", "")
        for row in rows:
            self.template_combo.addItem(str(row.get("name") or ""), row)
        index = next((
            item_index for item_index in range(1, self.template_combo.count())
            if str((self.template_combo.itemData(item_index, Qt.ItemDataRole.UserRole) or {}).get("id") or "") == selected_id
        ), -1)
        self.template_combo.setCurrentIndex(index if index >= 0 else 0)
        self.template_combo.blockSignals(False)
        self._template_changed(self.template_combo.currentIndex())

    def _template_changed(self, index: int) -> None:
        row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole)
        if not isinstance(row, dict):
            self._task_settings().remove("private_message/template_id")
            self.template_summary.setText("未选择模板")
            self.template_summary.setToolTip("")
            return
        self._task_settings().setValue(
            "private_message/template_id", str(row.get("id") or "")
        )
        lines = self._lines_from_content(str(row.get("content") or ""))
        name = str(row.get("name") or "未命名模板")
        self.template_summary.setText("{} · {} 条消息".format(name, len(lines)))
        self.template_summary.setToolTip("所选模板：{}，{} 条消息".format(name, len(lines)))

    def _set_status(self, message: str) -> None:
        self.operation_status.setText(message)

    def message_lines(self) -> List[str]:
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        content = str(template.get("content") or "") if isinstance(template, dict) else ""
        return self._lines_from_content(content)

    @staticmethod
    def _lines_from_content(content: str) -> List[str]:
        return [line.strip() for line in content.splitlines() if line.strip()]

    def pause_task(self) -> None:
        self._set_status("当前仅完成发送队列预分配，没有正在运行的发送进程。")

    def stop_task(self) -> None:
        self._set_status("当前没有运行中的发送进程；目标与模板均已保留。")

    def load_targets(self) -> None:
        if not self._database:
            self._set_status("数据库尚未就绪")
            return
        self._targets = [dict(row) for row in self._database.list_private_message_targets()]
        self._render_targets()
        self._set_status("已加载 {} 个评论用户目标".format(len(self._targets)))

    def push_comments(self, rows: Sequence[Dict[str, object]]) -> int:
        existing_strong_keys = set()
        existing_name_fallbacks = set()
        for item in self._targets:
            stable = {
                str(item.get(field) or "").strip()
                for field in ("dedup_key", "uid", "unique_id")
                if str(item.get(field) or "").strip()
            }
            if str(item.get("uid") or "").strip() or str(item.get("unique_id") or "").strip():
                existing_strong_keys.update(stable)
            else:
                existing_name_fallbacks.add(str(item.get("nickname") or "").strip())
        added = 0
        duplicate_count = 0
        incoming_strong_keys = set()
        incoming_name_fallbacks = set()
        new_targets: List[Dict[str, object]] = []
        for row in rows:
            sec_uid = str(row.get("sec_uid") or "").strip()
            uid = str(row.get("uid") or "").strip()
            unique_id = str(row.get("unique_id") or "").strip()
            nickname = str(row.get("nickname") or "").strip()
            key = sec_uid or uid or unique_id or nickname
            if not key:
                continue
            strong_keys = {value for value in (sec_uid, uid, unique_id) if value}
            duplicate = bool(strong_keys.intersection(existing_strong_keys | incoming_strong_keys))
            if not strong_keys and nickname:
                duplicate = nickname in existing_name_fallbacks or nickname in incoming_name_fallbacks
            if duplicate:
                duplicate_count += 1
                continue
            target = {
                "nickname": nickname,
                "unique_id": unique_id,
                "uid": uid,
                "aweme_id": str(row.get("aweme_id") or ""),
                "status": "待发送",
                "dedup_key": key,
            }
            new_targets.append(target)
            if strong_keys:
                incoming_strong_keys.update(strong_keys)
            elif nickname:
                incoming_name_fallbacks.add(nickname)
            added += 1
        self._targets.extend(new_targets)
        if self._database and new_targets:
            self._database.upsert_private_message_targets(new_targets)
        self._last_push_stats = {
            "input": len(rows),
            "duplicates": duplicate_count,
            "filtered": duplicate_count,
            "pushed": added,
        }
        self._render_targets()
        self._set_status(
            "推送完成：收到 {} 条，重复 {} 条，已过滤 {} 条，成功推送 {} 条。".format(
                len(rows), duplicate_count, duplicate_count, added
            )
        )
        return added

    def preview_targets(self) -> None:
        if not self._targets:
            self.load_targets()
        self._set_status("目标预览完成：可新增 {} 个，重复目标已合并。".format(len(self._targets)))

    def _render_targets(self) -> None:
        self.target_table.setRowCount(len(self._targets))
        status_counts: Dict[str, int] = {}
        for index, row in enumerate(self._targets, start=1):
            status = str(row.get("status") or "待发送")
            status_counts[status] = status_counts.get(status, 0) + 1
            values = (
                str(index), str(row.get("nickname") or ""),
                str(row.get("unique_id") or ""), str(row.get("uid") or ""),
                str(row.get("aweme_id") or ""), str(row.get("sender_account") or "—"),
                str(row.get("sent_at") or "—"), str(row.get("status") or "待发送"),
                str(row.get("dedup_key") or ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.target_table.setItem(index - 1, column, item)
        self.target_count_label.setText(
            "{} 个目标  ·  待发送 {}  ·  已分配 {}  ·  已发送 {}  ·  失败 {}".format(
                len(self._targets),
                status_counts.get("待发送", 0),
                status_counts.get("已分配（未发送）", 0),
                status_counts.get("已发送", 0),
                status_counts.get("发送失败", 0) + status_counts.get("失败", 0),
            )
        )

    @staticmethod
    def _unknown_template_placeholders(lines: Sequence[str]) -> List[str]:
        supported = {"昵称", "抖音号", "UID"}
        found = {
            match.group(1).strip()
            for line in lines
            for match in re.finditer(r"\{([^{}]+)\}", line)
            if match.group(1).strip() not in supported
        }
        return sorted(found)

    @staticmethod
    def _has_unbalanced_template_braces(lines: Sequence[str]) -> bool:
        return any(line.count("{") != line.count("}") for line in lines)

    def start_task(self) -> None:
        self._send_plan = []
        self.pause_task_button.setEnabled(False)
        self.stop_task_button.setEnabled(False)
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        template_id = str(template.get("id") or "").strip() if isinstance(template, dict) else ""
        saved_template = next((
            row for row in self._database.list_private_message_templates()
            if str(row.get("id") or "") == template_id
        ), None) if self._database and template_id else None
        saved_lines = self._lines_from_content(
            str(saved_template.get("content") or "") if saved_template else ""
        )
        if not saved_template or not saved_lines:
            show_floating_toast(self, "请先选择已保存且内容有效的私信模板")
            self._set_status("启动检查未通过：请在私信内容中保存至少一条非空消息。")
            return
        unknown_placeholders = self._unknown_template_placeholders(saved_lines)
        if unknown_placeholders:
            self._set_status(
                "模板包含不支持的占位符：{}。支持：{{昵称}}、{{抖音号}}、{{UID}}。".format(
                    "、".join("{{{}}}".format(value) for value in unknown_placeholders)
                )
            )
            return
        if self._has_unbalanced_template_braces(saved_lines):
            self._set_status("模板中存在未配对的大括号，请修正后再启动。")
            return
        if self.template_combo.currentData(Qt.ItemDataRole.UserRole) != saved_template:
            index = self.template_combo.findData(saved_template, Qt.ItemDataRole.UserRole)
            if index >= 0:
                self.template_combo.setItemData(index, saved_template, Qt.ItemDataRole.UserRole)
                if index == self.template_combo.currentIndex():
                    self._template_changed(index)
        if not self._targets:
            self.load_targets()
        if not self._targets:
            self._set_status("当前没有可用目标，请先从评论采集推送用户。")
            return
        if self.interval_min_seconds.value() > self.interval_max_seconds.value():
            self._set_status("发送间隔范围无效，请检查最小值和最大值。")
            return
        valid_accounts = [
            account for account in self._database.list_accounts()
            if account.session_status == SessionStatus.VALID.value
        ] if self._database else []
        if not valid_accounts:
            self._set_status("没有有效登录账号，请先在账号管理中校验会话。")
            return
        eligible_targets = [
            target for target in self._targets
            if not (self.skip_sent.isChecked() and str(target.get("status") or "") == "已发送")
        ]
        if not eligible_targets:
            self._set_status("启动检查未通过：目标均已发送，或已被“跳过已发送目标”排除。")
            return
        self.save_task_parameters()
        self._prepare_target_assignments(valid_accounts)
        self._send_plan = self.build_send_plan()
        assigned = sum(1 for row in self._targets if row.get("sender_account"))
        unassigned = len(self._targets) - assigned
        self._set_status(
            "账号轮询分配完成：{} 个有效账号，已分配 {} 个目标{}。"
            "已生成 {} 条发送计划；当前不会发送消息或执行关注/点赞/收藏。".format(
                len(valid_accounts), assigned,
                "、{} 个目标因全局/单账号上限未分配".format(unassigned) if unassigned else "",
                len(self._send_plan),
            )
        )

    def build_send_plan(self) -> List[Dict[str, object]]:
        """Build the deterministic queue consumed by a future browser sender."""
        lines = self.message_lines()
        if not lines:
            return []
        plan: List[Dict[str, object]] = []
        for target in self._targets:
            if not target.get("sender_account"):
                continue
            if self.skip_sent.isChecked() and str(target.get("status") or "") == "已发送":
                continue
            sequence = len(plan)
            message = lines[sequence % len(lines)]
            for marker, value in (
                ("{昵称}", target.get("nickname") or ""),
                ("{抖音号}", target.get("unique_id") or ""),
                ("{UID}", target.get("uid") or ""),
            ):
                message = message.replace(marker, str(value))
            plan.append({
                "sequence": sequence + 1,
                "dedup_key": str(target.get("dedup_key") or ""),
                "sender_account": str(target.get("sender_account") or ""),
                "message": message,
                "aweme_id": str(target.get("aweme_id") or ""),
                "actions": {
                    "follow": self.follow_probability.value() if self.follow_option.isChecked() else 0,
                    "like": self.like_probability.value() if self.like_option.isChecked() else 0,
                    "favorite": self.favorite_probability.value() if self.favorite_option.isChecked() else 0,
                },
            })
        return plan

    def _prepare_target_assignments(self, valid_accounts: Sequence[object]) -> None:
        """Preview a fair account rotation while honoring per-account and global caps."""
        accounts = list(valid_accounts)
        names = [
            str(getattr(account, "nickname", "") or getattr(account, "display_name", "账号"))
            for account in accounts
        ]
        account_limit = self.account_limit.value()
        global_limit = self.global_limit.value()
        per_account_counts = [0 for _ in accounts]
        assigned = 0
        settings = self._task_settings()
        cursor = int(settings.value("private_message/account_rotation_index", 0)) % len(accounts)
        skip_sent = self.skip_sent.isChecked()
        for target in self._targets:
            if skip_sent and str(target.get("status") or "") == "已发送":
                continue
            target["sender_account"] = ""
            target["sent_at"] = ""
            target["status"] = "未分配（超出上限）"
        for target in self._targets:
            if skip_sent and str(target.get("status") or "") == "已发送":
                continue
            if global_limit and assigned >= global_limit:
                break
            searched = 0
            selected = None
            while searched < len(accounts):
                candidate = cursor % len(accounts)
                cursor += 1
                searched += 1
                if account_limit == 0 or per_account_counts[candidate] < account_limit:
                    selected = candidate
                    break
            if selected is None:
                break
            target["sender_account"] = names[selected]
            target["status"] = "已分配（未发送）"
            per_account_counts[selected] += 1
            assigned += 1
        if assigned:
            settings.setValue("private_message/account_rotation_index", cursor % len(accounts))
            settings.sync()
        if self._database:
            self._database.update_private_message_targets(self._targets)
        self._render_targets()

    def _target_context_menu(self, position) -> None:
        menu = QMenu(self)
        select_all = menu.addAction("全选目标")
        delete_selected = menu.addAction("删除选中目标")
        delete_all = menu.addAction("删除全部目标")
        action = menu.exec(self.target_table.viewport().mapToGlobal(position))
        if action is select_all:
            self.target_table.selectAll()
        elif action is delete_selected:
            self.remove_selected_targets()
        elif action is delete_all:
            self.remove_all_targets()

    def remove_selected_targets(self) -> None:
        selected_rows = sorted(
            {index.row() for index in self.target_table.selectionModel().selectedRows()},
            reverse=True,
        )
        if not selected_rows:
            self._set_status("请先选择要删除的目标")
            return
        keys = [str(self._targets[index].get("dedup_key") or "") for index in selected_rows]
        if self._database:
            self._database.delete_private_message_targets(keys)
        for index in selected_rows:
            del self._targets[index]
        self._render_targets()
        self._set_status("已删除 {} 个目标，其他目标保留。".format(len(selected_rows)))

    def remove_all_targets(self) -> None:
        count = len(self._targets)
        if not count:
            self._set_status("当前没有可删除的私信目标。")
            return
        if not self._confirm_delete_all_targets(count):
            self._set_status("已取消删除，私信目标保持不变。")
            return
        if self._database:
            self._database.delete_private_message_targets()
        self._targets.clear()
        self._render_targets()
        self._set_status("已删除全部 {} 个私信目标。".format(count))

    def _confirm_delete_all_targets(self, count: int) -> bool:
        dialog = QMessageBox(self)
        dialog.setObjectName("deletePrivateTargetsDialog")
        dialog.setWindowTitle("删除全部目标")
        dialog.setText("确定删除全部 {} 个私信目标吗？此操作不可撤销。".format(count))
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        dialog.setStyleSheet(
            "QMessageBox#deletePrivateTargetsDialog { background: #f7f9fb; }"
            "QMessageBox#deletePrivateTargetsDialog QLabel { color: #20313d; min-width: 300px; }"
            "QMessageBox#deletePrivateTargetsDialog QPushButton { min-width: 82px; padding: 7px 10px; }"
        )
        return dialog.exec() == QMessageBox.StandardButton.Yes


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
    def __init__(self, parent=None, draggable: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("collectionLogPanel")
        self.setMinimumWidth(360)
        self.setFixedHeight(220)
        self._draggable = draggable
        self._count = 0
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
        self.count_label = QLabel("| 0")
        self.count_label.setObjectName("collectionLogCount")
        self.auto_scroll = QCheckBox("自动滚动")
        self.auto_scroll.setChecked(True)
        self.clear_button = QPushButton("清空")
        for button in (self.clear_button,):
            button.setObjectName("collectionLogButton")
            button.setFixedHeight(24)
        header.addWidget(self.title_label)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(self.auto_scroll)
        header.addWidget(self.clear_button)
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
        # Kept as hidden compatibility controls for older integrations.  The
        # visible log header intentionally has no collapse or close actions.
        self.toggle_button = QPushButton("收起", self)
        self.toggle_button.hide()
        self.close_button = QPushButton("关闭", self)
        self.close_button.hide()
        self.close_button.clicked.connect(self.hide)
        self.hide()

    def append(self, message: str) -> None:
        message = self._sanitize_message(str(message or ""))
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
        lowered = message.lower()
        if any(word in lowered for word in ("失败", "错误", "异常", "error", "failed")):
            color, level = "#d84a4a", "异常"
        elif any(word in message for word in ("验证", "等待")):
            color, level = "#b47a00", "警告"
        else:
            color = "#2f9e62" if self._count % 2 == 0 else "#b47a00"
            level = "进度" if any(word in message for word in ("新增", "完成", "成功", "已收到")) else "信息"
        formatted = escape(message)
        self.output.append(
            '<span style="color:#718792">{}</span> '
            '<span style="color:{}">{}</span> '
            '<span style="color:{}">{}</span>'.format(
                timestamp, color, level, color, formatted
            )
        )
        self._count += 1
        self.count_label.setText("| {}".format(self._count))
        if self.auto_scroll.isChecked():
            self.output.verticalScrollBar().setValue(
                self.output.verticalScrollBar().maximum()
            )

    @staticmethod
    def _sanitize_message(message: str) -> str:
        """Hide internal user identifiers while retaining useful progress details."""
        hidden = "已隐藏"
        message = re.sub(
            r"((?:sec[_ -]?uid|uid)\s*[:：]?\s*)[A-Za-z0-9_.:-]{6,}",
            lambda match: match.group(1) + hidden,
            message,
            flags=re.IGNORECASE,
        )
        message = re.sub(
            r"(用户(?:简介回填)?\s*[:：]?\s*)[A-Za-z0-9_.:-]{8,}",
            lambda match: match.group(1) + hidden,
            message,
        )
        return message

    def clear(self) -> None:
        self.output.clear()
        self._count = 0
        self.count_label.setText("| 0")

    def eventFilter(self, watched, event) -> bool:
        if self._draggable and watched in (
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
    push_all_requested = Signal()
    push_new_requested = Signal()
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

    def show_toast(self, message: str) -> None:
        show_floating_toast(self, message)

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
        menu.addSeparator()
        push_all_action = menu.addAction("推送全部到评论采集")
        push_new_action = menu.addAction("推送新视频到评论采集")
        menu.addSeparator()
        delete_selected_action = menu.addAction("删除选中结果")
        delete_all_action = menu.addAction("删除全部结果")
        select_all_action.setEnabled(self.result_table.rowCount() > 0)
        delete_selected_action.setEnabled(bool(selected_rows))
        delete_all_action.setEnabled(self.result_table.rowCount() > 0)
        chosen = menu.exec(self.result_table.viewport().mapToGlobal(position))
        if chosen == select_all_action:
            self.result_table.selectAll()
        elif chosen == push_all_action:
            self.push_all_requested.emit()
        elif chosen == push_new_action:
            self.push_new_requested.emit()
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
    comment_batch_saved = Signal(str)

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
        self._pending_comment_verification: Optional[str] = None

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
        self.comment_page = CommentCollectionPage()
        self.comment_page.set_database(database)
        self.private_message_page = PrivateMessagePage()
        self.private_message_page.set_database(database)
        self.private_message_content_page = PrivateMessageContentPage()
        self.private_message_content_page.set_database(database)
        pages: List[Tuple[str, QWidget]] = [
            ("概览", self.overview_page),
            ("账号管理", self.accounts_page),
            ("视频采集", self.video_page),
            ("评论采集", self.comment_page),
            ("私信任务", self.private_message_page),
            ("私信内容", self.private_message_content_page),
            ("任务中心", PlaceholderPage("任务中心", "后续阶段实现统一任务状态。")),
            ("数据结果", PlaceholderPage("数据结果", "后续阶段实现保存视图和导出。")),
            ("系统设置", PlaceholderPage("系统设置", "代理池集中配置和账号自动分配待实现；自动租用需要代理供应商 API。")),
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
        self.comment_batch_saved.connect(self._comment_batch_saved)
        self.comment_page.start_requested.connect(self.start_comment_collection)
        self.comment_page.phone_start_requested.connect(self.start_phone_collection)
        self.comment_page.stop_requested.connect(self.stop_current_task)
        self.comment_page.refresh_requested.connect(self.refresh_comment_page)
        self.comment_page.queue_remove_requested.connect(self.remove_comment_queue)
        self.comment_page.comments_delete_requested.connect(self.delete_comments)
        self.comment_page.private_message_requested.connect(self.push_comments_to_private_message)
        self.private_message_content_page.templates_changed.connect(
            self.private_message_page.refresh_templates
        )
        self.video_page.push_all_requested.connect(self.push_all_videos_to_comments)
        self.video_page.push_new_requested.connect(self.push_new_videos_to_comments)

        self.statusBar().showMessage("就绪")
        self._select_page(0)
        self.refresh_accounts()
        self.refresh_video_page()
        self.refresh_comment_page()

    def _select_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        if self.stack.widget(index) is self.video_page:
            task_id = self.video_page.active_result_task_id()
            if task_id:
                self.refresh_video_results(task_id)
        elif self.stack.widget(index) is self.comment_page:
            self.refresh_comment_page()
        elif self.stack.widget(index) is self.private_message_page:
            self.private_message_page.load_targets()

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

    def refresh_comment_page(self) -> None:
        self.comment_page.set_queue(self.database.list_comment_queue())
        self.comment_page.refresh_comments()

    def push_comments_to_private_message(self, rows: object) -> None:
        if not isinstance(rows, list):
            return
        added = self.private_message_page.push_comments(rows)
        stats = self.private_message_page._last_push_stats
        summary = "推送完成：重复 {} 条，已过滤 {} 条，成功推送 {} 条。".format(
            stats["duplicates"], stats["filtered"], added
        )
        self.private_message_page._set_status(summary + "选择模板后可直接启动。")
        self._select_page(self.nav_buttons.index(next(
            button for button in self.nav_buttons if button.text() == "私信任务"
        )))
        show_floating_toast(self.private_message_page, summary)

    def _video_record_saved(self, task_id: str) -> None:
        self.refresh_video_results()
        self.refresh_comment_page()

    def _comment_batch_saved(self, aweme_id: str) -> None:
        self.comment_page.set_queue(self.database.list_comment_queue())
        self.comment_page.refresh_comments()

    def push_all_videos_to_comments(self) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        added, existing = self.database.enqueue_all_comment_videos()
        self.refresh_comment_page()
        self.comment_page.operation_status.setText(
            "已推送 {} 条视频；{} 条已在队列中。".format(added, existing)
        )
        self.video_page.show_toast(
            "已推送 {} 条视频，{} 条已在队列中".format(added, existing)
        )

    def push_new_videos_to_comments(self) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        added, _existing = self.database.enqueue_new_comment_videos()
        self.refresh_comment_page()
        self.comment_page.operation_status.setText(
            "已按最近采集顺序推送 {} 条尚未入队的视频。".format(added)
        )
        self.video_page.show_toast("已推送 {} 条新视频到评论采集".format(added))

    def remove_comment_queue(self, aweme_ids: object) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        selected = [str(item) for item in aweme_ids] if isinstance(aweme_ids, list) else []
        if not selected:
            return
        choice = QMessageBox.question(
            self, "确认删除视频ID", "将从评论采集列表移除 {} 条视频，是否继续？".format(len(selected)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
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
            choice = QMessageBox.question(
                self, "确认删除评论", "将永久删除全部 {} 条评论数据，是否继续？".format(count),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return
            deleted = self.database.delete_all_comments()
        else:
            selected = list(keys) if isinstance(keys, (list, tuple)) else []
            if not selected:
                return
            choice = QMessageBox.question(
                self, "确认删除评论", "将永久删除选中的 {} 条评论数据，是否继续？".format(len(selected)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return
            deleted = self.database.delete_comments(selected)
        self.comment_page.refresh_comments()
        self.comment_page.operation_status.setText("已删除 {} 条评论数据。".format(deleted))

    def start_comment_collection(self, max_count: int) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        account = next(
            (item for item in self.database.list_accounts()
             if item.session_status == SessionStatus.VALID.value),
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
        def task(stop, progress):
            total_inserted = total_duplicates = 0
            failed_videos = 0
            last_state = None
            final_status = "success"
            messages = []
            progress(
                "采集方式：{}。".format(
                    "全量模式（较慢，包含用户资料和手机号接口链路）"
                    if full_mode else "快速模式（一般）"
                )
            )
            for index, aweme_id in enumerate(video_ids, start=1):
                if stop.is_set():
                    final_status = "canceled"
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
                        self.comment_batch_saved.emit(aweme_id)
                    return updated

                try:
                    result = self.browser_service.collect_video_comments(
                        storage_state=last_state or storage_state,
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
                        fetch_user_detail=True,
                        extract_phone=False,
                        extract_wechat=False,
                        include_replies=include_replies,
                    )
                except Exception as error:
                    result = CommentCollectionResult(
                        "failed", str(error).splitlines()[0][:400]
                    )
                last_state = result.storage_state or last_state

                if full_mode and result.status == "success":
                    # The full 8.0 flow resolves phones after the comment
                    # pages have produced SecUIDs.  Reuse the same reference,
                    # desktop and public-page fallbacks as the standalone
                    # phone collector, while updating this video's rows.
                    comment_rows = self.database.list_comments(aweme_id)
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
                }.get(result.status, "failed")
                self.database.update_comment_queue_status(
                    aweme_id, status, result.message if status == "failed" else ""
                )
                messages.append("{}：{}".format(aweme_id, result.message))
                progress("视频 {}：{}".format(aweme_id, result.message))
                if result.status == "failed":
                    failed_videos += 1
                    progress("当前视频失败，继续处理队列中的下一个视频。")
                    continue
                if result.status != "success":
                    final_status = result.status
                    break
            if failed_videos:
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
                status = (
                    SessionStatus.NEEDS_HUMAN
                    if value.status == "needs_human"
                    else SessionStatus.VALID
                )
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
            self.comment_page.operation_status.setText(value.message)
            self.comment_page.append_collection_log(value.message)
            self.statusBar().showMessage(value.message, 10000)

        self._start_worker(
            task,
            apply_result,
            "正在读取所选视频的公开评论...",
            surface=self.comment_page,
        )

    def start_phone_collection(self) -> None:
        if self.worker and self.worker.isRunning():
            self._show_warning("操作正在运行", "请先停止或等待当前浏览器操作完成。")
            return
        account = next(
            (item for item in self.database.list_accounts()
             if item.session_status == SessionStatus.VALID.value),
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

        sec_uids = self.database.list_comment_sec_uids_missing_phone()
        if not sec_uids:
            self.comment_page.operation_status.setText("没有待采集手机号的用户 ID。")
            self.comment_page.operation_status.show()
            return

        def task(stop, progress):
            remaining = []
            local_matched = 0
            # First inspect data already stored with the comment. This is the
            # same source order used by the reference flow and avoids a
            # profile request when the number is already visible in the
            # comment, nickname, or public signature.
            for sec_uid in sec_uids:
                if stop.is_set():
                    return PhoneCollectionResult(
                        "canceled", "手机号采集已停止，已写入的数据不会丢失。",
                        local_matched, local_matched, local_matched,
                    )
                local_phone = self.database.find_local_phone_for_sec_uid(sec_uid)
                if local_phone:
                    updated_count = self.database.enrich_comments_by_sec_uid(
                        sec_uid, phone_contact=local_phone
                    )
                    self.database.mark_phone_attempt(sec_uid, "matched")
                    local_matched += 1
                    self.comment_batch_saved.emit("")
                    progress("用户 {}：从已采集评论文本识别到手机号，更新 {} 条。".format(
                        sec_uid, updated_count
                    ))
                else:
                    remaining.append(sec_uid)
            progress("手机号补采：共 {} 个用户，已从本地命中 {} 个，需读取资料 {} 个。".format(
                len(sec_uids), local_matched, len(remaining)
            ))

            def update_phone(sec_uid: str, phone: str) -> int:
                updated = self.database.enrich_comments_by_sec_uid(
                    sec_uid, phone_contact=phone
                )
                if updated:
                    self.comment_batch_saved.emit("")
                return updated

            try:
                remote_result = self.browser_service.collect_user_phones(
                    storage_state=storage_state,
                    sec_uids=remaining,
                    stop_event=stop,
                    progress=progress,
                    on_phone=update_phone,
                    on_result=lambda sec_uid, status, error: self.database.mark_phone_attempt(
                        sec_uid, status, error
                    ),
                )
                return PhoneCollectionResult(
                    remote_result.status,
                    "手机号采集完成：本地命中 {} 个，资料读取处理 {} 个，识别手机号 {} 个，更新 {} 条。".format(
                        local_matched, remote_result.processed_count,
                        local_matched + remote_result.matched_count,
                        local_matched + remote_result.updated_count,
                    ),
                    local_matched + remote_result.processed_count,
                    local_matched + remote_result.matched_count,
                    local_matched + remote_result.updated_count,
                    remote_result.storage_state,
                )
            except Exception as error:
                return PhoneCollectionResult(
                    "failed", str(error).splitlines()[0][:400]
                )

        def apply_result(value: object) -> None:
            if not isinstance(value, PhoneCollectionResult):
                raise TypeError("Unexpected phone collection result")
            if value.storage_state:
                status = (
                    SessionStatus.NEEDS_HUMAN
                    if value.status == "needs_human"
                    else SessionStatus.VALID
                )
                self.database.update_session(
                    account.id,
                    self.credentials.encrypt_json(value.storage_state),
                    status,
                )
            self.refresh_accounts()
            self.refresh_comment_page()
            self.comment_page.operation_status.setText(value.message)
            self.comment_page.append_collection_log(value.message)
            self.statusBar().showMessage(value.message, 10000)

        self._start_worker(
            task,
            apply_result,
            "正在按已有用户 ID 采集手机号...",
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
        if self._active_surface in (self.video_page, self.comment_page):
            self._active_surface.begin_collection_logs(initial_message)
        self.statusBar().showMessage(initial_message)
        self.worker.start()

    def _on_progress(self, message: str) -> None:
        if self._active_surface:
            if self._active_surface in (self.video_page, self.comment_page):
                if self._active_surface is self.video_page:
                    self.video_page.set_operation_message(message)
                self._active_surface.append_collection_log(message)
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
            if self._active_surface in (self.video_page, self.comment_page):
                if self._active_surface is self.video_page:
                    self.video_page.set_operation_message("操作失败")
                self._active_surface.append_collection_log("操作失败：{}".format(message))
            else:
                self._active_surface.operation_status.setText("操作失败")
                self._active_surface.operation_status.setVisible(True)
        self._show_warning("浏览器操作失败", message)

    def _on_cancelled(self, message: str) -> None:
        if self._active_surface in (self.video_page, self.comment_page):
            self._active_surface.append_collection_log(message or "操作已停止")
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
            return
        comment_verification_account = self._pending_comment_verification
        self._pending_comment_verification = None
        if comment_verification_account:
            QTimer.singleShot(
                0,
                lambda account_id=comment_verification_account: self.start_verification(
                    account_id
                ),
            )
            return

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

