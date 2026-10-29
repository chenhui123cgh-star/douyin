# 给 workbuddy 的提示词（浏览器环境改造：真实 Chrome + CDP + 隐藏窗口）

> 整段复制给 workbuddy。前提：项目在 `E:\抖鲸私信助手`，`python run_app.py` 能跑，本机装有 Chrome。

---

## 任务

把项目里所有浏览器动作从「Playwright 自己启动 Edge（无头/有头）」改为
**「启动本机真实 Chrome（每账号独立 user-data-dir）→ 用 Playwright `connect_over_cdp` 接管 → 注入指纹脚本 → 用 CDP 把窗口挪出屏幕」**。

这是原产品（挖客云）的真实做法，证据与完整设计见 `docs/浏览器指纹环境方案.md`（唯一方案，不要自行设计别的）。

## 硬性约束

1. **用本机 Chrome，不要用 Playwright 自带的 Chromium，也不要 headless**。
   `headless=True` 会被抖音识别；原产品是「有头 + 窗口挪出屏幕」。
2. **每账号一个固定 profile 目录**：
   `%LOCALAPPDATA%\抖鲸私信助手\chrome-profiles\<account_id>\`
   同一账号永远复用同一个目录，**不要**每次删/重建（会换指纹）。
3. **指纹必须按账号固定种子生成**（写进 `fingerprint.json`），两次运行结果必须完全一致。
4. 关闭时：关 context + **结束该 profile 对应的 chrome 进程**（不能只关页面）。
5. `interactive_login`（扫码）和 `visible_handoff`（验证码接管）必须让窗口**可见**（不要挪出屏幕）。
6. 不改 `accounts` 表结构、不动 `kauth*.py`、不改养号动作逻辑与回复判定链。
7. 每次改动后跑 `python -m unittest discover -s tests`，保持全绿（当前 286 条）。
8. 中文 commit，一次一个主题，推 `origin main`。

## 具体改法

### 1) 新增 `src/dyops/chrome_cdp.py`

```python
class ChromeCdpLauncher:
    def find_chrome(self) -> Path               # 注册表/常见安装路径/`where chrome`
    def profile_path(self, account_id) -> Path
    def fingerprint(self, account_id) -> dict   # 读/建 fingerprint.json
    def fingerprint_script(self, fp) -> str
    def launch(self, account_id, visible: bool) -> tuple   # (playwright, browser, context, page)
    def close(self, account_id) -> None
    def reset(self, account_id) -> None         # 删目录（重置环境）
```

`launch()` 流程：

1. `find_chrome()`，找不到 → 抛「请先安装 Chrome（https://www.google.cn/chrome/）」；
2. `subprocess.Popen([chrome, f"--user-data-dir={profile}", "--remote-debugging-port=0",
   "--no-first-run", "--no-default-browser-check", "--disable-backgrounding-occluded-windows",
   "--window-size=1440,900", "--window-position=-2400,-2400", "--mute-audio"], creationflags=CREATE_NO_WINDOW)`；
3. 轮询 `<profile>/DevToolsActivePort`（最多 20 秒）拿端口；
4. `sync_playwright().start()` → `chromium.connect_over_cdp(f"http://127.0.0.1:{port}")`；
5. `context = browser.contexts[0]`，`page = context.pages[0] or context.new_page()`；
6. `context.add_init_script(self.fingerprint_script(fp))`；
7. `visible=False` 时用 CDP 把窗口挪出屏幕：
   `cdp = context.new_cdp_session(page); w = cdp.send("Browser.getWindowForTarget"); cdp.send("Browser.setWindowBounds", {...})`。

### 2) 指纹脚本必须覆盖这些属性（对齐原产品 `dmhub-fingerprint-inject.js`）

`navigator.webdriver`、`platform`、`platformVersion`、`hardwareConcurrency`、`deviceMemory`、
`permissions.query`、`plugins`/`mimeTypes`/`enabledPlugin`、
`Intl.DateTimeFormat().resolvedOptions().timeZone`（Asia/Shanghai）、
`screen`（width/height/availWidth/colorDepth，要和窗口参数自洽）、
`WebGLRenderingContext.getParameter`（Intel vendor/renderer）、
`AudioBuffer.getChannelData`（按种子微扰）、
`queryLocalFonts`（固定字体列表或禁用）、
**`Element.getClientRects`（按种子 ±0.01 微扰 —— 原产品做了，是高级特征）**、
`window.chrome`。

**全部按 `fingerprint.json` 的种子生成，同账号每次运行必须完全一致。**

### 3) 替换 8 个启动点

| 文件 | 函数 | visible |
|---|---|---|
| `browser.py` | `interactive_login` | True |
| `browser.py` | 会话校验 | False |
| `browser.py` | 视频采集 | False |
| `browser.py` | 评论采集 | False |
| `browser.py` | 资料/头像批量 | False |
| `browser.py` | 人工验证 | True |
| `auto_reply_browser.py` | `_session()` | False |
| `nurture_browser.py` | `_session()` / `_page()` | False |
| `private_message_browser.py` | `__enter__` | False |
| `visible_handoff.py` | 验证码接管 | True（在当前窗口里做） |

现在的实现是 `chromium.launch(...)` + `_new_context(...)` 两段式；
改成 launcher 后没有独立 browser 可 close，关闭逻辑要改成「关 context + 杀该 profile 的 chrome 进程」。

### 4) 设置页

`ui_settings.py` 增加：Chrome 路径（可留空自动查找）、「隐藏窗口运行」（默认开）、
「重置该账号浏览器环境」按钮（删 profile 目录）。

## 验收（逐条实测并贴结果）

1. 同一账号连跑 3 轮自动养号：全程无验证码，且**看不到 Chrome 窗口**
2. 同一环境两次运行：`plugins.length`、WebGL vendor、`canvas.toDataURL()` 哈希、`getClientRects` 微扰完全一致
3. 关掉程序重开：不用重新扫码
4. 视频采集 50 条：无空壳页、无验证码
5. 自动回复跑 10 分钟：扫描正常
6. 删除账号：对应 chrome-profile 目录被清理
7. 5 个账号并发：内存 ≤ 3GB（每个 Chrome 约 400–600MB）

## 交付

- 代码 + 中文提交
- `docs/浏览器环境改造记录.md`：改了哪些文件、profile 结构、实测数据（含验收 1/2 的证据）
- 如果实测发现原产品文档里的属性清单有遗漏，补进去
