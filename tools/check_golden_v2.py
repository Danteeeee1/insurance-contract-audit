# -*- coding: utf-8 -*-
"""判例样本库 v2 复核基线校验：python tools/check_golden_v2.py [--golden yaml] [--records json]"""
import argparse
import json
import os
import sys

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
GOLDEN_DEFAULT = os.path.join(ROOT, "data", "golden", "v2_critical_illness_review.yaml")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--golden", default=GOLDEN_DEFAULT)
    ap.add_argument("--records", default="")
    args = ap.parse_args()
    g = yaml.safe_load(open(args.golden, encoding="utf-8"))
    rp = args.records or os.path.join(ROOT, g.get("records") or "")
    if not os.path.exists(rp):
        print("记录文件不存在：", rp)
        return 2
    recs = json.load(open(rp, encoding="utf-8"))
    by_key = {r["key"]: r for r in recs}
    fails, n = [], 0

    def check(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            fails.append(msg)

    # 1) 汇总
    for k, want in (g.get("summary") or {}).items():
        got = sum(int((r.get("summary") or {}).get(k, 0) or 0) for r in recs)
        # 汇总里“需人工确认/通过/不适用”按各记录相加；“总要点数/不合规/疑似缺失/红线不合规”同
        check(got == int(want), f"summary.{k}: 期望 {want} 实际 {got}")

    # 2) 规则
    def statuses(cid, rec=None):
        out = []
        for r in ([rec] if rec else recs):
            for f in r.get("findings") or []:
                if f.get("cid") == cid:
                    out.append((r["key"], f.get("status"), f))
        return out

    for rule in g.get("rules") or []:
        rid = rule.get("id", "?")
        if "check_status_counts" in rule:
            for cid, want in rule["check_status_counts"].items():
                got = {}
                for _, st, _ in statuses(cid):
                    got[st] = got.get(st, 0) + 1
                check(got == want, f"{rid}: {cid} 状态分布 期望 {want} 实际 {got}")
        if "check_detail_contains" in rule:
            for cid, sub in rule["check_detail_contains"].items():
                ok_all = all(sub in (f.get("detail") or "") for _, _, f in statuses(cid))
                check(ok_all, f"{rid}: {cid} detail 未包含 {sub!r}")
        if "check" in rule:
            if rule.get("case"):
                r = by_key.get(rule["case"])
                check(bool(r), f"{rid}: 缺少记录 {rule['case']}")
                if r:
                    st = {f["cid"]: f["status"] for f in r.get("findings") or []}
                    for cid, want in rule["check"].items():
                        check(st.get(cid) == want, f"{rid}: {rule['case']} {cid} 期望 {want} 实际 {st.get(cid)}")
            else:
                for cid, want in rule["check"].items():
                    got = [st for _, st, _ in statuses(cid)]
                    check(bool(got) and all(x == want for x in got), f"{rid}: {cid} 期望全部 {want} 实际 {got}")

    # 3) 逐案
    for c in g.get("cases") or []:
        r = by_key.get(c["key"])
        check(bool(r), f"case {c['key']}: 缺少记录")
        if not r:
            continue
        st = {f["cid"]: f["status"] for f in r.get("findings") or []}
        det = {f["cid"]: (f.get("detail") or "") for f in r.get("findings") or []}
        if c.get("expect_status"):
            for cid, want in c["expect_status"].items():
                check(st.get(cid) == want, f"{c['key']} {cid} 期望 {want} 实际 {st.get(cid)}")
        if c.get("expect_any_related"):
            hit = [cid for cid in c["expect_any_related"] if st.get(cid) in ("需人工确认", "不合规")]
            check(bool(hit), f"{c['key']} 判例争点相关项均未命中：候选 {c['expect_any_related']} 实际 {[st.get(x) for x in c['expect_any_related']]}")

    print(f"golden 校验：{n - len(fails)}/{n} 通过")
    for f in fails:
        print("  ✘", f)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
