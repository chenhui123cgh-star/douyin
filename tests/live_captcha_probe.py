"""真实验证码探测：用随包内核访问抖音，观察是否触发滑块验证，并测量自动识别结果。

只做匿名访问，不使用任何账号登录态。

    env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy \
        /c/Users/HP/.workbuddy/binaries/python/envs/pwtest/Scripts/python.exe \
        tests/live_captcha_probe.py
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

TARGETS = [
    ("home", "https://www.douyin.com/"),
    ("jingxuan", "https://www.douyin.com/jingxuan"),
    ("search", "https://www.douyin.com/search/%E7%BE%8E%E9%A3%9F"),
]


def probe(label: str, page) -> dict:
    row = {
        "label": label,
        "url": page.url,
        "title": "",
        "captcha_frame": None,
        "text_head": "",
        "solved": None,
        "reason": "",
        "attempts": 0,
        "shot": "",
        "logs": [],
    }
    try:
        row["title"] = page.title()
    except Exception:
        pass
    try:
        row["text_head"] = page.locator("body").inner_text(timeout=1500)[:150]
    except Exception:
        pass

    frame_info = auto_verify._locate_verify_frame(page)
    if frame_info is None:
        return row
    frame, how, url = frame_info
    row["captcha_frame"] = f"{how}:{url}"
    shot = SHOT_DIR / f"{label}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(shot), full_page=False)
        row["shot"] = str(shot)
        # 单独把验证码背景图和滑块图存下来，供识别率测试复用
        parts = auto_verify._find_slider_parts(frame)
        if parts:
            bg, handle, _container = parts
            auto_verify._hide_handle(handle, True)
            try:
                (SHOT_DIR / f"{label}_bg.png").write_bytes(bg.screenshot())
            finally:
                auto_verify._hide_handle(handle, False)
            (SHOT_DIR / f"{label}_piece.png").write_bytes(handle.screenshot())
    except Exception as exc:
        row["logs"].append(f"截图失败: {exc}")

    outcome = auto_verify.solve_captcha(page, max_attempts=3, on_log=row["logs"].append)
    row["solved"] = outcome.solved
    row["reason"] = outcome.reason
    row["attempts"] = outcome.attempts
    return row


def main() -> int:
    cfg = AppConfig()
    service = EdgeBrowserService(cfg)
    exe = service.browser_executable()
    print("内核:", exe, "|", cfg.browser_source(), cfg.resolved_browser_kind())
    print("版本:", service.browser_version())

    rows = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(**service.launch_options(exe, True))
        try:
            context = service._new_context(br, None)
            page = context.new_page()
            for label, url in TARGETS:
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                except Exception as exc:
                    rows.append({"label": label, "url": url, "error": str(exc)[:150]})
                    continue
                time.sleep(2.5)
                row = probe(label, page)
                rows.append(row)
                print(
                    f'{label:10s} captcha={bool(row["captcha_frame"])} '
                    f'title={row["title"][:24]!r} reason={row["reason"]}'
                )

            print("\n-- 加压：连续 6 次快速访问搜索页 --")
            for index in range(6):
                try:
                    page.goto(
                        "https://www.douyin.com/search/%E7%BE%8E%E9%A3%9F",
                        wait_until="commit",
                        timeout=20000,
                    )
                except Exception:
                    pass
                time.sleep(0.8)
                row = probe(f"pressure{index}", page)
                rows.append(row)
                print(
                    f'pressure{index} captcha={bool(row["captcha_frame"])} '
                    f'solved={row["solved"]} reason={row["reason"]}'
                )
            context.close()
        finally:
            br.close()

    out = ROOT / ".workbuddy" / "captcha_probe.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n结果写入", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
