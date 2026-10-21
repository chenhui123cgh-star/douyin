from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import random
import re
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlencode, urlsplit

from playwright.sync_api import Browser, BrowserContext, Error as PlaywrightError
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .config import AppConfig
from .models import (
    AccountProfile,
    CapturedSession,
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

PROFILE_RESPONSE_MARKERS = (
    "/user/profile/self/",
    "/im/user/info/",
    "/passport/web/account/info/",
    "/passport/account/info/",
)

DOUYIN_ORIGIN = "https://www.douyin.com"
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


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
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


def profile_from_payload(payload: Any) -> AccountProfile:
    best = AccountProfile()
    best_score = -1

    def visit(value: Any, depth: int = 0) -> None:
        nonlocal best, best_score
        if depth > 8:
            return
        if isinstance(value, dict):
            nickname = _clean_text(value.get("nickname") or value.get("name"))
            uid = _clean_text(value.get("uid") or value.get("user_id"))
            sec_uid = _clean_text(value.get("sec_uid") or value.get("sec_user_id"))
            uid, sec_uid = _normalize_identity(uid, sec_uid)
            score = (3 if uid else 0) + (3 if sec_uid else 0) + (1 if nickname else 0)
            if score > best_score and (uid or sec_uid):
                best = AccountProfile(
                    nickname=nickname,
                    uid=uid,
                    sec_uid=sec_uid,
                    account_type=_account_type_from_payload(value),
                )
                best_score = score
            for child in value.values():
                visit(child, depth + 1)
        elif isinstance(value, list):
            for child in value[:50]:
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
    def __init__(self) -> None:
        self.profile = AccountProfile()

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
        candidate = profile_from_payload(payload)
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
        body_text = page.locator("body").inner_text(timeout=800)
    except (PlaywrightError, PlaywrightTimeoutError):
        return False
    return any(marker in body_text for marker in VERIFICATION_TEXT_MARKERS)


class EdgeBrowserService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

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
            browser = playwright.chromium.launch(
                executable_path=str(edge_path),
                headless=False,
            )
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
            browser = playwright.chromium.launch(
                executable_path=str(edge_path),
                headless=True,
            )
            try:
                context = self._new_context(browser, storage_state)
                profile_collector = ProfileCollector()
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
            browser = playwright.chromium.launch(
                executable_path=str(edge_path),
                headless=headless,
            )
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
            browser = playwright.chromium.launch(
                executable_path=str(edge_path),
                headless=False,
            )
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
    def _new_context(
        browser: Browser,
        storage_state: Optional[Dict[str, Any]],
        viewport: Optional[Dict[str, int]] = None,
    ) -> BrowserContext:
        options: Dict[str, Any] = {
            "viewport": viewport or {"width": 1280, "height": 800},
            "locale": "zh-CN",
        }
        if storage_state:
            options["storage_state"] = storage_state
        return browser.new_context(**options)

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
        while time.monotonic() < deadline:
            if stop_event.is_set():
                raise BrowserTaskCancelled("登录已取消")
            if not browser.is_connected() or page.is_closed():
                raise BrowserTaskCancelled("Edge 窗口已关闭，登录未完成")
            needs_human = page_needs_human(page)
            if needs_human:
                if not verification_reported:
                    verification_reported = True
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
            profile_url = "{}/user/{}".format(DOUYIN_ORIGIN, collector.profile.sec_uid)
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

