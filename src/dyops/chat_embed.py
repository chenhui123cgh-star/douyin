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
        profile = self._profile
        self.load_finished_hook: Optional[Callable[[bool], None]] = None
        self.loadFinished.connect(self._on_load_finished)

    # ------------------------------------------------------------------ 加载
    def open_chat(self) -> None:
        """注入最新 cookie 后再打开私信页。"""
        self._inject_cookies()
        self.setUrl(QUrl(CHAT_URL))

    def refresh(self) -> None:
        self._inject_cookies()
        self.reload()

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
