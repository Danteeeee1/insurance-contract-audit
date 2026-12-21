# -*- coding: utf-8 -*-
"""审查要点提炼（模型能力）命令行：从法规条文/监管要求提炼要点草案，可人工审阅后写入草稿。

用法：
  python tools/extract_checkpoints.py --pack common --reg LAW-INS-17 --max 2 --out-yaml out/draft.yaml
  python tools/extract_checkpoints.py --pack bank_loan --basis CIVIL-677,CONS-28 --text-file 条文.txt
  python tools/extract_checkpoints.py --pack common --reg LAW-INS-17 --append-draft --actor 张三 --note "AI提炼"
说明：--append-draft 只写入“草稿”，不会直接生效；仍需在界面或 pack_admin_cli.py 提交审批并审批通过。
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import checkpoint_ai, pack_admin
from core.llm import LLMClient
from core.registry import load_regulations


def _build_llm():
    cfg_path = os.path.join(ROOT, "config.yaml")
    cfg = {}
    if os.path.exists(cfg_path):
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    llm_cfg = cfg.get("llm") or {}
    return LLMClient.from_config(llm_cfg)


def main() -> int:
    ap = argparse.ArgumentParser(description="从法规原文提炼审查要点草案（需配置大模型）")
    ap.add_argument("--pack", default="common.yaml", help="目标要点包文件名，如 common.yaml / bank_loan.yaml")
    ap.add_argument("--reg", default="", help="法规 id（原文取自 regulations.yaml）")
    ap.add_argument("--basis", default="", help="逗号分隔的法规 id（缺省取 --reg）")
    ap.add_argument("--text", default="", help="待提炼原文（与 --text-file 二选一）")
    ap.add_argument("--text-file", default="", help="待提炼原文文件（UTF-8）")
    ap.add_argument("--max", type=int, default=2, help="最多提炼条数（1-3）")
    ap.add_argument("--out-yaml", default="", help="把草案 YAML 写入文件")
    ap.add_argument("--append-draft", action="store_true", help="追加到目标要点包草稿（不直接生效）")
    ap.add_argument("--actor", default="命令行用户")
    ap.add_argument("--note", default="AI 提炼要点草案")
    args = ap.parse_args()

    regs = load_regulations()
    pack = args.pack if args.pack.endswith(".yaml") else args.pack + ".yaml"
    basis = [x.strip() for x in (args.basis.split(",") if args.basis else [args.reg]) if x.strip()]
    source = args.text
    if args.text_file:
        with open(args.text_file, "r", encoding="utf-8") as f:
            source = f.read()
    if args.reg and args.reg in regs and not source.strip():
        r = regs[args.reg]
        source = f"{r.citation}\n{r.text}"
    if not basis and args.reg:
        basis = [args.reg]
    if not source.strip():
        print("错误：需要 --reg 或 --text/--text-file 提供待提炼原文")
        return 2

    # 草稿追加时确保目标包已建立治理基线
    pack_admin.ensure_gov()
    llm = _build_llm()
    if not getattr(llm, "enabled", False):
        print("错误：未启用大模型（请检查 config.yaml 的 llm 配置或环境变量；LLM_MOCK=1 可走本地 mock）")
        return 2
    try:
        res = checkpoint_ai.extract_checkpoints(llm, source, basis, pack, regs, max_items=args.max)
    except Exception as exc:
        print(f"提炼失败：{type(exc).__name__}: {exc}")
        return 1
    yml = checkpoint_ai.render_draft_yaml(res["drafts"])
    print(f"[模型] {res['model']}")
    print(f"[草案] {len(res['drafts'])} 条：")
    for d in res["drafts"]:
        print(f"  - {d['id']} {d['level']}/{d['method']} {d['title']} | 依据 {','.join(d['basis'])}")
    for r in res.get("rejected") or []:
        print(f"[已拒绝] {r.get('title')}：{r.get('reason')}")
    print("\n--- YAML 草案 ---\n" + yml)
    if args.out_yaml:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_yaml)), exist_ok=True)
        with open(args.out_yaml, "w", encoding="utf-8") as f:
            f.write(yml)
        print(f"[输出] {args.out_yaml}")
    if args.append_draft:
        try:
            d = pack_admin.append_to_draft(pack, yml, actor=args.actor, note=args.note, regs=regs)
            print(f"[草稿] 已追加到 {pack} 草稿 v{d['version']}（状态：{d['status']}）；需提交审批并审批通过后生效")
        except pack_admin.PackValidationError as exc:
            print("追加草稿失败（校验不通过）：")
            for p in exc.problems:
                print("  -", p)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
