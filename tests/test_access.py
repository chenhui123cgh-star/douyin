"""运行期授权凭据的单元测试。

背景：启动时那次登录校验只是一个 bool，主界面里原先没有任何任务级校验，
补一处跳转就能让任务跑起来。这里把规则钉住：
凭据必须能对上「当前活着的会话令牌」，伪造的 dataclass 不算数。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.access import AccessGrant, AccessGuard, _digest


class AccessGuardTests(unittest.TestCase):
    def test_valid_session_allows_task(self):
        guard = AccessGuard.issue("user-a", "dev-1", "tok-live", lambda: "tok-live")
        self.assertIsNotNone(guard)
        self.assertEqual(guard.allow(), (True, ""))

    def test_no_session_blocks_task(self):
        guard = AccessGuard.issue("user-a", "dev-1", "tok-live", lambda: "")
        self.assertEqual(guard.allow()[0], False)
        self.assertIn("登录状态已失效", guard.allow()[1])

    def test_token_swapped_blocks_task(self):
        """会话令牌变了（换账号 / 掉线后重登）凭据必须失效。"""
        guard = AccessGuard.issue("user-a", "dev-1", "tok-old", lambda: "tok-new")
        allowed, reason = guard.allow()
        self.assertFalse(allowed)
        self.assertIn("不匹配", reason)

    def test_forged_grant_blocks_task(self):
        """自己造一个 AccessGrant（不知道令牌）不算授权。"""
        forged = AccessGrant(
            user_id="user-a",
            device_id="dev-1",
            token_digest=_digest("user-a", "dev-1", "guess"),
            issued_at=time.time(),
            expires_at=time.time() + 999,
        )
        guard = AccessGuard(forged, lambda: "tok-live")
        self.assertFalse(guard.allow()[0])

    def test_expired_grant_renews_when_session_alive(self):
        """凭据放久了但会话还在：续期放行，不误判为过期。"""
        guard = AccessGuard.issue("user-a", "dev-1", "tok-live", lambda: "tok-live")
        guard._grant = AccessGrant(
            user_id=guard._grant.user_id,
            device_id=guard._grant.device_id,
            token_digest=guard._grant.token_digest,
            issued_at=0.0,
            expires_at=time.time() - 1,
        )
        self.assertEqual(guard.allow(), (True, ""))
        self.assertGreater(guard._grant.expires_at, time.time())

    def test_probe_exception_blocks_task(self):
        def boom():
            raise RuntimeError("sdk gone")

        guard = AccessGuard.issue("user-a", "dev-1", "tok-live", boom)
        self.assertFalse(guard.allow()[0])

    def test_empty_token_issues_nothing(self):
        self.assertIsNone(AccessGuard.issue("user-a", "dev-1", "", lambda: "x"))


if __name__ == "__main__":
    unittest.main()
