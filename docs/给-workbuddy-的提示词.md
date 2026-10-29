# 给 workbuddy 的提示词（BitBrowser 指纹环境改造）

> 整段复制给 workbuddy 即可。前提：项目在 `E:\抖鲸私信助手`，`python run_app.py` 能跑，用户已安装 BitBrowser。

---

## 任务

把项目里所有浏览器动作从「Playwright 直连 Edge + 每次新建临时 context」
改为**「通过 BitBrowser 指纹浏览器的本地 API 打开环境，再用 Playwright CDP 接管」**。

先读 `docs/浏览器指纹环境方案.md`（这是唯一方案，不要自行设计别的），
再读 `src/dyops/browser.py` 的 `EdgeBrowserService`，理解现有 8 个启动点。

## 硬性约束

1. **不要自行实现指纹注入**：BitBrowser 环境已内核级处理指纹，我们再注入 JS 会冲突。
   所以 `STEALTH_SCRIPT` 在 BitBrowser 路径下**不要注入**，也不要传 `user_agent/viewport/timezone_id/proxy` 等 context 参数。
2. **关闭必须调 BitBrowser 的 `/browser/close`**，不要只 `browser.close()`。
3. **登录（`interactive_login`）与验证码接管（`visible_handoff`）不再另开浏览器**，
   直接在 BitBrowser 环境里操作（它本来就是可见的）。
4. `accounts.encrypted_storage_state` 字段保留不动；新的账号↔环境映射放**新表**
   `account_browser_profiles`，不要改 `accounts` 表结构。
5. 不要动 `kauth.py` / `kauth_client.py`；不要改养号动作逻辑、回复判定链。
6. 每次改动后跑 `python -m unittest discover -s tests`，保持全绿（当前 286 条）。
7. 中文 commit，一次一个主题，推 `origin main`。

## 具体改法

### 1) 新增 `src/dyops/browser_provider.py`

```python
class BrowserProvider:                     # 抽象
    def is_available(self) -> bool: ...
    def open(self, account_id: str) -> tuple:   # 返回 (playwright, browser, context, page)
    def close(self, account_id: str) -> None: ...

class BitBrowserProvider(BrowserProvider):
    """调 127.0.0.1:54345 打开环境 → connect_over_cdp 接管"""
```

流程（详见方案文档第三节）：

```
POST /browser/open  {"id": profile_id}   →  data.ws
playwright.chromium.connect_over_cdp(data.ws)
context = browser.contexts[0]; page = context.pages[0] or context.new_page()
关闭：POST /browser/close {"id": profile_id}
```

### 2) 账号 ↔ 环境绑定（新表）

```sql
CREATE TABLE IF NOT EXISTS account_browser_profiles (
  account_id TEXT PRIMARY KEY, provider TEXT NOT NULL DEFAULT 'bitbrowser',
  profile_id TEXT NOT NULL, profile_name TEXT NOT NULL DEFAULT '',
  proxy TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
```

首次运行某账号：查表 → 没有就 `/browser/create` 建环境（名字 `抖鲸-<昵称>-<account_id前6位>`）→ 存 id。
环境被删（open 报不存在）→ 重建并提示用户登录一次。

### 3) 登录态迁移

- 新账号：走现有 `interactive_login`，在 BitBrowser 环境里扫码；登录态由环境保存。
- 老账号（DB 里有 `storage_state`）：首次打开环境后 `context.add_cookies()` 灌一次，之后不再灌。

### 4) 逐个替换 8 个启动点

| 文件 | 函数 |
|---|---|
| `browser.py` | `interactive_login`、会话校验、视频采集、评论采集、资料/头像批量、人工验证 |
| `auto_reply_browser.py` | `_session()` |
| `nurture_browser.py` | `_session()` / `_page()` |
| `private_message_browser.py` | `__enter__` |
| `visible_handoff.py` | 改为在当前 BitBrowser 环境内接管，不新开浏览器 |

注意：现在是「`chromium.launch()` + `_new_context()`」两段式，改成 provider 的**一段式**后，
调用点的 `browser.close()` 要改成 `provider.close(account_id)`。

### 5) 设置页新增

`ui_settings.py` 加：BitBrowser API 地址（默认 `http://127.0.0.1:54345`）、启用开关、
连通性状态显示（`已连接（环境 12 个）` / `未连接（请先启动 BitBrowser）`）、
「BitBrowser 不可用时用本机 Edge 应急」（默认关，仅排障）。

### 6) 失败处理（必须实现）

API 连不上 → 提示并拒绝启动；`open` 超时 90s → close 后重试一次；
环境不存在 → 自动重建；环境被占用 → 明确提示；环境数超限 → 提示清理或升级。

## 验收（逐条实测并贴结果）

1. 同一账号连跑 3 轮自动养号：全程无验证码
2. 同一环境两次运行：`navigator.plugins.length`、WebGL vendor、`canvas.toDataURL()` 哈希完全相同
3. 关掉程序重开：不用重新扫码
4. 视频采集 50 条：无空壳页、无验证码
5. 自动回复跑 10 分钟：扫描正常、不弹验证
6. 人工接管：在 BitBrowser 窗口里拖滑块，过完自动继续
7. 删除账号时同步删除对应 BitBrowser 环境

## 交付

- 代码 + 中文提交
- `docs/指纹环境改造记录.md`：改了哪些文件、环境映射怎么建、实测数据（含验收 1/2 的对比证据）
- 顺手把 `docs/浏览器指纹环境方案.md` 里与实际 API 不一致的地方改成实测结果
