from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from . import theme


class OverviewPage(QWidget):
    """概览页。

    内容已整体清空，只保留页面壳（导航项 + 主题背景），方便后续自行往里加模块。
    新增模块时直接往 ``self.body`` 里塞控件即可，不用动主窗口。
    """

    def __init__(self, database=None, parent=None):
        super().__init__(parent)
        # 预留：后续加统计时用它查库，现在没有模块会用到。
        self._db = database
        self._apply_theme()

        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(28, 24, 28, 24)
        self.body.setSpacing(16)
        self.body.addStretch(1)

    def _apply_theme(self) -> None:
        self.setStyleSheet("background:%s;" % theme.color("bg"))

    def refresh_theme(self) -> None:
        self._apply_theme()

    def set_database(self, db) -> None:
        self._db = db
