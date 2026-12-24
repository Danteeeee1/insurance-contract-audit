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

import copy
import os
import time
from typing import Dict, Iterable, List, Optional, Sequence

from . import batch as batch_mod
from . import report as report_mod
from .annotate import annotate_bytes
from .annotate_docx import annotate_docx
from .classify import ai_route, classify_document, content_pack_filter, llm_refine, llm_select_packs
from .clause import parse_clauses
from .engine import ST_FAIL, ST_MISSING, ST_NA, ST_PASS, ST_REVIEW, run_audit, summarize
from .loader import IMAGE_EXT, load_document
from .registry import list_packs

CHANNEL_PDF = "pdf"
CHANNEL_DOCX = "docx"
PDF_EXT = {".pdf"}
DOCX_EXT = {".docx"}

CHANNEL_LABELS = {CHANNEL_PDF: "PDF / 图片", CHANNEL_DOCX: "Word（DOCX）"}

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_clause_llm_enabled() -> bool:
    """条款识别逐行 LLM 参与默认值：环境变量 IA_CLAUSE_LLM 优先，其次 config.yaml 的 clause.llm_every_line（默认 true）。"""
    env = os.environ.get("IA_CLAUSE_LLM", "").strip().lower()
    if env:
        return env not in ("0", "false", "off", "no")
    try:
        import yaml
        cfg_path = os.path.join(ROOT_DIR, "config.yaml")
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            val = (cfg.get("clause") or {}).get("llm_every_line", True)
            if isinstance(val, str):
                return val.strip().lower() not in ("0", "false", "off", "no")
            return bool(val)
    except Exception:
        pass
    return True


def detect_channel(path: str) -> str:
    """按扩展名判定通道："pdf"（PDF / 图片，可出批注版 PDF）| "docx"（Word）| ""（不支持）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in DOCX_EXT:
        return CHANNEL_DOCX
    if ext in PDF_EXT or ext in IMAGE_EXT:
        return CHANNEL_PDF
    return ""


def classify_loaded(doc, *, llm=None, ai_select: bool = False):
    """对已加载的文档做选包 → ClassifyResult。

    - ai_select=True（界面/CLI「自动选包」唯一路径）：由大模型通读合同正文全文后选择要点包
      （core.classify.llm_select_packs；不使用离线词表/词频匹配，失败返回 gate="存疑" / 空包，
      不回退规则结果，由人工重试或手动指定）；
    - ai_select=False：离线规则识别（仅供旧评测/门禁基线/工具内部兼容调用，不作为自动审查选包方式）。
    """
    if ai_select:
        return llm_select_packs(doc, llm)
    res = classify_document(doc)
    if llm is not None and getattr(llm, "enabled", False):
        if res.gate == "合同" and res.confidence == "低":
            res = llm_refine(res, (res.evidence or {}).get("zone", ""), llm)
    # 离线规则路径保留内容复核（兼容旧口径）；LLM 通读选包路径不再用规则匹配筛选
    if res.gate == "合同" and res.packs:
        kept, dropped, _cinfo = content_pack_filter(doc, res.packs)
        if dropped:
            res = copy.deepcopy(res)
            drop_set = {d["file"] for d in dropped}
            res.packs = [f for f in res.packs if f not in drop_set]
            res.business_packs = [p for p in (res.business_packs or []) if f"{p}.yaml" not in drop_set]
            ev = res.evidence if isinstance(res.evidence, dict) else {}
            ev["content_filter"] = {"dropped": dropped}
            notes = ev.setdefault("notes", [])
            if isinstance(notes, list):
                notes.append("已按文件内容过滤要点包：" + "；".join(
                    f"{d['label']}（{d['reason']}）" for d in dropped))
            res.evidence = ev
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
                   doc=None, progress=None, batch=None, content_filter: bool = True,
                   clause_llm: Optional[bool] = None) -> Dict[str, object]:
    """单文件审查：加载 → 条款切分 → 逐要点判定 → 汇总 → 意见书 Markdown / DOCX + 台账 CSV 字节。

    :param checkpoints: load_checkpoints() 已加载的要点（按所选包给出，含 _basis / _domain）
    :param ai_review: 规则结论 AI 复核（仅 use_llm 生效）：对规则判出的不合规/疑似缺失再复核，可回验改判
    :param ai_recheck_pass: 通过项反查（仅 use_llm 生效）：对红线/高且规则判通过的要点做漏报反查
    :param ai_advice: 需人工确认项 AI 预审（仅 use_llm 生效）：生成建议与引文，供界面采纳/驳回
    :param skip_checkpoints: {要点id: 原因}（来自 AI 选包），这些要点直接记为“不适用”
    :param doc: 已加载的 Document（例如类型识别阶段已解析/OCR 过），传入则跳过重复 load_document
    :param progress: OCR 进度回调 progress(done, total, message)（仅当未传 doc 时生效）
    :param batch: T3 长文档上下文预算配置（dict / BatchConfig；仅正文 ≥ char_threshold 时生效）
    :param content_filter: 按文件内容筛选要点包（默认开）：剔除与内容明显不符的包（错域 / 类型无内容支持），
        剔除明细写入 meta["packs_dropped"] 与返回值 packs_filtered；若所选包全部被剔除则抛 ValueError
    :return: dict(name/path/channel/doc/clauses/findings/summary/meta/md/csv/docx/names/elapsed/llm_error/used_llm/ai_stats/batch_used/packs_filtered/content_info)
             （docx = 预审意见书 DOCX 字节流；names = 四导出文件名规范 {opinion_docx/opinion_md/ledger_csv/annotated_docx/annotated_pdf}）
    """
    channel = detect_channel(path)
    if not channel:
        raise ValueError(f"不支持的文件类型：{os.path.splitext(path)[1] or '(无扩展名)'}")
    t0 = time.time()
    if doc is None:
        doc = load_document(path, dpi=dpi, force_ocr=force_ocr, progress=progress)
    active_llm = bool(use_llm and llm is not None and getattr(llm, "enabled", False))
    _cl_llm = default_clause_llm_enabled() if clause_llm is None else bool(clause_llm)
    use_clause_llm = bool(active_llm and _cl_llm)
    if use_clause_llm and hasattr(llm, "begin_run"):
        try:
            llm.begin_run()  # 重置/启动本轮预算时钟，避免复用客户端时被上一份合同的过期预算拦截
        except Exception:
            pass
    clauses = parse_clauses(doc, llm=llm if use_clause_llm else None,
                            llm_every_line=use_clause_llm, progress=progress)
    skip_map = {str(k).strip(): str(v).strip() for k, v in (skip_checkpoints or {}).items() if str(k).strip()}

    # ---- 按文件内容筛选要点包：剔除错域 / 类型无内容支持的包
    cps = list(checkpoints or [])
    packs_filtered: List[dict] = []
    content_info: Dict[str, object] = {}
    kept_files: List[str] = []
    if content_filter and cps:
        pfiles: List[str] = []
        for cp in cps:
            pf = str(cp.get("_file") or "")
            if pf and pf not in pfiles:
                pfiles.append(pf)
        if pfiles:
            kept_files, dropped, content_info = content_pack_filter(doc, pfiles)
            if dropped:
                packs_filtered = dropped
                drop_set = {d["file"] for d in dropped}
                cps = [cp for cp in cps if str(cp.get("_file") or "") not in drop_set]
                if not cps:
                    why = "；".join(f"{d['label']}（{d['file']}）——{d['reason']}" for d in dropped)
                    raise ValueError(f"所选要点包均与文件内容不符，已全部剔除，无法审查：{why}")

    findings = run_audit(doc, clauses, cps, llm, use_llm=active_llm,
                         ai_review=bool(active_llm and ai_review),
                         ai_recheck_pass=bool(active_llm and ai_recheck_pass),
                         ai_advice=bool(active_llm and ai_advice),
                         skip_map=skip_map if active_llm else None,
                         batch=batch)
    summary = summarize(findings)
    _batch_cfg = batch_mod.BatchConfig.from_any(batch, llm=llm)
    _doc_chars = batch_mod.doc_text_chars(doc)
    _batch_used = bool(active_llm and _batch_cfg.enabled and _doc_chars >= int(_batch_cfg.char_threshold))
    ai_stat = {
        "reviewed": sum(1 for f in findings if getattr(f, "ai_reviewed", False)),
        "overturned": sum(1 for f in findings if getattr(f, "ai_overturned", False)),
        "upgraded": sum(1 for f in findings if getattr(f, "ai_upgraded", False)),
        "advised": sum(1 for f in findings if getattr(f, "ai_advised", False)),
        "advice_adopted": sum(1 for f in findings if getattr(f, "advice_applied", False)),
        "advice_rejected": sum(1 for f in findings if getattr(f, "advice_rejected", False)),
        "skipped": sum(1 for f in findings if f.cid in skip_map and f.status == ST_NA),
        "red_pending": sum(1 for f in findings if getattr(f, "llm_red_pending", False)),
        "suppressed": sum(1 for f in findings if getattr(f, "llm_suppressed", False)),
    }
    meta: Dict[str, str] = {"use_llm": "是" if active_llm else "否"}
    _cinfo = getattr(doc, "clause_info", {}) or {}
    if use_clause_llm:
        _fb = int(_cinfo.get("fallback_lines") or 0)
        _ctxt = (f"LLM 逐行判定 {int(_cinfo.get('lines') or 0)} 行（模型标注 {int(_cinfo.get('llm_labeled') or 0)} 行"
                 + (f"、规则兜底 {_fb} 行" if _fb else "")
                 + f"，{int(_cinfo.get('calls') or 0)} 次调用）→ 切分 {len(clauses)} 条")
        if _cinfo.get("fallback_to_rules"):
            _ctxt += "；" + (_cinfo.get("fallback_reason") or "已回退规则切分")
        meta["clause_llm"] = _ctxt
    if getattr(doc, "forced_ocr", False):
        _sty = (f"，原文本层样式回填 {getattr(doc, 'ocr_style_pages', 0)} 页" if getattr(doc, "ocr_style_pages", 0) else "")
        meta["ocr_mode"] = f"强制 OCR 逐页扫描（{getattr(doc, 'ocr_pages', 0)} 页{_sty}）"
    elif getattr(doc, "used_ocr", False):
        meta["ocr_mode"] = f"OCR 扫描件（{getattr(doc, 'ocr_pages', 0)} 页）"
    if ai_stat["reviewed"] or ai_stat["red_pending"] or ai_stat["suppressed"]:
        _rv = f"复核 {ai_stat['reviewed']} 条，改判 {ai_stat['overturned']} 条（误报降级）"
        if ai_stat["red_pending"]:
            _rv += f"；红线风险 AI 初判转人工确认 {ai_stat['red_pending']} 条（AI 不单独定红线）"
        if ai_stat["suppressed"]:
            _rv += f"；过报敏感要点转人工确认 {ai_stat['suppressed']} 条"
        meta["ai_review"] = _rv
    if ai_stat["upgraded"]:
        meta["ai_recheck_pass"] = (f"AI 反查通过项：升级 {ai_stat['upgraded']} 条（漏报反查；"
                                   "高等级改判为不合规，红线项转需人工确认）")
    if ai_stat["advised"]:
        _pending = max(0, ai_stat["advised"] - ai_stat["advice_adopted"] - ai_stat["advice_rejected"])
        meta["ai_advice"] = (f"AI 预审需人工确认项：建议 {ai_stat['advised']} 条，已采纳 {ai_stat['advice_adopted']} 条"
                             + (f"、已驳回 {ai_stat['advice_rejected']} 条" if ai_stat["advice_rejected"] else "")
                             + (f"、待人工评估 {_pending} 条" if _pending else ""))
    if ai_stat["skipped"]:
        meta["ai_skipped"] = f"{ai_stat['skipped']} 条（AI 判定产品形态/险种不适用，已计入“不适用”）"
    if meta_extra:
        meta.update(meta_extra)
    _vh = report_mod.version_hint(doc, meta)
    if _vh:
        meta["version_hint"] = _vh
    if packs_filtered:
        # 适用要点包 / 版本按过滤后的实际包重写（与 app、CLI 的 meta 格式一致：顿号分隔中文标签 / 版本号）
        pmap = {p["file"]: p for p in list_packs()}
        used_files = [f for f in (kept_files or []) if f]
        if used_files and all(f in pmap for f in used_files):
            meta["packs"] = "、".join(str(pmap[f].get("label") or f) for f in used_files)
            meta["version"] = "、".join(str(pmap[f].get("version") or "") for f in used_files)
        meta["packs_dropped"] = "；".join(
            f"{d['label']}（{d['file']}）——{d['reason']}" for d in packs_filtered)
    md = report_mod.to_markdown(doc, findings, summary, meta)
    csv_bytes = report_mod.to_csv_bytes(findings, meta)
    docx_bytes = report_mod.to_docx(doc, findings, summary, meta)
    names = report_mod.export_names(name or os.path.basename(path))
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
        "docx": docx_bytes,
        "names": names,
        "elapsed": round(time.time() - t0, 2),
        "llm_error": getattr(llm, "last_error", None) if llm else None,
        "used_llm": active_llm,
        "ai_stats": ai_stat,
        "batch_used": _batch_used,
        "doc_chars": _doc_chars,
        "packs_filtered": packs_filtered,
        "content_info": content_info,
        "clause_info": _cinfo,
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
