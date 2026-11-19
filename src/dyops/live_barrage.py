"""直播间弹幕解析（移植挖客云 live-barrage-parser.js 的实现思路）。

抖音直播间评论不走 DOM，而是 WebSocket 二进制帧：外层 protobuf（PushFrame），
正文常常再套一层 gzip。完整反序列化需要 .proto，这里沿用挖客云那套更耐改版的
做法：

1. 递归按 protobuf wire-type 拆 length-delimited 子块，遇到 gzip/inflate 就解压后接着拆；
2. 用方法名（WebcastChatMessage / GiftMessage / ...）判断消息类型；
3. 按 secUid 的字节位置开窗（前 300 / 后 1200 字节）取可读串，就近配对昵称与内容；
4. 用挖客云那套正则清洗（user} 前缀、J/j 尾巴、勋章碎片、礼物/进场/点赞归一）。

这里只放纯函数，方便直接单测；浏览器与网络都在 live_engine 里。
"""
from __future__ import annotations

import re
import zlib
from typing import Dict, List, Optional, Tuple

SEC_UID_RE = re.compile(r"MS4wLj[A-Za-z0-9+/=_\-]{20,120}")
SEC_UID_BYTES_RE = re.compile(rb"MS4wLj[A-Za-z0-9+/=_-]{20,120}")

# 消息类型标记：先长后短，避免 "ChatMessage" 把 "WebcastChatMessage" 抢先吃掉
METHOD_MARKERS = (
    ("WebcastGiftMessage", "gift"),
    ("GiftMessage", "gift"),
    ("WebcastFansclubMessage", "gift"),
    ("FansclubMessage", "gift"),
    ("WebcastLikeMessage", "like"),
    ("LikeMessage", "like"),
    ("WebcastMemberMessage", "enter"),
    ("MemberMessage", "enter"),
    ("WebcastRoomUserSeqMessage", "honor"),
    ("RoomUserSeqMessage", "honor"),
    ("WebcastRankMessage", "honor"),
    ("RankMessage", "honor"),
    ("WebcastSocialMessage", "follow"),
    ("SocialMessage", "follow"),
    ("WebcastChatMessage", "chat"),
    ("ChatMessage", "chat"),
)

ENTER_CONTENT_RE = re.compile(
    r"(?:^|[\s{])([^\s{}]{1,30}?)\s*(?:来了|进入(?:了)?直播间|加入了直播间|进入房间)"
)
HONOR_CONTENT_RE = re.compile(r"荣誉等级\s*(\d+)\s*级|荣耀等级\s*(\d+)|\d+在线观众|距上一名差|挑战榜")
GIFT_CONTENT_RE = re.compile(
    r"粉丝勋章|粉丝团|人气票|小心心|为你打call|打call|入团卡|房管勋章|送给主播|送出|送了\s*\d*\s*个|级勋章"
)
LIKE_CONTENT_RE = re.compile(r"为主播点赞|给主播点了赞|点赞了主播")
FOLLOW_CONTENT_RE = re.compile(r"关注了主播|关注了你|关注了该主播")

SYSTEM_SKIP_RE = re.compile(
    r"^(加载中|与大家互动|说点什么|更多|充值|粉丝团|关注|全部|取消|确定|发送|登录|分享|复制|举报|"
    r"展开|收起|\d+|Lv\d+|user\}|来了|进入直播间|勋章)$",
    re.I,
)

_READABLE_RE = re.compile(
    r"[\u4e00-\u9fff\w@][\u4e00-\u9fff\w\s@\.?!，。！？、：；（）(){}\[\]《》\"'~\-·]{0,200}"
)
_GARBAGE_VALUE_RE = re.compile(r"^(undefined|null|true|false|NaN|\[object Object\])$", re.I)
_URL_LIKE_RE = re.compile(r"^(https?|www\.|lv-obj|npic|aweme|douyinpic|byteimg)", re.I)
_ASSET_EXT_RE = re.compile(r"\.(png|jpg|jpeg|gif|webp|svg|js|css|ico|com|net|obj|image)/?$", re.I)
_HEX_RE = re.compile(r"^[a-f0-9]{24,}$", re.I)
_ASCII_ONLY_RE = re.compile(r"^[a-z0-9._\-/\\]+$", re.I)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 纯表情弹幕（[赞][赞] / 👍👍 / 赞][赞]）对获客没价值，直接丢
_EMOJI_TOKEN_RE = re.compile(r"\[[^\[\]]{0,8}\]")
# 挖客云那条脏字符正则里带反引号，这里用 \x60 表示，避免源码里出现裸反引号
_DIRTY_CHAR_RE = re.compile(r"[~@#$%^&*\x60|\\]")
# 抖音对未授权用户的昵称会打码成「D***」「永***」，这类是有效昵称，不能当脏串丢掉
_MASKED_NICK_RE = re.compile(r"^[\u4e00-\u9fffa-zA-Z0-9_\-]{1,6}\*{2,}$")
# protobuf 的字段 tag(0x22) 解码成 latin-1 正好是双引号，会粘在昵称/正文前后，统一剥掉
_QUOTE_CHARS = "\"'\u201c\u201d\u2018\u2019"

LIVE_ENDED_RE = re.compile(
    r"直播已结束|主播已下播|直播结束|暂未开播|未在直播|直播间不存在|找不到该直播|主播不在|已下播|直播未开始"
)
LIVE_ACTIVE_RE = re.compile(
    r"在线观众|人观看|人正在看|观看人数|本场点赞|说点什么|与大家互动|遗漏排行榜|粉丝团|加入粉丝团"
)


def is_valid_sec_uid(value: str) -> bool:
    return bool(SEC_UID_RE.fullmatch(str(value or "").strip()))


def is_garbage_text(value: str) -> bool:
    """挖客云 isGarbageText：脏串、资源地址、纯哈希、损坏文本一律不要。"""
    text = str(value or "").strip()
    if not text:
        return True
    if _GARBAGE_VALUE_RE.match(text):
        return True
    if SYSTEM_SKIP_RE.match(text):
        return True
    if SEC_UID_RE.search(text):
        return True
    if _ASSET_EXT_RE.search(text):
        return True
    if _URL_LIKE_RE.match(text):
        return True
    if _HEX_RE.match(text):
        return True
    if is_corrupted_barrage_text(text):
        return True
    if _ASCII_ONLY_RE.match(text) and not _CJK_RE.search(text) and len(text) <= 30:
        return True
    return False


def is_corrupted_barrage_text(value: str) -> bool:
    """挡掉「勋章A1」「user}」这类碎片：越短越容易被误判，所以规则分得很细。"""
    text = str(value or "").strip()
    if not text:
        return True
    if len(text) > 40:
        return False
    if re.search(r"[\[\]「」【】]", text) and len(text) > 4:
        return False
    if re.search(r"[。！？，、；：]", text):
        return False
    if len(text) >= 10 and re.search(r"[\u4e00-\u9fa5]{4,}", text):
        return False
    if re.search(r"送给|主播|来了|等级|观众|打call|入团|勋章|挑战|上一名", text):
        return False
    if _DIRTY_CHAR_RE.search(text) and len(text) <= 14:
        return True
    if len(text) <= 8 and _CJK_RE.search(text) and re.search(r"[a-zA-Z0-9]", text):
        return True
    if (
        len(text) <= 4
        and re.fullmatch(r"[\u4e00-\u9fff~\-a-zA-Z0-9]+", text)
        and not re.fullmatch(r"[\u4e00-\u9fa5]{2,}", text)
    ):
        return True
    return False


def is_honor_text(value: str) -> bool:
    text = str(value or "").strip()
    if not text or is_gift_text(text):
        return False
    if re.match(r"^勋章[A-Za-z0-9]*$", text, re.I):
        return True
    if re.search(r"\d+在线观众", text):
        return True
    if re.search(r"距上一名差|挑战榜", text):
        return True
    return bool(HONOR_CONTENT_RE.search(text))


def is_gift_text(value: str) -> bool:
    return bool(GIFT_CONTENT_RE.search(str(value or "")))


def is_noise_chat(content: str) -> bool:
    """去掉表情占位符/残破括号/口水字后什么都不剩，就当成纯表情噪声。"""
    text = _EMOJI_TOKEN_RE.sub("", str(content or ""))
    text = re.sub(r"[\[\]]", "", text)
    text = re.sub(r"[赞顶哈嗯哦啊嘿6]+", "", text)
    text = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    return not text


def is_like_text(value: str) -> bool:
    return bool(LIKE_CONTENT_RE.search(str(value or "")))


def is_follow_text(value: str) -> bool:
    return bool(FOLLOW_CONTENT_RE.search(str(value or "")))


def is_enter_text(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if re.search(r"来了|进入(?:了)?直播间|加入了直播间|进入房间", text):
        return True
    if re.match(r"^user\}\s*来了", text):
        return True
    return False


def normalize_gift_content(value: str) -> str:
    text = re.sub(r"^[Zz]\s+", "", str(value or "").strip())
    if "粉丝团" in text:
        hit = re.search(r"粉丝团(?:等级\s*)?(\d+)\s*级(?:勋章)?", text)
        if hit:
            return "粉丝团等级{}级勋章".format(hit.group(1))
        return text or "粉丝团礼物"
    if "房管勋章" in text:
        return "房管勋章"
    if "粉丝勋章" in text:
        return "粉丝勋章"
    if "入团卡" in text:
        return "入团卡"
    if re.search(r"为你打call|打call", text, re.I):
        return "为你打call"
    if "人气票" in text:
        return "人气票"
    if "小心心" in text:
        return "小心心"
    if "级勋章" in text:
        return "级勋章"
    if re.search(r"送给主播|送出", text):
        hit = re.search(r"送给主播\s*\d*\s*个?\s*(.+)", text) or re.search(r"送出\s*(.+)", text)
        if hit and hit.group(1):
            return normalize_gift_content(hit.group(1).strip())
    return text or "礼物"


def parse_honor_level(value: str) -> str:
    hit = HONOR_CONTENT_RE.search(str(value or ""))
    if not hit:
        return ""
    if hit.group(1):
        return hit.group(1)
    if hit.lastindex and hit.lastindex >= 2 and hit.group(2):
        return hit.group(2)
    return ""


_TAIL_PATTERNS = (
    (re.compile(r"([\u4e00-\u9fff\d\]）】！？。，、…~～])[Jj][a-z]\s+[a-z](?:\s+[VW]https?)?$", re.I), r"\1"),
    (re.compile(r"(?:\s+)?[Jj][a-z]\s+[a-z](?:\s+[VW]https?)?$", re.I), ""),
    (re.compile(r"(?:\s*[Jj][a-z]?\s*(?:[\]_]\s*)?(?:[TR])?[VW]?https?)+$", re.I), ""),
    (re.compile(r"\s*[Xx]https\s*$"), ""),
    (re.compile(r"\s+[\]_]\s*[TR]?https\s*$", re.I), ""),
    (re.compile(r"\s+[Jj][a-z]{0,2}\s*$"), ""),
    (re.compile(r"([\u4e00-\u9fff\]）】\d！？。，、])[Jj][a-z]{0,2}(?:\s+[a-z])?(?:\s+[VW]https?)?$", re.I), r"\1"),
    (re.compile(r"\s+j\s+m\s*$", re.I), ""),
    (re.compile(r"([\u4e00-\u9fff\]）】\d！？。，、])[JjIi]{1,2}$"), r"\1"),
    (re.compile(r"\s+[VW]https?\s*$", re.I), ""),
)


def clean_barrage_text_tail(value: str) -> str:
    """抖音会在弹幕尾巴粘上 J/j、Vhttps 之类的协议碎片，反复剥到稳定为止。"""
    text = str(value or "")
    while True:
        before = text
        for pattern, repl in _TAIL_PATTERNS:
            text = pattern.sub(repl, text)
        if text == before:
            break
    return text.strip().strip(_QUOTE_CHARS).strip()


def clean_barrage_text(value: str) -> str:
    text = re.sub(r"^user\}", "", str(value or "").strip())
    if not text:
        return ""
    if re.search(r"[\u4e00-\u9fff\[]", text):
        text = re.sub(r"^[a-zA-Z]{1,2}(?=[\u4e00-\u9fff\[])", "", text)
    return clean_barrage_text_tail(text).strip(_QUOTE_CHARS).strip()


def clean_barrage_nickname(value: str) -> str:
    return clean_barrage_text(value)


def try_decompress(payload: bytes) -> Optional[bytes]:
    """gzip / zlib / deflate(raw) 全试一遍；抖音弹幕正文优先是 gzip。"""
    if not payload:
        return None
    for func in (zlib.decompress, lambda b: zlib.decompress(b, 31), lambda b: zlib.decompress(b, -15)):
        try:
            data = func(payload)
        except Exception:  # noqa: BLE001 - 解不开说明不是压缩段
            continue
        if data:
            return data
    return None


def collect_payloads(payload: bytes, depth: int = 0, out: Optional[List[bytes]] = None) -> List[bytes]:
    """递归拆 protobuf：length-delimited 子块拿出来递归，能解压的先解压再递归。"""
    result = out if isinstance(out, list) else []
    if not payload or depth > 6:
        return result
    if any(len(item) == len(payload) and item == payload for item in result):
        return result
    result.append(payload)

    inflated = try_decompress(payload)
    if inflated and inflated != payload:
        collect_payloads(inflated, depth + 1, result)

    index = 0
    size = len(payload)
    while index < size:
        byte = payload[index]
        index += 1
        wire = byte & 0x07
        if wire == 2:
            length = 0
            shift = 0
            while index < size:
                current = payload[index]
                index += 1
                length |= (current & 0x7F) << shift
                shift += 7
                if not (current & 0x80):
                    break
                if shift > 28:
                    break
            if 0 < length <= size - index:
                collect_payloads(payload[index:index + length], depth + 1, result)
                index += length
                continue
        elif wire == 0:
            while index < size and payload[index] & 0x80:
                index += 1
            if index < size:
                index += 1
        elif wire == 1:
            index += 8
        elif wire == 5:
            index += 4
        else:
            break
    return result


def detect_message_type(text: str) -> str:
    for marker, kind in METHOD_MARKERS:
        if marker in text:
            return kind
    return ""


def extract_sec_uids(text: str) -> List[str]:
    found: List[str] = []
    for hit in SEC_UID_RE.finditer(str(text or "")):
        value = hit.group(0)
        if is_valid_sec_uid(value) and value not in found:
            found.append(value)
    return found


def extract_readable_strings(payload: bytes) -> List[str]:
    text = payload.decode("utf-8", "ignore")
    out: List[str] = []
    for hit in _READABLE_RE.finditer(text):
        value = hit.group(0).strip()
        if len(value) < 2 or len(value) > 200:
            continue
        if re.search(r"Webcast|douyin|protobuf|gzip|push", value, re.I):
            continue
        if value not in out:
            out.append(value)
    return out


def _pick_nickname(strings: List[str], sec_uid: str, exclude: str = "") -> str:
    for value in strings:
        if not value or value == exclude or value == sec_uid:
            continue
        if not (1 <= len(value) <= 24):
            continue
        if re.fullmatch(r"\d+", value) or value.startswith("MS4w"):
            continue
        if re.search(r"Webcast|Message|douyin|荣誉|勋章|来了|在线观众", value, re.I):
            continue
        if (
            is_garbage_text(value)
            or is_honor_text(value)
            or is_gift_text(value)
            or is_like_text(value)
            or is_enter_text(value)
        ):
            continue
        if _CJK_RE.search(value):
            return clean_barrage_nickname(value)
    return ""


def _pick_chat_content(strings: List[str], nickname: str) -> str:
    candidates = [
        value for value in strings
        if value != nickname
        and not is_honor_text(value)
        and not is_enter_text(value)
        and not is_gift_text(value)
        and not is_like_text(value)
        and not is_garbage_text(value)
    ]
    candidates.sort(key=lambda item: len(item), reverse=True)
    for value in candidates:
        if len(value) >= 2 and value != nickname and not value.startswith(nickname):
            return clean_barrage_text(value)
    for value in candidates:
        if len(value) >= 2:
            return clean_barrage_text(value)
    return ""


def infer_type_from_content(content: str, nickname: str) -> str:
    for text in (content, nickname):
        if is_follow_text(text):
            return "follow"
        if is_like_text(text):
            return "like"
        if is_gift_text(text):
            return "gift"
        if is_honor_text(text):
            return "honor"
        if is_enter_text(text):
            return "enter"
    return ""


def normalize_event(event: Dict[str, str]) -> Optional[Dict[str, str]]:
    """把启发式抠出来的事件归一成固定结构；判定成噪声返回 None。"""
    kind = str(event.get("type") or "chat")
    nickname = clean_barrage_nickname(str(event.get("nickname") or "").strip())
    content = str(event.get("content") or "").strip()
    sec_uid = str(event.get("secUid") or "").strip()

    masked_nickname = bool(_MASKED_NICK_RE.match(nickname))
    if not masked_nickname and (is_garbage_text(nickname) or re.match(r"^user\}", nickname, re.I)):
        nickname = ""
    if (
        is_garbage_text(content)
        and not is_enter_text(content)
        and not is_honor_text(content)
        and not is_gift_text(content)
        and not is_like_text(content)
    ):
        content = ""

    inferred = infer_type_from_content(content, nickname)
    if inferred:
        kind = inferred

    if kind == "enter" or is_enter_text(content):
        kind = "enter"
        if re.match(r"^user\}\s*来了", content):
            nickname = nickname if nickname and nickname not in ("未知", "来了") else "未知"
            content = (nickname + " 来了") if nickname != "未知" else "进入直播间"
        else:
            hit = ENTER_CONTENT_RE.search(content) or re.match(r"^(.{1,24})\s*来了", content)
            if hit and hit.group(1) and hit.group(1) not in ("user}", "来了"):
                nickname = clean_barrage_nickname(hit.group(1)) or nickname
            if not nickname or nickname in ("未知", "来了") or re.match(r"^user\}", nickname):
                candidate = re.sub(r"(来了.*|进入.*)$", "", content).replace("user}", "").strip()
                if candidate and _CJK_RE.search(candidate) and candidate != "来了":
                    nickname = clean_barrage_nickname(candidate)
            content = (
                nickname + " 来了"
                if nickname and nickname not in ("未知", "来了")
                else "进入直播间"
            )

    if kind == "honor" or is_honor_text(content) or is_honor_text(nickname):
        kind = "honor"
        source = content if is_honor_text(content) else nickname
        level = parse_honor_level(source)
        if re.search(r"\d+在线观众", source):
            hit = re.search(r"\d+在线观众", source)
            content = hit.group(0) if hit else source
        elif re.match(r"^勋章[A-Za-z0-9]*$", source.strip(), re.I):
            content = "勋章" if re.match(r"^勋章$", source.strip(), re.I) else source.strip()
        elif re.search(r"距上一名差|挑战榜", source):
            content = source
        else:
            content = "荣誉等级 {} 级".format(level) if level else (source or "荣誉等级")
        if is_honor_text(nickname) and not re.search(
            r"[\u4e00-\u9fa5]{2,}", re.sub(r"勋章|在线观众|挑战榜", "", nickname)
        ):
            nickname = ""

    if kind == "gift" or is_gift_text(content) or is_gift_text(nickname):
        kind = "gift"
        content = normalize_gift_content(content if is_gift_text(content) else nickname)
    if kind == "like" or is_like_text(content) or is_like_text(nickname):
        kind = "like"
        content = "为主播点赞"
    if kind == "follow" or is_follow_text(content) or is_follow_text(nickname):
        kind = "follow"
        content = "关注了主播"

    if content and nickname and content in (nickname, nickname + "J", nickname + "j"):
        content = ""
    if (
        not nickname
        and content
        and re.fullmatch(r"[\u4e00-\u9fff\w]{1,20}", content)
        and not is_enter_text(content)
        and not is_honor_text(content)
        and not is_gift_text(content)
        and not is_like_text(content)
    ):
        nickname, content = clean_barrage_nickname(content), ""

    if not content and nickname and kind == "chat":
        return None
    if not nickname:
        nickname = "未知"
    if not content:
        if kind == "enter":
            content = nickname + " 来了"
        elif kind == "honor":
            content = "荣誉等级"
        elif kind == "gift":
            content = normalize_gift_content(content)
        elif kind == "like":
            content = "为主播点赞"
        elif kind == "follow":
            content = "关注了主播"
        else:
            content = nickname

    if kind == "chat" and (
        is_enter_text(content) or is_honor_text(content) or is_gift_text(content)
        or is_like_text(content) or is_follow_text(content)
    ):
        again = infer_type_from_content(content, nickname)
        if again:
            return normalize_event(
                {"type": again, "nickname": nickname, "content": content, "secUid": sec_uid}
            )
    if is_garbage_text(content) and kind == "chat":
        return None
    if content.startswith("MS4wLj"):
        return None

    if kind == "chat":
        raw = content
        content = clean_barrage_text(content)
        nickname = clean_barrage_nickname(nickname) or nickname
        if not content and raw and _CJK_RE.search(raw):
            content = re.sub(r"[JjIi]{1,2}$", "", raw).strip()
        if is_corrupted_barrage_text(content):
            return None
        if not _MASKED_NICK_RE.match(nickname) and is_corrupted_barrage_text(nickname):
            return None
        if not content or (is_garbage_text(content) and not _CJK_RE.search(content)):
            return None
        if is_noise_chat(content):
            return None

    return {
        "type": kind,
        "secUid": sec_uid,
        "nickname": nickname,
        "uid": str(event.get("uid") or ""),
        "displayId": str(event.get("displayId") or ""),
        "avatar": str(event.get("avatar") or ""),
        "content": content,
        "userUrl": "https://www.douyin.com/user/" + sec_uid if is_valid_sec_uid(sec_uid) else "",
        "source": str(event.get("source") or "ws"),
    }


def parse_payload(payload: bytes) -> List[Dict[str, str]]:
    """解析一个 protobuf 子块（可能含一条或多条消息）。"""
    events: List[Dict[str, str]] = []
    text = payload.decode("latin-1", "ignore")
    sec_uids = extract_sec_uids(text)
    kind = detect_message_type(text)
    if not kind and not sec_uids:
        return events

    for sec_uid in sec_uids:
        position = text.find(sec_uid)
        start = max(0, position - 300)
        end = min(len(payload), position + 1200)
        strings = extract_readable_strings(payload[start:end])
        chinese = [item for item in strings if _CJK_RE.search(item) and len(item) >= 2]
        nickname = _pick_nickname(strings, sec_uid, "")
        content = _pick_chat_content(chinese, nickname)
        if clean_barrage_text(content) == clean_barrage_text(nickname):
            content = ""
        # 礼物/荣耀/进场的内容在 _pick_chat_content 里会被当成噪声挡掉，这里各取一份
        gift_text = next((item for item in chinese if is_gift_text(item)), "")
        honor_text = next((item for item in chinese if is_honor_text(item)), "")
        enter_text = next((item for item in chinese if is_enter_text(item)), "")

        event_kind = kind
        if not event_kind:
            if next((item for item in chinese if is_follow_text(item)), ""):
                event_kind = "follow"
            elif next((item for item in chinese if is_like_text(item)), ""):
                event_kind = "like"
            elif next((item for item in chinese if is_gift_text(item)), ""):
                event_kind = "gift"
            elif next((item for item in chinese if is_honor_text(item)), ""):
                event_kind = "honor"
            elif next((item for item in chinese if is_enter_text(item)), ""):
                event_kind = "enter"
            elif is_follow_text(content):
                event_kind = "follow"
            elif is_gift_text(content):
                event_kind = "gift"
            elif is_like_text(content):
                event_kind = "like"
            elif is_honor_text(content):
                event_kind = "honor"
            elif is_enter_text(content):
                event_kind = "enter"
        if not event_kind:
            continue

        if event_kind == "enter" or "MemberMessage" in text:
            if not is_valid_sec_uid(sec_uid):
                continue
            event = {
                "type": "enter",
                "secUid": sec_uid,
                "nickname": nickname or "",
                "content": (nickname + " 来了") if nickname else "进入直播间",
                "userUrl": "https://www.douyin.com/user/" + sec_uid,
            }
        elif event_kind == "honor" or "RoomUserSeq" in text:
            if not is_valid_sec_uid(sec_uid):
                continue
            source = honor_text or content or nickname or " ".join(chinese)
            level = parse_honor_level(source)
            event = {
                "type": "honor",
                "secUid": sec_uid,
                "nickname": nickname or "",
                "content": ("荣誉等级 {} 级".format(level) if level else (content or "荣誉等级")),
                "userUrl": "https://www.douyin.com/user/" + sec_uid,
            }
        elif event_kind == "like" or "LikeMessage" in text:
            if not is_valid_sec_uid(sec_uid):
                continue
            event = {
                "type": "like",
                "secUid": sec_uid,
                "nickname": nickname or "",
                "content": "为主播点赞",
                "userUrl": "https://www.douyin.com/user/" + sec_uid,
            }
        elif event_kind == "follow" or "SocialMessage" in text:
            if not is_valid_sec_uid(sec_uid):
                continue
            event = {
                "type": "follow",
                "secUid": sec_uid,
                "nickname": nickname or "",
                "content": "关注了主播",
                "userUrl": "https://www.douyin.com/user/" + sec_uid,
            }
        elif event_kind == "gift" or "GiftMessage" in text or "FansclubMessage" in text:
            if not is_valid_sec_uid(sec_uid):
                continue
            gift = gift_text or content or "礼物"
            event = {
                "type": "gift",
                "secUid": sec_uid,
                "nickname": nickname or "",
                "content": normalize_gift_content(gift) if is_gift_text(gift) else "送出 " + gift,
                "userUrl": "https://www.douyin.com/user/" + sec_uid,
            }
        else:  # chat
            if "WebcastChatMessage" not in text and "ChatMessage" not in text:
                continue
            if re.search(
                r"GiftMessage|FansclubMessage|LikeMessage|MemberMessage|RoomUserSeq|ControlMessage|RankMessage|SocialMessage",
                text,
            ):
                continue
            if not content or is_garbage_text(content) or is_corrupted_barrage_text(content):
                continue
            event = {
                "type": "chat",
                "secUid": sec_uid if is_valid_sec_uid(sec_uid) else "",
                "nickname": nickname or "",
                "content": content,
                "userUrl": "https://www.douyin.com/user/" + sec_uid if is_valid_sec_uid(sec_uid) else "",
            }
        normalized = normalize_event(event)
        if normalized:
            events.append(normalized)
    return events


def parse_ws_frame(payload: bytes) -> List[Dict[str, str]]:
    """一帧 WebSocket 数据 → 事件列表（帧内按 类型|secUid|内容|昵称 去重）。"""
    if not payload:
        return []
    events: List[Dict[str, str]] = []
    seen = set()
    # 先走结构化解析（字段号直取，昵称/正文最准）
    for event in events_from_frame(payload):
        key = "{}|{}|{}|{}".format(
            event.get("type"), event.get("secUid"), event.get("content"), event.get("nickname")
        )
        if key in seen:
            continue
        seen.add(key)
        events.append(event)
    # 再用启发式兜底（老协议/非标准帧），同样去重
    for blob in collect_payloads(payload):
        for event in parse_payload(blob):
            key = "{}|{}|{}|{}".format(
                event.get("type"), event.get("secUid"), event.get("content"), event.get("nickname")
            )
            if key in seen:
                continue
            seen.add(key)
            events.append(event)
    return events


def normalize_room_url(value: str) -> str:
    """任意直播间链接/房间号 → 统一的 https://live.douyin.com/xxx。"""
    text = str(value or "").strip()
    if not text:
        return ""
    hit = re.search(r"https?://[^\s]+", text, re.I)
    if hit:
        text = hit.group(0)
    if re.fullmatch(r"\d{8,20}", text):
        return "https://live.douyin.com/" + text
    if not re.match(r"^https?://", text, re.I):
        text = "https://" + text
    if re.search(r"live\.douyin\.com", text, re.I):
        return text.split("#")[0]
    return text


def parse_web_rid(url: str) -> str:
    hit = re.search(r"live\.douyin\.com/(\d{8,20})", str(url or ""), re.I)
    return hit.group(1) if hit else ""


def extract_room_id_from_text(text: str) -> str:
    """从页面/接口文本里捞 19 位房间号（取最长的那一个）。"""
    raw = str(text or "")
    if not raw:
        return ""
    patterns = (
        r'"roomId"\s*:\s*"(\d{10,})"',
        r'"room_id"\s*:\s*"(\d{10,})"',
        r'"room_id\\":(\d{10,})',
        r"room_id=(\d{10,})",
        r"roomId[\"\s:=]+(\d{10,})",
        r'"id_str"\s*:\s*"(\d{15,})"',
    )
    best = ""
    for pattern in patterns:
        for hit in re.finditer(pattern, raw):
            value = hit.group(1)
            if len(value) >= 10 and len(value) >= len(best):
                best = value
    return best


def is_live_ended(body_text: str, room_id: str = "", flags: Optional[Dict[str, object]] = None) -> bool:
    flags = flags or {}
    if flags.get("isLive") or flags.get("hasVideo"):
        return False
    text = str(body_text or "")
    if LIVE_ACTIVE_RE.search(text):
        return False
    if str(flags.get("webRid") or "").isdigit() and not LIVE_ENDED_RE.search(text):
        return False
    return bool(LIVE_ENDED_RE.search(text))


# ---------------------------------------------------------------- 结构化解析
#
# 真帧实测出来的字段号（2026-11-18 抓的 WebcastChatMessage / MemberMessage）：
#
#   PushFrame  : f8 = payload（多数是 gzip）
#   Response   : f1 = 重复的 Message
#   Message    : f1 = method（WebcastChatMessage…）、f2 = payload
#   ChatMessage: f2 = user、f3 = 正文
#   MemberMessage: f2 = user
#   User       : f1 = uid、f3 = 昵称、f9 = 头像、f73 = secUid、f1028 = 抖音号
#
# 之前只靠「按 secUid 开窗取可读串」的启发式，昵称/正文经常取不准（大量「未知」）；
# 下面这套按字段号直取，启发式只保留为兜底（老版本协议 / 非标准帧）。


def pb_fields(payload: bytes) -> List[Tuple[int, int, object]]:
    """解析一层 protobuf，返回 [(字段号, wire, 值)]；wire=0 是整数，其它是 bytes。"""
    out: List[Tuple[int, int, object]] = []
    if not payload:
        return out
    index = 0
    size = len(payload)
    while index < size:
        tag = 0
        shift = 0
        while index < size:
            byte = payload[index]
            index += 1
            tag |= (byte & 0x7F) << shift
            shift += 7
            if not (byte & 0x80):
                break
            if shift > 63:
                return out
        if tag <= 0:
            break
        field, wire = tag >> 3, tag & 0x07
        if field <= 0:
            break
        if wire == 0:
            value = 0
            shift = 0
            while index < size:
                byte = payload[index]
                index += 1
                value |= (byte & 0x7F) << shift
                shift += 7
                if not (byte & 0x80):
                    break
                if shift > 63:
                    return out
            out.append((field, wire, value))
        elif wire == 2:
            length = 0
            shift = 0
            while index < size:
                byte = payload[index]
                index += 1
                length |= (byte & 0x7F) << shift
                shift += 7
                if not (byte & 0x80):
                    break
                if shift > 63:
                    return out
            if length < 0 or index + length > size:
                break
            out.append((field, wire, payload[index:index + length]))
            index += length
        elif wire == 5:
            index += 4
        elif wire == 1:
            index += 8
        else:
            break
    return out


def pb_text(value: object) -> str:
    """bytes → 可读字符串；不是文本（含控制字符）就返回空串。"""
    if not isinstance(value, (bytes, bytearray)):
        return ""
    try:
        text = bytes(value).decode("utf-8")
    except UnicodeDecodeError:
        return ""
    if not text:
        return ""
    for char in text:
        if char.isprintable() or char in "\n\r\t":
            continue
        return ""
    return text


def pb_get(fields: List[Tuple[int, int, object]], number: int) -> object:
    for field, wire, value in fields:
        if field == number:
            return value
    return None



def _avatar_from_field(value: object) -> str:
    """User.f9 是头像结构（Image），取 url_list 第一张。"""
    if not isinstance(value, (bytes, bytearray)):
        return ""
    for field, wire, inner in pb_fields(bytes(value)):
        if field == 2 and wire == 2:
            text = pb_text(inner)
            if text.startswith("http"):
                return text
        if field == 1 and wire == 2:
            continue
    for field, wire, inner in pb_fields(bytes(value)):
        if field != 2 or wire != 2:
            continue
        for f2, w2, url in pb_fields(inner):
            text = pb_text(url)
            if text.startswith("http"):
                return text
    return ""


# 抖音对隐藏用户会给占位值，展示出来就是「111111」，没有任何意义
_PLACEHOLDER_USER_IDS = {"", "0", "111111", "1111111", "11111111"}


def _clean_user_id(value: str) -> str:
    text = str(value or "").strip()
    return "" if text in _PLACEHOLDER_USER_IDS else text


def parse_user(payload: bytes) -> Dict[str, str]:
    """User 子消息：昵称 f3、secUid f73、uid f1、抖音号 f1028、头像 f9。"""
    fields = pb_fields(payload)
    uid = pb_get(fields, 1)
    # 真帧实测：f1=UID（13 位），f2/f38=抖音号（短 ID，9 位左右），f46/f73=secUid。
    # 之前把 f1028 当抖音号，那是隐藏用户的占位值 111111，显示出来全是 111111。
    short_id = pb_text(pb_get(fields, 38))
    if not short_id:
        numeric = pb_get(fields, 2)
        if isinstance(numeric, int) and numeric > 0:
            short_id = str(numeric)
    return {
        "uid": _clean_user_id(str(int(uid)) if isinstance(uid, int) else ""),
        "nickname": pb_text(pb_get(fields, 3)) or pb_text(pb_get(fields, 68)),
        "sec_uid": pb_text(pb_get(fields, 73)) or pb_text(pb_get(fields, 46)),
        "display_id": _clean_user_id(short_id),
        "avatar": _avatar_from_field(pb_get(fields, 9)),
    }


def parse_push_frame(raw: bytes) -> List[Tuple[str, bytes]]:
    """一帧 → [(method, payload)]；两层压缩都试（帧级 gzip + PushFrame.f8 内 gzip）。"""
    found: List[Tuple[str, bytes]] = []
    outer_blobs = [raw]
    inflated = try_decompress(raw)
    if inflated and inflated != raw:
        outer_blobs.append(inflated)
    for blob in outer_blobs:
        frames = []
        for field, wire, value in pb_fields(blob):
            if field == 8 and wire == 2 and isinstance(value, bytes):
                frames.append(value)
        if not frames:
            frames.append(blob)
        for frame in frames:
            response = try_decompress(frame) or frame
            for field, wire, message in pb_fields(response):
                if field != 1 or wire != 2 or not isinstance(message, bytes):
                    continue
                packed = {number: (w, v) for number, w, v in pb_fields(message)}
                method_field = packed.get(1)
                body_field = packed.get(2)
                if not method_field or not body_field:
                    continue
                if method_field[0] != 2 or body_field[0] != 2:
                    continue
                method = pb_text(method_field[1])
                if method and isinstance(body_field[1], bytes):
                    found.append((method, body_field[1]))
    return found


def _event_from_user(kind: str, user: Dict[str, str], content: str) -> Dict[str, str]:
    return {
        "type": kind,
        "secUid": user.get("sec_uid") or "",
        "nickname": user.get("nickname") or "",
        "uid": user.get("uid") or "",
        "displayId": user.get("display_id") or "",
        "avatar": user.get("avatar") or "",
        "content": content,
        "userUrl": (
            "https://www.douyin.com/user/" + user["sec_uid"] if user.get("sec_uid") else ""
        ),
        "source": "ws",
    }


def structured_event(method: str, payload: bytes) -> Optional[Dict[str, str]]:
    """按字段号把一条消息拆成事件；不是已知方法返回 None。"""
    fields = pb_fields(payload)
    user_field = pb_get(fields, 2)
    user = parse_user(user_field) if isinstance(user_field, bytes) else {}

    if method in ("WebcastChatMessage", "WebcastChatEnterMessage"):
        content = pb_text(pb_get(fields, 3))
        if not content:
            return None
        return _event_from_user("chat", user, content)
    if method == "WebcastMemberMessage":
        nickname = user.get("nickname") or ""
        return _event_from_user(
            "enter", user, (nickname + " 来了") if nickname else "进入直播间"
        )
    if method == "WebcastLikeMessage":
        return _event_from_user("like", user, "为主播点赞")
    if method == "WebcastSocialMessage":
        return _event_from_user("follow", user, "关注了主播")
    if method in ("WebcastGiftMessage", "WebcastFansclubMessage"):
        gift_name = ""
        gift_field = pb_get(fields, 7)
        if isinstance(gift_field, bytes):
            inner = pb_fields(gift_field)
            gift_name = pb_text(pb_get(inner, 2)) or pb_text(pb_get(inner, 3))
        if not gift_name:
            gift_name = pb_text(pb_get(fields, 15)) or ""
        content = normalize_gift_content(gift_name) if gift_name else "礼物"
        return _event_from_user("gift", user, content)
    if method == "WebcastRoomUserSeqMessage":
        total = pb_get(fields, 3)
        content = "在线观众 {}".format(total) if isinstance(total, int) and total else "在线观众"
        return _event_from_user("honor", user, content)
    return None


def events_from_frame(raw: bytes) -> List[Dict[str, str]]:
    """结构化解析整帧；一条都没解出来时返回空（由调用方决定要不要用启发式兜底）。"""
    events: List[Dict[str, str]] = []
    for method, payload in parse_push_frame(raw):
        event = structured_event(method, payload)
        if not event:
            continue
        normalized = normalize_event(event)
        if normalized:
            events.append(normalized)
    return events
