"""在原 PDF 上批注：**不改原件**，另存一份「批注版」副本。

设计要点
--------
1. 只用 PDF 标准注释（Square / Text），不往页面上绘制文字，因此：
   - 原文与排版完全不动，可用阅读器的「注释」面板逐条查看、逐条删除；
   - 扫描件同样适用（注释与字层无关）。
2. 只描边、不填充 —— 实测带填充色会遮住被审查的条款原文。
3. 每条意见带原文锚点（页码 + 坐标框）：不合规/疑似缺失框出命中行；
   需人工确认与缺失项也会框出“最相关条款原文”（点划线/点线区分），
   只有全文完全找不到相关表述时才不画框、在页边便签里写明“全文未检出”。
4. **预审批注摘要放在批注版最前面**（摘要在前、原件在后，PDF 书签页码按批注版换算），
   打开文件先看到结论清单，再翻到原件核对框选处。
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

try:  # PyMuPDF 2.x 推荐 import pymupdf
    import pymupdf as fitz
except Exception:  # pragma: no cover
    import fitz  # type: ignore

from .engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW, Finding
from .loader import detect_summary_pages, detect_toc_pages

_TMP_NAME_PREFIX = re.compile(r"^ia_\d+_")


def _has_annotations(doc) -> bool:
    """PDF 是否已有注释对象（忽略表单控件/链接；Square/Text/Highlight 等均视为已批注）。"""
    for page in doc:
        try:
            annots = list(page.annots() or [])
        except Exception:
            continue
        for a in annots:
            try:
                kind = a.type[1]
            except Exception:
                kind = ""
            if kind not in ("Widget", "Link"):
                return True
    return False


def _clean_display_name(name: str) -> str:
    """摘要页显示的文件名去掉上传临时前缀（ia_1797..._）。"""
    base = os.path.basename(str(name or ""))
    return _TMP_NAME_PREFIX.sub("", base)

# 风险等级配色（与界面、报告同一套语义：红→红、高→橙、中→黄、提示→蓝）
LEVEL_COLOR = {
    "红线": (0.85, 0.12, 0.13),
    "高": (0.93, 0.45, 0.05),
    "中": (0.82, 0.60, 0.02),
    "提示": (0.20, 0.45, 0.75),
}
MUTED = (0.42, 0.46, 0.51)

# 默认批注哪些结论：通过项不批注；纯离线时“需人工确认”不框选（仅进摘要清单），避免满页框都是待定项
DEFAULT_STATUSES = (ST_FAIL, ST_MISSING)

# 状态 → (线宽, 虚线样式)
STYLE = {
    ST_FAIL: (1.6, None),            # 实线
    ST_MISSING: (1.3, [4, 2]),       # 虚线
    ST_REVIEW: (1.15, [2, 2]),       # 点线
    ST_PASS: (1.0, None),
}
RELATED_DASHES = [5, 2, 1.2, 2]      # 相关条款（人工核对锚点）：点划线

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


def note_text(f: Finding, max_basis: int = 2, related: bool = False,
              no_anchor: bool = False) -> str:
    """便签里显示的批注正文（阅读器注释面板中可见）。"""
    L = [f"[{f.level}] {f.status} · {f.cid}"]
    if related:
        L.append("锚点说明：框选的是与本要点最相关的条款原文，供人工核对；不代表系统已认定此处违规。")
    elif no_anchor:
        L.append("锚点说明：全文未定位到相关条款原文，请通读原件人工确认。")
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
    L.append(
        f"置信度：{f.confidence:.2f} · 方法：{f.method}"
        f"{' · 大模型参与' if f.llm_assisted else ''} · 要点包：{f.pack}"
    )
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


_ICON_W = 16.0   # 便签图标宽度（pt）
_ICON_H = 16.0


def _page_words(page, cache: Dict[int, List[tuple]]) -> List[tuple]:
    """按页缓存文字词框，用于把便签放到“不遮原文、紧贴原文”的位置。"""
    try:
        key = page.xref
    except Exception:
        key = id(page)
    if key not in cache:
        try:
            cache[key] = [w for w in page.get_text("words") if len(w) >= 4]
        except Exception:
            cache[key] = []
    return cache[key]


def _note_x(page, words: List[tuple], box_x1: float, y: float) -> float:
    """给定图标顶部 y，返回紧贴原文右侧且不压字的 x（图标落在该行文字右边的空白处）。"""
    y0, y1 = y + 1.0, y + _ICON_H - 2.0
    right = 0.0
    for w in words:
        wx0, wy0, wx1, wy1 = float(w[0]), float(w[1]), float(w[2]), float(w[3])
        if wy1 > y0 and wy0 < y1 and wx1 > right:
            right = wx1
    gap = 4.0
    x = max(float(box_x1) + gap, right + gap)
    # 图标完整留在页面内（右边至少留 3pt）
    return min(max(x, 2.0), page.rect.width - _ICON_W - 3.0)


def _place(used: Dict[int, List[tuple]], pno: int, prefer_y: float,
           page_rect, page=None, words: Optional[List[tuple]] = None,
           box_x1: float = 0.0) -> "fitz.Point":
    """为便签图标找位置：优先贴住锚定原文行右侧、与该行同高；
    同页拥挤时先在上下 ±1 行（≤22pt）内找最近空位，仍无位再逐步外扩，
    每个候选位置都按该行文字避让，保证图标不盖住原文。"""
    y_min, y_max = 18.0, page_rect.height - _ICON_H - 10.0
    base = min(max(prefer_y - 2.0, y_min), y_max)
    step = _ICON_H + 2.0
    words = words or []
    occ = used.setdefault(pno, [])
    chosen = None

    def free(x: float, y: float) -> bool:
        return all(abs(x - ux) >= _ICON_W + 1.0 or abs(y - uy) >= step for ux, uy in occ)

    def px(y: float, dx: int = 0) -> float:
        x = _note_x(page, words, box_x1, y) if page is not None else max(
            box_x1 + 4.0, page_rect.width - _ICON_W - 14.0)
        return min(x + dx * (_ICON_W + 2.0), page_rect.width - _ICON_W - 3.0)

    # 先找同高 / 上下 1 行（离框 ≤22pt），必要时在右侧再加一列图标
    for dy in (0.0, step, -step):
        y = base + dy
        if not (y_min <= y <= y_max):
            continue
        for dx in (0, 1, 2):
            x = px(y, dx)
            if free(x, y):
                chosen = (x, y)
                break
        if chosen is not None:
            break
    # 仍无位（同页极拥挤）：退回上下逐步外扩，保证不叠压
    if chosen is None:
        for k in range(2, 60):
            for y in (base + k * step, base - k * step):
                if not (y_min <= y <= y_max):
                    continue
                x = px(y)
                if free(x, y):
                    chosen = (x, y)
                    break
            if chosen is not None:
                break
    if chosen is None:
        chosen = (px(base), base)
    occ.append(chosen)
    return fitz.Point(chosen[0], chosen[1])


def _add_box(page, rect: "fitz.Rect", f: Finding, related: bool = False) -> bool:
    """给命中行（或最相关条款行）描一个框；返回是否成功。"""
    if rect is None or rect.is_empty or rect.width < 2 or rect.height < 2:
        return False
    r = fitz.Rect(rect)
    r = fitz.Rect(r.x0 - 1.5, r.y0 - 2.0, r.x1 + 1.5, r.y1 + 2.0)
    r &= page.rect  # 越界裁剪，避免出现页面外的注释
    if r.is_empty:
        return False
    color = LEVEL_COLOR.get(f.level, MUTED)
    width, dashes = STYLE.get(f.status, (1.2, None))
    if related:
        width, dashes = 1.1, RELATED_DASHES
    subject = ("相关条款｜" if related else "") + f"{f.status}｜{f.title}"
    try:
        annot = page.add_rect_annot(r)
        annot.set_colors(stroke=color)      # 只描边：填充会遮住条款原文
        annot.set_border(width=width, dashes=dashes) if dashes else annot.set_border(width=width)
        annot.set_info(
            title=f"[{f.level}] {f.cid}{'·相关' if related else ''}",
            subject=subject[:180],
            content=note_text(f, related=related),
        )
        annot.update()
        return True
    except Exception:
        return False


def _add_note(page, point: "fitz.Point", f: Finding, related: bool = False,
              no_anchor: bool = False) -> bool:
    """页边便签（扫描件同样可用，不依赖字层）。"""
    color = LEVEL_COLOR.get(f.level, MUTED)
    icon = {"不合规": "Comment", "疑似缺失": "Help", "需人工确认": "Note"}.get(f.status, "Note")
    subject = ("相关条款｜" if related else "") + f"{f.status}｜{f.title}"
    try:
        annot = page.add_text_annot(point, note_text(f, related=related, no_anchor=no_anchor), icon=icon)
        annot.set_colors(stroke=color)
        annot.set_info(title=f"[{f.level}] {f.cid}{'·相关' if related else ''}",
                       subject=subject[:180],
                       content=note_text(f, related=related, no_anchor=no_anchor))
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


def _build_summary(ref_rect, findings: List[Finding], summary: Dict[str, int],
                   meta: Dict[str, str], page_of: Dict[str, int],
                   no_anchor: Optional[set] = None) -> Tuple["fitz.Document", Dict[str, int]]:
    """生成独立的摘要文档（随后整段插入到批注版最前面）。"""
    no_anchor = no_anchor or set()
    font_path = _font()
    font = fitz.Font(fontfile=font_path) if font_path else fitz.Font("helv")
    fname = "iaf" if font_path else "helv"
    W, H = ref_rect.width, ref_rect.height
    M = 56.0
    max_w = W - 2 * M

    NAVY, INK, MUTED_T = (0.09, 0.20, 0.36), (0.15, 0.18, 0.22), (0.42, 0.46, 0.51)
    blocks: List[Tuple[str, float, tuple, float, str, str]] = []

    def add(t: str, size: float = 9.2, color=INK, gap: float = 3.0, section: str = "",
            cid: str = ""):
        blocks.append((t, size, color, gap, section, cid))

    problems = [f for f in findings if f.status in (ST_FAIL, ST_MISSING)]
    problems.sort(key=lambda f: (page_of.get(f.cid, 999), f.level, f.cid))
    reviews = [f for f in findings if f.status == ST_REVIEW]
    reviews.sort(key=lambda f: (page_of.get(f.cid, 999), f.level, f.cid))

    def loc(f) -> str:
        if f.cid in no_anchor:
            return "全文"
        pg = page_of.get(f.cid, 0)
        return f"原件P{pg}" if pg else "全文"

    add("预审批注摘要", 15.0, NAVY, 0.0)
    add(f"文件：{_clean_display_name(meta.get('filename', ''))}", 8.6, MUTED_T, 6)
    add(f"审查时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　　要点包：{meta.get('packs', '')}"
        f"　　审查方式：{'规则引擎 + 大模型语义辅助' if meta.get('use_llm') == '是' else '纯离线规则'}",
        8.6, MUTED_T, 2)
    add(f"总要点 {summary.get('总要点数', 0)}　·　不合规 {summary.get('不合规', 0)}"
        f"（其中红线 {summary.get('红线不合规', 0)}）　·　疑似缺失 {summary.get('疑似缺失', 0)}"
        f"　·　需人工确认 {summary.get('需人工确认', 0)}　·　通过 {summary.get('通过', 0)}",
        9.2, INK, 8)
    add("读法：红框=红线、橙框=高、黄框=中、蓝框=提示；实线=命中违规，虚线=疑似缺失，"
        "点线=需人工确认；点划线框=系统定位的“最相关条款原文”（供人工核对，不代表已认定违规）。"
        "页边便签含结论、依据与修改建议，可在阅读器「注释」面板逐条查看。", 8.4, MUTED_T, 3)
    add("本摘要位于批注版最前，原件从摘要页之后开始；下列页码均为原件页码，PDF 书签已换算为批注版页码。"
        "摘要页为系统追加，不属于合同原文；原件内容未作任何修改。", 8.4, MUTED_T, 3)

    if problems:
        add("问题清单（按原件页码）", 10.6, NAVY, 12, "问题清单")
        for f in problems:
            tag = "（相关条款）" if f.anchor_kind == "related" else ""
            add(f"{loc(f)}　[{f.level}] {f.status}　{f.cid}　{f.title}{tag}", 9.0, INK, 3,
                cid=f.cid)
            if f.detail:
                add(f"　　{f.detail}", 8.4, MUTED_T, 1)
    if reviews:
        add("需人工确认（系统不做推断；已在原文框出最相关条款）", 10.6, NAVY, 12, "需人工确认")
        for f in reviews:
            tag = "" if f.cid in no_anchor else "　（已标原文）"
            add(f"{loc(f)}　[{f.level}] {f.cid}　{f.title}{tag}", 8.8, INK, 2,
                cid=f.cid)
            if f.detail:
                add(f"　　{f.detail}", 8.2, MUTED_T, 1)

    sdoc = fitz.open()
    page = sdoc.new_page(width=W, height=H)
    if font_path:
        page.insert_font(fontname="iaf", fontfile=font_path)
    y = M
    sec_pages: Dict[str, int] = {}
    entry_pos: Dict[str, Tuple[int, float]] = {}   # cid -> (摘要文档内页索引, 条目首行顶部 y)
    for text, size, color, gap, section, cid in blocks:
        if section and section not in sec_pages:
            sec_pages[section] = page.number + 1
        y += gap
        for ln in _wrap(font, text, size, max_w):
            if y + size * 1.6 > H - M:
                page = sdoc.new_page(width=W, height=H)
                if font_path:
                    page.insert_font(fontname="iaf", fontfile=font_path)
                y = M
            if cid and cid not in entry_pos:
                entry_pos[cid] = (page.number, y)
            page.insert_text((M, y + size), ln, fontsize=size, fontname=fname, color=color)
            y += size * 1.62
    # 每页摘要页加页脚标识：即使被单独打印/再次上传也能识别为系统追加页
    for pg in sdoc:
        try:
            pg.insert_text((M, H - 24), "预审批注摘要（系统追加页，不属于合同原文）",
                           fontsize=7.5, fontname=fname, color=MUTED_T)
        except Exception:
            pass
    return sdoc, sec_pages, entry_pos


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
    orig_stem = os.path.splitext(os.path.basename(src))[0]
    if "_批注版" in orig_stem:
        raise ValueError("输入文件是批注版（文件名含“_批注版”）；请上传合同原件，批注版不能再次批注。")
    pdf_path, tmp = _ensure_pdf(src)
    if not out_path:
        out_path = os.path.join(os.path.dirname(src), f"{orig_stem}_批注版.pdf")
    out_path = os.path.abspath(out_path)
    if out_path == src:
        raise ValueError("目标路径与原件相同；本功能只输出副本，不修改原件")

    statuses = set(statuses)
    meta = dict(meta or {})
    meta.setdefault("filename", os.path.basename(src))

    doc = fitz.open(pdf_path)
    # 防二次批注：已含系统摘要页或已有注释对象的 PDF 一律拒绝（避免重复批注、旧摘要污染结论）
    if detect_summary_pages(doc) or _has_annotations(doc):
        doc.close()
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise ValueError("输入文件已有批注或为系统生成的批注版（含“预审批注摘要”或已有注释对象）；"
                         "请上传合同原件，批注版不能再次批注。")
    ref_rect = doc[0].rect if doc.page_count else fitz.Rect(0, 0, 595.28, 841.89)
    n_box = n_note = n_skip = 0
    used: Dict[int, List[tuple]] = {}     # 原件页：已放置的便签图标 (x, y)
    words_cache: Dict[int, List[tuple]] = {}
    page_of: Dict[str, int] = {}
    no_anchor: set = set()     # 全文未定位到相关条款
    anchored: set = set()      # 至少框出一处原文
    related_cids: set = set()  # 框出的是“最相关条款”而非直接命中
    n_total_pages = doc.page_count

    # 目录页兜底：证据万一落在目录页（索引文字），不画框、不挂便签，改挂正文首页
    toc_pages: set = set()
    try:
        probe_lines = []
        for pg in doc:
            probe_lines.extend((pg.number + 1, t) for t in pg.get_text("text").splitlines())
        toc_pages = set(detect_toc_pages(probe_lines))
    except Exception:
        toc_pages = set()
    body_index = next((i for i in range(n_total_pages) if (i + 1) not in toc_pages), 0)

    pending_unanchor: List[Finding] = []   # 全文未定位：便签改挂到置顶摘要对应条目旁
    for f in sorted(findings, key=lambda x: (x.level, x.cid)):
        if f.status not in statuses:
            continue
        ev = [e for e in (f.evidence or [])
              if e.get("page") and int(e["page"]) not in toc_pages]
        first_box = None   # (pno, page, bbox_top, bbox_x1, related)；同一要点只挂一个便签
        for e in ev[:max_evidence]:
            pno = min(max(int(e["page"]), 1), n_total_pages) - 1
            page = doc[pno]
            page_of.setdefault(f.cid, pno + 1)
            rel = bool(e.get("related")) or (
                f.anchor_kind == "related" and f.status != ST_FAIL)
            bbox = e.get("bbox") or []
            ok_box = False
            if len(bbox) == 4:
                ok_box = _add_box(page, fitz.Rect(*[float(v) for v in bbox]), f, related=rel)
            if ok_box:
                n_box += 1
                anchored.add(f.cid)
                if rel:
                    related_cids.add(f.cid)
                if first_box is None:
                    first_box = (pno, page, float(bbox[1]), float(bbox[2]), rel)
        if first_box is not None:
            # 便签贴在它自己那个框的右侧、同高（不遮原文；重叠时就近找空位）
            pno, page, by, bx1, rel = first_box
            point = _place(used, pno, by, page.rect, page=page,
                           words=_page_words(page, words_cache), box_x1=bx1)
            if _add_note(page, point, f, related=rel):
                n_note += 1
            else:
                n_skip += 1
        else:
            # 全文未定位到相关条款：原文没有可贴的框，便签挂到置顶摘要中该条目的右边
            page_of.setdefault(f.cid, body_index + 1)
            no_anchor.add(f.cid)
            pending_unanchor.append(f)

    # ---- 预审批注摘要：生成后整段插到最前面（原件页码整体顺延 shift）
    shift = 0
    sec_pages: Dict[str, int] = {}
    entry_pos: Dict[str, Tuple[int, float]] = {}
    no_anchor_toc: Dict[str, int] = {}
    if add_summary:
        sdoc, sec_pages, entry_pos = _build_summary(ref_rect, list(findings), summary or {},
                                                   meta, page_of, no_anchor)
        shift = sdoc.page_count
        doc.insert_pdf(sdoc, start_at=0)
        sdoc.close()
        sum_used: Dict[int, List[tuple]] = {}
        for f in pending_unanchor:
            pos = entry_pos.get(f.cid)
            if pos is not None:
                ep, ey = pos
                page = doc[ep]          # 摘要页插在最前，页索引不变
                point = _place(sum_used, ep, ey, page.rect, page=page,
                               words=_page_words(page, words_cache), box_x1=0.0)
                if _add_note(page, point, f, no_anchor=True):
                    n_note += 1
                    no_anchor_toc[f.cid] = ep + 1
                else:
                    n_skip += 1
            else:
                # 未进入摘要清单（如“通过”项被要求批注且无证据）：退到原件正文首页页边
                fb = body_index + shift
                page = doc[fb]
                point = _place(sum_used, -fb, 40.0, page.rect, page=page,
                               words=_page_words(page, words_cache), box_x1=0.0)
                if _add_note(page, point, f, no_anchor=True):
                    n_note += 1
                else:
                    n_skip += 1
    else:
        # 不生成摘要时退回原件正文首页页边
        for f in pending_unanchor:
            page = doc[body_index]
            point = _place(used, body_index, 40.0, page.rect, page=page,
                           words=_page_words(page, words_cache), box_x1=0.0)
            if _add_note(page, point, f, no_anchor=True):
                n_note += 1
            else:
                n_skip += 1

    # 目录：必须在摘要插入之后写，页码按批注版实际页码（原件页码 + shift；全文未定位跳摘要条目）
    toc: List[list] = []
    if add_summary:
        toc.append([1, "预审批注摘要", 1])
        for name, pno in sec_pages.items():
            toc.append([2, name, pno])
    for cid, pg in sorted(page_of.items(), key=lambda kv: (kv[1], kv[0])):
        title = next((f"[{x.level}] {cid} {x.title}" for x in findings if x.cid == cid), cid)
        target = pg + shift
        if cid in no_anchor:
            title = "（全文未定位）" + title
            target = no_anchor_toc.get(cid, target)
        elif cid in related_cids:
            title = "（相关条款）" + title
        toc.append([2, title[:80], target])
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

    review_ids = [f.cid for f in findings if f.status == ST_REVIEW]
    missing_ids = [f.cid for f in findings if f.status == ST_MISSING]
    return {
        "out_path": out_path,
        "n_box": n_box,
        "n_note": n_note,
        "n_skip": n_skip,
        "n_finding": len(page_of),
        "pages": sorted(set(page_of.values())),        # 原件页码
        "summary_pages": shift,                        # 置顶摘要页数
        "body_offset": shift,                          # 原件第 1 页在批注版中的页码 = shift+1
        "unanchored": sorted(no_anchor),
        "anchored_review": sum(1 for c in review_ids if c in anchored),
        "total_review": len(review_ids),
        "anchored_missing": sum(1 for c in missing_ids if c in anchored),
        "total_missing": len(missing_ids),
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
