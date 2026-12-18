#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
环境自检：判断本机能否把审查助手跑起来。

用法：
    python tools/check_env.py           # 完整自检
    python tools/check_env.py --quiet   # 只输出结论

设计目的：start.bat 只能做粗粒度判断（能不能 import），
本脚本给出可解释的逐项体检结果，便于排查"双击没反应"这类问题。
"""
from __future__ import annotations

import argparse
import glob
import os
import socket
import subprocess
import sys
import sysconfig
from typing import List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PORT = 9005

NEED_MODULES = [
    ("streamlit", "Web 界面"),
    ("pymupdf", "PDF 解析/渲染"),
    ("rapidocr_onnxruntime", "扫描件 OCR"),
    ("cv2", "OCR 图像预处理（opencv）"),
    ("numpy", "数值计算"),
    ("pandas", "台账/报表"),
    ("yaml", "要点包解析"),
    ("requests", "大模型接口"),
    ("PIL", "图像处理"),
]

FILES = ["app.py", "config.yaml", "requirements.txt", "data/regulations.yaml"]
DIRS = ["data/checkpoints", "core", "docs"]

ok_mark = "[ OK ]"
bad_mark = "[FAIL]"
warn_mark = "[WARN]"

problems: List[str] = []
warnings: List[str] = []


def line(title: str) -> None:
    print()
    print("-" * 66)
    print(title)
    print("-" * 66)


def probe_python(exe: str) -> Tuple[bool, str]:
    """判断某个解释器是否装齐了依赖，返回 (是否可用, 说明)。"""
    if not exe or not os.path.exists(exe):
        return False, "路径不存在"
    code = (
        "import streamlit,pymupdf,rapidocr_onnxruntime,cv2,numpy,pandas,yaml,requests,PIL,docx;"
        "print(streamlit.__version__)"
    )
    try:
        r = subprocess.run(
            [exe, "-c", code],
            capture_output=True,
            text=True,
            timeout=90,
            encoding="utf-8",
            errors="replace",
        )
    except Exception as e:  # noqa: BLE001
        return False, f"执行失败：{type(e).__name__}"
    if r.returncode == 0:
        return True, f"依赖齐全（streamlit {r.stdout.strip()}）"
    err = (r.stderr or "").strip().splitlines()
    tail = err[-1] if err else f"退出码 {r.returncode}"
    return False, tail[:90]


def candidate_pythons() -> List[str]:
    """按 start.bat 的先后顺序列出候选解释器，去重保序。"""
    cands: List[str] = []
    env_one = os.environ.get("INSAUDIT_PY", "").strip()
    if env_one:
        cands.append(env_one)
    cands.append(os.path.join(ROOT, ".venv", "Scripts", "python.exe"))
    home = os.path.expanduser("~")
    cands.extend(sorted(glob.glob(os.path.join(home, ".workbuddy", "binaries", "python", "versions", "*", "python.exe"))))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cands.extend(sorted(glob.glob(os.path.join(local, "Programs", "Python", "Python3*", "python.exe"))))
        cands.append(os.path.join(local, "Microsoft", "WindowsApps", "python.exe"))
    cands.append(os.path.join(sysconfig.get_paths()["stdlib"], os.pardir, "python.exe"))

    seen, out = set(), []
    for c in cands:
        k = os.path.normcase(os.path.abspath(c))
        if k not in seen:
            seen.add(k)
            out.append(os.path.abspath(c))
    return out


def port_in_use(port: int) -> Tuple[bool, str]:
    """端口是否被监听，返回 (占用, 附加信息)。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.8)
    try:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            pid = ""
            try:
                r = subprocess.run(
                    ["netstat", "-ano"], capture_output=True, text=True, timeout=20,
                    encoding="utf-8", errors="replace",
                )
                for ln in (r.stdout or "").splitlines():
                    if f":{port} " in ln and "LISTENING" in ln.upper():
                        parts = ln.split()
                        if parts:
                            pid = parts[-1]
                        break
            except Exception:  # noqa: BLE001
                pass
            return True, f"PID {pid}" if pid else ""
        return False, ""
    finally:
        s.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true", help="只输出结论")
    args = ap.parse_args()

    print("=" * 66)
    print("  保险合同智能预审助手 · 本地环境自检")
    print("=" * 66)

    if not args.quiet:
        line("① 运行平台")
        print(f"  项目目录 : {ROOT}")
        print(f"  操作系统 : {sys.platform} / {os.name}")
        print(f"  当前进程 : Python {sys.version.split()[0]}")
        print(f"  解释器   : {sys.executable}")

    # ---------- ② 文件完整性 ----------
    if not args.quiet:
        line("② 项目文件完整性")
    for rel in FILES:
        p = os.path.join(ROOT, rel)
        if os.path.exists(p):
            size = os.path.getsize(p)
            if not args.quiet:
                print(f"  {ok_mark} {rel:<28} {size:,} 字节")
        else:
            print(f"  {bad_mark} {rel:<28} 缺失")
            problems.append(f"缺少文件 {rel}")
    for rel in DIRS:
        p = os.path.join(ROOT, rel)
        if os.path.isdir(p):
            n = len(os.listdir(p))
            if not args.quiet:
                print(f"  {ok_mark} {rel + os.sep:<28} {n} 个条目")
        else:
            print(f"  {bad_mark} {rel + os.sep:<28} 缺失")
            problems.append(f"缺少目录 {rel}")

    # ---------- ③ Python 解释器 ----------
    if not args.quiet:
        line("③ 候选 Python 解释器（逐个实测依赖，每个约 2 秒）")
    usable = None
    for exe in candidate_pythons():
        good, note = probe_python(exe)
        tag = ok_mark if good else warn_mark
        if not args.quiet:
            print(f"  {tag} {exe}")
            print(f"         {note}")
        if good and usable is None:
            usable = exe
    if usable is None:
        print(f"  {bad_mark} 没有找到装齐依赖的解释器")
        problems.append("无可用 Python 解释器")
    else:
        if not args.quiet:
            print()
            print(f"  → start.bat 将使用：{usable}")

    # ---------- ④ 端口 ----------
    if not args.quiet:
        line(f"④ 端口 {PORT}")
    busy, extra = port_in_use(PORT)
    if busy:
        print(f"  {warn_mark} 127.0.0.1:{PORT} 已被占用 {extra}".rstrip())
        print("         若为本应用已在运行，可直接访问；start.bat 会询问是否结束旧进程。")
        warnings.append(f"端口 {PORT} 被占用 {extra}".strip())
    else:
        if not args.quiet:
            print(f"  {ok_mark} 127.0.0.1:{PORT} 空闲")

    # ---------- ⑤ 内容资源 ----------
    if not args.quiet:
        line("⑤ 审查资源（法规库 / 要点包 / 大模型配置）")
    try:
        sys.path.insert(0, ROOT)
        from core.registry import load_checkpoints, load_regulations, list_packs  # noqa: E402

        regs = load_regulations()
        packs = list_packs()
        cps = load_checkpoints([p["path"] for p in packs], regs)
        broken = [c["id"] for c in cps if c.get("_basis_broken")]
        print(f"  {ok_mark} 法规依据 {len(regs)} 条 | 要点包 {len(packs)} 个 | 审查要点 {len(cps)} 条")
        if broken:
            print(f"  {warn_mark} {len(broken)} 条要点的依据引用未命中：{', '.join(broken[:6])}")
            warnings.append(f"{len(broken)} 条要点依据断链")
        if not args.quiet:
            print("         要点包：" + "、".join(p["file"].replace(".yaml", "") for p in packs))
    except Exception as e:  # noqa: BLE001
        print(f"  {bad_mark} 资源加载失败：{type(e).__name__}: {e}")
        problems.append("审查资源加载失败")

    # 大模型配置
    try:
        import yaml

        with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        llm = cfg.get("llm") or {}
        key = (os.environ.get("DEEPSEEK_API_KEY") or llm.get("api_key") or "").strip()
        enabled = bool(llm.get("enabled", False))
        if key and enabled:
            print(f"  {ok_mark} 大模型：已配置（{llm.get('model', 'deepseek-chat')}），"
                  f"提交语义判定时才会联网，其余全程离线")
        elif key:
            print(f"  {warn_mark} 大模型：有 Key 但 enabled=false，语义类要点将转人工确认")
            warnings.append("大模型未启用")
        else:
            print(f"  {warn_mark} 大模型：未配置 Key，语义类要点将转人工确认")
            warnings.append("未配置大模型 Key")
    except Exception as e:  # noqa: BLE001
        print(f"  {warn_mark} 读取 config.yaml 失败：{e}")

    # ---------- 结论 ----------
    line("结论")
    if problems:
        print(f"  {bad_mark} 无法启动，存在 {len(problems)} 个阻断问题：")
        for p in problems:
            print(f"         - {p}")
        print()
        print("  修复：按 start.bat 打印的三种方式之一处理，或执行")
        print("        python -m pip install -r requirements.txt")
    else:
        print(f"  {ok_mark} 环境可运行")
        if warnings:
            print(f"  提示（不阻断启动）：")
            for w in warnings:
                print(f"         - {w}")
        print()
        print("  启动：双击 start.bat，然后浏览器访问 http://localhost:%d" % PORT)
        print("  自检：python tools/check_env.py")
    print()
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
