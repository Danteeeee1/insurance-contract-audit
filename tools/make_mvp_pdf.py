#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《银行合同经典案例 10 例 · 第四步工程 MVP 细化方案》PDF。

与 docs/银行合同经典问题案例_10例.md、docs/第四步工程MVP细化方案_v1.0.md 同源（文字在本文件内维护）。
复用 tools/make_intro_pdf.py 的排版引擎。

运行：python tools/make_mvp_pdf.py
输出：docs/银行合同案例10例与第四步MVP细化方案_v1.0.pdf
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

DOC_TITLE = "银行合同经典案例 10 例 · 第四步工程 MVP 细化方案"
VERSION = "v1.0"
DATE = "2026-12-16"
OUT_NAME = "银行合同案例10例与第四步MVP细化方案_v1.0.pdf"

PW, PH = base.PW, base.PH
M_L, M_R, M_T, M_B = base.M_L, base.M_R, base.M_T, base.M_B
AVAIL = base.AVAIL
NAVY, NAVY_L, RED, INK, MUTED, LINE, BAND, WHITE = (
    base.NAVY, base.NAVY_L, base.RED, base.INK, base.MUTED, base.LINE, base.BAND, base.WHITE,
)


class MvpDoc(base.Doc):
    def new_page(self, header: bool = True):
        self.page = self.doc.new_page(width=PW, height=PH)
        self.page.insert_font(fontname="myr", fontfile=base.FONT_R)
        self.page.insert_font(fontname="myb", fontfile=base.FONT_B)
        self.page.draw_rect(fitz.Rect(0, 0, PW, 3.2), color=None, fill=NAVY)
        if self.no > 0:
            t = f"{DOC_TITLE} {VERSION}"
            tw = self.w(t, 7.4)
            self.page.insert_text((PW - M_R - tw, 26), t, fontsize=7.4, fontname="myr", color=MUTED)
            self.page.draw_line(fitz.Point(M_L, 36), fitz.Point(PW - M_R, 36), color=LINE, width=0.5)
        self.page.draw_line(fitz.Point(M_L, PH - 46), fitz.Point(PW - M_R, PH - 46), color=LINE, width=0.5)
        self.page.insert_text((M_L, PH - 34), f"{VERSION} · {DATE} · 刘宗佑 / 乔昱皓 / 曹敬雨",
                              fontsize=7.6, fontname="myr", color=MUTED)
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
        self.page.insert_text((M_L + 10, y0 + 12), title, fontsize=10.2, fontname="myb", color=NAVY)
        tw = self.w(title, 10.2, True)
        yy = y0 + 24
        if sub:
            sw = self.w(sub, 7.6)
            if M_L + 10 + tw + 10 + sw <= PW - M_R:
                self.page.insert_text((M_L + 10 + tw + 10, y0 + 12), sub, fontsize=7.6,
                                      fontname="myr", color=MUTED)
            else:
                for k, ln in enumerate(self.wrap(sub, 7.6, AVAIL - 10)):
                    self.page.insert_text((M_L + 10, yy + 8 + k * 11.5), ln, fontsize=7.6,
                                          fontname="myr", color=MUTED)
                yy += 8 + len(self.wrap(sub, 7.6, AVAIL - 10)) * 11.5
        self.y = yy

    def save(self, path: str):
        self.doc.set_metadata({
            "title": f"{DOC_TITLE} {VERSION}",
            "author": "Danteeeee1",
            "subject": "银行合同经典问题案例 10 例与第四步工程 MVP 细化方案",
            "keywords": "银行合同, 格式条款, 信用卡, 担保, DOCX 批注, MVP, 智能法审",
            "creator": "tools/make_mvp_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


# ---------------- 案例数据 ----------------
CASES = [
    {
        "name": "某银行诉潘某、李某金融借款合同纠纷案 · 利率调整格式条款未提示说明",
        "meta": "四部门金融消费者保护典型案例·案例一（2026-10-12 发布）；一审 (2023)粤0606民初26168号",
        "story": "借款 75 万元，初始利率 6.9%；逾期超 15 天则利率调整为一年期 LPR 四倍、罚息再上浮 50%、违约责任追溯至放款日 → 年化 23.10%。",
        "hold": "调整利率条款是与借款人有重大利害关系的格式条款，未加粗、与主利率/逾期条款割裂，未达到“足以引起注意”标准，银行未履行提示说明义务，该条款不成为合同内容；仅支持 6.9% 与 10.35% 罚息，23.10% 的罚息复利及对应律师费不予支持。",
        "use": "做“利率跳升条款”黄金样例：查是否出现 LPR 倍数/上浮/追溯表述 + 该段是否加粗着色 + 是否折算年化；再配一个加粗版做对照。",
        "ids": "BGEN-001/002/014/015 · BLOAN-008/009/012",
    },
    {
        "name": "兴业银行默认勾选信用卡自动分期起始金额",
        "meta": "银保监消保发〔2021〕12号 通报（2021-07-07）",
        "story": "“立享卡”分期起始金额原为 5000/10000/20000 三档，2019 年 3 月起默认 3000 元，办卡时无法选择其他档位，申请表与线上页面均未提示；涉及 4.54 万张、分期收入 3573.64 万元。",
        "hold": "侵害消费者自主选择权，违反《商业银行信用卡业务监督管理办法》及国办发〔2015〕81号；同通报还含存贷挂钩、按揭搭售意外险等共 6 类问题。",
        "use": "查“默认勾选 / 默认分期 / 自动分期 / 仅可通过客服修改”措辞；同时是反例——若合同写明“经客户自主勾选”，不能误报。",
        "ids": "BCC-010/013 · BGEN-016/017",
    },
    {
        "name": "建行西安经开区支行违规设置不公平合同条款、加重借款人责任",
        "meta": "陕银保监罚决字〔2021〕37号（2021-05-10），罚款 8 万元；依据《商业银行法》第73条",
        "story": "行政处罚案由直接就是“违规设置不公平合同条款，加重借款人责任”；公开文书未披露具体条款文本。",
        "hold": "合同条款问题不仅是民事无效风险，也可被监管直接处罚——与行方“依据为法律法规和监管要求”的口径对齐。",
        "use": "答辩论据；不宜作为条款级标注样本。",
        "ids": "BGEN-001/005/006",
    },
    {
        "name": "信用卡分期息费、违约金格式条款未提示说明案",
        "meta": "湖南平江县法院（2022-03 报道）",
        "story": "分期 10 万元、36 期、总费率 9.5%（手续费 9500 元）；逾期后银行主张本金 4.88 万 + 利息 1.96 万 + 违约金 1.20 万；持卡人称工作人员只说月还三千多、未说明违约金与逾期利息。",
        "hold": "《申请表》《领用合约》为预先印制格式条款，银行对利息、复利、费用、违约金未明确提示说明 → 持卡人主张不成为合同内容获支持；逾期利率改按借期内利率（年 3.166%）上浮 40%，即 4.4324%。",
        "use": "评测集“信用卡领用合约·无提示”样例；提示检测器关注“重要提示”栏是否存在、是否显著、是否与年化利率同区展示。",
        "ids": "BCC-001/002/017 · BGEN-001/002",
    },
    {
        "name": "农行某支行诉李某信用卡纠纷案 · 息费违约金总计以年 24% 为限",
        "meta": "(2021)鲁0305民初1958号（2021-07-29 判决，已生效）；鲁法案例【2021】495",
        "story": "领用合约约定利息日万分之五、违约金最低还款额未还部分 5%、取现费 1% 及现金分期费；欠本金 96977.47 元，息费违约金手续费 6828.87 元。",
        "hold": "银行已尽提示说明义务，按约定计收；但依《银行卡纠纷规定》第 2 条第 2 款，利息、违约金、手续费总计以年利率 24% 为限（不参照民间借贷 LPR 四倍）。",
        "use": "“高息费堆叠”样例：利率、违约金 5%、取现费是否在同一处汇总披露并给算例。",
        "ids": "BGEN-015 · BCC-002/017/018",
    },
    {
        "name": "共同借款人授信额度调整格式条款无效案",
        "meta": "浙江湖州中院（2026 年浙江法院网 / 《法律适用》刊载）",
        "story": "夫妻共同签授信 8 万元；银行依丈夫单方申请调升至 15 万元；丈夫手机银行自助支用 15 万元后逾期；合同约定“额度调整只通知借款人”“每笔借款均为共同合意”。",
        "hold": "条款将额度调整与实际借款交由借款人单方操作，共同借款人不知情、无法参与，不合理加重责任、剥夺知情权同意权，且未证明提示说明 → 对共同借款人不发生效力；仅按原同意的 8 万元本息承担共同还款责任。",
        "use": "最适合“夜间批量扫”的条款：主体=共同借款人/共同申请人；行为=调额/调升授信；排除=仅通知借款人/无需另行同意/视为合意。",
        "ids": "BGEN-004/006 · BLOAN-002/007（缺专项要点，见 §03）",
    },
    {
        "name": "光大银行侵害消费者权益案 · 个贷捆绑保险、存贷挂钩、质价不符",
        "meta": "银保监消保发〔2021〕3号 通报（2021-02-02）",
        "story": "个贷授信准入条件仅为“已向指定保险公司投保个人贷款保证保险”，涉 8 家分行 59.56 亿元；10 家分行要求以结构性存款/定期存单/预存“还款保证金”作为放款条件；收财务顾问费 6269.5 万元但无实质服务（成果早于协议日）。",
        "hold": "侵害知情权、自主选择权、公平交易权、财产安全权；违反银监发〔2012〕3号、国办发〔2015〕81号等。",
        "use": "暴露要点包缺口：无“存贷挂钩/以贷转存/预存保证金作放款条件”专项要点 → 建议新增 BLOAN-021；“顾问费”需限定“未提供实质服务”，纯规则易误报。",
        "ids": "BGEN-013/016 · BLOAN-015",
    },
    {
        "name": "张某诉某信用卡中心隐私权纠纷案 · 催收向非预留联系人披露欠款",
        "meta": "北京石景山法院（2025-03 报道）；对照北京西城、海淀两案",
        "story": "催收人员在预留手机号无果后上门走访，获取张某外甥手机号并告知其欠款及具体金额；监管复函确认“泄露欠款信息、催收话术不当”。",
        "hold": "欠款信息属隐私信息，未经同意不得向他人泄露；向非预留联系人披露→侵犯隐私权，判书面赔礼道歉。西城区案：将联系人手机号提供给催收机构→侵犯个人信息权益，应删除。",
        "use": "查催收条款是否出现“亲友/家属/同事/紧急联系人/其转告”，是否约定披露欠款金额，第三方催收是否告知，是否设单独同意栏。",
        "ids": "BGEN-023/024/019/021 · BCC-008/020",
    },
    {
        "name": "运盛医疗违规担保案 · 上市公司担保未审查决议与公告",
        "meta": "2019 年度人民法院十大商事案件（上海一中院二审）；补充：*ST 信通案（最高法，担保无效、赔不能清偿部分 50%）",
        "story": "借款协议担保人处加盖上市公司运盛医疗印章及原法定代表人印章，签约前公司已公告法定代表人变更；债权人未审查股东会/董事会决议与公告。",
        "hold": "上市公司对外担保须经董事会或股东大会决议并披露；债权人负必要形式审查义务，未审查的非善意相对人，担保对其不发生效力。对应担保制度解释第 9 条。",
        "use": "银行作债权人时的“必设条款”：担保合同应载明已完成决议并已审查公告；评测集专设“上市公司保证合同缺决议声明”样例。",
        "ids": "BGUA-007/008",
    },
    {
        "name": "郎某诉某银行丰都支行存款扣划案 · 两审结论相反，分水岭在授权与提示",
        "meta": "重庆三中院 (2021)渝03民终2107号；一审 (2021)渝0230民初4468号；《中国法院2023年度案例》",
        "story": "4 年间支行从郎某工资卡、社保卡扣划 76411.41 元冲抵信用卡欠款，而约定还款账户是另一张尾号 5745 的卡；领用协议第七条第⑨款约定“有权从甲方在本行开立的任何账户上扣收任何币种款项”。",
        "hold": "一审：无合同依据、账户不符 → 判赔 76411.41 元及利息；二审：该格式条款有效、银行已尽提示说明且持卡人签字确认 → 撤销一审、驳回诉请；执行程序外可自助实现债权。分水岭是授权范围与提示说明。",
        "use": "查合同是否有“从本行任一账户直接扣划”、是否加粗并单独确认、授权是否限定账户/用途、是否写“无需通知”；评测集做“授权模糊版（应报高）/限定+显著提示版（应不报）”两版对抗样例。",
        "ids": "BGEN-025 · BCC-006",
    },
]

GAPS = [
    ["新增 BLOAN-021", "是否以存贷挂钩、以贷转存、预存“还款保证金”作为放款/授信条件", "案例 7", "llm", "高"],
    ["新增 BLOAN-022", "授信额度调升是否需共同借款人/担保人书面同意，能否由借款人单方操作", "案例 6", "llm", "高"],
    ["新增 BGUA-021", "担保合同是否声明已审查上市公司公开披露的担保决议/公告", "案例 9", "keyword_present", "高"],
    ["加严 BLOAN-009", "利率调整机制（LPR 倍数/上浮/追溯放款日）须加粗 + 折算年化", "案例 1", "highlight+llm", "高"],
    ["加严 BCC-002/017", "“重要提示”是否显著列示利息、复利、违约金、手续费计算方式并附算例", "案例 4、5", "llm", "高"],
    ["加严 BGEN-023", "催收条款“向亲友/家属/同事/紧急联系人披露欠款金额”", "案例 8", "keyword_absent 扩词", "红线"],
    ["加严 BGEN-025/BCC-006", "扣划授权须限定账户用途、加粗、通知前置；“无需通知”属加重", "案例 10", "llm", "高"],
]


def build(path: str):
    d = MvpDoc()
    d.new_page()
    d.banner(
        DOC_TITLE,
        f"案源：最高法/金融监管总局/裁判文书公开信息 ｜ 编制 {DATE} ｜ 团队：刘宗佑 · 乔昱皓 · 曹敬雨",
        "案例校准 · 工程落地",
    )
    d.stats([
        ("10 例", "真实案例（6 司法 + 4 监管）"),
        ("7 条", "反推的要点包 v1.1 候选"),
        ("5 项", "第四步工程任务（T1–T5）"),
        ("12/22", "DOCX 端到端演示日"),
    ])
    d.callout([
        ("结论一", True),
        ("这 10 个案例覆盖了 90 条银行要点里最容易被“真实世界”检验的 8 类条款：利率跳升、格式条款提示、默认勾选/捆绑、"
         "息费堆叠、共同借款人调额、存贷挂钩、催收披露、扣划授权与上市公司担保。每条都能映射到现有要点 ID，"
         "可直接变评测集的对抗样例；同时反推出 7 条要点包 v1.1 候选（3 新增 + 4 加严）。", False),
        ("结论二", True),
        ("第四步不重写引擎：新增 DOCX 读入/批注两个适配层 + 统一 Anchor 抽象，把模型层包成多端点路由与缓存，"
         "界面补 docx 上传与四类导出；12/18 09:00 冻结接口，12/22 晚演示“DOCX 借款合同 → 通用+借款包 → 分级清单 → 意见书+批注 DOCX”。", False),
    ])

    # ---- 01 一览 ----
    d.h1("01", "十个案例一览")
    rows = [[f"{i:02d}", c["name"].split(" · ")[0].replace("某银行诉", "").replace("案", ""),
             c["meta"].split("（")[0].split("；")[0], c["story"], c["ids"]]
            for i, c in enumerate(CASES, 1)]
    d.table(["#", "案例", "来源 · 时间", "问题条款 / 行为（摘要）", "对应要点"],
            rows, widths=[0.24, 1.15, 1.05, 1.95, 1.15], size=7.2)

    # ---- 02 逐案 ----
    d.h1("02", "逐案：案情 · 认定 · 怎么用")
    for i, c in enumerate(CASES, 1):
        d.ensure(66)
        d.h2(f"{i:02d}　{c['name'].split(' · ')[0]}", c["meta"])
        d.bullets([
            f"案情：{c['story']}",
            f"认定：{c['hold']}",
            f"用法：{c['use']}　｜　对应要点：{c['ids']}",
        ], size=8.1, gap=1.8)

    # ---- 03 缺口 ----
    d.h1("03", "案例反推：要点包 v1.1 候选（暂不直接改已发布的 90 条）")
    d.table(["建议", "事项", "来源", "方法", "等级"],
            GAPS, widths=[0.82, 2.75, 0.52, 0.78, 0.35], size=7.4, first_bold=True)
    d.text("说明：以上 7 条先记为 v1.1 候选，经法务评审后再发布，避免未评审改动影响已推送的 bank v1.0.0；"
           "若评审来不及，可先只加 word 词表（不影响 schema）用于第 5 步评测。", size=7.6, color=MUTED)

    # ---- 04 目标 ----
    d.h1("04", "第四步目标（Definition of Done）与边界")
    d.bullets([
        "上传 ≥20 页 DOCX 借款合同 → 勾选「银行合同通用 + 借款合同」→ 得分级风险清单（红线/高/中/提示），每条含要点编号、结论、原文摘录、依据、建议；",
        "一键导出三件套：意见书 DOCX（摘要表 + 逐条意见 + 依据）、审查台账 CSV、批注版 DOCX（Word 批注，锚到被命中条款句）；",
        "回读批注 DOCX：批注数 == 可锚定命中数；批注文字固定四行（【等级·ID】标题 / 结论 / 依据 / 建议），单条 ≤260 字；",
        "关模型（离线）只出规则类结论；模型不可用不崩溃，语义类转“需人工确认”并尽量锚定原文；",
        "python tools/selftest.py --no-ocr 全绿（新增用例 7–12）；原保险 PDF 链路零回归。",
    ], size=8.4, gap=2.0)
    d.text("边缘（本步不做）：.doc/.xls 旧格式、加密文档、纯图片 DOCX、修订痕迹合并、行内系统回写（二阶段）、目录级并发批量。",
           size=7.8, color=MUTED)

    # ---- 05 关键设计 ----
    d.h1("05", "关键设计（先冻结接口，再分工）")
    d.h2("① 统一锚点 Anchor（core/anchor.py，新）")
    d.bullets([
        "Anchor(kind=pdf|docx, page, bbox, para_idx, char_start, char_end, clause_label)；Line 增 char 字段，Clause 增 anchors（默认由 pno/bbox 生成，旧代码不动）；",
        "Finding.evidence 新增 para_idx/char_start/char_end/clause_label，bbox 可为 None；二者皆空的项计 anchored_missing，沿用现有摘要统计。",
    ], size=8.2, gap=1.6)
    d.h2("② DOCX 读入与切分（core/loader_docx.py，新）")
    d.bullets([
        "按 document.element.body 子元素顺序遍历段落与表格，保证与 Word 顺序一致；表格单元格按“虚拟段落”入索引（寻址 tbl:r:c）；",
        "每段记录 style、bold、w:shd 底纹、numPr 自动编号；生成 Line 交给现有 parse_clauses（第X条 / 一、/（一）/1.1 两套编号器原样复用）；",
        "若“第X条”在自动编号里（p.text 读不到）→ 按样式+加粗短句做 fallback 条款边界；页眉页脚/文本框不入正文。",
    ], size=8.2, gap=1.6)
    d.h2("③ DOCX 批注输出（core/annotate_docx.py，新）")
    d.bullets([
        "本机 python-docx 1.2.0 自带批注 API（已实测：Document.add_comment(runs, text, author, initials) 写出 word/comments.xml，可回读）；",
        "char 偏移映射到 Run：边界落在 run 中间时先拆 run（保留 rPr），再给精确片段挂批注；段级命中锚整段；",
        "返回 (bytes, stat) 与 annotate_bytes 同形；批注失败不阻断意见书导出（沿用 app.py 的 try/except 结构）；T2 增加 WPS 打开验证一步。",
    ], size=8.2, gap=1.6)
    d.h2("④ 合同级分批（core/batch.py，新）")
    d.bullets([
        "条款索引（条款号+标题+首句+关键词 n-gram）→ 按要点 title/params 词面召回 Top-K=8 条款 + 前后邻居 → 按 6k token 预算分批；",
        "批内同一条款只送一次，跨批共享 LLM 缓存；结果按 checkpoint id 合并（取最高等级 + 摘录去重）；规则类方法不走分批；",
        "开关 batch.enabled / top_k / token_budget / threshold_pages=15——15 页以下完全走原路径，保证与现有 110 条保险测评可比。",
    ], size=8.2, gap=1.6)
    d.h2("⑤ 行内模型适配层（core/llm_router.py，新；core/llm.py 改）")
    d.bullets([
        "config.yaml 增 llm.providers[]（name/base_url/model/api_key_env/max_ctx/concurrency/timeout/tasks）与 active/fallback/retry/cache；旧 llm: 段映射为 providers[0]；",
        "任务路由：judge→active；find_anchor/recheck→按 tasks 匹配；失败走 fallback；仍失败：judge 返回 None（该条转“需人工确认”），锚定退化为关键词定位；",
        "重试 1–2 次（指数退避）、JSON 校验、引文回验（quote 必须原文可见）、sha1 缓存（模型+提示+上下文片段，换模型/改要点即失效）、按 provider 限流；",
        "allow_cloud_default=false：不再默认回落 DeepSeek 云端；保留本机现有配置兼容；LLM_MOCK=1 提供确定性 mock，无内网也能演示 T5 全链路。",
    ], size=8.2, gap=1.6)
    d.h2("⑥ 界面与导出（app.py 改；core/report.py 增 to_docx）")
    d.bullets([
        "上传类型增 docx；load_document 按扩展名分派 loader_pdf / loader_docx；Document.kind 标明；结果页 DOCX 显示“第 X 段 · 条款号 · 摘录”；",
        "导出四按钮：意见书 DOCX / 意见书 Markdown（沿用）/ 台账 CSV（沿用 to_csv_bytes）/ 批注版 DOCX（PDF 输入仍为批注 PDF）；批量失败不中断。",
    ], size=8.2, gap=1.6)

    # ---- 06 WBS ----
    d.h1("06", "WBS 与排期（12/18 09:00 接口冻结；12/22 18:00 演示）")
    wbs = [
        ["T0 接口冻结 + 样例", "刘宗佑", "core/anchor.py（新）、loader.py（加 char/kind）、data/samples/docx/",
         "12/18 09:00", "Anchor 可 import；1 份 ≥20 页 DOCX 借款合同 + 3 份小样例（表格/编号/缺条款）"],
        ["T1 DOCX 读取 + 切分", "曹敬雨", "core/loader_docx.py（新）、loader.py（分派）、clause.py（小改）",
         "12/19 18:00", "条款数 ≥5；每条有 Anchor(para_idx)；同内容 PDF/DOCX 条款标题集合一致"],
        ["T2 DOCX 批注输出", "曹敬雨", "core/annotate_docx.py（新）",
         "12/20 18:00", "回读批注数==可锚定命中数；批注文本含【高风险·BLOAN-001】；WPS 可打开看到批注"],
        ["T3 合同级分批", "刘宗佑", "core/batch.py（新）、core/engine.py（入口按配置）",
         "12/21 12:00", "40 条合成文本开/关结果一致；mock 下调用量降 ≥40%；长条款窗口不截断锚点"],
        ["T4 模型适配层", "刘宗佑", "core/llm.py（改）、core/llm_router.py（新）、config.yaml 示例段",
         "12/20 18:00", "无 key 降级/主 500 走 fallback/二次调用命中缓存/非法 JSON 重试/quote 不在原文视为失败"],
        ["T5 界面接入与导出", "曹敬雨", "app.py（改）、core/report.py（to_docx）",
         "12/22 12:00", "docx 上传→选包→结果→四导出可走通；导出文件名规范；streamlit 手动验证"],
        ["T6 联调 + 回归 + 演示", "全员", "tools/selftest.py（用例 7–12）、docs/第四步演示脚本.md",
         "12/22 18:00", "selftest --no-ocr 全绿；validate_packs 0 问题；3 分钟演示脚本/录屏"],
    ]
    d.table(["任务", "负责", "新增/改动文件", "完成", "验收（可自动断言）"],
            wbs, widths=[0.95, 0.42, 1.5, 0.5, 1.75], size=7.2, first_bold=True)
    d.text("并行：曹敬雨 T1→T2→T5 一条链；刘宗佑 T0→T3、T0→T4 一条链；12/21 晚合流。T3 降级方案：先做 Top-K 路由（无跨批合并）即可演示；"
           "T5 若卡住，先保意见书 + 台账 + 批注 DOCX 三个最小集。", size=7.6, color=MUTED)

    # ---- 07 测试 ----
    d.h1("07", "测试与验收")
    d.bullets([
        "自测新增用例 7–12：7 DOCX 读取/切分；8 批注回读与数量一致；9 PDF/DOCX 差分（同内容两格式命中集合一致）；"
        "10 模型降级（500→fallback；无 key→需人工确认）；11 缓存命中（HTTP 计数不增）与 key 随要点版本变化；12 长合同分批（一致+调用下降）。",
        "性能（演示口径）：20 页 DOCX，规则要点 ≤8s，开模型（mock）全流程 ≤30s；真实行内模型目标 ≤90s；>50 页走分批目标 ≤3min。",
        "稳定性：单文件异常不中断批量；批注失败不阻断意见书；原保险 PDF 链路跑旧用例零回归；annotate_bytes 签名不变。",
    ], size=8.3, gap=2.0)

    # ---- 08 风险 ----
    d.h1("08", "风险与应对")
    risks = [
        ["行内模型非 OpenAI 兼容 / 地址未给", "T4 真联调无法闭环", "Mock + adapter 交付；演示用本机 DeepSeek；拿到规范后只改 providers"],
        ["千问/kimi/glm JSON 遵循率参差", "判定不稳、人工确认变多", "response_format/json 校验 + 重试 1 次 + quote 回验；失败转人工"],
        ["DOCX 自动编号不在 text 里", "“第X条”切不出", "读 numPr + 样式/加粗短句 fallback 编号器"],
        ["用户给 .doc / 加密 / 纯图片 DOCX", "读不了", "上传即校验并明确提示“另存 .docx 或改走 PDF”，不静默失败"],
        ["WPS/Word 批注兼容", "打开看不到批注", "走标准 comments OOXML；T2 验收加 WPS 打开；保留意见书兜底"],
        ["分批带来召回损失 / 时间紧", "评测口径不一致 / 演示延期", "15 页阈值内走老路径；评测对比开关差 >2pt 调 Top-K；预设 T3/T5 降级"],
    ]
    d.table(["风险 / 依赖", "影响", "应对（默认动作）"], risks,
            widths=[1.15, 0.9, 2.6], size=7.4)

    # ---- 09 日程与衔接 ----
    d.h1("09", "日程与第 5 步衔接")
    sched = [
        ["12/17", "需求确认单发出；样例 DOCX 收集；T0 接口草案评审（20 分钟）"],
        ["12/18", "09:00 接口冻结；T1 完成段落/表格读取；T4 providers 结构 + mock server 起"],
        ["12/19", "T1 完成（切分+Anchor 断言过）；T3 索引/路由完成；T4 重试/缓存/降级单测过"],
        ["12/20", "T2 完成（批注回读断言过、WPS 验证）；T4 完成；T3 分批合并跑通"],
        ["12/21", "T5 完成（上传→结果→四导出）；T3/T5 联调；晚：3 份样例全链路走通"],
        ["12/22", "补漏 + 用例 7–12 + selftest 全绿；录 3 分钟演示；写第 5 步评测计划；更新 README/记忆"],
    ]
    d.table(["日期", "18:00 检查的产出"], sched, widths=[0.62, 5.2], size=7.5, first_bold=True)
    d.callout([
        ("与第 5 步衔接", True),
        ("本文件 §01–03 的 10 个案例 → 第 5 步评测集的 10 个对抗样例种子（每例改写成“原样 + 修复版”条款，标注 expected_ids / expected_level），"
         "落在 tools/eval_datasets/；eval.py 的锚定准确率直接用 Anchor 计算——PDF 比 bbox/条款号，DOCX 比 para_idx + char 区间；"
         "评测矩阵新增“DOCX 链路”与“开/关模型消融”两行，与四个验收指标（召回率、要点命中准确性、锚定准确性、单份耗时）同口径。", False),
    ], size=8.0)

    d.save(path)


def main():
    out = os.path.join(ROOT, "docs", OUT_NAME)
    build(out)
    doc = fitz.open(out)
    print(f"[ok] {out}  pages={doc.page_count}")
    doc.close()


if __name__ == "__main__":
    main()
