"""多账号并行执行器测试（不联网、不开浏览器）。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.concurrency import run_in_channels, split_round_robin
from dyops import hardware


class SplitTests(unittest.TestCase):
    def test_round_robin_balances(self):
        jobs = [{"account_name": name} for name in "ABCDE"]
        buckets = split_round_robin(jobs, 2)
        self.assertEqual([len(b) for b in buckets], [3, 2])
        self.assertEqual({j["account_name"] for b in buckets for j in b}, set("ABCDE"))

    def test_one_channel_keeps_order(self):
        jobs = [{"account_name": name} for name in "ABC"]
        buckets = split_round_robin(jobs, 1)
        self.assertEqual(len(buckets), 1)
        self.assertEqual([j["account_name"] for j in buckets[0]], ["A", "B", "C"])

    def test_channels_capped_by_job_count(self):
        jobs = [{"account_name": "A"}, {"account_name": "B"}]
        buckets = split_round_robin(jobs, 5)
        self.assertEqual(len(buckets), 2)
        self.assertTrue(all(len(b) == 1 for b in buckets))


class RunTests(unittest.TestCase):
    class _Runner:
        """每个账号睡 0.3 秒；用于验证并行确实省时。"""

        def __init__(self, delay=0.3, fail_on=None) -> None:
            self.delay = delay
            self.fail_on = fail_on

        def run(self, jobs, stop_event, progress):
            total = 0
            for job in jobs:
                if self.fail_on and job.get("account_name") == self.fail_on:
                    raise RuntimeError("模拟通道异常")
                time.sleep(self.delay)
                total += 1
            return {"replied": total, "state": "completed"}

    def test_parallel_is_faster_than_serial(self):
        jobs = [{"account_name": name} for name in "ABCD"]
        t0 = time.monotonic()
        run_in_channels(jobs, lambda: self._Runner(0.2), 1, threading.Event())
        serial = time.monotonic() - t0
        t0 = time.monotonic()
        result = run_in_channels(jobs, lambda: self._Runner(0.2), 4, threading.Event())
        parallel = time.monotonic() - t0
        self.assertLess(parallel, serial * 0.7)
        self.assertEqual(result["replied"], 4)

    def test_stats_are_summed_across_channels(self):
        jobs = [{"account_name": name} for name in "ABCDEF"]
        result = run_in_channels(jobs, lambda: self._Runner(0.01), 3, threading.Event())
        self.assertEqual(result["replied"], 6)

    def test_single_channel_returns_runner_result_directly(self):
        jobs = [{"account_name": "A"}]
        result = run_in_channels(jobs, lambda: self._Runner(0.01), 1, threading.Event())
        self.assertEqual(result, {"replied": 1, "state": "completed"})

    def test_channel_error_does_not_break_others(self):
        jobs = [{"account_name": name} for name in "ABCD"]
        result = run_in_channels(
            jobs, lambda: self._Runner(0.01, fail_on="B"), 2, threading.Event()
        )
        # 有一个通道抛异常：整体标 failed，但其它通道的统计仍然汇总回来
        self.assertEqual(result["state"], "failed")
        self.assertGreater(result.get("replied", 0), 0)

    def test_empty_jobs(self):
        self.assertEqual(run_in_channels([], lambda: self._Runner(), 2, threading.Event()), {})


class HardwareTests(unittest.TestCase):
    def test_recommendations_are_sane(self):
        self.assertGreaterEqual(hardware.recommend_auto_reply(), 1)
        self.assertLessEqual(hardware.recommend_auto_reply(), 4)
        self.assertGreaterEqual(hardware.recommend_nurture(), 1)
        self.assertLessEqual(hardware.recommend_nurture(), 3)

    def test_summary_mentions_machine(self):
        text = hardware.summary_text()
        self.assertIn("推荐", text)
        self.assertIn("并行", text)


if __name__ == "__main__":
    unittest.main()
