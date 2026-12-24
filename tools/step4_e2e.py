# -*- coding: utf-8 -*-
"""第四步 DOCX 全链路联调（T6）：S4-02 / S4-03 四导出 + 批注 + manifest 真值；S4-01 双通道差分。

用法（在项目根目录）：
  python tools/step4_e2e.py --mode offline    # 纯规则离线：确定性门禁（expected.rule / must_not_hit / 修复版零高红线）
  python tools/step4_e2e.py --mode mock       # 本地 mock LLM 全链路：AI 复核 / 通过项反查 / 人工项预审
  python tools/step4_e2e.py --mode real       # 真实 OpenAI 兼容端点（读 config.yaml 的 llm 段；含 AI 参与选包）
  optional: --no-ai（关闭 AI 选包/复核/反查/预审，只做 llm 语义判定）、--out <目录>、--only S4-02,S4-01

产物：<out>/<原名>_意见书.docx / _意见书.md / _台账.csv / _批注版.docx；默认 out/step4_e2e_<mode>。
退出码：0 = 全部断言通过；1 = 有断言失败；2 = 模式/配置不可用。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml

from core.annotate_docx import read_comments
from core.clause import parse_clauses
from core.engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW, run_audit, summarize
from core.llm import LLMClient
from core.loader import load_document
from core.pipeline import annotate_docx_file, classify_loaded, run_audit_file
from core.registry import DATA_DIR, list_packs, load_checkpoints, load_regulations

SAMPLE_DIR = os.path.join(DATA_DIR, "samples")
S4_DIR = os.path.join(SAMPLE_DIR, "step4")
PUB_DIR = os.path.join(SAMPLE_DIR, "public_contracts", "loan_guarantee")
CONFIG_PATH = os.path.join(ROOT, "config.yaml")

_SRC_LABEL = {"llm": "大模型选包（通读合同内容）", "rule": "自动识别（规则·兼容旧评测）",
              "rule+llm": "自动识别（规则+模型复核）", "rule+ai": "自动识别（规则+AI）",
              "manual": "人工选包"}


def _load_manifest():
    with open(os.path.join(S4_DIR, "manifest.yaml"), "r", encoding="utf-8") as f:
        man = yaml.safe_load(f) or {}
    return {s["id"]: s for s in (man.get("samples") or [])}


def _load_llm_cfg():
    if not os.path.exists(CONFIG_PATH):
        return {}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("llm") or {}


def _build_llm(mode, handle):
    if mode == "offline":
        return None
    if mode == "mock":
        env = {"LLM_MOCK": "1", "LLM_MOCK_URL": handle.base_url}
        os.environ.update(env)
        llm = LLMClient.from_config({
            "providers": [{"name": "mock", "base_url": handle.base_url, "model": "mock-step4",
                           "api_key": "mock-key", "timeout": 15, "max_ctx": 8000,
                           "compat": {"json_mode": "auto"}}],
            "retry": {"max": 1, "backoff_sec": 0.01}, "cache": {"enabled": False},
        })
        return llm
    cfg = _load_llm_cfg()
    llm = LLMClient.from_config(cfg)
    if not (llm is not None and getattr(llm, "enabled", False)):
        raise SystemExit("真实端点不可用：请在 config.yaml 的 llm 段配置 base_url / model / api_key（或环境变量 LLM_API_KEY）。")
    return llm


def _meta_extra(route, files, pmap):
    labels = "、".join(str((pmap.get(f) or {}).get("label") or f) for f in files)
    vers = "、".join(str((pmap.get(f) or {}).get("version") or "") for f in files)
    stem_label = {os.path.splitext(p["file"])[0]: p.get("label") or p["file"] for p in pmap.values()}
    biz = [stem_label.get(pid, pid) for pid in (route.business_packs or []) if pid]
    if biz:
        ct = " + ".join(biz)
    elif route.domain in ("保险", "银行"):
        ct = f"{route.domain}合同（仅通用包）"
    else:
        ct = "未识别/混合类型"
    return {"packs": labels, "version": vers, "contract_type": ct,
            "confidence": route.confidence, "route_source": _SRC_LABEL.get(route.source, route.source)}


def _problems(findings):
    return {f.cid: f for f in findings if f.is_problem}


def _anchorable(findings, statuses=(ST_FAIL, ST_MISSING, ST_REVIEW)):
    return sum(1 for f in findings if f.status in statuses
               and any(e.get("para_idx") is not None for e in (f.evidence or [])))


def run_sample(sid, mode, llm, flags, out_dir, regs, pmap, manifest):
    item = manifest[sid]
    path = os.path.join(S4_DIR, item["file"])
    doc = load_document(path)
    use_llm = mode != "offline"
    t0 = time.time()
    route = classify_loaded(doc, llm=llm, ai_select=bool(use_llm and flags["select"] and mode == "real"))
    files = list(route.packs)
    if not files:
        print(f"  [FAIL] {sid} 自动选包为空（gate={route.gate} domain={route.domain}）；请检查样例或配置")
        return None, False
    cps = load_checkpoints([pmap[f]["path"] for f in files], regs)
    meta_extra = _meta_extra(route, files, pmap)
    skip_map = {x["id"]: x.get("reason", "") for x in (route.skip_checkpoints or [])}

    # 规则基线（纯离线判定，用于 manifest 真值门禁；保证 AI 参与后仍可对照）
    base = run_audit_file(path, cps, name=os.path.basename(path), use_llm=False,
                          meta_extra=meta_extra, doc=doc)
    # 全链路（按模式）
    if not use_llm:
        full = base
    else:
        full = run_audit_file(path, cps, name=os.path.basename(path), llm=llm, use_llm=True,
                              ai_review=flags["review"], ai_recheck_pass=flags["recheck"],
                              ai_advice=flags["advice"], skip_checkpoints=skip_map,
                              meta_extra=meta_extra, doc=doc, content_filter=(route.source != "llm"))

    # ---- manifest 真值门禁（规则基线）
    exp = list((item.get("expected") or {}).get("rule") or [])
    must = list(item.get("must_not_hit") or [])
    base_prob = _problems(base["findings"])
    exp_hit = [c for c in exp if c in base_prob]
    must_hit = [c for c in must if c in base_prob]
    high_red = [f.cid for f in base["findings"] if f.is_problem and f.level in ("红线", "高")]
    exp_ok = len(exp_hit) == len(exp)
    must_ok = not must_hit
    # 修复版（S4-03）：高/红线问题必须为 0；其余版按 manifest expected.rule 门禁
    hr_rule = (sid != "S4-03") or not high_red
    ok = exp_ok and must_ok and hr_rule

    # ---- 批注版 + 四导出落盘（用全链路结果；默认与界面一致：不合规 + 疑似缺失 + 需人工确认）
    an = annotate_docx_file(path, full, statuses=(ST_FAIL, ST_MISSING, ST_REVIEW))
    stat = an.get("stat") or {}
    cmts = read_comments(an["data"]) if an.get("data") else []
    need_anchor = _anchorable(full["findings"])
    annot_ok = bool(an.get("data")) and len(cmts) == stat.get("n_comment") == need_anchor
    os.makedirs(out_dir, exist_ok=True)
    names = full["names"]
    with open(os.path.join(out_dir, names["opinion_docx"]), "wb") as f:
        f.write(full["docx"])
    with open(os.path.join(out_dir, names["opinion_md"]), "w", encoding="utf-8") as f:
        f.write(full["md"])
    with open(os.path.join(out_dir, names["ledger_csv"]), "wb") as f:
        f.write(full["csv"])
    if an.get("data"):
        with open(os.path.join(out_dir, names["annotated_docx"]), "wb") as f:
            f.write(an["data"])

    # ---- 全链路结果 vs 基线变化（AI 参与时）
    full_prob = _problems(full["findings"])
    s_base = summarize(base["findings"])
    s_full = full["summary"]
    ai_st = full.get("ai_stats") or {}
    info = {
        "sid": sid, "name": os.path.basename(path), "mode": mode, "use_llm": use_llm,
        "packs": files, "packs_filtered": [d["file"] for d in (full.get("packs_filtered") or [])],
        "contract_type": meta_extra["contract_type"], "confidence": route.confidence,
        "route_source": _SRC_LABEL.get(route.source, route.source),
        "base": s_base, "full": s_full,
        "exp": exp, "exp_hit": exp_hit, "must_hit": must_hit, "high_red": high_red,
        "exp_ok": exp_ok, "must_ok": must_ok, "hr_rule": hr_rule,
        "ai_stats": ai_st,
        "annot_ok": annot_ok, "comments": len(cmts), "need_anchor": need_anchor,
        "unresolved": stat.get("n_unresolved", 0),
        "elapsed": round(time.time() - t0, 2),
        "out_dir": out_dir,
    }
    prob_ids = sorted(f"{c}({f.status})" for c, f in full_prob.items())
    changed = sorted(cid for cid in set(base_prob) | set(full_prob)
                     if (cid in base_prob) != (cid in full_prob)
                     or (cid in base_prob and base_prob[cid].status != full_prob[cid].status))
    print(f"  [{sid}] {info['contract_type']}｜{route.confidence}｜{info['route_source']}｜包 {len(files)}"
          + (f"（内容筛选剔除 {len(info['packs_filtered'])}）" if info["packs_filtered"] else "")
          + f"｜要点 {s_full['总要点数']}｜红线不合规 {s_full['红线不合规']}｜不合规 {s_full['不合规']}"
          f"｜疑似缺失 {s_full['疑似缺失']}｜需人工确认 {s_full['需人工确认']}｜通过 {s_full['通过']}｜不适用 {s_full.get('不适用', 0)}"
          f"｜{info['elapsed']}s")
    print(f"        基线门禁：expected.rule {len(exp_hit)}/{len(exp)} {exp or '（空）'}"
          f"；must_not_hit 命中 {len(must_hit)}/{len(must)} {must_hit or ''}"
          + (f"；高/红线问题 {high_red}" if sid == "S4-03" else "")
          + f" → {'PASS' if ok else 'FAIL'}")
    if use_llm:
        print(f"        AI 参与：复核 {ai_st.get('reviewed', 0)}（改判 {ai_st.get('overturned', 0)}）"
              f"｜反查 {ai_st.get('upgraded', 0)}｜预审建议 {ai_st.get('advised', 0)}（已采纳 {ai_st.get('advice_adopted', 0)}）"
              f"｜AI 不适用 {ai_st.get('skipped', 0)}"
              + (f"｜问题项 {prob_ids}（与基线变化：{changed or '无'}）" if changed or prob_ids else ""))
    print(f"        批注版：{len(cmts)} 条批注（可锚定 {need_anchor}，未锚定 {info['unresolved']}）→ {out_dir}")
    ok = ok and annot_ok
    info["ok"] = ok
    return info, ok


def run_cross_channel(out_dir, regs, pmap):
    """S4-01 DOCX 与同内容公开 PDF 底本：同包规则审查状态一致（无真值观察轨）。"""
    docx_p = os.path.join(S4_DIR, "docx", "S4-01_一手住房贷款合同_公开底本转制.docx")
    pdf_p = os.path.join(PUB_DIR, "BOC_个人一手住房贷款合同_2024年修订版.pdf")
    if not (os.path.exists(docx_p) and os.path.exists(pdf_p)):
        print("  [S4-01 差分] 跳过：样例或 PDF 底本缺失")
        return True, {}
    t0 = time.time()
    out = {}
    for kind, path in (("docx", docx_p), ("pdf", pdf_p)):
        doc = load_document(path)
        route = classify_loaded(doc)
        files = list(route.packs)
        cps = load_checkpoints([pmap[f]["path"] for f in files], regs)
        r = run_audit_file(path, cps, name=os.path.basename(path), use_llm=False,
                           meta_extra=_meta_extra(route, files, pmap), doc=doc)
        out[kind] = {"path": path, "doc": doc, "route": route, "r": r,
                     "clauses": [c.label for c in r["clauses"]],
                     "statuses": {f.cid: f.status for f in r["findings"]}}
    same_clauses = out["docx"]["clauses"] == out["pdf"]["clauses"]
    same_status = out["docx"]["statuses"] == out["pdf"]["statuses"]
    n = len(out["docx"]["statuses"])
    same_n = sum(1 for cid in out["docx"]["statuses"]
                 if out["pdf"]["statuses"].get(cid) == out["docx"]["statuses"][cid])
    s = summarize(out["docx"]["r"]["findings"])
    ok = same_clauses and same_status
    print(f"  [S4-01 双通道差分] 条款 {len(out['docx']['clauses'])}/{len(out['pdf']['clauses'])}"
          f"（编号一致：{same_clauses}）；要点状态一致 {same_n}/{n}（{same_status}）；"
          f"DOCX 统计：问题 {s['不合规'] + s['疑似缺失']}｜需人工确认 {s['需人工确认']}｜通过 {s['通过']}"
          f"｜不适用 {s.get('不适用', 0)}｜{round(time.time() - t0, 2)}s → {'PASS' if ok else 'FAIL'}")
    return ok, {"same_clauses": same_clauses, "same_status": same_status, "n": n, "same_n": same_n,
                "clauses": len(out["docx"]["clauses"]), "summary": s}


def main():
    ap = argparse.ArgumentParser(description="第四步 DOCX 全链路联调（T6）")
    ap.add_argument("--mode", choices=["offline", "mock", "real"], default="mock")
    ap.add_argument("--out", default="")
    ap.add_argument("--only", default="", help="只跑指定样例，逗号分隔：S4-02,S4-03,S4-01")
    ap.add_argument("--no-ai", action="store_true", help="关闭 AI 选包/复核/反查/预审（仅保留 llm 语义判定）")
    args = ap.parse_args()

    out_dir = args.out or os.path.join(ROOT, "out", f"step4_e2e_{args.mode}")
    flags = {"select": not args.no_ai, "review": not args.no_ai,
             "recheck": not args.no_ai, "advice": not args.no_ai}
    only = [x.strip() for x in args.only.split(",") if x.strip()]
    regs = load_regulations()
    plist = list_packs()
    pmap = {p["file"]: p for p in plist}
    manifest = _load_manifest()
    handle = None
    llm = None
    try:
        if args.mode == "mock":
            from tools.mock_openai_server import start_mock_server
            handle = start_mock_server(0)
        try:
            llm = _build_llm(args.mode, handle)
        except SystemExit as e:
            print(str(e))
            return 2
        print(f"[step4_e2e] mode={args.mode} ｜ 输出目录：{out_dir}")
        if args.mode == "real" and llm is not None:
            print(f"  端点：{llm.identity()}（API Key 不显示、不落盘）")
        if args.mode == "mock":
            print("  端点：本机 mock（127.0.0.1，确定性 JSON；不复现真实模型语义质量）")
        results = []
        all_ok = True
        for sid in ("S4-02", "S4-03"):
            if only and sid not in only:
                continue
            info, ok = run_sample(sid, args.mode, llm, flags, out_dir, regs, pmap, manifest)
            results.append(info)
            all_ok = all_ok and bool(ok)
        if not only or "S4-01" in only:
            ok01, _ = run_cross_channel(out_dir, regs, pmap)
            all_ok = all_ok and ok01
        if handle is not None:
            st = handle.stats()
            print(f"  [mock 统计] 请求 {st.get('requests', 0)} 次；按任务 {st.get('by_task') or st.get('prompt_chars_by_task')}；"
                  f"最大 prompt {st.get('max_prompt_chars', 0)} 字符（{st.get('max_prompt_chars_task')}）")
        if llm is not None and getattr(llm, "last_error", None):
            print(f"  [模型告警] {llm.last_error}")
        print(f"[step4_e2e] 结果：{'E2E PASS' if all_ok else 'E2E FAIL'}（{len(results)} 份样例出四导出；产物见 {out_dir}）")
        return 0 if all_ok else 1
    finally:
        if handle is not None:
            handle.stop()
        for k in ("LLM_MOCK", "LLM_MOCK_URL"):
            os.environ.pop(k, None)


if __name__ == "__main__":
    raise SystemExit(main())
