from __future__ import annotations

from datetime import datetime, timedelta
import os
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.browser import (
    CommentResponseCollector,
    SEARCH_RESPONSE_MARKERS,
    decode_chunked_json,
    comment_records_from_payload,
    has_collected_video_data,
    has_authenticated_session,
    keyword_search_url,
    keyword_collection_end_reason,
    payload_indicates_rate_limit,
    payload_needs_human,
    merge_profiles,
    profile_from_payload,
    profile_from_storage_state,
    profile_phone_sources_from_payload,
    profile_phone_sources_from_rsc,
    reference_user_detail_api_url,
    client_user_detail_api_url,
    user_details_from_payload,
    user_detail_api_url,
    video_records_from_payload,
)
from dyops.config import find_edge_executable
from dyops.database import Database, utc_now
from dyops.models import AccountProfile, CommentRecord, SessionStatus, VideoRecord
from dyops.security import CredentialStore


class ConfigTests(unittest.TestCase):
    def test_find_edge_uses_first_existing_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing.exe"
            existing = Path(temp_dir) / "msedge.exe"
            existing.write_bytes(b"edge")
            self.assertEqual(find_edge_executable((missing, existing)), existing)


class CookieTests(unittest.TestCase):
    def test_authenticated_session_cookie_is_detected(self) -> None:
        expiry = (datetime.now() + timedelta(hours=1)).timestamp()
        cookies = [{"name": "sessionid", "value": "value", "expires": expiry}]
        self.assertTrue(has_authenticated_session(cookies))

    def test_expired_or_unrelated_cookie_is_rejected(self) -> None:
        expiry = (datetime.now() - timedelta(hours=1)).timestamp()
        self.assertFalse(
            has_authenticated_session(
                [
                    {"name": "sessionid", "value": "value", "expires": expiry},
                    {"name": "other", "value": "value", "expires": -1},
                ]
            )
        )


class ProfileTests(unittest.TestCase):
    def test_enterprise_profile_is_parsed_from_nested_payload(self) -> None:
        profile = profile_from_payload(
            {
                "status_code": 0,
                "user_info": {
                    "nickname": "示例企业",
                    "uid": "123456",
                    "sec_uid": "MS4wLjABAAAA",
                    "enterprise_verify_reason": "企业认证",
                },
            }
        )
        self.assertEqual(profile.nickname, "示例企业")
        self.assertEqual(profile.uid, "123456")
        self.assertEqual(profile.account_type, "enterprise")

    def test_personal_profile_is_parsed(self) -> None:
        profile = profile_from_payload(
            {
                "data": {
                    "nickname": "个人用户",
                    "uid": "888",
                    "sec_uid": "sec-888",
                    "enterprise_verify_reason": "",
                }
            }
        )
        self.assertEqual(profile.account_type, "personal")

    def test_profile_is_parsed_from_douyin_storage_state(self) -> None:
        sec_uid = "MS4wLjABAAAAabc_123-xyz"
        profile = profile_from_storage_state(
            {
                "origins": [
                    {
                        "origin": "https://www.douyin.com",
                        "localStorage": [
                            {
                                "name": "user_info",
                                "value": '{"nickname":"本地账号","uid":"12345"}',
                            },
                            {
                                "name": "SEARCH_AI_HISTORY_" + sec_uid,
                                "value": "[]",
                            },
                        ],
                    }
                ]
            }
        )
        self.assertEqual(profile.nickname, "本地账号")
        self.assertEqual(profile.uid, "12345")
        self.assertEqual(profile.sec_uid, sec_uid)

    def test_profile_merge_preserves_known_fields(self) -> None:
        merged = merge_profiles(
            AccountProfile(nickname="本地账号", uid="12345", sec_uid="sec"),
            AccountProfile(account_type="enterprise"),
        )
        self.assertEqual(merged.nickname, "本地账号")
        self.assertEqual(merged.uid, "12345")
        self.assertEqual(merged.account_type, "enterprise")

    def test_sec_uid_is_not_stored_as_uid(self) -> None:
        sec_uid = "MS4wLjABAAAAabc_123-xyz"
        profile = profile_from_payload(
            {"user": {"nickname": "账号", "uid": sec_uid}}
        )
        self.assertEqual(profile.uid, "")
        self.assertEqual(profile.sec_uid, sec_uid)


class ProfileIsolationTests(unittest.TestCase):
    """A stranger inside a payload must never become the logged-in account."""

    def test_chat_list_never_yields_an_account(self) -> None:
        # Shape of /im/user/info/: the conversation list, i.e. other people.
        profile = profile_from_payload(
            {
                "status_code": 0,
                "data": [
                    {"uid": "59191735907", "sec_uid": "sec-a", "nickname": "李大宝"},
                    {"uid": "111443835690", "sec_uid": "sec-b", "nickname": "跛足道人"},
                ],
            }
        )
        self.assertFalse(profile.has_identity)
        self.assertEqual(profile.nickname, "")

    def test_nested_list_is_not_walked(self) -> None:
        profile = profile_from_payload(
            {"extra": {"list": [{"uid": "9", "sec_uid": "sec-x", "nickname": "路人"}]}}
        )
        self.assertFalse(profile.has_identity)

    def test_known_container_wins_over_a_deeper_stranger(self) -> None:
        profile = profile_from_payload(
            {
                "user": {"uid": "100", "sec_uid": "sec-self", "nickname": "本人"},
                "extra": {"author": {"uid": "999", "sec_uid": "sec-other", "nickname": "别人"}},
            }
        )
        self.assertEqual(profile.uid, "100")
        self.assertEqual(profile.sec_uid, "sec-self")

    def test_expected_sec_uid_vetoes_a_stranger(self) -> None:
        profile = profile_from_payload(
            {"user": {"uid": "999", "sec_uid": "sec-other", "nickname": "别人"}},
            "sec-self",
        )
        self.assertFalse(profile.has_identity)

    def test_expected_sec_uid_accepts_the_owner(self) -> None:
        profile = profile_from_payload(
            {"user": {"uid": "100", "sec_uid": "sec-self", "nickname": "本人"}},
            "sec-self",
        )
        self.assertEqual(profile.uid, "100")

    def test_unknown_shape_still_parses_dict_children(self) -> None:
        profile = profile_from_payload(
            {"result": {"profile": {"uid": "100", "sec_uid": "sec-self"}}}
        )
        self.assertEqual(profile.sec_uid, "sec-self")


class VideoParserTests(unittest.TestCase):
    def test_reply_response_is_collected_only_when_enabled(self) -> None:
        class Response:
            url = "https://www.douyin.com/aweme/v1/web/comment/list/reply/?comment_id=root-3"
            status = 200
            ok = True

            @staticmethod
            def json():
                return {"comments": [{
                    "cid": "reply-3", "text": "回复内容",
                    "user": {"nickname": "回复用户", "signature": "公开个签"},
                }]}

        disabled = CommentResponseCollector("v-3", include_replies=False)
        disabled.observe(Response())
        self.assertFalse(disabled.response_seen)
        self.assertEqual(disabled.batches, [])

        enabled = CommentResponseCollector("v-3", include_replies=True)
        enabled.observe(Response())
        self.assertTrue(enabled.reply_response_seen)
        self.assertEqual(enabled.received_count, 1)
        self.assertEqual(enabled.batches[0][0].parent_comment_id, "root-3")
        self.assertEqual(enabled.batches[0][0].profile_signature, "公开个签")

    def test_comment_payload_maps_public_comment_fields_and_deduplicates(self) -> None:
        payload = {
            "comments": [
                {
                    "cid": "c-1", "text": "示例评论", "create_time": 1700000000,
                    "digg_count": 3, "reply_comment_total": 1,
                    "user": {"nickname": "评论者", "uid": "u-1"},
                },
                {
                    "cid": "c-1", "text": "重复评论",
                    "user": {"nickname": "评论者", "uid": "u-1"},
                },
            ]
        }
        rows = comment_records_from_payload(payload, "v-1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].aweme_id, "v-1")
        self.assertEqual(rows[0].comment_id, "c-1")
        self.assertEqual(rows[0].nickname, "评论者")
        self.assertEqual(rows[0].digg_count, 3)
        self.assertEqual(rows[0].phone_contact, "")
        self.assertEqual(rows[0].wechat_contact, "")

    def test_nested_replies_keep_parent_root_and_signature(self) -> None:
        payload = {
            "comments": [{
                "cid": "root-1",
                "text": "主评论",
                "user": {"nickname": "主用户", "signature": "旅行 🌍 user_12345"},
                "reply_comment": [{
                    "cid": "reply-1",
                    "text": "二级回复",
                    "user": {"nickname": "回复用户", "signature": "个签"},
                }],
            }]
        }
        rows = comment_records_from_payload(payload, "v-replies")
        self.assertEqual([row.comment_id for row in rows], ["root-1", "reply-1"])
        self.assertEqual(rows[0].profile_signature, "旅行 🌍 user_12345")
        self.assertEqual(rows[1].parent_comment_id, "root-1")
        self.assertEqual(rows[1].root_comment_id, "root-1")
        self.assertEqual(rows[1].reply_id, "reply-1")
        self.assertEqual(
            [row.comment_id for row in comment_records_from_payload(
                payload, "v-replies", include_replies=False
            )],
            ["root-1"],
        )

    def test_signature_aliases_are_parsed(self) -> None:
        rows = comment_records_from_payload(
            {"comments": [{
                "cid": "c-signature-alias", "text": "评论",
                "user": {"nickname": "用户", "user_info": {"signature": "签名来源"}},
            }]},
            "v-signature",
        )
        self.assertEqual(rows[0].profile_signature, "签名来源")

    def test_signature_is_parsed_from_nested_author_shapes(self) -> None:
        rows = comment_records_from_payload(
            {"comments": [{
                "cid": "c-signature-nested", "text": "评论",
                "user_info": {"user": {"author": {
                    "nickname": "嵌套用户",
                    "uid": "u-nested",
                    "signature_desc": "简介来源",
                }}}
            }]},
            "v-signature-nested",
        )
        self.assertEqual(rows[0].nickname, "嵌套用户")
        self.assertEqual(rows[0].uid, "u-nested")
        self.assertEqual(rows[0].profile_signature, "简介来源")

    def test_comment_parser_keeps_sec_uid_for_profile_enrichment(self) -> None:
        rows = comment_records_from_payload(
            {"comments": [{
                "cid": "c-sec", "text": "评论",
                "user": {"nickname": "评论用户", "sec_uid": "sec-user-1"},
            }]},
            "v-sec",
        )
        self.assertEqual(rows[0].sec_uid, "sec-user-1")

    def test_user_detail_parser_selects_requested_public_profile(self) -> None:
        payload = {"data": {"user": [
            {"sec_uid": "sec-other", "nickname": "其他", "signature": "不相关"},
            {"sec_uid": "sec-target", "nickname": "目标用户", "signature": "公开简介"},
        ]}}
        details = user_details_from_payload(payload, "sec-target")
        self.assertEqual(details["nickname"], "目标用户")
        self.assertEqual(details["signature"], "公开简介")
        self.assertEqual(details["sec_uid"], "sec-target")

    def test_user_detail_parser_accepts_profile_description_aliases(self) -> None:
        payload = {"user": {
            "sec_uid": "sec-desc",
            "nickname": "用户",
            "description": "接口简介",
        }}
        details = user_details_from_payload(payload, "sec-desc")
        self.assertEqual(details["signature"], "接口简介")

    def test_user_detail_api_matches_reference_profile_endpoint(self) -> None:
        url = user_detail_api_url("sec-user-1")
        self.assertIn("www-hj.douyin.com", url)
        self.assertIn("/aweme/v1/web/user/profile/other/?", url)
        self.assertIn("sec_user_id=sec-user-1", url)
        self.assertIn("aid=6383", url)
        self.assertIn("www.douyin.com", reference_user_detail_api_url("sec-user-1"))
        self.assertIn("imdesktop.douyin.com", client_user_detail_api_url("sec-user-1"))

    def test_user_detail_parser_keeps_authentication_title_for_phone_scan(self) -> None:
        details = user_details_from_payload(
            {"data": {"user": {
                "sec_uid": "sec-auth",
                "nickname": "用户",
                "special_state_info": {"title": "联系 13800138000"},
            }}},
            "sec-auth",
        )
        self.assertEqual(details["signature"], "")
        self.assertIn("13800138000", details["contact_text"])

    def test_profile_phone_sources_use_public_profile_fields(self) -> None:
        payload = {
            "data": {"user": {
                "sec_uid": "sec-phone",
                "signature": "联系 13800138000",
                "special_state_info": {"title": "认证 13900139000"},
            }}
        }
        sources = profile_phone_sources_from_payload(payload, "sec-phone")
        self.assertIn("联系 13800138000", sources)
        self.assertIn("认证 13900139000", sources)
        self.assertEqual(profile_phone_sources_from_rsc(
            r'"signature":"请联系 13900139000"'
        ), ["请联系 13900139000"])
        # 他人作品的 desc/title 不能当目标用户手机号来源（防错配）
        self.assertEqual(profile_phone_sources_from_rsc(
            r'"desc":"请联系 13900139000"'
        ), [])

    def test_separate_reply_payload_uses_requested_parent_id(self) -> None:
        rows = comment_records_from_payload(
            {"comments": [{"cid": "reply-2", "text": "回复", "user": {"nickname": "用户"}}]},
            "v-replies",
            reply_context=True,
            reply_parent_id="root-2",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].parent_comment_id, "root-2")
        self.assertEqual(rows[0].root_comment_id, "root-2")
        self.assertEqual(rows[0].reply_id, "reply-2")

    def test_comment_contact_extraction_uses_enabled_sources_and_patterns(self) -> None:
        payload = {
            "comments": [
                {
                    "cid": "contact-1",
                    "text": "公开评论",
                    "user": {
                        "nickname": "联系13800138000",
                        "signature": "旅行 🌍 wxid_ab1234",
                    },
                },
                {
                    "cid": "contact-2",
                    "text": "无标记",
                    "user": {
                        "nickname": "号码 138001380001",
                        "signature": "微信: wxid_ab1234",
                    },
                },
            ]
        }
        rows = comment_records_from_payload(
            payload, "v-contact", extract_phone=True, extract_wechat=True
        )
        self.assertEqual(rows[0].phone_contact, "13800138000")
        self.assertEqual(rows[0].wechat_contact, "wxid_ab1234")
        self.assertEqual(rows[1].phone_contact, "")
        self.assertEqual(rows[1].wechat_contact, "")

    def test_comment_contact_extraction_accepts_profile_aliases_and_spaced_mobile(self) -> None:
        rows = comment_records_from_payload(
            {"comments": [{
                "cid": "contact-alias", "text": "公开评论",
                "user": {
                    "display_name": "用户 138 0013 8000 0",
                    "user_info": {"bio": "旅行 🌍 wxid_alias1"},
                },
            }]},
            "v-contact-alias", extract_phone=True, extract_wechat=True,
        )
        self.assertEqual(rows[0].nickname, "用户 138 0013 8000 0")
        self.assertEqual(rows[0].profile_signature, "旅行 🌍 wxid_alias1")
        self.assertEqual(rows[0].phone_contact, "13800138000")
        self.assertEqual(rows[0].wechat_contact, "wxid_alias1")

    def test_comment_contact_extraction_reads_authentication_title(self) -> None:
        rows = comment_records_from_payload(
            {"comments": [{
                "cid": "contact-auth", "text": "公开评论",
                "user": {
                    "nickname": "用户",
                    "special_state_info": {"title": "联系 13800138000"},
                },
            }]},
            "v-contact-auth", extract_phone=True,
        )
        self.assertEqual(rows[0].phone_contact, "13800138000")

    def test_chunked_search_json_is_decoded(self) -> None:
        raw = '{"data":[{"title":"风景"}],"has_more":0}'.encode("utf-8")
        encoded = "{:x}\r\n".format(len(raw)).encode("ascii") + raw + b"\r\n0\r\n\r\n"
        self.assertEqual(decode_chunked_json(encoded)["data"][0]["title"], "风景")

    def test_multiple_chunked_json_payloads_are_decoded(self) -> None:
        first = b'{"data":[],"has_more":1}'
        second = b'{"data":[{"aweme_id":"1"}],"has_more":0}'
        encoded = (
            "{:x}\r\n".format(len(first)).encode("ascii")
            + first
            + b"\r\n"
            + "{:x}\r\n".format(len(second)).encode("ascii")
            + second
            + b"\r\n0\r\n\r\n"
        )
        payloads = decode_chunked_json(encoded)
        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[1]["data"][0]["aweme_id"], "1")

    def test_verify_check_payload_is_detected(self) -> None:
        self.assertTrue(
            payload_needs_human(
                {"search_nil_info": {"search_nil_type": "verify_check"}}
            )
        )

    def test_current_stream_search_response_is_observed(self) -> None:
        self.assertIn("/general/search/stream/", SEARCH_RESPONSE_MARKERS)

    def test_keyword_search_uses_jingxuan_general_route(self) -> None:
        self.assertEqual(
            keyword_search_url("英国 旅行"),
            "https://www.douyin.com/jingxuan/search/%E8%8B%B1%E5%9B%BD%20%E6%97%85%E8%A1%8C?type=general&sort_type=0&publish_time=0",
        )

    def test_keyword_search_encodes_sort_and_publish_filters(self) -> None:
        self.assertTrue(
            keyword_search_url("旅行", "latest", "week").endswith(
                "?type=general&sort_type=2&publish_time=7"
            )
        )
        with self.assertRaises(ValueError):
            keyword_search_url("旅行", "unknown", "all")

    def test_zero_parsed_videos_is_not_a_success(self) -> None:
        self.assertFalse(has_collected_video_data(0, 0))
        self.assertTrue(has_collected_video_data(1, 0))
        self.assertTrue(has_collected_video_data(0, 1))

    def test_keyword_collection_end_reason_is_explicit(self) -> None:
        self.assertIn("没有更多", keyword_collection_end_reason("no_more", 1, 0, 1, 0))
        self.assertIn("上限", keyword_collection_end_reason("max_count", 10, 0, 10, 10))
        self.assertIn("重复视频", keyword_collection_end_reason("no_growth", 0, 4, 4, 0))
        self.assertIn("没有收到", keyword_collection_end_reason("no_growth", 0, 0, 0, 0))
        self.assertIn("等待时限", keyword_collection_end_reason("timeout", 1, 0, 1, 0))
        # 验证码挡页：不能落到「没有新视频」或「等待时限」这两个含糊结论上
        self.assertIn("人工验证", keyword_collection_end_reason("need_verify", 0, 0, 0, 0))

    def test_rate_limit_message_detection_is_narrow(self) -> None:
        self.assertTrue(
            payload_indicates_rate_limit({"data": {"message": "请求过于频繁，请稍后重试"}})
        )
        self.assertTrue(
            payload_indicates_rate_limit({"error": "too many requests"})
        )
        self.assertFalse(
            payload_indicates_rate_limit({"aweme_info": {"desc": "频繁出行记录"}})
        )

    def test_search_payload_maps_video_fields(self) -> None:
        rows = video_records_from_payload(
            {
                "data": [
                    {
                        "aweme_info": {
                            "aweme_id": "70001",
                            "desc": "示例视频",
                            "create_time": 1700000000,
                            "author": {
                                "nickname": "作者",
                                "uid": "123456",
                                "sec_uid": "MS4wLjABAAAAabc",
                                "unique_id": "author_1",
                                "short_id": "98765",
                                "gender": 2,
                                "age": 28,
                            },
                            "ip_attribution": "上海",
                            "statistics": {
                                "recommend_count": 11,
                                "admire_count": 2,
                                "digg_count": 12,
                                "comment_count": 3,
                                "collect_count": 4,
                                "share_count": 5,
                                "play_count": 99,
                            },
                        }
                    }
                ],
                "has_more": 1,
            }
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].aweme_id, "70001")
        self.assertEqual(rows[0].nickname, "作者")
        self.assertEqual(rows[0].digg_count, 12)
        self.assertEqual(rows[0].play_count, 99)
        self.assertEqual(rows[0].short_id, "98765")
        self.assertEqual(rows[0].ip_label, "上海")
        self.assertEqual(rows[0].gender, "女")
        self.assertEqual(rows[0].age, "28")
        self.assertEqual(rows[0].recommend_count, 11)
        self.assertEqual(rows[0].admire_count, 2)

    def test_ip_label_remains_empty_when_search_payload_has_no_author_region(self) -> None:
        rows = video_records_from_payload(
            {"data": [{"aweme_info": {"aweme_id": "70002", "author": {"nickname": "作者"}}}]}
        )
        self.assertEqual(rows[0].ip_label, "")

class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "test.db")
        self.database.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_account_is_enabled_by_default_and_can_be_toggled(self) -> None:
        account_id = self.database.create_account("测试号", b"state")
        self.assertTrue(self.database.get_account(account_id).enabled)

        self.assertTrue(self.database.set_account_enabled(account_id, False))
        self.assertFalse(self.database.get_account(account_id).enabled)
        self.assertFalse(self.database.list_accounts()[0].enabled)

        self.assertEqual(self.database.set_all_accounts_enabled(True), 1)
        self.assertTrue(self.database.get_account(account_id).enabled)

    def test_account_enabled_column_is_added_to_an_existing_database(self) -> None:
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        connection = sqlite3.connect(legacy_path)
        with connection:
            connection.execute(
                """
                CREATE TABLE accounts (
                    id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    encrypted_storage_state BLOB NOT NULL,
                    session_status TEXT NOT NULL DEFAULT 'unknown',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_checked_at TEXT
                )
                """
            )
            connection.execute(
                "INSERT INTO accounts VALUES('old-id', '旧账号', X'00', 'valid', '', 'now', 'now', NULL)"
            )
        connection.close()

        legacy = Database(legacy_path)
        legacy.initialize()
        # An existing row must keep working: shipping the column may not disable it.
        self.assertTrue(legacy.get_account("old-id").enabled)

    def test_private_message_template_rename_keeps_id_and_rejects_name_collision(self) -> None:
        first_id = self.database.save_private_message_template("模板一", "第一条")
        second_id = self.database.save_private_message_template("模板二", "第二条")

        self.assertEqual(
            self.database.save_private_message_template("模板一已改名", "更新内容", first_id),
            first_id,
        )
        with self.assertRaisesRegex(ValueError, "模板名称已存在"):
            self.database.save_private_message_template("模板二", "冲突内容", first_id)

        templates = self.database.list_private_message_templates()
        self.assertEqual(len(templates), 2)
        first = next(row for row in templates if row["id"] == first_id)
        second = next(row for row in templates if row["id"] == second_id)
        self.assertEqual((first["name"], first["content"]), ("模板一已改名", "更新内容"))
        self.assertEqual((second["name"], second["content"]), ("模板二", "第二条"))

    def test_private_message_targets_are_persistent_and_deduplicated(self) -> None:
        rows = [
            {
                "dedup_key": "sec-a", "nickname": "用户 A", "unique_id": "user_a",
                "uid": "u-a", "sec_uid": "sec-a", "aweme_id": "v-a", "status": "待发送",
            },
            {
                "dedup_key": "sec-a", "nickname": "用户 A 新名称", "uid": "u-a",
                "aweme_id": "v-b", "status": "待发送",
            },
        ]
        self.assertEqual(self.database.upsert_private_message_targets(rows), 1)
        stored = self.database.list_private_message_targets()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["nickname"], "用户 A")
        self.assertEqual(stored[0]["unique_id"], "user_a")
        self.assertEqual(stored[0]["sec_uid"], "sec-a")
        self.assertEqual(stored[0]["aweme_id"], "v-a")
        stored[0]["sender_account"] = "发送账号"
        stored[0]["status"] = "已分配（未发送）"
        self.assertEqual(self.database.update_private_message_targets(stored), 1)
        self.assertEqual(
            self.database.list_private_message_targets()[0]["sender_account"], "发送账号"
        )
        self.assertEqual(self.database.delete_private_message_targets(["sec-a"]), 1)
        self.assertEqual(self.database.list_private_message_targets(), [])

    def test_private_message_target_dedupes_across_identifier_fields(self) -> None:
        self.assertEqual(
            self.database.upsert_private_message_targets([{
                "dedup_key": "unique-only", "nickname": "无 SecUID 用户",
                "unique_id": "unique-only", "status": "待发送",
            }]),
            1,
        )
        self.assertEqual(
            self.database.upsert_private_message_targets([{
                "dedup_key": "sec-enriched", "sec_uid": "sec-enriched", "uid": "uid-enriched",
                "unique_id": "unique-only", "nickname": "无 SecUID 用户", "status": "待发送",
            }]),
            0,
        )
        stored = self.database.list_private_message_targets()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["dedup_key"], "unique-only")
        self.assertEqual(stored[0]["uid"], "")
        self.assertEqual(
            self.database.upsert_private_message_targets([{
                "dedup_key": "昵称用户", "nickname": "昵称用户", "status": "待发送",
            }]),
            1,
        )
        self.assertEqual(
            self.database.upsert_private_message_targets([{
                "dedup_key": "昵称用户", "nickname": "昵称用户", "status": "待发送",
            }]),
            0,
        )

    def test_sent_private_message_target_never_returns_to_queue(self) -> None:
        self.assertEqual(
            self.database.upsert_private_message_targets([{
                "dedup_key": "sec-sent", "sec_uid": "sec-sent", "uid": "uid-sent",
                "nickname": "已联系用户", "status": "待发送",
            }]),
            1,
        )
        sent = self.database.list_private_message_targets()
        sent[0]["status"] = "已发送"
        sent[0]["sender_account"] = "发送账号"
        sent[0]["sent_at"] = "2026-10-23 10:00:00"
        self.assertEqual(self.database.update_private_message_targets(sent), 1)
        self.assertEqual(
            self.database.upsert_private_message_targets([{
                "dedup_key": "sec-sent", "sec_uid": "sec-sent", "uid": "uid-sent",
                "nickname": "已联系用户改名", "status": "待发送",
            }]),
            0,
        )
        stored = self.database.list_private_message_targets()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["status"], "已发送")
        self.assertEqual(stored[0]["sent_at"], "2026-10-23 10:00:00")
        stored[0]["sender_account"] = ""
        stored[0]["sent_at"] = ""
        stored[0]["status"] = "未分配（超出上限）"
        self.assertEqual(self.database.update_private_message_targets(stored), 0)
        self.assertEqual(
            self.database.list_private_message_targets()[0]["status"], "已发送"
        )

    def test_initialization_collapses_existing_duplicate_targets(self) -> None:
        now = utc_now()
        with self.database.connect() as connection:
            for target_id, dedup_key, nickname, uid, status in (
                ("t-1", "sec-dup", "用户", "u-dup", "待发送"),
                ("t-2", "u-dup", "用户", "u-dup", "已发送"),
            ):
                connection.execute(
                    "INSERT INTO private_message_targets(id, dedup_key, nickname, unique_id, "
                    "uid, sec_uid, aweme_id, sender_account, sent_at, status, created_at, updated_at) "
                    "VALUES(?, ?, ?, '', ?, ?, '', '发送账号', '2026-10-23 10:00:00', ?, ?, ?)",
                    (target_id, dedup_key, nickname, uid, uid, status, now, now),
                )
            connection.commit()
        self.database.initialize()
        stored = self.database.list_private_message_targets()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["status"], "已发送")

    def test_account_and_verification_lifecycle(self) -> None:
        profile = AccountProfile(
            nickname="测试账号",
            uid="10001",
            sec_uid="sec-10001",
            account_type="personal",
        )
        account_id = self.database.create_account("测试账号", b"encrypted", profile)
        account = self.database.get_account(account_id)
        self.assertIsNotNone(account)
        self.assertEqual(account.display_name, "测试账号")
        self.assertEqual(account.uid, "10001")
        self.assertEqual(account.account_type, "personal")
        self.assertEqual(account.session_status, SessionStatus.VALID.value)

        self.database.set_session_status(account_id, SessionStatus.NEEDS_HUMAN)
        first = self.database.open_verification_incident(account_id, "需要验证")
        second = self.database.open_verification_incident(account_id, "重复检测")
        self.assertEqual(first, second)

        self.database.resolve_verification_incidents(account_id)
        self.database.update_session(account_id, b"new-encrypted", SessionStatus.VALID)
        updated = self.database.get_account(account_id)
        self.assertEqual(updated.encrypted_storage_state, b"new-encrypted")
        self.assertEqual(updated.session_status, SessionStatus.VALID.value)

        self.assertTrue(self.database.update_account_note(account_id, "重点账号"))
        self.assertEqual(self.database.get_account(account_id).note, "重点账号")

        self.assertTrue(self.database.delete_account(account_id))
        self.assertIsNone(self.database.get_account(account_id))
        with self.database.connect() as connection:
            incident_count = connection.execute(
                "SELECT COUNT(*) FROM verification_incidents WHERE account_id = ?",
                (account_id,),
            ).fetchone()[0]
        self.assertEqual(incident_count, 0)

    def test_comment_rows_dedupe_by_video_and_comment_id(self) -> None:
        self.database.save_video_batch(
            self.database.create_video_task(None, ["k"], {}),
            "k",
            [VideoRecord(aweme_id="v-1")],
        )
        first = CommentRecord("c-1", "v-1", "公开评论", "用户", "u-1")
        self.assertEqual(self.database.save_comment_batch([first]), (1, 0))
        self.assertEqual(self.database.save_comment_batch([first]), (0, 1))
        self.assertEqual(self.database.count_comments("v-1"), 1)
        self.assertEqual(self.database.list_comments("v-1")[0]["content"], "公开评论")
        self.assertEqual(self.database.list_comments("v-1")[0]["phone_contact"], "")
        self.assertEqual(self.database.list_comments("v-1")[0]["wechat_contact"], "")
        self.assertEqual(
            self.database.save_comment_batch([
                CommentRecord("c-unique", "v-1", unique_id="douyin_user")
            ]),
            (1, 0),
        )
        self.assertEqual(
            next(row for row in self.database.list_comments("v-1")
                 if row["comment_id"] == "c-unique")["unique_id"],
            "douyin_user",
        )
        self.assertEqual(
            self.database.save_comment_batch([
                CommentRecord("c-1", "v-1", sec_uid="sec-enrich")
            ]),
            (0, 1),
        )
        self.assertEqual(
            next(row for row in self.database.list_comments("v-1")
                 if row["comment_id"] == "c-1")["sec_uid"], "sec-enrich"
        )
        enriched_first = CommentRecord(
            "c-1", "v-1", phone_contact="13800138000", wechat_contact="wxid_ab1234"
        )
        self.assertEqual(self.database.save_comment_batch([enriched_first]), (0, 1))
        extracted = CommentRecord(
            "c-2", "v-1", "另一条评论", "联系13800138000", "u-2",
            phone_contact="13800138000", wechat_contact="wxid_ab1234",
        )
        self.assertEqual(self.database.save_comment_batch([extracted]), (1, 0))
        saved = {
            row["comment_id"]: row for row in self.database.list_comments("v-1")
        }
        self.assertEqual(saved["c-1"]["phone_contact"], "13800138000")
        self.assertEqual(saved["c-1"]["wechat_contact"], "wxid_ab1234")
        self.assertEqual(saved["c-2"]["phone_contact"], "13800138000")
        self.assertEqual(saved["c-2"]["wechat_contact"], "wxid_ab1234")

    def test_comment_rows_can_be_deleted_in_batches_or_all_at_once(self) -> None:
        self.database.save_comment_batch([
            CommentRecord("delete-1", "v-del", content="一"),
            CommentRecord("delete-2", "v-del", content="二"),
            CommentRecord("keep-1", "v-keep", content="保留"),
        ])
        self.assertEqual(
            self.database.delete_comments([("v-del", "delete-1"), ("v-del", "missing")]),
            1,
        )
        self.assertEqual(self.database.count_comments(), 2)
        self.assertEqual(self.database.delete_all_comments(), 2)
        self.assertEqual(self.database.count_comments(), 0)

    def test_comment_profile_signature_migrates_and_enriches_duplicates(self) -> None:
        legacy_database = Database(Path(self.temp_dir.name) / "legacy.db")
        with legacy_database.connect() as connection:
            connection.execute(
                """CREATE TABLE comments (
                    aweme_id TEXT NOT NULL, comment_id TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '', nickname TEXT NOT NULL DEFAULT '',
                    uid TEXT NOT NULL DEFAULT '', create_time INTEGER NOT NULL DEFAULT 0,
                    digg_count INTEGER NOT NULL DEFAULT 0, reply_count INTEGER NOT NULL DEFAULT 0,
                    parent_comment_id TEXT NOT NULL DEFAULT '', root_comment_id TEXT NOT NULL DEFAULT '',
                    reply_id TEXT NOT NULL DEFAULT '', gender TEXT NOT NULL DEFAULT '',
                    ip_label TEXT NOT NULL DEFAULT '', phone_contact TEXT NOT NULL DEFAULT '',
                    wechat_contact TEXT NOT NULL DEFAULT '', first_collected_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, PRIMARY KEY(aweme_id, comment_id)
                )"""
            )
        legacy_database.initialize()
        with legacy_database.connect() as connection:
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(comments)")}
        self.assertIn("profile_signature", columns)
        first = CommentRecord("c-sign", "v-1", content="评论")
        self.database.save_video_batch(
            self.database.create_video_task(None, ["k"], {}),
            "k",
            [VideoRecord(aweme_id="v-1")],
        )
        self.assertEqual(self.database.save_comment_batch([first]), (1, 0))
        enriched = CommentRecord("c-sign", "v-1", profile_signature="公开个签")
        self.assertEqual(self.database.save_comment_batch([enriched]), (0, 1))
        self.assertEqual(
            self.database.list_comments("v-1")[0]["profile_signature"], "公开个签"
        )

    def test_profile_detail_enriches_all_comment_rows_for_same_sec_uid(self) -> None:
        self.database.save_comment_batch([
            CommentRecord("c-profile-1", "v-1", nickname="", sec_uid="sec-shared"),
            CommentRecord("c-profile-2", "v-2", nickname="已有昵称", sec_uid="sec-shared"),
        ])
        self.assertEqual(
            self.database.enrich_comments_by_sec_uid(
                "sec-shared", "资料昵称", "公开简介", "13800138000", "wxid_ab1234"
            ),
            2,
        )
        rows = self.database.list_comments()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["profile_signature"] == "公开简介" for row in rows))
        self.assertEqual(rows[1]["nickname"], "已有昵称")
        self.assertEqual(
            self.database.get_cached_comment_profile("sec-shared")["profile_signature"],
            "公开简介",
        )

    def test_phone_queue_returns_distinct_users_missing_phone(self) -> None:
        self.database.save_comment_batch([
            CommentRecord("phone-1", "v-1", sec_uid="sec-phone-1"),
            CommentRecord("phone-2", "v-2", sec_uid="sec-phone-1"),
            CommentRecord("phone-3", "v-3", sec_uid="sec-phone-2", phone_contact="13800138000"),
        ])
        self.assertEqual(
            self.database.list_comment_sec_uids_missing_phone(),
            ["sec-phone-1"],
        )

    def test_phone_queue_remembers_checked_empty_users(self) -> None:
        self.database.save_comment_batch([
            CommentRecord("phone-empty", "v-empty", sec_uid="sec-empty"),
        ])
        self.assertEqual(self.database.mark_phone_attempt("sec-empty", "empty"), 1)
        self.assertEqual(self.database.list_comment_sec_uids_missing_phone(), [])

    def test_phone_queue_uses_number_already_in_stored_comment(self) -> None:
        self.database.save_comment_batch([
            CommentRecord(
                "phone-local", "v-local", content="联系 13800138000",
                sec_uid="sec-local",
            ),
        ])
        self.assertEqual(
            self.database.find_local_phone_for_sec_uid("sec-local"),
            "13800138000",
        )

    def test_comment_records_survive_legacy_video_delete_cascade(self) -> None:
        legacy_database = Database(Path(self.temp_dir.name) / "legacy-cascade.db")
        with legacy_database.connect() as connection:
            connection.execute(
                "CREATE TABLE videos (aweme_id TEXT PRIMARY KEY, first_collected_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO videos VALUES ('v-keep', 'now', 'now')"
            )
            connection.execute(
                """CREATE TABLE comments (
                    aweme_id TEXT NOT NULL REFERENCES videos(aweme_id) ON DELETE CASCADE,
                    comment_id TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
                    nickname TEXT NOT NULL DEFAULT '', uid TEXT NOT NULL DEFAULT '',
                    create_time INTEGER NOT NULL DEFAULT 0, digg_count INTEGER NOT NULL DEFAULT 0,
                    reply_count INTEGER NOT NULL DEFAULT 0, parent_comment_id TEXT NOT NULL DEFAULT '',
                    root_comment_id TEXT NOT NULL DEFAULT '', reply_id TEXT NOT NULL DEFAULT '',
                    gender TEXT NOT NULL DEFAULT '', ip_label TEXT NOT NULL DEFAULT '',
                    phone_contact TEXT NOT NULL DEFAULT '', wechat_contact TEXT NOT NULL DEFAULT '',
                    first_collected_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(aweme_id, comment_id)
                )"""
            )
            connection.execute(
                "INSERT INTO comments(aweme_id, comment_id, first_collected_at, updated_at) VALUES ('v-keep', 'c-keep', 'now', 'now')"
            )
            connection.commit()
        legacy_database.initialize()
        with legacy_database.connect() as connection:
            connection.execute("DELETE FROM videos WHERE aweme_id = 'v-keep'")
            connection.commit()
        self.assertEqual(legacy_database.count_comments("v-keep"), 1)

    def test_comment_queue_push_all_and_push_new_are_deduplicated(self) -> None:
        task_id = self.database.create_video_task(None, ["k"], {})
        self.database.save_video_batch(
            task_id, "k", [VideoRecord(aweme_id="older"), VideoRecord(aweme_id="newer")]
        )
        self.assertEqual(self.database.enqueue_all_comment_videos(), (2, 0))
        self.assertEqual(self.database.enqueue_new_comment_videos(), (0, 0))
        self.database.remove_comment_queue_items(["newer"])
        self.assertEqual(self.database.enqueue_new_comment_videos(), (0, 0))
        self.assertEqual(self.database.enqueue_all_comment_videos(), (1, 1))
        visible = self.database.list_comment_queue()
        self.assertEqual(len(visible), 2)
        self.assertEqual({row["aweme_id"] for row in visible}, {"older", "newer"})
        self.assertEqual(
            {row["video_url"] for row in visible},
            {
                "https://www.douyin.com/video/older",
                "https://www.douyin.com/video/newer",
            },
        )
        self.assertEqual(
            [row["aweme_id"] for row in visible],
            self.database.list_pending_comment_video_ids(),
        )

    def test_comment_queue_resume_prioritizes_paused_video(self) -> None:
        task_id = self.database.create_video_task(None, ["k"], {})
        self.database.save_video_batch(
            task_id, "k", [VideoRecord(aweme_id="first"), VideoRecord(aweme_id="paused")]
        )
        self.database.enqueue_all_comment_videos()
        self.database.update_comment_queue_status("first", "failed", "temporary")
        self.database.update_comment_queue_status("paused", "paused")
        self.assertEqual(
            self.database.list_pending_comment_video_ids(), ["paused", "first"]
        )

    def test_relogin_updates_same_identity(self) -> None:
        profile = AccountProfile(nickname="旧昵称", uid="42", sec_uid="sec-42")
        first_id = self.database.save_login(b"first", profile)
        second_id = self.database.save_login(
            b"second",
            AccountProfile(
                nickname="新昵称",
                uid="42",
                sec_uid="sec-42",
                account_type="personal",
            ),
        )
        self.assertEqual(first_id, second_id)
        self.assertEqual(len(self.database.list_accounts()), 1)
        account = self.database.get_account(first_id)
        self.assertEqual(account.nickname, "新昵称")
        self.assertEqual(account.encrypted_storage_state, b"second")

    def test_video_task_and_global_aweme_deduplication(self) -> None:
        account_id = self.database.create_account(
            "采集账号",
            b"encrypted",
            AccountProfile(nickname="采集账号", uid="100"),
        )
        task_id = self.database.create_video_task(
            account_id,
            ["风景", "旅行"],
            {"mode": "n3", "max_count": 0, "headless": True},
        )
        self.database.mark_video_task_running(task_id)
        first = VideoRecord(
            aweme_id="aweme-1",
            description="第一条",
            nickname="作者",
            uid="uid-1",
            sec_uid="sec-1",
            unique_id="douyin-1",
            short_id="short-1",
            ip_label="北京",
            gender="男",
            age="30",
            recommend_count=8,
            admire_count=2,
        )
        inserted, duplicate = self.database.save_video_batch(task_id, "风景", [first])
        self.assertEqual((inserted, duplicate), (1, 0))
        inserted, duplicate = self.database.save_video_batch(task_id, "旅行", [first])
        self.assertEqual((inserted, duplicate), (0, 1))
        task = self.database.get_video_task(task_id)
        self.assertEqual(task.collected_count, 1)
        self.assertEqual(task.duplicate_count, 1)
        task_results = self.database.list_video_results(task_id)
        self.assertEqual(len(task_results), 1)
        self.assertEqual(set(task_results[0]["keyword"].split(",")), {"风景", "旅行"})
        self.assertEqual(task_results[0]["uid"], "uid-1")
        self.assertEqual(task_results[0]["short_id"], "short-1")
        self.assertEqual(task_results[0]["recommend_count"], 8)

    def test_all_video_task_ids_are_returned_without_pagination(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        expected = {
            self.database.create_video_task(account_id, ["词{}".format(index)], {})
            for index in range(25)
        }
        self.assertEqual(set(self.database.list_video_task_ids()), expected)

    def test_account_usage_window_is_enforced(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        self.assertIsNone(
            self.database.reserve_account_usage(account_id, "keyword_video", 2, 30)
        )
        self.assertIsNone(
            self.database.reserve_account_usage(account_id, "keyword_video", 2, 30)
        )
        self.assertIsNotNone(
            self.database.reserve_account_usage(account_id, "keyword_video", 2, 30)
        )

    def test_available_account_is_selected_and_reserved_automatically(self) -> None:
        first_id = self.database.create_account("账号一", b"state-1")
        second_id = self.database.create_account("账号二", b"state-2")
        self.database.set_session_status(first_id, SessionStatus.EXPIRED)

        selected_id, available_at = self.database.reserve_available_account_usage(
            "keyword_video", 1, 30
        )
        self.assertEqual(selected_id, second_id)
        self.assertIsNone(available_at)

        selected_id, available_at = self.database.reserve_available_account_usage(
            "keyword_video", 1, 30
        )
        self.assertIsNone(selected_id)
        self.assertIsNotNone(available_at)

    def test_empty_success_record_is_recovered_as_failed(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        task_id = self.database.create_video_task(
            account_id, ["没有响应"], {"mode": "n3"}
        )
        self.database.finish_video_task(task_id, "success")

        self.database.initialize()

        task = self.database.get_video_task(task_id)
        self.assertEqual(task.status, "failed")
        self.assertEqual(task.error_message, "未收到搜索数据")

    def test_paused_task_lists_only_keywords_that_need_resume(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        task_id = self.database.create_video_task(
            account_id, ["已完成", "暂停中", "待采集"], {"mode": "n3"}
        )
        self.database.update_video_keyword(task_id, "已完成", "success")
        self.database.update_video_keyword(task_id, "暂停中", "running")
        self.database.finish_video_task(task_id, "paused")

        self.assertEqual(
            self.database.list_unfinished_video_keywords(task_id),
            ["暂停中", "待采集"],
        )

    def test_video_records_can_be_deleted_without_removing_deduplication_data(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        task_id = self.database.create_video_task(account_id, ["风景"], {"mode": "n3"})
        self.database.save_video_batch(
            task_id,
            "风景",
            [VideoRecord(aweme_id="keep-for-deduplication")],
        )

        self.assertEqual(self.database.delete_video_tasks([task_id]), 1)
        self.assertIsNone(self.database.get_video_task(task_id))
        self.assertEqual(self.database.list_video_results(task_id), [])
        self.assertEqual(
            self.database.list_video_results()[0]["aweme_id"],
            "keep-for-deduplication",
        )

    def test_video_results_can_be_removed_from_one_task_only(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        first_task = self.database.create_video_task(account_id, ["甲"], {})
        second_task = self.database.create_video_task(account_id, ["乙"], {})
        video = VideoRecord(aweme_id="shared-video", description="共享视频")
        self.database.save_video_batch(first_task, "甲", [video])
        self.database.save_video_batch(second_task, "乙", [video])

        self.assertEqual(self.database.delete_video_results(first_task, ["shared-video"]), 1)
        self.assertEqual(self.database.list_video_results(first_task), [])
        self.assertEqual(len(self.database.list_video_results(second_task)), 1)
        self.assertEqual(self.database.list_video_results()[0]["aweme_id"], "shared-video")

        self.assertEqual(self.database.delete_video_results(second_task), 1)
        self.assertEqual(self.database.list_video_results(second_task), [])
        self.assertEqual(self.database.list_video_results()[0]["aweme_id"], "shared-video")

    def test_global_video_results_accumulate_across_tasks_and_dedupe(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        plane_task = self.database.create_video_task(account_id, ["飞机"], {})
        ticket_task = self.database.create_video_task(account_id, ["机票"], {})
        self.database.mark_video_task_running(plane_task)
        self.database.mark_video_task_running(ticket_task)
        self.database.save_video_batch(
            plane_task,
            "飞机",
            [VideoRecord(aweme_id="plane-1", description="飞机结果")],
        )
        self.database.save_video_batch(
            ticket_task,
            "机票",
            [
                VideoRecord(aweme_id="ticket-1", description="机票结果"),
                VideoRecord(aweme_id="plane-1", description="飞机结果更新"),
            ],
        )

        rows = self.database.list_video_results()
        self.assertEqual([row["aweme_id"] for row in rows], ["plane-1", "ticket-1"])
        self.assertEqual(rows[0]["description"], "飞机结果更新")
        self.assertEqual(set(rows[0]["keyword"].split(",")), {"飞机", "机票"})
        self.assertEqual(
            self.database.previously_collected_keyword_counts(["飞机", "机票"]),
            {"飞机": 1, "机票": 2},
        )

        self.database.delete_video_tasks([plane_task])
        rows_after_task_delete = self.database.list_video_results()
        self.assertEqual(len(rows_after_task_delete), 2)
        self.assertEqual(
            self.database.previously_collected_keyword_counts(["飞机"]), {"飞机": 1}
        )

    def test_global_result_deletion_is_explicit_and_removes_keyword_associations(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        task_id = self.database.create_video_task(account_id, ["风景"], {})
        self.database.mark_video_task_running(task_id)
        self.database.save_video_batch(
            task_id, "风景", [VideoRecord(aweme_id="delete-me")]
        )

        self.assertEqual(self.database.delete_all_video_results(["delete-me"]), 1)
        self.assertEqual(self.database.list_video_results(), [])
        self.assertEqual(
            self.database.previously_collected_keyword_counts(["风景"]), {"风景": 0}
        )
        self.assertEqual(self.database.delete_all_video_results(), 0)

    def test_previously_used_keyword_with_no_results_is_reported_as_zero(self) -> None:
        account_id = self.database.create_account("账号", b"state")
        task_id = self.database.create_video_task(account_id, ["无结果"], {})
        self.database.mark_video_task_running(task_id)
        self.database.update_video_keyword(task_id, "无结果", "failed", "无视频")

        self.assertEqual(
            self.database.previously_collected_keyword_counts(["无结果", "没查过"]),
            {"无结果": 0},
        )


@unittest.skipUnless(os.name == "nt", "Windows DPAPI test")
class CredentialStoreTests(unittest.TestCase):
    def test_json_round_trip(self) -> None:
        store = CredentialStore()
        source = {
            "cookies": [{"name": "sessionid", "value": "secret"}],
            "origins": [],
        }
        encrypted = store.encrypt_json(source)
        self.assertNotIn(b"secret", encrypted)
        self.assertEqual(store.decrypt_json(encrypted), source)


if __name__ == "__main__":
    unittest.main()

