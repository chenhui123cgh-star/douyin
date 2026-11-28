"""把 Kauth 远程变量 dyops.key2 更新为「当期 + 下期」两把密钥。

每周跑一次即可（建议周一）。不跑会怎样：服务端一直发上期密钥，到了新的一期，
所有客户端都解不开当期密文，表现为「点了没反应」。

用法（项目根目录）：
    python tools/rotate_remote_key.py            # 更新时间（幂等，值没变就不动）
    python tools/rotate_remote_key.py --dry-run  # 只打印会写什么，不动后台
    python tools/rotate_remote_key.py --offset 1 # 模拟「下周」的期号，自测用

前提：
1. 本机跑过 tools/build_selector_tables.py，build_out/selector_keys.txt 还在；
2. Edge 已登录 Kauth 商户后台（脚本复制 profile 副本进后台，不动正在用的浏览器）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY_LIST = ROOT / "build_out" / "selector_keys.txt"
PERIOD_SECONDS = 604800
VAR_KEY = "dyops.key2"
VAR_URL = "https://kauth.cn/merchantv2/remoteFeatures/remoteVariable"

EDGE_PROFILE = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data"
WORK_PROFILE = Path(os.environ.get("TEMP", r"C:\Windows\Temp")) / "dyops_admin_profile"

PROFILE_ITEMS = [
    "Local State",
    "Default/Network/Cookies",
    "Default/Cookies",
    "Default/Preferences",
    "Default/Secure Preferences",
    "Default/Login Data",
    "Default/Local Storage",
]


def current_period(offset: int = 0) -> int:
    return int(time.time() // PERIOD_SECONDS) + int(offset)


def load_plan() -> dict:
    if not KEY_LIST.exists():
        raise SystemExit(
            "找不到 {}。先跑 python tools\\build_selector_tables.py --weeks 60".format(KEY_LIST)
        )
    plan = {}
    for line in KEY_LIST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            period, key = line.split(",")
            plan[int(period)] = key.strip()
        except ValueError:
            continue
    return plan


def build_value(plan: dict, offset: int = 0) -> str:
    now = current_period(offset)
    available = sorted(p for p in plan if p >= now)
    if not available:
        raise SystemExit(
            "包里已经没有第 {} 期及以后的密文了（最大 {}）。"
            "该重新生成密文并重新打包发版。".format(now, max(plan))
        )
    picks = available[:2]
    if picks[0] > now + 1:
        print("[警告] 本地清单从第 {} 期开始，比当前第 {} 期新——说明这个包还没发布？"
              .format(picks[0], now))
    return ",".join("{}|{}".format(p, plan[p]) for p in picks)


def stage_profile() -> None:
    """复制 Edge profile 副本（不动正在用的浏览器数据）。"""
    if WORK_PROFILE.exists():
        return
    WORK_PROFILE.mkdir(parents=True, exist_ok=True)
    for rel in PROFILE_ITEMS:
        src = EDGE_PROFILE / rel
        dst = WORK_PROFILE / rel
        try:
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            elif src.is_dir():
                shutil.copytree(src, dst)
        except Exception as exc:  # noqa: BLE001 - 单个文件失败不致命
            print("跳过 {}: {}".format(rel, exc))


def push_to_admin(value: str) -> bool:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(WORK_PROFILE), channel="msedge", headless=True,
            args=["--no-first-run", "--no-default-browser-check"],
            viewport={"width": 1600, "height": 1000},
        )
        page = ctx.new_page()
        page.goto(VAR_URL, wait_until="networkidle", timeout=60000)
        time.sleep(2)

        row = None
        rows = page.locator("tr")
        for i in range(rows.count()):
            try:
                if VAR_KEY in rows.nth(i).inner_text():
                    row = rows.nth(i)
                    break
            except Exception:
                continue
        if row is None:
            print("后台没找到变量 {}，可能需要先在后台建一个".format(VAR_KEY))
            ctx.close()
            return False

        row.locator("button:has-text('编辑'), a:has-text('编辑'), span:has-text('编辑')").first.click(timeout=8000)
        time.sleep(2)
        drawer = page.locator(".t-drawer").last
        area = drawer.locator("textarea").first
        before = area.input_value().strip()
        if before == value:
            print("后台当前值已经是最新的，不动")
            ctx.close()
            return True

        print("后台原值：", before)
        print("准备写入：", value)
        area.fill(value)
        time.sleep(0.5)
        for i in range(drawer.locator("button").count()):
            b = drawer.locator("button").nth(i)
            try:
                if b.is_visible() and b.inner_text().strip() == "确定":
                    b.click(timeout=8000)
                    break
            except Exception:
                continue
        time.sleep(3)

        body = page.inner_text("body")
        idx = body.find(VAR_KEY)
        snippet = body[max(0, idx): idx + 220].replace("\n", " | ") if idx >= 0 else "(没找到)"
        print("写入后列表：", snippet)
        ok = value.split(",")[0] in snippet
        ctx.close()
        return ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--offset", type=int, default=0, help="模拟第 N 周之后（自测）")
    args = parser.parse_args()

    plan = load_plan()
    value = build_value(plan, args.offset)
    print("本地清单共 {} 期，当前期号 {}（模拟偏移 {}）".format(
        len(plan), current_period(args.offset), args.offset))
    print("应写入 {}: {}".format(VAR_KEY, value))

    if args.dry_run:
        return 0

    stage_profile()
    ok = push_to_admin(value)
    print("[OK] 更新成功" if ok else "[FAIL] 更新失败，请手动检查后台")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
