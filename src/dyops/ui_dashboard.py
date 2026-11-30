"""实况大屏：把「任务运行」和「运行日志」并到同一页。

版式对齐同类产品的实况页：
    顶部任务实况条  →  账号/任务卡横排（含 85px 终端气泡）  →  主工作区（画面区 + 350px 日志侧栏）

数据来源是 dyops.log_bus 的全局总线：各功能页的日志面板写日志时会同步发一份过来，
所以功能页自己的日志卡可以彻底不显示，运行轨迹只在这里看。
"""
from __future__ import annotations

import html
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import time

from PySide6.QtCore import (
    QEvent, QObject, QRunnable, QSettings, QThreadPool, Qt, QTimer, Signal,
)
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)

from . import theme
from .frame_bus import FRAME_BUS
from .log_bus import LOG_BUS, LogEntry
from .ui_common import CardGlyph, PillBadge, card_head, show_floating_toast

# 卡片尺寸对齐同类产品：300x188，卡内终端气泡 85px，日志侧栏 350px。
CARD_WIDTH = 320
# 多了进度条 + 一行说明，卡片给足高度，卡内日志才不会挤成一团
CARD_HEIGHT = 208
BUBBLE_HEIGHT = 84
SIDEBAR_WIDTH = 350
# 卡内只显示最近几条轨迹，完整轨迹在右侧栏 / 放大后看。
CARD_LINES = 3
# 实时画面刷新间隔：再快人眼也看不出差别，主线程却要多解码几次。
FRAME_REFRESH_MS = 100
# 卡片刷新合并间隔：突发日志时不要每来一行就重排一次布局。
# 150ms 时实测一次重排三张卡要 60ms 上下（占主线程约四成），放到 250ms 后
# 触发次数少四成、日志仍然看着是实时的。只在有隐藏时会被整段跳过。
FLUSH_INTERVAL_MS = 250


# 主题/窗口设置共用同一个 QSettings 作用域，大屏的「看当前 / 看全部」也存这里。
_SETTINGS_ORG = "LocalTools"
_SETTINGS_APP = "DataOperationsConsole"
_SCOPE_KEY = "dashboard/live_scope"
_FRAMES_KEY = "dashboard/show_frames"
_DISMISSED_KEY = "dashboard/dismissed"


def _settings() -> QSettings:
    return QSettings(_SETTINGS_ORG, _SETTINGS_APP)


def _load_scope() -> str:
    value = str(_settings().value(_SCOPE_KEY, "current") or "").strip().lower()
    return "all" if value == "all" else "current"


def _save_scope(mode: str) -> None:
    _settings().setValue(_SCOPE_KEY, "all" if mode == "all" else "current")


def _load_show_frames() -> bool:
    return str(_settings().value(_FRAMES_KEY, "1") or "1").strip() != "0"


def _save_show_frames(enabled: bool) -> None:
    _settings().setValue(_FRAMES_KEY, "1" if enabled else "0")


def _load_dismissed() -> set:
    """从大屏移除过的任务键（跨重启都算数）。"""
    raw = str(_settings().value(_DISMISSED_KEY, "") or "")
    return {part for part in raw.split(",") if part}


def _save_dismissed(keys) -> None:
    _settings().setValue(_DISMISSED_KEY, ",".join(sorted(keys)))


def _level_color(level: str, message: str = "") -> str:
    """日志级别 → 颜色（跟随主题）。

    错误（红）、失败（橙红）、警告（黄）、成功（绿）、信息（正文色）五档分开，
    扫一眼就知道是"这条没发出去"还是"程序出错了"。
    """
    text = str(message or "")
    dark = theme.is_dark()
    if level == "错误":
        if "失败" in text and "错误" not in text:
            # 单条发送/采集失败：橙，别跟系统级错误（红）撞色
            return "#fb923c" if dark else "#b45309"
        return "#f87171" if dark else "#c0392b"
    if level == "警告":
        return "#fbbf24" if dark else "#a9600a"
    if level == "成功":
        return "#4ade80" if dark else "#0f8a5f"
    # 信息/普通行用正文色：不抢错误的视觉优先级，也不刺眼
    return "#8fa3b8" if dark else "#4a5b6e"


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%02d:%02d" % (minutes, secs)


def _appearance_bg() -> str:
    """画面区底色：深色主题用纯黑，浅色主题用浅面板色，避免"黑一块白一块"。"""
    return "#000000" if theme.is_dark() else theme.color("card")


def _terminal_bg() -> str:
    """日志区底色：深色用带一点蓝的近黑，浅色用极浅的冷白（都不刺眼）。"""
    return "#0b1622" if theme.is_dark() else "#f6f9fc"


def _name_pill_style() -> str:
    """任务名：小号加粗纯文字（不再用大胶囊，标题不该比内容抢眼）。"""
    return "font-size:12px;font-weight:700;color:%s;" % theme.color("text")


def _divider_color() -> str:
    return "rgba(148,163,184,0.14)" if theme.is_dark() else "rgba(15,23,42,0.08)"


def _bubble_style() -> str:
    return (
        "QFrame{background:%s;border:1px solid %s;border-radius:8px;}"
        % (_terminal_bg(), theme.color("card_border"))
    )


def _state_pill_style(running: bool) -> str:
    dark = theme.is_dark()
    if running:
        bg = "rgba(34,197,94,0.14)" if dark else "#e6f6ee"
    else:
        bg = "rgba(148,163,184,0.10)" if dark else "#f1f5f9"
    return "QFrame{background:%s;border:none;border-radius:10px;}" % bg


def _progress_style() -> str:
    accent = theme.color("accent")
    track = "rgba(255,255,255,0.10)" if theme.is_dark() else "rgba(15,23,42,0.10)"
    return (
        "QProgressBar#taskProgress{background:%s;border:none;border-radius:2px;}"
        "QProgressBar#taskProgress::chunk{background:%s;border-radius:2px;}"
        % (track, accent)
    )


def _close_button_style(dim: bool = False) -> str:
    """「关闭」文字按钮：和暂停/停止同宽同高，运行中变暗但仍可点（点了给提示）。"""
    dark = theme.is_dark()
    bg = "rgba(148,163,184,0.10)" if dark else "rgba(148,163,184,0.08)"
    fg = theme.color("muted")
    if dim:
        fg = "rgba(148,163,184,0.55)" if dark else "rgba(100,123,153,0.55)"
    return (
        "QPushButton{font-size:10px;font-weight:600;color:%s;background:%s;"
        "border:1px solid rgba(148,163,184,0.28);border-radius:6px;padding:0 7px;"
        "min-height:18px;max-height:18px;}"
        "QPushButton:hover{color:%s;border-color:rgba(148,163,184,0.5);}"
        % (fg, bg, theme.color("text"))
    )


def _pause_button_style() -> str:
    """「暂停 / 继续」：琥珀色描边，和停止（红）、关闭（灰）区分开。"""
    dark = theme.is_dark()
    fg = "#fbbf24" if dark else "#a9600a"
    bg = "rgba(180,83,9,0.16)" if dark else "rgba(169,96,10,0.08)"
    border = "rgba(251,191,36,0.40)" if dark else "rgba(169,96,10,0.30)"
    hover = "rgba(180,83,9,0.30)" if dark else "rgba(169,96,10,0.16)"
    return (
        "QPushButton{font-size:10px;font-weight:600;color:%s;background:%s;"
        "border:1px solid %s;border-radius:6px;padding:0 6px;"
        "min-height:18px;max-height:18px;}"
        "QPushButton:hover{background:%s;}"
        % (fg, bg, border, hover)
    )


def _stop_button_style() -> str:
    """卡片上的「停止」：红色描边的小方块按钮，和「×」同高同圆角。

    点下去变暗（disabled = 停止中），避免用户以为没点上而反复点。
    """
    dark = theme.is_dark()
    fg = "#f87171" if dark else "#c0392b"
    bg = "rgba(127,29,29,0.22)" if dark else "rgba(192,57,43,0.10)"
    border = "rgba(248,113,113,0.45)" if dark else "rgba(192,57,43,0.35)"
    dim_fg = "rgba(248,113,113,0.55)" if dark else "rgba(192,57,43,0.55)"
    return (
        "QPushButton{font-size:10px;font-weight:600;color:%s;background:%s;"
        "border:1px solid %s;border-radius:6px;padding:0 7px;"
        "min-height:18px;max-height:18px;}"
        "QPushButton:hover{background:%s;}"
        "QPushButton:disabled{color:%s;border-color:rgba(148,163,184,0.24);}"
        % (
            fg, bg, border,
            "rgba(153,27,27,0.38)" if dark else "rgba(192,57,43,0.18)",
            dim_fg,
        )
    )


def _mode_host_style() -> str:
    bg = "rgba(255,255,255,0.05)" if theme.is_dark() else "rgba(15,23,42,0.04)"
    return (
        "QFrame#modeHost{background:%s;border:1px solid %s;border-radius:7px;}"
        % (bg, theme.color("card_border"))
    )


def _side_head_style() -> str:
    bg = "rgba(255,255,255,0.04)" if theme.is_dark() else theme.color("hover")
    return (
        "QFrame#dashboardSideHead{background:%s;border:none;"
        "border-bottom:1px solid %s;border-top-left-radius:8px;"
        "border-top-right-radius:8px;}"
        % (bg, theme.color("card_border"))
    )


def _preview_style() -> str:
    # 底色用页面底色而不是近黑：画面按比例完整显示，多出来的边和面板同色，
    # 不会像黑边那样扎眼（真正避免裁切）。
    return (
        "QLabel{background:%s;color:%s;border:1px solid %s;"
        "border-radius:6px;font-size:11px;}"
        % (theme.color("bg"), theme.color("muted"), theme.color("card_border"))
    )


def _terminal_font(point_size: float) -> QFont:
    """等宽字体用 QFont 指定磅值：写成 px 在高 DPI 下会被缩放，看着发虚。"""
    font = QFont("Consolas")
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSizeF(float(point_size))
    return font


_DECODE_POOL: Optional[QThreadPool] = None


def _decode_pool() -> QThreadPool:
    """进程级解码线程池（只建一次）。"""
    global _DECODE_POOL
    if _DECODE_POOL is None:
        _DECODE_POOL = QThreadPool()
        _DECODE_POOL.setMaxThreadCount(1)
    return _DECODE_POOL


class _FrameDecodeSignals(QObject):
    done = Signal(str, int, QImage)


class _FrameDecodeJob(QRunnable):
    """把 JPEG 解码 + 缩放到目标尺寸放到线程池里做，界面线程只负责贴图。

    1080p 的 JPEG 在本机要解 24ms，10fps 就是 25% 的单核占用放在主线程上，
    界面必然一卡一卡；挪到后台后主线程每帧只剩 1~2ms 的贴图。
    """

    def __init__(self, signals: _FrameDecodeSignals, key: str, data: bytes,
                 seq: int, target) -> None:
        super().__init__()
        self._signals = signals
        self._key = key
        self._data = data
        self._seq = seq
        self._target = target

    def run(self) -> None:  # noqa: D401 - 线程里跑
        image = QImage()
        try:
            image = QImage.fromData(self._data)
            if not image.isNull():
                width, height = self._target
                if width > 0 and height > 0:
                    # 铺满预览区（不出现空旷的留边），并且**从左上角对齐裁切**：
                    # 抖音页面左侧是导航、上方是搜索栏，裁掉右边/底部不会丢关键内容；
                    # 居中裁会把左侧菜单一起切掉（之前就是这样被骂的）。
                    image = image.scaled(
                        width, height,
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    image = image.copy(0, 0, width, height)
        except Exception:  # noqa: BLE001 - 坏帧不能让"解码中"一直卡住
            image = QImage()
        finally:
            # 无论如何都要回一个信号，主线程的 _decode_busy 才会复位
            self._signals.done.emit(self._key, self._seq, image)


class _TerminalView(QTextBrowser):
    """只读终端：时间 + 级别色正文，行数上限跟「日志保留条数」一致。"""

    def __init__(self, font_size: int = 11, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("dashboardTerminal")
        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setMaximumBlockCount(2000)
        self._font_size = font_size
        # 文档默认有 4px 边距，卡内气泡小，去掉后首行才不会被裁半行
        self.document().setDocumentMargin(0)
        font = _terminal_font(font_size)
        self.setFont(font)
        self.document().setDefaultFont(font)
        self.viewport().setFont(font)
        self.setStyleSheet(
            "QTextBrowser#dashboardTerminal{background:transparent;border:none;}"
        )

    def set_max_lines(self, lines: int) -> None:
        try:
            value = max(100, int(lines))
        except (TypeError, ValueError):
            return
        self.document().setMaximumBlockCount(value)

    def append_entry(self, entry: LogEntry, max_chars: int = 0) -> None:
        color = _level_color(entry.level, entry.message)
        weight = "700" if entry.level in ("错误", "警告") else "400"
        message = entry.message
        if max_chars and len(message) > max_chars:
            # 卡内只给一行：截断加省略号，完整内容去右侧栏/双击放大看
            message = message[: max(1, max_chars - 1)] + "…"
        self.append(
            '<div><span style="color:%s">%s</span> '
            '<span style="color:%s;font-weight:%s">%s</span></div>'
            % (
                theme.color("muted"),
                html.escape(entry.time),
                color,
                weight,
                html.escape(message) or "&nbsp;",
            )
        )

    def fill(self, entries: List[LogEntry], max_chars: int = 0) -> None:
        self.clear()
        # 侧边终端可能拿到几千条历史，逐条 append HTML 会把主线程卡住；
        # 只渲染最后 300 条，完整历史始终在 LOG_BUS 里。卡内终端只有几行，不受影响。
        for entry in entries[-300:]:
            self.append_entry(entry, max_chars=max_chars)
        self.scroll_to_bottom()

    def scroll_to_bottom(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())


class TaskCard(QFrame):
    """一个任务一张卡：任务名 + 状态 + 指标 + 卡内终端气泡（85px）。"""

    clicked = Signal(str)
    stop_clicked = Signal(str)
    pause_clicked = Signal(str)
    close_clicked = Signal(str)
    zoom_requested = Signal(str)

    def __init__(self, key: str, label: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.key = str(key)
        self.label = str(label or key)
        self._running = False
        self._selected = False
        # 暂停只管真能暂停的任务（私信 / 自动回复 / 自动养号）
        self._pause_supported = False
        self._paused = False
        # 已点「停止」、worker 还没退出的中间态：按钮变暗防连点
        self._stopping = False
        self._total = 0
        self._errors = 0
        self._last = ""
        self._lines: "deque[LogEntry]" = deque(maxlen=CARD_LINES)
        # 日志内容版本号：只有变了才重画卡内终端
        self._lines_version = 0
        self._rendered_version = -1
        # 卡片描边的「选中/运行中/深浅」签名：没变就不再重设样式表
        self._style_signature = None
        # 状态胶囊的「运行中/有无总量/有无错误/深浅」签名：同上
        self._state_signature = None

        self.setObjectName("taskCard")
        self.setFixedWidth(CARD_WIDTH)
        self.setMinimumHeight(CARD_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._build()
        # 高度按内容算：150% 缩放时字体变大，写死 208 会把轨迹气泡压成只剩一行
        self.setFixedHeight(max(CARD_HEIGHT, self.sizeHint().height()))
        self._apply_style()

    # ---------------------------------------------------------------- 构造
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(7)

        # ① 标题行：小号任务名 + 状态胶囊（按钮统一放到底部一行）
        top = QHBoxLayout()
        top.setSpacing(6)
        self._name_pill = QLabel(self.label)
        self._name_pill.setMaximumWidth(160)
        self._name_pill.setToolTip(self.label)
        self._name_pill.setStyleSheet(_name_pill_style())
        top.addWidget(self._name_pill)
        top.addStretch(1)

        self._state_pill = QFrame()
        self._state_pill.setFixedHeight(20)
        state_layout = QHBoxLayout(self._state_pill)
        state_layout.setContentsMargins(7, 0, 8, 0)
        state_layout.setSpacing(4)
        self._dot = QLabel("●")
        self._dot.setStyleSheet("font-size:8px;color:%s;" % theme.color("muted"))
        self._state_label = QLabel("空闲")
        state_layout.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        state_layout.addWidget(self._state_label, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self._state_pill)

        # 动作按钮：缩小后贴在标题右侧，不再单占一行
        self._pause_button = QPushButton("暂停")
        self._pause_button.setObjectName("secondaryButton")
        self._pause_button.setFixedHeight(20)
        self._pause_button.setMinimumWidth(40)
        self._pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pause_button.setStyleSheet(_pause_button_style())
        self._pause_button.clicked.connect(lambda: self.pause_clicked.emit(self.key))
        top.addWidget(self._pause_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self._stop_button = QPushButton("停止")
        self._stop_button.setObjectName("secondaryButton")
        self._stop_button.setFixedHeight(20)
        self._stop_button.setMinimumWidth(40)
        self._stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stop_button.setStyleSheet(_stop_button_style())
        self._stop_button.clicked.connect(lambda: self.stop_clicked.emit(self.key))
        top.addWidget(self._stop_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self._close_button = QPushButton("关闭")
        self._close_button.setObjectName("secondaryButton")
        self._close_button.setFixedHeight(20)
        self._close_button.setMinimumWidth(40)
        self._close_button.setToolTip("从大屏移除这张卡（不影响任务本身）")
        self._close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_button.setStyleSheet(_close_button_style())
        self._close_button.clicked.connect(lambda: self.close_clicked.emit(self.key))
        top.addWidget(self._close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top)

        # ② 细分隔线：把标题和内容分开，卡片层次更清楚
        self._divider = QFrame()
        self._divider.setFixedHeight(1)
        self._divider.setStyleSheet("background:%s;border:none;" % _divider_color())
        root.addWidget(self._divider)

        # ④ 进度：细条 + 右侧百分比
        self._progress_row = QWidget()
        progress_layout = QHBoxLayout(self._progress_row)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(8)
        self._progress = QProgressBar()
        self._progress.setObjectName("taskProgress")
        self._progress.setFixedHeight(3)
        self._progress.setTextVisible(False)
        self._progress.setRange(0, 100)
        self._progress.setStyleSheet(_progress_style())
        self._progress_text = QLabel("")
        self._progress_text.setFixedWidth(64)
        self._progress_text.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._progress_text.setStyleSheet(
            "font-size:10px;font-weight:600;color:%s;" % theme.color("muted")
        )
        progress_layout.addWidget(self._progress, 1)
        progress_layout.addWidget(self._progress_text)
        self._progress_row.hide()
        root.addWidget(self._progress_row)

        # ⑤ 卡内轨迹气泡
        self._bubble = QFrame()
        self._bubble.setMinimumHeight(BUBBLE_HEIGHT)
        self._bubble.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._bubble.setStyleSheet(_bubble_style())
        bubble_layout = QVBoxLayout(self._bubble)
        bubble_layout.setContentsMargins(7, 5, 7, 5)
        bubble_layout.setSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(5)
        self._bubble_dot = QLabel("●")
        self._bubble_dot.setStyleSheet("font-size:7px;color:%s;" % theme.color("muted"))
        head.addWidget(self._bubble_dot)
        head.addWidget(self._make_label("运行轨迹", 9, 600, theme.color("muted")))
        head.addStretch(1)
        head.addWidget(self._make_label("双击放大", 9, 400, theme.color("muted")))
        bubble_layout.addLayout(head)
        self._terminal = _TerminalView(7.0)
        # 文本视图的内容高度会顶起 sizeHint，卡片高度就失控了；这里让它"不参与撑高"
        self._terminal.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        # 按当前字体实测行高，保证 3 条轨迹在任何缩放比例下都完整露出来
        line_height = QFontMetrics(self._terminal.font()).lineSpacing()
        self._terminal.setMinimumHeight(line_height * CARD_LINES + 6)
        self._bubble.setMinimumHeight(
            max(BUBBLE_HEIGHT, line_height * CARD_LINES + 34)
        )
        bubble_layout.addWidget(self._terminal, 1)
        root.addWidget(self._bubble, 1)

        # ③ 指标胶囊：放到「运行轨迹」下面（不再占标题下方那一行）
        metrics = QHBoxLayout()
        metrics.setSpacing(4)
        self._log_pill = PillBadge("日志 0", "neutral")
        self._error_pill = PillBadge("错误 0", "neutral")
        self._time_pill = PillBadge("最后 --:--:--", "neutral")
        self._uptime_pill = PillBadge("运行 00:00", "info")
        self._uptime_pill.setVisible(False)
        for pill in (self._log_pill, self._error_pill, self._time_pill, self._uptime_pill):
            metrics.addWidget(pill)
        metrics.addStretch(1)
        root.addLayout(metrics)
        # 卡内日志气泡是独立的文本框，会吃掉鼠标事件；点它也要能选中这个任务。
        # 卡内日志气泡是独立的文本框，会吃掉鼠标事件；点它也要能选中这个任务。
        for widget in (self._bubble, self._terminal, self._terminal.viewport()):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        """点卡里任何地方（含日志气泡）都算选中这个任务。"""
        if event.type() == QEvent.Type.MouseButtonDblClick:
            self.zoom_requested.emit(self.key)
        elif (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.clicked.emit(self.key)
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:
        self.clicked.emit(self.key)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.zoom_requested.emit(self.key)
        super().mouseDoubleClickEvent(event)

    @staticmethod
    def _make_label(text: str, size: int, weight: int, color: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-size:%dpx;font-weight:%d;color:%s;" % (size, weight, color))
        return label

    def _apply_style(self) -> None:
        dark = theme.is_dark()
        if self._selected:
            border = theme.color("accent")
        elif self._running:
            border = "rgba(74,222,128,0.45)" if dark else "rgba(15,138,95,0.35)"
        else:
            border = theme.color("card_border")
        # 描边只由「选中 / 运行中 / 深浅」三个值决定。实况大屏每 250ms 刷一轮
        # 指标，这三个值绝大多数轮次都不变，而 setStyleSheet 会让整棵子树重新
        # 计算样式（实测单卡 5.4ms，三卡 16ms）。记下这份签名，不变就不碰。
        signature = (self._selected, self._running, dark)
        if signature == self._style_signature:
            return
        self._style_signature = signature
        self.setStyleSheet(
            "QFrame#taskCard{background:%s;border:1px solid %s;border-radius:12px;}"
            % (theme.color("card"), border)
        )

    # ---------------------------------------------------------------- 状态
    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self._apply_style()

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self._refresh_state()
        if not self._running:
            self._paused = False
        # 新一轮开始 / 这一轮结束，都不该还挂着上一轮的「停止中」
        self._stopping = False
        self._refresh_actions()
        self._uptime_pill.setVisible(self._running)
        # 运行中显示"运行 mm:ss"，就别再挤一个"最后 hh:mm:ss"——卡片就这么宽，
        # 125% 缩放下四个胶囊会顶出去。
        self._time_pill.setVisible(not self._running)

    def set_stopping(self, stopping: bool) -> None:
        """点了「停止」但任务还没退干净：停止按钮变「停止中」且不可再点。"""
        self._stopping = bool(stopping)
        self._refresh_actions()

    def set_pause_supported(self, supported: bool) -> None:
        """这个任务到底有没有暂停能力：没有就不显示「暂停」，不摆假按钮。"""
        self._pause_supported = bool(supported)
        self._refresh_actions()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        stopping = self._stopping and self._running
        self._pause_button.setVisible(self._running and self._pause_supported)
        self._pause_button.setEnabled(not stopping)
        self._pause_button.setText("继续" if self._paused else "暂停")
        self._pause_button.setToolTip(
            "继续这个任务" if self._paused else "暂停这个任务（当前这一条会先做完）"
        )
        self._stop_button.setVisible(self._running)
        # 点了停止先给反馈：文字变「停止中」并禁用，否则用户以为没点上，反复点。
        self._stop_button.setText("停止中" if stopping else "停止")
        self._stop_button.setEnabled(not stopping)
        self._stop_button.setToolTip(
            "正在停止，已提交的这一条会先做完" if stopping else "停止这个任务"
        )
        # 运行中不给删，但按钮保留并可点：点下去会提示"先停止"，点了没反应才是 bug
        self._close_button.setToolTip(
            "任务运行中不能移除，先点「停止」" if self._running else "从大屏移除这张卡（不影响任务）"
        )
        self._close_button.setStyleSheet(_close_button_style(dim=self._running))

    def set_uptime(self, seconds: float) -> None:
        """卡片上的运行时长：只看数字就知道这个任务跑了多久。"""
        self._uptime_pill.set_text("运行 %s" % _format_uptime(seconds))

    def set_progress(self, done: int, total: int) -> None:
        """任务进度：第几个 / 共几个，给不出总数的任务就不显示。"""
        done = max(0, int(done or 0))
        total = max(0, int(total or 0))
        if total <= 0:
            self._progress.hide()
            self._progress_row.hide()
            return
        percent = round(done * 100 / total)
        self._progress.setRange(0, total)
        self._progress.setValue(min(done, total))
        self._progress.setToolTip("第 %d / 共 %d（%d%%）" % (done, total, percent))
        self._progress_text.setText("%d/%d · %d%%" % (done, total, percent))
        self._progress.show()
        self._progress_text.show()
        self._progress_row.show()

    def clear_progress(self) -> None:
        self._progress.hide()
        self._progress_text.hide()
        self._progress_row.hide()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)

    def _refresh_state(self) -> None:
        dark = theme.is_dark()
        # 状态文字与配色只由这四个值决定；日志计数变大不会改变「运行中」的显示。
        # 大屏每 250ms 刷一轮，不加这道判断就会反复重设 4 处样式表（实测
        # 单卡 1.48ms，三卡 4.4ms），而这四个值一轮里基本不变。
        signature = (self._running, bool(self._total), bool(self._errors), dark)
        if signature == self._state_signature:
            return
        self._state_signature = signature
        if self._running:
            text, color = "运行中", "#4ade80" if dark else "#0f8a5f"
        elif self._total:
            text = "已结束"
            color = ("#fbbf24" if dark else "#a9600a") if self._errors else theme.color("muted")
        else:
            text, color = "空闲", theme.color("muted")
        self._state_label.setText(text)
        self._state_label.setStyleSheet(
            "font-size:10px;font-weight:650;color:%s;" % color
        )
        self._dot.setStyleSheet("font-size:8px;color:%s;" % color)
        self._state_pill.setStyleSheet(_state_pill_style(self._running))
        self._bubble_dot.setStyleSheet(
            "font-size:7px;color:%s;" % (color if self._running else theme.color("muted"))
        )
        self._apply_style()

    def refresh_stats(self) -> None:
        self._total = LOG_BUS.count(self.key)
        self._errors = LOG_BUS.error_count(self.key)
        self._last = LOG_BUS.last_time(self.key)
        self._log_pill.set_text("日志 %d" % self._total)
        self._error_pill.set_text("错误 %d" % self._errors)
        self._error_pill.set_tone("bad" if self._errors else "neutral")
        self._time_pill.set_text("最后 %s" % (self._last or "--:--:--"))
        self._refresh_state()

    def push_entry(self, entry: LogEntry) -> None:
        # 只入队，等批量刷新时再重排：采集期一秒几十条，每行都重排会卡界面。
        # 版本号必须在这里加：render_terminal 靠它判断"内容变了没有"，
        # 不加的话第一次渲染之后版本就一直相等，卡内轨迹再也不刷新。
        self._lines.append(entry)
        self._lines_version += 1

    def seed_from_history(self, entries) -> None:
        """从历史里补出卡内气泡（开机回灌的轨迹没有逐条信号可接）。"""
        self._lines.clear()
        for entry in entries:
            self._lines.append(entry)
        self._lines_version += 1
        self.render_terminal()

    def render_terminal(self, force: bool = False) -> None:
        """重画卡内小终端；内容没变就直接跳过（采集期每 150ms 都重建很吃 CPU）。"""
        if not force and self._rendered_version == self._lines_version:
            return
        self._rendered_version = self._lines_version
        # 卡内一行一条：卡宽 320、字号 7pt，前面还有 8 位时间戳，
        # 正文只放得下约 15 个汉字；截断而不是换行，否则一条日志折两行就乱套。
        self._terminal.fill(list(self._lines), max_chars=15)

    def reset_entries(self) -> None:
        self._lines.clear()
        self._lines_version += 1
        self._rendered_version = -1
        self._terminal.clear()

    def set_max_lines(self, lines: int) -> None:
        self._terminal.set_max_lines(min(200, max(50, lines)))

    def refresh_theme(self) -> None:
        """主题切换：卡片描边、任务名胶囊、气泡底色和日志行颜色都跟着换。"""
        self._apply_style()
        self._name_pill.setStyleSheet(_name_pill_style())
        self._divider.setStyleSheet("background:%s;border:none;" % _divider_color())
        self._bubble.setStyleSheet(_bubble_style())
        self._progress.setStyleSheet(_progress_style())
        self._progress_text.setStyleSheet(
            "font-size:10px;font-weight:600;color:%s;" % theme.color("muted")
        )
        self._stop_button.setStyleSheet(_stop_button_style())
        self._pause_button.setStyleSheet(_pause_button_style())
        self._close_button.setStyleSheet(_close_button_style(dim=self._running))
        # 指标胶囊是 PillBadge，颜色是内联的：切主题必须自己刷一遍，
        # 否则浅色主题下会出现一排黑底胶囊。
        for pill in (self._log_pill, self._error_pill, self._time_pill, self._uptime_pill):
            pill.refresh_theme()
        self._refresh_state()
        # 卡内轨迹的每一行颜色是渲染时写死的内联色，必须强制重画一遍，
        # 否则切主题后只有外框变了、日志行还是旧配色。
        self.render_terminal(force=True)


class DashboardPage(QFrame):
    """实况大屏页面本体。"""

    stop_requested = Signal(str)
    running_count_changed = Signal(int)
    pause_requested = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("dashboardPage")
        self._cards: Dict[str, TaskCard] = {}
        self._order: List[str] = []
        # 有暂停能力的任务键（私信 / 自动回复 / 自动养号），其它任务不显示「暂停」
        self._pause_keys: set = set()
        self._running: Dict[str, bool] = {}
        self._started_at: Dict[str, float] = {}
        self._current: Optional[str] = None
        self._mode = _load_scope()  # current = 只看运行中；all = 看全部
        self._max_lines = 2000
        self._pending: List[str] = []
        # 由主窗口注入：清空某个任务的日志时把库里那部分也删掉。
        self._log_eraser = None

        # 画面相关的状态必须在 _build() 之前就位：搭界面时要用到它们。
        self._preview_key = ""
        self._preview_pixmap: Optional[QPixmap] = None
        # 帧版本 + 上次缩放签名：同帧同尺寸不重复缩放
        self._frame_version = 0
        self._scaled_signature = None
        # 异步解码：一次只解一帧，新帧来了覆盖旧的（宁可掉帧也不要堆积）
        self._decode_signals = _FrameDecodeSignals()
        self._decode_signals.done.connect(self._on_decoded)
        # 用进程级线程池：每个页面各建一个时，页面销毁会等池里的任务收尾，
        # 在测试里（事件循环被频繁创建销毁）会撞成死锁。
        self._decode_pool = _decode_pool()
        self._decode_seq = 0
        self._applied_seq = -1
        self._decode_busy = False
        self._show_frames = _load_show_frames()
        self._pending_frames: Dict[str, bytes] = {}
        # 用户从大屏移除过的任务：切页面、重启回灌都不许再把它变回来，
        # 直到这个任务下次重新启动（那是新的一轮，理应出现）。存进设置，跨重启有效。
        self._dismissed: set = _load_dismissed()
        self._auto_selected = False
        # 「停止中」兜底定时器：worker 没有按预期退出时，按钮不能永久卡死
        self._stop_timers: List[QTimer] = []

        self._build()
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self._flush_cards)

        # 实时流一秒钟能推几十帧：只记住最新的一张，按 100ms 刷新一次界面，
        # 否则解码 + 重绘会把主线程占满。
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.timeout.connect(self._flush_frames)

        # 运行时长每秒刷一次；没有任务在跑就把表停掉，不空转。
        self._uptime_timer = QTimer(self)
        self._uptime_timer.setInterval(1000)
        self._uptime_timer.timeout.connect(self._tick_uptime)

        LOG_BUS.line_added.connect(self._on_line)
        LOG_BUS.cleared.connect(self._on_cleared)
        # 启动时库里回灌了最近两天的轨迹，这里把对应的卡补出来。
        LOG_BUS.restored.connect(self._materialize_cards)
        FRAME_BUS.frame_ready.connect(self._on_frame)

    # ---------------------------------------------------------------- 构造
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        title = QLabel("实况大屏")
        title.setObjectName("pageTitle")
        header_row.addWidget(title)
        self._running_pill = PillBadge("运行中 0", "ok")
        self._log_total_pill = PillBadge("日志 0", "neutral")
        header_row.addWidget(self._running_pill)
        header_row.addWidget(self._log_total_pill)
        header_row.addStretch(1)
        header_row.addWidget(self._build_mode_switch())
        self._index_label = QLabel("第 0 / 0")
        self._index_label.setObjectName("cardNote")
        header_row.addWidget(self._index_label)
        self._prev_button = self._make_text_button("上一项")
        self._prev_button.clicked.connect(lambda: self._step(-1))
        self._next_button = self._make_text_button("下一项")
        self._next_button.clicked.connect(lambda: self._step(1))
        header_row.addWidget(self._prev_button)
        header_row.addWidget(self._next_button)
        root.addLayout(header_row)

        # 账号/任务卡横排
        self._card_area = QScrollArea()
        self._card_area.setObjectName("dashboardCardArea")
        self._card_area.setWidgetResizable(True)
        self._card_area.setFixedHeight(CARD_HEIGHT + 26)
        self._card_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._card_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._card_area.setFrameShape(QFrame.Shape.NoFrame)
        self._card_host = QWidget()
        self._card_row = QHBoxLayout(self._card_host)
        self._card_row.setContentsMargins(2, 2, 2, 2)
        self._card_row.setSpacing(10)
        self._card_row.addStretch(1)
        self._card_area.setWidget(self._card_host)
        root.addWidget(self._card_area)

        self._empty_label = QLabel(
            "暂无运行中的任务：启动任一任务后这里会显示它的轨迹；"
            "想翻最近两天的历史，点右上角「看全部」"
        )
        self._empty_label.setObjectName("cardNote")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self._empty_label)

        # 主工作区：画面区 + 350px 日志侧栏
        workspace = QHBoxLayout()
        workspace.setSpacing(8)
        workspace.addWidget(self._build_canvas(), 1)
        workspace.addWidget(self._build_sidebar(), 0)
        root.addLayout(workspace, 1)

    def _make_text_button(self, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("secondaryButton")
        button.setFixedHeight(26)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _build_mode_switch(self) -> QWidget:
        host = QFrame()
        host.setObjectName("modeHost")
        host.setStyleSheet(_mode_host_style())
        self._mode_host = host
        layout = QHBoxLayout(host)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self._current_button = QPushButton("看当前")
        self._all_button = QPushButton("看全部")
        for button, mode in ((self._current_button, "current"), (self._all_button, "all")):
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(22)
            button.clicked.connect(lambda checked=False, m=mode: self._set_mode(m))
            layout.addWidget(button)
        self._current_button.setChecked(self._mode == "current")
        self._all_button.setChecked(self._mode == "all")
        self._paint_mode_buttons()
        return host

    def _paint_mode_buttons(self) -> None:
        for button, mode in ((self._current_button, "current"), (self._all_button, "all")):
            active = self._mode == mode
            button.setStyleSheet(
                "QPushButton{font-size:10px;font-weight:600;border:none;border-radius:6px;"
                "padding:0 10px;color:%s;background:%s;}"
                % (
                    "#ffffff" if active else theme.color("muted"),
                    theme.color("accent") if active else "transparent",
                )
            )

    def _build_canvas(self) -> QWidget:
        canvas = QFrame()
        canvas.setObjectName("panel")
        layout = QVBoxLayout(canvas)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(CardGlyph("list"))
        canvas_title = QLabel("任务画面")
        canvas_title.setObjectName("panelTitle")
        head.addWidget(canvas_title)
        # 只读提示并到标题右侧，不再单独占一行
        self._canvas_note = QLabel("点哪张卡就看哪个任务 · 画面只读，不能点击或输入")
        self._canvas_note.setObjectName("cardNote")
        self._canvas_note.setToolTip("画面只是实时预览，点击和输入都不会传到浏览器；要操作请到对应功能页")
        head.addWidget(self._canvas_note)
        head.addStretch(1)
        self._frames_button = QPushButton("显示画面")
        self._frames_button.setObjectName("secondaryButton")
        self._frames_button.setCheckable(True)
        self._frames_button.setChecked(self._show_frames)
        self._frames_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._frames_button.setFixedHeight(26)
        self._frames_button.setToolTip("关掉就不再画画面，任务照常跑（省性能）")
        self._frames_button.clicked.connect(self._toggle_frames)
        head.addWidget(self._frames_button)
        layout.addLayout(head)

        # 只显示「当前选中任务」的一路画面：点哪张卡就切到哪个任务。
        self._preview = QLabel("等待画面…")
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setMinimumHeight(160)
        self._preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._preview.setStyleSheet(_preview_style())
        layout.addWidget(self._preview, 1)

        self._canvas_empty = QLabel(
            "还没有选中任务：点上面任意一张任务卡，这里就显示它的实时画面"
        )
        self._canvas_empty.setObjectName("cardNote")
        self._canvas_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._canvas_empty)
        self._sync_frames_button()
        return canvas

    def _sync_frames_button(self) -> None:
        self._frames_button.setChecked(self._show_frames)
        self._frames_button.setText("隐藏画面" if self._show_frames else "显示画面")

    def _toggle_frames(self, checked: bool = False) -> None:
        """显示 / 不显示画面：关掉只是不画，任务和日志照常。"""
        self._show_frames = bool(checked)
        _save_show_frames(self._show_frames)
        self._sync_frames_button()
        if not self._show_frames:
            self._pending_frames.clear()
        self._load_frame(self._preview_key)

    def _refresh_canvas(self) -> None:
        """画面只看当前选中的任务；没选中又没人跑就显示提示。"""
        key = self._current or next(
            (item for item in self._order if self._running.get(item)), ""
        )
        if key != self._preview_key:
            self._preview_key = key
            self._preview_pixmap = None
            self._scaled_signature = None
        has_task = bool(key)
        self._preview.setVisible(has_task)
        self._canvas_empty.setVisible(not has_task)
        if not has_task:
            return
        self._load_frame(key)

    def _load_frame(self, key: str) -> None:
        """给当前任务贴最近一帧；没有就显示占位文案。"""
        if not key:
            return
        if self._preview_pixmap is None:
            self._scaled_signature = None
        if not self._show_frames:
            self._preview_pixmap = None
            self._preview.setPixmap(QPixmap())
            self._preview.setText("画面已关闭\n点右上角「显示画面」打开（任务照常在跑）")
            return
        if not self._running.get(key):
            # 任务已经结束：不管还有没有残留帧，都不再显示
            self._preview_pixmap = None
            self._preview.setPixmap(QPixmap())
            self._preview.setText("任务已结束，画面已关闭")
            return
        if self._preview_pixmap is None:
            data = FRAME_BUS.latest(key)
            if data:
                image = QImage.fromData(data)
                if not image.isNull():
                    self._preview_pixmap = QPixmap.fromImage(image)
        if self._preview_pixmap is None or self._preview_pixmap.isNull():
            self._preview.setPixmap(QPixmap())
            if not self._running.get(key):
                self._preview.setText("任务已结束，画面已关闭")
            else:
                self._preview.setText("等待画面…\n任务一开始就会推实时画面")
            return
        target = self._preview.size()
        if target.width() <= 0 or target.height() <= 0:
            return
        # 缩放 1080p 是几十毫秒的活：帧没变、尺寸没变就别反复算，
        # 否则每 150ms 一次的刷新会把主线程拖得一卡一卡。
        signature = (key, self._frame_version, target.width(), target.height())
        if signature == self._scaled_signature:
            return
        # 铺满 + 左上角对齐裁切（和后台解码保持一致）
        filled = self._preview_pixmap.scaled(
            target,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._preview.setText("")
        self._preview.setPixmap(filled.copy(0, 0, target.width(), target.height()))
        self._scaled_signature = signature

    def _on_frame(self, key: str, data: bytes) -> None:
        if not self._show_frames:
            return
        self._pending_frames[str(key or "")] = data
        if not self._frame_timer.isActive():
            self._frame_timer.start(FRAME_REFRESH_MS)

    def _flush_frames(self) -> None:
        pending, self._pending_frames = self._pending_frames, {}
        # 隐藏时不启动解码：线程池解出来的图没人看，纯耗 CPU 和 IO。
        if not self.isVisible():
            return
        if not self._show_frames or not self._preview_key:
            return
        if not self._running.get(self._preview_key):
            return
        data = pending.get(self._preview_key)
        if not data or self._decode_busy:
            # 上一帧还在解就丢掉这一帧：排队只会越积越卡，画面本来就是"看最新的"
            return
        target = self._preview.size()
        if target.width() <= 0 or target.height() <= 0:
            return
        self._decode_seq += 1
        self._decode_busy = True
        self._decode_pool.start(
            _FrameDecodeJob(
                self._decode_signals,
                self._preview_key,
                data,
                self._decode_seq,
                (target.width(), target.height()),
            )
        )

    def _on_decoded(self, key: str, seq: int, image: QImage) -> None:
        """后台解码完成：主线程只贴图（1~2ms）。"""
        self._decode_busy = False
        if image.isNull() or seq <= self._applied_seq:
            return
        if key != self._preview_key or not self._show_frames:
            return
        if not self._running.get(key):
            return
        self._applied_seq = seq
        self._preview_pixmap = QPixmap.fromImage(image)
        self._scaled_signature = None
        self._preview.setText("")
        self._preview.setPixmap(self._preview_pixmap)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._preview_key:
            self._load_frame(self._preview_key)

    def _build_sidebar(self) -> QWidget:
        side = QFrame()
        side.setObjectName("panel")
        side.setFixedWidth(SIDEBAR_WIDTH)
        side.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        head = QFrame()
        head.setObjectName("dashboardSideHead")
        head.setFixedHeight(34)
        head.setStyleSheet(_side_head_style())
        self._side_head = head
        head_layout = QHBoxLayout(head)
        head_layout.setContentsMargins(10, 0, 8, 0)
        head_layout.setSpacing(6)
        self._side_dot = QLabel("●")
        self._side_dot.setStyleSheet("font-size:8px;color:%s;" % theme.color("muted"))
        head_layout.addWidget(self._side_dot)
        self._side_name = QLabel("未选择任务")
        self._side_name.setStyleSheet(
            "font-size:11px;font-weight:600;color:%s;" % theme.color("subtext")
        )
        head_layout.addWidget(self._side_name, 1)
        self._copy_button = self._make_link_button("复制")
        self._copy_button.clicked.connect(self._copy_logs)
        self._export_button = self._make_link_button("导出")
        self._export_button.clicked.connect(self._export_logs)
        self._clear_button = self._make_link_button("清空")
        self._clear_button.clicked.connect(self._clear_logs)
        for button in (self._copy_button, self._export_button, self._clear_button):
            head_layout.addWidget(button)
        layout.addWidget(head)

        self._side_terminal = _TerminalView(10)
        self._side_terminal.setStyleSheet(
            "QTextBrowser#dashboardTerminal{background:%s;border:none;padding:8px;}"
            % _terminal_bg()
        )
        layout.addWidget(self._side_terminal, 1)
        return side

    def _make_link_button(self, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("secondaryButton")
        button.setFlat(True)
        button.setFixedHeight(22)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(
            "QPushButton{font-size:10px;font-weight:500;color:%s;background:transparent;"
            "border:none;padding:0 4px;}"
            % theme.color("muted")
        )
        return button

    # ---------------------------------------------------------------- 对外接口
    def bind_sources(self, sources: List[Tuple[str, str]]) -> None:
        """登记「任务键 → 显示名」，之后这些键的日志都会进大屏。"""
        for key, label in sources:
            LOG_BUS.register(key, label)

    def set_task_running(self, key: str, running: bool, message: str = "") -> None:
        key = str(key or "")
        if not key:
            return
        was_running = self._running.get(key, False)
        if running:
            # 新的一轮：之前从大屏移除过的，也该回来了
            if key in self._dismissed:
                self._dismissed.discard(key)
                _save_dismissed(self._dismissed)
        self._running[key] = bool(running)
        if running:
            if not was_running or key not in self._started_at:
                self._started_at[key] = time.monotonic()
        else:
            self._started_at.pop(key, None)
        card = self._ensure_card(key)
        if card is not None:
            card.set_running(bool(running))
            # 开始新一轮、或这一轮结束，进度条都不该留着旧数字
            card.clear_progress()
            if not running:
                card.set_uptime(0)
                # 任务结束就把这一路画面作废：结束了就不该还能看画面
                FRAME_BUS.clear(key)
                if key == self._preview_key:
                    self._preview_pixmap = None
                    self._load_frame(key)
        self._sync_uptime_timer()
        if running and not self._current:
            self._select(key)
        if message and running:
            LOG_BUS.publish(key, message, "信息")
        self._refresh_summary()
        self._apply_filter()

    def set_pause_keys(self, keys) -> None:
        """告诉大屏哪些任务真有暂停能力（没能力的别摆假按钮）。"""
        self._pause_keys = {str(key or "") for key in (keys or ())}
        for key, card in self._cards.items():
            card.set_pause_supported(key in self._pause_keys)

    def set_task_paused(self, key: str, paused: bool) -> None:
        card = self._cards.get(str(key or ""))
        if card is not None:
            card.set_paused(bool(paused))

    def set_task_progress(self, key: str, done: int, total: int) -> None:
        """主窗口定时喂进来的进度（第几个 / 共几个）。"""
        card = self._cards.get(str(key or ""))
        if card is not None:
            card.set_progress(done, total)

    def running_keys(self) -> List[str]:
        """当前正在跑的任务键（状态栏入口优先选这些）。"""
        return [key for key, value in self._running.items() if value]

    def is_running(self, key: str) -> bool:
        return bool(self._running.get(str(key or ""), False))

    def _sync_uptime_timer(self) -> None:
        if any(self._running.values()):
            if not self._uptime_timer.isActive():
                self._uptime_timer.start()
            self._tick_uptime()
        else:
            self._uptime_timer.stop()

    def _tick_uptime(self) -> None:
        # 隐藏时连时长都不刷：每条 started_at 都要改一次文字，白占主线程。
        if not self.isVisible():
            return
        now = time.monotonic()
        for key, started in list(self._started_at.items()):
            card = self._cards.get(key)
            if card is not None:
                card.set_uptime(now - started)
        self._refresh_canvas()

    def set_log_eraser(self, eraser) -> None:
        """注入「删库」回调，签名 (source_key) -> int。"""
        self._log_eraser = eraser

    def set_max_lines(self, lines: int) -> None:
        try:
            value = max(100, int(lines))
        except (TypeError, ValueError):
            return
        self._max_lines = value
        self._side_terminal.set_max_lines(value)
        for card in self._cards.values():
            card.set_max_lines(value)

    def select_task(self, key: str) -> None:
        """外部跳转：选中某个任务（功能页的「查看实况」用）。"""
        self._ensure_card(str(key or ""))
        self._select(str(key or ""))

    def showEvent(self, event) -> None:
        """切回大屏时按总线里的历史整块重灌，避免隐藏期间的日志丢在侧栏外。"""
        super().showEvent(event)
        self._materialize_cards()
        if self._current:
            self._side_terminal.fill(LOG_BUS.history(self._current))

    def _materialize_cards(self) -> None:
        """把总线上已有历史的来源都变成卡片（启动回灌 / 切回页面时用）。"""
        for key in LOG_BUS.keys():
            if key in self._dismissed:
                continue
            if LOG_BUS.count(key):
                self._ensure_card(key)
        for card in self._cards.values():
            card.seed_from_history(LOG_BUS.history(card.key)[-CARD_LINES:])
            card.refresh_stats()
            card.set_running(self._running.get(card.key, False))
        # 只在第一次（开机/首次进页面）自动落到最近有日志的任务；用户删过卡之后再回来，
        # 不要自作主张又选一个，否则看着像"删掉的又回来了"。
        if not self._current and not self._auto_selected:
            candidates = [key for key in self._order if LOG_BUS.count(key)]
            if candidates:
                latest = max(candidates, key=lambda k: LOG_BUS.last_time(k))
                self._select(latest)
                self._auto_selected = True
        self._apply_filter()
        self._refresh_summary()
        self._refresh_canvas()
        self._refresh_index()
        if self._current:
            self._side_terminal.fill(LOG_BUS.history(self._current))

    # ---------------------------------------------------------------- 卡片管理
    def _ensure_card(self, key: str) -> Optional[TaskCard]:
        key = str(key or "")
        if not key:
            return None
        card = self._cards.get(key)
        if card is not None:
            return card
        if key in self._dismissed:
            return None
        card = TaskCard(key, LOG_BUS.label(key) or key, self._card_host)
        card.clicked.connect(self._select)
        card.stop_clicked.connect(self._request_stop)
        card.pause_clicked.connect(self.pause_requested.emit)
        card.close_clicked.connect(self._dismiss)
        card.zoom_requested.connect(self._open_zoom)
        card.set_pause_supported(key in self._pause_keys)
        card.set_running(self._running.get(key, False))
        card.refresh_stats()
        self._cards[key] = card
        self._order.append(key)
        # 插到 stretch 之前，保持左对齐
        self._card_row.insertWidget(self._card_row.count() - 1, card)
        # 卡片高度是按内容算的（高 DPI 会更高），卡片区跟着长，别把卡裁掉
        if card.height() + 26 > self._card_area.height():
            self._card_area.setFixedHeight(card.height() + 26)
        return card

    def _request_stop(self, key: str) -> None:
        """卡片上点「停止」：立刻变成「停止中」，再交给主窗口去停真正的任务。

        以前这里是直接 emit，按钮不变化 —— 用户看着像没点上，会连点好几次。
        """
        key = str(key or "")
        if not self._running.get(key):
            return
        card = self._cards.get(key)
        if card is not None:
            card.set_stopping(True)
        self.stop_requested.emit(key)
        # 兜底：worker 因故没退出（或根本没有 worker）时按钮要能恢复，不能永久卡死
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda k=key, t=timer: self._reset_stopping(k, t))
        timer.start(20000)
        self._stop_timers.append(timer)

    def _reset_stopping(self, key: str, timer: QTimer) -> None:
        if timer in self._stop_timers:
            self._stop_timers.remove(timer)
        timer.deleteLater()
        card = self._cards.get(key)
        if card is not None and self._running.get(key):
            card.set_stopping(False)

    def _dismiss(self, key: str) -> None:
        key = str(key or "")
        if self._running.get(key):
            show_floating_toast(self, "任务运行中不能移除，先点「停止」", "warning")
            return
        card = self._cards.pop(key, None)
        if card is not None:
            self._order = [k for k in self._order if k != key]
            self._card_row.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._dismissed.add(key)
        _save_dismissed(self._dismissed)
        FRAME_BUS.clear(key)
        # 不自动跳到下一张：以前一跳，用户以为"删了还在"
        if self._current == key:
            self._select("")
        self._apply_filter()
        self._refresh_summary()

    def _apply_filter(self) -> None:
        """看当前 = 只留运行中的卡；看全部 = 有日志的卡都留。"""
        visible = 0
        for key in self._order:
            card = self._cards.get(key)
            if card is None:
                continue
            if self._mode == "current":
                show = self._running.get(key, False) or key == self._current
            else:
                show = LOG_BUS.count(key) > 0 or self._running.get(key, False) or key == self._current
            card.setVisible(show)
            visible += 1 if show else 0
        self._empty_label.setVisible(visible == 0)
        self._card_area.setVisible(visible > 0)
        self._refresh_index()

    def _refresh_index(self) -> None:
        # 用 isHidden 而不是 isVisible：页面还没显示到屏幕上时 isVisible 恒为 False，
        # 会把序号算成 0 / 0。
        keys = [k for k in self._order if k in self._cards and not self._cards[k].isHidden()]
        total = len(keys)
        index = keys.index(self._current) + 1 if self._current in keys else 0
        self._index_label.setText("第 %d / %d" % (index, total))

    def _refresh_summary(self) -> None:
        running = sum(1 for k, v in self._running.items() if v)
        self._running_pill.set_text("运行中 %d" % running)
        self._running_pill.set_tone("ok" if running else "neutral")
        self._log_total_pill.set_text("日志 %d" % LOG_BUS.total())
        if running != getattr(self, "_last_running_count", -1):
            self._last_running_count = running
            self.running_count_changed.emit(running)

    # ---------------------------------------------------------------- 选择
    def _select(self, key: str) -> None:
        key = str(key or "")
        if key and key not in self._cards:
            self._ensure_card(key)
        self._current = key or None
        for card_key, card in self._cards.items():
            card.set_selected(card_key == self._current)
        if not self._current:
            self._side_name.setText("未选择任务")
            self._side_terminal.clear()
        else:
            label = LOG_BUS.label(self._current) or self._current
            self._side_name.setText(label)
            self._side_terminal.fill(LOG_BUS.history(self._current))
        self._refresh_canvas()
        self._refresh_index()

    def _step(self, delta: int) -> None:
        keys = [k for k in self._order if k in self._cards and not self._cards[k].isHidden()]
        if not keys:
            return
        index = keys.index(self._current) if self._current in keys else 0
        self._select(keys[max(0, min(len(keys) - 1, index + delta))])

    def _set_mode(self, mode: str) -> None:
        self._mode = "all" if mode == "all" else "current"
        _save_scope(self._mode)
        self._current_button.setChecked(self._mode == "current")
        self._all_button.setChecked(self._mode == "all")
        self._paint_mode_buttons()
        self._apply_filter()

    # ---------------------------------------------------------------- 总线事件
    def _on_line(self, key: str, entry: LogEntry) -> None:
        card = self._ensure_card(key)
        if card is not None:
            card.push_entry(entry)
        if key not in self._pending:
            self._pending.append(key)
            self._flush_timer.start(FLUSH_INTERVAL_MS)
        if key == self._current and self.isVisible():
            self._side_terminal.append_entry(entry)

    def _flush_cards(self) -> None:
        keys, self._pending = self._pending, []
        # 不在前台就不重建界面：这套刷新由日志驱动，隐藏时照样每 150ms
        # 重排所有卡片，切到别的页面还在抢主线程（实测三张卡一次几十毫秒）。
        # 隐藏期间的日志不会丢——showEvent 会按总线历史整块重灌。
        if not self.isVisible():
            return
        for key in keys:
            card = self._cards.get(key)
            if card is not None:
                card.refresh_stats()
                card.render_terminal()
        self._refresh_canvas()
        self._refresh_summary()
        self._apply_filter()

    def _on_cleared(self, key: str) -> None:
        card = self._cards.get(str(key or ""))
        if card is not None:
            card.reset_entries()
            card.refresh_stats()
        if key == self._current:
            self._side_terminal.clear()
        self._refresh_summary()

    def _open_zoom(self, key: str) -> None:
        """双击卡片：放大看这个任务的全部轨迹。"""
        key = str(key or "")
        if not key:
            return
        label = LOG_BUS.label(key) or key
        dialog = QDialog(self)
        dialog.setWindowTitle("运行轨迹 · %s" % label)
        dialog.resize(780, 480)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        terminal = _TerminalView(11)
        terminal.set_max_lines(self._max_lines)
        terminal.fill(LOG_BUS.history(key))
        layout.addWidget(terminal, 1)
        close_button = QPushButton("关闭")
        close_button.setObjectName("secondaryButton")
        close_button.setFixedHeight(28)
        close_button.clicked.connect(dialog.accept)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(close_button)
        layout.addLayout(footer)
        dialog.exec()

    # ---------------------------------------------------------------- 日志操作
    def _copy_logs(self) -> None:
        text = self._export_text()
        if not text:
            show_floating_toast(self, "当前任务还没有日志", "warning")
            return
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(text)
        show_floating_toast(self, "已复制 %d 行运行轨迹" % len(LOG_BUS.history(self._current or "")))

    def _export_logs(self) -> None:
        text = self._export_text()
        if not text:
            show_floating_toast(self, "当前任务还没有日志", "warning")
            return
        default_name = "%s_日志_%s.txt" % (
            LOG_BUS.label(self._current or "") or "任务",
            datetime.now().strftime("%Y%m%d_%H%M%S"),
        )
        path, _filter = QFileDialog.getSaveFileName(
            self, "导出运行日志", default_name, "文本文件 (*.txt)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        except OSError as error:
            show_floating_toast(self, "导出失败：%s" % error, "error")
            return
        show_floating_toast(self, "已导出到 %s" % path)

    def _export_text(self) -> str:
        entries = LOG_BUS.history(self._current or "")
        if not entries:
            return ""
        head = [
            "任务：%s" % (LOG_BUS.label(self._current or "") or "未知任务"),
            "导出时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "日志条数：%d" % len(entries),
            "",
        ]
        body = ["[%s] %s" % (entry.time, entry.message.strip()) for entry in entries]
        return "\n".join(head + body)

    def _clear_logs(self) -> None:
        if not self._current:
            return
        key = self._current
        LOG_BUS.clear(key)
        # 库里也删掉同一任务的记录，否则重启回灌时又会出现。
        if callable(self._log_eraser):
            try:
                self._log_eraser(key)
            except Exception:  # noqa: BLE001 - 删库失败不影响界面已清空
                pass
        show_floating_toast(self, "已清空该任务的运行日志")

    # ---------------------------------------------------------------- 主题
    def refresh_theme(self) -> None:
        # 这两块以前只在建页面时取过一次颜色，切主题后就是"黑模式里一块白"
        self._mode_host.setStyleSheet(_mode_host_style())
        self._side_head.setStyleSheet(_side_head_style())
        self._paint_mode_buttons()
        self._running_pill.refresh_theme()
        self._log_total_pill.refresh_theme()
        for card in self._cards.values():
            card.refresh_theme()
        self._side_name.setStyleSheet(
            "font-size:11px;font-weight:600;color:%s;" % theme.color("subtext")
        )
        self._preview.setStyleSheet(_preview_style())
        self._side_terminal.setStyleSheet(
            "QTextBrowser#dashboardTerminal{background:%s;border:none;padding:8px;}"
            % _terminal_bg()
        )
        self._refresh_canvas()
        self._side_terminal.fill(LOG_BUS.history(self._current or ""))
