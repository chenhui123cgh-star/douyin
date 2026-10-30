"""真机账号健康体检：判断「采集 0 条」是账号侧问题还是客户端问题。

对每个账号在**同一个设备档案**下依次打开：首页（推荐）、搜索页（多个关键词）、
自己的主页，并记录：

- 首页 / 搜索页 是否出现验证（challenge）
- 搜索接口的 HTTP 状态、响应体顶层 status_code / status_msg、data 条数
- 页面正文长度（判断是不是空壳）

用法：
    python tests/live_account_health.py --accounts 胖子与瘦子,云旅国际机票 --rounds 2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from playwright.sync_api import sync_playwright  # noqa: E402

from dyops.browser import (  # noqa: E402
    DOUYIN_ORIGIN,
    EdgeBrowserService,
    SearchResponseCollector,
    page_needs_human,
    keyword_search_url,
)
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402


def summarize_search(response, sink: dict) -> None:
    """只记结构指标，不落聊天/正文。"""
    try:
        status = int(response.status)
    except Exception:
        return
    sink["status"] = status
    try:
        payload = response.json()
    except Exception:
        sink["decode"] = "failed"
        try:
            sink["size"] = len(response.body())
        except Exception:
            pass
        return
    if not isinstance(payload, dict):
        sink["shape"] = type(payload).__name__
        return
    for key in ("status_code", "status_msg", "has_more", "cursor"):
        if key in payload:
            sink[key] = payload[key]
    data = payload.get("data")
    if isinstance(data, list):
        sink["data_len"] = len(data)
    elif isinstance(data, dict):
        for key in ("data", "aweme_list", "item_list"):
            value = data.get(key)
            if isinstance(value, list):
                sink["data_len"] = len(value)
                break
        else:
            sink["data_keys"] = list(data.keys())[:8]


def probe_account(service, account, keywords, round_index, shots: Path):
    state = CredentialStore().decrypt_json(account.encrypted_storage_state)
    report = {"round": round_index, "account": account.display_name}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**service.launch_options(service.require_edge(), True))
        try:
            context = service._new_context(browser, state, account_id=account.id)
            page = context.new_page()
            page.set_default_timeout(6000)

            # ---------- 1. 首页 ----------
            home = {"url": "", "title": "", "body_len": 0, "challenge": False, "recommend": 0}
            feed_hits = {"n": 0}

            def on_feed(response):
                if "/aweme/v1/web/tab/feed/" in response.url:
                    feed_hits["n"] += 1

            page.on("response", on_feed)
            page.goto(DOUYIN_ORIGIN + "/", wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(6000)
            home["url"] = page.url[:120]
            try:
                home["title"] = page.title()[:60]
            except Exception:
                pass
            try:
                home["body_len"] = len(page.locator("body").inner_text(timeout=3000).strip())
            except Exception:
                pass
            home["challenge"] = page_needs_human(page)
            home["recommend"] = feed_hits["n"]
            report["home"] = home
            page.remove_listener("response", on_feed)

            # ---------- 2. 搜索页（多个关键词） ----------
            searches = []
            for keyword in keywords:
                collector = SearchResponseCollector()
                raw = {}
                seen = []
                page.on("response", collector.observe)

                def on_raw(response, raw=raw, seen=seen):
                    if "/aweme/v1/web/search/" in response.url or "/aweme/v1/web/general/search/" in response.url:
                        seen.append(response.url[:90])
                        summarize_search(response, raw)

                page.on("response", on_raw)
                try:
                    page.goto(keyword_search_url(keyword), wait_until="domcontentloaded", timeout=40000)
                except Exception as error:
                    searches.append({"keyword": keyword, "goto_error": str(error).splitlines()[0][:100]})
                    page.remove_listener("response", collector.observe)
                    page.remove_listener("response", on_raw)
                    continue
                page.wait_for_timeout(8000)
                body_len = 0
                try:
                    body_len = len(page.locator("body").inner_text(timeout=3000).strip())
                except Exception:
                    pass
                item = {
                    "keyword": keyword,
                    "url": page.url[:100],
                    "body_len": body_len,
                    "challenge": page_needs_human(page),
                    "search_seen": collector.search_response_seen,
                    "http": collector.http_statuses[-3:],
                    "empty": collector.empty_response,
                    "rate_limit": collector.rate_limit_detected,
                    "decode_failed": collector.decode_failed,
                    "batches": [len(b) for b in collector.batches],
                    "raw": raw,
                    "endpoints": seen[-3:],
                }
                searches.append(item)
                try:
                    page.screenshot(path=str(shots / "health-{}-{}-{}.png".format(
                        account.id[:6], round_index, keyword
                    )))
                except Exception:
                    pass
                page.remove_listener("response", collector.observe)
                page.remove_listener("response", on_raw)
                page.wait_for_timeout(2000)
            report["searches"] = searches

            # ---------- 3. 自己的主页 ----------
            profile = {}
            page.goto(DOUYIN_ORIGIN + "/user/self", wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(4000)
            try:
                profile["url"] = page.url[:110]
                profile["body_len"] = len(page.locator("body").inner_text(timeout=3000).strip())
                profile["login_visible"] = bool(page.get_by_role("button", name="登录", exact=True).count())
            except Exception:
                pass
            report["profile"] = profile
            report["cookies"] = len(context.cookies())
            context.close()
        finally:
            if browser.is_connected():
                browser.close()
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--accounts", default="胖子与瘦子,云旅国际机票")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--keywords", default="风景,美食")
    parser.add_argument("--gap", type=float, default=15.0, help="账号之间的间隔秒数")
    args = parser.parse_args()

    names = [n.strip() for n in args.accounts.split(",") if n.strip()]
    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    config = AppConfig()
    database = Database(config.database_path)
    database.initialize()
    service = EdgeBrowserService(config)
    shots = Path(config.database_path).parent / "diagnostics"
    shots.mkdir(parents=True, exist_ok=True)

    accounts = []
    for name in names:
        found = [a for a in database.list_accounts() if name in (a.display_name or "")]
        if not found:
            print("找不到账号：", name)
            continue
        accounts.append(found[0])

    reports = []
    for round_index in range(1, args.rounds + 1):
        for account in accounts:
            print("=" * 70)
            print("第 {} 轮 / {}（{}）".format(round_index, account.display_name, account.session_status))
            try:
                report = probe_account(service, account, keywords, round_index, shots)
            except Exception as error:
                print("  探测失败：", str(error).splitlines()[0][:160])
                continue
            reports.append(report)
            home = report.get("home", {})
            print("  首页   body={} 推荐接口={} 验证={} title={}".format(
                home.get("body_len"), home.get("recommend"), home.get("challenge"), home.get("title")))
            for item in report.get("searches", []):
                print("  搜索[{}] body={} 验证={} 接口={} 状态={} 批次={} 空={} 限流={}".format(
                    item.get("keyword"), item.get("body_len"), item.get("challenge"),
                    item.get("search_seen"), item.get("http"), item.get("batches"),
                    item.get("empty"), item.get("rate_limit")))
                if item.get("raw"):
                    print("        回执：{}".format(json.dumps(item["raw"], ensure_ascii=False)[:200]))
            prof = report.get("profile", {})
            print("  主页   body={} 登录按钮={}".format(prof.get("body_len"), prof.get("login_visible")))
            time.sleep(args.gap)

    out = shots / "account-health.json"
    out.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n明细已写入：", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
