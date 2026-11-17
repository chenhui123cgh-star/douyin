"""SQLite persistence for private-message templates and targets.

Kept as a mixin so :class:`dyops.database.Database` stays focused on accounts, videos and
comments while private-message storage lives next to the identity rules in
:mod:`dyops.private_targets`.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Optional, Sequence
from uuid import uuid4

from .private_targets import (
    PM_TARGET_SENT,
    _PM_TARGET_COLUMNS,
    _clean_text,
    merge_private_target_row,
    private_target_dedup_key,
    private_target_matches,
    private_target_strong_keys,
    utc_now,
)
from .sensitive_words import strip_zero_width


class PrivateMessageStoreMixin:
    def list_private_message_templates(self) -> List[Dict[str, str]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT id, name, content, created_at, updated_at, call_stats "
                "FROM private_message_templates ORDER BY updated_at DESC, name"
            ).fetchall()
        return [dict(row) for row in rows]

    def record_private_message_template_usage(
        self, template_id: str, line_indexes: Sequence[int],
    ) -> None:
        """Increment today's per-line call counts for a template.

        Counts are stored as JSON keyed by date; counts from previous days are
        discarded on the next use, so the label always reflects *today's* calls.
        """
        line_indexes = [int(index) for index in line_indexes if int(index) >= 0]
        if not line_indexes:
            return
        today = utc_now()[:10]
        with self.connect() as connection:
            row = connection.execute(
                "SELECT call_stats FROM private_message_templates WHERE id = ?",
                (str(template_id),),
            ).fetchone()
            counts: Dict[str, int] = {}
            if row and row["call_stats"]:
                try:
                    loaded = json.loads(row["call_stats"])
                except (TypeError, ValueError):
                    loaded = {}
                if isinstance(loaded, dict) and loaded.get("date") == today:
                    raw_counts = loaded.get("counts") or {}
                    if isinstance(raw_counts, dict):
                        counts = {
                            str(key): int(value)
                            for key, value in raw_counts.items()
                            if str(value).isdigit()
                        }
            for index in line_indexes:
                counts[str(index)] = int(counts.get(str(index), 0)) + 1
            payload = json.dumps({"date": today, "counts": counts}, ensure_ascii=False)
            connection.execute(
                "UPDATE private_message_templates SET call_stats = ?, updated_at = ? "
                "WHERE id = ?",
                (payload, utc_now(), str(template_id)),
            )
            connection.commit()

    @staticmethod
    def _template_call_stats(row: Dict[str, object]) -> Dict[str, int]:
        raw = row.get("call_stats") or ""
        try:
            loaded = json.loads(raw)
        except (TypeError, ValueError):
            loaded = {}
        if not isinstance(loaded, dict):
            return {}
        counts = loaded.get("counts") or {}
        if not isinstance(counts, dict):
            return {}
        return {
            str(key): int(value)
            for key, value in counts.items()
            if str(value).isdigit()
        }

    def save_private_message_template(self, name: str, content: str, template_id: str = "") -> str:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("模板名称不能为空")
        clean_content = str(content or "").strip()
        if not strip_zero_width(clean_content).strip():
            raise ValueError("模板内容不能为空")
        now = utc_now()
        template_id = template_id or str(uuid4())
        with self.connect() as connection:
            if connection.execute(
                "SELECT 1 FROM private_message_templates WHERE id = ?", (template_id,)
            ).fetchone():
                name_owner = connection.execute(
                    "SELECT id FROM private_message_templates WHERE name = ?", (clean_name,)
                ).fetchone()
                if name_owner and str(name_owner["id"]) != template_id:
                    raise ValueError("模板名称已存在")
                connection.execute(
                    "UPDATE private_message_templates SET name = ?, content = ?, updated_at = ? "
                    "WHERE id = ?",
                    (clean_name, clean_content, now, template_id),
                )
                connection.commit()
                return template_id
            connection.execute(
                """
                INSERT INTO private_message_templates(id, name, content, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at
                """,
                (template_id, clean_name, clean_content, now, now),
            )
            row = connection.execute(
                "SELECT id FROM private_message_templates WHERE name = ?", (clean_name,)
            ).fetchone()
            connection.commit()
        return str(row["id"] if row else template_id)

    def delete_private_message_template(self, template_id: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM private_message_templates WHERE id = ?", (str(template_id),)
            )
            connection.commit()
        return cursor.rowcount > 0

    def list_private_message_targets(self) -> List[Dict[str, str]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT {} FROM private_message_targets ORDER BY created_at, rowid".format(
                    ", ".join(_PM_TARGET_COLUMNS)
                )
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_private_message_targets(self, rows: Sequence[Dict[str, object]]) -> int:
        """Queue targets, keeping exactly one row per user.

        A target counts as already queued when SecUID, UID or 抖音号 matches; when either
        side lacks all three, the nickname is the only evidence left. Duplicates are
        skipped outright instead of being inserted again, so re-importing never creates a
        second row and an existing ``已发送`` target can never return to the queue.

        Returns the number of newly inserted targets.
        """
        now = utc_now()
        inserted = 0
        with self.connect() as connection:
            existing = [
                dict(row) for row in connection.execute(
                    "SELECT {} FROM private_message_targets ORDER BY created_at, rowid".format(
                        ", ".join(_PM_TARGET_COLUMNS)
                    )
                ).fetchall()
            ]
            for row in rows:
                payload = {field: _clean_text(row.get(field)) for field in _PM_TARGET_COLUMNS}
                dedup_key = payload["dedup_key"] or private_target_dedup_key(payload)
                if not dedup_key:
                    continue
                strong_keys = private_target_strong_keys(payload)
                if any(
                    private_target_matches(
                        target, strong_keys, _clean_text(payload.get("nickname"))
                    ) or _clean_text(target.get("dedup_key")) == dedup_key
                    for target in existing
                ):
                    continue
                target_id = payload["id"] or str(uuid4())
                connection.execute(
                    """
                    INSERT INTO private_message_targets(
                        id, dedup_key, nickname, unique_id, uid, sec_uid, aweme_id,
                        ip_label, sender_account, sender_account_id, sent_at, status,
                        error_message, message_id, created_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dedup_key) DO NOTHING
                    """,
                    (
                        target_id, dedup_key,
                        payload["nickname"], payload["unique_id"], payload["uid"],
                        payload["sec_uid"], payload["aweme_id"], payload["ip_label"],
                        payload["sender_account"], payload["sender_account_id"], payload["sent_at"],
                        payload["status"] or "待发送", payload["error_message"], payload["message_id"], now, now,
                    ),
                )
                existing.append(dict(
                    payload, id=target_id, dedup_key=dedup_key,
                    status=payload["status"] or "待发送",
                ))
                inserted += 1
            connection.commit()
        return inserted

    def update_private_message_targets(self, rows: Sequence[Dict[str, object]]) -> int:
        now = utc_now()
        updated = 0
        with self.connect() as connection:
            for row in rows:
                key = str(row.get("dedup_key") or "").strip()
                if not key:
                    continue
                cursor = connection.execute(
                    "UPDATE private_message_targets SET sender_account = ?, sender_account_id = ?, sent_at = ?, "
                    "status = ?, updated_at = ? WHERE dedup_key = ? AND status IN "
                    "('待发送','已分配（未发送）','未分配（超出上限）')",
                    (
                        str(row.get("sender_account") or ""), str(row.get("sender_account_id") or ""),
                        str(row.get("sent_at") or ""), str(row.get("status") or "待发送"), now, key,
                    ),
                )
                updated += cursor.rowcount
            connection.commit()
        return updated

    def delete_private_message_targets(self, dedup_keys: Optional[Sequence[str]] = None) -> int:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM private_message_runs WHERE status='running'").fetchone():
                raise ValueError("私信任务运行期间请先停止任务再删除目标")
            if dedup_keys is None:
                cursor = connection.execute("DELETE FROM private_message_targets")
            else:
                keys = [str(key).strip() for key in dedup_keys if str(key).strip()]
                if not keys:
                    return 0
                placeholders = ",".join("?" for _ in keys)
                cursor = connection.execute(
                    "DELETE FROM private_message_targets WHERE dedup_key IN ({})".format(placeholders),
                    keys,
                )
            connection.commit()
        return cursor.rowcount

    @staticmethod
    def _ensure_private_message_target_columns(connection: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(private_message_targets)").fetchall()
        }
        additions = {
            "sec_uid": "TEXT NOT NULL DEFAULT ''",
            "ip_label": "TEXT NOT NULL DEFAULT ''",
            "sender_account_id": "TEXT NOT NULL DEFAULT ''",
            "error_message": "TEXT NOT NULL DEFAULT ''",
            "message_id": "TEXT NOT NULL DEFAULT ''",
        }
        added_ip = False
        for name, declaration in additions.items():
            if name not in existing:
                connection.execute(
                    "ALTER TABLE private_message_targets ADD COLUMN {} {}".format(name, declaration)
                )
                if name == "ip_label":
                    added_ip = True
        if added_ip:
            # 一次性回填：老的目标行没有属地字段，用同一用户的评论文案补齐，
            # 避免升级后整列空白（按 sec_uid 关联，取不到就留空）。
            try:
                connection.execute(
                    """
                    UPDATE private_message_targets SET ip_label = COALESCE((
                        SELECT c.ip_label FROM comments c
                        WHERE c.sec_uid = private_message_targets.sec_uid
                          AND c.sec_uid <> '' AND c.ip_label <> ''
                        ORDER BY c.rowid DESC LIMIT 1
                    ), '')
                    WHERE ip_label = '' AND sec_uid <> ''
                    """
                )
            except sqlite3.Error:
                # comments 表还不存在（全新库第一次建表）时跳过回填即可。
                pass

    @staticmethod
    def _ensure_private_message_template_columns(connection: sqlite3.Connection) -> None:
        existing = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(private_message_templates)").fetchall()
        }
        additions = {
            "call_stats": "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in additions.items():
            if name not in existing:
                connection.execute(
                    "ALTER TABLE private_message_templates ADD COLUMN {} {}".format(name, declaration)
                )

    def _consolidate_private_message_targets(self, connection: sqlite3.Connection) -> int:
        """Collapse pre-existing duplicate private-message targets into one row per user.

        The row created first is kept; identity fields and any ``已发送`` state are merged
        into it before the duplicates are deleted. ``dedup_key`` is left untouched so the
        unique index can never be violated while merging.
        """
        rows = [
            dict(row) for row in connection.execute(
                "SELECT {} FROM private_message_targets ORDER BY created_at, rowid".format(
                    ", ".join(_PM_TARGET_COLUMNS)
                )
            ).fetchall()
        ]
        if not rows:
            return 0
        keepers: List[Dict[str, object]] = []
        merged_ids: List[List[str]] = []
        for stored in rows:
            target = None
            for keeper, extra_ids in zip(keepers, merged_ids):
                if private_target_matches(
                    keeper,
                    private_target_strong_keys(stored),
                    _clean_text(stored.get("nickname")),
                ):
                    target = keeper
                    extra_ids.append(stored["id"])
                    break
            if target is None:
                keepers.append(stored)
                merged_ids.append([stored["id"]])
            else:
                merge_private_target_row(target, stored)
        removed = 0
        now = utc_now()
        for keeper, ids in zip(keepers, merged_ids):
            if len(ids) == 1:
                continue
            connection.execute(
                "UPDATE private_message_targets SET nickname = ?, unique_id = ?, uid = ?, "
                "sec_uid = ?, aweme_id = ?, sender_account = ?, sender_account_id = ?, sent_at = ?, status = ?, "
                "error_message = ?, message_id = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    keeper["nickname"], keeper["unique_id"], keeper["uid"], keeper["sec_uid"],
                    keeper["aweme_id"], keeper["sender_account"], keeper.get("sender_account_id", ""),
                    keeper["sent_at"], keeper["status"], keeper.get("error_message", ""),
                    keeper.get("message_id", ""), now, ids[0],
                ),
            )
            placeholders = ",".join("?" for _ in ids[1:])
            cursor = connection.execute(
                "DELETE FROM private_message_targets WHERE id IN ({})".format(placeholders),
                tuple(ids[1:]),
            )
            removed += cursor.rowcount
        return removed
