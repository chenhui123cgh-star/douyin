"""刻意触发抖音滑块验证码，取真实样本测自动识别。

打法：不用项目的 UA 覆盖、不隐藏 webdriver 的裸 context（这是最容易被拦的姿态），
再叠加滚动/切换等交互。一旦出现滑块就把背景图与滑块图存下来，
然后跑一次 solve_captcha 看真实通过情况。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from playwright.sync_api import sync_playwright  # noqa: E402

from dyops import auto_verify  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402

SHOT_DIR = ROOT / ".workbuddy" / "captcha_shots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

URLS = [
    "https://www.douyin.com/video/7412345678901234567",
    "https://www.douyin.com/search/%E7%BE%8E%E9%A3%9F",
    "https://www.douyin.com/user/MS4wLjABAAAA",
    "https://www.douyin.com/jingxuan",
]


def dump_parts(label: str, page) -> dict:
    info = auto_verify._locate_verify_frame(page)
    if info is None:
        return {"label": label, "hit": False}
    frame, how, url = info
    out = {"label": label, "hit": True, "how": how, "frame_url": url, "parts": False}
    try:
        page.screenshot(path=str(SHOT_DIR / f"trigger_{label}.png"))
    except Exception:
        pass
    parts = auto_verify._find_slider_parts(frame)
    if parts:
        bg, handle, _container = parts
        auto_verify._hide_handle(handle, True)
        try:
            (SHOT_DIR / f"real_bg_{label}.png").write_bytes(bg.screenshot())
            out["bg_box"] = bg.bounding_box()
        finally:
            auto_verify._hide_handle(handle, False)
        (SHOT_DIR / f"real_piece_{label}.png").write_bytes(handle.screenshot())
        out["parts"] = True
        out["piece_box"] = handle.bounding_box()
    logs = []
    outcome = auto_verify.solve_captcha(page, max_attempts=3, on_log=logs.append)
    out.update(
        solved=outcome.solved, reason=outcome.reason, attempts=outcome.attempts, logs=logs
    )
    return out


def main() -> int:
    cfg = AppConfig()
    service = EdgeBrowserService(cfg)
    exe = service.browser_executable()
    rows = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(**service.launch_options(exe, True))
        try:
            # 关键：裸 context —— 不覆盖 UA（会带 HeadlessChrome），不加反自动化脚本
            ctx = br.new_context(locale="zh-CN", viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            for round_index in range(3):
                for label, url in enumerate(URLS):
                    tag = f"r{round_index}u{label}"
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    except Exception as exc:
                        rows.append({"label": tag, "error": str(exc)[:100]})
                        continue
                    time.sleep(1.5)
                    try:
                        for _ in range(4):
                            page.mouse.wheel(0, 700)
                            time.sleep(0.35)
                    except Exception:
                        pass
                    row = dump_parts(tag, page)
                    row["ua"] = page.evaluate("() => navigator.userAgent")
                    rows.append(row)
                    print(tag, "hit=", row.get("hit"), row.get("how", ""), row.get("reason", ""))
                    if row.get("parts"):
                        print("  抓到真实滑块样本:", row.get("bg_box"), row.get("piece_box"))
            ctx.close()
        finally:
            br.close()
    out = ROOT / ".workbuddy" / "captcha_trigger.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("写入", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
