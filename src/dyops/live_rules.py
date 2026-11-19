"""直播间获客规则（对应挖客云「获客设置」）。

规则结构固定为：

    kwA / kwB / excludeKw / blacklist : 竖线分隔，组内 OR；kwA 与 kwB 之间是 AND
    minLen        : 弹幕最少字数，0 = 不限制
    types         : 监听的消息类型开关（chat/enter/gift/follow/honor/like）
    requireProfile: 只保留有主页链接（secUid）的用户，只影响推送私信

过滤顺序与挖客云一致：
    黑名单 → 排除词 → 弹幕长度 → 消息类型 → 关键词 A & B → 主页链接
"""
from __future__ import annotations

from typing import Dict, List

TYPE_LABELS = {
    "chat": "弹幕",
    "enter": "进入",
    "gift": "礼物",
    "follow": "关注",
    "honor": "荣耀等级",
    "like": "点赞",
}

ALL_TYPES = ("chat", "enter", "gift", "follow", "honor", "like")

# 挖客云默认：关注默认关，其余默认开（它们的旧版本还做过一次迁移，把 gift/like 强制打开）
DEFAULT_TYPES = {
    "chat": True,
    "enter": True,
    "gift": True,
    "follow": False,
    "honor": True,
    "like": True,
}


def default_rules() -> Dict[str, object]:
    return {
        "kwA": "",
        "kwB": "",
        "excludeKw": "",
        "blacklist": "",
        "minLen": 0,
        "types": dict(DEFAULT_TYPES),
        "requireProfile": False,
    }


def normalize(raw: object) -> Dict[str, object]:
    """把库里的 JSON / 界面读出来的字典补成完整规则；坏值一律退回默认。"""
    base = default_rules()
    if not isinstance(raw, dict):
        return base
    for key in ("kwA", "kwB", "excludeKw", "blacklist"):
        base[key] = str(raw.get(key) or "")
    try:
        base["minLen"] = max(0, int(raw.get("minLen") or 0))
    except (TypeError, ValueError):
        base["minLen"] = 0
    raw_types = raw.get("types")
    if isinstance(raw_types, dict):
        for kind in ALL_TYPES:
            if kind in raw_types:
                base["types"][kind] = bool(raw_types.get(kind))
    base["requireProfile"] = bool(raw.get("requireProfile"))
    return base


def parse_pipe(text: object) -> List[str]:
    """竖线分隔的规则串 → 去空白的列表（中文竖线也认）。"""
    raw = str(text or "").replace("｜", "|")
    return [item.strip() for item in raw.split("|") if item.strip()]


def match(event: Dict[str, str], rules: Dict[str, object]) -> bool:
    """一条弹幕是否命中规则。"""
    if not rules:
        return False
    rules = normalize(rules)
    kind = str(event.get("type") or "chat")
    types = rules["types"]
    if not any(types.values()):
        return False
    if not types.get(kind, False):
        return False

    content = str(event.get("content") or "")
    nickname = str(event.get("nickname") or "")
    if not nickname or nickname in ("未知", "未知用户"):
        return False
    # 非弹幕（进场/礼物/点赞/关注/荣耀）只受类型开关约束，不再跑关键词
    if kind != "chat":
        return True

    if int(rules["minLen"] or 0) > 0 and len(content) < int(rules["minLen"]):
        return False
    for word in parse_pipe(rules["blacklist"]):
        if word in nickname:
            return False
    for word in parse_pipe(rules["excludeKw"]):
        if word in content:
            return False
    group_a = parse_pipe(rules["kwA"])
    if group_a and not any(word in content for word in group_a):
        return False
    group_b = parse_pipe(rules["kwB"])
    if group_b and not any(word in content for word in group_b):
        return False
    return True


def keep_for_push(event: Dict[str, str], rules: Dict[str, object]) -> bool:
    """推送私信前的最后一道：勾了「仅保留有主页链接」就要求 secUid。"""
    rules = normalize(rules)
    if not rules["requireProfile"]:
        return True
    return bool(str(event.get("secUid") or "").strip())


def describe(rules: Dict[str, object]) -> str:
    """给界面/日志用的一句话摘要。"""
    rules = normalize(rules)
    parts: List[str] = []
    if parse_pipe(rules["kwA"]):
        parts.append("关键词A：" + "|".join(parse_pipe(rules["kwA"])))
    if parse_pipe(rules["kwB"]):
        parts.append("关键词B：" + "|".join(parse_pipe(rules["kwB"])))
    if parse_pipe(rules["excludeKw"]):
        parts.append("排除：" + "|".join(parse_pipe(rules["excludeKw"])))
    if parse_pipe(rules["blacklist"]):
        parts.append("黑名单：" + "|".join(parse_pipe(rules["blacklist"])))
    if int(rules["minLen"] or 0) > 0:
        parts.append("最少 {} 字".format(int(rules["minLen"])))
    enabled = [TYPE_LABELS[kind] for kind in ALL_TYPES if rules["types"].get(kind)]
    parts.append("类型：" + ("/".join(enabled) if enabled else "全部关闭"))
    if rules["requireProfile"]:
        parts.append("仅保留有主页链接")
    return "；".join(parts) if parts else "未配置（全收）"


