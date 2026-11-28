"""运行日志落库：实况大屏的轨迹跨重启保留，默认 1 天，超过自动清理。

界面只认内存里的总线（快），这个模块负责把总线上的每条日志批量写进 SQLite，
并在启动时（以及每小时）把超过保留期的记录删掉，顺便把保留期内的历史回灌给大屏。
"""
from __future__ import annotations

import time
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, QTimer

from .database import RUNTIME_LOG_MAX_ROWS, RUNTIME_LOG_RETENTION_DAYS
from .log_bus import LOG_BUS, LogEntry

# 攒够一批或者到点就写库：采集时一秒几十条，逐条写会把 SQLite 拖死。
FLUSH_INTERVAL_MS = 1000
MAX_PENDING = 4000
# 一小时清一次过期日志，够用且不折腾。
PURGE_INTERVAL_MS = 60 * 60 * 1000
# 启动回灌上限：只把最近这些条塞回内存，免得开程序就卡。
RESTORE_LIMIT = 4000


class LogPersister(QObject):
    """把统一日志总线上的记录写进数据库，并按天清理。"""

    def __init__(
        self,
        database,
        retention_days: int = RUNTIME_LOG_RETENTION_DAYS,
        max_rows: int = RUNTIME_LOG_MAX_ROWS,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._database = database
        self._retention_days = max(1, int(retention_days))
        self._max_rows = max(0, int(max_rows))
        self._pending: List[Tuple[str, str, str, float]] = []
        self._started = False

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(FLUSH_INTERVAL_MS)
        self._flush_timer.timeout.connect(self.flush)

        self._purge_timer = QTimer(self)
        self._purge_timer.setInterval(PURGE_INTERVAL_MS)
        self._purge_timer.timeout.connect(self.purge_expired)

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._started:
            return
        if self._database is None:
            return
        self._started = True
        # 启动时先压一次库（空闲页多才真做），再清过期/超量日志
        try:
            self._database.maybe_vacuum()
        except Exception:  # noqa: BLE001 - 压缩失败不影响启动
            pass
        self.purge_expired()
        self.restore_recent()
        LOG_BUS.line_added.connect(self._on_line)
        self._flush_timer.start()
        self._purge_timer.start()

    def stop(self) -> None:
        """退出前把没写完的那批刷掉，别丢了最后几行。"""
        if not self._started:
            return
        try:
            LOG_BUS.line_added.disconnect(self._on_line)
        except (RuntimeError, TypeError):
            pass
        self._flush_timer.stop()
        self._purge_timer.stop()
        self.flush()
        self._started = False

    # ------------------------------------------------------------ 写入
    def _on_line(self, key: str, entry: LogEntry) -> None:
        ts = float(getattr(entry, "ts", 0.0) or 0.0)
        if ts <= 0 or not key:
            return
        self._pending.append((str(key), str(entry.level), str(entry.message), ts))
        if len(self._pending) >= MAX_PENDING:
            self.flush()

    def flush(self) -> int:
        if not self._pending or self._database is None:
            return 0
        rows, self._pending = self._pending, []
        try:
            return int(self._database.append_runtime_logs(rows) or 0)
        except Exception:  # noqa: BLE001 - 写日志失败不能让界面崩
            return 0

    # ------------------------------------------------------------ 清理 / 回灌
    def cutoff(self) -> float:
        return time.time() - self._retention_days * 86400

    def purge_expired(self) -> int:
        if self._database is None:
            return 0
        try:
            return int(
                self._database.purge_runtime_logs(self.cutoff(), self._max_rows) or 0
            )
        except Exception:  # noqa: BLE001
            return 0

    def restore_recent(self) -> int:
        if self._database is None:
            return 0
        try:
            rows = self._database.list_runtime_logs(
                self.cutoff(), limit=RESTORE_LIMIT, newest_first=True
            )
        except Exception:  # noqa: BLE001
            return 0
        return LOG_BUS.restore(rows)
