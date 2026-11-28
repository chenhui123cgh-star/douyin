"""把远程下发的关键选择器加密成 blob，供 Kauth 远程函数 ``dyops_selectors_v1`` 返回。

用法（项目根目录）：

    python tools/seal_remote_selectors.py            # 生成并打印 Lua 代码
    python tools/seal_remote_selectors.py --check    # 解回来核对内容

## 为什么加密

这几项（私信发送按钮、输入框、评论区域…）原来由远程函数直接返回明文 JSON。
抓一次包就永久拥有，比本地密文的暴露面更大——本地至少还有密钥挡着。

现在改成：远程函数只返回 ``{"v":2,"blob":"<base64>"}``，客户端拿 DLL 里
**内置的专用密钥**解开。抓包只能拿到密文，要解得先逆虚拟化过的 DLL。

## 密钥从哪来

``build_out/remote_slot.key``（64 位十六进制，不入库）。第一次跑
``python native/build_gate.py`` 时如果没有会自动生成，之后一直沿用。

**换这把密钥 = 重新加密 + 重新编译 DLL**，两者必须配套：
换完要把新的 Lua 代码贴回后台，再发一版新客户端。平时不用动它。

## 抖音改版时怎么办

改 ``selector_tables_src.py`` 里的值 → 重跑本脚本 → 把打印出的 Lua 贴回后台。
**不需要重新发版**，这是加密方案顺带带来的能力。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "dyops" / "selector_tables_src.py"
SLOT_KEY = ROOT / "build_out" / "remote_slot.key"
OUT_LUA = ROOT / "build_out" / "remote_selectors.lua"

# 与 selector_keys.REMOTE_ALIASES 保持一致
REMOTE_ALIASES = (
    "pm.send_btn",
    "pm.send_btn_svg",
    "pm.msg_input",
    "pm.editor",
    "pm.editor_textarea",
    "pm.editor_placeholder",
    "cl.comment_region",
)


def load_remote_rows() -> dict:
    spec = importlib.util.spec_from_file_location("selector_tables_src", SRC)
    if spec is None or spec.loader is None:
        raise SystemExit("读不到 {}".format(SRC))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = {}
    for kind in ("PRIVATE_MESSAGE", "COLLECT", "NURTURE"):
        table = getattr(module, kind, {}) or {}
        for alias in REMOTE_ALIASES:
            value = table.get(alias)
            if isinstance(value, str) and value.strip():
                rows[alias] = value
    return rows


def read_slot_key() -> bytes:
    if not SLOT_KEY.exists():
        raise SystemExit(
            "找不到 {}。先跑一次 python native/build_gate.py 让它生成。".format(SLOT_KEY)
        )
    text = SLOT_KEY.read_text(encoding="utf-8").strip()
    if len(text) != 64:
        raise SystemExit("{} 内容不是 64 位十六进制".format(SLOT_KEY))
    return bytes.fromhex(text)


def key_from_seed(seed: bytes) -> bytes:
    """与 C 侧一致：SHA256(32 字节种子)。"""
    return hashlib.sha256(seed).digest()


def encrypt(rows: dict, key: bytes) -> str:
    from Crypto.Cipher import AES

    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
    nonce = secrets.token_bytes(12)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(payload)
    return base64.b64encode(nonce + tag + ciphertext).decode("ascii")


def decrypt(blob_b64: str, key: bytes) -> dict:
    from Crypto.Cipher import AES

    raw = base64.b64decode(blob_b64)
    nonce, tag, ciphertext = raw[:12], raw[12:28], raw[28:]
    plain = AES.new(key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ciphertext, tag)
    return json.loads(plain.decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只校验：解回来与源文件对照")
    args = parser.parse_args()

    rows = load_remote_rows()
    if not rows:
        raise SystemExit("源文件里没有找到任何远程关键项，检查 {}".format(SRC))
    key = key_from_seed(read_slot_key())

    if args.check:
        if not OUT_LUA.exists():
            raise SystemExit("还没有生成过 {}".format(OUT_LUA))
        text = OUT_LUA.read_text(encoding="utf-8")
        marker = '"blob":"'
        start = text.find(marker)
        if start < 0:
            raise SystemExit("{} 里没有 blob 字段".format(OUT_LUA))
        start += len(marker)
        end = text.find('"', start)
        decoded = decrypt(text[start:end], key)
        if decoded == rows:
            print("校验通过：{} 项，解回来与源文件完全一致".format(len(rows)))
            for alias in REMOTE_ALIASES:
                print("  {:<24} {}".format(alias, decoded.get(alias, "<缺失>")[:60]))
            return 0
        raise SystemExit("校验失败：解出来的内容与源文件不一致")

    blob = encrypt(rows, key)
    lua = 'return \'{"v":2,"blob":"' + blob + '"}\''
    OUT_LUA.parent.mkdir(parents=True, exist_ok=True)
    OUT_LUA.write_text(lua + "\n", encoding="utf-8")

    print("已加密 {} 项，blob {} 字符".format(len(rows), len(blob)))
    print("已写入 {}".format(OUT_LUA))
    print("\n把下面这一行原样贴进后台远程函数 dyops_selectors_v1 的代码框：\n")
    print(lua)
    print("\n（代码框里不要加 --lua 以外的注释，整段就是这一行 return）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
