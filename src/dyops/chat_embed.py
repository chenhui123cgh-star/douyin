"""消息聚合里的「真实抖音私信页」——用 QtWebEngine 内嵌，不弹任何独立窗口。

为什么最终选 QWebEngineView（都不是猜的，是实测比较后定的）：
1. 不弹独立窗口 → **没有任何"最大化白屏闪一下"**。用 Win32 SetParent 嵌外部 Chromium
   时，kiosk 会先全屏、我们只能事后隐藏（实测仍有 0.64 秒可见），app 模式又带系统
   标题栏且去不掉（Chromium 会重置窗口样式）。
2. 不占用账号自己的 profile 目录 → 采集/私信跑着也能同时看聚合，不会撞 profile 锁。
   登录态改为把数据库里该账号的 storage_state（cookie）注入到本页独立 profile，
   实测能正常显示真实会话列表。
3. 同一进程内渲染，跟随主窗口布局缩放，没有跨进程窗口对齐/DPI 问题。

代价：内核版本比项目自带的 Chromium 旧（抖音实测可正常加载），以及打包要带
QtWebEngine（Nuitka 的 pyside6 插件会一并打进去）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QDateTime, QUrl, Qt
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QWidget

CHAT_URL = "https://www.douyin.com/chat"
ORIGIN = "https://www.douyin.com"


class ChatEmbedView(QWebEngineView):
    """一个账号的私信页（独立 profile + 注入该账号 cookie）。"""

    def __init__(
        self,
        profile_dir: Path,
        cookie_provider: Optional[Callable[[], List[Dict[str, object]]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._profile_dir = Path(profile_dir)
        self._cookie_provider = cookie_provider
        self._injected = False
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        # 必须用「命名 profile + 显式 page」：直接用默认 profile 时
        # setPersistentStoragePath/setCachePath 无效（默认 profile 已初始化），
        # 而且多账号会共用一个 cookie 罐，实测页面会空白。
        self._profile = QWebEngineProfile(self._profile_dir.name, self)
        self._profile.setPersistentStoragePath(str(self._profile_dir / "storage"))
        self._profile.setCachePath(str(self._profile_dir / "cache"))
        self._profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        page = QWebEnginePage(self._profile, self)
        self.setPage(page)
        self.load_finished_hook: Optional[Callable[[bool], None]] = None
        self.loadFinished.connect(self._on_load_finished)
        # PySide6 6.6 的 runJavaScript 只暴露 (script, worldId, object)，回调不触发；
        # 用 document.title 当返回通道（titleChanged 一定发），读完整还原标题。
        self._row_callbacks: List[Callable[[List[Dict[str, object]]], None]] = []
        self.titleChanged.connect(self._on_title_changed)

    # ------------------------------------------------------------------ 加载
    def open_chat(self) -> None:
        """注入最新 cookie 后再打开私信页。"""
        self._inject_cookies()
        self.setUrl(QUrl(CHAT_URL))

    def refresh(self) -> None:
        self._inject_cookies()
        self.reload()

    # ------------------------------------------------------------------ 省电
    def set_backgrounded(self, backgrounded: bool, resume_refresh_seconds: float = 30.0) -> None:
        """切走这个页面就冻结它（停 JS 定时器与渲染），回来再激活。

        冻结期间不刷新界面，但消息数据本身还在服务端；回来超过 30 秒会顺手
        reload 一次，保证看到的是最新会话，而不是离开那一刻的旧画面。
        """
        import time as _time

        if backgrounded:
            if getattr(self, "_frozen_at", 0.0):
                return
            self._frozen_at = _time.monotonic()
            try:
                self.page().setLifecycleState(QWebEnginePage.LifecycleState.Frozen)
            except Exception:  # noqa: BLE001 - 老内核不支持就保持原样
                self._frozen_at = 0.0
            return
        frozen_at = getattr(self, "_frozen_at", 0.0)
        if not frozen_at:
            return
        self._frozen_at = 0.0
        try:
            self.page().setLifecycleState(QWebEnginePage.LifecycleState.Active)
        except Exception:  # noqa: BLE001
            pass
        if _time.monotonic() - frozen_at >= resume_refresh_seconds:
            try:
                self.refresh()
            except Exception:  # noqa: BLE001
                pass

    def _inject_cookies(self) -> None:
        if not self._cookie_provider:
            return
        try:
            cookies = self._cookie_provider() or []
        except Exception:  # noqa: BLE001 - cookie 读不到也不能挡住打开页面
            return
        if not cookies:
            return
        store = self.page().profile().cookieStore()
        origin = QUrl(ORIGIN)
        for item in cookies:
            cookie = self._to_qt_cookie(item)
            if cookie is not None:
                try:
                    store.setCookie(cookie, origin)
                except Exception:  # noqa: BLE001 - 单个 cookie 失败不影响其它
                    continue
        self._injected = True

    @staticmethod
    def _to_qt_cookie(item: Dict[str, object]) -> Optional[QNetworkCookie]:
        name = str(item.get("name") or "")
        if not name:
            return None
        cookie = QNetworkCookie(name.encode("utf-8"), str(item.get("value") or "").encode("utf-8"))
        domain = str(item.get("domain") or "")
        if domain:
            cookie.setDomain(domain)
        cookie.setPath(str(item.get("path") or "/") or "/")
        cookie.setSecure(bool(item.get("secure")))
        cookie.setHttpOnly(bool(item.get("httpOnly")))
        expires = item.get("expires")
        if isinstance(expires, (int, float)) and expires > 0:
            cookie.setExpirationDate(QDateTime.fromSecsSinceEpoch(int(expires)))
        else:
            cookie.setExpirationDate(QDateTime())  # 会话 cookie
        return cookie

    # ------------------------------------------------------------------ 读未读
    def read_conversations(
        self, callback: Callable[[List[Dict[str, object]]], None]
    ) -> None:
        """读会话列表（昵称/摘要/未读数）。页面没加载好时回调空列表。"""
        # 只保留最新一次请求：浏览器对「同一个标题」不会再发 titleChanged，
        # 排队的话上一轮的回调永远等不到，下次标题变化时也只会吐出最早那条，
        # 结果就是数据永远滞后一轮、队列无限长。
        self._row_callbacks = [callback]
        self.page().runJavaScript(_conversation_script())

    def _on_title_changed(self, title: str) -> None:
        prefix = "MCROWS:"
        if not str(title or "").startswith(prefix):
            return
        payload = str(title)[len(prefix):]
        # 立刻还原原标题，避免用户看到「MCROWS:...」这种内容
        self.page().runJavaScript(
            "(() => { try { if (window.__mcPrevTitle) { document.title = window.__mcPrevTitle; } }"
            " catch (e) {} })()"
        )
        rows = _parse_conversation_rows(payload)
        callback = self._row_callbacks.pop(0) if self._row_callbacks else None
        if callback is not None:
            callback(rows)

    # ------------------------------------------------------------------ 回调
    def _on_load_finished(self, ok: bool) -> None:  # noqa: N802 - Qt 信号
        if self.load_finished_hook is not None:
            self.load_finished_hook(bool(ok))

    @staticmethod
    def supported() -> bool:
        """当前环境是否有 QtWebEngine（打包缺组件时给界面一个明确提示）。"""
        return True


def prepare_webengine_environment() -> None:
    """必须在 QApplication 创建之前调用。

    - AA_ShareOpenGLContexts：QtWebEngine 的硬性要求，晚于 QApplication 设置无效；
    - --disable-gpu / --no-sandbox：部分机器（虚拟机、远程桌面）上不加会白屏。
    """
    import os

    from PySide6.QtCore import QCoreApplication

    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    for extra in ("--disable-gpu", "--no-sandbox"):
        if extra not in flags:
            flags = (flags + " " + extra).strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags


def _conversation_script() -> str:
    """从页面读会话行。选择器与自动回复共用同一套（pm.*），改版时一处生效。"""
    from .selector_keys import sel

    mapping = {
        "__ROW__": sel("pm.row", "[data-e2e='conversation-item']"),
        "__TITLE__": sel("pm.row_title", "[class~='conversationConversationItemtitle']"),
        "__SNIPPET__": sel("pm.row_snippet", "[class~='ConversationItemHinttextBox'], [class~='ConversationItemDeschintWrapper']"),
        "__UNREAD__": sel("pm.row_unread", "[class*='ConversationItemUnReadCount']"),
    }
    body = ", ".join("{}: {}".format(key, json.dumps(value)) for key, value in mapping.items())
    return (
        "(() => { const S = {" + body + "};"
        " const rows = Array.from(document.querySelectorAll(S.__ROW__) || []).slice(0, 300);"
        " let out = [];"
        " const shown = (node) => {"
        "   if (!node) { return false; }"
        "   const box = node.getBoundingClientRect();"
        "   if (!box || box.width <= 0 || box.height <= 0) { return false; }"
        "   const css = window.getComputedStyle(node);"
        "   return css.display !== 'none' && css.visibility !== 'hidden'"
        "     && !(parseFloat(css.opacity || '1') <= 0);"
        " };"
        " for (const el of rows) {"
        "   const titleNode = el.querySelector(S.__TITLE__);"
        "   const name = ((titleNode ? titleNode.textContent : '') || '').trim();"
        "   if (!name) { continue; }"
        "   const snippetNode = el.querySelector(S.__SNIPPET__);"
        "   const unreadNode = el.querySelector(S.__UNREAD__);"
        # 已读之后抖音不会把未读节点移出 DOM，只把它隐藏 / 清空。
        # 只按「节点存在」判断的话，读过的会话会永远停在未读 1，角标再也掉不下来；
        # 反过来空节点也会被算成 1。所以必须同时要求「可见 + 真有数字」。
        "   let unread = 0;"
        "   if (unreadNode && shown(unreadNode)) {"
        "     const matched = ((unreadNode.textContent || '') + '').trim().match(/\\d+/);"
        "     if (matched) { unread = parseInt(matched[0], 10); }"
        "   }"
        "   out.push({name: name.slice(0, 60),"
        "             snippet: ((snippetNode ? snippetNode.textContent : '') || '').trim().slice(0, 120),"
        "             unread: unread});"
        " }"
        " if (out.length > 60) { out.length = 60; }"
        " try { window.__mcPrevTitle = document.title; document.title = 'MCROWS:' + JSON.stringify(out); }"
        " catch (e) {}"
        " return out.length; })()"
    )


def _parse_conversation_rows(raw: object) -> List[Dict[str, object]]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    rows: List[Dict[str, object]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            unread = int(item.get("unread") or 0)
        except (TypeError, ValueError):
            unread = 0
        rows.append({
            "name": name,
            "snippet": str(item.get("snippet") or "").strip(),
            "unread": max(0, unread),
        })
    return rows
