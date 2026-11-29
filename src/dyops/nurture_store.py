"""SQLite persistence for the account-warming feature (自动养号).

The reference product keeps one config row per account (mode / rhythm / action
probabilities) plus a running log per account.  Defaults below mirror the
「养号配置」modal of the original tool so a fresh account behaves the same way.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Dict, List, Optional, Sequence

from .private_targets import local_day_utc_range, utc_now


NURTURE_MODE_RECOMMEND = "recommend"
NURTURE_MODE_KEYWORD = "keyword"

NURTURE_MODE_LABELS = {
    NURTURE_MODE_RECOMMEND: "推荐页养号",
    NURTURE_MODE_KEYWORD: "关键词养号",
}

# 与参考实现「养号配置」弹窗的默认值一一对应。
NURTURE_DEFAULTS: Dict[str, object] = {
    "enabled": 1,
    "checked": 0,
    "mode": NURTURE_MODE_RECOMMEND,
    "keywords": "",
    "reseed_every": 20,          # 每刷几条重新点推荐 / 重新搜索
    "rest_every": 60,            # 刷多少条视频后休息（0=不休息）
    "rest_minutes_min": 10,
    "rest_minutes_max": 20,
    "watch_seconds_min": 5,
    "watch_seconds_max": 20,
    "video_limit": 0,            # 刷视频数量（0=无限）
    "comment_chance": 70,        # 打开评论区概率
    "comment_scroll_min": 1,
    "comment_scroll_max": 4,
    "like_chance": 30,           # 点赞概率
    "collect_chance": 15,        # 收藏概率
    "profile_chance": 20,        # 进主页概率
    "profile_scroll_min": 1,
    "profile_scroll_max": 4,
    "profile_stay_min": 2,       # 主页停留（秒）
    "profile_stay_max": 6,
    # 账号级频率配额：每账号每窗口最多「启动一次养号」几次（0=不限）。
    # 与参考实现「3 次 / 11 分钟、并发 1」同思路，只拦「反复重启打转」。
    "account_window_max": 4,
    "account_window_minutes": 60,
    # 互动筛选：低于阈值的视频不做点赞/评论/收藏；0=不限。默认各 1 万。
    "min_like_count": 10000,
    "min_comment_count": 10000,
    # 作者昵称含这些词（逗号或换行分隔）直接跳过。
    "skip_nicknames": "",
    # 作品描述/话题含这些词（逗号或换行分隔）直接跳过。
    "skip_topics": "",
}

NURTURE_INT_RANGES: Dict[str, tuple] = {
    "reseed_every": (1, 50),
    "rest_every": (0, 999),
    "rest_minutes_min": (1, 600),
    "rest_minutes_max": (1, 600),
    "watch_seconds_min": (1, 300),
    "watch_seconds_max": (1, 300),
    "video_limit": (0, 9999),
    "comment_chance": (0, 100),
    "comment_scroll_min": (0, 20),
    "comment_scroll_max": (0, 20),
    "like_chance": (0, 100),
    "collect_chance": (0, 100),
    "profile_chance": (0, 100),
    "profile_scroll_min": (0, 20),
    "profile_scroll_max": (0, 20),
    "profile_stay_min": (1, 60),
    "profile_stay_max": (1, 120),
    "account_window_max": (0, 99),
    "account_window_minutes": (1, 1440),
    "min_like_count": (0, 1000000000),
    "min_comment_count": (0, 1000000000),
}

NURTURE_EVENT_KINDS = {
    "start": "启动",
    "stop": "停止",
    "video": "观看",
    "like": "点赞",
    "collect": "收藏",
    "comment": "看评论",
    "profile": "进主页",
    "rest": "休息",
    "skip": "跳过",
    "error": "异常",
}


def _clamp(value: object, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = low
    return max(low, min(high, number))


def parse_nurture_keywords(raw: object) -> List[str]:
    seen = set()
    keywords: List[str] = []
    for line in str(raw or "").replace("，", "\n").replace(",", "\n").splitlines():
        text = line.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        keywords.append(text)
    return keywords


def normalize_nurture_config(values: Optional[Dict[str, object]]) -> Dict[str, object]:
    config = dict(NURTURE_DEFAULTS)
    for key, value in (values or {}).items():
        if key in config:
            config[key] = value
    for key, (low, high) in NURTURE_INT_RANGES.items():
        config[key] = _clamp(config[key], low, high)
    mode = str(config["mode"] or "").strip()
    config["mode"] = mode if mode in NURTURE_MODE_LABELS else NURTURE_MODE_RECOMMEND
    config["keywords"] = "\n".join(parse_nurture_keywords(config["keywords"]))
    # 昵称/话题关键词统一成逗号分隔，重启读回时格式稳定。
    config["skip_nicknames"] = ",".join(parse_nurture_keywords(config["skip_nicknames"]))
    config["skip_topics"] = ",".join(parse_nurture_keywords(config["skip_topics"]))
    for key in ("enabled", "checked"):
        config[key] = 1 if str(config[key]).strip() not in ("", "0", "False", "false", "None") else 0
    # 区间下限大于上限时对调，避免任务启动后取到负数区间。
    for low_key, high_key in (
        ("watch_seconds_min", "watch_seconds_max"),
        ("rest_minutes_min", "rest_minutes_max"),
        ("comment_scroll_min", "comment_scroll_max"),
        ("profile_scroll_min", "profile_scroll_max"),
        ("profile_stay_min", "profile_stay_max"),
    ):
        if config[low_key] > config[high_key]:
            config[low_key], config[high_key] = config[high_key], config[low_key]
    return config


class NurtureStoreMixin:
    """持久化养号账号配置、运行记录与逐条养号事件。"""

    @contextmanager
    def _nurture_commit(self):
        """写操作统一走这里：``Database.connect()`` 关闭连接时不会隐式提交。"""
        with self.connect() as connection:
            yield connection
            connection.commit()

    def ensure_nurture_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS nurture_configs (
                account_id TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
                enabled INTEGER NOT NULL DEFAULT 1,
                checked INTEGER NOT NULL DEFAULT 0,
                mode TEXT NOT NULL DEFAULT 'recommend',
                keywords TEXT NOT NULL DEFAULT '',
                reseed_every INTEGER NOT NULL DEFAULT 20,
                rest_every INTEGER NOT NULL DEFAULT 60,
                rest_minutes_min INTEGER NOT NULL DEFAULT 10,
                rest_minutes_max INTEGER NOT NULL DEFAULT 20,
                watch_seconds_min INTEGER NOT NULL DEFAULT 5,
                watch_seconds_max INTEGER NOT NULL DEFAULT 20,
                video_limit INTEGER NOT NULL DEFAULT 0,
                comment_chance INTEGER NOT NULL DEFAULT 70,
                comment_scroll_min INTEGER NOT NULL DEFAULT 1,
                comment_scroll_max INTEGER NOT NULL DEFAULT 4,
                like_chance INTEGER NOT NULL DEFAULT 30,
                collect_chance INTEGER NOT NULL DEFAULT 15,
                profile_chance INTEGER NOT NULL DEFAULT 20,
                profile_scroll_min INTEGER NOT NULL DEFAULT 1,
                profile_scroll_max INTEGER NOT NULL DEFAULT 4,
                profile_stay_min INTEGER NOT NULL DEFAULT 2,
                profile_stay_max INTEGER NOT NULL DEFAULT 6,
                account_window_max INTEGER NOT NULL DEFAULT 4,
                account_window_minutes INTEGER NOT NULL DEFAULT 60,
                min_like_count INTEGER NOT NULL DEFAULT 10000,
                min_comment_count INTEGER NOT NULL DEFAULT 10000,
                skip_nicknames TEXT NOT NULL DEFAULT '',
                skip_topics TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS nurture_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                account_name TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'recommend',
                keywords TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'running',
                videos_watched INTEGER NOT NULL DEFAULT 0,
                likes INTEGER NOT NULL DEFAULT 0,
                collects INTEGER NOT NULL DEFAULT 0,
                comments_opened INTEGER NOT NULL DEFAULT 0,
                profiles_visited INTEGER NOT NULL DEFAULT 0,
                live_skipped INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS nurture_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                account_name TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'video',
                message TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_nurture_runs_started
                ON nurture_runs(started_at);
            CREATE INDEX IF NOT EXISTS idx_nurture_events_account
                ON nurture_events(account_id, created_at);
            """
        )
        self._ensure_nurture_columns(connection)

    @staticmethod
    def _ensure_nurture_columns(connection: sqlite3.Connection) -> None:
        """老库平滑升级：缺哪列补哪列（SQLite 只支持 ADD COLUMN）。"""
        existing = {
            row["name"] if hasattr(row, "keys") else row[1]
            for row in connection.execute("PRAGMA table_info(nurture_configs)").fetchall()
        }
        additions = {
            "checked": "ALTER TABLE nurture_configs ADD COLUMN checked INTEGER NOT NULL DEFAULT 0",
            "account_window_max": "ALTER TABLE nurture_configs ADD COLUMN account_window_max INTEGER NOT NULL DEFAULT 4",
            "account_window_minutes": "ALTER TABLE nurture_configs ADD COLUMN account_window_minutes INTEGER NOT NULL DEFAULT 60",
            "min_like_count": "ALTER TABLE nurture_configs ADD COLUMN min_like_count INTEGER NOT NULL DEFAULT 10000",
            "min_comment_count": "ALTER TABLE nurture_configs ADD COLUMN min_comment_count INTEGER NOT NULL DEFAULT 10000",
            "skip_nicknames": "ALTER TABLE nurture_configs ADD COLUMN skip_nicknames TEXT NOT NULL DEFAULT ''",
            "skip_topics": "ALTER TABLE nurture_configs ADD COLUMN skip_topics TEXT NOT NULL DEFAULT ''",
        }
        for column, statement in additions.items():
            if column not in existing:
                connection.execute(statement)

    # ------------------------------------------------------------------ 配置

    def get_nurture_config(self, account_id: str) -> Dict[str, object]:
        with self._nurture_commit() as connection:
            row = connection.execute(
                "SELECT * FROM nurture_configs WHERE account_id = ?", (str(account_id),)
            ).fetchone()
        return normalize_nurture_config(dict(row) if row else None)

    def list_nurture_configs(self) -> Dict[str, Dict[str, object]]:
        with self._nurture_commit() as connection:
            rows = connection.execute("SELECT * FROM nurture_configs").fetchall()
        return {row["account_id"]: normalize_nurture_config(dict(row)) for row in rows}

    def save_nurture_config(self, account_id: str, values: Dict[str, object]) -> Dict[str, object]:
        config = normalize_nurture_config({**self.get_nurture_config(account_id), **values})
        columns = list(NURTURE_DEFAULTS.keys())
        assignments = ", ".join("{} = excluded.{}".format(name, name) for name in columns)
        placeholders = ",".join("?" for _ in range(len(columns) + 2))
        with self._nurture_commit() as connection:
            connection.execute(
                "INSERT INTO nurture_configs (account_id, {cols}, updated_at) VALUES ({marks}) "
                "ON CONFLICT(account_id) DO UPDATE SET {assign}, updated_at = excluded.updated_at".format(
                    cols=", ".join(columns), marks=placeholders, assign=assignments,
                ),
                [str(account_id)] + [config[name] for name in columns] + [utc_now()],
            )
        return config

    def set_nurture_checked(self, account_ids: Sequence[str], checked: bool) -> None:
        with self._nurture_commit() as connection:
            for account_id in account_ids:
                connection.execute(
                    "INSERT INTO nurture_configs (account_id, checked, updated_at) "
                    "VALUES (?,?,?) ON CONFLICT(account_id) DO UPDATE SET "
                    "checked = excluded.checked, updated_at = excluded.updated_at",
                    (str(account_id), 1 if checked else 0, utc_now()),
                )

    def delete_nurture_config(self, account_id: str) -> bool:
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "DELETE FROM nurture_configs WHERE account_id = ?", (str(account_id),)
            )
        return bool(cursor.rowcount)

    # ------------------------------------------------------------- 运行记录

    def start_nurture_run(
        self, account_id: str, account_name: str, mode: str, keywords: str,
    ) -> int:
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "INSERT INTO nurture_runs (account_id, account_name, mode, keywords, state, started_at) "
                "VALUES (?,?,?,?,?,?)",
                (str(account_id), str(account_name or ""), str(mode), str(keywords or ""),
                 "running", utc_now()),
            )
            return int(cursor.lastrowid or 0)

    def recover_nurture_runs(self) -> int:
        """上次进程被杀/崩溃留下的 running 记录，标记为中断。

        不处理的话，养号记录里会永远挂着一条「运行中、计数全 0」的幽灵记录。
        """
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "UPDATE nurture_runs SET state = 'interrupted', reason = ?, finished_at = ? "
                "WHERE state = 'running'",
                ("上次进程中断，这次运行没有正常结束", utc_now()),
            )
            return int(cursor.rowcount or 0)

    def finish_nurture_run(self, run_id: int, state: str, reason: str = "", counters=None) -> None:
        counters = counters or {}
        with self._nurture_commit() as connection:
            connection.execute(
                "UPDATE nurture_runs SET state = ?, reason = ?, finished_at = ?, "
                "videos_watched = ?, likes = ?, collects = ?, comments_opened = ?, "
                "profiles_visited = ?, live_skipped = ? WHERE id = ?",
                (
                    str(state), str(reason or "")[:500], utc_now(),
                    int(counters.get("videos", 0)), int(counters.get("likes", 0)),
                    int(counters.get("collects", 0)), int(counters.get("comments", 0)),
                    int(counters.get("profiles", 0)), int(counters.get("live_skipped", 0)),
                    int(run_id),
                ),
            )

    def list_nurture_runs(self, limit: int = 200) -> List[Dict[str, object]]:
        with self._nurture_commit() as connection:
            rows = connection.execute(
                "SELECT * FROM nurture_runs ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(row) for row in rows]

    def append_nurture_event(
        self, account_id: str, account_name: str, kind: str, message: str, detail: str = "",
    ) -> int:
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "INSERT INTO nurture_events (account_id, account_name, kind, message, detail, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (str(account_id), str(account_name or ""), str(kind or "video"),
                 str(message or "")[:1000], str(detail or "")[:1000], utc_now()),
            )
            return int(cursor.lastrowid or 0)

    def list_nurture_events(
        self, account_id: str = "", limit: int = 500,
    ) -> List[Dict[str, object]]:
        query = "SELECT * FROM nurture_events"
        params: list = []
        if account_id:
            query += " WHERE account_id = ?"
            params.append(str(account_id))
        query += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._nurture_commit() as connection:
            rows = connection.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def nurture_today_totals(self) -> Dict[str, int]:
        # 按本地日统计：数据库存 UTC，早 8 点前用 UTC 日期会把当天算进昨天。
        start, end = local_day_utc_range()
        with self._nurture_commit() as connection:
            row = connection.execute(
                "SELECT COUNT(DISTINCT account_id) AS accounts, "
                "COALESCE(SUM(videos_watched), 0) AS videos, "
                "COALESCE(SUM(likes), 0) AS likes "
                "FROM nurture_runs WHERE started_at >= ? AND started_at < ?",
                (start, end),
            ).fetchone()
        return {
            "accounts": int(row["accounts"] if row else 0),
            "videos": int(row["videos"] if row else 0),
            "likes": int(row["likes"] if row else 0),
        }

    def count_nurture_events(self) -> int:
        with self._nurture_commit() as connection:
            row = connection.execute("SELECT COUNT(*) AS total FROM nurture_events").fetchone()
        return int(row["total"] if row else 0)

    def trim_nurture_history(self, limit: int) -> Dict[str, int]:
        """只保留最新 limit 条：养号记录 + 逐条事件。"""
        keep = max(1, int(limit))
        removed = {"runs": 0, "events": 0}
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "DELETE FROM nurture_events WHERE id NOT IN "
                "(SELECT id FROM nurture_events ORDER BY id DESC LIMIT ?)",
                (keep,),
            )
            removed["events"] = cursor.rowcount or 0
            cursor = connection.execute(
                "DELETE FROM nurture_runs WHERE id NOT IN "
                "(SELECT id FROM nurture_runs ORDER BY id DESC LIMIT ?)",
                (keep,),
            )
            removed["runs"] = cursor.rowcount or 0
        return removed

    def delete_nurture_runs(self, run_ids) -> int:
        ids = [int(value) for value in (run_ids or [])]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "DELETE FROM nurture_runs WHERE id IN ({})".format(placeholders), ids
            )
            return cursor.rowcount or 0

    def delete_nurture_events(self, event_ids) -> int:
        ids = [int(value) for value in (event_ids or [])]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._nurture_commit() as connection:
            cursor = connection.execute(
                "DELETE FROM nurture_events WHERE id IN ({})".format(placeholders), ids
            )
            return cursor.rowcount or 0

    def clear_nurture_runs(self) -> int:
        with self._nurture_commit() as connection:
            cursor = connection.execute("DELETE FROM nurture_runs")
            return cursor.rowcount or 0

    def clear_nurture_events(self) -> int:
        with self._nurture_commit() as connection:
            cursor = connection.execute("DELETE FROM nurture_events")
        return cursor.rowcount or 0
