@echo off
chcp 936 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo   抖鲸私信助手 · 一键换密钥并重新打包
echo ------------------------------------------------------------
echo   作用：换掉选择器密钥 + 重编 DLL + 全量打包 + 生成安装包
echo   耗时：约 40 分钟（Nuitka 编译），请勿中途关闭窗口
echo   可选参数：nobrowser   跳过随包浏览器内核（目标机有 Chrome/Edge）
echo ============================================================
echo.

if /i "%~1"=="nobrowser" (set "BROWSER_ARG=nobrowser") else (set "BROWSER_ARG=")

echo [1/3] 生成新的 60 期密文与密钥清单...
python tools\build_selector_tables.py --weeks 60
if errorlevel 1 goto :fail
echo.

echo [2/3] Nuitka 编译 + DLL 编译加壳 + VMP 加壳（这步最久）...
echo. | call "build_release（Nuitka + VMP）加壳分发，含内核.bat" %BROWSER_ARG%
if errorlevel 1 goto :fail
echo.

echo [3/3] 生成单文件安装包...
python tools\make_sfx.py
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo   [OK] 全部完成！
echo   安装包：dist_nuitka\抖鲸私信助手.exe
echo   下一步：复制到桌面或分发给用户；桌面旧包建议先备份。
echo ============================================================
echo.
pause
exit /b 0

:fail
echo.
echo ============================================================
echo   [FAIL] 上一步失败，请向上翻看具体报错。
echo ============================================================
echo.
pause
exit /b 1
