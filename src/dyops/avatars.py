"""账号真实头像：取地址、下载、缓存、圆形裁切。

背景：抖音网页版聊天页/个人主页的 DOM 里都没有头像 <img>，但
/aweme/v1/web/user/profile/other/?sec_user_id=… 带该账号 Cookie 请求
能拿到 code:0 + 头像地址（实测），所以这里不走浏览器，只用标准库 urllib。
"""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPixmap

_API = (
    "https://www.douyin.com/aweme/v1/web/user/profile/other/"
    "?sec_user_id={}&publish_video_strategy_type=2"
)
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)
_TIMEOUT = 12


def cookie_header(cookies) -> str:  # noqa: ANN001 - 接受 storage_state 里的 cookies 列表
    return "; ".join(
        "{}={}".format(item.get("name"), item.get("value"))
        for item in (cookies or [])
        if item.get("name")
    )


def fetch_avatar_url(sec_uid: str, cookies_header: str) -> str:
    """带 Cookie 请求个人信息接口，返回头像地址（拿不到返回空串）。"""
    if not str(sec_uid or "").strip():
        return ""
    request = urllib.request.Request(
        _API.format(str(sec_uid)),
        headers={
            "User-Agent": _UA,
            "Referer": "https://www.douyin.com/",
            "Cookie": cookies_header or "",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001 - 网络异常按「拿不到」处理
        return ""
    user = payload.get("user") or {}
    for key in ("avatar_larger", "avatar_medium", "avatar_thumb"):
        urls = (user.get(key) or {}).get("url_list") or []
        if urls:
            return str(urls[0])
    return ""


def download_image(url: str, dest: Path, cookies_header: str = "") -> bool:
    """下载头像图片到 dest；成功返回 True（内容按图片原始格式保存，扩展名无所谓）。"""
    if not url:
        return False
    request = urllib.request.Request(
        url, headers={"User-Agent": _UA, "Referer": "https://www.douyin.com/",
                      "Cookie": cookies_header or ""}
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
            payload = response.read()
    except Exception:  # noqa: BLE001
        return False
    if not payload:
        return False
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
    except OSError:
        return False
    return True


def circular_pixmap(path: str, size: int) -> Optional[QPixmap]:
    """把缓存图裁成圆形；文件不存在/无法解码返回 None。"""
    if not path:
        return None
    raw = QPixmap(path)
    if raw.isNull():
        return None
    rounded = QPixmap(size, size)
    rounded.fill(Qt.GlobalColor.transparent)
    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    region = QPainterPath()
    region.addEllipse(0, 0, size, size)
    painter.setClipPath(region)
    scaled = raw.scaled(
        size, size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    painter.drawPixmap(0, 0, scaled)
    painter.end()
    return rounded


class AvatarService(QObject):
    """头像缓存 + 后台抓取。抓完发 ready(account_id)，界面据此刷新。"""

    ready = Signal(str)

    def __init__(self, database, credentials, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._database = database
        self._credentials = credentials
        self._root: Optional[Path] = None
        self._running: set = set()
        self._failed: set = set()
        try:
            self._root = Path(database.path).parent / "avatars"
        except Exception:  # noqa: BLE001
            self._root = None

    # ---------------------------------------------------------------- 缓存
    def cache_path(self, account_id: str) -> Path:
        root = self._root or Path(".")
        return root / "{}.img".format(account_id)

    def cached(self, account_id: str) -> str:
        path = self.cache_path(account_id)
        return str(path) if path.exists() and path.stat().st_size > 0 else ""

    def pixmap(self, account_id: str, size: int) -> Optional[QPixmap]:
        return circular_pixmap(self.cached(account_id), size)

    # ---------------------------------------------------------------- 抓取
    def request(self, account) -> None:  # noqa: ANN001 - AccountRecord
        """后台抓该账号头像；已有缓存或正在抓就跳过。"""
        if self._root is None or account is None:
            return
        account_id = str(getattr(account, "id", "") or "")
        sec_uid = str(getattr(account, "sec_uid", "") or "")
        if not account_id or not sec_uid or account_id in self._running:
            return
        if account_id in self._failed:
            return
        if self.cached(account_id):
            return
        cookies_header = ""
        try:
            state = self._credentials.decrypt_json(account.encrypted_storage_state) or {}
            cookies_header = cookie_header(state.get("cookies") or [])
        except Exception:  # noqa: BLE001
            cookies_header = ""
        self._running.add(account_id)
        threading.Thread(
            target=self._work, args=(account_id, sec_uid, cookies_header), daemon=True
        ).start()

    def _work(self, account_id: str, sec_uid: str, cookies_header: str) -> None:
        try:
            url = fetch_avatar_url(sec_uid, cookies_header)
            if url and download_image(url, self.cache_path(account_id), cookies_header):
                self.ready.emit(account_id)
            else:
                # 失败一次就别再反复打接口（重启程序会重置）
                self._failed.add(account_id)
        finally:
            self._running.discard(account_id)
