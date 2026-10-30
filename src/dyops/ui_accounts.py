from __future__ import annotations

import json
import urllib.request
from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import Qt, Signal, QThread
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMenu, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .models import (
    AccountRecord,
)
from . import window_layout
from .ui_common import (
    STATUS_COLORS,
    STATUS_LABELS,
    ConfirmDialog,
    show_floating_toast,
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
    delete_requested = Signal(str)
    delete_all_requested = Signal()
    enabled_changed = Signal(str, bool)
    enable_all_requested = Signal(bool)
    refresh_requested = Signal()
    stop_requested = Signal()

    def __init__(self, edge_path: str, parent=None) -> None:
        super().__init__(parent)
        self._accounts: List[AccountRecord] = []
        self._proxy_options: List[str] = []
        # Guard so repopulating the table does not look like an operator toggle.
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(14)

        heading = QLabel("账号管理")
        heading.setObjectName("pageTitle")
        root.addWidget(heading)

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
        self.cookie_button = QPushButton("导入 Cookie")
        self.cookie_button.setToolTip("粘贴浏览器里复制出来的 Cookie，免扫码登录")
        self.cookie_button.clicked.connect(self._request_cookie_import)
        self.validate_button = QPushButton("校验选中")
        self.validate_button.clicked.connect(self._request_validation)
        self.validate_all_button = QPushButton("校验全部")
        self.validate_all_button.clicked.connect(self.validate_all_requested)
        self.verify_button = QPushButton("验证窗口")
        self.verify_button.setToolTip("用可见浏览器窗口处理验证码")
        self.verify_button.clicked.connect(self._request_verification)
        self.delete_button = QPushButton("删除账号")
        self.delete_button.clicked.connect(self._request_delete)
        self.enable_all_button = QPushButton("全部启用")
        self.enable_all_button.setToolTip("所有账号参与私信轮询与采集")
        self.enable_all_button.clicked.connect(lambda: self.enable_all_requested.emit(True))
        self.disable_all_button = QPushButton("全部停用")
        self.disable_all_button.setToolTip("暂停所有账号，不参与私信轮询与采集")
        self.disable_all_button.clicked.connect(lambda: self.enable_all_requested.emit(False))
        self.stop_button = QPushButton("停止当前操作")
        self.stop_button.clicked.connect(self.stop_requested)
        self.stop_button.setVisible(False)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setToolTip("刷新账号列表")
        self.refresh_button.setAccessibleName("刷新账号列表")
        self.refresh_button.clicked.connect(self._request_refresh)
        self.check_ip_button = QPushButton("检测出口IP")
        self.check_ip_button.setObjectName("secondaryButton")
        self.check_ip_button.setToolTip("查询当前网络出口 IP 及归属地")
        self.check_ip_button.clicked.connect(self._check_exit_ip)
        self.find_window_button = QPushButton("找回窗口")
        self.find_window_button.setObjectName("secondaryButton")
        self.find_window_button.setToolTip(
            "登录/验证窗口跑到屏幕外或被最小化时，把它搬回屏幕并置前"
        )
        self.find_window_button.setAccessibleName("找回验证窗口")
        self.find_window_button.clicked.connect(self._bring_windows_back)

        # 宽度按文字实际需要来，不再手写死数字：固定宽度一旦小于文字宽度，
        # 布局又放不下时 Qt 会让按钮互相压盖，表现为「导入 Cook」「打开验证窗」这种截断。
        for button in (
            self.login_button,
            self.cookie_button,
            self.validate_button,
            self.validate_all_button,
            self.verify_button,
            self.delete_button,
            self.enable_all_button,
            self.disable_all_button,
            self.stop_button,
            self.check_ip_button,
            self.find_window_button,
            self.refresh_button,
        ):
            button.setFixedSize(button.sizeHint().width() + 12, 34)

        # 分两行：一行放不下时按钮会重叠，宁可占一行高度也不能压盖。
        for button in (
            self.login_button,
            self.cookie_button,
            self.validate_button,
            self.validate_all_button,
            self.verify_button,
            self.delete_button,
        ):
            action_row.addWidget(button)
        action_row.addStretch(1)

        action_row2 = QHBoxLayout()
        action_row2.setSpacing(8)
        for button in (
            self.enable_all_button,
            self.disable_all_button,
            self.stop_button,
            self.check_ip_button,
            self.find_window_button,
            self.refresh_button,
        ):
            action_row2.addWidget(button)
        # 不加 addStretch：按钮从左往右紧凑排，窗口再窄也不会把「找回窗口」推到
        # 最右边被挤出可视区（之前加 stretch 后用户反馈「找回窗口按钮没有」）。
        toolbar_layout.addLayout(action_row)
        toolbar_layout.addLayout(action_row2)

        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        self.operation_status = QLabel("空闲")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        edge_label = QLabel("浏览器内核：{}".format(edge_path))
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
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["账号名称", "UID", "SecUID", "账号类型", "会话状态", "最后校验", "代理", "出口 IP", "备注", "启用"]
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
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(0, 120)
        header.resizeSection(1, 90)
        header.resizeSection(2, 110)
        self.table.itemSelectionChanged.connect(self._sync_action_state)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellDoubleClicked.connect(self._handle_cell_double_click)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        panel_layout.addWidget(self.table)
        root.addWidget(panel, 1)
        self._sync_action_state()

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        selected_id = self.selected_account_id()
        self._accounts = accounts
        self._loading = True
        try:
            self._fill_rows(accounts, selected_id)
        finally:
            self._loading = False
        self._sync_action_state()

    def _fill_rows(self, accounts: List[AccountRecord], selected_id: Optional[str]) -> None:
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
            proxy_combo.blockSignals(False)
            proxy_combo.currentIndexChanged.connect(
                lambda _i=False, aid=account.id, name=full_name, c=proxy_combo:
                    self._on_proxy_changed(aid, name, c)
            )
            self.table.setCellWidget(row, 6, proxy_combo)
            ip_item = QTableWidgetItem("—")
            ip_item.setToolTip("实际出口 IP（待接入）")
            self.table.setItem(row, 7, ip_item)
            self.table.setItem(row, 8, note_item)
            # 列9：启用开关（默认启用）。停用的账号不参与私信轮询与采集。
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
                muted = QColor("#94a3b8")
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

    def set_proxy_options(self, options: List[str]) -> None:
        self._proxy_options = list(options)
        for row in range(self.table.rowCount()):
            combo = self.table.cellWidget(row, 6)
            if isinstance(combo, QComboBox):
                current = combo.currentData()
                combo.blockSignals(True)
                combo.clear()
                combo.addItem("跟随全局", "")
                combo.addItem("不使用代理", "direct")
                for addr in self._proxy_options:
                    combo.addItem(addr, addr)
                idx = combo.findData(current)
                combo.setCurrentIndex(max(0, idx))
                combo.blockSignals(False)

    def _on_proxy_changed(self, account_id: str, name: str, combo: QComboBox) -> None:
        choice = combo.currentText()
        show_floating_toast(
            self,
            "账号「{}」代理已设为：{}".format(name, choice),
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
        """把跑出屏幕/被最小化的登录、验证窗口搬回主屏并置前。

        为什么手动：登录窗口是独立进程，Playwright 对象绑定在工作线程，GUI 线程
        碰不了；这里直接走系统窗口接口，任何时刻都能救回来。
        """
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

    def _check_exit_ip(self) -> None:
        self.check_ip_button.setEnabled(False)
        self.check_ip_button.setText("查询中…")
        self._ip_thread = _IpCheckThread()
        self._ip_thread.done.connect(self._on_ip_checked)
        self._ip_thread.start()

    def _on_ip_checked(self, ip: str, region: str) -> None:
        self.check_ip_button.setEnabled(True)
        self.check_ip_button.setText("检测出口IP")
        text = "{}（{}）".format(ip, region) if region else ip
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 7)
            if item:
                item.setText(text)
                item.setToolTip("当前出口 IP：{}".format(text))
        show_floating_toast(self, "出口 IP：{}".format(text), "success")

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

    def _request_refresh(self) -> None:
        """刷新并给可见反馈（原来点完没有任何提示）。"""
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新账号列表", "success")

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
        if column == 8 and row >= 0:
            self.table.selectRow(row)
            self._request_note_edit()

    def _sync_action_state(self, busy: bool = False) -> None:
        has_selection = self.selected_account_id() is not None
        self.validate_button.setEnabled(has_selection and not busy)
        self.verify_button.setEnabled(has_selection and not busy)
        self.delete_button.setEnabled(has_selection and not busy)
        self.validate_all_button.setEnabled(bool(self._accounts) and not busy)
        self.enable_all_button.setEnabled(bool(self._accounts) and not busy)
        self.disable_all_button.setEnabled(bool(self._accounts) and not busy)

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        selected = self.table.selectedItems()
        rows = sorted({idx.row() for idx in selected})
        act_delete = menu.addAction("删除所选账号" if rows else "删除所选账号（未选中）")
        act_delete.setEnabled(bool(rows))
        act_delete_all = menu.addAction("删除全部账号")
        act_delete_all.setEnabled(bool(self._accounts))
        menu.addSeparator()
        act_relogin = menu.addAction("用 Cookie 重登该账号")
        act_relogin.setToolTip("掉登录了不用扫码：粘贴之前导出的 Cookie 即可找回")
        act_relogin.setEnabled(len(rows) == 1)
        act_copy_essential = menu.addAction("复制关键 Cookie（推荐）")
        act_copy_essential.setToolTip("只复制 sessionid / sid_guard 等 6 项，够用且不易被截断")
        act_copy_essential.setEnabled(len(rows) == 1)
        act_copy_cookie = menu.addAction("复制全部 Cookie")
        act_copy_cookie.setEnabled(len(rows) == 1)
        menu.addSeparator()
        act_refresh = menu.addAction("刷新列表")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_relogin and len(rows) == 1:
            account_id = self.table.item(rows[0], 0).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self._request_cookie_relogin(str(account_id))
        elif chosen in (act_copy_essential, act_copy_cookie) and len(rows) == 1:
            account_id = self.table.item(rows[0], 0).data(Qt.ItemDataRole.UserRole)
            if account_id:
                self.cookie_copy_requested.emit(
                    str(account_id),
                    "essential" if chosen == act_copy_essential else "all",
                )
        elif chosen == act_delete and rows:
            names = [self.table.item(r, 0).text() for r in rows]
            confirm = ConfirmDialog(
                self, title="删除所选账号",
                message="确定删除 {} 个账号？\n{}".format(len(rows), "\n".join(names[:5])),
                buttons=[("删除", "destructive"), ("取消", "cancel")],
                danger=True,
            )
            confirm.exec()
            if confirm.result_role() == "destructive":
                for r in rows:
                    aid = self.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                    if aid:
                        self.delete_requested.emit(aid)
        elif chosen == act_delete_all:
            confirm = ConfirmDialog(
                self, title="删除全部账号",
                message="确定删除全部 {} 个账号？此操作不可恢复！".format(len(self._accounts)),
                buttons=[("全部删除", "destructive"), ("取消", "cancel")],
                danger=True,
            )
            confirm.exec()
            if confirm.result_role() == "destructive":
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


class _IpCheckThread(QThread):
    done = Signal(str, str)

    def run(self) -> None:
        try:
            req = urllib.request.Request(
                "http://ip-api.com/json/?lang=zh-CN&fields=query,country,regionName,city",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ip = data.get("query", "")
            region = " ".join(
                p for p in [data.get("regionName", ""), data.get("city", "")] if p
            )
            self.done.emit(ip, region)
        except Exception as e:
            self.done.emit("查询失败", str(e))
