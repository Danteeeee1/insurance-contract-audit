"""报告输出：审查台账（CSV）、预审意见书（Markdown / DOCX）与导出文件名规范。"""
from __future__ import annotations

import csv
import io
import os
import re
from datetime import datetime
from typing import Dict, List

from .engine import Finding


_INVALID_FN = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_stem(name: str) -> str:
    """导出文件名主名：去目录与扩展名，替换文件系统非法字符，压缩空白并去掉首尾点/下划线。"""
    raw = str(name or "").replace("\\", "/").strip()
    stem = os.path.splitext(os.path.basename(raw))[0]
    stem = _INVALID_FN.sub("_", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" ._")
    return stem or "合同"


def export_names(name: str) -> Dict[str, str]:
    """四导出一致的文件名规范（同一主名 + 固定后缀）。

    主名 = 原件文件名去扩展名（清理非法字符）；四件套：
    `<主名>_意见书.docx`、`<主名>_意见书.md`、`<主名>_台账.csv`、`<主名>_批注版.docx|pdf`。
    """
    stem = safe_stem(name)
    return {
        "opinion_docx": f"{stem}_意见书.docx",
        "opinion_md": f"{stem}_意见书.md",
        "ledger_csv": f"{stem}_台账.csv",
        "annotated_docx": f"{stem}_批注版.docx",
        "annotated_pdf": f"{stem}_批注版.pdf",
    }


def evidence_loc(e: dict) -> str:
    """证据定位说明：PDF=第N页；DOCX=段落 P（表格内段落附 tbl:表序:行:列）；再拼条款标签。"""
    if e.get("page"):
        base = f"第{e['page']}页"
    elif e.get("para_idx") is not None:
        base = f"段落 {e['para_idx']}"
        if e.get("block"):
            base += f"（{e['block']}）"
    else:
        base = ""
    if e.get("clause"):
        base = f"{base}·{e['clause']}" if base else str(e["clause"])
    return base


def doc_type_label(doc) -> str:
    """文件形态说明（PDF / 扫描件 / 图片 / DOCX）。"""
    kind = getattr(doc, "kind", "text")
    if kind == "docx":
        return (f"Word 文档（DOCX），段落 {getattr(doc, 'para_count', 0)} 个、"
                f"表格内段落 {getattr(doc, 'table_cells', 0)} 个")
    if kind == "image":
        return "图片（本地 OCR）"
    if getattr(doc, "forced_ocr", False):
        _sty = (f"，原文本层样式回填 {getattr(doc, 'ocr_style_pages', 0)} 页"
                if getattr(doc, "ocr_style_pages", 0) else "")
        return f"强制 OCR（本地逐页扫描），识别页数 {doc.ocr_pages}{_sty}"
    if doc.used_ocr:
        return f"扫描件（本地 OCR），识别页数 {doc.ocr_pages}"
    return "电子文本 PDF"


_VERSION_PATS = (
    r"20\d{2}\s*年\s*(?:\d{1,2}\s*月)?\s*(?:修订版|修订|版)",
    r"20\d{2}\s*年版",
    r"ABC\s*[（(]20\d{2}[）)]\s*\d+-\d+",
)

# 条款文本之外需调取流程留痕核对的要点（P1-4）
PROCESS_CHECKS = (
    ("GEN-006", "投保单/投保提示书签章与抄录",
     "调取投保单签章页、投保提示书、投保人抄录声明、回执/签收记录，核对是否已就保险责任、责任免除等履行明确说明义务。"),
    ("GEN-001", "免责条款显著提示与说明留痕",
     "核对条款送达版本是否以加粗/底纹/字体等显著标识免责条款，并留存单独提示、勾选或双录/线上单独确认记录。"),
    ("GEN-024", "重大利害关系条款提示说明",
     "调取双录/销售页面/投保提示书，核对等待期、犹豫期、退保损失、费用扣除、续保等条款是否突出提示并说明。"),
    ("CI-015", "疾病定义与限定条件提示说明",
     "核对投保时是否向投保人提供疾病定义全文（含 ICD-10 等分类标准）并以常人能理解的方式解释说明、留存签章或双录。"),
    ("GEN-025", "等待期出险处理条款提示说明",
     "核对等待期及出险处理（拒赔/终止合同/退费）条款是否显著提示并明确说明，留存投保人确认记录。"),
    ("ACC-013", "驾驶人/临时停放等范围限定提示说明",
     "核对释义、免责条款及销售页面是否对驾驶人/乘坐人/临时停放等限定作显著提示与明确说明。"),
    ("BGEN-001", "格式条款提示与说明义务",
     "调取签约面签/双录记录、格式条款提示说明确认页及合同签章页，确认已履行提示说明义务。"),
    ("BGEN-031", "密码/凭证交易风险条款提示说明",
     "核对密码交易“视为本人”、挂失与盗刷责任条款是否显著提示，并留存签约说明/确认记录。"),
    ("BCC-021", "综合息费展示与客户确认",
     "核对领用协议、对账单、业务办理页面是否展示透支利率、违约金、分期手续费及合计年化成本，并留存客户确认。"),
)
PROCESS_GENERIC = ("通用", "签约/投保流程留痕",
                   "投保单/合同签章页、投保提示书、免责条款单独提示与说明记录、双录或线上告知留痕、回执/签收记录。")
SCOPE_TEXT = ("仅所提供条款/合同正文文本；未包含特别约定、批单、投保单、保单附页等补充材料"
              "（如有，请一并提供；特别约定/批单内容可能优先并改变结论）。")


def version_hint(doc, meta: Dict[str, str] = None) -> str:
    """版本提示：优先用调用方传入的 version_note，否则从文件名/文首自动识别版本标识。"""
    meta = meta or {}
    note = str(meta.get("version_note") or meta.get("version_hint") or "").strip()
    if note:
        return note if ("版本" in note or "年度" in note) else f"条款版本说明：{note}"
    head = str(getattr(doc, "filename", "") or "") + "\n" + "\n".join(
        str(getattr(l, "text", "") or "") for l in list(getattr(doc, "lines", None) or [])[:20])
    found: List[str] = []
    seen: set = set()
    for pat in _VERSION_PATS:
        for m in re.finditer(pat, head):
            t = re.sub(r"\s+", " ", m.group(0).strip())
            k = re.sub(r"\s+", "", t)
            if t and k not in seen:
                seen.add(k)
                found.append(t)
    if not found:
        return ""
    return ("文件标注版本：" + "、".join(found[:2]) +
            "（自动识别自文件名/文首）；若与案涉保单/合同签署年度版本不一致，请以签署时适用的条款版本为准。")


def advice_fields(f: Finding):
    """(建议+置信度, 理由, 引文, 处理状态)。无 AI 预审建议返回四个空串。"""
    adv = getattr(f, "ai_advice", None) or {}
    sug0 = str(adv.get("suggested_status") or "").strip()
    if not sug0:
        return "", "", "", ""
    try:
        conf = float(adv.get("confidence", 0) or 0)
    except Exception:
        conf = 0.0
    state = ("已采纳" if getattr(f, "advice_applied", False)
             else ("已驳回" if getattr(f, "advice_rejected", False) else "待评估"))
    return (f"{sug0}（置信度 {conf:.2f}）", str(adv.get("reason") or ""),
            str(adv.get("quote") or ""), state)


def advice_text(f: Finding) -> str:
    """意见书/界面展示用的一行 AI 预审说明。"""
    adv = getattr(f, "ai_advice", None) or {}
    sug0 = str(adv.get("suggested_status") or "").strip()
    if not sug0:
        return ""
    sug, reason, _quote, state = advice_fields(f)
    if getattr(f, "advice_applied", False):
        return f"已采纳 AI 建议：{sug}"
    base = f"AI 预审建议：{sug}" + (f"｜{reason}" if reason else "")
    if state == "已驳回":
        base += "（已驳回，维持人工判断）"
    return base


def advice_summary(findings: List[Finding]) -> str:
    """AI 预审建议采纳情况汇总（无建议时返回空串）。"""
    advised = [f for f in findings if str((getattr(f, "ai_advice", None) or {}).get("suggested_status") or "").strip()]
    if not advised:
        return ""
    ad = sum(1 for f in advised if getattr(f, "advice_applied", False))
    rj = sum(1 for f in advised if getattr(f, "advice_rejected", False))
    pd = len(advised) - ad - rj
    rate = (ad / (ad + rj) * 100.0) if (ad + rj) else 0.0
    return (f"AI 预审建议共 {len(advised)} 条：已采纳 {ad} 条、已驳回 {rj} 条、待人工评估 {pd} 条"
            + (f"；已处理项采纳率 {rate:.0f}%" if (ad + rj) else "；尚无人工处理记录"))


def process_checklist_rows(findings: List[Finding]) -> List[List[str]]:
    """投保/签约流程留痕核对清单：只列本次未通过/待确认的流程相关要点（无则给通用行）。"""
    by = {f.cid: f for f in findings if f.status not in ("通过", "不适用")}
    rows = []
    for cid, title, action in PROCESS_CHECKS:
        f = by.get(cid)
        if f is not None:
            rows.append([cid, f.status, title, action])
    if not rows:
        cid, title, action = PROCESS_GENERIC
        return [[cid, "—", title, action]]
    rows.append(["通用", "—", "材料清单",
                 "投保单/合同签章页、投保提示书、免责条款单独提示与说明记录、双录或线上告知留痕、回执/签收记录。"])
    return rows


def _ev_tag(e: dict) -> str:
    """证据是否为“相关条款”锚点（非直接命中）。"""
    return "（相关条款）" if e.get("related") else ""


def to_rows(findings: List[Finding]) -> List[dict]:
    rows = []
    for f in findings:
        pages = "、".join(
            str(e["page"]) for e in f.evidence if e.get("page")
        )
        paras = "、".join(
            dict.fromkeys(str(e["para_idx"]) for e in f.evidence if e.get("para_idx") is not None)
        )
        clause = next((e["clause"] for e in f.evidence if e.get("clause")), "")
        adv_sug, adv_reason, adv_quote, adv_state = advice_fields(f)
        anchor_note = ("直接命中" if any(not e.get("related") for e in f.evidence)
                       else ("相关条款" if f.evidence else "无锚点"))
        rows.append(
            {
                "要点编号": f.cid,
                "风险等级": f.level,
                "审查要点": f.title,
                "结论": f.status,
                "问题说明": f.detail,
                "条款位置": clause,
                "页码": pages,
                "段落": paras,
                "标准要求": f.requirement,
                "修改建议": f.suggestion,
                "依据": "；".join(b["citation"] for b in f.basis),
                "置信度": f"{f.confidence:.2f}",
                "审查方法": f.method,
                "要点包": f.pack,
                "锚点说明": anchor_note,
                "AI预审建议": adv_sug,
                "AI预审理由": adv_reason,
                "AI预审引文": adv_quote,
                "AI建议处理": adv_state,
            }
        )
    return rows


def to_csv_bytes(findings: List[Finding], meta: Dict[str, str] = None) -> bytes:
    rows = to_rows(findings)
    if meta and meta.get("contract_type"):
        for row in rows:
            row["合同类型"] = meta["contract_type"]
    buf = io.StringIO()
    buf.write("\ufeff")  # Excel 友好
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def to_markdown(doc, findings: List[Finding], summary: Dict[str, int], meta: Dict[str, str]) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    L = []
    L.append(f"# 合同条款预审意见书")
    L.append("")
    L.append(f"- 合同文件：{doc.filename}")
    L.append(f"- 文件类型：{doc_type_label(doc)}")
    if getattr(doc, "kind", "") == "docx":
        L.append("- 页数：—（Word 文档无固定页码，原文锚点按段落号与字符区间定位）")
    else:
        L.append(f"- 页数：{doc.page_count}")
    if meta.get("contract_type"):
        L.append(
            f"- 合同类型：{meta.get('contract_type', '')} ｜ 识别置信度：{meta.get('confidence', '—')}"
            f" ｜ 识别方式：{meta.get('route_source', '—')}"
        )
    L.append(f"- 适用要点包：{meta.get('packs', '')}（版本 {meta.get('version', '')}）")
    if meta.get("packs_dropped"):
        L.append(f"- 按内容过滤要点包：{meta['packs_dropped']}（已剔除，不参与本次审查）")
    L.append(f"- 审查范围：{(('已含补充材料：' + meta.get('extra_materials', '')) if meta.get('extra_materials') else SCOPE_TEXT)}")
    _vh = version_hint(doc, meta)
    if _vh:
        L.append(f"- 版本提示：{_vh}")
    L.append(f"- 审查时间：{now}")
    L.append(
        "- 审查方式：规则引擎（离线可复现）"
        + ("；已启用大模型语义辅助" if meta.get("use_llm") == "是" else "；未启用大模型，语义类要点转人工确认")
    )
    if meta.get("ocr_mode"):
        L.append(f"- 文档解析：{meta['ocr_mode']}")
    if meta.get("clause_llm"):
        L.append(f"- 条款识别：{meta['clause_llm']}")
    if meta.get("ai_review"):
        L.append(f"- AI 复核规则结论：{meta['ai_review']}（仅采信可回验原文；详见各条“问题说明”）")
    if meta.get("ai_skipped"):
        L.append(f"- AI 判定不适用要点：{meta['ai_skipped']}")
    L.append("")
    L.append("> 本意见为**机器预审结论**，须经审查人员复核确认后方可作为正式意见使用；"
             "AI 意见不构成法律意见，不替代人工判断。")
    if meta.get("annotated") == "是":
        L.append("")
        if getattr(doc, "kind", "") == "docx":
            L.append("> 批注版 DOCX 已随附（同名 `_批注版.docx`）：在原件的**副本**上写入标准 Word 批注"
                     "（每命中条固定四行：风险等级与编号 / 结论 / 依据 / 建议，锚到命中句子；表格内段落同样可锚），"
                     "**原件未作任何修改**。")
        else:
            L.append(f"> 批注版 PDF 已随附（同名 `_批注版.pdf`）：在原件的**副本**上逐条框选命中条款并加页边便签，"
                     f"文首置顶「预审批注摘要」页（原件页码同步标注为 P原页），可用阅读器「注释」面板逐条采纳或删除。"
                     f"**原件未作任何修改**。")
    L.append("")
    L.append("## 一、结论概览")
    L.append("")
    L.append("| 指标 | 数量 |")
    L.append("| --- | --- |")
    for k in ("总要点数", "红线不合规", "不合规", "疑似缺失", "需人工确认", "通过", "不适用"):
        L.append(f"| {k} | {summary.get(k, 0)} |")
    L.append("")

    problems = [f for f in findings if f.is_problem]
    L.append("## 二、问题清单")
    L.append("")
    if not problems:
        L.append("未发现规则可判定的违规问题（仍需人工复核“需人工确认”项）。")
    for i, f in enumerate(problems, 1):
        L.append(f"### {i}. [{f.level}] {f.title}")
        L.append("")
        L.append(f"- **结论**：{f.status}（置信度 {f.confidence:.2f}，方法 `{f.method}`）")
        L.append(f"- **问题说明**：{f.detail}")
        if f.evidence:
            L.append(f"- **原文锚点**：")
            for e in f.evidence[:3]:
                loc = evidence_loc(e) + _ev_tag(e)
                L.append(f"  - {loc}：「{e['text'][:200]}」")
        if f.basis:
            L.append(f"- **依据**：")
            for b in f.basis:
                flag = "" if b["verified"] else "（条号待法务复核）"
                L.append(f"  - {b['citation']}{flag}：{b['text'][:180].replace(chr(10), ' ')}")
        if f.suggestion:
            L.append(f"- **修改建议**：{f.suggestion}")
        L.append("")

    reviews = [f for f in findings if f.status == "需人工确认"]
    if reviews:
        L.append("## 三、需人工确认项")
        L.append("")
        _adv_sum = advice_summary(findings)
        if _adv_sum:
            L.append(f"- {_adv_sum}")
            L.append("")
        L.append("| 编号 | 要点 | 原因 |")
        L.append("| --- | --- | --- |")
        for f in reviews:
            adv_txt = advice_text(f)
            adv = ("；" + adv_txt) if adv_txt else ""
            L.append(f"| {f.cid} | {f.title} | {f.detail[:100]}{adv} |")
        L.append("")

    passed = [f for f in findings if f.status == "通过"]
    if passed:
        L.append("## 四、通过项")
        L.append("")
        L.append("| 编号 | 要点 | 核实情况 |")
        L.append("| --- | --- | --- |")
        for f in passed:
            L.append(f"| {f.cid} | {f.title} | {f.detail[:80]} |")
        L.append("")

    na = [f for f in findings if f.status == "不适用"]
    if na:
        L.append("## 五、不适用项")
        L.append("")
        L.append("| 编号 | 要点 | 原因 |")
        L.append("| --- | --- | --- |")
        for f in na:
            L.append(f"| {f.cid} | {f.title} | {f.detail[:80]} |")
        L.append("")

    L.append("## 六、说明")
    L.append("")
    L.append("- 风险等级含义：**红线**=可能导致条款无效或监管处罚，必须整改；**高**=大概率被认定不利于消费者，建议整改；"
             "**中**=存在争议风险；**提示**=完善性建议。")
    L.append("- 审查依据均取自系统内法规依据库，未使用模型记忆中的法条；标注“条号待法务复核”的依据需在正式对外时核对发文原文。")
    L.append("- 扫描件经本地 OCR 识别，可能存在识别误差；关键数字（天数、比例、保额）建议对照原件复核。")
    if not meta.get("use_llm") == "是":
        L.append("- 本次未启用大模型，语义类要点（模糊表述、定义一致性、责任范围冲突）未自动判定，已列入“需人工确认”。")
    L.append("")
    L.append("## 投保 / 签约流程留痕核对清单（条款文本之外）")
    L.append("")
    L.append("以下事项无法仅凭条款/合同文本判定，需调取投保或签约流程留痕材料核对：")
    L.append("")
    L.append("| 编号 | 结论 | 核对事项 | 需调取的材料与核对内容 |")
    L.append("| --- | --- | --- | --- |")
    for _cid, _st, _tt, _act in process_checklist_rows(findings):
        L.append(f"| {_cid} | {_st} | {_tt} | {_act} |")
    return "\n".join(L)


# ====================================================================== 意见书 DOCX（T5）

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_NAVY = (0x1F, 0x2A, 0x44)
_GRAY = (0x59, 0x59, 0x59)
_RED = (0xB0, 0x1E, 0x1E)
_PAGE_W = 17.4  # A4 宽 21cm - 左右页边距各 1.8cm


def _dx_cn(n: int) -> str:
    s = "一二三四五六七八九十"
    return s[n - 1] if 1 <= n <= 10 else str(n)


def _dx_rfonts(el, east="宋体", ascii_name="Calibri"):
    """给 style / run 的 rPr 写入中英文字体（eastAsia + ascii/hAnsi）。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    rpr = el.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), ascii_name)
    rfonts.set(qn("w:hAnsi"), ascii_name)
    rfonts.set(qn("w:eastAsia"), east)


def _dx_font(run, *, east="宋体", size=10.5, bold=None, color=None, ascii_name="Calibri"):
    from docx.shared import Pt, RGBColor
    run.font.name = ascii_name
    run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bool(bold)
    if color is not None:
        run.font.color.rgb = RGBColor(*color)
    _dx_rfonts(run._element, east=east, ascii_name=ascii_name)


def _dx_setup(d):
    from docx.enum.section import WD_ORIENT
    from docx.shared import Cm, Pt, RGBColor
    sec = d.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.top_margin, sec.bottom_margin = Cm(2.2), Cm(2.0)
    sec.left_margin, sec.right_margin = Cm(1.8), Cm(1.8)
    sec.header_distance, sec.footer_distance = Cm(1.2), Cm(1.1)

    normal = d.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    _dx_rfonts(normal.element, east="宋体")
    normal.paragraph_format.line_spacing = 1.25
    normal.paragraph_format.space_after = Pt(4)

    for name, size in (("Heading 1", 14), ("Heading 2", 12)):
        st = d.styles[name]
        st.font.name = "Calibri"
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = RGBColor(*_NAVY)
        _dx_rfonts(st.element, east="黑体")
        st.paragraph_format.space_before = Pt(12 if name == "Heading 1" else 8)
        st.paragraph_format.space_after = Pt(4)
        st.paragraph_format.keep_with_next = True
    return sec


def _dx_heading(d, text, level=1):
    p = d.add_paragraph(style="Heading 1" if level == 1 else "Heading 2")
    r = p.add_run(text)
    _dx_font(r, east="黑体", size=14 if level == 1 else 12, bold=True, color=_NAVY)
    return p


def _dx_para(d, text, *, size=10.5, bold=False, color=None, align=None, space_after=4):
    from docx.shared import Pt
    p = d.add_paragraph()
    if align is not None:
        p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    _dx_font(p.add_run(text), size=size, bold=bold, color=color)
    return p


def _dx_bullets(d, items, *, size=9.5):
    from docx.shared import Cm, Pt
    for it in items:
        p = d.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.45)
        p.paragraph_format.first_line_indent = Cm(-0.45)
        p.paragraph_format.space_after = Pt(3)
        _dx_font(p.add_run("· " + it), size=size)


def _dx_cell(cell, value, *, size=9, bold=False, align=None, color=None, east="宋体"):
    from docx.shared import Pt
    lines = str(value if value is not None else "").split("\n")
    p0 = cell.paragraphs[0]
    for i, line in enumerate(lines):
        p = p0 if i == 0 else cell.add_paragraph()
        pf = p.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.line_spacing = 1.08
        if align is not None:
            p.alignment = align
        _dx_font(p.add_run(line), east=east, size=size, bold=bold, color=color)


def _dx_shade(cell, fill):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


def _dx_row_flag(row, tag):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    trPr = row._tr.get_or_add_trPr()
    el = OxmlElement(tag)
    el.set(qn("w:val"), "true")
    trPr.append(el)


def _dx_table(d, headers, rows, widths, *, size=9, header_fill="E8EEF7", center_cols=()):
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt
    t = d.add_table(rows=len(rows) + 1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    for j, w in enumerate(widths):
        t.columns[j].width = Cm(w)
    for j, h in enumerate(headers):
        c = t.cell(0, j)
        c.width = Cm(widths[j])
        _dx_shade(c, header_fill)
        _dx_cell(c, h, size=size, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER)
    _dx_row_flag(t.rows[0], "w:tblHeader")
    for i, row in enumerate(rows, 1):
        for j, val in enumerate(row):
            c = t.cell(i, j)
            c.width = Cm(widths[j])
            _dx_cell(c, val, size=size,
                     align=WD_ALIGN_PARAGRAPH.CENTER if j in center_cols else None)
        _dx_row_flag(t.rows[i], "w:cantSplit")
    sp = d.add_paragraph()
    sp.paragraph_format.space_after = Pt(2)
    return t


def _dx_kv_table(d, pairs, *, label_w=3.2, value_w=14.2, size=9.5):
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.shared import Cm, Pt
    t = d.add_table(rows=len(pairs), cols=2)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    t.columns[0].width = Cm(label_w)
    t.columns[1].width = Cm(value_w)
    for i, (k, v) in enumerate(pairs):
        c0, c1 = t.cell(i, 0), t.cell(i, 1)
        c0.width, c1.width = Cm(label_w), Cm(value_w)
        _dx_shade(c0, "F2F5FA")
        _dx_cell(c0, k, size=size, bold=True)
        _dx_cell(c1, v, size=size)
        _dx_row_flag(t.rows[i], "w:cantSplit")
    sp = d.add_paragraph()
    sp.paragraph_format.space_after = Pt(2)
    return t


def _dx_color_cells(table, col, wanted, color):
    from docx.shared import RGBColor
    for row in table.rows[1:]:
        cell = row.cells[col]
        if cell.text.strip() in wanted:
            for p in cell.paragraphs:
                for r in p.runs:
                    r.font.color.rgb = RGBColor(*color)
                    r.font.bold = True


def _dx_field(p, instr, *, size=8):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), f" {instr} ")
    r = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size * 2)))
    rpr.append(sz)
    r.append(rpr)
    t = OxmlElement("w:t")
    t.text = "1"
    r.append(t)
    fld.append(r)
    p._p.append(fld)


def _dx_header_footer(sec, doc):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    hp = sec.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _dx_font(hp.add_run(f"合同条款预审意见书 ｜ {getattr(doc, 'filename', '')}"), size=8, color=_GRAY)
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _dx_font(fp.add_run("合同条款预审助手 · 机器预审意见（须人工复核） · 第 "), size=8, color=_GRAY)
    _dx_field(fp, "PAGE")
    _dx_font(fp.add_run(" 页 / 共 "), size=8, color=_GRAY)
    _dx_field(fp, "NUMPAGES")
    _dx_font(fp.add_run(" 页"), size=8, color=_GRAY)


def to_docx(doc, findings: List[Finding], summary: Dict[str, int], meta: Dict[str, str]) -> bytes:
    """生成预审意见书 DOCX（字节流）。

    结构：标题 + 元信息表（合同名/要点包及版本/模型开关/日期）+ 结论概览（统计表 + 等级分布）
    + 风险清单表（等级/要点/条款号/原文摘录/结论与理由/依据/修改建议）
    + 需人工确认项 / 通过项 / 不适用项 + 说明与免责 + 附录（要点覆盖率、证据锚定、未锚定项清单）。
    """
    from collections import Counter

    from docx import Document as _Docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    meta = meta or {}
    summary = summary or {}
    findings = list(findings or [])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    is_docx_doc = getattr(doc, "kind", "") == "docx"

    d = _Docx()
    sec = _dx_setup(d)
    _dx_header_footer(sec, doc)

    # ---- 标题
    p = d.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(2)
    _dx_font(p.add_run("合同条款预审意见书"), east="黑体", size=20, bold=True, color=_NAVY)
    p = d.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(10)
    _dx_font(p.add_run("机器预审意见 · 须经审查人员复核 · 不构成法律意见"), size=9, color=_GRAY)

    # ---- 元信息表
    pairs = [("合同文件", str(getattr(doc, "filename", "") or "")), ("文件类型", doc_type_label(doc))]
    if is_docx_doc:
        pairs.append(("页数", "—（Word 文档无固定页码，原文锚点按段落号与字符区间定位）"))
    else:
        pairs.append(("页数", str(getattr(doc, "page_count", "") or "")))
    if meta.get("contract_type"):
        pairs.append(("合同类型", f"{meta.get('contract_type', '')} ｜ 识别置信度：{meta.get('confidence', '—')}"
                                  f" ｜ 识别方式：{meta.get('route_source', '—')}"))
    pairs.append(("适用要点包", f"{meta.get('packs', '')}（版本 {meta.get('version', '')}）"))
    if meta.get("packs_dropped"):
        pairs.append(("按内容过滤要点包", f"{meta['packs_dropped']}（已剔除，不参与本次审查）"))
    pairs.append(("审查范围", ("已含补充材料：" + str(meta.get("extra_materials")))
                  if meta.get("extra_materials") else SCOPE_TEXT))
    _vh = version_hint(doc, meta)
    if _vh:
        pairs.append(("版本提示", _vh))
    pairs.append(("审查时间", now))
    pairs.append(("审查方式", "规则引擎（离线可复现）" + (
        "；已启用大模型语义辅助" if meta.get("use_llm") == "是" else "；未启用大模型，语义类要点转人工确认")))
    for key, label in (("ocr_mode", "文档解析"), ("clause_llm", "条款识别"),
                       ("ai_review", "AI 复核规则结论"), ("ai_recheck_pass", "AI 反查通过项"),
                       ("ai_advice", "AI 预审需人工确认项"), ("ai_skipped", "AI 判定不适用要点")):
        if meta.get(key):
            pairs.append((label, str(meta[key])))
    if meta.get("annotated") == "是":
        pairs.append(("随附批注版", "是（批注版副本，原件未作任何修改）"))
    _dx_kv_table(d, pairs)

    # ---- 一、结论概览
    _dx_heading(d, "一、结论概览")
    stat_keys = ("总要点数", "红线不合规", "不合规", "疑似缺失", "需人工确认", "通过", "不适用")
    _dx_table(d, list(stat_keys), [[str(int(summary.get(k, 0) or 0)) for k in stat_keys]],
              [_PAGE_W / len(stat_keys)] * len(stat_keys), size=9.5,
              center_cols=tuple(range(len(stat_keys))))
    lvl = Counter(f.level for f in findings)
    lvl_txt = "、".join(f"{k} {lvl.get(k, 0)} 条" for k in ("红线", "高", "中", "提示"))
    extra_lv = [k for k in lvl if k not in ("红线", "高", "中", "提示")]
    if extra_lv:
        lvl_txt += "、" + "、".join(f"{k} {lvl[k]} 条" for k in extra_lv)
    _dx_para(d, f"按风险等级分布（全部要点）：{lvl_txt}。", size=9.5, color=_GRAY)

    # ---- 二、风险清单（问题项）
    problems = [f for f in findings if f.is_problem]
    _dx_heading(d, f"二、风险清单（不合规 / 疑似缺失，共 {len(problems)} 条）")
    if not problems:
        _dx_para(d, "未发现规则可判定的违规问题（仍需人工复核“需人工确认”项）。")
    else:
        rows = []
        for f in problems:
            locs: List[str] = []
            for e in f.evidence:
                loc = evidence_loc(e)
                if loc and loc not in locs:
                    locs.append(loc)
            quotes = [f"{evidence_loc(e)}{_ev_tag(e)}：「{e['text'][:200]}」" for e in f.evidence[:3]]
            if not quotes:
                quote_txt = "—（疑似缺失，无原文锚点）"
            elif len(quotes) == 1:
                quote_txt = quotes[0]
            else:
                quote_txt = "\n".join(f"{i}. {q}" for i, q in enumerate(quotes, 1))
            basis = [f"{b['citation']}{'' if b['verified'] else '（条号待法务复核）'}" for b in f.basis]
            rows.append([
                f.level,
                f"{f.cid} {f.title}",
                "；".join(locs) or "—",
                quote_txt,
                f"{f.status}（置信度 {f.confidence:.2f}，方法 {f.method}）\n{f.detail}",
                "\n".join(basis) or "—",
                f.suggestion or "—",
            ])
        t = _dx_table(d, ["等级", "要点", "条款号", "原文摘录", "结论与理由", "依据", "修改建议"], rows,
                      [1.05, 2.65, 1.85, 3.85, 3.45, 2.45, 2.1], size=8.5, center_cols=(0,))
        _dx_color_cells(t, 0, ("红线",), _RED)

    # ---- 以下各节按实际有无动态编号
    n_sec = 2
    reviews = [f for f in findings if f.status == "需人工确认"]
    if reviews:
        rows = []
        for f in reviews:
            why = (f.detail or "")[:300]
            adv_txt = advice_text(f)
            if adv_txt:
                why += f"\n{adv_txt}"
            rows.append([f.cid, f.level, f.title, why])
        n_sec += 1
        _dx_heading(d, f"{_dx_cn(n_sec)}、需人工确认项（共 {len(reviews)} 条）")
        _adv_sum = advice_summary(findings)
        if _adv_sum:
            _dx_para(d, _adv_sum, size=9, color=_GRAY)
        t = _dx_table(d, ["编号", "等级", "要点", "原因 / AI 预审建议"], rows,
                      [1.9, 1.0, 4.6, 9.9], size=8.5, center_cols=(0, 1))
        _dx_color_cells(t, 1, ("红线",), _RED)

    passed = [f for f in findings if f.status == "通过"]
    if passed:
        n_sec += 1
        _dx_heading(d, f"{_dx_cn(n_sec)}、通过项（共 {len(passed)} 条）")
        rows = [[f.cid, f.level, f.title, (f.detail or "")[:220]] for f in passed]
        _dx_table(d, ["编号", "等级", "要点", "核实情况"], rows,
                  [1.9, 1.0, 4.6, 9.9], size=8.5, center_cols=(0, 1))

    na = [f for f in findings if f.status == "不适用"]
    if na:
        n_sec += 1
        _dx_heading(d, f"{_dx_cn(n_sec)}、不适用项（共 {len(na)} 条）")
        rows = [[f.cid, f.title, (f.detail or "")[:220]] for f in na]
        _dx_table(d, ["编号", "要点", "原因"], rows, [1.9, 4.6, 10.9], size=8.5, center_cols=(0,))

    n_sec += 1
    _dx_heading(d, f"{_dx_cn(n_sec)}、说明与免责")
    notes = [
        "风险等级含义：红线=可能导致条款无效或监管处罚，必须整改；高=大概率被认定不利于消费者，建议整改；"
        "中=存在争议风险；提示=完善性建议。",
        "审查依据均取自系统内法规依据库，未使用模型记忆中的法条；标注“条号待法务复核”的依据需在正式对外时核对发文原文。",
        "扫描件经本地 OCR 识别，可能存在识别误差；关键数字（天数、比例、保额）建议对照原件复核。",
    ]
    if meta.get("use_llm") != "是":
        notes.append("本次未启用大模型，语义类要点（模糊表述、定义一致性、责任范围冲突）未自动判定，已列入“需人工确认”。")
    if meta.get("annotated") == "是":
        if is_docx_doc:
            notes.append("批注版 DOCX 已随附（同名“_批注版.docx”）：在原件副本上写入标准 Word 批注，"
                         "固定四行并锚到命中句子；原件未作任何修改。")
        else:
            notes.append("批注版 PDF 已随附（同名“_批注版.pdf”）：在原件副本上框选命中条款并加页边便签，"
                         "文首置顶摘要页；原件未作任何修改。")
    notes.append("本意见为机器预审结论，须经审查人员复核确认后方可作为正式意见使用；"
                 "AI 意见不构成法律意见，不替代人工判断。")
    _dx_bullets(d, notes)

    # ---- 投保/签约流程留痕核对清单（P1-4：条款文本之外）
    _dx_heading(d, "投保 / 签约流程留痕核对清单（条款文本之外）")
    _dx_para(d, "以下事项无法仅凭条款/合同文本判定，需调取投保或签约流程留痕材料核对：", size=9.5)
    _dx_table(d, ["编号", "结论", "核对事项", "需调取的材料与核对内容"],
              process_checklist_rows(findings), [1.7, 1.4, 4.2, 10.1], size=8.5, center_cols=(0, 1))

    # ---- 附录
    _dx_heading(d, "附录：要点覆盖率与证据锚定")
    total = int(summary.get("总要点数", len(findings)) or len(findings))
    review_n = int(summary.get("需人工确认", len(reviews)) or 0)
    auto_n = max(total - review_n, 0)
    rate = (auto_n / total * 100.0) if total else 0.0
    anchored_all = sum(1 for f in findings if f.evidence)
    need_anchor = [f for f in findings if f.status in ("不合规", "需人工确认")]
    anchored_need = sum(1 for f in need_anchor if f.evidence)
    unanchored = [f for f in need_anchor if not f.evidence]
    _dx_kv_table(d, [
        ("总要点数", str(total)),
        ("已自动判定（不合规 / 疑似缺失 / 通过 / 不适用）", f"{auto_n} 条"),
        ("需人工确认", f"{review_n} 条"),
        ("自动判定率", f"{rate:.1f}%"),
        ("含原文锚点的要点数", f"{anchored_all} / {total} 条"),
        ("需锚定项（不合规 + 需人工确认）",
         f"{len(need_anchor)} 条，已锚定 {anchored_need} 条，未锚定 {len(unanchored)} 条"),
    ], label_w=6.4, value_w=11.0, size=9)
    _dx_heading(d, f"未锚定项清单（共 {len(unanchored)} 条）", level=2)
    if not unanchored:
        _dx_para(d, "无：不合规与需人工确认项均已锚定原文。", size=9.5)
    else:
        rows = [[f.cid, f.level, f.title, f.status,
                 "疑似缺失或未定位到原文锚点，建议人工对照原件定位" if f.status == "疑似缺失"
                 else "无原文锚点，建议人工对照原件定位"] for f in unanchored]
        _dx_table(d, ["编号", "等级", "要点", "结论", "说明"], rows,
                  [1.9, 1.0, 5.4, 1.9, 7.2], size=8.5, center_cols=(0, 1, 3))

    cp = d.core_properties
    cp.title = "合同条款预审意见书"
    cp.subject = str(getattr(doc, "filename", "") or "")
    cp.author = "合同条款预审助手"
    cp.comments = "机器预审意见，须经审查人员复核；不构成法律意见。"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()
