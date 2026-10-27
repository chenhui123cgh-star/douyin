"""Private-message target identity helpers shared by the database and UI.

A private-message user keeps exactly one target row. SecUID / UID / 抖音号 are the
identifiers that prove two rows are the same person; only when both sides lack all three
does the nickname become the deciding evidence.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Sequence


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# 私信目标按“同一用户只保留一条”处理：SecUID、UID、抖音号任一相同即视为同一目标；
# 三者都缺失时退回昵称匹配。
_PM_STRONG_FIELDS = ("sec_uid", "uid", "unique_id")
_PM_TARGET_COLUMNS = (
    "id", "dedup_key", "nickname", "unique_id", "uid", "sec_uid",
    "aweme_id", "sender_account", "sender_account_id", "sent_at", "status",
    "error_message", "message_id", "created_at", "updated_at",
)
PM_TARGET_SENT = "已发送"


def _clean_text(value: object) -> str:
    return str(value or "").strip()


def private_target_strong_keys(row: Dict[str, object]) -> List[str]:
    """Return every identifier that proves two private-message rows are the same user."""
    keys = []
    for field in ("dedup_key",) + _PM_STRONG_FIELDS:
        if field == "dedup_key":
            value = _clean_text(row.get("dedup_key"))
            if value and value == _clean_text(row.get("nickname")):
                continue
        else:
            value = _clean_text(row.get(field))
        if value and value not in keys:
            keys.append(value)
    return keys


def private_target_dedup_key(row: Dict[str, object]) -> str:
    for field in ("sec_uid", "uid", "unique_id", "nickname"):
        value = _clean_text(row.get(field))
        if value:
            return value
    return ""


def private_target_matches(row: Dict[str, object], keys: Sequence[str], nickname: str) -> bool:
    """Decide whether ``row`` and an incoming identity refer to the same user.

    When both sides carry identifiers (SecUID / UID / 抖音号) they must intersect. When
    either side has none, the nickname is the only evidence left, which is how a
    nickname-only target later upgraded to a full identity is still recognised.
    """
    row_keys = private_target_strong_keys(row)
    if row_keys and keys:
        return any(key in keys for key in row_keys)
    if not nickname:
        return False
    return _clean_text(row.get("nickname")) == nickname


def merge_private_target_row(keeper: Dict[str, object], extra: Dict[str, object]) -> bool:
    """Fill blank identity fields of ``keeper`` from ``extra``; never clears or resets state."""
    changed = False
    for field in ("sec_uid", "uid", "unique_id", "nickname", "aweme_id"):
        incoming = _clean_text(extra.get(field))
        if incoming and not _clean_text(keeper.get(field)):
            keeper[field] = incoming
            changed = True
    if (
        _clean_text(extra.get("status")) == PM_TARGET_SENT
        and _clean_text(keeper.get("status")) != PM_TARGET_SENT
    ):
        keeper["status"] = PM_TARGET_SENT
        keeper["sender_account"] = _clean_text(extra.get("sender_account")) or _clean_text(
            keeper.get("sender_account")
        )
        keeper["sent_at"] = _clean_text(extra.get("sent_at")) or _clean_text(keeper.get("sent_at"))
        keeper["sender_account_id"] = _clean_text(extra.get("sender_account_id"))
        keeper["message_id"] = _clean_text(extra.get("message_id"))
        changed = True
    return changed
