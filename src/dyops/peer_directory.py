# -*- coding: utf-8 -*-
"""会话目录：把「页面上的会话名」映射回 ``conversation_id``，用于区分单聊与群聊。

为什么需要它
------------
私信列表的 DOM 行上**取不到任何身份**：实测 15 行的 ``data-*`` 属性全为空，
头像地址是 ``tos-cn-avt-0015_xxxx`` 这类 CDN 哈希（不含 sec_uid），没有 ``href``。
页面上只有会话名可用，而群摘要「昵称：内容」和单聊摘要长得一样，光看 DOM
分不出哪个是群。

但首屏接口 ``/v1/message/get_message_by_init`` 能给出每个会话的
``conversation_id`` 和参与者 uid / sec_uid；再用 ``user/profile/other``
把 sec_uid 换成昵称，就能**反过来用昵称把 DOM 行对回 id**：

    接口：conversation_id=0:1:77357279474:3336338821616451, sec_uid=MS4wLjAB...
    → profile 接口：nickname=三星堆
    → DOM 第 0 行「三星堆」= 0:1:77357279474:3336338821616451（单聊）

群聊的 id 是 19 位纯数字（如 ``7387665468544369171``），单聊是
``0:1:<自己uid>:<对方uid>``。所以只要能把 DOM 行对到 id，群聊/单聊就是
一次字符串判断，**不需要点开会话**。

实测（账号 14b454c0，45 个单聊会话）：45 条昵称全部拿到，DOM 15 行
15/15 对上。

判据的可靠性
------------
「名字对不上 = 群聊」这个推论只在**昵称全部拿到**时成立，所以这里同时给出
``complete`` 自检：只要有一个单聊的昵称没拿到，本轮就不做「对不上即群」的
推断，退回「点开后看 id」的二次校验，宁可多一次点击也不误杀单聊。
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Sequence

from .private_targets import utc_now

# 这里不 import avatars：那个模块拉着 PySide6，而本模块会被 database 层引用，
# 数据库初始化不该顺带把 Qt 拖进来。
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)


def cookies_header(cookies) -> str:  # noqa: ANN001 - storage_state 里的 cookies 列表
    return "; ".join(
        "{}={}".format(item.get("name"), item.get("value"))
        for item in (cookies or [])
        if item.get("name")
    )


PROFILE_API = (
    "https://www.douyin.com/aweme/v1/web/user/profile/other/"
    "?sec_user_id={}&publish_video_strategy_type=2"
)
NICKNAME_TIMEOUT = 10
# 一轮最多同时发几个昵称请求：太高容易被限流，太低首轮太慢（45 个会话实测 4 路约 8 秒）。
NICKNAME_WORKERS = 4

_ZW = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")
_SPACE = re.compile(r"\s+")
# 群聊 id：19 位纯数字。单聊是 0:1:<uid>:<uid>，含冒号，不会被这条命中。
_GROUP_ID = re.compile(r"^\d{10,}$")


def normalize_peer_name(name: object) -> str:
    """会话名归一：去零宽字符、去所有空白。

    DOM 里的名字掺着 ``\\u200c`` / ``\\u200d`` 这类零宽连接符（表情与
    「你好呀」这类话术里很常见），不清掉的话同一个名字和接口昵称永远对不上。
    """
    text = _ZW.sub("", str(name or ""))
    return _SPACE.sub("", text.replace("\xa0", " "))


def is_group_conversation_id(conversation_id: object) -> bool:
    """群聊 id 是纯数字；单聊 ``0:1:<自己uid>:<对方uid>`` 不是。"""
    return bool(_GROUP_ID.match(str(conversation_id or "").strip()))


def fetch_peer_nickname(sec_uid: str, cookies_header: str) -> str:
    """用 sec_uid 换昵称；拿不到返回空串（调用方据此判定本轮是否完备）。"""
    sec = str(sec_uid or "").strip()
    if not sec:
        return ""
    request = urllib.request.Request(
        PROFILE_API.format(urllib.parse.quote(sec)),
        headers={
            "User-Agent": _UA,
            "Referer": "https://www.douyin.com/",
            "Cookie": cookies_header or "",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=NICKNAME_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001 - 网络/限流都按「拿不到」处理，不打断主流程
        return ""
    user = payload.get("user") or {}
    return str(user.get("nickname") or "").strip()


class NicknameCache:
    """sec_uid → 昵称的本地缓存。

    昵称很少变，命中就不发请求；首次运行要为每个会话拉一次，之后每轮通常 0 次。
    失败的项不缓存，下一轮会重试（网络抖动不该被记成「没有昵称」）。
    """

    def __init__(self, values: Optional[Dict[str, str]] = None) -> None:
        self._values: Dict[str, str] = dict(values or {})
        self._lock = threading.Lock()
        self._fresh: Dict[str, str] = {}
        self.requests = 0
        self.hits = 0

    def get(self, sec_uid: str) -> str:
        sec = str(sec_uid or "").strip()
        if not sec:
            return ""
        with self._lock:
            if sec in self._values:
                self.hits += 1
                return self._values[sec]
        return ""

    def store(self, sec_uid: str, nickname: str) -> None:
        sec = str(sec_uid or "").strip()
        if not sec or not nickname:
            return
        with self._lock:
            self._values[sec] = nickname
            self._fresh[sec] = nickname
            self.requests += 1

    def drain(self) -> Dict[str, str]:
        """取出本轮新拿到的昵称（供落库），并清空待写集合。"""
        with self._lock:
            fresh = dict(self._fresh)
            self._fresh.clear()
        return fresh


class SessionDirectory:
    """一轮扫描用的会话索引：会话名 → conversation_id，并区分单聊/群聊。"""

    def __init__(self, known_groups: Optional[Dict[str, str]] = None) -> None:
        # 归一化昵称 → conversation_id（只放单聊：群的成员昵称对不上群名）
        self.by_name: Dict[str, str] = {}
        # 接口里出现的群会话 id
        self.group_ids: List[str] = []
        # 历史上点开后确认过的群（归一化群名 → 群 id）。白名单不完备时靠它兜底。
        self.known_groups: Dict[str, str] = dict(known_groups or {})
        self.private_total = 0
        self.private_named = 0
        self.error = ""

    @property
    def has_group(self) -> bool:
        return bool(self.group_ids)

    @property
    def complete(self) -> bool:
        """单聊昵称是否全部到手。

        只有完备时，「名字对不上」才能推成「这是群聊」。缺一个昵称就可能有
        一个单聊被误判成群而被跳过（客户等不到回复），代价比多点一次高得多。
        """
        return self.private_total > 0 and self.private_named >= self.private_total

    def conversation_id(self, name: object) -> str:
        return self.by_name.get(normalize_peer_name(name), "")

    def classify(self, name: object) -> Optional[bool]:
        """True = 群聊，False = 单聊，None = 判断不了（调用方按单聊处理）。

        ``None`` 一律按单聊走：少回一条群消息只是漏掉一次营销机会，
        把单聊误判成群则是客户永远收不到回复。
        """
        key = normalize_peer_name(name)
        if not key:
            return None
        if key in self.known_groups:
            return True
        if key in self.by_name:
            return False
        if self.complete and self.has_group:
            return True
        return None


def build_directory(
    rows: Sequence[Dict[str, object]],
    cookies_header: str,
    cache: Optional[NicknameCache] = None,
    known_groups: Optional[Dict[str, str]] = None,
) -> SessionDirectory:
    """由接口会话快照构建会话目录。

    ``rows`` 是 :func:`dyops.message_center_poll.poll_account` 的返回值。
    单聊按「对方 sec_uid → 昵称」建索引；群只记 id，不建名字索引（群的
    participants 是成员，拉出来的是成员昵称，不是群名，拿去对 DOM 只会误判）。
    """
    directory = SessionDirectory(known_groups)
    cache = cache or NicknameCache()
    pending: List[tuple] = []  # (归一化昵称占位, sec_uid)

    for row in rows or []:
        conversation_id = str(row.get("conversation_id") or "")
        if not conversation_id:
            continue
        if is_group_conversation_id(conversation_id):
            directory.group_ids.append(conversation_id)
            continue
        parts = conversation_id.split(":")
        if len(parts) < 4:
            # 既不是 4 段单聊也不是纯数字群：形态不认识，当群处理更安全
            directory.group_ids.append(conversation_id)
            continue
        directory.private_total += 1
        participants = row.get("participants") or {}
        peer_uid = str(row.get("peer_uid") or "")
        sec_uid = str(participants.get(peer_uid) or "") if isinstance(participants, dict) else ""
        if not sec_uid:
            continue
        cached = cache.get(sec_uid)
        if cached:
            directory.by_name.setdefault(normalize_peer_name(cached), conversation_id)
            directory.private_named += 1
        else:
            pending.append((sec_uid, conversation_id))

    if pending:
        def resolve(item):
            sec_uid, conversation_id = item
            return sec_uid, conversation_id, fetch_peer_nickname(sec_uid, cookies_header)

        try:
            with ThreadPoolExecutor(max_workers=NICKNAME_WORKERS) as pool:
                for sec_uid, conversation_id, nickname in pool.map(resolve, pending):
                    if not nickname:
                        continue
                    cache.store(sec_uid, nickname)
                    directory.by_name.setdefault(normalize_peer_name(nickname), conversation_id)
                    directory.private_named += 1
        except Exception as error:  # noqa: BLE001 - 建目录失败不该让整轮监控崩掉
            directory.error = "{}: {}".format(type(error).__name__, error)
    return directory


class PeerNicknameStoreMixin:
    """sec_uid → 昵称的持久缓存。

    没有缓存时，每个账号每轮都要为全部会话各发一次 profile 请求（45 个会话
    就是 45 次），既慢又容易触发限流。昵称几乎不变，落库后每轮只剩新增会话
    需要请求。
    """

    def ensure_peer_nickname_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS peer_nicknames (
                account_id TEXT NOT NULL,
                sec_uid TEXT NOT NULL,
                nickname TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (account_id, sec_uid)
            );

            CREATE TABLE IF NOT EXISTS group_peers (
                account_id TEXT NOT NULL,
                peer_name TEXT NOT NULL,
                conversation_id TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (account_id, peer_name)
            );
            """
        )

    def load_peer_nicknames(self, account_id: str) -> Dict[str, str]:
        with self._auto_commit() as connection:
            rows = connection.execute(
                "SELECT sec_uid, nickname FROM peer_nicknames WHERE account_id = ?",
                (str(account_id),),
            ).fetchall()
        return {str(row[0]): str(row[1]) for row in rows if row[1]}

    def save_peer_nicknames(self, account_id: str, values: Dict[str, str]) -> None:
        if not values:
            return
        stamp = utc_now()
        with self._auto_commit(immediate=True) as connection:
            connection.executemany(
                """
                INSERT INTO peer_nicknames (account_id, sec_uid, nickname, updated_at)
                VALUES (?,?,?,?)
                ON CONFLICT(account_id, sec_uid) DO UPDATE SET
                    nickname = excluded.nickname,
                    updated_at = excluded.updated_at
                """,
                [(str(account_id), str(sec), str(name), stamp) for sec, name in values.items()],
            )

    def load_group_peers(self, account_id: str) -> Dict[str, str]:
        """已确认是群聊的会话（归一化群名 → 群 id）。

        目录不完备时（个别昵称没拉到）靠它兜底：这些会话已经点开确认过一次，
        之后每轮直接跳过，不再点开、也不会再把群标成已读。
        """
        with self._auto_commit() as connection:
            rows = connection.execute(
                "SELECT peer_name, conversation_id FROM group_peers WHERE account_id = ?",
                (str(account_id),),
            ).fetchall()
        return {normalize_peer_name(row[0]): str(row[1] or "") for row in rows if row[0]}

    def remember_group_peer(self, account_id: str, peer_name: str, conversation_id: str = "") -> None:
        name = str(peer_name or "").strip()
        if not name:
            return
        with self._auto_commit(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO group_peers (account_id, peer_name, conversation_id, updated_at)
                VALUES (?,?,?,?)
                ON CONFLICT(account_id, peer_name) DO UPDATE SET
                    conversation_id = excluded.conversation_id,
                    updated_at = excluded.updated_at
                """,
                (str(account_id), name, str(conversation_id or ""), utc_now()),
            )

