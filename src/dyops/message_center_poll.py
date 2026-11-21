"""网页版私信接口轮询：不启动浏览器，只发一条 HTTP 请求。

首屏接口（``/v1/message/get_message_by_init``）一次返回账号下全部会话，以及每个
会话最近若干条消息；报文里带发送方 uid，所以「收到」还是「自己发的」能直接判定。

内存代价只有 requests 的一个会话（打开即关），与账号数、会话数无关；这是它相对
「每个账号开一个私信页」的唯一意义 —— 后者单个页面实测要 1GB 上下。
"""

from __future__ import annotations

import random
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

import requests

from . import im_protocol as im
from .proxy import requests_proxies

INIT_PATH = "/v1/message/get_message_by_init"
# 被限流 / 登录态失效后，这个账号先停多久（秒）。限流通常是短时间请求过多。
ACCOUNT_COOLDOWN = 300
TIMEOUT_SECONDS = 25


class PollError(RuntimeError):
    """接口层错误：没拿到可用回执。"""


class RateLimited(PollError):
    """服务端限流（too many requests）。"""


class SessionInvalid(PollError):
    """登录态失效，需要重新登录。"""


def cookies_from_state(state: Optional[Dict[str, object]]) -> List[Tuple[str, str]]:
    """从 storage_state 里取 (name, value) 列表。"""
    items: List[Tuple[str, str]] = []
    for cookie in (state or {}).get("cookies") or []:  # type: ignore[union-attr]
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        value = cookie.get("value")
        if name and value is not None:
            items.append((name, str(value)))
    return items


def _headers(user_agent: str) -> Dict[str, str]:
    return {
        "content-type": "application/x-protobuf",
        "accept": "application/x-protobuf",
        "origin": "https://www.douyin.com",
        "referer": "https://www.douyin.com/",
        "user-agent": user_agent or im.DEFAULT_USER_AGENT,
        "accept-language": "zh-CN,zh;q=0.9",
    }


def fetch_conversations(
    cookies: Sequence[Tuple[str, str]],
    user_agent: str = im.DEFAULT_USER_AGENT,
    proxy: str = "",
    timeout: float = TIMEOUT_SECONDS,
) -> bytes:
    """取一次首屏回执（原始字节）。异常语义见上面三个异常类。"""
    if not cookies:
        raise SessionInvalid("账号没有可用的 cookie")
    body = im.init_messages_body(user_agent=user_agent)
    headers = _headers(user_agent)
    # 代理必须真的生效：socks5 需要 PySocks，本机没装时 requests_proxies 会返回
    # None，静默直连等于用本机 IP 去打接口，比报错危险得多。
    proxies = None
    if proxy:
        proxies = requests_proxies(proxy)
        if not proxies:
            raise PollError("代理 {} 不支持接口轮询（只支持 http/https），已跳过".format(proxy))
    session = requests.Session()
    try:
        for name, value in cookies:
            try:
                session.cookies.set(name, value, domain=".douyin.com")
            except Exception:  # noqa: BLE001 - 个别畸形 cookie 不该整次失败
                continue
        kwargs = {"data": body, "headers": headers, "timeout": timeout}
        if proxies:
            kwargs["proxies"] = proxies
        response = session.post(im.IM_API_ORIGIN + INIT_PATH, **kwargs)
    except requests.RequestException as error:
        raise PollError("网络异常：{}".format(str(error).splitlines()[0][:120])) from error
    finally:
        session.close()
    raw = response.content or b""
    if response.status_code != 200:
        raise PollError("HTTP {}".format(response.status_code))
    code, status = im.envelope_status(raw)
    if code == 0 and status.upper() == "OK":
        return raw
    lowered = (status or "").lower()
    if "too many" in lowered or code == 409:
        raise RateLimited("接口限流")
    if "登录" in (status or "") or "token" in lowered or code in (401, 1050, 1051):
        raise SessionInvalid(status or "登录态失效")
    raise PollError("接口返回 {}（{}）".format(status or "未知", code))


def poll_account(
    state: Optional[Dict[str, object]],
    self_uid: int = 0,
    proxy: str = "",
) -> List[Dict[str, object]]:
    """拉一次某个账号的会话快照。

    UA 固定用协议里的默认值：报文内部 KV 与请求头必须是同一个 UA，实测换成
    登录时的 UA 或默认 UA 都能拿到数据，固定一个更省事。
    """
    raw = fetch_conversations(cookies_from_state(state), proxy=proxy)
    return im.parse_init_conversations(raw, self_uid=int(self_uid or 0))


class MessagePollThread(threading.Thread):
    """后台轮询多个账号；每轮每个账号只发一条请求。

    回调都在本线程里调用，界面层负责切回 Qt 主线程（用信号）。
    """

    def __init__(
        self,
        accounts_provider,
        on_rows,
        on_error,
        interval_seconds: int = 20,
        on_cooled=None,
    ) -> None:
        super().__init__(daemon=True, name="dyops-message-poll")
        self._accounts_provider = accounts_provider
        self._on_rows = on_rows
        self._on_error = on_error
        self._on_cooled = on_cooled
        # 设置里最小 5 秒；这里跟着走，别自作主张抬到 10 秒（用户会以为设置没生效）。
        self._interval = max(5, int(interval_seconds or 20))
        self._stop_event = threading.Event()
        self._cooldown: Dict[str, float] = {}
        # 连续拿到 0 个会话的次数：接口改版后报文还能解但字段变了，会一直「没有消息」，
        # 必须提示一次，否则用户以为在监控、实际一条都收不到。
        self._empty_streak: Dict[str, int] = {}
        self._empty_warned: set = set()

    # ------------------------------------------------------------ 生命周期
    def request_stop(self) -> None:
        self._stop_event.set()

    def stopped(self) -> bool:
        return self._stop_event.is_set()

    def _sleep(self, seconds: float) -> None:
        self._stop_event.wait(max(0.0, seconds))

    def _gap_between_accounts(self, count: int) -> float:
        """账号之间错开多久：把一轮摊在「读取间隔」里，账号多了也不会把轮次拖长。"""
        if count <= 1:
            return 0.0
        return min(5.0, max(1.5, float(self._interval) / float(count)))

    def _report(self, account_id: str, message: str) -> None:
        """上报错误。界面对象销毁后 emit 会抛 RuntimeError，不能让它把线程打死。"""
        try:
            self._on_error(account_id, message)
        except Exception:  # noqa: BLE001
            pass

    def _notify_cooled(self, account_id: str) -> None:
        """告诉界面层这个账号进入冷却：这几分钟内它不会被接口轮询覆盖。"""
        if self._on_cooled is None:
            return
        try:
            self._on_cooled(account_id, ACCOUNT_COOLDOWN)
        except Exception:  # noqa: BLE001 - 回调失败不影响轮询
            pass

    def _check_empty(self, account_id: str, rows) -> None:
        """连续多轮 0 会话就提示一次：接口字段变了会表现成「一直没有消息」。"""
        if rows:
            self._empty_streak.pop(account_id, None)
            self._empty_warned.discard(account_id)
            return
        streak = self._empty_streak.get(account_id, 0) + 1
        self._empty_streak[account_id] = streak
        if streak < 3 or account_id in self._empty_warned:
            return
        self._empty_warned.add(account_id)
        self._report(account_id, "接口连续 {} 轮返回 0 个会话，可能接口已变更，请检查该账号".format(streak))

    # ---------------------------------------------------------------- 主循环
    def run(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            accounts = []
            try:
                accounts = list(self._accounts_provider() or [])
            except Exception as error:  # noqa: BLE001 - 取账号失败不该打死轮询
                self._report("", "取账号失败：{}".format(error))
            gap = self._gap_between_accounts(len(accounts))
            for index, account in enumerate(accounts):
                if self._stop_event.is_set():
                    return
                account_id = str(account.get("id") or "")
                if not account_id:
                    continue
                if time.monotonic() < self._cooldown.get(account_id, 0.0):
                    continue
                try:
                    rows = poll_account(
                        account.get("storage_state"),
                        self_uid=int(account.get("uid") or 0),
                        proxy=str(account.get("proxy") or ""),
                    )
                except RateLimited:
                    self._cooldown[account_id] = time.monotonic() + ACCOUNT_COOLDOWN
                    self._notify_cooled(account_id)
                    self._report(account_id, "接口限流，该账号暂停 {} 分钟".format(ACCOUNT_COOLDOWN // 60))
                except SessionInvalid as error:
                    self._cooldown[account_id] = time.monotonic() + ACCOUNT_COOLDOWN
                    self._notify_cooled(account_id)
                    self._report(account_id, "登录态失效：{}".format(error))
                except PollError as error:
                    self._report(account_id, str(error))
                except Exception as error:  # noqa: BLE001 - 单个账号异常不能停掉整轮
                    self._report(account_id, "{}: {}".format(type(error).__name__, error))
                else:
                    self._check_empty(account_id, rows)
                    try:
                        self._on_rows(account_id, rows)
                    except Exception as error:  # noqa: BLE001
                        self._report(account_id, "处理结果失败：{}".format(error))
                # 账号之间错开，避免同一秒连发多条请求
                if index + 1 < len(accounts):
                    self._sleep(gap + random.uniform(0.0, 1.0))
            # 一轮结束：补足到「读取间隔」再开下一轮（账号多时这一轮本身已经用掉了时间）
            elapsed = time.monotonic() - started
            self._sleep(max(2.0, self._interval - elapsed) + random.uniform(0, 2.0))
