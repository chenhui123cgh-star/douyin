@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/2] 清理旧的构建产物...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [2/2] 开始打包（onedir 模式，首次约 3-6 分钟）...
python -m PyInstaller build.spec --noconfirm
if errorlevel 1 (
    echo.
    echo 打包失败，请查看上面的错误信息。
    pause
    exit /b 1
)

echo.
echo 打包完成： dist\抖鲸私信助手\抖鲸私信助手.exe
echo 把整个 dist\抖鲸私信助手 文件夹压缩分发即可，用户双击 exe 运行。
pause
