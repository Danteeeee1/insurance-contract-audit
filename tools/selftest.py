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

print("[用例 7] 合同类型识别与自动选包（core/classify.py）")
import csv as _csv
import io as _io

from core import report as _report
from core.classify import (
    classify_document as _cls_doc,
    classify_text as _cls_text,
    clear_llm_cache as _clear_llm,
    llm_refine as _llm_refine,
    suggested_packs_for as _suggest,
    validate_contract_types as _validate_ct,
)

FILLER = "本合同项下双方应遵循诚实信用原则履行各自义务，任何一方不得擅自变更或者解除本合同。"


def _mk(extra: str = "", repeat: int = 7) -> str:
    return "第一条 定义与解释\n" + FILLER * repeat + "\n" + extra


# 7.1 名称命中重疾 → critical_illness（高）；通用包自动带
r_ci = _cls_text(_mk("重大疾病保险责任：被保险人确诊重大疾病，保险人按本合同约定给付疾病保险金。", 8),
                 zone="XX人寿重大疾病保险条款")
check(r_ci.gate == "合同" and r_ci.domain == "保险" and r_ci.primary == "critical_illness"
      and r_ci.confidence == "高" and not r_ci.needs_confirm,
      f"名称命中重疾 → critical_illness（高置信），实际 {r_ci.gate}/{r_ci.domain}/{r_ci.primary}/{r_ci.confidence}")
check(r_ci.packs == ["common.yaml", "critical_illness.yaml"], f"自动带通用包 + 重疾包（实际 {r_ci.packs}）")

# 7.2 “意外伤害医疗保险” → 医疗主 + 意外附（最右中心词）
r_mix = _cls_text(_mk("本保险合同意外伤害医疗与疾病医疗费用按约定给付。", 8), zone="平安意外伤害医疗保险条款")
check(r_mix.primary == "medical" and r_mix.business_packs == ["medical", "accident"] and r_mix.confidence == "高",
      f"意外伤害医疗保险 → 医疗主 + 意外附（实际 {r_mix.primary}/{r_mix.business_packs}）")
check(r_mix.packs == ["common.yaml", "medical.yaml", "accident.yaml"], f"多标签包顺序 通用+主+附（实际 {r_mix.packs}）")

# 7.3 机构名先剥离：XX财产保险股份有限公司 个人医疗保险条款 → 不得命中 property_liability
r_org = _cls_text(_mk("本保险合同医疗费用保险金按约定给付。", 8), zone="XX财产保险股份有限公司 个人医疗保险条款")
check(r_org.primary == "medical" and "property_liability" not in r_org.business_packs,
      f"机构名剥离后不误判财产险（实际 {r_org.business_packs}）")

# 7.4 无名称、正文含借款要素 → bank_loan（中）；名称区首条正文提及《贷款合同》不抢主类型
loan_body = ("借款金额为人民币壹佰万元整，借款用途为流动资金周转，贷款人按本合同约定发放贷款；借款人应按期还款，"
             "贷款期限三年，借款利率按本合同约定执行；受托支付与自主支付按本合同约定办理，逾期罚息与复利按本合同约定计收。")
r_loan = _cls_text(_mk(loan_body, 6), zone="第一条 定义")
check(r_loan.domain == "银行" and r_loan.primary == "bank_loan" and r_loan.confidence == "中"
      and not r_loan.needs_confirm, f"正文兜底银行借款 → 中置信（实际 {r_loan.domain}/{r_loan.primary}/{r_loan.confidence}）")
check(r_loan.packs == ["bank_general.yaml", "bank_loan.yaml"], f"银行借款自动带通用 + 借款（实际 {r_loan.packs}）")

# 7.5 借款合同仅偶发“担保”→ 不追加；含独立担保专章且担保强特征 ≥4 → 追加（中，需确认）
r_noapp = _cls_text(_mk("借款金额及借款用途按本合同约定，贷款人发放贷款，借款人按期还款，罚息按本合同执行。"
                        "担保由双方另行约定，本合同项下的保证以另行签署的合同为准。", 6), zone="个人借款合同")
check(r_noapp.business_packs == ["bank_loan"], f"仅偶发担保词不追加担保包（实际 {r_noapp.business_packs}）")
gu_chapter = ("借款金额及借款用途按本合同约定，贷款人发放贷款，借款人按期还款，罚息按本合同执行。\n"
              "第十七章 担保条款\n本章保证人为借款人提供连带责任保证，担保范围为主债权及利息，"
              "保证期间为主债务履行期限届满之日起三年，保证方式为连带责任保证。")
r_app = _cls_text(_mk(gu_chapter, 6), zone="个人借款合同")
check("bank_guarantee" in r_app.business_packs and r_app.confidence == "中" and r_app.needs_confirm,
      f"独立担保专章 + 强特征≥4 → 追加担保包（中置信需确认），实际 {r_app.business_packs}/{r_app.confidence}/{r_app.needs_confirm}")
check(r_app.packs == ["bank_general.yaml", "bank_loan.yaml", "bank_guarantee.yaml"], f"追加后包列表（实际 {r_app.packs}）")

# 7.6 非合同 / 文本不足 → 不推荐任何包
case_txt = "民事判决书\n本院认为，案涉信用卡分期业务存在息费披露不充分的问题。判决如下：一、被告向原告支付欠款；二审案件受理费由被告负担。"
r_case = _cls_text(case_txt * 6, zone="信用卡纠纷民事判决书")
check(r_case.gate == "非合同" and not r_case.packs and r_case.needs_confirm,
      f"判例文书被门控拦下（实际 {r_case.gate}/{r_case.packs}）")
r_fee = _cls_text("", zone="关于调整信用卡分期业务收费标准的公告")
check(r_fee.gate == "文本不足" and not r_fee.packs, f"0 字正文公告判文本不足（实际 {r_fee.gate}）")

# 7.7 银行域命中但无业务包 → 仅通用包 + 提示；双域 → 混合不自动组合
r_nobiz = _cls_text(_mk("征信与授信查询按本合同约定进行；质押人应配合办理登记手续。", 8), zone="第一条 定义")
check(r_nobiz.domain == "银行" and r_nobiz.business_packs == [] and r_nobiz.packs == ["bank_general.yaml"]
      and "T-08" in r_nobiz.evidence["rules"],
      f"银行域无业务包 → 仅通用包（实际 {r_nobiz.domain}/{r_nobiz.packs}/{r_nobiz.evidence['rules']}）")
check(any("未匹配到业务包" in n for n in r_nobiz.evidence.get("notes", [])), "并提示未匹配到业务包，请手动选择")
r_mixed = _cls_text(_mk("本合同项下保险人承担保险责任，投保人按约定交付保险费。", 8), zone="个人借款合同及人寿保险条款")
check(r_mixed.domain == "混合" and r_mixed.business_packs == [] and r_mixed.packs == [] and r_mixed.needs_confirm
      and "T-07" in r_mixed.evidence["rules"], f"双域 → 混合不自动组合（实际 {r_mixed.domain}/{r_mixed.packs}）")

# 7.8 名称与正文冲突 → 低置信不预选；LLM 关闭 / 超时 / 非法 JSON / 引文不实 → 规则结果不变；合法复核才采纳
med_heavy = ("医疗费用保险金按本合同约定给付，住院医疗、门诊、免赔额、赔付比例、公费医疗、医疗费用补偿均按本合同执行；"
             "住院、手术、床位费、检查费、护理费、社会医疗保险、合理且必要、社保、医院等按本合同约定认定。")
r_conf = _cls_text(_mk(med_heavy, 6), zone="重大疾病保险条款")
check(r_conf.confidence == "低" and r_conf.primary == "critical_illness" and r_conf.business_packs == []
      and r_conf.needs_confirm and "T-02" in r_conf.evidence["rules"] and r_conf.packs == ["common.yaml"],
      f"名称与正文冲突 → 低置信仅带通用包（实际 {r_conf.confidence}/{r_conf.primary}/{r_conf.business_packs}/{r_conf.packs}）")


class _FakeLLM:
    enabled = True

    def __init__(self, payload=None, exc=None):
        self.payload, self.exc, self.calls = payload, exc, 0

    def classify_contract(self, system, user):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.payload


def _same(a, b) -> bool:
    return (a.confidence, a.source, a.packs, a.business_packs, a.needs_confirm) == \
           (b.confidence, b.source, b.packs, b.business_packs, b.needs_confirm)


z_conf = r_conf.evidence["zone"]
_clear_llm()
base = _llm_refine(r_conf, z_conf, None)
check(_same(base, r_conf), "LLM 关闭 → 规则结果不变（低置信仍转人工）")
_clear_llm()
bad = _FakeLLM(exc=TimeoutError("timeout"))
check(_same(_llm_refine(r_conf, z_conf, bad), r_conf), "LLM 超时 → 规则结果不变")
_clear_llm()
badjson = _FakeLLM(payload=None)
check(_same(_llm_refine(r_conf, z_conf, badjson), r_conf), "LLM 返回非法 JSON → 规则结果不变")
_clear_llm()
fake_ev = _FakeLLM(payload={"domain": "保险", "primary": "medical", "additional": [],
                            "reason": "引文不实", "evidence": "这句原文并不存在"})
check(_same(_llm_refine(r_conf, z_conf, fake_ev), r_conf), "LLM 引文回验失败 → 不采信、规则结果不变")
_clear_llm()
fake_oor = _FakeLLM(payload={"domain": "银行", "primary": "bank_loan", "additional": [],
                             "reason": "候选外", "evidence": "重大疾病保险条款"})
check(_same(_llm_refine(r_conf, z_conf, fake_oor), r_conf), "LLM 选候选外类型 → 丢弃、规则结果不变")
_clear_llm()
good = _FakeLLM(payload={"domain": "保险", "primary": "medical", "additional": ["critical_illness"],
                         "reason": "正文为医疗内容", "evidence": "重大疾病保险条款"})
r_llm = _llm_refine(r_conf, z_conf, good)
check(r_llm.source == "rule+llm" and r_llm.confidence == "中" and r_llm.needs_confirm
      and r_llm.business_packs == ["medical", "critical_illness"]
      and r_llm.packs == ["common.yaml", "medical.yaml", "critical_illness.yaml"],
      f"合法 LLM 复核被采纳为参考（中置信、仍需人工确认），实际 {r_llm.source}/{r_llm.confidence}/{r_llm.business_packs}")
check(good.calls == 1, f"LLM 复核只调用一次（实际 {good.calls}）")
_clear_llm()

# 7.9 配置校验（业务包缺词表条目只告警）
ct_problems, ct_warnings = _validate_ct()
check(not ct_problems, f"contract_types.yaml 校验通过（问题 {len(ct_problems)} 个）")
check(not ct_warnings, f"全部业务包均有类型词表条目（告警 {len(ct_warnings)} 条）")
fake_cfg_problems, fake_cfg_warnings = _validate_ct(cfg={
    "version": 1, "gate": {"min_chars": 300, "min_density": 0.5, "min_ratio": 0.5, "self_ref": ["本合同"],
                           "non_contract": ["判决如下"], "strip_patterns": ["["]},
    "domains": {"保险": {"general_pack": "common.yaml", "strong_terms": ["保险人"]}},
    "types": [{"pack": "common.yaml", "domain": "保险", "label": "x", "title_patterns": ["("],
               "strong_terms": ["a"], "core_terms": []}],
})
check(len(fake_cfg_problems) >= 3, f"坏词表能被校验发现（发现 {len(fake_cfg_problems)} 个问题）")

print("[用例 8] 多文件逐份选包与导出 meta（合同类型 / 置信度 / 识别方式）")
r_card = _cls_text(_mk("信用卡持卡人应于到期还款日偿还最低还款额，账单日与免息还款期按领用合约执行，"
                       "年费、取现、分期按本合同约定收取违约金。", 8), zone="信用卡（个人卡）领用合约")
check(r_card.domain == "银行" and r_card.primary == "bank_creditcard" and r_card.confidence == "高"
      and r_card.packs == ["bank_general.yaml", "bank_creditcard.yaml"],
      f"信用卡合约 → bank_creditcard（实际 {r_card.primary}/{r_card.packs}）")
check(set(r_ci.packs) != set(r_card.packs) and set(r_ci.packs) != set(r_loan.packs),
      "保险 / 信用卡 / 借款三类各自选包不同（逐份取包）")
check(_suggest("bank_loan") == ["bank_general.yaml", "bank_loan.yaml"]
      and _suggest("critical_illness") == ["common.yaml", "critical_illness.yaml"],
      f"候选按钮按域带通用包（实际 {_suggest('bank_loan')} / {_suggest('critical_illness')}）")
meta8 = {"packs": "通用条款合规、重大疾病保险", "version": "1.0", "use_llm": "否",
         "contract_type": "重大疾病保险", "confidence": "高", "route_source": "自动识别（规则）"}
md8 = _report.to_markdown(doc, fs, s, meta8)
check("合同类型：重大疾病保险 ｜ 识别置信度：高 ｜ 识别方式：自动识别（规则）" in md8,
      "意见书头部写入合同类型 / 置信度 / 识别方式")
check("## 四、通过项" in md8 and ("## 五、不适用项" in md8 or "不适用项" not in md8) and "## 六、说明" in md8,
      "意见书章节编号不再重复（通过项 / 不适用项 / 说明）")
csv8 = _report.to_csv_bytes(fs, {"contract_type": "重大疾病保险"})
rows8 = list(_csv.reader(_io.StringIO(csv8.decode("utf-8-sig"))))
check(rows8 and "合同类型" in rows8[0] and rows8[1][rows8[0].index("合同类型")] == "重大疾病保险",
      "台账 CSV 增加「合同类型」列")

print("[用例 9] 真实素材回归：公开借款/担保合同 + 保险 + 信用卡 + 非合同")
pub_dir = os.path.join(SAMPLE, "public_contracts", "loan_guarantee")
PUB_CASES = [
    ("BOC_个人一手住房贷款合同_2024年修订版.pdf", "bank_loan"),
    ("BOC_个人二手住房贷款合同_2024年修订版.pdf", "bank_loan"),
    ("BOC_个人贷款合同_2025年版.pdf", "bank_loan"),
    ("BOC_个人经营贷款线上随借随还贷款合同_2025年版.pdf", "bank_loan"),
    ("BOC_个人贷款保证合同_2025年版.pdf", "bank_guarantee"),
    ("BOC_个人循环贷款最高额保证合同_2025年版.pdf", "bank_guarantee"),
    ("BOC_个人贷款抵押合同_2025年版.pdf", "bank_guarantee"),
]
if os.path.isdir(pub_dir):
    for fn9, exp9 in PUB_CASES:
        fp9 = os.path.join(pub_dir, fn9)
        if not os.path.exists(fp9):
            continue
        r9 = _cls_doc(load_document(fp9))
        check(r9.gate == "合同" and r9.primary == exp9 and r9.confidence == "高"
              and r9.packs == ["bank_general.yaml", f"{exp9}.yaml"],
              f"{fn9[:26]} → {exp9}（实际 {r9.primary}/{r9.packs}/{r9.confidence}）")
else:
    print("  （未找到公开合同目录，跳过）")

if os.path.exists(p10) and os.path.exists(p01) and os.path.exists(p08):
    r_p01 = _cls_doc(load_document(p01))
    check(r_p01.primary == "critical_illness" and r_p01.packs == ["common.yaml", "critical_illness.yaml"],
          f"盛世福重疾 → critical_illness（实际 {r_p01.primary}）")
    r_p10 = _cls_doc(load_document(p10))
    check(r_p10.primary == "accident" and r_p10.business_packs == ["accident"],
          f"综合意外险 → accident（实际 {r_p10.primary}/{r_p10.business_packs}）")
    r_p08 = _cls_doc(load_document(p08))
    check(r_p08.primary == "life", f"定期寿险 → life（实际 {r_p08.primary}）")
    r_p07 = _cls_doc(load_document(os.path.join(real, "07_平安产险_意外伤害医疗保险_平安e生保款条款.pdf")))
    check(r_p07.primary == "medical" and r_p07.business_packs == ["medical", "accident"],
          f"意外伤害医疗保险 → 医疗主 + 意外附（实际 {r_p07.business_packs}）")

cc_dir = os.path.join(SAMPLE, "bank_cases", "contracts")
cc_file = os.path.join(cc_dir, "02_兴业银行信用卡（个人卡）领用合约（立享卡）_20260818公示版.pdf")
if os.path.exists(cc_file):
    r_cc = _cls_doc(load_document(cc_file))
    check(r_cc.primary == "bank_creditcard" and r_cc.confidence == "高",
          f"兴业信用卡领用合约 → bank_creditcard（实际 {r_cc.primary}/{r_cc.confidence}）")
case_file = os.path.join(SAMPLE, "bank_cases", "05_鲁法案例2021-495_信用卡息费年24%上限案.pdf")
if os.path.exists(case_file):
    r_case5 = _cls_doc(load_document(case_file))
    check(r_case5.gate != "合同" and not r_case5.packs,
          f"案例文书（名称区含信用卡/借款词）被门控拦下（实际 {r_case5.gate}/{r_case5.packs}）")
fee_file = os.path.join(cc_dir, "02c_兴业银行调整部分信用卡分期业务收费标准公告_20190404.pdf")
if os.path.exists(fee_file):
    r_fee2 = _cls_doc(load_document(fee_file))
    check(r_fee2.gate == "文本不足" and not r_fee2.packs, f"费率公告判文本不足（实际 {r_fee2.gate}）")

print("[用例 10] T0' 规则校准回归（自动选包 + 无模型：7 份公开合同 0 疑似缺失）")
if os.path.isdir(pub_dir):
    for fn10, exp10 in PUB_CASES:
        fp10 = os.path.join(pub_dir, fn10)
        if not os.path.exists(fp10):
            continue
        d10 = load_document(fp10)
        r10 = _cls_doc(d10)
        cps10 = load_checkpoints([packs[f] for f in r10.packs], regs)
        f10 = run_audit(d10, parse_clauses(d10), cps10, None, use_llm=False)
        s10 = summarize(f10)
        check(s10.get("疑似缺失", 0) == 0, f"{fn10[:28]} 无疑似缺失（实际 {s10.get('疑似缺失')}）")
        by10 = {x.cid: x.status for x in f10}
        if exp10 == "bank_loan":
            check(by10.get("BGEN-002") == "不适用" and by10.get("BGEN-014") == "通过"
                  and by10.get("BLOAN-001") == "通过" and by10.get("BLOAN-011") == "通过",
                  f"  借款校准点：BGEN-002 不适用 / BGEN-014、BLOAN-001、BLOAN-011 通过"
                  f"（实际 {by10.get('BGEN-002')}/{by10.get('BGEN-014')}/{by10.get('BLOAN-001')}/{by10.get('BLOAN-011')}）")
        else:
            check(by10.get("BGEN-002") == "不适用" and by10.get("BGEN-014") == "不适用"
                  and by10.get("BGUA-003") == "通过" and by10.get("BGUA-009") == "通过",
                  f"  担保校准点：BGEN-002、BGEN-014 不适用 / BGUA-003、BGUA-009 通过"
                  f"（实际 {by10.get('BGEN-002')}/{by10.get('BGEN-014')}/{by10.get('BGUA-003')}/{by10.get('BGUA-009')}）")
            if "抵押" in fn10:
                check(by10.get("BGUA-001") == "不适用" and by10.get("BGUA-015") == "通过",
                      f"  抵押合同：BGUA-001 不适用、BGUA-015 通过（实际 {by10.get('BGUA-001')}/{by10.get('BGUA-015')}）")
    pm10 = {p["file"]: p for p in list_packs()}
    check(all(pm10[x]["version"] == "1.0.1" for x in ("bank_general.yaml", "bank_loan.yaml", "bank_guarantee.yaml")),
          "银行三包版本记为 v1.0.1（changelog 已追加）")

print("[用例 11] T0' 样例工厂：6 份合成 DOCX 与 manifest 一致 + 无模型基线真值 + Anchor 接口")
import hashlib as _hashlib

import yaml as _yaml

from core.anchor import Anchor as _Anchor, is_anchored as _is_anchored
import tools.make_docx_samples as _ms

_step4 = os.path.join(SAMPLE, "step4")
_manifest_p = os.path.join(_step4, "manifest.yaml")
if not (os.path.isdir(_step4) and os.path.exists(_manifest_p)):
    check(False, "缺少 data/samples/step4/manifest.yaml（先运行 python tools/make_docx_samples.py）")
else:
    with open(_manifest_p, "r", encoding="utf-8") as _fh:
        _mf = _yaml.safe_load(_fh) or {}
    _samples = _mf.get("samples") or []
    _by_id = {s.get("id"): s for s in _samples}
    _ids = [s.get("id") for s in _samples]
    check(_ids == ["S4-01", "S4-02", "S4-03", "S4-04", "S4-05", "S4-06"],
          f"manifest 含 6 份样例且编号齐备（实际 {_ids}）")
    _fields = ("id", "file", "source_type", "base", "source_url", "injections", "expected",
               "must_not_hit", "pages_est", "sha256", "note")
    check(all(all(k in s for k in _fields) and "rule" in (s.get("expected") or {})
              and "llm" in (s.get("expected") or {}) for s in _samples),
          "manifest 字段齐备（expected.rule / expected.llm / must_not_hit / pages_est / sha256）")
    _bases, _paths = {}, {}
    for _s in _samples:
        _sid = _s["id"]
        _p = os.path.join(_step4, _s["file"])
        if not os.path.exists(_p):
            check(False, f"{_sid} 样例文件存在 {_s['file']}")
            continue
        _paths[_sid] = _p
        with open(_p, "rb") as _fh:
            _sha = _hashlib.sha256(_fh.read()).hexdigest()
        _b = _ms.baseline(_p)
        _bases[_sid] = _b
        _got = sorted(cid for cid, _, _ in _b["problems"])
        _res = _b["classify"]
        check(_sha == _s["sha256"], f"{_sid} sha256 与 manifest 一致（{_sha[:10]}…）")
        check(_res.gate == "合同" and _res.primary == "bank_loan" and _res.confidence == "高"
              and _b["packs"] == ["bank_general.yaml", "bank_loan.yaml"],
              f"  {_sid} 识别为 bank_loan/高置信并自动选包（实际 {_res.gate}/{_res.primary}/{_res.confidence}/"
              f"{'+'.join(_b['packs'])}）")
        check(_got == sorted(_s["expected"]["rule"]) and _b["pages"] == _s["pages_est"],
              f"  {_sid} 无模型基线命中 == expected.rule 且 pages_est={_s['pages_est']}"
              f"（实际 {_got} / {_b['pages']} 页）")
        check(not (set(_got) & set(_s.get("must_not_hit") or [])),
              f"  {_sid} 未命中 must_not_hit（{len(_s.get('must_not_hit') or [])} 项，交集为空）")

    # 11.1 S4-01：与公开底本 PDF 同内容差分（条款编号 + 50 条要点状态）
    if "S4-01" in _bases:
        _b01 = _bases["S4-01"]
        _pdf01 = os.path.join(SAMPLE, "public_contracts", "loan_guarantee",
                              "BOC_个人一手住房贷款合同_2024年修订版.pdf")
        _seq01, _ = _ms.read_docx(_paths["S4-01"])
        _doc01, _ = _ms.pseudo_document("S4-01", _seq01)
        _cl_doc = parse_clauses(_doc01)
        if os.path.exists(_pdf01):
            _d01 = load_document(_pdf01)
            _r01 = _cls_doc(_d01)
            _cl_pdf = parse_clauses(_d01)
            _f01 = run_audit(_d01, _cl_pdf, load_checkpoints([packs[f] for f in _r01.packs], regs),
                             None, use_llm=False)
            check([c.label for c in _cl_doc] == [c.label for c in _cl_pdf],
                  f"  S4-01 转制 DOCX 与底本 PDF 切出相同 {len(_cl_doc)} 个条款编号")
            check(sorted((f.cid, f.status) for f in _b01["findings"])
                  == sorted((f.cid, f.status) for f in _f01),
                  "  S4-01 转制 DOCX 与底本 PDF 的 50 条要点状态完全一致（通过 19 / 需人工确认 27 / 不适用 4）")
        else:
            print("  （未找到 S4-01 底本 PDF，跳过差分）")

    # 11.2 S4-02 已知问题版 / S4-03 修复版
    if "S4-02" in _bases:
        _b02 = _bases["S4-02"]
        check(_b02["pages"] >= 20 and _b02["paragraphs"] >= 100 and _b02["table_cells"] >= 100,
              f"  S4-02 主样例规模：{_b02['pages']} 页 / 段落 {_b02['paragraphs']} / "
              f"表格单元格 {_b02['table_cells']}（≥20 页且 ≥100 段）")
        _st02 = {cid: (lvl, st) for cid, lvl, st in _b02["problems"]}
        check(_st02.get("BGEN-023") == ("红线", "不合规") and _st02.get("BGEN-017") == ("高", "不合规")
              and _st02.get("BGEN-025") == ("中", "不合规") and len(_st02) == 3,
              f"  S4-02 注入命中 3 项规则问题 BGEN-023(红线)/BGEN-017(高)/BGEN-025(中)（实际 {_b02['problems']}）")
        _inj02 = _by_id["S4-02"]["injections"]
        check(len(_inj02) == 8 and all(all(k in i for k in ("id", "source", "target", "summary", "expected_rule"))
                                       for i in _inj02),
              f"  S4-02 injections 记录 8 条注入（实际 {len(_inj02)}）")
        _b03 = _bases.get("S4-03")
        if _b03 is not None:
            check(_b03["problems"] == [] and _b03["pages"] >= 20,
                  f"  S4-03 修复版 {_b03['pages']} 页，规则要点 0 问题（实际 {_b03['problems']}）")
            check({"BGEN-017", "BGEN-023", "BGEN-025"} <= set(_by_id["S4-03"]["must_not_hit"]),
                  "  S4-03 must_not_hit 覆盖三项已修复问题 BGEN-017/023/025")

    # 11.3 S4-04 表格与自动编号
    if "S4-04" in _bases:
        _b04 = _bases["S4-04"]
        _nums04 = _b04["auto_nums"]
        check(_b04["table_cells"] >= 24
              and all(x in _nums04 for x in ("第四条", "第五条", "第六条", "第七条", "第八条"))
              and all(x in _nums04 for x in ("1、", "2、", "3、", "4、")),
              f"  S4-04 表格 {_b04['table_cells']} 格 + 自动编号回读（{_nums04}）")
        check(_b04["clauses"] == 10 and _b04["problems"] == [],
              f"  S4-04 自动编号 4–8 条参与切分，共 {_b04['clauses']} 条、规则要点 0 问题（实际 {_b04['problems']}）")

    # 11.4 S4-05 缺条款
    if "S4-05" in _bases:
        _b05 = _bases["S4-05"]
        _leak = [w for w in ("币种", "币别", "期限", "还款方式", "还款安排", "年利率", "年化利率", "年化")
                 if w in _b05["all_text"]]
        check(not _leak, f"  S4-05 全文不含缺失要素词（防止要点被误判“通过”）{('泄漏 ' + str(_leak)) if _leak else ''}")
        check(sorted((cid, st) for cid, _, st in _b05["problems"])
              == [("BGEN-014", "疑似缺失"), ("BLOAN-001", "疑似缺失"), ("BLOAN-002", "疑似缺失")],
              f"  S4-05 仅 BGEN-014 / BLOAN-001 / BLOAN-002 三项“疑似缺失”（实际 {_b05['problems']}）")

    # 11.5 S4-06 超长条款
    if "S4-06" in _bases:
        _b06 = _bases["S4-06"]
        check(_b06["max_clause"] >= 8000 and _b06["clauses"] == 7 and _b06["problems"] == [],
              f"  S4-06 超长第二条 {_b06['max_clause']} 字（≥8000），共 {_b06['clauses']} 条、规则要点 0 问题"
              f"（实际 {_b06['problems']}）")

# 11.6 Anchor 接口快速验证（PDF / DOCX 共用锚点，T1 起由 loader_docx 产出）
_a1 = _Anchor.from_docx(5, 1, 3)
check(_a1.anchored and _a1.span() == (1, 3), "Anchor.from_docx(5,1,3) 已锚定且 span=(1,3)")
_a2 = _Anchor.from_pdf(2, (1, 2, 3, 4), clause_label="第三条")
_a2_back = _Anchor.from_dict(_a2.to_dict())
check(_a2.anchored and _a2_back == _a2 and _a2_back.bbox == (1.0, 2.0, 3.0, 4.0),
      "Anchor.from_pdf → to_dict → from_dict 往返一致（bbox 归一为 float 元组）")
_a3 = _Anchor.from_docx(0, None, None, block="tbl:1:0:2")
check(_a3.anchored and _a3.span() == (0, 0) and _a3.block == "tbl:1:0:2",
      "表格内段落 Anchor（block 地址）已锚定、缺省 span=(0,0)")
check(not _Anchor(kind="docx").anchored and not _Anchor(kind="pdf", page=1).anchored,
      "缺 para_idx / bbox 的 Anchor 视为未锚定")
check(_is_anchored({"bbox": [1, 2, 3, 4]}) and _is_anchored({"para_idx": 7}) and not _is_anchored({}),
      "is_anchored 兼容 PDF bbox 与 DOCX para_idx")

print("[用例 12] T1 DOCX 读取与切分（loader_docx）：条款 + Anchor(para_idx) + 表格/自动编号 + 与 PDF 同内容 + 通道分离")
import time as _time

from core import pipeline as _pipeline

_t_docx = {
    "S4-01": "S4-01_一手住房贷款合同_公开底本转制.docx",
    "S4-02": "S4-02_个人借款合同_已知问题版.docx",
    "S4-03": "S4-03_个人借款合同_修复版.docx",
    "S4-04": "S4-04_变体_表格与自动编号.docx",
    "S4-05": "S4-05_变体_缺条款.docx",
    "S4-06": "S4-06_变体_超长条款.docx",
}
_t_dir = os.path.join(SAMPLE, "step4", "docx")
if not os.path.isdir(_t_dir):
    check(False, "缺少 data/samples/step4/docx/（先运行 python tools/make_docx_samples.py）")
else:
    with open(_ms.MANIFEST_PATH, "r", encoding="utf-8") as _t_fh:
        _t_mf = {s["id"]: s for s in ((_yaml.safe_load(_t_fh) or {}).get("samples") or [])}
    _t_runs = {}
    for _t_sid, _t_fn in _t_docx.items():
        _t_p = os.path.join(_t_dir, _t_fn)
        if not os.path.exists(_t_p):
            check(False, f"{_t_sid} 样例文件存在 {_t_fn}")
            continue
        _t_d = load_document(_t_p)
        _t_res = _cls_doc(_t_d)
        _t_cps = load_checkpoints([packs[f] for f in _t_res.packs], regs)
        _t_r = _pipeline.run_audit_file(_t_p, _t_cps, name=_t_fn, use_llm=False)
        _t_runs[_t_sid] = (_t_d, _t_r)
        _t_got = sorted(f.cid for f in _t_r["findings"]
                        if f.method != "llm" and f.status in ("不合规", "疑似缺失"))
        _t_exp = sorted((_t_mf.get(_t_sid) or {}).get("expected", {}).get("rule") or [])
        check(_t_d.kind == "docx" and _t_d.page_count == 0
              and all(l.para_idx is not None and l.char_start == 0 and l.char_end == len(l.text)
                      for l in _t_d.lines),
              f"{_t_sid} loader_docx：kind=docx、每行带 para_idx 与 [0,len) 字符区间"
              f"（段落 {_t_d.para_count}、表格内段落 {_t_d.table_cells}、文本行 {len(_t_d.lines)}）")
        check(_t_res.gate == "合同" and _t_res.primary == "bank_loan" and _t_r["channel"] == "docx"
              and _t_got == _t_exp,
              f"  {_t_sid} 经统一管线 run_audit_file 审查，规则命中 == manifest expected.rule"
              f"（实际 {_t_got}，{_t_r['elapsed']}s）")

    # 12.1 S4-02 主样例：条款 ≥10 且每条有 Anchor(para_idx)；规则证据可回原文（区间文本 == 命中词）
    if "S4-02" in _t_runs:
        _t_d, _t_r = _t_runs["S4-02"]
        _t_cl = _t_r["clauses"]
        check(len(_t_cl) >= 10 and all(c.anchor().anchored and c.anchor().kind == "docx"
                                       and c.anchor().para_idx is not None for c in _t_cl),
              f"S4-02 切出 {len(_t_cl)} 条（≥10），每条条款锚点 Anchor(kind=docx, para_idx) 均已锚定")
        _t_by = {f.cid: f for f in _t_r["findings"]}
        _t_slices = []
        for _t_cid, _t_want in (("BGEN-023", "向亲友催收"), ("BGEN-017", "默认勾选"), ("BGEN-025", "有权直接扣划")):
            _t_f = _t_by.get(_t_cid)
            _t_ev = (_t_f.evidence or [{}])[0] if _t_f else {}
            _t_line = next((l for l in _t_d.lines if l.para_idx == _t_ev.get("para_idx")), None)
            _t_slices.append(bool(_t_line) and _t_line.text[_t_ev["char_start"]:_t_ev["char_end"]] == _t_want
                             and _is_anchored(_t_ev) and _t_ev.get("kind") == "docx" and not _t_ev.get("related"))
        check(all(_t_slices) and len(_t_by["BGEN-023"].evidence) == 2,
              "S4-02 三项规则命中证据均为 DOCX 直接锚点，且区间文本 == 命中词（向亲友催收 / 默认勾选 / 有权直接扣划）")
        check(_t_r["elapsed"] < 5.0, f"S4-02 解析 + 规则审查耗时 {_t_r['elapsed']}s（目标 ≤5s）")
        _t_anch = sum(1 for f in _t_r["findings"] for e in f.evidence if _is_anchored(e))
        _t_tot = sum(1 for f in _t_r["findings"] for e in f.evidence)
        check(_t_tot > 0 and _t_anch == _t_tot,
              f"S4-02 全部证据均已锚定（{_t_anch}/{_t_tot}，无 0,0,0,0 占位框）")

    # 12.2 S4-04 表格与自动编号：手动第一至三条 + numPr 自动第四至八条 → 10 条；表内段落带 block 地址
    if "S4-04" in _t_runs:
        _t_d, _t_r = _t_runs["S4-04"]
        _t_nos = [c.no for c in _t_r["clauses"]]
        check(_t_nos == ["第一条", "第二条", "第三条", "第四条", "第五条", "第六条", "第七条", "第八条",
                         "第九条", "第十条"],
              f"S4-04 手动 + 自动编号混排切出 10 条（实际 {_t_nos}）")
        _t_blk = [l for l in _t_d.lines if l.block]
        check(len(_t_blk) == _t_d.table_cells == 118
              and all((l.block or "").startswith("tbl:") and (l.block or "").count(":") == 3
                      and l.block.split(":")[1:].count("") == 0 and l.para_idx is not None for l in _t_blk),
              f"S4-04 表内文本段落 {len(_t_blk)} 个均带 block 地址（如 {_t_blk[0].block}）与 para_idx")
        _t_tbl_ev = [(f.cid, e) for f in _t_r["findings"] for e in f.evidence if e.get("block")]
        _t_ok_ev = []
        for _t_cid, _t_e in _t_tbl_ev[:4]:
            _t_line = next((l for l in _t_d.lines if l.para_idx == _t_e["para_idx"]), None)
            _t_ok_ev.append(bool(_t_line) and _t_line.block == _t_e["block"] and _is_anchored(_t_e)
                            and _t_line.text[_t_e["char_start"]:_t_e["char_end"]] != "")
        _t_eg = f"{_t_tbl_ev[0][0]}@{_t_tbl_ev[0][1]['block']}" if _t_tbl_ev else "无"
        check(len(_t_tbl_ev) >= 4 and all(_t_ok_ev),
              f"S4-04 表内段落证据可锚定且区间文本非空（{len(_t_tbl_ev)} 条，如 {_t_eg}）")

    # 12.3 S4-05 缺条款：13 条且仅 BGEN-014 / BLOAN-001 / BLOAN-002 三项疑似缺失
    if "S4-05" in _t_runs:
        _t_d, _t_r = _t_runs["S4-05"]
        _t_probs = sorted((f.cid, f.status) for f in _t_r["findings"] if f.is_problem)
        check(len(_t_r["clauses"]) == 13 and _t_probs
              == [("BGEN-014", "疑似缺失"), ("BLOAN-001", "疑似缺失"), ("BLOAN-002", "疑似缺失")],
              f"S4-05 切出 13 条、缺少要素仅三项疑似缺失（实际 {_t_probs}）")

    # 12.4 S4-03 修复版：规则 0 问题；S4-06 超长条款仍为 7 条且第二条 >8000 字
    if "S4-03" in _t_runs:
        _t_r3 = _t_runs["S4-03"][1]
        check(not any(f.is_problem for f in _t_r3["findings"]),
              "S4-03 修复版经 DOCX 真实解析后规则要点 0 问题")
    if "S4-06" in _t_runs:
        _t_d6, _t_r6 = _t_runs["S4-06"]
        _t_max = max(len(c.text) for c in _t_r6["clauses"])
        check(len(_t_r6["clauses"]) == 7 and _t_max > 8000
              and _t_r6["clauses"][1].anchor().anchored,
              f"S4-06 超长条款：7 条，第二条 {_t_max} 字（>8000），锚点不截断")

    # 12.5 S4-01：与同内容 PDF 底本条款编号集合一致、50 条要点状态一致
    if "S4-01" in _t_runs:
        _t_pdf = os.path.join(pub_dir, "BOC_个人一手住房贷款合同_2024年修订版.pdf")
        if os.path.exists(_t_pdf):
            _t_d01, _t_r01 = _t_runs["S4-01"]
            _t_dp = load_document(_t_pdf)
            _t_rp = _pipeline.run_audit_file(_t_pdf, load_checkpoints(
                [packs[f] for f in _cls_doc(_t_dp).packs], regs), use_llm=False)
            check([c.label for c in _t_r01["clauses"]] == [c.label for c in _t_rp["clauses"]]
                  and len(_t_r01["clauses"]) == 21,
                  "S4-01 DOCX 与 PDF 底本切出的 21 个条款编号（label）完全一致")
            check(sorted((f.cid, f.status) for f in _t_r01["findings"])
                  == sorted((f.cid, f.status) for f in _t_rp["findings"]),
                  "S4-01 DOCX 与 PDF 底本的 50 条要点最终状态完全一致（通过 19 / 人工 27 / 不适用 4）")
            _t_locs = [_report.evidence_loc(e) for f in _t_r01["findings"] for e in f.evidence]
            check(any(loc.startswith("段落 ") and "页" not in loc for loc in _t_locs),
                  f"DOCX 证据定位说明为“段落 N”（不出现伪页码，如 {_t_locs[0] if _t_locs else '—'}）")

    # 12.6 两条通道分离：导出/批注入口按通道隔离，报告按形态输出
    check(_pipeline.detect_channel("a.pdf") == "pdf" and _pipeline.detect_channel("a.PNG") == "pdf"
          and _pipeline.detect_channel("a.docx") == "docx" and _pipeline.detect_channel("a.txt") == "",
          "detect_channel：pdf/图片 → pdf 通道，.docx → docx 通道，其余不支持")
    if "S4-02" in _t_runs:
        _t_r = _t_runs["S4-02"][1]
        _t_raised = False
        try:
            _pipeline.annotate_pdf_file(_t_r["path"], _t_r)
        except ValueError:
            _t_raised = True
        check(_t_raised, "DOCX 结果调用 annotate_pdf_file 被拒绝（批注版 PDF 仅限 PDF / 图片通道）")
        _t_ni = False
        try:
            _pipeline.annotate_docx_file(_t_r["path"], _t_r)
        except NotImplementedError:
            _t_ni = True
        check(_t_ni, "annotate_docx_file 明确报未实现（T2 接入占位）")
        check("Word 文档（DOCX）" in _t_r["md"] and "段落 270·第十五条" in _t_r["md"]
              and "页数：—" in _t_r["md"],
              "DOCX 意见书：形态为 Word 文档、锚点写作“段落 N·条款”、不显示页码")
        _t_rows = list(_csv.reader(_io.StringIO(_t_r["csv"].decode("utf-8-sig"))))
        _t_head = _t_rows[0]
        _t_row = next(r for r in _t_rows[1:] if r[0] == "BGEN-023")
        _t_para_val = _t_row[_t_head.index("段落")] if "段落" in _t_head else "缺列"
        check("段落" in _t_head and _t_para_val == "270",
              f"DOCX 台账 CSV 含「段落」列且同段证据去重（实际 {_t_para_val}）")
    if os.path.exists(os.path.join(SAMPLE, "sample_critical_illness_text.pdf")):
        _t_rpdf = _pipeline.run_audit_file(
            os.path.join(SAMPLE, "sample_critical_illness_text.pdf"),
            load_checkpoints([packs[f] for f in ("common.yaml", "critical_illness.yaml")], regs), use_llm=False)
        _t_ev = next((e for f in _t_rpdf["findings"] for e in f.evidence if e.get("page") and e.get("bbox")), None)
        check(_t_rpdf["channel"] == "pdf" and _t_ev is not None
              and _report.evidence_loc(_t_ev).startswith("第") and "电子文本 PDF" in _t_rpdf["md"],
              "PDF 通道经同一管线运行：证据仍为页码+坐标框，意见书仍写“电子文本 PDF”")

print()
if fails:
    print(f"自测失败 {len(fails)} 项：")
    for f in fails:
        print("  -", f)
    raise SystemExit(1)
print("全部自测通过。")
