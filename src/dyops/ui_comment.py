from __future__ import annotations

from datetime import datetime
import csv
import re
from pathlib import Path
from typing import Dict, List, Sequence

from PySide6.QtCore import QSize, Qt, QSettings, Signal, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .database import (
    Database,
)
from . import theme as _theme
from .ui_common import (
    CardGlyph,
    CollectionLogPanel,
    ConfirmDialog,
    LivePill,
    PillBadge,
    _TickCheckBox,
    line_icon,
    show_confirm_dialog,
    show_floating_toast,
    style_menu,
)


_COMMENT_ICONS = {
    "filter": '<path d="M4 4h16l-6 8v6l-4 2v-8Z"/>',
    "download": '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 21h16"/>',
    "play": '<path d="M7 5v14l11-7Z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "refresh": '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v6h-6"/>',
}

# 评论结果表最多渲染的行数。评论动辄几万条，整表逐行 setItem 会把主线程
# 卡上好几秒（切到评论采集页就卡一下）；只渲染前 N 行，超出部分靠筛选缩小，
# 全量数据仍保留在 _visible_rows 供「推送当前结果 / 导出」使用。
MAX_RENDER_ROWS = 2000


class CommentCollectionPage(QWidget):
    # 测试可注入临时 QSettings，避免把测试值写进用户注册表。
    SETTINGS_OVERRIDE = None
    _FILTER_SETTINGS_PREFIX = "comment_filter"
    # 恢复期间控件会触发保存信号，必须跳过，否则会把还没恢复的字段用默认值写回去。
    _restoring_filters = False

    def _filter_settings(self):
        if CommentCollectionPage.SETTINGS_OVERRIDE is not None:
            return CommentCollectionPage.SETTINGS_OVERRIDE
        return QSettings("LocalTools", "DataOperationsConsole")

    def _save_filter_settings(self) -> None:
        """筛选条件随输入即时保存，重启后恢复。"""
        if CommentCollectionPage._restoring_filters:
            return
        try:
            settings = self._filter_settings()
        except Exception:  # noqa: BLE001 - 配置读写失败不能挡住筛选
            return
        prefix = self._FILTER_SETTINGS_PREFIX
        settings.setValue(prefix + "/time", str(self.time_filter.currentData() or "all"))
        settings.setValue(prefix + "/gender", self.gender_filter.currentText())
        settings.setValue(prefix + "/start_date", self.start_date_filter.text().strip())
        settings.setValue(prefix + "/end_date", self.end_date_filter.text().strip())
        settings.setValue(prefix + "/ip", self.ip_filter.text().strip())
        settings.setValue(prefix + "/phone", str(self.phone_filter.currentData() or "all"))
        settings.setValue(prefix + "/exclude_ip", self.exclude_ip_filter.text().strip())
        settings.setValue(prefix + "/contains", self.contains_filter.text().strip())
        settings.setValue(prefix + "/excludes", self.excludes_filter.text().strip())

    def _restore_filter_settings(self) -> None:
        """启动时恢复上次保存的筛选条件；非法/缺失值保持默认。"""
        try:
            settings = self._filter_settings()
        except Exception:  # noqa: BLE001
            return
        prefix = self._FILTER_SETTINGS_PREFIX
        CommentCollectionPage._restoring_filters = True
        try:
            time_value = str(settings.value(prefix + "/time", "all"))
            index = self.time_filter.findData(time_value)
            if index >= 0:
                self.time_filter.setCurrentIndex(index)
            gender = str(settings.value(prefix + "/gender", "不限"))
            index = self.gender_filter.findText(gender)
            if index >= 0:
                self.gender_filter.setCurrentIndex(index)
            self.start_date_filter.setText(str(settings.value(prefix + "/start_date", "")))
            self.end_date_filter.setText(str(settings.value(prefix + "/end_date", "")))
            self.ip_filter.setText(str(settings.value(prefix + "/ip", "")))
            phone_value = str(settings.value(prefix + "/phone", "all")).strip().lower()
            # 兼容旧版本保存的 bool 值（True=仅有手机号，False=显示所有）。
            if phone_value in ("true", "1", "yes"):
                phone_value = "phone"
            elif phone_value in ("false", "0", "no", ""):
                phone_value = "all"
            index = self.phone_filter.findData(phone_value)
            if index >= 0:
                self.phone_filter.setCurrentIndex(index)
            self.exclude_ip_filter.setText(str(settings.value(prefix + "/exclude_ip", "")))
            self.contains_filter.setText(str(settings.value(prefix + "/contains", "")))
            self.excludes_filter.setText(str(settings.value(prefix + "/excludes", "")))
        finally:
            CommentCollectionPage._restoring_filters = False

    # 资料回填会更新已渲染行，这些列需要就地刷新
    _UPDATABLE_COLUMNS = (
        (3, "nickname"),
        (4, "unique_id"),
        (6, "profile_signature"),
        (7, "phone_contact"),
    )
    start_requested = Signal(int)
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
        self._stop_requested = False
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(8)
        heading = QLabel("评论采集")
        heading.setObjectName("pageTitle")
        heading_row = QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(10)
        heading_row.addWidget(heading)
        subtitle = QLabel("按视频排队抓取评论")
        subtitle.setObjectName("pageSubtitle")
        heading_row.addWidget(subtitle)
        heading_row.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        heading_row.addStretch(1)
        self.header_pill = LivePill("已采 0 条 · 队列 0")
        heading_row.addWidget(self.header_pill)
        root.addLayout(heading_row)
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
        self.result_table.horizontalHeader().setStretchLastSection(False)
        # 评论内容吃掉全部剩余宽度：其余列都是固定窄宽，加起来一定小于面板宽度，
        # 于是内容列永远拿得到剩下的空间，窗口多宽就显示多宽，不再横向滚动。
        self.result_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for column, width in {
            # 序号要放得下四位数、发布时间要放得下「2026-10-31 10:28」，
            # 窄一点就会显示成「12…」，看不出来是第几条。
            0: 56, 1: 142, 3: 104, 4: 118, 5: 104, 14: 44,
        }.items():
            self.result_table.setColumnWidth(column, width)
        # 手机号（多为空，单独采集才有）、简介、视频 ID、父/根/子回复 ID、子评论数、
        # 用户 UID 都是内部或低频字段，默认收起；导出 CSV 仍包含，
        # 右键「显示全部列」可以再展开。
        self._compact_hidden_columns = (6, 7, 8, 9, 10, 11, 12, 13)
        for column in self._compact_hidden_columns:
            self.result_table.setColumnHidden(column, True)
        self.result_table.verticalHeader().setDefaultSectionSize(28)
        self.result_table.horizontalHeaderItem(7).setToolTip(
            "全量模式采集结束后自动读取并回填；快速模式此列为空"
        )

        top_card = QFrame()
        top_card.setObjectName("commentControlsCard")
        top_card_layout = QVBoxLayout(top_card)
        top_card_layout.setContentsMargins(14, 12, 14, 12)
        top_card_layout.setSpacing(8)

        controls_head = QHBoxLayout()
        controls_head.setContentsMargins(0, 0, 0, 0)
        controls_head.setSpacing(7)
        controls_head.addWidget(CardGlyph("grid"))
        controls_title = QLabel("采集参数")
        controls_title.setObjectName("panelTitle")
        controls_head.addWidget(controls_title)
        controls_note = QLabel("评论上限、二级评论与采集方式")
        controls_note.setObjectName("cardNote")
        controls_head.addWidget(controls_note)
        controls_head.addStretch(1)
        top_card_layout.addLayout(controls_head)

        controls_layout = QHBoxLayout()
        controls_layout.setSpacing(10)
        limit_box = QVBoxLayout()
        limit_box.setSpacing(4)
        limit_label = QLabel("评论上限")
        limit_label.setObjectName("fieldLabel")
        limit_box.addWidget(limit_label)
        self.limit_input = QLineEdit("300")
        self.limit_input.setFixedSize(64, 32)
        limit_box.addWidget(self.limit_input)
        controls_layout.addLayout(limit_box)
        self.signature_option = _TickCheckBox("采集用户简介")
        # 默认不勾：读简介要为每个评论用户额外请求一次资料接口，是快速模式的主要耗时来源。
        self.signature_option.setChecked(False)
        self.signature_option.setToolTip(
            "勾选后额外请求每个评论用户的资料接口读取公开简介（更慢）；"
            "不勾则只采评论正文，简介列留空"
        )
        controls_layout.addWidget(
            self.signature_option, 0, Qt.AlignmentFlag.AlignBottom
        )
        self.replies_option = _TickCheckBox("采集二级评论")
        self.replies_option.setChecked(True)
        self.replies_option.setToolTip("展开评论下的回复并采集已加载的回复记录")
        controls_layout.addWidget(
            self.replies_option, 0, Qt.AlignmentFlag.AlignBottom
        )
        mode_box = QVBoxLayout()
        mode_box.setSpacing(4)
        mode_label = QLabel("采集方式")
        mode_label.setObjectName("fieldLabel")
        mode_box.addWidget(mode_label)
        self.collection_mode = QComboBox()
        self.collection_mode.addItem("快速模式（一般）", "fast")
        self.collection_mode.addItem("全量模式（较慢）", "full")
        self.collection_mode.setFixedSize(142, 32)
        self.collection_mode.setToolTip(
            "快速模式保留当前评论采集流程；全量模式按正式版 8.0 的评论、用户资料和手机号接口链路执行，速度较慢。"
        )
        self.collection_mode.currentIndexChanged.connect(self._on_collection_mode_changed)
        mode_box.addWidget(self.collection_mode)
        controls_layout.addLayout(mode_box)
        # 构造时同步一次：万一采集方式不是默认的快速模式，勾选框也要立刻跟着锁定。
        self._sync_signature_option_for_mode()
        self.configure_filter_button = QPushButton("配置筛选")
        self.configure_filter_button.setObjectName("secondaryButton")
        self.configure_filter_button.setToolTip("打开评论结果和推送条件配置")
        controls_layout.addWidget(
            self.configure_filter_button, 0, Qt.AlignmentFlag.AlignBottom
        )
        self.export_button = QPushButton("导出表格")
        self.export_button.setObjectName("secondaryButton")
        self.export_button.setToolTip("按当前筛选导出 CSV；IP 属地填了哪里就只导哪里的评论")
        controls_layout.addWidget(self.export_button, 0, Qt.AlignmentFlag.AlignBottom)
        # 开始运行 / 停止 / 刷新 跟导出表格同一行，贴右端对齐
        self.start_button = QPushButton("开始运行")
        self.start_button.setObjectName("primaryButton")
        self.start_button.setFixedSize(112, 32)
        self.stop_button = QPushButton("停止")
        self.stop_button.setFixedSize(80, 32)
        self.stop_button.setVisible(False)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setFixedSize(80, 32)
        self._apply_action_icons()
        controls_layout.addWidget(self.start_button, 0, Qt.AlignmentFlag.AlignBottom)
        controls_layout.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignBottom)
        controls_layout.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignBottom)
        controls_layout.addStretch(1)
        top_card_layout.addLayout(controls_layout)

        self.operation_status = QLabel("等待推送视频")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setWordWrap(True)
        self.operation_status.hide()
        top_card_layout.addWidget(self.operation_status)
        root.addWidget(top_card, 0)

        self.filter_dialog = QDialog(self)
        self.filter_dialog.setObjectName("filterDialog")
        self.filter_dialog.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
        )
        self.filter_dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.filter_dialog.setModal(True)
        self.filter_dialog.setMinimumSize(440, 320)
        self.filter_dialog.resize(500, 360)
        filter_outer = QVBoxLayout(self.filter_dialog)
        filter_outer.setContentsMargins(16, 16, 16, 16)
        self.filter_panel = QFrame()
        self.filter_panel.setObjectName("dialogCard")
        filter_outer.addWidget(self.filter_panel)
        filter_layout = QVBoxLayout(self.filter_panel)
        filter_layout.setContentsMargins(20, 16, 20, 16)
        filter_layout.setSpacing(10)
        filter_title_row = QHBoxLayout()
        filter_title_row.setSpacing(8)
        filter_title = QLabel("筛选")
        filter_title.setObjectName("panelTitle")
        filter_title_row.addWidget(filter_title)
        filter_title_row.addStretch(1)
        filter_close_button = QPushButton("✕")
        filter_close_button.setObjectName("dialogCloseButton")
        filter_close_button.setFixedSize(28, 28)
        filter_close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        filter_close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        filter_close_button.clicked.connect(self.filter_dialog.close)
        filter_title_row.addWidget(filter_close_button)
        filter_layout.addLayout(filter_title_row)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.time_filter = QComboBox()
        self.time_filter.addItem("不限时间", "all")
        self.time_filter.addItem("24小时", "day")
        self.time_filter.addItem("7天", "week")
        self.gender_filter = QComboBox()
        self.gender_filter.addItems(["不限", "男", "女", "未知"])
        self.start_date_filter = QLineEdit()
        self.start_date_filter.setPlaceholderText("YYYY-MM-DD")
        self.start_date_filter.setMinimumWidth(140)
        self.end_date_filter = QLineEdit()
        self.end_date_filter.setPlaceholderText("YYYY-MM-DD")
        self.end_date_filter.setMinimumWidth(140)
        self.ip_filter = QLineEdit()
        self.ip_filter.setPlaceholderText("IP属地包含")
        self.ip_filter.setMinimumWidth(100)
        self.phone_filter = QComboBox()
        self.phone_filter.addItem("显示所有", "all")
        self.phone_filter.addItem("是", "phone")
        self.phone_filter.addItem("否", "no_phone")
        self.phone_filter.setToolTip("显示所有评论；选「是」只看有手机号的，选「否」只看没有手机号的")
        self.exclude_ip_filter = QLineEdit()
        self.exclude_ip_filter.setPlaceholderText("排除IP")
        self.exclude_ip_filter.setMinimumWidth(88)
        self.contains_filter = QLineEdit()
        self.contains_filter.setPlaceholderText("评论包含")
        self.contains_filter.setMinimumWidth(88)
        self.excludes_filter = QLineEdit()
        self.excludes_filter.setPlaceholderText("评论不含")
        self.excludes_filter.setMinimumWidth(88)
        filter_fields = [
            ("时间", self.time_filter), ("性别", self.gender_filter),
            ("日期起", self.start_date_filter), ("日期止", self.end_date_filter),
            ("IP属地", self.ip_filter), ("手机号", self.phone_filter),
            ("排除IP", self.exclude_ip_filter),
            ("包含", self.contains_filter), ("排除", self.excludes_filter),
        ]
        for index, (label, widget) in enumerate(filter_fields):
            row = index // 2
            column = (index % 2) * 2
            grid.addWidget(QLabel(label), row, column)
            grid.addWidget(widget, row, column + 1)
            grid.setColumnStretch(column + 1, 1)
        filter_layout.addLayout(grid)
        filter_actions = QHBoxLayout()
        filter_actions.setSpacing(8)
        self.apply_filter_button = QPushButton("应用筛选")
        self.reset_filter_button = QPushButton("重置")
        self.close_filter_button = QPushButton("完成")
        for button in (
            self.apply_filter_button,
            self.reset_filter_button,
            self.close_filter_button,
        ):
            button.setFixedHeight(32)
        self.close_filter_button.setObjectName("primaryButton")
        filter_actions.addStretch(1)
        filter_actions.addWidget(self.apply_filter_button)
        filter_actions.addWidget(self.reset_filter_button)
        filter_actions.addWidget(self.close_filter_button)
        filter_layout.addLayout(filter_actions)
        filter_shadow = QGraphicsDropShadowEffect(self.filter_panel)
        filter_shadow.setBlurRadius(40)
        filter_shadow.setOffset(0, 10)
        filter_shadow.setColor(
            QColor(0, 0, 0, 90) if _theme.is_dark() else QColor(15, 23, 42, 80)
        )
        self.filter_panel.setGraphicsEffect(filter_shadow)
        # Keep the filter frame explicitly shown for existing integrations;
        # the dialog itself remains closed until the user presses the button.
        self.filter_panel.show()

        # 筛选条件持久化：启动恢复，改动即保存（重启不丢）。
        for combo in (self.time_filter, self.gender_filter, self.phone_filter):
            combo.currentIndexChanged.connect(self._save_filter_settings)
        for line in (
            self.start_date_filter,
            self.end_date_filter,
            self.ip_filter,
            self.exclude_ip_filter,
            self.contains_filter,
            self.excludes_filter,
        ):
            line.textChanged.connect(self._save_filter_settings)
        self._restore_filter_settings()

        result_panel = QFrame()
        result_panel.setObjectName("panel")
        result_layout = QVBoxLayout(result_panel)
        result_layout.setContentsMargins(14, 12, 14, 14)
        result_layout.setSpacing(8)
        result_head = QHBoxLayout()
        result_head.setContentsMargins(0, 0, 0, 0)
        result_head.setSpacing(7)
        result_head.addWidget(CardGlyph("list"))
        result_title = QLabel("评论结果")
        result_title.setObjectName("panelTitle")
        result_head.addWidget(result_title)
        result_note = QLabel("低频列默认隐藏，右键可显示全部列")
        result_note.setObjectName("cardNote")
        result_head.addWidget(result_note)
        result_head.addStretch(1)
        self.result_filter_badge = PillBadge("筛选后 0 条", "neutral")
        result_head.addWidget(self.result_filter_badge)
        result_layout.addLayout(result_head)
        result_layout.addWidget(self.result_table, 1)
        root.addWidget(result_panel, 1)

        # 运行日志不再显示在功能页：内容照写，统一由「实况大屏」展示。
        self.log_panel = CollectionLogPanel(self, draggable=False)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        queue_panel = QFrame()
        queue_panel.setObjectName("panel")
        queue_panel.setFixedHeight(220)
        queue_panel.setMinimumWidth(470)
        queue_layout = QVBoxLayout(queue_panel)
        queue_layout.setContentsMargins(9, 8, 9, 8)
        queue_title_row = QHBoxLayout()
        queue_title_row.setSpacing(14)
        self.queue_title = QLabel("视频ID列表")
        self.queue_title.setObjectName("queueTitle")
        queue_title_row.addWidget(self.queue_title)
        # 总数 / 已完成 / 未采集 / 失败：四个数字各用一种颜色，扫一眼就能看出进度
        self.queue_total_label = QLabel("总数 0")
        self.queue_total_label.setObjectName("queueStat")
        self.queue_done_label = QLabel("已完成 0")
        self.queue_done_label.setObjectName("queueStatSuccess")
        self.queue_done_label.setToolTip("已采集完成的视频数量")
        self.queue_pending_label = QLabel("未采集 0")
        self.queue_pending_label.setObjectName("queueStatInfo")
        self.queue_pending_label.setToolTip("包含待采集、采集中、暂停（被时长上限截断）的视频")
        self.queue_failed_label = QLabel("失败 0")
        self.queue_failed_label.setObjectName("queueStatDanger")
        self.queue_failed_label.setToolTip("采集失败、可以重试的视频数量")
        for widget in (
            self.queue_total_label, self.queue_done_label,
            self.queue_pending_label, self.queue_failed_label,
        ):
            queue_title_row.addWidget(widget)
        queue_title_row.addStretch(1)
        queue_layout.addLayout(queue_title_row)
        self.queue_table = QTableWidget(0, 5)
        self.queue_table.setHorizontalHeaderLabels(["序号", "视频ID", "视频链接", "状态", "评论数"])
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queue_table.verticalHeader().hide()
        header = self.queue_table.horizontalHeader()
        header.setStretchLastSection(False)
        # 视频 ID 是 19 位、链接也长：这两列**跟着表格拉伸**（各留 200 起步），
        # 窗口拉宽就一起变宽，永远不再显示成「7675727048612345…」。
        header.setMinimumSectionSize(60)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.queue_table.setColumnWidth(0, 46)
        self.queue_table.setColumnWidth(3, 68)
        self.queue_table.setColumnWidth(4, 60)
        self.queue_table.setMinimumWidth(46 + 200 + 200 + 68 + 60 + 24)
        self.queue_table.cellDoubleClicked.connect(self._open_queue_video)
        queue_layout.addWidget(self.queue_table)
        bottom.addWidget(queue_panel, 2)
        bottom.addWidget(self.log_panel, 3)
        root.addLayout(bottom, 0)

        self._database = None
        self._comment_rows: List[Dict[str, object]] = []
        # 上次全量读的缓存键 + 是否已加载：数据没变时跳过全量读，消除切页卡顿
        self._comment_cache_key = None
        self._comment_loaded = False
        # 筛选结果缓存：筛选条件 + 数据键都没变时，连 filter_rows 全量过滤也跳过
        self._filter_cache_key = None
        self._filtered_rows_cache = None
        # 表格里当前显示的行（筛选后）；推送/导出都按它来
        self._visible_rows: List[Dict[str, object]] = []
        # 本次采集开始时的 rowid 游标：右键「推送本次采集新增的」用它取新增评论
        self._batch_start_rowid = None
        self._queue_rows: List[Dict[str, object]] = []
        # 当前表格里已渲染的评论键，用于采集过程中只追加新行
        self._rendered_keys: set = set()
        # 键 → 表格行号，供增量更新单元格时直接定位
        self._row_index_by_key: Dict[tuple, int] = {}
        self.start_button.clicked.connect(self._request_start)
        self.stop_button.clicked.connect(self._request_stop)
        self.refresh_button.clicked.connect(self._request_refresh)
        self.configure_filter_button.clicked.connect(
            lambda _checked=False: self.filter_dialog.exec()
        )
        self.export_button.clicked.connect(self.export_comments_to_csv)
        self.queue_table.currentCellChanged.connect(self._queue_selection_changed)
        self.queue_table.customContextMenuRequested.connect(self._show_queue_context_menu)
        self.apply_filter_button.clicked.connect(
            lambda _checked=False: self._apply_filter_clicked()
        )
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

    def _sync_signature_option_for_mode(self) -> None:
        """全量模式下「采集用户简介」必须禁用并强制不勾。

        全量模式本身就走用户资料 + 手机号接口链路，再额外勾简介会让同一批用户被
        两条链路重复请求；按需求：全量模式下一律不允许勾选，切回快速模式再恢复。
        """
        is_full = str(self.collection_mode.currentData() or "") == "full"
        if is_full:
            self.signature_option.setChecked(False)
            self.signature_option.setEnabled(False)
            self.signature_option.setToolTip(
                "全量模式自带用户资料与手机号接口链路，简介不额外采集（不可勾选）；"
                "需要按简介筛选请切回快速模式"
            )
        else:
            self.signature_option.setEnabled(True)
            self.signature_option.setToolTip(
                "勾选后额外请求每个评论用户的资料接口读取公开简介（更慢）；"
                "不勾则只采评论正文，简介列留空"
            )

    def _on_collection_mode_changed(self, index: int) -> None:
        if index < 0 or self.collection_mode.itemData(index) != "full":
            self._sync_signature_option_for_mode()
            return
        if getattr(self, "_full_mode_confirmed", False):
            self._sync_signature_option_for_mode()
            return
        confirmed = show_confirm_dialog(
            self,
            "全量模式",
            "使用该接口一切后果均有使用者自行承担。是否使用？",
            confirm_text="使用",
            cancel_text="不使用",
            danger=True,
        )
        if confirmed:
            self._full_mode_confirmed = True
        else:
            self.collection_mode.blockSignals(True)
            self.collection_mode.setCurrentIndex(
                self.collection_mode.findData("fast")
            )
            self.collection_mode.blockSignals(False)
            # 回退必须说出来：否则用户以为已经切到全量，跑完发现没有手机号，
            # 还会当成程序坏了（实际是这次根本没走手机号链路）。
            show_floating_toast(
                self,
                "已取消全量模式，本次仍按快速模式采集（不采手机号）",
                "warning",
            )
        self._sync_signature_option_for_mode()

    def _set_operation_status(self, message: str) -> None:
        """操作提示统一入口：这个标签构造时是隐藏的，只 setText 用户看不到。"""
        self.operation_status.setText(message)
        self.operation_status.setVisible(True)

    def _request_refresh(self) -> None:
        """刷新并给可见反馈（原来点完没有任何提示）。"""
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新评论结果", "success")

    def _request_start(self) -> None:
        try:
            limit = int(self.limit_input.text().strip())
        except ValueError:
            self._set_operation_status("采集上限必须是正整数")
            show_floating_toast(self, "采集上限必须是正整数", "warning")
            return
        if limit < 1:
            self._set_operation_status("采集上限必须是正整数")
            show_floating_toast(self, "采集上限必须是正整数", "warning")
            return
        if not self._queue_rows:
            self._set_operation_status("请先从视频结果推送视频到评论采集")
            show_floating_toast(self, "请先从视频结果推送视频到评论采集", "warning")
            return
        self.start_requested.emit(limit)

    def task_progress(self) -> tuple:
        """评论采集进度：已完成的视频 / 队列总数（给实况大屏的进度条用）。"""
        rows = self._queue_rows or []
        done = sum(1 for row in rows if str(row.get("status") or "") == "completed")
        return done, len(rows)

    def _update_queue_stats(self, rows: Sequence[Dict[str, object]]) -> None:
        """刷新视频ID列表上方的四个计数（总数 / 已完成 / 未采集 / 失败）。

        「未采集」= 总数 - 已完成 - 失败，也就是把待采集、采集中、暂停（被时长上限
        截断）都算进来，这样三个数字加起来一定等于总数，不会出现对不上的情况。
        """
        total = len(rows)
        done = sum(
            1 for row in rows if str(row.get("status") or "pending") == "completed"
        )
        failed = sum(
            1 for row in rows if str(row.get("status") or "pending") == "failed"
        )
        pending = max(0, total - done - failed)
        self.queue_total_label.setText("总数 {}".format(total))
        self.queue_done_label.setText("已完成 {}".format(done))
        self.queue_pending_label.setText("未采集 {}".format(pending))
        self.queue_failed_label.setText("失败 {}".format(failed))

    def set_queue(self, rows: List[Dict[str, object]]) -> None:
        selected = self.current_video_id()
        self._queue_rows = rows
        self._update_queue_stats(rows)
        self.queue_table.setUpdatesEnabled(False)
        try:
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
                        item.setToolTip("双击在浏览器中打开\n" + video_url)
                    self.queue_table.setItem(row_index, column, item)
        finally:
            self.queue_table.setUpdatesEnabled(True)
        target_row = next(
            (index for index, row in enumerate(rows) if row.get("aweme_id") == selected),
            0 if rows else -1,
        )
        if target_row >= 0:
            self.queue_table.selectRow(target_row)
        else:
            self.result_table.setRowCount(0)
            self._rendered_keys = set()
        self._update_header_pill()

    def _update_header_pill(self) -> None:
        total = len(getattr(self, "_comment_rows", []) or [])
        queued = self.queue_table.rowCount()
        self.header_pill.set_text("已采 {} 条 · 队列 {}".format(total, queued))
        shown = self.result_table.rowCount()
        full = len(getattr(self, "_visible_rows", []) or [])
        if full > shown:
            self.result_filter_badge.set_text(
                "筛选后 {} 条 · 已显示前 {} 条".format(full, shown)
            )
        else:
            self.result_filter_badge.set_text("筛选后 {} 条".format(shown))

    def _apply_action_icons(self) -> None:
        """按 B 给采集参数行补线性图标，颜色跟随主题。"""
        accent = _theme.color("accent")
        danger = _theme.color("danger")
        muted = _theme.color("muted")
        for button, body, color in (
            (self.configure_filter_button, _COMMENT_ICONS["filter"], accent),
            (self.export_button, _COMMENT_ICONS["download"], accent),
            (self.start_button, _COMMENT_ICONS["play"], "#ffffff"),
            (self.stop_button, _COMMENT_ICONS["stop"], danger),
            (self.refresh_button, _COMMENT_ICONS["refresh"], accent),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        self._apply_action_icons()
        self.result_filter_badge.refresh_theme()
        self.header_pill.refresh_theme()

    def _open_queue_video(self, row: int, column: int) -> None:
        item = self.queue_table.item(row, 2)
        if item and item.text().strip():
            QDesktopServices.openUrl(QUrl(item.text().strip()))

    def refresh_comments(self) -> None:
        if self._database is None:
            self.set_comments([])
            return
        # 数据没变化时跳过全量读（list_comments 会 SELECT * 全表 2.6 万条），
        # 只按当前筛选重算显示，消除每次切到评论采集页的卡顿。
        key = self._database.comment_cache_key()
        if self._comment_loaded and key == self._comment_cache_key:
            self.apply_filters()
            return
        self._comment_cache_key = key
        self._comment_loaded = True
        self.set_comments(self._database.list_comments())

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
        style_menu(menu)
        open_video = menu.addAction("在浏览器中打开")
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
        style_menu(menu)
        push_selected = menu.addAction("推送选中到私信任务")
        push_all = menu.addAction("推送当前结果到私信任务")
        push_new = menu.addAction("推送本次采集新增的到私信任务")
        push_selected.setEnabled(bool(self.result_table.selectionModel().selectedRows()))
        push_all.setEnabled(bool(self._visible_rows))
        push_new.setEnabled(self._batch_start_rowid is not None and self._database is not None)
        menu.addSeparator()
        select_all = menu.addAction("全选")
        delete_selected = menu.addAction("删除选中")
        delete_selected.setEnabled(bool(self.result_table.selectionModel().selectedRows()))
        delete_all = menu.addAction("删除全部")
        delete_all.setEnabled(self.result_table.rowCount() > 0)
        show_all_columns = menu.addAction("显示全部列")
        show_all_columns.setEnabled(any(
            self.result_table.isColumnHidden(column) for column in range(self.result_table.columnCount())
        ))
        restore_columns = menu.addAction("恢复默认列")
        restore_columns.setEnabled(any(
            not self.result_table.isColumnHidden(column) for column in self._compact_hidden_columns
        ))
        action = menu.exec(self.result_table.viewport().mapToGlobal(position))
        if action is push_selected:
            self.private_message_requested.emit(self._selected_comment_rows())
        elif action is push_all:
            # 「当前结果」= 表格里现在看到的那批（已按筛选过滤），不是全部历史评论。
            self.private_message_requested.emit(list(self._visible_rows))
        elif action is push_new:
            # 「本次采集新增」= rowid 大于本轮开始游标的评论（资料回填不产生新 rowid）。
            changed = (
                self._database.list_comments_changed_since(self._batch_start_rowid)
                if self._database is not None and self._batch_start_rowid is not None
                else []
            )
            # 只推表格里当前显示出来的（与筛选结果取交集），避免绕过「配置筛选」。
            visible_keys = {
                (str(row.get("aweme_id") or ""), str(row.get("comment_id") or ""))
                for row in self._visible_rows
            }
            rows = [
                row for row in changed
                if (str(row.get("aweme_id") or ""), str(row.get("comment_id") or ""))
                in visible_keys
            ]
            if not rows:
                if changed:
                    show_floating_toast(
                        self,
                        "本次采集新增 {} 条，但都被筛选条件过滤掉了".format(len(changed)),
                        "warning",
                    )
                else:
                    show_floating_toast(self, "本次采集还没有新增评论，先采集一轮再推送", "warning")
            else:
                self.private_message_requested.emit(rows)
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
        elif action is show_all_columns:
            for column in range(self.result_table.columnCount()):
                self.result_table.setColumnHidden(column, False)
        elif action is restore_columns:
            for column in range(self.result_table.columnCount()):
                self.result_table.setColumnHidden(column, column in self._compact_hidden_columns)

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
            row for row in self._visible_rows
            if (str(row.get("aweme_id") or ""), str(row.get("comment_id") or "")) in selected_keys
        ]

    def set_comments(self, rows: List[Dict[str, object]]) -> None:
        self._comment_rows = rows
        self.apply_filters()

    def filter_rows(self, rows):
        """按当前配置的筛选条件过滤一组评论行。

        apply_filters 和「全量模式手机号补采」共用这一套判断：
        以前补采直接拿 list_comments() 全量去抓手机号，导致界面上筛了「只看德国」，
        国内评论的手机号照样被补进来。
        """
        rows = list(rows)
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

        def _safe_date(ts: object) -> str:
            try:
                return datetime.fromtimestamp(int(ts or 0)).strftime("%Y-%m-%d")
            except (TypeError, ValueError, OSError, OverflowError):
                return ""

        if start_date:
            rows = [row for row in rows if _safe_date(row.get("create_time")) >= start_date]
        if end_date:
            rows = [row for row in rows if _safe_date(row.get("create_time")) <= end_date]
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
        phone_choice = str(self.phone_filter.currentData() or "all")
        if phone_choice == "phone":
            rows = [row for row in rows if str(row.get("phone_contact") or "").strip()]
        elif phone_choice == "no_phone":
            rows = [row for row in rows if not str(row.get("phone_contact") or "").strip()]
        if excluded_ip:
            rows = [row for row in rows if excluded_ip not in str(row.get("ip_label") or "").casefold()]
        if contains:
            rows = [row for row in rows if contains in str(row.get("content") or "").casefold()]
        if excludes:
            rows = [row for row in rows if excludes not in str(row.get("content") or "").casefold()]
        return rows

    def _filter_signature(self) -> tuple:
        """所有筛选器的当前取值，作为筛选结果缓存的键之一。"""
        return (
            str(self.time_filter.currentData() or "all"),
            str(self.gender_filter.currentText()),
            str(self.start_date_filter.text().strip()),
            str(self.end_date_filter.text().strip()),
            str(self.ip_filter.text().strip().casefold()),
            str(self.exclude_ip_filter.text().strip().casefold()),
            str(self.contains_filter.text().strip().casefold()),
            str(self.excludes_filter.text().strip().casefold()),
            str(self.phone_filter.currentData() or "all"),
        )

    def apply_filters(self) -> None:
        # 筛选条件 + 数据都没变时，复用上次的筛选结果，跳过 filter_rows 全量过滤
        cache_key = (self._filter_signature(), self._comment_cache_key)
        if self._filtered_rows_cache is not None and cache_key == self._filter_cache_key:
            rows = self._filtered_rows_cache
        else:
            rows = self.filter_rows(self._comment_rows)
            self._filter_cache_key = cache_key
            self._filtered_rows_cache = rows
        self._rendered_keys = set()
        self._row_index_by_key = {}
        # 表格当前可见的行（= 筛选后的结果）。右键「推送当前结果」和导出都以它为准，
        # 序号也按这里的顺序从 1 连续编号：筛选后应该看到 1、2、3，而不是原来的 1、5、9。
        self._visible_rows = rows
        display_rows = rows[:MAX_RENDER_ROWS]
        self.result_table.setUpdatesEnabled(False)
        try:
            self.result_table.setRowCount(len(display_rows))
            for row_index, row in enumerate(display_rows):
                key = (str(row.get("aweme_id") or ""), str(row.get("comment_id") or ""))
                self._fill_row(row_index, row, row_index + 1)
                self._rendered_keys.add(key)
                self._row_index_by_key[key] = row_index
        finally:
            self.result_table.setUpdatesEnabled(True)
        self._update_header_pill()

    def _fill_row(self, row_index: int, row: Dict[str, object], sequence: object) -> None:
        timestamp = row.get("create_time") or 0
        try:
            created_label = datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OSError):
            created_label = ""
        values = (
            str(sequence), created_label, str(row.get("content") or ""),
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

    def _filters_active(self) -> bool:
        """采集过程中若用户设置了筛选，增量追加不安全，退回整表重建。"""
        if str(self.time_filter.currentData() or "all") != "all":
            return True
        if self.gender_filter.currentText() != "不限":
            return True
        if self.start_date_filter.text().strip() or self.end_date_filter.text().strip():
            return True
        if self.ip_filter.text().strip() or self.exclude_ip_filter.text().strip():
            return True
        if self.contains_filter.text().strip() or self.excludes_filter.text().strip():
            return True
        if str(self.phone_filter.currentData() or "all") in ("phone", "no_phone"):
            return True
        return False

    def can_apply_changes(self) -> bool:
        """没有筛选时才能安全地按增量更新表格。"""
        return not self._filters_active()

    def apply_comment_changes(self, rows: List[Dict[str, object]]):
        """采集过程中只处理有变化的行：新行追加，已显示的行走单元格更新。

        返回 (新增行数, 更新行数)。调用前需确认 can_apply_changes() 为真。
        """
        incoming = {}
        for row in rows:
            key = (str(row.get("aweme_id") or ""), str(row.get("comment_id") or ""))
            incoming[key] = row
        if not incoming:
            return 0, 0

        updated_rows = 0
        for key, row in incoming.items():
            index = self._row_index_by_key.get(key)
            if index is None:
                continue
            touched = False
            for column, field in self._UPDATABLE_COLUMNS:
                value = str(row.get(field) or "")
                cell = self.result_table.item(index, column)
                if cell is not None and cell.text() != value:
                    cell.setText(value)
                    cell.setToolTip(value)
                    touched = True
            if touched:
                updated_rows += 1

        new_rows = [row for key, row in incoming.items() if key not in self._row_index_by_key]

        # 同步底层数据，保持顺序：老行替换为新数据，新行追加到末尾
        merged = []
        for row in self._comment_rows:
            key = (str(row.get("aweme_id") or ""), str(row.get("comment_id") or ""))
            merged.append(incoming.get(key, row))
        merged.extend(new_rows)
        self._comment_rows = merged
        # 增量更新只在「没有筛选」时走，此时可见行就是全部；同步过去，
        # 否则采集过程中右键推送会漏掉刚进来的新行。
        self._visible_rows = list(merged)

        if new_rows:
            base = self.result_table.rowCount()
            room = MAX_RENDER_ROWS - base
            if room > 0:
                appendable = new_rows[:room]
                self.result_table.setUpdatesEnabled(False)
                try:
                    self.result_table.setRowCount(base + len(appendable))
                    for offset, row in enumerate(appendable):
                        key = (str(row.get("aweme_id") or ""), str(row.get("comment_id") or ""))
                        self._fill_row(base + offset, row, base + offset + 1)
                        self._rendered_keys.add(key)
                        self._row_index_by_key[key] = base + offset
                finally:
                    self.result_table.setUpdatesEnabled(True)
        return len(new_rows), updated_rows

    def append_comments(self, rows: List[Dict[str, object]]) -> int:
        """兼容旧调用：只返回新增条数，内部复用增量更新逻辑。"""
        rows = list(rows)
        if self._filters_active():
            self.set_comments(rows)
            return 0
        appended, _updated = self.apply_comment_changes(rows)
        return appended

    def sync_queue_progress(self) -> None:
        """只刷新队列表的状态与数量单元格，避免采集时整表重建。"""
        if not self._database:
            return
        labels = {"pending": "待采集", "collecting": "采集中", "completed": "已完成",
                  "failed": "失败", "paused": "暂停"}
        latest = {
            str(row.get("aweme_id") or ""): row
            for row in self._database.list_comment_queue()
        }
        for row_index in range(self.queue_table.rowCount()):
            id_item = self.queue_table.item(row_index, 1)
            if not id_item:
                continue
            aweme_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "")
            row = latest.get(aweme_id)
            if not row:
                continue
            status = str(row.get("status") or "pending")
            label = labels.get(status, status)
            status_cell = self.queue_table.item(row_index, 3)
            if status_cell and status_cell.text() != label:
                status_cell.setText(label)
                status_cell.setToolTip(str(row.get("error_message") or label))
            count_text = str(row.get("comment_count") or 0)
            count_cell = self.queue_table.item(row_index, 4)
            if count_cell and count_cell.text() != count_text:
                count_cell.setText(count_text)

    def _apply_filter_clicked(self) -> None:
        self.apply_filters()
        matched = self.result_table.rowCount()
        show_floating_toast(self, "筛选已应用，共 {} 条结果".format(matched), "success")

    def reset_filters(self) -> None:
        self.time_filter.setCurrentIndex(0)
        self.gender_filter.setCurrentIndex(0)
        self.phone_filter.setCurrentIndex(0)
        for widget in (self.start_date_filter, self.end_date_filter, self.ip_filter,
                       self.exclude_ip_filter, self.contains_filter, self.excludes_filter):
            widget.clear()
        self.apply_filters()

    def export_comments_to_csv(self) -> None:
        """导出当前表格可见行（已按筛选条件过滤）为 CSV，不用悬浮提示。"""
        headers = [
            self.result_table.horizontalHeaderItem(i).text()
            for i in range(self.result_table.columnCount())
        ]
        rows: List[List[str]] = []
        for r in range(self.result_table.rowCount()):
            row_data = [
                self.result_table.item(r, c).text() if self.result_table.item(r, c) else ""
                for c in range(self.result_table.columnCount())
            ]
            rows.append(row_data)

        if not rows:
            ConfirmDialog(self, title="导出", message="当前没有可导出的评论。",
                          buttons=[("确定", "accept")]).exec()
            return

        ip_text = self.ip_filter.text().strip()
        safe_ip = re.sub(r'[\\/:*?"<>|]', "_", ip_text)
        name = "评论导出_{}.csv".format(datetime.now().strftime("%Y%m%d_%H%M%S"))
        if safe_ip:
            name = "评论导出_{}_{}.csv".format(safe_ip, datetime.now().strftime("%Y%m%d_%H%M%S"))

        path, _ = QFileDialog.getSaveFileName(self, "导出评论", name, "CSV 文件 (*.csv)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"

        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(headers)
                w.writerows(rows)
        except OSError as e:
            ConfirmDialog(self, title="导出失败", message=str(e),
                          buttons=[("确定", "accept")], danger=True).exec()
            return

        msg = "已导出 {} 条评论。".format(len(rows))
        if ip_text:
            msg += "\nIP 属地：{}".format(ip_text)
        msg += "\n{}".format(path)
        ConfirmDialog(self, title="导出完成", message=msg,
                      buttons=[("确定", "accept")]).exec()

    def set_database(self, database: Database) -> None:
        self._database = database

    def set_batch_start_rowid(self, rowid) -> None:
        """记录本轮采集开始时的 rowid 游标（右键「推送本次采集新增的」用它取增量）。"""
        try:
            self._batch_start_rowid = int(rowid) if rowid is not None else None
        except (TypeError, ValueError):
            self._batch_start_rowid = None

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self._stop_requested = False
        self.start_button.setVisible(not busy)
        self.stop_button.setVisible(busy)
        self.stop_button.setText("停止")
        self.stop_button.setEnabled(True)
        self.refresh_button.setEnabled(not busy)
        # 运行期提示只进日志面板（_start_worker 里已经 begin_collection_logs 写一条）。
        # operation_status 挂在「采集参数」卡里，镜像进去就成了「参数区里冒日志」；
        # 它只留给表单校验这类短提示（_set_operation_status）。

    def _request_stop(self) -> None:
        """点击停止：先进入“停止中”状态并禁用按钮，避免重复点击看起来没反应。"""
        if not self._busy or self._stop_requested:
            return
        self._stop_requested = True
        self.stop_button.setText("停止中...")
        self.stop_button.setEnabled(False)
        self.stop_requested.emit()

    def begin_collection_logs(self, message: str = "评论采集已启动") -> None:
        self.log_panel.clear()
        self.log_panel.append(message)

    def append_collection_log(self, message: str) -> None:
        self.log_panel.append(message)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
