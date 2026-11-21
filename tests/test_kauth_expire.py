# -*- coding: utf-8 -*-
"""fetch_expire_info 的判定边界：网络失败不能当成「到期」。

背景：界面每 60 秒查一次有效期，只要 ``expired`` 为真就弹「账号已过期」、
注销并退出。原实现把所有 userInfo 失败都判成到期，于是网络一抖就被踢下线。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.config import AppConfig
from dyops.kauth_client import KauthClient


def _client(resp=None, error=None) -> KauthClient:
    client = KauthClient(AppConfig())

    class _Sdk:
        token = "t"

        def userInfo(self):
            if error is not None:
                raise error
            return resp

    client._sdk = _Sdk()
    return client


class FetchExpireInfoTest(unittest.TestCase):
    def test_success_returns_expire_time(self):
        info = _client(SimpleNamespace(
            success=True, serverExpireTime="2026-11-26 12:00:00",
            serverRemainNum=None, serverType="", msg="",
        )).fetch_expire_info()
        self.assertFalse(info.get("expired"))
        self.assertEqual(info["expire_time"], "2026-11-26 12:00:00")

    def test_network_failure_is_not_expired(self):
        info = _client(SimpleNamespace(
            success=False, code=-1, msg="与服务器通讯失败", serverExpireTime="",
        )).fetch_expire_info()
        self.assertFalse(info.get("expired"))
        self.assertIn("network_error", info)

    def test_exception_is_not_expired(self):
        info = _client(error=RuntimeError("timed out")).fetch_expire_info()
        self.assertFalse(info.get("expired"))
        self.assertIn("network_error", info)

    def test_signature_error_is_not_expired(self):
        info = _client(SimpleNamespace(
            success=False, code=1, msg="(签名错误)与服务器通讯失败，请尝试稍后重试！",
        )).fetch_expire_info()
        self.assertFalse(info.get("expired"))
        self.assertIn("network_error", info)

    def test_session_invalid_is_not_expired(self):
        # token 被顶掉/过期属于「会话失效」，重新登录即可；判成到期会误导用户去续费。
        info = _client(SimpleNamespace(
            success=False, code=1050, msg="登录失效,无token",
        )).fetch_expire_info()
        self.assertFalse(info.get("expired"))
        self.assertTrue(info.get("session_invalid"))

    def test_token_gone_is_session_invalid(self):
        info = _client(SimpleNamespace(
            success=False, code=401, msg="登录失效，token不存在或已过期",
        )).fetch_expire_info()
        self.assertFalse(info.get("expired"))
        self.assertTrue(info.get("session_invalid"))

    def test_card_expired_is_expired(self):
        info = _client(SimpleNamespace(
            success=False, code=1004, msg="卡密已过期",
        )).fetch_expire_info()
        self.assertTrue(info.get("expired"))
        self.assertEqual(info["message"], "卡密已过期")


if __name__ == "__main__":
    unittest.main()
