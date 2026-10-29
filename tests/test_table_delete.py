"""右键删除/清空背后的数据库操作测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.database import Database
from dyops.models import AccountProfile


class TableDeleteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "menus.db")
        self.database.initialize()
        self.account_id = self.database.create_account("号", b"state", AccountProfile(nickname="号"))

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_delete_selected_nurture_runs_and_events(self):
        run_ids = []
        for index in range(3):
            run_id = self.database.start_nurture_run(self.account_id, "号", "recommend", "")
            self.database.finish_nurture_run(run_id, "completed", "ok", {"videos": 1})
            run_ids.append(run_id)
            self.database.append_nurture_event(self.account_id, "号", "video", "第 {} 条".format(index))
        events = self.database.list_nurture_events(limit=10)
        self.assertEqual(len(events), 3)

        removed = self.database.delete_nurture_runs([run_ids[0]])
        self.assertEqual(removed, 1)
        self.assertEqual(len(self.database.list_nurture_runs(limit=10)), 2)

        removed = self.database.delete_nurture_events([events[0]["id"], events[1]["id"]])
        self.assertEqual(removed, 2)
        self.assertEqual(len(self.database.list_nurture_events(limit=10)), 1)

        self.assertEqual(self.database.clear_nurture_runs(), 2)
        self.assertEqual(self.database.clear_nurture_events(), 1)

    def test_delete_selected_conversations_and_records(self):
        for name in ("张三", "李四", "王五"):
            self.database.remember_auto_reply_conversation(
                self.account_id, name, peer_name=name, conversation_id="conv-" + name,
                fingerprint="fp-" + name, replied=False, unread=0,
            )
        self.assertEqual(len(self.database.list_auto_reply_conversations(self.account_id)), 3)
        removed = self.database.delete_auto_reply_conversations(["张三"])
        self.assertEqual(removed, 1)
        self.assertEqual(len(self.database.list_auto_reply_conversations(self.account_id)), 2)

        for index in range(4):
            self.database.record_auto_reply(
                self.account_id, "号", "用户{}".format(index), "来消息", "回复", "sent",
            )
        records = self.database.list_auto_reply_records(limit=10)
        self.assertEqual(len(records), 4)
        removed = self.database.delete_auto_reply_records([records[0]["id"], records[1]["id"]])
        self.assertEqual(removed, 2)
        self.assertEqual(len(self.database.list_auto_reply_records(limit=10)), 2)


if __name__ == "__main__":
    unittest.main()
