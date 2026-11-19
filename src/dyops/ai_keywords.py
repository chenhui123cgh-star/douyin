"""DeepSeek 关键词推荐：配置读写 + 模型列表 + 调用 + 结果解析。

兼容性说明：
- 官方地址是 https://api.deepseek.com，第三方中转常常只挂 /v1 前缀，
  所以请求会先试 `{base}/v1/...`，纯 404 再回退 `{base}/...`；
- API Key 不落明文：用 Windows DPAPI 加密后写到 data/ai_key.bin；
- 地址/模型/提示词存 app_settings。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from .config import DATA_DIR
from .security import CredentialStore

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
KEY_FILE_NAME = "ai_key.bin"

SETTING_BASE_URL = "ai.base_url"
SETTING_MODEL = "ai.model"
SETTING_PROMPT = "ai.prompt"

DEFAULT_PROMPT = (
    "你是一名抖音获客关键词分析师。根据用户给出的行业和客户画像，列出这些客户会在抖音上"
    "主动搜索的关键词。\n"
    "要求：\n"
    "1. 只输出 JSON 数组，每项是一个关键词字符串，不要解释、不要编号、不要代码块；\n"
    "2. 关键词 2-12 个字，贴近真实搜索习惯，覆盖「地区+身份」和「需求/场景」两类；\n"
    "3. 不要重复，不要包含标点、引号或 emoji；\n"
    "4. 输出 20 个左右。"
)


class AIError(RuntimeError):
    """配置缺失或调用失败，消息直接给用户看。"""


def _key_path(path: Optional[Path] = None) -> Path:
    return Path(path) if path else DATA_DIR / KEY_FILE_NAME


def load_api_key(path: Optional[Path] = None) -> str:
    """读取加密保存的 API Key；没有或解不开返回空串。"""
    target = _key_path(path)
    if not target.is_file():
        return ""
    try:
        raw = CredentialStore().unprotect(target.read_bytes())
        return raw.decode("utf-8", "ignore").strip()
    except Exception:  # noqa: BLE001 - 换用户/换机器解不开属于正常情况
        return ""


def save_api_key(api_key: str, path: Optional[Path] = None) -> None:
    """保存 API Key；空串表示删除。"""
    target = _key_path(path)
    value = (api_key or "").strip()
    if not value:
        if target.exists():
            target.unlink()
        return
    try:
        blob = CredentialStore().protect(value.encode("utf-8"))
    except Exception as error:  # noqa: BLE001
        raise AIError("无法加密保存 API Key：{}".format(error)) from error
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)


def load_config(database: Any, key_path: Optional[Path] = None) -> Dict[str, str]:
    """读取设置页保存的配置；缺省值兜底。"""
    def _get(name: str, default: str) -> str:
        try:
            return str(database.get_setting(name, default) or default)
        except Exception:  # noqa: BLE001
            return default

    return {
        "base_url": _get(SETTING_BASE_URL, DEFAULT_BASE_URL).rstrip("/"),
        "model": _get(SETTING_MODEL, DEFAULT_MODEL),
        "prompt": _get(SETTING_PROMPT, DEFAULT_PROMPT),
        "api_key": load_api_key(key_path),
    }


def save_config(
    database: Any,
    base_url: str,
    model: str,
    prompt: str,
    api_key: Optional[str] = None,
    key_path: Optional[Path] = None,
) -> None:
    """保存配置。api_key 为 None 时不改 Key，空串表示清除。"""
    database.set_setting(SETTING_BASE_URL, (base_url or DEFAULT_BASE_URL).strip())
    database.set_setting(SETTING_MODEL, (model or DEFAULT_MODEL).strip())
    database.set_setting(SETTING_PROMPT, prompt or DEFAULT_PROMPT)
    if api_key is not None:
        save_api_key(api_key, key_path)


def _api_bases(base_url: str) -> List[str]:
    """返回候选 API 根路径：第三方中转常常只认 /v1 前缀。"""
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if not base:
        base = DEFAULT_BASE_URL
    if base.endswith("/v1"):
        return [base]
    return [base + "/v1", base]


def _is_json(response: requests.Response) -> bool:
    try:
        response.json()
        return True
    except ValueError:
        return False


def _headers(api_key: str) -> Dict[str, str]:
    return {
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json",
    }


def _post_chat(config: Dict[str, str], body: Dict[str, Any], timeout: float) -> requests.Response:
    """按候选根路径调用 chat/completions；纯 404 时换下一个前缀。"""
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        raise AIError("还没有配置 DeepSeek API Key，请先到系统设置里填写")
    last_error = ""
    for base in _api_bases(config.get("base_url") or DEFAULT_BASE_URL):
        try:
            response = requests.post(
                base + "/chat/completions",
                headers=_headers(api_key),
                json=body,
                timeout=timeout,
            )
        except requests.RequestException as error:
            last_error = "连接 DeepSeek 失败：{}".format(error)
            continue
        # 纯 404/HTML 说明这个前缀不对，换下一个；JSON 的 404 是业务错误（比如模型不存在）
        if response.status_code == 404 and not _is_json(response):
            last_error = "接口路径不存在：{}/chat/completions".format(base)
            continue
        return response
    raise AIError(last_error or "连接 DeepSeek 失败")


def list_models(config: Dict[str, str], timeout: float = 20.0) -> List[str]:
    """读取该 Key 可用的模型列表（第三方中转的模型名各不相同，先拉再选）。"""
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        raise AIError("还没有配置 DeepSeek API Key，请先填写")
    last_error = "获取模型列表失败"
    for base in _api_bases(config.get("base_url") or DEFAULT_BASE_URL):
        try:
            response = requests.get(
                base + "/models", headers=_headers(api_key), timeout=timeout
            )
        except requests.RequestException as error:
            last_error = "连接 DeepSeek 失败：{}".format(error)
            continue
        if response.status_code == 401:
            raise AIError("API Key 无效或未授权")
        # 404 一律换下一个前缀（有的中转对 /v1/models 也返回 JSON 错误体）
        if response.status_code == 404:
            last_error = "接口路径不存在：{}/models".format(base)
            continue
        if response.status_code >= 400:
            last_error = "获取模型列表失败：HTTP {} {}".format(
                response.status_code, (response.text or "").strip()[:120]
            )
            continue
        try:
            payload = response.json()
        except ValueError:
            last_error = "模型列表返回格式异常"
            continue
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            items = payload.get("models") if isinstance(payload, dict) else None
        model_ids: List[str] = []
        for item in items or []:
            if isinstance(item, dict):
                model_id = str(item.get("id") or item.get("name") or "").strip()
            else:
                model_id = str(item or "").strip()
            if model_id:
                model_ids.append(model_id)
        if model_ids:
            return sorted(dict.fromkeys(model_ids))
        last_error = "该 Key 没有返回可用模型"
    raise AIError(last_error)


def parse_keywords(text: str) -> List[str]:
    """把模型返回的文本拆成关键词列表，兼容 JSON 数组/换行/逗号/顿号/编号。"""
    raw = (text or "").strip()
    if not raw:
        return []

    items: List[str] = []
    start = raw.find("[")
    end = raw.rfind("]")
    if 0 <= start < end:
        try:
            data = json.loads(raw[start : end + 1])
            if isinstance(data, list):
                items = [
                    item.strip() for item in data
                    if isinstance(item, str) and item.strip()
                ]
        except (TypeError, ValueError):
            items = []

    if not items:
        cleaned = re.sub(r"```[a-zA-Z]*|```", "", raw)
        for line in re.split(r"[\r\n]+", cleaned):
            line = line.strip().strip("-•*· ").strip()
            line = re.sub(r"^\d+[.、)．\s]+", "", line)
            if not line:
                continue
            for part in re.split(r"[,，、;；|/]+", line):
                part = part.strip().strip("\"'“”‘’").strip()
                if part:
                    items.append(part)

    seen = set()
    result: List[str] = []
    for item in items:
        item = re.sub(r"\s+", " ", str(item)).strip().strip("\"'“”‘’")
        if not (2 <= len(item) <= 30):
            continue
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
        if len(result) >= 50:
            break
    return result


def _raise_for_http(response: requests.Response) -> None:
    if response.status_code == 401:
        raise AIError("API Key 无效或未授权，请检查设置里的 Key")
    if response.status_code == 402:
        raise AIError("账户余额不足")
    if response.status_code == 429:
        raise AIError("请求过于频繁，请稍后再试")
    if response.status_code >= 400:
        snippet = (response.text or "").strip()[:160]
        if "model_not_found" in snippet or "model" in snippet.lower():
            raise AIError(
                "模型不可用：{}；请点「获取模型」从列表里选一个".format(snippet)
            )
        raise AIError("返回 HTTP {}：{}".format(response.status_code, snippet))


def recommend_keywords(
    industry: str,
    config: Dict[str, str],
    timeout: float = 30.0,
    count: int = 20,
) -> List[str]:
    """调用 DeepSeek 推荐关键词；失败抛 AIError（消息可直接展示）。"""
    industry = (industry or "").strip()
    if not industry:
        raise AIError("请先填写所属行业或客户画像")
    model = str(config.get("model") or DEFAULT_MODEL)
    prompt = str(config.get("prompt") or DEFAULT_PROMPT)
    user_message = "所属行业/客户画像：{}\n请给出 {} 个关键词。".format(industry, count)

    response = _post_chat(
        config,
        {
            "model": model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0.7,
            "max_tokens": 900,
            "stream": False,
        },
        timeout,
    )
    _raise_for_http(response)

    try:
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise AIError("DeepSeek 返回格式异常") from error

    keywords = parse_keywords(str(content))
    if not keywords:
        raise AIError("DeepSeek 没有返回可用关键词，请换个行业描述再试")
    return keywords


def test_connection(config: Dict[str, str], timeout: float = 20.0) -> str:
    """用一次最短请求验证 Key/地址/模型是否可用，返回模型名。"""
    model = str(config.get("model") or DEFAULT_MODEL)
    response = _post_chat(
        config,
        {
            "model": model,
            "messages": [{"role": "user", "content": "回复 ok"}],
            "max_tokens": 8,
            "stream": False,
        },
        timeout,
    )
    _raise_for_http(response)
    return model

NICK_MARKETING_PROMPT = (
    "你是抖音账号风控分析员。判断下面每个昵称是否属于营销/广告/引流性质的小号"
    "（昵称里带优惠、招商、代理、厂家、批发、回收、维修、培训、客服、加V、VX、电话、"
    "门店、团购、专卖、旗舰、有限公司、工作室等商业暗示，或明显是店铺/企业/引流号）。"
    "普通个人昵称（网名、英文、数字、表情、地区、爱好）一律不算营销。"
    "只输出 JSON 数组，元素必须是营销昵称的原文，不要解释、不要代码块；没有营销号就输出 []。"
)


def classify_marketing_nicknames(
    nicknames: List[str],
    config: Dict[str, str],
    timeout: float = 30.0,
) -> List[str]:
    """把昵称批量交给模型判断营销属性，返回被判为营销的昵称（原文）。

    失败一律抛 AIError，调用方据此回退到本地规则：AI 挂了不能停采集。
    """
    names: List[str] = []
    for item in nicknames or []:
        value = str(item or "").strip()
        if value and value not in names:
            names.append(value)
    if not names:
        return []

    model = str(config.get("model") or DEFAULT_MODEL)
    response = _post_chat(
        config,
        {
            "model": model,
            "messages": [
                {"role": "system", "content": NICK_MARKETING_PROMPT},
                {"role": "user", "content": json.dumps(names, ensure_ascii=False)},
            ],
            "temperature": 0,
            "max_tokens": 600,
            "stream": False,
        },
        timeout,
    )
    _raise_for_http(response)

    try:
        payload = response.json()
        content = str(payload["choices"][0]["message"]["content"])
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise AIError("DeepSeek 返回格式异常") from error

    return _marketing_from_text(content, names)


_FENCE_RE = re.compile("\x60{3}[a-zA-Z]*|\x60{3}")


def _marketing_from_text(text: str, names: List[str]) -> List[str]:
    """从模型回复里抠营销昵称；只认输入里出现过的名字，防止模型自己编。"""
    raw = str(text or "").strip()
    candidates: List[str] = []
    start, end = raw.find("["), raw.rfind("]")
    if 0 <= start < end:
        try:
            data = json.loads(raw[start:end + 1])
            if isinstance(data, list):
                candidates = [str(item) for item in data if isinstance(item, str)]
        except (TypeError, ValueError):
            candidates = []
    if not candidates:
        cleaned = _FENCE_RE.sub("", raw)
        candidates = [part.strip() for part in re.split(r"[\r\n,，、]+", cleaned)]
    known = set(names)
    result: List[str] = []
    for item in candidates:
        value = str(item or "").strip().strip("\u0022'\u201c\u201d\u2018\u2019,，")
        if value in known and value not in result:
            result.append(value)
    return result


LEAD_INTENT_PROMPT = (
    "你是抖音直播间的线索判定员。给每条弹幕打标签："
    "buy=明确购买/咨询意向（问价格、怎么买、有没有货、要链接、问地点/时间/型号、砍价、想报名）；"
    "smalltalk=普通闲聊寒暄；"
    "noise=乱码、纯表情、刷屏、广告拉人、与消费无关。"
    "只输出 JSON 对象，形如 {\"buy\":[0,3],\"noise\":[5]}，下标是输入数组的下标；"
    "没把握就放 smalltalk（不输出）。不要解释、不要代码块。"
)


def classify_lead_intent(
    contents: List[str],
    config: Dict[str, str],
    timeout: float = 30.0,
) -> Dict[str, List[int]]:
    """批量判定弹幕是否购买意向/是否噪音；失败抛 AIError（调用方回退：全收）。"""
    texts = [str(item or "").strip() for item in contents]
    if not texts:
        return {"buy": [], "noise": []}
    model = str(config.get("model") or DEFAULT_MODEL)
    response = _post_chat(
        config,
        {
            "model": model,
            "messages": [
                {"role": "system", "content": LEAD_INTENT_PROMPT},
                {"role": "user", "content": json.dumps(texts, ensure_ascii=False)},
            ],
            "temperature": 0,
            "max_tokens": 500,
            "stream": False,
        },
        timeout,
    )
    _raise_for_http(response)
    try:
        payload = response.json()
        content = str(payload["choices"][0]["message"]["content"])
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise AIError("DeepSeek 返回格式异常") from error
    return _intent_from_text(content, len(texts))


def _intent_from_text(text: str, size: int) -> Dict[str, List[int]]:
    raw = str(text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        try:
            data = json.loads(raw[start:end + 1])
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            def _pick(key: str) -> List[int]:
                values = data.get(key)
                out: List[int] = []
                if isinstance(values, list):
                    for item in values:
                        try:
                            index = int(item)
                        except (TypeError, ValueError):
                            continue
                        if 0 <= index < size and index not in out:
                            out.append(index)
                return out

            return {"buy": _pick("buy"), "noise": _pick("noise")}
    return {"buy": [], "noise": []}
