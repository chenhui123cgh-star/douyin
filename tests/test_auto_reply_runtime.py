"""自动回复调度器的行为测试（不联网、不开浏览器）。

用假的浏览器传输层喂「会话列表 / 最后一条消息」，验证参考实现那套判定规则：
基线不回、没有未读不回、关键词过滤、跳过自己话术、单会话上限、卡片作为第二条文本。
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

from dyops.auto_reply_runtime import AutoReplyRunner, template_lines
from dyops.database import Database
from dyops.models import AccountProfile
from dyops.private_message_runtime import MessageCancelled


class NoWaitPause:
    """把等待变成空操作，测试里不要真的 sleep。"""

    def __init__(self) -> None:
        self.paused = threading.Event()

    def checkpoint(self, stop_event, pump=None):
        if stop_event.is_set():
            raise AssertionError("任务被意外停止")

    def wait(self, seconds, stop_event):
        return None


class FakeCredentials:
    def encrypt_json(self, payload):
        return b""

    def decrypt_json(self, payload):
        return {"cookies": [], "origins": []}


class FakeTransport:
    def __init__(self, conversations, last_peer="在吗？", last_is_self=False) -> None:
        self.conversations = conversations
        self.last_peer = last_peer
        self.last_is_self = last_is_self
        self.sent = []
        self.opened = []
        self.scans = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def scan_conversations(self, account, storage, limit, stop, pause, progress):
        self.scans += 1
        return {"ok": True, "items": [dict(item) for item in self.conversations]}

    def open_conversation(self, account_id, name, stop, pause):
        self.opened.append(name)
        return {"ok": True, "conversation_id": "conv-" + name}

    def read_last_messages(self, account_id, stop, pause):
        messages = [{"text": self.last_peer, "isSelf": self.last_is_self}]
        return {"ok": True, "messages": messages, "last_peer": "" if self.last_is_self else self.last_peer}

    def send_text(self, account_id, text, stop, pause, progress):
        from dyops.private_message_runtime import SendOutcome

        self.sent.append(text)
        return SendOutcome("sent", message_id="m1")


def conversation(name, snippet, unread=1):
    from dyops.auto_reply_browser import conversation_fingerprint

    return {
        "name": name,
        "snippet": snippet,
        "unread": unread,
        "conversation_id": "conv-" + name,
        "fingerprint": conversation_fingerprint(name, snippet),
    }


class AutoReplyRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "auto_reply.db")
        self.database.initialize()
        self.account_id = self.database.create_account(
            "测试账号", b"state", AccountProfile(nickname="测试账号"),
        )
        self.stop = threading.Event()
        self.logs = []

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _job(self, config=None, lines=None):
        base = self.database.get_auto_reply_config(self.account_id)
        base.update(config or {})
        return {
            "account_id": self.account_id,
            "account_name": "测试账号",
            "config": base,
            "template_lines": lines if lines is not None else ["你好，在的", "价格 199"],
        }

    def _run(self, transport, job):
        runner = AutoReplyRunner(
            self.database, FakeCredentials(), transport, pause=NoWaitPause(), rng=random.Random(7),
        )
        return runner._run_account(job, self.stop, self.logs.append)

    def test_first_scan_builds_baseline_without_replying(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        stats = self._run(transport, self._job())
        self.assertEqual(transport.sent, [])
        self.assertEqual(stats["skipped"], 1)
        states = self.database.list_auto_reply_conversations(self.account_id)
        self.assertIn("张三", states)
        self.assertEqual(states["张三"]["baseline_done"], 1)
        self.assertTrue(any("首次扫描" in line for line in self.logs))

    def test_replies_when_unread_after_baseline(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())          # 基线
        transport.conversations = [conversation("张三", "在吗，想了解一下")]
        stats = self._run(transport, self._job())  # 有新未读 → 回复
        self.assertEqual(stats["replied"], 1)
        self.assertEqual(len(transport.sent), 1)
        self.assertIn(transport.sent[0], ["你好，在的", "价格 199"])
        records = self.database.list_auto_reply_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["state"], "sent")

    def test_message_ticket_denial_prevents_auto_reply_send(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        account = self.database.get_account(self.account_id)
        job = self._job()
        runner = AutoReplyRunner(
            self.database, FakeCredentials(), transport,
            pause=NoWaitPause(), ticket_check=lambda: "消息发送授权已关闭",
        )

        with self.assertRaisesRegex(MessageCancelled, "消息发送授权已关闭"):
            runner._reply_one(
                account, "测试账号", job["config"], job["template_lines"],
                conversation("张三", "你好，多少钱？"), self.stop, self.logs.append,
            )

        self.assertEqual(transport.sent, [])

    def test_ticket_expiry_before_card_preserves_sent_reply_record(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        account = self.database.get_account(self.account_id)
        job = self._job({
            "send_card": 1,
            "card_title": "产品介绍",
            "card_url": "https://example.invalid/offer",
        })
        checks = iter((None, None, "消息发送授权票据已过期"))
        runner = AutoReplyRunner(
            self.database, FakeCredentials(), transport,
            pause=NoWaitPause(), ticket_check=lambda: next(checks),
        )

        with self.assertRaisesRegex(MessageCancelled, "票据已过期"):
            runner._reply_one(
                account, "测试账号", job["config"], job["template_lines"],
                conversation("张三", "你好，多少钱？"), self.stop, self.logs.append,
            )

        self.assertEqual(len(transport.sent), 1)
        record = self.database.list_auto_reply_records()[0]
        self.assertEqual(record["state"], "sent")
        self.assertIn("未发送引导文案", record["error"])

    def test_does_not_reply_twice_to_own_reply(self):
        """自己刚发出去的话把摘要改了，不能再当成新消息回一次（真机踩到过）。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "你好，多少钱？")], last_peer="你好，多少钱？")
        self._run(transport, self._job(lines=lines))                  # 基线
        transport.conversations = [conversation("张三", "你好，多少钱？")]
        # 基线已把这批历史未读标记成「处理过」，第二轮不再回复
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 0)
        transport.conversations = [conversation("张三", "能便宜点吗")]
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 1)
        first = transport.sent[-1]
        # 第三轮：未读角标归零，但摘要变成了刚发出去的话
        transport.conversations = [conversation("张三", first, unread=0)]
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 0)
        self.assertEqual(len(transport.sent), 1)
        records = self.database.list_auto_reply_records()
        self.assertEqual(records[0]["peer_name"], "张三")

    def test_zero_unread_without_change_is_skipped(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())
        transport.conversations = [conversation("张三", "你好，多少钱？", unread=0)]
        stats = self._run(transport, self._job())
        self.assertEqual(transport.sent, [])
        self.assertEqual(stats["replied"], 0)

    def test_keyword_mismatch_skips(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())
        transport.conversations = [conversation("张三", "今天天气不错")]
        stats = self._run(transport, self._job({"keywords": "价格\n代理"}))
        self.assertEqual(transport.sent, [])
        self.assertEqual(stats["replied"], 0)

    def test_keyword_hit_replies(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())
        transport.conversations = [conversation("张三", "价格怎么算")]
        stats = self._run(transport, self._job({"keywords": "价格"}))
        self.assertEqual(stats["replied"], 1)

    def test_own_template_snippet_is_skipped(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())
        transport.conversations = [conversation("张三", "你好，在的")]
        stats = self._run(transport, self._job())
        self.assertEqual(transport.sent, [])
        self.assertEqual(stats["replied"], 0)
        self.assertTrue(any("防循环" in line or "自己话术" in line for line in self.logs))

    def test_conversation_cap_limits_replies(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job({"max_replies_per_conversation": 1}))
        transport.conversations = [conversation("张三", "想了解一下")]
        self.assertEqual(self._run(transport, self._job({"max_replies_per_conversation": 1}))["replied"], 1)
        transport.conversations = [conversation("张三", "再说说细节")]
        stats = self._run(transport, self._job({"max_replies_per_conversation": 1}))
        self.assertEqual(stats["replied"], 0)
        self.assertEqual(len(transport.sent), 1)

    def test_system_conversation_is_ignored(self):
        transport = FakeTransport([conversation("系统通知", "你的账号有风险")])
        stats = self._run(transport, self._job())
        self.assertEqual(transport.sent, [])
        self.assertEqual(stats["skipped"], 1)

    def test_card_sends_second_text_message(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())
        transport.conversations = [conversation("张三", "想了解一下")]
        stats = self._run(transport, self._job({
            "send_card": 1, "card_title": "挖客云资料", "card_url": "https://example.com/x",
            "card_delay_seconds": 0.2,
        }))
        self.assertEqual(stats["replied"], 1)
        self.assertEqual(len(transport.sent), 2)
        self.assertEqual(transport.sent[1], "挖客云资料 https://example.com/x")
        records = self.database.list_auto_reply_records()
        self.assertEqual(records[0]["card_text"], "挖客云资料 https://example.com/x")

    def test_skips_when_last_message_is_ours(self):
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job())
        transport.conversations = [conversation("张三", "在的，我发过")]
        transport.last_is_self = True
        stats = self._run(transport, self._job())
        self.assertEqual(transport.sent, [])
        self.assertEqual(stats["skipped"], 1)

    def test_template_lines_ignore_blank_rows(self):
        self.assertEqual(template_lines("你好\n\n在的\n   "), ["你好", "在的"])

    def test_stale_unread_does_not_trigger_second_reply(self):
        """回完之后列表里的未读角标还亮着，不能每轮再回一遍（真机 34 秒内连回两次）。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job(lines=lines))                     # 基线
        transport.conversations = [conversation("张三", "你好，多少钱？")]
        # 基线已标记历史未读，同摘要不再回复
        self.assertEqual(self._run(transport, self._job(lines=lines))["replied"], 0)
        for _ in range(3):                                               # 角标一直不消失
            stats = self._run(transport, self._job(lines=lines))
            self.assertEqual(stats["replied"], 0)
        self.assertEqual(len(transport.sent), 0)

    def test_replies_again_after_peer_sends_something_new(self):
        """同一个会话，对方真发了新内容时仍然要回。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job(lines=lines))
        transport.conversations = [conversation("张三", "你好，多少钱？")]
        # 历史未读不回复
        self.assertEqual(self._run(transport, self._job(lines=lines))["replied"], 0)
        transport.conversations = [conversation("张三", "那能便宜点吗")]
        self.assertEqual(self._run(transport, self._job(lines=lines))["replied"], 1)
        self.assertEqual(len(transport.sent), 1)

    def test_card_text_is_not_treated_as_new_message(self):
        """引导文案是自己发的第二条消息，摘要变成它时不能再回一次。"""
        lines = ["你好，在的"]
        config = {"send_card": 1, "card_title": "挖客云资料", "card_url": "追加", "card_delay_seconds": 0.0}
        transport = FakeTransport([conversation("张三", "你好，多少钱？")])
        self._run(transport, self._job(config, lines=lines))
        transport.conversations = [conversation("张三", "你好，多少钱？")]
        # 历史未读不回复
        self.assertEqual(self._run(transport, self._job(config, lines=lines))["replied"], 0)
        transport.conversations = [conversation("张三", "想了解一下")]
        self.assertEqual(self._run(transport, self._job(config, lines=lines))["replied"], 1)
        self.assertEqual(transport.sent[-1], "挖客云资料 追加")
        # 列表摘要变成刚发出去的引导文案，未读角标还在
        transport.conversations = [conversation("张三", "挖客云资料 追加", unread=1)]
        stats = self._run(transport, self._job(config, lines=lines))
        self.assertEqual(stats["replied"], 0)
        self.assertEqual(len(transport.sent), 2)


    def test_empty_snippet_still_replies_when_peer_spoke_last(self):
        """列表摘要读不到时不能直接当没消息：要进会话看最后一条是谁发的。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "这个能便宜点吗", unread=0)])
        self._run(transport, self._job(lines=lines))                     # 基线
        transport.conversations = [conversation("张三", "", unread=0)]    # 摘要读不到
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 1)                            # 对方最后说话 → 要回
        self.assertEqual(len(transport.opened), 1)
        self.assertEqual(len(transport.sent), 1)
        # 同一状态再来一轮：已经回过这条摘要，不能再回
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 0)
        self.assertEqual(len(transport.sent), 1)

    def test_empty_snippet_with_own_last_message_does_not_reply(self):
        """摘要读不到 + 会话里最后一条是自己发的 → 不回，也不每轮重复打开。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "在吗", unread=0)])
        self._run(transport, self._job(lines=lines))                     # 基线
        transport.conversations = [conversation("张三", "", unread=1)]
        transport.last_peer = "你好，在的"
        transport.last_is_self = True
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 0)
        self.assertEqual(transport.sent, [])
        opened = len(transport.opened)
        self._run(transport, self._job(lines=lines))
        self.assertEqual(len(transport.opened), opened)                   # 第二轮不再打开

    def test_same_text_again_with_higher_unread_replies(self):
        """对方把同一句话又发一遍时，未读数涨了说明确实是新消息，不能漏回。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "多少钱", unread=0)])
        self._run(transport, self._job(lines=lines))                     # 基线
        transport.conversations = [conversation("张三", "多少钱", unread=1)]
        self.assertEqual(self._run(transport, self._job(lines=lines))["replied"], 1)
        transport.conversations = [conversation("张三", "多少钱", unread=2)]
        self.assertEqual(self._run(transport, self._job(lines=lines))["replied"], 1)
        transport.conversations = [conversation("张三", "多少钱", unread=2)]
        self.assertEqual(self._run(transport, self._job(lines=lines))["replied"], 0)
        self.assertEqual(len(transport.sent), 2)
        self.assertTrue(any("按新消息处理" in line for line in self.logs))

    def test_self_sent_message_is_not_reopened_every_round(self):
        """最后一条是自己手打的话（不在话术里）时，跳过也要记指纹，别每轮开一次会话。"""
        lines = ["你好，在的", "价格 199"]
        transport = FakeTransport([conversation("张三", "在吗", unread=0)])
        self._run(transport, self._job(lines=lines))                     # 基线
        transport.conversations = [conversation("张三", "晚点联系你", unread=1)]
        transport.last_peer = "晚点联系你"
        transport.last_is_self = True
        stats = self._run(transport, self._job(lines=lines))
        self.assertEqual(stats["replied"], 0)
        opened = len(transport.opened)
        self._run(transport, self._job(lines=lines))
        self.assertEqual(len(transport.opened), opened)                   # 第二轮不再打开
        self.assertEqual(len(transport.sent), 0)


if __name__ == "__main__":
    unittest.main()
