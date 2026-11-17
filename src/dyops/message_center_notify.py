"""消息聚合的 Webhook 推送（飞书 / 钉钉），只用标准库。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
import urllib.request
from typing import Dict, List, Tuple

TIMEOUT = 10


def _post_json(url: str, payload: Dict[str, object]) -> Tuple[bool, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json; charset=utf-8"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read().decode("utf-8", "replace")
            ok, detail = _parse_response(body)
            return ok, detail
    except Exception as error:  # noqa: BLE001 - 网络错误统一返回文本给界面
        return False, str(error)[:200]


def _parse_response(body: str) -> Tuple[bool, str]:
    """飞书/钉钉都用 HTTP 200 + 业务码判断，业务码非 0 视为失败。"""
    try:
        parsed = json.loads(body or "{}")
    except ValueError:
        return False, (body or "返回内容无法解析")[:200]
    for key in ("code", "errcode", "StatusCode"):
        if key in parsed:
            code = parsed.get(key)
            try:
                numeric = int(code)
            except (TypeError, ValueError):
                return False, str(code)[:200]
            return (numeric == 0), str(parsed.get("msg") or parsed.get("errmsg") or code)
    return True, "ok"


def _dingtalk_signed_url(url: str, secret: str) -> str:
    """钉钉自定义机器人加签：timestamp + 换行 + secret 做 HmacSHA256 再 base64+urlencode。"""
    if not secret:
        return url
    timestamp = str(int(time.time() * 1000))
    string_to_sign = "{}\n{}".format(timestamp, secret)
    digest = hmac.new(
        secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    separator = "&" if "?" in url else "?"
    return "{}{}timestamp={}&sign={}".format(url, separator, timestamp, sign)


def send_message(config: Dict[str, object], title: str, lines: List[str]) -> Tuple[bool, str]:
    """按配置推一条文本消息。返回 (是否成功, 说明)。"""
    kind = str(config.get("webhook_type") or "none").strip().lower()
    if kind not in ("feishu", "dingtalk"):
        return False, "未配置推送平台"
    text = title if not lines else "{}\n{}".format(title, "\n".join(lines))
    if kind == "feishu":
        url = str(config.get("webhook_url_feishu") or "").strip()
        if not url:
            return False, "未填写飞书 Webhook 地址"
        return _post_json(url, {"msg_type": "text", "content": {"text": text}})
    url = str(config.get("webhook_url_dingtalk") or "").strip()
    if not url:
        return False, "未填写钉钉 Webhook 地址"
    signed = _dingtalk_signed_url(url, str(config.get("webhook_secret_dingtalk") or "").strip())
    return _post_json(signed, {"msgtype": "text", "text": {"content": text}})


def send_test(config: Dict[str, object]) -> Tuple[bool, str]:
    return send_message(config, "抖鲸私信助手 · 消息聚合测试推送", ["收到这条说明 Webhook 配置可用。"])
