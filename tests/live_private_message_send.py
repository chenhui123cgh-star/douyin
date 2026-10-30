"""真机私信发送：从指定账号给指定目标发一条真实私信（会真的发出去）。

走的是产品里同一条链路 `PrivateMessageBrowserTransport.send`，不写数据库、不改任何记录，
只把结果打印出来。用途：确认「换内核/换指纹之后，发送链路还能不能真的把消息发出去」。

用法：
    python tests/live_private_message_send.py --sender 胖子与瘦子 --to-name 云旅国际机票-小李 \
        --text "【程序自测】发送链路验证，请忽略"

`--visible` 可以看着它做（默认无头）。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import threading
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.private_message_browser import PrivateMessageBrowserTransport
from dyops.private_message_runtime import PauseControl
from dyops.security import CredentialStore


def pick_account(accounts, name: str):
    for account in accounts:
        if name and name in (account.display_name or ""):
            return account
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sender", default="胖子与瘦子")
    parser.add_argument("--to-name", default="云旅国际机票-小李")
    parser.add_argument("--to-sec-uid", default="")
    parser.add_argument("--text", default="【程序自测】发送链路验证，请忽略这条消息")
    parser.add_argument("--visible", action="store_true")
    parser.add_argument("--no-actions", action="store_true", help="不点赞/不收藏，只发消息")
    args = parser.parse_args()

    config = AppConfig()
    database = Database(config.database_path)
    database.initialize()
    accounts = database.list_accounts()
    sender = pick_account(accounts, args.sender)
    target = pick_account(accounts, args.to_name)
    if sender is None:
        print("找不到发送账号:", args.sender)
        print("现有:", [a.display_name for a in accounts])
        return 2
    sec_uid = args.to_sec_uid or (target.sec_uid if target else "")
    uid = target.uid if target else ""
    if not sec_uid and not uid:
        print("找不到目标账号，也没有给 --to-sec-uid")
        return 2

    print("发送方:", sender.display_name, sender.id, "| 状态:", sender.session_status)
    print("目标:", (target.display_name if target else "(仅 sec_uid)"), sec_uid or uid)
    print("正文:", args.text)

    service = EdgeBrowserService(config)
    storage = CredentialStore().decrypt_json(sender.encrypted_storage_state)
    snapshot = {
        "message": args.text,
        "sec_uid": sec_uid,
        "uid": uid,
        "nickname": target.display_name if target else "",
    }
    if args.no_actions:
        snapshot["actions"] = {}

    stop = threading.Event()
    pause = PauseControl()
    dispatched = {"value": False}

    def before_dispatch():
        dispatched["value"] = True
        print("  └ 已提交发送（before_dispatch 触发）")

    started = time.monotonic()
    with PrivateMessageBrowserTransport(service, headless=not args.visible) as transport:
        outcome = transport.send(
            sender, storage, snapshot, before_dispatch, stop, pause,
            lambda message: print("  └", message),
        )
    elapsed = time.monotonic() - started

    print("\n结果:", outcome.state)
    print("说明:", getattr(outcome, "error", "") or "-")
    print("消息 ID:", getattr(outcome, "message_id", "") or "-")
    print("提交标记:", dispatched["value"], "| 耗时: {:.1f}s".format(elapsed))
    return 0 if outcome.state == "sent" else 1


if __name__ == "__main__":
    raise SystemExit(main())
