#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《法规依据库 · 待复核清单》PDF。

数据全部实时读取自 data/regulations.yaml 与 data/checkpoints/*.yaml：
只列出 verified=false 的依据，并汇总每条依据被哪些审查要点（basis）引用、
待复核原因与复核记录栏，供法务/合规逐条核原文、签字收口。

复用 tools/make_intro_pdf.py 的排版引擎（中文字体嵌入、避头尾断行、表格、指标条）。

运行：python tools/make_review_pdf.py
输出：docs/法规依据库待复核清单_v0.2.pdf
"""
from __future__ import annotations

import collections
import glob
import os
import sys

import pymupdf as fitz
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import make_intro_pdf as base  # noqa: E402

DOC_TITLE = "法规依据库 · 待复核清单"
VERSION = "v0.2"
DATE = "2026-12-16"
OUT_NAME = "法规依据库待复核清单_v0.2.pdf"

PW, PH = base.PW, base.PH
M_L, M_R, M_T, M_B = base.M_L, base.M_R, base.M_T, base.M_B
AVAIL = base.AVAIL
NAVY, NAVY_L, RED, INK, MUTED, LINE, BAND, WHITE = (
    base.NAVY, base.NAVY_L, base.RED, base.INK, base.MUTED, base.LINE, base.BAND, base.WHITE,
)

METHOD_CN = {
    "llm": "大模型",
    "keyword_present": "关键词存在",
    "keyword_absent": "关键词缺失",
    "numeric": "数值规则",
    "highlight": "显著提示",
    "pair_conflict": "冲突检测",
}
PACK_CN = {
    "common": "通用",
    "critical_illness": "重疾险",
    "medical": "医疗险",
    "accident": "意外险",
    "life": "寿险",
    "annuity": "年金/万能",
    "auto": "车险",
    "property_liability": "财产/责任险",
}
GROUP_ORDER = [
    ("A", "法律条文", "《中华人民共和国保险法》现行文本，可在国家法律法规数据库 / 全国人大网逐字对照"),
    ("B", "部门规章与规范性文件", "以金融监管总局（原银保监会）官网发布原文为准，重点核对条号与现行有效版本"),
    ("C", "行业规范与示范条款", "行业文件与示范条款，需确认版本、章节号与适用口径（示范条款以报备条款为准）"),
]


def group_of(level: str) -> str:
    if level == "法律":
        return "A"
    if level in ("部门规章", "规范性文件"):
        return "B"
    return "C"


BANK_TAGS = {"银行通用", "借款合同", "担保合同", "信用卡", "银团贷款", "固定资产贷款", "流动资金贷款"}


def collect():
    raw = yaml.safe_load(open(os.path.join(ROOT, "data", "regulations.yaml"), encoding="utf-8"))
    regs = raw.get("regulations") or raw.get("items") or []
    # 本清单只针对保险侧法规（银行侧 66 条均已逐字核对，不进入待复核清单）
    regs = [x for x in regs if not (set(x.get("applies_to") or []) & BANK_TAGS)]
    un = [x for x in regs if not x.get("verified")]

    refs = collections.defaultdict(list)   # reg_id -> [(pack, cid, title, method, level)]
    for path in sorted(glob.glob(os.path.join(ROOT, "data", "checkpoints", "*.yaml"))):
        pack = os.path.splitext(os.path.basename(path))[0]
        d = yaml.safe_load(open(path, encoding="utf-8"))
        for cp in (d.get("checkpoints") or d.get("items") or []):
            for b in cp.get("basis") or []:
                refs[b].append((pack, cp.get("id"), cp.get("title"), cp.get("method"), cp.get("level")))

    return regs, un, refs


class ReviewDoc(base.Doc):
    def new_page(self, header: bool = True):
        self.page = self.doc.new_page(width=PW, height=PH)
        self.page.insert_font(fontname="myr", fontfile=base.FONT_R)
        self.page.insert_font(fontname="myb", fontfile=base.FONT_B)
        self.page.draw_rect(fitz.Rect(0, 0, PW, 3.2), color=None, fill=NAVY)
        if self.no > 0:
            t = f"{DOC_TITLE} {VERSION} ｜ 保险合同条款智能预审助手"
            tw = self.w(t, 7.6)
            self.page.insert_text((PW - M_R - tw, 26), t, fontsize=7.6,
                                  fontname="myr", color=MUTED)
            self.page.draw_line(fitz.Point(M_L, 36), fitz.Point(PW - M_R, 36),
                                color=LINE, width=0.5)
        self.page.draw_line(fitz.Point(M_L, PH - 46), fitz.Point(PW - M_R, PH - 46),
                            color=LINE, width=0.5)
        self.page.insert_text((M_L, PH - 34), f"{VERSION} · {DATE} · 数据源 data/regulations.yaml",
                              fontsize=7.6, fontname="myr", color=MUTED)
        num = str(self.no + 1)
        nw = self.w(num, 8.4)
        self.page.insert_text((PW - M_R - nw, PH - 34), num,
                              fontsize=8.4, fontname="myr", color=MUTED)
        self.no += 1
        self.y = M_T

    # ---- 标题区（首页） ----
    def banner(self, title: str, subtitle: str, tag: str):
        p = self.page
        p.insert_text((M_L, 88), tag, fontsize=8.6, fontname="myb", color=NAVY_L)
        p.insert_text((M_L, 122), title, fontsize=23, fontname="myb", color=NAVY)
        p.insert_text((M_L, 146), subtitle, fontsize=9.0, fontname="myr", color=MUTED)
        p.draw_line(fitz.Point(M_L, 160), fitz.Point(PW - M_R, 160), color=NAVY, width=1.2)
        self.y = 180

    # ---- 二级标题（分组） ----
    def h2(self, title: str, sub: str = ""):
        self._flush_h1(34)
        self.ensure(48)
        y0 = self.y + 6
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 3.0, y0 + 15.5), color=None, fill=NAVY)
        self.page.insert_text((M_L + 10, y0 + 12), title, fontsize=10.8, fontname="myb", color=NAVY)
        tw = self.w(title, 10.8, True)
        if sub:
            self.page.insert_text((M_L + 10 + tw + 12, y0 + 12), sub, fontsize=8.0,
                                  fontname="myr", color=MUTED)
        self.y = y0 + 26

    # ---- 复核条目卡片 ----
    def card(self, idx: int, reg: dict, refs: list):
        pad_l, pad_t, pad_r, pad_b = 14.0, 9.0, 10.0, 10.0
        iw = AVAIL - pad_l - pad_r

        title = f"{idx:02d}　{reg['id']}　{reg['name']} · {reg.get('article', '')}"
        meta_items = [
            ("层级", reg.get("level", "")),
            ("发文机关", reg.get("issuer", "")),
            ("文号 / 版本", reg.get("doc_no", "")),
            ("施行 / 发布", reg.get("effective", "")),
            ("适用范围", "、".join(reg.get("applies_to") or [])),
        ]
        meta = "　｜　".join(f"{k}：{v}" for k, v in meta_items if v)

        blocks = []  # (kind, payload...)

        def put(text, size, bold=False, color=INK, leading=1.6, indent=0.0,
                gap_before=0.0, gap_after=0.0, label=""):
            lines = self.wrap(text, size, iw - indent, bold)
            blocks.append((label, lines, size, bold, color, leading, indent,
                           gap_before, gap_after))

        put(title, 9.8, True, NAVY, 1.45)
        put(meta, 7.8, False, MUTED, 1.55, gap_before=3)
        put(reg.get("text", "").strip(), 8.4, False, INK, 1.62, gap_before=7, label="录入条文")
        kps = reg.get("key_points") or []
        if kps:
            first = True
            for kp in kps:
                put(f"· {kp}", 8.4, False, INK, 1.58, indent=8,
                    gap_before=(7 if first else 2), label=("判定要点" if first else ""))
                first = False
        if refs:
            first = True
            for pack, cid, ctitle, method, level in refs:
                line = (f"{cid}　[{METHOD_CN.get(method, method)}·{level}]　{ctitle}"
                        f"　〔{PACK_CN.get(pack, pack)}〕")
                put(line, 7.9, False, INK, 1.52, indent=8,
                    gap_before=(7 if first else 1.5),
                    label=("影响要点（%d 条）" % len(refs) if first else ""))
                first = False
        else:
            put("暂无审查要点引用（储备依据，仅随条文核对）", 7.9, False, MUTED, 1.52, indent=8,
                gap_before=7, label="影响要点（0 条）")
        note = (reg.get("verify_note") or "条号与文字待逐字复核").strip()
        put(note, 8.4, False, RED, 1.55, gap_before=7, label="待复核事项")
        put("复核记录：□ 无误　□ 改条号　□ 改文字　□ 降级/删除　｜　复核人：____________　"
            "日期：____________", 8.0, False, MUTED, 1.5, gap_before=8)

        # 计算总高（标签单独占一行，避免首行换算宽度）
        label_h = 12.0
        h = pad_t + pad_b
        for (label, lines, size, bold, color, leading, indent, gb, ga) in blocks:
            h += gb + len(lines) * size * leading + ga + (label_h if label else 0.0)

        self._flush_h1(h + 12)
        self.ensure(h + 12)
        y0 = self.y
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + AVAIL, y0 + h),
                            color=(0.82, 0.85, 0.89), fill=WHITE, width=0.6)
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 2.8, y0 + h), color=None, fill=NAVY)
        yy = y0 + pad_t

        for (label, lines, size, bold, color, leading, indent, gb, ga) in blocks:
            yy += gb
            if label:
                self.page.insert_text((M_L + pad_l, yy + 8.6), label,
                                      fontsize=7.5, fontname="myb", color=NAVY_L)
                yy += label_h
            lh = size * leading
            for ln in lines:
                self.page.insert_text((M_L + pad_l + indent, yy + size * 0.92), ln,
                                      fontsize=size, fontname="myb" if bold else "myr",
                                      color=color)
                yy += lh
            yy += ga
        self.y = y0 + h + 12

    def save(self, path: str):
        self.doc.set_metadata({
            "title": f"{DOC_TITLE} {VERSION}",
            "author": "Danteeeee1",
            "subject": "法规依据库 verified=false 条目清单，供法务逐条核对原文并签字收口",
            "keywords": "法规依据, 待复核, 保险法, 法务复核, 核验状态, 保险合同条款审查",
            "creator": "tools/make_review_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


def build(path: str):
    regs, un, refs = collect()
    total, n_ok, n_un = len(regs), len(regs) - len(un), len(un)
    assert n_un > 0, "没有待复核条目，无需生成清单"

    groups = {g[0]: [] for g in GROUP_ORDER}
    for r in un:
        groups[group_of(r.get("level", ""))].append(r)

    d = ReviewDoc()
    d.new_page()
    d.banner(
        DOC_TITLE,
        f"保险合同条款智能预审助手 {VERSION} ｜ 生成日期 {DATE} ｜ 数据源 data/regulations.yaml",
        "资料库复核 · 法务 / 合规专用",
    )

    d.stats([
        (str(total), "法规依据总数"),
        (str(n_ok), "已核对原文"),
        (str(n_un), "待复核"),
        (str(len({cid for r in un for _, cid, _, _, _ in refs.get(r["id"], [])})), "关联审查要点"),
    ])

    d.callout([
        ("这份清单是什么", True),
        (f"从 {total} 条法规依据中筛出 verified=false 的 {n_un} 条。这些条文已在系统中作为判定依据引用，"
         f"但条号或文字尚未与官方发布原文逐字核对，对外交付（报告、答辩、试用）前需逐条复核并签字。", False),
        ("每条怎么复核（3 步）", True),
        ("① 按「名称 + 条号」找到官方原文（全国人大网 / 国务院 / 金融监管总局 / 最高法 / 保险行业协会官网）；"
         "② 对照卡片里的「录入条文」逐字核对条号、分款与文字，有出入直接改 data/regulations.yaml；"
         "③ 核对无误后置 verified: true、补 url，并重跑 tools/gen_docs.py 与本脚本。", False),
    ])

    # ---------------- 01 复核概况 ----------------
    d.h1("01", "复核概况与建议顺序")

    # 分布表
    rows = []
    for gid, gname, _ in GROUP_ORDER:
        rs = groups[gid]
        if not rs:
            continue
        uniq = len({cid for r in rs for _, cid, _, _, _ in refs.get(r["id"], [])})
        ids = "、".join(r["id"] + "（" + r.get("article", "").split("（")[0][:18] + "）"
                        if r.get("level") == "法律" else r["id"] for r in rs)
        rows.append([f"{gid}. {gname}", str(len(rs)), str(uniq), ids])
    d.table(["复核类别", "条数", "关联要点", "依据编号"],
            rows, widths=[1.25, 0.42, 0.55, 3.05], size=8.2, first_bold=True)
    d.text(
        "说明：「关联要点」指 basis 直接引用该依据的审查要点数（同一条依据被多条要点引用时分别计数，去重后合计见上方指标条）。"
        "A 类条文较长的注意区分款次引用；B 类重点确认发文机关、文号与现行有效版本；C 类需注明适用口径。",
        size=8.2, color=MUTED, gap_after=4)

    d.h2("建议复核顺序", "引用越多、越靠前；同批次可并行")
    d.bullets([
        "第一批 · A 类《保险法》9 条：官网现行文本可直接逐字对照，先清零；其中第五十二条、第五十七条各被 2 个要点引用。",
        "第二批 · B 类高影响条目：AUTO-CLAUSE（7 条要点）、ACC-DEF（5 条）、SHORT-HLTH-2021（4 条）引用最多，"
        "条号一旦有误会连带影响多条要点；ACC-DEF 需在发文原文中确认「猝死不属于意外伤害」的处理方式。",
        "第三批 · B/C 类其余条目：UNIVERSAL-RATE、DIVIDEND-DEMO 核对精算规定的现行版本与条号；"
        "INTERNET-2020、CONSUMER-2022 暂无要点引用，可顺带一起核对；"
        "CI-DEF-2020 核对 2020 修订版章节号与 28+3 病种表述，AUTO-CLAUSE 明确商业险示范条款与交强险条例各自的引用口径。",
    ], size=9.2, gap=3.5)
    d.y += 6

    # ---------------- 02 明细 ----------------
    d.h1("02", "待复核条目明细")
    idx = 0
    for gid, gname, gsub in GROUP_ORDER:
        rs = groups[gid]
        if not rs:
            continue
        d.h2(f"{gid}. {gname}（{len(rs)} 条）", gsub)
        for r in rs:
            idx += 1
            d.card(idx, r, refs.get(r["id"], []))
        d.y += 2

    # ---------------- 03 收口 ----------------
    d.h1("03", "复核完成后的收口步骤")
    d.bullets([
        "改依据：在 data/regulations.yaml 对应条目把 verified 改为 true，删除或改写 verify_note，补 source_url（官方链接）；"
        "若条号有误，同步修改 id / article，并在 data/checkpoints/*.yaml 全局检索 basis 引用，避免要点断链。",
        "重生成：运行 python tools/gen_docs.py（法规依据索引）与本脚本 python tools/make_review_pdf.py；"
        "本清单条目应随之减少，全部核完时脚本会提示「没有待复核条目」。",
        "回归：运行 python tools/selftest.py --no-ocr，确认依据库自检（条号唯一、要点 basis 无断链）仍全绿；"
        "再用一次真实条款运行 tools/run_cli.py，核对意见书与批注便签里的依据条号显示正常。",
    ], size=9.2, gap=3.5)

    d.callout([
        ("口径提示", True),
        ("不追求把每条都「核成 true」：在官方渠道确实核不到原文的条目，应降级为「参考口径」或直接删除，"
         "不要以 verified=false 的状态进入对外交付。复核记录可打印本 PDF 手签，或在 regulations.yaml 的 verify_note 中留存复核人与日期。", False),
    ], size=8.8)

    d.save(path)
    return {"total": total, "verified": n_ok, "unverified": n_un,
            "by_group": {g[0]: len(groups[g[0]]) for g in GROUP_ORDER},
            "pages": None}


def main():
    out = os.path.join(ROOT, "docs", OUT_NAME)
    stat = build(out)
    doc = fitz.open(out)
    print(f"[ok] {out}  pages={doc.page_count}  "
          f"total={stat['total']} verified={stat['verified']} unverified={stat['unverified']} "
          f"groups={stat['by_group']}")
    doc.close()


if __name__ == "__main__":
    main()
