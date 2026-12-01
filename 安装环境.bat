@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Python selection: DYOPS_PY wins, else fall back to PATH.
if defined DYOPS_PY (
    set "PY=%DYOPS_PY%"
) else (
    set "PY=python"
)

echo Python: %PY%
echo.

"%PY%" tools\setup_env.py %*
set "RC=%ERRORLEVEL%"

echo.
rem Keep window open only when double-clicked (no arguments).
if "%~1"=="" pause
exit /b %RC%
