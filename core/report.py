"""报告输出：审查意见台账（CSV）与预审意见书（Markdown）。"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Dict, List

from .engine import Finding


def to_rows(findings: List[Finding]) -> List[dict]:
    rows = []
    for f in findings:
        pages = "、".join(
            str(e["page"]) for e in f.evidence if e.get("page")
        )
        clause = next((e["clause"] for e in f.evidence if e.get("clause")), "")
        rows.append(
            {
                "要点编号": f.cid,
                "风险等级": f.level,
                "审查要点": f.title,
                "结论": f.status,
                "问题说明": f.detail,
                "条款位置": clause,
                "页码": pages,
                "标准要求": f.requirement,
                "修改建议": f.suggestion,
                "依据": "；".join(b["citation"] for b in f.basis),
                "置信度": f"{f.confidence:.2f}",
                "审查方法": f.method,
                "要点包": f.pack,
            }
        )
    return rows


def to_csv_bytes(findings: List[Finding]) -> bytes:
    rows = to_rows(findings)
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
    L.append(f"# 保险合同条款预审意见书")
    L.append("")
    L.append(f"- 合同文件：{doc.filename}")
    L.append(f"- 文件类型：{'扫描件（本地 OCR）' if doc.used_ocr else '电子文本 PDF'}"
             f"{'，识别页数 ' + str(doc.ocr_pages) if doc.used_ocr else ''}")
    L.append(f"- 页数：{doc.page_count}")
    L.append(f"- 适用要点包：{meta.get('packs', '')}（版本 {meta.get('version', '')}）")
    L.append(f"- 审查时间：{now}")
    L.append(
        "- 审查方式：规则引擎（离线可复现）"
        + ("；已启用大模型语义辅助" if meta.get("use_llm") == "是" else "；未启用大模型，语义类要点转人工确认")
    )
    L.append("")
    L.append("> 本意见为**机器预审结论**，须经审查人员复核确认后方可作为正式意见使用；"
             "AI 意见不构成法律意见，不替代人工判断。")
    if meta.get("annotated") == "是":
        L.append("")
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
                loc = f"第{e['page']}页" + (f"·{e['clause']}" if e.get("clause") else "")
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
        L.append("| 编号 | 要点 | 原因 |")
        L.append("| --- | --- | --- |")
        for f in reviews:
            L.append(f"| {f.cid} | {f.title} | {f.detail[:80]} |")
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
        L.append("## 四、不适用项")
        L.append("")
        L.append("| 编号 | 要点 | 原因 |")
        L.append("| --- | --- | --- |")
        for f in na:
            L.append(f"| {f.cid} | {f.title} | {f.detail[:80]} |")
        L.append("")

    L.append("## 五、说明")
    L.append("")
    L.append("- 风险等级含义：**红线**=可能导致条款无效或监管处罚，必须整改；**高**=大概率被认定不利于消费者，建议整改；"
             "**中**=存在争议风险；**提示**=完善性建议。")
    L.append("- 审查依据均取自系统内法规依据库，未使用模型记忆中的法条；标注“条号待法务复核”的依据需在正式对外时核对发文原文。")
    L.append("- 扫描件经本地 OCR 识别，可能存在识别误差；关键数字（天数、比例、保额）建议对照原件复核。")
    if not meta.get("use_llm") == "是":
        L.append("- 本次未启用大模型，语义类要点（模糊表述、定义一致性、责任范围冲突）未自动判定，已列入“需人工确认”。")
    return "\n".join(L)
