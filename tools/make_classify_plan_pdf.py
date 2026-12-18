#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《合同类型识别与知识库自动选择方案 v1.0》PDF。

与 docs/合同类型识别与知识库自动选择方案_v1.0.md 同源（文字在本文件内维护）。
复用 tools/make_intro_pdf.py 的排版引擎；预演数字来自 tools/type_signal_probe.py。

运行：python tools/make_classify_plan_pdf.py
输出：docs/合同类型识别与知识库自动选择方案_v1.0.pdf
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

DOC_TITLE = "合同类型识别与知识库自动选择方案"
VERSION = "v1.0"
DATE = "2026-12-16"
OUT_NAME = "合同类型识别与知识库自动选择方案_v1.0.pdf"

PW, PH = base.PW, base.PH
M_L, M_R, M_T, M_B = base.M_L, base.M_R, base.M_T, base.M_B
AVAIL = base.AVAIL
NAVY, NAVY_L, RED, INK, MUTED, LINE, BAND, WHITE = (
    base.NAVY, base.NAVY_L, base.RED, base.INK, base.MUTED, base.LINE, base.BAND, base.WHITE,
)


class PlanDoc(base.Doc):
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

    def code(self, lines, size: float = 7.4):
        """浅底等宽代码/结构块（用等宽字体 Consolas 走 insert_text，需内置字体）。"""
        self._flush_h1(20)
        pad, lh = 7.0, size * 1.55
        wrapped = []
        for ln in lines:
            wrapped.extend(self.wrap(ln, size, AVAIL - 22) or [""])
        h = len(wrapped) * lh + pad * 2
        self.ensure(h + 6)
        y0 = self.y
        self.page.draw_rect(fitz.Rect(M_L, y0, PW - M_R, y0 + h), color=None, fill=(0.965, 0.972, 0.982))
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 2.2, y0 + h), color=None, fill=NAVY_L)
        for k, ln in enumerate(wrapped):
            self.page.insert_text((M_L + 12, y0 + pad + size * 0.92 + k * lh), ln,
                                  fontsize=size, fontname="myr", color=INK)
        self.y = y0 + h + 10

    def save(self, path: str):
        self.doc.set_metadata({
            "title": f"{DOC_TITLE} {VERSION}",
            "author": "Danteeeee1",
            "subject": "合同类型识别、合同门控与要点包自动选择方案",
            "keywords": "合同类型识别, 知识库路由, 要点包, 合同门控, 名称区, 保险, 银行, 信用卡, 借款, 担保",
            "creator": "tools/make_classify_plan_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


# ---------------- 数据表 ----------------
PACKS_MAP = [
    ["保险", "通用条款合规", "common.yaml", "通用", "22", "保险域自动带"],
    ["保险", "重大疾病保险", "critical_illness.yaml", "业务", "14", "名称/内容命中即带"],
    ["保险", "医疗保险", "medical.yaml", "业务", "16", "同上；可作附加类型"],
    ["保险", "意外伤害保险", "accident.yaml", "业务", "12", "同上；可作附加类型"],
    ["保险", "人寿保险（寿险）", "life.yaml", "业务", "12", "同上"],
    ["保险", "年金/分红/万能/投连", "annuity.yaml", "业务", "12", "四类产品共用一个包"],
    ["保险", "机动车辆保险", "auto.yaml", "业务", "10", "同上"],
    ["保险", "财产险/责任险", "property_liability.yaml", "业务", "12", "同上；机构名先剥离"],
    ["银行", "银行合同通用", "bank_general.yaml", "通用", "30", "银行域自动带"],
    ["银行", "借款合同（流贷/固贷/银团）", "bank_loan.yaml", "业务", "20", "子类型由包内规则区分，不拆包"],
    ["银行", "担保合同（保证/抵押/质押/最高额/独立保函）", "bank_guarantee.yaml", "业务", "20", "借款合同内担保条款需专章才追加"],
    ["银行", "信用卡（领用合约/章程/分期）", "bank_creditcard.yaml", "业务", "20", "自动分期细则随主合约同包"],
]

DECISION = [
    ["gate 不通过", "不推荐任何包", "—", "提示“疑似非合同/文本不足”，需手动选包"],
    ["名称命中 ≥1，且内容一致", "名称命中集合（最右为主）", "高", "自动预选通用包 + 业务包，可增删"],
    ["名称命中但内容第一为他类且 ≥ max(20, 1.8×S主)", "名称类为主 + 备选", "低", "不预选；展示两类冲突与各自证据，必须人工点选"],
    ["名称无命中，内容 top1 ≥15 且 ≥1.3×top2", "单一主类型", "中", "预选 + “建议确认”角标"],
    ["名称无命中，内容 top1/top2 均 ≥8 且比值 <1.3", "两个候选", "低", "不预选；给候选按钮，必须人工点选"],
    ["域命中但无业务包命中", "仅通用包", "中", "提示“未匹配到业务包，请手动选择”"],
]

LEXICON = [
    ["重大疾病保险\ncritical_illness", "重大疾病保险 / 重疾险 / 重大疾病条款",
     "重大疾病、轻症、中症、疾病保险金、恶性肿瘤、急性心肌梗死、脑中风后遗症",
     "疾病定义、确诊、等待期、特定疾病、多次赔付；“疾病医疗”不归重疾"],
    ["医疗保险\nmedical", "医疗保险 / 医疗险 / 住院医疗 / 医疗费用保险",
     "医疗费用、住院医疗、门诊、免赔额、赔付比例、公费医疗、医疗费用补偿",
     "住院、手术、床位费、检查费、社保；意外险可选“医疗费用”责任不反推医疗包"],
    ["意外伤害保险\naccident", "意外伤害保险 / 意外险 / 意外伤害医疗 / 意外住院津贴 / 综合意外",
     "意外伤害、意外身故、意外伤残、伤残等级、职业类别、意外医疗",
     "外来的、突发的、非本意的、伤残保险金；“意外伤害医疗保险”→ 医疗主 + 意外附"],
    ["人寿保险\nlife", "人寿保险 / 终身寿险 / 定期寿险 / 两全保险",
     "身故保险金、全残保险金、身故或全残、死亡保险金",
     "身故、全残、宽限期、保单贷款、复效、减额交清；含身故责任的重疾/意外不加寿险包"],
    ["年金/分红/万能/投连\nannuity", "年金保险 / 年金险 / 分红型 / 分红保险 / 万能保险 / 投资连结保险",
     "年金、生存保险金、满期保险金、养老金、保证利率、结算利率、现金红利",
     "年金领取、保证领取、累积生息、账户价值；四类共用一个包"],
    ["机动车辆保险\nauto", "机动车辆保险 / 车险 / 车辆损失险 / 第三者责任险 / 交强险",
     "被保险机动车、车辆损失、第三者责任、不计免赔、事故责任",
     "车辆、机动车、车上人员"],
    ["财产险/责任险\nproperty_liability", "企业财产保险 / 家庭财产保险 / 财产一切险 / 责任保险 / 公众责任险 / 雇主责任险 / 产品责任险",
     "财产损失、赔偿限额、责任限额、第三者、自然灾害",
     "先剥离“财产保险股份有限公司”等机构名，再匹配名称模式"],
    ["借款合同\nbank_loan", "借款合同 / 贷款合同 / 流动资金贷款 / 固定资产贷款 / 银团贷款",
     "借款金额/贷款金额、借款用途、提款、受托支付、自主支付、罚息、复利、展期、代理行、牵头行",
     "放款、还款方式、结息、提前还款；流贷/固贷/银团不拆包，由 BLOAN 规则 skip_if_absent 判不适用"],
    ["担保合同\nbank_guarantee", "保证合同 / 抵押合同 / 质押合同 / 担保合同 / 最高额保证·抵押·质押 / 独立保函",
     "保证人、抵押人、出质人、担保范围、保证期间、保证方式、连带责任保证、一般保证、抵押登记、质物、见索即付、主债权",
     "担保、抵押、质押、优先受偿、抵销；借款合同默认不加，需担保专章且强特征 ≥4 种才追加"],
    ["信用卡\nbank_creditcard", "信用卡 / 领用合约 / 领用协议 / 信用卡章程",
     "持卡人、发卡行、信用额度、账单日、到期还款日、最低还款额、预借现金、取现、分期、年费、违约金、免息还款期",
     "透支、账单、还款、现金分期、账单分期；自动分期细则随主合约同包；费率公告/账单 gate 拦下"],
]

PRE_STUDY = [
    ["保险条款（真实条款 10 + 处罚案涉 3）", "13", "13 / 13 过", "13 / 13",
     "11 份单一 + 2 份双标签（意外伤害医疗/意外住院津贴医疗 → 医疗主、意外附）；全部主类型正确"],
    ["信用卡公示文本（主合约 3 + 自动分期细则 1）", "4", "4 / 4 过", "4 / 4",
     "全部命中 bank_creditcard；细则与主合约同包"],
    ["非合同（案例文书 10 + 费率公告 1 + 条款摘录 1）", "12", "12 / 12 拦", "6 / 10 案例文书仍含类型词",
     "不推荐任何包；证明只靠关键词会把案例文书误选成信用卡/借款/担保"],
]

METRICS = [
    ["门控准确率", "合同 vs 非合同（含扫描件）", "≥ 95%"],
    ["域识别准确率", "保险 / 银行 / 混合 / 未知", "≥ 99%"],
    ["主类型 Top-1", "主业务包正确", "≥ 95%"],
    ["推荐包集合 Exact", "应带包集合 == 推荐集合（通用包 + 业务包）", "≥ 90%"],
    ["漏选率", "应带业务包未被推荐 / 应带总数（代价更高）", "≤ 1%"],
    ["低置信 / 弃权率", "输出 低置信或未知 的占比（转人工）", "≤ 10%"],
    ["人工改选率", "上线后用户改动推荐包的比例", "≤ 10% 且可解释"],
    ["多通道一致率", "同内容 PDF 文本 / 扫描 OCR / DOCX 分类一致", "≥ 95%"],
]

CHANGES = [
    ["data/contract_types.yaml", "新增词表、阈值、域映射、门控与清洗正则（本方案 §04 落地）", "YAML 可解析；引用的包全部能在 list_packs() 找到"],
    ["core/classify.py", "新增分类器：classify_document / classify_text / resolve_packs；可选 llm_refine", "无 Streamlit/无 LLM 依赖；同文本同结果；9 条单测全过"],
    ["core/registry.py", "小改：复用 list_packs 做文件名校验与通用包查找", "不破坏 v1/v2 包加载"],
    ["app.py", "选包方式“自动识别 / 手动指定”；结果卡 + chips；多文件逐份选包；低置信运行前置校验；导出 meta", "高置信一键通过；低置信必须人工选；手动模式行为不变"],
    ["core/report.py", "意见书头部与 meta 增“合同类型 / 置信度 / 识别方式”；台账 CSV 增“合同类型”列", "导出可见类型；与要点包版本同列留痕"],
    ["tools/validate_packs.py", "校验 contract_types 引用与正则合法性；业务包缺词表条目时告警", "validate 0 问题；告警可见"],
    ["tools/selftest.py", "新增分类/门控/多文件/降级回归用例（见 §06）", "selftest --no-ocr 全过"],
]

SCHEDULE = [
    ["12/17 上午", "contract_types.yaml 草案 + core/classify.py（门控/域/名称/内容/决策）；type_signal_probe 对齐", "刘宗佑"],
    ["12/17 下午", "app.py 自动模式（结果卡 / chips / 低置信确认 / 多文件逐份包）+ 报告与台账 meta", "曹敬雨"],
    ["12/18 上午", "收集 3–5 份公开/行内借款、担保合同并标注（类型 + 应带包）→ 校准阈值，出盲测 v0", "乔昱皓 / 刘宗佑"],
    ["12/18 下午", "selftest 分类用例 + validate_packs 词表校验 + UI 联调", "刘宗佑 / 曹敬雨"],
    ["12/19", "盲测报告 v1：混淆矩阵、改选日志口径、未过项限期修正", "全员"],
    ["12/20", "行内 20+ 包清单若到位：批量补 contract_types 条目（无词典包 → 仅手动可选）", "乔昱皓"],
    ["12/22", "与第四步演示同台：上传 → 自动识别 → 确认 → 审查 → 导出", "曹敬雨"],
    ["12/25 前", "本方案（含预演/盲测）并入初步方案“知识库匹配”章", "刘宗佑"],
]

RISKS = [
    ["真实借款/担保合同缺位", "bank_loan / bank_guarantee 只有先验模式，阈值未校准",
     "12/18 前补 3–5 份公开/行内合同；上线后按改选日志迭代；低置信必须人工"],
    ["行内 20+ 新包没有词典", "上传新业务合同只能手动选包", "无词表包不自动推荐（只给通用包 + 提示）；导入流程要求附 classify 条目；可让 LLM 起草词表供人审"],
    ["扫描件 OCR 错字 / 断行", "名称模式漏中，退回内容或人工", "名称区取首页前 300 字 + 可选文件名弱提示；正文不足 300 字直接提示手动；低置信不阻塞"],
    ["混合合同 / 双域", "借款 + 担保、银行代销保险、保单质押借款", "多标签仅限名称证据；双域不自动组合，列两域候选由人定主合同"],
    ["名称与正文冲突", "错贴标题或模板未改，选错知识库", "冲突规则（内容第一 ≥ max(20, 1.8×S主)）→ 低置信，展示两候选及证据"],
    ["错误的代价不对称", "漏选业务包 = 漏审红线；多选 = 噪声与耗时", "规则偏召回（可给附加候选），但低置信禁用自动执行；始终展示依据，3 秒可纠"],
    ["词表腐烂", "业务改名、新词未入表，命中率下降", "词表与要点包同版本管理；validate + 双周从改选日志补同义词；季度评审"],
]


def build(path: str):
    d = PlanDoc()
    d.new_page()
    d.banner(
        DOC_TITLE,
        f"适用：保险合同 / 银行合同（PDF 文本与扫描件，后续 DOCX）｜ 编制 {DATE} ｜ 团队：刘宗佑 · 乔昱皓 · 曹敬雨",
        "知识库路由 · 方案 v1.0",
    )
    d.stats([
        ("2 级", "域判定 → 业务包推荐"),
        ("4 个", "银行包：通用 + 3 业务"),
        ("17 / 17", "合同素材过门控且主类型命中"),
        ("12 / 12", "非合同文书被门控拦下"),
    ])
    d.callout([
        ("结论一", True),
        ("采用「两级分类 + 名称区优先 + 合同门控 + 人工确认」：先判保险 / 银行 / 非合同，再在域内推荐 1–n 个业务包"
         "（通用包自动带）。规则离线可跑、可解释、同文件同结果；LLM 只在低置信时做一次受约束复核，不改写高置信结论。", False),
        ("结论二", True),
        ("识别粒度到「要点包」为止：流贷/固贷/银团、独立保函、附加险、分期档位等产品差异不靠拆知识库，"
         "继续由包内 skip_if / skip_if_absent 与判定参数处理，避免分类标签和知识库数量双爆炸。", False),
        ("结论三", True),
        ("现有 29 份公开素材预演：17 份合同/附属规则全部过门控且主类型命中（保险 13/13、信用卡 4/4）；"
         "12 份非合同（10 份案例文书、费率公告、条款摘录）全部拦下。10 份案例文书中有 6 份名称区出现银行类型词，"
         "说明只靠关键词会选错库。银行借款/担保缺真实样例，待补 3–5 份合同模板校准。", False),
    ])

    # ---------------- 01 ----------------
    d.h1("01", "问题、输出与边界")
    d.bullets([
        "触发时机：上传文件 → load_document 得到文本（OCR 已完成）→ classify_document(doc) → 推荐要点包 → 用户确认 → "
        "才 parse_clauses + run_audit。识别不依赖条款切分，也不调用大模型（高置信路径）。",
        "识别对象：单份合同文本（含扫描件 OCR 文本）。一次上传多份时逐份识别、逐份选包；文件名只作弱提示，默认不参与（“新建文档.pdf”不可信）。",
        "输出给界面与报告的是「通用包 + 业务包」文件列表，不是抽象类型名——避免映射层二次口径。",
    ], size=8.4, gap=2.0)
    d.code([
        "ClassifyResult(",
        "  domain          = \"保险\" | \"银行\" | \"混合\" | \"未知\"",
        "  gate            = \"合同\" | \"非合同\" | \"文本不足\"",
        "  business_packs  = [\"bank_loan\", \"bank_guarantee\"]          # 0..n 个业务包",
        "  packs           = [\"bank_general.yaml\", \"bank_loan.yaml\", \"bank_guarantee.yaml\"]",
        "  primary         = \"bank_loan\"                              # 主类型（全称见 §04）",
        "  confidence      = \"高\" | \"中\" | \"低\"",
        "  evidence        = {zone:\"…\", title_hits:[…], strong:[…], rules:[\"G-02\",\"T-01\"]}",
        "  alternatives    = [{\"pack\":\"bank_guarantee\",\"score\":…}]   # 低置信时的候选",
        "  gate_metrics    = {chars:12000, self_ref_density:1.9, ratio:0.89}",
        "  source          = \"rule\" | \"rule+llm\" | \"manual\" )",
    ], size=7.3)
    d.bullets([
        "三条底线 —— ① 不硬猜：低置信、非合同、或域命中但无业务包 → 不自动预选业务包，只给候选交人工；"
        "② 不越权：通用包可随域自动带，业务包必须显示命中依据，最终勾选永远由用户确认；"
        "③ 可审计：识别类型、置信度、命中规则/证据词、识别来源（自动 / LLM / 人工改选）写入意见书与台账。",
        "不做：产品级细类（如“百万医疗 2025 版”）、跨文件主从合同勾稽、按条款好坏反改类型、替用户直接执行审查。",
    ], size=8.4, gap=2.0)

    # ---------------- 02 ----------------
    d.h1("02", "类型 → 知识库映射（现有 12 个要点包）")
    d.text("识别只决定“加载哪些包”，不改任何包的内容与 schema；通用/业务、领域/版本等元数据沿用 schema v2 的 pack_type / domain。",
           size=8.2, color=MUTED)
    d.table(["域", "识别类型（标签）", "要点包文件", "性质", "条数", "命中后处理"],
            PACKS_MAP, widths=[0.34, 1.55, 1.25, 0.36, 0.32, 1.85], size=7.1, first_bold=True)
    d.bullets([
        "组合规则：保险 = common.yaml + 险种包（通常 1 个，主险 + 附加险/复合可 2 个）；银行 = bank_general.yaml + 业务包（通常 1 个，混合合同可 2 个）。",
        "多标签只源于名称区明确出现另一类型（如“意外伤害医疗保险”→ 医疗主 + 意外附；“借款及担保合同”→ 担保主 + 借款附），"
        "或借款合同含独立担保专章（见 §03，降为中置信并需确认）；不因正文偶发词追加包。",
        "域认出但 0 个业务包（存款 / 理财 / 结算合同，或行内新业务包尚未配置词表）→ 只带通用包，并提示“未匹配业务包，请手动选择”；不硬塞最接近的包。",
        "双域命中（银行代销保险、保单质押借款等）→ domain=混合：只展示两域候选，不自动组合（两域通用包同时上会带来大量不适用与噪声），由用户指定主合同归属。",
        "通用包可取消；用户的每一次修改回写 source=manual，与自动结果一起入库，用于计算“人工改选率”并反哺词表。",
    ], size=8.4, gap=1.8)

    # ---------------- 03 ----------------
    d.h1("03", "识别流程：门控 → 判域 → 类型 → 兜底（五层）")
    d.h2("① 预处理与名称区 zone", "名称优先，正文只作佐证")
    d.bullets([
        "文本归一：去空白、全角空格、点线引导符与私用区字形；原始行文本保留，用于界面展示证据。",
        "名称区 = 首页全部文本（包含被目录检测标成“阅读指引”的行）+ 归一后前 300 字；先剥离机构名"
        "（正则：…财产保险 / 人寿保险 / 健康保险 / 养老保险 / 保险股份有限公司）。"
        "不剥离会把“众安在线财产保险股份有限公司”判成财产险。",
        "为什么不用字号：13 份保险条款里有 6 份首页是阅读指引/目录，最大字号落在栏目名上，且标题常被点线拆碎；"
        "“首页文本前 300 字 + 模式”预演 13/13 命中，字号/页眉留作二期增强。",
    ], size=8.4, gap=1.8)

    d.h2("② 合同门控 gate", "先排除“不是合同”的文件，再谈分类")
    d.bullets([
        "指标：n = 正文归一化字数（排除目录页）；sr = 自指词次数（本合同 | 本协议 | 本合约 | 本条款 | 本保险合同 | 本主险合同）；"
        "ng = 非合同词次数（本院认为 | 判决如下 | 裁定 | 一审 | 二审 | 罚款 | 行政处罚 | 通报 | 侵害消费者权益 | 案例 | 来源： | 编辑）。",
        "判定（初始阈值）：n ≥ 300 且 sr/n×1000 ≥ 0.5 且 sr/(sr+ng+0.1) ≥ 0.5 → 合同；否则“非合同/存疑”，不自动推荐。",
        "预演：合同组自指密度 0.7–8.1 / 千字、比值 0.65–1.00，全部通过；案例文书比值 ≤ 0.36（最高湖州案 1.0 / 千字、0.36）全部拦下。"
        "阈值在标注集上再校准。",
    ], size=8.4, gap=1.8)

    d.h2("③ L1 域判定")
    d.bullets([
        "名称区命中任一保险类型模式 → 保险；命中任一银行类型 → 银行；两域均中 → 混合。",
        "名称区无命中 → 域特征词表（按命中种类计数）。保险：保险人、投保人、被保险人、受益人、保险责任、责任免除、保险期间、保险金、"
        "保险事故、保险费、退保、现金价值（12 词）；银行：贷款人、借款人、持卡人、保证人、抵押人、质押人、贷款、借款、还款、罚息、征信、"
        "授信、信用卡、抵押、质押（15 词）。最高域 ≥ 3 种且 ≥ 2×次域 → 定域，否则“未知”转人工/LLM。",
        "域未知但 gate 通过 → 只提示“未识别合同大类”，不自动选包。",
    ], size=8.4, gap=1.8)

    d.h2("④ L2 类型判定：名称通道 + 内容通道 + 融合", "决策表是全方案的核心")
    d.bullets([
        "名称通道：在 zone 上跑各包 title_patterns。多个命中时按“匹配结束位置最靠右”定主类型（汉语中心词在右）："
        "“意外伤害医疗保险”→ medical 主 + accident 附；“借款及担保合同”→ guarantee 主 + loan 附。",
        "内容通道：正文去重词打分 S = 2×|强特征词| + 1×|核心特征词| + 0.5×首屏命中加权 + 0.25×词频加权 − 1.5×|互斥词|。"
        "只用于同域排序、冲突检测与无名称时的兜底，不单独决定类型——09 意外险正文医疗分 29.2 > 意外 18.5（含可选医疗责任），"
        "只看正文会错勾医疗险包。",
    ], size=8.4, gap=1.8)
    d.table(["情形", "输出", "置信度", "界面行为"], DECISION,
            widths=[1.75, 1.2, 0.42, 1.93], size=7.3, first_bold=False)
    d.bullets([
        "追加规则：无担保名称的借款合同，若含独立“保证条款/担保条款”专章且担保强特征 ≥ 4 种 → 追加 bank_guarantee，"
        "置中置信并要求确认；否则不追加（防“借款合同顺带一句担保”就多带 20 条）。",
        "压制规则：保险责任条款里的“医疗费用”不触发医疗包；“身故保险金”不触发寿险包；机构名先剥离；"
        "费率公告/账单等附属文书由 gate 拦下（费率公告在目录检测下正文为 0 字，直接判文本不足）。",
    ], size=8.4, gap=1.8)

    d.h2("⑤ L3 大模型复核（可选，只做兜底）")
    d.bullets([
        "仅当 confidence=低 且 gate 通过 且模型已启用：单次调用、8 秒超时；输入 zone + 候选类型清单（一句话定义 + 名称模式），"
        "要求严格 JSON：domain / primary / additional / reason / evidence。",
        "校验：pack 必须在候选内；evidence 必须逐字出现在输入里（引文回验，与 engine 同思路）；不合法即丢弃转人工；"
        "缓存键 = sha1(归一文本 + 提示词版本)。",
        "不得改写高置信结果；模型关闭 / 超时 / 非法 JSON → 不阻塞，规则结果不变并转人工。",
    ], size=8.4, gap=1.8)

    d.h2("⑥ L4 人工确认与界面（改 app.py）")
    d.bullets([
        "侧栏新增「选包方式」：◉ 自动识别（默认）○ 手动指定；自动模式下上传后先出识别结果卡，确认后才启用“开始审查”。",
        "结果卡（每份文件）：识别类型 · 置信度 · 推荐包 chips（可点掉 / 追加）· 依据（命中标题词与正文词）· 修改入口；"
        "低置信不预选业务包，只给两个候选按钮；混合/未知只列候选。",
        "多文件：每份独立 ClassifyResult 与 pack_files；审查循环里按文件取 checkpoints（cps_for(file)），结果区与台账逐份显示文件名 · 类型 · 置信度 · 包数。",
        "实现提示（Streamlit）：结果存 st.session_state[\"route_results\"]，以文件哈希判断是否重算；不要依赖 multiselect 的 default 动态生效（仅首渲染），"
        "自动模式用独立结果卡/chips 或 key 化容器；手动模式完全沿用现有多选。",
    ], size=8.4, gap=1.8)

    # ---------------- 04 ----------------
    d.h1("04", "名称模式与特征词表（初始草案）")
    d.text("词表独立配置、法务可改：名称模式是 Python 正则（re.search），强/核心词是子串匹配、按“命中种类”去重（同一词重复出现不加分）；"
           "词表变更只改 YAML，不改代码。下表为预演使用的初始值，随标注集迭代。", size=8.2, color=MUTED)
    d.table(["类型（要点包）", "名称模式（示例）", "强特征词（节选）", "核心词（节选）与压制规则"],
            LEXICON, widths=[0.95, 1.35, 1.85, 2.0], size=6.9, first_bold=True)

    # ---------------- 05 ----------------
    d.h1("05", "配置与工程接入")
    d.h2("① 新增 data/contract_types.yaml（数据驱动，不把词表写进代码）")
    d.code([
        "version: 1",
        "updated: \"2026-12-16\"",
        "gate:",
        "  min_chars: 300",
        "  self_ref: [本合同, 本协议, 本合约, 本条款, 本保险合同, 本主险合同]",
        "  non_contract: [本院认为, 判决如下, 罚款, 行政处罚, 通报, 案例, 来源：]",
        "  min_density: 0.5      # 自指词 / 千字",
        "  min_ratio: 0.5        # 自指 / (自指 + 非合同词)",
        "  strip_patterns: [\"…(?:财产保险|人寿保险|健康保险|保险)(?:股份)?有限(?:责任)?公司\"]",
        "domains:",
        "  保险: {general_pack: common.yaml,       strong_terms: [保险人, 投保人, 被保险人, ...]}",
        "  银行: {general_pack: bank_general.yaml, strong_terms: [贷款人, 借款人, 持卡人, 保证人, ...]}",
        "types:",
        "  - pack: critical_illness.yaml",
        "    domain: 保险            # 必须与包元数据 domain 一致",
        "    label: 重大疾病保险",
        "    title_patterns: [\"重大疾病保险\", \"重疾险\", \"重大疾病条款\"]",
        "    strong_terms: [重大疾病, 轻症, 中症, 疾病保险金, 恶性肿瘤, ...]",
        "    core_terms: [疾病定义, 确诊, 等待期, 特定疾病, 多次赔付]",
        "    anti_terms: []",
        "  # … 其余 9 类同构；pack 必须能在 list_packs() 找到",
    ], size=7.2)
    d.h2("② 新增 core/classify.py（纯函数；不依赖 Streamlit / 判定引擎）")
    d.bullets([
        "classify_document(doc: Document) -> ClassifyResult；classify_text(text: str, zone: str = \"\") -> ClassifyResult（便于单测与离线评测）；"
        "resolve_packs(result, packs) -> list[str]（通用包 + 业务包 → 文件列表，并校验存在）；"
        "llm_refine(result, zone, llm, only_if=\"低\") -> ClassifyResult（可选）。",
        "约束：无全局状态；词表加载失败时退化为 gate=存疑并提示，不崩溃；不 import core.engine / app，便于被 CLI、批处理与评测复用。",
    ], size=8.3, gap=1.8)
    d.h2("③ 接入改动清单")
    d.table(["文件", "改什么", "验收（可断言）"], CHANGES,
            widths=[1.28, 2.3, 1.67], size=7.0, first_bold=True)
    d.bullets([
        "行内 20+ 业务包的接入方式：导入/登记时为新包补一条 contract_types 条目（label + 名称模式 + 8–10 个强词即可起步）；"
        "没有条目的业务包仍可在“手动指定”中勾选，只是不参与自动推荐；validate_packs 对缺条目的业务包给出告警而不是失败。",
        "规则词表的冷启动：可让 LLM 读“包名 + applies_to + 前 10 条要点标题”起草名称模式与强特征词，人工审核后入库（与要点包治理同一流程）。",
    ], size=8.3, gap=1.8)

    # ---------------- 06 ----------------
    d.h1("06", "评测：现有素材预演与盲测计划")
    d.h2("① 公开素材预演（29 份；非盲测，只证明机制可行）")
    d.table(["素材组", "份数", "门控", "名称区命中", "结果"], PRE_STUDY,
            widths=[1.45, 0.34, 0.58, 0.85, 2.1], size=7.1, first_bold=True)
    d.bullets([
        "例 1（名称优先的必要性）：09 平安产险意外伤害保险正文词频 医疗 29.2 > 意外 18.5（含可选医疗责任），按正文最高分会错勾医疗险；"
        "名称区命中“意外伤害保险”→ 主类型意外、医疗不追加。08 定期寿险正文意外分 18.2 紧追寿险 21.8，也靠名称区定主。",
        "例 2（右端中心词）：07 平安意外伤害医疗和疾病医疗保险在名称区同时中 accident / medical → 最右的“医疗保险”为主、意外为附加，"
        "与产品结构一致（两个包都带，可人工去掉一个）。",
        "例 3（门控必要性）：10 份案例文书有 6 份名称区出现“信用卡/借款/担保”（如 04 平江案、10 郎某案），单靠关键词会被选成信用卡/借款/担保包；"
        "自指密度为 0 或比值 ≤ 0.36 → 全部拦下。湖州案合同词 65 次、自指密度 1.0 / 千字，仍因比值 0.36 被拦。",
        "复现：python tools/type_signal_probe.py（输出逐份明细与汇总）。样本与词表均在项目内可见，结果偏乐观；无真实借款/担保样例，bank_loan / bank_guarantee 未实测。",
    ], size=8.3, gap=1.8)
    d.h2("② 盲测指标（12/18 起建；先补合同样例再谈准确率）")
    d.table(["指标", "口径", "目标（上线前）"], METRICS,
            widths=[1.0, 3.1, 1.2], size=7.4, first_bold=True)
    d.bullets([
        "样本：保险 13 + 信用卡 4 先冒烟；12/18 前补 3–5 份公开/行内借款、担保、最高额抵押合同模板；行内能提供时按 50–100 份双人背靠背标注（类型 + 应带包集合）。",
        "错误归因：每条错分必须能归到「词表 / 规则 / 门控 / 数据」四类之一并记入迭代日志；重点看机构名误命中、公告账单误当合同、复合产品双标签、借款含担保、未知新类型、OCR 标题断裂。",
    ], size=8.3, gap=1.8)
    d.h2("③ 回归用例（并入 tools/selftest.py）")
    d.bullets([
        "名称命中重疾 → critical_illness（高）；名称“意外伤害医疗保险”→ 主 medical、附 accident。",
        "机构名“XX财产保险股份有限公司 个人医疗保险条款”→ 不命中 property_liability。",
        "无名称、正文含借款要素（金额/用途/利率/受托支付/罚息）过阈值 → bank_loan（中）；借款合同仅偶发“担保”→ 不追加 bank_guarantee；"
        "含独立担保专章且强特征 ≥ 4 → 追加（中，需确认）。",
        "案例文书文本 / 费率公告（0 字正文）→ gate=False，不推荐包；银行域命中但无业务包 → 仅 bank_general.yaml + 提示；双域 → 混合不自动组合。",
        "LLM 关闭 / 超时 / 返回非法 JSON → 规则结果不变，低置信仍转人工；多文件（保险 + 信用卡）→ 各自用各自的包运行，导出 meta 类型正确。",
    ], size=8.3, gap=1.8)

    # ---------------- 07 ----------------
    d.h1("07", "落地排期与分工（对齐 12/25 初步方案、1 月上旬答辩）")
    d.table(["日期", "产出（可验收）", "负责"], SCHEDULE,
            widths=[0.62, 4.25, 0.85], size=7.4, first_bold=True)
    d.text("与第四步（DOCX/MVP）并行且共用 DOCX/DOC 样例：classify 只吃 load_document 的文本，DOCX 读入落地后自动适用，不需要二次适配；"
           "12/22 演示若来不及接自动模式，先用手动选包，自动识别在 12/25 方案里给预演/盲测结果。", size=7.8, color=MUTED)

    # ---------------- 08 ----------------
    d.h1("08", "风险、依赖与对策")
    d.table(["风险 / 依赖", "影响", "对策（默认动作）"], RISKS,
            widths=[0.98, 1.5, 2.82], size=6.7, first_bold=True, cell_pad=3.8)

    # ---------------- 09 ----------------
    d.h1("09", "需要确认的未决事项")
    d.bullets([
        "行内 20+ 要点包清单（pack_id、名称、applies_to、样例文本）：到位后批量补 contract_types 条目并回归；未到位前只用现有 12 包。",
        "3–5 份借款 / 担保合同样例（公开模板可先顶，行内脱敏最佳）：用于覆盖 bank_loan / bank_guarantee 的名称模式与阈值——这是当前最大缺口。",
        "双域合同口径（银行代销保险、保单质押借款）：是归主合同一域，还是允许两域“通用包 + 业务包”并带？本方案暂按人工确认处理。",
        "低置信时是否允许自动调用行内模型做一次复核：本方案默认允许（一次、超时 8s、可关）；如需纯规则可配置关闭。",
    ], size=8.4, gap=2.0)
    d.callout([
        ("交付物与复现", True),
        ("本 PDF / 同名 Markdown 源文件 docs/合同类型识别与知识库自动选择方案_v1.0.md；预演脚本 tools/type_signal_probe.py；"
         "生成脚本 tools/make_classify_plan_pdf.py。预演数字来自 2026-12-16 仓库内 29 份公开素材，重跑命令：python tools/type_signal_probe.py。", False),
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
