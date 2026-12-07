"""SQLite outbox with compare-and-set transitions and a retained deduplication ledger."""
from __future__ import annotations

import ctypes
import json
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .private_targets import utc_now, private_target_matches, private_target_strong_keys
from .private_message_runtime import READY_STATUSES, STATE_LABELS, validate_message


def _process_alive(pid):
    if pid == os.getpid():
        return True
    if os.name == "nt":
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5  # permission denied: don't steal a live run
        try:
            code = wintypes.DWORD()
            return not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class PrivateMessageOutboxMixin:
    @staticmethod
    def _ensure_private_message_outbox(connection):
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS private_message_runs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, owner_pid INTEGER NOT NULL,
                config_json TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS private_message_attempts (
                id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES private_message_runs(id),
                dedup_key TEXT NOT NULL, account_id TEXT NOT NULL, template_id TEXT NOT NULL,
                line_index INTEGER NOT NULL, snapshot_json TEXT NOT NULL,
                state TEXT NOT NULL, message_id TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '', actions_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_pm_attempt_target ON private_message_attempts(dedup_key, state);
        """)

    def recover_private_message_runs(self):
        """Only recover runs whose owning process exited; opening a second UI is harmless."""
        with self.connect() as conn:
            runs = conn.execute("SELECT id, owner_pid FROM private_message_runs WHERE status='running'").fetchall()
        for run in runs:
            if not _process_alive(run["owner_pid"]):
                self.close_private_message_run(run["id"], "interrupted", "上次进程中断；已提交项为结果未知")

    def create_private_message_run(self, plan, config):
        if not plan:
            raise ValueError("没有可发送项")
        minimum, maximum = float(config["interval_min"]), float(config["interval_max"])
        if not 1 <= minimum <= maximum <= 86400:
            raise ValueError("发送间隔应为 1～86400 秒")
        self.recover_private_message_runs()
        run_id, now = str(uuid4()), utc_now()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM private_message_runs WHERE status='running'").fetchone():
                raise ValueError("已有私信任务运行中，请先停止")
            conn.execute("INSERT INTO private_message_runs VALUES(?, 'running', ?, ?, '', ?, ?)",
                         (run_id, os.getpid(), json.dumps(config), now, now))
            # Ledger survives deletion/reimport of a target; never automatically resend uncertain work.
            protected = [json.loads(row[0]) for row in conn.execute(
                "SELECT snapshot_json FROM private_message_attempts WHERE state IN ('sent','unknown','dispatching','preparing','needs_human','failed')"
            ).fetchall()]
            added = 0
            counts = {}
            for item in plan:
                validate_message(item["message"])
                if not item.get("sender_account_id"):
                    raise ValueError("发送计划缺少稳定账号 ID")
                if not (item.get("sec_uid") or item.get("uid")):
                    raise ValueError("目标缺少 SecUID/UID，请先补全身份")
                row = conn.execute("SELECT * FROM private_message_targets WHERE dedup_key=?", (item["dedup_key"],)).fetchone()
                if not row or row["status"] not in READY_STATUSES:
                    continue
                # The snapshot must still describe the queued target, not a stale/forged recipient.
                if any(str(item.get(k) or "") != str(row[k] or "") for k in ("sec_uid", "uid")):
                    raise ValueError("目标身份已改变，请重新生成发送计划")
                if any(private_target_matches(old, private_target_strong_keys(item), item.get("nickname", "")) for old in protected):
                    continue
                account = conn.execute("SELECT session_status FROM accounts WHERE id=?", (item["sender_account_id"],)).fetchone()
                if not account or account[0] != "valid":
                    raise ValueError("发送账号会话已失效")
                counts[item["sender_account_id"]] = counts.get(item["sender_account_id"], 0) + 1
                if (config.get("account_limit") and counts[item["sender_account_id"]] > config["account_limit"]) or (config.get("global_limit") and added >= config["global_limit"]):
                    raise ValueError("发送计划超过任务上限")
                conn.execute(
                    "INSERT INTO private_message_attempts(id,run_id,dedup_key,account_id,template_id,line_index,snapshot_json,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'pending',?,?)",
                    (str(uuid4()), run_id, item["dedup_key"], item["sender_account_id"],
                     item["template_id"], item["line_index"], json.dumps(item, ensure_ascii=False), now, now),
                )
                protected.append(item)
                added += 1
            if not added:
                raise ValueError("目标已处理或需人工核实；不会自动重发失败/未知项")
            conn.commit()
        return run_id

    def get_private_message_run(self, run_id):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM private_message_runs WHERE id=?", (run_id,)).fetchone()
        result = dict(row)
        result["config"] = json.loads(result["config_json"])
        return result

    # ---- 平台限流暂停：撞到抖音发送上限时只停这个账号到明天，不判死登录态 ----

    ACCOUNT_PAUSE_KEY = "private_message/account_pause"

    @staticmethod
    def _next_resume_epoch() -> int:
        """次日 00:10 恢复，留 10 分钟余量避开零点边界。"""
        now = datetime.now()
        return int((now + timedelta(days=1)).replace(
            hour=0, minute=10, second=0, microsecond=0).timestamp())

    def set_account_pause(self, account_id: str, reason: str = "") -> str:
        """记下账号暂停到明天，返回本地时间文案（日志直接给用户看）。"""
        until = self._next_resume_epoch()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (self.ACCOUNT_PAUSE_KEY,)
            ).fetchone()
            data = {}
            if row and row[0]:
                try:
                    data = json.loads(row[0]) or {}
                except ValueError:
                    data = {}
            data[str(account_id)] = {"until": until, "reason": str(reason or "")[:200]}
            conn.execute(
                "INSERT INTO app_settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (self.ACCOUNT_PAUSE_KEY, json.dumps(data, ensure_ascii=False)),
            )
            conn.commit()
        return datetime.fromtimestamp(until).strftime("%m-%d %H:%M")

    def account_pause(self, account_id: str = ""):
        """仍生效的暂停信息；到期项顺手清掉。返回 {账号ID: {until, reason, resume_at}}。"""
        now = datetime.now().timestamp()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (self.ACCOUNT_PAUSE_KEY,)
            ).fetchone()
            data = {}
            if row and row[0]:
                try:
                    data = json.loads(row[0]) or {}
                except ValueError:
                    data = {}
            active = {}
            for key, info in data.items():
                try:
                    until = int((info or {}).get("until") or 0)
                except (TypeError, ValueError):
                    continue
                # 到点自动恢复：过期项清掉，账号重新可用，不需要人工处理。
                if until > now:
                    active[key] = {
                        "until": until,
                        "reason": str((info or {}).get("reason") or ""),
                        "resume_at": datetime.fromtimestamp(until).strftime("%m-%d %H:%M"),
                    }
            if len(active) != len(data):
                conn.execute(
                    "INSERT INTO app_settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (self.ACCOUNT_PAUSE_KEY, json.dumps(active, ensure_ascii=False)),
                )
                conn.commit()
        if account_id:
            return active.get(str(account_id))
        return active

    def count_private_message_sent_today(self):
        """按账号统计今天（本地时区）已确认发送的条数，用于每日上限。"""
        today = datetime.now().date()
        counts = {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT account_id, updated_at FROM private_message_attempts WHERE state='sent'"
            ).fetchall()
        for row in rows:
            try:
                stamp = datetime.fromisoformat(row["updated_at"])
            except (TypeError, ValueError):
                continue
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone()
            if stamp.date() == today:
                counts[row["account_id"]] = counts.get(row["account_id"], 0) + 1
        return counts

    def recent_sent_message_texts(self, account_id: str, minutes: int = 10) -> list:
        """该账号最近 N 分钟已确认发出的正文。

        消息中心用它识别「列表摘要其实是我们自己刚发的私信」：私信任务发出后，
        会话摘要会变成我们的文案，不做比对就会被我方消息触发一次推送。
        """
        window = max(1, int(minutes))
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=window)).isoformat(timespec="seconds")
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT snapshot_json FROM private_message_attempts "
                "WHERE account_id = ? AND state = 'sent' AND updated_at >= ? "
                "ORDER BY updated_at DESC LIMIT 50",
                (str(account_id), cutoff),
            ).fetchall()
        texts = []
        for row in rows:
            try:
                snapshot = json.loads(row["snapshot_json"] or "{}")
            except (TypeError, ValueError):
                continue
            text = str(snapshot.get("message") or "").strip()
            if text:
                texts.append(text)
        return texts

    def list_private_message_attempts(self, run_id=None):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM private_message_attempts" + (" WHERE run_id=?" if run_id else "") + " ORDER BY rowid",
                (run_id,) if run_id else (),
            ).fetchall()
        return [dict(dict(row), snapshot=json.loads(row["snapshot_json"]), actions=json.loads(row["actions_json"])) for row in rows]

    def claim_private_message_attempt(self, attempt_id):
        return self._transition_pm(attempt_id, "pending", "preparing")

    def dispatch_private_message_attempt(self, attempt_id):
        return self._transition_pm(attempt_id, "preparing", "dispatching")

    def release_private_message_attempt(self, attempt_id):
        return self._transition_pm(attempt_id, "preparing", "pending")

    def _transition_pm(self, attempt_id, old, new):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT a.*, r.status AS run_status FROM private_message_attempts a JOIN private_message_runs r ON r.id=a.run_id WHERE a.id=?", (attempt_id,)).fetchone()
            if not row or row["state"] != old or row["run_status"] != "running":
                return False
            snapshot = json.loads(row["snapshot_json"])
            conn.execute("UPDATE private_message_attempts SET state=?,updated_at=? WHERE id=?", (new, utc_now(), attempt_id))
            conn.execute("UPDATE private_message_targets SET status=?,sender_account=?,sender_account_id=?,error_message='',updated_at=? WHERE dedup_key=?",
                         (STATE_LABELS[new], snapshot["sender_account"], row["account_id"], utc_now(), row["dedup_key"]))
            conn.commit()
            return True

    def finish_private_message_attempt(self, attempt_id, outcome):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM private_message_attempts WHERE id=?", (attempt_id,)).fetchone()
            if not row or row["state"] not in ("preparing", "dispatching"):
                return False
            if outcome.state == "sent" and (row["state"] != "dispatching" or not outcome.message_id):
                raise ValueError("缺少明确发送回执")
            now = utc_now()
            conn.execute("UPDATE private_message_attempts SET state=?,message_id=?,error=?,actions_json=?,updated_at=? WHERE id=?",
                         (outcome.state, outcome.message_id, outcome.error, json.dumps(outcome.actions, ensure_ascii=False), now, attempt_id))
            conn.execute("UPDATE private_message_targets SET status=?,error_message=?,sent_at=?,message_id=?,updated_at=? WHERE dedup_key=?",
                         (STATE_LABELS[outcome.state], outcome.error, now if outcome.state == "sent" else "", outcome.message_id, now, row["dedup_key"]))
            if outcome.state == "sent":
                self._increment_pm_usage(conn, row["template_id"], row["line_index"], now)
            conn.commit()
            return True

    @staticmethod
    def _increment_pm_usage(conn, template_id, index, now):
        row = conn.execute("SELECT call_stats FROM private_message_templates WHERE id=?", (template_id,)).fetchone()
        if not row:
            return
        try:
            stats = json.loads(row[0] or "{}")
            counts = stats.get("counts", {}) if stats.get("date") == now[:10] else {}
            counts = {str(k): int(v) for k, v in counts.items()}
        except (ValueError, TypeError, AttributeError):
            counts = {}
        counts[str(index)] = counts.get(str(index), 0) + 1
        conn.execute("UPDATE private_message_templates SET call_stats=? WHERE id=?",
                     (json.dumps({"date": now[:10], "counts": counts}), template_id))

    def close_private_message_run(self, run_id, status, reason=""):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT id,dedup_key,state FROM private_message_attempts WHERE run_id=? AND state IN ('pending','preparing','dispatching')", (run_id,)).fetchall()
            for row in rows:
                if row["state"] == "dispatching":
                    state, label = "unknown", STATE_LABELS["unknown"]
                else:
                    # 没提交的项按「发送账号是否还在」还原状态：以前一律写回「待发送」，
                    # 把「已分配（未发送）」覆盖掉，重启后用户看到分配没了、要再分配一次。
                    target = conn.execute(
                        "SELECT sender_account_id FROM private_message_targets WHERE dedup_key=?",
                        (row["dedup_key"],),
                    ).fetchone()
                    state = "cancelled"
                    label = "已分配（未发送）" if target and str(target["sender_account_id"] or "") else "待发送"
                conn.execute("UPDATE private_message_attempts SET state=?,error=?,updated_at=? WHERE id=?", (state, reason, utc_now(), row["id"]))
                conn.execute("UPDATE private_message_targets SET status=?,error_message=?,updated_at=? WHERE dedup_key=? AND status <> '已发送'", (label, reason, utc_now(), row["dedup_key"]))
            conn.execute("UPDATE private_message_runs SET status=?,error=?,updated_at=? WHERE id=? AND status='running'", (status, reason, utc_now(), run_id))
            conn.commit()

    def confirm_private_message_sent(self, keys):
        """Operator confirmation is explicit and audited, not inferred from a click."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM private_message_runs WHERE status='running'").fetchone():
                raise ValueError("请先结束运行中的任务")
            for key in keys:
                row = conn.execute(
                    "SELECT * FROM private_message_attempts WHERE dedup_key=? AND state='unknown' ORDER BY rowid DESC LIMIT 1",
                    (key,),
                ).fetchone()
                if not row:
                    continue
                now = utc_now()
                conn.execute("UPDATE private_message_attempts SET state='sent',message_id='operator-confirmed',error='操作员在平台核实已发送',updated_at=? WHERE id=?", (now, row["id"]))
                conn.execute("UPDATE private_message_targets SET status='已发送',message_id='operator-confirmed',sent_at=?,error_message='操作员在平台核实已发送',updated_at=? WHERE dedup_key=?", (now, now, key))
                self._increment_pm_usage(conn, row["template_id"], row["line_index"], now)
            conn.commit()

    def reset_failed_private_message_targets(self, keys):
        """Explicit operator retry only; unknown/sent entries are intentionally excluded."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM private_message_runs WHERE status='running'").fetchone():
                raise ValueError("请先结束运行中的任务")
            for key in keys:
                conn.execute("UPDATE private_message_attempts SET state='cancelled' WHERE dedup_key=? AND state IN ('failed','needs_human')", (key,))
                conn.execute("UPDATE private_message_targets SET status='待发送',error_message='' WHERE dedup_key=? AND status IN ('发送失败','待人工处理')", (key,))
            conn.commit()
