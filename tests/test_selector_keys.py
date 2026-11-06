"""选择器表装载与查表的单元测试。

钉住三件事：
1. 源码环境能用明文表（开发不受影响）；
2. 打包环境只能用远程密钥解密文，密钥不对就解不开；
3. 解不开时查表返回「永不匹配」的选择器，而不是抛异常或回退到明文。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import selector_keys as sk

TEST_KEY = "a" * 64


def _encrypt(rows: dict, key_hex: str) -> str:
    from Crypto.Cipher import AES

    key = hashlib.sha256(bytes.fromhex(key_hex)).digest()
    nonce = b"\x00" * 12
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ct, tag = cipher.encrypt_and_digest(
        json.dumps(rows, ensure_ascii=False).encode("utf-8")
    )
    return base64.b64encode(nonce + tag + ct).decode("ascii")


class LoadTests(unittest.TestCase):
    def tearDown(self):
        sk.reset()

    def test_plain_loads_in_source_tree(self):
        self.assertTrue(sk.install_plain())
        self.assertEqual(sk.status(), "plain")
        self.assertGreater(len(sk.sel("pm.send_btn")), 0)
        self.assertNotEqual(sk.sel("pm.send_btn"), sk.UNAVAILABLE)
        self.assertEqual(sk.sel("cl.comment_icon"), "[data-e2e='comment-icon']")
        self.assertEqual(sk.sel("nu.like_1"), "[data-e2e='video-player-like']")

    def test_cipher_roundtrip(self):
        rows = {"pm.dialog": "[data-e2e='im-dialog']", "pm.row": "[data-e2e='conversation-item']"}
        blob = _encrypt(rows, TEST_KEY)
        with mock.patch.object(sk, "_cipher_blobs", return_value={"private_message": blob}):
            self.assertTrue(sk.install(TEST_KEY))
        self.assertEqual(sk.status(), "cipher")
        self.assertEqual(sk.sel("pm.dialog"), "[data-e2e='im-dialog']")
        self.assertEqual(sk.sel("pm.row"), "[data-e2e='conversation-item']")
        # 关键项只认服务端下发，不读本地密文
        self.assertEqual(sk.sel("pm.send_btn"), sk.UNAVAILABLE)
        self.assertEqual(sk.install_remote({"pm.send_btn": ".x-send"}), 1)
        self.assertEqual(sk.sel("pm.send_btn"), ".x-send")

    def test_cipher_routes_collect_and_nurture_aliases(self):
        blobs = {
            "collect": _encrypt({"cl.comment_icon": ".comment"}, TEST_KEY),
            "nurture": _encrypt({"nu.like_1": ".like"}, TEST_KEY),
        }
        with mock.patch.object(sk, "_cipher_blobs", return_value=blobs):
            self.assertTrue(sk.install(TEST_KEY))
        self.assertEqual(sk.sel("cl.comment_icon"), ".comment")
        self.assertEqual(sk.sel("nu.like_1"), ".like")

    def test_wrong_key_yields_unavailable(self):
        rows = {"pm.send_btn": ".x-send"}
        blob = _encrypt(rows, TEST_KEY)
        with mock.patch.object(sk, "_cipher_blobs", return_value={"private_message": blob}):
            self.assertFalse(sk.install("b" * 64))
        self.assertEqual(sk.status(), "cipher_failed")
        self.assertEqual(sk.sel("pm.send_btn"), sk.UNAVAILABLE)

    def test_empty_key_reports_missing(self):
        with mock.patch.object(sk, "_cipher_blobs", return_value={"private_message": "x"}):
            self.assertFalse(sk.install(""))
        self.assertEqual(sk.status(), "missing")
        self.assertEqual(sk.sel("pm.send_btn"), sk.UNAVAILABLE)

    def test_unknown_alias_and_empty_table(self):
        self.assertEqual(sk.sel("pm.not_exist"), sk.UNAVAILABLE)
        self.assertEqual(sk.sel("cl.whatever"), sk.UNAVAILABLE)
        self.assertEqual(sk.sel("no_prefix"), sk.UNAVAILABLE)


class BootstrapTests(unittest.TestCase):
    def tearDown(self):
        sk.reset()

    def test_plain_preferred_when_allowed(self):
        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "1"}):
            state = sk.bootstrap(lambda name: "never-used")
        self.assertEqual(state, "plain")

    def test_plain_can_be_disabled(self):
        rows = {"pm.dialog": "[data-e2e='im-dialog']"}
        blob = _encrypt(rows, TEST_KEY)
        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}), \
                mock.patch.object(sk, "_cipher_blobs", return_value={"private_message": blob}):
            state = sk.bootstrap(lambda name: TEST_KEY)
        self.assertEqual(state, "cipher")
        self.assertEqual(sk.sel("pm.dialog"), "[data-e2e='im-dialog']")

    def test_no_key_source(self):
        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}):
            state = sk.bootstrap(None)
        self.assertEqual(state, "missing")

    def test_fetch_key_exception_is_not_fatal(self):
        def boom(_name):
            raise RuntimeError("网络断了")

        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}):
            state = sk.bootstrap(boom)
        self.assertEqual(state, "missing")
        self.assertIn("网络断了", sk.detail())

    def test_key_accepts_base64(self):
        rows = {"pm.row": "[data-e2e='conversation-item']"}
        raw_key = bytes(range(32))
        key_hex = raw_key.hex()
        blob = _encrypt(rows, key_hex)
        b64 = base64.b64encode(raw_key).decode("ascii")
        with mock.patch.object(sk, "_cipher_blobs", return_value={"private_message": blob}):
            self.assertTrue(sk.install(b64))
        self.assertEqual(sk.sel("pm.row"), "[data-e2e='conversation-item']")


if __name__ == "__main__":
    unittest.main()
