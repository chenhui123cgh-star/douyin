from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.config import AppConfig
from dyops.kauth_client import (
    COMMENT_TICKET_FUNCTION,
    KauthClient,
    MESSAGE_TICKET_FUNCTION,
    NURTURE_TICKET_FUNCTION,
    VIDEO_TICKET_FUNCTION,
)
from dyops.video_ticket import VideoTicketLease


def _ticket(lease_seconds: int = 300, **overrides) -> str:
    value = {
        "v": 1,
        "feature": "keyword_video",
        "enabled": True,
        "lease_seconds": lease_seconds,
    }
    value.update(overrides)
    return json.dumps(value)


class KauthVideoTicketTests(unittest.TestCase):
    def _client(self, response) -> KauthClient:
        client = KauthClient(AppConfig())

        class FakeSdk:
            def __init__(self):
                self.calls = []

            def callFunction(self, name, params):
                self.calls.append((name, params))
                return response

        client._sdk = FakeSdk()
        return client

    def test_fetches_named_function_and_validates_ticket(self):
        client = self._client(SimpleNamespace(
            success=True, result=_ticket(), code=200, msg="ok",
        ))

        result = client.fetch_video_ticket()

        self.assertEqual(result, {"success": True, "lease_seconds": 300})
        self.assertEqual(client._sdk.calls, [(VIDEO_TICKET_FUNCTION, [])])

    def test_fetches_comment_function_and_validates_feature(self):
        client = self._client(SimpleNamespace(
            success=True,
            result=_ticket(feature="comment_collect"),
            code=200,
            msg="ok",
        ))

        result = client.fetch_comment_ticket()

        self.assertEqual(result, {"success": True, "lease_seconds": 300})
        self.assertEqual(client._sdk.calls, [(COMMENT_TICKET_FUNCTION, [])])

    def test_comment_ticket_rejects_video_feature(self):
        result = self._client(SimpleNamespace(
            success=True, result=_ticket(), code=200, msg="ok",
        )).fetch_comment_ticket()

        self.assertFalse(result["success"])
        self.assertIn("功能不匹配", result["message"])

    def test_fetches_message_function_and_validates_feature(self):
        client = self._client(SimpleNamespace(
            success=True,
            result=_ticket(lease_seconds=86400, feature="message_send"),
            code=200,
            msg="ok",
        ))

        result = client.fetch_message_ticket()

        self.assertEqual(result, {"success": True, "lease_seconds": 86400})
        self.assertEqual(client._sdk.calls, [(MESSAGE_TICKET_FUNCTION, [])])

    def test_fetches_nurture_function_and_validates_feature(self):
        client = self._client(SimpleNamespace(
            success=True,
            result=_ticket(lease_seconds=86400, feature="auto_nurture"),
            code=200,
            msg="ok",
        ))

        result = client.fetch_nurture_ticket()

        self.assertEqual(result, {"success": True, "lease_seconds": 86400})
        self.assertEqual(client._sdk.calls, [(NURTURE_TICKET_FUNCTION, [])])

    def test_rejects_disabled_wrong_feature_and_bad_lease(self):
        for payload in (
            _ticket(enabled=False),
            _ticket(feature="comment_collect"),
            _ticket(lease_seconds=29),
            _ticket(lease_seconds=86401),
            "not-json",
        ):
            with self.subTest(payload=payload):
                result = self._client(SimpleNamespace(
                    success=True, result=payload, code=200, msg="ok",
                )).fetch_video_ticket()
                self.assertFalse(result["success"])
                self.assertFalse(result["transient"])

    def test_classifies_network_failure_as_transient(self):
        result = self._client(SimpleNamespace(
            success=False, result="", code=-1, msg="与服务器通讯失败",
        )).fetch_video_ticket()
        self.assertTrue(result["transient"])

    def test_classifies_expired_account_as_denial(self):
        result = self._client(SimpleNamespace(
            success=False, result="", code=1004, msg="卡密已过期",
        )).fetch_video_ticket()
        self.assertFalse(result["transient"])


class VideoTicketLeaseTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0

    def _lease(self, responses, label="视频采集"):
        pending = list(responses)

        def provider():
            return pending.pop(0)

        return VideoTicketLease(provider, clock=lambda: self.now, label=label), pending

    def test_start_denial_blocks_immediately(self):
        lease, _ = self._lease([{"success": False, "message": "关闭"}])
        self.assertIn("关闭", lease.start())

    def test_reuses_ticket_until_expiry(self):
        calls = []

        def provider():
            calls.append(1)
            return {"success": True, "lease_seconds": 86400}

        lease = VideoTicketLease(provider, clock=lambda: self.now, label="消息发送")

        self.assertIsNone(lease.start())
        self.now = 86399
        self.assertIsNone(lease.start())
        self.assertEqual(len(calls), 1)
        self.now = 86400
        self.assertIsNone(lease.start())
        self.assertEqual(len(calls), 2)

    def test_restored_ticket_avoids_remote_call_until_expiry(self):
        calls = []

        def provider():
            calls.append(1)
            return {"success": True, "lease_seconds": 86400}

        lease = VideoTicketLease(provider, clock=lambda: self.now, label="消息发送")
        self.assertTrue(lease.restore(3600))
        self.assertIsNone(lease.start())
        self.now = 3539
        self.assertIsNone(lease.check())
        self.assertEqual(calls, [])
        self.now = 3540
        self.assertIsNone(lease.check())
        self.assertEqual(calls, [1])

    def test_comment_lease_uses_comment_wording(self):
        lease, _ = self._lease(
            [{"success": False, "message": "已关闭"}], label="评论采集"
        )

        self.assertIn("评论采集授权失败", lease.start())

    def test_refreshes_after_half_lease(self):
        lease, pending = self._lease([
            {"success": True, "lease_seconds": 300},
            {"success": True, "lease_seconds": 300},
        ])
        self.assertIsNone(lease.start())
        self.now = 179
        self.assertIsNone(lease.check())
        self.assertEqual(len(pending), 1)
        self.now = 239
        self.assertIsNone(lease.check())
        self.assertEqual(len(pending), 1)
        self.now = 240
        self.assertIsNone(lease.check())
        self.assertEqual(len(pending), 0)
        self.now = 539
        self.assertIsNone(lease.check())
        self.now = 540
        # 到期必去续一次；这里续期抛的是本地异常（队列空），按抖动处理、文案不空
        self.assertTrue(lease.check())

    def test_expiry_with_transient_waits_instead_of_dying(self):
        """票据到期那一刻碰上 502：不能判成「授权已过期」，否则任务当场死。"""
        lease, _ = self._lease([
            {"success": True, "lease_seconds": 300},
            {"success": False, "transient": True, "message": "与服务器通讯失败:502"},
        ])
        self.assertIsNone(lease.start())
        self.now = 301
        reason = lease.check()
        self.assertIn("续期暂时失败", reason)
        self.assertNotIn("已过期", reason)

    def test_expiry_with_denial_still_stops(self):
        """服务端明确拒绝续期（不是抖动）才按到期收尾。"""
        lease, _ = self._lease([
            {"success": True, "lease_seconds": 300},
            {"success": False, "message": "登录已失效，请尝试重新登录"},
        ])
        self.assertIsNone(lease.start())
        self.now = 301
        self.assertIn("已过期", lease.check())

    def test_network_failure_uses_lease_until_expiry_then_retries(self):
        lease, pending = self._lease([
            {"success": True, "lease_seconds": 300},
            {"success": False, "transient": True},
            {"success": True, "lease_seconds": 300},
        ])
        self.assertIsNone(lease.start())
        self.now = 240
        self.assertIsNone(lease.check())
        self.now = 250
        self.assertIsNone(lease.check())
        self.assertEqual(len(pending), 1)
        self.now = 255
        self.assertIsNone(lease.check())
        self.assertEqual(len(pending), 0)

    def test_server_denial_stops_at_next_checkpoint(self):
        lease, _ = self._lease([
            {"success": True, "lease_seconds": 300},
            {"success": False, "transient": False, "message": "授权已关闭"},
        ])
        self.assertIsNone(lease.start())
        self.now = 240
        self.assertIn("授权已关闭", lease.check())


if __name__ == "__main__":
    unittest.main()
