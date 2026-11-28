"""SQLite persistence for the automatic private-message reply (自动回复) feature.

Kept as a mixin so :class:`dyops.database.Database` stays focused on accounts,
videos and comments.  The reference product (挖客云) keeps this state per account:
polling rhythm, reply conditions, the card payload and the per-conversation
reply counters used to stop replying to the same person in one run.

Everything here is plain SQLite; the browser side never touches this module.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Dict, List, Optional, Sequence

from .private_targets import local_day_utc_range, utc_now


# 与参考实现「给每个账号单独配置」弹窗一致的默认值：
# 账号间隔 5s（3~120）、每账号会话 50（5~300）、单会话回复上限 30（1~100），
# 三个开关默认全开（仅回复已勾选 / 跳过自己话术 / 第一次扫出的用户不回复）。
AUTO_REPLY_DEFAULTS: Dict[str, object] = {
    "enabled": 1,
    "checked": 0,
    "interval_seconds": 5,
    "scan_limit": 50,
    "max_replies_per_conversation": 30,
    "only_checked": 0,
    "skip_self_snippet": 1,
    "skip_first_scan": 1,
    # 是否回复群聊。默认 0：群聊里自动发话术等于在别人群里打广告，
    # 既容易被踢也容易被举报，必须让用户明确勾选才开。
    "reply_group": 0,
    "keywords": "",
    "template_id": "",
    "send_card": 0,
    "card_title": "",
    "card_url": "",
    "card_delay_seconds": 1.1,
}

AUTO_REPLY_LIMITS: Dict[str, tuple] = {
    "interval_seconds": (3, 120),
    "scan_limit": (5, 300),
    "max_replies_per_conversation": (1, 100),
}

REPLY_STATE_SENT = "sent"
REPLY_STATE_FAILED = "failed"
REPLY_STATE_SKIPPED = "skipped"
# 已点击发送、但没等到回显：既不能当失败重发（会重复发给客户），
# 也不能当成功。单独一个状态，写回指纹后由人工核实。
REPLY_STATE_UNKNOWN = "unknown"
# 发送被平台拦截（需人工处理）：只停当前账号，其它账号继续监控。
REPLY_STATE_HALTED = "halted"

REPLY_STATE_LABELS = {
    REPLY_STATE_SENT: "已回复",
    REPLY_STATE_FAILED: "回复失败",
    REPLY_STATE_SKIPPED: "已跳过",
    REPLY_STATE_UNKNOWN: "结果未知（需核实）",
    REPLY_STATE_HALTED: "已暂停（需人工处理）",
}


def clamp_int(value: object, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = low
    return max(low, min(high, number))


def parse_keyword_lines(raw: object) -> List[str]:
    """关键词一行一个。空行忽略；重复项按首次出现去重。"""
    seen = set()
    keywords: List[str] = []
    for line in str(raw or "").replace("，", "\n").replace(",", "\n").splitlines():
        text = line.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        keywords.append(text)
    return keywords


def normalize_auto_reply_config(values: Optional[Dict[str, object]]) -> Dict[str, object]:
    config = dict(AUTO_REPLY_DEFAULTS)
    for key, value in (values or {}).items():
        if key in config:
            config[key] = value
    for key, (low, high) in AUTO_REPLY_LIMITS.items():
        config[key] = clamp_int(config[key], low, high)
    for key in ("only_checked", "skip_self_snippet", "skip_first_scan", "send_card", "enabled", "reply_group"):
        config[key] = 1 if str(config[key]).strip() not in ("", "0", "False", "false", "None") else 0
    try:
        delay = float(config["card_delay_seconds"])
    except (TypeError, ValueError):
        delay = 1.1
    config["card_delay_seconds"] = max(0.2, min(10.0, delay))
    config["keywords"] = "\n".join(parse_keyword_lines(config["keywords"]))
    config["template_id"] = str(config["template_id"] or "")
    config["card_title"] = str(config["card_title"] or "")[:80]
    config["card_url"] = str(config["card_url"] or "")
    return config


class AutoReplyStoreMixin:
    """持久化自动回复的账号配置、会话状态与回复记录。"""

    @contextmanager
    def _auto_commit(self, immediate: bool = False):
        """写操作统一走这里：``Database.connect()`` 关闭连接时不会隐式提交。

        读操作用它也没有副作用（无写入时 commit 是空操作）。

        重试**只能发生在 yield 之前**：``@contextmanager`` 的生成器一旦在 yield
        处收到调用方抛出的异常（throw），就不允许再 yield 第二次，否则 Python 会
        报「generator didn't stop after throw()」，把真正的错误完全盖掉。
        （之前就是踩了这个坑：调用方一句 SQL 出错 → throw 进生成器 → 这里捕获后
        继续下一轮 yield → 整个本轮异常被替换成那句看不懂的 generator 报错。）

        所以：
        - 连接建立 + 取写锁（``BEGIN IMMEDIATE``，immediate=True 时）放在 yield
          之前重试，锁冲突/只读在这一步就能发现并安全重来；
        - yield 之后只做一次 commit，失败就把真实错误交给调用方。
        """
        import time

        connection = None
        manager = None
        last_error = None
        for attempt in range(4):
            manager = self.connect()
            try:
                connection = manager.__enter__()
                if immediate:
                    # 先把写锁拿到手：多账号并行时写冲突会在这里暴露，
                    # 而不是等语句执行到一半才报 readonly/locked。
                    connection.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as error:
                last_error = error
                connection = None
                if manager is not None:
                    try:
                        manager.__exit__(None, None, None)
                    except Exception:  # noqa: BLE001 - 关闭失败不影响重试
                        pass
                    manager = None
                text = str(error).lower()
                transient = any(
                    key in text for key in ("readonly", "read-only", "locked", "busy")
                )
                if not transient or attempt == 3:
                    raise
                time.sleep(0.3 * (attempt + 1))
        else:
            if last_error is not None:
                raise last_error

        try:
            yield connection
            connection.commit()
        finally:
            if manager is not None:
                manager.__exit__(None, None, None)

    def ensure_auto_reply_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS auto_reply_configs (
                account_id TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
                enabled INTEGER NOT NULL DEFAULT 1,
                interval_seconds INTEGER NOT NULL DEFAULT 5,
                scan_limit INTEGER NOT NULL DEFAULT 50,
                max_replies_per_conversation INTEGER NOT NULL DEFAULT 30,
                only_checked INTEGER NOT NULL DEFAULT 0,
                skip_self_snippet INTEGER NOT NULL DEFAULT 1,
                skip_first_scan INTEGER NOT NULL DEFAULT 1,
                reply_group INTEGER NOT NULL DEFAULT 0,
                keywords TEXT NOT NULL DEFAULT '',
                template_id TEXT NOT NULL DEFAULT '',
                send_card INTEGER NOT NULL DEFAULT 0,
                card_title TEXT NOT NULL DEFAULT '',
                card_url TEXT NOT NULL DEFAULT '',
                card_delay_seconds REAL NOT NULL DEFAULT 1.0,
                checked INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auto_reply_conversations (
                account_id TEXT NOT NULL,
                conversation_key TEXT NOT NULL,
                peer_name TEXT NOT NULL DEFAULT '',
                conversation_id TEXT NOT NULL DEFAULT '',
                last_fingerprint TEXT NOT NULL DEFAULT '',
                reply_count INTEGER NOT NULL DEFAULT 0,
                baseline_done INTEGER NOT NULL DEFAULT 0,
                checked INTEGER NOT NULL DEFAULT 1,
                last_unread INTEGER NOT NULL DEFAULT 0,
                last_reply_at TEXT,
                last_replied_fingerprint TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (account_id, conversation_key)
            );

            CREATE TABLE IF NOT EXISTS auto_reply_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                account_name TEXT NOT NULL DEFAULT '',
                conversation_key TEXT NOT NULL DEFAULT '',
                peer_name TEXT NOT NULL DEFAULT '',
                conversation_id TEXT NOT NULL DEFAULT '',
                inbound_text TEXT NOT NULL DEFAULT '',
                reply_text TEXT NOT NULL DEFAULT '',
                card_text TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'sent',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_auto_reply_records_time
                ON auto_reply_records(created_at);
            CREATE INDEX IF NOT EXISTS idx_auto_reply_records_account
                ON auto_reply_records(account_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_auto_reply_conv_account
                ON auto_reply_conversations(account_id);
            """
        )
        # 老库补列：记住「已经回复过哪一条摘要」，用于挡住同一会话被反复回复
        # （列表里未读角标没清掉时，每轮扫描都会把它当成新消息再回一遍）。
        columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(auto_reply_conversations)")
        }
        if "last_replied_fingerprint" not in columns:
            connection.execute(
                "ALTER TABLE auto_reply_conversations "
                "ADD COLUMN last_replied_fingerprint TEXT NOT NULL DEFAULT ''"
            )
        # 老库补列：是否回复群聊。默认 0（不回复），与新建库一致——
        # 老用户升级后不该突然开始往群里发话术。
        config_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(auto_reply_configs)")
        }
        if "reply_group" not in config_columns:
            connection.execute(
                "ALTER TABLE auto_reply_configs ADD COLUMN reply_group INTEGER NOT NULL DEFAULT 0"
            )

    # ------------------------------------------------------------------ 配置

    def get_auto_reply_config(self, account_id: str) -> Dict[str, object]:
        with self._auto_commit() as connection:
            row = connection.execute(
                "SELECT * FROM auto_reply_configs WHERE account_id = ?", (str(account_id),)
            ).fetchone()
        return normalize_auto_reply_config(dict(row) if row else None)

    def list_auto_reply_configs(self) -> Dict[str, Dict[str, object]]:
        with self._auto_commit() as connection:
            rows = connection.execute("SELECT * FROM auto_reply_configs").fetchall()
        return {row["account_id"]: normalize_auto_reply_config(dict(row)) for row in rows}

    def save_auto_reply_config(self, account_id: str, values: Dict[str, object]) -> Dict[str, object]:
        config = normalize_auto_reply_config({**self.get_auto_reply_config(account_id), **values})
        with self._auto_commit(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO auto_reply_configs (
                    account_id, enabled, interval_seconds, scan_limit,
                    max_replies_per_conversation, only_checked, skip_self_snippet,
                    skip_first_scan, reply_group, keywords, template_id, send_card,
                    card_title, card_url, card_delay_seconds, checked, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    interval_seconds = excluded.interval_seconds,
                    scan_limit = excluded.scan_limit,
                    max_replies_per_conversation = excluded.max_replies_per_conversation,
                    only_checked = excluded.only_checked,
                    skip_self_snippet = excluded.skip_self_snippet,
                    skip_first_scan = excluded.skip_first_scan,
                    reply_group = excluded.reply_group,
                    keywords = excluded.keywords,
                    template_id = excluded.template_id,
                    send_card = excluded.send_card,
                    card_title = excluded.card_title,
                    card_url = excluded.card_url,
                    card_delay_seconds = excluded.card_delay_seconds,
                    checked = excluded.checked,
                    updated_at = excluded.updated_at
                """,
                (
                    str(account_id), config["enabled"], config["interval_seconds"],
                    config["scan_limit"], config["max_replies_per_conversation"],
                    config["only_checked"], config["skip_self_snippet"],
                    config["skip_first_scan"], config["reply_group"],
                    config["keywords"], config["template_id"],
                    config["send_card"], config["card_title"], config["card_url"],
                    config["card_delay_seconds"], config["checked"], utc_now(),
                ),
            )
        return config

    def set_auto_reply_checked(self, account_ids: Sequence[str], checked: bool) -> None:
        """监控账号勾选状态单独存，重启后仍保持「仅回复已勾选」的判定。"""
        stamp = utc_now()
        with self._auto_commit(immediate=True) as connection:
            for account_id in account_ids:
                config = normalize_auto_reply_config(None)
                connection.execute(
                    """
                    INSERT INTO auto_reply_configs (
                        account_id, enabled, interval_seconds, scan_limit,
                        max_replies_per_conversation, only_checked, skip_self_snippet,
                        skip_first_scan, reply_group, keywords, template_id, send_card,
                        card_title, card_url, card_delay_seconds, checked, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(account_id) DO UPDATE SET
                        checked = excluded.checked, updated_at = excluded.updated_at
                    """,
                    (
                        str(account_id), config["enabled"], config["interval_seconds"],
                        config["scan_limit"], config["max_replies_per_conversation"],
                        config["only_checked"], config["skip_self_snippet"],
                        config["skip_first_scan"], config["reply_group"],
                        config["keywords"], config["template_id"],
                        config["send_card"], config["card_title"], config["card_url"],
                        config["card_delay_seconds"], 1 if checked else 0, stamp,
                    ),
                )

    # ------------------------------------------------------------- 会话状态

    def list_auto_reply_conversations(self, account_id: str) -> Dict[str, Dict[str, object]]:
        with self._auto_commit() as connection:
            rows = connection.execute(
                "SELECT * FROM auto_reply_conversations WHERE account_id = ?",
                (str(account_id),),
            ).fetchall()
        return {row["conversation_key"]: dict(row) for row in rows}

    def remember_auto_reply_conversation(
        self,
        account_id: str,
        conversation_key: str,
        peer_name: str = "",
        conversation_id: str = "",
        fingerprint: str = "",
        replied: bool = False,
        baseline_done: Optional[bool] = None,
        unread: int = 0,
        replied_fingerprint: Optional[str] = None,
    ) -> None:
        """记录一轮扫描结果：指纹用于判断「对方是否又发了新内容」，计数用于单会话上限。

        ``replied_fingerprint`` 记的是「这条摘要已经处理过」：真正回出去时传，
        跳过时也传（比如最后一条是自己发的、没什么可回），下一轮列表里的未读
        角标要还没刷掉，就靠它认出「这条已经处理过了」，不再打开一次会话。
        """
        stamp = utc_now()
        with self._auto_commit(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO auto_reply_conversations (
                    account_id, conversation_key, peer_name, conversation_id,
                    last_fingerprint, reply_count, baseline_done, last_unread,
                    last_reply_at, last_replied_fingerprint, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account_id, conversation_key) DO UPDATE SET
                    peer_name = excluded.peer_name,
                    conversation_id = CASE WHEN excluded.conversation_id <> ''
                        THEN excluded.conversation_id ELSE auto_reply_conversations.conversation_id END,
                    last_fingerprint = excluded.last_fingerprint,
                    reply_count = auto_reply_conversations.reply_count + excluded.reply_count,
                    baseline_done = CASE WHEN ? IS NULL THEN auto_reply_conversations.baseline_done
                        ELSE excluded.baseline_done END,
                    last_unread = excluded.last_unread,
                    last_reply_at = CASE WHEN excluded.reply_count > 0
                        THEN excluded.last_reply_at ELSE auto_reply_conversations.last_reply_at END,
                    last_replied_fingerprint = CASE WHEN excluded.last_replied_fingerprint <> ''
                        THEN excluded.last_replied_fingerprint
                        ELSE auto_reply_conversations.last_replied_fingerprint END,
                    updated_at = excluded.updated_at
                """,
                (
                    str(account_id), str(conversation_key), str(peer_name or ""),
                    str(conversation_id or ""), str(fingerprint or ""), 1 if replied else 0,
                    1 if baseline_done else 0, int(unread or 0),
                    stamp if replied else None,
                    str(replied_fingerprint or ""),
                    stamp,
                    None if baseline_done is None else (1 if baseline_done else 0),
                ),
            )

    def set_auto_reply_conversation_checked(
        self, account_id: str, conversation_key: str, checked: bool,
    ) -> None:
        """「仅回复已勾选」用的会话白名单：在「会话用户」里勾/取消就写回这里。"""
        with self._auto_commit(immediate=True) as connection:
            connection.execute(
                "UPDATE auto_reply_conversations SET checked = ?, updated_at = ? "
                "WHERE account_id = ? AND conversation_key = ?",
                (1 if checked else 0, utc_now(), str(account_id), str(conversation_key)),
            )

    def reset_auto_reply_conversation_counters(self, account_id: str = "") -> int:
        with self._auto_commit(immediate=True) as connection:
            if account_id:
                cursor = connection.execute(
                    "UPDATE auto_reply_conversations SET reply_count = 0, updated_at = ? "
                    "WHERE account_id = ?",
                    (utc_now(), str(account_id)),
                )
            else:
                cursor = connection.execute(
                    "UPDATE auto_reply_conversations SET reply_count = 0, updated_at = ?",
                    (utc_now(),),
                )
        return cursor.rowcount or 0

    def delete_auto_reply_conversations_for(self, pairs) -> int:
        """按 (account_id, conversation_key) 精确删除会话状态（右键删除用）。"""
        cleaned = []
        for item in pairs or []:
            if isinstance(item, (tuple, list)) and len(item) == 2 and item[0] and item[1]:
                cleaned.append((str(item[0]), str(item[1])))
        if not cleaned:
            return 0
        removed = 0
        with self._auto_commit(immediate=True) as connection:
            for account_id, key in cleaned:
                cursor = connection.execute(
                    "DELETE FROM auto_reply_conversations "
                    "WHERE account_id = ? AND conversation_key = ?",
                    (account_id, key),
                )
                removed += cursor.rowcount or 0
        return removed

    def delete_auto_reply_conversations(self, names) -> int:
        targets = [str(name) for name in (names or [])]
        if not targets:
            return 0
        placeholders = ",".join("?" for _ in targets)
        with self._auto_commit(immediate=True) as connection:
            cursor = connection.execute(
                "DELETE FROM auto_reply_conversations WHERE peer_name IN ({})".format(placeholders),
                targets,
            )
            return cursor.rowcount or 0

    def clear_auto_reply_conversations(self) -> int:
        with self._auto_commit(immediate=True) as connection:
            cursor = connection.execute("DELETE FROM auto_reply_conversations")
        return cursor.rowcount or 0

    # ------------------------------------------------------------- 回复记录

    def record_auto_reply(
        self,
        account_id: str,
        account_name: str,
        peer_name: str,
        inbound_text: str,
        reply_text: str,
        state: str,
        error: str = "",
        conversation_key: str = "",
        conversation_id: str = "",
        card_text: str = "",
    ) -> int:
        with self._auto_commit(immediate=True) as connection:
            cursor = connection.execute(
                """
                INSERT INTO auto_reply_records (
                    account_id, account_name, conversation_key, peer_name,
                    conversation_id, inbound_text, reply_text, card_text, state, error, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(account_id), str(account_name or ""), str(conversation_key or ""),
                    str(peer_name or ""), str(conversation_id or ""),
                    str(inbound_text or "")[:1000], str(reply_text or "")[:2000],
                    str(card_text or "")[:1000],
                    str(state or REPLY_STATE_SENT), str(error or "")[:500], utc_now(),
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_auto_reply_records(
        self, account_id: str = "", limit: int = 500,
    ) -> List[Dict[str, object]]:
        query = "SELECT * FROM auto_reply_records"
        params: list = []
        if account_id:
            query += " WHERE account_id = ?"
            params.append(str(account_id))
        query += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._auto_commit() as connection:
            rows = connection.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def auto_reply_today_count(self, account_id: str = "") -> int:
        # 按本地日统计：数据库存 UTC，早 8 点前用 UTC 日期会把当天算进昨天。
        start, end = local_day_utc_range()
        query = (
            "SELECT COUNT(*) AS total FROM auto_reply_records "
            "WHERE state = ? AND created_at >= ? AND created_at < ?"
        )
        params: list = [REPLY_STATE_SENT, start, end]
        if account_id:
            query += " AND account_id = ?"
            params.append(str(account_id))
        with self._auto_commit() as connection:
            row = connection.execute(query, params).fetchone()
        return int(row["total"] if row else 0)

    def clear_auto_reply_records(self) -> int:
        with self._auto_commit(immediate=True) as connection:
            cursor = connection.execute("DELETE FROM auto_reply_records")
        return cursor.rowcount or 0

    def delete_auto_reply_records(self, record_ids: Sequence[int]) -> int:
        ids = [int(value) for value in record_ids]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._auto_commit(immediate=True) as connection:
            cursor = connection.execute(
                "DELETE FROM auto_reply_records WHERE id IN ({})".format(placeholders), ids
            )
        return cursor.rowcount or 0

    def trim_auto_reply_history(self, limit: int) -> Dict[str, int]:
        """只保留最新 limit 条：回复记录 + 会话用户（不动模板/配置）。"""
        keep = max(1, int(limit))
        removed = {"records": 0, "conversations": 0}
        with self._auto_commit(immediate=True) as connection:
            cursor = connection.execute(
                "DELETE FROM auto_reply_records WHERE id NOT IN "
                "(SELECT id FROM auto_reply_records ORDER BY id DESC LIMIT ?)",
                (keep,),
            )
            removed["records"] = cursor.rowcount or 0
            # 注意：会话状态表（基线/指纹/计数）不能按日志条数裁剪，
            # 否则老会话被当新会话重新基线，计数限制也会失效。
        return removed

    # --------------------------------------------------------------- 设置项

    def get_auto_reply_templates_snapshot(self) -> List[Dict[str, str]]:
        """话术来源直接复用「私信内容」页的模板，避免维护两套话术。"""
        return self.list_private_message_templates()
