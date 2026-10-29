from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import random
import re
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from playwright.sync_api import Browser, BrowserContext, Error as PlaywrightError
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .config import AppConfig
from .models import (
    AccountProfile,
    CapturedSession,
    CommentCollectionResult,
    CommentRecord,
    PhoneCollectionResult,
    SessionCheckResult,
    SessionStatus,
    VideoCollectionResult,
    VideoRecord,
)


ProgressCallback = Callable[[str], None]

SESSION_COOKIE_NAMES = {
    "sessionid",
    "sessionid_ss",
    "sid_tt",
}

VERIFICATION_TEXT_MARKERS = (
    "安全验证",
    "请完成验证",
    "拖动滑块",
    "验证码",
    "身份验证",
)

# Only endpoints that answer "who am I". /im/user/info/ deliberately stays out:
# it returns the conversation list, i.e. other people, and reading it as the
# logged-in profile is how a chat partner's uid got written into the account row.
PROFILE_RESPONSE_MARKERS = (
    "/user/profile/self/",
    "/passport/web/account/info/",
    "/passport/account/info/",
)

DOUYIN_ORIGIN = "https://www.douyin.com"
PROFILE_API_ORIGIN = "https://www-hj.douyin.com"
REFERENCE_PROFILE_API_ORIGIN = DOUYIN_ORIGIN
SEC_UID_STORAGE_PREFIX = "SEARCH_AI_HISTORY_"
SEC_UID_PATTERN = re.compile(r"^MS4wLjABAAAA[A-Za-z0-9_-]+$")
SEARCH_RESPONSE_MARKERS = (
    "/general/search/single/",
    "/general/search/stream/",
    "/search/item/",
)
VERIFICATION_RESPONSE_MARKERS = (
    "/captcha/",
    "/verifycenter/",
)


class BrowserTaskCancelled(RuntimeError):
    pass


def _wait_interruptible(page, stop_event, total_ms: int, chunk_ms: int = 200) -> None:
    """分段等待，期间每 chunk_ms 检查一次停止标记。

    Playwright 的 page.wait_for_timeout 一次调用不可打断，长等待会让"停止"
    按钮几秒甚至几十秒都没反应。这里切成小段，既保持 Playwright 的事件循环
    继续派发响应，又能让停止在 200ms 内生效。
    """
    remaining = max(0, int(total_ms))
    while remaining > 0:
        if stop_event is not None and stop_event.is_set():
            raise BrowserTaskCancelled("任务已取消")
        step = min(chunk_ms, remaining)
        page.wait_for_timeout(step)
        remaining -= step
    if stop_event is not None and stop_event.is_set():
        raise BrowserTaskCancelled("任务已取消")


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "".join(_clean_text(item) for item in value if item is not None).strip()
    return str(value).strip()


def _normalize_identity(uid: str, sec_uid: str) -> tuple:
    if SEC_UID_PATTERN.fullmatch(uid):
        sec_uid = sec_uid or uid
        uid = ""
    if uid and uid == sec_uid:
        uid = ""
    return uid, sec_uid


def _account_type_from_payload(payload: Dict[str, Any]) -> str:
    if payload.get("is_enterprise") is True:
        return "enterprise"
    enterprise_fields = (
        "enterprise_verify_reason",
        "enterprise_verify",
        "enterprise_name",
    )
    if any(_clean_text(payload.get(key)) for key in enterprise_fields):
        return "enterprise"
    cert_info = _clean_text(payload.get("account_cert_info"))
    custom_verify = _clean_text(payload.get("custom_verify"))
    combined = "{} {}".format(cert_info, custom_verify).lower()
    if "企业" in combined or "enterprise" in combined or "机构" in combined:
        return "enterprise"
    if "is_enterprise" in payload and payload.get("is_enterprise") is False:
        return "personal"
    if "enterprise_verify_reason" in payload and not payload.get("enterprise_verify_reason"):
        return "personal"
    return "unknown"


SELF_PROFILE_PATHS = (
    ("user",),
    ("user_info",),
    ("userInfo",),
    ("data", "user"),
    ("data", "user_info"),
    ("data",),
)


def _self_profile_node(payload: Any) -> Optional[Dict[str, Any]]:
    """First known container that actually carries an identity."""
    for path in SELF_PROFILE_PATHS:
        node = payload
        for key in path:
            if not isinstance(node, dict) or key not in node:
                node = None
                break
            node = node[key]
        if not isinstance(node, dict):
            continue
        uid, sec_uid = _normalize_identity(
            _clean_text(node.get("uid") or node.get("user_id")),
            _clean_text(node.get("sec_uid") or node.get("sec_user_id")),
        )
        if uid or sec_uid:
            return node
    return None


def _sec_uid_agrees(sec_uid: str, expected: str) -> bool:
    """A known sec_uid vetoes anything else; absence of one proves nothing."""
    return not expected or not sec_uid or sec_uid == expected


def profile_from_payload(payload: Any, expected_sec_uid: str = "") -> AccountProfile:
    """Read the logged-in account from a self-profile payload.

    Scoring every dict in a payload and keeping the best one is not safe: chat
    lists and feed payloads are full of other users, all of them scoring the
    same. Known self containers are tried first, and the fallback walk descends
    through dict children only -- never into arrays -- so a stranger sitting in
    ``data[]`` can no longer be returned as the account.
    """
    node = _self_profile_node(payload)
    if node is not None:
        uid, sec_uid = _normalize_identity(
            _clean_text(node.get("uid") or node.get("user_id")),
            _clean_text(node.get("sec_uid") or node.get("sec_user_id")),
        )
        if _sec_uid_agrees(sec_uid, expected_sec_uid):
            return AccountProfile(
                nickname=_clean_text(node.get("nickname") or node.get("name")),
                uid=uid,
                sec_uid=sec_uid,
                account_type=_account_type_from_payload(node),
            )

    best = AccountProfile()
    best_score = -1

    def visit(value: Any, depth: int = 0) -> None:
        nonlocal best, best_score
        if depth > 8 or not isinstance(value, dict):
            return
        uid, sec_uid = _normalize_identity(
            _clean_text(value.get("uid") or value.get("user_id")),
            _clean_text(value.get("sec_uid") or value.get("sec_user_id")),
        )
        nickname = _clean_text(value.get("nickname") or value.get("name"))
        score = (3 if uid else 0) + (3 if sec_uid else 0) + (1 if nickname else 0)
        if (
            score > best_score
            and (uid or sec_uid)
            and _sec_uid_agrees(sec_uid, expected_sec_uid)
        ):
            best = AccountProfile(
                nickname=nickname,
                uid=uid,
                sec_uid=sec_uid,
                account_type=_account_type_from_payload(value),
            )
            best_score = score
        for child in value.values():
            visit(child, depth + 1)

    visit(payload)
    return best


def merge_profiles(base: AccountProfile, update: AccountProfile) -> AccountProfile:
    update_uid, update_sec_uid = _normalize_identity(update.uid, update.sec_uid)
    return AccountProfile(
        nickname=update.nickname or base.nickname,
        uid=update_uid or base.uid,
        sec_uid=update_sec_uid or base.sec_uid,
        account_type=(
            update.account_type
            if update.account_type != "unknown"
            else base.account_type
        ),
    )


def profile_from_storage_state(storage_state: Dict[str, Any]) -> AccountProfile:
    profile = AccountProfile()
    sec_uid_candidates = set()
    for origin in storage_state.get("origins", []):
        if origin.get("origin") != DOUYIN_ORIGIN:
            continue
        for item in origin.get("localStorage", []):
            name = _clean_text(item.get("name"))
            value = item.get("value", "")
            if name in ("user_info", "user_info_passport"):
                try:
                    payload = json.loads(value)
                except (TypeError, ValueError):
                    continue
                profile = merge_profiles(profile, profile_from_payload(payload))
            elif name.startswith(SEC_UID_STORAGE_PREFIX):
                candidate = name[len(SEC_UID_STORAGE_PREFIX) :]
                if SEC_UID_PATTERN.fullmatch(candidate):
                    sec_uid_candidates.add(candidate)
    if not profile.sec_uid and len(sec_uid_candidates) == 1:
        profile = merge_profiles(
            profile,
            AccountProfile(sec_uid=next(iter(sec_uid_candidates))),
        )
    return profile


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _gender_label(value: Any) -> str:
    text = _clean_text(value)
    return {"1": "男", "2": "女", "0": "未知"}.get(text, text)


def has_collected_video_data(inserted_count: int, duplicate_count: int) -> bool:
    return inserted_count > 0 or duplicate_count > 0


def keyword_collection_end_reason(
    stop_reason: str,
    inserted: int,
    duplicate: int,
    received: int,
    max_count: int,
) -> str:
    if stop_reason == "max_count":
        return "达到本关键词新增条数上限（{} 条）".format(max_count)
    if stop_reason == "no_more":
        return "搜索接口报告没有更多结果"
    if stop_reason == "no_growth":
        if received and not inserted and duplicate:
            return "连续 6 轮没有新增，已返回内容均为重复视频"
        if not received:
            return "连续 6 轮没有收到可解析的视频数据"
        return "连续 6 轮没有发现新视频"
    return "达到采集等待时限"


def keyword_search_url(
    keyword: str, sort: str = "general", publish_time: str = "all"
) -> str:
    sort_types = {"general": "0", "likes": "1", "latest": "2"}
    publish_times = {"all": "0", "day": "1", "week": "7", "half_year": "182"}
    if sort not in sort_types:
        raise ValueError("不支持的排序方式")
    if publish_time not in publish_times:
        raise ValueError("不支持的发布时间范围")
    query = urlencode(
        {
            "type": "general",
            "sort_type": sort_types[sort],
            "publish_time": publish_times[publish_time],
        }
    )
    return "{}/jingxuan/search/{}?{}".format(
        DOUYIN_ORIGIN, quote(keyword, safe=""), query
    )


def video_records_from_payload(payload: Any) -> List[VideoRecord]:
    records: List[VideoRecord] = []
    seen = set()

    def add_aweme(aweme: Dict[str, Any]) -> None:
        aweme_id = _clean_text(aweme.get("aweme_id") or aweme.get("group_id"))
        if not aweme_id or aweme_id in seen:
            return
        author = aweme.get("author") if isinstance(aweme.get("author"), dict) else {}
        statistics = (
            aweme.get("statistics") if isinstance(aweme.get("statistics"), dict) else {}
        )
        uid, sec_uid = _normalize_identity(
            _clean_text(author.get("uid") or author.get("user_id")),
            _clean_text(author.get("sec_uid") or author.get("sec_user_id")),
        )
        seen.add(aweme_id)
        records.append(
            VideoRecord(
                aweme_id=aweme_id,
                description=_clean_text(aweme.get("desc") or aweme.get("description")),
                create_time=_safe_int(aweme.get("create_time")),
                nickname=_clean_text(author.get("nickname")),
                uid=uid,
                sec_uid=sec_uid,
                unique_id=_clean_text(author.get("unique_id")),
                short_id=_clean_text(author.get("short_id")),
                ip_label=_clean_text(
                    aweme.get("ip_attribution")
                    or author.get("ip_location")
                    or author.get("ip_label")
                ),
                gender=_gender_label(author.get("gender")),
                age=_clean_text(author.get("age")),
                recommend_count=_safe_int(statistics.get("recommend_count")),
                admire_count=_safe_int(statistics.get("admire_count")),
                digg_count=_safe_int(statistics.get("digg_count")),
                comment_count=_safe_int(statistics.get("comment_count")),
                collect_count=_safe_int(
                    statistics.get("collect_count") or statistics.get("collect_count_v2")
                ),
                share_count=_safe_int(statistics.get("share_count")),
                play_count=_safe_int(
                    statistics.get("play_count") or statistics.get("play_count_v2")
                ),
            )
        )

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 9:
            return
        if isinstance(value, dict):
            aweme_info = value.get("aweme_info")
            if isinstance(aweme_info, dict):
                add_aweme(aweme_info)
            if "aweme_id" in value and (
                "author" in value or "statistics" in value or "desc" in value
            ):
                add_aweme(value)
            for child in value.values():
                visit(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                visit(child, depth + 1)

    visit(payload)
    return records


def user_details_from_payload(payload: Any, target_sec_uid: str = "") -> Dict[str, str]:
    """Extract the public profile fields used to enrich comment rows."""
    best: Dict[str, str] = {}

    def visit(value: Any, depth: int = 0, inherited_sec_uid: str = "") -> None:
        nonlocal best
        if depth > 10:
            return
        if isinstance(value, dict):
            sec_uid = _clean_text(
                value.get("sec_uid") or value.get("sec_user_id")
            ) or inherited_sec_uid
            signature = _clean_text(
                value.get("signature") or value.get("profile_signature")
                or value.get("signature_desc") or value.get("bio")
                or value.get("desc") or value.get("description")
                or value.get("intro") or value.get("intro_desc")
            )
            auth_title = ""
            auth_info = value.get("special_state_info") or value.get("authentication_info")
            if isinstance(auth_info, dict):
                auth_title = _clean_text(auth_info.get("title") or auth_info.get("custom_verify"))
            contact_text = " ".join(item for item in (signature, auth_title) if item)
            if contact_text and (not target_sec_uid or not sec_uid or sec_uid == target_sec_uid):
                candidate = {
                    "sec_uid": sec_uid or target_sec_uid,
                    "nickname": _clean_text(value.get("nickname") or value.get("display_name")),
                    "unique_id": _clean_text(value.get("unique_id") or value.get("short_id")),
                    "signature": signature,
                    "contact_text": contact_text,
                }
                if len(candidate["contact_text"]) > len(best.get("contact_text", "")):
                    best = candidate
            for child in value.values():
                visit(child, depth + 1, sec_uid)
        elif isinstance(value, list):
            for child in value[:100]:
                visit(child, depth + 1, inherited_sec_uid)

    visit(payload)
    return best


def user_detail_api_url(sec_uid: str) -> str:
    """The public profile endpoint used by the reference collector."""
    query = urlencode(
        {
            "device_platform": "webapp",
            "aid": "6383",
            "channel": "channel_pc_web",
            "publish_video_strategy_type": "2",
            "source": "channel_pc_web",
            "sec_user_id": sec_uid,
            "personal_center_strategy": "1",
            "profile_other_record_enable": "1",
        }
    )
    return "{}/aweme/v1/web/user/profile/other/?{}".format(PROFILE_API_ORIGIN, query)


def reference_user_detail_api_url(sec_uid: str) -> str:
    """The same profile endpoint on the primary Douyin web origin."""
    return user_detail_api_url(sec_uid).replace(PROFILE_API_ORIGIN, REFERENCE_PROFILE_API_ORIGIN, 1)


def client_user_detail_api_url(sec_uid: str) -> str:
    """Client-compatible profile endpoint used as a second public source."""
    query = urlencode({
        "aid": "339757",
        "device_id": "7184690798967999755",
        "version_name": "1.0.0",
        "device_platform": "win32",
        "sec_user_id": sec_uid,
    })
    return "https://imdesktop.douyin.com/aweme/v1/web/user/profile/other/?{}".format(query)


def profile_phone_sources_from_payload(payload: Any, target_sec_uid: str = "") -> List[str]:
    """Collect phone-bearing public profile fields for one existing SecUID.

    The reference application reads the profile signature and public
    authentication text after resolving a SecUID.  Keep the source list
    narrow so unrelated response metadata is never treated as a contact.
    """
    sources: List[str] = []
    seen_nodes: set = set()

    def add(value: Any) -> None:
        text = _clean_text(value)
        if text and text not in sources:
            sources.append(text)

    def visit(value: Any, depth: int = 0, inherited_sec_uid: str = "") -> None:
        if depth > 12:
            return
        if isinstance(value, dict):
            marker = id(value)
            if marker in seen_nodes:
                return
            seen_nodes.add(marker)
            sec_uid = _clean_text(
                value.get("sec_uid") or value.get("sec_user_id")
            ) or inherited_sec_uid
            # The endpoint is already scoped by ``sec_user_id``. Some valid
            # responses omit that field, while others put a container UID on
            # a wrapper object. Do not discard the nested signature just
            # because the wrapper UID differs or is absent.
            for key in PROFILE_SIGNATURE_KEYS + (
                "custom_verify", "enterprise_verify_reason", "authentication",
                "nickname", "display_name", "name", "text", "content",
            ):
                if key in value:
                    add(value.get(key))
            for container_key in ("special_state_info", "authentication_info"):
                container = value.get(container_key)
                if isinstance(container, dict):
                    add(container.get("title"))
                    add(container.get("custom_verify"))
            for key in (
                "data", "result", "special_state_info", "authentication_info",
                "user_info", "user", "profile", "user_data", "comment",
                "comments", "comment_info",
            ):
                child = value.get(key)
                if isinstance(child, (dict, list, tuple)):
                    visit(child, depth + 1, sec_uid)
        elif isinstance(value, (list, tuple)):
            for child in value[:100]:
                visit(child, depth + 1, inherited_sec_uid)

    visit(payload)
    return sources


def profile_phone_sources_from_rsc(html: str) -> List[str]:
    """Extract known public profile text fields from a user-page RSC body."""
    text = str(html or "")
    sources: List[str] = []
    # RSC payloads contain escaped JSON keys and values.  Only inspect the
    # profile fields used by the reference flow, then apply the same phone
    # matcher to those values.
    field_pattern = re.compile(
        r"(?:signature|profile_signature|desc|description|bio|intro|"
        r"custom_verify|enterprise_verify_reason|title)"
        r"\\?['\"]?\s*:\s*\\?['\"]([^\\\"']{0,800})",
        re.IGNORECASE,
    )
    for match in field_pattern.finditer(text):
        value = match.group(1).replace(r"\\n", "\n").replace(r"\\u0026", "&")
        if value and value not in sources:
            sources.append(value)
    return sources


PHONE_PATTERN = re.compile(r"(?<!\d)1[3-9](?:[\s-]?\d){9}(?!\d)")
TRAVEL_MARKER_PATTERN = re.compile(r"(?:🌍|🌎|🌏|✈\ufe0f?|🛫|🛬|☀\ufe0f?|🌞|🌤)")
WECHAT_CANDIDATE_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_-]{5,19}(?![A-Za-z0-9_-])")

PROFILE_CONTAINER_KEYS = {
    "user", "user_info", "user_profile", "profile", "profile_user",
    "author", "author_info", "comment_user", "user_data",
    "special_state_info", "authentication_info",
}
PROFILE_SIGNATURE_KEYS = (
    "signature", "profile_signature", "signature_desc", "user_signature",
    "personal_signature", "bio", "desc", "description", "intro",
    "intro_desc",
)


def _profile_dicts(value: Any, depth: int = 0) -> Iterable[Dict[str, Any]]:
    """Yield the user dictionaries used by the web comment payload.

    The comment endpoint has shipped several shapes: ``user``, ``user_info``,
    and nested ``user_info.user``/``author`` objects.  Walking only one fixed
    level silently loses the signature while the comment itself still parses.
    Restrict recursion to known profile container keys so comment metadata is
    never mistaken for a user profile.
    """
    if depth > 6:
        return
    if isinstance(value, dict):
        yield value
        for key, child in value.items():
            if str(key).lower() not in PROFILE_CONTAINER_KEYS:
                continue
            if isinstance(child, (dict, list, tuple)):
                yield from _profile_dicts(child, depth + 1)
    elif isinstance(value, (list, tuple)):
        for child in value[:20]:
            yield from _profile_dicts(child, depth + 1)


def _profile_value(nodes: Sequence[Dict[str, Any]], keys: Sequence[str]) -> str:
    for node in nodes:
        for key in keys:
            value = _clean_text(node.get(key))
            if value:
                return value
    return ""


def _extract_phone(*texts: str) -> str:
    for text in texts:
        normalized = unicodedata.normalize("NFKC", str(text or ""))
        match = PHONE_PATTERN.search(normalized)
        if match:
            candidate = re.sub(r"[\s-]", "", match.group(0))
            if len(candidate) == 11 and PHONE_PATTERN.fullmatch(candidate):
                return candidate
    return ""


def _extract_wechat(signature: str) -> str:
    for marker in TRAVEL_MARKER_PATTERN.finditer(signature or ""):
        tail = (signature or "")[marker.end():].lstrip(" \t:：|-")
        match = WECHAT_CANDIDATE_PATTERN.match(tail)
        if match:
            return match.group(0)
    return ""


def comment_records_from_payload(
    payload: Any,
    aweme_id: str,
    extract_phone: bool = False,
    extract_wechat: bool = False,
    include_replies: bool = True,
    reply_parent_id: str = "",
    reply_context: bool = False,
) -> List[CommentRecord]:
    records: List[CommentRecord] = []
    seen = set()

    def visit(
        value: Any,
        depth: int = 0,
        parent_id: str = "",
        root_id: str = "",
        reply_context: bool = False,
    ) -> None:
        if depth > 9:
            return
        if isinstance(value, dict):
            comment_id = _clean_text(value.get("cid") or value.get("comment_id"))
            content = _clean_text(value.get("text") or value.get("content"))
            current_parent = (
                _clean_text(
                    value.get("parent_comment_id")
                    or value.get("reply_to_comment_id")
                    or value.get("reply_to_reply_id")
                )
                or parent_id
                or (reply_parent_id if reply_context else "")
            )
            current_root = (
                _clean_text(value.get("root_comment_id"))
                or root_id
                or (current_parent if reply_context else "")
                or (comment_id if comment_id and not reply_context else "")
            )
            user_roots = [
                value.get("user"), value.get("user_info"),
                value.get("author"), value.get("author_info"),
            ]
            user_nodes: List[Dict[str, Any]] = []
            for user_root in user_roots:
                user_nodes.extend(_profile_dicts(user_root))
            # Some comment responses put the public fields directly on the
            # comment object; include that final fallback after nested users.
            if not user_nodes:
                user_nodes.extend(_profile_dicts(value))
            user = user_nodes[0] if user_nodes else {}
            if comment_id and comment_id not in seen and (content or user_nodes):
                nickname = _profile_value(
                    user_nodes,
                    ("nickname", "display_name", "unique_id", "short_id", "name"),
                )
                signature = _profile_value(
                    user_nodes,
                    PROFILE_SIGNATURE_KEYS,
                )
                auth_title = _profile_value(
                    user_nodes, ("title", "custom_verify", "enterprise_verify_reason")
                )
                is_reply = bool(
                    reply_context
                    or current_parent
                    or value.get("reply_id")
                    or value.get("root_comment_id")
                )
                records.append(
                    CommentRecord(
                        comment_id=comment_id,
                        aweme_id=aweme_id,
                        content=content,
                        nickname=nickname,
                        unique_id=_clean_text(
                            _profile_value(user_nodes, ("unique_id", "short_id", "unique_id_str"))
                        ),
                        uid=_clean_text(
                            _profile_value(
                                user_nodes,
                                ("uid", "uid_str", "user_id", "id_str"),
                            )
                        ),
                        sec_uid=_clean_text(
                            _profile_value(user_nodes, ("sec_uid", "sec_user_id"))
                        ),
                        create_time=_safe_int(value.get("create_time")),
                        digg_count=_safe_int(value.get("digg_count")),
                        reply_count=_safe_int(value.get("reply_comment_total")),
                        parent_comment_id=current_parent,
                        root_comment_id=current_root,
                        reply_id=_clean_text(
                            comment_id
                            if is_reply
                            else ""
                        ),
                        profile_signature=signature,
                        gender=_gender_label(_profile_value(user_nodes, ("gender",))),
                        ip_label=_clean_text(
                            value.get("ip_label") or value.get("ip_location")
                            or _profile_value(user_nodes, ("ip_label", "ip_location"))
                        ),
                        phone_contact=(
                            _extract_phone(content, nickname, signature, auth_title)
                            if extract_phone else ""
                        ),
                        wechat_contact=(
                            _extract_wechat(signature) if extract_wechat else ""
                        ),
                    )
                )
                seen.add(comment_id)
            child_parent = comment_id or parent_id
            child_root = current_root or root_id or child_parent
            for key, child in value.items():
                child_key = str(key).lower()
                child_is_reply = child_key in {
                    "reply_comment", "reply_comments", "reply_list", "replies",
                }
                if child_is_reply and not include_replies:
                    continue
                visit(
                    child,
                    depth + 1,
                    parent_id=child_parent if child_is_reply else parent_id,
                    root_id=child_root if child_is_reply else root_id,
                    reply_context=reply_context or child_is_reply,
                )
        elif isinstance(value, list):
            for child in value[:500]:
                visit(child, depth + 1, parent_id, root_id, reply_context)

    visit(
        payload,
        parent_id=reply_parent_id,
        root_id=reply_parent_id,
        reply_context=reply_context,
    )
    return records


class CommentResponseCollector:
    def __init__(
        self,
        aweme_id: str,
        extract_phone: bool = False,
        extract_wechat: bool = False,
        include_replies: bool = True,
    ) -> None:
        self.aweme_id = aweme_id
        self.extract_phone = extract_phone
        self.extract_wechat = extract_wechat
        self.include_replies = include_replies
        self.batches: List[List[CommentRecord]] = []
        self.has_more: Optional[bool] = None
        self.response_seen = False
        self.reply_response_seen = False
        self.received_count = 0
        self.reply_count = 0
        self.http_statuses: List[int] = []
        self.parse_failures = 0
        self.response_urls: List[str] = []

    def observe(self, response: Any) -> None:
        path = urlsplit(response.url).path.lower()
        if "/comment/" not in path or not any(token in path for token in ("list", "reply")):
            return
        is_reply_response = "reply" in path
        if is_reply_response and not self.include_replies:
            return
        self.response_seen = True
        self.reply_response_seen = self.reply_response_seen or is_reply_response
        self.http_statuses.append(int(response.status))
        if len(self.response_urls) < 12:
            self.response_urls.append(str(response.url)[:220])
        if not response.ok:
            return
        try:
            payload = response_json_payload(response)
        except (PlaywrightError, ValueError, TypeError, json.JSONDecodeError):
            self.parse_failures += 1
            return
        records = comment_records_from_payload(
            payload,
            self.aweme_id,
            extract_phone=self.extract_phone,
            extract_wechat=self.extract_wechat,
            include_replies=self.include_replies,
            reply_context=is_reply_response,
            reply_parent_id=(
                parse_qs(urlsplit(response.url).query).get("comment_id", [""])[0]
                if is_reply_response else ""
            ),
        )
        if records:
            self.received_count += len(records)
            self.reply_count += sum(bool(item.reply_id) for item in records)
            self.batches.append(records)
        if not is_reply_response:
            has_more = payload_has_more(payload)
            if has_more is not None:
                self.has_more = has_more


def payload_has_more(payload: Any) -> Optional[bool]:
    if isinstance(payload, dict):
        if "has_more" in payload:
            value = payload.get("has_more")
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, str)):
                return str(value).lower() not in ("0", "false", "none", "")
        for child in payload.values():
            result = payload_has_more(child)
            if result is not None:
                return result
    elif isinstance(payload, list):
        for child in payload[:20]:
            result = payload_has_more(child)
            if result is not None:
                return result
    return None


def payload_indicates_rate_limit(payload: Any, depth: int = 0) -> bool:
    if depth > 8:
        return False
    markers = (
        "too many requests",
        "rate limit",
        "request too frequent",
        "请求过于频繁",
        "操作频繁",
        "访问频繁",
    )
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_text = str(key).lower()
            if key_text in ("message", "msg", "detail", "error", "description"):
                if any(marker in _clean_text(value).lower() for marker in markers):
                    return True
            if payload_indicates_rate_limit(value, depth + 1):
                return True
    elif isinstance(payload, list):
        return any(payload_indicates_rate_limit(item, depth + 1) for item in payload[:50])
    return False


def decode_chunked_json(body: bytes) -> Any:
    chunks = []
    position = 0
    while position < len(body):
        line_end = body.find(b"\r\n", position)
        if line_end < 0:
            break
        size_text = body[position:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError:
            chunks = []
            break
        position = line_end + 2
        if size == 0:
            break
        chunk_end = position + size
        if chunk_end > len(body):
            chunks = []
            break
        chunks.append(body[position:chunk_end])
        position = chunk_end
        if body[position : position + 2] == b"\r\n":
            position += 2
    decoded = b"".join(chunks) if chunks else body
    try:
        return json.loads(decoded.decode("utf-8-sig"))
    except json.JSONDecodeError:
        payloads = []
        for chunk in chunks:
            text = chunk.decode("utf-8-sig").strip()
            if not text:
                continue
            payloads.append(json.loads(text))
        if payloads:
            return payloads
        raise


def response_json_payload(response: Any) -> Any:
    try:
        return response.json()
    except (PlaywrightError, ValueError, TypeError):
        return decode_chunked_json(response.body())


def payload_needs_human(payload: Any, depth: int = 0) -> bool:
    if depth > 8:
        return False
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).lower() in ("search_nil_type", "search_nil_item"):
                if "verify_check" in _clean_text(value).lower():
                    return True
            if payload_needs_human(value, depth + 1):
                return True
    elif isinstance(payload, list):
        return any(payload_needs_human(item, depth + 1) for item in payload[:50])
    return False


class SearchResponseCollector:
    def __init__(self) -> None:
        self.batches: List[List[VideoRecord]] = []
        self.has_more: Optional[bool] = None
        self.verification_detected = False
        self.verification_confirmed = False
        self.search_response_seen = False
        self.decode_failed = False
        self.empty_response = False
        self.rate_limit_detected = False
        self.http_statuses: List[int] = []

    def observe(self, response: Any) -> None:
        path = urlsplit(response.url).path.lower()
        if any(marker in path for marker in VERIFICATION_RESPONSE_MARKERS):
            self.verification_detected = True
        if not any(marker in path for marker in SEARCH_RESPONSE_MARKERS):
            return
        self.search_response_seen = True
        try:
            status = int(response.status)
        except (AttributeError, TypeError, ValueError):
            status = 0
        if status:
            self.http_statuses.append(status)
        if status == 429:
            self.rate_limit_detected = True
        if not response.ok:
            return
        try:
            payload = response_json_payload(response)
        except (PlaywrightError, ValueError, TypeError, json.JSONDecodeError):
            self.decode_failed = True
            return
        self.decode_failed = False
        needs_human = payload_needs_human(payload)
        if payload_indicates_rate_limit(payload):
            self.rate_limit_detected = True
        if needs_human:
            self.verification_detected = True
            self.verification_confirmed = True
        else:
            self.verification_confirmed = False
        records = video_records_from_payload(payload)
        self.empty_response = not records
        if records:
            self.batches.append(records)
        has_more = payload_has_more(payload)
        if has_more is not None:
            self.has_more = has_more


def search_page_needs_human(page: Page, collector: SearchResponseCollector) -> bool:
    if page_needs_human(page):
        return True
    if collector.verification_confirmed:
        return True
    if not collector.verification_detected:
        return False
    try:
        return len(page.locator("body").inner_text(timeout=1000).strip()) < 20
    except (PlaywrightError, PlaywrightTimeoutError):
        return True


class ProfileCollector:
    def __init__(self, expected_sec_uid: str = "") -> None:
        self.profile = AccountProfile()
        # Known sec_uid from the stored session: any response naming a different
        # account is ignored instead of overwriting the real identity.
        self.expected_sec_uid = expected_sec_uid

    def observe(self, response: Any) -> None:
        url = response.url.lower()
        if not any(marker in url for marker in PROFILE_RESPONSE_MARKERS):
            return
        try:
            if not response.ok:
                return
            payload = response.json()
        except (PlaywrightError, ValueError, TypeError):
            return
        candidate = profile_from_payload(payload, self.expected_sec_uid)
        if candidate.has_identity:
            self.profile = merge_profiles(self.profile, candidate)

    def merge(self, profile: AccountProfile) -> None:
        self.profile = merge_profiles(self.profile, profile)


def has_authenticated_session(cookies: Iterable[Dict[str, Any]]) -> bool:
    now = datetime.now()
    for cookie in cookies:
        name = str(cookie.get("name", "")).lower()
        value = str(cookie.get("value", ""))
        if name not in SESSION_COOKIE_NAMES or not value:
            continue
        expires = cookie.get("expires")
        if expires in (None, -1, 0):
            return True
        try:
            expiry = datetime.fromtimestamp(float(expires))
        except (TypeError, ValueError, OSError):
            return True
        if expiry > now - timedelta(seconds=30):
            return True
    return False


def page_needs_human(page: Page) -> bool:
    if page.is_closed():
        return False
    url = page.url.lower()
    if "captcha" in url or "verify" in url:
        return True
    try:
        title = page.title().lower()
        if any(marker in title for marker in ("验证码", "验证", "captcha", "verify")):
            return True
        body_text = page.locator("body").inner_text(timeout=800)
    except (PlaywrightError, PlaywrightTimeoutError):
        return False
    return any(marker in body_text for marker in VERIFICATION_TEXT_MARKERS)


def activate_comment_section(page: Page) -> bool:
    candidates = (
        page.locator("[data-e2e='comment-icon']"),
        page.locator("[data-e2e='video-comment'], [data-e2e='comment-button']"),
        page.locator("[role='button'][aria-label*='评论']"),
        page.locator("button[aria-label*='评论'], button[title*='评论']"),
        page.get_by_role("button", name=re.compile(r"^评论(?:\s*\d+)?$")),
    )
    for candidate in candidates:
        try:
            for index in range(min(candidate.count(), 4)):
                button = candidate.nth(index)
                if button.is_visible() and button.is_enabled():
                    button.click(timeout=1200)
                    return True
        except (PlaywrightError, PlaywrightTimeoutError):
            continue
    return False


REPLY_EXPAND_PATTERN = re.compile(
    r"(?:展开|查看|更多).{0,12}(?:回复|条回复)|\d+\s*条回复"
)


def expand_visible_comment_replies(page: Page, limit: int, stop_event=None) -> int:
    if limit <= 0:
        return 0
    clicked = 0
    try:
        candidates = page.get_by_text(REPLY_EXPAND_PATTERN)
        for index in range(min(candidates.count(), limit)):
            if stop_event is not None and stop_event.is_set():
                raise BrowserTaskCancelled("任务已取消")
            candidate = candidates.nth(index)
            try:
                label = candidate.inner_text(timeout=300)
                if (
                    candidate.is_visible()
                    and REPLY_EXPAND_PATTERN.search(label)
                ):
                    was_expanded = candidate.evaluate(
                        "node => { if (node.dataset.dyopsExpanded) return true; "
                        "node.dataset.dyopsExpanded = '1'; return false; }"
                    )
                    if was_expanded:
                        continue
                    candidate.click(timeout=700)
                    clicked += 1
                    page.wait_for_timeout(180)
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
    except (PlaywrightError, PlaywrightTimeoutError):
        return clicked
    return clicked


class EdgeBrowserService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.mute_browser_audio = True
        self.auto_solve_captcha = False

    def set_mute_audio(self, enabled: bool) -> None:
        """运行抖音时是否静音浏览器（默认静音，避免刷视频时突然出声）。"""
        self.mute_browser_audio = bool(enabled)

    # 反自动化特征：抖音会检查 navigator.webdriver / 插件 / 语言 / WebGL 等，
    # 缺一项就容易被打成「自动化」进而出验证码。
    STEALTH_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
    Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
    Object.defineProperty(navigator, 'language', {get: () => 'zh-CN'});
    Object.defineProperty(navigator, 'platform', {get: () => 'Win32'});
    Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});
    Object.defineProperty(navigator, 'deviceMemory', {get: () => 8});
    Object.defineProperty(navigator, 'plugins', {
      get: () => [
        {name: 'PDF Viewer', filename: 'internal-pdf-viewer'},
        {name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer'},
        {name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer'},
      ],
    });
    Object.defineProperty(navigator, 'mimeTypes', {get: () => [{type: 'application/pdf'}]});
    window.chrome = window.chrome || {runtime: {}, loadTimes: function () {}, csi: function () {}};
    const originalQuery = navigator.permissions && navigator.permissions.query;
    if (originalQuery) {
      navigator.permissions.query = (parameters) =>
        parameters.name === 'notifications'
          ? Promise.resolve({state: Notification.permission})
          : originalQuery(parameters);
    }
    const getParameter = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function (parameter) {
      if (parameter === 37445) return 'Intel Inc.';
      if (parameter === 37446) return 'Intel Iris OpenGL Engine';
      return getParameter.apply(this, [parameter]);
    };
    """

    def launch_options(self, edge_path, headless: bool):
        """统一的启动参数。

        实测：用 `channel="msedge"` 启动时 Playwright 走的是**新版无头**，
        抖音的搜索页/推荐页能正常加载内容（老无头只给空壳）。
        """
        return {
            "executable_path": str(edge_path),
            "headless": headless,
            "channel": "msedge",
            "args": self.launch_args(),
        }

    def launch_args(self):
        """启动 Chromium 的通用参数（静音 + 反自动化开关）。"""
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate,MediaRouter",
        ]
        if getattr(self, "mute_browser_audio", True):
            args.append("--mute-audio")
        return args

    def set_auto_solve(self, enabled: bool) -> None:
        """运行时开关：是否在检测到验证码时先尝试自动滑块验证。"""
        self.auto_solve_captcha = bool(enabled)
        if enabled:
            self._preload_auto_solver()

    def _preload_auto_solver(self) -> None:
        """后台预热图像依赖，避免第一次遇到验证码时才加载。"""
        if getattr(self, "_auto_solver_warmed", False):
            return
        self._auto_solver_warmed = True

        def _warm() -> None:
            try:
                from . import auto_verify  # noqa: F401  触发 numpy/Pillow 导入
            except Exception:
                self._auto_solver_warmed = False

        threading.Thread(target=_warm, name="dyops-auto-verify-warmup", daemon=True).start()

    def _try_auto_solve(
        self,
        page: Page,
        progress: ProgressCallback,
        scene: str,
        stop_event: Optional[threading.Event] = None,
    ) -> bool:
        """检测到验证码时尝试自动处理；开关关闭或求解失败返回 False。

        失败时上层保持原有“人工验证”流程，不改变任务状态与数据。
        求解器内部的任何意外异常都被吞掉并记录，绝不中断主任务。
        """
        if not self.auto_solve_captcha:
            return False
        try:
            from .auto_verify import solve_captcha

            progress(
                "检测到验证码，自动验证已开启，正在尝试本地滑块识别（{}）...".format(scene)
            )
            outcome = solve_captcha(page, on_log=progress, stop_event=stop_event)
            if outcome.solved:
                progress(
                    "自动验证通过（{}，尝试 {} 次），继续任务。".format(scene, outcome.attempts)
                )
                return True
            progress(
                "自动验证未通过（{}，原因：{}），将转为人工验证。".format(scene, outcome.reason)
            )
            return False
        except Exception as error:  # 自动验证不得影响原有流程
            progress(
                "自动验证异常（{}）：{}；已转为人工验证。".format(
                    scene, str(error).splitlines()[0][:200]
                )
            )
            return False

    def require_edge(self) -> Path:
        edge_path = self.config.resolved_edge_executable()
        if not edge_path:
            raise FileNotFoundError(
                "未找到 Microsoft Edge。请安装 Edge，或在配置中指定 msedge.exe 路径。"
            )
        return edge_path

    def interactive_login(
        self,
        stop_event: threading.Event,
        progress: ProgressCallback,
        existing_state: Optional[Dict[str, Any]] = None,
    ) -> CapturedSession:
        edge_path = self.require_edge()
        progress("正在启动 Microsoft Edge...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, False))
            try:
                context = self._new_context(browser, existing_state)
                profile_collector = ProfileCollector()
                context.on("response", profile_collector.observe)
                page = context.new_page()
                progress("Edge 已打开，请在浏览器中完成登录。")
                page.goto(
                    self.config.home_url,
                    wait_until="domcontentloaded",
                    timeout=self.config.validation_timeout_seconds * 1000,
                )
                return self._wait_for_session(
                    browser=browser,
                    context=context,
                    page=page,
                    stop_event=stop_event,
                    progress=progress,
                    profile_collector=profile_collector,
                )
            finally:
                if browser.is_connected():
                    browser.close()

    def validate_session(
        self,
        storage_state: Dict[str, Any],
        stop_event: threading.Event,
        progress: ProgressCallback,
    ) -> SessionCheckResult:
        edge_path = self.require_edge()
        progress("正在使用无头 Edge 校验会话...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            try:
                context = self._new_context(browser, storage_state)
                stored_identity = profile_from_storage_state(storage_state or {})
                profile_collector = ProfileCollector(stored_identity.sec_uid)
                context.on("response", profile_collector.observe)
                page = context.new_page()
                if stop_event.is_set():
                    raise BrowserTaskCancelled("任务已取消")
                page.goto(
                    self.config.home_url,
                    wait_until="domcontentloaded",
                    timeout=self.config.validation_timeout_seconds * 1000,
                )
                if page_needs_human(page):
                    if self._try_auto_solve(page, progress, "会话校验", stop_event):
                        progress("验证已通过，继续校验会话。")
                    else:
                        return SessionCheckResult(
                            status=SessionStatus.NEEDS_HUMAN,
                            message="检测到验证，请使用可见 Edge 手动处理。",
                            current_url=page.url,
                        )
                cookies = context.cookies()
                if has_authenticated_session(cookies):
                    return SessionCheckResult(
                        status=SessionStatus.VALID,
                        message="会话有效。",
                        storage_state=context.storage_state(),
                        current_url=page.url,
                        profile=self._finish_profile_capture(
                            context, page, profile_collector, stop_event, progress
                        ),
                    )
                return SessionCheckResult(
                    status=SessionStatus.EXPIRED,
                    message="未检测到有效登录会话，请重新登录。",
                    current_url=page.url,
                )
            except BrowserTaskCancelled:
                raise
            except PlaywrightTimeoutError:
                return SessionCheckResult(
                    status=SessionStatus.ERROR,
                    message="会话校验超时，请检查网络后重试。",
                )
            except PlaywrightError as error:
                return SessionCheckResult(
                    status=SessionStatus.ERROR,
                    message="Edge 会话校验失败：{}".format(self._safe_error(error)),
                )
            finally:
                if browser.is_connected():
                    browser.close()

    def collect_keyword_videos(
        self,
        storage_state: Dict[str, Any],
        keywords: Sequence[str],
        config: Dict[str, Any],
        stop_event: threading.Event,
        progress: ProgressCallback,
        on_batch: Callable[[str, Sequence[VideoRecord]], Tuple[int, int]],
        on_keyword_status: Optional[Callable[[str, str, str], None]] = None,
    ) -> VideoCollectionResult:
        edge_path = self.require_edge()
        max_count = max(0, _safe_int(config.get("max_count")))
        min_interval = max(0.0, float(config.get("min_interval") or 0))
        max_interval = max(0.0, float(config.get("max_interval") or 0))
        if bool(min_interval) != bool(max_interval) or max_interval < min_interval:
            raise ValueError("采集间隔必须同时填写，且最大值不能小于最小值")
        total_inserted = total_duplicate = 0
        headless = True
        progress("正在启动无头 Edge...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            try:
                context = self._new_context(
                    browser,
                    storage_state,
                    viewport={"width": 600, "height": 600},
                )
                context.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in ("media", "font")
                    else route.continue_(),
                )
                page = context.new_page()

                def wait_for_manual_verification(
                    keyword: str,
                    collector: SearchResponseCollector,
                ) -> Optional[VideoCollectionResult]:
                    if headless:
                        if not self._try_auto_solve(page, progress, "视频采集", stop_event):
                            progress(
                                "关键词结束：{}；原因：检测到验证，无头采集已暂停，需完成验证后再继续。".format(
                                    keyword
                                )
                            )
                            return VideoCollectionResult(
                                status="needs_human",
                                message="无头模式检测到验证，请点击继续验证并在 Edge 中完成。",
                                collected_count=total_inserted,
                                duplicate_count=total_duplicate,
                                storage_state=context.storage_state(),
                            )
                        # 自动验证通过后，等待搜索数据重新到达；未收到则重载确认
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            if stop_event.is_set():
                                return VideoCollectionResult(
                                    status="canceled",
                                    message="采集已停止，已保存的数据不会丢失。",
                                    collected_count=total_inserted,
                                    duplicate_count=total_duplicate,
                                    storage_state=context.storage_state(),
                                )
                            if not browser.is_connected() or page.is_closed():
                                return VideoCollectionResult(
                                    status="needs_human",
                                    message="自动验证后 Edge 窗口已关闭，采集记录已暂停。",
                                    collected_count=total_inserted,
                                    duplicate_count=total_duplicate,
                                    storage_state=context.storage_state(),
                                )
                            if not search_page_needs_human(page, collector):
                                if not collector.search_response_seen:
                                    try:
                                        page.reload(
                                            wait_until="domcontentloaded",
                                            timeout=self.config.validation_timeout_seconds * 1000,
                                        )
                                        page.wait_for_timeout(2500)
                                    except (PlaywrightError, PlaywrightTimeoutError):
                                        pass
                                if not search_page_needs_human(page, collector):
                                    progress(
                                        "自动验证已通过，正在继续采集：{}".format(keyword)
                                    )
                                    return None
                            stop_event.wait(1.0)
                        progress(
                            "自动验证已通过，但未收到搜索数据，采集已暂停，请稍后重试。"
                        )
                        return VideoCollectionResult(
                            status="needs_human",
                            message="自动验证已通过，但未收到搜索数据，请稍后重试。",
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )
                    progress(
                        "检测到抖音验证，请在 Edge 中手动完成；通过后将自动继续采集。"
                    )
                    deadline = time.monotonic() + self.config.login_timeout_seconds
                    while time.monotonic() < deadline:
                        if stop_event.is_set():
                            return VideoCollectionResult(
                                status="canceled",
                                message="采集已停止，已保存的数据不会丢失。",
                                collected_count=total_inserted,
                                duplicate_count=total_duplicate,
                                storage_state=context.storage_state(),
                            )
                        if not browser.is_connected() or page.is_closed():
                            return VideoCollectionResult(
                                status="needs_human",
                                message="验证窗口已关闭，采集记录已暂停。",
                                collected_count=total_inserted,
                                duplicate_count=total_duplicate,
                                storage_state=context.storage_state(),
                            )
                        if not search_page_needs_human(page, collector):
                            if not collector.search_response_seen:
                                try:
                                    page.reload(
                                        wait_until="domcontentloaded",
                                        timeout=self.config.validation_timeout_seconds * 1000,
                                    )
                                    page.wait_for_timeout(2500)
                                except (PlaywrightError, PlaywrightTimeoutError):
                                    pass
                            if not search_page_needs_human(page, collector):
                                progress("验证已通过，正在继续采集：{}".format(keyword))
                                return None
                        stop_event.wait(1.0)
                    return VideoCollectionResult(
                        status="needs_human",
                        message="等待验证超时，采集记录已暂停。",
                        collected_count=total_inserted,
                        duplicate_count=total_duplicate,
                        storage_state=context.storage_state(),
                    )

                for keyword_index, keyword in enumerate(keywords, start=1):
                    if stop_event.is_set():
                        return VideoCollectionResult(
                            status="canceled",
                            message="采集已停止，已保存的数据不会丢失。",
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )
                    collector = SearchResponseCollector()
                    context.on("response", collector.observe)
                    if on_keyword_status:
                        on_keyword_status(keyword, "running", "")
                    progress(
                        "正在采集第 {}/{} 个关键词：{}".format(
                            keyword_index, len(keywords), keyword
                        )
                    )
                    search_url = keyword_search_url(
                        keyword,
                        str(config.get("sort") or "general"),
                        str(config.get("publish_time") or "all"),
                    )
                    try:
                        page.goto(
                            search_url,
                            wait_until="domcontentloaded",
                            timeout=self.config.validation_timeout_seconds * 1000,
                        )
                        page.wait_for_timeout(3000)
                    except PlaywrightTimeoutError:
                        context.remove_listener("response", collector.observe)
                        progress(
                            "关键词结束：{}；原因：搜索页加载超时。".format(keyword)
                        )
                        if on_keyword_status:
                            on_keyword_status(keyword, "failed", "搜索页加载超时")
                        return VideoCollectionResult(
                            status="failed",
                            message="搜索页加载超时，请检查网络后重试。",
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )

                    if search_page_needs_human(page, collector):
                        verification_result = wait_for_manual_verification(keyword, collector)
                        if verification_result:
                            context.remove_listener("response", collector.observe)
                            if on_keyword_status:
                                on_keyword_status(
                                    keyword,
                                    verification_result.status,
                                    verification_result.message,
                                )
                            return verification_result

                    keyword_inserted = 0
                    keyword_duplicate = 0
                    keyword_received = 0
                    no_growth_rounds = 0
                    deadline = time.monotonic() + 180
                    stop_reason = "timeout"
                    while time.monotonic() < deadline:
                        if stop_event.is_set():
                            context.remove_listener("response", collector.observe)
                            return VideoCollectionResult(
                                status="canceled",
                                message="采集已停止，已保存的数据不会丢失。",
                                collected_count=total_inserted,
                                duplicate_count=total_duplicate,
                                storage_state=context.storage_state(),
                            )
                        grew = False
                        while collector.batches:
                            batch = collector.batches.pop(0)
                            keyword_received += len(batch)
                            if max_count:
                                remaining = max_count - keyword_inserted
                                if remaining <= 0:
                                    stop_reason = "max_count"
                                    break
                                batch = batch[:remaining]
                            inserted, duplicate = on_batch(keyword, batch)
                            keyword_inserted += inserted
                            keyword_duplicate += duplicate
                            total_inserted += inserted
                            total_duplicate += duplicate
                            grew = grew or bool(inserted or duplicate)
                            progress(
                                "{}：本关键词新增 {}，去重 {}".format(
                                    keyword, keyword_inserted, keyword_duplicate
                                )
                            )
                        if max_count and keyword_inserted >= max_count:
                            stop_reason = "max_count"
                            break
                        if collector.has_more is False and not collector.batches:
                            stop_reason = "no_more"
                            break
                        if grew:
                            no_growth_rounds = 0
                        else:
                            no_growth_rounds += 1
                        if no_growth_rounds >= 6:
                            stop_reason = "no_growth"
                            break
                        page.mouse.wheel(0, 1600)
                        wait_seconds = (
                            random.uniform(min_interval, max_interval)
                            if min_interval and max_interval
                            else 1.4
                        )
                        stop_event.wait(wait_seconds)
                        page.wait_for_timeout(300)
                        if search_page_needs_human(page, collector):
                            verification_result = wait_for_manual_verification(
                                keyword, collector
                            )
                            if verification_result:
                                context.remove_listener("response", collector.observe)
                                if on_keyword_status:
                                    on_keyword_status(
                                        keyword,
                                        verification_result.status,
                                        verification_result.message,
                                    )
                                return verification_result
                    end_reason = keyword_collection_end_reason(
                        stop_reason,
                        keyword_inserted,
                        keyword_duplicate,
                        keyword_received,
                        max_count,
                    )
                    if not collector.search_response_seen:
                        context.remove_listener("response", collector.observe)
                        message = "未收到搜索数据，请检查 Edge 页面或稍后重试。"
                        progress(
                            "关键词结束：{}；原因：{}；新增 {}，去重 {}。".format(
                                keyword, message, keyword_inserted, keyword_duplicate
                            )
                        )
                        if on_keyword_status:
                            on_keyword_status(keyword, "failed", message)
                        return VideoCollectionResult(
                            status="failed",
                            message=message,
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )
                    if not has_collected_video_data(keyword_inserted, keyword_duplicate):
                        context.remove_listener("response", collector.observe)
                        if collector.rate_limit_detected:
                            message = "搜索接口提示请求频繁或返回 HTTP 429，本关键词因频率限制未采集到视频。"
                        elif collector.decode_failed:
                            message = "搜索响应解析失败，未能确认是否有视频；请刷新会话后重试。"
                        elif collector.http_statuses and not 200 <= collector.http_statuses[-1] < 300:
                            message = "搜索接口返回 HTTP {}，请求未成功；请查看账号状态或稍后重试。".format(
                                collector.http_statuses[-1]
                            )
                        elif keyword_received:
                            message = "收到搜索数据但未能保存视频，请检查数据格式或稍后重试。"
                        else:
                            message = "{}；搜索响应没有可解析的视频，可能是当前关键词无结果或数据格式暂不支持。".format(
                                end_reason
                            )
                        progress(
                            "关键词结束：{}；原因：{}；新增 {}，去重 {}。".format(
                                keyword, message, keyword_inserted, keyword_duplicate
                            )
                        )
                        if on_keyword_status:
                            on_keyword_status(keyword, "failed", message)
                        return VideoCollectionResult(
                            status="failed",
                            message=message,
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )
                    context.remove_listener("response", collector.observe)
                    progress(
                        "关键词结束：{}；原因：{}；新增 {}，去重 {}。".format(
                            keyword,
                            end_reason,
                            keyword_inserted,
                            keyword_duplicate,
                        )
                    )
                    if on_keyword_status:
                        on_keyword_status(keyword, "success", "")
                progress(
                    "本次采集记录已完成：共新增 {} 条、去重 {} 条。视频结果按采集记录保存，其他记录的数据仍可在对应记录中查看。".format(
                        total_inserted, total_duplicate
                    )
                )
                return VideoCollectionResult(
                    status="success",
                    message="视频采集完成：新增 {} 条，去重 {} 条。".format(
                        total_inserted, total_duplicate
                    ),
                    collected_count=total_inserted,
                    duplicate_count=total_duplicate,
                    storage_state=context.storage_state(),
                )
            finally:
                if browser.is_connected():
                    browser.close()

    def collect_video_comments(
        self,
        storage_state: Dict[str, Any],
        aweme_id: str,
        max_count: int,
        stop_event: threading.Event,
        progress: ProgressCallback,
        on_batch: Callable[[Sequence[CommentRecord]], Tuple[int, int]],
        on_user_detail: Optional[Callable[[str, str, str, str, str, str], int]] = None,
        on_phone_result: Optional[Callable[[str, str, str], None]] = None,
        get_cached_user_detail: Optional[Callable[[str], Optional[Dict[str, str]]]] = None,
        # Comment collection should stay on the comment response path by
        # default.  Profile lookups are an explicit opt-in for callers that
        # need enrichment; the UI's separate phone action owns that work.
        fetch_user_detail: bool = False,
        extract_phone: bool = False,
        extract_wechat: bool = False,
        include_replies: bool = True,
    ) -> CommentCollectionResult:
        edge_path = self.require_edge()
        limit = max(1, _safe_int(max_count))
        progress("正在启动无头 Edge 并打开视频评论页...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            try:
                context = self._new_context(browser, storage_state)
                context.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in ("media", "font")
                    else route.continue_(),
                )
                page = context.new_page()
                collector = CommentResponseCollector(
                    aweme_id,
                    extract_phone=extract_phone,
                    extract_wechat=extract_wechat,
                    include_replies=include_replies,
                )
                context.on("response", collector.observe)
                # Use the already loaded Douyin page so profile requests share
                # the same origin, cookies, and browser fingerprint.
                detail_page = page
                try:
                    progress("正在打开视频页面：{}".format(aweme_id))
                    video_url = "{}/video/{}".format(DOUYIN_ORIGIN, quote(aweme_id, safe=""))
                    progress("视频链接：{}".format(video_url))
                    if stop_event.is_set():
                        raise BrowserTaskCancelled("任务已取消")
                    page.goto(
                        video_url,
                        wait_until="domcontentloaded",
                        timeout=self.config.validation_timeout_seconds * 1000,
                    )
                    _wait_interruptible(page, stop_event, 2500)
                    try:
                        page_title = page.title().strip()[:100] or "(空)"
                    except PlaywrightError:
                        page_title = "(不可用)"
                    progress("视频页面已加载：{}；标题：{}".format(page.url[:180], page_title))
                except PlaywrightTimeoutError:
                    progress("视频页面加载超时：{}；最终地址：{}".format(video_url, page.url[:180]))
                    return CommentCollectionResult("failed", "视频评论页加载超时；视频链接：{}。".format(video_url))
                if page_needs_human(page):
                    if not self._try_auto_solve(page, progress, "评论采集", stop_event):
                        progress("检测到页面验证，已暂停当前视频；未继续请求评论接口。视频链接：{}".format(video_url))
                        return CommentCollectionResult(
                            "needs_human", "检测到页面验证，评论采集已暂停；请先在账号管理中完成验证。",
                            storage_state=context.storage_state(),
                        )
                    progress("自动验证已通过，继续加载评论。视频链接：{}".format(video_url))
                    _wait_interruptible(page, stop_event, 2000)

                clicked_comment_entry = activate_comment_section(page)
                if clicked_comment_entry:
                    progress("已打开视频评论入口，正在等待评论列表加载...")
                    _wait_interruptible(page, stop_event, 1200)
                else:
                    progress("页面未找到可点击的评论入口，继续检查是否已自动加载评论。视频链接：{}".format(video_url))

                inserted = duplicate = no_growth = reply_clicks = 0
                # The reference collector queues public profile lookups while
                # comment pages are still being read.  Keep the queue inside
                # this task (there is no separate "complete profile" action)
                # and de-duplicate it by SecUID.
                pending_sec_uids: List[str] = []
                queued_sec_uids = set()
                profile_updated = 0
                profile_fetch_success = 0
                profile_cache_hits = 0
                reply_settle_until = 0.0
                deadline = time.monotonic() + 120

                def fetch_profile_batch(sec_uids: Sequence[str]) -> List[Dict[str, Any]]:
                    """Fetch several public profiles with the current Edge session.

                    Playwright's sync objects must stay on the worker thread, so
                    the requests are issued by one page with Promise.all.  A
                    failed item is returned as a structured error and does not
                    stop comment collection for the remaining items.
                    """
                    urls = [user_detail_api_url(value) for value in sec_uids]
                    if not urls:
                        return []
                    if stop_event.is_set():
                        raise BrowserTaskCancelled("任务已取消")
                    try:
                        values = detail_page.evaluate(
                            """async (urls) => Promise.all(urls.map(async (url) => {
                                try {
                                    const response = await fetch(url, {
                                        credentials: 'include',
                                        headers: {'accept': 'application/json, text/plain, */*'}
                                    });
                                    const text = await response.text();
                                    let payload = null;
                                    try { payload = text ? JSON.parse(text) : null; } catch (_) {}
                                    return {ok: response.ok, status: response.status, payload};
                                } catch (error) {
                                    return {ok: false, status: 0, error: String(error)};
                                }
                            }))""",
                            urls,
                        )
                        if isinstance(values, list) and any(
                            isinstance(item, dict) and item.get("ok") for item in values
                        ):
                            return values
                    except (PlaywrightError, PlaywrightTimeoutError):
                        pass
                    # Some Edge builds reject cross-origin fetch from the
                    # video page even though the same cookies are valid.  The
                    # context request client shares that cookie jar and is a
                    # reliable fallback for the same endpoint.
                    fallback: List[Dict[str, Any]] = []
                    for url in urls:
                        if stop_event.is_set():
                            raise BrowserTaskCancelled("任务已取消")
                        try:
                            response = context.request.get(
                                url,
                                timeout=10000,
                                headers={
                                    "accept": "application/json, text/plain, */*",
                                    "referer": DOUYIN_ORIGIN + "/",
                                },
                            )
                            payload = response.json() if response.ok else None
                            fallback.append({
                                "ok": bool(response.ok),
                                "status": int(response.status),
                                "payload": payload,
                            })
                        except (PlaywrightError, ValueError, TypeError):
                            fallback.append({"ok": False, "status": 0})
                    return fallback

                def process_profile_queue() -> None:
                    nonlocal profile_updated, profile_fetch_success
                    nonlocal profile_cache_hits
                    if not fetch_user_detail or not pending_sec_uids:
                        return
                    profile_batch = pending_sec_uids[:8]
                    del pending_sec_uids[: len(profile_batch)]
                    progress("用户简介队列新增 {} 个，正在并行读取...".format(len(profile_batch)))
                    results = fetch_profile_batch(profile_batch)
                    for sec_uid, result in zip(profile_batch, results):
                        if not isinstance(result, dict) or not result.get("ok"):
                            if extract_phone and on_phone_result:
                                on_phone_result(
                                    sec_uid,
                                    "failed",
                                    "HTTP {}".format(
                                        result.get("status", 0)
                                        if isinstance(result, dict) else 0
                                    ),
                                )
                            progress(
                                "用户简介读取失败：{}（HTTP {}），继续评论采集。".format(
                                    sec_uid, result.get("status", 0) if isinstance(result, dict) else 0
                                )
                            )
                            continue
                        details = user_details_from_payload(result.get("payload"), sec_uid)
                        if extract_phone and not _extract_phone(
                            details.get("nickname", ""),
                            details.get("contact_text", details.get("signature", "")),
                        ):
                            # The reference build also tries the desktop
                            # profile endpoint. Keep it as a fallback so the
                            # normal comment path remains unchanged.
                            try:
                                fallback_response = context.request.get(
                                    client_user_detail_api_url(sec_uid),
                                    timeout=10000,
                                    headers={
                                        "accept": "application/json, text/plain, */*",
                                        "referer": DOUYIN_ORIGIN + "/",
                                    },
                                )
                                if fallback_response.ok:
                                    fallback_details = user_details_from_payload(
                                        fallback_response.json(), sec_uid
                                    )
                                    if len(fallback_details.get("contact_text", "")) > len(
                                        details.get("contact_text", "")
                                    ):
                                        details = fallback_details
                            except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError):
                                pass
                        if not details:
                            if extract_phone and on_phone_result:
                                on_phone_result(sec_uid, "empty", "资料未返回公开简介")
                            progress("用户简介接口未返回可用简介：{}。".format(sec_uid))
                            continue
                        profile_fetch_success += 1
                        phone = (
                            _extract_phone(
                                details.get("nickname", ""),
                                details.get("contact_text", details.get("signature", "")),
                            )
                            if extract_phone else ""
                        )
                        if extract_phone and on_phone_result:
                            on_phone_result(sec_uid, "matched" if phone else "empty", "")
                        wechat = (
                            _extract_wechat(details.get("signature", ""))
                            if extract_wechat else ""
                        )
                        updated_count = (
                            on_user_detail(
                                sec_uid,
                                details.get("nickname", ""),
                                details.get("signature", ""),
                                phone,
                                wechat,
                                details.get("unique_id", ""),
                            )
                            if on_user_detail else 0
                        )
                        profile_updated += updated_count
                        progress(
                            "用户简介回填：{}，更新 {} 条评论记录。".format(
                                sec_uid, updated_count
                            )
                        )

                def canceled_result() -> CommentCollectionResult:
                    """取消时立即返回，不再导出会话状态。

                    context.storage_state() 冷启动要 2 秒以上，取消时沿用上一次
                    已保存的会话即可，没必要为了存一份重复的状态让用户干等。
                    """
                    progress("已收到停止指令，正在关闭浏览器...")
                    return CommentCollectionResult(
                        "canceled", "评论采集已停止，已保存的数据不会丢失。",
                        inserted, duplicate, None,
                    )

                while (time.monotonic() < deadline or pending_sec_uids) and (
                    inserted < limit or pending_sec_uids
                ):
                    if stop_event.is_set():
                        return canceled_result()
                    before = inserted
                    while collector.batches and inserted < limit:
                        batch = collector.batches.pop(0)
                        batch = batch[: limit - inserted]
                        added, repeated = on_batch(batch)
                        for item in batch:
                            if fetch_user_detail and item.sec_uid and item.sec_uid not in queued_sec_uids and (
                                not item.profile_signature or not item.unique_id or extract_phone
                            ):
                                queued_sec_uids.add(item.sec_uid)
                                cached = get_cached_user_detail(item.sec_uid) if get_cached_user_detail else None
                                if cached and cached.get("profile_signature") and cached.get("unique_id") and (
                                    not extract_phone or cached.get("phone_contact")
                                ):
                                    profile_cache_hits += 1
                                    profile_updated += on_user_detail(
                                        item.sec_uid,
                                        cached.get("nickname", ""),
                                        cached["profile_signature"],
                                        cached.get("phone_contact", "") or (
                                            _extract_phone(item.content, item.nickname, cached["profile_signature"])
                                            if extract_phone else ""
                                        ),
                                        cached.get("wechat_contact", "") or (
                                            _extract_wechat(cached["profile_signature"])
                                            if extract_wechat else ""
                                        ),
                                        cached.get("unique_id", ""),
                                    ) if on_user_detail else 0
                                else:
                                    pending_sec_uids.append(item.sec_uid)
                        inserted += added
                        duplicate += repeated
                    process_profile_queue()
                    if include_replies and reply_clicks < limit:
                        expanded = expand_visible_comment_replies(
                            page, min(20, limit - reply_clicks), stop_event
                        )
                        if expanded:
                            reply_clicks += expanded
                            reply_settle_until = time.monotonic() + 4.0
                            progress("已展开 {} 个二级回复入口，等待回复加载...".format(expanded))
                            _wait_interruptible(page, stop_event, 600)
                    if inserted >= limit and not pending_sec_uids:
                        break
                    if collector.has_more is False and not pending_sec_uids:
                        if include_replies and time.monotonic() < reply_settle_until:
                            _wait_interruptible(page, stop_event, 250)
                            continue
                        break
                    if inserted == before:
                        no_growth += 1
                    else:
                        no_growth = 0
                    if no_growth >= 6:
                        break
                    try:
                        comment_region = page.locator(
                            "[data-e2e='comment-list'], [data-e2e='comment-container'], "
                            "[class*='comment-list']"
                        ).first
                        box = comment_region.bounding_box() if comment_region.is_visible() else None
                    except (PlaywrightError, PlaywrightTimeoutError):
                        box = None
                    if box:
                        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                        page.mouse.wheel(0, 900)
                    else:
                        page.mouse.wheel(0, 900)
                    _wait_interruptible(page, stop_event, 1200)

                context.remove_listener("response", collector.observe)
                if not collector.response_seen:
                    progress(
                        "评论接口诊断：未捕获评论列表响应；HTTP 状态记录 {}；解析失败 {} 次。".format(
                            collector.http_statuses[-6:] or "无", collector.parse_failures
                        )
                    )
                    try:
                        page_title = page.title().strip()[:100]
                    except PlaywrightError:
                        page_title = "(不可用)"
                    return CommentCollectionResult(
                        "failed",
                        "未触发评论列表请求：{}；页面标题：{}；当前地址：{}。"
                        "请确认视频可访问、评论区对当前账号开放，且页面已正常载入。".format(
                            "已点击评论入口" if clicked_comment_entry else "页面未找到评论入口",
                            page_title or "(空)", page.url[:180],
                        ),
                        inserted, duplicate,
                        context.storage_state(),
                    )
                failed_statuses = [status for status in collector.http_statuses if status >= 400]
                if failed_statuses and not collector.received_count:
                    progress(
                        "评论接口诊断：捕获响应 {} 个，状态 {}，解析到 0 条。".format(
                            len(collector.http_statuses), collector.http_statuses[-6:]
                        )
                    )
                    status_text = ",".join(str(status) for status in failed_statuses[-3:])
                    return CommentCollectionResult(
                        "failed", "评论接口请求失败，HTTP 状态：{}。".format(status_text),
                        inserted, duplicate, context.storage_state(),
                    )
                if not collector.received_count:
                    progress(
                        "评论接口诊断：响应已到达但记录数为 0，解析失败 {} 次；响应地址 {}。".format(
                            collector.parse_failures,
                            collector.response_urls[-1] if collector.response_urls else "无",
                        )
                    )
                    return CommentCollectionResult(
                        "failed",
                        "评论接口已响应，但没有解析到评论记录（解析失败 {} 次）。".format(
                            collector.parse_failures
                        ), inserted,
                        duplicate, context.storage_state(),
                    )
                progress(
                    "评论列表读取结束：接口收到 {} 条（含二级回复 {} 条），新增 {}，重复 {}。".format(
                        collector.received_count, collector.reply_count,
                        inserted, duplicate
                    )
                )
                progress(
                    "评论接口诊断：响应 {} 个，HTTP {}。".format(
                        len(collector.http_statuses), collector.http_statuses[-6:] or "无"
                    )
                )
                if fetch_user_detail:
                    progress(
                        "简介补全汇总：处理 {} 个不同用户（本地缓存命中 {}，资料页读取成功 {}），回填 {} 条评论记录。".format(
                            len(queued_sec_uids), profile_cache_hits,
                            profile_fetch_success, profile_updated
                        )
                    )
                return CommentCollectionResult(
                    "success",
                    "评论采集完成：新增 {} 条，重复 {} 条，识别二级回复 {} 条。{}".format(
                        inserted,
                        duplicate,
                        collector.reply_count,
                        "已展开入口 {} 次。".format(reply_clicks)
                        if include_replies else "二级回复采集未启用。",
                    ),
                    inserted,
                    duplicate,
                    context.storage_state(),
                )
            finally:
                if browser.is_connected():
                    browser.close()

    def collect_user_phones(
        self,
        storage_state: Dict[str, Any],
        sec_uids: Sequence[str],
        stop_event: threading.Event,
        progress: ProgressCallback,
        on_phone: Callable[[str, str], int],
        on_result: Optional[Callable[[str, str, str], None]] = None,
    ) -> PhoneCollectionResult:
        """Resolve phones for existing comment users without recollecting comments."""
        edge_path = self.require_edge()
        unique_ids = []
        seen = set()
        for value in sec_uids:
            sec_uid = _clean_text(value)
            if sec_uid and sec_uid not in seen:
                seen.add(sec_uid)
                unique_ids.append(sec_uid)
        if not unique_ids:
            return PhoneCollectionResult("success", "没有待采集手机号的用户。")

        progress("正在启动无头 Edge，按已有用户 ID 读取手机号...")
        processed = matched = updated = 0
        failures = 0
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            try:
                context = self._new_context(browser, storage_state)

                def read_profile(sec_uid: str) -> Tuple[str, int, bool]:
                    api_status = 0
                    sources: List[str] = []
                    for profile_url in (
                        reference_user_detail_api_url(sec_uid),
                        user_detail_api_url(sec_uid),
                        client_user_detail_api_url(sec_uid),
                    ):
                        try:
                            response = context.request.get(
                                profile_url,
                                timeout=15000,
                                headers={
                                    "accept": "application/json, text/plain, */*",
                                    "referer": DOUYIN_ORIGIN + "/",
                                },
                            )
                            api_status = int(response.status)
                            if response.ok:
                                sources.extend(
                                    profile_phone_sources_from_payload(response.json(), sec_uid)
                                )
                                if _extract_phone(*sources):
                                    break
                        except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError):
                            continue

                    phone = _extract_phone(*sources)
                    if phone:
                        return phone, api_status, False

                    # The reference build falls back to the public user page's
                    # RSC stream when the profile endpoint is empty or rate
                    # limited.  This still uses the same stored session.
                    try:
                        page_response = context.request.get(
                            "{}/user/{}".format(DOUYIN_ORIGIN, quote(sec_uid, safe="")),
                            timeout=15000,
                            headers={
                                "accept": "text/html,application/xhtml+xml",
                                "referer": DOUYIN_ORIGIN + "/",
                            },
                        )
                        if page_response.ok:
                            sources.extend(profile_phone_sources_from_rsc(page_response.text()))
                    except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError):
                        pass
                    return _extract_phone(*sources), api_status, True

                for index, sec_uid in enumerate(unique_ids, start=1):
                    if stop_event.is_set():
                        return PhoneCollectionResult(
                            "canceled",
                            "手机号采集已停止，已写入的数据不会丢失。",
                            processed, matched, updated, context.storage_state(),
                        )
                    progress("正在读取第 {}/{} 个用户：{}".format(index, len(unique_ids), sec_uid))
                    phone, api_status, used_fallback = read_profile(sec_uid)
                    processed += 1
                    if phone:
                        matched += 1
                        updated_count = max(0, int(on_phone(sec_uid, phone)))
                        updated += updated_count
                        if on_result:
                            on_result(sec_uid, "matched", "")
                        progress("用户 {}：识别到手机号 {}，更新 {} 条已有数据。".format(
                            sec_uid, phone, updated_count
                        ))
                    elif api_status >= 400:
                        failures += 1
                        if on_result:
                            on_result(sec_uid, "failed", "HTTP {}".format(api_status))
                        progress("用户 {}：资料接口 HTTP {}，未识别到手机号。".format(
                            sec_uid, api_status
                        ))
                    else:
                        if on_result:
                            on_result(sec_uid, "empty", "")
                        progress("用户 {}：资料中没有手机号。{}".format(
                            sec_uid, "已尝试用户页补读。" if used_fallback else ""
                        ))
                    if index < len(unique_ids):
                        stop_event.wait(0.35)

                return PhoneCollectionResult(
                    "success",
                    "手机号采集完成：处理 {} 个用户，识别 {} 个手机号，更新 {} 条数据，失败 {} 个。".format(
                        processed, matched, updated, failures
                    ),
                    processed,
                    matched,
                    updated,
                    context.storage_state(),
                )
            except (PlaywrightError, PlaywrightTimeoutError) as error:
                return PhoneCollectionResult(
                    "failed", "手机号采集失败：{}".format(self._safe_error(error)),
                    processed, matched, updated,
                )
            finally:
                if browser.is_connected():
                    browser.close()

    def resolve_search_verification(
        self,
        storage_state: Dict[str, Any],
        keyword: str,
        stop_event: threading.Event,
        progress: ProgressCallback,
    ) -> SessionCheckResult:
        edge_path = self.require_edge()
        progress("正在打开可见 Edge...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, False))
            try:
                context = self._new_context(browser, storage_state)
                collector = SearchResponseCollector()
                context.on("response", collector.observe)
                page = context.new_page()
                page.goto(
                    keyword_search_url(keyword),
                    wait_until="domcontentloaded",
                    timeout=self.config.validation_timeout_seconds * 1000,
                )
                progress("请在 Edge 中完成人工验证，完成后程序会自动重新检测。")
                deadline = time.monotonic() + self.config.login_timeout_seconds
                healthy_rounds = 0
                while time.monotonic() < deadline:
                    if stop_event.is_set():
                        raise BrowserTaskCancelled("验证已取消")
                    if not browser.is_connected() or page.is_closed():
                        raise BrowserTaskCancelled("Edge 窗口已关闭，验证未完成")
                    try:
                        body_text = page.locator("body").inner_text(timeout=1000).strip()
                    except (PlaywrightError, PlaywrightTimeoutError):
                        body_text = ""
                    healthy = (
                        collector.search_response_seen
                        and not collector.verification_confirmed
                        and len(body_text) > 20
                        and not page_needs_human(page)
                    )
                    if healthy:
                        healthy_rounds += 1
                        if healthy_rounds >= 2:
                            return SessionCheckResult(
                                status=SessionStatus.VALID,
                                message="验证完成，可以重新开始采集。",
                                storage_state=context.storage_state(),
                                current_url=page.url,
                            )
                    else:
                        healthy_rounds = 0
                    stop_event.wait(1.0)
                return SessionCheckResult(
                    status=SessionStatus.NEEDS_HUMAN,
                    message="等待验证超时，请稍后重试。",
                    storage_state=context.storage_state(),
                    current_url=page.url,
                )
            except PlaywrightTimeoutError:
                return SessionCheckResult(
                    status=SessionStatus.ERROR,
                    message="验证页面加载超时。",
                )
            finally:
                if browser.is_connected():
                    browser.close()

    @staticmethod
    def headless_safe_user_agent(browser) -> str:
        """用浏览器真实版本号拼 UA，去掉 Chromium 无头自带的 "Headless" 字样。

        实测：`headless=True` 时 navigator.userAgent 是
        `...HeadlessChrome/156.0.0.0...`，这是被判自动化最直接的证据；
        而写死一个版本号又会和 JS 里的浏览器版本自相矛盾。所以按真实版本派生。
        """
        version = "130.0.0.0"
        try:
            version = str(getattr(browser, "version", "") or version)
        except Exception:
            pass
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/{v} Safari/537.36 Edg/{v}".format(v=version)
        )

    @staticmethod
    def _new_context(
        browser: Browser,
        storage_state: Optional[Dict[str, Any]],
        viewport: Optional[Dict[str, int]] = None,
    ) -> BrowserContext:
        options: Dict[str, Any] = {
            "viewport": viewport or {"width": 1440, "height": 900},
            "screen": {"width": 1920, "height": 1080},
            "locale": "zh-CN",
            "timezone_id": "Asia/Shanghai",
            "color_scheme": "light",
            "device_scale_factor": 1,
            "has_touch": False,
            "is_mobile": False,
            # 关键：无头模式下 Chromium 的默认 UA 里带 "HeadlessChrome"，这是最致命的暴露点。
            # 这里用「浏览器真实版本号」拼 UA（去掉 Headless 字样），既不自相矛盾也不暴露无头。
            "user_agent": EdgeBrowserService.headless_safe_user_agent(browser),
            "extra_http_headers": {"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        }
        if storage_state:
            options["storage_state"] = storage_state
        context = browser.new_context(**options)
        try:
            context.add_init_script(EdgeBrowserService.STEALTH_SCRIPT)
        except Exception:
            pass
        return context

    def _wait_for_session(
        self,
        browser: Browser,
        context: BrowserContext,
        page: Page,
        stop_event: threading.Event,
        progress: ProgressCallback,
        profile_collector: ProfileCollector,
    ) -> CapturedSession:
        deadline = time.monotonic() + self.config.login_timeout_seconds
        verification_reported = False
        auto_tried = False
        while time.monotonic() < deadline:
            if stop_event.is_set():
                raise BrowserTaskCancelled("登录已取消")
            if not browser.is_connected() or page.is_closed():
                raise BrowserTaskCancelled("Edge 窗口已关闭，登录未完成")
            needs_human = page_needs_human(page)
            if needs_human:
                if not verification_reported:
                    verification_reported = True
                    if self.auto_solve_captcha and not auto_tried:
                        auto_tried = True
                        if self._try_auto_solve(page, progress, "登录", stop_event):
                            verification_reported = False
                            progress("自动验证已通过，继续等待登录状态...")
                            stop_event.wait(self.config.cookie_poll_interval_seconds)
                            continue
                    progress("检测到验证，请在当前 Edge 窗口中手动完成。")
            else:
                cookies = context.cookies()
                if has_authenticated_session(cookies):
                    progress("登录成功，正在读取账号信息...")
                    profile = self._finish_profile_capture(
                        context, page, profile_collector, stop_event, progress
                    )
                    return CapturedSession(
                        storage_state=context.storage_state(),
                        cookie_count=len(cookies),
                        captured_url=page.url,
                        profile=profile,
                    )
            stop_event.wait(self.config.cookie_poll_interval_seconds)
        raise TimeoutError("等待登录超时，请重新登录账号")

    @staticmethod
    def _finish_profile_capture(
        context: BrowserContext,
        page: Page,
        collector: ProfileCollector,
        stop_event: threading.Event,
        progress: ProgressCallback,
    ) -> AccountProfile:
        try:
            collector.merge(profile_from_storage_state(context.storage_state()))
        except PlaywrightError:
            pass

        if collector.profile.sec_uid:
            progress("正在补全账号资料...")
            # /user/self always issues the self-profile request; opening
            # /user/<sec_uid> can fall through to the "other user" endpoint,
            # which is not a marker, so the uid stayed empty and the wait below
            # burned its full timeout on every session check.
            profile_url = "{}/user/self".format(DOUYIN_ORIGIN)
            try:
                page.goto(profile_url, wait_until="domcontentloaded", timeout=15000)
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
        else:
            try:
                page.reload(wait_until="domcontentloaded", timeout=15000)
            except (PlaywrightError, PlaywrightTimeoutError):
                return collector.profile

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not stop_event.is_set():
            profile = collector.profile
            # A session check is a deliberate, user-initiated wait, so it is the
            # right place to also refresh uid: a legacy 11-digit uid is repaired
            # here once instead of stalling every private-message send.
            if (
                profile.nickname
                and profile.uid
                and profile.sec_uid
                and profile.account_type != "unknown"
            ):
                progress("账号信息读取完成。")
                return profile
            stop_event.wait(0.25)
        try:
            collector.merge(profile_from_storage_state(context.storage_state()))
        except PlaywrightError:
            pass
        return collector.profile

    @staticmethod
    def _safe_error(error: BaseException) -> str:
        message = str(error).splitlines()[0].strip()
        return message[:240] if message else error.__class__.__name__

