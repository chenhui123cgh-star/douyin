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
    def __init__(self, live_pattern=None, leave_ok=True, live_reason="") -> None:
        self.opened_recommend = 0
        self.searched = []
        self.watched = []
        self.likes = 0
        self.collects = 0
        self.comments = 0
        self.profiles = 0
        self.next_calls = 0
        self.skip_live_calls = 0
        self.leave_live_calls = 0
        self.leave_ok = leave_ok
        self.live_reason_text = live_reason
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

    def video_signature(self, account_id):
        """真实浏览器有这个接口（id → src → 文案 依次退化）。

        fake 之前没有它，runtime 里 getattr(..., lambda: "") 就永远拿到空串，
        导致「签名为空不计数」这条规则在测试里变成死循环（videos 永不增加）。
        这里按 current_video_id 返回，和真实环境的行为保持一致。
        """
        return "id:v{}".format(self._video_seq)

    def current_video_desc(self, account_id):
        return "测试作品"

    def live_current(self, account_id):
        self._live_now = bool(self.live_pattern.pop(0)) if self.live_pattern else False
        return self._live_now

    def live_reason(self, account_id):
        return self.live_reason_text if getattr(self, "_live_now", False) else ""

    def leave_live(self, account_id, stop=None, pause=None, progress=None):
        self.leave_live_calls += 1
        return self.leave_ok

    def leave_live(self, account_id, stop=None, pause=None, progress=None):
        self.leave_live_calls += 1
        return self.leave_ok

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

    def _run(self, transport, values, ticket_check=None):
        jobs = self._jobs(values)
        runner = NurtureRunner(
            self.database, FakeCredentials(), transport, pause=NoWaitPause(),
            rng=random.Random(3), ticket_check=ticket_check,
        )
        return runner.run(jobs, self.stop, self.logs.append)

    def test_ticket_denial_blocks_before_opening_a_session(self):
        transport = FakeNurtureTransport()
        summary = self._run(
            transport,
            {"video_limit": 1},
            ticket_check=lambda: "自动养号授权失败：Kauth 已关闭自动养号授权",
        )

        self.assertEqual(summary["state"], "stopped")
        self.assertEqual(transport.opened_recommend, 0)
        self.assertEqual(transport.watched, [])
        self.assertEqual(self.database.list_nurture_runs(), [])

    def test_ticket_denial_before_interaction_keeps_run_stopped(self):
        transport = FakeNurtureTransport()
        checks = {"count": 0}

        def deny_before_first_interaction():
            checks["count"] += 1
            if checks["count"] >= 4:
                return "自动养号授权续期失败：授权已关闭"
            return None

        summary = self._run(transport, {
            "video_limit": 1, "watch_seconds_min": 5, "watch_seconds_max": 5,
            "like_chance": 100, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0,
        }, ticket_check=deny_before_first_interaction)

        self.assertEqual(summary["state"], "stopped")
        self.assertEqual(transport.watched, [5.0])
        self.assertEqual(transport.likes, 0)
        self.assertEqual(self.database.list_nurture_runs()[0]["state"], "stopped")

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

    def test_keyword_failure_tries_next_keyword(self):
        """一个关键词搜不出来（搜索页没加载出来）不能直接判整轮失败。

        真机：14:25 那次跑到 160 条，搜索页一次没就绪（not-on-search-page），
        整轮 73 分钟白跑。正确做法是换下一个关键词接着刷。
        """
        transport = FakeNurtureTransport()

        def _search(account_id, keyword, stop, pause, progress):
            transport.searched.append(keyword)
            if keyword == "宠物":
                return {"ok": False, "error": "搜索页未就绪（not-on-search-page）"}
            return {"ok": True, "aweme_id": "7300"}

        transport.search_and_open_first = _search
        summary = self._run(transport, {
            "mode": "keyword", "keywords": "宠物\n美食", "video_limit": 1,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(transport.searched, ["宠物", "美食"])
        self.assertEqual(summary["state"], "completed")
        self.assertEqual(summary["videos"], 1)

    def test_all_keywords_failing_falls_back_to_recommend(self):
        """关键词全打不开也不该收工：退回推荐页，养号继续到数量上限。"""
        transport = FakeNurtureTransport()

        def _search(account_id, keyword, stop, pause, progress):
            transport.searched.append(keyword)
            return {"ok": False, "error": "搜索页未就绪（not-on-search-page）"}

        transport.search_and_open_first = _search
        summary = self._run(transport, {
            "mode": "keyword", "keywords": "宠物\n美食", "video_limit": 2,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0,
        })
        self.assertGreaterEqual(transport.opened_recommend, 1)
        self.assertEqual(summary["videos"], 2)
        self.assertEqual(summary["state"], "completed")
        messages = [e["message"] for e in self.database.list_nurture_events()]
        self.assertIn("关键词都没打开，改刷推荐页", messages)

    def test_keyword_feed_exhausted_rotates_instead_of_failing(self):
        """关键词的作品刷完了 → 换下一个关键词接着刷，不是「连续 3 次切不到」收工。"""

        class ShortFeed(FakeNurtureTransport):
            """每个关键词只给 2 条视频，之后滑不动 = 这个关键词刷完了。"""

            def __init__(self):
                super().__init__()
                self._left = 0

            def search_and_open_first(self, account_id, keyword, stop, pause, progress):
                self.searched.append(keyword)
                self._left = 1
                return {"ok": True, "aweme_id": "7300{}".format(len(self.searched))}

            def next_video(self, account_id, stop=None, pause=None):
                self.next_calls += 1
                if self._left > 0:
                    self._left -= 1
                    self._video_seq += 1
                    return True
                return False

        transport = ShortFeed()
        summary = self._run(transport, {
            "mode": "keyword", "keywords": "宠物\n美食", "video_limit": 5,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(summary["videos"], 5)
        self.assertEqual(summary["state"], "completed")
        # 两个关键词来回换，说明「刷完」被当成换源信号处理了。
        # 注意：每个关键词现在只贡献 1 条（open 出来的那一条）。原因是从
        # FakeNurtureTransport 补上 video_signature 之后，「滑不动」会得到和上一条
        # 相同的签名、被判成重复而不再计数 —— 旧期望（3 次搜索）是按「签名取不到
        # （空串）绕过去重、于是滑不动也被算成新视频」的虚高行为写的。
        self.assertEqual(transport.searched, ["宠物", "美食", "宠物", "美食", "宠物"])
        runs = self.database.list_nurture_runs()
        self.assertIn("上限", runs[0]["reason"])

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
        # 遇到直播是「离开直播间」，不是原地按方向键
        self.assertEqual(transport.leave_live_calls, 1)
        self.assertEqual(transport.skip_live_calls, 0)
        self.assertEqual(len(transport.watched), 1)
        events = self.database.list_nurture_events()
        self.assertEqual(sum(1 for event in events if event["kind"] == "skip"), 1)

    def test_endless_live_does_not_spin_forever(self):
        """一直停在直播间时：先休息换源，多轮都不行才跳过账号，不标失败。"""
        transport = FakeNurtureTransport(live_pattern=[True] * 100)
        summary = self._run(transport, {
            "video_limit": 5, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(len(transport.watched), 0)
        self.assertEqual(transport.skip_live_calls, 0)
        self.assertGreaterEqual(transport.leave_live_calls, 4)
        # 首轮取一次内容源，之后每轮「休息 + 换源」再取一次
        self.assertGreaterEqual(transport.opened_recommend, 7)
        # 多轮换源仍是直播 = 这个账号本轮跳过，任务继续
        self.assertEqual(summary["state"], "live_skipped")
        runs = self.database.list_nurture_runs()
        self.assertEqual(runs[0]["state"], "live_skipped")
        self.assertIn("直播", runs[0]["reason"])
        skips = [e for e in self.database.list_nurture_events() if e["kind"] == "skip"]
        self.assertGreaterEqual(len(skips), 4)

    def test_live_leave_failure_skips_account_instead_of_failing(self):
        """一次都没能离开直播间：多轮重试后跳过账号，不把整轮标成失败。"""
        transport = FakeNurtureTransport(live_pattern=[True] * 100, leave_ok=False)
        summary = self._run(transport, {
            "video_limit": 5, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(summary["state"], "live_skipped")
        runs = self.database.list_nurture_runs()
        self.assertEqual(runs[0]["state"], "live_skipped")
        self.assertIn("离开直播间失败", runs[0]["reason"])

    def test_live_reason_is_recorded_in_event_detail(self):
        """日志要留下判定依据，下次出问题才能分清真直播和误判。"""
        transport = FakeNurtureTransport(
            live_pattern=[True, False], live_reason="marker:[class*='liveBadge']",
        )
        self._run(transport, {
            "video_limit": 1, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        details = [e["detail"] for e in self.database.list_nurture_events()
                   if e["kind"] == "skip"]
        self.assertTrue(any("liveBadge" in (d or "") for d in details))


    def test_same_video_is_not_counted_twice(self):
        """同一条视频被反复回到原位时不能重复计数（实测被算成过 10 条）。"""
        transport = FakeNurtureTransport()
        # 签名恒定 = 永远是同一条视频；next_video 永远「成功」也走不出去
        transport.video_signature = lambda account_id: "desc:同一条视频|作者"
        transport.next_video = lambda account_id, stop=None, pause=None: True
        summary = self._run(transport, {
            "video_limit": 3, "like_chance": 0, "collect_chance": 0,
            "comment_chance": 0, "profile_chance": 0, "rest_every": 0,
        })
        self.assertEqual(summary["videos"], 1)
        runs = self.database.list_nurture_runs()
        self.assertEqual(runs[0]["videos_watched"], 1)
        self.assertEqual(runs[0]["state"], "failed")
        self.assertIn("同一条视频", runs[0]["reason"])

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


class ScriptedSignatureTransport(FakeNurtureTransport):
    """按脚本返回视频签名，用来复现「滑回同一条视频」。"""

    def __init__(self, script) -> None:
        super().__init__()
        self.script = list(script)
        self.seen = 0

    def video_signature(self, account_id):
        value = self.script[min(self.seen, len(self.script) - 1)]
        self.seen += 1
        return value


class NurtureRepeatCounterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "repeat.db")
        self.database.initialize()
        self.account_id = self.database.create_account(
            "养号账号", b"state", AccountProfile(nickname="养号账号"),
        )
        self.stop = threading.Event()
        self.logs = []

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_scattered_stuck_moments_do_not_end_the_run(self):
        """零星「滑回同一条」不能累加成「连续 3 次」：18 条视频被误判失败就是这个。"""
        transport = ScriptedSignatureTransport(
            ["A", "A", "A", "B", "B", "B", "C", "C", "C", "D"]
        )
        self.database.save_nurture_config(self.account_id, {
            "video_limit": 4, "watch_seconds_min": 2, "watch_seconds_max": 2,
            "like_chance": 0, "collect_chance": 0, "comment_chance": 0,
            "profile_chance": 0, "rest_every": 0, "reseed_every": 50,
        })
        jobs = build_jobs(self.database, [self.account_id])
        runner = NurtureRunner(
            self.database, FakeCredentials(), transport, pause=NoWaitPause(), rng=random.Random(3),
        )
        summary = runner.run(jobs, self.stop, self.logs.append)
        # 三次零星卡顿分属三条不同视频，每条之后都成功看到了新视频
        self.assertEqual(summary["videos"], 4)
        self.assertEqual(summary["state"], "completed")
        runs = self.database.list_nurture_runs()
        self.assertIn("上限", runs[0]["reason"])


if __name__ == "__main__":
    unittest.main()
