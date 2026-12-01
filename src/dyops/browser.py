from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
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

from . import fingerprint
from . import window_layout
from .config import AppConfig
from .proxy import parse as parse_proxy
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
from .profile_manager import ProfileManager, executable_version, user_agent_for
from .selector_keys import sel
from .frame_bus import attach as attach_frame


ProgressCallback = Callable[[str], None]

SESSION_COOKIE_NAMES = {
    "sessionid",
    "sessionid_ss",
    # sid_guard 是抖音登录态的兜底凭证：有的导出只带它、不带 sessionid。
    # 漏了它会把「其实能登」的 Cookie 判成未登录（对标挖客云的判定口径）。
    "sid_guard",
    "sid_tt",
}

# 「关键 Cookie」白名单，对标挖客云导出时的「关键项」视图：
# 这 6 项足以在新环境恢复登录，串长比全部项短一个数量级，
# 手工粘贴、跨工具导入时不容易被截断。
COOKIE_ESSENTIAL_NAMES = (
    "sessionid",
    "sessionid_ss",
    "sid_guard",
    "sid_tt",
    "uid_tt",
    "uid_tt_ss",
)

# 只保留「一定是在要求人机验证」的整句文案。
# 曾经这里有裸的「验证码」：登录页的「验证码登录」tab、帮助页的说明都会命中，
# 导致正常页面被判定成验证码页、任务被无谓打断（2026-10-29 实测踩到）。
VERIFICATION_TEXT_MARKERS = (
    "安全验证",
    "请完成验证",
    "请完成下列验证",
    "完成下列验证后继续",
    "拖动滑块",
    "拖动下方滑块",
    "拖动滑块完成拼图",
    "向右拖动滑块",
    "验证未通过",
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


def _playwright_cookies(cookies: Any) -> List[Dict[str, Any]]:
    """把 storage_state 里的 cookie 过滤成 add_cookies 能接受的字段。"""
    allowed = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")
    result: List[Dict[str, Any]] = []
    for cookie in cookies or []:
        if not isinstance(cookie, dict) or not cookie.get("name"):
            continue
        result.append({key: cookie[key] for key in allowed if key in cookie})
    return result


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
    if stop_reason == "need_verify":
        return "页面需要人工验证，本轮采集已暂停"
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


def profile_phone_sources_from_rsc(html: str, sec_uid: str = "") -> List[str]:
    """Extract known public profile text fields from a user-page RSC body.

    只在目标 ``sec_uid`` 附近的片段里取字段：RSC 里还带着推荐作品/评论的
    ``desc``/``title``，整页扫会把别人的号码当成目标用户的手机号。
    页面里找不到 sec_uid 时才退回整页（与旧行为一致）。
    """
    text = str(html or "")
    sources: List[str] = []
    segments: List[str] = []
    if sec_uid:
        for match in re.finditer(re.escape(sec_uid), text):
            start = max(0, match.start() - 1200)
            end = min(len(text), match.end() + 1200)
            segments.append(text[start:end])
    if not segments:
        segments = [text]
    # RSC payloads contain escaped JSON keys and values.  Only inspect the
    # profile fields used by the reference flow, then apply the same phone
    # matcher to those values.
    field_pattern = re.compile(
        r"(?:signature|profile_signature|bio|intro|"
        r"custom_verify|enterprise_verify_reason)"
        r"\\?['\"]?\s*:\s*\\?['\"]([^\\\"']{0,800})",
        re.IGNORECASE,
    )
    for segment in segments:
        for match in field_pattern.finditer(segment):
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
        # 接口明确返回「这条视频 0 条评论」时置位：这是本来就没评论，不是解析失败
        self.zero_comment_seen = False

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
            # 实测（2026-11-14）大量「解析失败」其实是接口明确回了
            # {"status_code":0,"comments":null,"total":0,"has_more":0}——
            # 这条视频本来就没有评论，不该报成解析失败。
            if isinstance(payload, dict):
                total = payload.get("total")
                if total == 0 or (payload.get("comments") is None and self.has_more is False):
                    self.zero_comment_seen = True


def _page_looks_skeleton(page: Any) -> bool:
    """页面还是空壳（写着「视频数据加载中」或正文极短）= 抖音没渲染完，不是没评论区。

    实测（2026-11-14）有些视频页 body 只有 113 字符、内容里明写「视频数据加载中」，
    评论接口一次都没发出。那种情况多等几轮往往就恢复了。
    """
    try:
        body = page.locator("body").inner_text(timeout=1500)
    except Exception:  # noqa: BLE001 - 读不到正文就当不是空壳，维持原判
        return False
    if "视频数据加载中" in body:
        return True
    return len(body.strip()) < 200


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
        # 接口明确 401/403：会话被服务端踢了（与「网络失败」不是一回事，
        # 必须报成 expired，否则账号会被当成有效继续派单）
        self.auth_rejected = False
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
        if status in (401, 403):
            self.auth_rejected = True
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


def _has_search_verification_completion_evidence(
    collector: SearchResponseCollector,
    challenge_seen: bool,
) -> bool:
    if challenge_seen:
        return True
    return bool(
        collector.search_response_seen
        and collector.http_statuses
        and 200 <= collector.http_statuses[-1] < 300
        and not collector.auth_rejected
        and not collector.rate_limit_detected
        and not collector.decode_failed
        and not collector.verification_confirmed
    )


class ProfileCollector:
    def __init__(self, expected_sec_uid: str = "") -> None:
        self.profile = AccountProfile()
        # 本次页面真的从接口抓到的身份。**不含**本地存档里的旧值：
        # 存档只能用来补全显示，不能当作「这一刻还登录着」的证据
        # （2026-10-30 实测：一个已失效会话的存档里照样有 sec_uid，
        #  用它判身份会让过期账号一直显示 valid，所有任务白跑）。
        self.observed = AccountProfile()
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
            self.observed = merge_profiles(self.observed, candidate)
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


COOKIE_ATTRIBUTE_NAMES = {
    "path",
    "domain",
    "expires",
    "max-age",
    "httponly",
    "secure",
    "samesite",
    "priority",
    "partitioned",
}


def parse_cookie_string(text: str) -> List[Dict[str, str]]:
    """把从浏览器复制出来的 Cookie 文本解析成 name/value 列表。

    兼容这几种实际拿到的写法：
    - `sessionid=xxx; sid_tt=yyy`（DevTools 里 Network → Cookie 头的值）
    - 每行一条
    - 整行带 `Cookie:` 前缀
    - 带 Path/Domain 等属性（这些会被丢掉）
    值里可能有 `=`（base64），所以只按第一个 `=` 切分。
    """
    pairs: List[Dict[str, str]] = []
    seen = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("cookie:"):
            line = line.split(":", 1)[1]
        for chunk in line.split(";"):
            chunk = chunk.strip()
            if not chunk or "=" not in chunk:
                continue
            name, _, value = chunk.partition("=")
            name = name.strip()
            value = value.strip().strip('"').strip("'")
            if not name or name.lower() in COOKIE_ATTRIBUTE_NAMES:
                continue
            if name in seen:
                continue
            seen.add(name)
            pairs.append({"name": name, "value": value})
    return pairs


def storage_state_from_cookie_string(text: str) -> Dict[str, Any]:
    """把 Cookie 文本转成 Playwright 的 storage_state。

    统一按 .douyin.com 下发，这样 www / v 子域都能带上。
    """
    cookies = [
        {
            "name": pair["name"],
            "value": pair["value"],
            "domain": ".douyin.com",
            "path": "/",
            "expires": -1,
            "httpOnly": False,
            "secure": True,
            "sameSite": "Lax",
        }
        for pair in parse_cookie_string(text)
    ]
    return {"cookies": cookies, "origins": []}


def cookie_string_from_storage_state(state: Optional[Dict[str, Any]]) -> str:
    """把 storage_state 里的 Cookie 拼回 `k=v; k2=v2`，供复制。"""
    parts: List[str] = []
    for cookie in (state or {}).get("cookies") or []:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        if not name:
            continue
        parts.append("{}={}".format(name, cookie.get("value") or ""))
    return "; ".join(parts)


def essential_cookie_string_from_storage_state(state: Optional[Dict[str, Any]]) -> str:
    """只拼关键 Cookie（sessionid / sid_guard 一类），对标挖客云的「关键项」视图。

    顺序固定按 COOKIE_ESSENTIAL_NAMES，方便人工核对；缺的项直接跳过。
    """
    values: Dict[str, str] = {}
    for cookie in (state or {}).get("cookies") or []:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        if name and name not in values:
            values[name] = str(cookie.get("value") or "")
    parts = [
        "{}={}".format(name, values[name])
        for name in COOKIE_ESSENTIAL_NAMES
        if values.get(name)
    ]
    return "; ".join(parts)


def describe_cookie_string(text: str) -> Dict[str, Any]:
    """给一份 Cookie 文本做体检，供导入前提示用。

    返回 {count, essential, missing, has_login}：
    - count：解析出的 Cookie 条数
    - essential：命中的关键项名字（按白名单顺序）
    - missing：白名单里缺的项
    - has_login：是否含能证明登录态的凭证
    """
    pairs = parse_cookie_string(text)
    names = [pair["name"] for pair in pairs]
    present = [name for name in COOKIE_ESSENTIAL_NAMES if name in names]
    missing = [name for name in COOKIE_ESSENTIAL_NAMES if name not in names]
    has_login = any(name in SESSION_COOKIE_NAMES for name in names)
    return {
        "count": len(pairs),
        "essential": present,
        "missing": missing,
        "has_login": has_login,
    }


def page_shows_logged_out(page: Page) -> bool:
    """页面上还挂着「登录」入口 = 当前确定未登录。

    2026-10-30 实测：匿名会话和「随便编一个 sessionid」的会话，抖音首页表现完全一样 ——
    右上角都是「登录」按钮、头像元素数量为 0。所以「登录」按钮是正向的未登录证据。

    只在**明确看到**登录按钮时返回 True；看不到一律返回 False。
    页面没渲染完就下"未登录"结论，会把有效会话误判成失效，那比如实放过更糟。
    """
    if page.is_closed():
        return False
    try:
        candidates = (
            page.get_by_role("button", name="登录", exact=True),
            page.locator(sel("cl.login_button")),
        )
    except Exception:
        # 探测本身失败（页面已关、导航中、渲染进程崩）不构成「未登录」证据
        return False
    for candidate in candidates:
        try:
            for index in range(min(candidate.count(), 3)):
                node = candidate.nth(index)
                if node.is_visible():
                    return True
        except Exception:
            continue
    return False


def page_looks_like_login_wall(page: Page) -> bool:
    """页面是不是抖音的「登录后即可搜索 / 查看更多」墙。

    不能只看「登录」按钮：采集用的是 600x600 的小窗，抖音会把右侧那一排按钮
    收起来 —— 实测同一次会话里，第 8 秒按钮还在，第 10 秒按钮数量变 0，
    正文只剩导航 + 登录墙文案。只认按钮就会把「未登录」漏成「未收到搜索数据」。
    """
    if page.is_closed():
        return False
    if page_shows_logged_out(page):
        return True
    try:
        text = "".join(page.locator("body").inner_text(timeout=1000).split())
    except (PlaywrightError, PlaywrightTimeoutError):
        return False
    if not text or len(text) > 800:
        return False
    return any(marker in text for marker in ("登录后即可", "扫码登录", "请先登录", "登录后查看"))


def page_needs_human(page: Page) -> bool:
    if page.is_closed():
        return False
    url = page.url.lower()
    if "captcha" in url or "verify" in url:
        return True
    try:
        title = page.title().lower()
        # 只认「验证码 / 安全验证」这类明确标题。
        # 早期这里写的是 "验证" 与 "verify"，普通页面的标题只要沾上这两个词
        # （帮助页、账号安全说明页）就会被当成验证码页。
        if any(marker in title for marker in ("验证码", "安全验证", "captcha", "verify center")):
            return True
        body_text = page.locator("body").inner_text(timeout=800)
    except (PlaywrightError, PlaywrightTimeoutError):
        return False
    return any(marker in body_text for marker in VERIFICATION_TEXT_MARKERS)


def activate_comment_section(page: Page) -> bool:
    candidates = (
        page.locator(sel("cl.comment_icon")),
        page.locator(sel("cl.comment_button")),
        page.locator(sel("cl.comment_aria_button")),
        page.locator(sel("cl.comment_button_label")),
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
        # 每账号屏幕环境档案（分辨率/DPR），_new_context 里按账号取用
        self.profile_manager = ProfileManager()
        # 代理解析回调：输入 account_id，返回代理地址（空串 = 不用代理）。
        # 由 UI 层注入（读库），browser 层不直接依赖数据库，保持可单测。
        self._proxy_provider = None

    def set_proxy_provider(self, provider) -> None:
        """注入「按账号取代理」的回调（callable(account_id) -> 地址字符串）。"""
        self._proxy_provider = provider

    def proxy_for(self, account_id: str = "") -> str:
        """取该账号最终生效的代理地址；没有配置时返回空串（行为与以前完全一致）。"""
        provider = self._proxy_provider
        if provider is None:
            return ""
        try:
            address = str(provider(str(account_id or "")) or "").strip()
        except Exception:  # noqa: BLE001 - 取代理失败不能影响开浏览器
            return ""
        # 老数据里可能残留非法地址：宁可报错也不静默直连。
        # 否则用户以为挂着代理，实际是裸奔，比直接失败更危险。
        config = parse_proxy(address) if address else None
        if address and config is None:
            raise RuntimeError(
                "代理地址无效：{}（请到系统设置 → 代理里重新填写）".format(address)
            )
        # Playwright/内核不支持 socks5 带账号密码（会直接抛
        # "Browser does not support socks5 proxy authentication"）。
        # 这里提前报人话，免得用户只看到内核的英文报错。
        if config and config.get("server", "").startswith("socks") and config.get("username"):
            raise RuntimeError(
                "socks5 代理不支持账号密码认证：{}。"
                "请改用 HTTP 代理，或在该服务商后台把本机 IP 加进白名单后填免密地址。".format(
                    address
                )
            )
        return address

    def set_mute_audio(self, enabled: bool) -> None:
        """运行抖音时是否静音浏览器（默认静音，避免刷视频时突然出声）。"""
        self.mute_browser_audio = bool(enabled)

    # 反自动化特征。
    #
    # 2026-10-29 实测结论（完整数据见 git 历史里的旧文档）：
    # 换用「Playwright 自带完整 Chromium + 新无头」之后，navigator.plugins（5）、
    # mimeTypes（2）、WebGL（ANGLE + 真实显卡）、permissions 全是真实值；
    # 再往上叠假的插件列表 / 「Intel Inc. + Intel Iris OpenGL Engine」这类经典伪装串，
    # 反而是最容易被识别的破绽。所以这里只保留 webdriver 一项兜底，
    # 其余一律交给真实浏览器。
    STEALTH_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', {get: () => false});
    """

    def browser_executable(self) -> Path:
        """当前使用的浏览器内核（完整 Chromium / 系统 Chrome / 系统 Edge）。"""
        executable = self.config.resolved_browser_executable()
        if not executable:
            raise FileNotFoundError(
                "未找到可用的浏览器内核。请安装 Chrome，或运行 "
                "`python -m playwright install chromium` 下载自带 Chromium。"
            )
        return executable

    # 兼容旧调用点与测试：历史上这个方法只找 Edge。
    def require_edge(self) -> Path:
        return self.browser_executable()

    def browser_version(self) -> str:
        """内核真实版本号（读 exe 版本资源，不启动浏览器）。"""
        return executable_version(self.browser_executable())

    def launch_options(self, executable, headless: bool, proxy: str = "", instance_tag: str = ""):
        """统一的启动参数。

        两个关键点（都是实测踩出来的）：
        1. **不要传 `channel="msedge"`**：channel 走系统 Edge，版本随用户升级而变，
           且 UA/UA-CH 品牌会和真实内核不一致。改用 `executable_path` 指向
           Playwright 自带的完整 Chromium，版本由依赖锁定。
        2. **无头必须靠 `--headless=new` 自己传**：Playwright 1.48（本项目锁定版本）
           对自带 Chromium 传的是 `--headless=old`，而 Chrome 143 已经删掉旧无头，
           直接启动会报 "Old Headless mode has been removed"。所以这里用
           `headless=False` + `--headless=new`，既走新无头、也没有窗口。

        proxy：非空时代理生效（支持 http/https/socks5，可带账号密码）；
        为空则完全不传 proxy 参数，行为与没有这个功能时一模一样。

        instance_tag：非空时给本次启动的浏览器打一个唯一命令行标记
        （`--dyops-instance=<tag>`）。实测该参数会出现在浏览器主进程命令行里，
        卡死时按这个标记结束进程，就不会连带杀掉同机其它 Playwright 浏览器。
        """
        args = self.launch_args()
        if headless:
            args.append("--headless=new")
        else:
            # 可见窗口（扫码登录 / 人工验证）必须一开始就落在屏幕内：
            # Chromium 会记住上次窗口位置，副屏拔掉或改分辨率后新窗口会出现在
            # 屏幕外，用户看不到也拖不回来（"窗口搬不回来"）。
            args.extend(window_layout.visible_window_args())
        tag = str(instance_tag or "").strip()
        if tag:
            args.append("--dyops-instance=" + tag)
        options = {
            "executable_path": str(executable),
            "headless": False,
            "args": args,
            # 启动看门狗：CDP 握手失败/端口被占时 launch 会一直挂起，
            # 界面永远停在「正在启动无头浏览器」。限时后抛异常，worker 能正常报错。
            "timeout": 45_000,
        }
        proxy_config = parse_proxy(proxy) if proxy else None
        if proxy_config:
            options["proxy"] = proxy_config
        return options

    def launch_args(self):
        """启动 Chromium 的通用参数（静音 + 反自动化 + 内存优化）。"""
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate,MediaRouter",
            "--disable-backgrounding-occluded-windows",
            # 内存优化：无头采集/私信用软件渲染即可，禁用 GPU 进程省 100~200MB/实例；
            # 限制 renderer 进程数，避免 Chromium 为多站点各开一个渲染进程吃内存。
            "--disable-gpu",
            "--renderer-process-limit=2",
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
                from . import auto_verify  # noqa: F401  触发 ddddocr/onnx 模型加载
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
            # 异常消息可能为空（Exception() / 某些 onnx 库抛的裸异常），
            # "".splitlines()[0] 会 IndexError，而这个 IndexError 是在 except 里抛的，
            # 会把原始错误顶掉、直接冲出 _try_auto_solve，破坏「自动验证失败就转人工」
            # 的承诺（上层看到的是一条 IndexError，验证流程也没进人工等待）。
            message = str(error).splitlines()
            detail = message[0][:200] if message else error.__class__.__name__
            progress(
                "自动验证异常（{}）：{}；已转为人工验证。".format(scene, detail)
            )
            return False

    def interactive_login(
        self,
        stop_event: threading.Event,
        progress: ProgressCallback,
        existing_state: Optional[Dict[str, Any]] = None,
    ) -> CapturedSession:
        edge_path = self.require_edge()
        progress("正在启动浏览器...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, False))
            try:
                context = self._new_context(browser, existing_state)
                profile_collector = ProfileCollector()
                context.on("response", profile_collector.observe)
                page = context.new_page()
                progress("浏览器已打开，请在窗口中完成登录。")
                page.goto(
                    self.config.home_url,
                    wait_until="domcontentloaded",
                    timeout=self.config.validation_timeout_seconds * 1000,
                )
                # 窗口可能被 Chromium 记忆的旧坐标丢到屏幕外/最小化：强制摆回主屏并置前
                window_layout.focus_verification_window(wait_seconds=1.5)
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
        account_id: Optional[str] = None,
    ) -> SessionCheckResult:
        edge_path = self.require_edge()
        progress("正在使用无头浏览器校验会话...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            try:
                # 传 account_id：校验时用的设备档案必须和真正跑任务时是同一套，
                # 否则同一个账号在「校验」和「发私信」里表现为两台不同的电脑。
                context = self._new_context(browser, storage_state, account_id=account_id)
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
                # 验证 UI 常常比首页晚 1~2 秒才挂出来；立刻判定会漏检，
                # 于是「其实被拦住」的会话被当成有效。
                try:
                    page.wait_for_timeout(1200)
                except PlaywrightError:
                    pass
                if page_needs_human(page):
                    if self._try_auto_solve(page, progress, "会话校验", stop_event):
                        # 自动验证返回 True 不代表页面真的过了：验证码页可能还停着。
                        # 再观察两轮，仍然像验证页就按 NEEDS_HUMAN 处理。
                        passed = False
                        for _ in range(2):
                            page.wait_for_timeout(1200)
                            if not page_needs_human(page):
                                passed = True
                                break
                        if passed:
                            progress("验证已通过，继续校验会话。")
                        else:
                            return SessionCheckResult(
                                status=SessionStatus.NEEDS_HUMAN,
                                message="检测到验证，请使用可见浏览器手动处理。",
                                current_url=page.url,
                            )
                    else:
                        return SessionCheckResult(
                            status=SessionStatus.NEEDS_HUMAN,
                            message="检测到验证，请使用可见浏览器手动处理。",
                            current_url=page.url,
                        )
                cookies = context.cookies()
                if has_authenticated_session(cookies):
                    profile = self._finish_profile_capture(
                        context, page, profile_collector, stop_event, progress
                    )
                    # 先看页面，再谈身份。顺序不能反：
                    # `profile` 里含着本地存档的旧 sec_uid，has_identity 因此恒为真；
                    # 一旦先看它，过期会话就会一路被判「有效」（实测「云旅国际机票」
                    # 就是这样假 valid，搜索页其实挂着「登录后即可搜索」的扫码框，
                    # 采集接口一个都没发出去）。
                    #
                    # 判据只用 `observed`（本次页面真的从接口读到的身份）。
                    observed = profile_collector.observed
                    if not observed.has_identity and not page_shows_logged_out(page) \
                            and not page_looks_like_login_wall(page):
                        # 页面刚 domcontentloaded，身份接口可能还没回来：给一次观察窗口，
                        # 避免「有效账号被误判失效」（档案齐全时尤其容易一秒定生死）。
                        try:
                            page.wait_for_timeout(1500)
                        except PlaywrightError:
                            pass
                        observed = profile_collector.observed
                    if observed.has_identity:
                        # 能读到自己的 uid/sec_uid，这是最硬的证据，直接判有效
                        return SessionCheckResult(
                            status=SessionStatus.VALID,
                            message="会话有效。",
                            storage_state=context.storage_state(),
                            current_url=page.url,
                            profile=profile,
                        )
                    if page_shows_logged_out(page) or page_looks_like_login_wall(page):
                        # Cookie 里有 sessionid 这个名字，但页面明摆着还是登录入口：
                        # 说明这份 Cookie 是失效的/伪造的（实测随便编一个 sessionid
                        # 也能过旧判定，于是被存成「有效账号」，之后全部任务都白跑）。
                        return SessionCheckResult(
                            status=SessionStatus.EXPIRED,
                            message="Cookie 已失效：页面仍是登录入口（如「登录后即可搜索」），请重新登录。",
                            current_url=page.url,
                        )
                    # 读不到资料、页面也没显示登录入口：可能是接口慢或页面没渲染完，
                    # 沿用 Cookie 判定，不当成失效（但要把话说清楚，别让运营以为读到过身份）。
                    return SessionCheckResult(
                        status=SessionStatus.VALID,
                        message="会话有效（本次未读到账号资料，如后续任务异常请重新登录）。",
                        storage_state=context.storage_state(),
                        current_url=page.url,
                        profile=profile,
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
                    message="浏览器会话校验失败：{}".format(self._safe_error(error)),
                )
            finally:
                if browser.is_connected():
                    browser.close()

    def import_cookie_session(
        self,
        cookie_text: str,
        stop_event: threading.Event,
        progress: ProgressCallback,
        expect: Optional[object] = None,
    ) -> CapturedSession:
        """用粘贴进来的 Cookie 建立会话：解析 → 注入 → 校验登录态 → 回填资料。

        校验直接复用 validate_session（无头打开抖音，看有没有 sessionid 一类的
        登录 Cookie、能否拿到自己的资料）。这样「导入的 Cookie 到底能不能用」
        在保存前就有结论，不会存进一条看似成功、实际已失效的账号。

        expect 传入已有账号时按「CK 重登」处理：必须确认这份 Cookie 属于同一个号，
        否则会把这个账号的会话换成别人的，后面所有发送都会用错身份。
        """
        state = storage_state_from_cookie_string(cookie_text)
        cookies = state.get("cookies") or []
        info = describe_cookie_string(cookie_text)
        if not cookies:
            raise ValueError(
                "没有解析到 Cookie。请粘贴形如 sessionid=xxx; sid_tt=yyy 的内容。"
            )
        if not info["has_login"]:
            # 先给结论再花时间开浏览器：这两个名字就是抖音的登录凭证，
            # 一个都没有时无头校验必然判未登录（挖客云的提示口径也是这两个）。
            progress(
                "这份 Cookie 里没有 sessionid / sid_guard 这类登录凭证，"
                "基本可以确定是未登录状态的 Cookie。"
            )
        progress(
            "已解析 {} 个 Cookie（关键项 {} 个：{}），正在校验登录态...".format(
                info["count"],
                len(info["essential"]),
                "、".join(info["essential"]) or "无",
            )
        )
        # 重登已有账号时，用该账号自己的设备档案去校验（新导入的账号还没 id，
        # 走默认档案；保存后立即用同一份档案跑任务，不会换机）。
        result = self.validate_session(
            state, stop_event, progress, account_id=getattr(expect, "id", None)
        )
        if result.status == SessionStatus.NEEDS_HUMAN:
            raise RuntimeError(
                "校验时被要求人机验证，无法确认 Cookie 是否有效；请稍后重试，或改用「登录账号」。"
            )
        if result.status != SessionStatus.VALID:
            raise RuntimeError("Cookie 不可用：{}".format(result.message))
        merged = result.storage_state or state
        profile = result.profile
        if expect is not None:
            expected_sec = str(getattr(expect, "sec_uid", "") or "")
            expected_uid = str(getattr(expect, "uid", "") or "")
            got_sec = str(getattr(profile, "sec_uid", "") or "")
            got_uid = str(getattr(profile, "uid", "") or "")
            same = (
                (expected_sec and got_sec and expected_sec == got_sec)
                or (expected_uid and got_uid and expected_uid == got_uid)
            )
            if (expected_sec or expected_uid) and (got_sec or got_uid) and not same:
                raise RuntimeError(
                    "这份 Cookie 属于另一个账号（{}），不能覆盖到「{}」。"
                    "请确认没有粘错，或改用「导入 Cookie」新建账号。".format(
                        getattr(profile, "nickname", "") or got_sec or got_uid,
                        getattr(expect, "display_name", "") or getattr(expect, "nickname", "") or "该账号",
                    )
                )
        if profile.has_identity:
            progress(
                "Cookie 有效，账号：{}".format(profile.nickname or profile.sec_uid or "已识别")
            )
        else:
            # 身份读不到时仍然允许保存（人是真登录了，拒绝反而逼用户反复粘贴），
            # 但必须说清后果：这类号无法按 sec_uid 去重，重复导入会多出几条记录。
            progress(
                "Cookie 有效，但这次没读到昵称/sec_uid。保存后会显示为「资料待完善」，"
                "重复导入同一份 Cookie 可能产生多条记录；建议保存后点「校验选中」补全资料。"
            )
        return CapturedSession(
            storage_state=merged,
            cookie_count=len(merged.get("cookies") or []),
            captured_url=result.current_url,
            profile=profile,
        )

    def collect_keyword_videos(
        self,
        storage_state: Dict[str, Any],
        keywords: Sequence[str],
        config: Dict[str, Any],
        stop_event: threading.Event,
        progress: ProgressCallback,
        on_batch: Callable[[str, Sequence[VideoRecord]], Tuple[int, int]],
        on_keyword_status: Optional[Callable[[str, str, str], None]] = None,
        account_id: Optional[str] = None,
        ticket_check: Optional[Callable[[], Optional[str]]] = None,
    ) -> VideoCollectionResult:
        edge_path = self.require_edge()
        max_count = max(0, _safe_int(config.get("max_count")))
        min_interval = max(0.0, float(config.get("min_interval") or 0))
        max_interval = max(0.0, float(config.get("max_interval") or 0))
        if bool(min_interval) != bool(max_interval) or max_interval < min_interval:
            raise ValueError("采集间隔必须同时填写，且最大值不能小于最小值")
        total_inserted = total_duplicate = 0
        headless = True
        progress("正在启动无头浏览器...")
        with sync_playwright() as playwright:
            context, first_time = self._new_persistent_context(
                playwright, edge_path, storage_state, account_id
            )
            try:
                def context_alive() -> bool:
                    try:
                        return bool(context.pages)
                    except Exception:  # noqa: BLE001 - context 关闭后访问 pages 会抛错
                        return False

                if first_time:
                    # 首次在本机使用该账号：先像真人一样在首页/推荐流停留一会儿，
                    # 再进搜索页。直接搜索是「新设备 + 立即搜索」，最容易被风控。
                    progress("首次在本机使用该账号，先预热浏览 20~40 秒...")
                    try:
                        warm_page = context.pages[0] if context.pages else context.new_page()
                        warm_page.goto(
                            self.config.home_url,
                            wait_until="domcontentloaded",
                            timeout=self.config.validation_timeout_seconds * 1000,
                        )
                        warm_page.wait_for_timeout(random.randint(20000, 40000))
                    except (PlaywrightError, PlaywrightTimeoutError):
                        pass
                    progress("预热完成，开始采集。")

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
                                message="无头模式检测到验证，请点击继续验证并在浏览器中完成。",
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
                            if not context_alive() or page.is_closed():
                                return VideoCollectionResult(
                                    status="needs_human",
                                    message="自动验证后浏览器窗口已关闭，采集记录已暂停。",
                                    collected_count=total_inserted,
                                    duplicate_count=total_duplicate,
                                    storage_state=None,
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
                        "检测到抖音验证，请在浏览器中手动完成；通过后将自动继续采集。"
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
                        if not context_alive() or page.is_closed():
                            return VideoCollectionResult(
                                status="needs_human",
                                message="验证窗口已关闭，采集记录已暂停。",
                                collected_count=total_inserted,
                                duplicate_count=total_duplicate,
                                storage_state=None,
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

                    # 第一轮没收到搜索响应就刷新一次：新登录账号首次打开搜索页
                    # 常停在加载态，不刷新永远等不到数据。
                    if not collector.search_response_seen and not search_page_needs_human(
                        page, collector
                    ):
                        progress("页面未显示数据，刷新后重试：{}".format(keyword))
                        try:
                            page.reload(
                                wait_until="domcontentloaded",
                                timeout=self.config.validation_timeout_seconds * 1000,
                            )
                            page.wait_for_timeout(3000)
                        except (PlaywrightError, PlaywrightTimeoutError):
                            pass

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
                        attach_frame("video", page)
                        ticket_error = ticket_check() if ticket_check else None
                        if ticket_error:
                            context.remove_listener("response", collector.observe)
                            if on_keyword_status:
                                on_keyword_status(keyword, "failed", ticket_error)
                            return VideoCollectionResult(
                                status="failed",
                                message=ticket_error,
                                collected_count=total_inserted,
                                duplicate_count=total_duplicate,
                                storage_state=context.storage_state(),
                            )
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
                            if max_count and keyword_inserted >= max_count:
                                stop_reason = "max_count"
                                break
                            # 不按「新增预算」预截断：重复项会占名额，把尾部
                            # 数据从队列里丢掉、本轮及以后都不再被消费。整包
                            # 交给 on_batch，插入后统一判断是否达到上限。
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
                        # has_more=False 只代表这一包：抖音搜索是流式分片，滚动后
                        # 还会发新请求。凭它直接结束就会只采到首屏那一条。
                        if grew:
                            no_growth_rounds = 0
                        else:
                            # 验证码/安全验证页会把搜索接口掐断，页面本来就不出数据。
                            # 若照常累加，6 轮后会被判成「连续 6 轮没有发现新视频」，
                            # 任务看起来是正常采完了，实际是被验证码挡住（实测踩到）。
                            if search_page_needs_human(page, collector):
                                stop_reason = "need_verify"
                                break
                            no_growth_rounds += 1
                        if no_growth_rounds >= 6:
                            stop_reason = "no_growth"
                            break
                        # 抖音搜索结果在内部滚动容器里分页加载：只滚 1600px、等 1 秒
                        # 经常只拿到首屏那一条。这里直接滚到底并多等一会儿。
                        try:
                            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        except (PlaywrightError, PlaywrightTimeoutError):
                            pass
                        # 先把鼠标移进结果区再滚轮：Playwright 的鼠标初始在 (0,0)，
                        # 那里是顶部导航条，wheel 不会落到内部滚动容器上，分页
                        # 根本不会触发（实测每轮空转、6 轮后判「没有新视频」）。
                        try:
                            size = page.evaluate("() => [window.innerWidth, window.innerHeight]")
                            page.mouse.move(float(size[0]) / 2, float(size[1]) / 2)
                        except (PlaywrightError, PlaywrightTimeoutError):
                            pass
                        page.mouse.wheel(0, 2400)
                        wait_seconds = (
                            random.uniform(min_interval, max_interval)
                            if min_interval and max_interval
                            else 2.5
                        )
                        if first_time:
                            # 首次在本机采这个账号：翻页放慢，别像机器一样连点。
                            wait_seconds *= 1.8
                        stop_event.wait(wait_seconds)
                        page.wait_for_timeout(600)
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
                    if stop_reason == "need_verify":
                        # 拦到验证页先给一次人工处理机会；过不了就如实报「需人工验证」，
                        # 不能落到「到达采集等待时限」这种含糊结论上。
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
                    if collector.auth_rejected and not has_collected_video_data(
                        keyword_inserted, keyword_duplicate
                    ):
                        # 接口明确 401/403：服务端已经把这个会话踢了。这条必须比
                        # 「HTTP 状态异常」更早判，否则 UI 只会显示一条网络口气的
                        # 失败，账号继续被当成有效派单（永远采 0 条）。
                        context.remove_listener("response", collector.observe)
                        message = "搜索接口返回 HTTP {}：会话已被服务端拒绝，请重新登录该账号后再采集。".format(
                            collector.http_statuses[-1] if collector.http_statuses else 401
                        )
                        progress("关键词结束：{}；原因：{}".format(keyword, message))
                        if on_keyword_status:
                            on_keyword_status(keyword, "expired", message)
                        return VideoCollectionResult(
                            status="expired",
                            message=message,
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )
                    if (not collector.search_response_seen or collector.auth_rejected) \
                            and page_looks_like_login_wall(page):
                        # 搜索页直接挂登录框 = 这个号的会话已经失效，根本没有发出搜索请求。
                        # 不能报「未收到搜索数据」那种含糊结论：那会让人以为是网络抖动，
                        # 实际是账号要重登（实测「云旅国际机票」就是这样，采集 0 条还一直显示有效）。
                        context.remove_listener("response", collector.observe)
                        message = "账号会话已失效：搜索页显示登录入口，未发出搜索请求。请重新登录该账号后再采集。"
                        progress("关键词结束：{}；原因：{}".format(keyword, message))
                        if on_keyword_status:
                            on_keyword_status(keyword, "expired", message)
                        return VideoCollectionResult(
                            status="expired",
                            message=message,
                            collected_count=total_inserted,
                            duplicate_count=total_duplicate,
                            storage_state=context.storage_state(),
                        )
                    if not collector.search_response_seen:
                        context.remove_listener("response", collector.observe)
                        message = "未收到搜索数据，请检查浏览器页面或稍后重试。"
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
                try:
                    context.close()
                except Exception:  # noqa: BLE001 - 关闭失败不影响已保存数据
                    pass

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
        account_id: Optional[str] = None,
        ticket_check: Optional[Callable[[], Optional[str]]] = None,
    ) -> CommentCollectionResult:
        edge_path = self.require_edge()
        limit = max(1, _safe_int(max_count))
        progress("正在启动无头浏览器并打开视频评论页...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            # 在 try 之前初始化：下面的 except 分支要用它把「取消前已经采到的数量」
            # 带回给调用方（循环体里还会再重置一次，这里只保证变量一定存在）。
            inserted = duplicate = 0
            try:
                # 用采集账号自己的设备档案：同一个号在「采集」和「私信」里必须是同一台电脑
                context = self._new_context(browser, storage_state, account_id=account_id)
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
                    video_url = "{}/video/{}".format(DOUYIN_ORIGIN, quote(aweme_id, safe=""))
                    progress("打开视频 {}：{}".format(aweme_id, video_url))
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
                except PlaywrightTimeoutError:
                    progress("视频页面加载超时：{}；最终地址：{}".format(video_url, page.url[:180]))
                    return CommentCollectionResult("failed", "视频评论页加载超时；视频链接：{}。".format(video_url))
                # 视频页挂着「登录」按钮 / 登录墙文案 = 会话已失效，评论接口不可能发出。
                # 不提前判断的话，主循环会空转 6 轮无增长 + 等满时限（最多 30 分钟），
                # 用户只看到「视频页面已加载」一条日志，体感就是「采集突然不动了」。
                if page_shows_logged_out(page) or page_looks_like_login_wall(page):
                    progress("视频页显示登录入口，判定会话失效，提前结束本次采集。")
                    return CommentCollectionResult(
                        "expired",
                        "账号会话已失效：视频页显示登录入口，评论接口未发出。"
                        "请重新登录该账号后再采集。",
                        storage_state=context.storage_state(),
                    )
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
                    _wait_interruptible(page, stop_event, 1200)
                else:
                    progress("页面未找到可点击的评论入口，继续检查是否已自动加载评论。视频链接：{}".format(video_url))
                    # 评论区是自动加载的页面，接口在入口都没找到时也早该发出去了；
                    # 再等一小会儿仍然没有，就说明这个页面没有评论区，
                    # 直接结束，不要把用户晾在「无限等待」里。
                    _wait_interruptible(page, stop_event, 1500)
                    # 但空壳页（正文只剩导航栏 / 写着「视频数据加载中」）是抖音还没渲染完，
                    # 不是「没有评论区」：重载后最多再等 3 轮，避免把慢加载判成失败。
                    # 实测 43 条 failed 报「没有评论入口」，抓页面 body 只有 113 字、
                    # 内容写着「视频数据加载中」，而当时只等了 1.5 秒就放弃了。
                    for skeleton_round in range(1, 4):
                        if collector.response_seen or not _page_looks_skeleton(page):
                            break
                        progress(
                            "视频页仍是空壳（视频数据加载中），重新加载后继续等待（第 {} 次）".format(
                                skeleton_round
                            )
                        )
                        try:
                            page.reload(wait_until="domcontentloaded", timeout=15000)
                        except (PlaywrightError, PlaywrightTimeoutError):
                            break
                        _wait_interruptible(page, stop_event, 2000)
                        if activate_comment_section(page):
                            _wait_interruptible(page, stop_event, 1200)
                    if not collector.response_seen:
                        progress("未找到评论入口且评论接口未发出，提前结束本次采集。")
                        if page_shows_logged_out(page) or page_looks_like_login_wall(page):
                            return CommentCollectionResult(
                                "expired",
                                "账号会话已失效：视频页显示登录入口，评论接口未发出。"
                                "请重新登录该账号后再采集。",
                                storage_state=context.storage_state(),
                            )
                        return CommentCollectionResult(
                            "failed",
                            "视频页没有评论入口，评论接口也没有发出：该视频可能不允许评论，"
                            "或页面未完整加载。请确认视频可正常访问后再试。",
                            storage_state=context.storage_state(),
                        )

                inserted = duplicate = no_growth = reply_clicks = 0
                skeleton_rounds = 0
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
                # 时限按目标条数估算：固定 120 秒会让大视频只采到几十条就报完成。
                # 每个评论约 0.5 秒，最少 120 秒、最多 30 分钟。
                comment_timeout = max(120, min(1800, int(limit * 0.5)))
                deadline = time.monotonic() + comment_timeout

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
                    attach_frame("comment", page)
                    ticket_error = ticket_check() if ticket_check else None
                    if ticket_error:
                        context.remove_listener("response", collector.observe)
                        return CommentCollectionResult(
                            "canceled", ticket_error, inserted, duplicate,
                            context.storage_state(),
                        )
                    if stop_event.is_set():
                        return canceled_result()
                    before = inserted
                    while collector.batches and inserted < limit:
                        batch = collector.batches.pop(0)
                        # 不预截断：重复项会占名额，把尾部评论（可能带 sec_uid、
                        # 需要补手机号）永久丢掉。整包交给 on_batch，超过上限
                        # 由外层 while 条件收口。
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
                    # 评论接口一次都没捕获到 + 连续 3 轮无增长：页面根本没有评论区
                    # （会话失效 / 视频不可访问 / 被重定向到无评论区页面）。
                    # 这种情况不必等满 6 轮再叠加时限，尽早结束，别让用户看着像卡死。
                    if not collector.response_seen and no_growth >= 3:
                        # 空壳页（页面写着「视频数据加载中」或正文极短）说明抖音还没
                        # 渲染出来，不是"没有评论区"；再给最多 3 轮机会，别把慢加载判成失败。
                        if skeleton_rounds < 3 and _page_looks_skeleton(page):
                            skeleton_rounds += 1
                            progress(
                                "视频页仍是空壳（视频数据加载中），继续等待第 {} 次".format(skeleton_rounds)
                            )
                            _wait_interruptible(page, stop_event, 1500)
                            continue
                        break
                    if no_growth >= 6:
                        break
                    try:
                        comment_region = page.locator(sel("cl.comment_region")).first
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
                if not collector.response_seen and page_looks_like_login_wall(page):
                    # 视频页挂着登录框 = 会话已失效，评论接口根本没发出去。
                    # 报「未触发评论列表请求」会让人去查页面结构，实际只需重登。
                    return CommentCollectionResult(
                        "expired",
                        "账号会话已失效：视频页显示登录入口，评论接口未发出。请重新登录该账号后再采集。",
                        inserted, duplicate, context.storage_state(),
                    )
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
                    if any(status in (401, 403) for status in failed_statuses):
                        # 会话被服务端拒绝：报 expired 而不是 failed，否则账号会一直被
                        # 当成有效继续派单（采集层最容易被误读成「网络抖动」的一种）。
                        return CommentCollectionResult(
                            "expired",
                            "评论接口返回 HTTP {}：会话已被服务端拒绝，请重新登录该账号后再采集。".format(
                                status_text
                            ),
                            inserted, duplicate, context.storage_state(),
                        )
                    return CommentCollectionResult(
                        "failed", "评论接口请求失败，HTTP 状态：{}。".format(status_text),
                        inserted, duplicate, context.storage_state(),
                    )
                if not collector.received_count:
                    if collector.zero_comment_seen:
                        # 接口回了 total=0：视频本身没有评论，按成功结束（0 条），
                        # 不再进失败队列让人误以为代码有 bug。
                        progress("视频 {}：接口返回 0 条评论，该视频暂无评论，按完成处理。".format(aweme_id))
                        return CommentCollectionResult(
                            "success",
                            "该视频暂无评论（评论接口返回 0 条）。",
                            inserted, duplicate, context.storage_state(),
                        )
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
                # 成功路径只留一行结果（由调用方统一打「视频 xxx：新增 a，重复 b」），
                # 这里不再重复「读取结束」和「接口诊断」，避免每条视频刷七八行。
                # 超时退出时 inserted 通常没到 limit：文案要写清楚是被时限截断，
                # 不能只报「完成」让人以为评论就这么多。
                timed_out = time.monotonic() >= deadline and inserted < limit
                if fetch_user_detail:
                    progress(
                        "简介补全汇总：处理 {} 个不同用户（本地缓存命中 {}，资料页读取成功 {}），回填 {} 条评论记录。".format(
                            len(queued_sec_uids), profile_cache_hits,
                            profile_fetch_success, profile_updated
                        )
                    )
                if timed_out:
                    # 被采集时长上限截断时不能记 success：success 会落成队列 completed，
                    # 而 completed 不在 list_pending_comment_video_ids 里，剩余评论再也
                    # 采不回来（界面上只会闪过一行「达到采集时长上限」）。paused 在待采
                    # 列表里，下一轮会接着采。
                    return CommentCollectionResult(
                        "paused",
                        "评论采集未完成：新增 {} 条，重复 {} 条（达到采集时长上限 {} 秒，"
                        "目标 {} 条，可继续采集）。".format(
                            inserted, duplicate, int(comment_timeout), limit
                        ),
                        inserted, duplicate, context.storage_state(),
                    )
                return CommentCollectionResult(
                    "success",
                    "评论采集完成：新增 {} 条，重复 {} 条，识别二级回复 {} 条。{}{}".format(
                        inserted,
                        duplicate,
                        collector.reply_count,
                        "已展开入口 {} 次。".format(reply_clicks)
                        if include_replies else "二级回复采集未启用。",
                        "",
                    ),
                    inserted,
                    duplicate,
                    context.storage_state(),
                )
            except BrowserTaskCancelled:
                # 取消几乎都发生在 _wait_interruptible / fetch_profile_batch 里，
                # 它们直接 raise 会绕过循环顶部的 canceled_result()：已采到的
                # inserted/duplicate 被丢掉，汇总变成「新增 0 条」，跟库里实际
                # 写进去的行数对不上（数据没丢，但计数是假的）。
                return CommentCollectionResult(
                    "canceled", "评论采集已停止，已保存的数据不会丢失。",
                    inserted, duplicate, None,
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
        account_id: Optional[str] = None,
        on_profile: Optional[Callable[[str, str, str, str], None]] = None,
    ) -> PhoneCollectionResult:
        """Resolve phones for existing comment users without recollecting comments.

        ``on_profile(sec_uid, nickname, signature, unique_id)`` 是顺带产出：
        这里本来就要为每个用户请求一次公开资料接口，响应里的简介（signature）
        不额外花一次请求，直接回填给调用方即可——以前把它丢掉了，于是全量
        模式采完简介列全空。
        """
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

        progress("正在启动无头浏览器，按已有用户 ID 读取手机号...")
        processed = matched = updated = 0
        failures = 0
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, True))
            try:
                # 带上 account_id：否则会走 profile_manager 的 "default" 设备档案，
                # 同一账号在「评论采集」和「手机号补采」里变成两台不同的机器
                # （视口/DPR/UA-CH 全不同），这种指纹前后矛盾很容易触发验证码。
                context = self._new_context(browser, storage_state, account_id=account_id)

                def read_profile(sec_uid: str) -> Tuple[str, int, bool, bool]:
                    api_status = 0
                    sources: List[str] = []
                    details: Dict[str, str] = {}
                    any_ok = False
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
                                any_ok = True
                                payload = response.json()
                                sources.extend(
                                    profile_phone_sources_from_payload(payload, sec_uid)
                                )
                                # 同一份响应里顺带取简介：不额外发请求
                                candidate = user_details_from_payload(payload, sec_uid)
                                if len(candidate.get("contact_text", "")) > len(
                                    details.get("contact_text", "")
                                ):
                                    details = candidate
                                if _extract_phone(*sources):
                                    break
                        except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError):
                            continue

                    # 只在真的读到简介时回调：没写简介的用户 user_details_from_payload
                    # 可能因认证标题返回非空，但那个 signature 是空串，回填没有意义。
                    if details.get("signature") and on_profile:
                        on_profile(
                            sec_uid,
                            details.get("nickname", ""),
                            details.get("signature", ""),
                            details.get("unique_id", ""),
                        )

                    phone = _extract_phone(*sources)
                    if phone:
                        return phone, api_status, False, True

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
                            any_ok = True
                            sources.extend(
                                profile_phone_sources_from_rsc(page_response.text(), sec_uid)
                            )
                    except (PlaywrightError, PlaywrightTimeoutError, ValueError, TypeError):
                        pass
                    return _extract_phone(*sources), api_status, True, any_ok

                for index, sec_uid in enumerate(unique_ids, start=1):
                    if stop_event.is_set():
                        return PhoneCollectionResult(
                            "canceled",
                            "手机号采集已停止，已写入的数据不会丢失。",
                            processed, matched, updated, context.storage_state(),
                        )
                    progress("正在读取第 {}/{} 个用户：{}".format(index, len(unique_ids), sec_uid))
                    phone, api_status, used_fallback, any_ok = read_profile(sec_uid)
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
                    elif not any_ok and not phone:
                        # 三个资料接口 + 用户页兜底全部异常/失败：这是网络或会话
                        # 问题，不能记成「资料里没有手机号」，否则这些用户永远
                        # 不会进入 pending/failed 重试队列。
                        failures += 1
                        if on_result:
                            on_result(sec_uid, "failed", "资料接口全部请求失败")
                        progress("用户 {}：资料接口全部请求失败，未识别到手机号。".format(sec_uid))
                    else:
                        # 只要有任意一个接口成功（any_ok），就说明「资料读到了」，
                        # 没手机号是对方没写 —— 记 empty（终态）。
                        # 原来这里还多判一个 `api_status >= 400`：而 api_status 是
                        # 循环里**最后一个**接口的状态（通常是 imdesktop.douyin.com
                        # 的客户端接口，桌面 UA 打它经常 404），于是「资料读到了、
                        # 只是没手机号」被记成 failed，永远留在重试队列里反复请求。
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
        account_id: Optional[str] = None,
    ) -> SessionCheckResult:
        edge_path = self.require_edge()
        progress("正在打开可见浏览器...")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**self.launch_options(edge_path, False))
            try:
                context = self._new_context(browser, storage_state, account_id=account_id)
                collector = SearchResponseCollector()
                context.on("response", collector.observe)
                page = context.new_page()
                page.goto(
                    keyword_search_url(keyword),
                    wait_until="domcontentloaded",
                    timeout=self.config.validation_timeout_seconds * 1000,
                )
                initial_load_deadline = time.monotonic() + 8
                while time.monotonic() < initial_load_deadline:
                    if stop_event.is_set():
                        raise BrowserTaskCancelled("验证已取消")
                    if (
                        collector.search_response_seen
                        or page_needs_human(page)
                        or page_shows_logged_out(page)
                    ):
                        break
                    page.wait_for_timeout(250)
                if not (
                    collector.search_response_seen
                    or page_needs_human(page)
                    or page_shows_logged_out(page)
                ):
                    try:
                        page.reload(
                            wait_until="domcontentloaded",
                            timeout=self.config.validation_timeout_seconds * 1000,
                        )
                    except PlaywrightTimeoutError:
                        pass
                window_layout.focus_verification_window(wait_seconds=1.5)
                progress("请在浏览器中完成人工验证，完成后程序会自动重新检测。")
                deadline = time.monotonic() + self.config.login_timeout_seconds
                healthy_rounds = 0
                challenge_seen = False
                while time.monotonic() < deadline:
                    if stop_event.is_set():
                        raise BrowserTaskCancelled("验证已取消")
                    if not browser.is_connected() or page.is_closed():
                        raise BrowserTaskCancelled("浏览器窗口已关闭，验证未完成")
                    try:
                        body_text = page.locator("body").inner_text(timeout=1000).strip()
                    except (PlaywrightError, PlaywrightTimeoutError):
                        body_text = ""
                    challenge_active = page_needs_human(page)
                    if challenge_active:
                        challenge_seen = True
                    # 见过验证码时，稳定消失即可继续；未见到时需有成功搜索响应作正向证据。
                    healthy = (
                        _has_search_verification_completion_evidence(
                            collector, challenge_seen
                        )
                        and len(body_text) > 20
                        and not collector.verification_confirmed
                        and not challenge_active
                        and "verify" not in page.url.lower()
                        and not page_shows_logged_out(page)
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

    def headless_safe_user_agent(self, browser=None, executable=None) -> str:
        """按真实内核版本派生 UA，去掉无头自带的 `HeadlessChrome` 字样。

        实测（2026-10-29）：
        - 新无头（完整 Chrome 143）的 navigator.userAgent 仍然是
          `HeadlessChrome/143.0.0.0`，所以 UA 必须显式覆盖；
        - 但真实 Chrome/Edge 的 UA 经过 UA Reduction，只有主版本
          （`Chrome/143.0.0.0`），把 `143.0.7499.4` 整段写进去反而不像真浏览器。

        因此版本号从 exe 的版本资源里读，再按 UA Reduction 规则截成 `主版本.0.0.0`。
        """
        path = executable
        if path is None:
            config = getattr(self, "config", None)
            path = config.resolved_browser_executable() if config is not None else None
        if path is None:
            path = getattr(browser, "_dyops_executable", None)
        text = user_agent_for(path)
        if text:
            return text
        # 兜底：拿不到 exe 版本时用浏览器自报版本，同样截成主版本
        version = getattr(browser, "version", "") or "130.0.0.0"
        major = str(version).split(".")[0]
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36".format(major=major)
        )

    def _new_context(
        self,
        browser: Browser,
        storage_state: Optional[Dict[str, Any]],
        viewport: Optional[Dict[str, int]] = None,
        account_id: Optional[str] = None,
    ) -> BrowserContext:
        # 每账号一套完整设备档案（屏幕/DPR/CPU/内存/语言）+ UA-CH 品牌对齐。
        # 只动环境元数据，不碰 canvas/WebGL/audio（原因见 fingerprint 模块说明）。
        device = self.profile_manager.device(account_id or "default", self.browser_version())
        options: Dict[str, Any] = {
            "viewport": viewport or {
                "width": int(device["viewport"][0]),
                "height": int(device["viewport"][1]),
            },
            "screen": {
                "width": int(device["screen"][0]),
                "height": int(device["screen"][1]),
            },
            "device_scale_factor": device.get("device_scale_factor", 1),
            "locale": "zh-CN",
            "timezone_id": str(device.get("timezone") or "Asia/Shanghai"),
            "color_scheme": "light",
            "has_touch": False,
            "is_mobile": False,
            # 关键：无头下 UA 里带 "HeadlessChrome"，这是最致命的暴露点。
            # 用「真实内核版本 + UA Reduction」拼 UA，既不自相矛盾也不暴露无头。
            "user_agent": self.headless_safe_user_agent(browser),
            # Sec-CH-UA 必须与 UA / JS 三处同一个品牌版本，否则「UA 说 Chrome、
            # 请求头说 Chromium」就是一眼假（本项目之前就是这个状态）。
            "extra_http_headers": fingerprint.extra_headers(device),
        }
        if storage_state:
            options["storage_state"] = storage_state
        # 代理：账号级优先，其次全局；没有配置就不传（行为和以前完全一致）。
        # 放在 context 而不是 launch：一个浏览器实例会被多个账号共用，
        # launch 级代理会让所有账号走同一个 IP。
        proxy_address = self.proxy_for(account_id or "")
        proxy_config = parse_proxy(proxy_address) if proxy_address else None
        if proxy_config:
            options["proxy"] = proxy_config
        context = browser.new_context(**options)
        self._apply_stealth(context, device)
        return context

    def cleanup_orphan_browsers(self) -> int:
        """杀掉上次异常退出（崩溃/强杀）残留的浏览器进程，返回清理数量。

        只认「命令行里带本程序 profiles 目录」的 chrome，不会误杀用户自己的浏览器。
        """
        import subprocess

        profiles = Path(self.config.database_path).parent / "profiles"
        marker = str(profiles)
        if not marker:
            return 0
        script = (
            "$p = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
            "Where-Object { $_.CommandLine -like '*" + marker + "*' }; "
            "$p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
            "($p | Measure-Object).Count"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            text = (result.stdout or b"").decode("utf-8", "ignore").strip()
            return int(text or 0)
        except Exception:  # noqa: BLE001 - 清理失败不能阻塞启动
            return 0

    def _persistent_profile_dir(self, account_id: Optional[str]) -> Path:
        """每个账号一个固定 profile 目录：cookie、缓存、localStorage 都留在里面。"""
        base = Path(self.config.database_path).parent / "profiles"
        return base / str(account_id or "default")

    def _new_persistent_context(
        self,
        playwright,
        executable: Path,
        storage_state: Optional[Dict[str, Any]],
        account_id: Optional[str],
        proxy: str = "",
        extra_args: Optional[Sequence[str]] = None,
    ):
        """按账号持久化浏览器 profile，返回 ``(context, 是否首次使用)``。

        为什么不用 ``browser.new_context``：每次新建 context 等于「一台新设备」，
        抖音会把老账号也当成新设备，首次搜索必触发验证码。持久化 profile 让同一
        账号第二次起复用 cookie / 缓存 / localStorage，设备指纹保持一致。

        指纹本身由 :meth:`profile_manager.device` 按账号固定，这里只负责把
        profile 目录、Cookie 和 stealth 脚本接起来。
        """
        device = self.profile_manager.device(account_id or "default", self.browser_version())
        profile_dir = self._persistent_profile_dir(account_id)
        first_time = not profile_dir.exists() or not any(profile_dir.iterdir())
        profile_dir.mkdir(parents=True, exist_ok=True)
        options = self.launch_options(executable, True, proxy)
        options.update({
            "user_data_dir": str(profile_dir),
            "viewport": {
                "width": int(device["viewport"][0]),
                "height": int(device["viewport"][1]),
            },
            "screen": {
                "width": int(device["screen"][0]),
                "height": int(device["screen"][1]),
            },
            "device_scale_factor": device.get("device_scale_factor", 1),
            "locale": "zh-CN",
            "timezone_id": str(device.get("timezone") or "Asia/Shanghai"),
            "color_scheme": "light",
            "has_touch": False,
            "is_mobile": False,
            "user_agent": self.headless_safe_user_agent(None, executable),
            "extra_http_headers": fingerprint.extra_headers(device),
        })
        proxy_address = self.proxy_for(account_id or "")
        proxy_config = parse_proxy(proxy_address) if proxy_address else None
        if proxy_config:
            options["proxy"] = proxy_config
        if extra_args:
            options["args"] = list(options.get("args") or []) + list(extra_args)
        context = playwright.chromium.launch_persistent_context(**options)
        if storage_state and storage_state.get("cookies"):
            # 首次建立 profile、或 profile 里的登录态已经失效时，用数据库里的
            # Cookie 兜底。profile 里有有效登录态就不覆盖（覆盖会冲掉抖音新发
            # 的通行证）；CK 重登后数据库里的新会话也靠这条同步进来。
            try:
                logged_in = has_authenticated_session(context.cookies())
            except Exception:  # noqa: BLE001 - 读不到 cookie 就当未登录处理
                logged_in = False
            if first_time or not logged_in:
                try:
                    context.add_cookies(_playwright_cookies(storage_state["cookies"]))
                except Exception as error:  # noqa: BLE001
                    if first_time:
                        # 首次就种失败：删掉刚建的 profile，让下次还能按「首次」
                        # 重试；否则目录已建、first_time 变假，账号会静默未登录。
                        try:
                            context.close()
                        except Exception:
                            pass
                        shutil.rmtree(profile_dir, ignore_errors=True)
                        raise RuntimeError("浏览器 Cookie 写入失败：{}".format(error)) from error
        self._apply_stealth(context, device)
        return context, first_time

    @classmethod
    def _apply_stealth(cls, context: BrowserContext, device: Optional[Dict[str, Any]] = None) -> None:
        """注入反自动化脚本。

        顺序很重要：先是项目原有的 webdriver 兜底，再按设备档案注入硬件/品牌
        一致性脚本；后者整段 try/catch，任何一步失败都不影响页面。
        """
        scripts = [(cls.STEALTH_SCRIPT or "").strip()]
        if device:
            scripts.append(fingerprint.init_script(device))
        for script in scripts:
            if not script:
                continue
            try:
                context.add_init_script(script)
            except Exception:
                pass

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
        login_wall_reported = False
        while time.monotonic() < deadline:
            if stop_event.is_set():
                raise BrowserTaskCancelled("登录已取消")
            if not browser.is_connected() or page.is_closed():
                raise BrowserTaskCancelled("浏览器窗口已关闭，登录未完成")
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
                    progress("检测到验证，请在当前浏览器窗口中手动完成。")
            elif page_shows_logged_out(page) or page_looks_like_login_wall(page):
                # 账号已失效：页面挂着「登录」入口/扫码框。此时绝不能凭残留 Cookie
                # （sessionid 名字还在、值已失效）判成功——那会把失效账号洗成「有效」，
                # 下次校验又变失效，来回横跳。必须明确引导登录，等用户真登录进来。
                if not login_wall_reported:
                    login_wall_reported = True
                    progress("当前账号未登录：请在打开的浏览器窗口中扫码或输入账号密码登录。登录成功后程序会自动继续。")
            else:
                cookies = context.cookies()
                if has_authenticated_session(cookies) and not page_shows_logged_out(page):
                    # 页面已经不再是登录墙（说明登录成功或本就是有效会话），
                    # 且读到了本次会话的身份，才算真正登录完成。
                    observed = profile_collector.observed
                    if observed.has_identity:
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
                    # 页面不像登录墙、Cookie 也在，但身份接口还没回来：继续等，
                    # 不要因为「有 Cookie 名字」就提前判成功。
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
        rounds = 0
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
            rounds += 1
            # 页面已经挂着登录框、而且本次连一个自己的 uid 都没抓到：再等也不会等到。
            # 提前收工（原来要白等 10 秒），由上层据此判「会话已失效」。
            if rounds % 4 == 0 and not collector.observed.uid and page_shows_logged_out(page):
                progress("页面仍是未登录状态，停止补全资料。")
                break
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

