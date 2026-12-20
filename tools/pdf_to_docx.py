# -*- coding: utf-8 -*-
"""PDF → DOCX 转换器（离线，PyMuPDF + python-docx）。

口径（高保真文本行转换）：
- 复用 core.loader.load_document 解析出的文本行（PDF 字层或扫描件 OCR），逐行写入
  1 个 DOCX 段落；目录页行剔除，空行跳过；
- 保留行级加粗（bold，与 PDF 通道同口径）与字号（size），供 DOCX 通道的 highlight
  （显著提示）判定使用；
- 扫描件（平均字符数低于阈值）自动走本地 OCR；--ocr 为强制 OCR（含混排扫描页，带超时/线程保护）；
- 不保留表格网格、图片与绝对坐标（表格按文本行顺序转为段落）；扫描件在 DOCX 中
  加粗信息不可知（全部非加粗），highlight 结果可能与 PDF 通道（转人工）不同。

用法：
  python tools/pdf_to_docx.py 合同.pdf                    # → 合同.docx（同目录）
  python tools/pdf_to_docx.py 合同.pdf -o out/合同.docx
  python tools/pdf_to_docx.py data/samples --out-dir data/samples/pdf2docx --ocr
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections import Counter
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fitz
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

_BOLD_WORDS = ("bold", "black", "heavy")


def _span_bold(span: dict) -> bool:
    font = (span.get("font") or "").lower()
    return any(w in font for w in _BOLD_WORDS) or bool(span.get("flags", 0) & 16)


def _norm_line(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _ocr_blocks(page, dpi: int = 200) -> List[dict]:
    """无文字层页面：OCR 识别并按块/行组织成与 get_text('dict') 同构的结构。"""
    try:
        import numpy as np
        from core.ocr import ocr_image
    except Exception:
        return []
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    scale = 72.0 / dpi
    blocks, cur, cur_y = [], [], None
    for text, box in ocr_image(arr):
        cy = (box[1] + box[3]) / 2 * scale
        if cur and cur_y is not None and abs(cy - cur_y) > 18:
            blocks.append({"type": 0, "bbox": (0, 0, 0, 0), "lines": cur})
            cur = []
        cur.append({"bbox": tuple(v * scale for v in box), "spans": [{
            "text": text, "size": 10.5, "font": "ocr", "flags": 0,
            "bbox": tuple(v * scale for v in box)}]})
        cur_y = cy
    if cur:
        blocks.append({"type": 0, "bbox": (0, 0, 0, 0), "lines": cur})
    return blocks


def _is_page_number(t: str) -> bool:
    s = _norm_line(t)
    return bool(re.fullmatch(r"[-—–]?\d{1,4}[-—–]?|第?\d{1,4}页?(?:共\d{1,4}页)?|Page\d{1,4}(?:of\d{1,4})?", s, re.I))


def _collect_pages(pdf, ocr: bool = False) -> List[Tuple[float, List[dict]]]:
    pages = []
    for page in pdf:
        height = float(page.rect.height) or 1.0
        txt = page.get_text("text") or ""
        if len(re.sub(r"\s+", "", txt)) >= 20:
            dd = page.get_text("dict")
            blocks = [b for b in dd.get("blocks", []) if b.get("type") == 0 and b.get("lines")]
        elif ocr:
            blocks = _ocr_blocks(page)
        else:
            blocks = []
        pages.append((height, blocks))
    return pages


def _drop_headers_footers(pages: List[Tuple[float, List[dict]]]) -> List[Tuple[float, List[dict]]]:
    """剔除在 ≥50% 页面（至少 2 页）同一位置区域重复出现的页眉/页脚行。"""
    if len(pages) < 2:
        return pages
    counts: Counter = Counter()
    for height, blocks in pages:
        seen = set()
        for b in blocks:
            y0, y1 = (b.get("bbox") or (0, 0, 0, 0))[1], (b.get("bbox") or (0, 0, 0, 0))[3]
            if y0 > height * 0.90 or y1 < height * 0.08:
                t = _norm_line("".join(s.get("text", "") for l in b.get("lines", []) for s in l.get("spans", [])))
                if t and t not in seen:
                    seen.add(t)
                    counts[(t, "top" if y1 < height * 0.08 else "bottom")] += 1
    thr = max(2, int(len(pages) * 0.5 + 0.999))
    repeated = {k for k, v in counts.items() if v >= thr}
    out = []
    for height, blocks in pages:
        keep = []
        for b in blocks:
            y0, y1 = (b.get("bbox") or (0, 0, 0, 0))[1], (b.get("bbox") or (0, 0, 0, 0))[3]
            t = _norm_line("".join(s.get("text", "") for l in b.get("lines", []) for s in l.get("spans", [])))
            zone = "top" if y1 < height * 0.08 else ("bottom" if y0 > height * 0.90 else "")
            if zone and (t, zone) in repeated:
                continue
            if _is_page_number(t):
                continue
            keep.append(b)
        out.append((height, keep))
    return out


def _set_default_style(doc: Document):
    st = doc.styles["Normal"]
    st.font.name = "宋体"
    st.font.size = Pt(10.5)
    rpr = st.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        from docx.oxml import OxmlElement
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), "宋体")


def convert_pdf(src: str, out_path: Optional[str] = None, force_ocr: bool = False, dpi: int = 200) -> Dict[str, object]:
    """高保真文本行转换：以 core.loader 解析出的文本行为准（含字号/加粗/目录页标记），
    逐行写入 DOCX 段落（剔除目录页行与空行）；不保留表格网格、图片与绝对坐标。

    采用文本行口径而非重新抽取文本块，目的是让 DOCX 通道拿到与 PDF 通道逐行同文、
    同行级加粗/字号的输入，便于对比两个通道的解析/锚点/判定差异。
    """
    t0 = time.time()
    from core.loader import load_document

    src = os.path.abspath(src)
    if out_path is None:
        out_path = os.path.splitext(src)[0] + ".docx"
    out_path = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    doc_pdf = load_document(src, dpi=dpi, force_ocr=force_ocr)
    doc = Document()
    _set_default_style(doc)
    n_para = n_chars = n_bold = n_toc = 0
    for l in doc_pdf.lines:
        txt = l.text or ""
        if not txt.strip():
            continue
        if getattr(l, "is_toc", False):
            n_toc += 1
            continue
        p = doc.add_paragraph()
        pf = p.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.line_spacing = 1.0
        r = p.add_run(txt)
        if l.size:
            r.font.size = Pt(float(l.size))
        if l.bold:
            r.bold = True
            n_bold += 1
        n_para += 1
        n_chars += len(re.sub(r"\s+", "", txt))

    doc.core_properties.title = os.path.basename(src)
    doc.save(out_path)
    return {"src": src, "out": out_path, "pages": doc_pdf.page_count, "paragraphs": n_para,
            "chars": n_chars, "bold_paragraphs": n_bold, "toc_lines_dropped": n_toc,
            "ocr_pages": doc_pdf.ocr_pages, "elapsed": round(time.time() - t0, 2)}


def convert_tree(src_dir: str, out_dir: str, ocr: bool = False) -> List[Dict[str, object]]:
    res = []
    for root, _, files in os.walk(src_dir):
        if os.path.abspath(root).startswith(os.path.abspath(out_dir)):
            continue
        for fn in sorted(files):
            if not fn.lower().endswith(".pdf"):
                continue
            src = os.path.join(root, fn)
            rel = os.path.relpath(src, src_dir)
            dst = os.path.join(out_dir, os.path.splitext(rel)[0] + ".docx")
            try:
                res.append(convert_pdf(src, dst, force_ocr=ocr))
            except Exception as exc:
                res.append({"src": src, "out": dst, "error": f"{type(exc).__name__}: {exc}"})
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="PDF → DOCX（离线文本块还原，保留加粗/字号）")
    ap.add_argument("src", help="PDF 文件或目录")
    ap.add_argument("-o", "--out", default="", help="单文件输出 .docx 路径")
    ap.add_argument("--out-dir", default="", help="目录批处理输出目录（保持相对结构）")
    ap.add_argument("--ocr", action="store_true", help="强制全部页面 OCR（默认仅扫描件自动 OCR）")
    args = ap.parse_args()
    if os.path.isdir(args.src):
        out_dir = args.out_dir or os.path.join(args.src, "pdf2docx")
        res = convert_tree(args.src, out_dir, ocr=args.ocr)
        ok = sum(1 for r in res if "error" not in r)
        for r in res:
            if "error" in r:
                print(f"[失败] {r['src']}: {r['error']}")
        print(f"转换完成：{ok}/{len(res)} 份 → {os.path.abspath(out_dir)}")
        return 0 if ok == len(res) else 1
    if not os.path.isfile(args.src):
        print("文件不存在：", args.src); return 2
    r = convert_pdf(args.src, args.out or None, force_ocr=args.ocr)
    print(f"[转换] {os.path.basename(r['src'])} → {r['out']} | 页数 {r['pages']} | 段落 {r['paragraphs']}"
          f" | 字符 {r['chars']} | 加粗段 {r['bold_paragraphs']} | {r['elapsed']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
