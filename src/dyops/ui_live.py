"""「直播截流」页面：一页两张数据表（直播间 / 弹幕）+ 底部日志。

配置类操作全部收进三个弹窗，页面只负责看数据：
- 采集配置弹窗：关键词 + 每词数量 + 批量链接
- 筛选弹窗：标题关键词 / 在线人数 / 来源关键词 / 状态（就地过滤，不再有独立页签）
- 获客设置弹窗：关键词 A/B、排除词、黑名单、最少长度、消息类型、仅保留 secUid、作用范围

页面不跑浏览器：采集/监控/推送都通过信号交给 MainWindow，和评论采集一致。
"""
from __future__ import annotations

import csv
import json
from datetime import datetime
from typing import Dict, List, Optional, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import live_accounts, live_engine, live_rules
from .database import Database
from .ui_common import CollectionLogPanel, LivePill, line_icon, show_confirm_dialog, show_floating_toast

_LIVE_ICONS = {
    "collect": '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    "filter": '<path d="M4 4h16l-6 8v6l-4 2v-8Z"/>',
    "rules": '<path d="M4 6h16"/><path d="M7 12h10"/><path d="M10 18h4"/>',
    "play": '<path d="M7 5v14l11-7Z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "refresh": '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v6h-6"/>',
    "export": '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 21h16"/>',
    "send": '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
}

_STATUS_LABELS = {
    "pending": "待筛选",
    "filtered": "已筛选",
    "monitoring": "监控中",
    "stopped": "已停止",
    "ended": "已结束",
    "error": "异常",
}
_STATUS_FILTERS = (
    ("", "全部状态"),
    ("pending", "待筛选"),
    ("monitoring", "监控中"),
    ("stopped", "已停止"),
    ("ended", "已结束"),
)
_TYPE_LABELS = live_rules.TYPE_LABELS


class CollectDialog(QDialog):
    """采集配置：关键词 + 每词数量 + 批量链接。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("采集直播间")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        layout.addWidget(_field_label("关键词列表 · 一行一个"))
        self.keyword_input = QPlainTextEdit()
        self.keyword_input.setPlaceholderText("例如：\n二手车\n租房\n美甲")
        self.keyword_input.setFixedHeight(110)
        layout.addWidget(self.keyword_input)

        row = QHBoxLayout()
        row.addWidget(QLabel("每个关键词采集"))
        self.per_keyword = QComboBox()
        for value in (30, 50, 100, 200, 500):
            self.per_keyword.addItem("{} 个直播间".format(value), value)
        self.per_keyword.setCurrentIndex(1)
        row.addWidget(self.per_keyword)
        row.addStretch(1)
        layout.addLayout(row)

        layout.addWidget(_field_label("直播间链接 · 一行一条（也支持短链 / reflow 分享链）"))
        self.link_input = QPlainTextEdit()
        self.link_input.setPlaceholderText("https://live.douyin.com/758179738831")
        self.link_input.setFixedHeight(74)
        layout.addWidget(self.link_input)

        buttons = QDialogButtonBox()
        self.search_button = QPushButton("按关键词采集")
        self.search_button.setObjectName("primaryButton")
        self.link_button = QPushButton("只添加链接")
        cancel = QPushButton("取消")
        buttons.addButton(self.search_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.link_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(cancel, QDialogButtonBox.ButtonRole.RejectRole)
        cancel.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def keywords(self) -> List[str]:
        return [line.strip() for line in self.keyword_input.toPlainText().splitlines() if line.strip()]

    def links(self) -> List[str]:
        return [line.strip() for line in self.link_input.toPlainText().splitlines() if line.strip()]


class FilterDialog(QDialog):
    """筛选：标题关键词 / 在线人数 / 来源关键词 / 状态。"""

    def __init__(self, criteria: Dict[str, object], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("筛选直播间")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        layout.addWidget(_field_label("标题 / 主播包含"))
        self.title_kw = QLineEdit(str(criteria.get("title_kw") or ""))
        self.title_kw.setPlaceholderText("留空不限制")
        layout.addWidget(self.title_kw)

        layout.addWidget(_field_label("在线人数"))
        row = QHBoxLayout()
        self.user_min = QSpinBox()
        self.user_min.setRange(0, 1_000_000)
        self.user_min.setSpecialValueText("不限")
        self.user_min.setValue(int(criteria.get("user_min") or 0))
        self.user_max = QSpinBox()
        self.user_max.setRange(0, 1_000_000)
        self.user_max.setSpecialValueText("不限")
        self.user_max.setValue(int(criteria.get("user_max") or 0))
        row.addWidget(self.user_min)
        row.addWidget(QLabel("—"))
        row.addWidget(self.user_max)
        row.addStretch(1)
        layout.addLayout(row)

        layout.addWidget(_field_label("来源关键词包含"))
        self.keyword_kw = QLineEdit(str(criteria.get("keyword_kw") or ""))
        self.keyword_kw.setPlaceholderText("留空不限制")
        layout.addWidget(self.keyword_kw)

        layout.addWidget(_field_label("状态"))
        self.status = QComboBox()
        for value, label in _STATUS_FILTERS:
            self.status.addItem(label, value)
        index = self.status.findData(str(criteria.get("status") or ""))
        if index >= 0:
            self.status.setCurrentIndex(index)
        layout.addWidget(self.status)

        buttons = QDialogButtonBox()
        ok = QPushButton("应用筛选")
        ok.setObjectName("primaryButton")
        reset = QPushButton("清空条件")
        cancel = QPushButton("取消")
        buttons.addButton(ok, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(reset, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.addButton(cancel, QDialogButtonBox.ButtonRole.RejectRole)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        reset.clicked.connect(self._reset)
        layout.addWidget(buttons)

    def _reset(self) -> None:
        self.title_kw.clear()
        self.user_min.setValue(0)
        self.user_max.setValue(0)
        self.keyword_kw.clear()
        self.status.setCurrentIndex(0)

    def criteria(self) -> Dict[str, object]:
        return {
            "title_kw": self.title_kw.text().strip(),
            "user_min": int(self.user_min.value()),
            "user_max": int(self.user_max.value()),
            "keyword_kw": self.keyword_kw.text().strip(),
            "status": str(self.status.currentData() or ""),
        }


class RulesDialog(QDialog):
    """获客设置：作用范围 + 全部筛选规则。"""

    def __init__(self, scopes: Sequence[tuple], current: str, rules: Dict[str, object], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("获客设置")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(6)

        row = QHBoxLayout()
        row.addWidget(QLabel("规则作用范围"))
        self.scope = QComboBox()
        for value, label in scopes:
            self.scope.addItem(label, value)
        index = self.scope.findData(current)
        if index >= 0:
            self.scope.setCurrentIndex(index)
        self.scope.setMinimumWidth(220)
        row.addWidget(self.scope)
        row.addStretch(1)
        layout.addLayout(row)

        layout.addWidget(_field_label("关键词 A（组内 OR，用 | 分隔）"))
        self.kw_a = QPlainTextEdit(str(rules.get("kwA") or ""))
        self.kw_a.setPlaceholderText("怎么买|多少钱|求链接")
        self.kw_a.setFixedHeight(52)
        layout.addWidget(self.kw_a)

        layout.addWidget(_field_label("关键词 B（组内 OR，与 A 是 AND）"))
        self.kw_b = QPlainTextEdit(str(rules.get("kwB") or ""))
        self.kw_b.setPlaceholderText("留空则不限制")
        self.kw_b.setFixedHeight(42)
        layout.addWidget(self.kw_b)

        layout.addWidget(_field_label("排除关键词（包含则忽略）"))
        self.exclude = QLineEdit(str(rules.get("excludeKw") or ""))
        self.exclude.setPlaceholderText("广告|刷单|代练")
        layout.addWidget(self.exclude)

        layout.addWidget(_field_label("黑名单用户（昵称包含则忽略）"))
        self.blacklist = QLineEdit(str(rules.get("blacklist") or ""))
        self.blacklist.setPlaceholderText("用户A|用户B")
        layout.addWidget(self.blacklist)

        row2 = QHBoxLayout()
        row2.addWidget(_field_label("最少弹幕长度"))
        self.min_len = QSpinBox()
        self.min_len.setRange(0, 500)
        self.min_len.setValue(int(rules.get("minLen") or 0))
        row2.addWidget(self.min_len)
        row2.addWidget(QLabel("字（0 = 不限制）"))
        row2.addStretch(1)
        layout.addLayout(row2)

        layout.addWidget(_field_label("监听消息类型"))
        type_row = QHBoxLayout()
        self.type_checks: Dict[str, QCheckBox] = {}
        types = rules.get("types") if isinstance(rules.get("types"), dict) else {}
        for kind in live_rules.ALL_TYPES:
            box = QCheckBox(_TYPE_LABELS.get(kind, kind))
            box.setChecked(bool(types.get(kind, live_rules.DEFAULT_TYPES.get(kind, False))))
            self.type_checks[kind] = box
            type_row.addWidget(box)
        type_row.addStretch(1)
        layout.addLayout(type_row)

        self.require_profile = QCheckBox("仅保留有主页链接（secUid）的用户（只影响推送私信）")
        self.require_profile.setChecked(bool(rules.get("requireProfile")))
        layout.addWidget(self.require_profile)

        tips = QLabel("过滤顺序：黑名单 → 排除词 → 弹幕长度 → 消息类型 → 关键词 A & B → 主页链接")
        tips.setObjectName("pageSubtitle")
        tips.setWordWrap(True)
        layout.addWidget(tips)

        buttons = QDialogButtonBox()
        save = QPushButton("保存")
        save.setObjectName("primaryButton")
        cancel = QPushButton("取消")
        buttons.addButton(save, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(cancel, QDialogButtonBox.ButtonRole.RejectRole)
        save.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def scope_value(self) -> str:
        return str(self.scope.currentData() or "global")

    def rules(self) -> Dict[str, object]:
        return {
            "kwA": self.kw_a.toPlainText().strip(),
            "kwB": self.kw_b.toPlainText().strip(),
            "excludeKw": self.exclude.text().strip(),
            "blacklist": self.blacklist.text().strip(),
            "minLen": int(self.min_len.value()),
            "types": {kind: box.isChecked() for kind, box in self.type_checks.items()},
            "requireProfile": self.require_profile.isChecked(),
        }


def _field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


# 删掉「类型 / 性别」两列：类型本来就用上面的筛选器看，性别大多为空
def _region_match(row, regions) -> bool:
    """地区筛选：留空=全部；填了多个就命中任一即可（包含匹配，兼容「北京大兴」）。"""
    if not regions:
        return True
    value = str(row.get("region") or "")
    if not value:
        return False
    return any(item in value or value in item for item in regions)


MSG_COLUMNS = ("序号", "时间", "昵称", "抖音号", "UID", "secUid", "地区", "内容",
                "重复", "主页", "房间")
# 默认藏起来：重复 / 主页 / secUid / 房间（右键「显示字段」随时打开）
DEFAULT_HIDDEN_COLUMNS = ("重复", "主页", "secUid", "房间")


class LivePage(QWidget):
    collect_requested = Signal(object)
    collect_stop_requested = Signal()
    links_requested = Signal(object)
    monitor_start_requested = Signal(object)
    monitor_stop_requested = Signal()
    push_requested = Signal(object)
    enrich_requested = Signal(object)
    refresh_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database: Optional[Database] = None
        self._busy = False
        self._rooms: List[Dict[str, object]] = []
        self._all_messages: List[Dict[str, object]] = []
        self._messages: List[Dict[str, object]] = []
        self._accounts: Dict[str, str] = {}
        self._criteria: Dict[str, object] = {}
        self._selected_room = ""
        self._msg_page = 0
        self._msg_page_size = 200
        self._msg_total = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(8)

        heading_row = QHBoxLayout()
        heading = QLabel("直播截流")
        heading.setObjectName("pageTitle")
        subtitle = QLabel("按关键词采直播间，盯弹幕抓线索")
        subtitle.setObjectName("pageSubtitle")
        heading_row.addWidget(heading)
        heading_row.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignBottom)
        heading_row.addStretch(1)
        self.header_pill = LivePill("")
        self.header_pill.set_text("直播 0 · 监控 0 · 命中 0")
        heading_row.addWidget(self.header_pill)
        root.addLayout(heading_row)

        root.addWidget(self._build_toolbar())

        self.filter_hint = QLabel("")
        self.filter_hint.setObjectName("pageSubtitle")
        self.filter_hint.setVisible(False)
        root.addWidget(self.filter_hint)

        # 两张表各自占满一个页签：一屏一表，比上下挤在一起看得清
        self.tabs = QTabWidget()
        self.tabs.setObjectName("liveTabs")
        self.tabs.addTab(self._build_rooms_panel(), "直播间")
        self.tabs.addTab(self._build_messages_panel(), "采集记录")
        # 角标控件：筛选条和页签同一行，位于「直播间/采集记录」左侧
        self.tabs.setCornerWidget(self._msg_filter_bar, Qt.Corner.TopLeftCorner)
        root.addWidget(self.tabs, 1)

        self.log_panel = CollectionLogPanel(self, draggable=False)
        self.log_panel.title_label.setText("直播日志")
        self.log_panel.setMinimumHeight(120)
        self.log_panel.setMaximumHeight(170)
        self.log_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        root.addWidget(self.log_panel, 0)

    # ------------------------------------------------------------- 构造
    def _build_toolbar(self) -> QWidget:
        """两行工具栏：上面操作按钮，下面开关。开关单独一行，标签才不会被挤断。"""
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(8)
        host_layout.addLayout(row)

        self.collect_btn = QPushButton("采集直播间")
        self.collect_btn.setObjectName("primaryButton")
        self.collect_btn.setIcon(line_icon(_LIVE_ICONS["collect"], "#ffffff", 14))
        self.collect_btn.clicked.connect(self._open_collect_dialog)
        row.addWidget(self.collect_btn)

        self.filter_btn = QPushButton("筛选直播间")
        self.filter_btn.setIcon(line_icon(_LIVE_ICONS["filter"], "#5b6775", 14))
        self.filter_btn.clicked.connect(self._open_filter_dialog)
        row.addWidget(self.filter_btn)

        self.rules_btn = QPushButton("获客设置")
        self.rules_btn.setIcon(line_icon(_LIVE_ICONS["rules"], "#5b6775", 14))
        self.rules_btn.clicked.connect(self._open_rules_dialog)
        row.addWidget(self.rules_btn)

        row.addSpacing(6)
        self.start_monitor_btn = QPushButton("开始监控")
        self.start_monitor_btn.setIcon(line_icon(_LIVE_ICONS["play"], "#5b6775", 14))
        self.start_monitor_btn.clicked.connect(self._start_selected)
        row.addWidget(self.start_monitor_btn)

        self.stop_btn = QPushButton("停止监控")
        self.stop_btn.setIcon(line_icon(_LIVE_ICONS["stop"], "#5b6775", 14))
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._request_stop_monitor)
        row.addWidget(self.stop_btn)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setIcon(line_icon(_LIVE_ICONS["refresh"], "#5b6775", 14))
        self.refresh_btn.clicked.connect(self._manual_refresh)
        row.addWidget(self.refresh_btn)

        row.addStretch(1)
        self.export_btn = QPushButton("导出 CSV")
        self.export_btn.setIcon(line_icon(_LIVE_ICONS["export"], "#5b6775", 14))
        self.export_btn.clicked.connect(self._export_messages)
        row.addWidget(self.export_btn)

        switch_row = QHBoxLayout()
        switch_row.setSpacing(14)
        host_layout.addLayout(switch_row)
        row = switch_row

        self.ai_check = QCheckBox("AI 挑号")
        self.ai_check.setToolTip(
            "先用营销词表筛，再把剩下的昵称交给 DeepSeek 判断；判为营销号的账号不参与采集/监控。"
            "AI 不可用时自动回退规则结果。"
        )
        self.ai_check.stateChanged.connect(self._save_ai_flag)
        row.addWidget(self.ai_check)

        self.ai_intent_check = QCheckBox("AI 判意向")
        self.ai_intent_check.setToolTip(
            "开启后：弹幕先过 AI 判购买意向，只留「问价/怎么买/要链接」这类；"
            "乱评论与营销号昵称直接不收。AI 不可用时退回规则结果。"
        )
        self.ai_intent_check.stateChanged.connect(self._save_ai_intent)
        row.addWidget(self.ai_intent_check)

        self.auto_enrich_check = QCheckBox("自动补资料")
        self.auto_enrich_check.setToolTip(
            "监控中把命中的用户按 secUid 拉公开资料（性别/地区/简介/抖音号），限速 10 条/分钟"
        )
        self.auto_enrich_check.stateChanged.connect(self._save_auto_enrich)
        row.addWidget(self.auto_enrich_check)

        self.auto_push_check = QCheckBox("自动推私信")
        self.auto_push_check.setToolTip("命中规则的线索自动加入私信任务队列（重复的人自动跳过）")
        self.auto_push_check.stateChanged.connect(self._save_auto_flags)
        row.addWidget(self.auto_push_check)

        self.only_matched_check = QCheckBox("只看命中")
        self.only_matched_check.setToolTip("只显示命中获客规则的记录；不勾=全部记录")
        self.only_matched_check.setChecked(False)
        self.only_matched_check.stateChanged.connect(self._apply_message_filters)
        row.addWidget(self.only_matched_check)

        self.auto_start_check = QCheckBox("导入后自动开始")
        self.auto_start_check.setToolTip("需同时开启「自动推私信」；监控占着主任务时只入队，不抢跑")
        self.auto_start_check.stateChanged.connect(self._save_auto_flags)
        row.addWidget(self.auto_start_check)

        row.addStretch(1)
        return host

    def _build_rooms_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        head = QHBoxLayout()
        self.rooms_title = QLabel("直播间 0 个")
        self.rooms_title.setObjectName("cardTitle")
        head.addWidget(self.rooms_title)
        head.addStretch(1)
        head.addWidget(QLabel("同时监控"))
        self.max_parallel_combo = QComboBox()
        for value in (1, 2, 3, 6, 10, 15):
            self.max_parallel_combo.addItem("{} 个".format(value), value)
        self.max_parallel_combo.setCurrentIndex(3)     # 默认 6 个
        self.max_parallel_combo.setToolTip(
            "同时开多少个直播间窗口。开得越多越吃 CPU/内存，机器一般建议 6 个以内；"
            "超出的房间会排队，有人退场再补位。"
        )
        self.max_parallel_combo.currentIndexChanged.connect(self._save_max_parallel)
        head.addWidget(self.max_parallel_combo)
        head.addWidget(QLabel("每房间"))
        self.room_minutes_combo = QComboBox()
        for value, label in ((1, "1 分钟"), (3, "3 分钟"), (5, "5 分钟"), (10, "10 分钟"),
                             (15, "15 分钟"), (30, "30 分钟"), (0, "不限")):
            self.room_minutes_combo.addItem(label, value)
        self.room_minutes_combo.setCurrentIndex(3)     # 默认 10 分钟
        self.room_minutes_combo.setToolTip("单个直播间盯多久后自动换下一个；房间下播会立刻补位")
        self.room_minutes_combo.currentIndexChanged.connect(self._save_room_minutes)
        head.addWidget(self.room_minutes_combo)
        self.select_all_btn = QPushButton("全选")
        self.select_all_btn.setToolTip("再点一次取消全选")
        self.select_all_btn.clicked.connect(self._toggle_select_all)
        head.addWidget(self.select_all_btn)
        self.delete_selected_btn = QPushButton("删除选中")
        self.delete_selected_btn.setEnabled(False)
        self.delete_selected_btn.clicked.connect(self._delete_selected)
        head.addWidget(self.delete_selected_btn)
        layout.addLayout(head)

        self.rooms_table = self._make_table(
            ["选择", "主播", "标题", "在线", "累计", "点赞", "开播时间", "状态",
             "命中", "弹幕", "最近命中", "来源词", "账号", "房间号"],
            checkbox_first=True,
        )
        self.rooms_table.itemSelectionChanged.connect(self._room_selection_changed)
        self.rooms_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.rooms_table.customContextMenuRequested.connect(self._show_room_menu)
        for column, width in enumerate((56, 140, 0, 70, 70, 70, 130, 80, 60, 60, 130, 90, 110, 170)):
            if width:
                self.rooms_table.setColumnWidth(column, width)
        self.rooms_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.rooms_table.horizontalHeader().setStretchLastSection(False)
        layout.addWidget(self.rooms_table, 1)
        return panel

    def _build_messages_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        # 「类型 / 地区 / 内容包含」放到页签那一行的左侧（Tab 左上角），与「采集记录」平行
        self._msg_filter_bar = QWidget()
        head = QHBoxLayout(self._msg_filter_bar)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        head.addWidget(QLabel("类型"))
        self.msg_type_filter = QComboBox()
        self.msg_type_filter.addItem("全部", "")
        for kind in live_rules.ALL_TYPES:
            self.msg_type_filter.addItem(_TYPE_LABELS.get(kind, kind), kind)
        # 默认只看「弹幕」：直播线索绝大多数在弹幕里
        self.msg_type_filter.setCurrentIndex(max(1, self.msg_type_filter.findData("chat")))
        self.msg_type_filter.currentIndexChanged.connect(self._apply_message_filters)
        head.addWidget(self.msg_type_filter)
        head.addWidget(QLabel("地区"))
        # 地区不放下拉：点开弹窗自己填，多个用逗号分隔（比如「四川,广东,北京」）
        self._region_values: List[str] = []
        self.region_filter = QPushButton("地区：全部")
        self.region_filter.setToolTip("点开自定义地区，多个用逗号分隔；留空=全部")
        self.region_filter.clicked.connect(self._edit_region_filter)
        head.addWidget(self.region_filter)
        head.addWidget(QLabel("内容包含"))
        self.msg_keyword_filter = QLineEdit()
        self.msg_keyword_filter.setPlaceholderText("留空不限制")
        self.msg_keyword_filter.setFixedWidth(150)
        self.msg_keyword_filter.returnPressed.connect(self._apply_message_filters)
        head.addWidget(self.msg_keyword_filter)
        head.addStretch(1)

        # 唯一一行：分页 + 接口 + 操作按钮（筛选已挪到页签行）
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        head = toolbar
        self.room_scope_label = QLabel("全部直播间")
        self.room_scope_label.setObjectName("pageSubtitle")
        self.room_scope_label.setMinimumWidth(72)
        head.addWidget(self.room_scope_label)
        head.addSpacing(8)
        head.addWidget(QLabel("每页"))
        self.page_size_combo = QComboBox()
        for value in (100, 200, 500, 1000):
            self.page_size_combo.addItem(str(value), value)
        self.page_size_combo.addItem("全部", 100000)
        self.page_size_combo.setCurrentIndex(1)
        self.page_size_combo.currentIndexChanged.connect(self._page_size_changed)
        head.addWidget(self.page_size_combo)
        self.prev_page_btn = QPushButton("上一页")
        self.prev_page_btn.clicked.connect(lambda: self._turn_page(-1))
        head.addWidget(self.prev_page_btn)
        self.page_label = QLabel("1 / 1")
        self.page_label.setObjectName("pageSubtitle")
        head.addWidget(self.page_label)
        self.next_page_btn = QPushButton("下一页")
        self.next_page_btn.clicked.connect(lambda: self._turn_page(1))
        head.addWidget(self.next_page_btn)
        head.addStretch(1)
        head.addWidget(QLabel("接口"))
        self.api_combo = QComboBox()
        self.api_combo.addItem("抖音网页(默认)", "www")
        self.api_combo.addItem("备用域名(www-hj)", "hj")
        self.api_combo.addItem("客户端接口", "client")
        self.api_combo.setToolTip(
            "补资料用哪个接口拉用户资料。实测 www 与备用域名的返回一致；"
            "客户端接口是第三条备选，被风控时换一个试。"
        )
        self.api_combo.currentIndexChanged.connect(self._save_profile_api)
        head.addWidget(self.api_combo)
        self.push_filtered_btn = QPushButton("推送筛选结果")
        self.push_filtered_btn.setToolTip("把当前筛选出来的用户（有 secUid/UID 的）一次性推进私信任务")
        self.push_filtered_btn.clicked.connect(self._push_filtered)
        head.addWidget(self.push_filtered_btn)
        self.enrich_btn = QPushButton("补资料")
        self.enrich_btn.setIcon(line_icon(_LIVE_ICONS["refresh"], "#5b6775", 14))
        self.enrich_btn.setToolTip(
            "用「没在监控」的账号按 secUid 查用户主页，采集抖音号 + UID + 地区 + 性别 + 简介，最多 50 个"
        )
        self.enrich_btn.clicked.connect(self._request_enrich)
        head.addWidget(self.enrich_btn)
        layout.addLayout(head)

        self.msg_table = self._make_table(list(MSG_COLUMNS))
        # 列多了必须能左右拖：内容给足宽度，其余保持可拖拽，不够就出横向滚动条
        self.msg_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.msg_table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        self.msg_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.msg_table.customContextMenuRequested.connect(self._show_message_menu)
        for column, width in enumerate((60, 150, 130, 120, 130, 200, 70, 460, 60, 150, 150)):
            self.msg_table.setColumnWidth(column, width)
        self.msg_table.horizontalHeader().setSectionResizeMode(
            7, QHeaderView.ResizeMode.Interactive
        )
        self.msg_table.horizontalHeader().setStretchLastSection(False)
        layout.addWidget(self.msg_table, 1)
        return panel

    def _make_table(self, headers: Sequence[str], checkbox_first: bool = False) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(list(headers))
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        if checkbox_first:
            table.itemSelectionChanged.connect(self._update_delete_button)
            table.itemChanged.connect(self._update_delete_button)
        return table

    # ------------------------------------------------------------- 数据接线
    def set_database(self, database: Database) -> None:
        self._database = database
        self._apply_msg_column_visibility()
        self.ai_check.blockSignals(True)
        self.ai_check.setChecked(live_accounts.setting_bool(database, live_accounts.SETTING_AI, True))
        self.ai_check.blockSignals(False)
        self.ai_intent_check.blockSignals(True)
        self.ai_intent_check.setChecked(
            live_accounts.setting_bool(database, live_accounts.SETTING_AI_INTENT, False)
        )
        self.ai_intent_check.blockSignals(False)
        self.auto_enrich_check.blockSignals(True)
        self.auto_enrich_check.setChecked(
            live_accounts.setting_bool(database, live_accounts.SETTING_AUTO_ENRICH, True)
        )
        self.auto_enrich_check.blockSignals(False)
        try:
            saved_regions = json.loads(database.get_setting("live/region_filter", "") or "[]")
        except (TypeError, ValueError):
            saved_regions = []
        self._region_values = [str(item) for item in saved_regions if str(item).strip()] \
            if isinstance(saved_regions, list) else []
        self.region_filter.setText(
            "地区：" + ("、".join(self._region_values) if self._region_values else "全部")
        )
        saved_api = database.get_setting(live_accounts.SETTING_PROFILE_API, "www") or "www"
        index = self.api_combo.findData(saved_api)
        if index < 0:
            self.api_combo.addItem("自定义({})".format(saved_api), saved_api)
            index = self.api_combo.count() - 1
        self.api_combo.blockSignals(True)
        self.api_combo.setCurrentIndex(index)
        self.api_combo.blockSignals(False)
        try:
            saved_parallel = int(database.get_setting(live_accounts.SETTING_MAX_PARALLEL, "6") or 6)
        except (TypeError, ValueError):
            saved_parallel = 6
        if self.max_parallel_combo.findData(saved_parallel) < 0:
            self.max_parallel_combo.addItem("{} 个".format(saved_parallel), saved_parallel)
        index = self.max_parallel_combo.findData(saved_parallel)
        if index >= 0:
            self.max_parallel_combo.blockSignals(True)
            self.max_parallel_combo.setCurrentIndex(index)
            self.max_parallel_combo.blockSignals(False)
        try:
            saved_minutes = int(database.get_setting(live_accounts.SETTING_ROOM_MINUTES, "10") or 10)
        except (TypeError, ValueError):
            saved_minutes = 10
        if self.room_minutes_combo.findData(saved_minutes) < 0:
            self.room_minutes_combo.addItem("{} 分钟".format(saved_minutes), saved_minutes)
        index = self.room_minutes_combo.findData(saved_minutes)
        if index >= 0:
            self.room_minutes_combo.blockSignals(True)
            self.room_minutes_combo.setCurrentIndex(index)
            self.room_minutes_combo.blockSignals(False)
        self.auto_push_check.blockSignals(True)
        self.auto_start_check.blockSignals(True)
        self.auto_push_check.setChecked(
            live_accounts.setting_bool(database, live_accounts.SETTING_AUTO_PUSH, False)
        )
        self.auto_start_check.setChecked(
            live_accounts.setting_bool(database, live_accounts.SETTING_AUTO_START, False)
        )
        self.auto_push_check.blockSignals(False)
        self.auto_start_check.blockSignals(False)

    def set_accounts(self, rows: Sequence[object]) -> None:
        self._accounts = {}
        for row in rows:
            account_id = str(getattr(row, "id", "") or "")
            if not account_id:
                continue
            self._accounts[account_id] = str(
                getattr(row, "nickname", "") or getattr(row, "display_name", "") or account_id[:8]
            )

    def set_rooms(self, rows: Sequence[Dict[str, object]]) -> None:
        checked = set(self._selected_room_ids())
        self._rooms = [dict(row) for row in rows]
        self._render_rooms(checked)
        self._update_header()

    def set_messages(self, rows: Sequence[Dict[str, object]], total: int = 0) -> None:
        """外部（主窗口）通知「数据变了」，页面自己按当前筛选重新分页查询。

        分页必须由页面查库，不能只靠外部传一页数据，否则翻页会翻到空。
        """
        self._invalidate_messages()

    def _invalidate_messages(self) -> None:
        self._refresh_messages(reset_page=False)

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = bool(busy)
        for widget in (self.collect_btn, self.filter_btn, self.rules_btn, self.start_monitor_btn,
                       self.refresh_btn, self.export_btn):
            widget.setEnabled(not self._busy)
        self.stop_btn.setEnabled(self._busy)
        if self._busy:
            self.delete_selected_btn.setEnabled(False)
            self.select_all_btn.setEnabled(False)
        else:
            self.select_all_btn.setEnabled(True)
            self._update_delete_button()
        if message:
            self.append_collection_log(message)

    def begin_collection_logs(self, message: str = "") -> None:
        self.log_panel.clear()
        if message:
            self.log_panel.append(message)

    def append_collection_log(self, message: str) -> None:
        self.log_panel.append(message)

    def task_progress(self) -> tuple:
        """直播采集/监控进度：已完成房间 / 房间总数。"""
        rows = self._rooms or []
        done = sum(
            1 for row in rows if str(row.get("status") or "") in ("done", "collected")
        )
        return done, len(rows)

    def update_room_status(self, room_id: str, status: str, note: str = "") -> None:
        for room in self._rooms:
            if str(room.get("room_id")) == str(room_id):
                room["status"] = status
        self._render_rooms(self._selected_room_ids())
        self._update_header()
        if note:
            self.append_collection_log("{}：{}".format(self._room_name(room_id), note))

    # ------------------------------------------------------------------ 渲染
    def _room_name(self, room_id: str) -> str:
        for room in self._rooms:
            if str(room.get("room_id")) == str(room_id):
                return str(room.get("anchor_name") or room.get("title") or room_id)
        return str(room_id)

    def _visible_rooms(self) -> List[Dict[str, object]]:
        criteria = self._criteria
        if not criteria:
            return list(self._rooms)
        title_kw = str(criteria.get("title_kw") or "")
        keyword_kw = str(criteria.get("keyword_kw") or "")
        status = str(criteria.get("status") or "")
        low = int(criteria.get("user_min") or 0)
        high = int(criteria.get("user_max") or 0)
        out: List[Dict[str, object]] = []
        for room in self._rooms:
            text = str(room.get("title") or "") + str(room.get("anchor_name") or "")
            if title_kw and title_kw not in text:
                continue
            if keyword_kw and keyword_kw not in str(room.get("keyword") or ""):
                continue
            if status and str(room.get("status") or "") != status:
                continue
            try:
                online = int(room.get("user_count") or 0)
            except (TypeError, ValueError):
                online = 0
            if low and online < low:
                continue
            if high and online > high:
                continue
            out.append(room)
        return out

    def _render_rooms(self, checked=None) -> None:
        rows = self._visible_rooms()
        checked = set(checked or ())
        self.rooms_table.blockSignals(True)
        self.rooms_table.setRowCount(len(rows))
        for index, room in enumerate(rows):
            room_id = str(room.get("room_id") or "")
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(
                Qt.CheckState.Checked if room_id in checked else Qt.CheckState.Unchecked
            )
            check.setData(Qt.ItemDataRole.UserRole, room_id)
            self.rooms_table.setItem(index, 0, check)
            status = str(room.get("status") or "pending")
            values = [
                str(room.get("anchor_name") or ""),
                str(room.get("title") or ""),
                self._format_count(room.get("user_count")),
                self._format_count(room.get("total_user")),
                self._format_count(room.get("like_count")),
                self._format_time(str(room.get("start_time") or ""), epoch=True),
                _STATUS_LABELS.get(status, status),
                str(room.get("matched_count") or 0),
                str(room.get("message_count") or 0),
                self._format_time(str(room.get("last_matched_at") or "")),
                str(room.get("keyword") or ""),
                self._accounts.get(str(room.get("account_id") or ""), ""),
                room_id,
            ]
            for offset, value in enumerate(values, start=1):
                self.rooms_table.setItem(index, offset, QTableWidgetItem(value))
        self.rooms_table.blockSignals(False)
        self.rooms_title.setText("直播间 {} 个{}".format(
            len(rows), "" if len(rows) == len(self._rooms) else "（共 {}）".format(len(self._rooms))
        ))
        self._update_delete_button()

    def _edit_region_filter(self) -> None:
        """弹窗自定义地区：多个用逗号分隔，留空=全部。"""
        text, ok = QInputDialog.getText(
            self, "按地区筛选",
            "输入省份/城市，多个用逗号分隔（例：四川,广东,北京）；留空=全部",
            text=",".join(getattr(self, "_region_values", [])),
        )
        if not ok:
            return
        values = [item.strip() for item in str(text).replace("，", ",").split(",") if item.strip()]
        self._region_values = values
        self.region_filter.setText("地区：" + ("、".join(values) if values else "全部"))
        if self._database is not None:
            self._database.set_setting(
                "live/region_filter", json.dumps(values, ensure_ascii=False)
            )
        self._apply_message_filters()

    def _apply_message_filters(self) -> None:
        """筛选条件变了：回到第 1 页重查。"""
        self.room_scope_label.setText("全部直播间")
        self._refresh_messages(reset_page=True)

    def _page_size_changed(self) -> None:
        self._msg_page_size = int(self.page_size_combo.currentData() or 200)
        self._refresh_messages(reset_page=True)

    def _turn_page(self, delta: int) -> None:
        pages = max(1, int((self._msg_total + self._msg_page_size - 1) // self._msg_page_size))
        target = min(max(0, self._msg_page + int(delta)), pages - 1)
        if target == self._msg_page:
            return
        self._msg_page = target
        self._refresh_messages(reset_page=False)

    def _message_query(self, offset: int, limit: int):
        """按当前筛选查一页弹幕 + 总数；没有数据库时退回内存数据。"""
        only_matched = self.only_matched_check.isChecked()
        # 采集记录永远看全量：点某个直播间不再收窄数据（要看单个房间用「内容包含」或导出筛）
        scope = None
        kind = str(self.msg_type_filter.currentData() or "")
        keyword = self.msg_keyword_filter.text().strip()
        regions = list(getattr(self, "_region_values", []) or [])
        region = "|".join(regions)   # 只用于判断要不要走内存过滤
        if self._database is None:
            rows = [
                row for row in self._all_messages
                if (not only_matched or int(row.get("matched") or 0))
                and (not scope or str(row.get("room_id") or "") == scope)
                and (not kind or str(row.get("msg_type") or "") == kind)
                and _region_match(row, regions)
                and (not keyword or keyword in str(row.get("content") or "")
                     or keyword in str(row.get("nickname") or ""))
            ]
            return rows[offset:offset + limit], len(rows)
        if kind or keyword or region:
            # 类型/关键词是界面级筛选，DB 没有这两列条件：取全量过滤后再分页。
            # 关键点：total 也必须按同样条件算，否则标题会显示「全部类型」的条数，
            # 表格却只显示「弹幕」的行数 —— 就是「一会儿多一会儿少」的来源。
            every = self._database.list_live_messages(
                room_id=scope, only_matched=only_matched, limit=100000, offset=0
            )
            filtered = [
                row for row in every
                if (not kind or str(row.get("msg_type") or "") == kind)
                and _region_match(row, regions)
                and (not keyword or keyword in str(row.get("content") or "")
                     or keyword in str(row.get("nickname") or ""))
            ]
            return filtered[offset:offset + limit], len(filtered)
        rows = self._database.list_live_messages(
            room_id=scope, only_matched=only_matched, limit=limit, offset=offset
        )
        total = self._database.count_live_messages(room_id=scope, only_matched=only_matched)
        return rows, total

    def _refresh_messages(self, reset_page: bool = False) -> None:
        if reset_page:
            self._msg_page = 0
        rows, total = self._message_query(
            self._msg_page * self._msg_page_size, self._msg_page_size
        )
        pages = max(1, int((total + self._msg_page_size - 1) // self._msg_page_size))
        if self._msg_page > pages - 1:
            self._msg_page = pages - 1
            rows, total = self._message_query(
                self._msg_page * self._msg_page_size, self._msg_page_size
            )
        self._msg_total = int(total)
        self._messages = rows
        self._render_messages()
        self.page_label.setText("{} / {} · 本页 {} 条".format(
            self._msg_page + 1, pages, len(rows)))
        self.prev_page_btn.setEnabled(self._msg_page > 0)
        self.next_page_btn.setEnabled(self._msg_page + 1 < pages)

    def _render_messages(self) -> None:
        rows = self._messages
        self.msg_table.setRowCount(len(rows))
        base = int(getattr(self, "_msg_page", 0)) * int(self._msg_page_size or 0)
        for index, row in enumerate(rows):
            values = [
                str(base + index + 1),
                self._format_time(str(row.get("created_at") or "")),
                str(row.get("nickname") or ""),
                str(row.get("display_id") or ""),
                str(row.get("user_id") or ""),
                str(row.get("sec_uid") or ""),
                str(row.get("region") or ""),
                str(row.get("content") or ""),
                str(row.get("repeat_count") or 1),
                str(row.get("user_url") or ""),
                self._room_name(str(row.get("room_id") or "")),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                # 悬浮看全文：内容/昵称/主页最容易超宽
                item.setToolTip(value)
                self.msg_table.setItem(index, column, item)
        total = int(getattr(self, "_msg_total", 0) or len(rows))
        if hasattr(self, "tabs"):
            self.tabs.setTabText(1, "采集记录 {}".format(total))

    def _update_header(self) -> None:
        monitoring = sum(1 for room in self._rooms if str(room.get("status")) == "monitoring")
        matched = sum(int(room.get("matched_count") or 0) for room in self._rooms)
        self.header_pill.set_text(
            "直播 {} · 监控 {} · 命中 {}".format(len(self._rooms), monitoring, matched)
        )

    def _update_delete_button(self) -> None:
        selected = self._selected_room_ids()
        self.delete_selected_btn.setEnabled(bool(selected) and not self._busy)
        total = self.rooms_table.rowCount()
        # 按钮文案跟着走：全勾了显示「取消全选」，否则「全选」
        all_checked = total > 0 and len(selected) == total
        self.select_all_btn.setText("取消全选" if all_checked else "全选")
        if hasattr(self, "tabs"):
            self.tabs.setTabText(0, "直播间 {}".format(len(self._rooms)))

    def _format_count(self, value: object) -> str:
        try:
            number = int(value or 0)
        except (TypeError, ValueError):
            return ""
        return "" if number <= 0 else str(number)

    def _format_time(self, value: str, epoch: bool = False) -> str:
        text = str(value or "").strip()
        if not text or text == "0":
            return ""
        if epoch:
            try:
                return datetime.fromtimestamp(int(float(text))).strftime("%m-%d %H:%M")
            except (TypeError, ValueError, OSError):
                return ""
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text[:19].replace("T", " ")
        return moment.strftime("%Y-%m-%d %H:%M:%S")

    # --------------------------------------------------------------- 交互动作
    def _manual_refresh(self) -> None:
        """刷新：重新读库（房间 + 弹幕），并把结果写进日志，避免“点了没反应”的错觉。"""
        self.refresh_requested.emit()
        self._refresh_messages(reset_page=False)
        self.append_collection_log(
            "已刷新：直播间 {} 个，当前筛选下弹幕 {} 条".format(len(self._rooms), self._msg_total)
        )

    def _open_collect_dialog(self) -> None:
        dialog = CollectDialog(self)
        dialog.search_button.clicked.connect(lambda: self._emit_collect(dialog))
        dialog.link_button.clicked.connect(lambda: self._emit_links(dialog))
        dialog.exec()

    def _emit_collect(self, dialog: Optional[CollectDialog] = None) -> None:
        dialog = dialog or getattr(self, "_collect_dialog", None)
        keywords = dialog.keywords() if dialog else []
        if not keywords:
            show_floating_toast(self, "请先填写至少一个关键词", "warning")
            return
        dialog.accept()
        self.collect_requested.emit({
            "keywords": keywords,
            "per_keyword": int(dialog.per_keyword.currentData() or 50),
        })

    def _emit_links(self, dialog: Optional[CollectDialog] = None) -> None:
        dialog = dialog or getattr(self, "_collect_dialog", None)
        links = dialog.links() if dialog else []
        if not links:
            show_floating_toast(self, "请先粘贴直播间链接", "warning")
            return
        dialog.accept()
        self.links_requested.emit(links)

    def _open_filter_dialog(self) -> None:
        dialog = FilterDialog(self._criteria, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._criteria = {key: value for key, value in dialog.criteria().items() if value}
        self._render_rooms(self._selected_room_ids())
        self._update_filter_hint()

    def _update_filter_hint(self) -> None:
        if not self._criteria:
            self.filter_hint.setVisible(False)
            return
        parts = []
        if self._criteria.get("title_kw"):
            parts.append("标题含「{}」".format(self._criteria["title_kw"]))
        if self._criteria.get("keyword_kw"):
            parts.append("来源词含「{}」".format(self._criteria["keyword_kw"]))
        if self._criteria.get("user_min") or self._criteria.get("user_max"):
            parts.append("在线 {}~{}".format(
                self._criteria.get("user_min") or "不限", self._criteria.get("user_max") or "不限"
            ))
        status = str(self._criteria.get("status") or "")
        if status:
            parts.append("状态：" + _STATUS_LABELS.get(status, status))
        self.filter_hint.setText("当前筛选：" + "；".join(parts) + "（点「筛选」可清空）")
        self.filter_hint.setVisible(True)

    def _open_rules_dialog(self) -> None:
        if self._database is None:
            return
        scopes = [("global", "全局筛选规则")]
        for room in self._rooms:
            scopes.append((str(room.get("room_id")), "房间：" + self._room_name(str(room.get("room_id")))))
        current = "global"
        if self._selected_room and any(value == self._selected_room for value, _label in scopes):
            current = self._selected_room
        rules = self._load_rules(current)
        dialog = RulesDialog(scopes, current, rules, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._save_rules(dialog.scope_value(), dialog.rules())

    def _load_rules(self, scope: str) -> Dict[str, object]:
        data: Dict[str, object] = {}
        if self._database is None:
            return live_rules.normalize(data)
        if scope == "global":
            raw = self._database.get_setting("live/rules_global", "")
            try:
                data = json.loads(raw) if raw else {}
            except (TypeError, ValueError):
                data = {}
        else:
            data = self._database.live_room_rules(scope)
        return live_rules.normalize(data)

    def _save_rules(self, scope: str, rules: Dict[str, object]) -> None:
        if self._database is None:
            return
        rules = live_rules.normalize(rules)
        if scope == "global":
            self._database.set_setting("live/rules_global", json.dumps(rules, ensure_ascii=False))
        else:
            if not self._database.save_live_room_rules(scope, rules):
                show_floating_toast(self, "保存失败：该直播间已不在列表里，请刷新后重试", "error")
                return
        self.append_collection_log(
            "规则已保存（{}）：{}".format(
                "全局" if scope == "global" else self._room_name(scope),
                live_rules.describe(rules),
            )
        )
        show_floating_toast(self, "规则已保存")

    def _save_max_parallel(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_MAX_PARALLEL,
            str(int(self.max_parallel_combo.currentData() or 6)),
        )

    def max_parallel(self) -> int:
        return int(self.max_parallel_combo.currentData() or 6)

    def room_minutes(self) -> int:
        return int(self.room_minutes_combo.currentData() or 0)

    def _save_room_minutes(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_ROOM_MINUTES, str(self.room_minutes())
        )

    def ai_intent_enabled(self) -> bool:
        return self.ai_intent_check.isChecked()

    def auto_enrich_enabled(self) -> bool:
        return self.auto_enrich_check.isChecked()

    def profile_api(self) -> str:
        return str(self.api_combo.currentData() or "www")

    def _save_profile_api(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_PROFILE_API, self.profile_api()
        )

    def _save_auto_enrich(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_AUTO_ENRICH, "1" if self.auto_enrich_check.isChecked() else "0"
        )

    def _save_ai_intent(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_AI_INTENT, "1" if self.ai_intent_check.isChecked() else "0"
        )

    def _save_ai_flag(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_AI, "1" if self.ai_check.isChecked() else "0"
        )

    def _save_auto_flags(self) -> None:
        if self._database is None:
            return
        self._database.set_setting(
            live_accounts.SETTING_AUTO_PUSH, "1" if self.auto_push_check.isChecked() else "0"
        )
        self._database.set_setting(
            live_accounts.SETTING_AUTO_START, "1" if self.auto_start_check.isChecked() else "0"
        )

    def _selected_room_ids(self) -> List[str]:
        ids: List[str] = []
        for row in range(self.rooms_table.rowCount()):
            item = self.rooms_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                room_id = item.data(Qt.ItemDataRole.UserRole)
                if room_id:
                    ids.append(str(room_id))
        return ids

    def _toggle_select_all(self) -> None:
        """全选 / 取消全选：当前页只要有一个没勾就全勾，全勾了再点就全取消。"""
        rows = range(self.rooms_table.rowCount())
        items = [self.rooms_table.item(row, 0) for row in rows]
        items = [item for item in items if item is not None]
        if not items:
            return
        all_checked = all(item.checkState() == Qt.CheckState.Checked for item in items)
        target = Qt.CheckState.Unchecked if all_checked else Qt.CheckState.Checked
        self.rooms_table.blockSignals(True)
        for item in items:
            item.setCheckState(target)
        self.rooms_table.blockSignals(False)
        self._update_delete_button()

    def _select_all_rooms(self) -> None:
        """兼容旧调用：只负责全选。"""
        self.rooms_table.blockSignals(True)
        for row in range(self.rooms_table.rowCount()):
            item = self.rooms_table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.CheckState.Checked)
        self.rooms_table.blockSignals(False)
        self._update_delete_button()

    def _start_selected(self) -> None:
        ids = self._selected_room_ids()
        if not ids:
            show_floating_toast(self, "请先勾选要监控的直播间", "warning")
            return
        self.monitor_start_requested.emit(ids)

    def _delete_selected(self) -> None:
        ids = self._selected_room_ids()
        if not ids:
            return
        if not show_confirm_dialog(
            self, "删除直播间", "确定删除选中的 {} 个直播间？弹幕记录会一起删除。".format(len(ids))
        ):
            return
        if self._database is None:
            return
        self._database.delete_live_rooms(ids)
        self.refresh_requested.emit()

    def _room_selection_changed(self) -> None:
        row = self.rooms_table.currentRow()
        if row < 0:
            self._selected_room = ""
        else:
            item = self.rooms_table.item(row, 13)
            self._selected_room = item.text() if item is not None else ""
        self._apply_message_filters()

    def _show_room_menu(self, position) -> None:
        row = self.rooms_table.rowAt(position.y())
        if row < 0:
            return
        item = self.rooms_table.item(row, 13)
        room_id = item.text() if item is not None else ""
        if not room_id:
            return
        menu = QMenu(self)
        select_all = menu.addAction("全选")
        clear_all = menu.addAction("取消全选")
        delete_checked = menu.addAction("删除选中的直播间")
        menu.addSeparator()
        open_action = menu.addAction("打开直播间")
        copy_action = menu.addAction("复制房间号")
        rules_action = menu.addAction("这个房间的获客设置")
        menu.addSeparator()
        delete_action = menu.addAction("删除这个直播间")
        chosen = menu.exec(self.rooms_table.viewport().mapToGlobal(position))
        if chosen is select_all:
            self._select_all_rooms()
            return
        if chosen is clear_all:
            self.rooms_table.blockSignals(True)
            for row in range(self.rooms_table.rowCount()):
                item = self.rooms_table.item(row, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Unchecked)
            self.rooms_table.blockSignals(False)
            self._update_delete_button()
            return
        if chosen is delete_checked:
            self._delete_selected()
            return
        if chosen is open_action:
            self._open_live_room(room_id)
        elif chosen is copy_action:
            from PySide6.QtWidgets import QApplication

            QApplication.clipboard().setText(room_id)
            show_floating_toast(self, "已复制房间号")
        elif chosen is rules_action:
            self._selected_room = room_id
            self._open_rules_dialog()
        elif chosen is delete_action:
            if show_confirm_dialog(self, "删除直播间", "确定删除直播间 {}？".format(room_id)):
                if self._database is not None:
                    self._database.delete_live_rooms([room_id])
                    self.refresh_requested.emit()

    def _hidden_msg_columns(self) -> set:
        raw = ""
        if self._database is not None:
            try:
                raw = self._database.get_setting("live/msg_hidden_columns", "") or ""
            except Exception:  # noqa: BLE001
                raw = ""
        if not raw:
            return set(DEFAULT_HIDDEN_COLUMNS)
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return set(DEFAULT_HIDDEN_COLUMNS)
        return {str(item) for item in data} if isinstance(data, list) else set(DEFAULT_HIDDEN_COLUMNS)

    def _save_hidden_msg_columns(self, hidden) -> None:
        if self._database is not None:
            self._database.set_setting(
                "live/msg_hidden_columns", json.dumps(sorted(hidden), ensure_ascii=False)
            )
        self._apply_msg_column_visibility()

    def _apply_msg_column_visibility(self) -> None:
        hidden = self._hidden_msg_columns()
        for index, name in enumerate(MSG_COLUMNS):
            self.msg_table.setColumnHidden(index, name in hidden)

    def _show_message_menu(self, position) -> None:
        """弹幕右键：复制字段、打开主页、把这一条推去私信。"""
        row = self.msg_table.rowAt(position.y())
        if row < 0 or row >= len(self._messages):
            return
        item = self._messages[row]
        menu = QMenu(self)
        copy_nick = menu.addAction("复制昵称")
        copy_id = menu.addAction("复制抖音号")
        copy_uid = menu.addAction("复制 UID")
        copy_text = menu.addAction("复制弹幕内容")
        open_home = menu.addAction("打开主页")
        menu.addSeparator()
        push_one = menu.addAction("把这条推送到私信任务")
        enrich_one = menu.addAction("补这个用户的资料")
        menu.addSeparator()
        # 字段显隐：默认藏「重复 / 主页 / UID」，其余按需打开
        column_menu = menu.addMenu("显示字段")
        hidden = self._hidden_msg_columns()
        column_actions = {}
        for name in MSG_COLUMNS:
            action = column_menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name not in hidden)
            column_actions[action] = name
        column_menu.addSeparator()
        show_all = column_menu.addAction("显示全部字段")
        menu.addSeparator()
        delete_one = menu.addAction("删除这条弹幕")
        delete_filtered = menu.addAction("删除当前筛选下的全部")
        delete_all = menu.addAction("清空全部弹幕")
        chosen = menu.exec(self.msg_table.viewport().mapToGlobal(position))
        if chosen is None:
            return
        if chosen is show_all:
            self._save_hidden_msg_columns(set())
            return
        if chosen in column_actions:
            name = column_actions[chosen]
            hidden = self._hidden_msg_columns()
            if name in hidden:
                hidden.discard(name)
            else:
                hidden.add(name)
            self._save_hidden_msg_columns(hidden)
            return
        from PySide6.QtWidgets import QApplication

        clip = QApplication.clipboard()
        if chosen is copy_nick:
            clip.setText(str(item.get("nickname") or ""))
            show_floating_toast(self, "已复制昵称")
        elif chosen is copy_id:
            clip.setText(str(item.get("display_id") or ""))
            show_floating_toast(self, "已复制抖音号（空则说明平台隐藏）")
        elif chosen is copy_uid:
            clip.setText(str(item.get("user_id") or ""))
            show_floating_toast(self, "已复制 UID")
        elif chosen is copy_text:
            clip.setText(str(item.get("content") or ""))
            show_floating_toast(self, "已复制弹幕内容")
        elif chosen is open_home:
            url = str(item.get("user_url") or "")
            if url:
                QDesktopServices.openUrl(QUrl(url))
            else:
                show_floating_toast(self, "这条弹幕没有主页链接（平台未返回 secUid）", "warning")
        elif chosen is push_one:
            self.push_requested.emit([item])
        elif chosen is enrich_one:
            sec_uid = str(item.get("sec_uid") or "").strip()
            if not sec_uid:
                show_floating_toast(self, "这条没有 secUid，补不了", "warning")
            else:
                self.append_collection_log("补资料：单个用户 {}".format(sec_uid[:12]))
                self.enrich_requested.emit([sec_uid])
        elif chosen is delete_one:
            if self._database is not None and item.get("msg_key"):
                self._database.delete_live_message_rows(
                    str(item.get("room_id") or ""), [str(item.get("msg_key"))]
                )
                self._refresh_messages(reset_page=False)
                show_floating_toast(self, "已删除这条弹幕")
        elif chosen is delete_filtered:
            if self._database is None:
                return
            if not show_confirm_dialog(
                self, "删除弹幕", "删除当前筛选下的 {} 条弹幕？".format(len(self._messages))
            ):
                return
            room_id = self._selected_room or None
            if room_id:
                self._database.delete_live_message_rows(
                    room_id, [str(row.get("msg_key")) for row in self._messages]
                )
            else:
                for row in self._messages:
                    self._database.delete_live_message_rows(
                        str(row.get("room_id") or ""), [str(row.get("msg_key"))]
                    )
            self._refresh_messages(reset_page=False)
            show_floating_toast(self, "已删除筛选项")
        elif chosen is delete_all:
            if self._database is None:
                return
            if not show_confirm_dialog(self, "清空弹幕", "清空全部弹幕记录？不可恢复。"):
                return
            self._database.clear_live_messages()
            self._refresh_messages(reset_page=True)
            show_floating_toast(self, "已清空弹幕")

    def _open_live_room(self, room_id: str) -> None:
        room = next((item for item in self._rooms if str(item.get("room_id")) == room_id), None)
        url = live_engine.room_live_url(room or {"room_id": room_id})
        if not url:
            show_floating_toast(self, "这个房间没有可用链接", "warning")
            return
        QDesktopServices.openUrl(QUrl(url))

    # ------------------------------------------------------------------- 弹幕
    def _push_filtered(self) -> None:
        """按当前筛选（类型/地区/关键词/只看命中）把用户推进私信任务。"""
        rows, _total = self._message_query(0, 100000)
        targets = [
            row for row in rows
            if str(row.get("sec_uid") or "").strip() or str(row.get("user_id") or "").strip()
        ]
        if not targets:
            show_floating_toast(self, "当前筛选结果里没有可私信的用户（都缺 secUid）", "warning")
            return
        if not show_confirm_dialog(
            self, "推送筛选结果",
            "把当前筛选出的 {} 个用户推送到私信任务？\n（没有 secUid/UID 的会自动跳过）".format(
                len(targets)),
        ):
            return
        self.append_collection_log(
            "推送筛选结果：{} 个用户（地区={}，类型={}）".format(
                len(targets),
                "、".join(getattr(self, "_region_values", []) or []) or "全部",
                self.msg_type_filter.currentText() or "全部",
            )
        )
        self.push_requested.emit(targets)

    def _request_stop_monitor(self) -> None:
        """点「停止监控」立刻给反馈，再交给主窗口去收尾。"""
        self.stop_btn.setEnabled(False)
        self.append_collection_log("正在停止监控：正在关闭直播间窗口，通常 2-5 秒")
        self.monitor_stop_requested.emit()

    def _request_enrich(self) -> None:
        sec_uids: List[str] = []
        for row in self._messages:
            sec_uid = str(row.get("sec_uid") or "").strip()
            if sec_uid and sec_uid not in sec_uids:
                sec_uids.append(sec_uid)
            if len(sec_uids) >= 50:
                break
        if not sec_uids:
            show_floating_toast(self, "当前列表里没有 secUid，补不了资料", "warning")
            return
        self.append_collection_log("开始补资料：{} 个用户".format(len(sec_uids)))
        self.enrich_requested.emit(sec_uids)

    def _push_messages(self) -> None:
        if not self._messages:
            show_floating_toast(self, "没有可推送的弹幕", "warning")
            return
        self.push_requested.emit(list(self._messages))

    def _export_messages(self) -> None:
        if not self._messages and not self._msg_total:
            show_floating_toast(self, "没有可导出的弹幕", "warning")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出弹幕", "直播弹幕.csv", "CSV 文件 (*.csv)")
        if not path:
            return
        # 导出的是「当前筛选下的全部」，不是当前这一页
        all_rows, total = self._message_query(0, 100000)
        self.append_collection_log("导出弹幕：{} 条".format(total))
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["时间", "类型", "昵称", "内容", "主页", "房间"])
                for row in all_rows:
                    writer.writerow([
                        self._format_time(str(row.get("created_at") or "")),
                        _TYPE_LABELS.get(str(row.get("msg_type") or ""), str(row.get("msg_type") or "")),
                        str(row.get("nickname") or ""),
                        str(row.get("content") or ""),
                        str(row.get("user_url") or ""),
                        self._room_name(str(row.get("room_id") or "")),
                    ])
        except OSError as error:
            show_floating_toast(self, "导出失败：{}".format(error), "error")
            return
        show_floating_toast(self, "已导出 {} 条".format(total))