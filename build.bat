@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] 清理旧的构建产物...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [2/3] 开始打包（onedir 模式，首次约 3-6 分钟）...
python -m PyInstaller build.spec --noconfirm
if errorlevel 1 (
    echo.
    echo 打包失败，请查看上面的错误信息。
    pause
    exit /b 1
)

echo [3/3] 分发前自查：产物里不能带本地数据...
set "DATADIR=dist\抖鲸私信助手\data"
if exist "%DATADIR%" (
    echo     [警告] 发现 %DATADIR% —— 这是在本机跑过 exe 后生成的数据库，含真实账号，
    echo            已删除，不要把它一起压缩分发。
    rmdir /s /q "%DATADIR%"
) else (
    echo     OK：没有 data 目录，可以压缩分发。
)

echo.
echo 打包完成： dist\抖鲸私信助手\抖鲸私信助手.exe
echo 把整个 dist\抖鲸私信助手 文件夹压缩分发即可，用户双击 exe 运行。
pause
