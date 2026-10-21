from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.browser import (
    SEARCH_RESPONSE_MARKERS,
    decode_chunked_json,
    has_collected_video_data,
    has_authenticated_session,
    keyword_search_url,
    keyword_collection_end_reason,
    payload_indicates_rate_limit,
    payload_needs_human,
    merge_profiles,
    profile_from_payload,
    profile_from_storage_state,
    video_records_from_payload,
)
from dyops.config import find_edge_executable
from dyops.database import Database
from dyops.models import AccountProfile, SessionStatus, VideoRecord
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


class VideoParserTests(unittest.TestCase):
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

