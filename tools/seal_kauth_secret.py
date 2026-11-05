# -*- coding: utf-8 -*-
"""把 Kauth 商户密钥密封成代码模块，让源码/仓库里不再出现明文。

用法（Windows PowerShell）：

    $env:DYOPS_KAUTH_SECRET='你的商户密钥'
    python tools\\seal_kauth_secret.py

    python tools\\seal_kauth_secret.py --check   # 只验证现有模块能否还原

生成 ``src/dyops/_kauth_secret.py``（已被 .gitignore 排除，不进仓库）。
密钥不会被打印或写进日志，只回显长度。

注意强度边界：这是混淆，不是加密边界。运行时密钥必然以明文存在于进程内存，
所以它只能提高「静态检索源码/字符串表」的成本，挡不住动态 dump。要彻底解决，
必须把密钥留在服务端（客户端只拿服务端签发的短期凭证）。
"""
from __future__ import annotations

import base64
import os
import secrets
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET = PROJECT_ROOT / "src" / "dyops" / "_kauth_secret.py"
ENV_NAME = "DYOPS_KAUTH_SECRET"

TEMPLATE = '''# -*- coding: utf-8 -*-
"""由 tools/seal_kauth_secret.py 生成，不要手改，也不要提交（.gitignore 已排除）。"""

import base64

_MASK = {mask!r}
_SEALED = {sealed!r}
_LENGTH = {length}


def reveal() -> str:
    """还原商户密钥。失败抛异常，由调用方退回空串。"""
    raw = base64.b64decode(_SEALED)
    if len(raw) != _LENGTH or not _MASK:
        raise ValueError("密封数据长度异常")
    plain = bytes(byte ^ _MASK[index % len(_MASK)] for index, byte in enumerate(raw))
    return plain.decode("utf-8")
'''


def _xor(data: bytes, mask: bytes) -> bytes:
    return bytes(byte ^ mask[index % len(mask)] for index, byte in enumerate(data))


def _check() -> int:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))
    try:
        from dyops._kauth_secret import reveal
    except Exception as error:  # noqa: BLE001
        print("[fail] 读取密封模块失败：{}".format(error))
        print("       先生成：$env:{}='密钥'; python tools\\seal_kauth_secret.py".format(ENV_NAME))
        return 1
    try:
        value = reveal()
    except Exception as error:  # noqa: BLE001
        print("[fail] 密封模块还原失败：{}".format(error))
        return 1
    print("[ok] 密封模块可还原，密钥长度 {}（不回显内容）".format(len(value)))
    return 0


def main(argv) -> int:
    if "--check" in argv:
        return _check()

    secret = os.environ.get(ENV_NAME, "").strip()
    if not secret:
        print("[fail] 没有读到环境变量 {}。".format(ENV_NAME))
        print("       PowerShell：$env:{0}='你的密钥'; python tools\\seal_kauth_secret.py".format(ENV_NAME))
        return 1
    if len(secret) < 16:
        # SDK 用前 16 字节补齐/截断做 AES-128 密钥（kauth.py::__aes_encrypt），
        # 短于 16 位会被补 0，和后台配的密钥对不上，这里直接拦住。
        print("[fail] 密钥长度 {} < 16，与 SDK 的 AES-128 取键方式不一致。".format(len(secret)))
        return 1

    payload = secret.encode("utf-8")
    mask = secrets.token_bytes(16)
    sealed = base64.b64encode(_xor(payload, mask)).decode("ascii")
    TARGET.write_text(
        TEMPLATE.format(mask=mask, sealed=sealed, length=len(payload)),
        encoding="utf-8",
    )
    print("[ok] 已写入 {}（密钥长度 {}，未回显）".format(TARGET, len(payload)))
    print("[next] 源码运行直接生效；打包前同样先生成一次，build.spec 会自动收集该模块。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
