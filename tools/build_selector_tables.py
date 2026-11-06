"""把明文选择器表加密成 src/dyops/selector_tables.py。

用法（在项目根目录）：

    set DYOPS_KEY=<64 位十六进制>
    python tools/build_selector_tables.py

或者：

    python tools/build_selector_tables.py --key <64 位十六进制>

这个 `DYOPS_KEY` 必须和 Kauth 后台远程变量 `dyops.key` 的值完全一致，
否则客户端解不开，所有浏览器任务都会「找不到元素」。

密钥怎么生成：随便 64 位十六进制，例如
    python -c "import secrets;print(secrets.token_hex(32))"
生成后：① 填进后台远程变量 `dyops.key`；② 用它跑本脚本；③ 重新打包。

本脚本不进打包产物，只在发布机上跑。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "dyops" / "selector_tables_src.py"
OUT = ROOT / "src" / "dyops" / "selector_tables.py"
KINDS = ("PRIVATE_MESSAGE", "COLLECT", "NURTURE")

# 与 src/dyops/selector_keys.py 的 REMOTE_ALIASES 保持一致。
# 这些关键项不进打包密文，改由远程函数 dyops_selectors_v1 下发。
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


def load_source() -> dict:
    spec = importlib.util.spec_from_file_location("selector_tables_src", SRC)
    if spec is None or spec.loader is None:
        raise SystemExit("读不到 {}".format(SRC))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {kind: dict(getattr(module, kind, {}) or {}) for kind in KINDS}


def encrypt(rows: dict, key: bytes) -> str:
    from Crypto.Cipher import AES

    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
    nonce = secrets.token_bytes(12)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(payload)
    return base64.b64encode(nonce + tag + ciphertext).decode("ascii")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", default=os.environ.get("DYOPS_KEY", ""))
    args = parser.parse_args()

    raw = (args.key or "").strip()
    if len(raw) != 64:
        print("密钥必须是 64 位十六进制，当前长度 {}".format(len(raw)))
        return 2
    try:
        key = hashlib.sha256(bytes.fromhex(raw)).digest()
    except ValueError:
        print("密钥里有非十六进制字符")
        return 2

    tables = load_source()
    for kind in KINDS:
        rows = tables.get(kind) or {}
        dropped = [alias for alias in rows if alias in REMOTE_ALIASES]
        for alias in dropped:
            rows.pop(alias, None)
        tables[kind] = rows
        if dropped:
            print("{:<16} 剔除远程关键项 {} 条".format(kind, len(dropped)))
    lines = [
        '"""选择器密文表 —— 由 tools/build_selector_tables.py 生成，请勿手改。',
        "",
        "解开它需要远程变量 dyops.key 提供的密钥；拿不到就是空表，",
        "查表结果全为 [data-dyops-unavailable]，页面元素定位会全部落空。",
        '"""',
        "from __future__ import annotations",
        "",
    ]
    total = 0
    for kind in KINDS:
        rows = tables.get(kind) or {}
        if not rows:
            lines.append('{} = ""'.format(kind))
            print("{:<16} 未配置，跳过".format(kind))
            continue
        blob = encrypt(rows, key)
        lines.append('{} = "{}"'.format(kind, blob))
        total += len(rows)
        print("{:<16} {} 条 -> 密文 {} 字节".format(kind, len(rows), len(blob)))

    lines.append("")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n已写入 {}（共 {} 条选择器）".format(OUT, total))
    print("别忘了把同一把密钥填到后台远程变量 dyops.key。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
