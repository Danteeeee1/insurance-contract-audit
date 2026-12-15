#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《保险合同条款智能预审助手 · 项目简介》PDF。

数据（法规依据数、要点包数、要点数、风险分布）实时从 data/*.yaml 读取，
保证简介与实际系统一致；文字内容在本文件内维护。

运行：python tools/make_intro_pdf.py
输出：docs/项目简介_保险合同智能预审助手_v0.1.pdf
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from typing import List, Sequence

import pymupdf as fitz

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

VERSION = "v0.2"
DATE = "2026-12-16"

FONT_R = "C:/Windows/Fonts/msyh.ttc"
FONT_B = "C:/Windows/Fonts/msyhbd.ttc"

PW, PH = 595.28, 841.89
M_L, M_R, M_T, M_B = 58.0, 58.0, 74.0, 62.0
AVAIL = PW - M_L - M_R

# 配色（与界面同源：深蓝主色、风险红、中性灰）
NAVY = (0.09, 0.20, 0.36)
NAVY_L = (0.42, 0.55, 0.72)
RED = (0.68, 0.16, 0.11)
INK = (0.15, 0.18, 0.22)
MUTED = (0.42, 0.46, 0.51)
LINE = (0.86, 0.88, 0.90)
BAND = (0.955, 0.965, 0.975)
WHITE = (1, 1, 1)

DOC_TITLE = "保险合同条款智能预审助手"

# 项目成员（封面署名；与 README 团队成员一致）
TEAM = ["刘宗佑", "乔昱皓", "曹敬雨"]

# 行首禁则：这些字符不允许出现在行首（中文排版避头尾）
NO_START = set("。，、；：？！）】》」』〕｝”’%~～·…")
# 行尾禁则：这些字符不允许落在行尾，否则会与后续内容割裂
NO_END = set("“‘（【《「『〔｛")


def cn_quotes(s: str) -> str:
    """把成对的 ASCII 引号转为中文引号，避免与中文排版规则冲突。"""
    if '"' not in s:
        return s
    out, opening = [], True
    for ch in s:
        if ch == '"':
            out.append("“" if opening else "”")
            opening = not opening
        else:
            out.append(ch)
    return "".join(out)


# ---------------------------------------------------------------- 排版引擎
def no_break_ranges(s: str) -> List[tuple]:
    """返回成对引号/括号覆盖的区间，这些区间内部不应断行。"""
    pairs = {"“": "”", "‘": "’", "（": "）", "《": "》", "「": "」", "『": "』", "【": "】"}
    stack, out = [], []
    for i, ch in enumerate(s):
        if ch in pairs:
            stack.append((ch, i))
        elif stack and pairs.get(stack[-1][0]) == ch:
            _, a = stack.pop()
            out.append((a, i + 1))
    return out


class Doc:
    def __init__(self):
        self.doc = fitz.open()
        self.fr = fitz.Font(fontfile=FONT_R)
        self.fb = fitz.Font(fontfile=FONT_B)
        self.page = None
        self.y = 0.0
        self.no = 0
        self._pending_h1 = None

    # ---- 基础度量 ----
    def w(self, text: str, size: float, bold: bool = False) -> float:
        return (self.fb if bold else self.fr).text_length(text, size)

    def wrap(self, text: str, size: float, max_w: float, bold: bool = False) -> List[str]:
        """按宽度断行。中文逐字可断；引号内不拆、英文词不断、行首行尾避头尾。"""
        out: List[str] = []
        for para in cn_quotes(str(text)).split("\n"):
            n = len(para)
            if n == 0:
                out.append("")
                continue
            ranges = no_break_ranges(para)
            pos = 0
            while pos < n:
                i = pos + 1
                while i < n and self.w(para[pos:i + 1], size, bold) <= max_w:
                    i += 1
                cut = i
                if cut < n:
                    # 引号/括号内不断行
                    for a, b in ranges:
                        if a < cut < b and a > pos:
                            cut = a
                            break
                    # 英文词中间回退到空格
                    if cut == i and cut > pos:
                        prev = para[cut - 1]
                        if prev.isascii() and (prev.isalnum() or prev in "%."):
                            sp = para.rfind(" ", pos, cut)
                            if sp > pos and cut - sp <= 14:
                                cut = sp
                    if cut <= pos:
                        cut = min(pos + 1, n)
                    # 避头尾：行首禁则并入本行、行尾禁则退回本行
                    while cut < n and para[cut] in NO_START:
                        cut += 1
                    while cut > pos + 1 and para[cut - 1] in NO_END:
                        cut -= 1
                out.append(para[pos:cut] if cut < n else para[pos:cut].rstrip())
                pos = cut
                while pos < n and para[pos] == " ":
                    pos += 1
        return out or [""]

    # ---- 页面骨架 ----
    def new_page(self, header: bool = True):
        self.page = self.doc.new_page(width=PW, height=PH)
        self.page.insert_font(fontname="myr", fontfile=FONT_R)
        self.page.insert_font(fontname="myb", fontfile=FONT_B)
        if self.no > 0:
            self.page.draw_rect(fitz.Rect(0, 0, PW, 3.2), color=None, fill=NAVY)
            t = f"{DOC_TITLE} · 项目简介 {VERSION}"
            tw = self.w(t, 7.6)
            self.page.insert_text((PW - M_R - tw, 26), t, fontsize=7.6,
                                  fontname="myr", color=MUTED)
            self.page.draw_line(fitz.Point(M_L, 36), fitz.Point(PW - M_R, 36),
                                color=LINE, width=0.5)
        # 页脚
        self.page.draw_line(fitz.Point(M_L, PH - 46), fitz.Point(PW - M_R, PH - 46),
                            color=LINE, width=0.5)
        self.page.insert_text((M_L, PH - 34), f"{VERSION} · {DATE}",
                              fontsize=7.6, fontname="myr", color=MUTED)
        if self.no > 0:
            num = str(self.no)
            nw = self.w(num, 8.4)
            self.page.insert_text((PW - M_R - nw, PH - 34), num,
                                  fontsize=8.4, fontname="myr", color=MUTED)
        self.no += 1
        self.y = M_T

    def ensure(self, h: float):
        if self.y + h > PH - M_B:
            self.new_page()

    # ---- 文本块 ----
    def text(self, s: str, size: float = 9.8, bold: bool = False, color=INK,
             leading: float = 1.62, indent: float = 0.0, gap_before: float = 0.0,
             gap_after: float = 0.0, max_w: float = None):
        self._flush_h1(size * leading * 1.8)
        self.y += gap_before
        lh = size * leading
        maxw = (max_w if max_w else AVAIL) - indent
        for ln in self.wrap(s, size, maxw, bold):
            self.ensure(lh)
            self.page.insert_text((M_L + indent, self.y + size * 0.92), ln,
                                  fontsize=size, fontname="myb" if bold else "myr",
                                  color=color)
            self.y += lh
        self.y += gap_after

    def h1(self, num: str, title: str):
        """章节标题：延后渲染，等下一个内容块确定位置后再画，避免标题孤立在页底。"""
        self._flush_h1()
        self._pending_h1 = (num, title)

    def _flush_h1(self, need: float = 0.0):
        if not getattr(self, "_pending_h1", None):
            return
        num, title = self._pending_h1
        self.ensure(58 + need)
        self.y += 16
        self.page.insert_text((M_L, self.y + 7), num, fontsize=8.6, fontname="myb", color=NAVY_L)
        tx = M_L + max(22.0, self.w(num, 8.6, True) + 12)
        self.page.insert_text((tx, self.y + 8), title, fontsize=13.6, fontname="myb", color=NAVY)
        self.y += 15
        self.page.draw_line(fitz.Point(M_L, self.y), fitz.Point(M_L + 40, self.y),
                            color=NAVY, width=1.6)
        self.page.draw_line(fitz.Point(M_L + 40, self.y), fitz.Point(PW - M_R, self.y),
                            color=LINE, width=0.6)
        self.y += 12
        self._pending_h1 = None

    def bullets(self, items: Sequence[str], size: float = 9.8, gap: float = 4.0):
        self._flush_h1(size * 1.62 + gap)
        lh = size * 1.62
        for it in items:
            lines = self.wrap(it, size, AVAIL - 15)
            self.ensure(lh * len(lines) + gap)
            self.page.draw_circle(fitz.Point(M_L + 2.6, self.y + size * 0.62), 1.5,
                                  color=None, fill=NAVY_L)
            for ln in lines:
                self.page.insert_text((M_L + 13, self.y + size * 0.92), ln,
                                      fontsize=size, fontname="myr", color=INK)
                self.y += lh
            self.y += gap

    def callout(self, lines: Sequence[tuple], size: float = 9.2):
        """浅底提示框：lines 为 (文本, 是否加粗) 列表。"""
        pad, lh = 8.0, size * 1.55
        blocks = [(self.wrap(t, size, AVAIL - 26, b), b) for t, b in lines]
        h = sum(len(b[0]) * lh for b in blocks) + pad * 2 - 2
        self._flush_h1(min(h, 90))
        self.ensure(h + 8)
        y0 = self.y
        self.page.draw_rect(fitz.Rect(M_L, y0, PW - M_R, y0 + h), color=None, fill=BAND)
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 2.6, y0 + h), color=None, fill=NAVY)
        yy = y0 + pad
        for ls, bold in blocks:
            for ln in ls:
                self.page.insert_text((M_L + 14, yy + size * 0.92), ln, fontsize=size,
                                      fontname="myb" if bold else "myr",
                                      color=NAVY if bold else INK)
                yy += lh
        self.y = y0 + h + 12

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[str]],
              widths: Sequence[float], size: float = 8.6, first_bold: bool = False,
              cell_pad: float = 5.4):
        total = sum(widths)
        cw = [w * AVAIL / total for w in widths]
        lh = size * 1.5
        lefts = [M_L]
        for w in cw[:-1]:
            lefts.append(lefts[-1] + w)

        def row_h(cells, bold=False):
            n = max(
                len(self.wrap(str(c), size, cw[i] - 10, bold or (first_bold and i == 0)))
                for i, c in enumerate(cells)
            )
            return n * lh + cell_pad * 2

        def draw_row(cells, bold=False, bg=None):
            h = row_h(cells, bold)
            if self.y + h > PH - M_B:
                self.new_page()
                draw_row(headers, True, BAND)
            if bg:
                self.page.draw_rect(fitz.Rect(M_L, self.y, PW - M_R, self.y + h),
                                    color=None, fill=bg)
            for i, c in enumerate(cells):
                bold_c = bold or (first_bold and i == 0)
                for k, ln in enumerate(self.wrap(str(c), size, cw[i] - 10, bold_c)):
                    self.page.insert_text((lefts[i] + 5, self.y + cell_pad + size * 0.92 + k * lh),
                                          ln, fontsize=size,
                                          fontname="myb" if bold_c else "myr",
                                          color=NAVY if bold else INK)
            self.page.draw_line(fitz.Point(M_L, self.y + h), fitz.Point(PW - M_R, self.y + h),
                                color=LINE, width=0.5)
            self.y += h
            return h

        need = row_h(headers, True) + (row_h(rows[0]) if rows else 40)
        self._flush_h1(need)
        self.ensure(need)
        draw_row(headers, True, BAND)
        for i, r in enumerate(rows):
            if i % 2 == 1:
                draw_row(r, False, (0.985, 0.988, 0.992))
            else:
                draw_row(r, False)
        self.y += 12

    def stats(self, items: Sequence[tuple]):
        """封面指标条：items 为 (大数字, 说明) 列表。"""
        n = len(items)
        gap, h = 10.0, 60.0
        bw = (AVAIL - gap * (n - 1)) / n
        self._flush_h1(h + 16)
        self.ensure(h + 16)
        y0 = self.y
        for i, (val, label) in enumerate(items):
            x0 = M_L + i * (bw + gap)
            self.page.draw_rect(fitz.Rect(x0, y0, x0 + bw, y0 + h), color=None, fill=BAND)
            self.page.draw_rect(fitz.Rect(x0, y0, x0 + bw, y0 + 2.2), color=None, fill=NAVY)
            vw = self.w(val, 17.5, True)
            self.page.insert_text((x0 + (bw - vw) / 2, y0 + 30), val, fontsize=17.5,
                                  fontname="myb", color=NAVY)
            lw = self.w(label, 7.6)
            self.page.insert_text((x0 + (bw - lw) / 2, y0 + 47), label, fontsize=7.6,
                                  fontname="myr", color=MUTED)
        self.y = y0 + h + 16

    def save(self, path: str):
        self.doc.set_metadata({
            "title": f"{DOC_TITLE} · 项目简介 {VERSION}",
            "author": "Danteeeee1",
            "subject": "保险合同条款智能预审助手 v0.1 项目简介",
            "keywords": "保险合规, 合同条款审查, 原文锚定, 法规依据, 预审意见, 扫描件OCR",
            "creator": "tools/make_intro_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


# ---------------------------------------------------------------- 数据
def collect() -> dict:
    from core.registry import list_packs, load_checkpoints, load_regulations

    regs = load_regulations()
    packs = list_packs()
    cps = load_checkpoints([p["path"] for p in packs], regs)
    cat = Counter(c.get("_pack") or "未分类" for c in cps)
    dims = {c.get("category") for c in cps if c.get("category")}

    # 挑三条示范要点，用于附录展示要点包的实际形态（按标题去重，三类各取一条）
    samples, seen = [], set()

    def add(pred):
        for c in cps:
            key = c.get("title") or c.get("id")
            if key in seen or not pred(c):
                continue
            samples.append(c)
            seen.add(key)
            return

    add(lambda c: c.get("method") == "numeric" and "犹豫期" in (c.get("title") or ""))
    add(lambda c: c.get("method") == "numeric" and "等待期" in (c.get("title") or ""))
    add(lambda c: c.get("method") == "pair_conflict")

    return {
        "n_reg": len(regs),
        "n_verified": sum(1 for r in regs.values() if r.verified),
        "n_pack": len(packs),
        "n_cp": len(cps),
        "n_dim": len(dims),
        "level": Counter(c.get("level") for c in cps),
        "method": Counter(c.get("method") for c in cps),
        "cat": cat,
        "samples": samples[:3],
    }


# 各险种核心依据（人工维护，与 data/checkpoints 的 category 对齐）
BASIS = {
    "通用条款合规（所有险种）": "保险法 §17（免责提示与明确说明）、§19、§30、§36-37、§47；民法典 §496-497；司法解释（二）§9-11、§13",
    "重大疾病保险（重疾险）": "健康保险管理办法 §14、§15、§21、§23、§27；重疾定义使用规范（2020）",
    "医疗保险（百万医疗/住院医疗）": "健康保险管理办法 §4、§5、§22、§27、§42；短期健康险通知（2021）",
    "意外伤害保险": "意外伤害保险业务监管办法；保险法 §17、§34",
    "人寿保险（定期寿险/终身寿险）": "保险法 §34、§44-45、§47",
    "年金/分红/万能/投资连结保险": "万能险精算规定、分红险精算规定；信息披露办法 §4；销售行为办法 §17",
    "机动车辆保险（交强险+商业车险）": "交强险条例；商业车险示范条款（2020）",
    "家庭财产险/企业财产险/责任险": "保险法 §12、§31、§56、§65；销售行为办法 §13",
}
ORDER = ["通用条款合规（所有险种）", "重大疾病保险（重疾险）", "医疗保险（百万医疗/住院医疗）",
         "意外伤害保险", "人寿保险（定期寿险/终身寿险）", "年金/分红/万能/投资连结保险",
         "机动车辆保险（交强险+商业车险）", "家庭财产险/企业财产险/责任险"]


# ---------------------------------------------------------------- 构建
def build(path: str):
    d = collect()
    doc = Doc()

    # ---------------- 封面 ----------------
    doc.new_page()
    p = doc.page
    p.draw_rect(fitz.Rect(0, 0, PW, 178), color=None, fill=NAVY)
    p.draw_rect(fitz.Rect(0, 178, PW, 182), color=None, fill=(0.68, 0.16, 0.11))
    p.insert_text((M_L, 86), DOC_TITLE, fontsize=25, fontname="myb", color=WHITE)
    p.insert_text((M_L, 114), "项目简介 · 初版", fontsize=12.4, fontname="myr",
                  color=(0.78, 0.86, 0.95))
    p.insert_text((M_L, 152), f"Version {VERSION[1:]}   ·   {DATE}", fontsize=8.8,
                  fontname="myr", color=(0.62, 0.74, 0.88))
    p.insert_text((M_L, 134), "项目成员：" + " · ".join(TEAM), fontsize=10.4,
                  fontname="myb", color=(0.86, 0.91, 0.97))

    doc.y = 214
    doc.text("把「合同是否符合法律规范」与「业务员说的在条款里有没有依据」两件事，"
             "变成可锚定原文、可回溯依据、可人工复核的机器预审意见。",
             size=13.2, bold=True, color=NAVY, leading=1.7)

    doc.y += 6
    p.draw_line(fitz.Point(M_L, doc.y), fitz.Point(M_L + 46, doc.y), color=RED, width=2)

    doc.y += 16
    doc.text("本工具面向保险条款的合规审查环节。上传条款 PDF 或扫描件，选择险种要点包，"
             "输出带页码与条款号锚点的预审意见；对照审查要点包与法规依据，并支持对销售话术做"
             "「话术—条款」的落差核查。解析、OCR、规则判定、报告生成全部在本机完成，断网可用。",
             size=9.9, color=INK, leading=1.75)

    doc.y += 4
    doc.stats([
        (str(d["n_reg"]), "条 法规依据"),
        (str(d["n_pack"]), "个 险种要点包"),
        (str(d["n_cp"]), "条 审查要点"),
        (str(len(set(d["method"]))), "种 判定方法"),
    ])

    meta = [
        ("部署形态", "单机 / 内网私有化，合同原文不出本机"),
        ("交互界面", f"Streamlit，本机 http://localhost:9005"),
        ("启动方式", "start.bat 启动 · stop.bat 停止（Windows 一键）"),
        ("交付物", "预审意见书（Markdown）· 审查台账（CSV）· 法规依据索引"),
        ("技术栈", "Python 3.13 · PyMuPDF · RapidOCR(onnxruntime) · 规则引擎 · DeepSeek（可选）"),
        ("代码仓库", "github.com/Danteeeee1/insurance-contract-audit（私有）"),
    ]
    doc.table(["项目", "说明"], meta, [26, 74], size=8.8, first_bold=True, cell_pad=6)

    doc.y += 6
    doc.callout([
        ("重要声明", True),
        ("本工具输出为机器预审意见，供审查人员参考，不构成法律意见，不能替代人工审查结论。"
         "红线级问题建议双人复核后使用。", False),
    ])

    # ---------------- 一 ----------------
    doc.new_page()
    doc.h1("01", "项目要解决的问题")
    doc.text("保险条款的合规审查长期依赖人工逐条比对，实际工作中存在三个结构性痛点：", gap_after=4)
    doc.bullets([
        "法规分散且更新频繁。同一份条款需同时对照《保险法》、部门规章、司法解释与行业规范，条号极易记错。"
        "典型例子：等待期上限常被误传为 90 天，实际是《健康保险管理办法》第二十七条规定的 180 天；"
        "犹豫期则不得少于 15 天（第十五条），且必须列明犹豫期内的权利，只写天数并不足够。",
        "审查结论难以追溯。「这条有问题」背后的判定口径，往往只留在审查员个人经验里；换人复核时无法复现当时依据。",
        "销售端风险与条款脱节。监管处罚中最高发的销售误导，发生在业务员话术环节，而审查对象通常只有合同本身，"
        "两者之间的落差缺少系统化比对手段。",
    ])
    doc.text("本项目针对上述三点，交付一套本机可运行、结论可锚定、口径可维护的预审工具。"
             "它不追求替代审查员，而是把人从「翻法条、找条款、抄页码」这类重复劳动里解放出来，"
             "把判断留给复核环节。", gap_before=2)

    # ---------------- 二 ----------------
    doc.h1("02", "核心能力：两条审查通道")
    doc.table(
        ["通道", "判断对象", "输出"],
        [["A · 合规审查", "条款本身是否违反法律、部门规章、司法解释与行业规范",
          "不合规 / 疑似缺失（该约定的没约定）/ 需人工确认 / 通过 / 不适用"],
         ["B · 销售口径核查", "业务员话术、承诺，在条款里有没有对应依据",
          "明确支持 / 需附加条件但话术未说明 / 与条款矛盾 / 条款未提及"]],
        [16, 34, 50], size=8.6, first_bold=True,
    )
    doc.text("B 通道是本工具相对普通合同审查工具最关键的差异。监管高发的三类问题——隐瞒限制条件、"
             "夸大保障范围、隐去假设——共同特征是：单看合同未必有问题，单看话术也未必违规，"
             "但两者放在一起就构成误导。典型如话术称「保证续保」，而条款实为「6 年内保证续保」，"
             "省略的期限就是风险点。", size=9.4)

    # ---------------- 三 ----------------
    doc.h1("03", "审查方法：六种可机判的判定方式")
    doc.text("审查能力不写在代码里，而写在「审查要点包」里。每条要点必须落到下列某种可判定方法，"
             "并给出判定口径、修改建议与法规依据。写不出可判定口径的要点，等于没写。", gap_after=4)
    doc.table(
        ["判定方法", "用途", "联网", "可靠性"],
        [["numeric", "数值硬指标：等待期 ≤180 天、犹豫期 ≥15 天、宽限期 ≥60 日", "否", "确定性，可复现"],
         ["keyword_absent", "违规表述：最终解释权、保证收益、单方变更、随时解除不退费", "否", "确定性，含否定词识别"],
         ["keyword_present", "必备要素：责任免除章、现金价值、明确说明确认、争议处理", "否", "确定性"],
         ["highlight", "免责条款是否加粗（读取 PDF 字体信息）", "否", "确定性；扫描件转人工"],
         ["pair_conflict", "互斥组合：一年期产品 + 「保证续保」", "否", "确定性"],
         ["llm", "语义判断：病种定义一致性、模糊表述、责任范围冲突", "可关", "概率性，无锚点即降级"]],
        [18, 52, 9, 21], size=8.5, first_bold=True,
    )
    doc.ensure(168)          # 小标题与三条硬约束同页，避免页底孤行
    doc.text("三条硬约束，用于防止模型编造：", gap_before=2, gap_after=3)
    doc.bullets([
        "只引用库里的法条。依据由要点包固定注入，模型不得凭记忆写法条——条号编造是这类系统最致命的失败。",
        "无原文锚点不出结论。每条意见必须能指回「第几页、第几条、哪一句」；模型给不出逐字引用，"
        "自动降级为「需人工确认」。",
        "数值不让模型算。天数、比例、保额交给正则与规则引擎复算，模型只负责语义。",
    ])

    # ---------------- 四 ----------------
    doc.h1("04", "法规依据与要点包")
    doc.text(f"当前已内置 {d['n_reg']} 条法规依据、{d['n_pack']} 个险种要点包、{d['n_cp']} 条审查要点，"
             f"覆盖责任范围、期限条款、条款效力、要素完整性、销售误导等 {d['n_dim']} 类审查维度。"
             f"风险分级为红线 {d['level'].get('红线', 0)} 条、高 {d['level'].get('高', 0)} 条、"
             f"中 {d['level'].get('中', 0)} 条、提示 {d['level'].get('提示', 0)} 条；"
             f"红线级要求零漏检。", gap_after=6)
    rows = []
    short = {"家庭财产险/企业财产险/责任险": "财产险 / 责任险"}
    for cat in ORDER:
        if cat in d["cat"]:
            name = cat.split("（")[0]
            rows.append([short.get(name, name), str(d["cat"][cat]), BASIS.get(cat, "")])
    doc.table(["要点包", "条数", "核心依据（条号）"], rows, [32, 6, 62], size=8.2, first_bold=True)
    doc.text(f"核验状态：{d['n_reg']} 条依据中 {d['n_verified']} 条已与官网公布文本逐字核对；"
             f"其余 {d['n_reg'] - d['n_verified']} 条按监管口径整理、条号待法务复核"
             "（重疾定义规范、意外险办法、精算规定、车险示范条款等）。系统界面与意见书中均显式标注，"
             "不隐瞒核验程度——正式对外使用前须核对发文原文。", size=8.8, color=MUTED)

    # ---------------- 五 ----------------
    doc.h1("05", "技术实现")
    doc.text("处理链路：", bold=True, size=9.4, gap_after=2)
    doc.callout([
        (f"PDF / 扫描件  →  字层判定或本地 OCR  →  条款树切分（章—条—款，保留页码与坐标）  →  "
         f"逐要点判定  →  结论 + 原文锚点 + 法规依据  →  人工复核  →  意见书 / 台账", False),
    ], size=8.8)
    doc.bullets([
        "版面解析：PyMuPDF 直接读取字层文本与字体信息，可判断免责条款是否加粗（对应《保险法》"
        "第十七条「足以引起注意」的形式要求）；扫描件走 RapidOCR，模型随安装包落在本地，首次运行不下载任何文件。",
        "条款切分：按「第 X 章 / 第 X 条 / 一、（一）」建立条款树，作为最小定位单元与批注锚点；"
        "扫描件保留版面坐标框，便于人工回看原图。",
        "判定与措辞：确定性判定交给规则引擎，语义判断交给大模型；模型输出结构化 JSON，"
        "并强制附带原文引用，无引用即丢弃。",
        "报告：Markdown 意见书与 CSV 台账，均带页码与条款号，可直接作为复核底稿；"
        "另有批注版 PDF —— 在原件副本上框选命中条款并加页边便签，原件零改动。",
    ])

    # ---------------- 六 ----------------
    doc.h1("06", "交付物与运行方式")
    doc.table(
        ["入口", "作用"],
        [["双击 start.bat", "自动定位可用解释器 → 检查端口占用 → 启动服务 → 打开浏览器"],
         ["双击 stop.bat", "停止服务。先校验进程身份，只结束占用 9005 的 Python 进程，不误杀其他程序"],
         ["stop.bat check", "只查看服务是否在运行，不结束进程"],
         ["tools/check_env.py", "环境体检：解释器、依赖、端口、审查资源逐项诊断"],
         ["tools/selftest.py", "回归自测：三份内置样例，验证「该抓的抓到、不该报的不报」"]],
        [22, 78], size=8.4, first_bold=True,
    )
    doc.text("离线说明：解析、OCR、条款切分、规则判定、报告生成全部在本机完成，断网可用。"
             "仅 llm 类要点与销售口径核查需调用大模型，可一键关闭；关闭后这些要点自动转为"
             "「需人工确认」，其余结论不受影响。开启时只发送相关条款片段，不发整份合同。", size=9.0)

    # ---------------- 七 ----------------
    doc.h1("07", "已验证的结果")
    doc.table(
        ["验证场景", "结果"],
        [["文本版重疾条款（内置 7 处真实违规）",
          "命中 6 项红线：等待期 365 日、犹豫期 10 日、随时解除不退费、免责条款未加粗、最终解释权、单方变更；"
          "另判出满期生存给付与身故给付比例异常"],
         ["同一份的扫描件版", "OCR 后切出 17 条条款，红线全部命中；免责加粗项按设计转人工确认（扫描件无字体信息，不猜）"],
         ["基本合规的医疗险条款", "0 误报：「本产品不保证续保」未被误判、短期险无宽限期被正确规避"],
         ["启动脚本全链路", "实测「探测解释器 → 端口占用 → 结束旧进程 → 重启」通过"],
         ["停止脚本安全性", "端口被非 Python 程序占用时正确跳过并提示，未误杀"],
         ["批注版输出", "框选 12 处 + 页边便签 11 条，锚定条号命中；原件 MD5 校验未变，"
          "注释全部落在页面范围内"]],
        [27, 73], size=8.4, first_bold=True,
    )

    # ---------------- 八 ----------------
    doc.h1("08", "能力边界（不夸大）")
    doc.bullets([
        "输出是预审意见，不是法律意见。红线项须双人复核；系统不做法律定性。",
        "扫描件拿不到字体信息，「免责是否加粗」一律转人工确认，不做推测。",
        "OCR 对天数、比例、金额存在识别误差，重要结论须对照原件；界面提供识别文本核对页。",
        f"{d['n_cp']} 条要点覆盖常见红线，但远未穷尽——要点包是能力天花板，需法务与合规持续共建。",
        "PDF 侧批注已可输出（框选 + 便签 + 摘要页，原件不动）；Word 批注回写尚未实现。",
        "销售端材料目前支持粘贴文本（话术、聊天记录），录音转写与宣传页图片识别尚未接入。",
    ])

    # ---------------- 九 ----------------
    doc.h1("09", "后续计划")
    doc.table(
        ["优先级", "事项", "目标"],
        [["P0", "要点包共建", f"由 {d['n_cp']} 条扩充至 200 条以上，每条用真实处罚案例校准判定口径"],
         ["P0", "评测集建设", "用历史已审合同建 golden set，盯红线漏检率（目标 0）、意见人工采纳率（上线门槛 ≥85%）、锚定准确率"],
         ["P1", "Word 批注回写", "PDF 批注已完成；Word 侧用 python-docx 写 comment，并把采纳/驳回结果回写为批注状态"],
         ["P1", "口径核查升级", "接入录音 ASR、宣传页 OCR、双录抽帧，形成「销售材料—条款」全链路比对"],
         ["P2", "要点包治理", "草稿 → 合规官审批 → 发布 → 版本冻结；审查意见与当时的要点包版本绑定"]],
        [8, 18, 74], size=8.3, first_bold=True,
    )

    # ---------------- 附录 A ----------------
    doc.h1("A", "附录 · 三条示范要点")
    doc.text("要点包是可维护的数据，不是写死在代码里的规则。下图为三条实际要点的形态："
             "每条都有明确的判定口径、风险等级与法规依据，口径写不出可判定条件就不该入库。",
             size=9.0, gap_after=4)
    if d["samples"]:
        rows = []
        for c in d["samples"]:
            req = " ".join((c.get("requirement") or "").split())
            if len(req) > 64:
                req = req[:64] + "…"
            rows.append([c.get("title") or "", req, c.get("level") or ""])
        doc.table(["审查要点", "判定口径（节选）", "等级"], rows, [30, 60, 10], size=8.0, first_bold=True)

    # ---------------- 附录 B ----------------
    doc.h1("B", "附录 · 上线前必须盯的四个指标")
    doc.table(
        ["指标", "口径", "目标"],
        [["红线漏检率", "应判为「不合规」的红线项中，被漏掉的比例", "0（零容忍）"],
         ["要点召回率", "应命中的要点中，系统实际检出的比例", "按险种记录，持续提升"],
         ["意见人工采纳率", "复核后被采纳的意见占比", "≥85% 才建议上线"],
         ["锚定准确率", "意见所指页码、条款号与实际一致的比例", "≥95%"]],
        [17, 58, 25], size=8.0, first_bold=True,
    )
    doc.text("没有评测集，这套系统无法验收。建议用历史已审合同与审查意见建立 golden set，"
             "每次改动要点包都回归一次：红线漏检率一旦不为 0，就不发布。", size=8.8, color=MUTED)

    doc.y += 2
    doc.callout([
        ("一句话总结", True),
        ("这一版证明了三件事可以做对：条款能被稳定切分并锚定到原文、法规依据能被固定注入而不被模型编造、"
         "扫描件与电子件能走同一条判定链路。接下来的瓶颈不在工程，而在于要点包口径的厚度与评测集的建立。", False),
    ])

    doc.save(path)
    return path


if __name__ == "__main__":
    out = os.path.join(ROOT, "docs", f"项目简介_{DOC_TITLE}_{VERSION}.pdf")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    build(out)
    print("已生成：", out)
    print("体积：", round(os.path.getsize(out) / 1024, 1), "KB")
