"""直播截流：弹幕解析 / 规则 / 挑号 / 存储 / 页面接线。

这些用例不连网、不开浏览器：帧是本地构造的 protobuf，规则与存储走临时库，
页面只做离屏构造与信号断言。
"""
from __future__ import annotations

import gzip
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtCore import Qt

from dyops import ai_keywords, live_accounts, live_barrage, live_engine, live_rules, live_store
from dyops.database import Database
from dyops.models import AccountRecord, SessionStatus

SEC_UID = "MS4wLjABAAAAabcdefghijklmnopqrstuvwxyz0123456789"
NICKNAME = "老王二手车"
TEXT = "这车怎么卖，多少钱能拿下"


def pb_varint(value: int) -> bytes:
    out = b""
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out += bytes([byte | 0x80])
        else:
            out += bytes([byte])
            return out


def pb_len(field: int, payload: bytes) -> bytes:
    """protobuf length-delimited 字段编码，用来造测试帧（字段号可能 >15，tag 要走 varint）。"""
    return pb_varint((field << 3) | 2) + pb_varint(len(payload)) + payload


def make_account(account_id: str, nickname: str, status: str = SessionStatus.VALID.value, enabled: bool = True):
    return AccountRecord(
        id=account_id, display_name=nickname, nickname=nickname, uid="", sec_uid="",
        account_type="personal", encrypted_storage_state=b"", session_status=status,
        note="", created_at="", updated_at="", last_checked_at=None, enabled=enabled, proxy="",
    )


class BarrageParsingTests(unittest.TestCase):
    """弹幕帧解析：文本 frame / gzip 内嵌 frame / 各消息类型归一。"""

    def test_chat_frame(self) -> None:
        frame = (
            pb_len(1, b"WebcastChatMessage")
            + pb_len(2, SEC_UID.encode())
            + pb_len(3, NICKNAME.encode())
            + pb_len(4, TEXT.encode())
        )
        events = live_barrage.parse_ws_frame(frame)
        chat = next((item for item in events if item["type"] == "chat"), None)
        self.assertIsNotNone(chat, events)
        self.assertEqual(chat["nickname"], NICKNAME)
        self.assertEqual(chat["content"], TEXT)
        self.assertEqual(chat["secUid"], SEC_UID)
        self.assertTrue(chat["userUrl"].endswith(SEC_UID))

    def test_gzip_inner_frame(self) -> None:
        inner = (
            pb_len(1, b"WebcastChatMessage")
            + pb_len(2, SEC_UID.encode())
            + pb_len(3, NICKNAME.encode())
            + pb_len(4, TEXT.encode())
        )
        events = live_barrage.parse_ws_frame(pb_len(5, gzip.compress(inner)))
        self.assertTrue(any(item["type"] == "chat" for item in events), events)

    def test_enter_message(self) -> None:
        frame = (
            pb_len(1, b"WebcastMemberMessage")
            + pb_len(2, SEC_UID.encode())
            + pb_len(3, NICKNAME.encode())
        )
        events = live_barrage.parse_ws_frame(frame)
        self.assertTrue(any(item["type"] == "enter" for item in events), events)

    def test_gift_message_normalized(self) -> None:
        frame = (
            pb_len(1, b"WebcastGiftMessage")
            + pb_len(2, SEC_UID.encode())
            + pb_len(3, NICKNAME.encode())
            + pb_len(4, "送你小心心".encode())
        )
        events = live_barrage.parse_ws_frame(frame)
        gift = next((item for item in events if item["type"] == "gift"), None)
        self.assertIsNotNone(gift, events)
        self.assertIn("小心心", gift["content"])

    def test_text_cleaning(self) -> None:
        self.assertEqual(live_barrage.clean_barrage_text("这车多少钱J"), "这车多少钱")
        self.assertEqual(live_barrage.clean_barrage_text("user}你好"), "你好")

    def test_live_state_detection(self) -> None:
        self.assertTrue(live_barrage.is_live_ended("直播已结束", "", {}))
        self.assertFalse(live_barrage.is_live_ended("在线观众 123", "", {}))

    def test_room_url_helpers(self) -> None:
        self.assertEqual(
            live_barrage.normalize_room_url("758179738831"),
            "https://live.douyin.com/758179738831",
        )
        self.assertEqual(
            live_barrage.parse_web_rid("https://live.douyin.com/758179738831"), "758179738831"
        )


def pb_num(field: int, value: int) -> bytes:
    return pb_varint((field << 3) | 0) + pb_varint(value)


def build_push_frame(method: str, body: bytes) -> bytes:
    """按真帧结构拼：PushFrame(f8=gzip(Response(f1=Message(f1 method, f2 body))))。"""
    message = pb_len(1, method.encode()) + pb_len(2, body)
    response = pb_len(1, message)
    return pb_len(8, gzip.compress(response))


class StructuredParseTests(unittest.TestCase):
    """字段号解析：User.f3 昵称 / f73 secUid / ChatMessage.f3 正文。"""

    def _user(self, nickname: str, sec_uid: str, uid: int = 111111) -> bytes:
        return pb_num(1, uid) + pb_len(3, nickname.encode()) + pb_len(73, sec_uid.encode())

    def test_chat_uses_field_numbers(self) -> None:
        body = pb_len(2, self._user("老王二手车", SEC_UID)) + pb_len(3, "这车多少钱".encode())
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastChatMessage", body))
        chat = next((item for item in events if item["type"] == "chat"), None)
        self.assertIsNotNone(chat, events)
        self.assertEqual(chat["nickname"], "老王二手车")
        self.assertEqual(chat["content"], "这车多少钱")
        self.assertEqual(chat["secUid"], SEC_UID)

    def test_member_becomes_enter(self) -> None:
        body = pb_len(2, self._user("小明", SEC_UID))
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastMemberMessage", body))
        enter = next((item for item in events if item["type"] == "enter"), None)
        self.assertIsNotNone(enter, events)
        self.assertEqual(enter["nickname"], "小明")
        self.assertIn("来了", enter["content"])

    def test_like_and_social(self) -> None:
        for method, kind, expected in (
            ("WebcastLikeMessage", "like", "为主播点赞"),
            ("WebcastSocialMessage", "follow", "关注了主播"),
        ):
            body = pb_len(2, self._user("小红", SEC_UID))
            events = live_barrage.parse_ws_frame(build_push_frame(method, body))
            hit = next((item for item in events if item["type"] == kind), None)
            self.assertIsNotNone(hit, (method, events))
            self.assertEqual(hit["content"], expected)

    def test_gift_name_from_nested_field(self) -> None:
        gift = pb_len(2, "小心心".encode())
        body = pb_len(2, self._user("土豪", SEC_UID)) + pb_len(7, gift)
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastGiftMessage", body))
        gift_event = next((item for item in events if item["type"] == "gift"), None)
        self.assertIsNotNone(gift_event, events)
        self.assertIn("小心心", gift_event["content"])

    def test_emoji_only_chat_dropped(self) -> None:
        """纯表情弹幕不算线索：整条丢掉，带文字的照收。"""
        self.assertTrue(live_barrage.is_noise_chat("[赞][赞][赞][赞]"))
        self.assertTrue(live_barrage.is_noise_chat("👍👍👍"))
        self.assertTrue(live_barrage.is_noise_chat("！？。"))
        self.assertTrue(live_barrage.is_noise_chat("赞][赞]"))
        self.assertFalse(live_barrage.is_noise_chat("这车多少钱[赞]"))
        body = pb_len(2, self._user("路人", SEC_UID)) + pb_len(3, "[赞][赞]".encode())
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastChatMessage", body))
        self.assertEqual([item for item in events if item["type"] == "chat"], [])

    def test_user_ids_from_real_fields(self) -> None:
        """f1=UID、f2/f38=抖音号、f73=secUid；占位 111111 要清掉。"""
        user = (
            pb_num(1, 78801041416)
            + pb_num(2, 581611358)
            + pb_len(3, "我只想做我自己".encode())
            + pb_len(38, b"581611358")
            + pb_len(73, SEC_UID.encode())
        )
        body = pb_len(2, user) + pb_len(3, "多少钱".encode())
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastChatMessage", body))
        chat = next((item for item in events if item["type"] == "chat"), None)
        self.assertIsNotNone(chat, events)
        self.assertEqual(chat["uid"], "78801041416")
        self.assertEqual(chat["displayId"], "581611358")
        self.assertEqual(chat["secUid"], SEC_UID)

    def test_placeholder_ids_cleared(self) -> None:
        user = pb_num(1, 111111) + pb_len(3, "匿名".encode()) + pb_len(1028, b"111111")
        body = pb_len(2, user) + pb_len(3, "多少钱".encode())
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastChatMessage", body))
        chat = next((item for item in events if item["type"] == "chat"), None)
        self.assertIsNotNone(chat, events)
        self.assertEqual(chat["uid"], "")
        self.assertEqual(chat["displayId"], "")

    def test_masked_nickname_kept(self) -> None:
        """抖音对部分用户昵称打码成 D***，不能当脏串丢掉。"""
        body = pb_len(2, self._user("D***", SEC_UID)) + pb_len(3, "这车多少钱".encode())
        events = live_barrage.parse_ws_frame(build_push_frame("WebcastChatMessage", body))
        chat = next((item for item in events if item["type"] == "chat"), None)
        self.assertIsNotNone(chat, events)
        self.assertEqual(chat["nickname"], "D***")
        self.assertEqual(chat["secUid"], SEC_UID)

    def test_heuristic_still_works_as_fallback(self) -> None:
        """非标准帧（没有 PushFrame 包装）仍能靠启发式解析。"""
        frame = (
            pb_len(1, b"WebcastChatMessage")
            + pb_len(2, SEC_UID.encode())
            + pb_len(3, NICKNAME.encode())
            + pb_len(4, TEXT.encode())
        )
        events = live_barrage.parse_ws_frame(frame)
        self.assertTrue(any(item["type"] == "chat" for item in events), events)


class RuleTests(unittest.TestCase):
    """获客设置：过滤顺序与类型开关。"""

    def setUp(self) -> None:
        self.rules = live_rules.normalize({
            "kwA": "怎么买|多少钱", "kwB": "", "excludeKw": "刷单", "blacklist": "同行",
            "minLen": 4,
            "types": {"chat": True, "enter": False, "gift": True, "follow": False, "honor": False, "like": False},
        })
        self.base = {"type": "chat", "nickname": NICKNAME, "content": TEXT, "secUid": SEC_UID}

    def test_match_by_keyword(self) -> None:
        self.assertTrue(live_rules.match(self.base, self.rules))

    def test_blacklist_first(self) -> None:
        self.assertFalse(live_rules.match(dict(self.base, nickname="同行小王"), self.rules))

    def test_exclude_word(self) -> None:
        self.assertFalse(live_rules.match(dict(self.base, content="多少钱刷单"), self.rules))

    def test_min_length(self) -> None:
        self.assertFalse(live_rules.match(dict(self.base, content="多少钱"), self.rules))

    def test_keyword_group_missing(self) -> None:
        self.assertFalse(live_rules.match(dict(self.base, content="这车真不错呢"), self.rules))

    def test_type_switch_blocks_enter(self) -> None:
        event = {"type": "enter", "nickname": "小王", "content": "小王 来了", "secUid": SEC_UID}
        self.assertFalse(live_rules.match(event, self.rules))

    def test_non_chat_ignores_keywords(self) -> None:
        rules = live_rules.normalize({
            "kwA": "买",
            "types": {"chat": True, "enter": True, "gift": False, "follow": False, "honor": False, "like": False},
        })
        event = {"type": "enter", "nickname": "小王", "content": "小王 来了", "secUid": SEC_UID}
        self.assertTrue(live_rules.match(event, rules))

    def test_unknown_nickname_dropped(self) -> None:
        self.assertFalse(live_rules.match(dict(self.base, nickname="未知"), self.rules))

    def test_require_profile(self) -> None:
        rules = live_rules.normalize({"types": {"chat": True}, "requireProfile": True})
        self.assertTrue(live_rules.keep_for_push(self.base, rules))
        self.assertFalse(live_rules.keep_for_push(dict(self.base, secUid=""), rules))


class RoomParsingTests(unittest.TestCase):
    """直播间接口数据的字段映射。"""

    def test_room_from_item(self) -> None:
        item = {
            "lives": {
                "room_id": "7381234567890123456",
                "title": "二手车直播专场",
                "author": {
                    "web_rid": "758179738831", "sec_uid": SEC_UID,
                    "nickname": "老王", "avatar_thumb": {"url_list": ["https://a"]},
                },
                "rawdata": json.dumps({
                    "title": "二手车直播专场",
                    "stats": {"total_user": 1250},
                    "cover": {"url_list": ["https://c"]},
                }),
            }
        }
        room = live_engine.room_from_item(item, "二手车")
        self.assertIsNotNone(room)
        self.assertEqual(room["room_id"], "758179738831")
        self.assertEqual(room["douyin_room_id"], "7381234567890123456")
        self.assertEqual(room["total_user"], 1250)
        self.assertEqual(room["user_count"], 0)
        self.assertEqual(room["anchor_name"], "老王")
        self.assertEqual(room["cover"], "https://c")
        self.assertEqual(room["keyword"], "二手车")


class ProxyFollowTests(unittest.TestCase):
    """IP 必须跟随账号：开上下文时用该账号自己的代理。"""

    def test_context_uses_account_proxy(self) -> None:
        calls = []

        class FakeContext:
            pages = []

            def new_page(self):
                return None

            def close(self):
                pass

        class FakeBrowser:
            def proxy_for(self, account_id=""):
                calls.append(("proxy_for", account_id))
                return "1.2.3.4:8080"

            def browser_executable(self):
                return "chrome.exe"

            def _new_persistent_context(self, playwright, executable, storage_state,
                                        account_id, proxy="", extra_args=None):
                calls.append(("launch", account_id, proxy, storage_state))
                return FakeContext(), False

        account = make_account("a9", "小明")
        engine = live_engine.LiveEngine(FakeBrowser())
        engine._context(None, account, storage_state={"cookies": [{"name": "sid"}]})
        self.assertIn(("proxy_for", "a9"), calls)
        launch = next(item for item in calls if item[0] == "launch")
        self.assertEqual(launch[1], "a9")
        self.assertEqual(launch[2], "1.2.3.4:8080")
        self.assertEqual(launch[3], {"cookies": [{"name": "sid"}]})


class AiIntentTests(unittest.TestCase):
    """AI 判意向的回复解析：只认合法下标，越界/非数字丢掉。"""

    def test_parse_buy_and_noise(self) -> None:
        data = ai_keywords._intent_from_text('{"buy":[0,2,9],"noise":[1,-1,"x"]}', 3)
        self.assertEqual(data["buy"], [0, 2])
        self.assertEqual(data["noise"], [1])

    def test_parse_garbage(self) -> None:
        self.assertEqual(ai_keywords._intent_from_text("不知道", 3), {"buy": [], "noise": []})
        self.assertEqual(ai_keywords._intent_from_text("{}", 3), {"buy": [], "noise": []})

    def test_empty_input_short_circuits(self) -> None:
        self.assertEqual(
            ai_keywords.classify_lead_intent([], {"api_key": ""}), {"buy": [], "noise": []}
        )


class VerificationProbeTests(unittest.TestCase):
    """判断「验证是否通过」必须看接口，而不是页面有没有验证码字样。"""

    def _engine(self, text):
        class FakePage:
            def evaluate(self, script, params):
                return {"ok": True, "status": 200, "text": text}

        engine = live_engine.LiveEngine(browser_service=None, log=lambda _m: None)
        return engine, FakePage()

    def test_verify_check_still_blocked(self) -> None:
        engine, page = self._engine(json.dumps({
            "status_code": 0, "data": [],
            "search_nil_info": {"search_nil_type": "verify_check"},
        }))
        ok, state = engine._probe_search(page, "旅行社")
        self.assertFalse(ok)
        self.assertEqual(state, "verify")

    def test_real_data_means_passed(self) -> None:
        engine, page = self._engine(json.dumps({"status_code": 0, "data": [{"x": 1}]}))
        ok, state = engine._probe_search(page, "旅行社")
        self.assertTrue(ok)
        self.assertEqual(state, "ok")

    def test_html_page_not_passed(self) -> None:
        engine, page = self._engine("<html>验证</html>")
        ok, state = engine._probe_search(page, "旅行社")
        self.assertFalse(ok)
        self.assertEqual(state, "html")


class FakeUserGuardTests(unittest.TestCase):
    """假弹幕/私密风暴熔断：无 secUid 比例过高就停房间。"""

    def _engine(self):
        return live_engine.LiveEngine(browser_service=None, log=lambda _m: None)

    def test_stops_when_no_secuid_dominant(self) -> None:
        engine = self._engine()
        stopped = []
        session = {"room_id": "R1", "fake_window": []}
        events = [
            {"type": "chat", "nickname": "用户{}".format(i), "content": "广告{}".format(i),
             "secUid": ""}
            for i in range(20)
        ]
        engine._track_fake_users(session, events, lambda *args: stopped.append(args))
        self.assertTrue(session["ended"])
        self.assertIn("假用户", stopped[0][2])

    def test_keeps_room_when_secuid_present(self) -> None:
        engine = self._engine()
        stopped = []
        session = {"room_id": "R1", "fake_window": []}
        events = [
            {"type": "chat", "nickname": "用户{}".format(i), "content": "多少钱 {}".format(i),
             "secUid": "MS4wLjABAAAA{}".format(i)}
            for i in range(20)
        ]
        engine._track_fake_users(session, events, lambda *args: stopped.append(args))
        self.assertFalse(session.get("ended") or False)
        self.assertEqual(stopped, [])


class RegionResolveTests(unittest.TestCase):
    """地区取值：有城市用城市，没有就用 store_region 省份码兜底。"""

    def test_province_wins(self) -> None:
        self.assertEqual(
            live_engine.region_from_user({"province": "四川", "city": "成都"}), "四川"
        )

    def test_city_only_fallback(self) -> None:
        self.assertEqual(live_engine.region_from_user({"city": "成都"}), "成都")

    def test_fallback_to_store_region(self) -> None:
        self.assertEqual(live_engine.region_from_user({"store_region": "cn-sc"}), "四川")
        self.assertEqual(live_engine.region_from_user({"store_region": "cn-bj"}), "北京")
        self.assertEqual(live_engine.region_from_user({"store_region": "xx-unknown"}), "")


class ProfileEnrichTests(unittest.TestCase):
    """资料补全：性别映射 + 按 secUid 回填。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "live.db")
        self.database.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_gender_labels(self) -> None:
        self.assertEqual(live_engine.GENDER_LABELS.get(1), "男")
        self.assertEqual(live_engine.GENDER_LABELS.get(2), "女")

    def test_update_profile_backfills_region_and_display_id(self) -> None:
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "张三", "content": "多少钱", "secUid": SEC_UID},
        ], matched_keys=[], account_id="a1")
        updated = self.database.update_live_user_profile(
            SEC_UID, gender="男", region="北京大兴", signature="签名", display_id="70421320571"
        )
        self.assertEqual(updated, 1)
        row = self.database.list_live_messages()[0]
        self.assertEqual(row["region"], "北京大兴")
        self.assertEqual(row["display_id"], "70421320571")
        self.assertEqual(row["gender"], "男")

    def test_system_nicknames_dropped(self) -> None:
        """荣耀/来了/未知这类系统昵称一律不入库（补不回来也私信不了）。"""
        self.database.save_live_messages("R1", [
            {"type": "honor", "nickname": "荣誉等级", "content": "荣誉等级", "secUid": "MS4wLjX"},
            {"type": "chat", "nickname": "未知", "content": "多少钱", "secUid": "MS4wLjY"},
            {"type": "chat", "nickname": "正常用户", "content": "在吗", "secUid": "MS4wLjZ"},
        ], matched_keys=[], account_id="a1")
        rows = self.database.list_live_messages(room_id="R1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["nickname"], "正常用户")

    def test_dedupe_by_identity(self) -> None:
        """按身份去重：同一个人只留 1 条（内容更新成最新，重复数累加）。"""
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "S1"},
        ], matched_keys=[], account_id="a1")
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "有货吗", "secUid": "S1"},
        ], matched_keys=[], account_id="a1")
        rows = self.database.list_live_messages(room_id="R1")
        self.assertEqual(len(rows), 1)                    # 同一个人只有一条
        self.assertEqual(rows[0]["content"], "有货吗")     # 内容是最新的
        self.assertEqual(int(rows[0]["repeat_count"]), 2)
        self.assertEqual(rows[0]["identity"], "S1")

    def test_region_whitelist(self) -> None:
        """脏值（比如「荣誉等级」）不能写进地区。"""
        self.database.update_live_user_profile("S9", region="荣誉等级")
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "S9",
             "region": "荣誉等级"},
        ], matched_keys=[], account_id="a1")
        row = self.database.list_live_messages(room_id="R1")[0]
        self.assertEqual(row["region"], "")

    def test_profile_api_urls(self) -> None:
        www = live_engine.profile_api_url("SEC1", "www")
        self.assertIn("www.douyin.com/aweme/v1/web/user/profile/other/", www)
        self.assertIn("sec_user_id=SEC1", www)
        hj = live_engine.profile_api_url("SEC1", "hj")
        self.assertIn("www-hj.douyin.com", hj)
        client = live_engine.profile_api_url("SEC1", "client")
        self.assertIn("imdesktop.douyin.com", client)
        self.assertIn("device_platform=win32", client)

    def test_profiles_known_requires_all_three(self) -> None:
        """抖音号、UID、地区 都有才算补过；缺一个就要再补。"""
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "MS4wLjA"},
            {"type": "chat", "nickname": "乙", "content": "多少钱", "secUid": "MS4wLjB"},
        ], matched_keys=[], account_id="a1")
        self.database.update_live_user_profile(
            "MS4wLjA", region="四川", display_id="12345", uid="999")
        self.database.update_live_user_profile("MS4wLjB", region="广东")  # 缺抖音号/UID，且没查过
        self.assertEqual(self.database.live_profiles_known(["MS4wLjA", "MS4wLjB"]),
                         {"MS4wLjA"})
        # 查过之后即使平台没给数据，也不再重复查
        self.database.mark_live_profile_checked(["MS4wLjB"])
        self.assertEqual(self.database.live_profiles_known(["MS4wLjA", "MS4wLjB"]),
                         {"MS4wLjA", "MS4wLjB"})

    def test_new_message_reuses_known_profile(self) -> None:
        """补过资料的人，后续弹幕自动带上抖音号/UID/地区，不用再补。"""
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "张三", "content": "第一条", "secUid": SEC_UID},
        ], matched_keys=[], account_id="a1")
        self.database.update_live_user_profile(
            SEC_UID, gender="男", region="四川", display_id="70421320571", uid="727214682551504"
        )
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "张三", "content": "第二条", "secUid": SEC_UID},
        ], matched_keys=[], account_id="a1")
        row = self.database.list_live_messages()[0]
        self.assertEqual(row["display_id"], "70421320571")
        self.assertEqual(row["user_id"], "727214682551504")
        self.assertEqual(row["region"], "四川")

    def test_update_profile_by_secuid(self) -> None:
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "张三", "content": "多少钱", "secUid": SEC_UID},
            {"type": "chat", "nickname": "张三", "content": "有货吗", "secUid": SEC_UID},
            {"type": "chat", "nickname": "李四", "content": "在吗", "secUid": "MS4wLjOTHER"},
        ], matched_keys=[], account_id="a1")
        updated = self.database.update_live_user_profile(SEC_UID, gender="女", age=27,
                                                         signature="爱旅行")
        self.assertEqual(updated, 1)   # 同一个人只留一条
        rows = [row for row in self.database.list_live_messages() if row["sec_uid"] == SEC_UID]
        self.assertTrue(all(row["gender"] == "女" and int(row["age"]) == 27 for row in rows))
        other = [row for row in self.database.list_live_messages() if row["sec_uid"] == "MS4wLjOTHER"]
        self.assertEqual(other[0]["gender"], "")


class SearchRequestTests(unittest.TestCase):
    """搜索请求参数与直播间地址拼装。"""

    def test_search_params_shape(self) -> None:
        params = live_engine.live_search_params("二手车", 15, 15)
        self.assertEqual(params["keyword"], "二手车")
        self.assertEqual(params["search_channel"], "aweme_live")
        self.assertEqual(params["content_type"], "1")
        self.assertEqual(params["search_source"], "tab_search")
        self.assertEqual(params["offset"], "15")
        self.assertEqual(params["count"], "15")

    def test_room_url_prefers_web_rid(self) -> None:
        url = live_engine.room_live_url({"web_rid": "872810184739", "room_id": "7709525688587733794"})
        self.assertEqual(url, "https://live.douyin.com/872810184739")

    def test_room_url_falls_back_to_reflow(self) -> None:
        url = live_engine.room_live_url({
            "room_id": "7709525688587733794",
            "douyin_room_id": "7709525688587733794",
            "anchor_sec_uid": "MS4wLjABAAAAxyz",
        })
        self.assertIn("webcast/reflow/7709525688587733794", url)
        self.assertIn("sec_uid=MS4wLjABAAAAxyz", url)


class SearchRetryTests(unittest.TestCase):
    """风控页（HTML）要退避重试，恢复正常后必须继续，而不是直接失败。"""

    def test_html_then_json(self) -> None:
        calls = {"n": 0}

        class FakePage:
            def evaluate(self, script, params):
                calls["n"] += 1
                if calls["n"] == 1:
                    return {"ok": True, "status": 200, "text": "<html>请完成下列验证</html>"}
                return {
                    "ok": True,
                    "status": 200,
                    "text": json.dumps({"status_code": 0, "data": [{"a": 1}]}),
                }

        engine = live_engine.LiveEngine(browser_service=None, log=lambda _m: None)
        with patch.object(live_engine, "_sleep", lambda _stop, _seconds, _step=0.2: False):
            payload = engine._request_search_page(
                FakePage(), {}, "测试", 0, threading.Event(), lambda _m: None
            )
        self.assertEqual(calls["n"], 2)
        self.assertEqual(payload["status_code"], 0)

    def test_all_html_reports_reason(self) -> None:
        class FakePage:
            def evaluate(self, script, params):
                return {"ok": True, "status": 200, "text": "<html>风控页</html>"}

        engine = live_engine.LiveEngine(browser_service=None, log=lambda _m: None)
        with patch.object(live_engine, "_sleep", lambda _stop, _seconds, _step=0.2: False):
            with self.assertRaises(RuntimeError) as ctx:
                engine._request_search_page(
                    FakePage(), {}, "测试", 0, threading.Event(), lambda _m: None
                )
        self.assertIn("风控页", str(ctx.exception))
        self.assertIn("200", str(ctx.exception))


class SearchDiagnosisTests(unittest.TestCase):
    """搜索空结果的原因翻译：风控 / 没发请求 / 接口异常。"""

    def test_verify_check(self) -> None:
        reason = live_engine.search_block_reason([
            {"status_code": 0, "data": [], "search_nil_info": {"search_nil_type": "verify_check"}}
        ])
        self.assertIn("verify_check", reason)
        self.assertIn("验证", reason)

    def test_no_request(self) -> None:
        reason = live_engine.search_block_reason([])
        self.assertIn("没有发出", reason)

    def test_status_code_error(self) -> None:
        reason = live_engine.search_block_reason([{"status_code": 8, "data": []}])
        self.assertIn("8", reason)

    def test_empty_without_nil_info(self) -> None:
        reason = live_engine.search_block_reason([{"status_code": 0, "data": []}])
        self.assertIn("换个关键词", reason)


class AccountPickingTests(unittest.TestCase):
    """小号分配：营销词、会话有效性、AI 判定与缓存、AI 故障回退。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "live.db")
        self.database.initialize()
        self.accounts = [
            make_account("a1", "老王二手车"),
            make_account("a2", "厂家直销批发"),
            make_account("a3", "小明"),
            make_account("a4", "失效号", SessionStatus.EXPIRED.value),
        ]
        self._original = live_accounts.ai_keywords.classify_marketing_nicknames

    def tearDown(self) -> None:
        live_accounts.ai_keywords.classify_marketing_nicknames = self._original
        self.temp_dir.cleanup()

    def test_marketing_words_and_invalid_session(self) -> None:
        chosen, excluded = live_accounts.pick_accounts(
            self.database, self.accounts, want=3, use_ai=False
        )
        names = [live_accounts.account_nickname(item) for item in chosen]
        self.assertNotIn("厂家直销批发", names)
        self.assertNotIn("失效号", names)
        self.assertTrue(any("营销词" in reason for _name, reason in excluded), excluded)

    def test_ai_excludes_and_caches(self) -> None:
        calls = {"count": 0}

        def fake_ai(nicknames, config, timeout=30.0):
            calls["count"] += 1
            return ["老王二手车"]

        live_accounts.ai_keywords.classify_marketing_nicknames = fake_ai
        chosen, excluded = live_accounts.pick_accounts(self.database, self.accounts, want=3)
        names = [live_accounts.account_nickname(item) for item in chosen]
        self.assertNotIn("老王二手车", names)
        self.assertTrue(any("AI" in reason for _name, reason in excluded), excluded)
        live_accounts.pick_accounts(self.database, self.accounts, want=3)
        self.assertEqual(calls["count"], 1, "同一昵称不该重复问模型")

    def test_ai_failure_falls_back_to_rules(self) -> None:
        def boom(nicknames, config, timeout=30.0):
            raise RuntimeError("网络断了")

        live_accounts.ai_keywords.classify_marketing_nicknames = boom
        self.database.set_setting("live/nick_verdict", "")
        chosen, _excluded = live_accounts.pick_accounts(
            self.database, self.accounts[:1], want=1, use_ai=True
        )
        self.assertEqual(len(chosen), 1)


class LiveStoreTests(unittest.TestCase):
    """存储：直播间 upsert、弹幕去重计数、单房间规则、私信目标去重。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "live.db")
        self.database.initialize()
        self.room = {
            "room_id": "758179738831", "web_rid": "758179738831",
            "douyin_room_id": "7381234567890123456", "title": "二手车直播",
            "anchor_name": "老王", "anchor_sec_uid": SEC_UID, "anchor_avatar": "",
            "cover": "", "user_count": 800, "keyword": "二手车", "account_id": "a1",
            "status": "pending",
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_upsert_room(self) -> None:
        self.assertEqual(self.database.upsert_live_rooms([self.room]), 1)
        self.database.upsert_live_rooms([dict(self.room, user_count=2000)])
        rooms = self.database.list_live_rooms()
        self.assertEqual(len(rooms), 1)
        self.assertEqual(int(rooms[0]["user_count"]), 2000)

    def test_message_dedup_and_counters(self) -> None:
        event = {
            "type": "chat", "nickname": NICKNAME, "content": TEXT,
            "secUid": SEC_UID, "userUrl": "", "room_id": "758179738831",
        }
        key = live_store.live_message_key(event)
        added, dup = self.database.save_live_messages(
            "758179738831", [event], matched_keys=[key], account_id="a1"
        )
        self.assertEqual((added, dup), (1, 0))
        # 同一分钟内重推 → 合并成一行，repeat_count 累加
        added2, dup2 = self.database.save_live_messages(
            "758179738831", [event], matched_keys=[key], account_id="a1"
        )
        self.assertEqual((added2, dup2), (0, 1))
        rows = self.database.list_live_messages()
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["repeat_count"]), 2)
        self.assertEqual(self.database.count_live_messages(only_matched=True), 1)
        self.assertEqual(self.database.live_room_counters()["758179738831"]["matched"], 1)

    def test_upgrade_from_old_schema(self) -> None:
        """老库（live_messages 没有 base_key 等列）升级不能炸：索引必须等列补完再建。"""
        import sqlite3

        path = Path(self.temp_dir.name) / "old.db"
        connection = sqlite3.connect(str(path))
        connection.executescript(
            """
            CREATE TABLE live_rooms (
                room_id TEXT PRIMARY KEY,
                web_rid TEXT NOT NULL DEFAULT '',
                douyin_room_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                anchor_name TEXT NOT NULL DEFAULT '',
                anchor_sec_uid TEXT NOT NULL DEFAULT '',
                anchor_avatar TEXT NOT NULL DEFAULT '',
                cover TEXT NOT NULL DEFAULT '',
                user_count INTEGER NOT NULL DEFAULT 0,
                keyword TEXT NOT NULL DEFAULT '',
                account_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                rule_json TEXT NOT NULL DEFAULT '',
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE live_messages (
                room_id TEXT NOT NULL,
                msg_key TEXT NOT NULL,
                msg_type TEXT NOT NULL DEFAULT 'chat',
                nickname TEXT NOT NULL DEFAULT '',
                sec_uid TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                user_url TEXT NOT NULL DEFAULT '',
                matched INTEGER NOT NULL DEFAULT 0,
                pushed INTEGER NOT NULL DEFAULT 0,
                account_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY(room_id, msg_key)
            );
            """
        )
        connection.commit()
        connection.close()

        upgraded = Database(path)
        upgraded.initialize()
        upgraded.initialize()      # 幂等
        with upgraded.connect() as connection:
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(live_messages)").fetchall()
            }
        self.assertIn("base_key", columns)
        self.assertIn("repeat_count", columns)
        upgraded.upsert_live_rooms([{"room_id": "OLD1", "anchor_name": "老房间"}])
        upgraded.save_live_messages("OLD1", [{
            "type": "chat", "nickname": "金刚", "content": "多少钱", "secUid": SEC_UID,
        }], matched_keys=[], account_id="a1")
        self.assertEqual(upgraded.count_live_messages(), 1)

    def test_room_extra_fields(self) -> None:
        self.database.upsert_live_rooms([dict(self.room, total_user=5000, like_count=88,
                                               start_time=1795048705, anchor_uid="42",
                                               anchor_short_id="33279", anchor_signature="签名",
                                               anchor_verify="企业认证")])
        saved = self.database.list_live_rooms()[0]
        self.assertEqual(int(saved["total_user"]), 5000)
        self.assertEqual(int(saved["like_count"]), 88)
        self.assertEqual(int(saved["start_time"]), 1795048705)
        self.assertEqual(saved["anchor_short_id"], "33279")
        self.assertEqual(saved["anchor_verify"], "企业认证")

    def test_message_extra_fields(self) -> None:
        event = {"type": "chat", "nickname": "金刚", "content": "多少钱", "secUid": SEC_UID,
                 "uid": "123", "displayId": "abc888", "avatar": "https://a/b.png"}
        self.database.save_live_messages("R9", [event], matched_keys=[], account_id="a1")
        row = self.database.list_live_messages(room_id="R9")[0]
        self.assertEqual(row["user_id"], "123")
        self.assertEqual(row["display_id"], "abc888")
        self.assertEqual(row["avatar"], "https://a/b.png")
        self.assertEqual(int(row["repeat_count"]), 1)

    def test_counters_use_repeat_count(self) -> None:
        event = {"type": "chat", "nickname": "金刚", "content": "多少钱", "secUid": SEC_UID}
        key = live_store.live_message_key(event)
        for _ in range(3):
            self.database.save_live_messages("R8", [event], matched_keys=[key], account_id="a1")
        counters = self.database.live_room_counters()["R8"]
        self.assertEqual(counters["messages"], 1)     # 一行一条
        self.assertEqual(counters["matched"], 1)
        self.assertEqual(counters["repeats"], 3)      # 平台重推 3 次都记在 repeat_count

    def test_room_rules_roundtrip(self) -> None:
        self.database.upsert_live_rooms([self.room])
        self.database.save_live_room_rules("758179738831", {"kwA": "多少钱"})
        self.assertEqual(self.database.live_room_rules("758179738831")["kwA"], "多少钱")
        self.database.clear_live_room_rules("758179738831")
        self.assertEqual(self.database.live_room_rules("758179738831"), {})

    def test_private_message_target_dedup(self) -> None:
        row = {"nickname": NICKNAME, "sec_uid": SEC_UID, "uid": "", "unique_id": "", "status": "待发送"}
        self.assertEqual(self.database.upsert_private_message_targets([row]), 1)
        self.assertEqual(self.database.upsert_private_message_targets([row]), 0)


class LivePageTests(unittest.TestCase):
    """页面：两表 + 三弹窗。数据渲染、筛选、联动、开关落库。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "live.db")
        self.database.initialize()
        self.database.upsert_live_rooms([{
            "room_id": "R1", "anchor_name": "老王", "title": "二手车直播",
            "user_count": 500, "keyword": "二手车", "account_id": "a1", "status": "pending",
        }, {
            "room_id": "R2", "anchor_name": "小李", "title": "美甲团购",
            "user_count": 60, "keyword": "美甲", "account_id": "a1", "status": "monitoring",
        }])
        from dyops.ui_live import LivePage

        self.page = LivePage()
        self.page.set_database(self.database)
        self.page.set_rooms(self.database.list_live_rooms())

    def tearDown(self) -> None:
        self.page.deleteLater()
        self.temp_dir.cleanup()

    def test_no_push_button_in_toolbar(self) -> None:
        """工具栏不再有「推送私信」按钮；推送只留在弹幕右键里。"""
        self.assertFalse(hasattr(self.page, "push_btn"))
        self.assertTrue(hasattr(self.page, "push_requested"))
        self.assertTrue(hasattr(self.page, "export_btn"))

    def test_two_tabs_and_log(self) -> None:
        """页面是「直播间 / 采集记录」两个页签；日志卡不再显示（统一去实况大屏看）。"""
        self.assertTrue(hasattr(self.page, "tabs"))
        self.assertEqual(self.page.tabs.count(), 2)
        self.assertIn("直播间", self.page.tabs.tabText(0))
        self.assertIn("采集记录", self.page.tabs.tabText(1))
        self.assertEqual(self.page.rooms_table.rowCount(), 2)
        self.assertFalse(self.page.log_panel.isVisibleTo(self.page), "功能页不再显示日志卡")

    def test_select_all_toggles(self) -> None:
        """全选按钮要能反选：全勾时再点是取消。"""
        self.page._toggle_select_all()
        self.assertEqual(len(self.page._selected_room_ids()), 2)
        self.assertEqual(self.page.select_all_btn.text(), "取消全选")
        self.page._toggle_select_all()
        self.assertEqual(self.page._selected_room_ids(), [])
        self.assertEqual(self.page.select_all_btn.text(), "全选")

    def test_refresh_writes_log(self) -> None:
        self.page.begin_collection_logs("")
        before = self.page.log_panel._count
        self.page._manual_refresh()
        self.assertGreater(self.page.log_panel._count, before)

    def test_collect_dialog_parses_input(self) -> None:
        from dyops.ui_live import CollectDialog

        dialog = CollectDialog()
        dialog.keyword_input.setPlainText("二手车\n租房\n\n")
        dialog.link_input.setPlainText("https://live.douyin.com/123\n\n")
        self.assertEqual(dialog.keywords(), ["二手车", "租房"])
        self.assertEqual(dialog.links(), ["https://live.douyin.com/123"])
        self.assertEqual(dialog.per_keyword.currentData(), 50)
        dialog.deleteLater()

    def test_collect_signal_payload(self) -> None:
        from dyops.ui_live import CollectDialog

        emitted = []
        self.page.collect_requested.connect(lambda payload: emitted.append(payload))
        dialog = CollectDialog(self.page)
        dialog.keyword_input.setPlainText("二手车")
        self.page._emit_collect(dialog)
        self.assertEqual(emitted[0]["keywords"], ["二手车"])
        self.assertEqual(emitted[0]["per_keyword"], 50)

    def test_filter_dialog_applies(self) -> None:
        from dyops.ui_live import FilterDialog

        dialog = FilterDialog({}, self.page)
        dialog.title_kw.setText("二手车")
        dialog.user_min.setValue(100)
        criteria = {key: value for key, value in dialog.criteria().items() if value}
        self.page._criteria = criteria
        self.page._render_rooms()
        self.assertEqual(self.page.rooms_table.rowCount(), 1)
        self.page._update_filter_hint()
        self.assertIn("二手车", self.page.filter_hint.text())
        dialog.deleteLater()

    def test_rules_dialog_roundtrip(self) -> None:
        from dyops.ui_live import RulesDialog

        dialog = RulesDialog([("global", "全局筛选规则"), ("R1", "房间：老王")], "R1",
                             {"kwA": "多少钱", "minLen": 3, "types": {"chat": True}})
        self.assertEqual(dialog.scope_value(), "R1")
        rules = dialog.rules()
        self.assertEqual(rules["kwA"], "多少钱")
        self.assertEqual(rules["minLen"], 3)
        self.assertTrue(rules["types"]["chat"])
        dialog.deleteLater()

    def test_save_rules_global_and_room(self) -> None:
        self.page._save_rules("global", {"kwA": "怎么买", "types": {"chat": True}})
        self.assertEqual(json.loads(self.database.get_setting("live/rules_global"))["kwA"], "怎么买")
        self.page._save_rules("R1", {"kwA": "房租", "types": {"chat": True}})
        self.assertEqual(self.database.live_room_rules("R1")["kwA"], "房租")

    def test_room_selection_scopes_messages(self) -> None:
        self.database.save_live_messages("R1", [{"type": "chat", "nickname": "金刚",
                                                 "content": "多少钱", "secUid": "S1"}],
                                         matched_keys=[], account_id="a1")
        self.database.save_live_messages("R2", [{"type": "chat", "nickname": "小红",
                                                 "content": "美甲多少钱", "secUid": "S2"}],
                                         matched_keys=[], account_id="a1")
        rows = self.database.list_live_messages(limit=50)
        self.page.set_messages(rows, len(rows))
        self.page.only_matched_check.setChecked(False)
        self.page._apply_message_filters()
        self.assertEqual(self.page.msg_table.rowCount(), 2)
        # 选中 R1 那一行 → 弹幕只剩 R1
        for row in range(self.page.rooms_table.rowCount()):
            if self.page.rooms_table.item(row, 13).text() == "R1":
                self.page.rooms_table.selectRow(row)
                break
        self.page._room_selection_changed()
        # 采集记录永远是全量：点某个直播间不再收窄数据
        self.assertEqual(self.page.msg_table.rowCount(), 2)
        self.assertEqual(self.page.room_scope_label.text(), "全部直播间")

    def test_message_columns_hide_and_time_has_year(self) -> None:
        """删掉「类型/性别」列；默认藏 重复/主页/secUid/房间；时间精确到年。"""
        hidden = self.page._hidden_msg_columns()
        self.assertEqual(hidden, set(("重复", "主页", "secUid", "房间")))
        headers = [self.page.msg_table.horizontalHeaderItem(i).text()
                   for i in range(self.page.msg_table.columnCount())]
        self.assertNotIn("类型", headers)
        self.assertNotIn("性别", headers)
        for name in ("重复", "主页", "secUid", "房间"):
            self.assertTrue(self.page.msg_table.isColumnHidden(headers.index(name)))
        # 昵称/抖音号/UID/地区/内容 默认必须可见
        for name in ("昵称", "抖音号", "UID", "地区", "内容"):
            self.assertFalse(self.page.msg_table.isColumnHidden(headers.index(name)))
        self.assertGreaterEqual(self.page.msg_table.columnWidth(headers.index("内容")), 400)
        stamp = self.page._format_time("2026-11-19T01:50:13")
        self.assertEqual(stamp, "2026-11-19 01:50:13")

    def test_serial_number_starts_at_one(self) -> None:
        """序号从 1 开始，翻页继续编号。"""
        events = [
            {"type": "chat", "nickname": "用户{}".format(i), "content": "多少钱 {}".format(i),
             "secUid": "S{}".format(i)}
            for i in range(120)
        ]
        self.database.save_live_messages("R1", events, matched_keys=[], account_id="a1")
        self.page.only_matched_check.setChecked(False)
        self.page.msg_type_filter.setCurrentIndex(0)
        self.page.page_size_combo.setCurrentIndex(0)      # 每页 100
        self.page._refresh_messages(reset_page=True)
        headers = [self.page.msg_table.horizontalHeaderItem(i).text()
                   for i in range(self.page.msg_table.columnCount())]
        self.assertEqual(headers[0], "序号")
        self.assertEqual(self.page.msg_table.item(0, 0).text(), "1")
        self.assertEqual(self.page.msg_table.item(99, 0).text(), "100")
        self.page._turn_page(1)
        self.assertEqual(self.page.msg_table.item(0, 0).text(), "101")

    def test_region_filter(self) -> None:
        """按地区筛选，总数跟着变。"""
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "S1"},
            {"type": "chat", "nickname": "乙", "content": "多少钱", "secUid": "S2"},
        ], matched_keys=[], account_id="a1")
        self.database.update_live_user_profile("S1", region="四川")
        self.database.update_live_user_profile("S2", region="广东")
        self.page.only_matched_check.setChecked(False)
        self.page.msg_type_filter.setCurrentIndex(0)
        self.page._region_values = ["四川"]
        self.page.region_filter.setText("地区：四川")
        self.page._refresh_messages(reset_page=True)
        self.assertEqual(self.page._msg_total, 1)
        self.assertEqual(self.page.msg_table.item(0, 2).text(), "甲")
        # 多个地区用逗号输入，命中任一即可
        self.page._region_values = ["四川", "广东"]
        self.page._refresh_messages(reset_page=True)
        self.assertEqual(self.page._msg_total, 2)
        self.page._region_values = []
        self.page._refresh_messages(reset_page=True)
        self.assertEqual(self.page._msg_total, 2)

    def test_push_filtered_emits_rows(self) -> None:
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "S1"},
            {"type": "chat", "nickname": "乙", "content": "多少钱", "secUid": ""},
        ], matched_keys=[], account_id="a1")
        sent = []
        self.page.push_requested.connect(lambda rows: sent.append(rows))
        self.page.only_matched_check.setChecked(False)
        self.page.msg_type_filter.setCurrentIndex(0)
        self.page._refresh_messages(reset_page=True)
        import dyops.ui_live as ui_live
        original = ui_live.show_confirm_dialog
        ui_live.show_confirm_dialog = lambda *a, **k: True
        try:
            self.page._push_filtered()
        finally:
            ui_live.show_confirm_dialog = original
        self.assertEqual(len(sent), 1)
        self.assertEqual([row.get("sec_uid") for row in sent[0]], ["S1"])

    def test_total_follows_type_filter(self) -> None:
        """标题条数必须跟着「类型」筛选走，不能是全部类型的总数。"""
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "S1"},
            {"type": "enter", "nickname": "乙", "content": "来了", "secUid": "S2"},
            {"type": "gift", "nickname": "丙", "content": "送了礼物", "secUid": "S3"},
        ], matched_keys=[], account_id="a1")
        self.page.only_matched_check.setChecked(False)
        self.page.msg_type_filter.setCurrentIndex(0)          # 全部
        self.page._refresh_messages(reset_page=True)
        self.assertEqual(self.page._msg_total, 3)
        self.page.msg_type_filter.setCurrentIndex(
            self.page.msg_type_filter.findData("chat")
        )
        self.page._refresh_messages(reset_page=True)
        self.assertEqual(self.page._msg_total, 1)
        self.assertEqual(self.page.msg_table.rowCount(), 1)
        self.assertEqual(self.page.tabs.tabText(1), "采集记录 1")

    def test_enrich_uses_secuid(self) -> None:
        """补资料请求里带的是 secUid（去重），不是抖音号。"""
        self.database.save_live_messages("R1", [
            {"type": "chat", "nickname": "甲", "content": "多少钱", "secUid": "MS4wLjSEC_A"},
            {"type": "chat", "nickname": "甲", "content": "有货吗", "secUid": "MS4wLjSEC_A"},
            {"type": "chat", "nickname": "乙", "content": "在哪", "secUid": "MS4wLjSEC_B"},
        ], matched_keys=[], account_id="a1")
        rows = self.database.list_live_messages(limit=50)
        self.page.set_messages(rows, len(rows))
        sent = []
        self.page.enrich_requested.connect(lambda payload: sent.append(payload))
        self.page._request_enrich()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sorted(sent[0]), ["MS4wLjSEC_A", "MS4wLjSEC_B"])

    def test_filter_button_renamed(self) -> None:
        self.assertEqual(self.page.filter_btn.text(), "筛选直播间")

    def test_delete_button_follows_checkbox(self) -> None:
        item = self.page.rooms_table.item(0, 0)
        item.setCheckState(Qt.CheckState.Checked)
        self.assertTrue(self.page.delete_selected_btn.isEnabled())
        self.page.set_busy(True, "采集")
        self.assertFalse(self.page.delete_selected_btn.isEnabled())
        self.page.set_busy(False, "")
        self.assertTrue(self.page.delete_selected_btn.isEnabled())

    def test_selection_survives_refresh(self) -> None:
        self.page.rooms_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        room_id = self.page.rooms_table.item(0, 0).data(Qt.ItemDataRole.UserRole)
        self.page.set_rooms(self.database.list_live_rooms())
        self.assertIn(str(room_id), self.page._selected_room_ids())

    def test_start_monitor_requires_selection(self) -> None:
        emitted = []
        self.page.monitor_start_requested.connect(lambda ids: emitted.append(ids))
        for row in range(self.page.rooms_table.rowCount()):
            self.page.rooms_table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        self.page._start_selected()
        self.assertEqual(emitted, [])
        self.page.rooms_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        room_id = self.page.rooms_table.item(0, 0).data(Qt.ItemDataRole.UserRole)
        self.page._start_selected()
        self.assertEqual(emitted, [[str(room_id)]])

    def test_auto_enrich_toggle_persists(self) -> None:
        self.page.auto_enrich_check.setChecked(False)
        self.assertFalse(self.page.auto_enrich_enabled())
        self.assertEqual(self.database.get_setting("live/auto_enrich", "1"), "0")
        self.page.auto_enrich_check.setChecked(True)
        self.assertTrue(self.page.auto_enrich_enabled())

    def test_ai_intent_toggle_persists(self) -> None:
        self.page.ai_intent_check.setChecked(True)
        self.assertEqual(self.database.get_setting("live/ai_intent", "0"), "1")
        self.assertTrue(self.page.ai_intent_enabled())

    def test_max_parallel_and_minutes(self) -> None:
        self.page.max_parallel_combo.setCurrentIndex(
            self.page.max_parallel_combo.findData(3)
        )
        self.assertEqual(self.page.max_parallel(), 3)
        self.page.room_minutes_combo.setCurrentIndex(
            self.page.room_minutes_combo.findData(5)
        )
        self.assertEqual(self.page.room_minutes(), 5)
        self.assertEqual(self.database.get_setting("live/max_parallel", "6"), "3")
        self.assertEqual(self.database.get_setting("live/room_minutes", "10"), "5")

    def test_auto_flags_persist(self) -> None:
        self.page.auto_push_check.setChecked(True)
        self.page.ai_check.setChecked(False)
        self.assertEqual(self.database.get_setting("live/auto_push", "0"), "1")
        self.assertEqual(self.database.get_setting("live/ai_check", "1"), "0")

    def test_status_updates_in_place(self) -> None:
        self.page.update_room_status("R2", "stopped", "手动停止")
        for row in range(self.page.rooms_table.rowCount()):
            if self.page.rooms_table.item(row, 13).text() == "R2":
                self.assertEqual(self.page.rooms_table.item(row, 7).text(), "已停止")
                return
        self.fail("没找到 R2 行")

    def test_pagination(self) -> None:
        events = [
            {"type": "chat", "nickname": "用户{}".format(i), "content": "多少钱 {}".format(i),
             "secUid": "S{}".format(i)}
            for i in range(250)
        ]
        self.database.save_live_messages("R1", events, matched_keys=[], account_id="a1")
        self.page.only_matched_check.setChecked(False)
        self.page.page_size_combo.setCurrentIndex(0)      # 每页 100
        self.page._refresh_messages(reset_page=True)
        self.assertEqual(self.page.msg_table.rowCount(), 100)
        self.assertTrue(self.page.page_label.text().startswith("1 / 3"))
        self.page._turn_page(1)
        self.assertTrue(self.page.page_label.text().startswith("2 / 3"))
        self.assertEqual(self.page.msg_table.rowCount(), 100)
        self.page._turn_page(1)
        self.assertTrue(self.page.page_label.text().startswith("3 / 3"))
        self.assertEqual(self.page.msg_table.rowCount(), 50)
        self.assertTrue(self.page.prev_page_btn.isEnabled())
        self.assertFalse(self.page.next_page_btn.isEnabled())

    def test_export_queries_all_pages(self) -> None:
        events = [{"type": "chat", "nickname": "用户{}".format(i),
                   "content": "多少钱 {}".format(i), "secUid": "S{}".format(i)} for i in range(130)]
        self.database.save_live_messages("R1", events, matched_keys=[], account_id="a1")
        self.page.only_matched_check.setChecked(False)
        self.page._refresh_messages(reset_page=True)
        rows, total = self.page._message_query(0, 100000)
        self.assertEqual(total, 130)
        self.assertEqual(len(rows), 130)

    def test_last_matched_shown(self) -> None:
        self.database.touch_live_room_matched("R1")
        self.page.set_rooms(self.database.list_live_rooms())
        for row in range(self.page.rooms_table.rowCount()):
            if self.page.rooms_table.item(row, 13).text() == "R1":
                self.assertTrue(self.page.rooms_table.item(row, 10).text())
                return
        self.fail("没找到 R1 行")

    def test_push_uses_visible_rows(self) -> None:
        self.database.save_live_messages("R1", [{"type": "chat", "nickname": "金刚",
                                                 "content": "多少钱", "secUid": "S1"}],
                                         matched_keys=[], account_id="a1")
        rows = self.database.list_live_messages(limit=20)
        self.page.set_messages(rows, len(rows))
        self.page.only_matched_check.setChecked(False)
        self.page._apply_message_filters()
        pushed = []
        self.page.push_requested.connect(lambda payload: pushed.append(payload))
        self.page._push_messages()
        self.assertEqual(len(pushed[0]), 1)


if __name__ == "__main__":
    unittest.main()