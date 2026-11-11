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

# 启动窗口固定使用浅色皮肤，不读取主界面保存的夜间偏好。
# 登录完成前临时覆盖，主界面创建前清除并恢复用户主题。
_OVERRIDE = None


# 浅色/深色下组件级动态色（这些颜色无法只靠 QSS 全局覆盖，需要代码里读）。
# key 语义：bg=页面背景, card=卡片底, card_border=卡片边, text=主文字,
# muted=次要文字, accent=强调色。
_PALETTE: Dict[str, Dict[str, str]] = {
    LIGHT: {
        # B · 雾面白昼：冷白雾面底 + 白卡 + 低饱和蓝边
        "bg": "#edf3fb",
        "card": "#ffffff",
        "card_border": "#d8e5f5",
        "text": "#0c1e38",
        "muted": "#647b99",
        "subtext": "#334b67",
        "accent": "#2563eb",
        "accent_soft": "#eaf2ff",
        "hover": "#f5f9ff",
        "divider": "#e6eef9",
        "danger": "#c0392b",
        "success": "#0f8a5f",
        "warning": "#a9600a",
        # 侧边栏专用色：B 的半透明雾面面板，透出底层环境光
        "sidebar_bg": "rgba(255,255,255,0.70)",
        "sidebar_card_bg": "rgba(255,255,255,0.58)",
        "sidebar_card_border": "rgba(37,99,235,0.14)",
        "sidebar_text": "#0c1e38",
        "sidebar_muted": "#647b99",
        "sidebar_hover": "rgba(37,99,235,0.07)",
    },
    DARK: {
        # B · 雾面白昼（夜间）：深海军蓝雾面 + 半透明蓝边
        "bg": "#0a1421",
        "card": "#14243a",
        "card_border": "#29425f",
        "text": "#e8f1fd",
        "muted": "#8298b4",
        "subtext": "#b7c9de",
        "accent": "#3b82f6",
        "accent_soft": "#16294a",
        "hover": "#0e1d31",
        "divider": "#1d3149",
        "danger": "#f87171",
        "success": "#4ade80",
        "warning": "#fbbf24",
        # 侧边栏专用色：深色雾面面板 + 蓝边
        "sidebar_bg": "rgba(20,36,57,0.64)",
        "sidebar_card_bg": "rgba(255,255,255,0.055)",
        "sidebar_card_border": "rgba(96,158,255,0.14)",
        "sidebar_text": "#e8f1fd",
        "sidebar_muted": "#8298b4",
        "sidebar_hover": "rgba(96,158,255,0.075)",
    },
}


def _settings() -> QSettings:
    return QSettings(_SETTINGS_ORG, _SETTINGS_APP)


def current_theme() -> str:
    """读取当前主题。没存过就用夜间模式（软件默认皮肤）。"""
    if _OVERRIDE is not None:
        return _OVERRIDE
    value = str(_settings().value(_KEY, DARK) or "").strip().lower()
    return value if value in (LIGHT, DARK) else DARK


def set_override(theme: str) -> None:
    """临时覆盖当前主题，不写入设置；用于启动窗口固定浅色。"""
    global _OVERRIDE
    _OVERRIDE = theme if theme in (LIGHT, DARK) else None


def clear_override() -> None:
    """清除临时主题覆盖，恢复用户保存的主题。"""
    global _OVERRIDE
    _OVERRIDE = None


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
        bg = color("card")
        text = color("text")
        hover_bg = color("accent_soft")
        hover_text = color("accent")
        sel_bg = color("accent")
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
