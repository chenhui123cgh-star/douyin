"""一键配置源码运行 / 打包加壳所需环境。

设计原则（对应 AGENTS.md §1「不得引入副作用」）：
- **只补缺，不动已有的**。已装包版本低于 requirements 下限时只提示，不擅自升级：
  实测本机 requests 2.24 / rsa 4.6 / pycryptodome 3.9.8 都低于声明下限，
  但卡密校验一直正常，盲目升级反而可能把能用的环境弄坏。要强制升级显式加 --strict。
- **缺什么说清楚，不猜**。VMP 是商业软件，没法自动装，脚本只检查并给出路径要求。
- 默认只检查不安装；加 --yes 才真正执行，避免误伤生产机。

用法：
    python tools/setup_env.py --check      # 只体检，不装任何东西（推荐先跑这个）
    python tools/setup_env.py              # 体检 + 交互确认后安装
    python tools/setup_env.py --yes        # 不问，直接装缺的
    python tools/setup_env.py --token ghp_xxx   # 顺带下浏览器内核
"""
from __future__ import annotations

import argparse
import importlib.metadata
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQ_FILE = ROOT / "requirements.txt"
CHROME_EXE = ROOT / "runtime" / "browser" / "chrome-win64" / "chrome.exe"
SEALED = ROOT / "src" / "dyops" / "_kauth_secret.py"
SIGN_KEY = ROOT / "data" / "release_signing_key.pem"
VMP_DEFAULT = r"C:\Program Files\VMProtect Ultimate\VMProtect_Con.exe"
PRODUCT_KEY = ROOT / "build_out" / "product_key.vmp"
MIN_PY = (3, 8)
# 上限：requirements 里的 ddddocr==1.5.6 声明 Requires-Python <3.13，
# 3.13 上 pip 会直接报 No matching distribution found（新机器实测踩到过）。
MAX_PY = (3, 12)

# pip 发行名 -> import 名，用来在缺包时给出真实的 import 错误对应关系
IMPORT_NAMES = {
    "PySide6": "PySide6",
    "playwright": "playwright",
    "numpy": "numpy",
    "Pillow": "PIL",
    "ddddocr": "ddddocr",
    "onnxruntime": "onnxruntime",
    "opencv-python-headless": "cv2",
    "requests": "requests",
    "rsa": "rsa",
    "pycryptodome": "Crypto",
}

KAUTH_ENVS = (
    "DYOPS_KAUTH_DOMAIN",
    "DYOPS_KAUTH_PROGRAM_ID",
    "DYOPS_KAUTH_SECRET",
    "DYOPS_KAUTH_PUBLIC_KEY",
)

OK = "[OK]"
WARN = "[!]"
FAIL = "[X]"
SKIP = "[-]"


def _say(mark: str, msg: str) -> None:
    print("%s %s" % (mark, msg), flush=True)


def _parse_ver(text: str) -> tuple:
    """取出开头的数字段用于比较；'6.6.3.1' -> (6,6,3,1)，'2.8.10.post' -> (2,8,10)。"""
    parts = []
    for chunk in str(text).split("."):
        m = re.match(r"^(\d+)", chunk.strip())
        if not m:
            break
        parts.append(int(m.group(1)))
    return tuple(parts) or (0,)


def _cmp(a: tuple, b: tuple) -> int:
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def _read_specs() -> list:
    """从 requirements.txt 读依赖，保持单一数据源，避免脚本和清单两头维护。"""
    specs = []
    for raw in REQ_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(.*)$", line)
        if not m:
            continue
        specs.append((m.group(1), m.group(2).strip()))
    return specs


def _satisfies(version: str, spec: str) -> bool:
    """只处理 requirements.txt 里实际出现的 ==/>=/<=/</> 组合。"""
    if not spec:
        return True
    cur = _parse_ver(version)
    for piece in spec.split(","):
        piece = piece.strip()
        if not piece:
            continue
        m = re.match(r"^(==|>=|<=|>|<)\s*([0-9A-Za-z.\-*]+)$", piece)
        if not m:
            continue
        op, want = m.group(1), m.group(2)
        if "*" in want:
            head = want.split("*")[0].rstrip(".")
            if not version.startswith(head):
                return False
            continue
        want_v = _parse_ver(want)
        c = _cmp(cur, want_v)
        if op == "==" and c != 0:
            return False
        if op == ">=" and c < 0:
            return False
        if op == "<=" and c > 0:
            return False
        if op == ">" and c <= 0:
            return False
        if op == "<" and c >= 0:
            return False
    return True


def _installed(name: str):
    try:
        return importlib.metadata.version(name)
    except Exception:  # noqa: BLE001 - 未安装就是 None，不用区分异常类型
        return None


def step_python() -> bool:
    print("\n=== [1/6] Python 版本 ===")
    cur = sys.version_info
    node = (cur.major, cur.minor)
    if node < MIN_PY:
        _say(FAIL, "当前 Python %d.%d，项目要求 >= %d.%d" % (cur.major, cur.minor, *MIN_PY))
        _say("", "  打包机实测用 3.8.6；3.9+ 理论可跑，但 Nuitka 产物未验证。")
        return False
    if node > MAX_PY:
        _say(FAIL, "当前 Python %d.%d 超出可用范围（%d.%d ~ %d.%d）"
             % (cur.major, cur.minor, MIN_PY[0], MIN_PY[1], MAX_PY[0], MAX_PY[1]))
        _say("", "  原因：requirements.txt 里 pin 的 ddddocr==1.5.6 声明 Requires-Python <3.13，")
        _say("", "  在 3.13 上 pip 只会报 No matching distribution found，装不上去。")
        _say("", "  处理：装 Python 3.8.6（与打包机一致，最稳）或 3.10 / 3.12，")
        _say("", "        再用该版本的 python.exe 运行本脚本（或把它加进 PATH 后重跑）。")
        return False
    _say(OK, "Python %s" % sys.version.split()[0])
    _say("", "  解释器：%s" % sys.executable)
    return True


def step_deps(check_only: bool, auto_yes: bool, strict: bool, mirror: str) -> bool:
    print("\n=== [2/6] Python 依赖 ===")
    node = (sys.version_info.major, sys.version_info.minor)
    if node < MIN_PY or node > MAX_PY:
        _say(SKIP, "Python %d.%d 不在可用范围，跳过依赖安装" % node)
        _say("", "  先按 [1/6] 的提示换 Python 版本，否则 ddddocr==1.5.6 一定装不上。")
        return False
    specs = _read_specs()
    missing, outdated, ready = [], [], []
    for name, spec in specs:
        have = _installed(name)
        if have is None:
            missing.append((name, spec))
        elif not _satisfies(have, spec):
            outdated.append((name, have, spec))
        else:
            ready.append((name, have))

    for name, have in ready:
        _say(OK, "%s %s" % (name, have))
    for name, have, spec in outdated:
        _say(WARN, "%s %s 低于声明 %s（本机实测可能照常可用）" % (name, have, spec))
    for name, spec in missing:
        _say(FAIL, "%s 未安装（需要 %s）" % (name, spec or "任意版本"))

    to_install = list(missing)
    if strict:
        to_install += [(n, s) for n, _, s in outdated]
    elif outdated:
        _say(SKIP, "版本偏低项默认不升级；确认要升请加 --strict")

    if not to_install:
        _say(OK, "依赖齐全，共 %d 个" % len(specs))
        return True
    if check_only:
        _say(FAIL, "缺 %d 个依赖，去掉 --check 再跑才会安装" % len(to_install))
        return False

    pkgs = []
    for name, spec in to_install:
        pkgs.append(name if not spec else name + spec)
    cmd = [sys.executable, "-m", "pip", "install"] + pkgs
    if mirror:
        cmd += ["-i", mirror]
    print("\n  将执行：%s" % " ".join(cmd))
    if not auto_yes:
        try:
            if input("  继续？[y/N] ").strip().lower() not in ("y", "yes"):
                _say(SKIP, "已取消安装")
                return False
        except EOFError:
            _say(SKIP, "非交互环境，已取消；加 --yes 可直接安装")
            return False
    rc = subprocess.call(cmd)
    if rc != 0:
        _say(FAIL, "pip 安装失败（exit %d）" % rc)
        return False
    _say(OK, "依赖安装完成")
    return True


def step_browser(check_only: bool, token: str, skip: bool) -> bool:
    print("\n=== [3/6] 浏览器内核 ===")
    if CHROME_EXE.is_file():
        mb = CHROME_EXE.stat().st_size / 1024 / 1024
        _say(OK, "内核已就位：%s（%.1f MB）" % (CHROME_EXE.relative_to(ROOT), mb))
        count = sum(1 for _ in (ROOT / "runtime" / "browser").rglob("*") if _.is_file())
        _say("", "  目录文件数：%d（完整包应为 92）" % count)
        return True
    if skip:
        _say(SKIP, "已跳过内核下载")
        return False

    _say(FAIL, "缺少浏览器内核：%s" % CHROME_EXE.relative_to(ROOT))
    _say("", "  仓库不放内核（chrome.dll 254MB 超过 GitHub 单文件限制），需从私有仓库 Release 下载。")
    tok = token or os.environ.get("DYOPS_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not tok:
        _say(WARN, "未检测到 GitHub token（DYOPS_GITHUB_TOKEN / GITHUB_TOKEN / GH_TOKEN）")
        _say("", "  私有仓库匿名下载会 404，必须提供 token。")
        return False
    if check_only:
        _say(FAIL, "有 token 但处于 --check 模式，未执行下载")
        return False

    cmd = [sys.executable, str(ROOT / "tools" / "fetch_browser.py"), "--token", tok]
    print("\n  将执行：python tools/fetch_browser.py --token ***")
    rc = subprocess.call(cmd, cwd=str(ROOT))
    if rc != 0:
        _say(FAIL, "内核下载失败（exit %d）" % rc)
        return False
    _say(OK, "内核下载完成")
    return CHROME_EXE.is_file()


def step_auth(check_only: bool, auto_yes: bool) -> bool:
    print("\n=== [4/6] 授权配置 ===")
    if SEALED.is_file():
        _say(OK, "密封模块存在：src/dyops/_kauth_secret.py")
        return True
    _say(WARN, "缺少密封模块 src/dyops/_kauth_secret.py（.gitignore 排除，源码包不含）")
    have = [k for k in KAUTH_ENVS if os.environ.get(k)]
    if len(have) == len(KAUTH_ENVS):
        _say(OK, "改用环境变量提供授权：%s" % ", ".join(KAUTH_ENVS))
        _say("", "  环境变量优先级高于密封模块，程序可直接运行。")
        return True
    if check_only:
        _say(FAIL, "授权配置不全（环境变量只找到 %d/%d 项）" % (len(have), len(KAUTH_ENVS)))
        _say("", "  二选一补齐：")
        _say("", "    a) 设置 4 个环境变量：%s" % " / ".join(KAUTH_ENVS))
        _say("", "    b) 去掉 --check 后按提示交互填写，自动生成密封模块")
        _say("", "  缺失时程序能开窗，但卡密校验会报「授权服务配置异常」，功能不可用。")
        return False

    # 交互式逐个输入，生成 _kauth_secret.py。值不落盘明文，只写进密封模块。
    print("  下面逐个填写授权信息（与卡密平台对接的 4 个值），直接回车跳过该字段。")
    print("  这些值只写进密封模块 src/dyops/_kauth_secret.py，不会打印、不落明文日志。")
    if not auto_yes:
        try:
            if input("  现在填写？[y/N] ").strip().lower() not in ("y", "yes"):
                _say(SKIP, "已跳过授权填写；稍后可手动设环境变量或跑 seal_kauth_secret.py")
                return False
        except EOFError:
            _say(SKIP, "非交互环境无法逐项填写；请设好 4 个环境变量或用 --yes 配合 env 重跑")
            return False

    prompts = (
        ("DYOPS_KAUTH_DOMAIN", "接口域名（如 https://api.xxx.cn）"),
        ("DYOPS_KAUTH_PROGRAM_ID", "程序 ID"),
        ("DYOPS_KAUTH_SECRET", "商户密钥（>=16 位）"),
        ("DYOPS_KAUTH_PUBLIC_KEY", "RSA 公钥（可跳过）"),
    )
    values = {}
    for env_name, label in prompts:
        default = os.environ.get(env_name, "").strip()
        hint = " [已读环境变量]" if default else ""
        if default:
            values[env_name] = default
            print("  %s：%s%s" % (label, ("已就位" if env_name != "DYOPS_KAUTH_SECRET" else "已就位（长度 %d）" % len(default)), hint))
            continue
        try:
            raw = input("  %s：" % label)
        except EOFError:
            raw = ""
        raw = raw.strip()
        if raw:
            values[env_name] = raw
            print("    已记录（不回显内容）")

    # secret 必填且 >=16 位，否则 seal 脚本会拦
    secret = values.get("DYOPS_KAUTH_SECRET", "")
    if not secret:
        _say(FAIL, "商户密钥未填写，无法生成密封模块")
        _say("", "  稍后可设环境变量 DYOPS_KAUTH_SECRET 后跑 tools\\seal_kauth_secret.py")
        return False
    if len(secret) < 16:
        _say(FAIL, "商户密钥长度 %d < 16，与 SDK 的 AES-128 取键方式不一致" % len(secret))
        return False

    env = os.environ.copy()
    for name, value in values.items():
        env[name] = value
    rc = subprocess.call(
        [sys.executable, str(ROOT / "tools" / "seal_kauth_secret.py")],
        cwd=str(ROOT), env=env,
    )
    if rc != 0 or not SEALED.is_file():
        _say(FAIL, "密封模块生成失败（exit %d）" % rc)
        return False
    _say(OK, "已生成 src/dyops/_kauth_secret.py（卡密平台对接信息已密封）")
    return True


def step_toolchain() -> bool:
    print("\n=== [5/6] 打包加壳工具链 ===")
    all_ok = True

    rc = subprocess.call(
        [sys.executable, "-m", "nuitka", "--version"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if rc == 0:
        try:
            out = subprocess.check_output(
                [sys.executable, "-m", "nuitka", "--version"], stderr=subprocess.STDOUT
            ).decode("utf-8", "replace")
            ver = out.split("Commercial")[0].replace("Nuitka", "").strip().strip(":")
            _say(OK, "Nuitka %s" % ver)
        except Exception:  # noqa: BLE001
            _say(OK, "Nuitka 可用")
    else:
        _say(FAIL, "Nuitka 未安装（不在 requirements.txt 里，打包必需）")
        _say("", "  补装：%s -m pip install \"nuitka==2.8.10\"" % sys.executable)
        all_ok = False

    vmp = os.environ.get("DYOPS_VMP") or VMP_DEFAULT
    if Path(vmp).is_file():
        _say(OK, "VMProtect：%s" % vmp)
    else:
        _say(FAIL, "VMProtect 未找到：%s" % vmp)
        _say("", "  商业软件，脚本无法自动安装。装好后可设环境变量 DYOPS_VMP 指向 VMProtect_Con.exe。")
        all_ok = False

    _say(OK, "mingw64 gcc：由 Nuitka 的 --mingw64 --assume-yes-for-downloads 自动准备")
    ccache_dir = Path(os.environ.get("DYOPS_CCACHE") or r"C:\Users\HP\ccache")
    ccache_exe = ccache_dir / "ccache.exe"
    if ccache_exe.is_file():
        _say(OK, "ccache：%s（可选，只影响重复编译速度）" % ccache_exe)
    else:
        _say(SKIP, "ccache 未安装：可选，不影响产物")
        _say("", "  二次打包真正省时间的是复用编译目录 + .o 增量（build_pack.py 已内置），")
        _say("", "  不是 ccache；要装可 winget install ccache 后设 DYOPS_CCACHE 指向其目录。")

    if SIGN_KEY.is_file():
        _say(OK, "载荷签名私钥存在：data/release_signing_key.pem")
    else:
        _say(WARN, "缺少载荷签名私钥 data/release_signing_key.pem")
        _say("", "  没有它 make_sfx 无法给 run_app.exe 签名，打不出可分发的单文件。")
        _say("", "  该私钥只保存在发布机，需自行备份带过来，源码包不含（安全设计）。")
        all_ok = False

    gate = ROOT / "native" / "build_gate.py"
    if gate.is_file():
        _say(OK, "门禁 DLL 构建脚本存在：native/build_gate.py")
    else:
        _say(FAIL, "缺少 native/build_gate.py")
        all_ok = False

    # 产品密钥：gate dll 加壳时要把它里面的 LicenseManager 节点写进工程文件，
    # 缺了 VMP 会因静态导入授权 API 而失败（build_gate.py 里是这么兜底的）。
    if PRODUCT_KEY.is_file():
        _say(OK, "产品密钥存在：build_out/product_key.vmp")
    else:
        _say(FAIL, "缺少产品密钥 build_out/product_key.vmp")
        _say("", "  没有它 gate dll 加不了壳（授权 API 静态导入会失败），打包会在第 5 步中断。")
        _say("", "  含 RSA 私钥，只保存在发布机，需自行带过来，源码包不含（安全设计）。")
        all_ok = False

    # 主程序加壳工程文件：build_pack.py 缺失时按内置模板现场生成，不算阻断项。
    if (ROOT / "dist_nuitka" / "run_app.exe.vmp").is_file():
        _say(OK, "主程序加壳工程文件存在：dist_nuitka/run_app.exe.vmp")
    else:
        _say(SKIP, "dist_nuitka/run_app.exe.vmp 不存在：打包时会按模板自动生成，无需处理")
    return all_ok


def step_smoke() -> bool:
    print("\n=== [6/6] 冒烟验证 ===")
    src = str(ROOT / "src")
    code = (
        "import sys; sys.path.insert(0, %r);"
        "import dyops.main;"
        "import dyops.browser;"
        "import dyops.chat_embed;"
        "print('import ok')" % src
    )
    rc = subprocess.call([sys.executable, "-c", code], cwd=str(ROOT))
    if rc != 0:
        _say(FAIL, "导入失败，环境仍不完整")
        return False
    _say(OK, "核心模块导入正常（dyops.main / browser / chat_embed）")
    return True


def step_pack_guide() -> None:
    """末尾追加：新设备如何配置打包（含哪些东西必须从发布机带过来）。"""
    print("\n" + "=" * 62)
    print(" 新设备配置打包 · 操作步骤")
    print("=" * 62)
    print("""
能自动装的部分，本脚本已经覆盖（Python 版本提示、pip 依赖、Nuitka、浏览器内核）。

但「打包出可分发 exe」还依赖三样【发布机专属】的东西，脚本无法自动生成，
必须从发布机手动拷贝到新设备对应位置：

  1) VMProtect（商业软件）
     默认位置：C:\\Program Files\\VMProtect Ultimate\\VMProtect_Con.exe
     装好后设环境变量 DYOPS_VMP 指向它（build_pack.py 第 5 步加壳要用）。

  2) 载荷签名私钥
     目标位置：data\\release_signing_key.pem
     没有它 make_sfx 无法给 run_app.exe 签名，打不出可分发的单文件。
     该私钥只保存在发布机（安全设计），源码包故意不含。

  3) 产品密钥
     目标位置：build_out\\product_key.vmp
     含 RSA 私钥，gate dll 加壳时 VMP 静态导入授权 API 要用，缺了打包
     会在「第 5 步 构建 gate dll」中断。只保存在发布机，源码包故意不含。

补完这三样后，在项目根目录执行：

    python build_pack.py

它会按 10 步走：编译 launcher -> 同步源码 -> Nuitka 编译主程序 -> 复制浏览器
runtime -> 构建 gate dll -> 准备加壳输入 -> VMP 加壳 -> 复制到 dist_nuitka ->
打单文件 -> 替换桌面 AI客信通.exe。

提示：
  - 首次打包会全新编译 774 个 .c/.o，机器慢可能要 1 小时以上；二次打包走
    build_pack.py 内置的 .o 增量复用，会快很多。
  - 只有「跑源码」需求、不打包的话，这三样都不需要。
""")


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - 老解释器没有 reconfigure，退回默认编码即可
        pass

    p = argparse.ArgumentParser(description="一键配置抖鲸私信助手的运行/打包环境")
    p.add_argument("--check", action="store_true", help="只体检，不安装任何东西")
    p.add_argument("--yes", action="store_true", help="不询问，直接安装缺失项")
    p.add_argument("--strict", action="store_true", help="连版本偏低的一起升级（可能影响现有环境）")
    p.add_argument("--mirror", default="", help="pip 镜像地址，如 https://pypi.tuna.tsinghua.edu.cn/simple")
    p.add_argument("--token", default="", help="GitHub token（私有仓库下载内核用）")
    p.add_argument("--skip-browser", action="store_true", help="跳过浏览器内核下载")
    p.add_argument("--skip-deps", action="store_true", help="跳过 Python 依赖安装")
    args = p.parse_args(argv)

    print("=" * 62)
    print(" 抖鲸私信助手 · 环境配置")
    print(" 项目目录：%s" % ROOT)
    print(" 模式：%s" % ("只体检（--check）" if args.check else "体检 + 安装"))
    print("=" * 62)

    results = {}
    results["Python"] = step_python()
    results["依赖"] = True if args.skip_deps else step_deps(
        args.check, args.yes, args.strict, args.mirror
    )
    if args.skip_deps:
        _say(SKIP, "\n=== [2/6] Python 依赖：已跳过 ===")
    results["内核"] = step_browser(args.check, args.token, args.skip_browser)
    results["授权"] = step_auth(args.check, args.yes)
    results["打包工具链"] = step_toolchain()
    results["冒烟"] = step_smoke()

    print("\n" + "=" * 62)
    print(" 结果汇总")
    print("=" * 62)
    for key, ok in results.items():
        _say(OK if ok else FAIL, key)

    can_run = results["Python"] and results["依赖"] and results["内核"] and results["授权"]
    can_pack = can_run and results["打包工具链"]
    print("-" * 62)
    print(" 能跑源码任务：%s" % ("是" if can_run else "否"))
    print(" 能打包加壳　：%s" % ("是" if can_pack else "否"))
    if not can_pack:
        print(" 未就绪项见上方 [X]，逐条补齐后重跑本脚本即可。")
    print("=" * 62)

    # 末尾始终附上新设备配置打包的步骤说明
    step_pack_guide()

    return 0 if (can_run and can_pack) else 1


if __name__ == "__main__":
    raise SystemExit(main())
