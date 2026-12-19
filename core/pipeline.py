# -*- coding: utf-8 -*-
"""统一审查管线（与界面解耦）：UI / 命令行 / 后续平台插件共用同一入口。

两条文档通道严格分开、共用同一审查内核（core.engine + 要点包）：
- PDF 通道（pdf / png / jpg …）：core.loader.load_document（文本层 / 本地 OCR）→ 证据 = 页码 + 坐标框；
  可另存批注版 PDF（core.annotate，不改原件，文首置顶摘要页）。
- DOCX 通道（.docx）：core.loader_docx.load_docx（段落 / 表格 / 自动编号）→ 证据 = 段落号 + 字符区间
  （Anchor kind="docx"，表格内段落带 block）；批注版 DOCX 由 core.annotate_docx 输出
  （Word 批注固定四行，锚到被命中句子；含意见书 Markdown + 台账 CSV）。

本模块不 import streamlit / 不写界面状态，宿主后端或插件可直接调用：
    doc  = load_document(path)                              # 自动按扩展名分派
    res  = classify_file(path)                              # 合同类型 → 建议要点包
    r    = run_audit_file(path, checkpoints, use_llm=False) # 切分 + 判定 + 意见书/台账
    pdf  = annotate_pdf_file(path, r)                       # 仅 PDF 通道
"""
from __future__ import annotations

import os
import time
from typing import Dict, Iterable, List, Optional, Sequence

from . import report as report_mod
from .annotate import annotate_bytes
from .annotate_docx import annotate_docx
from .classify import ai_route, classify_document, llm_refine
from .clause import parse_clauses
from .engine import ST_FAIL, ST_MISSING, ST_NA, ST_PASS, ST_REVIEW, run_audit, summarize
from .loader import IMAGE_EXT, load_document

CHANNEL_PDF = "pdf"
CHANNEL_DOCX = "docx"
PDF_EXT = {".pdf"}
DOCX_EXT = {".docx"}

CHANNEL_LABELS = {CHANNEL_PDF: "PDF / 图片", CHANNEL_DOCX: "Word（DOCX）"}


def detect_channel(path: str) -> str:
    """按扩展名判定通道："pdf"（PDF / 图片，可出批注版 PDF）| "docx"（Word）| ""（不支持）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in DOCX_EXT:
        return CHANNEL_DOCX
    if ext in PDF_EXT or ext in IMAGE_EXT:
        return CHANNEL_PDF
    return ""


def classify_loaded(doc, *, llm=None, ai_select: bool = False):
    """对已加载的文档做类型识别 → ClassifyResult。

    - 默认纯规则；
    - llm 可用且 ai_select=True（侧栏“AI 参与选包与适用性判断”）：调用 core.classify.ai_route，
      由模型在规则基础上核定业务包并标出不适用要点（校验/引文回验失败自动退回规则结果）；
    - 未开 ai_select 但 llm 可用且规则低置信：保留原有 llm_refine 轻量复核。
    """
    res = classify_document(doc)
    if llm is not None and getattr(llm, "enabled", False):
        if ai_select:
            res = ai_route(doc, res, llm)
        elif res.gate == "合同" and res.confidence == "低":
            res = llm_refine(res, (res.evidence or {}).get("zone", ""), llm)
    return res


def classify_file(path: str, *, dpi: int = 200, force_ocr: bool = False, llm=None,
                  ai_select: bool = False, progress=None):
    """加载并识别合同类型 → ClassifyResult（AI 参与选包可选；校验失败自动退回规则结果）。

    :param progress: 可选 OCR 进度回调 progress(done, total, message)，透传给 load_document
    """
    doc = load_document(path, dpi=dpi, force_ocr=force_ocr, progress=progress)
    return classify_loaded(doc, llm=llm, ai_select=ai_select)


def run_audit_file(path: str, checkpoints: List[dict], *, name: str = "", dpi: int = 200,
                   force_ocr: bool = False, llm=None, use_llm: bool = False,
                   meta_extra: Optional[Dict[str, str]] = None,
                   ai_review: bool = False, ai_recheck_pass: bool = False, ai_advice: bool = False,
                   skip_checkpoints: Optional[Dict[str, str]] = None,
                   doc=None, progress=None) -> Dict[str, object]:
    """单文件审查：加载 → 条款切分 → 逐要点判定 → 汇总 → 意见书 Markdown + 台账 CSV 字节。

    :param checkpoints: load_checkpoints() 已加载的要点（按所选包给出，含 _basis / _domain）
    :param ai_review: 规则结论 AI 复核（仅 use_llm 生效）：对规则判出的不合规/疑似缺失再复核，可回验改判
    :param ai_recheck_pass: 通过项反查（仅 use_llm 生效）：对红线/高且规则判通过的要点做漏报反查
    :param ai_advice: 需人工确认项 AI 预审（仅 use_llm 生效）：生成建议与引文，供界面采纳/驳回
    :param skip_checkpoints: {要点id: 原因}（来自 AI 选包），这些要点直接记为“不适用”
    :param doc: 已加载的 Document（例如类型识别阶段已解析/OCR 过），传入则跳过重复 load_document
    :param progress: OCR 进度回调 progress(done, total, message)（仅当未传 doc 时生效）
    :return: dict(name/path/channel/doc/clauses/findings/summary/meta/md/csv/elapsed/llm_error/used_llm/ai_stats)
    """
    channel = detect_channel(path)
    if not channel:
        raise ValueError(f"不支持的文件类型：{os.path.splitext(path)[1] or '(无扩展名)'}")
    t0 = time.time()
    if doc is None:
        doc = load_document(path, dpi=dpi, force_ocr=force_ocr, progress=progress)
    clauses = parse_clauses(doc)
    active_llm = bool(use_llm and llm is not None and getattr(llm, "enabled", False))
    skip_map = {str(k).strip(): str(v).strip() for k, v in (skip_checkpoints or {}).items() if str(k).strip()}
    findings = run_audit(doc, clauses, checkpoints, llm, use_llm=active_llm,
                         ai_review=bool(active_llm and ai_review),
                         ai_recheck_pass=bool(active_llm and ai_recheck_pass),
                         ai_advice=bool(active_llm and ai_advice),
                         skip_map=skip_map if active_llm else None)
    summary = summarize(findings)
    ai_stat = {
        "reviewed": sum(1 for f in findings if getattr(f, "ai_reviewed", False)),
        "overturned": sum(1 for f in findings if getattr(f, "ai_overturned", False)),
        "upgraded": sum(1 for f in findings if getattr(f, "ai_upgraded", False)),
        "advised": sum(1 for f in findings if getattr(f, "ai_advised", False)),
        "advice_adopted": sum(1 for f in findings if getattr(f, "advice_applied", False)),
        "skipped": sum(1 for f in findings if f.cid in skip_map and f.status == ST_NA),
    }
    meta: Dict[str, str] = {"use_llm": "是" if active_llm else "否"}
    if ai_stat["reviewed"]:
        meta["ai_review"] = f"复核 {ai_stat['reviewed']} 条，改判 {ai_stat['overturned']} 条（误报降级）"
    if ai_stat["upgraded"]:
        meta["ai_recheck_pass"] = (f"AI 反查通过项：升级 {ai_stat['upgraded']} 条（漏报反查；"
                                   "高等级改判为不合规，红线项转需人工确认）")
    if ai_stat["advised"]:
        meta["ai_advice"] = (f"AI 预审需人工确认项：建议 {ai_stat['advised']} 条"
                             + (f"，已采纳 {ai_stat['advice_adopted']} 条" if ai_stat["advice_adopted"] else "（待人工采纳/驳回）"))
    if ai_stat["skipped"]:
        meta["ai_skipped"] = f"{ai_stat['skipped']} 条（AI 判定产品形态/险种不适用，已计入“不适用”）"
    if meta_extra:
        meta.update(meta_extra)
    md = report_mod.to_markdown(doc, findings, summary, meta)
    csv_bytes = report_mod.to_csv_bytes(findings, meta)
    return {
        "name": name or os.path.basename(path),
        "path": path,
        "channel": channel,
        "doc": doc,
        "clauses": clauses,
        "findings": findings,
        "summary": summary,
        "meta": meta,
        "md": md,
        "csv": csv_bytes,
        "elapsed": round(time.time() - t0, 2),
        "llm_error": getattr(llm, "last_error", None) if llm else None,
        "used_llm": active_llm,
        "ai_stats": ai_stat,
    }


def annotate_pdf_file(path: str, result: Dict[str, object], *,
                      statuses: Iterable[str] = (ST_FAIL, ST_MISSING),
                      include_passed: bool = False) -> Dict[str, object]:
    """PDF 通道专用：在原件副本上生成批注版 PDF（字节流 + 统计）。DOCX 通道调用会报错。

    默认只框「不合规 + 疑似缺失」；需人工确认项仍写入摘要清单，如需框选由调用方传
    statuses=(ST_FAIL, ST_MISSING, ST_REVIEW)。
    """
    if detect_channel(path) == CHANNEL_DOCX or result.get("channel") == CHANNEL_DOCX:
        raise ValueError("批注版 PDF 仅适用于 PDF / 图片通道；DOCX 批注版由 core.annotate_docx（T2）提供。")
    sts = tuple(statuses) + ((ST_PASS,) if include_passed else ())
    meta = result.get("meta") or {}
    data, stat = annotate_bytes(
        path, result["findings"], statuses=sts, summary=result["summary"],
        meta={"packs": meta.get("packs", ""), "use_llm": meta.get("use_llm", "否")},
    )
    return {"data": data, "stat": stat, "error": None, "kind": CHANNEL_PDF}


def annotate_docx_file(path: str, result: Dict[str, object], *,
                       statuses: Iterable[str] = (ST_FAIL, ST_MISSING),
                       include_passed: bool = False) -> Dict[str, object]:
    """DOCX 通道专用：输出批注版 DOCX 字节流 + 统计（原件不改）。PDF 通道调用会报错。

    批注固定四行（【高风险·CID】/结论/依据/建议），锚到命中句子（表格内段落同样可锚）；
    默认只批注「不合规 + 疑似缺失」；未锚定项不写批注，计入 stat["n_unresolved"]。
    """
    if detect_channel(path) != CHANNEL_DOCX or result.get("channel") != CHANNEL_DOCX:
        raise ValueError("批注版 DOCX 仅适用于 Word（DOCX）通道；批注版 PDF 由 annotate_pdf_file 提供。")
    sts = tuple(statuses) + ((ST_PASS,) if include_passed else ())
    data, stat = annotate_docx(path, result["findings"], statuses=sts)
    return {"data": data, "stat": stat, "error": None, "kind": CHANNEL_DOCX}
