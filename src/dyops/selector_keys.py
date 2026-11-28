"""选择器表的解密与查表。

为什么要有这一层：采集、私信、养号这些功能全靠抖音页面的 CSS 选择器定位
元素。选择器如果明文写在代码里，破解者把授权判断改掉就能全部功能照用。
所以选择器只在运行时存在——密文内嵌在 ``selector_tables.py``，密钥来自
远程变量 ``dyops.key``。

拿不到密钥（没卡、没登录、破解版跳过校验）→ 解密失败 →
表为空 → 查到的是一段永远匹配不上的选择器 → 页面元素定位全部落空。
表现是「点了没反应、找不到按钮」，不是弹窗拦截；功能本身不可用。

密钥去哪了：**在 dyops_gate64.dll 内部**（``period_keys.h`` 编译进去，
整段被 VMProtect 虚拟化）。本地一次打包内置未来若干期的密文，每期一把独立
密钥，客户端只按本地时间算「第几期」，用对应槽位解当期密文。

这样做的原因：
- 抓包拿不到任何密钥——服务端最多下发一个期号数字，解不开任何东西；
- 不用每周改后台。上一版密钥从远程变量取，忘更新一次就是全员「点了没反应」；
- 以后换密钥随发版走：重跑 ``tools/build_selector_tables.py`` 再编译一次
  DLL 就是全新一批，客户端代码一行不用改。

远程变量 ``dyops.key2`` 降级成「期号覆盖」通道：填纯数字（如 ``2970``）
就按那一期解，留空则按本地时间算。它只用于紧急换期和纠正系统时间明显
不准的机器，不是密钥来源。

开发环境例外：源码目录里存在 ``selector_tables_src.py``（明文）时默认用它，
方便本地调试和跑测试；打包时该文件不进产物，自然只剩密文那条路。
设 ``DYOPS_SELECTOR_PLAIN=0`` 可强制走密文，用来验证线上路径。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

_LOG = logging.getLogger("dyops.auth")

# 查不到时返回的选择器：语法合法但永远不会命中任何元素。
# 不用空串，是因为空串会让 Playwright 直接抛异常；这里要的是「静默失灵」。
UNAVAILABLE = "[data-dyops-unavailable]"

# 一期 = 一周。期号 = int(时间戳 / 604800)，只是个序号，不参与加密运算。
PERIOD_SECONDS = 604800

# 密钥清单（期号,十六进制）。只有源码运行才会读到它，打包产物里没有这个文件：
# 线上密钥在 DLL 内部的槽位里，Python 这层连密钥的影子都碰不到。
_KEY_LIST = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "build_out",
    "selector_keys.txt",
)
_slot_keys_cache: Optional[List[str]] = None

# 远程变量里存密钥的 key 名（旧：一把长期密钥，保留给老版本和回退）
KEY_VAR = "dyops.key"

# 期号覆盖通道：值填纯数字期号（如 ``2970``）时按那一期解，留空按本地时间算。
# 它不再是密钥来源——密钥在 DLL 里，这里只有一个数字，抓包看到也没用。
KEY_VAR_ROT = "dyops.key2"

# 完整性背书总开关：值为 on 时，客户端会拿自己 exe 的 .text 哈希去查
# ``dyops.attest.<前16位>``，查不到就不装表。留一个总开关是因为哈希每次发版都变，
# 得先在真机上确认稳定再打开，否则配错一次会让所有人失灵。
ATTEST_SWITCH_VAR = "dyops.attest"
ATTEST_VAR_PREFIX = "dyops.attest."

# 从轮换值里抠出密钥：可带 ``期号|`` 前缀，也可裸写。
# 带期号时客户端直接定位到那一期（一次解密），不带时从新到旧盲试。
_KEY_ENTRY_RE = re.compile(
    r"(?:w?\s*(\d{1,9})\s*[|:]\s*)?([0-9A-Fa-f]{64}|[A-Za-z0-9+/]{22,}={0,2})"
)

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
_PERIOD_CACHE: Optional[Dict[int, Dict[str, str]]] = None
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
    """当前生效的那一期密文（兼容旧调用点与测试用的单组密文）。"""
    periods = _periods()
    if periods:
        return dict(periods[max(periods)])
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


def _periods() -> Dict[int, Dict[str, str]]:
    """读出打包进去的「期号 → 该期三张表密文」。

    打包脚本会写入 ``PERIODS = {<期号>: {kind: blob}}``；老产物只有
    ``PRIVATE_MESSAGE`` 这类单组常量，此时返回空字典，调用方自动回退。
    结果缓存一次：装载时可能被调用多次，60 期重建一遍没必要。
    """
    global _PERIOD_CACHE
    if _PERIOD_CACHE is not None:
        return _PERIOD_CACHE
    try:
        from . import selector_tables as mod
    except Exception:  # noqa: BLE001
        _PERIOD_CACHE = {}
        return _PERIOD_CACHE
    raw = getattr(mod, "PERIODS", None)
    if not isinstance(raw, dict) or not raw:
        _PERIOD_CACHE = {}
        return _PERIOD_CACHE
    result: Dict[int, Dict[str, str]] = {}
    for period, group in raw.items():
        if not isinstance(group, dict):
            continue
        try:
            number = int(period)
        except (TypeError, ValueError):
            continue
        blobs = {
            kind: str(value)
            for kind, value in group.items()
            if kind in KINDS and isinstance(value, str) and value
        }
        if blobs:
            result[number] = blobs
    _PERIOD_CACHE = result
    return result


def parse_key_plan(raw: Any) -> List[Tuple[Optional[int], str]]:
    """把远程变量里的密钥组拆成 ``[(期号或 None, 密钥), ...]``，保持顺序、去重。

    接受 ``2970|<hex64>,2971|<hex64>``、纯 ``<hex64>,<hex64>``、换行/分号分隔，
    也接受只有一把的老格式。带期号的写法能让客户端跳过盲试。
    """
    text = str(raw or "").strip()
    if not text:
        return []
    plan: List[Tuple[Optional[int], str]] = []
    seen = set()
    for period_text, token in _KEY_ENTRY_RE.findall(text):
        if token in seen:
            continue
        seen.add(token)
        period: Optional[int] = None
        if period_text:
            try:
                period = int(period_text)
            except (TypeError, ValueError):
                period = None
        plan.append((period, token))
    return plan


def parse_keys(raw: Any) -> List[str]:
    """只要密钥本身时的便捷视图（测试与日志用）。"""
    return [token for _period, token in parse_key_plan(raw)]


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
    """能不能走明文表。

    默认规则：源码运行允许（开发调试），打包产物一律不允许——即使有人往
    dist 目录里塞一份 ``selector_tables_src.py``，也不该被当成明文来源，
    否则整个密文/轮换/门禁链路都能被这一条绕过。要强制开启只认环境变量。
    """
    flag = os.environ.get("DYOPS_SELECTOR_PLAIN", "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    if flag in ("1", "true", "yes", "on"):
        return True
    try:
        from .config import is_frozen

        return not is_frozen()
    except Exception:  # noqa: BLE001 - 判断不了时按源码运行处理
        return True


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


def _decrypt_blob(blob_b64: str, key: bytes, key_text: str) -> Optional[Dict[str, str]]:
    """解一张表：优先走被 VMProtect 虚拟化的原生模块。

    打包产物里原生模块是硬依赖（``required()`` 为真），加载不到就当作解不开——
    留一条纯 Python 的回退路等于让破解者删掉 DLL 就绕过整个虚拟化。
    源码运行仍然回退，方便调试和跑测试。
    """
    try:
        from . import native_gate

        native = native_gate.unseal(blob_b64, key_text)
        if native is not None:
            return native
        if native_gate.required():
            return None
    except Exception:  # noqa: BLE001 - 原生层出问题按「不匹配」处理
        pass
    try:
        return _decrypt(blob_b64, key)
    except Exception:  # noqa: BLE001
        return None


def _try_decrypt_group(blobs: Dict[str, str], key: bytes,
                       key_text: str) -> Optional[Dict[str, Dict[str, str]]]:
    """用一把密钥解一组密文；只要有一张解不开就算这组不匹配。

    AES-GCM 自带 128 位认证标签，密钥不对时必然失败，
    不存在「恰好解开但内容是错的」这种可能，所以「解开即命中」是可靠的。
    """
    if not blobs:
        return None
    tables: Dict[str, Dict[str, str]] = {}
    for kind, blob in blobs.items():
        rows = _decrypt_blob(blob, key, key_text)
        if not rows:
            return None
        tables[kind] = rows
    return tables or None


# ------------------------------------------------- 按期号装载（密钥在 DLL 里）
def current_period(now: Optional[float] = None) -> int:
    """当前期号。纯本地时间算，不依赖任何网络请求。"""
    return int((time.time() if now is None else float(now)) // PERIOD_SECONDS)


def _slot_keys() -> List[str]:
    """源码运行的兜底：从 build_out/selector_keys.txt 读期密钥。

    打包产物里没有这个文件，所以线上只能走 DLL 的内置槽位——Python 这层
    拿不到任何密钥，也就没法被 dump 内存的方式抄走。
    """
    global _slot_keys_cache
    if _slot_keys_cache is not None:
        return _slot_keys_cache
    keys: List[str] = []
    try:
        with open(_KEY_LIST, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                _period, _, key = line.partition(",")
                key = key.strip()
                if len(key) == 64:
                    keys.append(key)
    except OSError:
        keys = []
    _slot_keys_cache = keys
    return keys


def _decrypt_slot(blob_b64: str, slot: int) -> Optional[Dict[str, str]]:
    """按槽位解一张表。线上密钥不出 DLL；源码运行才回退到清单文件。"""
    try:
        from . import native_gate

        native = native_gate.unseal_slot(blob_b64, slot)
        if native is not None:
            return native
        if native_gate.required():
            return None
    except Exception:  # noqa: BLE001 - 原生层异常按「解不开」处理
        pass

    keys = _slot_keys()
    if 0 <= slot < len(keys):
        try:
            return _decrypt(blob_b64, _normalize_key(keys[slot]))
        except Exception:  # noqa: BLE001
            return None
    return None


def install_at(slot: int) -> bool:
    """用第 slot 把内置密钥解开本地第 slot 期密文。"""
    global _STATUS, _DETAIL
    _TABLES.clear()
    periods = _periods()
    ordered = sorted(periods)
    if not ordered:
        _STATUS = "missing"
        _DETAIL = "本地没有密文表（selector_tables.py 未生成）"
        return False
    if not 0 <= slot < len(ordered):
        _STATUS = "cipher_failed"
        _DETAIL = "包内只有 {} 期密文，第 {} 期超出范围（包太旧，需要重新打包）".format(
            len(ordered), slot
        )
        return False
    period = ordered[slot]
    tables: Dict[str, Dict[str, str]] = {}
    for kind, blob in periods[period].items():
        rows = _decrypt_slot(blob, slot)
        if not rows:
            _STATUS = "cipher_failed"
            _DETAIL = "第 {} 期密钥解不开 {}（包与 DLL 不配套？）".format(period, kind)
            return False
        tables[kind] = rows
    return _install_tables(tables, period)


def _preferred_slot(fetch_key) -> Tuple[int, int]:
    """期望槽位与总槽数。远程变量里的纯期号可以覆盖本地时间算出来的期。"""
    ordered = sorted(_periods())
    if not ordered:
        return (-1, 0)
    first = ordered[0]
    total = len(ordered)
    slot = current_period() - first
    if callable(fetch_key):
        try:
            raw = str(fetch_key(KEY_VAR_ROT) or "").strip()
        except Exception:  # noqa: BLE001 - 网络问题不能影响正常启动
            raw = ""
        # 只有「纯数字」才当覆盖值：老格式（期号|密钥 或 密钥组）一律忽略，
        # 那些密钥解不开新包，也不该再从这里进来了。
        if raw.isdigit():
            slot = int(raw) - first
    return max(0, min(slot, total - 1)), total


def _scan_order(slot: int, total: int) -> List[int]:
    """兜底尝试顺序：离期望槽位最近的先试（系统时间不准时能自愈）。"""
    order: List[int] = []
    for delta in range(1, total):
        for candidate in (slot - delta, slot + delta):
            if 0 <= candidate < total:
                order.append(candidate)
    return order


def _install_tables(tables: Dict[str, Dict[str, str]], period: Optional[int]) -> bool:
    global _STATUS, _DETAIL
    for kind, rows in tables.items():
        _TABLES[kind] = SelectorTable(kind, rows)
    _STATUS = "cipher"
    try:
        from . import native_gate

        route = "原生" if native_gate.available() else "纯Python"
    except Exception:  # noqa: BLE001
        route = "纯Python"
    if period is None:
        _DETAIL = "已用远程密钥（{}）解开 {} 张表".format(route, len(_TABLES))
    else:
        _DETAIL = "已用第 {} 期密钥（{}）解开 {} 张表".format(period, route, len(_TABLES))
    return True


def install(key_raw: Any) -> bool:
    """用远程下发的密钥解本地密文。

    密文按期打包（未来若干期），远程变量只给当期（和下一期）的密钥。
    密钥写成 ``期号|密钥`` 时直接定位那一期（一次解密）；写成裸密钥时
    从最新一期往回试。AES-GCM 的认证标签决定成败，不存在猜错还解开的情况。
    """
    global _STATUS, _DETAIL
    _TABLES.clear()

    plan: List[Tuple[Optional[int], bytes, str]] = []
    for period, token in parse_key_plan(key_raw):
        key = _normalize_key(token)
        if key is not None:
            plan.append((period, key, token))
    if not plan:
        # 不是「逗号分隔的十六进制组」时仍按单把处理（base64 之类的老格式）
        single = _normalize_key(key_raw)
        if single is not None:
            plan = [(None, single, str(key_raw or "").strip())]
    if not plan:
        _STATUS = "missing"
        _DETAIL = "没有拿到有效密钥（远程变量 {} / {} 为空或格式不对）".format(
            KEY_VAR_ROT, KEY_VAR
        )
        return False

    periods = _periods()
    if periods:
        # ① 带期号的密钥优先直接命中，正常情况一次解密就完事
        for period, key, token in plan:
            if period is not None and period in periods:
                tables = _try_decrypt_group(periods[period], key, token)
                if tables:
                    return _install_tables(tables, period)
        # ② 其余情况从最新一期往回盲试
        for period in sorted(periods, reverse=True):
            for _declared, key, token in plan:
                tables = _try_decrypt_group(periods[period], key, token)
                if tables:
                    return _install_tables(tables, period)
        _STATUS = "cipher_failed"
        _DETAIL = "密钥与本机 {} 期密文都不匹配（包太旧，或密钥已轮换）".format(len(periods))
        return False

    # 老产物只有一组密文
    blobs = _cipher_blobs()
    if not blobs:
        _STATUS = "missing"
        _DETAIL = "本地没有密文表（selector_tables.py 未生成）"
        return False
    tables = _try_decrypt_group(blobs, plan[0][1], plan[0][2])
    if tables:
        return _install_tables(tables, None)
    _STATUS = "cipher_failed"
    _DETAIL = "密钥不匹配，解不开：{}".format("、".join(blobs))
    return False


def _integrity_gate(fetch_key) -> str:
    """启动前的环境与映像校验。空串 = 通过，非空 = 拒绝原因（只进日志）。

    两道：
    1. 原生模块自检：调试器（IsDebuggerPresent / PEB / 远程 / DebugPort / VMP）、
       以及 VMP 自身对 DLL 的 CRC 校验；
    2. 服务端背书：后台把 ``dyops.attest`` 置 on 后，客户端拿自己 .text 段的
       SHA-256 前 16 位去查 ``dyops.attest.<h16>``，查不到就不装表。

    第 2 道默认关闭：哈希每次重新编译都会变，得先在真机上确认「同一版本多次
    运行结果一致、加壳前后不影响」，再把后台开关打开。
    """
    try:
        from . import native_gate
    except Exception:  # noqa: BLE001 - 没有原生层时按未启用处理
        return ""

    if not native_gate.available():
        if native_gate.required():
            return "原生模块不可用（{}）".format(native_gate.detail())
        return ""

    flags = native_gate.selfcheck()
    if native_gate.is_compromised(flags):
        return "环境自检命中（flags={}）".format(flags)

    if not native_gate.required():
        return ""  # 源码运行不校验背书，否则开发机永远进不去

    try:
        switch = str(fetch_key(ATTEST_SWITCH_VAR) or "").strip().lower()
    except Exception:  # noqa: BLE001 - 网络问题不能把人锁在门外
        return ""
    if switch not in ("on", "1", "true", "yes", "enable", "enabled"):
        return ""

    digest = native_gate.text_hash()
    if not digest:
        return ""  # 取不到自身哈希时不拦（例如平台不支持），交给密钥这层
    try:
        value = str(fetch_key(ATTEST_VAR_PREFIX + digest[:16]) or "").strip().lower()
    except Exception:  # noqa: BLE001
        return ""
    if value in ("1", "ok", "yes", "true", "on"):
        return ""
    return "映像完整性未背书（{}）".format(digest[:16])


def bootstrap(fetch_key=None) -> str:
    """启动时调一次：先试明文（开发），再按内置槽位解（打包后）。

    正常路径不看网络：本地时间算出期号 → DLL 用对应槽位的密钥解密。
    远程变量只提供一个可选的「期号覆盖」数字，读不到也不影响启动。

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

    rejected = _integrity_gate(fetch_key)
    if rejected:
        # 拒绝原因只写日志：界面上的表现必须与「没卡密」一模一样，
        # 否则等于告诉破解者「你踩到检测点了，去调这里」。
        _LOG.warning("[门禁] 拒绝装载选择器：%s", rejected)
        _STATUS = "missing"
        _DETAIL = "没有拿到有效密钥（远程变量 {} 为空或格式不对）".format(KEY_VAR_ROT)
        return _STATUS

    # ① 线上路径：密钥在 DLL 的内置槽位里，这里只按「第几期」取值。
    #    抓包拿不到密钥，也不用每周改后台——期号由本地时间算。
    slot, total = _preferred_slot(fetch_key)
    if total > 0:
        if install_at(slot):
            return _STATUS
        for candidate in _scan_order(slot, total):
            if install_at(candidate):
                _LOG.warning("[选择器] 按期号 %s 未命中，回退到 %s", slot, candidate)
                return _STATUS

    notes = []
    if total > 0:
        notes.append("按期号装载失败（期望第 {} 期，共 {} 期）".format(slot, total))

    # ② 老路径：远程变量直接下发密钥。保留是为了源码调试、灰度期的老包，
    #    以及「后台临时塞一把密钥」这种人工兜底——线上正常不会走到这里。
    for name in (KEY_VAR_ROT, KEY_VAR):
        try:
            raw = fetch_key(name)
        except Exception as exc:  # noqa: BLE001
            notes.append("读取 {} 失败：{}".format(name, exc))
            continue
        if raw is None or not str(raw).strip():
            notes.append("{} 为空".format(name))
            continue
        install(raw)
        if _STATUS == "cipher":
            return _STATUS
        notes.append("{} 解不开（{}）".format(name, _DETAIL))

    if _STATUS != "cipher":
        _STATUS = "missing"
        _DETAIL = "；".join(notes) if notes else "没有可用的密钥来源"
    return _STATUS


def reset() -> None:
    """清空已装载的表（测试用）。"""
    global _STATUS, _DETAIL, _PERIOD_CACHE, _slot_keys_cache
    _TABLES.clear()
    _REMOTE.clear()
    _PERIOD_CACHE = None
    _slot_keys_cache = None
    _STATUS = "uninitialized"
    _DETAIL = ""
