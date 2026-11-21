from __future__ import annotations

import hashlib
import hmac
import time
import threading
from typing import Callable, Optional


_TICKET_SALT = "dyops.ticket.v1"


def ticket_signature(secret: str, device_id: str, expires_at: float) -> str:
    """给落库的票据到期时间签名，防止手改数据库续命。

    没有商户密钥时返回空串：源码/开发环境不签名，也不校验。
    """
    if not secret:
        return ""
    key = hashlib.sha256(
        "{}|{}|{}".format(_TICKET_SALT, secret, device_id or "").encode("utf-8")
    ).digest()
    message = "{:.0f}".format(float(expires_at)).encode("ascii")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def compose_signature(local: str, remote: str = "") -> str:
    """把「远程签名」和「本地签名」拼成一段存库：远程|本地。"""
    local = str(local or "")
    remote = str(remote or "")
    return "{}|{}".format(remote, local) if remote else local


def split_signature(text: str):
    """拆回 (远程签名, 本地签名)；老数据（纯本地 hex）远程段为空。"""
    value = str(text or "")
    remote, sep, local = value.rpartition("|")
    if not sep:
        return "", value
    return remote, local


def verify_ticket_signature(
    secret: str,
    device_id: str,
    expires_at: float,
    signature: str,
) -> bool:
    """校验票据签名。

    打包产物必须 fail-closed：拿不到密钥就视为校验失败。
    以前这里「没有密钥 → 通过」，等于把续命钥匙送给破解者（改库/删签名都能过）。
    源码开发环境仍放行，否则本地调试每次都要配密钥。
    """
    expected = ticket_signature(secret, device_id, expires_at)
    if not expected:
        from .config import is_frozen

        return not is_frozen()
    if not signature:
        return False
    return hmac.compare_digest(expected, str(signature))


class VideoTicketLease:
    """Keeps a task within a Kauth authorization lease."""

    def __init__(
        self,
        provider: Callable[[], dict],
        clock=time.monotonic,
        label: str = "视频采集",
        on_lease=None,
    ) -> None:
        self._provider = provider
        self._clock = clock
        self._label = label
        self._on_lease = on_lease
        self._expires_at = 0.0
        self._refresh_at = 0.0
        self._retry_at = 0.0
        self._lock = threading.Lock()

    def start(self) -> Optional[str]:
        with self._lock:
            if self._clock() < self._expires_at:
                return None
            response = self._fetch()
            if not response.get("success"):
                return "{}授权失败：{}".format(
                    self._label, response.get("message") or "未获得有效授权"
                )
            self._set_lease(int(response["lease_seconds"]))
            return None

    def check(self) -> Optional[str]:
        with self._lock:
            now = self._clock()
            if now >= self._expires_at:
                # 长间隔（发送间隔/账号间隔动辄 100 秒以上）会把续期窗口整段错过，
                # 一到点就判「已过期」等于把能续上的任务误杀。这里先补一次续期，
                # 服务器真拒绝（success=False）仍然按过期处理，不会放宽授权。
                response = self._fetch()
                if response.get("success"):
                    self._set_lease(int(response["lease_seconds"]))
                    return None
                if response.get("transient"):
                    # 票据刚到期就碰上 502/断网：这不是「授权没了」，续上只是要再等一会儿。
                    # 以前这里直接返回到期文案，任务会被当场判死（晚间 502 就是这种路径）。
                    return "{}授权票据到期，续期暂时失败：{}；正在等待重试。".format(
                        self._label, response.get("message") or "与服务器通讯失败"
                    )
                return "{}授权票据已过期，任务已暂停；已有结果已保留。".format(self._label)
            if now < self._refresh_at or now < self._retry_at:
                return None

            response = self._fetch()
            if response.get("success"):
                self._set_lease(int(response["lease_seconds"]))
                return None
            if response.get("transient"):
                self._retry_at = min(self._expires_at, now + 15)
                return None
            return "{}授权续期失败：{}；已有结果已保留。".format(
                self._label, response.get("message") or "授权被拒绝"
            )

    def restore(self, remaining_seconds: float) -> bool:
        """Restore a previously issued lease without another remote call."""
        seconds = max(0.0, float(remaining_seconds))
        if seconds <= 0:
            return False
        with self._lock:
            now = self._clock()
            self._expires_at = now + seconds
            self._refresh_at = now + max(0.0, seconds - 60)
            self._retry_at = 0.0
        return True

    def _fetch(self) -> dict:
        try:
            return self._provider() or {}
        except Exception as exc:  # noqa: BLE001 - preserve the current lease on network errors
            return {"success": False, "transient": True, "message": str(exc)}

    def _set_lease(self, lease_seconds: int) -> None:
        now = self._clock()
        self._expires_at = now + lease_seconds
        # Renew once near expiry, leaving a short grace period for network errors.
        self._refresh_at = now + max(1, lease_seconds - 60)
        self._retry_at = 0.0
        if self._on_lease:
            try:
                self._on_lease(lease_seconds)
            except Exception:
                pass
