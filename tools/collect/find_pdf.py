# -*- coding: utf-8 -*-
"""搜条款 PDF：百度搜 query → 收集结果中的 .pdf 直链及网页内 PDF 链接 → 下载并校验 %PDF。
用法: python find_pdf.py "产品名 条款 pdf" [--save DIR] [--name 文件名] [--max 8]
"""
import os, re, sys, html, time, json
import urllib.parse
import requests
from baidu import baidu, S

PDF_SKIP = ("baidu.com", "bdstatic", "captcha")


def collect_pdf_links(q, max_pages=10, max_pdf=12, attempts=2):
    res = baidu(q, n=12)
    cands = []
    seen = set()
    def add(u, src_title="", src_url=""):
        if not u or any(s in u for s in PDF_SKIP):
            return
        low = urllib.parse.urlparse(u).path.lower()
        if low.endswith(".pdf") or low.endswith(".pd"):
            if u not in seen:
                seen.add(u); cands.append({"pdf": u, "title": src_title, "src": src_url})
    for it in res:
        u = it["url"]
        add(u, it["title"], u)
        if len(cands) >= max_pdf:
            break
    # 抓网页内的 pdf 链接（对条款相关页面）
    n = 0
    # 优先抓：深蓝保 / 官网 / 条款 / 披露 / 问答 页面
    def prio(it):
        u = it["url"]
        for kw in ("shenlanbao", ".com.cn", ".com/", "xinta", "citic", "pingan", "taikang", "chinalife", "newchinalife", "cpic", "picc", "zhongan", "955", "hxlife", "sinatay", "djbx", "条款"):
            if kw in u:
                return 0
        return 1
    res2 = sorted(res, key=prio)
    for it in res2:
        if len(cands) >= max_pdf or n >= max_pages:
            break
        u = it["url"]
        if u.lower().split("?")[0].endswith(".pdf") or any(s in u for s in PDF_SKIP):
            continue
        # 只抓疑似条款/披露/产品页
        n += 1
        try:
            r = S.get(u, timeout=12, headers={"User-Agent": S.headers["User-Agent"]})
            ct = r.headers.get("content-type", "")
            if "pdf" in ct.lower() or r.content[:4] == b"%PDF":
                add(u, it["title"], u); continue
            if "html" not in ct.lower() and r.text is None:
                continue
            txt = r.text if r.encoding else r.content.decode("utf-8", "replace")
            for m in re.finditer(r'''(?:href|src|data-src|file)\s*=\s*["']([^"']+?)["']''', txt, flags=re.I):
                lk = html.unescape(m.group(1))
                if ".pdf" in lk.lower():
                    lk = urllib.parse.urljoin(u, lk)
                    if len(lk) > 400:
                        continue
                    add(lk, it["title"], u)
                    if len(cands) >= max_pdf:
                        break
        except Exception:
            pass
        time.sleep(0.3)
    return cands, res


def dl(url, out_path, timeout=40):
    try:
        r = S.get(url, timeout=timeout, headers={"Referer": urllib.parse.urlparse(url).scheme + "://" + urllib.parse.urlparse(url).netloc + "/"})
        if r.status_code == 200 and r.content[:4] == b"%PDF" and len(r.content) > 3000:
            with open(out_path, "wb") as f:
                f.write(r.content)
            return len(r.content)
        return 0
    except Exception as e:
        return 0


if __name__ == "__main__":
    q = sys.argv[1]
    save = None; name = None; mx = 10
    args = sys.argv[2:]
    for i, a in enumerate(args):
        if a == "--save": save = args[i+1]
        if a == "--name": name = args[i+1]
        if a == "--max": mx = int(args[i+1])
    cands, res = collect_pdf_links(q, max_pdf=mx)
    print(f"Q: {q} | 结果 {len(res)} 条 | pdf 候选 {len(cands)}")
    for i, c in enumerate(cands[:15]):
        print(f"  [{i}] {c['title'][:40]} | {c['pdf'][:150]}")
    if save and cands:
        os.makedirs(save, exist_ok=True)
        for i, c in enumerate(cands[:mx]):
            fn = name + (".pdf" if i == 0 else f"_{i}.pdf")
            p = os.path.join(save, fn)
            n = dl(c["pdf"], p)
            if n:
                print(f"  SAVED {p} ({n} bytes)")
                break
