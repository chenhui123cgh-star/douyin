"""消息聚合页：左侧账号，右侧嵌入的真实抖音私信页。

阶段 1 只做「一个账号一个窗口 + 切换」，未读汇总/Webhook 在后续阶段接。
嵌入窗口由 chat_embed.ChatEmbed 负责（Win32 SetParent，复用该账号已有 profile）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from . import theme as _theme
from .chat_embed import ChatEmbed
from .models import AccountRecord, SessionStatus
from .ui_common import show_floating_toast

_STATUS_TEXT = {
    SessionStatus.VALID.value: "可用",
    SessionStatus.EXPIRED.value: "未登录",
    SessionStatus.NEEDS_HUMAN.value: "待人工",
    SessionStatus.UNKNOWN.value: "未知",
    SessionStatus.ERROR.value: "异常",
}


class MessageCenterPage(QWidget):
    """消息聚合：选账号 -> 右侧打开该账号的真实抖音私信页。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._database = None
        self._executable: Optional[Path] = None
        self._profile_root: Optional[Path] = None
        self._accounts: List[AccountRecord] = []
        self._embeds: Dict[str, ChatEmbed] = {}
        self._current_id = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("消息聚合")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        subtitle = QLabel("右侧是该账号的真实抖音私信页，可直接回复")
        subtitle.setObjectName("pageSubtitle")
        head.addWidget(subtitle)
        head.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        root.addLayout(head)

        top_card = QFrame()
        top_card.setObjectName("card")
        top_row = QHBoxLayout(top_card)
        top_row.setContentsMargins(16, 12, 16, 12)
        top_row.setSpacing(10)

        label = QLabel("账号")
        label.setObjectName("fieldLabel")
        top_row.addWidget(label)
        self.account_combo = QComboBox()
        self.account_combo.setMinimumWidth(240)
        self.account_combo.currentIndexChanged.connect(self._on_combo_changed)
        top_row.addWidget(self.account_combo)

        self.status_label = QLabel("请选择账号")
        self.status_label.setObjectName("mutedLabel")
        top_row.addWidget(self.status_label)
        top_row.addStretch(1)

        self.reload_button = QPushButton("重新加载")
        self.reload_button.setObjectName("secondaryButton")
        self.reload_button.setToolTip("关掉该账号的消息窗口并重新打开（登录态不变）")
        self.reload_button.clicked.connect(self._reload_current)
        top_row.addWidget(self.reload_button)

        self.close_button = QPushButton("关闭消息窗口")
        self.close_button.setObjectName("secondaryButton")
        self.close_button.setToolTip("关闭后释放该账号的浏览器进程与内存")
        self.close_button.clicked.connect(self._close_current)
        top_row.addWidget(self.close_button)
        root.addWidget(top_card)

        body = QHBoxLayout()
        body.setSpacing(12)

        left_card = QFrame()
        left_card.setObjectName("card")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)
        left_title = QLabel("账号列表")
        left_title.setObjectName("panelTitle")
        left_layout.addWidget(left_title)
        self.account_list = QListWidget()
        self.account_list.setObjectName("mcNav")
        self.account_list.setFrameShape(QFrame.Shape.NoFrame)
        # QListWidget 的 viewport 默认会用调色板底色（深色主题下是刺眼的白），
        # 这里强制透明，才跟卡片背景融在一起。
        self.account_list.viewport().setAutoFillBackground(False)
        self.account_list.setStyleSheet(
            "QListWidget{background:transparent;border:none;}"
            "QListWidget::item{padding:6px 8px;border-radius:8px;}"
        )
        self.account_list.setFixedWidth(212)
        self.account_list.currentRowChanged.connect(self._on_row_changed)
        left_layout.addWidget(self.account_list, 1)
        self.account_hint = QLabel("")
        self.account_hint.setObjectName("cardNote")
        self.account_hint.setWordWrap(True)
        left_layout.addWidget(self.account_hint)
        body.addWidget(left_card, 0)

        right_card = QFrame()
        right_card.setObjectName("card")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self.host = QWidget()
        self.host.setObjectName("mcHost")
        self.host.setMinimumSize(420, 320)
        self.host.installEventFilter(self)
        right_layout.addWidget(self.host, 1)
        self.host_hint = QLabel("选择左侧账号后，这里会打开该账号的真实抖音私信页")
        self.host_hint.setObjectName("cardNote")
        self.host_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.host_hint.setParent(self.host)
        body.addWidget(right_card, 1)
        root.addLayout(body, 1)

        # 嵌入后连续几帧纠正位置：kiosk 窗口初始化完成后会自己再摆一次，
        # 只在 attach 时摆一次会被它覆盖，顶部那条 Chrome 提示条就裁不掉。
        self._settle_frames = 0
        self._settle_timer = QTimer(self)
        self._settle_timer.setInterval(200)
        self._settle_timer.timeout.connect(self._settle_tick)

        bottom = QHBoxLayout()
        self.footer_label = QLabel("未启动")
        self.footer_label.setObjectName("cardNote")
        bottom.addWidget(self.footer_label)
        bottom.addStretch(1)
        root.addLayout(bottom)

    # ------------------------------------------------------------------ 数据
    def set_database(self, database) -> None:  # noqa: ANN001 - 与其它页面一致
        self._database = database
        # 与 browser._persistent_profile_dir 完全一致：<数据库目录>/profiles/<账号id>
        # 用错目录会导致嵌入的页面没有登录态（会弹扫码），这是实测踩到的坑。
        try:
            self._profile_root = Path(database.path).parent / "profiles"
        except Exception:  # noqa: BLE001
            self._profile_root = None
        self.refresh_accounts()

    def set_browser_executable(self, executable: Optional[Path]) -> None:
        self._executable = Path(executable) if executable else None

    def refresh_accounts(self) -> None:
        if self._database is None:
            return
        try:
            self._accounts = list(self._database.list_accounts())
        except Exception:  # noqa: BLE001 - 读不到账号不能把界面搞崩
            self._accounts = []
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        self.account_list.clear()
        enabled = 0
        for account in self._accounts:
            if not account.enabled:
                continue
            enabled += 1
            status = _STATUS_TEXT.get(str(account.session_status), "未知")
            name = account.display_name or account.nickname or account.id[:8]
            self.account_combo.addItem("{}（{}）".format(name, status), account.id)
            item = QListWidgetItem("{}　{}".format(name, status))
            item.setData(Qt.ItemDataRole.UserRole, account.id)
            if str(account.session_status) != SessionStatus.VALID.value:
                # 非可用账号用弱化色，一眼区分（取主题色，深浅主题都合适）
                item.setForeground(QColor(_theme.color("muted")))
            self.account_list.addItem(item)
        self.account_combo.blockSignals(False)
        self.account_hint.setText(
            "共 {} 个可用账号（未登录/停用的不显示）".format(enabled)
            if enabled else "还没有可用账号，请先去账号管理登录"
        )
        if enabled:
            # 只选中，不打开窗口：主窗口构造时也会调 refresh_accounts，
            # 那时候就拉起 Chromium 会在启动瞬间多开一个浏览器进程。
            # 真正的打开动作放在 showEvent（用户点进本页）里。
            self.account_combo.blockSignals(True)
            self.account_combo.setCurrentIndex(0)
            self.account_list.blockSignals(True)
            self.account_list.setCurrentRow(0)
            self.account_list.blockSignals(False)
            self.account_combo.blockSignals(False)
            self.status_label.setText("进入本页后自动打开所选账号的消息窗口")
        else:
            self.status_label.setText("没有可用账号")

    def shutdown(self) -> None:
        """退出程序前释放所有嵌入窗口（不留孤儿进程）。"""
        for embed in list(self._embeds.values()):
            embed.close()
        self._embeds.clear()
        self._current_id = ""

    # ------------------------------------------------------------------ 交互
    def _on_combo_changed(self, index: int) -> None:
        account_id = str(self.account_combo.itemData(index) or "")
        if not account_id or account_id == self._current_id:
            return
        self._show_account(account_id)
        row = self._row_of(account_id)
        if row >= 0:
            self.account_list.blockSignals(True)
            self.account_list.setCurrentRow(row)
            self.account_list.blockSignals(False)

    def _on_row_changed(self, row: int) -> None:
        if row < 0:
            return
        item = self.account_list.item(row)
        account_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if not account_id or account_id == self._current_id:
            return
        index = self.account_combo.findData(account_id)
        if index >= 0:
            self.account_combo.blockSignals(True)
            self.account_combo.setCurrentIndex(index)
            self.account_combo.blockSignals(False)
        self._show_account(account_id)

    def _row_of(self, account_id: str) -> int:
        for row in range(self.account_list.count()):
            item = self.account_list.item(row)
            if item and str(item.data(Qt.ItemDataRole.UserRole) or "") == account_id:
                return row
        return -1

    def _show_account(self, account_id: str) -> None:
        """切换账号：旧窗口摘下来挪出屏幕（不销毁），再嵌入新账号的窗口。"""
        if self._current_id and self._current_id in self._embeds:
            self._embeds[self._current_id].detach()
        self._current_id = account_id
        embed = self._embeds.get(account_id)
        if embed is None:
            embed = self._create_embed(account_id)
            if embed is None:
                return
            self._embeds[account_id] = embed
        self._attach(embed, account_id)

    def _create_embed(self, account_id: str) -> Optional[ChatEmbed]:
        if not self._executable:
            self._set_status("未找到浏览器内核，无法打开消息窗口")
            return None
        if self._profile_root is None:
            self._set_status("找不到账号 profile 目录，无法打开消息窗口")
            return None
        embed = ChatEmbed(
            self._executable,
            self._profile_root / account_id,
            logger=self._set_status,
        )
        self._set_status("正在打开该账号的消息窗口…")
        if not embed.start():
            message = embed.error or "消息窗口打开失败"
            self._set_status(message)
            show_floating_toast(self, message, "warning")
            embed.close()
            return None
        return embed

    def _attach(self, embed: ChatEmbed, account_id: str) -> None:
        size = self.host.size()
        if not embed.attach(int(self.host.winId()), size.width(), size.height()):
            message = embed.error or "嵌入失败"
            self._set_status(message)
            show_floating_toast(self, message, "warning")
            if embed.hwnd:
                # 降级：嵌不进容器就保留独立窗口，功能不丢
                self.host_hint.setText("嵌入失败，已保留独立窗口（可正常使用）")
                self.host_hint.show()
            return
        self.host_hint.hide()
        name = self._name_of(account_id)
        self._set_status("已打开：{}".format(name))
        self._update_footer()
        self._settle_frames = 12
        self._settle_timer.start()

    def _reload_current(self) -> None:
        if not self._current_id:
            return
        embed = self._embeds.pop(self._current_id, None)
        if embed is not None:
            embed.close()
        account_id = self._current_id
        self._current_id = ""
        self._show_account(account_id)

    def _close_current(self) -> None:
        if not self._current_id:
            return
        embed = self._embeds.pop(self._current_id, None)
        if embed is not None:
            embed.close()
        self._current_id = ""
        self.host_hint.setText("消息窗口已关闭（再次选择账号可重新打开，登录态不变）")
        self.host_hint.show()
        self._set_status("已关闭")
        self._update_footer()

    # ------------------------------------------------------------------ 布局跟随
    def eventFilter(self, obj, event):  # noqa: ANN001, N802 - Qt 事件
        if obj is self.host and event.type() in (event.Type.Resize, event.Type.Show):
            self._fit_host()
        return super().eventFilter(obj, event)

    def _settle_tick(self) -> None:
        self._settle_frames -= 1
        self._fit_host()
        if self._settle_frames <= 0:
            self._settle_timer.stop()

    def _fit_host(self) -> None:
        self.host_hint.setGeometry(0, 0, self.host.width(), self.host.height())
        embed = self._embeds.get(self._current_id) if self._current_id else None
        if embed is not None and embed.hwnd:
            embed.resize(self.host.width(), self.host.height())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        # 首次切到本页才真正拉起消息窗口；已经打开过就只做一次尺寸校正
        if not self._current_id:
            account_id = str(self.account_combo.currentData() or "")
            if account_id:
                self._show_account(account_id)
        else:
            self._fit_host()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt
        # 离开本页不销毁窗口（切回来秒显示、不重登），只把它移到屏外
        super().hideEvent(event)
        if self._current_id and self._current_id in self._embeds:
            self._embeds[self._current_id].detach()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt
        super().resizeEvent(event)
        self._fit_host()

    # ------------------------------------------------------------------ 文案
    def _set_status(self, message: str) -> None:
        self.status_label.setText(str(message or ""))
        self._update_footer()

    def _update_footer(self) -> None:
        opened = sum(1 for embed in self._embeds.values() if embed.is_running())
        self.footer_label.setText(
            "已打开 {} 个消息窗口 · 切换账号时窗口会保留，不会重复登录".format(opened)
        )

    def _name_of(self, account_id: str) -> str:
        for account in self._accounts:
            if account.id == account_id:
                return account.display_name or account.nickname or account_id[:8]
        return account_id[:8]
