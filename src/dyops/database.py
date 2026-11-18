from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re
import sqlite3
from typing import Dict, Iterator, List, Optional, Sequence, Tuple
from uuid import uuid4

from .auto_reply_store import AutoReplyStoreMixin
from .nurture_store import NurtureStoreMixin
from .private_message_store import PrivateMessageStoreMixin
from .private_message_outbox import PrivateMessageOutboxMixin
from .private_targets import utc_now
from .models import (
    AccountProfile,
    AccountRecord,
    CommentRecord,
    SessionStatus,
    VideoRecord,
    VideoTaskRecord,
)


_PHONE_PATTERN = re.compile(r"(?<!\d)1[3-9](?:[\s-]?\d){9}(?!\d)")


class Database(PrivateMessageStoreMixin, PrivateMessageOutboxMixin, AutoReplyStoreMixin, NurtureStoreMixin):
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            str(self.path), timeout=10, check_same_thread=False
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    encrypted_storage_state BLOB NOT NULL,
                    session_status TEXT NOT NULL DEFAULT 'unknown',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_checked_at TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    proxy TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS proxies (
                    address TEXT PRIMARY KEY,
                    kind TEXT NOT NULL DEFAULT 'http',
                    status TEXT NOT NULL DEFAULT 'unknown',
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    region TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS verification_incidents (
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    detected_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_accounts_status
                    ON accounts(session_status);
                CREATE INDEX IF NOT EXISTS idx_verification_account_status
                    ON verification_incidents(account_id, status);

                CREATE TABLE IF NOT EXISTS video_tasks (
                    id TEXT PRIMARY KEY,
                    account_id TEXT REFERENCES accounts(id) ON DELETE SET NULL,
                    config_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    collected_count INTEGER NOT NULL DEFAULT 0,
                    duplicate_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS video_task_keywords (
                    task_id TEXT NOT NULL REFERENCES video_tasks(id) ON DELETE CASCADE,
                    keyword TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    collected_count INTEGER NOT NULL DEFAULT 0,
                    duplicate_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(task_id, keyword)
                );

                CREATE TABLE IF NOT EXISTS videos (
                    aweme_id TEXT PRIMARY KEY,
                    description TEXT NOT NULL DEFAULT '',
                    create_time INTEGER NOT NULL DEFAULT 0,
                    nickname TEXT NOT NULL DEFAULT '',
                    uid TEXT NOT NULL DEFAULT '',
                    profile_signature TEXT NOT NULL DEFAULT '',
                    sec_uid TEXT NOT NULL DEFAULT '',
                    unique_id TEXT NOT NULL DEFAULT '',
                    short_id TEXT NOT NULL DEFAULT '',
                    ip_label TEXT NOT NULL DEFAULT '',
                    gender TEXT NOT NULL DEFAULT '',
                    age TEXT NOT NULL DEFAULT '',
                    recommend_count INTEGER NOT NULL DEFAULT 0,
                    admire_count INTEGER NOT NULL DEFAULT 0,
                    digg_count INTEGER NOT NULL DEFAULT 0,
                    comment_count INTEGER NOT NULL DEFAULT 0,
                    collect_count INTEGER NOT NULL DEFAULT 0,
                    share_count INTEGER NOT NULL DEFAULT 0,
                    play_count INTEGER NOT NULL DEFAULT 0,
                    first_collected_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS video_task_results (
                    task_id TEXT NOT NULL REFERENCES video_tasks(id) ON DELETE CASCADE,
                    keyword TEXT NOT NULL,
                    aweme_id TEXT NOT NULL REFERENCES videos(aweme_id) ON DELETE CASCADE,
                    collected_at TEXT NOT NULL,
                    PRIMARY KEY(task_id, keyword, aweme_id)
                );

                CREATE TABLE IF NOT EXISTS video_keywords (
                    aweme_id TEXT NOT NULL REFERENCES videos(aweme_id) ON DELETE CASCADE,
                    keyword TEXT NOT NULL,
                    first_collected_at TEXT NOT NULL,
                    PRIMARY KEY(aweme_id, keyword)
                );

                CREATE TABLE IF NOT EXISTS comments (
                    aweme_id TEXT NOT NULL,
                    comment_id TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    nickname TEXT NOT NULL DEFAULT '',
                    unique_id TEXT NOT NULL DEFAULT '',
                    uid TEXT NOT NULL DEFAULT '',
                    sec_uid TEXT NOT NULL DEFAULT '',
                    create_time INTEGER NOT NULL DEFAULT 0,
                    digg_count INTEGER NOT NULL DEFAULT 0,
                    reply_count INTEGER NOT NULL DEFAULT 0,
                    parent_comment_id TEXT NOT NULL DEFAULT '',
                    root_comment_id TEXT NOT NULL DEFAULT '',
                    reply_id TEXT NOT NULL DEFAULT '',
                    gender TEXT NOT NULL DEFAULT '',
                    ip_label TEXT NOT NULL DEFAULT '',
                    phone_contact TEXT NOT NULL DEFAULT '',
                    phone_status TEXT NOT NULL DEFAULT 'pending',
                    phone_checked_at TEXT,
                    phone_attempts INTEGER NOT NULL DEFAULT 0,
                    phone_error TEXT NOT NULL DEFAULT '',
                    wechat_contact TEXT NOT NULL DEFAULT '',
                    first_collected_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(aweme_id, comment_id)
                );

                CREATE INDEX IF NOT EXISTS idx_comments_video_time
                    ON comments(aweme_id, create_time DESC);

                CREATE TABLE IF NOT EXISTS comment_queue (
                    aweme_id TEXT PRIMARY KEY REFERENCES videos(aweme_id) ON DELETE CASCADE,
                    status TEXT NOT NULL DEFAULT 'pending',
                    queued_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error_message TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_video_tasks_status_created
                    ON video_tasks(status, created_at);
                CREATE INDEX IF NOT EXISTS idx_video_results_task
                    ON video_task_results(task_id, collected_at);
                CREATE INDEX IF NOT EXISTS idx_video_keywords_keyword
                    ON video_keywords(keyword);

                CREATE TABLE IF NOT EXISTS account_usage_events (
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                    task_type TEXT NOT NULL,
                    started_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_account_usage_window
                    ON account_usage_events(account_id, task_type, started_at);

                CREATE TABLE IF NOT EXISTS private_message_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    content TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS private_message_targets (
                    id TEXT PRIMARY KEY,
                    dedup_key TEXT NOT NULL UNIQUE,
                    nickname TEXT NOT NULL DEFAULT '',
                    unique_id TEXT NOT NULL DEFAULT '',
                    uid TEXT NOT NULL DEFAULT '',
                    sec_uid TEXT NOT NULL DEFAULT '',
                    aweme_id TEXT NOT NULL DEFAULT '',
                    sender_account TEXT NOT NULL DEFAULT '',
                    sender_account_id TEXT NOT NULL DEFAULT '',
                    sent_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT '待发送',
                    error_message TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_private_message_targets_status
                    ON private_message_targets(status, created_at);
                """
            )
            self._ensure_account_columns(connection)
            self._ensure_video_columns(connection)
            self._ensure_comment_columns(connection)
            self._ensure_private_message_target_columns(connection)
            self._ensure_private_message_template_columns(connection)
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS message_center_state (
                    account_id TEXT NOT NULL,
                    peer_key TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    snippet TEXT NOT NULL DEFAULT '',
                    unread INTEGER NOT NULL DEFAULT 0,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    PRIMARY KEY(account_id, peer_key)
                );
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS live_rooms (
                    room_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    anchor TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    keyword TEXT NOT NULL DEFAULT '',
                    account_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    collected INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS live_commenters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id TEXT NOT NULL,
                    account_id TEXT NOT NULL DEFAULT '',
                    nickname TEXT NOT NULL,
                    uid TEXT NOT NULL DEFAULT '',
                    sec_uid TEXT NOT NULL DEFAULT '',
                    comment TEXT NOT NULL DEFAULT '',
                    ip_label TEXT NOT NULL DEFAULT '',
                    matched TEXT NOT NULL DEFAULT '',
                    pushed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    UNIQUE(room_id, nickname)
                );
                """
            )
            self._ensure_private_message_outbox(connection)
            self._consolidate_private_message_targets(connection)
            self._ensure_comments_are_independent(connection)
            self.ensure_auto_reply_schema(connection)
            self.ensure_nurture_schema(connection)
            connection.execute(
                "UPDATE comments SET phone_status = 'matched' "
                "WHERE phone_contact <> '' AND COALESCE(phone_status, '') IN ('', 'pending')"
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(1, ?)",
                (utc_now(),),
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(2, ?)",
                (utc_now(),),
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(3, ?)",
                (utc_now(),),
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(4, ?)",
                (utc_now(),),
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(5, ?)",
                (utc_now(),),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO video_keywords(aweme_id, keyword, first_collected_at)
                SELECT aweme_id, keyword, MIN(collected_at)
                FROM video_task_results
                GROUP BY aweme_id, keyword
                """
            )
            connection.execute(
                """
                UPDATE video_tasks
                SET status = 'paused', error_message = '程序上次运行时任务未正常结束',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (utc_now(),),
            )
            connection.execute(
                """
                UPDATE video_task_keywords
                SET status = 'paused', updated_at = ?
                WHERE status = 'running'
                """,
                (utc_now(),),
            )
            connection.execute(
                """
                UPDATE video_tasks
                SET status = 'failed', error_message = '未收到搜索数据',
                    finished_at = COALESCE(finished_at, ?), updated_at = ?
                WHERE status = 'success'
                  AND collected_count = 0 AND duplicate_count = 0
                """,
                (utc_now(), utc_now()),
            )
            connection.execute(
                """
                UPDATE video_task_keywords
                SET status = 'failed', error_message = '未收到搜索数据', updated_at = ?
                WHERE status = 'success'
                  AND collected_count = 0 AND duplicate_count = 0
                """,
                (utc_now(),),
            )
            connection.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        """读取应用设置；未设置时返回 default。"""
        row = None
        with self.connect() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return default
        return str(row["value"])

    def set_setting(self, key: str, value) -> None:
        """写入应用设置（存在则覆盖）。"""
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
            connection.commit()

    # ------------------------------------------------------------------ 代理

    def list_proxies(self) -> List[Dict[str, object]]:
        """代理列表（新加的排前面）。"""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT address, kind, status, latency_ms, region, last_checked_at "
                "FROM proxies ORDER BY created_at DESC, address"
            ).fetchall()
        return [dict(row) for row in rows]

    def add_proxies(self, addresses, kind: str = "http") -> int:
        """批量写代理，已存在的跳过；返回真正新增的条数。"""
        from . import proxy as proxy_module

        now = utc_now()
        added = 0
        with self.connect() as connection:
            for raw in addresses or []:
                address = proxy_module.normalize(raw, kind)
                if not address:
                    continue
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO proxies("
                    "address, kind, status, latency_ms, region, last_checked_at, created_at"
                    ") VALUES(?, ?, 'unknown', 0, '', NULL, ?)",
                    (address, kind or "http", now),
                )
                added += max(0, cursor.rowcount or 0)
            connection.commit()
        return added

    @staticmethod
    def _proxy_variants(address: str) -> List[str]:
        """同一个代理的几种写法：调用方可能传 host:port，库里存的是 http://host:port。"""
        from . import proxy as proxy_module

        raw = str(address or "").strip()
        variants: List[str] = []
        if raw:
            variants.append(raw)
        normalized = proxy_module.normalize(raw, "http") if raw else ""
        if normalized and normalized not in variants:
            variants.append(normalized)
        return variants

    def set_proxy_status(
        self, address: str, status: str, latency_ms: int = 0, region: str = ""
    ) -> None:
        variants = self._proxy_variants(address)
        if not variants:
            return
        with self.connect() as connection:
            for variant in variants:
                connection.execute(
                    "UPDATE proxies SET status = ?, latency_ms = ?, region = ?, "
                    "last_checked_at = ? WHERE address = ?",
                    (str(status), int(latency_ms or 0), str(region or ""), utc_now(), variant),
                )
            connection.commit()

    def delete_proxies(self, addresses) -> int:
        targets: List[str] = []
        for item in addresses or []:
            for variant in self._proxy_variants(str(item)):
                if variant not in targets:
                    targets.append(variant)
        if not targets:
            return 0
        removed = 0
        with self.connect() as connection:
            for address in targets:
                # 先清账号上的引用，再删代理：否则账号还留着已删除的地址，
                # 下次启动浏览器直接连不上。
                connection.execute(
                    "UPDATE accounts SET proxy = '', updated_at = ? WHERE proxy = ?",
                    (utc_now(), address),
                )
                cursor = connection.execute(
                    "DELETE FROM proxies WHERE address = ?", (address,)
                )
                removed += max(0, cursor.rowcount or 0)
            connection.commit()
        return removed

    def clear_dead_proxies(self) -> int:
        with self.connect() as connection:
            addresses = [
                str(row[0])
                for row in connection.execute(
                    "SELECT address FROM proxies WHERE status = 'dead'"
                )
            ]
            cursor = connection.execute("DELETE FROM proxies WHERE status = 'dead'")
            removed = max(0, cursor.rowcount or 0)
            for address in addresses:
                connection.execute(
                    "UPDATE accounts SET proxy = '', updated_at = ? WHERE proxy = ?",
                    (utc_now(), address),
                )
            connection.commit()
        return removed

    def set_account_proxy(self, account_id: str, choice: str) -> None:
        """账号级代理选择：'' = 跟随全局，'direct' = 不用代理，其它 = 具体地址。"""
        with self.connect() as connection:
            connection.execute(
                "UPDATE accounts SET proxy = ?, updated_at = ? WHERE id = ?",
                (str(choice or ""), utc_now(), str(account_id)),
            )
            connection.commit()

    def global_proxy(self) -> str:
        """全局默认代理地址（空 = 不使用）。"""
        return str(self.get_setting("global_proxy", "") or "").strip()

    def set_global_proxy(self, address: str) -> None:
        """存库前统一成「带 scheme」的规范地址，和代理表里的写法保持一致。"""
        from . import proxy as proxy_module

        self.set_setting("global_proxy", proxy_module.normalize(address, "http"))

    def resolve_proxy_for_account(self, account_id: str = "") -> str:
        """某个账号最终该用哪个代理：账号指定优先，其次全局；空串表示不用代理。"""
        choice = ""
        if account_id:
            with self.connect() as connection:
                row = connection.execute(
                    "SELECT proxy FROM accounts WHERE id = ?", (str(account_id),)
                ).fetchone()
            if row is not None:
                choice = str(row["proxy"] or "").strip()
        if choice == "direct":
            return ""
        if choice:
            return choice
        return self.global_proxy()


    @staticmethod
    def _ensure_account_columns(connection: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(accounts)").fetchall()
        }
        additions = {
            "nickname": "TEXT NOT NULL DEFAULT ''",
            "uid": "TEXT NOT NULL DEFAULT ''",
            "sec_uid": "TEXT NOT NULL DEFAULT ''",
            "account_type": "TEXT NOT NULL DEFAULT 'unknown'",
            # Existing rows must count as enabled: shipping this column must not
            # silently stop a working rotation.
            "enabled": "INTEGER NOT NULL DEFAULT 1",
            # 代理选择：'' = 跟随全局，'direct' = 该账号不用代理，其它 = 具体代理地址
            "proxy": "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in additions.items():
            if name not in existing:
                connection.execute(
                    "ALTER TABLE accounts ADD COLUMN {} {}".format(name, declaration)
                )


    @staticmethod
    def _ensure_video_columns(connection: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(videos)").fetchall()
        }
        additions = {
            "short_id": "TEXT NOT NULL DEFAULT ''",
            "ip_label": "TEXT NOT NULL DEFAULT ''",
            "gender": "TEXT NOT NULL DEFAULT ''",
            "age": "TEXT NOT NULL DEFAULT ''",
            "recommend_count": "INTEGER NOT NULL DEFAULT 0",
            "admire_count": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, declaration in additions.items():
            if name not in existing:
                connection.execute(
                    "ALTER TABLE videos ADD COLUMN {} {}".format(name, declaration)
                )

    @staticmethod
    def _ensure_comment_columns(connection: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(comments)").fetchall()
        }
        additions = {
            "parent_comment_id": "TEXT NOT NULL DEFAULT ''",
            "root_comment_id": "TEXT NOT NULL DEFAULT ''",
            "reply_id": "TEXT NOT NULL DEFAULT ''",
            "unique_id": "TEXT NOT NULL DEFAULT ''",
            "profile_signature": "TEXT NOT NULL DEFAULT ''",
            "sec_uid": "TEXT NOT NULL DEFAULT ''",
            "gender": "TEXT NOT NULL DEFAULT ''",
            "ip_label": "TEXT NOT NULL DEFAULT ''",
            "phone_contact": "TEXT NOT NULL DEFAULT ''",
            "phone_status": "TEXT NOT NULL DEFAULT 'pending'",
            "phone_checked_at": "TEXT",
            "phone_attempts": "INTEGER NOT NULL DEFAULT 0",
            "phone_error": "TEXT NOT NULL DEFAULT ''",
            "wechat_contact": "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in additions.items():
            if name not in existing:
                connection.execute(
                    "ALTER TABLE comments ADD COLUMN {} {}".format(name, declaration)
                )

    @staticmethod
    def _ensure_comments_are_independent(connection: sqlite3.Connection) -> None:
        foreign_keys = connection.execute("PRAGMA foreign_key_list(comments)").fetchall()
        if not foreign_keys:
            return
        columns = [
            "aweme_id", "comment_id", "content", "nickname", "unique_id", "uid", "sec_uid", "create_time",
            "digg_count", "reply_count", "parent_comment_id", "root_comment_id",
            "reply_id", "profile_signature", "gender", "ip_label", "phone_contact",
            "phone_status", "phone_checked_at", "phone_attempts", "phone_error",
            "wechat_contact", "first_collected_at", "updated_at",
        ]
        connection.execute("DROP TABLE IF EXISTS comments_independent")
        connection.execute(
            """CREATE TABLE comments_independent (
                aweme_id TEXT NOT NULL,
                comment_id TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                nickname TEXT NOT NULL DEFAULT '',
                unique_id TEXT NOT NULL DEFAULT '',
                uid TEXT NOT NULL DEFAULT '',
                sec_uid TEXT NOT NULL DEFAULT '',
                create_time INTEGER NOT NULL DEFAULT 0,
                digg_count INTEGER NOT NULL DEFAULT 0,
                reply_count INTEGER NOT NULL DEFAULT 0,
                parent_comment_id TEXT NOT NULL DEFAULT '',
                root_comment_id TEXT NOT NULL DEFAULT '',
                reply_id TEXT NOT NULL DEFAULT '',
                profile_signature TEXT NOT NULL DEFAULT '',
                gender TEXT NOT NULL DEFAULT '',
                ip_label TEXT NOT NULL DEFAULT '',
                phone_contact TEXT NOT NULL DEFAULT '',
                phone_status TEXT NOT NULL DEFAULT 'pending',
                phone_checked_at TEXT,
                phone_attempts INTEGER NOT NULL DEFAULT 0,
                phone_error TEXT NOT NULL DEFAULT '',
                wechat_contact TEXT NOT NULL DEFAULT '',
                first_collected_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(aweme_id, comment_id)
            )"""
        )
        column_sql = ", ".join(columns)
        connection.execute(
            "INSERT INTO comments_independent ({}) SELECT {} FROM comments".format(
                column_sql, column_sql
            )
        )
        connection.execute("DROP TABLE comments")
        connection.execute("ALTER TABLE comments_independent RENAME TO comments")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_comments_video_time "
            "ON comments(aweme_id, create_time DESC)"
        )

    def load_message_center_state(self, account_id: str) -> Dict[str, Dict[str, object]]:
        """读该账号上次记录下来的会话快照（key -> 行）。"""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT peer_key, name, snippet, unread, first_seen_at, last_seen_at "
                "FROM message_center_state WHERE account_id = ?",
                (str(account_id),),
            ).fetchall()
        return {
            str(row["peer_key"]): {
                "name": str(row["name"] or ""),
                "snippet": str(row["snippet"] or ""),
                "unread": int(row["unread"] or 0),
                "first_seen_at": str(row["first_seen_at"] or ""),
                "last_seen_at": str(row["last_seen_at"] or ""),
            }
            for row in rows
        }

    def save_message_center_state(
        self, account_id: str, rows: Sequence[Dict[str, object]]
    ) -> None:
        """覆盖写入该账号的会话快照；同一 peer 保留首次出现时间。"""
        if not rows:
            return
        now = utc_now()
        with self.connect() as connection:
            # 页面上已经不存在的会话必须删掉：否则它们的 unread 会一直累加进
            # 未读合计（角标永久虚高），也会让「新会话」判定失效。
            keys = [str(row.get("peer_key") or "").strip() for row in rows]
            keys = [key for key in keys if key]
            if keys:
                placeholders = ",".join("?" for _ in keys)
                connection.execute(
                    "DELETE FROM message_center_state WHERE account_id = ? "
                    "AND peer_key NOT IN ({})".format(placeholders),
                    [str(account_id)] + keys,
                )
            for row in rows:
                key = str(row.get("peer_key") or "").strip()
                if not key:
                    continue
                connection.execute(
                    """
                    INSERT INTO message_center_state(
                        account_id, peer_key, name, snippet, unread,
                        first_seen_at, last_seen_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, peer_key) DO UPDATE SET
                        name = excluded.name,
                        snippet = excluded.snippet,
                        unread = excluded.unread,
                        last_seen_at = excluded.last_seen_at
                    """,
                    (
                        str(account_id), key,
                        str(row.get("name") or ""), str(row.get("snippet") or ""),
                        int(row.get("unread") or 0), now, now,
                    ),
                )
            connection.commit()

    def message_center_unread_by_account(self) -> Dict[str, int]:
        """侧栏/账号条用：每个账号的未读合计。"""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT account_id, COALESCE(SUM(unread), 0) AS n "
                "FROM message_center_state GROUP BY account_id"
            ).fetchall()
        return {str(row["account_id"]): int(row["n"] or 0) for row in rows}

    def message_center_unread_total(self) -> int:
        """侧栏角标用：所有账号当前未读合计。"""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(unread), 0) FROM message_center_state"
            ).fetchone()
        return int((row[0] if row else 0) or 0)

    # ------------------------------------------------------------ 直播间截流
    def upsert_live_room(
        self,
        room_id: str,
        title: str = "",
        anchor: str = "",
        url: str = "",
        keyword: str = "",
        account_id: str = "",
    ) -> None:
        """直播间入队：已存在就只更新标题/主播/链接，不重置采集状态。"""
        room_id = str(room_id or "").strip()
        if not room_id:
            return
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO live_rooms(room_id, title, anchor, url, keyword, account_id,
                                       status, collected, note, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, 'pending', 0, '', ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE live_rooms.title END,
                    anchor = CASE WHEN excluded.anchor != '' THEN excluded.anchor ELSE live_rooms.anchor END,
                    url = CASE WHEN excluded.url != '' THEN excluded.url ELSE live_rooms.url END,
                    keyword = CASE WHEN excluded.keyword != '' THEN excluded.keyword ELSE live_rooms.keyword END,
                    account_id = CASE WHEN excluded.account_id != '' THEN excluded.account_id ELSE live_rooms.account_id END,
                    updated_at = excluded.updated_at
                """,
                (room_id, str(title or ""), str(anchor or ""), str(url or ""),
                 str(keyword or ""), str(account_id or ""), now, now),
            )
            connection.commit()

    def list_live_rooms(self) -> List[Dict[str, object]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT room_id, title, anchor, url, keyword, account_id, status, "
                "collected, note, created_at, updated_at FROM live_rooms "
                "ORDER BY created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def set_live_room_status(
        self, room_id: str, status: str, collected: Optional[int] = None,
        note: Optional[str] = None, account_id: Optional[str] = None,
    ) -> None:
        room_id = str(room_id or "").strip()
        if not room_id:
            return
        assignments = ["status = ?", "updated_at = ?"]
        values: List[object] = [str(status or ""), utc_now()]
        if collected is not None:
            assignments.append("collected = ?")
            values.append(int(collected))
        if note is not None:
            assignments.append("note = ?")
            values.append(str(note))
        if account_id is not None:
            assignments.append("account_id = ?")
            values.append(str(account_id))
        values.append(room_id)
        with self.connect() as connection:
            connection.execute(
                "UPDATE live_rooms SET {} WHERE room_id = ?".format(", ".join(assignments)),
                values,
            )
            connection.commit()

    def delete_live_rooms(
        self, room_ids: Optional[Sequence[str]] = None, allow_all: bool = False
    ) -> None:
        """删除直播间（连带其采集结果）。

        room_ids 为空**不再等于删除全部**：必须显式传 allow_all=True，
        避免调用方漏参数把整张表清空（实机联调时踩过）。
        """
        if not room_ids and not allow_all:
            return
        with self.connect() as connection:
            if room_ids:
                keys = [str(item) for item in room_ids]
                marks = ",".join("?" for _ in keys)
                connection.execute(
                    "DELETE FROM live_rooms WHERE room_id IN ({})".format(marks), keys
                )
                connection.execute(
                    "DELETE FROM live_commenters WHERE room_id IN ({})".format(marks), keys
                )
            else:
                connection.execute("DELETE FROM live_rooms")
                connection.execute("DELETE FROM live_commenters")
            connection.commit()

    def add_live_commenters(self, rows: Sequence[Dict[str, object]]) -> int:
        """写入采集到的评论用户；同房间同昵称只保留一条，返回新增条数。"""
        if not rows:
            return 0
        now = utc_now()
        inserted = 0
        with self.connect() as connection:
            for row in rows:
                nickname = str(row.get("nickname") or "").strip()
                room_id = str(row.get("room_id") or "").strip()
                if not nickname or not room_id:
                    continue
                cursor = connection.execute(
                    """
                    INSERT INTO live_commenters(room_id, account_id, nickname, uid, sec_uid,
                                                comment, ip_label, matched, pushed, created_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    ON CONFLICT(room_id, nickname) DO UPDATE SET
                        comment = CASE WHEN excluded.comment != '' THEN excluded.comment ELSE live_commenters.comment END,
                        ip_label = CASE WHEN excluded.ip_label != '' THEN excluded.ip_label ELSE live_commenters.ip_label END,
                        matched = CASE WHEN excluded.matched != '' THEN excluded.matched ELSE live_commenters.matched END,
                        uid = CASE WHEN excluded.uid != '' THEN excluded.uid ELSE live_commenters.uid END,
                        sec_uid = CASE WHEN excluded.sec_uid != '' THEN excluded.sec_uid ELSE live_commenters.sec_uid END
                    """,
                    (
                        room_id, str(row.get("account_id") or ""), nickname,
                        str(row.get("uid") or ""), str(row.get("sec_uid") or ""),
                        str(row.get("comment") or ""), str(row.get("ip_label") or ""),
                        str(row.get("matched") or ""), now,
                    ),
                )
                if cursor.rowcount and cursor.lastrowid:
                    inserted += 1
            connection.commit()
        return inserted

    def list_live_commenters(
        self, keyword: str = "", ip_labels: Optional[Sequence[str]] = None,
        only_unpushed: bool = False,
    ) -> List[Dict[str, object]]:
        clauses: List[str] = []
        values: List[object] = []
        if keyword:
            clauses.append("(comment LIKE ? OR nickname LIKE ?)")
            values.extend(["%{}%".format(keyword), "%{}%".format(keyword)])
        if ip_labels:
            marks = ",".join("?" for _ in ip_labels)
            clauses.append("ip_label IN ({})".format(marks))
            values.extend([str(item) for item in ip_labels])
        if only_unpushed:
            clauses.append("pushed = 0")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT id, room_id, account_id, nickname, uid, sec_uid, comment, "
                "ip_label, matched, pushed, created_at FROM live_commenters"
                + where + " ORDER BY id DESC",
                values,
            ).fetchall()
        return [dict(row) for row in rows]

    def live_commenter_ip_labels(self) -> List[str]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT ip_label FROM live_commenters "
                "WHERE ip_label != '' ORDER BY ip_label"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def mark_live_commenters_pushed(self, ids: Sequence[int]) -> None:
        keys = [int(item) for item in ids or []]
        if not keys:
            return
        marks = ",".join("?" for _ in keys)
        with self.connect() as connection:
            connection.execute(
                "UPDATE live_commenters SET pushed = 1 WHERE id IN ({})".format(marks), keys
            )
            connection.commit()

    def update_live_commenter_ip(self, room_id: str, nickname: str, ip_label: str) -> int:
        """给某条采集结果补上 IP 属地（右键手动触发，返回受影响行数）。"""
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE live_commenters SET ip_label = ? WHERE room_id = ? AND nickname = ?",
                (str(ip_label or ""), str(room_id or ""), str(nickname or "")),
            )
            connection.commit()
            return int(cursor.rowcount or 0)

    def update_live_commenter_identity(
        self, room_id: str, nickname: str, sec_uid: str = "", ip_label: str = ""
    ) -> int:
        """补身份：把 secUid / IP 属地写回采集结果（补 IP 时顺带拿到 secUid）。"""
        assignments = []
        values: List[object] = []
        if sec_uid:
            assignments.append("sec_uid = ?")
            values.append(str(sec_uid))
        if ip_label:
            assignments.append("ip_label = ?")
            values.append(str(ip_label))
        if not assignments:
            return 0
        values.extend([str(room_id or ""), str(nickname or "")])
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE live_commenters SET {} WHERE room_id = ? AND nickname = ?".format(
                    ", ".join(assignments)
                ),
                values,
            )
            connection.commit()
            return int(cursor.rowcount or 0)

    def delete_live_commenters(
        self, ids: Optional[Sequence[int]] = None, allow_all: bool = False
    ) -> None:
        """删除采集结果；ids 为空时必须 allow_all=True 才会清空整表。"""
        if not ids and not allow_all:
            return
        with self.connect() as connection:
            if ids:
                keys = [int(item) for item in ids]
                marks = ",".join("?" for _ in keys)
                connection.execute(
                    "DELETE FROM live_commenters WHERE id IN ({})".format(marks), keys
                )
            else:
                connection.execute("DELETE FROM live_commenters")
            connection.commit()

    def attention_counts(self) -> Dict[str, int]:
        """侧边栏角标用：各模块「需要人处理」的数量。

        只统计真正需要操作员动手的：
        - 账号：失效(expired) + 待人工(needs_human)
        - 视频任务：paused（可继续跑）
        - 评论队列：paused（截断/验证）+ failed
        - 私信目标：发送失败 + 待人工处理
        自动回复的失败记录、养号的失败次数刻意不算：那是历史流水，不是待办。
        """
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT session_status AS k, COUNT(*) AS n FROM accounts "
                "WHERE session_status IN ('expired','needs_human') GROUP BY session_status"
            ).fetchall()
            account_parts = {str(row["k"]): int(row["n"]) for row in rows}
            videos = connection.execute(
                "SELECT COUNT(*) FROM video_tasks WHERE status='paused'"
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT status AS k, COUNT(*) AS n FROM comment_queue "
                "WHERE status IN ('paused','failed') GROUP BY status"
            ).fetchall()
            comment_parts = {str(row["k"]): int(row["n"]) for row in rows}
            rows = connection.execute(
                "SELECT status AS k, COUNT(*) AS n FROM private_message_targets "
                "WHERE status IN ('发送失败','待人工处理') GROUP BY status"
            ).fetchall()
            private_parts = {str(row["k"]): int(row["n"]) for row in rows}
        return {
            "accounts": sum(account_parts.values()),
            "video": int(videos or 0),
            "comment": sum(comment_parts.values()),
            "private_message": sum(private_parts.values()),
            "accounts_expired": account_parts.get("expired", 0),
            "accounts_needs_human": account_parts.get("needs_human", 0),
            "comment_paused": comment_parts.get("paused", 0),
            "comment_failed": comment_parts.get("failed", 0),
            "private_failed": private_parts.get("发送失败", 0),
            "private_needs_human": private_parts.get("待人工处理", 0),
        }

    def list_accounts(self) -> List[AccountRecord]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT id, display_name, nickname, uid, sec_uid, account_type,
                       encrypted_storage_state, session_status,
                       note, created_at, updated_at, last_checked_at, enabled, proxy
                FROM accounts
                ORDER BY updated_at DESC, display_name COLLATE NOCASE
                """
            ).fetchall()
        return [self._account_from_row(row) for row in rows]

    def get_account(self, account_id: str) -> Optional[AccountRecord]:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id, display_name, nickname, uid, sec_uid, account_type,
                       encrypted_storage_state, session_status,
                       note, created_at, updated_at, last_checked_at, enabled, proxy
                FROM accounts WHERE id = ?
                """,
                (account_id,),
            ).fetchone()
        return self._account_from_row(row) if row else None

    def create_account(
        self,
        display_name: str,
        encrypted_storage_state: bytes,
        profile: AccountProfile = AccountProfile(),
    ) -> str:
        account_id = str(uuid4())
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO accounts(
                    id, display_name, nickname, uid, sec_uid, account_type,
                    encrypted_storage_state, session_status,
                    note, created_at, updated_at, last_checked_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?)
                """,
                (
                    account_id,
                    display_name.strip(),
                    profile.nickname,
                    profile.uid,
                    profile.sec_uid,
                    profile.account_type,
                    sqlite3.Binary(encrypted_storage_state),
                    SessionStatus.VALID.value,
                    now,
                    now,
                    now,
                ),
            )
            connection.commit()
        return account_id

    def save_login(
        self,
        encrypted_storage_state: bytes,
        profile: AccountProfile,
    ) -> str:
        existing_id = self._find_account_by_profile(profile)
        if existing_id:
            self.update_session(
                existing_id,
                encrypted_storage_state,
                SessionStatus.VALID,
                profile,
            )
            return existing_id
        display_name = profile.nickname or "资料待完善"
        return self.create_account(display_name, encrypted_storage_state, profile)

    def _find_account_by_profile(self, profile: AccountProfile) -> Optional[str]:
        if not profile.has_identity:
            return None
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id FROM accounts
                WHERE (? <> '' AND sec_uid = ?)
                   OR (? <> '' AND uid = ?)
                ORDER BY updated_at DESC LIMIT 1
                """,
                (profile.sec_uid, profile.sec_uid, profile.uid, profile.uid),
            ).fetchone()
        return str(row["id"]) if row else None

    def update_session(
        self,
        account_id: str,
        encrypted_storage_state: bytes,
        status: SessionStatus = SessionStatus.VALID,
        profile: AccountProfile = AccountProfile(),
    ) -> None:
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE accounts
                SET encrypted_storage_state = ?, session_status = ?,
                    nickname = CASE WHEN ? <> '' THEN ? ELSE nickname END,
                    uid = CASE WHEN ? <> '' THEN ? ELSE uid END,
                    sec_uid = CASE WHEN ? <> '' THEN ? ELSE sec_uid END,
                    account_type = CASE WHEN ? <> 'unknown' THEN ? ELSE account_type END,
                    display_name = CASE WHEN ? <> '' THEN ? ELSE display_name END,
                    updated_at = ?, last_checked_at = ?
                WHERE id = ?
                """,
                (
                    sqlite3.Binary(encrypted_storage_state),
                    status.value,
                    profile.nickname,
                    profile.nickname,
                    profile.uid,
                    profile.uid,
                    profile.sec_uid,
                    profile.sec_uid,
                    profile.account_type,
                    profile.account_type,
                    profile.nickname,
                    profile.nickname,
                    now,
                    now,
                    account_id,
                ),
            )
            connection.commit()

    def update_account_identity(self, account_id: str, uid: str, sec_uid: str) -> None:
        """Repair uid/sec_uid without touching the stored session.

        Douyin answers with a 16-digit uid on the profile endpoint while older
        rows still hold the 11-digit legacy value (or, worse, a chat partner's
        uid). sec_uid proved the account is the same one, so the row is fixed in
        place rather than forcing the operator to log in again.
        """
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE accounts
                SET uid = CASE WHEN ? <> '' THEN ? ELSE uid END,
                    sec_uid = CASE WHEN ? <> '' THEN ? ELSE sec_uid END,
                    updated_at = ?
                WHERE id = ?
                """,
                (uid, uid, sec_uid, sec_uid, utc_now(), account_id),
            )
            connection.commit()

    def set_session_status(self, account_id: str, status: SessionStatus) -> None:
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE accounts
                SET session_status = ?, updated_at = ?, last_checked_at = ?
                WHERE id = ?
                """,
                (status.value, now, now, account_id),
            )
            connection.commit()

    def update_account_note(self, account_id: str, note: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE accounts
                SET note = ?, updated_at = ?
                WHERE id = ?
                """,
                (note, utc_now(), account_id),
            )
            connection.commit()
        return cursor.rowcount > 0

    def set_account_enabled(self, account_id: str, enabled: bool) -> bool:
        """Enable or disable one account without touching its stored session."""
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE accounts
                SET enabled = ?, updated_at = ?
                WHERE id = ?
                """,
                (1 if enabled else 0, utc_now(), account_id),
            )
            connection.commit()
        return cursor.rowcount > 0

    def set_all_accounts_enabled(self, enabled: bool) -> int:
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE accounts SET enabled = ?, updated_at = ?",
                (1 if enabled else 0, utc_now()),
            )
            connection.commit()
            return cursor.rowcount

    def delete_account(self, account_id: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM accounts WHERE id = ?",
                (account_id,),
            )
            connection.commit()
        return cursor.rowcount > 0

    def delete_all_accounts(self) -> int:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM accounts")
            connection.commit()
            return cursor.rowcount

    def open_verification_incident(self, account_id: str, reason: str) -> str:
        incident_id = str(uuid4())
        now = utc_now()
        with self.connect() as connection:
            existing = connection.execute(
                """
                SELECT id FROM verification_incidents
                WHERE account_id = ? AND status = 'open'
                ORDER BY detected_at DESC LIMIT 1
                """,
                (account_id,),
            ).fetchone()
            if existing:
                return str(existing["id"])
            connection.execute(
                """
                INSERT INTO verification_incidents(
                    id, account_id, status, reason, detected_at
                ) VALUES(?, ?, 'open', ?, ?)
                """,
                (incident_id, account_id, reason, now),
            )
            connection.commit()
        return incident_id

    def resolve_verification_incidents(self, account_id: str) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE verification_incidents
                SET status = 'resolved', resolved_at = ?
                WHERE account_id = ? AND status = 'open'
                """,
                (utc_now(), account_id),
            )
            connection.commit()

    def create_video_task(
        self,
        account_id: str,
        keywords: Sequence[str],
        config: Dict[str, object],
    ) -> str:
        task_id = str(uuid4())
        now = utc_now()
        normalized = tuple(dict.fromkeys(item.strip() for item in keywords if item.strip()))
        if not normalized:
            raise ValueError("至少需要一个有效关键词")
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO video_tasks(
                    id, account_id, config_json, status, created_at, updated_at
                ) VALUES(?, ?, ?, 'pending', ?, ?)
                """,
                (
                    task_id,
                    account_id,
                    json.dumps(config, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
            connection.executemany(
                """
                INSERT INTO video_task_keywords(task_id, keyword, updated_at)
                VALUES(?, ?, ?)
                """,
                ((task_id, keyword, now) for keyword in normalized),
            )
            connection.commit()
        return task_id

    def count_video_tasks(self) -> int:
        with self.connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM video_tasks").fetchone()[0])

    def list_video_tasks(
        self, limit: Optional[int] = None, offset: int = 0
    ) -> List[VideoTaskRecord]:
        with self.connect() as connection:
            sql = """
                SELECT t.*, COALESCE(a.nickname, a.display_name, '') AS account_name,
                       GROUP_CONCAT(k.keyword, char(10)) AS keywords
                FROM video_tasks t
                LEFT JOIN accounts a ON a.id = t.account_id
                LEFT JOIN video_task_keywords k ON k.task_id = t.id
                GROUP BY t.id
                ORDER BY t.created_at DESC
            """
            if limit is None:
                rows = connection.execute(sql).fetchall()
            else:
                rows = connection.execute(
                    sql + " LIMIT ? OFFSET ?", (limit, offset)
                ).fetchall()
        return [self._video_task_from_row(row) for row in rows]

    def list_video_task_ids(self) -> List[str]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT id FROM video_tasks ORDER BY created_at DESC"
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def delete_video_tasks(self, task_ids: Sequence[str]) -> int:
        normalized = tuple(dict.fromkeys(str(item) for item in task_ids if item))
        if not normalized:
            return 0
        placeholders = ",".join("?" for _ in normalized)
        with self.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM video_tasks WHERE id IN ({})".format(placeholders),
                normalized,
            )
            connection.commit()
        return int(cursor.rowcount)

    def update_video_task_config(self, task_id: str, config: Dict[str, object]) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE video_tasks SET config_json = ?, updated_at = ? WHERE id = ?
                """,
                (json.dumps(config, ensure_ascii=False, sort_keys=True), utc_now(), task_id),
            )
            connection.commit()

    def get_video_task(self, task_id: str) -> Optional[VideoTaskRecord]:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT t.*, COALESCE(a.nickname, a.display_name, '') AS account_name,
                       GROUP_CONCAT(k.keyword, char(10)) AS keywords
                FROM video_tasks t
                LEFT JOIN accounts a ON a.id = t.account_id
                LEFT JOIN video_task_keywords k ON k.task_id = t.id
                WHERE t.id = ?
                GROUP BY t.id
                """,
                (task_id,),
            ).fetchone()
        return self._video_task_from_row(row) if row else None

    def list_unfinished_video_keywords(self, task_id: str) -> List[str]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT keyword FROM video_task_keywords
                WHERE task_id = ? AND status != 'success'
                ORDER BY rowid
                """,
                (task_id,),
            ).fetchall()
        return [str(row["keyword"]) for row in rows]

    def mark_video_task_running(self, task_id: str) -> None:
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE video_tasks
                SET status = 'running', error_message = '',
                    started_at = COALESCE(started_at, ?), finished_at = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, task_id),
            )
            connection.execute(
                """
                UPDATE video_task_keywords
                SET status = 'pending', error_message = '', updated_at = ?
                WHERE task_id = ? AND status NOT IN ('success')
                """,
                (now, task_id),
            )
            connection.commit()

    def finish_video_task(self, task_id: str, status: str, error_message: str = "") -> None:
        now = utc_now()
        finished_at = now if status in ("success", "failed", "canceled") else None
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE video_tasks
                SET status = ?, error_message = ?, finished_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, error_message[:500], finished_at, now, task_id),
            )
            connection.commit()

    def reserve_account_usage(
        self,
        account_id: str,
        task_type: str,
        max_usage: int,
        window_minutes: int,
    ) -> Optional[str]:
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(minutes=window_minutes)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT started_at FROM account_usage_events
                WHERE account_id = ? AND task_type = ? AND started_at >= ?
                ORDER BY started_at ASC
                """,
                (account_id, task_type, window_start.isoformat(timespec="seconds")),
            ).fetchall()
            if len(rows) >= max_usage:
                earliest = datetime.fromisoformat(str(rows[0]["started_at"]))
                available_at = earliest + timedelta(minutes=window_minutes)
                connection.rollback()
                return available_at.isoformat(timespec="seconds")
            connection.execute(
                """
                INSERT INTO account_usage_events(id, account_id, task_type, started_at)
                VALUES(?, ?, ?, ?)
                """,
                (str(uuid4()), account_id, task_type, now.isoformat(timespec="seconds")),
            )
            connection.commit()
        return None

    def reserve_available_account_usage(
        self,
        task_type: str,
        max_usage: int,
        window_minutes: int,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Atomically select a valid account and reserve one usage slot."""
        if max_usage <= 0 or window_minutes <= 0:
            raise ValueError("账号使用次数和时间窗口必须大于 0")
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(minutes=window_minutes)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT a.id, COUNT(u.id) AS usage_count,
                       MIN(u.started_at) AS earliest_usage,
                       MAX(u.started_at) AS latest_usage
                FROM accounts a
                LEFT JOIN account_usage_events u
                  ON u.account_id = a.id
                 AND u.task_type = ?
                 AND u.started_at >= ?
                WHERE a.session_status = ?
                  AND a.enabled = 1
                GROUP BY a.id
                ORDER BY usage_count ASC,
                         COALESCE(latest_usage, '') ASC,
                         a.updated_at DESC
                """,
                (
                    task_type,
                    window_start.isoformat(timespec="seconds"),
                    SessionStatus.VALID.value,
                ),
            ).fetchall()
            for row in rows:
                if int(row["usage_count"]) >= max_usage:
                    continue
                account_id = str(row["id"])
                connection.execute(
                    """
                    INSERT INTO account_usage_events(id, account_id, task_type, started_at)
                    VALUES(?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        account_id,
                        task_type,
                        now.isoformat(timespec="seconds"),
                    ),
                )
                connection.commit()
                return account_id, None

            available_times = []
            for row in rows:
                if not row["earliest_usage"]:
                    continue
                earliest = datetime.fromisoformat(str(row["earliest_usage"]))
                available_times.append(earliest + timedelta(minutes=window_minutes))
            connection.rollback()
        available_at = min(available_times) if available_times else None
        return (
            None,
            available_at.isoformat(timespec="seconds") if available_at else None,
        )

    def update_video_keyword(
        self,
        task_id: str,
        keyword: str,
        status: str,
        error_message: str = "",
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE video_task_keywords
                SET status = ?, error_message = ?, updated_at = ?
                WHERE task_id = ? AND keyword = ?
                """,
                (status, error_message[:500], utc_now(), task_id, keyword),
            )
            connection.commit()

    def save_video_batch(
        self,
        task_id: str,
        keyword: str,
        records: Sequence[VideoRecord],
    ) -> Tuple[int, int]:
        inserted = duplicate = 0
        now = utc_now()
        with self.connect() as connection:
            for record in records:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO videos(
                        aweme_id, description, create_time, nickname, uid, sec_uid,
                        unique_id, short_id, ip_label, gender, age,
                        recommend_count, admire_count, digg_count, comment_count,
                        collect_count, share_count, play_count,
                        first_collected_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.aweme_id,
                        record.description,
                        record.create_time,
                        record.nickname,
                        record.uid,
                        record.sec_uid,
                        record.unique_id,
                        record.short_id,
                        record.ip_label,
                        record.gender,
                        record.age,
                        record.recommend_count,
                        record.admire_count,
                        record.digg_count,
                        record.comment_count,
                        record.collect_count,
                        record.share_count,
                        record.play_count,
                        now,
                        now,
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                else:
                    duplicate += 1
                    # 重复入库时不能用空值把作者信息冲掉：新记录可能只带了
                    # aweme_id（二次采集/补评论），昵称、uid、sec_uid 为空。
                    existing = connection.execute(
                        "SELECT * FROM videos WHERE aweme_id = ?", (record.aweme_id,)
                    ).fetchone()

                    def _keep(value, column):
                        if value not in ("", None):
                            return value
                        return existing[column] if existing is not None else value

                    connection.execute(
                        """
                        UPDATE videos
                        SET description = ?, create_time = ?, nickname = ?, uid = ?,
                            sec_uid = ?, unique_id = ?, short_id = ?, ip_label = ?,
                            gender = ?, age = ?, recommend_count = ?, admire_count = ?,
                            digg_count = ?, comment_count = ?, collect_count = ?,
                            share_count = ?, play_count = ?, updated_at = ?
                        WHERE aweme_id = ?
                        """,
                        (
                            _keep(record.description, "description"),
                            record.create_time or (existing["create_time"] if existing else 0),
                            _keep(record.nickname, "nickname"),
                            _keep(record.uid, "uid"),
                            _keep(record.sec_uid, "sec_uid"),
                            _keep(record.unique_id, "unique_id"),
                            _keep(record.short_id, "short_id"),
                            _keep(record.ip_label, "ip_label"),
                            _keep(record.gender, "gender"),
                            record.age or (existing["age"] if existing else 0),
                            record.recommend_count,
                            record.admire_count,
                            record.digg_count,
                            record.comment_count,
                            record.collect_count,
                            record.share_count,
                            record.play_count,
                            now,
                            record.aweme_id,
                        ),
                    )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO video_task_results(
                        task_id, keyword, aweme_id, collected_at
                    ) VALUES(?, ?, ?, ?)
                    """,
                    (task_id, keyword, record.aweme_id, now),
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO video_keywords(
                        aweme_id, keyword, first_collected_at
                    ) VALUES(?, ?, ?)
                    """,
                    (record.aweme_id, keyword, now),
                )
            connection.execute(
                """
                UPDATE video_tasks
                SET collected_count = collected_count + ?,
                    duplicate_count = duplicate_count + ?, updated_at = ?
                WHERE id = ?
                """,
                (inserted, duplicate, now, task_id),
            )
            connection.execute(
                """
                UPDATE video_task_keywords
                SET collected_count = collected_count + ?,
                    duplicate_count = duplicate_count + ?, updated_at = ?
                WHERE task_id = ? AND keyword = ?
                """,
                (inserted, duplicate, now, task_id, keyword),
            )
            connection.commit()
        return inserted, duplicate

    def list_video_results(self, task_id: Optional[str] = None):
        with self.connect() as connection:
            if task_id:
                rows = connection.execute(
                    """
                    SELECT v.*, GROUP_CONCAT(DISTINCT r.keyword) AS keyword,
                           MAX(r.collected_at) AS collected_at
                    FROM video_task_results r
                    JOIN videos v ON v.aweme_id = r.aweme_id
                    WHERE r.task_id = ?
                    GROUP BY v.aweme_id
                    ORDER BY collected_at DESC
                    """,
                    (task_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT v.*, GROUP_CONCAT(DISTINCT k.keyword) AS keyword,
                           v.first_collected_at AS collected_at
                    FROM videos v
                    LEFT JOIN video_keywords k ON k.aweme_id = v.aweme_id
                    GROUP BY v.aweme_id
                    ORDER BY v.first_collected_at ASC, v.rowid ASC
                    """,
                ).fetchall()
        return [dict(row) for row in rows]

    def enqueue_all_comment_videos(self) -> Tuple[int, int]:
        with self.connect() as connection:
            videos = connection.execute(
                "SELECT aweme_id FROM videos ORDER BY first_collected_at DESC, rowid DESC"
            ).fetchall()
            return self._enqueue_comment_videos(connection, [str(row[0]) for row in videos])

    def enqueue_comment_videos(self, aweme_ids: Sequence[str]) -> Tuple[int, int]:
        """只入队指定的这些视频（视频页筛选后按当前结果推送用）。"""
        ids = [str(item) for item in aweme_ids if str(item or "").strip()]
        if not ids:
            return (0, 0)
        with self.connect() as connection:
            return self._enqueue_comment_videos(connection, ids)

    def enqueue_new_comment_videos(
        self, aweme_ids: Optional[Sequence[str]] = None
    ) -> Tuple[int, int]:
        """入队尚未进过队列的视频；给了 aweme_ids 就只在这些里挑。"""
        with self.connect() as connection:
            videos = connection.execute(
                """
                SELECT v.aweme_id FROM videos v
                LEFT JOIN comment_queue q ON q.aweme_id = v.aweme_id
                WHERE q.aweme_id IS NULL
                ORDER BY v.first_collected_at DESC, v.rowid DESC
                """
            ).fetchall()
            ids = [str(row[0]) for row in videos]
            if aweme_ids is not None:
                allowed = {str(item) for item in aweme_ids}
                ids = [item for item in ids if item in allowed]
            return self._enqueue_comment_videos(connection, ids)

    @staticmethod
    def _enqueue_comment_videos(
        connection: sqlite3.Connection, aweme_ids: Sequence[str]
    ) -> Tuple[int, int]:
        now = utc_now()
        inserted = duplicate = 0
        for aweme_id in aweme_ids:
            cursor = connection.execute(
                """
                INSERT INTO comment_queue(aweme_id, status, queued_at, updated_at)
                VALUES (?, 'pending', ?, ?)
                ON CONFLICT(aweme_id) DO UPDATE SET
                    status = 'pending', queued_at = excluded.queued_at,
                    updated_at = excluded.updated_at, error_message = ''
                WHERE comment_queue.status = 'removed'
                """,
                (aweme_id, now, now),
            )
            if cursor.rowcount:
                inserted += 1
            else:
                duplicate += 1
        connection.commit()
        return inserted, duplicate

    def list_comment_queue(self):
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT q.aweme_id, q.status, q.queued_at, q.updated_at,
                       q.error_message, v.description, v.nickname,
                       ('https://www.douyin.com/video/' || q.aweme_id) AS video_url,
                       COUNT(c.comment_id) AS comment_count
                FROM comment_queue q
                JOIN videos v ON v.aweme_id = q.aweme_id
                LEFT JOIN comments c ON c.aweme_id = q.aweme_id
                WHERE q.status != 'removed'
                GROUP BY q.aweme_id
                ORDER BY q.queued_at ASC, q.rowid ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def list_pending_comment_video_ids(self) -> List[str]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT aweme_id FROM comment_queue WHERE status IN "
                "('pending','failed','paused','collecting') "
                "ORDER BY CASE status WHEN 'paused' THEN 0 WHEN 'collecting' THEN 0 "
                "WHEN 'pending' THEN 1 ELSE 2 END, queued_at ASC, rowid ASC"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def update_comment_queue_status(
        self, aweme_id: str, status: str, error_message: str = ""
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE comment_queue SET status = ?, error_message = ?, updated_at = ? "
                "WHERE aweme_id = ?",
                (status, error_message[:400], utc_now(), aweme_id),
            )
            connection.commit()

    def remove_comment_queue_items(self, aweme_ids: Sequence[str]) -> int:
        normalized = tuple(dict.fromkeys(str(item) for item in aweme_ids if item))
        if not normalized:
            return 0
        deleted = 0
        with self.connect() as connection:
            for offset in range(0, len(normalized), 500):
                batch = normalized[offset : offset + 500]
                placeholders = ",".join("?" for _ in batch)
                cursor = connection.execute(
                    "UPDATE comment_queue SET status = 'removed', updated_at = ? "
                    "WHERE aweme_id IN ({}) AND status != 'removed'".format(placeholders),
                    (utc_now(), *batch),
                )
                deleted += max(0, int(cursor.rowcount))
            connection.commit()
        return deleted

    def save_comment_batch(self, records: Sequence[CommentRecord]) -> Tuple[int, int]:
        if not records:
            return 0, 0
        now = utc_now()
        inserted = duplicate = 0
        with self.connect() as connection:
            for item in records:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO comments(
                        aweme_id, comment_id, content, nickname, unique_id, uid, sec_uid, create_time,
                        digg_count, reply_count, parent_comment_id, root_comment_id,
                        reply_id, profile_signature, gender, ip_label, phone_contact,
                        phone_status, phone_checked_at, phone_attempts, phone_error,
                        wechat_contact, first_collected_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.aweme_id,
                        item.comment_id,
                        item.content,
                        item.nickname,
                        item.unique_id,
                        item.uid,
                        item.sec_uid,
                        item.create_time,
                        item.digg_count,
                        item.reply_count,
                        item.parent_comment_id,
                        item.root_comment_id,
                        item.reply_id,
                        item.profile_signature,
                        item.gender,
                        item.ip_label,
                        item.phone_contact,
                        "matched" if item.phone_contact else "pending",
                        now if item.phone_contact else None,
                        0,
                        "",
                        item.wechat_contact,
                        now,
                        now,
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                else:
                    duplicate += 1
                    if (
                        item.unique_id or item.sec_uid or item.profile_signature
                        or item.phone_contact or item.wechat_contact
                    ):
                        connection.execute(
                            """
                            UPDATE comments
                            SET sec_uid = CASE
                                    WHEN sec_uid = '' AND ? <> '' THEN ? ELSE sec_uid END,
                                unique_id = CASE
                                    WHEN unique_id = '' AND ? <> '' THEN ? ELSE unique_id END,
                                profile_signature = CASE
                                    WHEN profile_signature = '' AND ? <> '' THEN ? ELSE profile_signature END,
                                phone_contact = CASE
                                    WHEN phone_contact = '' AND ? <> '' THEN ? ELSE phone_contact END,
                                phone_status = CASE
                                    WHEN ? <> '' THEN 'matched' ELSE phone_status END,
                                phone_checked_at = CASE
                                    WHEN ? <> '' THEN ? ELSE phone_checked_at END,
                                wechat_contact = CASE
                                    WHEN wechat_contact = '' AND ? <> '' THEN ? ELSE wechat_contact END,
                                updated_at = ?
                            WHERE aweme_id = ? AND comment_id = ?
                            """,
                            (
                                item.sec_uid, item.sec_uid,
                                item.unique_id, item.unique_id,
                                item.profile_signature, item.profile_signature,
                                item.phone_contact, item.phone_contact,
                                item.phone_contact, item.phone_contact, now,
                                item.wechat_contact, item.wechat_contact,
                                now, item.aweme_id, item.comment_id,
                            ),
                        )
            connection.commit()
        return inserted, duplicate

    def enrich_comments_by_sec_uid(
        self,
        sec_uid: str,
        nickname: str = "",
        profile_signature: str = "",
        phone_contact: str = "",
        wechat_contact: str = "",
        unique_id: str = "",
    ) -> int:
        sec_uid = str(sec_uid or "").strip()
        if not sec_uid:
            return 0
        now = utc_now()
        with self.connect() as connection:
            cursor = connection.execute(
                """UPDATE comments SET
                    nickname = CASE WHEN nickname = '' AND ? <> '' THEN ? ELSE nickname END,
                    unique_id = CASE WHEN unique_id = '' AND ? <> '' THEN ? ELSE unique_id END,
                    profile_signature = CASE WHEN profile_signature = '' AND ? <> '' THEN ? ELSE profile_signature END,
                    phone_contact = CASE WHEN phone_contact = '' AND ? <> '' THEN ? ELSE phone_contact END,
                    phone_status = CASE WHEN ? <> '' THEN 'matched' ELSE phone_status END,
                    phone_checked_at = CASE WHEN ? <> '' THEN ? ELSE phone_checked_at END,
                    wechat_contact = CASE WHEN wechat_contact = '' AND ? <> '' THEN ? ELSE wechat_contact END,
                    updated_at = ?
                    WHERE sec_uid = ? AND (
                        (nickname = '' AND ? <> '') OR
                        (unique_id = '' AND ? <> '') OR
                        (profile_signature = '' AND ? <> '') OR
                        (phone_contact = '' AND ? <> '') OR
                        (wechat_contact = '' AND ? <> '')
                    )""",
                (
                    nickname, nickname, unique_id, unique_id, profile_signature, profile_signature,
                    phone_contact, phone_contact, phone_contact, phone_contact, now,
                    wechat_contact, wechat_contact, now, sec_uid, nickname, unique_id, profile_signature, phone_contact,
                    wechat_contact,
                ),
            )
            connection.commit()
            return max(0, int(cursor.rowcount))

    def get_cached_comment_profile(self, sec_uid: str):
        sec_uid = str(sec_uid or "").strip()
        if not sec_uid:
            return None
        with self.connect() as connection:
            row = connection.execute(
                """SELECT nickname, unique_id, profile_signature, phone_contact, wechat_contact
                   FROM comments WHERE sec_uid = ? AND profile_signature <> ''
                   ORDER BY updated_at DESC LIMIT 1""",
                (sec_uid,),
            ).fetchone()
        return dict(row) if row else None

    def list_comment_sec_uids_missing_phone(self) -> List[str]:
        """Return users that still need a phone lookup.

        ``empty`` means the profile was checked and had no number, so it is
        deliberately excluded from later runs. Transient HTTP failures remain
        retryable through the ``failed`` state.
        """
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT sec_uid FROM comments
                   WHERE sec_uid <> '' AND phone_contact = ''
                     AND COALESCE(phone_status, 'pending') IN ('pending', 'failed')
                   GROUP BY sec_uid ORDER BY MIN(rowid)"""
            ).fetchall()
        return [str(row["sec_uid"]) for row in rows if str(row["sec_uid"] or "").strip()]

    def find_local_phone_for_sec_uid(self, sec_uid: str) -> str:
        """Find a mobile number already present in stored comment/profile text."""
        sec_uid = str(sec_uid or "").strip()
        if not sec_uid:
            return ""
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT content, nickname, profile_signature FROM comments
                   WHERE sec_uid = ? ORDER BY rowid ASC""", (sec_uid,)
            ).fetchall()
        for row in rows:
            for value in row:
                match = _PHONE_PATTERN.search(str(value or ""))
                if match:
                    phone = re.sub(r"[\s-]", "", match.group(0))
                    if len(phone) == 11:
                        return phone
        return ""

    def mark_phone_attempt(self, sec_uid: str, status: str, error_message: str = "") -> int:
        """Persist the result of one profile lookup for every comment by user."""
        sec_uid = str(sec_uid or "").strip()
        if not sec_uid:
            return 0
        status = status if status in {"matched", "empty", "failed"} else "failed"
        now = utc_now()
        with self.connect() as connection:
            cursor = connection.execute(
                """UPDATE comments SET phone_status = ?, phone_checked_at = ?,
                    phone_attempts = COALESCE(phone_attempts, 0) + 1,
                    phone_error = ?, updated_at = ? WHERE sec_uid = ?""",
                (status, now, str(error_message or "")[:400], now, sec_uid),
            )
            connection.commit()
            return max(0, int(cursor.rowcount))

    def list_comments(self, aweme_id: Optional[str] = None):
        with self.connect() as connection:
            if aweme_id:
                rows = connection.execute(
                    "SELECT * FROM comments WHERE aweme_id = ? "
                    "ORDER BY create_time DESC, rowid DESC",
                    (aweme_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM comments ORDER BY first_collected_at ASC, rowid ASC"
                ).fetchall()
        return [dict(row) for row in rows]

    def comment_change_marker(self):
        """采集增量刷新用的游标：(最大 rowid, 最大 updated_at)。"""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(rowid), 0) AS max_rowid, "
                "COALESCE(MAX(updated_at), '') AS max_updated FROM comments"
            ).fetchone()
        return int(row["max_rowid"] or 0), str(row["max_updated"] or "")

    def list_comments_changed_since(self, last_rowid: int = 0):
        """只取 rowid 大于游标的新评论，供采集过程中的增量刷新使用。

        资料回填是 UPDATE、不产生新 rowid，走 list_comments_by_sec_uids() 单独取，
        避免依赖只有秒级精度的 updated_at 造成漏取或重复取。
        """
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT rowid AS _rowid, * FROM comments "
                "WHERE rowid > ? ORDER BY rowid ASC",
                (int(last_rowid or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_comments_by_sec_uids(self, sec_uids):
        """按 sec_uid 取评论，用于资料回填后刷新已显示行的简介等信息。"""
        wanted = [str(value or "").strip() for value in (sec_uids or [])]
        wanted = [value for value in wanted if value]
        if not wanted:
            return []
        placeholders = ",".join("?" for _ in wanted)
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT rowid AS _rowid, * FROM comments "
                "WHERE sec_uid IN ({}) ORDER BY rowid ASC".format(placeholders),
                wanted,
            ).fetchall()
        return [dict(row) for row in rows]

    def count_comments(self, aweme_id: Optional[str] = None) -> int:
        with self.connect() as connection:
            if aweme_id:
                row = connection.execute(
                    "SELECT COUNT(*) FROM comments WHERE aweme_id = ?", (aweme_id,)
                ).fetchone()
            else:
                row = connection.execute("SELECT COUNT(*) FROM comments").fetchone()
        return int(row[0])

    def delete_comments(self, keys: Sequence[Tuple[str, str]]) -> int:
        normalized = tuple(dict.fromkeys(
            (str(aweme_id), str(comment_id))
            for aweme_id, comment_id in keys
            if aweme_id and comment_id
        ))
        if not normalized:
            return 0
        deleted = 0
        with self.connect() as connection:
            for offset in range(0, len(normalized), 400):
                batch = normalized[offset : offset + 400]
                cursor = connection.executemany(
                    "DELETE FROM comments WHERE aweme_id = ? AND comment_id = ?",
                    batch,
                )
                deleted += max(0, int(cursor.rowcount))
            # 被删评论对应的视频要从队列里放开：否则队列仍是 completed，
            # enqueue_new_comment_videos 不会再收它们，等于永久无法重采。
            aweme_ids = tuple(dict.fromkeys(item[0] for item in normalized))
            for offset in range(0, len(aweme_ids), 400):
                batch = aweme_ids[offset : offset + 400]
                connection.execute(
                    "UPDATE comment_queue SET status = 'removed', updated_at = ? "
                    "WHERE aweme_id IN ({})".format(",".join("?" for _ in batch)),
                    (utc_now(),) + batch,
                )
            connection.commit()
        return deleted

    def delete_all_comments(self) -> int:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM comments")
            deleted = max(0, int(cursor.rowcount))
            # 清空评论后同样放开队列，否则这些视频永远无法重新入队。
            connection.execute(
                "UPDATE comment_queue SET status = 'removed', updated_at = ?", (utc_now(),)
            )
            connection.commit()
        return deleted

    def previously_collected_keyword_counts(
        self, keywords: Sequence[str]
    ) -> Dict[str, int]:
        normalized = tuple(dict.fromkeys(item.strip() for item in keywords if item.strip()))
        if not normalized:
            return {}
        counts: Dict[str, int] = {}
        with self.connect() as connection:
            for offset in range(0, len(normalized), 500):
                batch = normalized[offset : offset + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    """
                    SELECT h.keyword, COUNT(DISTINCT k.aweme_id) AS video_count
                    FROM (
                        SELECT keyword FROM video_task_keywords
                        WHERE keyword IN ({})
                          AND (status != 'pending' OR collected_count > 0 OR duplicate_count > 0)
                        UNION
                        SELECT keyword FROM video_keywords WHERE keyword IN ({})
                    ) h
                    LEFT JOIN video_keywords k ON k.keyword = h.keyword
                    GROUP BY h.keyword
                    """.format(placeholders, placeholders),
                    (*batch, *batch),
                ).fetchall()
                counts.update(
                    {str(row["keyword"]): int(row["video_count"]) for row in rows}
                )
        return counts

    def delete_all_video_results(
        self, aweme_ids: Optional[Sequence[str]] = None
    ) -> int:
        with self.connect() as connection:
            if aweme_ids is None:
                cursor = connection.execute("DELETE FROM videos")
                # 结果删光了，任务计数也要归零，否则任务页还显示「采到 N 条」。
                connection.execute(
                    "UPDATE video_tasks SET collected_count = 0, duplicate_count = 0"
                )
                connection.commit()
                return max(0, int(cursor.rowcount))
            normalized = tuple(dict.fromkeys(str(item) for item in aweme_ids if item))
            if not normalized:
                return 0
            deleted = 0
            for offset in range(0, len(normalized), 500):
                batch = normalized[offset : offset + 500]
                placeholders = ",".join("?" for _ in batch)
                cursor = connection.execute(
                    "DELETE FROM videos WHERE aweme_id IN ({})".format(placeholders),
                    batch,
                )
                deleted += max(0, int(cursor.rowcount))
            # 按 aweme_id 删除时同样按剩余结果重算任务计数。
            connection.execute(
                """UPDATE video_tasks
                   SET collected_count = (
                       SELECT COUNT(*) FROM video_task_results r
                       WHERE r.task_id = video_tasks.id
                   )"""
            )
            connection.commit()
            return deleted

    def delete_video_results(
        self, task_id: str, aweme_ids: Optional[Sequence[str]] = None
    ) -> int:
        with self.connect() as connection:
            if aweme_ids is None:
                cursor = connection.execute(
                    "DELETE FROM video_task_results WHERE task_id = ?", (task_id,)
                )
            else:
                normalized = tuple(
                    dict.fromkeys(str(item) for item in aweme_ids if item)
                )
                if not normalized:
                    return 0
                deleted = 0
                for offset in range(0, len(normalized), 500):
                    batch = normalized[offset : offset + 500]
                    placeholders = ",".join("?" for _ in batch)
                    cursor = connection.execute(
                        "DELETE FROM video_task_results "
                        "WHERE task_id = ? AND aweme_id IN ({})".format(placeholders),
                        (task_id, *batch),
                    )
                    deleted += max(0, int(cursor.rowcount))
            remaining = int(
                connection.execute(
                    "SELECT COUNT(DISTINCT aweme_id) FROM video_task_results "
                    "WHERE task_id = ?",
                    (task_id,),
                ).fetchone()[0]
            )
            connection.execute(
                "UPDATE video_tasks SET collected_count = ?, updated_at = ? WHERE id = ?",
                (remaining, utc_now(), task_id),
            )
            connection.commit()
        return deleted if aweme_ids is not None else int(cursor.rowcount)

    @staticmethod
    def _account_from_row(row: sqlite3.Row) -> AccountRecord:
        return AccountRecord(
            id=str(row["id"]),
            display_name=str(row["display_name"]),
            nickname=str(row["nickname"]),
            uid=str(row["uid"]),
            sec_uid=str(row["sec_uid"]),
            account_type=str(row["account_type"]),
            encrypted_storage_state=bytes(row["encrypted_storage_state"]),
            session_status=str(row["session_status"]),
            note=str(row["note"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_checked_at=str(row["last_checked_at"]) if row["last_checked_at"] else None,
            enabled=bool(row["enabled"]),
            proxy=str(row["proxy"] or "") if "proxy" in row.keys() else "",
        )

    @staticmethod
    def _video_task_from_row(row: sqlite3.Row) -> VideoTaskRecord:
        raw_keywords = str(row["keywords"] or "")
        return VideoTaskRecord(
            id=str(row["id"]),
            account_id=str(row["account_id"]) if row["account_id"] else None,
            account_name=str(row["account_name"] or ""),
            keywords=tuple(item for item in raw_keywords.split("\n") if item),
            config=json.loads(str(row["config_json"])),
            status=str(row["status"]),
            collected_count=int(row["collected_count"]),
            duplicate_count=int(row["duplicate_count"]),
            error_message=str(row["error_message"]),
            created_at=str(row["created_at"]),
            started_at=str(row["started_at"]) if row["started_at"] else None,
            finished_at=str(row["finished_at"]) if row["finished_at"] else None,
        )

