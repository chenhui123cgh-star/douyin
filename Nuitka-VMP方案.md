# Nuitka AOT + VMProtect 加壳方案

更新日期：2026-11-06
适用项目：抖鲸私信助手（PySide6 + Playwright + Python 3.8）

## 一、目标

把发布版从“PyInstaller 打包 pyc”升级为“Nuitka 提前编译成原生 exe + VMProtect 加壳”，让：

1. 产物里没有可反编译的 pyc，反编译只能得到汇编/伪 C；
2. 关键函数经过 VMP 虚拟化后，静态分析基本不可读；
3. 反调试与完整性校验提高动态分析成本；
4. 需要时可以接 Kauth 后台的 VMP 授权锁，做到“没有有效序列号就不执行关键逻辑”。

**原则**：只改构建与发布链，不改业务源码；任何一步出问题都能回退到现有 PyInstaller 产物。

## 二、现状与前置条件

| 项 | 现状 |
|---|---|
| 入口 | `run_app.py`（把 `src` 加入 `sys.path`，调用 `dyops.main.main`） |
| 打包 | `build.spec` + `build.bat`，PyInstaller onedir |
| 运行时 | Python 3.8（`dist/抖鲸私信助手/_internal/python38.dll`） |
| 随包内核 | `runtime/browser/chrome-win64/chrome.exe`（约 337 MB） |
| 关键数据 | `data/dyops.db`（exe 同级）、`data/logs/auth.log`、`runtime/browser` |
| 版本 | `config.app_version = "1.0.2"`，必须与 Kauth 后台最新版本一致 |
| 关键选择器 | 已改为远程下发，本地密文表不含那 7 项 |

前置工具（需要确认后安装）：

- Nuitka（`pip install nuitka`，需选支持 Python 3.8 的版本）；
- MSVC 生成工具（Visual Studio Build Tools，x64）；
- VMProtect Ultimate 3.8.4（已在本机）。

## 三、阶段 1：Nuitka AOT 编译

在项目根目录执行，产物输出到 `dist_nuitka/`：

```bat
python -m nuitka ^
  --standalone ^
  --assume-yes-for-downloads ^
  --enable-plugin=pyside6 ^
  --include-package=dyops ^
  --include-package=playwright ^
  --include-package=ddddocr ^
  --include-package=onnxruntime ^
  --include-package-data=playwright ^
  --include-package-data=ddddocr ^
  --include-data-dir=src/dyops/assets=dyops/assets ^
  --nofollow-import-to=dyops.selector_tables_src ^
  --windows-icon-from-ico=src/dyops/assets/whale.ico ^
  --windows-disable-console ^
  --file-version=1.0.2 --product-version=1.0.2 ^
  --output-dir=dist_nuitka ^
  run_app.py
```

构建后手动处理两件事：

1. 把 `runtime/browser` 整个目录拷到 `dist_nuitka/run_app.dist/runtime/browser`（`config.find_packaged_chromium()` 认这个位置）；
2. 确认 `dyops/selector_tables.py` 在包里、`dyops/selector_tables_src.py` 不在。

### 必须先验证的兼容点

`config._project_root()` 与启动闸门都判断 `sys.frozen`：

- 若 Nuitka 下 `sys.frozen` 为 True：数据目录、`runtime/browser`、闸门行为与现在一致；
- 若为 False：`data/` 会落错位置，启动闸门也不会生效。此时需要改判断（例如 `sys.frozen or hasattr(sys, "__compiled__")`），属于唯一允许的源码兼容改动，改动后必须回归 `tests/test_access.py`、`tests/test_video_ticket.py`。

## 四、阶段 2：Nuitka 产物回归清单

| 项 | 验证点 |
|---|---|
| 启动 | 双击 exe 进登录窗口；`data/` 落在 exe 旁边 |
| 浏览器 | Playwright 能拉起随包 Chromium；`_internal` 路径改为 standalone 目录后仍能找到 node 驱动 |
| 验证码 | ddddocr/onnxruntime 模型加载成功，滑块识别可用 |
| 私信 | 能定位输入框与发送按钮（远程 7 项关键选择器生效） |
| 评论采集 | 能打开评论区、写入结果、筛选持久化正常 |
| 养号 | 能启动、能心跳、能停止 |
| 启动闸门 | 后台临时调高 `dyops.min_version`，确认被拦；改回 1.0.2 恢复 |
| 日志 | `data/logs/auth.log` 正常写入 |
| 体积 | 记录产物大小，与 PyInstaller 版本对比 |

任何一项不通过，先修兼容问题，不进入加壳阶段。

## 五、阶段 3：VMProtect 加壳

对 `dist_nuitka/run_app.dist/run_app.exe` 加壳：

1. VMProtect 新建工程，添加 exe；
2. 勾选保护选项：
   - Packing
   - Import protection
   - Resource protection
   - Debugger detection
   - Integrity check
   - Virtualization tools detection
3. **不要**加壳：Playwright 的 `node.exe`、PySide6 插件 DLL、onnxruntime DLL、`runtime/browser` 下的任何文件；
4. 编译输出替换原 exe，保留未加壳版本用于对比；
5. 每次发版重新加壳；如使用授权锁，后台 `.vmp` 必须与加壳用的同一份。

说明：Nuitka 的 exe 没有 `VMProtectBegin/End` 标记，因此这一步只有“整体加壳 + 反调试 + 完整性校验”，**没有函数级虚拟化**。函数级虚拟化放到阶段 4。

### 加壳后验证

- 冷启动 3 次以上；
- 浏览器/OCR/私信/采集各跑一次；
- `strings run_app.exe | findstr selector_tables_src` 应为空；
- Windows Defender 与常见杀软扫描（VMP 特征明显，可能被隔离）；
- 若被杀软误报，记录拦截名称，评估是否值得继续。

## 六、阶段 4（可选）：C 扩展 + Kauth VMP 授权锁

只有“整体加壳”不够时再做。目标：把最关键的一小段逻辑藏进原生层，并用授权锁控制执行。

1. 写一个 C DLL（MSVC x64，运行时 `/MT`），用 `KAUTH_VMP_BEGIN_LOCK("...")` 包住：
   - 选择器密文解密；
   - 票据签名/HMAC 派生；
   - 设备指纹生成。
2. 用 `VMProtectSDK64.lib` 的 `VMProtectBeginUltra/End` 标记关键函数，才有函数级虚拟化；
3. 登录走 ka-simple-c（`hardwareId` + `vmpSerial`），`kauth_vmp_set_serial` 设锁；
4. Python 侧通过 ctypes 调用 DLL，只接收“业务必需数据”，不接收“是否授权”的布尔值；
5. **先做 C 层，再到 Kauth 后台开启「VMP授权」**——开启后客户端必须携带 `hardwareId` 并成功签发序列号才能登录，现有 Python 客户端会被全部拒绝。

## 七、对日常开发的影响

| 方面 | 影响 |
|---|---|
| 改源码 | 不受影响，继续 `python run_app.py` 调试 |
| 发布 | 每次发版要 Nuitka 编译（几分钟到十几分钟）+ VMP 加壳 |
| 调试打包版 | 崩溃是 C 层堆栈，定位更难；建议保留未加壳的 Nuitka 版本用于测试 |
| 动态特性 | Nuitka 对 `eval`、动态导入、`__file__` 路径推导更严格；新增此类代码要单独在 Nuitka 下验证 |
| 版本号 | `app_version` 与 VMP 的 `--file-version` 要同步改 |

建议流程：

```bat
:: 日常开发
python run_app.py

:: 发布候选（不加壳，方便排查）
build_nuitka.bat

:: 正式发布
对 dist_nuitka 的 exe 跑一次 VMProtect
```

## 八、风险与回滚

| 风险 | 应对 |
|---|---|
| Nuitka 与 Playwright/onnxruntime/PySide6 兼容问题 | 阶段 2 逐项验证，不通过不进入加壳 |
| `sys.frozen` 判断失效 | 构建后立即检查数据目录与闸门；必要时加 `__compiled__` 兜底 |
| 杀软误报/隔离 | 干净机器实测；记录拦截项；必要时评估放弃加壳 |
| VMP 加壳导致启动失败 | 保留未加壳 exe，加壳失败直接回退 |
| 每次发版重打壳 | 写进发布流程，固定 `.vmp` 文件 |
| 授权锁开错顺序 | 必须先有 C 层再开后台开关，否则全员登录失败 |

**回滚**：三个阶段的产物都在独立目录（`dist/` 与 `dist_nuitka/`），源码不动，随时可发布原 PyInstaller 版本。

## 九、工作量估算

| 阶段 | 工作量 |
|---|---|
| 阶段 1 Nuitka 编译 + 兼容性 | 1–2 天 |
| 阶段 2 回归 | 半天 |
| 阶段 3 VMP 加壳 + 验证 | 半天到 1 天 |
| 阶段 4 C 扩展 + 授权锁 | 3–5 天 |

## 十、待确认事项

1. 是否允许安装 Nuitka 与 MSVC 构建工具（新增依赖）；
2. 阶段 4 的 VMP 授权锁是否要做（决定是否写 C 层，以及后台开关何时能开）；
3. 发布时是否接受“每次发版重新编译+加壳”的流程成本。
