"""真机养号冒烟：只刷 1 条视频、互动概率全 0（不点赞不收藏不评论）。

用法：
    python tests/live_nurture_smoke.py --account 胖子
    python tests/live_nurture_smoke.py --account 胖子 --mode keyword --keywords 宠物

会真实写入 `nurture_runs` / `nurture_events` 两张表（这就是养号的正常记录），
并占用一次「养号」频率配额（默认 4 次 / 60 分钟）。
"""

from __future__ import annotations

import argparse
import dataclasses
import os
from pathlib import Path
import sys
import threading

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from dyops.browser import EdgeBrowserService
from dyops.config import AppConfig
from dyops.database import Database
from dyops.nurture_browser import NurtureBrowserTransport
from dyops.nurture_runtime import NurtureRunner
from dyops.nurture_store import normalize_nurture_config
from dyops.security import CredentialStore


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default="胖子")
    parser.add_argument("--mode", default="recommend", choices=("recommend", "keyword"))
    parser.add_argument("--keywords", default="")
    parser.add_argument("--videos", type=int, default=1)
    parser.add_argument("--visible", action="store_true")
    parser.add_argument("--db", default="", help="指定数据库（例如打包版的 data/dyops.db）")
    args = parser.parse_args()

    config = AppConfig()
    if args.db:
        config = dataclasses.replace(config, database_path=str(Path(args.db)))
    database = Database(config.database_path)
    database.initialize()
    account = next(
        (a for a in database.list_accounts() if args.account in (a.display_name or "")), None
    )
    if account is None:
        print("找不到账号:", args.account)
        return 2

    nurture_config = normalize_nurture_config(
        {
            "mode": args.mode,
            "keywords": args.keywords,
            "video_limit": max(1, args.videos),
            "watch_seconds_min": 3,
            "watch_seconds_max": 5,
            "like_chance": 0,
            "collect_chance": 0,
            "comment_chance": 0,
            "profile_chance": 0,
            # reseed_every 下限是 1（0 会被 clamp 成 1，等于「每看一条就重新搜索」，
            # 关键词模式下会每轮都打开同一条视频，误判成「换不到内容源」）
            "reseed_every": 20,
            "rest_every": 0,
        }
    )
    service = EdgeBrowserService(config)
    service.set_mute_audio(True)
    transport = NurtureBrowserTransport(service, headless=not args.visible)
    runner = NurtureRunner(database, CredentialStore(), transport)
    job = {"account_id": account.id, "account_name": account.display_name, "config": nurture_config}
    print("账号:", account.display_name, "| 模式:", args.mode, "| 目标条数:", nurture_config["video_limit"])
    summary = runner.run([job], threading.Event(), lambda message: print("  └", message))
    print("\n汇总:", summary)
    return 0 if summary.get("videos", 0) >= 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
