# 浏览器内核：怎么下、放哪里、token 怎么用

程序跑起来需要一份 Chromium 内核（Playwright 驱动用）。**仓库里不放内核**
（解压后 337 MB，其中 `chrome.dll` 254 MB，超过 GitHub 单文件 100 MB 的硬限制，
裸提交会被服务端拒绝），内核作为 **Release 附件**分发。

本页说明四种拿到内核的方式、放哪里、以及私有仓库要用的 token 怎么弄。

---

## 一、先看：你的机器到底需不需要下

程序找内核的顺序（`src/dyops/config.py::resolved_browser_executable`）：

```
显式配置 → 随包 runtime/browser → 本机 Playwright 缓存 → 系统 Chrome → 系统 Edge
```

所以：

| 你的情况 | 需要做什么 |
|---|---|
| 本机装过 Playwright 浏览器 | 不用下，程序自己会用缓存；要打包时跑一次 `python tools\bundle_browser.py` |
| 本机有 Chrome 或 Edge | **什么都不用做**，`python run_app.py` 直接能跑（用的是系统浏览器，指纹/UA 按它派生） |
| 什么都没有，且要打包发版 | 必须弄一份内核，见下面三种方式 |

真正**必须有随包内核**的只有：`build.bat` 打出来的分发包（把内核烤进 `dist`）。

---

## 二、三种拿到内核的方式

### 方式 A：从本机 Playwright 缓存拷（开发机最省事）

```powershell
python -m playwright install chromium     # 本机没有缓存时先装一次
python tools\bundle_browser.py            # 拷进 runtime\browser（已有同版本会跳过）
python tools\bundle_browser.py --force    # 强制重拷
```

不需要 token，不联网（除第一次装 Playwright 浏览器）。`build.spec` 打包时会自动调这个脚本。

### 方式 B：从 GitHub Releases 下载（新机器 / 没有本机缓存）

```powershell
set GITHUB_TOKEN=你的token                 # 私有仓库必须带，见第四节
python tools\fetch_browser.py              # 下载 156 MB 附件并解压
python tools\fetch_browser.py --sha256 a76a8551d2b097f453405d207828ff841a8ba17b33d4fc8a6752b6f68efe0302
python tools\fetch_browser.py --force      # 已存在也重下覆盖
python tools\fetch_browser.py --url <地址>  # 换下载源（支持 http/https/file）
```

附件信息（当前版本）：

| 项 | 值 |
|---|---|
| Release 标签 | `browser-143` |
| 附件名 | `browser-chromium143.zip`（**名字不能改**，脚本默认地址里写死） |
| 附件大小 | 156 MB（压缩后） |
| 解压后 | 337 MB / 91 个文件，`VERSION = 143.0.7499.4` |
| 附件 sha256 | `a76a8551d2b097f453405d207828ff841a8ba17b33d4fc8a6752b6f68efe0302` |
| 下载地址 | `https://github.com/chenhui123cgh-star/douyin/releases/latest/download/browser-chromium143.zip` |

### 方式 C：手工拷贝（U 盘/内网最稳）

把另一台机器的整个 `runtime\browser\` 目录拷到本项目的 `runtime\browser\`
（最终必须是 `runtime\browser\chrome-win64\chrome.exe` 存在）。

---

## 三、内核放哪里（目录层级，手工解压最容易错）

```
E:\抖鲸私信助手\
└── runtime\
    └── browser\                 ← 内核根目录
        ├── VERSION              ← 版本号
        └── chrome-win64\
            ├── chrome.exe       ← 程序找的就是这个文件
            ├── chrome.dll
            ├── locales\
            └── ...
```

判断标准只有一条：**`runtime\browser\chrome-win64\chrome.exe` 存在就对了。**

```
✅ runtime\browser\chrome-win64\chrome.exe
❌ runtime\browser\browser-chromium143\chrome-win64\chrome.exe   （多套一层）
❌ runtime\browser\chrome.exe                                    （少一层）
```

打包后位置变成 `<exe 同级>\runtime\browser\chrome-win64\chrome.exe`。

---

## 四、token 是什么、怎么弄

**token 是一串代替密码的字符串**，专门给命令行程序用。仓库是私有的，
匿名访问 GitHub 一律返回 404（不只是附件，连 API 都是），所以脚本下载附件时必须带上它。

### 生成（5 步）

1. 打开 `https://github.com/settings/tokens?type=beta`（fine-grained token）
2. **Generate new token**
3. 填 **Token name**（如 `dyops-browser`）、**Expiration**（建议 90 天）
4. **Repository access** → **Only select repositories** → 选 `douyin`
   **Permissions** → **Repository permissions** → **Contents** → 改成 **Read-only**
5. **Generate token** → 复制那串 `github_pat_xxxxxxxx`（离开页面就看不到了）

### 使用

```powershell
set GITHUB_TOKEN=github_pat_xxxxxxxx      # 只对当前命令行窗口有效
python tools\fetch_browser.py

:: 或者临时传一次
python tools\fetch_browser.py --token github_pat_xxxxxxxx
```

脚本读 token 的优先级：`--token` > `DYOPS_GITHUB_TOKEN` > `GITHUB_TOKEN` > `GH_TOKEN`。
token 只用于本次 HTTP 请求头，**不写任何文件、不进日志**。

### 安全

- token 等于密码：**不要发给任何人、不要提交进 git**；
- 权限只给 `Contents: Read-only`，即使泄露也只能读；
- 不用了在同页面 **Revoke / Delete** 立刻作废；
- 不想折腾 token 就走方式 A 或 C，或者干脆用系统 Chrome/Edge。

---

## 五、新电脑从零到能跑

```powershell
# 1) 装 Python 3.8+
# 2) 拉代码
git clone https://github.com/chenhui123cgh-star/douyin.git
cd douyin

# 3) 装依赖
python -m pip install -r requirements.txt

# 4) 下内核（私有仓库要 token）
set GITHUB_TOKEN=github_pat_xxxxxxxx
python tools\fetch_browser.py

# 5) 跑
python run_app.py
```

---

## 六、常见提示对照

| 你看到的 | 含义 | 处理 |
|---|---|---|
| `[skip] 已存在内核：runtime\browser\chrome-win64\chrome.exe（要重下加 --force）` | 本机已有内核，没联网 | 正常；要覆盖加 `--force` |
| `[fail] HTTP 404：仓库是私有的，下载附件需要 token。` | 没带 token（或 token 无效） | 按第四节设 `GITHUB_TOKEN` |
| `[fail] HTTP Error 404: Not Found` | 带了 token 但无效/没权限，或附件名不对 | 检查 token 的仓库与 Contents 权限；确认附件名是 `browser-chromium143.zip` |
| `[fail] sha256 不匹配：期望 …，实际 …` | 下载不完整或附件被换过 | 重下；或去掉 `--sha256` 先跑通 |
| `[fail] 压缩包里没找到 chrome-win64/chrome.exe，附件结构不对` | zip 里没有 `chrome-win64/` 这层 | 换正确的附件，或用方式 C 手工拷 |
| `[fail] <urlopen error ...>` | 网络/代理不通 | 关代理重试，或用方式 A/C |
| 启动弹「未找到可用的浏览器内核」 | 四个位置都没找到内核 | 按第二节弄一份，或装 Chrome/Edge |

---

## 七、换版本时怎么更新内核

1. 本机装新版 Chromium（`python -m playwright install chromium`）；
2. `python tools\bundle_browser.py --force` 更新 `runtime\browser\`；
3. 打新附件：把 `runtime\browser\` 压成 zip（根目录是 `chrome-win64\` + `VERSION`），
   发一个新的 Release（附件名同步改，比如 `browser-chromium144.zip`）；
4. 改 `tools/fetch_browser.py` 里的 `DEFAULT_URL` 附件名；
5. 重新打包发版（内核是打进 `dist` 的）。
