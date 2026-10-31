"""养号调度器的行为测试（不联网、不开浏览器）。

覆盖参考实现里最容易被改坏的几条：刷视频数量上限、每 N 条重新取内容源、
关键词轮换、直播跳过不计条数、按概率抽签互动。
"""

from __future__ import annotations

import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.database import Database
from dyops.models import AccountProfile
from dyops.nurture_runtime import NurtureRunner, build_jobs


class NoWaitPause:
    def __init__(self) -> None:
        self.paused = threading.Event()

    def checkpoint(self, stop_event, pump=None):
        return None

    def wait(self, seconds, stop_event):
        return None


class FakeCredentials:
    def encrypt_json(self, payload):
        return b""

    def decrypt_json(self, payload):
        return {"cookies": []}


class FakeNurtureTransport:
    def __init__(self, live_pattern=None) -> None:
        self.opened_recommend = 0
        self.searched = []
        self.watched = []
        self.likes = 0
        self.collects = 0
        self.comments = 0
        self.profiles = 0
        self.next_calls = 0
        self.skip_live_calls = 0
        self.live_pattern = list(live_pattern or [])
        self._video_seq = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def ensure_session(self, account, storage, stop, pause, progress):
        return {"ok": True}

    def open_recommend(self, account_id, stop, pause, progress):
        self.opened_recommend += 1
        return {"ok": True}

    def search_and_open_first(self, account_id, keyword, stop, pause, progress):
        self.searched.append(keyword)
        return {"ok": True, "aweme_id": "73000000000000000{}".format(len(self.searched))}

    def current_video_id(self, account_id):
        return "v{}".format(self._video_seq)

    def current_video_desc(self, account_id):
        return "测试作品"

    def live_current(self, account_id):
        if self.live_pattern:
            return self.live_pattern.pop(0)
        return False

    def watch(self, account_id, seconds, stop, pause, progress=None):
        self.watched.append(round(float(seconds), 2))

    def like(self, account_id):
        self.likes += 1
        return True

    def collect(self, account_id):
        self.collects += 1
        return True

    def open_comments(self, account_id, scrolls, stop=None, pause=None):
        self.comments += 1
        return max(1, int(scrolls))

    def visit_profile(self, account_id, scrolls, stay_seconds, stop=None, pause=None):
        self.profiles += 1
        return True

    def next_video(self, account_id, stop=None, pause=None):
        self.next_calls += 1
        self._video_seq += 1
        return True

    def skip_live(self, account_id, stop=None, pause=None):
        self.skip_live_calls += 1
        self._video_seq += 1
        return True


class NurtureRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "nurture.db")
        self.database.initialize()
        self.account_id = self.database.create_account(
            "养号账号", b"state", AccountProfile(nickname="养号账号"),
        )
        self.stop = threading.Event()
        self.logs = []

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _jobs(self, values=None):
        self.database.save_nurture_config(self.account_id, values or {})
        return build_jobs(self.database, [self.account_id])

    def _run(self, transport, values):
        jobs = self._jobs(values)
        runner = NurtureRunner(
            self.database, FakeCredentials(), transport, pause=NoWaitPause(), rng=random.Random(3),
        )
        return runner.run(jobs, self.stop, self.logs.append)

    def test_video_limit_stops_loop(self):
        transport = FakeNurtureTransport()
        summary = self._run(transport, {
            "video_limit": 2, "watch_seconds_min": 5, "watch_seconds_max": 5,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0, "profile_chance": 0,
            "rest_every": 0,
        })
        self.assertEqual(len(transport.watched), 2)
        self.assertEqual(summary["videos"], 2)
        runs = self.database.list_nurture_runs()
        self.assertEqual(runs[0]["state"], "completed")
        self.assertEqual(runs[0]["videos_watched"], 2)
        self.assertIn("上限", runs[0]["reason"])
        kinds = [event["kind"] for event in self.database.list_nurture_events()]
        self.assertEqual(kinds.count("video"), 2)

    def test_keyword_mode_rotates_keywords(self):
        transport = FakeNurtureTransport()
        self._run(transport, {
            "mode": "keyword", "keywords": "宠物\n美食", "reseed_every": 1,
            "video_limit": 2, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(transport.searched, ["宠物", "美食"])
        self.assertEqual(transport.opened_recommend, 0)

    def test_recommend_mode_reseeds_every_n(self):
        transport = FakeNurtureTransport()
        self._run(transport, {
            "mode": "recommend", "reseed_every": 2, "video_limit": 4,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0,
        })
        # 第 0 条和第 2 条之前各取一次内容源
        self.assertEqual(transport.opened_recommend, 2)
        self.assertEqual(len(transport.watched), 4)

    def test_live_is_skipped_without_counting(self):
        transport = FakeNurtureTransport(live_pattern=[True, False, False])
        self._run(transport, {
            "video_limit": 1, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(transport.skip_live_calls, 1)
        self.assertEqual(len(transport.watched), 1)
        events = self.database.list_nurture_events()
        self.assertEqual(sum(1 for event in events if event["kind"] == "skip"), 1)

    def test_endless_live_does_not_spin_forever(self):
        """一直停在直播页时不能无限刷「当前是直播」：换内容源，仍不行就结束本轮。"""
        transport = FakeNurtureTransport(live_pattern=[True] * 20)
        summary = self._run(transport, {
            "video_limit": 5, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(len(transport.watched), 0)
        # 只在第一次按 ArrowDown，后面应该改成重新打开内容源
        self.assertLessEqual(transport.skip_live_calls, 1)
        self.assertGreaterEqual(transport.opened_recommend, 2)
        self.assertEqual(summary["state"], "completed")
        runs = self.database.list_nurture_runs()
        self.assertIn("直播", runs[0]["reason"])
        # 循环次数被控制住，不是几百次空转
        skips = [e for e in self.database.list_nurture_events() if e["kind"] == "skip"]
        self.assertLessEqual(len(skips), 6)


    def test_orphan_running_run_is_marked_interrupted(self):
        """上次被强关留下的 running 记录要能收尾，不能永远显示「运行中」。"""
        self.database.start_nurture_run(self.account_id, "养号账号", "recommend", "")
        recovered = self.database.recover_nurture_runs()
        self.assertGreaterEqual(recovered, 1)
        runs = self.database.list_nurture_runs()
        self.assertEqual(runs[0]["state"], "interrupted")
        self.assertIn("中断", runs[0]["reason"])

    def test_actions_follow_probability(self):
        transport = FakeNurtureTransport()
        self._run(transport, {
            "video_limit": 3, "like_chance": 100, "collect_chance": 100,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(transport.likes, 3)
        self.assertEqual(transport.collects, 3)
        self.assertEqual(transport.comments, 0)

    def test_empty_keyword_falls_back_to_recommend(self):
        transport = FakeNurtureTransport()
        self._run(transport, {
            "mode": "keyword", "keywords": "", "video_limit": 1,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(transport.searched, [])
        self.assertGreaterEqual(transport.opened_recommend, 1)
        self.assertTrue(any("按推荐页养号继续" in line for line in self.logs))


class _FakeContext:
    def __init__(self) -> None:
        self.closed = False

    def storage_state(self):
        return {"cookies": [], "origins": []}

    def close(self):
        self.closed = True


class _FakeBrowser:
    def __init__(self) -> None:
        self.closed = False

    def close(self):
        self.closed = True


class AdoptedSessionCleanupTests(unittest.TestCase):
    """人工验证接管的可见浏览器必须能被 close_account 一起关掉。

    实测踩坑：只关 context 会留下一个空白 Chromium 窗口挡在桌面上，
    用户既不知道它是什么、也关不掉（现象就是「窗口搬不回来」）。
    """

    def test_close_account_closes_adopted_browser(self):
        from dyops.nurture_browser import NurtureBrowserTransport

        transport = NurtureBrowserTransport(browser_service=object())
        context = _FakeContext()
        browser = _FakeBrowser()
        transport._contexts["acc-1"] = (context, object())
        transport._adopted["acc-1"] = {"browser": browser, "context": context, "page": object()}

        transport.close_account("acc-1")

        self.assertTrue(context.closed)
        self.assertTrue(browser.closed)
        self.assertNotIn("acc-1", transport._adopted)
        self.assertNotIn("acc-1", transport._contexts)

    def test_close_account_without_adoption_does_not_crash(self):
        from dyops.nurture_browser import NurtureBrowserTransport

        transport = NurtureBrowserTransport(browser_service=object())
        context = _FakeContext()
        transport._contexts["acc-2"] = (context, object())

        transport.close_account("acc-2")

        self.assertTrue(context.closed)
        self.assertNotIn("acc-2", transport._contexts)

    def test_close_account_on_unknown_account_is_noop(self):
        from dyops.nurture_browser import NurtureBrowserTransport

        transport = NurtureBrowserTransport(browser_service=object())
        transport.close_account("missing")
        self.assertEqual(transport._adopted, {})


if __name__ == "__main__":
    unittest.main()
