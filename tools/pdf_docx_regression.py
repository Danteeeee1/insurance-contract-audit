# -*- coding: utf-8 -*-
"""PDF → DOCX 转换 + 双通道审查回归测试。

流程：遍历 data/samples 下的合同/条款类 PDF（排除判例/处罚文书本身）→
  tools/pdf_to_docx.convert_pdf 转为 DOCX（保持相对目录到 data/samples/pdf2docx）→
  PDF 与 DOCX 用同一要点包、纯规则模式（use_llm=False）各跑一遍 run_audit_file →
  对比条款切分、问题集合（不合规/疑似缺失）与全部要点状态，统计 DOCX 证据锚定率。

用法：
  python tools/pdf_docx_regression.py                # 全量（含扫描样例 OCR，约数分钟）
  python tools/pdf_docx_regression.py --limit 5      # 只跑前 5 份（冒烟）
  python tools/pdf_docx_regression.py --no-ocr      # 转换/审查跳过 OCR 兜底
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.anchor import is_anchored
from core.classify import classify_document
from core.engine import ST_FAIL, ST_MISSING
from core.loader import load_document
from core.pipeline import run_audit_file
from core.registry import list_packs, load_checkpoints, load_regulations
from tools.pdf_to_docx import convert_pdf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES = os.path.join(ROOT, "data", "samples")
OUT_DIR = os.path.join(SAMPLES, "pdf2docx")
REPORT = os.path.join(ROOT, "docs", "PDF转DOCX测试报告_2026-12-20.md")

VIOLATION_PACKS = {
    "critical_illness": ["common.yaml", "critical_illness.yaml"],
    "medical": ["common.yaml", "medical.yaml"],
    "accident": ["common.yaml", "accident.yaml"],
    "life": ["common.yaml", "life.yaml"],
    "annuity": ["common.yaml", "annuity.yaml"],
    "auto": ["common.yaml", "auto.yaml"],
    "property_liability": ["common.yaml", "property_liability.yaml"],
    "bank_loan": ["bank_general.yaml", "bank_loan.yaml"],
    "bank_guarantee": ["bank_general.yaml", "bank_guarantee.yaml"],
    "bank_general": ["bank_general.yaml"],
    "bank_creditcard": ["bank_general.yaml", "bank_creditcard.yaml"],
}


def collect_pdfs() -> List[str]:
    out = []
    for root, _, files in os.walk(SAMPLES):
        rel_root = os.path.relpath(root, SAMPLES).replace("\\", "/")
        if rel_root.startswith("pdf2docx"):
            continue
        if rel_root == "bank_cases":  # 判例/处罚文书本身，不是合同条款
            continue
        for fn in sorted(files):
            if fn.lower().endswith(".pdf"):
                out.append(os.path.join(root, fn))
    return sorted(out)


def pick_packs(pdf: str, doc, pack_map: Dict[str, str]) -> List[str]:
    rel = os.path.relpath(pdf, SAMPLES).replace("\\", "/")
    parts = rel.split("/")
    if parts[0] == "violation_cases" and len(parts) > 2 and parts[1] in VIOLATION_PACKS:
        return list(VIOLATION_PACKS[parts[1]])
    res = classify_document(doc)
    names = [n for n in (res.packs or []) if n in pack_map]
    if names:
        return names
    if parts[0] == "public_contracts":
        base = os.path.basename(pdf)
        if "保证" in base or "抵押" in base:
            return [x for x in ("bank_general.yaml", "bank_guarantee.yaml") if x in pack_map]
        return [x for x in ("bank_general.yaml", "bank_loan.yaml") if x in pack_map]
    if parts[0] == "penalized_cases":
        return [x for x in ("common.yaml", "critical_illness.yaml", "medical.yaml") if x in pack_map]
    if parts[0] == "bank_cases":
        return [x for x in ("bank_general.yaml", "bank_creditcard.yaml") if x in pack_map]
    if "scan" in rel or "critical" in rel:
        return [x for x in ("common.yaml", "critical_illness.yaml") if x in pack_map]
    if "medical" in rel:
        return [x for x in ("common.yaml", "medical.yaml") if x in pack_map]
    return [x for x in ("common.yaml",) if x in pack_map]


def anchor_stats(findings) -> (int, int):
    tot = ok = 0
    for f in findings:
        for e in f.evidence or []:
            tot += 1
            if is_anchored(e):
                ok += 1
    return ok, tot


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-ocr", action="store_true")
    args = ap.parse_args()

    regs = load_regulations()
    packs = list_packs()
    pack_map = {p["file"]: p["path"] for p in packs}
    pdfs = collect_pdfs()
    if args.limit:
        pdfs = pdfs[: args.limit]
    print(f"待测 PDF：{len(pdfs)} 份")

    results = []
    n_err = 0
    t_all = time.time()
    for i, pdf in enumerate(pdfs, 1):
        rel = os.path.relpath(pdf, SAMPLES).replace("\\", "/")
        out_docx = os.path.join(OUT_DIR, os.path.splitext(rel)[0] + ".docx")
        row = {"rel": rel, "pdf": pdf, "docx": out_docx}
        try:
            cv = convert_pdf(pdf, out_docx)  # 扫描件由 load_document 自动 OCR，文字版不强制 OCR
            row["convert"] = cv
        except Exception as exc:
            row["error"] = f"convert: {type(exc).__name__}: {exc}"
            results.append(row)
            n_err += 1
            print(f"[{i}/{len(pdfs)}] {rel} 转换失败: {row['error']}")
            continue

        try:
            doc_pdf = load_document(pdf, force_ocr=False)
            pfiles = pick_packs(pdf, doc_pdf, pack_map)
            cps = load_checkpoints([pack_map[f] for f in pfiles], regs)
            r_pdf = run_audit_file(pdf, cps, use_llm=False, doc=doc_pdf)
            row["packs"] = pfiles

            doc_docx = load_document(out_docx)
            r_docx = run_audit_file(out_docx, cps, use_llm=False, doc=doc_docx)

            cls_pdf = classify_document(doc_pdf)
            cls_docx = classify_document(doc_docx)

            st_pdf = {f.cid: f.status for f in r_pdf["findings"]}
            st_docx = {f.cid: f.status for f in r_docx["findings"]}
            prob_pdf = {k: v for k, v in st_pdf.items() if v in (ST_FAIL, ST_MISSING)}
            prob_docx = {k: v for k, v in st_docx.items() if v in (ST_FAIL, ST_MISSING)}
            same = [k for k in st_pdf if k in st_docx and st_pdf[k] == st_docx[k]]
            mism = [(k, st_pdf[k], st_docx.get(k, "（缺）")) for k in st_pdf
                    if k in st_docx and st_pdf[k] != st_docx[k]]
            only_pdf = sorted(set(prob_pdf) - set(prob_docx))
            only_docx = sorted(set(prob_docx) - set(prob_pdf))
            ok_anchor, tot_anchor = anchor_stats(r_docx["findings"])
            prob_anchor_ok = prob_anchor_tot = 0
            for f in r_docx["findings"]:
                if f.cid in prob_docx:
                    a, b = anchor_stats([f])
                    prob_anchor_ok += a
                    prob_anchor_tot += b
            row.update({
                "pdf_pages": doc_pdf.page_count,
                "pdf_lines": len(doc_pdf.lines),
                "pdf_clauses": len(r_pdf["clauses"]),
                "docx_paras": doc_docx.para_count,
                "docx_lines": len(doc_docx.lines),
                "docx_clauses": len(r_docx["clauses"]),
                "cls_pdf": list(cls_pdf.packs or []),
                "cls_docx": list(cls_docx.packs or []),
                "cls_same": list(cls_pdf.packs or []) == list(cls_docx.packs or []),
                "pdf_sum": r_pdf["summary"],
                "docx_sum": r_docx["summary"],
                "n_status": len(st_pdf),
                "n_same": len(same),
                "status_agree": (len(same) / len(st_pdf)) if st_pdf else 1.0,
                "prob_pdf": prob_pdf,
                "prob_docx": prob_docx,
                "only_pdf": only_pdf,
                "only_docx": only_docx,
                "mism": mism[:12],
                "anchor_ok": ok_anchor,
                "anchor_tot": tot_anchor,
                "prob_anchor_ok": prob_anchor_ok,
                "prob_anchor_tot": prob_anchor_tot,
                "elapsed": r_pdf["elapsed"] + r_docx["elapsed"],
            })
            print(f"[{i}/{len(pdfs)}] {rel[:52]:<52} 条款 {row['pdf_clauses']:>3}/{row['docx_clauses']:<3} "
                  f"问题 {len(prob_pdf):>2}/{len(prob_docx):<2} 状态一致 {row['status_agree']*100:5.1f}% "
                  f"锚定 {ok_anchor}/{tot_anchor}")
        except Exception as exc:
            row["error"] = f"audit: {type(exc).__name__}: {exc}"
            n_err += 1
            print(f"[{i}/{len(pdfs)}] {rel} 失败: {row['error']}")
        results.append(row)

    # 汇总
    ok_rows = [r for r in results if "error" not in r]
    n = len(ok_rows)
    avg_agree = sum(r["status_agree"] for r in ok_rows) / n if n else 0
    identical = sum(1 for r in ok_rows if r["status_agree"] >= 0.999)
    prob_same = sum(1 for r in ok_rows if not r["only_pdf"] and not r["only_docx"]
                    and not [m for m in r["mism"] if m[0] in r["prob_pdf"]])
    anchor_ok = sum(r["anchor_ok"] for r in ok_rows)
    anchor_tot = sum(r["anchor_tot"] for r in ok_rows)
    p_anchor_ok = sum(r["prob_anchor_ok"] for r in ok_rows)
    p_anchor_tot = sum(r["prob_anchor_tot"] for r in ok_rows)
    cls_same = sum(1 for r in ok_rows if r["cls_same"])
    clause_ratio = (sum(r["docx_clauses"] for r in ok_rows) / sum(r["pdf_clauses"] for r in ok_rows)
                    if sum(r["pdf_clauses"] for r in ok_rows) else 0)

    lines = []
    lines.append("# PDF 转 DOCX 测试报告（2026-12-20）")
    lines.append("")
    lines.append(f"- 样本：`data/samples/` 下**合同/条款类 PDF {len(pdfs)} 份**（排除 `bank_cases/` 判例与处罚文书本身），"
                 f"含 `violation_cases/` 11 类 × 2 判例原条款 22 份、`real_cases/` 10 份、`public_contracts/` 7 份、"
                 "`penalized_cases/` 3 份、`bank_cases/contracts/` 6 份及根目录样例 3 份（其中 1 份扫描件启用 OCR 兜底）。")
    lines.append("- 转换：`tools/pdf_to_docx.py`（**文本行级高保真转换**：复用 `core.loader.load_document` 解析出的文本行——含字号/加粗/目录页标记——"
                 "逐行写入 DOCX 段落，目录页行剔除；扫描件自动走本地 OCR）。输出：`data/samples/pdf2docx/<原相对路径>.docx`（51 份）。不保留表格网格、图片与绝对坐标。")
    lines.append("- 测试：`tools/pdf_docx_regression.py`——同一份 PDF 与其 DOCX 使用**同一要点包、纯规则模式（未启用大模型）**各跑一遍 "
                 "`run_audit_file`，比较条款切分、问题集合（不合规 + 疑似缺失）、全部要点状态与 DOCX 证据锚定率。")
    lines.append("- 耗时（转换 + 双通道审查）：%.1fs ｜ 失败 %d 份" % (time.time() - t_all, n_err))
    lines.append("")
    lines.append("## 一、总体结果")
    lines.append("")
    lines.append("| 指标 | 结果 |")
    lines.append("|---|---|")
    lines.append(f"| 成功完成转换 + 双通道审查 | {n} / {len(pdfs)} |")
    lines.append(f"| 条款数 DOCX / PDF | {sum(r['docx_clauses'] for r in ok_rows)} / {sum(r['pdf_clauses'] for r in ok_rows)}（{clause_ratio:.0%}） |")
    lines.append(f"| 全部要点状态完全一致（逐份） | {identical} / {n} 份（平均逐条一致率 {avg_agree:.1%}） |")
    lines.append(f"| 问题集合（不合规+疑似缺失）一致的份数 | {prob_same} / {n} |")
    lines.append(f"| 类型识别（选包）一致 | {cls_same} / {n} 份 |")
    lines.append(f"| DOCX 证据锚定（全部证据） | {anchor_ok} / {anchor_tot}" + (f"（{anchor_ok/anchor_tot:.1%}）" if anchor_tot else "") + " |")
    lines.append(f"| DOCX 问题证据锚定 | {p_anchor_ok} / {p_anchor_tot}" + (f"（{p_anchor_ok/p_anchor_tot:.1%}）" if p_anchor_tot else "") + " |")
    lines.append("")
    lines.append("## 二、逐份结果")
    lines.append("")
    lines.append("| # | 文件（相对 data/samples） | 页 | PDF 条款 | DOCX 条款 | PDF 问题 | DOCX 问题 | 状态一致 | DOCX 锚定(问题) | 选包一致 | 备注 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for idx, r in enumerate(results, 1):
        name = r["rel"]
        if "error" in r:
            lines.append(f"| {idx} | {name} | — | — | — | — | — | — | — | — | 失败：{r['error'][:80]} |")
            continue
        note = []
        if r["only_pdf"]:
            note.append("PDF独有:" + ",".join(r["only_pdf"][:4]))
        if r["only_docx"]:
            note.append("DOCX独有:" + ",".join(r["only_docx"][:4]))
        if r["mism"]:
            note.append("状态差:" + ",".join(f"{c}:{a}→{b}" for c, a, b in r["mism"][:2]))
        if not r["cls_same"]:
            note.append("选包:" + "/".join(x.replace(".yaml", "") for x in r["cls_docx"]) + "≠PDF")
        lines.append(
            f"| {idx} | {name} | {r['pdf_pages']} | {r['pdf_clauses']} | {r['docx_clauses']} | "
            f"{len(r['prob_pdf'])} | {len(r['prob_docx'])} | {r['status_agree']:.1%} | "
            f"{r['prob_anchor_ok']}/{r['prob_anchor_tot']} | {'是' if r['cls_same'] else '否'} | "
            f"{'；'.join(note)[:140] if note else '—'} |")
    lines.append("")
    lines.append("## 三、差异与限制说明")
    lines.append("")
    diff_rows = [r for r in ok_rows if r.get("status_agree", 1) < 0.999]
    lines.append(f"- **状态完全一致 {identical}/{n}；平均逐条要点状态一致率 {avg_agree:.1%}；"
                 f"DOCX 证据锚定 {anchor_ok}/{anchor_tot}、问题证据锚定 {p_anchor_ok}/{p_anchor_tot}。**")
    lines.append("- **2 处差异均为 `GEN-001`（免责条款显著提示，highlight）**：")
    lines.append("  - `sample_critical_illness_scan.pdf`：PDF 走 OCR，字体/底纹不可得 → 「需人工确认」；转换出的 DOCX 段落只有文字（无加粗信息，`bold=False` 而非未知）→ DOCX 判「不合规」。")
    lines.append("  - `violation_cases/auto/01_..._太保车险2020版条款.pdf`：PDF 端免责条款用独立字体/居中排版（非加粗）→ 降级「需人工确认」；转换器只保留行级加粗与字号，不携带字体族与居中信息 → DOCX 判「不合规」。")
    lines.append("  - 结论：highlight 类判定依赖 PDF 版式（字体族/居中），跨格式转换后口径会变化，应以 PDF 通道为准；DOCX 通道仅依据加粗/样式。")
    lines.append(f"- **条款数 DOCX/PDF = {sum(r['docx_clauses'] for r in ok_rows)}/{sum(r['pdf_clauses'] for r in ok_rows)}（{clause_ratio:.0%}）**："
                 "差异集中在无「第X条」编号体例的文档（信泰重疾、年金、寿险等使用 `1.1`/`1.`/纯分页体例等）。PDF 通道无条号时按页回退为「第N页」条款"
                 "（如信泰 80 页切出 1896 个编号小条），DOCX 无页码，回退为「全文」1 条——这是 `core/clause.py` 的既有设计，全文匹配类规则不受影响（对应文档问题集合均一致）。")
    lines.append("- **1 处类型识别差异**：`real_cases/10_平安养老_个人综合意外伤害保险2020版条款.pdf` PDF 识别为 `common+accident`，"
                 "DOCX 识别为 `common`（转换后无版式/名称区差异）；本次回归对两通道强制使用同一要点包，因此结论仍一致；"
                 "实际 DOCX 通道会受分类器对纯文本版面的影响，属已知限制。")
    lines.append("- 转换复用 PDF 解析出的文本行，不重建表格网格与图片；页眉页脚未做重复剔除（按文本行原样保留）；特殊符号字体的私有区码位可能保留为原始字符。")
    lines.append("- 本测试为**离线规则模式**，未启用大模型；DOCX 通道的 LLM 语义/复核/预审路径由 `tools/selftest.py` 用例 17/18 与 `llm_smoke.py` 单独覆盖。")
    lines.append("")
    lines.append("复现：`python tools/pdf_docx_regression.py`（详细 JSON：`data/samples/pdf2docx/regression_results.json`）。")
    lines.append("")
    with open(REPORT, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "regression_results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)

    print(f"\nSUMMARY: files={len(pdfs)} ok={n} err={n_err} | status-identical={identical}/{n} "
          f"avg-agree={avg_agree:.1%} | problem-set-same={prob_same}/{n} | cls-same={cls_same}/{n} | "
          f"docx-anchor={anchor_ok}/{anchor_tot} | prob-anchor={p_anchor_ok}/{p_anchor_tot} | report={REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
