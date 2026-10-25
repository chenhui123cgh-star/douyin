"""抖鲸私信助手 · 启动激活窗口（现代商务 · 横版分栏 · 全新排版）。

完全重写，不复用旧版任何 UI 与排版：
- 横向分栏布局：左侧深海军蓝品牌区（logo / 产品名 / 运行状态胶囊 / 装饰水印），
  右侧白色表单区（公告栏 + 三段页签 + 表单堆栈）。
- 三段页签：登录 / 注册 / 账户管理；账户管理页以「图标卡片」进入
  卡密续费 / 以卡充卡 / 解绑设备 / 卡密解绑 / 修改密码 五个子表单。
- 无副标题；窗口控制按钮置于品牌区右上角。

功能与信号契约与原版完全一致：账号登录 / 注册 / 卡密续费 / 解绑设备 /
修改密码 / 以卡充卡 / 卡密解绑 / 记住密码 / 自动登录 / 忘记密码 /
开发者入口 / 顶部公告栏。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from PySide6.QtCore import (
    QByteArray, QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, Property,
    QTimer, Signal, QThread,
)
from PySide6.QtGui import (
    QColor, QFontMetrics, QIcon, QImage, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QFrame, QGraphicsDropShadowEffect,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from .kauth_client import AuthSession, KauthClient

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# ---------------- 页面编号 ----------------
PAGE_LOGIN = 0
PAGE_REGISTER = 1
PAGE_MANAGE = 2
PAGE_RENEW = 3
PAGE_UNBIND = 4
PAGE_CHANGE_PW = 5
PAGE_RECHARGE_KA = 6
PAGE_UNBIND_CARD = 7

# 页签编号
TAB_LOGIN = 0
TAB_REGISTER = 1
TAB_MANAGE = 2

# ---------------- 窗口尺寸 ----------------
_WIN_W, _WIN_H = 920, 600
_SHADOW = 22          # 窗口四周阴影留白
_LEFT_W = 336         # 品牌区宽度
_DRAG_H = 116          # 顶部拖动热区高度（按钮行 + 公告行）

# ---------------- 内嵌线性图标（24x24 viewBox，stroke 风格） ----------------

_SVG_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="none" stroke="{color}" stroke-width="1.7" '
    'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
)

_SVG_BODIES = {
    "user": '<circle cx="12" cy="8" r="3.6"/><path d="M4.5 20c1.4-3.4 4.2-5 7.5-5s6.1 1.6 7.5 5"/>',
    "lock": '<rect x="5" y="10.5" width="14" height="9" rx="2"/>'
            '<path d="M8 10.5V7.8a4 4 0 0 1 8 0v2.7"/>',
    "key": '<circle cx="8" cy="15" r="3.8"/><path d="M11 12.2 20 3.2"/>'
           '<path d="M15.8 7.4l2.6 2.6"/><path d="M13.4 9.8l1.8 1.8"/>',
    "card": '<rect x="3" y="6" width="18" height="12" rx="2"/>'
            '<path d="M3 10h18"/>',
    "renew": '<path d="M20 12a8 8 0 1 1-2.34-5.66"/>'
             '<path d="M20 3v5h-5"/>',
    "repeat": '<path d="M17 3l4 4-4 4"/><path d="M21 7H7"/>'
              '<path d="M7 21l-4-4 4-4"/><path d="M3 17h14"/>',
    "unlink": '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>'
              '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    "unlock": '<rect x="5" y="10.5" width="14" height="9" rx="2"/>'
              '<path d="M8 10.5V7.8a4 4 0 0 1 7.9-1.2"/>',
    "back": '<path d="M19 12H5"/><path d="M12 19l-7-7 7-7"/>',
    "bell": '<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/>'
            '<path d="M13.73 21a2 2 0 0 1-3.46 0"/>',
}

# 复选框「对号」自绘：见 _CheckBox 类，不依赖外部资源。



class _Worker(QThread):
    """后台执行网络操作，避免阻塞界面。"""

    done = Signal(object)

    def __init__(self, fn, *args, parent=None):
        super().__init__(parent)
        self._fn, self._args = fn, args

    def run(self):
        try:
            self.done.emit(self._fn(*self._args))
        except Exception as exc:  # noqa: BLE001
            self.done.emit(AuthSession(False, str(exc)))


def _pix_from_svg(xml: str, size: int) -> QPixmap:
    img = QImage.fromData(QByteArray(xml.encode("utf-8")))
    if img.isNull():
        return QPixmap(size, size)
    pix = QPixmap.fromImage(img)
    return pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)


def _svg_icon(body: str, color: str, size: int = 17) -> QIcon:
    return QIcon(_pix_from_svg(_SVG_TEMPLATE.format(color=color, body=body), size))


def _logo_pix(path: Path, size: int, radius: int) -> QPixmap:
    """把品牌图裁成圆角方形，供品牌区展示 logo。"""
    src = QPixmap(str(path))
    if src.isNull():
        src = QPixmap(size, size)
        src.fill(Qt.GlobalColor.transparent)
    src = src.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, size, size, radius, radius)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, src)
    p.end()
    return out


class _BrandPanel(QFrame):
    """品牌区：深蓝渐变 + 流动光斑动态效果。"""

    def __init__(self, logo_path: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._wm = QPixmap()
        p = Path(logo_path)
        if p.exists():
            self._wm = QPixmap(str(p))
        self._t = 0
        from PySide6.QtCore import QTimer
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(50)

    def _tick(self):
        self._t += 0.015
        self.update()

    def paintEvent(self, e):
        import math
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect()

        grad = QLinearGradient(r.topLeft(), r.bottomRight())
        grad.setColorAt(0.0, QColor("#1e3a5f"))
        grad.setColorAt(1.0, QColor("#0f172a"))
        p.fillRect(r, grad)

        p.setPen(Qt.PenStyle.NoPen)

        # 流动光斑1
        x1 = r.width() * (0.3 + 0.25 * math.sin(self._t))
        y1 = r.height() * (0.25 + 0.15 * math.cos(self._t * 0.8))
        g1 = QRadialGradient(QPointF(x1, y1), 180)
        g1.setColorAt(0.0, QColor(59, 130, 246, 40))
        g1.setColorAt(1.0, QColor(59, 130, 246, 0))
        p.setBrush(g1)
        p.drawEllipse(QPointF(x1, y1), 180, 180)

        # 流动光斑2
        x2 = r.width() * (0.7 + 0.2 * math.cos(self._t * 0.7))
        y2 = r.height() * (0.7 + 0.15 * math.sin(self._t * 0.9))
        g2 = QRadialGradient(QPointF(x2, y2), 150)
        g2.setColorAt(0.0, QColor(99, 102, 241, 30))
        g2.setColorAt(1.0, QColor(99, 102, 241, 0))
        p.setBrush(g2)
        p.drawEllipse(QPointF(x2, y2), 150, 150)

        p.end()


class _CheckBox(QCheckBox):
    """自绘勾选框：蓝底白勾圆角指示器，不依赖外部资源（修复 QSS 图片失效问题）。"""

    _SIZE = 17

    def __init__(self, text: str = "", parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(24)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        sz = self._SIZE
        y = (self.height() - sz) / 2.0
        r = QRectF(0, y, sz, sz)
        hover = self.underMouse()
        if self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2563EB"))
            p.drawRoundedRect(r, 5, 5)
            pen = QPen(QColor("#FFFFFF"), 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath(QPointF(r.x() + 4.2, r.center().y() + 0.2))
            path.lineTo(QPointF(r.x() + 7.3, r.center().y() + 3.2))
            path.lineTo(QPointF(r.x() + 13.0, r.center().y() - 3.4))
            p.drawPath(path)
        else:
            p.setPen(QPen(QColor("#2563EB") if hover else QColor("#CBD5E1"), 1.5))
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(r, 5, 5)
        p.setPen(QColor("#475569"))
        p.setFont(self.font())
        p.drawText(QRectF(sz + 8, 0, self.width() - sz - 8, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   self.text())
        p.end()


class _TabSlider(QWidget):
    """滑动式页签：白色滑块跟随选中项平滑滑动（现代商务风格）。"""

    _H = 42

    def __init__(self, items: tuple, on_switch, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._items = items
        self._on_switch = on_switch
        self._btns: list[QToolButton] = []
        self._checked = 0
        self._slider_x = 0.0
        self._slider_w = 0.0
        self.setFixedHeight(self._H)
        self.setStyleSheet("background:transparent;")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        for i, text in enumerate(items):
            b = QToolButton(self)
            b.setText(text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                "QToolButton{background:transparent;border:none;border-radius:9px;"
                "color:#64748B;font-size:13px;font-weight:600;min-height:32px;padding:0 6px;}"
                "QToolButton:hover{color:#1E40AF;}"
                "QToolButton:checked{color:#FFFFFF;}"
            )
            b.clicked.connect(lambda _=False, idx=i: self._click(idx))
            self._group.addButton(b, i)
            self._btns.append(b)
            lay.addWidget(b, 1)
        self._btns[0].setChecked(True)

        self._anim_x = QPropertyAnimation(self, b"slider_x", self)
        self._anim_x.setDuration(200)
        self._anim_x.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim_w = QPropertyAnimation(self, b"slider_w", self)
        self._anim_w.setDuration(200)
        self._anim_w.setEasingCurve(QEasingCurve.Type.OutCubic)

    # 滑块位置（供动画使用）
    @Property(float)
    def slider_x(self):
        return self._slider_x

    @slider_x.setter
    def slider_x(self, v):
        self._slider_x = v
        self.update()

    @Property(float)
    def slider_w(self):
        return self._slider_w

    @slider_w.setter
    def slider_w(self, v):
        self._slider_w = v
        self.update()

    def _click(self, idx: int):
        self._on_switch(idx)

    def set_checked(self, idx: int, animate: bool = True):
        if 0 <= idx < len(self._btns):
            self._checked = idx
            self._btns[idx].setChecked(True)
            if animate:
                self._animate(idx)
            else:
                self._snap(idx)

    def _target(self, idx: int) -> tuple:
        b = self._btns[idx]
        return float(b.x()), float(b.width())

    def _snap(self, idx: int):
        x, w = self._target(idx)
        self._slider_x = x
        self._slider_w = w
        self.update()

    def _animate(self, idx: int):
        x, w = self._target(idx)
        for anim, prop, val in ((self._anim_x, "_slider_x", x),
                                (self._anim_w, "_slider_w", w)):
            anim.stop()
            anim.setStartValue(float(getattr(self, prop)))
            anim.setEndValue(val)
            anim.start()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#EEF2F7"))
        p.drawRoundedRect(QRectF(r), 12, 12)
        if self._slider_w > 0:
            iy = 4.0
            sr = QRectF(self._slider_x, iy,
                        self._slider_w, r.height() - iy * 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2563EB"))
            p.drawRoundedRect(sr, 9, 9)
        p.end()

    def showEvent(self, e):
        super().showEvent(e)
        self._snap(self._checked)


class _MarqueeLabel(QWidget):
    """公告跑马灯：文字超宽时向左循环慢速滚动，不超宽则左对齐静态显示。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._text = ""
        self._off = 0.0
        self._speed = 0.9          # 每 30ms 左移 0.9px ≈ 30px/s，慢速
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._step)

    def set_text(self, t: str):
        self._text = t
        self._off = float(self.width())
        if self._text_w() > self.width() - 2:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _text_w(self) -> int:
        return self.fontMetrics().horizontalAdvance(self._text)

    def _step(self):
        self._off -= self._speed
        if self._off < -self._text_w() - 24:
            self._off = float(self.width())
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        fm = self.fontMetrics()
        tw = self._text_w()
        y = (self.height() + fm.ascent() - fm.descent()) / 2 - 1
        if tw > self.width() - 2:
            p.drawText(int(self._off), int(y), self._text)
        else:
            p.drawText(0, int(y), self._text)
        p.end()

    def showEvent(self, e):
        super().showEvent(e)
        if self._text_w() > self.width() - 2:
            self._timer.start()
        else:
            self._timer.stop()


class ActivationWindow(QDialog):
    """启动激活窗口：kauth 登录/注册/续费/管理等，成功后发 accepted 信号。"""

    accepted = Signal(AuthSession)
    dev_mode = Signal()

    def __init__(self, client: KauthClient, icon_path: Optional[str] = None):
        super().__init__()
        self._c = client
        self._busy = False
        self._worker: Optional[_Worker] = None
        self._drag_offset = None
        self._btns: dict[int, QPushButton] = {}
        self._qss = self._build_qss()

        self.setWindowTitle("抖鲸私信助手")
        if icon_path:
            self.setWindowIcon(QIcon(icon_path))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(_WIN_W, _WIN_H)

        self._build()
        self._center()
        self._notice()

    # ---------------------------------------------------------------- 样式

    def _build_qss(self) -> dict:
        """构建控件样式。"""
        return {
            "input": (
                "QLineEdit{background:#F8FAFC;border:1px solid #E2E8F0;"
                "border-radius:10px;padding:0 14px;font-size:13.5px;"
                "color:#0F172A;selection-background-color:#DBEAFE;}"
                "QLineEdit:hover{border-color:#CBD5E1;}"
                "QLineEdit:focus{background:#FFFFFF;border:1.5px solid #2563EB;}"
            ),
            "submit": (
                "QPushButton{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,"
                "stop:0 #3B82F6,stop:1 #2563EB);color:#FFFFFF;border:none;"
                "border-radius:10px;font-size:15px;font-weight:600;}"
                "QPushButton:hover{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,"
                "stop:0 #2563EB,stop:1 #1D4ED8);}"
                "QPushButton:pressed{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,"
                "stop:0 #1D4ED8,stop:1 #1E40AF);}"
                "QPushButton:disabled{background:#9DB8E8;color:#EAF1FF;}"
            ),
            "link": (
                "QPushButton{border:none;color:#2563EB;font-size:12.5px;"
                "background:transparent;min-height:20px;padding:0 4px;font-weight:600;}"
                "QPushButton:hover{color:#1D4ED8;text-decoration:underline;}"
            ),
            "back": (
                "QPushButton{border:none;color:#64748B;font-size:12.5px;"
                "background:transparent;min-height:20px;padding:0 2px;font-weight:600;}"
                "QPushButton:hover{color:#2563EB;}"
            ),
            "winbtn": (
                "QPushButton{background:transparent;border:none;border-radius:8px;"
                "color:#64748B;font-size:19px;font-weight:500;min-width:46px;max-width:46px;"
                "min-height:32px;max-height:32px;}"
                "QPushButton:hover{background:#F1F5F9;color:#0F172A;}"
            ),
            "winbtn_close": (
                "QPushButton{background:transparent;border:none;border-radius:8px;"
                "color:#64748B;font-size:19px;font-weight:500;min-width:46px;max-width:46px;"
                "min-height:32px;max-height:32px;}"
                "QPushButton:hover{background:#FEE2E2;color:#DC2626;}"
            ),
            "dev": (
                "QPushButton{border:none;color:#94A3B8;font-size:11px;"
                "background:transparent;min-height:18px;padding:0 4px;}"
                "QPushButton:hover{color:#2563EB;text-decoration:underline;}"
            ),
            "mcard": (
                "QFrame#mCard{background:#F8FAFC;border:1px solid #E2E8F0;border-radius:12px;}"
                "QFrame#mCard:hover{background:#EFF6FF;border:1px solid #93C5FD;}"
            ),
        }

    # ---------------------------------------------------------------- 界面构建

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(_SHADOW, _SHADOW, _SHADOW, _SHADOW)
        root.setSpacing(0)

        shell = QFrame(self)
        shell.setObjectName("activationShell")
        shell.setStyleSheet("QFrame#activationShell{background:transparent;}")

        shadow = QGraphicsDropShadowEffect(shell)
        shadow.setBlurRadius(46)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(15, 23, 42, 90))
        shell.setGraphicsEffect(shadow)

        row = QHBoxLayout(shell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._build_brand(shell))
        row.addWidget(self._build_form(shell), 1)

        root.addWidget(shell)

    # ---- 深海军蓝品牌区 ----
    def _build_brand(self, parent: QWidget) -> QFrame:
        logo_path = str(self._logo_file())
        panel = _BrandPanel(logo_path, parent)
        panel.setObjectName("brandPanel")
        panel.setFixedWidth(_LEFT_W)
        panel.setStyleSheet(
            "QFrame#brandPanel{background:transparent;"
            "border-top-left-radius:18px;border-bottom-left-radius:18px;}"
        )

        v = QVBoxLayout(panel)
        v.setContentsMargins(22, 14, 22, 18)
        v.setSpacing(0)

        v.addStretch(4)

        # 中央 logo（带蓝色辉光）
        logo_lb = QLabel(panel)
        logo_lb.setPixmap(_logo_pix(self._logo_file(), 96, 26))
        logo_lb.setFixedSize(96, 96)
        logo_lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glow = QGraphicsDropShadowEffect(logo_lb)
        glow.setBlurRadius(38)
        glow.setOffset(0, 0)
        glow.setColor(QColor(59, 130, 246, 150))
        logo_lb.setGraphicsEffect(glow)
        v.addWidget(logo_lb, 0, Qt.AlignmentFlag.AlignHCenter)

        v.addSpacing(16)

        name = QLabel("抖鲸私信助手", panel)
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setStyleSheet(
            "color:#FFFFFF;font-size:24px;font-weight:700;background:transparent;"
        )
        v.addWidget(name)

        v.addSpacing(14)

        # 名称下方细装饰线
        line = QFrame(panel)
        line.setFixedSize(44, 2)
        line.setStyleSheet(
            "QFrame{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            "stop:0 rgba(255,255,255,0),stop:0.5 rgba(255,255,255,0.32),"
            "stop:1 rgba(255,255,255,0));border:none;}"
        )
        v.addWidget(line, 0, Qt.AlignmentFlag.AlignHCenter)

        v.addSpacing(16)

        # 运行状态胶囊
        pill = QFrame(panel)
        pill.setFixedHeight(30)
        pill.setStyleSheet(
            "QFrame{background:rgba(255,255,255,0.10);"
            "border:1px solid rgba(255,255,255,0.16);border-radius:15px;}"
        )
        ph = QHBoxLayout(pill)
        ph.setContentsMargins(15, 0, 15, 0)
        ph.setSpacing(7)
        dot = QLabel("●", pill)
        dot.setStyleSheet("color:#94A3B8;font-size:9px;background:transparent;")
        st = QLabel("检测中…", pill)
        st.setStyleSheet("color:#DCE6F5;font-size:12px;font-weight:600;background:transparent;")
        ph.addWidget(dot)
        ph.addWidget(st)
        v.addWidget(pill, 0, Qt.AlignmentFlag.AlignHCenter)
        self._pill_dot = dot
        self._pill_st = st
        pill.hide()

        v.addStretch(5)
        self._set_service_status()
        return panel

    def _set_service_status(self):
        """服务状态提示已移除。"""
        return

    # ---- 白色表单区 ----
    def _build_form(self, parent: QWidget) -> QFrame:
        panel = QFrame(parent)
        panel.setObjectName("formPanel")
        panel.setStyleSheet(
            "QFrame#formPanel{background:#FFFFFF;"
            "border-top-right-radius:18px;border-bottom-right-radius:18px;}"
        )

        v = QVBoxLayout(panel)
        v.setContentsMargins(40, 6, 16, 16)
        v.setSpacing(0)

        # 顶部：窗口控制按钮行（右对齐，左侧留白；页签不贴顶）
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        h.addStretch(1)
        mini = QPushButton("─", panel)
        mini.setCursor(Qt.CursorShape.PointingHandCursor)
        mini.setStyleSheet(self._qss["winbtn"])
        mini.clicked.connect(self.showMinimized)
        close = QPushButton("×", panel)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(self._qss["winbtn_close"])
        close.clicked.connect(self.reject)
        h.addWidget(mini, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(close, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addLayout(h)
        v.addSpacing(10)

        # 公告横幅（全宽信息条，在页签上方）
        v.addWidget(self._build_notice(panel))
        v.addSpacing(14)

        # 居中内容列：页签 + 表单堆栈（收敛宽度，不撑满表单区）
        col = QWidget(panel)
        col.setFixedWidth(380)
        col.setStyleSheet("background:transparent;")
        cv = QVBoxLayout(col)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self._build_tabs(col))
        cv.addSpacing(18)

        self._stack = QStackedWidget(col)
        self._stack.setStyleSheet("QStackedWidget{background:transparent;}")
        self._build_login()
        self._build_register()
        self._build_manage()
        self._build_renew()
        self._build_unbind()
        self._build_change_pw()
        self._build_recharge_ka()
        self._build_unbind_card()
        cv.addWidget(self._stack, 1)
        cv.addSpacing(12)

        self._hint = QLabel("", col)
        self._hint.setFixedHeight(20)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setStyleSheet("font-size:12px;color:#94A3B8;background:transparent;")
        cv.addWidget(self._hint)

        v.addWidget(col, 0, Qt.AlignmentFlag.AlignHCenter)
        v.addStretch(1)
        v.addLayout(self._build_bottom(panel))
        return panel

    # ---- 底部（开发者入口） ----
    def _build_bottom(self, parent: QWidget) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        dv = QPushButton("开发者入口", parent)
        dv.setCursor(Qt.CursorShape.PointingHandCursor)
        dv.setStyleSheet(self._qss["dev"])
        dv.clicked.connect(self._enter_dev)
        h.addWidget(dv)
        h.addStretch(1)
        return h

    # ---- 公告横幅（完整宽度） ----
    def _build_notice(self, parent: QWidget) -> QFrame:
        nb = QFrame(parent)
        nb.setObjectName("noticeBar")
        nb.setFixedHeight(38)
        nb.setStyleSheet(
            "QFrame#noticeBar{background:#F0F7FF;border:1px solid #DBEAFE;border-radius:10px;}"
            "QFrame#noticeBar QLabel{background:transparent;}"
        )
        h = QHBoxLayout(nb)
        h.setContentsMargins(14, 0, 14, 0)
        h.setSpacing(9)
        bell = QLabel(nb)
        bell.setPixmap(_pix_from_svg(_SVG_TEMPLATE.format(color="#2563EB", body=_SVG_BODIES["bell"]), 15))
        bell.setFixedSize(15, 15)
        self._nt = _MarqueeLabel(nb)
        self._nt.setStyleSheet("color:#1D4ED8;font-size:12px;background:transparent;")
        h.addWidget(bell)
        h.addWidget(self._nt, 1)
        return nb

    # ---- 三段页签（滑动式） ----
    def _build_tabs(self, parent: QWidget) -> _TabSlider:
        self._tabs = _TabSlider(("登录", "注册", "账户管理"), self._switch_tab, parent)
        return self._tabs

    # ---- 表单堆栈各页 ----

    def _page(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background:transparent;")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        w._lay = v  # type: ignore[attr-defined]
        return w

    def _field(self, ph: str, icon: Optional[str] = None, password: bool = False) -> QLineEdit:
        e = QLineEdit()
        e.setPlaceholderText(ph)
        e.setFixedHeight(46)
        e.setStyleSheet(self._qss["input"])
        if icon:
            e.addAction(_svg_icon(_SVG_BODIES[icon], "#94A3B8", 17),
                        QLineEdit.ActionPosition.LeadingPosition)
        if password:
            e.setEchoMode(QLineEdit.EchoMode.Password)
        return e

    def _build_login(self):
        w = self._page()
        self.f_user = self._field("用户名", "user")
        w._lay.addWidget(self.f_user)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.f_pass = self._field("密码", "lock", True)
        w._lay.addWidget(self.f_pass)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.ck_remember = _CheckBox("记住密码", w)
        self.ca_auto = _CheckBox("自动登录", w)
        row.addWidget(self.ck_remember)
        row.addWidget(self.ca_auto)
        row.addStretch(1)
        row.addWidget(self._link("忘记密码", PAGE_CHANGE_PW, w))
        w._lay.addLayout(row)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("登录", PAGE_LOGIN))  # type: ignore[attr-defined]
        self.f_user.returnPressed.connect(lambda: self._submit_page(PAGE_LOGIN))
        self.f_pass.returnPressed.connect(lambda: self._submit_page(PAGE_LOGIN))
        self._stack.addWidget(w)

    def _build_register(self):
        w = self._page()
        self.r_user = self._field("用户名", "user")
        w._lay.addWidget(self.r_user)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.r_pass = self._field("密码", "lock", True)
        w._lay.addWidget(self.r_pass)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.r_nick = self._field("昵称（可选）")
        w._lay.addWidget(self.r_nick)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.r_card = self._field("注册卡密", "card")
        w._lay.addWidget(self.r_card)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("注册", PAGE_REGISTER))  # type: ignore[attr-defined]
        for e in (self.r_user, self.r_pass, self.r_nick, self.r_card):
            e.returnPressed.connect(lambda: self._submit_page(PAGE_REGISTER))
        self._stack.addWidget(w)

    def _build_manage(self):
        w = self._page()
        grid = QGridLayout()
        grid.setSpacing(12)
        cards = (
            ("renew", "卡密续费", PAGE_RENEW),
            ("repeat", "以卡充卡", PAGE_RECHARGE_KA),
            ("unlink", "解绑设备", PAGE_UNBIND),
            ("unlock", "卡密解绑", PAGE_UNBIND_CARD),
            ("key", "修改密码", PAGE_CHANGE_PW),
            ("back", "返回登录", None),
        )
        for i, (ic, text, page) in enumerate(cards):
            grid.addWidget(self._mcard(ic, text, page, w), i // 2, i % 2)
        w._lay.addLayout(grid)  # type: ignore[attr-defined]
        w._lay.addStretch(1)  # type: ignore[attr-defined]
        self._stack.addWidget(w)

    def _build_renew(self):
        w = self._page()
        self.x_user = self._field("登录账号", "user")
        w._lay.addWidget(self.x_user)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.x_card = self._field("续费卡密", "card")
        w._lay.addWidget(self.x_card)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        row = QHBoxLayout()
        row.addWidget(self._back_link(w))
        row.addStretch(1)
        row.addWidget(self._link("以卡充卡", PAGE_RECHARGE_KA, w))
        w._lay.addLayout(row)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("立即续费", PAGE_RENEW))  # type: ignore[attr-defined]
        self.x_user.returnPressed.connect(lambda: self._submit_page(PAGE_RENEW))
        self.x_card.returnPressed.connect(lambda: self._submit_page(PAGE_RENEW))
        self._stack.addWidget(w)

    def _build_unbind(self):
        w = self._page()
        self.u_user = self._field("账号", "user")
        w._lay.addWidget(self.u_user)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.u_pass = self._field("密码", "lock", True)
        w._lay.addWidget(self.u_pass)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        row = QHBoxLayout()
        row.addWidget(self._back_link(w))
        row.addStretch(1)
        row.addWidget(self._link("卡密解绑", PAGE_UNBIND_CARD, w))
        w._lay.addLayout(row)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("解绑设备", PAGE_UNBIND))  # type: ignore[attr-defined]
        self.u_user.returnPressed.connect(lambda: self._submit_page(PAGE_UNBIND))
        self.u_pass.returnPressed.connect(lambda: self._submit_page(PAGE_UNBIND))
        self._stack.addWidget(w)

    def _build_change_pw(self):
        w = self._page()
        self.p_user = self._field("账号", "user")
        w._lay.addWidget(self.p_user)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.p_old = self._field("旧密码", "lock", True)
        w._lay.addWidget(self.p_old)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.p_new = self._field("新密码", "key", True)
        w._lay.addWidget(self.p_new)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        row = QHBoxLayout()
        row.addWidget(self._back_link(w))
        row.addStretch(1)
        w._lay.addLayout(row)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("保存修改", PAGE_CHANGE_PW))  # type: ignore[attr-defined]
        for e in (self.p_user, self.p_old, self.p_new):
            e.returnPressed.connect(lambda: self._submit_page(PAGE_CHANGE_PW))
        self._stack.addWidget(w)

    def _build_recharge_ka(self):
        w = self._page()
        self.k_from = self._field("源卡密", "card")
        w._lay.addWidget(self.k_from)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        self.k_to = self._field("目标卡密", "card")
        w._lay.addWidget(self.k_to)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        row = QHBoxLayout()
        row.addWidget(self._back_link(w))
        row.addStretch(1)
        w._lay.addLayout(row)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("立即充值", PAGE_RECHARGE_KA))  # type: ignore[attr-defined]
        self.k_from.returnPressed.connect(lambda: self._submit_page(PAGE_RECHARGE_KA))
        self.k_to.returnPressed.connect(lambda: self._submit_page(PAGE_RECHARGE_KA))
        self._stack.addWidget(w)

    def _build_unbind_card(self):
        w = self._page()
        self.uc_card = self._field("解绑卡密", "card")
        w._lay.addWidget(self.uc_card)  # type: ignore[attr-defined]
        w._lay.addSpacing(12)
        row = QHBoxLayout()
        row.addWidget(self._back_link(w))
        row.addStretch(1)
        w._lay.addLayout(row)  # type: ignore[attr-defined]
        w._lay.addSpacing(6)
        w._lay.addWidget(self._submit("确认解绑", PAGE_UNBIND_CARD))  # type: ignore[attr-defined]
        self.uc_card.returnPressed.connect(lambda: self._submit_page(PAGE_UNBIND_CARD))
        self._stack.addWidget(w)

    # ---- 管理功能卡片 ----
    def _mcard(self, icon: str, text: str, page: Optional[int], parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("mCard")
        card.setFixedHeight(64)
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.setStyleSheet(self._qss["mcard"])
        h = QHBoxLayout(card)
        h.setContentsMargins(14, 10, 14, 10)
        h.setSpacing(12)

        tile = QFrame(card)
        tile.setFixedSize(40, 40)
        tile.setStyleSheet("QFrame{background:#EAF2FE;border-radius:10px;}")
        tl = QHBoxLayout(tile)
        tl.setContentsMargins(0, 0, 0, 0)
        ic = QLabel(tile)
        ic.setPixmap(_pix_from_svg(
            _SVG_TEMPLATE.format(color="#2563EB", body=_SVG_BODIES[icon]), 20))
        ic.setFixedSize(20, 20)
        tl.addWidget(ic, 0, Qt.AlignmentFlag.AlignCenter)
        h.addWidget(tile)

        lb = QLabel(text, card)
        lb.setStyleSheet("color:#334155;font-size:13px;font-weight:600;background:transparent;")
        h.addWidget(lb)
        h.addStretch(1)

        if page is None:
            card.mousePressEvent = lambda e: self._switch_tab(TAB_LOGIN)  # type: ignore[assignment]
        else:
            card.mousePressEvent = lambda e, p=page: self._open_sub(p)  # type: ignore[assignment]
        return card

    # ---------------------------------------------------------------- 通用部件

    def _link(self, text: str, target: int, parent: QWidget) -> QPushButton:
        b = QPushButton(text, parent)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(self._qss["link"])
        b.clicked.connect(lambda _=False, t=target: self._open_sub(t))
        return b

    def _back_link(self, parent: QWidget) -> QPushButton:
        b = QPushButton("← 返回", parent)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(self._qss["back"])
        b.clicked.connect(lambda _=False: self._switch_tab(TAB_MANAGE))
        return b

    def _submit(self, text: str, page: int) -> QPushButton:
        b = QPushButton(text)
        b.setFixedHeight(46)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(self._qss["submit"])
        b.clicked.connect(lambda _=False, p=page: self._submit_page(p))
        self._btns[page] = b
        return b

    # ---------------------------------------------------------------- 交互逻辑

    def _switch_tab(self, tab: int):
        page = {TAB_LOGIN: PAGE_LOGIN, TAB_REGISTER: PAGE_REGISTER,
                TAB_MANAGE: PAGE_MANAGE}[tab]
        self._stack.setCurrentIndex(page)
        self._tabs.set_checked(tab)
        self._hint.setStyleSheet("font-size:12px;color:#94A3B8;background:transparent;")
        self._hint.setText("")

    def _open_sub(self, page: int):
        self._tabs.set_checked(TAB_MANAGE, animate=False)
        self._stack.setCurrentIndex(page)
        self._hint.setStyleSheet("font-size:12px;color:#94A3B8;background:transparent;")
        self._hint.setText("")

    def _collect(self, page: int) -> dict:
        if page == PAGE_LOGIN:
            return dict(user=self.f_user.text().strip(), passwd=self.f_pass.text())
        if page == PAGE_REGISTER:
            return dict(user=self.r_user.text().strip(), passwd=self.r_pass.text(),
                        nick=self.r_nick.text().strip(), card=self.r_card.text().strip())
        if page == PAGE_RENEW:
            return dict(user=self.x_user.text().strip(), card=self.x_card.text().strip())
        if page == PAGE_UNBIND:
            return dict(user=self.u_user.text().strip(), passwd=self.u_pass.text())
        if page == PAGE_CHANGE_PW:
            return dict(user=self.p_user.text().strip(), old=self.p_old.text(), new=self.p_new.text())
        if page == PAGE_RECHARGE_KA:
            return dict(from_=self.k_from.text().strip(), to=self.k_to.text().strip())
        if page == PAGE_UNBIND_CARD:
            return dict(card=self.uc_card.text().strip())
        return {}

    def _validate(self, page: int, d: dict):
        """校验输入，返回 (方法, 参数)；校验失败时提示并返回 None。"""
        if page == PAGE_LOGIN:
            if not d["user"] or not d["passwd"]:
                return self._err("请输入用户名和密码")
            return (self._c.login_by_account, (d["user"], d["passwd"]))
        if page == PAGE_REGISTER:
            if not d["user"] or not d["passwd"]:
                return self._err("请输入用户名和密码")
            if not re.match(r"^[a-zA-Z][a-zA-Z0-9_]{3,19}$", d["user"]):
                return self._err("用户名4-20位，需字母开头")
            if not 6 <= len(d["passwd"]) <= 20:
                return self._err("密码6-20位")
            if not d["card"]:
                return self._err("请输入注册卡密")
            if len(d["card"]) != 12:
                return self._err("卡密应为12位")
            return (self._c.register, (d["user"], d["passwd"], d["nick"], d["card"]))
        if page == PAGE_RENEW:
            if not d["user"] or not d["card"]:
                return self._err("请输入账号和卡密")
            if len(d["card"]) != 12:
                return self._err("卡密应为12位")
            return (self._c.recharge, (d["user"], d["card"]))
        if page == PAGE_UNBIND:
            if not d["user"] or not d["passwd"]:
                return self._err("请输入账号和密码")
            return (self._c.unbind_device, (d["user"], d["passwd"]))
        if page == PAGE_CHANGE_PW:
            if not d["user"] or not d["old"] or not d["new"]:
                return self._err("请填写完整")
            if not 6 <= len(d["new"]) <= 20:
                return self._err("新密码6-20位")
            return (self._c.change_password, (d["user"], d["old"], d["new"]))
        if page == PAGE_RECHARGE_KA:
            if not d["from_"] or not d["to"]:
                return self._err("请输入源卡密和目标卡密")
            return (self._c.recharge_ka, (d["from_"], d["to"]))
        if page == PAGE_UNBIND_CARD:
            if not d["card"]:
                return self._err("请输入卡密")
            return (self._c.unbind_by_card, (d["card"],))
        return None

    def _submit_page(self, page: int):
        if self._busy:
            return
        spec = self._validate(page, self._collect(page))
        if spec is None:
            return
        fn, args = spec
        self._busy = True
        self._btns[page].setEnabled(False)
        self._hint.setStyleSheet("font-size:12px;color:#64748B;background:transparent;")
        self._hint.setText("正在验证…")
        self._worker = _Worker(fn, *args, parent=self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, s: AuthSession):
        self._busy = False
        page = self._stack.currentIndex()
        self._btns[page].setEnabled(True)
        if s.success:
            ok = {PAGE_RENEW: "续费成功", PAGE_UNBIND: "设备已解绑", PAGE_CHANGE_PW: "密码已修改",
                  PAGE_RECHARGE_KA: "以卡充卡成功", PAGE_UNBIND_CARD: "卡密解绑成功"}
            if page in ok:
                self._hint.setStyleSheet("font-size:12px;color:#15803D;background:transparent;")
                self._hint.setText(ok[page])
                return
            if page == PAGE_REGISTER:
                self._hint.setStyleSheet("font-size:12px;color:#15803D;background:transparent;")
                self._hint.setText("注册成功，请登录")
                self._switch_page(PAGE_LOGIN)
                return
            self._hint.setStyleSheet("font-size:12px;color:#15803D;background:transparent;")
            self._hint.setText("验证成功…")
            self.accepted.emit(s)
            self.accept()
        else:
            self._err(s.message or "验证失败")

    def _err(self, m: str):
        self._hint.setStyleSheet("font-size:12px;color:#DC2626;background:transparent;")
        self._hint.setText(m)
        return None

    def _enter_dev(self):
        self.dev_mode.emit()
        self.accept()

    def _notice(self):
        n = self._c.fetch_program_notice() or "暂无公告，系统运行正常"
        self._nt.set_text(n)

    def _logo_file(self) -> Path:
        for name in ("whale_256.png", "whale_128.png", "whale_64.png", "whale_48.png"):
            p = ASSETS_DIR / name
            if p.exists():
                return p
        return ASSETS_DIR / "whale_icon.png"

    # ---------------------------------------------------------------- 无边框窗口支持

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            x, y = e.position().x(), e.position().y()
            if y < _DRAG_H or x < _LEFT_W:
                self._drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_offset is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_offset)
            e.accept()
        else:
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._drag_offset = None
        super().mouseReleaseEvent(e)

    def _center(self):
        from PySide6.QtGui import QGuiApplication
        scr = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)
