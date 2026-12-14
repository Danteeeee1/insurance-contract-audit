@echo off
chcp 65001 >nul 2>nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title 保险合同智能审查助手 · 一键重启（端口 9005）

rem ============================================================================
rem  restart.bat —— 一键重启（新增脚本，逐段注释）
rem
rem  为什么需要它：
rem    1) 计划任务 InsuranceContractAudit、或上一次 start.bat 已经占着 9005 端口；
rem       此时再双击 start.bat，只会弹「是否结束旧进程」的 choice 问答，
rem       25 秒无输入默认「N = 只开浏览器、不重启」，很容易被误认为"启动失败"。
rem    2) 首次运行时 Streamlit 会交互式索要邮箱，读不到输入就以退出码 -1 中止，
rem       同样表现为"服务异常退出"（start.bat 已修复，这里再兜一次底）。
rem
rem  本脚本做的事（不弹任何问答）：
rem    [1/5] 结束占用 9005 的旧实例（先核验进程身份，只杀 python，不误杀别的程序）
rem    [2/5] 补齐 Streamlit 首次运行配置（空邮箱），避免 -1 退出
rem    [3/5] 定位解释器（优先 .venv）
rem    [4/5] 拉起服务：优先用计划任务（无窗口、可关终端），没有任务则前台启动
rem    [5/5] 等端口就绪后打开浏览器（可用 --no-browser 关闭）
rem
rem  用法：
rem    restart.bat                 结束旧实例 -> 重启 -> 打开浏览器
rem    restart.bat check           只看状态，不动任何进程
rem    restart.bat --no-browser    重启但不打开浏览器
rem    restart.bat --port 9006     换端口
rem ============================================================================

set "PORT=9005"
set "BROWSER=1"
set "CHECKONLY="
set "TASKNAME=InsuranceContractAudit"

rem 让被调用的 python 子脚本（tools\stop_server.py）按 UTF-8 输出，
rem 否则中文在管道/重定向下会变成乱码（GBK 默认编码导致）。
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem ---- 参数解析（--port 需要 goto 取值，避免括号块内 %~1 不刷新）----
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--port" goto :take_port
if /i "%~1"=="check" set "CHECKONLY=1"
if /i "%~1"=="--check" set "CHECKONLY=1"
if /i "%~1"=="检查" set "CHECKONLY=1"
if /i "%~1"=="--no-browser" set "BROWSER=0"
shift
goto :parse_args
:take_port
shift
set "PORT=%~1"
shift
goto :parse_args
:args_done

echo ==================================================================
echo   保险合同条款智能预审助手 · 一键重启
set "MODE_TXT=正常重启"
if defined CHECKONLY set "MODE_TXT=仅检查"
set "BROWSER_TXT=打开浏览器"
if "%BROWSER%"=="0" set "BROWSER_TXT=不打开浏览器"
echo   端口 %PORT%   ^| %MODE_TXT% ^| %BROWSER_TXT%
echo ==================================================================
echo.

rem ================= [1/5] 结束旧实例 =================
echo [1/5] 检查并结束占用 %PORT% 的旧实例...
set "OLDPID="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr :%PORT% ^| findstr /i LISTENING') do set "OLDPID=%%p"

if not defined OLDPID (
    echo   OK   端口空闲，无需结束
    goto :after_stop
)

echo   发现占用进程 PID !OLDPID!，核验身份中...
rem 复用项目自带 tools\stop_server.py：它会先确认该 PID 是 python 且命令行含 streamlit，
rem 不是本应用的进程一律不杀（比 taskkill /f /pid 安全得多）。
if exist ".venv\Scripts\python.exe" (
    set "KILLPY=%CD%\.venv\Scripts\python.exe"
) else (
    set "KILLPY=python"
)
if defined CHECKONLY (
    "!KILLPY!" "tools\stop_server.py" --port %PORT% --check
    echo   [check 模式] 未结束任何进程
    goto :report
)
"!KILLPY!" "tools\stop_server.py" --port %PORT% --yes
if errorlevel 1 (
    echo   [错误] 旧实例未能结束，请手动处理：
    echo          tasklist /FI "PID eq !OLDPID!"
    echo          taskkill /F /T /PID !OLDPID!
    goto :fail
)
rem 等端口真正释放，最多等 10 秒
set /a _waited=0
:wait_free
if !_waited! geq 10 goto :wait_done
>nul 2>nul ping -n 2 127.0.0.1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr :%PORT% ^| findstr /i LISTENING') do set "STILL=%%p"
if not defined STILL goto :wait_done
set /a _waited+=1
goto :wait_free
:wait_done
echo   OK   旧实例已结束，端口已释放

:after_stop

rem ================= [2/5] 首次运行配置 =================
echo [2/5] 补齐 Streamlit 首次运行配置（防退出码 -1）...
set "FORCE_HEADLESS="
set "STREAM_CFG=%USERPROFILE%\.streamlit"
if not exist "%STREAM_CFG%" mkdir "%STREAM_CFG%" >nul 2>nul
if exist "%STREAM_CFG%\credentials.toml" (
    echo   OK   已有 credentials.toml
) else (
    >  "%STREAM_CFG%\credentials.toml"  echo [general]
    >> "%STREAM_CFG%\credentials.toml"  echo email = ""
    if exist "%STREAM_CFG%\credentials.toml" (
        echo   OK   已写入空邮箱，Streamlit 不再索要邮箱
    ) else (
        echo   [提示] 写入失败，将用无头模式启动
        set "FORCE_HEADLESS=1"
    )
)

rem ================= [3/5] 定位解释器 =================
echo [3/5] 定位 Python 解释器...
set "PYPATH="
if exist ".venv\Scripts\python.exe" set "PYPATH=%CD%\.venv\Scripts\python.exe"
if not defined PYPATH for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PYPATH call :try_py "%%~fd\python.exe"
if not defined PYPATH (
    echo   [错误] 未找到可用解释器，先执行： python -m venv .venv
    goto :fail
)
echo   OK   !PYPATH!

rem ================= [4/5] 拉起服务 =================
echo [4/5] 启动服务...
if defined CHECKONLY (
    echo   [check 模式] 跳过启动
    goto :report
)
set "HEADLESS=false"
if "%BROWSER%"=="0" set "HEADLESS=true"
if defined FORCE_HEADLESS set "HEADLESS=true"

rem 优先用计划任务：进程挂在 Task Scheduler 下，关掉本窗口也不会被回收。
set "USED_TASK="
schtasks /query /tn "%TASKNAME%" >nul 2>nul
if not errorlevel 1 (
    schtasks /run /tn "%TASKNAME%" >nul 2>nul
    if not errorlevel 1 (
        set "USED_TASK=1"
        echo   OK   已通过计划任务 %TASKNAME% 拉起（无窗口，关掉本窗口不影响）
    )
)
if not defined USED_TASK (
    rem 没有计划任务就前台启动：本窗口必须保持打开，Ctrl+C 即停止。
    echo   计划任务不可用，改为前台启动（保持本窗口打开，Ctrl+C 停止）
    echo ------------------------------------------------------------
    "!PYPATH!" -m streamlit run app.py --server.port %PORT% --server.address 127.0.0.1 --server.headless %HEADLESS% --server.fileWatcherType none
    set "RC=!errorlevel!"
    echo ------------------------------------------------------------
    if not "!RC!"=="0" (
        echo [错误] 服务异常退出，退出码 !RC!
        if "!RC!"=="-1" echo        退出码 -1 通常等于"交互式提问拿不到输入"，见上方 email 提示。
        echo        排查： "!PYPATH!" tools\selftest.py --no-ocr
        goto :fail
    )
    goto :end
)

rem ================= [5/5] 等待就绪 + 开浏览器 =================
echo [5/5] 等待端口 %PORT% 就绪...
set /a _tries=0
:wait_up
if !_tries! geq 20 goto :up_timeout
>nul 2>nul ping -n 2 127.0.0.1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr :%PORT% ^| findstr /i LISTENING') do set "UP=%%p"
if defined UP goto :up_ok
set /a _tries+=1
goto :wait_up
:up_timeout
echo   [错误] 20 秒内端口未就绪，请看日志： logs\server.log 或 out\server.log
goto :fail
:up_ok
echo   OK   已监听，PID !UP!
if "%BROWSER%"=="1" (
    echo   打开浏览器 http://localhost:%PORT%
    start "" "http://localhost:%PORT%"
)

:report
echo.
echo ==================================================================
echo   完成：http://localhost:%PORT%
echo   停止：双击 stop.bat   或   restart.bat check 查看状态
echo ==================================================================
goto :end

:fail
echo.
echo ==================================================================
echo   重启未完成，请按上面的提示处理。
echo ==================================================================
:end
echo.
if defined CHECKONLY pause
exit /b 0

rem ---- 子过程：校验候选解释器依赖是否齐全 ----
:try_py
if defined PYPATH goto :eof
set "CAND=%~1"
if "%CAND%"=="" goto :eof
if not exist "%CAND%" goto :eof
"%CAND%" -c "import streamlit,pymupdf,rapidocr_onnxruntime,yaml,pandas,cv2" >nul 2>nul
if errorlevel 1 goto :eof
set "PYPATH=%CAND%"
goto :eof
