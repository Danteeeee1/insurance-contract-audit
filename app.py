# -*- coding: utf-8 -*-
"""保险合同条款智能预审助手（第一版）

运行：streamlit run app.py    →  http://localhost:9005
离线可用：解析/OCR/规则审查全部本地完成；默认强制 OCR 逐页扫描；大模型可选参与条款逐行识别、语义类要点与选包复核，可开关。
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import time
from datetime import datetime

import pandas as pd
import streamlit as st
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.classify import AI_ROUTE_VERSION, suggested_packs_for
from core.engine import ST_FAIL, ST_MISSING, ST_REVIEW, summarize
from core.llm import LLMClient
from core.loader import load_document
from core.ocr import engine_status
from core.pipeline import (
    CHANNEL_DOCX, CHANNEL_PDF, annotate_docx_file, annotate_pdf_file, classify_loaded, run_audit_file,
)
from core.registry import DATA_DIR, list_packs, load_checkpoints, load_regulations
from core import report as report_mod
from core import pack_admin as pack_admin_mod
from core import checkpoint_ai as checkpoint_ai_mod
from core import opinion_match as opinion_match_mod

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.yaml")
SAMPLE_DIR = os.path.join(DATA_DIR, "samples")
DOCX_SAMPLE_DIR = os.path.join(DATA_DIR, "samples", "step4", "docx")
CH_PDF = "PDF / 图片通道（批注版 PDF）"
CH_DOCX = "Word 文档通道（DOCX）"
DOCX_SAMPLE_LABELS = {
    "S4-01": "S4-01 公开底本转制（一手住房贷款 2024）",
    "S4-02": "S4-02 个人借款合同 · 已知问题版（主演示）",
    "S4-03": "S4-03 个人借款合同 · 修复版（对照）",
    "S4-04": "S4-04 变体 · 表格与自动编号",
    "S4-05": "S4-05 变体 · 缺条款",
    "S4-06": "S4-06 变体 · 超长条款",
}


def _docx_label(fn: str) -> str:
    return DOCX_SAMPLE_LABELS.get(fn[:5], fn)

st.set_page_config(page_title="合同条款智能预审助手", layout="wide")

CSS = """
<style>
.block-container {padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1500px;}
h1 {font-size: 1.55rem !important; font-weight: 600 !important; margin-bottom: .2rem;}
h2 {font-size: 1.15rem !important; font-weight: 600 !important;}
h3 {font-size: 1.0rem !important; font-weight: 600 !important;}
.small-note {color:#6b7280; font-size:.82rem; line-height:1.5;}
.tag {display:inline-block; padding:1px 7px; border-radius:6px; font-size:.75rem; margin-right:6px; border:1px solid #e5e7eb;}
.tag-red {background:#fdecec; color:#b42318; border-color:#f7c9c6;}
.tag-high {background:#fdf1e3; color:#b54708; border-color:#f6dcbd;}
.tag-mid {background:#eef4fb; color:#1d4ed8; border-color:#cfe0f7;}
.tag-low {background:#eef7f0; color:#166534; border-color:#cfe7d6;}
.tag-pass {background:#eef7f0; color:#166534; border-color:#cfe7d6;}
.tag-review {background:#f4f0fb; color:#5b21b6; border-color:#ddd2f2;}
.quote {background:#f8f9fb; border-left:3px solid #d0d5dd; padding:6px 10px; margin:4px 0;
        font-size:.86rem; color:#374151; border-radius:0 4px 4px 0;}
.basis {font-size:.82rem; color:#475467; margin:2px 0;}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)

LEVEL_TAG = {
    "红线": "tag tag-red",
    "高": "tag tag-high",
    "中": "tag tag-mid",
    "提示": "tag tag-low",
}
STATUS_TAG = {
    "不合规": "tag tag-red",
    "疑似缺失": "tag tag-high",
    "需人工确认": "tag tag-review",
    "通过": "tag tag-pass",
    "不适用": "tag tag-mid",
}


def load_config() -> dict:
    cfg = {
        "llm": {"api_key": "", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "enabled": True,
                "ai_select": True, "ai_review": True, "ai_recheck_pass": True, "ai_advice": True},
        "ocr": {"dpi": 220, "force": True},
        "clause": {"llm_every_line": True, "llm_batch_lines": 45},
        "batch": {"enabled": True, "char_threshold": 25000, "top_k": 8, "neighbor": 1,
                  "max_clauses": 25, "max_chars": 12000, "prompt_ratio": 0.8},
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = yaml.safe_load(f) or {}
            for k, v in user_cfg.items():
                if isinstance(v, dict):
                    cfg.setdefault(k, {}).update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    if os.environ.get("LLM_MOCK"):
        cfg["llm"]["mock_env"] = True  # 由 LLMClient 内部识别 LLM_MOCK=1；仅用于界面提示
    if os.environ.get("LLM_API_KEY"):
        cfg["llm"]["api_key"] = os.environ["LLM_API_KEY"]
    elif os.environ.get("DEEPSEEK_API_KEY"):
        cfg["llm"]["api_key"] = os.environ["DEEPSEEK_API_KEY"]
    if os.environ.get("LLM_BASE_URL"):
        cfg["llm"]["base_url"] = os.environ["LLM_BASE_URL"]
    if os.environ.get("LLM_MODEL"):
        cfg["llm"]["model"] = os.environ["LLM_MODEL"]
    return cfg


def cfg_save_llm(api_key: str, base_url: str, model: str,
                 ai_select: bool = True, ai_review: bool = True,
                 ai_recheck_pass: bool = True, ai_advice: bool = True,
                 clause_llm: bool = True):
    data = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except Exception:
            data = {}
    data.setdefault("llm", {})
    data["llm"].update({"api_key": api_key, "base_url": base_url, "model": model,
                        "ai_select": bool(ai_select), "ai_review": bool(ai_review),
                        "ai_recheck_pass": bool(ai_recheck_pass), "ai_advice": bool(ai_advice)})
    data.setdefault("clause", {})
    data["clause"]["llm_every_line"] = bool(clause_llm)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _make_llm_ex(use_llm: bool, cfg_llm: dict, api_key: str = "", base_url: str = "", model: str = ""):
    """按配置构造模型客户端并返回诊断：(client|None, info)。

    - llm.providers 有可用端点 → 用 providers（界面字段不参与）；
    - providers 全不可用但界面填了 API Key → 用界面 Key/Base URL/模型按单段配置兜底（info.fallback=True）；
    - providers 全不可用且界面没填 Key → None，并在 info.diag 说明各 provider 缺项与修复方式。
    """
    if not use_llm:
        return None, {"mode": "none", "fallback": False, "providers_present": False, "problems": [], "diag": ""}
    try:
        return LLMClient.from_ui_or_providers(cfg_llm, api_key=api_key, base_url=base_url, model=model)
    except Exception as exc:
        return None, {"mode": "none", "fallback": False, "providers_present": False, "problems": [],
                      "diag": f"模型客户端构造失败：{type(exc).__name__}: {exc}"}


def _make_llm(use_llm: bool, cfg_llm: dict, api_key: str = "", base_url: str = "", model: str = ""):
    """按配置构造模型客户端（含界面 API Key 兜底）；不可用返回 None。诊断用 _make_llm_ex。"""
    return _make_llm_ex(use_llm, cfg_llm, api_key, base_url, model)[0]


@st.cache_resource(show_spinner=False)
def _regs():
    return load_regulations()


@st.cache_resource(show_spinner=False)
def _packs():
    return list_packs()


def _load_cps(files: tuple):
    return load_checkpoints(list(files), _regs())


@st.cache_resource(show_spinner=False)
def _cp_meta():
    """全部要点的编号 → 等级/标题/包（供 AI 跳过清单展示与红线/高等级跳过确认）。"""
    cps = load_checkpoints([p["path"] for p in _packs()], _regs())
    return {c["id"]: {"level": c.get("level", ""), "title": c.get("title", ""),
                      "pack_id": c.get("_pack_id", "")} for c in cps}


def _skip_map_for(res, h: str = "", allow_high: bool = False) -> dict:
    """AI 跳过清单 → 实际生效的 {要点id: 原因}。

    逐条取消（skip_cancel_{h}_{cid}）优先；红线/高等级要点须 allow_high（人工确认）才生效。
    """
    if res is None:
        return {}
    meta = _cp_meta()
    out = {}
    for x in (getattr(res, "skip_checkpoints", None) or []):
        cid = x.get("id")
        if not cid:
            continue
        if h and st.session_state.get(f"skip_cancel_{h}_{cid}"):
            continue
        lvl = (meta.get(cid) or {}).get("level", "")
        if lvl in ("红线", "高") and not allow_high:
            continue
        out[cid] = x.get("reason", "")
    return out


def _refresh_result(r: dict) -> None:
    """采纳 AI 预审建议后刷新汇总、意见书、台账与已生成的批注版。"""
    findings = r["findings"]
    r["summary"] = summarize(findings)
    meta = dict(r.get("meta") or {})
    ai_st = r.setdefault("ai_stats", {})
    adv_n = sum(1 for f in findings if getattr(f, "ai_advised", False))
    adv_ok = sum(1 for f in findings if getattr(f, "advice_applied", False))
    adv_rj = sum(1 for f in findings if getattr(f, "advice_rejected", False))
    ai_st["advised"] = adv_n
    ai_st["advice_adopted"] = adv_ok
    ai_st["advice_rejected"] = adv_rj
    if adv_n:
        _pending = max(0, adv_n - adv_ok - adv_rj)
        meta["ai_advice"] = (f"AI 预审需人工确认项：建议 {adv_n} 条，已采纳 {adv_ok} 条"
                             + (f"、已驳回 {adv_rj} 条" if adv_rj else "")
                             + (f"、待人工评估 {_pending} 条" if _pending else ""))
    r["meta"] = meta
    r["md"] = report_mod.to_markdown(r["doc"], findings, r["summary"], meta)
    r["csv"] = report_mod.to_csv_bytes(findings, meta)
    r["docx"] = report_mod.to_docx(r["doc"], findings, r["summary"], meta)
    an = r.get("annot") or {}
    if an.get("data") and r.get("channel") == CHANNEL_PDF and r.get("path"):
        opts = r.get("annot_opts") or {}
        sts = (ST_FAIL, ST_MISSING, ST_REVIEW) if opts.get("with_review") else (ST_FAIL, ST_MISSING)
        try:
            r["annot"] = annotate_pdf_file(r["path"], r, statuses=sts,
                                           include_passed=bool(opts.get("include_passed")))
        except Exception as exc:
            r["annot"] = dict(an)
            r["annot"]["error"] = f"{type(exc).__name__}: {exc}"
    elif an.get("data") and r.get("channel") == CHANNEL_DOCX and r.get("path"):
        opts = r.get("annot_opts") or {}
        sts = (ST_FAIL, ST_MISSING, ST_REVIEW) if opts.get("with_review") else (ST_FAIL, ST_MISSING)
        try:
            r["annot"] = annotate_docx_file(r["path"], r, statuses=sts,
                                            include_passed=bool(opts.get("include_passed")))
        except Exception as exc:
            r["annot"] = dict(an)
            r["annot"]["error"] = f"{type(exc).__name__}: {exc}"


def _adopt_advice(r: dict, f, sug: str) -> None:
    """采纳 AI 预审建议：改状态、前置引文锚点、追加说明，并刷新导出。"""
    adv = getattr(f, "ai_advice", None) or {}
    ev = adv.get("evidence") or {}
    if ev:
        rest = [e for e in (f.evidence or []) if e != ev]
        f.evidence = [ev] + rest[:2]
    f.status = sug
    f.advice_applied = True
    f.llm_assisted = True
    try:
        f.confidence = float(adv.get("confidence") or 0.6)
    except Exception:
        f.confidence = 0.6
    f.anchor_kind = adv.get("anchor_kind") or f.anchor_kind
    quote = str(adv.get("quote") or "")
    f.detail = (f.detail or "") + (
        f"（已采纳 AI 预审建议，改判为{sug}：{adv.get('reason') or '—'}"
        + (f"；原文：{quote[:100]}" if quote else "") + "）")
    _refresh_result(r)


_SRC_LABEL = {
    "llm": "大模型选包（通读合同内容）",
    "rule": "离线规则自动选包（原版）",
    "rule+llm": "自动识别（规则+模型复核）",
    "rule+ai": "自动识别（规则+AI）",
    "manual": "人工确认/选定",
}


def _file_hash(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


def _state_id(uf, seen: dict) -> str:
    """UI 状态键：内容哈希 + 上传件唯一 ID（file_id），同内容重复上传也不会撞 key。"""
    base = _file_hash(uf.getvalue())
    fid = str(getattr(uf, "file_id", "") or "")[:8]
    sid = f"{base}_{fid}" if fid else base
    n = seen.get(sid, 0)
    seen[sid] = n + 1
    return sid if n == 0 else f"{sid}_{n}"


def _classify_upload(uf, dpi: int, force_ocr: bool, llm=None, llm_tag: str = "off",
                     ai_select: bool = False, offline_auto: bool = False, progress=None):
    """上传文件 → (内容哈希, ClassifyResult)。按「内容哈希 + 识别参数 + 模型」缓存，避免重复解析/OCR。

    缓存同时保存解析后的 Document，审查阶段直接复用（扫描件/图片不再二次 OCR，耗时减半）。
    offline_auto=True：使用原版离线规则自动选包（classify_document：门控/名称区/正文词频 + 内容过滤，不调用模型）；
    否则 ai_select=True：大模型通读合同正文内容选包（llm_select_packs），失败不回退离线匹配。
    """
    data = uf.getvalue()
    h = _file_hash(data)
    tag = f"{llm_tag}|dpi{dpi}|ocr{int(bool(force_ocr))}|off{int(bool(offline_auto))}"
    cache = st.session_state.setdefault("route_cache", {})
    ent = cache.get(h)
    if ent is None or ent.get("tag") != tag:
        tmp = os.path.join(tempfile.gettempdir(), f"ia_cls_{h}_{os.path.basename(uf.name)}")
        with open(tmp, "wb") as f:
            f.write(data)
        try:
            doc = load_document(tmp, dpi=dpi, force_ocr=force_ocr, progress=progress)
            if offline_auto:
                res = classify_loaded(doc, llm=None, ai_select=False)
            else:
                res = classify_loaded(doc, llm=llm, ai_select=ai_select)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        cache[h] = {"tag": tag, "llm_tag": llm_tag, "result": res, "doc": doc}
        # 结果变化 → 重置该文件的选包、确认与 AI 跳过状态
        for k in list(st.session_state.keys()):
            ks = str(k)
            if ks in (f"route_packs_{h}", f"route_ok_{h}", f"route_override_{h}", f"skip_ok_{h}") \
                    or ks.startswith((f"skip_cancel_{h}_", f"route_packs_{h}_", f"route_ok_{h}_",
                                      f"route_override_{h}_", f"skip_ok_{h}_")):
                st.session_state.pop(k, None)
    return h, cache[h]["result"]


def _pick_candidate(widget_key: str, ok_key: str, files: list):
    """候选按钮回调：把“通用包 + 候选业务包”填入该文件选包并标记已确认。"""
    st.session_state[widget_key] = list(files)
    st.session_state[ok_key] = True


def _route_type_label(route, stem_label: dict) -> str:
    if route is None:
        return "手动选包"
    labels = [stem_label.get(p, p) for p in (route.business_packs or [])]
    if labels:
        return " + ".join(labels)
    if route.gate == "非合同":
        return "疑似非合同"
    if route.gate == "文本不足":
        return "文本不足"
    if route.gate == "存疑":
        return "类型存疑"
    if route.domain == "保险":
        return "保险合同（未匹配业务包）"
    if route.domain == "银行":
        return "银行合同（未匹配业务包）"
    if route.domain == "混合":
        return "混合类型（人工指定）"
    return "未识别类型（人工指定）"


# ---------------------------------------------------------------------- header & 通道
st.markdown("# 合同条款智能预审助手")
st.markdown(
    '<div class="small-note">上传合同 <b>PDF / 图片</b> 或 <b>Word（.docx）</b> → 大模型通读合同内容选择要点包（可逐份改选）→ '
    '系统给出预审意见：结论锚定原文（PDF 为页码+坐标框，DOCX 为段落号+字符区间）、依据可回溯、风险分级。'
    '<b>机器预审意见须经审查人员复核</b>，不构成法律意见。</div>',
    unsafe_allow_html=True,
)
st.write("")
channel_label = st.radio(
    "审查通道", [CH_PDF, CH_DOCX], index=0, horizontal=True, key="doc_channel",
    label_visibility="collapsed",
    help="两条通道共用同一审查内核与要点包，解析与导出各自独立：PDF / 图片通道保留批注版 PDF；"
         "Word 通道直接解析段落、表格与自动编号，并输出批注版 DOCX（标准 Word 批注）。",
)
channel = CHANNEL_DOCX if channel_label.startswith("Word") else CHANNEL_PDF
st.caption(
    "当前通道：PDF / 图片 → 证据 = 页码 + 坐标框；四导出：意见书 DOCX / 意见书 Markdown / 台账 CSV / 批注版 PDF（原件不动）"
    if channel == CHANNEL_PDF else
    "当前通道：Word（DOCX）→ 证据 = 段落号 + 字符区间（表格内段落带 tbl 地址）；四导出：意见书 DOCX / 意见书 Markdown / 台账 CSV / 批注版 DOCX（原件不动）"
)

# ---------------------------------------------------------------------- sidebar
cfg = load_config()
regs = _regs()
packs = _packs()
stem_label = {os.path.splitext(p["file"])[0]: p["label"] for p in packs}
pack_map = {p["file"]: f"{p['label']}（{p['count']} 条 / v{p['version']}）" for p in packs}

with st.sidebar:
    st.markdown("### 审查配置")
    route_mode = st.radio(
        "选包方式", ["自动识别（推荐）", "手动指定"], index=0, horizontal=True,
        help="自动：由大模型通读合同正文内容选择要点包（通用包随领域自动带 + 业务包），可逐份增删；"
             "不使用离线词表/词频匹配来选包。模型未启用或失败时不自动选包，需手动指定。"
             "手动：完全由人工选择要点包（审查前仍会做内容一致性的提示性过滤）。",
    )
    auto_mode = route_mode.startswith("自动")

    if auto_mode:
        auto_engine = st.radio(
            "自动选包方式",
            ["大模型通读合同内容（推荐）", "离线规则匹配（原版）"],
            index=0, horizontal=True, key="auto_engine",
            help="大模型：由模型通读合同正文全文（超长分段通读后汇总）选择要点包，逐字引文回验，失败不回退规则；"
                 "离线规则：原版离线自动选包（门控 + 名称区命中 + 正文词频 + 内容过滤），不调用大模型，可完全离线运行。",
        )
        auto_offline = auto_engine.startswith("离线")
        auto_llm = not auto_offline
    else:
        auto_offline = False
        auto_llm = False

    if auto_mode:
        sel_packs = []
        if auto_offline:
            st.caption("自动模式（离线规则匹配·原版）：使用门控 + 名称区命中 + 正文词频选择要点包（通用包随领域自动带），"
                       "审查前按文件内容过滤要点包；不调用大模型，可完全离线运行。")
        else:
            st.caption("自动模式（大模型通读合同内容）：通读合同正文全文后选择要点包（通用包随领域自动带，业务包最多 3 个）；"
                       "模型不可用或失败时不回退规则，需重试或切换手动指定/离线规则匹配。")
    else:
        default_files = [f for f in ("common.yaml", "critical_illness.yaml") if f in pack_map]
        sel_packs = st.multiselect(
            "适用要点包",
            options=list(pack_map.keys()),
            default=default_files,
            format_func=lambda x: pack_map[x],
            help="保险合同：通用条款合规 + 对应险种包；银行合同：银行合同通用条款 + 借款/担保/信用卡业务包。",
        )

    st.markdown("---")
    if channel == CHANNEL_PDF:
        st.markdown("### 文档与 OCR（PDF 通道）")
        force_ocr = st.checkbox("强制 OCR 逐页扫描全部文件（默认开）", value=bool(cfg["ocr"].get("force", True)),
                                help="无论 PDF 是否含文本层，每一页都走本地 OCR，文字以 OCR 结果为准；"
                                     "若原件含文本层，会自动按其位置回填加粗/底纹/字号样式（用于“显著提示”类检查）。"
                                     "关闭后仅扫描件走 OCR（电子文本 PDF 直接读字层）。图片文件始终走 OCR；"
                                     "Word（DOCX）为原生数字文本，解析方式不变。")
        dpi = st.select_slider("OCR 渲染 DPI", options=[150, 220, 300, 360], value=int(cfg["ocr"].get("dpi", 220)),
                               help="字号小、扫描质量差时提高 DPI；代价是耗时线性增加。")

        st.markdown("---")
        st.markdown("### 批注版 PDF（PDF 通道）")
        annotate_on = st.checkbox("输出批注版（原件不动，另存副本）", value=True,
                                  help="在原件副本上逐条框选命中条款 + 页边便签（含结论/依据/修改建议），"
                                       "文首置顶「预审批注摘要」页；可用阅读器「注释」面板逐条采纳或删除。")
        annotate_review = st.checkbox("同时批注「需人工确认」项", value=True, disabled=not annotate_on,
                                      help="默认同时框选“不合规 + 疑似缺失 + 需人工确认”（需人工确认框相关条款并注明供人工核对）；"
                                           "取消勾选后仅框选不合规、疑似缺失（需人工确认仍写入摘要清单）。")
        annotate_all = st.checkbox("连「通过」项也批注", value=False, disabled=not annotate_on,
                                   help="默认已批注不合规、疑似缺失、需人工确认；一般无需勾选。")
    else:
        force_ocr, dpi = False, 220
        st.markdown("### Word 文档解析（DOCX 通道）")
        st.caption("直接读取段落、表格单元格与 numbering.xml 自动编号（如“第四条”“1、”），按「段落号 + 字符区间」锚定，"
                   "不依赖 OCR 与页码。批注版 DOCX 使用 Word 标准批注（comments.xml），锚到被命中句子（表格内段落同样可锚）。")
        annotate_on = st.checkbox("输出批注版 DOCX（原件不动，另存副本）", value=True, key="annot_docx_on",
                                  help="在原件副本上用 Word 批注写回：固定四行（【等级·要点编号】/结论/依据/建议），"
                                       "锚定到命中句子；python-docx 1.2 标准批注，Word/WPS 侧边栏可见。")
        annotate_review = st.checkbox("同时批注「需人工确认」项", value=True, disabled=not annotate_on,
                                      key="annot_docx_review",
                                      help="默认同时批注“不合规 + 疑似缺失 + 需人工确认”；取消勾选后仅批注不合规、疑似缺失。")
        annotate_all = st.checkbox("连「通过」项也批注", value=False, disabled=not annotate_on,
                                   key="annot_docx_all", help="默认已批注问题项与需人工确认；一般无需勾选。")

    st.markdown("---")
    st.markdown("### 大模型（可选）")
    use_llm = st.toggle("启用语义审查", value=bool(cfg["llm"].get("enabled", True)),
                        help="关闭后仅为规则引擎结果，语义类要点自动转为人工确认。")
    ai_select_on = st.toggle(
        "由大模型读取合同内容选包（替代离线匹配）",
        value=bool(cfg["llm"].get("ai_select", True)),
        disabled=(not use_llm) or (not auto_mode) or auto_offline,
        help="自动选包方式选择“大模型通读合同内容”时生效：模型通读合同正文全文（含标题、当事人、责任/借款/信用卡等条款），"
             "从 12 个要点包目录中选择适用业务包并标出不适用要点；quote 必须逐字回验原文。长合同超上下文时按段通读后再汇总。"
             "若需原版离线规则选包，请切换上方「自动选包方式 → 离线规则匹配（原版）」。",
    )
    ai_review_on = st.toggle(
        "AI 复核规则结论（降低误报）",
        value=bool(cfg["llm"].get("ai_review", True)),
        disabled=not use_llm,
        help="对规则引擎判出的“不合规/疑似缺失”再由模型对照原文逐条复核：只有给出可回验原文"
             "（numeric 还需回验数值）才改判为通过/不适用/需人工确认，否则维持规则结论。",
    )
    ai_recheck_on = st.toggle(
        "AI 反查规则通过项（降低漏报）",
        value=bool(cfg["llm"].get("ai_recheck_pass", True)),
        disabled=not use_llm,
        help="对“红线/高”等级且规则判“通过”的可机检要点（numeric / keyword_absent / pair_conflict）做反向抽检："
             "只有给出可回验引文且命中要点要件才升级；高等级改判为不合规，红线项转需人工确认。",
    )
    ai_advice_on = st.toggle(
        "AI 预审需人工确认项",
        value=bool(cfg["llm"].get("ai_advice", True)),
        disabled=not use_llm,
        help="对最终仍为“需人工确认”的要点（不含排版显著性/数值类）生成 AI 预审建议：建议结论 + 置信度 + 原文引文；"
             "不会自动生效，结果卡中可逐条「采纳 / 驳回」，采纳后才更新结论、意见书与台账。",
    )
    clause_llm_on = st.toggle(
        "条款识别逐行由 LLM 参与",
        value=bool((cfg.get("clause") or {}).get("llm_every_line", True)),
        disabled=not use_llm,
        help="条款切分前把正文每一行（已剔除目录行）交给模型逐行判定角色：章/节/条款起始/标题折行/正文/非正文；"
             "按批提交（每批约 45 行），每一行都必须拿到模型标签，缺失行自动补问，仍失败的行退回规则兜底。"
             "全部失败或明显退化时自动回退规则切分并在结果中说明。"
             "开启后每份合同会增加若干次模型调用（耗时随行数增长）；关闭后条款识别仅用规则。",
    )
    ai_select_eff = bool(use_llm and auto_mode and ai_select_on and not auto_offline)
    ai_review_eff = bool(use_llm and ai_review_on)
    ai_recheck_eff = bool(use_llm and ai_recheck_on)
    ai_advice_eff = bool(use_llm and ai_advice_on)
    clause_llm_eff = bool(use_llm and clause_llm_on)
    if use_llm:
        st.caption(
            "AI 增强：" + ("大模型读合同选包（生效）" if ai_select_eff else
                           ("离线规则选包（原版）" if auto_offline else "大模型选包（未开启/不生效）"))
            + (" · 规则结论复核" if ai_review_eff else " · 规则结论复核（关）")
            + (" · 通过项反查" if ai_recheck_eff else " · 通过项反查（关）")
            + (" · 人工项预审" if ai_advice_eff else " · 人工项预审（关）")
            + (" · 条款逐行识别" if clause_llm_eff else " · 条款逐行识别（关）")
        )
    else:
        st.caption("未启用大模型：仅规则引擎结果，语义类要点转人工确认。")
    api_key = st.text_input("DeepSeek API Key", value=cfg["llm"].get("api_key", ""), type="password",
                            help="仅保存在本机 config.yaml，不会上传到第三方。")
    with st.expander("模型参数", expanded=False):
        base_url = st.text_input("Base URL", value=cfg["llm"].get("base_url", "https://api.deepseek.com"),
                                 key="base_url_input")
        model = st.text_input("模型名", value=cfg["llm"].get("model", "deepseek-chat"), key="model_input")
        c_save, c_test = st.columns(2)
        if c_save.button("保存到本机配置", use_container_width=True):
            cfg_save_llm(api_key, base_url, model, ai_select_on, ai_review_on, ai_recheck_on, ai_advice_on,
                         clause_llm_on)
            st.success("已保存到 config.yaml")
            if isinstance((cfg["llm"] or {}).get("providers"), list) and any(bool(x) for x in (cfg["llm"] or {}).get("providers")):
                st.info("注意：config.yaml 仍包含 llm.providers，保存的 API Key 仅在 providers 全部不可用时作为兜底生效；"
                        "如需固定使用本次保存的单段配置，请删除 llm.providers 整段。")
        if c_test.button("测试 API 连接", use_container_width=True, key="test_llm_btn",
                         help="向当前 Base URL 发送一次最小请求（max_tokens=5，不发送合同内容），"
                              "验证 API 地址、Key 与模型名是否可用"):
            _tc_client, _tc_info = _make_llm_ex(True, cfg["llm"], api_key, base_url, model)
            if _tc_client is None:
                st.warning(_tc_info.get("diag")
                           or "请先填写 API Key（或配置 llm.providers / 环境变量 LLM_API_KEY）再测试连接。")
            else:
                if _tc_info.get("diag"):
                    st.info(_tc_info["diag"])
                with st.spinner("正在测试 API 连接…"):
                    try:
                        _tc = _tc_client.test_connection()
                    except Exception as exc:
                        _tc = {"ok": False, "message": f"{type(exc).__name__}: {exc}", "endpoint": ""}
                if _tc.get("ok"):
                    st.success(f"连接成功：{_tc.get('model')}（{_tc.get('latency_ms', 0)} ms）｜{_tc.get('message')}")
                else:
                    st.error(f"连接失败：{_tc.get('message')}")
                if _tc.get("endpoint"):
                    st.caption(f"测试地址：{_tc['endpoint']}（本次测试不保存配置；如需长期生效请点「保存到本机配置」）")
    _sb_llm, _sb_info = _make_llm_ex(use_llm, cfg["llm"], api_key, base_url, model)
    if use_llm and _sb_info.get("diag"):
        if _sb_info.get("fallback"):
            st.info("界面 API Key 兜底生效：" + _sb_info["diag"])
        else:
            st.warning(_sb_info["diag"])
    st.markdown("---")
    ocr_state = engine_status()
    st.caption(
        f"OCR 引擎：{'可用' if ocr_state['available'] else '不可用'}（{ocr_state['backend']}"
        + (f"，{ocr_state['threads']} 线程防自旋" if ocr_state.get("threads") else "")
        + (f"，单页超时 {ocr_state['timeout_sec']:.0f}s 自动跳过" if ocr_state.get("timeout_sec") else "")
        + "）"
    )
    if ocr_state.get("stalled") or ocr_state.get("last_error"):
        st.caption(f"OCR 最近异常：{ocr_state.get('last_error') or '引擎已挂起'}（已自动跳过 OCR 并退回文本层，可重新运行或重启服务恢复）")
    if not ocr_state["available"]:
        st.warning("OCR 依赖未就绪，扫描件将无法识别。请执行：pip install rapidocr-onnxruntime")
    st.caption("解析、OCR、规则判定均在本机完成，断网可用。")

# ---------------------------------------------------------------------- tabs
tab_run, tab_reg, tab_pack, tab_opinion, tab_claim, tab_about = st.tabs(
    ["审查结果", "法规依据索引", "要点包", "意见匹配", "销售口径核查", "使用说明"]
)

# =============================================================== 审查结果
with tab_run:
    if channel == CHANNEL_PDF:
        uploaded = st.file_uploader(
            "上传合同文件（PDF / 图片，可多选）",
            type=["pdf", "png", "jpg", "jpeg", "bmp", "tif", "tiff"],
            accept_multiple_files=True, key="upload_pdf",
        )
        samples = [f for f in os.listdir(SAMPLE_DIR) if f.lower().endswith(".pdf")] if os.path.isdir(SAMPLE_DIR) else []
        docx_samples, docx_dir = [], ""
    else:
        uploaded = st.file_uploader(
            "上传 Word 合同（.docx，可多选）",
            type=["docx"], accept_multiple_files=True, key="upload_docx",
        )
        samples = []
        docx_dir = DOCX_SAMPLE_DIR
        docx_samples = sorted(f for f in os.listdir(docx_dir) if f.lower().endswith(".docx")) if os.path.isdir(docx_dir) else []
    pack_files = list(pack_map.keys())

    # ---- 自动模式：上传即识别 → 逐份结果卡（选包可增删；低置信/非合同须确认）
    auto_ready = True
    llm_aux = _make_llm(use_llm, cfg["llm"], api_key, base_url, model)
    llm_tag = (f"{llm_aux.identity()}|sel{int(ai_select_eff)}|off{int(auto_offline)}|{AI_ROUTE_VERSION}"
               if llm_aux is not None else f"off|off{int(auto_offline)}")
    if auto_mode and uploaded:
        if auto_offline:
            st.markdown("#### ① 识别与选包（离线规则匹配 · 原版，逐份确认）")
            st.caption("使用原版离线规则自动选包：门控 → 名称区命中 / 正文词频 → 领域通用包 + 业务包；"
                       "审查前按文件内容过滤要点包；不调用大模型，可完全离线运行。")
        elif ai_select_eff:
            st.markdown("#### ① 识别与选包（大模型通读合同内容，逐份确认）")
            st.caption("由大模型直接阅读合同正文全文（超长合同按段通读后汇总）选择要点包，并标出因产品形态/险种不适用而跳过的要点；"
                       "模型失败/引文回验不过时不回退规则，需重试或手动指定，或切到「离线规则匹配（原版）」。")
        else:
            st.markdown("#### ① 识别与选包（需手动指定）")
            st.caption("自动选包由大模型读取合同内容完成；当前未启用大模型或已关闭选包开关，自动选包不可用。"
                       "请启用大模型、切换「自动选包方式 → 离线规则匹配（原版）」，或切换侧栏「选包方式 → 手动指定」。")
            st.warning("未启用/未开启大模型选包：不会使用离线匹配兜底，请在下方逐份手动选择要点包并勾选确认。")
        _seen_ids = {}
        for uf in uploaded:
            cph = st.empty()
            _base, res = _classify_upload(
                uf, dpi, force_ocr, None if auto_offline else (llm_aux if ai_select_eff else None),
                llm_tag, (not auto_offline), offline_auto=auto_offline,
                progress=lambda done, total, msg, _n=uf.name: cph.info(
                    f"识别中：{_n}｜{msg}" + (f"（{done}/{total}）" if total > 1 else "")))
            cph.empty()
            h = _state_id(uf, _seen_ids)
            wk, ok_key = f"route_packs_{h}", f"route_ok_{h}"
            if wk not in st.session_state:
                st.session_state[wk] = list(res.packs)
            if ok_key not in st.session_state:
                st.session_state[ok_key] = bool(res.packs) and not res.needs_confirm
            with st.container(border=True):
                conf_tag = {"高": "tag tag-pass", "中": "tag tag-mid", "低": "tag tag-high"}.get(res.confidence, "tag")
                gate_flag = "" if res.gate == "合同" else f'<span class="tag tag-red">{res.gate}</span>'
                st.markdown(
                    f'**{uf.name}**　<span class="small-note">{max(1, round(uf.size / 1024))} KB</span>　{gate_flag}'
                    f'<span class="tag">{res.domain}</span><span class="{conf_tag}">置信度 {res.confidence}</span>'
                    f'<span class="tag">{_SRC_LABEL.get(res.source, res.source)}</span>',
                    unsafe_allow_html=True,
                )
                b_labels = [stem_label.get(p, p) for p in (res.business_packs or [])]
                if b_labels:
                    extra = f"（主类型：{stem_label.get(res.primary, res.primary)}）" if len(b_labels) > 1 else ""
                    st.markdown(f"识别结果：**{' + '.join(b_labels)}**{extra}")
                elif res.gate == "合同" and res.packs:
                    g_labels = [stem_label.get(os.path.splitext(p)[0], p) for p in res.packs]
                    st.markdown(f"识别结果：**仅通用包（{' + '.join(g_labels)}）**，不附加业务包（可人工增选）")
                else:
                    st.markdown("识别结果：**未自动选定业务包**（见下方依据，请人工选包）")
                bits = []
                th = (res.evidence or {}).get("title_hits") or []
                if th:
                    bits.append("名称命中：" + "、".join(f"{x['term']}" for x in th))
                strong = (res.evidence or {}).get("strong") or {}
                if strong:
                    bits.append("域特征词：" + "；".join(f"{k} {len(v)} 种" for k, v in strong.items()))
                rules = (res.evidence or {}).get("rules") or []
                if rules:
                    bits.append("规则：" + ",".join(rules))
                if bits:
                    st.caption(" ｜ ".join(bits))
                for note in ((res.evidence or {}).get("notes") or [])[:4]:
                    st.caption("· " + note)
                ai_info = (res.evidence or {}).get("ai") or {}
                if ai_info:
                    if ai_info.get("ok"):
                        ai_packs = "、".join(stem_label.get(p, p) for p in (ai_info.get("packs") or [])) or "仅通用包"
                        _mode_txt = (f"分段通读全文 {ai_info.get('chunks', 1)} 段"
                                     if ai_info.get("mode") == "chunked" else "通读合同全文")
                        ev_tip = f" ｜ 依据：{str(ai_info.get('evidence') or '')[:60]}" if ai_info.get("evidence") else ""
                        st.caption(f"大模型选包（{_mode_txt}）：{ai_packs} ｜ {ai_info.get('reason') or '—'}{ev_tip}")
                        sk = res.skip_checkpoints or []
                        if sk:
                            meta_sk = _cp_meta()
                            high_sk = [x for x in sk if (meta_sk.get(x["id"]) or {}).get("level") in ("红线", "高")]
                            with st.expander(f"AI 跳过要点（{len(sk)} 条，可逐条取消）", expanded=bool(high_sk)):
                                st.caption("勾选“取消跳过”后，该要点不按 AI 跳过处理，仍由规则引擎与适用性矩阵判定；"
                                           "红线/高等级要点须确认后才生效，否则也会由规则判定。")
                                for x in sk:
                                    m = meta_sk.get(x["id"]) or {}
                                    lv = m.get("level", "")
                                    st.checkbox(
                                        f"取消跳过：{x['id']}｜{lv or '—'}｜{m.get('title', '')} —— {x.get('reason', '')}",
                                        key=f"skip_cancel_{h}_{x['id']}")
                            if high_sk:
                                st.warning(f"AI 建议跳过 {len(high_sk)} 条红线/高等级要点（"
                                           + "、".join(x["id"] for x in high_sk[:6])
                                           + ("…" if len(high_sk) > 6 else "")
                                           + "）；未经人工确认前不生效，将由规则重新判定。")
                                st.checkbox("我已核对理由，确认跳过上述红线/高等级要点", key=f"skip_ok_{h}")
                    else:
                        st.warning(f"大模型选包失败：{ai_info.get('error') or '模型未返回有效结果'}"
                                   "（未回退离线匹配；请检查模型配置后重试，或在下方手动选择要点包并勾选确认）")
                alts = res.alternatives or []
                if alts and res.needs_confirm:
                    st.caption("候选（点击填入「通用包 + 该业务包」）：")
                    cols = st.columns(min(len(alts), 4))
                    for i, a in enumerate(alts[:4]):
                        lab = a.get("label") or stem_label.get(a.get("pack", ""), a.get("pack", ""))
                        src_tag = "名称" if a.get("source") == "title" else "正文"
                        cols[i].button(
                            f"{lab}（{src_tag}·{a.get('score', 0)}）", key=f"cand_{h}_{a.get('pack')}",
                            use_container_width=True, on_click=_pick_candidate,
                            args=(wk, ok_key, suggested_packs_for(a.get("pack", ""), packs=packs)),
                        )
                st.multiselect(
                    "本文件适用要点包（可增删；通用包可取消）", options=pack_files,
                    format_func=lambda x: pack_map[x], key=wk,
                )
                _sel_now = list(st.session_state.get(wk) or [])
                if res.gate == "合同" and res.packs and set(_sel_now) != set(res.packs):
                    st.warning("所选要点包与自动识别结果不一致（识别结果："
                               + "、".join(stem_label.get(os.path.splitext(x)[0], x) for x in res.packs)
                               + "）。如为有意改选，请勾选确认。")
                    st.checkbox("我已核对，确认按当前所选要点包审查（与自动识别结果不一致）",
                                key=f"route_override_{h}")
                if res.needs_confirm:
                    st.checkbox("我已核对依据并确认该文件的选包（低置信 / 非合同 / 追加包 / AI 调整须人工确认）", key=ok_key)
            sel_now = list(st.session_state.get(wk) or [])
            if not sel_now:
                auto_ready = False
            if res.needs_confirm and not st.session_state.get(ok_key):
                auto_ready = False
            if (res.gate == "合同" and res.packs and set(sel_now) != set(res.packs)
                    and not st.session_state.get(f"route_override_{h}")):
                auto_ready = False

    c1, c2, c3 = st.columns([1.2, 1, 3])
    with c1:
        run_disabled = (not uploaded) or (not auto_ready if auto_mode else not sel_packs)
        run_btn = st.button("开始审查", type="primary", use_container_width=True, disabled=run_disabled,
                            key=f"run_{channel}")
    with c2:
        if channel == CHANNEL_PDF:
            use_sample = st.button("用内置样例试跑", use_container_width=True,
                                   disabled=(False if auto_mode else not sel_packs))
        else:
            use_sample = st.button("用内置 DOCX 样例试跑", use_container_width=True,
                                   disabled=(not docx_samples) or (False if auto_mode else not sel_packs))
    docx_pick = ""
    with c3:
        if channel == CHANNEL_PDF:
            st.caption("内置样例：" + "、".join(samples) if samples else "未找到样例文件")
        elif docx_samples:
            default_idx = next((i for i, f in enumerate(docx_samples) if f.startswith("S4-02")), 0)
            docx_pick = st.selectbox(
                "内置 DOCX 样例（S4-01–S4-06，合成测试样例 · 非真实合同）", docx_samples,
                index=default_idx, format_func=_docx_label, key="docx_sample_pick",
            )
        else:
            st.caption("未找到 DOCX 样例（data/samples/step4/docx/）")

    if run_btn or use_sample:
        plans = []
        if use_sample and channel == CHANNEL_PDF and samples:
            pick = [s for s in samples if "text" in s][:1] or samples[:1]
            for nm in pick:
                p = os.path.join(SAMPLE_DIR, nm)
                if auto_mode:
                    ph0 = st.empty()
                    try:
                        doc0 = load_document(
                            p, dpi=dpi, force_ocr=force_ocr,
                            progress=lambda done, total, msg, _n=nm: ph0.info(
                                f"识别中：{_n}｜{msg}" + (f"（{done}/{total}）" if total > 1 else "")))
                    finally:
                        ph0.empty()
                    if auto_offline:
                        res0 = classify_loaded(doc0, llm=None, ai_select=False)
                    else:
                        res0 = classify_loaded(doc0, llm=llm_aux if ai_select_eff else None, ai_select=True)
                    files0 = list(res0.packs)
                    plans.append({"name": nm, "path": p, "files": files0, "route": res0,
                                  "skip": _skip_map_for(res0), "doc": doc0,
                                  "source": res0.source if files0 == list(res0.packs) else "manual"})
                else:
                    plans.append({"name": nm, "path": p, "files": list(sel_packs), "route": None, "source": "manual"})
        elif use_sample and channel == CHANNEL_DOCX and docx_samples:
            nm = docx_pick or docx_samples[0]
            p = os.path.join(docx_dir, nm)
            if auto_mode:
                doc0 = load_document(p)
                if auto_offline:
                    res0 = classify_loaded(doc0, llm=None, ai_select=False)
                else:
                    res0 = classify_loaded(doc0, llm=llm_aux if ai_select_eff else None, ai_select=True)
                files0 = list(res0.packs)
                plans.append({"name": nm, "path": p, "files": files0, "route": res0,
                              "skip": {x["id"]: x.get("reason", "") for x in (res0.skip_checkpoints or [])},
                              "doc": doc0,
                              "source": res0.source if files0 == list(res0.packs) else "manual"})
            else:
                plans.append({"name": nm, "path": p, "files": list(sel_packs), "route": None, "source": "manual"})
        elif auto_mode:
            _seen_ids = {}
            for uf in uploaded:
                data = uf.getvalue()
                h = _state_id(uf, _seen_ids)
                ent = (st.session_state.get("route_cache") or {}).get(_file_hash(data))
                if not ent:
                    st.warning(f"{uf.name} 的识别结果已失效，请重新上传。")
                    continue
                res = ent["result"]
                files = list(st.session_state.get(f"route_packs_{h}") or res.packs or [])
                src = res.source if files == list(res.packs) else "manual"
                skip = _skip_map_for(res, h, allow_high=bool(st.session_state.get(f"skip_ok_{h}")))
                tmp = os.path.join(tempfile.gettempdir(), f"ia_{int(time.time() * 1000)}_{uf.name}")
                with open(tmp, "wb") as f:
                    f.write(data)
                plans.append({"name": uf.name, "path": tmp, "files": files, "route": res,
                              "source": src, "skip": skip, "doc": ent.get("doc")})
        else:
            for uf in uploaded:
                tmp = os.path.join(tempfile.gettempdir(), f"ia_{int(time.time() * 1000)}_{uf.name}")
                with open(tmp, "wb") as f:
                    f.write(uf.getbuffer())
                plans.append({"name": uf.name, "path": tmp, "files": list(sel_packs), "route": None, "source": "manual"})

        if not plans:
            st.warning("请先上传文件，或使用内置样例。")
        elif any(not p["files"] for p in plans):
            st.warning("存在未选择任何要点包的文件，请先完成选包。")
        else:
            llm, _run_llm_info = _make_llm_ex(use_llm, cfg["llm"], api_key or "", base_url, model) if use_llm else (None, {})
            if use_llm and llm is None:
                st.info(_run_llm_info.get("diag")
                        or "未配置可用的模型（API Key / llm.providers / 环境变量均不可用），本次仅运行规则引擎。")

            rb = st.session_state.get("results_by_channel")
            if not isinstance(rb, dict):
                rb = {}
                st.session_state["results_by_channel"] = rb
            results = []
            failures = []  # 批量中未完成的文件（单文件失败不中断其他文件）
            prog = st.progress(0.0, text="准备中…")
            for i, plan in enumerate(plans):
                name, path, files = plan["name"], plan["path"], plan["files"]
                route, src = plan["route"], plan["source"]
                prog.progress(i / len(plans), text=f"解析中：{name}")
                type_label = _route_type_label(route, stem_label)
                conf = route.confidence if route is not None else "—"
                src_label = _SRC_LABEL.get(src, src)
                meta_extra = {
                    "packs": "、".join(pack_map[f].split("（")[0] for f in files if f in pack_map),
                    "version": "、".join(next((p["version"] for p in packs if p["file"] == f), "") for f in files),
                    "contract_type": type_label,
                    "confidence": conf,
                    "route_source": src_label,
                }
                try:
                    cps = _load_cps(tuple(files))
                    prog.progress((i + 0.55) / len(plans), text=f"审查中：{name}")

                    def _on_ocr(done, total, msg, _i=i, _n=len(plans), _name=name):
                        frac = (_i + 0.05 + 0.45 * (done / max(1, total))) / _n
                        prog.progress(min(frac, (_i + 0.5) / _n), text=f"{_name}：{msg}")

                    r = run_audit_file(path, cps, name=name, dpi=dpi, force_ocr=force_ocr,
                                       llm=llm, use_llm=bool(llm and llm.enabled), meta_extra=meta_extra,
                                       ai_review=bool(llm and llm.enabled and ai_review_eff),
                                       ai_recheck_pass=bool(llm and llm.enabled and ai_recheck_eff),
                                       ai_advice=bool(llm and llm.enabled and ai_advice_eff),
                                       skip_checkpoints=plan.get("skip"),
                                       doc=plan.get("doc"), progress=_on_ocr,
                                       batch=cfg.get("batch"), clause_llm=clause_llm_eff,
                                       content_filter=(not auto_mode) or auto_offline)
                except Exception as exc:  # 单文件失败不中断其他文件
                    failures.append({"file": name, "stage": "解析 / 审查",
                                     "error": f"{type(exc).__name__}: {exc}"})
                    st.warning(f"{name} 审查失败（已跳过，不影响其他文件）：{type(exc).__name__}: {exc}")
                    continue

                annot = {"data": None, "stat": None, "error": None}
                if r["channel"] == CHANNEL_PDF and annotate_on:
                    prog.progress((i + 0.85) / len(plans), text=f"生成批注版 PDF：{name}")
                    try:
                        _sts = ((ST_FAIL, ST_MISSING, ST_REVIEW) if annotate_review
                                else (ST_FAIL, ST_MISSING))
                        annot = annotate_pdf_file(path, r, statuses=_sts, include_passed=annotate_all)
                    except Exception as exc:  # 批注失败不阻断审查结论输出
                        annot = {"data": None, "stat": None,
                                 "error": f"{type(exc).__name__}: {exc}"}
                elif r["channel"] == CHANNEL_DOCX and annotate_on:
                    prog.progress((i + 0.85) / len(plans), text=f"生成批注版 DOCX：{name}")
                    try:
                        _sts = ((ST_FAIL, ST_MISSING, ST_REVIEW) if annotate_review
                                else (ST_FAIL, ST_MISSING))
                        annot = annotate_docx_file(path, r, statuses=_sts, include_passed=annotate_all)
                    except Exception as exc:  # 批注失败不阻断审查结论输出
                        annot = {"data": None, "stat": None,
                                 "error": f"{type(exc).__name__}: {exc}"}

                results.append(
                    {
                        "name": name,
                        "path": path,
                        "channel": r["channel"],
                        "doc": r["doc"],
                        "clauses": r["clauses"],
                        "findings": r["findings"],
                        "summary": r["summary"],
                        "md": r["md"],
                        "csv": r["csv"],
                        "docx": r["docx"],
                        "names": r.get("names") or report_mod.export_names(name),
                        "meta": r.get("meta") or {},
                        "elapsed": r["elapsed"],
                        "llm_error": r["llm_error"],
                        "used_llm": r["used_llm"],
                        "ai_stats": r.get("ai_stats") or {},
                        "batch_used": bool(r.get("batch_used")),
                        "doc_chars": int(r.get("doc_chars") or 0),
                        "packs_filtered": list(r.get("packs_filtered") or []),
                        "annot": annot,
                        "annot_opts": {"with_review": bool(annotate_review),
                                       "include_passed": bool(annotate_all)},
                        "route": {
                            "type": type_label, "confidence": conf, "source": src_label,
                            "files": list(files),
                            "domain": route.domain if route is not None else "",
                            "gate": route.gate if route is not None else "",
                            "notes": ((route.evidence or {}).get("notes") or [])[:4] if route is not None else [],
                            "skip_items": list(route.skip_checkpoints or []) if route is not None else [],
                            "skip_applied": dict(plan.get("skip") or {}),
                        },
                    }
                )
            prog.progress(1.0, text="完成")
            rb[channel] = results
            st.session_state["results_by_channel"] = rb
            fb = st.session_state.get("failures_by_channel")
            if not isinstance(fb, dict):
                fb = {}
            fb[channel] = failures
            st.session_state["failures_by_channel"] = fb
            if llm and llm.last_error:
                st.warning(f"大模型调用存在异常：{llm.last_error}"
                           f"（未完成的语义判定/复核已保留为人工确认或规则结论，不影响其余结论）")

    rb = st.session_state.get("results_by_channel")
    results = (rb.get(channel) if isinstance(rb, dict) else None) or []
    fails = ((st.session_state.get("failures_by_channel") or {}).get(channel) or [])
    if fails:
        st.error(f"本次有 {len(fails)} 个文件未完成（已跳过，不影响其余文件；可修正后单独重新上传）：")
        st.dataframe(
            pd.DataFrame(fails).rename(columns={"file": "文件", "stage": "阶段", "error": "错误原因"}),
            use_container_width=True, hide_index=True,
        )
    if not results and not fails:
        st.info("上传文件后点击「开始审查」。也可先点「用内置样例试跑」看效果。")

    for r in results:
        doc, s = r["doc"], r["summary"]
        rt = r.get("route") or {}
        is_docx_doc = getattr(doc, "kind", "") == "docx"
        route_txt = (
            f' ｜ 合同类型：{rt.get("type")}（置信度 {rt.get("confidence")} · {rt.get("source")} · '
            f'{len(rt.get("files") or [])} 个包）' if rt else ""
        )
        st.markdown("---")
        st.markdown(f"### {r['name']}")
        if is_docx_doc:
            form_txt = (f'形态：Word 文档（DOCX） ｜ 段落：{doc.para_count} ｜ 表格内段落：{doc.table_cells}'
                        f' ｜ 条款：{len(r["clauses"])} 条')
        else:
            if getattr(doc, "forced_ocr", False):
                _sty = (f'，字层样式回填 {getattr(doc, "ocr_style_pages", 0)} 页'
                        if getattr(doc, "ocr_style_pages", 0) else "")
                _form = f'强制 OCR（{doc.ocr_pages} 页{_sty}）'
            elif doc.used_ocr:
                _form = f'扫描件 OCR（{doc.ocr_pages} 页）'
            else:
                _form = '电子文本 PDF'
            form_txt = (f'形态：{_form}'
                        f' ｜ 页数：{doc.page_count} ｜ 条款：{len(r["clauses"])} 条')
        ai_st = r.get("ai_stats") or {}
        ai_parts = []
        if ai_st.get("reviewed"):
            ai_parts.append(f'AI 复核规则结论：{ai_st.get("reviewed", 0)} 条（改判误报 {ai_st.get("overturned", 0)} 条）')
        if ai_st.get("upgraded"):
            ai_parts.append(f'AI 反查通过项：升级 {ai_st["upgraded"]} 条')
        if ai_st.get("advised"):
            ai_parts.append(f'AI 预审人工项：建议 {ai_st["advised"]} 条（已采纳 {ai_st.get("advice_adopted", 0)} 条'
                            + (f'、已驳回 {ai_st["advice_rejected"]} 条' if ai_st.get("advice_rejected") else '') + '）')
        if ai_st.get("red_pending"):
            ai_parts.append(f'红线风险 AI 初判转人工确认 {ai_st["red_pending"]} 条')
        if ai_st.get("suppressed"):
            ai_parts.append(f'过报敏感要点转人工确认 {ai_st["suppressed"]} 条')
        if ai_st.get("skipped"):
            ai_parts.append(f'AI 判不适用 {ai_st["skipped"]} 条')
        if r.get("batch_used"):
            ai_parts.append(f'长文档上下文预算：已启用（正文 {r.get("doc_chars", 0)} 字）')
        _meta_r = r.get("meta") or {}
        if _meta_r.get("clause_llm"):
            ai_parts.append(f'条款识别：{_meta_r["clause_llm"]}')
        ai_txt = (" ｜ " + "；".join(ai_parts)) if ai_parts else ""
        st.markdown(
            f'<div class="small-note">{form_txt}'
            f' ｜ 耗时：{r["elapsed"]}s'
            f' ｜ 审查方式：规则引擎{" + 大模型语义辅助" if r.get("used_llm") else "（纯离线）"}'
            f'{route_txt}{ai_txt}</div>',
            unsafe_allow_html=True,
        )
        _pf = r.get("packs_filtered") or []
        if _pf:
            st.caption(
                "按文件内容过滤要点包（已从本次审查剔除，不参与结论）："
                + "；".join(f"{d.get('label', d.get('file'))}（{d.get('file')}）——{d.get('reason')}" for d in _pf)
            )
        _vh = (r.get("meta") or {}).get("version_hint") or ""
        if _vh:
            st.caption(f"版本提示：{_vh}")
        st.caption("审查范围：仅所提供条款/合同正文文本；未包含特别约定、批单、投保单、保单附页等补充材料（如有请一并提供，可能改变结论）。")
        for note in rt.get("notes") or []:
            st.caption("识别说明：" + note)
        skip_items = rt.get("skip_items") or []
        if skip_items:
            skip_ok = rt.get("skip_applied") or {}
            meta_sk = _cp_meta()
            with st.expander(f"AI 跳过清单（共 {len(skip_items)} 条，实际跳过 {len(skip_ok)} 条；可审计）",
                             expanded=False):
                for x in skip_items:
                    cid = x.get("id", "")
                    m = meta_sk.get(cid) or {}
                    state = "已跳过" if cid in skip_ok else "未跳过（未经确认/已取消，由规则判定）"
                    st.caption(f"{state} ｜ {cid}｜{m.get('level', '—')}｜{m.get('title', '')} —— {x.get('reason', '')}")
        for note in doc.notes:
            st.caption(note)

        m = st.columns(6)
        m[0].metric("总要点", s.get("总要点数", 0))
        m[1].metric("红线不合规", s.get("红线不合规", 0))
        m[2].metric("不合规合计", s.get("不合规", 0))
        m[3].metric("疑似缺失", s.get("疑似缺失", 0))
        m[4].metric("需人工确认", s.get("需人工确认", 0))
        m[5].metric("通过", s.get("通过", 0))

        names = r.get("names") or report_mod.export_names(r["name"])
        docx_bytes = r.get("docx") or report_mod.to_docx(
            r["doc"], r["findings"], r["summary"], r.get("meta") or {})
        d1, d2, d3, d4 = st.columns([1.15, 1, 1, 1.1])
        d1.download_button("① 意见书（DOCX）", docx_bytes,
                           file_name=names["opinion_docx"], mime=report_mod.DOCX_MIME,
                           type="primary", use_container_width=True, key=f"docx_{r['name']}")
        d2.download_button("② 意见书（Markdown）", r["md"].encode("utf-8"),
                           file_name=names["opinion_md"],
                           mime="text/markdown", use_container_width=True, key=f"md_{r['name']}")
        d3.download_button("③ 审查台账（CSV）", r["csv"],
                           file_name=names["ledger_csv"],
                           mime="text/csv", use_container_width=True, key=f"csv_{r['name']}")
        an = r.get("annot") or {}
        if is_docx_doc:
            if an.get("data"):
                d4.download_button("④ 批注版 DOCX", an["data"],
                                   file_name=names["annotated_docx"],
                                   mime=report_mod.DOCX_MIME,
                                   use_container_width=True, key=f"annot_{r['name']}")
            else:
                d4.button("④ 批注版 DOCX 未生成", disabled=True, use_container_width=True,
                          key=f"annot0_{r['name']}")
            st.caption("Word 通道 · 四导出：意见书 DOCX（元信息 + 结论统计 + 风险清单表 + 说明与免责 + 附录）、"
                       "意见书 Markdown、审查台账 CSV、批注版 DOCX（标准 Word 批注，固定四行并锚到命中句子；"
                       "表格内段落同样可锚；原件不动）。文件名规范：`<原名>_意见书.docx / _意见书.md / _台账.csv / _批注版.docx`。")
        elif an.get("data"):
            d4.download_button("④ 批注版 PDF", an["data"],
                               file_name=names["annotated_pdf"], mime="application/pdf",
                               use_container_width=True, key=f"annot_{r['name']}")
            st.caption("PDF / 图片通道 · 四导出：意见书 DOCX、意见书 Markdown、审查台账 CSV、批注版 PDF"
                       "（框选命中条款 + 页边便签 + 摘要页；原件不动）。"
                       "文件名规范：`<原名>_意见书.docx / _意见书.md / _台账.csv / _批注版.pdf`。")
        else:
            d4.button("④ 批注版未生成", disabled=True, use_container_width=True, key=f"annot0_{r['name']}")
            st.caption("PDF / 图片通道 · 四导出：意见书 DOCX、意见书 Markdown、审查台账 CSV；批注版未生成。"
                       "文件名规范：`<原名>_意见书.docx / _意见书.md / _台账.csv / _批注版.pdf`。")

        if an.get("error"):
            st.warning(f"批注版生成失败（审查结论不受影响）：{an['error']}")
        elif an.get("stat"):
            st_annot = an["stat"]
            if str(st_annot.get("kind") or "") == "docx" or r.get("channel") == CHANNEL_DOCX:
                _with_rev = bool((r.get("annot_opts") or {}).get("with_review"))
                _rev_txt = (
                    f"需人工确认已批注 {st_annot.get('anchored_review', 0)}/{st_annot.get('total_review', 0)} 项；"
                    if _with_rev else
                    f"需人工确认 {st_annot.get('total_review', 0)} 项仅在清单列出（未批注，侧栏可勾选一并批注）；"
                )
                _unres = st_annot.get("n_unresolved", 0)
                st.caption(
                    f"批注版 DOCX：{st_annot.get('n_comment', 0)} 条批注（可锚定命中 "
                    f"{st_annot.get('n_anchored', 0)}/{st_annot.get('n_finding', 0)} 项"
                    + (f"，未锚定 {_unres} 项仅列清单" if _unres else "")
                    + f"）；{_rev_txt}"
                    + f"疑似缺失已批注 {st_annot.get('anchored_missing', 0)}/{st_annot.get('total_missing', 0)} 项；"
                    + f"原件未作任何修改。（{st_annot.get('size', 0) / 1024:.0f} KB）"
                )
            else:
                review_txt = (
                    f"需人工确认已框选 {st_annot['anchored_review']}/{st_annot['total_review']} 项，"
                    if (r.get("annot_opts") or {}).get("with_review") else
                    f"需人工确认 {st_annot['total_review']} 项仅在摘要清单列出（未框选、侧栏可勾选一并批注），"
                )
                st.caption(
                    f"批注版：{st_annot['n_box']} 处框选 + {st_annot['n_note']} 条页边便签，"
                    f"覆盖 {st_annot['n_finding']} 个要点；文首置顶摘要 {st_annot['summary_pages']} 页"
                    f"（侧栏可跳转，原件页码已同步标注为 P原页），{review_txt}"
                    f"疑似缺失已锚定 {st_annot['anchored_missing']}/{st_annot['total_missing']} 项；"
                    f"原件未作任何修改。（{st_annot['size'] / 1024:.0f} KB）"
                )

        show = st.radio("显示范围", ["问题项（不合规/疑似缺失）", "全部要点", "仅需人工确认"],
                        horizontal=True, key=f"scope_{r['name']}", label_visibility="collapsed")
        rows = r["findings"]
        if show.startswith("问题项"):
            rows = [f for f in rows if f.is_problem]
        elif show.startswith("仅需人工"):
            rows = [f for f in rows if f.status == "需人工确认"]

        if not rows:
            st.success("当前范围内无条目。")
        for f in rows:
            head = (f'<span class="{LEVEL_TAG.get(f.level, "tag")}">{f.level}</span>'
                    f'<span class="{STATUS_TAG.get(f.status, "tag")}">{f.status}</span>'
                    f'<b>{f.cid}</b>　{f.title}')
            with st.expander(f"{f.level}｜{f.status}｜{f.cid}　{f.title}", expanded=f.is_problem):
                st.markdown(head, unsafe_allow_html=True)
                st.markdown(f"**问题说明**：{f.detail}")
                if f.evidence:
                    st.markdown("**原文锚点**")
                    for e in f.evidence[:5]:
                        loc = report_mod.evidence_loc(e)
                        st.markdown(f'<div class="quote">{loc}：{e["text"][:400]}</div>', unsafe_allow_html=True)
                if f.basis:
                    st.markdown("**依据**")
                    for b in f.basis:
                        flag = "已核对原文" if b["verified"] else "条号待法务复核"
                        st.markdown(
                            f'<div class="basis">· {b["citation"]}　<span class="tag">{flag}</span><br>'
                            f'{b["text"][:220].replace(chr(10), " ")}</div>',
                            unsafe_allow_html=True,
                        )
                if f.suggestion:
                    st.markdown(f"**修改建议**：{f.suggestion}")
                adv = getattr(f, "ai_advice", None) or {}
                adv_sug = adv.get("suggested_status")
                if getattr(f, "advice_applied", False):
                    st.caption(f"已采纳 AI 预审建议：改判为 {f.status}"
                               f"（建议置信度 {float(adv.get('confidence', 0)):.2f}，可驳回请重新审查）")
                elif f.status == "需人工确认" and adv_sug:
                    if adv_sug != "需人工确认":
                        _adv_conf = float(adv.get("confidence", 0) or 0)
                        if f.cid in (r.get("advice_rejected") or set()):
                            st.caption("已驳回 AI 预审建议，维持需人工确认。")
                        elif _adv_conf < 0.6:
                            st.caption(f"AI 预审倾向：{adv_sug}，但置信度仅 {_adv_conf:.2f}（偏低），仅作提示，仍请人工确认"
                                       + (f"｜{adv.get('reason')}" if adv.get("reason") else ""))
                        else:
                            st.info(f"AI 预审建议：{adv_sug}（置信度 {_adv_conf:.2f}）"
                                    f"｜{adv.get('reason') or '—'}")
                            if adv.get("quote"):
                                st.markdown(f'<div class="quote">引文：{str(adv.get("quote"))[:300]}</div>',
                                            unsafe_allow_html=True)
                            if adv.get("evidence"):
                                st.caption(f"建议锚点：{report_mod.evidence_loc(adv['evidence'])}")
                            b_ok, b_no = st.columns(2)
                            if b_ok.button(f"采纳建议 → {adv_sug}", key=f"adv_ok_{r['name']}_{f.cid}",
                                           use_container_width=True):
                                _adopt_advice(r, f, adv_sug)
                                st.rerun()
                            if b_no.button("驳回建议", key=f"adv_no_{r['name']}_{f.cid}",
                                           use_container_width=True):
                                r.setdefault("advice_rejected", set()).add(f.cid)
                                f.advice_rejected = True
                                _refresh_result(r)
                                st.rerun()
                    else:
                        st.caption(f"AI 预审：仍建议人工确认（置信度 {float(adv.get('confidence', 0)):.2f}）"
                                   + (f"｜{adv.get('reason')}" if adv.get("reason") else ""))
                st.caption(f"判定方法：{f.method} ｜ 置信度：{f.confidence:.2f} ｜ 要点包：{f.pack}"
                           + (" ｜ AI 反查升级" if getattr(f, "ai_upgraded", False) else "")
                           + (" ｜ 已采纳 AI 预审" if getattr(f, "advice_applied", False) else ""))

        with st.expander("查看解析出的条款结构与识别文本（核对原文用）"):
            st.dataframe(
                pd.DataFrame([{"条款": c.label, "定位": c.loc, "加粗比例": round(c.bold_ratio, 2),
                               "正文": c.snippet(120)} for c in r["clauses"]]),
                use_container_width=True, hide_index=True, height=320,
            )
            if is_docx_doc:
                dl = [l for l in doc.lines if l.para_idx is not None]
                if dl:
                    pick = st.selectbox(
                        "查看段落文本（按段落号；表格内段落附 tbl 地址）", list(range(len(dl))),
                        format_func=lambda i: (f"段落 {dl[i].para_idx}"
                                               + (f"（{dl[i].block}）" if dl[i].block else "")
                                               + f" · {dl[i].text[:30]}…"),
                        key=f"pg_{r['name']}",
                    )
                    st.text_area("段落文本（还原自动编号后的整段）", dl[pick].text, height=260,
                                 key=f"ta_{r['name']}")
            else:
                pno = st.selectbox("查看页面文本", list(range(1, doc.page_count + 1)), key=f"pg_{r['name']}")
                st.text_area("OCR/文本层结果", doc.page_text(pno), height=260, key=f"ta_{r['name']}_{pno}")

# =============================================================== 法规依据索引
with tab_reg:
    st.markdown("### 法规依据库")
    st.caption("每条依据都有唯一 id，审查意见只能引用这里的 id；标“条号待法务复核”的条目正式对外前须核对发文原文。")
    q = st.text_input("检索（法规名 / 关键词 / 条款内容）", "")
    kinds = sorted({k for r in regs.values() for k in (r.applies_to or [])})
    pick_kinds = st.multiselect("按适用险种筛选", kinds, default=[])
    only_verified = st.checkbox("只看已逐字核对原文的条目", value=False)

    rows = []
    for r in regs.values():
        if pick_kinds and not (set(pick_kinds) & set(r.applies_to or [])):
            continue
        if only_verified and not r.verified:
            continue
        if q:
            blob = f"{r.name}{r.article}{r.text}{r.id}{''.join(r.key_points)}"
            if q not in blob:
                continue
        rows.append(r)
    st.caption(f"共 {len(rows)} 条 / 库内 {len(regs)} 条")
    for r in sorted(rows, key=lambda x: (not x.verified, x.level, x.id)):
        flag = "已核对原文" if r.verified else "条号待法务复核"
        head = f'**{r.citation}**　`{r.id}`　<span class="tag">{flag}</span>'
        with st.expander(f"{r.citation}｜{r.level}｜{r.id}"):
            st.markdown(head, unsafe_allow_html=True)
            meta = " ｜ ".join(x for x in [r.issuer, r.doc_no, f"施行 {r.effective}" if r.effective else ""] if x)
            st.caption(meta + (" ｜ " + r.url if r.url else ""))
            st.markdown(f'<div class="quote">{r.text}</div>', unsafe_allow_html=True)
            if r.key_points:
                st.markdown("**审查关注点**")
                for k in r.key_points:
                    st.markdown(f"- {k}")
            if not r.verified and r.verify_note:
                st.caption("待复核说明：" + r.verify_note)

# =============================================================== 要点包
with tab_pack:
    st.markdown("### 审查要点包")
    st.caption("要点包是审查能力的载体：每条要点包含审查要点、标准要求、审查方法、修改建议、依据与风险等级；"
               "支持草稿维护、提交审批、审批发布/驳回、版本归档与历史查询（审批通过才对外生效）。")
    _gov = pack_admin_mod.ensure_gov(_regs())
    _ov = pack_admin_mod.overview()
    _pack_rows = [{
        "要点包": p["label"], "文件": p["file"], "领域": p["domain"], "类型": p["pack_type"],
        "生效版本": p["published_version"], "要点数": p["count"], "治理状态": p["status"],
        "待审批草稿": p["draft_version"] if p.get("draft_version") else "—",
        "更新": p["updated"],
    } for p in _ov]
    st.dataframe(pd.DataFrame(_pack_rows), use_container_width=True, hide_index=True)
    st.caption(f"当前共 {len(_ov)} 个要点包 / {sum(p['count'] for p in _ov)} 条要点；治理台账：`data/pack_governance.yaml`，"
               "版本快照：`data/checkpoints_history/`，草稿：`data/pack_drafts/`。")

    _sub_browse, _sub_admin, _sub_hist, _sub_ai = st.tabs(["要点浏览", "维护与审批", "版本历史", "AI 要点提炼"])

    # ---------------- 要点浏览
    with _sub_browse:
        _lbl = {p["file"]: p["label"] for p in list_packs()}
        sel = st.selectbox("查看要点明细", list(_lbl.keys()), format_func=lambda x: _lbl[x], key="pack_browse_sel")
        cps = load_checkpoints([os.path.join(DATA_DIR, "checkpoints", sel)], _regs())
        broken = {c["id"]: c["_basis_broken"] for c in cps if c["_basis_broken"]}
        if broken:
            st.error(f"以下要点的依据 id 在法规库中不存在，需修正：{broken}")
        _bdf = pd.DataFrame([{
            "编号": c["id"], "风险等级": c["level"], "审查要点": c["title"],
            "标准要求": c["requirement"], "审查方法": c["method"], "修改建议": c["suggestion"],
            "依据": "；".join(b["citation"] for b in c["_basis"]),
            "适用对象": "、".join(c.get("applies_to") or []),
        } for c in cps])
        st.dataframe(_bdf, use_container_width=True, hide_index=True, height=420)
        with open(os.path.join(DATA_DIR, "checkpoints", sel), "r", encoding="utf-8") as f:
            _cur_yaml = f.read()
        st.download_button("下载该要点包 YAML", _cur_yaml.encode("utf-8"), file_name=sel,
                           mime="text/yaml", use_container_width=False, key="pack_dl_browse")

    # ---------------- 维护与审批
    with _sub_admin:
        _files = [p["file"] for p in list_packs()]
        _lbl_map = {p["file"]: p["label"] for p in list_packs()}
        fn = st.selectbox("选择要维护的要点包", _files, format_func=lambda x: f"{_lbl_map[x]}（{x}）",
                          key="admin_pack_sel")
        _st = pack_admin_mod.pack_state(fn)
        _cur_meta = next((p for p in list_packs() if p["file"] == fn), {})
        _dstate = (_st.get("draft") or {}).get("status", "")
        st.caption(f"当前生效版本 v{_st.get('published_version')}（{_cur_meta.get('count', '?')} 条）｜治理状态：{_st.get('status')}"
                   + (f"｜草稿 v{(_st.get('draft') or {}).get('version')}（{_dstate}）" if _st.get("draft") else "｜无草稿"))
        if _st.get("draft"):
            _d = _st["draft"]
            st.info(f"草稿 v{_d.get('version')} · {_d.get('status')} · 操作人 {_d.get('actor')} · {_d.get('saved_at')}"
                    + (f" ｜ {_d.get('note')}" if _d.get("note") else ""))
        _draft_txt = pack_admin_mod.draft_text(fn)
        _base_txt = _draft_txt if _draft_txt is not None else pack_admin_mod.current_text(fn)
        _edit = st.text_area("要点包 YAML（草稿编辑区：保存只写草稿，不影响生效版本）", value=_base_txt,
                             height=420, key=f"pack_edit_{fn}")
        _c1, _c2 = st.columns([1, 2])
        _actor = _c1.text_input("操作人", value="合规管理员", key=f"pack_actor_{fn}")
        _note = _c2.text_input("变更说明", value="", key=f"pack_note_{fn}", placeholder="如：新增 XX 要点；调整 XX 判定条件")
        _b1, _b2, _b3, _b4 = st.columns(4)
        if _b1.button("校验草稿", key=f"pack_val_{fn}"):
            _probs = pack_admin_mod.validate_text(fn, _edit, _regs())
            if _probs:
                st.error("校验不通过：" + "；".join(_probs[:10]))
            else:
                st.success("校验通过：YAML 合法、id 唯一、依据可解析、方法/字段齐备。")
        if _b2.button("保存草稿", key=f"pack_save_{fn}"):
            try:
                _d = pack_admin_mod.save_draft(fn, _edit, actor=_actor, note=_note, regs=_regs())
                st.success(f"草稿已保存：v{_d['version']}（自动升版本）；生效版本未变，请提交审批。")
                st.rerun()
            except pack_admin_mod.PackValidationError as exc:
                st.error("草稿保存失败：" + "；".join(exc.problems[:10]))
            except Exception as exc:
                st.error(f"{type(exc).__name__}: {exc}")
        if _b3.button("提交审批", key=f"pack_submit_{fn}", disabled=(_draft_txt is None or _dstate == "待审批")):
            try:
                _d = pack_admin_mod.submit_draft(fn, actor=_actor, note=_note, regs=_regs())
                st.success(f"已提交审批：v{_d['version']}（待审批）")
                st.rerun()
            except pack_admin_mod.PackValidationError as exc:
                st.error("提交失败：" + "；".join(exc.problems[:10]))
            except Exception as exc:
                st.error(f"{type(exc).__name__}: {exc}")
        if _b4.button("放弃草稿", key=f"pack_discard_{fn}", disabled=(_draft_txt is None)):
            try:
                pack_admin_mod.discard_draft(fn, actor=_actor)
                st.info("已放弃草稿，生效版本不变。")
                st.rerun()
            except Exception as exc:
                st.error(f"{type(exc).__name__}: {exc}")

        st.markdown("#### 审批")
        if _dstate != "待审批":
            st.caption("草稿提交审批后，由审批人在下方选择“审批通过并发布”或“驳回”；驳回时审批意见必填。")
        _a1, _a2 = st.columns([1, 2])
        _reviewer = _a1.text_input("审批人", value="合规部负责人", key=f"pack_reviewer_{fn}")
        _comment = _a2.text_input("审批意见", value="", key=f"pack_comment_{fn}",
                                  placeholder="同意发布 / 驳回理由（驳回必填）")
        _q1, _q2 = st.columns(2)
        if _q1.button("审批通过并发布", key=f"pack_approve_{fn}", disabled=(_dstate != "待审批")):
            try:
                _res = pack_admin_mod.approve_draft(fn, reviewer=_reviewer, comment=_comment, regs=_regs())
                try:
                    _packs.clear(); _cp_meta.clear()
                except Exception:
                    pass
                st.success(f"已发布 {fn} v{_res['version']}（{_res['count']} 条）")
                st.rerun()
            except pack_admin_mod.PackValidationError as exc:
                st.error("审批失败（校验不通过）：" + "；".join(exc.problems[:10]))
            except Exception as exc:
                st.error(f"{type(exc).__name__}: {exc}")
        if _q2.button("驳回", key=f"pack_reject_{fn}", disabled=(_dstate != "待审批")):
            try:
                pack_admin_mod.reject_draft(fn, reviewer=_reviewer, comment=_comment)
                st.warning("已驳回：草稿保留供修改，生效版本不变。")
                st.rerun()
            except Exception as exc:
                st.error(f"{type(exc).__name__}: {exc}")
        st.markdown("##### 审批记录")
        _appr_rows = [{
            "版本": a.get("version"), "状态": a.get("status"), "提交人": a.get("submitted_by"),
            "提交时间": a.get("submitted_at"), "审批人": a.get("reviewer"),
            "审批时间": a.get("reviewed_at"), "审批意见": a.get("comment") or a.get("note", ""),
        } for a in pack_admin_mod.approvals(fn)]
        st.dataframe(pd.DataFrame(_appr_rows), use_container_width=True, hide_index=True)

    # ---------------- 版本历史
    with _sub_hist:
        _hfiles = [p["file"] for p in list_packs()]
        _hlbl = {p["file"]: p["label"] for p in list_packs()}
        fn_h = st.selectbox("选择要点包", _hfiles, format_func=lambda x: f"{_hlbl[x]}（{x}）",
                            key="hist_pack_sel")
        _hist = pack_admin_mod.history(fn_h)
        _hrows = [{"版本": h.get("version"), "日期": h.get("date"), "操作人": h.get("actor"),
                   "动作": h.get("action"), "要点数": h.get("count"),
                   "SHA256": str(h.get("sha256", ""))[:12], "说明": h.get("note", "")} for h in _hist]
        st.dataframe(pd.DataFrame(_hrows), use_container_width=True, hide_index=True)
        _vers = [str(h.get("version")) for h in _hist]
        if _vers:
            _v = st.selectbox("查看/对比历史版本", _vers, index=len(_vers) - 1, key="hist_ver_sel")
            _old_txt = pack_admin_mod.get_history_text(fn_h, _v) or ""
            _cur_txt = pack_admin_mod.current_text(fn_h)
            _diff = pack_admin_mod.summarize_diff(_old_txt, _cur_txt)
            st.caption(f"v{_v} 与当前生效版本对比：新增 {len(_diff['added'])} / 删除 {len(_diff['removed'])} / 变更 {len(_diff['changed'])}"
                       f"（条数 {_diff['old_count']} → {_diff['new_count']}）")
            _dlines = []
            for x in _diff["added"]:
                _dlines.append(f"+ {x['id']} {x['title']}")
            for x in _diff["removed"]:
                _dlines.append(f"- {x['id']} {x['title']}")
            for x in _diff["changed"]:
                _dlines.append(f"~ {x['id']} {x['title']}（变更字段：{'、'.join(x['fields'])}）")
            if _dlines:
                st.code("\n".join(_dlines[:80]), language="text")
            with st.expander("查看该版本 YAML 内容", expanded=False):
                st.code(_old_txt[:20000], language="yaml")
            _h1, _h2 = st.columns(2)
            _h1.download_button("下载该版本 YAML", _old_txt.encode("utf-8"),
                                file_name=f"{os.path.splitext(fn_h)[0]}_{_v}.yaml", mime="text/yaml",
                                key="hist_dl_ver")
            if _h2.button("回滚为新草稿（需审批后生效）", key="hist_rollback"):
                try:
                    _d = pack_admin_mod.rollback_to(fn_h, _v, actor="合规管理员", note="界面回滚", regs=_regs())
                    st.success(f"已从 v{_v} 生成回滚草稿 v{_d['version']}；请到“维护与审批”提交审批。")
                except Exception as exc:
                    st.error(f"{type(exc).__name__}: {exc}")
        st.markdown("##### 审批记录（全部版本）")
        _happr = [{"版本": a.get("version"), "状态": a.get("status"), "提交人": a.get("submitted_by"),
                   "审批人": a.get("reviewer"), "审批时间": a.get("reviewed_at"),
                   "审批意见": a.get("comment") or a.get("note", "")} for a in pack_admin_mod.approvals(fn_h)]
        st.dataframe(pd.DataFrame(_happr), use_container_width=True, hide_index=True)

    # ---------------- AI 要点提炼
    with _sub_ai:
        st.caption("模型能力：从法规/监管条文提炼可机器审查的要点草案（逐字引文回验→方法/字段/依据校验→新编号）；"
                   "草案追加到要点包草稿后，仍需“提交审批→审批通过”才生效。")
        _regs_map = _regs()
        _reg_ids = list(_regs_map.keys())
        _tfiles = [p["file"] for p in list_packs()]
        _tlbl = {p["file"]: p["label"] for p in list_packs()}
        _ext_pack = st.selectbox("目标要点包", _tfiles, format_func=lambda x: f"{_tlbl[x]}（{x}）",
                                 index=_tfiles.index("common.yaml") if "common.yaml" in _tfiles else 0,
                                 key="ext_pack")
        _ext_reg = st.selectbox("法规依据（basis，原文取自法规库，可编辑下方文本）", _reg_ids,
                                format_func=lambda x: _regs_map[x].citation, key="ext_reg")
        _r = _regs_map[_ext_reg]
        _src_default = f"{_r.citation}\n{_r.text}"
        _src = st.text_area("待提炼原文（可编辑/粘贴监管文件段落）", value=_src_default[:6000],
                            height=220, key=f"ext_src_{_ext_reg}")
        _nmax = st.number_input("最多提炼条数", min_value=1, max_value=3, value=2, step=1, key="ext_max")
        if st.button("AI 提炼要点草案", key="ext_run"):
            if not use_llm:
                st.warning("请先在侧栏开启“启用语义审查”并配置可用模型。")
            else:
                _ext_llm, _ext_info = _make_llm_ex(use_llm, cfg["llm"], api_key, base_url, model)
                if _ext_llm is None:
                    st.warning(_ext_info.get("diag")
                               or "大模型客户端不可用：请检查 API Key / Base URL / 模型名。")
                else:
                    with st.spinner("正在提炼要点草案（引文回验）…"):
                        try:
                            _res = checkpoint_ai_mod.extract_checkpoints(
                                _ext_llm, _src, [_ext_reg], _ext_pack, _regs(), max_items=int(_nmax))
                            st.session_state["ext_res"] = _res
                            st.session_state["ext_err"] = ""
                        except Exception as exc:
                            st.session_state["ext_res"] = None
                            st.session_state["ext_err"] = f"{type(exc).__name__}: {exc}"
        if st.session_state.get("ext_err"):
            st.error("提炼失败：" + st.session_state["ext_err"])
        _ext_res = st.session_state.get("ext_res")
        if _ext_res:
            st.success(f"模型 {_ext_res.get('model', '')} 提炼 {len(_ext_res['drafts'])} 条通过校验"
                       + (f"；拒绝 {len(_ext_res['rejected'])} 条："
                          + "；".join(f"{r.get('title')}（{r.get('reason')}）" for r in _ext_res["rejected"][:3])
                          if _ext_res.get("rejected") else ""))
            st.dataframe(pd.DataFrame([{
                "编号": d["id"], "风险等级": d["level"], "审查方法": d["method"], "审查要点": d["title"],
                "标准要求": d["requirement"], "修改建议": d["suggestion"], "依据": "、".join(d["basis"]),
                "提炼说明": d.get("_rationale", ""),
            } for d in _ext_res["drafts"]]), use_container_width=True, hide_index=True)
            _ext_yml = checkpoint_ai_mod.render_draft_yaml(_ext_res["drafts"])
            st.code(_ext_yml, language="yaml")
            st.download_button("下载要点草案 YAML", _ext_yml.encode("utf-8"),
                               file_name=f"AI要点草案_{_ext_pack}", mime="text/yaml", key="ext_dl")
            if st.button("追加到该要点包草稿（待审批）", key="ext_append"):
                try:
                    _d = pack_admin_mod.append_to_draft(_ext_pack, _ext_yml, actor="AI提炼",
                                                        note="AI 要点提炼草案", regs=_regs())
                    st.success(f"已追加到 {_ext_pack} 草稿 v{_d['version']}；请到“维护与审批”提交审批，审批通过后生效。")
                except pack_admin_mod.PackValidationError as exc:
                    st.error("追加失败（校验不通过）：" + "；".join(exc.problems[:10]))
                except Exception as exc:
                    st.error(f"{type(exc).__name__}: {exc}")

# =============================================================== 意见匹配与批注回写
with tab_opinion:
    st.markdown("### 意见匹配与批注回写")
    st.caption("模型/检索能力：把人工复核意见、历史批注或外部检查意见匹配到合同条款原文，并回写为批注版副本"
               "（PDF：框选+页边便签；DOCX：标准 Word 批注；原件不改）。")
    _op_up = st.file_uploader("上传合同原件（PDF 或 DOCX；批注版不可再次批注）", type=["pdf", "docx"], key="opinion_upload")
    _op_txt = st.text_area("审查意见（每行一条，支持编号；系统匹配到最相关条款并定位原文）",
                           value="1. 提前还款条件与补偿金约定不明确\n2. 免责条款未显著提示",
                           height=140, key="opinion_text")
    if st.button("匹配条款", key="opinion_match_btn", disabled=(_op_up is None)):
        try:
            _op_dir = os.path.join(tempfile.gettempdir(), "ia_opinion_match")
            os.makedirs(_op_dir, exist_ok=True)
            _op_path = os.path.join(_op_dir, _op_up.name)
            with open(_op_path, "wb") as _f:
                _f.write(_op_up.getvalue())
            _op_doc = load_document(_op_path)
            _matches = opinion_match_mod.match_opinions(_op_txt, _op_doc)
            st.session_state["op_res"] = {"path": _op_path, "matches": _matches, "orig": _op_up.name}
            st.session_state["op_ann"] = None
            st.session_state["op_err"] = ""
        except Exception as exc:
            st.session_state["op_res"] = None
            st.session_state["op_err"] = f"{type(exc).__name__}: {exc}"
    if st.session_state.get("op_err"):
        st.error("处理失败：" + st.session_state["op_err"])
    _op_res = st.session_state.get("op_res")
    if _op_res:
        _ms = _op_res["matches"]
        st.caption(f"共 {len(_ms)} 条意见，匹配成功 {sum(1 for m in _ms if m['matched'])} 条：")
        st.dataframe(pd.DataFrame([{
            "意见": m["opinion"], "匹配": "是" if m["matched"] else "否", "得分": m["score"],
            "条款": m["clause"], "原文摘录": m["snippet"], "命中词": "、".join(m.get("terms") or []),
            "说明": m["reason"],
        } for m in _ms]), use_container_width=True, hide_index=True)
        if st.button("生成批注版并回写", key="opinion_annot_btn"):
            try:
                _ann = opinion_match_mod.annotate_matched(_op_res["path"], _ms)
                st.session_state["op_ann"] = _ann
            except Exception as exc:
                st.session_state["op_ann"] = None
                st.error(f"{type(exc).__name__}: {exc}")
        _ann = st.session_state.get("op_ann")
        if _ann:
            _st_a = _ann.get("stat") or {}
            _n_done = _st_a.get("n_note", _st_a.get("n_comment", "?"))
            st.caption(f"已生成批注版：写入 {_n_done} 条批注（匹配并回写 {_ann.get('n', 0)} 条意见），原件未修改。")
            st.download_button("下载 " + _ann["name"], _ann["data"], file_name=_ann["name"],
                               mime=("application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                                     if _ann.get("kind") == "docx" else "application/pdf"),
                               type="primary", key="opinion_dl")

# =============================================================== 销售口径核查
with tab_claim:
    st.markdown("### 销售口径核查（业务员提到的点，条款里有没有）")
    st.caption("把业务员的话术/承诺贴进来，系统逐条与条款比对：A 明确支持 · B 需附加条件但未说明 · C 与条款矛盾 · D 条款未提及。"
               "本功能依赖大模型，需在左侧启用并配置 API Key。")
    _claim_client = _make_llm(use_llm, cfg["llm"], api_key or "", base_url, model) if use_llm else None
    if _claim_client is None:
        st.info("当前未启用大模型，无法进行语义比对。可在左侧开启并填写 API Key（或配置 llm.providers）。")
    target = st.selectbox("比对基准合同", [r["name"] for r in results] if results else ["（请先在“审查结果”页完成一次审查）"])
    claims_txt = st.text_area(
        "业务员话术（一行一条，或用句号分隔）",
        placeholder="例如：\n这个产品保证续保，停售了也能续\n确诊即赔，不用住院也能赔\n随时可以全额退保，一分不损失",
        height=180,
    )
    if st.button("开始比对", type="primary", disabled=not (results and claims_txt.strip() and _claim_client is not None)):
        r = next((x for x in results if x["name"] == target), None)
        llm = _make_llm(True, cfg["llm"], api_key or "", base_url, model)
        claims = [c.strip(" 　") for c in re.split(r"[\n。；;]+", claims_txt) if len(c.strip()) > 3]

        # 用 n-gram 重叠挑出最相关的条款，控制上下文长度
        def grams(s, n=2):
            s = re.sub(r"\s+", "", s)
            return {s[i:i + n] for i in range(max(0, len(s) - n + 1))}

        claim_grams = set()
        for c in claims:
            claim_grams |= grams(c)
        scored = []
        for cl in r["clauses"]:
            t = re.sub(r"\s+", "", cl.text)
            score = len(claim_grams & grams(t))
            if score:
                scored.append((score, cl))
        scored.sort(key=lambda x: -x[0])
        picked = [c for _, c in scored[:14]]
        context = "\n\n".join(f"〔{c.label}｜{c.loc}〕\n{c.text}" for c in picked)

        with st.spinner("比对中…"):
            res = llm.compare_claims(claims, context, target)
        if not res or not isinstance(res.get("items"), list):
            st.error(f"比对失败：{llm.last_error or '返回格式异常'}")
        else:
            cat_tag = {"A": "tag tag-pass", "B": "tag tag-high", "C": "tag tag-red", "D": "tag tag-mid"}
            for it in res["items"]:
                cat = str(it.get("category", ""))
                cls = cat_tag.get(cat[:1], "tag")
                st.markdown(
                    f'<span class="{cls}">{cat}</span><b>{it.get("claim","")}</b>'
                    f'　<span class="tag">{it.get("risk","")}</span>',
                    unsafe_allow_html=True,
                )
                if it.get("quote"):
                    st.markdown(f'<div class="quote">条款原文：{it["quote"][:300]}</div>', unsafe_allow_html=True)
                if it.get("advice"):
                    st.caption("处理建议：" + str(it["advice"]))
                st.markdown("")

# =============================================================== 说明
with tab_about:
    st.markdown("### 使用说明与边界")
    st.markdown(
        """
**两条文档通道（分开集成、共用同一审查内核与要点包）**

| 通道 | 支持格式 | 解析与锚点 | 导出 |
| --- | --- | --- | --- |
| PDF / 图片通道 | `.pdf`、`.png/.jpg/.bmp/.tif/...` | 文本层（页码 + 坐标框）或本地 OCR；批注版 PDF 在**副本**上框选命中条款并加页边便签、文首置顶摘要页，原件不动 | 四导出：预审意见书 DOCX、预审意见书 Markdown、审查台账 CSV、**批注版 PDF** |
| Word 文档通道（DOCX） | `.docx` | `core/loader_docx.py`：正文段落、表格单元格（块地址 `tbl:表序:行:列`）、`numbering.xml` 自动编号还原（如“第四条”“1、”）；锚点 = 段落号 `para_idx` + 字符区间 `[char_start, char_end)`，表格内段落同样可锚 | 四导出：预审意见书 DOCX、预审意见书 Markdown、审查台账 CSV、**批注版 DOCX**（`core/annotate_docx.py`：标准 Word 批注，固定四行 `【等级·编号】/结论/依据/建议`，锚到命中句子；原件不动） |

**四导出与文件名规范（T5）**：每次审查输出四件，主名统一取原件文件名（去扩展名、清理文件系统非法字符）：`<原名>_意见书.docx`、`<原名>_意见书.md`、`<原名>_台账.csv`、`<原名>_批注版.docx`（PDF 通道为 `_批注版.pdf`）。意见书 DOCX（`core/report.py::to_docx`）结构：标题 → 元信息表（合同文件/文件类型/页数/合同类型与识别方式/要点包及版本/审查时间/审查方式/AI 参与情况）→ 结论概览（统计表 + 风险等级分布）→ 风险清单表（等级/要点/条款号/原文摘录/结论与理由/依据/修改建议）→ 需人工确认项 → 通过项 → 不适用项 → 说明与免责 → 附录（要点覆盖率、证据锚定、未锚定项清单）。界面结果卡提供四个导出按钮（①意见书 DOCX ②意见书 Markdown ③审查台账 CSV ④批注版 DOCX/PDF）；CLI 不加参数即落盘意见书 DOCX + 意见书 Markdown + 台账 CSV（`--annotate` 再加批注版）。批量审查时单个文件解析/审查失败会跳过并在结果区列出「未完成文件」错误行（文件名 / 阶段 / 错误原因），不影响其余文件出结果与导出。AI 预审建议被采纳/驳回后，四件导出与批注版同步刷新。

**面向平台插件的分层**：`core/pipeline.py` 是统一入口（`classify_loaded / classify_file / run_audit_file / annotate_pdf_file / annotate_docx_file`），不依赖 Streamlit、不持有界面状态；`app.py` 只是两条通道的薄界面。后期嵌入对方平台时，宿主后端或插件直接调用 `core.pipeline` 即可，两条通道的解析、锚点与导出互不耦合；AI 增强同样通过参数开关（`ai_select` / `ai_review` / `ai_recheck_pass` / `ai_advice` / `skip_checkpoints`），不绑界面。模型传输层 `core/llm_router.py` 支持多 provider / fallback / 重试 / json_mode 自动降级 / 缓存 / 并发 / 180s 预算 / `LLM_MOCK=1`（`config.example.yaml` 有完整结构，`tools/llm_smoke.py` 三步冒烟）。

**要点包治理（维护 / 审批 / 版本 / 历史）**：「要点包」页签顶部显示 12 个包的生效版本与治理状态（已发布 / 草稿 / 待审批 / 已驳回），子页签提供：
- 要点浏览：217 条要点全字段（审查要点 / 标准要求 / 审查方法 / 修改建议 / 依据 / 风险等级 / 适用对象），可下载 YAML；
- 维护与审批：在草稿编辑区修改 YAML → 校验草稿 → 保存草稿（写入 `data/pack_drafts/`，自动升 minor 版本，不影响生效版）→ 提交审批 → 审批人“审批通过并发布”（覆盖生效版并归档旧版快照）或“驳回”（必填审批意见，保留草稿供修改）；可放弃草稿；审批记录留痕（数据见 `data/pack_governance.yaml` 与 `data/checkpoints_history/`）；
- 版本历史：查看历次版本（版本/日期/操作人/动作/要点数/SHA256）、对比任一历史版本与当前版本的差异、预览/下载历史 YAML、回滚为新草稿（仍需审批后生效）、查看全部审批记录；
- AI 要点提炼：选择法规依据（原文可编辑）与目标包 → 模型提炼要点草案（逐字引文回验、方法/依据/字段校验、自动分配新编号）→ 查看草案与 YAML → 追加到该包草稿（待审批）或下载。
命令行对应：`tools/pack_admin_cli.py`（list/history/save-draft/submit/approve/reject/discard/rollback）、`tools/extract_checkpoints.py`。

**意见匹配与批注回写**：「意见匹配」页签上传 PDF/DOCX 原件 → 每行一条审查意见（人工复核意见/历史批注/外部检查意见）→ 匹配到最相关条款与原文行 → 查看匹配表（条款/得分/原文摘录/命中词）→「生成批注版并回写」下载副本（PDF 框选+便签；DOCX 标准 Word 批注；原件不改）。命令行：`tools/match_opinions.py`（`--annotate` 输出批注版副本）。

**工作流**：选择通道（PDF / 图片 或 Word）→ 上传 → 自动识别合同类型并推荐要点包（逐份确认，可改选；也可在侧栏切到「手动指定」）→ 解析（PDF 判字层/扫描件；DOCX 还原段落/表格/编号）
→ 条款切分（章—条结构，保留锚点：PDF 页码+坐标，DOCX 段落号+字符区间）→ 逐要点判定（规则 + 要点 `applies_to` 适用性矩阵 + 可选 AI 复核/反查/预审）→ 结论锚定原文 + 标注依据 → 人工复核（可采纳/驳回 AI 预审建议）→ 导出。

**自动选包 = 大模型通读合同内容**（`core/classify.py::llm_select_packs`）
1. 自动模式（推荐）默认由大模型通读合同正文全文（剔除目录页/置顶摘要）与 12 个要点包目录选包，输出 gate（合同/非合同）、domain（保险/银行）、业务包（0–3 个）及“不适用要点”清单；如偏好原版，可在侧栏「自动选包方式 → 离线规则匹配（原版）」恢复离线词表/名称区/正文词频匹配（不调用模型）+ 内容过滤；
2. 模型必须给出逐字摘自合同正文的 evidence 并回验；packs 只能是目录内业务包，通用包由系统按模型判定领域自动附带；
3. 超长合同按段切分后逐段由模型通读（每段均带原文引文），再汇总分段结果做最终选包；
4. 模型未启用/调用失败/输出非法或引文回验失败：**不退回离线匹配**，结果标为 `gate=存疑`、无要点包，需重试或切换「手动指定」并人工勾选确认；
5. 界面/CLI 结果标注「大模型选包（通读合同内容）」及选包理由/原文依据；旧规则分类器 `classify_document/classify_text` 仅保留作离线评测与历史兼容，不参与自动选包。
6. 手动指定模式仍由人工选包，审查前可选用规则做内容一致性提示（不改变人工选择）；离线规则自动模式与手动模式均可在完全离线环境下运行。

**按文件内容筛选要点包（`core.classify.content_pack_filter`，仅手动选包/旧兼容路径）**

1. 大模型通读合同选包（自动模式）不再用离线内容匹配筛选；该过滤只作用于手动指定要点包 / CLI `--packs` 路径（`run_audit_file(content_filter=True)`）：审查前用规则内容判定（门控 → 判域 → 名称命中 / 正文词频）逐个复核所选要点包；
2. 通用包只保留与文件所属领域一致的包（银行合同剔除保险通用包 `common`，保险合同剔除 `bank_general`；混合领域两者都保留）；业务包只保留分类器按内容选中的包与正文候选，错域业务包、同域但名称未命中且正文词频不在候选内的业务包会被剔除，原因写明领域特征与正文词频分；
3. 剔除结果不静默：结果卡、意见书 Markdown / DOCX 元信息表（“按内容过滤要点包”）、CLI 输出都会列明包名、文件名与原因；`meta.packs` 重写为实际参与的包；若所选包**全部**与内容不符，该文件报错跳过（不产出空报告）；正文无具体类型线索（T-08）时只校验领域，同域业务包尊重人工选择；非合同 / 文本不足 / 领域未知不做筛选；
4. 需要兼容旧行为时关闭：管线 `run_audit_file(..., content_filter=False)`、CLI `--no-content-filter`。

**AI 增强（侧栏「大模型（可选）」里的五个开关，默认开；关闭后退回纯规则）**
- **由大模型读取合同内容选包（自动模式唯一选包方式）**：把合同正文全文（剔除目录页/置顶摘要）与全部要点包目录交给模型通读，输出 gate/domain/业务包/不适用要点/理由/原文引文。输出校验：包 id 必须在目录内、跳过要点必须属于最终选中包且属于领域通用包或业务包、`evidence` 必须逐字来自合同正文；超长合同按段逐段模型通读再汇总。模型不可用/失败/引文失败时**不回退离线规则匹配**，标为存疑并要求重试或手动指定。跳过清单在结果卡单列可逐条取消；红线/高等级要点须单独勾选确认才跳过；选包缓存 key 含文件哈希+模型+提示词版本。
- **AI 复核规则结论（降低误报）**：对规则引擎判出的「不合规 / 疑似缺失」逐条（分批并发）交给模型对照原文复核。只有模型判「误报」并给出可回验原文时才改判为 通过 / 不适用 / 需人工确认（numeric 还必须在原文回验数值后由系统重算是否满足要求；`highlight` 无法从文字确认显著性时不得改判），否则维持原结论；引文无法在原文定位一律不采信。改判条数写入结果卡与意见书；被改判的条目保留原规则结论与 AI 理由，可追溯。
- **AI 反查规则通过项（降低漏报）**：对红线/高等级且规则判「通过」的可机检要点（numeric / keyword_absent / pair_conflict）做反向抽检。只有逐字引文回验 + 方法要件校验通过才升级：numeric 须引文含该数值且按 op/limit 重算确实不满足；keyword_absent 须引文含被禁原词；pair_conflict 须引文同时含互斥 A/B 双方。高等级改判「不合规」，红线项只转「需人工确认」。
- **AI 预审需人工确认项**：对最终仍为「需人工确认」的要点（不含排版显著性/数值类）生成「建议状态 + 置信度 + 原文引文 + 理由」，**不自动生效**；结果卡逐条「采纳建议 / 驳回建议」，采纳后改判并刷新指标、意见书、台账与批注版；引文回验不通过的建议直接丢弃。
- **条款识别逐行由 LLM 参与**：条款切分前把正文每一行（已剔除目录行）按批交给模型逐行判定角色（章 / 节 / 条款起始 / 标题折行 / 正文 / 非正文）；每行必须拿到模型标签，缺失行自动补问，仍失败的行退回规则兜底；若模型完全失败或识别条款数明显退化则回退规则切分。结果卡与意见书显示「LLM 逐行判定 N 行（模型标注/规则兜底/调用次数）→ 切分 M 条」。关闭后仅用规则切分。
- 说明：AI 选包跳过、AI 复核改判、通过项反查升级与 AI 预审采纳都会在「全部要点」、意见书、台账中留痕，不隐藏任何原始规则结论；机器结论仍须人工复核。

**OCR 默认策略**：PDF / 图片通道默认**强制 OCR 逐页扫描**（侧栏「强制 OCR 逐页扫描全部文件」默认勾选；`config.yaml` 的 `ocr.force` 默认 true）。即使电子 PDF 自带文本层也逐页 OCR，文字以 OCR 结果为准；若原件有文本层，会按其坐标把加粗/底纹/字号/字体样式回填到 OCR 行，供“显著提示/免责条款加粗”类检查使用。Word（DOCX）为原生数字文本，直接解析段落/表格/编号，不经过 OCR。批量/命令行可用 `tools/run_cli.py --no-force-ocr` 关闭强制 OCR。

**判定方法**（要点包 `method` 字段）
| 方法 | 用途 | 是否需要联网 |
| --- | --- | --- |
| `numeric` | 数值型硬指标（等待期、犹豫期、宽限期天数）；支持中文数字归一（九十日→90 日）并按原文回指 | 否 |
| `keyword_absent` | 违规表述（最终解释权、保证收益、单方变更） | 否 |
| `keyword_present` | 必备要素（免责章、现金价值、争议处理）；GEN-006 未检出声明转人工确认；支持 `hit_status`（命中即转人工复核，如 BCC-021/BGEN-031/ACC-013）与 `missing_status`（未命中转通过或人工） | 否 |
| `highlight` | 免责条款显著提示：加粗/底纹为主；字体族、字号、居中排版有区别但非加粗 → 需人工确认；跨包同框去重 | 否 |
| `pair_conflict` | 互斥表述组合（短期产品 + 保证续保；含保证续保的长期医疗险豁免） | 否 |
| `pattern_flag` | 邻近共现规则（等待期内出险→合同终止/仅退现金价值等，须在锚词窗口内命中） | 否 |
| `definition_scan` | 重疾疾病定义限定条件扫描（“须满足下列至少一项”+期限/认可医院、ICD-10 先天/遗传类）并检查加粗/底纹显著标识 → 需人工确认 | 否 |
| `llm` | 语义类（定义一致性、模糊表述、责任范围冲突） | 是（可关） |

开启「AI 参与选包」「AI 复核规则结论」「AI 通过项反查」「AI 预审人工项」后，模型分别参与**选包/适用性判断**、**规则结论复核（降误报）**、**通过项反查（降漏报）**与**人工确认项建议（只建议不自动生效）**。规则侧同时按 `applies_to` 做运行时适用性过滤（分红/万能/投连、财产险/责任险、保证续保/驾乘豁免、通用类银行合同不套业务包、非贷款合同不查年化利率等），并支持中文数字、字体/居中显著提示与跨包去重——这些判断离线也生效，不依赖模型。

**已知边界**
1. 扫描件无字体信息，“免责条款是否加粗”只能转人工确认——这是有意为之，不猜测。
2. OCR 对天数、比例等关键数字可能有识别误差，重要结论请对照原件。
3. 语义类判定受模型能力限制，一律标注置信度，低置信度自动降级为“需人工确认”。
4. AI 选包/复核/反查/预审的结论全部经过引文回验（numeric 另做数值回验）；模型不可用、超时或输出不合法时自动退回规则结果，不阻断离线流程。AI 调整选包须人工确认；AI 改判保留原规则结论供追溯；通过项反查的红线项只转需人工确认；AI 预审建议须人工采纳才改判。
5. 条款外的销售行为（录音、微信、宣传页）不在本版范围，仅提供话术比对入口。
6. 法规库中标注“条号待法务复核”的条目，正式对外前必须核对发文原文。
7. 批注版默认批注「不合规 + 疑似缺失 + 需人工确认」三档（侧栏「同时批注「需人工确认」项」默认勾选，可取消后仅在摘要清单列出）；「通过」项默认不批注（可勾选）。批注入口拒绝二次批注（`_批注版`/已有注释/含摘要页），解析时也会剥离置顶摘要页。
8. 判例合同评估（2026-12-19）：42 条已核实误报在规则侧全部修复（离线生效）；剩余 33 条灰项需人工定性，规则要点包仍为征询稿，正式对外前须经法务评审。
9. OCR 防卡死（2026-12-19）：OCR 会话限 4 线程并关闭线程自旋；渲染受单边 3600px / 总 12MP 上限约束（超限自动降采样并在解析说明中注明；图片按原始像素 1:1 OCR，不再被 200/220 DPI 放大）。单页识别超过 60s 或引擎初始化超过 45s 即判定挂起，跳过后续页面的 OCR 并退回文本层，结果页解析说明会写明超时页码；扫描件逐页显示 OCR 进度；类型识别与审查复用同一份已解析文档，不再二次 OCR。健康自检：`python tools/ocr_selftest.py`；可用 `IA_OCR_TIMEOUT` / `IA_OCR_INIT_TIMEOUT` / `IA_OCR_THREADS` / `IA_OCR_MAX_SIDE` / `IA_OCR_MAX_PIXELS` 调整。
10. 第四步 T4'/T2/T3（2026-12-20）：`core/llm_router.py` 支持 OpenAI 兼容多 provider（active/fallback/tasks/compat/headers/verify）、env 优先与旧配置兼容、429/5xx/超时退避重试、401/403/404 停用转 fallback、response_format 400 自动降级、非法 JSON/截断各重试 1 次、schema+引文回验通过才写缓存、provider 并发与 180s 预算、`LLM_MOCK=1`；`tools/mock_openai_server.py`（127.0.0.1，`/__stats` `/__config` `/__reset`）与 `tools/llm_smoke.py` 配套。批注版 DOCX（`core/annotate_docx.py`）已接入管线、界面与 CLI：固定四行 Word 批注、run 边界差分、表内段落/自动编号偏移换算、未锚定项单独计数、防二次批注、`extract_comment_ranges()` 回读校验；默认批注不合规+疑似缺失+需人工确认，侧栏可取消需人工确认或勾选通过项。长文档上下文预算（T3，`core/batch.py`）：正文 ≥25,000 字才启用，按 `max_ctx×0.8` 收紧每次 prompt（1 字符按 1 token 保守估算）；Top-K=8 + 前后各 1 条邻居条款；超长单条按关键词首/中/末开窗且锚点仍回填完整原文；S4-01/S4-02/S4-06 低于阈值走旧路径；可用 `batch.enabled=false` 或 CLI `--no-batch` 关闭。
11. 第四步 T5 四导出（2026-12-20）：`core/report.py::to_docx` 生成意见书 DOCX（元信息表 + 结论统计 + 风险清单 7 列表 + 需人工确认/通过/不适用 + 说明与免责 + 附录要点覆盖率与未锚定项），`export_names()` 统一四件套文件名；`core.pipeline.run_audit_file` 返回值新增 `docx`（字节流）与 `names`；界面四个导出按钮与 CLI 输出同步改用统一文件名（`<原名>_意见书.docx / _意见书.md / _台账.csv / _批注版.docx|pdf`）；批量审查单文件失败在结果区显示错误行、不中断其余文件。
12. 按文件内容筛选要点包（2026-12-20）：`core.classify.content_pack_filter` 在审查前按文件内容逐个复核所选要点包——错域包（如银行借款合同带保险通用包 `common`）与同域但内容未体现的类型包（名称未命中且正文词频不在识别候选内）剔除并写明原因；管线 `run_audit_file(content_filter=True)`、`classify_loaded`（含 AI 选包结果）、CLI、界面手动/自动模式统一生效；`meta.packs` 按实际保留包重写，意见书 MD/DOCX 增“按内容过滤要点包”行，结果卡提示剔除原因；全部所选包均不符时报错跳过；正文无类型线索（T-08）仅校验领域；可 `content_filter=False` / `--no-content-filter` 关闭。
13. P0/P1 精度与可信度改进（2026-12-21）：**疑似缺失口径治理**——信用卡申请材料类要点（BCC-001/002/003/004/007/018）在仅提供领用合约/分期细则单一分册时按材料分册门控转需人工确认（提示补充申请表/章程/重要提示/费率表）；GEN-014 核定 30 日、GEN-017 先予支付未约定改判通过（适用法定规则并注明）；短期一年期产品不适用长期险 CI-002/CI-007/GEN-007、纯重疾不适用 CI-009、津贴型医疗不适用 MED-005/MED-012；MED-001/CI-001 无等待期→通过、提及未写天数→需人工确认；LIFE-001/PROP-002 转需人工确认并回填相关锚点。**判例缺口覆盖**——新增 GEN-025（等待期内出险单方终止合同/仅退现金价值，pattern_flag 邻近共现）、CI-015（重疾定义附加限定条件扫描 + 加粗/底纹检查，definition_scan）、ACC-013（驾驶人/临时停放限定）、BCC-021（透支利息+违约金/分期手续费叠加综合年化可能超 24%）、BGEN-031（凭密码/凭证交易视为本人及密码泄露风险分配），命中均转需人工确认并锚定原文。**AI 可信度**——红线等级 LLM 判不合规一律降为需人工确认（保留红线等级、引文与依据，不计红线不合规）；PROP-011/GEN-010/CI-003 列入过报敏感清单，LLM 不合规转需人工确认；意见书新增「投保/签约流程留痕核对清单」「审查范围（未含特别约定/投保单等）」与自动版本提示；AI 预审建议入 CSV/意见书并统计采纳/驳回/待评估；AI 选包短文档给全文并放宽引文回验（仍须逐字出自全文）；相关条款锚点补全并标注“（相关条款）”。

**合规声明**：本工具输出为机器预审意见，供审查人员参考，不构成法律意见，不能替代人工审查结论。
"""
    )
    st.markdown("### 目录结构")
    st.code(
        """insurance_audit/
├─ app.py                  # Streamlit 界面（端口 9005）：PDF / 图片通道 + Word（DOCX）通道
├─ config.yaml             # 本机配置（API Key、OCR 默认值）
├─ core/
│  ├─ pipeline.py          # 统一审查管线（UI / CLI / 平台插件共用入口，不依赖 Streamlit）
│  ├─ loader.py            # PDF/图片 → 带坐标与字体信息的文本行；按扩展名分派 DOCX；OCR 渲染上限/原像素图片/进度/超时回退
│  ├─ loader_docx.py       # DOCX → 段落/表格/自动编号（para_idx、block、字符区间锚点）
│  ├─ anchor.py            # 统一锚点 Anchor（PDF：页码+框；DOCX：段落号+字符区间）
│  ├─ ocr.py               # RapidOCR 本地离线 OCR（限线程/关自旋，初始化与单页超时保护）
│  ├─ clause.py            # 章—条切分（PDF 页码 / DOCX 段落定位），保留锚点
│  ├─ classify.py          # 合同类型识别 → 要点包自动选择（车险/通用类合同规则）；ai_route：AI 选包与适用性
│  ├─ engine.py            # 规则引擎（8 种方法 + 中文数字 + 字体/居中显著提示 + applies_to 适用性 + 材料分册门控 + 相关条款锚点）+ AI 复核/反查/预审 + PDF/DOCX 锚点
│  ├─ annotate.py          # 批注版 PDF（仅 PDF / 图片通道；默认只框问题项；防二次批注/摘要剥离）
│  ├─ annotate_docx.py     # 批注版 DOCX（T2）：run 拆分 + Word 标准批注；固定四行；表内段落可锚；防二次批注；范围回读
│  ├─ llm_router.py        # OpenAI 兼容多 provider 适配层（重试/fallback/json_mode 降级/缓存/并发/预算/LLM_MOCK=1）
│  ├─ llm.py               # 语义判定 / 话术比对 / 选包复核 / 规则结论复核 / 通过项反查 / 人工项预审（OpenAI 格式端点，可关）
│  ├─ llm_router.py        # OpenAI 兼容多 provider 适配层（重试/fallback/json_mode 降级/缓存/预算/LLM_MOCK）
│  └─ report.py            # 四导出：意见书 DOCX / 意见书 MD / 台账 CSV（PDF/DOCX 通用）+ 导出文件名规范 export_names
├─ data/
│  ├─ regulations.yaml     # 法规依据库（133 条，全部核验）
│  ├─ contract_types.yaml  # 类型识别词表/阈值/域映射（法务可改）
│  ├─ checkpoints/*.yaml   # 审查要点包（12 包共 217 条：保险 8 包 122 + 银行 4 包 95）
│  └─ samples/             # 内置 PDF 样例；step4/docx/ 为 6 份合成 DOCX（含 manifest 真值）
└─ docs/法规依据索引.md      # 可交付的法规出处清单""",
        language="text",
    )
