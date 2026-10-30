"""真机会话校验：用数据库里某个账号的登录态，真实打开抖音判断还活着没有。

用法：
    python tests/live_account_check.py --name 胖子与瘦子

会打印每一步进度（和界面上「校验选中」走的是同一条 validate_session），
并给出结论、当前 URL、账号资料。不会发消息、不会改动任何数据。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import threading

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import os

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.security import CredentialStore


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="胖子与瘦子")
    parser.add_argument("--account-id", default="")
    parser.add_argument("--visible", action="store_true")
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

    print("账号:", account.display_name, "| id:", account.id, "| 状态:", account.session_status)
    storage_state = CredentialStore().decrypt_json(account.encrypted_storage_state)
    print("浏览器环境目录:", config.browser_source())
    print("内核:", config.resolved_browser_executable(), "| 版本:", EdgeBrowserService(config).browser_version())
    print("设备档案:", EdgeBrowserService(config).profile_manager.device(account.id, EdgeBrowserService(config).browser_version()))

    service = EdgeBrowserService(config)
    if args.visible:
        service.set_mute_audio(True)
    result = service.validate_session(
        storage_state, threading.Event(), lambda message: print("  └", message), account_id=account.id
    )
    print("\n结论:", result.status)
    print("说明:", result.message)
    print("当前 URL:", result.current_url)
    if result.profile is not None:
        print("资料: 昵称={} uid={} sec_uid={}".format(
            result.profile.nickname, result.profile.uid, result.profile.sec_uid
        ))
    return 0 if result.status == "valid" else 1


if __name__ == "__main__":
    raise SystemExit(main())
