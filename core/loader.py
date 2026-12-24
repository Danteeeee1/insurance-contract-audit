"""文档载入：PDF / 图片 / DOCX → 统一成"带定位信息的文本行"。

- 有文本层的 PDF：直接读字层，同时保留字体加粗信息（用于判断免责条款是否
  履行了"足以引起投保人注意的提示"义务，保险法第 17 条）。
- 扫描件 / 纯图片：本地 OCR 识别，坐标保留，字体信息不可得（bold=None）。
- DOCX：由 core/loader_docx.py 解析段落 / 表格单元格 / 自动编号，定位用
  para_idx（+ char_start/char_end + block），本模块只负责按扩展名分派。
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np

try:  # PyMuPDF 2.x 推荐 import pymupdf
    import pymupdf as fitz
except Exception:  # pragma: no cover
    import fitz  # type: ignore

from .ocr import OCRTimeout, ocr_image

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return default


# OCR 渲染上限：防止超大页面 / 超高 DPI / 手机原图被放大到上亿像素，导致长时间无响应或 OOM
OCR_MAX_SIDE = _env_int("IA_OCR_MAX_SIDE", 3600)            # 单边最大像素
OCR_MAX_PIXELS = _env_int("IA_OCR_MAX_PIXELS", 12_000_000)  # 总像素上限（约 12MP）


def _ocr_render_plan(w_pt: float, h_pt: float, dpi: float,
                     max_side: Optional[int] = None,
                     max_pixels: Optional[int] = None) -> Dict[str, float]:
    """计算 OCR 页面实际渲染比例：不超过设定 DPI，同时受单边像素与总像素上限约束。

    A4（595×842 pt）在 300 DPI 内不受限；360 DPI 或超大页面会自动降到上限内并标记 capped。
    """
    w_pt = max(float(w_pt), 1.0)
    h_pt = max(float(h_pt), 1.0)
    want = max(float(dpi), 1.0) / 72.0
    cap_side = int(max_side or OCR_MAX_SIDE)
    cap_px = int(max_pixels or OCR_MAX_PIXELS)
    limit = min(want, cap_side / max(w_pt, h_pt), math.sqrt(cap_px / (w_pt * h_pt)))
    limit = max(limit, 1e-4)
    scale = min(want, limit)
    return {
        "scale": scale,
        "w": max(1, int(round(w_pt * scale))),
        "h": max(1, int(round(h_pt * scale))),
        "eff_dpi": round(scale * 72.0, 1),
        "requested_dpi": float(dpi),
        "capped": scale < want - 1e-6,
    }


def _render_gray(page, dpi: float):
    """按 _ocr_render_plan 渲染灰度图，返回 (numpy 像素数组, 渲染计划)。"""
    plan = _ocr_render_plan(page.rect.width, page.rect.height, dpi)
    mat = fitz.Matrix(plan["scale"], plan["scale"])
    pix = page.get_pixmap(matrix=mat, colorspace=fitz.csGRAY, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    out = dict(plan, w=int(pix.width), h=int(pix.height))
    return arr, out


def _notify(progress: Optional[Callable[[int, int, str], None]], done: int, total: int, msg: str) -> None:
    if progress is None:
        return
    try:
        progress(done, total, msg)
    except Exception:
        pass


@dataclass
class Line:
    page: int                 # 1-based 页码
    text: str                 # 行文本
    bbox: tuple = (0, 0, 0, 0)
    bold: Optional[bool] = None   # None = 该来源无字体信息（扫描件）
    size: Optional[float] = None
    shaded: Optional[bool] = None  # 是否有底纹/色块背景（免责条款“背景突出”常见写法）
    is_toc: bool = False      # 目录页/目录条目：只能作索引，不能当正文条款
    font: Optional[str] = None     # PDF 文本层主字体名（扫描件 / DOCX 为空）
    centered: Optional[bool] = None  # 是否居中短行（免责标题常见排版；仅 PDF 文本层可判）
    char_start: Optional[int] = None  # DOCX 段落内字符偏移起点（PDF 侧为空；见 core/anchor.py）
    char_end: Optional[int] = None    # DOCX 段落内字符偏移终点（不含）
    para_idx: Optional[int] = None    # DOCX：body 顺序段落序号（0-based，含表格内段落；PDF 侧为空）
    block: Optional[str] = None       # DOCX：表格内段落地址 "tbl:表序:行:列"；正文段落为 None
    llm_role: Optional[str] = None    # LLM 逐行条款识别：chapter/section/clause_head/title_cont/body/noise
    llm_clause_no: Optional[str] = None  # LLM 判定的条款编号（如“第三条”“3.2”）
    llm_title: Optional[str] = None   # LLM 判定的条款标题（clause_head/title_cont 时）
    llm_role_source: Optional[str] = None  # llm / rule_fallback

    def to_dict(self) -> dict:
        return {
            "page": self.page,
            "text": self.text,
            "bbox": [round(float(v), 1) for v in self.bbox],
            "bold": self.bold,
            "size": self.size,
            "shaded": self.shaded,
            "is_toc": self.is_toc,
            "font": self.font,
            "centered": self.centered,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "para_idx": self.para_idx,
            "block": self.block,
            "llm_role": self.llm_role,
            "llm_clause_no": self.llm_clause_no,
            "llm_title": self.llm_title,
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


def detect_summary_pages(pdf) -> List[int]:
    """识别批注版置顶的“预审批注摘要”页（系统追加页，不是合同原文），返回 1-based 页码。

    判据：第 1 页以“预审批注摘要”开头；后续页为摘要续页（同一字体族且含条目/页脚标记）。
    仅用于剔除旧摘要，防止把上次审查的结论当成合同正文污染本次结果。
    """
    pages: List[int] = []
    in_summary = False
    for i, page in enumerate(pdf, start=1):
        if i > 12:
            break
        try:
            txt = re.sub(r"\s+", "", page.get_text("text") or "")
        except Exception:
            break
        fonts = set()
        try:
            for b in page.get_text("dict").get("blocks", []):
                if b.get("type") != 0:
                    continue
                for ln in b.get("lines", []):
                    for s in ln.get("spans", []):
                        if (s.get("text") or "").strip() and s.get("font"):
                            fonts.add(str(s.get("font")).strip())
        except Exception:
            fonts = set()
        if not in_summary:
            if i == 1 and ("预审批注摘要" in txt[:30]):
                in_summary = True
                pages.append(i)
            else:
                break
            continue
        yahei = bool(fonts) and all(("yahei" in f.lower() or "雅黑" in f or "iaf" in f.lower()
                                     or f.lower() in ("helvetica", "helv")) for f in fonts)
        markers = any(m in txt for m in (
            "预审批注摘要", "原件P", "（全文未定位）", "（相关条款）", "总要点", "问题清单（按原件页码）",
            "需人工确认（系统不做推断）", "摘要页为系统追加",
        ))
        if yahei and markers:
            pages.append(i)
        else:
            break
    return pages


@dataclass
class Document:
    filename: str
    page_count: int = 0
    kind: str = "text"          # text | scanned | image | docx
    lines: List[Line] = field(default_factory=list)
    page_sizes: List[tuple] = field(default_factory=list)
    ocr_pages: int = 0
    used_ocr: bool = False
    ocr_timeout: bool = False   # 本次 OCR 是否因单页超时中止（后续页已跳过并退回文本层）
    forced_ocr: bool = False    # 强制 OCR 模式：对含文本层的电子 PDF 也逐页 OCR（文字以 OCR 为准，字层仅回填样式）
    ocr_style_pages: int = 0    # 强制 OCR 时成功从文本层回填加粗/底纹/字号样式的页数
    clause_info: dict = field(default_factory=dict)  # 条款识别信息（LLM 逐行标注统计 / 是否回退规则）
    notes: List[str] = field(default_factory=list)
    toc_pages: List[int] = field(default_factory=list)   # 识别出的目录页（1-based）
    summary_pages: List[int] = field(default_factory=list)  # 批注版置顶摘要页（1-based，已从正文剥离）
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


_FONT_SUBSET = re.compile(r"^[A-Z]{6}\+")


def _clean_font(name: str) -> str:
    """去掉子集前缀（ABCDEF+SimSun → SimSun），便于跨行比较字体族。"""
    return _FONT_SUBSET.sub("", (name or "").strip())


def _dominant_font(spans) -> Optional[str]:
    chars: Dict[str, int] = {}
    for s in spans:
        f = _clean_font(s.get("font") or "")
        if f:
            chars[f] = chars.get(f, 0) + len((s.get("text") or "").strip())
    if not chars:
        return None
    return max(chars.items(), key=lambda kv: kv[1])[0]


def _is_centered_line(bbox, page_width: float) -> bool:
    """短行居中：行宽不超过版心 72%，左右留白大致对称（标题居中常见，正文段落不会命中）。"""
    try:
        x0, x1 = float(bbox[0]), float(bbox[2])
    except Exception:
        return False
    w = x1 - x0
    if page_width <= 0 or w <= 0 or w > page_width * 0.6:
        return False
    left, right = x0, page_width - x1
    # 正文两端对齐时左右页边距天然接近，不能只比左右对称；要求两侧留白都明显大于页边距
    return abs(left - right) <= page_width * 0.03 and min(left, right) >= page_width * 0.12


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
                    font=_dominant_font(spans),
                    centered=_is_centered_line(bbox, float(page.rect.width)),
                )
            )
    return out


def _scanned_lines(page, pno: int, dpi: float, info: Optional[dict] = None) -> List[Line]:
    """整页 OCR → 带坐标的文本行。info 回填实际渲染尺寸/等效 DPI/是否触发上限。"""
    arr, plan = _render_gray(page, dpi)
    if info is not None:
        info.update(plan)
    scale = 1.0 / plan["scale"]  # 像素坐标 → PDF 点（与页面尺寸一致，批注框才能对上）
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


def _overlap_area(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return ix * iy


def _merge_text_layer_styles(ocr_lines: List[Line], text_lines: List[Line]) -> int:
    """强制 OCR 时保留电子 PDF 的排版信息：把文本层的加粗/底纹/居中/字号/字体按位置回填到 OCR 行。

    文字内容仍以 OCR 结果为准（满足“全量 OCR”），文本层仅作为样式参照，用于“显著提示/加粗”类检查。
    返回成功回填样式（至少一项非空）的 OCR 行数。
    """
    if not ocr_lines or not text_lines:
        return 0
    styled = 0
    for ol in ocr_lines:
        ob = ol.bbox
        oa = max((ob[2] - ob[0]) * (ob[3] - ob[1]), 1e-6)
        oy0, oy1 = ob[1], ob[3]
        oh = max(oy1 - oy0, 1.0)
        ocy = (oy0 + oy1) / 2.0
        cands = []
        for tl in text_lines:
            tb = tl.bbox
            inter = _overlap_area(ob, tb)
            if inter <= 0:
                continue
            ta = max((tb[2] - tb[0]) * (tb[3] - tb[1]), 1e-6)
            tcy = (tb[1] + tb[3]) / 2.0
            # 命中判据：OCR 行中心落在文本层行内，或垂直中心相近且水平有重叠，或覆盖比例 ≥ 20%
            if (tb[1] - 3 <= ocy <= tb[3] + 3 and tb[0] - 3 <= (ob[0] + ob[2]) / 2 <= tb[2] + 3):
                cands.append((inter, tl))
            elif abs(tcy - ocy) <= max(3.0, 0.45 * max(oh, (tb[3] - tb[1]) or 1.0)) and inter / min(oa, ta) >= 0.15:
                cands.append((inter, tl))
            elif inter / oa >= 0.2:
                cands.append((inter, tl))
        if not cands:
            continue
        cands.sort(key=lambda x: -x[0])
        # 只取主要匹配（避免一整行 OCR 覆盖多行时把相邻行的加粗误带过来）
        top = cands[0][0]
        picked = [tl for w, tl in cands if w >= top * 0.35][:4]
        bolds = [tl.bold for tl in picked if tl.bold is not None]
        shades = [tl.shaded for tl in picked if tl.shaded is not None]
        centers = [tl.centered for tl in picked if tl.centered is not None]
        sizes = [float(tl.size) for tl in picked if tl.size is not None]
        fonts = [tl.font for tl in picked if tl.font]
        got = False
        if bolds:
            ol.bold = any(bolds)
            got = True
        if shades:
            ol.shaded = any(shades)
            got = True
        if centers:
            ol.centered = any(centers)
            got = True
        if sizes:
            ol.size = round(max(sizes), 1)
            got = True
        if fonts:
            ol.font = max(set(fonts), key=fonts.count)
            got = True
        if got:
            styled += 1
    return styled


def load_document(path: str, dpi: float = 200, force_ocr: bool = False,
                  progress: Optional[Callable[[int, int, str], None]] = None) -> Document:
    """加载文档。progress(done, total, message) 可选：OCR 逐页进度回调（界面进度条用）。"""
    ext = os.path.splitext(path)[1].lower()
    name = os.path.basename(path)

    if ext == ".docx":
        from .loader_docx import load_docx
        return load_docx(path)
    if ext == ".doc":
        raise ValueError("暂不支持旧版 .doc 格式，请用 Word/WPS 另存为 .docx 后再上传。")

    if ext in IMAGE_EXT:
        doc = fitz.open()
        src_pix = fitz.Pixmap(path)
        page = doc.new_page(width=src_pix.width, height=src_pix.height)
        page.insert_image(page.rect, filename=path)
        d = Document(filename=name, page_count=1, kind="image", used_ocr=True, ocr_pages=1)
        info: dict = {}
        _notify(progress, 0, 1, "正在 OCR 识别图片")
        try:
            # 图片页的页面尺寸就是像素尺寸：按 72 DPI 渲染 = 原始像素 1:1，不再被 220/200 DPI 放大
            d.lines = _scanned_lines(page, 1, 72, info)
        except OCRTimeout as exc:
            d.lines = []
            d.ocr_timeout = True
            d.notes.append(f"图片 OCR 超时（{exc}），已跳过；请压缩图片尺寸或降低分辨率后重试。")
        _notify(progress, 1, 1, "OCR 完成")
        if info.get("capped"):
            d.notes.append(
                f"图片分辨率较大（{src_pix.width}×{src_pix.height} px），OCR 已按上限 "
                f"{info['w']}×{info['h']} px（等效 {info['eff_dpi']:.0f} DPI）缩放后识别，以控制耗时。"
            )
        d.page_sizes = [(page.rect.width, page.rect.height)]
        if not d.lines and not d.ocr_timeout:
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
    had_text_layer = chars_per_page >= 80
    need_ocr = force_ocr or chars_per_page < 80
    forced_style = bool(force_ocr and had_text_layer)

    ocr_broken = False
    timeout_note = ""
    cap_note = ""
    style_pages = 0
    for i, page in enumerate(pdf, start=1):
        if need_ocr and not ocr_broken:
            _notify(progress, i - 1, pdf.page_count, f"正在 OCR 第 {i}/{pdf.page_count} 页")
            info = {}
            try:
                lines = _scanned_lines(page, i, dpi, info)
                doc.ocr_pages += 1
                if info.get("capped") and not cap_note:
                    cap_note = (
                        f"第 {i} 页尺寸/分辨率较大，OCR 已按上限 {info['w']}×{info['h']} px"
                        f"（等效 {info['eff_dpi']:.0f} DPI；设定 {dpi} DPI）渲染，以控制耗时。"
                    )
                # 强制 OCR（或有字层的混合页）：保留文本层样式回填，文字仍以 OCR 为准
                if lines:
                    try:
                        tlines = _text_layer_lines(page, i)
                        if tlines and _merge_text_layer_styles(lines, tlines) > 0:
                            style_pages += 1
                    except Exception:
                        pass
            except OCRTimeout as exc:
                # 单页超时：判定引擎挂起，后续页不再调用 OCR，避免逐页重复等待超时
                ocr_broken = True
                doc.ocr_timeout = True
                timeout_note = (
                    f"OCR 超时/挂起（{exc}）：自第 {i} 页起跳过其余页面的 OCR 并退回文本层"
                    "（扫描件该页及以后将无文字）。可降低 OCR DPI 或拆分文件后重试。"
                )
                lines = _text_layer_lines(page, i)
            if not lines and not ocr_broken:  # OCR 失败时保留可能存在的少数字层
                lines = _text_layer_lines(page, i)
        else:
            lines = _text_layer_lines(page, i)
        doc.lines.extend(lines)

    _notify(progress, pdf.page_count, pdf.page_count, "OCR 完成")
    doc.used_ocr = need_ocr and doc.ocr_pages > 0
    doc.kind = "scanned" if need_ocr else "text"
    doc.forced_ocr = bool(forced_style and doc.ocr_pages > 0)
    doc.ocr_style_pages = style_pages
    if need_ocr:
        _mode_txt = "强制 OCR" if doc.forced_ocr else "扫描件"
        if timeout_note:
            doc.notes.append(
                f"判定为{_mode_txt}（平均每页 {chars_per_page:.0f} 字符），OCR 因超时中止"
                f"（完成 {doc.ocr_pages}/{pdf.page_count} 页）。"
            )
        elif doc.forced_ocr:
            _sty = (f"，并用原文本层按位置回填加粗/底纹/字号样式（{style_pages} 页）用于“显著提示”类检查"
                    if style_pages else "；原文本层样式未能回填，“免责条款是否加粗提示”类检查将转为人工确认")
            doc.notes.append(
                f"已按强制 OCR 模式逐页识别（{dpi} DPI，{doc.ocr_pages}/{pdf.page_count} 页）；"
                f"文字以 OCR 结果为准{_sty}。"
            )
        else:
            doc.notes.append(
                f"判定为扫描件（平均每页 {chars_per_page:.0f} 字符），已按 {dpi} DPI 本地 OCR，"
                f"{doc.ocr_pages}/{pdf.page_count} 页。扫描件无法读取字体格式，"
                "“免责条款是否加粗提示”类检查将转为人工确认。"
            )
    if cap_note:
        doc.notes.append(cap_note)
    if timeout_note:
        doc.notes.append(timeout_note)
    # 批注版置顶的“预审批注摘要”页不是合同原文：剥离，避免旧结论污染本次审查
    summ = detect_summary_pages(pdf)
    if summ:
        sset = set(summ)
        doc.lines = [l for l in doc.lines if l.page not in sset]
        doc.summary_pages = summ
        doc.notes.append(
            "检测到批注版置顶摘要页（" + "、".join(f"第{p}页" for p in summ)
            + "）并已剥离：摘要为系统追加、不属于合同原文，不参与审查与原文锚定；请尽量上传原件。"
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
