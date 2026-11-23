"""直播间截流引擎：按关键词搜直播间、按链接解析直播间、进房抓弹幕。

对应挖客云的两条链路：
- 关键词采集 → /aweme/v1/web/live/search/（挖客云用 a_bogus 直连；这里改成在登录态
  页面里放真请求，签名与指纹交给站点自己算，等价于它的「接口模式」，不碰算法）
- 弹幕采集 → 隐藏页面 + WebSocket 帧（挖客云用 Electron CDP；这里用 Playwright 原生
  的 websocket 事件，拿到帧就丢给 live_barrage 解析）

代理永远跟随账号：所有上下文都用 browser_service.proxy_for(account.id)。
"""
from __future__ import annotations

import json
import math
import time
from typing import Callable, Dict, Iterable, List, Optional, Sequence
from urllib.parse import quote


from . import live_barrage
from .browser import _playwright_cookies
from .frame_bus import attach as attach_frame

SEARCH_URL = "https://www.douyin.com/search/{}?type=live"
LIVE_SEARCH_API = "/aweme/v1/web/live/search/"
# 发搜索请求用的「落脚页」：必须是 douyin.com 同源（才会带上登录 Cookie），
# 但不能是首页——首页 SPA 启动期主线程被占满，evaluate 会挂几十秒甚至不返回。
# robots.txt 是最轻的同源文档，实测可用。
SEARCH_ORIGIN_URL = "https://www.douyin.com/robots.txt"
HOME_URL = "https://www.douyin.com/"
# 在登录态页面里用 XHR 直接打直播搜索接口（同源、自动带 Cookie）。
# fetch 会被站点的包装函数接管（实测会把 evaluate 挂死），XHR 不受影响；
# 实测这条请求不需要 a_bogus 也能拿到 data。
SEARCH_XHR_JS = """
async (params) => {
  const query = Object.keys(params)
    .map((key) => key + '=' + encodeURIComponent(params[key]))
    .join('&');
  return await new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open('GET', '/aweme/v1/web/live/search/?' + query, true);
    xhr.timeout = 9000;
    // 不要截断：大词（如「美甲」）一页回包能到 500KB+，截断后 JSON 解析必失败
    xhr.onload = () => resolve({ ok: true, status: xhr.status, text: xhr.responseText });
    xhr.onerror = () => resolve({ ok: false, status: -1, text: '' });
    xhr.ontimeout = () => resolve({ ok: false, status: -2, text: '' });
    xhr.send();
  });
}
"""


def room_live_url(room: Dict[str, object]) -> str:
    """直播间可打开的地址：有 web_rid 走桌面房间，否则用 reflow 跳一次（会落到真实房间）。"""
    web_rid = str(room.get("web_rid") or "").strip()
    if web_rid.isdigit():
        return LIVE_ROOM_URL.format(web_rid)
    room_id = str(room.get("douyin_room_id") or room.get("room_id") or "").strip()
    sec_uid = str(room.get("anchor_sec_uid") or "").strip()
    if not room_id:
        return ""
    return REFLOW_URL.format(room_id=room_id, sec_uid=sec_uid)


PROFILE_XHR_JS = """
async (url) => {
  return await new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open('GET', url, true);
    xhr.timeout = 12000;
    xhr.onload = () => resolve({ ok: true, status: xhr.status, text: xhr.responseText });
    xhr.onerror = () => resolve({ ok: false, status: -1, text: '' });
    xhr.ontimeout = () => resolve({ ok: false, status: -2, text: '' });
    xhr.send();
  });
}
"""

# 补资料可选接口：实测 www 与 www-hj 返回同一份数据，客户端接口作为备选
PROFILE_APIS = {
    "www": "https://www.douyin.com",
    "hj": "https://www-hj.douyin.com",
}
PROFILE_API_ORIGINS = {
    "www": "https://www.douyin.com/robots.txt",
    "hj": "https://www-hj.douyin.com/robots.txt",
}


def profile_api_url(sec_uid: str, api: str = "www") -> str:
    """按选定接口拼资料 URL；客户端接口返回绝对地址。"""
    if api == "client":
        return (
            "https://imdesktop.douyin.com/aweme/v1/web/user/profile/other/?aid=339757"
            "&device_id=7184690798967999755&version_name=1.0.0&device_platform=win32"
            "&sec_user_id=" + quote(str(sec_uid), safe="")
        )
    origin = PROFILE_APIS.get(api, PROFILE_APIS["www"])
    return (
        origin + "/aweme/v1/web/user/profile/other/?device_platform=webapp&aid=6383"
        "&channel=channel_pc_web&publish_video_strategy_type=2&source=channel_pc_web"
        "&sec_user_id=" + quote(str(sec_uid), safe="")
        + "&personal_center_strategy=1&profile_other_record_enable=1"
    )

GENDER_LABELS = {1: "男", 2: "女"}

# city/province 大多数用户是隐藏的，但 store_region 每个号都有（省份码），
# 用它兜底「地区」：有城市就显示城市+区，没有就显示省份。
STORE_REGION_LABELS = {
    "cn-bj": "北京", "cn-tj": "天津", "cn-he": "河北", "cn-sx": "山西",
    "cn-nm": "内蒙古", "cn-ln": "辽宁", "cn-jl": "吉林", "cn-hl": "黑龙江",
    "cn-sh": "上海", "cn-js": "江苏", "cn-zj": "浙江", "cn-ah": "安徽",
    "cn-fj": "福建", "cn-jx": "江西", "cn-sd": "山东", "cn-ha": "河南",
    "cn-hb": "湖北", "cn-hn": "湖南", "cn-gd": "广东", "cn-gx": "广西",
    "cn-hi": "海南", "cn-cq": "重庆", "cn-sc": "四川", "cn-gz": "贵州",
    "cn-yn": "云南", "cn-xz": "西藏", "cn-sn": "陕西", "cn-gs": "甘肃",
    "cn-qh": "青海", "cn-nx": "宁夏", "cn-xj": "新疆", "cn-tw": "台湾",
    "cn-hk": "香港", "cn-mo": "澳门",
}


def region_from_user(user: Dict[str, object]) -> str:
    """取「地区」：只要省级就够。

    顺序：主页 province → store_region 省份码 → 主页 city（最后兜底）。
    抖音大多数用户把 city/province 隐藏了，store_region 才是稳定可用的那个。
    """
    province = str(user.get("province") or "").strip()
    if province:
        return province
    mapped = STORE_REGION_LABELS.get(str(user.get("store_region") or "").lower(), "")
    if mapped:
        return mapped
    return str(user.get("city") or "").strip()


def live_search_params(keyword: str, offset: int = 0, count: int = 15) -> Dict[str, object]:
    """直播搜索接口参数（对齐挖客云 buildSearchProtocolQuery 的直播分支）。"""
    return {
        "keyword": str(keyword or ""),
        "search_channel": "aweme_live",
        "enable_history": "1",
        "sort_type": "0",
        "publish_time": "0",
        "filter_duration": "0",
        "content_type": "1",
        "is_filter_search": "0",
        "search_source": "tab_search",
        "query_correct_type": "1",
        "need_filter_settings": "0",
        "list_type": "multi",
        "offset": str(max(0, int(offset))),
        "count": str(max(1, int(count))),
        "device_platform": "webapp",
        "aid": "6383",
        "channel": "channel_pc_web",
        "pc_client_type": "1",
        "version_code": "190500",
        "version_name": "19.5.0",
        "cookie_enabled": "true",
        "screen_width": "1920",
        "screen_height": "1080",
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "browser_name": "Chrome",
        "browser_version": "143.0.0.0",
        "browser_online": "true",
        "engine_name": "Blink",
        "engine_version": "143.0.0.0",
        "os_name": "Windows",
        "os_version": "10",
        "platform": "PC",
    }
LIVE_ROOM_URL = "https://live.douyin.com/{}"
# 搜索接口给的是 19 位 room_id，桌面房间号（web_rid）得靠 reflow 跳一次才拿得到；
# 直接拼 live.douyin.com/{19位} 会落到直播首页，弹幕一条都不会有。
REFLOW_URL = (
    "https://webcast.amemv.com/webcast/reflow/{room_id}"
    "?type_id=0&room_id={room_id}&sec_uid={sec_uid}&app_id=1128"
)
# 直播间页面里的「正在直播」判据
SNAPSHOT_SCRIPT = """
() => {
  const text = document.body ? (document.body.innerText || '') : '';
  const render = document.getElementById('RENDER_DATA');
  let renderText = '';
  if (render) {
    try { renderText = decodeURIComponent(render.textContent || ''); } catch (e) { renderText = render.textContent || ''; }
  }
  const video = document.querySelector('video');
  return { bodyText: text.slice(0, 4000), render: renderText.slice(0, 60000),
           hasVideo: !!(video && !video.paused), url: location.href };
}
"""


def _sleep(stop, seconds: float, step: float = 0.2) -> bool:
    """可中断等待；返回 True 表示被停止。"""
    deadline = time.time() + max(0.0, seconds)
    while time.time() < deadline:
        if stop is not None and stop.is_set():
            return True
        time.sleep(min(step, max(0.0, deadline - time.time())))
    return stop is not None and stop.is_set()


def _list_from_payload(payload: object) -> List[Dict[str, object]]:
    """接口返回里的列表：data / aweme_list / business_data 三种都认。"""
    if not isinstance(payload, dict):
        return []
    for key in ("data", "aweme_list"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    business = payload.get("business_data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (TypeError, ValueError):
            business = None
    if isinstance(business, list):
        return [item for item in business if isinstance(item, dict)]
    if isinstance(business, dict):
        for key in ("data", "aweme_list"):
            value = business.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _first_url(node: object) -> str:
    if isinstance(node, dict):
        urls = node.get("url_list")
        if isinstance(urls, list) and urls:
            return str(urls[0] or "")
    return ""


def room_from_item(item: Dict[str, object], keyword: str = "") -> Optional[Dict[str, object]]:
    """把接口里的一条直播数据归一成直播间记录（字段对齐挖客云 parseLiveRoomsFromRaw）。"""
    node = item.get("lives") or item.get("live_info") or item.get("room_info") or item.get("room") or item
    if not isinstance(node, dict):
        return None
    raw: Dict[str, object] = {}
    rawdata = node.get("rawdata")
    if isinstance(rawdata, str):
        try:
            parsed = json.loads(rawdata)
            raw = parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            raw = {}
    elif isinstance(rawdata, dict):
        raw = rawdata

    owner = node.get("author") or raw.get("owner") or item.get("author") or {}
    owner = owner if isinstance(owner, dict) else {}
    room_id = (
        node.get("room_id") or node.get("id_str") or raw.get("id_str") or raw.get("room_id")
        or item.get("room_id") or ""
    )
    web_rid = str(owner.get("web_rid") or "")
    if not web_rid and not room_id:
        return None

    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}

    def _int_of(*candidates) -> int:
        for candidate in candidates:
            try:
                if candidate not in (None, ""):
                    return int(str(candidate).replace(",", ""))
            except (TypeError, ValueError):
                continue
        return 0

    # 在线人数优先取 user_count（本场在线），累计观看取 stats.total_user；
    # 早期版本把 total_user 当在线用，数字会虚高。
    user_count = _int_of(
        raw.get("user_count"),
        node.get("user_count"),
        (node.get("stats") or {}).get("user_count_str") if isinstance(node.get("stats"), dict) else None,
        stats.get("user_count_str"),
    )
    total_user = _int_of(stats.get("total_user"), stats.get("total_user_str")) or user_count
    like_count = _int_of(raw.get("like_count"), node.get("like_count"))
    start_time = _int_of(raw.get("create_time"), node.get("create_time"))
    owner_signature = str(owner.get("signature") or "")
    verify = str(owner.get("custom_verify") or owner.get("enterprise_verify_reason")
                 or owner.get("verify_info") or "")

    title = str(raw.get("title") or node.get("title") or item.get("title") or "")
    cover = _first_url(raw.get("cover")) or _first_url(node.get("room_cover")) or _first_url(node.get("cover"))
    avatar = _first_url(owner.get("avatar_thumb")) or _first_url(owner.get("avatar_medium"))

    return {
        "room_id": str(web_rid or room_id),
        "web_rid": web_rid,
        "douyin_room_id": str(room_id or ""),
        "title": title,
        "anchor_name": str(owner.get("nickname") or ""),
        "anchor_sec_uid": str(owner.get("sec_uid") or ""),
        "anchor_avatar": avatar,
        "anchor_uid": str(owner.get("id") or owner.get("uid") or ""),
        "anchor_short_id": str(owner.get("short_id") or ""),
        "anchor_signature": owner_signature,
        "anchor_verify": verify,
        "cover": cover,
        "user_count": user_count,
        "total_user": total_user,
        "like_count": like_count,
        "start_time": start_time,
        "keyword": str(keyword or ""),
    }


def rooms_from_payloads(payloads: Iterable[object], keyword: str = "") -> List[Dict[str, object]]:
    rooms: List[Dict[str, object]] = []
    seen = set()
    for payload in payloads:
        for item in _list_from_payload(payload):
            room = room_from_item(item, keyword)
            if not room:
                continue
            key = str(room.get("room_id") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            rooms.append(room)
    return rooms


# 页面上出现这些词就认为还卡在验证里
VERIFY_WORDS = ("验证码", "滑块", "安全验证", "访问过于频繁", "完成验证", "请完成下列验证", "拖动滑块")


def page_needs_verification(body_text: str) -> bool:
    text = str(body_text or "")
    return any(word in text for word in VERIFY_WORDS)


def search_block_reason(payloads) -> str:
    """搜索接口没给数据时，翻译成操作员能看懂的原因。

    实测返回里带 search_nil_info.search_nil_type = verify_check 就是风控要验证；
    一条响应都没抓到，说明页面压根没发请求（多半是登录态失效）。
    """
    nil_types = set()
    status_codes = set()
    for payload in payloads or []:
        if not isinstance(payload, dict):
            continue
        info = payload.get("search_nil_info")
        if isinstance(info, dict):
            kind = info.get("search_nil_type")
            if kind:
                nil_types.add(str(kind))
        code = payload.get("status_code")
        if code is not None:
            status_codes.add(code)
    if "verify_check" in nil_types:
        return "搜索被风控拦截（verify_check）：请到账号管理用可见窗口完成验证后再采"
    if not payloads:
        return "搜索页没有发出直播搜索请求：请在账号管理校验该账号网页登录态后再采"
    if status_codes - {0}:
        return "搜索接口返回异常：status_code={}".format(
            "/".join(str(code) for code in sorted(status_codes))
        )
    return "搜索接口没有返回直播间：换个关键词再试，或该账号当前被限流"



class LiveEngine:
    """无头浏览器：搜直播间 / 解析链接 / 抓弹幕。"""

    def __init__(self, browser_service, log: Optional[Callable[[str], None]] = None) -> None:
        self._browser = browser_service
        self._log = log or (lambda _message: None)

    # ---------------------------------------------------------------- 浏览器
    def _context(self, playwright, account, headless: bool = True, storage_state=None, offscreen: bool = False):
        proxy = ""
        try:
            proxy = self._browser.proxy_for(account.id)
        except Exception as error:  # noqa: BLE001 - 代理配置坏了要能看见原因
            raise RuntimeError("代理不可用：{}".format(str(error).splitlines()[0][:120]))
        self._log("账号「{}」使用{}（代理 {}）".format(
            account.nickname or account.display_name or account.id[:8],
            "无头浏览器" if headless else "可见浏览器",
            proxy or "直连",
        ))
        # 登录态必须带上：profile 里没登录时，搜索页不会发直播搜索请求，
        # 表现就是「关键词一个都采不到」。
        # 监控窗口虽然必须是「可见」态（无头收不到弹幕），但放到屏幕外，
        # 免得一开监控任务栏就多出一排浏览器窗口。
        extra_args = ["--window-position=-32000,-32000", "--window-size=900,700"] if (not headless and offscreen) else None
        # 上次被强杀会留下 Singleton* 锁，再次打开同一 profile 就报
        # 「Target page, context or browser has been closed」；开之前先清锁。
        try:
            resolver = getattr(self._browser, "_persistent_profile_dir", None)
            profile_dir = resolver(account.id) if callable(resolver) else None
            for name in ("SingletonLock", "SingletonCookie", "SingletonSocket",
                         "DevToolsActivePort", "lockfile"):
                if profile_dir is None:
                    break
                target = profile_dir / name
                if target.exists():
                    target.unlink()
        except Exception:  # noqa: BLE001 - 清锁失败不影响启动
            pass
        try:
            result = self._browser._new_persistent_context(
                playwright, self._browser.browser_executable(),
                storage_state, account.id, proxy=proxy, extra_args=extra_args,
            )
        except Exception as error:  # noqa: BLE001 - 翻译成用户能看懂的话
            detail = str(error)
            if "has been closed" in detail or "Target page" in detail:
                raise RuntimeError(
                    "浏览器被关闭或账号窗口被其它任务占用，请关闭其它浏览器窗口后重试"
                    "（同一账号不能同时开两个窗口）"
                ) from error
            raise
        context = result[0] if isinstance(result, tuple) else result
        # profile 里的旧会话常常是「服务端已失效、本地还没过期」：
        # _new_persistent_context 只在未登录时才种 Cookie，于是页面实际是登出状态，
        # 直播搜索直接返回 verify_check。这里用库里的会话强制覆盖一次，保证真登录。
        cookies = (storage_state or {}).get("cookies") if isinstance(storage_state, dict) else None
        if cookies:
            try:
                context.add_cookies(_playwright_cookies(cookies))
                self._log("已用数据库会话覆盖浏览器 Cookie（{} 条）".format(len(cookies)))
            except Exception as error:  # noqa: BLE001 - 种不进去就按 profile 原样跑
                self._log("Cookie 覆盖失败（{}），按浏览器已有会话继续".format(
                    str(error).splitlines()[0][:60]))
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_viewport_size({"width": 1680, "height": 960})
        except Exception:  # noqa: BLE001 - 视口设置失败不影响采集
            pass
        return context

    # ---------------------------------------------------------------- 搜索
    def search_rooms(
        self,
        playwright,
        account,
        keyword: str,
        limit: int = 50,
        stop=None,
        progress: Optional[Callable[[str], None]] = None,
        storage_state=None,
    ) -> List[Dict[str, object]]:
        """按关键词搜直播间：登录态页面里 XHR 直连直播搜索接口，按 offset 翻页。"""
        say = progress or (lambda _message: None)
        context = self._context(playwright, account, storage_state=storage_state)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            say("搜索直播间：{}".format(keyword))
            try:
                page.goto(SEARCH_ORIGIN_URL, wait_until="domcontentloaded", timeout=30000)
            except Exception as error:  # noqa: BLE001 - 轻量页打不开再退回首页
                say("轻量页打开失败（{}），改用首页".format(str(error).splitlines()[0][:60]))
                page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
                try:
                    page.wait_for_load_state("load", timeout=30000)
                except Exception:  # noqa: BLE001
                    pass
                if _sleep(stop, 2.5):
                    return []

            payloads: List[object] = []
            rooms: List[Dict[str, object]] = []
            seen = set()
            offset = 0
            page_size = 15
            # 上限放到 34 页（约 500 个）——界面上「每关键词」现在可选到 500，
            # 这里还卡 8 页就等于骗人。
            max_pages = max(1, min(34, int(math.ceil(float(limit) / page_size)) + 1))
            for _page in range(max_pages):
                if stop is not None and stop.is_set():
                    break
                params = live_search_params(keyword, offset, page_size)
                payload = self._request_search_page(
                    page, params, keyword, offset, stop, say, playwright, account, storage_state
                )
                payloads.append(payload)
                for room in rooms_from_payloads([payload], keyword):
                    key = str(room.get("room_id") or "")
                    if key and key not in seen:
                        seen.add(key)
                        rooms.append(room)
                if len(rooms) >= limit:
                    break
                # 第一页常常是 first_flush（data 为空但 has_more=1）；即使 has_more=0，
                # 只要还没拿到任何房间，也往前翻一页再判死。
                if not payload.get("has_more") and (rooms or offset >= page_size):
                    break
                offset += page_size
                if _sleep(stop, 0.35):
                    break

            if not rooms:
                reason = search_block_reason(payloads)
                say("关键词「{}」没拿到直播间：{}".format(keyword, reason))
                raise RuntimeError(reason)
            say("关键词「{}」拿到 {} 个直播间".format(keyword, len(rooms)))
            return rooms[:limit]
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass

    def fetch_user_profiles(
        self,
        playwright,
        account,
        sec_uids: Sequence[str],
        stop=None,
        progress: Optional[Callable[[str], None]] = None,
        storage_state=None,
        api: str = "www",
    ) -> Dict[str, Dict[str, object]]:
        """按 secUid 拉公开资料（昵称/抖音号/UID/地区/性别/简介）。

        走同一个账号的登录态页面，接口用 /aweme/v1/web/user/profile/other/；
        失败的用户直接跳过，不影响其它人。
        """
        say = progress or (lambda _message: None)
        wanted = [str(item) for item in sec_uids if str(item or "").strip()]
        if not wanted:
            return {}
        out: Dict[str, Dict[str, object]] = {}
        context = self._context(playwright, account, storage_state=storage_state)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(
                    PROFILE_API_ORIGINS.get(api, SEARCH_ORIGIN_URL),
                    wait_until="domcontentloaded", timeout=30000,
                )
            except Exception:  # noqa: BLE001 - 落脚页打不开也继续试
                pass
            for index, sec_uid in enumerate(wanted, start=1):
                if stop is not None and stop.is_set():
                    break
                try:
                    result = page.evaluate(PROFILE_XHR_JS, profile_api_url(sec_uid, api))
                except Exception as error:  # noqa: BLE001
                    say("资料 {} 请求失败：{}".format(sec_uid[:12], str(error).splitlines()[0][:60]))
                    continue
                if not result or not result.get("ok"):
                    say("资料 {} 无响应".format(sec_uid[:12]))
                    continue
                try:
                    payload = json.loads(result.get("text") or "{}")
                except ValueError:
                    say("资料 {} 返回非 JSON（可能被风控）".format(sec_uid[:12]))
                    continue
                code = payload.get("status_code") if isinstance(payload, dict) else None
                user = payload.get("user") if isinstance(payload, dict) else None
                if not isinstance(user, dict):
                    if code not in (0, None):
                        # status=2 这类是抖音侧「查不到这个人」（注销/受限/非个人号），补不了
                        say("资料 {} 不可用（status={}）".format(sec_uid[:12], code))
                    else:
                        say("资料 {} 没有 user 字段".format(sec_uid[:12]))
                    continue
                region = region_from_user(user)
                out[sec_uid] = {
                    "nickname": str(user.get("nickname") or ""),
                    "gender": GENDER_LABELS.get(int(user.get("gender") or 0), ""),
                    "age": int(user.get("age") or 0),
                    # 注意：资料接口没有 ip_location，「地区」是主页填写的城市，不是 IP 属地
                    "region": region,
                    "signature": str(user.get("signature") or ""),
                    "display_id": str(user.get("unique_id") or ""),
                    "uid": str(user.get("uid") or ""),
                }
                if index % 10 == 0:
                    say("资料补全进度 {}/{}".format(index, len(wanted)))
                _sleep(stop, 0.6)
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass
        return out

    def _probe_search(self, page, keyword: str):
        """真发一次小请求判断风控是否解除；返回 (是否通过, 状态)。"""
        try:
            result = page.evaluate(SEARCH_XHR_JS, live_search_params(keyword, 0, 5))
        except Exception:  # noqa: BLE001 - 页面刷新中/上下文失效
            return False, "probe-error"
        if not result or not result.get("ok"):
            return False, "no-response"
        text = str(result.get("text") or "")
        if not text.strip():
            return False, "empty"
        if text.lstrip()[:1] == "<":
            return False, "html"
        try:
            payload = json.loads(text)
        except ValueError:
            return False, "json-parse"
        info = payload.get("search_nil_info") if isinstance(payload, dict) else None
        if isinstance(info, dict) and str(info.get("search_nil_type") or "") == "verify_check":
            return False, "verify"
        code = payload.get("status_code") if isinstance(payload, dict) else None
        if code not in (0, None):
            return False, "status_{}".format(code)
        return True, "ok"

    def _request_search_page(
        self,
        page,
        params,
        keyword: str,
        offset: int,
        stop,
        say: Callable[[str], None],
        playwright=None,
        account=None,
        storage_state=None,
    ) -> Dict[str, object]:
        """发一页搜索请求；返回解析好的 JSON。

        实测会遇到两种突发：风控页（HTML）和直接超时。这里按 0 → 4 → 10 秒退避重试，
        连续拿到 HTML 时开可见窗口让操作员过验证，再试最后一轮；仍失败才报错，
        并把状态码和回包开头带上，避免只看到一句「不是 JSON」。
        """
        last_status = None
        last_snippet = ""
        last_error = ""
        for attempt, wait_seconds in enumerate((0.0, 4.0, 10.0)):
            if wait_seconds and _sleep(stop, wait_seconds):
                break
            try:
                result = page.evaluate(SEARCH_XHR_JS, params)
            except Exception as error:  # noqa: BLE001 - 页面重载/上下文失效
                last_error = str(error).splitlines()[0][:120]
                continue
            last_status = (result or {}).get("status")
            text = str((result or {}).get("text") or "")
            if not result or not result.get("ok") or not text:
                last_error = "status={}".format(last_status)
                continue
            stripped = text.lstrip()
            if stripped[:1] == "<":
                # HTML：风控页/验证页/登录墙
                last_snippet = stripped[:160].replace("\n", " ")
                page_needs_verify = page_needs_verification(stripped[:4000])
                say("关键词「{}」第 {} 次返回 HTML（status={}），{}".format(
                    keyword, attempt + 1, last_status,
                    "疑似验证页" if page_needs_verify else "疑似风控页",
                ))
                if page_needs_verify and playwright is not None and account is not None and attempt >= 1:
                    if self.resolve_verification(
                        playwright, account, keyword, stop, say,
                        storage_state=storage_state, timeout=150.0,
                    ):
                        continue
                continue
            try:
                return json.loads(text)
            except ValueError:
                last_snippet = text[:160].replace("\n", " ")
                last_error = "json-parse"
                continue
        reason = "搜索接口没有返回可用数据（status={}）".format(last_status)
        if last_snippet:
            reason += "；回包开头：{}".format(last_snippet[:120])
        elif last_error:
            reason += "；{}".format(last_error)
        say("关键词「{}」offset={} 失败：{}".format(keyword, offset, reason))
        raise RuntimeError(reason)

    def resolve_verification(
        self,
        playwright,
        account,
        keyword: str,
        stop=None,
        progress: Optional[Callable[[str], None]] = None,
        storage_state=None,
        timeout: float = 180.0,
    ) -> bool:
        """弹出可见窗口让操作员过验证，过了返回 True。

        抖音搜索命中 verify_check 时无头环境基本过不去，必须给一个真窗口；
        验证通过后 cookie 写在账号 profile 里，后续无头请求才恢复正常。
        """
        say = progress or (lambda _message: None)
        say("搜索被风控拦截：已打开可见窗口。若窗口里有验证码请完成它；"
            "若窗口里没有验证码（说明是 IP 级拦截），约 10 秒后会自动放弃并提示换 IP。"
            "（最长等待 {} 秒）".format(int(timeout)))
        context = self._context(
            playwright, account, headless=False, storage_state=storage_state
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(SEARCH_URL.format(keyword), wait_until="domcontentloaded", timeout=45000)
            except Exception as error:  # noqa: BLE001 - 跳转失败也继续等，窗口已经开着
                say("可见窗口打开搜索页失败：{}".format(str(error).splitlines()[0][:80]))
            # 先用项目现成的滑块自动验证试一把（系统设置里「自动验证」开着才生效），
            # 过了就不用等人工；点选/短信类它处理不了，会自己回退到下面的人工等待。
            solver = getattr(self._browser, "_try_auto_solve", None)
            if callable(solver):
                try:
                    if solver(page, say, "直播搜索", stop):
                        say("自动验证通过，继续采集")
                        if _sleep(stop, 1.5):
                            return False
                        return True
                except Exception as error:  # noqa: BLE001 - 自动验证异常不影响人工兜底
                    say("自动验证异常：{}".format(str(error).splitlines()[0][:80]))
            # 探针必须在一个轻量页上跑：搜索页是重量级 SPA，被风控时主线程卡死，
            # 在它上面 evaluate 会一直不返回，表现就是“日志之后啥也没干”。
            probe_page = None
            try:
                probe_page = context.new_page()
                probe_page.goto(SEARCH_ORIGIN_URL, wait_until="domcontentloaded", timeout=20000)
            except Exception as error:  # noqa: BLE001 - 探针页开不出来就退回用可见页
                say("探针页打开失败（{}），改用搜索页探测".format(
                    str(error).splitlines()[0][:60]))
                probe_page = page
            # 判定「验证过了」不能只看页面有没有“验证码”几个字：
            # 被风控时搜索页往往是空壳，正文很短、也没有验证码字样，
            # 之前就是这里误判成「已通过」，重新采集又立刻 verify_check。
            # 唯一可信的判据是：真发一次搜索请求，接口是否还给 verify_check。
            deadline = time.time() + max(30.0, float(timeout))
            last_state = ""
            probes = 0
            silent_ip_block = 0
            while time.time() < deadline:
                if stop is not None and stop.is_set():
                    return False
                ok, state = self._probe_search(probe_page, keyword)
                last_state = state
                probes += 1
                if ok:
                    say("验证已通过（接口已恢复正常），继续采集")
                    if _sleep(stop, 1.0):
                        return False
                    return True
                # 页面上根本没有可点的验证码：这就是 IP 级拦截，等待没用
                has_captcha = False
                try:
                    body = page.evaluate(
                        "() => document.body ? document.body.innerText.slice(0, 2000) : ''"
                    )
                    has_captcha = page_needs_verification(str(body))
                except Exception:  # noqa: BLE001
                    has_captcha = False
                if not has_captcha:
                    silent_ip_block += 1
                else:
                    silent_ip_block = 0
                if probes % 3 == 0:
                    say("验证中…（第 {} 次探测：{}）".format(
                        probes, "接口仍拦截" if state == "verify" else state))
                # 连续 3 次（约 9 秒）既没验证码、接口也不恢复 → 判定 IP 级风控，早点退出
                if silent_ip_block >= 3:
                    say("页面上没有可操作的验证码，接口也不放行：这是出口 IP 被风控，"
                        "等待无用。请换代理 IP，或隔一段时间再采。")
                    return False
                _sleep(stop, 3.0)
            if last_state == "verify":
                say("等待超时：接口仍返回 verify_check。这是出口 IP 级风控，"
                    "换代理 IP 或隔一段时间再采，或手动在窗口里把搜索做一次")
            else:
                say("等待验证超时（{}），本次跳过这个关键词".format(last_state or "无响应"))
            return False

        finally:
            try:
                if probe_page is not None and probe_page is not page:
                    probe_page.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 解析链接
    def parse_room(
        self,
        playwright,
        account,
        url: str,
        stop=None,
        storage_state=None,
    ) -> Dict[str, object]:
        """打开链接解析主播/房间号；下播或不存在时返回 {"error": 原因}。"""
        target = live_barrage.normalize_room_url(url)
        if not target:
            return {"error": "请输入有效的直播间链接"}
        web_rid = live_barrage.parse_web_rid(target)
        context = self._context(playwright, account, storage_state=storage_state)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(target, wait_until="domcontentloaded", timeout=45000)
            _sleep(stop, 1.5)
            snapshot: Dict[str, object] = {}
            try:
                snapshot = page.evaluate(SNAPSHOT_SCRIPT) or {}
            except Exception:  # noqa: BLE001
                snapshot = {}
            body = str(snapshot.get("bodyText") or "")
            render = str(snapshot.get("render") or "")
            room_id = live_barrage.extract_room_id_from_text(render)
            final_url = str(snapshot.get("url") or target)
            web_rid = web_rid or live_barrage.parse_web_rid(final_url)
            flags = {"webRid": web_rid, "hasVideo": bool(snapshot.get("hasVideo"))}
            if live_barrage.is_live_ended(body, room_id, flags):
                return {"error": "直播已结束或主播未开播", "webRid": web_rid, "liveEnded": True}
            title = ""
            first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
            if first_line:
                title = first_line[:80]
            return {
                "room_id": web_rid or room_id,
                "web_rid": web_rid,
                "douyin_room_id": room_id,
                "title": title,
                "anchor_name": "",
                "anchor_sec_uid": "",
                "anchor_avatar": "",
                "cover": "",
                "user_count": 0,
                "live_url": (LIVE_ROOM_URL.format(web_rid) if web_rid else target),
            }
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 弹幕
    def monitor_rooms(
        self,
        playwright,
        account,
        rooms: Sequence[Dict[str, object]],
        rules_for_room: Callable[[str], Dict[str, object]],
        on_event: Callable[[Dict[str, object], Dict[str, str]], None],
        on_status: Optional[Callable[[str, str, str], None]] = None,
        stop=None,
        progress: Optional[Callable[[str], None]] = None,
        storage_state=None,
        on_resolved: Optional[Callable[[str, str], None]] = None,
        max_parallel: int = 6,
        room_limit_seconds: float = 0,
    ) -> None:
        """盯直播间：一次最多同时开 max_parallel 个页面（默认 6），其余排队补位。

        房间一多就全开会把 CPU/内存吃满，机器直接卡死，所以必须限并发。
        """
        say = progress or (lambda _message: None)
        status = on_status or (lambda _room_id, _status, _note: None)
        resolved = on_resolved or (lambda _room_id, _web_rid: None)
        # 弹幕回调在页面事件线程里跑，拿不到闭包里的 status，挂到实例上给假弹幕判定用
        self._status_sink = status
        if not rooms:
            return
        # 弹幕必须可见窗口：实测无头模式下站点根本不建 webcast 的 IM 长连接，
        # 只有可见窗口才会收到 /webcast/im/push/v2 的帧。
        # offscreen=True：窗口移到屏幕外，任务栏不再多出一排浏览器。
        context = self._context(
            playwright, account, headless=False, storage_state=storage_state, offscreen=True
        )
        pending = [room for room in rooms if str(room.get("room_id") or "")]
        limit = max(1, int(max_parallel or 6))
        sessions: List[Dict[str, object]] = []

        def open_next() -> None:
            while pending and len(sessions) < limit and (stop is None or not stop.is_set()):
                room = pending.pop(0)
                session = self._start_room(
                    context, room, rules_for_room, on_event, status, say, resolved
                )
                if session:
                    sessions.append(session)

        try:
            if len(pending) > limit:
                say("共 {} 个直播间，同时监控 {} 个，其余排队".format(len(pending), limit))
            open_next()
            last_check = time.time()
            while sessions and (stop is None or not stop.is_set()):
                for session in list(sessions):
                    if session["ended"]:
                        sessions.remove(session)
                        continue
                    try:
                        session["page"].wait_for_timeout(250)
                    except Exception:  # noqa: BLE001 - 页面被关掉/崩溃
                        session["ended"] = True
                        sessions.remove(session)
                        status(str(session["room_id"]), "error", "页面已关闭")
                if sessions:
                    # 实况大屏：给主房间开实时屏幕流（页面换了会自动重开）
                    attach_frame("live", sessions[0].get("page"))
                if stop is not None and stop.is_set():
                    break
                if time.time() - last_check >= 15:
                    last_check = time.time()
                    for session in list(sessions):
                        if stop is not None and stop.is_set():
                            break
                        # 到时换人：每个房间盯满设定分钟数就让位给排队的
                        if room_limit_seconds and (
                            time.time() - float(session.get("started_at") or time.time())
                            >= room_limit_seconds
                        ):
                            session["ended"] = True
                            status(
                                str(session["room_id"]), "stopped",
                                "监控满 {:.0f} 分钟，切换下一个".format(room_limit_seconds / 60.0),
                            )
                            continue
                        self._check_room_alive(session, status)
                        self._reconnect_if_silent(session, status, say)
                    say("监控中 {} 个直播间，累计事件 {} 条".format(
                        len(sessions), sum(int(item["events"]) for item in sessions)
                    ))
                # 有房间退场就让排队的补进来
                if pending and len(sessions) < limit:
                    open_next()
            for session in sessions:
                status(str(session["room_id"]), "stopped", "监控已停止")
        finally:
            # 停止时直接关 context（一次搞定所有页面），
            # 逐页 close 在卡顿页面上一关就是几秒，用户会以为「点了没反应」。
            stopping = stop is not None and stop.is_set()
            if not stopping:
                for session in sessions:
                    try:
                        session["page"].close()
                    except Exception:  # noqa: BLE001
                        pass
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass

    def _start_room(
        self,
        context,
        room: Dict[str, object],
        rules_for_room: Callable[[str], Dict[str, object]],
        on_event: Callable[[Dict[str, object], Dict[str, str]], None],
        status: Callable[[str, str, str], None],
        say: Callable[[str], None],
        resolved: Callable[[str, str], None],
    ) -> Optional[Dict[str, object]]:
        """开一个直播间页面并挂上弹幕钩子；失败返回 None。"""
        room_id = str(room.get("room_id") or "")
        if not room_id:
            return None
        url = room_live_url(room)
        if not url:
            say("直播间 {} 缺少房间号，已跳过".format(room_id))
            status(room_id, "error", "缺少房间号，无法打开")
            return None
        try:
            page = context.new_page()
        except Exception as error:  # noqa: BLE001
            say("直播间 {} 开页面失败：{}".format(room_id, str(error)[:80]))
            status(room_id, "error", "开页面失败：{}".format(str(error).splitlines()[0][:60]))
            return None
        session: Dict[str, object] = {
            "room_id": room_id,
            "page": page,
            "frames": 0,
            "events": 0,
            "ended": False,
            "last_activity": time.time(),
            "reconnects": 0,
            "started_at": time.time(),
        }

        def on_ws(ws, session=session) -> None:
            def on_frame(packet) -> None:
                self._handle_frame(session, packet, rules_for_room, on_event)
            try:
                ws.on("framereceived", on_frame)
            except Exception:  # noqa: BLE001 - 老版本没有该事件就放弃这条连接
                pass

        page.on("websocket", on_ws)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            # reflow 会 302 到 live.douyin.com/{真实 web_rid}，把房间号补回库里
            final_url = str(page.url or "")
            real_rid = live_barrage.parse_web_rid(final_url)
            if real_rid and real_rid != str(room.get("web_rid") or ""):
                session["real_web_rid"] = real_rid
                resolved(room_id, real_rid)
        except Exception as error:  # noqa: BLE001
            say("直播间 {} 打开失败：{}".format(room_id, str(error)[:80]))
            status(room_id, "error", "打开失败：{}".format(str(error).splitlines()[0][:60]))
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
            return None
        status(room_id, "monitoring", "已开始监控")
        say("开始监控：{}".format(room.get("anchor_name") or room_id))
        return session

    # 假弹幕判定（对齐挖客云）：同一房间 30 秒窗口内
    #   无 secUid 的弹幕达到 16 条且占比 ≥70%  → 判定「假用户刷屏」，停掉该房间
    #   私密/匿名昵称达到 8 条                    → 停掉
    FAKE_SAMPLE_MIN = 16
    FAKE_NO_UID_RATIO = 0.7
    PRIVATE_BURST_LIMIT = 8
    FAKE_WINDOW_SECONDS = 30.0

    def _track_fake_users(
        self,
        session: Dict[str, object],
        events: Sequence[Dict[str, str]],
        status: Callable[[str, str, str], None],
    ) -> None:
        """统计无 secUid / 匿名弹幕，超阈值就停这个房间（返回前会把 session 标记 ended）。"""
        now = time.time()
        window = session.get("fake_window")
        if not isinstance(window, list):
            window = []
            session["fake_window"] = window
        window.extend(
            (now, bool(str(event.get("secUid") or "").strip()),
             str(event.get("nickname") or "") in ("未知", "未知用户"))
            for event in events if str(event.get("type") or "") == "chat"
        )
        window[:] = [item for item in window if now - item[0] <= self.FAKE_WINDOW_SECONDS]
        total = len(window)
        if total < self.FAKE_SAMPLE_MIN:
            return
        no_uid = sum(1 for _ts, has_uid, _unknown in window if not has_uid)
        private_like = sum(1 for _ts, _has_uid, unknown in window if unknown)
        room_id = str(session.get("room_id") or "")
        if private_like >= self.PRIVATE_BURST_LIMIT and private_like * 2 >= total:
            session["ended"] = True
            status(room_id, "ended", "弹幕多为私密/匿名用户（{} 条），已停止该房间".format(private_like))
            return
        if total >= self.FAKE_SAMPLE_MIN and no_uid / total >= self.FAKE_NO_UID_RATIO:
            session["ended"] = True
            status(room_id, "ended", "弹幕多为无 secUid 的假用户（{:.0f}%），已停止该房间".format(
                no_uid * 100.0 / total))

    # 多久没有任何帧就认为连接哑了（正常直播间几十秒内必有进场/礼物/弹幕）
    SILENT_RELOAD_SECONDS = 180.0
    MAX_RECONNECTS = 3

    def _reconnect_if_silent(
        self,
        session: Dict[str, object],
        status: Callable[[str, str, str], None],
        say: Callable[[str], None],
    ) -> None:
        """长时间收不到任何帧就重载页面：抖音长连接会静默断，页面不报错但不再推消息。"""
        if session.get("ended"):
            return
        silent_for = time.time() - float(session.get("last_activity") or time.time())
        if silent_for < self.SILENT_RELOAD_SECONDS:
            return
        reconnects = int(session.get("reconnects") or 0)
        room_id = str(session.get("room_id") or "")
        if reconnects >= self.MAX_RECONNECTS:
            session["ended"] = True
            status(room_id, "ended", "长时间无弹幕且重连 {} 次仍无效，已停止监控".format(reconnects))
            return
        session["reconnects"] = reconnects + 1
        session["last_activity"] = time.time()
        page = session.get("page")
        try:
            page.reload(wait_until="domcontentloaded", timeout=45000)
            say("直播间 {} 超过 {:.0f} 秒没有帧，已重连（第 {} 次）".format(
                room_id, self.SILENT_RELOAD_SECONDS, session["reconnects"]))
            status(room_id, "monitoring", "已自动重连（第 {} 次）".format(session["reconnects"]))
        except Exception as error:  # noqa: BLE001 - 重载失败就等下一轮
            say("直播间 {} 重连失败：{}".format(room_id, str(error).splitlines()[0][:80]))

    def _check_room_alive(self, session: Dict[str, object], status: Callable[[str, str, str], None]) -> None:
        page = session.get("page")
        try:
            snapshot = page.evaluate(SNAPSHOT_SCRIPT) or {}
        except Exception:  # noqa: BLE001
            return
        body = str(snapshot.get("bodyText") or "")
        flags = {"hasVideo": bool(snapshot.get("hasVideo")), "webRid": session.get("room_id")}
        if live_barrage.is_live_ended(body, "", flags):
            session["ended"] = True
            status(str(session["room_id"]), "ended", "直播已结束，监控停止")

    def _handle_frame(
        self,
        session: Dict[str, object],
        packet,
        rules_for_room: Callable[[str], Dict[str, object]],
        on_event: Callable[[Dict[str, object], Dict[str, str]], None],
    ) -> None:
        payload = packet if isinstance(packet, (bytes, bytearray)) else str(packet or "").encode("utf-8", "ignore")
        session["frames"] = int(session.get("frames") or 0) + 1
        session["last_activity"] = time.time()
        try:
            events = live_barrage.parse_ws_frame(bytes(payload))
        except Exception:  # noqa: BLE001 - 单帧解析失败不能打断监控
            return
        if not events:
            return
        # 重推的弹幕不在这里丢：入库时按「同一分钟」合并成一行并累加 repeat_count，
        # 否则界面上看不出「这条被平台推了几次」。
        session["events"] = int(session.get("events") or 0) + len(events)
        room = {"room_id": session.get("room_id")}
        rules = rules_for_room(str(session.get("room_id") or ""))
        for event in events:
            event["room_id"] = str(session.get("room_id") or "")
            event["matched"] = bool(best_effort_match(event, rules))
            on_event(room, event)
        # 假弹幕/私密风暴：同一房间统计到阈值就停（对齐挖客云）
        self._track_fake_users(session, events, getattr(self, "_status_sink", lambda *a: None))


def best_effort_match(event: Dict[str, str], rules: Dict[str, object]) -> bool:
    """规则匹配入口：live_rules 是纯函数，这里只做一层未来扩展的薄封装。"""
    from . import live_rules

    return live_rules.match(event, rules)
