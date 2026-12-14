"""文档载入：把 PDF / 图片统一解析成"带页码与坐标的文本行"。

- 有文本层的 PDF：直接读字层，同时保留字体加粗信息（用于判断免责条款是否
  履行了"足以引起投保人注意的提示"义务，保险法第 17 条）。
- 扫描件 / 纯图片：本地 OCR 识别，坐标保留，字体信息不可得（bold=None）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional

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

    def to_dict(self) -> dict:
        return {
            "page": self.page,
            "text": self.text,
            "bbox": [round(float(v), 1) for v in self.bbox],
            "bold": self.bold,
            "size": self.size,
        }


@dataclass
class Document:
    filename: str
    page_count: int = 0
    kind: str = "text"          # text | scanned | image
    lines: List[Line] = field(default_factory=list)
    page_sizes: List[tuple] = field(default_factory=list)
    ocr_pages: int = 0
    used_ocr: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    def page_text(self, page: int) -> str:
        return "\n".join(l.text for l in self.lines if l.page == page)

    def lines_of_page(self, page: int) -> List[Line]:
        return [l for l in self.lines if l.page == page]


def _is_bold(span: dict) -> bool:
    font = (span.get("font") or "").lower()
    flags = span.get("flags", 0)
    return ("bold" in font) or ("black" in font) or ("heavy" in font) or bool(flags & 16)


def _text_layer_lines(page, pno: int) -> List[Line]:
    out: List[Line] = []
    data = page.get_text("dict")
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
            out.append(
                Line(
                    page=pno,
                    text=text,
                    bbox=tuple(ln.get("bbox", (0, 0, 0, 0))),
                    bold=(bold_chars / total) > 0.6,
                    size=round(float(size), 1),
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
    return doc
