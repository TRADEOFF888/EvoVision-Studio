@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title EvoVision Studio
pushd "%~dp0" || goto :failed

if not exist ".local-data\" mkdir ".local-data"
if not exist ".local-data\" goto :failed
set "venvPython=.venv\Scripts\python.exe"
set "checkPython=import sys, sysconfig; sys.exit(not (sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 13) and sysconfig.get_platform() == 'win-amd64'))"

rem Only one launcher may change this checkout's virtual environment at a time.
set "setupStarted="
call :prepare 9>>".local-data\launcher.lock"
if not defined setupStarted echo 无法锁定环境目录。如果另一个启动窗口正在安装，请等待它完成。
if errorlevel 1 goto :failed
if not defined setupStarted goto :failed

set "EVOVISION_MAIN_PYTHON=%CD%\%venvPython%"
if not defined EVOVISION_FILM_PYTHON if exist ".venv\film\Scripts\python.exe" set "EVOVISION_FILM_PYTHON=%CD%\.venv\film\Scripts\python.exe"
echo 工作台将在默认浏览器中打开。请保持服务窗口开启，按 Ctrl+C 可停止服务。
"%venvPython%" "backend\server.py" --port 8766 --data ".local-data" --open-browser
if errorlevel 1 goto :failed
popd
exit /b 0

:prepare
set "setupStarted=1"
set "installAttempted="
if exist "%venvPython%" goto :checkVenv
echo 正在创建项目专用的 Python 环境……
:findPython
py -3.13 -I -c "%checkPython%" >nul 2>&1
if not errorlevel 1 (
    py -3.13 -m venv .venv
    if errorlevel 1 exit /b 1
    goto :checkVenv
)
rem A newly installed per-user Python may not yet appear on this process's PATH.
set "basePython=%LocalAppData%\Programs\Python\Python313\python.exe"
if exist "%basePython%" (
    "%basePython%" -I -c "%checkPython%" >nul 2>&1
    if not errorlevel 1 goto :createVenv
)
set "basePython=python"
"%basePython%" -I -c "%checkPython%" >nul 2>&1
if not errorlevel 1 goto :createVenv
if defined installAttempted goto :missingPython
where.exe winget.exe >nul 2>&1 || goto :missingPython
choice /c YN /m "未检测到 64 位 Python 3.13。使用 WinGet 为当前用户安装并继续吗？"
if not "%errorlevel%"=="1" goto :missingPython
set "installAttempted=1"
winget.exe install --id Python.Python.3.13 --exact --source winget --scope user --architecture x64
if errorlevel 1 goto :missingPython
goto :findPython

:createVenv
"%basePython%" -m venv .venv
if errorlevel 1 exit /b 1

:checkVenv
"%venvPython%" -I -c "%checkPython%" >nul 2>&1
if errorlevel 1 (
    echo 当前 .venv 无法运行 64 位 CPython 3.13。请关闭工作台，将 .venv 改名后再次双击启动脚本。
    exit /b 1
)
"%venvPython%" -m pip --version >nul 2>&1
if errorlevel 1 (
    "%venvPython%" -m ensurepip --upgrade
    if errorlevel 1 exit /b 1
)
echo 正在检查基础依赖，首次安装需要联网……
"%venvPython%" -m pip --disable-pip-version-check install --only-binary=:all: -r requirements.txt
if errorlevel 1 (
    echo 基础依赖安装失败。请检查上方 pip 信息与网络连接，再次双击即可重试。
    exit /b 1
)
exit /b 0

:missingPython
echo 需要 64 位 Python 3.13。请从 https://www.python.org/downloads/windows/ 安装 Python 3.13.x 的 Windows installer ^(64-bit^)，然后再次双击本脚本。
exit /b 1

:failed
echo.
echo EvoVision Studio 未能启动。请查看上方提示。
pause
exit /b 1
