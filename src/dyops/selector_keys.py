"""选择器表的解密与查表。

为什么要有这一层：采集、私信、养号这些功能全靠抖音页面的 CSS 选择器定位
元素。选择器如果明文写在代码里，破解者把授权判断改掉就能全部功能照用。
所以选择器只在运行时存在——密文内嵌在 ``selector_tables.py``，密钥来自
远程变量 ``dyops.key``。

拿不到密钥（没卡、没登录、破解版跳过校验但读不到远程变量）→ 解密失败 →
表为空 → 查到的是一段永远匹配不上的选择器 → 页面元素定位全部落空。
表现是「点了没反应、找不到按钮」，不是弹窗拦截；功能本身不可用。

开发环境例外：源码目录里存在 ``selector_tables_src.py``（明文）时默认用它，
方便本地调试和跑测试；打包时该文件不进产物，自然只剩密文那条路。
设 ``DYOPS_SELECTOR_PLAIN=0`` 可强制走密文，用来验证线上路径。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from typing import Any, Dict, Optional

# 查不到时返回的选择器：语法合法但永远不会命中任何元素。
# 不用空串，是因为空串会让 Playwright 直接抛异常；这里要的是「静默失灵」。
UNAVAILABLE = "[data-dyops-unavailable]"

# 远程变量里存密钥的 key 名
KEY_VAR = "dyops.key"

# 服务端下发的关键选择器（远程函数 dyops_selectors_v1）。
# 这些别名在打包产物里不再保存本地明文/密文：拿不到服务端下发就查不到元素，
# 私信发送与评论采集会「点了没反应」。源码环境走明文表，开发不受影响。
REMOTE_ALIASES = frozenset(
    (
        "pm.send_btn",
        "pm.send_btn_svg",
        "pm.msg_input",
        "pm.editor",
        "pm.editor_textarea",
        "pm.editor_placeholder",
        "cl.comment_region",
    )
)

# 三张表的种类名，与 selector_tables.py / selector_tables_src.py 的常量同名
KINDS = ("private_message", "collect", "nurture")

_TABLES: Dict[str, "SelectorTable"] = {}
_REMOTE: Dict[str, str] = {}
_STATUS = "uninitialized"
_DETAIL = ""


class SelectorTable:
    """一张只读的「别名 → 选择器」表。"""

    __slots__ = ("name", "_rows")

    def __init__(self, name: str, rows: Dict[str, str]) -> None:
        self.name = name
        self._rows = {str(k): str(v) for k, v in (rows or {}).items() if v}

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        return bool(self._rows)

    def get(self, alias: str, default: str = UNAVAILABLE) -> str:
        value = self._rows.get(alias)
        return value if value else default

    def aliases(self):
        return tuple(self._rows)


def sel(alias: str, default: str = UNAVAILABLE) -> str:
    """按别名取选择器。表没装或别名缺失时返回一段永不匹配的选择器。

    第一次调用时若表还没装且源码明文可用，就顺手装上——测试和脚本直接
    调浏览器方法时不会经过启动流程，不能指望它们先调 bootstrap。
    打包产物里没有明文模块，这条懒加载路径会自动落空。
    """
    if _STATUS == "uninitialized" and _plain_allowed():
        install_plain()
    if alias in REMOTE_ALIASES:
        if alias in _REMOTE:
            return _REMOTE[alias]
        # 打包产物不回退本地：关键项必须由服务端下发，否则就是静默失灵。
        if _STATUS != "plain":
            return default
    kind = alias.split(".", 1)[0] if "." in alias else ""
    table = _TABLES.get(_kind_of(kind))
    if table is None:
        return default
    return table.get(alias, default)


def install_remote(rows: Any) -> int:
    """装入服务端下发的关键选择器，只接受已知别名，返回装入条数。"""
    global _REMOTE
    if not isinstance(rows, dict):
        return 0
    cleaned = {
        str(key): str(value)
        for key, value in rows.items()
        if str(key) in REMOTE_ALIASES and isinstance(value, str) and value.strip()
    }
    _REMOTE = cleaned
    return len(cleaned)


def remote_count() -> int:
    """已装入的远程关键选择器条数。"""
    return len(_REMOTE)


def _kind_of(prefix: str) -> str:
    """别名前缀 → 表名。pm=私信 / cl=采集 / nu=养号。"""
    return {"pm": "private_message", "cl": "collect", "nu": "nurture"}.get(prefix, "")


# --------------------------------------------------------------------- 状态
def status() -> str:
    """当前处于哪种状态：plain / cipher / missing / uninitialized。"""
    return _STATUS


def detail() -> str:
    """状态说明，写日志用。"""
    return _DETAIL


def counts() -> Dict[str, int]:
    """每张表装了多少条，排查「解开了但少键」时看这个。"""
    return {name: len(table) for name, table in _TABLES.items()}


# --------------------------------------------------------------------- 装载
def _normalize_key(raw: Any) -> Optional[bytes]:
    """把远程变量里的密钥转成 32 字节 AES 密钥。接受 64 位十六进制或 base64。"""
    text = str(raw or "").strip()
    if not text:
        return None
    if len(text) == 64:
        try:
            return hashlib.sha256(bytes.fromhex(text)).digest()
        except ValueError:
            pass
    try:
        blob = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        blob = text.encode("utf-8", "ignore")
    if len(blob) < 16:
        return None
    return hashlib.sha256(blob).digest()


def _cipher_blobs() -> Dict[str, str]:
    try:
        from . import selector_tables as mod
    except Exception:  # noqa: BLE001 - 没生成密文时按空处理
        return {}
    blobs = {}
    for kind in KINDS:
        value = getattr(mod, kind.upper(), "")
        if value:
            blobs[kind] = value
    return blobs


def _decrypt(blob_b64: str, key: bytes) -> Optional[Dict[str, str]]:
    """AES-256-GCM：nonce(12) + tag(16) + ciphertext。密钥不对会抛异常。"""
    from Crypto.Cipher import AES  # 延迟导入，没装也不影响明文开发模式

    raw = base64.b64decode(blob_b64)
    if len(raw) < 29:
        return None
    nonce, tag, ciphertext = raw[:12], raw[12:28], raw[28:]
    plain = AES.new(key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ciphertext, tag)
    data = json.loads(plain.decode("utf-8"))
    return data if isinstance(data, dict) else None


def _load_plain() -> Dict[str, Dict[str, str]]:
    """源码环境下的明文表；打包产物里没有这个模块，会走 ImportError。"""
    try:
        from . import selector_tables_src as mod
    except Exception:  # noqa: BLE001
        return {}
    tables = {}
    for kind in KINDS:
        rows = getattr(mod, kind.upper(), None)
        if isinstance(rows, dict) and rows:
            tables[kind] = rows
    return tables


def _plain_allowed() -> bool:
    flag = os.environ.get("DYOPS_SELECTOR_PLAIN", "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def install_plain() -> bool:
    """装明文表（仅开发/测试）。返回是否装到了东西。"""
    global _STATUS, _DETAIL
    tables = _load_plain()
    if not tables:
        return False
    _TABLES.clear()
    for kind, rows in tables.items():
        _TABLES[kind] = SelectorTable(kind, rows)
    _STATUS = "plain"
    _DETAIL = "源码明文表（打包后不存在此路径）"
    return True


def install(key_raw: Any) -> bool:
    """用远程密钥解三张表。全部解开返回 True，任何一张失败都返回 False。"""
    global _STATUS, _DETAIL
    _TABLES.clear()
    key = _normalize_key(key_raw)
    if key is None:
        _STATUS = "missing"
        _DETAIL = "没有拿到有效密钥（远程变量 {} 为空或格式不对）".format(KEY_VAR)
        return False

    blobs = _cipher_blobs()
    if not blobs:
        _STATUS = "missing"
        _DETAIL = "本地没有密文表（selector_tables.py 未生成）"
        return False

    failed = []
    for kind, blob in blobs.items():
        try:
            rows = _decrypt(blob, key)
        except Exception:  # noqa: BLE001 - 密钥不对或密文被改，一律按失败
            rows = None
        if rows:
            _TABLES[kind] = SelectorTable(kind, rows)
        else:
            failed.append(kind)

    if failed:
        _STATUS = "cipher_failed"
        _DETAIL = "密钥不匹配，解不开：{}".format("、".join(failed))
        return False

    _STATUS = "cipher"
    _DETAIL = "已用远程密钥解开 {} 张表".format(len(_TABLES))
    return True


def bootstrap(fetch_key=None) -> str:
    """启动时调一次：先试明文（开发），再试远程密钥（打包后）。

    :param fetch_key: 读远程变量的函数，签名 ``(key_name) -> str|None``
    :return: 状态字符串，同 :func:`status`
    """
    global _STATUS, _DETAIL
    if _plain_allowed() and install_plain():
        return _STATUS
    if not callable(fetch_key):
        _STATUS = "missing"
        _DETAIL = "没有可用的密钥来源"
        return _STATUS
    fetch_error = ""
    try:
        raw = fetch_key(KEY_VAR)
    except Exception as exc:  # noqa: BLE001
        raw = None
        fetch_error = "读取远程密钥失败：{}".format(exc)
    install(raw)
    if fetch_error and _STATUS != "cipher":
        _DETAIL = "{}；{}".format(fetch_error, _DETAIL)
    return _STATUS


def reset() -> None:
    """清空已装载的表（测试用）。"""
    global _STATUS, _DETAIL
    _TABLES.clear()
    _REMOTE.clear()
    _STATUS = "uninitialized"
    _DETAIL = ""
