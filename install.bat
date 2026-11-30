@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "UV_VERSION=0.8.22"
set "NODE_VERSION=22.19.0"
set "TOOLS=%ROOT%.tools"
set "UVEXE="
set "NODEEXE="

where uv >nul 2>nul
if not errorlevel 1 for /f "delims=" %%I in ('where uv') do if not defined UVEXE set "UVEXE=%%I"
if not defined UVEXE if exist "%TOOLS%\uv\uv.exe" set "UVEXE=%TOOLS%\uv\uv.exe"
if not defined UVEXE (
  echo [1/4] 下载已固定版本的 uv %UV_VERSION%...
  set "DL=%TOOLS%\downloads\uv"
  if not exist "!DL!" mkdir "!DL!" || goto :fail
  curl.exe -fL --retry 2 "https://github.com/astral-sh/uv/releases/download/%UV_VERSION%/uv-x86_64-pc-windows-msvc.zip" -o "!DL!\uv.zip" || goto :fail
  curl.exe -fL --retry 2 "https://github.com/astral-sh/uv/releases/download/%UV_VERSION%/uv-x86_64-pc-windows-msvc.zip.sha256" -o "!DL!\uv.sha256" || goto :fail
  for /f "tokens=1" %%H in ('type "!DL!\uv.sha256"') do if not defined EXPECTED set "EXPECTED=%%H"
  call :hash "!DL!\uv.zip" ACTUAL
  if /I not "!ACTUAL!"=="!EXPECTED!" (
    echo [失败] uv SHA-256 不匹配，拒绝安装。
    goto :fail
  )
  echo [校验通过] uv SHA-256: !ACTUAL!
  if not exist "%TOOLS%\uv" mkdir "%TOOLS%\uv" || goto :fail
  if not exist "!DL!\extract" mkdir "!DL!\extract" || goto :fail
  tar.exe -xf "!DL!\uv.zip" -C "!DL!\extract" || goto :fail
  copy /y "!DL!\extract\uv.exe" "%TOOLS%\uv\uv.exe" >nul || goto :fail
  if not exist "%TOOLS%\uv\uv.exe" goto :fail
  copy /y "!DL!\extract\uvx.exe" "%TOOLS%\uv\uvx.exe" >nul || goto :fail
  set "UVEXE=%TOOLS%\uv\uv.exe"
  rmdir /s /q "!DL!"
) else (
  echo [1/4] 使用已有 uv：!UVEXE!
)

echo [2/4] 确认固定 Python 3.13.7 并同步锁定依赖...
"!UVEXE!" python install 3.13.7 --no-bin || goto :fail
"!UVEXE!" sync --locked --extra desktop || goto :fail

set "NODE_MAJOR=0"
where node >nul 2>nul
if not errorlevel 1 for /f "tokens=1 delims=v." %%V in ('node --version 2^>nul') do set "NODE_MAJOR=%%V"
set "LOCAL_NODE_MAJOR=0"
if exist "%TOOLS%\node\node.exe" for /f "tokens=1 delims=v." %%V in ('"%TOOLS%\node\node.exe" --version 2^>nul') do set "LOCAL_NODE_MAJOR=%%V"
set "NODE_READY=0"
if !LOCAL_NODE_MAJOR! GEQ 22 set "NODE_READY=1"
if not exist "%TOOLS%\node\node.exe" if !NODE_MAJOR! GEQ 22 set "NODE_READY=1"
if !NODE_READY! EQU 1 (
  echo [3/4] 已有符合要求的 Node.js，跳过下载。
) else (
    echo [3/4] 下载已固定版本的 Node.js %NODE_VERSION%...
    set "DL=%TOOLS%\downloads\node"
    if not exist "!DL!" mkdir "!DL!" || goto :fail
    curl.exe -fL --retry 2 "https://nodejs.org/dist/v%NODE_VERSION%/node-v%NODE_VERSION%-win-x64.zip" -o "!DL!\node.zip" || goto :fail
    curl.exe -fL --retry 2 "https://nodejs.org/dist/v%NODE_VERSION%/SHASUMS256.txt" -o "!DL!\SHASUMS256.txt" || goto :fail
    for /f "tokens=1" %%H in ('findstr /c:"node-v%NODE_VERSION%-win-x64.zip" "!DL!\SHASUMS256.txt"') do set "EXPECTED=%%H"
    call :hash "!DL!\node.zip" ACTUAL
    if /I not "!ACTUAL!"=="!EXPECTED!" (
      echo [失败] Node.js SHA-256 不匹配，拒绝安装。
      goto :fail
    )
    echo [校验通过] Node.js SHA-256: !ACTUAL!
    if not exist "!DL!\extract" mkdir "!DL!\extract" || goto :fail
    tar.exe -xf "!DL!\node.zip" -C "!DL!\extract" || goto :fail
    if not exist "%TOOLS%\node" mkdir "%TOOLS%\node" || goto :fail
    copy /y "!DL!\extract\node-v%NODE_VERSION%-win-x64\node.exe" "%TOOLS%\node\node.exe" >nul || goto :fail
    if not exist "%TOOLS%\node\node.exe" goto :fail
    rmdir /s /q "!DL!"
)

echo [4/4] 运行安装诊断...
set "FIGURE_PYTHON="
set "FIGURE_DATA_DIR=%TOOLS%\doctor-data-%RANDOM%-%RANDOM%"
"%ROOT%.venv\Scripts\python.exe" -B "%ROOT%scripts\doctor.py"
set "DOCTOR_RC=!ERRORLEVEL!"
if exist "%FIGURE_DATA_DIR%" rmdir /s /q "%FIGURE_DATA_DIR%"
if not "!DOCTOR_RC!"=="0" (
  echo.
  echo [失败] 安装诊断未通过。请按上方提示修复依赖后重新运行 install.bat。
  echo 下一步：检查网络/uv.lock，或查看 INSTALL.md 的手动 uv 安装路线。
  exit /b !DOCTOR_RC!
)
echo.
echo [成功] 安装完成。双击 start-native-viewer.bat 启动；也可按 INSTALL.md 路线 A 注册到 DSH。
echo 文件只写入插件目录；uv 管理的 Python 运行时缓存写入 uv 自己的缓存目录。
exit /b 0

:hash
set "%~2="
for /f "skip=1 tokens=1" %%H in ('certutil -hashfile "%~1" SHA256') do if not defined %~2 set "%~2=%%H"
exit /b 0

:fail
echo.
echo [失败] 安装中止。请检查网络、curl.exe/tar.exe/certutil 是否可用及上方错误。
echo 下一步：保持插件目录可写后重试，或按 INSTALL.md 的手动 uv 安装路线操作。
exit /b 1
