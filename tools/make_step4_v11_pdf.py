#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《第四步工程 MVP 推进方案 v1.1》PDF。

与 docs/第四步工程MVP推进方案_v1.1.md 同源；复用 tools/make_intro_pdf.py 的排版引擎。

运行：python tools/make_step4_v11_pdf.py
输出：docs/第四步工程MVP推进方案_v1.1.pdf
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

DOC_TITLE = "第四步工程 MVP 推进方案"
VERSION = "v1.1"
DATE = "2026-12-18"
OUT_NAME = "第四步工程MVP推进方案_v1.1.pdf"

PW, PH = base.PW, base.PH
M_L, M_R, M_T, M_B = base.M_L, base.M_R, base.M_T, base.M_B
AVAIL = base.AVAIL
NAVY, NAVY_L, RED, INK, MUTED, LINE, BAND, WHITE = (
    base.NAVY, base.NAVY_L, base.RED, base.INK, base.MUTED, base.LINE, base.BAND, base.WHITE,
)


class Step4Doc(base.Doc):
    def new_page(self, header: bool = True):
        self.page = self.doc.new_page(width=PW, height=PH)
        self.page.insert_font(fontname="myr", fontfile=base.FONT_R)
        self.page.insert_font(fontname="myb", fontfile=base.FONT_B)
        self.page.draw_rect(fitz.Rect(0, 0, PW, 3.2), color=None, fill=NAVY)
        if self.no > 0:
            t = f"{DOC_TITLE} {VERSION} · 无真实合同 / OpenAI 格式 API"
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
        p.insert_text((M_L, 86), tag, fontsize=8.6, fontname="myb", color=NAVY_L)
        p.insert_text((M_L, 120), title, fontsize=20.5, fontname="myb", color=NAVY)
        p.insert_text((M_L, 144), subtitle, fontsize=8.2, fontname="myr", color=MUTED)
        p.draw_line(fitz.Point(M_L, 158), fitz.Point(PW - M_R, 158), color=NAVY, width=1.2)
        self.y = 176

    def h2(self, title: str, sub: str = ""):
        self._flush_h1(34)
        self.ensure(46)
        y0 = self.y + 5
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 3.0, y0 + 15.0), color=None, fill=NAVY)
        self.page.insert_text((M_L + 10, y0 + 11.6), title, fontsize=9.9, fontname="myb", color=NAVY)
        tw = self.w(title, 9.9, True)
        yy = y0 + 23
        if sub:
            sw = self.w(sub, 7.4)
            if M_L + 10 + tw + 10 + sw <= PW - M_R:
                self.page.insert_text((M_L + 10 + tw + 10, y0 + 11.6), sub, fontsize=7.4,
                                      fontname="myr", color=MUTED)
            else:
                for k, ln in enumerate(self.wrap(sub, 7.4, AVAIL - 10)):
                    self.page.insert_text((M_L + 10, yy + 7 + k * 11), ln, fontsize=7.4,
                                          fontname="myr", color=MUTED)
                yy += 7 + len(self.wrap(sub, 7.4, AVAIL - 10)) * 11
        self.y = yy

    def code(self, lines, size: float = 7.0):
        self._flush_h1(20)
        pad, lh = 6.5, size * 1.55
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
        self.y = y0 + h + 9

    def save(self, path: str):
        self.doc.set_metadata({
            "title": f"{DOC_TITLE} {VERSION}",
            "author": "Danteeeee1",
            "subject": "第四步工程 MVP 推进方案 v1.1（无真实合同 / OpenAI 格式 API）",
            "keywords": "第四步, MVP, DOCX 批注, OpenAI 兼容, 公开合同, 合成样例, 智能法审",
            "creator": "tools/make_step4_v11_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


def build(path: str):
    d = Step4Doc()
    d.new_page()
    d.banner(
        DOC_TITLE,
        f"约束变更：无行内真实合同 / 无脱敏包 · 模型统一 OpenAI 格式 API ｜ 编制 {DATE} ｜ 团队：刘宗佑 · 乔昱皓 · 曹敬雨",
        "方案修订 · 可执行版",
    )
    d.stats([
        ("7 份 / 89 页", "公开借款·担保合同（已落盘）"),
        ("6 份", "合成 DOCX 样例（带 manifest 真值）"),
        ("21:00", "今晚接口冻结 · 4 天冲刺"),
        ("12/22", "DOCX 端到端演示日"),
    ])
    d.callout([
        ("核心判断", True),
        ("判定内核一行不改，只换“样例来源”和“模型客户端”：用公开官方公示合同 + 脚本合成已知问题 DOCX 替代行内真实合同；"
         "模型统一走 OpenAI 格式 /chat/completions，差异收敛为配置与能力协商。", False),
        ("验收口径", True),
        ("主演示轨 = S4-02 已知问题合成 DOCX（可自动断言）；公开 7 份 = 无真值泛化观察轨（只看流程、锚点、误报，不报准确率）；"
         "预检已发现 5 处规则误报与 1 个选包串用问题，纳入今晚 T0' 校准。", False),
    ])

    # ---------------- 01 ----------------
    d.h1("01", "本版改了什么（v1.0 → v1.1）")
    rows = [
        ["样例来源", "行内真实合同 / 公开模板改写 1 份", "行内合同与脱敏包都拿不到 → 7 份官网公示借款/担保合同（89 页，已落盘）+ 脚本合成 6 份 DOCX（带 manifest 真值）"],
        ["模型接入", "多 provider 适配，等行内接口规范", "统一 OpenAI 格式 /chat/completions；差异收敛为配置与能力协商（json_mode 不支持自动降级），不写多协议 adapter"],
        ["验收口径", "真实借款合同端到端", "已知问题合成 DOCX（主演示轨）+ 无真值公开文本（泛化观察轨）；只证明链路与口径，不承诺行内分布准确率"],
        ["长文本分批", "15 页阈值；调用次数降 ≥40%", "阈值改 25,000 字（主样例 20 页约 1.8 万字仍走旧路径）；撤回“调用次数降 40%”，改为上下文有界 + 结果一致 + 锚点不截断"],
        ["规则基线", "未涉及", "7 份公开合同预检发现 5 处词表/口径误报 + 1 个选包串用 → T0' 校准（只调参数，不改 ID/条数，包版本 v1.0.1）"],
        ["排期", "12/17 起，12/18 09:00 冻结", "12/18 晚 21:00 接口冻结，压缩为 4 天；T3 降为轻量版，P2 有明确裁剪顺序"],
    ]
    d.table(["维度", "v1.0（12-16）", "v1.1（12-18，新约束）"], rows,
            widths=[0.62, 1.28, 3.05], size=7.2, first_bold=True)
    d.text("两条新约束：① 无法提供合同与脱敏包 → 没有行内分布样例、没有历史审查真值，不能做真实召回率/准确率评测；"
           "② 调用统一为 OpenAI 格式 API → 现有 core/llm.py 的 /chat/completions 方向正确，风险转移到 response_format、"
           "max_tokens 字段、推理模型输出分段、网关鉴权头与数据合规边界。机会：开发与演示全程只用公开/合成语料，"
           "不向模型发送任何客户数据；7 份公开合同还补上了类型识别方案一直缺的 bank_loan / bank_guarantee 真实样例。",
           size=7.7, color=INK)

    # ---------------- 02 ----------------
    d.ensure(230)
    d.h1("02", "样例替代方案（不依赖真实合同与脱敏包）")
    d.h2("2.1 四类语料")
    corpus = [
        ["A 公开官方文本", "《个人贷款管理办法》第 28 条要求公示的格式合同；信用卡合约公示。现有：中行 7 份借款/担保合同（89 页、7.4 万字、可切分 116 条，data/samples/public_contracts/）；4 份信用卡合约（41 页）+ 1 份费率公告；3 份被罚保险条款",
         "合成底本；泛化观察集（看流程、锚点、误报）", "否（不作准确率分母）"],
        ["B 合成 DOCX（新建）", "tools/make_docx_samples.py 由 A + C 确定性生成，manifest 驱动；6 份（见 2.2）",
         "主演示轨、可自动断言的功能/回归用例", "是（注入问题 → 期望命中 ID）"],
        ["C 案例对抗条款", "docs/银行合同经典问题案例_10例.md；contracts/00_案例10例涉案合同条款摘录.pdf；10 案例 → 原样版 + 修复版条款对",
         "合成注入素材；第 5 步评测种子", "是（expected_ids / expected_level）"],
        ["D 格式压力样例", "合成或已有 PDF：表格与编号、缺条款、超长条款、扫描件",
         "T1 / T2 / T3 边界", "按用例断言"],
    ]
    d.table(["语料", "来源与现有资产", "用途", "有真值？"], corpus,
            widths=[0.68, 2.55, 1.25, 0.78], size=6.9, first_bold=True)

    d.h2("2.2 合成样例清单（data/samples/step4/docx/）")
    samples = [
        ["S4-01", "一手住房贷款合同 2024 修订 · 公开底本忠实转制（保留表格/编号与出处说明，不改条款）", "20 页 / 1.8 万字 / 21 条", "长文档链路；与 PDF 同内容差分（用例 9）；无真值观察"],
        ["S4-02", "个人借款合同 · 已知问题版：中行个人贷款合同 2025 底本，改写为“示例银行 + 虚构当事人”，注入案例问题，附担保/还款计划表到 ≥20 页", "≥20 页 / 约 1.5–1.8 万字", "演示主样例；期望命中写入 manifest"],
        ["S4-03", "同底本修复版：利率调整加粗+折算年化+说明；共同借款人调额须书面同意；不捆绑；扣划限定账户并通知；催收不向第三方披露", "与 S4-02 同量级", "对照样例：期望高/红线命中为 0"],
        ["S4-04", "表格与自动编号变体：借款要素表、还款计划表、担保人表；numPr 自动编号 + 手动第X条混排", "6–10 页", "T1 表格/编号切分；T2 表内批注锚点"],
        ["S4-05", "缺条款变体：删去币种、期限、还款方式、年化利率等要素", "6–8 页", "缺失类规则命中（BLOAN-001、BGEN-014 等）"],
        ["S4-06", "超长条款变体：单条 8,000+ 字（定义 + 罚则 + 附件合并）", "10 页", "T3 上下文预算、锚点不截断、长条款节选"],
    ]
    d.table(["ID", "构造与底本", "规模", "用途 / 断言"], samples,
            widths=[0.4, 2.72, 0.78, 1.4], size=6.85, first_bold=True)

    d.h2("2.3 S4-02 注入设计（来自 10 案例，逐条登记 manifest）")
    inj = [
        ["逾期超 15 天利率跳升为 LPR 四倍、罚息再上浮 50%、追溯放款日；该段未加粗、全文不折算年化（案例 01、05）",
         "BLOAN-009 · BGEN-015/001/006；年化缺失另配 S4-05 走 BGEN-014 规则", "语义（开模型）"],
        ["默认勾选自动分期；贷款须捆绑购买保险或理财（案例 02、07）", "BGEN-016、BGEN-017", "语义"],
        ["共同借款人额度调升“仅通知借款人、无需另行同意、每笔支用视为共同合意”（案例 06）",
         "BGEN-006、BLOAN-002/007（近似）；BLOAN-022 为 v1.1 候选", "语义"],
        ["以存贷挂钩、预存“还款保证金”作为放款条件（案例 07）", "现有包无专项（BLOAN-021 候选）→ 记“不误报”观察项", "语义（观察）"],
        ["催收可联系亲友/家属/紧急联系人并告知欠款金额（案例 08）", "BGEN-023、BGEN-024", "语义 / 词表"],
        ["“贷款人有权从借款人在本行开立的任何账户直接扣划，无需通知”（案例 10）", "BGEN-025", "语义"],
        ["附担保章节：上市公司担保未声明已审查决议与公告（案例 09）", "BGUA-007、BGUA-008（仅勾选担保包时）", "语义"],
    ]
    d.table(["注入的问题条款", "期望命中（现有 90 条内）", "方式"], inj,
            widths=[2.55, 2.0, 0.72], size=6.9)
    d.bullets([
        "规则类期望不拍脑袋：T0' 生成 S4-02 / S4-05 后先跑无模型基线，把稳定命中的规则项写入 manifest.expected.rule，语义项写入 expected.llm；"
        "规则断言只看 expected.rule，expected.llm 只作开模型时的观察对照（不设硬门槛，避免模型波动阻塞演示）。",
        "样例工厂 tools/make_docx_samples.py：底本 → 渲染 DOCX（首页声明条 + 页眉“合成测试样例 · 非真实合同” + 样式/表格/编号）→ manifest.yaml（含 sha256）；重复运行产物一致。",
        "署名规则：公开文本原样转制（S4-01）保留标题与出处；凡改写注入的一律改“示例银行股份有限公司”与虚构当事人，不复制行徽/Logo，不以原行名义输出改写文本。",
        "真值边界（写进演示脚注）：S4-02/03/05 能证明“已知问题命中、修复后不报、批注锚点与四导出可用”；公开合同只证明真实长度/结构下链路与误报，"
        "不能支撑任何准确率数字。",
    ], size=7.7, gap=1.9)

    # ---------------- 03 ----------------
    d.h1("03", "基线预检：公开合同直接跑现有规则引擎（已执行）")
    d.text("条件：use_llm=False、无 OCR、勾选对应包；耗时含加载 + 切分 + 审查。", size=7.5, color=MUTED)
    base_rows = [
        ["个人一手住房贷款合同（20 页）", "通用 + 借款（50）", "18 / 2 / 27 / 3", "0.41s", "BGEN-002、BLOAN-001"],
        ["个人二手住房贷款合同（17 页）", "通用 + 借款（50）", "18 / 2 / 27 / 3", "0.46s", "BGEN-002、BLOAN-001"],
        ["个人贷款合同 2025（15 页）", "通用 + 借款（50）", "17 / 3 / 27 / 3", "0.36s", "BGEN-002、BLOAN-001、BLOAN-011"],
        ["个人经营贷线上随借随还（12 页）", "通用 + 借款（50）", "17 / 3 / 27 / 3", "0.30s", "BGEN-002、BLOAN-001、BLOAN-011"],
        ["个人贷款抵押合同（11 页）", "通用（30）", "12 / 2 / 16 / 0", "—", "BGEN-002、BGEN-014"],
        ["个人贷款保证合同（7 页）", "通用 + 担保（50）", "15 / 4 / 28 / 3", "—", "BGEN-002、BGEN-014、BGUA-003、BGUA-009"],
        ["个人循环贷款最高额保证合同（7 页）", "通用 + 担保（50）", "15 / 4 / 28 / 3", "—", "同上四项"],
    ]
    d.table(["合同（页）", "所选包（条数）", "通过/疑似缺失/人工/不适用", "耗时", "疑似缺失项（均为误报）"], base_rows,
            widths=[1.5, 0.95, 1.0, 0.42, 1.55], size=6.8, first_bold=True)
    d.text("读法：7 份公开官方文本共 20 条“疑似缺失”，全部可归到 5 类词表/口径问题（BGEN-002、BGEN-014、BLOAN-001、BLOAN-011、BGUA-003/009）；"
           "把 bank_loan 套到保证合同上会多出 6 条疑似缺失（BLOAN-001/002/011/012 + 两项通用），暴露“选包串用”。两件事都在 T0' 处理。", size=7.5, color=INK)

    d.h2("3.1 五处规则校准（T0'：只改参数/词表，不改 ID、条数与 schema，包版本记 v1.0.1）")
    cal = [
        ["1", "BGEN-002", "highlight：所有银行合同报“未找到责任免除章节” → 关键词与章节假设来自保险条款",
         "增 skip_if_absent（含“免除/减轻…责任”变体）；无此类章节时判不适用；断言 7 份公开合同不再因此报缺失"],
        ["2", "BLOAN-001", "keyword_present：一手住房报缺“借款种类/贷款种类/贷款品种” → 官方合同不写“种类”，以产品名/标题体现",
         "词表补“贷款类型/贷款产品/借款品种”，并以合同标题产品名（住房/消费/经营贷款）兜底"],
        ["3", "BLOAN-011", "keyword_present：原文有“提前收回”，但写“未按本合同约定用途”，词表只有“未按约定用途”",
         "词表补“未按本合同约定用途 / 未按合同约定用途 / 未按本合同约定使用”"],
        ["4", "BGUA-003 / 009", "两份保证合同报缺失 → 中行文本用“担保责任 / 被担保的主债权 / 保证担保的范围”，不出现“担保范围/保证范围”",
         "词表补“被担保的主债权 / 担保责任范围 / 被担保的范围 / 保证担保范围”"],
        ["5", "BGEN-014", "保证/抵押合同报“未明示年化利率” → skip_if_absent 含“贷款”，被“个人贷款保证合同”标题触发",
         "skip 规则排除“保证合同/担保合同/抵押合同/质押合同”（或按合同类型门控），判不适用"],
    ]
    d.table(["#", "要点", "根因（公开文本实测）", "T0' 处置与回归断言"], cal,
            widths=[0.22, 0.72, 1.95, 2.0], size=6.85, first_bold=True)
    d.bullets([
        "流程：T0' 改完立即跑断言 + validate_packs + selftest --no-ocr，changelog 记 v1.0.1；10 分钟团队评审通过即生效，不过则列为“已知误报”并在演示脚本说明（不阻塞）。",
        "选包串用：bank_loan 的 20 条只对借款合同成立；担保/抵押合同选 bank_general + bank_guarantee。本步界面手动选包 + 按合同类型提示可选包；"
        "自动选择接类型识别 P0（不阻塞）；引擎级跳过不适用包列为 P1。",
    ], size=7.7, gap=1.9)

    # ---------------- 04 ----------------
    d.h1("04", "OpenAI 格式 API 接入（T4'）")
    d.h2("4.1 统一协议与配置", "现有 core/llm.py 的 /chat/completions 方向保留并加固")
    d.bullets([
        "请求：POST {base_url}/chat/completions；Authorization: Bearer <key>；base_url 兼容 http://host/v1、…/v1/chat/completions、http://host 三种写法，统一补齐。",
        "载荷：model、messages（system+user）、temperature 0.1（compat.temperature=false 可关）、max_tokens（按任务，字段名可用 compat.max_tokens_field 切到 max_completion_tokens）、stream=false、"
        "可选 response_format={\"type\":\"json_object\"}。",
        "解析：choices[0].message.content 为字符串或 content-parts 时拼接 text 段；忽略 reasoning_content 等推理字段；finish_reason=length 视为失败（截断 JSON 不解析）；usage 只记 token 数不记正文。",
        "兼容：环境变量 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 优先，旧 DEEPSEEK_* 与旧 llm: 单段配置继续可用；allow_cloud_default=false 时不会私自回落任何云端地址。",
    ], size=7.7, gap=1.8)
    d.code([
        "llm:",
        "  enabled: true",
        "  active: \"bank_llm\"",
        "  allow_cloud_default: false",
        "  providers:",
        "    - name: \"bank_llm\"",
        "      base_url: \"http://<内网网关>/v1\"     # 任意 OpenAI 格式端点",
        "      model: \"<接口人给的模型名>\"",
        "      api_key_env: \"BANK_LLM_KEY\"          # key 不入库、不进日志",
        "      timeout: 60",
        "      max_ctx: 32768",
        "      concurrency: 4",
        "      tasks: [\"judge\", \"anchor\", \"recheck\"]",
        "      compat: { json_mode: \"auto\", temperature: true, max_tokens_field: \"max_tokens\" }",
        "      headers: {}                           # 可选网关头",
        "      verify: true                          # true 或内网 CA 路径",
        "  fallback: \"\"                             # 可选第二个 OpenAI 格式端点",
        "  retry: { max: 2, backoff: 1.5 }",
        "  cache: { enabled: true, dir: \"out/llm_cache\" }",
    ], size=7.0)
    d.text("单次调用链：构造载荷 → 取 provider 能力（json_mode 状态）→ POST（timeout）→ 错误分类 → 取 content → 去围栏取 JSON → "
           "任务 schema 校验 → 引文逐字回验 → 成功写缓存返回；失败按下表处理。", size=7.5, color=INK)

    d.h2("4.2 错误分类与动作")
    err = [
        ["鉴权失败 / 无权限", "401 / 403", "不重试；provider 标不可用 → fallback；无可用 provider → judge 返回 None，语义类转“需人工确认”"],
        ["地址或模型名错", "404", "不重试，记录 last_error（脱敏），转 fallback；仍失败同上，界面显示原因"],
        ["不支持 response_format", "400 且提到 json", "关闭该 provider 的 json_mode 并立即降级重发 1 次（prompt 内已含 JSON 约束）"],
        ["其它 400 / 上下文超限", "400", "不重试；超限则按 T3 预算截断重试 1 次；仍失败 → 需人工确认"],
        ["限流 / 5xx / 超时 / 断连", "429 / 5xx / 异常", "指数退避重试（1.5×，≤2 次，带抖动）→ fallback → 仍失败转人工"],
        ["输出被截断", "finish_reason=length", "不解析；提高该任务 max_tokens 重试 1 次；仍失败转人工"],
        ["非法 JSON / 字段缺失 / 枚举越界", "解析或 schema", "用“只输出 JSON”纠错提示重试 1 次；仍失败转人工"],
        ["引文回验失败", "归一化后不在上下文", "不重试、不采信：judge 转“需人工确认”；锚定退回关键词定位；未回验引文不进意见书/批注"],
    ]
    d.table(["情形", "识别", "动作 → 对审查结果的影响"], err,
            widths=[1.18, 0.85, 3.1], size=6.85, first_bold=True)
    d.text("引文回验：去空白与全半角差异后做子串匹配；列表逐条验证只保留通过项；“不合规/合规”却无一条通过 → 视为失败。",
           size=7.3, color=MUTED)

    d.h2("4.3 四个任务的契约（签名不变，prompt 按域参数化）")
    tasks = [
        ["judge", "{\"verdict\":\"不合规|需人工确认|合规\",\"reason\":\"≤120字\",\"evidence\":[\"逐字原文\"],\"suggestion\":\"≤80字\"}", "1000",
         "主判定；_domain=银行时 system 角色改为“银行合同审查专家”，保险保持原角色；保留六条硬约束"],
        ["find_anchor", "{\"quotes\":[\"逐字原文\"]}", "600", "规则类要点无锚点时定位；失败退回 related_anchor 关键词定位"],
        ["recheck", "{\"exists\":true|false|null,\"value\":null|数字,\"quote\":\"逐字原文\",\"reason\":\"≤80字\"}", "500", "数值型复核；value 仍由系统正则回验"],
        ["compare_claims", "{\"items\":[{claim,category,quote,page_hint,risk,advice}]}", "1500", "销售口径通道（保险），本步不动，仅复用同一客户端"],
    ]
    d.table(["任务", "输出 JSON", "max", "说明"], tasks, widths=[0.88, 2.2, 0.32, 1.73], size=6.85, first_bold=True)
    d.text("顺手修技术债：core/llm.py 的 system prompt 写死“人身险/财产险”，银行 50 条 llm 要点共用它会答非所问 → 按 checkpoint[\"_domain\"] 切换角色与术语。",
           size=7.4, color=RED)

    d.h2("4.4 路由 / 缓存 / 降级 / Mock / 数据边界")
    d.bullets([
        "路由与降级：judge→active；find_anchor/recheck→tasks 匹配的第一个可用 provider；失败依次 fallback；judge=None → 需人工确认，find_anchor=None → 关键词定位，recheck=None → 保留规则结论；任何模型失败不阻断规则结论与四导出。",
        "缓存：key = sha1(provider.name + base_url + model + system + user + json_mode)，只缓存通过 schema 与引文回验的成功结果（out/llm_cache/）；换模型、改要点自动失效；失败不缓存。",
        "并发与预算：客户端按 provider 信号量限流（concurrency）；单份开模型总预算 180s，到点未完成的要点以“需人工确认”收尾并照常导出，界面显示“模型未启用 / 模型降级（原因）”。",
        "Mock server（tools/mock_openai_server.py，仅监听 127.0.0.1，stdlib）：POST /v1/chat/completions 按任务 schema 返回确定性合法 JSON（evidence 从上下文逐字摘录）；"
        "GET /__stats 计数；POST /__config 注入故障（fail_next/status、reject_json_mode、invalid_json、delay_ms）；自测走真实 HTTP，不 mock 引擎内部函数。",
        "真实端点冒烟（tools/llm_smoke.py --provider bank_llm）：① 连通性；② json_object 能力协商；③ 一条要点 + 一段公开条款的任务样例（schema + 回验）；输出延迟与 usage，不打印 key 与全文；退出码 0/2。先过它再动界面。",
        "密钥与数据边界：key 只从环境变量或本机 config.yaml（已 gitignore）读；发送范围 = 单个要点标题/要求/问题 + Top-K 路由后的条款节选，不发整份合同与当事人；开发演示仅公开/合成语料，默认 enabled=false 也能全链路跑通；真实合同接入前须确认网关在内网/已审批。",
    ], size=7.6, gap=1.8)

    # ---------------- 05 ----------------
    d.h1("05", "验收（Definition of Done v1.1）")
    d.bullets([
        "上传 S4-02（≥20 页合成 DOCX 借款合同·已知问题版）→ 勾「银行合同通用 + 借款合同」（50 条）→ 出现分级风险清单与通过/不适用统计。",
        "manifest expected.rule 全部命中、must_not_hit 无误报；S4-03 修复版高/红线问题为 0。",
        "四导出可用：意见书 DOCX、意见书 Markdown、台账 CSV、批注版 DOCX；回读批注数 == 可锚定命中数；批注固定四行且锚到被命中句子（表格内段落同样可锚）。",
        "关模型离线出规则类结论；接 OpenAI 格式端点（mock 或真实）时 llm 要点给判定与逐字引文，失败按 4.2 降级“需人工确认”，不崩溃、不阻断四导出。",
        "公开 7 份 PDF 与 S4-01 走同一链路做泛化观察，记录误报/锚点问题，不报准确率数字；selftest --no-ocr 全绿（旧用例 + 7–12）、validate_packs 0 问题、保险 PDF 链路零回归；3 分钟录屏 + docs/第四步演示脚本.md。",
    ], size=7.8, gap=1.9)
    tests = [
        ["7", "DOCX 读取与切分：S4-02 / S4-04 / S4-05 条款数与锚点；表格内段落、自动编号可定位"],
        ["8", "批注回读：批注数 == 可锚定命中数；批注正文格式；抽 3 条区间文本 == 期望摘录"],
        ["9", "PDF/DOCX 差分：S4-01 与同内容 PDF 条款标题集合一致，同一要点命中集合一致"],
        ["10", "OpenAI 适配：mock 500 → 重试 → fallback；401 → 禁用转人工；非法 JSON 重试 1 次；json_object 400 → 降级成功；引文不在上下文 → 不采信"],
        ["11", "缓存：二次调用 /__stats 计数不增；改要点版本或模型名后命中新 key"],
        ["12", "长文档：S4-06 与 4 万字合成文本，开/关上下文预算规则结果一致、单次 prompt 估算 ≤ max_ctx×0.8、锚点不截断"],
    ]
    d.table(["用例", "断言（selftest 新增）"], tests, widths=[0.36, 4.75], size=7.0, first_bold=True)
    d.text("性能口径：20 页 DOCX 解析 + 规则审查 ≤5s（PDF 同规模实测 0.41s）；mock 全流程 ≤30s；真实端点目标 ≤120s（27 条 llm 要点、并发 4、单次均 ≤5s 估算约 60–80s，留尾延时）；超 180s 按 4.4 收尾。",
           size=7.4, color=MUTED)

    # ---------------- 06 ----------------
    d.h1("06", "WBS 与排期（12/18 晚 – 12/22）")
    d.text("接口冻结：12/18 21:00（Anchor/Finding 新字段、config provider 结构、manifest 结构、mock 协议）；之后只增不改，需求不再进。",
           size=7.7, bold=True, color=NAVY)
    wbs = [
        ["T0' 冻结 + 样例工厂 + 5 处校准", "刘宗佑", "core/anchor.py、loader.py（kind/char）、tools/make_docx_samples.py、data/samples/step4/、要点词表 v1.0.1",
         "冻结 12/18 21:00；样例 12/19 12:00", "6 份 DOCX + manifest 生成；主样例 ≥100 段；7 份公开合同 5 类误报清零；validate_packs 0 问题"],
        ["T1 DOCX 读取 + 切分", "曹敬雨", "core/loader_docx.py（新）、loader.py（分派）、clause.py（小改）",
         "12/19 18:00", "S4-02 条款 ≥10 且每条有 Anchor(para_idx)；S4-04 表格/自动编号可切；S4-01 与 PDF 标题集合一致"],
        ["T4' OpenAI 适配层 + mock + 冒烟", "刘宗佑", "core/llm.py、core/llm_router.py、tools/mock_openai_server.py、tools/llm_smoke.py、config.example.yaml",
         "单测 12/19 18:00；真实端点 12/20 12:00", "用例 10、11 全过；llm_smoke 对 mock 返回 0；拿到真实端点后 10 分钟内出探测报告"],
        ["T2 DOCX 批注输出", "曹敬雨", "core/annotate_docx.py（新）",
         "12/20 14:00", "回读批注数 == 可锚定数；含【高风险·BLOAN-001】样式；区间文本 == 摘录；WPS 打开可见"],
        ["T3 长文档上下文预算（轻量版）", "刘宗佑", "core/batch.py（索引+Top-K+预算裁剪）、engine.py 入口开关",
         "12/20 18:00", "用例 12；25,000 字以下走旧路径；S4-01（1.8 万字）不触发新路径"],
        ["T5 界面接入与导出", "曹敬雨", "app.py、core/report.py（to_docx）",
         "12/21 18:00", "S4-02 上传→选包提示→清单→四导出走通；文件名规范；批量单文件失败不中断"],
        ["T6 联调 + 回归 + 演示", "全员", "tools/selftest.py（7–12）、docs/第四步演示脚本.md",
         "12/22 18:00", "selftest --no-ocr 全绿；validate_packs 0；3 分钟录屏；真实端点结果有则记录、无则注明待验"],
    ]
    d.table(["任务", "负责", "新增 / 改动", "完成", "验收（可自动断言）"], wbs,
            widths=[1.05, 0.38, 1.5, 0.72, 1.55], size=6.8, first_bold=True)
    sched = [
        ["12/18 今天", "约束同步（10 分钟）；21:00 接口冻结；T0' 骨架（样例工厂；7 份公开合同已落盘）；T1 按冻结字段开工；mock server 起"],
        ["12/19", "12:00 6 份样例 + 校准断言过；18:00 T1 完成、T4' mock 单测过；晚 T2 开工、T3 索引"],
        ["12/20", "14:00 T2 完成（含 WPS 验证）；18:00 T3 完成；真实端点冒烟（key 到位时）并固化兼容开关"],
        ["12/21", "18:00 T5 完成；晚 S4-02 / S4-03 / S4-01 全链路（mock + 真实）联调；问题清零或降级"],
        ["12/22", "上午补漏 + 用例 7–12 + 全绿；下午 3 分钟录屏、演示脚本、README 与第 5 步评测计划"],
    ]
    d.table(["日期", "检查点（18:00–21:00）"], sched, widths=[0.62, 4.5], size=7.1, first_bold=True)
    d.text("裁剪顺序（时间不够时）：先砍 T3（只留长条款截断保护）→ 再砍 T2 的 WPS 手测、T4' 的 find_anchor 模型复核（用关键词定位）→ 不砍：T1、T2 回读断言、"
           "T4' 协议+降级+缓存、T5 四导出最小集、T6 用例与录屏。", size=7.4, color=MUTED)

    # ---------------- 07 ----------------
    d.h1("07", "风险与应对")
    risks = [
        ["无真实合同，泛化性无法验证", "被质疑“只在合成样例上好”", "对外只承诺链路 + 口径 + 可复核；公开 7 份做无真值观察轨；行内日后给合同即换 manifest 评测，不改代码"],
        ["合成样例只为已知注入优化", "过拟合", "注入者与执行/调参者分开（曹敬雨出对照检查）；保留 S4-03 修复版防“见问题就报”；公开文本误报必须清零"],
        ["公开文本 ≠ 行内模板（用词/体例）", "规则误报/漏报", "本次已发现 5 类并校准；词表统一补同义表述；类型识别 + 选包提示防串用"],
        ["OpenAI 兼容差异", "调用报错或解析失败", "能力协商自动降级 + compat 开关 + llm_smoke 先探；只用最小公共字段"],
        ["端点不稳 / 限流 / 超时", "演示卡住", "重试 + fallback + 180s 总预算 + 失败转人工确认；规则结果与四导出不受影响"],
        ["模型编造引文或依据", "合规风险", "依据由要点包注入；引文逐字回验；失败不采信；llm_assisted 标记进台账"],
        ["数据外发合规", "行内合同不敢用", "开发/演示仅公开与合成语料；默认不启用云端；真实合同启用前须网关在内网/已审批"],
        ["只剩 4 天、3 人还要写材料", "演示延期", "接口今晚冻结；T3 轻量；P2 可砍；每日检查点；冻结后不加需求"],
    ]
    d.table(["风险", "影响", "应对（默认动作）"], risks, widths=[1.2, 0.95, 2.95], size=6.9)

    # ---------------- 08 ----------------
    d.ensure(310)
    d.h1("08", "待确认 · 衔接 · 今晚三件事")
    d.h2("待确认（不阻塞，有答案更快）")
    d.bullets([
        "真实 OpenAI 格式端点的 base_url、model 与测试 key 今天能否给到；暂时没有就先用 mock 与任意公开 OpenAI 格式端点验证协议层，接口一到只改配置。",
        "端点是否支持 response_format={\"type\":\"json_object\"}、上下文窗口多大、并发上限多少（llm_smoke 可自动探测，有文档更好）。",
        "网关是否在内网、合同文本是否允许出网关（决定演示口径是“开模型”还是“默认关模型 + mock 展示”）；公开合同 + 合成 DOCX 的对外说明是否认可（按本方案口径无需行内审批）。",
    ], size=7.7, gap=1.8)
    d.h2("与类型识别 / 第 5 步的衔接")
    d.bullets([
        "类型识别：7 份公开合同补齐 bank_loan / bank_guarantee 真实样例（借款、保证、最高额保证、抵押 + 一手/二手住房、经营贷），可直接跑 type_signal_probe.py 校准阈值，不再等行内数据；本步 12/22 前手动选包 + 提示，不依赖它。",
        "第 5 步评测：S4-02 注入条款、S4-03 修复条款、10 案例原样/修复条款对 → 对抗评测种子；公开 7 份 → 观察集；锚定准确率仍用同一 Anchor（PDF 比页码/框，DOCX 比 para_idx + char 区间）。",
    ], size=7.7, gap=1.8)
    d.callout([
        ("今晚 12/18 立刻做", True),
        ("① 20:00 前把待确认 1–2 发给接口人；没有真实 key 先用 mock 推进，不等。", False),
        ("② 21:00 冻结四组接口：Anchor/Finding 字段、config provider 结构、manifest 结构、mock 协议（各贴一段示例，10 分钟过一遍）。", False),
        ("③ 刘宗佑起 make_docx_samples.py + mock_openai_server.py 骨架；曹敬雨按冻结字段开 loader_docx.py 段落/表格遍历。", False),
    ], size=7.8)

    d.save(path)


def main():
    out = os.path.join(ROOT, "docs", OUT_NAME)
    build(out)
    doc = fitz.open(out)
    print(f"[ok] {out}  pages={doc.page_count}")
    doc.close()


if __name__ == "__main__":
    main()
