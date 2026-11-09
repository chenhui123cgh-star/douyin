from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Sequence, Tuple

from .private_targets import local_day_utc_range

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .models import SessionStatus


# 最近任务显示几条（页面不允许滚动）
MAX_RECENT_TASKS = 6
# 实时刷新：页面可见时每 5 秒重算一次，不可见不查库
REFRESH_INTERVAL_MS = 5_000
TREND_DAYS = 7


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


class _Card(QFrame):
    """统一卡片容器：背景和边框自己画，不依赖样式表。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bg = theme.color("card")
        self._border = theme.color("card_border")

    def set_colors(self, bg: str, border: str) -> None:
        self._bg = bg
        self._border = border
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(self._border), 1))
        painter.setBrush(QColor(self._bg))
        painter.drawRoundedRect(rect, 14.0, 14.0)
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

        # 表头
        header_h = 24.0
        painter.setFont(header_font)
        painter.setPen(QColor(muted))
        count_right = width - 104.0
        time_right = width - 4.0
        painter.drawText(QRectF(0, 0, 120, header_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "关键词")
        painter.drawText(QRectF(count_right - 60, 0, 60, header_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "条数")
        painter.drawText(QRectF(time_right - 104, 0, 104, header_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "时间")

        if not self._rows:
            painter.setPen(QColor(muted))
            painter.drawText(
                QRectF(0, header_h, width, height - header_h),
                Qt.AlignmentFlag.AlignCenter,
                "还没有采集任务",
            )
            painter.end()
            return

        rows = self._rows
        row_h = max(28.0, (height - header_h) / len(rows))
        metrics = QFontMetrics(body_font)
        for index, (keywords, status, total, created) in enumerate(rows):
            top = header_h + index * row_h
            center_y = top + row_h / 2.0
            dot_color = self._colors.get(status, muted)

            # 状态圆点
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_color))
            painter.drawEllipse(QRectF(4, center_y - 3, 6, 6))

            # 关键词（超长省略）
            painter.setFont(body_font)
            painter.setPen(QColor(subtext))
            available = count_right - 40
            label = metrics.elidedText(keywords, Qt.TextElideMode.ElideRight, int(available))
            painter.drawText(
                QRectF(20, top, available, row_h),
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
    def _smooth(points: Sequence[Tuple[float, float]]) -> QPainterPath:
        path = QPainterPath()
        if not points:
            return path
        path.moveTo(points[0][0], points[0][1])
        if len(points) == 1:
            return path
        for index in range(len(points) - 1):
            p0 = points[index - 1] if index > 0 else points[index]
            p1 = points[index]
            p2 = points[index + 1]
            p3 = points[index + 2] if index + 2 < len(points) else p2
            c1x = p1[0] + (p2[0] - p0[0]) / 6.0
            c1y = p1[1] + (p2[1] - p0[1]) / 6.0
            c2x = p2[0] - (p3[0] - p1[0]) / 6.0
            c2y = p2[1] - (p3[1] - p1[1]) / 6.0
            low, high = min(p1[1], p2[1]), max(p1[1], p2[1])
            c1y = min(max(c1y, low), high)
            c2y = min(max(c2y, low), high)
            path.cubicTo(c1x, c1y, c2x, c2y, p2[0], p2[1])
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

        top, bottom, left = 22.0, 24.0, 34.0
        plot_h = max(20.0, height - top - bottom)
        plot_w = max(40.0, width - left - 26.0)
        max_value = max(max(v, c, s) for _d, v, c, s in self._days) or 1
        step = plot_w / max(1, len(self._days) - 1)

        grid_pen = QPen(QColor(theme.color("divider")), 1)
        small = _scaled_font(painter.font(), -2)
        for ratio in (0.0, 0.5, 1.0):
            y = top + plot_h * (1.0 - ratio)
            painter.setPen(grid_pen)
            painter.drawLine(int(left), int(y), int(width - 20), int(y))
            painter.setFont(small)
            painter.setPen(QColor(theme.color("muted")))
            painter.drawText(int(left) - 30, int(y) + 4, str(int(max_value * ratio)))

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
            paths.append((label, color_text, points, self._smooth(points)))

        painter.save()
        painter.setClipRect(QRectF(left - 6, top - 6, plot_w + 12, plot_h + 12))
        for _label, color_text, points, path in paths:
            area = QPainterPath(path)
            area.lineTo(points[-1][0], top + plot_h)
            area.lineTo(points[0][0], top + plot_h)
            area.closeSubpath()
            base = QColor(color_text)
            top_color = QColor(base)
            top_color.setAlpha(48)
            bottom_color = QColor(base)
            bottom_color.setAlpha(3)
            gradient = QLinearGradient(0, top, 0, top + plot_h)
            gradient.setColorAt(0.0, top_color)
            gradient.setColorAt(1.0, bottom_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawPath(area)

        for _label, color_text, points, path in paths:
            pen = QPen(QColor(color_text), 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color_text))
            for x, y in points:
                painter.drawEllipse(QRectF(x - 2.4, y - 2.4, 4.8, 4.8))
        painter.restore()

        painter.setFont(small)
        painter.setPen(QColor(theme.color("muted")))
        for index, day in enumerate(self._days):
            x = left + index * step
            painter.drawText(
                QRectF(x - 22, height - bottom + 4, 44, bottom),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                day[0],
            )

        legend_x = width - 186
        for label, _field, color_text in series:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color_text))
            painter.drawEllipse(QRectF(legend_x, 8, 7, 7))
            painter.setPen(QColor(theme.color("muted")))
            painter.drawText(int(legend_x) + 11, 15, label)
            legend_x += 58
        painter.end()


class OverviewPage(QWidget):
    """概览页：账号、采集、私信、养号的当日与近 7 天状态。"""

    def __init__(self, database=None, parent=None):
        super().__init__(parent)
        self.setObjectName("overviewPage")
        self._db = database
        self._bg_color = theme.color("bg")
        self._kpi_values: dict = {}
        self._kpi_cards: List[QFrame] = []
        self._task_rows: List[Tuple[str, str, int, str]] = []
        self._queue_values: dict = {}
        self._risk_values: dict = {}

        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(24, 12, 24, 14)
        self.body.setSpacing(12)

        self._build_header()
        self._build_kpis()
        self._build_middle()
        self._build_footer()

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

        self.refresh()

    # ---------------------------------------------------------------- 布局
    def _build_header(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        self._subtitle = QLabel("")
        self._subtitle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row.addWidget(self._subtitle)
        self._dot = QLabel("●")
        row.addWidget(self._dot)
        self._updated = QLabel("")
        row.addWidget(self._updated)
        row.addStretch(1)
        header = QWidget()
        header.setStyleSheet("background:transparent;")
        header.setFixedHeight(34)
        header.setLayout(row)
        self.body.addWidget(header)

    def _kpi_card(self, key: str, caption: str) -> QFrame:
        card = _Card()
        card.setFixedHeight(112)
        inner = QVBoxLayout(card)
        inner.setContentsMargins(20, 14, 20, 14)
        inner.setSpacing(2)
        caption_label = QLabel(caption)
        value_label = QLabel("—")
        inner.addWidget(caption_label)
        inner.addWidget(value_label)
        inner.addStretch(1)
        accent = QLabel("")
        accent.setFixedHeight(4)
        inner.addWidget(accent)
        card._caption = caption_label  # type: ignore[attr-defined]
        card._value = value_label  # type: ignore[attr-defined]
        card._accent = accent  # type: ignore[attr-defined]
        self._kpi_values[key] = value_label
        return card

    def _build_kpis(self) -> None:
        grid = QGridLayout()
        grid.setSpacing(12)
        cards = [
            ("accounts", "有效账号", "success"),
            ("videos", "今日视频", "accent"),
            ("keywords", "已搜关键词", "accent"),
            ("sent", "今日私信", "accent"),
            ("templates", "私信模板", "success"),
            ("nurture", "今日养号", "warning"),
        ]
        for column, (key, caption, tone) in enumerate(cards):
            card = self._kpi_card(key, caption)
            card._tone = tone  # type: ignore[attr-defined]
            grid.addWidget(card, 0, column)
            grid.setColumnStretch(column, 1)
            self._kpi_cards.append(card)
        widget = QWidget()
        widget.setFixedHeight(112)
        widget.setLayout(grid)
        self.body.addWidget(widget)

    def _build_middle(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)

        tasks_card = _Card()
        tasks_layout = QVBoxLayout(tasks_card)
        tasks_layout.setContentsMargins(18, 12, 18, 12)
        self._task_table = _TaskTable()
        tasks_layout.addWidget(self._task_table)
        row.addWidget(tasks_card, 5)

        trend_card = _Card()
        trend_layout = QVBoxLayout(trend_card)
        trend_layout.setContentsMargins(18, 12, 18, 10)
        trend_layout.setSpacing(4)
        self._trend_caption = QLabel("近 7 天")
        trend_layout.addWidget(self._trend_caption)
        self._trend = _TrendChart()
        trend_layout.addWidget(self._trend, 1)
        row.addWidget(trend_card, 4)

        self._tasks_card = tasks_card  # type: ignore[attr-defined]
        self._trend_card = trend_card  # type: ignore[attr-defined]
        self._middle_widget = QWidget()
        self._middle_widget.setMinimumHeight(300)
        self._middle_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._middle_widget.setStyleSheet("background:transparent;")
        self._middle_widget.setLayout(row)
        self.body.addWidget(self._middle_widget, 1)

    def _build_footer(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)

        queue_card = _Card()
        queue_layout = QHBoxLayout(queue_card)
        queue_layout.setContentsMargins(18, 10, 18, 10)
        queue_layout.setSpacing(26)
        for key, caption in (
            ("comment_queue", "评论队列待采"),
            ("targets", "私信待发送"),
            ("failed", "私信失败"),
            ("template_lines", "模板消息"),
        ):
            box = QVBoxLayout()
            box.setSpacing(0)
            value = QLabel("—")
            label = QLabel(caption)
            box.addWidget(value)
            box.addWidget(label)
            queue_layout.addLayout(box)
            self._queue_values[key] = value
            self._queue_values[key + "_label"] = label
        queue_layout.addStretch(1)
        row.addWidget(queue_card, 3)

        risk_card = _Card()
        risk_layout = QHBoxLayout(risk_card)
        risk_layout.setContentsMargins(18, 10, 18, 10)
        risk_layout.setSpacing(26)
        for key, caption in (
            ("incidents", "今日验证"),
            ("open", "未解决"),
            ("auto_solve", "自动验证"),
            ("pending_human", "私信待人工"),
        ):
            box = QVBoxLayout()
            box.setSpacing(0)
            value = QLabel("—")
            label = QLabel(caption)
            box.addWidget(value)
            box.addWidget(label)
            risk_layout.addLayout(box)
            self._risk_values[key] = value
            self._risk_values[key + "_label"] = label
        risk_layout.addStretch(1)
        row.addWidget(risk_card, 2)

        footer = QWidget()
        footer.setStyleSheet("background:transparent;")
        footer.setFixedHeight(108)
        footer.setLayout(row)
        self.body.addWidget(footer)

    # ---------------------------------------------------------------- 主题
    def _apply_theme(self) -> None:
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
            "background:transparent;color:%s;font-size:15px;font-weight:600;" % text
        )
        self._dot.setStyleSheet(
            "background:transparent;color:%s;font-size:10px;" % theme.color("success")
        )
        self._updated.setStyleSheet("background:transparent;color:%s;font-size:12px;" % muted)
        self._trend_caption.setStyleSheet("background:transparent;color:%s;font-size:12px;" % muted)

        for card_widget in self._kpi_cards:
            card_widget._caption.setStyleSheet(
                "background:transparent;color:%s;font-size:13px;" % muted
            )
            card_widget._value.setStyleSheet(
                "background:transparent;color:%s;font-size:34px;font-weight:700;" % text
            )
            card_widget._accent.setStyleSheet(
                "background:%s;border-radius:2px;"
                % theme.color(getattr(card_widget, "_tone", "accent"))
            )

        for key, label in self._queue_values.items():
            if key.endswith("_label"):
                label.setStyleSheet("background:transparent;color:%s;font-size:11px;" % muted)
            else:
                label.setStyleSheet(
                    "background:transparent;color:%s;font-size:24px;font-weight:700;" % subtext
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
                label.setStyleSheet(
                    "background:transparent;color:%s;font-size:22px;font-weight:700;" % color
                )

        self._task_table.set_rows(self._task_rows, self._status_colors())

    def refresh_theme(self) -> None:
        self._apply_theme()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self._bg_color))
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
        self._fill_tasks()
        self._fill_kpi(now)
        self._fill_trend(now)
        self._fill_queues()
        self._fill_risk(now)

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
