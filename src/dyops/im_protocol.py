"""抖音网页版私信 IM 协议的本地实现（全部自写编解码）。

为什么自己写：参考产品把协议实现打包成混淆 JS，直接复用有版权风险，也不好维护。
这里只沿用**逆向得到的事实**——报文字段号、类型与业务常量——编码器、解码器、
报文组装都在本文件内独立实现，不依赖 protobuf 库，也不复制任何第三方代码。

报文形态（protobuf wire format，字段号来自逆向）：

```
ImRequestShell (顶层)
  1  varint   seq
  2  varint   seq2
  3  string   sdk 版本        "0.1.8"
  4  string   ""              （保留）
  5  varint   3
  6  varint   flag6           0
  7  string   sdk 分支标识
  8  bytes    内层：tag(方法号) + payload
  9  string   "0"
  11 string   app_name        "douyin_pc"
  14 string   inbox_type      "360000"
  15 repeated Kv{1:key,2:value}   （浏览器/会话信息，见 _standard_kvs）
  18 varint   1
  21 string   app_tag         "douyin_web"
  22 string   web_sdk         "web_sdk"
```

方法号：建会话 609、发消息 100、会话列表 1001、按锚点拉消息 2043、
用户消息 2048、成员列表 2055。

发送 payload（方法号 100 的内层）：
```
  1  string conversation_id
  2  varint 1
  3  varint conversation_short_id（可选）
  4  string JSON 正文 {aweType:700,type:0,richTextInfos:[],text}
  5  repeated Kv   s:mentioned_users / s:client_message_id / s:stime
  6  varint 7
  7  string conversation_ticket（可选）
  8  string client_message_id
```
建会话 payload：
```
  1  varint 1
  2  varint 自己 uid（重复字段）
  2  varint 对方 uid（重复字段）
```
"""

from __future__ import annotations

import json
import random
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from uuid import uuid4


IM_API_ORIGIN = "https://imapi.douyin.com"
CREATE_CONVERSATION_PATH = "/v2/conversation/create"
SEND_MESSAGE_PATH = "/v1/message/send"
PARTICIPANTS_LIST_PATH = "/v1/conversation/participants_list"

METHOD_CREATE_CONVERSATION = 609
METHOD_SEND_MESSAGE = 100
METHOD_CONVERSATION_INFO = 610
METHOD_STRANGER_CONVERSATION_LIST = 1000
METHOD_CONVERSATION_LIST = 1001
METHOD_MESSAGE_BY_CONVERSATION = 301
METHOD_MESSAGE_BY_INIT = 2043
METHOD_USER_MESSAGE = 2048
METHOD_PARTICIPANTS_LIST = 2055

SDK_VERSION = "0.1.8"
SDK_BRANCH = "0d50935:feat/pc-im-group"
APP_NAME = "douyin_pc"
APP_TAG = "douyin_web"
WEB_SDK = "web_sdk"
INBOX_TYPE = "360000"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0"
)


# ---------------------------------------------------------------- 编码原语


def varint(value: int) -> bytes:
    number = int(value)
    if number < 0:
        raise ValueError("varint 不支持负数")
    out = bytearray()
    while number >= 0x80:
        out.append((number & 0x7F) | 0x80)
        number >>= 7
    out.append(number)
    return bytes(out)


def tag(field: int, wire: int) -> bytes:
    return varint((int(field) << 3) | int(wire))


def varint_field(field: int, value: int) -> bytes:
    return tag(field, 0) + varint(value)


def bytes_field(field: int, payload: bytes) -> bytes:
    data = bytes(payload)
    return tag(field, 2) + varint(len(data)) + data


def string_field(field: int, text: object) -> bytes:
    return bytes_field(field, str(text if text is not None else "").encode("utf-8"))


def kv_message(key: str, value: object) -> bytes:
    return string_field(1, key) + string_field(2, "" if value is None else value)


def kv_field(field: int, key: str, value: object) -> bytes:
    return bytes_field(field, kv_message(key, value))


# ---------------------------------------------------------------- 报文组装


def _standard_kvs(
    user_agent: str = DEFAULT_USER_AGENT,
    screen_width: int = 1440,
    screen_height: int = 810,
    referer: str = "",
    identity_token: str = "",
    device_id: str = "",
    conv_sign: str = "",
    include_identity: bool = True,
) -> List[Tuple[str, str]]:
    """浏览器指纹 KV：字段内容按网页版私信实际请求里的同一组键值。

    ``include_identity=False`` 时不带空的 ``identity_security_aid``：网页版首屏
    拉取（get_message_by_init）真实请求里没有这一项，多带一个空值 KV 会被服务端
    当成畸形报文（回执 method=0），所以按接口分别取用。
    """
    items: List[Tuple[str, str]] = []
    if identity_token:
        items.append(("identity_security_token", json.dumps({"token": identity_token}, ensure_ascii=False)))
    if device_id:
        items.append(("identity_security_device_id", str(device_id)))
    if include_identity:
        items.append(("identity_security_aid", ""))
    items.extend(
        [
            ("session_aid", "6383"),
            ("session_did", "0"),
            ("app_name", APP_NAME),
            ("priority_region", "cn"),
            ("user_agent", user_agent),
            ("cookie_enabled", "true"),
            ("browser_language", "zh-CN"),
            ("browser_platform", "Win32"),
            ("browser_name", "Mozilla"),
            ("browser_version", user_agent.replace("Mozilla/", "", 1) or "5.0"),
            ("browser_online", "true"),
            ("screen_width", str(screen_width)),
            ("screen_height", str(screen_height)),
            ("referer", referer),
            ("timezone_name", "Asia/Shanghai"),
            ("deviceId", "0"),
            ("is-retry", "0"),
        ]
    )
    if conv_sign:
        items.append(("conv_sign", str(conv_sign)))
    return items


def request_shell(
    inner: bytes,
    kvs: Optional[Sequence[Tuple[str, str]]] = None,
    seq: Optional[int] = None,
    seq2: Optional[int] = None,
    flag6: int = 0,
) -> bytes:
    """把「方法号 + payload」包成网页版私信用的顶层报文。"""
    seq_value = int(seq) if seq is not None else 100 + random.randint(0, 799)
    seq2_value = int(seq2) if seq2 is not None else 10000 + random.randint(0, 4999)
    parts = [
        varint_field(1, seq_value),
        varint_field(2, seq2_value),
        string_field(3, SDK_VERSION),
        string_field(4, ""),
        varint_field(5, 3),
        varint_field(6, int(flag6)),
        string_field(7, SDK_BRANCH),
        bytes_field(8, inner),
        string_field(9, "0"),
        string_field(11, APP_NAME),
        string_field(14, INBOX_TYPE),
    ]
    for key, value in kvs or []:
        parts.append(kv_field(15, key, value))
    parts.extend(
        [
            varint_field(18, 1),
            string_field(21, APP_TAG),
            string_field(22, WEB_SDK),
        ]
    )
    return b"".join(parts)


def create_conversation_body(
    self_uid: int,
    peer_uid: int,
    user_agent: str = DEFAULT_USER_AGENT,
    seq: Optional[int] = None,
) -> bytes:
    """建会话（已存在则返回既有会话）。"""
    payload = varint_field(1, 1) + varint_field(2, int(self_uid)) + varint_field(2, int(peer_uid))
    inner = bytes_field(METHOD_CREATE_CONVERSATION, payload)
    return request_shell(
        inner,
        kvs=_standard_kvs(user_agent=user_agent, referer=""),
        seq=seq if seq is not None else METHOD_CREATE_CONVERSATION,
    )


def send_text_body(
    conversation_id: str,
    text: str,
    conversation_short_id: Optional[int] = None,
    client_message_id: str = "",
    stime: Optional[str] = None,
    conversation_ticket: str = "",
    identity_token: str = "",
    device_id: str = "",
    conv_sign: str = "",
    user_agent: str = DEFAULT_USER_AGENT,
    seq: Optional[int] = None,
) -> bytes:
    """发文本消息。正文用网页版同款 JSON（aweType=700 表示纯文本）。"""
    client_id = client_message_id or str(uuid4())
    stamp = stime or "{}.{}".format(int(time.time()), random.randint(1000, 9999))
    body_json = json.dumps(
        {"aweType": 700, "type": 0, "richTextInfos": [], "text": str(text)},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    payload = bytearray()
    payload += string_field(1, conversation_id)
    payload += varint_field(2, 1)
    if conversation_short_id:
        payload += varint_field(3, int(conversation_short_id))
    payload += string_field(4, body_json)
    payload += bytes_field(5, string_field(1, "s:mentioned_users") + string_field(2, ""))
    payload += bytes_field(5, string_field(1, "s:client_message_id") + string_field(2, client_id))
    payload += bytes_field(5, string_field(1, "s:stime") + string_field(2, stamp))
    payload += varint_field(6, 7)
    if conversation_ticket:
        payload += string_field(7, conversation_ticket)
    payload += string_field(8, client_id)
    inner = bytes_field(METHOD_SEND_MESSAGE, bytes(payload))
    return request_shell(
        inner,
        kvs=_standard_kvs(
            user_agent=user_agent,
            referer="https://www.douyin.com/",
            identity_token=identity_token,
            device_id=device_id,
            conv_sign=conv_sign,
        ),
        seq=seq if seq is not None else METHOD_SEND_MESSAGE,
    )


def send_share_card_body(
    conversation_id: str,
    item_id: str,
    title: str,
    cover_url: str,
    cover_uri: str = "",
    cover_width: int = 720,
    cover_height: int = 1280,
    author_name: str = "",
    client_message_id: str = "",
    stime: Optional[str] = None,
    conversation_short_id: Optional[int] = None,
    conversation_ticket: str = "",
    identity_token: str = "",
    device_id: str = "",
    conv_sign: str = "",
    user_agent: str = DEFAULT_USER_AGENT,
    seq: Optional[int] = None,
    body_json: str = "",
) -> bytes:
    """发「视频分享卡片」。

    抓真实样本反出来的格式：正文 JSON 的 ``aweType`` 是 **800**（纯文本是 700），
    里面带 ``itemId``（作品 id）、标题、封面地址与尺寸；对方客户端据此渲染成可点卡片。
    """
    client_id = client_message_id or str(uuid4())
    stamp = stime or "{}.{}".format(int(time.time()), random.randint(1000, 9999))
    cover = {"uri": cover_uri or "", "url_list": [cover_url] if cover_url else []}
    if not body_json:
        body_json = json.dumps(
        {
            "aweType": 800,
            "awemeType": 0,
            "content_name": author_name,
            "content_title": title,
            "content_thumb": {"uri": "", "url_list": []},
            "cover_url": cover,
            "cover_width": int(cover_width),
            "cover_height": int(cover_height),
            "itemId": str(item_id),
            "is_text": 0,
                "create_id": "",
                "type": 0,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    payload = bytearray()
    payload += string_field(1, conversation_id)
    payload += varint_field(2, 1)
    if conversation_short_id:
        payload += varint_field(3, int(conversation_short_id))
    payload += string_field(4, body_json)
    payload += bytes_field(5, string_field(1, "s:mentioned_users") + string_field(2, ""))
    payload += bytes_field(5, string_field(1, "s:client_message_id") + string_field(2, client_id))
    payload += bytes_field(5, string_field(1, "s:stime") + string_field(2, stamp))
    payload += varint_field(6, 7)
    if conversation_ticket:
        payload += string_field(7, conversation_ticket)
    payload += string_field(8, client_id)
    inner = bytes_field(METHOD_SEND_MESSAGE, bytes(payload))
    return request_shell(
        inner,
        kvs=_standard_kvs(
            user_agent=user_agent,
            referer="https://www.douyin.com/",
            identity_token=identity_token,
            device_id=device_id,
            conv_sign=conv_sign,
        ),
        seq=seq if seq is not None else METHOD_SEND_MESSAGE,
    )


def conversation_list_body(
    user_agent: str = DEFAULT_USER_AGENT,
    seq: Optional[int] = None,
) -> bytes:
    """拉「陌生人消息」会话列表（method 1000，比 DOM 抓取稳）。"""
    payload = varint_field(1, 0) + varint_field(2, 1) + varint_field(3, 1)
    inner = bytes_field(METHOD_STRANGER_CONVERSATION_LIST, payload)
    return request_shell(
        inner,
        kvs=_standard_kvs(user_agent=user_agent, referer=""),
        seq=seq if seq is not None else METHOD_STRANGER_CONVERSATION_LIST,
        flag6=1,
    )


def init_messages_body(
    user_agent: str = DEFAULT_USER_AGENT,
    seq: Optional[int] = None,
) -> bytes:
    """拉首屏会话（method 2043）：一次返回全部会话 + 每个会话最近若干条消息。

    报文按网页版私信真实请求复刻（顶层 field1=2043、内部只有一个 ``f2=0``），
    改字段号或补 KV 都可能让服务端回 ``method=0`` 的空回执。
    """
    inner = bytes_field(METHOD_MESSAGE_BY_INIT, varint_field(2, 0))
    return request_shell(
        inner,
        kvs=_standard_kvs(user_agent=user_agent, referer="", include_identity=False),
        seq=seq if seq is not None else METHOD_MESSAGE_BY_INIT,
        flag6=1,
    )


# ---------------------------------------------------------------- 解码


def read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    shift = 0
    value = 0
    while True:
        if pos >= len(buf):
            raise ValueError("varint 截断")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint 过长")


def parse_fields(buf: bytes) -> Dict[int, List[object]]:
    """把 protobuf 报文解析成 {字段号: [值...]}，够用即可（不做 schema 校验）。"""
    fields: Dict[int, List[object]] = {}
    pos = 0
    while pos < len(buf):
        key, pos = read_varint(buf, pos)
        field_no, wire = key >> 3, key & 0x07
        if wire == 0:
            value, pos = read_varint(buf, pos)
        elif wire == 2:
            length, pos = read_varint(buf, pos)
            value = buf[pos:pos + length]
            pos += length
        elif wire == 5:
            value = buf[pos:pos + 4]
            pos += 4
        elif wire == 1:
            value = buf[pos:pos + 8]
            pos += 8
        else:
            break
        fields.setdefault(field_no, []).append(value)
    return fields


def _as_text(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return "" if value is None else str(value)


def _as_int(value: object, default: int = 0) -> int:
    """报文里的整型字段按 int 取；平台哪天把类型换成字符串也不能让整段解析崩掉。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _payload_of(response: bytes, method: int) -> bytes:
    """回执里业务数据按「方法号」分字段，可能直接挂在顶层，也可能套在字段 6 里。"""
    fields = parse_fields(response)

    def pick(holder, key):
        values = holder.get(key)
        if values and isinstance(values[0], (bytes, bytearray)):
            return bytes(values[0])
        return b""

    direct = pick(fields, method)
    if direct:
        return direct
    wrapper = pick(fields, 6)
    if wrapper:
        inner = parse_fields(wrapper)
        nested = pick(inner, method)
        if nested:
            return nested
        return wrapper
    return b""


def parse_conversation(response: bytes) -> Dict[str, object]:
    """解析建会话回执：会话 id / 短 id / 会话 ticket。"""
    payload = _payload_of(response, METHOD_CREATE_CONVERSATION)
    if not payload:
        payload = response
    outer = parse_fields(payload)
    conv_body = outer.get(1)
    conv = (
        bytes(conv_body[0])
        if conv_body and isinstance(conv_body[0], (bytes, bytearray))
        else payload
    )
    inner = parse_fields(conv)
    short_raw = (inner.get(2) or [0])[0]
    return {
        "conversation_id": _as_text((inner.get(1) or [""])[0]),
        "conversation_short_id": int(short_raw) if isinstance(short_raw, int) else 0,
        "conversation_type": int((inner.get(3) or [0])[0] or 0) if inner.get(3) else 0,
        "conversation_ticket": _as_text((inner.get(4) or [""])[0]),
        "status_text": _as_text((parse_fields(response).get(4) or [""])[0]),
        "raw": response,
    }


def parse_send(response: bytes) -> Dict[str, object]:
    """解析发消息回执：业务码 0 为成功；非 0 时把服务端 JSON 里的提示也带出来。"""
    payload = _payload_of(response, METHOD_SEND_MESSAGE)
    inner = parse_fields(payload) if payload else {}
    code = 0
    if inner.get(3):
        value = inner[3][0]
        # 字段 3 不是 varint（wire type 2 等）说明报文形态变了：不能当 0（成功），
        # 否则被平台拒绝的回复会被记成已发送。
        code = int(value) if isinstance(value, int) else -1
    message_id = _as_text((inner.get(1) or [""])[0])
    detail = _as_text((inner.get(6) or [""])[0]) or _as_text((inner.get(4) or [""])[0])
    status_text = _as_text((parse_fields(response).get(4) or [""])[0])
    if code == 0 and not message_id and not status_text:
        # 报文解析不出来（风控 HTML、加密/改版报文）时不能当成功，否则「假发送」
        code = -1
        detail = detail or "回执不可解析（没有 message_id 也没有状态串）"
    return {
        "code": code,
        "message_id": message_id,
        "detail": detail[:400],
        "status_text": status_text,
        "raw": response,
    }


def looks_ok(response: bytes) -> bool:
    """回执里业务码字段为 0、状态串为 OK 即视为成功。"""
    if not response:
        return False
    result = parse_send(response)
    return int(result.get("code") or 0) == 0 and str(result.get("status_text") or "") in ("OK", "ok", "")


def envelope_ok(response: bytes) -> bool:
    """顶层回执是否 OK（字段 4 == "OK" 且字段 3 == 0）。"""
    if not response:
        return False
    fields = parse_fields(response)
    status = _as_text((fields.get(4) or [""])[0])
    code = int((fields.get(3) or [0])[0] or 0)
    return code == 0 and status.upper() == "OK"


def _iter_strings(fields: Dict[int, List[object]], depth: int = 0) -> Iterable[str]:
    """把报文里所有能读成文本的字段摊平（限深 4 层），用于找会话 id / 摘要。"""
    if depth > 4:
        return
    for values in fields.values():
        for value in values:
            if isinstance(value, int):
                continue
            raw = bytes(value)
            text = _as_text(raw)
            if text and text.isprintable():
                yield text
            if len(raw) > 2 and depth < 4:
                try:
                    nested = parse_fields(raw)
                except ValueError:
                    continue
                if nested:
                    for item in _iter_strings(nested, depth + 1):
                        yield item


def _parse_conversation_entry(buf: bytes) -> Optional[Dict[str, object]]:
    """从一段会话记录里尽量取出会话 id / 昵称 / 摘要 / 未读。

    字段号在网页版里并不稳定（不同版本会挪），所以这里按「形状」识别：
    形如 `0:1:<uid>:<uid>` 的字符串是会话 id；其余较短的文本当候选昵称/摘要。
    """
    try:
        fields = parse_fields(buf)
    except ValueError:
        return None
    texts = list(_iter_strings(fields))
    conversation_id = next((text for text in texts if text.startswith("0:") and text.count(":") == 3), "")
    if not conversation_id:
        return None
    candidates = [
        text for text in texts
        if text != conversation_id and 1 < len(text) <= 60 and not text.startswith("MS4wLjABAAAA")
    ]
    snippet = next((text for text in reversed(candidates) if len(text) > 6), "")
    # 昵称不取「第一条候选文本」：报文里前面往往躺着 "Mozilla"、"Win32"、"6383"、
    # "true"、"douyin_pc" 这类协议常量/浏览器信息，取 candidates[0] 会把这些当昵称，
    # 进而被 scan_conversations 追加成幽灵会话行（每一轮多一条假失败）。
    name = next((text for text in candidates if _looks_like_nickname(text)), "")
    if not name:
        # 没有像昵称的字段，就整个丢弃，别靠工具串硬凑一个 name 去污染会话列表。
        return None
    # 未读不再从协议报文里猜：字段号会挪，任何 0~99 的整数（时间戳片段、
    # 排序权重、字段号）都会被误当成未读数，让未读虚高。未读交给 DOM 角标
    # （`ConversationItemUnReadCount`）识别，那个是真机验证过可靠的。
    return {
        "conversation_id": conversation_id,
        "name": name,
        "snippet": snippet,
        "unread": 0,
    }


_PROTOCOL_NOISE = {
    "mozilla", "win32", "windows", "chrome", "safari", "webkit", "gecko",
    "true", "false", "null", "none", "undefined", "ok", "web", "web_sdk",
    "douyin_pc", "douyin_web", "android", "ios", "zh-cn", "cn", "http", "https",
}


def _looks_like_nickname(text: str) -> bool:
    """粗略判断一段文本像不像用户昵称（而非协议常量/浏览器信息）。"""
    t = (text or "").strip()
    if not t or len(t) < 1 or len(t) > 40:
        return False
    low = t.lower()
    if low in _PROTOCOL_NOISE:
        return False
    if t.isdigit():
        return False
    if low in ("0", "1", "6383", "360000", "0.1.8"):
        return False
    # 含冒号/空格的片段通常是会话 id 尾巴、KV 键或状态串，不是昵称
    if ":" in t or t.startswith(":") or " " in t:
        return False
    # 全是 ASCII 且明显是技术串（含 / \ 组合或版本号）不认
    if t.isascii() and ("/" in t or "\\" in t or ".0." in t or t.count(".") >= 2):
        return False
    return True


def parse_conversation_list(response: bytes) -> List[Dict[str, object]]:
    """解析会话列表回执；解析不出条目就返回空列表（调用方保留 DOM 结果）。"""
    payload = (
        _payload_of(response, METHOD_STRANGER_CONVERSATION_LIST)
        or _payload_of(response, METHOD_CONVERSATION_LIST)
        or _payload_of(response, METHOD_CONVERSATION_INFO)
    )
    if not payload:
        return []
    entries: List[Dict[str, object]] = []
    seen = set()
    outer = parse_fields(payload)
    for values in outer.values():
        for value in values:
            if isinstance(value, int):
                continue
            entry = _parse_conversation_entry(bytes(value))
            if not entry:
                continue
            key = str(entry["conversation_id"])
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
    return entries


def conversation_sort_key(conversation_id: str) -> Tuple[str, str]:
    """会话 id 形如 `0:1:<自己uid>:<对方uid>`，取出两端 uid 备用。"""
    parts = str(conversation_id or "").split(":")
    if len(parts) >= 4:
        return parts[2], parts[3]
    return "", ""


def envelope_status(response: bytes) -> Tuple[int, str]:
    """回执的 (业务码, 状态文本)；拿不到就返回 (-1, "")。"""
    if not response:
        return -1, ""
    fields = parse_fields(response)
    code_raw = (fields.get(3) or [0])[0]
    code = int(code_raw) if isinstance(code_raw, int) else -1
    return code, _as_text((fields.get(4) or [b""])[0])


# 内容 JSON 里能直接当正文用的键，按优先级取第一个非空的
_TEXT_KEYS = ("text", "content", "description", "content_name", "title", "share_title")


def _content_summary(content: bytes) -> Tuple[str, str]:
    """从消息内容里取 (正文, 类型)。取不到正文时类型用于占位显示。"""
    if not content:
        return "", "other"
    text = _as_text(content).strip()
    if not text:
        return "", "other"
    if not text.startswith("{"):
        return text, "text"
    try:
        payload = json.loads(text)
    except ValueError:
        return "", "other"
    if not isinstance(payload, dict):
        return "", "other"
    for key in _TEXT_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip(), "text"
    for key in ("awemeType", "aweType", "aweme_id"):
        if payload.get(key):
            return "", "video"
    for key in ("url", "image", "image_url", "uri"):
        if payload.get(key):
            return "", "image"
    if "emoji" in payload or payload.get("sticker"):
        return "", "emoji"
    return "", "card"


def parse_init_conversations(
    response: bytes,
    self_uid: int = 0,
) -> List[Dict[str, object]]:
    """解析首屏接口（method 2043）的会话列表。

    每个会话返回「最后一条消息」的正文、时间、发送方与方向：报文里带发送方 uid，
    与自己的 uid 一比就知道是收到的还是自己发出的，不需要打开页面看气泡方向。
    ``self_uid`` 传 0 时用「两个 uid 里出现次数更多的那个」猜自己，多会话时可靠。
    """
    payload = _payload_of(response, METHOD_MESSAGE_BY_INIT)
    if not payload:
        return []
    entries = [v for v in parse_fields(payload).get(1, []) if not isinstance(v, int)]
    parsed: List[Dict[str, object]] = []
    uid_votes: Dict[str, int] = {}
    for raw in entries:
        fields = parse_fields(bytes(raw))
        core_raw = fields.get(1) or []
        core = parse_fields(bytes(core_raw[0])) if core_raw else {}
        conversation_id = _as_text((core.get(1) or [b""])[0])
        parts = conversation_id.split(":")
        left = parts[2] if len(parts) >= 4 else ""
        right = parts[3] if len(parts) >= 4 else ""
        for uid in (left, right):
            if uid:
                uid_votes[uid] = uid_votes.get(uid, 0) + 1
        peer_sec_uid = ""
        participants: Dict[str, str] = {}
        for holder in core.get(6) or []:
            if isinstance(holder, int):
                continue
            for item in parse_fields(bytes(holder)).get(1, []) or []:
                if isinstance(item, int):
                    continue
                person = parse_fields(bytes(item))
                uid = str((person.get(1) or [""])[0])
                sec = _as_text((person.get(5) or [b""])[0])
                if uid:
                    participants[uid] = sec
        last: Dict[str, object] = {}
        last_at = -1
        message_count = 0
        for item in fields.get(2, []) or []:
            if isinstance(item, int):
                continue
            message = parse_fields(bytes(item))
            message_count += 1
            at = _as_int((message.get(10) or [0])[0])
            if at > last_at:
                last_at = at
                last = message
        if not last:
            continue
        sender_raw = (last.get(7) or [0])[0]
        sender = int(sender_raw) if isinstance(sender_raw, int) else 0
        text, kind = _content_summary(bytes((last.get(8) or [b""])[0]))
        parsed.append(
            {
                "conversation_id": conversation_id,
                "peer_uid": 0,
                "peer_uid_left": int(left) if left.isdigit() else 0,
                "peer_uid_right": int(right) if right.isdigit() else 0,
                "participants": participants,
                "last_at": last_at if last_at > 0 else 0,
                "last_message_id": str((last.get(3) or [""])[0]),
                "last_sender_uid": sender,
                "last_text": text,
                "last_kind": kind,
                "message_count": message_count,
            }
        )
    # 自己 uid 未知时用出现次数最多的 uid 兜底（同一账号会出现在几乎所有会话里）
    if not self_uid and uid_votes:
        try:
            self_uid = int(max(uid_votes.items(), key=lambda kv: kv[1])[0])
        except ValueError:
            self_uid = 0
    for row in parsed:
        left = int(row.pop("peer_uid_left", 0) or 0)
        right = int(row.pop("peer_uid_right", 0) or 0)
        if self_uid and left == self_uid:
            row["peer_uid"] = right
        elif self_uid and right == self_uid:
            row["peer_uid"] = left
        else:
            row["peer_uid"] = right or left
        peer = int(row["peer_uid"] or 0)
        row["self_uid"] = int(self_uid or 0)
        row["peer_sec_uid"] = (row.get("participants") or {}).get(str(peer), "")
        row["last_inbound"] = bool(self_uid and int(row["last_sender_uid"] or 0) != int(self_uid))
    return parsed


def build_query(extra: Optional[Dict[str, object]] = None) -> str:
    """imapi 的公共查询串（网页版私信请求里的固定项 + 调用方补充项）。"""
    base = {
        "aid": "6383",
        "device_platform": "web",
        "sdk_version": SDK_VERSION,
        "app_name": APP_NAME,
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "browser_name": "Mozilla",
        "browser_version": "5.0",
        "priority_region": "cn",
        "cookie_enabled": "true",
    }
    base.update({key: str(value) for key, value in (extra or {}).items() if value not in (None, "")})
    from urllib.parse import urlencode

    return urlencode(base)
