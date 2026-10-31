"""代理地址解析、列表维护与生效优先级的单元测试。

背景：设置里的代理以前只有界面（按钮弹「当前为 UI 预览」），浏览器启动时不带代理。
现在补齐了「解析 → 入库 → 按账号/全局解析 → 传进 Playwright context」这条链路，
这里把关键规则钉住，避免以后改坏。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops import proxy
from dyops.database import Database
from dyops.models import AccountProfile


class ProxyParseTests(unittest.TestCase):
    def test_plain_host_port_gets_default_scheme(self):
        self.assertEqual(proxy.parse("127.0.0.1:7890"), {"server": "http://127.0.0.1:7890"})

    def test_auth_is_split_out(self):
        parsed = proxy.parse("user:pass@1.2.3.4:8080")
        self.assertEqual(parsed["server"], "http://1.2.3.4:8080")
        self.assertEqual(parsed["username"], "user")
        self.assertEqual(parsed["password"], "pass")

    def test_socks5_kept_as_is(self):
        parsed = proxy.parse("socks5://u:p@5.6.7.8:1080")
        self.assertEqual(parsed["server"], "socks5://5.6.7.8:1080")
        self.assertEqual(parsed["username"], "u")

    def test_invalid_address_returns_none(self):
        self.assertIsNone(proxy.parse(""))
        self.assertIsNone(proxy.parse("没有端口"))

    def test_normalize_keeps_existing_scheme(self):
        self.assertEqual(proxy.normalize("http://h:1"), "http://h:1")
        self.assertEqual(proxy.normalize("h:1", "socks5"), "socks5://h:1")

    def test_normalize_rejects_garbage(self):
        """手抖输入的东西不能被当成代理存进库。

        以前 normalize 只补 scheme 不校验，「这不是一个地址」会变成
        http://这不是一个地址 存进库；这种地址 parse 不出来，
        浏览器静默走直连——用户以为挂代理，其实裸奔。
        """
        for bad in (
            "这不是一个地址",
            "随便写点什么:8080",
            "1.2.3.4",          # 没端口
            "1.2.3.4:99999",    # 端口越界
            "abc:def",          # 端口不是数字
            "",
            "http://",
        ):
            self.assertEqual(proxy.normalize(bad), "", "应拒绝: {!r}".format(bad))

    def test_normalize_accepts_real_world_forms(self):
        for good in (
            "127.0.0.1:7890",
            "proxy:3128",                  # 内网单段主机名
            "proxy.example.com:8080",
            "user:pass@1.2.3.4:8080",
            "socks5://u:p@5.6.7.8:1080",
        ):
            self.assertTrue(proxy.normalize(good), "应接受: {!r}".format(good))

    def test_extract_plain_text(self):
        found = proxy.extract("1.1.1.1:8080\n2.2.2.2:9090")
        self.assertEqual(found, ["http://1.1.1.1:8080", "http://2.2.2.2:9090"])

    def test_extract_json_split_fields(self):
        """服务商常见格式：ip 与 port 是两个字段，正则抓不到，必须按结构挖。"""
        text = '{"data":[{"ip":"1.1.1.1","port":8080},{"ip":"2.2.2.2","port":9090,"username":"u","password":"p"}]}'
        found = proxy.extract(text)
        self.assertIn("http://1.1.1.1:8080", found)
        self.assertIn("http://u:p@2.2.2.2:9090", found)

    def test_extract_json_host_port_string(self):
        self.assertEqual(proxy.extract('{"proxy":"3.3.3.3:7070"}'), ["http://3.3.3.3:7070"])

    def test_extract_dedupes_and_handles_garbage(self):
        self.assertEqual(proxy.extract("1.1.1.1:8080 1.1.1.1:8080"), ["http://1.1.1.1:8080"])
        self.assertEqual(proxy.extract("没有地址"), [])


class ProxyStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self._temp.name) / "proxy.db")
        self.database.initialize()
        self.account_id = self.database.create_account(
            "号", b"state", AccountProfile(nickname="号")
        )

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_add_dedupes_and_normalizes(self):
        added = self.database.add_proxies(["1.1.1.1:8080", "1.1.1.1:8080", "http://2.2.2.2:9090"])
        self.assertEqual(added, 2)
        addresses = [row["address"] for row in self.database.list_proxies()]
        self.assertIn("http://1.1.1.1:8080", addresses)
        self.assertIn("http://2.2.2.2:9090", addresses)

    def test_status_update_matches_bare_address(self):
        """测活时传的是 host:port，库里存的是 http://host:port，必须能匹配上。"""
        self.database.add_proxies(["10.0.0.1:8080"])
        self.database.set_proxy_status("10.0.0.1:8080", "dead", 0)
        row = self.database.list_proxies()[0]
        self.assertEqual(row["status"], "dead")
        self.assertEqual(self.database.clear_dead_proxies(), 1)
        self.assertEqual(self.database.list_proxies(), [])

    def test_delete_matches_bare_address(self):
        self.database.add_proxies(["10.0.0.2:8080"])
        self.assertEqual(self.database.delete_proxies(["10.0.0.2:8080"]), 1)
        self.assertEqual(self.database.list_proxies(), [])

    def test_resolve_priority(self):
        """账号单独指定 > 账号直连 > 全局 > 无。"""
        self.assertEqual(self.database.resolve_proxy_for_account(self.account_id), "")

        self.database.set_global_proxy("5.5.5.5:8080")
        self.assertEqual(
            self.database.resolve_proxy_for_account(self.account_id), "http://5.5.5.5:8080"
        )

        self.database.set_account_proxy(self.account_id, "direct")
        self.assertEqual(self.database.resolve_proxy_for_account(self.account_id), "")

        self.database.set_account_proxy(self.account_id, "9.9.9.9:9999")
        self.assertEqual(
            self.database.resolve_proxy_for_account(self.account_id), "9.9.9.9:9999"
        )

    def test_global_proxy_is_normalized(self):
        self.database.set_global_proxy("127.0.0.1:7890")
        self.assertEqual(self.database.global_proxy(), "http://127.0.0.1:7890")

    def test_unknown_account_falls_back_to_global(self):
        self.database.set_global_proxy("5.5.5.5:8080")
        self.assertEqual(
            self.database.resolve_proxy_for_account("不存在"), "http://5.5.5.5:8080"
        )


if __name__ == "__main__":
    unittest.main()
