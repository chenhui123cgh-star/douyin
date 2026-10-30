"""每账号「设备档案」：把指纹从「一个屏幕尺寸」升级成一套自洽的真实设备。

为什么这么做（2026-10-30，对照 `E:\\迪迦抖音综合` 的实测）：

- 迪迦自带的浏览器是 Playwright 的 Chromium 143（`browsers/chromium-1200`），
  **和我们用的是同一个内核**，它也没有伪造 canvas / WebGL —— 它的 `cache/
  browser_params_cache.json` 只缓存了 `uifid` / `webid` / `cookie` / `msToken`
  这类**抖音自己的设备身份**。也就是说：迪迦的「指纹」= 真内核 + 不自曝 + 设备身份持久化。
- 但它只做到「别自曝」，没做「像一台具体电脑」。浏览器指纹里最容易一眼假的
  恰恰是元数据自相矛盾：UA 说 Google Chrome、`navigator.userAgentData` 却说
  Chromium；`navigator.plugins` 是 5 个、插件表却是空的；屏幕 1536×864 但
  `deviceMemory` 是 8。

本模块补的就是这一层「像一台具体电脑」，并且**刻意不碰任何影响渲染的项**：

| 维度 | 处理 | 原因 |
|---|---|---|
| UA / UA-CH 品牌 | **对齐成 Google Chrome 主版本** | 现在 UA 写 Chrome、UA-CH 写 Chromium，这一对本身就是破绽 |
| 屏幕 / 窗口 / DPR | 按账号固定（原有） | Playwright context 参数，天然自洽 |
| CPU 核数 / 内存 | 按账号固定（4/8/12/16、8/16） | 纯元数据，不影响渲染；多账号各像一台机器 |
| 语言 / 时区 | zh-CN + zh / Asia/Shanghai | 与 Accept-Language 响应头一致 |
| `window.chrome.runtime` | **补齐** | 真 Chrome 有、Chromium 没有，是当前唯一自曝项 |
| canvas / WebGL / Audio | **一律不动** | 滑块验证码就是 canvas 渲染的；噪声会让验证图和服务器对不上，实测直接卡死验证 |
"""

from __future__ import annotations

import json
from typing import Dict, Optional

# 真实 Chrome 在 Windows 上的 GREASE 品牌串（Chrome 143 实测：Not_A Brand v=24）
GREASE_BRAND = "Not_A Brand"
GREASE_VERSION = "24"


def chrome_brand_list(major: str) -> list:
    """真 Chrome 的 `navigator.userAgentData.brands` 形状。"""
    return [
        {"brand": "Google Chrome", "version": str(major)},
        {"brand": "Chromium", "version": str(major)},
        {"brand": GREASE_BRAND, "version": GREASE_VERSION},
    ]


def chrome_full_version_list(version: str, major: str) -> list:
    return [
        {"brand": "Google Chrome", "version": version},
        {"brand": "Chromium", "version": version},
        {"brand": GREASE_BRAND, "version": GREASE_VERSION + ".0.0.0"},
    ]


def sec_ch_ua_header(major: str) -> str:
    """`Sec-CH-UA` 请求头，和 JS 里的 brands 必须逐字对应。"""
    return '"Google Chrome";v="{m}", "Chromium";v="{m}", "{g}";v="{gv}"'.format(
        m=major, g=GREASE_BRAND, gv=GREASE_VERSION
    )


def extra_headers(profile: Dict[str, object]) -> Dict[str, str]:
    """该档案应带的所有请求头（与 JS 侧保持同一份数据）。"""
    major = str(profile.get("ua_major") or "")
    headers = {
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if major:
        headers.update(
            {
                "Sec-CH-UA": sec_ch_ua_header(major),
                "Sec-CH-UA-Mobile": "?0",
                "Sec-CH-UA-Platform": '"Windows"',
            }
        )
    return headers


def init_script(profile: Dict[str, object]) -> str:
    """按档案生成注入脚本。

    原则：**只补一致性与元数据，不动渲染相关的东西**。整段包在 try/catch 里，
    任何一步失败都不影响页面本身。
    """
    major = str(profile.get("ua_major") or "")
    version = str(profile.get("ua_version") or major)
    cores = int(profile.get("hardware_concurrency") or 0)
    memory = int(profile.get("device_memory") or 0)
    languages = profile.get("languages") or ["zh-CN", "zh"]
    brands = json.dumps(chrome_brand_list(major) if major else [], ensure_ascii=False)
    full = json.dumps(chrome_full_version_list(version, major) if major else [], ensure_ascii=False)
    langs = json.dumps(languages, ensure_ascii=False)
    return """
(function () {
  try {
    Object.defineProperty(navigator, 'webdriver', {get: () => false});
  } catch (e) {}
  try {
    var cores = %(cores)d;
    if (cores > 0) {
      Object.defineProperty(Navigator.prototype, 'hardwareConcurrency',
        {configurable: true, get: function () { return cores; }});
    }
  } catch (e) {}
  try {
    var memory = %(memory)d;
    if (memory > 0) {
      Object.defineProperty(Navigator.prototype, 'deviceMemory',
        {configurable: true, get: function () { return memory; }});
    }
  } catch (e) {}
  try {
    var langs = %(langs)s;
    Object.defineProperty(Navigator.prototype, 'languages',
      {configurable: true, get: function () { return langs.slice(); }});
    Object.defineProperty(Navigator.prototype, 'language',
      {configurable: true, get: function () { return langs[0]; }});
  } catch (e) {}
  try {
    // 真 Chrome 在普通页面上也有 window.chrome.runtime（只是没有 id），
    // 内核是 Chromium 时这里是 undefined —— 这是当前唯一一个必然自曝的点。
    window.chrome = window.chrome || {};
    if (!window.chrome.runtime) {
      window.chrome.runtime = {
        OnInstalledReason: {CHROME_UPDATE: 'chrome_update', INSTALL: 'install',
          SHARED_MODULE_UPDATE: 'shared_module_update', UPDATE: 'update'},
        OnRestartRequiredReason: {APP_UPDATE: 'app_update', OS_UPDATE: 'os_update',
          PERIODIC: 'periodic'},
        PlatformArch: {ARM: 'arm', ARM64: 'arm64', MIPS: 'mips', MIPS64: 'mips64',
          X86_32: 'x86-32', X86_64: 'x86-64'},
        PlatformOs: {ANDROID: 'android', CROS: 'cros', LINUX: 'linux', MAC: 'mac',
          OPENBSD: 'openbsd', WIN: 'win'},
        RequestUpdateCheckStatus: {NO_UPDATE: 'no_update', THROTTLED: 'throttled',
          UPDATE_AVAILABLE: 'update_available'},
        connect: function () { throw new Error('Could not establish connection. Receiving end does not exist.'); },
        sendMessage: function () { throw new Error('Could not establish connection. Receiving end does not exist.'); }
      };
    }
  } catch (e) {}
  try {
    if (navigator.userAgentData && %(brands)s.length) {
      var brands = %(brands)s;
      var fullList = %(full)s;
      var platform = 'Windows';
      var fake = {
        brands: brands.map(function (b) { return {brand: b.brand, version: b.version}; }),
        mobile: false,
        platform: platform,
        getHighEntropyValues: function (hints) {
          var wanted = hints || [];
          var result = {brands: brands.slice(), mobile: false, platform: platform};
          if (wanted.indexOf('architecture') >= 0) result.architecture = 'x64';
          if (wanted.indexOf('bitness') >= 0) result.bitness = '64';
          if (wanted.indexOf('fullVersionList') >= 0) result.fullVersionList = fullList.slice();
          if (wanted.indexOf('model') >= 0) result.model = '';
          if (wanted.indexOf('platformVersion') >= 0) result.platformVersion = '10.0.0';
          if (wanted.indexOf('uaFullVersion') >= 0) result.uaFullVersion = fullList[0].version;
          if (wanted.indexOf('wow64') >= 0) result.wow64 = false;
          return Promise.resolve(result);
        },
        toJSON: function () { return {brands: brands, mobile: false, platform: platform}; }
      };
      Object.defineProperty(Navigator.prototype, 'userAgentData',
        {configurable: true, get: function () { return fake; }});
    }
  } catch (e) {}
})();
""" % {
        "cores": cores,
        "memory": memory,
        "langs": langs,
        "brands": brands,
        "full": full,
    }


def audit_script(profile: Dict[str, object]) -> str:
    """读回当前页面的实际指纹，供真机体检比对。"""
    return """
(() => {
  const nav = navigator;
  let uad = null;
  try {
    uad = nav.userAgentData ? {
      brands: nav.userAgentData.brands,
      platform: nav.userAgentData.platform,
      mobile: nav.userAgentData.mobile,
    } : null;
  } catch (e) { uad = 'error'; }
  let webgl = null;
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl');
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    webgl = [gl.getParameter(ext.UNMASKED_VENDOR_WEBGL), gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)];
  } catch (e) { webgl = 'error'; }
  let canvasHash = null;
  try {
    const c = document.createElement('canvas');
    c.width = 120; c.height = 30;
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#f60'; ctx.fillRect(0, 0, 120, 30);
    ctx.fillStyle = '#069'; ctx.font = '13px sans-serif';
    ctx.fillText('dyops-fp', 4, 20);
    canvasHash = c.toDataURL().slice(-48);
  } catch (e) { canvasHash = 'error'; }
  return {
    user_agent: nav.userAgent,
    webdriver: nav.webdriver,
    platform: nav.platform,
    vendor: nav.vendor,
    languages: nav.languages,
    language: nav.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    hardware_concurrency: nav.hardwareConcurrency,
    device_memory: nav.deviceMemory,
    plugins: nav.plugins ? nav.plugins.length : -1,
    mime_types: nav.mimeTypes ? nav.mimeTypes.length : -1,
    screen: [screen.width, screen.height],
    viewport: [innerWidth, innerHeight],
    dpr: devicePixelRatio,
    user_agent_data: uad,
    webgl: webgl,
    canvas_tail: canvasHash,
    chrome_runtime: !!(window.chrome && window.chrome.runtime),
    chrome_keys: Object.keys(window.chrome || {}),
  };
})()
"""
