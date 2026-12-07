from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class SessionStatus(str, Enum):
    UNKNOWN = "unknown"
    VALID = "valid"
    EXPIRED = "expired"
    NEEDS_HUMAN = "needs_human"
    ERROR = "error"


@dataclass(frozen=True)
class AccountProfile:
    nickname: str = ""
    uid: str = ""
    sec_uid: str = ""
    account_type: str = "unknown"

    @property
    def has_identity(self) -> bool:
        return bool(self.uid or self.sec_uid)


@dataclass(frozen=True)
class AccountRecord:
    id: str
    display_name: str
    nickname: str
    uid: str
    sec_uid: str
    account_type: str
    encrypted_storage_state: bytes
    session_status: str
    note: str
    created_at: str
    updated_at: str
    last_checked_at: Optional[str]
    # Disabled accounts keep their session but take no part in sending or
    # collection; the flag is on by default so existing rows keep working.
    enabled: bool = True
    # 代理选择：'' = 跟随全局，'direct' = 不用代理，其它 = 具体代理地址
    proxy: str = ""
    # 账号绑定的微信号：发私信时话术里可用 {微信号} 占位符跟随发送
    wechat: str = ""


@dataclass(frozen=True)
class CapturedSession:
    storage_state: Dict[str, Any]
    cookie_count: int
    captured_url: str
    profile: AccountProfile = AccountProfile()


@dataclass(frozen=True)
class SessionCheckResult:
    status: SessionStatus
    message: str
    storage_state: Optional[Dict[str, Any]] = None
    current_url: str = ""
    profile: AccountProfile = AccountProfile()


@dataclass(frozen=True)
class BatchCheckItem:
    account_id: str
    result: SessionCheckResult


@dataclass(frozen=True)
class BatchCheckResult:
    items: tuple


@dataclass(frozen=True)
class VideoRecord:
    aweme_id: str
    description: str = ""
    create_time: int = 0
    nickname: str = ""
    uid: str = ""
    sec_uid: str = ""
    unique_id: str = ""
    short_id: str = ""
    ip_label: str = ""
    gender: str = ""
    age: str = ""
    recommend_count: int = 0
    admire_count: int = 0
    digg_count: int = 0
    comment_count: int = 0
    collect_count: int = 0
    share_count: int = 0
    play_count: int = 0


@dataclass(frozen=True)
class CommentRecord:
    comment_id: str
    aweme_id: str
    content: str = ""
    nickname: str = ""
    uid: str = ""
    unique_id: str = ""
    sec_uid: str = ""
    create_time: int = 0
    digg_count: int = 0
    reply_count: int = 0
    parent_comment_id: str = ""
    root_comment_id: str = ""
    reply_id: str = ""
    profile_signature: str = ""
    gender: str = ""
    ip_label: str = ""
    phone_contact: str = ""
    wechat_contact: str = ""


@dataclass(frozen=True)
class CommentCollectionResult:
    status: str
    message: str
    collected_count: int = 0
    duplicate_count: int = 0
    storage_state: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class PhoneCollectionResult:
    status: str
    message: str
    processed_count: int = 0
    matched_count: int = 0
    updated_count: int = 0
    storage_state: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class VideoTaskRecord:
    id: str
    account_id: Optional[str]
    account_name: str
    keywords: Tuple[str, ...]
    config: Dict[str, Any]
    status: str
    collected_count: int
    duplicate_count: int
    error_message: str
    created_at: str
    started_at: Optional[str]
    finished_at: Optional[str]


@dataclass(frozen=True)
class VideoCollectionResult:
    status: str
    message: str
    collected_count: int = 0
    duplicate_count: int = 0
    storage_state: Optional[Dict[str, Any]] = None


