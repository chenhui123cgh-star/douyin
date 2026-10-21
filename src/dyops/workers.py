from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal


TaskCallable = Callable[[threading.Event, Callable[[str], None]], Any]


class BrowserTaskThread(QThread):
    progress = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(self, task: TaskCallable, parent=None) -> None:
        super().__init__(parent)
        self._task = task
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        try:
            result = self._task(self._stop_event, self.progress.emit)
        except Exception as error:
            if self._stop_event.is_set() or error.__class__.__name__ == "BrowserTaskCancelled":
                self.cancelled.emit(str(error))
            else:
                message = str(error).splitlines()[0].strip()
                self.failed.emit(message[:400] if message else error.__class__.__name__)
        else:
            self.succeeded.emit(result)

