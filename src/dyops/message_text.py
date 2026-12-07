"""Application integration for the reference text transformer.

Keep the recovered primitive unchanged for oracle comparison, while protecting
template tokens and message line boundaries.
"""
from __future__ import annotations

import re
from .sensitive_words import process_text, strip_zero_width


def expand_template(line, target, sender_wechat=""):
    values = {
        "昵称": target.get("nickname"),
        "UID": target.get("uid"),
        "抖音号": target.get("unique_id"),
        "微信号": sender_wechat,
    }

    def replace(match):
        name = match.group(1).strip()
        if name not in values:
            raise ValueError("不支持的占位符：{" + name + "}")
        if not str(values[name] or "").strip():
            raise ValueError("目标 {} 缺少模板变量 {}".format(target.get("nickname") or target.get("dedup_key"), name))
        return str(values[name])

    return re.sub(r"\{([^{}]*)\}", replace, line)


def process_template_text(text, settings, combo=False, batch=1, rng=None):
    if not strip_zero_width(text).strip():
        return []
    count = max(1, min(10, int(batch or 1))) if combo else 1
    outputs = [[] for _ in range(count)]
    title = ""
    # 统一换行符：CRLF 模板逐行处理后会留下 \r，发送校验会直接拒掉。
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    for line in normalized.split("\n"):
        if not strip_zero_width(line).strip():
            for output in outputs:
                output.append("")
            continue
        tokens = {}
        codepoint = 0xE000

        def protect(match):
            nonlocal codepoint
            while chr(codepoint) in text:
                codepoint += 1
            key = chr(codepoint)
            codepoint += 1
            tokens[key] = match.group(0)
            return key

        protected = re.sub(r"\{[^{}\r\n]*\}", protect, strip_zero_width(line))
        rows = process_text(protected, settings, combo, batch, rng)
        if not rows:
            return []
        for output, (title, value) in zip(outputs, rows):
            for key, token in tokens.items():
                value = value.replace(key, token)
            output.append(value)
    return [
        ("组合变体 {}".format(index + 1) if combo else title, "\n".join(lines))
        for index, lines in enumerate(outputs)
    ]
