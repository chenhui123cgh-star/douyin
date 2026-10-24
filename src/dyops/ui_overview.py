from __future__ import annotations

from typing import List

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .models import (
    AccountRecord,
    SessionStatus,
)


class OverviewPage(QWidget):
    open_accounts = Signal()
    open_video = Signal()
    open_comments = Signal()
    open_private_message = Signal()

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

        stat_row = QHBoxLayout()
        stat_row.setSpacing(12)
        self.account_count = self._build_stat_card(stat_row, "账号总数", "0", "neutral")
        self.valid_count = self._build_stat_card(stat_row, "有效会话", "0", "success")
        self.human_count = self._build_stat_card(stat_row, "等待验证", "0", "warning")
        root.addLayout(stat_row)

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

        entry_row = QHBoxLayout()
        entry_row.setSpacing(12)
        entry_specs = (
            ("前往账号管理", self.open_accounts),
            ("视频采集", self.open_video),
            ("评论采集", self.open_comments),
            ("私信任务", self.open_private_message),
        )
        for text, signal in entry_specs:
            button = QPushButton(text)
            button.setObjectName("quickEntry")
            button.clicked.connect(signal)
            entry_row.addWidget(button, 1)
        root.addLayout(entry_row)

    @staticmethod
    def _build_stat_card(
        row: QHBoxLayout, label: str, value: str, tone: str
    ) -> QLabel:
        card = QFrame()
        card.setObjectName("statCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(4)
        value_label = QLabel(value)
        value_label.setObjectName("statValue")
        value_label.setProperty("statTone", tone)
        name_label = QLabel(label)
        name_label.setObjectName("statLabel")
        card_layout.addWidget(value_label)
        card_layout.addWidget(name_label)
        card_layout.addStretch(1)
        row.addWidget(card, 1)
        return value_label

    def update_counts(self, accounts: List[AccountRecord]) -> None:
        valid = sum(1 for account in accounts if account.session_status == SessionStatus.VALID.value)
        human = sum(
            1 for account in accounts if account.session_status == SessionStatus.NEEDS_HUMAN.value
        )
        self.account_count.setText(str(len(accounts)))
        self.valid_count.setText(str(valid))
        self.human_count.setText(str(human))
