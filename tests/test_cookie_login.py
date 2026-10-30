"""Cookie 导入 / 复制相关测试（纯函数，不启动浏览器）。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.browser import (
    cookie_string_from_storage_state,
    page_shows_logged_out,
    describe_cookie_string,
    essential_cookie_string_from_storage_state,
    has_authenticated_session,
    parse_cookie_string,
    storage_state_from_cookie_string,
    AccountProfile,
    ProfileCollector,
)


class ParseCookieStringTests(unittest.TestCase):
    def test_semicolon_separated(self) -> None:
        pairs = parse_cookie_string("sessionid=abc; sid_tt=def; uid_tt=ghi")
        self.assertEqual(
            pairs,
            [
                {"name": "sessionid", "value": "abc"},
                {"name": "sid_tt", "value": "def"},
                {"name": "uid_tt", "value": "ghi"},
            ],
        )

    def test_value_with_equals_is_kept_whole(self) -> None:
        """Cookie 值里可能有 `=`（base64），只能按第一个 = 切。"""
        pairs = parse_cookie_string("sessionid=abc==; ttwid=x1y2")
        self.assertEqual(pairs[0]["value"], "abc==")

    def test_multiline_and_cookie_prefix(self) -> None:
        text = "Cookie: sessionid=abc; path=/\nsid_tt=def\n\n"
        pairs = parse_cookie_string(text)
        self.assertEqual([p["name"] for p in pairs], ["sessionid", "sid_tt"])

    def test_attributes_are_dropped(self) -> None:
        pairs = parse_cookie_string(
            "sessionid=abc; Path=/; Domain=.douyin.com; Secure; HttpOnly; SameSite=Lax"
        )
        self.assertEqual(pairs, [{"name": "sessionid", "value": "abc"}])

    def test_duplicate_names_keep_first(self) -> None:
        pairs = parse_cookie_string("a=1; a=2")
        self.assertEqual(pairs, [{"name": "a", "value": "1"}])

    def test_quotes_are_stripped(self) -> None:
        pairs = parse_cookie_string('sessionid="abc"')
        self.assertEqual(pairs[0]["value"], "abc")

    def test_empty_text(self) -> None:
        self.assertEqual(parse_cookie_string(""), [])
        self.assertEqual(parse_cookie_string("   \n\n "), [])


class StorageStateTests(unittest.TestCase):
    def test_builds_douyin_cookies(self) -> None:
        state = storage_state_from_cookie_string("sessionid=abc; sid_tt=def")
        self.assertEqual(len(state["cookies"]), 2)
        first = state["cookies"][0]
        self.assertEqual(first["domain"], ".douyin.com")
        self.assertEqual(first["path"], "/")
        self.assertEqual(state["origins"], [])

    def test_imported_cookie_counts_as_logged_in(self) -> None:
        state = storage_state_from_cookie_string("sessionid=abc")
        self.assertTrue(has_authenticated_session(state["cookies"]))

    def test_non_session_cookie_is_not_logged_in(self) -> None:
        state = storage_state_from_cookie_string("ttwid=abc; passport_csrf_token=xyz")
        self.assertFalse(has_authenticated_session(state["cookies"]))

    def test_round_trip(self) -> None:
        text = "sessionid=abc; sid_tt=def; uid_tt=ghi"
        state = storage_state_from_cookie_string(text)
        self.assertEqual(cookie_string_from_storage_state(state), text)

    def test_export_skips_empty_names(self) -> None:
        state = {"cookies": [{"name": "", "value": "x"}, {"name": "a", "value": "1"}]}
        self.assertEqual(cookie_string_from_storage_state(state), "a=1")

    def test_export_handles_none(self) -> None:
        self.assertEqual(cookie_string_from_storage_state(None), "")


class EssentialCookieTests(unittest.TestCase):
    """关键 Cookie 视图，对标挖客云导出时的「关键项 / 全部项」切换。

    关键项 = sessionid / sessionid_ss / sid_guard / sid_tt / uid_tt / uid_tt_ss。
    这 6 项就够在新环境恢复登录，串比全部项短一个数量级，手工粘贴不易截断。
    """

    def test_only_essential_names_in_fixed_order(self) -> None:
        state = storage_state_from_cookie_string(
            "ttwid=t1; sessionid=s1; sid_guard=g1; uid_tt=u1; "
            "passport_csrf_token=c1; sid_tt=st1; sessionid_ss=s2; uid_tt_ss=u2"
        )
        text = essential_cookie_string_from_storage_state(state)
        self.assertEqual(
            text,
            "sessionid=s1; sessionid_ss=s2; sid_guard=g1; sid_tt=st1; uid_tt=u1; uid_tt_ss=u2",
        )
        # 与全部项相比确实更短，且不含追踪类 Cookie
        self.assertNotIn("ttwid", text)
        self.assertLess(len(text), len(cookie_string_from_storage_state(state)))

    def test_missing_essential_names_are_skipped(self) -> None:
        state = storage_state_from_cookie_string("sessionid=only")
        self.assertEqual(essential_cookie_string_from_storage_state(state), "sessionid=only")

    def test_empty_state_returns_empty(self) -> None:
        self.assertEqual(essential_cookie_string_from_storage_state(None), "")
        self.assertEqual(essential_cookie_string_from_storage_state({"cookies": []}), "")

    def test_sid_guard_alone_counts_as_logged_in(self) -> None:
        """有的导出只带 sid_guard 不带 sessionid（挖客云的判定口径）。"""
        state = storage_state_from_cookie_string("sid_guard=g1; ttwid=t1")
        self.assertTrue(has_authenticated_session(state["cookies"]))

    def test_describe_reports_missing_essentials(self) -> None:
        info = describe_cookie_string("sessionid=s1; ttwid=t1")
        self.assertEqual(info["count"], 2)
        self.assertEqual(info["essential"], ["sessionid"])
        self.assertTrue(info["has_login"])
        self.assertIn("sid_guard", info["missing"])

    def test_describe_flags_cookie_without_login(self) -> None:
        """只粘 ttwid 这类追踪 Cookie 时，导入前就该说清「多半登不上」。"""
        info = describe_cookie_string("ttwid=t1; passport_csrf_token=c1")
        self.assertFalse(info["has_login"])
        self.assertEqual(info["essential"], [])


class ReloginGuardTests(unittest.TestCase):
    """CK 重登必须确认「这份 Cookie 属于同一个号」。"""

    def _service(self):
        from dyops.browser import EdgeBrowserService
        from dyops.config import AppConfig

        return EdgeBrowserService(AppConfig())

    def _fake_validate(self, sec_uid: str, nickname: str):
        from dyops.models import AccountProfile, SessionCheckResult, SessionStatus

        return SessionCheckResult(
            status=SessionStatus.VALID,
            message="ok",
            storage_state=storage_state_from_cookie_string("sessionid=abc"),
            current_url="https://www.douyin.com/",
            profile=AccountProfile(nickname=nickname, sec_uid=sec_uid),
        )

    def test_same_account_is_accepted(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from dyops.browser import EdgeBrowserService

        account = SimpleNamespace(sec_uid="SEC_A", uid="", display_name="老号")
        with patch.object(
            EdgeBrowserService, "validate_session", return_value=self._fake_validate("SEC_A", "老号")
        ):
            session = self._service().import_cookie_session(
                "sessionid=abc", None, lambda _m: None, expect=account
            )
        self.assertEqual(session.profile.sec_uid, "SEC_A")

    def test_other_account_is_rejected(self) -> None:
        """粘错号必须拦住：否则这个账号之后的发送都会用别人的身份。"""
        from types import SimpleNamespace
        from unittest.mock import patch

        from dyops.browser import EdgeBrowserService

        account = SimpleNamespace(sec_uid="SEC_A", uid="", display_name="老号")
        with patch.object(
            EdgeBrowserService, "validate_session", return_value=self._fake_validate("SEC_B", "另一个号")
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self._service().import_cookie_session(
                    "sessionid=abc", None, lambda _m: None, expect=account
                )
        self.assertIn("另一个账号", str(ctx.exception))

    def test_account_without_identity_skips_check(self) -> None:
        """本地还没记下 sec_uid 的账号不做比对，避免直接锁死。"""
        from types import SimpleNamespace
        from unittest.mock import patch

        from dyops.browser import EdgeBrowserService

        account = SimpleNamespace(sec_uid="", uid="", display_name="新号")
        with patch.object(
            EdgeBrowserService, "validate_session", return_value=self._fake_validate("SEC_X", "某号")
        ):
            session = self._service().import_cookie_session(
                "sessionid=abc", None, lambda _m: None, expect=account
            )
        self.assertEqual(session.profile.sec_uid, "SEC_X")


class StoredIdentityIsNotProofTests(unittest.TestCase):
    """本地存档里的 sec_uid 不能当作「现在仍登录」的证据。

    2026-10-30 真机：账号「云旅国际机票」的会话早就失效了，搜索页直接弹
    「登录后即可搜索更多精彩视频」的扫码框，接口一个都没发出去；但它的
    storage_state 里还存着 sec_uid，于是 has_identity 恒真，校验一路判 valid，
    采集 0 条却不报错。下面这条锁住「存档 vs 本次抓到的」这条分界。
    """

    def test_stored_profile_does_not_become_observed(self) -> None:
        collector = ProfileCollector("SEC_STORED")
        collector.merge(AccountProfile(nickname="云旅国际机票", sec_uid="SEC_STORED"))
        # 用于显示的合并结果仍然有身份（界面/日志能显示昵称）
        self.assertTrue(collector.profile.has_identity)
        # 但「本次真的登录着」的证据必须为空
        self.assertFalse(collector.observed.has_identity)

    def test_response_profile_counts_as_observed(self) -> None:
        class _Response:
            ok = True
            url = "https://www.douyin.com/aweme/v1/web/user/profile/self/"

            def json(self):
                return {"user": {"uid": "1234567890", "sec_uid": "SEC_LIVE", "nickname": "胖子与瘦子"}}

        collector = ProfileCollector("SEC_LIVE")
        collector.observe(_Response())
        self.assertTrue(collector.observed.has_identity)
        self.assertEqual(collector.observed.uid, "1234567890")


class LoggedOutSignalTests(unittest.TestCase):
    """「页面上还有登录按钮」是唯一可靠的未登录证据。

    2026-10-30 实测：匿名会话和「随便编一个 sessionid」的会话，抖音首页表现一模一样，
    旧判定只看 cookie 里有没有 sessionid 这个名字，于是**假 Cookie 也能过校验**，
    被存成「有效账号」，之后所有任务都白跑（真实复现见 docs/开发文档.md）。
    """

    class _Btn:
        def __init__(self, visible=True):
            self._visible = visible

        def is_visible(self):
            return self._visible

    class _Coll:
        def __init__(self, count, visible=True):
            self._count = count
            self._visible = visible

        def count(self):
            return self._count

        def nth(self, index):
            return LoggedOutSignalTests._Btn(self._visible)

    class _Page:
        def __init__(self, login_count=0, visible=True, closed=False, raises=False):
            self._login_count = login_count
            self._visible = visible
            self._closed = closed
            self._raises = raises

        def is_closed(self):
            return self._closed

        def get_by_role(self, role, name=None, exact=False):
            if self._raises:
                raise RuntimeError("page crashed")
            return LoggedOutSignalTests._Coll(self._login_count, self._visible)

        def locator(self, selector):
            return LoggedOutSignalTests._Coll(0)

    def test_visible_login_button_means_logged_out(self):
        self.assertTrue(page_shows_logged_out(self._Page(login_count=1)))

    def test_no_login_button_does_not_claim_logged_out(self):
        self.assertFalse(page_shows_logged_out(self._Page(login_count=0)))

    def test_hidden_login_button_is_not_evidence(self):
        """按钮存在但不可见（被 CSS 藏起来）不算未登录证据。"""
        self.assertFalse(page_shows_logged_out(self._Page(login_count=1, visible=False)))

    def test_closed_page_is_not_evidence(self):
        self.assertFalse(page_shows_logged_out(self._Page(login_count=1, closed=True)))

    def test_probe_failure_is_not_evidence(self):
        """探测本身出错时不能反过来说「未登录」——那会把有效会话判死。"""
        self.assertFalse(page_shows_logged_out(self._Page(raises=True)))


class ImportCookieSessionTests(unittest.TestCase):
    """导入流程：解析 → 校验 → 回填，校验不过不能入库。"""

    def test_valid_cookie_returns_session(self) -> None:
        from unittest.mock import patch

        from dyops.browser import EdgeBrowserService
        from dyops.config import AppConfig
        from dyops.models import AccountProfile, SessionCheckResult, SessionStatus

        service = EdgeBrowserService(AppConfig())
        fake = SessionCheckResult(
            status=SessionStatus.VALID,
            message="ok",
            storage_state=storage_state_from_cookie_string("sessionid=abc; sid_tt=def"),
            current_url="https://www.douyin.com/",
            profile=AccountProfile(nickname="测试号", sec_uid="MS4wLjABAAAA"),
        )
        logs = []
        with patch.object(EdgeBrowserService, "validate_session", return_value=fake):
            session = service.import_cookie_session("sessionid=abc; sid_tt=def", None, logs.append)
        self.assertEqual(session.cookie_count, 2)
        self.assertEqual(session.profile.nickname, "测试号")
        self.assertTrue(any("Cookie 有效" in line for line in logs))

    def test_expired_cookie_raises(self) -> None:
        from unittest.mock import patch

        from dyops.browser import EdgeBrowserService
        from dyops.config import AppConfig
        from dyops.models import SessionCheckResult, SessionStatus

        service = EdgeBrowserService(AppConfig())
        fake = SessionCheckResult(status=SessionStatus.EXPIRED, message="未检测到有效登录会话")
        with patch.object(EdgeBrowserService, "validate_session", return_value=fake):
            with self.assertRaises(RuntimeError) as ctx:
                service.import_cookie_session("sessionid=abc", None, lambda _m: None)
        self.assertIn("Cookie 不可用", str(ctx.exception))

    def test_empty_text_raises_before_browser(self) -> None:
        from unittest.mock import patch

        from dyops.browser import EdgeBrowserService
        from dyops.config import AppConfig

        service = EdgeBrowserService(AppConfig())
        with patch.object(EdgeBrowserService, "validate_session") as mocked:
            with self.assertRaises(ValueError):
                service.import_cookie_session("   ", None, lambda _m: None)
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
