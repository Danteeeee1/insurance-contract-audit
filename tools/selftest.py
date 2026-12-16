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
shift4 = st4["summary_pages"]
check(d4.page_count == doc.page_count + shift4,
      f"页数 = 置顶摘要 {shift4} 页 + 原件 {doc.page_count}（实际 {d4.page_count}）")
check(len(d4.get_toc()) >= 6, f"写入目录便于跳转（实际 {len(d4.get_toc())} 条）")
# 批注必须锚定在原文范围内，且不越出页面
bad = 0
for p in d4:
    for an in p.annots():
        r = an.rect
        if r.x0 < -1 or r.y0 < -1 or r.x1 > p.rect.width + 1 or r.y1 > p.rect.height + 1:
            bad += 1
check(bad == 0, f"注释均在页面范围内（越界 {bad} 个）")
front = "".join(d4[i].get_text() for i in range(shift4))
check("预审批注摘要" in front, f"摘要置于批注版最前（前 {shift4} 页）")
check("问题清单" in front, "摘要含问题清单")
check("需人工确认" in front and "已在原文框出最相关条款" in front, "摘要含需人工确认分区并说明原文已框选")
# 需人工确认项也必须在原文落框：每条都应有 evidence bbox 且 anchor_kind==related
rev = [f for f in fs if f.status == "需人工确认"]
check(bool(rev) and all(f.evidence and f.evidence[0].get("bbox") for f in rev),
      f"需人工确认项全部在原文标出（{len(rev)} 项）")
check(st4["total_review"] > 0 and st4["anchored_review"] == st4["total_review"],
      f"批注版需人工确认全部锚定（{st4['anchored_review']}/{st4['total_review']}）")
# 摘要页只允许“全文未定位”便签（贴在对应条目右侧），不得有框
sum_sq = 0
sum_notes = []
for i in range(shift4):
    pg = d4[i]
    for a in pg.annots():
        if a.type[1] == "Square":
            sum_sq += 1
        elif a.type[1] == "Text":
            sum_notes.append((i + 1, a.info.get("title", ""), fitz.Rect(a.rect)))
check(sum_sq == 0, f"摘要页不带框选（实际 {sum_sq} 个）")
check(len(sum_notes) == len(st4["unanchored"]),
      f"全文未定位项的便签改挂摘要条目旁（{len(sum_notes)}/{len(st4['unanchored'])}）")
bad_sum = []
for pno, ttl, ar in sum_notes:
    pg = d4[pno - 1]
    cid = ttl.split("]")[-1].strip().split("·")[0]
    hit = None
    for blk in pg.get_text("dict")["blocks"]:
        for ln in blk.get("lines", []):
            txt = "".join(s["text"] for s in ln["spans"])
            if cid and cid in txt:
                hit = ln["bbox"]
                break
        if hit:
            break
    if not hit or not (hit[1] - 5 <= ar.y0 <= hit[3] + 5) or ar.x0 < hit[2] - 2:
        bad_sum.append(cid)
check(not bad_sum, f"摘要便签与其条目同行且位于右侧（异常 {bad_sum}）")
# 正文页便签必须贴在它自己的框右侧、同高或上下最近一行内（不遮原文、不远离）
adj_bad = []
for pi in range(shift4, d4.page_count):
    pg = d4[pi]
    sq, tx = {}, []
    for a in pg.annots():
        t = a.info.get("title", "")
        if a.type[1] == "Square":
            sq.setdefault(t, []).append(fitz.Rect(a.rect))
        elif a.type[1] == "Text":
            tx.append((t, fitz.Rect(a.rect)))
    words = pg.get_text("words")
    for t, ar in tx:
        rects = sq.get(t) or []
        if not rects:
            adj_bad.append((pi + 1, t, "无对应框"))
            continue
        best = min(rects, key=lambda r: max(0.0, max(r.y0 - ar.y1, ar.y0 - r.y1)))
        gapy = max(0.0, max(best.y0 - ar.y1, ar.y0 - best.y1))
        if gapy > 24 or ar.x0 < best.x1 - 2:
            adj_bad.append((pi + 1, t, round(gapy, 1)))
        for w in words:
            if w[2] > ar.x0 + 1 and w[0] < ar.x1 - 1 and w[3] > ar.y0 + 1 and w[1] < ar.y1 - 1:
                adj_bad.append((pi + 1, t, "压住原文"))
                break
check(not adj_bad, f"正文便签均紧贴各自框的右侧（异常 {adj_bad[:3]}）")
# 原件页在批注版中整体后移 shift4
check("预审批注摘要" not in d4[shift4].get_text()[:200], "摘要后紧接原件第 1 页")
d4.close()
os.remove(out4)

print("[用例 5] 目录页排除与正文条款识别（真实条款件）")
real = os.path.join(SAMPLE, "real_cases")
p10 = os.path.join(real, "10_平安养老_个人综合意外伤害保险2020版条款.pdf")
p08 = os.path.join(real, "08_华贵人寿_华贵大麦2026_定期寿险条款.pdf")
p01 = os.path.join(real, "01_平安人寿_盛世福2025_重大疾病保险条款.pdf")
if all(os.path.exists(x) for x in (p10, p08, p01)):
    d10 = load_document(p10)
    check(d10.toc_pages == [1, 2, 3], f"点线目录页识别为 1–3 页（实际 {d10.toc_pages}）")
    check(all(l.page >= 4 for l in d10.body_lines), "目录页行不进入正文行")
    cl10 = parse_clauses(d10)
    check(len(cl10) >= 10 and all(c.page >= 4 for c in cl10),
          f"条款全部锚定在正文页（{len(cl10)} 条，页 {sorted(set(c.page for c in cl10))[:3]}…）")
    check(cl10[0].label.endswith("1.1 保险合同的构成"), f"编号体例切出「1.1 保险合同的构成」（实际 {cl10[0].label}）")
    cps10 = load_checkpoints([packs["common.yaml"], packs["accident.yaml"]], regs)
    fs10 = run_audit(d10, cl10, cps10, None, use_llm=False)
    ev_pages = {e["page"] for f in fs10 for e in f.evidence}
    check(all(p not in d10.toc_pages for p in ev_pages), f"命中证据不落在目录页（证据页 {sorted(ev_pages)}）")
    out5 = os.path.join(tempfile.gettempdir(), "ia_selftest_annot_toc.pdf")
    annotate_pdf(p10, fs10, out_path=out5, summary=summarize(fs10), meta={"packs": "通用+意外"})
    d5 = fitz.open(out5)
    annot_pages = {p.number + 1 for p in d5 if sum(1 for _ in (p.annots() or []))}
    check(bool(annot_pages) and not (annot_pages & set(d10.toc_pages)),
          f"批注落在正文页而非目录页（分布 {sorted(annot_pages)}）")
    d5.close()
    os.remove(out5)

    d08 = load_document(p08)
    check(d08.toc_pages == [1], f"首页条款索引识别为目录页（实际 {d08.toc_pages}）")
    cl08 = parse_clauses(d08)
    check(cl08 and cl08[0].page == 2 and cl08[0].label == "1.1 基本保险金额",
          f"折行标题拼回「1.1 基本保险金额」（实际 {cl08[0].label if cl08 else '无'}）")

    d01 = load_document(p01)
    check(d01.toc_pages == [1], f"首页阅读指引/索引识别为目录页（实际 {d01.toc_pages}）")
    cl01 = parse_clauses(d01)
    check(cl01 and cl01[0].label == "1.1 保险金额" and cl01[0].page == 2,
          f"同排多文本块切出「1.1 保险金额」（实际 {cl01[0].label if cl01 else '无'}）")

print("[用例 6] 银行要点包 schema v2 与依据链路校验")
from collections import Counter

from core.registry import validate_packs

bank_files = ("bank_general.yaml", "bank_loan.yaml", "bank_guarantee.yaml", "bank_creditcard.yaml")
for bf in bank_files:
    check(bf in packs, f"已装载银行要点包 {bf}")
bank_cps = load_checkpoints([packs[f] for f in bank_files], regs)
cnt = Counter(cid.split("-")[0] for cid in (c["id"] for c in bank_cps))
check(cnt.get("BGEN") == 30, f"通用包 30 条（实际 {cnt.get('BGEN')}）")
check(cnt.get("BLOAN") == 20 and cnt.get("BGUA") == 20 and cnt.get("BCC") == 20,
      f"借款/担保/信用卡各 20 条（实际 {cnt.get('BLOAN')}/{cnt.get('BGUA')}/{cnt.get('BCC')}）")
check(len(bank_cps) == 90, f"银行要点合计 90 条（实际 {len(bank_cps)}）")
all_problems = validate_packs(regs)
check(not all_problems, f"全部 12 个要点包校验通过（id 唯一 / basis 无断链 / method 合法），问题 {len(all_problems)} 个")
if all_problems:
    for p in all_problems[:5]:
        print("    -", p)
bank_regs = [r for r in regs.values() if set(r.applies_to) & {"银行通用", "借款合同", "担保合同", "信用卡", "银团贷款", "固定资产贷款", "流动资金贷款"}]
check(all(r.verified for r in bank_regs) and len(bank_regs) >= 50,
      f"银行法规 {len(bank_regs)} 条均已核对原文且带 url（缺 url {sum(1 for r in bank_regs if not r.url)} 条）")
pmeta = {p["file"]: p for p in list_packs()}
check(all(pmeta[f]["schema"] == "v2" and pmeta[f]["pack_type"] for f in bank_files),
      "银行包按 schema v2 装载（pack_id/pack_type/status 可读）")
check(pmeta["common.yaml"]["schema"] == "v1" and pmeta["common.yaml"]["domain"] == "保险",
      "旧保险包保持 v1 兼容（默认领域=保险）")

print()
if fails:
    print(f"自测失败 {len(fails)} 项：")
    for f in fails:
        print("  -", f)
    raise SystemExit(1)
print("全部自测通过。")
