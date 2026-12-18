# -*- coding: utf-8 -*-
"""DOCX 载入（T1）：把 Word 文档解析成带锚点的文本行，产出 core.loader.Document。

与《第四步工程 MVP 推进方案 v1.1》冻结的 Anchor 接口一致：
- body 顺序遍历：正文段落 w:p、表格 w:tbl 的单元格段落（含嵌套表格）、内容控件 w:sdt 内的段落；
- para_idx：按 body 顺序给**每一个**段落编号（0-based，含空段落与表格内段落），
  即 core/anchor.py 中 Anchor(kind="docx", para_idx=...) 的口径；
- block：表格内段落的地址 "tbl:表序:行:列"（表序 1-based，行/列 0-based；合并单元格按首个网格列计）；
- 自动编号：解析 word/numbering.xml（含段落样式继承的编号），按计数器还原为文本前缀
  （如“第四条 贷款用途…”“1、…”），使“第X条”条款切分与 PDF 文本层同口径；
- Line.text 为“还原编号后的段落文本”，char_start / char_end 为该文本内的偏移（整段 0..len）。
  DOCX 没有可靠页码：Line.page 固定 0、bbox 固定 (0,0,0,0)，定位一律走 para_idx（/block）。

本模块只依赖 python-docx；不 import 引擎 / 界面，可被 CLI、批处理、插件复用。
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple

from .loader import Document, Line

try:  # python-docx（requirements.txt 已列）
    from docx import Document as DocxDocument
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    HAS_DOCX = True
except Exception:  # pragma: no cover
    DocxDocument = None  # type: ignore
    qn = None  # type: ignore
    Table = None  # type: ignore
    Paragraph = None  # type: ignore
    HAS_DOCX = False


# =========================================================================== 编号还原
_CN_DIGITS = "零一二三四五六七八九"

_ROMAN = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
          (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]


def _cn_numeral(n: int) -> str:
    """1–999 → 中文数字（第四条 / 第十条 / 第二十三条）。"""
    if n <= 0:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" + (_CN_DIGITS[n - 10] if n > 10 else "")
    if n < 100:
        return _CN_DIGITS[n // 10] + "十" + (_CN_DIGITS[n % 10] if n % 10 else "")
    if n < 1000:
        h, rest = divmod(n, 100)
        head = _CN_DIGITS[h] + "百"
        if rest == 0:
            return head
        if rest < 10:
            return head + "零" + _CN_DIGITS[rest]
        return head + _cn_numeral(rest)
    return str(n)


def _roman(n: int) -> str:
    out: List[str] = []
    for v, s in _ROMAN:
        while n >= v:
            out.append(s)
            n -= v
    return "".join(out)


def _fmt_num(n: int, fmt: str) -> str:
    fmt = fmt or "decimal"
    if fmt.startswith("chinese"):          # chineseCounting / chineseCountingThousand / chineseLegalSimplified …
        return _cn_numeral(n)
    if fmt in ("bullet", "none"):
        return ""
    if fmt == "lowerLetter":
        return chr(ord("a") + (n - 1) % 26) if n > 0 else ""
    if fmt == "upperLetter":
        return chr(ord("A") + (n - 1) % 26) if n > 0 else ""
    if fmt == "lowerRoman":
        return _roman(n)
    if fmt == "upperRoman":
        return _roman(n).upper()
    return str(n)


def _int_attr(el, default: int) -> int:
    if el is None:
        return default
    try:
        return int(el.get(qn("w:val")))
    except Exception:
        return default


def _load_numbering(doc) -> Dict[str, Dict[str, dict]]:
    """numbering.xml → numId → {ilvl: {start, fmt, text}}（含 lvlOverride/startOverride）。"""
    try:
        root = doc.part.numbering_part.element
    except Exception:
        return {}
    abs_map: Dict[str, Dict[str, dict]] = {}
    for a in root.findall(qn("w:abstractNum")):
        aid = a.get(qn("w:abstractNumId"))
        lvls: Dict[str, dict] = {}
        for lvl in a.findall(qn("w:lvl")):
            il = lvl.get(qn("w:ilvl")) or "0"
            st = lvl.find(qn("w:start"))
            fm = lvl.find(qn("w:numFmt"))
            tx = lvl.find(qn("w:lvlText"))
            lvls[il] = {
                "start": _int_attr(st, 1),
                "fmt": fm.get(qn("w:val")) if fm is not None else "decimal",
                "text": tx.get(qn("w:val")) if tx is not None else "%1",
            }
        abs_map[aid] = lvls
    num_map: Dict[str, Dict[str, dict]] = {}
    for n in root.findall(qn("w:num")):
        nid = n.get(qn("w:numId"))
        aid_el = n.find(qn("w:abstractNumId"))
        lvls = dict(abs_map.get(aid_el.get(qn("w:val")) if aid_el is not None else "", {}))
        for ov in n.findall(qn("w:lvlOverride")):
            il = ov.get(qn("w:ilvl")) or "0"
            so = ov.find(qn("w:startOverride"))
            if so is not None and il in lvls:
                lvls[il] = dict(lvls[il], start=_int_attr(so, lvls[il]["start"]))
        num_map[nid] = lvls
    return num_map


def _numpr_of_ppr(ppr):
    """从 pPr 取 (numId, ilvl)；numId=0 表示取消编号，返回 None。"""
    if ppr is None:
        return None
    num_pr = ppr.find(qn("w:numPr"))
    if num_pr is None:
        return None
    nid_el = num_pr.find(qn("w:numId"))
    il_el = num_pr.find(qn("w:ilvl"))
    if nid_el is None:
        return None
    nid = nid_el.get(qn("w:val"))
    if nid in (None, "0"):
        return None
    return nid, (il_el.get(qn("w:val")) if il_el is not None else "0")


def _num_text(numpr, num_map: Dict[str, Dict[str, dict]], counters: dict) -> str:
    """按 Word 计数器规则把自动编号还原成文本（如“第四条”“3、”）；bullet/none 返回空串。"""
    if not numpr:
        return ""
    nid, ilvl = numpr
    lvls = num_map.get(nid) or {}
    if not lvls:
        return ""
    lvl = lvls.get(ilvl) or lvls.get("0")
    if not lvl or lvl["fmt"] in ("bullet", "none"):
        return ""
    k = int(ilvl) if str(ilvl).isdigit() else 0
    key = (nid, ilvl)
    val = counters.get(key, lvl["start"] - 1) + 1
    counters[key] = val
    for (n2, il2) in list(counters):
        if n2 == nid and str(il2).isdigit() and int(il2) > k:
            counters.pop((n2, il2), None)

    def repl(m):
        j = int(m.group(1)) - 1
        jl = lvls.get(str(j))
        if jl is None:
            return ""
        jv = val if j == k else counters.get((nid, str(j)), jl["start"])
        return _fmt_num(int(jv), jl["fmt"])

    return re.sub(r"%(\d)", repl, lvl["text"] or "")


# =========================================================================== 段落读取
def _para_text(p) -> str:
    """段落全文：拼接段内所有 w:t（含超链接/域内文本，比 p.text 覆盖更全）。"""
    try:
        return "".join(t.text or "" for t in p._p.iter(qn("w:t"))).strip()
    except Exception:
        return (p.text or "").strip()


def _on_el(el) -> Optional[bool]:
    """ST_OnOff 类开关元素：存在且 val 非 0/false/off 视为 True；不存在返回 None（继承）。"""
    if el is None:
        return None
    v = el.get(qn("w:val"))
    return v not in ("0", "false", "off")


def _load_styles(doc) -> Tuple[Dict[str, dict], str, str]:
    """styles.xml → (styleId → {basedOn, bold, numpr}, 默认段落样式 id, 默认字符样式 id)。

    直接读 XML 而不走 python-docx 的 Paragraph.style / Run.style：后者每次都对
    样式表做 default_for() 全表扫描（500 段文档实测 3s+），这里只解析一次。
    """
    styles: Dict[str, dict] = {}
    default_para = default_char = ""
    try:
        root = doc.styles.element
    except Exception:
        return styles, default_para, default_char
    for st in root.findall(qn("w:style")):
        sid = st.get(qn("w:styleId"))
        if not sid:
            continue
        stype = st.get(qn("w:type")) or ""
        if st.get(qn("w:default")) in ("1", "true"):
            if stype == "paragraph":
                default_para = sid
            elif stype == "character":
                default_char = sid
        based = st.find(qn("w:basedOn"))
        rpr = st.find(qn("w:rPr"))
        styles[sid] = {
            "basedOn": based.get(qn("w:val")) if based is not None else None,
            "bold": _on_el(rpr.find(qn("w:b")) if rpr is not None else None),
            "numpr": _numpr_of_ppr(st.find(qn("w:pPr"))),
        }
    return styles, default_para, default_char


class _Styles:
    """样式继承解析（带缓存）：bold 与 numPr 沿 basedOn 链向上取第一个显式值。"""

    def __init__(self, doc):
        self.map, self.default_para, self.default_char = _load_styles(doc)
        self._cache: Dict[str, dict] = {}

    def resolve(self, sid: Optional[str]) -> dict:
        if not sid:
            return {}
        hit = self._cache.get(sid)
        if hit is not None:
            return hit
        bold: Optional[bool] = None
        numpr = None
        cur, seen = sid, set()
        while cur and cur not in seen and cur in self.map:
            seen.add(cur)
            info = self.map[cur]
            if bold is None and info.get("bold") is not None:
                bold = info["bold"]
            if numpr is None and info.get("numpr"):
                numpr = info["numpr"]
            cur = info.get("basedOn")
        res = {"bold": bool(bold), "numpr": numpr}
        self._cache[sid] = res
        return res


def _para_style_id(p) -> Optional[str]:
    ppr = p._p.pPr
    if ppr is None:
        return None
    ps = ppr.find(qn("w:pStyle"))
    return ps.get(qn("w:val")) if ps is not None else None


def _para_numpr(p, styles: _Styles):
    """段落编号属性：直接 numPr 优先，其次沿段落样式链继承（全走 XML + 缓存）。"""
    try:
        r = _numpr_of_ppr(p._p.pPr)
        if r:
            return r
        sid = _para_style_id(p) or styles.default_para
        return styles.resolve(sid).get("numpr") if sid else None
    except Exception:
        return None


def _run_style_id(r) -> Optional[str]:
    rpr = r._r.rPr
    if rpr is None:
        return None
    rs = rpr.find(qn("w:rStyle"))
    return rs.get(qn("w:val")) if rs is not None else None


def _para_bold(p, styles: _Styles) -> bool:
    """段落是否加粗：任一段内 run 显式加粗，或字符样式 / 段落样式（沿继承链）为加粗。"""
    try:
        for r in p.runs:
            if r.bold:
                return True
            if r.bold is None:
                sid = _run_style_id(r) or styles.default_char
                if sid and styles.resolve(sid).get("bold"):
                    return True
        sid = _para_style_id(p) or styles.default_para
        if sid and styles.resolve(sid).get("bold"):
            return True
    except Exception:
        pass
    return False


def _para_size(p) -> Optional[float]:
    """段内显式字号（w:sz，半磅）的最大值（pt）；未显式设置返回 None。"""
    best: Optional[float] = None
    try:
        for r in p.runs:
            rpr = r._r.rPr
            if rpr is None:
                continue
            sz = rpr.find(qn("w:sz"))
            if sz is None:
                continue
            v = sz.get(qn("w:val"))
            if v and v.isdigit():
                pt = int(v) / 2.0
                if best is None or pt > best:
                    best = pt
    except Exception:
        pass
    return round(best, 1) if best is not None else None


class _Walker:
    """按 body 顺序遍历段落与表格，产出 Line（para_idx 对每个段落递增，空段落也占号）。"""

    def __init__(self, doc):
        self.doc = doc
        self.num_map = _load_numbering(doc)
        self.styles = _Styles(doc)
        self.counters: dict = {}
        self.para_idx = 0
        self.tbl_no = 0
        self.table_cells = 0
        self.auto_nums: List[str] = []
        self.lines: List[Line] = []

    def walk(self, container, block: Optional[str] = None) -> None:
        for child in container.iterchildren():
            tag = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
            if tag == "p":
                self._para(child, block)
            elif tag == "tbl":
                self._table(child)
            elif tag == "sdt":
                content = child.find(qn("w:sdtContent"))
                if content is not None:
                    self.walk(content, block)
            # w:sectPr / w:bookmark* 等不属于段落文本，跳过

    def _para(self, pel, block: Optional[str]) -> None:
        p = Paragraph(pel, self.doc)
        idx = self.para_idx
        self.para_idx += 1
        raw = _para_text(p)
        num = _num_text(_para_numpr(p, self.styles), self.num_map, self.counters)
        text = (num + " " + raw).strip() if num else raw
        if not text:
            return
        if num:
            self.auto_nums.append(num)
        self.lines.append(Line(
            page=0,
            text=text,
            bbox=(0.0, 0.0, 0.0, 0.0),
            bold=_para_bold(p, self.styles),
            size=_para_size(p),
            para_idx=idx,
            block=block,
            char_start=0,
            char_end=len(text),
        ))
        if block:
            self.table_cells += 1

    def _table(self, tel) -> None:
        self.tbl_no += 1
        tno = self.tbl_no
        try:
            tbl = Table(tel, self.doc)
            rows = tbl.rows
        except Exception:
            return
        for ri, row in enumerate(rows):
            seen = set()
            try:
                cells = list(row.cells)
            except Exception:
                continue
            for ci, cell in enumerate(cells):
                try:
                    key = id(cell._tc)
                except Exception:
                    key = id(cell)
                if key in seen:      # 合并单元格在 row.cells 中重复出现，只取首个网格列
                    continue
                seen.add(key)
                self.walk(cell._tc, f"tbl:{tno}:{ri}:{ci}")


# =========================================================================== 对外入口
def load_docx(path: str) -> Document:
    """读取 .docx → Document(kind="docx")；自动编号已还原，锚点字段 para_idx/block/char_* 就绪。"""
    if not HAS_DOCX:
        raise ImportError("未安装 python-docx，无法解析 Word 文档；请执行：pip install python-docx")
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    try:
        d = DocxDocument(path)
    except Exception as exc:
        raise ValueError(
            f"无法解析 DOCX（不是有效的 .docx 文件或文件已损坏）：{type(exc).__name__}: {exc}"
        ) from exc

    w = _Walker(d)
    w.walk(d.element.body)

    doc = Document(filename=os.path.basename(path), page_count=0, kind="docx")
    doc.lines = w.lines
    doc.para_count = w.para_idx
    doc.table_cells = w.table_cells

    if not doc.lines:
        doc.notes.append("未从 DOCX 解析到文本段落（文档可能为空，或正文全部为图片/文本框）。")
    else:
        bits = [f"Word 文档（DOCX）：段落 {doc.para_count} 个（表格内文本段落 {doc.table_cells} 个）"]
        if w.auto_nums:
            bits.append(f"已按 numbering.xml 还原自动编号 {len(w.auto_nums)} 处")
        bits.append("定位按段落号（body 顺序，含表格内段落），不折算页码")
        doc.notes.append("；".join(bits) + "。")
    return doc
