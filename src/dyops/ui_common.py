from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import time
from html import escape
from typing import Dict

from PySide6.QtCore import QByteArray, QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLayout,
    QLineEdit, QPushButton, QScrollArea, QSizePolicy, QStyle, QStyleOptionButton,
    QStyledItemDelegate, QStyleOptionViewItem, QTextBrowser, QVBoxLayout, QWidget,
)

from . import theme as _theme
from .models import (
    SessionStatus,
)


_STATUS_TONE = {
    SessionStatus.UNKNOWN.value: "muted",
    SessionStatus.VALID.value: "success",
    SessionStatus.EXPIRED.value: "danger",
    SessionStatus.NEEDS_HUMAN.value: "warning",
    SessionStatus.ERROR.value: "danger",
}


def status_color(status: str) -> QColor:
    """按当前主题取会话状态色，供表格/自绘控件在切主题后复用。"""
    return QColor(_theme.color(_STATUS_TONE.get(status, "muted")))


def badge_color(status: str) -> QColor:
    """表格状态胶囊的语义色：成功/失败/待人工/进行中，其余走 muted。"""
    text = str(status or "")
    if text in _STATUS_TONE:
        return status_color(text)
    if any(key in text for key in ("失败", "错误", "异常", "过期", "停用")):
        return QColor(_theme.color("danger"))
    if any(key in text for key in ("待人工", "人工", "未知", "待核实", "风险")):
        return QColor(_theme.color("warning"))
    if any(key in text for key in ("成功", "已发送", "已完成", "有效", "可用", "已登录", "已回复")):
        return QColor(_theme.color("success"))
    if any(key in text for key in ("运行中", "采集中", "进行中", "待发送", "已分配")):
        return QColor(_theme.color("accent"))
    return QColor(_theme.color("muted"))


class StatusBadgeDelegate(QStyledItemDelegate):
    """把「状态」列画成 B 的彩色胶囊，不改动单元格文本与筛选逻辑。"""

    def paint(self, painter, option, index) -> None:  # noqa: N802 (Qt 命名)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        if not text:
            super().paint(painter, opt, index)
            return
        short = text.split("（")[0]
        if "未分配" in text:
            short = "未分配"
        elif "已分配" in text:
            short = "已分配"
        elif "待人工" in text:
            short = "待人工"
        # 只让 Qt 画行底色/选中态，不画默认文字；文字交给后面的自绘胶囊。
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, opt.widget
        )

        font = QFont(opt.font)
        font.setPixelSize(10)
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        pad = 7
        height = 20
        max_width = max(0, opt.rect.width() - 10)
        full_width = metrics.horizontalAdvance(short) + pad * 2
        painter.save()
        painter.setFont(font)
        if full_width > max_width:
            painter.setPen(QColor(_theme.color("muted")))
            baseline = (
                opt.rect.top()
                + (opt.rect.height() + metrics.ascent() - metrics.descent()) // 2
                + 1
            )
            painter.drawText(
                QPoint(opt.rect.left() + 6, baseline),
                metrics.elidedText(short, Qt.TextElideMode.ElideRight, max_width - 4),
            )
            painter.restore()
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = badge_color(text)
        bg = QColor(color)
        bg.setAlpha(30)
        rect = QRect(
            opt.rect.left() + 6,
            opt.rect.top() + (opt.rect.height() - height) // 2,
            full_width,
            height,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(color)
        baseline = (
            rect.top() + (rect.height() + metrics.ascent() - metrics.descent()) // 2 + 1
        )
        painter.drawText(QPoint(rect.left() + pad, baseline), short)
        painter.restore()


class UserCellDelegate(QStyledItemDelegate):
    """把账号/会话用户列画成圆形头像 + 名称，不改单元格文本。

    有真实头像（avatar_provider 按 UserRole 里的账号 ID 返回图片）就画图片，
    取不到才退回「首字圆形头像」。
    """

    def __init__(self, parent=None, avatar_provider=None) -> None:
        super().__init__(parent)
        self._avatar_provider = avatar_provider

    def set_avatar_provider(self, provider) -> None:
        self._avatar_provider = provider
        view = self.parent()
        viewport = getattr(view, "viewport", None)
        if callable(viewport):
            viewport().update()

    def _avatar_image(self, index):
        if self._avatar_provider is None:
            return None
        key = index.data(Qt.ItemDataRole.UserRole)
        if not key:
            return None
        try:
            return self._avatar_provider(str(key))
        except Exception:  # noqa: BLE001 - 取头像失败就走首字
            return None

    def paint(self, painter, option, index) -> None:  # noqa: N802 (Qt 命名)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = str(opt.text or "").strip()
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, opt.widget
        )
        if not text:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(opt.rect)
        size = 20
        left = opt.rect.left() + 8
        top = opt.rect.top() + (opt.rect.height() - size) // 2
        picture = self._avatar_image(index)
        if picture is not None and not picture.isNull():
            circle = QPainterPath()
            circle.addEllipse(left, top, size, size)
            painter.setClipPath(circle)
            painter.drawPixmap(left, top, size, size, picture)
            painter.setClipping(False)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(_theme.color("accent_soft")))
            painter.drawEllipse(QRect(left, top, size, size))
            avatar_font = QFont(opt.font)
            avatar_font.setPixelSize(9)
            avatar_font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(avatar_font)
            painter.setPen(QColor(_theme.color("accent")))
            painter.drawText(
                QRect(left, top, size, size),
                Qt.AlignmentFlag.AlignCenter,
                text[0],
            )

        name_font = QFont(opt.font)
        name_font.setPixelSize(11)
        metrics = QFontMetrics(name_font)
        painter.setFont(name_font)
        painter.setPen(QColor(_theme.color("text")))
        text_left = left + size + 7
        available = opt.rect.right() - text_left - 6
        if available > 0:
            baseline = (
                opt.rect.top()
                + (opt.rect.height() + metrics.ascent() - metrics.descent()) // 2
                + 1
            )
            painter.drawText(
                QPoint(
                    text_left,
                    baseline,
                ),
                metrics.elidedText(text, Qt.TextElideMode.ElideRight, available),
            )
        painter.restore()


class CardGlyph(QWidget):
    """Card-head line icon, 15×15, mirroring the B proposal's icon language."""

    def __init__(self, kind: str = "list", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = str(kind or "list")
        self.setFixedSize(15, 15)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(_theme.color("accent")), 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        kind = self._kind
        if kind == "grid":
            for x in (2.0, 8.0):
                for y in (2.0, 8.0):
                    painter.drawRoundedRect(QRectF(x, y, 5.0, 5.0), 1.2, 1.2)
        elif kind == "chart":
            path = QPainterPath()
            path.moveTo(2.0, 10.5)
            path.lineTo(5.5, 6.5)
            path.lineTo(8.5, 8.5)
            path.lineTo(13.0, 3.5)
            painter.drawPath(path)
            painter.drawLine(2.0, 2.0, 2.0, 12.5)
        elif kind == "user":
            painter.drawEllipse(QRectF(5.2, 2.0, 4.6, 4.6))
            path = QPainterPath()
            path.moveTo(2.6, 13.0)
            path.cubicTo(2.8, 9.2, 12.2, 9.2, 12.4, 13.0)
            painter.drawPath(path)
        elif kind == "box":
            painter.drawRoundedRect(QRectF(2.0, 3.0, 11.0, 9.0), 1.5, 1.5)
            painter.drawLine(2.0, 6.0, 13.0, 6.0)
        elif kind == "play":
            path = QPainterPath()
            path.moveTo(4.5, 2.5)
            path.lineTo(12.0, 7.5)
            path.lineTo(4.5, 12.5)
            path.closeSubpath()
            painter.drawPath(path)
        else:
            for y in (3.5, 7.5, 11.5):
                painter.drawLine(3.0, y, 12.5, y)
            painter.drawEllipse(QRectF(1.0, 2.9, 1.2, 1.2))
            painter.drawEllipse(QRectF(1.0, 6.9, 1.2, 1.2))
            painter.drawEllipse(QRectF(1.0, 10.9, 1.2, 1.2))


def card_head(title: str, note: str = "", kind: str = "list") -> QHBoxLayout:
    """Build the B card head: accent glyph + 13px title + 10.5px muted note."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(7)
    row.addWidget(CardGlyph(kind))
    label = QLabel(title)
    label.setObjectName("panelTitle")
    row.addWidget(label)
    if note:
        note_label = QLabel(note)
        note_label.setObjectName("cardNote")
        row.addWidget(note_label)
    return row


class LivePill(QFrame):
    """B 页头右侧的 live 胶囊：accent-soft 底 + 圆点 + 10.5px accent 文字。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("livePill")
        self.setFixedHeight(24)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 0, 9, 0)
        layout.setSpacing(5)
        self._dot = QLabel("")
        self._dot.setObjectName("livePillDot")
        self._dot.setFixedSize(5, 5)
        layout.addWidget(self._dot)
        self._label = QLabel(text)
        self._label.setObjectName("livePillText")
        layout.addWidget(self._label)

    def set_text(self, text: str) -> None:
        text = str(text)
        # 实况大屏每 150ms 刷一次指标：内容没变就别重排，省得界面一卡一卡
        if text == self._label.text():
            return
        self._label.setText(text)

    def refresh_theme(self) -> None:
        # 颜色由全局 QSS 的 #livePill / #livePillDot / #livePillText 控制，
        # 换肤时 app.setStyleSheet 会统一重绘，不需要在控件上写死颜色。
        self.update()


class PillBadge(QFrame):
    """B 的小徽章：20px 高、6px 圆角、4px 圆点，neutral / info / ok / warn / bad 五种语气。"""

    def __init__(self, text: str = "", tone: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pillBadge")
        self._tone = tone
        self.setFixedHeight(20)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 0, 7, 0)
        layout.setSpacing(4)
        self._dot = QLabel("")
        self._dot.setObjectName("pillBadgeDot")
        self._dot.setFixedSize(4, 4)
        layout.addWidget(self._dot)
        self._label = QLabel(text)
        self._label.setObjectName("pillBadgeText")
        layout.addWidget(self._label)
        self.refresh_theme()

    def set_text(self, text: str) -> None:
        text = str(text)
        # 实况大屏每 150ms 刷一次指标：内容没变就别重排，省得界面一卡一卡
        if text == self._label.text():
            return
        self._label.setText(text)

    def set_tone(self, tone: str) -> None:
        if tone == self._tone:
            return
        self._tone = tone
        self.refresh_theme()

    def refresh_theme(self) -> None:
        if self._tone == "bad":
            fg = _theme.color("danger")
            bg = _rgba(fg, 26)
        elif self._tone == "ok":
            fg = _theme.color("success")
            bg = _rgba(fg, 26)
        elif self._tone == "warn":
            fg = _theme.color("warning")
            bg = _rgba(fg, 26)
        elif self._tone == "info":
            fg = _theme.color("accent")
            bg = _theme.color("accent_soft")
        else:
            fg = _theme.color("muted")
            bg = _theme.color("hover")
        self.setStyleSheet(
            "QFrame#pillBadge{background:%s;border:none;border-radius:6px;}"
            "QLabel#pillBadgeDot{background:%s;border-radius:2px;}"
            "QLabel#pillBadgeText{background:transparent;color:%s;"
            "font-size:10px;font-weight:650;}"
            % (bg, fg, fg)
        )


class TagRow(QWidget):
    """B 的关键词标签行：只读展示已解析出的关键词，最多 4 个，其余折叠为 +N。"""

    MAX_TAGS = 4

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)
        self.setVisible(False)

    def set_tags(self, tags) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        items = [str(tag) for tag in tags if str(tag).strip()]
        for tag in items[: self.MAX_TAGS]:
            display = tag if len(tag) <= 8 else tag[:8] + "…"
            chip = QLabel("# " + display)
            chip.setObjectName("tagChip")
            chip.setMaximumWidth(110)
            chip.setToolTip(tag)
            self._layout.addWidget(chip)
        if len(items) > self.MAX_TAGS:
            more = QLabel("+%d" % (len(items) - self.MAX_TAGS))
            more.setObjectName("tagChip")
            self._layout.addWidget(more)
        self._layout.addStretch(1)
        self.setVisible(bool(items))


def style_menu(menu) -> None:
    """给右键菜单写入当前主题的显式 QSS，避免菜单挂在表格上时继承到表格底色。"""
    menu.setStyleSheet(
        "QMenu{background:%(bg)s;color:%(text)s;border:1px solid %(border)s;"
        "border-radius:10px;padding:6px;}"
        "QMenu::item{min-height:26px;padding:5px 28px 5px 14px;"
        "border-radius:6px;background:transparent;}"
        "QMenu::item:selected{background:%(soft)s;color:%(accent)s;}"
        "QMenu::item:disabled{color:%(muted)s;}"
        "QMenu::separator{height:1px;background:%(divider)s;margin:4px 8px;}"
        % {
            "bg": _theme.color("card"),
            "text": _theme.color("text"),
            "border": _theme.color("card_border"),
            "soft": _theme.color("accent_soft"),
            "accent": _theme.color("accent"),
            "muted": _theme.color("muted"),
            "divider": _theme.color("divider"),
        }
    )


def _rgba(color: str, alpha: int) -> str:
    value = QColor(color)
    return "rgba(%d,%d,%d,%d)" % (value.red(), value.green(), value.blue(), alpha)


STATUS_LABELS: Dict[str, str] = {
    SessionStatus.UNKNOWN.value: "未校验",
    SessionStatus.VALID.value: "有效",
    SessionStatus.EXPIRED.value: "已失效",
    SessionStatus.NEEDS_HUMAN.value: "等待人工验证",
    SessionStatus.ERROR.value: "校验失败",
}

STATUS_COLORS: Dict[str, QColor] = {
    SessionStatus.UNKNOWN.value: status_color(SessionStatus.UNKNOWN.value),
    SessionStatus.VALID.value: status_color(SessionStatus.VALID.value),
    SessionStatus.EXPIRED.value: status_color(SessionStatus.EXPIRED.value),
    SessionStatus.NEEDS_HUMAN.value: status_color(SessionStatus.NEEDS_HUMAN.value),
    SessionStatus.ERROR.value: status_color(SessionStatus.ERROR.value),
}

NAVIGATION_ICONS = {
    "概览": '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
    "实况大屏": '<rect x="2.5" y="4" width="19" height="12.5" rx="2"/><path d="M8 20.5h8"/><path d="M12 16.5v4"/><path d="m8.5 12 2.2-3 2.1 2.2 2.7-3.7"/>',
    "账号管理": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "视频采集": '<path d="m16 13 5 3V8l-5 3"/><rect width="13" height="12" x="3" y="6" rx="2"/>',
    "评论采集": '<path d="M21 15a4 4 0 0 1-4 4H8l-5 3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4z"/><path d="M8 9h8"/><path d="M8 13h6"/>',
    "直播截流": '<rect x="2" y="6" width="14" height="12" rx="2"/><path d="m16 10 6-3v10l-6-3"/><path d="M6 12h.01"/><path d="M10 12h.01"/>',
    "用户筛选": '<path d="M3 6h18"/><path d="M7 12h10"/><path d="M10 18h4"/>',
    "私信任务": '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
    "私信内容": '<path d="M4 4h16v12H5.5L4 17.5Z"/><path d="M8 8h8M8 12h5"/>',
    "自动回复": '<path d="M3 5h18v10H8l-5 4Z"/><path d="M8 9h8"/><path d="M8 12h5"/><path d="m17 17 2 4 2-4"/>',
    "自动养号": '<path d="M12 22V12"/><path d="M12 12C12 7 8 4 4 4c0 4 3 8 8 8Z"/><path d="M12 12c0-4 3-7 8-7 0 4-3 7-8 7Z"/><path d="M7 22h10"/>',
    "任务中心": '<path d="m3 7 2 2 4-4"/><path d="M13 6h8"/><path d="m3 17 2 2 4-4"/><path d="M13 18h8"/><path d="M13 12h8"/>',
    "数据结果": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.7 4 3 9 3s9-1.3 9-3V5"/><path d="M3 12c0 1.7 4 3 9 3s9-1.3 9-3"/>',
    "使用教程": '<circle cx="12" cy="12" r="9"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
    "消息聚合": '<path d="M21 11.5a8.4 8.4 0 0 1-8.5 8.5 9 9 0 0 1-3.2-.6L3 21l1.6-5.8A8.5 8.5 0 0 1 12.5 3 8.4 8.4 0 0 1 21 11.5Z"/><path d="M8.5 11.5h.01"/><path d="M12 11.5h.01"/><path d="M15.5 11.5h.01"/>',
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


def line_icon(
    svg_body: str, color: str, size: int = 14, disabled_color: str = ""
) -> QIcon:
    """按钮用线性图标：指定颜色和逻辑尺寸，避免依赖系统自带图标。"""
    icon = QIcon()
    for mode, draw_color in (
        (QIcon.Mode.Normal, color),
        (QIcon.Mode.Disabled, disabled_color or color),
    ):
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
            'viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round">{}</svg>'
        ).format(draw_color, svg_body)
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, pixmap.rect())
        painter.end()
        icon.addPixmap(pixmap, mode)
    return icon


def _dialog_glyph(danger: bool) -> QPixmap:
    """确认弹窗顶部的线性图标：危险用红色感叹号，普通用主题蓝信息号。"""
    color = _theme.color("danger" if danger else "accent")
    body = (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M12 7.4v5.6"/><path d="M12 16.8h.01"/>'
        if danger
        else '<circle cx="12" cy="12" r="9"/>'
             '<path d="M12 16.6V11"/><path d="M12 7.4h.01"/>'
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="26" height="26" '
        'viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round">{}</svg>'
    ).format(color, body)
    pixmap = QPixmap(26, 26)
    pixmap.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, pixmap.rect())
    painter.end()
    return pixmap


_TOAST_ICONS = {
    "success": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-5"/>',
    "error": '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6"/><path d="m15 9-6 6"/>',
    "warning": (
        '<path d="M12 4 3 20h18Z"/><path d="M12 10v5"/>'
        '<circle cx="12" cy="17.5" r="1"/>'
    ),
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><circle cx="12" cy="8" r="1"/>',
}


class _ToastLabel(QLabel):
    """带语义图标的浮动提示；仍是 QLabel，外部读 text() 不受影响。"""

    def __init__(self, text: str, icon: QIcon, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._icon_pixmap = icon.pixmap(16, 16)
        self.setObjectName("collectionToast")

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        painter = QPainter(self)
        painter.drawPixmap(
            14, max(0, (self.height() - self._icon_pixmap.height()) // 2), self._icon_pixmap
        )


def show_floating_toast(
    parent: QWidget,
    message: str,
    toast_type: str = "info",
    duration: int = 2600,
) -> None:
    """Unified toast: colored card with a themed border, centered horizontally near top."""
    from PySide6.QtWidgets import QGraphicsDropShadowEffect
    from PySide6.QtCore import QPropertyAnimation, QPoint

    # 关掉已存在的 toast，避免重叠
    existing = getattr(parent, "_active_toast", None)
    if existing is not None:
        try:
            existing.deleteLater()
        except RuntimeError:
            pass
        parent._active_toast = None

    semantic = {
        "success": _theme.color("success"),
        "error": _theme.color("danger"),
        "warning": _theme.color("warning"),
        "info": _theme.color("accent"),
    }
    accent_color = semantic.get(toast_type, semantic["info"])
    # 雾面卡片式提示：背景回到 B 的 panel-strong，只让图标与描边承担语义色。
    bg_color = (
        "rgba(20, 36, 57, 242)" if _theme.is_dark() else "rgba(255, 255, 255, 242)"
    )
    border_color = _rgba(accent_color, 80 if _theme.is_dark() else 70)
    text_color = _theme.color("text")

    toast = _ToastLabel(
        str(message),
        line_icon(_TOAST_ICONS.get(toast_type, _TOAST_ICONS["info"]), accent_color, 16),
        parent,
    )
    toast.setStyleSheet(
        "QLabel#collectionToast {{"
        " background: {bg};"
        " color: {fg};"
        " border: 1px solid {border};"
        " border-radius: 12px;"
        " padding: 9px 16px 9px 40px;"
        " font-size: 12.5px;"
        " font-weight: 500;"
        "}}".format(bg=bg_color, fg=text_color, border=border_color)
    )
    toast.adjustSize()
    available_width = max(240, parent.width() - 64)
    if toast.width() > available_width:
        toast.setWordWrap(True)
        toast.setFixedWidth(available_width)
        toast.adjustSize()
    # 水平居中，垂直方向靠上 1/5 处（比贴顶更居中）
    target_x = max(16, (parent.width() - toast.width()) // 2)
    target_y = max(60, parent.height() // 5)
    toast.move(target_x, target_y)
    toast.raise_()
    toast.show()
    parent._active_toast = toast

    shadow = QGraphicsDropShadowEffect(toast)
    shadow.setBlurRadius(28)
    shadow.setOffset(0, 6)
    shadow.setColor(QColor(0, 0, 0, 150))
    toast.setGraphicsEffect(shadow)

    fade_in = QPropertyAnimation(toast, b"windowOpacity")
    fade_in.setDuration(150)
    fade_in.setStartValue(0.0)
    fade_in.setEndValue(1.0)
    toast._fade_in_anim = fade_in
    fade_in.start()

    def _fade_out() -> None:
        fade = QPropertyAnimation(toast, b"windowOpacity")
        fade.setDuration(340)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.finished.connect(toast.deleteLater)
        slide = QPropertyAnimation(toast, b"pos")
        slide.setDuration(340)
        slide.setStartValue(toast.pos())
        slide.setEndValue(toast.pos() + QPoint(0, -16))
        toast._fade_anim = fade
        toast._slide_anim = slide
        fade.start()
        slide.start()

    # A toast may be replaced or its page closed before the timeout.
    # Parenting the timer to the label cancels its callback on label destruction.
    timer = QTimer(toast)
    timer.setSingleShot(True)
    timer.timeout.connect(_fade_out)
    timer.start(duration)
    toast._dismiss_timer = timer


class FlowLayout(QLayout):
    """自动换行的流式布局：一行放不下就换行（账号卡片用，避免一个账号占一整行）。

    实现参考 Qt 官方 Flow Layout 示例，按控件 sizeHint 依次摆放，
    父容器宽度变化时自动重排。
    """

    def __init__(self, parent=None, margin: int = 0, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)

    def addItem(self, item) -> None:  # noqa: N802 - Qt 接口
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _do_layout(self, rect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        spacing = self.spacing()
        for item in self._items:
            widget = item.widget()
            if widget is not None:
                hint = item.sizeHint()
            else:
                hint = item.sizeHint()
            next_x = x + hint.width() + spacing
            if next_x - spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + spacing
                next_x = x + hint.width() + spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


class AccountPickerDialog(QDialog):
    """「选择账号」弹窗：搜索 + 全选/清空 + 勾选列表（行内可配置）。

    勾选即时生效（关掉弹窗后主界面标签条立刻更新），不用点确定。
    """

    def __init__(
        self,
        title: str,
        accounts,
        checked_ids,
        config_summary=None,
        on_config=None,
        on_single=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 460)
        self._accounts = list(accounts)
        self._checked = set(checked_ids or set())
        self._boxes = {}
        self._on_config = on_config
        self._on_single = on_single
        self._summary = config_summary or (lambda _account: "")

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索账号名")
        self.search_input.textChanged.connect(self._apply_filter)
        head.addWidget(self.search_input, 1)
        select_all_button = QPushButton("全选")
        select_all_button.setObjectName("chipButton")
        select_all_button.setFixedHeight(26)
        select_all_button.clicked.connect(lambda: self._set_all(True))
        clear_button = QPushButton("清空")
        clear_button.setObjectName("chipButton")
        clear_button.setFixedHeight(26)
        clear_button.clicked.connect(lambda: self._set_all(False))
        head.addWidget(select_all_button)
        head.addWidget(clear_button)
        root.addLayout(head)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setObjectName("embeddedPanel")
        host = QWidget()
        self.rows_layout = QVBoxLayout(host)
        self.rows_layout.setContentsMargins(8, 8, 8, 8)
        self.rows_layout.setSpacing(6)
        area.setWidget(host)
        root.addWidget(area, 1)

        if not self._accounts:
            self.rows_layout.addWidget(QLabel("暂无可用账号，请先在「账号管理」登录并启用"))
        for account in self._accounts:
            self.rows_layout.addWidget(self._build_row(account))
        self.rows_layout.addStretch(1)

        footer = QHBoxLayout()
        self.count_label = QLabel("")
        self.count_label.setObjectName("mutedLabel")
        footer.addWidget(self.count_label)
        footer.addStretch(1)
        close_button = QPushButton("完成")
        close_button.setObjectName("primaryButton")
        close_button.clicked.connect(self.accept)
        footer.addWidget(close_button)
        root.addLayout(footer)
        self._refresh_count()

    # ------------------------------------------------------------------ 行
    def _build_row(self, account) -> QWidget:
        name = account.nickname or getattr(account, "display_name", "") or account.id
        row = QFrame()
        row.setObjectName("accountChip")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 5, 8, 5)
        layout.setSpacing(8)
        box = QCheckBox(name)
        box.setChecked(account.id in self._checked)
        box.stateChanged.connect(lambda _state, a=account, b=box: self._toggle(a, b))
        # 账号名超长时会被右侧「仅此号/配置」按钮挤出可视区：限制宽度并截断。
        # 设 MaxWidth 后 Qt 会用省略号截断超长文本，按钮始终靠右完整可见。
        box.setMaximumWidth(170)
        box.setToolTip(name)
        layout.addWidget(box)
        summary = self._summary(account)
        if summary:
            label = QLabel(summary)
            label.setObjectName("mutedLabel")
            # 摘要同样限宽 + 可压缩：空间不够时压缩摘要，而不是挤掉按钮。
            label.setMaximumWidth(220)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setToolTip(summary)
            layout.addWidget(label)
        layout.addStretch(1)
        if self._on_single is not None:
            single = QPushButton("仅此号")
            single.setObjectName("chipButton")
            single.setFixedSize(56, 24)
            single.setToolTip("只对这个账号启动")
            single.clicked.connect(lambda _checked=False, a=account: self._on_single(a))
            layout.addWidget(single)
        if self._on_config is not None:
            config = QPushButton("配置")
            config.setObjectName("chipButton")
            config.setFixedSize(46, 24)
            config.clicked.connect(lambda _checked=False, a=account: self._on_config(a))
            layout.addWidget(config)
        self._boxes[account.id] = box
        row.setProperty("accountName", name)
        return row

    def _toggle(self, account, box) -> None:
        if box.isChecked():
            self._checked.add(account.id)
        else:
            self._checked.discard(account.id)
        self._refresh_count()

    def _set_all(self, checked: bool) -> None:
        for account_id, box in self._boxes.items():
            box.blockSignals(True)
            box.setChecked(checked)
            box.blockSignals(False)
            if checked:
                self._checked.add(account_id)
            else:
                self._checked.discard(account_id)
        self._refresh_count()

    def _refresh_count(self) -> None:
        self.count_label.setText("已选 {} / {} 个账号".format(len(self._checked), len(self._accounts)))

    def _apply_filter(self, text: str) -> None:
        keyword = (text or "").strip().lower()
        for index in range(self.rows_layout.count()):
            widget = self.rows_layout.itemAt(index).widget()
            if widget is None or not widget.property("accountName"):
                continue
            name = str(widget.property("accountName")).lower()
            widget.setVisible(not keyword or keyword in name)

    def checked_ids(self):
        return [account.id for account in self._accounts if account.id in self._checked]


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



class NoticeTicker(QFrame):
    """窗口顶部公告条：喇叭图标 + 标签「公告：」+ 一行内容，放不下时向左循环滚动。

    三层各自不同、但只有一层用强调色，避免 49px 内出现两块同色标记：
        图标  强调色 + 18px      —— 唯一的视觉锚点
        标签  「公告：」次要灰、不加粗 —— 给图标配个名字
        正文  muted 灰           —— 真正要读的内容，比主文字柔和
    图标排在标签左边，因为扫描顺序是「先看到一个东西，再读到它叫什么」。

    背景透明、不画边框也不画强调竖条：它贴在标题栏上，自带底色会和浅色/夜间
    两套配色打架。所有颜色取当前主题语义色，切换主题时重算。

    没有公告时整条退化成一句浅灰的「暂无公告」：不再挂标签和图标，否则会出现
    「公告 📢 暂无公告」这种自己重复自己的样子。
    """

    _INSET = 10         # 正文区左内边距（浅色底块里再留 8px，不贴着边框）
    _TITLE = "公告："
    _EMPTY_TEXT = "暂无公告"
    _TITLE_GAP = 7      # 图标与标签间距
    _ICON = 18          # 喇叭图标边长
    _GAP = 6            # 标签与正文间距
    _HOLD_FRAMES = 50       # 第一遍开头静置 50 帧（约 1.5 秒）再开始滚
    _WINDOW_CHARS = 20      # 正文区固定 20 个字宽；≤20 字静止，>20 字滚动
    # 浅色底块（把「图标 + 公告： + 20 字窗口」包起来）。不加底的话，正文右边
    # 那一大片空白只是「剩下的地方」；包一层底，同一片空白就变成留白。
    _PILL_INSET = 2         # 底块距控件左边缘
    _PILL_PAD = 8           # 底块内右侧留白
    _PILL_RADIUS = 7

    # 矢量图标（viewBox 24，描边风格，与侧边栏图标一致；不是 emoji）
    _ICON_BODY = (
        '<path d="M3 10v4a1 1 0 0 0 1 1h2l4 3V6L6 9H4a1 1 0 0 0-1 1z"/>'
        '<path d="M14 8a5 5 0 0 1 0 8"/>'
    )

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("noticeTicker")
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._empty = not (text or "").strip()
        self._text = self._EMPTY_TEXT if self._empty else (text or "").strip()
        self._offset = 0.0
        self._speed = 0.7      # 每 30ms 左移 0.7px ≈ 23px/s，慢速不晃眼
        self._hold = 0         # 每轮开头先停住显示的帧数（30ms/帧）
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._step)
        self.setToolTip(self._text)
        self.refresh_theme()

    # ---------------------------------------------------------------- 文本
    def set_text(self, text: str) -> None:
        self._empty = not (text or "").strip()
        self._text = self._EMPTY_TEXT if self._empty else (text or "").strip()
        self._offset = 0.0
        self._hold = self._HOLD_FRAMES
        self.setToolTip(self._text)
        self._sync_timer()
        self.update()

    def text(self) -> str:
        return self._text

    def _text_width(self) -> int:
        return self.fontMetrics().horizontalAdvance(self._text)

    def _title_font(self) -> QFont:
        # 不加粗：强调已经交给左边的图标，标签再加粗就成了第二个视觉重点
        return QFont(self.font())

    def _title_width(self) -> int:
        return QFontMetrics(self._title_font()).horizontalAdvance(self._TITLE)

    def _text_left(self) -> int:
        if self._empty:
            # 空公告不画图标和标签，文字直接从左边起
            return self._INSET
        return (self._INSET + self._ICON + self._TITLE_GAP
                + self._title_width() + self._GAP)

    def _viewport_width(self) -> int:
        """正文区宽度：固定 20 个字的宽度，不是整条标题栏的宽度。

        用「国」字的宽度当一格（全角字宽），20 格就是这段正文的可见范围；
        超出的部分不画，只在滚动时从右边进来。
        """
        return self.fontMetrics().horizontalAdvance("国" * self._WINDOW_CHARS)

    def _needs_scroll(self) -> bool:
        # 20 个字以内整句静止显示；超过 20 个字才滚。空态也静止。
        if self._empty:
            return False
        return len(self._text) > self._WINDOW_CHARS

    # ---------------------------------------------------------------- 滚动
    def _sync_timer(self) -> None:
        if self._text and self._needs_scroll() and self.isVisible():
            if not self._timer.isActive():
                # 第一遍：从起点整句显示一小会儿再滚，否则一打开就是半截字
                self._offset = 0.0
                self._hold = self._HOLD_FRAMES
                self._timer.start()
        else:
            self._timer.stop()
            self._offset = 0.0

    def _step(self) -> None:
        if self._hold > 0:
            self._hold -= 1
            return
        self._offset -= self._speed
        if self._offset < -float(self._text_width()) - 8:
            # 第一遍整句滚完（出了左边）。第二遍起从正文区最右边 —— 也就是
            # 第 20 个字的位置 —— 重新进入，文字从右边缘一个字一个字冒出来，
            # 不再瞬间整句出现在起点。
            self._offset = float(self._viewport_width())
            self._hold = 0
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_timer()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()

    # ---------------------------------------------------------------- 绘制
    def refresh_theme(self) -> None:
        from . import theme as _theme

        # 不设背景、不设边框：贴在标题栏上，自带底色会和两套主题打架
        self.setStyleSheet("QFrame#noticeTicker{background:transparent;border:none;}")
        # 只有图标用强调色。标签走次色、正文走 muted（比主文字柔和、比次色再淡一档）
        # —— 蓝色只出现一处，三层轻重分开：图标(蓝) > 正文(muted) > 标签(次色)。
        self._icon_color = QColor(_theme.color("accent"))
        self._title_color = QColor(_theme.color("subtext"))
        self._text_color = QColor(_theme.color("muted"))
        # 底块：浅色主题用淡蓝底 + 淡蓝边，深夜主题用深一档的 accent_soft。
        # 都从主题取，切主题时跟着变，不写死两套常量。
        self._pill_bg = QColor(_theme.color("accent_soft"))
        self._pill_accent = QColor(_theme.color("accent"))
        border = QColor(self._pill_accent)
        border.setAlpha(90)
        self._pill_border = border
        self._icon_cache = self._render_icon()
        self.update()

    def _render_icon(self) -> QPixmap:
        """把喇叭图标按当前主题色渲染成位图（矢量，不用 emoji）。"""
        pixmap = QPixmap(self._ICON, self._ICON)
        pixmap.fill(Qt.GlobalColor.transparent)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
            'viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round">{}</svg>'
        ).format(self._icon_color.name(), self._ICON_BODY)
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
        painter.end()
        return pixmap

    def _pill_rect(self) -> QRectF:
        """浅色底块的矩形：刚好包住 图标 + 「公告：」 + 可见正文。

        正文可见宽度取「文字宽」和「20 字窗口宽」里的小者 —— 短公告的底块就
        贴着自己的长度收窄，不会留一块 20 字宽的空壳。
        """
        content = min(self._text_width(), self._viewport_width())
        left = float(self._PILL_INSET)
        right = float(self._text_left() + content + self._PILL_PAD)
        return QRectF(left, 1.0, max(0.0, right - left), self.height() - 2.0)

    def _paint_pill(self, painter: QPainter) -> None:
        """画底块：淡底 + 细边 + 左侧 3px 强调条（和登录窗口公告条同款）。"""
        rect = self._pill_rect()
        path = QPainterPath()
        path.addRoundedRect(rect, self._PILL_RADIUS, self._PILL_RADIUS)
        painter.fillPath(path, self._pill_bg)
        painter.setPen(QPen(self._pill_border, 1.0))
        painter.drawPath(path)
        # 强调条裁进圆角里，否则左侧会露出方角
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(
            QRectF(rect.left(), rect.top(), 3.0, rect.height()), self._pill_accent
        )
        painter.restore()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_pill(painter)

        if not self._empty:
            # 喇叭图标放在最左：它是整条里唯一的强调色，先看到它再读到名字
            painter.drawPixmap(
                self._INSET, (self.height() - self._ICON) // 2, self._icon_cache
            )

            # 标签「公告」：次要色、不加粗
            title_font = self._title_font()
            painter.setFont(title_font)
            painter.setPen(self._title_color)
            title_metrics = QFontMetrics(title_font)
            title_baseline = (
                self.height() + title_metrics.ascent() - title_metrics.descent()
            ) // 2
            title_x = self._INSET + self._ICON + self._TITLE_GAP
            painter.drawText(title_x, title_baseline, self._TITLE)

        # 正文：图标/标签右侧，可见范围只有 20 个字宽（不是整条标题栏）。超过
        # 20 个字就在这块窗口里从右向左过；≤20 个字静止。空态用次要色弱化。
        rect = QRect(self._text_left(), 0, self._viewport_width(), self.height())
        painter.setClipRect(rect)
        painter.setFont(self.font())
        painter.setPen(self._title_color if self._empty else self._text_color)
        metrics = painter.fontMetrics()
        y = (self.height() + metrics.ascent() - metrics.descent()) // 2
        x = rect.left() + (int(self._offset) if self._needs_scroll() else 0)
        painter.drawText(x, y, self._text)
        painter.end()


class CollectionLogPanel(QFrame):
    # 两条日志间隔小于该值视为"连续输出"，会合并成一批写入
    _BATCH_WINDOW_SECONDS = 0.12
    _FLUSH_INTERVAL_MS = 100
    # 积压上限：超过就立刻写一次，避免突发时攒成一次超大写入造成尖峰
    _MAX_PENDING_LINES = 80

    def __init__(self, parent=None, draggable: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("collectionLogPanel")
        self.setMinimumWidth(360)
        self.setFixedHeight(220)
        self._draggable = draggable
        self._count = 0
        self._drag_offset = None
        # 统一日志总线：面板挂到哪个任务键上（由页面调用 set_source 注册），
        # 日志会同时发一份给「实况大屏」。面板本身不再常驻显示。
        self._source_key = ""
        self._source_label = ""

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
        self.output.setLineWrapMode(QTextBrowser.LineWrapMode.WidgetWidth)
        self._max_lines = 3000
        self.output.document().setMaximumBlockCount(self._max_lines)
        self.output.installEventFilter(self)
        layout.addWidget(self.output, 1)
        self.output.viewport().installEventFilter(self)
        # 高频日志合并写入：逐行 append 富文本在超过块上限后每行要十几毫秒，
        # 攒成一批一次写入可把开销摊到 0.1ms/行左右，避免采集时界面卡顿。
        self._pending_lines = []
        self._last_append_ts = 0.0
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self._flush_pending)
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

    def set_source(self, key: str, label: str = "") -> None:
        """把该面板挂到统一日志总线的某个任务键上（实况大屏按这个键分组）。"""
        self._source_key = str(key or "")
        self._source_label = str(label or self._source_key)
        if not self._source_key:
            return
        try:
            from .log_bus import LOG_BUS
            LOG_BUS.register(self._source_key, self._source_label)
        except Exception:  # noqa: BLE001 - 总线不可用不能拖垮日志输出
            pass

    def _publish_to_bus(self, level: str, timestamp: str, message: str) -> None:
        if not self._source_key:
            return
        try:
            from .log_bus import LOG_BUS
            LOG_BUS.publish(self._source_key, message, level, timestamp)
        except Exception:  # noqa: BLE001 - 同上
            pass

    def set_max_lines(self, lines: int) -> None:
        """日志面板最多保留多少行（系统设置里的「日志保留条数」）。"""
        try:
            value = int(lines)
        except (TypeError, ValueError):
            return
        if value <= 0:
            return
        self._max_lines = value
        self.output.document().setMaximumBlockCount(value)

    # 日志级别判定用的关键词表。判定顺序固定为 错误 > 状态 > 警告 > 成功 > 信息。
    _ERROR_WORDS = ("失败", "错误", "异常", "error", "failed")
    _WARN_WORDS = ("警告", "注意", "上限", "跳过", "验证", "等待", "拒绝", "超时", "暂停")
    _SUCCESS_WORDS = (
        "成功", "完成", "已收到", "新增", "就绪", "已发送", "已通过", "已点赞", "已收藏",
    )
    # 用户自己按的暂停 / 继续 / 停止：是状态变化，不是异常
    _STATE_WORDS = ("已暂停", "已继续", "已停止", "暂停中", "恢复运行", "继续执行")

    @classmethod
    def _level_for(cls, message: str) -> str:
        """一条日志该显示成哪个级别。

        关键词是「包含」匹配，所以必须先把否定和零值摘掉：不处理的话
        「未成功」会命中「成功」（暂停后连续失败被标成绿色），
        「失败 0」会命中「失败」（一切正常的收尾日志被标红）。
        """
        lowered = str(message or "").lower()
        probe = (
            lowered
            .replace("未成功", "未达标")
            .replace("没有成功", "未达标")
            .replace("不成功", "未达标")
            .replace("未完成", "未做完")
        )
        # 「失败 0」「失败：0」是计数而不是失败
        probe = re.sub(r"失败\s*[:：]?\s*0(?!\d)", "", probe)
        if any(word in probe for word in cls._ERROR_WORDS):
            return "错误"
        if any(word in lowered for word in cls._STATE_WORDS):
            # 暂停本身不是问题；只有伴随验证/警告才升级，避免"验证导致暂停"被藏起来
            if any(word in probe for word in ("验证", "警告", "注意")):
                return "警告"
            return "信息"
        if any(word in probe for word in cls._WARN_WORDS):
            return "警告"
        if any(word in probe for word in cls._SUCCESS_WORDS):
            return "成功"
        return "信息"

    def append(self, message: str) -> None:
        message = self._sanitize_message(str(message or ""))
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
        # 先取主题语义色（浅色用深色、深色用亮色），避免亮色在浅色日志面板上刺眼
        try:
            from . import theme as _theme
            _dark = _theme.is_dark()
        except Exception:
            _dark = False
        if _dark:
            danger, warn, success, info = "#f87171", "#fbbf24", "#4ade80", "#60a5fa"
            body_default, ts_color = "#e2e8f0", "#94a3b8"
        else:
            danger, warn, success, info = "#dc2626", "#d97706", "#16a34a", "#2563eb"
            body_default, ts_color = "#334155", "#64748b"

        level = self._level_for(message)
        # 先发总线：大屏不依赖面板是否可见，面板隐藏时日志照样能汇总过去。
        self._publish_to_bus(level, timestamp, message)
        accent = {
            "错误": danger, "警告": warn, "成功": success, "信息": info,
        }.get(level, info)
        message_color = accent if level in ("错误", "警告") else body_default
        formatted = escape(message)
        line = (
            '<span style="color:{}">{}</span> '
            '<span style="color:{};font-weight:600">[{}]</span> '
            '<span style="color:{}">{}</span>'.format(
                ts_color, timestamp, accent, level, message_color, formatted
            )
        )
        self._count += 1
        self.count_label.setText("| {}".format(self._count))
        now = time.monotonic()
        if self._pending_lines or (now - self._last_append_ts) < self._BATCH_WINDOW_SECONDS:
            # 连续输出（采集过程中）：先入队，按固定节奏合并成一次写入
            self._pending_lines.append(line)
            if len(self._pending_lines) >= self._MAX_PENDING_LINES:
                self.flush()
            elif not self._flush_timer.isActive():
                self._flush_timer.start(self._FLUSH_INTERVAL_MS)
        else:
            self._write_lines([line])
        self._last_append_ts = now

    def _write_lines(self, lines) -> None:
        if not lines:
            return
        self.output.append("<br>".join(lines))
        if self.auto_scroll.isChecked():
            bar = self.output.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _flush_pending(self) -> None:
        lines = self._pending_lines
        self._pending_lines = []
        self._write_lines(lines)

    def flush(self) -> None:
        """立即输出尚未写入的日志（测试或需要确定内容时使用）。"""
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self._flush_pending()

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
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self._pending_lines = []
        self._last_append_ts = 0.0
        self.output.clear()
        self._count = 0
        self.count_label.setText("| 0")
        # 面板清空要同步清掉总线里的同一任务，否则大屏还留着旧轨迹。
        if self._source_key:
            try:
                from .log_bus import LOG_BUS
                LOG_BUS.clear(self._source_key)
            except Exception:  # noqa: BLE001
                pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._keep_inside_parent()

    def _keep_inside_parent(self) -> None:
        """首次显示时若位置还没被父控件布局校正过，就贴到右下角。

        面板是浮在父控件上的子控件，位置只在父控件 resizeEvent 里算过一次；
        如果面板在此之前就被 show()，会停在 (0,0) 被标题栏盖住，看起来像"日志没显示"。
        """
        parent = self.parentWidget()
        if parent is None:
            return
        if parent.rect().contains(self.geometry()):
            return
        margin = 18
        self.move(
            max(margin, parent.width() - self.width() - margin),
            max(margin, parent.height() - self.height() - margin),
        )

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


class FramelessTitleBar(QFrame):
    """Self-drawn title bar for frameless windows.

    Provides window dragging, double-click maximize/restore, and the
    minimize / maximize / close buttons at the top-right.
    """

    def __init__(self, window: QWidget, title: str = "", parent=None) -> None:
        super().__init__(parent)
        self._window = window
        self._drag_pos = None
        self.setObjectName("titleBar")
        self.setFixedHeight(38)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(20, 0, 6, 0)
        layout.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("titleBarTitle")
        layout.addWidget(self.title_label)
        layout.addStretch(1)
        self.status_host = QWidget()
        self.status_host.setObjectName("titleBarStatusHost")
        layout.addWidget(self.status_host)
        self.min_button = QPushButton("─")
        self.max_button = QPushButton("□")
        self.close_button = QPushButton("✕")
        for button in (self.min_button, self.max_button, self.close_button):
            button.setObjectName("titleBarButton")
            button.setFixedSize(42, 30)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addWidget(button)
        self.close_button.setProperty("role", "close")
        self.close_button.style().unpolish(self.close_button)
        self.close_button.style().polish(self.close_button)
        self.min_button.clicked.connect(self._minimize_window)
        self.max_button.clicked.connect(self._toggle_maximize)
        self.close_button.clicked.connect(self._window.close)

    def set_center_widget(self, widget) -> None:
        """把控件放进标题栏左侧空白处，占满标题文字与右侧按钮之间的空间。

        用来放公告条：窗口最顶部那一行、贴着最左边，而不是塞在侧边栏里
        （那样会被标题栏压在下面，看起来不在「最顶上」）。
        """
        layout = self.layout()
        if layout is None:
            return
        # 原来的弹簧（addStretch）会让控件只拿到一半宽度，这里去掉，
        # 改由控件自己占满剩余空间。
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item is not None and item.spacerItem() is not None:
                layout.takeAt(index)
                break
        layout.insertWidget(0, widget, 1)

    def _minimize_window(self) -> None:        self._window.showMinimized()

    def _toggle_maximize(self) -> None:
        if self._window.isMaximized():
            self._window.showNormal()
            self.max_button.setText("□")
        else:
            self._window.showMaximized()
            self.max_button.setText("❐")

    def _sync_maximize_icon(self) -> None:
        self.max_button.setText("❐" if self._window.isMaximized() else "□")

    def mousePressEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self._window.isMaximized()
        ):
            self._drag_pos = (
                event.globalPosition().toPoint()
                - self._window.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._drag_pos is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and not self._window.isMaximized()
        ):
            self._window.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ConfirmDialog(QDialog):
    """Modern frameless confirmation dialog with a soft shadow.

    Supports any number of buttons, each tagged with a role:
    ``accept`` (primary), ``destructive`` (danger red) or ``cancel``.
    """

    def __init__(
        self,
        parent=None,
        title: str = "",
        message: str = "",
        buttons=None,
        danger: bool = False,
        align: str = "center",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self._result_role = "cancel"
        if not buttons:
            buttons = [("确定", "accept"), ("取消", "cancel")]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        card = QFrame()
        card.setObjectName("confirmCard")
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(8)

        icon = QLabel()
        icon.setPixmap(_dialog_glyph(danger))
        icon.setFixedSize(26, 26)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("background: transparent;")
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)

        title_label = QLabel(title)
        title_label.setObjectName("confirmTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setWordWrap(True)
        layout.addWidget(title_label)

        if message:
            message_label = QLabel(message)
            message_label.setObjectName("confirmMessage")
            message_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft
                if align == "left"
                else Qt.AlignmentFlag.AlignCenter
            )
            message_label.setWordWrap(True)
            message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(message_label)

        role_objects = {
            "accept": "confirmPrimaryButton",
            "destructive": "confirmDangerButton",
            "cancel": "confirmCancelButton",
        }
        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        button_row.addStretch(1)
        for label, role in buttons:
            button = QPushButton(label)
            button.setObjectName(role_objects.get(role, "confirmCancelButton"))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumWidth(92)
            button.setFixedHeight(32)
            button.clicked.connect(
                lambda _checked=False, selected_role=role: self._finish(selected_role)
            )
            button_row.addWidget(button)
        button_row.addStretch(1)
        layout.addLayout(button_row)

        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 90) if _theme.is_dark() else QColor(15, 23, 42, 70))
        card.setGraphicsEffect(shadow)

        self.adjustSize()
        top = parent.window() if parent is not None else None
        if top is not None:
            pg = top.frameGeometry()
            self.move(
                pg.center().x() - self.width() // 2,
                pg.center().y() - self.height() // 2,
            )

    def _finish(self, role: str) -> None:
        self._result_role = role
        self.accept()

    def result_role(self) -> str:
        return self._result_role or "cancel"


def show_confirm_dialog(
    parent,
    title: str,
    message: str,
    confirm_text: str = "确定",
    cancel_text: str = "取消",
    danger: bool = False,
) -> bool:
    """Blocking confirm helper; returns True when the confirm button was used.

    ``danger=True`` 时确认按钮用「危险红」，并配 ⚠️ 图标 —— 所有删除/清空/不可恢复
    的操作都走这一条路径，避免同一个软件里出现两种删除弹窗。
    """
    confirm_role = "destructive" if danger else "accept"
    dialog = ConfirmDialog(
        parent,
        title=title,
        message=message,
        buttons=[(confirm_text, confirm_role), (cancel_text, "cancel")],
        danger=danger,
    )
    dialog.exec()
    return dialog.result_role() in ("accept", "destructive")


def show_info_dialog(
    parent,
    title: str,
    message: str,
    button_text: str = "知道了",
) -> None:
    """无边框信息弹窗：替代 QMessageBox.information（原生标题栏在深色主题下仍是白色）。

    正文左对齐（路径等长文本好读），单个按钮，主题一致。
    """
    dialog = ConfirmDialog(
        parent,
        title=title,
        message=message,
        buttons=[(button_text, "accept")],
        align="left",
    )
    dialog.exec()


class NavButton(QPushButton):
    """侧边栏导航按钮，右上角可以挂一个红色数字角标（待处理事项数）。

    为什么不用 setText("账号管理 (3)")：数字跟文字一起会被主题色、对齐方式影响，
    选中态下对比度也不够；画一个独立的圆角红底白字更醒目，而且不占布局空间
    （不需要把按钮和 label 包进额外容器，nav_buttons 里仍然是纯 QPushButton）。
    """

    _BADGE_BG = "#e5484d"

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._badge = 0
        self._hint = ""
        # 文字状态角标（如实况大屏的「运行中 / 未运行」）
        self._state_text = ""
        self._state_tone = "neutral"

    def set_badge(self, count: int, hint: str = "") -> None:
        """设置角标数量；hint 是鼠标停留时显示的说明（为空则只显示数量）。"""
        count = max(0, int(count or 0))
        self._hint = str(hint or "")
        if count:
            self.setToolTip(
                self._hint if self._hint else "{} 项待处理".format(count)
            )
        else:
            self.setToolTip("")
        if count == self._badge:
            return
        self._badge = count
        self.update()

    def badge(self) -> int:
        return self._badge

    def set_state_badge(self, text: str, tone: str = "neutral") -> None:
        """右侧文字状态角标：tone = ok（绿）/ neutral（灰）。"""
        text = str(text or "")
        if text == self._state_text and tone == self._state_tone:
            return
        self._state_text = text
        self._state_tone = tone
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        if self._state_text:
            self._paint_state_badge()
        if not self._badge:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        text = "99+" if self._badge > 99 else str(self._badge)
        font = QFont(painter.font())
        font.setBold(True)
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1.5))
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = max(16, metrics.horizontalAdvance(text) + 8)
        height = 16
        x = self.width() - width - 10
        y = (self.height() - height) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._BADGE_BG))
        painter.drawRoundedRect(QRectF(x, y, width, height), 8, 8)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(QRectF(x, y, width, height), Qt.AlignmentFlag.AlignCenter, text)
        painter.end()

    def _paint_state_badge(self) -> None:
        """右侧「运行中 / 未运行」小胶囊：颜色按白天/夜间各配一套。"""
        from . import theme as _theme

        tone = self._state_tone
        dark = _theme.is_dark()
        # 用实色不用半透明：菜单选中时底色是蓝的，半透明会糊成一块深色
        if tone == "ok":
            fg = "#4ade80" if dark else "#0f8a5f"
            bg = "#12301f" if dark else "#e4f4ec"
        else:
            fg = "#9db1c7" if dark else "#647b99"
            bg = "#1a2740" if dark else "#eef2f7"
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(painter.font())
        font.setBold(False)
        font.setPointSizeF(max(7.5, font.pointSizeF() - 1.5))
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(self._state_text) + 18
        height = 18
        x = self.width() - width - 10
        y = (self.height() - height) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(QRectF(x, y, width, height), 9, 9)
        painter.setPen(QColor(fg))
        painter.drawText(QRectF(x, y, width, height), Qt.AlignmentFlag.AlignCenter, self._state_text)
        painter.end()
