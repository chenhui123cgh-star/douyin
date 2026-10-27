"""Real Edge + local HTTP fixture. No Douyin traffic or real messages."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.models import AccountProfile
from dyops.private_message_browser import (
    PrivateMessageBrowserTransport, decode_binary_receipt, request_matches,
)
from dyops.private_message_runtime import PrivateMessageRunner, PauseControl
from tests.test_private_message_runtime import FastPause


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, data, status=200, html=False):
        blob = data.encode("utf-8") if html else json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def reply_bytes(self, blob, status=200, content_type="application/octet-stream"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self):
        case = self.server.case
        if "/user/profile/self/" in self.path:
            uid = "wrong-self" if case == "wrong_account" else "100"
            self.reply({"user": {"uid": uid, "sec_uid": "self"}})
        elif "/user/profile/other/" in self.path:
            uid = "wrong-target" if case == "wrong_profile" else "200"
            self.reply({"user": {"uid": uid, "sec_uid": "sec200"}})
        elif self.path == "/":
            self.reply("<html><body>本地首页<script>fetch('/aweme/v1/web/user/profile/self/')</script></body></html>", html=True)
        elif self.path.startswith("/verifycenter/rmc-nocaptcha/"):
            self.reply("<html><body></body></html>", html=True)
        elif self.path.startswith("/user/"):
            header_target = "wrong" if case == "wrong_dialog" else "sec200"
            readonly = "" if case != "editor_missing" else "data-disabled"
            html = """
            <html><body>本地目标
            <button id="open" onclick="document.getElementById('im').hidden=false">私信</button>
            <button data-e2e="user-follow-button" aria-pressed="false" onclick="action('/follow/',this)">关注</button>
            <div data-e2e="user-post-list"><a href="/video/7001">第一作品</a></div>
            <div data-e2e="im-dialog" id="im" hidden data-conversation-short-id="conv">
              <div data-e2e="conversation-header">HEADER_LINK</div>
              <div data-e2e="msg-input"><div contenteditable="true" EDITOR></div></div>
              <button class="e2e-send-msg-btn" onclick="send()">发送</button>
            </div>
            <script>
              fetch('/aweme/v1/web/user/profile/other/');
              const scenario = SCENARIO;
              function action(path,button) {
                fetch(path,{method:'POST',body:'{}'}).then(()=>button.setAttribute('aria-pressed','true'));
              }
              function send(){
                let text = document.querySelector('[contenteditable]').innerText;
                if(scenario==='no_request') return;
                let receiver = scenario==='wrong_receipt'?'201':'200';
                fetch('/message/send',{method:'POST',headers:{'Content-Type':'application/json'},
                  body:JSON.stringify({receiver_uid:receiver,content:text})});
              }
              document.querySelector('[contenteditable]').addEventListener('keydown',e=>{
                if(e.key==='Enter'){e.preventDefault();send();}
              });
              if(scenario==='enter_fallback') document.querySelector('.e2e-send-msg-btn').remove();
            </script></body></html>
            """
            header_link = '<a href="/user/{}">目标</a>'.format(header_target)
            if case == "route_only" or case.startswith("react_"):
                header_link = "目标"
            html = html.replace("HEADER_LINK", header_link).replace("SCENARIO", json.dumps(case)).replace("EDITOR", readonly)
            if case == "passive_verify_frame":
                html = html.replace("</body>", "<div id='captcha_container' style='width:320px;height:200px'><iframe src='/verifycenter/rmc-nocaptcha/index.html' width='320' height='200'></iframe></div></body>")
            if case.startswith("list_only_"):
                html = html.replace("document.getElementById('im').hidden=false", "openChat()")
                html = html.replace("<script>", """<script>
                    let openCount=0;
                    function openChat(){
                        openCount++;
                        document.getElementById('im').hidden=false;
                        document.querySelector('[data-e2e=msg-input]').hidden=openCount<2;
                        document.querySelector('[data-e2e=conversation-header]').hidden=openCount<2;
                    }
                """, 1)
                html = html.replace('<div data-e2e="conversation-header">', """
                    <div class='StackLayoutStackTitleBarrightArea'>
                      <svg width='20' height='20'><rect width='20' height='20'/></svg>
                      <svg width='20' height='20' onclick="document.getElementById('im').hidden=true"><rect width='20' height='20'/></svg>
                    </div><div data-e2e="conversation-header">
                """)
                if case == "list_only_wrong_target":
                    html = html.replace('href="/user/sec200"', 'href="/user/wrong"')
            if case.startswith("react_") or case == "header_react_conflict":
                sec_uid = "wrong" if case in ("react_wrong", "header_react_conflict") else "sec200"
                props = {"curConversation": {"toParticipantSecUserId": sec_uid}}
                if case == "react_sender_only":
                    props = {"uInfo": {"secUid": "sec200"}}
                html = html.replace("</body>", "<script>document.querySelector('[data-e2e=msg-input]')['__reactFiber$fixture']={memoizedProps:{},return:{memoizedProps:" + json.dumps(props) + "}};</script></body>")
                if case == "react_stale_alternate":
                    html = html.replace("</body>", "<script>document.querySelector('[data-e2e=msg-input]')['__reactFiber$fixture'].return.alternate={memoizedProps:{curConversation:{toParticipantSecUserId:'wrong'}}};</script></body>")
                if case == "react_duplicate_input":
                    html = html.replace('<button class="e2e-send-msg-btn"',
                                        '<div data-e2e="msg-input">另一个输入区</div><button class="e2e-send-msg-btn"')
            if case == "editor_missing":
                html = html.replace('contenteditable="true"', 'contenteditable="false"')
            if case == "verification":
                html = "<html><body>请完成验证</body></html>"
            if case.startswith("captcha_") and "fixture_verified=1" not in self.headers.get("Cookie", ""):
                challenge = """
                <div id="captcha_container">请完成验证
                  <button id="fixture-verify" onclick="fetch('/fixture/verify',{method:'POST'}).then(()=>{
                      document.getElementById('captcha_container').remove();
                  })">完成本地验证</button>
                </div>
                """
                if case == "captcha_post_send":
                    html = html.replace(
                        "function send(){",
                        "function send(){localStorage.setItem('fixture_requires_verification','1');document.body.insertAdjacentHTML('beforeend'," + json.dumps(challenge) + ");",
                    )
                    html = html.replace(
                        "</body>", "<script>if(localStorage.getItem('fixture_requires_verification')==='1'){document.body.insertAdjacentHTML('beforeend'," + json.dumps(challenge) + ");}</script></body>",
                    )
                elif case == "captcha_after_open":
                    html = html.replace(
                        "document.getElementById('im').hidden=false",
                        "document.getElementById('im').hidden=false;document.body.insertAdjacentHTML('beforeend'," + json.dumps(challenge).replace('"', '&quot;') + ")",
                    )
                elif case == "captcha_not_reproduced":
                    html = html.replace("</body>", "<script>if(!localStorage.getItem('fixture_spawned')) {localStorage.setItem('fixture_spawned','1');document.body.insertAdjacentHTML('beforeend'," + json.dumps(challenge) + ");}</script></body>")
                else:
                    html = html.replace("</body>", challenge + "</body>")
            self.reply(html, html=True)
        elif self.path.startswith("/video/"):
            self.reply("""
                <html><body><button data-e2e="video-player-digg" aria-pressed="false"
                 onclick="fetch('/commit/item/digg/',{method:'POST',body:'{}'})">点赞</button>
                <button data-e2e="video-player-collect" aria-pressed="false"
                 onclick="fetch('/collect/',{method:'POST',body:'{}'})">收藏</button></body></html>
            """, html=True)
        else:
            self.reply({}, 404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        if self.path == "/message/send":
            self.server.sent.append(json.loads(body))
            case = self.server.case
            if case == "captcha_post_send":
                self.reply({"status_code": 1, "status_msg": "请完成验证"})
            elif case == "restricted":
                self.reply({"status_code": 1}, 429)
            elif case == "rejected":
                self.reply({"status_code": 7, "status_msg": "接收者拒收"})
            elif case == "id_missing":
                self.reply({"status_code": 0})
            elif case == "server_error":
                self.reply({}, 500)
            elif case == "bad_json":
                self.reply("not-json", html=True)
            elif case == "protobuf_ok":
                # Live contract: HTTP 200 + application/x-protobuf, no readable id.
                self.reply_bytes(b"\x0a\x04\x08\x00\x12\x00", 200, "application/x-protobuf")
            else:
                self.reply({"status_code": 0, "data": {"message_id": "local-1"}})
        elif self.path == "/fixture/verify":
            blob = b'{"status_code":0}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "fixture_verified=1; Path=/; SameSite=Lax")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)
        else:
            self.server.actions.append(self.path)
            self.reply({"status_code": 0})


class LocalBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = EdgeBrowserService(AppConfig())
        if not cls.service.config.resolved_edge_executable():
            raise unittest.SkipTest("本机未安装 Edge，本地浏览器验收跳过")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.server.case, cls.server.sent, cls.server.actions = "success", [], []
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.origin = "http://127.0.0.1:{}".format(cls.server.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(5)

    def setUp(self):
        self.server.case, self.server.sent, self.server.actions = "success", [], []
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "fixture.sqlite")
        self.db.initialize()
        self.account_id = self.db.create_account("本地账号", b"fixture", profile=AccountProfile(uid="100", sec_uid="self"))
        self.account = self.db.get_account(self.account_id)
        self.storage = {"cookies": [{"name": "sessionid", "value": "fixture",
                                    "url": self.origin, "expires": -1}], "origins": []}
        self.snapshot = {
            "dedup_key": "sec200", "uid": "200", "sec_uid": "sec200", "nickname": "目标",
            "message": "\ufeff你好\u200b🙂", "aweme_id": "123", "actions": {},
            "sender_account_id": self.account_id, "sender_account": "本地账号",
            "template_id": self.db.save_private_message_template("本地模板", "你好"),
            "line_index": 0,
        }

    def tearDown(self):
        self.temp.cleanup()

    def send(self, scenario="success", snapshot=None):
        self.server.case = scenario
        commits = []
        def commit():
            self.assertEqual(len(self.server.sent), 0)
            commits.append(True)
        with PrivateMessageBrowserTransport(self.service, headless=True, origin=self.origin, timeout_ms=1600,
                                            manual_timeout_seconds=0.1) as transport:
            # Existing rejection tests never open a real manual verification UI.
            if scenario == "verification":
                transport._launch_manual_browser = lambda: (_ for _ in ()).throw(RuntimeError("fixture challenge"))
            outcome = transport.send(self.account, self.storage, snapshot or self.snapshot, commit,
                                     threading.Event(), PauseControl(), lambda text: None)
        return outcome, commits

    def test_local_browser_success_preserves_exact_unicode_and_single_click(self):
        outcome, commits = self.send()
        self.assertEqual((outcome.state, outcome.message_id), ("sent", "local-1"), outcome.error)
        self.assertEqual(len(commits), 1)
        self.assertEqual(self.server.sent, [{"receiver_uid": "200", "content": self.snapshot["message"]}])

    def test_identity_checks_prevent_submission(self):
        for case in ("wrong_account", "wrong_profile", "wrong_dialog", "verification", "editor_missing"):
            with self.subTest(case=case):
                outcome, commits = self.send(case)
                self.assertIn(outcome.state, ("failed", "needs_human"), outcome.error)
                self.assertEqual(commits, [])
                self.assertEqual(self.server.sent, [])

    def test_profile_route_does_not_prove_chat_recipient(self):
        outcome, commits = self.send("route_only")
        self.assertEqual(outcome.state, "failed", outcome.error)
        self.assertEqual(commits, [])
        self.assertEqual(self.server.sent, [])

    def test_active_input_conversation_identifies_stack_layout_recipient(self):
        outcome, commits = self.send("react_current")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(commits), len(self.server.sent)), (1, 1))

    def test_react_conflict_sender_props_and_ambiguous_inputs_block_send(self):
        for scenario in ("react_wrong", "header_react_conflict", "react_sender_only", "react_duplicate_input", "react_stale_alternate"):
            with self.subTest(scenario=scenario):
                self.server.sent = []
                outcome, commits = self.send(scenario)
                self.assertEqual(outcome.state, "failed", outcome.error)
                self.assertEqual((commits, self.server.sent), ([], []))

    def test_list_only_panel_reopens_ui_once_and_rechecks_identity(self):
        with patch.object(self.service, "config", replace(self.service.config, validation_timeout_seconds=0)):
            outcome, commits = self.send("list_only_initialized")
            self.assertEqual(outcome.state, "sent", outcome.error)
            self.assertEqual((len(commits), len(self.server.sent)), (1, 1))
            self.server.sent = []
            outcome, commits = self.send("list_only_wrong_target")
            self.assertEqual(outcome.state, "failed", outcome.error)
            self.assertEqual((commits, self.server.sent), ([], []))

    def test_receipt_failures_are_not_success_and_not_retried(self):
        for case, expected in (
            ("id_missing", "unknown"), ("no_request", "unknown"), ("bad_json", "unknown"),
            ("restricted", "needs_human"), ("rejected", "failed"),
            ("server_error", "unknown"), ("wrong_receipt", "unknown"),
        ):
            with self.subTest(case=case):
                self.server.sent = []
                outcome, commits = self.send(case)
                self.assertEqual(outcome.state, expected, outcome.error)
                self.assertEqual(len(commits), 1)
                self.assertEqual(len(self.server.sent), 0 if case == "no_request" else 1)

    def test_protobuf_receipt_counts_as_sent(self):
        outcome, commits = self.send("protobuf_ok")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertTrue(outcome.message_id.startswith("pb:"))
        self.assertEqual(len(commits), 1)
        self.assertEqual(len(self.server.sent), 1)

    def test_enter_is_single_submission_when_send_button_absent(self):
        outcome, commits = self.send("enter_fallback")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(len(self.server.sent), 1)
        self.assertEqual(len(commits), 1)

    def test_optional_actions_have_independent_receipts(self):
        snapshot = dict(self.snapshot, actions={"follow": 100, "like": 100, "favorite": 100})
        outcome, _ = self.send(snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(set(self.server.actions), {"/follow/", "/commit/item/digg/", "/collect/"})
        self.assertEqual(set(outcome.actions.values()), {"接口已确认"})
        self.assertEqual(len(self.server.sent), 1)

    def test_runner_to_browser_to_receipt_to_sqlite_end_to_end(self):
        self.db.upsert_private_message_targets([self.snapshot])
        run_id = self.db.create_private_message_run([self.snapshot], {
            "interval_min": 1, "interval_max": 1, "account_limit": 1, "global_limit": 1,
        })
        storage = self.storage
        class Credentials:
            def decrypt_json(self, _):
                return storage
        transport = PrivateMessageBrowserTransport(self.service, headless=True, origin=self.origin, timeout_ms=1600)
        runner = PrivateMessageRunner(self.db, Credentials(), transport, FastPause())
        result = runner.run(run_id, threading.Event(), lambda text: None)
        self.assertEqual(result["sent"], 1)
        row = self.db.list_private_message_targets()[0]
        self.assertEqual((row["status"], row["message_id"]), ("已发送", "local-1"))
        self.assertTrue(row["sent_at"])
        self.assertEqual(json.loads(self.db.list_private_message_templates()[0]["call_stats"])["counts"], {"0": 1})
        with self.assertRaises(ValueError):
            self.db.create_private_message_run([self.snapshot], {"interval_min": 1, "interval_max": 1})
        self.assertEqual(len(self.server.sent), 1)


class BinaryReceiptTests(unittest.TestCase):
    """Live sample: POST /v1/message/send returns HTTP 200 + application/x-protobuf."""

    body = bytes.fromhex("0a1a08001208636f6e76657273617465") + b"\xa3\xa3"

    def test_clean_protobuf_200_is_accepted(self):
        outcome = decode_binary_receipt(200, self.body)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertTrue(outcome.message_id.startswith("pb:"))

    def test_readable_rejection_text_is_needs_human(self):
        outcome = decode_binary_receipt(200, b"\x0a\x0c" + "操作过于频繁".encode("utf-8"))
        self.assertEqual(outcome.state, "needs_human")
        self.assertIn("频繁", outcome.error)

    def test_empty_body_is_unknown(self):
        self.assertEqual(decode_binary_receipt(200, b"").state, "unknown")

    def test_rate_limit_and_server_error(self):
        self.assertEqual(decode_binary_receipt(429, self.body).state, "needs_human")
        self.assertEqual(decode_binary_receipt(503, self.body).state, "unknown")


class ReceiptRequestBodyTests(unittest.TestCase):
    """A binary /message/send body must never raise or be read as a mismatch."""

    target = {"uid": "200", "sec_uid": "sec200"}

    @staticmethod
    def _request(raw_bytes, text=None):
        class Req:
            post_data_buffer = raw_bytes

            @property
            def post_data(self):
                if text is None:
                    raise UnicodeDecodeError("utf-8", b"\xa3", 0, 1, "invalid start byte")
                return text

        return Req()

    def test_binary_body_is_undecided_not_mismatch(self):
        request = self._request(b"\x0a\x03\xa3\xa3\xa3")
        self.assertIsNone(request_matches(request, self.target, "你好"))

    def test_binary_body_with_plain_text_evidence_matches(self):
        body = b"\x0a\x03\xa3" + "你好".encode("utf-8")
        self.assertTrue(request_matches(self._request(body), self.target, "你好"))

    def test_json_body_still_correlates_and_rejects(self):
        good = json.dumps({"receiver_uid": "200", "content": "你好"}, ensure_ascii=False)
        wrong = json.dumps({"receiver_uid": "999", "content": "你好"}, ensure_ascii=False)
        self.assertTrue(request_matches(self._request(b"", good), self.target, "你好"))
        self.assertFalse(request_matches(self._request(b"", wrong), self.target, "你好"))


if __name__ == "__main__":
    unittest.main()
