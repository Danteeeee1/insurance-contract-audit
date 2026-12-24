# -*- coding: utf-8 -*-
"""回归自测：用三份内置样例验证"该抓的抓到、不该报的不报"。

python tools/selftest.py            # 含 OCR（约 40 秒）
python tools/selftest.py --no-ocr   # 跳过扫描件用例（约 10 秒）
python tools/ocr_selftest.py        # OCR 防卡死健康自检（真实引擎，约 30 秒）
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
                   statuses=("不合规", "疑似缺失", "需人工确认"),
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
    annotate_pdf(p10, fs10, out_path=out5, summary=summarize(fs10), meta={"packs": "通用+意外"},
                 statuses=("不合规", "疑似缺失", "需人工确认"))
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
check(cnt.get("BGEN") == 32, f"通用包 32 条（实际 {cnt.get('BGEN')}）")
check(cnt.get("BLOAN") == 22 and cnt.get("BGUA") == 20 and cnt.get("BCC") == 21,
      f"借款/担保/信用卡 22/20/21 条（实际 {cnt.get('BLOAN')}/{cnt.get('BGUA')}/{cnt.get('BCC')}）")
check(len(bank_cps) == 95, f"银行要点合计 95 条（实际 {len(bank_cps)}）")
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
    check(pm10["bank_general.yaml"]["version"] == "1.2.0" and pm10["bank_loan.yaml"]["version"] == "1.2.0"
          and pm10["bank_guarantee.yaml"]["version"] == "1.0.1",
          "银行三包版本记为 v1.2.0 / v1.2.0 / v1.0.1（changelog 已追加）")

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
        _t_an_ok = False
        try:
            _t_an = _pipeline.annotate_docx_file(_t_r["path"], _t_r)
            _t_an_ok = bool(_t_an.get("data") and _t_an.get("stat", {}).get("n_comment", 0) >= 1)
        except Exception:
            _t_an_ok = False
        check(_t_an_ok, "annotate_docx_file：DOCX 结果可生成批注版（返回字节+统计，原件不动）")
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

# ============================================================================
print("[用例 13] AI 参与选包 + AI 复核规则结论（侧栏可选项；失败/越界自动退回规则）")
from core.classify import (
    ClassifyResult as _CR,
    ai_route as _ai_route,
    pack_catalog as _pack_catalog,
)
from core.loader import Document as _Doc, Line as _Line


class _FakeAI:
    enabled = True

    def __init__(self, route=None, review=None, exc=None):
        self.route, self.review, self.exc = route, review, exc
        self.route_calls = self.review_calls = 0

    def route_packs(self, system, user):
        self.route_calls += 1
        if self.exc:
            raise self.exc
        return self.route

    def review_findings(self, system, user):
        self.review_calls += 1
        if self.exc:
            raise self.exc
        return self.review

    def recheck(self, *a, **k):
        return None

    def find_anchor(self, *a, **k):
        return None

    def judge(self, *a, **k):
        return None


# 13.1 要点包目录（供模型选包/适用性判断）
_cat = _pack_catalog()
check(len(_cat) == 12 and sum(len(v["checkpoints"]) for v in _cat.values()) == 217,
      f"要点包目录 12 包 217 条（实际 {len(_cat)} 包 / {sum(len(v['checkpoints']) for v in _cat.values())} 条）")

# 13.2 AI 选包：纠正规则多选（车险被同时带上 property_liability）+ 跳过要点白名单校验
_ai_doc = _Doc(filename="车险测试.pdf", page_count=2, kind="text", lines=[
    _Line(page=1, text="中国太平洋财产保险股份有限公司", bold=False),
    _Line(page=1, text="机动车辆保险条款（2020版）", bold=True),
    _Line(page=1, text="本保险条款分为主险、附加险。主险包括机动车损失保险、机动车第三者责任保险、机动车车上人员责任保险。", bold=False),
    _Line(page=1, text="本保险合同由保险条款、投保单、保险单组成。凡涉及本保险合同的约定，均应采用书面形式。", bold=False),
    _Line(page=2, text="第一条 保险责任：保险期间内，被保险人或其允许的驾驶人在使用被保险机动车过程中发生意外事故，保险人负责赔偿。", bold=False),
    _Line(page=2, text="第二条 责任免除：下列原因导致的人身伤亡、财产损失，保险人不负责赔偿。", bold=False),
])
_r0 = _CR(domain="保险", gate="合同", business_packs=["property_liability", "auto"],
          packs=["common.yaml", "property_liability.yaml", "auto.yaml"], primary="property_liability",
          confidence="高", needs_confirm=False,
          evidence={"zone": "机动车辆保险条款（2020版）", "notes": ["名称区多标签"], "rules": ["G-02", "D-01", "T-01"]})

_clear_llm()
_llm_ok = _FakeAI(route={
    "gate": "合同", "domain": "保险", "packs": ["auto"],
    "skip_checkpoints": [{"id": "GEN-006", "reason": "测试跳过"}, {"id": "PROP-006", "reason": "不属于已选包"},
                         {"id": "NOT-REAL", "reason": "不存在"}],
    "reason": "条款为机动车辆保险，只适用车险包", "evidence": "机动车辆保险条款（2020版）"})
_r1 = _ai_route(_ai_doc, _r0, _llm_ok)
_ai1 = (_r1.evidence or {}).get("ai") or {}
check(_r1.business_packs == ["auto"] and _r1.packs == ["common.yaml", "auto.yaml"]
      and _r1.confidence == "中" and _r1.needs_confirm and _r1.source == "rule+ai"
      and _ai1.get("changed") and "A-02" in (_r1.evidence or {}).get("rules", []),
      f"AI 选包纠正多选：property_liability+auto → auto（中置信、须确认），实际 {_r1.business_packs}/{_r1.confidence}")
check([x["id"] for x in _r1.skip_checkpoints] == ["GEN-006"] and _r1.skip_checkpoints[0]["pack"] == "common.yaml",
      f"AI 跳过要点白名单：仅保留最终选中包（含通用包）内的要点，实际 {[x['id'] for x in _r1.skip_checkpoints]}")

# 13.3 AI 与规则一致 → 保留原置信度与确认状态
_clear_llm()
_llm_same = _FakeAI(route={"gate": "合同", "domain": "保险", "packs": ["property_liability", "auto"],
                           "skip_checkpoints": [], "reason": "一致", "evidence": "机动车辆保险条款"})
_r_same = _ai_route(_ai_doc, _r0, _llm_same)
check(set(_r_same.business_packs) == {"property_liability", "auto"} and _r_same.confidence == "高"
      and not _r_same.needs_confirm and _r_same.source == "rule+ai"
      and not ((_r_same.evidence or {}).get("ai") or {}).get("changed"),
      f"AI 选包与规则一致 → 保留高置信且免确认（实际 {_r_same.confidence}/{_r_same.needs_confirm}/{_r_same.source}）")

# 13.4 引文回验失败 / 模型异常 / 关闭 → 不采信，规则结果不变
_clear_llm()
_fake_ev = _FakeAI(route={"gate": "合同", "domain": "保险", "packs": ["auto"], "skip_checkpoints": [],
                          "reason": "x", "evidence": "这句话并不在合同原文里"})
_r_fake = _ai_route(_ai_doc, _r0, _fake_ev)
check(_r_fake.business_packs == _r0.business_packs and _r_fake.confidence == "高" and _r_fake.source == "rule"
      and ((_r_fake.evidence or {}).get("ai") or {}).get("ok") is False,
      "AI 选包引文回验失败 → 不采信，规则结果不变")
_clear_llm()
_r_exc = _ai_route(_ai_doc, _r0, _FakeAI(exc=TimeoutError("timeout")))
check(_r_exc.business_packs == _r0.business_packs and _r_exc.source == "rule"
      and ((_r_exc.evidence or {}).get("ai") or {}).get("ok") is False,
      "AI 选包超时/异常 → 退回规则结果")
check(_ai_route(_ai_doc, _r0, None) is _r0, "AI 选包关闭 → 直接返回规则结果，不调用模型")

# 13.4b AI 可纠正规则门控误判（非合同 → 合同）：用假分类结果隔离分类器，验证 ai_route 融合逻辑
_r_non = _CR(domain="未知", gate="非合同", packs=[], business_packs=[], primary="", confidence="低",
             needs_confirm=True,
             evidence={"zone": "机动车辆保险条款（2020版）", "notes": [], "rules": ["G-03"]})
_clear_llm()
_r_fix = _ai_route(_ai_doc, _r_non, _FakeAI(route={
    "gate": "合同", "domain": "保险", "packs": ["auto"], "skip_checkpoints": [],
    "reason": "条款为机动车辆保险条款，属合同", "evidence": "机动车辆保险条款（2020版）"}))
check(_r_fix.gate == "合同" and _r_fix.domain == "保险" and _r_fix.business_packs == ["auto"]
      and _r_fix.packs == ["common.yaml", "auto.yaml"] and _r_fix.confidence == "中"
      and _r_fix.needs_confirm and ((_r_fix.evidence or {}).get("ai") or {}).get("changed") is True,
      f"AI 纠正门控误判：非合同→合同并选 auto（实际 {_r_fix.gate}/{_r_fix.domain}/{_r_fix.packs}/{_r_fix.confidence}）")

# 13.5 借记卡章程：规则已识别为银行通用类合同（仅 bank_general）；AI 一致时保留高置信，跨域 skip 被过滤
_debit_txt = ("中国银行股份有限公司长城借记卡章程（2021年版）尊敬的客户：为了维护您的合法权益，请仔细阅读本章程所有条款。"
              "本章程所称借记卡是指中国银行发行的具有存取现金、转账结算、消费等功能的人民币及外币借记卡。"
              "持卡人申请开立借记卡账户应当遵守本章程约定，妥善保管密码。"
              "发卡银行按照本章程为持卡人提供服务，持卡人使用借记卡即视为接受本章程。")
_debit_doc = _Doc(filename="章程.pdf", page_count=1, kind="text",
                  lines=[_Line(page=1, text=x, bold=False) for x in (_debit_txt * 4).split("。") if x.strip()])
_r_bank0 = _cls_doc(_debit_doc)
_clear_llm()
_r_bank = _ai_route(_debit_doc, _r_bank0, _FakeAI(route={
    "gate": "合同", "domain": "银行", "packs": [],
    "skip_checkpoints": [{"id": "BGEN-014", "reason": "借记卡章程非贷款合同"}, {"id": "GEN-006", "reason": "跨域不可用"}],
    "reason": "银行借记卡章程属于银行通用类合同文本", "evidence": "长城借记卡章程"}))
check(_r_bank0.gate == "合同" and _r_bank0.domain == "银行" and _r_bank0.packs == ["bank_general.yaml"]
      and _r_bank0.business_packs == [] and _r_bank0.confidence == "高"
      and _r_bank.gate == "合同" and _r_bank.domain == "银行" and _r_bank.business_packs == []
      and _r_bank.packs == ["bank_general.yaml"] and _r_bank.confidence == "高"
      and not _r_bank.needs_confirm and _r_bank.source == "rule+ai"
      and not ((_r_bank.evidence or {}).get("ai") or {}).get("changed")
      and [x["id"] for x in _r_bank.skip_checkpoints] == ["BGEN-014"],
      f"借记卡章程规则化：合同/银行/仅通用包（高置信）；AI 一致保留置信度、白名单过滤 GEN-006"
      f"（实际 gate={_r_bank.gate}/{_r_bank.packs}/{_r_bank.confidence}/skip={[x['id'] for x in _r_bank.skip_checkpoints]}）")

# 13.6 规则中文数字归一化（“九十日”→90 日并通过，引文回指中文原文）
_rv_doc = _Doc(filename="等待期测试.pdf", page_count=1, kind="text", lines=[
    _Line(page=1, text="第一条 等待期与保险责任", bold=True),
    _Line(page=1, text="自本合同生效之日起九十日内为等待期。", bold=False),
    _Line(page=1, text="第二条 其他约定", bold=True),
    _Line(page=1, text="本合同其他事项按法律规定处理。", bold=False),
])
_rv_cl = parse_clauses(_rv_doc)
_ci001 = [c for c in load_checkpoints([packs["critical_illness.yaml"]], regs) if c["id"] == "CI-001"]
_f0_ci = get(run_audit(_rv_doc, _rv_cl, _ci001, None, use_llm=False), "CI-001")
check(_f0_ci.status == "通过" and "90日" in _f0_ci.detail and "九十日" in _f0_ci.detail,
      f"规则中文数字归一化：“九十日”→ 90 日并通过，引文回指中文原文（实际 {_f0_ci.status}/{_f0_ci.detail[:50]}）")

# AI 复核规则结论：用“规则未命中但原文有数值”的合成要点隔离规则，验证复核/回验/改判链路
_rev_doc = _Doc(filename="核定时限测试.pdf", page_count=1, kind="text", lines=[
    _Line(page=1, text="第一条 保险金核定", bold=True),
    _Line(page=1, text="保险人收到申请后，应当在三十日内作出核定。", bold=False),
    _Line(page=1, text="第二条 其他约定", bold=True),
    _Line(page=1, text="本合同其他事项按法律规定处理。", bold=False),
])
_rev_cl = parse_clauses(_rev_doc)
_cp_num = {
    "id": "CI-009", "title": "核定时限是否超过 30 日（测试）", "level": "高", "category": "期限条款",
    "method": "numeric",
    "params": {"pattern": "核定时限(?:为|不超过)(\\d{1,3})日", "op": "le", "limit": 30, "unit": "日"},
    "requirement": "核定时限不超过30日。", "suggestion": "不超过30日。", "basis": [], "applies_to": ["通用"],
    "_basis": [], "_domain": "保险", "_pack": "测试", "_pack_id": "test", "_pack_type": "业务",
    "_file": "test.yaml", "_pack_status": "正式",
}
_f0rv = get(run_audit(_rev_doc, _rev_cl, [_cp_num], None, use_llm=False), "CI-009")
check(_f0rv.status == "疑似缺失", f"合成要点规则未命中（措辞为“核定时限为…”，原文写“三十日内作出核定”）→ 疑似缺失（实际 {_f0rv.status}）")

_rev_ok = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "误报", "suggested_status": "通过", "value": 30,
                                     "quote": "应当在三十日内作出核定",
                                     "reason": "原文约定三十日内作出核定，符合不超过 30 日的要求"}]})
_f1_ci = get(run_audit(_rev_doc, _rev_cl, [_cp_num], _rev_ok, use_llm=True, ai_review=True), "CI-009")
check(_f1_ci.status == "通过" and _f1_ci.ai_reviewed and _f1_ci.ai_overturned and _f1_ci.llm_assisted
      and "AI 复核改判" in _f1_ci.detail and "原规则结论" in _f1_ci.detail
      and _f1_ci.evidence and _f1_ci.evidence[0].get("page") == 1,
      f"AI 复核改判：中文数字“三十日”+数值 30 回验 → 通过，保留原规则结论（实际 {_f1_ci.status}）")
check(_rev_ok.review_calls == 1, f"AI 复核按批调用（5 条/批），本例 1 次（实际 {_rev_ok.review_calls}）")

_rev_off = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "误报", "suggested_status": "通过", "value": 30,
                                      "quote": "应当在三十日内作出核定", "reason": "x"}]})
_f_off = get(run_audit(_rev_doc, _rev_cl, [_cp_num], _rev_off, use_llm=True, ai_review=False), "CI-009")
check(_f_off.status == "疑似缺失" and _rev_off.review_calls == 0, "AI 复核关闭 → 不调用复核，规则结论不变")

# 13.7 复核结果校验：数值编造 / 引文编造 / 维持
_rev_badval = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "误报", "suggested_status": "通过", "value": 200,
                                         "quote": "应当在三十日内作出核定", "reason": "编造数值"}]})
_f2_ci = get(run_audit(_rev_doc, _rev_cl, [_cp_num], _rev_badval, use_llm=True, ai_review=True), "CI-009")
check(_f2_ci.status == "需人工确认" and _f2_ci.ai_overturned and "未采信" in _f2_ci.detail,
      f"AI 复核数值回验失败（200 不在原文）→ 不采信为通过，降为需人工确认（实际 {_f2_ci.status}）")

_rev_badq = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "误报", "suggested_status": "通过", "value": 30,
                                       "quote": "条款约定核定时限为三十日", "reason": "引文不存在"}]})
_f3_ci = get(run_audit(_rev_doc, _rev_cl, [_cp_num], _rev_badq, use_llm=True, ai_review=True), "CI-009")
check(_f3_ci.status == "疑似缺失" and not _f3_ci.ai_overturned and not _f3_ci.ai_reviewed,
      "AI 复核引文无法在原文定位 → 不采信，维持规则结论")

_rev_keep = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "维持", "suggested_status": "", "value": None,
                                       "quote": "", "reason": "规则成立"}]})
_f4_ci = get(run_audit(_rev_doc, _rev_cl, [_cp_num], _rev_keep, use_llm=True, ai_review=True), "CI-009")
check(_f4_ci.status == "疑似缺失" and _f4_ci.ai_reviewed and not _f4_ci.ai_overturned,
      "AI 复核判“维持” → 规则结论不变，仅记录已复核")

# 13.8 AI 选包跳过清单 → 直接记为不适用（离线不启用模型时也不生效）
_f5_ci = get(run_audit(_rev_doc, _rev_cl, [_cp_num], None, use_llm=False,
                       skip_map={"CI-009": "测试：产品形态不适用"}), "CI-009")
check(_f5_ci.status == "不适用" and "AI 判定该要点不适用于本合同" in _f5_ci.detail,
      f"AI 跳过要点进入审查 → 直接判不适用并保留原因（实际 {_f5_ci.status}）")
_f6_ci = get(run_audit(_rev_doc, _rev_cl, [_cp_num], None, use_llm=False), "CI-009")
check(_f6_ci.status == "疑似缺失", "未传 skip_map → 不跳过，规则判定照常")

# ============================================================================
print("[用例 14] 精度提升 P0/P1：中文数字、字体排版、选包、适用性、双向复核与人工项预审")
from core.engine import (
    _checkpoint_applicability as _cp_applicable,
    _numeric_shadow as _num_shadow,
)

# 14.1 中文数字影子文本与原文下标映射
_sh, _mp = _num_shadow("自生效之日起九十日内为等待期，二十四小时内通知，二〇二〇年不转换")
check("九十日" in "自生效之日起九十日内为等待期" and _sh.startswith("自生效之日起90日内")
      and "24小时内" in _sh and "二〇二〇年" in _sh and len(_sh) == len(_mp),
      f"中文数字归一化影子文本：九十日→90日、二十四小时→24 小时，年份不转换（{_sh[:34]}…）")
_i90 = _sh.index("90")
check("九十" == "自生效之日起九十日内为等待期"[_mp[_i90]:_mp[_i90 + 1] + 1],
      "影子文本下标可映射回中文原文（90 → 九十）")

# 14.2 选包：车险不再误判财产险（复合名称包含泛化词的子串命中被抑制）
_auto_txt = ("中国太平洋财产保险股份有限公司机动车辆保险条款（2020版）总则 第一条 本保险条款分为主险、附加险。"
             "主险包括机动车损失保险、机动车第三者责任保险、机动车车上人员责任保险共三个独立的险种。"
             + "本合同由保险条款、投保单、保险单组成；凡涉及本保险合同的约定，均应采用书面形式。" * 6)
_auto_res = _cls_text(_auto_txt, _auto_txt[:400])
check(_auto_res.gate == "合同" and _auto_res.domain == "保险" and _auto_res.primary == "auto"
      and _auto_res.packs == ["common.yaml", "auto.yaml"] and _auto_res.confidence == "高",
      f"车险选包：机动车辆保险 → auto，仅 common+auto（实际 {_auto_res.primary}/{_auto_res.packs}）")

# 14.3 选包：开户/综合服务协议只带银行通用包；财产基本险可识别为 property_liability
_open_txt = ("中国银行股份有限公司个人开户及综合服务协议书（2025年版）甲方：申请人，乙方：中国银行股份有限公司。"
             "第一条 甲方申请各类服务时，应按照相关规定向乙方出具本人有效身份证件。"
             + "本协议自双方签署之日起生效；本协议未尽事宜按法律法规处理。" * 12)
_open_res = _cls_text(_open_txt, _open_txt[:400])
check(_open_res.gate == "合同" and _open_res.domain == "银行" and _open_res.business_packs == []
      and _open_res.packs == ["bank_general.yaml"],
      f"开户/综合服务协议：仅带 bank_general，不套信用卡包（实际 {_open_res.packs}）")
_prop_txt = ("财产基本险条款 总则 第一条 本保险合同由保险条款、投保单、保险单、保险凭证以及批单组成。"
             + "本保险合同载明地址内的下列财产可作为保险标的；凡涉及本保险合同的约定，均应采用书面形式。" * 6)
_prop_res = _cls_text(_prop_txt, _prop_txt[:200])
check(_prop_res.primary == "property_liability" and _prop_res.confidence == "高"
      and _prop_res.packs == ["common.yaml", "property_liability.yaml"],
      f"财产基本险：名称区命中 → property_liability 高置信（实际 {_prop_res.primary}/{_prop_res.confidence}/{_prop_res.packs}）")

# 14.4 适用性：按 applies_to 与产品类型标签过滤（分红年金不查万能/投连要点）
class _CtxStub:
    doc_domain = "保险"
    doc_tags = {"分红险", "年金险"}
_ok_w, _why_w = _cp_applicable({"applies_to": ["万能险"], "_domain": "保险"}, _CtxStub())
_ok_c, _ = _cp_applicable({"applies_to": ["通用"], "_domain": "保险"}, _CtxStub())
_ok_a, _ = _cp_applicable({"applies_to": ["年金险"], "_domain": "保险"}, _CtxStub())
check((not _ok_w) and "万能险" in _why_w and _ok_c and _ok_a,
      "适用性过滤：分红险+年金险 → 万能险要点不适用；通用/年金险要点适用")

# 14.5 字体排版显著性：独立字体但非加粗 → 需人工确认；与正文无区别 → 不合规；跨包同框去重
def _hl_cp(cid="T-HL-1", pack="测试A", level="高"):
    return {"id": cid, "title": "免责条款显著提示（测试）", "level": level, "category": "条款效力",
            "method": "highlight", "params": {"keywords": ["责任免除"], "window": 60, "min_bold_ratio": 0.5},
            "requirement": "x", "suggestion": "x", "basis": [], "applies_to": ["通用"],
            "_basis": [], "_domain": "保险", "_pack": pack, "_pack_id": "test", "_pack_type": "业务",
            "_file": "test.yaml", "_pack_status": "正式"}

def _hl_doc(exempt_font: str, exempt_size: float = 10.5):
    return _Doc(filename="字体测试.pdf", page_count=1, lines=[
        _Line(page=1, text="第一条 保险责任", bold=True, font="SimSun", size=10.5),
        _Line(page=1, text="保险人依照本保险合同约定承担保险责任。", bold=False, font="SimSun", size=10.5),
        _Line(page=1, text="被保险人发生保险事故的，保险人按约定给付保险金。", bold=False, font="SimSun", size=10.5),
        _Line(page=1, text="第二条 其他约定", bold=True, font="SimSun", size=10.5),
        _Line(page=1, text="本合同其他事项按法律规定处理。", bold=False, font="SimSun", size=10.5),
        _Line(page=1, text="责任免除", bold=False, font=exempt_font, size=exempt_size,
              bbox=(50, 200, 300, 214)),
        _Line(page=1, text="因下列情形导致保险事故的，保险人不承担保险责任。", bold=False,
              font=exempt_font, size=exempt_size, bbox=(50, 216, 500, 230)),
        _Line(page=1, text="投保人故意造成被保险人身故的，保险人不承担给付责任。", bold=False,
              font=exempt_font, size=exempt_size, bbox=(50, 232, 500, 246)),
    ])
_hl_doc_a = _hl_doc("HYa3gj")
_f_hl_a = get(run_audit(_hl_doc_a, parse_clauses(_hl_doc_a), [_hl_cp()], None, use_llm=False), "T-HL-1")
check(_f_hl_a.status == "需人工确认" and "排版与正文有明显区别" in _f_hl_a.detail and "HYa3gj" in _f_hl_a.detail,
      f"字体排版显著性：独立字体+非加粗 → 需人工确认（实际 {_f_hl_a.status}）")
_hl_doc_b = _hl_doc("SimSun")
_f_hl_b = get(run_audit(_hl_doc_b, parse_clauses(_hl_doc_b), [_hl_cp()], None, use_llm=False), "T-HL-1")
check(_f_hl_b.status == "不合规", f"字体排版显著性：加粗/底纹/字体/字号均与正文无区别 → 不合规（实际 {_f_hl_b.status}）")
_fs_dd = run_audit(_hl_doc_b, parse_clauses(_hl_doc_b),
                   [_hl_cp("GEN-001", "通用条款合规", "红线"), _hl_cp("PROP-005", "财产险/责任险", "高")],
                   None, use_llm=False)
_dd_keep = get(_fs_dd, "GEN-001"); _dd_dup = get(_fs_dd, "PROP-005")
check(_dd_keep.status == "不合规" and _dd_dup.status == "不适用" and _dd_dup.merged_into == "GEN-001"
      and "已合并去重" in (_dd_keep.detail or ""),
      f"跨包同框去重：GEN-001(红线) 保留、PROP-005 合并为不适用（实际 {_dd_keep.status}/{_dd_dup.status}→{_dd_dup.merged_into}）")

# 14.6 AI 双向复核（通过项反查）：数值漏判才升级；红线转人工；未超限不升级
_rp_doc = _Doc(filename="反查测试.pdf", page_count=1, kind="text", lines=[
    _Line(page=1, text="第一条 保险金核定", bold=True),
    _Line(page=1, text="核定时限为五日。情形复杂，应当在六十日内作出核定。", bold=False),
    _Line(page=1, text="第二条 其他约定", bold=True),
    _Line(page=1, text="本合同其他事项按法律规定处理。", bold=False),
])
_rp_cl = parse_clauses(_rp_doc)
_rp_f0 = get(run_audit(_rp_doc, _rp_cl, [_cp_num], None, use_llm=False), "CI-009")
check(_rp_f0.status == "通过", f"反查基线：规则按“核定时限为五日”判通过（实际 {_rp_f0.status}）")
_rp_ai = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "问题", "suggested_status": "不合规", "value": 60,
                                    "quote": "应当在六十日内作出核定", "reason": "复杂案件核定时限六十日超限"}]})
_rp_f1 = get(run_audit(_rp_doc, _rp_cl, [_cp_num], _rp_ai, use_llm=True, ai_recheck_pass=True), "CI-009")
check(_rp_f1.status == "不合规" and _rp_f1.ai_upgraded and _rp_f1.ai_reviewed and _rp_f1.llm_assisted
      and "AI 反查改判" in _rp_f1.detail and _rp_f1.evidence and _rp_ai.review_calls == 1,
      f"AI 反查通过项：原文另约定 60 日（>30）→ 升级为不合规并保留引文（实际 {_rp_f1.status}）")
_cp_red = dict(_cp_num); _cp_red["level"] = "红线"
_rp_ai2 = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "问题", "suggested_status": "不合规", "value": 60,
                                     "quote": "应当在六十日内作出核定", "reason": "红线风险"}]})
_rp_f2 = get(run_audit(_rp_doc, _rp_cl, [_cp_red], _rp_ai2, use_llm=True, ai_recheck_pass=True), "CI-009")
check(_rp_f2.status == "需人工确认" and _rp_f2.ai_upgraded and "红线" in _rp_f2.detail,
      f"AI 反查红线项：不自动判不合规，转需人工确认（实际 {_rp_f2.status}）")
_rp_ai3 = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "问题", "suggested_status": "不合规", "value": 5,
                                     "quote": "核定时限为五日", "reason": "重复引用已通过的值"}]})
_rp_f3 = get(run_audit(_rp_doc, _rp_cl, [_cp_num], _rp_ai3, use_llm=True, ai_recheck_pass=True), "CI-009")
check(_rp_f3.status == "通过" and not _rp_f3.ai_upgraded, "AI 反查：给出的数值仍满足要求（5≤30）→ 不升级")
_rp_ai4 = _FakeAI(review={"items": [{"cid": "CI-009", "verdict": "问题", "suggested_status": "不合规", "value": 60,
                                     "quote": "本条款并不存在的话", "reason": "引文编造"}]})
_rp_f4 = get(run_audit(_rp_doc, _rp_cl, [_cp_num], _rp_ai4, use_llm=True, ai_recheck_pass=True), "CI-009")
check(_rp_f4.status == "通过" and not _rp_f4.ai_upgraded, "AI 反查：引文无法定位 → 不采信，维持通过")

# 14.7 AI 预审需人工确认项：只写建议不改结论；引文可回验才采信
_gen006 = [c for c in load_checkpoints([packs["common.yaml"]], regs) if c["id"] == "GEN-006"]
_adv_doc = _Doc(filename="预审测试.pdf", page_count=1, kind="text", lines=[
    _Line(page=1, text="第一条 其他约定", bold=True),
    _Line(page=1, text="本保险合同其他事项按法律规定处理。", bold=False),
])
_adv_cl = parse_clauses(_adv_doc)
_adv_f0 = get(run_audit(_adv_doc, _adv_cl, _gen006, None, use_llm=False), "GEN-006")
check(_adv_f0.status == "需人工确认", f"GEN-006 未检出声明条款 → 需人工确认（不再判疑似缺失）（实际 {_adv_f0.status}）")
_adv_ai = _FakeAI(review={"items": [{"cid": "GEN-006", "suggested_status": "通过", "confidence": 0.78,
                                      "quote": "本保险合同其他事项按法律规定处理", "reason": "已在投保单声明"}]})
_adv_f1 = get(run_audit(_adv_doc, _adv_cl, _gen006, _adv_ai, use_llm=True, ai_advice=True), "GEN-006")
check(_adv_f1.status == "需人工确认" and _adv_f1.ai_advised and not _adv_f1.advice_applied
      and _adv_f1.ai_advice.get("suggested_status") == "通过" and _adv_f1.ai_advice.get("confidence") == 0.78
      and _adv_f1.ai_advice.get("evidence"), "AI 预审：生成建议与引文锚点，但结论保持需人工确认（待采纳）")
_adv_ai2 = _FakeAI(review={"items": [{"cid": "GEN-006", "suggested_status": "通过", "confidence": 0.9,
                                       "quote": "引文并不在原文里面", "reason": "编造"}]})
_adv_f2 = get(run_audit(_adv_doc, _adv_cl, _gen006, _adv_ai2, use_llm=True, ai_advice=True), "GEN-006")
check(not _adv_f2.ai_advised and _adv_f2.status == "需人工确认", "AI 预审：引文无法回验 → 不保存建议，维持需人工确认")

# ============================================================================
print("[用例 15] LLM 客户端连接测试（不联网，mock requests）")
from core.llm import LLMClient as _LLMClient
from unittest.mock import patch as _patch

import requests as _requests


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


_seen = {}


def _fake_post(url, headers=None, json=None, timeout=None):
    _seen.update({"url": url, "json": json, "headers": headers, "timeout": timeout})
    return _Resp(200, {"model": "deepseek-chat", "choices": [{"message": {"content": "OK"}}]})


with _patch("core.llm.requests.post", side_effect=_fake_post):
    _tc_ok = _LLMClient(api_key="sk-test", base_url="https://api.example.com/", model="m1").test_connection()
check(_tc_ok.get("ok") and _seen["url"] == "https://api.example.com/chat/completions"
      and _seen["json"]["model"] == "m1" and _seen["json"]["max_tokens"] <= 10
      and _seen["headers"]["Authorization"] == "Bearer sk-test" and "连接成功" in _tc_ok.get("message", ""),
      f"API 连接测试：成功路径（地址/模型/最小 max_tokens/耗时 {_tc_ok.get('latency_ms')} ms）")
with _patch("core.llm.requests.post", return_value=_Resp(401, {"error": {"message": "Authentication Fails"}})):
    _tc_401 = _LLMClient(api_key="sk-bad", base_url="https://api.example.com").test_connection()
check(not _tc_401.get("ok") and "401" in _tc_401.get("message", "") and "API Key" in _tc_401.get("message", ""),
      f"API 连接测试：HTTP 401 → 提示 API Key 无效（{_tc_401.get('message', '')[:46]}）")
with _patch("core.llm.requests.post", side_effect=_requests.exceptions.Timeout("t")):
    _tc_to = _LLMClient(api_key="sk-test", base_url="https://api.example.com").test_connection(timeout=3)
check(not _tc_to.get("ok") and "超时" in _tc_to.get("message", ""), "API 连接测试：超时 → 返回可读错误信息")
_tc_nokey = _LLMClient(api_key="", base_url="https://api.example.com").test_connection()
check(not _tc_nokey.get("ok") and "API Key" in _tc_nokey.get("message", ""), "API 连接测试：未填 API Key → 直接提示，不发请求")

# ============================================================================
print("[用例 16] OCR 防卡死：渲染上限 / 图片原像素 / 超时短路 / 超时回退 / 管线复用")
import shutil as _shutil16
import tempfile as _tempfile16
import time as _time16

import numpy as _np16

from core import loader as _ld16
from core import ocr as _ocr16
from core import pipeline as _pl16

# 16.1 渲染计划：A4@200 保持；A4@360、巨页、手机原图触发上限
_p200 = _ld16._ocr_render_plan(595.28, 841.89, 200)
_p360 = _ld16._ocr_render_plan(595.28, 841.89, 360)
_pbig = _ld16._ocr_render_plan(6000, 8000, 200)
_pphone = _ld16._ocr_render_plan(3000, 4000, 72)
check(not _p200["capped"] and abs(_p200["eff_dpi"] - 200) < 1 and 1600 <= max(_p200["w"], _p200["h"]) <= 2400,
      f"OCR 渲染计划：A4@200DPI 不降采样（{_p200['w']}x{_p200['h']}）")
check(_p360["capped"] and max(_p360["w"], _p360["h"]) <= _ld16.OCR_MAX_SIDE,
      f"OCR 渲染计划：A4@360DPI 自动压到单边 {_ld16.OCR_MAX_SIDE}px 内（{_p360['w']}x{_p360['h']}，等效 {_p360['eff_dpi']} DPI）")
check(_pbig["capped"] and max(_pbig["w"], _pbig["h"]) <= _ld16.OCR_MAX_SIDE
      and _pbig["w"] * _pbig["h"] <= _ld16.OCR_MAX_PIXELS + 1,
      f"OCR 渲染计划：6000x8000pt 巨页受限在 {_pbig['w']}x{_pbig['h']}（{_pbig['w'] * _pbig['h'] / 1e6:.1f} MP）")
check(_pphone["capped"] and max(_pphone["w"], _pphone["h"]) <= _ld16.OCR_MAX_SIDE
      and _pphone["w"] * _pphone["h"] <= _ld16.OCR_MAX_PIXELS + 1,
      f"OCR 渲染计划：3000x4000 手机原图按 72DPI 也受上限约束（{_pphone['w']}x{_pphone['h']}）")

# 16.2 图片通道：按原始像素 1:1 OCR（不再被 200/220 DPI 放大），坐标仍落在原页面上
_tmp16 = _tempfile16.mkdtemp(prefix="ia_selftest_ocr_")
try:
    from PIL import Image as _Image16
    _png16 = os.path.join(_tmp16, "t.png")
    _Image16.new("L", (400, 600), 255).save(_png16)
    _orig_ocr16 = _ld16.ocr_image
    _ld16.ocr_image = lambda arr, timeout=None: [("测试条款文本", [10.0, 20.0, 100.0, 40.0])]
    try:
        _ev16 = []
        _doc16 = _ld16.load_document(_png16, dpi=220, progress=lambda d, n, m: _ev16.append((d, n, m)))
    finally:
        _ld16.ocr_image = _orig_ocr16
    _l16 = _doc16.lines[0] if _doc16.lines else None
    check(_l16 is not None and _l16.text == "测试条款文本"
          and abs(_l16.bbox[0] - 10.0) < 0.01 and abs(_l16.bbox[2] - 100.0) < 0.01,
          f"图片通道按原始像素 OCR：400x600 图片的 bbox 不被 220 DPI 缩放（{tuple(round(v, 1) for v in _l16.bbox) if _l16 else None}）")
    check(_doc16.page_sizes == [(400.0, 600.0)] and _ev16 and _ev16[0][:2] == (0, 1) and _ev16[-1][:2] == (1, 1),
          "图片通道：页面尺寸=原像素尺寸，OCR 进度回调 0/1 → 1/1")

    # 16.3 单页超时保护 + 超时后短路
    class _SlowEng16:
        def __init__(self):
            self.calls = 0
            self.release = _ocr16.threading.Event()

        def __call__(self, arr):
            self.calls += 1
            self.release.wait(5.0)
            return (None, None)

    _saved16 = (_ocr16._engine, _ocr16._error, dict(_ocr16._tune_info))
    try:
        _slow16 = _SlowEng16()
        _ocr16._engine, _ocr16._error = _slow16, None
        _ocr16.reset_ocr_state()
        _t0 = _time16.time()
        _raised16 = False
        try:
            _ocr16.ocr_image(_np16.zeros((8, 8), dtype=_np16.uint8), timeout=0.15)
        except _ocr16.OCRTimeout:
            _raised16 = True
        _dt16 = _time16.time() - _t0
        check(_raised16 and _dt16 < 1.0 and _ocr16.engine_status()["stalled"],
              f"OCR 单页超时保护：0.15s 超时即抛 OCRTimeout 并标记 stalled（实际耗时 {_dt16:.2f}s）")
        _t1 = _time16.time()
        _raised16b = False
        try:
            _ocr16.ocr_image(_np16.zeros((8, 8), dtype=_np16.uint8))
        except _ocr16.OCRTimeout:
            _raised16b = True
        check(_raised16b and (_time16.time() - _t1) < 0.2 and _slow16.calls == 1,
              f"OCR 超时后短路：后续调用立即跳过、不再进入引擎（引擎调用 {_slow16.calls} 次）")
        _slow16.release.set()
        _time16.sleep(0.05)
    finally:
        _ocr16._engine, _ocr16._error, _ocr16._tune_info = _saved16
        _ocr16.reset_ocr_state()

    class _OkEng16:
        def __call__(self, arr):
            return ([([[0, 0], [80, 0], [80, 16], [0, 16]], "测试行", 0.99)], None)

    try:
        _ocr16._engine, _ocr16._error = _OkEng16(), None
        _ocr16.reset_ocr_state()
        _res16 = _ocr16.ocr_image(_np16.zeros((8, 8), dtype=_np16.uint8), timeout=1.0)
        _st16 = _ocr16.engine_status()
    finally:
        _ocr16._engine, _ocr16._error, _ocr16._tune_info = _saved16
        _ocr16.reset_ocr_state()
    check(_res16 == [("测试行", [0.0, 0.0, 80.0, 16.0])] and _st16["stalled"] is False,
          "OCR 正常路径：结果解析不变（文本 + 合并后 bbox），stalled=False")

    # 16.4 扫描件单页超时 → 跳过其余页 OCR、退回文本层并写入说明
    _pdf16 = os.path.join(_tmp16, "scan2.pdf")
    _pd16 = _ld16.fitz.open()
    _pd16.new_page(width=595, height=842)
    _pd16.new_page(width=595, height=842)
    _pd16.save(_pdf16)
    _pd16.close()
    _calls16 = {"n": 0}
    _orig_ocr16 = _ld16.ocr_image

    def _boom16(arr, timeout=None):
        _calls16["n"] += 1
        raise _ocr16.OCRTimeout("模拟单页超时")

    _ld16.ocr_image = _boom16
    try:
        _d16b = _ld16.load_document(_pdf16, dpi=150)
    finally:
        _ld16.ocr_image = _orig_ocr16
    check(_d16b.ocr_timeout and _calls16["n"] == 1
          and any("OCR 超时" in x for x in _d16b.notes) and any("跳过其余页面" in x for x in _d16b.notes),
          f"扫描件 OCR 超时回退：第 1 页超时后不再 OCR 第 2 页（OCR 调用 {_calls16['n']} 次），notes 写入超时说明")

    # 16.5 管线复用已解析文档（避免扫描件被识别 + 审查两次 OCR），并透传进度回调
    _cp16 = load_checkpoints([packs["common.yaml"]], regs)[:1]
    _fake_doc16 = _Doc(filename="t.pdf", page_count=1, kind="text",
                       lines=[_Line(page=1, text="第一条 测试", bold=True)])
    _saved_ld16 = _pl16.load_document

    def _fail_ld16(*a, **k):
        raise AssertionError("doc 已传入时不应再次 load_document")

    _pl16.load_document = _fail_ld16
    try:
        _r16 = _pl16.run_audit_file("t.pdf", _cp16, doc=_fake_doc16, use_llm=False)
    finally:
        _pl16.load_document = _saved_ld16
    check(len(_r16["findings"]) == 1 and _r16["doc"] is _fake_doc16,
          "run_audit_file(doc=...)：复用已解析文档，跳过重复加载/OCR")

    _seen16 = {}

    def _capture_ld16(*a, **k):
        _seen16.update(k)
        return _fake_doc16

    _pl16.load_document = _capture_ld16
    try:
        _pl16.run_audit_file("t.pdf", _cp16, use_llm=False, progress=lambda d, n, m: None)
    finally:
        _pl16.load_document = _saved_ld16
    check("progress" in _seen16 and callable(_seen16["progress"]),
          "run_audit_file(progress=...)：OCR 进度回调透传给 load_document")
finally:
    _shutil16.rmtree(_tmp16, ignore_errors=True)

# ============================================================================
print("[用例 17] T4' OpenAI 兼容路由：归一化/缓存/重试/fallback/降级/引文回验/无Key/LLM_MOCK")
import json as _json17
import shutil as _shutil17
import tempfile as _temp17
import urllib.request as _urllib17

from tools.mock_openai_server import start_mock_server as _start_mock17
from core.llm import LLMClient as _LLM17
from core.llm_router import normalize_endpoint as _normep17

_env17 = {}
for _k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_MOCK", "LLM_MOCK_URL",
           "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"):
    if _k in os.environ:
        _env17[_k] = os.environ.pop(_k)
_h17a = _start_mock17(0)
_h17b = _start_mock17(0)
_tmp17 = _temp17.mkdtemp(prefix="ia_t4_")
try:
    check(_normep17("http://h") == "http://h/chat/completions"
          and _normep17("http://h/v1") == "http://h/v1/chat/completions"
          and _normep17("http://h/v1/chat/completions") == "http://h/v1/chat/completions",
          "Base URL 三种写法归一化到 /chat/completions")
    _cp17 = {"cid": "SMOKE-1", "title": "保险期间应明确载明", "requirement": "应明确约定保险期间。",
             "_basis": [], "_domain": "保险"}
    _ctx17 = "第一条 保险期间\n本合同的保险期间为一年，自本合同生效之日起计算。"

    def _mk17(model="mock-model", cache=False, provs=None, active="p1", fallback=""):
        cfg = {"providers": provs or [{
                    "name": "p1", "base_url": _h17a.base_url, "model": model,
                    "api_key": "key-123456", "timeout": 5, "tasks": ["judge", "anchor", "recheck"],
                    "compat": {"json_mode": "auto"}}],
               "active": active, "fallback": fallback,
               "retry": {"max": 2, "backoff": 1.5, "backoff_sec": 0.01},
               "cache": {"enabled": cache, "dir": _tmp17}}
        c = _LLM17.from_config(cfg)
        c.router.backoff_base = 0.0
        return c

    _h17a.reset()
    _c17 = _mk17()
    _r17 = _c17.judge(_cp17, _ctx17, "公开样例.docx")
    check(isinstance(_r17, dict) and _r17.get("verdict") in ("合规", "不合规", "需人工确认")
          and _r17.get("evidence") and all(q in _ctx17 for q in _r17["evidence"])
          and _c17.last_provider == "p1" and _h17a.stats()["requests"] == 1,
          "mock 正常调用：schema/引文回验通过，provider=p1，计数 1")

    _h17a.reset()
    _c17c = _mk17(cache=True)
    _rc1 = _c17c.judge(_cp17, _ctx17, "公开样例.docx")
    _rc2 = _c17c.judge(_cp17, _ctx17, "公开样例.docx")
    _cached_second = _c17c.last_cached
    _req_cached = _h17a.stats()["requests"]
    _c17c.judge(dict(_cp17, title="另一要点"), _ctx17, "公开样例.docx")
    _req_changed_prompt = _h17a.stats()["requests"]
    _c17m = _mk17(model="mock-model-v2", cache=True)
    _c17m.judge(_cp17, _ctx17, "公开样例.docx")
    _req_changed_model = _h17a.stats()["requests"]
    check(_rc1 == _rc2 and _cached_second and _req_cached == 1
          and _req_changed_prompt == 2 and _req_changed_model == 3,
          f"缓存：同输入命中不增 HTTP 计数；改要点/改模型名命中新 key（{_req_cached}→{_req_changed_prompt}→{_req_changed_model}）")

    _h17a.reset()
    _h17a.set_faults(fail_next=1, status=500)
    _c17r = _mk17()
    _rr17 = _c17r.judge(_cp17, _ctx17, "t")
    check(bool(_rr17) and _h17a.stats()["requests"] == 2 and _c17r.last_attempts == 2,
          f"500 重试：重试 1 次成功（请求 {_h17a.stats()['requests']} 次）")

    _h17a.reset()
    _h17b.reset()
    _h17a.set_faults(fail_next=10, status=500)
    _c17f = _mk17(provs=[
        {"name": "p1", "base_url": _h17a.base_url, "model": "m1", "api_key": "key-111111", "timeout": 5},
        {"name": "p2", "base_url": _h17b.base_url, "model": "m2", "api_key": "key-222222", "timeout": 5},
    ], active="p1", fallback="p2")
    _rf17 = _c17f.judge(_cp17, _ctx17, "t")
    check(bool(_rf17) and _c17f.last_provider == "p2"
          and _h17a.stats()["requests"] == 3 and _h17b.stats()["requests"] == 1,
          f"fallback：主 provider 500 重试耗尽后切备用（p1={_h17a.stats()['requests']} 次，p2={_h17b.stats()['requests']} 次）")

    _h17a.reset()
    _h17a.set_faults(fail_next=1, status=401)
    _c17u = _mk17()
    _ru17 = _c17u.judge(_cp17, _ctx17, "t")
    _ru17b = _c17u.judge(_cp17, _ctx17, "t")
    check(_ru17 is None and _h17a.stats()["requests"] == 1
          and not _c17u.router.primary_provider().available and _ru17b is None,
          "401 不重试：provider 标不可用且后续调用直接跳过")

    _h17a.reset()
    _h17a.set_faults(reject_json_mode=True)
    _c17j = _mk17()
    _rj17 = _c17j.judge(_cp17, _ctx17, "t")
    _p17j = _c17j.router.primary_provider()
    check(bool(_rj17) and _h17a.stats()["requests"] == 2 and _p17j.json_mode_state == "off"
          and _h17a.stats()["last"].get("response_format") is False,
          "response_format 400 → 关闭该 provider json_mode 并立即重发成功")

    _h17a.reset()
    _h17a.set_faults(invalid_json_next=1)
    _c17i = _mk17()
    _ri17 = _c17i.judge(_cp17, _ctx17, "t")
    check(bool(_ri17) and _h17a.stats()["requests"] == 2, "非法 JSON：纠错提示重试 1 次成功")
    _h17a.reset()
    _h17a.set_faults(invalid_json=True)
    _c17i2 = _mk17()
    _ri17b = _c17i2.judge(_cp17, _ctx17, "t")
    check(_ri17b is None and _h17a.stats()["requests"] == 2 and "JSON" in (_c17i2.last_error or ""),
          "非法 JSON 持续：重试 1 次后放弃（转人工确认）")

    _h17a.reset()
    _h17a.set_faults(truncate_next=1)
    _c17t = _mk17()
    _rt17 = _c17t.judge(_cp17, _ctx17, "t")
    check(bool(_rt17) and _h17a.stats()["requests"] == 2, "finish_reason=length：不解析并重试 1 次成功")

    _h17a.reset()
    _h17a.set_faults(bad_quote_next=1)
    _c17q = _mk17()
    _rq17 = _c17q.judge(_cp17, _ctx17, "t")
    check(bool(_rq17) and _h17a.stats()["requests"] == 2,
          "引文回验失败：judge 自动重试 1 次成功（requests=2）")
    _h17a.reset()
    _h17a.set_faults(bad_quote=True)
    _c17q2 = _mk17()
    _rq172 = _c17q2.judge(_cp17, _ctx17, "t")
    check(_rq172 is None and _h17a.stats()["requests"] == 2 and "引文" in (_c17q2.last_error or "")
          and isinstance(getattr(_c17q2, "last_rejected", None), dict),
          "引文回验持续失败：重试 1 次后放弃（requests=2），不采信但保留 last_rejected 参考")

    _h17a.reset()
    with _urllib17.urlopen(f"http://127.0.0.1:{_h17a.port}/__stats", timeout=3) as _resp17:
        _stats17 = _json17.loads(_resp17.read().decode("utf-8"))
    check("requests" in _stats17 and "by_task" in _stats17, "mock /__stats 可读取计数")

    _c17n = _LLM17.from_config({"providers": [{"name": "x", "base_url": _h17a.base_url,
                                               "model": "m", "api_key": ""}]})
    check(not _c17n.enabled and _c17n.judge(_cp17, _ctx17, "t") is None
          and "API Key" in (_c17n.last_error or ""),
          "无 API Key：enabled=False，judge 返回 None（引擎转需人工确认）")

    os.environ["LLM_MOCK"] = "1"
    os.environ["LLM_MOCK_URL"] = _h17a.base_url
    _c17mock = _LLM17.from_config({"providers": [{"name": "x", "base_url": "http://127.0.0.1:1/v1",
                                                  "model": "m", "api_key": "k"}]})
    check(_c17mock.enabled and _c17mock.router.primary_provider().name == "mock"
          and _c17mock.router.primary_provider().base_url == _h17a.base_url,
          "LLM_MOCK=1：强制切到本地 mock（忽略原配置地址）")
    os.environ.pop("LLM_MOCK", None)
    os.environ.pop("LLM_MOCK_URL", None)

    os.environ["LLM_API_KEY"] = "env-key-777777"
    _c17env = _LLM17.from_config({"providers": [{"name": "p1", "base_url": _h17a.base_url,
                                                 "model": "m", "api_key": "cfg-key-123456"}], "active": "p1"})
    check(_c17env.router.primary_provider().api_key == "env-key-777777",
          "env 优先：LLM_API_KEY 覆盖配置里的 api_key")
    os.environ.pop("LLM_API_KEY", None)
finally:
    _h17a.stop()
    _h17b.stop()
    _shutil17.rmtree(_tmp17, ignore_errors=True)
    for _k, _v in _env17.items():
        os.environ[_k] = _v

# ============================================================================
print("[用例 18] T2 批注版 DOCX：回读批注数/四行格式/区间文本/表格锚点/防二次批注")
import hashlib as _hash18
import shutil as _shutil18
import tempfile as _temp18

from docx import Document as _DocxDoc18
from core.annotate_docx import annotate_docx as _annot_docx18
from core.annotate_docx import extract_comment_ranges as _rng18
from core.annotate_docx import read_comments as _cmts18

_t2_tmp = _temp18.mkdtemp(prefix="ia_t2_")
try:
    _s4_02p = os.path.join(SAMPLE, "step4", "docx", "S4-02_个人借款合同_已知问题版.docx")
    _s4_cps = load_checkpoints([packs[f] for f in ("common.yaml", "bank_general.yaml", "bank_loan.yaml")], regs)
    _s4_02 = _pipeline.run_audit_file(_s4_02p, _s4_cps, use_llm=False)
    _md5_before = _hash18.md5(open(_s4_02p, "rb").read()).hexdigest()
    _s4_02_sel = [f for f in _s4_02["findings"] if f.status in ("不合规", "疑似缺失")]
    _s4_02_anchorable = sum(1 for f in _s4_02_sel if any(e.get("para_idx") is not None for e in f.evidence))
    _an02 = _pipeline.annotate_docx_file(_s4_02p, _s4_02)
    _data02 = _an02["data"]
    _stat02 = _an02["stat"]
    _cmts02 = _cmts18(_data02)
    check(_stat02.get("kind") == "docx" and _stat02.get("n_comment") == _s4_02_anchorable == 3
          and len(_cmts02) == 3 and _stat02.get("n_unresolved") == 0,
          f"S4-02 批注数 == 可锚定命中数（{_stat02.get('n_comment')}/{_s4_02_anchorable}），回读 {len(_cmts02)} 条")
    check(all(len(c["text"].split("\n")) == 4 for c in _cmts02)
          and all(c["author"] == "预审助手" for c in _cmts02),
          "批注固定四行且作者=预审助手")
    _texts02 = [c["text"] for c in _cmts02]
    check(all(any(h in t for t in _texts02)
              for h in ("【高风险·BGEN-017】", "【红线风险·BGEN-023】", "【中风险·BGEN-025】")),
          "批注标题含【高风险·BGEN-017】/【红线风险·BGEN-023】/【中风险·BGEN-025】样式")
    _exp02 = []
    for _f in _s4_02_sel:
        _ev = next((e for e in _f.evidence if e.get("para_idx") is not None), None)
        if _ev:
            _exp02.append(_ev["text"][_ev["char_start"]:_ev["char_end"]])
    _rng02 = _rng18(_data02)
    check(len(_rng02) == 3 and sorted(_rng02.values()) == sorted(_exp02)
          and set(_rng02.values()) == {"向亲友催收", "默认勾选", "有权直接扣划"},
          f"批注覆盖区间文本 == 命中摘录（{sorted(_rng02.values())}）")
    check(_hash18.md5(open(_s4_02p, "rb").read()).hexdigest() == _md5_before,
          "原件 MD5 不变（只输出副本）")
    _out02 = os.path.join(_t2_tmp, "S4-02_批注版.docx")
    _data02b, _ = _annot_docx18(_s4_02p, _s4_02["findings"], out_path=_out02)
    check(os.path.exists(_out02) and len(_cmts18(_out02)) == 3,
          "annotate_docx(out_path=...)：落盘副本可回读")
    _dbl02 = False
    try:
        _annot_docx18(_out02, _s4_02["findings"])
    except ValueError:
        _dbl02 = True
    check(_dbl02, "防二次批注：已含批注的 DOCX 被拒绝（ValueError）")
    _dup_name = os.path.join(_t2_tmp, "S4-02_批注版_重命名.docx")
    _shutil18.copyfile(_s4_02p, _dup_name)
    _dupn_ok = False
    try:
        _annot_docx18(_dup_name, _s4_02["findings"])
    except ValueError:
        _dupn_ok = True
    check(_dupn_ok, "防二次批注：文件名含“批注版”被拒绝")
    _wrong18 = False
    try:
        _pipeline.annotate_docx_file(os.path.join(SAMPLE, "sample_critical_illness_text.pdf"),
                                     {"findings": [], "channel": "pdf"})
    except ValueError:
        _wrong18 = True
    check(_wrong18, "annotate_docx_file 拒绝 PDF 通道（通道隔离）")

    _s4_04p = os.path.join(SAMPLE, "step4", "docx", "S4-04_变体_表格与自动编号.docx")
    _s4_04 = _pipeline.run_audit_file(_s4_04p, _s4_cps, use_llm=False)
    _sts04 = ("不合规", "疑似缺失", "需人工确认")
    _sel04 = [f for f in _s4_04["findings"] if f.status in _sts04]
    _anch04 = sum(1 for f in _sel04 if any(e.get("para_idx") is not None for e in f.evidence))
    _data04, _stat04 = _annot_docx18(_s4_04p, _s4_04["findings"], statuses=_sts04)
    _rng04 = _rng18(_data04)
    _cmts04 = _cmts18(_data04)
    _tbl04 = next(((f, e) for f in _sel04 for e in f.evidence
                   if e.get("block") and e.get("para_idx") is not None), None)
    _tbl_exp04 = (_tbl04[1]["text"][_tbl04[1]["char_start"]:_tbl04[1]["char_end"]]) if _tbl04 else ""
    _tbl_desc04 = (f"{_tbl04[0].cid}@{_tbl04[1].get('block')}「{_tbl_exp04}」") if _tbl04 else "无表格证据"
    check(_stat04["n_comment"] == _anch04 == len(_cmts04) == len(_rng04) and _tbl04 is not None
          and _tbl_exp04 in _rng04.values(),
          f"S4-04 表格/自动编号：批注数 {_stat04['n_comment']} == 可锚定 {_anch04}，表格证据 {_tbl_desc04} 区间命中")
    check(_stat04.get("n_unresolved", 0) == len(_stat04.get("unanchored_ids") or []),
          f"S4-04 未锚定项单独计数（{_stat04.get('n_unresolved')} 项：{_stat04.get('unanchored_ids')}）")
finally:
    _shutil18.rmtree(_t2_tmp, ignore_errors=True)

# ============================================================================
print("[用例 19] PDF→DOCX 文本行级转换：同文/加粗保留/双通道状态一致/锚定")
import shutil as _shutil19
import tempfile as _temp19

from core.anchor import is_anchored as _anch19
from tools.pdf_to_docx import convert_pdf as _pdf2docx

_tmp19 = _temp19.mkdtemp(prefix="ia_p2d_")
try:
    _p19 = os.path.join(SAMPLE, "sample_critical_illness_text.pdf")
    _d19p = os.path.join(_tmp19, "sample_critical_illness_text.docx")
    _cv19 = _pdf2docx(_p19, _d19p)
    _dp19 = load_document(_p19)
    _dd19 = load_document(_d19p)
    check(_cv19["paragraphs"] > 50 and _dd19.kind == "docx" and _cv19["bold_paragraphs"] > 0,
          f"转换成功：段落 {_cv19['paragraphs']}、加粗段 {_cv19['bold_paragraphs']}、{_cv19['elapsed']}s")
    _tp19 = [l.text.strip() for l in _dp19.body_lines if l.text.strip()]
    _td19 = [l.text.strip() for l in _dd19.body_lines if l.text.strip()]
    check(_tp19 == _td19,
          f"DOCX 文本行与 PDF body_lines 逐行一致（{len(_td19)}/{len(_tp19)} 行，目录页已剔除）")
    _c19 = load_checkpoints([packs["common.yaml"], packs["critical_illness.yaml"]], regs)
    _r19p = _pipeline.run_audit_file(_p19, _c19, use_llm=False)
    _r19d = _pipeline.run_audit_file(_d19p, _c19, use_llm=False)
    _m19p = {f.cid: f.status for f in _r19p["findings"]}
    _m19d = {f.cid: f.status for f in _r19d["findings"]}
    check(_m19p == _m19d, f"双通道要点状态完全一致（{len(_m19d)} 条要点）")
    _ev19 = [e for f in _r19d["findings"] for e in f.evidence]
    check(bool(_ev19) and all(_anch19(e) and e.get("kind") == "docx" for e in _ev19),
          f"DOCX 证据全部为 docx 锚点（{len(_ev19)} 条）")
finally:
    _shutil19.rmtree(_tmp19, ignore_errors=True)

# ============================================================================
print("[用例 20] T3 长文档上下文预算：阈值 / 窗口节选 / Top-K 路由 / prompt 上限 / 锚点不截断")
import json as _json20

from core import batch as _B20
from core.llm import LLMClient as _LLM20
from core.loader import Document as _Doc20, Line as _Line20
from tools.mock_openai_server import start_mock_server as _sm20

_t3_01 = load_document(os.path.join(SAMPLE, "step4", "docx", "S4-01_一手住房贷款合同_公开底本转制.docx"))
_t3_02 = load_document(os.path.join(SAMPLE, "step4", "docx", "S4-02_个人借款合同_已知问题版.docx"))
_t3_06 = load_document(os.path.join(SAMPLE, "step4", "docx", "S4-06_变体_超长条款.docx"))
_t3_c01, _t3_c02, _t3_c06 = _B20.doc_text_chars(_t3_01), _B20.doc_text_chars(_t3_02), _B20.doc_text_chars(_t3_06)
check(max(_t3_c01, _t3_c02, _t3_c06) < 25000
      and not _B20.should_batch(_t3_01) and not _B20.should_batch(_t3_02) and not _B20.should_batch(_t3_06),
      f"阈值：S4-01({_t3_c01})/S4-02({_t3_c02})/S4-06({_t3_c06}) 均 < 25,000 字 → 不触发预算路径")
check(not _B20.should_batch(_t3_01, _B20.BatchConfig(enabled=False)), "batch.enabled=false 可关闭预算路径")

_t3_cfg = _B20.BatchConfig.from_any({"char_threshold": 30000, "top_k": 6, "neighbor": 0,
                                     "max_chars": 8000, "prompt_ratio": 0.75, "max_ctx": 8000})
check(_t3_cfg.char_threshold == 30000 and _t3_cfg.top_k == 6 and _t3_cfg.neighbor == 0
      and _t3_cfg.effective_max_ctx() == 8000 and _t3_cfg.prompt_budget_chars() == 6000,
      "BatchConfig 解析与预算计算：max_ctx×prompt_ratio（8000×0.75=6000）")
check(_B20.split_keywords(["保险金申请|保险金的申请", "保险金的申请", "x"]) == ["保险金申请", "保险金的申请"],
      "关键词展开：| 备选拆分 + 去重 + 过滤过短项")

# ---- 4 万字合成文档
_t3_lines = []
for _i in range(1, 41):
    _t3_lines.append(_Line20(page=1 + _i // 8, text=f"第{_i}条 条款{_i}", bold=True))
    _body = (f"本合同双方就第{_i}项事项约定如下，保险金申请应当提交完整材料，保险人应当在三十日内作出核定。"
             + "本条款还就保险费的交纳、保险责任的起止、责任免除的说明以及合同解除的相关事宜作出约定。" * 22)
    if _i == 37:
        _body += "保险人不得以默认勾选方式搭售附加险。本合同犹豫期为十五日。"
    _t3_lines.append(_Line20(page=1 + _i // 8, text=_body, bold=False))
_t3_lines.append(_Line20(page=6, text="第四十一条 等待期与核定", bold=True))
_t3_lines.append(_Line20(page=6, text="本合同等待期为六十日；核定时限为五日。", bold=False))
_t3_doc = _Doc20(filename="long_synthetic.pdf", page_count=7, kind="text", lines=_t3_lines)
_t3_clauses = parse_clauses(_t3_doc)
_t3_chars = _B20.doc_text_chars(_t3_doc)
check(_t3_chars >= 40000 and _B20.should_batch(_t3_doc),
      f"4 万字合成文本（{_t3_chars} 字 / {len(_t3_clauses)} 条）触发预算路径")

# ---- ClauseIndex：Top-K + 邻居 + 文档顺序
_t3_idx = _B20.ClauseIndex(_t3_clauses)
_t3_pk = _t3_idx.route(["保险金", "给付"], top_k=2, neighbor=1)
_t3_pos = [k for k, c in enumerate(_t3_clauses) if any(c is x for x in _t3_pk)]
check(2 <= len(_t3_pk) <= 2 + 2 * 2 * 1 and _t3_pos == sorted(_t3_pos)
      and len({id(x) for x in _t3_pk}) == len(_t3_pk),
      f"Top-K 路由（K=2，前后各 1 邻居）：召回 {len(_t3_pk)} 条、按文档顺序、无重复")
_t3_ctx, _t3_picked, _t3_st = _B20.build_context(_t3_clauses, ["保险金", "给付"], cfg=_t3_cfg, max_chars=2000)
check(len(_t3_ctx) <= 2000 and _t3_st["chars"] == len(_t3_ctx) and len(_t3_picked) >= 1,
      f"build_context 预算裁剪：{len(_t3_ctx)} ≤ 2000 字符（{_t3_st['blocks']} 块）")

# ---- S4-06 超长条款：窗口节选（关键词在第 2,561 字）+ 锚点不截断
_t3_long = next(c for c in parse_clauses(_t3_06) if len(c.text) > 5000)
_t3_kw_pos = _t3_long.text.find("复利")
_t3_ex = _B20.clause_excerpt(_t3_long.text, ["复利"], 1200)
check(_t3_kw_pos > 1200 and "复利" in _t3_ex and len(_t3_ex) <= 1210 and "……" in _t3_ex,
      f"S4-06 超长条款（{len(_t3_long.text)} 字）：关键词位于第 {_t3_kw_pos} 字仍被窗口节选（节选 {len(_t3_ex)} 字）")

def _t3_mkcp(cid, title, method, params, level="中"):
    return {"id": cid, "title": title, "level": level, "category": "测试", "method": method,
            "params": params, "requirement": "这是一条用于测试的审查标准要求，描述应当如何约定。",
            "suggestion": "建议修改相关条款内容。", "basis": [], "applies_to": [],
            "_basis": [], "_domain": "保险", "_pack": "测试包", "_pack_id": "test",
            "_pack_type": "业务", "_file": "test.yaml"}

_t3_cps = [
    _t3_mkcp("T3-001", "不得默认勾选", "keyword_absent",
             {"phrases": ["默认勾选"], "retrieve": ["默认勾选", "搭售"]}, "高"),
    _t3_mkcp("T3-002", "不得搭售附加险", "keyword_absent",
             {"phrases": ["搭售附加险"], "retrieve": ["搭售", "附加险"]}, "中"),
    _t3_mkcp("T3-003", "不得出现本合同解除表述", "keyword_absent",
             {"phrases": ["本合同解除"], "retrieve": ["合同解除"]}, "高"),
    _t3_mkcp("T3-004", "等待期明确约定", "keyword_present",
             {"keywords": ["疾病等待期观察期"], "mode": "any", "retrieve": ["等待期"]}, "中"),
    _t3_mkcp("T3-005", "宽限期明确约定", "numeric",
             {"pattern": "宽限期[^。；\\n]{0,20}?(\\d{1,3})\\s*(?:日|天)",
              "pattern_alt": "(\\d{1,3})\\s*(?:日|天)[^。；\\n]{0,10}?为?宽限期",
              "op": "ge", "limit": 60, "unit": "日"}, "中"),
    _t3_mkcp("T3-006", "犹豫期不少于15日", "numeric",
             {"pattern": "犹豫期[^。；\\n]{0,20}?(\\d{1,3})\\s*(?:日|天)",
              "pattern_alt": "(\\d{1,3})\\s*(?:日|天)[^。；\\n]{0,10}?为?犹豫期",
              "op": "ge", "limit": 15, "unit": "日"}, "高"),
    _t3_mkcp("T3-007", "保险金给付条件是否明确", "llm",
             {"retrieve": ["保险金", "给付", "核定"], "ask": "判断给付条件是否明确"}, "中"),
    _t3_mkcp("T3-008", "保险责任范围表述是否清晰", "llm",
             {"retrieve": ["保险责任", "责任免除", "解除"], "ask": "判断责任范围是否清晰"}, "中"),
]

# ---- 4 万字合成文本：开/关预算规则结果一致（纯规则）
_t3_rule_only = [c for c in _t3_cps if c["method"] != "llm"]
_t3_off = run_audit(_t3_doc, _t3_clauses, _t3_rule_only, None, use_llm=False, batch={"enabled": False})
_t3_on = run_audit(_t3_doc, _t3_clauses, _t3_rule_only, None, use_llm=False,
                   batch={"char_threshold": 25000, "prompt_ratio": 0.8})
check([(f.cid, f.status) for f in _t3_off] == [(f.cid, f.status) for f in _t3_on],
      "4 万字合成文本：开/关上下文预算的规则结果一致（6 条）")

_t3_h = _sm20(0)
try:
    def _t3_llm(max_ctx):
        return _LLM20.from_config({
            "providers": [{"name": "mock", "base_url": _t3_h.base_url, "model": "mock-t3",
                           "api_key": "key-123456", "timeout": 5, "max_ctx": max_ctx,
                           "compat": {"json_mode": "auto"}}],
            "active": "mock", "retry": {"max": 1, "backoff_sec": 0.01},
            "cache": {"enabled": False}})

    # 40k 文档 + 8 要点（judge/recheck/review/recheck_pass/advice 全走）在 max_ctx=6000 下
    _t3_h.reset()
    _t3_llm_on = _t3_llm(6000)
    _t3_fs_on = run_audit(_t3_doc, _t3_clauses, _t3_cps, _t3_llm_on, use_llm=True,
                          ai_review=True, ai_recheck_pass=True, ai_advice=True,
                          batch={"char_threshold": 25000, "prompt_ratio": 0.8})
    _t3_st = _t3_h.stats()
    _t3_budget = int(6000 * 0.8)
    check(_t3_st["requests"] >= 5 and _t3_st["max_prompt_chars"] <= _t3_budget,
          f"40,032 字合成文本（max_ctx=6000）：{_t3_st['requests']} 次请求，单次 prompt 最大 "
          f"{_t3_st['max_prompt_chars']} 字符 ≤ 预算 {_t3_budget}（{_t3_st['max_prompt_chars_task']}）")
    _t3_tasks = set(_t3_st["by_task"].keys())
    check({"judge", "review", "recheck_pass", "advice"} <= _t3_tasks,
          f"预算覆盖 judge/review/recheck_pass/advice 全链路（实际任务：{sorted(_t3_tasks)}）")

    _t3_h.reset()
    _t3_llm_off = _t3_llm(6000)
    _t3_fs_off = run_audit(_t3_doc, _t3_clauses, _t3_cps, _t3_llm_off, use_llm=True,
                           ai_review=True, ai_recheck_pass=True, ai_advice=True,
                           batch={"enabled": False})
    check([(f.cid, f.status) for f in _t3_fs_on] == [(f.cid, f.status) for f in _t3_fs_off],
          "4 万字合成文本（mock LLM）：开/关上下文预算的 8 条要点状态一致")

    # 管线标志：4 万字 → batch_used=True；S4-06 → False
    _t3_h.reset()
    _t3_pipe = _pipeline.run_audit_file("long_synthetic_t3.pdf", _t3_cps[:2], use_llm=True,
                                        llm=_t3_llm(6000), doc=_t3_doc,
                                        batch={"char_threshold": 25000, "prompt_ratio": 0.8})
    check(_t3_pipe["batch_used"] is True and _t3_pipe["doc_chars"] == _t3_chars,
          f"管线 batch_used=True（合成文本 {_t3_pipe['doc_chars']} 字）")

    # S4-06（9,257 字，低于阈值）：走旧路径，仍保证 prompt ≤ max_ctx×0.8、超长条款锚点不截断
    _t3_s406_cps = [
        _t3_mkcp("T3-101", "贷款资金用途承诺", "keyword_present",
                 {"keywords": ["资金回流至本人或者其关联方账户"], "mode": "any",
                  "retrieve": ["资金用途", "资金回流"]}, "中"),
        _t3_mkcp("T3-102", "资金用途语义", "llm",
                 {"retrieve": ["资金用途", "提前到期", "复利"], "ask": "测试"}, "中"),
    ]
    _t3_h.reset()
    _t3_r06 = _pipeline.run_audit_file(os.path.join(SAMPLE, "step4", "docx", "S4-06_变体_超长条款.docx"),
                                       _t3_s406_cps, use_llm=True, llm=_t3_llm(32768),
                                       doc=_t3_06, batch=None)
    _t3_st06 = _t3_h.stats()
    _t3_f101 = get(_t3_r06["findings"], "T3-101")
    _t3_ev101 = (_t3_f101.evidence or [{}])[0] if _t3_f101 else {}
    _t3_slice = ((_t3_ev101.get("text") or "")[_t3_ev101.get("char_start") or 0:
                                                 _t3_ev101.get("char_end") or 0])
    check(_t3_r06["batch_used"] is False and _t3_st06["max_prompt_chars"] <= int(32768 * 0.8),
          f"S4-06（{_t3_r06['doc_chars']} 字 < 阈值）：batch_used=False，prompt 最大 "
          f"{_t3_st06['max_prompt_chars']} ≤ {int(32768 * 0.8)}")
    check(_t3_f101 is not None and _t3_f101.status == "通过" and "资金回流至本人或者其关联方账户" in _t3_slice
          and _anch19(_t3_ev101),
          f"S4-06 超长条款（8,102 字）锚点不截断：命中切片「{_t3_slice}」可回填原文")
finally:
    _t3_h.stop()

# ============================================================================
print("[用例 21] T5 四导出与界面：意见书 DOCX 结构 / 文件名规范 / 管线与 CLI 四件套 / 四按钮与失败不中断")
import shutil as _shutil21
import subprocess as _sub21
import tempfile as _temp21

from docx import Document as _DocxDoc21

_ROOT21 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_T5_COLS = ["等级", "要点", "条款号", "原文摘录", "结论与理由", "依据", "修改建议"]
_STAT_KEYS = ("总要点数", "红线不合规", "不合规", "疑似缺失", "需人工确认", "通过", "不适用")


def _t5_text21(d):
    return "\n".join(p.text for p in d.paragraphs) + "\n" + "\n".join(
        c.text for t in d.tables for row in t.rows for c in row.cells)


_t5_tmp21 = _temp21.mkdtemp(prefix="ia_t5_")
try:
    # 21.1 导出文件名规范
    _t5_nm = _report.export_names(r"D:\x/借款 合同:v1?.docx")
    _t5_stem = "借款 合同_v1"
    check(_t5_nm == {
        "opinion_docx": f"{_t5_stem}_意见书.docx",
        "opinion_md": f"{_t5_stem}_意见书.md",
        "ledger_csv": f"{_t5_stem}_台账.csv",
        "annotated_docx": f"{_t5_stem}_批注版.docx",
        "annotated_pdf": f"{_t5_stem}_批注版.pdf",
    }, f"导出文件名规范：清理非法字符 + 统一主名 + 固定后缀（{_t5_nm['opinion_docx']} / {_t5_nm['ledger_csv']}）")
    check(not any(ch in v for v in _t5_nm.values() for ch in '\\/:*?"<>|')
          and _report.export_names("").get("opinion_docx") == "合同_意见书.docx"
          and _report.export_names("合同.docx")["opinion_md"] == "合同_意见书.md",
          "导出文件名无非法字符；空主名回落“合同”；同一原件四件主名一致")

    # 21.2 管线四导出 + 意见书 DOCX 结构（S4-02 · DOCX 通道）
    _t5_p02 = os.path.join(SAMPLE, "step4", "docx", "S4-02_个人借款合同_已知问题版.docx")
    _t5_cps = load_checkpoints([packs[f] for f in ("common.yaml", "bank_general.yaml", "bank_loan.yaml")], regs)
    _t5_r02 = _pipeline.run_audit_file(_t5_p02, _t5_cps, use_llm=False,
                                       meta_extra={"contract_type": "借款合同", "confidence": "高",
                                                   "route_source": "自动识别（规则）"})
    _t5_d = _DocxDoc21(_io.BytesIO(_t5_r02.get("docx") or b""))
    _t5_risk = next((t for t in _t5_d.tables if [c.text for c in t.rows[0].cells] == _T5_COLS), None)
    _t5_nprob = _t5_r02["summary"].get("不合规", 0) + _t5_r02["summary"].get("疑似缺失", 0)
    check(_t5_risk is not None and len(_t5_risk.rows) == _t5_nprob + 1 and _t5_nprob == 3,
          f"意见书 DOCX 可被 python-docx 打开，风险清单表 7 列齐全且行数 = 问题项 {_t5_nprob} 条"
          f"（实际 {len(_t5_risk.rows) - 1 if _t5_risk is not None else 0}）")
    _t5_stats = next((t for t in _t5_d.tables if [c.text for c in t.rows[0].cells] == list(_STAT_KEYS)), None)
    check(_t5_stats is not None
          and [c.text for c in _t5_stats.rows[1].cells]
          == [str(int(_t5_r02["summary"].get(k, 0))) for k in _STAT_KEYS]
          and _t5_d.tables[0].rows[0].cells[0].text == "合同文件"
          and _t5_d.tables[0].rows[3].cells[0].text == "合同类型"
          and "借款合同" in _t5_d.tables[0].rows[3].cells[1].text,
          f"意见书 DOCX 统计表与审查结果一致（总 {_t5_stats.rows[1].cells[0].text} / 需人工 "
          f"{_t5_stats.rows[1].cells[4].text}），元信息表含合同文件与合同类型")
    _t5_all = _t5_text21(_t5_d)
    _t5_row23 = next((r for r in (_t5_risk.rows[1:] if _t5_risk is not None else [])
                      if "BGEN-023" in r.cells[1].text), None)
    check(_t5_row23 is not None and all(c.text.strip() for c in _t5_row23.cells)
          and _t5_row23.cells[0].text == "红线" and "向亲友催收" in _t5_row23.cells[3].text
          and "《" in _t5_row23.cells[5].text,
          "风险清单行内容完整：等级=红线 / 原文摘录含命中句 / 结论与理由 / 依据含法规引用 / 修改建议")
    check(all(x in _t5_all for x in ("合同条款预审意见书", "一、结论概览", "二、风险清单", "需人工确认项",
                                     "通过项", "说明与免责", "附录：要点覆盖率与证据锚定", "未锚定项清单",
                                     "不构成法律意见"))
          and _t5_d.core_properties.title == "合同条款预审意见书",
          "意见书 DOCX 六段结构齐全（标题/元信息/统计/风险清单/人工项/通过项/说明与免责/附录）")
    check(_t5_r02.get("names", {}).get("opinion_docx") == "S4-02_个人借款合同_已知问题版_意见书.docx"
          and _t5_r02["names"].get("annotated_docx") == "S4-02_个人借款合同_已知问题版_批注版.docx"
          and len(_t5_r02.get("docx") or b"") > 5000,
          "管线 run_audit_file 直接返回意见书 DOCX 字节流与四导出文件名（names）")

    # 21.3 PDF 通道意见书同样生成（证据定位 = 第N页）
    _t5_rpdf = _pipeline.run_audit_file(
        os.path.join(SAMPLE, "sample_critical_illness_text.pdf"),
        load_checkpoints([packs["common.yaml"], packs["critical_illness.yaml"]], regs), use_llm=False)
    _t5_dpdf = _DocxDoc21(_io.BytesIO(_t5_rpdf.get("docx") or b""))
    _t5_risk_pdf = next((t for t in _t5_dpdf.tables if [c.text for c in t.rows[0].cells] == _T5_COLS), None)
    _t5_rtxt_pdf = "\n".join(c.text for row in _t5_risk_pdf.rows for c in row.cells) if _t5_risk_pdf is not None else ""
    check(_t5_rpdf["channel"] == "pdf" and _t5_risk_pdf is not None and len(_t5_risk_pdf.rows) > 1
          and "第" in _t5_rtxt_pdf and "页" in _t5_rtxt_pdf
          and "电子文本 PDF" in _t5_dpdf.tables[0].rows[1].cells[1].text,
          "PDF 通道同样生成意见书 DOCX：证据定位为“第N页”，文件类型=电子文本 PDF")

    # 21.4 CLI 一次落盘四件套（S4-02 离线 + 批注）
    _t5_cli_dir = os.path.join(_t5_tmp21, "cli")
    _t5_cp = _sub21.run([sys.executable, os.path.join(_ROOT21, "tools", "run_cli.py"), _t5_p02,
                         "--packs", "common,bank_general,bank_loan", "--no-llm", "--annotate",
                         "--out", _t5_cli_dir],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_ROOT21)
    _t5_files = sorted(os.listdir(_t5_cli_dir)) if os.path.isdir(_t5_cli_dir) else []
    _t5_base = "S4-02_个人借款合同_已知问题版"
    _t5_exp = sorted([f"{_t5_base}_意见书.docx", f"{_t5_base}_意见书.md",
                      f"{_t5_base}_台账.csv", f"{_t5_base}_批注版.docx"])
    _t5_mp = os.path.join(_t5_cli_dir, f"{_t5_base}_意见书.md")
    _t5_md_txt = open(_t5_mp, encoding="utf-8").read() if os.path.exists(_t5_mp) else ""
    _t5_cli_doc = (_DocxDoc21(os.path.join(_t5_cli_dir, f"{_t5_base}_意见书.docx"))
                   if f"{_t5_base}_意见书.docx" in _t5_files else None)
    check(_t5_cp.returncode == 1 and _t5_files == _t5_exp and _t5_cli_doc is not None
          and any(t.rows[0].cells[0].text == "等级" for t in _t5_cli_doc.tables),
          f"CLI 一次落盘四件套（rc=1 表示存在红线不合规，作门禁）：{_t5_files}")
    check("批注版 DOCX 已随附" in _t5_md_txt and "批注版 PDF 已随附" not in _t5_md_txt,
          "DOCX 通道意见书 Markdown 的随附说明为“批注版 DOCX”（不再误写批注版 PDF）")

    # 21.5 界面（Streamlit AppTest，无头）：DOCX 通道样例 → 四按钮；单文件失败显示错误行不中断
    from streamlit.testing.v1 import AppTest as _AppTest21
    _at = _AppTest21.from_file(os.path.join(_ROOT21, "app.py"), default_timeout=180)
    _at.run()
    _tg = [t for t in _at.toggle if t.label == "启用语义审查"][0]
    _tg.set_value(False).run()  # 强制离线，避免本机 config.yaml 的真实模型配置影响断言
    _at.radio(key="doc_channel").set_value("Word 文档通道（DOCX）").run()
    # 自动选包已改为“大模型通读合同内容”：离线测试改用手动指定要点包
    [r for r in _at.radio if r.label == "选包方式"][0].set_value("手动指定").run()
    [m for m in _at.multiselect if m.label == "适用要点包"][0].set_value(
        ["bank_general.yaml", "bank_loan.yaml"]).run()
    _btn = [b for b in _at.button if "DOCX 样例试跑" in b.label][0]
    _btn.click().run()
    _dls = [d.proto.label for d in _at.get("download_button") if d.proto.label[:1] in "①②③④"]
    _res_ui = _at.session_state["results_by_channel"].get("docx") or []
    check(not _at.exception and len(_dls) == 4 and "④ 批注版 DOCX" in _dls
          and len(_res_ui) == 1 and len(_res_ui[0].get("docx") or b"") > 5000
          and _res_ui[0].get("names", {}).get("opinion_docx") == f"{_t5_base}_意见书.docx",
          f"AppTest DOCX 通道样例：四导出按钮 = {_dls}，会话内意见书 DOCX 与文件名规范生效")
    check(any("文件名规范" in c.value for c in _at.caption),
          "结果页说明含四导出文件名规范")

    _orig_run = _pipeline.run_audit_file

    def _t5_boom(*a, **k):
        raise RuntimeError("模拟损坏文件")

    try:
        _pipeline.run_audit_file = _t5_boom
        _btn2 = [b for b in _at.button if "DOCX 样例试跑" in b.label][0]
        _btn2.click().run()
        _err_txt = " ".join(e.value for e in _at.error)
        _df_txt = " ".join(df.value.to_string() for df in _at.dataframe) if _at.dataframe else ""
        _dl_after = [d.proto.label for d in _at.get("download_button") if d.proto.label[:1] in "①②③④"]
        check(not _at.exception and "未完成" in _err_txt and "模拟损坏文件" in _df_txt and not _dl_after,
              "批量单文件失败不中断：界面不崩溃，显示“未完成文件”错误行（文件/阶段/错误原因）")
    finally:
        _pipeline.run_audit_file = _orig_run

    # 21.6 PDF 通道四按钮（批注版 PDF）
    _at.radio(key="doc_channel").set_value("PDF / 图片通道（批注版 PDF）").run()
    [m for m in _at.multiselect if m.label == "适用要点包"][0].set_value(
        ["common.yaml", "critical_illness.yaml"]).run()
    _btn3 = [b for b in _at.button if b.label == "用内置样例试跑"][0]
    _btn3.click().run()
    _dls_pdf = [d.proto.label for d in _at.get("download_button") if d.proto.label[:1] in "①②③④"]
    _res_pdf = _at.session_state["results_by_channel"].get("pdf") or []
    check(not _at.exception and len(_dls_pdf) == 4 and "④ 批注版 PDF" in _dls_pdf
          and _res_pdf and _res_pdf[0].get("names", {}).get("annotated_pdf", "").endswith("_批注版.pdf"),
          f"AppTest PDF 通道样例：四导出按钮 = {_dls_pdf}")
finally:
    _shutil21.rmtree(_t5_tmp21, ignore_errors=True)

# ============================================================================
print("[用例 22] 按文件内容筛选要点包：错域/无内容支持剔除 / 元信息重写 / T-08 / 界面提示 / CLI")
import shutil as _shutil22
import subprocess as _sub22
import tempfile as _temp22

from core.classify import content_pack_filter as _cpf22

_root22 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_allp22 = [p["file"] for p in list_packs()]
_t22_tmp = _temp22.mkdtemp(prefix="ia_t22_")
try:
    _t22_02 = os.path.join(SAMPLE, "step4", "docx", "S4-02_个人借款合同_已知问题版.docx")
    _d22_02 = load_document(_t22_02)
    _k22, _dr22, _i22 = _cpf22(_d22_02, _allp22)
    _dr22_map = {d["file"]: d for d in _dr22}
    check(_k22 == ["bank_general.yaml", "bank_loan.yaml"] and len(_dr22) == len(_allp22) - 2
          and "不适用保险通用包" in _dr22_map["common.yaml"]["reason"]
          and "未体现该类型特征" in _dr22_map["bank_guarantee.yaml"]["reason"],
          f"S4-02（银行借款）12 包 → 仅保留 bank_general+bank_loan，剔除 {len(_dr22)} 个（common 错域、bank_guarantee 无内容支持）")
    check(all("不适用保险业务包" in _dr22_map[f]["reason"] for f in ("critical_illness.yaml", "auto.yaml", "medical.yaml")),
          "错域保险业务包（重疾/车险/医疗…）按领域剔除并给出内容依据")

    _d22_ci = load_document(os.path.join(SAMPLE, "sample_critical_illness_text.pdf"))
    _k22_ci, _dr22_ci, _ = _cpf22(_d22_ci, _allp22)
    check(_k22_ci == ["common.yaml", "critical_illness.yaml"] and len(_dr22_ci) == len(_allp22) - 2,
          f"重疾条款 PDF 12 包 → 仅保留 common+critical_illness（实际 {_k22_ci}）")

    _d22_debit = load_document(os.path.join(SAMPLE, "violation_cases", "bank_general",
                                            "01_宜商初字第0534号_中行长城借记卡章程.pdf"))
    _k22_debit, _dr22_debit, _ = _cpf22(_d22_debit, _allp22)
    check(_k22_debit == ["bank_general.yaml"] and len(_dr22_debit) == len(_allp22) - 1,
          f"借记卡章程（银行通用类合同）→ 仅保留 bank_general，业务包全部剔除（实际 {_k22_debit}）")

    # T-08：正文无具体类型线索 → 仅校验领域，同域业务包尊重人工选择
    _t22_filler = "保险人 投保人 被保险人 受益人 兹经双方协商一致订立本合同 " * 12
    _d22_t08 = _Doc(filename="T08测试.pdf", page_count=1, kind="text",
                    lines=[_Line(page=1, text="合同", bold=False),
                           _Line(page=1, text=_t22_filler, bold=False)])
    _k22_t08, _dr22_t08, _i22_t08 = _cpf22(_d22_t08, ["common.yaml", "medical.yaml", "bank_loan.yaml"])
    check("T-08" in (_i22_t08.get("rules") or []) and _k22_t08 == ["common.yaml", "medical.yaml"]
          and [d["file"] for d in _dr22_t08] == ["bank_loan.yaml"],
          f"T-08 正文无类型线索：同域业务包按人工保留，仅剔除错域包（保留 {_k22_t08}）")

    # 非合同 / 文本不足：不做筛选
    _d22_nc = _Doc(filename="通知.pdf", page_count=1, kind="text",
                   lines=[_Line(page=1, text="关于召开年度工作会议的通知：请各部门准时参加。", bold=False)])
    _k22_nc, _dr22_nc, _i22_nc = _cpf22(_d22_nc, ["common.yaml", "bank_loan.yaml"])
    check(_k22_nc == ["common.yaml", "bank_loan.yaml"] and not _dr22_nc and not _i22_nc.get("applied"),
          f"非合同 / 文本不足：内容不足以判断，原样保留不剔除（gate={_i22_nc.get('gate')}）")

    _k22_uk, _dr22_uk, _ = _cpf22(_d22_02, ["custom_pack.yaml"])
    check(_k22_uk == ["custom_pack.yaml"] and not _dr22_uk, "未知要点包文件不拦截（自定义/合成包原样保留）")

    # 管线：过滤 + 元信息重写 + 意见书行 + 全剔除报错 + 可关闭
    _t22_cps3 = load_checkpoints([packs[f] for f in ("common.yaml", "bank_general.yaml", "bank_loan.yaml")], regs)
    _t22_r = _pipeline.run_audit_file(
        _t22_02, _t22_cps3, use_llm=False, doc=_d22_02,
        meta_extra={"packs": "通用条款合规、银行合同通用条款、银行借款合同", "version": "0.3.0、1.0.2、1.1.0"})
    _t22_docx = _DocxDoc21(_io.BytesIO(_t22_r["docx"]))
    _t22_mrows = {r.cells[0].text: r.cells[1].text for r in _t22_docx.tables[0].rows}
    check(_t22_r["summary"]["总要点数"] == 54 and _t22_r["summary"]["不适用"] == 4
          and _t22_r["meta"]["packs"] == "银行合同通用条款、银行借款合同"
          and _t22_r["meta"]["version"] == "1.2.0、1.2.0"
          and [d["file"] for d in _t22_r["packs_filtered"]] == ["common.yaml"],
          "管线 S4-02（common+bank_general+bank_loan）：剔除保险通用包后 54 条（不适用 4），meta 重写为 bank_general+bank_loan")
    check("按内容过滤要点包" in _t22_r["md"] and "不适用保险通用包" in _t22_r["md"]
          and "按内容过滤要点包" in _t22_mrows and "通用条款合规（common.yaml）" in _t22_mrows["按内容过滤要点包"]
          and _t22_mrows["适用要点包"].startswith("银行合同通用条款、银行借款合同"),
          "意见书 Markdown / DOCX 写明“按内容过滤要点包”及原因，适用要点包仅为实际保留包")

    _t22_only_common = load_checkpoints([packs["common.yaml"]], regs)
    _t22_raised = ""
    try:
        _pipeline.run_audit_file(_t22_02, _t22_only_common, use_llm=False, doc=_d22_02)
    except ValueError as exc:
        _t22_raised = str(exc)
    check("均与文件内容不符" in _t22_raised and "通用条款合规" in _t22_raised,
          "所选要点包与内容全部不符（仅 common 审银行合同）→ 抛 ValueError 说明原因，不产出空报告")
    _t22_off = _pipeline.run_audit_file(_t22_02, _t22_only_common, use_llm=False, doc=_d22_02, content_filter=False)
    check(_t22_off["summary"]["总要点数"] == 27 and not _t22_off["packs_filtered"]
          and "packs_dropped" not in _t22_off["meta"],
          "content_filter=False 可关闭筛选（27 条 common 要点原样审查）")

    # 自动选包 = 大模型通读合同内容选包（不再用离线词频匹配/内容过滤决定选包）；无模型时不回退规则
    _d22_auto = load_document(os.path.join(SAMPLE, "violation_cases", "auto",
                                           "01_沪74民终841号_太保车险2020版条款.pdf"))
    _clear_llm()
    _t22_ai = _FakeAI(route={"gate": "合同", "domain": "保险", "packs": ["auto"],
                             "skip_checkpoints": [], "reason": "通读条款为机动车辆保险",
                             "evidence": "本保险条款分为主险、附加险"})
    _t22_cai = _pipeline.classify_loaded(_d22_auto, llm=_t22_ai, ai_select=True)
    _t22_ai_ev = (_t22_cai.evidence or {}).get("ai") or {}
    check(_t22_cai.packs == ["common.yaml", "auto.yaml"] and _t22_cai.source == "llm"
          and _t22_ai_ev.get("ok") and _t22_ai_ev.get("mode") == "fulltext"
          and "content_filter" not in (_t22_cai.evidence or {})
          and "未使用离线词表/词频匹配" in " ".join((_t22_cai.evidence or {}).get("notes") or []),
          f"LLM 通读全文选包：直接采信模型 packs（source=llm），不走离线内容匹配过滤（实际 {_t22_cai.source}/{_t22_cai.packs}）")
    _t22_nollm = _pipeline.classify_loaded(_d22_auto, llm=None, ai_select=True)
    check(_t22_nollm.gate == "存疑" and not _t22_nollm.packs and _t22_nollm.source == "llm"
          and not ((_t22_nollm.evidence or {}).get("ai") or {}).get("ok")
          and any("未回退到离线" in n for n in ((_t22_nollm.evidence or {}).get("notes") or [])),
          "无大模型时自动选包不可用：gate=存疑/空包，不回退离线规则匹配")

    # CLI：打印内容筛选原因 / 全部剔除退出码 2 / --no-content-filter 关闭
    _t22_cli = os.path.join(_t22_tmp, "cli")
    _t22_c1 = _sub22.run([sys.executable, os.path.join(_root22, "tools", "run_cli.py"), _t22_02,
                          "--packs", "common,bank_general,bank_loan", "--no-llm", "--out", _t22_cli],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root22)
    check(_t22_c1.returncode == 1 and "[内容筛选]" in _t22_c1.stdout
          and "通用条款合规（common.yaml）" in _t22_c1.stdout and "总要点 54" in _t22_c1.stdout,
          "CLI --packs 含错域包：打印 [内容筛选] 原因，按 54 条执行（rc=1 为红线不合规门禁）")
    _t22_c2 = _sub22.run([sys.executable, os.path.join(_root22, "tools", "run_cli.py"), _t22_02,
                          "--packs", "common", "--no-llm", "--out", _t22_cli],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root22)
    check(_t22_c2.returncode == 2 and "均与文件内容不符" in (_t22_c2.stdout + _t22_c2.stderr),
          "CLI 所选包全部被内容筛选剔除 → 退出码 2 并说明原因，不产出报告")
    _t22_c3 = _sub22.run([sys.executable, os.path.join(_root22, "tools", "run_cli.py"), _t22_02,
                          "--packs", "common", "--no-llm", "--no-content-filter", "--out", _t22_cli],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root22)
    check(_t22_c3.returncode == 0 and "总要点 27" in _t22_c3.stdout,
          "CLI --no-content-filter 关闭筛选后可审查 27 条（兼容旧行为）")
    _t22_c4 = _sub22.run([sys.executable, os.path.join(_root22, "tools", "run_cli.py"), _t22_02,
                          "--auto-offline", "--no-llm", "--no-force-ocr", "--out", _t22_cli],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root22)
    check(_t22_c4.returncode == 1 and "[离线自动选包]" in _t22_c4.stdout
          and "来源 rule" in _t22_c4.stdout and "总要点 54" in _t22_c4.stdout,
          "CLI --auto-offline：原版离线规则自动选包可用（无模型，S4-02 识别 bank_loan，54 条）")
    _t22_c5 = _sub22.run([sys.executable, os.path.join(_root22, "tools", "run_cli.py"), _t22_02,
                          "--auto", "--auto-offline", "--no-llm", "--out", _t22_cli],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root22)
    check(_t22_c5.returncode == 2 and "只能二选一" in _t22_c5.stdout,
          "CLI --auto 与 --auto-offline 互斥（同时给出报错退出 2）")

    # 界面（AppTest，手动指定模式）：结果卡提示 + 仅错域包时报未完成文件
    from streamlit.testing.v1 import AppTest as _AppTest22
    _at22 = _AppTest22.from_file(os.path.join(_root22, "app.py"), default_timeout=180)
    _at22.run()
    [t for t in _at22.toggle if t.label == "启用语义审查"][0].set_value(False).run()
    _at22.radio(key="doc_channel").set_value("Word 文档通道（DOCX）").run()
    [r for r in _at22.radio if r.label == "选包方式"][0].set_value("手动指定").run()
    [m for m in _at22.multiselect if m.label == "适用要点包"][0].set_value(
        ["common.yaml", "bank_general.yaml", "bank_loan.yaml"]).run()
    [b for b in _at22.button if "DOCX 样例试跑" in b.label][0].click().run()
    _res22 = (_at22.session_state["results_by_channel"].get("docx") or [])
    check(not _at22.exception and _res22 and _res22[0]["summary"]["总要点数"] == 54
          and [d["file"] for d in _res22[0].get("packs_filtered", [])] == ["common.yaml"]
          and any("按文件内容过滤要点包" in c.value and "不适用保险通用包" in c.value for c in _at22.caption),
          "AppTest 手动模式选 common+bank_general+bank_loan 审 S4-02：结果卡提示已按内容剔除保险通用包，结论按 54 条")
    [m for m in _at22.multiselect if m.label == "适用要点包"][0].set_value(["common.yaml"]).run()
    [b for b in _at22.button if "DOCX 样例试跑" in b.label][0].click().run()
    _d22_err = " ".join(df.value.to_string() for df in _at22.dataframe) if _at22.dataframe else ""
    check(not _at22.exception and "均与文件内容不符" in _d22_err,
          "AppTest 仅选错域包：作为“未完成文件”显示原因，界面不崩溃")
finally:
    _shutil22.rmtree(_t22_tmp, ignore_errors=True)

# ============================================================================
print("[用例 23] T6 第四步全链路联调脚本（step4_e2e 离线）：S4-02/S4-03 真值门禁 + 四导出 + 批注")
import shutil as _shutil23
import subprocess as _sub23
import tempfile as _temp23

_root23 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_t23_tmp = _temp23.mkdtemp(prefix="ia_t23_")
try:
    _t23_out = os.path.join(_t23_tmp, "e2e")
    _t23_cp = _sub23.run([sys.executable, os.path.join(_root23, "tools", "step4_e2e.py"),
                          "--mode", "offline", "--only", "S4-02,S4-03", "--out", _t23_out],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root23)
    _t23_files = sorted(os.listdir(_t23_out)) if os.path.isdir(_t23_out) else []
    _t23_exp = sorted([
        "S4-02_个人借款合同_已知问题版_意见书.docx", "S4-02_个人借款合同_已知问题版_意见书.md",
        "S4-02_个人借款合同_已知问题版_台账.csv", "S4-02_个人借款合同_已知问题版_批注版.docx",
        "S4-03_个人借款合同_修复版_意见书.docx", "S4-03_个人借款合同_修复版_意见书.md",
        "S4-03_个人借款合同_修复版_台账.csv", "S4-03_个人借款合同_修复版_批注版.docx",
    ])
    check(_t23_cp.returncode == 0 and "E2E PASS" in _t23_cp.stdout and _t23_files == _t23_exp,
          f"step4_e2e 离线模式：S4-02/S4-03 各四导出落盘（{len(_t23_files)} 个文件），退出码 0")
    check("expected.rule 3/3" in _t23_cp.stdout and "must_not_hit 命中 0/10" in _t23_cp.stdout
          and "[S4-03]" in _t23_cp.stdout and "高/红线问题 []" in _t23_cp.stdout
          and "批注版：33 条批注（可锚定 33，未锚定 0）" in _t23_cp.stdout,
          "step4_e2e 真值门禁：S4-02 expected.rule 3/3 + must_not_hit 0/10；S4-03 高/红线 0；批注 33 条（问题 3 + 需人工确认 30，默认全锚定）")
    _t23_doc = _DocxDoc21(os.path.join(_t23_out, next(
        x for x in _t23_exp if x.startswith("S4-02") and x.endswith("意见书.docx"))))
    check(any(t.rows[0].cells[0].text == "等级" for t in _t23_doc.tables)
          and any("总要点数" in c.text for t in _t23_doc.tables for c in t.rows[0].cells),
          "step4_e2e 产物：S4-02 意见书 DOCX 可回读（含统计表与风险清单表）")
finally:
    _shutil23.rmtree(_t23_tmp, ignore_errors=True)

# ============================================================================
print("[用例 24] P0/P1：疑似缺失治理 + 定义/窗口规则 + LLM 红线降级 + 报告闭环")
from core.loader import Document as _Doc24, Line as _Line24
from core.engine import (
    Context as _Ctx24, evaluate as _eval24, Finding as _Finding24,
    ST_REVIEW as _RV24, ST_PASS as _PS24, ST_NA as _NA24, ST_MISSING as _MS24, ST_FAIL as _FL24,
)
from core.classify import (
    ai_route as _ai_route24, ClassifyResult as _CR24, clear_llm_cache as _clear_llm24,
)
from docx import Document as _Docx24
import io as _io24


def _mk24(fname, texts):
    lines = [_Line24(page=1, text=t, bbox=(10, 10 + 20 * i, 400, 26 + 20 * i),
                     bold=False, size=10.0, font="SimSun", centered=False)
             for i, t in enumerate(texts)]
    return _Doc24(filename=fname, page_count=1, kind="text", lines=lines, page_sizes=[(595.0, 842.0)])


def _ev24(cp, doc):
    return _eval24(cp, _Ctx24(doc, parse_clauses(doc), None, False))


def _cp24(cid, method, level="高", params=None, applies_to=None):
    return {"id": cid, "title": cid, "level": level, "category": "测试", "method": method,
            "params": params or {}, "requirement": "测试要求", "suggestion": "测试建议",
            "basis": [], "applies_to": [] if applies_to is None else applies_to, "_domain": "保险"}


_cps24 = {c["id"]: c for c in load_checkpoints(
    [packs[f] for f in ("common.yaml", "critical_illness.yaml", "medical.yaml", "accident.yaml",
                        "bank_general.yaml", "bank_creditcard.yaml", "life.yaml",
                        "property_liability.yaml")], regs)}

# ---- P0-1 疑似缺失范围/口径治理
_d24_a = _mk24("测试条款.pdf", ["第一条 保险责任", "保险人依照本合同约定承担给付保险金责任。"])
_f24_14 = _ev24(_cps24["GEN-014"], _d24_a)
_f24_17 = _ev24(_cps24["GEN-017"], _d24_a)
check(_f24_14.status == _PS24 and "三十日" in _f24_14.detail and _f24_17.status == _PS24
      and "第二十五条" in _f24_17.detail,
      f"GEN-014/GEN-017 未约定 → 通过（适用法定 30 日核定/60 日先予支付，不计疑似缺失）（实际 {_f24_14.status}/{_f24_17.status}）")
_d24_short = _mk24("短期重疾.pdf", ["本合同的保险期间以保险合同载明的起讫时间为准，最长不超过一年。",
                                   "第一条 保险责任", "被保险人经确诊患有重大疾病的，按约定给付保险金。"])
_r24 = [_ev24(_cps24[c], _d24_short) for c in ("CI-002", "CI-007", "GEN-007")]
_d24_gen9 = _mk24("要素条款.pdf", ["保险责任", "责任免除", "保险期间", "保险费", "保险金申请与给付",
                                   "脚注：本条款所称重大疾病、现金价值等术语的定义见本条款。"])
_f24_gen9 = _ev24(_cps24["GEN-009"], _d24_gen9)
check(all(f.status == _NA24 for f in _r24) and _f24_gen9.status == _PS24,
      f"短期一年期产品：CI-002/CI-007/GEN-007 → 不适用；GEN-009 同义词“定义/脚注”覆盖 → 通过（实际 {[f.status for f in _r24]}/{_f24_gen9.status}）")
_f24_ci001 = _ev24(_cps24["CI-001"], _mk24("等待期未写天数.pdf", ["第一条 等待期", "本合同自生效之日起有等待期，具体以保险合同约定为准。"]))
check(_f24_ci001.status == _RV24 and "未检出明确天数" in _f24_ci001.detail,
      f"CI-001 提及等待期但未写天数 → 需人工确认（不再判疑似缺失）（实际 {_f24_ci001.status}）")
_f24_ci009 = _ev24(_cps24["CI-009"], _mk24("纯重疾.pdf", ["第一条 保险责任", "保险人承担重大疾病保险责任。"]))
check(_f24_ci009.status == _NA24 and "轻度疾病" in _f24_ci009.detail,
      f"CI-009 纯重疾无轻/中症责任 → 不适用（实际 {_f24_ci009.status}）")
_f24_med0 = _ev24(_cps24["MED-001"], _mk24("住院医疗.pdf", ["第一条 保险责任", "被保险人住院治疗，保险人按约定给付医疗保险金。"]))
_f24_med1 = _ev24(_cps24["MED-001"], _mk24("等待期未写天数.pdf", ["本合同设有等待期，具体以保单载明为准。"]))
check(_f24_med0.status == _PS24 and "未设等待期" in _f24_med0.detail and _f24_med1.status == _RV24,
      f"MED-001 无等待期→通过；提及未写天数→需人工确认（实际 {_f24_med0.status}/{_f24_med1.status}）")
_d24_bcc = _mk24("测试银行信用卡领用协议.pdf", ["信用卡领用协议", "年费按年收取，透支利息按日计收，收费项目以公告为准。"])
_f24_bcc = _ev24(_cps24["BCC-004"], _d24_bcc)
_d24_bcc2 = _mk24("测试银行信用卡申请材料.pdf", ["信用卡申请材料", "年费按年收取。"])
_f24_bcc2 = _ev24(_cps24["BCC-004"], _d24_bcc2)
check(_f24_bcc.status == _RV24 and _f24_bcc.scope_gated == "material" and "申请表" in _f24_bcc.detail
      and _f24_bcc2.status == _MS24,
      f"BCC 材料分册门控：仅领用协议→需人工确认（材料分册口径）；文件名含申请材料→不门控仍疑似缺失（实际 {_f24_bcc.status}/{_f24_bcc2.status}）")
_f24_life = _ev24(_cps24["LIFE-001"], _mk24("寿险.pdf", ["第一条 身故保险金", "被保险人身故，受益人按约定领取保险金。"]))
_f24_prop = _ev24(_cps24["PROP-002"], _mk24("财产险.pdf", ["第一条 保险责任", "因火灾造成保险标的损失，保险人赔偿。"]))
check(_f24_life.status == _RV24 and _f24_life.evidence and _f24_prop.status == _RV24 and _f24_prop.evidence,
      f"LIFE-001/PROP-002 条款不载明 → 需人工确认并回填相关锚点（实际 {_f24_life.status}/{_f24_prop.status}，锚点 {len(_f24_life.evidence)}/{len(_f24_prop.evidence)}）")

# ---- P0-2 定义限定/等待期终止/驾驶人/综合息费/密码条款
_d24_def = _mk24("重疾定义.pdf", ["第十条 释义", "脊髓空洞症必须明确诊断并造成永久不可逆的神经系统功能障碍，"
                                  "存在持续至少180天以上的神经系统功能缺失，并须满足下列至少一项条件：（1）延髓麻痹；（2）爪形手，肌力2级或以下。"])
_f24_def = _ev24(_cps24["CI-015"], _d24_def)
_f24_def0 = _ev24(_cps24["CI-015"], _mk24("普通重疾.pdf", [
    "第一条 保险责任", "保险人按照本合同约定的保险金额给付保险金，确诊即按基本保险金额给付；",
    "合同项下其他权利义务依照法律规定和本合同其他条款处理。"]))
check(_f24_def.status == _RV24 and _f24_def.evidence and "疾病定义扫描" in _f24_def.detail
      and "加粗占比" in _f24_def.detail and _f24_def0.status == _PS24,
      f"CI-015 疾病定义限定条件扫描：命中→需人工确认+锚点+加粗占比；无候选→通过（实际 {_f24_def.status}/{_f24_def0.status}）")
_f24_wait = _ev24(_cps24["GEN-025"], _mk24("等待期终止.pdf", ["被保险人在等待期内经确诊患有重大疾病的，保险人不承担保险责任，本合同终止。"]))
_f24_wait0 = _ev24(_cps24["GEN-025"], _mk24("等待期继续有效.pdf", ["等待期内发生保险事故的，保险人不承担保险责任，本合同继续有效。"]))
check(_f24_wait.status == _RV24 and _f24_wait.evidence and _f24_wait0.status == _PS24,
      f"GEN-025 等待期内出险+合同终止 → 需人工确认；仅不承担责任且合同继续有效 → 通过（实际 {_f24_wait.status}/{_f24_wait0.status}）")
_f24_acc = _ev24(_cps24["ACC-013"], _mk24("驾乘意外.pdf", ["被保险人作为驾驶人乘坐或驾驶机动车辆，在行驶过程中或为维护车辆继续运行的临时停放过程中遭受意外伤害。"]))
_f24_acc0 = _ev24(_cps24["ACC-013"], _mk24("普通意外.pdf", ["被保险人遭受意外伤害的，保险人给付保险金。"]))
check(_f24_acc.status == _RV24 and _f24_acc0.status == _PS24,
      f"ACC-013 驾驶人/临时停放限定 → 需人工确认；无此限定 → 通过（不误报缺失）（实际 {_f24_acc.status}/{_f24_acc0.status}）")
_f24_bcc21 = _ev24(_cps24["BCC-021"], _mk24("信用卡协议.pdf", ["透支日利率为万分之五，最低还款额未还部分的5%计收违约金。"]))
_f24_bcc21_0 = _ev24(_cps24["BCC-021"], _mk24("信用卡协议2.pdf", ["透支利率按公告执行。"]))
_f24_bg31 = _ev24(_cps24["BGEN-031"], _mk24("借记卡章程.pdf", ["凡使用密码进行的交易，均视为甲方亲自办理。"]))
_f24_bg31_0 = _ev24(_cps24["BGEN-031"], _mk24("借记卡章程2.pdf", ["持卡人应妥善保管卡片。"]))
check(_f24_bcc21.status == _RV24 and _f24_bcc21_0.status == _PS24
      and _f24_bg31.status == _RV24 and _f24_bg31_0.status == _PS24,
      f"BCC-021 综合息费 / BGEN-031 凭密码视为本人：命中→需人工确认、未命中→通过（实际 {_f24_bcc21.status}/{_f24_bcc21_0.status}/{_f24_bg31.status}/{_f24_bg31_0.status}）")

# ---- P0-3 LLM 红线降级 + 过报敏感要点降级（普通高等级 LLM 不合规仍生效）
class _Judge24:
    enabled = True
    last_error = None

    def __init__(self, res):
        self.res = res

    def judge(self, *a, **k):
        return self.res

    def recheck(self, *a, **k):
        return None

    def find_anchor(self, *a, **k):
        return None

    def review_findings(self, *a, **k):
        return None


_d24_llm = _mk24("重疾测试.pdf", ["第一条 续保", "本产品为一年期短期健康保险，条款约定自动续保方式，未收到不再投保申请即延续有效。"])
_quote24 = "条款约定自动续保方式"
_j24 = _Judge24({"verdict": "不合规", "reason": "短期健康险不得约定自动续保", "evidence": [_quote24]})
_f24_red = get(run_audit(_d24_llm, parse_clauses(_d24_llm),
                         [_cp24("MED-009", "llm", level="红线")], _j24, use_llm=True), "MED-009")
_f24_sup = get(run_audit(_d24_llm, parse_clauses(_d24_llm),
                         [_cp24("CI-003", "llm", level="高")], _j24, use_llm=True), "CI-003")
_f24_high = get(run_audit(_d24_llm, parse_clauses(_d24_llm),
                          [_cp24("TEST-999", "llm", level="高")], _j24, use_llm=True), "TEST-999")
check(_f24_red.status == _RV24 and _f24_red.llm_red_pending and "【红线风险·AI 初判，需人工确认】" in _f24_red.detail
      and _f24_sup.status == _RV24 and _f24_sup.llm_suppressed and "过报敏感" in _f24_sup.detail
      and _f24_high.status == _FL24,
      f"LLM 红线→需人工确认（不直接计红线不合规）；CI-003 过报敏感→需人工确认；普通高等级 LLM 不合规仍生效（实际 {_f24_red.status}/{_f24_sup.status}/{_f24_high.status}）")

# ---- P1 报告闭环：流程留痕清单 / 审查范围 / 版本提示 / AI 预审 CSV 与采纳统计 / 相关条款标注
_f24_rv = _Finding24(cid="GEN-006", title="明确说明义务", level="高", category="条款效力",
                     status=_RV24, method="keyword_present", pack="common", detail="未检出声明条款",
                     requirement="r", suggestion="s")
_f24_rv.ai_advice = {"suggested_status": "通过", "confidence": 0.72, "reason": "已载明明确说明",
                     "quote": "保险人已明确说明", "evidence": {}}
_f24_rv.advice_rejected = True
_f24_rv.evidence = [{"page": 1, "clause": "第一条", "text": "相关条款原文", "bbox": [1, 1, 2, 2], "related": True}]
_f24_ok = _Finding24(cid="GEN-014", title="核定时限", level="高", category="期限条款",
                     status=_PS24, method="numeric", pack="common", detail="通过")
_f24_rel = _Finding24(cid="TEST-REL", title="相关条款示例", level="高", category="测试",
                      status=_FL24, method="llm", pack="common", detail="示例问题")
_f24_rel.evidence = [{"page": 1, "clause": "第一条", "text": "相关条款原文", "bbox": [1, 1, 2, 2], "related": True}]
_d24_rep = _mk24("测试合同2024年修订版.pdf", ["第一条 保险责任", "第二条 责任免除", "审查测试文本"])
_m24 = {"packs": "通用条款合规", "version": "0.4.0", "use_llm": "否"}
_md24 = _report.to_markdown(_d24_rep, [_f24_rv, _f24_ok, _f24_rel], {"总要点数": 2, "不合规": 1, "疑似缺失": 0, "需人工确认": 1, "通过": 1, "不适用": 0}, _m24)
_rows24 = _report.to_rows([_f24_rv])
check("投保 / 签约流程留痕核对清单" in _md24 and "| GEN-006 | 需人工确认 |" in _md24
      and "审查范围：" in _md24 and "版本提示：" in _md24 and "2024年修订版" in _md24
      and "AI 预审建议：通过（置信度 0.72）" in _md24 and "已驳回" in _md24
      and "已驳回 1 条" in _md24 and "（相关条款）" in _md24
      and _rows24[0]["AI预审建议"].startswith("通过") and _rows24[0]["AI建议处理"] == "已驳回"
      and _rows24[0]["锚点说明"] == "相关条款",
      "报告增强：流程留痕清单/审查范围/自动版本提示/AI 预审入 MD 与 CSV（已驳回+采纳统计）/相关条款标注")
_dx24 = _Docx24(_io24.BytesIO(_report.to_docx(
    _d24_rep, [_f24_rv, _f24_ok, _f24_rel],
    {"总要点数": 2, "不合规": 1, "疑似缺失": 0, "需人工确认": 1, "通过": 1, "不适用": 0}, _m24)))
_dx24_meta = {r.cells[0].text: r.cells[1].text for t in _dx24.tables for r in t.rows if len(r.cells) >= 2 and r.cells[0].text in ("审查范围", "版本提示")}
_dx24_txt = "\n".join(p.text for p in _dx24.paragraphs)
check("核对事项" in [c.text for t in _dx24.tables for c in t.rows[0].cells]
      and "审查范围" in _dx24_meta and "版本提示" in _dx24_meta and "2024年修订版" in _dx24_meta.get("版本提示", "")
      and "AI 预审建议共 1 条" in _dx24_txt,
      "意见书 DOCX：元信息含审查范围/版本提示，正文含流程留痕核对表与 AI 预审采纳统计")

# ---- P1-7 AI 选包引文回验放宽：短文档给全文 + 回验以全文为准（落在 3200 字之后也可通过）
_clear_llm24()
_long_lines = ["第一条 保险责任", "本保险条款适用一般医疗保险责任。"] + [
    f"第{i}款 一般说明：本条为填充条款，用于构造超过三千二百字的短文档测试文本。" for i in range(1, 140)]
_quote_late = "第二十条 续保条件：本产品续保需经保险人审核同意。"
_long_lines.append(_quote_late)
_d24_long = _mk24("医疗保险条款.pdf", _long_lines)
_r24_cls = _CR24(domain="保险", gate="合同", business_packs=[], packs=["common.yaml"], primary="",
                 confidence="低", needs_confirm=False, evidence={"zone": "医疗保险条款", "notes": [], "rules": []})
class _Route24:
    enabled = True
    def route_packs(self, system, user):
        return {"gate": "合同", "domain": "保险", "packs": ["medical"], "skip_checkpoints": [],
                "reason": "医疗保险条款", "evidence": "“" + _quote_late + "”"}
_r24_ai = _ai_route24(_d24_long, _r24_cls, _Route24())
check(((_r24_ai.evidence or {}).get("ai") or {}).get("ok") is True and _r24_ai.business_packs == ["medical"]
      and "medical.yaml" in _r24_ai.packs,
      f"AI 选包引文回验放宽：短文档全文入参 + 全文回验，3200 字之后的引文（含引号）可通过（实际 {((_r24_ai.evidence or {}).get('ai') or {}).get('ok')}/{_r24_ai.business_packs}）")


# ===================================================================== 用例 25
print("\n[用例 25] P0/P1 修复：短险非保证续保 / 诉讼时效规则化 / 利益条款门控 / GEN-025 扩展 / GEN-026 等待期显著标识 / 时点提示")
from core.engine import (
    _apply_optional_doc_gate as _gate25, Finding as _Finding25, ST_MISSING as _MS25,
)

# (1) 短险“非保证续保”不再跳过失败 → CI-002 应判不适用
_d25_short = _mk24("一年期医疗险.pdf", [
    "第一条 保险期间", "本合同的保险期间为一年，为非保证续保合同。",
    "第二条 犹豫期", "自您签收本合同之日起10日内为犹豫期，您可申请解除合同。",
])
_f25_short = _ev24(_cps24["CI-002"], _d25_short)
_d25_guar = _mk24("保证续保医疗险.pdf", [
    "第一条 保险期间", "本合同的保险期间为一年，为保证续保合同，续保时费率可调整。",
    "第二条 犹豫期", "自您签收本合同之日起10日内为犹豫期，您可申请解除合同。",
])
_f25_guar = _ev24(_cps24["CI-002"], _d25_guar)
check(_f25_short.status == _NA24 and _f25_guar.status == _FL24,
      f"CI-002 短险：非保证续保→不适用；保证续保→按 15 天判不合规（实际 {_f25_short.status}/{_f25_guar.status}）")

# (2) GEN-018 诉讼时效规则化
_d25_lim2 = _mk24("重疾条款.pdf", ["第X条 保险金请求权诉讼时效为二年，自知道或者应当知道保险事故发生之日起计算。"])
_d25_lim5 = _mk24("寿险条款.pdf", ["第X条 保险金请求权诉讼时效为五年，自知道或者应当知道保险事故发生之日起计算。"])
_d25_lim0 = _mk24("无时效.pdf", ["第X条 保险人按照约定给付保险金。"])
_c25_ctx2 = _Ctx24(_d25_lim2, parse_clauses(_d25_lim2), None, False); _c25_ctx2.doc_tags = {"重疾险"}; _c25_ctx2.doc_domain = "保险"
_c25_ctx5 = _Ctx24(_d25_lim2, parse_clauses(_d25_lim2), None, False); _c25_ctx5.doc_tags = {"寿险"}; _c25_ctx5.doc_domain = "保险"
_f25_lim_h = _eval24(_cps24["GEN-018"], _c25_ctx2)
_f25_lim_l = _eval24(_cps24["GEN-018"], _c25_ctx5)
_f25_lim_5 = _ev24(_cps24["GEN-018"], _d25_lim5)
_f25_lim_0 = _ev24(_cps24["GEN-018"], _d25_lim0)
check(_f25_lim_h.status == _PS24 and _f25_lim_l.status == _FL24 and _f25_lim_5.status == _PS24
      and _f25_lim_0.status == _PS24 and _f25_lim_h.method == "statute_limitation",
      f"GEN-018 规则化：健康险约定2年→通过；寿险约定2年→不合规；约定5年/未约定→通过（实际 {_f25_lim_h.status}/{_f25_lim_l.status}/{_f25_lim_5.status}/{_f25_lim_0.status}）")

# (3) 附加险《利益条款》完整性门控：疑似缺失 → 需人工确认
_d25_yt = _mk24("附加XX重大疾病保险利益条款.pdf", [
    "附加XX重大疾病保险利益条款", "第一条 保险合同构成", "本附加合同由保险单及所附利益条款、个人保险基本条款、现金价值表共同构成。",
    "第二条 重大疾病", "本附加合同所指重大疾病共五十种。",
])
_c25_yt = _Ctx24(_d25_yt, parse_clauses(_d25_yt), None, False)
_f25_yt = _Finding25(cid="GEN-020", title="事故通知", level="中", category="测试", status=_MS25,
                     method="keyword_present", pack="common", detail="未检出必要内容")
_gate25(_c25_yt, [_f25_yt])
_f25_yt2 = _Finding25(cid="GEN-020", title="事故通知", level="中", category="测试", status=_MS25,
                      method="keyword_present", pack="common", detail="未检出必要内容")
_c25_ok = _mk24("主险基本条款.pdf", ["重大疾病保险条款", "犹豫期 15 日", "争议处理：协商不成的向法院起诉。"])
_c25_okctx = _Ctx24(_c25_ok, parse_clauses(_c25_ok), None, False)
_gate25(_c25_okctx, [_f25_yt2])
check(_f25_yt.status == _RV24 and "利益条款" in _f25_yt.detail and _f25_yt.scope_gated == "material_full"
      and _f25_yt2.status == _MS25,
      f"利益条款门控：仅利益条款（缺基本条款）→ 疑似缺失转需人工确认；含犹豫期/争议处理→不门控（实际 {_f25_yt.status}/{_f25_yt2.status}）")

# (4) GEN-025 pattern 扩展：按所交保险费给付 / 合同效力终止
_f25_w1 = _ev24(_cps24["GEN-025"], _mk24("等待期按保费给.pdf", [
    "自本合同生效之日起90日内为等待期，被保险人因疾病确诊重大疾病的，本公司按您所交保险费给付重大疾病保险金，本合同效力终止。"]))
_f25_w2 = _ev24(_cps24["GEN-025"], _mk24("等待期继续有效.pdf", [
    "等待期内发生保险事故的，保险人不承担保险责任，本合同继续有效。"]))
check(_f25_w1.status == _RV24 and _f25_w1.evidence and _f25_w2.status == _PS24,
      f"GEN-025 扩展 pattern：按所交保险费给付+合同效力终止→需人工确认；继续有效→通过（实际 {_f25_w1.status}/{_f25_w2.status}）")

# (5) GEN-026 等待期显著标识
_d25_w_plain = _mk24("等待期未加粗.pdf", ["第一条 保险责任", "保险人承担给付责任。", "2.1 等待期", "自本合同生效之日起90日内为等待期，等待期内发生保险事故的，保险人不承担保险责任。"])
_d25_w_bold = _mk24("等待期加粗.pdf", ["第一条 保险责任", "保险人承担给付责任。", "2.1 等待期", "自本合同生效之日起90日内为等待期，等待期内发生保险事故的，保险人不承担保险责任。"])
for _l in _d25_w_bold.lines:
    if "等待期" in _l.text:
        _l.bold = True
_d25_w_none = _mk24("无等待期.pdf", ["第一条 保险责任", "保险人依照约定承担给付保险金责任。"])
_f25_wp = _ev24(_cps24["GEN-026"], _d25_w_plain)
_f25_wb = _ev24(_cps24["GEN-026"], _d25_w_bold)
_f25_wn = _ev24(_cps24["GEN-026"], _d25_w_none)
check(_f25_wp.status == _FL24 and _f25_wb.status == _PS24 and _f25_wn.status == _NA24,
      f"GEN-026 等待期显著标识：未加粗→不合规；标题/正文加粗→通过；无等待期条款→不适用（实际 {_f25_wp.status}/{_f25_wb.status}/{_f25_wn.status}）")

# (6) 新旧规时点：2015 年备案条款犹豫期 10 日 → 不直接判不合规，转需人工确认
_d25_old = _mk24("某重疾保险条款.pdf", [
    "某某保险〔2015〕疾病保险 001 号", "第一条 保险责任", "保险人承担给付保险金责任。",
    "第二条 犹豫期", "自您签收本合同之日起10日内为犹豫期。",
])
_f25_old = _ev24(_cps24["CI-002"], _d25_old)
_d25_new = _mk24("某重疾保险条款2023.pdf", [
    "某某保险〔2023〕疾病保险 001 号", "第一条 保险责任", "保险人承担给付保险金责任。",
    "第二条 犹豫期", "自您签收本合同之日起10日内为犹豫期。",
])
_f25_new = _ev24(_cps24["CI-002"], _d25_new)
check(_f25_old.status == _RV24 and "时点提示" in _f25_old.detail and _f25_new.status == _FL24,
      f"新旧规时点：〔2015〕条款犹豫期10日→需人工确认（时点提示）；〔2023〕→仍判不合规（实际 {_f25_old.status}/{_f25_new.status}）")

# (7) CI-015 代表候选列出前 5 处
_d25_def = _mk24("定义扫描.pdf", [
    "第一条 重大疾病定义",
] + [f"病种{i}：指被保险人达到下列状态，须满足下列至少一项条件：（1）持续至少180天后仍无法恢复；（2）本公司认可的医院确诊。（符合ICD-10分类）" for i in range(1, 7)])
_f25_def = _ev24(_cps24["CI-015"], _d25_def)
check(_f25_def.status == _RV24 and "代表候选（按评分列出前" in _f25_def.detail and "共检出" in _f25_def.detail,
      f"CI-015 定义扫描：代表候选按评分列出前 5 处（实际 detail 含={'代表候选（按评分列出前' in _f25_def.detail}）")


print("[用例 26] 要点包补充细化（新增 7 条 + 合并去重 3 组 + CIVIL-677）")
_t26_all = load_checkpoints([packs[f] for f in packs], regs)
_t26_byid = {c["id"]: c for c in _t26_all}
_t26_new = ("GEN-027", "MED-018", "AUTO-011", "AUTO-012", "PROP-014", "BLOAN-022", "BGEN-032")
_t26_gone = ("ACC-001", "AUTO-010", "PROP-009")
check(len(_t26_all) == 217 and all(c in _t26_byid for c in _t26_new)
      and not any(c in _t26_byid for c in _t26_gone),
      f"要点包 217 条：新增 7 条存在、合并去重 3 条已移除（实际 {len(_t26_all)}）")
check(all(_t26_byid[c]["basis"] for c in _t26_new if c != "AUTO-012")
      and "CIVIL-677" in [b["id"] for b in _t26_byid["BLOAN-022"]["_basis"]]
      and "CIVIL-677" in regs and bool(getattr(regs["CIVIL-677"], "verified", False)),
      "新要点 basis 可解析；CIVIL-677（民法典第六百七十七条）已入法规库并标记 verified")
_pm26 = {p["file"]: p for p in list_packs()}
check((_pm26["common.yaml"]["version"], _pm26["accident.yaml"]["version"], _pm26["auto.yaml"]["version"],
       _pm26["medical.yaml"]["version"], _pm26["property_liability.yaml"]["version"],
       _pm26["bank_general.yaml"]["version"], _pm26["bank_loan.yaml"]["version"])
      == ("0.5.0", "0.5.0", "0.3.0", "0.4.0", "0.4.0", "1.2.0", "1.2.0"),
      "本轮改动的 7 个要点包版本号已递增（common/accident 0.5.0、auto 0.3.0、medical/property 0.4.0、bank_general/bank_loan 1.2.0）")
check("复效" in _t26_byid["GEN-027"]["params"]["ask"] and "2 年" in _t26_byid["GEN-027"]["params"]["ask"]
      and "保证续保" in _t26_byid["MED-018"]["params"]["ask"]
      and "提前还款" in _t26_byid["BLOAN-022"]["params"]["ask"]
      and "冻结" in _t26_byid["BGEN-032"]["params"]["ask"]
      and "受让人" in _t26_byid["PROP-014"]["params"]["ask"]
      and "保险价值" in _t26_byid["AUTO-011"]["params"]["ask"]
      and "危险程度" in _t26_byid["AUTO-012"]["params"]["ask"],
      "新增 7 条要点的判定任务覆盖各自核心审查点")
check("变体" in _t26_byid["ACC-006"]["title"] and "逃逸" in _t26_byid["AUTO-004"]["params"]["ask"]
      and "违法" in _t26_byid["AUTO-004"]["params"]["ask"]
      and "直接向第三者" in _t26_byid["PROP-004"]["params"]["ask"]
      and "损失补偿" in _t26_byid["PROP-003"]["title"],
      "去重合并后：ACC-006/AUTO-004/PROP-004 覆盖被合并条目的审查点，PROP-003 收窄为损失补偿/定值保险/超额赔付")
# 新增 LLM 要点走通“逐字引文 → 结论”链路（测试桩）
class _L26:
    enabled = True
    last_error = None
    def judge(self, cp, context, doc_name):
        for ln in context.splitlines():
            if "提前还款" in ln:
                v = "不合规" if ("不予受理" in ln or "不得提前" in ln) else "合规"
                return {"verdict": v, "reason": "测试桩按原文判定", "evidence": [ln.strip()], "suggestion": ""}
        return {"verdict": "需人工确认", "reason": "无匹配", "evidence": [], "suggestion": ""}
_t26_dok = _mk24("借款合同.pdf", ["借款合同", "第七条 借款人提前还款的，应提前三十日书面申请，并按提前还款金额的百分之一支付补偿金；利息按实际借款期间计算。"])
_t26_dbad = _mk24("借款合同.pdf", ["借款合同", "第七条 借款人不得提前还款，提前还款的申请一律不予受理。"])
_f26_ok = _eval24(_t26_byid["BLOAN-022"], _Ctx24(_t26_dok, parse_clauses(_t26_dok), _L26(), True))
_f26_bad = _eval24(_t26_byid["BLOAN-022"], _Ctx24(_t26_dbad, parse_clauses(_t26_dbad), _L26(), True))
check(_f26_ok.status == _PS24 and _f26_bad.status == _FL24 and _f26_bad.evidence,
      f"BLOAN-022 经 LLM 判定：允许提前还款→通过；一律不予受理→不合规并锚定原文（实际 {_f26_ok.status}/{_f26_bad.status}）")


print("[用例 27] 要点包治理（维护/审批/版本/历史）+ 要点提炼 + 意见匹配与批注回写")
import shutil as _shutil27
import tempfile as _temp27
import csv as _csv27
import io as _io27
import subprocess as _sub27
from core import pack_admin as _pa27
from core import checkpoint_ai as _ca27
from core import opinion_match as _om27
from core.annotate_docx import read_comments as _rc27

_root27 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_tmp27 = _temp27.mkdtemp(prefix="ia_t27_")
try:
    # ---- (1) 治理：基线/草稿/校验/提交/驳回/审批/历史/回滚
    import core.registry as _reg27
    _saved = (_pa27.PACK_DIR, _pa27.DRAFT_DIR, _pa27.HIST_DIR, _pa27.GOV_PATH, _reg27.PACK_DIR)
    _cpdir = os.path.join(_tmp27, "checkpoints")
    os.makedirs(_cpdir)
    for _fn in ("common.yaml", "accident.yaml"):
        _shutil27.copyfile(os.path.join(_root27, "data", "checkpoints", _fn), os.path.join(_cpdir, _fn))
    _pa27.PACK_DIR = _cpdir
    _reg27.PACK_DIR = _cpdir
    _pa27.DRAFT_DIR = os.path.join(_tmp27, "drafts")
    _pa27.HIST_DIR = os.path.join(_tmp27, "history")
    _pa27.GOV_PATH = os.path.join(_tmp27, "gov.yaml")
    _gov27 = _pa27.ensure_gov(regs)
    check(set(_gov27["packs"].keys()) == {"common.yaml", "accident.yaml"}
          and _pa27.pack_state("accident.yaml")["status"] == "已发布"
          and len(_pa27.history("accident.yaml")) == 1
          and os.path.exists(_pa27.history_path("accident.yaml", "0.5.0")),
          "治理基线：自动为 2 个包建立已发布基线并归档版本快照")
    _acc0 = _pa27.current_text("accident.yaml")
    try:
        _pa27.save_draft("accident.yaml", _acc0.replace("method: llm", "method: bad_method", 1), "测试员", "非法方法")
        _bad27 = ""
    except _pa27.PackValidationError as _e27:
        _bad27 = str(_e27)
    check("method 非法" in _bad27, f"非法草稿被拒绝保存（实际：{_bad27[:40]}）")
    _block27 = ("  - id: ACC-014\n    title: 测试新增要点\n    level: 中\n    category: 测试\n"
                "    method: llm\n    params:\n      ask: 测试判定任务\n      retrieve: [测试]\n"
                "    requirement: 测试标准要求\n    suggestion: 测试修改建议\n"
                "    basis: [SALE-13]\n    applies_to: [意外险]\n")
    _d27 = _pa27.append_to_draft("accident.yaml", _block27, actor="测试员", note="新增测试要点", regs=regs)
    check(_d27["version"] == "0.6.0" and _d27["status"] == "草稿"
          and "ACC-014" in _pa27.draft_text("accident.yaml")
          and "ACC-014" not in _pa27.current_text("accident.yaml"),
          "保存草稿：自动升版 0.5.0→0.6.0，草稿含新要点，生效文件不变")
    _pa27.submit_draft("accident.yaml", "测试员", "请审批", regs=regs)
    _empty_rej27 = ""
    try:
        _pa27.reject_draft("accident.yaml", "审批人", "   ")
    except ValueError as _e27:
        _empty_rej27 = str(_e27)
    _pa27.reject_draft("accident.yaml", "审批人", "描述需补充")
    check("驳回必须填写审批意见" in _empty_rej27
          and _pa27.pack_state("accident.yaml")["status"] == "已驳回"
          and "ACC-014" not in _pa27.current_text("accident.yaml"),
          "审批驳回：必须填写意见；驳回后草稿保留、生效版本不变")
    _pa27.submit_draft("accident.yaml", "测试员", "已补充", regs=regs)
    _res27 = _pa27.approve_draft("accident.yaml", reviewer="测试审批人", comment="同意发布", regs=regs)
    _hist27 = _pa27.history("accident.yaml")
    _appr27 = _pa27.approvals("accident.yaml")
    check(_res27["version"] == "0.6.0" and _res27["count"] == 13
          and "ACC-014" in _pa27.current_text("accident.yaml")
          and [h["version"] for h in _hist27] == ["0.5.0", "0.6.0"]
          and _appr27[-1]["status"] == "已通过" and _appr27[-1]["reviewer"] == "测试审批人",
          "审批通过并发布：生效文件更新为 v0.6.0（13 条），旧版归档，历史/审批记录完整")
    _diff27 = _pa27.summarize_diff(_pa27.get_history_text("accident.yaml", "0.5.0"), _pa27.current_text("accident.yaml"))
    check(_diff27["old_count"] == 12 and _diff27["new_count"] == 13
          and [x["id"] for x in _diff27["added"]] == ["ACC-014"] and not _diff27["removed"],
          "历史版本对比：v0.5.0 → 当前 识别新增 ACC-014（12→13 条）")
    _rb27 = _pa27.rollback_to("accident.yaml", "0.5.0", actor="测试员", note="回退测试", regs=regs)
    check(_rb27["version"] == "0.7.0" and "回滚至 v0.5.0" in _rb27["note"]
          and "ACC-014" not in (_pa27.draft_text("accident.yaml") or ""),
          "回滚：从历史 v0.5.0 生成新草稿 v0.7.0（需审批后生效）")
    _pa27.discard_draft("accident.yaml")
    check(_pa27.draft_text("accident.yaml") is None and _pa27.pack_state("accident.yaml")["status"] == "已发布",
          "放弃草稿后状态复位为已发布，生效版本仍为 v0.6.0")

    # ---- (2) 要点提炼：模型草案校验 + 追加草稿
    _src27 = "保险公司应当对免除保险人责任的条款作出足以引起投保人注意的提示，并作出明确说明；未作提示或者明确说明的，该条款不产生效力。"
    class _FakeExtract27:
        enabled = True
        last_error = None
        def identity(self): return "fake-extract"
        def extract_checkpoints(self, system, user, source):
            return {"checkpoints": [
                {"title": "免责条款是否显著提示并明确说明", "level": "高", "category": "条款效力", "method": "llm",
                 "params": {"ask": "核对免责条款是否显著提示并明确说明", "retrieve": ["责任免除", "提示", "明确说明"]},
                 "requirement": "保险法第十七条第二款要求对免责条款提示并明确说明。",
                 "suggestion": "对免责条款加粗提示并在投保单中明确说明、留存签章记录。",
                 "basis": ["LAW-INS-17"], "applies_to": ["通用"],
                 "evidence": ["对免除保险人责任的条款作出足以引起投保人注意的提示"], "rationale": "对齐提示说明义务"},
                {"title": "编造引文要点", "level": "高", "category": "x", "method": "llm", "params": {"ask": "x"},
                 "requirement": "r", "suggestion": "s", "basis": ["LAW-INS-17"], "applies_to": ["通用"],
                 "evidence": ["原文中不存在的句子"], "rationale": ""},
            ]}
    _ex27 = _ca27.extract_checkpoints(_FakeExtract27(), _src27, ["LAW-INS-17"], "common.yaml", regs, max_items=2)
    _yml27 = _ca27.render_draft_yaml(_ex27["drafts"])
    _d27b = _pa27.append_to_draft("common.yaml", _yml27, actor="AI提炼", note="提炼测试", regs=regs)
    check(len(_ex27["drafts"]) == 1 and _ex27["drafts"][0]["id"] == "GEN-028"
          and _ex27["drafts"][0]["basis"] == ["LAW-INS-17"]
          and _ex27["rejected"] and "引文未能逐字回验" in _ex27["rejected"][0]["reason"]
          and "GEN-028" in (_pa27.draft_text("common.yaml") or "") and _d27b["version"] == "0.6.0",
          "要点提炼：合法草案编号 GEN-028 并入草稿通过校验；编造引文草案被拒绝")
    _pa27.discard_draft("common.yaml")
finally:
    _pa27.PACK_DIR, _pa27.DRAFT_DIR, _pa27.HIST_DIR, _pa27.GOV_PATH, _reg27.PACK_DIR = _saved

# ---- (3) 意见匹配 + 批注回写
_d27m = _mk24("借款合同.pdf", [
    "第四条 借款利率按贷款市场报价利率加收计算，罚息利率为借款利率上浮50%。",
    "第七条 借款人申请提前还款，应符合贷款人相关条件，并支付提前还款补偿金。",
    "第十条 贷款人有权向借款人及其亲友催收欠款。",
])
_ms27 = _om27.match_opinions(["罚息利率上浮50%过高，应说明计算方式", "提前还款条件与补偿金约定不明确",
                              "催收条款约定向亲友催收不合规", "这条意见和合同完全无关"], _d27m)
_fd27 = _om27.findings_from_matches(_ms27)
check([m["matched"] for m in _ms27] == [True, True, True, False]
      and "第四条" in _ms27[0]["clause"] and "提前还款" in _ms27[1]["snippet"]
      and "亲友催收" in _ms27[2]["snippet"] and _ms27[3]["reason"]
      and [f.cid for f in _fd27] == ["OP-01", "OP-02", "OP-03"]
      and all(f.status == _RV24 and f.evidence for f in _fd27),
      "意见匹配：3 条命中对应条款/原文行、无关意见不误配；转 Finding 带锚点（OP-01..03）")
_s402_27 = os.path.join(_root27, "data", "samples", "step4", "docx", "S4-02_个人借款合同_已知问题版.docx")
_ms27b = _om27.match_opinions(["催收条款约定向借款人的亲友催收欠款", "默认勾选方式订立合同", "直接扣划客户账户资金未授权"], path=_s402_27)
_ann27 = _om27.annotate_matched(_s402_27, _ms27b)
_cm27 = _rc27(_ann27["data"])
check(all(m["matched"] for m in _ms27b) and _ann27["kind"] == "docx" and _ann27["n"] == 3
      and len(_cm27) == 3 and any("外部意见" in c["text"] for c in _cm27),
      "批注回写：S4-02 DOCX 3 条外部意见全部匹配并写入 3 条标准 Word 批注")

# ---- (4) 交付物清单导出 + 治理 CLI + 界面渲染
_out27 = os.path.join(_tmp27, "交付物.csv")
_cp27 = _sub27.run([sys.executable, os.path.join(_root27, "tools", "export_deliverables.py"), "--out", _out27],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root27)
_rows27 = list(_csv27.DictReader(_io27.open(_out27, encoding="utf-8-sig"))) if os.path.exists(_out27) else []
_need27 = ("审查要点", "标准要求", "审查方法", "修改建议", "依据", "风险等级")
check(_cp27.returncode == 0 and len(_rows27) == 217
      and all(all(str(r.get(k, "")).strip() for k in _need27) for r in _rows27),
      "交付物清单 CSV：217 条要点六项必填字段（要点/标准要求/方法/修改建议/依据/风险等级）无空缺")
_cp27b = _sub27.run([sys.executable, os.path.join(_root27, "tools", "pack_admin_cli.py"), "list"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=_root27)
check(_cp27b.returncode == 0 and "common.yaml" in _cp27b.stdout and "已发布" in _cp27b.stdout,
      "治理 CLI（pack_admin_cli.py list）：列出 12 包治理状态")
from streamlit.testing.v1 import AppTest as _AT27
_at27 = _AT27.from_file(os.path.join(_root27, "app.py"), default_timeout=240)
_at27.run()
_tl27 = [t.label for t in _at27.tabs]
check(not _at27.exception and all(x in _tl27 for x in ("要点包", "意见匹配", "维护与审批", "版本历史", "AI 要点提炼")),
      f"界面新增页签渲染无异常（页签：{_tl27[:8]}…）")
_shutil27.rmtree(_tmp27, ignore_errors=True)

# ============================================================ 用例 28：强制 OCR + 条款识别逐行 LLM
print()
print("[用例 28] 强制 OCR（电子 PDF 全页 OCR + 字层样式回填）与条款识别逐行 LLM（每行模型标签/补问/规则兜底）")
from tools.mock_openai_server import start_mock_server as _sm28
from core.llm import LLMClient as _LLM28
from core.loader import Document as _Doc28, Line as _Line28, load_document as _ld28
from core.clause import parse_clauses as _pc28
from core import pipeline as _pl28

_s28_pdf = os.path.join(SAMPLE, "sample_medical_compliant.pdf")
_d28_auto = _ld28(_s28_pdf)
_d28_ocr = _ld28(_s28_pdf, dpi=150, force_ocr=True)
_b28_auto = sum(1 for l in _d28_auto.lines if l.bold)
_b28_ocr = sum(1 for l in _d28_ocr.lines if l.bold)
check(_d28_ocr.used_ocr and _d28_ocr.forced_ocr and _d28_ocr.ocr_pages == _d28_ocr.page_count
      and _d28_ocr.ocr_style_pages == _d28_ocr.page_count and _b28_ocr == _b28_auto and _b28_ocr > 0
      and any("强制 OCR" in n for n in _d28_ocr.notes),
      f"强制 OCR：电子 PDF 逐页 OCR（{_d28_ocr.ocr_pages} 页），字层样式回填 {_d28_ocr.ocr_style_pages} 页、"
      f"加粗 {_b28_ocr}/{_b28_auto} 与读字层一致，解析说明注明强制 OCR")

_s28_h = _sm28(0)
try:
    _s28_llm = _LLM28.from_config({
        "providers": [{"name": "mock", "base_url": _s28_h.base_url, "model": "mock-clause",
                       "api_key": "key-123456", "timeout": 8, "max_ctx": 8192,
                       "compat": {"json_mode": "auto"}}],
        "active": "mock", "retry": {"max": 1, "backoff_sec": 0.01}, "cache": {"enabled": False},
    })
    _s28_docx = os.path.join(SAMPLE, "step4", "docx", "S4-02_个人借款合同_已知问题版.docx")
    _d28_r = _ld28(_s28_docx)
    _c28_rule = _pc28(_d28_r)
    _d28_l = _ld28(_s28_docx)
    _c28_llm = _pc28(_d28_l, llm=_s28_llm, llm_every_line=True)
    _ci28 = _d28_l.clause_info
    check(_ci28.get("mode") == "llm_every_line" and _ci28.get("lines", 0) > 100
          and _ci28.get("llm_labeled") == _ci28.get("lines") and _ci28.get("fallback_lines") == 0
          and not _ci28.get("fallback_to_rules") and len(_c28_llm) == len(_c28_rule) == 17
          and [c.label for c in _c28_llm] == [c.label for c in _c28_rule],
          f"逐行 LLM 条款识别：{_ci28.get('lines')} 行全部获模型标签（{_ci28.get('calls')} 次批调用），"
          f"切分 {len(_c28_llm)} 条与规则一致")
    _st28 = _s28_h.stats()
    check(_st28.get("by_task", {}).get("clause_line", 0) >= 1
          and _pl28.run_audit_file(
              _s28_docx, [], name="S4-02.docx", llm=_s28_llm, use_llm=True,
              doc=_ld28(_s28_docx), content_filter=False, clause_llm=True)["meta"].get("clause_llm", "").startswith("LLM 逐行判定"),
          "管线 run_audit_file：条款识别统计写入 meta.clause_llm（意见书/结果卡可展示）")

    class _DeadLLM28:
        enabled = True
        last_error = "mock 模型不可用"

        def classify_clause_lines(self, system, user, ids):
            return None

    _d28_dead = _Doc28(filename="dead.docx", page_count=1, kind="docx", lines=[
        _Line28(page=0, text="第一条 保险责任", para_idx=0),
        _Line28(page=0, text="本公司承担下列保险责任。", para_idx=1),
        _Line28(page=0, text="第二条 责任免除", para_idx=2),
        _Line28(page=0, text="下列情形不承担责任。", para_idx=3),
    ])
    _c28_dead = _pc28(_d28_dead, llm=_DeadLLM28(), llm_every_line=True)
    _ci28d = _d28_dead.clause_info
    check(_ci28d.get("fallback_to_rules") and _ci28d.get("fallback_lines") == _ci28d.get("lines") == 4
          and len(_c28_dead) == 2 and any("回退规则切分" in n for n in _d28_dead.notes),
          "LLM 不可用/失败：逐行规则兜底（rule_fallback），整份回退规则切分并写解析说明")
finally:
    _s28_h.stop()

# ============================================================ 用例 29：providers 不可用时界面 Key 兜底与诊断
print()
print("[用例 29] 模型配置诊断：llm.providers 无可用端点 → 界面 API Key 兜底 / 列出各 provider 缺项")
from core.llm import LLMClient as _LLM29, provider_problems as _pp29

_cfg_badprov29 = {
    "enabled": True,
    "active": "bank_llm",
    "providers": [{"name": "bank_llm", "base_url": "http://10.0.0.9:8000/v1",
                   "model": "<接口人给的模型名>", "api_key_env": "BANK_LLM_KEY_NOT_SET_29"}],
}
_c29, _i29 = _LLM29.from_ui_or_providers(_cfg_badprov29, api_key="sk-ui-key",
                                          base_url="https://api.deepseek.com", model="deepseek-chat")
check(_c29 is not None and _c29.enabled and _i29.get("mode") == "ui_fallback" and _i29.get("fallback")
      and _c29.api_key == "sk-ui-key" and _c29.model == "deepseek-chat"
      and "bank_llm" in (_i29.get("diag") or "") and "兜底" in (_i29.get("diag") or ""),
      "providers 无可用端点 + 界面填 Key → 单段兜底生效（mode=ui_fallback），诊断说明原因")

_n29, _i29n = _LLM29.from_ui_or_providers(_cfg_badprov29, api_key="", base_url="", model="")
check(_n29 is None and not _i29n.get("fallback") and _i29n.get("problems")
      and any("bank_llm" in x for x in _i29n["problems"])
      and "不会生效" in (_i29n.get("diag") or ""),
      f"providers 无可用端点 + 界面未填 Key → 返回 None，诊断列明缺项并提示界面 Key 不生效（{_i29n.get('problems')}）")

_cfg_goodprov29 = {"enabled": True, "providers": [
    {"name": "p1", "base_url": "https://api.example.com", "model": "m1", "api_key": "sk-provider"}]}
_p29, _i29p = _LLM29.from_ui_or_providers(_cfg_goodprov29, api_key="sk-ui-key",
                                          base_url="https://api.deepseek.com", model="deepseek-chat")
check(_p29 is not None and _p29.enabled and _i29p.get("mode") == "providers" and not _i29p.get("fallback")
      and _p29.api_key == "sk-provider" and not _i29p.get("diag"),
      "providers 有可用端点时仍以 providers 为准（界面 Key 不覆盖，无兜底提示）")

_s29, _i29s = _LLM29.from_ui_or_providers({"enabled": True}, api_key="sk-ui",
                                          base_url="https://api.deepseek.com", model="deepseek-chat")
_n29s, _i29ns = _LLM29.from_ui_or_providers({"enabled": True}, api_key="",
                                            base_url="https://api.deepseek.com", model="deepseek-chat")
check(_s29 is not None and _i29s.get("mode") == "single" and _n29s is None and not _i29ns.get("diag"),
      "无 providers 时沿用界面单段字段（原行为）；未填 Key 返回 None（不产生 providers 诊断噪声）")

print()
if fails:
    print(f"自测失败 {len(fails)} 项：")
    for f in fails:
        print("  -", f)
    raise SystemExit(1)
print("全部自测通过。")
