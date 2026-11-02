"""运行期授权凭据。

启动时那一次登录校验只是一个 bool，补一处跳转就过了。这里补第二道：
任务真正启动前，再核一次「当前 Kauth 会话是否还活着」。

设计要点（不要改成"存一个 bool 就返回"）：
- 凭据不落盘，进程重启即失效，必须重新登录；
- 核对时必须现场向 Kauth 会话取令牌，凭据本身不足以自证；
- 会话还活着但凭据过期时自动续期，避免长时间开着的窗口被误判。
"""
from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass, replace
from typing import Callable, Optional, Tuple

_SALT = "dyops.access.v1"
DEFAULT_TTL_SECONDS = 6 * 3600


def _digest(user_id: str, device_id: str, token: str) -> str:
    raw = "|".join((_SALT, user_id or "", device_id or "", token or ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AccessGrant:
    """登录成功后签发的运行期凭据。"""

    user_id: str
    device_id: str
    token_digest: str
    issued_at: float
    expires_at: float


class AccessGuard:
    """任务启动前的二次核对。

    :param grant: 登录时签发的凭据
    :param probe: 回调，返回当前活着的会话令牌（未登录返回空串）
    """

    def __init__(self, grant: AccessGrant, probe: Callable[[], str], ttl: float = DEFAULT_TTL_SECONDS) -> None:
        self._grant = grant
        self._probe = probe
        self._ttl = float(ttl)

    @classmethod
    def issue(
        cls,
        user_id: str,
        device_id: str,
        token: str,
        probe: Callable[[], str],
        ttl: float = DEFAULT_TTL_SECONDS,
    ) -> Optional["AccessGuard"]:
        """令牌为空（未登录）时返回 None，调用方据此判定未授权。"""
        if not token:
            return None
        now = time.time()
        grant = AccessGrant(
            user_id=user_id or "",
            device_id=device_id or "",
            token_digest=_digest(user_id, device_id, token),
            issued_at=now,
            expires_at=now + float(ttl),
        )
        return cls(grant, probe, ttl)

    @property
    def user_id(self) -> str:
        return self._grant.user_id

    def allow(self) -> Tuple[bool, str]:
        """允许启动任务返回 (True, "")，否则返回 (False, 原因)。"""
        try:
            token = self._probe() or ""
        except Exception:  # noqa: BLE001 - 探测失败按未授权处理
            token = ""
        if not token:
            return False, "登录状态已失效，请重新登录后再试"
        current = _digest(self._grant.user_id, self._grant.device_id, token)
        if not hmac.compare_digest(current, self._grant.token_digest):
            return False, "授权信息不匹配，请重新登录"
        if time.time() > self._grant.expires_at:
            # 会话仍然有效，只是凭据放久了：续期，不打断使用
            self._grant = replace(self._grant, expires_at=time.time() + self._ttl)
        return True, ""
