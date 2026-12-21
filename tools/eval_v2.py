# -*- coding: utf-8 -*-
"""对 violation_cases_v2 样本库做真实 LLM 全功能自测（复用 eval_real_cases.process）。
用法: python tools/eval_v2.py [--out out/eval_v2_2026-12-21] [--only critical_illness] [--no-llm]
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eval_real_cases as erc  # noqa: E402
from core.registry import list_packs, load_regulations  # noqa: E402

V2_DIR = os.path.join(ROOT, "data", "samples", "violation_cases_v2")


def build_targets(types=None):
    m = json.load(open(os.path.join(V2_DIR, "manifest.json"), encoding="utf-8"))
    targets = []
    for i, e in enumerate(m["entries"], 1):
        if types and e["type"] not in types:
            continue
        targets.append({
            "key": f"V2-{e['type'][:6]}-{i:02d}",
            "group": e["type"],
            "path": os.path.join(V2_DIR, e["local_file"]),
            "case_no": e.get("case_no", ""), "court": e.get("court", ""),
            "product": e.get("product", ""), "provider": e.get("provider", ""),
            "type_cn": e.get("type_cn", ""), "packs": list(e.get("packs") or []),
            "version_note": e.get("version_note", ""),
            "judgment_source": e.get("judgment_source", ""),
            "clause_source": e.get("clause_source", ""),
        })
    return targets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "out", "eval_v2_2026-12-21"))
    ap.add_argument("--only", default="")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--force", action="store_true", help="忽略已有记录重跑")
    args = ap.parse_args()
    os.makedirs(os.path.join(args.out, "records"), exist_ok=True)
    cfg = erc._load_cfg()
    batch_cfg = cfg.get("batch") or {"enabled": True, "char_threshold": 25000, "prompt_ratio": 0.8}
    use_llm = not args.no_llm
    llm = erc._build_llm(cfg) if use_llm else None
    if use_llm and (llm is None or not llm.enabled):
        print("LLM 不可用（config.yaml）"); return 2
    regs = load_regulations()
    pmap = {p["file"]: p for p in list_packs()}
    types = [t.strip() for t in args.only.split(",") if t.strip()] if args.only else None
    targets = build_targets(types)
    print(f"[eval_v2] out={args.out} | targets={len(targets)} | use_llm={use_llm} | llm={llm.identity() if llm else 'off'}", flush=True)
    rec_dir = os.path.join(args.out, "records")
    for i, t in enumerate(targets, 1):
        pj = os.path.join(rec_dir, t["key"] + ".json")
        if os.path.exists(pj) and not args.force:
            print(f"[{i}/{len(targets)}] {t['key']} 已有记录，跳过", flush=True)
            continue
        rec = erc.process(t, llm, regs, pmap, batch_cfg, args.out, use_llm=use_llm)
        json.dump(rec, open(pj, "w", encoding="utf-8"), ensure_ascii=False)
        s = rec.get("summary") or {}
        if rec.get("ok"):
            prob = [(f["cid"], f["status"], f["method"]) for f in rec.get("findings") or [] if f["status"] in ("不合规", "疑似缺失")]
            print(f"[{i}/{len(targets)}] {rec['key']} {os.path.basename(rec['path'])[:44]} | {rec['elapsed']}s | "
                  f"{s.get('总要点数')}点 红线{s.get('红线不合规')}/不合规{s.get('不合规')}/缺{s.get('疑似缺失')}/人工{s.get('需人工确认')}/通过{s.get('通过')}/NA{s.get('不适用')} | "
                  f"annot={rec.get('annot', {}).get('n_note', '?')} | route={rec['route']['packs']} | probs={prob[:4]}", flush=True)
        else:
            print(f"[{i}/{len(targets)}] {rec['key']} FAIL: {rec.get('error')}", flush=True)
    # 汇总
    recs = []
    for fn in sorted(os.listdir(rec_dir)):
        if fn.endswith(".json"):
            recs.append(json.load(open(os.path.join(rec_dir, fn), encoding="utf-8")))
    recs.sort(key=lambda r: r["key"])
    json.dump(recs, open(os.path.join(args.out, "all_records.json"), "w", encoding="utf-8"), ensure_ascii=False)
    import collections
    tot = collections.Counter()
    for r in recs:
        if r.get("ok"):
            for k, v in (r.get("summary") or {}).items():
                if isinstance(v, (int, float)):
                    tot[k] += v
    print("\n== 汇总 ==", dict(tot), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
