"""长任务的登录态自愈：会话失效时静默重登，别让整批目标被停掉。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dyops.kauth_client import (  # noqa: E402
    KauthClient,
    looks_like_session_invalid,
    load_saved_credentials,
    reset_silent_relogin_state,
    with_silent_relogin,
)


class SessionInvalidHintTests(unittest.TestCase):
    def test_expired_session_is_recognised(self):
        self.assertTrue(looks_like_session_invalid("登录已失效，请尝试重新登录"))
        self.assertTrue(looks_like_session_invalid("登录失效，token不存在或已过期"))

    def test_network_and_expiry_are_not_session_issues(self):
        self.assertFalse(looks_like_session_invalid("与服务器通讯失败:502"))
        self.assertFalse(looks_like_session_invalid("账号已过期"))
        self.assertFalse(looks_like_session_invalid(""))


class _Session:
    def __init__(self, success):
        self.success = success
        self.message = "ok" if success else "账号或密码错误"


class SilentReloginTests(unittest.TestCase):
    def setUp(self):
        # 重登冷却在进程内共享，测试之间必须清零，否则后面用例会被前面的冷却挡住。
        reset_silent_relogin_state()

    def test_transient_failure_is_passed_through(self):
        calls = []
        provider = lambda: {"success": False, "transient": True, "message": "与服务器通讯失败:502"}
        wrapped = with_silent_relogin(provider, lambda: calls.append(1) or _Session(True))
        result = wrapped()
        self.assertTrue(result["transient"])
        self.assertEqual(calls, [])

    def test_session_invalid_relogins_and_retries_once(self):
        state = {"n": 0}

        def provider():
            state["n"] += 1
            if state["n"] == 1:
                return {"success": False, "transient": False, "message": "登录已失效，请尝试重新登录"}
            return {"success": True, "lease_seconds": 3600}

        calls = []
        wrapped = with_silent_relogin(provider, lambda: calls.append(1) or _Session(True))
        result = wrapped()
        self.assertTrue(result["success"])
        self.assertEqual(len(calls), 1)

    def test_relogin_failure_keeps_original_error(self):
        provider = lambda: {"success": False, "transient": False, "message": "登录已失效，请尝试重新登录"}
        wrapped = with_silent_relogin(provider, lambda: _Session(False))
        result = wrapped()
        self.assertFalse(result["success"])
        self.assertIn("登录已失效", result["message"])

    def test_repeated_failures_do_not_login_storm(self):
        relogins = []
        provider = lambda: {"success": False, "transient": False, "message": "登录已失效，请尝试重新登录"}
        wrapped = with_silent_relogin(provider, lambda: relogins.append(1) or _Session(False))
        wrapped()
        wrapped()
        wrapped()
        self.assertEqual(len(relogins), 1)  # 冷却期内只试一次

    def test_business_expiry_does_not_trigger_login(self):
        relogins = []
        provider = lambda: {"success": False, "transient": False, "message": "账号已过期"}
        wrapped = with_silent_relogin(provider, lambda: relogins.append(1) or _Session(True))
        wrapped()
        self.assertEqual(relogins, [])

    def test_none_provider_stays_none(self):
        self.assertIsNone(with_silent_relogin(None, lambda: _Session(True)))

    def test_on_relogin_refreshes_access_guard(self):
        """重登后 token 变了，任务级第二道校验的凭据必须跟着换。"""
        state = {"n": 0}
        refreshed = []

        def provider():
            state["n"] += 1
            if state["n"] == 1:
                return {"success": False, "transient": False, "message": "登录已失效，请尝试重新登录"}
            return {"success": True, "lease_seconds": 3600}

        wrapped = with_silent_relogin(
            provider, lambda: _Session(True), on_relogin=lambda: refreshed.append(1)
        )
        result = wrapped()
        self.assertTrue(result["success"])
        self.assertEqual(refreshed, [1])

    def test_on_relogin_error_does_not_break_ticket(self):
        state = {"n": 0}

        def provider():
            state["n"] += 1
            if state["n"] == 1:
                return {"success": False, "transient": False, "message": "登录已失效，请尝试重新登录"}
            return {"success": True, "lease_seconds": 3600}

        def boom():
            raise RuntimeError("界面刷新失败")

        wrapped = with_silent_relogin(provider, lambda: _Session(True), on_relogin=boom)
        self.assertTrue(wrapped()["success"])

    def test_four_providers_failing_together_login_once(self):
        """视频/评论/私信/养号四个 provider 同一轮都失效时只能登一次。"""
        relogins = []

        def make_provider():
            state = {"used": False}

            def provider():
                if not state["used"]:
                    state["used"] = True
                    return {"success": False, "transient": False, "message": "登录已失效，请尝试重新登录"}
                return {"success": True, "lease_seconds": 3600}

            return provider

        wrappers = [
            with_silent_relogin(make_provider(), lambda: relogins.append(1) or _Session(True))
            for _ in range(4)
        ]
        results = [wrapped() for wrapped in wrappers]
        self.assertEqual(len(relogins), 1)
        # 没轮到登录的三个也要靠新 token 重取成功，不能把失败结果原样传下去
        self.assertTrue(all(item.get("success") for item in results))

    def test_no_extra_login_after_someone_else_logged_in(self):
        """冷却期内已经有人登成功，后续 provider 只重取、不再登录。"""
        relogins = []
        token = {"gen": 0}

        def provider_ok_after_relogin():
            return {"success": token["gen"] > 0, "lease_seconds": 3600,
                    "message": "" if token["gen"] else "登录已失效，请尝试重新登录"}

        def relogin():
            token["gen"] += 1
            relogins.append(1)
            return _Session(True)

        wrapped = with_silent_relogin(provider_ok_after_relogin, relogin)
        self.assertTrue(wrapped().get("success"))
        self.assertTrue(wrapped().get("success"))
        self.assertEqual(len(relogins), 1)


class SavedCredentialTests(unittest.TestCase):
    def test_missing_file_means_no_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / ".kauth_cred"
            with patch("dyops.kauth_client.saved_credentials_path", return_value=missing):
                self.assertEqual(load_saved_credentials(), ("", ""))
                client = object.__new__(KauthClient)
                session = client.relogin_saved()
                self.assertFalse(session.success)
                self.assertIn("凭据", session.message)

    def test_saved_credentials_round_trip(self):
        from dyops.security import CredentialStore

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".kauth_cred"
            path.write_bytes(CredentialStore().encrypt_json({"user": "TEST01", "pass": "p@ss"}))
            with patch("dyops.kauth_client.saved_credentials_path", return_value=path):
                self.assertEqual(load_saved_credentials(), ("TEST01", "p@ss"))


if __name__ == "__main__":
    unittest.main()
