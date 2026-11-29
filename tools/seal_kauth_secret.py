# -*- coding: utf-8 -*-
"""把商户密钥、接口域名、程序 ID 密封成代码模块，让源码里不再出现明文。

用法（Windows PowerShell）：

    # 全新生成（三个都给最干净）
    $env:DYOPS_KAUTH_SECRET='你的商户密钥'
    $env:DYOPS_KAUTH_DOMAIN='https://api.xxx.cn'
    $env:DYOPS_KAUTH_PROGRAM_ID='2114227220760637442'
    python tools\\seal_kauth_secret.py

    # 已经有了只有 secret 的旧模块，补上域名和 ID（不需要知道密钥明文）
    python tools\\seal_kauth_secret.py --upgrade

    # 只验证现有模块能否还原
    python tools\\seal_kauth_secret.py --check

生成 ``src/dyops/_kauth_secret.py``（已被 .gitignore 排除，不进仓库）。
任何一条的值都不会被打印或写进日志，只回显长度。

## 强度边界（别高估）

这是混淆，不是加密边界。运行时这些值必然以明文存在于进程内存，所以它只能
提高「静态检索源码 / 字符串表 / 抓包前先看代码」的成本，挡不住动态 dump。
而且 **TLS 握手里的 SNI 会把域名暴露给中间人**——要真正隐藏对接的是哪家验证，
只能自建中转，那要额外服务器和证书。

要彻底解决「客户端里没有秘密」，必须把秘密留在服务端，客户端只拿服务端签发的
短期凭证。这个项目已经对「卡密到期时间」这么做了（见 server_voucher.py）。
"""
from __future__ import annotations

import base64
import os
import secrets
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET = PROJECT_ROOT / "src" / "dyops" / "_kauth_secret.py"

ENV_SECRET = "DYOPS_KAUTH_SECRET"
ENV_DOMAIN = "DYOPS_KAUTH_DOMAIN"
ENV_PROGRAM_ID = "DYOPS_KAUTH_PROGRAM_ID"
ENV_PUBLIC_KEY = "DYOPS_KAUTH_PUBLIC_KEY"

TEMPLATE = '''# -*- coding: utf-8 -*-
"""由 tools/seal_kauth_secret.py 生成，不要手改，也不要提交（.gitignore 已排除）。"""

import base64

# name -> (mask, sealed_b64, length)
_ENTRIES = {entries}


def names():
    return tuple(_ENTRIES)


def reveal(name: str = "secret") -> str:
    """还原指定条目。失败抛异常，由调用方退回默认值。"""
    try:
        mask, sealed, length = _ENTRIES[name]
    except KeyError:
        raise ValueError("没有该条目: " + str(name))
    raw = base64.b64decode(sealed)
    if len(raw) != length or not mask:
        raise ValueError("密封数据长度异常")
    plain = bytes(byte ^ mask[index % len(mask)] for index, byte in enumerate(raw))
    return plain.decode("utf-8")
'''


def _xor(data: bytes, mask: bytes) -> bytes:
    return bytes(byte ^ mask[index % len(mask)] for index, byte in enumerate(data))


def _seal(value: str):
    payload = value.encode("utf-8")
    mask = secrets.token_bytes(16)
    return (mask, base64.b64encode(_xor(payload, mask)).decode("ascii"), len(payload))


def _write(entries: dict) -> None:
    body = "{\n"
    for name, (mask, sealed, length) in entries.items():
        body += "    {!r}: ({!r}, {!r}, {}),\n".format(name, mask, sealed, length)
    body += "}"
    TARGET.write_text(TEMPLATE.format(entries=body), encoding="utf-8")


def _existing() -> dict:
    """读现有模块，把一个条目也不丢地取回来（兼容只有 secret 的旧格式）。"""
    sys.path.insert(0, str(PROJECT_ROOT / "src"))
    try:
        from dyops import _kauth_secret as mod
    except Exception as error:  # noqa: BLE001
        print("[info] 没有现成密封模块（{}）".format(error))
        return {}
    values = {}
    names_fn = getattr(mod, "names", None)
    if callable(names_fn):
        for name in names_fn():
            try:
                values[name] = mod.reveal(name)
            except Exception:  # noqa: BLE001 - 坏条目跳过
                continue
    else:
        # 旧模板：只有一个 reveal()
        try:
            values["secret"] = mod.reveal()
        except Exception:  # noqa: BLE001
            pass
    return values


def _check() -> int:
    values = _existing()
    if not values:
        print("[fail] 没有可用的密封模块")
        return 1
    for name in sorted(values):
        print("[ok] {} 可还原，长度 {}".format(name, len(values[name])))
    return 0


def _upgrade(extra: dict) -> int:
    values = _existing()
    if not values:
        print("[fail] 没有现成模块可升级，请用环境变量全新生成")
        return 1
    values.update({k: v for k, v in extra.items() if v})
    _write({name: _seal(value) for name, value in values.items()})
    print("[ok] 已升级 {}，条目：{}".format(TARGET, ", ".join(sorted(values))))
    return 0


def main(argv) -> int:
    if "--check" in argv:
        return _check()

    secret = os.environ.get(ENV_SECRET, "").strip()
    domain = os.environ.get(ENV_DOMAIN, "").strip()
    program_id = os.environ.get(ENV_PROGRAM_ID, "").strip()
    public_key = os.environ.get(ENV_PUBLIC_KEY, "").strip()

    if "--upgrade" in argv:
        return _upgrade({
            "secret": secret,
            "domain": domain,
            "program_id": program_id,
            "public_key": public_key,
        })

    if not secret:
        print("[fail] 没有读到环境变量 {}。".format(ENV_SECRET))
        print("       PowerShell：$env:{0}='你的密钥'; python tools\\seal_kauth_secret.py".format(ENV_SECRET))
        print("       已有旧模块只想补域名/ID：python tools\\seal_kauth_secret.py --upgrade")
        return 1
    if len(secret) < 16:
        # SDK 用前 16 字节补齐/截断做 AES-128 密钥（kauth.py::__aes_encrypt），
        # 短于 16 位会被补 0，和后台配的密钥对不上，这里直接拦住。
        print("[fail] 密钥长度 {} < 16，与 SDK 的 AES-128 取键方式不一致。".format(len(secret)))
        return 1

    entries = {"secret": secret}
    if domain:
        entries["domain"] = domain
    if program_id:
        entries["program_id"] = program_id
    if public_key:
        entries["public_key"] = public_key
    _write({name: _seal(value) for name, value in entries.items()})
    print("[ok] 已写入 {}（条目：{}，长度 {}，未回显内容）".format(
        TARGET, ", ".join(sorted(entries)), len(secret.encode("utf-8"))))
    if "domain" not in entries or "program_id" not in entries or "public_key" not in entries:
        print("[提醒] 没给 {} / {} / {}，客户端会退回源码里的默认值。建议一起密封。".format(
            ENV_DOMAIN, ENV_PROGRAM_ID, ENV_PUBLIC_KEY))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
