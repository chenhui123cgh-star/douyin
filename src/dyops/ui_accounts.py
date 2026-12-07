from __future__ import annotations

import re
from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMenu, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .models import (
    AccountRecord,
    SessionStatus,
)
from . import theme
from . import window_layout
from .ui_common import (
    STATUS_LABELS,
    CardGlyph,
    LivePill,
    PillBadge,
    _rgba,
    line_icon,
    show_confirm_dialog,
    show_floating_toast,
    status_color,
    style_menu,
)


_BUTTON_ICONS = {
    "key": (
        '<circle cx="7" cy="12" r="4"/>'
        '<path d="M11 12h10"/><path d="M18 12v3"/><path d="M15 12v2"/>'
    ),
    "upload": (
        '<path d="M12 16V4"/><path d="m7 9 5-5 5 5"/>'
        '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>'
    ),
    "trash": (
        '<path d="M4 7h16"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
        '<path d="M6 7l1 13h10l1-13"/><path d="M10 11v5"/><path d="M14 11v5"/>'
    ),
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
}


class _StatusBadge(QFrame):
    """账号管理工具栏右侧的操作状态徽章：状态圆点 + 12px 文字，随主题自动换色。

    对外只暴露 setText / text / refresh_theme，与 QLabel 的 operation_status 用法兼容。
    """

    _TONE_KEYWORDS = (
        ("bad", ("失败", "错误", "停止", "取消", "异常", "不存在", "无法", "未就绪")),
        ("warn", ("等待", "待人工", "手动", "需要", "风险")),
        ("ok", ("完成", "成功", "恢复", "已保存", "已删除", "已启用", "已停用")),
    )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("opStatusBadge")
        self.setFixedHeight(26)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 0, 11, 0)
        layout.setSpacing(6)
        self._dot = QLabel("")
        self._dot.setObjectName("opStatusDot")
        self._dot.setFixedSize(7, 7)
        layout.addWidget(self._dot)
        self._label = QLabel("空闲")
        self._label.setObjectName("opStatusText")
        layout.addWidget(self._label)
        self._tone = "neutral"
        self.refresh_theme()

    def setText(self, text: str) -> None:  # noqa: N802 - 兼容 QLabel 调用方
        text = str(text or "").strip() or "空闲"
        self._label.setText(text)
        self._tone = self._tone_for(text)
        self.refresh_theme()

    def text(self) -> str:
        return self._label.text()

    @classmethod
    def _tone_for(cls, text: str) -> str:
        for tone, keywords in cls._TONE_KEYWORDS:
            if any(keyword in text for keyword in keywords):
                return tone
        if text not in ("空闲", "就绪"):
            return "info"
        return "neutral"

    def refresh_theme(self) -> None:
        if self._tone == "bad":
            fg, bg = theme.color("danger"), _rgba(theme.color("danger"), 26)
        elif self._tone == "ok":
            fg, bg = theme.color("success"), _rgba(theme.color("success"), 26)
        elif self._tone == "warn":
            fg, bg = theme.color("warning"), _rgba(theme.color("warning"), 26)
        elif self._tone == "info":
            fg, bg = theme.color("accent"), theme.color("accent_soft")
        else:
            fg, bg = theme.color("muted"), theme.color("hover")
        self.setStyleSheet(
            "QFrame#opStatusBadge{background:%s;border:1px solid %s;border-radius:13px;}"
            "QLabel#opStatusDot{background:%s;border-radius:3px;}"
            "QLabel#opStatusText{background:transparent;color:%s;font-size:12px;font-weight:600;}"
            % (bg, _rgba(fg, 46), fg, fg)
        )


class AccountsPage(QWidget):
    login_requested = Signal()
    cookie_import_requested = Signal(str)
    cookie_copy_requested = Signal(str, str)  # (账号ID, essential|all)
    cookie_relogin_requested = Signal(str, str)  # (账号ID, Cookie 文本)
    validate_requested = Signal(str)
    validate_all_requested = Signal()
    verification_requested = Signal(str)
    note_requested = Signal(str)
    wechat_requested = Signal(str)
    delete_requested = Signal(str)
    delete_selected_confirmed = Signal(list)
    delete_all_requested = Signal()
    enabled_changed = Signal(str, bool)
    # 账号级代理选择变化：(账号ID, 选择值)。由主窗口落库。
    proxy_changed = Signal(str, str)
    # 重置某账号的浏览器环境目录（排障用，登录态不受影响）
    reset_env_requested = Signal(str)
    enable_all_requested = Signal(bool)
    refresh_requested = Signal()
    stop_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._accounts: List[AccountRecord] = []
        self._proxy_options: List[str] = []
        # Guard so repopulating the table does not look like an operator toggle.
        self._loading = False
        # 校验状态条运行态：running（进度中）/ done（结果展示）/ 空（隐藏）
        self._validate_mode = ""
        self._validate_total = 1
        self._validate_done = 0
        self._validate_timer: Optional[QTimer] = None
        self._validate_tone = "info"

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(11)

        heading = QLabel("账号管理")
        heading.setObjectName("pageTitle")
        heading_row = QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(10)
        heading_row.addWidget(heading)
        subtitle = QLabel("登录、代理与会话状态")
        subtitle.setObjectName("pageSubtitle")
        heading_row.addWidget(subtitle)
        heading_row.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        heading_row.addStretch(1)
        self._count_pill = LivePill("0 个账号 · 0 个可用")
        heading_row.addWidget(self._count_pill)
        heading_row.setAlignment(self._count_pill, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(heading_row)

        toolbar = QWidget()
        toolbar.setObjectName("accountsToolbar")
        toolbar.setStyleSheet("QWidget#accountsToolbar { background: transparent; }")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        toolbar_layout.setSpacing(8)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.login_button = QPushButton("登录账号")
        self.login_button.setObjectName("primaryButton")
        self.login_button.clicked.connect(self._request_login)
        self.cookie_button = QPushButton("导入 Cookie")
        self.cookie_button.setToolTip("粘贴浏览器里复制出来的 Cookie，免扫码登录")
        self.cookie_button.clicked.connect(self._request_cookie_import)
        self.delete_button = QPushButton("删除账号")
        self.delete_button.setObjectName("dangerButton")
        self.delete_button.clicked.connect(self._request_delete)
        self.stop_button = QPushButton("停止当前操作")
        self.stop_button.clicked.connect(self.stop_requested)
        self.stop_button.setVisible(False)

        # 顶栏只留核心入口；校验/批量开关/刷新都进了右键菜单，验证入口进了状态列。
        # 宽度按文字实际需要来，不写死数字，避免窄窗口下按钮互相压盖被截断。
        self._apply_button_icons()
        for button in (
            self.login_button,
            self.cookie_button,
            self.delete_button,
            self.stop_button,
        ):
            button.setFixedSize(button.sizeHint().width() + 12, 34)

        for button in (
            self.login_button,
            self.cookie_button,
            self.delete_button,
            self.stop_button,
        ):
            action_row.addWidget(button)
        action_row.addStretch(1)
        self.operation_status = _StatusBadge()
        action_row.addWidget(self.operation_status)
        toolbar_layout.addLayout(action_row)
        root.addWidget(toolbar)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(14, 12, 14, 14)
        panel_layout.setSpacing(8)
        panel_head = QHBoxLayout()
        panel_head.setContentsMargins(0, 0, 0, 0)
        panel_head.setSpacing(7)
        panel_head.addWidget(CardGlyph("user"))
        panel_title = QLabel("账号列表")
        panel_title.setObjectName("panelTitle")
        panel_head.addWidget(panel_title)
        panel_note = QLabel("登录态、代理与启用状态")
        panel_note.setObjectName("cardNote")
        panel_head.addWidget(panel_note)
        panel_head.addStretch(1)
        panel_layout.addLayout(panel_head)
        # 校验状态条：校验中显示进度条与当前账号，结束后显示彩色结果，默认隐藏；
        # 放在列表标题正下方而不是角落徽章，避免校验反馈被忽略。
        self.validate_bar = QFrame()
        self.validate_bar.setObjectName("validateBar")
        self.validate_bar.setVisible(False)
        bar_layout = QHBoxLayout(self.validate_bar)
        bar_layout.setContentsMargins(12, 7, 12, 7)
        bar_layout.setSpacing(9)
        self._validate_dot = QLabel("")
        self._validate_dot.setObjectName("validateDot")
        self._validate_dot.setFixedSize(8, 8)
        bar_layout.addWidget(self._validate_dot)
        self._validate_text = QLabel("")
        self._validate_text.setObjectName("validateText")
        bar_layout.addWidget(self._validate_text, 1)
        self.validate_progress = QProgressBar()
        self.validate_progress.setObjectName("validateProgress")
        self.validate_progress.setTextVisible(False)
        self.validate_progress.setFixedHeight(6)
        self.validate_progress.setFixedWidth(180)
        bar_layout.addWidget(self.validate_progress)
        panel_layout.addWidget(self.validate_bar)
        # 10 列：序号提到最前面（账号多了以后按序号定位更方便）
        self._avatar_service = None
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["序号", "账号名称", "UID", "SecUID", "账号类型", "会话状态", "最后校验", "代理", "备注", "启用"]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)   # 序号
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)        # 账号名称
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)        # UID
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)        # SecUID
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)   # 账号类型
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)   # 会话状态
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)   # 最后校验
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)   # 代理
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)            # 备注
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)   # 启用
        header.resizeSection(1, 120)
        header.resizeSection(2, 90)
        header.resizeSection(3, 110)
        self.table.itemSelectionChanged.connect(self._sync_action_state)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellDoubleClicked.connect(self._handle_cell_double_click)
        self.table.cellClicked.connect(self._handle_cell_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        panel_layout.addWidget(self.table)
        pager = QHBoxLayout()
        pager.setContentsMargins(0, 0, 0, 0)
        pager.setSpacing(8)
        self._pager_summary = QLabel("共 0 个账号")
        self._pager_summary.setObjectName("cardNote")
        pager.addWidget(self._pager_summary, 1)
        self._pager_pending = PillBadge("待验证 0", "neutral")
        self._pager_expired = PillBadge("已过期 0", "bad")
        pager.addWidget(self._pager_pending)
        pager.addWidget(self._pager_expired)
        panel_layout.addLayout(pager)
        root.addWidget(panel, 1)

        pool_card = QFrame()
        pool_card.setObjectName("panel")
        pool_layout = QVBoxLayout(pool_card)
        pool_layout.setContentsMargins(16, 11, 16, 11)
        pool_layout.setSpacing(7)
        pool_head = QHBoxLayout()
        pool_head.setContentsMargins(0, 0, 0, 0)
        pool_head.setSpacing(7)
        pool_head.addWidget(CardGlyph("grid"))
        pool_title = QLabel("账号池状态")
        pool_title.setObjectName("panelTitle")
        pool_head.addWidget(pool_title)
        pool_note = QLabel("由账号表实时汇总")
        pool_note.setObjectName("cardNote")
        pool_head.addWidget(pool_note)
        pool_head.addStretch(1)
        pool_layout.addLayout(pool_head)
        pool_metrics = QHBoxLayout()
        pool_metrics.setSpacing(20)
        self._pool_values: dict = {}
        for key, caption in (
            ("valid", "有效会话"),
            ("manual", "待人工验证"),
            ("expired", "登录已过期"),
            ("proxy", "已配置独立代理"),
        ):
            box = QVBoxLayout()
            box.setSpacing(0)
            value = QLabel("0")
            caption_label = QLabel(caption)
            caption_label.setObjectName("mutedLabel")
            box.addWidget(value)
            box.addWidget(caption_label)
            pool_metrics.addLayout(box)
            self._pool_values[key] = value
        pool_metrics.addStretch(1)
        pool_layout.addLayout(pool_metrics)
        root.addWidget(pool_card)
        self._sync_action_state()

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        selected_id = self.selected_account_id()
        self._accounts = accounts
        self._loading = True
        try:
            self._fill_rows(accounts, selected_id)
        finally:
            self._loading = False
        self._update_pool()
        self._sync_action_state()

    def _update_pool(self) -> None:
        valid = sum(
            1 for account in self._accounts
            if account.session_status == SessionStatus.VALID.value
        )
        manual = sum(
            1 for account in self._accounts
            if account.session_status == SessionStatus.NEEDS_HUMAN.value
        )
        expired = sum(
            1 for account in self._accounts
            if account.session_status == SessionStatus.EXPIRED.value
        )
        proxy = sum(
            1 for account in self._accounts
            if account.proxy and account.proxy != "direct"
        )
        tones = (
            ("valid", valid, "success"),
            ("manual", manual, "warning"),
            ("expired", expired, "danger"),
            ("proxy", proxy, "text"),
        )
        for key, value, tone in tones:
            label = self._pool_values.get(key)
            if label is None:
                continue
            label.setText(str(value))
            label.setStyleSheet(
                "background:transparent;color:%s;font-size:22px;font-weight:700;"
                % theme.color(tone)
            )

    def _apply_button_icons(self) -> None:
        """工具栏按钮补 B 的线性图标，颜色跟随当前主题。"""
        muted = theme.color("muted")
        accent = theme.color("accent")
        danger = theme.color("danger")
        for button, body, color in (
            (self.login_button, _BUTTON_ICONS["key"], "#ffffff"),
            (self.cookie_button, _BUTTON_ICONS["upload"], accent),
            (self.delete_button, _BUTTON_ICONS["trash"], danger),
            (self.stop_button, _BUTTON_ICONS["stop"], accent),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        """主题切换时只重算表格里的语义色，不重载账号数据。"""
        self._apply_button_icons()
        muted = theme.color("muted")
        self.operation_status.refresh_theme()
        if self.validate_bar.isVisible():
            self._style_validate_bar(self._validate_tone)
        self._count_pill.refresh_theme()
        self._pager_pending.refresh_theme()
        self._pager_expired.refresh_theme()
        self._update_pool()
        # 给 item 调 setForeground 会经 Qt 的 dataChanged 触发 itemChanged，而
        # _on_item_changed 只挡 self._loading 和非「启用」列 —— 换一次肤就会对每个
        # 停用账号写一次库、并重建整张账号表，而且重建发生在本循环内部（行号会错）。
        self.table.blockSignals(True)
        try:
            for row, account in enumerate(self._accounts):
                if row >= self.table.rowCount():
                    break
                status_item = self.table.item(row, 5)
                if status_item is not None:
                    status_item.setForeground(status_color(account.session_status))
                if not account.enabled:
                    name_item = self.table.item(row, 1)
                    enabled_item = self.table.item(row, 9)
                    if name_item is not None:
                        name_item.setForeground(QColor(muted))
                    if enabled_item is not None:
                        enabled_item.setForeground(QColor(muted))
        finally:
            self.table.blockSignals(False)

    def _fill_rows(self, accounts: List[AccountRecord], selected_id: Optional[str]) -> None:
        valid_count = sum(
            1 for account in accounts
            if account.session_status == SessionStatus.VALID.value
        )
        enabled_count = sum(1 for account in accounts if account.enabled)
        pending_count = sum(
            1 for account in accounts
            if account.session_status in (
                SessionStatus.UNKNOWN.value,
                SessionStatus.NEEDS_HUMAN.value,
            )
        )
        expired_count = sum(
            1 for account in accounts
            if account.session_status == SessionStatus.EXPIRED.value
        )
        self._count_pill.set_text(f"{len(accounts)} 个账号 · {valid_count} 个可用")
        self._pager_summary.setText(
            f"共 {len(accounts)} 个账号 · {enabled_count} 个启用 · {valid_count} 个有效会话"
        )
        self._pager_pending.set_text(f"待验证 {pending_count}")
        self._pager_pending.setVisible(bool(pending_count))
        self._pager_expired.set_text(f"已过期 {expired_count}")
        self._pager_expired.setVisible(bool(expired_count))
        self.table.setRowCount(len(accounts))
        row_to_select = -1
        for row, account in enumerate(accounts):
            full_name = account.nickname or "资料待完善"
            name_item = QTableWidgetItem(full_name)
            name_item.setData(Qt.ItemDataRole.UserRole, account.id)
            # 头像由 UserCellDelegate 直接画（见 ui_common），这里只负责发起抓取
            if self._avatar_service is not None:
                self._avatar_service.request(account)
            uid_item = QTableWidgetItem(self._compact_identifier(account.uid))
            sec_uid_item = QTableWidgetItem(self._compact_identifier(account.sec_uid))
            name_item.setToolTip(full_name)
            if account.uid:
                uid_item.setToolTip(account.uid)
            if account.sec_uid:
                sec_uid_item.setToolTip(account.sec_uid)
            account_type_item = QTableWidgetItem(self._account_type_label(account.account_type))
            status_item = QTableWidgetItem(STATUS_LABELS.get(account.session_status, account.session_status))
            status_item.setForeground(status_color(account.session_status))
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            # 失效 / 待人工的账号，把状态列变成一个可点击的「重新验证」入口：
            # 只有这两种状态才真正需要打开可见窗口处理验证，有效/未校验的账号
            # 保持纯文字、不可点。这样「验证窗口」按钮就退化成按需出现的内联链接。
            if account.session_status in (
                SessionStatus.EXPIRED.value,
                SessionStatus.NEEDS_HUMAN.value,
            ):
                status_item.setText("重新验证")
                status_item.setData(Qt.ItemDataRole.UserRole, account.id)
                status_item.setToolTip("点击打开验证窗口，处理该账号的登录/验证码")
                # 用下划线字体区分「可点击链接」与普通状态文字
                font = QFont()
                font.setUnderline(True)
                status_item.setFont(font)
            checked_item = QTableWidgetItem(self._format_time(account.last_checked_at))
            note_item = QTableWidgetItem(account.note)
            seq_item = QTableWidgetItem(str(row + 1))
            seq_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            for column, item in enumerate(
                (
                    seq_item,
                    name_item,
                    uid_item,
                    sec_uid_item,
                    account_type_item,
                    status_item,
                    checked_item,
                )
            ):
                self.table.setItem(row, column, item)
            # 列6：代理 IP 下拉
            proxy_combo = QComboBox()
            proxy_combo.blockSignals(True)
            proxy_combo.addItem("跟随全局", "")
            proxy_combo.addItem("不使用代理", "direct")
            for addr in getattr(self, "_proxy_options", []):
                proxy_combo.addItem(addr, addr)
            proxy_combo.addItem("手动输入…", "__manual__")
            saved = str(getattr(account, "proxy", "") or "")
            if saved and saved not in getattr(self, "_proxy_options", []):
                # 代理已被从设置里删除时，仍然把账号原来的选择显示出来，
                # 避免下拉静默跳回「跟随全局」造成误以为没设置过。
                proxy_combo.addItem(saved + "（已删除）", saved)
            saved_index = proxy_combo.findData(saved)
            if saved_index >= 0:
                proxy_combo.setCurrentIndex(saved_index)
            # 记住「库里真实值」：用户点「手动输入…」又取消/输错时要退回到它，
            # 否则下拉显示「跟随全局」而库里还是旧代理，两边对不上。
            proxy_combo.setProperty("saved_proxy", saved)
            proxy_combo.blockSignals(False)
            proxy_combo.currentIndexChanged.connect(
                lambda _i=False, aid=account.id, name=full_name, c=proxy_combo:
                    self._on_proxy_changed(aid, name, c)
            )
            self.table.setCellWidget(row, 7, proxy_combo)
            self.table.setItem(row, 8, note_item)
            # 列8：启用开关（默认启用）。停用的账号不参与私信轮询与采集。
            enabled_item = QTableWidgetItem("启用" if account.enabled else "已停用")
            enabled_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
            )
            enabled_item.setCheckState(
                Qt.CheckState.Checked if account.enabled else Qt.CheckState.Unchecked
            )
            enabled_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            enabled_item.setData(Qt.ItemDataRole.UserRole, account.id)
            enabled_item.setToolTip("勾选=参与私信轮询；取消勾选=暂停该账号")
            if not account.enabled:
                muted = QColor(theme.color("muted"))
                name_item.setForeground(muted)
                enabled_item.setForeground(muted)
            self.table.setItem(row, 9, enabled_item)
            if account.id == selected_id:
                row_to_select = row
        if row_to_select >= 0:
            self.table.selectRow(row_to_select)
        elif accounts:
            self.table.selectRow(0)
        self._sync_action_state()

    def set_avatar_service(self, service) -> None:  # noqa: ANN001
        """注入头像服务：抓到新头像时重绘表格（头像由 delegate 画）。"""
        self._avatar_service = service
        if service is not None:
            service.ready.connect(lambda _account_id: self.table.viewport().update())

    def set_proxy_options(self, options: List[str]) -> None:
        self._proxy_options = list(options)
        for row in range(self.table.rowCount()):
            combo = self.table.cellWidget(row, 7)
            if isinstance(combo, QComboBox):
                current = combo.currentData()
                combo.blockSignals(True)
                combo.clear()
                combo.addItem("跟随全局", "")
                combo.addItem("不使用代理", "direct")
                for addr in self._proxy_options:
                    combo.addItem(addr, addr)
                combo.addItem("手动输入…", "__manual__")
                idx = combo.findData(current)
                if idx < 0 or current == "__manual__":
                    # 当前停在「手动输入…」说明上次没填成功，恢复成库里的值
                    idx = combo.findData(str(combo.property("saved_proxy") or ""))
                combo.setCurrentIndex(max(0, idx))
                combo.blockSignals(False)

    @staticmethod
    def _restore_proxy_choice(combo: QComboBox) -> None:
        """把下拉退回到「库里真实保存的值」（取消输入 / 输错地址时用）。"""
        saved = str(combo.property("saved_proxy") or "")
        index = combo.findData(saved)
        if index < 0:
            index = combo.findData("")
        combo.blockSignals(True)
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)

    def _on_proxy_changed(self, account_id: str, name: str, combo: QComboBox) -> None:
        """账号级代理选择写入数据库：'' = 跟随全局，direct = 不用代理，其它 = 具体地址。"""
        choice = str(combo.currentData() or "")
        if choice == "__manual__":
            text, accepted = QInputDialog.getText(
                self,
                "手动指定代理（{}）".format(name),
                "填 host:port，也可带账号密码（user:pass@host:port）：\n"
                "例：1.2.3.4:8080 或 user:pass@1.2.3.4:8080",
            )
            address = str(text or "").strip()
            if not accepted or not address:
                # 取消：退回库里真实值（不是一律退回「跟随全局」）
                self._restore_proxy_choice(combo)
                return
            from . import proxy as proxy_module

            normalized = proxy_module.normalize(address, "http")
            if not normalized:
                show_floating_toast(
                    self, "地址格式不对，正确写法：1.2.3.4:8080（IP:端口）", "error"
                )
                self._restore_proxy_choice(combo)
                return
            combo.blockSignals(True)
            index = combo.findData(normalized)
            if index < 0:
                combo.addItem(normalized, normalized)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
            combo.blockSignals(False)
            combo.setProperty("saved_proxy", normalized)
            choice = normalized
        else:
            combo.setProperty("saved_proxy", choice)
        self.proxy_changed.emit(str(account_id), choice)
        label = "跟随全局" if not choice else ("不使用代理" if choice == "direct" else choice)
        show_floating_toast(
            self,
            "账号「{}」代理已设为：{}".format(name, label),
            "success",
        )

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """Only the 启用 column writes back; repopulation sets _loading first."""
        if self._loading or item.column() != 9:
            return
        account_id = item.data(Qt.ItemDataRole.UserRole)
        if not account_id:
            return
        self.enabled_changed.emit(str(account_id), item.checkState() == Qt.CheckState.Checked)

    def _bring_windows_back(self) -> None:
        """已移除「找回窗口」按钮（2026-10-30 用户要求），此方法保留仅为兼容，
        不再被界面调用。"""
        try:
            handled = window_layout.bring_windows_back()
        except Exception as error:  # noqa: BLE001 - 窗口 API 失败不该崩界面
            show_floating_toast(self, "找回窗口失败：{}".format(error), "error")
            return
        if handled:
            message = "已把 {} 个浏览器窗口搬回屏幕并置前".format(handled)
            show_floating_toast(self, message, "success")
            self.operation_status.setText(message)
        else:
            message = "没有找到抖音浏览器窗口；如果窗口已被关闭，请重新点「登录账号」或「验证窗口」"
            show_floating_toast(self, message, "warning")
            self.operation_status.setText(message)

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.login_button.setEnabled(not busy)
        self.delete_button.setEnabled(not busy)
        self.stop_button.setVisible(busy)
        self.operation_status.setText(message or ("正在执行..." if busy else "空闲"))
        self._sync_action_state(busy=busy)

    # ------------------------------------------------------------ 校验状态条

    _VALIDATE_PROGRESS_RE = re.compile(r"第\s*(\d+)\s*/\s*(\d+)")

    def begin_validation(self, total: int, label: str = "正在校验...") -> None:
        """校验开始：弹出进度条并清零，替代原先只在角落徽章里滚动的文字。"""
        self._validate_total = max(1, int(total or 1))
        self._validate_done = 0
        self._validate_mode = "running"
        if self._validate_timer is not None:
            self._validate_timer.stop()
        self.validate_progress.setVisible(True)
        self.validate_progress.setRange(0, self._validate_total)
        self.validate_progress.setValue(0)
        self._validate_text.setText(label)
        self.validate_bar.setVisible(True)
        self._style_validate_bar("info")

    def update_validation(self, message: str) -> None:
        """校验进度回调：从「第 X/Y 个账号」解析进度，其它消息只更新文字。"""
        if self._validate_mode != "running":
            return
        match = self._VALIDATE_PROGRESS_RE.search(message or "")
        if match:
            self._validate_done = int(match.group(1))
            self._validate_total = max(int(match.group(2)), 1)
            self.validate_progress.setRange(0, self._validate_total)
            self.validate_progress.setValue(self._validate_done)
        self._validate_text.setText(message or self._validate_text.text())

    def finish_validation(self, message: str, tone: Optional[str] = None) -> None:
        """校验结束：进度条换成彩色结果文字，30 秒后自动收起。

        tone 由调用方按真实状态（status / 统计计数）给，不解析文案——结果串
        必然含「失败 0」这类字样，靠关键字猜会误判颜色。
        """
        self._validate_mode = "done"
        self._validate_tone = tone or self._default_tone(message)
        self.validate_progress.setVisible(False)
        self._validate_text.setText(message or "校验结束")
        self.validate_bar.setVisible(True)
        self._style_validate_bar(self._validate_tone)
        if self._validate_timer is None:
            self._validate_timer = QTimer(self)
            self._validate_timer.setSingleShot(True)
            self._validate_timer.timeout.connect(self._hide_validate_bar)
        self._validate_timer.start(30000)

    @staticmethod
    def _default_tone(message: str) -> str:
        """兜底分级：只看结果里的条数，不做任何文案匹配。"""
        text = message or ""

        def count(label: str) -> int:
            match = re.search(label + r"\s*(\d+)", text)
            return int(match.group(1)) if match else 0

        if count("失败") > 0:
            return "bad"
        if count("失效") > 0 or count("待验证") > 0:
            return "warn"
        return "info"

    def validation_running(self) -> bool:
        return self._validate_mode == "running"

    def _hide_validate_bar(self) -> None:
        self._validate_mode = ""
        self.validate_bar.setVisible(False)

    def _style_validate_bar(self, tone: str) -> None:
        colors = {
            "bad": theme.color("danger"),
            "warn": theme.color("warning"),
            "ok": theme.color("success"),
            "info": theme.color("accent"),
        }
        fg = colors.get(tone, theme.color("accent"))
        self.validate_bar.setStyleSheet(
            "QFrame#validateBar{background:%s;border:1px solid %s;border-radius:8px;}"
            "QLabel#validateDot{background:%s;border-radius:4px;}"
            "QLabel#validateText{background:transparent;color:%s;font-size:13px;font-weight:600;}"
            "QProgressBar#validateProgress{background:%s;border:none;border-radius:3px;}"
            "QProgressBar#validateProgress::chunk{background:%s;border-radius:3px;}"
            % (
                _rgba(fg, 18),
                _rgba(fg, 40),
                fg,
                theme.color("text"),
                _rgba(fg, 26),
                fg,
            )
        )

    def selected_account_id(self) -> Optional[str]:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 1)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _request_login(self) -> None:
        self.login_requested.emit()

    def _prompt_cookie_text(self, title: str, hint: str) -> str:
        """弹出多行粘贴框，返回去空白后的文本；取消或空内容返回空串。"""
        text, accepted = QInputDialog.getMultiLineText(self, title, hint, "")
        if not accepted:
            return ""
        text = (text or "").strip()
        if not text:
            show_floating_toast(self, "没有粘贴任何内容", toast_type="warning")
            return ""
        return text

    def _request_cookie_import(self) -> None:
        """导入 Cookie：弹一个多行输入框，拿到文本后交给主窗口校验并保存。"""
        text = self._prompt_cookie_text(
            "导入 Cookie",
            "把浏览器里复制的 Cookie 粘到这里（支持 name=value; name2=value2，"
            "也支持每行一条）：",
        )
        if text:
            self.cookie_import_requested.emit(text)

    def _request_cookie_relogin(self, account_id: str) -> None:
        text = self._prompt_cookie_text(
            "用 Cookie 重登",
            "粘贴这个账号之前导出的 Cookie。程序会先确认它属于同一个账号，"
            "再替换登录态，不会动到别的账号：",
        )
        if text:
            self.cookie_relogin_requested.emit(account_id, text)

    def _request_note_edit(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self.note_requested.emit(account_id)

    def _request_delete(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self.delete_requested.emit(account_id)

    def _handle_cell_double_click(self, row: int, column: int) -> None:
        if column == 8 and row >= 0:
            self.table.selectRow(row)
            self._request_note_edit()

    def _handle_cell_clicked(self, row: int, column: int) -> None:
        """点击状态列：若该账号处于失效/待人工，触发打开验证窗口。"""
        if column != 5 or row < 0:
            return
        item = self.table.item(row, column)
        if item is None:
            return
        account_id = item.data(Qt.ItemDataRole.UserRole)
        if account_id:
            self.table.selectRow(row)
            self.verification_requested.emit(str(account_id))

    def _sync_action_state(self, busy: bool = False) -> None:
        has_selection = self.selected_account_id() is not None
        self.delete_button.setEnabled(has_selection and not busy)

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        style_menu(menu)
        selected = self.table.selectedItems()
        rows = sorted({idx.row() for idx in selected})

        # 单个账号的校验与验证（选中一行才可用）
        act_validate = menu.addAction("校验该账号")
        act_validate.setToolTip("校验所选账号的会话是否有效")
        act_validate.setEnabled(len(rows) == 1)
        menu.addSeparator()

        # 批量操作
        act_validate_all = menu.addAction("校验全部账号")
        act_validate_all.setEnabled(bool(self._accounts))
        act_enable_all = menu.addAction("全部启用")
        act_enable_all.setToolTip("所有账号参与私信轮询与采集")
        act_enable_all.setEnabled(bool(self._accounts))
        act_disable_all = menu.addAction("全部停用")
        act_disable_all.setToolTip("暂停所有账号，不参与私信轮询与采集")
        act_disable_all.setEnabled(bool(self._accounts))
        menu.addSeparator()

        # 单账号 Cookie 操作（选中一行才可用）
        act_relogin = menu.addAction("用 Cookie 重登该账号")
        act_relogin.setToolTip("掉登录了不用扫码：粘贴之前导出的 Cookie 即可找回")
        act_relogin.setEnabled(len(rows) == 1)
        act_copy_essential = menu.addAction("复制关键 Cookie（推荐）")
        act_copy_essential.setToolTip("只复制 sessionid / sid_guard 等 6 项，够用且不易被截断")
        act_copy_essential.setEnabled(len(rows) == 1)
        act_copy_cookie = menu.addAction("复制全部 Cookie")
        act_copy_cookie.setEnabled(len(rows) == 1)
        act_reset_env = menu.addAction("重置该账号浏览器环境")
        act_reset_env.setToolTip(
            "删掉这个账号的浏览器环境目录（缓存、指纹种子），下次运行重新建档；登录态不受影响"
        )
        act_reset_env.setEnabled(len(rows) == 1)
        menu.addSeparator()

        # 刷新与删除
        act_refresh = menu.addAction("刷新列表")
        act_wechat = menu.addAction("编辑微信号")
        act_wechat.setToolTip("给账号绑定微信号；发私信时话术里可用 {微信号} 占位符跟随发送")
        act_wechat.setEnabled(len(rows) == 1)
        act_delete = menu.addAction("删除所选账号" if rows else "删除所选账号（未选中）")
        act_delete.setEnabled(bool(rows))
        act_delete_all = menu.addAction("删除全部账号")
        act_delete_all.setEnabled(bool(self._accounts))

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_validate and len(rows) == 1:
            account_id = self.table.item(rows[0], 1).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self.validate_requested.emit(str(account_id))
        elif chosen == act_validate_all:
            self.validate_all_requested.emit()
        elif chosen == act_enable_all:
            self.enable_all_requested.emit(True)
        elif chosen == act_disable_all:
            self.enable_all_requested.emit(False)
        elif chosen == act_relogin and len(rows) == 1:
            account_id = self.table.item(rows[0], 1).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self._request_cookie_relogin(str(account_id))
        elif chosen == act_reset_env and len(rows) == 1:
            account_id = self.table.item(rows[0], 1).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self.reset_env_requested.emit(str(account_id))
        elif chosen in (act_copy_essential, act_copy_cookie) and len(rows) == 1:
            account_id = self.table.item(rows[0], 1).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self.cookie_copy_requested.emit(
                    str(account_id),
                    "essential" if chosen == act_copy_essential else "all",
                )
        elif chosen == act_wechat and len(rows) == 1:
            account_id = self.table.item(rows[0], 1).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self.wechat_requested.emit(str(account_id))
        elif chosen == act_delete and rows:
            names = [self.table.item(r, 1).text() for r in rows]
            if show_confirm_dialog(
                self,
                "删除所选账号",
                "确定删除 {} 个账号？\n{}".format(len(rows), "\n".join(names[:5])),
                confirm_text="删除",
                cancel_text="取消",
                danger=True,
            ):
                # 批量已确认：走独立信号，避免再触发单账号 delete_account 的二次确认
                account_ids = [
                    str(self.table.item(r, 1).data(Qt.ItemDataRole.UserRole))
                    for r in rows
                    if self.table.item(r, 1).data(Qt.ItemDataRole.UserRole)
                ]
                if account_ids:
                    self.delete_selected_confirmed.emit(account_ids)
        elif chosen == act_delete_all:
            if show_confirm_dialog(
                self,
                "删除全部账号",
                "确定删除全部 {} 个账号？此操作不可恢复！".format(len(self._accounts)),
                confirm_text="全部删除",
                cancel_text="取消",
                danger=True,
            ):
                self.delete_all_requested.emit()
        elif chosen == act_refresh:
            self.refresh_requested.emit()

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

