# -*- coding: utf-8 -*-
"""意见匹配与批注回写命令行：把审查意见文本匹配到合同条款，并可回写为批注版 PDF / DOCX。

用法：
  python tools/match_opinions.py 合同.pdf --opinions-file 意见.txt --out-json out/match.json --annotate --out-dir out/
  python tools/match_opinions.py 合同.docx --opinion "提前还款条件不明确" --opinion "催收条款约定向亲友催收"
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.opinion_match import annotate_matched, match_opinions


def main() -> int:
    ap = argparse.ArgumentParser(description="把外部/历史审查意见匹配到合同条款并回写批注")
    ap.add_argument("file", help="合同原件（PDF/图片/DOCX）")
    ap.add_argument("--opinion", action="append", default=[], help="一条意见（可多次传入）")
    ap.add_argument("--opinions-file", default="", help="意见文本文件（每行一条，UTF-8）")
    ap.add_argument("--out-json", default="", help="匹配结果 JSON 输出路径")
    ap.add_argument("--annotate", action="store_true", help="生成批注版副本（原件不改）")
    ap.add_argument("--out-dir", default="", help="批注版输出目录（默认与原件同目录）")
    args = ap.parse_args()

    ops = list(args.opinion)
    if args.opinions_file:
        with io.open(args.opinions_file, "r", encoding="utf-8") as f:
            ops.extend([x.strip() for x in f.read().splitlines() if x.strip()])
    if not ops:
        print("错误：至少提供 --opinion 或 --opinions-file")
        return 2
    if not os.path.exists(args.file):
        print("错误：文件不存在：", args.file)
        return 2

    matches = match_opinions(ops, path=args.file)
    print(f"共 {len(matches)} 条意见；匹配成功 {sum(1 for m in matches if m['matched'])} 条")
    for m in matches:
        if m["matched"]:
            print(f"  ✔ [{m['score']:.2f}] {m['clause'] or '（未定位条款）'}｜{m['opinion'][:36]} → {m['snippet'][:60]}")
        else:
            print(f"  ✘ {m['opinion'][:44]}（{m['reason']}）")
    if args.out_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(matches, f, ensure_ascii=False, indent=1)
        print("[输出]", args.out_json)
    if args.annotate:
        try:
            res = annotate_matched(args.file, matches)
        except Exception as exc:
            print(f"批注回写失败：{type(exc).__name__}: {exc}")
            return 1
        out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.file))
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, res["name"])
        with open(out_path, "wb") as f:
            f.write(res["data"])
        st = res.get("stat") or {}
        n_key = "n_note" if "n_note" in st else "n_comment"
        print(f"[输出] {out_path}（批注 {res['n']} 条，写入成功 {st.get(n_key, st.get('n_comment', '?'))}，原件未改）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
