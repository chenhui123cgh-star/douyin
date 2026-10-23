from __future__ import annotations

from typing import List

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .models import (
    AccountRecord,
    SessionStatus,
)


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


