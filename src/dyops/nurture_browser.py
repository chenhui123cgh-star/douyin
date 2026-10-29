"""无头 Edge 版养号传输层。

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
from typing import Dict, Optional
from urllib.parse import quote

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


# 实测（2026-10-28 无头 Edge）：`/` 与 `/jingxuan` 只出框架不出视频，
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

PROFILE_LINK_SELECTORS = (
    "[data-e2e='video-author-link']", "[data-e2e='user-info'] a[href*='/user/']",
    "[data-e2e='author-avatar']", "a[href*='/user/']",
)
SEARCH_RESULT_SELECTORS = (
    # 实测：抖音搜索页的作品卡片是 div.search-result-card（不是 <a>，得真点）
    "div.search-result-card",
    "[class*='search-result-card']",
    "[data-e2e='scroll-item'] a[href*='/video/']",
    "li[data-e2e='search-result-item'] a[href*='/video/']",
    "a[href*='/video/']",
)
LIVE_MARKERS = ("直播中", "正在直播", "进入直播间")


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

    # ---------------------------------------------------------------- 生命周期

    def __enter__(self):
        edge = self.service.require_edge()
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(
                executable_path=str(edge),
                headless=self.headless,
                args=getattr(self.service, "launch_args", lambda: [])(),
            )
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

    def _page(self, account, storage) -> Page:
        session = self._contexts.get(account.id)
        if session and not session[1].is_closed():
            return session[1]
        context = self.service._new_context(self._browser, self.saved_states.get(account.id, storage))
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
            return not self._is_blocked(adopted["page"])
        return False

    def _adopt_session(self, account_id: str, adopted: Dict[str, object]) -> None:
        """把人工验证过的可见浏览器接管为该账号的会话。"""
        old = self._contexts.pop(account_id, None)
        if old and old[0] is not adopted.get("context"):
            try:
                old[0].close()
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

    def _is_blocked(self, page) -> bool:
        """验证码判定：既有验证 UI，也包括抖音的「验证码中间页」（标题为它、页面空白）。"""
        if self._has_challenge(page):
            return True
        try:
            title = page.title() or ""
        except Exception:
            return False
        if "验证码" in title or "验证" in title:
            return True
        try:
            if page.evaluate("() => !!document.querySelector('#captcha_container, .captcha_verify_container')"):
                return True
        except Exception:
            pass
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
                ready = bool(
                    page.evaluate(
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
        for selector in SEARCH_RESULT_SELECTORS:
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
            page.goto(search_page_url(keyword), wait_until="commit", timeout=self.timeout_ms)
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

            result = page.evaluate(_SEARCH_FIRST_SCRIPT, search_api_url(keyword))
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
        for selector in SEARCH_RESULT_SELECTORS:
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

    def _video_signature(self, account_id: str) -> str:
        """当前作品的稳定标识：优先 aweme id，其次视频源地址尾部。

        推荐流里 URL 不带 modal_id，只能靠 video 元素的 currentSrc 变化判断「换了一条」。
        """
        session = self._contexts.get(account_id)
        if not session:
            return ""
        try:
            info = session[1].evaluate(_CURRENT_VIDEO_SCRIPT) or {}
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""
        if info.get("id"):
            return "id:" + str(info["id"])
        src = str(info.get("src") or "")
        if src:
            return "src:" + src.rsplit("/", 1)[-1].split("?")[0][:40]
        return ""

    def current_video_desc(self, account_id: str) -> str:
        session = self._contexts.get(account_id)
        if not session:
            return ""
        try:
            return str(session[1].evaluate(_VIDEO_DESC_SCRIPT) or "")[:120]
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""

    def live_current(self, account_id: str) -> bool:
        """只在「URL 是直播页」或「画面上有直播组件」时才算直播。

        早期版本扫整页文本里的「直播中」，侧栏导航一直有「直播」字样，
        结果整轮养号都在「跳过直播」，一条视频都没看 —— 这里必须收紧。
        """
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        try:
            url = page.url or ""
            if "/live" in url or "room_id=" in url:
                return True
            return bool(
                page.evaluate(
                    """() => {
                    const markers = ["[data-e2e*='living']", "[data-e2e*='live-badge']",
                                     "[class*='livingBadge']", "[class*='liveBadge']"];
                    for (const sel of markers) {
                      for (const el of document.querySelectorAll(sel)) {
                        const r = el.getBoundingClientRect();
                        if (r.width > 30 && r.height > 14) return true;
                      }
                    }
                    return false; }"""
                )
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            return False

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
    LIKE_SELECTORS = (
        "[data-e2e='video-player-like']", "[data-e2e='browse-like']",
        "[data-e2e='detail-like']", "[data-e2e='feed-like-icon']",
        "[data-e2e*='like']", "[data-e2e*='digg']",
    )
    COLLECT_SELECTORS = (
        "[data-e2e='video-player-collect']", "[data-e2e='browse-collect']",
        "[data-e2e='detail-collect']", "[data-e2e='feed-collect-icon']",
        "[data-e2e*='collect']", "[data-e2e*='favorite']",
    )
    COMMENT_BUTTON_SELECTORS = (
        "[data-e2e='video-player-comment']", "[data-e2e='browse-comment']",
        "[data-e2e='feed-comment-icon']", "[data-e2e*='comment']",
    )
    COMMENT_PANEL_SELECTORS = (
        "[data-e2e='comment-list']", "[class*='comment-list']", "[class*='CommentList']",
        "[class*='comment-main']", "[class*='commentContainer']",
    )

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
                # 视口内找不到（比如网格页）：退回快捷键 + 元素状态对比
                if attempt == 0:
                    try:
                        page.keyboard.press(key)
                        page.wait_for_timeout(1200)
                    except PlaywrightError:
                        return False
                    if self._state_of(page, selectors):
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
        return self._toggle_with_verify(account_id, KEY_LIKE, self.LIKE_SELECTORS)

    def collect(self, account_id: str) -> bool:
        return self._toggle_with_verify(account_id, KEY_COLLECT, self.COLLECT_SELECTORS)

    FOLLOW_SELECTORS = (
        "a[class*='ALink-a']:has-text('关注')",
        "div[class*='tab-follow']:has-text('关注')",
        "[data-e2e='video-player-follow']",
        "[data-e2e='user-info-follow-btn']",
    )

    def _detail_page(self, page: Page) -> str:
        """把当前弹窗播放器换成作品详情页 /video/<id>（弹窗里没有关注/作者入口时用）。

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

    def _back_to_feed(self, page: Page) -> None:
        try:
            page.go_back(wait_until="commit", timeout=8000)
            page.wait_for_timeout(1200)
            self._dismiss_dialogs(page)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass

    def follow(self, account_id: str) -> bool:
        """关注作者：不在视频页硬找按钮，而是「进作者主页 → 点关注 → 校验已关注 → 返回」。

        实测：推荐 feed 与搜索弹窗的播放器里都没有关注按钮（DOM 里 0 个），
        但作者主页一定有，所以复用已经打通的「进主页」链路最稳。
        """
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        origin = page.url or ""
        opened = self._open_author_profile(page, account_id)
        if not opened:
            return False
        try:
            state = page.evaluate(
                """() => {
                const nav = document.querySelector("[data-e2e='douyin-navigation']");
                const h = window.innerHeight;
                const out = {focus: null, followed: false};
                for (const el of document.querySelectorAll('div, a, button, span')) {
                  const t = (el.innerText || '').trim();
                  if (t !== '关注' && t !== '已关注') continue;
                  if (nav && nav.contains(el)) continue;
                  const r = el.getBoundingClientRect();
                  if (r.width < 30 || r.height < 16) continue;
                  if (r.top < 40 || r.top > h - 20) continue;
                  const st = getComputedStyle(el);
                  if (st.visibility === 'hidden' || st.display === 'none') continue;
                  if (t === '已关注') { out.followed = true; continue; }
                  if (!out.focus) out.focus = {x: r.left + r.width / 2, y: r.top + r.height / 2};
                }
                return out; }"""
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            state = None
        ok = bool(state and state.get("followed"))
        if not ok and state and state.get("focus"):
            try:
                page.mouse.click(state["focus"]["x"], state["focus"]["y"])
                page.wait_for_timeout(1800)
                self._dismiss_dialogs(page)
                ok = bool(
                    page.evaluate(
                        """() => {
                        const nav = document.querySelector("[data-e2e='douyin-navigation']");
                        for (const el of document.querySelectorAll('div, a, button, span')) {
                          const t = (el.innerText || '').trim();
                          if (t !== '已关注') continue;
                          if (nav && nav.contains(el)) continue;
                          const r = el.getBoundingClientRect();
                          if (r.width > 30 && r.height > 16) return true;
                        }
                        return false; }"""
                    )
                )
            except (PlaywrightError, PlaywrightTimeoutError):
                ok = False
        # 回到原来的视频页
        try:
            if origin and (page.url or "") != origin:
                page.go_back(wait_until="commit", timeout=8000)
                page.wait_for_timeout(1200)
                self._dismiss_dialogs(page)
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        return ok

    def _open_author_profile(self, page: Page, account_id: str) -> bool:
        """打开当前作品作者的主页（原地导航，不关播放器上下文）。"""
        if "/user/" in (page.url or ""):
            return True
        try:
            point = page.evaluate(
                """() => {
                const h = window.innerHeight;
                const scope = document.querySelector("[data-e2e='modal-video-container']") || document.body;
                const nav = document.querySelector("[data-e2e='douyin-navigation']");
                let best = null;
                for (const el of scope.querySelectorAll("[data-e2e='feed-video-nickname'], .account-name")) {
                  if (nav && nav.contains(el)) continue;
                  const r = el.getBoundingClientRect();
                  if (r.width < 20 || r.height < 12) continue;
                  if (r.top < 0 || r.top > h - 10) continue;
                  const st = getComputedStyle(el);
                  if (st.visibility === 'hidden' || st.display === 'none') continue;
                  best = {x: r.left + r.width / 2, y: r.top + r.height / 2};
                  break;
                }
                return best; }"""
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            point = None
        if point:
            try:
                page.mouse.click(point["x"], point["y"])
                page.wait_for_timeout(2200)
            except (PlaywrightError, PlaywrightTimeoutError):
                pass
        if "/user/" not in (page.url or ""):
            try:
                page.keyboard.press(KEY_PROFILE)
                page.wait_for_timeout(1800)
            except PlaywrightError:
                pass
        return "/user/" in (page.url or "")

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
            if not self._click_first(page, self.COMMENT_BUTTON_SELECTORS):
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
        for selector in self.COMMENT_PANEL_SELECTORS:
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
            if not self._click_first(page, PROFILE_LINK_SELECTORS):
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

    def _wait_playable(self, account_id: str, page: Page, stop, pause, timeout: float = 12.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise MessageCancelled("养号已停止")
            page = self._page_of(account_id) or page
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
        for selector in SEARCH_RESULT_SELECTORS:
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
            page.goto(search_page_url(keyword), wait_until="commit", timeout=self.timeout_ms)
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

            result = page.evaluate(_SEARCH_FIRST_SCRIPT, search_api_url(keyword))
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
        for selector in SEARCH_RESULT_SELECTORS:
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

    def _video_signature(self, account_id: str) -> str:
        """当前作品的稳定标识：优先 aweme id，其次视频源地址尾部。

        推荐流里 URL 不带 modal_id，只能靠 video 元素的 currentSrc 变化判断「换了一条」。
        """
        session = self._contexts.get(account_id)
        if not session:
            return ""
        try:
            info = session[1].evaluate(_CURRENT_VIDEO_SCRIPT) or {}
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""
        if info.get("id"):
            return "id:" + str(info["id"])
        src = str(info.get("src") or "")
        if src:
            return "src:" + src.rsplit("/", 1)[-1].split("?")[0][:40]
        return ""

    def current_video_desc(self, account_id: str) -> str:
        session = self._contexts.get(account_id)
        if not session:
            return ""
        try:
            return str(session[1].evaluate(_VIDEO_DESC_SCRIPT) or "")[:120]
        except (PlaywrightError, PlaywrightTimeoutError):
            return ""

    def live_current(self, account_id: str) -> bool:
        """只在「URL 是直播页」或「画面上有直播组件」时才算直播。

        早期版本扫整页文本里的「直播中」，侧栏导航一直有「直播」字样，
        结果整轮养号都在「跳过直播」，一条视频都没看 —— 这里必须收紧。
        """
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        try:
            url = page.url or ""
            if "/live" in url or "room_id=" in url:
                return True
            return bool(
                page.evaluate(
                    """() => {
                    const markers = ["[data-e2e*='living']", "[data-e2e*='live-badge']",
                                     "[class*='livingBadge']", "[class*='liveBadge']"];
                    for (const sel of markers) {
                      for (const el of document.querySelectorAll(sel)) {
                        const r = el.getBoundingClientRect();
                        if (r.width > 30 && r.height > 14) return true;
                      }
                    }
                    return false; }"""
                )
            )
        except (PlaywrightError, PlaywrightTimeoutError):
            return False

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
    LIKE_SELECTORS = (
        "[data-e2e='video-player-like']", "[data-e2e='browse-like']",
        "[data-e2e='detail-like']", "[data-e2e='feed-like-icon']",
        "[data-e2e*='like']", "[data-e2e*='digg']",
    )
    COLLECT_SELECTORS = (
        "[data-e2e='video-player-collect']", "[data-e2e='browse-collect']",
        "[data-e2e='detail-collect']", "[data-e2e='feed-collect-icon']",
        "[data-e2e*='collect']", "[data-e2e*='favorite']",
    )
    COMMENT_BUTTON_SELECTORS = (
        "[data-e2e='video-player-comment']", "[data-e2e='browse-comment']",
        "[data-e2e='feed-comment-icon']", "[data-e2e*='comment']",
    )
    COMMENT_PANEL_SELECTORS = (
        "[data-e2e='comment-list']", "[class*='comment-list']", "[class*='CommentList']",
        "[class*='comment-main']", "[class*='commentContainer']",
    )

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

    def _toggle_with_verify(self, account_id: str, key: str, selectors, stop=None, pause=None) -> bool:
        """先按快捷键，没变化就直接点按钮；两者都验证「状态确实变了」才算成功。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        before = self._state_of(page, selectors)
        if not before:
            return False
        for attempt in range(2):
            try:
                if attempt == 0:
                    page.keyboard.press(key)
                else:
                    clicked = self._click_first(page, selectors)
                    if not clicked:
                        return False
                page.wait_for_timeout(1200)
                if pause:
                    pause.checkpoint(stop or _NO_STOP, lambda: page.wait_for_timeout(50))
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
            if self._state_of(page, selectors) != before:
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
        return self._toggle_with_verify(account_id, KEY_LIKE, self.LIKE_SELECTORS)

    def collect(self, account_id: str) -> bool:
        return self._toggle_with_verify(account_id, KEY_COLLECT, self.COLLECT_SELECTORS)

    FOLLOW_SELECTORS = (
        "a[class*='ALink-a']:has-text('关注')",
        "div[class*='tab-follow']:has-text('关注')",
        "[data-e2e='video-player-follow']",
        "[data-e2e='user-info-follow-btn']",
    )

    def follow(self, account_id: str) -> bool:
        """关注作者：在播放器容器内找可见的「关注」，点完校验文案变成「已关注」。

        注意：左侧导航栏也有一个「关注」标签，所以必须限定在播放器容器内、
        且 y 坐标落在视频区域（排除顶部导航）。
        """
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        find_js = """(state) => {
            const scope = document.querySelector("[data-e2e='modal-video-container']") || document.body;
            const h = window.innerHeight;
            const hits = [];
            for (const el of scope.querySelectorAll('div, a, button, span')) {
              const t = (el.innerText || '').trim();
              if (t !== state) continue;
              const r = el.getBoundingClientRect();
              if (r.width < 30 || r.height < 16) continue;
              if (r.top < 160 || r.top > h - 20) continue;   // 排除顶部导航和底部条
              const st = getComputedStyle(el);
              if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.1) continue;
              hits.push({x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width});
            }
            return hits; }"""
        try:
            if page.evaluate(find_js, "已关注"):
                return True  # 已经关注
        except (PlaywrightError, PlaywrightTimeoutError):
            pass
        for _ in range(2):
            try:
                hits = page.evaluate(find_js, "关注") or []
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
            if not hits:
                return False
            point = hits[0]
            try:
                page.mouse.click(point["x"], point["y"])
                page.wait_for_timeout(1500)
                self._dismiss_dialogs(page)
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
            try:
                if page.evaluate(find_js, "已关注"):
                    return True
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
        return False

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
            if not self._click_first(page, self.COMMENT_BUTTON_SELECTORS):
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
        for selector in self.COMMENT_PANEL_SELECTORS:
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

    def visit_profile(self, account_id: str, scrolls: int, stay_seconds: float, stop=None, pause=None) -> bool:
        """进作者主页：按 f 或点作者链接，校验真的到了 /user/ 页面。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        before_url = page.url or ""
        # 弹窗播放器里按 f 不生效，先点作者昵称（实测 [data-e2e='feed-video-nickname']）
        for selector in ("[data-e2e='feed-video-nickname']", "[data-e2e='video-author-link']"):
            try:
                locator = page.locator(selector)
                if locator.count() and locator.first.is_visible():
                    locator.first.click(timeout=4000)
                    page.wait_for_timeout(2000)
                    break
            except (PlaywrightError, PlaywrightTimeoutError):
                continue
        if "/user/" not in (page.url or ""):
            try:
                page.keyboard.press(KEY_PROFILE)
                page.wait_for_timeout(1800)
            except PlaywrightError:
                pass
        if "/user/" not in (page.url or ""):
            if not self._click_first(page, PROFILE_LINK_SELECTORS):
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
                page.wait_for_timeout(600)
        except (PlaywrightError, PlaywrightTimeoutError):
            try:
                page.goto(before_url, wait_until="commit", timeout=8000)
            except (PlaywrightError, PlaywrightTimeoutError):
                return False
        return True

    def next_video(self, account_id: str, stop=None, pause=None) -> bool:
        """下一条：先试 ArrowDown（沉浸式播放器），不行就换网格里的下一张卡片。"""
        session = self._contexts.get(account_id)
        if not session:
            return False
        page = session[1]
        before = self._video_signature(account_id)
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
            after = self._video_signature(account_id)
            if after and after != before:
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
            after = self._video_signature(account_id)
            if after and after != before:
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
        after = self._video_signature(account_id)
        return bool(after and after != before)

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
    // 推荐流没有 aweme id 时，用最可见的 video 元素源地址作为「第几条」的标识
    let src = '';
    if (!id) {
      let bestArea = 0;
      for (const v of document.querySelectorAll('video')) {
        const r = v.getBoundingClientRect();
        if (r.width < 100 || r.height < 100) continue;
        const area = r.width * r.height;
        if (area <= bestArea) continue;
        bestArea = area;
        src = v.currentSrc || v.src || '';
      }
    }
    return { id: id || '', src: src || '' };
  } catch (e) { return { id: '', src: '' }; }
})()
"""

_VIDEO_DESC_SCRIPT = """
(() => {
  const selectors = [
    '[data-e2e="video-desc"]', '[data-e2e="browse-video-desc"]',
    '[data-e2e="video-title"]', '[data-e2e="richtext-container"]',
    'div[class*="video-info-detail"] span',
  ];
  for (const sel of selectors) {
    const node = document.querySelector(sel);
    if (node && node.textContent && node.textContent.trim()) return node.textContent.trim();
  }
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
async (apiUrl) => {
  const pickAweme = (payload) => {
    const list = (payload && (payload.data || payload.aweme_list)) || [];
    for (const item of list) {
      if (!item) continue;
      const type = item.type;
      // 参考实现只取作品（type === 1），其余（用户/直播/话题）跳过
      if (type !== undefined && Number(type) !== 1) continue;
      const info = item.aweme_info || item.aweme || item;
      const id = info.aweme_id || info.awemeId || item.aweme_id || '';
      if (!id) continue;
      const isNote = Number(info.aweme_type) === 68 || Number(info.media_type) === 2;
      return { awemeId: String(id), isNote };
    }
    return null;
  };
  const hosts = ['https://www.douyin.com', 'https://www-hj.douyin.com'];
  for (const host of hosts) {
    const url = apiUrl.replace('https://www.douyin.com', host);
    try {
      const resp = await fetch(url, { credentials: 'include', headers: { 'accept': 'application/json' } });
      if (!resp.ok) continue;
      const payload = await resp.json();
      const picked = pickAweme(payload);
      if (picked) return picked;
    } catch (e) {}
  }
  return { awemeId: '', isNote: false };
}
"""
