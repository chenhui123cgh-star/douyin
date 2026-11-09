from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

# Reconstructed from the reference's local text-only processing module.
# Keep random selection order aligned with Array.from / Math.random in JS.

ZERO_WIDTH = {"zwsp": "\u200b", "zwnj": "\u200c", "zwj": "\u200d", "bom": "\ufeff"}
GAP_COUNTS = {"normal": (1, 1), "strong": (2, 4), "ultra": (5, 10)}
CHINESE_RATES = {"light": .55, "normal": .35, "strong": .15}
SYNONYMS = tuple(sorted({
    "微信号": ("V信号", "威信号", "薇信号"), "微信": ("V信", "威信", "薇信"),
    "手机号码": ("手机号码", "联系电话"), "手机号": ("手机号", "联系电话"),
    "电话号码": ("电话号码", "联系方式"), "联系方式": ("联系方式", "勾搭方式", "唠一下的方式"),
    "联系我": ("联系我", "找我", "私聊我"), "加我": ("加一下我", "找我", "加个我"),
    "扫码": ("扫一下码", "扫码"), "客服": ("客服", "小助手"),
}.items(), key=lambda item: len(item[0]), reverse=True))
CHAR_VARIANTS = {"微": ("薇", "微"), "信": ("訊", "信", "伩"), "号": ("號", "号"),
    "码": ("碼", "码"), "手": ("手",), "机": ("機", "机"), "电": ("電", "电"),
    "话": ("話", "话"), "联": ("聯", "联"), "系": ("係", "系"), "加": ("加",),
    "式": ("式",), "客": ("客",), "服": ("服",), "扫": ("掃", "扫"), "私": ("私",),
    "聊": ("聊",), "你": ("你", "妳"), "的": ("的", "滴"), "是": ("是",), "好": ("好",),
    "啊": ("啊", "呀"), "我": ("我",), "找": ("找",)}
CYRILLIC = {"a":"а", "e":"е", "o":"о", "p":"р", "c":"с", "x":"х", "y":"у",
            "A":"А", "E":"Е", "O":"О", "P":"Р", "C":"С", "X":"Х", "Y":"У"}
FULLWIDTH = {str(i): chr(0xff10 + i) for i in range(10)}
FULLWIDTH.update({chr(65+i): chr(0xff21+i) for i in range(26)})
FULLWIDTH.update({chr(97+i): chr(0xff41+i) for i in range(26)})

@dataclass(frozen=True)
class SensitiveSettings:
    """Options shared by sequential and per-character random transformations."""

    synonym: bool = True
    chinese: bool = True
    homoglyph: bool = True
    gap: bool = True
    chinese_intensity: str = "normal"
    homoglyph_type: str = "cyrillic"
    gap_type: str = "mixed"
    gap_intensity: str = "strong"

def strip_zero_width(value: str) -> str:
    return re.sub(r"[\u200b-\u200d\ufeff\u2060\u00ad]", "", str(value or ""))

def _pick(values, rng):
    return values[int(rng.random() * len(values))]

def synonym_replace(text: str, rng: Optional[random.Random] = None) -> str:
    rng = rng or random
    source = str(text or "")
    if not source:
        return source
    # 一次扫描替换：按长度降序拼 alternation，避免「手机号码」先换成
    # 「联系电话码」之后又被更短的「手机号」二次命中，产出错别字。
    ordered = sorted(SYNONYMS, key=lambda pair: -len(pair[0]))
    mapping = {word: _pick(choices, rng) for word, choices in ordered}
    pattern = re.compile("|".join(re.escape(word) for word, _ in ordered))
    return pattern.sub(lambda match: mapping.get(match.group(0), match.group(0)), source)

def chinese_variants(text: str, intensity: str = "normal", rng: Optional[random.Random] = None) -> str:
    rng = rng or random
    rate = CHINESE_RATES.get(intensity, CHINESE_RATES["normal"])
    return "".join(
        _pick(CHAR_VARIANTS[ch], rng)
        if ch in CHAR_VARIANTS and rng.random() >= rate else ch
        for ch in str(text or "")
    )

def homoglyph_variants(text: str, variant_type: str = "cyrillic") -> str:
    out = []
    for ch in str(text or ""):
        if ch in FULLWIDTH and ch.isdigit():
            out.append(FULLWIDTH[ch])
        elif variant_type != "fullwidth" and ch in CYRILLIC:
            out.append(CYRILLIC[ch])
        else:
            out.append(FULLWIDTH.get(ch, ch))
    return "".join(out)

def _join_gaps(chars: List[str], gap_type: str, intensity: str, rng) -> str:
    if not chars:
        return ""
    lo, hi = GAP_COUNTS.get(intensity, GAP_COUNTS["normal"])

    def gap() -> str:
        count = lo + int(rng.random() * (hi - lo + 1))
        return "".join(
            ZERO_WIDTH[_pick(tuple(ZERO_WIDTH), rng)]
            if gap_type in ("mixed", "zero_mixed")
            else ZERO_WIDTH.get(gap_type, ZERO_WIDTH["zwsp"])
            for _ in range(count)
        )

    result = (gap() if intensity == "ultra" else "") + chars[0]
    for ch in chars[1:]:
        result += gap() + ch
    if intensity == "ultra":
        result += gap()
    return result

def add_zero_width(text: str, gap_type: str = "mixed", intensity: str = "normal", rng: Optional[random.Random] = None) -> str:
    chars = list(str(text or ""))
    if len(chars) <= 1:
        return str(text or "")
    return _join_gaps(chars, gap_type, intensity, rng or random)

def apply_settings(text: str, settings: SensitiveSettings, rng: Optional[random.Random] = None) -> str:
    rng = rng or random
    value = str(text or "")
    if settings.synonym:
        value = synonym_replace(value, rng)
    if settings.chinese:
        value = chinese_variants(value, settings.chinese_intensity, rng)
    if settings.homoglyph:
        value = homoglyph_variants(value, settings.homoglyph_type)
    if settings.gap:
        value = add_zero_width(value, settings.gap_type, settings.gap_intensity, rng)
    return value

def combo_variant(text: str, settings: SensitiveSettings, rng: Optional[random.Random] = None) -> str:
    rng = rng or random
    value = synonym_replace(text, rng) if settings.synonym else str(text or "")
    choices = []
    if settings.chinese:
        choices.append(lambda ch: chinese_variants(ch, settings.chinese_intensity, rng))
    if settings.homoglyph:
        choices.append(lambda ch: homoglyph_variants(ch, settings.homoglyph_type))
    choices.append(lambda ch: ch)
    chars = [_pick(choices, rng)(ch) for ch in value]
    return _join_gaps(chars, settings.gap_type, settings.gap_intensity, rng) if settings.gap else "".join(chars)

PRESETS = {
    "low": (SensitiveSettings(chinese=False, gap=False, homoglyph_type="fullwidth", chinese_intensity="light", gap_intensity="normal"), False, 1),
    "mid": (SensitiveSettings(gap_intensity="normal"), False, 3),
    "high": (SensitiveSettings(), True, 5),
    "ultra": (SensitiveSettings(chinese_intensity="strong", gap_intensity="ultra"), True, 6),
}

def process_text(text: str, settings: SensitiveSettings, combo: bool = False, batch: int = 1, rng: Optional[random.Random] = None) -> List[Tuple[str, str]]:
    """Return (title, raw text) pairs; batch generation applies only in combo mode."""
    text = strip_zero_width(text)
    if not text.strip():
        return []
    enabled = [("词语替换", settings.synonym), ("汉字变体", settings.chinese), ("同形异码", settings.homoglyph), ("字间零宽空白", settings.gap)]
    active = [name for name, enabled_flag in enabled if enabled_flag]
    if not active:
        return []
    if combo:
        return [("组合变体 {}".format(i + 1), combo_variant(text, settings, rng)) for i in range(max(1, min(10, int(batch or 1))))]
    if len(active) == 1:
        return [(active[0], apply_settings(text, settings, rng))]
    return [("综合变体", apply_settings(text, settings, rng))]
