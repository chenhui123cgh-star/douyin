# -*- coding: utf-8 -*-
"""一键打包（含 launcher 重编译）：用 os.walk + copy2 手动同步目录，绕开
shutil.copytree 在中文路径下的卡死 bug 与批量删除保护。

流程：编译 launcher(英文路径) -> 同步源码 -> Nuitka 编译主程序(全新时间戳目录)
      -> runtime -> gate dll -> VMP 加壳 -> 单文件 -> 替换桌面(AI客信通.exe)。
用 C:\Program Files\python\python.exe 运行（打包机 Python 3.8.6）。
"""
import os
import shutil
import subprocess
import time

ROOT = r"E:\抖鲸私信助手"
BUILD = r"E:\dyops_build"
LAUNCHER_SRC = os.path.join(BUILD, "launcher_src")
VMP = r"C:\Program Files\VMProtect Ultimate\VMProtect_Con.exe"
PY = r"C:\Program Files\python\python.exe"
MINGW = r"C:\Users\HP\msys64\msys64\mingw64\bin"
CCACHE = r"C:\Users\HP\ccache"
JOBS = os.environ.get("NUITKA_JOBS", "2")
OUT_DIR = "dist_release_" + time.strftime("%Y%m%d_%H%M%S")
DIST = os.path.join(BUILD, OUT_DIR, "run_app.dist")
EXE_NAME = "AI客信通.exe"
OLD_EXE_NAME = "抖鲸私信助手.exe"


def log(msg):
    print("[INFO] %s" % msg, flush=True)


def sync_dir(src, dst, ignore_dirs=(), ignore_files=(), ignore_ext=(".pyc", ".pyo")):
    """用 os.walk + copy2 手动同步目录（增量覆盖，不删除）。"""
    n = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in ignore_dirs]
        rel = os.path.relpath(root, src)
        target_dir = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target_dir, exist_ok=True)
        for f in files:
            if f in ignore_files or f.endswith(ignore_ext):
                continue
            shutil.copy2(os.path.join(root, f), os.path.join(target_dir, f))
            n += 1
    return n


def run(cmd, cwd=None, env=None, desc=""):
    log("执行: %s" % desc)
    print("  $ " + " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=cwd, env=env)
    if r.returncode != 0:
        raise SystemExit("[FAIL] %s (exit %d)" % (desc, r.returncode))


def base_env():
    env = os.environ.copy()
    env["PATH"] = ";".join(
        [CCACHE, MINGW, r"C:\Program Files\python", r"C:\Program Files\python\Scripts", env["PATH"]]
    )
    env["NUITKA_JOBS"] = JOBS
    return env


t0 = time.time()

log("=== 第1步 编译 launcher（英文路径，含数据迁移逻辑 + 图标）===")
os.makedirs(LAUNCHER_SRC, exist_ok=True)
shutil.copy2(os.path.join(ROOT, "tools", "launcher.py"), os.path.join(LAUNCHER_SRC, "launcher.py"))
shutil.copy2(os.path.join(ROOT, "tools", "ed25519_pure.py"), os.path.join(LAUNCHER_SRC, "ed25519_pure.py"))
shutil.copy2(os.path.join(ROOT, "src", "dyops", "assets", "whale.ico"), os.path.join(LAUNCHER_SRC, "app.ico"))
launcher_out = "build_v6"
run(
    [
        PY, "-m", "nuitka", "--onefile", "--mingw64", "--assume-yes-for-downloads",
        "--windows-console-mode=disable", "--windows-icon-from-ico=app.ico",
        "--include-module=ed25519_pure",
        "--output-dir=" + launcher_out, "--output-filename=launcher.exe", "launcher.py",
    ],
    cwd=LAUNCHER_SRC, env=base_env(), desc="nuitka launcher",
)
launcher_exe = os.path.join(LAUNCHER_SRC, launcher_out, "launcher.exe")
if not os.path.isfile(launcher_exe):
    raise SystemExit("[FAIL] launcher.exe 未生成")
shutil.copy2(launcher_exe, os.path.join(ROOT, "tools", "launcher.exe"))
log("    launcher.exe 已覆盖 tools/launcher.exe（%.1f MB）" % (os.path.getsize(launcher_exe) / 1024 / 1024))

log("=== 第2步 同步源码 ===")
n = sync_dir(os.path.join(ROOT, "src"), os.path.join(BUILD, "src"), ignore_dirs=("__pycache__",))
shutil.copy2(os.path.join(ROOT, "run_app.py"), os.path.join(BUILD, "run_app.py"))
log("    同步 %d 个源码文件" % n)

log("=== 第3步 Nuitka 编译主程序（输出到全新目录 %s）===" % OUT_DIR)
env = base_env()
env["PYTHONPATH"] = os.path.join(BUILD, "src")
nuitka_cmd = [
    PY, "-m", "nuitka", "--standalone", "--assume-yes-for-downloads", "--mingw64",
    "--jobs=%s" % JOBS,
    "--enable-plugin=pyside6",
    "--include-package=dyops", "--include-package=playwright",
    "--include-package=ddddocr", "--include-package=onnxruntime",
    "--include-package-data=playwright", "--include-package-data=ddddocr",
    "--include-data-dir=src/dyops/assets=dyops/assets",
    "--nofollow-import-to=dyops.selector_tables_src",
    "--nofollow-import-to=PyInstaller", "--nofollow-import-to=pytest",
    "--nofollow-import-to=sympy", "--nofollow-import-to=mpmath",
    "--nofollow-import-to=onnxruntime.transformers",
    "--windows-icon-from-ico=src/dyops/assets/whale.ico",
    "--windows-console-mode=disable", "--python-flag=-OO",
    "--file-description=AI客信通", "--product-name=AI客信通", "--company-name=AI客信通",
    "--file-version=1.0.3", "--product-version=1.0.3",
    "--output-dir=" + OUT_DIR, "run_app.py",
]
run(nuitka_cmd, cwd=BUILD, env=env, desc="nuitka compile")

log("=== 第4步 复制浏览器 runtime ===")
n = sync_dir(os.path.join(ROOT, "runtime", "browser"), os.path.join(DIST, "runtime", "browser"))
log("    runtime %d 个文件" % n)

log("=== 第5步 构建 gate dll ===")
run([PY, os.path.join(ROOT, "native", "build_gate.py"), "--vmp"], cwd=ROOT, desc="build_gate --vmp")
shutil.copy2(os.path.join(ROOT, "native", "dyops_gate64.dll"), os.path.join(DIST, "dyops_gate64.dll"))

log("=== 第6步 准备加壳输入 ===")
shutil.copy2(os.path.join(DIST, "run_app.exe"), os.path.join(DIST, "run_app_orig.exe"))
shutil.copy2(
    os.path.join(ROOT, "dist_nuitka", "run_app.exe.vmp"),
    os.path.join(DIST, "run_app_orig.exe.vmp"),
)

log("=== 第7步 VMP 加壳 ===")
run([VMP, "run_app_orig.exe", "run_app.exe", "-pf", "run_app_orig.exe.vmp"],
    cwd=DIST, desc="vmprotect pack")

log("=== 第8步 复制到 dist_nuitka（增量覆盖）===")
dest = os.path.join(ROOT, "dist_nuitka", "run_app.dist")
n = sync_dir(
    DIST, dest,
    ignore_dirs=("data",),
    ignore_files=("run_app_orig.exe", "run_app_orig.exe.vmp"),
)
log("    复制 %d 个文件到 dist_nuitka" % n)

log("=== 第9步 打单文件 ===")
run([PY, os.path.join(ROOT, "tools", "make_sfx.py")], cwd=ROOT, desc="make_sfx")

log("=== 第10步 替换桌面 ===")
src_exe = os.path.join(ROOT, "dist_nuitka", EXE_NAME)
desktop = os.path.join(r"C:\Users\HP\Desktop", EXE_NAME)
if not os.path.isfile(src_exe):
    raise SystemExit("[FAIL] 产物缺失: %s" % src_exe)
ts = time.strftime("%Y%m%d_%H%M")
if os.path.exists(desktop):
    shutil.copy2(desktop, desktop + ".bak_" + ts)
shutil.copy2(src_exe, desktop)
# 旧版桌面团标：备份重命名，避免和新版混淆
old_desktop = os.path.join(r"C:\Users\HP\Desktop", OLD_EXE_NAME)
if os.path.exists(old_desktop):
    shutil.move(old_desktop, old_desktop + ".bak_" + ts)
    log("    旧版 %s 已改名为 .bak_%s" % (OLD_EXE_NAME, ts))

log("=== 完成，耗时 %.1f 分钟 ===" % ((time.time() - t0) / 60.0))
log("桌面: %s (%.1f MB)" % (desktop, os.path.getsize(desktop) / 1024 / 1024))
