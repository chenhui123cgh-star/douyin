# -*- coding: utf-8 -*-
"""票据签名校验的 fail-closed 行为（打包环境不允许「无密钥即通过」）。"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.video_ticket import (
    compose_signature,
    split_signature,
    ticket_signature,
    verify_ticket_signature,
)


class TicketSignatureTests(unittest.TestCase):
    SECRET = "0123456789abcdef"
    DEVICE = "device-abc"
    EXPIRES = 1893456000.0

    def test_frozen_without_secret_denied(self) -> None:
        """打包环境拿不到密钥 → 必须拒绝（以前是放行，等于送续命钥匙）。"""
        with patch("dyops.config.is_frozen", return_value=True):
            self.assertFalse(
                verify_ticket_signature("", self.DEVICE, self.EXPIRES, "")
            )

    def test_source_mode_still_allows(self) -> None:
        with patch("dyops.config.is_frozen", return_value=False):
            self.assertTrue(
                verify_ticket_signature("", self.DEVICE, self.EXPIRES, "")
            )

    def test_frozen_correct_signature_passes(self) -> None:
        signature = ticket_signature(self.SECRET, self.DEVICE, self.EXPIRES)
        with patch("dyops.config.is_frozen", return_value=True):
            self.assertTrue(
                verify_ticket_signature(self.SECRET, self.DEVICE, self.EXPIRES, signature)
            )

    def test_frozen_wrong_inputs_denied(self) -> None:
        signature = ticket_signature(self.SECRET, self.DEVICE, self.EXPIRES)
        with patch("dyops.config.is_frozen", return_value=True):
            self.assertFalse(
                verify_ticket_signature(self.SECRET, "other-device", self.EXPIRES, signature)
            )
            self.assertFalse(
                verify_ticket_signature(self.SECRET, self.DEVICE, self.EXPIRES + 1, signature)
            )
            self.assertFalse(
                verify_ticket_signature(self.SECRET, self.DEVICE, self.EXPIRES, "")
            )
            self.assertFalse(
                verify_ticket_signature("ffffffffffffffff", self.DEVICE, self.EXPIRES, signature)
            )


class CompositeSignatureTests(unittest.TestCase):
    """远程签名|本地签名 的拼装与拆分。"""

    def test_roundtrip(self) -> None:
        text = compose_signature("localhex", "remote-sig")
        self.assertEqual(split_signature(text), ("remote-sig", "localhex"))

    def test_plain_local_still_supported(self) -> None:
        self.assertEqual(split_signature("deadbeef"), ("", "deadbeef"))

    def test_empty_remote_not_written(self) -> None:
        self.assertEqual(compose_signature("localhex", ""), "localhex")


if __name__ == "__main__":
    unittest.main()
