"""无头浏览器版私信自动回复传输层。

页面结构（2026-10 实测，抖音网页版私信 `https://www.douyin.com/chat`）：

- 会话列表是 react-window 虚拟列表，容器和会话行都靠属性定位；
- 行内有昵称、摘要、时间、未读角标四块；未读角标里**静音占位是空 div，
  不能当成未读**（按 class 里的 muted 区分）；
- 只有陌生人消息时，列表里只有一个「陌生人消息」聚合盒，点开后才渲染会话行；
- 聊天面板按气泡中心是否越过列表中轴判断自己/对方；
- 输入框是 e2e 标记的富文本编辑器，发送按钮带 e2e 类名。

具体选择器不在这里：它们加密存在 `selector_tables.py`，运行时由
`selector_keys.sel()` 按别名取出（见该模块文档）。改选择器要改
`selector_tables_src.py` 后重新生成密文。

发送成功与否以「消息列表里出现自己发出的这条文本」为主证据（网页版私信走 WebSocket，
不一定有 `/message/send` HTTP 回执），HTTP 回执只作为附加证据。
"""

from __future__ import annotations

import json
import random
import re
import time
from typing import Dict, List, Optional
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import Browser, Error as PlaywrightError
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .browser import DOUYIN_ORIGIN, has_authenticated_session
from . import im_protocol
from .private_message_browser import normalize_message
from .private_message_runtime import MessageCancelled, SendOutcome
from .visible_handoff import handoff_verification
from .private_message_verification import (
    MessageVerificationMixin,
    VerificationRequired,
    hide_trust_login,
)
from .selector_keys import sel
from .frame_bus import attach as attach_frame


CHAT_URL = DOUYIN_ORIGIN + "/chat"

# 会话列表容器：运行时从选择器表取，代码里不留明文
EMPTY_LIST_MARKERS = ("暂无会话",)
SKIP_NAMES = re.compile(r"^(消息|搜索|联系人|聊天|私信|全部|未读|已读|系统通知|系统消息|陌生人消息)$")


def conversation_fingerprint(name: str, snippet: str) -> str:
    """会话指纹：昵称 + 摘要前 40 字（与参考实现的 pushItem key 一致）。"""
    return "{}::{}".format(normalize_message(name or ""), normalize_message(snippet or "")[:40])


def snippet_looks_like_own_text(snippet: str, own_lines) -> bool:
    """摘要是不是我们自己刚发出去的话术（防止把自己消息当成待回复）。"""
    cleaned = normalize_message(snippet or "")
    if not cleaned:
        return False
    for line in own_lines:
        candidate = normalize_message(line)
        if not candidate:
            continue
        if cleaned == candidate:
            return True
        if len(candidate) >= 8 and cleaned.startswith(candidate[: min(len(candidate), 24)]):
            return True
    return False


class AutoReplyBrowserTransport(MessageVerificationMixin):
    """一个运行期复用的 Playwright 浏览器，按账号懒创建独立 context。"""

    IDENTITY_PAGE = "/user/self"

    def __init__(
        self,
        browser_service,
        headless: bool = True,
        timeout_ms: int = 20000,
        rng: Optional[random.Random] = None,
        manual_timeout_seconds: Optional[float] = None,
    ) -> None:
        self.service = browser_service
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.rng = rng or random.Random()
        self._playwright = None
        self._browser: Optional[Browser] = None
        # 本次启动的浏览器实例标记，见 _launch_browser。
        self._instance_tag = ""
        self._contexts: Dict[str, tuple] = {}
        self.saved_states: Dict[str, dict] = {}
        self._verified: set = set()
        # 账号 → 当前打开的会话 id（协议直发要用）
        self._conversation_ids: Dict[str, str] = {}
        self._active_gate = None
        self.manual_timeout_seconds = (
            manual_timeout_seconds
            if manual_timeout_seconds is not None
            else getattr(getattr(browser_service, "config", None), "login_timeout_seconds", 300)
        )

    # ---------------------------------------------------------------- 生命周期

    def __enter__(self):
        self._playwright = sync_playwright().start()
        try:
            self._launch_browser()
        except Exception:
            self._playwright.stop()
            raise
        return self

    def _launch_browser(self) -> None:
        """启动一个浏览器实例，并给它打上本对象的唯一标记。

        标记只用于万一需要精准结束进程（`--dyops-instance=<tag>`），
        正常流程靠 close；不带标记启动的旧行为在这里已经不需要了。
        """
        self._instance_tag = uuid4().hex
        edge = self.service.require_edge()
        options = self.service.launch_options(
            edge, self.headless, instance_tag=self._instance_tag
        )
        self._browser = self._playwright.chromium.launch(**options)

    def _restart_browser(self, progress=None) -> None:
        """浏览器进程被外部结束后重建一个。

        2026-11-25：私信看门狗强制解卡时误杀了这里的浏览器，`_browser` 变成死句柄，
        而整轮任务不会退出 `with self.transport`，于是每一轮都在死 browser 上
        new_context，日志刷「Target page, context or browser has been closed」，
        一条都不回复，直到重启程序。这里补上自愈：断线就重建。
        `saved_states` 不清，账号不用重新登录。
        """
        old = self._browser
        self._browser = None
        # 旧 context/page 都在已经消失的进程里，继续留着只会在下一轮再抛一次「已关闭」。
        self._contexts.clear()
        self._verified.clear()
        self._conversation_ids.clear()
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001 - 进程已经没了，关不掉是正常现象
                pass
        if self._playwright is None:
            self._playwright = sync_playwright().start()
        if progress:
            progress("浏览器连接已断开，正在重新启动…")
        self._launch_browser()

    def __exit__(self, *_args):
        try:
            for account_id, (context, _page) in list(self._contexts.items()):
                try:
                    self.saved_states[account_id] = context.storage_state()
                except Exception:
                    pass
            if self._browser:
                self._browser.close()
        finally:
            self._contexts.clear()
            if self._playwright:
                self._playwright.stop()

    def close_account(self, account_id: str) -> None:
        session = self._contexts.pop(account_id, None)
        if not session:
            return
        context, _page = session
        try:
            self.saved_states[account_id] = context.storage_state()
        except Exception:
            pass
        try:
            context.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ 会话

    def _page_alive(self, page) -> bool:
        """页面所属浏览器还在不在。

        实测（2026-11-25）：浏览器进程被结束后，`browser.is_connected()`、
        `browser.contexts`、`page.is_closed()` 全都还是缓存里的旧值（True/False/False），
        只有真正发一次 RPC 才会抛「Target page, context or browser has been closed」。
        `wait_for_timeout` 走的是页面级 RPC、不碰 DOM，页面正在换页时也不会误判。
        """
        try:
            page.wait_for_timeout(1)
            return True
        except PlaywrightError:
            return False

    def _session(self, account, storage, stop, pause, progress):
        """返回 (context, page)；账号身份不可用时返回 (None, SendOutcome)。"""
        if self._browser is None or not self._browser.is_connected():
            self._restart_browser(progress)
        existing = self._contexts.get(account.id)
        if existing and not existing[1].is_closed() and not self._page_alive(existing[1]):
            # 进程已经没了，但句柄还停在缓存状态：整组作废，重建浏览器。
            self._restart_browser(progress)
            existing = None
        if existing and not existing[1].is_closed():
            context, page = existing
            if account.id in self._verified:
                return (context, page), None
        else:
            if existing is not None:
                # page 已经被关掉：先把旧 context 关干净，避免 Playwright 上下文泄漏
                try:
                    existing[0].close()
                except Exception:
                    pass
                self._contexts.pop(account.id, None)
            try:
                context = self.service._new_context(
                    self._browser, self.saved_states.get(account.id, storage), account_id=account.id
                )
            except PlaywrightError:
                # 浏览器刚被杀时 is_connected() 还是缓存里的 True（实测），
                # 第一次真正发 RPC 才暴露断开。重建一次再试，别让这一轮白跑。
                self._restart_browser(progress)
                context = self.service._new_context(
                    self._browser, self.saved_states.get(account.id, storage), account_id=account.id
                )
            context.set_default_timeout(min(self.timeout_ms, 6000))
            hide_trust_login(context)
            page = context.new_page()
            self._contexts[account.id] = (context, page)

        if not has_authenticated_session(context.cookies([DOUYIN_ORIGIN])):
            self.close_account(account.id)
            return None, SendOutcome(
                "needs_human", "未检测到有效登录态，请重新登录", halt=True, session_status="expired",
            )
        try:
            page.goto(DOUYIN_ORIGIN + self.IDENTITY_PAGE, wait_until="commit", timeout=self.timeout_ms)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        # 登录失效时 /user/self 会被整页重定向到登录页（SPA 异步渲染），
        # 轮询检测最多 4 秒，确认失效立即返回，避免误判「暂无会话」。
        if self._wait_login_check(page):
            return (context, page), SendOutcome(
                "needs_human", "登录已失效，请重新登录", halt=True, session_status="expired",
            )
        if self._has_challenge(page):
            # 先用项目既有的本地滑块求解（系统设置里「自动验证」开关控制）
            if not self._resolve_challenge(page, "自动回复", stop, pause, progress, account_id=account.id):
                return (context, page), SendOutcome(
                    "needs_human",
                    "页面要求验证（自动验证未通过），请在账号管理中人工处理后重试",
                    halt=True, session_status="needs_human",
                )
            # 人工验证成功后 _rebuild_context 已经关掉旧 context 并建了新 page；
            # 继续用旧 page 会报「Target page, context or browser has been closed」。
            rebuilt = self._contexts.get(account.id)
            if rebuilt:
                context, page = rebuilt
        if self._login_visible(page):
            return (context, page), SendOutcome(
                "needs_human", "登录已失效，请重新登录", halt=True, session_status="expired",
            )
        if pause:
            pause.checkpoint(stop)
        self._verified.add(account.id)
        return (context, page), None

    def _looks_like_slider(self, page) -> bool:
        """只有出现滑块/缺口元素才值得跑本地求解。"""
        try:
            return page.locator(sel("pm.slider_markers")).count() > 0
        except Exception:
            return False

    STRONG_TITLE_MARKERS = ("验证码", "安全验证", "中间页")

    def _is_blocked(self, page) -> bool:
        """只有可见验证 UI 或验证页标题才算被拦（后台预载的 SDK 不算）。"""
        try:
            title = page.title() or ""
        except Exception:
            title = ""
        if any(marker in title for marker in self.STRONG_TITLE_MARKERS):
            return True
        return bool(self._has_challenge(page))

    def _resolve_challenge(self, page, label: str, stop, pause, progress=None, account_id: str = "") -> bool:
        """验证处置顺序：本地滑块求解 → 人工接管可见窗口 → 都不行才算失败。"""
        if not self._has_challenge(page):
            return True
        report = progress or (lambda *_args, **_kwargs: None)
        solved = False
        if self._looks_like_slider(page):
            try:
                solved = bool(self.service._try_auto_solve(page, report, label, stop))
            except Exception:
                solved = False
        else:
            report("{}：当前验证不是滑块（点选/短信/扫码等），跳过本地自动求解，直接转人工".format(label))
        if solved:
            page.wait_for_timeout(800)
            if pause:
                pause.checkpoint(stop)
            if not self._has_challenge(page):
                return True
        if not account_id:
            return False
        # 滑块解不掉（例如点选图）→ 转人工：开可见窗口，用户过完把新会话交回后台
        storage = None
        session = self._contexts.get(account_id)
        try:
            if session:
                storage = session[0].storage_state()
        except Exception:
            storage = None
        target_url = page.url or DOUYIN_ORIGIN
        state = handoff_verification(
            self.service,
            storage or self.saved_states.get(account_id),
            target_url,
            self._has_challenge,
            stop,
            report,
            label=label,
            playwright=self._playwright,
        )
        if not state:
            return False
        fresh = self._rebuild_context(account_id, state)
        try:
            fresh.goto(target_url, wait_until="commit", timeout=self.timeout_ms)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        return not self._has_challenge(fresh)

    def _rebuild_context(self, account_id: str, state: Dict[str, object]) -> Page:
        old = self._contexts.pop(account_id, None)
        if old:
            try:
                old[0].close()
            except Exception:
                pass
        self.saved_states[account_id] = state
        self._verified.discard(account_id)
        context = self.service._new_context(self._browser, state, account_id=account_id)
        context.set_default_timeout(min(self.timeout_ms, 6000))
        hide_trust_login(context)
        page = context.new_page()
        self._contexts[account_id] = (context, page)
        self._conversation_ids.pop(account_id, None)
        return page

    def _page_of(self, account_id: str) -> Optional[Page]:
        session = self._contexts.get(account_id)
        return session[1] if session else None

    # ------------------------------------------------------------ 协议会话列表

    def _protocol_conversation_list(self, page: Page, progress=None) -> List[Dict[str, object]]:
        """用自写报文拉一次「陌生人消息」会话列表；解析不出条目就返回空。

        会话列表的字段号在不同版本会挪动，所以这里只做「补充」：
        解析到会话 id 就用来补 DOM 行缺失的 id，解析不到不影响 DOM 结果。
        """
        try:
            headers = self._protocol_headers(page)
            body = im_protocol.conversation_list_body(user_agent=headers.get("user-agent", ""))
            response = page.request.post(
                im_protocol.IM_API_ORIGIN + "/v1/stranger/get_conversation_list",
                data=body,
                headers=headers,
                timeout=20000,
            )
            raw = response.body()
            if response.status != 200 or not im_protocol.envelope_ok(raw):
                return []
            return im_protocol.parse_conversation_list(raw)
        except (PlaywrightError, PlaywrightTimeoutError):
            return []
        except Exception:  # noqa: BLE001 - 协议只是补充，不能让扫描失败
            return []

    # ------------------------------------------------------------ 等列表就绪

    def _chat_list_length(self, page: Page) -> int:
        try:
            return int(
                page.evaluate(
                    """(sel) => {
                    const wrap = document.querySelector(sel);
                    if (!wrap) return -1;
                    return (wrap.innerText || '').trim().length;
                    }""",
                    sel("pm.chat_list"),
                )
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            return -1

    def _wait_chat_ready(self, page: Page, stop, pause, timeout: float = 25.0, reloads: int = 2) -> bool:
        """等会话列表渲染出内容；「暂无会话」或长时间空白时重载一次再等。"""
        for attempt in range(reloads + 1):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if stop.is_set():
                    raise MessageCancelled("自动回复已停止")
                if pause:
                    pause.checkpoint(stop, lambda: page.wait_for_timeout(120))
                if self._chat_list_length(page) > 2:
                    return True
                page.wait_for_timeout(500)
            if attempt < reloads:
                try:
                    page.reload(wait_until="commit", timeout=self.timeout_ms)
                except (PlaywrightError, PlaywrightTimeoutError):
                    return False
        return False

    # ------------------------------------------------------------------ 扫描

    def scan_conversations(self, account, storage, limit, stop, pause, progress) -> Dict[str, object]:
        """扫描私信会话列表（必要时自动展开「陌生人消息」聚合盒）。"""
        session, failure = self._session(account, storage, stop, pause, progress)
        if failure:
            return {"ok": False, "outcome": failure}
        context, page = session
        attach_frame("auto_reply", page)
        try:
            # 每次扫描都重新加载 /chat：页面停在旧 DOM 上时，客户新发来的消息和
            # 未读角标不会自己刷出来（无头环境的 WebSocket 推送不可靠），扫描读到的
            # 还是上一轮的会话摘要 —— 表现就是「客户明明发了消息，却判定没有未读」，
            # 于是永远不回复。reload 是拿最新状态最可靠的方式。
            try:
                if "/chat" in (page.url or ""):
                    page.reload(wait_until="commit", timeout=self.timeout_ms)
                else:
                    page.goto(CHAT_URL, wait_until="commit", timeout=self.timeout_ms)
            except (PlaywrightError, PlaywrightTimeoutError):
                try:
                    page.goto(CHAT_URL, wait_until="commit", timeout=self.timeout_ms)
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
            # 登录失效时 /chat 会整页渲染成登录页，会话列表永远加载不出来。
            # 先轮询检测登录态，给出明确提示，而不是让 _wait_chat_ready 空等后误报「暂无会话」。
            if self._wait_login_check(page):
                raise VerificationRequired("登录已失效，请重新登录")
            if not self._wait_chat_ready(page, stop, pause):
                if self._login_visible(page):
                    raise VerificationRequired("登录已失效，请重新登录")
                return {"ok": False, "error": "私信会话列表未在限定时间内加载出来（页面显示「暂无会话」）"}
            self._check_gate(page)
            if self._has_challenge(page):
                if not self._resolve_challenge(page, "自动回复", stop, pause, progress, account_id=account.id):
                    raise VerificationRequired(
                        "页面要求验证（自动验证未通过），已暂停自动回复"
                    )
                # 人工验证后旧 context/page 已被重建：换回新句柄再扫，
                # 否则 page.evaluate 会撞「Target page closed」并被吞成"扫描失败"。
                rebuilt = self._page_of(account.id)
                if rebuilt is not None:
                    page = rebuilt
            if self._login_visible(page):
                raise VerificationRequired("登录已失效，请重新登录")
            raw = page.evaluate(_build_scan_script(limit))
            if pause:
                pause.checkpoint(stop)
            rows = list((raw or {}).get("rows") or [])
            protocol_rows = self._protocol_conversation_list(page, progress)
            if protocol_rows:
                by_name = {str(item.get("name") or ""): item for item in rows}
                for entry in protocol_rows:
                    name = str(entry.get("name") or "")
                    conversation_id = str(entry.get("conversation_id") or "")
                    if name and name in by_name:
                        # DOM 的昵称/摘要更准，协议补上会话 id 与未读数
                        if conversation_id and not by_name[name].get("conversationId"):
                            by_name[name]["conversationId"] = conversation_id
                        if int(entry.get("unread") or 0) > int(by_name[name].get("unread") or 0):
                            by_name[name]["unread"] = int(entry.get("unread") or 0)
                    elif name and conversation_id:
                        rows.append(
                            {
                                "name": name,
                                "snippet": str(entry.get("snippet") or ""),
                                "unread": int(entry.get("unread") or 0),
                                "conversationId": conversation_id,
                            }
                        )
                if progress:
                    progress("　└ 协议会话列表补充 {} 条".format(len(protocol_rows)))
            parsed = []
            for item in rows:
                name = str(item.get("name") or "").strip()
                if not name or len(name) < 2 or len(name) > 60 or SKIP_NAMES.match(name):
                    continue
                snippet = str(item.get("snippet") or "").strip()
                parsed.append(
                    {
                        "name": name,
                        "snippet": snippet,
                        "unread": int(item.get("unread") or 0),
                        "conversation_id": str(item.get("conversationId") or ""),
                        "fingerprint": conversation_fingerprint(name, snippet),
                    }
                )
            return {
                "ok": True,
                "items": parsed,
                "expanded": bool((raw or {}).get("expanded")),
                "total_rows": int((raw or {}).get("totalRows") or len(rows)),
            }
        except VerificationRequired as error:
            # 登录失效与验证码都用 VerificationRequired 抛出，按文案区分状态：
            # 「登录已失效」→ expired（提示重新登录），其余 → needs_human（人工处理验证）。
            message = str(error)
            status = "expired" if "登录" in message else "needs_human"
            return {
                "ok": False,
                "outcome": SendOutcome("needs_human", message, halt=True, session_status=status),
            }
        except MessageCancelled:
            raise
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            return {"ok": False, "error": "扫描会话列表失败：{}".format(str(error).splitlines()[0][:200])}

    # ------------------------------------------------------------------ 打开

    def open_conversation(self, account_id: str, name: str, stop, pause) -> Dict[str, object]:
        session = self._contexts.get(account_id)
        if not session:
            return {"ok": False, "error": "会话窗口未就绪"}
        _context, page = session
        attach_frame("auto_reply", page)
        try:
            # 点击前记下当前会话 id：点开后 store 的 curConversationId 更新有滞后，
            # 若它还是点击前那个旧 id，说明「还没切过去」，此时若拿它去协议直发，
            # 会把给这个人的回复发到上一个人（已读却没收到回复的真凶）。
            before_id = self._current_conversation_id(page)
            if not self._find_and_click_row(page, name):
                return {"ok": False, "error": "未在会话列表中找到「{}」".format(name)}
            if pause:
                pause.checkpoint(stop)
            editor = self._wait_editor(page, stop, pause, timeout_ms=12000)
            if editor is None:
                return {"ok": False, "error": "会话已点开但消息输入框未出现"}
            # 轮询等 curConversationId 真正切到目标会话（最多 3.5 秒）。
            conversation_id = ""
            deadline = time.monotonic() + 3.5
            while time.monotonic() < deadline:
                current = self._current_conversation_id(page)
                if current and current != before_id:
                    conversation_id = current
                    break
                page.wait_for_timeout(250)
            if conversation_id:
                self._conversation_ids[account_id] = conversation_id
            else:
                # 拿不到可靠的新会话 id：清掉缓存，别让上一次的 id 残留，
                # 发送会自动退回页面输入（DOM 有消息回显校验，不会发错人）。
                self._conversation_ids.pop(account_id, None)
            return {"ok": True, "conversation_id": conversation_id}
        except MessageCancelled:
            raise
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            return {"ok": False, "error": "打开会话失败：{}".format(str(error).splitlines()[0][:200])}

    def _current_conversation_id(self, page: Page) -> str:
        """从页面 IM store 里取当前会话 id（形如 0:1:<自己uid>:<对方uid>）。

        只认明确的 `curConversationId`：它对应「当前点开的会话」。取不到就返回
        空串，让发送走页面输入兜底。绝不能退回 `conversationMap` 的「第一个 key」——
        那是任意一个会话，协议直发会把回复发到错误的人（误回复 / 隐私泄露）。
        """
        try:
            value = page.evaluate(
                """() => {
                try {
                  const cs = window.conversationStore;
                  if (!cs) return '';
                  if (cs.curConversationId) return String(cs.curConversationId);
                } catch (e) {}
                return ''; }"""
            )
            return str(value or "")
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""

    def _find_and_click_row(self, page: Page, name: str) -> bool:
        """按昵称点击会话行；找不到就展开「陌生人消息」再试。

        会话列表是 react-window 虚拟列表：扫描脚本滚动列表后，目标行可能已被
        卸载（滚出可视区），``locator.count()`` 里根本没有它。所以这里先把列表
        滚回顶部，再边滚边找，覆盖整列，而不是只搜当前可视区。
        """
        target = normalize_message(name)
        for attempt in range(2):
            # 先滚回顶部，避免扫描阶段把列表滚到半途，目标行被卸载
            try:
                page.evaluate(
                    """() => {
                    for (const el of document.querySelectorAll('div')) {
                      const st = getComputedStyle(el);
                      if (!['auto','scroll','overlay'].includes(st.overflowY)) continue;
                      if (el.scrollHeight <= el.clientHeight + 10) continue;
                      const r = el.getBoundingClientRect();
                      if (r.width <= 0 || r.height <= 0 || r.left > 460) continue;
                      el.scrollTop = 0;
                    }
                    }"""
                )
                page.wait_for_timeout(250)
            except (PlaywrightError, PlaywrightTimeoutError):
                pass

            if self._try_click_visible_rows(page, target):
                return True

            # 可视区没找到：逐屏向下滚动，每屏再找一次
            try:
                scroller = page.evaluate(
                    """() => {
                    const candidates = [];
                    for (const el of document.querySelectorAll('div')) {
                      const st = getComputedStyle(el);
                      if (!['auto','scroll','overlay'].includes(st.overflowY)) continue;
                      if (el.scrollHeight <= el.clientHeight + 10) continue;
                      const r = el.getBoundingClientRect();
                      if (r.width <= 0 || r.height <= 0 || r.left > 460) continue;
                      candidates.push({h: el.clientHeight, sh: el.scrollHeight});
                    }
                    candidates.sort((a, b) => b.sh - a.sh);
                    return candidates.length ? candidates[0].h : 0;
                    }"""
                )
            except (PlaywrightError, PlaywrightTimeoutError):
                scroller = 0
            if not scroller:
                if attempt == 0 and page.locator(sel("pm.stranger_box")).count():
                    self._expand_stranger_box(page)
                continue

            step = max(140, int(scroller * 0.7))
            for _ in range(8):
                page.evaluate(
                    """(step) => {
                    for (const el of document.querySelectorAll('div')) {
                      const st = getComputedStyle(el);
                      if (!['auto','scroll','overlay'].includes(st.overflowY)) continue;
                      if (el.scrollHeight <= el.clientHeight + 10) continue;
                      const r = el.getBoundingClientRect();
                      if (r.width <= 0 || r.height <= 0 || r.left > 460) continue;
                      el.scrollTop = el.scrollTop + step;
                    }
                    }""",
                    step,
                )
                page.wait_for_timeout(200)
                if self._try_click_visible_rows(page, target):
                    return True

            if attempt == 0 and page.locator(sel("pm.stranger_box")).count():
                self._expand_stranger_box(page)
        return False

    def _try_click_visible_rows(self, page: Page, target: str) -> bool:
        """在当前可视区的会话行里按昵称精确点击。找到返回 True。"""
        rows = page.locator(sel("pm.row"))
        try:
            count = min(rows.count(), 200)
        except PlaywrightError:
            count = 0
        for index in range(count):
            row = rows.nth(index)
            try:
                title = row.locator(sel("pm.row_title")).first.inner_text(timeout=1200)
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
            if normalize_message(title) != target:
                # 不做子串兜底：会话摘要里出现目标昵称（别人提到他）时会点错会话，
                # 话术就发给别人了。匹配不到就继续找，找不到返回失败交人工处理。
                continue
            try:
                row.scroll_into_view_if_needed(timeout=2000)
                row.click(timeout=5000)
                return True
            except (PlaywrightError, PlaywrightTimeoutError):
                try:
                    row.locator(sel("pm.row_area2")).first.click(timeout=3500)
                    return True
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
        return False

    def _expand_stranger_box(self, page: Page) -> None:
        try:
            page.locator(sel("pm.stranger_box")).first.click(timeout=5000)
            page.wait_for_timeout(1200)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass

    def _wait_editor(self, page: Page, stop, pause, timeout_ms: int = 12000):
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            if stop.is_set():
                raise MessageCancelled("自动回复已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(60))
            for selector in (sel("pm.editor"), sel("pm.editor_textarea"), sel("pm.editor_placeholder")):
                locator = page.locator(selector)
                try:
                    count = min(locator.count(), 4)
                except PlaywrightError:
                    continue
                for index in range(count):
                    candidate = locator.nth(index)
                    try:
                        if candidate.is_visible():
                            return candidate
                    except PlaywrightError:
                        continue
            page.wait_for_timeout(200)
        return None

    # -------------------------------------------------------------- 读取消息

    def read_last_messages(self, account_id: str, stop, pause) -> Dict[str, object]:
        session = self._contexts.get(account_id)
        if not session:
            return {"ok": False, "error": "会话窗口未就绪"}
        _context, page = session
        try:
            result = page.evaluate(_build_read_script())
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            return {"ok": False, "error": "读取消息失败：{}".format(str(error).splitlines()[0][:200])}
        if pause:
            pause.checkpoint(stop)
        if not isinstance(result, dict):
            return {"ok": False, "error": "消息列表结构无法识别"}
        return {
            "ok": True,
            "messages": list(result.get("messages") or []),
            "last_peer": str(result.get("lastPeer") or ""),
            "last_self": str(result.get("lastSelf") or ""),
            "self_count": int(result.get("selfCount") or 0),
        }

    # ------------------------------------------------------------------ 发送

    def send_text(self, account_id: str, text: str, stop, pause, progress) -> SendOutcome:
        """发一条文本：先用页面输入发送（有气泡回显），失败再退回协议直发。

        为什么页面输入优先（2026-10-31 实测纠正）：
        协议直发虽然快（一句 HTTP 就成），但它是「绕过页面」发的，聊天窗口不会
        自动刷新出这条气泡。客户在抖音里看到的就是「对方已读、但没有回复」——
        回执写着成功、客户却以为没回。页面输入发送后消息列表会立刻回显自己这条
        气泡，既是发送成功的硬证据，也是客户真正看得见的结果。
        """
        if not normalize_message(text):
            return SendOutcome("failed", "消息正文为空")
        dom_outcome = self._send_text_dom(account_id, text, stop, pause, progress)
        if dom_outcome.state != "failed":
            return dom_outcome
        # 页面输入失败（输入框没出来 / 编辑器校验不过 / 发送后无回显）才退回协议直发。
        if progress:
            progress("　└ 页面发送未成功（{}），改用协议直发".format(
                (dom_outcome.error or "原因未说明")[:80]))
        protocol_outcome = self._send_text_protocol(account_id, text, stop, pause, progress)
        if protocol_outcome is not None:
            return protocol_outcome
        return dom_outcome

    # ---------------------------------------------------------- 协议直发

    def _protocol_headers(self, page: Page) -> Dict[str, str]:
        try:
            user_agent = page.evaluate("() => navigator.userAgent") or ""
        except (PlaywrightError, PlaywrightTimeoutError):
            user_agent = ""
        return {
            "content-type": "application/x-protobuf",
            "accept": "*/*",
            "origin": DOUYIN_ORIGIN,
            "referer": DOUYIN_ORIGIN + "/",
            "user-agent": user_agent,
            "accept-language": "zh-CN,zh;q=0.9",
        }

    def _send_text_protocol(self, account_id: str, text: str, stop, pause, progress) -> Optional[SendOutcome]:
        session = self._contexts.get(account_id)
        if not session:
            return SendOutcome("failed", "会话窗口未就绪")
        _context, page = session
        conversation_id = self._conversation_ids.get(account_id) or ""
        if not conversation_id:
            # 只信任 open_conversation 确认过「curConversationId 已切换到目标」的 id。
            # 这里绝不能再随手取一次 curConversationId：点开新会话后它会短暂还是
            # 上一个会话的 id，拿它直发等于把回复发给上一个人（已读却收不到回复）。
            # 没有可靠 id 就返回 failed，由 send_text 退到页面输入（有回显校验）。
            return SendOutcome("failed", "未确认当前会话 id，改用页面输入")
        if pause:
            pause.checkpoint(stop)
        body = im_protocol.send_text_body(
            conversation_id, text, user_agent=self._protocol_headers(page)["user-agent"]
        )
        try:
            response = page.request.post(
                im_protocol.IM_API_ORIGIN + im_protocol.SEND_MESSAGE_PATH,
                data=body,
                headers=self._protocol_headers(page),
                timeout=30000,
            )
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            return SendOutcome("failed", "协议请求异常：{}".format(str(error).splitlines()[0][:160]))
        raw = response.body()
        parsed = im_protocol.parse_send(raw)
        message_id = str(parsed.get("message_id") or "")
        # 成功判定收紧为「HTTP 200 + 业务码 0 + 有明确 message_id」。
        # 之前 `status_text in ("OK","ok","")` 把「状态串为空」也算成功，配合
        # parse_send 里 code 默认 0，接口被风控/拉黑却回 200 时会判 sent，客户
        # 实际一条没收到还不重发（假发送）。message_id 是发送成功回执的硬证据，
        # 有它才认成功；空状态串不再单独当成功凭据。
        if (
            response.status == 200
            and int(parsed.get("code") or 0) == 0
            and message_id
        ):
            if progress:
                progress("　└ 协议直发成功（HTTP 200，业务码 0）")
            return SendOutcome("sent", message_id=message_id)
        detail = str(parsed.get("detail") or "")[:120]
        return SendOutcome(
            "failed",
            "HTTP {} code={}{}".format(
                response.status, parsed.get("code"), " " + detail if detail else ""
            ),
        )

    # ---------------------------------------------------------- 页面输入

    def _send_text_dom(self, account_id: str, text: str, stop, pause, progress) -> SendOutcome:
        session = self._contexts.get(account_id)
        if not session:
            return SendOutcome("failed", "会话窗口未就绪")
        _context, page = session
        expected = normalize_message(text)
        if not expected:
            return SendOutcome("failed", "消息正文为空")
        try:
            editor = self._wait_editor(page, stop, pause, timeout_ms=12000)
            if editor is None:
                return SendOutcome("failed", "消息输入框未出现")
            self._check_gate(page)

            before = self.read_last_messages(account_id, stop, pause)
            if not before.get("ok"):
                # 基线读不到就无法判断「这条是不是刚发出去的」：以前把 before_self 当 0，
                # 会话里任意一条历史气泡都会被下面第一分支判成本次发送成功（假 sent，
                # 而 sent 不再重发，客户永远收不到）。这里放弃页面发送，交给 send_text
                # 退回协议直发 —— 协议直发有真实 HTTP 回执，不靠气泡猜。
                return SendOutcome(
                    "failed",
                    "发送前读取会话失败（{}），本次未通过页面发送".format(
                        str(before.get("error") or "原因未知")[:80]
                    ),
                )
            before_self = int(before.get("self_count") or 0)
            # 发送前「最后一条自己发的文本」：话术是模板，同一个客户连发两条时
            # 上一条回复的内容和这次一模一样，只看文本会被旧气泡骗成「已发出」。
            before_last_self = normalize_message(before.get("last_self") or "")

            editor.click()
            try:
                editor.press("Control+A")
                editor.press("Delete")
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
            # Slate 富文本编辑器对 fill() 不稳定，优先用键盘插入文本
            try:
                page.keyboard.insert_text(text)
            except (PlaywrightError, PlaywrightTimeoutError):
                try:
                    editor.fill(text)
                except (PlaywrightError, PlaywrightTimeoutError):
                    return SendOutcome("failed", "无法把话术输入到编辑器")
            if expected not in normalize_message(_editor_text(editor)):
                page.wait_for_timeout(300)
                if expected not in normalize_message(_editor_text(editor)):
                    return SendOutcome("failed", "输入内容与发送计划不一致（编辑器内容校验失败）")

            if self._has_challenge(page):
                if not self._resolve_challenge(page, "自动回复", stop, pause, progress, account_id=account_id):
                    return SendOutcome(
                        "needs_human", "发送前出现验证（自动验证未通过），已暂停自动回复",
                        halt=True, session_status="needs_human",
                    )
                # 人工验证后旧 page 与旧 editor 都已随 context 一起销毁，
                # 继续用死句柄会抛 Target closed。这里放弃页面发送，
                # 交给 send_text 退回协议直发（有真实 HTTP 回执，不靠气泡猜）。
                return SendOutcome("failed", "验证通过但页面已重建，本次改用协议直发")
            if self._login_visible(page):
                return SendOutcome("needs_human", "登录已失效，请重新登录", halt=True, session_status="expired")

            receipts: List[int] = []

            def capture(response):
                parsed = urlsplit(response.url)
                host = parsed.hostname or ""
                allowed = host == urlsplit(DOUYIN_ORIGIN).hostname or host.endswith(".douyin.com")
                if allowed and response.request.method == "POST" and re.search(r"/(message|msg)/send/?$", parsed.path):
                    receipts.append(response.status)

            page.on("response", capture)
            try:
                if pause:
                    pause.checkpoint(stop, lambda: page.wait_for_timeout(60))
                clicked = False
                buttons = page.locator(sel("pm.send_btn_svg"))
                try:
                    if buttons.count() and buttons.first.is_visible():
                        buttons.first.click(timeout=4000)
                        clicked = True
                except (PlaywrightError, PlaywrightTimeoutError):
                    clicked = False
                if not clicked:
                    editor.press("Enter")
                # 以消息列表里出现自己这条文本为主要成功证据
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    page.wait_for_timeout(300)
                    if pause:
                        pause.checkpoint(stop, lambda: page.wait_for_timeout(30))
                    after = self.read_last_messages(account_id, stop, pause)
                    if not after.get("ok"):
                        continue
                    self_count = int(after.get("self_count") or 0)
                    last_self = normalize_message(after.get("last_self") or "")
                    if self_count > before_self and (not last_self or expected in last_self):
                        if progress:
                            progress("　└ 已发出（消息列表回显确认）")
                        return SendOutcome("sent", message_id="dom-echo")
                    if expected and last_self and expected in last_self \
                            and last_self != before_last_self:
                        # 兜底：气泡总数没涨（虚拟列表滚动会数不准），但「最后一条
                        # 自己发的」确实从别的内容变成了本次话术 —— 才算证据。
                        # 少了 last_self != before_last_self 这一条，同一个客户第二次
                        # 触发相同话术时，旧气泡还在列表里，即使这次根本没发出去
                        # 也会被判“已发出”，而 sent 不再重发（客户永远收不到）。
                        if progress:
                            progress("　└ 已发出（最后一条为自己发出的新文本）")
                        return SendOutcome("sent", message_id="dom-echo")
            finally:
                page.remove_listener("response", capture)

            if receipts:
                # 状态码必须分流：旧实现把任意状态码都记成 sent，429（限频）/
                # 500 也会写成「已回复」，而 sent 不再重发 —— 客户实际一条没收到。
                status = receipts[0]
                if 200 <= status < 300:
                    return SendOutcome("sent", message_id="http-{}".format(status))
                if status in (401, 403):
                    return SendOutcome(
                        "needs_human",
                        "发送回执 HTTP {}：会话或风控被服务端拒绝，请重新登录后重试".format(status),
                        halt=True,
                        session_status="expired" if status == 401 else "needs_human",
                    )
                if status == 429:
                    return SendOutcome(
                        "needs_human", "发送回执 HTTP 429：请求过于频繁，已暂停自动回复", halt=True,
                    )
                return SendOutcome(
                    "unknown", "发送回执 HTTP {}，未能确认是否送达，需人工核实".format(status)
                )
            # 输入框被清空**不能**当成「已发送」。页面重渲染、切会话、失焦都会清空输入框，
            # 旧实现把它记成 sent —— 一旦页面抖一下，就会谎报「已回复」，而 sent 的项
            # 不会再重发，客户实际一条都没收到（比报失败更危险）。
            try:
                if not normalize_message(_editor_text(editor)):
                    return SendOutcome(
                        "unknown",
                        "输入框已清空，但没能确认消息出现在会话里；需人工核实是否已回复",
                    )
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
            return SendOutcome("unknown", "已点击发送，但没能确认消息出现在会话里", halt=False)
        except MessageCancelled:
            raise
        except VerificationRequired as error:
            return SendOutcome("needs_human", str(error), halt=True, session_status="needs_human")
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            return SendOutcome("failed", "浏览器操作异常：{}".format(str(error).splitlines()[0][:200]))
        except Exception as error:  # noqa: BLE001
            return SendOutcome("failed", "发送异常：{}".format(str(error).splitlines()[0][:200]))


def _editor_text(editor) -> str:
    try:
        return editor.inner_text() or ""
    except PlaywrightError:
        try:
            return editor.input_value() or ""
        except PlaywrightError:
            return ""


def _selector_list(selectors) -> str:
    return json.dumps(list(selectors), ensure_ascii=False)


def _fill(script: str, mapping: dict) -> str:
    """把脚本里的 __XXX__ 占位符换成实际值。长键先替，避免前缀相撞。"""
    for key in sorted(mapping, key=len, reverse=True):
        script = script.replace(key, str(mapping[key]))
    return script


def _build_scan_script(limit: int) -> str:
    """扫描会话行：必要时先展开「陌生人消息」，再按 data-e2e 行逐条解析。"""
    # 注意：这里必须先赋给 script，再由末尾的 _fill 统一替换占位符。
    # 直接 return 字面量会让 __LIMIT__ 等占位符原样发给浏览器，
    # 报 ReferenceError: __LIMIT__ is not defined。
    script = """
    (async () => {
      const sleep = (ms) => new Promise(r => setTimeout(r, ms));
      const LIMIT = __LIMIT__;
      const ROW = __ROW__;
      const TITLE = __TITLE__;
      const SNIPPET = __SNIPPET__;
      const TIME = __TIME__;
      const UNREAD = __UNREAD__;

      // 1) 只有陌生人消息时，先点开聚合盒，否则列表里一条会话行都没有
      let expanded = 0;
      for (let i = 0; i < 3; i++) {
        const box = document.querySelector(__STRANGER__);
        if (!box) break;
        const area = box.querySelector(__AREA2__) || box;
        try { area.click(); } catch (e) {}
        expanded++;
        await sleep(1000);
        if (document.querySelector(__STRANGER_LIST__)) break;
      }
      await sleep(300);

      const rows = [];
      const seen = new Set();
      const collect = () => {
        for (const el of document.querySelectorAll(ROW)) {
          const titleEl = el.querySelector(TITLE);
          const name = titleEl ? (titleEl.innerText || '').trim() : '';
          if (!name || name.length > 60 || seen.has(name)) continue;
          const snippetEl = el.querySelector(SNIPPET);
          let snippet = snippetEl ? (snippetEl.innerText || '').trim() : '';
          // 群会话摘要形如「昵称：内容」，只保留内容
          const strip = snippet.match(/^[^：:]{1,20}[：:]\\s*(.+)$/);
          if (strip) snippet = strip[1].trim();
          const timeEl = el.querySelector(TIME);
          let unread = 0;
          for (const badge of el.querySelectorAll(UNREAD)) {
            const cls = String(badge.className || '');
            // 静音的 8px 空角标是占位，不是未读
            if (/muted/i.test(cls)) continue;
            const text = (badge.innerText || '').trim();
            const digits = (text.match(/\\d+/) || [''])[0];
            const value = digits ? parseInt(digits, 10) : 0;
            if (value > unread) unread = value;
          }
          const convId = el.getAttribute('data-conversation-id')
            || (el.dataset && (el.dataset.conversationId || el.dataset.id)) || '';
          seen.add(name);
          rows.push({ name, snippet, time: timeEl ? (timeEl.innerText || '').trim() : '',
                      unread, conversationId: convId });
          if (LIMIT > 0 && rows.length >= LIMIT) return;
        }
      };
      collect();

      // 2) 虚拟列表：滚一滚把首屏之外的行也带出来
      if (LIMIT <= 0 || rows.length < LIMIT) {
        const scrollers = [];
        for (const el of document.querySelectorAll('div')) {
          const st = getComputedStyle(el);
          if (!['auto', 'scroll', 'overlay'].includes(st.overflowY)) continue;
          if (el.scrollHeight <= el.clientHeight + 10) continue;
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0 || r.left > 460) continue;
          scrollers.push(el);
        }
        scrollers.sort((a, b) => b.scrollHeight - a.scrollHeight);
        for (const sc of scrollers.slice(0, 2)) {
          const step = Math.max(140, Math.floor(sc.clientHeight * 0.7));
          for (let i = 0; i < 10; i++) {
            sc.scrollTop = sc.scrollTop + step;
            await sleep(180);
            collect();
            if (LIMIT > 0 && rows.length >= LIMIT) break;
          }
        }
      }
      return { rows, expanded, totalRows: document.querySelectorAll(ROW).length };
    })()
    """
    return _fill(script, {
        "__LIMIT__": int(limit),
        "__ROW__": json.dumps(sel("pm.row")),
        "__TITLE__": json.dumps(sel("pm.row_title")),
        "__SNIPPET__": json.dumps(sel("pm.row_snippet")),
        "__TIME__": json.dumps(sel("pm.row_time")),
        "__UNREAD__": json.dumps(sel("pm.row_unread")),
        "__STRANGER__": json.dumps(sel("pm.stranger_box")),
        "__AREA2__": json.dumps(sel("pm.row_area2")),
        "__STRANGER_LIST__": json.dumps(sel("pm.stranger_list")),
    })


def _build_read_script() -> str:
    """读消息列表最后若干条，按气泡中心是否越过列表中轴判断自己/对方。"""
    script = """
    (() => {
      const box = document.querySelector(__MSG_LIST__)
        || document.querySelector(__MSG_WRAP__);
      if (!box) return { messages: [], lastPeer: '', lastSelf: '', selfCount: 0 };
      const rect = box.getBoundingClientRect();
      const mid = rect.left + rect.width / 2;
      const nodes = [];
      for (const el of document.querySelectorAll(__BUBBLE__)) {
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        if (r.left < rect.left - 40 || r.left > rect.right + 40) continue;
        const text = (el.innerText || '').replace(/\\s+/g, ' ').trim();
        nodes.push({ text: text || '[非文本消息]', top: r.top, center: r.left + r.width / 2 });
      }
      nodes.sort((a, b) => a.top - b.top);
      // 我方消息总数按「全部节点」统计，不能 slice(-14)：消息列表长时会截断，
      // 导致发送回执里 self_count 停在 14，发新消息后 before==after 恒相等，
      // 增长判据失效（同一条话术连发两次时会误判 unknown）。
      let totalSelf = 0;
      for (const n of nodes) { if (n.center > mid) totalSelf++; }
      const messages = nodes.slice(-14).map(n => ({ text: n.text, isSelf: n.center > mid }));
      let lastPeer = '', lastSelf = '', selfCount = totalSelf;
      for (const m of messages) {
        if (m.isSelf) { lastSelf = m.text; }
        else if (m.text !== '[非文本消息]') { lastPeer = m.text; }
      }
      return { messages, lastPeer, lastSelf, selfCount };
    })()
    """
    return _fill(script, {
        "__MSG_LIST__": json.dumps(sel("pm.message_list")),
        "__MSG_WRAP__": json.dumps(sel("pm.message_wrapper")),
        "__BUBBLE__": json.dumps(sel("pm.message_bubble")),
    })
