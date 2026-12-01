"""全量模式「补采手机号时顺带回填简介」的单元测试。

背景：全量模式本来就要为每个评论用户请求一次公开资料接口（查手机号），
响应里的 signature 就是简介。以前只挑手机号，简介被丢掉，于是全量采完
简介列全空。这里用假的 Playwright 上下文验证：同一份响应里读到的简介
会通过 on_profile 回调交出去，没写简介的用户不回调。
"""

from __future__ import annotations

import sys
import threading
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import browser as browser_module
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig


class _FakeResponse:
    def __init__(self, payload=None, ok: bool = True, status: int = 200) -> None:
        self._payload = payload if payload is not None else {}
        self.ok = ok
        self.status = status

    def json(self):
        return self._payload

    def text(self) -> str:
        return ""


class _FakeRequest:
    def __init__(self, payload) -> None:
        self.payload = payload
        self.urls = []

    def get(self, url, **_kwargs):
        self.urls.append(url)
        return _FakeResponse(self.payload)


class _FakeContext:
    def __init__(self, payload) -> None:
        self.request = _FakeRequest(payload)

    def storage_state(self):
        return {}


class _FakeBrowser:
    def is_connected(self) -> bool:
        return False

    def close(self) -> None:
        pass


def _run(service: EdgeBrowserService, payload, on_profile, on_phone=None):
    """跑一次 collect_user_phones，Playwright 全换成假的。"""
    context = _FakeContext(payload)
    playwright = types.SimpleNamespace(
        chromium=types.SimpleNamespace(launch=lambda **_kwargs: _FakeBrowser())
    )

    @contextmanager
    def fake_playwright():
        yield playwright

    with mock.patch.object(browser_module, "sync_playwright", fake_playwright), \
            mock.patch.object(EdgeBrowserService, "require_edge", lambda self: "edge.exe"), \
            mock.patch.object(EdgeBrowserService, "launch_options", lambda *a, **k: {}), \
            mock.patch.object(
                EdgeBrowserService, "_new_context",
                lambda self, browser, state, account_id=None: context,
            ):
        return service.collect_user_phones(
            storage_state={},
            sec_uids=["sec-a"],
            stop_event=threading.Event(),
            progress=lambda _msg: None,
            on_phone=on_phone or (lambda _uid, _phone: 0),
            on_profile=on_profile,
        )


class ProfileBackfillDuringPhoneCollectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = EdgeBrowserService(AppConfig())
        self.profiles = []

    def _collect(self, payload) -> None:
        def on_profile(sec_uid, nickname, signature, unique_id):
            self.profiles.append((sec_uid, nickname, signature, unique_id))
            return 0

        _run(self.service, payload, on_profile)

    def test_signature_is_returned_alongside_phone_lookup(self) -> None:
        payload = {"user": {
            "sec_uid": "sec-a",
            "nickname": "有简介的人",
            "unique_id": "dy123",
            "signature": "做喜欢的事，见想见的人",
        }}
        self._collect(payload)
        self.assertEqual(self.profiles, [
            ("sec-a", "有简介的人", "做喜欢的事，见想见的人", "dy123"),
        ])

    def test_empty_signature_is_not_reported(self) -> None:
        """抖音上大量账号没写简介，空串不能当成一条简介回填。"""
        payload = {"user": {
            "sec_uid": "sec-a",
            "nickname": "没写简介的人",
            "signature": "",
        }}
        self._collect(payload)
        self.assertEqual(self.profiles, [])

    def test_authentication_title_without_signature_is_not_reported(self) -> None:
        payload = {"user": {
            "sec_uid": "sec-a",
            "nickname": "认证用户",
            "signature": "",
            "special_state_info": {"title": "某公司官方账号"},
        }}
        self._collect(payload)
        self.assertEqual(self.profiles, [])

    def test_missing_payload_does_not_break_collection(self) -> None:
        self._collect({})
        self.assertEqual(self.profiles, [])

    def test_phone_and_signature_share_one_request(self) -> None:
        """同一份响应既出手机号也出简介，不能为简介多发一次请求。"""
        payload = {"user": {
            "sec_uid": "sec-a",
            "nickname": "带电话的人",
            "signature": "合作 13800138000",
        }}
        phones = []

        def on_phone(sec_uid, phone):
            phones.append((sec_uid, phone))
            return 1

        def on_profile(sec_uid, nickname, signature, unique_id):
            self.profiles.append((sec_uid, nickname, signature, unique_id))
            return 1

        _run(self.service, payload, on_profile, on_phone)
        self.assertEqual(phones, [("sec-a", "13800138000")])
        self.assertEqual(self.profiles[0][2], "合作 13800138000")


if __name__ == "__main__":
    unittest.main()
