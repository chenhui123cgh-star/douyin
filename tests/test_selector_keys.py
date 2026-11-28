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
    def setUp(self):
        # 真实 selector_tables.py 可能已经带上多期密文，这里统一按「老产物」测；
        # 同时关掉原生解密，让断言只依赖纯 Python 这条路径。
        self._no_periods = mock.patch.object(sk, "_periods", return_value={})
        self._no_periods.start()
        self._env = mock.patch.dict(os.environ, {"DYOPS_NATIVE": "0"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._no_periods.stop()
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
    def setUp(self):
        self._no_periods = mock.patch.object(sk, "_periods", return_value={})
        self._no_periods.start()
        self._env = mock.patch.dict(os.environ, {"DYOPS_NATIVE": "0"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._no_periods.stop()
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


class PeriodTests(unittest.TestCase):
    """按期轮换：本地有多期密文，远程只给当期密钥。"""

    def setUp(self):
        self._env = mock.patch.dict(os.environ, {"DYOPS_NATIVE": "0"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        sk.reset()

    def _periods(self, plan):
        return {
            period: {"private_message": _encrypt(rows, key)}
            for period, key, rows in plan
        }

    def test_install_uses_the_period_key_that_matches(self):
        older = {"pm.row": ".old-row"}
        newer = {"pm.row": ".new-row"}
        periods = self._periods(
            [(2969, "a" * 64, older), (2970, "b" * 64, newer)]
        )
        with mock.patch.object(sk, "_periods", return_value=periods):
            self.assertTrue(sk.install("b" * 64))
        self.assertEqual(sk.status(), "cipher")
        self.assertEqual(sk.sel("pm.row"), ".new-row")
        self.assertIn("2970", sk.detail())

    def test_key_group_takes_whichever_matches(self):
        """远程下发「当期,下期」两把，任一把命中即可。"""
        periods = self._periods([(2970, "c" * 64, {"pm.row": ".v"})])
        with mock.patch.object(sk, "_periods", return_value=periods):
            self.assertTrue(sk.install("d" * 64 + "," + "c" * 64))
        self.assertEqual(sk.sel("pm.row"), ".v")

    def test_stale_package_fails_closed(self):
        """包里的期数全都对不上远程密钥时，必须解不开而不是乱猜。"""
        periods = self._periods([(2900, "e" * 64, {"pm.row": ".v"})])
        with mock.patch.object(sk, "_periods", return_value=periods):
            self.assertFalse(sk.install("f" * 64))
        self.assertEqual(sk.status(), "cipher_failed")
        self.assertEqual(sk.sel("pm.row"), sk.UNAVAILABLE)

    def test_parse_keys_handles_separators_and_duplicates(self):
        first, second = "a" * 64, "b" * 64
        for text in (
            "{},{}".format(first, second),
            "{};{}\n".format(first, second),
            " {}\n{}\n".format(first, second),
            "{},{},{}".format(first, second, first),
        ):
            with self.subTest(text=text[:8]):
                self.assertEqual(sk.parse_keys(text), [first, second])
        self.assertEqual(sk.parse_keys(""), [])
        self.assertEqual(sk.parse_keys(None), [])


class BootstrapRotationTests(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {"DYOPS_NATIVE": "0"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        sk.reset()

    def test_rotation_var_wins_over_legacy(self):
        periods = {2970: {"private_message": _encrypt({"pm.row": ".rot"}, "1" * 64)}}
        legacy = {"private_message": _encrypt({"pm.row": ".old"}, "2" * 64)}

        def fetch(name):
            return {"dyops.key2": "1" * 64, "dyops.key": "2" * 64}.get(name)

        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}), \
                mock.patch.object(sk, "_periods", return_value=periods), \
                mock.patch.object(sk, "_cipher_blobs", return_value=legacy):
            self.assertEqual(sk.bootstrap(fetch), "cipher")
        self.assertEqual(sk.sel("pm.row"), ".rot")

    def test_falls_back_to_legacy_var_when_rotation_fails(self):
        legacy = {"private_message": _encrypt({"pm.row": ".old"}, "2" * 64)}

        def fetch(name):
            return {"dyops.key2": "9" * 64, "dyops.key": "2" * 64}.get(name)

        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}), \
                mock.patch.object(sk, "_periods", return_value={}), \
                mock.patch.object(sk, "_cipher_blobs", return_value=legacy):
            self.assertEqual(sk.bootstrap(fetch), "cipher")
        self.assertEqual(sk.sel("pm.row"), ".old")


class IntegrityGateTests(unittest.TestCase):
    """启动前门禁：命中调试器或被改过就静默不装表，且文案不能泄露原因。"""

    def setUp(self):
        self._env = mock.patch.dict(os.environ, {"DYOPS_NATIVE": "0"})
        self._env.start()
        from dyops import native_gate

        self.ng = native_gate

    def tearDown(self):
        self._env.stop()
        sk.reset()

    def _gate(self, *, available=True, required=True, flags=0,
              switch="", attested="", digest="a" * 64):
        store = {"dyops.attest": switch, "dyops.attest." + digest[:16]: attested}

        def fetch(name):
            return store.get(name, "")

        patches = [
            mock.patch.object(self.ng, "available", return_value=available),
            mock.patch.object(self.ng, "required", return_value=required),
            mock.patch.object(self.ng, "detail", return_value="模拟不可用"),
            mock.patch.object(self.ng, "selfcheck", return_value=flags),
            mock.patch.object(self.ng, "is_compromised",
                              side_effect=lambda f: bool(int(f) & 0x6F)),
            mock.patch.object(self.ng, "text_hash", return_value=digest),
        ]
        for patch in patches:
            patch.start()
        try:
            return sk._integrity_gate(fetch)
        finally:
            for patch in patches:
                patch.stop()

    def test_clean_environment_passes(self):
        self.assertEqual(self._gate(), "")

    def test_debugger_flags_reject(self):
        self.assertTrue(self._gate(flags=1))
        self.assertTrue(self._gate(flags=2))
        self.assertTrue(self._gate(flags=8))

    def test_missing_native_rejects_when_frozen(self):
        self.assertTrue(self._gate(available=False, required=True))
        self.assertEqual(self._gate(available=False, required=False), "")

    def test_attest_off_by_default(self):
        self.assertEqual(self._gate(switch=""), "")

    def test_attest_on_requires_whitelisted_hash(self):
        self.assertEqual(self._gate(switch="on", attested="1"), "")
        self.assertTrue(self._gate(switch="on", attested=""))

    def test_rejected_bootstrap_looks_like_missing_key(self):
        """被门禁拒掉时状态与「没卡密」一致，界面不能出现「检测到调试器」这类字眼。"""
        periods = {2970: {"private_message": _encrypt({"pm.row": ".v"}, "c" * 64)}}
        with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}), \
                mock.patch.object(sk, "_periods", return_value=periods), \
                mock.patch.object(sk, "_integrity_gate", return_value="环境自检命中（flags=1）"):
            state = sk.bootstrap(lambda name: "2970|" + "c" * 64)
        self.assertEqual(state, "missing")
        self.assertNotIn("调试", sk.detail())
        self.assertNotIn("flags", sk.detail())
        self.assertEqual(sk.sel("pm.row"), sk.UNAVAILABLE)


class PlainPolicyTests(unittest.TestCase):
    """打包产物不允许明文回退，否则塞一个 selector_tables_src.py 就全绕过了。"""

    def tearDown(self):
        sk.reset()

    def test_frozen_disallows_plain_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch("dyops.config.is_frozen", return_value=True):
            os.environ.pop("DYOPS_SELECTOR_PLAIN", None)
            self.assertFalse(sk._plain_allowed())

    def test_source_allows_plain_by_default(self):
        with mock.patch("dyops.config.is_frozen", return_value=False):
            os.environ.pop("DYOPS_SELECTOR_PLAIN", None)
            self.assertTrue(sk._plain_allowed())

    def test_env_overrides_both_ways(self):
        with mock.patch("dyops.config.is_frozen", return_value=True):
            with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "1"}):
                self.assertTrue(sk._plain_allowed())
        with mock.patch("dyops.config.is_frozen", return_value=False):
            with mock.patch.dict(os.environ, {"DYOPS_SELECTOR_PLAIN": "0"}):
                self.assertFalse(sk._plain_allowed())


if __name__ == "__main__":
    unittest.main()
