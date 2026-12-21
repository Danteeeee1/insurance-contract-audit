# -*- coding: utf-8 -*-
"""下载 PDF 并用 loader 校验：python grab.py <out_dir> <name> <url> [--kw 关键词1,关键词2]"""
import sys, os, re, hashlib
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
import requests

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"}


def grab(url, out_path, timeout=60):
    u = url.strip()
    if " " in u:
        from urllib.parse import quote
        u = quote(u, safe=":/?&=#%")
    r = requests.get(u, headers=H, timeout=timeout)
    if r.status_code != 200 or r.content[:4] != b"%PDF":
        return None, f"HTTP {r.status_code} magic={r.content[:6]!r} len={len(r.content)}"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    open(out_path, "wb").write(r.content)
    return out_path, ""


if __name__ == "__main__":
    out_dir, name, url = sys.argv[1], sys.argv[2], sys.argv[3]
    kws = []
    if "--kw" in sys.argv:
        kws = [k for k in sys.argv[sys.argv.index("--kw") + 1].split(",") if k]
    fn = name if name.lower().endswith(".pdf") else name + ".pdf"
    p = os.path.join(out_dir, fn)
    got, err = grab(url, p)
    if not got:
        print(f"FAIL {name}: {err} | {url[:90]}")
        sys.exit(1)
    from core.loader import load_document
    try:
        doc = load_document(p)
        txt = "\n".join(l.text for l in doc.lines if l.text)
    except Exception as exc:
        print(f"BADPDF {name}: {type(exc).__name__}: {str(exc)[:80]}")
        sys.exit(2)
    b = open(p, "rb").read()
    hits = {k: txt.count(k) for k in kws}
    print(f"OK {name}.pdf | {len(b)} bytes | {doc.page_count}p | {len(txt)} chars | sha {hashlib.sha256(b).hexdigest()[:10]} | kw {hits}")
    print("   head:", re.sub(r"\s+", " ", txt[:90]))
    print("   tail:", re.sub(r"\s+", " ", txt[-80:]))
