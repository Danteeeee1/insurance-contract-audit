# -*- coding: utf-8 -*-
"""统一审查管线（与界面解耦）：UI / 命令行 / 后续平台插件共用同一入口。

两条文档通道严格分开、共用同一审查内核（core.engine + 要点包）：
- PDF 通道（pdf / png / jpg …）：core.loader.load_document（文本层 / 本地 OCR）→ 证据 = 页码 + 坐标框；
  可另存批注版 PDF（core.annotate，不改原件，文首置顶摘要页）。
- DOCX 通道（.docx）：core.loader_docx.load_docx（段落 / 表格 / 自动编号）→ 证据 = 段落号 + 字符区间
  （Anchor kind="docx"，表格内段落带 block）；批注版 DOCX 由 T2 的 core.annotate_docx 接入
  （当前导出：预审意见书 Markdown + 审查台账 CSV）。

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
from .classify import classify_document, llm_refine
from .clause import parse_clauses
from .engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW, run_audit, summarize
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


def classify_file(path: str, *, dpi: int = 200, force_ocr: bool = False, llm=None):
    """加载并识别合同类型 → ClassifyResult（低置信且启用模型时做一次受约束复核）。"""
    doc = load_document(path, dpi=dpi, force_ocr=force_ocr)
    res = classify_document(doc)
    if llm is not None and getattr(llm, "enabled", False) \
            and res.gate == "合同" and res.confidence == "低":
        res = llm_refine(res, (res.evidence or {}).get("zone", ""), llm)
    return res


def run_audit_file(path: str, checkpoints: List[dict], *, name: str = "", dpi: int = 200,
                   force_ocr: bool = False, llm=None, use_llm: bool = False,
                   meta_extra: Optional[Dict[str, str]] = None) -> Dict[str, object]:
    """单文件审查：加载 → 条款切分 → 逐要点判定 → 汇总 → 意见书 Markdown + 台账 CSV 字节。

    :param checkpoints: load_checkpoints() 已加载的要点（按所选包给出，含 _basis / _domain）
    :return: dict(name/path/channel/doc/clauses/findings/summary/meta/md/csv/elapsed/llm_error/used_llm)
    """
    channel = detect_channel(path)
    if not channel:
        raise ValueError(f"不支持的文件类型：{os.path.splitext(path)[1] or '(无扩展名)'}")
    t0 = time.time()
    doc = load_document(path, dpi=dpi, force_ocr=force_ocr)
    clauses = parse_clauses(doc)
    active_llm = bool(use_llm and llm is not None and getattr(llm, "enabled", False))
    findings = run_audit(doc, clauses, checkpoints, llm, use_llm=active_llm)
    summary = summarize(findings)
    meta: Dict[str, str] = {"use_llm": "是" if active_llm else "否"}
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
    }


def annotate_pdf_file(path: str, result: Dict[str, object], *,
                      statuses: Iterable[str] = (ST_FAIL, ST_MISSING, ST_REVIEW),
                      include_passed: bool = False) -> Dict[str, object]:
    """PDF 通道专用：在原件副本上生成批注版 PDF（字节流 + 统计）。DOCX 通道调用会报错。"""
    if detect_channel(path) == CHANNEL_DOCX or result.get("channel") == CHANNEL_DOCX:
        raise ValueError("批注版 PDF 仅适用于 PDF / 图片通道；DOCX 批注版由 core.annotate_docx（T2）提供。")
    sts = tuple(statuses) + ((ST_PASS,) if include_passed else ())
    meta = result.get("meta") or {}
    data, stat = annotate_bytes(
        path, result["findings"], statuses=sts, summary=result["summary"],
        meta={"packs": meta.get("packs", ""), "use_llm": meta.get("use_llm", "否")},
    )
    return {"data": data, "stat": stat, "error": None, "kind": CHANNEL_PDF}


def annotate_docx_file(path: str, result: Dict[str, object], **kwargs) -> Dict[str, object]:
    """DOCX 批注版入口占位：T2 实现 core.annotate_docx 后在此接入（当前明确报未实现）。"""
    raise NotImplementedError("批注版 DOCX 由 T2（core.annotate_docx）接入；当前请导出意见书 Markdown 与台账 CSV。")
