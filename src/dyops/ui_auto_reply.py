"""自动回复页面（私信监控回复）。

界面分三块，对应参考实现「自动回复 / 会话用户 / 回复记录」三个页签：

- 顶部控制卡：监控账号勾选（每个账号可单独「配置」）、共用话术来源、开始/暂停/停止；
- 中部页签：回复记录（谁、对方说了什么、回了什么、成败）与会话用户（未读、已回次数、勾选）；
- 运行日志沿用项目的 :class:`CollectionLogPanel` 浮窗，和采集页一致。

页面只发信号、不碰浏览器；编排在 :class:`dyops.ui_main.MainWindow`。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QMenu,
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from . import theme
from .auto_reply_store import (
    AUTO_REPLY_LIMITS,
    REPLY_STATE_LABELS,
    normalize_auto_reply_config,
    parse_keyword_lines,
)
from .models import AccountRecord, SessionStatus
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


_REPLY_ICONS = {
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


RECORD_COLUMNS = ("序号", "时间", "账号", "会话用户", "对方消息", "回复内容", "状态", "备注")





def _install_context_menu(table, handler) -> None:
    """给表格挂右键菜单。"""
    table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    table.customContextMenuRequested.connect(handler)


def _selected_keys(table, column: int = 0):
    """取选中行第 column 列上挂的标识（存在 UserRole 里）。"""
    keys = []
    for index in table.selectionModel().selectedRows() if table.selectionModel() else []:
        item = table.item(index.row(), column)
        if item is None:
            continue
        value = item.data(Qt.ItemDataRole.UserRole)
        if value is not None:
            keys.append(value)
    return keys

class AutoReplyConfigDialog(QDialog):
    """单账号配置：轮询节奏、回复条件、发送卡片。默认值与参考实现一致。"""

    def __init__(self, account_name: str, config: Dict[str, object], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("自动回复配置 · {}".format(account_name))
        self.setMinimumWidth(520)
        self.account_name = account_name
        config = normalize_auto_reply_config(config)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        title = QLabel("给每个账号单独配置")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("当前配置账号：{}".format(account_name))
        hint.setObjectName("mutedLabel")
        root.addWidget(hint)

        rhythm = QFrame()
        rhythm.setObjectName("embeddedPanel")
        rhythm_layout = QVBoxLayout(rhythm)
        rhythm_layout.setContentsMargins(14, 12, 14, 12)
        rhythm_layout.setSpacing(10)
        rhythm_layout.addWidget(_section_label("轮询节奏"))

        row = QHBoxLayout()
        row.setSpacing(10)
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(*AUTO_REPLY_LIMITS["interval_seconds"])
        self.interval_spin.setValue(int(config["interval_seconds"]))
        self.interval_spin.setToolTip("查完一个账号（扫描+回复）后，等待 N 秒再检查下一个账号")
        row.addWidget(_field("账号间隔（秒）", self.interval_spin))

        self.scan_spin = QSpinBox()
        self.scan_spin.setRange(*AUTO_REPLY_LIMITS["scan_limit"])
        self.scan_spin.setValue(int(config["scan_limit"]))
        self.scan_spin.setToolTip("每个账号最多扫多少个会话（默认 50）")
        row.addWidget(_field("每账号会话（个）", self.scan_spin))

        self.max_replies_spin = QSpinBox()
        self.max_replies_spin.setRange(*AUTO_REPLY_LIMITS["max_replies_per_conversation"])
        self.max_replies_spin.setValue(int(config["max_replies_per_conversation"]))
        self.max_replies_spin.setToolTip("同一会话本轮最多自动回复多少次；对方新消息仍可回")
        row.addWidget(_field("单会话回复上限（次）", self.max_replies_spin))
        rhythm_layout.addLayout(row)
        root.addWidget(rhythm)

        conditions = QFrame()
        conditions.setObjectName("embeddedPanel")
        conditions_layout = QVBoxLayout(conditions)
        conditions_layout.setContentsMargins(14, 12, 14, 12)
        conditions_layout.setSpacing(8)
        conditions_layout.addWidget(_section_label("回复条件"))
        keywords_label = QLabel("回复关键词（一行一个，留空＝命中所有会话）")
        keywords_label.setObjectName("fieldLabel")
        conditions_layout.addWidget(keywords_label)
        self.keywords_input = QPlainTextEdit()
        self.keywords_input.setFixedHeight(64)
        self.keywords_input.setPlaceholderText("例如：\n价格\n怎么买\n代理")
        self.keywords_input.setPlainText(str(config["keywords"] or ""))
        conditions_layout.addWidget(self.keywords_input)

        self.skip_self_box = QCheckBox("跳过自己话术（摘要与自己发过的话术相同则不再回复，防循环）")
        self.skip_self_box.setChecked(bool(int(config["skip_self_snippet"] or 0)))
        conditions_layout.addWidget(self.skip_self_box)
        self.skip_first_box = QCheckBox("第一次扫出的用户不回复（首轮历史消息不回，之后有新消息仍会回）")
        self.skip_first_box.setChecked(bool(int(config["skip_first_scan"] or 0)))
        conditions_layout.addWidget(self.skip_first_box)

        self.reply_group_box = QCheckBox("回复群聊（不勾选＝群消息一律不回，也不点开）")
        self.reply_group_box.setChecked(bool(int(config.get("reply_group") or 0)))
        self.reply_group_box.setToolTip(
            "不勾选时：扫描到群聊直接跳过，既不点开会话（点开会把群标成已读），也不发话术。\n"
            "判断依据来自私信接口的 conversation_id——群聊是纯数字（19 位），"
            "单聊是 0:1:自己uid:对方uid，不需要靠关键词或点开去猜。\n"
            "在别人群里自动发话术容易被踢、被举报，所以默认不勾。"
        )
        conditions_layout.addWidget(self.reply_group_box)
        root.addWidget(conditions)

        card = QFrame()
        card.setObjectName("embeddedPanel")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)
        self.send_card_box = QCheckBox("回复后追加一条「引导文案」（比如留微信/电话）")
        self.send_card_box.setChecked(bool(int(config["send_card"] or 0)))
        self.send_card_box.setToolTip(
            "先发话术，等「追加延迟」后再发一条普通文字，用来引导对方加微信/留电话。\n"
            "说明：抖音私信里的纯文本链接不可点，原生分享卡片只对企业号开放且受风控限制，\n"
            "所以这里走「文字引导」路线，转化靠话术。"
        )
        card_layout.addWidget(self.send_card_box)
        self.card_title_input = QLineEdit(str(config["card_title"] or ""))
        self.card_title_input.setPlaceholderText("引导文案，例如：V：abc123，备注来意哈")
        card_layout.addWidget(self.card_title_input)
        self.card_url_input = QLineEdit(str(config["card_url"] or ""))
        self.card_url_input.setPlaceholderText("可留空的补充（比如门店地址 / 官网）")
        card_layout.addWidget(self.card_url_input)
        delay_row = QHBoxLayout()
        delay_row.setSpacing(8)
        delay_label = QLabel("追加延迟（秒）")
        delay_label.setObjectName("fieldLabel")
        self.card_delay_spin = QDoubleSpinBox()
        self.card_delay_spin.setRange(0.2, 10.0)
        self.card_delay_spin.setSingleStep(0.2)
        self.card_delay_spin.setValue(float(config["card_delay_seconds"] or 1.0))
        delay_row.addWidget(delay_label)
        delay_row.addWidget(self.card_delay_spin)
        delay_row.addStretch(1)
        card_layout.addLayout(delay_row)
        root.addWidget(card)

        footer = QHBoxLayout()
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

    def values(self) -> Dict[str, object]:
        return normalize_auto_reply_config(
            {
                "interval_seconds": self.interval_spin.value(),
                "scan_limit": self.scan_spin.value(),
                "max_replies_per_conversation": self.max_replies_spin.value(),
                "keywords": self.keywords_input.toPlainText(),
                # 「回复对象」页签已移除，没有勾选入口，固定 0 = 所有会话都回复
                "only_checked": 0,
                "skip_self_snippet": 1 if self.skip_self_box.isChecked() else 0,
                "skip_first_scan": 1 if self.skip_first_box.isChecked() else 0,
                "reply_group": 1 if self.reply_group_box.isChecked() else 0,
                "send_card": 1 if self.send_card_box.isChecked() else 0,
                "card_title": self.card_title_input.text().strip(),
                "card_url": self.card_url_input.text().strip(),
                "card_delay_seconds": self.card_delay_spin.value(),
            }
        )


class AutoReplyPage(QWidget):
    start_requested = Signal(object)
    pause_requested = Signal()
    stop_requested = Signal()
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
        self._busy = False
        self._running = False

        # 会话记录实时刷新：运行中每 2 秒从库里重读一次会话表与回复记录，
        # 用户不用手动点「刷新」也能看到新会话 / 新回复。
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(2000)
        self._refresh_timer.timeout.connect(self._auto_refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(10)

        page_head = QHBoxLayout()
        page_head.setContentsMargins(0, 0, 0, 0)
        page_head.setSpacing(10)
        page_title = QLabel("自动回复")
        page_title.setObjectName("pageTitle")
        page_head.addWidget(page_title)
        page_subtitle = QLabel("轮询会话，按关键词与话术逐条随机回复")
        page_subtitle.setObjectName("pageSubtitle")
        page_head.addWidget(page_subtitle)
        page_head.setAlignment(page_subtitle, Qt.AlignmentFlag.AlignBottom)
        page_head.addStretch(1)
        self.header_pill = LivePill("0 个账号已选 · 今日已回复 0")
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
        card_head.addWidget(CardGlyph("list"))
        card_title = QLabel("自动回复控制")
        card_title.setObjectName("panelTitle")
        card_head.addWidget(card_title)
        card_note = QLabel("账号、话术与运行状态")
        card_note.setObjectName("cardNote")
        card_head.addWidget(card_note)
        card_head.addStretch(1)
        self.status_badge = PillBadge("未运行", "neutral")
        card_head.addWidget(self.status_badge)
        self.select_all_button = QPushButton("全选")
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.clear_button = QPushButton("清空")
        self.clear_button.clicked.connect(lambda: self._set_all_checked(False))
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self._request_refresh)
        for button in (self.select_all_button, self.clear_button, self.refresh_button):
            button.setObjectName("chipButton")
            button.setFixedSize(52, 30)

        # 运行控制与刷新统一放卡头右侧；下面账号行只保留账号相关操作。
        self.pause_button = QPushButton("暂停")
        self.pause_button.setObjectName("secondaryButton")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.pause_requested)
        self.start_button = QPushButton("开始监控")
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._request_start)
        self.stop_button = QPushButton("停止")
        self.stop_button.setObjectName("secondaryButton")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_requested)
        card_head.addWidget(self.pause_button)
        card_head.addWidget(self.start_button)
        card_head.addWidget(self.stop_button)
        card_head.addWidget(self.refresh_button)
        form.addLayout(card_head)

        # 账号区：只显示已选账号的标签，未选的收进「选择账号」弹窗（省空间、可扩到几十个账号）
        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        account_caption = QLabel("监控账号")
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
        self.picker_button.setToolTip("勾选要监控的账号")
        self.picker_button.clicked.connect(self._open_account_picker)
        account_row.addWidget(self.select_all_button, 0, Qt.AlignmentFlag.AlignVCenter)
        account_row.addWidget(self.clear_button, 0, Qt.AlignmentFlag.AlignVCenter)
        account_row.addWidget(self.picker_button, 0, Qt.AlignmentFlag.AlignVCenter)
        form.addLayout(account_row)
        self._apply_action_icons()
        self._checked_ids: set = set()

        template_row = QHBoxLayout()
        template_row.setSpacing(10)
        template_box = QVBoxLayout()
        template_box.setSpacing(4)
        template_label = QLabel("回复话术")
        template_label.setObjectName("fieldLabel")
        template_box.addWidget(template_label)
        self.template_combo = QComboBox()
        self.template_combo.setMinimumWidth(220)
        self.template_combo.currentIndexChanged.connect(self._refresh_template_hint)
        # 原来完全没有保存：每次重启都要重新选话术。选择一变就写 QSettings。
        self.template_combo.currentIndexChanged.connect(self._remember_template_choice)
        template_box.addWidget(self.template_combo)
        template_row.addLayout(template_box)
        self.template_hint = QLabel("话术取自「私信内容」的模板，一行一条，逐条随机发送。")
        self.template_hint.setObjectName("mutedLabel")
        template_row.addWidget(
            self.template_hint, 1, Qt.AlignmentFlag.AlignBottom
        )
        self.today_label = QLabel("今日已回复 0 条")
        self.today_label.setObjectName("resultCountLabel")
        template_row.addWidget(self.today_label, 0, Qt.AlignmentFlag.AlignBottom)
        form.addLayout(template_row)


        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self.operation_status = QLabel("")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setVisible(False)
        action_row.addWidget(self.operation_status)
        form.addLayout(action_row)
        root.addWidget(controls, 1)

        # 「回复记录」直接铺满。
        # 原「回复对象」页签已按需求移除：勾选控制回复范围的入口去掉后，
        # 配置里的 only_checked 一律按 0 保存——扫到的会话全部纳入自动回复，
        # 不再需要人工勾人（否则勾选框没了、库里还留着 1，会导致一个人都不回）。
        records_head = QHBoxLayout()
        records_head.setContentsMargins(0, 6, 0, 0)
        records_hint = QLabel("每次回复的结果：对方说了什么、回了什么、成功还是失败。")
        records_hint.setObjectName("mutedLabel")
        records_head.addWidget(records_hint)
        records_head.addStretch(1)
        self.record_count_label = QLabel("共 0 条")
        self.record_count_label.setObjectName("resultCountLabel")
        self.clear_records_button = QPushButton("清空记录")
        self.clear_records_button.setObjectName("secondaryButton")
        self.clear_records_button.setFixedHeight(26)
        self.clear_records_button.clicked.connect(self._clear_records)
        form.addLayout(records_head)

        self.record_table = QTableWidget(0, len(RECORD_COLUMNS))
        self.record_table.setObjectName("denseResultTable")
        self.record_table.setHorizontalHeaderLabels(list(RECORD_COLUMNS))
        # 「对方消息」「回复内容」两列吃剩余宽度：其余列固定窄宽，
        # 合计一定小于面板宽度，所以永远不出现横向滚动条。
        # 序号要放得下三位数、时间要放得下「2026-10-31 10:28:18」（实测需 153px）。
        _configure_table(self.record_table, (56, 156, 112, 124, 200, 200, 64, 112))
        record_header = self.record_table.horizontalHeader()
        for column in (4, 5):
            record_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        _install_context_menu(self.record_table, self._record_table_menu)
        form.addWidget(self.record_table, 1)
        records_pager = QHBoxLayout()
        records_pager.setContentsMargins(0, 6, 0, 0)
        records_pager.setSpacing(8)
        records_pager.addStretch(1)
        records_pager.addWidget(self.record_count_label)
        records_pager.addWidget(self.clear_records_button)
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

    def set_content_page(self, _page) -> None:
        """保持与其他页面一致：模板来源在「私信内容」，这里只读。"""

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        self._accounts = list(accounts)
        if self.database is not None:
            self._configs = self.database.list_auto_reply_configs()
        self._checked_ids = {
            account.id for account in self._accounts
            if account.enabled and int((self._configs.get(account.id) or {}).get("checked") or 0)
        }
        self._rebuild_account_rows()
        self.refresh_template_choices()
        self._update_header_pill()

    def _update_header_pill(self) -> None:
        if not hasattr(self, "header_pill"):
            return
        selected = len(getattr(self, "_checked_ids", set()))
        today = 0
        database = getattr(self, "database", None)
        if database is not None:
            try:
                today = database.auto_reply_today_count()
            except Exception:
                today = 0
        self.header_pill.set_text(
            "{} 个账号已选 · 今日已回复 {}".format(selected, today)
        )

    def _apply_action_icons(self) -> None:
        """开始/暂停/停止/选择账号按 B 补线性图标，颜色跟随主题。"""
        accent = theme.color("accent")
        muted = theme.color("muted")
        for button, body, color in (
            (self.start_button, _REPLY_ICONS["play"], "#ffffff"),
            (self.pause_button, _REPLY_ICONS["pause"], accent),
            (self.stop_button, _REPLY_ICONS["stop"], accent),
            (self.picker_button, _REPLY_ICONS["user"], accent),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        self._apply_action_icons()
        self.header_pill.refresh_theme()
        if hasattr(self, "status_badge"):
            self.status_badge.refresh_theme()

    def refresh_template_choices(self) -> None:
        if self.database is None:
            return
        templates = self.database.list_private_message_templates()
        current = self.current_template_id() or self._remembered_template_id()
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("（未选择模板）", "")
        for template in templates:
            name = str(template.get("name") or "未命名模板")
            self.template_combo.addItem(name, str(template.get("id") or ""))
        index = self.template_combo.findData(current)
        self.template_combo.setCurrentIndex(max(0, index))
        self.template_combo.blockSignals(False)
        self._refresh_template_hint()

    def current_template_id(self) -> str:
        if self.template_combo.count() == 0:
            return ""
        data = self.template_combo.currentData()
        return str(data or "")

    def _remembered_template_id(self) -> str:
        """上次选中的回复话术模板（存在与私信页相同的 QSettings 命名空间）。"""
        try:
            return str(
                QSettings("LocalTools", "DataOperationsConsole").value(
                    "auto_reply/template_id", ""
                ) or ""
            )
        except Exception:  # noqa: BLE001 - 读不到就当没选过
            return ""

    def _remember_template_choice(self, _index: int = 0) -> None:
        """选择变化即持久化，重启后自动带回（此前完全没有保存逻辑）。"""
        try:
            QSettings("LocalTools", "DataOperationsConsole").setValue(
                "auto_reply/template_id", self.current_template_id()
            )
        except Exception:  # noqa: BLE001 - 写不进去也不能影响界面
            pass

    def checked_account_ids(self) -> List[str]:
        order = {account.id: index for index, account in enumerate(self._accounts)}
        return sorted((aid for aid in self._checked_ids if aid in order), key=lambda aid: order[aid])

    def _unused_ids_placeholder(self) -> List[str]:
        return [account_id for account_id, box in self._row_boxes.items() if box.isChecked()]

    def start_payload(self) -> Dict[str, object]:
        template_id = self.current_template_id()
        # 以库里的最新配置为准：别的地方改了参数（或刚保存完）也不会用到旧值。
        if self.database is not None:
            self._configs = self.database.list_auto_reply_configs()
        configs: Dict[str, Dict[str, object]] = {}
        for account_id in self.checked_account_ids():
            config = dict(self._configs.get(account_id) or {})
            config["template_id"] = template_id
            configs[account_id] = normalize_auto_reply_config(config)
        return {
            "account_ids": self.checked_account_ids(),
            "configs": configs,
            "template_id": template_id,
        }

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self._running = busy
        # 运行中开启实时刷新；停止后关掉定时器（手动刷新仍可用）
        if busy:
            self._refresh_timer.start()
        else:
            self._refresh_timer.stop()
        self.start_button.setEnabled(not busy)
        # 按钮文案跟着状态走，一眼能看出「在监控/已停」
        self.start_button.setText("监控中…" if busy else "开始监控")
        self.stop_button.setEnabled(busy)
        self.stop_button.setText("停止")
        self.pause_button.setEnabled(busy)
        self.pause_button.setText("暂停")
        self.refresh_button.setEnabled(not busy)
        # 运行中锁住账号与配置入口：改了也只对下一轮生效，用户会以为没保存上。
        for button in (self.picker_button, self.select_all_button, self.clear_button):
            button.setEnabled(not busy)
        self.account_area.setEnabled(not busy)
        self.picker_button.setToolTip(
            "自动回复运行中，账号与配置已锁定；停止后可修改" if busy else "勾选要监控的账号"
        )
        self.status_badge.set_text("运行中" if busy else "未运行")
        self.status_badge.set_tone("ok" if busy else "neutral")
        # 运行信息只进日志面板：operation_status 挂在参数卡里，镜像一份就会在
        # 「参数」区域冒出日志行；运行态已经由上面的 status_badge 表达。
        if busy:
            self.begin_collection_logs(message or "自动回复已启动")

    def append_collection_log(self, message: str) -> None:
        self.log_panel.append(message)

    def begin_collection_logs(self, message: str = "") -> None:
        self.log_panel.clear()
        if message:
            self.log_panel.append(message)

    def mark_stopping(self) -> None:
        """点「停止」后到真正停下之间的中间态。"""
        self.start_button.setEnabled(False)
        self.start_button.setText("正在停止…")
        self.stop_button.setEnabled(False)
        self.stop_button.setText("停止中…")
        self.pause_button.setEnabled(False)
        self.status_badge.set_text("停止中")
        self.status_badge.set_tone("warn")

    def show_log(self) -> None:
        self.log_panel.show()

    def _toggle_log(self) -> None:  # 兼容旧调用：日志现在常驻，不再隐藏
        self.log_panel.show()

    def apply_run_result(self, result: object) -> None:
        data = result if isinstance(result, dict) else {}
        replied = int(data.get("replied") or 0)
        skipped = int(data.get("skipped") or 0)
        failed = int(data.get("failed") or 0)
        self.append_collection_log(
            "自动回复结束：已回复 {}，跳过 {}，失败 {}。".format(replied, skipped, failed)
        )
        self.set_busy(False)
        self.status_badge.set_text("已停止")
        self.status_badge.set_tone("neutral")
        self.refresh_records()

    def pause_toggle_label(self, paused: bool) -> None:
        self.pause_button.setText("继续" if paused else "暂停")
        self.status_badge.set_text("已暂停" if paused else "运行中")
        self.status_badge.set_tone("warn" if paused else "ok")

    def refresh_records(self) -> None:
        if self.database is None:
            return
        rows = self.database.list_auto_reply_records(limit=300)
        self.record_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                str(index + 1),
                _format_time(row.get("created_at")),
                str(row.get("account_name") or ""),
                str(row.get("peer_name") or ""),
                str(row.get("inbound_text") or ""),
                str(row.get("reply_text") or ""),
                REPLY_STATE_LABELS.get(str(row.get("state") or ""), str(row.get("state") or "")),
                str(row.get("error") or ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 1:
                    item.setData(Qt.ItemDataRole.UserRole, row.get("id"))
                self.record_table.setItem(index, column, item)
        self.record_count_label.setText("共 {} 条".format(len(rows)))
        try:
            self.today_label.setText("今日已回复 {} 条".format(self.database.auto_reply_today_count()))
        except Exception:
            pass
        self._update_header_pill()

    def _auto_refresh(self) -> None:
        """定时回调：只在运行中重读数据，避免空转刷库。"""
        if not self._running or self.database is None:
            return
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

    def _request_refresh(self) -> None:
        """刷新并给可见反馈（原来点完没有任何提示）。"""
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新账号与回复记录", "success")

    def _request_start(self) -> None:
        if not self.checked_account_ids():
            show_floating_toast(self, "请先勾选至少一个监控账号", "error")
            return
        if not self.current_template_id():
            show_floating_toast(self, "请先选择回复话术模板（话术在「私信内容」里维护）", "error")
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
        if self._running:
            show_floating_toast(self, "自动回复运行中不能改账号或配置，请先停止", "warning")
            return
        usable = [account for account in self._accounts if account.enabled]
        dialog = AccountPickerDialog(
            "选择要监控的账号",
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
            self.database.set_auto_reply_checked(checked, True)
            self.database.set_auto_reply_checked(unchecked, False)
        except Exception:
            pass
        for account_id in list(self._checked_ids) + unchecked:
            config = dict(self._configs.get(account_id) or {})
            config["checked"] = 1 if account_id in self._checked_ids else 0
            self._configs[account_id] = config

    def _open_config(self, account: AccountRecord) -> None:
        if self.database is None:
            return
        if self._running:
            show_floating_toast(self, "自动回复运行中不能改配置，请先停止", "warning")
            return
        config = self.database.get_auto_reply_config(account.id)
        dialog = AutoReplyConfigDialog(account.nickname or account.id, config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        saved = self.database.save_auto_reply_config(account.id, dialog.values())
        self._configs[account.id] = saved
        self._rebuild_account_rows()
        show_floating_toast(self, "已保存「{}」的自动回复配置".format(account.nickname or account.id))

    def _refresh_template_hint(self, *_args) -> None:
        if self.database is None:
            return
        template_id = self.current_template_id()
        if not template_id:
            self.template_hint.setText("话术取自「私信内容」的模板，一行一条，逐条随机发送。")
            return
        templates = {item["id"]: item for item in self.database.list_private_message_templates()}
        template = templates.get(template_id)
        if not template:
            self.template_hint.setText("模板已删除，请重新选择。")
            return
        lines = [line for line in str(template.get("content") or "").splitlines() if line.strip()]
        self.template_hint.setText(
            "模板「{}」共 {} 条话术；随机取一条，同一账号不连续重复。".format(
                template.get("name") or "未命名", len(lines)
            )
        )

    def _record_table_menu(self, position) -> None:
        if self.database is None:
            return
        menu = QMenu(self)
        style_menu(menu)
        delete_action = menu.addAction("删除选中记录")
        menu.addSeparator()
        clear_action = menu.addAction("清空全部回复记录")
        delete_action.setEnabled(bool(self.record_table.selectionModel().selectedRows()))
        chosen = menu.exec(self.record_table.viewport().mapToGlobal(position))
        if chosen is delete_action:
            keys = [value for value in _selected_keys(self.record_table, 1) if value is not None]
            if not keys:
                return
            if not show_confirm_dialog(
                self,
                "删除回复记录",
                "确定删除选中的 {} 条回复记录吗？".format(len(keys)),
                confirm_text="删除",
                cancel_text="取消",
                danger=True,
            ):
                return
            removed = self.database.delete_auto_reply_records(keys)
            self.append_collection_log("已删除 {} 条回复记录".format(removed))
            self.refresh_records()
        elif chosen is clear_action:
            if not show_confirm_dialog(
                self,
                "清空回复记录",
                "确定清空全部回复记录吗？此操作不可恢复。",
                confirm_text="全部清空",
                cancel_text="取消",
                danger=True,
            ):
                return
            removed = self.database.clear_auto_reply_records()
            self.append_collection_log("已清空回复记录（{} 条）".format(removed))
            self.refresh_records()

    def _clear_records(self) -> None:
        if self.database is None:
            return
        if not show_confirm_dialog(
            self,
            "清空回复记录",
            "确定清空全部回复记录吗？此操作不可恢复。",
            confirm_text="全部清空",
            cancel_text="取消",
            danger=True,
        ):
            return
        removed = self.database.clear_auto_reply_records()
        self.append_collection_log("已清空回复记录（{} 条）".format(removed))
        self.refresh_records()


def _configure_table(table: QTableWidget, widths) -> None:
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().setVisible(False)
    table.setAlternatingRowColors(False)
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


def _section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("compactSectionTitle")
    return label


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("mutedLabel")
    return label


def _summary_text(config: Dict[str, object]) -> str:
    if not config:
        return ""
    keywords = parse_keyword_lines(config.get("keywords"))
    parts = ["间隔 {}s".format(config.get("interval_seconds") or 5)]
    parts.append("会话上限 {}".format(config.get("scan_limit") or 50))
    parts.append("单会话 {} 次".format(config.get("max_replies_per_conversation") or 30))
    if keywords:
        parts.append("关键词 {}".format("/".join(keywords[:3])))
    if int(config.get("send_card") or 0):
        parts.append("发卡片")
    return " · ".join(parts)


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
