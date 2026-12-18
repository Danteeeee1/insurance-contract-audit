# -*- coding: utf-8 -*-
"""保险合同条款智能预审助手（第一版）

运行：streamlit run app.py    →  http://localhost:9005
离线可用：解析/OCR/规则审查全部本地完成；大模型仅用于语义类要点，可开关。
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

from core.classify import classify_document, llm_refine, suggested_packs_for
from core.llm import LLMClient
from core.loader import load_document
from core.ocr import engine_status
from core.pipeline import (
    CHANNEL_DOCX, CHANNEL_PDF, annotate_pdf_file, run_audit_file,
)
from core.registry import DATA_DIR, list_packs, load_checkpoints, load_regulations
from core import report as report_mod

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
        "llm": {"api_key": "", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "enabled": True},
        "ocr": {"dpi": 220, "force": False},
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
    if os.environ.get("DEEPSEEK_API_KEY"):
        cfg["llm"]["api_key"] = os.environ["DEEPSEEK_API_KEY"]
    return cfg


def cfg_save_llm(api_key: str, base_url: str, model: str):
    data = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except Exception:
            data = {}
    data.setdefault("llm", {})
    data["llm"].update({"api_key": api_key, "base_url": base_url, "model": model})
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


@st.cache_resource(show_spinner=False)
def _regs():
    return load_regulations()


@st.cache_resource(show_spinner=False)
def _packs():
    return list_packs()


def _load_cps(files: tuple):
    return load_checkpoints(list(files), _regs())


_SRC_LABEL = {
    "rule": "自动识别（规则）",
    "rule+llm": "自动识别（规则+模型复核）",
    "manual": "人工确认/选定",
}


def _file_hash(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


def _classify_upload(uf, dpi: int, force_ocr: bool, llm=None, llm_tag: str = "off"):
    """上传文件 → (内容哈希, ClassifyResult)。按内容哈希缓存在 session_state，避免每次重跑都解析/OCR。

    低置信且开启了模型时做一次受约束复核（core.classify.llm_refine）；失败时规则结果原样返回。
    """
    data = uf.getvalue()
    h = _file_hash(data)
    cache = st.session_state.setdefault("route_cache", {})
    ent = cache.get(h)
    if ent is None or ent.get("llm_tag") != llm_tag:
        tmp = os.path.join(tempfile.gettempdir(), f"ia_cls_{h}_{os.path.basename(uf.name)}")
        with open(tmp, "wb") as f:
            f.write(data)
        try:
            doc = load_document(tmp, dpi=dpi, force_ocr=force_ocr)
            res = classify_document(doc)
            if llm is not None and getattr(llm, "enabled", False) \
                    and res.gate == "合同" and res.confidence == "低":
                res = llm_refine(res, (res.evidence or {}).get("zone", ""), llm)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        cache[h] = {"llm_tag": llm_tag, "result": res}
        # 结果变化 → 重置该文件的选包与确认状态
        for k in (f"route_packs_{h}", f"route_ok_{h}"):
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
    '<div class="small-note">上传合同 <b>PDF / 图片</b> 或 <b>Word（.docx）</b> → 自动识别合同类型并推荐要点包（可逐份改选）→ '
    '系统给出预审意见：结论锚定原文（PDF 为页码+坐标框，DOCX 为段落号+字符区间）、依据可回溯、风险分级。'
    '<b>机器预审意见须经审查人员复核</b>，不构成法律意见。</div>',
    unsafe_allow_html=True,
)
st.write("")
channel_label = st.radio(
    "审查通道", [CH_PDF, CH_DOCX], index=0, horizontal=True, key="doc_channel",
    label_visibility="collapsed",
    help="两条通道共用同一审查内核与要点包，解析与导出各自独立：PDF / 图片通道保留批注版 PDF；"
         "Word 通道直接解析段落、表格与自动编号（批注版 DOCX 由 T2 接入）。",
)
channel = CHANNEL_DOCX if channel_label.startswith("Word") else CHANNEL_PDF
st.caption(
    "当前通道：PDF / 图片 → 证据 = 页码 + 坐标框，可导出批注版 PDF（原件不动）"
    if channel == CHANNEL_PDF else
    "当前通道：Word（DOCX）→ 证据 = 段落号 + 字符区间（表格内段落带 tbl 地址），可导出意见书 Markdown / 台账 CSV；批注版 DOCX 由 T2 接入"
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
        help="自动：上传后识别合同类型 → 推荐要点包（通用包 + 业务包），可逐份增删；"
             "低置信 / 非合同 / 混合类型不预选业务包，须人工确认。手动：完全沿用原有自选包方式。",
    )
    auto_mode = route_mode.startswith("自动")

    if auto_mode:
        sel_packs = []
        st.caption("自动模式：先识别合同类型再推荐要点包（识别粒度到要点包，不做产品级细类）；"
                   "「通用包」随域自动带，业务包按名称区命中或正文兜底推荐。")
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
        force_ocr = st.checkbox("强制按扫描件处理（OCR）", value=bool(cfg["ocr"].get("force", False)),
                                help="电子 PDF 若字层错乱，可强制 OCR。图片文件始终走 OCR。")
        dpi = st.select_slider("OCR 渲染 DPI", options=[150, 220, 300, 360], value=int(cfg["ocr"].get("dpi", 220)),
                               help="字号小、扫描质量差时提高 DPI；代价是耗时线性增加。")

        st.markdown("---")
        st.markdown("### 批注版 PDF（PDF 通道）")
        annotate_on = st.checkbox("输出批注版（原件不动，另存副本）", value=True,
                                  help="在原件副本上逐条框选命中条款 + 页边便签（含结论/依据/修改建议），"
                                       "文首置顶「预审批注摘要」页；可用阅读器「注释」面板逐条采纳或删除。")
        annotate_all = st.checkbox("连「通过」项也批注", value=False, disabled=not annotate_on,
                                   help="默认只批注不合规、疑似缺失、需人工确认三类，避免整页都是框。")
    else:
        force_ocr, dpi, annotate_on, annotate_all = False, 220, False, False
        st.markdown("### Word 文档解析（DOCX 通道）")
        st.caption("直接读取段落、表格单元格与 numbering.xml 自动编号（如“第四条”“1、”），按「段落号 + 字符区间」锚定，"
                   "不依赖 OCR 与页码。批注版 DOCX 由 T2（core.annotate_docx）接入；"
                   "当前导出预审意见书（Markdown）与审查台账（CSV）。")

    st.markdown("---")
    st.markdown("### 大模型（可选）")
    use_llm = st.toggle("启用语义审查", value=bool(cfg["llm"].get("enabled", True)),
                        help="关闭后仅为规则引擎结果，语义类要点自动转为人工确认。")
    api_key = st.text_input("DeepSeek API Key", value=cfg["llm"].get("api_key", ""), type="password",
                            help="仅保存在本机 config.yaml，不会上传到第三方。")
    with st.expander("模型参数", expanded=False):
        base_url = st.text_input("Base URL", value=cfg["llm"].get("base_url", "https://api.deepseek.com"),
                                 key="base_url_input")
        model = st.text_input("模型名", value=cfg["llm"].get("model", "deepseek-chat"), key="model_input")
        if st.button("保存到本机配置", use_container_width=True):
            cfg_save_llm(api_key, base_url, model)
            st.success("已保存到 config.yaml")
    st.markdown("---")
    ocr_state = engine_status()
    st.caption(
        f"OCR 引擎：{'可用' if ocr_state['available'] else '不可用'}（{ocr_state['backend']}）"
    )
    if not ocr_state["available"]:
        st.warning("OCR 依赖未就绪，扫描件将无法识别。请执行：pip install rapidocr-onnxruntime")
    st.caption("解析、OCR、规则判定均在本机完成，断网可用。")

# ---------------------------------------------------------------------- tabs
tab_run, tab_reg, tab_pack, tab_claim, tab_about = st.tabs(
    ["审查结果", "法规依据索引", "要点包", "销售口径核查", "使用说明"]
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
    llm_cls, llm_tag = None, "off"
    if auto_mode and uploaded:
        if use_llm and (api_key or "").strip():
            llm_cls = LLMClient(api_key=api_key, base_url=base_url, model=model)
            llm_tag = f"{base_url}|{model}"
        st.markdown("#### ① 识别与选包（逐份确认）")
        st.caption("规则识别只看文档开头名称区（PDF 取首页文本，Word 取开头文本；先剥离机构名）+ 正文词频佐证；"
                   "低置信 / 非合同 / 混合类型不预选业务包，须人工点选并勾选确认。")
        for uf in uploaded:
            h, res = _classify_upload(uf, dpi, force_ocr, llm_cls, llm_tag)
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
                for note in ((res.evidence or {}).get("notes") or [])[:2]:
                    st.caption("· " + note)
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
                if res.needs_confirm:
                    st.checkbox("我已核对依据并确认该文件的选包（低置信 / 非合同 / 追加包须人工确认）", key=ok_key)
            sel_now = list(st.session_state.get(wk) or [])
            if not sel_now:
                auto_ready = False
            if res.needs_confirm and not st.session_state.get(ok_key):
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
                    doc0 = load_document(p, dpi=dpi, force_ocr=force_ocr)
                    res0 = classify_document(doc0)
                    files0 = list(res0.packs) or [f for f in ("common.yaml", "critical_illness.yaml") if f in pack_map]
                    plans.append({"name": nm, "path": p, "files": files0, "route": res0,
                                  "source": res0.source if files0 == list(res0.packs) else "manual"})
                else:
                    plans.append({"name": nm, "path": p, "files": list(sel_packs), "route": None, "source": "manual"})
        elif use_sample and channel == CHANNEL_DOCX and docx_samples:
            nm = docx_pick or docx_samples[0]
            p = os.path.join(docx_dir, nm)
            if auto_mode:
                doc0 = load_document(p)
                res0 = classify_document(doc0)
                files0 = list(res0.packs) or [f for f in ("bank_general.yaml", "bank_loan.yaml") if f in pack_map]
                plans.append({"name": nm, "path": p, "files": files0, "route": res0,
                              "source": res0.source if files0 == list(res0.packs) else "manual"})
            else:
                plans.append({"name": nm, "path": p, "files": list(sel_packs), "route": None, "source": "manual"})
        elif auto_mode:
            for uf in uploaded:
                data = uf.getvalue()
                h = _file_hash(data)
                ent = (st.session_state.get("route_cache") or {}).get(h)
                if not ent:
                    st.warning(f"{uf.name} 的识别结果已失效，请重新上传。")
                    continue
                res = ent["result"]
                files = list(st.session_state.get(f"route_packs_{h}") or res.packs or [])
                src = res.source if files == list(res.packs) else "manual"
                tmp = os.path.join(tempfile.gettempdir(), f"ia_{int(time.time() * 1000)}_{uf.name}")
                with open(tmp, "wb") as f:
                    f.write(data)
                plans.append({"name": uf.name, "path": tmp, "files": files, "route": res, "source": src})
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
            llm = LLMClient(api_key=api_key or "", base_url=base_url, model=model) if use_llm else None
            if use_llm and not (api_key or "").strip():
                st.info("未填写 API Key，本次仅运行规则引擎。")
                llm = None

            rb = st.session_state.get("results_by_channel")
            if not isinstance(rb, dict):
                rb = {}
                st.session_state["results_by_channel"] = rb
            results = []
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
                    r = run_audit_file(path, cps, name=name, dpi=dpi, force_ocr=force_ocr,
                                       llm=llm, use_llm=bool(llm and llm.enabled), meta_extra=meta_extra)
                except Exception as exc:  # 单文件失败不中断其他文件
                    st.warning(f"{name} 审查失败（已跳过，不影响其他文件）：{type(exc).__name__}: {exc}")
                    continue

                annot = {"data": None, "stat": None, "error": None}
                if r["channel"] == CHANNEL_PDF and annotate_on:
                    prog.progress((i + 0.85) / len(plans), text=f"生成批注版 PDF：{name}")
                    try:
                        annot = annotate_pdf_file(path, r, include_passed=annotate_all)
                    except Exception as exc:  # 批注失败不阻断审查结论输出
                        annot = {"data": None, "stat": None,
                                 "error": f"{type(exc).__name__}: {exc}"}

                results.append(
                    {
                        "name": name,
                        "channel": r["channel"],
                        "doc": r["doc"],
                        "clauses": r["clauses"],
                        "findings": r["findings"],
                        "summary": r["summary"],
                        "md": r["md"],
                        "csv": r["csv"],
                        "elapsed": r["elapsed"],
                        "llm_error": r["llm_error"],
                        "used_llm": r["used_llm"],
                        "annot": annot,
                        "route": {
                            "type": type_label, "confidence": conf, "source": src_label,
                            "files": list(files),
                            "domain": route.domain if route is not None else "",
                            "gate": route.gate if route is not None else "",
                            "notes": ((route.evidence or {}).get("notes") or [])[:3] if route is not None else [],
                        },
                    }
                )
            prog.progress(1.0, text="完成")
            rb[channel] = results
            st.session_state["results_by_channel"] = rb
            if llm and llm.last_error:
                st.warning(f"大模型调用存在异常：{llm.last_error}（相关要点已转为人工确认）")

    rb = st.session_state.get("results_by_channel")
    results = (rb.get(channel) if isinstance(rb, dict) else None) or []
    if not results:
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
            form_txt = (f'形态：{"扫描件 OCR（" + str(doc.ocr_pages) + " 页）" if doc.used_ocr else "电子文本 PDF"}'
                        f' ｜ 页数：{doc.page_count} ｜ 条款：{len(r["clauses"])} 条')
        st.markdown(
            f'<div class="small-note">{form_txt}'
            f' ｜ 耗时：{r["elapsed"]}s'
            f' ｜ 审查方式：规则引擎{" + 大模型语义辅助" if r.get("used_llm") else "（纯离线）"}{route_txt}</div>',
            unsafe_allow_html=True,
        )
        for note in rt.get("notes") or []:
            st.caption("识别说明：" + note)
        for note in doc.notes:
            st.caption(note)

        m = st.columns(6)
        m[0].metric("总要点", s.get("总要点数", 0))
        m[1].metric("红线不合规", s.get("红线不合规", 0))
        m[2].metric("不合规合计", s.get("不合规", 0))
        m[3].metric("疑似缺失", s.get("疑似缺失", 0))
        m[4].metric("需人工确认", s.get("需人工确认", 0))
        m[5].metric("通过", s.get("通过", 0))

        d1, d2, d3 = st.columns([1, 1, 1])
        stem = os.path.splitext(r["name"])[0]
        d1.download_button("下载预审意见书（Markdown）", r["md"].encode("utf-8"),
                           file_name=f"预审意见书_{stem}.md",
                           mime="text/markdown", use_container_width=True, key=f"md_{r['name']}")
        d2.download_button("下载审查台账（CSV）", r["csv"],
                           file_name=f"审查台账_{stem}.csv",
                           mime="text/csv", use_container_width=True, key=f"csv_{r['name']}")
        an = r.get("annot") or {}
        if is_docx_doc:
            if an.get("data"):
                d3.download_button("下载批注版 DOCX", an["data"],
                                   file_name=f"{stem}_批注版.docx",
                                   mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                   type="primary", use_container_width=True, key=f"annot_{r['name']}")
            else:
                d3.button("批注版 DOCX（T2 接入）", disabled=True, use_container_width=True,
                          key=f"annot0_{r['name']}")
            st.caption("Word 通道：导出预审意见书（Markdown）与审查台账（CSV）；批注版 DOCX 由 T2 的 "
                       "core.annotate_docx 接入（锚点：段落号 + 字符区间，表格内段落带 tbl 地址）。")
        elif an.get("data"):
            d3.download_button("下载批注版 PDF", an["data"],
                               file_name=f"{stem}_批注版.pdf", mime="application/pdf",
                               type="primary", use_container_width=True, key=f"annot_{r['name']}")
        else:
            d3.button("批注版未生成", disabled=True, use_container_width=True, key=f"annot0_{r['name']}")

        if an.get("error"):
            st.warning(f"批注版生成失败（审查结论不受影响）：{an['error']}")
        elif an.get("stat"):
            st_annot = an["stat"]
            st.caption(
                f"批注版：{st_annot['n_box']} 处框选 + {st_annot['n_note']} 条页边便签，"
                f"覆盖 {st_annot['n_finding']} 个要点；文首置顶摘要 {st_annot['summary_pages']} 页"
                f"（侧栏可跳转，原件页码已同步标注为 P原页），"
                f"需人工确认已锚定原文 {st_annot['anchored_review']}/{st_annot['total_review']} 项，"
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
                st.caption(f"判定方法：{f.method} ｜ 置信度：{f.confidence:.2f} ｜ 要点包：{f.pack}")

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
    st.caption("要点包是审查能力的载体：每条要点包含标准要求、审查方法、修改建议、依据与风险等级。")
    pack_rows = []
    for p in packs:
        pack_rows.append({"要点包": p["label"], "领域": p["domain"], "类型": p["pack_type"],
                          "版本": p["version"], "状态": p["status"], "要点数": p["count"],
                          "适用": "、".join(p["applies_to"]) or "通用"})
    st.dataframe(pd.DataFrame(pack_rows), use_container_width=True, hide_index=True)

    sel = st.selectbox("查看要点明细", [p["file"] for p in packs],
                       format_func=lambda x: next(p["label"] for p in packs if p["file"] == x))
    cps = _load_cps((sel,))
    broken = {c["id"]: c["_basis_broken"] for c in cps if c["_basis_broken"]}
    if broken:
        st.error(f"以下要点的依据 id 在法规库中不存在，需修正：{broken}")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "编号": c["id"],
                    "风险": c["level"],
                    "审查要点": c["title"],
                    "方法": c["method"],
                    "依据": "；".join(b["citation"] for b in c["_basis"]),
                }
                for c in cps
            ]
        ),
        use_container_width=True, hide_index=True, height=420,
    )
    with open(os.path.join(DATA_DIR, "checkpoints", sel), "r", encoding="utf-8") as f:
        st.download_button("下载该要点包 YAML", f.read().encode("utf-8"), file_name=sel,
                           mime="text/yaml", use_container_width=False)

# =============================================================== 销售口径核查
with tab_claim:
    st.markdown("### 销售口径核查（业务员提到的点，条款里有没有）")
    st.caption("把业务员的话术/承诺贴进来，系统逐条与条款比对：A 明确支持 · B 需附加条件但未说明 · C 与条款矛盾 · D 条款未提及。"
               "本功能依赖大模型，需在左侧启用并配置 API Key。")
    if not (use_llm and (api_key or "").strip()):
        st.info("当前未启用大模型，无法进行语义比对。可在左侧开启并填写 API Key。")
    target = st.selectbox("比对基准合同", [r["name"] for r in results] if results else ["（请先在“审查结果”页完成一次审查）"])
    claims_txt = st.text_area(
        "业务员话术（一行一条，或用句号分隔）",
        placeholder="例如：\n这个产品保证续保，停售了也能续\n确诊即赔，不用住院也能赔\n随时可以全额退保，一分不损失",
        height=180,
    )
    if st.button("开始比对", type="primary", disabled=not (results and claims_txt.strip() and use_llm)):
        r = next((x for x in results if x["name"] == target), None)
        llm = LLMClient(api_key=api_key, base_url=base_url, model=model)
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
| PDF / 图片通道 | `.pdf`、`.png/.jpg/.bmp/.tif/...` | 文本层（页码 + 坐标框）或本地 OCR；批注版 PDF 在**副本**上框选命中条款并加页边便签、文首置顶摘要页，原件不动 | 预审意见书 Markdown、审查台账 CSV、**批注版 PDF** |
| Word 文档通道（DOCX） | `.docx` | `core/loader_docx.py`：正文段落、表格单元格（块地址 `tbl:表序:行:列`）、`numbering.xml` 自动编号还原（如“第四条”“1、”）；锚点 = 段落号 `para_idx` + 字符区间 `[char_start, char_end)`，表格内段落同样可锚 | 预审意见书 Markdown、审查台账 CSV；批注版 DOCX 由 T2（`core.annotate_docx`）接入，出口已预留 |

**面向平台插件的分层**：`core/pipeline.py` 是统一入口（`detect_channel / classify_file / run_audit_file / annotate_pdf_file`），不依赖 Streamlit、不持有界面状态；`app.py` 只是两条通道的薄界面。后期嵌入对方平台时，宿主后端或插件直接调用 `core.pipeline` 即可，两条通道的解析、锚点与导出互不耦合。

**工作流**：选择通道（PDF / 图片 或 Word）→ 上传 → 自动识别合同类型并推荐要点包（逐份确认，可改选；也可在侧栏切到「手动指定」）→ 解析（PDF 判字层/扫描件；DOCX 还原段落/表格/编号）
→ 条款切分（章—条结构，保留锚点：PDF 页码+坐标，DOCX 段落号+字符区间）→ 逐要点判定 → 结论锚定原文 + 标注依据 → 人工复核 → 导出。

**类型识别与自动选包**（`core/classify.py` + `data/contract_types.yaml`）
1. 门控：先判断是不是合同（自指词密度与占比）；判例、监管文书、费率公告等不推荐包，需手动选。
2. 判域：首页名称区命中保险/银行类型模式；无命中时按域特征词（≥3 种且 ≥2× 次域）。双域 → 混合，不自动组合。
3. 类型：名称区优先（最右中心词为主类型，可带附加类型），正文词频只做排序、冲突检测与兜底；借款合同含独立担保专章才追加担保包。
4. 不硬猜：低置信 / 非合同 / 混合 / 未知 → 不预选业务包，必须人工点选并确认后才能开始审查；开启模型时可对低置信做一次受约束复核（引文须逐字回传验真）。
5. 意见书与台账记录合同类型、置信度、识别方式（规则 / 规则+模型 / 人工改选）。

**判定方法**（要点包 `method` 字段）
| 方法 | 用途 | 是否需要联网 |
| --- | --- | --- |
| `numeric` | 数值型硬指标（等待期、犹豫期、宽限期天数） | 否 |
| `keyword_absent` | 违规表述（最终解释权、保证收益、单方变更） | 否 |
| `keyword_present` | 必备要素（免责章、现金价值、争议处理） | 否 |
| `highlight` | 免责条款是否加粗提示（读字体信息） | 否 |
| `pair_conflict` | 互斥表述组合（短期产品 + 保证续保） | 否 |
| `llm` | 语义类（定义一致性、模糊表述、责任范围冲突） | 是（可关） |

**已知边界**
1. 扫描件无字体信息，“免责条款是否加粗”只能转人工确认——这是有意为之，不猜测。
2. OCR 对天数、比例等关键数字可能有识别误差，重要结论请对照原件。
3. 语义类判定受模型能力限制，一律标注置信度，低置信度自动降级为“需人工确认”。
4. 条款外的销售行为（录音、微信、宣传页）不在本版范围，仅提供话术比对入口。
5. 法规库中标注“条号待法务复核”的条目，正式对外前必须核对发文原文。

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
│  ├─ loader.py            # PDF/图片 → 带坐标与字体信息的文本行；按扩展名分派 DOCX
│  ├─ loader_docx.py       # DOCX → 段落/表格/自动编号（para_idx、block、字符区间锚点）
│  ├─ anchor.py            # 统一锚点 Anchor（PDF：页码+框；DOCX：段落号+字符区间）
│  ├─ ocr.py               # RapidOCR 本地离线 OCR
│  ├─ clause.py            # 章—条切分（PDF 页码 / DOCX 段落定位），保留锚点
│  ├─ classify.py          # 合同类型识别 → 要点包自动选择（门控/判域/名称区优先/正文佐证/LLM 复核）
│  ├─ engine.py            # 规则引擎（6 种审查方法；PDF 与 DOCX 证据锚点）
│  ├─ annotate.py          # 批注版 PDF（仅 PDF / 图片通道）
│  ├─ llm.py               # 语义判定 / 话术比对 / 类型复核（OpenAI 格式端点，可关）
│  └─ report.py            # 意见书与台账导出（PDF/DOCX 通用，含合同类型 meta）
├─ data/
│  ├─ regulations.yaml     # 法规依据库（131 条：保险 65 + 银行 66）
│  ├─ contract_types.yaml  # 类型识别词表/阈值/域映射（法务可改）
│  ├─ checkpoints/*.yaml   # 审查要点包（12 包共 200 条：保险 8 包 110 + 银行 4 包 90）
│  └─ samples/             # 内置 PDF 样例；step4/docx/ 为 6 份合成 DOCX（含 manifest 真值）
└─ docs/法规依据索引.md      # 可交付的法规出处清单""",
        language="text",
    )
