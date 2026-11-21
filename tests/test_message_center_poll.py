"""私信接口轮询：报文解析、限流/登录失效分类、后台线程行为。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dyops import im_protocol as P  # noqa: E402
from dyops import message_center_poll as poll  # noqa: E402

SELF_UID = 999
PEER_A = 111
PEER_B = 222


def _message(msg_id: int, sender: int, at: int, content: str) -> bytes:
    return (
        P.varint_field(3, msg_id)
        + P.varint_field(7, sender)
        + P.bytes_field(8, content.encode("utf-8"))
        + P.varint_field(10, at)
    )


def _conversation(conversation_id: str, people, messages) -> bytes:
    core = P.bytes_field(1, conversation_id.encode("utf-8"))
    persons = b""
    for uid, sec_uid in people:
        persons += P.bytes_field(
            1, P.varint_field(1, uid) + P.string_field(5, sec_uid)
        )
    core += P.bytes_field(6, persons)
    body = P.bytes_field(1, core)
    for message in messages:
        body += P.bytes_field(2, message)
    return body


def _response(*conversations) -> bytes:
    payload = b"".join(P.bytes_field(1, conv) for conv in conversations)
    return (
        P.varint_field(3, 0)
        + P.string_field(4, "OK")
        + P.bytes_field(P.METHOD_MESSAGE_BY_INIT, payload)
    )


class InitParseTests(unittest.TestCase):
    def _snapshot(self, self_uid=SELF_UID):
        inbound = _conversation(
            "0:1:999:111",
            [(SELF_UID, "sec-self"), (PEER_A, "sec-a")],
            [
                _message(1001, PEER_A, 1_700_000_000_000, '{"text":"你们几点开门"}'),
                _message(1002, SELF_UID, 1_700_000_100_000, '{"text":"九点"}'),
                _message(1003, PEER_A, 1_700_000_200_000, '{"text":"收到了，谢谢"}'),
            ],
        )
        outbound = _conversation(
            "0:1:999:222",
            [(SELF_UID, "sec-self"), (PEER_B, "sec-b")],
            [_message(2001, SELF_UID, 1_700_000_300_000, '{"text":"您好，需要机票吗"}')],
        )
        return P.parse_init_conversations(_response(inbound, outbound), self_uid=self_uid)

    def test_latest_message_and_direction(self):
        rows = {row["conversation_id"]: row for row in self._snapshot()}
        received = rows["0:1:999:111"]
        self.assertEqual(received["peer_uid"], PEER_A)
        self.assertEqual(received["last_message_id"], "1003")
        self.assertEqual(received["last_text"], "收到了，谢谢")
        self.assertTrue(received["last_inbound"])
        self.assertEqual(received["peer_sec_uid"], "sec-a")

        sent = rows["0:1:999:222"]
        self.assertEqual(sent["peer_uid"], PEER_B)
        self.assertEqual(sent["last_text"], "您好，需要机票吗")
        self.assertFalse(sent["last_inbound"])

    def test_self_uid_inferred_from_conversations(self):
        rows = self._snapshot(self_uid=0)
        self.assertTrue(all(row["self_uid"] == SELF_UID for row in rows))
        self.assertTrue(rows[0]["last_inbound"])   # 第一个会话最后一条是客户发的
        self.assertFalse(rows[1]["last_inbound"])  # 第二个会话最后一条是自己发的

    def test_non_text_message_keeps_kind(self):
        conv = _conversation(
            "0:1:999:111",
            [(SELF_UID, "sec-self"), (PEER_A, "sec-a")],
            [_message(3001, PEER_A, 1_700_000_000_000, '{"awemeType":0,"aweme_id":"73"}')],
        )
        row = P.parse_init_conversations(_response(conv), self_uid=SELF_UID)[0]
        self.assertEqual(row["last_text"], "")
        self.assertEqual(row["last_kind"], "video")


class FetchClassificationTests(unittest.TestCase):
    def _fetch_with(self, content: bytes):
        class _Response:
            status_code = 200
            content = b""

        response = _Response()
        response.content = content
        with patch("dyops.message_center_poll.requests.Session") as factory:
            factory.return_value.post.return_value = response
            return poll.fetch_conversations([("sessionid", "x")])

    def test_ok_returns_raw(self):
        raw = self._fetch_with(_response())
        self.assertTrue(P.envelope_ok(raw))

    def test_rate_limited_is_not_session_invalid(self):
        raw = P.varint_field(3, 409) + P.string_field(4, "too many requests")
        with self.assertRaises(poll.RateLimited):
            self._fetch_with(raw)

    def test_expired_token_is_session_invalid(self):
        raw = P.varint_field(3, 401) + P.string_field(4, "登录失效，token不存在或已过期")
        with self.assertRaises(poll.SessionInvalid):
            self._fetch_with(raw)

    def test_empty_cookie_is_session_invalid(self):
        with self.assertRaises(poll.SessionInvalid):
            poll.fetch_conversations([])

    def test_socks5_proxy_is_skipped_instead_of_direct(self):
        """socks5 本机没装 PySocks，转不成 proxies；此时必须报错，不能静默直连。"""
        with self.assertRaises(poll.PollError) as ctx:
            poll.fetch_conversations([("sessionid", "x")], proxy="socks5://127.0.0.1:1080")
        self.assertIn("代理", str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, poll.RateLimited)


class PollThreadTests(unittest.TestCase):
    def _account(self):
        return {"id": "a1", "uid": "999", "storage_state": {}, "proxy": ""}

    def test_reports_rows_for_each_account(self):
        seen = []
        thread = poll.MessagePollThread(
            lambda: [self._account()],
            lambda account_id, rows: seen.append((account_id, rows)),
            lambda account_id, message: seen.append((account_id, message)),
            interval_seconds=10,
        )
        with patch("dyops.message_center_poll.poll_account", return_value=[{"conversation_id": "c1"}]):
            thread.start()
            deadline = time.time() + 3
            while not seen and time.time() < deadline:
                time.sleep(0.05)
            thread.request_stop()
            thread.join(3)
        self.assertEqual(seen[0][0], "a1")
        self.assertEqual(seen[0][1][0]["conversation_id"], "c1")

    def test_rate_limit_reports_error_and_cools_down(self):
        errors = []
        thread = poll.MessagePollThread(
            lambda: [self._account()],
            lambda account_id, rows: None,
            lambda account_id, message: errors.append((account_id, message)),
            interval_seconds=10,
        )
        with patch("dyops.message_center_poll.poll_account", side_effect=poll.RateLimited("接口限流")):
            thread.start()
            deadline = time.time() + 3
            while not errors and time.time() < deadline:
                time.sleep(0.05)
            thread.request_stop()
            thread.join(3)
        self.assertEqual(errors[0][0], "a1")
        self.assertIn("限流", errors[0][1])
        self.assertGreater(thread._cooldown.get("a1", 0), time.monotonic())

    def test_gap_between_accounts_scales_with_count(self):
        """账号之间的间隔按「一轮摊在读取间隔里」算：1 个不间隔，多了自动收紧。"""
        thread = poll.MessagePollThread(lambda: [], lambda *a: None, lambda *a: None, interval_seconds=20)
        self.assertEqual(thread._gap_between_accounts(1), 0.0)
        self.assertEqual(thread._gap_between_accounts(4), 5.0)
        self.assertEqual(thread._gap_between_accounts(10), 2.0)
        self.assertEqual(thread._gap_between_accounts(40), 1.5)  # 下限 1.5 秒，过密反而伤账号

    def test_minimum_interval_follows_setting(self):
        """设置里能选 5 秒，线程就不能偷偷抬到 10 秒，否则用户以为设置没生效。"""
        thread = poll.MessagePollThread(lambda: [], lambda *a: None, lambda *a: None, interval_seconds=5)
        self.assertEqual(thread._interval, 5)

    def test_cooled_callback_fires_on_rate_limit(self):
        """进入冷却要通知界面：这几分钟接口不覆盖该账号，得由页面检测接回来。"""
        cooled = []
        errors = []
        thread = poll.MessagePollThread(
            lambda: [self._account()],
            lambda account_id, rows: None,
            lambda account_id, message: errors.append(message),
            interval_seconds=10,
            on_cooled=lambda account_id, seconds: cooled.append((account_id, seconds)),
        )
        with patch("dyops.message_center_poll.poll_account", side_effect=poll.RateLimited("接口限流")):
            thread.start()
            deadline = time.time() + 3
            while not cooled and time.time() < deadline:
                time.sleep(0.05)
            thread.request_stop()
            thread.join(3)
        self.assertEqual(cooled[0][0], "a1")
        self.assertGreaterEqual(cooled[0][1], 60)

    def test_empty_conversations_warn_once(self):
        """接口改版后会一直返回 0 会话；不能静静当作「没有消息」，要提示一次。"""
        errors = []
        thread = poll.MessagePollThread(
            lambda: [self._account()],
            lambda account_id, rows: None,
            lambda account_id, message: errors.append(message),
            interval_seconds=10,
        )
        thread._check_empty("a1", [])
        thread._check_empty("a1", [])
        self.assertEqual(errors, [])
        thread._check_empty("a1", [])
        thread._check_empty("a1", [])
        self.assertEqual(len(errors), 1)      # 只提示一次，不刷屏
        self.assertIn("0 个会话", errors[0])
        thread._check_empty("a1", [{"conversation_id": "c1"}])   # 恢复后重新计数
        self.assertEqual(thread._empty_streak.get("a1"), None)


if __name__ == "__main__":
    unittest.main()
