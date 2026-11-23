"""实况大屏的运行日志：落库、保留 2 天、超期自动清理、启动回灌。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtWidgets import QApplication

from dyops.database import RUNTIME_LOG_RETENTION_DAYS, Database
from dyops.log_bus import LOG_BUS
from dyops.log_persist import LogPersister


class RuntimeLogDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "logs.db")
        self.database.initialize()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_table_exists_and_roundtrip(self) -> None:
        now = time.time()
        written = self.database.append_runtime_logs(
            [
                ("video", "信息", "开始采集：风景", now - 5),
                ("live", "错误", "发送弹幕失败", now - 3),
            ]
        )
        self.assertEqual(written, 2)
        self.assertEqual(self.database.count_runtime_logs(), 2)
        rows = self.database.list_runtime_logs(0.0)
        self.assertEqual([row[0] for row in rows], ["video", "live"])
        self.assertEqual(rows[1][1], "错误")
        self.assertEqual(rows[1][2], "发送弹幕失败")

    def test_newest_first_keeps_latest(self) -> None:
        now = time.time()
        self.database.append_runtime_logs(
            [("video", "信息", "旧 %d" % i, now - 100 + i) for i in range(5)]
        )
        rows = self.database.list_runtime_logs(0.0, limit=2, newest_first=True)
        self.assertEqual([row[2] for row in rows], ["旧 3", "旧 4"])

    def test_delete_by_source(self) -> None:
        now = time.time()
        self.database.append_runtime_logs([
            ("video", "信息", "视频的", now), ("live", "信息", "直播的", now),
        ])
        removed = self.database.delete_runtime_logs("video")
        self.assertEqual(removed, 1)
        self.assertEqual([row[2] for row in self.database.list_runtime_logs(0.0)], ["直播的"])

    def test_row_cap_keeps_newest_rows(self) -> None:
        now = time.time()
        self.database.append_runtime_logs(
            [("video", "信息", "第 %d 条" % i, now - (100 - i)) for i in range(50)]
        )
        self.database.purge_runtime_logs(now - 86400, max_rows=10)
        rows = self.database.list_runtime_logs(0.0)
        self.assertLessEqual(len(rows), 10, "超过行数上限要从最旧的删")
        self.assertEqual(rows[-1][2], "第 49 条", "最新的一定要留着")

    def test_purge_removes_only_expired_rows(self) -> None:
        now = time.time()
        old = now - (RUNTIME_LOG_RETENTION_DAYS + 1) * 86400
        self.database.append_runtime_logs(
            [("video", "信息", "两天前的", old), ("video", "信息", "刚刚的", now - 10)]
        )
        removed = self.database.purge_runtime_logs(now - RUNTIME_LOG_RETENTION_DAYS * 86400)
        self.assertEqual(removed, 1)
        rows = self.database.list_runtime_logs(0.0)
        self.assertEqual([row[2] for row in rows], ["刚刚的"])


class LogPersisterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        LOG_BUS.clear_all()
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "persist.db")
        self.database.initialize()

    def tearDown(self) -> None:
        LOG_BUS.clear_all()
        self._temp.cleanup()

    def test_bus_lines_are_flushed_to_database(self) -> None:
        persister = LogPersister(self.database)
        persister.start()
        try:
            LOG_BUS.publish("video", "开始采集：风景", "信息")
            LOG_BUS.publish("video", "采集失败：未收到搜索接口响应", "错误")
            persister.flush()
            self.assertEqual(self.database.count_runtime_logs(), 2)
            rows = self.database.list_runtime_logs(0.0)
            self.assertEqual(rows[0][2], "开始采集：风景")
            self.assertEqual(rows[1][1], "错误")
        finally:
            persister.stop()

    def test_startup_purges_expired_and_restores_recent(self) -> None:
        now = time.time()
        old = now - (RUNTIME_LOG_RETENTION_DAYS + 1) * 86400
        self.database.append_runtime_logs(
            [("live", "信息", "两天半前", old), ("live", "成功", "一小时前", now - 3600)]
        )
        persister = LogPersister(self.database)
        persister.start()
        try:
            # 过期的那条被干掉，只剩两天内的
            self.assertEqual(self.database.count_runtime_logs(), 1)
            history = LOG_BUS.history("live")
            self.assertEqual([entry.message for entry in history], ["一小时前"])
        finally:
            persister.stop()

    def test_capacity_keeps_memory_bounded(self) -> None:
        LOG_BUS.set_capacity(100)
        try:
            for index in range(150):
                LOG_BUS.publish("video", "第 %d 条" % index, "信息")
            self.assertEqual(LOG_BUS.count("video"), 100)
        finally:
            LOG_BUS.set_capacity(2000)


if __name__ == "__main__":
    unittest.main()
