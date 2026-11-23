"""统一运行日志总线。

各功能页的 CollectionLogPanel 在写日志时会同时往这里发一份，
「实况大屏」订阅它，就能把「任务运行状态」和「运行日志」并到同一页显示。
日志只存在内存里（重启即空），跟原先各页面日志面板的行为一致，不落库。
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque, namedtuple
from datetime import datetime
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, Signal

# 一条日志：时间、级别（信息 / 成功 / 警告 / 错误）、正文、时间戳（epoch 秒）。
LogEntry = namedtuple("LogEntry", "time level message ts")
LogEntry.__new__.__defaults__ = (0.0,)

# 每个任务默认保留多少行；由「系统设置 → 日志保留条数」覆盖。
DEFAULT_CAPACITY = 2000


class LogBus(QObject):
    """按任务键（source key）分桶的日志总线。"""

    line_added = Signal(str, object)   # (key, LogEntry)
    cleared = Signal(str)              # key
    capacity_changed = Signal(int)
    restored = Signal()                # 从库里回灌历史日志之后

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._capacity = max(100, int(capacity))
        self._labels: "OrderedDict[str, str]" = OrderedDict()
        self._buckets: Dict[str, deque] = {}

    # ------------------------------------------------------------ 注册
    def register(self, key: str, label: str = "") -> None:
        key = str(key or "")
        if not key:
            return
        with self._lock:
            self._labels[key] = str(label or self._labels.get(key) or key)
            self._buckets.setdefault(key, deque(maxlen=self._capacity))

    def label(self, key: str) -> str:
        with self._lock:
            return self._labels.get(str(key or ""), str(key or ""))

    def keys(self) -> List[str]:
        with self._lock:
            return list(self._labels.keys())

    def has(self, key: str) -> bool:
        with self._lock:
            return str(key or "") in self._labels

    # ------------------------------------------------------------ 写入
    def publish(
        self,
        key: str,
        message: str,
        level: str = "信息",
        timestamp: Optional[str] = None,
    ) -> Optional[LogEntry]:
        key = str(key or "")
        if not key:
            return None
        now = time.time()
        stamp = timestamp or datetime.fromtimestamp(now).strftime("%H:%M:%S")
        entry = LogEntry(stamp, str(level or "信息"), str(message or ""), now)
        with self._lock:
            self._labels.setdefault(key, key)
            bucket = self._buckets.setdefault(key, deque(maxlen=self._capacity))
            bucket.append(entry)
        self.line_added.emit(key, entry)
        return entry

    # ------------------------------------------------------------ 读取
    def history(self, key: str) -> List[LogEntry]:
        with self._lock:
            return list(self._buckets.get(str(key or ""), ()))

    def count(self, key: str) -> int:
        with self._lock:
            return len(self._buckets.get(str(key or ""), ()))

    def total(self) -> int:
        with self._lock:
            return sum(len(bucket) for bucket in self._buckets.values())

    def error_count(self, key: str) -> int:
        with self._lock:
            return sum(1 for e in self._buckets.get(str(key or ""), ()) if e.level == "错误")

    def last_time(self, key: str) -> str:
        with self._lock:
            bucket = self._buckets.get(str(key or ""))
            return bucket[-1].time if bucket else ""

    # ------------------------------------------------------------ 回灌
    def restore(self, rows) -> int:
        """从库里回灌历史日志（静默，不逐条发信号），返回回灌条数。

        rows: [(source, level, message, created_ts), ...]，按时间正序。
        """
        count = 0
        with self._lock:
            for source, level, message, ts in rows:
                key = str(source or "")
                if not key:
                    continue
                self._labels.setdefault(key, key)
                bucket = self._buckets.setdefault(key, deque(maxlen=self._capacity))
                stamp = datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")
                bucket.append(LogEntry(stamp, str(level or "信息"), str(message or ""), float(ts)))
                count += 1
        if count:
            self.restored.emit()
        return count

    # ------------------------------------------------------------ 维护
    def clear(self, key: str) -> None:
        """只清掉内存里这一桶（界面上的「清空」）；库里的历史交给 purge 按天清理。"""
        key = str(key or "")
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is not None:
                bucket.clear()
        self.cleared.emit(key)

    def clear_all(self) -> None:
        for key in self.keys():
            self.clear(key)

    def set_capacity(self, lines: int) -> None:
        try:
            value = max(100, int(lines))
        except (TypeError, ValueError):
            return
        with self._lock:
            if value == self._capacity:
                return
            self._capacity = value
            for key, bucket in list(self._buckets.items()):
                self._buckets[key] = deque(bucket, maxlen=value)
        self.capacity_changed.emit(value)


# 全局单例：界面各页共用同一个总线。
LOG_BUS = LogBus()
