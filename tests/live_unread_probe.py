"""真机探测抖音私信列表的未读角标 DOM，定位「未读识别为 0」的根因。

用法：
    python tests/live_unread_probe.py --name 终成大业

会打开该账号的 /chat 页面，dump 出：
1. 会话行（data-e2e=conversation-item）里所有含 unread/未读 相关的元素及 className、innerText；
2. 现有扫描脚本 _build_scan_script 跑出来的结果；
3. 协议接口 get_conversation_list 的原始回执里未读相关字段。

不会发消息、不会改动数据。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from playwright.sync_api import sync_playwright

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.security import CredentialStore
from dyops.auto_reply_browser import CHAT_URL, _build_scan_script

DUMP_SCRIPT = r"""
(async () => {
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const ROW = "[data-e2e='conversation-item']";
  const result = [];
  // 展开陌生人消息
  for (let i = 0; i < 3; i++) {
    const box = document.querySelector("[class*='conversationStrangerBoxwrapper']");
    if (!box) break;
    const area = box.querySelector("[class*='rowArea2']") || box;
    try { area.click(); } catch (e) {}
    await sleep(1000);
    if (document.querySelector("[class*='conversationStrangerConversationList']")) break;
  }
  await sleep(500);
  const rows = document.querySelectorAll(ROW);
  result.push({ type: 'row-count', count: rows.length });
  rows.forEach((el, idx) => {
    // 行内所有可能带未读的元素
    const badges = [];
    el.querySelectorAll("*").forEach(node => {
      const cls = String(node.className || '');
      if (/unread|未读|count|badge|dot/i.test(cls) && !node.querySelectorAll("*").length) {
        badges.push({ cls, text: (node.innerText || '').trim(), tag: node.tagName });
      }
    });
    const titleEl = el.querySelector("[class~='conversationConversationItemtitle']");
    result.push({
      type: 'row',
      idx,
      name: titleEl ? (titleEl.innerText || '').trim() : '',
      html: el.outerHTML.slice(0, 3000),
      badges,
    });
  });
  return result;
})()
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="终成大业")
    parser.add_argument("--account-id", default="")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    config = AppConfig()
    database = Database(config.database_path)
    database.initialize()
    accounts = database.list_accounts()
    account = None
    for item in accounts:
        if args.account_id and item.id == args.account_id:
            account = item
            break
        if not args.account_id and args.name and args.name in (item.display_name or ""):
            account = item
            break
    if account is None:
        print("没找到账号:", args.name or args.account_id)
        print("现有账号:", [(a.display_name, a.session_status) for a in accounts])
        return 2

    print("账号:", account.display_name, "| 状态:", account.session_status)
    storage = CredentialStore().decrypt_json(account.encrypted_storage_state)
    service = EdgeBrowserService(config)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**service.launch_options(service.require_edge(), False))
        context = service._new_context(browser, storage, account_id=account.id)
        context.set_default_timeout(8000)
        page = context.new_page()
        page.goto(CHAT_URL, wait_until="commit", timeout=45000)
        page.wait_for_timeout(6000)

        print("\n===== URL:", page.url)
        print("\n===== 扫描脚本结果 =====")
        raw = page.evaluate(_build_scan_script(args.limit))
        rows = raw.get("rows") or []
        print("totalRows:", raw.get("totalRows"), "| expanded:", raw.get("expanded"))
        unread_count = sum(1 for r in rows if int(r.get("unread") or 0) > 0)
        print("会话数:", len(rows), "| 未读>0:", unread_count)
        for r in rows[:20]:
            print("  -", r.get("name"), "| unread=", r.get("unread"), "| snippet=", (r.get("snippet") or "")[:30])

        print("\n===== DOM 未读元素 dump =====")
        dump = page.evaluate(DUMP_SCRIPT)
        for entry in dump:
            if entry.get("type") == "row-count":
                print("行数:", entry.get("count"))
                continue
            name = entry.get("name")
            badges = entry.get("badges") or []
            if badges:
                print("  -", name, "->", json.dumps(badges, ensure_ascii=False))
        # 打印前几行完整 HTML 便于定位类名
        print("\n===== 前 3 行 HTML（截断） =====")
        for entry in dump:
            if entry.get("type") == "row" and entry.get("idx") in (0, 1, 2):
                print("--- 行", entry.get("idx"), entry.get("name"))
                print(entry.get("html", "")[:1500])
                print()

        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
