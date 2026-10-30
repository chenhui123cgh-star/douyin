from __future__ import annotations

import argparse
from pathlib import Path
import sys
import threading


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.models import SessionStatus, VideoRecord
from dyops.security import CredentialStore


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a bounded live video collection check")
    parser.add_argument("keyword", nargs="?", default="风景")
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--account", default="", help="按昵称关键字选账号；默认取第一个有效账号")
    args = parser.parse_args()

    config = AppConfig(database_path=PROJECT_ROOT / "data" / "dyops.db")
    database = Database(config.database_path)
    database.initialize()
    account = next(
        (
            item
            for item in database.list_accounts()
            if item.session_status == SessionStatus.VALID.value
            and (not args.account or args.account in (item.display_name or ""))
        ),
        None,
    )
    if not account:
        raise RuntimeError("No valid account is available")

    storage_state = CredentialStore().decrypt_json(account.encrypted_storage_state)
    captured: list[VideoRecord] = []

    def save_batch(_keyword: str, batch: list[VideoRecord]):
        captured.extend(batch)
        return len(batch), 0

    result = EdgeBrowserService(config).collect_keyword_videos(
        storage_state=storage_state,
        keywords=[args.keyword],
        config={
            "max_count": max(1, args.limit),
            "min_interval": 0,
            "max_interval": 0,
            "headless": True,
        },
        stop_event=threading.Event(),
        progress=print,
        on_batch=save_batch,
        account_id=account.id,
    )
    print("account={}".format(account.display_name if account else "-"))
    print("status={}".format(result.status))
    print("message={}".format(result.message))
    print("count={}".format(len(captured)))
    for item in captured[: args.limit]:
        print(
            "video={} author={} uid={}".format(
                item.aweme_id,
                item.nickname or "-",
                item.uid or "-",
            )
        )
    return 0 if result.status == "success" and captured else 1


if __name__ == "__main__":
    raise SystemExit(main())
