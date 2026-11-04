from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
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
        self.assertEqual([r["status"] for r in self.db.list_private_message_targets()], ["待发送"] * 2)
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
        self.assertEqual([r["status"] for r in self.db.list_private_message_targets()],
                         ["结果未知", "待发送", "待发送"])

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


if __name__ == "__main__":
    unittest.main()
