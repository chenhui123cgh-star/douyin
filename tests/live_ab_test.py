"""真实 A/B：验证拖动距离基准差。

现状 end_x = 滑块中心 + 缺口中心，而滑块初始左边缘与背景左边缘对齐，
所以每次都多拖了「半个滑块宽」（约 34px）。本脚本对同一套触发流程
分别按 raw（现状）与 corrected（减去半个滑块宽）拖动，统计真实通过率。

用法：python tests/live_ab_test.py raw 8 / corrected 8
"""

from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from playwright.sync_api import sync_playwright  # noqa: E402

from dyops import auto_verify  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402

SHOTS = ROOT / ".workbuddy" / "captcha_shots"
SHOTS.mkdir(parents=True, exist_ok=True)

URLS = [
    "https://www.douyin.com/search/%E7%BE%8E%E9%A3%9F",
    "https://www.douyin.com/video/7412345678901234567",
    "https://www.douyin.com/user/MS4wLjABAAAA",
]


def strict_solved(page, times: int = 5, gap: float = 1.0) -> bool:
    """严格判定：连续 times 次都检测不到验证容器，且页面确实有内容。"""
    for _ in range(times):
        time.sleep(gap)
        if auto_verify._locate_verify_frame(page) is not None:
            return False
    try:
        return len(page.locator("body").inner_text(timeout=1500).strip()) > 80
    except Exception:
        return False


def attempt(page, mode: str) -> dict:
    info = auto_verify._locate_verify_frame(page)
    if info is None:
        return {"skipped": True}
    frame = info[0]
    parts = auto_verify._find_slider_parts(frame)
    if parts is None:
        return {"skipped": True, "why": "no slider parts"}
    bg, handle, _c = parts
    gap_x = auto_verify._locate_gap_x(page, bg, handle, lambda s: None)
    if gap_x is None:
        return {"skipped": True, "why": "gap none"}
    start = auto_verify._handle_center(handle)
    if start is None:
        return {"skipped": True, "why": "handle none"}
    box = handle.bounding_box() or {}
    half = float(box.get("width", 0)) / 2.0
    if mode == "random":
        distance = random.uniform(20, 300)
    elif mode == "corrected":
        distance = gap_x - half
    else:
        distance = gap_x
    if distance < 2:
        distance = 2.0
    auto_verify._drag_slider(page, start[0], start[0] + distance, start[1], lambda s: None)
    solved = strict_solved(page)
    return {"gap": round(gap_x, 1), "half": round(half, 1), "drag": round(distance, 1), "solved": solved}


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "raw"
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 6

    cfg = AppConfig()
    service = EdgeBrowserService(cfg)
    exe = service.browser_executable()
    results = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(**service.launch_options(exe, True))
        try:
            # 用裸 context（不覆盖 UA）刻意触发滑块：这是实测能稳定弹出的姿态
            ctx = br.new_context(locale="zh-CN", viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            hits = 0
            tries = 0
            while hits < rounds and tries < rounds * 4:
                tries += 1
                try:
                    page.goto(URLS[tries % len(URLS)], wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    continue
                time.sleep(1.5)
                # 滚动交互是实测的触发关键：只 goto 不滚动几乎不会弹滑块
                try:
                    for _ in range(4):
                        page.mouse.wheel(0, 700)
                        time.sleep(0.35)
                except Exception:
                    pass
                if auto_verify._locate_verify_frame(page) is None:
                    continue
                if auto_verify._find_slider_parts(auto_verify._locate_verify_frame(page)[0]) is None:
                    continue
                hits += 1
                ts = int(time.time())
                try:
                    page.screenshot(path=str(SHOTS / f"ab_{mode}_{ts}.png"))
                except Exception:
                    pass
                r = attempt(page, mode)
                r["mode"] = mode
                r["idx"] = hits
                results.append(r)
                print(mode, hits, r, flush=True)
            ctx.close()
        finally:
            br.close()

    ok = sum(1 for r in results if r.get("solved"))
    print(f"\n{mode}: {ok}/{len(results)} 通过")
    out = ROOT / ".workbuddy" / f"ab_{mode}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
