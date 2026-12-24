"""条款切分：把逐行文本组装成"章—条"结构，并保留页码/坐标/加粗比例。

锚定（引用回原文）依赖这里的 Clause.lines[].bbox，所以不做纯文本拼接，
始终保留行级定位信息。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .anchor import Anchor
from .loader import Document, Line

CN_NUM = "一二三四五六七八九十百零〇两"
RE_CHAPTER = re.compile(rf"^第\s*([{CN_NUM}\d]{{1,4}})\s*[章篇]")
RE_SECTION = re.compile(rf"^第\s*([{CN_NUM}\d]{{1,4}})\s*[节]")
RE_ARTICLE = re.compile(rf"^第\s*([{CN_NUM}\d]{{1,4}})\s*条")
RE_NUM_ARTICLE = re.compile(r"^(\d{1,3})\s*[.、．]\s*(\S.{1,30})$")
# 平安系条款编号体例：`1.1 保险金额`（同一行）或 `1.1` 单独一个文本块、标题在同行右侧
RE_NUM_HEAD = re.compile(r"^(\d{1,2}[.．]\d{1,2})[\s　]+(\S.*)$")
RE_NUM_BARE = re.compile(r"^(\d{1,2}[.．]\d{1,2})$")

_TITLE_BAD = set("。；;，,：:！!？?")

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

    @property
    def loc(self) -> str:
        """定位说明：PDF 为“第N页”，DOCX 为“段落 P”（首行所在段落号，body 顺序）。"""
        if self.page:
            return f"第{self.page}页"
        for l in self.lines:
            pi = getattr(l, "para_idx", None)
            if pi is not None:
                return f"段落 {pi}"
        return ""

    def anchor(self) -> Anchor:
        """首行的统一锚点：PDF = 页码 + 坐标框；DOCX = para_idx + 字符区间（表格内段落带 block）。"""
        for l in self.lines:
            pi = getattr(l, "para_idx", None)
            if pi is not None:
                return Anchor.from_docx(pi, l.char_start, l.char_end,
                                        clause_label=self.label, block=l.block)
        if self.lines:
            l = self.lines[0]
            return Anchor.from_pdf(l.page, l.bbox, clause_label=self.label)
        return Anchor(kind="docx" if not self.page else "pdf", clause_label=self.label)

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


def _as_title(s: str) -> str:
    """把一段短文本认作条标题；不像标题则返回空串（如整句正文、带句读的句子）。"""
    t = (s or "").replace("\xa0", " ").replace("　", " ").strip(" 　、.．:：")
    if not (2 <= len(t) <= 24):
        return ""
    if any(ch in _TITLE_BAD for ch in t):
        return ""
    if t.endswith(("包括", "如下", "下列", "以下", "约定如下")):
        return ""
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", t):
        return ""
    return t


def _num_heading(text: str):
    """编号体例的条标题行：返回 ("merged", 编号, 标题) / ("bare", 编号, "") / None。"""
    t = text.strip()
    m = RE_NUM_HEAD.match(t)
    if m:
        title = _as_title(m.group(2))
        if title:
            return "merged", m.group(1), title
        return None  # 只是以编号开头的正文句子（如 “1.2.3.3 若被保险人……”），不是标题
    m = RE_NUM_BARE.match(t)
    if m:
        return "bare", m.group(1), ""
    return None


def _same_row(a: Line, b: Line) -> bool:
    if a.page != b.page:
        return False
    ha = max(a.bbox[3] - a.bbox[1], 1.0)
    hb = max(b.bbox[3] - b.bbox[1], 1.0)
    ca = (a.bbox[1] + a.bbox[3]) / 2.0
    cb = (b.bbox[1] + b.bbox[3]) / 2.0
    return abs(ca - cb) <= max(4.0, 0.35 * min(ha, hb))


def _append_body(cur: Clause, line: Line, text: str = "") -> None:
    cur.lines.append(line)
    t = (text or line.text).strip()
    cur.text += ("\n" if cur.text else "") + t


def _is_title_cont(cur: Clause, line: Line, lines: List[Line], idx: int,
                   title_x: Optional[float], title_size: Optional[float],
                   blocked: bool = False) -> bool:
    """标题列换行折行：短词、无句读、与标题首块同列同字号（如 “基本保险”/“金额”）。

    三个排除条件，防止把下一级小标题/章标题拼进条标题：
    1. 字号不同（“身故保险金”“我们不保什么”字号更大）；
    2. 同行左侧还有子编号（“1.2.1”“1.2.1.1身”）——那是子标题不是折行；
    3. 本条已进入过子编号小标题（blocked）。
    """
    if blocked or not cur.title or title_x is None or title_size is None or line.size is None:
        return False
    if abs(float(line.size) - float(title_size)) > 0.8:
        return False
    t = line.text.strip()
    if not t or len(t) > 12:
        return False
    if re.match(r"^\d", t) or any(c in _TITLE_BAD for c in t) or "、" in t:
        return False
    if abs(line.bbox[0] - title_x) > 6:
        return False
    if len(cur.title) + len(t) > 24:
        return False
    if idx > 0:
        pv = lines[idx - 1]
        if _same_row(pv, line) and pv.bbox[0] < line.bbox[0] - 2 and re.match(r"^\d", pv.text.strip()):
            return False
    return True


def _parse_by_article(lines: List[Line]) -> List[Clause]:
    """「第X条」体例：支持 '第三条 保险责任'、'第三条\\n保险责任'、标题单独一列块。"""
    clauses: List[Clause] = []
    chapter = ""
    cur: Optional[Clause] = None
    i, n = 0, len(lines)

    while i < n:
        line = lines[i]
        text = line.text.strip()

        m_ch = RE_CHAPTER.match(text)
        if m_ch and len(text) <= 40:
            chapter = text
            if cur is not None:
                clauses.append(cur)
                cur = None
            i += 1
            continue
        if RE_SECTION.match(text) and len(text) <= 40:
            i += 1
            continue

        m_art = RE_ARTICLE.match(text)
        if m_art:
            if cur is not None:
                clauses.append(cur)
            no_int = cn2int(m_art.group(1)) or 0
            rest = text[m_art.end():].replace("\xa0", " ").strip(" 　、.．:：")
            title, body = "", ""
            if rest:
                mt = re.match(r"^([^\s，。；：]{2,20})[ 　]+(.+)$", rest)
                if mt and _as_title(mt.group(1)):
                    title, body = _as_title(mt.group(1)), mt.group(2).strip()
                elif _as_title(rest):
                    title = _as_title(rest)
                else:
                    body = rest
            elif i + 1 < n and lines[i + 1].page == line.page:
                # 条号单独一行、条标题在下一行（众安体例：“第一条” / “合同构成” / 正文）
                cand = _as_title(lines[i + 1].text.strip())
                if cand:
                    title = cand
                    i += 1
            cur = Clause(
                no=m_art.group(0).replace(" ", ""),
                no_int=no_int,
                chapter=chapter,
                title=title,
                page=line.page,
                text=body,
                lines=[line],
            )
            i += 1
            continue

        if cur is not None:
            _append_body(cur, line)
        i += 1

    if cur is not None:
        clauses.append(cur)
    return clauses


def _parse_by_numbering(lines: List[Line]) -> List[Clause]:
    """「1.1 / 2.3」编号体例（平安系常见）：标题与编号可能同行，也可能拆成同排多个文本块。"""
    clauses: List[Clause] = []
    chapter = ""
    cur: Optional[Clause] = None
    title_x: Optional[float] = None
    title_size: Optional[float] = None
    sub_seen = False
    i, n = 0, len(lines)

    while i < n:
        line = lines[i]
        text = line.text.strip()

        m_ch = RE_CHAPTER.match(text)
        if m_ch and len(text) <= 40:
            chapter = text
            if cur is not None:
                clauses.append(cur)
                cur = None
                title_x = None
                title_size = None
                sub_seen = False
            i += 1
            continue
        if RE_SECTION.match(text) and len(text) <= 40:
            i += 1
            continue

        head = _num_heading(text)
        if head is not None:
            if cur is not None:
                clauses.append(cur)
            kind, no, title = head
            row: List[Line] = []
            merged_tail: Optional[Tuple[Line, str]] = None
            j = i + 1
            title_x = None
            title_size = None
            sub_seen = False
            if kind == "bare":
                # 编号单独成块：同一行右侧的文本块依次是标题、正文起始句
                while j < n and _same_row(lines[j], line) and lines[j].bbox[0] >= line.bbox[2] - 2:
                    row.append(lines[j])
                    j += 1
                row.sort(key=lambda l: l.bbox[0])
                if row:
                    raw = row[0].text.strip()
                    parts = re.split(r"[ 　]{2,}", raw, maxsplit=1)
                    if len(parts) == 2 and _as_title(parts[0]) and len(parts[1].strip()) >= 4:
                        # “合同构成　　　本保险条款、……”：标题与正文挤在同一文本块里
                        title = _as_title(parts[0])
                        title_x = float(row[0].bbox[0])
                        title_size = row[0].size
                        merged_tail = (row[0], parts[1].strip())
                        row = row[1:]
                    else:
                        cand = _as_title(raw)
                        if cand:
                            title = cand
                            title_x = float(row[0].bbox[0])
                            title_size = row[0].size
                            row = row[1:]
            cur = Clause(
                no=no,
                no_int=int(no.split(".")[0]),
                chapter=chapter,
                title=title,
                page=line.page,
                text="",
                lines=[line],
            )
            if merged_tail is not None:
                _append_body(cur, merged_tail[0], merged_tail[1])
            for bl in row:
                _append_body(cur, bl)
            i = j
            continue

        if cur is not None:
            if (title_x is not None and abs(line.bbox[0] - title_x) <= 6
                    and re.match(r"^\d{1,2}(?:[.．]\d{1,2}){1,3}", text)):
                sub_seen = True  # 已进入子编号小标题
            if _is_title_cont(cur, line, lines, i, title_x, title_size, sub_seen):
                cur.title += text
                cur.lines.append(line)
            else:
                _append_body(cur, line)
        i += 1

    if cur is not None:
        clauses.append(cur)
    return clauses


def _finalize_clauses(clauses: List[Clause]) -> None:
    for c in clauses:
        bolds = [l.bold for l in c.lines if l.bold is not None]
        if bolds:
            c.bold_ratio = sum(1 for b in bolds if b) / len(bolds)
        c.text = c.text.strip()


def _rule_parse(doc: Document, lines: List[Line]) -> List[Clause]:
    """纯规则切分（与旧版 parse_clauses 完全一致；LLM 路径也用它做兜底/校验基线）。"""
    art_heads = sum(1 for l in lines if RE_ARTICLE.match(l.text.strip()) and len(l.text.strip()) <= 40)
    num_heads = sum(1 for l in lines if _num_heading(l.text.strip()) is not None)

    if art_heads:
        clauses = _parse_by_article(lines)
    elif num_heads >= 2:
        clauses = _parse_by_numbering(lines)
    else:
        clauses = []
    _finalize_clauses(clauses)

    # 既没有"第X条"也没有编号体例时，退化为按页切块（同样不含目录页），保证仍可审查；
    # DOCX 没有页码：整份文档作为「全文」一个条款（规则方法仍按全文匹配，语义检索用整篇节选）。
    if not clauses:
        if getattr(doc, "kind", "") == "docx":
            blines = [l for l in lines if (l.text or "").strip()]
            if blines:
                clauses.append(
                    Clause(
                        no="全文",
                        no_int=1,
                        chapter="",
                        title="",
                        page=0,
                        text="\n".join(l.text for l in blines),
                        lines=blines,
                    )
                )
        else:
            for pno in range(1, doc.page_count + 1):
                plines = [l for l in lines if l.page == pno]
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
        _finalize_clauses(clauses)
    return clauses


def _head_fields(line: "Line", text: str) -> Tuple[str, int, str, str]:
    """从 clause_head 行解析 (条号, 序号, 标题, 行内正文)；优先沿用规则识别，缺失处采用 LLM 提示。"""
    title_hint = str(getattr(line, "llm_title", None) or "").strip()
    no_hint = str(getattr(line, "llm_clause_no", None) or "").strip()

    m_art = RE_ARTICLE.match(text)
    if m_art:
        no = m_art.group(0).replace(" ", "")
        no_int = cn2int(m_art.group(1)) or 0
        rest = text[m_art.end():].replace("\xa0", " ").strip(" 　、.．:：")
        title, body = "", ""
        if rest:
            mt = re.match(r"^([^\s，。；：]{2,20})[ 　]+(.+)$", rest)
            if mt and _as_title(mt.group(1)):
                title, body = _as_title(mt.group(1)), mt.group(2).strip()
            elif _as_title(rest):
                title = _as_title(rest)
            else:
                body = rest
        if not title and title_hint:
            title = _as_title(title_hint) or title_hint[:30]
        return no, no_int, title, body

    mh = _num_heading(text)
    if mh is not None:
        kind, no, title = mh
        try:
            no_int = int(str(no).split(".")[0])
        except Exception:
            no_int = 0
        if not title and title_hint:
            title = _as_title(title_hint) or title_hint[:30]
        return no, no_int, title, ""

    # 其他编号/体例：用 LLM 给出的编号与标题，或从行首抽取编号
    no = no_hint
    no_int = 0
    m2 = re.match(r"^(第\s*[" + CN_NUM + r"\d]{1,4}\s*条|\d{1,2}(?:[.．]\d{1,2}){1,3})", text)
    if m2:
        if not no:
            no = m2.group(1).replace(" ", "")
        if m2.group(1).startswith("第"):
            m_num = re.search(r"[" + CN_NUM + r"\d]{1,4}", m2.group(1))
            no_int = (cn2int(m_num.group(0)) if m_num else 0) or 0
        else:
            try:
                no_int = int(m2.group(1).replace("．", ".").split(".")[0])
            except Exception:
                no_int = 0
        rest = text[m2.end():].strip(" 　、.．:：")
    else:
        rest = text
    title = _as_title(title_hint) if title_hint else _as_title(rest)
    body = rest if not title else ""
    return no, no_int, title, body


def _parse_by_llm_roles(lines: List[Line]) -> List[Clause]:
    """依据 LLM 逐行角色（Line.llm_role）组装条款。每行都已有模型标签或规则兜底标签。"""
    clauses: List[Clause] = []
    chapter = ""
    cur: Optional[Clause] = None
    for line in lines:
        text = (line.text or "").strip()
        if not text:
            continue
        role = getattr(line, "llm_role", None) or "body"
        if role == "noise":
            continue
        if role == "chapter":
            if len(text) <= 60:
                chapter = text
            if cur is not None:
                clauses.append(cur)
                cur = None
            continue
        if role == "section":
            if cur is not None:
                clauses.append(cur)
                cur = None
            continue
        if role == "clause_head":
            if cur is not None:
                clauses.append(cur)
            no, no_int, title, body = _head_fields(line, text)
            cur = Clause(
                no=no or f"条款{len(clauses) + 1}",
                no_int=no_int or (len(clauses) + 1),
                chapter=chapter,
                title=title,
                page=line.page,
                text=body,
                lines=[line],
            )
            continue
        if role == "title_cont":
            if cur is not None:
                t = _as_title(text) or text
                if len(cur.title) + len(t) <= 60:
                    cur.title += t
                cur.lines.append(line)
            continue
        # body
        if cur is not None:
            _append_body(cur, line)
    if cur is not None:
        clauses.append(cur)
    _finalize_clauses(clauses)
    return clauses


def parse_clauses(doc: Document, llm=None, llm_every_line: bool = False,
                  progress=None) -> List[Clause]:
    """条款切分入口。

    :param llm: LLMClient（可选）
    :param llm_every_line: True 且 llm 可用时，正文每一行先由模型判定角色（core.clause_llm），
        再按角色组装章—条结构；模型失败/退化时回退规则切分并在 doc.clause_info 标记。
    """
    # 只吃正文行：目录页/目录条目里的“第一条 合同构成 …… 2”是索引，不是条款
    lines = [l for l in doc.body_lines if (l.text or "").strip()]
    if not lines:
        doc.clause_info = {"mode": "empty", "lines": 0, "clauses": 0}
        return []

    use_llm = bool(llm_every_line and llm is not None and getattr(llm, "enabled", False))
    if not use_llm:
        clauses = _rule_parse(doc, lines)
        doc.clause_info = {"mode": "rule", "lines": len(lines), "clauses": len(clauses)}
        return clauses

    from .clause_llm import annotate_lines_llm

    info = annotate_lines_llm(doc, llm)
    if progress is not None:
        try:
            progress(len(lines), len(lines), f"条款识别：LLM 逐行判定 {len(lines)} 行")
        except Exception:
            pass
    rule_clauses = _rule_parse(doc, lines)
    llm_clauses = _parse_by_llm_roles(lines)
    info.update({"llm_clauses": len(llm_clauses), "rule_clauses": len(rule_clauses)})

    fallback_reason = ""
    total = int(info.get("lines") or len(lines))
    labeled = int(info.get("llm_labeled") or 0)
    if labeled == 0:
        fallback_reason = "模型未能为任何一行给出有效标签，回退规则切分"
    elif not llm_clauses:
        fallback_reason = "模型逐行标注未产出任何条款，回退规则切分"
    elif len(rule_clauses) >= 2 and len(llm_clauses) < 2:
        fallback_reason = f"模型仅识别 {len(llm_clauses)} 条、规则识别 {len(rule_clauses)} 条，判定退化，回退规则切分"
    elif len(rule_clauses) >= 3 and len(llm_clauses) < max(2, len(rule_clauses) // 4):
        fallback_reason = f"模型条款数 {len(llm_clauses)} 明显少于规则 {len(rule_clauses)}，回退规则切分"
    elif total and labeled < total and len(llm_clauses) < max(1, len(rule_clauses) // 2):
        fallback_reason = f"模型仅成功标注 {labeled}/{total} 行，回退规则切分"

    clauses = rule_clauses if fallback_reason else llm_clauses
    info.update({
        "fallback_to_rules": bool(fallback_reason),
        "fallback_reason": fallback_reason,
        "clauses": len(clauses),
        "lines": len(lines),
    })
    doc.clause_info = info
    if fallback_reason:
        try:
            doc.notes.append(f"条款识别：{fallback_reason}。")
        except Exception:
            pass
    return clauses


def clause_index(clauses: List[Clause]) -> Dict[int, Clause]:
    return {c.no_int: c for c in clauses if c.no_int}


def find_clause_by_keyword(clauses: List[Clause], keywords: List[str]) -> Optional[Clause]:
    for kw in keywords:
        for c in clauses:
            if kw in (c.title or "") or kw in c.text[:120]:
                return c
    return None
