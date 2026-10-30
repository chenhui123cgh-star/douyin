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
        "sidebar_card_border": "#e2e8f0",
        "sidebar_text": "#0f172a",
        "sidebar_muted": "#64748b",
        "sidebar_hover": "#eef2f6",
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
    """读取当前主题，默认浅色。"""
    return _settings().value(_KEY, LIGHT)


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
