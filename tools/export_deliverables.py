# -*- coding: utf-8 -*-
"""导出“课题交付物（2）：分业务类型审查要点包”清单 CSV。

输出列包含交付要求逐项：审查要点、标准要求、审查方法、修改建议、依据、风险等级，
并附业务类型/要点包/版本/治理状态/审批状态/适用对象/来源/复核状态。

用法：python tools/export_deliverables.py [--out docs/要点包交付物清单_2026-12-21.csv]
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import pack_admin as pa
from core.registry import list_packs, load_checkpoints, load_regulations


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", f"要点包交付物清单_{date.today().isoformat()}.csv"))
    args = ap.parse_args()
    regs = load_regulations()
    packs = list_packs()
    gov = pa.ensure_gov(regs)
    pack_meta = {p["file"]: p for p in packs}
    rows = []
    seq = 0
    for p in packs:
        cps = load_checkpoints([p["path"]], regs)
        st = gov["packs"].get(p["file"], {})
        appr = st.get("approvals") or []
        latest_appr = next((a for a in reversed(appr) if str(a.get("version")) == str(p["version"])), {})
        for c in cps:
            seq += 1
            rows.append({
                "序号": seq,
                "领域": p["domain"],
                "业务类型": p["label"],
                "要点包文件": p["file"],
                "要点包版本": p["version"],
                "治理状态": st.get("status", "已发布"),
                "审批状态": latest_appr.get("status", "已通过"),
                "审批人": latest_appr.get("reviewer", ""),
                "要点编号": c["id"],
                "审查要点": c.get("title", ""),
                "标准要求": c.get("requirement", ""),
                "审查方法": c.get("method", ""),
                "修改建议": c.get("suggestion", ""),
                "依据ID": "、".join(c.get("basis") or []),
                "依据": "；".join(b.get("citation", "") for b in (c.get("_basis") or [])),
                "风险等级": c.get("level", ""),
                "适用对象": "、".join(c.get("applies_to") or []),
                "审查类别": c.get("category", ""),
                "来源": c.get("source", "人工"),
                "复核状态": c.get("reviewed_by", "要点组初稿，待法务复核"),
            })
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    cols = ["序号", "领域", "业务类型", "要点包文件", "要点包版本", "治理状态", "审批状态", "审批人",
            "要点编号", "审查要点", "标准要求", "审查方法", "修改建议", "依据ID", "依据", "风险等级",
            "适用对象", "审查类别", "来源", "复核状态"]
    with io.open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    empty = {k: sum(1 for r in rows if not str(r[k]).strip()) for k in ("审查要点", "标准要求", "审查方法", "修改建议", "依据", "风险等级")}
    print(f"导出 {len(rows)} 条要点 → {args.out}")
    print("交付字段空缺检查：", empty)
    print("要点包：", ", ".join(f"{p['file']} v{p['version']}({p['count']})" for p in packs))
    return 0 if not any(empty.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
