"""日志保留（按条数裁剪）的单元测试。"""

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


class LogRetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "retention.db")
        self.database.initialize()
        self.account_id = self.database.create_account("号", b"state", AccountProfile(nickname="号"))

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_auto_reply_history_trimmed_to_limit(self):
        for index in range(12):
            self.database.record_auto_reply(
                self.account_id, "号", "用户{}".format(index), "来消息", "回复", "sent",
            )
        self.database.record_auto_reply(self.account_id, "号", "最新", "来消息", "回复", "sent")
        self.assertEqual(len(self.database.list_auto_reply_records(limit=100)), 13)
        removed = self.database.trim_auto_reply_history(5)
        remaining = self.database.list_auto_reply_records(limit=100)
        self.assertEqual(len(remaining), 5)
        self.assertEqual(remaining[0]["peer_name"], "最新")   # 保留最新 5 条
        self.assertEqual(removed["records"], 8)

    def test_nurture_history_trimmed_to_limit(self):
        for index in range(10):
            self.database.append_nurture_event(self.account_id, "号", "video", "观看 {}".format(index))
            run_id = self.database.start_nurture_run(self.account_id, "号", "recommend", "")
            self.database.finish_nurture_run(run_id, "completed", "ok", {"videos": 1})
        self.assertEqual(self.database.count_nurture_events(), 10)
        self.database.trim_nurture_history(4)
        self.assertEqual(self.database.count_nurture_events(), 4)
        self.assertEqual(len(self.database.list_nurture_runs(limit=100)), 4)

    def test_collected_data_not_touched(self):
        # 采集数据（视频/评论/模板/目标）不在裁剪范围内
        template_id = self.database.save_private_message_template("模板", "话术一\n话术二")
        for index in range(6):
            self.database.record_auto_reply(
                self.account_id, "号", "用户{}".format(index), "来消息", "回复", "sent",
            )
        self.database.trim_auto_reply_history(2)
        templates = self.database.list_private_message_templates()
        self.assertEqual(len(templates), 1)
        self.assertEqual(templates[0]["id"], template_id)


if __name__ == "__main__":
    unittest.main()
