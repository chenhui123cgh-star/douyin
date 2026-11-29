@echo off
setlocal EnableExtensions

set "ROOT=%~dp0"
set "BUILD=E:\dyops_build"
set "DIST=%BUILD%\dist_release\run_app.dist"
set "VMP=C:\Program Files\VMProtect Ultimate\VMProtect_Con.exe"
set "PY=C:\Program Files\python\python.exe"
set "MINGW=C:\Users\HP\msys64\msys64\mingw64\bin"
set "NO_BROWSER=0"
if not defined NUITKA_JOBS set "NUITKA_JOBS=4"
if /i "%~1"=="nobrowser" set "NO_BROWSER=1"

if not exist "%ROOT%src\dyops\config.py" (
  echo [FAIL] project source not found: %ROOT%src
  pause
  exit /b 1
)

echo [1/7] sync source to ASCII build dir...
robocopy "%ROOT%src" "%BUILD%\src" /MIR /NFL /NDL /NJH /NJS /NP >nul
copy /Y "%ROOT%run_app.py" "%BUILD%\run_app.py" >nul
if errorlevel 1 goto :fail
if errorlevel 1 goto :fail

echo [2/7] Nuitka compile (about 40 minutes, do not close)...
set "PATH=C:\Users\HP\ccache;%MINGW%;C:\Program Files\python;C:\Program Files\python\Scripts;%PATH%"
set "PYTHONPATH=%BUILD%\src"
pushd "%BUILD%"
if exist "%BUILD%\dist_release" rmdir /s /q "%BUILD%\dist_release"
"%PY%" -m nuitka --standalone --assume-yes-for-downloads --mingw64 --jobs=%NUITKA_JOBS% ^
  --enable-plugin=pyside6 ^
  --include-package=dyops --include-package=playwright --include-package=ddddocr --include-package=onnxruntime ^
  --include-package-data=playwright --include-package-data=ddddocr ^
  --include-data-dir=src/dyops/assets=dyops/assets ^
  --nofollow-import-to=dyops.selector_tables_src ^
  --nofollow-import-to=PyInstaller --nofollow-import-to=pytest ^
  --nofollow-import-to=sympy --nofollow-import-to=mpmath --nofollow-import-to=onnxruntime.transformers ^
  --windows-icon-from-ico=src/dyops/assets/whale.ico ^
  --windows-console-mode=disable --python-flag=-OO ^
  --file-version=1.0.3 --product-version=1.0.3 ^
  --output-dir=dist_release run_app.py
if errorlevel 1 (popd & goto :fail)
popd

echo [3/7] browser runtime...
if "%NO_BROWSER%"=="1" (
  echo     [NO_BROWSER] skipped: package will use local Chrome/Edge
) else (
  echo     copying bundled chromium 337MB...
  robocopy "%ROOT%runtime\browser" "%DIST%\runtime\browser" /E /NFL /NDL /NJH /NJS /NP >nul
  if errorlevel 8 goto :fail
)

echo [4/7] build native gate dll (compile + VMProtect)...
rem 选择器解密、反调试、.text 自检都在这个 DLL 里，VMP 标记写在 C 源码里，
rem 加壳时自动虚拟化，不依赖 Nuitka 的符号表。约 1 分钟。
"%PY%" "%ROOT%native\build_gate.py" --vmp
if errorlevel 1 goto :fail
copy /Y "%ROOT%native\dyops_gate64.dll" "%DIST%\dyops_gate64.dll" >nul
if errorlevel 1 goto :fail

echo [5/7] prepare pack input...
copy /Y "%DIST%\run_app.exe" "%DIST%\run_app_orig.exe" >nul
if errorlevel 1 goto :fail
copy /Y "%ROOT%dist_nuitka\run_app.exe.vmp" "%DIST%\run_app_orig.exe.vmp" >nul
if errorlevel 1 goto :fail

echo [6/7] VMProtect pack...
pushd "%DIST%"
"%VMP%" "run_app_orig.exe" "run_app.exe" -pf "run_app_orig.exe.vmp"
if errorlevel 1 (popd & goto :fail)
popd

echo [7/7] copy to dist_nuitka (skip data, clean first)...
if exist "%ROOT%dist_nuitka\run_app.dist" rmdir /s /q "%ROOT%dist_nuitka\run_app.dist"
robocopy "%DIST%" "%ROOT%dist_nuitka\run_app.dist" /E /XD data /XF run_app_orig.exe run_app.exe.vmp /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto :fail

echo.
echo [OK] done: %ROOT%dist_nuitka\run_app.dist\run_app.exe
echo     zip the whole run_app.dist folder for distribution.
if "%NO_BROWSER%"=="1" echo     [NO_BROWSER] target machine must have Chrome or Edge installed.
pause
exit /b 0

:fail
echo.
echo [FAIL] previous step failed, check the output above.
pause
exit /b 1
