"""把明文选择器表按期加密成 src/dyops/selector_tables.py。

用法（在项目根目录）：

    python tools/build_selector_tables.py                    # 生成未来 60 期
    python tools/build_selector_tables.py --weeks 80
    python tools/build_selector_tables.py --start 2970       # 指定起始期号

## 为什么按期打包

本地密文一次打包内置未来 N 期，每期一把独立随机密钥；Kauth 远程变量
``dyops.key2`` 只下发**当期**（和下一期）的密钥。于是：

- 抓一次包只能解当期，下周必须重新取；
- 卡密停了，后续各期全部解不开，功能「点了没反应」；
- 服务端按下发时刻决定给哪一期，客户端改本地时间拿不到未来的密钥。

期号 = ``int(时间戳 / 604800)``，纯粹是序号，不参与任何加密运算，
只用于生成密钥清单和日志定位。

## 跑完这个脚本要做什么

脚本会把每期的密钥写成 ``build_out/selector_keys.txt``，一行一期：

    2970,3f2a...（64 位十六进制）
    2971,8c11...

把**当期和下一期**这两行（去掉期号，只留逗号后的密钥，两把用英文逗号连起来）
填进 Kauth 后台远程变量 ``dyops.key2``。每周更新一次即可。

本脚本不进打包产物，只在发布机上跑。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "dyops" / "selector_tables_src.py"
OUT = ROOT / "src" / "dyops" / "selector_tables.py"
KEY_LIST = ROOT / "build_out" / "selector_keys.txt"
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

PERIOD_SECONDS = 604800


def period_of(timestamp: float) -> int:
    return int(float(timestamp) // PERIOD_SECONDS)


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


def key_from_hex(raw: str) -> bytes:
    """与 selector_keys._normalize_key 完全一致：64 位十六进制再 SHA-256。"""
    return hashlib.sha256(bytes.fromhex(raw)).digest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weeks", type=int, default=60, help="生成多少期（默认 60，约 14 个月）")
    parser.add_argument("--start", type=int, default=0, help="起始期号，默认按当前时间算")
    parser.add_argument("--key", default="", help="只跑单期时指定固定密钥（老模式）")
    args = parser.parse_args()

    weeks = max(1, min(int(args.weeks), 260))
    start = int(args.start) or period_of(time.time())

    tables = load_source()
    for kind in KINDS:
        rows = tables.get(kind) or {}
        dropped = [alias for alias in rows if alias in REMOTE_ALIASES]
        for alias in dropped:
            rows.pop(alias, None)
        tables[kind] = rows
        if dropped:
            print("{:<16} 剔除远程关键项 {} 条".format(kind, len(dropped)))

    if args.key:
        if len(args.key.strip()) != 64:
            print("密钥必须是 64 位十六进制")
            return 2
        plan = [(start, args.key.strip())]
    else:
        plan = [(start + i, secrets.token_hex(32)) for i in range(weeks)]

    blocks = []
    total = 0
    for period, key_hex in plan:
        key = key_from_hex(key_hex)
        group = []
        for kind in KINDS:
            rows = tables.get(kind) or {}
            if not rows:
                continue
            blob = encrypt(rows, key)
            group.append('        "{}": "{}",'.format(kind.lower(), blob))
            total += len(rows)
        if not group:
            continue
        blocks.append(
            "    {}: {{\n{}\n    }},".format(period, "\n".join(group))
        )
        print("期 {:>6}  密钥 {}…  三表 {} 条".format(period, key_hex[:8], len(tables.get("PRIVATE_MESSAGE") or {})))

    header = [
        '"""选择器密文表 —— 由 tools/build_selector_tables.py 生成，请勿手改。',
        "",
        "PERIODS: 期号 → 该期三张表的密文。每期一把独立密钥，Kauth 远程变量",
        "dyops.key2 只下发当期（和下一期）的密钥，拿不到当期密钥就解不开当期表，",
        "查表结果全为 [data-dyops-unavailable]，页面元素定位全部落空。",
        '"""',
        "from __future__ import annotations",
        "",
        "PERIODS = {",
    ]
    footer = [
        "}",
        "",
        "# 打包时的起始期，仅供排查「包有多旧」",
        "FIRST_PERIOD = {}".format(plan[0][0]),
        "LAST_PERIOD = {}".format(plan[-1][0]),
        "",
    ]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(header + blocks + footer), encoding="utf-8")

    KEY_LIST.parent.mkdir(parents=True, exist_ok=True)
    KEY_LIST.write_text(
        "# 期号,密钥（每周把「当期」和「下一期」两把填进远程变量 dyops.key2）\n"
        + "\n".join("{},{}".format(p, k) for p, k in plan)
        + "\n",
        encoding="utf-8",
    )

    print("\n已写入 {}（{} 期，共 {} 条选择器，{:.0f} KB）".format(
        OUT, len(plan), total, OUT.stat().st_size / 1024
    ))
    print("密钥清单：{}".format(KEY_LIST))
    print("\n下一步：把第 {} 期和第 {} 期的密钥填进后台远程变量 dyops.key2，"
          "格式如  {} , {}".format(plan[0][0], plan[min(1, len(plan) - 1)][0],
                                    plan[0][1], plan[min(1, len(plan) - 1)][1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
