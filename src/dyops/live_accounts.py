"""直播间截流的小号分配：规则词表 + AI 判定昵称营销属性。

顺序：
1. 只取「启用 + 会话有效」的账号；
2. 昵称命中营销词表 → 直接排除；
3. 勾了 AI 检测就把剩下的昵称批量交给模型，被判营销的排除（结果有本地缓存，同一个昵称只问一次）；
4. AI 不可用时按规则结果继续，日志写明原因 —— 采集不能因为 AI 挂了就停。

代理不在这里选：账号自己带 proxy 字段，采集/监控时由 EdgeBrowserService.proxy_for(account_id)
取，IP 永远跟着账号走。
"""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import ai_keywords
from .models import AccountRecord, SessionStatus

SETTING_WORDS = "live/marketing_words"
SETTING_AI = "live/ai_check"
SETTING_CACHE = "live/nick_verdict"
SETTING_AUTO_PUSH = "live/auto_push"
SETTING_AUTO_START = "live/auto_start_dm"
SETTING_MAX_PARALLEL = "live/max_parallel"
SETTING_ROOM_MINUTES = "live/room_minutes"
SETTING_AI_INTENT = "live/ai_intent"
SETTING_AUTO_ENRICH = "live/auto_enrich"
SETTING_PROFILE_API = "live/profile_api"

DEFAULT_MARKETING_WORDS: Tuple[str, ...] = (
    "优惠", "代购", "团购", "秒杀", "招生", "加盟", "客服", "官方", "旗舰",
    "批发", "回收", "维修", "培训", "旅游", "机票", "销售", "招商", "专卖",
    "厂家", "总代理", "商城", "店铺", "有限公司", "工作室", "客服中心",
    "加V", "加v", "vx", "VX", "薇信", "威信", "私信我", "领取",
)

_ROOM_RE = re.compile(r"live\.douyin\.com/(\d{6,})")
_NUMBER_RE = re.compile(r"(?<!\d)(\d{9,})(?!\d)")


def account_nickname(account: AccountRecord) -> str:
    """昵称优先；没有就退回备注/账号 ID 前 8 位（用于日志与 AI）。"""
    return str(account.nickname or account.display_name or account.id[:8]).strip()


def setting_bool(database, key: str, default: bool = False) -> bool:  # noqa: ANN001
    try:
        return str(database.get_setting(key, "1" if default else "0")) == "1"
    except Exception:  # noqa: BLE001 - 设置读不出来就用默认值
        return default


def marketing_words(database) -> List[str]:  # noqa: ANN001 - 与其它模块一致用鸭子类型
    """营销词表：优先读设置（逗号分隔），没有就用默认表。"""
    try:
        raw = str(database.get_setting(SETTING_WORDS, "") or "")
    except Exception:  # noqa: BLE001
        raw = ""
    words = [item.strip() for item in raw.replace("，", ",").split(",") if item.strip()]
    return words or list(DEFAULT_MARKETING_WORDS)



def rule_reject_reason(nickname: str, words: Sequence[str]) -> str:
    """命中营销词返回原因，否则返回空串。"""
    name = str(nickname or "")
    for word in words:
        if word and word in name:
            return "命中营销词「{}」".format(word)
    return ""


def _load_cache(database) -> Dict[str, int]:  # noqa: ANN001
    try:
        raw = str(database.get_setting(SETTING_CACHE, "") or "")
        data = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _save_cache(database, cache: Dict[str, int]) -> None:  # noqa: ANN001
    # 只留最近 500 条，防止设置项无限膨胀
    items = list(cache.items())[-500:]
    try:
        database.set_setting(SETTING_CACHE, json.dumps(dict(items), ensure_ascii=False))
    except Exception:  # noqa: BLE001 - 写不进去只影响下次重判
        pass


def pick_accounts(
    database,  # noqa: ANN001
    accounts: Sequence[AccountRecord],
    want: int = 1,
    use_ai: bool = True,
    log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[AccountRecord], List[Tuple[str, str]]]:
    """自动挑小号：返回 (选中的账号, [(被排除昵称, 原因)])。"""
    say = log or (lambda _message: None)
    words = marketing_words(database)
    usable = [
        account for account in accounts
        if account.enabled and str(account.session_status) == SessionStatus.VALID.value
    ]
    say("候选账号 {} 个（启用且会话有效）".format(len(usable)))
    if not usable:
        say("没有可用账号：请先在账号管理登录并确保会话有效")
        return [], []

    excluded: List[Tuple[str, str]] = []
    passed: List[AccountRecord] = []
    for account in usable:
        name = account_nickname(account)
        reason = rule_reject_reason(name, words)
        if reason:
            excluded.append((name, reason))
            say("排除「{}」：{}".format(name, reason))
            continue
        passed.append(account)
    say("规则筛选后可用 {} 个".format(len(passed)))

    if use_ai and passed:
        cache = _load_cache(database)
        pending = [account_nickname(account) for account in passed if account_nickname(account) not in cache]
        if pending:
            try:
                config = ai_keywords.load_config(database)
                verdict = ai_keywords.classify_marketing_nicknames(pending, config)
                for name in pending:
                    cache[name] = 1 if name in verdict else 0
                _save_cache(database, cache)
                say("AI 判定完成：本次问询 {} 个昵称，命中营销 {} 个".format(len(pending), len(verdict)))
            except Exception as error:  # noqa: BLE001 - AI 挂了也要能干活
                say("AI 不可用（{}），已按规则筛选".format(str(error).splitlines()[0][:60]))
        kept: List[AccountRecord] = []
        for account in passed:
            name = account_nickname(account)
            if cache.get(name) == 1:
                excluded.append((name, "AI 判定为营销号"))
                say("排除「{}」：AI 判定为营销号".format(name))
            else:
                kept.append(account)
        passed = kept
        say("AI 筛选后可用 {} 个".format(len(passed)))

    chosen = passed[:max(1, int(want))]
    for account in chosen:
        say("使用小号「{}」".format(account_nickname(account)))
    if not chosen:
        say("没有通过筛选的账号：请检查昵称或营销词表")
    return chosen, excluded


def resolve_short_link(text: str, timeout: float = 8.0) -> str:
    """把 v.douyin.com/xxx 短链跟到落地页，返回直播间房间号（失败返回空串）。"""
    match = re.search(r"https?://v\.douyin\.com/[A-Za-z0-9]+/?", str(text or ""))
    if not match:
        return ""
    request = urllib.request.Request(
        match.group(0),
        headers={
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
            )
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final_url = response.geturl()
    except Exception:  # noqa: BLE001 - 短链解析失败就当作没有
        return ""
    for pattern in (r"live\.douyin\.com/(\d{6,})", r"reflow/(\d{6,})", r"room_id[^\d]{0,8}(\d{6,})"):
        found = re.search(pattern, final_url)
        if found:
            return found.group(1)
    return ""


def parse_room_ids(text: str) -> List[str]:
    """从「批量链接」文本里抠直播间号：live.douyin.com/123、纯数字、分享文案、短链。"""
    raw = str(text or "")
    found: List[str] = []
    for match in _ROOM_RE.finditer(raw):
        found.append(match.group(1))
    for match in _NUMBER_RE.finditer(raw):
        found.append(match.group(1))
    for line in raw.splitlines():
        if "v.douyin.com" in line:
            resolved = resolve_short_link(line.strip())
            if resolved:
                found.append(resolved)
    seen = set()
    ordered: List[str] = []
    for room in found:
        if room not in seen:
            seen.add(room)
            ordered.append(room)
    return ordered
