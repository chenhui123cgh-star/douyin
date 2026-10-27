"""Durable private-message queue. No browser/UI objects cross thread boundaries."""
from __future__ import annotations

from dataclasses import dataclass, field
import random
import threading
import time
from typing import Dict

from .models import AccountProfile, SessionStatus
from .sensitive_words import strip_zero_width


READY_STATUSES = {"待发送", "已分配（未发送）", "未分配（超出上限）"}
STATE_LABELS = {
    "pending": "待发送", "preparing": "准备发送", "dispatching": "发送中",
    "sent": "已发送", "failed": "发送失败", "unknown": "结果未知",
    "needs_human": "待人工处理",
}
# Local conservative bound (UTF-16 units), not a promise about platform limits.
MESSAGE_LIMIT = 1000


def validate_message(message: str) -> None:
    if not strip_zero_width(message).strip():
        raise ValueError("消息正文为空或只有零宽字符")
    if len(message.encode("utf-16-le")) // 2 > MESSAGE_LIMIT:
        raise ValueError("消息超过本地发送上限 1000 字符（含零宽字符，表情按 2 字符计）")
    if "\n" in message or "\r" in message:
        raise ValueError("每个发送项应只有一行正文")


class MessageCancelled(RuntimeError):
    pass


class PauseControl:
    def __init__(self):
        self.paused = threading.Event()

    def checkpoint(self, stop_event, pump=None):
        if stop_event.is_set():
            raise MessageCancelled("私信任务已停止")
        while self.paused.is_set():
            if stop_event.wait(0.1):
                raise MessageCancelled("私信任务已停止")
            if pump:
                pump()

    def wait(self, seconds, stop_event):
        remaining = max(0.0, seconds)
        while remaining > 0:
            self.checkpoint(stop_event)
            started = time.monotonic()
            stop_event.wait(min(0.1, remaining))
            remaining -= time.monotonic() - started
        self.checkpoint(stop_event)


@dataclass
class SendOutcome:
    state: str
    error: str = ""
    message_id: str = ""
    halt: bool = False
    session_status: str = ""
    actions: Dict[str, str] = field(default_factory=dict)


class PrivateMessageRunner:
    """Transport is injected; commit 'dispatching' BEFORE the single send click."""

    def __init__(self, database, credentials, transport, pause=None, rng=None):
        self.database = database
        self.credentials = credentials
        self.transport = transport
        self.pause = pause or PauseControl()
        self.rng = rng or random.Random()

    def run(self, run_id, stop_event, progress):
        counts = {"sent": 0, "failed": 0, "unknown": 0, "needs_human": 0}
        reason = ""
        final_state = "completed"
        run = self.database.get_private_message_run(run_id)
        config = run["config"]
        entries = self.database.list_private_message_attempts(run_id)
        try:
            with self.transport:
                for index, entry in enumerate(entries):
                    self.pause.checkpoint(stop_event)
                    if not self.database.claim_private_message_attempt(entry["id"]):
                        continue
                    snapshot = entry["snapshot"]
                    progress("准备发送 {}/{}：{}".format(index + 1, len(entries), snapshot.get("nickname") or snapshot["dedup_key"]))
                    dispatched = False
                    account = None

                    def before_dispatch():
                        nonlocal dispatched
                        self.pause.checkpoint(stop_event)
                        if not self.database.dispatch_private_message_attempt(entry["id"]):
                            raise RuntimeError("发送项状态已改变，停止提交")
                        dispatched = True

                    try:
                        validate_message(snapshot["message"])
                        hidden = sum(
                            1 for ch in snapshot["message"] if ch in "\u200b\u200c\u200d\u2060\ufeff"
                        )
                        if hidden and hidden * 3 > len(snapshot["message"]):
                            progress(
                                "提醒：正文 {} 个字符中有 {} 个是不可见零宽字符，"
                                "抖音会话列表按字符截断，预览会明显变短".format(
                                    len(snapshot["message"]), hidden
                                )
                            )
                        account = self.database.get_account(snapshot["sender_account_id"])
                        if not account or account.session_status != SessionStatus.VALID.value:
                            outcome = SendOutcome("needs_human", "发送账号已删除或会话待校验", halt=True)
                        else:
                            try:
                                storage = self.credentials.decrypt_json(account.encrypted_storage_state)
                            except Exception:
                                outcome = SendOutcome("needs_human", "账号会话解密失败，请重新登录", halt=True)
                            else:
                                outcome = self.transport.send(
                                    account, storage, snapshot, before_dispatch,
                                    stop_event, self.pause, progress,
                                )
                                if outcome.state == "sent" and (not dispatched or not outcome.message_id):
                                    outcome = SendOutcome("unknown", "缺少已提交记录或明确的消息回执", halt=True)
                    except MessageCancelled:
                        if not dispatched:
                            self.database.release_private_message_attempt(entry["id"])
                            raise
                        outcome = SendOutcome("unknown", "发送提交后停止，需人工核实送达状态", halt=True)
                    except Exception as error:
                        outcome = SendOutcome(
                            "unknown" if dispatched else "failed",
                            "浏览器操作异常：{}".format(str(error).splitlines()[0][:240]),
                            halt=dispatched,
                        )
                    if outcome.state not in counts:
                        outcome = SendOutcome("unknown" if dispatched else "failed", "发送器返回了未识别状态", halt=True)
                    self.database.finish_private_message_attempt(entry["id"], outcome)
                    counts[outcome.state] += 1
                    progress("{}：{}{}".format(
                        snapshot.get("nickname") or snapshot["dedup_key"],
                        STATE_LABELS[outcome.state], "，" + outcome.error if outcome.error else "",
                    ))
                    if outcome.actions:
                        labels = {"follow": "关注", "like": "点赞", "favorite": "收藏"}
                        progress("附加动作：" + "；".join("{}={}".format(labels.get(k, k), v) for k, v in outcome.actions.items()))
                    if account and outcome.session_status:
                        status = SessionStatus(outcome.session_status)
                        self.database.set_session_status(account.id, status)
                        self.database.open_verification_incident(account.id, outcome.error or "私信需要人工处理")
                    if outcome.halt or outcome.state in ("unknown", "needs_human"):
                        final_state, reason = "attention", outcome.error
                        break
                    if index < len(entries) - 1:
                        seconds = self.rng.uniform(config["interval_min"], config["interval_max"])
                        progress("发送间隔：等待 {:.1f} 秒（可暂停或停止）".format(seconds))
                        self.pause.wait(seconds, stop_event)
        except MessageCancelled as error:
            final_state, reason = "stopped", str(error)
        except Exception:
            final_state, reason = "failed", "任务中断；已提交项请核实，未提交项保留"
            raise
        finally:
            for account_id, storage in getattr(self.transport, "saved_states", {}).items():
                try:
                    account = self.database.get_account(account_id)
                    if account:
                        self.database.update_session(
                            account_id, self.credentials.encrypt_json(storage),
                            SessionStatus(account.session_status),
                            AccountProfile(
                                nickname=account.nickname, uid=account.uid,
                                sec_uid=account.sec_uid, account_type=account.account_type,
                            ),
                        )
                except Exception:
                    progress("账号会话更新未保存；已记录的消息状态保持不变")
            self.database.close_private_message_run(run_id, final_state, reason)
        if final_state == "completed" and not any(counts[key] for key in ("failed", "unknown", "needs_human")):
            progress("私信任务完成：{} 条消息均收到确认回执。".format(counts["sent"]))
        else:
            progress("私信任务结束：已发送 {sent}，失败 {failed}，结果未知 {unknown}，待人工 {needs_human}。{reason}".format(reason=reason, **counts))
        return dict(counts, state=final_state, reason=reason)
