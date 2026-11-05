# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir 目录模式）。

为什么用 onedir 而不是 onefile：
- 本项目依赖 PySide6 + Playwright(含 node 驱动)，体积大；
  onefile 每次启动都要把几百 MB 解压到临时目录，启动要等好几秒；
- onedir 直接启动，1~2 秒进界面，更新时也只需替换变动文件；
- 交付时把整个 dist 目录压成 zip/安装包即可，用户双击 exe 就能用，无需装 Python。

构建：
    python -m PyInstaller build.spec --noconfirm
产物：
    dist/抖鲸私信助手/抖鲸私信助手.exe
"""

from pathlib import Path
import shutil
import sys

from PyInstaller.utils.hooks import collect_all

PROJECT_ROOT = Path(SPECPATH).resolve()
SRC_ROOT = PROJECT_ROOT / "src"

# 浏览器内核：必须先落到 runtime/browser（源码运行时也用它），
# 打包后再整个目录搬到 exe 旁边，程序按「exe 目录/runtime/browser」找内核。
sys.path.insert(0, str(PROJECT_ROOT / "tools"))
try:
    import bundle_browser

    if bundle_browser.find_source() or bundle_browser.TARGET_DIR.is_dir():
        bundle_browser.main([])
    else:
        print("[warn] 没找到 Chromium 内核，打包产物将依赖用户本机浏览器"
              "（先跑：python -m playwright install chromium）")
    BUNDLE_DIR = bundle_browser.PROJECT_ROOT / "runtime" / "browser"
except Exception as error:  # 内核准备失败不阻断打包，但要让用户看见
    print("[warn] 内核准备失败：{}".format(error))
    BUNDLE_DIR = None

# Playwright 自带 node 驱动，必须一起打进去，否则运行时无法驱动浏览器
playwright_datas, playwright_binaries, playwright_hidden = collect_all("playwright")

# ddddocr 的 onnx 模型是包内数据文件，不打进去运行时就报「模型不存在」；
# onnxruntime 带原生 DLL，也必须显式收集，否则 exe 启动后识别直接失败。
ddddocr_datas, ddddocr_binaries, ddddocr_hidden = collect_all("ddddocr")
onnx_datas, onnx_binaries, onnx_hidden = collect_all("onnxruntime")

datas = [
    (str(SRC_ROOT / "dyops" / "assets"), "dyops/assets"),
] + playwright_datas + ddddocr_datas + onnx_datas

binaries = playwright_binaries + ddddocr_binaries + onnx_binaries

hiddenimports = playwright_hidden + ddddocr_hidden + onnx_hidden + [
    "dyops.main",
    "dyops.ui",
    "dyops.auto_verify",
]

# 商户密钥密封模块：只有生成过（python tools\seal_kauth_secret.py）才收集，
# 没生成时不写进 hiddenimports，避免 PyInstaller 报「模块不存在」。
_secret_module = SRC_ROOT / "dyops" / "_kauth_secret.py"
if _secret_module.is_file():
    hiddenimports.append("dyops._kauth_secret")
else:
    print("[warn] 没找到 dyops/_kauth_secret.py：打包产物将缺少商户密钥，"
          "启动会提示「商户密钥缺失」。先跑 tools\\seal_kauth_secret.py。")

excludes = [
    "tkinter",
    "matplotlib",
    "pandas",
    "scipy",
    # 选择器明文库绝不进产物：打包后只剩 selector_tables.py 里的密文，
    # 必须用远程变量 dyops.key 解密。这里少一行，选择器就明文躺在 exe 里。
    "dyops.selector_tables_src",
    "selector_tables_src",
    "tools",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.QtMultimedia",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtTest",
    "tests",
]

a = Analysis(
    [str(PROJECT_ROOT / "run_app.py")],
    pathex=[str(SRC_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="抖鲸私信助手",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(SRC_ROOT / "dyops" / "assets" / "whale.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="抖鲸私信助手",
)

# 把内核搬到 exe 旁边（不进 _internal）。
# 为什么不用 datas：PyInstaller 的 datas 会落到 _internal/ 下，而 config 是按
# 「exe 所在目录/runtime/browser」找内核的——放 _internal 里就找不到了。
# 放在外层还有个好处：用户能看到、能单独替换内核，不影响程序本体。
if BUNDLE_DIR and BUNDLE_DIR.is_dir():
    target = Path(DISTPATH) / "抖鲸私信助手" / "runtime" / "browser"
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(BUNDLE_DIR, target)
    print("[ok] 浏览器内核已随包：" + str(target))
