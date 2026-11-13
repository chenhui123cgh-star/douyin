from __future__ import annotations

from datetime import datetime
import re
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QItemSelectionModel, QSize, QThread, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QAbstractItemView, QApplication, QComboBox, QDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QPlainTextEdit, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from . import ai_keywords
from . import theme as _theme
from .models import (
    AccountRecord,
    SessionStatus,
    VideoTaskRecord,
)
from .ui_common import (
    CardGlyph,
    CollectionLogPanel,
    LivePill,
    TagRow,
    line_icon,
    show_floating_toast,
    style_menu,
)


_ACTION_ICONS = {
    "play": '<path d="M7 5v14l11-7Z"/>',
    "trash": (
        '<path d="M4 7h16"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
        '<path d="M6 7l1 13h10l1-13"/><path d="M10 11v5"/><path d="M14 11v5"/>'
    ),
    "refresh": '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v6h-6"/>',
    "zap": '<path d="M13 2 4 14h7l-1 8 9-12h-7Z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "shield": (
        '<path d="M12 3 5 6v6c0 4 3 7 7 9 4-2 7-5 7-9V6Z"/>'
        '<path d="m9 12 2 2 4-4"/>'
    ),
    "filter": '<path d="M4 4h16l-6 8v6l-4 2v-8Z"/>',
}


VIDEO_TASK_STATUS_LABELS = {
    "pending": "待启动",
    "running": "采集中",
    "paused": "已暂停",
    "needs_human": "等待验证",
    "expired": "会话失效",
    "success": "已完成",
    "failed": "失败",
    "canceled": "已停止",
}


def _add_card_shadow(card: QFrame) -> None:
    """给上方两张卡片一点层次感（主题是浅色底，纯白卡容易糊在一起）。"""
    shadow = QGraphicsDropShadowEffect(card)
    shadow.setBlurRadius(24)
    shadow.setOffset(0, 6)
    shadow.setColor(
        QColor(0, 0, 0, 70) if _theme.is_dark() else QColor(15, 23, 42, 40)
    )
    card.setGraphicsEffect(shadow)


class _KeywordWorker(QThread):
    """后台调用 DeepSeek，避免推荐时卡住界面。"""

    done = Signal(list)
    failed = Signal(str)

    def __init__(self, suggester, industry: str, parent=None) -> None:
        super().__init__(parent)
        self._suggester = suggester
        self._industry = industry

    def run(self) -> None:
        try:
            keywords = self._suggester(self._industry)
        except Exception as error:  # noqa: BLE001 - 失败原因要原样展示给用户
            message = str(error).splitlines()[0].strip() or error.__class__.__name__
            self.failed.emit(message[:300])
            return
        self.done.emit(list(keywords or []))


class KeywordSuggestionDialog(QDialog):
    """展示推荐结果，允许删改后再填入关键词框。"""

    def __init__(self, keywords: List[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("推荐关键词")
        self.resize(460, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        tip = QLabel("一行一个关键词，可以删改后再填入；重复项会自动合并。")
        tip.setObjectName("mutedLabel")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        self.editor = QPlainTextEdit()
        self.editor.setPlainText("\n".join(keywords))
        layout.addWidget(self.editor, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        confirm = QPushButton("填入关键词")
        confirm.setObjectName("primaryButton")
        confirm.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(confirm)
        layout.addLayout(row)

    def keywords_text(self) -> str:
        return self.editor.toPlainText()






class VideoCollectionPage(QWidget):
    start_requested = Signal()
    stop_requested = Signal()
    refresh_requested = Signal()
    task_selected = Signal(str)
    verification_requested = Signal(str)
    delete_requested = Signal(object)
    select_all_requested = Signal()
    result_delete_requested = Signal(object)
    push_all_requested = Signal(list)
    push_new_requested = Signal(list)
    resume_requested = Signal(str)

    def __init__(self, parent=None, keyword_suggester=None) -> None:
        super().__init__(parent)
        self._tasks: List[VideoTaskRecord] = []
        self._busy = False
        self._valid_account_count = 0
        self._keyword_suggester = keyword_suggester
        self._suggesting = False
        self._suggest_worker = None
        self.task_total = 0
        self._selected_task_ids = set()
        self._active_result_task_id: Optional[str] = None
        # 结果全量 / 当前筛选后可见的部分：推送只按「看得见的」走
        self._result_rows: List[Dict[str, object]] = []
        self._visible_rows: List[Dict[str, object]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 18)
        root.setSpacing(10)

        form_surface = QFrame()
        form = QVBoxLayout(form_surface)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(12)

        heading_row = QHBoxLayout()
        heading_row.setSpacing(12)
        heading = QLabel("视频采集")
        heading.setObjectName("pageTitle")
        heading_row.addWidget(heading)
        subtitle = QLabel("按关键词搜索并落库")
        subtitle.setObjectName("pageSubtitle")
        heading_row.addWidget(subtitle)
        heading_row.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        self.account_policy_label = QLabel("自动调度：暂无有效账号")
        self.account_policy_label.setObjectName("accountPolicyHint")
        heading_row.addStretch(1)
        heading_row.addWidget(self.account_policy_label)
        self.result_pill = LivePill("累计 0 条")
        heading_row.addWidget(self.result_pill)
        form.addLayout(heading_row)

        # 上方两个卡片：左「采集目标」，右「采集规则」，等高、各占一半
        cards = QHBoxLayout()
        cards.setSpacing(16)

        target_card = QFrame()
        target_card.setObjectName("collectionControls")
        target_layout = QVBoxLayout(target_card)
        target_layout.setContentsMargins(16, 14, 16, 14)
        target_layout.setSpacing(6)

        target_head = QHBoxLayout()
        target_head.setContentsMargins(0, 0, 0, 0)
        target_head.setSpacing(7)
        target_head.addWidget(CardGlyph("list"))
        target_title = QLabel("采集关键词")
        target_title.setObjectName("panelTitle")
        target_head.addWidget(target_title)
        target_note = QLabel("每行一个，也可用逗号分隔")
        target_note.setObjectName("cardNote")
        target_head.addWidget(target_note)
        target_head.addStretch(1)
        target_layout.addLayout(target_head)

        self.keyword_input = QPlainTextEdit()
        self.keyword_input.setPlaceholderText("每行一个关键词，也可用逗号分隔")
        self.keyword_input.setFixedHeight(96)
        self.keyword_input.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.keyword_input.textChanged.connect(self._sync_action_state)
        target_layout.addWidget(self.keyword_input)
        self.keyword_tags = TagRow()
        self.keyword_input.textChanged.connect(self._refresh_keyword_tags)
        target_layout.addWidget(self.keyword_tags)

        target_actions = QHBoxLayout()
        target_actions.setSpacing(8)
        target_actions.addStretch(1)
        self.start_button = QPushButton("开始采集")
        self.start_button.setObjectName("primaryButton")
        self.start_button.setFixedSize(120, 34)
        self.clear_keywords_btn = QPushButton("清空")
        self.clear_keywords_btn.setObjectName("secondaryButton")
        self.clear_keywords_btn.setFixedSize(76, 34)
        self.clear_keywords_btn.setToolTip("清空关键词输入框")
        self.clear_keywords_btn.clicked.connect(self._clear_keywords)
        target_actions.addWidget(self.start_button)
        target_actions.addWidget(self.clear_keywords_btn)
        target_layout.addLayout(target_actions)

        rules_card = QFrame()
        rules_card.setObjectName("collectionControls")
        rules_layout = QVBoxLayout(rules_card)
        rules_layout.setContentsMargins(16, 14, 16, 14)
        rules_layout.setSpacing(6)

        rules_head = QHBoxLayout()
        rules_head.setContentsMargins(0, 0, 0, 0)
        rules_head.setSpacing(7)
        rules_head.addWidget(CardGlyph("chart"))
        rules_title = QLabel("采集规则")
        rules_title.setObjectName("panelTitle")
        rules_head.addWidget(rules_title)
        rules_note = QLabel("排序、发布时间与翻页间隔")
        rules_note.setObjectName("cardNote")
        rules_head.addWidget(rules_note)
        rules_head.addStretch(1)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.setFixedSize(72, 28)
        self.refresh_button.setToolTip("重新读取当前采集设置")
        rules_head.addWidget(self.refresh_button)
        rules_layout.addLayout(rules_head)

        industry_box = QVBoxLayout()
        industry_box.setSpacing(4)
        industry_label = QLabel("所属行业")
        industry_label.setObjectName("fieldLabel")
        industry_box.addWidget(industry_label)
        industry_controls = QHBoxLayout()
        industry_controls.setSpacing(8)
        self.industry_input = QLineEdit()
        self.industry_input.setFixedHeight(34)
        self.industry_input.setMinimumWidth(300)
        self.industry_input.setMaximumWidth(380)
        self.industry_input.setPlaceholderText("例如：国际机票，客户是海外华人、留学生")
        self.industry_input.returnPressed.connect(self._request_keywords)
        self.suggest_btn = QPushButton("推荐关键词")
        self.suggest_btn.setObjectName("primaryButton")
        self.suggest_btn.setFixedSize(110, 34)
        self.suggest_btn.setEnabled(keyword_suggester is not None)
        self.suggest_btn.setToolTip("用 DeepSeek 按行业和客户画像推荐抖音搜索关键词")
        self.suggest_btn.clicked.connect(self._request_keywords)
        industry_controls.addWidget(self.industry_input)
        industry_controls.addWidget(self.suggest_btn)
        industry_controls.addStretch(1)
        industry_box.addLayout(industry_controls)
        rules_layout.addLayout(industry_box)

        rules_layout.addSpacing(4)
        rule_row = QHBoxLayout()
        rule_row.setSpacing(10)

        sort_box = QVBoxLayout()
        sort_box.setSpacing(4)
        sort_label = QLabel("排序")
        sort_label.setObjectName("fieldLabel")
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("综合", "general")
        self.sort_combo.addItem("最多点赞", "likes")
        self.sort_combo.addItem("最新发布", "latest")
        self.sort_combo.setFixedHeight(32)
        self.sort_combo.setFixedWidth(118)
        sort_box.addWidget(sort_label)
        sort_box.addWidget(self.sort_combo)
        rule_row.addLayout(sort_box)

        publish_box = QVBoxLayout()
        publish_box.setSpacing(4)
        publish_label = QLabel("发布时间")
        publish_label.setObjectName("fieldLabel")
        self.publish_combo = QComboBox()
        self.publish_combo.addItem("不限", "all")
        self.publish_combo.addItem("一天内", "day")
        self.publish_combo.addItem("一周内", "week")
        self.publish_combo.addItem("半年内", "half_year")
        self.publish_combo.setFixedHeight(32)
        self.publish_combo.setFixedWidth(118)
        publish_box.addWidget(publish_label)
        publish_box.addWidget(self.publish_combo)
        rule_row.addLayout(publish_box)

        interval_box = QVBoxLayout()
        interval_box.setSpacing(4)
        interval_label = QLabel("翻页间隔")
        interval_label.setObjectName("fieldLabel")
        interval_label.setToolTip("每次滚动加载下一批结果后的等待时间")
        interval_inputs = QHBoxLayout()
        interval_inputs.setSpacing(6)
        self.min_interval_input = QLineEdit()
        self.min_interval_input.setFixedSize(90, 32)
        self.min_interval_input.setPlaceholderText("最小秒")
        self.min_interval_input.setToolTip("下一批结果加载后的随机等待时间下限")
        self.max_interval_input = QLineEdit()
        self.max_interval_input.setFixedSize(90, 32)
        self.max_interval_input.setPlaceholderText("最大秒")
        self.max_interval_input.setToolTip("下一批结果加载后的随机等待时间上限")
        interval_inputs.addWidget(self.min_interval_input)
        interval_inputs.addWidget(QLabel("至"))
        interval_inputs.addWidget(self.max_interval_input)
        interval_inputs.addStretch(1)
        interval_box.addWidget(interval_label)
        interval_box.addLayout(interval_inputs)
        rule_row.addLayout(interval_box, 1)
        rules_layout.addLayout(rule_row)

        rules_layout.addStretch(1)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.stop_button = QPushButton("停止")
        self.stop_button.setFixedSize(80, 34)
        self.stop_button.setVisible(False)
        self.verify_button = QPushButton("继续验证")
        self.verify_button.setFixedSize(100, 34)
        self.verify_button.setVisible(False)
        buttons.addStretch(1)
        buttons.addWidget(self.stop_button)
        buttons.addWidget(self.verify_button)
        rules_layout.addLayout(buttons)
        # 保留旧属性名，外部/测试按 layout.indexOf(...) 检查过布局
        self.controls_row = buttons

        _add_card_shadow(target_card)
        _add_card_shadow(rules_card)

        cards.addWidget(target_card, 10)
        cards.addWidget(rules_card, 11)
        target_card.setFixedHeight(220)
        rules_card.setFixedHeight(220)
        form.addLayout(cards)

        self.operation_status = QLabel("")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setVisible(False)
        form.addWidget(self.operation_status)
        self.start_button.clicked.connect(self._request_start)
        self.stop_button.clicked.connect(self._request_stop)
        self.verify_button.clicked.connect(self._request_verification)
        self.refresh_button.clicked.connect(self._request_refresh)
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

        result_tab = QWidget()
        result_layout = QVBoxLayout(result_tab)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_layout.setSpacing(2)
        count_row = QHBoxLayout()
        count_row.setContentsMargins(0, 0, 0, 0)
        count_row.setSpacing(8)
        # 筛选：只按「评论数」过滤。评论为 0 的视频推过去也是白采，
        # 填 1 就筛掉 0 评论的，填更多就是「至少 N 条评论」。
        filter_label = QLabel("评论数 ≥")
        filter_label.setObjectName("mutedLabel")
        count_row.addWidget(filter_label)
        self.min_comment_spin = QSpinBox()
        self.min_comment_spin.setRange(0, 999999)
        self.min_comment_spin.setSpecialValueText("不限")
        self.min_comment_spin.setFixedWidth(96)
        self.min_comment_spin.setToolTip(
            "只显示评论数达到这个数的视频。填 1 = 筛掉 0 评论；填 50 = 只留 50 条评论以上。"
        )
        count_row.addWidget(self.min_comment_spin)
        filter_hint = QLabel("自动生效")
        filter_hint.setObjectName("cardNote")
        count_row.addWidget(filter_hint)
        self.reset_filter_button = QPushButton("重置")
        self.reset_filter_button.setObjectName("secondaryButton")
        self.reset_filter_button.setFixedSize(60, 28)
        self.reset_filter_button.setToolTip("清空筛选，恢复显示全部结果")
        count_row.addWidget(self.reset_filter_button)
        count_row.addStretch(1)
        self.result_count_label = QLabel("共 0 条")
        self.result_count_label.setObjectName("resultCountLabel")
        self.result_count_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        count_row.addWidget(self.result_count_label)
        self.result_refresh_button = QPushButton("刷新")
        self.result_refresh_button.setObjectName("secondaryButton")
        self.result_refresh_button.setFixedSize(74, 28)
        self.result_refresh_button.setToolTip("重新读取视频结果")
        self.result_refresh_button.clicked.connect(self._refresh_results_with_feedback)
        count_row.addWidget(self.result_refresh_button)
        self._apply_action_icons()
        result_layout.addLayout(count_row)
        self.min_comment_spin.valueChanged.connect(self._apply_result_filter)
        self.reset_filter_button.clicked.connect(self._reset_result_filter)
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
        # 其余列固定窄宽（合计 620px，一定小于面板宽度），「视频标题」吃剩余宽度，
        # 窗口多宽标题就多宽，不再出现横向滚动。
        for column, width in {
            # 序号留出四位数的位置；发布时间是「2026-10-31 10:28:18」，
            # 104px 会被截成「2026-10-31 10:…」。
            0: 58, 2: 92, 3: 88, 4: 56, 5: 56, 7: 154, 12: 70, 13: 56, 14: 56,
        }.items():
            self.result_table.setColumnWidth(column, width)
        result_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        # 关键词、UID、SecUID、视频链接、视频 ID 是内部或低频字段，默认收起。
        # 链接没有丢：右键「复制视频链接」照常可用，「显示全部列」可展开。
        self._compact_hidden_columns = (6, 8, 9, 10, 11)
        for column in self._compact_hidden_columns:
            self.result_table.setColumnHidden(column, True)
        self.result_table.verticalHeader().setDefaultSectionSize(30)
        result_layout.addWidget(self.result_table)
        # 先结果后记录：打开视频采集页默认落在「视频结果」
        self.tabs.addTab(result_tab, "视频结果")
        self.tabs.addTab(task_tab, "采集记录")
        # B 的表格页整体是一张雾面卡片：把 Tab 与表格一起收进卡片内边距里，
        # 避免表格直接贴在页面底色上形成一块无边框的白色/深色空面。
        tabs_card = QFrame()
        tabs_card.setObjectName("panel")
        tabs_card_layout = QVBoxLayout(tabs_card)
        tabs_card_layout.setContentsMargins(12, 10, 12, 10)
        tabs_card_layout.setSpacing(8)
        tabs_card_layout.addWidget(self.tabs)
        root.addWidget(tabs_card, 1)
        self.log_panel = CollectionLogPanel(self)
        self._sync_action_state()

    def begin_collection_logs(self, message: str = "采集任务已启动") -> None:
        # 先显示再写内容：面板首次 show() 时才会做一次布局校正，
        # 若先写后显示，首条日志可能落在还没摆正的区域里，看起来像"没有日志"。
        self.log_panel.show()
        self.log_panel.clear()
        self.log_panel.append(message)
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

    def _apply_action_icons(self) -> None:
        """按 B 给采集区按钮补线性图标，主按钮用白图标、其余用主题色。"""
        accent = _theme.color("accent")
        danger = _theme.color("danger")
        muted = _theme.color("muted")
        for button, body, color in (
            (self.start_button, _ACTION_ICONS["play"], "#ffffff"),
            (self.clear_keywords_btn, _ACTION_ICONS["trash"], accent),
            (self.refresh_button, _ACTION_ICONS["refresh"], accent),
            (self.suggest_btn, _ACTION_ICONS["zap"], "#ffffff"),
            (self.stop_button, _ACTION_ICONS["stop"], danger),
            (self.verify_button, _ACTION_ICONS["shield"], accent),
            (self.result_refresh_button, _ACTION_ICONS["refresh"], accent),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        self._apply_action_icons()

    def _clear_keywords(self) -> None:
        if not self.keyword_input.toPlainText().strip():
            show_floating_toast(self, "关键词已经是空的", "warning")
            return
        self.keyword_input.clear()
        show_floating_toast(self, "已清空关键词", "success")

    def _request_keywords(self) -> None:
        if self._keyword_suggester is None or self._suggesting:
            return
        industry = self.industry_input.text().strip()
        if not industry:
            show_floating_toast(self, "先填写所属行业或客户画像", "warning")
            self.industry_input.setFocus()
            return
        self._suggesting = True
        self.suggest_btn.setEnabled(False)
        self.suggest_btn.setText("推荐中…")
        worker = _KeywordWorker(self._keyword_suggester, industry, self)
        worker.done.connect(self._on_keywords_ready)
        worker.failed.connect(self._on_keywords_failed)
        worker.finished.connect(self._on_suggest_finished)
        worker.finished.connect(worker.deleteLater)
        self._suggest_worker = worker
        worker.start()

    def _on_suggest_finished(self) -> None:
        self._suggesting = False
        self.suggest_btn.setText("推荐关键词")
        self.suggest_btn.setEnabled(self._keyword_suggester is not None)

    def _on_keywords_failed(self, message: str) -> None:
        # toast 只有 2.6 秒，失败原因容易被错过；这里用弹窗保证用户看到
        QMessageBox.warning(self, "推荐失败", message or "请稍后再试")

    def _on_keywords_ready(self, keywords) -> None:
        cleaned = [str(item).strip() for item in (keywords or []) if str(item).strip()]
        if not cleaned:
            show_floating_toast(self, "没有拿到关键词，请换个描述再试", "warning")
            return
        dialog = KeywordSuggestionDialog(cleaned, self)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.raise_()
        dialog.activateWindow()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._append_keywords(ai_keywords.parse_keywords(dialog.keywords_text()))

    def _append_keywords(self, keywords: List[str]) -> None:
        existing = self.normalized_keywords()
        merged = list(existing)
        seen = set(existing)
        for keyword in keywords:
            item = str(keyword).strip()
            if item and item not in seen:
                seen.add(item)
                merged.append(item)
        self.keyword_input.setPlainText("\n".join(merged))
        added = len(merged) - len(existing)
        show_floating_toast(self, "已填入 {} 个关键词（新增 {} 个）".format(len(merged), added), "success")

    def normalized_keywords(self) -> List[str]:
        parts = re.split(r"[\r\n,，]+", self.keyword_input.toPlainText())
        return list(dict.fromkeys(item.strip() for item in parts if item.strip()))

    def _refresh_keyword_tags(self, *_args) -> None:
        self.keyword_tags.set_tags(self.normalized_keywords())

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
        self._result_rows = list(rows)
        self._apply_result_filter()

    def min_comment_threshold(self) -> int:
        """当前筛选门槛：0 表示不限。"""
        return int(self.min_comment_spin.value())

    def _apply_result_filter(self, *_args) -> None:
        threshold = self.min_comment_threshold()
        if threshold:
            visible = [
                row for row in self._result_rows
                if int(row.get("comment_count") or 0) >= threshold
            ]
        else:
            visible = list(self._result_rows)
        self._visible_rows = visible
        # 序号按「当前看到的顺序」从 1 重排，筛完不会出现 1、5、9 这种跳号
        self._render_result_rows(visible)
        if threshold:
            self.result_count_label.setText(
                "共 {} 条 · 当前显示 {} 条".format(
                    len(self._result_rows), len(visible)
                )
            )
            self.result_pill.set_text(
                "累计 {} 条 · 显示 {} 条".format(len(self._result_rows), len(visible))
            )
        else:
            self.result_count_label.setText(
                "共 {} 条 · 当前显示 {} 条".format(
                    len(self._result_rows), len(visible)
                )
            )
            self.result_pill.set_text("累计 {} 条".format(len(self._result_rows)))

    def _reset_result_filter(self) -> None:
        """重置评论数门槛，并明确提示已恢复全部结果。"""
        if self.min_comment_spin.value() != 0:
            # valueChanged 会触发一次过滤；这里只负责补齐提示。
            self.min_comment_spin.setValue(0)
        else:
            self._apply_result_filter()
        show_floating_toast(
            self, "已重置筛选，显示全部 {} 条".format(len(self._result_rows)), "success"
        )

    def _refresh_results_with_feedback(self) -> None:
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新视频结果", "success")

    def visible_result_ids(self) -> List[str]:
        """当前筛选结果里的 aweme_id（推送用；没有筛选就是全部）。"""
        return [
            str(row.get("aweme_id") or "")
            for row in self._visible_rows
            if str(row.get("aweme_id") or "")
        ]

    def _render_result_rows(self, rows: List[Dict[str, object]]) -> None:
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
        if busy:
            self.start_button.setText("运行中")
            self.start_button.setEnabled(False)
            self.stop_button.setText("停止")
            self.stop_button.setEnabled(True)
            self.stop_button.setVisible(True)
        else:
            self.start_button.setText("开始采集")
            self.stop_button.setText("停止")
            self.stop_button.setEnabled(True)
            self.stop_button.setVisible(False)
        status_text = message or ("正在采集..." if busy else "")
        self.operation_status.setText(status_text)
        self.operation_status.hide()
        self._sync_action_state()

    def _request_stop(self) -> None:
        """点击停止：先进入“停止中”状态，等任务真正结束后再恢复开始按钮。"""
        if not self._busy:
            return
        self.stop_button.setText("停止中...")
        self.stop_button.setEnabled(False)
        self.stop_requested.emit()

    def set_operation_message(self, message: str) -> None:
        self.operation_status.setText(message)
        self.operation_status.hide()

    def _request_refresh(self) -> None:
        """刷新并给可见反馈（原来点完没有任何提示）。"""
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新采集任务", "success")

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
        menu = QMenu(self)
        style_menu(menu)
        select_all_action = menu.addAction("全选全部记录")
        continue_action = menu.addAction("继续采集未完成关键词")
        delete_action = menu.addAction("删除选中记录")
        clear_action = menu.addAction("取消选择")
        select_all_action.setEnabled(self.task_total > 0)
        delete_action.setEnabled(bool(self._selected_task_ids))
        clear_action.setEnabled(bool(self._selected_task_ids))
        task_id = self.selected_task_id()
        selected_task = next((task for task in self._tasks if task.id == task_id), None)
        # 手动停止的任务状态是 canceled（「已停止」），同样应该能继续跑没采完的关键词；
        # 只放行 paused 会导致「停一次就只能重新输入关键词重采」。
        continue_action.setEnabled(bool(
            selected_task and selected_task.status in ("paused", "canceled")
        ))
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
        menu = QMenu(self)
        style_menu(menu)
        select_all_action = menu.addAction("全选全部结果")
        menu.addSeparator()
        push_all_action = menu.addAction(
            "推送当前结果到评论采集（{} 条）".format(len(self._visible_rows))
        )
        push_new_action = menu.addAction(
            "推送当前结果里的新视频（{} 条）".format(len(self._visible_rows))
        )
        menu.addSeparator()
        # 视频链接列默认收起，所以这里给一条能用的入口，链接不会丢。
        link = ""
        if 0 <= row < self.result_table.rowCount():
            item = self.result_table.item(row, 10)
            link = str(item.text()).strip() if item is not None else ""
        open_link_action = menu.addAction("打开视频链接")
        copy_link_action = menu.addAction("复制视频链接")
        open_link_action.setEnabled(bool(link))
        copy_link_action.setEnabled(bool(link))
        menu.addSeparator()
        show_all_columns = menu.addAction("显示全部列")
        restore_columns_action = menu.addAction("恢复默认列")
        restore_columns_action.setEnabled(any(
            not self.result_table.isColumnHidden(column) for column in self._compact_hidden_columns
        ))
        menu.addSeparator()
        delete_selected_action = menu.addAction("删除选中结果")
        delete_all_action = menu.addAction("删除全部结果")
        select_all_action.setEnabled(self.result_table.rowCount() > 0)
        delete_selected_action.setEnabled(bool(selected_rows))
        delete_all_action.setEnabled(self.result_table.rowCount() > 0)
        # 筛选后一条都不剩时别让人以为「推了 0 条」
        has_visible = bool(self._visible_rows)
        push_all_action.setEnabled(has_visible)
        push_new_action.setEnabled(has_visible)
        chosen = menu.exec(self.result_table.viewport().mapToGlobal(position))
        if chosen == select_all_action:
            self.result_table.selectAll()
        elif chosen == open_link_action:
            QDesktopServices.openUrl(QUrl(link))
        elif chosen == copy_link_action:
            QApplication.clipboard().setText(link)
            show_floating_toast(self, "视频链接已复制", "success")
        elif chosen == show_all_columns:
            for column in range(self.result_table.columnCount()):
                self.result_table.setColumnHidden(column, False)
        elif chosen == restore_columns_action:
            # 回到默认：只隐藏低频列，常用列照旧显示。
            for column in range(self.result_table.columnCount()):
                self.result_table.setColumnHidden(column, column in self._compact_hidden_columns)
        elif chosen == push_all_action:
            self.push_all_requested.emit(self.visible_result_ids())
        elif chosen == push_new_action:
            self.push_new_requested.emit(self.visible_result_ids())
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
        # needs_human / expired 的任务需要一个手动「继续验证」入口，
        # 这个按钮以前构造时 setVisible(False) 就再也没显示过。
        self.verify_button.setVisible(
            selected is not None
            and str(getattr(selected, "status", "")) in ("needs_human", "expired")
            and not self._busy
        )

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
