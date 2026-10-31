"""全局主题管理器：负责夜间/白天模式的读取、切换与持久化。

组件级 setStyleSheet 里的硬编码颜色无法被全局 QSS 覆盖，所以需要动态颜色时
统一从这里取，保证切换主题后所有元素（含弹窗、卡片、自定义控件）同步变色。
"""
from __future__ import annotations

from typing import Dict

from PySide6.QtCore import QSettings

_SETTINGS_ORG = "LocalTools"
_SETTINGS_APP = "DataOperationsConsole"
_KEY = "theme"

LIGHT = "light"
DARK = "dark"


# 浅色/深色下组件级动态色（这些颜色无法只靠 QSS 全局覆盖，需要代码里读）。
# key 语义：bg=页面背景, card=卡片底, card_border=卡片边, text=主文字,
# muted=次要文字, accent=强调色。
_PALETTE: Dict[str, Dict[str, str]] = {
    LIGHT: {
        "bg": "#f1f5f9",
        "card": "#ffffff",
        "card_border": "#e2e8f0",
        "text": "#0f172a",
        "muted": "#64748b",
        "subtext": "#475569",
        "accent": "#2563eb",
        "accent_soft": "#eff6ff",
        "hover": "#f8fafc",
        "divider": "#eef2f6",
        "danger": "#dc2626",
        "success": "#16a34a",
        "warning": "#d97706",
        # 侧边栏专用色（浅色下侧边栏也是浅色）
        "sidebar_bg": "#f8fafc",
        "sidebar_card_bg": "#ffffff",
        "sidebar_card_border": "#e8ecf1",
        "sidebar_text": "#0f172a",
        "sidebar_muted": "#94a3b8",
        "sidebar_hover": "#f1f5f9",
    },
    DARK: {
        "bg": "#0b1220",
        "card": "#1a2337",
        "card_border": "#26344d",
        "text": "#e2e8f0",
        "muted": "#8b9bb4",
        "subtext": "#94a3b8",
        "accent": "#3b82f6",
        "accent_soft": "#16294a",
        "hover": "#111a2c",
        "divider": "#1e293b",
        "danger": "#f87171",
        "success": "#4ade80",
        "warning": "#fbbf24",
        # 侧边栏专用色（深色下侧边栏深色）
        "sidebar_bg": "#0d1526",
        "sidebar_card_bg": "rgba(255,255,255,0.06)",
        "sidebar_card_border": "rgba(255,255,255,0.08)",
        "sidebar_text": "#e2e8f0",
        "sidebar_muted": "#94a3b8",
        "sidebar_hover": "#1e293b",
    },
}


def _settings() -> QSettings:
    return QSettings(_SETTINGS_ORG, _SETTINGS_APP)


def current_theme() -> str:
    """读取当前主题。没存过就用夜间模式（软件默认皮肤）。"""
    value = str(_settings().value(_KEY, DARK) or "").strip().lower()
    return value if value in (LIGHT, DARK) else DARK


def set_theme(theme: str) -> None:
    """持久化当前主题。"""
    _settings().setValue(_KEY, theme)


def is_dark() -> bool:
    return current_theme() == DARK


def color(key: str, theme: str | None = None) -> str:
    """取某个语义色。theme 缺省时用当前主题。"""
    t = theme or current_theme()
    return _PALETTE.get(t, _PALETTE[LIGHT]).get(key, "")


def palette(theme: str | None = None) -> Dict[str, str]:
    """取整套语义色。"""
    t = theme or current_theme()
    return dict(_PALETTE.get(t, _PALETTE[LIGHT]))


def style_comboboxes(root) -> None:
    """给所有 QComboBox 的下拉列表 view 按当前主题上色。

    下拉列表是独立弹窗，全局 QSS 覆盖不到（内联 stylesheet 优先级更高），
    所以主题切换后必须重新显式设置，否则夜间模式下选项仍是白底。
    供 :func:`main._style_all_comboboxes` 与主题切换处共同调用。
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QComboBox

    dark = is_dark()
    if dark:
        bg = color("card")
        text = color("text")
        hover_bg = color("accent_soft")
        hover_text = color("text")
        sel_bg = color("accent")
        sel_text = "#ffffff"
    else:
        bg = "#ffffff"
        text = "#0f172a"
        hover_bg = "#eff6ff"
        hover_text = "#1e3a8a"
        sel_bg = "#2563eb"
        sel_text = "#ffffff"

    view_qss = (
        "QListView { background: %s; color: %s; border: none; outline: 0; }"
        "QListView::item { min-height: 30px; padding: 6px 12px; border-radius: 6px; }"
        "QListView::item:hover { background: %s; color: %s; }"
        "QListView::item:selected { background: %s; color: %s; }"
        % (bg, text, hover_bg, hover_text, sel_bg, sel_text)
    )
    for combo in root.findChildren(QComboBox):
        view = combo.view()
        view.setStyleSheet(view_qss)
        win = view.window()
        win.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        win.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        win.setStyleSheet("background: %s; border: none;" % bg)
