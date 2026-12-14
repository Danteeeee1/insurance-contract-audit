"""审查引擎：规则优先 + 模型兜底，逐要点产出可锚定、可回溯的意见。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .clause import Clause
from .llm import LLMClient
from .loader import Document

LEVEL_ORDER = {"红线": 0, "高": 1, "中": 2, "提示": 3}
STATUS_ORDER = {"不合规": 0, "疑似缺失": 1, "需人工确认": 2, "通过": 3, "不适用": 4}

ST_FAIL = "不合规"
ST_MISSING = "疑似缺失"
ST_REVIEW = "需人工确认"
ST_PASS = "通过"
ST_NA = "不适用"

NEG_PREFIX = ("不", "无", "非", "未", "免")


def norm(s: str) -> str:
    """去空白 + 全角转半角，用于可靠匹配（OCR 常插入空格）。"""
    if not s:
        return ""
    s = s.replace("\u3000", "").replace(" ", "").replace("\t", "")
    out = []
    for ch in s:
        code = ord(ch)
        if code == 0x3000:
            continue
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class Finding:
    cid: str
    title: str
    level: str
    category: str
    status: str
    method: str
    pack: str
    requirement: str = ""
    suggestion: str = ""
    detail: str = ""
    confidence: float = 0.0
    evidence: List[dict] = field(default_factory=list)
    basis: List[dict] = field(default_factory=list)

    @property
    def is_problem(self) -> bool:
        return self.status in (ST_FAIL, ST_MISSING)

    def sort_key(self):
        return (LEVEL_ORDER.get(self.level, 9), STATUS_ORDER.get(self.status, 9), self.cid)

    def to_dict(self) -> dict:
        return {
            "要点编号": self.cid,
            "审查要点": self.title,
            "风险等级": self.level,
            "结论": self.status,
            "类别": self.category,
            "要点包": self.pack,
            "标准要求": self.requirement,
            "问题说明": self.detail,
            "修改建议": self.suggestion,
            "置信度": round(self.confidence, 2),
            "命中依据": "；".join(b["citation"] for b in self.basis),
            "依据明细": self.basis,
            "原文锚点": self.evidence,
        }


class Context:
    def __init__(self, doc: Document, clauses: List[Clause], llm: Optional[LLMClient], use_llm: bool):
        self.doc = doc
        self.clauses = clauses
        self.llm = llm
        self.use_llm = use_llm
        self.full = norm(doc.text)
        self.full_raw = doc.text

    def locate(self, fragment: str) -> Tuple[Optional[int], Optional[Clause]]:
        f = norm(fragment)
        if not f:
            return None, None
        for c in self.clauses:
            if f in norm(c.text):
                return c.page, c
        for ln in self.doc.lines:
            if f in norm(ln.text):
                page, clause = ln.page, None
                for c in self.clauses:
                    if c.page == ln.page:
                        clause = c
                        break
                return page, clause
        return None, None

    def hits(self, phrase: str, limit: int = 3) -> List[dict]:
        """返回包含该词的行级锚点。"""
        f = norm(phrase)
        if not f:
            return []
        out = []
        for ln in self.doc.lines:
            if f in norm(ln.text):
                page, clause = self.locate(ln.text)
                out.append(
                    {
                        "page": ln.page,
                        "clause": clause.label if clause else "",
                        "text": ln.text,
                        "bbox": [round(float(v), 1) for v in ln.bbox],
                    }
                )
                if len(out) >= limit:
                    break
        return out

    def positive(self, phrase: str) -> bool:
        """否定感知的命中判断："不保证续保"不应判为出现"保证续保"。"""
        p = norm(phrase)
        if not p:
            return False
        start = 0
        while True:
            i = self.full.find(p, start)
            if i < 0:
                return False
            prev = self.full[max(0, i - 1): i]
            if prev not in NEG_PREFIX:
                return True
            start = i + 1

    def find_positive_lines(self, phrase: str, limit: int = 3) -> List[dict]:
        out = []
        for ln in self.doc.lines:
            t = norm(ln.text)
            if norm(phrase) not in t:
                continue
            i = t.find(norm(phrase))
            if t[max(0, i - 1): i] in NEG_PREFIX:
                continue
            page, clause = self.locate(ln.text)
            out.append(
                {
                    "page": ln.page,
                    "clause": clause.label if clause else "",
                    "text": ln.text,
                    "bbox": [round(float(v), 1) for v in ln.bbox],
                }
            )
            if len(out) >= limit:
                break
        return out


def _retrieve_clauses(ctx: Context, keywords: List[str], max_clauses: int = 25) -> Tuple[str, List[Clause]]:
    scored = []
    for c in ctx.clauses:
        t = norm(c.text) + norm(c.title)
        score = sum(2 if norm(k) in norm(c.title) else (1 if norm(k) in t else 0) for k in keywords)
        if score:
            scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    picked = [c for _, c in scored[:max_clauses]]
    if not picked:
        picked = ctx.clauses[:max_clauses]
    buf, used = [], 0
    for c in picked:
        block = f"〔{c.label}｜第{c.page}页〕\n{c.text.strip()}"
        if used + len(block) > 12000:
            break
        buf.append(block)
        used += len(block)
    return "\n\n".join(buf), picked


def _evidence_from_quotes(ctx: Context, quotes: List[str]) -> List[dict]:
    ev = []
    for q in quotes or []:
        q = (q or "").strip()
        if len(q) < 4:
            continue
        page, clause = ctx.locate(q)
        ev.append(
            {
                "page": page or 0,
                "clause": clause.label if clause else "",
                "text": q if q else "",
                "bbox": [],
            }
        )
    return ev


def evaluate(cp: dict, ctx: Context) -> Finding:
    f = Finding(
        cid=cp.get("id", ""),
        title=cp.get("title", ""),
        level=cp.get("level", "提示"),
        category=cp.get("category", ""),
        status=ST_REVIEW,
        method=cp.get("method", ""),
        pack=cp.get("_pack", ""),
        requirement=(cp.get("requirement") or "").strip(),
        suggestion=(cp.get("suggestion") or "").strip(),
        basis=cp.get("_basis", []),
    )
    params = cp.get("params") or {}
    method = f.method

    skip_if = cp.get("skip_if") or []
    for s in skip_if:
        if norm(s) and norm(s) in ctx.full:
            f.status = ST_NA
            f.detail = f"本文件出现“{s}”，该要点在本产品形态下不适用。"
            f.confidence = 1.0
            return f

    try:
        if method == "numeric":
            _eval_numeric(cp, params, ctx, f)
        elif method == "keyword_absent":
            _eval_keyword_absent(cp, params, ctx, f)
        elif method == "keyword_present":
            _eval_keyword_present(cp, params, ctx, f)
        elif method == "highlight":
            _eval_highlight(cp, params, ctx, f)
        elif method == "pair_conflict":
            _eval_pair_conflict(cp, params, ctx, f)
        elif method == "llm":
            _eval_llm(cp, params, ctx, f)
        else:
            f.status = ST_REVIEW
            f.detail = f"未实现的审查方法：{method}"
            f.confidence = 0.0
    except Exception as exc:  # 单条要点异常不影响整体
        f.status = ST_REVIEW
        f.detail = f"审查执行异常：{type(exc).__name__}: {exc}"
        f.confidence = 0.0
    return f


# --------------------------------------------------------------------- 各方法
def _eval_numeric(cp, params, ctx: Context, f: Finding):
    pats = [params.get("pattern", "")]
    if params.get("pattern_alt"):
        pats.append(params["pattern_alt"])
    op = params.get("op", "le")
    limit = float(params.get("limit", 0))
    unit = params.get("unit", "")
    found = []
    for pat_src in pats:
        if not pat_src:
            continue
        pat = re.compile(pat_src, re.IGNORECASE)
        for ln in ctx.doc.lines:
            t = norm(ln.text)
            for m in pat.finditer(t):
                val = None
                for g in m.groups():
                    if g and str(g).strip().replace(".", "", 1).isdigit():
                        val = float(g)
                        break
                if val is None:
                    continue
                found.append((ln, val, m.group(0)))
        if found:
            break
    if not found:
        f.status = ST_MISSING
        f.detail = "全文未检出该要点所需的数值约定，请人工确认是否以其他表述方式约定（如按年、按月折算计）。"
        f.confidence = 0.65
        return

    def ok(v: float) -> bool:
        return {
            "le": v <= limit,
            "lt": v < limit,
            "ge": v >= limit,
            "gt": v > limit,
            "eq": v == limit,
        }.get(op, True)

    bad = [(ln, v, s) for ln, v, s in found if not ok(v)]
    for ln, v, s in (bad or found)[:3]:
        page, clause = ctx.locate(ln.text)
        f.evidence.append(
            {
                "page": page or ln.page,
                "clause": clause.label if clause else "",
                "text": ln.text,
                "bbox": [round(float(x), 1) for x in ln.bbox],
            }
        )
    if bad:
        ln, v, s = bad[0]
        f.status = ST_FAIL
        f.detail = (
            f"条款约定为 {v:g}{unit}（原文：{s}），"
            f"不满足『{'≤' if op == 'le' else '≥'}{limit:g}{unit}』的监管要求。"
        )
        f.confidence = 1.0
    else:
        ln, v, s = found[0]
        f.status = ST_PASS
        f.detail = f"条款约定为 {v:g}{unit}（原文：{s}），符合要求。"
        f.confidence = 1.0


def _eval_keyword_absent(cp, params, ctx: Context, f: Finding):
    phrases = params.get("phrases") or []
    hit_phrases, ev = [], []
    for p in phrases:
        if ctx.positive(p):
            hit_phrases.append(p)
            ev.extend(ctx.find_positive_lines(p, limit=1))
    if hit_phrases:
        f.status = ST_FAIL
        f.detail = "条款中出现违规表述：" + "、".join(f"“{p}”" for p in hit_phrases)
        f.evidence = ev[:3]
        f.confidence = 0.95
    else:
        f.status = ST_PASS
        f.detail = "未检出该类违规表述（已检索：" + "、".join(phrases[:4]) + ("等" if len(phrases) > 4 else "") + "）。"
        f.confidence = 0.9


def _keyword_found(ctx: Context, keyword: str) -> bool:
    """支持用 | 表示同义写法，如「赔付比例|给付比例」。"""
    for variant in str(keyword).split("|"):
        if ctx.positive(variant.strip()):
            return True
    return False


def _eval_keyword_present(cp, params, ctx: Context, f: Finding):
    keywords = params.get("keywords") or []
    mode = params.get("mode", "any")
    present = [k for k in keywords if _keyword_found(ctx, k)]
    missing = [k for k in keywords if k not in present]
    satisfied = (len(present) == len(keywords)) if mode == "all" else bool(present)
    if satisfied:
        f.status = ST_PASS
        f.detail = "已覆盖：" + "、".join(present) + "。"
        for k in present[:2]:
            for variant in str(k).split("|"):
                hits = ctx.find_positive_lines(variant.strip(), limit=1)
                if hits:
                    f.evidence.extend(hits)
                    break
        f.confidence = 0.9
    else:
        f.status = ST_MISSING
        f.detail = "未检出必要内容：" + "、".join(missing) + "。"
        f.confidence = 0.7


def _eval_highlight(cp, params, ctx: Context, f: Finding):
    from .clause import RE_ARTICLE, RE_CHAPTER

    keywords = params.get("keywords") or []
    window = int(params.get("window", 60))
    min_ratio = float(params.get("min_bold_ratio", 0.5))
    strict = bool(params.get("strict", False))

    idx = None
    for i, ln in enumerate(ctx.doc.lines):
        t = norm(ln.text)
        if len(t) <= 30 and any(norm(k) in t for k in keywords):
            idx = i
            break
    if idx is None:
        f.status = ST_MISSING
        f.detail = "未找到“责任免除/除外责任”章节标题，条款结构可能不完整，请人工确认。"
        f.confidence = 0.6
        return

    head_txt = norm(ctx.doc.lines[idx].text)
    is_chapter = bool(RE_CHAPTER.match(head_txt))
    end = min(len(ctx.doc.lines), idx + window)
    for j in range(idx + 1, end):
        t = norm(ctx.doc.lines[j].text)
        if is_chapter and RE_CHAPTER.match(t) and len(t) <= 30:
            end = j
            break
        if RE_ARTICLE.match(t) and len(t) <= 40:
            end = j
            break
        if not is_chapter and RE_CHAPTER.match(t) and len(t) <= 30:
            end = j
            break

    region = ctx.doc.lines[idx:end]
    bolds_all = [l for l in region if l.bold is not None]
    if not bolds_all:
        f.status = ST_REVIEW
        f.detail = (
            "本文件为扫描件（OCR 结果不含字体格式信息），无法自动判断免责条款是否加粗提示，已转为人工确认项。"
            "建议人工核对原件中“责任免除”章节是否加粗、加框或变色。"
        )
        f.confidence = 0.0
        page, clause = ctx.locate(region[0].text)
        f.evidence = [
            {
                "page": page or region[0].page,
                "clause": clause.label if clause else "",
                "text": region[0].text,
                "bbox": [round(float(x), 1) for x in region[0].bbox],
            }
        ]
        return

    title_line = region[0]
    title_bold = bool(title_line.bold)
    body = [
        l for l in region[1:]
        if l.bold is not None and len(norm(l.text)) > 8
        and not RE_ARTICLE.match(norm(l.text)) and not RE_CHAPTER.match(norm(l.text))
    ]
    ratio = (sum(1 for l in body if l.bold) / len(body)) if body else 0.0
    highlighted = (title_bold and ratio >= min_ratio) if strict else (title_bold or ratio >= min_ratio)

    page, clause = ctx.locate(title_line.text)
    f.evidence = [
        {
            "page": page or title_line.page,
            "clause": clause.label if clause else "",
            "text": title_line.text,
            "bbox": [round(float(x), 1) for x in title_line.bbox],
        }
    ]
    for l in [x for x in body if not x.bold][:3]:
        f.evidence.append(
            {
                "page": l.page,
                "clause": clause.label if clause else "",
                "text": l.text,
                "bbox": [round(float(x), 1) for x in l.bbox],
            }
        )

    if highlighted:
        f.status = ST_PASS
        f.detail = (
            f"免责章节标题{'已' if title_bold else '未'}加粗，正文加粗比例 {ratio:.0%}，"
            f"形式上已具备“足以引起注意”的标识（实质明确说明义务仍须人工确认并留存证据）。"
        )
        f.confidence = 0.85
    else:
        f.status = ST_FAIL
        f.detail = (
            f"免责章节标题未加粗，正文加粗比例仅 {ratio:.0%}（阈值 {min_ratio:.0%}）。"
            "提示义务在形式上未达标，该免责条款存在被认定“不产生效力”的风险（保险法第十七条、司法解释二第十一条）。"
        )
        f.confidence = 0.9


def _eval_pair_conflict(cp, params, ctx: Context, f: Finding):
    a = [p for p in (params.get("a") or []) if ctx.positive(p)]
    b = [p for p in (params.get("b") or []) if ctx.positive(p)]
    if a and b:
        f.status = ST_FAIL
        f.detail = params.get("conflict_message") or f"同时出现互斥表述：{a[0]} / {b[0]}"
        for p in (a[:1] + b[:1]):
            f.evidence.extend(ctx.find_positive_lines(p, limit=1))
        f.confidence = 0.9
    elif a:
        f.status = ST_REVIEW
        f.detail = f"出现“{a[0]}”表述，但未检出保险期间，无法判定是否属短期产品，请人工确认。"
        f.evidence = ctx.find_positive_lines(a[0], limit=1)
        f.confidence = 0.5
    else:
        f.status = ST_PASS
        f.detail = "未检出该互斥表述组合。"
        f.confidence = 0.85


def _eval_llm(cp, params, ctx: Context, f: Finding):
    if not (ctx.use_llm and ctx.llm and ctx.llm.enabled):
        f.status = ST_REVIEW
        f.detail = "该要点需语义判定，当前未启用大模型，已转为人工确认项。"
        f.confidence = 0.0
        return
    context, picked = _retrieve_clauses(ctx, params.get("retrieve") or [], int(params.get("max_clauses", 25)))
    if not context:
        f.status = ST_REVIEW
        f.detail = "未检索到相关条款，请人工确认。"
        return
    result = ctx.llm.judge(cp, context, ctx.doc.filename)
    if not isinstance(result, dict):
        f.status = ST_REVIEW
        f.detail = f"大模型调用失败或返回格式异常（{ctx.llm.last_error or '未知错误'}），已转为人工确认。"
        f.confidence = 0.0
        return
    verdict = str(result.get("verdict", "")).strip()
    f.detail = str(result.get("reason", "")).strip()
    f.evidence = _evidence_from_quotes(ctx, result.get("evidence") or [])
    ai_sug = str(result.get("suggestion", "")).strip()
    if ai_sug:
        f.suggestion = (f.suggestion + " ｜ 模型补充：" + ai_sug).strip(" ｜")
    if verdict.startswith("不合规"):
        f.status = ST_FAIL
        f.confidence = 0.75
    elif verdict.startswith("合规"):
        f.status = ST_PASS
        f.confidence = 0.7
    else:
        f.status = ST_REVIEW
        f.confidence = 0.4
    if not f.evidence and f.status == ST_FAIL:
        # 无原文锚点的结论不可直接作为不合规意见输出
        f.status = ST_REVIEW
        f.detail += "（模型未能给出原文锚点，已降级为人工确认）"


def run_audit(doc: Document, clauses: List[Clause], checkpoints: List[dict],
              llm: Optional[LLMClient], use_llm: bool) -> List[Finding]:
    ctx = Context(doc, clauses, llm, use_llm)
    findings = [evaluate(cp, ctx) for cp in checkpoints]
    findings.sort(key=lambda f: f.sort_key())
    return findings


def summarize(findings: List[Finding]) -> Dict[str, int]:
    s = {"总要点数": len(findings), "不合规": 0, "疑似缺失": 0, "需人工确认": 0, "通过": 0, "红线不合规": 0}
    for f in findings:
        s[f.status] = s.get(f.status, 0) + 1
        if f.status == ST_FAIL and f.level == "红线":
            s["红线不合规"] += 1
    return s
