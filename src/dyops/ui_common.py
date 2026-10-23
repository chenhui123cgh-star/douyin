from __future__ import annotations

from datetime import datetime
import re
from html import escape
from typing import Dict

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QStyle, QStyleOptionButton, QTextBrowser, QVBoxLayout, QWidget

from .models import (
    SessionStatus,
)


STATUS_LABELS: Dict[str, str] = {
    SessionStatus.UNKNOWN.value: "未校验",
    SessionStatus.VALID.value: "有效",
    SessionStatus.EXPIRED.value: "已失效",
    SessionStatus.NEEDS_HUMAN.value: "等待人工验证",
    SessionStatus.ERROR.value: "校验失败",
}

STATUS_COLORS: Dict[str, QColor] = {
    SessionStatus.UNKNOWN.value: QColor("#6c7782"),
    SessionStatus.VALID.value: QColor("#237a4b"),
    SessionStatus.EXPIRED.value: QColor("#b03b37"),
    SessionStatus.NEEDS_HUMAN.value: QColor("#9a6500"),
    SessionStatus.ERROR.value: QColor("#b03b37"),
}

NAVIGATION_ICONS = {
    "概览": '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
    "账号管理": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "视频采集": '<path d="m16 13 5 3V8l-5 3"/><rect width="13" height="12" x="3" y="6" rx="2"/>',
    "评论采集": '<path d="M21 15a4 4 0 0 1-4 4H8l-5 3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4z"/><path d="M8 9h8"/><path d="M8 13h6"/>',
    "用户筛选": '<path d="M3 6h18"/><path d="M7 12h10"/><path d="M10 18h4"/>',
    "私信任务": '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
    "私信内容": '<path d="M4 4h16v12H5.5L4 17.5Z"/><path d="M8 8h8M8 12h5"/>',
    "任务中心": '<path d="m3 7 2 2 4-4"/><path d="M13 6h8"/><path d="m3 17 2 2 4-4"/><path d="M13 18h8"/><path d="M13 12h8"/>',
    "数据结果": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.7 4 3 9 3s9-1.3 9-3V5"/><path d="M3 12c0 1.7 4 3 9 3s9-1.3 9-3"/>',
    "系统设置": '<path d="M4 21v-7"/><path d="M4 10V3"/><path d="M12 21v-9"/><path d="M12 8V3"/><path d="M20 21v-5"/><path d="M20 12V3"/><path d="M1 14h6"/><path d="M9 8h6"/><path d="M17 16h6"/>',
}


def navigation_icon(svg_body: str) -> QIcon:
    icon = QIcon()
    for state, color in (
        (QIcon.State.Off, "#9aa6b2"),
        (QIcon.State.On, "#f5f8fa"),
    ):
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.GlobalColor.transparent)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
            'viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round">{}</svg>'
        ).format(color, svg_body)
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, pixmap.rect())
        painter.end()
        icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
    return icon


def show_floating_toast(parent: QWidget, message: str) -> None:
    toast = QLabel(message, parent)
    toast.setObjectName("collectionToast")
    toast.setStyleSheet(
        "QLabel#collectionToast { background: #26333b; color: #f5f8fa; "
        "border: 1px solid #52616b; border-radius: 5px; padding: 9px 14px; }"
    )
    toast.adjustSize()
    toast.move(max(12, (parent.width() - toast.width()) // 2), 14)
    toast.raise_()
    toast.show()
    QTimer.singleShot(2600, toast.deleteLater)


class PlaceholderPage(QWidget):
    def __init__(self, title: str, description: str, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.addStretch(1)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        description_label = QLabel(description)
        description_label.setObjectName("mutedLabel")
        description_label.setWordWrap(True)
        description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)
        layout.addSpacing(8)
        layout.addWidget(description_label)
        layout.addStretch(1)


class _TickCheckBox(QCheckBox):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        option.initFrom(self)
        rect = self.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator, option, self
        ).adjusted(1, 1, -1, -1)
        tick = QPainterPath()
        tick.moveTo(rect.left() + 3, rect.center().y())
        tick.lineTo(rect.left() + 6, rect.center().y() + 3)
        tick.lineTo(rect.right() - 3, rect.center().y() - 3)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(
            QColor("#ffffff"), 1.8,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        ))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(tick)
        painter.end()



class CollectionLogPanel(QFrame):
    def __init__(self, parent=None, draggable: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("collectionLogPanel")
        self.setMinimumWidth(360)
        self.setFixedHeight(220)
        self._draggable = draggable
        self._count = 0
        self._drag_offset = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(7)
        self.header = QWidget()
        self.header.setObjectName("collectionLogHeader")
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = QLabel("采集日志")
        self.title_label.setObjectName("collectionLogTitle")
        self.count_label = QLabel("| 0")
        self.count_label.setObjectName("collectionLogCount")
        self.auto_scroll = QCheckBox("自动滚动")
        self.auto_scroll.setChecked(True)
        self.clear_button = QPushButton("清空")
        for button in (self.clear_button,):
            button.setObjectName("collectionLogButton")
            button.setFixedHeight(24)
        header.addWidget(self.title_label)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(self.auto_scroll)
        header.addWidget(self.clear_button)
        layout.addWidget(self.header)
        self.header.installEventFilter(self)
        self.title_label.installEventFilter(self)
        self.count_label.installEventFilter(self)

        self.output = QTextBrowser()
        self.output.setObjectName("collectionLogOutput")
        self.output.setReadOnly(True)
        self.output.setOpenExternalLinks(False)
        self.output.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
        self.output.document().setMaximumBlockCount(5000)
        self.output.installEventFilter(self)
        layout.addWidget(self.output, 1)
        self.output.viewport().installEventFilter(self)
        self.installEventFilter(self)
        self.clear_button.clicked.connect(self.clear)
        # Kept as hidden compatibility controls for older integrations.  The
        # visible log header intentionally has no collapse or close actions.
        self.toggle_button = QPushButton("收起", self)
        self.toggle_button.hide()
        self.close_button = QPushButton("关闭", self)
        self.close_button.hide()
        self.close_button.clicked.connect(self.hide)
        self.hide()

    def append(self, message: str) -> None:
        message = self._sanitize_message(str(message or ""))
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
        lowered = message.lower()
        if any(word in lowered for word in ("失败", "错误", "异常", "error", "failed")):
            color, level = "#d84a4a", "异常"
        elif any(word in message for word in ("验证", "等待")):
            color, level = "#b47a00", "警告"
        else:
            color = "#2f9e62" if self._count % 2 == 0 else "#b47a00"
            level = "进度" if any(word in message for word in ("新增", "完成", "成功", "已收到")) else "信息"
        formatted = escape(message)
        self.output.append(
            '<span style="color:#718792">{}</span> '
            '<span style="color:{}">{}</span> '
            '<span style="color:{}">{}</span>'.format(
                timestamp, color, level, color, formatted
            )
        )
        self._count += 1
        self.count_label.setText("| {}".format(self._count))
        if self.auto_scroll.isChecked():
            self.output.verticalScrollBar().setValue(
                self.output.verticalScrollBar().maximum()
            )

    @staticmethod
    def _sanitize_message(message: str) -> str:
        """Hide internal user identifiers while retaining useful progress details."""
        hidden = "已隐藏"
        message = re.sub(
            r"((?:sec[_ -]?uid|uid)\s*[:：]?\s*)[A-Za-z0-9_.:-]{6,}",
            lambda match: match.group(1) + hidden,
            message,
            flags=re.IGNORECASE,
        )
        message = re.sub(
            r"(用户(?:简介回填)?\s*[:：]?\s*)[A-Za-z0-9_.:-]{8,}",
            lambda match: match.group(1) + hidden,
            message,
        )
        return message

    def clear(self) -> None:
        self.output.clear()
        self._count = 0
        self.count_label.setText("| 0")

    def eventFilter(self, watched, event) -> bool:
        if self._draggable and watched in (
            self, self.header, self.title_label, self.count_label,
            self.output, self.output.viewport(),
        ):
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = self.mapFromGlobal(
                    event.globalPosition().toPoint()
                )
                return True
            if event.type() == QEvent.Type.MouseMove and self._drag_offset is not None:
                parent = self.parentWidget()
                if parent:
                    position = parent.mapFromGlobal(
                        event.globalPosition().toPoint()
                    ) - self._drag_offset
                    position.setX(max(0, min(position.x(), parent.width() - self.width())))
                    position.setY(max(0, min(position.y(), parent.height() - self.height())))
                else:
                    position = self.pos()
                self.move(position)
                return True
            if event.type() == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                return True
        return super().eventFilter(watched, event)


