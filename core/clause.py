"""条款切分：把逐行文本组装成"章—条"结构，并保留页码/坐标/加粗比例。

锚定（引用回原文）依赖这里的 Clause.lines[].bbox，所以不做纯文本拼接，
始终保留行级定位信息。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .loader import Document, Line

CN_NUM = "一二三四五六七八九十百零〇两"
RE_CHAPTER = re.compile(rf"^第\s*([{CN_NUM}\d]{{1,4}})\s*[章篇]")
RE_SECTION = re.compile(rf"^第\s*([{CN_NUM}\d]{{1,4}})\s*[节]")
RE_ARTICLE = re.compile(rf"^第\s*([{CN_NUM}\d]{{1,4}})\s*条")
RE_NUM_ARTICLE = re.compile(r"^(\d{1,3})\s*[.、．]\s*(\S.{1,30})$")

_CN_MAP = {c: i for i, c in enumerate("零一二三四五六七八九", start=0)}


def cn2int(s: str) -> Optional[int]:
    """中文数字转阿拉伯数字，支持到 999。"""
    s = s.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    s = s.replace("两", "二").replace("〇", "零")
    total, section, num = 0, 0, 0
    for ch in s:
        if ch == "百":
            section += (num or 1) * 100
            num = 0
        elif ch == "十":
            section += (num or 1) * 10
            num = 0
        elif ch in _CN_MAP:
            num = _CN_MAP[ch]
        elif ch == "零":
            continue
        else:
            return None
    return total + section + num


@dataclass
class Clause:
    no: str                       # "第三条"
    no_int: int = 0
    chapter: str = ""
    title: str = ""
    page: int = 1
    text: str = ""
    lines: List[Line] = field(default_factory=list)
    bold_ratio: float = 0.0

    @property
    def label(self) -> str:
        chap = (self.chapter or "").replace("\xa0", " ").strip()
        head = f"{chap} " if chap else ""
        return f"{head}{self.no}" + (f" {self.title}" if self.title else "")

    def snippet(self, limit: int = 160) -> str:
        t = re.sub(r"\s+", " ", self.text).strip()
        return t if len(t) <= limit else t[:limit] + "…"

    def to_dict(self) -> dict:
        return {
            "no": self.no,
            "title": self.title,
            "chapter": self.chapter,
            "page": self.page,
            "text": self.text,
            "bold_ratio": round(self.bold_ratio, 2),
        }


def _line_bold(line: Line) -> Optional[bool]:
    return line.bold


def parse_clauses(doc: Document) -> List[Clause]:
    clauses: List[Clause] = []
    chapter = ""
    cur: Optional[Clause] = None
    preamble: List[Line] = []

    for line in doc.lines:
        text = line.text.strip()
        if not text:
            continue
        m_ch = RE_CHAPTER.match(text)
        if m_ch and len(text) <= 40:
            chapter = text
            if cur is not None:
                clauses.append(cur)
                cur = None
            continue
        if RE_SECTION.match(text) and len(text) <= 40:
            continue

        m_art = RE_ARTICLE.match(text)
        if m_art:
            if cur is not None:
                clauses.append(cur)
            no_int = cn2int(m_art.group(1)) or 0
            rest = text[m_art.end():].strip(" 　、.．:：")
            title = ""
            body = rest
            if rest:
                mt = re.match(r"^([^\s，。；：]{2,20})\s*[　 ]\s*(.*)$", rest)
                if mt and len(mt.group(2)) > 0:
                    title, body = mt.group(1), mt.group(2)
            cur = Clause(
                no=m_art.group(0).replace(" ", ""),
                no_int=no_int,
                chapter=chapter,
                title=title,
                page=line.page,
                text=body,
                lines=[line],
            )
            continue

        # 兜底：数字编号条款（1. 2. 3. 体例）
        m_num = RE_NUM_ARTICLE.match(text)
        if m_num and not clauses and cur is None:
            pass

        if cur is None:
            preamble.append(line)
        else:
            cur.lines.append(line)
            cur.text += ("\n" if cur.text else "") + text

    if cur is not None:
        clauses.append(cur)

    for c in clauses:
        bolds = [l.bold for l in c.lines if l.bold is not None]
        if bolds:
            c.bold_ratio = sum(1 for b in bolds if b) / len(bolds)
        c.text = c.text.strip()

    # 完全没有"第X条"体例时，退化为按页切块，保证仍可审查
    if not clauses:
        for pno in range(1, doc.page_count + 1):
            plines = doc.lines_of_page(pno)
            if not plines:
                continue
            clauses.append(
                Clause(
                    no=f"第{pno}页",
                    no_int=pno,
                    chapter="",
                    title="",
                    page=pno,
                    text="\n".join(l.text for l in plines),
                    lines=plines,
                )
            )
    return clauses


def clause_index(clauses: List[Clause]) -> Dict[int, Clause]:
    return {c.no_int: c for c in clauses if c.no_int}


def find_clause_by_keyword(clauses: List[Clause], keywords: List[str]) -> Optional[Clause]:
    for kw in keywords:
        for c in clauses:
            if kw in (c.title or "") or kw in c.text[:120]:
                return c
    return None
