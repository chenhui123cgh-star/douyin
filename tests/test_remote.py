"""远程变量 / 远程数据 / 远程函数 的单元测试。

这三个能力是「破解后干不了正事」的支点，所以规则要钉住：
1. 远程策略缓存到期才拉，拉不到用本地缓存，再不行用默认值；
2. 准入令牌必须结构合法且未过期，伪造短串一律拒；
3. 远程不可达时只给宽限期，过了宽限期按未授权处理（不能变成一律放行）；
4. 日限额以远程数据为准，本地删库绕不过去。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.remote import (
    GATE_FUNCTION,
    POLICY_KEY,
    STATE_KEY,
    RemoteGuard,
    RemotePolicy,
    RemoteSession,
)


class FakeClient:
    """模拟 KauthClient 的五个远程方法。"""

    def __init__(self) -> None:
        self.vars: dict = {}
        self.data: dict = {}
        self.functions: dict = {}
        self.down = False
        self.last_remote_error = ""
        self.remote_errors: dict = {}
        self.calls = {"var": 0, "get": 0, "add": 0, "update": 0, "call": 0}

    def remote_var(self, key):
        self.calls["var"] += 1
        if self.down:
            return None
        return self.vars.get(key)

    def remote_get(self, key):
        self.calls["get"] += 1
        if self.down:
            return None
        return self.data.get(key)

    def remote_add(self, key, value):
        self.calls["add"] += 1
        if self.down or key in self.data:
            return False
        self.data[key] = value
        return True

    def remote_update(self, key, value):
        self.calls["update"] += 1
        if self.down or key not in self.data:
            return False
        self.data[key] = value
        return True

    def remote_call(self, name, params):
        self.calls["call"] += 1
        if self.down:
            return None
        handler = self.functions.get(name)
        return handler(params) if handler else None


def _token(future: int = 3600) -> str:
    return "a" * 32, time.time() + future


class PolicyTests(unittest.TestCase):
    def test_parse_tolerates_bad_values(self):
        policy = RemotePolicy.parse(
            '{"kill_switch": "true", "daily_task_limit": "5", "min_version": "1.2.0"}'
        )
        self.assertTrue(policy.kill_switch)
        self.assertEqual(policy.daily_task_limit, 5)
        self.assertEqual(policy.min_version, "1.2.0")

        broken = RemotePolicy.parse("not-json")
        self.assertFalse(broken.kill_switch)
        self.assertEqual(broken.daily_task_limit, 0)

    def test_policy_is_cached_until_ttl(self):
        client = FakeClient()
        client.vars[POLICY_KEY] = '{"daily_task_limit": 3}'
        clock = [1000.0]
        session = RemoteSession(client, ttl_seconds=60, clock=lambda: clock[0])

        self.assertEqual(session.policy().daily_task_limit, 3)
        client.vars[POLICY_KEY] = '{"daily_task_limit": 9}'
        self.assertEqual(session.policy().daily_task_limit, 3)
        self.assertEqual(client.calls["var"], 1)

        clock[0] += 120
        self.assertEqual(session.policy().daily_task_limit, 9)
        self.assertEqual(client.calls["var"], 2)

    def test_policy_falls_back_to_disk_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "remote_cache.json"
            client = FakeClient()
            client.vars[POLICY_KEY] = '{"daily_task_limit": 7}'
            RemoteSession(client, cache_path=cache, clock=lambda: 1000.0).policy()
            self.assertTrue(cache.is_file())

            offline = FakeClient()
            offline.down = True
            session = RemoteSession(offline, cache_path=cache, clock=lambda: 2000.0)
            self.assertEqual(session.policy().daily_task_limit, 7)

    def test_defaults_when_nothing_available(self):
        session = RemoteSession(FakeClient(), clock=lambda: 1000.0)
        policy = session.policy()
        self.assertFalse(policy.kill_switch)
        self.assertEqual(policy.daily_task_limit, 0)


class StateTests(unittest.TestCase):
    def test_save_state_adds_then_updates(self):
        client = FakeClient()
        session = RemoteSession(client, clock=lambda: 1000.0)

        self.assertTrue(session.save_state({"tasks_today": 1}))
        self.assertEqual(client.calls["update"], 1)  # 先 update，失败
        self.assertEqual(client.calls["add"], 1)     # 再 add，成功
        self.assertEqual(json.loads(client.data[STATE_KEY])["tasks_today"], 1)

        self.assertTrue(session.save_state({"tasks_today": 2}))
        self.assertEqual(client.calls["update"], 2)
        self.assertEqual(client.calls["add"], 1)

    def test_state_reads_empty_when_offline(self):
        client = FakeClient()
        client.down = True
        session = RemoteSession(client, clock=lambda: 1000.0)
        self.assertEqual(session.state(), {})


class GuardTests(unittest.TestCase):
    def _guard(self, client, clock, version="1.0.0"):
        session = RemoteSession(client, clock=lambda: clock[0])
        return RemoteGuard(session, app_version=version, device_id="dev-1", user_id="user-1")

    def test_preflight_blocks_on_kill_switch(self):
        client = FakeClient()
        client.vars[POLICY_KEY] = '{"kill_switch": true, "notice": "维护中"}'
        guard = self._guard(client, [1000.0])
        ok, msg = guard.preflight()
        self.assertFalse(ok)
        self.assertIn("维护中", msg)

    def test_preflight_blocks_on_min_version(self):
        client = FakeClient()
        client.vars[POLICY_KEY] = '{"min_version": "2.0.0"}'
        guard = self._guard(client, [1000.0], version="1.0.0")
        ok, msg = guard.preflight()
        self.assertFalse(ok)
        self.assertIn("2.0.0", msg)

    def test_task_allowed_and_counted(self):
        client = FakeClient()
        clock = [1000.0]
        token, expire = _token(future=1800)
        client.functions[GATE_FUNCTION] = lambda params: json.dumps(
            {"ok": True, "token": token, "expire": int(expire)}
        )
        guard = self._guard(client, clock)

        ok, msg = guard.check_task("VideoTask")
        self.assertTrue(ok, msg)
        self.assertTrue(guard.token_fingerprint())

        saved = json.loads(client.data[STATE_KEY])
        self.assertEqual(saved["tasks_today"], 1)
        self.assertEqual(saved["device"], "dev-1")
        self.assertEqual(saved["day"], datetime.now().strftime("%Y-%m-%d"))

    def test_gate_receives_flat_fallback_param(self):
        """后台函数没逐个声明参数时，靠 p 这一条也能取到值。"""
        client = FakeClient()
        seen = {}

        def handler(params):
            seen.update(params)
            token, expire = _token()
            return json.dumps({"ok": True, "token": token, "expire": int(expire)})

        client.functions[GATE_FUNCTION] = handler
        guard = self._guard(client, [1000.0])
        ok, msg = guard.check_task("VideoTask")
        self.assertTrue(ok, msg)

        self.assertEqual(seen["action"], "VideoTask")
        self.assertEqual(seen["device"], "dev-1")
        flat = seen["p"]
        for piece in ("action=VideoTask", "user=", "device=dev-1",
                      "version=", "ts=1000", "tasks_today=0"):
            self.assertIn(piece, flat)
        self.assertNotIn("p=", flat)

    def test_task_denied_when_function_says_no(self):
        client = FakeClient()
        client.functions[GATE_FUNCTION] = lambda params: json.dumps(
            {"ok": False, "msg": "设备数超限"}
        )
        guard = self._guard(client, [1000.0])
        ok, msg = guard.check_task("VideoTask")
        self.assertFalse(ok)
        self.assertIn("设备数超限", msg)

    def test_task_denied_on_short_or_expired_token(self):
        client = FakeClient()
        client.functions[GATE_FUNCTION] = lambda params: json.dumps(
            {"ok": True, "token": "1", "expire": int(time.time()) + 600}
        )
        guard = self._guard(client, [1000.0])
        self.assertFalse(guard.check_task("VideoTask")[0])

        real_clock = [time.time()]
        client.functions[GATE_FUNCTION] = lambda params: json.dumps(
            {"ok": True, "token": "b" * 32, "expire": int(time.time()) - 10}
        )
        self.assertFalse(self._guard(client, real_clock).check_task("VideoTask")[0])

    def test_daily_limit_from_remote_state(self):
        client = FakeClient()
        today = datetime.now().strftime("%Y-%m-%d")
        client.data[STATE_KEY] = json.dumps({"day": today, "tasks_today": 2})
        client.vars[POLICY_KEY] = '{"daily_task_limit": 2}'
        guard = self._guard(client, [1000.0])

        ok, msg = guard.check_task("VideoTask")
        self.assertFalse(ok)
        self.assertIn("今日任务次数已用完", msg)
        self.assertEqual(client.calls["call"], 0)  # 超限就不该再打远程函数

    def test_counter_resets_on_new_day(self):
        client = FakeClient()
        client.data[STATE_KEY] = json.dumps({"day": "2000-01-01", "tasks_today": 99})
        client.vars[POLICY_KEY] = '{"daily_task_limit": 2}'
        token, expire = _token(1800)
        client.functions[GATE_FUNCTION] = lambda params: json.dumps(
            {"ok": True, "token": token, "expire": int(expire)}
        )
        guard = self._guard(client, [1000.0])
        ok, msg = guard.check_task("VideoTask")
        self.assertTrue(ok, msg)
        self.assertEqual(json.loads(client.data[STATE_KEY])["tasks_today"], 1)

    def test_offline_grace_then_deny(self):
        client = FakeClient()
        clock = [1000.0]
        token, expire = _token(future=3600)
        client.functions[GATE_FUNCTION] = lambda params: json.dumps(
            {"ok": True, "token": token, "expire": int(expire)}
        )
        guard = self._guard(client, clock)
        self.assertTrue(guard.check_task("VideoTask")[0])

        # 断网 5 分钟：宽限期 60 分钟内、令牌未过期，允许继续
        client.down = True
        clock[0] += 300
        ok, _ = guard.check_task("VideoTask")
        self.assertTrue(ok)

        # 断网 2 小时：超过宽限期，拒绝
        clock[0] += 7200
        ok, msg = guard.check_task("VideoTask")
        self.assertFalse(ok)
        self.assertIn("无法连接授权服务器", msg)

    def test_first_call_offline_is_denied(self):
        client = FakeClient()
        client.down = True
        guard = self._guard(client, [1000.0])
        ok, msg = guard.check_task("VideoTask")
        self.assertFalse(ok)
        self.assertIn("无法连接授权服务器", msg)

    def test_offline_reason_carries_client_error(self):
        """连不上时要把 SDK 的真实报错带出来，否则只能看到一句「检查网络」。"""
        client = FakeClient()
        client.down = True
        client.last_remote_error = "code=403，函数未授权给当前程序"
        guard = self._guard(client, [1000.0])
        ok, msg = guard.check_task("VideoTask")
        self.assertFalse(ok)
        self.assertIn("函数未授权给当前程序", msg)


class ParamShapeTests(unittest.TestCase):
    """远程函数入参形状。官方三份对接文档都要求数组，这里钉住不许改回字典。"""

    def test_dict_becomes_param_list(self):
        from dyops.kauth_client import _to_param_list

        params = {"user": "USER001", "ts": 1761999999, "flag": True}
        self.assertEqual(
            _to_param_list(params),
            [
                {"paramName": "user", "paramValue": "USER001"},
                {"paramName": "ts", "paramValue": "1761999999"},
                {"paramName": "flag", "paramValue": "True"},
            ],
        )

    def test_list_passes_through(self):
        from dyops.kauth_client import _to_param_list

        params = [{"paramName": "a", "paramValue": 1}]
        self.assertEqual(_to_param_list(params), [{"paramName": "a", "paramValue": "1"}])

    def test_unknown_shape_is_empty(self):
        from dyops.kauth_client import _to_param_list

        self.assertEqual(_to_param_list(None), [])


class NumberParseTests(unittest.TestCase):
    """Lua 的 tostring 会把 17 亿写成 1.7935446E9，expire 必须是这个也能认。"""

    def test_scientific_notation_is_accepted(self):
        from dyops.remote import _as_int

        self.assertEqual(_as_int("1.7935446E9", 0), 1793544600)
        self.assertEqual(_as_int("1.7935446e+09", 0), 1793544600)
        self.assertEqual(_as_int(1793544600.0, 0), 1793544600)
        self.assertEqual(_as_int("1793544600", 0), 1793544600)

    def test_garbage_falls_back(self):
        from dyops.remote import _as_int

        self.assertEqual(_as_int("abc", -1), -1)
        self.assertEqual(_as_int(None, 7), 7)


class ProbeTests(unittest.TestCase):
    """自检只回答「通没通」，不能因为业务拒绝就报成通道故障。"""

    def _session(self, client):
        return RemoteSession(client, clock=lambda: 1000.0)

    def test_all_three_ok(self):
        client = FakeClient()
        client.vars[POLICY_KEY] = '{"daily_task_limit": 0}'
        client.data[STATE_KEY] = '{"day": "2026-11-02"}'
        client.functions[GATE_FUNCTION] = lambda params: '{"ok": true}'
        rows = self._session(client).probe()
        self.assertEqual([name for name, _, _ in rows], ["远程变量", "远程数据", "远程函数"])
        self.assertEqual({state for _, state, _ in rows}, {"ok"})

    def test_configured_but_empty(self):
        client = FakeClient()
        client.vars[POLICY_KEY] = ""
        client.data[STATE_KEY] = ""
        client.functions[GATE_FUNCTION] = lambda params: ""
        states = {name: state for name, state, _ in self._session(client).probe()}
        self.assertEqual(states["远程变量"], "empty")
        self.assertEqual(states["远程数据"], "empty")
        self.assertEqual(states["远程函数"], "empty")

    def test_down_reports_reason(self):
        client = FakeClient()
        client.down = True
        client.remote_errors = {"远程变量": "code=403，未开通远程变量"}
        rows = self._session(client).probe()
        states = {name: (state, detail) for name, state, detail in rows}
        self.assertEqual(states["远程变量"][0], "error")
        self.assertIn("未开通远程变量", states["远程变量"][1])
        self.assertEqual(states["远程数据"][0], "error")
        self.assertEqual(states["远程函数"][0], "error")

    def test_missing_function_is_error_not_ok(self):
        client = FakeClient()
        # 函数没在后台建，remote_call 返回 None
        rows = {name: state for name, state, _ in self._session(client).probe()}
        self.assertEqual(rows["远程函数"], "error")

    def test_absent_data_key_is_empty_not_error(self):
        """首次运行时远程数据 key 还不存在，不能报成「没开通」。"""
        client = FakeClient()
        client.remote_errors = {"远程数据": "code=404，数据不存在"}
        rows = {name: state for name, state, _ in self._session(client).probe()}
        self.assertEqual(rows["远程数据"], "empty")

    def test_offline_reason_falls_back_to_function_error(self):
        client = FakeClient()
        client.down = True
        client.last_remote_error = ""
        client.remote_errors = {"远程函数": "code=403，未开通远程函数"}
        guard = RemoteGuard(
            self._session(client), app_version="1.0.0", device_id="d", user_id="u"
        )
        ok, msg = guard.check_task("VideoTask")
        self.assertFalse(ok)
        self.assertIn("未开通远程函数", msg)


if __name__ == "__main__":
    unittest.main()
