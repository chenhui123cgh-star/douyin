# 给 workbuddy 的提示词（浏览器环境改造最终版）

> 整段复制给 workbuddy。项目在 `E:\抖鲸私信助手`，`python run_app.py` 能跑。
> 方案依据：`docs/浏览器指纹环境方案.md`（已按挖客云 + 迪迦两款软件取证重写，唯一方案）。

---

## 任务

把项目里的浏览器层从「Playwright 启动 Edge + 每次新建临时 context」
改为「**完整 Chrome 二进制 + 新无头 + 每账号持久 profile + 最小指纹注入 + 账号级频率配额**」。

## 四条必须遵守的原则（来自两款参考软件的实证）

1. **用完整 Chrome 二进制，不用 headless_shell**：
   取 `playwright.chromium.executable_path`（Playwright 自带的 Chrome for Testing 全量包），
   **去掉 `channel="msedge"`**（版本随用户升级而变，不可控）。
2. **UA 必须由真实浏览器版本派生**（`EdgeBrowserService.headless_safe_user_agent()` 已实现）：
   - 不设 UA → 无头下会暴露 `HeadlessChrome/156`（实测，最致命）；
   - 写死版本号 → 与真实浏览器版本自相矛盾；
   - 正确做法：`browser.version` 拼 UA，`Chrome/{v}` 与 `Edg/{v}` 都用真实版本。
3. **每账号一个持久 `user_data_dir`**：`%LOCALAPPDATA%\抖鲸私信助手\profiles\<account_id>\user-data`，
   同一账号永远复用；首次创建时把数据库中 `storage_state["cookies"]` 灌一次，之后不再灌。
4. **指纹注入做减法**：只保留 `navigator.webdriver`、`plugins/mimeTypes`、`WebGL vendor/renderer`、
   `permissions.query` 四项。不要加 Canvas/Audio 噪声，不要做 `getClientRects` 微扰（容易算错反而暴露）。

## 具体改法

### 1) `browser.py` 的启动参数

```python
def launch_options(self, edge_path, headless: bool):
    return {
        "executable_path": self.chrome_executable(),   # playwright.chromium.executable_path
        "headless": headless,                          # True = 新版无头（完整 Chrome 下与有头几乎一致）
        "args": self.launch_args(),
    }
```

`launch_args()` 保留现有 4 项 + `--mute-audio`。

### 2) 新建文件 `src/dyops/profile_manager.py`（当前不存在，需要你创建）

```python
class ProfileManager:
    def profile_dir(self, account_id) -> Path        # profiles\<id>\user-data
    def fingerprint(self, account_id) -> dict        # 读/建 fingerprint.json（固定种子）
    def ensure_seeded(self, context, storage_state)  # 首次灌 Cookie
    def reset(self, account_id) -> None              # 删目录（设置页按钮调用）
```

各传输层把 `browser.new_context(...)` 换成
`playwright.chromium.launch_persistent_context(user_data_dir=..., **launch_options)`。
注意：持久化后是**一段式**，没有独立 `browser` 对象；关闭用 `context.close()`。

### 3) 账号级频率配额（我们目前完全没有）

复用现有 `account_usage_events` 表，在任务调度层加：

| 项 | 建议默认 |
|---|---|
| 单账号私信条数 | 10 条 / 小时 |
| 单账号养号轮次 | 连续不超过 2 轮，之后强制休息 ≥ 30 分钟 |
| 同账号并发 | 1（绝不并行） |
| 全局并发 | ≤ 3 |

超配额时**排队**，不要硬发（迪迦就是靠这个几乎不弹验证）。

### 4) 设置页

- 显示当前使用的 Chrome 版本（`chrome.exe --version`）
- 「重置该账号浏览器环境」按钮
- 账号频率配额（上面那张表）

## 验收（逐条实测贴结果）

1. 同一账号连跑 3 轮养号 + 采集 50 条 + 自动回复 10 分钟：**全程无验证码**
2. `navigator.userAgent` 与 `chrome.exe --version` 完全一致（说明没人为改过）
3. `navigator.webdriver` 为 `undefined`
4. 同一账号两次运行：`plugins.length`、WebGL vendor、UA 版本完全一致
5. 关掉程序重开：不用重新扫码
6. 单账号超配额时任务排队而不是硬发

## 交付

- 代码 + 中文提交（一次一个主题）
- `docs/浏览器环境改造记录.md`：改了哪些文件、profile 结构、配额默认值、验收 1/2/4 的对比数据
- 不要动 `kauth*.py`、不要改养号动作逻辑与回复判定链
