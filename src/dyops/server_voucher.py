"""服务端签发的授权凭证（离线可验、不可篡改、客户端伪造不出）。

依据：Kauth 的每个响应体都带 ``ka-sign`` —— 服务端用商户私钥对
``url + 解密后的 data + ka-nonce + ka-time + code + requestNonce`` 的 MD5 做私钥运算，
客户端用内置商户公钥重算比对（见 ``kauth.py::__verify_server_signature``）。

商户私钥只存在于 Kauth 服务器。所以即使破解者把 ``program_secret``、本地票据密钥
全部还原，也无法造出一段能通过公钥校验的**新**凭证：

- 本地 HMAC 只能证明「这段到期时间是本程序写的」，密钥泄露后可伪造；
- 本模块的凭证证明「这段到期时间是 Kauth 签的」，没有私钥就无法伪造。

因此落库票据的到期时间一旦超过凭证里的卡密到期时间，就判定为篡改。
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime
from typing import Optional

from .kauth import RSACryptoCompatible

VOUCHER_VERSION = 1
_PREFIX = "sv1:"

_FIELDS = ("url", "body", "nonce", "time", "code", "reqNonce", "sign")

# 服务端返回的到期时间可能出现在这些字段里，按优先级取第一个能解析的。
_EXPIRE_KEYS = (
    "serverExpireTime",
    "expireTime",
    "expire_time",
    "endTime",
    "end_time",
    "vipExpireTime",
)

_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


def public_key_pem(raw: str) -> str:
    """把配置里那段裸 base64 公钥补成 PEM（与 KauthConfig 的拼法一致）。"""
    text = (raw or "").strip()
    if "BEGIN PUBLIC KEY" in text:
        return text
    return "-----BEGIN PUBLIC KEY-----\n{}\n-----END PUBLIC KEY-----".format(text)


def sign_template(assertion: dict) -> str:
    """与 ``kauth.py`` 里验签用的模板逐字符一致，改动这里等于让所有旧凭证失效。"""
    return (
        "url:{url}\nbody:{body}\nnonce:{nonce}\ntime:{time}\ncode:{code}\nrequestNonce:{reqNonce}".format(
            url=assertion.get("url", ""),
            body=assertion.get("body", ""),
            nonce=assertion.get("nonce", ""),
            time=assertion.get("time", ""),
            code=assertion.get("code", ""),
            reqNonce=assertion.get("reqNonce", ""),
        )
    )


def is_complete(assertion: object) -> bool:
    if not isinstance(assertion, dict):
        return False
    return all(str(assertion.get(field) or "") for field in _FIELDS)


def verify(assertion: object, merchant_public_key: str) -> bool:
    """用商户公钥校验凭证。任何异常都按「不通过」处理（fail-closed）。"""
    if not is_complete(assertion):
        return False
    try:
        expected = hashlib.md5(sign_template(assertion).encode("utf-8")).hexdigest()
        decrypted = RSACryptoCompatible().decrypt_with_public_key(
            str(assertion["sign"]), public_key_pem(merchant_public_key)
        )
        return decrypted.strip().lower() == expected.strip().lower()
    except Exception:  # noqa: BLE001 - 格式/长度/填充异常一律视为伪造
        return False


def pack(assertion: object) -> str:
    """序列化成可落库的短字符串（紧凑 JSON + base64）。"""
    if not is_complete(assertion):
        return ""
    raw = json.dumps(
        {field: str(assertion[field]) for field in _FIELDS},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return _PREFIX + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def unpack(text: object) -> Optional[dict]:
    value = str(text or "").strip()
    if not value.startswith(_PREFIX):
        return None
    try:
        raw = base64.b64decode(value[len(_PREFIX):].encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return payload if is_complete(payload) else None


def _parse_time(value: object) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    # 纯数字（秒/毫秒时间戳）也接受
    if text.isdigit():
        number = float(text)
        return number / 1000.0 if number > 10_000_000_000 else number
    head = text[:19] if len(text) >= 19 else text
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(head, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def _find_expire(payload: object, depth: int = 0) -> float:
    if depth > 4:
        return 0.0
    if isinstance(payload, dict):
        for key in _EXPIRE_KEYS:
            if key in payload:
                stamp = _parse_time(payload[key])
                if stamp > 0:
                    return stamp
        for value in payload.values():
            stamp = _find_expire(value, depth + 1)
            if stamp > 0:
                return stamp
    elif isinstance(payload, list):
        for value in payload:
            stamp = _find_expire(value, depth + 1)
            if stamp > 0:
                return stamp
    return 0.0


def license_expiry(assertion: object) -> float:
    """从凭证正文里取出卡密到期时间（epoch 秒）；取不到返回 0.0。"""
    if not isinstance(assertion, dict):
        return 0.0
    body = assertion.get("body")
    if not body:
        return 0.0
    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        return 0.0
    return _find_expire(payload)


def expires_within(assertion: object, target: float, skew_seconds: float = 86400.0) -> bool:
    """``target`` 是否落在凭证允许的时间范围内。

    凭证取不到到期时间时返回 True（旧账号/字段变动不该把人锁在门外），
    此时仍受本地 HMAC 与远程租约约束。
    """
    limit = license_expiry(assertion)
    if limit <= 0:
        return True
    return float(target) <= limit + float(skew_seconds)


def stored_expiry_ok(
    stored: str,
    merchant_public_key: str,
    expires_at: float,
    skew_seconds: float = 86400.0,
) -> bool:
    """校验「落库的凭证」是否允许这个到期时间。

    没有凭证直接 False：宁可重新取一次票，也不留「删掉凭证就能续命」的口子。
    """
    if not stored:
        return False
    assertion = unpack(unprotect(stored))
    if assertion is None:
        return False
    if not verify(assertion, merchant_public_key):
        return False
    return expires_within(assertion, expires_at, skew_seconds)


_PROTECTED_PREFIX = "dp1:"
_PLAIN_PREFIX = "pl1:"


def protect(text: str) -> str:
    """DPAPI 加密后转 base64：换机器/换用户复制数据目录解不开。

    DPAPI 不可用时退回 ``pl1:`` 明文段 —— 凭证本身有 RSA 签名，明文存也不会被改，
    只是少了「换机器解不开」这一层。
    """
    if not text:
        return ""
    try:
        from .security import CredentialStore

        blob = CredentialStore().protect(str(text).encode("utf-8"))
        return _PROTECTED_PREFIX + base64.b64encode(blob).decode("ascii")
    except Exception:  # noqa: BLE001 - 加密不可用时退回明文，仍受 RSA 验签保护
        return _PLAIN_PREFIX + base64.b64encode(str(text).encode("utf-8")).decode("ascii")


def unprotect(text: str) -> str:
    value = str(text or "").strip()
    if not value:
        return ""
    try:
        if value.startswith(_PLAIN_PREFIX):
            return base64.b64decode(value[len(_PLAIN_PREFIX):].encode("ascii")).decode("utf-8")
        if not value.startswith(_PROTECTED_PREFIX):
            return ""
        from .security import CredentialStore

        raw = base64.b64decode(value[len(_PROTECTED_PREFIX):].encode("ascii"))
        return CredentialStore().unprotect(raw).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""
