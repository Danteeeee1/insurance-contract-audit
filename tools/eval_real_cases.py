# -*- coding: utf-8 -*-
"""真实案例/真实条款全量自测（2026-12-21）：真实 LLM 全功能审查并落盘结构化结果，供北大法宝核验与准确率统计。

范围（data/samples/）：
  - violation_cases 22（11 类判例 × 2，按 manifest packs 审查）
  - long_violation_cases 4（长条款判例，按 manifest packs；含 01 号 DOCX 副本 1 份）
  - penalized_cases 3（处罚案涉条款）
  - bank_cases/contracts 6（银行案例涉案条款/合约/细则/公告）
  - real_cases 10（持牌机构真实产品条款，无真值观察）
  - public_contracts/loan_guarantee 7（公开官方借款/担保合同，无真值观察）
  - bank_cases 顶层 10 份案例文书（判决/通报/罚单，仅做门控检查，不审）
用法：python tools/eval_real_cases.py [--out out/eval_real_2026-12-21] [--no-llm] [--limit N]
输出：records/{key}.json（逐文件）+ all_records.json + run.log；支持断点续跑（已存在 records 跳过）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml

from core import pipeline
from core.engine import ST_FAIL, ST_MISSING, ST_REVIEW
from core.llm import LLMClient
from core.loader import load_document
from core.registry import DATA_DIR, list_packs, load_checkpoints, load_regulations

S = os.path.join(DATA_DIR, "samples")
OUT_DEFAULT = os.path.join(ROOT, "out", "eval_real_2026-12-21")

_PENALIZED_FALLBACK = {
    "01_": ["common.yaml", "critical_illness.yaml"],
    "02_": ["common.yaml", "medical.yaml"],
    "03_": ["common.yaml", "medical.yaml"],
}


def _load_cfg():
    p = os.path.join(ROOT, "config.yaml")
    cfg = {}
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    return cfg


def _build_llm(cfg):
    llm_cfg = dict(cfg.get("llm") or {})
    llm_cfg.setdefault("concurrency", 8)
    llm_cfg["concurrency"] = int(llm_cfg.get("concurrency") or 8)
    llm_cfg["budget_sec"] = 600
    llm_cfg.setdefault("timeout", 90)
    llm_cfg["timeout"] = max(int(llm_cfg.get("timeout") or 90), 60)
    r = dict(llm_cfg.get("retry") or {})
    r.setdefault("max", 2)
    llm_cfg["retry"] = r
    llm = LLMClient.from_config(llm_cfg)
    return llm


def build_targets():
    targets = []
    # V: 判例违规条款
    vm = json.load(open(os.path.join(S, "violation_cases", "manifest.json"), encoding="utf-8"))
    for i, e in enumerate(vm["entries"], 1):
        targets.append({
            "key": f"V{i:02d}", "group": "violation", "path": os.path.join(S, "violation_cases", e["local_file"]),
            "packs": list(e.get("packs") or []), "manifest_packs": list(e.get("packs") or []),
            "case_no": e.get("case_no", ""), "court": e.get("court", ""), "type_cn": e.get("type_cn", ""),
            "product": e.get("product", ""), "provider": e.get("provider", ""),
            "version_note": e.get("version_note", ""),
        })
    # L: 长条款判例（+ 01 号 DOCX 副本）
    lm = json.load(open(os.path.join(S, "long_violation_cases", "manifest.json"), encoding="utf-8"))
    for i, e in enumerate(lm["entries"], 1):
        targets.append({
            "key": f"L{i:02d}", "group": "long_violation", "path": os.path.join(S, "long_violation_cases", e["file"]),
            "packs": list(e.get("packs") or []), "manifest_packs": list(e.get("packs") or []),
            "case_no": e.get("case_no", ""), "court": e.get("court", ""), "type_cn": e.get("type_cn", ""),
            "product": e.get("product", ""), "provider": e.get("insurer", ""),
            "version_note": e.get("version_note", ""),
        })
    docx01 = os.path.join(S, "long_violation_cases", "docx", "01_泰康健康百分百D款_豫17民终5661号.docx")
    if os.path.exists(docx01):
        targets.append({
            "key": "L01D", "group": "long_violation_docx", "path": docx01,
            "packs": ["common.yaml", "critical_illness.yaml"], "manifest_packs": ["common.yaml", "critical_illness.yaml"],
            "case_no": "（2023）豫17民终5661号", "court": "河南省驻马店市中级人民法院", "type_cn": "重疾险",
            "product": "泰康健康百分百D款重大疾病保险", "provider": "泰康人寿保险有限责任公司",
        })
    # P: 处罚案涉条款
    pdir = os.path.join(S, "penalized_cases")
    for i, fn in enumerate(sorted(f for f in os.listdir(pdir) if f.lower().endswith(".pdf")), 1):
        fb = next((v for k, v in _PENALIZED_FALLBACK.items() if fn.startswith(k)), [])
        targets.append({"key": f"P{i:02d}", "group": "penalized", "path": os.path.join(pdir, fn),
                        "packs": None, "fallback_packs": fb, "file": fn})
    # B: 银行案例涉案条款/合约
    bdir = os.path.join(S, "bank_cases", "contracts")
    if os.path.isdir(bdir):
        for i, fn in enumerate(sorted(f for f in os.listdir(bdir) if f.lower().endswith(".pdf")), 1):
            targets.append({"key": f"B{i:02d}", "group": "bank_case_contract", "path": os.path.join(bdir, fn),
                            "packs": None, "fallback_packs": [], "file": fn})
    # R: 持牌机构真实条款
    rdir = os.path.join(S, "real_cases")
    for i, fn in enumerate(sorted(f for f in os.listdir(rdir) if f.lower().endswith(".pdf")), 1):
        targets.append({"key": f"R{i:02d}", "group": "real_clause", "path": os.path.join(rdir, fn),
                        "packs": None, "fallback_packs": [], "file": fn})
    # C: 公开官方合同
    cdir = os.path.join(S, "public_contracts", "loan_guarantee")
    for i, fn in enumerate(sorted(f for f in os.listdir(cdir) if f.lower().endswith(".pdf")), 1):
        targets.append({"key": f"C{i:02d}", "group": "public_contract", "path": os.path.join(cdir, fn),
                        "packs": None, "fallback_packs": [], "file": fn})
    # N: 银行案例文书（只做门控检查）
    ndir = os.path.join(S, "bank_cases")
    for i, fn in enumerate(sorted(f for f in os.listdir(ndir) if f.lower().endswith(".pdf")), 1):
        targets.append({"key": f"N{i:02d}", "group": "case_document", "path": os.path.join(ndir, fn),
                        "packs": [], "gate_only": True, "file": fn})
    return targets


def _finding_dict(f):
    d = {}
    for k, v in f.__dict__.items():
        if k == "basis":
            continue
        if k == "evidence":
            ev = []
            for e in (v or []):
                if isinstance(e, dict):
                    ev.append({kk: (vv if not isinstance(vv, (bytes,)) else "") for kk, vv in e.items()})
                else:
                    ev.append(e)
            d[k] = ev
        elif k == "ai_advice":
            d[k] = v if isinstance(v, dict) else None
        elif isinstance(v, (str, int, float, bool, type(None), list, dict)):
            d[k] = v
        else:
            d[k] = str(v)
    d["basis"] = [{"id": b.get("id"), "citation": b.get("citation"), "verified": b.get("verified"),
                   "name": b.get("name"), "article": b.get("article")} for b in (f.basis or [])]
    return d


def process(target, llm, regs, pmap, batch_cfg, out_dir, use_llm=True):
    t0 = time.time()
    key = target["key"]
    path = target["path"]
    rec = {"key": key, "group": target["group"], "file": os.path.basename(path), "path": path,
           "case_no": target.get("case_no", ""), "court": target.get("court", ""),
           "product": target.get("product", ""), "provider": target.get("provider", ""),
           "type_cn": target.get("type_cn", ""), "ok": False, "error": ""}
    try:
        doc = load_document(path)
        rec["kind"] = doc.kind
        rec["pages"] = doc.page_count
        rec["para_count"] = getattr(doc, "para_count", 0)
        rec["ocr_pages"] = getattr(doc, "ocr_pages", 0)
        rec["chars"] = sum(len(l.text) for l in doc.lines)

        # 类型识别（规则 + AI 选包；门控文档只做规则门控）
        if target.get("gate_only"):
            route = pipeline.classify_loaded(doc, llm=None, ai_select=False)
        else:
            route = pipeline.classify_loaded(doc, llm=llm if use_llm else None,
                                            ai_select=bool(use_llm))
        ai_info = (route.evidence or {}).get("ai") or {}
        rec["route"] = {
            "gate": route.gate, "domain": route.domain, "primary": route.primary,
            "packs": list(route.packs or []), "business_packs": list(route.business_packs or []),
            "confidence": route.confidence, "source": route.source, "needs_confirm": route.needs_confirm,
            "rules": list((route.evidence or {}).get("rules") or []),
            "skip_checkpoints": list(route.skip_checkpoints or []),
            "ai": {k: ai_info.get(k) for k in ("ok", "changed", "packs", "reason", "error") if k in ai_info},
            "content_filter": (route.evidence or {}).get("content_filter"),
        }
        if target.get("gate_only"):
            rec["ok"] = True
            rec["elapsed"] = round(time.time() - t0, 2)
            return rec

        packs = target.get("packs")
        if packs is None:
            packs = list(route.packs or [])
            if not packs and target.get("fallback_packs"):
                packs = list(target["fallback_packs"])
                rec["packs_fallback"] = True
        packs = [f for f in packs if f in pmap]
        rec["packs_used"] = packs
        if not packs:
            rec["error"] = f"no_packs（gate={route.gate} domain={route.domain}）"
            rec["elapsed"] = round(time.time() - t0, 2)
            return rec

        cps = load_checkpoints([pmap[f]["path"] for f in packs], regs)
        skip_map = {}
        if set(packs) == set(route.packs or []) and route.source in ("rule+ai", "llm"):
            skip_map = {x["id"]: x.get("reason", "") for x in (route.skip_checkpoints or [])}
        meta_extra = {
            "packs": "、".join(str((pmap.get(f) or {}).get("label") or f) for f in packs),
            "version": "、".join(str((pmap.get(f) or {}).get("version") or "") for f in packs),
            "contract_type": target.get("type_cn") or rec["route"]["primary"] or route.domain,
            "confidence": route.confidence, "route_source": route.source,
        }
        _vn = str(target.get("version_note") or "")
        if any(k in _vn for k in ("不同", "差异", "不一致", "不相符", "已更新", "年度版本")):
            # 版本差异提示：P1-8，写入意见书顶部与界面
            meta_extra["version_note"] = ("条款版本提示：" + _vn.rstrip("。；; ") +
                                          "。本提示据判例样本库版本备注生成；请以案涉签署年度适用条款为准。")
        r = pipeline.run_audit_file(path, cps, name=os.path.basename(path), llm=llm if use_llm else None,
                                    use_llm=use_llm, ai_review=use_llm, ai_recheck_pass=use_llm,
                                    ai_advice=use_llm, skip_checkpoints=skip_map, meta_extra=meta_extra,
                                    doc=doc, batch=batch_cfg, content_filter=(route.source != "llm"))
        rec["summary"] = r["summary"]
        rec["ai_stats"] = r["ai_stats"]
        rec["used_llm"] = r["used_llm"]
        rec["batch_used"] = r.get("batch_used")
        rec["doc_chars"] = r.get("doc_chars")
        rec["packs_filtered"] = r.get("packs_filtered") or []
        rec["meta"] = r.get("meta") or {}
        rec["findings"] = [_finding_dict(f) for f in r["findings"]]
        rec["llm_error"] = r.get("llm_error")

        # 批注版统计（默认范围与界面一致：不合规 + 疑似缺失 + 需人工确认）
        try:
            if doc.kind == "docx":
                an = pipeline.annotate_docx_file(path, r, statuses=(ST_FAIL, ST_MISSING, ST_REVIEW))
            else:
                an = pipeline.annotate_pdf_file(path, r, statuses=(ST_FAIL, ST_MISSING, ST_REVIEW))
            st = an.get("stat") or {}
            rec["annot"] = {k: st.get(k) for k in (
                "n_box", "n_note", "n_finding", "anchorable_missing", "total_missing",
                "anchored_missing", "total_review", "anchored_review", "summary_pages", "size",
                "n_comment", "n_anchored", "n_unresolved") if k in st}
            rec["annot"]["error"] = an.get("error")
        except Exception as exc:
            rec["annot"] = {"error": f"{type(exc).__name__}: {exc}"}

        rec["ok"] = True
    except Exception as exc:
        rec["error"] = f"{type(exc).__name__}: {exc}"
        rec["trace"] = traceback.format_exc()[-1200:]
    rec["elapsed"] = round(time.time() - t0, 2)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT_DEFAULT)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="")
    ap.add_argument("--resume", action="store_true", default=True)
    args = ap.parse_args()
    out_dir = args.out
    rec_dir = os.path.join(out_dir, "records")
    os.makedirs(rec_dir, exist_ok=True)
    cfg = _load_cfg()
    batch_cfg = cfg.get("batch") or {"enabled": True, "char_threshold": 25000, "prompt_ratio": 0.8}
    use_llm = not args.no_llm
    llm = _build_llm(cfg) if use_llm else None
    if use_llm and (llm is None or not llm.enabled):
        print("LLM 不可用（config.yaml）"); return 2
    regs = load_regulations()
    pmap = {p["file"]: p for p in list_packs()}
    targets = build_targets()
    if args.only:
        only = set(args.only.split(","))
        targets = [t for t in targets if t["key"] in only or t["group"] in only]
    if args.limit:
        targets = targets[:args.limit]
    print(f"[eval_real] out={out_dir} | targets={len(targets)} | use_llm={use_llm} | llm={llm.identity() if llm else 'off'}", flush=True)
    todo = [t for t in targets if not (args.resume and os.path.exists(os.path.join(rec_dir, t["key"] + ".json")))]
    print(f"[eval_real] todo={len(todo)}（已有记录跳过）", flush=True)
    for i, t in enumerate(todo, 1):
        t0 = time.time()
        rec = process(t, llm, regs, pmap, batch_cfg, out_dir, use_llm=use_llm)
        with open(os.path.join(rec_dir, t["key"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        s = rec.get("summary") or {}
        if t.get("gate_only"):
            msg = f"gate={rec['route']['gate']} domain={rec['route']['domain']} packs={rec['route']['packs']}"
        elif rec.get("ok"):
            msg = (f"packs={','.join(rec.get('packs_used') or [])} | {s.get('总要点数')}点 "
                   f"红线{s.get('红线不合规')}/不合规{s.get('不合规')}/缺{s.get('疑似缺失')}/人工{s.get('需人工确认')}/过{s.get('通过')}/NA{s.get('不适用')}"
                   f" | annot={rec.get('annot', {}).get('n_note', rec.get('annot', {}).get('n_comment', '?'))}")
        else:
            msg = f"FAIL: {rec.get('error')}"
        print(f"[{i}/{len(todo)}] {rec['key']} {rec['file'][:46]} | {rec['elapsed']}s | {msg}", flush=True)
        if rec.get("llm_error"):
            print(f"      llm_error: {rec['llm_error'][:160]}", flush=True)

    # 汇总
    all_recs = []
    for fn in sorted(os.listdir(rec_dir)):
        if fn.endswith(".json"):
            with open(os.path.join(rec_dir, fn), "r", encoding="utf-8") as f:
                all_recs.append(json.load(f))
    with open(os.path.join(out_dir, "all_records.json"), "w", encoding="utf-8") as f:
        json.dump(all_recs, f, ensure_ascii=False)
    print(f"[eval_real] done: records={len(all_recs)} → {os.path.join(out_dir, 'all_records.json')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
