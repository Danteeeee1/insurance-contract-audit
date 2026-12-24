# -*- coding: utf-8 -*-
"""命令行批量审查（供集成调用 / 批处理 / 业务员自助预审入口）。

用法（PDF / 图片 与 DOCX 两条通道共用；--auto 自动识别类型选包）：
  python tools/run_cli.py 合同.pdf --packs common,critical_illness --no-llm
  python tools/run_cli.py 合同.pdf --packs common,medical --out out/
  python tools/run_cli.py 合同.pdf --force-ocr --dpi 300
  python tools/run_cli.py 合同.pdf --annotate          # 额外输出批注版 PDF 副本（原件不改）
  python tools/run_cli.py 合同.pdf --annotate-dir out/批注 --no-annot-summary
  python tools/run_cli.py 合同.docx --auto --no-llm --annotate   # Word 合同：自动选包 + 批注版 DOCX（意见书 MD + 台账 CSV + 批注 DOCX）
  python tools/run_cli.py 合同.pdf --auto --ai-review   # 大模型通读合同内容选包 + AI 复核规则结论（需 API Key 或 LLM_MOCK=1）
  python tools/run_cli.py 合同.pdf --auto-offline --no-llm   # 原版离线规则自动选包（不调用模型，可完全离线）
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import annotate as annotate_mod
from core import report as report_mod
from core.classify import content_pack_filter
from core.clause import parse_clauses
from core.engine import run_audit, summarize
from core.llm import LLMClient
from core.loader import load_document
from core.pipeline import classify_loaded
from core.registry import list_packs, load_checkpoints, load_regulations


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--packs", default="common,critical_illness",
                    help="逗号分隔的要点包名（不含 .yaml），如 common,medical / bank_general,bank_loan")
    ap.add_argument("--auto", action="store_true",
                    help="由大模型通读合同内容选择要点包（需启用模型；忽略 --packs；模型失败/无结果时报错退出）")
    ap.add_argument("--auto-offline", "--auto-rule", dest="auto_offline", action="store_true",
                    help="原版离线规则自动选包（门控 + 名称区命中 + 正文词频 + 内容过滤；不调用大模型，可配合 --no-llm）")
    ap.add_argument("--dpi", type=int, default=220)
    ocr_g = ap.add_mutually_exclusive_group()
    ocr_g.add_argument("--force-ocr", dest="force_ocr", action="store_true", default=None,
                       help="强制逐页 OCR（含文本层 PDF）；不指定时按 config.yaml 的 ocr.force（默认开启）")
    ocr_g.add_argument("--no-force-ocr", dest="force_ocr", action="store_false",
                       help="关闭强制 OCR：仅扫描件走 OCR，电子文本 PDF 直接读文本层")
    cl_g = ap.add_mutually_exclusive_group()
    cl_g.add_argument("--clause-llm", dest="clause_llm", action="store_true", default=None,
                      help="条款识别逐行由 LLM 参与（需启用模型；不指定时按 config.yaml 的 clause.llm_every_line，默认开启）")
    cl_g.add_argument("--no-clause-llm", dest="clause_llm", action="store_false",
                      help="关闭条款识别逐行 LLM 参与（仅规则切分）")
    ap.add_argument("--no-llm", action="store_true", help="纯离线规则模式")
    ap.add_argument("--no-batch", action="store_true",
                    help="关闭长文档上下文预算（T3；默认按 config.yaml 的 batch 段，≥25,000 字才启用）")
    ap.add_argument("--ai-select", action="store_true",
                    help="兼容旧参数：--auto 现在始终由大模型读取合同内容选包，无需额外指定")
    ap.add_argument("--ai-review", action="store_true",
                    help="AI 复核规则结论（降低误报；需启用模型；仅采信可回验原文/数值）")
    ap.add_argument("--ai-recheck-pass", action="store_true",
                    help="AI 反查规则判“通过”的红线/高等级可机检要点（降低漏报；需启用模型）")
    ap.add_argument("--ai-advice", action="store_true",
                    help="AI 预审“需人工确认”项（生成建议+置信度+引文，供人工采纳/驳回；需启用模型）")
    ap.add_argument("--confirm-ai-skips", action="store_true",
                    help="确认 AI 跳过红线/高等级要点（默认仅跳过中/提示级；红线/高由规则重新判定）")
    ap.add_argument("--out", default="out")
    ap.add_argument("--annotate", action="store_true",
                    help="额外输出批注版副本（PDF→批注版 PDF；DOCX→批注版 DOCX；原件不改）")
    ap.add_argument("--annotate-dir", default="",
                    help="批注版输出目录，默认与 --out 相同")
    ap.add_argument("--no-annot-summary", action="store_true",
                    help="不在批注版开头插入置顶摘要页")
    ap.add_argument("--annotate-review", action="store_true",
                    help="批注时同时框出/批注“需人工确认”项（默认已开启，与界面默认勾选一致；保留此参数兼容旧命令）")
    ap.add_argument("--no-annotate-review", action="store_true",
                    help="关闭“需人工确认”项批注（仅批注不合规+疑似缺失；需人工确认仍在摘要清单/意见书列出）")
    ap.add_argument("--annotate-all", action="store_true",
                    help="连“通过”项也批注")
    ap.add_argument("--no-content-filter", action="store_true",
                    help="关闭按文件内容筛选要点包（默认开启：剔除与文件内容明显不符的要点包，如银行合同带保险通用包）")
    args = ap.parse_args()

    regs = load_regulations()
    packs = list_packs()

    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml")
    all_cfg = {}
    if os.path.exists(cfg_path):
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as f:
                all_cfg = yaml.safe_load(f) or {}
        except Exception:
            all_cfg = {}
    batch_cfg = all_cfg.get("batch")
    if args.no_batch:
        batch_cfg = {"enabled": False}
    llm = None
    if not args.no_llm:
        llm_cfg = all_cfg.get("llm") or {}
        # 支持多 provider / env 优先（LLM_API_KEY 等）/ LLM_MOCK=1 / 旧单段 llm 配置
        llm = LLMClient.from_config(llm_cfg)
        if not llm.enabled:
            from core.llm import provider_problems as _provider_problems
            _probs = _provider_problems(llm)
            if _probs:
                print("[模型] 未启用：config.yaml 的 llm.providers 无可用端点（" + "；".join(_probs) + "）；"
                      "本次仅运行规则引擎。请检查 providers 的 api_key / api_key_env / base_url / model。")
            llm = None

    _ocr_cfg = all_cfg.get("ocr") or {}
    force_ocr = args.force_ocr if args.force_ocr is not None else bool(_ocr_cfg.get("force", True))
    if args.force_ocr is None:
        print(f"[解析] 强制 OCR：{'开' if force_ocr else '关'}（config.yaml ocr.force 默认开）")
    _cl_cfg = all_cfg.get("clause") or {}
    _cl_default = bool(_cl_cfg.get("llm_every_line", True))
    clause_llm_eff = bool((args.clause_llm if args.clause_llm is not None else _cl_default)
                          and llm is not None and getattr(llm, "enabled", False))
    doc = load_document(args.file, dpi=args.dpi, force_ocr=force_ocr)
    skip_map = {}
    res = None
    if args.auto and args.auto_offline:
        print("[错误] --auto（大模型选包）与 --auto-offline（原版离线规则选包）只能二选一。")
        return 2
    if args.auto or args.auto_offline:
        if args.auto_offline:
            # 原版离线规则自动选包：不调用模型；模型若启用也不参与选包
            res = classify_loaded(doc, llm=None, ai_select=False)
            print(f"[离线自动选包] 规则匹配（原版）：门控={res.gate} 领域={res.domain} 置信度={res.confidence} 业务包={res.business_packs}")
        else:
            if llm is None or not getattr(llm, "enabled", False):
                print("[错误] --auto 由大模型通读合同内容选包：请启用模型（去掉 --no-llm，并配置 config.yaml 或环境变量 API Key/端点），"
                      "或改用 --auto-offline 使用原版离线规则选包，或 --packs 手动指定要点包。")
                return 2
            res = classify_loaded(doc, llm=llm, ai_select=True)
            ai_info = (res.evidence or {}).get("ai") or {}
            if ai_info.get("ok"):
                _mode = (f"分段通读全文 {ai_info.get('chunks')} 段"
                         if ai_info.get("mode") == "chunked" else "通读合同全文")
                print(f"[大模型选包] {_mode}：packs={ai_info.get('packs')} ｜ {ai_info.get('reason')}")
                if ai_info.get("evidence"):
                    print(f"[大模型选包] 依据原文：{str(ai_info.get('evidence'))[:100]}")
                if ai_info.get("skip_checkpoints"):
                    print("[不适用要点] " + "、".join(
                        f"{x['id']}({x['reason']})" for x in ai_info["skip_checkpoints"]))
            else:
                print(f"[大模型选包] 失败：{ai_info.get('error') or '模型未返回有效结果'}"
                      "（未回退离线规则；可重试、改用 --auto-offline 或 --packs 手动指定）")
        names = list(res.packs)
        if not names:
            print(f"自动选包未命中（gate={res.gate} domain={res.domain} primary={res.primary}）；请改用 --auto-offline 或 --packs 手动指定。")
            return 2
        print(f"[识别] {res.domain} / {res.primary or '—'} / 置信度 {res.confidence} / 来源 {res.source} → {names}")
        skip_map = {x["id"]: x.get("reason", "") for x in (res.skip_checkpoints or [])}
    else:
        names = [f"{p.strip()}.yaml" for p in args.packs.split(",") if p.strip()]
        missing = [n for n in names if n not in {p["file"] for p in packs}]
        if missing:
            print("未知要点包：", missing, "可选：", [p["file"] for p in packs])
            return 2
        if args.ai_select:
            print("[AI选包] 仅在 --auto 自动识别模式下生效，本次已忽略。")

    # 按文件内容筛选要点包（仅手动选包路径的提示性过滤；大模型选包路径不再用离线匹配筛选）
    if res is not None and getattr(res, "source", "") == "llm":
        kept_names, dropped, cinfo = list(names), [], {"applied": False, "note": "LLM 选包路径不启用离线内容筛选"}
    elif args.no_content_filter:
        kept_names, dropped, cinfo = list(names), [], {"applied": False}
        print("[内容筛选] 已按 --no-content-filter 关闭")
    else:
        kept_names, dropped, cinfo = content_pack_filter(doc, names)
    if dropped:
        print("[内容筛选] 已剔除与文件内容不符的要点包：")
        for d in dropped:
            print(f"  - {d['label']}（{d['file']}）——{d['reason']}")
    if not kept_names:
        print("[错误] 所选要点包均与文件内容不符，无法开始审查；请改用 --auto 自动识别或按提示改选要点包。")
        return 2
    names = kept_names

    cps = load_checkpoints([p["path"] for p in packs if p["file"] in names], regs)
    if skip_map:
        levels = {c["id"]: c.get("level") for c in cps}
        kept = {}
        for cid, why in skip_map.items():
            if levels.get(cid) in ("红线", "高") and not args.confirm_ai_skips:
                print(f"[AI不适用] {cid}（{levels.get(cid)}）未经确认，未跳过，将由规则判定"
                      f"（如确认跳过请加 --confirm-ai-skips）")
            else:
                kept[cid] = why
        skip_map = kept
    if clause_llm_eff and hasattr(llm, "begin_run"):
        try:
            llm.begin_run()
        except Exception:
            pass
    clauses = parse_clauses(doc, llm=llm, llm_every_line=clause_llm_eff)
    _ci = getattr(doc, "clause_info", {}) or {}
    if clause_llm_eff:
        print(f"[条款识别] LLM 逐行判定 {_ci.get('lines', 0)} 行（模型标注 {_ci.get('llm_labeled', 0)}，"
              f"规则兜底 {_ci.get('fallback_lines', 0)}，{_ci.get('calls', 0)} 次调用）→ 条款 {len(clauses)} 条"
              + (f"；回退规则：{_ci.get('fallback_reason')}" if _ci.get("fallback_to_rules") else ""))
    if doc.kind == "docx":
        print(f"[解析] {doc.filename} 类型=docx 段落={doc.para_count}（表格内 {doc.table_cells}） 条款={len(clauses)}")
    else:
        print(f"[解析] {doc.filename} 类型={doc.kind} 页数={doc.page_count} 条款={len(clauses)}")

    findings = run_audit(doc, clauses, cps, llm, use_llm=bool(llm and llm.enabled),
                         ai_review=bool(args.ai_review and llm and llm.enabled),
                         ai_recheck_pass=bool(args.ai_recheck_pass and llm and llm.enabled),
                         ai_advice=bool(args.ai_advice and llm and llm.enabled),
                         skip_map=skip_map, batch=batch_cfg)
    n_rev = sum(1 for f in findings if getattr(f, "ai_reviewed", False))
    n_ovt = sum(1 for f in findings if getattr(f, "ai_overturned", False))
    n_up = sum(1 for f in findings if getattr(f, "ai_upgraded", False))
    n_adv = sum(1 for f in findings if getattr(f, "ai_advised", False))
    n_skip = sum(1 for f in findings if f.cid in skip_map and f.status == "不适用")
    if n_rev:
        print(f"[AI复核] 复核 {n_rev} 条规则结论，改判 {n_ovt} 条（误报降级）")
    if n_up:
        print(f"[AI反查] 通过项反查升级 {n_up} 条（高等级改判不合规，红线项转需人工确认）")
    if n_adv:
        print(f"[AI预审] 需人工确认项建议 {n_adv} 条（见意见书“需人工确认项”列的 AI 预审建议）")
    s = summarize(findings)
    print(f"[结果] 总要点 {s['总要点数']}｜红线不合规 {s['红线不合规']}｜不合规 {s['不合规']}｜"
          f"疑似缺失 {s['疑似缺失']}｜需人工确认 {s['需人工确认']}｜通过 {s['通过']}｜不适用 {s.get('不适用', 0)}")
    for f in findings:
        if f.is_problem:
            ev = f.evidence[0]["text"][:40] if f.evidence else ""
            print(f"  [{f.level}][{f.status}] {f.cid} {f.title}｜{ev}")

    os.makedirs(args.out, exist_ok=True)
    export = report_mod.export_names(doc.filename)
    ver = "、".join(next(p["version"] for p in packs if p["file"] == n) for n in names)
    _labels = {p["file"]: p.get("label") or p["file"] for p in packs}
    meta = {"packs": "、".join(_labels.get(n, n) for n in names), "version": ver,
            "use_llm": "是" if (llm and llm.enabled) else "否"}
    if clause_llm_eff:
        meta["clause_llm"] = (f"LLM 逐行判定 {_ci.get('lines', 0)} 行（模型标注 {_ci.get('llm_labeled', 0)} 行"
                              + (f"、规则兜底 {_ci.get('fallback_lines', 0)} 行" if _ci.get("fallback_lines") else "")
                              + f"，{_ci.get('calls', 0)} 次调用）→ 切分 {len(clauses)} 条"
                              + (f"；{_ci.get('fallback_reason')}" if _ci.get("fallback_to_rules") else ""))
    if getattr(doc, "forced_ocr", False):
        _sty = f"，原文本层样式回填 {doc.ocr_style_pages} 页" if getattr(doc, "ocr_style_pages", 0) else ""
        meta["ocr_mode"] = f"强制 OCR 逐页扫描（{doc.ocr_pages} 页{_sty}）"
    if dropped:
        meta["packs_dropped"] = "；".join(f"{d['label']}（{d['file']}）——{d['reason']}" for d in dropped)
    if res is not None:
        meta["contract_type"] = " + ".join(res.business_packs or []) or res.primary or res.domain
        meta["confidence"] = res.confidence
        meta["route_source"] = {"llm": "大模型选包（通读合同全文）", "rule": "离线规则自动选包（原版）",
                                "rule+llm": "自动识别（规则+模型复核）",
                                "rule+ai": "自动识别（规则+AI）"}.get(res.source, res.source)
    if n_rev:
        meta["ai_review"] = f"复核 {n_rev} 条，改判 {n_ovt} 条（误报降级）"
    if n_up:
        meta["ai_recheck_pass"] = f"AI 反查通过项：升级 {n_up} 条（高等级改判不合规，红线项转需人工确认）"
    if n_adv:
        meta["ai_advice"] = f"AI 预审需人工确认项：建议 {n_adv} 条（待人工采纳/驳回）"
    if n_skip:
        meta["ai_skipped"] = f"{n_skip} 条（AI 判定产品形态/险种不适用，已计入“不适用”）"

    annot_path = ""
    review_on = bool(args.annotate_review or not args.no_annotate_review)
    if (args.annotate or args.annotate_dir) and doc.kind == "docx":
        from core.annotate_docx import annotate_docx
        from core.engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW
        if args.annotate_all:
            sts = (ST_FAIL, ST_MISSING, ST_REVIEW, ST_PASS)
        elif review_on:
            sts = (ST_FAIL, ST_MISSING, ST_REVIEW)
        else:
            sts = (ST_FAIL, ST_MISSING)
        adir = args.annotate_dir or args.out
        os.makedirs(adir, exist_ok=True)
        annot_path = os.path.join(adir, export["annotated_docx"])
        _data, stat = annotate_docx(args.file, findings, out_path=annot_path, statuses=sts)
        meta["annotated"] = "是"
        print(f"[批注] 批注版 DOCX：{stat['n_comment']} 条批注（可锚定命中 "
              f"{stat['n_anchored']}/{stat['n_finding']} 项，未锚定 {stat['n_unresolved']} 项）→ {annot_path}")
    elif args.annotate or args.annotate_dir:
        from core.engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW
        if args.annotate_all:
            sts = (ST_FAIL, ST_MISSING, ST_REVIEW, ST_PASS)
        elif review_on:
            sts = (ST_FAIL, ST_MISSING, ST_REVIEW)
        else:
            sts = (ST_FAIL, ST_MISSING)
        adir = args.annotate_dir or args.out
        os.makedirs(adir, exist_ok=True)
        stat = annotate_mod.annotate_pdf(
            args.file, findings,
            out_path=os.path.join(adir, export["annotated_pdf"]),
            statuses=sts, summary=s, meta=meta,
            add_summary=not args.no_annot_summary)
        annot_path = str(stat["out_path"])
        meta["annotated"] = "是"
        rev_txt = (f"需人工确认已框选 {stat['anchored_review']}/{stat['total_review']}，"
                   if (review_on or args.annotate_all) else
                   f"需人工确认 {stat['total_review']} 项仅在摘要清单列出，")
        print(f"[批注] {stat['n_box']} 处框选 + {stat['n_note']} 条便签，"
              f"覆盖 {stat['n_finding']} 个要点，文首摘要 {stat['summary_pages']} 页；{rev_txt}"
              f"疑似缺失锚定 {stat['anchored_missing']}/{stat['total_missing']} → {annot_path}")

    md = report_mod.to_markdown(doc, findings, s, meta)
    mp = os.path.join(args.out, export["opinion_md"])
    cp = os.path.join(args.out, export["ledger_csv"])
    dp = os.path.join(args.out, export["opinion_docx"])
    with open(mp, "w", encoding="utf-8") as f:
        f.write(md)
    with open(cp, "wb") as f:
        f.write(report_mod.to_csv_bytes(findings))
    with open(dp, "wb") as f:
        f.write(report_mod.to_docx(doc, findings, s, meta))
    print(f"[输出] {dp}\n[输出] {mp}\n[输出] {cp}")
    if annot_path:
        print(f"[输出] {annot_path}")
    return 0 if s["红线不合规"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
