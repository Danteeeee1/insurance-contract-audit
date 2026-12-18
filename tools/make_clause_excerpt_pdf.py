#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《银行合同案例 10 例 · 涉案合同条款摘录与官方合约原文对照》PDF。

说明：10 个案例的涉案合同原件均未公开；本文件把公开裁判文书/监管通报中
可确认的条款文本逐条摘录（区分「直接引用」与「转述」），并对照随附的
银行官网现行公示合约原文 PDF（兴业立享卡、农行金穗、建行龙卡）。

复用 tools/make_intro_pdf.py 的排版引擎。

运行：python tools/make_clause_excerpt_pdf.py
输出：data/samples/bank_cases/contracts/00_案例10例涉案合同条款摘录.pdf
"""
from __future__ import annotations

import os
import sys

import pymupdf as fitz

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import make_intro_pdf as base  # noqa: E402

DOC_TITLE = "银行合同案例 10 例 · 涉案合同条款摘录"
VERSION = "v1.0"
DATE = "2026-12-16"
OUT_PATH = os.path.join(ROOT, "data", "samples", "bank_cases", "contracts",
                        "00_案例10例涉案合同条款摘录.pdf")

PW, PH = base.PW, base.PH
M_L, M_R, M_T, M_B = base.M_L, base.M_R, base.M_T, base.M_B
AVAIL = base.AVAIL
NAVY, NAVY_L, RED, INK, MUTED, LINE, BAND, WHITE = (
    base.NAVY, base.NAVY_L, base.RED, base.INK, base.MUTED, base.LINE, base.BAND, base.WHITE,
)

# ---------------------------------------------------------------- 内容数据
# kind: q=条款引文/转述  n=普通  m=说明(灰)  r=风险/注意(红)  a=附件(链接色)
CASES = [
    {
        "no": 1,
        "name": "借款合同 · 利率调整条款（某银行诉潘某、李某案）",
        "meta": "四部门《金融消费者、投资者合法权益保护典型案例》案例一（2026-10-12）；一审 (2023)粤0606民初26168号",
        "blocks": [
            ("q", "合同对利率的三处约定（通报转述）：① 初始借款利率年利率 6.9%；② 未依约偿还本金的，按借款利率加收 50% 罚息，未依约支付的利息按罚息利率计收复利；③ 若未依约偿还本金及息费任一项且连续逾期超过 15 个自然日，借款利率调整为合同成立时一年期 LPR 的四倍固定利率，相应罚息等一并调整，且违约责任追溯至贷款发放之日起计算。"),
            ("m", "通报为条款要点的归纳转述，非合同原件逐字；借款合同原件未公开，无法取得扫描件。"),
            ("a", "未附（银行贷款合同不对外公示）。可在官方公开的信用卡领用合约中参照同类利率/年化披露写法（见随附 02、05、10）。"),
        ],
        "pts": "BGEN-001/002/014/015 · BLOAN-008/009/012",
    },
    {
        "no": 2,
        "name": "兴业银行立享卡 · 自动分期条款",
        "meta": "银保监消保发〔2021〕12号 通报（2021-07-07）；合同文本取自兴业银行信用卡官网公示版",
        "blocks": [
            ("q", "《兴业银行信用卡（个人卡）领用合约（立享卡）》第 11 条：「乙方若申请立享信用卡，乙方知晓立享信用卡有效期为3年。乙方知晓并同意以下自动分期规则：……（3）若立享信用卡当期账单内“消费累计金额”达到分期起始金额及以上时，该“消费累计金额”按照乙方选择的分期方式自动分期，默认分期期数为勾选期数……」"),
            ("m", "2019 年争议发生时的合约版本未在官网保留；随附为 2026-08-18 公示版，规则框架（起始金额达到即自动分期、期数默认勾选）与通报描述一致。官网另载“立享信用卡自动分期功能已于 2024 年 6 月底下线”。"),
            ("a", "已附：02 领用合约（立享卡）20260818 公示版（10 页）；02b 立享信用卡自动分期细则（3 页）；02c 2019-04-04 分期手续费标准公告（1 页，三档费率表，可见“默认 3000 元”争议所对应的费率分档）。"),
        ],
        "pts": "BCC-010/013 · BGEN-016/017",
    },
    {
        "no": 3,
        "name": "建行西安经开区支行 · 个人贷款合同（不公平格式条款）",
        "meta": "陕银保监罚决字〔2021〕37号 行政处罚信息公开表（2021-05-10 作出，罚 8 万元）",
        "blocks": [
            ("r", "处罚决定仅载案由：“违规设置不公平合同条款，加重借款人责任”；未披露具体条款文本与合同编号。合同原件未公开，无法取得。"),
            ("m", "该案适合作为“条款本身可被监管处罚”的论据（依据《商业银行法》第七十三条），不能做条款级标注样本。"),
        ],
        "pts": "BGEN-001/005/006",
    },
    {
        "no": 4,
        "name": "信用卡领用合约 · 息费与违约金条款（平江县法院案）",
        "meta": "湖南省平江县人民法院信用卡纠纷案，2022-03 报道",
        "blocks": [
            ("q", "《信用卡申请表》《信用卡领用合约》均系预先印制的格式条款，含利息、复利、费用、违约金等收费条款；案涉分期 10 万元、36 期、总费率 9.5%（手续费 9500 元）。（报道转述条款类型，未引条款原文）"),
            ("m", "报道未披露发卡行与合约版本，原件未公开。"),
            ("a", "未附。可对照随附 05（农行）、10（建行）两款现行领用合约的“重要提示”栏、年化利率折算与违约金写法。"),
        ],
        "pts": "BCC-001/002/017 · BGEN-001/002",
    },
    {
        "no": 5,
        "name": "农行金穗贷记卡领用合约 · 透支利率、违约金、取现费",
        "meta": "临淄区法院 (2021)鲁0305民初1958号；鲁法案例【2021】495（2022-01-03）",
        "blocks": [
            ("q", "2014 年领用合约约定（报道转述）：利息自免息期满后按日利率万分之五计收；违约金为最低还款额未还部分的 5%；手续费含取现费 1% 与现金分期费用。"),
            ("a", "已附：05《金穗信用卡领用合约（个人卡）》ABC(2025)4035-1（现行公示版，13 页）。第 3.1 条 透支利率日万分之五（近似折算年化 18.25%）；第 3.7 条 逾期还款违约金为最低还款额未偿还部分的 5%；第 3.10 条 正常/逾期 90 天内先息费后本金、逾期 91 天以上先本金。"),
            ("m", "随附为现行版，仅作条款体例与披露写法对照，非 2014 年签约版本。"),
        ],
        "pts": "BGEN-015 · BCC-002/017/018",
    },
    {
        "no": 6,
        "name": "《最高额借款合约申请书》 · 共同借款人条款（湖州中院二审）",
        "meta": "浙江省湖州市中级人民法院二审；2026 年浙江法院网、《法律适用》刊载",
        "blocks": [
            ("q", "判决书引述的格式条款：「对最高贷款限额的调整只限于通知借款人」「共同借款人同意本合同项下每一笔借款均为借款人和共同借款人的共同合意」。"),
            ("m", "判决书仅引述争议条款，合同全文未公开；案涉银行未具名。"),
            ("a", "未附。"),
        ],
        "pts": "BGEN-004/006 · BLOAN-002/007",
    },
    {
        "no": 7,
        "name": "光大银行“联合 I 贷”等 · 个贷合同、投保与财务顾问协议",
        "meta": "银保监消保发〔2021〕3号 通报（2021-02-02）",
        "blocks": [
            ("q", "通报列明（转述）：将“已向相关保险公司投保个人贷款保证保险”并限定承保机构作为授信准入条件；要求借款人以办理结构性存款、单位定期存单、预存“还款保证金”作为贷款审批发放条件；收取财务顾问费而未提供实质性服务（6269.5 万元）。"),
            ("m", "个人贷款合同、投保协议、财务顾问协议原件均未公开。"),
            ("a", "未附。"),
        ],
        "pts": "BGEN-013/016 · BLOAN-015（缺口：存贷挂钩）",
    },
    {
        "no": 8,
        "name": "信用卡领用合约 · 催收与联系人信息条款（石景山法院案）",
        "meta": "北京市石景山区人民法院 张某诉某信用卡中心隐私权纠纷案，2025-03 报道",
        "blocks": [
            ("q", "报道未披露合约原文。争议事实：催收人员在拨打预留手机号无果后，上门走访获取张某外甥手机号，并告知其张某欠款及具体金额；判决认为欠款信息属隐私，未经同意不得向他人泄露，判书面赔礼道歉。"),
            ("m", "案涉信用卡中心未具名，领用合约/章程原件未公开。"),
            ("a", "对照：随附 10（建行龙卡领用协议“信息查询与提供”载有向紧急联系人、外包催收公司、联名合作方提供信息的条款）；05（农行合约第 3.5 条 同意委托催收机构催收）；02（兴业合约第 1 条第 3 项 向服务机构、外包作业机构提供信息用于催收）。"),
        ],
        "pts": "BGEN-023/024 · BCC-008/020",
    },
    {
        "no": 9,
        "name": "运盛医疗案 · 上市公司担保合同（担保人栏盖章）",
        "meta": "2019 年度人民法院十大商事案件（最高法 2020-02 公布）；上海一中院二审",
        "blocks": [
            ("q", "案涉借款协议担保人处加盖上市公司运盛医疗印章及原法定代表人印章，无股东会/董事会决议，亦无公开披露；法院认定相对人未审查决议与公告，担保对公司不发生效力。"),
            ("m", "担保合同原件未公开；公布的是裁判要旨与案情摘要。"),
            ("a", "未附。规范依据：《民法典担保制度解释》第 9 条（库内已登记）。"),
        ],
        "pts": "BGUA-007/008（缺口：BGUA-021）",
    },
    {
        "no": 10,
        "name": "建设银行龙卡信用卡领用协议 · 第七条第⑨款（“任何账户扣收”）",
        "meta": "重庆三中院 (2021)渝03民终2107号；一审 (2021)渝0230民初4468号；《中国法院2023年度案例》收录",
        "blocks": [
            ("q", "领用协议第七条第⑨款（二审文书引述，原文有省略）：「甲方若未依约还款或者有违规、欺诈行为……乙方有权从甲方在某银行开立的任何账户上扣收任何币种款项……」"),
            ("a", "已附：10《中国建设银行龙卡信用卡领用协议》20221216 公示版（15 页）。现行“对账及还款”第 7 条：满足条件时乙方有权行使抵销权，“从甲方在中国建设银行股份有限公司及其分支机构开立的任一账户（包括但不限于活期、定期等账户）上扣划款项以抵销对应金额的信用卡欠款”，并增加“行使抵销权后将通知甲方”“扣划未到期定期存款的利息损失由甲方承担”。"),
            ("m", "争议为 2015 年签约版本；现行版与涉案版本表述不同，仅用于对照“授权边界是否被收紧、是否增加通知义务”。"),
        ],
        "pts": "BGEN-025 · BCC-006",
    },
]

TABLE_ROWS = [
    ["01", "个人借款合同（利率条款）", "未公开", "—"],
    ["02", "兴业立享卡领用合约", "官网公示（现行版）", "已附 02 / 02b / 02c"],
    ["03", "个人贷款合同", "未公开（罚单未载条款）", "—"],
    ["04", "信用卡领用合约", "未公开", "—"],
    ["05", "农行金穗贷记卡领用合约", "官网公示（现行版）", "已附 05"],
    ["06", "最高额借款合约申请书", "未公开", "—"],
    ["07", "个贷合同 / 投保 / 顾问协议", "未公开", "—"],
    ["08", "信用卡领用合约（催收条款）", "未公开", "对照 02 / 05 / 10"],
    ["09", "保证/担保合同", "未公开", "—"],
    ["10", "建行龙卡信用卡领用协议", "官网公示（现行版）", "已附 10"],
]


# ---------------------------------------------------------------- 排版类
class ClauseDoc(base.Doc):
    def new_page(self, header: bool = True):
        self.page = self.doc.new_page(width=PW, height=PH)
        self.page.insert_font(fontname="myr", fontfile=base.FONT_R)
        self.page.insert_font(fontname="myb", fontfile=base.FONT_B)
        self.page.draw_rect(fitz.Rect(0, 0, PW, 3.2), color=None, fill=NAVY)
        if self.no > 0:
            t = f"{DOC_TITLE} {VERSION} ｜ 随附官方合约原文见 data/samples/bank_cases/contracts/"
            tw = self.w(t, 7.0)
            self.page.insert_text((PW - M_R - tw, 26), t, fontsize=7.0, fontname="myr", color=MUTED)
            self.page.draw_line(fitz.Point(M_L, 36), fitz.Point(PW - M_R, 36), color=LINE, width=0.5)
        self.page.draw_line(fitz.Point(M_L, PH - 46), fitz.Point(PW - M_R, PH - 46), color=LINE, width=0.5)
        self.page.insert_text((M_L, PH - 34), f"{VERSION} · {DATE} · 案例条款据公开裁判文书/监管通报摘录，非合同原件",
                              fontsize=7.2, fontname="myr", color=MUTED)
        num = str(self.no + 1)
        nw = self.w(num, 8.4)
        self.page.insert_text((PW - M_R - nw, PH - 34), num, fontsize=8.4, fontname="myr", color=MUTED)
        self.no += 1
        self.y = M_T

    def banner(self, title: str, subtitle: str, tag: str):
        p = self.page
        p.insert_text((M_L, 88), tag, fontsize=8.6, fontname="myb", color=NAVY_L)
        p.insert_text((M_L, 122), title, fontsize=21, fontname="myb", color=NAVY)
        p.insert_text((M_L, 146), subtitle, fontsize=8.8, fontname="myr", color=MUTED)
        p.draw_line(fitz.Point(M_L, 160), fitz.Point(PW - M_R, 160), color=NAVY, width=1.2)
        self.y = 180

    def h2(self, title: str, sub: str = ""):
        self._flush_h1(34)
        self.ensure(48)
        y0 = self.y + 6
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 3.0, y0 + 15.5), color=None, fill=NAVY)
        self.page.insert_text((M_L + 10, y0 + 12), title, fontsize=10.8, fontname="myb", color=NAVY)
        tw = self.w(title, 10.8, True)
        if sub:
            if M_L + 10 + tw + 12 + self.w(sub, 8.0) <= PW - M_R:
                self.page.insert_text((M_L + 10 + tw + 12, y0 + 12), sub, fontsize=8.0,
                                      fontname="myr", color=MUTED)
            else:
                self.y = y0 + 26
                self.text(sub, 8.0, color=MUTED)
                self.y = max(self.y, y0 + 30)
                return
        self.y = y0 + 26

    def case_card(self, c: dict):
        pad_l, pad_t, pad_r, pad_b = 14.0, 9.0, 10.0, 10.0
        iw = AVAIL - pad_l - pad_r
        label_h = 12.0

        blocks = []  # (lines, size, bold, color, leading, gap_before, label)

        def put(text, size, bold=False, color=INK, leading=1.58, indent=0.0,
                gap_before=0.0, label=""):
            lines = self.wrap(text, size, iw - indent - 8, bold)
            blocks.append((label, lines, size, bold, color, leading, indent, gap_before))

        put(f"{c['no']:02d}　{c['name']}", 9.8, True, NAVY, 1.45)
        put(c["meta"], 7.7, False, MUTED, 1.52, gap_before=3)

        style = {"q": (8.6, INK, "涉案条款文本"), "m": (8.0, MUTED, "可得性说明"),
                 "a": (8.2, NAVY_L, "官方合约对照"), "r": (8.5, RED, "公开披露情况")}
        for kind, text in c["blocks"]:
            size, color, label = style[kind]
            put(text, size, False, color, 1.58, indent=(6 if kind == "q" else 0),
                gap_before=7, label=label)

        put(f"对应要点：{c['pts']}", 8.2, True, NAVY_L, 1.5, gap_before=7)

        h = pad_t + pad_b
        for (label, lines, size, bold, color, leading, indent, gb) in blocks:
            h += gb + len(lines) * size * leading + (label_h if label else 0.0)

        self._flush_h1(h + 24)
        if self.y + h + 10 > PH - M_B - 6:
            self.new_page()
        y0 = self.y
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + AVAIL, y0 + h),
                            color=(0.82, 0.85, 0.89), fill=WHITE, width=0.6)
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 2.8, y0 + h), color=None, fill=NAVY)
        yy = y0 + pad_t
        for (label, lines, size, bold, color, leading, indent, gb) in blocks:
            yy += gb
            if label:
                self.page.insert_text((M_L + pad_l, yy + 8.4), label, fontsize=7.4,
                                      fontname="myb", color=NAVY_L)
                yy += label_h
            lh = size * leading
            for ln in lines:
                self.page.insert_text((M_L + pad_l + indent, yy + size * 0.92), ln,
                                      fontsize=size, fontname="myb" if bold else "myr", color=color)
                yy += lh
        self.y = y0 + h + 11

    def save(self, path: str):
        self.doc.set_metadata({
            "title": f"{DOC_TITLE} {VERSION}",
            "author": "Danteeeee1",
            "subject": "10 个银行合同案例的涉案条款摘录（据公开文书）与随附官方合约原文对照",
            "keywords": "银行合同, 格式条款, 信用卡领用合约, 贷款利率, 担保, 案例",
            "creator": "tools/make_clause_excerpt_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


def build(path: str):
    d = ClauseDoc()
    d.new_page()
    d.banner("案例来源合同条款摘录（附官方合约原文）",
             "10 个银行合同经典问题案例 ｜ 条款文本据公开裁判文书 / 监管通报摘录 ｜ 现行官方合约 PDF 5 份",
             "银行合同条款审查 · 评测样例附件")
    d.callout([
        ("一句话结论：10 个案例的涉案合同原件均未公开，无法下载到“当事人签的那份合同”。", True),
        ("本文件逐案摘录公告文书中的条款原文或转述（引号内为文书直接引用，其余为通报/报道归纳），并随附 3 家银行官网现行公示的信用卡领用合约原文 PDF 作为同类条款对照。现行版本≠涉案年度版本，只能作条款体例、披露方式与“现行如何改写”的参照。", False),
    ], size=8.8)

    d.h1("01", "涉案合同文本可得性总览")
    d.table(["#", "涉案合同 / 条款", "合同原件是否公开", "随附对照"],
            TABLE_ROWS, widths=[0.30, 2.05, 1.55, 1.5], size=7.8, first_bold=True)
    d.bullets([
        "公开可得的只有“现行公示合约”：信用卡领用合约是监管要求公开披露的文本，贷款合同、担保合同、财务顾问协议均不对外公示，判例中的合同也只能见到裁判文书引述的片段。",
        "因此本次交付分两层：① 本摘录（10 案涉案条款文字）；② 5 份官方现行合约 PDF（兴业 3 份、农行 1 份、建行 1 份），用于比对同类条款现在怎么写。",
    ], size=8.6, gap=3)

    d.h1("02", "逐案涉案条款摘录")
    for c in CASES:
        d.case_card(c)

    d.h1("03", "随附官方合约清单与用法")
    attaches = [
        "02　兴业银行信用卡（个人卡）领用合约（立享卡）｜2026-08-18 公示版｜10 页｜creditcard.cib.com.cn/news/other/20260818_3.html",
        "02b 立享信用卡自动分期细则｜2015-04-22 公示页｜3 页｜creditcard.cib.com.cn/apply/other/20150422.html",
        "02c 关于调整部分信用卡分期业务收费标准的公告｜2019-04-04｜1 页｜creditcard.cib.com.cn/news/notice/2019/20190404.html",
        "05　中国农业银行金穗信用卡领用合约（个人卡）ABC(2025)4035-1｜官方 PDF｜13 页｜abchina.com 信用卡频道",
        "10　中国建设银行龙卡信用卡领用协议｜2022-12-16 上传公示 PDF｜15 页｜ccb.com 信用卡频道",
    ]
    d.bullets(attaches, size=8.2, gap=2.5)
    d.callout([
        ("怎么用：① 做评测集时，条款摘录作为“问题条款”文本输入；② 随附合约作为“现行合规写法”对照，做改前/改后两版样例；③ 案例 02/05/10 可直接把官方 PDF 投进系统跑要点包，核对 BCC/BGEN 系列是否命中。", False),
        ("注意：随附合约均为现行版本，与涉案年度版本存在差异（尤其建行现行版已将“任何账户”改为“任一账户”并增加“行使抵销权后将通知甲方”），引用时请以涉案文书引述为准。", False),
    ], size=8.4)

    os.makedirs(os.path.dirname(path), exist_ok=True)
    d.save(path)
    return path


def main():
    p = build(OUT_PATH)
    d = fitz.open(p)
    print(f"已生成 {p}（{d.page_count} 页）")
    d.close()


if __name__ == "__main__":
    main()
