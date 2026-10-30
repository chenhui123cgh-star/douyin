"""代理地址的解析、拉取与连通性检测。

背景：设置里的「代理IP管理 / 全局代理」以前只有界面（点按钮弹「当前为 UI 预览」），
浏览器启动时根本没带代理。这个模块把「地址 → Playwright proxy 参数」和
「拉取 / 测活」补齐，供数据库与浏览器服务共用。

地址支持三种写法（都可以带账号密码）：
    127.0.0.1:7890
    http://user:pass@127.0.0.1:7890
    socks5://user:pass@127.0.0.1:1080
"""
from __future__ import annotations

import re
import socket
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

# 从服务商返回的文本/JSON 里捞 host:port（允许带 scheme 和账号密码）
_ADDRESS_RE = re.compile(
    r"((?:[a-zA-Z0-9]+://)?(?:[\w.%~\-]+:[\w.%~\-]+@)?[A-Za-z0-9.\-]+:\d{2,5})"
)

_SUPPORTED_SCHEMES = ("http", "https", "socks5", "socks5h")

# 测活时优先访问抖音（代理通常只放行目标站点），失败再退到通用地址
_PROBE_URLS = ("https://www.douyin.com/", "http://www.gstatic.com/generate_204")


def normalize(address: str, kind: str = "http") -> str:
    """补全 scheme，返回 ``scheme://[user:pass@]host:port``（空值原样返回空）。"""
    text = str(address or "").strip()
    if not text:
        return ""
    if "://" not in text:
        scheme = (str(kind or "http").strip().lower() or "http")
        if scheme not in _SUPPORTED_SCHEMES:
            scheme = "http"
        text = scheme + "://" + text
    return text


def parse(address: str, kind: str = "http") -> Optional[Dict[str, str]]:
    """转成 Playwright ``launch(proxy=...)`` 需要的结构；地址不合法返回 None。"""
    text = normalize(address, kind)
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    host = parsed.hostname
    port = parsed.port
    scheme = (parsed.scheme or "http").lower()
    if not host or not port or scheme not in _SUPPORTED_SCHEMES:
        return None
    proxy: Dict[str, str] = {"server": "{}://{}:{}".format(scheme, host, port)}
    if parsed.username:
        proxy["username"] = unquote(parsed.username)
        proxy["password"] = unquote(parsed.password or "")
    return proxy


def requests_proxies(address: str, kind: str = "http") -> Optional[Dict[str, str]]:
    """转成 requests 的 proxies 参数（socks5 需 PySocks，这里只做 http/https）。"""
    proxy = parse(address, kind)
    if not proxy:
        return None
    server = proxy["server"]
    if server.startswith("socks"):
        return None
    auth = ""
    if proxy.get("username"):
        auth = "{}:{}@".format(
            quote(proxy["username"], safe=""), quote(proxy.get("password", ""), safe="")
        )
    url = "http://" + auth + server.split("://", 1)[-1]
    return {"http": url, "https": url}


def _walk_json(node, out: List[str]) -> None:
    """从 JSON 里挖出 ip/port 组合（服务商最常见的返回格式）。"""
    if isinstance(node, dict):
        ip = node.get("ip") or node.get("host") or node.get("server") or node.get("addr")
        port = node.get("port")
        user = node.get("user") or node.get("username")
        password = node.get("pass") or node.get("password") or node.get("pwd")
        if ip and port and str(ip).count(":") <= 1:
            text = "{}:{}".format(ip, port)
            if user and password:
                text = "{}:{}@{}".format(user, password, text)
            out.append(text)
        for value in node.values():
            _walk_json(value, out)
    elif isinstance(node, list):
        for item in node:
            _walk_json(item, out)


def extract(text: str, kind: str = "http") -> List[str]:
    """从服务商返回的文本（纯文本 / JSON / 混合）里提取代理，去重保序。"""
    raw = str(text or "")
    candidates: List[str] = []
    # 1) JSON：ip 与 port 分成两个字段的情况，正则抓不到，得按结构挖
    try:
        import json

        _walk_json(json.loads(raw), candidates)
    except Exception:  # noqa: BLE001 - 不是 JSON 就走正则
        pass
    # 2) 正则兜底：纯文本每行一个、或 JSON 里直接是 "host:port" 字符串
    candidates.extend(match.group(1) for match in _ADDRESS_RE.finditer(raw))

    found: List[str] = []
    for item in candidates:
        address = normalize(item, kind)
        if address and address not in found:
            found.append(address)
    return found


def fetch(api_url: str, kind: str = "http", timeout: float = 20.0) -> List[str]:
    """调用服务商提取链接，返回候选代理列表。"""
    import requests

    response = requests.get(str(api_url).strip(), timeout=timeout)
    response.raise_for_status()
    return extract(response.text, kind)


def check(address: str, kind: str = "http", timeout: float = 15.0) -> Tuple[bool, int, str]:
    """测一个代理是否可用，返回 ``(是否可用, 延迟毫秒, 说明)``。

    http/https 走 requests 真发一次请求（含代理认证）；
    socks5 只做 TCP 可达性检测（requests 走 socks 需要额外装 PySocks）。
    """
    proxy = parse(address, kind)
    if not proxy:
        return False, 0, "地址格式不对"

    server = proxy["server"]
    if server.startswith("socks"):
        parsed = urlparse(server)
        started = time.monotonic()
        try:
            with socket.create_connection((parsed.hostname, parsed.port), timeout=timeout):
                pass
        except OSError as error:
            return False, 0, "连接失败：{}".format(error)
        return True, int((time.monotonic() - started) * 1000), "socks 端口可达"

    proxies = requests_proxies(address, kind)
    if not proxies:
        return False, 0, "地址格式不对"
    import requests

    last_error = ""
    for url in _PROBE_URLS:
        started = time.monotonic()
        try:
            requests.get(url, proxies=proxies, timeout=timeout)
            return True, int((time.monotonic() - started) * 1000), ""
        except Exception as error:  # noqa: BLE001 - 任何网络异常都算不可用
            last_error = str(error).splitlines()[0][:80] if str(error) else error.__class__.__name__
    return False, 0, last_error or "连接失败"
