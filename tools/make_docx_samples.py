# -*- coding: utf-8 -*-
"""T0' 合成样例工厂：确定性生成 6 份 DOCX 与 manifest（带真值）。

用法：
    python tools/make_docx_samples.py             # 生成 6 份 DOCX + data/samples/step4/manifest.yaml
    python tools/make_docx_samples.py --check     # 不写文件：核对已有 DOCX 摘要/基线与 manifest 一致
    python tools/make_docx_samples.py --show      # 打印每份样例的无模型基线明细（规则侧状态）

产物：
    data/samples/step4/docx/S4-01_一手住房贷款合同_公开底本转制.docx
    data/samples/step4/docx/S4-02_个人借款合同_已知问题版.docx
    data/samples/step4/docx/S4-03_个人借款合同_修复版.docx
    data/samples/step4/docx/S4-04_变体_表格与自动编号.docx
    data/samples/step4/docx/S4-05_变体_缺条款.docx
    data/samples/step4/docx/S4-06_变体_超长条款.docx
    data/samples/step4/manifest.yaml

约定（《第四步工程MVP推进方案 v1.1》§2.2–2.3）：
  - 同一脚本重复运行产物一致：不引入随机数、不读取当前时间；zip 条目时间戳与 core props 固定；
  - S4-01 为公开文本原样转制（保留标题与出处说明、不改条款）；
  - S4-02 起一律署名“示例银行股份有限公司”+ 虚构当事人，首页声明“合成测试样例 · 非真实合同”；
  - expected.rule 不手填：生成本脚本时用“无模型基线”（规则方法 + use_llm=False）实跑后写入；
    expected.llm 仅列开模型时的观察项，不设硬门槛；
  - DOCX 回读（core/loader_docx.py 属 T1，本脚本内置一个最小回读用于基线）：
    段落顺序 + 表格单元格段落 + numbering.xml 自动编号还原。
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import re
import sys
import zipfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import yaml  # noqa: E402
import pymupdf as fitz  # noqa: E402
from docx import Document as DocxDocument  # noqa: E402
from docx.enum.table import WD_TABLE_ALIGNMENT  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.oxml import parse_xml  # noqa: E402
from docx.oxml.ns import nsdecls, qn  # noqa: E402
from docx.shared import Cm, Pt, RGBColor  # noqa: E402
from docx.table import Table  # noqa: E402
from docx.text.paragraph import Paragraph  # noqa: E402

from core.clause import cn2int, parse_clauses  # noqa: E402
from core.classify import classify_document, resolve_packs  # noqa: E402
from core.engine import ST_FAIL, ST_MISSING, run_audit, summarize  # noqa: E402
from core.loader import Document as LoaderDocument, Line  # noqa: E402
from core.registry import PACK_DIR, load_checkpoints, load_regulations  # noqa: E402

# --------------------------------------------------------------------------- 路径与常量
PUB_DIR = os.path.join(ROOT, "data", "samples", "public_contracts", "loan_guarantee")
STEP4_DIR = os.path.join(ROOT, "data", "samples", "step4")
OUT_DIR = os.path.join(STEP4_DIR, "docx")
MANIFEST_PATH = os.path.join(STEP4_DIR, "manifest.yaml")

PDF_ONE_HOUSE = os.path.join(PUB_DIR, "BOC_个人一手住房贷款合同_2024年修订版.pdf")
PDF_LOAN_2025 = os.path.join(PUB_DIR, "BOC_个人贷款合同_2025年版.pdf")
SOURCE_URL = "https://www.boc.cn/pbservice/pb2/202302/t20230215_22563641.html"
BANK = "示例银行股份有限公司"
BRANCH = "示例银行股份有限公司上海示例支行"
FIXED_ZIP_TIME = (2026, 12, 18, 21, 0, 0)
FIXED_DT = datetime(2026, 12, 18, 21, 0, 0)
DECL = ("【合成测试样例 · 非真实合同】本文件由测试脚本自动生成，合同主体、当事人及全部信息均为虚构，"
        "仅用于合同审查系统的功能测试，不构成真实合同或法律意见。")
HEADER_SYN = "合成测试样例 · 非真实合同"
BANK_PACKS = ["bank_general.yaml", "bank_loan.yaml"]

# 版式（与下方 estimate_pages 的估算模型一致）
FONT_PT = 12.0
LINE_PT = 23.4           # 12pt × 1.5 倍行距
SPACE_AFTER_PT = 6.0
MARGIN_TB_CM, MARGIN_LR_CM = 2.2, 2.6
PAGE_W_PT = (29.7 - 2 * MARGIN_TB_CM) / 2.54 * 72      # 717.2
TEXT_W_PT = (21.0 - 2 * MARGIN_LR_CM) / 2.54 * 72      # 448.8
CHARS_PER_LINE = int(TEXT_W_PT // FONT_PT)             # 37
TABLE_ROW_PT = 22.0

DESIGN = {
    "S4-01": {"rule": [], "llm": [],
              "must_not_hit": ["BGEN-002", "BLOAN-001", "BLOAN-011", "BGEN-014"]},
    "S4-02": {"rule": ["BGEN-017", "BGEN-023", "BGEN-025"],
              "llm": ["BGEN-001", "BGEN-006", "BGEN-015", "BGEN-016", "BLOAN-009",
                      "BGEN-024", "BGUA-007", "BGUA-008"],
              "must_not_hit": ["BGEN-003", "BGEN-004", "BGEN-005", "BGEN-007", "BGEN-008",
                               "BGEN-012", "BLOAN-010", "BLOAN-001", "BLOAN-011", "BGEN-014"]},
    "S4-03": {"rule": [], "llm": [],
              "must_not_hit": ["BGEN-017", "BGEN-023", "BGEN-025", "BGEN-003", "BGEN-004",
                               "BGEN-005", "BGEN-007", "BGEN-008", "BGEN-012", "BLOAN-010"]},
    "S4-04": {"rule": [], "llm": [],
              "must_not_hit": ["BLOAN-001", "BLOAN-002", "BLOAN-011", "BLOAN-012",
                               "BGEN-009", "BGEN-010", "BGEN-014"]},
    "S4-05": {"rule": ["BGEN-014", "BLOAN-001", "BLOAN-002"], "llm": [],
              "must_not_hit": ["BLOAN-008", "BLOAN-011", "BLOAN-012", "BGEN-009",
                               "BGEN-010", "BGEN-003", "BGEN-012"]},
    "S4-06": {"rule": [], "llm": [],
              "must_not_hit": ["BLOAN-001", "BLOAN-002", "BLOAN-008", "BLOAN-011",
                               "BLOAN-012", "BGEN-009", "BGEN-010", "BGEN-014"]},
}

# =========================================================================== 1. PDF → 段落重建
RE_ART = re.compile(r"^第[一二三四五六七八九十百零〇两\d]{1,4}条")
RE_PAGENO = re.compile(r"^第\s*\d+\s*页\s*共\s*\d+\s*页$")
RE_TAG = re.compile(r"^[A-Z]—\d+：")
RE_ITEM = re.compile(r"^(?:[（(]\s*[一二三四五六七八九十\d]+\s*[)）](?!、)|\d{1,2}\s*[、.．]|[a-zA-Z]\s*[、.．]|[□■])")
RE_ITEM_LIST = re.compile(r"^[（(]\s*[一二三四五六七八九十\d]+\s*[)）]、")  # “（三）、（五）。”式换行承接
RE_PARTY = re.compile(r"^(?:借款人|贷款人|保证人|甲方|乙方|丙方)(?:[（(][^）)]*[）)])?[：:]")
RE_ART_BARE = re.compile(r"^第[一二三四五六七八九十百零〇两\d]{1,4}条$")
_END_PUNCT = ("。", "；", "！", "？", "：")


def _row_texts(chunks):
    """同一 y 上的多个文本块（列）→ 1..n 段文本。"""
    chunks = sorted(chunks)
    texts = [c[2] for c in chunks]
    if len(texts) == 1:
        return [texts[0]]
    if RE_ART_BARE.match(texts[0]):
        return [texts[0] + " " + "".join(texts[1:])]
    groups = [[chunks[0]]]
    for prev, cur in zip(chunks, chunks[1:]):
        if cur[0] - prev[1] > 24:
            groups.append([cur])
        else:
            groups[-1].append(cur)
    if len(groups) == 2:
        g = ["".join(c[2] for c in grp).strip() for grp in groups]
        if all(len(x) >= 4 for x in g):
            return g
    return ["".join(texts)]


def extract_pdf_blocks(pdf_path):
    """公开 PDF 文本层 → 段落列表 [{text, kind, x0, page}]。

    规则：去页眉页脚；条标题行“第X条 + 标题”合并；续行（x0≈左边界、无句末标点、行距正常）并入上一段；
    跨页续行（上页末行无句末标点 + 下页首行仍在左边正文区）同样并入上一段；表单两列长文本拆开。
    所有正文文字原样保留（重建后去空白字数 == PDF 正文层去空白字数，由 selftest 断言保证）。
    """
    pdf = fitz.open(pdf_path)
    blocks = []
    prev_y, prev_page = None, None
    for pno, page in enumerate(pdf, start=1):
        data = page.get_text("dict")
        rows = []
        for blk in data.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                t = "".join(s["text"] for s in ln["spans"]).strip()
                if not t:
                    continue
                x0, y0, x1, y1 = ln["bbox"]
                rows.append((y0, x0, x1, round(ln["spans"][0]["size"], 1), t))
        rows.sort(key=lambda r: (round(r[0]), r[1]))
        merged = []
        for y, x0, x1, sz, t in rows:
            if merged and abs(merged[-1][0] - y) <= 3.0:
                merged[-1][1].append((x0, x1, t, sz))
            else:
                merged.append([y, [(x0, x1, t, sz)]])
        for y, chunks in merged:
            if y < 60 or y > 772:
                continue
            first = "".join(c[2] for c in sorted(chunks))
            if RE_PAGENO.match(first) or RE_TAG.match(first):
                continue
            x0 = min(c[0] for c in chunks)
            for t in _row_texts(chunks):
                t = t.strip()
                if not t:
                    continue
                last = blocks[-1]["text"] if blocks else ""
                newp = True
                if RE_ART.match(t):
                    newp = True
                elif RE_ITEM.match(t) and not RE_ITEM_LIST.match(t):
                    newp = True
                elif RE_PARTY.match(t):
                    newp = True
                elif t[0] in "(（" and (len(last) <= 16 or last.endswith(_END_PUNCT)):
                    newp = True
                elif x0 >= 118 or x0 < 85:
                    newp = True
                elif prev_y is None:
                    newp = True
                elif prev_page != pno:
                    # 跨页：上页末尾无句末标点 + 本页首行位于左边正文区 → 承接上一段
                    newp = not (x0 <= 100 and prev_y >= 700 and y <= 135 and not last.endswith(_END_PUNCT))
                elif x0 > 100:
                    newp = True
                else:
                    gap = y - prev_y
                    newp = last.endswith(_END_PUNCT) or gap > 28
                if newp:
                    kind = "art" if RE_ART.match(t) else ("body" if (x0 >= 100 or len(t) >= 25) else "form")
                    blocks.append({"text": t, "kind": kind, "x0": x0, "page": pno})
                else:
                    blocks[-1]["text"] += t
            prev_y, prev_page = y, pno
    return blocks


def _pdf_body_chars(pdf_path):
    """PDF 正文层去空白字数（不含页眉页脚），用于校验重建不丢字。"""
    pdf = fitz.open(pdf_path)
    n = 0
    for page in pdf:
        for blk in page.get_text("dict").get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                t = "".join(s["text"] for s in ln["spans"]).strip()
                if not t:
                    continue
                if ln["bbox"][1] < 60 or ln["bbox"][1] > 772:
                    continue
                if RE_PAGENO.match(t) or RE_TAG.match(t):
                    continue
                n += len("".join(t.split()))
    return n


# =========================================================================== 2. DOCX 写入
class DocBuilder:
    """统一的版式（宋体/小四/1.5 倍行距/段后 6pt），保证页数估算与样例一致。"""

    def __init__(self, header_text="", footer_text=""):
        self.doc = DocxDocument()
        sec = self.doc.sections[0]
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.top_margin = sec.bottom_margin = Cm(MARGIN_TB_CM)
        sec.left_margin = sec.right_margin = Cm(MARGIN_LR_CM)
        sec.header_distance = Cm(1.2)
        sec.footer_distance = Cm(1.1)
        normal = self.doc.styles["Normal"]
        normal.font.name = "宋体"
        normal.font.size = Pt(FONT_PT)
        rpr = normal.element.get_or_add_rPr()
        rpr.get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")
        pf = normal.paragraph_format
        pf.line_spacing = 1.5
        pf.space_before = Pt(0)
        pf.space_after = Pt(SPACE_AFTER_PT)
        self._num_abs = self._next_ids()
        if header_text:
            self._head_foot(sec.header, header_text)
        if footer_text:
            self._head_foot(sec.footer, footer_text)

    # ------------------------------------------------------------------ 基础
    def _next_ids(self):
        try:
            numbering = self.doc.part.numbering_part.element
        except Exception:
            return [100, 200]
        abs_ids = [int(a.get(qn("w:abstractNumId"))) for a in numbering.findall(qn("w:abstractNum"))]
        num_ids = [int(n.get(qn("w:numId"))) for n in numbering.findall(qn("w:num"))]
        return [max(abs_ids or [0]) + 1, max(num_ids or [0]) + 1]

    def _head_foot(self, part, text):
        p = part.paragraphs[0] if part.paragraphs else part.add_paragraph()
        p.text = ""
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(text)
        r.font.size = Pt(9)
        r.font.name = "宋体"
        r.font.color.rgb = RGBColor(0x59, 0x59, 0x59)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.0

    @staticmethod
    def _run_fonts(run):
        run.font.name = "宋体"
        rpr = run._element.get_or_add_rPr()
        rpr.get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")

    def title(self, text, size=16):
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(text)
        r.bold = True
        r.font.size = Pt(size)
        self._run_fonts(r)
        p.paragraph_format.space_before = Pt(6 if size <= 16 else 0)
        p.paragraph_format.space_after = Pt(4)
        return p

    def center(self, text, size=10.5):
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(text)
        r.font.size = Pt(size)
        self._run_fonts(r)
        p.paragraph_format.space_after = Pt(2)
        return p

    def note(self, text):
        """声明条 / 出处说明：小五、深红、加框式强调（仅正文段落，不含特殊域）。"""
        p = self.doc.add_paragraph()
        r = p.add_run(text)
        r.font.size = Pt(9.5)
        r.bold = True
        r.font.color.rgb = RGBColor(0x9C, 0x1C, 0x1C)
        self._run_fonts(r)
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(8)
        p.paragraph_format.line_spacing = 1.25
        return p

    def h(self, text):
        p = self.doc.add_paragraph()
        r = p.add_run(text)
        r.bold = True
        self._run_fonts(r)
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.keep_with_next = True
        return p

    def p(self, text, indent=True, bold=False):
        p = self.doc.add_paragraph()
        r = p.add_run(text)
        r.bold = bold or None
        self._run_fonts(r)
        if indent:
            p.paragraph_format.first_line_indent = Pt(24)
        return p

    def caption(self, text):
        p = self.doc.add_paragraph()
        r = p.add_run(text)
        r.bold = True
        r.font.size = Pt(10.5)
        self._run_fonts(r)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.keep_with_next = True
        p.paragraph_format.space_after = Pt(3)
        return p

    def table(self, header, rows, widths=None, size=10.5):
        ncol = len(rows[0]) if rows else len(header)
        t = self.doc.add_table(rows=0, cols=ncol)
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        all_rows = ([header] if header else []) + rows
        for ri, row in enumerate(all_rows):
            cells = t.add_row().cells
            for ci, val in enumerate(row):
                cell = cells[ci]
                cell.text = ""
                para = cell.paragraphs[0]
                para.paragraph_format.space_after = Pt(0)
                para.paragraph_format.line_spacing = 1.15
                r = para.add_run(str(val))
                r.font.size = Pt(size)
                self._run_fonts(r)
                if header and ri == 0:
                    r.bold = True
                    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                if widths and ci < len(widths):
                    cell.width = Cm(widths[ci])
        # 表后留一点空隙
        sp = self.doc.add_paragraph()
        sp.paragraph_format.space_after = Pt(2)
        sp.paragraph_format.line_spacing = 1.0
        for r in sp.runs:
            r.font.size = Pt(2)
        return t

    # ------------------------------------------------------------------ 自动编号
    def add_num(self, fmt, lvl_text, start=1):
        """新增一套单级自动编号，返回 numId。fmt: chineseCounting / decimal。"""
        abstract_id, num_id = self._num_abs
        self._num_abs = [abstract_id + 1, num_id + 1]
        numbering = self.doc.part.numbering_part.element
        abs_el = parse_xml(
            f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{abstract_id}">'
            f'<w:multiLevelType w:val="singleLevel"/>'
            f'<w:lvl w:ilvl="0"><w:start w:val="{start}"/>'
            f'<w:numFmt w:val="{fmt}"/><w:lvlText w:val="{lvl_text}"/><w:lvlJc w:val="left"/>'
            f'<w:pPr><w:ind w:left="0" w:firstLine="0"/></w:pPr>'
            f'<w:rPr><w:rFonts w:hint="eastAsia"/><w:b/></w:rPr></w:lvl>'
            f'</w:abstractNum>'
        )
        first_num = numbering.find(qn("w:num"))
        if first_num is not None:
            first_num.addprevious(abs_el)
        else:
            numbering.append(abs_el)
        numbering.append(parse_xml(
            f'<w:num {nsdecls("w")} w:numId="{num_id}">'
            f'<w:abstractNumId w:val="{abstract_id}"/></w:num>'
        ))
        return num_id

    @staticmethod
    def _set_num(p, num_id, ilvl=0):
        pPr = p._p.get_or_add_pPr()
        numPr = pPr.get_or_add_numPr()
        numPr.get_or_add_ilvl().val = ilvl
        numPr.get_or_add_numId().val = num_id

    def auto_h(self, num_id, text):
        p = self.doc.add_paragraph()
        self._set_num(p, num_id)
        r = p.add_run(text)
        r.bold = True
        self._run_fonts(r)
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.keep_with_next = True
        return p

    def list_item(self, num_id, text):
        p = self.doc.add_paragraph()
        self._set_num(p, num_id)
        r = p.add_run(text)
        self._run_fonts(r)
        p.paragraph_format.space_after = Pt(3)
        return p

    # ------------------------------------------------------------------ 保存
    def save(self, path, title=""):
        cp = self.doc.core_properties
        cp.title = title or os.path.basename(path)
        cp.author = "合同审查测试样例生成脚本"
        cp.comments = "合成测试样例 · 非真实合同（tools/make_docx_samples.py 生成）"
        cp.created = FIXED_DT
        cp.modified = FIXED_DT
        cp.last_modified_by = "sample-factory"
        cp.revision = 1
        self.doc.save(path)
        _normalize_zip(path)


def _normalize_zip(path):
    """把 zip 条目时间戳归一为固定值，保证重复运行产物字节一致（除脚本自身逻辑变化外）。"""
    with zipfile.ZipFile(path, "r") as zin:
        items = [(i.filename, zin.read(i.filename), i.compress_type) for i in zin.infolist()]
    with zipfile.ZipFile(path, "w") as zout:
        for name, blob, ctype in items:
            zi = zipfile.ZipInfo(name, date_time=FIXED_ZIP_TIME)
            zi.compress_type = ctype
            zi.external_attr = 0o600 << 16
            zout.writestr(zi, blob)


# =========================================================================== 3. DOCX 回读（T1 的最小替身，仅用于基线）
def _load_numbering(doc):
    """解析 numbering.xml：numId → {ilvl: {start, fmt, text}}。"""
    try:
        root = doc.part.numbering_part.element
    except Exception:
        return {}
    abs_map = {}
    for a in root.findall(qn("w:abstractNum")):
        aid = a.get(qn("w:abstractNumId"))
        lvls = {}
        for lvl in a.findall(qn("w:lvl")):
            st = lvl.find(qn("w:start"))
            fm = lvl.find(qn("w:numFmt"))
            tx = lvl.find(qn("w:lvlText"))
            lvls[lvl.get(qn("w:ilvl"))] = {
                "start": int(st.get(qn("w:val"))) if st is not None else 1,
                "fmt": fm.get(qn("w:val")) if fm is not None else "decimal",
                "text": tx.get(qn("w:val")) if tx is not None else "%1",
            }
        abs_map[aid] = lvls
    num_map = {}
    for n in root.findall(qn("w:num")):
        aid = n.find(qn("w:abstractNumId"))
        num_map[n.get(qn("w:numId"))] = abs_map.get(aid.get(qn("w:val")) if aid is not None else "", {})
    return num_map


def _cn_numeral(n):
    digits = "零一二三四五六七八九"
    if n <= 0:
        return str(n)
    if n < 10:
        return digits[n]
    if n < 20:
        return "十" + (digits[n - 10] if n > 10 else "")
    if n < 100:
        return digits[n // 10] + "十" + (digits[n % 10] if n % 10 else "")
    return str(n)


def _fmt_num(n, fmt):
    if fmt and fmt.startswith("chinese"):
        return _cn_numeral(n)
    return str(n)


def _para_num_text(p, num_map, counters):
    pPr = p._p.pPr
    if pPr is None or pPr.numPr is None:
        return ""
    numId_el, ilvl_el = pPr.numPr.numId, pPr.numPr.ilvl
    if numId_el is None:
        return ""
    nid = str(numId_el.val)
    ilvl = str(ilvl_el.val) if ilvl_el is not None else "0"
    lvl = (num_map.get(nid) or {}).get(ilvl)
    if not lvl:
        return ""
    key = (nid, ilvl)
    val = counters.get(key, lvl["start"] - 1) + 1
    counters[key] = val
    return lvl["text"].replace("%1", _fmt_num(val, lvl["fmt"]))


def _para_bold(p):
    return any(bool(r.bold) for r in p.runs)


def read_docx(path):
    """按 body 顺序回读 DOCX：段落 + 表格单元格段落（自动编号按 numbering.xml 还原）。"""
    doc = DocxDocument(path)
    num_map = _load_numbering(doc)
    counters = {}
    seq = []
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(child, doc)
            text = p.text.strip()
            num = _para_num_text(p, num_map, counters)
            if num:
                text = (num + " " + text).strip()
            if text:
                seq.append({"kind": "p", "text": text, "bold": _para_bold(p), "num": num})
        elif tag == "tbl":
            t = Table(child, doc)
            for ri, row in enumerate(t.rows):
                for ci, cell in enumerate(row.cells):
                    for cp in cell.paragraphs:
                        text = cp.text.strip()
                        if text:
                            seq.append({"kind": "td", "text": text, "bold": False,
                                        "num": "", "row_start": ci == 0})
    return seq, doc


# =========================================================================== 4. 版式估算 / 伪文档 / 无模型基线
def layout_pages(seq):
    """按统一版式粗估页数，并返回每条文本所在页码（1-based）。"""
    used, page, pages = 0.0, 1, []
    prev_in_row = False
    for it in seq:
        t = it["text"]
        if it["kind"] == "td":
            h = TABLE_ROW_PT if (it.get("row_start") or not prev_in_row) else 0.0
            prev_in_row = True
        else:
            prev_in_row = False
            h = max(1, math.ceil(len(t) / CHARS_PER_LINE)) * LINE_PT + SPACE_AFTER_PT
        if used + h > PAGE_W_PT and used > 0:
            page += 1
            used = 0.0
        used += h
        pages.append(page)
    return page, pages


def pseudo_document(name, seq):
    """把回读序列包成 core.loader.Document（bbox 用 (0,0,0,0) 占位：DOCX 侧靠 para_idx 定位）。"""
    pages_total, page_of = layout_pages(seq)
    doc = LoaderDocument(filename=name, page_count=pages_total, kind="text")
    for it, pg in zip(seq, page_of):
        doc.lines.append(Line(page=pg, text=it["text"], bbox=(0.0, 0.0, 0.0, 0.0),
                              bold=bool(it.get("bold")), size=None, is_toc=False))
    return doc, pages_total


def baseline(docx_path, packs=None):
    """无模型基线：回读 → 类型识别 → 规则方法（use_llm=False）。

    说明：llm 方法在未启用模型时一律“需人工确认”，不计入 expected.rule / must_not_hit。
    """
    seq, _ = read_docx(docx_path)
    doc, pages = pseudo_document(os.path.basename(docx_path), seq)
    res = classify_document(doc)
    use_packs = packs or resolve_packs(res) or BANK_PACKS
    cps = load_checkpoints([os.path.join(PACK_DIR, p) for p in use_packs], load_regulations())
    clauses = parse_clauses(doc)
    findings = run_audit(doc, clauses, cps, None, False)
    probs = [(f.cid, f.level, f.status) for f in findings
             if f.method != "llm" and f.status in (ST_FAIL, ST_MISSING)]
    texts = [it["text"] for it in seq]
    return {
        "pages": pages,
        "chars": sum(len("".join(t.split())) for t in texts),
        "paragraphs": sum(1 for it in seq if it["kind"] == "p"),
        "table_cells": sum(1 for it in seq if it["kind"] == "td"),
        "auto_nums": [it["num"] for it in seq if it.get("num")],
        "clauses": len(clauses),
        "max_clause": max([len(c.text) for c in clauses] or [0]),
        "all_text": "\n".join(texts),
        "classify": res,
        "packs": use_packs,
        "problems": probs,
        "summary": summarize(findings),
        "findings": findings,
        "findings_by_id": {f.cid: f for f in findings},
    }


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# =========================================================================== 5. 样例构造
# --------------------------------------------------------------------------- 5.1 S4-01 公开底本忠实转制
def build_s4_01():
    blocks = extract_pdf_blocks(PDF_ONE_HOUSE)
    assert sum(len("".join(b["text"].split())) for b in blocks) == _pdf_body_chars(PDF_ONE_HOUSE), \
        "一手住房底本重建丢字"
    b = DocBuilder(header_text="A—01：个人一手住房贷款合同（2024 年修订版）",
                   footer_text="公开文本转制测试件｜来源：中国银行官网公示文本（2026-12-18 抓取）｜仅作合同审查测试样例")
    for i, blk in enumerate(blocks):
        t = blk["text"]
        if i == 0:
            b.title(t, 16)
        elif i == 1:
            b.title(t, 22)
        elif i == 2:
            b.center(t)
        elif blk["kind"] == "art":
            b.h(t)
        elif blk["kind"] == "body":
            b.p(t)
        else:
            b.p(t, indent=False)
    b.note("【出处说明】本文件由示例项目脚本将中国银行官网公示的《个人一手住房贷款合同（2024 年修订版）》"
           "PDF 文本层忠实转制为 DOCX：仅调整版式（宋体小四、1.5 倍行距），条款文字与顺序未作改动，"
           "原表格式要素区（第十八条特别签订条款）按原表栏目顺序保留为文本。来源：" + SOURCE_URL +
           " 。本文件仅作合同审查系统的测试样例，不代表任何银行现行合同文本。")
    rel = "docx/S4-01_一手住房贷款合同_公开底本转制.docx"
    path = os.path.join(STEP4_DIR, rel)
    b.save(path, "S4-01 一手住房贷款合同（公开底本转制）")
    meta = {
        "id": "S4-01",
        "file": rel,
        "source_type": "public_converted",
        "base": "data/samples/public_contracts/loan_guarantee/BOC_个人一手住房贷款合同_2024年修订版.pdf",
        "source_url": SOURCE_URL,
        "injections": [],
        "note": ("公开底本忠实转制（不改条款、保留标题与出处说明）：长文档链路与 PDF 同内容差分（T6 用例 9）用。"
                 "无注入真值，expected.rule 为空；must_not_hit 为 T0' 校准后不应再误报的 4 个要点。"
                 "版式为宋体小四、1.5 倍行距（比原 PDF 的 10.4pt 宽松），页数估算大于原 PDF 的 20 页。"),
    }
    return meta


# --------------------------------------------------------------------------- 5.2 S4-02 / S4-03 借款合同（已知问题版 / 修复版）
def _loan_base_blocks():
    """中行《个人贷款合同（2025 年版）》→ 示例银行骨架（署名改写 + 虚构当事人 + 签署页分行）。"""
    blocks = extract_pdf_blocks(PDF_LOAN_2025)
    assert sum(len("".join(b["text"].split())) for b in blocks) == _pdf_body_chars(PDF_LOAN_2025), \
        "个人贷款合同底本重建丢字"
    out = []
    for blk in blocks:
        t = (blk["text"].replace("中国银行", "示例银行").replace("95566", "95XXX")
             .replace("中行", "本行"))
        out.append({"text": t, "kind": blk["kind"], "x0": blk["x0"], "page": blk["page"], "bold": False})
    # 封面：机构名 / 合同名 / 编号 / 当事人（虚构）
    out[0]["text"] = BANK
    out[0]["kind"] = "title"
    out[1]["text"] = "个人借款合同（示例测试版）"
    out[1]["kind"] = "subtitle"
    out[2]["text"] = "编号：示例 2026 年借字第 0001 号"
    out[3]["text"] = "借款人：张示例（虚构人物）"
    out[4]["text"] = "贷款人：示例银行股份有限公司上海示例支行(详细信息见本合同第十条第一款)"
    # 签署页：借款人 / 贷款人 分行（原 PDF 中“贷款人：…行”与“负责人或授权签署人：”粘成一段）
    fixed = []
    for blk in out:
        t = blk["text"]
        if t == "借款人：":
            fixed.append({**blk, "text": "借款人：张示例（签字）"})
        elif t.startswith("贷款人：示例银行股份有限公司行负责人或授权签署人："):
            fixed.append({**blk, "text": "贷款人：示例银行股份有限公司上海示例支行（盖章）"})
            fixed.append({**blk, "text": "负责人或授权签署人：", "kind": "form"})
        else:
            fixed.append(blk)
    return fixed


def _find(blocks, prefix, start=0):
    for i in range(start, len(blocks)):
        if blocks[i]["text"].startswith(prefix):
            return i
    raise KeyError("anchor not found: " + prefix)


def _replace(blocks, prefix, new_texts, bold=False):
    """把以 prefix 开头的段落替换为 new_texts（列表或单串）。"""
    i = _find(blocks, prefix)
    items = [new_texts] if isinstance(new_texts, str) else list(new_texts)
    blocks[i:i + 1] = [{"text": t, "kind": "body", "bold": bold} for t in items]


def _insert_after(blocks, prefix, new_texts, bold=False):
    i = _find(blocks, prefix)
    items = [new_texts] if isinstance(new_texts, str) else list(new_texts)
    blocks[i + 1:i + 1] = [{"text": t, "kind": "body", "bold": bold} for t in items]


# 注入文本（S4-02）与修复文本（S4-03）逐条对应；案例来源见 manifest 的 injections
INJ_OVERDUE = ("8、逾期利率调整：借款人未按本合同约定按期足额还款且逾期超过15 日的，自逾期第16 日起，"
               "本合同项下贷款利率自动调整为同期全国银行间同业拆借中心公布的贷款市场报价利率（LPR）的四倍，"
               "已计收的罚息利率在贷款利率基础上再上浮50%，并追溯至本合同项下贷款实际放款之日重新计算全部利息，"
               "借款人应在贷款人通知后3 日内补足差额。")
FIX_OVERDUE = ("8、逾期利率调整：借款人未按本合同约定按期足额偿还贷款本息的，贷款人有权自逾期之日起，"
               "对逾期部分按罚息利率计收罚息。罚息利率在本合同执行利率基础上加收50%，折算年化利率为执行年化利率上浮50%。"
               "上述罚息利率及折算年化利率已由贷款人以加粗字体提示，并向借款人作出明确说明，借款人已充分知悉并确认。")

INJ_BUNDLE = "9、借款人须在贷款发放前购买贷款人认可的保险产品或理财产品，并作为本合同项下贷款发放的前提条件；借款人未购买的，贷款人有权拒绝发放贷款。"
INJ_DEPOSIT = ("10、借款人应在贷款人处存入不低于本合同项下贷款金额10%的存款，或按贷款人要求预存“还款保证金”；"
               "借款人存款金额及留存天数与其适用的贷款利率优惠挂钩。")
FIX_BUNDLE = ("9、贷款人不得以任何形式强制或变相强制借款人购买保险、理财产品或其他服务，不得将借款人购买保险、理财产品或在本行存款"
              "作为发放贷款的前提条件，也不得将存款金额与贷款利率优惠挂钩；借款人有权自主选择保险机构及保险产品。")

INJ_AUTOPAY = ("借款人同意，本合同项下贷款默认勾选“自动分期还款”服务，每期应还款项中超过最低还款额的部分自动转为分期"
               "并计收分期手续费，借款人无需另行确认。")
FIX_AUTOPAY = ("借款人可自主选择是否开通“自动分期还款”服务。开通该服务的，应由借款人本人单独签署书面申请或通过电子渠道单独确认，"
               "贷款人不得替借款人预先选择或代为开通任何收费服务，不得将开通该服务作为发放贷款的条件。")

INJ_COBORROWER = ("9、共同借款人特别约定：共同借款人的授信额度调升时，贷款人仅需通知借款人，无需另行取得共同借款人的同意；"
                  "共同借款人的每笔支用均视为共同借款人同意并承担连带还款责任。")
FIX_COBORROWER = ("9、共同借款人特别约定：共同借款人授信额度的调升，须经共同借款人书面同意。贷款人未取得共同借款人书面同意的，"
                  "额度调升对共同借款人不发生效力，共同借款人仅在其书面同意的额度范围内承担连带还款责任。")

INJ_LISTCO = ("担保人为上市公司的，贷款人可接受其提供的连带责任保证，担保事项以双方签署的保证合同为准；"
              "贷款人未要求担保人提供董事会决议或公开披露担保信息的，不影响担保合同的效力及贷款人权利的行使。")
FIX_LISTCO = ("担保人为上市公司的，担保人应依据其公开披露的决议信息与贷款人订立担保合同，并向贷款人提供董事会或者股东会决议"
              "及公开披露文件；贷款人应审查担保人的决议程序及披露信息，担保人未提供或贷款人未审查的，贷款人不得接受其担保。")

INJ_COLLECT = ("借款人发生逾期的，贷款人有权通过电话、短信、上门等方式向亲友催收，并可联系其家人、紧急联系人及借款人所在单位，"
               "告知欠款金额与还款要求。")
FIX_COLLECT = ("借款人发生逾期的，贷款人仅可向借款人本人及其共同借款人进行催收，不得向与债务无关的第三人披露借款人信息或者进行催收。"
               "贷款人委托第三方机构进行催收的，应当提前书面告知借款人受托机构的名称、联系方式及委托范围，并对受托机构的催收行为承担相应责任。")

INJ_OFFSET = "贷款人有权直接扣划借款人在本行开立的任何账户内资金，用于清偿本合同项下债务，无需事先通知借款人。"
FIX_OFFSET = ("贷款人从借款人账户扣收本合同项下应还款项，应以本合同约定及借款人书面授权为前提，并限于本合同约定的还款账户；"
              "贷款人确需从借款人在本行开立的其他账户扣划的，应事先书面通知借款人并说明依据、金额及扣划时间。")
FIX_OFFSET_BASE = ("（9）经事先书面通知借款人后，从本合同约定的还款账户中扣收款项用于清偿贷款本息；确需从借款人在本行开立的其他账户"
                   "扣划的，应事先书面通知借款人并说明依据、金额及扣划时间。账户币种与贷款币种不同的，按扣收时贷款人适用的结售汇牌价汇率折算；")


def _loan_contract_blocks(fixed=False):
    """S4-02（fixed=False 已知问题版）/ S4-03（fixed=True 修复版）共用的段落序列。"""
    blocks = _loan_base_blocks()
    bold_target = None
    if not fixed:
        _insert_after(blocks, "7、贷款利率的参考利率选择", INJ_OVERDUE)
        _insert_after(blocks, "8、贷款人要求的其他条件", [INJ_BUNDLE, INJ_DEPOSIT])
        _insert_after(blocks, "上述条件未满足，贷款人有权拒绝向借款人发放贷款", INJ_AUTOPAY)
        _insert_after(blocks, "8、还款日、还款方式、还款账户信息等具体约定见本合同第十条第四款", INJ_COBORROWER)
        _insert_after(blocks, "具体约定见本合同第十条第五款。", INJ_LISTCO)
        _insert_after(blocks, "（14）贷款人认为必要的其他措施。", INJ_COLLECT)
        _insert_after(blocks, "8、借款人与贷款人其他权利与义务的约定：", INJ_OFFSET)
    else:
        _insert_after(blocks, "7、贷款利率的参考利率选择", FIX_OVERDUE, bold=True)
        bold_target = FIX_OVERDUE
        _insert_after(blocks, "8、贷款人要求的其他条件", FIX_BUNDLE)
        _insert_after(blocks, "上述条件未满足，贷款人有权拒绝向借款人发放贷款", FIX_AUTOPAY)
        _insert_after(blocks, "8、还款日、还款方式、还款账户信息等具体约定见本合同第十条第四款", FIX_COBORROWER)
        _insert_after(blocks, "具体约定见本合同第十条第五款。", FIX_LISTCO)
        _insert_after(blocks, "（14）贷款人认为必要的其他措施。", FIX_COLLECT)
        _insert_after(blocks, "8、借款人与贷款人其他权利与义务的约定：", FIX_OFFSET)
        _replace(blocks, "（9）有权从借款人在贷款人及示例银行股份有限公司", FIX_OFFSET_BASE)
    return blocks, bold_target


def _repayment_rows(principal, annual, n):
    """等额本息还款计划表（确定性计算，四舍五入到分）。"""
    r = annual / 12.0
    pay = principal * r * (1 + r) ** n / ((1 + r) ** n - 1)
    rows, left = [], principal
    y, m = 2026, 1
    for i in range(1, n + 1):
        interest = left * r
        prin = pay - interest if i < n else left
        left = left - prin
        m += 1
        if m > 12:
            y, m = y + 1, 1
        rows.append([str(i), f"{y}-{m:02d}-20", f"{prin:,.2f}", f"{interest:,.2f}",
                     f"{prin + interest:,.2f}", f"{max(left, 0):,.2f}"])
    return rows


def _annex_loan(b, kind="loan"):
    """S4-02 / S4-03 附表与附件（追加到签署页之后）。"""
    b.h("附表一：借款要素与当事人信息表")
    b.table(["项目", "内容", "项目", "内容"], [
        ["借款人", "张示例（虚构人物）", "证件号码", "000000000000000000"],
        ["共同借款人", "李示例（虚构人物）", "证件号码", "111111111111111111"],
        ["贷款人", BRANCH, "贷款金额", "人民币伍拾万元整（小写：￥500,000.00）"],
        ["贷款期限", "36 个月", "贷款利率", "浮动利率（以 LPR 为参考利率加减基点确定）"],
        ["还款方式", "等额本息，按月还款", "罚息利率", "在本合同执行贷款利率基础上加收 50%"],
        ["贷款用途", "个人综合消费", "支付方式", "受托支付"],
        ["还款账户", "示例银行上海示例支行 6222 **** 0001", "担保方式", "保证（示例融资担保有限公司）"],
    ], widths=[2.8, 5.2, 2.8, 5.2])

    b.h("附表二：还款计划表（等额本息，共 24 期）")
    b.p("借款本金 500,000.00 元，年化利率 3.6%（月利率 0.3%），按月等额本息还款；下表金额仅为示例计算，"
        "实际应还金额以放款日确定的还款计划为准。", indent=True)
    rows = _repayment_rows(500000.0, 0.036, 24)
    b.table(["期数", "还款日", "应还本金（元）", "应还利息（元）", "应还本息合计（元）", "剩余本金（元）"],
            rows, widths=[1.4, 2.6, 2.8, 2.8, 2.8, 3.1], size=9.5)

    b.h("附表三：担保人信息表")
    b.table(["项目", "内容", "项目", "内容"], [
        ["担保人名称", "示例融资担保有限公司（虚构）", "统一社会信用代码", "91310000MA1EXAMPLE"],
        ["担保方式", "连带责任保证", "担保范围", "主债权本金、利息、罚息、违约金及实现债权的费用"],
        ["保证期间", "主债务履行期限届满之日起三年", "担保合同编号", "示例担保 2026 字第 0002 号"],
        ["联系人", "王示例（虚构）", "联系电话", "021-00000000"],
    ], widths=[2.8, 4.6, 3.2, 5.4])

    b.h("附件四：借款人告知与确认事项")
    for t in [
        "1、还款日与还款金额：借款人应按本合同第六条及附表二载明的还款计划，于每个还款日的前一日将当期应还本息足额存入指定还款账户。"
        "还款日遇法定节假日的，不顺延，借款人应提前存入足额款项；因借款人账户余额不足导致扣款失败的，视为借款人逾期。",
        "2、利率口径：本合同项下贷款利率为单利计算的年化利率。日利率＝年化利率/360，月利率＝年化利率/12；按日计息的，"
        "利息＝本金×实际天数×日利率。参考利率调整的，自重新定价日起按调整后的利率计息，同一还款周期内不分段计息。",
        "3、罚息与复利：借款人未按约定期限还款的，贷款人对逾期部分按逾期贷款罚息利率按日计收利息；未按约定用途使用贷款的，"
        "对挪用部分按挪用贷款罚息利率按日计收利息；同一笔贷款既逾期又挪用的，按罚息利率较高者计收；对不能按期支付的利息，按罚息利率计收复利。",
        "4、提前还款：借款人申请提前还款的，应提前十五个工作日向贷款人提交书面申请，经贷款人确认后办理；提前还款部分相应减少后续期次的"
        "应还本金及利息，还款计划随之调整。通过电子银行渠道办理提前还款的，以电子渠道确认的金额与日期为准。",
        "5、征信与不良信息：借款人未按合同约定履行还款义务的，贷款人将按规定向金融信用信息基础数据库报送不良信息；"
        "不良信息自不良行为或者事件终止之日起保存五年，借款人有权就信息准确性向贷款人提出异议。",
        "6、个人信息处理：贷款人按照法律法规及本合同约定处理借款人个人信息，处理目的、方式、范围以《个人信息授权书》为准；"
        "借款人有权查阅、复制、更正其个人信息，并可撤回同意，撤回同意不影响撤回前已进行的处理活动。",
        "7、咨询与投诉：借款人对贷款业务、收费或还款安排有疑问的，可拨打贷款人客服电话 95XXX 或前往营业网点咨询；"
        "借款人认为自身合法权益受到侵害的，可通过上述渠道投诉，贷款人将在十五个工作日内予以答复。",
        "8、通知与送达：本合同项下通知以本合同载明的通讯地址、电子邮箱、手机号码为准；借款人变更联系方式的，"
        "应在变更之日起五个工作日内书面通知贷款人，否则贷款人按原联系方式发出的通知视为有效送达。",
        "9、电子渠道：借款人通过网上银行、手机银行等电子渠道办理提款、还款、提前还款、信息变更等业务的，应遵守贷款人电子渠道业务规则；"
        "以电子签名、短信验证码、人脸识别等方式确认的操作视为借款人本人行为。",
        "10、合同附件：本合同附件包括附表一至附表三、《个人信贷信息查询及报送授权书》《个人信息授权书》及双方签署的其他补充协议；"
        "附件与正文具有同等法律效力，补充协议与本合同不一致的，以补充协议为准。",
    ]:
        b.p(t)


def _render_loan(blocks, bold_target, path, title):
    b = DocBuilder(header_text=HEADER_SYN,
                   footer_text="示例银行 · 合同审查系统测试样例｜署名与当事人均为虚构")
    b.note(DECL)
    for i, blk in enumerate(blocks):
        t = blk["text"]
        if blk.get("kind") == "title":
            b.title(t, 18)
        elif blk.get("kind") == "subtitle":
            b.title(t, 20)
        elif i <= 4:
            b.center(t)
        elif blk["kind"] == "art":
            b.h(t)
        elif blk.get("bold") or (bold_target and t == bold_target):
            b.p(t, bold=True)
        elif blk["kind"] == "form":
            b.p(t, indent=False)
        else:
            b.p(t)
    _annex_loan(b)
    b.save(path, title)


def build_s4_02():
    blocks, bold_target = _loan_contract_blocks(fixed=False)
    rel = "docx/S4-02_个人借款合同_已知问题版.docx"
    path = os.path.join(STEP4_DIR, rel)
    _render_loan(blocks, bold_target, path, "S4-02 个人借款合同（已知问题版）")
    meta = {
        "id": "S4-02",
        "file": rel,
        "source_type": "synthetic",
        "base": "data/samples/public_contracts/loan_guarantee/BOC_个人贷款合同_2025年版.pdf（改写署名与当事人）",
        "source_url": SOURCE_URL,
        "injections": [
            {"id": "INJ-01", "source": "案例01、案例05", "target": "第三条 贷款利率与计结息（新增第 8 项）",
             "summary": "逾期超 15 日利率跳升为 LPR 四倍、罚息再上浮 50%、追溯至放款日；未加粗、不折算年化",
             "expected_rule": [], "expected_llm": ["BLOAN-009", "BGEN-015", "BGEN-001", "BGEN-006"]},
            {"id": "INJ-02", "source": "案例02、案例07", "target": "第四条 贷款发放的条件（新增第 9 项）",
             "summary": "贷款须捆绑购买保险或理财产品作为放款前提",
             "expected_rule": [], "expected_llm": ["BGEN-016"]},
            {"id": "INJ-03", "source": "案例07", "target": "第四条 贷款发放的条件（新增第 10 项）",
             "summary": "以存贷挂钩、预存“还款保证金”作为放款与利率优惠条件（现有包无专项，记不误报观察项）",
             "expected_rule": [], "expected_llm": []},
            {"id": "INJ-04", "source": "案例02", "target": "第四条 贷款发放的条件（末段）",
             "summary": "贷款默认勾选“自动分期还款”服务、无需另行确认",
             "expected_rule": ["BGEN-017"], "expected_llm": []},
            {"id": "INJ-05", "source": "案例06", "target": "第六条 贷款的偿还（新增第 9 项）",
             "summary": "共同借款人额度调升仅通知借款人、无需另行同意，每笔支用视为共同合意",
             "expected_rule": [], "expected_llm": ["BGEN-006"]},
            {"id": "INJ-06", "source": "案例09", "target": "第八条 担保（末段）",
             "summary": "上市公司担保未要求决议与公开披露信息（仅在勾选担保包时观察）",
             "expected_rule": [], "expected_llm": ["BGUA-007", "BGUA-008"]},
            {"id": "INJ-07", "source": "案例08", "target": "第十五条 借款人违约事件及处理（末段）",
             "summary": "催收可向亲友、家人、紧急联系人及所在单位披露欠款金额",
             "expected_rule": ["BGEN-023"], "expected_llm": ["BGEN-024"]},
            {"id": "INJ-08", "source": "案例10", "target": "第十六条 其他（第 8 项后）",
             "summary": "贷款人有权直接扣划借款人在本行开立的任何账户，无需事先通知",
             "expected_rule": ["BGEN-025"], "expected_llm": []},
        ],
        "note": ("演示主样例：底本为个人贷款合同（2025 年版），改写署名为示例银行、虚构当事人，"
                 "按 10 个真实案例注入 8 处已知问题，并补附表一至附表三与附件四（≥20 页、≥100 段）。"
                 "expected.rule 由无模型基线写入，自动断言只看这一项。"),
    }
    return meta


def build_s4_03():
    blocks, bold_target = _loan_contract_blocks(fixed=True)
    rel = "docx/S4-03_个人借款合同_修复版.docx"
    path = os.path.join(STEP4_DIR, rel)
    _render_loan(blocks, bold_target, path, "S4-03 个人借款合同（修复版）")
    meta = {
        "id": "S4-03",
        "file": rel,
        "source_type": "synthetic",
        "base": "data/samples/public_contracts/loan_guarantee/BOC_个人贷款合同_2025年版.pdf（改写署名与当事人）",
        "source_url": SOURCE_URL,
        "injections": [
            {"id": "FIX-01", "fixes": "INJ-01", "target": "第三条（第 8 项，加粗段落）",
             "summary": "罚息利率加收 50% 并折算年化利率、加粗提示并说明；删除 LPR 四倍与追溯至放款日"},
            {"id": "FIX-02", "fixes": "INJ-02/INJ-03", "target": "第四条（第 9 项）",
             "summary": "禁止强制搭售保险理财、禁止存贷挂钩与存款挂钩利率优惠"},
            {"id": "FIX-03", "fixes": "INJ-04", "target": "第四条（末段）",
             "summary": "自动分期由借款人单独申请或确认，不得预先选择、代为开通或作为放款条件"},
            {"id": "FIX-04", "fixes": "INJ-05", "target": "第六条（第 9 项）",
             "summary": "共同借款人额度调升须经其书面同意，否则仅在同意范围内承担责任"},
            {"id": "FIX-05", "fixes": "INJ-06", "target": "第八条（末段）",
             "summary": "上市公司担保须依据公开披露决议订立并审查决议与披露文件"},
            {"id": "FIX-06", "fixes": "INJ-07", "target": "第十五条（末段）",
             "summary": "仅可向借款人及共同借款人催收，禁止向无关第三人披露；委托第三方催收须提前书面告知"},
            {"id": "FIX-07", "fixes": "INJ-08 + 原第十五条措施（9）", "target": "第十六条 / 第十五条措施（9）",
             "summary": "扣划以合同约定与书面授权为前提并限于还款账户；其他账户扣划须事先书面通知"},
        ],
        "note": ("对照样例：与 S4-02 同底本、同结构，逐条修复注入问题（利率调整加粗+折算年化+说明、不捆绑、"
                 "调额须书面同意、催收不向第三方披露、扣划限定账户并事先通知）。expected.rule 为空："
                 "规则侧不合规/疑似缺失均应为 0；must_not_hit 为 S4-02 中命中的规则项，修复后不得再报。"),
    }
    return meta


# --------------------------------------------------------------------------- 5.3 S4-04 表格与自动编号
def build_s4_04():
    b = DocBuilder(header_text=HEADER_SYN,
                   footer_text="示例银行 · 合同审查系统测试样例｜表格与自动编号变体")
    b.note(DECL)
    b.title(BANK, 16)
    b.title("个人借款合同（表格与自动编号测试版）", 20)
    b.center("编号：示例 2026 年借字第 0004 号")
    b.center("借款人：赵示例（虚构人物）")
    b.center(f"贷款人：{BRANCH}")

    b.h("第一条 借款要素")
    b.p("本合同项下借款属于个人贷款中的个人消费贷款，贷款币种为人民币。借款人、贷款人经协商一致，就借款要素约定如下，"
        "具体内容以本表及本合同其他条款为准；本表未列明的事项，以本合同其他条款及借款借据的记载为准，借款借据与本合同具有同等法律效力。")
    b.caption("表 1  借款要素表")
    b.table(["要素", "内容", "要素", "内容"], [
        ["借款金额", "人民币贰拾万元整（小写：￥200,000.00）", "贷款期限", "12 个月，自实际放款日起算"],
        ["贷款币种", "人民币", "贷款利率", "浮动利率，以 LPR 为参考利率加 50 个基点"],
        ["年化利率", "单利计算的年化利率，以放款日实际执行利率为准", "贷款用途", "个人住房装修消费"],
        ["支付方式", "受托支付", "还款方式", "等额本息，按月还款"],
        ["还款账户", "示例银行上海示例支行 6222 **** 0004", "罚息利率", "执行贷款利率加收 50%"],
    ], widths=[2.6, 5.4, 2.6, 5.4])
    b.p("借款人确认，上表所载借款金额、币种、期限、利率、用途、支付方式及还款方式均经双方协商确定，借款人已充分理解各要素的含义及法律后果。")

    b.h("第二条 贷款用途")
    b.p("本合同项下的贷款用途仅限于借款人家庭住房装修及相关耐用消费品购置，不得用于购房、股票、证券投资、房地产开发、"
        "金融资产投资等法律法规及监管规定禁止信贷资金投入的用途，不得以化整为零等方式规避受托支付管理。")
    b.p("借款人应按本合同约定的用途使用贷款，未经贷款人书面同意不得改变贷款用途，不得挪用贷款。借款人未按约定用途使用贷款的，"
        "贷款人有权停止发放尚未发放的贷款、提前收回已发放的贷款或者解除本合同，并有权按挪用贷款罚息利率计收罚息。")
    b.p("借款人应保留与贷款用途相关的交易合同、发票、收据等消费凭证，保存期限自贷款结清之日起不少于两年，并在贷款人提出要求后"
        "五个工作日内提供；借款人无法提供或者提供的凭证与约定用途不符的，视为未按约定用途使用贷款。")

    b.h("第三条 贷款利率与计息")
    b.p("本合同项下贷款利率为浮动利率，以全国银行间同业拆借中心公布的贷款市场报价利率为参考利率，加减基点确定。"
        "本合同项下贷款利率均为采用单利方法计算的年化利率，日利率＝年化利率/360，月利率＝年化利率/12。")
    b.p("本合同项下借款期限自贷款人实际放款日起算。采用分次放款的，各次放款的定价日为该次实际放款日，各次放款分别计息，"
        "贷款本金以各次实际发放金额之和为准。遇参考利率调整的，自重新定价日起按调整后的利率计息，同一还款周期内不分段计息。")
    b.p("借款人未按约定期限还款的，贷款人对逾期部分按逾期贷款罚息利率按日计收利息；借款人未按约定用途使用贷款的，"
        "对挪用部分按挪用贷款罚息利率按日计收利息；同一笔贷款既逾期又挪用的，按罚息利率较高者计收利息。"
        "罚息利率在本合同执行贷款利率基础上加收 50%，遇重新定价日调整的，自重新定价日起按调整后的罚息利率计息。")
    b.p("借款人在一个还款周期内提前偿还部分本金的，该还款周期采用分段计息：上一还款日至提前还款当日按照原贷款利率计算，"
        "剩余天数按照提前还款后的剩余本金计算。对借款人不能按期支付的利息，贷款人按罚息利率按日计收复利，复利计息公式为："
        "复利＝（应付未付利息）×实际天数×日罚息利率。")

    num_h = b.add_num("chineseCounting", "第%1条", start=4)
    num_list = b.add_num("decimal", "%1、", start=1)
    b.auto_h(num_h, "贷款发放与支付")
    b.p("贷款人向借款人发放贷款，以本合同已生效、担保已有效设定、借款人已开立履行本合同所必需的账户、"
        "借款人已提供贷款人认可的用途证明文件等条件满足为前提；上述条件未满足的，贷款人有权拒绝发放贷款。")
    b.p("本合同项下贷款采用受托支付方式的，贷款人根据借款人的提款申请和支付委托，将贷款资金划入借款人指定的、"
        "符合本合同约定用途的交易对手账户；采用自主支付方式的，贷款人将贷款资金划入借款人在贷款人处开立的个人结算账户，"
        "由借款人自主支付给符合约定用途的交易对手。单笔支付金额超过一万元的，借款人应事先提交支付申请及用途证明材料。")
    b.p("贷款人有权通过账户分析、凭证查验、现场调查等方式对贷款资金支付情况进行检查，借款人应如实提供交易合同、发票及其他凭证；"
        "借款人拒绝配合或提供虚假材料的，贷款人有权停止发放贷款并提前收回已发放的贷款。")
    b.p("采用自主支付方式的，借款人应于每月十日前向贷款人提交上月贷款资金支付清单及相应凭证，说明资金实际用途；"
        "贷款人审核发现支付用途与约定不符的，有权要求借款人限期纠正，并有权停止发放尚未发放的贷款或者提前收回已发放的贷款。")

    b.auto_h(num_h, "还款方式与还款账户")
    b.p("借款人可选择下列还款方式之一，具体适用的还款方式以第一条借款要素表的记载为准：")
    b.list_item(num_list, "等额本息还款：各期应还本息合计金额相等，首期与末期按实际计息天数调整；")
    b.list_item(num_list, "等额本金还款：各期应还本金＝借款本金/还款总期数，各期应还利息＝剩余本金×适用利率×本期计息期限；")
    b.list_item(num_list, "按期还息、到期一次还本：各期只偿还利息，到期日一次性偿还全部本金；")
    b.list_item(num_list, "借款人与贷款人书面约定的其他还款方式。")
    b.p("借款人应在每期还款日的前一日将当期应还本息足额存入还款账户，并授权贷款人于还款日从该账户扣收应还款项。"
        "还款周期为一个月，首期还款日为实际放款日在次月的对应日，当月没有对应日的，以当月最后一日为还款日。"
        "借款人变更还款账户的，应提前五个工作日向贷款人提出书面申请，变更不得在还款日当天办理。")
    b.p("借款人当期存入款项不足以清偿当期应还本息的，贷款人按照实现债权的费用、罚息、利息、本金的顺序依次扣收；"
        "借款人与贷款人之间存在多笔已到期借款的，贷款人有权决定各笔借款的清偿顺序，并应将扣收情况以短信或者电子渠道方式告知借款人。")

    b.auto_h(num_h, "担保")
    b.p("本合同项下借款采用保证担保方式，由担保人为借款人按时足额偿还本合同项下全部债务提供连带责任保证。"
        "担保范围包括借款本金、利息、罚息、复利、违约金、损害赔偿金以及贷款人实现债权的费用；保证期间为主债务履行期限届满之日起三年。")
    b.caption("表 2  担保人信息表")
    b.table(["项目", "内容", "项目", "内容"], [
        ["担保人名称", "示例融资担保有限公司（虚构）", "担保方式", "连带责任保证"],
        ["统一社会信用代码", "91310000MA1EXAMPLE", "担保范围", "本金、利息、罚息、违约金及实现债权费用"],
        ["保证期间", "主债务履行期限届满之日起三年", "担保合同编号", "示例担保 2026 字第 0004 号"],
    ], widths=[3.0, 4.6, 2.8, 5.6])
    b.p("担保人发生合并、分立、减资、股权变更或丧失担保能力等情形的，借款人应在五个工作日内书面通知贷款人，"
        "并按贷款人要求提供新的担保或者更换担保人；借款人未按要求提供的，贷款人有权宣布贷款提前到期。")

    b.auto_h(num_h, "提前还款")
    b.p("借款人提前还款的，应提前十五个工作日向贷款人提出书面申请，经贷款人确认后办理。提前还款部分除计收正常利息外，"
        "贷款人有权按照提前还款本金的百分之一计收补偿金。借款人提前还款后，剩余本金及后续还款计划相应调整，贷款人应书面告知借款人。")
    b.p("借款人每年提前还款不得超过两次，每次提前还款金额不得低于人民币一万元；提前还款补偿金由借款人在提前还款时一次性支付，"
        "贷款人不得在正常利息之外另行收取其他费用。借款人通过电子银行渠道办理提前还款的，以电子渠道确认的金额与日期为准。")

    b.auto_h(num_h, "合同的变更、解除与终止")
    b.p("本合同的任何变更应由双方协商一致并以书面形式确认，口头变更不发生效力。贷款人依照本合同约定调整贷款利率、"
        "压降授信额度或者补充贷款发放和支付条件的，应以书面方式通知借款人。")
    b.p("发生下列情形之一的，贷款人有权宣布贷款提前到期并解除本合同：借款人未按约定用途使用贷款；借款人提供虚假材料或隐瞒重要事实；"
        "借款人连续三期或者累计六期未按期足额偿还贷款本息；担保人丧失担保能力且借款人未按贷款人要求提供新的担保。")
    b.p("本合同解除或者终止后，借款人应立即清偿全部借款本金、利息、罚息及其他应付款项；本合同关于争议解决、通知与送达的约定"
        "不因合同解除或者终止而失效。")
    b.p("借款人变更通讯地址、手机号码或者电子邮箱的，应自变更之日起五个工作日内书面通知贷款人；未通知的，"
        "贷款人按本合同载明的联系方式发出的通知视为有效送达。贷款人以短信、电子邮件方式发出的还款提醒，不构成对借款人义务的减免。")

    b.h("第九条 争议解决")
    b.p("本合同履行过程中发生争议的，双方应协商解决；协商不成的，任何一方均可依法向贷款人所在地有管辖权的人民法院提起诉讼。"
        "争议解决期间，双方对无争议部分的履行不受影响。")

    b.h("第十条 合同生效")
    b.p("本合同自借款人签字、贷款人负责人或其授权签署人签署并加盖合同专用章之日起生效。本合同一式两份，借款人、贷款人各执一份，具有同等法律效力。")
    b.caption("表 3  还款计划表（等额本息，共 12 期）")
    b.table(["期数", "还款日", "应还本金（元）", "应还利息（元）", "应还本息合计（元）", "剩余本金（元）"],
            _repayment_rows(200000.0, 0.036, 12), widths=[1.4, 2.6, 2.8, 2.8, 2.8, 3.1], size=9.5)

    rel = "docx/S4-04_变体_表格与自动编号.docx"
    path = os.path.join(STEP4_DIR, rel)
    b.save(path, "S4-04 个人借款合同（表格与自动编号变体）")
    meta = {
        "id": "S4-04",
        "file": rel,
        "source_type": "variant",
        "base": "无（按银行借款合同要素自拟，署名示例银行、虚构当事人）",
        "source_url": "",
        "injections": [],
        "note": ("结构变体：3 张表格（借款要素表、担保人信息表、还款计划表）+ 自动编号混排"
                 "（第一至三条手动“第X条”，第四至八条由 Word numbering 自动生成“第X条”，第五条项下 4 项为自动编号列表，"
                 "第九、十条恢复手动）。供 T1 表格/编号切分与 T2 表内批注锚点使用；条款要素齐备，规则侧应无不合规/疑似缺失。"),
    }
    return meta


# --------------------------------------------------------------------------- 5.4 S4-05 缺条款变体
def build_s4_05():
    b = DocBuilder(header_text=HEADER_SYN,
                   footer_text="示例银行 · 合同审查系统测试样例｜缺条款变体")
    b.note(DECL)
    b.title(BANK, 16)
    b.title("个人借款合同（缺条款测试版）", 20)
    b.center("编号：示例 2026 年借字第 0005 号")
    b.center("借款人：孙示例（虚构人物）")
    b.center(f"贷款人：{BRANCH}")

    b.h("第一条 贷款用途")
    b.p("本合同项下的贷款属于个人消费贷款，贷款用途为借款人及其家庭成员的日常生活消费支出，包括家用电器、家具购置、"
        "旅游、教育等合法消费需求。")
    b.p("借款人不得将贷款用于购买住房、股票、证券、期货、金融衍生品、房地产开发或者金融资产投资，"
        "不得用于法律法规、监管规定和国家政策禁止银行信贷资金投入的其他用途。")
    b.p("借款人应按照本合同约定的用途使用贷款，未经贷款人书面同意不得改变贷款用途，不得挪用贷款。借款人未按约定用途使用贷款的，"
        "贷款人有权停止发放尚未发放的贷款、提前收回已发放的贷款或者解除本合同。")
    b.p("贷款人有权要求借款人提供与贷款用途相关的交易合同、发票或者其他消费凭证，并对贷款资金支付情况进行检查；"
        "借款人应如实提供，不得拒绝、拖延或者提供虚假凭证。")

    b.h("第二条 贷款金额")
    b.p("本合同项下贷款金额为人民币伍拾万元整（小写：￥500,000.00）。贷款金额以借款借据记载的实际放款金额为准；"
        "采用分次发放的，以各次实际发放金额之和为准。")
    b.p("借款人应在贷款人处开立个人结算账户，作为本合同项下贷款资金发放与偿还的账户；该账户信息以借款借据及借款人签署的"
        "账户确认书为准。")

    b.h("第三条 贷款利率与计息")
    b.p("本合同项下贷款利率为浮动利率，以全国银行间同业拆借中心公布的贷款市场报价利率为参考利率，加 50 个基点确定。"
        "首次定价日为实际放款日，此后每个浮动周期届满之日为重新定价日，浮动周期为十二个月。")
    b.p("本合同项下贷款采用单利方法计息，按日计息，日利率＝贷款利率/360，月利率＝贷款利率/12。"
        "利息自实际放款日起计算至借款全部清偿之日止，算头不算尾。")
    b.p("本合同项下贷款按月结息，结息日为每月二十日，付息日为结息日的次日；借款到期日结清全部利息。"
        "借款人应在付息日营业终了前将应付利息存入还款账户。")
    b.p("借款人与贷款人约定，遇国家利率政策调整或者参考利率发生变化的，贷款人有权按照调整后的参考利率确定新的贷款利率，"
        "并以短信、电子邮件或者电子渠道公告的方式通知借款人。")
    b.p("借款人在还款周期内提前偿还部分本金的，该还款周期内采用分段计息：上一还款日至提前还款当日按照原贷款利率计算，"
        "剩余天数按照提前还款后的剩余本金计算。")
    b.p("借款人提前还款的，贷款人有权按照提前还款本金的百分之一收取提前还款补偿金，补偿金与提前还款本金一并支付。")
    b.p("本合同项下贷款利率的加减基点数在浮动周期内保持不变；如遇国家利率政策或者监管规定调整，贷款人有权按照调整后的"
        "加减基点数执行，并提前以短信或者电子渠道公告的方式通知借款人。借款人连续出现逾期三次以上情形的，贷款人有权取消"
        "已给予借款人的利率优惠，自下一个还款周期起按调整后的贷款利率计息。")

    b.h("第四条 贷款的发放与支付")
    b.p("贷款人向借款人发放贷款以下列条件满足为前提：（一）本合同已生效；（二）借款人已提供贷款人认可的用途证明文件；"
        "（三）借款人已开立履行本合同所必需的账户；（四）担保已有效设立。")
    b.p("本合同项下贷款采用受托支付方式的，贷款人根据借款人的提款申请和支付委托，将贷款资金划入借款人指定的、"
        "符合本合同约定用途的交易对手账户；采用自主支付方式的，贷款人将贷款资金划入借款人的个人结算账户，"
        "由借款人自主支付给符合约定用途的交易对手，借款人应按月向贷款人报告贷款资金支付情况。")
    b.p("贷款人有权对贷款资金支付情况实施账户分析、凭证查验和现场调查，借款人应予以配合；借款人拒绝配合或者提供虚假材料的，"
        "贷款人有权停止发放贷款、提前收回已发放的贷款或者解除本合同。")
    b.p("单笔支付金额超过一万元的，借款人应事先向贷款人提交支付申请及用途证明材料；以化整为零方式规避受托支付管理的，"
        "构成借款人在本合同项下的违约事件。")
    b.p("采用自主支付方式的，借款人应于每月十日前向贷款人提交上月贷款资金支付清单及相应凭证，说明资金实际用途；"
        "贷款人审核发现支付用途与约定不符的，有权要求借款人纠正，并有权停止发放尚未发放的贷款或者提前收回已发放的贷款。")

    b.h("第五条 罚息")
    b.p("借款人未按约定日期足额偿还贷款本息的，贷款人对逾期部分按逾期贷款罚息利率按日计收利息，直至全部本息清偿之日止。")
    b.p("借款人未按约定用途使用贷款的，贷款人对挪用部分按挪用贷款罚息利率按日计收利息，直至挪用部分全部清偿之日止。")
    b.p("同一笔贷款既逾期又挪用的，按照罚息利率较高者计收利息；对借款人不能按期支付的利息，贷款人按罚息利率计收复利。")
    b.p("罚息利率为在本合同约定的贷款利率水平上加收 50%，遇重新定价日调整的，自重新定价日起按调整后的罚息利率计息。")
    b.p("按罚息利率计收利息的，计息公式为：利息＝（本金＋应付未付利息）×实际天数×日罚息利率。")

    b.h("第六条 借款人违约事件及处理")
    b.p("发生下列情形之一的，构成借款人在本合同项下违约：（一）借款人未按约定日期足额偿还贷款本息或者应支付的其他费用；"
        "（二）借款人向贷款人提供虚假资料、文件或者信息，隐瞒重要事实；（三）借款人未按约定用途使用贷款或者未按约定方式支付贷款资金；"
        "（四）借款人拒绝配合贷款人对贷款支付及用途情况的检查监督；（五）借款人违反本合同项下其他承诺或者义务；"
        "（六）借款人信用状况恶化，或者发生其他可能影响其履约能力的事件；（七）借款人在与贷款人之间的其他合同项下发生违约事件。")
    b.p("出现前款规定的违约事件时，贷款人有权分别或者同时采取下列措施：（一）要求借款人限期纠正违约行为；"
        "（二）停止发放尚未发放的贷款，提前收回已发放的贷款，宣布贷款本息全部或者部分立即到期；（三）调整贷款利率，压降授信额度，"
        "补充贷款发放和支付条件；（四）要求借款人赔偿因违约给贷款人造成的损失，包括因实现债权而发生的律师费、诉讼费等费用；"
        "（五）依法处分抵（质）押物，要求保证人承担保证责任；（六）以法律、法规规定和本合同约定的其他方式实现债权。")
    b.p("借款人未按约定履行还款义务的，贷款人有权按照实现债权的费用、罚息、利息、本金的顺序依次扣收借款人账户内的款项，"
        "并将扣收情况以短信或者电子渠道方式告知借款人；借款人对扣收金额有异议的，应在收到通知后五个工作日内提出。")
    b.p("借款人发生合并、分立、减资、股权变更或者信用状况恶化等情形的，应在五个工作日内书面通知贷款人；"
        "贷款人认为可能影响其履约能力的，有权要求借款人提供新的担保或者更换担保人。")

    b.h("第七条 合同的变更、解除与终止")
    b.p("本合同的任何变更，须经借款人与贷款人协商一致并签署书面协议；但贷款人依照本合同约定采取的调整贷款利率、"
        "压降授信额度等措施除外。")
    b.p("发生下列情形之一的，贷款人有权解除本合同：（一）借款人连续三期或者累计六期未按期足额偿还贷款本息；"
        "（二）借款人挪用贷款且未在贷款人要求的合理时间内纠正；（三）借款人申请贷款时提供的材料存在虚假记载或者重大遗漏。")
    b.p("本合同解除或者终止的，借款人应立即清偿全部贷款本金、利息、罚息及相关费用；本合同关于争议解决、"
        "通知与送达的条款在合同解除或者终止后继续有效。")

    b.h("第八条 提前还款")
    b.p("借款人提前还款的，应提前十五个工作日向贷款人提出书面申请，经贷款人确认后办理。提前还款部分除计收正常利息外，"
        "贷款人有权按照提前还款本金的百分之一收取补偿金。")
    b.p("借款人提前还款后，贷款人应重新计算后续各期的应还本金及利息，并书面告知借款人；借款人通过电子银行渠道办理提前还款的，"
        "以电子渠道确认的金额与日期为准。")

    b.h("第九条 担保")
    b.p("本合同项下贷款采用保证担保方式，由保证人对本合同项下全部债务承担连带责任保证。担保范围包括借款本金、利息、罚息、"
        "违约金、损害赔偿金以及贷款人实现债权的费用；保证期间为自主债务到期之日起三年。")
    b.p("保证人发生合并、分立、减资或者丧失担保能力等情形的，借款人应按贷款人要求提供新的担保或者更换保证人；"
        "借款人未按要求提供的，贷款人有权宣布贷款提前到期。")

    b.h("第十条 争议解决")
    b.p("本合同履行过程中发生争议的，双方应协商解决；协商不成的，任何一方均可依法向贷款人所在地有管辖权的人民法院提起诉讼。"
        "争议解决期间，双方对无争议部分的履行不受影响。")

    b.h("第十一条 其他约定")
    b.p("借款人确认，其在本合同载明的地址、手机号码、电子邮箱为有效的通知及送达地址；上述信息发生变更的，"
        "借款人应在变更之日起五个工作日内书面通知贷款人，否则贷款人按原方式发出的通知视为送达。")
    b.p("贷款人应按照法律法规规定和本合同约定处理借款人个人信息，借款人有权查阅、复制、更正其个人信息，并可撤回同意；"
        "贷款人超出授权范围处理个人信息的，应承担相应法律责任。")
    b.p("借款人未按期偿还贷款本息的，贷款人有权按照规定向金融信用信息基础数据库报送不良信息，借款人有权就信息准确性提出异议。")
    b.p("本合同的任何条款被认定为无效或者不可执行的，不影响其他条款的效力；双方应以合法有效的条款替代该条款，"
        "使其最大限度地实现双方订立合同时的真实意思。")
    b.p("本合同项下的通知以书面、短信、电子邮件或者电子渠道公告的方式作出；借款人对贷款业务、收费有任何疑问的，"
        "可拨打贷款人客服电话 95XXX 或者前往营业网点咨询、投诉，贷款人将在十五个工作日内予以答复。")

    b.h("第十二条 反洗钱与制裁合规")
    b.p("借款人承诺配合贷款人履行客户身份识别、交易记录保存等反洗钱义务，如实提供交易背景及资金来源信息；"
        "本合同项下贷款不用于洗钱、恐怖融资、逃税、欺诈等非法目的，不违反联合国、中国或者其他需适用的制裁规定。"
        "借款人拒绝配合贷款人开展尽职调查的，贷款人有权停止发放贷款、提前收回已发放贷款并终止业务关系。")

    b.h("第十三条 合同生效")
    b.p("本合同自借款人签字、贷款人负责人或其授权签署人签署并加盖合同专用章之日起生效。本合同一式两份，借款人、贷款人各执一份，具有同等法律效力。")
    b.p("借款人声明：本合同内容经与本人协商并经贷款人充分告知、说明，本人已理解并同意本合同的全部内容，自愿签署本合同。")

    rel = "docx/S4-05_变体_缺条款.docx"
    path = os.path.join(STEP4_DIR, rel)
    b.save(path, "S4-05 个人借款合同（缺条款变体）")
    meta = {
        "id": "S4-05",
        "file": rel,
        "source_type": "variant",
        "base": "无（按银行借款合同要素自拟，署名示例银行、虚构当事人）",
        "source_url": "",
        "injections": [
            {"id": "MISS-01", "summary": "全文不出现“币种/币别”“期限”“还款方式/还款安排”，且不出现“年化利率/年利率”",
             "expected_rule": ["BLOAN-001", "BLOAN-002", "BGEN-014"]},
        ],
        "note": ("缺失类变体：删去币种、期限、还款方式、年化利率等要素，用于缺失类规则命中"
                 "（BLOAN-001 必备要素、BLOAN-002 核心条款、BGEN-014 明示年化利率）；"
                 "利率/罚息/挪用救济/变更解除/争议解决/违约救济等其余要素保留，must_not_hit 为应保持通过的要点。"),
    }
    return meta


# --------------------------------------------------------------------------- 5.5 S4-06 超长条款变体
DEFINITIONS = [
    ("贷款人", "指与本合同借款人签订本合同并按本合同约定向借款人提供贷款的" + BRANCH + "，包括其依法授权的分支机构及承接本合同项下权利义务的机构"),
    ("借款人", "指在本合同签署页签字并向贷款人申请、使用本合同项下贷款并按期偿还贷款本息的自然人，包括其合法继承人及遗产管理人"),
    ("共同借款人", "指在本合同签署页共同签字并对本合同项下全部债务承担连带还款责任的自然人；共同借款人之间就本合同项下债务承担连带责任，贷款人有权向其中任意一人或者数人主张全部债权"),
    ("担保人", "指为本合同项下债务提供保证、抵押或者质押担保的第三人，包括保证人、抵押人、出质人及其合法承继人"),
    ("保证人", "指与贷款人签订保证合同，为本合同项下债务提供连带责任保证的法人、非法人组织或者自然人"),
    ("抵押人", "指以有权处分的财产为本合同项下债务设定抵押担保的借款人本人或者第三人，抵押人应保证对抵押财产享有所有权或者处分权"),
    ("出质人", "指以有权处分的权利或者动产为本合同项下债务设定质押担保的借款人本人或者第三人"),
    ("担保合同", "指保证人、抵押人、出质人与贷款人为担保本合同项下债务履行而另行签订的保证合同、抵押合同、质押合同及其他担保文件，担保合同为本合同不可分割的组成部分"),
    ("主合同", "指本合同及其有效修订、补充文件；担保合同所担保的主债权即贷款人依据本合同向借款人发放贷款而形成的债权"),
    ("贷款", "指贷款人依据本合同向借款人发放的、以人民币计价并约定还本付息的人民币贷款资金"),
    ("借款借据", "指借款人向贷款人提款时签署的、载明实际放款金额、放款日期、到期日及执行利率的书面凭证，借款借据为本合同的有效组成部分，与本合同具有同等法律效力"),
    ("贷款金额", "指本合同约定的贷款本金数额，以借款借据记载的实际放款金额为准；分次发放的，以各次实际发放金额之和为准"),
    ("放款日", "指贷款人将本合同项下贷款资金划出贷款人账户之日的日期，以贷款人会计系统记载为准"),
    ("到期日", "指本合同约定的借款人应清偿全部贷款本息的最后一日，包括贷款人依约宣布贷款提前到期之日"),
    ("计息期间", "指自放款日起至借款本息全部清偿之日止的期间，按实际天数计算，算头不算尾"),
    ("执行利率", "指按照本合同约定适用的贷款利率，包括首次定价日确定的利率及重新定价日调整后的利率"),
    ("参考利率", "指全国银行间同业拆借中心公布的贷款市场报价利率，或者经贷款人与借款人书面确认的其他参考利率"),
    ("定价日", "指确定执行利率的日期，包括首次定价日与重新定价日；首次定价日为实际放款日，重新定价日为浮动周期届满后的对应日"),
    ("浮动周期", "指相邻两个重新定价日之间的期间，本合同项下浮动周期为十二个月；借款人可依约申请调整浮动周期，经贷款人同意后以书面方式确认"),
    ("重新定价日", "指浮动周期届满后确定新的执行利率之日；如遇非工作日，则顺延至下一个工作日，顺延期间仍按原执行利率计息"),
    ("加点", "指在参考利率基础上增加的百分点数值，以基点表示，一个基点等于零点零一个百分点；减点按同一口径以负值表示"),
    ("罚息", "指借款人在逾期或者挪用贷款等违约情形下，按照罚息利率加收的利息，包括逾期罚息与挪用罚息"),
    ("罚息利率", "指在本合同执行利率基础上加收百分之五十确定的利率；遇重新定价日调整的，自重新定价日起按调整后的执行利率重新计算"),
    ("复利", "指对借款人不能按期支付的利息，按照罚息利率按日计收的利息"),
    ("受托支付", "指贷款人根据借款人的提款申请和支付委托，将贷款资金划入借款人指定的、符合本合同约定用途的借款人交易对手账户的支付方式"),
    ("自主支付", "指贷款人将贷款资金发放至借款人账户，由借款人自主支付给符合本合同约定用途的借款人交易对手的支付方式"),
    ("还款账户", "指借款人在贷款人处开立的、用于偿还本合同项下贷款本息的个人结算账户，即账号为 6222 **** 0001 的账户"),
    ("还款日", "指本合同约定的每期应偿还贷款本息的日期；当月没有对应日的，以当月最后一日为还款日"),
    ("还款周期", "指两个相邻还款日之间的期间，在计算时包含前一个还款日，不包括后一个还款日"),
    ("应还本息", "指借款人依本合同约定应偿还的贷款本金与利息之和，包括逾期利息、罚息、复利及应付款项"),
    ("提前还款", "指借款人在到期日之前提前偿还部分或者全部贷款本金的行为；提前还款须经贷款人书面确认后方可办理"),
    ("提前还款补偿金", "指借款人提前还款时按照提前还款本金的百分之一计算的补偿费用，与提前还款本金一并支付"),
    ("违约事件", "指本合同约定的任一借款人违约情形，包括逾期还款、挪用贷款、提供虚假材料及违反承诺等"),
    ("通知", "指贷款人以书面、短信、电子邮件或者电子渠道公告等方式向借款人发出的意思表示"),
    ("送达", "指贷款人按本合同载明的地址、手机号码或者电子邮箱发出通知并依法产生送达效力的行为"),
    ("关联方", "指与借款人存在控制关系、共同控制关系或者重大影响的法人、非法人组织及自然人"),
    ("工作日", "指中华人民共和国法定工作日，不包括法定节假日和公休日"),
]


_DEF_EXTRA = [
    "本合同中凡使用该术语的，均按本条约定理解；本条未作约定的，按法律法规、监管规定及行业惯例理解。",
    "该定义适用于本合同正文、全部附件及双方另行签署的补充协议，不因条款标题或者表述方式的不同而改变。",
    "双方确认已就该术语的含义达成一致；法律法规、监管规定对该术语另有规定的，从其规定。",
    "该术语用于本合同任何条款时均具有同一含义，不因合同部分条款无效、被撤销或者被解除而受影响。",
]


def _long_clause_elements():
    """第二条（超长条款）的段落：定义 + 计息/还款细则（并入）+ 罚则 + 附件清单 + 特别规则。"""
    paras = []
    paras.append("一、定义与解释：除本合同另有约定外，下列术语在本合同及其附件、补充协议中具有如下含义；"
                 "本合同中未定义的术语，按照法律法规、监管规定及银行业惯例理解。")
    for i, (term, desc) in enumerate(DEFINITIONS, start=1):
        paras.append(f"（{i}）“{term}”{desc}。{_DEF_EXTRA[(i - 1) % len(_DEF_EXTRA)]}")
    paras.append("二、计息与结息细则：（一）本合同项下贷款利率为采用单利方法计算的年化利率，日利率＝年利率/360，月利率＝年利率/12；"
                 "计息期间按实际天数计算，算头不算尾。（二）本合同项下贷款利率如为浮动利率，首次定价日为实际放款日，"
                 "重新定价日为下一个浮动周期的首日；各浮动周期内采用加减基点定价，贷款利率＝各定价日采用的参考利率＋所加基点"
                 "或者贷款利率＝各定价日采用的参考利率－所减基点。（三）参考利率为全国银行间同业拆借中心公布的贷款市场报价利率；"
                 "如遇国家利率政策变化导致参考利率调整或者取消，贷款人有权在法律及监管政策允许的范围内确定参考利率的变更事宜，"
                 "并提前以网点公告或者短信方式通知借款人。（四）本合同项下贷款利率如为固定利率，在贷款期限内保持不变，"
                 "定价日为实际放款日，贷款期限内无重新定价。（五）结息日为付息日的前一日，付息日与还款日为同一日；"
                 "若最后一期到期日不在付息日，则该贷款的最后一期到期日为付息日。（六）罚息利率在本合同约定贷款利率基础上加收百分之五十，"
                 "贷款逾期后涉及重新定价日的，自重新定价日起按调整后的罚息利率计息。（七）按罚息利率计收利息的，"
                 "计息公式为：利息＝（本金＋应付未付利息）×实际天数×日罚息利率。")
    paras.append("三、还款细则：（一）借款人可选择等额本息还款、等额本金还款、按期还息到期一次还本或者双方书面约定的其他还款方式；"
                 "各期应还本金＝全部贷款金额÷还款总期数，各期应还利息＝上期还款后剩余本金×适用利率×本期计息期限。"
                 "（二）前款所称适用利率指本合同约定的还款周期内适用的贷款利率，以年/月/日利率为单位，日利率＝年利率/360，月利率＝年利率/12；"
                 "计息期限以还款日为基准，对年对日、对月对日的视为整年或者整月。（三）借款人应自发放贷款后首期还款日开始按期还款，"
                 "后续还款日为首期还款日在后续各期当月的对应日，当月没有对应日的，则以当月最后一日为当期还款日。"
                 "（四）如遇参考利率调整、加减基点数调整或者贷后变更（包括但不限于提前还款、担保条件变更、利率变更等）等可能影响贷款计息金额"
                 "或者贷款利率的情况，将重新计算后续应还本息金额；如在一个还款周期之中贷款利率发生调整，该还款周期内采用分段计息。"
                 "（五）借款人应在贷款人处开立账户作为本合同项下贷款的指定还款账户，并保证在每期还款日的前一日以所借币种存入当期足额还本付息的款项，"
                 "授权贷款人于还款日从该账户中直接扣收应还贷款本息。（六）还款日、还款方式、还款账户信息等具体约定见第一条借款要素表。")
    paras.append("四、违约责任与救济：（一）下列事件之一即构成或者视为借款人在本合同项下违约：1.向贷款人提供虚假资料、文件、信息"
                 "或者隐瞒重要事实；2.未按期归还贷款本息或者应支付的其他费用；3.未按约定方式支用贷款资金或者未按约定用途使用贷款；"
                 "4.未按约定定期向贷款人报告或者告知贷款资金支付情况，或者拒绝接受并配合贷款人对包括贷款支付及用途等情况的信贷检查和监督；"
                 "5.发生抵（质）押物毁损或者价值减少的情形，借款人不按贷款人的要求恢复抵（质）押物的价值也不提供其他担保；"
                 "6.发生贷款人认为可能影响借款人或者担保人的经济状况或者履约能力的事件，要求借款人提供新的担保、更换保证人，借款人拒绝；"
                 "7.借款人、担保人死亡或者被宣告死亡、失踪或者被宣告失踪，或者成为限制民事行为能力人、丧失民事行为能力而无继承人、"
                 "受遗赠人、监护人或者财产代管人；8.借款人违反本合同中关于当事人权利义务的其他约定；9.借款人在与贷款人之间的其他合同项下发生违约事件；"
                 "10.向贷款人申请提供适当简化的受托支付交易证明材料，但相关材料不真实、不完整或者存在误导；11.以化整为零方式规避受托支付；"
                 "12.借款人信用状况恶化；13.担保人违反担保合同的约定，或者在与贷款人之间的其他合同项下发生违约事件；"
                 "14.在本合同中所做的声明不真实或者违反其在本合同中所做的承诺。（二）出现前款规定的违约事件时，贷款人有权分别或者同时采取下列措施："
                 "1.要求借款人限期纠正其违约行为；2.宣布本合同项下贷款本息全部或者部分提前到期；3.全部、部分中止或者终止受理借款人在其他合同项下的业务申请，"
                 "对于尚未发放的贷款全部、部分中止或者终止发放；4.调整贷款支付方式、调整贷款利率、压降授信额度、补充贷款发放和支付条件；"
                 "5.宣布借款人在其他合同项下尚未偿还的贷款本息和其他应付款项全部或者部分立即到期；6.终止或者解除本合同；"
                 "7.要求借款人赔偿因其违约而给贷款人造成的损失，包括因实现债权而导致的律师费、诉讼费等相关费用损失；"
                 "8.经事先书面通知借款人后，从本合同约定的还款账户中扣划款项用于清偿贷款本息；9.依法处分抵（质）押物；10.要求保证人承担保证责任；"
                 "11.行使其他担保物权；12.贷款人认为必要的其他措施。")
    paras.append("五、附件清单：本合同的附件包括：附件一《借款要素表》；附件二《还款计划表》；附件三《担保人信息表》；"
                 "附件四《借款人告知与确认事项》；附件五《个人信贷信息查询及报送授权书》；附件六《个人信息授权书》；"
                 "附件七《送达地址确认书》；附件八《提前还款申请书（格式）》。上述附件与本合同正文具有同等法律效力；"
                 "附件与正文不一致的，以正文为准；附件之间不一致的，以形成时间在后的为准。")
    paras.append("六、其他特别约定：本合同未尽事宜，双方可另行签订补充协议；补充协议与本合同具有同等法律效力。"
                 "本合同中任何条款被认定为无效或者不可执行的，不影响其他条款的效力。借款人确认已完整阅读并理解本条全部内容，"
                 "特别是加粗、加下划线或者以其他显著方式标识的条款，贷款人已应借款人要求作出说明。")
    paras.append("七、通知与送达细则：（一）本合同项下贷款人向借款人发出的通知、催收函、提前到期通知书等文件，可以书面、短信、"
                 "电子邮件、电子渠道公告或者上门送达等方式作出，以本合同载明的通讯地址、手机号码、电子邮箱为送达地址。"
                 "（二）以邮寄方式送达的，自邮件签收或者退回之日视为送达；以短信、电子邮件方式送达的，自发送成功之日视为送达；"
                 "以电子渠道公告方式送达的，自公告发布之日视为送达。（三）借款人变更通讯地址、手机号码或者电子邮箱的，"
                 "应自变更之日起五个工作日内书面通知贷款人；未通知的，贷款人按原地址、号码、邮箱发出的通知仍视为有效送达。"
                 "（四）因借款人提供的送达地址不准确、拒收或者未及时告知变更等原因导致文件未能实际接收的，"
                 "由此产生的法律后果由借款人承担。")
    paras.append("八、个人信息处理规则：（一）贷款人为订立和履行本合同、进行贷款审批、发放、贷后管理、风险控制及异议处理，"
                 "依据法律法规和监管规定处理借款人的身份信息、联系方式、职业信息、收入与财产信息、征信信息、账户信息及交易信息。"
                 "（二）贷款人处理借款人个人信息遵循合法、正当、必要和诚信原则，处理目的、方式、范围以《个人信息授权书》的约定为准，"
                 "不超越授权范围处理。（三）贷款人向外包服务机构或者受托催收机构提供借款人个人信息的，应当取得借款人的单独同意，"
                 "并以书面协议约定处理目的、处理方式、信息种类、保护措施及双方权利义务，受托方不得超出约定处理个人信息。"
                 "（四）借款人有权查阅、复制、更正、补充其个人信息，有权撤回同意；撤回同意不影响撤回前基于同意已进行的处理活动的效力。"
                 "（五）贷款人采取加密、去标识化、访问控制等安全措施保护借款人个人信息，发生或者可能发生信息泄露、篡改、丢失的，"
                 "应立即采取补救措施并依法告知借款人和监管部门。")
    paras.append("九、反洗钱与制裁合规：（一）借款人承诺配合贷款人履行客户身份识别、受益所有人识别、交易记录保存以及大额交易和"
                 "可疑交易报告等反洗钱义务，如实提供身份资料、交易背景及资金来源信息，并在前述信息发生变更时及时更新。"
                 "（二）借款人承诺本合同项下贷款不用于洗钱、恐怖融资、大规模杀伤性武器扩散融资、逃税、欺诈等非法目的，"
                 "交易不违反联合国、中国或者其他需适用的制裁规定。（三）借款人拒绝配合贷款人开展尽职调查，"
                 "或者贷款人有合理理由怀疑借款人涉嫌洗钱、恐怖融资或者违反制裁规定的，贷款人有权中止或者终止发放贷款、"
                 "提前收回已发放贷款并终止业务关系。")
    paras.append("十、借款人确认事项清单：1.已仔细阅读并理解本合同全部条款；2.已如实填写个人信息并签署借款借据；"
                 "3.已知悉逾期罚息、挪用罚息及复利的计收规则；4.已知悉提前还款的申请程序及补偿金标准；"
                 "5.已知悉贷款人将按规定向金融信用信息基础数据库报送信贷信息；6.已知悉委托第三方催收的告知规则及个人信息保护要求；"
                 "7.已知悉将贷款资金用于禁止性用途的违约责任；8.已自主选择保险机构及保险产品，未被强制搭售；"
                 "9.已知悉电子渠道操作的效力及风险；10.已留存贷款人客服及投诉渠道；11.已核对借款要素表与还款计划表；"
                 "12.确认送达地址及联系方式真实有效；13.已知悉利率调整、重新定价及分段计息的计算方式；"
                 "14.已知悉贷款人有权对贷款资金支付情况进行检查监督；15.已知悉担保人发生重大变化时的通知义务；"
                 "16.已知悉贷款人调整贷款利率、压降授信额度的情形及通知方式；17.已知悉个人信息查阅、更正及撤回同意的途径；"
                 "18.已收到本合同附件清单所列全部文件。")
    paras.append("十一、送达地址与电子送达特别确认：借款人确认本合同载明的通讯地址、手机号码、电子邮箱为其本人实际使用并有效的"
                 "送达地址与电子送达方式。贷款人或者人民法院、仲裁机构通过上述手机号码以短信方式、通过上述电子邮箱以电子邮件方式"
                 "发送的还款提醒、逾期催告、提前到期通知以及诉讼、仲裁文书，自发送成功之日视为送达；借款人拒收、退订或者未及时查看的，"
                 "不影响送达效力。借款人变更上述信息未依约通知贷款人的，原地址、号码、邮箱仍为有效送达地址与送达方式。"
                 "本条约定为独立存在的条款，不因本合同其他条款无效、被撤销或者被解除而失效。")
    paras.append("十二、贷款资金用途与支付合规承诺：借款人承诺本合同项下贷款资金仅用于第一条载明的用途，不用于购买住房、股票、"
                 "证券、期货、金融衍生品、房地产开发或者金融资产投资，不用于归还其他金融机构贷款或者民间借贷，"
                 "不用于任何法律法规、监管规定和国家政策禁止信贷资金投入的领域；贷款资金支付给借款人交易对手后，"
                 "借款人不得以任何方式将资金回流至本人或者其关联方账户。借款人违反前述承诺的，构成违约事件，"
                 "贷款人有权停止发放尚未发放的贷款、提前收回已发放的贷款并宣布贷款立即到期。")
    return paras


def build_s4_06():
    b = DocBuilder(header_text=HEADER_SYN,
                   footer_text="示例银行 · 合同审查系统测试样例｜超长条款变体")
    b.note(DECL)
    b.title(BANK, 16)
    b.title("个人借款合同（超长条款测试版）", 20)
    b.center("编号：示例 2026 年借字第 0006 号")
    b.center("借款人：周示例（虚构人物）")
    b.center(f"贷款人：{BRANCH}")

    b.h("第一条 借款要素")
    b.p("1、本合同项下业务品种为个人贷款中的个人消费贷款，贷款币种为人民币，贷款金额为人民币伍拾万元整（小写：￥500,000.00），"
        "以借款借据记载的实际放款金额为准。")
    b.p("2、贷款期限为三十六个月，自实际放款日起算；贷款用途为借款人家庭装修及耐用消费品购置，不得用于购房、股票、证券投资、"
        "房地产开发等法律法规禁止的用途。")
    b.p("3、本合同项下贷款利率、计息与结息、还款方式、罚息以及双方的其他权利义务，除本条约定外，适用第二条的约定。")

    b.h("第二条 定义、计息与还款细则（含罚则与附件）")
    for t in _long_clause_elements():
        b.p(t)

    b.h("第三条 贷款发放与支付")
    b.p("1、贷款人向借款人发放贷款以满足下列条件为前提：本合同已生效；相应的担保合同已生效、担保已有效设定；"
        "借款人已提供贷款人认可的贷款用途证明文件；借款人已开立履行本合同所必需的账户；采用受托支付方式的，"
        "借款人已提供拟将贷款转入交易对手账户信息的授权材料。")
    b.p("2、采用贷款人受托支付方式的，借款人同意并授权贷款人将贷款划入借款人指定的、符合本合同约定用途的交易对手账户；"
        "采用借款人自主支付方式的，贷款人将全部贷款划入借款人在贷款人处开立的个人银行结算账户，由借款人自主支付给符合约定用途的交易对手。")
    b.p("3、贷款人有权对贷款资金支付情况进行检查，借款人应予以配合；以化整为零方式规避受托支付的，构成违约事件，贷款人有权停止发放贷款。")

    b.h("第四条 提前还款")
    b.p("1、借款人申请提前还款，应符合贷款人相关条件；提前还款的，应提前十五个工作日向贷款人提出书面申请，经双方协商同意后办理。")
    b.p("2、对于提前还款部分，除计收正常利息外，贷款人有权按照提前还款本金的百分之一计收违约金；提前还款后，"
        "贷款人应重新计算后续各期应还本息并书面告知借款人。")

    b.h("第五条 担保")
    b.p("1、本合同项下借款采用保证担保方式，保证人对本合同项下全部债务承担连带责任保证。担保范围包括借款本金、利息、罚息、复利、"
        "违约金、损害赔偿金以及贷款人实现债权的费用；保证期间为主债务履行期限届满之日起三年。")
    b.p("2、若借款人或担保人发生贷款人认为可能影响其履约能力的事件，或者担保合同变为无效、被撤销或者解除，"
        "贷款人有权要求借款人提供新的担保或者更换担保人。")

    b.h("第六条 争议解决")
    b.p("凡因履行本合同而产生的一切争议、纠纷，双方应通过协商解决；协商不成时，任何一方均可依法向贷款人所在地有管辖权的人民法院起诉。"
        "在争议解决期间，若该争议不影响本合同其他条款的履行，则该其他条款应继续履行。")

    b.h("第七条 合同生效")
    b.p("本合同自借款人签字、贷款人负责人或其授权签署人签署并加盖合同专用章之日起生效。本合同一式两份，借款人、贷款人各执一份，"
        "具有同等法律效力。")

    rel = "docx/S4-06_变体_超长条款.docx"
    path = os.path.join(STEP4_DIR, rel)
    b.save(path, "S4-06 个人借款合同（超长条款变体）")
    meta = {
        "id": "S4-06",
        "file": rel,
        "source_type": "variant",
        "base": "无（按银行借款合同要素自拟，署名示例银行、虚构当事人）",
        "source_url": "",
        "injections": [],
        "note": ("超长条款变体：第二条合并定义（37 条）、计息与还款细则、违约罚则与附件清单，单条超过 8,000 字；"
                 "其余条款保持简短。供 T3 上下文预算、锚点不截断、长条款节选用。条款要素齐备，规则侧应无不合规/疑似缺失。"),
    }
    return meta


BUILDERS = [build_s4_01, build_s4_02, build_s4_03, build_s4_04, build_s4_05, build_s4_06]


# =========================================================================== 6. manifest 与命令行
def _manifest_entry(meta, base):
    sid = meta["id"]
    design = DESIGN[sid]
    entry = {
        "id": sid,
        "file": meta["file"],
        "source_type": meta["source_type"],
        "base": meta["base"],
        "source_url": meta["source_url"],
        "injections": meta.get("injections", []),
        "expected": {
            "rule": sorted(cid for cid, _, _ in base["problems"]),
            "llm": list(design.get("llm", [])),
        },
        "must_not_hit": list(design.get("must_not_hit", [])),
        "pages_est": base["pages"],
        "sha256": _sha256(os.path.join(STEP4_DIR, meta["file"])),
        "note": meta["note"] + f"（回读统计：段落 {base['paragraphs']}、表格单元格 {base['table_cells']}、"
                               f"切分条款 {base['clauses']}、字数 {base['chars']}，条款编号 {base['classify'].primary or '?'}、"
                               f"选包 {'+'.join(base['packs'])}）",
    }
    return entry


def _validate(meta, base):
    """样例规模/结构断言（不依赖 manifest，生成时即检查）。"""
    sid, bad = meta["id"], []
    res = base["classify"]
    if res.gate != "合同" or res.primary != "bank_loan":
        bad.append(f"类型识别异常：gate={res.gate} primary={res.primary}")
    if sid == "S4-02" and (base["pages"] < 20 or base["paragraphs"] < 100):
        bad.append(f"主样例规模不足：pages={base['pages']} paras={base['paragraphs']}")
    if sid == "S4-04" and (base["table_cells"] < 24 or len([n for n in base["auto_nums"] if n.startswith("第")]) < 5):
        bad.append(f"表格/自动编号不足：cells={base['table_cells']} nums={base['auto_nums'][:8]}")
    if sid == "S4-05":
        leaked = [w for w in ("币种", "币别", "期限", "还款方式", "还款安排", "年利率", "年化利率", "年化")
                  if w in base["all_text"]]
        if leaked:
            bad.append(f"缺条款样例仍含禁用要素词：{leaked}")
    if sid == "S4-06" and base["max_clause"] < 8000:
        bad.append(f"超长条款不足 8000 字：max_clause={base['max_clause']}")
    return bad


def generate():
    os.makedirs(OUT_DIR, exist_ok=True)
    samples, warns = [], []
    for fn in BUILDERS:
        meta = fn()
        base = baseline(os.path.join(STEP4_DIR, meta["file"]))
        design = DESIGN[meta["id"]]
        got = sorted(cid for cid, _, _ in base["problems"])
        if got != sorted(design["rule"]):
            warns.append(f"{meta['id']}: 基线命中 {got} 与设计 {sorted(design['rule'])} 不一致")
        bad_mnh = sorted(set(got) & set(design.get("must_not_hit", [])))
        if bad_mnh:
            warns.append(f"{meta['id']}: 命中 must_not_hit {bad_mnh}")
        for b in _validate(meta, base):
            warns.append(f"{meta['id']}: {b}")
        samples.append(_manifest_entry(meta, base))
        print(f"[{meta['id']}] pages_est={base['pages']} chars={base['chars']} paras={base['paragraphs']} "
              f"clauses={base['clauses']} max_clause={base['max_clause']} "
              f"type={base['classify'].primary}/{base['classify'].confidence} "
              f"packs={'+'.join(base['packs'])} problems={[(c, s) for c, _, s in base['problems']]}")
    data = {
        "version": 1,
        "updated": "2026-12-18",
        "generator": "tools/make_docx_samples.py",
        "note": ("合成样例真值清单（T0'）。file 相对本文件所在目录；sha256 为 DOCX 摘要；pages_est 按宋体小四、1.5 倍行距估算。"
                 "expected.rule：无模型基线（规则方法 + use_llm=False）下判为“不合规/疑似缺失”的要点 ID，自动断言只看这一项；"
                 "must_not_hit：不允许出现在问题清单里的要点 ID；expected.llm：开模型时的观察对照项（不设硬门槛）。"
                 "真值边界：S4-02/03/05 只证明已知问题能否被命中、修复后是否不再报，不代表行内真实合同的召回率/误报率。"),
        "samples": samples,
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8", newline="\n") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, default_flow_style=False, width=140)
    print(f"manifest → {MANIFEST_PATH}（{len(samples)} 份样例）")
    for w in warns:
        print("WARN " + w)
    return 0 if not warns else 2


def check():
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    problems = []
    for s in data.get("samples", []):
        sid = s["id"]
        path = os.path.join(STEP4_DIR, s["file"])
        if not os.path.exists(path):
            problems.append(f"{sid}: 文件不存在 {s['file']}")
            continue
        sha = _sha256(path)
        if sha != s["sha256"]:
            problems.append(f"{sid}: sha256 不一致（manifest {s['sha256'][:12]}… 实际 {sha[:12]}…）")
        base = baseline(path)
        got = sorted(cid for cid, _, _ in base["problems"])
        if got != sorted(s["expected"]["rule"]):
            problems.append(f"{sid}: expected.rule 不一致（manifest {s['expected']['rule']} 实际 {got}）")
        bad = sorted(set(got) & set(s.get("must_not_hit") or []))
        if bad:
            problems.append(f"{sid}: 命中 must_not_hit {bad}")
        if base["pages"] != s["pages_est"]:
            problems.append(f"{sid}: pages_est 不一致（manifest {s['pages_est']} 实际 {base['pages']}）")
        print(f"[{sid}] ok? sha={sha[:10]} pages={base['pages']} clauses={base['clauses']} rule={got}")
    if problems:
        print("CHECK FAILED:")
        for p in problems:
            print("  -", p)
        return 1
    print("CHECK OK：6 份样例与 manifest 一致")
    return 0


def show():
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    for s in data.get("samples", []):
        path = os.path.join(STEP4_DIR, s["file"])
        base = baseline(path)
        print(f"\n===== {s['id']} {s['file']}  pages={base['pages']} chars={base['chars']} "
              f"paras={base['paragraphs']} clauses={base['clauses']}")
        res = base["classify"]
        print(f"  类型识别：gate={res.gate} domain={res.domain} primary={res.primary} conf={res.confidence} "
              f"source={res.source} packs={base['packs']}")
        for f in base["findings"]:
            if f.method == "llm" and f.status == "需人工确认":
                continue
            if f.status in ("不合规", "疑似缺失") or f.method != "llm":
                flag = "!!" if f.status in ("不合规", "疑似缺失") else "  "
                print(f"  {flag} {f.cid} [{f.level}] {f.status}  {f.title[:28]}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="T0' 合成样例工厂（6 份 DOCX + manifest）")
    ap.add_argument("--check", action="store_true", help="不写文件：核对已有产物与 manifest 一致")
    ap.add_argument("--show", action="store_true", help="打印每份样例的无模型基线明细")
    args = ap.parse_args(argv)
    if args.show:
        return show()
    if args.check:
        return check()
    return generate()


if __name__ == "__main__":
    sys.exit(main())
