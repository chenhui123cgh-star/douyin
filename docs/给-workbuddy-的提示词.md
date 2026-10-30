# 给 workbuddy 的提示词（浏览器环境改造 · 已执行版）

> 项目在 `E:\抖鲸私信助手`，`python run_app.py` 能跑。
> 方案依据：`docs/浏览器指纹环境方案.md`。
>
> **2026-10-29 更正**：上一版提示词有三处会把人带沟里，已按实测改写：
> ① `playwright.chromium.executable_path` 在本项目（Playwright 1.48）指向未安装的
> `chromium-1140`；② 只去掉 `channel` 直接 `headless=True` 会报「Old Headless mode
> has been removed」；③ UA 应写成 `主版本.0.0.0`，不是完整版本号。
> 下面每条都标了执行状态。

---

## 任务

把浏览器层从「Playwright 启动系统 Edge + 每次新建临时 context」
改为「**随包完整 Chromium + 新无头 + 最小注入 + 每账号环境**」。

## 必须遵守的原则（两条参考软件实证 + 本项目实测）

1. **用完整 Chromium 二进制，不用 headless_shell**（✅ 已完成，且已随包）
   查找顺序：显式配置 → **`runtime/browser`（随包）** → `%LOCALAPPDATA%\ms-playwright\chromium-<rev>\`（本机缓存）
   → 系统 Chrome → 系统 Edge。取**最大 revision** 的 `chrome-win64\chrome.exe`（或旧命名 `chrome-win\`），
   排除 `chromium_headless_shell-*`。**不要**用 `playwright.chromium.executable_path`。
   **随包是硬需求**：本机缓存不等于用户机器上有，分发出去的包必须自带内核（见第 5 条）。

2. **无头靠 `--headless=new` 自己传**（✅ 已完成，上一版漏了这条）
   Playwright 1.48 对自带 Chromium 传 `--headless=old`，Chrome 143 已删除旧无头。
   正确写法：`launch(executable_path=chrome, headless=False, args=[... , "--headless=new"])`。

3. **UA 必须由真实版本派生，且用 UA Reduction 格式**（✅ 已完成）
   - 不设 UA → `HeadlessChrome/143.0.0.0`（实测，最致命）；
   - 写死版本 → 与真实内核矛盾；
   - 用完整版本 `143.0.7499.4` → 与真浏览器 UA 不符（真实是 `143.0.0.0`）；
   - 正确：版本从 exe 版本资源读，截成 `主版本.0.0.0`；只有内核是 `msedge.exe` 时才带 `Edg/`。

4. **指纹注入做减法**（✅ 已完成，结论比上一版更彻底）
   完整 Chromium 新无头下 `plugins=5`、`mimeTypes=2`、WebGL 是真实 ANGLE/D3D11、
   `permissions=prompt`、`webdriver=false`。**这些都不要注入**；只保留
   `navigator.webdriver` 一行兜底。上一版要求「保留四项」是错的——伪造的插件列表和
   `Intel Inc. / Intel Iris OpenGL Engine` 这类经典伪装串，反而是最好认的破绽。

## 具体改法（实际落点）

### 1) `browser.py`

```python
def launch_options(self, executable, headless: bool):
    args = self.launch_args()
    if headless:
        args.append("--headless=new")
    return {"executable_path": str(executable), "headless": False, "args": args}
```

`launch_args()`：`AutomationControlled / no-first-run / no-default-browser-check /
disable-features=Translate,MediaRouter / disable-backgrounding-occluded-windows / mute-audio`。

### 2) 新增 `src/dyops/profile_manager.py`（✅ 已创建）

```python
profile_root()                       # %LOCALAPPDATA%\抖鲸私信助手\profiles
executable_version(path)             # 读 PE 版本资源，不启动浏览器
user_agent_for(path)                 # 版本 → UA Reduction → UA 串
class ProfileManager:
    profile_dir(account_id)          # profiles\<id>\
    user_data_dir(account_id)        # profiles\<id>\user-data
    fingerprint(account_id)          # fingerprint.json：screen / viewport / DPR，按账号派生，跨天一致
    context_options(account_id)      # 档案 → new_context() 的 viewport/screen/DPR
    reset(account_id)                # 删目录（设置页按钮调用）
```

**注意（上一版的坑）**：`fingerprint()` 写完 `fingerprint.json` 却没人读，
`_new_context()` 里 screen 固定 1920×1080 —— 等于所有账号共用一套屏幕环境。
现在 `_new_context(browser, state, viewport=None, account_id=...)` 会真的取档案，
私信/养号/自动回复三个传输层都已传 `account.id`。

**未做**：把各传输层改成 `launch_persistent_context`。原因见方案文档 2.3 节——
现有多账号模型是「1 浏览器 + N context」，改成持久 profile 等于「每账号一个 Chrome 进程」，
属于架构变更，需单独排期，不能混在指纹加固里做。

### 3) 账号级频率配额（✅ 已完成）

`src/dyops/account_quota.py` 统一封装，计数复用 `account_usage_events`
（`account_id + task_type` 滚动窗口，上限 0 = 不限）：

| 任务 | 计数口径 | 默认 | 超限行为 |
|---|---|---|---|
| 视频采集 | 任务启动 | 10 次 / 30 分钟 | 拒绝启动，提示「预计 X 后可继续」 |
| 私信 | 实际发出的每条（重试也算） | 60 条 / 30 分钟 | **排队**等窗口释放，不判失败 |
| 养号 | 启动次数 | 4 次 / 60 分钟 | 跳过该账号 |

私信默认间隔 30~90 秒，正常配置碰不到 60/30 分钟；它拦的是「间隔改成 1 秒」和
「反复重启」这类跨任务突发。同账号/全局并发天然为 1（单 `BrowserTaskThread`）。

### 4) 设置页（✅ 已完成）

- 「浏览器环境」卡片：内核**来源**（随包内核 / 本机缓存 / 系统 Chrome / 系统 Edge）、路径、真实版本、环境目录；
- 「重置该账号浏览器环境」按钮（删 profile 目录，二次确认）。

### 5) 内核随包（✅ 已完成，之前是缺口）

```text
tools/bundle_browser.py   从本机 ms-playwright 拷 chrome-win64 → runtime/browser/chrome-win64
                          只留 zh-CN/zh-TW/en-US/en-GB 语言包；VERSION 记录版本，同版本跳过；--force 强制
build.spec                构建前调用上面的脚本；COLLECT 之后把 runtime/browser 复制到
                          <dist>/抖鲸私信助手/runtime/browser（不放 _internal，因为 config 按 exe 目录找）
.gitignore                runtime/  —— 337 MB 不入库
```

**"不跟已有冲突"是这样保证的**：不设 `PLAYWRIGHT_BROWSERS_PATH`，不往用户
`%LOCALAPPDATA%\ms-playwright` 写东西，不碰系统 Chrome/Edge；随包目录在 exe 旁边，删目录即卸载。
产物 ≈ 240 MB（程序）+ 337 MB（内核）= **577 MB**。

## 验收（2026-10-29 实测）

| 检查 | 结果 |
|---|---|
| 内核 | Chrome `143.0.7499.4`（`runtime/browser/chrome-win64`，随包），非 headless_shell |
| 内核来源 | `browser_source()` = `随包内核`（源码与打包产物都是） |
| 抖音首页 | 正常加载到 `/jingxuan`，标题「抖音精选电脑版」，正文 2018 字符 |
| 裸 context 对照 | 标题「验证码中间页」（UA 带 `HeadlessChrome`）→ 证明 UA 覆盖必需 |
| UA | `Chrome/143.0.0.0`，无 `Headless`，与派生值逐字符一致 |
| webdriver | `false` |
| plugins / mimeTypes | 5 / 2（真实值） |
| WebGL | `ANGLE (Intel, Intel(R) UHD Graphics 630 …, D3D11)` |
| 每账号屏幕档案 | 三账号三套 screen/viewport/DPR，实测全部匹配 |
| canvas 哈希 | 三账号相同（按设计不做微扰） |
| 多次启动一致性 | UA / 插件数 / WebGL 完全一致 |
| 打包 | PyInstaller 6.22.3 构建成功，产物带内核（577 MB），冻结模式选中产物内内核 |
| 真机业务（采集/养号/私信）无验证码 | 未跑（需登录态），留待真机 |

## 交付

- 代码改动集中在 `config.py` / `browser.py` / `profile_manager.py` / `ui_settings.py`，
  构建改动在 `tools/bundle_browser.py` / `build.spec` / `.gitignore`；
- 中文提交、一次一个主题；**未经用户允许不得提交或推送**；
- 不改 `kauth*.py`，不动养号动作逻辑与回复判定链。
