@echo off
chcp 65001 >nul 2>nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title 保险合同智能审查助手 · 端口 9005

set "PORT=9005"
set "HERE=%~dp0"
set "CHECKONLY="
set "NOBROWSER=false"

rem ---- 参数解析 ----
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="check" set "CHECKONLY=1"
if /i "%~1"=="--check" set "CHECKONLY=1"
if /i "%~1"=="检查" set "CHECKONLY=1"
if /i "%~1"=="--no-browser" set "NOBROWSER=true"
shift
goto :parse_args
:args_done

echo ==================================================================
echo   保险合同条款智能预审助手  Insurance Contract Audit  v0.1
echo   本机离线运行  ·  合同原文不出本机  ·  端口 %PORT%
echo ==================================================================
echo.

rem ================= 1/4 项目文件 =================
echo [1/4] 检查项目文件...
set "MISSING="
for %%f in (app.py requirements.txt config.yaml) do if not exist "%%f" set "MISSING=!MISSING! %%f"
if not exist "data\regulations.yaml" set "MISSING=!MISSING! data\regulations.yaml"
if not exist "data\checkpoints" set "MISSING=!MISSING! data\checkpoints"
if defined MISSING (
    echo   [错误] 缺少必要文件：!MISSING!
    echo          请确认本脚本与 app.py 位于同一个项目目录下。
    goto :fail
)
echo   OK   项目文件完整（app.py / config.yaml / data）

rem ================= 2/4 定位 Python =================
echo [2/4] 定位可用的 Python 解释器（逐个校验依赖，每个约 2 秒）...
set "PYPATH="

call :try_py "%INSAUDIT_PY%"
if not defined PYPATH if exist ".venv\Scripts\python.exe" call :try_py "%HERE%.venv\Scripts\python.exe"
if not defined PYPATH for /d %%d in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do if not defined PYPATH call :try_py "%%~fd\python.exe"
if not defined PYPATH for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PYPATH call :try_py "%%~fd\python.exe"
if not defined PYPATH call :try_py "%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe"

if not defined PYPATH (
    echo   [错误] 未找到已装齐依赖的 Python 解释器。
    echo          已尝试：INSAUDIT_PY、.venv、WorkBuddy 内置解释器、系统 Python 3.x
    goto :fail
)

echo   OK   解释器：%PYPATH%
"%PYPATH%" --version
echo        依赖校验通过：streamlit / pymupdf / rapidocr / pandas / cv2 / yaml

rem ================= 3/4 端口 =================
echo [3/4] 检查端口 %PORT% ...
set "OLDPID="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr :%PORT% ^| findstr /i LISTENING') do set "OLDPID=%%p"

if defined OLDPID (
    echo   [提示] 端口 %PORT% 已被进程 PID !OLDPID! 占用，本应用可能已在运行。
    if defined CHECKONLY (
        echo   [自检] 启动时将询问是否结束该进程并重启。
    ) else (
        choice /c YN /n /t 25 /d N /m "        结束该进程并重新启动吗？[Y=重启 / N=直接打开浏览器]"
        if errorlevel 2 (
            echo   正在打开浏览器：http://localhost:%PORT%
            start "" "http://localhost:%PORT%"
            goto :end
        )
        taskkill /f /pid !OLDPID! >nul 2>nul
        if errorlevel 1 (
            echo   [错误] 无法结束进程 !OLDPID!，请以管理员身份重试，或手动执行：
            echo          taskkill /f /pid !OLDPID!
            goto :fail
        )
        echo   已结束旧进程 !OLDPID!，等待端口释放...
        ping -n 3 127.0.0.1 >nul
    )
) else (
    echo   OK   端口 %PORT% 空闲
)

rem ================= 4/4 启动 =================
if defined CHECKONLY (
    echo [4/4] 跳过启动（自检模式）
    echo.
    echo ==================================================================
    echo  自检通过：环境可用。
    echo  正常启动：直接双击本脚本，然后访问 http://localhost:%PORT%
    echo ==================================================================
    goto :end
)

echo [4/4] 启动服务...
echo.
echo   访问地址： http://localhost:%PORT%
echo   停止服务： 在本窗口按 Ctrl+C，或直接关闭本窗口
echo   安全说明： 仅监听 127.0.0.1，局域网内其他机器无法访问
echo.
echo --------------------------------------------------------------
"%PYPATH%" -m streamlit run app.py --server.port %PORT% --server.address 127.0.0.1 --server.headless %NOBROWSER% --server.fileWatcherType none
set "RC=%errorlevel%"
echo --------------------------------------------------------------
echo.
if not "%RC%"=="0" (
    echo [错误] 服务异常退出，退出码 %RC%
    echo        请查看上方日志。常见原因：端口被抢占、app.py 报错、依赖损坏。
    echo        排查命令： "%PYPATH%" tools\selftest.py --no-ocr
) else (
    echo 服务已正常停止。
)
goto :end

rem ================= 子过程：校验候选解释器 =================
:try_py
if defined PYPATH goto :eof
set "CAND=%~1"
if "%CAND%"=="" goto :eof
if not exist "%CAND%" goto :eof
"%CAND%" -c "import streamlit,pymupdf,rapidocr_onnxruntime,yaml,pandas,numpy,requests,PIL,cv2" >nul 2>nul
if errorlevel 1 (
    echo        跳过 %CAND%  ^(依赖不全^)
    goto :eof
)
set "PYPATH=%CAND%"
goto :eof

rem ================= 失败提示 =================
:fail
echo.
echo ==================================================================
echo  环境检查未通过，启动已中止。
echo.
echo  修复方式（任选其一）：
echo.
echo   方案一 · 直接用已带依赖的解释器（本机已有，最快）：
echo      "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe" -m streamlit run app.py --server.port %PORT%
echo.
echo   方案二 · 给当前系统 Python 装依赖（需联网，一次即可）：
echo      python -m pip install -r requirements.txt
echo.
echo   方案三 · 建独立虚拟环境（推荐，最干净，不污染系统）：
echo      python -m venv .venv
echo      .venv\Scripts\python.exe -m pip install -r requirements.txt
echo      然后重新双击本脚本（会自动优先使用 .venv）
echo.
echo  注意：本机系统 Python 为 3.14，onnxruntime / opencv 可能尚无预编译包；
echo        如方案 2 或 3 安装失败，请改用 Python 3.12 / 3.13 建虚拟环境。
echo ==================================================================

:end
echo.
pause
