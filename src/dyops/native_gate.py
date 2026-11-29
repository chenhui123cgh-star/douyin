"""把「密钥派生 + AES-GCM 解密 + 反调试 + .text 自检」搬到原生模块里。

为什么不在 Python 里做：Python/Nuitka 产物的符号表是空的，VMProtect 在图形
界面里选不到函数，上一版只能做压缩（``<Procedures />`` 为空），等于没加壳。
``native/dyops_gate.c`` 把 VMP 的 `VMProtectBeginUltra` 标记直接写在源码里，
加壳时 VMP 按标记虚拟化那一段，与 Nuitka 是否保留符号无关。

一个刻意的设计：打包产物里 **不** 回退到 Python 解密。
有回退路径的话，破解者删掉 DLL 就绕过了整个虚拟化；没有回退，删除 DLL
的表现是「解不开表 → 找不到元素」，与没卡密一样，属于静默失灵。

开发环境（源码运行）仍然回退到纯 Python，方便调试和跑测试。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

_LOG = logging.getLogger("dyops.gate")

DLL_NAME = "dyops_gate64.dll"

_lib: Any = None
_loaded = False
_detail = ""
_warm_thread: Optional[threading.Thread] = None
_warm_ready = threading.Event()
_selfcheck_cache: Optional[int] = None

# dyops_unseal 的返回码
RC_OK = 0
RC_BAD_ARG = 1
RC_BAD_BASE64 = 2
RC_AUTH_FAIL = 3
RC_ALLOC = 4
RC_NOT_JSON = 5
RC_CRYPTO = 6
RC_UNSAFE = 7  # 原生层检测到调试器，拒绝吐出明文

# dyops_selfcheck 的位
FLAG_DEBUGGER = 1
FLAG_PEB_DEBUGGED = 2
FLAG_REMOTE_DEBUGGER = 4
FLAG_DEBUG_PORT = 8
FLAG_VMP_DEBUGGER = 16
FLAG_VMP_CRC = 32
FLAG_TEXT_MISMATCH = 64

# 这些位一旦命中就按「被调试/被改过」处理，静默降级。
_SERIOUS = (
    FLAG_DEBUGGER
    | FLAG_PEB_DEBUGGED
    | FLAG_REMOTE_DEBUGGER
    | FLAG_DEBUG_PORT
    | FLAG_VMP_DEBUGGER
    | FLAG_VMP_CRC
    | FLAG_TEXT_MISMATCH
)


def _candidate_paths():
    """按优先级给出 DLL 的可能位置。"""
    exe_dir = Path(sys.executable).resolve().parent
    yield exe_dir / DLL_NAME

    here = Path(__file__).resolve().parent
    yield here / DLL_NAME
    yield here.parents[1] / "native" / DLL_NAME
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        yield Path(meipass) / DLL_NAME


def _disabled_by_env() -> bool:
    """``DYOPS_NATIVE=0`` 强制走纯 Python（测试与排查用）。"""
    flag = os.environ.get("DYOPS_NATIVE", "1").strip().lower()
    return flag in ("0", "false", "no", "off")


def _load() -> Any:
    """加载并绑定签名；只尝试一次。"""
    global _lib, _loaded, _detail
    if _loaded:
        return _lib
    # 预热线程正在加载时，主线程等它，别重复加载（加载加完壳的 DLL 要 1.7 秒）
    if _warm_thread is not None and threading.current_thread() is not _warm_thread:
        _warm_ready.wait(timeout=20)
        if _loaded:
            return _lib
    _loaded = True

    if os.name != "nt":
        _detail = "非 Windows 平台，没有原生门禁"
        _warm_ready.set()
        return None
    if _disabled_by_env():
        _detail = "已被 DYOPS_NATIVE=0 关闭"
        _warm_ready.set()
        return None

    tried = []
    for path in _candidate_paths():
        if not path.exists():
            continue
        tried.append(str(path))
        try:
            lib = ctypes.WinDLL(str(path))
            lib.dyops_unseal.argtypes = [
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_int),
            ]
            lib.dyops_unseal.restype = ctypes.c_int
            lib.dyops_unseal_slot.argtypes = [
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_int),
            ]
            lib.dyops_unseal_slot.restype = ctypes.c_int
            lib.dyops_slot_count.restype = ctypes.c_int
            lib.dyops_free.argtypes = [ctypes.c_void_p]
            lib.dyops_free.restype = None
            lib.dyops_text_hash.argtypes = [ctypes.c_char_p, ctypes.c_int]
            lib.dyops_text_hash.restype = ctypes.c_int
            lib.dyops_selfcheck.argtypes = [ctypes.c_char_p]
            lib.dyops_selfcheck.restype = ctypes.c_int
            lib.dyops_version.restype = ctypes.c_int
            lib.dyops_hwid.argtypes = [ctypes.c_char_p, ctypes.c_int]
            lib.dyops_hwid.restype = ctypes.c_int
            lib.dyops_set_serial.argtypes = [ctypes.c_char_p]
            lib.dyops_set_serial.restype = ctypes.c_int
            lib.dyops_serial_state.restype = ctypes.c_int
        except OSError as exc:
            _detail = "加载 {} 失败：{}".format(path.name, exc)
            continue
        _lib = lib
        _detail = "已加载 {}".format(path)
        break

    if _lib is None and not _detail:
        _detail = "找不到 {}（找过 {} 处）".format(DLL_NAME, len(tried))
    _warm_ready.set()
    return _lib


def prewarm() -> None:
    """后台加载并预先跑一遍自检。

    加完壳的 DLL 有 10MB 以上，冷加载约 1.7 秒、虚拟化过的自检约 0.3 秒。
    放在登录窗口出现时后台做，用户输卡密的时间足够跑完，登录后就不会卡一下。
    """
    global _warm_thread, _selfcheck_cache
    if _warm_thread is not None:
        return
    if _disabled_by_env() or os.name != "nt":
        _warm_ready.set()
        return

    def run():
        global _selfcheck_cache
        try:
            if _load() is not None and _selfcheck_cache is None:
                _selfcheck_cache = _raw_selfcheck("")
        except Exception as exc:  # noqa: BLE001 - 预热失败不影响主流程
            _LOG.warning("[门禁] 预热失败：%s", exc)
        finally:
            _warm_ready.set()

    _warm_thread = threading.Thread(target=run, name="dyops-gate-warm", daemon=True)
    _warm_thread.start()


def available() -> bool:
    return _load() is not None


def detail() -> str:
    _load()
    return _detail


def required() -> bool:
    """打包产物里原生模块是硬依赖；源码运行不强制。"""
    if _disabled_by_env():
        return False
    try:
        from .config import is_frozen

        return bool(is_frozen())
    except Exception:  # noqa: BLE001 - 判断不了就当源码运行
        return False


def _take_output(lib: Any, out: Any, out_len: Any) -> Optional[Dict[str, Any]]:
    """把原生层交出来的 JSON 取成字典，并释放原生存的缓冲。"""
    if not out.value or out_len.value <= 0:
        return None
    try:
        raw = ctypes.string_at(out, out_len.value)
    finally:
        try:
            lib.dyops_free(out)
        except Exception:  # noqa: BLE001
            pass
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def unseal(blob_b64: str, key_hex: str) -> Optional[Dict[str, Any]]:
    """用原生模块解密一张表；失败返回 None（调用方决定是否回退）。"""
    lib = _load()
    if lib is None:
        return None
    if not blob_b64 or not key_hex or len(key_hex) != 64:
        return None

    out = ctypes.c_void_p()
    out_len = ctypes.c_int()
    try:
        rc = lib.dyops_unseal(
            blob_b64.encode("ascii", "ignore"),
            len(blob_b64),
            key_hex.encode("ascii", "ignore"),
            ctypes.byref(out),
            ctypes.byref(out_len),
        )
    except Exception as exc:  # noqa: BLE001 - 原生层异常不能让界面崩
        _LOG.warning("[门禁] 解密调用异常：%s", exc)
        return None

    if rc != RC_OK:
        if rc not in (RC_AUTH_FAIL,):
            _LOG.warning("[门禁] 解密返回码 %s", rc)
        return None
    return _take_output(lib, out, out_len)


def unseal_slot(blob_b64: str, slot: int) -> Optional[Dict[str, Any]]:
    """用内置密钥槽解密；密钥不经过 Python，也不存在于任何文件。

    :param slot: 0..N-1 是各期密钥；``SLOT_REMOTE`` 是远程关键选择器专用槽。
    """
    lib = _load()
    if lib is None or not blob_b64:
        return None
    slot = int(slot)
    if slot < 0:
        return None

    out = ctypes.c_void_p()
    out_len = ctypes.c_int()
    try:
        rc = lib.dyops_unseal_slot(
            blob_b64.encode("ascii", "ignore"),
            len(blob_b64),
            slot,
            ctypes.byref(out),
            ctypes.byref(out_len),
        )
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("[门禁] 槽位解密异常：%s", exc)
        return None

    if rc != RC_OK:
        if rc not in (RC_AUTH_FAIL,):
            _LOG.warning("[门禁] 槽位解密返回码 %s（slot=%s）", rc, slot)
        return None
    return _take_output(lib, out, out_len)


def slot_count() -> int:
    """内置期密钥个数；0 表示这个 DLL 没带密钥表。"""
    lib = _load()
    if lib is None:
        return 0
    try:
        return max(0, int(lib.dyops_slot_count()))
    except Exception:  # noqa: BLE001
        return 0


def remote_slot() -> int:
    """远程关键选择器专用槽的索引（等于期密钥个数）。"""
    return slot_count()


def text_hash() -> str:
    """主程序 .text 段的 SHA-256（十六进制）；取不到返回空串。"""
    lib = _load()
    if lib is None:
        return ""
    buf = ctypes.create_string_buffer(80)
    try:
        if lib.dyops_text_hash(buf, len(buf)) != 0:
            return ""
    except Exception:  # noqa: BLE001
        return ""
    return buf.value.decode("ascii", "ignore")


def _raw_selfcheck(expect_sha256: str) -> int:
    lib = _load()
    if lib is None:
        return 0
    try:
        arg = expect_sha256.encode("ascii", "ignore") if expect_sha256 else None
        return int(lib.dyops_selfcheck(arg))
    except Exception:  # noqa: BLE001
        return 0


def selfcheck(expect_sha256: str = "") -> int:
    """环境自检。不带期望哈希时结果缓存，避免重复付 0.3 秒的虚拟化开销。"""
    global _selfcheck_cache
    if expect_sha256:
        return _raw_selfcheck(expect_sha256)
    if _selfcheck_cache is None:
        _selfcheck_cache = _raw_selfcheck("")
    return _selfcheck_cache


def is_compromised(flags: int) -> bool:
    return bool(int(flags) & _SERIOUS)


def version() -> int:
    lib = _load()
    if lib is None:
        return 0
    try:
        return int(lib.dyops_version())
    except Exception:  # noqa: BLE001
        return 0


# ------------------------------------------------------ VMP 授权锁对接口
#
# 这三个函数只有在「加壳启用 Licensing（用后台上传的 .vmp 产品密钥）」时才有效；
# 未启用时 hwid() 返回空串、set_serial()/serial_state() 返回非 0。调用方（登录
# 流程）必须据此「跳过」而不是「报错」，这样授权锁未就绪时登录完全不受影响。

def hwid() -> str:
    """取本机 VMP 硬件 ID；取不到（未启用 Licensing）返回空串。

    注意：``VMProtectGetCurrentHWID`` 返回的是 HWID 长度（>0 表示成功），
    不是 0/非 0 成功标志；0 或负数是失败。
    """
    lib = _load()
    if lib is None:
        return ""
    buf = ctypes.create_string_buffer(256)
    try:
        if lib.dyops_hwid(buf, len(buf)) <= 0:
            return ""
    except Exception:  # noqa: BLE001
        return ""
    return buf.value.decode("ascii", "ignore")


def set_serial(serial: str) -> int:
    """写入登录下发的 vmpSerial，返回序列号状态位；0 = 正确。"""
    lib = _load()
    if lib is None or not serial:
        return -1
    try:
        return int(lib.dyops_set_serial(serial.encode("ascii", "ignore")))
    except Exception:  # noqa: BLE001
        return -1


def serial_state() -> int:
    """查询当前序列号状态位；未启用 Licensing 时返回非 0。"""
    lib = _load()
    if lib is None:
        return -1
    try:
        return int(lib.dyops_serial_state())
    except Exception:  # noqa: BLE001
        return -1
