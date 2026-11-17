"""消息聚合的提示音：优先播用户选的音频文件，播不了就退回系统提示音。"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QUrl


class SoundPlayer:
    """简单的单实例播放器（QSoundEffect，支持 wav；其它格式退化处理）。"""

    def __init__(self) -> None:
        self._effect = None
        self._path = ""

    def _ensure(self, path: str) -> Optional[object]:
        if not path or not Path(path).is_file():
            return None
        if self._effect is not None and self._path == path:
            return self._effect
        try:
            from PySide6.QtMultimedia import QSoundEffect

            effect = QSoundEffect()
            effect.setSource(QUrl.fromLocalFile(path))
            effect.setVolume(0.8)
            self._effect = effect
            self._path = path
            return effect
        except Exception:  # noqa: BLE001 - 没有 QtMultimedia 就退回 beep
            return None

    def play(self, path: str = "") -> None:
        effect = self._ensure(path)
        if effect is not None:
            try:
                effect.play()
                return
            except Exception:  # noqa: BLE001
                pass
        self._beep()

    def preview(self, path: str) -> bool:
        """试听：返回 False 表示这个文件用不了，已退回系统提示音。"""
        effect = self._ensure(path)
        if effect is None:
            self._beep()
            return False
        try:
            effect.play()
            return True
        except Exception:  # noqa: BLE001
            self._beep()
            return False

    @staticmethod
    def _beep() -> None:
        try:
            from PySide6.QtWidgets import QApplication

            QApplication.beep()
        except Exception:  # noqa: BLE001 - 响不了也不能影响主流程
            pass
