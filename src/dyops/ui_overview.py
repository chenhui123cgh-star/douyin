from __future__ import annotations

import json
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .backup import current_counts
from .private_targets import local_day_utc_range

from PySide6.QtCore import QByteArray, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .models import SessionStatus
from .ui_common import CardGlyph, PillBadge


# 最近任务显示几条（页面不允许滚动）
MAX_RECENT_TASKS = 6
# 实时刷新：页面可见时每 5 秒重算一次，不可见不查库
REFRESH_INTERVAL_MS = 5_000
TREND_DAYS = 7

# 采集任务状态 → 列表里显示的胶囊文字
_STATUS_LABEL = {
    "completed": "完成",
    "running": "运行中",
    "failed": "失败",
    "needs_human": "待人工",
    "expired": "已失效",
    "stopped": "已停止",
}

# 总览 KPI 的线性图标（viewBox 24，与 B 预览稿的图标语言一致）
_KPI_ICON_PATHS = {
    "accounts": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "videos": '<rect x="2.5" y="5" width="19" height="14" rx="2.5"/><path d="m10 9 5 3-5 3Z"/>',
    "keywords": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 4.5 4.5"/>',
    "sent": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/><path d="M8 9h8M8 12h5"/>',
    "templates": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>',
    "nurture": '<path d="M20.8 5.6a5.5 5.5 0 0 0-7.8 0L12 6.7l-1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 22l8.8-8.6a5.5 5.5 0 0 0 0-7.8Z"/>',
}


def _kpi_icon(name: str, color: str, size: int = 15) -> QPixmap:
    """按主题色渲染 KPI 线性图标，避免依赖外部图片资源。"""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        'fill="none" stroke="{}" stroke-width="1.8" stroke-linecap="round" '
        'stroke-linejoin="round">{}</svg>'
    ).format(color, _KPI_ICON_PATHS.get(name, _KPI_ICON_PATHS["accounts"]))
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return pixmap


def _short_time(value: Optional[str]) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(value)[:16]


def _short_day(value) -> str:
    return str(value or "")[:10]


def _scaled_font(base: QFont, delta: int, bold: bool = False) -> QFont:
    """按当前字体的像素/点大小做增减（全局 QSS 给的是像素字号）。"""
    font = QFont(base)
    if font.pixelSize() > 0:
        font.setPixelSize(max(9, font.pixelSize() + delta))
    else:
        font.setPointSizeF(max(7.0, font.pointSizeF() + delta * 0.75))
    font.setBold(bold)
    return font


def _mute(color: QColor, saturation: float = 0.45, lighten: float = 0.0) -> QColor:
    """压掉语义色的饱和度。

    深色主题的 success/warning 是亮绿色与亮琥珀（#4ade80 / #fbbf24），饱和度
    接近 70%~95%，铺在深海军蓝上会跳出画面。压到四成左右既保留色相区分，
    又和蓝底同属一个明度层。
    """
    hue, sat, light, alpha = color.getHsl()
    if hue < 0:
        return QColor(color)
    sat = max(0, int(sat * max(0.0, min(1.0, saturation))))
    light = max(0, min(255, int(light + lighten * 255)))
    return QColor.fromHsl(hue, sat, light, alpha)


def _mix(base: QColor, tint: QColor, amount: float) -> QColor:
    """把语义色按比例掺进底色。

    深色主题的语义色（#4ade80 / #fbbf24）是亮色系，直接大面积铺在深海军蓝上
    会跳得很突兀。先往卡片底色掺一道，再叠透明度，既有色相又不扎眼。
    """
    ratio = max(0.0, min(1.0, float(amount)))
    return QColor(
        int(base.red() + (tint.red() - base.red()) * ratio),
        int(base.green() + (tint.green() - base.green()) * ratio),
        int(base.blue() + (tint.blue() - base.blue()) * ratio),
    )


class _ElidedLabel(QLabel):
    """单行文本标签：可用宽度不够时用省略号截断，悬停仍能看全文。

    用在备份卡的路径行——完整路径往往很长，直接平铺会把同行的按钮挤掉，
    所以按实际可用宽度省略号截断，完整路径交给 tooltip。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full_text = ""
        # Ignored 让布局在按钮需要空间时压缩本标签，而不是反向撑大。
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    @property
    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        self._full_text = str(text)
        self._apply_elide()

    def _apply_elide(self) -> None:
        super().setText(
            self.fontMetrics().elidedText(
                self._full_text, Qt.TextElideMode.ElideRight, max(0, self.width() - 2)
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply_elide()


class _Card(QFrame):
    """B · 雾面白昼卡片容器：半透明底 + 顶部高光 + 主题阴影，自绘。

    KPI 卡与内容卡在 B 里是同一套面板：浅色 70% 白、夜间 64% 深蓝，
    内容卡额外叠一层从 65% 到 10% 的白色 sheen。``QSS`` 的 ``#statCard``
    对这里不起作用，所以背景/边框/阴影必须在这里画。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bg = theme.color("card")
        self._border = theme.color("card_border")
        self._is_kpi = False
        self._accent_color = None
        self._tint = None
        self._shadow = QGraphicsDropShadowEffect(self)
        self.setGraphicsEffect(self._shadow)
        self._sync_shadow()

    def set_tint(self, color) -> None:
        """给整张卡加一层从左到右渐隐的语义色，账号条那种横幅用。"""
        self._tint = color
        self.update()

    def _sync_shadow(self) -> None:
        """按当前主题设置卡片阴影（B 的 0 12px 34px 近似）。"""
        dark = theme.is_dark()
        self._shadow.setBlurRadius(30 if dark else 26)
        self._shadow.setOffset(0, 10 if dark else 8)
        self._shadow.setColor(
            QColor(0, 0, 0, 78) if dark else QColor(23, 63, 128, 34)
        )

    def set_colors(self, bg: str, border: str) -> None:
        self._bg = bg
        self._border = border
        self._sync_shadow()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = theme.is_dark()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 14.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        # 半透明底：浅色 70% 白 / 夜间 64% 深蓝，透出底层环境光
        base = QColor(self._bg)
        base.setAlpha(163 if dark else 178)
        painter.setClipPath(path)
        painter.fillPath(path, QBrush(base))

        # KPI 卡右上角的语义色柔光：六张卡不再是一模一样的深蓝板
        if self._is_kpi and self._accent_color is not None:
            card_base = QColor(self._bg)
            tone = QColor(self._accent_color)
            if dark:
                # 深色下先压饱和度，再往卡片底色掺一点，避免亮绿/亮黄抢戏
                tone = _mute(tone, 0.42)
                glow = _mix(card_base, tone, 0.55)
                glow.setAlpha(72)
            else:
                glow = _mix(card_base, tone, 0.30)
                glow.setAlpha(40)
            vanish = QColor(glow)
            vanish.setAlpha(0)
            radial = QRadialGradient(
                rect.right() - 8.0, rect.top() + 4.0, rect.width() * 0.92
            )
            radial.setColorAt(0.0, glow)
            radial.setColorAt(1.0, vanish)
            painter.fillPath(path, QBrush(radial))

        # 账号条这类横幅：左侧带一点强调色，往右淡出
        if self._tint is not None:
            tint = QColor(self._tint)
            tint.setAlpha(40 if dark else 26)
            clear = QColor(tint)
            clear.setAlpha(0)
            wash = QLinearGradient(rect.left(), 0.0, rect.right(), 0.0)
            wash.setColorAt(0.0, tint)
            wash.setColorAt(0.85, clear)
            painter.fillPath(path, QBrush(wash))

        # 内容卡的 B sheen：顶部 65%（夜间 6%）白，46% 处降到 10%（夜间 1%）
        if not self._is_kpi:
            sheen = QLinearGradient(0.0, 0.0, 0.0, float(rect.height()))
            if dark:
                sheen.setColorAt(0.0, QColor(255, 255, 255, 15))
                sheen.setColorAt(0.46, QColor(255, 255, 255, 3))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 3))
            else:
                sheen.setColorAt(0.0, QColor(255, 255, 255, 166))
                sheen.setColorAt(0.46, QColor(255, 255, 255, 26))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 26))
            painter.fillPath(path, QBrush(sheen))

        painter.setClipping(False)
        if self._is_kpi and self._accent_color is not None:
            # 底部语义色横条：从左往右渐隐，比整条纯色更轻，也不会把卡片压死
            bar = QLinearGradient(rect.left(), 0.0, rect.right(), 0.0)
            bar_tone = QColor(self._accent_color)
            if dark:
                bar_tone = _mute(bar_tone, 0.62)
            start = _mix(QColor(self._bg), bar_tone, 0.85)
            end = QColor(start)
            end.setAlpha(0)
            bar.setColorAt(0.0, start)
            bar.setColorAt(0.72, end)
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(
                QRectF(rect.left(), rect.bottom() - 3.0, rect.width(), 3.0),
                QBrush(bar),
            )
            painter.restore()
        border = QColor(96, 158, 255, 41) if dark else QColor(37, 99, 235, 33)
        painter.setPen(QPen(border, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class _TaskTable(QWidget):
    """最近采集任务表：整块自绘，避免 QLabel 样式被全局 QSS 打乱（字体颜色变黑）。"""

    COLUMNS = (("关键词", None), ("条数", 60), ("时间", 104))

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: List[Tuple[str, str, int, str]] = []
        self._colors: dict = {}
        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_rows(self, rows: Sequence[Tuple[str, str, int, str]], colors: dict) -> None:
        self._rows = list(rows)
        self._colors = dict(colors)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = float(self.width())
        height = float(self.height())
        muted = self._colors.get("muted", theme.color("muted"))
        subtext = self._colors.get("subtext", theme.color("subtext"))
        text = self._colors.get("text", theme.color("text"))
        header_font = _scaled_font(self.font(), -1)
        body_font = _scaled_font(self.font(), 1)
        bold_font = _scaled_font(self.font(), 1, bold=True)

        # B 的 task-list 没有表头，任务行从卡片顶部按 34px 行高排列
        header_h = 0.0
        count_right = width - 104.0
        time_right = width - 4.0

        if not self._rows:
            painter.setPen(QColor(muted))
            painter.drawText(
                QRectF(0, 0, width, height),
                Qt.AlignmentFlag.AlignCenter,
                "还没有采集任务",
            )
            painter.end()
            return

        rows = self._rows
        # 行高在 34~56 之间自适应，并把整块列表垂直居中：
        # 卡片被拉高时行距跟着变松，不会挤在顶部、剩一大片空底。
        row_h = max(34.0, min(56.0, height / max(1, len(rows))))
        offset = max(2.0, (height - row_h * len(rows)) / 2.0)
        metrics = QFontMetrics(body_font)
        for index, (keywords, status, total, created) in enumerate(rows):
            top = offset + index * row_h
            center_y = top + row_h / 2.0
            dot_color = self._colors.get(status, muted)

            if index < len(rows) - 1:
                painter.setPen(QPen(QColor(theme.color("divider")), 1))
                painter.drawLine(0, int(top + row_h), int(width), int(top + row_h))

            # 状态胶囊：比一个圆点更有信息量，一列排下来也形成色带
            pill_text = _STATUS_LABEL.get(status, status)
            pill_w, pill_h = 54.0, 18.0
            pill = QRectF(2.0, center_y - pill_h / 2.0, pill_w, pill_h)
            pill_tone = QColor(dot_color)
            if theme.is_dark():
                pill_tone = _mute(pill_tone, 0.55)
            pill_fill = _mix(QColor(theme.color("card")), pill_tone, 0.5)
            pill_fill.setAlpha(190 if theme.is_dark() else 120)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pill_fill)
            painter.drawRoundedRect(pill, 9.0, 9.0)
            pill_font = _scaled_font(self.font(), -2)
            pill_font.setBold(True)
            painter.setFont(pill_font)
            painter.setPen(QColor(pill_tone))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, pill_text)

            # 关键词（超长省略）
            painter.setFont(body_font)
            painter.setPen(QColor(subtext))
            available = count_right - 96
            label = metrics.elidedText(keywords, Qt.TextElideMode.ElideRight, int(available))
            painter.drawText(
                QRectF(64, top, available, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )

            # 条数
            painter.setFont(bold_font)
            painter.setPen(QColor(text))
            painter.drawText(
                QRectF(count_right - 60, top, 60, row_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(total),
            )

            # 时间
            painter.setFont(header_font)
            painter.setPen(QColor(muted))
            painter.drawText(
                QRectF(time_right - 104, top, 104, row_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                _short_time(created),
            )
        painter.end()


class _TrendChart(QWidget):
    """近 7 天折线图：视频 / 关键词 / 私信三条平滑曲线 + 面积渐变。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._days: List[Tuple[str, int, int, int]] = []
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_days(self, days: Sequence[Tuple[str, int, int, int]]) -> None:
        self._days = list(days)
        self.update()

    @staticmethod
    def _line(points: Sequence[Tuple[float, float]]) -> QPainterPath:
        path = QPainterPath()
        if not points:
            return path
        path.moveTo(points[0][0], points[0][1])
        for x, y in points[1:]:
            path.lineTo(x, y)
        return path

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = float(self.width())
        height = float(self.height())
        if not self._days:
            painter.setPen(QColor(theme.color("muted")))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无数据")
            painter.end()
            return

        left, right, top, bottom = 30.0, 12.0, 16.0, 26.0
        plot_h = max(20.0, height - top - bottom)
        plot_w = max(40.0, width - left - right)
        max_value = max(max(v, c, s) for _d, v, c, s in self._days) or 1
        max_value = max(4, max_value)
        step = plot_w / max(1, len(self._days) - 1)

        small = QFont(painter.font())
        small.setPixelSize(9)
        grid_pen = QPen(QColor(theme.color("divider")), 1)
        for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
            y = top + plot_h * (1.0 - ratio)
            painter.setPen(grid_pen)
            painter.drawLine(int(left), int(y), int(width - right), int(y))
            painter.setFont(small)
            painter.setPen(QColor(theme.color("muted")))
            painter.drawText(
                QRectF(2.0, y - 8.0, left - 8.0, 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(int(max_value * ratio)),
            )

        series = (
            ("视频", 1, theme.color("accent")),
            ("关键词", 2, theme.color("success")),
            ("私信", 3, theme.color("warning")),
        )
        paths = []
        for label, field, color_text in series:
            points = []
            for index, day in enumerate(self._days):
                x = left + index * step
                value = day[field]
                y = top + plot_h * (1.0 - (value / float(max_value) if max_value else 0))
                points.append((x, y))
            paths.append((label, color_text, points, self._line(points)))

        # B 原稿只给「视频」一条面积渐变，其余两条只画线，避免三条叠色发脏。
        if paths:
            points = paths[0][2]
            area = QPainterPath(paths[0][3])
            area.lineTo(points[-1][0], top + plot_h)
            area.lineTo(points[0][0], top + plot_h)
            area.closeSubpath()
            fill = QColor(theme.color("accent"))
            fill.setAlpha(26)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(area)

        for index, (_label, color_text, points, path) in enumerate(paths):
            pen = QPen(QColor(color_text), 2.0 if index == 0 else 1.7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            radius = 3.0 if index == 0 else 2.2
            outline = 2.0 if index == 0 else 1.6
            point_pen = QPen(QColor(color_text), outline)
            point_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(point_pen)
            painter.setBrush(QColor(theme.color("bg")))
            for x, y in points:
                painter.drawEllipse(
                    QRectF(x - radius, y - radius, radius * 2, radius * 2)
                )

        painter.setFont(small)
        painter.setPen(QColor(theme.color("muted")))
        for index, day in enumerate(self._days):
            x = left + index * step
            painter.drawText(
                QRectF(x - 22.0, height - bottom + 4.0, 44.0, bottom - 2.0),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                day[0],
            )

        metrics = QFontMetrics(small)
        legend_gap = 10
        legend_widths = [6 + 4 + metrics.horizontalAdvance(label) for label, _f, _c in series]
        legend_x = width - right - sum(legend_widths) - legend_gap * 2
        for label, _field, color_text in series:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color_text))
            painter.drawEllipse(QRectF(legend_x, 8.0, 6.0, 6.0))
            painter.setPen(QColor(theme.color("muted")))
            painter.drawText(
                QRectF(legend_x + 10.0, 0.0, 60.0, 16.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            legend_x += 6 + 4 + metrics.horizontalAdvance(label) + legend_gap
        painter.end()


def _compact_number(value: int) -> str:
    """按钮与提示里用的紧凑数字：满万折成「万」，否则带千分位。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "0"
    if number >= 10000:
        text = "{:.1f}".format(number / 10000.0)
        return (text[:-2] if text.endswith(".0") else text) + "万"
    return "{:,}".format(number)


def _backup_when(iso_text: str) -> str:
    """ISO 时间 → 「今天 08:30」/「昨天 08:30」/「11-28 08:30」；解析不了返回空串。"""
    try:
        moment = datetime.fromisoformat(str(iso_text))
    except (TypeError, ValueError):
        return ""
    days = (datetime.now().date() - moment.date()).days
    if days == 0:
        return "今天 " + moment.strftime("%H:%M")
    if days == 1:
        return "昨天 " + moment.strftime("%H:%M")
    return moment.strftime("%m-%d %H:%M")


def _compact_size(value) -> str:
    """字节数 → 「4.2 MB」。没记录时给「—」，不假装知道。"""
    try:
        size = int(value)
    except (TypeError, ValueError):
        return "—"
    if size <= 0:
        return "—"
    if size >= 1024 ** 3:
        return "{:.1f} GB".format(size / float(1024 ** 3))
    if size >= 1024 ** 2:
        return "{:.1f} MB".format(size / float(1024 ** 2))
    return "{:.0f} KB".format(size / 1024.0)


class OverviewPage(QWidget):
    """概览页：账号、采集、私信、养号的当日与近 7 天状态。"""
    #: 备份统计只看用户能感知的业务表。accounts / app_settings 不计：
    #: 加个账号或改个开关，不该让用户以为「有一条新数据等着备份」。
    BACKUP_COUNT_TABLES = (
        "videos", "comments", "private_message_targets",
        "private_message_attempts", "auto_reply_records",
        "nurture_runs", "nurture_events",
    )
    BACKUP_TABLE_LABELS = {
        "videos": "视频",
        "comments": "评论",
        "private_message_targets": "私信目标",
        "private_message_attempts": "私信记录",
        "auto_reply_records": "自动回复",
        "nurture_runs": "养号记录",
        "nurture_events": "养号事件",
    }

    # 备份/恢复都涉及磁盘读写与数据库替换，页面只发信号，实际动作交给主窗口做。
    backup_requested = Signal()
    restore_requested = Signal()

    #: 备份状态缓存秒数。整页每 5 秒重算一次，而 9 张表的 count(*) 实测要 30ms，
    #: 跟着一起跑等于每 5 秒白扫一遍库；条数变化远没这么快，60 秒足够。
    BACKUP_CACHE_SECONDS = 60.0

    #: 中间区右列：折线图固定高度，卡片高度由它决定；剩下的竖直空间留给
    #: 「数据备份」卡（原来折线图会被 stretch 撑到卡片四五百高，大半是空白）。
    TREND_CHART_HEIGHT = 158
    TREND_CARD_HEIGHT = 206

    def __init__(self, database=None, parent=None):
        super().__init__(parent)
        self._backup_cache = None
        self._backup_at = 0.0
        self._backup_tone = None
        # 备份卡的四个指标块：key → (数值标签, 标题标签)
        self._backup_values: dict = {}
        self._backup_captions: dict = {}
        # 已应用过的调色板：没变就不再重设整页样式
        self._theme_signature = None
        self.setObjectName("overviewPage")
        self._db = database
        self._bg_color = theme.color("bg")
        self._kpi_values: dict = {}
        self._kpi_cards: List[QFrame] = []
        self._task_rows: List[Tuple[str, str, int, str]] = []
        self._queue_values: dict = {}
        self._risk_values: dict = {}

        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 12, 18, 12)
        self.body.setSpacing(11)

        self._build_header()
        self._build_account()
        self._build_kpis()
        self._build_middle()
        self._build_footer()

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

        self.refresh()

    # ---------------------------------------------------------------- 布局
    def _card_head(self, title: str, note: str = "", kind: str = "list", note_right: bool = False) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)
        row.addWidget(CardGlyph(kind))
        title_label = QLabel(title)
        title_label.setObjectName("cardTitle")
        row.addWidget(title_label)
        if note and note_right:
            row.addStretch(1)
        if note:
            note_label = QLabel(note)
            note_label.setObjectName("cardNote")
            row.addWidget(note_label)
        if not note_right:
            row.addStretch(1)
        return row

    def _build_header(self) -> None:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        title = QLabel("概览")
        title.setObjectName("pageTitle")
        title.setFixedWidth(58)
        title.setFixedHeight(30)
        row.addWidget(title)
        subtitle = QLabel("工作台 · 数据每 5 秒刷新")
        subtitle.setObjectName("pageSubtitle")
        row.addWidget(subtitle)
        row.addStretch(1)
        self._subtitle = QLabel("")
        self._subtitle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row.addWidget(self._subtitle)
        self._live_pill = QFrame()
        self._live_pill.setObjectName("livePill")
        self._live_pill.setFixedHeight(24)
        live_layout = QHBoxLayout(self._live_pill)
        live_layout.setContentsMargins(9, 0, 9, 0)
        live_layout.setSpacing(5)
        self._dot = QLabel("●")
        live_layout.addWidget(self._dot)
        self._updated = QLabel("")
        live_layout.addWidget(self._updated)
        row.addWidget(self._live_pill)
        header = QWidget()
        header.setStyleSheet("background:transparent;")
        header.setFixedHeight(34)
        header.setLayout(row)
        self.body.addWidget(header)

    def _build_account(self) -> None:
        """账号条：账号名、卡类型、有效期、检查更新集中放在概览页顶部。

        这组信息原来挂在侧边栏底部，位置低、字号小，有效期快到期时不显眼。
        挪到概览页后成为页面第一眼能看到的一行，更新按钮也跟着放到手边。
        """
        strip = _Card()
        strip.setObjectName("accountStrip")
        strip.setFixedHeight(76)
        lay = QHBoxLayout(strip)
        lay.setContentsMargins(16, 12, 14, 12)
        lay.setSpacing(13)

        # 圆形头像块：账号条左侧给个视觉锚点，比一个 8px 圆点更像"个人信息"
        self._acct_avatar = QLabel()
        self._acct_avatar.setFixedSize(40, 40)
        self._acct_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._acct_avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(4)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        self.account_name_label = QLabel("未登录")
        name_row.addWidget(self.account_name_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.plan_label = QLabel("")
        self.plan_label.setVisible(False)
        name_row.addWidget(self.plan_label, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        info.addLayout(name_row)

        self.user_expire_label = QLabel("")
        info.addWidget(self.user_expire_label)

        lay.addLayout(info, 1)

        # 备份/恢复已下沉到「数据备份」独立卡片（见 _build_backup_card）：
        # 账号条只留身份与更新，不再挤两行状态字和两个按钮。
        self.check_update_btn = QPushButton("检查更新")
        self.check_update_btn.setObjectName("checkUpdateButton")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.setFixedSize(104, 34)
        lay.addWidget(self.check_update_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._account_card = strip
        self.body.addWidget(strip)

    def _kpi_card(self, key: str, caption: str, icon_name: str) -> QFrame:
        card = _Card()
        card._is_kpi = True
        card.setFixedHeight(120)
        inner = QVBoxLayout(card)
        inner.setContentsMargins(13, 12, 13, 11)
        inner.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(0)
        caption_label = QLabel(caption)
        icon_label = QLabel("")
        icon_label.setFixedSize(28, 28)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(caption_label)
        top.addStretch(1)
        top.addWidget(icon_label)
        inner.addLayout(top)
        value_label = QLabel("—")
        inner.addWidget(value_label)
        inner.addStretch(1)
        accent = QLabel(card)
        accent.hide()
        inner.addStretch(0)
        card._caption = caption_label  # type: ignore[attr-defined]
        card._value = value_label  # type: ignore[attr-defined]
        card._accent = accent  # type: ignore[attr-defined]
        card._icon = icon_label  # type: ignore[attr-defined]
        card._icon_name = icon_name  # type: ignore[attr-defined]
        self._kpi_values[key] = value_label
        return card

    def _build_kpis(self) -> None:
        grid = QGridLayout()
        grid.setSpacing(9)
        cards = [
            ("accounts", "有效账号", "success", "accounts"),
            ("videos", "今日视频", "accent", "videos"),
            ("keywords", "已搜关键词", "warning", "keywords"),
            ("sent", "今日私信", "accent", "sent"),
            ("templates", "私信模板", "success", "templates"),
            ("nurture", "今日养号", "warning", "nurture"),
        ]
        for column, (key, caption, tone, icon_name) in enumerate(cards):
            card = self._kpi_card(key, caption, icon_name)
            card._tone = tone  # type: ignore[attr-defined]
            grid.addWidget(card, 0, column)
            grid.setColumnStretch(column, 1)
            self._kpi_cards.append(card)
        widget = QWidget()
        widget.setFixedHeight(138)
        widget.setLayout(grid)
        self.body.addWidget(widget)

    def _build_middle(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)

        tasks_card = _Card()
        tasks_layout = QVBoxLayout(tasks_card)
        tasks_layout.setContentsMargins(16, 12, 16, 12)
        tasks_layout.setSpacing(6)
        tasks_layout.addLayout(
            self._card_head("最近采集任务", "最近 %d 条" % MAX_RECENT_TASKS, "list")
        )
        self._task_table = _TaskTable()
        tasks_layout.addWidget(self._task_table)
        row.addWidget(tasks_card, 5)

        trend_card = _Card()
        trend_layout = QVBoxLayout(trend_card)
        trend_layout.setContentsMargins(16, 12, 16, 10)
        trend_layout.setSpacing(4)
        trend_head = QHBoxLayout()
        trend_head.setContentsMargins(0, 0, 0, 0)
        trend_head.setSpacing(7)
        trend_head.addWidget(CardGlyph("chart"))
        self._trend_caption = QLabel("近 7 天")
        self._trend_caption.setObjectName("cardTitle")
        trend_head.addWidget(self._trend_caption)
        trend_head.addStretch(1)
        trend_layout.addLayout(trend_head)
        self._trend = _TrendChart()
        # 原来靠上下 stretch 把卡片撑到四五百像素、折线图只居中占 176，大半是空白。
        # 这里压成固定高度，把省下的竖直空间让给下面的「数据备份」卡。
        self._trend.setFixedHeight(self.TREND_CHART_HEIGHT)
        trend_layout.addWidget(self._trend)
        trend_card.setFixedHeight(self.TREND_CARD_HEIGHT)

        # 右列竖向两块：近 7 天（固定矮）+ 数据备份（占剩余高度）
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(12)
        right.addWidget(trend_card, 0)
        right.addWidget(self._build_backup_card(), 1)
        right_host = QWidget()
        right_host.setStyleSheet("background:transparent;")
        right_host.setLayout(right)
        row.addWidget(right_host, 4)

        self._tasks_card = tasks_card  # type: ignore[attr-defined]
        self._trend_card = trend_card  # type: ignore[attr-defined]
        self._middle_widget = QWidget()
        self._middle_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._middle_widget.setMaximumHeight(500)
        self._middle_widget.setStyleSheet("background:transparent;")
        self._middle_widget.setLayout(row)
        # 中间区吸收窗口剩余高度：任务表和趋势图跟着拉高，
        # 避免页面底部留一大块空白（原来靠末尾 stretch 顶住，窗口一高就露白）。
        self.body.addWidget(self._middle_widget, 1)

    def _build_backup_card(self) -> "_Card":
        """数据备份卡：把备份拆成四个独立指标 + 明细 + 路径 + 两个按钮。

        原来这些信息挤在账号条右侧的两行小字里，看不出「上次何时备的、之后
        新增多少、包有多大」。拆开之后每项都有固定位置，扫一眼就知道该不该备。
        """
        card = _Card()
        card.setObjectName("backupCard")
        card.setMinimumHeight(150)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(7)

        # 标题行：图标 + 标题 + 状态胶囊（按钮下沉到底行，不跟标题抢注意力）
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        head.addWidget(CardGlyph("box"))
        title = QLabel("数据备份")
        title.setObjectName("cardTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.backup_state_pill = PillBadge("未备份", "neutral")
        head.addWidget(self.backup_state_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        # 指标行：四等分，跟「待处理队列」同一套节奏
        metrics = QHBoxLayout()
        metrics.setContentsMargins(0, 2, 0, 2)
        metrics.setSpacing(12)
        for index, (key, caption) in enumerate((
            ("last", "上次备份"),
            ("new", "待备份新增"),
            ("total", "数据总量"),
            ("size", "备份包"),
        )):
            if index:
                divider = QFrame()
                divider.setObjectName("metricDivider")
                divider.setFixedSize(1, 32)
                metrics.addWidget(divider)
            box = QVBoxLayout()
            box.setSpacing(2)
            value = QLabel("—")
            label = QLabel(caption)
            box.addWidget(value)
            box.addWidget(label)
            metrics.addLayout(box, 1)
            self._backup_values[key] = value
            self._backup_captions[key] = label
        layout.addLayout(metrics)

        # 分表明细：收进一个浅色 info 条，兼作指标区与操作区的视觉分隔，
        # 让「视频 / 评论 / 私信 / 养号」从一行灰字变成一个清晰的信息块。
        self._backup_detail_bar = QFrame()
        self._backup_detail_bar.setObjectName("backupDetailBar")
        detail_layout = QHBoxLayout(self._backup_detail_bar)
        detail_layout.setContentsMargins(10, 5, 10, 5)
        detail_layout.setSpacing(0)
        self.backup_detail_label = QLabel("还没有备份过")
        detail_layout.addWidget(self.backup_detail_label)
        detail_layout.addStretch(1)
        layout.addWidget(self._backup_detail_bar)

        # 底行：文件名在左，两个按钮在右
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        self.backup_path_label = _ElidedLabel()
        footer.addWidget(self.backup_path_label, 1)
        self.backup_btn = QPushButton("备份数据")
        self.backup_btn.setObjectName("dataActionButton")
        self.backup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.backup_btn.setFixedHeight(28)
        self.backup_btn.setToolTip("导出数据库、头像与账号配置，换电脑后可用于恢复")
        self.backup_btn.clicked.connect(self.backup_requested.emit)
        footer.addWidget(self.backup_btn)
        self.restore_btn = QPushButton("恢复数据")
        self.restore_btn.setObjectName("dataActionButton")
        self.restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.restore_btn.setFixedHeight(28)
        self.restore_btn.setToolTip("从备份文件恢复；账号登录态需重新登录")
        self.restore_btn.clicked.connect(self.restore_requested.emit)
        footer.addWidget(self.restore_btn)
        layout.addLayout(footer)
        return card

    def _build_footer(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)

        queue_card = _Card()
        queue_layout = QVBoxLayout(queue_card)
        queue_layout.setContentsMargins(16, 11, 16, 11)
        queue_layout.setSpacing(7)
        queue_layout.addLayout(self._card_head("待处理队列", "实时计数", "box", note_right=True))
        queue_metrics = QHBoxLayout()
        queue_metrics.setSpacing(10)
        for index, (key, caption) in enumerate((
            ("comment_queue", "评论队列待采"),
            ("targets", "私信待发送"),
            ("failed", "私信失败"),
            ("template_lines", "模板消息"),
        )):
            if index:
                divider = QFrame()
                divider.setObjectName("metricDivider")
                divider.setFixedSize(1, 34)
                queue_metrics.addWidget(divider)
            box = QVBoxLayout()
            box.setSpacing(0)
            value = QLabel("—")
            label = QLabel(caption)
            box.addWidget(value)
            box.addWidget(label)
            queue_metrics.addLayout(box, 1)
            self._queue_values[key] = value
            self._queue_values[key + "_label"] = label
        queue_layout.addLayout(queue_metrics)
        row.addWidget(queue_card, 3)

        risk_card = _Card()
        risk_layout = QVBoxLayout(risk_card)
        risk_layout.setContentsMargins(16, 11, 16, 11)
        risk_layout.setSpacing(7)
        risk_layout.addLayout(self._card_head("今日风险", "账号健康", "user", note_right=True))
        risk_metrics = QHBoxLayout()
        risk_metrics.setSpacing(10)
        for index, (key, caption) in enumerate((
            ("incidents", "今日验证"),
            ("open", "未解决"),
            ("auto_solve", "自动验证"),
            ("pending_human", "私信待人工"),
        )):
            if index:
                divider = QFrame()
                divider.setObjectName("metricDivider")
                divider.setFixedSize(1, 34)
                risk_metrics.addWidget(divider)
            box = QVBoxLayout()
            box.setSpacing(0)
            value = QLabel("—")
            label = QLabel(caption)
            box.addWidget(value)
            box.addWidget(label)
            risk_metrics.addLayout(box, 1)
            self._risk_values[key] = value
            self._risk_values[key + "_label"] = label
        risk_layout.addLayout(risk_metrics)
        row.addWidget(risk_card, 2)

        footer = QWidget()
        footer.setStyleSheet("background:transparent;")
        footer.setFixedHeight(118)
        footer.setLayout(row)
        self.body.addWidget(footer)

    # ---------------------------------------------------------------- 主题
    def _apply_theme(self) -> None:
        # 刷新定时器每 5 秒调一次，但配色只有切主题才会变。这里给整页重设十几处
        # 样式表、还要重画 6 个 KPI 图标位图（实测 13~14ms，且会连带触发
        # 布局重算）。调色板没变就直接返回。
        signature = theme.palette()
        if signature == self._theme_signature:
            return
        self._theme_signature = signature
        self._bg_color = theme.color("bg")
        card = theme.color("card")
        border = theme.color("card_border")
        text = theme.color("text")
        muted = theme.color("muted")
        subtext = theme.color("subtext")

        self.update()
        for widget in self.findChildren(_Card):
            widget.set_colors(card, border)

        self._subtitle.setStyleSheet(
            "background:transparent;color:%s;font-size:11.5px;" % muted
        )
        accent = theme.color("accent")
        self._live_pill.setStyleSheet(
            "QFrame#livePill{background:%s;border-radius:11px;}"
            % theme.color("accent_soft")
        )
        self._dot.setStyleSheet(
            "background:transparent;color:%s;font-size:10px;" % accent
        )
        self._updated.setStyleSheet(
            "background:transparent;color:%s;font-size:10.5px;font-weight:600;" % accent
        )
        self._trend_caption.setStyleSheet(
            "background:transparent;color:%s;font-size:13px;font-weight:700;" % text
        )
        self._apply_account_styles(text, muted, subtext)

        for card_widget in self._kpi_cards:
            card_widget._caption.setStyleSheet(
                "background:transparent;color:%s;font-size:11px;" % muted
            )
            card_widget._value.setStyleSheet(
                "background:transparent;color:%s;font-size:28px;font-weight:700;" % text
            )
            # 图标块跟着自己的语义色走，六张卡不再统一一片蓝
            tone = getattr(card_widget, "_tone", "accent")
            tone_color = QColor(theme.color(tone))
            icon_color = theme.color(tone)
            if theme.is_dark():
                tone_color = _mute(tone_color, 0.5, 0.05)
                icon_color = _mute(QColor(theme.color(tone)), 0.72, 0.12).name()
                chip = _mix(QColor(theme.color("card")), tone_color, 0.5)
                chip.setAlpha(170)
            else:
                chip = _mix(QColor(theme.color("card")), tone_color, 0.16)
                chip.setAlpha(60)
            card_widget._icon.setStyleSheet(
                "background:rgba(%d,%d,%d,%d);border-radius:10px;"
                % (chip.red(), chip.green(), chip.blue(), chip.alpha())
            )
            card_widget._icon.setPixmap(
                _kpi_icon(card_widget._icon_name, icon_color, 17)
            )
            card_widget._accent_color = QColor(theme.color(tone))
            card_widget.update()

        for key, label in self._queue_values.items():
            if key.endswith("_label"):
                label.setStyleSheet("background:transparent;color:%s;font-size:11px;" % muted)
            else:
                label.setStyleSheet(
                    "background:transparent;color:%s;font-size:24px;font-weight:700;"
                    % theme.color("accent")
                )
        for key, label in self._risk_values.items():
            if key.endswith("_label"):
                label.setStyleSheet("background:transparent;color:%s;font-size:11px;" % muted)
            else:
                color = theme.color("accent")
                if key == "open":
                    color = theme.color("danger")
                elif key == "auto_solve":
                    color = theme.color("success")
                if theme.is_dark():
                    # 深色下 22px 亮绿/亮红是整页最抢眼的东西，压到和 KPI 图标同一档
                    color = _mute(QColor(color), 0.45, 0.02).name()
                label.setStyleSheet(
                    "background:transparent;color:%s;font-size:22px;font-weight:700;" % color
                )

        self._task_table.set_rows(self._task_rows, self._status_colors())

    def _apply_account_styles(self, text: str, muted: str, subtext: str) -> None:
        """账号条按主题与卡类型上色：卡类型决定标签色调，剩余天数决定提醒强度。"""
        dark = theme.is_dark()
        accent = theme.color("accent")
        name = self.account_name_label.text().strip()
        logged_in = bool(name) and name != "未登录"
        # 头像块用强调色淡底 + 线性图标；未登录时整体转灰
        avatar = QColor(accent if logged_in else muted)
        avatar.setAlpha(52 if dark else 38)
        self._acct_avatar.setStyleSheet(
            "background:rgba(%d,%d,%d,%d);border-radius:20px;"
            % (avatar.red(), avatar.green(), avatar.blue(), avatar.alpha())
        )
        self._acct_avatar.setPixmap(
            _kpi_icon("accounts", accent if logged_in else muted, 19)
        )
        self._account_card.set_tint(QColor(accent if logged_in else muted))
        self.account_name_label.setStyleSheet(
            "background:transparent;color:%s;font-size:15px;font-weight:600;" % text
        )

        expire_text = self.user_expire_label.text().strip()
        has_expire = bool(expire_text)
        self.user_expire_label.setVisible(has_expire)
        if has_expire:
            expiring = "剩余" in expire_text
            self.user_expire_label.setStyleSheet(
                "background:transparent;color:%s;font-size:11.5px;font-weight:%s;"
                % (
                    theme.color("warning") if expiring else muted,
                    "600" if expiring else "400",
                )
            )

        plan_text = self.plan_label.text().strip()
        if plan_text:
            tone = {
                "天卡": "danger",
                "周卡": "warning",
                "月卡": "accent",
                "半年卡": "success",
                "年卡": "success",
            }.get(plan_text, "accent")
            plan_color = theme.color(tone)
            tint = QColor(plan_color)
            alpha = 46 if dark else 30
            self.plan_label.setStyleSheet(
                "background:rgba(%d,%d,%d,%d);color:%s;font-size:10.5px;"
                "padding:2px 9px;border-radius:8px;font-weight:600;"
                % (tint.red(), tint.green(), tint.blue(), alpha, plan_color)
            )
            self.plan_label.setVisible(True)
        else:
            self.plan_label.setStyleSheet("background:transparent;")
            self.plan_label.setVisible(False)

        # 主按钮做实心强调色，和左侧淡色信息区形成主次对比
        accent_color = QColor(theme.color("accent"))
        hover_color = accent_color.lighter(112) if dark else accent_color.darker(110)
        pressed_color = accent_color.darker(118)
        self.check_update_btn.setStyleSheet(
            "QPushButton#checkUpdateButton{background:%s;color:#ffffff;"
            "border:0;border-radius:9px;font-size:12px;font-weight:600;}"
            "QPushButton#checkUpdateButton:hover{background:%s;}"
            "QPushButton#checkUpdateButton:pressed{background:%s;}"
            "QPushButton#checkUpdateButton:disabled{background:%s;color:%s;}"
            % (
                accent_color.name(),
                hover_color.name(),
                pressed_color.name(),
                theme.color("accent_soft"),
                muted,
            )
        )

        # 备份/恢复按钮的默认态；强调配色在 _apply_backup_labels 里按状态重上。
        self._style_data_button(self.backup_btn, primary=True)
        self._style_data_button(self.restore_btn)
        self._backup_tone = None

    def _style_data_button(self, button: QPushButton, primary: bool = False) -> None:
        """备份/恢复按钮样式。「备份数据」是日常主动作用实心主按钮，
        「恢复数据」是低频被动作用描边次按钮，一眼分清主次。"""
        accent = theme.color("accent")
        accent_soft = theme.color("accent_soft")
        if primary:
            hover = QColor(accent).darker(108).name()
            pressed = QColor(accent).darker(122).name()
            button.setStyleSheet(
                "QPushButton#dataActionButton{background:%s;color:#ffffff;"
                "border:1px solid %s;border-radius:9px;font-size:12px;"
                "font-weight:600;padding:0 12px;}"
                "QPushButton#dataActionButton:hover{background:%s;border-color:%s;}"
                "QPushButton#dataActionButton:pressed{background:%s;}"
                "QPushButton#dataActionButton:disabled{background:%s;color:%s;border-color:%s;}"
                % (
                    accent, accent, hover, hover, pressed,
                    accent_soft, theme.color("muted"), theme.color("card_border"),
                )
            )
        else:
            button.setStyleSheet(
                "QPushButton#dataActionButton{background:transparent;color:%s;"
                "border:1px solid %s;border-radius:9px;font-size:12px;padding:0 12px;}"
                "QPushButton#dataActionButton:hover{background:%s;border-color:%s;}"
                "QPushButton#dataActionButton:pressed{background:%s;}"
                "QPushButton#dataActionButton:disabled{color:%s;border-color:%s;}"
                % (
                    theme.color("text"),
                    theme.color("card_border"),
                    accent_soft,
                    accent,
                    accent_soft,
                    theme.color("muted"),
                    theme.color("card_border"),
                )
            )

    def refresh_theme(self) -> None:
        self._apply_theme()
        # _apply_theme 会把两个按钮重刷成默认样式，强调态要靠这里补回来。
        self.refresh_backup_state(force=True)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        rect = self.rect()
        # 竖向渐变打底：纯色在大屏上太平，渐变把上下拉出一点层次
        base = QColor(self._bg_color)
        grad = QLinearGradient(0.0, 0.0, 0.0, float(rect.height()))
        if theme.is_dark():
            grad.setColorAt(0.0, base.lighter(132))
            grad.setColorAt(0.55, base)
            grad.setColorAt(1.0, base.darker(115))
        else:
            grad.setColorAt(0.0, base.lighter(104))
            grad.setColorAt(0.55, base)
            grad.setColorAt(1.0, base.darker(103))
        painter.fillRect(rect, QBrush(grad))
        # 右上角柔光：给页面一个光源方向，卡片阴影才不显得贴在纯色板上
        accent = QColor(theme.color("accent"))
        accent.setAlpha(30 if theme.is_dark() else 34)
        glow = QRadialGradient(
            float(rect.width()) * 0.78, 0.0, float(rect.width()) * 0.62
        )
        glow.setColorAt(0.0, accent)
        fade = QColor(accent)
        fade.setAlpha(0)
        glow.setColorAt(1.0, fade)
        painter.fillRect(rect, QBrush(glow))
        painter.end()
        super().paintEvent(event)

    def set_database(self, db) -> None:
        self._db = db
        self.refresh()

    # ---------------------------------------------------------------- 数据
    def _on_tick(self) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        self._apply_theme()
        now = datetime.now(timezone.utc)
        self._subtitle.setText(datetime.now().strftime("%Y-%m-%d"))
        self._updated.setText("更新于 " + datetime.now().strftime("%H:%M:%S"))
        # 整页刷新是七八个只读查询，合并到同一条连接上：本机单次打开连接要
        # 24~43ms，不复用的话光开连接就两百多毫秒（实测把 5 秒一次的刷新拖到
        # 400ms 以上，能明显看到顿一下）。
        session = self._db.session() if self._db is not None else nullcontext()
        with session:
            self._fill_tasks()
            self._fill_kpi(now)
            self._fill_trend(now)
            self._fill_queues()
            self._fill_risk(now)
        self.refresh_backup_state()

    def refresh_backup_state(self, force: bool = False) -> None:
        """把备份状态填进「数据备份」卡的四个指标块。

        依据是上次导出时落库的 manifest 摘要（时间 + 各表条数 + 包大小），
        与当前条数相减即「上次备份后新增了多少」。没有摘要就是从未备份过。

        整页每 5 秒重算一次，而 9 张表的 count(*) 实测要 30ms：结果按
        BACKUP_CACHE_SECONDS 缓存，且只在文案/配色真正变化时才碰控件。
        """
        if self._db is None or not self._backup_values:
            return
        now = time.monotonic()
        cached = self._backup_cache
        if not force and cached is not None and now - self._backup_at < self.BACKUP_CACHE_SECONDS:
            snapshot = cached
        else:
            snapshot = self._compute_backup_state()
            self._backup_cache = snapshot
            self._backup_at = now

        self.backup_state_pill.set_text(snapshot["state"])
        for key in ("last", "new", "total", "size"):
            label = self._backup_values.get(key)
            text = snapshot.get(key) or "—"
            if label is not None and label.text() != text:
                label.setText(text)
        if self.backup_detail_label.text() != snapshot["detail"]:
            self.backup_detail_label.setText(snapshot["detail"])
        if self.backup_path_label.full_text != snapshot["path"]:
            self.backup_path_label.setText(snapshot["path"])
        tip = snapshot["tip"]
        if self.backup_path_label.toolTip() != tip:
            self.backup_path_label.setToolTip(tip)
            self.backup_state_pill.setToolTip(tip)
            for label in self._backup_values.values():
                label.setToolTip(tip)
        tone = snapshot["tone"]
        if tone != self._backup_tone or force:
            self._apply_backup_labels(tone)
            self._backup_tone = tone

    def _apply_backup_labels(self, tone: str) -> None:
        """备份卡配色：状态胶囊按语义换语气，四列数值统一正文色、
        「待备份新增」在有待备份时用强调色；明细收进浅色 info 条。

        主题切换后靠 refresh_backup_state(force=True) 再走一遍（缓存签名挡住
        了重复刷新，这里不能省）。
        """
        pill_tone = {"accent": "info", "success": "ok", "muted": "neutral"}.get(
            tone, "neutral"
        )
        self.backup_state_pill.set_tone(pill_tone)
        self.backup_state_pill.refresh_theme()
        subtext = theme.color("subtext")
        for key, label in self._backup_values.items():
            # 「待备份新增」在有待备份时用强调色，其余三列统一正文色，
            # 让用户一眼定位「还要不要再备一份」这个关键数字。
            color = (
                theme.color("accent")
                if key == "new" and tone == "accent"
                else theme.color("text")
            )
            label.setStyleSheet(
                "background:transparent;color:%s;font-size:17px;font-weight:600;"
                % color
            )
        for label in self._backup_captions.values():
            label.setStyleSheet(
                "background:transparent;color:%s;font-size:11px;" % subtext
            )
        self._backup_detail_bar.setStyleSheet(
            "QFrame#backupDetailBar{background:%s;border:none;border-radius:8px;}"
            % theme.color("accent_soft")
        )
        self.backup_detail_label.setStyleSheet(
            "background:transparent;color:%s;font-size:11px;" % subtext
        )
        self.backup_path_label.setStyleSheet(
            "background:transparent;color:%s;font-size:11px;" % subtext
        )
        self._style_data_button(self.backup_btn, primary=True)
        self._style_data_button(self.restore_btn)

    def _compute_backup_state(self) -> dict:
        """算出备份卡要显示的整份快照。"""
        try:
            last_at = str(self._db.get_setting("backup.last_at", "") or "")
            last_path = str(self._db.get_setting("backup.last_path", "") or "")
            last_size = self._db.get_setting("backup.last_size", "") or ""
            raw = str(self._db.get_setting("backup.last_counts", "") or "")
        except Exception:  # noqa: BLE001 - 读不到摘要就按未备份显示
            last_at, last_path, last_size, raw = "", "", "", ""
        try:
            last_counts = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            last_counts = {}
        if not isinstance(last_counts, dict):
            last_counts = {}

        current = current_counts(Path(self._db.path))
        total_now = sum(
            max(0, int(current.get(table) or 0)) for table in self.BACKUP_COUNT_TABLES
        )
        # 分表明细固定顺序、固定四项：数字变化时标签不会跳来跳去
        detail = " · ".join(
            "{} {}".format(self.BACKUP_TABLE_LABELS.get(table, table),
                           _compact_number(int(current.get(table) or 0)))
            for table in ("videos", "comments", "private_message_attempts", "nurture_runs")
        ) or "暂无数据"

        if not last_at or not last_counts:
            return {
                "state": "未备份",
                "tone": "muted",
                "last": "从未备份",
                "new": "—",
                "total": _compact_number(total_now),
                "size": "—",
                "detail": detail,
                "path": "还没有备份过，点右侧「备份数据」导出第一份",
                "tip": "还没有备份过。\n\n导出数据库、头像与账号配置，换电脑后可用于恢复。\n\n"
                       "账号登录态用 Windows DPAPI 加密，换电脑后需要重新登录。",
            }

        changes = []
        total_delta = 0
        for table in self.BACKUP_COUNT_TABLES:
            before = int(last_counts.get(table) or 0)
            now = int(current.get(table, before) or 0)
            delta = now - before
            if delta:
                changes.append((delta, self.BACKUP_TABLE_LABELS.get(table, table)))
                total_delta += delta

        when = _backup_when(last_at) or "上次"
        if total_delta > 0:
            state, tone = "有新的可备份", "accent"
        elif total_delta == 0:
            state, tone = "已备份", "success"
        else:
            state, tone = "有变动", "muted"

        exists = bool(last_path) and Path(last_path).is_file()
        tips = ["上次备份：" + when]
        if last_path:
            tips.append("文件：" + last_path)
            tips.append("大小：" + _compact_size(last_size))
            if not exists:
                tips.append("（该文件已不存在，建议重新备份）")
        if total_delta > 0:
            tips.append("")
            tips.append("上次备份后新增 {} 条：".format(_compact_number(total_delta)))
            for delta, label in sorted(changes, key=lambda item: -abs(item[0]))[:5]:
                verb = "新增" if delta > 0 else "减少"
                tips.append("  {} {} {}".format(label, verb, _compact_number(abs(delta))))
        elif total_delta == 0:
            tips.append("数据没有变化，不需要重复备份")
        else:
            tips.append("数据有减少（删过记录），可以重新备份")

        # 有备份就显示完整路径（超长省略号截断，tooltip 看全量）；
        # 文件是否还在由 tooltip 提示，不再拼进路径文字里，避免路径更长。
        path_text = last_path or ""
        return {
            "state": state,
            "tone": tone,
            "last": when,
            "new": "{:,}".format(total_delta),
            "total": _compact_number(total_now),
            "size": _compact_size(last_size),
            "detail": detail,
            "path": path_text,
            "tip": "\n".join(tips),
        }

    # ---- 最近任务
    def _status_colors(self) -> dict:
        return {
            "muted": theme.color("muted"),
            "subtext": theme.color("subtext"),
            "text": theme.color("text"),
            "success": theme.color("success"),
            "running": theme.color("accent"),
            "needs_human": theme.color("warning"),
            "expired": theme.color("danger"),
            "failed": theme.color("danger"),
        }

    def _fill_tasks(self) -> None:
        rows: List[Tuple[str, str, int, str]] = []
        if self._db is not None:
            try:
                with self._db.connect() as connection:
                    fetched = connection.execute(
                        "SELECT t.status AS status, t.collected_count AS total, "
                        "       t.created_at AS created_at, "
                        "       (SELECT group_concat(k.keyword, ' / ') FROM video_task_keywords k "
                        "        WHERE k.task_id = t.id) AS keywords "
                        "FROM video_tasks t ORDER BY t.created_at DESC LIMIT ?",
                        (MAX_RECENT_TASKS,),
                    ).fetchall()
                rows = [
                    (
                        str(row["keywords"] or "未命名关键词"),
                        str(row["status"] or ""),
                        int(row["total"] or 0),
                        str(row["created_at"] or ""),
                    )
                    for row in fetched
                ]
            except Exception:  # noqa: BLE001
                rows = []
        self._task_rows = rows
        self._task_table.set_rows(rows, self._status_colors())

    # ---- KPI
    def _fill_kpi(self, now: datetime) -> None:
        # 按本地日统计：数据库存 UTC，早 8 点前按 UTC 日期会把当天算进昨天。
        local_now = datetime.now().astimezone()
        day = local_now.strftime("%Y-%m-%d")
        start_utc, end_utc = local_day_utc_range(local_now)
        self._set_kpi(
            "videos",
            self._scalar(
                "SELECT COUNT(*) FROM videos "
                "WHERE first_collected_at >= ? AND first_collected_at < ?",
                (start_utc, end_utc),
            ),
        )
        self._set_kpi("keywords", self._search_keyword_total())

        sent_today = pending = failed = needs_human = 0
        if self._db is not None:
            try:
                accounts = self._db.list_accounts()
                self._set_kpi(
                    "accounts",
                    sum(1 for a in accounts if a.session_status == SessionStatus.VALID.value),
                )
            except Exception:  # noqa: BLE001
                pass
            try:
                templates, _lines = self._template_stats()
                self._set_kpi("templates", templates)
            except Exception:  # noqa: BLE001
                pass
            try:
                totals = self._db.nurture_today_totals()
                self._set_kpi("nurture", int(totals.get("videos", 0)))
            except Exception:  # noqa: BLE001
                pass
            try:
                targets = self._db.list_private_message_targets()
            except Exception:  # noqa: BLE001
                targets = []
            for target in targets:
                status = str(target.get("status") or "")
                if status == "已发送":
                    if _short_day(target.get("sent_at")) == day:
                        sent_today += 1
                elif status == "发送失败":
                    failed += 1
                elif status == "待人工处理":
                    needs_human += 1
                elif status in ("待发送", "已分配（未发送）", "未分配（超出上限）"):
                    pending += 1

        self._set_kpi("sent", sent_today)
        self._queue_values["targets"].setText(str(pending))
        self._queue_values["failed"].setText(str(failed))
        self._risk_values["pending_human"].setText(str(needs_human))

    def _search_keyword_total(self) -> int:
        """视频采集里搜过的关键词数量，同一关键词只算一次。"""
        if self._db is None:
            return 0
        try:
            with self._db.connect() as connection:
                row = connection.execute(
                    "SELECT COUNT(*) FROM ("
                    "  SELECT keyword FROM video_task_keywords WHERE keyword != ''"
                    "  UNION"
                    "  SELECT keyword FROM video_keywords WHERE keyword != ''"
                    ")"
                ).fetchone()
                return int(row[0] if row else 0)
        except Exception:  # noqa: BLE001
            return 0

    def _set_kpi(self, key: str, value) -> None:
        label = self._kpi_values.get(key)
        if label is not None:
            label.setText(str(value))

    # ---- 模板
    def _template_stats(self) -> Tuple[int, int]:
        if self._db is None:
            return 0, 0
        templates = self._db.list_private_message_templates()
        lines = 0
        for template in templates:
            content = str(template.get("content") or "")
            lines += sum(1 for line in content.splitlines() if line.strip())
        return len(templates), lines

    # ---- 趋势
    def _fill_trend(self, now: datetime) -> None:
        days: List[str] = []
        for offset in range(TREND_DAYS - 1, -1, -1):
            days.append((now - timedelta(days=offset)).strftime("%Y-%m-%d"))
        videos = self._daily_counts("videos", "first_collected_at", days)
        keywords = self._daily_keyword_counts(days)
        sent = {day: 0 for day in days}
        if self._db is not None:
            try:
                for target in self._db.list_private_message_targets():
                    if str(target.get("status") or "") != "已发送":
                        continue
                    day = _short_day(target.get("sent_at"))
                    if day in sent:
                        sent[day] += 1
            except Exception:  # noqa: BLE001
                pass
        self._trend.set_days(
            [
                (day[5:], videos.get(day, 0), keywords.get(day, 0), sent.get(day, 0))
                for day in days
            ]
        )

    def _daily_counts(self, table: str, column: str, days: List[str]) -> dict:
        if self._db is None or not days:
            return {}
        try:
            with self._db.connect() as connection:
                rows = connection.execute(
                    "SELECT substr({c},1,10) AS day, COUNT(*) AS total FROM {t} "
                    "WHERE substr({c},1,10)>=? GROUP BY day".format(t=table, c=column),
                    (days[0],),
                ).fetchall()
            return {str(row["day"]): int(row["total"]) for row in rows}
        except Exception:  # noqa: BLE001
            return {}

    def _daily_keyword_counts(self, days: List[str]) -> dict:
        if self._db is None or not days:
            return {}
        try:
            with self._db.connect() as connection:
                rows = connection.execute(
                    "SELECT substr(first_collected_at,1,10) AS day, COUNT(DISTINCT keyword) AS total "
                    "FROM video_keywords WHERE first_collected_at>=? AND keyword != '' GROUP BY day",
                    (days[0],),
                ).fetchall()
            return {str(row["day"]): int(row["total"]) for row in rows}
        except Exception:  # noqa: BLE001
            return {}

    # ---- 队列
    def _fill_queues(self) -> None:
        self._queue_values["comment_queue"].setText(
            str(
                self._scalar(
                    "SELECT COUNT(*) FROM comment_queue WHERE status IN ('pending','running')"
                )
            )
        )
        try:
            _templates, lines = self._template_stats()
        except Exception:  # noqa: BLE001
            lines = 0
        self._queue_values["template_lines"].setText(str(lines))

    # ---- 风控
    def _fill_risk(self, now: datetime) -> None:
        since = (now - timedelta(hours=24)).isoformat()
        self._risk_values["incidents"].setText(
            str(
                self._scalar(
                    "SELECT COUNT(*) FROM verification_incidents WHERE detected_at>=?", (since,)
                )
            )
        )
        self._risk_values["open"].setText(
            str(self._scalar("SELECT COUNT(*) FROM verification_incidents WHERE resolved_at IS NULL"))
        )
        enabled = "—"
        if self._db is not None:
            try:
                enabled = (
                    "已开启"
                    if self._db.get_setting("auto_solve_captcha", "1") == "1"
                    else "已关闭"
                )
            except Exception:  # noqa: BLE001
                enabled = "—"
        self._risk_values["auto_solve"].setText(enabled)

    # ---- 工具
    def _scalar(self, sql: str, params: tuple = ()) -> int:
        if self._db is None:
            return 0
        try:
            with self._db.connect() as connection:
                row = connection.execute(sql, params).fetchone()
                return int(row[0] if row else 0)
        except Exception:  # noqa: BLE001
            return 0
