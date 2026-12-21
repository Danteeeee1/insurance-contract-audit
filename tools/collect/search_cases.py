# -*- coding: utf-8 -*-
"""批量网页搜索并落盘 JSON（精简打印）。用法: python search_cases.py <out.json> "q1" "q2" ..."""
import sys, json, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from baidu import baidu

out_path = sys.argv[1]
qs = sys.argv[2:]
data = json.load(open(out_path, encoding="utf-8")) if os.path.exists(out_path) else {}
for q in qs:
    res = baidu(q, n=10)
    data.setdefault(q, [])
    old = {r["url"] for r in data[q]}
    for it in res:
        if it["url"] not in old:
            data[q].append(it)
    print(f"\n## {q} ({len(res)})")
    for it in res[:10]:
        from urllib.parse import urlparse
        dom = urlparse(it["url"]).netloc.replace("www.", "")
        print(f"  - {it['title'][:46]} | {dom} | {it['url'][:95]}")
json.dump(data, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
