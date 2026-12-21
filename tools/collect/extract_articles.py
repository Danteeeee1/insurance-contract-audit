# -*- coding: utf-8 -*-
"""抓取文章/判决页正文，调用 DeepSeek 抽取「条款违规判例」元数据。
用法: python extract_articles.py <urls.json> <out.json>
urls.json: [{"url":..., "q":...}] 或 [[url, title], ...]
"""
import sys, os, re, json, html, time, hashlib
from concurrent.futures import ThreadPoolExecutor
import requests, yaml

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
     "Accept-Language": "zh-CN,zh;q=0.9"}
BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BASE, "..", ".."))


def html2text(raw, enc=None):
    s = raw if isinstance(raw, str) else raw.decode(enc or "utf-8", "replace")
    s = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", "\n", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>", "\n", s)
    s = re.sub(r"(?s)<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\u3000\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def fetch(url, title=""):
    for attempt in range(2):
        try:
            r = requests.get(url, headers=H, timeout=25)
            ct = r.headers.get("content-type", "")
            if "pdf" in ct.lower() or r.content[:4] == b"%PDF":
                return {"url": url, "title": title, "text": "", "pdf": True}
            enc = r.apparent_encoding if (r.encoding or "").lower() in ("iso-8859-1", "") else r.encoding
            txt = html2text(r.content, enc)
            ttl = (re.search(r"<title[^>]*>(.*?)</title>", r.text, flags=re.S) or [None, ""])[1]
            return {"url": url, "title": title or html.unescape(ttl).strip()[:100], "text": txt, "pdf": False}
        except Exception as exc:
            if attempt == 1:
                return {"url": url, "title": title, "text": "", "err": f"{type(exc).__name__}: {str(exc)[:80]}"}
            time.sleep(1)


CFG = yaml.safe_load(open(os.path.join(ROOT, "config.yaml"), encoding="utf-8")) or {}
_L = CFG.get("llm") or {}
KEY, BASEURL, MODEL = _L.get("api_key"), (_L.get("base_url") or "https://api.deepseek.com").rstrip("/"), _L.get("model") or "deepseek-chat"

SYS = ("你是法律案例信息抽取助手。阅读网页/判决书文本，判断它是否介绍了一个中国法院审理的、涉及保险或银行合同条款"
       "（被认定无效/不生效/违法/被调减/被否定，或法院对条款作出不利解释）的纠纷案例。"
       "只输出 JSON：{is_case(bool), is_clause_violation(bool，法院是否明确对条款作否定性认定或限缩解释后判赔), "
       "case_no(案号，无则空), court(法院名，无则空), date(YYYY-MM-DD 或空), insurer(保险公司或银行全称，可确认才填), "
       "product(产品名/合同名，如“健康无忧C款重大疾病保险”), clause_issue(60字内：被认定有问题的条款或争点), "
       "holding(120字内：法院认定与结果), consumer_win(bool 消费者是否胜诉)}")


def llm_extract(text, title):
    if len(text) < 200:
        return None
    user = f"标题：{title}\n\n正文：\n{text[:12000]}"
    body = {"model": MODEL, "messages": [{"role": "system", "content": SYS}, {"role": "user", "content": user}],
            "temperature": 0, "max_tokens": 700, "response_format": {"type": "json_object"}}
    for attempt in range(2):
        try:
            r = requests.post(BASEURL + "/chat/completions", headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
                              json=body, timeout=90)
            if r.status_code != 200:
                time.sleep(2); continue
            c = r.json()["choices"][0]["message"]["content"]
            c = re.sub(r"^```(json)?|```$", "", c.strip(), flags=re.M).strip()
            return json.loads(c)
        except Exception:
            time.sleep(1)
    return None


def main():
    urls_path, out_path = sys.argv[1], sys.argv[2]
    raw = json.load(open(urls_path, encoding="utf-8"))
    items = []
    for x in raw:
        if isinstance(x, dict):
            items.append({"url": x["url"], "title": x.get("title", ""), "q": x.get("q", "")})
        elif isinstance(x, list):
            items.append({"url": x[0], "title": x[1] if len(x) > 1 else "", "q": x[2] if len(x) > 2 else ""})
    done = json.load(open(out_path, encoding="utf-8")) if os.path.exists(out_path) else {}
    todo = [it for it in items if it["url"] not in done]
    print("total", len(items), "todo", len(todo), flush=True)

    def one(it):
        p = fetch(it["url"], it["title"])
        p["q"] = it.get("q", "")
        if p.get("text") and len(p["text"]) > 200:
            ex = llm_extract(p["text"], p["title"])
            p["extract"] = ex
        p["text"] = p["text"][:1500]  # 落盘只保留摘要，避免文件过大
        return it["url"], p

    with ThreadPoolExecutor(max_workers=4) as ex:
        for i, (u, p) in enumerate(ex.map(one, todo), 1):
            done[u] = p
            e = p.get("extract") or {}
            flag = "CASE" if e.get("is_case") else ("PDF" if p.get("pdf") else ("ERR " + p.get("err", "")[:30] if p.get("err") else "text"))
            print(f"[{i}/{len(todo)}] {flag} | {e.get('case_no','')} | {e.get('insurer','')[:12]} | {e.get('product','')[:24]} | win={e.get('consumer_win')} | viol={e.get('is_clause_violation')} | {(e.get('clause_issue') or '')[:40]}", flush=True)
            json.dump(done, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", out_path, len(done))


if __name__ == "__main__":
    main()
