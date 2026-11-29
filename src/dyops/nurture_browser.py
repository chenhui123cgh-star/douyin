"""无头浏览器版养号传输层。

只负责浏览器动作：打开推荐流 / 按关键词搜索并打开第一个作品 / 停留观看 / 点赞 /
收藏 / 看评论 / 进主页 / 下滑下一条 / 跳过直播。什么时候做这些、做多少次，由
:mod:`dyops.nurture_runtime` 按账号配置决定。

页面链路按参考实现（挖客云「自动养号引流」）还原：

- 推荐页模式：打开 ``https://www.douyin.com/``，用真实鼠标点左侧「推荐」，
  点不到就带 ``?recommend=1&from_nav=1`` 直接打开；
- 关键词模式：先预热 ``/search/<关键词>?type=general`` 搜索页，再在页面里用
  XHR 直打 ``/aweme/v1/web/general/search/single/`` 取第一个作品 id，
  最后打开 ``/recommend?modal_id=<id>`` 进入沉浸式播放（DOM 点首卡作为兜底）；
- 单条动作走抖音网页的键盘快捷键：``x``=评论区、``z``=点赞、``c``=收藏、
  ``f``=进作者主页/再按一次返回、``ArrowDown``=下一条；
  滚动用滚轮。参考实现走 Electron ``sendInputEvent``，Playwright 用
  ``keyboard.press`` / ``mouse.wheel``，动作语义一致。
"""

from __future__ import annotations

import json
import random
import re
import time
from typing import Dict, List, Optional
from urllib.parse import quote, urlparse

from playwright.sync_api import Browser, Error as PlaywrightError
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .browser import DOUYIN_ORIGIN, has_authenticated_session
from .private_message_runtime import MessageCancelled
from .visible_handoff import handoff_verification
from .private_message_verification import (
    MessageVerificationMixin,
    VerificationRequired,
    hide_trust_login,
)
from .selector_keys import sel
from .frame_bus import attach as attach_frame


# 实测（2026-10-28 无头浏览器）：`/` 与 `/jingxuan` 只出框架不出视频，
# `/?recommend=1` 与 `/recommend` 都会跳到 /jingxuan 并真正开始播放，故以这两个为准。
HOME_URL = DOUYIN_ORIGIN + "/?recommend=1"
RECOMMEND_URL = DOUYIN_ORIGIN + "/?recommend=1"
RECOMMEND_FALLBACK_URL = DOUYIN_ORIGIN + "/recommend"

# 键盘快捷键（与参考实现的 x/z/c/f 一致）
KEY_COMMENT = "x"
KEY_LIKE = "z"
KEY_COLLECT = "c"
KEY_PROFILE = "f"
KEY_NEXT = "ArrowDown"

LIVE_MARKERS = ("直播中", "正在直播", "进入直播间")


def live_url_reason(url: str) -> str:
    """按 URL 判断是否在直播间；不是直播间返回空串。

    注意 ``https://live.douyin.com/`` 这种广场页 URL 里天然带 ``//live``，
    以前用 ``"/live" in url`` 会把广场页也判成直播间，养号于是永远停在
    「跳过直播」里出不来（实测广场页 go_back 后仍然命中）。这里改成按
    「主机名 + 路径」判断：只有 ``live.douyin.com/<房间号>`` 才算直播间，
    广场页 ``live.douyin.com/`` 不算。
    """
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return ""
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""
    query = parsed.query or ""
    if host.startswith("live.douyin.com"):
        return ("url:" + url[:120]) if path.strip("/") else ""
    if "/live" in path or "room_id=" in query:
        return "url:" + url[:120]
    return ""


def _selector_group(prefix: str, count: int) -> tuple:
    # 选择器表的键名是 nu.like_1 / nu.search_result_1（下划线），
    # 旧代码拼成 nu.like.1，sel() 查不到，养号的分组选择器全部落到
    # [data-dyops-unavailable]，点赞/评论/主页兜底全失效。
    return tuple(sel("{}_{}".format(prefix, index)) for index in range(1, count + 1))


def search_page_url(keyword: str) -> str:
    return "{}/search/{}?type=general".format(DOUYIN_ORIGIN, quote(keyword, safe=""))


def search_api_url(keyword: str, count: int = 15) -> str:
    return (
        "{origin}/aweme/v1/web/general/search/single/"
        "?keyword={kw}&search_channel=aweme_general&count={count}&offset=0"
        "&search_source=normal_search&query_correct_type=1&is_filter_search=0"
        "&from_group_id=&device_platform=webapp&aid=6383"
    ).format(origin=DOUYIN_ORIGIN, kw=quote(keyword, safe=""), count=int(count))


def video_page_url(aweme_id: str) -> str:
    return "{}/recommend?modal_id={}".format(DOUYIN_ORIGIN, quote(str(aweme_id), safe=""))


class NurtureBrowserTransport(MessageVerificationMixin):
    def __init__(
        self,
        browser_service,
        headless: bool = True,
        timeout_ms: int = 20000,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.service = browser_service
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.rng = rng or random.Random()
        self._playwright = None
        self._browser: Optional[Browser] = None
        self._contexts: Dict[str, tuple] = {}
        self.saved_states: Dict[str, dict] = {}
        self._verified: set = set()
        # 人工验证后接管的可见浏览器（account_id → {browser, context, page}）
        self._adopted: Dict[str, Dict[str, object]] = {}
        # 网格页当前点到第几张卡片（换视频用）
        self._grid_index: Dict[str, int] = {}
        # 换条判定上一次读到的身份（连续两次一致才算真换了）
        self._poll_identity: Dict[str, Dict[str, str]] = {}
        # 关键词养号本轮已经打开过的作品：再次搜索时优先挑没看过的，
        # 否则每个关键词每次都开同一个「第一个结果」，刷完就只剩重复。
        self._recent_aweme: Dict[str, List[str]] = {}

    # ---------------------------------------------------------------- 生命周期

    def __enter__(self):
        edge = self.service.require_edge()
        self._playwright = sync_playwright().start()
        try:
            options = self.service.launch_options(edge, self.headless)
            self._browser = self._playwright.chromium.launch(**options)
        except Exception:
            self._playwright.stop()
            raise
        return self

    def __exit__(self, *_args):
        try:
            for account_id, (context, _page) in list(self._contexts.items()):
                try:
                    self.saved_states[account_id] = context.storage_state()
                except Exception:
                    pass
            if self._browser:
                self._browser.close()
            for adopted in list(self._adopted.values()):
                try:
                    adopted["browser"].close()
                except Exception:
                    pass
            self._adopted.clear()
        finally:
            self._contexts.clear()
            if self._playwright:
                self._playwright.stop()

    def close_account(self, account_id: str) -> None:
        # 先取接管浏览器：即使 _contexts 里已经没有这个账号（会话被重建/清过），
        # 也不能漏关那个独立可见窗口，否则桌面会留一个没人认领的空白 Chromium。
        adopted = self._adopted.pop(account_id, None)
        session = self._contexts.pop(account_id, None)
        if session:
            context, _page = session
            try:
                self.saved_states[account_id] = context.storage_state()
            except Exception:
                pass
            try:
                context.close()
            except Exception:
                pass
        # 人工验证接管的是一个**独立的可见浏览器进程**：只关 context 会留下一个
        # 空白窗口挡在桌面上，用户既不知道它是什么、也关不掉（"窗口搬不回来"）。
        if adopted:
            try:
                adopted["browser"].close()
            except Exception:
                pass

    def _page(self, account, storage) -> Page:
        session = self._contexts.get(account.id)
        if session and not session[1].is_closed():
            return session[1]
        if session is not None:
            # page 已关闭：先关掉旧 context，避免 Playwright 上下文泄漏
            try:
                session[0].close()
            except Exception:
                pass
            self._contexts.pop(account.id, None)
        context = self.service._new_context(
            self._browser, self.saved_states.get(account.id, storage), account_id=account.id
        )
        context.set_default_timeout(min(self.timeout_ms, 8000))
        hide_trust_login(context)
        page = context.new_page()
        self._contexts[account.id] = (context, page)
        self._verified.discard(account.id)
        return page

    def ensure_session(self, account, storage, stop, pause, progress) -> Dict[str, object]:
        page = self._page(account, storage)
        context = self._contexts[account.id][0]
        if not has_authenticated_session(context.cookies([DOUYIN_ORIGIN])):
            self.close_account(account.id)
            return {"ok": False, "error": "未检测到有效登录态，请重新登录", "need_login": True}
        if account.id in self._verified:
            return {"ok": True}
        try:
            page.goto(DOUYIN_ORIGIN + "/user/self", wait_until="commit", timeout=self.timeout_ms)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        # 登录失效时 /user/self 会被整页重定向到登录页（SPA 异步渲染），
        # 轮询检测最多 4 秒，确认失效立即返回，避免误判「暂无会话 / 没有作品」。
        if self._wait_login_check(page):
            return {"ok": False, "error": "登录已失效，请重新登录", "need_login": True}
        if pause:
            pause.checkpoint(stop)
        if self._is_blocked(page):
            if not self._resolve_challenge(page, "养号", stop, pause, progress, account_id=account.id):
                return {
                    "ok": False,
                    "error": "页面要求验证（自动验证未通过），请在账号管理里人工处理后重试",
                    "need_human": True,
                }
        if self._login_visible(page):
            return {"ok": False, "error": "登录已失效，请重新登录", "need_login": True}
        self._verified.add(account.id)
        return {"ok": True}

    # 抖音常见的引导/提示弹窗按钮文案：不点掉会一直挡着播放器
    DISMISS_TEXTS = (
        "我知道了", "知道了", "我已知晓", "好的", "确定", "继续观看",
        "进入网页版", "稍后再说", "下次再说", "关闭",
    )

    def _dismiss_dialogs(self, page: Page) -> int:
        """点掉「我知道了」这类遮挡弹窗；返回点掉的个数。"""
        clicked = 0
        for text in self.DISMISS_TEXTS:
            try:
                buttons = page.get_by_role("button", name=text, exact=False)
                count = min(buttons.count(), 2)
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
            for index in range(count):
                node = buttons.nth(index)
                try:
                    if node.is_visible():
                        node.click(timeout=2000)
                        clicked += 1
                        page.wait_for_timeout(400)
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
        # 兜底：按文字找可点的 span/div（有些弹窗不是 button）
        if not clicked:
            for text in ("我知道了", "知道了"):
                try:
                    locator = page.get_by_text(text, exact=True)
                    count = min(locator.count(), 2)
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
                for index in range(count):
                    node = locator.nth(index)
                    try:
                        if node.is_visible():
                            node.click(timeout=2000)
                            clicked += 1
                            page.wait_for_timeout(300)
                    except (PlaywrightError, PlaywrightTimeoutError):
                        continue
        return clicked

    SLIDER_MARKERS = (
        "[class*='slide']", "[class*='slider']", "[class*='drag']",
        "#captcha_verify_image", "[class*='captcha_verify_image']",
        "[class*='captcha-verify-image']", ".secsdk-captcha-drag-wrapper",
    )

    def _looks_like_slider(self, page: Page) -> bool:
        """只有出现滑块/缺口相关元素才值得跑本地求解；点选图跑了也是白跑。"""
        for selector in self.SLIDER_MARKERS:
            try:
                if page.locator(selector).count():
                    return True
            except Exception:
                continue
        return False

    def _resolve_challenge(self, page: Page, label: str, stop, pause, progress=None, account_id: str = "") -> bool:
        """验证处置顺序：本地滑块求解 → 人工接管可见窗口 → 都不行才算失败。"""
        # 页面内容正常（视频在播）就说明没被拦，直接继续，别弹窗口
        if account_id and self.has_playable_video(account_id):
            return True
        if not self._is_blocked(page):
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
            if not self._is_blocked(page):
                return True
        if not account_id:
            return False
        # 滑块解不掉（例如点选图），转人工：开可见窗口，用户过完再交回后台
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
            self._is_blocked,
            stop,
            report,
            label=label,
            playwright=self._playwright,
            adopt=True,
        )
        if not state:
            return False
        adopted = state.get("__adopted__") or {}
        if adopted.get("browser") and adopted.get("context") and adopted.get("page"):
            # 接管可见窗口：验证与本会话指纹绑定，换上下文会被再次拦截
            self._adopt_session(account_id, adopted)
            self.saved_states[account_id] = {k: v for k, v in state.items() if k != "__adopted__"}
            blocked = self._is_blocked(adopted["page"])
            if not blocked and account_id:
                # 验证过了：试着把会话搬回无头（能搬就关掉可见窗口，搬不动就继续用它）
                self._try_return_headless(account_id, adopted, stop, pause, report)
            return not blocked
        return False

    def _adopt_session(self, account_id: str, adopted: Dict[str, object]) -> None:
        """把人工验证过的可见浏览器接管为该账号的会话。"""
        old = self._contexts.pop(account_id, None)
        if old and old[0] is not adopted.get("context"):
            try:
                old[0].close()
            except Exception:
                pass
        # 同一账号第二次转人工会再起一个可见浏览器：先把上一个关掉，不然桌面上
        # 会多留一个「没人认领」的 Chromium 窗口（关也关不掉、任务结束后也没人管）。
        previous = self._adopted.get(account_id)
        if previous and previous.get("browser") is not adopted.get("browser"):
            try:
                previous["browser"].close()
            except Exception:
                pass
        self._adopted[account_id] = adopted
        self._contexts[account_id] = (adopted["context"], adopted["page"])
        self._verified.add(account_id)

    def challenge_present(self, account_id: str) -> bool:
        """供调度循环查询：当前页面是否被验证码/中间页拦着。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        return self._is_blocked(session[1])

    def resolve_challenge_now(self, account_id: str, stop, pause, progress=None) -> bool:
        """调度循环里发现验证时调用：自动求解 → 人工接管（接管后窗口保持打开）。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        return self._resolve_challenge(page, "养号", stop, pause, progress, account_id=account_id)

    # 只有「肉眼可见的验证 UI」才算被拦：抖音后台会预载验证 SDK，
    # 用 class 名判断会把正常页面误判成验证页（于是白弹一次可见窗口）。
    STRONG_CHALLENGE_SELECTORS = (
        "#captcha_container", "#vc_captcha_box", "#captcha_verify_image",
        ".secsdk-captcha-wrapper", "[data-e2e='captcha']",
        "[class*='captcha_verify_container']",
    )
    STRONG_TITLE_MARKERS = ("验证码", "安全验证", "中间页")

    def _visible_challenge(self, page) -> bool:
        try:
            return bool(
                page.evaluate(
                    """(selectors) => {
                    for (const sel of selectors) {
                      for (const el of document.querySelectorAll(sel)) {
                        const r = el.getBoundingClientRect();
                        if (r.width < 100 || r.height < 60) continue;
                        const st = getComputedStyle(el);
                        if (st.visibility === 'hidden' || st.display === 'none') continue;
                        if (Number(st.opacity) < 0.1) continue;
                        return true;
                      }
                    }
                    return false; }""",
                    list(self.STRONG_CHALLENGE_SELECTORS),
                )
            )
        except Exception:
            return False

    def _is_blocked(self, page) -> bool:
        """是否真的被验证页拦住。

        实测踩坑：只看 class 名/标题会把正常页面误判，导致白弹一次可见窗口
        （用户看到「打开窗口但没验证的地方，然后直接开始养号」）。所以这里：
        1) 画面上有正在播放的视频 → 一定没被拦；
        2) 只有可见的验证 UI，或标题明确是验证页，才算被拦。
        """
        try:
            title = page.title() or ""
        except Exception:
            title = ""
        if self._visible_challenge(page):
            return True
        if any(marker in title for marker in self.STRONG_TITLE_MARKERS):
            return True
        if getattr(page, "url", "").find("verify") >= 0 and "captcha" in (page.url or ""):
            return True
        return False

    def _try_return_headless(self, account_id: str, adopted: Dict[str, object], stop, pause, progress) -> bool:
        """验证通过后尝试切回无头：能正常加载内容就关掉可见窗口，否则继续用可见窗口。

        关键点：**不能动已接管的可见 context**。之前用 `_rebuild_context` 会把它关掉，
        导致后面所有页面操作报 `Target page, context or browser has been closed`。
        """
        context = adopted.get("context")
        page = adopted.get("page")
        if context is None or page is None:
            return False
        try:
            state = context.storage_state()
        except Exception:
            return False

        probe_context = None
        try:
            probe_context = self.service._new_context(
                self._browser, state, account_id=account_id
            )
            probe_context.set_default_timeout(min(self.timeout_ms, 8000))
            hide_trust_login(probe_context)
            probe_page = probe_context.new_page()
            probe_page.goto(RECOMMEND_URL, wait_until="commit", timeout=20000)
            probe_page.wait_for_timeout(3000)
            playable = probe_page.evaluate(
                """() => {
                for (const v of document.querySelectorAll('video')) {
                  const r = v.getBoundingClientRect();
                  if (r.width < 200 || r.height < 150) continue;
                  if (v.paused && (v.currentTime || 0) === 0) continue;
                  return true;
                }
                return false; }"""
            )
            if playable:
                # 无头可用：登记新会话，然后关掉可见窗口
                self._contexts[account_id] = (probe_context, probe_page)
                self._verified.add(account_id)
                self.saved_states[account_id] = state
                self._adopted.pop(account_id, None)
                try:
                    context.close()
                except Exception:
                    pass
                try:
                    adopted.get("browser").close()
                except Exception:
                    pass
                progress("验证完成，已切回无头浏览器继续（可见窗口已关闭）")
                return True
        except Exception:
            pass

        # 切不回去：丢掉探测上下文，保持可见窗口继续跑
        if probe_context is not None:
            try:
                probe_context.close()
            except Exception:
                pass
        self._contexts[account_id] = (context, page)
        self._adopted[account_id] = adopted
        self._verified.add(account_id)
        progress("验证完成，继续使用可见窗口（抖音把通过状态绑在这个窗口上，切无头会被再次拦截）")
        return False

    def _rebuild_context(self, account_id: str, state: Dict[str, object]) -> Page:
        old = self._contexts.pop(account_id, None)
        if old:
            try:
                old[0].close()
            except Exception:
                pass
        self.saved_states[account_id] = state
        self._verified.discard(account_id)
        return self._page(self._account_placeholder(account_id), state)

    class _AccountRef:
        def __init__(self, account_id: str) -> None:
            self.id = account_id

    def _account_placeholder(self, account_id: str):
        return self._AccountRef(account_id)

    def _page_of(self, account_id: str) -> Optional[Page]:
        session = self._contexts.get(account_id)
        return session[1] if session else None

    def _has_adopted(self, account_id: str) -> bool:
        return account_id in self._adopted

    def _wait_feed_ready(self, page: Page, stop, pause, timeout: float = 20.0) -> bool:
        """等推荐流真正渲染（视频元素出现且页面有正文），否则后面读不到作品。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(100))
            if self._is_blocked(page):
                return False
            try:
                # 只认「真的有一个在播的视频」：以前用 data-e2e 数量判断，
                # 精选/推荐网格页只有导航和搜索框也会被判成「就绪」，于是后面全是空转。
                # 2026-11-02 补：光有在播视频还不够。精选门户的版式里，
                # 大播放器确实在播，但点赞/评论/描述/换条这些控件全都没有
                # （整页 data-e2e 只有 10 个），判成就绪会让后面点赞、看评论、
                # 切下一条全部空转。所以还要求播放器互动栏存在；没有就让调用方
                # 走「网格形态 → 点卡片进弹层播放器」那条路。
                ready = bool(
                    page.evaluate(
                        """() => {
                        let playing = false;
                        for (const v of document.querySelectorAll('video')) {
                          const r = v.getBoundingClientRect();
                          if (r.width < 200 || r.height < 150) continue;
                          if (v.paused && (v.currentTime || 0) === 0) continue;
                          playing = true;
                          break;
                        }
                        if (!playing) return false;
                        return !!document.querySelector(
                          "[data-e2e='video-player-digg'],"
                          + "[data-e2e='video-desc'],"
                          + "[data-e2e*='switch-next']"
                        ); }"""
                    )
                )
            except (PlaywrightError, PlaywrightTimeoutError):
                ready = False
            if ready:
                return True
            if self._dismiss_dialogs(page):
                continue
            page.wait_for_timeout(400)
        return False

    # ------------------------------------------------------------ 打开推荐流

    def open_recommend(self, account_id: str, stop, pause, progress) -> Dict[str, object]:
        """回首页 → 等推荐流渲染 → 需要时点左侧「推荐」；点不到就带参数直接打开。"""
        page = self._contexts[account_id][1]
        attach_frame("nurture", page)
        try:
            page.goto(HOME_URL, wait_until="commit", timeout=self.timeout_ms)
            if pause:
                pause.checkpoint(stop)
            ready = self._wait_feed_ready(page, stop, pause, timeout=8.0)
            if not ready:
                # 正路：点左侧导航「推荐」→ 沉浸式 feed（播放器自带作者/关注/点赞/评论栏）
                if self._click_nav_recommend(page, stop, pause):
                    ready = self._wait_feed_ready(page, stop, pause, timeout=15.0)
            if not ready and not self._is_blocked(page):
                page.goto(RECOMMEND_FALLBACK_URL, wait_until="commit", timeout=self.timeout_ms)
                ready = self._wait_feed_ready(page, stop, pause, timeout=12.0)
            if self._is_blocked(page):
                if self._resolve_challenge(page, "养号", stop, pause, progress, account_id=account_id):
                    page = self._page_of(account_id) or page
                    ready = self._wait_feed_ready(page, stop, pause, timeout=15.0)
                else:
                    return {
                        "ok": False,
                        "error": "推荐页要求验证（自动验证未通过），请在账号管理里人工处理后重试",
                        "need_human": True,
                    }
            clicked = False
            # 人工验证会重建 context，旧 page 已关闭，这里必须重新取一次
            page = self._page_of(account_id) or page
            if not ready:
                clicked = self._click_recommend_nav(page, stop, pause)
                if not clicked:
                    if progress:
                        progress("　└ 未点中左侧「推荐」，直接带参数打开推荐页")
                    page.goto(RECOMMEND_URL, wait_until="commit", timeout=self.timeout_ms)
                ready = self._wait_feed_ready(page, stop, pause, timeout=18.0)
            if not ready:
                # 网格形态（精选/推荐）不会自动播放：滚动把卡片加载出来，再点第一个
                page = self._page_of(account_id) or page
                for _ in range(3):
                    try:
                        page.mouse.wheel(0, 900)
                        page.wait_for_timeout(1000)
                    except (PlaywrightError, PlaywrightTimeoutError):
                        break
                    self._dismiss_dialogs(page)
                self._grid_index[account_id] = 0
                if self._click_grid_card(page, 0):
                    ready = self._wait_playable(account_id, page, stop, pause, timeout=12.0)
            if not ready and self.has_playable_video(account_id) is False:
                # 还是拿不到作品：给操作员一个明确的「手动点开一个视频」的窗口期
                ready = self._wait_manual_video(page, account_id, stop, pause, progress)
            if not ready:
                return {
                    "ok": False,
                    "error": "没有拿到可播放的作品页（推荐流为空或被风控拦截）；"
                             "请在可见窗口里手动点开一个视频后重试，或改用关键词养号",
                }
            if self._login_visible(page):
                raise VerificationRequired("登录已失效，请重新登录")
            return {"ok": True, "clicked": clicked}
        except VerificationRequired as error:
            return {"ok": False, "error": str(error), "need_human": True}
        except MessageCancelled:
            raise
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            detail = str(error).splitlines()[0][:200]
            if "crash" in detail.lower() and self._recover_after_crash(account_id):
                return {"ok": False, "error": "浏览器页面崩溃，已重建会话，请重试本轮"}
            return {"ok": False, "error": "打开推荐页失败：{}".format(detail)}

    def _wait_manual_video(self, page: Page, account_id: str, stop, pause, progress, timeout: float = 180.0) -> bool:
        """页面拿不到可播作品时，等操作员在可见窗口里手动点开一个视频。"""
        if progress:
            progress("　└ 当前页面没有可播放的作品：请在窗口里手动点开任意一个视频，"
                     "我会自动接着刷（最多等 {:.0f} 秒）".format(timeout))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(100))
            page = self._page_of(account_id) or page
            if self.has_playable_video(account_id):
                if progress:
                    progress("　└ 检测到视频开始播放，继续养号")
                return True
            if self._dismiss_dialogs(page):
                continue
            page.wait_for_timeout(1000)
        return False

    GRID_CARD_SELECTORS = (
        "a[href*='/video/']",
        "div.search-result-card",
        "div[class*='card']:has(img)",
        "[class*='videoCard']",
        "[class*='card']:has(img)",
    )

    def _grid_cards(self, page: Page):
        """返回当前页面里"像作品卡片"的元素定位器（按面积从大到小）。"""
        best = None
        best_count = 0
        for selector in self.GRID_CARD_SELECTORS:
            try:
                locator = page.locator(selector)
                count = locator.count()
            except PlaywrightError:
                continue
            if count > best_count:
                best, best_count = locator, count
                if count >= 3:
                    break
        return best

    def _click_grid_card(self, page: Page, index: int) -> bool:
        """点击第 index 个作品卡片（真实鼠标点击），点完清弹窗。"""
        cards = self._grid_cards(page)
        if cards is None:
            return False
        try:
            count = cards.count()
        except PlaywrightError:
            return False
        if not count:
            return False
        for offset in range(min(count, 12)):
            i = (index + offset) % count
            node = cards.nth(i)
            try:
                if not node.is_visible():
                    continue
                box = node.bounding_box()
                if not box or box["width"] < 120 or box["height"] < 120:
                    continue
                # 跳过直播卡片：网格/精选页里的直播卡片点进去就是直播间，
                # 而直播间全屏、没有关闭按钮，点进去只能靠后退逃生。
                try:
                    if node.locator("text=直播中").count() or node.locator("a[href*='live']").count():
                        continue
                except PlaywrightError:
                    pass
                node.scroll_into_view_if_needed(timeout=3000)
                node.click(timeout=6000)
                page.wait_for_timeout(1500)
                self._dismiss_dialogs(page)
                return True
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
        return False

    def _wait_playable(self, account_id: str, page: Page, stop, pause, timeout: float = 12.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            page = self._page_of(account_id) or page
            attach_frame("nurture", page)
            if self.has_playable_video(account_id):
                return True
            if self._dismiss_dialogs(page):
                continue
            page.wait_for_timeout(700)
        return False

    def _recover_after_crash(self, account_id: str) -> bool:
        """页面崩了（Page crashed）就重建 context，用已保存的会话状态继续。"""
        state = self.saved_states.get(account_id)
        if not state:
            return False
        try:
            self._rebuild_context(account_id, state)
            return True
        except Exception:
            return False

    def _open_first_card(self, account_id: str) -> bool:
        """在网格页点第一个作品卡片，进到能播放的播放器/详情页。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        for selector in _selector_group("nu.search_result", 5):
            locator = page.locator(selector)
            try:
                count = min(locator.count(), 6)
            except PlaywrightError:
                continue
            for index in range(count):
                node = locator.nth(index)
                try:
                    if not node.is_visible():
                        continue
                    node.scroll_into_view_if_needed(timeout=3000)
                    node.click(timeout=6000)
                    page.wait_for_timeout(1800)
                    self._dismiss_dialogs(page)
                    if self.has_playable_video(account_id):
                        return True
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
        return False

    def _click_nav_recommend(self, page: Page, stop, pause) -> bool:
        """点左侧导航「推荐」进沉浸式 feed（实测 URL 会变 ?recommend=1，播放器带完整互动栏）。"""
        for _ in range(3):
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(80))
            try:
                point = page.evaluate(
                    """() => {
                    const box = document.querySelector("[data-e2e='douyin-navigation']");
                    if (!box) return null;
                    const el = box.querySelector("[class*='tab-recommend']")
                      || Array.from(box.querySelectorAll('a, div')).find(e => (e.innerText || '').trim() === '推荐');
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return null;
                    return {x: r.left + r.width / 2, y: r.top + r.height / 2};
                    }"""
                )
            except (PlaywrightError, PlaywrightTimeoutError):
                point = None
            if point:
                try:
                    page.mouse.click(point["x"], point["y"])
                    page.wait_for_timeout(2500)
                    self._dismiss_dialogs(page)
                    return True
                except (PlaywrightError, PlaywrightTimeoutError):
                    return False
            page.wait_for_timeout(1000)
        return False

    def _click_recommend_nav(self, page: Page, stop, pause) -> bool:
        """左侧导航里的「推荐」，约 18 次轮询（每次 400ms）——参考实现的节奏。"""
        for _ in range(18):
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(60))
            try:
                locator = page.get_by_text("推荐", exact=True)
                count = min(locator.count(), 6)
            except PlaywrightError:
                count = 0
            for index in range(count):
                node = locator.nth(index)
                try:
                    box = node.bounding_box()
                    if not node.is_visible() or not box:
                        continue
                    if box.get("x", 9999) > 300:
                        continue
                    node.click(timeout=3000)
                    page.wait_for_timeout(800)
                    return True
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
            page.wait_for_timeout(400)
        return False

    # -------------------------------------------------- 关键词搜索并打开第一个

    def search_and_open_first(self, account_id: str, keyword: str, stop, pause, progress) -> Dict[str, object]:
        """预热搜索页 → 页面内 XHR 取第一个作品 → 打开 /recommend?modal_id=<id>。"""
        page = self._contexts[account_id][1]
        keyword = (keyword or "").strip()
        if not keyword:
            return {"ok": False, "error": "关键词为空"}
        try:
            if progress:
                progress("　└ 搜索关键词：{}".format(keyword))
            page = self._goto_search_page(page, keyword)
            if self._is_blocked(page):
                # 搜索页被风控（常见是「验证码中间页」）：先自动求解，再转人工接管
                if not self._resolve_challenge(page, "养号", stop, pause, progress, account_id=account_id):
                    return {
                        "ok": False,
                        "error": "搜索页被风控拦截（验证未通过），请在可见窗口里处理后再试",
                        "need_human": True,
                    }
                page = self._page_of(account_id) or page
                try:
                    page.goto(search_page_url(keyword), wait_until="commit", timeout=self.timeout_ms)
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
            if not self._wait_search_page(page, keyword, stop, pause):
                page = self._page_of(account_id) or page
                try:
                    page.goto(search_page_url(keyword), wait_until="commit", timeout=self.timeout_ms)
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
                if self._is_blocked(page):
                    return {"ok": False, "error": "搜索页仍被风控拦截（验证没过）", "need_human": True}
                if not self._wait_search_page(page, keyword, stop, pause):
                    return {
                        "ok": False,
                        "error": "搜索页未就绪（not-on-search-page），页面里没有结果容器",
                    }
            if self._is_blocked(page):
                raise VerificationRequired("搜索页要求验证，已暂停养号")

            # 搜索页是 SPA，`_wait_search_page` 确认就绪后仍可能接着一次整页替换
            # （路由跳转销毁 execution context），此时 evaluate 会抛
            # 「Execution context was destroyed」。这里带重试：撞上 navigation 就
            # 重新等文档稳定再试，最多 3 次，避免关键词养号一上来就「搜索失败」。
            result = None
            for _attempt in range(3):
                try:
                    result = page.evaluate(_SEARCH_FIRST_SCRIPT, {
                        "apiUrl": search_api_url(keyword),
                        "exclude": list(self._recent_aweme.get(account_id) or []),
                    })
                    break
                except (PlaywrightError, PlaywrightTimeoutError):
                    page = self._page_of(account_id) or page
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=3000)
                    except (PlaywrightError, PlaywrightTimeoutError):
                        pass
                    page.wait_for_timeout(400)
            if result is None:
                result = {}
            aweme_id = ""
            is_note = False
            via = "search-api"
            if isinstance(result, dict) and result.get("awemeId"):
                aweme_id = str(result["awemeId"])
                is_note = bool(result.get("isNote"))
            if not aweme_id:
                # 兜底：点搜索结果里的第一个作品卡片（真实点击）
                clicked = self._click_first_result(page, stop, pause)
                if not clicked and not self.has_playable_video(account_id):
                    return {"ok": False, "error": "搜索接口与页面都没拿到可打开的作品"}
                if clicked:
                    aweme_id, via = clicked, "dom"
                # 点完后可能还在加载、或有「我知道了」弹窗：给它最多 10 秒变成可播放
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if stop.is_set():
                        raise MessageCancelled("养号已停止")
                    if self.has_playable_video(account_id):
                        break
                    page = self._page_of(account_id) or page
                    if self._dismiss_dialogs(page):
                        continue
                    page.wait_for_timeout(600)
            if not aweme_id:
                # 点开卡片后视频已在播放，但拿不到 aweme_id（卡片 DOM 里没有 href/id）。
                # 这种情况**保持当前播放页不动**直接返回成功：绝不能 goto 一个
                # `modal_id=` 的空 URL 把正在播的视频切走（会让本轮白跑、反复空转）。
                return {"ok": True, "aweme_id": "", "is_note": False, "via": "dom"}
            target = (
                "{}/note/{}".format(DOUYIN_ORIGIN, quote(aweme_id, safe=""))
                if is_note else video_page_url(aweme_id)
            )
            page.goto(target, wait_until="commit", timeout=self.timeout_ms)
            try:
                page.wait_for_timeout(1200)
                self._dismiss_dialogs(page)
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
            self._wait_feed_ready(page, stop, pause, timeout=15.0)
            # 落地页不一定是「标准播放器」：实测搜索到的作品可能是直播间预告、
            # 或弹层渲染比 feed 慢（打开 2 秒时 video 高度还是 0，第 4 秒才开播）。
            # 这里必须再等「画面上真的有一个在播的视频」才返回，否则主循环一进来
            # 就判「页面没有在播放的视频」，白白重开内容源。
            self._wait_playable(account_id, page, stop, pause, timeout=8.0)
            # 记下这条，同一个关键词下次再搜时优先换别的作品（只留最近 40 条）
            seen = self._recent_aweme.setdefault(account_id, [])
            if aweme_id and aweme_id not in seen:
                seen.append(aweme_id)
                del seen[:-40]
            return {"ok": True, "aweme_id": aweme_id, "is_note": is_note, "via": via}
        except VerificationRequired as error:
            return {"ok": False, "error": str(error), "need_human": True}
        except MessageCancelled:
            raise
        except (PlaywrightError, PlaywrightTimeoutError) as error:
            detail = str(error).splitlines()[0][:200]
            if "crash" in detail.lower() and self._recover_after_crash(account_id):
                return {"ok": False, "error": "浏览器页面崩溃，已重建会话，请重试本轮"}
            return {"ok": False, "error": "搜索失败：{}".format(detail)}

    def _goto_search_page(self, page: Page, keyword: str) -> Page:
        """打开搜索页：首字节慢不算失败，允许再试一次。

        实测（2026-11-02 12:11/12:12 两次真机失败）：程序刚启动、浏览器缓存为空时，
        连 `wait_until="commit"` 都可能 20 秒拿不到第一个字节，直接抛
        「搜索失败：Page.goto: Timeout 20000ms exceeded」，整轮养号白跑。
        超时有两种情况要分开处理：
          a) 地址其实已经跳到搜索页，只是首字节/文档还没落定 → 当成功，交给
             `_wait_search_page` 继续判断就绪；
          b) 完全没跳过去（风控中间页 / 网络慢）→ 再试一次，超时放宽 50%。
        """
        url = search_page_url(keyword)
        marker = quote(keyword, safe="")
        last_error: Optional[Exception] = None
        for attempt, timeout in enumerate((self.timeout_ms, int(self.timeout_ms * 1.5))):
            try:
                page.goto(url, wait_until="commit", timeout=timeout)
                return page
            except (PlaywrightError, PlaywrightTimeoutError) as error:
                last_error = error
                try:
                    if marker and marker in (page.url or ""):
                        return page
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
                # 超时的另一个常见原因是「验证码中间页」：抖音的验证页会一直挂着
                # 不 commit，goto 必然超时。这种情况下要交给调用方的风控分支去求解，
                # 不能当成「打不开」直接结束整轮。
                try:
                    if self._is_blocked(page):
                        return page
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
                if attempt:
                    break
                # 第一次超时：等文档落定再判断，别把「正在跳转」误判成打不开
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
                try:
                    if marker and marker in (page.url or ""):
                        return page
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
                page.wait_for_timeout(600)
        if last_error is not None:
            raise last_error
        return page

    def _wait_search_page(self, page: Page, keyword: str, stop, pause) -> bool:
        """等搜索页就绪：地址里带关键词且已有结果容器（最长 15 秒）。"""
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(80))
            if self._is_blocked(page):
                return False
            url = page.url or ""
            if "/search/" in url and quote(keyword, safe="") in url.replace("+", "%20"):
                try:
                    ready = page.evaluate(_SEARCH_READY_SCRIPT)
                except (PlaywrightError, PlaywrightTimeoutError):
                    ready = False
                if ready:
                    return True
            page.wait_for_timeout(200)
        return False

    def _click_first_result(self, page: Page, stop, pause) -> str:
        """点搜索结果里的第一个作品卡片（真鼠标点击，JS click 不被信任）。"""
        for selector in _selector_group("nu.search_result", 5):
            locator = page.locator(selector)
            try:
                count = min(locator.count(), 6)
            except PlaywrightError:
                continue
            for index in range(count):
                node = locator.nth(index)
                try:
                    if not node.is_visible():
                        continue
                    text = (node.inner_text() or "").strip()
                    if "相关搜索" in text:
                        continue
                    href = node.get_attribute("href") or ""
                    match = re.search(r"/video/(\d{15,22})", href)
                    node.scroll_into_view_if_needed(timeout=3000)
                    node.click(timeout=6000)
                    page.wait_for_timeout(1500)
                    self._dismiss_dialogs(page)
                    return match.group(1) if match else ""
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
        return ""

    # ---------------------------------------------------------------- 当前作品

    def current_video_id(self, account_id: str) -> str:
        session = self._contexts.get(account_id)
        if not session:
            return ""
        try:
            info = session[1].evaluate(_CURRENT_VIDEO_SCRIPT) or {}
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""
        return str(info.get("id") or "")

    def _video_identity(self, account_id: str) -> Dict[str, str]:
        """当前这条视频的身份：媒体源 / 作品描述 / 作者。

        为什么不用单一字符串签名：实测同一段文案在两次读数之间会多一个空格、
        或多出「展开」两个字（页面按钮渲染），字符串一比就「换了」；而两条
        不同视频又可能文案完全相同（同一部剧相邻两集），字符串一比又「没换」。
        拆成字段分别比，才能两头都不误判。
        """
        session = self._contexts.get(account_id)
        if not session:
            return {}
        try:
            info = session[1].evaluate(_CURRENT_VIDEO_SCRIPT) or {}
        except (PlaywrightError, PlaywrightTimeoutError):
            return {}
        src = str(info.get("src") or "")
        desc = "".join(str(info.get("desc") or "").split())
        author = "".join(str(info.get("author") or "").split())
        # 「展开 / 收起」是文案下方的按钮文字，会随渲染出现或消失，不是文案本身
        for tail in ("展开", "收起"):
            if desc.endswith(tail):
                desc = desc[: -len(tail)]
        return {
            "id": str(info.get("id") or ""),
            "src": src.rsplit("/", 1)[-1].split("?")[0][:40] if src else "",
            "desc": desc[:60],
            "author": author[:20],
        }

    def _video_verdict(self, left: Dict[str, str], right: Dict[str, str]) -> str:
        """比两条身份：``same`` / ``diff`` / ``unknown``（判不出来）。

        必须是三态：页面偶发读不到文案时是 unknown，既不能当 same（会漏判换条），
        也不能当 diff（会把还没换的那一刻当成换了，条数虚高）。
        """
        if not left or not right:
            return "unknown"
        if left.get("id") and right.get("id"):
            return "same" if left["id"] == right["id"] else "diff"
        if left.get("src") and right.get("src"):
            # 媒体源是每次加载唯一的 blob uuid：相等就是同一条
            return "same" if left["src"] == right["src"] else "diff"
        if left.get("desc") and right.get("desc"):
            if left["desc"] != right["desc"]:
                return "diff"
            if left.get("author") and right.get("author"):
                return "same" if left["author"] == right["author"] else "diff"
            return "same"
        return "unknown"

    def _video_signature(self, account_id: str) -> str:
        """当前作品的稳定标识（给日志看）：aweme id → 视频源 → 作品描述+作者。

        推荐流里 URL 不带 modal_id、video 的 src 在无头环境常是空/blob，
        所以再用「作品描述 + 作者名」兜底；否则签名恒为空，next_video 会一直
        判「没换条」，养号卡在第一条并报「切不到下一条」。
        """
        identity = self._video_identity(account_id)
        if identity.get("id"):
            return "id:" + identity["id"]
        if identity.get("src"):
            return "src:" + identity["src"]
        if identity.get("desc"):
            return "desc:{}|{}".format(identity["desc"], identity.get("author") or "")[:80]
        return ""

    def current_video_desc(self, account_id: str) -> str:
        session = self._contexts.get(account_id)
        if not session:
            return ""
        try:
            text = str(session[1].evaluate(_VIDEO_DESC_SCRIPT) or "")
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""
        # 描述节点的 textContent 会带上「展开 / 收起」按钮文字（真机实测
        # 「…#情侣日常展开」），留在末尾会污染话题匹配。
        for tail in ("展开", "收起", "…展开", "...展开"):
            if text.endswith(tail):
                text = text[: -len(tail)].rstrip()
        return text[:120]

    def current_video_stats(self, account_id: str) -> Dict[str, object]:
        """当前这条视频的点赞数 / 评论数 / 作者昵称。

        取不到的数字返回 -1，调用方据此放行（宁可不过滤，也不误杀）。数字文本
        可能是「1.2万」这类中文单位，交给 _parse_count 统一解析。
        """
        session = self._contexts.get(account_id)
        if not session:
            return {"like": -1, "comment": -1, "author": ""}
        try:
            info = session[1].evaluate(_VIDEO_STATS_SCRIPT) or {}
        except (PlaywrightError, PlaywrightTimeoutError):
            return {"like": -1, "comment": -1, "author": ""}
        return {
            "like": _parse_count(info.get("digg")),
            "comment": _parse_count(info.get("comment")),
            "author": "".join(str(info.get("author") or "").split())[:30],
        }

    def live_current(self, account_id: str) -> bool:
        """只在「URL 是直播页」或「画面上有直播组件」时才算直播。

        早期版本扫整页文本里的「直播中」，侧栏导航一直有「直播」字样，
        结果整轮养号都在「跳过直播」，一条视频都没看 —— 这里必须收紧。
        判定依据由 :meth:`live_reason` 给出，便于日志里追是 URL 还是标记命中。
        """
        return bool(self.live_reason(account_id))

    def live_reason(self, account_id: str) -> str:
        """返回判定成直播的依据（``url:...`` / ``marker:...``），不是直播返回空串。

        养号卡在直播页时，日志里只有一句「跳过直播」，事后没法区分
        「真进了直播间」和「标记误判」，所以把命中的东西一起带出来。
        """
        session = self._contexts.get(account_id)
        if not session:
            return ""
        page = session[1]
        try:
            url = page.url or ""
            url_reason = live_url_reason(url)
            if url_reason:
                return url_reason
            marker = page.evaluate(
                """() => {
                const markers = ["[data-e2e*='living']", "[data-e2e*='live-badge']",
                                 "[class*='livingBadge']", "[class*='liveBadge']"];
                for (const sel of markers) {
                  for (const el of document.querySelectorAll(sel)) {
                    const r = el.getBoundingClientRect();
                    if (r.width > 30 && r.height > 14) return sel;
                  }
                }
                return ""; }"""
            )
            return ("marker:" + str(marker)) if marker else ""
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""

    def has_playable_video(self, account_id: str) -> bool:
        """画面上是否真的有一个在播的视频（宽高够大且已开始播放）。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        try:
            return bool(
                session[1].evaluate(
                    """() => {
                    for (const v of document.querySelectorAll('video')) {
                      const r = v.getBoundingClientRect();
                      if (r.width < 200 || r.height < 150) continue;
                      if (v.paused && (v.currentTime || 0) === 0) continue;
                      return true;
                    }
                    return false; }"""
                )
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            return False

    def video_signature(self, account_id: str) -> str:
        """公开的作品标识：aweme id 优先，否则用视频源地址尾部。"""
        return self._video_signature(account_id)

    # ------------------------------------------------------------------ 动作

    def watch(self, account_id: str, seconds: float, stop, pause, progress=None) -> None:
        session = self._contexts.get(account_id)
        if not session:
            return
        page = session[1]
        try:
            self._dismiss_dialogs(page)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        remaining = max(0.0, float(seconds))
        tick = 0.0
        while remaining > 0:
            if stop.is_set():
                raise MessageCancelled("养号已停止")
            chunk = min(0.25, remaining)
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
            page.wait_for_timeout(int(chunk * 1000))
            remaining -= chunk
            tick += chunk
            # 观看过程中抖音仍可能弹「我知道了」，每 2 秒清一次
            if tick >= 2.0:
                tick = 0.0
                try:
                    self._dismiss_dialogs(page)
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass

    # ------------------------------------------------- 动作（带效果校验）

    # 点赞/收藏按钮的候选选择器（网页版各形态都用 data-e2e 标出来）
    def _state_of(self, page: Page, selectors) -> str:
        """把按钮的「已激活」状态压成一个字符串，用于前后对比。"""
        parts = []
        for selector in selectors:
            locator = page.locator(selector)
            try:
                count = min(locator.count(), 3)
            except PlaywrightError:
                continue
            for index in range(count):
                node = locator.nth(index)
                try:
                    if not node.is_visible():
                        continue
                    cls = ""
                    try:
                        cls = node.get_attribute("class") or ""
                    except (PlaywrightError, PlaywrightTimeoutError):
                        cls = ""
                    pressed = ""
                    try:
                        pressed = node.get_attribute("aria-pressed") or ""
                    except (PlaywrightError, PlaywrightTimeoutError):
                        pressed = ""
                    # 抖音用 data-e2e-state 标点赞/收藏状态（no-digged / is-digged），最可靠
                    try:
                        pressed += "|" + (node.get_attribute("data-e2e-state") or "")
                    except (PlaywrightError, PlaywrightTimeoutError):
                        pass
                    text = ""
                    try:
                        text = (node.inner_text() or "").strip()[:12]
                    except (PlaywrightError, PlaywrightTimeoutError):
                        text = ""
                    parts.append("{}|{}|{}|{}".format(selector, cls[:60], pressed, text))
                except PlaywrightError:
                    continue
        return "||".join(parts)

    def _find_action_point(self, page: Page, e2e_keywords) -> Optional[Dict[str, object]]:
        """在**视口内**找互动按钮（点赞/收藏），返回中心坐标与状态。

        沉浸式 feed 里同一按钮会渲染多份（当前视频 + 下一条），离屏那份
        点下去会把页面滚走，所以必须限定在视口内、并取面积最大的那个。
        """
        try:
            return page.evaluate(
                """(keywords) => {
                const vh = window.innerHeight, vw = window.innerWidth;
                let best = null, bestArea = 0;
                for (const el of document.querySelectorAll('[data-e2e]')) {
                  const name = (el.getAttribute('data-e2e') || '').toLowerCase();
                  if (!keywords.some(k => name.includes(k))) continue;
                  const r = el.getBoundingClientRect();
                  if (r.width < 12 || r.height < 12) continue;
                  if (r.top < 60 || r.bottom > vh - 40) continue;      // 视口内、避开顶栏底栏
                  if (r.left < 0 || r.right > vw) continue;
                  const st = getComputedStyle(el);
                  if (st.visibility === 'hidden' || st.display === 'none') continue;
                  const area = r.width * r.height;
                  if (area <= bestArea) continue;
                  bestArea = area;
                  best = {x: r.left + r.width / 2, y: r.top + r.height / 2,
                          state: el.getAttribute('data-e2e-state') || '',
                          cls: String(el.className || '')};
                }
                return best; }""",
                list(e2e_keywords),
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            return None

    def _toggle_with_verify(self, account_id: str, key: str, selectors, stop=None, pause=None) -> bool:
        """点赞/收藏：优先鼠标点视口内的按钮，状态（data-e2e-state）真的变了才算成功。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        keywords = ["digg"] if key == KEY_LIKE else ["collect"]
        for attempt in range(3):
            point = self._find_action_point(page, keywords)
            if not point:
                # 视口内找不到（比如网格页/弹层还没渲染完）：退回快捷键，
                # 但必须和主路径一样比较「按下去之前 / 之后」的状态 —— 原来只看
                # _state_of() 是否非空，只要页面上存在任意一个可见的点赞按钮就
                # return True，于是根本没点上也会被记成一次点赞（历史数据里 54 个赞
                # 有多少是这么来的已经说不清）。
                if attempt == 0:
                    state_before = self._state_of(page, selectors)
                    try:
                        page.keyboard.press(key)
                        page.wait_for_timeout(1200)
                    except PlaywrightError:
                        return False
                    state_after = self._state_of(page, selectors)
                    if state_after and state_after != state_before:
                        return True
                return False
            if point.get("state") and "no-" not in str(point["state"]):
                return True          # 已经点过了
            try:
                page.mouse.click(point["x"], point["y"])
                page.wait_for_timeout(1200)
                if pause:
                    pause.checkpoint(stop or _NO_STOP, lambda: page.wait_for_timeout(50))
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
            after = self._find_action_point(page, keywords)
            if after and str(after.get("state") or "") != str(point.get("state") or ""):
                return True
            if after and "no-" not in str(after.get("state") or ""):
                return True
        return False

    def _click_first(self, page: Page, selectors) -> bool:
        for selector in selectors:
            locator = page.locator(selector)
            try:
                count = min(locator.count(), 3)
            except PlaywrightError:
                continue
            for index in range(count):
                node = locator.nth(index)
                try:
                    if node.is_visible():
                        node.click(timeout=4000)
                        return True
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
        return False

    def like(self, account_id: str) -> bool:
        return self._toggle_with_verify(account_id, KEY_LIKE, _selector_group("nu.like", 6))

    def collect(self, account_id: str) -> bool:
        return self._toggle_with_verify(account_id, KEY_COLLECT, _selector_group("nu.collect", 6))

    def open_comments(self, account_id: str, scrolls: int, stop=None, pause=None) -> int:
        """打开评论区并滚动；只有真的看到评论容器才算打开。"""
        session = self._contexts.get(account_id)
        if not session:
            return 0
        page = session[1]
        opened = False
        try:
            page.keyboard.press(KEY_COMMENT)
            page.wait_for_timeout(1500)
        except PlaywrightError:
            pass
        if not self._comment_panel_visible(page):
            if not self._click_first(page, _selector_group("nu.comment", 4)):
                return 0
            try:
                page.wait_for_timeout(1500)
            except PlaywrightError:
                return 0
        opened = self._comment_panel_visible(page)
        if not opened:
            return 0
        done = 0
        for _ in range(max(0, int(scrolls))):
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
            try:
                page.mouse.wheel(0, self.rng.randint(300, 900))
                done += 1
                page.wait_for_timeout(self.rng.randint(500, 1200))
            except PlaywrightError:
                break
        try:
            page.keyboard.press(KEY_COMMENT)
        except PlaywrightError:
            pass
        return done

    COMMENT_TEXT_MARKERS = ("留下你的精彩评论", "全部评论", "展开更多回复", "条回复", "暂时没有更多评论")

    def _comment_panel_visible(self, page: Page) -> bool:
        """评论区是否真的打开了。

        实测：播放器是弹窗（`[data-e2e='modal-video-container']`），按 `x` 会打开评论区，
        但评论面板用的是哈希 class（不含 comment 字样），所以只能靠「内容特征」判断。
        """
        for selector in _selector_group("nu.comment_panel", 5):
            locator = page.locator(selector)
            try:
                count = min(locator.count(), 2)
            except PlaywrightError:
                continue
            for index in range(count):
                node = locator.nth(index)
                try:
                    if node.is_visible() and node.inner_text(timeout=800).strip():
                        return True
                except (PlaywrightError, PlaywrightTimeoutError):
                    continue
        try:
            return bool(
                page.evaluate(
                    """(markers) => {
                    const text = (document.body && document.body.innerText) || '';
                    for (const m of markers) {
                      if (text.indexOf(m) >= 0) return true;
                    }
                    // 兜底：屏幕上出现多条「…回复」行，说明评论列表已经在显示
                    let replies = 0;
                    for (const el of document.querySelectorAll('span, div')) {
                      if (el.children.length) continue;
                      const t = (el.textContent || '').trim();
                      if (t !== '回复') continue;
                      const r = el.getBoundingClientRect();
                      if (r.width > 4 && r.height > 4) replies++;
                      if (replies >= 3) return true;
                    }
                    return false; }""",
                    list(self.COMMENT_TEXT_MARKERS),
                )
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            return False

    def _open_author_profile(self, page: Page, account_id: str) -> bool:
        """打开当前作品作者的主页。

        实测：作者昵称/头像被播放器遮罩盖住，Playwright 点击会超时；
        但页面上有 `<a href="/user/MS4wLjABAAAA...">` 锚点，直接取 href 跳转最稳。
        """
        if "/user/" in (page.url or ""):
            return True
        try:
            href = page.evaluate(
                """() => {
                const nav = document.querySelector("[data-e2e='douyin-navigation']");
                const h = window.innerHeight, w = window.innerWidth;
                const anchors = [];
                for (const a of document.querySelectorAll("a[href*='/user/']")) {
                  if (nav && nav.contains(a)) continue;
                  const href = a.getAttribute('href') || '';
                  if (href.indexOf('/user/MS4wLjABAAAA') < 0) continue;
                  const r = a.getBoundingClientRect();
                  if (r.width < 12 || r.height < 12) continue;
                  const inView = r.top >= -20 && r.top <= h - 10 && r.left >= 0 && r.left <= w;
                  anchors.push({href, top: Math.round(r.top), area: Math.round(r.width * r.height), inView});
                }
                anchors.sort((a, b) => (b.inView - a.inView) || (a.top - b.top) || (b.area - a.area));
                return anchors.length ? anchors[0].href : ''; }"""
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            href = ""
        if href:
            target = href if href.startswith("http") else "https:" + href
            try:
                page.goto(target, wait_until="commit", timeout=self.timeout_ms)
                page.wait_for_timeout(2000)
                if "/user/" in (page.url or ""):
                    return True
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
        try:
            point = page.evaluate(
                """() => {
                const h = window.innerHeight;
                const nav = document.querySelector("[data-e2e='douyin-navigation']");
                const scope = document.querySelector("[data-e2e='modal-video-container']") || document.body;
                for (const el of scope.querySelectorAll("[data-e2e='feed-video-nickname'], .account-name")) {
                  if (nav && nav.contains(el)) continue;
                  const r = el.getBoundingClientRect();
                  if (r.width < 20 || r.height < 12) continue;
                  if (r.top < 0 || r.top > h - 10) continue;
                  return {x: r.left + r.width / 2, y: r.top + r.height / 2};
                }
                return null; }"""
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            point = None
        if point:
            try:
                page.mouse.click(point["x"], point["y"])
                page.wait_for_timeout(2200)
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
        return "/user/" in (page.url or "")

    def _detail_page(self, page: Page) -> str:
        """把当前弹窗播放器换成作品详情页 /video/<id>（弹窗里没有作者入口时用）。

        返回详情页 URL；取不到 modal_id 就返回空串。
        """
        match = re.search(r"modal_id=(\d{6,})", page.url or "")
        if not match:
            return ""
        target = "https://www.douyin.com/video/" + match.group(1)
        try:
            page.goto(target, wait_until="commit", timeout=self.timeout_ms)
            page.wait_for_timeout(1800)
            self._dismiss_dialogs(page)
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""
        return page.url or ""

    def visit_profile(self, account_id: str, scrolls: int, stay_seconds: float, stop=None, pause=None) -> bool:
        """进作者主页：在播放器里点当前可见的作者昵称，校验真的到了 /user/ 页面，再返回。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        before_url = page.url or ""
        self._open_author_profile(page, account_id)
        if "/user/" not in (page.url or ""):
            # 弹窗里没有作者入口：换到作品详情页，那里一定有作者链接
            if self._detail_page(page):
                try:
                    page.locator("a[href*='/user/']").first.click(timeout=5000)
                    page.wait_for_timeout(2200)
                except (PlaywrightError, PlaywrightTimeoutError):
                    pass
        if "/user/" not in (page.url or ""):
            if not self._click_first(page, _selector_group("nu.profile_link", 4)):
                return False
            try:
                page.wait_for_timeout(1800)
            except PlaywrightError:
                return False
        if "/user/" not in (page.url or ""):
            return False
        for _ in range(max(0, int(scrolls))):
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            if pause:
                pause.checkpoint(stop, lambda: page.wait_for_timeout(50))
            try:
                page.mouse.wheel(0, 420)
                page.wait_for_timeout(500)
            except PlaywrightError:
                break
        self.watch(account_id, stay_seconds, stop or _NO_STOP, pause)
        try:
            if "/user/" in (page.url or ""):
                page.go_back(wait_until="commit", timeout=8000)
                page.wait_for_timeout(800)
                self._dismiss_dialogs(page)
        except (PlaywrightError, PlaywrightTimeoutError):
            try:
                page.goto(before_url, wait_until="commit", timeout=8000)
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
        return True

    def playing_progress(self, account_id: str) -> float:
        """当前正在播的视频播放到第几秒（没有在播的返回 0）。

        用来补签名判不出换条的漏洞：相邻两条文案完全一样时签名会撞车，
        但播放进度会从 0 重来。
        """
        session = self._contexts.get(account_id)
        if not session:
            return 0.0
        try:
            return float(
                session[1].evaluate(
                    """() => {
                    let best = 0;
                    for (const v of document.querySelectorAll('video')) {
                      const r = v.getBoundingClientRect();
                      if (r.width < 200 || r.height < 150) continue;
                      if (v.paused) continue;
                      const t = v.currentTime || 0;
                      if (t > best) best = t;
                    }
                    return best; }"""
                )
                or 0
            )
        except (PlaywrightError, PlaywrightTimeoutError, TypeError, ValueError):
            return 0.0

    def _moved_now(self, account_id: str, before: Dict[str, str], before_progress: float) -> bool:
        """这一瞬间是否已经换到下一条。"""
        now = self._video_identity(account_id)
        verdict = self._video_verdict(before, now)
        previous = self._poll_identity.get(account_id)
        self._poll_identity[account_id] = now
        if verdict == "diff":
            # 单次读数不算数：切换瞬间脚本会挑到另一条预加载的 video 元素，
            # 实测同一条视频不动也能连续 12 次读到「不同身份」。必须连续两次
            # 读到同一个新身份，才算真的换了（多花 0.4 秒，换条数不虚高）。
            return bool(previous) and self._video_verdict(previous, now) == "same"
        if verdict == "unknown":
            return False  # 刚切换/页面抖动时读不出来，继续等，别急着判
        # 身份只靠文案比（拿不到媒体源）时，用播放进度兜底：真的换条会从 0 重播。
        # 反之，有媒体源可比就**不能**用进度 —— 实测过同一条播完自动重播，
        # 进度也会归零，那会把一条算成两条（条数虚高）。
        weak = not (before.get("id") or before.get("src"))
        if weak and before_progress >= 2.0 and self.playing_progress(account_id) <= 0.8:
            return True
        # 滑进了直播间（实测 before=/?recommend=1、after=/root/live/xxx，
        # 文案还停在上一条）。这不是「卡住」而是「切到直播」，交给主循环
        # 走「离开直播间」—— 判成 False 会白重开一次内容源（20~30 秒）。
        return bool(self.live_reason(account_id))

    def next_video(self, account_id: str, stop=None, pause=None) -> bool:
        """下一条：先试 ArrowDown（沉浸式播放器），不行就换网格里的下一张卡片。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        before = self._video_identity(account_id)
        before_progress = self.playing_progress(account_id)
        self._poll_identity.pop(account_id, None)
        # 弹窗播放器要先点一下视频区域拿到焦点，ArrowDown 才生效
        try:
            box = page.evaluate(
                """() => {
                let best = null, area = 0;
                for (const v of document.querySelectorAll('video')) {
                  const r = v.getBoundingClientRect();
                  const a = r.width * r.height;
                  if (a > area) { area = a; best = {x: r.left + r.width / 2, y: r.top + r.height / 2}; }
                }
                return best; }"""
            )
            if box:
                page.mouse.click(box["x"], box["y"])
                page.wait_for_timeout(300)
        except (PlaywrightError, PlaywrightTimeoutError, KeyError, TypeError):
            pass
        try:
            page.keyboard.press(KEY_NEXT)
        except PlaywrightError:
            pass
        for _ in range(6):
            page.wait_for_timeout(400)
            if pause:
                pause.checkpoint(stop or _NO_STOP, lambda: page.wait_for_timeout(50))
            if self._moved_now(account_id, before, before_progress):
                return True
        # ArrowDown 偶尔被吞掉（实测 8 次里 1 次：进度 4.7→10 秒，视频根本没换）。
        # 再按一次比直接重开内容源便宜得多（1.2 秒 vs 25 秒）。
        try:
            page.keyboard.press(KEY_NEXT)
        except PlaywrightError:
            pass
        for _ in range(3):
            page.wait_for_timeout(400)
            if pause:
                pause.checkpoint(stop or _NO_STOP, lambda: page.wait_for_timeout(50))
            if self._moved_now(account_id, before, before_progress):
                return True
        # 身份完全取不到（推荐流把 id/src/文案都藏起来）时的兜底：切换后画面上
        # 仍有可播放的视频，就认为切过去了。宁可偶发重复看一条，也不要因为
        # 「判定不出换了没有」连续失败 3 次把整轮养号终止。
        # 「身份完全取不到」在字典语义下是「4 个字段全空」，不是「字典为空」：
        # _video_identity 只要有会话就返回 4 键字典，所以 `not before` 恒为 False，
        # 这条兜底以前从来没生效过（推荐流把 id/src/文案都藏起来时必然走到这里）。
        if not any(before.values()) and self.has_playable_video(account_id):
            return True
        # 网格/弹窗形态：关掉当前播放器，点下一张卡片
        self._dismiss_dialogs(page)
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(600)
        except PlaywrightError:
            pass
        base = self._grid_index.get(account_id, 0)
        for step in range(1, 4):
            index = base + step
            if not self._click_grid_card(page, index):
                continue
            self._grid_index[account_id] = index
            if not self._wait_playable(account_id, page, stop, pause, timeout=10.0):
                continue
            if self._video_verdict(before, self._video_identity(account_id)) == "diff":
                return True
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(600)
            except PlaywrightError:
                return False
        try:
            page.mouse.wheel(0, 900)
            page.wait_for_timeout(1200)
        except PlaywrightError:
            return False
        return self._video_verdict(before, self._video_identity(account_id)) == "diff"

    def leave_live(self, account_id: str, stop=None, pause=None, progress=None) -> bool:
        """离开直播间：优先「后退」（实测 1.2 秒），不行再整页回推荐页（约 16 秒）。

        实测两种直播间形态（`live.douyin.com/<id>` 和推荐流里的
        `/root/live/<id>`）画面上**都没有关闭按钮**——只有头像、昵称、关注、
        在线人数、聊天区，`fullscreen-back` 也只在直播广场那种形态出现。
        所以别在这儿找关闭键：滚轮和方向键带不走它，只能换页面出去。
        """
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        # 本来就不在直播：直接算成功，别白跑一趟推荐页（实测白跑要 15 秒）
        if not self.live_reason(account_id):
            return True

        # 1) 后退：从推荐流点进直播时，历史里的上一条就是推荐页
        try:
            page.go_back(wait_until="commit")
            page.wait_for_timeout(1200)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        if pause is not None and stop is not None:
            pause.checkpoint(stop)
        page = self._page_of(account_id) or page
        if not self.live_reason(account_id):
            self._wait_playable(account_id, page, stop, pause, timeout=5.0)
            return not self.live_reason(account_id)

        # 2) 后退回不去（历史里还是直播页 / 从直播广场进来的）：
        #    走完整的「回推荐页」流程（等 feed → 点左侧推荐 → 兜底 URL）。
        #    注意不能裸 goto /recommend —— 实测会被重定向到 /jingxuan 精选
        #    网格页，那里根本不自动播放，等于换个地方继续空转。
        result = self.open_recommend(account_id, stop, pause, progress)
        page = self._page_of(account_id) or page
        if not result.get("ok"):
            # open_recommend 也失败时，最后兜底一次「整页导航回首页」：
            # 直播间会污染 history，go_back 可能一直回到直播页；
            # 直接 goto 首页不走历史，是最后一条能出去的路。
            try:
                page.goto(
                    DOUYIN_ORIGIN,
                    wait_until="domcontentloaded",
                    timeout=self.timeout_ms,
                )
                page.wait_for_timeout(3000)
            except Exception:  # noqa: BLE001 - 最后兜底失败就返回 False，不能抛给上层
                return False
        if pause is not None and stop is not None:
            pause.checkpoint(stop)
        page = self._page_of(account_id) or page
        if self.live_reason(account_id):
            # 「直播已结束 / 回放」页面已经没有直播内容，算离开成功，
            # 不要因为 URL 还带 live 就判失败、继续空转。
            try:
                body = page.inner_text("body")[:4000]
            except (PlaywrightError, PlaywrightTimeoutError):
                body = ""
            if "直播已结束" in body or "回放" in body:
                return True
            return False
        self._wait_playable(account_id, page, stop, pause, timeout=8.0)
        return not self.live_reason(account_id)

    def skip_live(self, account_id: str, stop=None, pause=None) -> bool:
        """直播跳过：ArrowDown + 800~1500ms 冷却（不计入刷视频条数）。"""
        skipped = self.next_video(account_id, stop, pause)
        session = self._contexts.get(account_id)
        if session:
            try:
                session[1].wait_for_timeout(int(self.rng.uniform(800, 1500)))
            except PlaywrightError:
                pass
        return skipped


class _NoStop:
    def is_set(self) -> bool:
        return False


_NO_STOP = _NoStop()


_CURRENT_VIDEO_SCRIPT = """
(() => {
  try {
    const params = new URLSearchParams(location.search);
    let id = params.get('modal_id') || params.get('aweme_id') || '';
    if (!id) id = (location.pathname.match(/\\/video\\/(\\d{15,22})/) || [])[1] || '';
    if (!id) {
      const active = document.querySelector('[data-e2e="feed-active-video"]')
        || document.querySelector('[data-e2e="feed-video-active"]');
      if (active) {
        const m = (active.getAttribute('data-aweme-id') || active.id || '').match(/(\\d{15,22})/);
        if (m) id = m[1];
      }
    }
    if (!id) {
      let best = '', bestScore = -1e9;
      document.querySelectorAll('a[href*="/video/"]').forEach(a => {
        const m = (a.href || '').match(/\\/video\\/(\\d{15,22})/);
        if (!m) return;
        const r = a.getBoundingClientRect();
        if (r.width < 20 || r.height < 20) return;
        const score = r.width * r.height;
        if (score > bestScore) { bestScore = score; best = m[1]; }
      });
      id = best;
    }
    // 推荐流没有 aweme id 时，用「视口内可见面积最大」的 video 元素源地址作为标识。
    // 垂直列表里多条 video 尺寸完全相同，按面积取会永远选中最早那条（滚出视口
    // 仍在 DOM），必须按可见面积算，否则换条判定永远判成「没换」。
    let src = '';
    if (!id) {
      let bestScore = 0;
      for (const v of document.querySelectorAll('video')) {
        const r = v.getBoundingClientRect();
        if (r.width < 100 || r.height < 100) continue;
        const w = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0));
        const h = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
        const score = w * h;
        if (score <= bestScore) continue;
        bestScore = score;
        src = v.currentSrc || v.src || '';
      }
    }
    // 第三重标识：作品描述 + 作者名。抖音推荐流常把 aweme id 藏在状态里取不到、
    // 视频 src 又是 blob:/空（无头环境更常见），但「这条视频的文案」每条都不同，
    // 用它判断「换了一条」比空签名可靠得多。
    let desc = '';
    const descSels = ['[data-e2e="video-desc"]', '[data-e2e="browse-video-desc"]',
                      '[data-e2e="video-title"]', '[data-e2e="richtext-container"]',
                      'div[class*="video-info-detail"] span'];
    let bestDescScore = 0;
    for (const sel of descSels) {
      let nodes;
      try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
      for (const node of nodes) {
        if (!node.textContent || !node.textContent.trim()) continue;
        const r = node.getBoundingClientRect();
        if (r.width < 10 || r.height < 10) continue;
        const w = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0));
        const h = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
        const score = w * h;
        if (score > bestDescScore) { bestDescScore = score; desc = node.textContent.trim().slice(0, 60); }
      }
    }
    if (!desc) {
      const og = document.querySelector('meta[property="og:title"]');
      if (og && og.content) desc = String(og.content).slice(0, 60);
    }
    let author = '';
    const authorSels = ['[data-e2e="feed-video-nickname"]', '[data-e2e="video-author-name"]',
                        '[data-e2e="browse-user-name"]', '[data-e2e="video-author"] span'];
    let bestAuthorScore = 0;
    for (const sel of authorSels) {
      let nodes;
      try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
      for (const node of nodes) {
        if (!node.textContent || !node.textContent.trim()) continue;
        const r = node.getBoundingClientRect();
        if (r.width < 10 || r.height < 10) continue;
        const w = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0));
        const h = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
        const score = w * h;
        if (score > bestAuthorScore) { bestAuthorScore = score; author = node.textContent.trim().slice(0, 30); }
      }
    }
    return { id: id || '', src: src || '', desc: desc || '', author: author || '' };
  } catch (e) { return { id: '', src: '', desc: '', author: '' }; }
})()
"""

_VIDEO_STATS_SCRIPT = """
(() => {
  try {
    // 推荐流是垂直堆叠列表，每条视频各有一份操作栏节点，滚出视口的旧节点仍留在
    // DOM 里。用 document.querySelector 会永远取到最早那条（实测连续 10 条读数
    // 完全相同）。这里只认「当前视口内可见面积最大」的那一份。
    const visArea = (el) => {
      if (!el) return 0;
      const r = el.getBoundingClientRect();
      if (r.width < 10 || r.height < 10) return 0;
      const w = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0));
      const h = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
      return w * h;
    };
    const pickVisible = (sels) => {
      let best = null, bestScore = 0;
      for (const sel of sels) {
        let nodes;
        try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
        for (const el of nodes) {
          const score = visArea(el);
          if (score > bestScore) { bestScore = score; best = el; }
        }
      }
      return best;
    };
    const pickIn = (scope, sels) => {
      for (const sel of sels) {
        let nodes;
        try { nodes = scope.querySelectorAll(sel); } catch (e) { continue; }
        for (const el of nodes) {
          const t = (el.textContent || '').trim();
          if (t && /[0-9]/.test(t) && t.length <= 12 && visArea(el) > 0) return t;
        }
      }
      return '';
    };
    const DIGG = [
      "[data-e2e='video-player-digg'] [class*='count']",
      "[data-e2e='video-player-digg'] span",
      "[data-e2e='video-player-digg']",
      "[data-e2e='like-count']"
    ];
    // 真机实测评论数是 feed-comment-icon（文本形如 1686），旧名
    // video-player-comment 在现行页面里不存在，保留作兼容兜底。
    const COMMENT = [
      "[data-e2e='feed-comment-icon'] [class*='count']",
      "[data-e2e='feed-comment-icon'] span",
      "[data-e2e='feed-comment-icon']",
      "[data-e2e='video-player-comment'] [class*='count']",
      "[data-e2e='video-player-comment']",
      "[data-e2e='comment-count']"
    ];
    const scope = pickVisible(['[data-e2e="feed-item"]', '[data-e2e="feed-active-video"]']);
    let digg = scope ? pickIn(scope, DIGG) : '';
    let comment = scope ? pickIn(scope, COMMENT) : '';
    // 操作栏可能是全局固定、不挂在 feed-item 里的，容器内找不到再退回全页可见节点。
    if (!digg) digg = pickIn(document, DIGG);
    if (!comment) comment = pickIn(document, COMMENT);
    let author = '';
    const authorNode = pickVisible(['[data-e2e="feed-video-nickname"]', '[data-e2e="video-author-name"]',
                                    '[data-e2e="browse-user-name"]']);
    if (authorNode) author = (authorNode.textContent || '').trim().slice(0, 30);
    return { digg: digg || '', comment: comment || '', author: author || '' };
  } catch (e) { return { digg: '', comment: '', author: '' }; }
})()
"""


def _parse_count(text) -> int:
    """把「1.2万」「3.4w」「12,345」解析成整数；取不到返回 -1（未知）。"""
    raw = str(text or "").strip().replace(",", "").replace("，", "")
    if not raw:
        return -1
    mult = 1
    if "亿" in raw:
        mult = 100000000
        raw = raw.replace("亿", "")
    elif "万" in raw:
        mult = 10000
        raw = raw.replace("万", "")
    elif raw[-1:].lower() == "w":
        mult = 10000
        raw = raw[:-1]
    try:
        return int(round(float(raw) * mult))
    except (TypeError, ValueError):
        return -1


_VIDEO_DESC_SCRIPT = """
(() => {
  // 同 _VIDEO_STATS_SCRIPT：列表里每条都有自己的 desc 节点，只取当前可见的那份，
  // 否则会一直读到滚出视口的第一条。
  const visArea = (el) => {
    if (!el) return 0;
    const r = el.getBoundingClientRect();
    if (r.width < 10 || r.height < 10) return 0;
    const w = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
    return w * h;
  };
  const selectors = [
    '[data-e2e="video-desc"]', '[data-e2e="browse-video-desc"]',
    '[data-e2e="video-title"]', '[data-e2e="richtext-container"]',
    'div[class*="video-info-detail"] span',
  ];
  let best = null, bestScore = 0;
  for (const sel of selectors) {
    let nodes;
    try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
    for (const el of nodes) {
      const score = visArea(el);
      if (score > bestScore && el.textContent && el.textContent.trim()) {
        bestScore = score;
        best = el;
      }
    }
  }
  if (best) return best.textContent.trim();
  const og = document.querySelector('meta[property="og:title"]');
  return og ? (og.content || '') : '';
})()
"""

_SEARCH_READY_SCRIPT = """
(() => {
  const markers = [
    '[data-e2e="scroll-list"]', '[data-e2e="search-result-card"]',
    '[data-e2e="search-result-item"]', '[class*="search-result"]', 'a[href*="/video/"]',
  ];
  for (const sel of markers) {
    if (document.querySelector(sel)) return true;
  }
  return (document.body && (document.body.innerText || '').length > 200);
})()
"""

_SEARCH_FIRST_SCRIPT = """
async (args) => {
  const apiUrl = (args && args.apiUrl) || '';
  const exclude = new Set((args && args.exclude) || []);
  const collect = (payload) => {
    const list = (payload && (payload.data || payload.aweme_list)) || [];
    const out = [];
    for (const item of list) {
      if (!item) continue;
      const type = item.type;
      // 参考实现只取作品（type === 1），其余（用户/直播/话题）跳过
      if (type !== undefined && Number(type) !== 1) continue;
      const info = item.aweme_info || item.aweme || item;
      const id = info.aweme_id || info.awemeId || item.aweme_id || '';
      if (!id) continue;
      const isNote = Number(info.aweme_type) === 68 || Number(info.media_type) === 2;
      out.push({ awemeId: String(id), isNote });
    }
    return out;
  };
  const hosts = ['https://www.douyin.com', 'https://www-hj.douyin.com'];
  for (const host of hosts) {
    const url = apiUrl.replace('https://www.douyin.com', host);
    try {
      const resp = await fetch(url, { credentials: 'include', headers: { 'accept': 'application/json' } });
      if (!resp.ok) continue;
      const payload = await resp.json();
      const all = collect(payload);
      if (!all.length) continue;
      // 一次接口给了 15 条，老实现固定拿第 0 条 —— 同一个关键词每次重开都是
      // 同一条作品，刷完就只剩「还是同一条」。这里从没看过的里面随机挑一条，
      // 全看过了就随便挑一条（靠换关键词 / 退回推荐流继续）。
      const fresh = all.filter((item) => !exclude.has(item.awemeId));
      const pool = fresh.length ? fresh : all;
      return pool[Math.floor(Math.random() * pool.length)];
    } catch (e) {}
  }
  return { awemeId: '', isNote: false };
}
"""
