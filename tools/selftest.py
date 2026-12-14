# -*- coding: utf-8 -*-
"""回归自测：用三份内置样例验证"该抓的抓到、不该报的不报"。

python tools/selftest.py            # 含 OCR（约 30 秒）
python tools/selftest.py --no-ocr   # 跳过扫描件用例
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.clause import parse_clauses
from core.engine import run_audit, summarize
from core.loader import load_document
from core.registry import DATA_DIR, list_packs, load_checkpoints, load_regulations

SAMPLE = os.path.join(DATA_DIR, "samples")
regs = load_regulations()
packs = {p["file"]: p["path"] for p in list_packs()}

fails = []


def audit(fname, pack_names, dpi=220, force_ocr=False):
    cps = load_checkpoints([packs[f"{n}.yaml"] for n in pack_names], regs)
    doc = load_document(os.path.join(SAMPLE, fname), dpi=dpi, force_ocr=force_ocr)
    cl = parse_clauses(doc)
    return run_audit(doc, cl, cps, None, use_llm=False), doc, cl


def get(findings, cid):
    return next((f for f in findings if f.cid == cid), None)


def check(cond, msg):
    print(("  ✔ " if cond else "  ✘ ") + msg)
    if not cond:
        fails.append(msg)


print("[用例 1] 重疾险文本版：应命中 7 项违规")
fs, doc, cl = audit("sample_critical_illness_text.pdf", ["common", "critical_illness"])
check(doc.kind == "text", f"识别为电子文本 PDF（实际 {doc.kind}）")
check(len(cl) == 17, f"条款切分 17 条（实际 {len(cl)}）")
for cid, why in [
    ("CI-001", "等待期 365 日 > 180 日"),
    ("CI-002", "犹豫期 10 日 < 15 日"),
    ("GEN-001", "免责条款未加粗提示"),
    ("GEN-002", "出现最终解释权"),
    ("GEN-003", "单方变更保险责任"),
    ("GEN-005", "合同成立/生效条款"),
    ("CI-005", "夹带满期生存给付"),
    ("CI-006", "随时解除合同且不退费"),
]:
    f = get(fs, cid)
    if cid == "GEN-005":
        check(f and f.status == "通过", f"GEN-005 应通过（{why}）")
    else:
        check(f and f.status == "不合规", f"{cid} 应判不合规（{why}），实际 {f.status if f else '缺失'}")
s = summarize(fs)
check(s["红线不合规"] == 6, f"红线不合规 6 项（实际 {s['红线不合规']}）")

print("[用例 2] 医疗险合规版：不应出现误报")
fs2, _, _ = audit("sample_medical_compliant.pdf", ["common", "medical"])
s2 = summarize(fs2)
check(s2["不合规"] == 0, f"不合规 0 项（实际 {s2['不合规']}）")
check(s2["疑似缺失"] == 0, f"疑似缺失 0 项（实际 {s2['疑似缺失']}）")
check(get(fs2, "MED-002").status == "通过", "MED-002『不保证续保』不应误判为含保证续保")
check(get(fs2, "GEN-007").status == "不适用", "GEN-007 短期险宽限期应判不适用")

if "--no-ocr" not in sys.argv:
    print("[用例 3] 重疾险扫描件：OCR 路径应命中关键红线")
    fs3, doc3, cl3 = audit("sample_critical_illness_scan.pdf", ["common", "critical_illness"], dpi=220)
    check(doc3.kind == "scanned", f"识别为扫描件（实际 {doc3.kind}）")
    check(len(cl3) >= 15, f"OCR 后仍能切出 ≥15 条条款（实际 {len(cl3)}）")
    check(get(fs3, "CI-001").status == "不合规", "OCR 后仍能读出等待期 365 日")
    check(get(fs3, "CI-002").status == "不合规", "OCR 后仍能读出犹豫期 10 日")
    check(get(fs3, "GEN-001").status == "需人工确认", "扫描件无字体信息，免责加粗检查应转人工确认（不猜测）")

print("[用例 4] 批注版 PDF：批注落点、原件不可变、页数与目录")
import hashlib
import tempfile

import pymupdf as fitz

from core.annotate import annotate_pdf

src4 = os.path.join(SAMPLE, "sample_critical_illness_text.pdf")
h0 = hashlib.md5(open(src4, "rb").read()).hexdigest()
out4 = os.path.join(tempfile.gettempdir(), "ia_selftest_annot.pdf")
st4 = annotate_pdf(src4, fs, out_path=out4, summary=s,
                   meta={"packs": "通用+重疾"})
h1 = hashlib.md5(open(src4, "rb").read()).hexdigest()
check(h0 == h1, "原件字节未被修改（只输出副本）")
check(st4["n_box"] >= 6, f"至少框选 6 处原文（实际 {st4['n_box']}）")
check(st4["n_note"] >= 6, f"至少挂 6 条便签（实际 {st4['n_note']}）")
check(st4["n_skip"] == 0, f"没有添加失败的注释（实际失败 {st4['n_skip']}）")
d4 = fitz.open(out4)
check(d4.page_count == doc.page_count + 1, f"页数 = 原件 {doc.page_count} + 摘要 1（实际 {d4.page_count}）")
check(len(d4.get_toc()) >= 6, f"写入目录便于跳转（实际 {len(d4.get_toc())} 条）")
# 批注必须锚定在原文范围内，且不越出页面
bad = 0
for p in d4:
    for an in p.annots():
        r = an.rect
        if r.x0 < -1 or r.y0 < -1 or r.x1 > p.rect.width + 1 or r.y1 > p.rect.height + 1:
            bad += 1
check(bad == 0, f"注释均在页面范围内（越界 {bad} 个）")
tp = d4[-1].get_text()
check("预审批注摘要" in tp, "末页为批注摘要")
check("问题清单" in tp, "摘要含问题清单")
d4.close()
os.remove(out4)

print()
if fails:
    print(f"自测失败 {len(fails)} 项：")
    for f in fails:
        print("  -", f)
    raise SystemExit(1)
print("全部自测通过。")
