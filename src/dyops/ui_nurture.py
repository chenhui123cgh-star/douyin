"""自动养号页面。

界面结构对齐参考实现的「自动养号引流」面板：账号池（每个账号一行 + 「配置」）、
开始/停止、实时计数与状态、运行日志；另外用一个「养号记录」页签读本地库里的
运行记录与逐条事件，便于事后核对「哪个号刷了多少条、点了几个赞」。

页面只发信号，浏览器动作在 :mod:`dyops.nurture_runtime`。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QMenu,
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QSlider, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from .models import AccountRecord, SessionStatus
from .nurture_store import (
    NURTURE_EVENT_KINDS,
    NURTURE_MODE_KEYWORD,
    NURTURE_MODE_LABELS,
    NURTURE_MODE_RECOMMEND,
    normalize_nurture_config,
    parse_nurture_keywords,
)
from .ui_common import (
    AccountPickerDialog,
    CardGlyph,
    CollectionLogPanel,
    FlowLayout,
    LivePill,
    PillBadge,
    line_icon,
    show_confirm_dialog,
    show_floating_toast,
    style_menu,
)

from . import theme


_NURTURE_ICONS = {
    "play": '<path d="M7 5v14l11-7Z"/>',
    "pause": (
        '<rect x="7" y="5" width="3" height="14" rx="1"/>'
        '<rect x="14" y="5" width="3" height="14" rx="1"/>'
    ),
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "user": (
        '<circle cx="12" cy="8" r="3.4"/>'
        '<path d="M5 19c.5-4 3-6 7-6s6.5 2 7 6"/>'
    ),
}


RUN_COLUMNS = ("序号", "开始时间", "账号", "模式", "状态", "视频", "点赞", "收藏", "评论", "主页", "原因")





def _install_context_menu(table, handler) -> None:
    """给表格挂右键菜单。"""
    table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    table.customContextMenuRequested.connect(handler)


def _selected_keys(table, column: int = 0):
    """取选中行第 column 列上挂的标识（存在 UserRole 里）。"""
    keys = []
    model = table.selectionModel()
    for index in (model.selectedRows() if model else []):
        item = table.item(index.row(), column)
        if item is None:
            continue
        value = item.data(Qt.ItemDataRole.UserRole)
        if value is not None:
            keys.append(value)
    return keys

class NurtureConfigDialog(QDialog):
    """单账号养号配置。默认值取参考实现「养号配置」弹窗。"""

    def __init__(self, account_name: str, config: Dict[str, object], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("养号配置 · {}".format(account_name))
        config = normalize_nurture_config(config)

        # 原来单列竖排要 860px 高，1366x768 的机器上「保存」直接被顶到屏幕外，
        # 得靠滚动条才点得到。现在改左右两列：左边「刷什么」，右边「怎么刷」，
        # 一屏看完，正常屏幕不再出现滚动条。
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        title = QLabel("养号配置")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("当前配置账号：{}".format(account_name))
        hint.setObjectName("mutedLabel")
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(26)
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(9)
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(9)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem(NURTURE_MODE_LABELS[NURTURE_MODE_RECOMMEND], NURTURE_MODE_RECOMMEND)
        self.mode_combo.addItem(NURTURE_MODE_LABELS[NURTURE_MODE_KEYWORD], NURTURE_MODE_KEYWORD)
        index = max(0, self.mode_combo.findData(str(config["mode"])))
        self.mode_combo.setCurrentIndex(index)
        self.mode_combo.currentIndexChanged.connect(self._sync_mode_ui)
        left_col.addWidget(_field("养号模式", self.mode_combo))

        self.keywords_input = QPlainTextEdit()
        self.keywords_input.setFixedHeight(64)
        self.keywords_input.setPlaceholderText("刷视频关键词，一行一个，例如：\n宠物\n美食\n旅行")
        self.keywords_input.setPlainText(str(config["keywords"] or ""))
        self.keywords_field = _field("关键词（关键词模式必填，一行一个）", self.keywords_input)
        left_col.addWidget(self.keywords_field)

        left_col.addWidget(_section_label("互动筛选（低于数量的直接跳过）"))
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.min_like_spin = QSpinBox()
        self.min_like_spin.setRange(0, 1000000000)
        self.min_like_spin.setSingleStep(1000)
        self.min_like_spin.setSpecialValueText("不限")
        self.min_like_spin.setValue(int(config["min_like_count"]))
        self.min_like_spin.setToolTip("点赞数低于该值的视频不点赞/评论/收藏；0 为不限")
        self.min_comment_spin = QSpinBox()
        self.min_comment_spin.setRange(0, 1000000000)
        self.min_comment_spin.setSingleStep(1000)
        self.min_comment_spin.setSpecialValueText("不限")
        self.min_comment_spin.setValue(int(config["min_comment_count"]))
        self.min_comment_spin.setToolTip("评论数低于该值的视频不点赞/评论/收藏；0 为不限")
        filter_row.addWidget(_field("最低点赞数", self.min_like_spin), 1)
        filter_row.addWidget(_field("最低评论数", self.min_comment_spin), 1)
        left_col.addLayout(filter_row)

        self.skip_nicknames_input = QLineEdit()
        self.skip_nicknames_input.setPlaceholderText("作者昵称包含这些词的直接跳过，多个用逗号分隔")
        self.skip_nicknames_input.setText(str(config["skip_nicknames"] or ""))
        self.skip_nicknames_input.setToolTip("命中任一关键词的视频直接跳过（不看不互动）")
        left_col.addWidget(_field("跳过昵称关键词（逗号分隔）", self.skip_nicknames_input))

        self.skip_topics_input = QLineEdit()
        self.skip_topics_input.setPlaceholderText("作品话题/文案含这些词的直接跳过，多个用逗号分隔")
        self.skip_topics_input.setText(str(config["skip_topics"] or ""))
        self.skip_topics_input.setToolTip("命中任一关键词的视频直接跳过（不看不互动）")
        left_col.addWidget(_field("跳过话题/文案关键词（逗号分隔）", self.skip_topics_input))

        left_col.addWidget(_section_label("互动概率"))
        chance_grid = QHBoxLayout()
        chance_grid.setSpacing(10)
        self.comment_chance, comment_row = _chance_row("打开评论区", int(config["comment_chance"]))
        self.like_chance, like_row = _chance_row("点赞", int(config["like_chance"]))
        chance_grid.addWidget(comment_row, 1)
        chance_grid.addWidget(like_row, 1)
        left_col.addLayout(chance_grid)

        chance_grid2 = QHBoxLayout()
        chance_grid2.setSpacing(10)
        self.collect_chance, collect_row = _chance_row("收藏", int(config["collect_chance"]))
        self.profile_chance, profile_row = _chance_row("进主页", int(config["profile_chance"]))
        chance_grid2.addWidget(collect_row, 1)
        chance_grid2.addWidget(profile_row, 1)
        left_col.addLayout(chance_grid2)
        left_col.addStretch(1)

        # ---- 右列：刷视频节奏、停留时长、频率与滑动 ----
        right_col.addWidget(_section_label("刷视频节奏"))
        grid = QHBoxLayout()
        grid.setSpacing(10)
        self.reseed_spin = QSpinBox()
        self.reseed_spin.setRange(1, 50)
        self.reseed_spin.setValue(int(config["reseed_every"]))
        self.reseed_spin.setToolTip("刷够这么多条后重新去关键词/推荐流取内容源")
        grid.addWidget(_field("每刷几条重新取内容源", self.reseed_spin), 1)

        self.rest_every_spin = QSpinBox()
        self.rest_every_spin.setRange(0, 999)
        self.rest_every_spin.setValue(int(config["rest_every"]))
        self.rest_every_spin.setToolTip("刷够这么多条后休息一会儿；0 为不休息")
        grid.addWidget(_field("刷多少条后休息（0=不休息）", self.rest_every_spin), 1)
        right_col.addLayout(grid)

        rest_row = QHBoxLayout()
        rest_row.setSpacing(8)
        self.rest_min_spin = QSpinBox()
        self.rest_min_spin.setRange(1, 600)
        self.rest_min_spin.setValue(int(config["rest_minutes_min"]))
        self.rest_max_spin = QSpinBox()
        self.rest_max_spin.setRange(1, 600)
        self.rest_max_spin.setValue(int(config["rest_minutes_max"]))
        rest_row.addWidget(_field("休息下限（分钟）", self.rest_min_spin), 1)
        rest_row.addWidget(_field("休息上限（分钟）", self.rest_max_spin), 1)
        right_col.addLayout(rest_row)

        watch_row = QHBoxLayout()
        watch_row.setSpacing(8)
        self.watch_min_spin = QSpinBox()
        self.watch_min_spin.setRange(1, 300)
        self.watch_min_spin.setValue(int(config["watch_seconds_min"]))
        self.watch_max_spin = QSpinBox()
        self.watch_max_spin.setRange(1, 300)
        self.watch_max_spin.setValue(int(config["watch_seconds_max"]))
        self.video_limit_spin = QSpinBox()
        self.video_limit_spin.setRange(0, 9999)
        self.video_limit_spin.setValue(int(config["video_limit"]))
        self.video_limit_spin.setSpecialValueText("无限")
        watch_row.addWidget(_field("观看下限（秒）", self.watch_min_spin), 1)
        watch_row.addWidget(_field("观看上限（秒）", self.watch_max_spin), 1)
        watch_row.addWidget(_field("刷视频数量（0=无限）", self.video_limit_spin), 1)
        right_col.addLayout(watch_row)

        right_col.addWidget(_section_label("启动频率"))
        quota_row = QHBoxLayout()
        quota_row.setSpacing(8)
        self.quota_max_spin = QSpinBox()
        self.quota_max_spin.setRange(0, 99)
        self.quota_max_spin.setSpecialValueText("不限")
        self.quota_max_spin.setValue(int(config["account_window_max"]))
        self.quota_max_spin.setToolTip(
            "同一账号在该时间窗口内最多启动几次养号；按启动次数计，跨任务累计，"
            "重启软件也不清零。超限的账号本轮直接跳过（不排队）。0 为不限"
        )
        self.quota_window_spin = QSpinBox()
        self.quota_window_spin.setRange(1, 1440)
        self.quota_window_spin.setValue(int(config["account_window_minutes"]))
        self.quota_window_spin.setToolTip("上面那个次数限制统计的时间范围（分钟）")
        quota_row.addWidget(_field("每账号最多启动（次，0=不限）", self.quota_max_spin), 1)
        quota_row.addWidget(_field("时间窗口（分钟）", self.quota_window_spin), 1)
        right_col.addLayout(quota_row)

        right_col.addWidget(_section_label("评论区与主页"))
        scroll_row = QHBoxLayout()
        scroll_row.setSpacing(8)
        self.comment_scroll_min = QSpinBox(); self.comment_scroll_min.setRange(0, 20)
        self.comment_scroll_min.setValue(int(config["comment_scroll_min"]))
        self.comment_scroll_min.setToolTip("进评论区后最少滑几下")
        self.comment_scroll_max = QSpinBox(); self.comment_scroll_max.setRange(0, 20)
        self.comment_scroll_max.setValue(int(config["comment_scroll_max"]))
        self.comment_scroll_max.setToolTip("进评论区后最多滑几下")
        scroll_row.addWidget(_field("评论区滑动下限", self.comment_scroll_min), 1)
        scroll_row.addWidget(_field("评论区滑动上限", self.comment_scroll_max), 1)
        right_col.addLayout(scroll_row)

        profile_row_layout = QHBoxLayout()
        profile_row_layout.setSpacing(8)
        self.profile_scroll_min = QSpinBox(); self.profile_scroll_min.setRange(0, 20)
        self.profile_scroll_min.setValue(int(config["profile_scroll_min"]))
        self.profile_scroll_max = QSpinBox(); self.profile_scroll_max.setRange(0, 20)
        self.profile_scroll_max.setValue(int(config["profile_scroll_max"]))
        self.profile_stay_min = QSpinBox(); self.profile_stay_min.setRange(1, 60)
        self.profile_stay_min.setValue(int(config["profile_stay_min"]))
        self.profile_stay_max = QSpinBox(); self.profile_stay_max.setRange(1, 120)
        self.profile_stay_max.setValue(int(config["profile_stay_max"]))
        profile_row_layout.addWidget(_field("主页滑动下限", self.profile_scroll_min), 1)
        profile_row_layout.addWidget(_field("主页滑动上限", self.profile_scroll_max), 1)
        profile_row_layout.addWidget(_field("停留下限（秒）", self.profile_stay_min), 1)
        profile_row_layout.addWidget(_field("停留上限（秒）", self.profile_stay_max), 1)
        right_col.addLayout(profile_row_layout)
        right_col.addStretch(1)

        body.addLayout(left_col, 1)
        body.addLayout(right_col, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        reset = QPushButton("恢复默认值")
        reset.setObjectName("secondaryButton")
        reset.clicked.connect(self._reset_defaults)
        footer.addWidget(reset)
        footer.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setObjectName("primaryButton")
        save.clicked.connect(self.accept)
        footer.addWidget(cancel)
        footer.addWidget(save)
        root.addLayout(footer)

        # 两列之后正常 1080p / 768p 一屏就够；只有极小屏（高缩放的笔记本）才
        # 会放不下，那时再套滚动区兜底，保证「保存」按钮永远点得到。
        screen = self.screen()
        avail_h = screen.availableGeometry().height() if screen is not None else 0
        avail_w = screen.availableGeometry().width() if screen is not None else 0
        want_w = 940
        if avail_w > 0:
            want_w = min(want_w, max(700, avail_w - 60))
        self.setMinimumWidth(min(940, want_w))
        # 高度跟着内容走：写死 700 会在下面留一大片空白，写小了又要滚。
        want_h = max(640, self.sizeHint().height() + 16)
        if avail_h > 0:
            want_h = min(want_h, max(520, avail_h - 80))
        self.resize(want_w, want_h)

        if avail_h > 0 and self.sizeHint().height() > avail_h - 80:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}")
            holder = QWidget()
            inner = QVBoxLayout(holder)
            inner.setContentsMargins(0, 0, 0, 0)
            inner.setSpacing(10)
            while root.count() > 1:  # 保留最后一项（底部按钮）在滚动区外
                inner.addItem(root.takeAt(0))
            scroll.setWidget(holder)
            root.insertWidget(0, scroll)

            # 光有滚动条不够：用户不知道下面还有内容、也不知道能滚。
            # 没滚到底时常驻一行提示，到底自动消失。
            hint_label = QLabel("↓ 下方还有内容，可上下滚动")
            hint_label.setObjectName("mutedLabel")
            hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint_label.setVisible(False)
            root.insertWidget(1, hint_label)
            bar = scroll.verticalScrollBar()
            bar.setStyleSheet(
                "QScrollBar:vertical{width:10px;background:transparent;}"
                "QScrollBar::handle:vertical{min-height:28px;border-radius:5px;}"
            )

            def _sync_scroll_hint(*_args) -> None:
                hint_label.setVisible(bar.maximum() > 0 and bar.value() < bar.maximum())

            bar.rangeChanged.connect(_sync_scroll_hint)
            bar.valueChanged.connect(_sync_scroll_hint)
            _sync_scroll_hint()

            self.setMaximumHeight(max(520, avail_h - 80))

        self._sync_mode_ui()

    def _sync_mode_ui(self, *_args) -> None:
        is_keyword = self.mode_combo.currentData() == NURTURE_MODE_KEYWORD
        self.keywords_field.setVisible(is_keyword)

    def _reset_defaults(self) -> None:
        config = normalize_nurture_config(None)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(config["mode"])))
        self.keywords_input.setPlainText(str(config["keywords"] or ""))
        self.reseed_spin.setValue(int(config["reseed_every"]))
        self.rest_every_spin.setValue(int(config["rest_every"]))
        self.rest_min_spin.setValue(int(config["rest_minutes_min"]))
        self.rest_max_spin.setValue(int(config["rest_minutes_max"]))
        self.watch_min_spin.setValue(int(config["watch_seconds_min"]))
        self.watch_max_spin.setValue(int(config["watch_seconds_max"]))
        self.video_limit_spin.setValue(int(config["video_limit"]))
        self.quota_max_spin.setValue(int(config["account_window_max"]))
        self.quota_window_spin.setValue(int(config["account_window_minutes"]))
        self.comment_chance.setValue(int(config["comment_chance"]))
        self.like_chance.setValue(int(config["like_chance"]))
        self.collect_chance.setValue(int(config["collect_chance"]))
        self.profile_chance.setValue(int(config["profile_chance"]))
        self.comment_scroll_min.setValue(int(config["comment_scroll_min"]))
        self.comment_scroll_max.setValue(int(config["comment_scroll_max"]))
        self.profile_scroll_min.setValue(int(config["profile_scroll_min"]))
        self.profile_scroll_max.setValue(int(config["profile_scroll_max"]))
        self.profile_stay_min.setValue(int(config["profile_stay_min"]))
        self.profile_stay_max.setValue(int(config["profile_stay_max"]))
        self.min_like_spin.setValue(int(config["min_like_count"]))
        self.min_comment_spin.setValue(int(config["min_comment_count"]))
        self.skip_nicknames_input.setText(str(config["skip_nicknames"] or ""))
        self.skip_topics_input.setText(str(config["skip_topics"] or ""))

    def values(self) -> Dict[str, object]:
        return normalize_nurture_config(
            {
                "mode": self.mode_combo.currentData(),
                "keywords": self.keywords_input.toPlainText(),
                "reseed_every": self.reseed_spin.value(),
                "rest_every": self.rest_every_spin.value(),
                "rest_minutes_min": self.rest_min_spin.value(),
                "rest_minutes_max": self.rest_max_spin.value(),
                "watch_seconds_min": self.watch_min_spin.value(),
                "watch_seconds_max": self.watch_max_spin.value(),
                "video_limit": self.video_limit_spin.value(),
                "account_window_max": self.quota_max_spin.value(),
                "account_window_minutes": self.quota_window_spin.value(),
                "comment_chance": self.comment_chance.value(),
                "like_chance": self.like_chance.value(),
                "collect_chance": self.collect_chance.value(),
                "profile_chance": self.profile_chance.value(),
                "comment_scroll_min": self.comment_scroll_min.value(),
                "comment_scroll_max": self.comment_scroll_max.value(),
                "profile_scroll_min": self.profile_scroll_min.value(),
                "profile_scroll_max": self.profile_scroll_max.value(),
                "profile_stay_min": self.profile_stay_min.value(),
                "profile_stay_max": self.profile_stay_max.value(),
                "min_like_count": self.min_like_spin.value(),
                "min_comment_count": self.min_comment_spin.value(),
                "skip_nicknames": self.skip_nicknames_input.text(),
                "skip_topics": self.skip_topics_input.text(),
            }
        )


class NurturePage(QWidget):
    start_requested = Signal(object)
    stop_requested = Signal()
    pause_requested = Signal()
    refresh_requested = Signal()

    # 底部运行日志卡（长卡片）的固定高度；窗口低于 700px 时用紧凑值。
    LOG_CARD_HEIGHT = 150
    LOG_CARD_HEIGHT_COMPACT = 150

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.database = None
        self._accounts: List[AccountRecord] = []
        self._configs: Dict[str, Dict[str, object]] = {}
        self._row_boxes: Dict[str, QCheckBox] = {}
        self._counter_text = "已刷 0 条"
        self._busy = False
        self._running = False

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(10)

        page_head = QHBoxLayout()
        page_head.setContentsMargins(0, 0, 0, 0)
        page_head.setSpacing(10)
        page_title = QLabel("自动养号")
        page_title.setObjectName("pageTitle")
        page_head.addWidget(page_title)
        page_subtitle = QLabel("模拟正常浏览行为，按模式与频率控制节奏")
        page_subtitle.setObjectName("pageSubtitle")
        page_head.addWidget(page_subtitle)
        page_head.setAlignment(page_subtitle, Qt.AlignmentFlag.AlignBottom)
        page_head.addStretch(1)
        self.header_pill = LivePill("0 个账号已选 · 今日 0 条视频")
        page_head.addWidget(self.header_pill)
        root.addLayout(page_head)

        controls = QFrame()
        controls.setObjectName("collectionControls")
        form = QVBoxLayout(controls)
        form.setContentsMargins(16, 12, 16, 12)
        form.setSpacing(9)

        card_head = QHBoxLayout()
        card_head.setContentsMargins(0, 0, 0, 0)
        card_head.setSpacing(7)
        card_head.addWidget(CardGlyph("user"))
        card_title = QLabel("养号控制")
        card_title.setObjectName("panelTitle")
        card_head.addWidget(card_title)
        card_note = QLabel("账号、模式与运行状态")
        card_note.setObjectName("cardNote")
        card_head.addWidget(card_note)
        card_head.addStretch(1)
        self.status_badge = PillBadge("未运行", "neutral")
        card_head.addWidget(self.status_badge)
        # 账号工具按钮按 B 放在卡头 actions 内，和运行状态徽章同一行。
        self.select_all_button = QPushButton("全选")
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.clear_button = QPushButton("清空")
        self.clear_button.clicked.connect(lambda: self._set_all_checked(False))
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self._request_refresh)
        for button in (self.select_all_button, self.clear_button, self.refresh_button):
            button.setObjectName("chipButton")
            button.setFixedSize(52, 30)

        # 运行控制与刷新统一放卡头右侧；统计只占单独一行文字。
        self.start_button = QPushButton("开始养号")
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._request_start)
        self.pause_button = QPushButton("暂停")
        self.pause_button.setObjectName("secondaryButton")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.pause_requested)
        self.stop_button = QPushButton("停止")
        self.stop_button.setObjectName("secondaryButton")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_requested)
        card_head.addWidget(self.pause_button)
        card_head.addWidget(self.start_button)
        card_head.addWidget(self.stop_button)
        card_head.addWidget(self.refresh_button)
        form.addLayout(card_head)

        heading = QHBoxLayout()
        heading.setSpacing(12)
        self.counter_label = QLabel(self._counter_text)
        self.counter_label.setObjectName("mutedLabel")
        heading.addWidget(self.counter_label)
        self.today_label = QLabel("今日：0 个账号 / 0 条视频")
        self.today_label.setObjectName("mutedLabel")
        heading.addWidget(self.today_label)
        heading.addStretch(1)
        form.addLayout(heading)
        # 账号区：默认按钮 + 已选账号标签；未选的收进「选择账号」弹窗
        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        account_caption = QLabel("养号账号")
        account_caption.setObjectName("fieldLabel")
        account_row.addWidget(account_caption, 0, Qt.AlignmentFlag.AlignVCenter)
        self.account_area = QScrollArea()
        self.account_area.setWidgetResizable(True)
        self.account_area.setFixedHeight(40)
        self.account_area.setObjectName("accountStrip")
        self.account_area.setToolTip("这里只显示已选账号；标签上的 × 可取消，右侧「选择账号」可增删。")
        self.account_host = QWidget()
        self.account_host.setObjectName("accountHost")
        self.account_layout = FlowLayout(self.account_host, margin=6, spacing=6)
        self.account_area.setWidget(self.account_host)
        account_row.addWidget(self.account_area, 1)
        self.picker_button = QPushButton("选择账号")
        self.picker_button.setObjectName("secondaryButton")
        self.picker_button.setFixedSize(116, 30)
        self.picker_button.setToolTip("勾选要养号的账号")
        self.picker_button.clicked.connect(self._open_account_picker)
        account_row.addWidget(self.select_all_button, 0, Qt.AlignmentFlag.AlignVCenter)
        account_row.addWidget(self.clear_button, 0, Qt.AlignmentFlag.AlignVCenter)
        account_row.addWidget(self.picker_button, 0, Qt.AlignmentFlag.AlignVCenter)
        form.addLayout(account_row)
        self._apply_action_icons()
        self._checked_ids: set = set()

        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self.operation_status = QLabel("")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setVisible(False)
        action_row.addWidget(self.operation_status)
        form.addLayout(action_row)
        root.addWidget(controls, 1)

        # 只剩「养号记录」一张表，没必要再套一层页签（一个标签孤零零挂着很怪）。
        self.run_table = QTableWidget(0, len(RUN_COLUMNS))
        self.run_table.setObjectName("denseResultTable")
        self.run_table.setHorizontalHeaderLabels(list(RUN_COLUMNS))
        # 「原因」列吃剩余宽度：11 列固定宽合计超过面板，横向滚动会让最右的
        # 原因（账号为什么停）永远看不到。其余列压窄，原因列自适应。
        # 序号放得下三位数、开始时间放得下「2026-10-31 10:28:18」（实测需 153px）。
        _configure_table(self.run_table, (56, 156, 110, 88, 76, 52, 52, 52, 52, 60, 160))
        self.run_table.horizontalHeader().setSectionResizeMode(10, QHeaderView.ResizeMode.Stretch)
        _install_context_menu(self.run_table, self._run_table_menu)
        form.addWidget(self.run_table, 1)
        records_pager = QHBoxLayout()
        records_pager.setContentsMargins(0, 6, 0, 0)
        records_pager.setSpacing(8)
        records_pager.addStretch(1)
        self.run_count_label = QLabel("共 0 条运行记录")
        self.run_count_label.setObjectName("cardNote")
        records_pager.addWidget(self.run_count_label)
        self.run_fail_badge = PillBadge("失败 0", "bad")
        self.run_fail_badge.setVisible(False)
        records_pager.addWidget(self.run_fail_badge)
        form.addLayout(records_pager)

        # 运行日志只写不显示：完整轨迹统一在「实况大屏」看，功能页把整屏留给表格。
        self.log_panel = CollectionLogPanel(self, draggable=False)
        self.log_panel.title_label.setText("运行日志")
        self.log_panel.setFixedHeight(self.LOG_CARD_HEIGHT)
        root.addWidget(self.log_panel, 0)
        self._apply_log_card_height(self.LOG_CARD_HEIGHT)

    # ------------------------------------------------------------------ 外部

    def set_database(self, database) -> None:
        self.database = database
        self.refresh_records()

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        self._accounts = list(accounts)
        if self.database is not None:
            self._configs = self.database.list_nurture_configs()
        self._checked_ids = {
            account.id for account in self._accounts
            if account.enabled and int((self._configs.get(account.id) or {}).get("checked") or 0)
        }
        self._rebuild_account_rows()
        self._update_header_pill()

    def _update_header_pill(self) -> None:
        if not hasattr(self, "header_pill"):
            return
        selected = len(getattr(self, "_checked_ids", set()))
        videos = 0
        database = getattr(self, "database", None)
        if database is not None:
            try:
                videos = int(database.nurture_today_totals().get("videos", 0))
            except Exception:
                videos = 0
        self.header_pill.set_text(
            "{} 个账号已选 · 今日 {} 条视频".format(selected, videos)
        )

    def _apply_action_icons(self) -> None:
        """开始/暂停/停止/选择账号按 B 补线性图标，颜色跟随主题。"""
        accent = theme.color("accent")
        muted = theme.color("muted")
        for button, body, color in (
            (self.start_button, _NURTURE_ICONS["play"], "#ffffff"),
            (self.pause_button, _NURTURE_ICONS["pause"], accent),
            (self.stop_button, _NURTURE_ICONS["stop"], accent),
            (self.picker_button, _NURTURE_ICONS["user"], accent),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        self._apply_action_icons()
        self.header_pill.refresh_theme()
        self.status_badge.refresh_theme()
        self.run_fail_badge.refresh_theme()

    def checked_account_ids(self) -> List[str]:
        order = {account.id: index for index, account in enumerate(self._accounts)}
        return sorted((aid for aid in self._checked_ids if aid in order), key=lambda aid: order[aid])

    def start_payload(self) -> Dict[str, object]:
        return {"account_ids": self.checked_account_ids()}

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self._running = busy
        self.start_button.setEnabled(not busy)
        # 按钮自身要能看出「在跑」：文字变化 + 禁用，避免点了没反应的感觉
        self.start_button.setText("养号中…" if busy else "开始养号")
        self.pause_button.setEnabled(busy)
        self.pause_button.setText("暂停")
        self.stop_button.setEnabled(busy)
        self.stop_button.setText("停止")
        self.refresh_button.setEnabled(not busy)
        # 运行中锁住账号与配置入口：改了也只对下一轮生效，用户会以为没保存上。
        for button in (self.picker_button, self.select_all_button, self.clear_button):
            button.setEnabled(not busy)
        self.account_area.setEnabled(not busy)
        self.picker_button.setToolTip(
            "养号运行中，账号与配置已锁定；停止后可修改" if busy else "勾选要养号的账号"
        )
        self.status_badge.set_text("运行中" if busy else "未运行")
        self.status_badge.set_tone("ok" if busy else "neutral")
        # 运行信息只进日志面板：operation_status 挂在参数卡里，镜像一份就会在
        # 「参数」区域冒出日志行；运行态已经由上面的 status_badge 表达。
        if busy:
            self.begin_collection_logs(message or "养号已启动")

    def append_collection_log(self, message: str) -> None:
        self.log_panel.append(message)
        self._update_counter(message)

    def begin_collection_logs(self, message: str = "") -> None:
        self.log_panel.clear()
        if message:
            self.log_panel.append(message)

    def mark_stopping(self) -> None:
        """点「停止」后到真正停下之间的中间态，给用户明确反馈。"""
        self.start_button.setEnabled(False)
        self.start_button.setText("正在停止…")
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.stop_button.setText("停止中…")
        self.status_badge.set_text("停止中")
        self.status_badge.set_tone("warn")

    def pause_toggle_label(self, paused: bool) -> None:
        """暂停/继续按钮的文案与状态：暂停后按钮变成「继续」。"""
        self.pause_button.setText("继续" if paused else "暂停")
        self.status_badge.set_text("已暂停" if paused else "运行中")
        self.status_badge.set_tone("warn" if paused else "ok")

    def show_log(self) -> None:
        self.log_panel.show()

    def _toggle_log(self) -> None:  # 兼容旧调用：日志常驻，不再隐藏
        self.log_panel.show()

    def apply_run_result(self, result: object) -> None:
        data = result if isinstance(result, dict) else {}
        skipped = int(data.get("skipped") or 0)
        live_skipped = int(data.get("live_skipped") or 0)
        tail = ""
        if skipped:
            tail += "，{} 个账号因频率上限跳过".format(skipped)
        if live_skipped:
            tail += "，{} 个账号因一直进直播间提前结束".format(live_skipped)
        self.append_collection_log(
            "养号结束：{} 个账号，共刷 {} 条，点赞 {}{}。".format(
                data.get("accounts", 0), data.get("videos", 0), data.get("likes", 0), tail,
            )
        )
        self.set_busy(False)
        self.status_badge.set_text("已停止")
        self.status_badge.set_tone("neutral")
        self.refresh_records()

    def refresh_records(self) -> None:
        if self.database is None:
            return
        runs = self.database.list_nurture_runs(limit=200)
        self.run_table.setRowCount(len(runs))
        for index, row in enumerate(runs):
            values = (
                str(index + 1),
                _format_time(row.get("started_at")),
                str(row.get("account_name") or ""),
                NURTURE_MODE_LABELS.get(str(row.get("mode") or ""), str(row.get("mode") or "")),
                _run_state_label(str(row.get("state") or "")),
                str(row.get("videos_watched") or 0),
                str(row.get("likes") or 0),
                str(row.get("collects") or 0),
                str(row.get("comments_opened") or 0),
                str(row.get("profiles_visited") or 0),
                str(row.get("reason") or ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 1:
                    item.setData(Qt.ItemDataRole.UserRole, row.get("id"))
                self.run_table.setItem(index, column, item)

        try:
            totals = self.database.nurture_today_totals()
            self.today_label.setText(
                "今日：{} 个账号 / {} 条视频 / {} 次点赞".format(
                    totals.get("accounts", 0), totals.get("videos", 0), totals.get("likes", 0),
                )
            )
        except Exception:
            pass
        self._update_header_pill()

        self.run_count_label.setText("共 {} 条运行记录".format(len(runs)))
        failed = sum(1 for row in runs if str(row.get("state") or "") == "failed")
        self.run_fail_badge.set_text("失败 {}".format(failed))
        self.run_fail_badge.setVisible(bool(failed))

    def _run_table_menu(self, position) -> None:
        if self.database is None:
            return
        menu = QMenu(self)
        style_menu(menu)
        delete_action = menu.addAction("删除选中记录")
        menu.addSeparator()
        clear_action = menu.addAction("清空全部养号记录")
        model = self.run_table.selectionModel()
        delete_action.setEnabled(bool(model.selectedRows()) if model else False)
        chosen = menu.exec(self.run_table.viewport().mapToGlobal(position))
        if chosen is delete_action:
            keys = _selected_keys(self.run_table, 1)
            if not keys:
                return
            if not show_confirm_dialog(
                self,
                "删除养号记录",
                "确定删除选中的 {} 条养号记录吗？".format(len(keys)),
                confirm_text="删除",
                cancel_text="取消",
                danger=True,
            ):
                return
            removed = self.database.delete_nurture_runs(keys)
            self.append_collection_log("已删除 {} 条养号记录".format(removed))
            self.refresh_records()
        elif chosen is clear_action:
            if not show_confirm_dialog(
                self,
                "清空养号记录",
                "确定清空全部养号记录吗？此操作不可恢复。",
                confirm_text="全部清空",
                cancel_text="取消",
                danger=True,
            ):
                return
            removed = self.database.clear_nurture_runs()
            self.append_collection_log("已清空养号记录（{} 条）".format(removed))
            self.refresh_records()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 窗口压扁时收一点日志卡高度，别把上方表格挤没。
        wanted = (
            self.LOG_CARD_HEIGHT_COMPACT if self.height() < 700 else self.LOG_CARD_HEIGHT
        )
        if self.log_panel.height() != wanted:
            self._apply_log_card_height(wanted)

    def _apply_log_card_height(self, height: int) -> None:
        self.log_panel.setMinimumHeight(height)
        self.log_panel.setMaximumHeight(height)

    # ------------------------------------------------------------------ 内部

    def _update_counter(self, message: str) -> None:
        marker = "观看第 "
        if marker in message:
            tail = message.split(marker, 1)[1]
            number = tail.split(" ", 1)[0]
            if number.isdigit():
                self._counter_text = "本条账号已刷 {} 条".format(number)
                self.counter_label.setText(self._counter_text)

    def _request_refresh(self) -> None:
        """刷新并给可见反馈（原来点完没有任何提示）。"""
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新账号与养号记录", "success")

    def _request_start(self) -> None:
        if not self.checked_account_ids():
            show_floating_toast(self, "请先勾选至少一个养号账号", "error")
            return
        self.start_requested.emit(self.start_payload())

    def _rebuild_account_rows(self) -> None:
        self._update_header_pill()
        while self.account_layout.count():
            item = self.account_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        usable = [account for account in self._accounts if account.enabled]
        if not usable:
            self.account_layout.addWidget(_muted("暂无可用账号，请先在「账号管理」登录并启用"))
            return

        by_id = {account.id: account for account in usable}
        checked_ids = self.checked_account_ids()
        visible_ids = [account_id for account_id in checked_ids if account_id in by_id]
        if not visible_ids:
            self.account_layout.addWidget(
                _muted("未选择账号，点右侧「选择账号」")
            )
            return
        # 单行只铺 3 个标签，其余折叠成 +N，避免账号多时换行被 40px 高度裁掉。
        chip_limit = 3
        for account_id in visible_ids[:chip_limit]:
            self.account_layout.addWidget(self._account_tag(by_id[account_id]))
        hidden_ids = visible_ids[chip_limit:]
        if hidden_ids:
            hidden_names = "、".join(
                by_id[account_id].nickname
                or by_id[account_id].display_name
                or account_id
                for account_id in hidden_ids
            )
            overflow = QPushButton("+{}".format(len(hidden_ids)))
            overflow.setObjectName("accountOverflowTag")
            overflow.setFixedHeight(26)
            overflow.setCursor(Qt.CursorShape.PointingHandCursor)
            overflow.setToolTip("还有 {} 个已选账号：{}\n点此打开账号选择".format(
                len(hidden_ids), hidden_names
            ))
            overflow.clicked.connect(self._open_account_picker)
            self.account_layout.addWidget(overflow)

    def _account_tag(self, account) -> QWidget:
        name = account.nickname or account.display_name or account.id
        tag = QFrame()
        tag.setObjectName("accountTag")
        tag.setFixedHeight(26)
        layout = QHBoxLayout(tag)
        layout.setContentsMargins(8, 0, 2, 0)
        layout.setSpacing(2)
        label = QLabel(name)
        label.setObjectName("accountTagLabel")
        label.setToolTip(name)
        layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        remove = QPushButton("×")
        remove.setObjectName("tagClose")
        remove.setFixedSize(16, 16)
        remove.setToolTip("取消选择")
        remove.clicked.connect(lambda _checked=False, a=account: self._toggle_account(a.id, False))
        layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignVCenter)
        return tag

    def _toggle_account(self, account_id: str, checked: bool) -> None:
        if checked:
            self._checked_ids.add(account_id)
        else:
            self._checked_ids.discard(account_id)
        self._persist_checked()
        self._rebuild_account_rows()

    def _open_account_picker(self) -> None:
        if self._busy:
            show_floating_toast(self, "养号运行中不能改账号或配置，请先停止", "warning")
            return
        usable = [account for account in self._accounts if account.enabled]
        dialog = AccountPickerDialog(
            "选择要养号的账号",
            usable,
            self._checked_ids,
            config_summary=lambda account: _summary_text(self._configs.get(account.id) or {}),
            on_config=self._open_config,
            parent=self,
        )
        dialog.exec()
        self._checked_ids = set(dialog.checked_ids())
        self._persist_checked()
        self._rebuild_account_rows()

    def _set_all_checked(self, checked: bool) -> None:
        usable = [account.id for account in self._accounts if account.enabled]
        self._checked_ids = set(usable) if checked else set()
        self._persist_checked()
        self._rebuild_account_rows()
        if not usable:
            show_floating_toast(self, "暂无可选账号", "warning")
        elif checked:
            show_floating_toast(
                self, "已选择全部 {} 个账号".format(len(usable)), "success"
            )
        else:
            show_floating_toast(self, "已清空账号选择", "success")

    def _persist_checked(self) -> None:
        if self.database is None:
            return
        checked = list(self._checked_ids)
        unchecked = [
            account.id for account in self._accounts
            if account.enabled and account.id not in self._checked_ids
        ]
        try:
            self.database.set_nurture_checked(checked, True)
            self.database.set_nurture_checked(unchecked, False)
        except Exception:
            pass
        for account_id in list(self._checked_ids) + unchecked:
            config = dict(self._configs.get(account_id) or {})
            config["checked"] = 1 if account_id in self._checked_ids else 0
            self._configs[account_id] = config

    def _open_config(self, account: AccountRecord) -> None:
        if self.database is None:
            return
        if self._busy:
            show_floating_toast(self, "养号运行中不能改配置，请先停止", "warning")
            return
        config = self.database.get_nurture_config(account.id)
        dialog = NurtureConfigDialog(account.nickname or account.id, config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        saved = self.database.save_nurture_config(account.id, dialog.values())
        self._configs[account.id] = saved
        self._rebuild_account_rows()
        show_floating_toast(self, "已保存「{}」的养号配置".format(account.nickname or account.id))

    def _start_single(self, account: AccountRecord) -> None:
        self._checked_ids = {account.id}
        self._persist_checked()
        self._rebuild_account_rows()
        self.start_requested.emit({"account_ids": [account.id]})


def _summary_text(config: Dict[str, object]) -> str:
    if not config:
        return "未配置 · 默认推荐页养号"
    mode = NURTURE_MODE_LABELS.get(str(config.get("mode") or ""), "推荐页养号")
    parts = [mode]
    if str(config.get("mode")) == NURTURE_MODE_KEYWORD:
        keywords = parse_nurture_keywords(config.get("keywords"))
        parts.append("关键词 {}".format("/".join(keywords[:3]) or "未填写"))
    parts.append("看 {}-{}s".format(config.get("watch_seconds_min"), config.get("watch_seconds_max")))
    parts.append("赞 {:.0f}%".format(float(config.get("like_chance") or 0)))
    limit = int(config.get("video_limit") or 0)
    parts.append("数量 {}".format(limit if limit else "不限"))
    window_max = int(config.get("account_window_max") or 0)
    if window_max:
        parts.append("频率 {}/{}min".format(window_max, int(config.get("account_window_minutes") or 60)))
    return " · ".join(parts)


def _run_state_label(state: str) -> str:
    return {
        "running": "运行中",
        "completed": "已完成",
        "stopped": "已停止",
        "failed": "失败",
        "interrupted": "已中断",
        "skipped": "已跳过",
        "live_skipped": "直播多，已跳过",
    }.get(state, state or "—")


def _configure_table(table: QTableWidget, widths) -> None:
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().setVisible(False)
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for column, width in enumerate(widths):
        table.setColumnWidth(column, width)
    table.verticalHeader().setDefaultSectionSize(30)


def _field(label_text: str, widget: QWidget) -> QWidget:
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    label = QLabel(label_text)
    label.setObjectName("fieldLabel")
    layout.addWidget(label)
    layout.addWidget(widget)
    return holder


def _field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


def _section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("compactSectionTitle")
    return label


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("mutedLabel")
    return label


def _chance_row(title: str, value: int):
    """概率控件：滑块 + 百分比标签，返回 (slider, 容器)。"""
    holder = QWidget()
    holder.setMinimumWidth(200)
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    head = QHBoxLayout()
    head.setSpacing(6)
    label = QLabel(title)
    label.setObjectName("fieldLabel")
    value_label = QLabel("{}%".format(value))
    value_label.setObjectName("mutedLabel")
    # 百分比紧跟在标题后面：靠右对齐时两块滑块并排会看成「70% 点赞 30%」
    head.addWidget(label)
    head.addWidget(value_label)
    head.addStretch(1)
    layout.addLayout(head)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(value)
    slider.valueChanged.connect(lambda v, lb=value_label: lb.setText("{}%".format(v)))
    layout.addWidget(slider)
    return slider, holder


def _format_time(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return "—"
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")
