# Nuitka + VMProtect 发布教程

更新日期：2026-11-07
适用项目：抖鲸私信助手（Python 3.8 + PySide6 + Playwright）
目标读者：项目作者本人

---

## 一、这套东西是干什么的

发布版不再用 PyInstaller 打包 pyc，而是：

```
源码 → Nuitka 提前编译成原生 exe → VMProtect 加壳（反调试/完整性/压缩）→ 分发
```

效果：

- 产物里没有 pyc，反编译只能得到汇编/伪 C；
- 调试器附加会被 VMProtect 检测；
- 压缩后 exe 约 40 MB（未加壳 68.8 MB）。

代价：每次发版要重新编译（约 22 分钟，慢的问题见 7.7 排查）+ 加壳（约 5 分钟）。

---

## 二、已经装好的环境（不要重复安装）

| 工具 | 位置 / 版本 |
|---|---|
| Python | `C:\Program Files\python\python.exe`（3.8.6，64 位） |
| Nuitka | 2.8.10，装在 Python 用户目录 |
| MSYS2 + gcc | `C:\Users\HP\msys64\msys64`，gcc 16.2.0 |
| VMProtect | `C:\Program Files\VMProtect Ultimate`（Ultimate 3.8.4） |
| 构建副本目录 | `E:\dyops_build`（纯 ASCII 路径，gcc 必需） |

如果换电脑或重装系统，见文末「附录 A：环境重建」。

---

## 三、日常发布：改完源码后怎么做

### 3.1 一键脚本（推荐）

改完源码后，按顺序跑两条命令：

```bat
:: 1) 编译 + 加壳（约 22 分钟）
"build_release（Nuitka + VMP）加壳分发，含内核.bat"

:: 2) 打单文件包（约 3 分钟）
python tools\make_sfx.py
```

**第一条** 脚本会依次：

1. 把 `src` 同步到 `E:\dyops_build\src`；
2. Nuitka 编译（约 22 分钟）；
3. 拷 `runtime/browser`；
4. 生成 `run_app_orig.exe`；
5. 用 `run_app.vmp` 加壳；
6. 复制回 `E:\抖鲸私信助手\dist_nuitka\run_app.dist`（跳过 `data`，登录态保留）。

**第二条** `tools\make_sfx.py` 把上一步的目录打成单文件。

最终分发物：

```
E:\抖鲸私信助手\dist_nuitka\抖鲸私信助手.exe
```

只改模板/配置、没动源码时，第二条可以单独跑；改了源码必须两条都跑，顺序不能反。

### 3.2 手动步骤（脚本坏了时照这个做）

```bat
:: 1) 同步源码（中文路径 gcc 编译不了）
robocopy "E:\抖鲸私信助手\src" "E:\dyops_build\src" /MIR
copy /Y "E:\抖鲸私信助手\run_app.py" "E:\dyops_build\run_app.py"

:: 2) 编译（40 分钟）
set PATH=C:\Users\HP\msys64\msys64\mingw64\bin;C:\Program Files\python;C:\Program Files\python\Scripts;%PATH%
set PYTHONPATH=E:\dyops_build\src
cd /d E:\dyops_build
python -m nuitka --standalone --assume-yes-for-downloads --mingw64 --jobs=4 ^
  --enable-plugin=pyside6 ^
  --include-package=dyops --include-package=playwright --include-package=ddddocr --include-package=onnxruntime ^
  --include-package-data=playwright --include-package-data=ddddocr ^
  --include-data-dir=src/dyops/assets=dyops/assets ^
  --nofollow-import-to=dyops.selector_tables_src ^
  --nofollow-import-to=PyInstaller --nofollow-import-to=pytest ^
  --nofollow-import-to=sympy --nofollow-import-to=mpmath --nofollow-import-to=onnxruntime.transformers ^
  --windows-icon-from-ico=src/dyops/assets/whale.ico ^
  --windows-console-mode=disable --python-flag=-OO ^
  --file-version=1.0.3 --product-version=1.0.3 ^
  --output-dir=dist_release run_app.py

:: 3) 拷内核
robocopy "E:\抖鲸私信助手\runtime\browser" "E:\dyops_build\dist_release\run_app.dist\runtime\browser" /E

:: 4) 准备加壳输入
cd /d E:\dyops_build\dist_release\run_app.dist
copy /Y run_app.exe run_app_orig.exe
copy /Y "E:\抖鲸私信助手\dist_nuitka\run_app.exe.vmp" run_app_orig.exe.vmp

:: 5) 加壳（必须在 run_app.dist 目录执行）
"C:\Program Files\VMProtect Ultimate\VMProtect_Con.exe" run_app_orig.exe run_app.exe -pf run_app_orig.exe.vmp

:: 6) 复制回项目（排除 data）
robocopy "E:\dyops_build\dist_release\run_app.dist" "E:\抖鲸私信助手\dist_nuitka\run_app.dist" /E /XD data
```

> 注意：第 5 步必须 `cd` 到 `run_app.dist`，因为工程文件里的输入文件名是相对路径 `run_app_orig.exe`。

### 3.3 发布前检查

- [ ] `config.app_version` 已改成新版本号；
- [ ] `build_release.bat` 里的 `--file-version` / `--product-version` 同步改了；
- [ ] Kauth 后台「版本配置」创建了同版本号并填了下载地址；
- [ ] 启动 `run_app.dist\run_app.exe`，能到登录窗口；
- [ ] 登录后私信/采集/养号各跑一次；
- [ ] `data` 目录不在分发包里（分发时删掉或直接不压缩它）。

---

## 四、什么时候需要重新编译

| 改动内容 | 要不要重跑 |
|---|---|
| `src/dyops/*.py` 任何逻辑 | 要 |
| `selector_tables_src.py` 选择器 | 要，且先跑 `python tools\build_selector_tables.py` 生成新密文 |
| 后台远程变量/函数 | 不要 |
| 话术模板、账号、代理（数据库） | 不要 |
| 图标、版本号 | 要 |

---

## 五、版本号三处同步（最容易出错）

1. `src/dyops/config.py` 的 `app_version`；
2. `build_release.bat` 里的 `--file-version=1.0.2`、`--product-version=1.0.2`；
3. Kauth 后台「程序列表 → 版本配置」的最新版本号。

三处不一致的后果：

- 客户端版本低于后台 → 登录后被启动闸门拦下；
- 客户端版本高于后台 → 检查更新逻辑混乱。

### 5.1 发新版完整流程

1. **改本地版本号**（两处）：`config.app_version` 和 `build_release.bat` 的 `--file-version` / `--product-version`；
2. **打包**：`build_release.bat` → `python tools\make_sfx.py`；
3. **上传新包**，拿到真实下载地址；
4. **Kauth 后台 → 程序列表 → 版本配置**，改三项：
   - 版本号（`versionName`）；
   - 更新内容（`versionDesc`）：客户端「发现新版本」弹窗里「更新内容」显示的就是这段；留空则显示「（本次更新暂无说明）」；
   - 下载地址（`versionDownUrl`）：点「立即更新」打开的就是这个地址；
5. **决定是否强制升级**：
   - 打开「程序设置 → 强制更新」：所有低于版本配置的客户端**启动即被拦**；
   - 关闭：只提示「发现新版本」，用户可以点「稍后」继续用旧版。

### 5.2 三个开关的分工（不要重复配置）

| 配置 | 作用 | 什么时候动 |
|---|---|---|
| 版本配置 + 强制更新 | 主控制：低于最新版就拦 | 每次发版 |
| `dyops.min_version`（远程变量） | 可选的最低版本底线 | 只有想「允许旧版、但要拦住更旧的版本」时才设；强制更新开着时它基本被版本配置覆盖 |
| `dyops.kill_switch`（远程变量） | 紧急停用所有人 | 只在紧急停用时填 `on`；平时 `off` 或留空 |

- 只要「强制更新」开着，改 `min_version` 没有意义（两道判断取更严的那个，通常被版本配置覆盖）；
- `min_version` 只在「强制更新关闭、又想拦太旧的版本」时才有独立作用；
- `kill_switch` 与更新无关，是独立的紧急开关。

### 5.3 客户端提示文案对照

| 触发条件 | 弹窗标题 | 正文 |
|---|---|---|
| `kill_switch=on` | 程序已暂停 | 服务端已暂停本程序使用，请稍后再试。 |
| 本地低于 `min_version` 或 `latest_version` | 需要更新 | 当前版本已停用，请更新到最新版本后再使用。 |
| 手动检查有新版 | 发现新版本 | 新版本 X.X.X，是否立即下载更新？ |
| 手动检查无新版 | 顶部 toast | 已是最新版本 |

---

## 六、加壳选项在哪改

工程文件：`E:\抖鲸私信助手\dist_nuitka\run_app.vmp`

当前已开：

- 检测 → 调试器：`User-mode`
- 检测 → 虚拟机工具：`是`
- 文件 → 内存保护 / 导入保护 / 资源保护 / 压缩输出：`是`

要改选项：

1. 打开 `C:\Program Files\VMProtect Ultimate\VMProtect.exe`；
2. `文件 → 打开`，选 `dist_nuitka\run_app.dist\run_app_orig.exe`；
3. 点左侧「选项」，双击右侧值切换；
4. `文件 → 保存工程`，覆盖 `run_app.vmp`。

---

## 七、常见问题

### 7.0 双击 build_release.bat 闪一下就没

两个原因，都已修复：

- 脚本必须是 **CRLF 换行 + 纯 ASCII 内容**。用记事本“另存为”UTF-8 或 GBK 会破坏中文路径解析，cmd 直接把第一行当乱码，窗口一闪就退；
- `robocopy` 复制成功时返回码是 **1**，不能拿 `errorlevel 1` 当失败；已改成 `errorlevel 8` 才跳失败分支。

如果以后再闪退，不要双击，在 cmd 里执行 `E:\抖鲸私信助手\build_release.bat`，就能看到具体报错。

### 7.1 gcc 报 `Only this specific gcc is supported`

Nuitka 只认它自己下载的 winlibs，或者缓存里的 gcc。当前已用 MSYS2 的 gcc 通过 junction 放进缓存：

```
%LOCALAPPDATA%\Nuitka\Nuitka\Cache\downloads\gcc\x86_64\14.2.0posix-19.1.1-12.0.0-msvcrt-r2\mingw64
  → C:\Users\HP\msys64\msys64\mingw64（junction）
```

缓存丢了就重建这个 junction，不要重新下载 winlibs（GitHub 只有 20 KB/s）。

### 7.2 编译报 `prelude.h: No such file or directory`

运行构建时 PATH 必须包含 `C:\Users\HP\msys64\msys64\mingw64\bin`，否则 gcc 起不来、报错没输出。`build_release.bat` 已经设置好。

### 7.3 编译到某个模块报 `Error 1`、无错误详情

- 先确认不是中文路径（本项目已走 `E:\dyops_build`）；
- 确认 `--jobs=4`（`--jobs=6` 及以上会在链接阶段触发 ccache 死锁、界面卡住不报错，`--jobs=2` 又太慢，4 是实测稳定值）；
- 确认排除了 `sympy` / `mpmath` / `onnxruntime.transformers`（运行时不需要，编译极慢）。

### 7.4 加壳报「无法打开文件 run_app.exe」

`run_app.exe` 正在运行。先退出程序，再跑加壳。

### 7.5 加壳后启动闪退 / 被杀软拦截

- 先把 `run_app_orig.exe` 改名回 `run_app.exe` 确认未加壳版能跑；
- Windows Defender 可能把加壳产物隔离，需要在「保护历史记录」里恢复并加白名单；
- 每次重新加壳后都要在干净机器上跑一次。

### 7.6 数据目录跑到了源码目录

`config.is_frozen()` 负责判断是否为编译产物（Nuitka 不设 `sys.frozen`，用 `__compiled__`）。如果数据落到 `E:\dyops_build\data`，说明这处判断被改坏了。

### 7.7 启动后立刻退出、退出码 0

单实例机制：已有一个 `run_app.exe` 在跑时，新进程会通知旧窗口并退出。先关掉旧进程。

### 7.8 目标机器缺 `msvcp140.dll`

当前产物里已自带 `msvcp140.dll` / `msvcp140_1.dll`。如果以后构建机换环境又缺了，在构建机装一次 VC++ 2015-2022 运行库即可。

### 7.9 打包突然变慢（几小时 vs 20 多分钟）

按顺序排查，最常见的是前两条：

1. **`--low-memory` 是拖慢主因**：加了这个参数，全量编译从 22 分钟退回到 4 小时。不要加它；内存不够用 `--jobs=4` 控制，而不是 `--low-memory`。
2. **`--jobs` 取值**：`--jobs=2` 太慢、`--jobs=6` 及以上会在链接阶段 ccache 死锁（卡住不报错），`--jobs=4` 是稳定值。
3. **ccache 生效**：`C:\Users\HP\ccache` 必须在 PATH 里（构建脚本已设），否则每次全量重编。
4. **删旧产物慢**：cmd 的 `rmdir /s /q` 删 1100 个小文件异常慢（3 分钟删 15 个），用 PowerShell `Remove-Item -Recurse -Force` 只要 1.5 秒。
5. **杀软拖慢**：Windows Defender 实时扫描会拖慢编译，可临时把 `E:\dyops_build` 加入排除项。

---

## 八、分发

### 8.1 单文件自解压（推荐给用户）

项目里已经生成：`dist_nuitka\抖鲸私信助手.exe`（约 406 MB，单个文件）。

用户双击后：

1. 首次运行：解压到 `%LOCALAPPDATA%\抖鲸私信助手\app`（839 MB，约 20–30 秒）；
2. 之后每次启动：直接运行已解压的程序（约 9 秒）；
3. 登录态、数据库都在 `%LOCALAPPDATA%\抖鲸私信助手\app\data`，**关闭程序不会删除解压文件**；
4. 卸载 = 删除 `%LOCALAPPDATA%\抖鲸私信助手` 整个目录。

解压出来没有源码：产物里 0 个 `.py`、0 个 `.pyc`，只有原生 exe / dll / pyd / 模型 / 浏览器内核。

自解压包由两部分拼成：

```
launcher.exe（4.4 MB，Nuitka 编译的启动器）
+ payload.zip（401.7 MB，run_app.dist 去掉 data 后压缩）
= 抖鲸私信助手.exe（406.1 MB）
```

### 生成 / 更新单文件包

前置：`dist_nuitka\run_app.dist` 里已经是加壳后的 `run_app.exe`（先跑 `build_release.bat`）。

在项目根目录执行：

```bat
python tools\make_sfx.py
```

脚本会：

1. 压缩 `dist_nuitka\run_app.dist`（排除 `data`、`run_app_orig.exe`、`run_app_orig.exe.vmp`）到临时 `_payload.zip`；
2. 与 `tools\launcher.exe` 首尾拼接；
3. 输出 `dist_nuitka\抖鲸私信助手.exe`；
4. 删除临时 zip。

输出示例：

```
payload: 576 个文件, 401.7 MB
完成: E:\抖鲸私信助手\dist_nuitka\抖鲸私信助手.exe (406.1 MB)
```

相关文件：

| 文件 | 用途 |
|---|---|
| `tools\make_sfx.py` | 生成单文件包 |
| `tools\launcher.py` | 启动器源码（改了才需要重新编译） |
| `tools\launcher.exe` | 预编译启动器，脚本直接复用 |

### 8.2 目录版（调试/更新用）

**不是单文件**：`run_app.exe` 只是入口，必须和同目录的 dll / pyd / `runtime` 一起分发。加壳只保护入口 exe，其余文件不保护。

把整个 `E:\抖鲸私信助手\dist_nuitka\run_app.dist` 压成 zip 分发：

- 保留 `run_app.dist` 里的 `runtime/browser`（337 MB 内核）；
- **删除 `data` 目录**再用，里面有你的测试账号和数据库；
- 用户解压后双击 `run_app.exe` 即可，无需装 Python。

体积参考：整个目录约 840 MB，压缩后约 400 MB。

如果一定要单文件，Nuitka 支持 `--onefile`，但代价是：启动时要把 840 MB 解压到临时目录（首启很慢）、杀软误报更高、且单文件自解压结构再叠 VMP 加壳容易启动失败。当前方案没有采用。

---

## 九、回滚到 PyInstaller

源码完全没被编译流程改动（除了 `is_frozen()` 兼容函数），随时可以：

```bat
build.bat
```

产物回到 `dist\抖鲸私信助手\`，与 Nuitka 产物互不影响。

---

## 附录 A：环境重建（换电脑时）

1. 安装 Python 3.8 64 位（含开发头文件，默认安装即可）；
2. `python -m pip install "nuitka<3"`；
3. 安装 MSYS2（清华镜像的 `msys2-x86_64-latest.tar.xz` 解压到 `C:\Users\HP\msys64`），然后：
   ```bash
   pacman -Sy --noconfirm mingw-w64-x86_64-gcc
   ```
4. 建 junction 到 Nuitka 缓存（见 7.1）；
5. 安装 VMProtect Ultimate；
6. 把项目复制到 `E:\dyops_build` 做首次构建，用 VMProtect GUI 保存一次 `run_app.vmp`；
7. 之后就可以用 `build_release.bat`。

## 附录 B：关键路径速查

```
项目源码          E:\抖鲸私信助手\src
一键发布脚本      E:\抖鲸私信助手\build_release.bat
加壳产物          E:\抖鲸私信助手\dist_nuitka\run_app.dist\run_app.exe
未加壳产物        E:\抖鲸私信助手\dist_nuitka\run_app.dist\run_app_orig.exe
VMProtect 工程    E:\抖鲸私信助手\dist_nuitka\run_app.vmp
构建副本          E:\dyops_build\src
构建输出          E:\dyops_build\dist_release\run_app.dist
编译器            C:\Users\HP\msys64\msys64\mingw64\bin\gcc.exe
VMProtect 命令行  C:\Program Files\VMProtect Ultimate\VMProtect_Con.exe
Nuitka 缓存       %LOCALAPPDATA%\Nuitka\Nuitka\Cache\downloads\gcc\x86_64\...
```
