# -*- coding: utf-8 -*-
"""命令行批量审查（供集成调用 / 批处理 / 业务员自助预审入口）。

用法（PDF / 图片 与 DOCX 两条通道共用；--auto 自动识别类型选包）：
  python tools/run_cli.py 合同.pdf --packs common,critical_illness --no-llm
  python tools/run_cli.py 合同.pdf --packs common,medical --out out/
  python tools/run_cli.py 合同.pdf --force-ocr --dpi 300
  python tools/run_cli.py 合同.pdf --annotate          # 额外输出带批注的 PDF 副本（仅 PDF / 图片通道）
  python tools/run_cli.py 合同.pdf --annotate-dir out/批注 --no-annot-summary
  python tools/run_cli.py 合同.docx --auto --no-llm    # Word 合同：自动选包（意见书 MD + 台账 CSV）
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import annotate as annotate_mod
from core import report as report_mod
from core.clause import parse_clauses
from core.engine import run_audit, summarize
from core.llm import LLMClient
from core.loader import load_document
from core.pipeline import classify_file
from core.registry import list_packs, load_checkpoints, load_regulations


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--packs", default="common,critical_illness",
                    help="逗号分隔的要点包名（不含 .yaml），如 common,medical / bank_general,bank_loan")
    ap.add_argument("--auto", action="store_true",
                    help="自动识别合同类型并选包（忽略 --packs；低置信/非合同会报错退出）")
    ap.add_argument("--dpi", type=int, default=220)
    ap.add_argument("--force-ocr", action="store_true")
    ap.add_argument("--no-llm", action="store_true", help="纯离线规则模式")
    ap.add_argument("--out", default="out")
    ap.add_argument("--annotate", action="store_true",
                    help="额外输出带批注的 PDF 副本（原件不改）")
    ap.add_argument("--annotate-dir", default="",
                    help="批注版输出目录，默认与 --out 相同")
    ap.add_argument("--no-annot-summary", action="store_true",
                    help="不在批注版开头插入置顶摘要页")
    ap.add_argument("--annotate-all", action="store_true",
                    help="连“通过”项也批注（默认只批注问题与待确认项）")
    args = ap.parse_args()

    regs = load_regulations()
    packs = list_packs()
    if args.auto:
        res = classify_file(args.file, dpi=args.dpi, force_ocr=args.force_ocr)
        names = list(res.packs)
        if not names:
            print(f"自动选包未命中（gate={res.gate} domain={res.domain} primary={res.primary}）；请改用 --packs 手动指定。")
            return 2
        print(f"[识别] {res.domain} / {res.primary or '—'} / 置信度 {res.confidence} → {names}")
    else:
        names = [f"{p.strip()}.yaml" for p in args.packs.split(",") if p.strip()]
        missing = [n for n in names if n not in {p["file"] for p in packs}]
        if missing:
            print("未知要点包：", missing, "可选：", [p["file"] for p in packs])
            return 2

    cps = load_checkpoints([p["path"] for p in packs if p["file"] in names], regs)
    doc = load_document(args.file, dpi=args.dpi, force_ocr=args.force_ocr)
    clauses = parse_clauses(doc)
    if doc.kind == "docx":
        print(f"[解析] {doc.filename} 类型=docx 段落={doc.para_count}（表格内 {doc.table_cells}） 条款={len(clauses)}")
    else:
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
    meta = {"packs": "、".join(names), "version": ver,
            "use_llm": "是" if (llm and llm.enabled) else "否"}

    annot_path = ""
    if (args.annotate or args.annotate_dir) and doc.kind == "docx":
        print("[批注] 批注版 PDF 仅适用于 PDF / 图片通道；DOCX 批注版由 T2（core.annotate_docx）接入，已跳过批注输出。")
    elif args.annotate or args.annotate_dir:
        from core.engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW
        sts = (ST_FAIL, ST_MISSING, ST_REVIEW, ST_PASS) if args.annotate_all else (ST_FAIL, ST_MISSING, ST_REVIEW)
        adir = args.annotate_dir or args.out
        os.makedirs(adir, exist_ok=True)
        stat = annotate_mod.annotate_pdf(
            args.file, findings,
            out_path=os.path.join(adir, f"{stem}_批注版.pdf"),
            statuses=sts, summary=s, meta=meta,
            add_summary=not args.no_annot_summary)
        annot_path = str(stat["out_path"])
        meta["annotated"] = "是"
        print(f"[批注] {stat['n_box']} 处框选 + {stat['n_note']} 条便签，"
              f"覆盖 {stat['n_finding']} 个要点，文首摘要 {stat['summary_pages']} 页；"
              f"需人工确认锚定 {stat['anchored_review']}/{stat['total_review']}，"
              f"疑似缺失锚定 {stat['anchored_missing']}/{stat['total_missing']} → {annot_path}")

    md = report_mod.to_markdown(doc, findings, s, meta)
    mp = os.path.join(args.out, f"预审意见书_{stem}.md")
    cp = os.path.join(args.out, f"审查台账_{stem}.csv")
    with open(mp, "w", encoding="utf-8") as f:
        f.write(md)
    with open(cp, "wb") as f:
        f.write(report_mod.to_csv_bytes(findings))
    print(f"[输出] {mp}\n[输出] {cp}")
    if annot_path:
        print(f"[输出] {annot_path}")
    return 0 if s["红线不合规"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
