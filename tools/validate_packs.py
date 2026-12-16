# -*- coding: utf-8 -*-
"""校验 data/checkpoints/*.yaml：id 唯一、basis 无断链、method/level 合法、v2 字段齐备。

用法：python tools/validate_packs.py
输出校验报告；有问题时退出码为 1，可直接接入 CI 或行内导入流程的“导入前校验”。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.registry import list_packs, load_regulations, validate_packs


def main() -> int:
    regs = load_regulations()
    packs = list_packs()
    print(f"法规依据 {len(regs)} 条 ｜ 要点包 {len(packs)} 个 ｜ 要点 {sum(p['count'] for p in packs)} 条")
    for p in packs:
        print(f"  {p['file']:<24} {p['schema']}  {p['domain']}  {p['pack_type']}  v{p['version']}  {p['status']}  {p['count']:>3} 条  {p['label']}")
    problems = validate_packs(regs)
    if problems:
        print(f"\n发现 {len(problems)} 个问题：")
        for x in problems:
            print("  -", x)
        return 1
    print("\n校验通过：id 全局唯一、basis 全部可解析、method/level 合法、v2 包字段齐备。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
