# -*- coding: utf-8 -*-
"""合同类型识别 · 生产分类器回归/预演（对齐 core/classify.py）。

用途：在仓库现有公开素材上跑**正式分类器**（data/contract_types.yaml + core/classify.py），
输出逐份明细与分组汇总。素材共 36 份：
  - 保险条款 13（真实条款 10 + 处罚案涉 3）
  - 信用卡公示文本 4（主合约 3 + 自动分期细则 1）
  - 公开借款/担保合同 7（中国银行官网公示，2024–2025 版）
  - 非合同 12（案例文书 10 + 信用卡费率公告 1 + 涉案条款摘录 1）

运行：python tools/type_signal_probe.py

注意：非盲测——词表与样本均在项目内可见，结果偏乐观；银行借款/担保仅 7 份公开合同校准，
      行内合同到位后应重跑并出盲测报告。本脚本是方案附件，分类逻辑以 core/classify.py 为准。
"""
from __future__ import annotations

import collections
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.classify import classify_document  # noqa: E402
from core.loader import load_document  # noqa: E402


def group_of(rel: str):
    rel = rel.replace("\\", "/")
    base = os.path.basename(rel)
    if "/real_cases/" in rel or "/penalized_cases/" in rel:
        return "保险条款"
    if "/public_contracts/" in rel:
        return "公开借款担保合同"
    if "/bank_cases/contracts/" in rel:
        if base.startswith("00_"):
            return "涉案条款摘录"
        if base.startswith("02c_"):
            return "信用卡费率公告"
        return "信用卡公示文本"
    if "/bank_cases/" in rel:
        return "案例文书"
    return "其他"


def expect_primary(grp: str, rel: str):
    """返回 (期望主类型, 期望业务包集合)；非合同返回 (None, set())。"""
    base = os.path.basename(rel)
    if grp == "保险条款":
        if "重大疾病" in base or "重疾" in base:
            return "critical_illness", {"critical_illness"}
        if "意外伤害医疗保险" in base or "意外住院津贴" in base:
            return "medical", {"medical", "accident"}
        if "医疗保险" in base or "e生保" in base:
            return "medical", {"medical"}
        if "定期寿险" in base or "寿险" in base:
            return "life", {"life"}
        if "意外伤害保险" in base or "综合意外" in base:
            return "accident", {"accident"}
        return None, set()
    if grp == "信用卡公示文本":
        return "bank_creditcard", {"bank_creditcard"}
    if grp == "公开借款担保合同":
        if any(k in base for k in ("保证合同", "抵押合同", "质押合同")):
            return "bank_guarantee", {"bank_guarantee"}
        if "贷款合同" in base:
            return "bank_loan", {"bank_loan"}
        return None, set()
    return None, set()


GENERAL = {"保险条款": "common.yaml", "信用卡公示文本": "bank_general.yaml", "公开借款担保合同": "bank_general.yaml"}
NON_CONTRACT = {"案例文书", "信用卡费率公告", "涉案条款摘录"}


def main() -> int:
    patterns = [
        "data/samples/real_cases/*.pdf",
        "data/samples/penalized_cases/*.pdf",
        "data/samples/bank_cases/contracts/*.pdf",
        "data/samples/bank_cases/*.pdf",
        "data/samples/public_contracts/loan_guarantee/*.pdf",
    ]
    files = sorted({f for pat in patterns for f in glob.glob(os.path.join(ROOT, pat))})

    rows = []
    stats = collections.defaultdict(lambda: collections.Counter())
    for f in files:
        rel = os.path.relpath(f, ROOT).replace("\\", "/")
        grp = group_of(rel)
        r = classify_document(load_document(f))
        exp_primary, exp_set = expect_primary(grp, rel)
        exp_gate = "非合同" if grp in NON_CONTRACT else "合同"
        ok_gate = (r.gate == "合同") if exp_gate == "合同" else (r.gate != "合同")
        ok_primary = bool(exp_primary) and r.primary == exp_primary
        exp_packs = ([GENERAL[grp]] + sorted(x + ".yaml" for x in exp_set)) if grp in GENERAL else []
        ok_exact = (not exp_packs) or (sorted(r.packs) == sorted(exp_packs))
        rows.append((grp, os.path.basename(f), r, exp_gate, ok_gate, exp_primary, ok_primary, ok_exact))
        s = stats[grp]
        s["n"] += 1
        s["gate_ok"] += int(ok_gate)
        s["primary_ok"] += int(ok_primary)
        s["exact_ok"] += int(ok_exact) if exp_packs else 0
        s["exact_n"] += int(bool(exp_packs))
        s["low"] += int(r.confidence == "低" and r.gate == "合同")

    order = {"保险条款": 0, "信用卡公示文本": 1, "公开借款担保合同": 2,
             "信用卡费率公告": 3, "涉案条款摘录": 4, "案例文书": 5, "其他": 6}
    for grp, name, r, exp_gate, ok_gate, exp_primary, ok_primary, ok_exact in sorted(rows, key=lambda x: (order.get(x[0], 9), x[1])):
        mark = "✔" if (ok_gate and (ok_primary or exp_primary is None)) else "✘"
        alts = ",".join(f"{a['pack']}:{a['score']}" for a in r.alternatives[:2])
        print(f"{mark} [{grp}] {name[:46]:48s} gate={r.gate:4s} 域={r.domain:2s} 置信={r.confidence} "
              f"主={r.primary or '—':16s} 业务包={r.business_packs or '—'} 规则={','.join(r.evidence.get('rules', []))}"
              + (f" 候选={alts}" if alts else ""))

    print("\n===== 汇总 =====")
    tot = collections.Counter()
    for grp in sorted(stats, key=lambda g: order.get(g, 9)):
        s = stats[grp]
        tot.update(s)
        parts = [f"{grp:10s} n={s['n']:2d}", f"门控符合={s['gate_ok']:2d}/{s['n']:2d}"]
        if s["exact_n"]:
            parts.append(f"主类型命中={s['primary_ok']}/{s['exact_n']}")
            parts.append(f"推荐包 Exact={s['exact_ok']}/{s['exact_n']}")
            parts.append(f"低置信/弃权={s['low']}")
        print("  " + "  ".join(parts))
    print(f"\n合同类合计 {tot['exact_n']}：门控符合 {sum(stats[g]['gate_ok'] for g in GENERAL)}/{tot['exact_n']}，"
          f"主类型命中 {tot['primary_ok']}/{tot['exact_n']}，推荐包 Exact {tot['exact_ok']}/{tot['exact_n']}")
    non_n = sum(stats[g]["n"] for g in NON_CONTRACT)
    non_ok = sum(stats[g]["gate_ok"] for g in NON_CONTRACT)
    print(f"非合同类合计 {non_n}：门控拦下 {non_ok}/{non_n}")
    print("注：非盲测；词表为初始值（data/contract_types.yaml v1），行内合同到位后需重跑盲测。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
