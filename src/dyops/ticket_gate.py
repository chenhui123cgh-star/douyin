"""落库票据的签发与校验。

票据本身只是「某个到期时间 + 一段签名」，作用是让重启后能复用还没过期的
1 小时租约，而不必每次都找 Kauth 取票。校验分两层：

1. 本地 HMAC（``video_ticket.py``）：证明这段到期时间是本程序写的。
   密钥在客户端里，被完整还原后可以重算，所以这一层只挡顺手改库。
2. 服务端签名凭证（``server_voucher.py``）：证明这个账号的卡密到期时间是
   Kauth 签的。签名用商户私钥，客户端只有公钥，因此改不出更晚的到期时间。

两层都过才认这张票。
"""
from __future__ import annotations

from typing import Callable, Optional, Tuple

from . import server_voucher
from .video_ticket import compose_signature, split_signature, ticket_signature, verify_ticket_signature

VOUCHER_SETTING = "kauth.server_voucher"


def build_ticket_gate(config, kauth, database) -> Tuple[Optional[Callable], Optional[Callable]]:
    """按当前配置建出 (signer, verifier)；未接入 Kauth 或没有程序密钥时返回 (None, None)。

    :param config: AppConfig（读 ``kauth_program_secret`` / ``kauth_merchant_public_key``）
    :param kauth: KauthClient（读 ``device_id()`` 与 ``server_voucher``）
    :param database: 用来读写 ``kauth.server_voucher`` 的库对象
    """
    if not (kauth.available() and config.kauth_program_secret):
        return None, None

    secret = config.kauth_program_secret
    device = kauth.device_id()
    public_key = config.kauth_merchant_public_key

    def persist_server_voucher() -> None:
        """把服务端签名凭证落库（DPAPI 保护，换机器解不开）。"""
        try:
            voucher = str(getattr(kauth, "server_voucher", "") or "")
            if not voucher:
                return
            database.set_setting(VOUCHER_SETTING, server_voucher.protect(voucher))
        except Exception:  # noqa: BLE001 - 凭证只是加固，失败不阻断签票
            pass

    def server_backed_expiry_ok(expires_at: float) -> bool:
        """票据到期时间不得超过服务端签过的卡密到期时间。

        没有凭证就不认落库票据：宁可重新取一次票，也不留「删掉凭证行就能续命」
        这个口子。凭证被改、被换机器、验签不过，同样按不通过处理。
        """
        try:
            stored = database.get_setting(VOUCHER_SETTING, "")
        except Exception:  # noqa: BLE001 - 读不到库就别误判成篡改
            return True
        return server_voucher.stored_expiry_ok(stored, public_key, expires_at)

    def sign_ticket(expires_at: float) -> str:
        """优先让服务端签（盐在远程函数里），拿不到就用本地签名兜底。

        两种签名拼在一起存库："远程签名|本地签名"：
        - 离线时用本地段校验（保证断网也能启动）
        - 联网时再用远程段校验（改库伪造远程段过不了）
        """
        persist_server_voucher()
        local = ticket_signature(secret, device, expires_at)
        remote = ""
        if getattr(config, "kauth_remote_ticket", False) and kauth.available():
            try:
                remote = kauth.remote_ticket_sign(device, expires_at)
            except Exception:  # noqa: BLE001 - 远程签不了不影响本地票据
                remote = ""
        return compose_signature(local, remote)

    def verify_ticket(expires_at: float, signature: str) -> bool:
        remote, local = split_signature(signature)
        if not verify_ticket_signature(secret, device, expires_at, local):
            return False
        if not server_backed_expiry_ok(expires_at):
            return False
        if remote and getattr(config, "kauth_remote_ticket", False) and kauth.available():
            try:
                verdict = kauth.remote_ticket_verify(device, expires_at, remote)
            except Exception:  # noqa: BLE001 - 远程不可用时以本地段为准
                verdict = -1
            if verdict == 0:
                return False
        return True

    return sign_ticket, verify_ticket
