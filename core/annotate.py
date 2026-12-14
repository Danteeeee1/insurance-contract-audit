"""在原 PDF 上批注：**不改原件**，另存一份「批注版」副本。

设计要点
--------
1. 只用 PDF 标准注释（Square / Text），不往页面上绘制文字，因此：
   - 原文与排版完全不动，可用阅读器的「注释」面板逐条查看、逐条删除；
   - 扫描件同样适用（注释与字层无关）。
2. 只描边、不填充 —— 实测带填充色会遮住被审查的条款原文。
3. 每条意见带原文锚点（页码 + 坐标框），缺失类意见挂在该页页边，不假装有原文。
4. 末尾追加「批注摘要」页，并写入 PDF 目录，便于按图索骥。
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

try:  # PyMuPDF 2.x 推荐 import pymupdf
    import pymupdf as fitz
except Exception:  # pragma: no cover
    import fitz  # type: ignore

from .engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW, Finding

# 风险等级配色（与界面、报告同一套语义：红→红、高→橙、中→黄、提示→蓝）
LEVEL_COLOR = {
    "红线": (0.85, 0.12, 0.13),
    "高": (0.93, 0.45, 0.05),
    "中": (0.82, 0.60, 0.02),
    "提示": (0.20, 0.45, 0.75),
}
MUTED = (0.42, 0.46, 0.51)

# 默认批注哪些结论：通过项不批注，避免整页全是框
DEFAULT_STATUSES = (ST_FAIL, ST_MISSING, ST_REVIEW)

# 状态 → (线宽, 虚线样式)
STYLE = {
    ST_FAIL: (1.6, None),
    ST_MISSING: (1.3, [4, 2]),
    ST_REVIEW: (1.1, [2, 2]),
    ST_PASS: (1.0, None),
}

FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}


def _font() -> Optional[str]:
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def note_text(f: Finding, max_basis: int = 2) -> str:
    """便签里显示的批注正文（阅读器注释面板中可见）。"""
    L = [f"[{f.level}] {f.status} · {f.cid}"]
    L.append(f"审查要点：{f.title}")
    if f.detail:
        L.append(f"问题说明：{f.detail}")
    if f.requirement:
        L.append(f"标准要求：{f.requirement}")
    if f.suggestion:
        L.append(f"修改建议：{f.suggestion}")
    if f.basis:
        L.append("依据：")
        for b in f.basis[:max_basis]:
            flag = "" if b.get("verified") else "（条号待法务复核）"
            L.append(f"  · {b['citation']}{flag}")
    L.append(f"置信度：{f.confidence:.2f} · 方法：{f.method} · 要点包：{f.pack}")
    L.append("—— 机器预审意见，须人工复核，不构成法律意见")
    return "\n".join(L)


def _ensure_pdf(src: str) -> Tuple[str, Optional[str]]:
    """确保拿到一个可批注的 PDF 路径；图片会先转成临时 PDF。"""
    ext = os.path.splitext(src)[1].lower()
    if ext not in IMAGE_EXT:
        return src, None
    pix = fitz.Pixmap(src)
    doc = fitz.open()
    page = doc.new_page(width=pix.width, height=pix.height)
    page.insert_image(page.rect, filename=src)
    tmp = os.path.join(
        os.path.dirname(os.path.abspath(src)),
        f"._ia_annot_{os.getpid()}_{os.path.basename(src)}.pdf",
    )
    doc.save(tmp)
    doc.close()
    return tmp, tmp


def _place(used: Dict[int, List[float]], pno: int, prefer_y: float,
           page_rect, gap: float = 20.0) -> "fitz.Point":
    """在页边为便签图标找位置：尽量贴着锚定行，避免同一页图标叠在一起。"""
    x = page_rect.width - 26
    y = min(max(prefer_y, 24.0), page_rect.height - 30)
    for _ in range(80):
        if all(abs(y - u) >= gap for u in used.get(pno, [])):
            break
        y += gap
        if y > page_rect.height - 30:  # 到底后回到顶部继续找空位
            y = 24.0
    used.setdefault(pno, []).append(y)
    return fitz.Point(x, y)


def _add_box(page, rect: "fitz.Rect", f: Finding) -> bool:
    """给命中行描一个框；返回是否成功。"""
    if rect is None or rect.is_empty or rect.width < 2 or rect.height < 2:
        return False
    r = fitz.Rect(rect)
    r = fitz.Rect(r.x0 - 1.5, r.y0 - 2.0, r.x1 + 1.5, r.y1 + 2.0)
    r &= page.rect  # 越界裁剪，避免出现页面外的注释
    if r.is_empty:
        return False
    color = LEVEL_COLOR.get(f.level, MUTED)
    width, dashes = STYLE.get(f.status, (1.2, None))
    try:
        annot = page.add_rect_annot(r)
        annot.set_colors(stroke=color)      # 只描边：填充会遮住条款原文
        annot.set_border(width=width, dashes=dashes) if dashes else annot.set_border(width=width)
        annot.set_info(
            title=f"[{f.level}] {f.cid}",
            subject=f"{f.status}｜{f.title}",
            content=note_text(f),
        )
        annot.update()
        return True
    except Exception:
        return False


def _add_note(page, point: "fitz.Point", f: Finding) -> bool:
    """页边便签（扫描件同样可用，不依赖字层）。"""
    color = LEVEL_COLOR.get(f.level, MUTED)
    icon = {"不合规": "Comment", "疑似缺失": "Help", "需人工确认": "Note"}.get(f.status, "Note")
    try:
        annot = page.add_text_annot(point, note_text(f), icon=icon)
        annot.set_colors(stroke=color)
        annot.set_info(title=f"[{f.level}] {f.cid}", subject=f"{f.status}｜{f.title}",
                       content=note_text(f))
        annot.update()
        return True
    except Exception:
        return False


def _wrap(font: "fitz.Font", text: str, size: float, max_w: float) -> List[str]:
    """按字体真实宽度断行（中文逐字可断，ASCII 单词尽量不拆）。"""
    out: List[str] = []
    cur = ""
    for ch in text:
        cand = cur + ch
        if font.text_length(cand, size) <= max_w or not cur:
            cur = cand
            continue
        cut = len(cur)
        if cur[cut - 1].isascii() and cur[cut - 1].isalnum():
            sp = cur.rfind(" ")
            if sp > 0 and cut - sp <= 16:
                cut = sp
        out.append(cur[:cut])
        cur = cur[cut:].lstrip() + ch
    if cur:
        out.append(cur)
    return out or [""]


def _summary_pages(doc, findings: List[Finding], summary: Dict[str, int],
                   meta: Dict[str, str], page_of: Dict[str, int],
                   no_anchor: Optional[set] = None) -> int:
    no_anchor = no_anchor or set()
    """在末尾追加摘要页（不插在开头，避免打乱与意见书一致的页码）。"""
    font_path = _font()
    font = fitz.Font(fontfile=font_path) if font_path else fitz.Font("helv")
    ref = doc[-1].rect if doc.page_count else fitz.Rect(0, 0, 595.28, 841.89)
    W, H = ref.width, ref.height
    M = 56.0
    max_w = W - 2 * M

    NAVY, INK, MUTED_T = (0.09, 0.20, 0.36), (0.15, 0.18, 0.22), (0.42, 0.46, 0.51)
    blocks: List[Tuple[str, float, tuple, float]] = []

    def add(t: str, size: float = 9.2, color=INK, gap: float = 3.0):
        blocks.append((t, size, color, gap))

    problems = [f for f in findings if f.status in (ST_FAIL, ST_MISSING)]
    problems.sort(key=lambda f: (page_of.get(f.cid, 99), f.level, f.cid))  # 与标题"按页码"一致
    reviews = [f for f in findings if f.status == ST_REVIEW]
    reviews.sort(key=lambda f: (page_of.get(f.cid, 99), f.level, f.cid))

    def loc(f) -> str:
        return "全文" if f.cid in no_anchor else f"P{page_of.get(f.cid, 0)}"

    add("预审批注摘要", 15.0, NAVY, 0.0)
    add(f"文件：{meta.get('filename', '')}", 8.6, MUTED_T, 6)
    add(f"审查时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　　要点包：{meta.get('packs', '')}",
        8.6, MUTED_T, 2)
    add(f"总要点 {summary.get('总要点数', 0)}　·　不合规 {summary.get('不合规', 0)}"
        f"（其中红线 {summary.get('红线不合规', 0)}）　·　疑似缺失 {summary.get('疑似缺失', 0)}"
        f"　·　需人工确认 {summary.get('需人工确认', 0)}　·　通过 {summary.get('通过', 0)}",
        9.2, INK, 8)
    add("读法：红框=红线、橙框=高、黄框=中、蓝框=提示；实线=不合规，虚线=疑似缺失，点线=需人工确认。"
        "页边便签含结论、依据与修改建议，可在阅读器「注释」面板逐条查看。", 8.4, MUTED_T, 3)
    add("本页为系统追加的摘要页，不属于合同原文；原件内容未作任何修改。", 8.4, MUTED_T, 3)

    if problems:
        add("问题清单（按页码）", 10.6, NAVY, 12)
        for f in problems:
            add(f"P{page_of.get(f.cid, 0)}　[{f.level}] {f.status}　{f.cid}　{f.title}", 9.0, INK, 3)
            if f.detail:
                add(f"　　{f.detail}", 8.4, MUTED_T, 1)
    if reviews:
        add("需人工确认（系统不做推断）", 10.6, NAVY, 12)
        for f in reviews:
            add(f"P{page_of.get(f.cid, 0)}　[{f.level}] {f.cid}　{f.title}", 8.8, INK, 2)

    page = doc.new_page(width=W, height=H)
    if font_path:
        page.insert_font(fontname="iaf", fontfile=font_path)
    fname = "iaf" if font_path else "helv"
    y = M
    for text, size, color, gap in blocks:
        y += gap
        for ln in _wrap(font, text, size, max_w):
            if y + size * 1.6 > H - M:
                page = doc.new_page(width=W, height=H)
                if font_path:
                    page.insert_font(fontname="iaf", fontfile=font_path)
                y = M
            page.insert_text((M, y + size), ln, fontsize=size, fontname=fname, color=color)
            y += size * 1.62
    return page.number + 1


def annotate_pdf(src: str, findings: Sequence[Finding], out_path: str = "",
                 statuses: Iterable[str] = DEFAULT_STATUSES, summary: Optional[Dict[str, int]] = None,
                 meta: Optional[Dict[str, str]] = None, max_evidence: int = 3,
                 add_summary: bool = True) -> Dict[str, object]:
    """在原件的副本上逐条批注。

    :param src: 原始 PDF（或图片，会先转 PDF）
    :param out_path: 输出路径；留空则在同目录生成 `原名_批注版.pdf`
    :return: 统计信息字典
    """
    src = os.path.abspath(src)
    pdf_path, tmp = _ensure_pdf(src)
    if not out_path:
        stem = os.path.splitext(os.path.basename(src))[0]
        out_path = os.path.join(os.path.dirname(src), f"{stem}_批注版.pdf")
    out_path = os.path.abspath(out_path)
    if out_path == src:
        raise ValueError("目标路径与原件相同；本功能只输出副本，不修改原件")

    statuses = set(statuses)
    meta = dict(meta or {})
    meta.setdefault("filename", os.path.basename(src))

    doc = fitz.open(pdf_path)
    n_box = n_note = n_skip = 0
    used: Dict[int, List[float]] = {}
    page_of: Dict[str, int] = {}
    no_anchor: set = set()   # 全文未检出（没有原文可锚定），摘要里标「全文」
    n_total_pages = doc.page_count

    for f in sorted(findings, key=lambda x: (x.level, x.cid)):
        if f.status not in statuses:
            continue
        ev = [e for e in (f.evidence or []) if e.get("page")]
        noted = False  # 同一要点只挂一个便签，多个命中位置只画框，避免重复内容刷屏
        if ev:
            for e in ev[:max_evidence]:
                pno = min(max(int(e["page"]), 1), n_total_pages) - 1
                page = doc[pno]
                page_of.setdefault(f.cid, pno + 1)
                ok_box = False
                bbox = e.get("bbox") or []
                if len(bbox) == 4:
                    ok_box = _add_box(page, fitz.Rect(*[float(v) for v in bbox]), f)
                if ok_box:
                    n_box += 1
                if noted:
                    continue
                point = _place(used, pno, float(bbox[1]) if ok_box else 40.0, page.rect)
                if _add_note(page, point, f):
                    n_note += 1
                    noted = True
                else:
                    n_skip += 1
        if not noted:
            # 缺失/无锚点：挂在第 1 页页边，批注里写明"全文未检出"，不假装有原文
            page = doc[0]
            page_of.setdefault(f.cid, 1)
            if not ev:
                no_anchor.add(f.cid)
            point = _place(used, 0, 40.0, page.rect)
            if _add_note(page, point, f):
                n_note += 1
            else:
                n_skip += 1

    if add_summary:
        _summary_pages(doc, list(findings), summary or {}, meta, page_of, no_anchor)

    # 目录：必须在摘要页生成之后写，否则指向不存在的页码会被静默丢弃
    summary_pg = doc.page_count if add_summary else 1
    toc: List[list] = [[1, "预审批注摘要", summary_pg]] if add_summary else []
    for cid, pg in sorted(page_of.items(), key=lambda kv: (kv[1], kv[0])):
        title = next((f"[{x.level}] {cid} {x.title}" for x in findings if x.cid == cid), cid)
        if cid in no_anchor:
            title = "（全文未检出）" + title
        toc.append([2, title[:80], pg])
    if toc:
        try:
            doc.set_toc(toc)
        except Exception:
            pass

    try:
        doc.set_metadata({
            "title": f"{os.path.splitext(os.path.basename(src))[0]}（批注版）",
            "author": "保险合同条款智能预审助手",
            "subject": f"机器预审意见 {n_box} 处批注，须人工复核",
            "keywords": "预审意见,批注,条款合规,机器辅助",
            "producer": "insurance-contract-audit",
        })
    except Exception:
        pass

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    try:
        doc.subset_fonts()   # 摘要页用到的中文字体只保留子集，避免整包嵌入
    except Exception:
        pass
    doc.save(out_path, garbage=3, deflate=True)
    doc.close()
    if tmp and os.path.exists(tmp):
        try:
            os.remove(tmp)
        except OSError:
            pass

    return {
        "out_path": out_path,
        "n_box": n_box,
        "n_note": n_note,
        "n_skip": n_skip,
        "n_finding": len(page_of),
        "pages": sorted(set(page_of.values())),
        "size": os.path.getsize(out_path),
    }


def annotate_bytes(src: str, findings: Sequence[Finding], **kwargs) -> Tuple[bytes, Dict[str, object]]:
    """给界面用：返回 PDF 字节流 + 统计信息。"""
    import tempfile

    fd, tmp_out = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    try:
        stat = annotate_pdf(src, findings, out_path=tmp_out, **kwargs)
        with open(tmp_out, "rb") as fh:
            data = fh.read()
        return data, stat
    finally:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass
