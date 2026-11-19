"""「直播截流」的本地存储：直播间、弹幕（按分钟聚合）、单房间规则。

跟私信/养号一样做成 mixin，Database 只负责在 initialize 里调一次 ensure_live_schema。
字段说明：
- live_rooms  : 在线人数 user_count、累计观看 total_user、点赞 like_count、开播时间 start_time、
                主播 uid/抖音号/简介/认证、封面、来源关键词、最近命中时间
- live_messages: 弹幕正文 + 用户 uid/抖音号/头像 + base_key（同一条弹幕的指纹）
                + repeat_count（同一分钟内被平台重推的次数）+ pushed（是否已推私信）
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Dict, List, Optional, Sequence, Tuple

from .private_targets import utc_now

_ROOM_TEXT_FIELDS = (
    "web_rid", "douyin_room_id", "title", "anchor_name", "anchor_sec_uid", "anchor_avatar",
    "anchor_uid", "anchor_short_id", "anchor_signature", "anchor_verify", "cover",
    "keyword", "account_id", "status", "rule_json",
)
_ROOM_NUM_FIELDS = ("user_count", "total_user", "like_count", "start_time")

_LIVE_ROOM_COLUMNS = (
    "room_id", "web_rid", "douyin_room_id", "title", "anchor_name", "anchor_sec_uid",
    "anchor_avatar", "anchor_uid", "anchor_short_id", "anchor_signature", "anchor_verify",
    "cover", "user_count", "total_user", "like_count", "start_time", "keyword",
    "account_id", "status", "rule_json", "added_at", "updated_at",
)

# 同一分钟内同一条弹幕合并，窗口结束另起一行，避免永久合并
MESSAGE_MERGE_WINDOW_SECONDS = 60


PROVINCES = frozenset({
    "北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江", "上海", "江苏",
    "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "广西",
    "海南", "重庆", "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海", "宁夏",
    "新疆", "台湾", "香港", "澳门",
})
SYSTEM_NICKNAMES = frozenset({"", "未知", "荣誉等级", "来了", "用户"})


def event_identity(event: Dict[str, str]) -> str:
    """用户身份：secUid > UID > 抖音号 > 昵称。去重就认这个。"""
    return (str(event.get("secUid") or "").strip()
            or str(event.get("uid") or "").strip()
            or str(event.get("displayId") or "").strip()
            or str(event.get("nickname") or "").strip())


def live_message_key(event: Dict[str, str]) -> str:
    """同一条弹幕的指纹：类型 + 用户身份 + 内容（不再掺昵称/时间）。"""
    raw = "{}|{}|{}".format(
        event.get("type") or "", event_identity(event), event.get("content") or "",
    )
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()


def live_message_row_key(event: Dict[str, str], at: Optional[float] = None) -> str:
    """行主键：认得出人的用户不再按分钟拆行（同一人同一句话只留一行，累加重复数）；
    认不出人的（没 secUid/UID/抖音号/昵称）才按分钟窗口拆。"""
    if event_identity(event):
        return live_message_key(event)
    bucket = int((at if at is not None else time.time()) // MESSAGE_MERGE_WINDOW_SECONDS)
    raw = "{}|{}".format(live_message_key(event), bucket)
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()


class LiveStoreMixin:
    # ------------------------------------------------------------------ schema
    def ensure_live_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS live_rooms (
                room_id TEXT PRIMARY KEY,
                web_rid TEXT NOT NULL DEFAULT '',
                douyin_room_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                anchor_name TEXT NOT NULL DEFAULT '',
                anchor_sec_uid TEXT NOT NULL DEFAULT '',
                anchor_avatar TEXT NOT NULL DEFAULT '',
                anchor_uid TEXT NOT NULL DEFAULT '',
                anchor_short_id TEXT NOT NULL DEFAULT '',
                anchor_signature TEXT NOT NULL DEFAULT '',
                anchor_verify TEXT NOT NULL DEFAULT '',
                cover TEXT NOT NULL DEFAULT '',
                user_count INTEGER NOT NULL DEFAULT 0,
                total_user INTEGER NOT NULL DEFAULT 0,
                like_count INTEGER NOT NULL DEFAULT 0,
                start_time INTEGER NOT NULL DEFAULT 0,
                keyword TEXT NOT NULL DEFAULT '',
                account_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                rule_json TEXT NOT NULL DEFAULT '',
                last_matched_at TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_live_rooms_status
                ON live_rooms(status, updated_at);

            CREATE TABLE IF NOT EXISTS live_messages (
                room_id TEXT NOT NULL,
                msg_key TEXT NOT NULL,
                base_key TEXT NOT NULL DEFAULT '',
                msg_type TEXT NOT NULL DEFAULT 'chat',
                nickname TEXT NOT NULL DEFAULT '',
                sec_uid TEXT NOT NULL DEFAULT '',
                user_id TEXT NOT NULL DEFAULT '',
                display_id TEXT NOT NULL DEFAULT '',
                avatar TEXT NOT NULL DEFAULT '',
                gender TEXT NOT NULL DEFAULT '',
                age INTEGER NOT NULL DEFAULT 0,
                region TEXT NOT NULL DEFAULT '',
                profile_checked_at TEXT NOT NULL DEFAULT '',
                identity TEXT NOT NULL DEFAULT '',
                signature TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                user_url TEXT NOT NULL DEFAULT '',
                repeat_count INTEGER NOT NULL DEFAULT 1,
                matched INTEGER NOT NULL DEFAULT 0,
                pushed INTEGER NOT NULL DEFAULT 0,
                account_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(room_id, msg_key)
            );
            CREATE INDEX IF NOT EXISTS idx_live_messages_matched
                ON live_messages(matched, created_at);
            """
        )
        # 老库补列：房间与弹幕都在演进，逐个补，补过就跳过。
        # 注意顺序——索引必须等列补完再建，否则老库上会直接报 no such column。

        room_columns = {
            str(row["name"]) for row in connection.execute("PRAGMA table_info(live_rooms)").fetchall()
        }
        for name, ddl in (
            ("last_matched_at", "TEXT NOT NULL DEFAULT ''"),
            ("last_error", "TEXT NOT NULL DEFAULT ''"),
            ("anchor_uid", "TEXT NOT NULL DEFAULT ''"),
            ("anchor_short_id", "TEXT NOT NULL DEFAULT ''"),
            ("anchor_signature", "TEXT NOT NULL DEFAULT ''"),
            ("anchor_verify", "TEXT NOT NULL DEFAULT ''"),
            ("total_user", "INTEGER NOT NULL DEFAULT 0"),
            ("like_count", "INTEGER NOT NULL DEFAULT 0"),
            ("start_time", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in room_columns:
                connection.execute(
                    "ALTER TABLE live_rooms ADD COLUMN {0} {1}".format(name, ddl)
                )
        message_columns = {
            str(row["name"]) for row in connection.execute("PRAGMA table_info(live_messages)").fetchall()
        }
        for name, ddl in (
            ("base_key", "TEXT NOT NULL DEFAULT ''"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("display_id", "TEXT NOT NULL DEFAULT ''"),
            ("avatar", "TEXT NOT NULL DEFAULT ''"),
            ("gender", "TEXT NOT NULL DEFAULT ''"),
            ("age", "INTEGER NOT NULL DEFAULT 0"),
            ("region", "TEXT NOT NULL DEFAULT ''"),
            ("profile_checked_at", "TEXT NOT NULL DEFAULT ''"),
            ("identity", "TEXT NOT NULL DEFAULT ''"),
            ("signature", "TEXT NOT NULL DEFAULT ''"),
            ("repeat_count", "INTEGER NOT NULL DEFAULT 1"),
            ("last_seen_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in message_columns:
                connection.execute(
                    "ALTER TABLE live_messages ADD COLUMN {0} {1}".format(name, ddl)
                )
        # 补完列再建索引（老库第一次升级时 base_key 就是这里才出现）
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_live_messages_base "
            "ON live_messages(room_id, base_key)"
        )
        # 历史脏数据：旧版本把没有昵称的消息写成「未知」。
        # 空内容的直接删（补不回来也没价值），其余把「未知」清空，等补资料填真名。
        connection.execute(
            "DELETE FROM live_messages WHERE nickname = '未知' AND content = ''"
        )
        # 身份列回填：secUid > UID > 抖音号 > 昵称
        connection.execute(
            "UPDATE live_messages SET identity = COALESCE("
            "NULLIF(sec_uid, ''), NULLIF(user_id, ''), NULLIF(display_id, ''), "
            "NULLIF(nickname, ''), '') WHERE identity = ''"
        )
        # 同一个人在同一个直播间只留最新的一条（按身份去重）
        connection.execute(
            "DELETE FROM live_messages WHERE identity <> '' AND rowid NOT IN ("
            "  SELECT MAX(rowid) FROM live_messages WHERE identity <> '' "
            "  GROUP BY room_id, identity)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_live_messages_identity "
            "ON live_messages(room_id, identity)"
        )
        # 系统标签昵称的行（荣誉等级/来了/未知）没有价值，直接删
        for nickname in ("荣誉等级", "来了", "未知"):
            connection.execute(
                "DELETE FROM live_messages WHERE nickname = ?", (nickname,)
            )
        # 地区只认省份，历史脏值（比如误写成「荣誉等级」）清空
        placeholders = ", ".join("?" for _ in PROVINCES)
        connection.execute(
            "UPDATE live_messages SET region = '' "
            "WHERE region <> '' AND region NOT IN ({0})".format(placeholders),
            list(PROVINCES),
        )
        connection.commit()

    # ------------------------------------------------------------------- rooms
    def upsert_live_rooms(self, rows: Sequence[Dict[str, object]]) -> int:
        """按 room_id 写入直播间；已存在就更新可变字段，不算新增。"""
        now = utc_now()
        inserted = 0
        with self.connect() as connection:
            for row in rows:
                room_id = str(row.get("room_id") or "").strip()
                if not room_id:
                    continue
                exists = connection.execute(
                    "SELECT 1 FROM live_rooms WHERE room_id = ?", (room_id,)
                ).fetchone()
                if exists:
                    assignments = []
                    values: List[object] = []
                    for field in _ROOM_TEXT_FIELDS:
                        assignments.append("{0} = COALESCE(NULLIF(?, ''), {0})".format(field))
                        values.append(str(row.get(field) or ""))
                    for field in _ROOM_NUM_FIELDS:
                        assignments.append(
                            "{0} = CASE WHEN ? > 0 THEN ? ELSE {0} END".format(field)
                        )
                        value = int(row.get(field) or 0)
                        values.extend([value, value])
                    values.extend([now, room_id])
                    connection.execute(
                        "UPDATE live_rooms SET {0}, updated_at = ? WHERE room_id = ?".format(
                            ", ".join(assignments)
                        ),
                        values,
                    )
                    continue
                connection.execute(
                    """
                    INSERT INTO live_rooms(
                        room_id, web_rid, douyin_room_id, title, anchor_name, anchor_sec_uid,
                        anchor_avatar, anchor_uid, anchor_short_id, anchor_signature, anchor_verify,
                        cover, user_count, total_user, like_count, start_time, keyword,
                        account_id, status, rule_json, last_matched_at, added_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)
                    """,
                    (
                        room_id,
                        str(row.get("web_rid") or ""),
                        str(row.get("douyin_room_id") or ""),
                        str(row.get("title") or ""),
                        str(row.get("anchor_name") or ""),
                        str(row.get("anchor_sec_uid") or ""),
                        str(row.get("anchor_avatar") or ""),
                        str(row.get("anchor_uid") or ""),
                        str(row.get("anchor_short_id") or ""),
                        str(row.get("anchor_signature") or ""),
                        str(row.get("anchor_verify") or ""),
                        str(row.get("cover") or ""),
                        int(row.get("user_count") or 0),
                        int(row.get("total_user") or 0),
                        int(row.get("like_count") or 0),
                        int(row.get("start_time") or 0),
                        str(row.get("keyword") or ""),
                        str(row.get("account_id") or ""),
                        str(row.get("status") or "pending"),
                        now, now,
                    ),
                )
                inserted += 1
            connection.commit()
        return inserted

    def list_live_rooms(self, status: Optional[str] = None) -> List[Dict[str, object]]:
        with self.connect() as connection:
            if status:
                rows = connection.execute(
                    "SELECT * FROM live_rooms WHERE status = ? ORDER BY updated_at DESC, rowid DESC",
                    (str(status),),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM live_rooms ORDER BY updated_at DESC, rowid DESC"
                ).fetchall()
        return [dict(row) for row in rows]

    def get_live_room(self, room_id: str) -> Optional[Dict[str, object]]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM live_rooms WHERE room_id = ?", (str(room_id),)
            ).fetchone()
        return dict(row) if row else None

    def update_live_room(self, room_id: str, **fields) -> int:
        """改状态/规则等单列，字段名走白名单，避免拼接注入；返回受影响行数。"""
        allowed = {
            key: value for key, value in fields.items()
            if key in _ROOM_TEXT_FIELDS or key == "user_count"
        }
        if not allowed:
            return 0
        assignments = ", ".join("{0} = ?".format(key) for key in allowed)
        values = list(allowed.values()) + [utc_now(), str(room_id)]
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE live_rooms SET {0}, updated_at = ? WHERE room_id = ?".format(assignments),
                values,
            )
            connection.commit()
        return int(cursor.rowcount or 0)

    def touch_live_room_matched(self, room_id: str) -> None:
        """记一下「这个房间最近一次命中的时间」。"""
        with self.connect() as connection:
            connection.execute(
                "UPDATE live_rooms SET last_matched_at = ? WHERE room_id = ?",
                (utc_now(), str(room_id)),
            )
            connection.commit()

    def delete_live_rooms(self, room_ids: Sequence[str]) -> int:
        ids = [str(item) for item in room_ids if str(item)]
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        with self.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM live_rooms WHERE room_id IN ({0})".format(placeholders), ids
            )
            connection.execute(
                "DELETE FROM live_messages WHERE room_id IN ({0})".format(placeholders), ids
            )
            connection.commit()
        return cursor.rowcount

    # ---------------------------------------------------------------- messages
    def save_live_messages(
        self,
        room_id: str,
        events: Sequence[Dict[str, object]],
        matched_keys: Sequence[str] = (),
        account_id: str = "",
    ) -> Tuple[int, int]:
        """落库弹幕；同一分钟内同一条重推只累加 repeat_count。返回 (新增, 合并)。"""
        now = utc_now()
        stamp = time.time()
        inserted = merged = 0
        matched_set = {str(item) for item in matched_keys}
        # 落库前做一次质量门：定位不到人的行不留
        #  1) 昵称空/未知/系统标签（荣誉等级、来了），且没有抖音号/UID → 补不回来也私信不了
        #  2) 否则保留（有 secUid 的后面还能补昵称）
        def _keep(event) -> bool:
            """系统标签昵称（荣誉等级/来了/未知/空）一律不入库——它们补不回来也没法私信。"""
            return str(event.get("nickname") or "").strip() not in SYSTEM_NICKNAMES
        events = [event for event in events if _keep(event)]
        with self.connect() as connection:
            for event in events:
                base_key = live_message_key(event)  # type: ignore[arg-type]
                row_key = live_message_row_key(event, stamp)  # type: ignore[arg-type]
                matched = 1 if (base_key in matched_set or event.get("matched")) else 0
                identity = event_identity(event)  # type: ignore[arg-type]
                existing = None
                if identity:
                    # 按身份去重：同一个人在同一个直播间只留最新一条
                    existing = connection.execute(
                        "SELECT msg_key FROM live_messages WHERE room_id = ? AND identity = ? "
                        "ORDER BY rowid DESC LIMIT 1",
                        (str(room_id), identity),
                    ).fetchone()
                if existing is None:
                    existing = connection.execute(
                        "SELECT msg_key FROM live_messages WHERE room_id = ? AND msg_key = ?",
                        (str(room_id), row_key),
                    ).fetchone()
                    if existing is not None:
                        identity = ""
                if existing:
                    merged += 1
                    # 同一身份再说话：内容/时间更新成最新，重复数 +1，身份字段不丢
                    connection.execute(
                        "UPDATE live_messages SET "
                        "msg_key = ?, base_key = ?, msg_type = ?, nickname = ?, content = ?, "
                        "avatar = CASE WHEN ? <> '' THEN ? ELSE avatar END, "
                        "user_url = CASE WHEN ? <> '' THEN ? ELSE user_url END, "
                        "repeat_count = repeat_count + 1, last_seen_at = ?, "
                        "matched = MAX(matched, ?), "
                        "sec_uid = CASE WHEN sec_uid = '' THEN ? ELSE sec_uid END, "
                        "display_id = CASE WHEN display_id = '' THEN ? ELSE display_id END, "
                        "user_id = CASE WHEN user_id = '' THEN ? ELSE user_id END, "
                        "identity = CASE WHEN identity = '' THEN ? ELSE identity END "
                        "WHERE room_id = ? AND msg_key = ?",
                        (
                            row_key, base_key, str(event.get("type") or "chat"),
                            str(event.get("nickname") or ""), str(event.get("content") or ""),
                            str(event.get("avatar") or ""), str(event.get("avatar") or ""),
                            str(event.get("userUrl") or ""), str(event.get("userUrl") or ""),
                            now, matched,
                            str(event.get("secUid") or ""),
                            "" if str(event.get("displayId") or "") in ("111111", "0") else str(event.get("displayId") or ""),
                            "" if str(event.get("uid") or "") in ("111111", "0") else str(event.get("uid") or ""),
                            identity,
                            str(room_id), str(existing[0]),
                        ),
                    )
                    continue
                inserted += 1
                sec_uid = str(event.get("secUid") or "")
                user_id = "" if str(event.get("uid") or "") in ("111111", "0") else str(event.get("uid") or "")
                display_id = "" if str(event.get("displayId") or "") in ("111111", "0") else str(event.get("displayId") or "")
                gender = str(event.get("gender") or "")
                # 地区只收省份白名单，防止把「荣誉等级」这种脏值写进来
                region = str(event.get("region") or "")
                if region and region not in PROVINCES:
                    region = ""
                # 同一个人的资料补过一次就复用：后面他的弹幕直接带上抖音号/UID/地区
                if sec_uid and not (display_id and user_id and region):
                    known = connection.execute(
                        "SELECT display_id, user_id, gender, region FROM live_messages "
                        "WHERE sec_uid = ? AND (display_id <> '' OR user_id <> '' OR region <> '') "
                        "ORDER BY rowid DESC LIMIT 1",
                        (sec_uid,),
                    ).fetchone()
                    if known:
                        display_id = display_id or str(known[0] or "")
                        user_id = user_id or str(known[1] or "")
                        gender = gender or str(known[2] or "")
                        region = region or str(known[3] or "")
                connection.execute(
                    """
                    INSERT INTO live_messages(
                        room_id, msg_key, base_key, msg_type, nickname, sec_uid, user_id,
                        display_id, avatar, gender, region, content, user_url, repeat_count,
                        matched, pushed, account_id, created_at, last_seen_at, identity
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0, ?, ?, ?, ?)
                    """,
                    (
                        str(room_id), row_key, base_key,
                        str(event.get("type") or "chat"),
                        str(event.get("nickname") or ""),
                        sec_uid, user_id, display_id,
                        str(event.get("avatar") or ""),
                        gender, region,
                        str(event.get("content") or ""),
                        str(event.get("userUrl") or ""),
                        matched, str(account_id or ""), now, now, identity,
                    ),
                )
            connection.commit()
        return inserted, merged

    def update_live_user_profile(
        self,
        sec_uid: str,
        gender: str = "",
        age: int = 0,
        signature: str = "",
        region: str = "",
        display_id: str = "",
        uid: str = "",
        nickname: str = "",
    ) -> int:
        """按 secUid 把资料回填到该用户的所有弹幕行（性别/年龄/地区/简介/抖音号）。"""
        if not str(sec_uid or "").strip():
            return 0
        assignments = []
        values: List[object] = []
        if gender:
            assignments.append("gender = ?")
            values.append(str(gender))
        if int(age or 0) > 0:
            assignments.append("age = ?")
            values.append(int(age))
        if signature:
            assignments.append("signature = ?")
            values.append(str(signature)[:200])
        if region:
            assignments.append("region = ?")
            values.append(str(region)[:40])
        if display_id:
            # 弹幕里常常没有抖音号，资料接口的 unique_id 就是它，回填一次
            assignments.append("display_id = ?")
            values.append(str(display_id)[:40])
        if uid:
            assignments.append("user_id = ?")
            values.append(str(uid)[:40])
        if nickname:
            # 只补「空 / 未知 / 打码(带 *)」的昵称，别覆盖已有的真名
            assignments.append(
                "nickname = CASE WHEN nickname = '' OR nickname LIKE '%*%' "
                "OR nickname = '未知' THEN ? ELSE nickname END"
            )
            values.append(str(nickname)[:60])
        if not assignments:
            return 0
        values.append(str(sec_uid))
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE live_messages SET {0} WHERE sec_uid = ?".format(", ".join(assignments)),
                values,
            )
            connection.commit()
        return int(cursor.rowcount or 0)

    def mark_live_profile_checked(self, sec_uids: Sequence[str]) -> int:
        """标记「这个 secUid 已经查过资料」（查了但平台没给数据也算查过，避免反复查）。"""
        wanted = [str(item) for item in sec_uids if str(item or "").strip()]
        if not wanted:
            return 0
        placeholders = ", ".join("?" for _ in wanted)
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE live_messages SET profile_checked_at = ? WHERE sec_uid IN ({0})".format(
                    placeholders
                ),
                [utc_now()] + wanted,
            )
            connection.commit()
        return int(cursor.rowcount or 0)

    def live_profiles_known(self, sec_uids: Sequence[str]) -> set:
        """返回「不用再补」的 secUid：查过（含平台没给数据）或三项都齐。"""
        wanted = [str(item) for item in sec_uids if str(item or "").strip()]
        if not wanted:
            return set()
        placeholders = ", ".join("?" for _ in wanted)
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT sec_uid FROM live_messages "
                "WHERE sec_uid IN ({0}) AND ("
                " profile_checked_at <> '' "
                " OR (display_id <> '' AND user_id <> '' AND region <> '')"
                ")".format(placeholders),
                wanted,
            ).fetchall()
        return {str(row[0]) for row in rows}

    def list_live_messages(
        self,
        room_id: Optional[str] = None,
        only_matched: bool = False,
        limit: int = 500,
        offset: int = 0,
    ) -> List[Dict[str, object]]:
        sql = "SELECT * FROM live_messages WHERE 1 = 1"
        params: List[object] = []
        if room_id:
            sql += " AND room_id = ?"
            params.append(str(room_id))
        if only_matched:
            sql += " AND matched = 1"
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def count_live_messages(self, room_id: Optional[str] = None, only_matched: bool = False) -> int:
        sql = "SELECT COUNT(*) AS total FROM live_messages WHERE 1 = 1"
        params: List[object] = []
        if room_id:
            sql += " AND room_id = ?"
            params.append(str(room_id))
        if only_matched:
            sql += " AND matched = 1"
        with self.connect() as connection:
            row = connection.execute(sql, params).fetchone()
        return int(row["total"]) if row else 0

    def mark_live_messages_pushed(self, keys: Sequence[Tuple[str, str]]) -> int:
        """按 (room_id, base_key) 标记已推送（base_key 是同一条弹幕的稳定指纹）。"""
        if not keys:
            return 0
        updated = 0
        with self.connect() as connection:
            for room_id, base_key in keys:
                cursor = connection.execute(
                    "UPDATE live_messages SET pushed = 1 WHERE room_id = ? AND base_key = ?",
                    (str(room_id), str(base_key)),
                )
                updated += cursor.rowcount
            connection.commit()
        return updated

    def delete_live_message_rows(self, room_id: str, row_keys: Sequence[str]) -> int:
        """按行主键删弹幕（界面右键「删除这条」）。"""
        keys = [str(item) for item in row_keys if str(item)]
        if not keys:
            return 0
        placeholders = ", ".join("?" for _ in keys)
        with self.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM live_messages WHERE room_id = ? AND msg_key IN ({0})".format(
                    placeholders
                ),
                [str(room_id)] + keys,
            )
            connection.commit()
        return cursor.rowcount

    def clear_live_messages(self, room_id: Optional[str] = None) -> int:
        with self.connect() as connection:
            if room_id:
                cursor = connection.execute(
                    "DELETE FROM live_messages WHERE room_id = ?", (str(room_id),)
                )
            else:
                cursor = connection.execute("DELETE FROM live_messages")
            connection.commit()
        return cursor.rowcount

    def live_room_counters(self) -> Dict[str, Dict[str, int]]:
        """每个直播间的弹幕数与命中数（含重复弹幕折算），列表页一次查完。"""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT room_id, COUNT(*) AS total, "
                "SUM(CASE WHEN matched = 1 THEN 1 ELSE 0 END) AS matched, "
                "COALESCE(SUM(repeat_count), 0) AS repeats FROM live_messages GROUP BY room_id"
            ).fetchall()
        # messages/matched 是「一行一条线索」，repeats 是平台重推多出来的量
        return {
            str(row["room_id"]): {
                "messages": int(row["total"] or 0),
                "matched": int(row["matched"] or 0),
                "repeats": int(row["repeats"] or 0),
            }
            for row in rows
        }

    # ------------------------------------------------------------------- rules
    def live_room_rules(self, room_id: str) -> Dict[str, object]:
        room = self.get_live_room(room_id)
        raw = str((room or {}).get("rule_json") or "")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save_live_room_rules(self, room_id: str, rules: Dict[str, object]) -> bool:
        """保存单房间规则；房间不在库里返回 False（界面要据此提示）。"""
        changed = self.update_live_room(room_id, rule_json=json.dumps(rules, ensure_ascii=False))
        return bool(changed)

    def clear_live_room_rules(self, room_id: str) -> bool:
        return bool(self.update_live_room(room_id, rule_json=""))
