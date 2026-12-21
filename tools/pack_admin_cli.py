# -*- coding: utf-8 -*-
"""要点包治理命令行：查看状态/历史、保存草稿、提交审批、审批通过/驳回、放弃草稿、回滚。

用法示例：
  python tools/pack_admin_cli.py list
  python tools/pack_admin_cli.py history medical.yaml
  python tools/pack_admin_cli.py save-draft medical.yaml draft.yaml --actor 张三 --note "新增要点"
  python tools/pack_admin_cli.py submit medical.yaml --actor 张三 --note "请审批"
  python tools/pack_admin_cli.py approve medical.yaml --reviewer 李四 --comment "同意发布"
  python tools/pack_admin_cli.py reject medical.yaml --reviewer 李四 --comment "建议补充判定条件"
  python tools/pack_admin_cli.py rollback medical.yaml 0.4.0 --actor 张三 --note "回退"
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import pack_admin as pa
from core.registry import load_regulations


def _print_status(rows):
    print(f"{'文件':<26}{'版本':<8}{'要点':>4}  {'治理状态':<6}{'草稿版本':<8}{'名称'}")
    for r in rows:
        print(f"{r['file']:<26}{r['published_version']:<8}{r['count']:>4}  {r['status']:<6}"
              f"{r.get('draft_version', ''):<8}{r['label']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="要点包治理（草稿→审批→发布→历史/回滚）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_h = sub.add_parser("history"); p_h.add_argument("pack")
    p_s = sub.add_parser("save-draft"); p_s.add_argument("pack"); p_s.add_argument("file")
    p_s.add_argument("--actor", default="命令行用户"); p_s.add_argument("--note", default="")
    p_u = sub.add_parser("submit"); p_u.add_argument("pack")
    p_u.add_argument("--actor", default="命令行用户"); p_u.add_argument("--note", default="")
    p_a = sub.add_parser("approve"); p_a.add_argument("pack")
    p_a.add_argument("--reviewer", default="合规审批人"); p_a.add_argument("--comment", default="")
    p_r = sub.add_parser("reject"); p_r.add_argument("pack")
    p_r.add_argument("--reviewer", default="合规审批人"); p_r.add_argument("--comment", required=True)
    p_d = sub.add_parser("discard"); p_d.add_argument("pack")
    p_b = sub.add_parser("rollback"); p_b.add_argument("pack"); p_b.add_argument("version")
    p_b.add_argument("--actor", default="命令行用户"); p_b.add_argument("--note", default="")
    args = ap.parse_args()
    regs = load_regulations()

    try:
        if args.cmd == "list":
            _print_status(pa.overview())
        elif args.cmd == "history":
            st = pa.pack_state(args.pack)
            print(f"{args.pack} 当前生效 v{st.get('published_version')}（{st.get('status')}）")
            for h in pa.history(args.pack):
                print(f"  - v{h.get('version')} | {h.get('date')} | {h.get('actor')} | {h.get('action')} | {h.get('count')} 条 | {h.get('note','')}")
            print("审批记录：")
            for a in pa.approvals(args.pack):
                print(f"  - v{a.get('version')} | {a.get('status')} | 提交 {a.get('submitted_by')} {a.get('submitted_at')} | "
                      f"审批 {a.get('reviewer','')} {a.get('reviewed_at','')} | {a.get('comment','')}")
        elif args.cmd == "save-draft":
            with open(args.file, "r", encoding="utf-8") as f:
                text = f.read()
            d = pa.save_draft(args.pack, text, actor=args.actor, note=args.note, regs=regs)
            print(f"草稿已保存：{args.pack} v{d['version']}（{d['status']}）")
        elif args.cmd == "submit":
            d = pa.submit_draft(args.pack, actor=args.actor, note=args.note, regs=regs)
            print(f"已提交审批：{args.pack} v{d['version']}（待审批）")
        elif args.cmd == "approve":
            r = pa.approve_draft(args.pack, reviewer=args.reviewer, comment=args.comment, regs=regs)
            print(f"审批通过并发布：{args.pack} v{r['version']}（{r['count']} 条）")
        elif args.cmd == "reject":
            pa.reject_draft(args.pack, reviewer=args.reviewer, comment=args.comment)
            print(f"已驳回：{args.pack}（草稿保留，生效版本不变）")
        elif args.cmd == "discard":
            pa.discard_draft(args.pack, actor="命令行用户")
            print(f"已放弃草稿：{args.pack}")
        elif args.cmd == "rollback":
            d = pa.rollback_to(args.pack, args.version, actor=args.actor, note=args.note, regs=regs)
            print(f"已从 v{args.version} 生成回滚草稿：v{d['version']}（需提交审批后生效）")
    except pa.PackValidationError as exc:
        print("校验失败：")
        for x in exc.problems:
            print("  -", x)
        return 1
    except Exception as exc:
        print(f"错误：{type(exc).__name__}: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
