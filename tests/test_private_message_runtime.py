from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dyops.database import Database
from dyops.models import AccountProfile
from dyops.private_message_runtime import (
    PauseControl, PrivateMessageRunner, SendOutcome, MessageCancelled, validate_message,
)
from dyops.private_message_browser import decode_send_receipt, identity_matches, request_matches
from dyops.message_text import expand_template, process_template_text
from dyops.sensitive_words import PRESETS, strip_zero_width


class Credentials:
    def decrypt_json(self, value):
        return {"cookies": [], "origins": []}


class FastPause(PauseControl):
    def __init__(self):
        super().__init__()
        self.waits = []

    def wait(self, seconds, stop):
        self.waits.append(seconds)
        self.checkpoint(stop)


class Transport:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def send(self, account, storage, snapshot, commit, stop, pause, progress):
        self.calls.append((account.id, snapshot))
        if self.handler:
            return self.handler(snapshot, commit, stop)
        commit()
        return SendOutcome("sent", message_id="receipt-" + snapshot["uid"])


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "db.sqlite")
        self.db.initialize()
        self.account = self.db.create_account("同名账号", b"state", profile=AccountProfile(uid="100", sec_uid="self"))
        self.template = self.db.save_private_message_template("模板", "你好\n欢迎")
        self.config = {"interval_min": 1, "interval_max": 2, "account_limit": 20, "global_limit": 20}
        self.stop = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def plan(self, count=1):
        targets = [{"dedup_key": "sec-{}".format(i), "sec_uid": "sec-{}".format(i),
                    "uid": str(200 + i), "nickname": "目标{}".format(i)} for i in range(count)]
        self.db.upsert_private_message_targets(targets)
        return [dict(t, sender_account="同名账号", sender_account_id=self.account,
                     template_id=self.template, line_index=i % 2, message="正文{}".format(i),
                     actions={}, aweme_id="123") for i, t in enumerate(targets)]

    def run_plan(self, plan, transport=None, pause=None):
        run_id = self.db.create_private_message_run(plan, self.config)
        runner = PrivateMessageRunner(self.db, Credentials(), transport or Transport(), pause or FastPause())
        result = runner.run(run_id, self.stop, lambda text: None)
        return run_id, result

    def assign_targets(self):
        """把目标标成「已分配（未发送）」，模拟界面点过分配后的落库状态。"""
        rows = self.db.list_private_message_targets()
        for row in rows:
            row["sender_account"] = "同名账号"
            row["sender_account_id"] = self.account
            row["status"] = "已分配（未发送）"
        self.db.update_private_message_targets(rows)

    def test_success_and_usage_are_committed_once(self):
        plan = self.plan(3)
        pause = FastPause()
        run, result = self.run_plan(plan, pause=pause)
        self.assertEqual(result["sent"], 3)
        rows = self.db.list_private_message_targets()
        self.assertTrue(all(r["status"] == "已发送" and r["sent_at"] and r["message_id"] for r in rows))
        self.assertTrue(all(r["sender_account_id"] == self.account for r in rows))
        stats = json.loads(self.db.list_private_message_templates()[0]["call_stats"])
        self.assertEqual(stats["counts"], {"0": 2, "1": 1})
        self.assertEqual(len(pause.waits), 2)
        attempt = self.db.list_private_message_attempts(run)[0]
        self.assertFalse(self.db.finish_private_message_attempt(attempt["id"], SendOutcome("sent", message_id="again")))
        with self.assertRaises(ValueError):
            self.db.create_private_message_run(plan, self.config)

    def test_message_ticket_denial_prevents_private_send(self):
        plan = self.plan(1)
        run_id = self.db.create_private_message_run(plan, self.config)
        transport = Transport()
        runner = PrivateMessageRunner(
            self.db, Credentials(), transport, FastPause(),
            ticket_check=lambda: "消息发送授权已关闭",
        )

        result = runner.run(run_id, self.stop, lambda text: None)

        self.assertEqual(result["state"], "stopped")
        self.assertEqual(transport.calls, [])
        self.assertEqual(self.db.get_private_message_run(run_id)["status"], "stopped")

    def test_stopped_run_keeps_existing_assignment(self):
        """停止后保留「已分配（未发送）」，重启才不用重新分配一次。"""
        plan = self.plan(1)
        self.assign_targets()
        run_id = self.db.create_private_message_run(plan, self.config)
        result = PrivateMessageRunner(
            self.db, Credentials(), Transport(), FastPause(),
            ticket_check=lambda: "消息发送授权已关闭",
        ).run(run_id, self.stop, lambda text: None)

        self.assertEqual(result["state"], "stopped")
        row = self.db.list_private_message_targets()[0]
        self.assertEqual(row["status"], "已分配（未发送）")
        self.assertEqual(row["sender_account_id"], self.account)

    def test_recovered_run_keeps_existing_assignment(self):
        """上次进程崩溃后重启：回收 run 不能把已分配状态抹成「待发送」。"""
        plan = self.plan(1)
        self.assign_targets()
        self.db.create_private_message_run(plan, self.config)
        with patch("dyops.private_message_outbox._process_alive", return_value=False):
            self.db.recover_private_message_runs()

        row = self.db.list_private_message_targets()[0]
        self.assertEqual(row["status"], "已分配（未发送）")
        self.assertEqual(row["sender_account_id"], self.account)

    def test_failed_attempt_is_retried_before_dispatch(self):
        """确定没发出去的失败会按配置重试，重试成功后只算一条已发送。"""
        config = dict(self.config, retry_times=2, retry_delay_seconds=7)
        state = {"left": 2}

        def handler(snapshot, commit, stop):
            if state["left"] > 0:
                state["left"] -= 1
                return SendOutcome("failed", "临时失败")
            commit()
            return SendOutcome("sent", message_id="ok-" + snapshot["uid"])

        transport = Transport(handler)
        pause = FastPause()
        run_id = self.db.create_private_message_run(self.plan(1), config)
        result = PrivateMessageRunner(self.db, Credentials(), transport, pause).run(
            run_id, self.stop, lambda text: None
        )
        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(pause.waits.count(7), 2)
        self.assertEqual(self.db.list_private_message_targets()[0]["status"], "已发送")

    def test_retry_budget_is_bounded_and_failure_is_recorded(self):
        config = dict(self.config, retry_times=1, retry_delay_seconds=5)
        transport = Transport(lambda snapshot, commit, stop: SendOutcome("failed", "始终失败"))
        run_id = self.db.create_private_message_run(self.plan(1), config)
        result = PrivateMessageRunner(self.db, Credentials(), transport, FastPause()).run(
            run_id, self.stop, lambda text: None
        )
        self.assertEqual(result["failed"], 1)
        self.assertEqual(len(transport.calls), 2)
        row = self.db.list_private_message_targets()[0]
        self.assertEqual(row["status"], "发送失败")
        self.assertIn("始终失败", row["error_message"])

    def test_consecutive_failures_pause_then_continue(self):
        config = dict(self.config, breaker_failures=2, breaker_pause_seconds=300)
        transport = Transport(lambda snapshot, commit, stop: SendOutcome("failed", "连续失败"))
        pause = FastPause()
        run_id = self.db.create_private_message_run(self.plan(3), config)
        result = PrivateMessageRunner(self.db, Credentials(), transport, pause).run(
            run_id, self.stop, lambda text: None
        )
        self.assertEqual(result["failed"], 3)
        self.assertEqual(pause.waits.count(300), 1)
        self.assertEqual(len(transport.calls), 3)

    def test_transient_readonly_database_error_is_retried(self):
        """数据库被瞬时锁成只读时重试写库，不把整轮任务打断。"""
        calls = {"n": 0}
        original = self.db.finish_private_message_attempt

        def flaky(attempt_id, outcome):
            calls["n"] += 1
            if calls["n"] == 1:
                raise sqlite3.OperationalError("attempt to write a readonly database")
            return original(attempt_id, outcome)

        run_id = self.db.create_private_message_run(self.plan(1), self.config)
        runner = PrivateMessageRunner(self.db, Credentials(), Transport(), FastPause())
        with patch.object(PrivateMessageRunner, "DB_RETRY_DELAY", 0.01), \
                patch.object(self.db, "finish_private_message_attempt", side_effect=flaky):
            result = runner.run(run_id, self.stop, lambda text: None)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.db.get_private_message_run(run_id)["status"], "completed")

    def test_dispatch_committed_before_transport_side_effect(self):
        plan = self.plan()
        def handler(snapshot, commit, stop):
            before = self.db.list_private_message_attempts()[0]
            self.assertEqual(before["state"], "preparing")
            commit()
            self.assertEqual(self.db.list_private_message_attempts()[0]["state"], "dispatching")
            return SendOutcome("sent", message_id="ok")
        self.run_plan(plan, Transport(handler))

    def test_cancel_before_dispatch_requeues_without_usage(self):
        plan = self.plan(2)
        def handler(snapshot, commit, stop):
            stop.set()
            raise MessageCancelled("stop")
        _, result = self.run_plan(plan, Transport(handler))
        self.assertEqual(result["state"], "stopped")
        # 已认领未提交的项保留分配（不再退回「待发送」），没轮到的仍是「待发送」。
        self.assertEqual([r["status"] for r in self.db.list_private_message_targets()],
                         ["已分配（未发送）", "待发送"])
        self.assertFalse(self.db.list_private_message_templates()[0]["call_stats"])

    def test_cancel_after_dispatch_is_unknown_and_never_retried(self):
        plan = self.plan(2)
        def handler(snapshot, commit, stop):
            commit()
            stop.set()
            raise MessageCancelled("stop")
        self.run_plan(plan, Transport(handler))
        rows = self.db.list_private_message_targets()
        self.assertEqual([r["status"] for r in rows], ["结果未知", "待发送"])
        self.assertFalse(rows[0]["sent_at"])
        self.db.reset_failed_private_message_targets([rows[0]["dedup_key"]])
        self.assertEqual(self.db.list_private_message_targets()[0]["status"], "结果未知")
        self.stop.clear()
        transport = Transport()
        self.run_plan(plan, transport)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0][1]["uid"], plan[1]["uid"])

    def test_error_after_dispatch_is_unknown_no_next_send(self):
        plan = self.plan(2)
        def handler(snapshot, commit, stop):
            commit()
            raise RuntimeError("connection lost")
        transport = Transport(handler)
        _, result = self.run_plan(plan, transport)
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(len(transport.calls), 1)
        self.assertFalse(self.db.list_private_message_templates()[0]["call_stats"])

    def test_fake_success_without_dispatch_or_receipt_not_accepted(self):
        for dispatched in (False, True):
            with self.subTest(dispatched=dispatched):
                if dispatched:
                    self.db.delete_private_message_targets()
                    with self.db.connect() as conn:
                        conn.execute("DELETE FROM private_message_attempts")
                        conn.commit()
                plan = self.plan()
                def handler(snapshot, commit, stop):
                    if dispatched:
                        commit()
                    return SendOutcome("sent")
                _, result = self.run_plan(plan, Transport(handler))
                self.assertEqual(result["unknown"], 1)

    def test_failed_requires_explicit_retry(self):
        plan = self.plan()
        self.run_plan(plan, Transport(lambda *_: SendOutcome("failed", "拒收")))
        with self.assertRaises(ValueError):
            self.db.create_private_message_run(plan, self.config)
        self.db.reset_failed_private_message_targets([plan[0]["dedup_key"]])
        _, result = self.run_plan(plan)
        self.assertEqual(result["sent"], 1)

    def test_restriction_stops_all_accounts(self):
        plan = self.plan(3)
        transport = Transport(lambda *_: SendOutcome("needs_human", "触发验证", halt=True, session_status="needs_human"))
        _, result = self.run_plan(plan, transport)
        self.assertEqual(result["state"], "attention")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(self.db.get_account(self.account).session_status, "needs_human")
        self.assertEqual(self.db.list_private_message_targets()[1]["status"], "待发送")

    def test_same_name_accounts_use_stable_ids(self):
        second = self.db.create_account("同名账号", b"state2", profile=AccountProfile(uid="101"))
        plan = self.plan(2)
        plan[1]["sender_account_id"] = second
        transport = Transport()
        self.run_plan(plan, transport)
        self.assertEqual([row[0] for row in transport.calls], [self.account, second])

    def test_delete_reimport_does_not_defeat_sent_ledger(self):
        plan = self.plan()
        self.run_plan(plan)
        self.db.delete_private_message_targets()
        changed_key = dict(plan[0], dedup_key="new-key", status="待发送")
        self.db.upsert_private_message_targets([changed_key])
        with self.assertRaises(ValueError):
            self.db.create_private_message_run([changed_key], self.config)

    def test_atomic_run_claim_and_active_delete_guard(self):
        plan = self.plan()
        def create():
            try:
                return self.db.create_private_message_run(plan, self.config)
            except ValueError:
                return None
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: create(), range(2)))
        self.assertEqual(sum(bool(r) for r in results), 1)
        with self.assertRaises(ValueError):
            self.db.delete_private_message_targets()
        run = next(r for r in results if r)
        attempt = self.db.list_private_message_attempts(run)[0]
        self.assertTrue(self.db.claim_private_message_attempt(attempt["id"]))
        self.assertFalse(self.db.claim_private_message_attempt(attempt["id"]))

    def test_dead_process_recovery_distinguishes_prepared_and_dispatched(self):
        plan = self.plan(3)
        run = self.db.create_private_message_run(plan, self.config)
        attempts = self.db.list_private_message_attempts(run)
        for row in attempts[:2]:
            self.db.claim_private_message_attempt(row["id"])
        self.db.dispatch_private_message_attempt(attempts[0]["id"])
        self.db.recover_private_message_runs()  # current owner still alive
        self.assertEqual(self.db.get_private_message_run(run)["status"], "running")
        with patch("dyops.private_message_outbox._process_alive", return_value=False):
            self.db.recover_private_message_runs()
        # 已提交（dispatching）→ 结果未知；已认领未提交 → 保留分配；没动过的 → 待发送
        self.assertEqual([r["status"] for r in self.db.list_private_message_targets()],
                         ["结果未知", "已分配（未发送）", "待发送"])

    def test_stale_or_too_large_plan_rejected_atomically(self):
        plan = self.plan(2)
        for key, value in (("message", "🙂" * 501), ("uid", "wrong"), ("sender_account_id", "")):
            with self.subTest(key=key):
                bad = [plan[0], dict(plan[1], **{key: value})]
                with self.assertRaises(ValueError):
                    self.db.create_private_message_run(bad, self.config)
                self.assertEqual(self.db.list_private_message_attempts(), [])

    def test_limits_enforced_in_store_not_only_ui(self):
        plan = self.plan(2)
        for key in ("account_limit", "global_limit"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.db.create_private_message_run(plan, dict(self.config, **{key: 1}))

    def test_manual_confirmation_is_explicit_audited_and_counts_once(self):
        plan = self.plan()
        def handler(snapshot, commit, stop):
            commit()
            return SendOutcome("unknown", "缺少回执", halt=True)
        self.run_plan(plan, Transport(handler))
        self.assertFalse(self.db.list_private_message_templates()[0]["call_stats"])
        self.db.confirm_private_message_sent([plan[0]["dedup_key"]])
        self.db.confirm_private_message_sent([plan[0]["dedup_key"]])
        self.assertEqual(self.db.list_private_message_targets()[0]["message_id"], "operator-confirmed")
        self.assertEqual(json.loads(self.db.list_private_message_templates()[0]["call_stats"])["counts"], {"0": 1})


class ReceiptAndTextTests(unittest.TestCase):
    def test_receipt_requires_both_status_and_message_id(self):
        cases = [
            (200, {"status_code": 0, "data": {"message_id": "123"}}, "sent"),
            (200, {"status_code": 0}, "unknown"),
            (200, {"message_id": "123"}, "unknown"),
            (200, {"success": True}, "unknown"),
            (200, {"status_code": False, "message_id": "123"}, "unknown"),
            (200, {"status_code": 1, "message_id": "123"}, "failed"),
            (200, "OK", "unknown"),
            (500, {"status_code": 0, "message_id": "123"}, "unknown"),
            (429, {}, "needs_human"),
            (403, {}, "needs_human"),
            (401, {}, "needs_human"),
            (200, {"status_code": 1, "status_msg": "操作频繁"}, "needs_human"),
        ]
        for http, payload, state in cases:
            with self.subTest(http=http, payload=payload):
                self.assertEqual(decode_send_receipt(http, payload).state, state)

    def test_identity_does_not_use_nickname_or_ignore_conflicts(self):
        self.assertFalse(identity_matches({"nickname": "同名"}, {"nickname": "同名"}))
        self.assertFalse(identity_matches({"uid": "1", "sec_uid": "a"}, {"uid": "1", "sec_uid": "b"}))
        self.assertTrue(identity_matches({"uid": "1"}, {"uid": "1", "sec_uid": "b"}))

    def test_sec_uid_outranks_a_legacy_uid(self):
        # Same person, two uid formats: 11-digit legacy row vs 16-digit response.
        self.assertTrue(identity_matches(
            {"uid": "3336338821616451", "sec_uid": "MS4wLjABAAAA"},
            {"uid": "111443835690", "sec_uid": "MS4wLjABAAAA"},
        ))
        # A different sec_uid still fails, whatever the uid says.
        self.assertFalse(identity_matches(
            {"uid": "111443835690", "sec_uid": "MS4wLjABAAAAother"},
            {"uid": "111443835690", "sec_uid": "MS4wLjABAAAA"},
        ))

    def test_request_correlation(self):
        class Request:
            post_data = ""
        req = Request()
        for data, expected in [
            ({"receiver_uid": "200", "content": "正文"}, True),
            ({"receiver_uid": "201", "content": "正文"}, False),
            ({"receiver_uid": "200", "content": "另一个内容"}, False),
            ({}, False),
            ({"conversation_short_id": "conv", "content": '{"text":"正文"}'}, True),
        ]:
            req.post_data = json.dumps(data)
            self.assertEqual(request_matches(req, {"uid": "200"}, "正文", "conv"), expected)
        req.post_data = "receiver_uid=200&content=hello"
        self.assertTrue(request_matches(req, {"uid": "200"}, "hello"))

    def test_placeholder_protection_and_blank_line_integrity(self):
        for name, (settings, combo, batch) in PRESETS.items():
            with self.subTest(name=name):
                rows = process_template_text("你好{昵称} {UID} {抖音号}\n\n欢迎", settings, combo, batch)
                for _, text in rows:
                    self.assertTrue(all(token in text for token in ("{昵称}", "{UID}", "{抖音号}")))
                    self.assertEqual(len(text.split("\n")), 3)
                    self.assertEqual(text.split("\n")[1], "")

    def test_invisible_and_utf16_message_limits(self):
        for value in ("", "\ufeff\u200b", "🙂" * 501, "x\ny"):
            with self.assertRaises(ValueError):
                validate_message(value)
        validate_message("🙂" * 500)
        validate_message("\ufeff你好\u200b")

    def test_template_expansion_is_single_pass_and_rejects_missing_values(self):
        self.assertEqual(expand_template("{ 昵称 } { UID }", {"nickname": "{UID}", "uid": "200"}), "{UID} 200")
        for text in ("{抖音号}", "{}", "{unknown}"):
            with self.assertRaises(ValueError):
                expand_template(text, {"uid": "200"})

    def test_pause_and_stop_interrupt_without_extra_dispatch(self):
        pause, stop = PauseControl(), threading.Event()
        pause.paused.set()
        timer = threading.Timer(0.05, stop.set)
        timer.start()
        try:
            with self.assertRaises(MessageCancelled):
                pause.checkpoint(stop)
        finally:
            timer.join()


class AccountIsolationTests(unittest.TestCase):
    """一个账号掉登录，不能把整批任务拖停（24 小时连续发的底线）。"""

    class ByAccountTransport(Transport):
        def __init__(self, handlers):
            super().__init__()
            self.handlers = handlers

        def send(self, account, storage, snapshot, commit, stop, pause, progress):
            self.calls.append((account.id, snapshot))
            handler = self.handlers.get(account.id)
            if handler is not None:
                return handler(snapshot, commit, stop)
            commit()
            return SendOutcome("sent", message_id="receipt-" + snapshot["uid"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "db.sqlite")
        self.db.initialize()
        self.account_a = self.db.create_account("甲号", b"state", profile=AccountProfile(uid="100"))
        self.account_b = self.db.create_account("乙号", b"state", profile=AccountProfile(uid="101"))
        self.template = self.db.save_private_message_template("模板", "你好")
        self.config = {"interval_min": 1, "interval_max": 2, "account_limit": 20, "global_limit": 20}
        self.stop = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def _plan(self, owners):
        targets = [
            {"dedup_key": "sec-{}".format(i), "sec_uid": "sec-{}".format(i),
             "uid": str(300 + i), "nickname": "目标{}".format(i)}
            for i in range(len(owners))
        ]
        self.db.upsert_private_message_targets(targets)
        names = {self.account_a: "甲号", self.account_b: "乙号"}
        return [
            dict(target, sender_account=names[owner], sender_account_id=owner,
                 template_id=self.template, line_index=0, message="正文{}".format(i),
                 actions={}, aweme_id="123")
            for i, (target, owner) in enumerate(zip(targets, owners))
        ]

    def _run(self, plan, transport):
        run_id = self.db.create_private_message_run(plan, self.config)
        runner = PrivateMessageRunner(self.db, Credentials(), transport, FastPause())
        return run_id, runner.run(run_id, self.stop, lambda text: None)

    def test_expired_account_is_skipped_and_others_keep_sending(self):
        plan = self._plan([self.account_a, self.account_a, self.account_b, self.account_b])
        transport = self.ByAccountTransport({
            self.account_a: lambda *_: SendOutcome(
                "needs_human", "登录已失效，请重新登录", halt=True, session_status="expired"
            ),
        })
        _, result = self._run(plan, transport)
        self.assertEqual(result["state"], "completed")   # 不是 attention/stopped
        self.assertEqual(result["sent"], 2)              # 乙号两条照发
        self.assertEqual(result["needs_human"], 1)       # 甲号第一条判待人工
        # 甲号剩余那条被跳过，保持待发送，没有白白报失败
        rows = {row["dedup_key"]: row for row in self.db.list_private_message_targets()}
        self.assertEqual(rows["sec-1"]["status"], "待发送")
        self.assertEqual(rows["sec-3"]["status"], "已发送")
        # 失效账号被标记，后续不会再被选中
        self.assertEqual(self.db.get_account(self.account_a).session_status, "expired")

    def test_all_accounts_expired_pauses_the_run(self):
        plan = self._plan([self.account_a, self.account_b])
        failing = lambda *_: SendOutcome(
            "needs_human", "登录已失效，请重新登录", halt=True, session_status="expired"
        )
        transport = self.ByAccountTransport({self.account_a: failing, self.account_b: failing})
        _, result = self._run(plan, transport)
        self.assertEqual(result["state"], "attention")
        self.assertIn("所有发送账号", result["reason"])

    def test_rate_limit_halt_still_stops_the_whole_run(self):
        """429 这类不是「账号失效」，仍按任务级停止，避免明显被限流还硬发。"""
        plan = self._plan([self.account_a, self.account_b])
        transport = self.ByAccountTransport({
            self.account_a: lambda *_: SendOutcome(
                "needs_human", "发送回执 HTTP 429：请求过于频繁", halt=True
            ),
        })
        _, result = self._run(plan, transport)
        self.assertEqual(result["state"], "attention")
        self.assertEqual(result["sent"], 0)  # 后面的乙号没被继续发


class LeaseWaitTests(unittest.TestCase):
    """授权服务短暂不可用：暂停发送等恢复，别把整批任务判死。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "db.sqlite")
        self.db.initialize()
        self.account = self.db.create_account("甲号", b"state", profile=AccountProfile(uid="100"))
        self.template = self.db.save_private_message_template("模板", "你好")
        self.config = {"interval_min": 1, "interval_max": 2, "account_limit": 20, "global_limit": 20}
        self.stop = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def _plan(self, count=2):
        targets = [
            {"dedup_key": "sec-{}".format(i), "sec_uid": "sec-{}".format(i),
             "uid": str(400 + i), "nickname": "目标{}".format(i)}
            for i in range(count)
        ]
        self.db.upsert_private_message_targets(targets)
        return [
            dict(target, sender_account="甲号", sender_account_id=self.account,
                 template_id=self.template, line_index=0, message="正文{}".format(i),
                 actions={}, aweme_id="123")
            for i, target in enumerate(targets)
        ]

    def _run(self, plan, ticket_check, pause=None, retry=0.01, budget=0.05):
        run_id = self.db.create_private_message_run(plan, self.config)
        pause = pause or FastPause()
        runner = PrivateMessageRunner(
            self.db, Credentials(), Transport(), pause, ticket_check=ticket_check
        )
        with patch.object(PrivateMessageRunner, "LEASE_RETRY_SECONDS", retry), \
                patch.object(PrivateMessageRunner, "LEASE_WAIT_SECONDS", budget):
            return runner.run(run_id, self.stop, lambda text: None), pause

    def test_waits_and_continues_after_lease_recovers(self):
        state = {"n": 0}

        def ticket():
            state["n"] += 1
            return "与服务器通讯失败:502" if state["n"] <= 2 else None

        result, pause = self._run(self._plan(2), ticket)
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["sent"], 2)
        self.assertTrue(pause.waits)          # 真的等过，不是直接跳过

    def test_expired_license_stops_immediately(self):
        result, pause = self._run(self._plan(2), lambda: "账号已过期，请续费")
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["sent"], 0)
        self.assertEqual(pause.waits, [])     # 明确拒绝不等

    def test_gives_up_after_wait_budget(self):
        result, pause = self._run(self._plan(2), lambda: "与服务器通讯失败:502", budget=0.05)
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["sent"], 0)
        self.assertIn("通讯失败", result["reason"])

    def test_session_invalid_does_not_wait(self):
        """登录态失效要人工重登，等下去只会每轮再登一次、招来验证码。"""
        result, pause = self._run(
            self._plan(2),
            lambda: "消息发送授权续期失败：登录已失效，请尝试重新登录；已有结果已保留。",
        )
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(pause.waits, [])

    def test_ticket_expiring_during_outage_is_waited(self):
        """票据到期那一刻碰上 502：属于抖动，等续上就行，不能当场判死。"""
        state = {"n": 0}

        def ticket():
            state["n"] += 1
            if state["n"] == 1:
                return "消息发送授权票据到期，续期暂时失败：与服务器通讯失败:502；正在等待重试。"
            return None

        result, pause = self._run(self._plan(2), ticket)
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["sent"], 2)
        self.assertTrue(pause.waits)
        self.assertEqual(result["reason"], "")


class StallDiagnosticsTests(unittest.TestCase):
    """2026-11-25 事故：卡死 8 分钟后只知道「卡了」，不知道卡在哪一步。

    这里锁三件事：卡死时能说出阶段、现场只进文件不进用户日志、阈值不能低于实测慢速发送。
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "db.sqlite")
        self.db.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def _runner(self, transport):
        return PrivateMessageRunner(self.db, Credentials(), transport, FastPause())

    def test_stall_message_names_the_phase_without_internal_detail(self):
        seen = []
        transport = Transport()
        transport.last_phase = "打开目标主页"
        runner = self._runner(transport)
        runner.SEND_STALL_SECONDS = 0.0
        runner.STALL_CHECK_INTERVAL = 0.02
        runner._send_started_at = time.monotonic() - 600
        stop_event = threading.Event()
        thread = threading.Thread(
            target=runner._stall_watchdog, args=("run-1", stop_event, seen.append), daemon=True,
        )
        thread.start()
        deadline = time.monotonic() + 3
        while not seen and time.monotonic() < deadline:
            time.sleep(0.02)
        runner._watchdog_stop.set()
        thread.join(timeout=2)
        text = "\n".join(seen)
        self.assertIn("卡在「打开目标主页」", text)
        # 用户面板只留人话：进程数、内存、内部组件名都不该出现。
        self.assertNotIn("chrome", text.lower())
        self.assertNotIn("无头", text)
        self.assertNotIn("MB", text)

    def test_stall_snapshot_is_written_without_message_content(self):
        from dyops.private_message_browser import PrivateMessageBrowserTransport

        class _Config:
            database_path = str(Path(self.temp.name) / "db.sqlite")
            login_timeout_seconds = 60

        class _Service:
            config = _Config()

        transport = PrivateMessageBrowserTransport(_Service(), headless=True)
        transport.last_phase = "等待发送回执"
        transport.last_url = "https://www.douyin.com/user/abc"
        path = transport.dump_stall_snapshot(481.5, 480.0)
        self.assertTrue(path)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(data["phase"], "等待发送回执")
        self.assertEqual(data["idle_seconds"], 481.5)
        self.assertIn("memory", data)
        self.assertIn("browsers", data)
        self.assertNotIn("正文", json.dumps(data, ensure_ascii=False))

    def test_missing_snapshot_support_does_not_break_watchdog(self):
        runner = self._runner(Transport())
        self.assertEqual(runner._dump_stall(500.0), "")

    def test_stall_threshold_stays_above_measured_slow_send(self):
        """实测正常但慢的一条 236 秒；阈值必须留足余量，否则误杀正在成功的发送。"""
        self.assertGreaterEqual(PrivateMessageRunner.SEND_STALL_SECONDS, 236 * 1.5)


class StallRecoveryTests(unittest.TestCase):
    """2026-11-26 策略：卡住不再「一条卡死就停整批」。

    改成：结束本次任务的浏览器 → 主线程重启浏览器 → 重试当前目标；
    连续重启 STALL_RETRY_LIMIT（2）次仍无响应才停任务。
    已提交（dispatched）的项一律不重试，避免重复私信。
    """

    CONFIG = {"interval_min": 1, "interval_max": 1, "account_limit": 20, "global_limit": 20}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "db.sqlite")
        self.db.initialize()
        self.account = self.db.create_account(
            "同名账号", b"state", profile=AccountProfile(uid="100", sec_uid="self"))
        self.template = self.db.save_private_message_template("模板", "你好")
        self.stop = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def _plan(self, count=1):
        targets = [
            {"dedup_key": "sec-{}".format(i), "sec_uid": "sec-{}".format(i),
             "uid": str(300 + i), "nickname": "目标{}".format(i)}
            for i in range(count)
        ]
        self.db.upsert_private_message_targets(targets)
        return [
            dict(t, sender_account="同名账号", sender_account_id=self.account,
                 template_id=self.template, line_index=0, message="正文",
                 actions={}, aweme_id="123")
            for t in targets
        ]

    def _runner(self, transport):
        runner = PrivateMessageRunner(self.db, Credentials(), transport, FastPause())
        # 把时间压到毫秒级，避免测试真等 8 分钟。
        runner.SEND_STALL_SECONDS = 0.05
        runner.STALL_CHECK_INTERVAL = 0.01
        runner.SEND_STALL_KILL_SECONDS = 3.0
        runner.STALL_RETRY_DELAY = 0.0
        # 生产里这一步是结束 chrome 进程；测试里换成「放行卡住的调用」。
        # 不覆盖的话会真的去结束本机 chrome，绝对不能这么干。
        runner._kill_stalled_browser = lambda progress=None: transport.release.set()
        return runner

    def test_stall_restarts_browser_and_retries_the_same_target(self):
        """第 1 次卡死 → 结束浏览器 → 重启 → 重试同一条 → 发出。"""
        transport = StallTransport(["stall", "sent"])
        runner = self._runner(transport)
        run_id = self.db.create_private_message_run(self._plan(1), dict(self.CONFIG))
        result = runner.run(run_id, self.stop, lambda text: None)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(transport.restarts, 1)
        self.assertEqual(len(transport.calls), 2)       # 同一条被发了两次尝试
        self.assertEqual(self.db.list_private_message_targets()[0]["status"], "已发送")

    def test_gives_up_only_after_two_failed_restarts(self):
        """连续 2 次重启仍卡死，第 3 次才停任务。"""
        transport = StallTransport(["stall", "stall", "stall"])
        runner = self._runner(transport)
        run_id = self.db.create_private_message_run(self._plan(1), dict(self.CONFIG))
        result = runner.run(run_id, self.stop, lambda text: None)
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["sent"], 0)
        self.assertEqual(transport.restarts, 2)         # 恰好重试 2 次
        self.assertEqual(len(transport.calls), 3)       # 原始 1 次 + 重试 2 次
        self.assertEqual(
            self.db.list_private_message_targets()[0]["status"], "已分配（未发送）")

    def test_stall_after_dispatch_is_unknown_and_never_resent(self):
        """已点过发送再卡死：只能记「结果未知」，绝不能重发造成重复私信。"""
        transport = DispatchThenStallTransport()
        runner = self._runner(transport)
        run_id = self.db.create_private_message_run(self._plan(1), dict(self.CONFIG))
        result = runner.run(run_id, self.stop, lambda text: None)
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["sent"], 0)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.restarts, 0)


class StallTransport(Transport):
    """按脚本模拟发送：stall = 卡住直到看门狗放行，sent = 正常发出。"""

    headless = True

    def __init__(self, script):
        super().__init__()
        self.script = list(script)
        self.release = threading.Event()
        self.restarts = 0

    def send(self, account, storage, snapshot, commit, stop, pause, progress):
        self.calls.append((account.id, snapshot))
        mode = self.script.pop(0) if self.script else "sent"
        if mode == "stall":
            # 每次卡住都要重新挂起：上一轮的「结束浏览器」已经放行过。
            self.release.clear()
            self.release.wait(timeout=15)
            raise RuntimeError("Target page, context or browser has been closed")
        commit()
        return SendOutcome("sent", message_id="ok-" + snapshot["uid"])

    def restart_browser(self):
        self.restarts += 1


class DispatchThenStallTransport(Transport):
    """已提交（点过发送）之后卡死：模拟 Playwright 永久阻塞。"""

    headless = True

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.restarts = 0

    def send(self, account, storage, snapshot, commit, stop, pause, progress):
        self.calls.append((account.id, snapshot))
        commit()
        self.release.wait(timeout=15)
        raise RuntimeError("Target page, context or browser has been closed")

    def restart_browser(self):
        self.restarts += 1


if __name__ == "__main__":
    unittest.main()
