# 给 workbuddy 的提示词（持久化指纹环境改造）

> 直接整段复制给 workbuddy 即可。前提：项目在 `E:\抖鲸私信助手`，仓库已 clone、`python run_app.py` 能跑。

---

## 任务

把项目里所有 Playwright 浏览器从「每次新建临时 context」升级为「每账号一个持久化 profile 的指纹环境」，
目标是：同一账号重复运行指纹完全一致、登录态自动保持、无头下不再被抖音识别为自动化。

参考实现方案见仓库内 `docs/浏览器指纹环境方案.md`（含设计、代码骨架、验收清单），
**先读这份文档，再读 `src/dyops/browser.py` 的 `EdgeBrowserService`（`launch_options` / `launch_args` / `_new_context` / `STEALTH_SCRIPT`）**。

## 硬性约束（改错会出大事）

1. **不要删任何现有代码路径**：`_new_context()` 保留，作为回退；新增 `open_profile()` 与配置开关 `use_persistent_profile`（默认 False，验证通过后再默认 True）。
2. **`interactive_login`（扫码登录）和 `visible_handoff`（验证码人工接管）必须保持 `headless=False`**，否则用户看不到二维码/验证码。
3. **首次创建 profile 时，必须把数据库里已有的 `storage_state`（Cookie）灌进去**，否则所有账号都要重新扫码。灌完就不要再覆盖，之后 Cookie 由 profile 自己维护。
4. 不要改 `data/dyops.db` 的表结构；不要动 `kauth.py` / `kauth_client.py`。
5. 每一处改动后跑 `python -m unittest discover -s tests`，必须保持全绿（当前 286 条）。
6. 提交信息用中文，一次一个主题；推送到 `origin main`。

## 具体改法

### 1) 新增 profile 管理（放在 `browser.py` 的 `EdgeBrowserService` 里）

```python
def profile_root(self) -> Path:            # %LOCALAPPDATA%\抖鲸私信助手\profiles
def profile_path(self, account_id: str) -> Path
def load_or_create_fingerprint(self, account_id: str) -> dict   # 读/建 fingerprint.json
def fingerprint_script(self, fp: dict) -> str                  # 按种子生成的 init script
def open_profile(self, account_id, storage_state, headless, proxy="") -> BrowserContext
```

- `fingerprint.json` 字段与生成规则：完全按 `docs/浏览器指纹环境方案.md` 第 2.1、2.3 节
- `open_profile` 用 `playwright.chromium.launch_persistent_context(user_data_dir=..., channel="msedge", headless=..., **指纹参数)`，`args` 复用已有的 `self.launch_args()`
- 首次建 profile（`edge-profile` 目录不存在）时用 `context.add_cookies()` 灌入 `storage_state["cookies"]`
- 注意：`launch_persistent_context` 自带一个 page，用 `context.pages[0]`，不要再 `new_page()`

### 2) 各处调用点逐个切换（保留旧路径，用开关控制）

| 文件 | 函数 | 改成 |
|---|---|---|
| `browser.py` | `interactive_login` | `open_profile(account_id, None, headless=False)` |
| `browser.py` | 会话校验 | `open_profile(account_id, storage_state, headless=True)` |
| `browser.py` | 视频采集 | 同上 |
| `browser.py` | 评论采集 | 同上 |
| `browser.py` | 资料/头像批量 | 同上 |
| `browser.py` | 人工验证 | `headless=False` |
| `auto_reply_browser.py` | `_session()` | 同上；`_contexts[account_id] = (context, page)` 结构不变 |
| `nurture_browser.py` | `_session()` / `_page()` | 同上；`_adopted`（人工接管）用 `headless=False` |
| `private_message_browser.py` | `__enter__` | 同上 |

**注意**：这些函数目前用的是 `browser = chromium.launch(**launch_options)` + `context = self._new_context(browser, state)` 两段式。
改成持久化后是**一段式**（没有独立 browser 对象），所以调用点的 `browser.close()` 要改成 `context.close()`。
请逐个改、逐个验证，不要一次性大改。

### 3) 设置页加开关

系统设置 →「自动验证」页（`ui_settings.py`）加一个复选框：
`使用持久化指纹环境（推荐，需重启任务生效）`，写入 `app_settings` 的 `use_persistent_profile`。

### 4) 账号删除时清理 profile

`database.delete_account` 或账号管理页的删除流程里，增加删除 `profile_path(account_id)` 目录。
另外在系统设置里加一个「重置该账号指纹环境」按钮（删 profile 目录 + fingerprint.json，下次运行重建）。

## 验收标准（必须逐条实测并贴结果）

1. 同一账号连续跑 3 轮自动养号：**全程无验证码**；`navigator.webdriver` 为 undefined
2. 指纹一致性：两次运行 `navigator.plugins.length`、WebGL vendor、`canvas.toDataURL()` 哈希**完全相同**
3. 登录态保持：关掉程序重开，不重新扫码也能用（profile 里有 Cookie）
4. 视频采集 50 条：无空壳页、无验证码
5. 自动回复跑 10 分钟：扫描正常、不弹验证
6. 人工接管：真遇到验证时仍能弹可见窗口并接管继续
7. 5 个账号并发跑，内存 ≤ 2.5GB

## 交付

- 代码 + 提交（中文 commit message）
- 一份 `docs/指纹环境改造记录.md`：改了哪些文件、双轨开关怎么开、实测数据（含第 1/2 条的对比证据）
- 不要动功能逻辑（养号动作、回复判定链），只换浏览器层
