"""Kauth 远程能力接入：远程变量 / 远程数据 / 远程函数。

三个能力在本项目里的分工（对应官方文档的「三件套」）：

- 远程变量 ``dyops.policy``：云端策略。停机开关、最低版本、每日任务上限、
  公告。后台改完即时生效，不用重新发版。
- 远程数据 ``dyops.state``：用户级运行状态。今日任务数、累计次数、最后运行
  时间、设备指纹。真值存在服务端，用户删本地数据库也绕不过去。
- 远程函数 ``dyops_gate``：云端判定。任务启动前换取一次性准入令牌，令牌
  自带有效期与配额，拿不到就不让任务跑。

失败策略（重要，别改成「一律放行」）：
远程不可达时，只有在「最近一次远程调用成功」的宽限期内、且手上还有未过期
令牌，才允许继续；超过宽限期一律按未授权处理。任何解析异常都当失败处理，
不向调用方抛异常——网络抖动不能让整个界面崩掉。

关于「参与计算」：令牌不是布尔值。任务能不能跑取决于令牌里的过期时间和
配额，伪造一个 ``token="1"`` 过不了结构校验，改 ``check_task`` 返回 True 也
只是绕过一处，服务端日限额照样扣在远程数据上。
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# 与 Kauth 后台约定的三个名字，改了要同步改后台
POLICY_KEY = "dyops.policy"
STATE_KEY = "dyops.state"
GATE_FUNCTION = "dyops_gate"

DEFAULT_CACHE_TTL = 30 * 60


def _as_int(value: Any, default: int) -> int:
    """宽松转整数。

    Lua 的 tostring 对 17 亿这种数字会输出科学计数法（``1.7935446E9``），
    直接 int() 会失败，这里退一步按浮点再转。
    """
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    raw = str(value).strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _ver_tuple(text: str) -> Tuple[int, ...]:
    parts = []
    for item in str(text or "").split("."):
        try:
            parts.append(int(item))
        except ValueError:
            parts.append(0)
    return tuple(parts)


@dataclass(frozen=True)
class RemotePolicy:
    """``dyops.policy`` 的结构。字段缺省或写错时按「不限制」处理。"""

    kill_switch: bool = False
    notice: str = ""
    min_version: str = ""
    daily_task_limit: int = 0          # 0 = 不限
    token_ttl_minutes: int = 15
    offline_grace_minutes: int = 60    # 远程不可达时最多还能撑多久

    @classmethod
    def parse(cls, raw: Any) -> "RemotePolicy":
        """容错解析：传 dict 或 JSON 字符串都行，坏数据退回默认值。"""
        data: Dict[str, Any] = {}
        if isinstance(raw, dict):
            data = raw
        elif isinstance(raw, (str, bytes)) and str(raw).strip():
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    data = loaded
            except (ValueError, TypeError):
                data = {}
        return cls(
            kill_switch=_as_bool(data.get("kill_switch"), False),
            notice=str(data.get("notice") or ""),
            min_version=str(data.get("min_version") or ""),
            daily_task_limit=max(0, _as_int(data.get("daily_task_limit"), 0)),
            token_ttl_minutes=max(1, _as_int(data.get("token_ttl_minutes"), 15)),
            offline_grace_minutes=max(0, _as_int(data.get("offline_grace_minutes"), 60)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kill_switch": self.kill_switch,
            "notice": self.notice,
            "min_version": self.min_version,
            "daily_task_limit": self.daily_task_limit,
            "token_ttl_minutes": self.token_ttl_minutes,
            "offline_grace_minutes": self.offline_grace_minutes,
        }


def _looks_missing(detail: str) -> bool:
    """错误消息像不像「key 还不存在」——首次运行时远程数据本来就没有值。"""
    text = str(detail or "").lower()
    for word in ("不存在", "未找到", "没有数据", "为空", "not exist", "not found", "no data"):
        if word in text:
            return True
    return False


class RemoteSession:
    """把 Kauth 的三个远程接口收拢成「拿不到就 None」的形态，并带本地缓存。

    :param client: 需要提供 remote_var / remote_get / remote_add /
        remote_update / remote_call 五个方法（KauthClient 已实现）
    :param cache_path: 远程变量的本地缓存文件，远程不可达时用它兜底
    :param ttl_seconds: 远程变量缓存时长，到期才重新拉
    :param clock: 取当前时间，测试时替换
    """

    def __init__(
        self,
        client: Any,
        cache_path: Optional[Path] = None,
        ttl_seconds: int = DEFAULT_CACHE_TTL,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._cache_path = Path(cache_path) if cache_path else None
        self._ttl = max(0, int(ttl_seconds))
        self._clock = clock
        self._policy: Optional[RemotePolicy] = None
        self._policy_at: float = 0.0
        self._last_ok_at: float = 0.0
        self._state_exists: bool = False

    # ------------------------------------------------------------ 基础状态
    def now(self) -> float:
        """当前时间（测试时注入假时钟，业务里就是 time.time()）。"""
        return float(self._clock())

    @property
    def last_ok_at(self) -> float:
        """最近一次远程调用成功的时间戳，没成功过是 0。"""
        return self._last_ok_at

    @property
    def last_error(self) -> str:
        """最近一次远程调用失败的原因（来自客户端），用于把提示写具体。"""
        return str(getattr(self._client, "last_remote_error", "") or "")

    def _touch(self) -> None:
        self._last_ok_at = self._clock()

    # ------------------------------------------------------------ 自检
    def error_of(self, name: str) -> str:
        """取某一项远程能力的失败原因（客户端按能力分别记录）。"""
        errors = getattr(self._client, "remote_errors", None)
        if isinstance(errors, dict):
            detail = errors.get(name)
            if detail:
                return str(detail)
        return self.last_error

    def probe(self, function_params: Optional[Dict[str, Any]] = None) -> List[Tuple[str, str, str]]:
        """挨个探三项远程能力，返回 ``[(能力, 状态, 详情)]``。

        状态含义：``ok`` 通且有值 / ``empty`` 通但没配值 / ``error`` 不通。
        只给启动日志和排查用，不参与业务判定——真正的准入在 ``check_task``。
        """
        rows: List[Tuple[str, str, str]] = []

        raw = self._safe_call("remote_var", POLICY_KEY)
        rows.append(self._probe_row("远程变量", POLICY_KEY, raw))

        raw = self._safe_call("remote_get", STATE_KEY)
        if raw is None and _looks_missing(self.error_of("远程数据")):
            # 首次运行 key 还不存在，不是「没开通」：任务成功后会自动写入。
            rows.append(
                ("远程数据", "empty", "key={} 还没有值，首次运行会自动写入".format(STATE_KEY))
            )
        else:
            rows.append(self._probe_row("远程数据", STATE_KEY, raw))

        # 函数用和真实准入一样的参数调一次：只要 SDK 返回成功就算通道通，
        # 里面脚本怎么判断是另一回事（业务拒绝会在 check_task 里体现）。
        raw = self._safe_call("remote_call", GATE_FUNCTION, function_params or {})
        detail = self.error_of("远程函数")
        if raw is None:
            rows.append(("远程函数", "error", detail or "无返回"))
        elif not str(raw).strip():
            rows.append(("远程函数", "empty", "调用成功但返回空串"))
        else:
            rows.append(("远程函数", "ok", "返回 {} 字".format(len(str(raw)))))
        return rows

    def _probe_row(self, name: str, key: str, raw: Any) -> Tuple[str, str, str]:
        if raw is None:
            return name, "error", "{}（key={}）".format(self.error_of(name), key)
        if not str(raw).strip():
            return name, "empty", "key={} 可读但没配值".format(key)
        return name, "ok", "key={}，{} 字".format(key, len(str(raw)))

    # ------------------------------------------------------------ 远程变量
    def policy(self, force: bool = False) -> RemotePolicy:
        """取云端策略。内存缓存 -> 远程 -> 本地缓存 -> 默认值。"""
        now = self._clock()
        if not force and self._policy is not None and now - self._policy_at < self._ttl:
            return self._policy

        raw = self._safe_call("remote_var", POLICY_KEY)
        if raw:
            self._touch()
            policy = RemotePolicy.parse(raw)
            self._policy = policy
            self._policy_at = now
            self._save_cache(policy, now)
            return policy

        cached = self._load_cache()
        if cached is not None:
            self._policy = cached
            self._policy_at = now
            return cached

        if self._policy is None:
            self._policy = RemotePolicy()
            self._policy_at = now
        return self._policy

    def _save_cache(self, policy: RemotePolicy, now: float) -> None:
        if self._cache_path is None:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"fetched_at": now, "policy": policy.to_dict()}
            self._cache_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            pass

    def _load_cache(self) -> Optional[RemotePolicy]:
        if self._cache_path is None or not self._cache_path.is_file():
            return None
        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        return RemotePolicy.parse(payload.get("policy"))

    # ------------------------------------------------------------ 远程数据
    def state(self) -> Dict[str, Any]:
        """读用户级状态。读不到返回空字典，调用方按「今天还没跑过」处理。"""
        raw = self._safe_call("remote_get", STATE_KEY)
        if not raw:
            return {}
        self._touch()
        try:
            loaded = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        if not isinstance(loaded, dict):
            return {}
        self._state_exists = True
        return loaded

    def save_state(self, state: Dict[str, Any]) -> bool:
        """写用户级状态。先 update，失败再 add（首次写入时 key 还不存在）。"""
        try:
            payload = json.dumps(state, ensure_ascii=False)
        except (TypeError, ValueError):
            return False
        if self._safe_call("remote_update", STATE_KEY, payload):
            self._state_exists = True
            self._touch()
            return True
        if self._safe_call("remote_add", STATE_KEY, payload):
            self._state_exists = True
            self._touch()
            return True
        return False

    # ------------------------------------------------------------ 远程函数
    def call(self, function_name: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """调用远程函数，返回解析后的字典；拿不到或解析失败返回 None。"""
        raw = self._safe_call("remote_call", function_name, params)
        if not raw:
            return None
        self._touch()
        try:
            loaded = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(loaded, dict):
            return None
        return loaded

    # -------------------------------------------------------------- 内部
    def _safe_call(self, method: str, *args: Any) -> Any:
        """远程调用一律吞异常，失败返回 None / False。"""
        func = getattr(self._client, method, None)
        if func is None:
            return None
        try:
            return func(*args)
        except Exception:  # noqa: BLE001 - 远程层不允许把异常抛给界面
            return None


class RemoteGuard:
    """任务级远程判定：策略 + 令牌 + 日限额。

    :param session: RemoteSession
    :param app_version: 本地版本号，用于和云端 min_version 比对
    :param device_id: 设备指纹，写进远程数据，换机可见
    :param user_id: 登录用户名，写进远程数据
    """

    def __init__(
        self,
        session: RemoteSession,
        app_version: str = "",
        device_id: str = "",
        user_id: str = "",
    ) -> None:
        self._session = session
        self._version = str(app_version or "")
        self._device = str(device_id or "")
        self._user = str(user_id or "")
        self._token = ""
        self._token_expire = 0.0
        self._last_reason = ""

    @property
    def last_reason(self) -> str:
        return self._last_reason

    def _gate_params(self, kind: str, tasks_today: int) -> Dict[str, Any]:
        """给远程函数的入参。真实准入和启动自检共用，避免两边条件不一致。

        兜底通道：服务端按 paramName 逐个注入变量，后台没登记的名字在脚本里
        就是 nil。``p`` 把同样内容拼成 ``k=v;k=v`` 一条，脚本自己拆，
        不依赖 json 库，也不会因为某个名字没登记就丢信息。
        """
        fields = {
            "action": str(kind or "task"),
            "user": str(self._user),
            "device": str(self._device),
            "version": str(self._version),
            "ts": int(self._session.now()),
            "tasks_today": tasks_today,
        }
        fields["p"] = ";".join("{}={}".format(k, v) for k, v in fields.items())
        return fields

    def probe(self) -> List[Tuple[str, str, str]]:
        """三项远程能力的连通情况，启动日志用。"""
        return self._session.probe(self._gate_params("SelfCheck", 0))

    # ---------------------------------------------------------- 启动前校验
    def preflight(self) -> Tuple[bool, str]:
        """启动时调一次：停机开关 / 最低版本。返回 (能否继续, 提示语)。"""
        policy = self._session.policy(force=True)
        if policy.kill_switch:
            return False, policy.notice or "服务已暂停，请联系客服。"
        if policy.min_version and _ver_tuple(self._version) < _ver_tuple(policy.min_version):
            return False, (
                "当前版本 {} 低于要求的 {}，请更新后再使用。".format(
                    self._version or "未知", policy.min_version
                )
            )
        return True, ""

    # ---------------------------------------------------------- 任务准入
    def check_task(self, kind: str) -> Tuple[bool, str]:
        """任务启动前调一次。返回 (是否放行, 拒绝原因)。"""
        policy = self._session.policy()
        if policy.kill_switch:
            return self._deny(policy.notice or "服务已暂停，请联系客服。")

        today = datetime.now().strftime("%Y-%m-%d")
        state = self._session.state()
        tasks_today = _as_int(state.get("tasks_today"), 0)
        if state.get("day") != today:
            tasks_today = 0

        limit = policy.daily_task_limit
        if limit > 0 and tasks_today >= limit:
            return self._deny(
                "今日任务次数已用完（上限 {} 次），请明天再试或联系客服调整。".format(limit)
            )

        fields = self._gate_params(kind, tasks_today)
        resp = self._session.call(GATE_FUNCTION, fields)

        if resp is None:
            return self._offline(policy)

        if not _as_bool(resp.get("ok"), False):
            return self._deny(str(resp.get("msg") or "授权服务器拒绝了本次任务。"))

        token = str(resp.get("token") or "")
        expire = float(_as_int(resp.get("expire"), 0))
        if not token:
            return self._deny(
                "授权服务器没有返回准入令牌，请检查后台函数返回的 JSON。"
            )
        if len(token) < 16:
            return self._deny(
                "准入令牌过短（{} 位，至少 16 位），请检查后台函数里 token 的拼接。".format(
                    len(token)
                )
            )
        if expire <= self._session.now():
            return self._deny("准入令牌已过期，请校准系统时间后重试。")

        self._token = token
        self._token_expire = expire
        self._bump_state(state, today, tasks_today, limit)
        self._last_reason = ""
        return True, ""

    def _offline(self, policy: RemotePolicy) -> Tuple[bool, str]:
        """远程不可达：只在宽限期内、且令牌还没过期时继续。"""
        now = self._session.now()
        grace = policy.offline_grace_minutes * 60
        last_ok = self._session.last_ok_at
        within_grace = bool(last_ok) and (now - last_ok) <= grace
        if within_grace and self._token and self._token_expire > now:
            return True, ""
        detail = self._session.last_error or self._session.error_of("远程函数")
        if detail:
            return self._deny("无法连接授权服务器：{}".format(detail))
        return self._deny("无法连接授权服务器，请检查网络后重试。")

    def _bump_state(self, state: Dict[str, Any], today: str, tasks_today: int, limit: int) -> None:
        """计数写回远程数据。写失败不影响本次放行，下次读到的还是服务端旧值。"""
        payload = {
            "day": today,
            "tasks_today": tasks_today + 1,
            "total_tasks": _as_int(state.get("total_tasks"), 0) + 1,
            "last_run_at": int(self._session.now()),
            "last_task": "",
            "device": self._device,
            "user": self._user,
            "limit": limit,
        }
        self._session.save_state(payload)

    def _deny(self, reason: str) -> Tuple[bool, str]:
        self._last_reason = reason
        return False, reason

    # ---------------------------------------------------------- 令牌指纹
    def token_fingerprint(self) -> str:
        """令牌指纹，写日志用，不落明文令牌。"""
        if not self._token:
            return ""
        return hashlib.sha256(self._token.encode("utf-8")).hexdigest()[:12]
