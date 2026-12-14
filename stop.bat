@echo off
chcp 65001 >nul 2>nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title 保险合同智能审查助手 · 停止服务

set "PORT=9005"
set "HERE=%~dp0"
set "ARGS="

rem ---- 参数解析（--port 需要 goto 取值，避免括号块内 %~1 不刷新）----
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--port" goto :take_port
if /i "%~1"=="check" set "ARGS=!ARGS! --check"
if /i "%~1"=="--check" set "ARGS=!ARGS! --check"
if /i "%~1"=="检查" set "ARGS=!ARGS! --check"
if /i "%~1"=="--any" set "ARGS=!ARGS! --any"
if /i "%~1"=="--yes" set "ARGS=!ARGS! --yes"
shift
goto :parse_args
:take_port
shift
set "PORT=%~1"
shift
goto :parse_args
:args_done

echo ==================================================================
echo   保险合同条款智能预审助手 · 停止服务（端口 %PORT%）
echo ==================================================================
echo.
echo [1/2] 定位 Python 解释器（仅需标准库，任意 3.8+ 均可）...
set "PYPATH="
call :try_py "%INSAUDIT_PY%"
if not defined PYPATH if exist ".venv\Scripts\python.exe" call :try_py "%HERE%.venv\Scripts\python.exe"
if not defined PYPATH for /d %%d in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do if not defined PYPATH call :try_py "%%~fd\python.exe"
if not defined PYPATH for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PYPATH call :try_py "%%~fd\python.exe"
if not defined PYPATH call :try_py "%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe"

if not defined PYPATH (
    echo   [错误] 未找到 Python 解释器，无法执行安全校验，已中止。
    echo.
    echo   请手动处理（先确认 PID 对应的是 python.exe 再结束）：
    echo      netstat -ano ^| findstr :%PORT%
    echo      tasklist /FI "PID eq ^<上面查到的PID^>"
    echo      taskkill /F /T /PID ^<PID^>
    goto :fail
)
echo   OK   %PYPATH%
echo.

echo [2/2] 停止服务...
echo.
rem 核心逻辑在 tools\stop_server.py：先校验进程身份，只结束 python 进程
"%PYPATH%" "tools\stop_server.py" --port %PORT% %ARGS%
set "RC=%errorlevel%"
echo.
if not "%RC%"=="0" (
    echo [提示] 有进程未能结束，请按上面的建议处理。
    goto :end
)
goto :end

rem ---- 子过程：校验候选解释器（仅需 Python 3.8+）----
:try_py
if defined PYPATH goto :eof
set "CAND=%~1"
if "%CAND%"=="" goto :eof
if not exist "%CAND%" goto :eof
"%CAND%" -c "import sys;sys.exit(0 if sys.version_info>=(3,8) else 1)" >nul 2>nul
if errorlevel 1 goto :eof
set "PYPATH=%CAND%"
goto :eof

:fail
echo.
echo ==================================================================
echo  停止服务失败，请按上面的提示手动处理。
echo ==================================================================

:end
echo.
pause
