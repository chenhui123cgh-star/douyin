"""账号级频率配额：纯函数 + 私信/养号两条链路的真实行为。

这些用例都跑真实的 SQLite（临时库），只有「等待」被替换成不睡眠的假 pause ——
否则一次配额等待就是半小时，测试没法跑。
"""

from __future__ import annotations

import random
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dyops.account_quota import (
    DEFAULT_NURTURE_WINDOW,
    DEFAULT_PRIVATE_MESSAGE_WINDOW,
    NURTURE_RUN,
    PRIVATE_MESSAGE_SEND,
    describe_release,
    describe_wait,
    describe_window,
    seconds_until,
    window_from_config,
)
from dyops.database import Database
from dyops.models import AccountProfile
from dyops.nurture_runtime import NurtureRunner, build_jobs
from dyops.private_message_runtime import MessageCancelled, PrivateMessageRunner, SendOutcome
from tests.test_nurture_runtime import FakeCredentials, FakeNurtureTransport, NoWaitPause


class RecordingPause(NoWaitPause):
    """记录每次等待秒数，但真的不睡；可选在等待时抛停止异常。"""

    def __init__(self, cancel: bool = False) -> None:
        super().__init__()
        self.waits = []
        self.cancel = cancel

    def wait(self, seconds, stop_event):
        self.waits.append(seconds)
        if self.cancel:
            raise MessageCancelled("私信任务已停止")


class PrivateMessageTransport:
    def __init__(self) -> None:
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def send(self, account, storage, snapshot, commit, stop, pause, progress):
        self.calls.append(snapshot["dedup_key"])
        commit()
        return SendOutcome("sent", message_id="receipt-" + str(snapshot["uid"]))


def future_stamp(minutes: int = 12) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


class QuotaHelperTests(unittest.TestCase):
    def test_window_from_config_defaults_and_zero(self):
        self.assertEqual(window_from_config({}, DEFAULT_PRIVATE_MESSAGE_WINDOW), (60, 30))
        self.assertEqual(window_from_config(None, DEFAULT_NURTURE_WINDOW), (4, 60))
        self.assertEqual(
            window_from_config({"account_window_max": 3, "account_window_minutes": 11}, (1, 1)),
            (3, 11),
        )
        # 0 = 不限；负数按 0 处理；非法字符串回落到出厂值
        self.assertEqual(window_from_config({"account_window_max": 0}, (9, 9))[0], 0)
        self.assertEqual(window_from_config({"account_window_max": -5}, (9, 9))[0], 0)
        self.assertEqual(window_from_config({"account_window_max": "abc"}, (9, 9))[0], 9)
        self.assertEqual(window_from_config({"account_window_minutes": None}, (9, 9))[1], 9)

    def test_seconds_until_and_descriptions(self):
        self.assertEqual(seconds_until(None), 0.0)
        self.assertEqual(seconds_until("不是时间"), 0.0)
        self.assertEqual(seconds_until((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()), 0.0)
        remaining = seconds_until(future_stamp(10), now=datetime.now(timezone.utc))
        self.assertAlmostEqual(remaining, 600, delta=2)
        self.assertEqual(describe_wait(45), "45 秒")
        self.assertEqual(describe_wait(600), "10 分钟")
        self.assertEqual(describe_wait(3900), "1 小时 5 分")
        self.assertEqual(describe_window((60, 30)), "60 次 / 30 分钟")
        self.assertEqual(describe_window((0, 30)), "不限")
        self.assertRegex(describe_release(future_stamp(1)), r"^\d{2}:\d{2}:\d{2}$")
        self.assertEqual(describe_release(None), "")


class PrivateMessageQuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "quota.db")
        self.db.initialize()
        self.account = self.db.create_account(
            "配额账号", b"state", AccountProfile(uid="100", sec_uid="self"),
        )
        self.template = self.db.save_private_message_template("模板", "你好")
        self.stop = threading.Event()
        self.logs = []

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _plan(self, count=1):
        targets = [
            {"dedup_key": "sec-{}".format(i), "sec_uid": "sec-{}".format(i),
             "uid": str(200 + i), "nickname": "目标{}".format(i)}
            for i in range(count)
        ]
        self.db.upsert_private_message_targets(targets)
        return [
            dict(t, sender_account="配额账号", sender_account_id=self.account,
                 template_id=self.template, line_index=0, message="正文{}".format(i),
                 actions={}, aweme_id="123")
            for i, t in enumerate(targets)
        ]

    def _run(self, count, config, transport, pause):
        run_id = self.db.create_private_message_run(self._plan(count), config)
        runner = PrivateMessageRunner(self.db, FakeCredentials(), transport, pause=pause)
        return runner.run(run_id, self.stop, self.logs.append)

    def test_quota_full_waits_then_sends(self):
        """配额满时不是失败，而是等窗口释放后照常发。"""
        transport = PrivateMessageTransport()
        pause = RecordingPause()
        stamps = [future_stamp(12), None]  # 第一次占不到，释放后第二次占到
        with patch.object(self.db, "reserve_account_usage", side_effect=stamps) as reserve:
            result = self._run(
                1,
                {"interval_min": 1, "interval_max": 1,
                 "account_window_max": 60, "account_window_minutes": 30},
                transport, pause,
            )
        self.assertEqual(result["sent"], 1)
        self.assertEqual(reserve.call_count, 2)
        self.assertEqual(reserve.call_args_list[0][0][1:], (PRIVATE_MESSAGE_SEND, 60, 30))
        self.assertEqual(len(pause.waits), 1)
        self.assertGreater(pause.waits[0], 600)  # 12 分钟 + 0.5 秒余量
        self.assertTrue(any("等待" in line and "释放" in line for line in self.logs))

    def test_stop_during_quota_wait_leaves_no_claimed_item(self):
        """等配额时点停止：任务停住、一条都不发，发送项不留在「发送中」。"""
        transport = PrivateMessageTransport()
        pause = RecordingPause(cancel=True)
        with patch.object(self.db, "reserve_account_usage", return_value=future_stamp(5)):
            result = self._run(
                2, {"interval_min": 1, "interval_max": 1,
                    "account_window_max": 10, "account_window_minutes": 30},
                transport, pause,
            )
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["sent"], 0)
        self.assertEqual(transport.calls, [])
        statuses = [row["status"] for row in self.db.list_private_message_targets()]
        self.assertEqual(statuses, ["待发送", "待发送"])

    def test_boundary_second_does_not_spin(self):
        """窗口边界那一秒（释放时间已过但仍占位）必须真等一小步，不能空转烧光重试。"""
        transport = PrivateMessageTransport()
        pause = RecordingPause()
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
        with patch.object(self.db, "reserve_account_usage", return_value=past):
            result = self._run(
                1, {"interval_min": 1, "interval_max": 1,
                    "account_window_max": 1, "account_window_minutes": 1},
                transport, pause,
            )
        self.assertEqual(result["state"], "attention")
        self.assertEqual(transport.calls, [])
        self.assertEqual(pause.waits, [1.2] * 30)
        self.assertTrue(any("未释放" in line for line in self.logs))

    def test_zero_quota_never_touches_account_events(self):
        """上限填 0 = 不限：完全不查配额表，行为与改造前一致。"""
        transport = PrivateMessageTransport()
        with patch.object(self.db, "reserve_account_usage", side_effect=AssertionError("不该被调用")):
            result = self._run(
                2, {"interval_min": 1, "interval_max": 1,
                    "account_window_max": 0, "account_window_minutes": 30},
                transport, RecordingPause(),
            )
        self.assertEqual(result["sent"], 2)
        self.assertEqual(len(transport.calls), 2)

    def test_real_window_counts_every_message(self):
        """真实写库：默认窗口下 3 条各占 1 次，事件表能查到 3 条。"""
        result = self._run(
            3, {"interval_min": 1, "interval_max": 1},
            PrivateMessageTransport(), RecordingPause(),
        )
        self.assertEqual(result["sent"], 3)
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM account_usage_events WHERE account_id = ? AND task_type = ?",
                (self.account, PRIVATE_MESSAGE_SEND),
            ).fetchone()
        self.assertEqual(int(row["total"]), 3)


class NurtureQuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "quota.db")
        self.db.initialize()
        self.account = self.db.create_account(
            "养号配额账号", b"state", AccountProfile(nickname="养号配额账号"),
        )
        self.stop = threading.Event()
        self.logs = []

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _run(self, transport, values):
        self.db.save_nurture_config(self.account, values)
        jobs = build_jobs(self.db, [self.account])
        runner = NurtureRunner(
            self.db, FakeCredentials(), transport, pause=NoWaitPause(), rng=random.Random(3),
        )
        return runner.run(jobs, self.stop, self.logs.append)

    def _quiet(self, **extra):
        values = {
            "video_limit": 1, "watch_seconds_min": 1, "watch_seconds_max": 1,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0, "profile_chance": 0,
            "rest_every": 0,
        }
        values.update(extra)
        return values

    def test_second_run_in_window_is_skipped(self):
        transport = FakeNurtureTransport()
        first = self._run(transport, self._quiet(account_window_max=1, account_window_minutes=60))
        self.assertEqual(first["videos"], 1)
        self.assertEqual(first["skipped"], 0)

        opened = transport.opened_recommend
        second = self._run(transport, self._quiet(account_window_max=1, account_window_minutes=60))
        self.assertEqual(second["videos"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(transport.opened_recommend, opened)  # 没有真的去开浏览器页面
        self.assertTrue(any("已养号 1 次" in line and "跳过" in line for line in self.logs))
        kinds = [event["kind"] for event in self.db.list_nurture_events()]
        self.assertIn("skip", kinds)
        # 被跳过的账号不该留下一条运行记录
        self.assertEqual(len(self.db.list_nurture_runs()), 1)

    def test_zero_quota_allows_repeated_runs(self):
        transport = FakeNurtureTransport()
        for _ in range(2):
            summary = self._run(transport, self._quiet(account_window_max=0))
            self.assertEqual(summary["videos"], 1)
            self.assertEqual(summary["skipped"], 0)
        self.assertEqual(len(self.db.list_nurture_runs()), 2)

    def test_window_expiry_releases_the_account(self):
        """窗口过期后可以重新养号：把已有事件改成 2 小时前即可。"""
        transport = FakeNurtureTransport()
        self._run(transport, self._quiet(account_window_max=1, account_window_minutes=30))
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE account_usage_events SET started_at = ? WHERE task_type = ?",
                (old, NURTURE_RUN),
            )
            connection.commit()
        summary = self._run(transport, self._quiet(account_window_max=1, account_window_minutes=30))
        self.assertEqual(summary["videos"], 1)
        self.assertEqual(summary["skipped"], 0)

    def test_quota_table_error_does_not_block_nurture(self):
        transport = FakeNurtureTransport()
        with patch.object(self.db, "reserve_account_usage", side_effect=RuntimeError("database is locked")):
            summary = self._run(transport, self._quiet(account_window_max=2, account_window_minutes=30))
        self.assertEqual(summary["videos"], 1)
        self.assertEqual(summary["skipped"], 0)
        self.assertTrue(any("频率配额检查失败" in line for line in self.logs))


if __name__ == "__main__":
    unittest.main()
