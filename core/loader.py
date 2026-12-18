"""文档载入：PDF / 图片 / DOCX → 统一成"带定位信息的文本行"。

- 有文本层的 PDF：直接读字层，同时保留字体加粗信息（用于判断免责条款是否
  履行了"足以引起投保人注意的提示"义务，保险法第 17 条）。
- 扫描件 / 纯图片：本地 OCR 识别，坐标保留，字体信息不可得（bold=None）。
- DOCX：由 core/loader_docx.py 解析段落 / 表格单元格 / 自动编号，定位用
  para_idx（+ char_start/char_end + block），本模块只负责按扩展名分派。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np

try:  # PyMuPDF 2.x 推荐 import pymupdf
    import pymupdf as fitz
except Exception:  # pragma: no cover
    import fitz  # type: ignore

from .ocr import ocr_image

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}


@dataclass
class Line:
    page: int                 # 1-based 页码
    text: str                 # 行文本
    bbox: tuple = (0, 0, 0, 0)
    bold: Optional[bool] = None   # None = 该来源无字体信息（扫描件）
    size: Optional[float] = None
    shaded: Optional[bool] = None  # 是否有底纹/色块背景（免责条款“背景突出”常见写法）
    is_toc: bool = False      # 目录页/目录条目：只能作索引，不能当正文条款
    char_start: Optional[int] = None  # DOCX 段落内字符偏移起点（PDF 侧为空；见 core/anchor.py）
    char_end: Optional[int] = None    # DOCX 段落内字符偏移终点（不含）
    para_idx: Optional[int] = None    # DOCX：body 顺序段落序号（0-based，含表格内段落；PDF 侧为空）
    block: Optional[str] = None       # DOCX：表格内段落地址 "tbl:表序:行:列"；正文段落为 None

    def to_dict(self) -> dict:
        return {
            "page": self.page,
            "text": self.text,
            "bbox": [round(float(v), 1) for v in self.bbox],
            "bold": self.bold,
            "size": self.size,
            "shaded": self.shaded,
            "is_toc": self.is_toc,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "para_idx": self.para_idx,
            "block": self.block,
        }


# ------------------------------------------------------------------ 目录识别
RE_TOC_HEADING = re.compile(r"^(目\s*录|contents|table\s+of\s+contents)\s*$", re.IGNORECASE)
_DOTS = r"(?:[.．·•‥…⋯]\s*){4,}"
# 行尾是点线（页码可能被拆成独立文本块）
RE_DOT_LEADER = re.compile(_DOTS + r"$")
# 点线后跟页码/条号，如 `签收后 10 日内可退保 ……………… 1.4`
RE_LEADER_TAIL = re.compile(_DOTS + r"\s*[\d]{1,4}(?:[.．]\d{1,2})?\s*$")
# 目录/索引条目的开头：第X章/条/节、1.1.1 编号、一、、（一）
RE_TOC_ITEM = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百零〇\d]{1,4}\s*[章篇节条]"
    r"|\d{1,2}(?:[.．]\d{1,2}){1,3}"
    r"|[一二三四五六七八九十]{1,3}\s*[、.．]"
    r"|[（(]\s*[一二三四五六七八九十\d]{1,3}\s*[)）])"
)


def is_toc_entry(text: str) -> bool:
    """点线引导的目录条目：以条/章/编号开头且带点线，或点线后跟页码/条号。"""
    t = (text or "").strip()
    if len(t) < 6:
        return False
    tail = bool(RE_LEADER_TAIL.search(t))
    if not tail and not RE_DOT_LEADER.search(t):
        return False
    return tail or bool(RE_TOC_ITEM.match(t))


# 索引条目行：`第X章/条 标题` 或 `1.1 标题`（必须带标题文字，条号单独成行不算）
RE_INDEX_HEAD = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百零〇\d]{1,4}\s*[章篇节条]\s*\S"
    r"|\d{1,2}(?:[.．]\d{1,2}){1,3}\s*\S)"
)


def _is_index_heading(t: str) -> bool:
    """目录页里的条目行（编号/第X章条 + 短标题，无句读）。"""
    t = t.strip()
    if not (5 <= len(t) <= 34):
        return False
    if any(c in t for c in "。，；：:;"):
        return False
    return bool(RE_INDEX_HEAD.match(t))


def _is_body_like(texts: List[str]) -> bool:
    """是否像正文页：≥12 行带句读的长句（目录/索引页只有短条目）。"""
    n = 0
    for t in texts:
        if len(t) >= 30 and any(c in t for c in "。，；"):
            if RE_DOT_LEADER.search(t) or RE_LEADER_TAIL.search(t):
                continue
            n += 1
    return n >= 12


def detect_toc_pages(lines: Iterable) -> List[int]:
    """从 (页码, 行文本) 序列中识别目录页，返回 1-based 页码列表。

    判据（宁缺毋滥，避免把正文里的省略号当目录）：
    1. 一页里出现 ≥3 行带点线的目录条目（点线 + 页码/条号，或以第X章/编号开头）；
    2. 有「目录 / Contents」标题行，且页内还有 ≥1 条点线条目或 ≥3 行以页码结尾的条目；
    3. 紧接目录页的续页，仍有 ≥2 条点线条目；
    4. 「索引页」：正文开始之前，一页里 ≥6 行编号条目标题且几乎没有成句正文
       （平安/华贵条款把条款目录排在首页阅读指引之后）。
    """
    pages: Dict[int, List[str]] = {}
    for item in lines:
        page, text = item[0], item[1]
        t = (text or "").strip()
        if not t:
            continue
        pages.setdefault(int(page), []).append(t)

    order = sorted(pages)
    first_body = next((p for p in order if _is_body_like(pages[p])), (order[-1] + 1) if order else 1)

    toc: List[int] = []
    prev_toc = False
    for pno in order:
        texts = pages[pno]
        leaders = sum(1 for t in texts if is_toc_entry(t))
        heads = sum(1 for t in texts if RE_TOC_HEADING.match(t))
        numbered = sum(1 for t in texts if RE_TOC_ITEM.match(t) and re.search(r"\s\d{1,3}\s*$", t))

        hit = leaders >= 3 or (heads > 0 and (leaders >= 1 or numbered >= 3)) or (prev_toc and leaders >= 2)
        if not hit and pno < first_body:
            index_heads = sum(1 for t in texts if _is_index_heading(t))
            rest = [t for t in texts if not _is_index_heading(t) and not re.fullmatch(r"[-–\d]{1,5}", t)]
            punct = sum(1 for t in rest if any(c in t for c in "。，；"))
            ratio = punct / max(len(rest), 1)
            hit = index_heads >= 6 and ratio <= 0.45
        if hit:
            toc.append(pno)
        prev_toc = hit
    return toc


@dataclass
class Document:
    filename: str
    page_count: int = 0
    kind: str = "text"          # text | scanned | image | docx
    lines: List[Line] = field(default_factory=list)
    page_sizes: List[tuple] = field(default_factory=list)
    ocr_pages: int = 0
    used_ocr: bool = False
    notes: List[str] = field(default_factory=list)
    toc_pages: List[int] = field(default_factory=list)   # 识别出的目录页（1-based）
    para_count: int = 0         # DOCX：虚拟段落总数（含空段落与表格内段落）
    table_cells: int = 0        # DOCX：表格内文本段落数

    @property
    def body_lines(self) -> List[Line]:
        """正文行：排除目录页与目录条目，审查/锚定只认这些行。"""
        return [l for l in self.lines if not l.is_toc]

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines if not l.is_toc)

    @property
    def all_text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    def page_text(self, page: int) -> str:
        return "\n".join(l.text for l in self.lines if l.page == page)

    def lines_of_page(self, page: int) -> List[Line]:
        return [l for l in self.lines if l.page == page]

    def body_lines_of_page(self, page: int) -> List[Line]:
        return [l for l in self.lines if l.page == page and not l.is_toc]


def _is_bold(span: dict) -> bool:
    font = (span.get("font") or "").lower()
    flags = span.get("flags", 0)
    return ("bold" in font) or ("black" in font) or ("heavy" in font) or bool(flags & 16)


def _shade_rects(page) -> List["fitz.Rect"]:
    """页面上的底纹/色块矩形（非白色填充，排除整页背景）。

    真实条款里“背景突出显示”的免责条款常用浅灰底纹（如 0.85/0.9 灰）而非加粗，
    只读字体加粗会漏判，因此把底纹也作为“显著提示”的形式证据。
    """
    rects: List["fitz.Rect"] = []
    page_area = max(page.rect.get_area(), 1.0)
    try:
        drawings = page.get_drawings()
    except Exception:
        return rects
    for dr in drawings:
        fill = dr.get("fill")
        if fill is None:
            continue
        r = fitz.Rect(dr.get("rect") or (0, 0, 0, 0))
        if r.width < 4 or r.height < 3 or r.get_area() > page_area * 0.75:
            continue
        lum = sum(float(c) for c in fill[:3]) / 3.0
        if lum < 0.985:  # 非白/近白填充即视作底纹色块
            rects.append(r)
    return rects


def _is_shaded(bbox, rects: List["fitz.Rect"]) -> bool:
    if not rects:
        return False
    r = fitz.Rect(bbox)
    area = r.get_area()
    if area <= 0.5:
        return False
    for fr in rects:
        if not r.intersects(fr):
            continue
        inter = r & fr
        if not inter.is_empty and inter.get_area() / area >= 0.5:
            return True
    return False


def _stroke_char_rects(page) -> List["fitz.Rect"]:
    """描边文字（伪粗体）字符框。

    很多保险公司导出的 PDF 用“填充 + 描边”模拟加粗（texttrace type 1/2），
    字体名仍是常规体、flags 也不带 bold；只读 span flags 会漏判免责条款加粗。
    """
    out: List["fitz.Rect"] = []
    try:
        spans = page.get_texttrace()
    except Exception:
        return out
    for sp in spans:
        if sp.get("type") in (1, 2):
            for ch in sp.get("chars", []):
                try:
                    out.append(fitz.Rect(ch[3]))
                except Exception:
                    continue
    return out


def _stroke_coverage(bbox, srects: List["fitz.Rect"]) -> float:
    """行框被描边字符覆盖的水平宽度比例（≥0.45 视为伪粗体）。"""
    if not srects:
        return 0.0
    r = fitz.Rect(bbox)
    if r.width <= 1.0:
        return 0.0
    ivs = []
    for sr in srects:
        if sr.y1 < r.y0 - 1 or sr.y0 > r.y1 + 1 or sr.x1 < r.x0 - 1 or sr.x0 > r.x1 + 1:
            continue
        a, b = max(sr.x0, r.x0), min(sr.x1, r.x1)
        if b - a > 0.3:
            ivs.append((a, b))
    if not ivs:
        return 0.0
    ivs.sort()
    merged = []
    for a, b in ivs:
        if merged and a <= merged[-1][1] + 0.5:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return sum(b - a for a, b in merged) / r.width


def _text_layer_lines(page, pno: int) -> List[Line]:
    out: List[Line] = []
    data = page.get_text("dict")
    shades = _shade_rects(page)
    strokes = _stroke_char_rects(page)
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            spans = [s for s in ln.get("spans", []) if (s.get("text") or "").strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in spans).strip()
            if not text:
                continue
            bold_chars = sum(len(s["text"].strip()) for s in spans if _is_bold(s))
            total = sum(len(s["text"].strip()) for s in spans) or 1
            size = max(s.get("size", 0) for s in spans)
            bbox = tuple(ln.get("bbox", (0, 0, 0, 0)))
            is_bold = (bold_chars / total) > 0.6
            if not is_bold and strokes and _stroke_coverage(bbox, strokes) >= 0.45:
                is_bold = True
            out.append(
                Line(
                    page=pno,
                    text=text,
                    bbox=bbox,
                    bold=is_bold,
                    size=round(float(size), 1),
                    shaded=_is_shaded(bbox, shades),
                )
            )
    return out


def _scanned_lines(page, pno: int, dpi: int) -> List[Line]:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    scale = 72.0 / dpi  # 把像素坐标换算回 PDF 点，便于回写批注
    out: List[Line] = []
    for text, box in ocr_image(arr):
        out.append(
            Line(
                page=pno,
                text=text,
                bbox=(box[0] * scale, box[1] * scale, box[2] * scale, box[3] * scale),
                bold=None,
                size=None,
            )
        )
    return out


def load_document(path: str, dpi: int = 200, force_ocr: bool = False) -> Document:
    ext = os.path.splitext(path)[1].lower()
    name = os.path.basename(path)

    if ext == ".docx":
        from .loader_docx import load_docx
        return load_docx(path)
    if ext == ".doc":
        raise ValueError("暂不支持旧版 .doc 格式，请用 Word/WPS 另存为 .docx 后再上传。")

    if ext in IMAGE_EXT:
        doc = fitz.open()
        pix = fitz.Pixmap(path)
        page = doc.new_page(width=pix.width, height=pix.height)
        page.insert_image(page.rect, filename=path)
        d = Document(filename=name, page_count=1, kind="image", used_ocr=True, ocr_pages=1)
        d.lines = _scanned_lines(page, 1, dpi)
        d.page_sizes = [(page.rect.width, page.rect.height)]
        if not d.lines:
            d.notes.append("OCR 未识别到文字，请检查图片分辨率或是否安装 OCR 依赖。")
        _mark_toc(d)
        return d

    pdf = fitz.open(path)
    doc = Document(filename=name, page_count=pdf.page_count)
    doc.page_sizes = [(p.rect.width, p.rect.height) for p in pdf]

    # 先判断是否扫描件：平均每页有效字符数
    probe = ""
    for p in pdf:
        probe += p.get_text("text")
    chars_per_page = len("".join(probe.split())) / max(pdf.page_count, 1)
    need_ocr = force_ocr or chars_per_page < 80

    for i, page in enumerate(pdf, start=1):
        if need_ocr:
            lines = _scanned_lines(page, i, dpi)
            doc.ocr_pages += 1
            if not lines:  # OCR 失败时保留可能存在的少数字层
                lines = _text_layer_lines(page, i)
        else:
            lines = _text_layer_lines(page, i)
        doc.lines.extend(lines)

    doc.used_ocr = need_ocr and doc.ocr_pages > 0
    doc.kind = "scanned" if need_ocr else "text"
    if need_ocr:
        doc.notes.append(
            f"判定为扫描件（平均每页 {chars_per_page:.0f} 字符），已按 {dpi} DPI 本地 OCR，"
            f"{doc.ocr_pages}/{pdf.page_count} 页。扫描件无法读取字体格式，"
            "“免责条款是否加粗提示”类检查将转为人工确认。"
        )
    _mark_toc(doc)
    if doc.toc_pages:
        doc.notes.append(
            "已识别目录页：" + "、".join(f"第{p}页" for p in doc.toc_pages)
            + "（仅作索引，不参与条款切分与原文锚定）。"
        )
    return doc


def _mark_toc(doc: Document) -> None:
    """标记目录页与目录条目，供审查/批注排除（只标不改行内容）。"""
    toc = detect_toc_pages((l.page, l.text) for l in doc.lines)
    doc.toc_pages = toc
    if not toc:
        return
    tokset = set(toc)
    for l in doc.lines:
        if l.page in tokset or is_toc_entry(l.text):
            l.is_toc = True
