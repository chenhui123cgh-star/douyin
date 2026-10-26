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

from PyInstaller.utils.hooks import collect_all

PROJECT_ROOT = Path(SPECPATH).resolve()
SRC_ROOT = PROJECT_ROOT / "src"

# Playwright 自带 node 驱动，必须一起打进去，否则运行时无法驱动浏览器
playwright_datas, playwright_binaries, playwright_hidden = collect_all("playwright")

datas = [
    (str(SRC_ROOT / "dyops" / "assets"), "dyops/assets"),
] + playwright_datas

hiddenimports = playwright_hidden + [
    "dyops.main",
    "dyops.ui",
    "dyops.auto_verify",
]

excludes = [
    "tkinter",
    "matplotlib",
    "pandas",
    "scipy",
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
    binaries=playwright_binaries,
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
