# -*- coding: utf-8 -*-
"""命令行批量审查（供集成调用 / 批处理 / 业务员自助预审入口）。

用法：
  python tools/run_cli.py 合同.pdf --packs common,critical_illness --no-llm
  python tools/run_cli.py 合同.pdf --packs common,medical --out out/
  python tools/run_cli.py 合同.pdf --force-ocr --dpi 300
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import report as report_mod
from core.clause import parse_clauses
from core.engine import run_audit, summarize
from core.llm import LLMClient
from core.loader import load_document
from core.registry import list_packs, load_checkpoints, load_regulations


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--packs", default="common,critical_illness",
                    help="逗号分隔的要点包名（不含 .yaml），如 common,medical")
    ap.add_argument("--dpi", type=int, default=220)
    ap.add_argument("--force-ocr", action="store_true")
    ap.add_argument("--no-llm", action="store_true", help="纯离线规则模式")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()

    regs = load_regulations()
    packs = list_packs()
    names = [f"{p.strip()}.yaml" for p in args.packs.split(",") if p.strip()]
    missing = [n for n in names if n not in {p["file"] for p in packs}]
    if missing:
        print("未知要点包：", missing, "可选：", [p["file"] for p in packs])
        return 2

    cps = load_checkpoints([p["path"] for p in packs if p["file"] in names], regs)
    doc = load_document(args.file, dpi=args.dpi, force_ocr=args.force_ocr)
    clauses = parse_clauses(doc)
    print(f"[解析] {doc.filename} 类型={doc.kind} 页数={doc.page_count} 条款={len(clauses)}")

    llm = None
    if not args.no_llm:
        cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml")
        api_key = ""
        if os.path.exists(cfg_path):
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as f:
                api_key = ((yaml.safe_load(f) or {}).get("llm") or {}).get("api_key", "")
        api_key = os.environ.get("DEEPSEEK_API_KEY", api_key)
        if api_key:
            llm = LLMClient(api_key=api_key)

    findings = run_audit(doc, clauses, cps, llm, use_llm=bool(llm and llm.enabled))
    s = summarize(findings)
    print(f"[结果] 总要点 {s['总要点数']}｜红线不合规 {s['红线不合规']}｜不合规 {s['不合规']}｜"
          f"疑似缺失 {s['疑似缺失']}｜需人工确认 {s['需人工确认']}｜通过 {s['通过']}｜不适用 {s.get('不适用', 0)}")
    for f in findings:
        if f.is_problem:
            ev = f.evidence[0]["text"][:40] if f.evidence else ""
            print(f"  [{f.level}][{f.status}] {f.cid} {f.title}｜{ev}")

    os.makedirs(args.out, exist_ok=True)
    stem = os.path.splitext(doc.filename)[0]
    ver = "、".join(next(p["version"] for p in packs if p["file"] == n) for n in names)
    md = report_mod.to_markdown(doc, findings, s,
                                {"packs": "、".join(names), "version": ver,
                                 "use_llm": "是" if (llm and llm.enabled) else "否"})
    mp = os.path.join(args.out, f"预审意见书_{stem}.md")
    cp = os.path.join(args.out, f"审查台账_{stem}.csv")
    with open(mp, "w", encoding="utf-8") as f:
        f.write(md)
    with open(cp, "wb") as f:
        f.write(report_mod.to_csv_bytes(findings))
    print(f"[输出] {mp}\n[输出] {cp}")
    return 0 if s["红线不合规"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
