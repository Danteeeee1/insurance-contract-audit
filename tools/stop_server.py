#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
停止本机运行中的审查服务。

只用标准库，任意 Python 3.8+ 可执行（不依赖 streamlit 等）。

用法：
    python tools/stop_server.py                # 停止 9005 上的服务
    python tools/stop_server.py --check        # 只看状态，不结束
    python tools/stop_server.py --port 9010    # 指定端口
    python tools/stop_server.py --any          # 不校验进程身份（危险，慎用）

安全设计：默认只结束「镜像名为 python*.exe」的进程。端口被其他程序占用时
一律跳过并提示，避免误杀无关服务。
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import subprocess
import sys
import time
from typing import List, Tuple

PY_NAMES = ("python.exe", "pythonw.exe", "python3.exe")

OK = "[ OK ]"
NO = "[FAIL]"
SKIP = "[SKIP]"


def _run(args: List[str]) -> str:
    """执行命令并返回 stdout（容错，永不抛异常）。"""
    try:
        r = subprocess.run(
            args, capture_output=True, timeout=30,
            encoding="gbk", errors="replace",
        )
        return r.stdout or ""
    except Exception:  # noqa: BLE001
        return ""


def listeners(port: int) -> List[str]:
    """返回监听指定端口的 PID 列表（去重保序）。"""
    pids: List[str] = []
    for ln in _run(["netstat", "-ano"]).splitlines():
        parts = ln.split()
        if len(parts) < 5:
            continue
        if f":{port}" not in parts[1]:
            continue
        if "LISTENING" not in parts[3].upper():
            continue
        pid = parts[-1]
        if pid.isdigit() and pid != "0" and pid not in pids:
            pids.append(pid)
    return pids


def image_name(pid: str) -> Tuple[str, str]:
    """返回 (镜像名, 命令行)。取不到时返回空串。"""
    img = ""
    out = _run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"])
    if out.strip():
        try:
            row = next(csv.reader(io.StringIO(out.strip())))
            if row:
                img = row[0].strip()
        except Exception:  # noqa: BLE001
            pass

    cmd = ""
    # 命令行优先用 PowerShell（wmic 在新系统已逐步移除）
    ps = (
        "(Get-CimInstance Win32_Process -Filter 'ProcessId=%s')"
        ".CommandLine" % pid
    )
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps])
    line = out.strip()
    if line and "Get-CimInstance" not in line:
        cmd = line
    return img, cmd


def kill(pid: str) -> Tuple[bool, str]:
    """结束进程及其子进程，返回 (成功, 说明)。"""
    try:
        r = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", pid],
            capture_output=True, timeout=30, encoding="gbk", errors="replace",
        )
        if r.returncode == 0:
            return True, "已结束"
        err = (r.stdout or "") + (r.stderr or "")
        if "找不到" in err or "not found" in err.lower() or "没有运行" in err:
            return True, "进程已不存在"
        return False, err.strip().splitlines()[-1][:70] if err.strip() else "未知原因"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def wait_release(port: int, timeout: float = 6.0) -> bool:
    """轮询等待端口释放。"""
    end = time.time() + timeout
    while time.time() < end:
        if not listeners(port):
            return True
        time.sleep(0.4)
    return not listeners(port)


def main() -> int:
    ap = argparse.ArgumentParser(description="停止审查服务")
    ap.add_argument("--port", type=int, default=9005)
    ap.add_argument("--check", action="store_true", help="只查看状态，不结束进程")
    ap.add_argument("--any", action="store_true", help="不校验进程身份（危险）")
    ap.add_argument("--yes", action="store_true", help="兼容参数，无交互")
    args = ap.parse_args()
    port = args.port

    print("=" * 62)
    print(f"  保险合同条款智能预审助手 · 停止服务（端口 {port}）")
    print("=" * 62)
    print()

    pids = listeners(port)
    if not pids:
        print(f"  {OK} 服务未在运行（端口 {port} 无监听），无需操作。")
        print()
        return 0

    print(f"  监听端口 {port} 的进程：{', '.join(pids)}")
    print()

    stopped = 0
    kept = 0
    failed = 0

    for pid in pids:
        img, cmd = image_name(pid)
        is_py = img.lower() in PY_NAMES
        is_ours = "streamlit" in cmd.lower() and "app.py" in cmd.lower()

        label = img or "未知进程"
        if is_ours:
            label += " · streamlit run app.py"

        if not (is_py or args.any):
            print(f"  {SKIP} PID {pid}（{label}）不是 Python 进程，未结束。")
            print(f"         端口被其他程序占用，请确认后再处理；如确认要结束，用 --any。")
            kept += 1
            continue

        if not is_ours and is_py:
            print(f"  [WARN] PID {pid}（{label}）是 Python 进程但未确认是本应用，仍按 Python 进程处理。")

        if args.check:
            print(f"  [运行中] PID {pid}（{label}）")
            continue

        ok, msg = kill(pid)
        if ok:
            print(f"  {OK} 已结束 PID {pid}（{label}）：{msg}")
            stopped += 1
        else:
            print(f"  {NO} PID {pid} 结束失败：{msg}")
            print("         请以管理员身份重新运行，或手动执行：")
            print(f"         taskkill /F /T /PID {pid}")
            failed += 1

    if args.check:
        print()
        print("  （--check 模式：未结束任何进程）")
        print()
        return 0

    if stopped:
        print()
        print(f"  等待端口 {port} 释放...", end="", flush=True)
        released = wait_release(port)
        print(" 完成" if released else " 超时")
        if not released:
            print(f"  {NO} 端口 {port} 仍被占用，可能有其他进程随即接管，请检查：")
            print(f"         netstat -ano | findstr :{port}")
            failed += 1
        else:
            print(f"  {OK} 端口 {port} 已释放")

    print()
    print("-" * 62)
    if failed:
        print(f"  结果：结束 {stopped} 个，失败 {failed} 个，跳过 {kept} 个")
        print("  服务可能仍在运行，请按上面的提示处理。")
        print("-" * 62)
        return 1
    if stopped:
        print(f"  结果：服务已停止（结束 {stopped} 个进程）。")
        print("        重新启动请双击 start.bat")
    else:
        print(f"  结果：未结束任何进程（跳过 {kept} 个）。")
    print("-" * 62)
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(130)
