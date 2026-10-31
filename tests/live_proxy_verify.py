"""验证代理是否真的作用到浏览器（对照实验）。

思路：直连能打开抖音；把全局代理设成一个必然拒连的地址（127.0.0.1:9）后，
浏览器导航应该失败 —— 说明代理参数确实传给了 Chromium；复位后又能打开。

跑法：python tests/live_proxy_verify.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from playwright.sync_api import sync_playwright  # noqa: E402

from dyops.browser import DOUYIN_ORIGIN, EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402

TARGET = DOUYIN_ORIGIN + "/"  # 首页


def probe(service, storage, account_id, label):
    """开一个新 context 访问首页，返回 (是否成功, 结果说明)。"""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            **service.launch_options(service.require_edge(), True)
        )
        try:
            context = service._new_context(browser, storage, account_id=account_id)
            page = context.new_page()
            try:
                page.goto(TARGET, wait_until="commit", timeout=25000)
            except Exception as error:  # noqa: BLE001 - 就是要看它失败
                return False, str(error).splitlines()[0][:120]
            # 首页 commit 之后还会自己跳一次（推荐流），evaluate 太早会撞上
            # "Execution context was destroyed"——这里等一下并重试。
            body_len = 0
            for _ in range(5):
                try:
                    page.wait_for_timeout(1200)
                    body_len = page.evaluate(
                        "document.body ? document.body.innerText.length : 0"
                    )
                    break
                except Exception:  # noqa: BLE001 - 导航中，等下一轮
                    continue
            return True, "页面正文 {} 字符".format(body_len)
        finally:
            browser.close()


def main():
    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    service = EdgeBrowserService(config)
    service.set_proxy_provider(lambda account_id="": db.resolve_proxy_for_account(account_id))

    account = next((a for a in db.list_accounts() if a.session_status == "valid"), None)
    if account is None:
        raise SystemExit("没有 valid 账号，跳过")
    storage = CredentialStore().decrypt_json(account.encrypted_storage_state)
    print("测试账号：", account.display_name)

    original_global = db.global_proxy()
    original_account = account.proxy
    print("原全局代理 =", repr(original_global), "| 原账号代理 =", repr(original_account))

    try:
        db.set_global_proxy("")
        db.set_account_proxy(account.id, "")
        print("\n[1] 不设代理：", probe(service, storage, account.id, "no-proxy"))

        db.set_global_proxy("127.0.0.1:9")
        print("[2] 全局代理 127.0.0.1:9（必然拒连）：", probe(service, storage, account.id, "bad-proxy"))

        db.set_account_proxy(account.id, "direct")
        print("[3] 账号设为「不使用代理」覆盖全局：", probe(service, storage, account.id, "direct"))

        db.set_account_proxy(account.id, "127.0.0.1:9")
        db.set_global_proxy("")
        print("[4] 仅账号级代理 127.0.0.1:9：", probe(service, storage, account.id, "account-proxy"))
    finally:
        db.set_global_proxy(original_global)
        db.set_account_proxy(account.id, original_account)
        print("\n已复位：全局 =", repr(db.global_proxy()), "| 账号 =", repr(account.proxy))


if __name__ == "__main__":
    main()
