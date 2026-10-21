from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication


FONT_CANDIDATES = (
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
)


def load_chinese_ui_font(app: QApplication) -> Optional[str]:
    """Loads a known local CJK font for Qt environments with an empty font database."""
    for font_path in FONT_CANDIDATES:
        if not font_path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        if font_id < 0:
            continue
        families = QFontDatabase.applicationFontFamilies(font_id)
        if families:
            family = families[-1]
            app.setFont(QFont(family, 10))
            return family
    return None

