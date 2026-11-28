# -*- coding: utf-8 -*-
"""服务端签名凭证：只有商户私钥能签发，客户端只能验。"""
from __future__ import annotations

import base64
import hashlib
import sys
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa as crypto_rsa
from rsa.core import encrypt_int
from rsa.transform import bytes2int, int2bytes

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import server_voucher


def _make_keypair():
    """模拟 Kauth 服务器：一把商户私钥 + 对应的公钥 PEM。"""
    private = crypto_rsa.generate_private_key(public_exponent=65537, key_size=1024)
    numbers = private.private_numbers()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return numbers, public_pem


def _server_sign(assertion, numbers) -> str:
    """按服务端的做法签名：md5 做 PKCS#1 v1.5 填充，再用私钥做一次模幂。"""
    digest = hashlib.md5(server_voucher.sign_template(assertion).encode("utf-8")).hexdigest()
    key_len = (numbers.public_numbers.n.bit_length() + 7) // 8
    payload = digest.encode("ascii")
    block = b"\x00\x01" + b"\xff" * (key_len - len(payload) - 3) + b"\x00" + payload
    signed = encrypt_int(bytes2int(block), numbers.d, numbers.public_numbers.n)
    return base64.b64encode(int2bytes(signed)).decode("ascii")


def _assertion(body: str, **overrides):
    item = {
        "url": "/api/consumer/user/userInfo",
        "body": body,
        "nonce": "srv-nonce",
        "time": "1798259584000",
        "code": "200",
        "reqNonce": "cli-nonce",
        "sign": "",
    }
    item.update(overrides)
    return item


class VoucherSignatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.numbers, cls.public_pem = _make_keypair()
        cls.body = '{"userId":"1","serverExpireTime":"2026-12-26 12:33:04"}'

    def _signed(self, body: str = None):
        assertion = _assertion(body or self.body)
        assertion["sign"] = _server_sign(assertion, self.numbers)
        return assertion

    def test_server_signed_passes(self) -> None:
        self.assertTrue(server_voucher.verify(self._signed(), self.public_pem))

    def test_body_tamper_fails(self) -> None:
        """把到期时间改成 2099 年 → 签名对不上。"""
        forged = self._signed(self.body.replace("2026", "2099"))
        forged["body"] = "{}"  # 只留签名，正文换成别的
        self.assertFalse(server_voucher.verify(forged, self.public_pem))

    def test_non_signature_body_change_fails(self) -> None:
        signed = self._signed()
        signed["body"] = signed["body"].replace("2026", "2099")
        self.assertFalse(server_voucher.verify(signed, self.public_pem))

    def test_incomplete_assertion_fails(self) -> None:
        signed = self._signed()
        signed["sign"] = ""
        self.assertFalse(server_voucher.verify(signed, self.public_pem))

    def test_other_key_fails(self) -> None:
        _, other_pem = _make_keypair()
        self.assertFalse(server_voucher.verify(self._signed(), other_pem))

    def test_garbage_does_not_raise(self) -> None:
        self.assertFalse(server_voucher.verify(None, self.public_pem))
        self.assertFalse(server_voucher.verify({"sign": "!!!"}, self.public_pem))
        self.assertFalse(server_voucher.verify(self._signed(), ""))


class VoucherExpiryTests(unittest.TestCase):
    EXPIRES = time.mktime(time.strptime("2026-12-26 12:33:04", "%Y-%m-%d %H:%M:%S"))

    def _signed(self):
        numbers, public_pem = _make_keypair()
        assertion = _assertion('{"serverExpireTime":"2026-12-26 12:33:04"}')
        assertion["sign"] = _server_sign(assertion, numbers)
        return assertion, public_pem

    def test_license_expiry_parsed(self) -> None:
        assertion, _ = self._signed()
        self.assertAlmostEqual(server_voucher.license_expiry(assertion), self.EXPIRES, delta=1)

    def test_within_licence(self) -> None:
        assertion, _ = self._signed()
        self.assertTrue(server_voucher.expires_within(assertion, self.EXPIRES - 3600))
        self.assertTrue(server_voucher.expires_within(assertion, self.EXPIRES))

    def test_beyond_licence_rejected(self) -> None:
        assertion, _ = self._signed()
        self.assertFalse(server_voucher.expires_within(assertion, self.EXPIRES + 86400 * 30))

    def test_missing_expiry_allows(self) -> None:
        """服务端没给到期时间时不做上限推断，交给本地 HMAC 与租约。"""
        self.assertTrue(server_voucher.expires_within({"body": "{}"}, time.time()))

    def test_expired_licence_voucher_cannot_extend(self) -> None:
        """已经过期的卡密：凭证照样能验签，但算出来的上限是过去，续不了命。"""
        numbers, public_pem = _make_keypair()
        assertion = _assertion('{"serverExpireTime":"2000-01-01 00:00:00"}')
        assertion["sign"] = _server_sign(assertion, numbers)
        self.assertTrue(server_voucher.verify(assertion, public_pem))
        self.assertFalse(server_voucher.expires_within(assertion, time.time()))
        stored = server_voucher.protect(server_voucher.pack(assertion))
        self.assertFalse(server_voucher.stored_expiry_ok(stored, public_pem, time.time()))


class VoucherStorageTests(unittest.TestCase):
    """落库形态：pack/unpack + DPAPI 包装 + 篡改/缺失一律拒绝。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.numbers, cls.public_pem = _make_keypair()
        assertion = _assertion('{"serverExpireTime":"2026-12-26 12:33:04"}')
        assertion["sign"] = _server_sign(assertion, cls.numbers)
        cls.assertion = assertion
        cls.expiry = time.mktime(time.strptime("2026-12-26 12:33:04", "%Y-%m-%d %H:%M:%S"))

    def test_pack_roundtrip(self) -> None:
        packed = server_voucher.pack(self.assertion)
        self.assertTrue(packed.startswith("sv1:"))
        self.assertEqual(server_voucher.unpack(packed), {k: str(self.assertion[k]) for k in server_voucher._FIELDS})

    def test_unpack_rejects_garbage(self) -> None:
        self.assertIsNone(server_voucher.unpack(""))
        self.assertIsNone(server_voucher.unpack("sv1:not-base64!!"))
        self.assertIsNone(server_voucher.unpack("plain-json"))

    def test_missing_voucher_denies(self) -> None:
        """没有凭证就不认落库票据：堵住「删掉凭证行再改到期时间」。"""
        self.assertFalse(
            server_voucher.stored_expiry_ok("", self.public_pem, self.expiry - 60)
        )

    def test_stored_roundtrip_allows_normal_expiry(self) -> None:
        stored = server_voucher.protect(server_voucher.pack(self.assertion))
        self.assertTrue(stored.startswith("dp1:"))
        self.assertTrue(
            server_voucher.stored_expiry_ok(stored, self.public_pem, self.expiry - 60)
        )

    def test_stored_rejects_far_expiry(self) -> None:
        stored = server_voucher.protect(server_voucher.pack(self.assertion))
        self.assertFalse(
            server_voucher.stored_expiry_ok(stored, self.public_pem, self.expiry + 86400 * 365)
        )

    def test_stored_rejects_replaced_content(self) -> None:
        self.assertFalse(
            server_voucher.stored_expiry_ok("dp1:QUJDREVG", self.public_pem, self.expiry)
        )


class TicketGateTests(unittest.TestCase):
    """票据闸门：本地 HMAC + 服务端凭证，两层都过才认。"""

    SECRET = "0123456789abcdef"
    DEVICE = "device-abc"

    @classmethod
    def setUpClass(cls) -> None:
        cls.numbers, cls.public_pem = _make_keypair()
        assertion = _assertion('{"serverExpireTime":"2026-12-26 12:33:04"}')
        assertion["sign"] = _server_sign(assertion, cls.numbers)
        cls.voucher = server_voucher.pack(assertion)
        cls.expiry = time.mktime(time.strptime("2026-12-26 12:33:04", "%Y-%m-%d %H:%M:%S"))

    def _build(self):
        from dyops.ticket_gate import build_ticket_gate

        secret, device, voucher, public_pem = (
            self.SECRET,
            self.DEVICE,
            self.voucher,
            self.public_pem,
        )

        class _Config:
            kauth_program_secret = secret
            kauth_merchant_public_key = public_pem
            kauth_remote_ticket = False

        class _Kauth:
            server_voucher = voucher

            def available(self):
                return True

            def device_id(self):
                return device

            def remote_ticket_sign(self, device_id, expires_at):
                return ""

            def remote_ticket_verify(self, device_id, expires_at, signature):
                return -1

        class _Db:
            def __init__(self):
                self.values = {}

            def get_setting(self, key, default=""):
                return self.values.get(key, default)

            def set_setting(self, key, value):
                self.values[key] = value

        db = _Db()
        signer, verifier = build_ticket_gate(_Config(), _Kauth(), db)
        return signer, verifier, db

    def test_no_gate_without_secret(self) -> None:
        from dyops.ticket_gate import build_ticket_gate

        class _Config:
            kauth_program_secret = ""
            kauth_merchant_public_key = ""
            kauth_remote_ticket = False

        class _Kauth:
            def available(self):
                return True

        signer, verifier = build_ticket_gate(_Config(), _Kauth(), None)
        self.assertIsNone(signer)
        self.assertIsNone(verifier)

    def test_normal_ticket_passes_and_voucher_persisted(self) -> None:
        signer, verifier, db = self._build()
        now = time.time()
        self.assertTrue(verifier(now + 3600, signer(now + 3600)))
        self.assertTrue(db.values.get("kauth.server_voucher", "").startswith("dp1:"))

    def test_forged_far_expiry_rejected(self) -> None:
        from dyops.video_ticket import ticket_signature

        signer, verifier, _ = self._build()
        now = time.time()
        signer(now + 3600)  # 先让凭证落库
        forged = ticket_signature(self.SECRET, self.DEVICE, now + 86400 * 3650)
        self.assertFalse(verifier(now + 86400 * 3650, forged))

    def test_deleted_voucher_rejected(self) -> None:
        from dyops.video_ticket import ticket_signature

        signer, verifier, db = self._build()
        now = time.time()
        signer(now + 3600)
        db.values["kauth.server_voucher"] = ""
        forged = ticket_signature(self.SECRET, self.DEVICE, now + 3600)
        self.assertFalse(verifier(now + 3600, forged))

    def test_wrong_local_signature_rejected(self) -> None:
        from dyops.video_ticket import ticket_signature

        signer, verifier, _ = self._build()
        now = time.time()
        signer(now + 3600)
        other = ticket_signature("ffffffffffffffff", self.DEVICE, now + 3600)
        self.assertFalse(verifier(now + 3600, other))


if __name__ == "__main__":
    unittest.main()
