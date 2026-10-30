"""自写 IM 协议报文编解码的单元测试（不联网）。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import im_protocol as proto


class VarintTests(unittest.TestCase):
    def test_small_and_large(self):
        self.assertEqual(proto.varint(0), b"\x00")
        self.assertEqual(proto.varint(127), b"\x7f")
        self.assertEqual(proto.varint(128), b"\x80\x01")
        self.assertEqual(proto.varint(300), b"\xac\x02")
        value = 727214682551504
        decoded, pos = proto.read_varint(proto.varint(value), 0)
        self.assertEqual(decoded, value)
        self.assertEqual(pos, len(proto.varint(value)))

    def test_negative_rejected(self):
        with self.assertRaises(ValueError):
            proto.varint(-1)


class RequestShellTests(unittest.TestCase):
    def test_shell_carries_method_and_kvs(self):
        inner = proto.bytes_field(proto.METHOD_SEND_MESSAGE, proto.string_field(1, "c1"))
        body = proto.request_shell(inner, kvs=[("app_name", "douyin_pc")], seq=100, seq2=12345)
        fields = proto.parse_fields(body)
        self.assertEqual(fields[1][0], 100)
        self.assertEqual(fields[2][0], 12345)
        self.assertEqual(fields[3][0].decode(), proto.SDK_VERSION)
        self.assertEqual(fields[5][0], 3)
        self.assertEqual(fields[11][0].decode(), proto.APP_NAME)
        self.assertEqual(fields[14][0].decode(), proto.INBOX_TYPE)
        self.assertEqual(fields[18][0], 1)
        self.assertEqual(fields[21][0].decode(), proto.APP_TAG)
        self.assertEqual(fields[22][0].decode(), proto.WEB_SDK)
        # 内层带方法号
        inner_fields = proto.parse_fields(fields[8][0])
        self.assertIn(proto.METHOD_SEND_MESSAGE, inner_fields)
        # KV 是 {1:key,2:value}
        kv = proto.parse_fields(fields[15][0])
        self.assertEqual(kv[1][0].decode(), "app_name")
        self.assertEqual(kv[2][0].decode(), "douyin_pc")

    def test_create_body_has_both_uids(self):
        body = proto.create_conversation_body(111, 222, seq=proto.METHOD_CREATE_CONVERSATION)
        inner = proto.parse_fields(proto.parse_fields(body)[8][0])
        payload = proto.parse_fields(inner[proto.METHOD_CREATE_CONVERSATION][0])
        self.assertEqual(payload[1][0], 1)
        self.assertEqual([value for value in payload[2]], [111, 222])

    def test_send_body_fields(self):
        body = proto.send_text_body("0:1:111:222", "你好", user_agent="UA/1.0")
        inner = proto.parse_fields(proto.parse_fields(body)[8][0])
        payload = proto.parse_fields(inner[proto.METHOD_SEND_MESSAGE][0])
        self.assertEqual(payload[1][0].decode(), "0:1:111:222")
        self.assertEqual(payload[2][0], 1)
        text_json = json.loads(payload[4][0].decode())
        self.assertEqual(text_json["text"], "你好")
        self.assertEqual(text_json["aweType"], 700)
        self.assertEqual(payload[6][0], 7)
        self.assertTrue(payload[8][0].decode())  # client_message_id
        kv_keys = [proto.parse_fields(item)[1][0].decode() for item in payload[5]]
        self.assertEqual(kv_keys, ["s:mentioned_users", "s:client_message_id", "s:stime"])


class ResponseParseTests(unittest.TestCase):
    @staticmethod
    def _wrap(method: int, payload: bytes, status_text: str = "OK") -> bytes:
        return (
            proto.bytes_field(6, proto.bytes_field(method, payload))
            + proto.string_field(3, 0)
            + proto.string_field(4, status_text)
        )

    def test_parse_send_success(self):
        payload = proto.string_field(1, "msg-1") + proto.varint_field(3, 0)
        raw = self._wrap(proto.METHOD_SEND_MESSAGE, payload)
        result = proto.parse_send(raw)
        self.assertEqual(result["code"], 0)
        self.assertEqual(result["status_text"], "OK")
        self.assertEqual(result["message_id"], "msg-1")
        self.assertTrue(proto.looks_ok(raw))

    def test_parse_send_business_error(self):
        detail = json.dumps({"status_code": 7905, "msg_content": {"tips": "你已不在群聊内"}}, ensure_ascii=False)
        payload = proto.varint_field(3, 7905) + proto.string_field(6, detail)
        raw = self._wrap(proto.METHOD_SEND_MESSAGE, payload)
        result = proto.parse_send(raw)
        self.assertEqual(result["code"], 7905)
        self.assertIn("群聊", result["detail"])
        self.assertFalse(proto.looks_ok(raw))

    def test_parse_conversation(self):
        conv = (
            proto.string_field(1, "0:1:111:222")
            + proto.varint_field(2, 987654321)
            + proto.varint_field(3, 1)
            + proto.string_field(4, "ticket-abc")
        )
        raw = self._wrap(proto.METHOD_CREATE_CONVERSATION, proto.bytes_field(1, conv))
        result = proto.parse_conversation(raw)
        self.assertEqual(result["conversation_id"], "0:1:111:222")
        self.assertEqual(result["conversation_short_id"], 987654321)
        self.assertEqual(result["conversation_type"], 1)
        self.assertEqual(result["conversation_ticket"], "ticket-abc")

    def test_conversation_id_split(self):
        self.assertEqual(proto.conversation_sort_key("0:1:111:222"), ("111", "222"))
        self.assertEqual(proto.conversation_sort_key("bad"), ("", ""))

    def test_looks_like_nickname_filters_protocol_noise(self):
        # 协议常量/浏览器信息不能被当成昵称（否则会追加成幽灵会话行）
        self.assertFalse(proto._looks_like_nickname("Mozilla"))
        self.assertFalse(proto._looks_like_nickname("Win32"))
        self.assertFalse(proto._looks_like_nickname("6383"))
        self.assertFalse(proto._looks_like_nickname("true"))
        self.assertFalse(proto._looks_like_nickname("douyin_pc"))
        self.assertFalse(proto._looks_like_nickname("123456"))
        self.assertFalse(proto._looks_like_nickname(":111:222"))
        self.assertFalse(proto._looks_like_nickname("0:1:111:222"))
        self.assertTrue(proto._looks_like_nickname("云旅国际机票"))
        self.assertTrue(proto._looks_like_nickname("张三"))


if __name__ == "__main__":
    unittest.main()
