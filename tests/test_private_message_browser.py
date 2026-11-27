"""Real Edge + local HTTP fixture. No Douyin traffic or real messages."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from playwright.sync_api import Error as PlaywrightError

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
            # A different person answers with a different sec_uid; the legacy
            # 11-digit uid only ever differs for the same account.
            if case == "wrong_account":
                self.reply({"user": {"uid": "wrong-self", "sec_uid": "other-account"}})
            else:
                self.reply({"user": {"uid": "100", "sec_uid": "self"}})
        elif "/user/profile/other/" in self.path:
            # "Different person" must mean a different sec_uid: uid alone cannot
            # tell that apart, because the same account answers with both a
            # 16-digit and a legacy 11-digit uid.
            if case == "wrong_profile":
                self.reply({"user": {"uid": "200", "sec_uid": "other-target"}})
            else:
                self.reply({"user": {"uid": "200", "sec_uid": "sec200"}})
        elif self.path == "/":
            self.reply("<html><body>本地首页<script>fetch('/aweme/v1/web/user/profile/self/')</script></body></html>", html=True)
        elif self.path.startswith("/user/self"):
            # Live Douyin sends "/" to /jingxuan, which never asks who is logged
            # in. /user/self always does, so identity must be proved here.
            self.reply("<html><body>我的主页<script>fetch('/aweme/v1/web/user/profile/self/')</script></body></html>", html=True)
        elif self.path.startswith("/verifycenter/rmc-nocaptcha/"):
            self.reply("<html><body></body></html>", html=True)
        elif self.path.startswith("/user/"):
            header_target = "wrong" if case == "wrong_dialog" else "sec200"
            readonly = "" if case != "editor_missing" else "data-disabled"
            html = """
            <html><body>本地目标
            <button id="open" onclick="document.getElementById('im').hidden=false">私信</button>
            FOLLOW_BTN
            POST_LIST
            <div data-e2e="im-dialog" id="im" hidden data-conversation-short-id="conv">
              <div data-e2e="conversation-header">HEADER_LINK</div>
              <div data-e2e="msg-input"><div contenteditable="true" EDITOR></div></div>
              <button class="e2e-send-msg-btn" onclick="send()">发送</button>
            </div>
            <script>
              fetch('/aweme/v1/web/user/profile/other/');
              const scenario = SCENARIO;
              function action(path,button) {
                fetch(path,{method:'POST',body:'{}'}).then(r=>{
                  if(r.ok){ button.setAttribute('aria-pressed','true'); return; }
                  // A real challenge renders a solvable box; a silent refusal only
                  // shows the toast the operator would have seen.
                  if(scenario==='follow_captcha'){
                    document.body.insertAdjacentHTML('beforeend',
                      '<div id="captcha_container" style="width:320px;height:200px">请完成验证</div>');
                    return;
                  }
                  let t=document.createElement('div');
                  t.className='dy-toast'; t.textContent='啊哦，服务器打瞌睡了';
                  document.body.appendChild(t);
                  setTimeout(()=>t.remove(),8000);
                });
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
            follow_btn = ('<button data-e2e="user-info-follow-btn" aria-pressed="false" '
                          'onclick="action(\'/follow/\',this)">关注</button>')
            post_list = '<div data-e2e="user-post-list"><a href="/video/7001">第一作品</a></div>'
            if case == "legacy_follow_button":
                follow_btn = ('<button data-e2e="user-follow-button" aria-pressed="false" '
                              'onclick="action(\'/follow/\',this)">关注</button>')
            elif case == "post_note_first":
                post_list = '<div data-e2e="user-post-list"><a href="/note/7002">第一条图文</a></div>'
            elif case == "post_junk_first":
                post_list = ('<div data-e2e="user-post-list">'
                             '<a href="/collection/9">合集入口</a>'
                             '<a href="/video/7001">第一作品</a></div>')
            elif case == "post_five_recent":
                post_list = ('<div data-e2e="user-post-list">'
                             + "".join('<a href="/video/700{}">作品{}</a>'.format(i, i) for i in range(1, 6))
                             + "</div>")
            elif case == "post_empty":
                post_list = '<div data-e2e="user-post-list"><ul></ul></div>'
            elif case == "post_slow_render":
                # First paint leaves the grid container absent (the real
                # "主页未渲染完成" failure); only a reload paints it.
                post_list = ('<div id="slow-slot"></div><script>(function(){'
                             'if(sessionStorage.getItem("painted")){'
                             'var d=document.createElement("div");'
                             'd.setAttribute("data-e2e","user-post-list");'
                             'var a=document.createElement("a");'
                             'a.setAttribute("href","/video/7001");'
                             'a.textContent="作品1";d.appendChild(a);'
                             'document.getElementById("slow-slot").appendChild(d);'
                             '}else{sessionStorage.setItem("painted","1");}'
                             '})();</script>')
            html = (html.replace("HEADER_LINK", header_link).replace("SCENARIO", json.dumps(case))
                    .replace("EDITOR", readonly).replace("FOLLOW_BTN", follow_btn)
                    .replace("POST_LIST", post_list))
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
            self.server.opened.append(self.path)
            self.reply("""
                <html><body><button data-e2e="video-player-digg" aria-pressed="false"
                 onclick="fetch('/commit/item/digg/',{method:'POST',body:'{}'})">点赞</button>
                <button data-e2e="video-player-collect" aria-pressed="false"
                 onclick="fetch('/collect/',{method:'POST',body:'{}'})">收藏</button></body></html>
            """, html=True)
        elif self.path.startswith("/note/"):
            self.server.opened.append(self.path)
            self.reply("""
                <html><body><button data-e2e="note-player-digg" aria-pressed="false"
                 onclick="fetch('/commit/item/digg/',{method:'POST',body:'{}'})">点赞</button>
                <button data-e2e="note-player-collect" aria-pressed="false"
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
        elif self.path == "/follow/":
            # Live contract for a restricted follow: HTTP 403 and a captcha image
            # in the body, with no challenge UI on the page.
            case = self.server.case
            self.server.follow_calls += 1
            limited = case in ("follow_limited_always", "follow_captcha") or (
                case == "follow_limited_once" and self.server.follow_calls == 1)
            if limited:
                self.reply({"captchaImg": "https://example.invalid/captcha.gif"}, 403)
                return
            self.server.actions.append(self.path)
            self.reply({"status_code": 0})
        else:
            self.server.actions.append(self.path)
            self.reply({"status_code": 0})


class _FakeItem:
    """Minimal locator stand-in so first-post resolution is testable without Edge."""

    def __init__(self, href=None, attrs=None, children=(), visible=True):
        self.href = href
        self.attrs = attrs or {}
        self.children = list(children)
        self.visible = visible

    def is_visible(self):
        return self.visible

    def get_attribute(self, name):
        if name == "href":
            return self.href
        return self.attrs.get(name)

    def locator(self, _selector):
        return _FakeList(self.children)


class _FakeList:
    def __init__(self, items):
        self.items = list(items)

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]

    def get_attribute(self, name):
        return self.items[0].get_attribute(name) if len(self.items) == 1 else None

    @property
    def first(self):
        return _FakeList(self.items[:1])


class RecentPostResolutionTests(unittest.TestCase):
    """点赞/收藏只在主页最上面几条里随机挑，不往下翻。"""

    def collect(self, items, want=None, scan=None):
        if not isinstance(items, _FakeList):
            items = _FakeList(items)
        return PrivateMessageBrowserTransport._post_candidates(
            items,
            want if want is not None else PrivateMessageBrowserTransport.RECENT_POST_COUNT,
            scan if scan is not None else PrivateMessageBrowserTransport.RECENT_SCAN_LIMIT,
        )

    def test_accepts_video_note_and_modal_link_forms(self):
        resolve = PrivateMessageBrowserTransport._post_target
        self.assertEqual(resolve("/video/7001"), ("video", "7001"))
        self.assertEqual(resolve("video/7001"), ("video", "7001"))
        self.assertEqual(resolve("note/7300000000000000000"), ("note", "7300000000000000000"))
        self.assertEqual(
            resolve("//www.douyin.com/video/7412345678901234567?previous_page=app_code_link"),
            ("video", "7412345678901234567"),
        )
        self.assertEqual(
            resolve("https://www.douyin.com/note/7300000000000000000"), ("note", "7300000000000000000")
        )
        self.assertEqual(
            resolve("/user/MS4wLjABAAAA?modal_id=7412345678901234567"),
            ("video", "7412345678901234567"),
        )
        for unusable in ("", None, "/collection/9", "javascript:void(0)", "/video/abc"):
            self.assertIsNone(resolve(unusable), unusable)

    def test_collects_at_most_three_newest_posts(self):
        items = _FakeList([_FakeItem(href="/video/70{:02d}".format(i)) for i in range(1, 11)])
        self.assertEqual(
            self.collect(items),
            [("video", "7001"), ("video", "7002"), ("video", "7003")],
        )

    def test_scan_is_bounded_so_it_never_scrolls(self):
        """后面的作品即使可解析也不会被读取：只扫顶部固定格数。"""
        self.assertEqual(PrivateMessageBrowserTransport.RECENT_SCAN_LIMIT, 6)
        deep = _FakeList(
            [_FakeItem(href="/collection/9")] * 6 + [_FakeItem(href="/video/7001")]
        )
        self.assertEqual(self.collect(deep), [])

    def test_skips_unusable_and_invisible_cells_inside_the_window(self):
        items = _FakeList([
            _FakeItem(href="/collection/9"),
            _FakeItem(href="/video/7001", visible=False),
            _FakeItem(href="/note/7300000000000000000"),
            _FakeItem(href="/video/7002"),
            _FakeItem(href="/video/7400000000000000000"),
        ])
        self.assertEqual(
            self.collect(items),
            [("note", "7300000000000000000"), ("video", "7002"), ("video", "7400000000000000000")],
        )

    def test_falls_back_to_item_attribute_and_inner_anchor(self):
        items = _FakeList([
            _FakeItem(attrs={"data-aweme-id": "7412345678901234567"}),
            _FakeItem(children=[_FakeItem(href="/note/7300000000000000000")]),
        ])
        self.assertEqual(
            self.collect(items),
            [("video", "7412345678901234567"), ("note", "7300000000000000000")],
        )

    def test_returns_empty_when_grid_has_no_post(self):
        self.assertEqual(self.collect([]), [])
        self.assertEqual(self.collect([_FakeItem(href="/collection/9")]), [])

    def test_pick_is_random_within_the_newest_three(self):
        import random

        picked = set()
        for seed in range(30):
            transport = PrivateMessageBrowserTransport.__new__(PrivateMessageBrowserTransport)
            transport.rng = random.Random(seed)
            candidates = [("video", "7001"), ("video", "7002"), ("note", "7300000000000000000")]
            picked.add(transport.rng.choice(candidates))
        self.assertEqual(picked, set(candidates))


class LocalBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = EdgeBrowserService(AppConfig())
        if not cls.service.config.resolved_edge_executable():
            raise unittest.SkipTest("本机未安装 Edge，本地浏览器验收跳过")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.server.case, cls.server.sent, cls.server.actions = "success", [], []
        cls.server.opened = []
        cls.server.follow_calls = 0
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
        self.server.opened = []
        self.server.follow_calls = 0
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
                                            manual_timeout_seconds=0.1,
                                            follow_cooldown_seconds=(0, 0)) as transport:
            # Existing rejection tests never open a real manual verification UI.
            if scenario in ("verification", "follow_captcha"):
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
        self.assertEqual(set(outcome.actions.values()), {"已关注成功", "已点赞", "已收藏"})
        self.assertEqual(len(self.server.sent), 1)

    def test_recent_post_can_be_an_image_note(self):
        snapshot = dict(self.snapshot, actions={"like": 100, "favorite": 100})
        outcome, _ = self.send("post_note_first", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(set(self.server.actions), {"/commit/item/digg/", "/collect/"})
        self.assertEqual(set(outcome.actions.values()), {"已点赞", "已收藏"})

    def test_recent_post_skips_leading_item_without_post_id(self):
        snapshot = dict(self.snapshot, actions={"like": 100})
        outcome, _ = self.send("post_junk_first", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(outcome.actions["like"], "已点赞")
        self.assertEqual(self.server.actions, ["/commit/item/digg/"])

    def test_only_the_newest_three_posts_are_considered(self):
        """主页有 5 条作品时，只在前 3 条里挑，第 4、5 条永远不会被打开。"""
        snapshot = dict(self.snapshot, actions={"like": 100, "favorite": 100})
        for _ in range(3):
            self.server.opened = []
            self.server.sent = []
            self.server.actions = []
            outcome, _ = self.send("post_five_recent", snapshot=snapshot)
            self.assertEqual(outcome.state, "sent", outcome.error)
            self.assertEqual(len(self.server.opened), 1, self.server.opened)
            self.assertIn(self.server.opened[0], {"/video/7001", "/video/7002", "/video/7003"})

    def test_slow_first_paint_reloads_the_profile_once(self):
        """首屏没渲染出作品容器时刷新一次再扫，避免白丢一次点赞。"""
        snapshot = dict(self.snapshot, actions={"like": 100})
        outcome, _ = self.send("post_slow_render", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(outcome.actions["like"], "已点赞")
        self.assertEqual(self.server.opened, ["/video/7001"])

    def test_missing_recent_post_reports_reason_instead_of_silent_skip(self):
        snapshot = dict(self.snapshot, actions={"like": 100})
        outcome, _ = self.send("post_empty", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(outcome.actions["like"], "未执行：这个号没有能点开的作品")
        self.assertEqual(self.server.actions, [])

    def test_legacy_follow_button_markup_still_works(self):
        snapshot = dict(self.snapshot, actions={"follow": 100})
        outcome, _ = self.send("legacy_follow_button", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(outcome.actions["follow"], "已关注成功")

    def test_follow_403_without_challenge_is_retried_once_after_cooldown(self):
        """Live contract: a restricted follow answers 403 + captcha image while the
        page shows no challenge at all. One refusal must not be read as a failure
        for the whole run -- retry once after a cooldown, then accept success."""
        snapshot = dict(self.snapshot, actions={"follow": 100})
        outcome, _ = self.send("follow_limited_once", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual(outcome.actions["follow"], "已关注成功")
        self.assertEqual(self.server.follow_calls, 2)

    def test_follow_403_twice_blocks_follow_and_keeps_dm_confirmed(self):
        snapshot = dict(self.snapshot, actions={"follow": 100})
        outcome, _ = self.send("follow_limited_always", snapshot=snapshot)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertIn("没关注上", outcome.actions["follow"])
        # The toast the operator would have seen must survive into the reason.
        self.assertIn("啊哦，服务器打瞌睡了", outcome.actions["follow"])
        self.assertEqual(self.server.follow_calls, 2)
        self.assertEqual(len(self.server.sent), 1)

    def test_follow_challenge_goes_to_verification_not_a_silent_skip(self):
        """When the refusal really shows a challenge, it must enter the shared
        verification flow (auto solver first, operator as fallback) instead of
        being reported as an unexplained "unconfirmed"."""
        snapshot = dict(self.snapshot, actions={"follow": 100})
        outcome, _ = self.send("follow_captcha", snapshot=snapshot)
        self.assertTrue(outcome.halt)
        self.assertEqual(outcome.actions["follow"], "待人工处理；私信已确认")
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


class _Editor:
    """面板里输入框的最小替身（只用于「排除正文」这条逻辑）。"""

    def __init__(self, text):
        self._text = text

    def count(self):
        return 1 if self._text else 0

    @property
    def first(self):
        return self

    def inner_text(self, timeout=0):
        return self._text


class PanelDeliveryVerdictTests(unittest.TestCase):
    """发送回执说成功，不等于真送到了。

    抖音遇到「对方关闭私信 / 内容被判违规 / 该号被限制」时，接口有时照样返回
    200，只有在会话面板上给这条消息挂一个「重新发送」。旧实现只看回执，
    这种情况会被记成已发送，运营以为发出去了，实际对方一条没收到。
    """

    def _transport(self):
        # 被测方法只用 dialog，不碰实例状态
        return PrivateMessageBrowserTransport.__new__(PrivateMessageBrowserTransport)

    class _Dialog:
        def __init__(self, text):
            self._text = text

        def inner_text(self, timeout=0):
            return self._text

    def test_resend_marker_is_detected(self):
        dialog = self._Dialog("你好\n在吗\n重新发送")
        self.assertEqual(self._transport()._panel_send_failed(dialog), "重新发送")

    def test_marker_split_across_lines_is_detected(self):
        """面板里图标和文字经常被拆成多个节点，换行不能影响判断。"""
        dialog = self._Dialog("消息\n发送\n失败")
        self.assertEqual(self._transport()._panel_send_failed(dialog), "发送失败")

    def test_normal_chat_is_not_flagged(self):
        dialog = self._Dialog("你好\n在吗\n我重试了一下登录")
        self.assertEqual(self._transport()._panel_send_failed(dialog), "")

    def test_unreadable_panel_does_not_change_verdict(self):
        """读不到面板就返回空串 —— 不能因为回读失败把已发送改成失败。"""

        class Broken:
            def inner_text(self, timeout=0):
                raise RuntimeError("panel closed")

        self.assertEqual(self._transport()._panel_send_failed(Broken()), "")

    class _PanelDialog:
        """带输入框的最小面板：inner_text 会把输入框正文一起吐出来。"""

        def __init__(self, text, editor=""):
            self._text = text
            self._editor = editor

        def inner_text(self, timeout=0):
            return self._text

        def locator(self, selector):
            return _Editor(self._editor)

    def test_own_message_text_is_excluded(self):
        """正文里出现「发送失败」四个字，不能被当成面板失败标记。

        运营很可能就是发一句「刚才发送失败了吗？」。不排除输入框的话，这条刚发
        成功的消息会被自己判成失败，而且失败不自动重发 —— 等于白丢一条。
        """
        dialog = self._PanelDialog("你好\n刚才发送失败了吗？", "刚才发送失败了吗？")
        self.assertEqual(self._transport()._panel_send_failed(dialog), "")

    def test_own_bubble_text_is_excluded_after_editor_cleared(self):
        """提交后编辑框会被清空，正文变成气泡——只盯输入框堵不住这个误报。

        2026-10-30 真机：发了一条正文含「发送失败」的自测消息，回执成功、消息
        真发出去了，却被自己的气泡正文判成 failed。
        """
        dialog = self._PanelDialog("刚才发送失败了吗？", "")
        self.assertEqual(
            self._transport()._panel_send_failed(dialog, 0, "刚才发送失败了吗？"), ""
        )

    def test_real_marker_outside_editor_still_flags(self):
        """排除正文后，历史消息里真正的失败标记仍要抓到。"""
        dialog = self._PanelDialog("你好\n消息未发送\n在吗", "在吗")
        self.assertEqual(self._transport()._panel_send_failed(dialog), "消息未发送")

    def test_old_marker_does_not_flag_new_send(self):
        """同一会话里历史消息挂着「重新发送」，不能让后面每条都判失败。"""
        dialog = self._PanelDialog("你好\n重新发送")
        self.assertEqual(self._transport()._panel_send_failed(dialog, baseline=1), "")

    def test_marker_count_growth_flags_failure(self):
        dialog = self._PanelDialog("你好\n重新发送")
        self.assertEqual(self._transport()._panel_send_failed(dialog, baseline=0), "重新发送")

    def test_repeated_identical_text_is_fully_excluded(self):
        """同一目标连发两次相同正文：面板里有两份，只剔一份会误判成失败。

        2026-10-30 复盘发现的假失败路径：`replace(..., 1)` 只删掉第一份，
        剩下那份又被当成失败标记，于是一条真送达的消息被判 failed。
        """
        text = "刚才发送失败了吗？"
        dialog = self._PanelDialog("你好\n{0}\n{0}".format(text), text)
        self.assertEqual(self._transport()._panel_send_failed(dialog, 0, text), "")

    def test_mixed_markers_still_flag_when_each_appears_once(self):
        """历史挂 1 个「重新发送」，本次新挂 1 个「发送失败」：总数涨了，必须判失败。

        旧实现只比较「单个标记的最大次数」（1 vs 1），真失败会被判成功且永不重发。
        返回哪一句标记不重要（面板上两个都在），关键是判定不能是成功。
        """
        dialog = self._PanelDialog("你好\n重新发送\n发送失败")
        self.assertIn(
            self._transport()._panel_send_failed(dialog, baseline=1),
            ("发送失败", "重新发送"),
        )

    def test_settle_wait_returns_marker_as_soon_as_it_appears(self):
        """回执成功后要再看一眼面板：标记晚到也不能漏（漏了就是假成功、永不重发）。"""

        class LateDialog:
            def __init__(self):
                self.calls = 0

            def inner_text(self, timeout=0):
                self.calls += 1
                # 前两次（发送前后的 baseline 与第一次回读）还没有标记
                return "你好" if self.calls < 3 else "你好\n重新发送"

        class Page:
            def wait_for_timeout(self, _ms):
                return None

        transport = self._transport()
        transport.panel_settle_seconds = 2.0
        marker = transport._wait_panel_failure(LateDialog(), 0, "", Page(), None)
        self.assertEqual(marker, "重新发送")

    def test_settle_wait_skipped_when_zero(self):
        """panel_settle_seconds=0 时不额外等待（测试与「不等」场景）。"""
        transport = self._transport()
        transport.panel_settle_seconds = 0
        dialog = self._PanelDialog("你好")
        self.assertEqual(transport._wait_panel_failure(dialog, 0, "", None, None), "")


class NavigationRaceResilienceTests(unittest.TestCase):
    """刚 commit 就操作 DOM 会撞上「execution context 被销毁」，必须当成「还看不到」。"""

    def _transport(self):
        transport = PrivateMessageBrowserTransport.__new__(PrivateMessageBrowserTransport)
        transport.timeout_ms = 200
        transport._active_gate = None
        return transport

    class _RaisingLocator:
        def count(self):
            raise PlaywrightError(
                "Locator.count: Execution context was destroyed, most likely because of a navigation"
            )

    class _FlakyLocator:
        """第 0 个元素报错（节点刚被替换），第 1 个正常可见。"""

        def count(self):
            return 2

        def nth(self, index):
            if index == 0:
                raise PlaywrightError("Element is not attached to the DOM")
            return self._Node()

        class _Node:
            def is_visible(self):
                return True

    def test_destroyed_context_is_treated_as_not_visible(self):
        self.assertEqual(self._transport()._visible(self._RaisingLocator()), [])

    def test_one_broken_node_does_not_hide_the_rest(self):
        self.assertEqual(len(self._transport()._visible(self._FlakyLocator())), 1)

    def test_wait_document_ready_handles_navigation(self):
        class Page:
            def __init__(self, states):
                self.states = list(states)
                self.calls = 0

            def evaluate(self, _script):
                self.calls += 1
                value = self.states.pop(0) if self.states else "complete"
                if isinstance(value, Exception):
                    raise value
                return value

            def wait_for_timeout(self, _ms):
                return None

        transport = self._transport()
        page = Page([PlaywrightError("Execution context was destroyed"), "loading", "complete"])
        self.assertTrue(transport._wait_document_ready(page, threading.Event(), None))
        self.assertEqual(page.calls, 3)

    def test_wait_document_ready_gives_up_after_timeout(self):
        class Page:
            def evaluate(self, _script):
                raise PlaywrightError("Execution context was destroyed")

            def wait_for_timeout(self, _ms):
                return None

        transport = self._transport()
        self.assertFalse(transport._wait_document_ready(Page(), threading.Event(), None))


class DeadBrowserRecoveryTests(unittest.TestCase):
    """浏览器进程没了，下一条发送必须先把浏览器拉起来。

    11-26 19:21 看门狗为打断卡死结束了私信任务的浏览器，之后 ``_new_session`` 继续拿
    已死的句柄建 context，从 19:22 起连续 179 条全部失败，直到人工停止任务。这类失败
    秒级返回，触发不了 480 秒的卡死看门狗，所以不会自己恢复。
    """

    def _transport(self):
        service = Mock()
        service.config.login_timeout_seconds = 30
        transport = PrivateMessageBrowserTransport(service, headless=True)
        transport._browser = Mock()
        transport._browser.is_connected.return_value = True
        return transport

    def _new_session(self, transport):
        context = Mock()
        context.new_page.return_value = Mock()
        transport.service._new_context.return_value = context
        transport._prove_identity = Mock(return_value=(Mock(uid="100", sec_uid="self"), "本地会话"))
        transport._record_identity = Mock(return_value="")
        account = SimpleNamespace(id="a1", uid="100", sec_uid="self")
        with patch("dyops.private_message_browser.has_authenticated_session", return_value=True), \
                patch("dyops.private_message_browser.hide_trust_login"):
            return transport._new_session(account, {"cookies": []}, None, None)

    def test_dead_browser_is_restarted_before_building_context(self):
        transport = self._transport()
        transport._browser.is_connected.return_value = False
        fresh = Mock()
        fresh.is_connected.return_value = True
        restarts = []

        def restart():
            restarts.append(1)
            transport._browser = fresh

        transport.restart_browser = restart

        self._new_session(transport)

        self.assertEqual(len(restarts), 1)
        self.assertIs(transport.service._new_context.call_args.args[0], fresh)

    def test_missing_browser_is_started(self):
        transport = self._transport()
        transport._browser = None
        fresh = Mock()
        restarts = []

        def restart():
            restarts.append(1)
            transport._browser = fresh

        transport.restart_browser = restart

        self._new_session(transport)

        self.assertEqual(len(restarts), 1)
        self.assertIs(transport.service._new_context.call_args.args[0], fresh)

    def test_live_browser_is_reused_without_restart(self):
        transport = self._transport()
        restarts = []
        transport.restart_browser = lambda: restarts.append(1)

        self._new_session(transport)

        self.assertEqual(restarts, [])


if __name__ == "__main__":
    unittest.main()
