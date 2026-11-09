@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/4] 当前版本：
python -c "import sys;sys.path.insert(0,'src');from dyops.config import AppConfig;print('    app_version =', AppConfig().app_version)" 2>nul

echo [2/4] 清理旧的构建产物...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [3/4] 开始打包（onedir 模式，首次约 3-6 分钟）...
python -m PyInstaller build.spec --noconfirm
if errorlevel 1 (
    echo.
    echo 打包失败，请查看上面的错误信息。
    pause
    exit /b 1
)

echo [4/4] 分发前自查：产物里不能带本机数据...
set "DATADIR=dist\抖鲸私信助手\data"
if exist "%DATADIR%" (
    echo     [警告] 发现 %DATADIR%（本机运行时生成的数据库/日志），已删除。
    rmdir /s /q "%DATADIR%"
) else (
    echo     OK：没有 data 目录。
)
set "CREDFILE=dist\抖鲸私信助手\_internal\dyops\.kauth_cred"
if exist "%CREDFILE%" (
    echo     [提示] 发现登录凭据 .kauth_cred，已删除（避免带出本机登录痕迹）。
    del /f /q "%CREDFILE%"
)

echo.
echo 打包完成： dist\抖鲸私信助手\抖鲸私信助手.exe
echo 把整个 dist\抖鲸私信助手 文件夹压缩分发即可，用户双击 exe 运行。
echo 注意：打包后不要再在本机运行这个 exe，否则 data 会重新生成。
pause
