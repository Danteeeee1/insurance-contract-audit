# -*- coding: utf-8 -*-
"""网页搜索抓取（360 搜索 so.com，脚本用）：返回 [{title,url,abstract,q}]。
说明：本机 Baidu 触发验证码、Bing 结果异常，360 搜索可用且相关。"""
import re, html, time, random
import requests

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
     "Accept-Language": "zh-CN,zh;q=0.9"}
S = requests.Session(); S.headers.update(H)


def _clean(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return html.unescape(s).replace("\xa0", " ").strip()


def _resolve(url, timeout=10):
    if "so.com/link?" not in url:
        return url
    try:
        r = S.get(url, allow_redirects=True, timeout=timeout)
        if r.url.startswith("http") and "so.com/link" not in r.url:
            return r.url
        m = re.search(r'window\.location\.replace\("([^"]+)"\)', r.text)
        if not m:
            m = re.search(r"""(?:URL=|url=)['"]?([^'"'>\s]+)""", r.text)
        if m:
            return html.unescape(m.group(1))
        return url
    except Exception:
        return url


def baidu(q, n=12, resolve=True, timeout=25):
    out, seen = [], set()
    for pn in (1, 2):
        if len(out) >= n:
            break
        try:
            r = S.get("https://www.so.com/s", params={"q": q, "pn": pn}, timeout=timeout)
        except Exception as exc:
            print("  [search err]", type(exc).__name__, str(exc)[:60]); break
        t = r.text
        items = re.findall(r'<li class="res-list[^"]*"[^>]*>(.*?)</li>', t, flags=re.S)
        for it in items:
            m = re.search(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"', it)
            tt = re.search(r'<h3[^>]*>(.*?)</h3>', it, flags=re.S)
            if not m or not tt:
                continue
            title = _clean(tt.group(1)); url = html.unescape(m.group(1))
            ab = ""
            ma = re.search(r'class="[^"]*(?:res-desc|res-rich|desc|summary)[^"]*"[^>]*>(.*?)</(?:p|div|span)>', it, flags=re.S)
            if ma:
                ab = _clean(ma.group(1))
            key = title[:36]
            if not title or key in seen:
                continue
            seen.add(key)
            if resolve and "so.com/link?" in url:
                url = _resolve(url)
            if url.startswith("https://wenku.so.com") or url.startswith("https://www.so.com/s?"):
                pass
            out.append({"title": title, "url": url, "abstract": ab[:300], "q": q})
            if len(out) >= n:
                break
        time.sleep(0.4 + random.random() * 0.4)
    return out


if __name__ == "__main__":
    import sys
    q = sys.argv[1] if len(sys.argv) > 1 else "重大疾病保险 等待期 条款 无效 判决书"
    for it in baidu(q, n=12):
        print("-", it["title"][:66], "|", it["url"][:120])
        if it["abstract"]:
            print("   ", it["abstract"][:110])
