#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成《合同条款智能预审助手 · 系统技术文档 v1.0》PDF。

与 docs/系统技术文档_v1.0.md 同源（文字在本文件内维护）。
复用 tools/make_intro_pdf.py 的排版引擎；数据口径来自 data/*.yaml（2026-12-17 复核）。

运行：python tools/make_tech_doc_pdf.py
输出：docs/系统技术文档_v1.0.pdf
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

DOC_TITLE = "合同条款智能预审助手 · 系统技术文档"
VERSION = "v1.0"
DATE = "2026-12-17"
OUT_NAME = "系统技术文档_v1.0.pdf"

PW, PH = base.PW, base.PH
M_L, M_R, M_T, M_B = base.M_L, base.M_R, base.M_T, base.M_B
AVAIL = base.AVAIL
NAVY, NAVY_L, RED, INK, MUTED, LINE, BAND, WHITE = (
    base.NAVY, base.NAVY_L, base.RED, base.INK, base.MUTED, base.LINE, base.BAND, base.WHITE,
)


class TechDoc(base.Doc):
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
        p.insert_text((M_L, 122), title, fontsize=20, fontname="myb", color=NAVY)
        p.insert_text((M_L, 146), subtitle, fontsize=8.6, fontname="myr", color=MUTED)
        p.draw_line(fitz.Point(M_L, 160), fitz.Point(PW - M_R, 160), color=NAVY, width=1.2)
        self.y = 180

    def h2(self, title: str, sub: str = ""):
        self._flush_h1(34)
        self.ensure(48)
        y0 = self.y + 6
        self.page.draw_rect(fitz.Rect(M_L, y0, M_L + 3.0, y0 + 15.5), color=None, fill=NAVY)
        self.page.insert_text((M_L + 10, y0 + 12), title, fontsize=10.0, fontname="myb", color=NAVY)
        tw = self.w(title, 10.0, True)
        yy = y0 + 23
        if sub:
            sw = self.w(sub, 7.4)
            if M_L + 10 + tw + 10 + sw <= PW - M_R:
                self.page.insert_text((M_L + 10 + tw + 10, y0 + 12), sub, fontsize=7.4,
                                      fontname="myr", color=MUTED)
            else:
                for k, ln in enumerate(self.wrap(sub, 7.4, AVAIL - 10)):
                    self.page.insert_text((M_L + 10, yy + 8 + k * 11.2), ln, fontsize=7.4,
                                          fontname="myr", color=MUTED)
                yy += 8 + len(self.wrap(sub, 7.4, AVAIL - 10)) * 11.2
        self.y = yy

    def code(self, lines, size: float = 7.2):
        """浅底结构/流程块（中文字体逐行排，超宽自动折行）。"""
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
            "subject": "合同条款智能预审助手 v0.3 系统技术文档（架构/数据/解析/引擎/模型/输出/部署）",
            "keywords": "技术文档, 合同审查, 规则引擎, 原文锚定, 批注PDF, OCR, 要点包, 法规依据库, 大模型, 保险, 银行",
            "creator": "tools/make_tech_doc_pdf.py",
            "producer": "PyMuPDF",
        })
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


# ------------------------------------------------------------------ 表格数据
STACK = [
    ["Streamlit", "1.67.0（要求 ≥1.40）", "界面单页 5 Tab，端口 9005，localhost，maxUploadSize 100MB"],
    ["PyMuPDF", "2.2（要求 ≥1.24）", "读字层 / 渲染 OCR / 批注写入 / 书签 / 字体子集化"],
    ["RapidOCR + onnxruntime", "≥1.3.24", "本地离线 OCR，模型随 pip 包安装，CPU 即可"],
    ["NumPy / Pandas", "≥1.26 / ≥2.0", "图像数组、界面表格"],
    ["PyYAML", "≥6.0", "法规库、要点包、本机配置"],
    ["requests", "≥2.31", "OpenAI 兼容 /chat/completions（DeepSeek）"],
    ["Python", "3.12 / 3.13（本机 3.13.12）", "系统 3.14 暂无部分依赖预编译包，start.bat 自动跳过"],
]

CHANNELS = [
    ["A 合规审查", "条款本身是否违反法律、规章、司法解释、行业规范", "不合规 / 疑似缺失 / 需人工确认 / 通过 / 不适用", "core/engine.py + checkpoints/*.yaml"],
    ["B 销售口径核查", "业务员话术、承诺在条款里有没有对应依据", "A 明确支持 / B 需附加条件未说明 / C 与条款矛盾 / D 未提及", "app.py 检索 + core/llm.py::compare_claims"],
]

MODULES = [
    ["app.py", "Streamlit 界面与编排", "侧栏选包/OCR/批注/模型；结果存 session_state；三导出"],
    ["core/loader.py", "PDF/图片 → 带页码、坐标、字体信息的文本行", "字层/扫描件判定、粗体/伪粗体/底纹、目录页识别"],
    ["core/ocr.py", "RapidOCR 单例封装", "线程安全惰性加载；缺失时降级为空结果"],
    ["core/clause.py", "章—条 / 编号体例切分", "保留行对象与 bbox；无结构按页切块兜底"],
    ["core/engine.py", "审查引擎", "6 种方法、否定感知、锚定、检索、LLM 后处理、并发"],
    ["core/llm.py", "DeepSeek 客户端", "judge / find_anchor / recheck / compare_claims"],
    ["core/registry.py", "法规库与要点包装载、依据解析、校验", "schema v1/v2 兼容、断链标记、validate_packs"],
    ["core/report.py", "意见书 MD 与台账 CSV", "CSV 带 UTF-8 BOM；13 列"],
    ["core/annotate.py", "批注版 PDF", "只描边、便签贴原文右侧、摘要置顶、书签换算"],
    ["tools/run_cli.py", "命令行入口", "红线不合规 > 0 时退出码 1（可作门禁）"],
    ["tools/validate_packs.py / selftest.py", "静态校验 / 回归自测", "校验失败退出码 1；自测 6 组用例"],
    ["tools/gen_docs.py / make_*.py", "文档同源与 PDF 生成", "YAML → 索引 MD；复用 make_intro_pdf.Doc 排版"],
]

PACKS = [
    ["common.yaml", "通用条款合规", "保险/通用", "0.2.0 正式", "22", "hl1 ka4 kp9 num2 llm6", "红线4 高12 中5 提示1"],
    ["critical_illness.yaml", "重大疾病保险", "保险/业务", "0.2.0 正式", "14", "num2 llm6 ka3 kp3", "红线3 高9 中2"],
    ["medical.yaml", "医疗保险", "保险/业务", "0.2.0 正式", "16", "num1 pc1 llm10 kp4", "红线3 高8 中5"],
    ["accident.yaml", "意外伤害保险", "保险/业务", "0.2.0 正式", "12", "kp6 llm6", "高6 中6"],
    ["life.yaml", "人寿保险", "保险/业务", "0.2.0 正式", "12", "kp4 num1 llm7", "红线2 高5 中5"],
    ["annuity.yaml", "年金/分红/万能/投连", "保险/业务", "0.2.0 正式", "12", "ka2 kp5 llm4 num1", "红线2 高7 中3"],
    ["auto.yaml", "机动车辆保险", "保险/业务", "0.2.0 正式", "10", "llm5 kp5", "红线1 高5 中4"],
    ["property_liability.yaml", "财产险/责任险", "保险/业务", "0.2.0 正式", "12", "llm6 kp5 hl1", "高6 中6"],
    ["bank_general.yaml", "银行合同通用条款", "银行/通用", "1.0.0 征询稿", "30", "llm16 hl1 ka10 kp3", "红线5 高15 中5 提示5"],
    ["bank_loan.yaml", "银行借款合同", "银行/业务", "1.0.0 征询稿", "20", "kp8 llm11 ka1", "红线1 高12 中7"],
    ["bank_guarantee.yaml", "银行担保合同", "银行/业务", "1.0.0 征询稿", "20", "kp5 llm12 ka3", "红线2 高11 中7"],
    ["bank_creditcard.yaml", "银行信用卡合同", "银行/业务", "1.0.0 征询稿", "20", "kp6 llm11 ka3", "红线1 高12 中7"],
]

METHODS = [
    ["numeric", "数值硬指标：等待期、犹豫期、宽限期天数", "pattern(s) / op(le/lt/ge/gt/eq) / limit / unit", "违反→不合规 1.0；满足→通过 1.0；无命中→疑似缺失 0.55"],
    ["keyword_absent", "违规表述：最终解释权、保证收益、单方变更", "phrases[]", "命中→不合规 0.95；未命中→通过 0.90"],
    ["keyword_present", "必备要素：免责章、现金价值、争议处理", "keywords[]（| 同义）/ mode(any|all)", "满足→通过 0.90；缺失→疑似缺失 0.70"],
    ["highlight", "免责条款是否显著标注（粗体/伪粗体/底纹）", "keywords[] / window 60 / min_bold_ratio 0.5 / strict", "显著→通过 0.85；不显著→不合规 0.88；无标题→疑似缺失 0.60；扫描件→需人工确认 0.0"],
    ["pair_conflict", "互斥组合：短期产品 + 保证续保", "a[] / b[] / conflict_message", "双侧→不合规 0.90；仅 a→需人工确认 0.50；无→通过 0.85"],
    ["llm", "语义判断：定义一致性、模糊表述、责任冲突", "ask / retrieve[] / max_clauses 25", "不合规 0.78 / 通过 0.72 / 需人工确认 0.45（未启用 0.0）"],
]

STATUSES = [
    ["不合规", "规则命中违规或模型给出带锚点的不合规结论", "是", "是（实线框）"],
    ["疑似缺失", "规则未检出必要要素，可能以其他表述约定", "是", "是（虚线框）"],
    ["需人工确认", "语义类未启用模型 / 扫描件无样式 / 模型低置信、失败或无锚点", "否（单列）", "是（点线框）"],
    ["通过", "规则判定符合要求", "否", "否（可选）"],
    ["不适用", "按 skip_if* 判定本产品形态不适用", "否", "否"],
]

ANCHOR_PATHS = [
    ["skip_if 命中", "不适用", "1.00"],
    ["skip_if_absent / skip_if_regex", "不适用", "0.90"],
    ["numeric 违反 / 满足", "不合规 / 通过", "1.00 / 1.00"],
    ["keyword_absent 命中 / 未命中", "不合规 / 通过", "0.95 / 0.90"],
    ["keyword_present 满足 / 缺失", "通过 / 疑似缺失", "0.90 / 0.70"],
    ["highlight 显著 / 不显著 / 无标题 / 扫描件", "通过 / 不合规 / 疑似缺失 / 需人工确认", "0.85 / 0.88 / 0.60 / 0.00"],
    ["pair_conflict 双侧 / 仅 a / 无", "不合规 / 需人工确认 / 通过", "0.90 / 0.50 / 0.85"],
    ["llm verdict 不合规 / 合规 / 其他", "不合规 / 通过 / 需人工确认", "0.78 / 0.72 / 0.45"],
    ["recheck 数值回验（符合 / 不符合）", "通过 / 不合规", "0.72"],
    ["recheck 有引文无数值 / kp exists=true", "需人工确认", "0.45 / 0.50"],
    ["recheck exists=false", "保持疑似缺失", "max(原值, 0.68)"],
    ["未启用模型 / 模型失败 / 执行异常", "需人工确认", "0.00"],
]

LLM_FAIL = [
    ["未配置 key / 关闭开关", "enabled=False 或 llm=None", "llm 要点直接需人工确认；不发起请求"],
    ["judge 超时 / HTTP≠200", "返回 None，last_error 记录", "需人工确认 0.0；关键词 related 锚点兜底"],
    ["返回非 JSON / 缺字段", "解析失败或 verdict 为空", "需人工确认（verdict 空 → 0.45）"],
    ["verdict=不合规 但无有效引文", "evidence 回填为空", "降级需人工确认，detail 追加说明"],
    ["recheck 数值无法回验", "引文/数值未通过原文回验", "有引文 → 需人工确认 0.45；否则保持原结论"],
    ["keyword_present exists=true", "有可定位引文", "升为需人工确认 0.50（不直接判通过）"],
]

DECISION = [
    ["gate 不通过", "不推荐任何包", "—", "提示疑似非合同/文本不足，需手动选包"],
    ["名称命中 ≥1 且内容一致", "名称命中集合（最右为主）", "高", "自动预选通用包 + 业务包，可增删"],
    ["名称命中但内容第一为他类且 ≥ max(20, 1.8×S主)", "名称类为主 + 备选", "低", "不预选，展示冲突证据，必须人工点选"],
    ["名称无命中，内容 top1 ≥15 且 ≥1.3×top2", "单一主类型", "中", "预选 + 建议确认角标"],
    ["名称无命中，top1/top2 均 ≥8 且比值 <1.3", "两个候选", "低", "不预选，给候选按钮"],
    ["域命中但无业务包", "仅通用包", "中", "提示未匹配业务包，请手动选择"],
]

SELFTEST = [
    ["1 重疾文本版", "sample_critical_illness_text.pdf + common + critical_illness", "文本 PDF；切分 17 条；8 条断言（7 项不合规 + GEN-005 通过）；红线不合规 6 项"],
    ["2 医疗合规版", "sample_medical_compliant.pdf + common + medical", "不合规 0、疑似缺失 0；MED-002「不保证续保」不误判；GEN-007 判不适用"],
    ["3 重疾扫描件", "sample_critical_illness_scan.pdf（OCR 220 DPI）", "识别 scanned；切出 ≥15 条；CI-001/002 仍不合规；GEN-001 转需人工确认"],
    ["4 批注版 PDF", "用例 1 结果", "原件 MD5 不变；框选≥6、便签≥6、失败 0；页数=摘要页+原件页；目录≥6；注释均在页内；摘要含标题/问题清单/需人工确认；需人工确认全部落框；摘要页无框；未定位便签挂摘要条目同行右侧；正文便签紧贴框右侧不压字"],
    ["5 真实条款目录与切分", "平安养老意外险 2020 / 华贵大麦 2026 定寿 / 平安盛世福 2025 重疾", "目录页 [1,2,3] / [1] / [1]；目录行不入正文；条款与批注锚定正文页；折行标题拼回 1.1 基本保险金额；同排多块切出 1.1 保险金额"],
    ["6 银行包与 schema v2", "4 个银行包 + 全部 12 包", "BGEN 30、BLOAN/BGUA/BCC 各 20，共 90；validate_packs 0 问题；银行法规全部已核验带 url；银行包 v2、保险包 v1 兼容"],
]

CONFIG = [
    ["config.yaml", "llm.api_key / base_url / model", "空 / api.deepseek.com / deepseek-chat", "Key 可被环境变量 DEEPSEEK_API_KEY 覆盖；config.yaml 不提交"],
    ["config.yaml", "llm.enabled", "界面默认 True", "语义审查开关；关闭后 llm 要点转人工"],
    ["config.yaml", "ocr.dpi / ocr.force", "220 / false", "界面可选 150/220/300/360；force 强制字层 PDF 走 OCR"],
    [".streamlit/config", "server.port / address / maxUploadSize", "9005 / localhost / 100", "仅本机监听；headless；light 主题（文件 config.toml）"],
]

TECH_DEBT = [
    ["1", "扫描件无字体/底纹信息", "免责条款是否显著提示只能转人工确认（有意设计，不猜）", "保持；如需自动判断需版式/视觉模型"],
    ["2", "OCR 可能误识别天数、比例、金额", "重要结论须对照原件", "界面逐页文本核对；高 DPI 重跑"],
    ["3", "语义判定概率性", "llm 要点结论受模型能力影响", "置信度固定映射 + 无锚点降级；评测集度量采纳率"],
    ["4", "llm.py 提示词写死保险措辞", "银行 50 条 llm 要点沿用保险语境", "P1：按 _domain 参数化 system prompt 并 A/B 回归"],
    ["5", "银行 90 条要点为征询稿", "未经行内法务评审、无真实合同回测", "拿行业务包与历史合同后校准口径"],
    ["6", "缺银行借款/担保真实样例", "skip_if_absent 口径与类型识别阈值无法校准", "补 3–5 份合同模板；建 golden set"],
    ["7", "无模型时 100 条 llm 要点全转人工", "人工确认量偏大", "启用模型；高频要点补规则化；批处理复核"],
    ["8", "LLM 无跨请求缓存", "同一合同重复审查重复计费/耗时", "第四步 llm_router 预留缓存与多 provider"],
    ["9", "Word 批注回写未实现", "仅 PDF 可输出批注版", "第四步 T1–T2：loader_docx / annotate_docx"],
    ["10", "销售材料仅支持粘贴文本", "录音、宣传页、双录视频未接入", "路线图：ASR + 宣传页 OCR"],
    ["11", "意见书章节编号瑕疵", "通过项与不适用项同时存在时两节都编「四」", "改为动态编号或固定四/五/六"],
    ["12", "CLI 只读 config.yaml 的 api_key", "无法从命令行指定 base_url/model", "读取完整 llm 配置段或加参数"],
    ["13", "类型自动识别未落地", "选包仍需人工多选", "按第 08 章 P0–P4 实施"],
    ["14", "目录识别与版式假设", "无点线目录、双栏/表格/竖排可能漏检或行序错乱", "双栏重建/版面模型留二期"],
    ["15", "to_dict 与台账列口径不同", "消费方需注意字段差异", "统一 schema 或版本化导出"],
]

GLOSSARY = [
    ["要点包 pack", "一组审查要点的 YAML 文件：包级元数据 + checkpoints 列表"],
    ["要点 checkpoint", "一条可判定规则：标题、等级、方法、参数、要求、建议、依据"],
    ["依据 basis", "法规条文条目，唯一 id，由要点包引用，意见只能引用库内条目"],
    ["锚点 anchor", "结论对应的原文位置（页码、条款号、原文、bbox）；direct=直接命中，related=最相关条款供核对"],
    ["否定感知", "命中短语前紧邻 不/无/非/未/免 时不视为出现（「不保证续保」不误判）"],
    ["门控 gate / 名称区 zone", "判断是否为合同正文的过滤器 / 用于类型识别的首页标题文本区（设计中）"],
    ["批注版 PDF", "原件副本上的框选 + 页边便签 + 置顶摘要页 + 书签，原件零改动"],
]


# ------------------------------------------------------------------ 构建
def build(path: str):
    d = TechDoc()

    # ---------------- 封面 ----------------
    d.new_page()
    d.banner(
        DOC_TITLE,
        f"适用代码版本 v0.3（保险 + 银行）｜ 编制 {DATE} ｜ 团队：刘宗佑 · 乔昱皓 · 曹敬雨",
        "系统技术文档 · v1.0",
    )
    d.stats([
        ("200 条", "审查要点 / 12 个包"),
        ("131 条", "法规依据 / 114 已核验"),
        ("6 种", "判定方法"),
        ("5 种", "结论状态"),
    ])
    d.callout([
        ("文档定位", True),
        ("面向接手开发、部署与维护的工程师、测试与法务协作方，描述 v0.3 已实现的架构、数据模型、解析管线、审查引擎、"
         "大模型集成、输出形态、质量保障与部署方式；尚未落地的能力（合同类型自动识别、第四步 DOCX 能力）单独成章并标注「设计中」。", False),
        ("三条硬约束", True),
        ("只引用库里的法条（依据由要点包固定注入，模型不写法条）· 无锚点不出结论（引文回填坐标框，失败即降级人工）· "
         "数值不让模型算（正则 + 规则引擎，模型给出的数值须原文回验）。", False),
    ])

    # ---------------- 01 ----------------
    d.h1("01", "系统概述")
    d.h2("1.1 业务目标与两条审查通道")
    d.text("把「合同条款是否符合法律规范」与「业务员说的在条款里有没有依据」变成结论锚定原文（页码 + 条款号 + 坐标框）、"
           "依据可回溯（法规 + 条号）、风险分级、可人工复核的机器预审。上传 PDF / 扫描件 / 图片 → 选择要点包 → "
           "输出预审意见、意见书（Markdown）、台账（CSV）、批注版 PDF。", size=8.3)
    d.table(["通道", "判断对象", "输出", "实现位置"], CHANNELS, widths=[0.62, 1.45, 1.75, 1.45], size=6.9, first_bold=True)
    d.h2("1.2 设计原则")
    d.bullets([
        "离线优先：解析、扫描件 OCR、条款切分、规则判定、报告与批注生成全部本机完成，断网可用；大模型是可开关的增强项。",
        "规则优先：数值型、关键词型要点不经过模型，结果确定可复现；模型只做语义判断与措辞补充。",
        "只引用库里的法条：依据由要点包 basis 固定注入，模型不许凭记忆写法条，避免条号编造。",
        "无锚点不出结论：每条意见必须能指回原文行与坐标框；模型给不出可定位引文时降级为需人工确认。",
        "数值不让模型算：天数、比例等硬指标交给正则 + 规则引擎；复核阶段模型给出的数值必须原文回验。",
        "原件零改动：批注只写副本；输出路径与原件相同直接抛错，自测含原件 MD5 比对。",
    ], size=8.1, gap=1.6)
    d.h2("1.3 技术栈与离线/联网边界")
    d.table(["组件", "版本（实测 / 要求）", "用途与说明"], STACK, widths=[0.95, 1.22, 3.1], size=6.9, first_bold=True)
    d.text("只有 method=llm 要点、规则漏检复核（recheck）、相关条款定位（anchor）与销售口径核查需要联网；关闭后这些要点自动转"
           "「需人工确认」，并由关键词检索给出相关条款锚点，其余结论不受影响。", size=7.8, color=MUTED)

    # ---------------- 02 ----------------
    d.h1("02", "总体架构")
    d.h2("2.1 分层视图")
    d.code([
        "【接入层】",
        "  app.py — Streamlit 单页 5 Tab（审查结果 / 法规依据索引 / 要点包 / 销售口径核查 / 使用说明），:9005",
        "  tools/run_cli.py — 命令行批处理与集成入口（红线不合规 > 0 退出码 1，可作门禁）",
        "        │",
        "【编排管线】单文件内依次执行；多文件逐文件串行循环",
        "  load_document → parse_clauses → run_audit → summarize",
        "  loader.py / ocr.py     clause.py      engine.py / llm.py",
        "        │",
        "【数据与知识】                                 【输出】",
        "  data/regulations.yaml    131 条法规依据        report.py   意见书 MD / 台账 CSV",
        "  data/checkpoints/*.yaml  12 包 200 条要点       annotate.py 批注版 PDF（副本）",
        "  core/registry.py  装载 / 依据注入 / 校验",
    ], size=6.9)
    d.h2("2.2 模块职责")
    d.table(["文件", "职责", "关键点"], MODULES, widths=[1.35, 1.75, 2.2], size=6.9, first_bold=True)
    d.h2("2.3 一次审查的端到端流程（已实现）")
    d.bullets([
        "接收上传文件（落临时文件 ia_<毫秒>_<文件名>）或内置样例；load_checkpoints 按所选包装载要点并解析依据（断链记入 _basis_broken）。",
        "load_document(path, dpi, force_ocr)：判定字层/扫描件；逐页取行；_mark_toc 标记目录页与目录条目；notes 记录提示。",
        "parse_clauses(doc)：只吃 body_lines，按「第X条」或「1.1」体例切分，退化时按页切块。",
        "run_audit：规则要点串行 → 语义要点并发（≤6 路）→ 疑似缺失/需人工确认且无直接锚点者做 LLM 后处理（recheck / anchor，并发 ≤6）→ 排序。",
        "summarize；report.to_markdown / to_csv_bytes；annotate_bytes 生成批注版 PDF（失败不阻断结论，界面警告）。",
        "结果存 st.session_state[\"results\"]；展示指标卡、下载按钮、显示范围筛选、逐条展开、条款结构与识别文本核对面板。",
    ], size=8.1, gap=1.6)
    d.text("并发说明：多文件为逐文件串行循环（独立 Context，互不共享）；并发只发生在单文件内的 LLM 调用层。"
           "OCR 引擎为模块级单例（Lock 惰性初始化）；法规/要点包元数据用 @st.cache_resource 缓存，_load_cps 每次调用重新装载。",
           size=7.8, color=MUTED)

    # ---------------- 03 ----------------
    d.h1("03", "数据层与知识库")
    d.h2("3.1 法规依据库", "data/regulations.yaml · meta.version 0.3.0")
    d.bullets([
        "规模：131 条（保险 65 + 银行 66）；verified=true 114 条（保险 48 + 银行 66），待复核 17 条（全部在保险侧）；"
        "带官网链接 url 69 条（银行侧 66 条全部带链接）。",
        "字段：id / name / article / issuer / doc_no / level / effective / verified / verify_note / url / text / applies_to / key_points；"
        "citation 属性拼为《法规名》第X条（名称自带书名号的司法解释不重复套）。",
        "治理：只增不改，法规修订新增 id（后缀 -2026）、旧 id 冻结，保证历史意见可回溯；verified=false 在界面、意见书、批注便签中"
        "显式标注「条号待法务复核」，不掩盖。",
    ], size=8.1, gap=1.6)
    d.h2("3.2 要点包与要点字段", "data/checkpoints/*.yaml · 12 包 200 条")
    d.bullets([
        "包级（schema v2 必填）：pack_id / pack_name / pack_type(通用|业务) / version / status / effective / owner / changelog；"
        "domain(保险|银行) / applies_to 用于展示。",
        "要点：id（全局唯一）/ title / category / level(红线|高|中|提示) / method / params / requirement / suggestion / basis[]；"
        "v2 增 scope / source(人工|提炼) / reviewed_by；skip_if / skip_if_absent / skip_if_regex / skip_if_regex_unless 判不适用。",
        "装载注入：load_checkpoints 为每条追加 _pack / _pack_id / _pack_type / _pack_status / _domain / _file / _basis（解析后依据）/ _basis_broken。",
        "v1/v2 兼容：保险 8 包保持 v1，装载时补默认值（domain=保险、pack_type：common/bank_general=通用 其余=业务、status=正式）；"
        "v2 由是否存在 pack_id 判定；引擎与界面无需区分版本。",
    ], size=8.1, gap=1.6)
    d.h2("3.3 12 个要点包全景", "方法缩写：hl=highlight ka=keyword_absent kp=keyword_present num=numeric pc=pair_conflict")
    d.table(["包文件", "名称", "域/性质", "版本/状态", "条数", "方法分布", "等级分布"],
            PACKS, widths=[1.28, 1.16, 0.7, 0.86, 0.42, 1.33, 1.15], size=6.6, first_bold=True)
    d.callout([
        ("合计 200 条", True),
        ("方法：llm 100（保险 50 + 银行 50）· keyword_present 63 · keyword_absent 26 · numeric 7 · highlight 3 · pair_conflict 1。"
         "等级：高 108 · 中 62 · 红线 24 · 提示 6。关闭大模型时，被选中的 llm 要点全部转「需人工确认」。", False),
    ], size=7.8)
    d.h2("3.4 校验与适用性")
    d.bullets([
        "validate_packs（tools/validate_packs.py 调用，问题即退出码 1）：v2 包级字段齐备且 pack_type 合法；要点 id 非空且全局唯一；"
        "method、level 合法；basis 非空且全部可解析；title/category/requirement/suggestion 非空（v2 另需 scope/source/reviewed_by）；"
        "keyword_absent 须有 phrases、keyword_present 须有 keywords。当前 12 包 200 条校验 0 问题。",
        "不适用判定：skip_if 出现任一词 → 不适用 1.0；skip_if_absent 所有词均未以肯定形式出现 → 不适用 0.9；"
        "skip_if_regex 命中且未命中 unless → 不适用 0.9。例：短期医疗险不适用长期险 15 天犹豫期规则。",
    ], size=8.1, gap=1.6)

    # ---------------- 04 ----------------
    d.h1("04", "文档解析管线")
    d.h2("4.1 输入与形态判定（core/loader.py）")
    d.bullets([
        "支持 .pdf 与图片 .png/.jpg/.jpeg/.bmp/.tif/.tiff/.webp；图片先封装为单页 PDF 再按 DPI 渲染灰度走 OCR（kind=image）。",
        "PDF：统计平均每页非空白字符数 chars_per_page；force_ocr=True 或 <80 → 判为扫描件整份 OCR（kind=scanned）；否则读字层（kind=text）。"
        "某页 OCR 无结果时回退读该页字层；notes 记录判定依据、DPI、OCR 页数与字体信息不可得说明。",
    ], size=8.1, gap=1.6)
    d.h2("4.2 文本层解析（_text_layer_lines）")
    d.bullets([
        "行：page.get_text(\"dict\") 逐块逐行合并非空 span；记录行 bbox、最大字号。",
        "加粗：字体名含 bold/black/heavy 或 flags & 16；行内加粗字符占比 >0.6 判粗体。",
        "伪粗体：get_texttrace() 中 type∈{1,2} 的描边字符矩形，行框被覆盖的水平宽度比例 ≥0.45 判粗体"
        "（很多保险条款 PDF 用「填充 + 描边」模拟加粗，字体名仍是常规体）。",
        "底纹：get_drawings() 中非近白填充（亮度均值 <0.985）、宽≥4、高≥3、面积≤页面积 75% 的矩形；"
        "行框与其交集面积 ≥ 行面积 50% → shaded=True（浅灰底纹是免责条款「背景突出」的常见写法）。",
    ], size=8.1, gap=1.6)
    d.h2("4.3 扫描件 OCR（core/ocr.py）")
    d.bullets([
        "page.get_pixmap(dpi=dpi, colorspace=csGRAY) → RapidOCR 推理；丢弃空文本与置信度 <0.5 的结果；scale=72/dpi 把像素坐标换算回 PDF 点。",
        "行聚类：按 (y, x) 排序，相邻框中心 y 差 ≤ 60% 较大行高视为同一行，合并文本（按 x 排序）与包围盒。",
        "扫描件行 bold=None、size=None、shaded=None → highlight 方法据此转「需人工确认」而不猜测；"
        "引擎缺失时返回空列表，降级为仅处理文本型 PDF，侧栏提示依赖未就绪。",
        "DPI 可选 150/220/300/360（默认 220，config.yaml 可改），耗时随 DPI 近似线性增长。",
    ], size=8.1, gap=1.6)
    d.h2("4.4 行模型与目录页识别（detect_toc_pages）")
    d.bullets([
        "Line：page / text / bbox / bold / size / shaded / is_toc；Document：lines、body_lines（排除 is_toc）、text、page_text(p)、toc_pages、notes。",
        "判据（宁缺毋滥）：① 一页 ≥3 条带点线目录条目；② 「目录/Contents」标题行 + ≥1 条点线条目或 ≥3 行页码结尾条目；"
        "③ 紧接目录页的续页仍有 ≥2 条点线条目；④ 首个正文页之前，一页 ≥6 行编号条目标题且其余文本带句读比例 ≤0.45（首页索引）。",
        "目录页与点线条目行置 is_toc=True，不进入切分、匹配与锚定（否则「第X条 标题 …… 页码」会被当正文命中）。"
        "实测：平安养老意外险 2020 条款 toc=[1,2,3]；华贵大麦 2026 定寿、平安盛世福 2025 重疾首页识别为目录页，首条均从第 2 页开始。",
    ], size=8.1, gap=1.6)
    d.h2("4.5 条款切分（core/clause.py）")
    d.table(["优先级", "体例", "规则要点"], [
        ["1", "第X条体例（≥1 个条标题行）", "RE_ARTICLE 匹配行首「第…条」；剩余若为「2–20 字短标题 + 空格 + 正文」拆标题/正文；短文本可作标题（2–24 字、无句读、非「包括/如下/下列/以下/约定如下」结尾）；条号单独成行时下一行同页短文本可作标题；章/节行只更新 chapter"],
        ["2", "1.1 编号体例（≥2 个编号标题行）", "RE_NUM_HEAD（1.1 标题 同行）或 RE_NUM_BARE（编号单独成块，取同行右侧文本块排序后的首块作标题）；「标题 + 双空格 + 正文」同块可拆；_is_title_cont 把折行标题拼回（同列 ±6pt、同字号 ±0.8pt、无句读、无同行左侧子编号、进入子编号后不再拼）"],
        ["3", "兜底", "无「第X条」也无编号结构：按页切块（第N页），不含目录页，保证仍可审查"],
    ], widths=[0.42, 1.1, 3.8], size=7.0, first_bold=True)
    d.text("切分后 Clause.text 为正文（行间 \\n），Clause.lines 保留行对象（锚定坐标来源），bold_ratio 为有字体信息行中粗体占比，"
           "label = 章 + 条号 + 标题。", size=7.6, color=MUTED)
    d.text("解析限制：扫描件无字体/底纹信息；OCR 数字可能误识；双栏、表格、竖排未做分栏重建；无点线目录可能漏检；"
           "单层「1.」编号不会被当作条款标题，会走按页切块兜底；扫描件不拼接折行标题。", size=7.8, color=MUTED)

    # ---------------- 05 ----------------
    d.h1("05", "审查引擎（core/engine.py）")
    d.h2("5.1 数据结构与上下文")
    d.bullets([
        "Finding：cid / title / level / category / method / pack / status(不合规|疑似缺失|需人工确认|通过|不适用) / requirement / suggestion / detail / "
        "confidence / evidence[]（page, clause, text, bbox, related, approx?, quote?）/ basis[] / anchor_kind(direct|related) / llm_assisted。"
        "is_problem = 不合规或疑似缺失；排序键 (等级序, 状态序, cid)。",
        "Context：doc / clauses / llm / use_llm；lines=doc.body_lines；full = 正文各行规范化后无换行首尾相接（PDF 常在词中折行，留换行会漏检）；"
        "预建 _loose_lines 与 _loose_clauses（条款逐行宽松文本拼接 + 行偏移表）供多线程只读访问。",
        "规范化：norm = 去空格/全角空格 + 全角转半角；norm_loose = norm + 去中英文标点 + 小写；_to_number 支持阿拉伯/中文数字；"
        "_cn_numeral 把 0–999 转中文数字用于回验。",
        "否定感知：NEG_PREFIX = 不/无/非/未/免；positive(phrase) 命中时若紧邻前一字是否定前缀则跳过——「不保证续保」不算出现「保证续保」；"
        "find_positive_lines 同口径并在条款行拼接文本中跨行查找、回填覆盖行合并 bbox。",
    ], size=8.0, gap=1.5)
    d.h2("5.2 单条要点判定主流程（evaluate）")
    d.code([
        "1. 初始化 Finding（默认 需人工确认，注入 _basis）",
        "2. 适用性：skip_if → skip_if_absent → skip_if_regex(/unless)，命中即返回「不适用」",
        "3. 按 method 分发到 6 个 _eval_* 之一；未实现方法或抛异常 → 需人工确认、置信度 0、detail 记录异常",
        "4. 若结论为 不合规 / 疑似缺失 / 需人工确认 且无任何 bbox 证据 → related_anchor(关键词) 找最相关条款占位",
    ], size=7.2)
    d.h2("5.3 六种判定方法")
    d.table(["方法", "用途", "关键参数", "结论与置信度"], METHODS,
            widths=[0.82, 1.28, 1.22, 1.95], size=6.7, first_bold=True)
    d.bullets([
        "numeric：匹配单元 = 每条款行拼接规范化文本 + 条款外剩余行；正则捕获组首个可转数值组取值；无命中→疑似缺失 0.55；"
        "违反项（否则命中项）前 3 行为 evidence，anchor_kind=direct。",
        "highlight：head_score 定位标题（去条号/编号后以强词开头记 3，关键词开头记 2，短行含词且不以句号结尾记 1）；"
        "区域扫描到第X条/章、编号深度不高于标题的子编号行为止；无样式信息→需人工确认；正文排除标题、≤8 字行、条目行、字号差 >1.2pt 的脚注；"
        "ratio=显著行/正文行；strict 时要求标题显著且比例达标，否则满足其一。",
        "llm：未启用→需人工确认 0.0；检索无上下文→需人工确认；judge 返回非 dict→需人工确认 0.0 且清空 evidence 让关键词锚点兜底；"
        "引文回填前 4 条（需人工确认项标 related）；模型补充建议追加到 suggestion；不合规但无有效锚点→降级需人工确认并追加说明。",
    ], size=7.9, gap=1.5)
    d.h2("5.4 原文锚定、上下文检索与编排")
    d.bullets([
        "anchor_quote：引文 norm_loose 后在条款逐行拼接宽松文本中做子串定位并合并覆盖行 bbox；找不到时与正文行做字符二元组重合度"
        "（|q∩l| / |q|），最高 ≥0.55 返回该行锚点并标 approx=True、related=True，容忍模型轻微改写。",
        "related_anchor：关键词按 | 拆开、norm_loose、去重；条款总分 = 各行命中（每词 +2）+ 标题命中（每词 +2）；按 (total, -page) 取最优条款与最高分行，related=True。",
        "上下文检索：_retrieve_clauses(ctx, kws, max_clauses=25, max_chars=12000)：标题命中 2 分、正文 1 分，同分靠前；"
        "n_budget=clamp(入选数, 4, 14)，per=clamp(max_chars//n_budget, 520, 1800)；_clause_excerpt 对每个检索词取首/中/末出现位置开"
        " clamp(budget//3,180,360) 宽窗口并合并邻近窗口；块格式〔label｜第X页〕。",
        "run_audit：规则要点串行；语义要点线程池 min(6, n)；启用模型时对 疑似缺失/需人工确认 项生成 job：llm 无 bbox→anchor；"
        "numeric/keyword_present 无 direct 证据→recheck；其他→anchor；线程池 min(6, len(jobs)) 并发执行 _llm_post（16 条 / 9000 字预算）。",
        "recheck：numeric 要求 quote 长度 ≥4 且可定位，数值阿拉伯或中文写法必须出现在 norm(quote)+norm(锚点 text) 中；回验通过→通过/不合规 0.72"
        "（evidence related=False、anchor_kind=direct、llm_assisted=True）；无数值→需人工确认 0.45；keyword_present exists=true→需人工确认 0.50；"
        "exists=false→保留疑似缺失、detail 追加复核说明、置信度 max(原值, 0.68)。",
        "anchor：find_anchor 取 1–3 句引文→related 锚点，与旧 bbox 证据合并去重（新前 3 + 旧前 2），anchor_kind=related、llm_assisted=True。",
    ], size=7.9, gap=1.5)
    d.h2("5.5 状态语义")
    d.table(["状态", "含义", "计入问题项", "默认批注"], STATUSES, widths=[0.62, 2.6, 0.72, 0.95], size=7.1, first_bold=True)
    d.text("风险等级由要点包定义：红线=可能致条款无效或监管处罚必须整改；高=大概率不利于消费者建议整改；中=争议风险；提示=完善性建议。"
           "「红线不合规」= 状态不合规且等级红线。置信度为路径可靠度的固定映射而非统计概率（见附录 B）。", size=7.6, color=MUTED)

    # ---------------- 06 ----------------
    d.h1("06", "大模型集成（core/llm.py）")
    d.h2("6.1 客户端与调用协议")
    d.bullets([
        "LLMClient(api_key, base_url=https://api.deepseek.com, model=deepseek-chat, timeout=90)；enabled = bool(api_key)；last_error 记录最近失败。",
        "POST {base_url}/chat/completions，Authorization: Bearer <key>；temperature 0.1、max_tokens 2000、stream=False、"
        "response_format={\"type\":\"json_object\"}。",
        "_parse_json 容错：剥 ``` 围栏 → 直接 json.loads → 失败则正则截取首个 {...} 或 [...] → 仍失败返回 None。",
        "Key 来源：config.yaml → llm.api_key（侧栏可填写并保存到本机配置）；环境变量 DEEPSEEK_API_KEY 覆盖；config.yaml 不提交。",
    ], size=8.1, gap=1.6)
    d.h2("6.2 四类能力与输出契约")
    d.table(["方法", "用途", "要求输出 JSON", "引擎侧校验"], [
        ["judge", "语义要点判定（合同名/要点/标准要求/ask/依据前 300 字/条款上下文）", "verdict(不合规|需人工确认|合规) / reason≤120字 / evidence[] 逐字引文 / suggestion≤80字", "verdict 前缀映射；evidence 逐条 anchor_quote；不合规无锚点→降级人工"],
        ["find_anchor", "为无锚点项找最相关原文", "quotes[] 逐字引文", "回填 related 锚点；合并去重"],
        ["recheck", "复核规则漏检是否以其他表述约定", "exists(true|false|null) / value(数字|null) / quote / reason≤80字", "numeric 数值+引文双重回验；仅升到 0.72 或保持人工"],
        ["compare_claims", "销售口径核查", "items[{claim, category, quote, page_hint, risk, advice}]", "界面按 category 首字母着色展示"],
    ], widths=[0.82, 1.45, 1.62, 1.6], size=6.8, first_bold=True)
    d.h2("6.3 约束与反幻觉机制")
    d.bullets([
        "法条不出自模型：提示词明确不得引用记忆中的法条或案例，依据由系统提供；引用展示始终取 Finding.basis（来自 regulations.yaml）。",
        "逐字引文：evidence / quotes / quote 必须逐字摘自条款原文，不得改写或拼接；无原文时返回空数组；需人工确认时也要求摘录最相关 1–2 句供框选。",
        "引文回验：全部经 anchor_quote 映射坐标；子串失败才退回二元组近似（≥0.55，标 approx）；无法定位视为无锚点。",
        "数值回验：recheck 的 value 只接受纯数字或可解析字符串，且必须出现在模型自己摘录的原文中（阿拉伯/中文数字均可）。",
        "失败即降级：关闭/超时/非法 JSON/无锚点 → 保持或转需人工确认，不阻塞离线流程、不编造结论。",
        "可追溯：llm_assisted 与 anchor_kind 写入台账与批注；便签标注「大模型参与」。",
    ], size=8.0, gap=1.5)
    d.h2("6.4 销售口径核查（B 通道）与失败降级")
    d.text("仅支持粘贴文本（按换行/句号/分号切分，长度 >3）：2-gram 重叠度对条款打分取前 14 条拼上下文，一次调用 compare_claims 返回四分类："
           "A 明确支持（绿）/ B 需附加条件但话术未说明（橙）/ C 与条款矛盾（红）/ D 条款未提及（蓝），并附 quote、risk、advice。"
           "依赖模型启用 + Key + 已有审查结果；录音转写、宣传页识别未接入。", size=7.9)
    d.ensure(135)   # 避免表头单独留在页底
    d.table(["失败场景", "表现", "引擎行为"], LLM_FAIL, widths=[1.3, 1.5, 2.5], size=6.9, first_bold=True)
    d.text("调用次数 ≈ 所选包 method=llm 要点数（每点 1 次 judge）+ 无直接锚点的规则要点数（recheck/find_anchor）+ 至多 1 次 compare_claims；"
           "默认包 common+critical_illness 为 12 条 llm，全选 12 包为 100 条；6 路并发，无跨请求缓存。出网内容仅含要点、依据截断、"
           "检索到的相关条款片段与文件名，不含整份合同；涉密合同建议关闭模型。", size=7.6, color=MUTED)

    # ---------------- 07 ----------------
    d.h1("07", "结果输出")
    d.h2("7.1 意见书与台账")
    d.bullets([
        "预审意见书（Markdown）：头部元信息（文件/类型/页数/要点包与版本/时间/审查方式）+ 机器预审免责声明；"
        "章节：结论概览表、问题清单（结论+置信度+方法、问题说明、原文锚点前 3、依据及核验标记、修改建议）、需人工确认表、通过项表、不适用项表、说明。",
        "审查台账（CSV，UTF-8 带 BOM）13 列：要点编号、风险等级、审查要点、结论、问题说明、条款位置、页码、标准要求、修改建议、依据、置信度、审查方法、要点包。",
        "Finding.to_dict() 为 15 键（含类别、锚点类型、大模型参与、命中依据、依据明细、原文锚点），与台账列口径不同，改动需同步检查。",
    ], size=8.0, gap=1.5)
    d.h2("7.2 批注版 PDF（core/annotate.py，v0.3 核心差异化能力）")
    d.bullets([
        "输入：原件（图片自动转单页临时 PDF）、findings、输出路径（缺省 原名_批注版.pdf）、statuses（默认 不合规/疑似缺失/需人工确认）、"
        "summary、meta、max_evidence=3、add_summary=True；输出路径与原件相同直接抛 ValueError。",
        "① 打开原件副本，缓存每页文字词框，detect_toc_pages 得到目录页与正文首页，落在目录页的证据被过滤。",
        "② 按 (等级, cid) 遍历：对前 3 条带 bbox 的证据 add_rect_annot，外扩 x±1.5、y±2.0 并裁剪到页内，set_colors(stroke=等级色)"
        "只描边不填充；线宽/虚线按状态（实线=不合规、虚线=疑似缺失、点线=需人工确认、点划线=相关条款）；每条要点只挂一个便签。",
        "③ 便签贴在其首个成功框右侧、同高：_note_x 取该水平带所有词框最右 x 与框右 x 的较大者 +4pt 间隙（不压字、页内右留 3pt）；"
        "同页重叠时以 18pt 步长上下找最近空位（≤60 次）；全文未定位项记录 no_anchor，摘要生成后把便签贴到摘要条目右侧。",
        "④ 置顶摘要 _build_summary：独立文档（页面同原件首页，边距 56pt，字体 msyh 回退 Helvetica）——标题「预审批注摘要」→ "
        "文件/时间/要点包/审查方式 → 汇总数字 → 读法（图例、页码规则）→ 问题清单（注明原件 Pd 或 全文）→ 需人工确认分区；"
        "insert_pdf(start_at=0) 插到最前，原件页码后移 shift=摘要页数。",
        "⑤ 书签：一级「预审批注摘要」+ 分区；二级每个要点（页码=原件页+shift；no_anchor 跳摘要条目并加「（全文未定位）」前缀，related 加「（相关条款）」前缀）。",
        "⑥ 写入元数据，subset_fonts() 子集化，save(garbage=3, deflate=True)，删除临时文件；返回 n_box / n_note / n_skip / n_finding / pages / "
        "summary_pages / body_offset / unanchored / anchored_review / total_review / anchored_missing / total_missing / size。",
    ], size=7.9, gap=1.4)
    d.callout([
        ("便签正文（note_text）", True),
        ("[等级] 状态 · cid ／ 锚点说明（related：框选的是最相关条款原文，供人工核对，不代表已认定此处违规；no_anchor：全文未定位，请通读原件）／ "
         "审查要点 ／ 问题说明 ／ 标准要求 ／ 修改建议 ／ 依据前 2 条（未核验标「条号待法务复核」）／ 置信度 · 方法 · 大模型参与 · 要点包 ／ "
         "「—— 机器预审意见，须人工复核，不构成法律意见」。", False),
    ], size=7.7)
    d.h2("7.3 界面呈现（app.py）")
    d.bullets([
        "侧栏：适用要点包多选（名称（条数 条 / v版本），默认 common+critical_illness）；强制 OCR；DPI 滑块 150/220/300/360；"
        "输出批注版、连通过项也批注；启用语义审查、API Key、模型参数（Base URL/模型名/保存到本机配置）；OCR 引擎状态。",
        "审查结果 Tab：上传/样例 → 每文件摘要行、notes、6 指标卡、3 下载按钮（意见书 MD / 台账 CSV / 批注版 PDF）、批注统计行、"
        "显示范围（问题项/全部要点/仅需人工确认）、逐条 expander（标签、说明、锚点前 5、依据及核验标记、修改建议、方法/置信度/要点包）、"
        "条款结构与逐页识别文本核对面板。",
        "其余 Tab：法规依据索引（关键词/适用业务/仅看已核对，展开见条文、链接、关注点）；要点包（元数据表、明细、断链红字、下载 YAML）；"
        "销售口径核查；使用说明。",
    ], size=7.9, gap=1.5)

    # ---------------- 08 ----------------
    d.h1("08", "合同类型识别与自动选包（设计中）")
    d.text("状态：方案与预演已完成，正式代码未合入。详见 docs/合同类型识别与知识库自动选择方案_v1.0.md；"
           "实现时新增 data/contract_types.yaml 与 core/classify.py，并接入 app.py、report.py、validate_packs.py、selftest.py。", size=7.8, color=MUTED)
    d.code([
        "ClassifyResult:",
        "  domain = 保险 | 银行 | 混合 | 未知； gate = 合同 | 非合同 | 文本不足",
        "  business_packs = 0..n 个业务包； packs = 通用包 + 业务包（文件列表）",
        "  primary / confidence(高|中|低) / evidence / alternatives / gate_metrics / source(rule|rule+llm|manual)",
    ], size=7.2)
    d.bullets([
        "① 预处理与名称区：文本归一（去空白、点线、私用区字形）；zone = 首页全部文本（含被目录检测排除的阅读指引行）+ 归一前 300 字；先剥离机构名。",
        "② 合同门控 gate：n（正文归一字数，排除目录）≥300；自指词（本合同/本协议/本合约/本条款/本保险合同/本主险合同）密度 sr/n×1000 ≥0.5；"
        "sr/(sr+ng+0.1) ≥0.5（ng=非合同词：本院认为、判决如下、罚款、行政处罚、通报、案例、来源：等）。不过门控不推荐任何包。",
        "③ L1 域判定：名称区命中类型模式→定域；否则域词表计数（保险 12 词 / 银行 15 词），最高域 ≥3 种且 ≥2×次域；双域→混合，不自动组合。",
        "④ L2 类型判定：名称通道 title_patterns 多个命中按匹配结束位置最靠右定主（汉语中心词在右）；内容通道 "
        "S = 2×|强词| + 1×|核心词| + 0.5×首屏 + 0.25×词频 − 1.5×|互斥词|，只用于同域排序、冲突检测与无名称兜底。",
        "⑤ L3 低置信 LLM 复核（可选）：仅 confidence=低 且过 gate 且模型启用时单次调用（8s 超时），输出 domain/primary/additional/reason/evidence，"
        "校验 pack 在候选内、evidence 逐字出现在输入中，缓存键 sha1(归一文本+提示词版本)；不改写高置信结果。L4：结果卡 + chips，业务包须用户确认。",
    ], size=7.9, gap=1.5)
    d.table(["情形", "输出", "置信度", "界面行为"], DECISION, widths=[1.85, 1.15, 0.42, 1.88], size=6.9)
    d.bullets([
        "追加规则：无担保名称的借款合同含独立担保专章且担保强特征 ≥4 种 → 追加 bank_guarantee（中置信，需确认）；否则不追加。",
        "预演（29 份公开素材，非盲测）：合同组 17/17 过门控且主类型命中（保险 13/13、信用卡 4/4）；非合同 12/12 被拦；"
        "10 份案例文书有 6 份名称区出现银行类型词。反例：09 意外险正文「医疗」29.2 > 「意外」18.5，只看正文会错选医疗包。"
        "局限：无真实借款/担保合同样例，bank_loan / bank_guarantee 未实测；复现 python tools/type_signal_probe.py。",
    ], size=7.9, gap=1.5)

    # ---------------- 09 ----------------
    d.h1("09", "质量保障")
    d.h2("9.1 静态校验与回归自测", "python tools/validate_packs.py ｜ python tools/selftest.py [--no-ocr]")
    d.table(["用例", "对象", "关键断言"], SELFTEST, widths=[0.78, 1.5, 3.0], size=6.75, first_bold=True)
    d.h2("9.2 评测指标与文档同源")
    d.bullets([
        "评测目标：红线漏检率 0；要点召回率、锚定准确率以历史已审合同 golden set 持续度量；意见人工采纳率上线门槛 ≥85%。",
        "类型识别指标（第八章）：门控准确率 ≥95%、域 ≥99%、主类型 Top-1 ≥95%、推荐包 Exact ≥90%、漏选率 ≤1%、低置信/弃权率 ≤10%。",
        "文档同源：tools/gen_docs.py 读取 regulations.yaml 与 checkpoints/*.yaml 生成 docs/法规依据索引.md 与 docs/要点包清单.md；"
        "各类 PDF 由 tools/make_*.py 复用 make_intro_pdf.Doc 排版引擎（banner/stats/callout/h1/table/bullets/ensure/new_page/save，字体 msyh，A4）。",
    ], size=8.0, gap=1.5)

    # ---------------- 10 ----------------
    d.h1("10", "部署与运维")
    d.h2("10.1 目录结构与依赖")
    d.code([
        "insurance_audit/",
        "├─ app.py ｜ config.yaml(不提交) ｜ requirements.txt ｜ start/stop/restart.bat",
        "├─ .streamlit/config.toml           # 9005 / localhost / headless / 100MB / light",
        "├─ core/    loader ocr clause engine llm registry report annotate",
        "├─ data/    regulations.yaml ｜ checkpoints/*.yaml ｜ samples/{3 样例, real_cases 10, penalized_cases 3, bank_cases}",
        "├─ tools/   run_cli check_env stop_server selftest validate_packs gen_docs type_signal_probe make_*.py",
        "└─ docs/    索引、方案、案例、PDF 与样例输出",
    ], size=6.9)
    d.text("requirements.txt：streamlit>=1.40, pymupdf>=1.24, rapidocr-onnxruntime>=1.3.24, numpy>=1.26, pandas>=2.0, pyyaml>=6.0, "
           "requests>=2.31, pillow>=10.0, opencv-python-headless>=4.9；全部离线可运行、无需 GPU。换机建议 3.12/3.13 虚拟环境。", size=7.7, color=MUTED)
    d.h2("10.2 配置项")
    d.table(["位置", "键", "默认", "说明"], CONFIG, widths=[1.0, 1.45, 1.15, 2.0], size=6.9, first_bold=True)
    d.h2("10.3 启动脚本与命令行")
    d.bullets([
        "start.bat：自动找可用解释器 → 查端口 → 起服务 → 打开 http://localhost:9005；check 仅体检；--no-browser 不弹浏览器。"
        "stop.bat [check]：只结束占用 9005 的 python 进程（先校验身份）。restart.bat [check]：结束旧实例后干净拉起。"
        "手动：pip install -r requirements.txt → check_env.py → selftest.py → streamlit run app.py --server.port 9005。",
        "run_cli.py 参数：file（必填）、--packs（默认 common,critical_illness；未知包退出码 2）、--dpi 220、--force-ocr、--no-llm、"
        "--out out、--annotate、--annotate-dir、--no-annot-summary、--annotate-all。退出码：0 正常、1 存在红线不合规、2 参数错误。",
        "输出：预审意见书_<stem>.md、审查台账_<stem>.csv、可选 <stem>_批注版.pdf；无持久化存储；上传上限 100MB；界面逐文件显示 elapsed。"
        "批注体积：摘要字体 subset_fonts() 子集化；garbage=3、deflate=True。",
    ], size=7.9, gap=1.5)

    # ---------------- 11 ----------------
    d.h1("11", "安全、合规与已知问题")
    d.bullets([
        "数据安全：合同文件只在本机处理；上传落系统临时目录；批注输出到不同路径，界面下载用临时文件读字节后即删；"
        "出网仅限模型调用且只发相关条款片段；Key 不进日志不进仓库（.gitignore 含 config.yaml、.streamlit/secrets.toml、out/）。",
    ], size=8.0, gap=1.4)
    d.callout([
        ("合规声明", True),
        ("本工具输出为机器预审意见，供审查人员参考，不构成法律意见，不能替代人工审查结论；红线条目建议双人复核后使用；"
         "17 条标注「条号待法务复核」的依据正式对外前须核对发文原文；银行 90 条要点为征询稿，尚未经行内法务评审。", False),
    ], size=7.8)
    d.h2("11.1 已知限制与技术债")
    d.table(["#", "项", "影响", "建议"], TECH_DEBT, widths=[0.22, 1.25, 1.78, 2.0], size=6.45, first_bold=True, cell_pad=3.4)
    d.h2("11.2 路线图")
    d.bullets([
        "v1.1 要点包：合入 10 案例反推的 7 条候选（新增 BLOAN-021 存贷挂钩/保证金、BLOAN-022 额度调升同意、BGUA-021 担保决议声明；"
        "加严 BLOAN-009、BCC-002/017、BGEN-023、BGEN-025/BCC-006）——尚未改动已发布的 90 条。",
        "第四步工程 MVP（T0–T6）：core/anchor.py Anchor 抽象 → core/loader_docx.py → core/annotate_docx.py（python-docx 1.2.0 add_comment）→ "
        "core/batch.py（Top-K=8、6k token、threshold_pages=15）→ core/llm_router.py（多 provider/回退/缓存/JSON 校验/quote 回验/"
        "allow_cloud_default=false/LLM_MOCK=1）→ app.py 接入 DOCX 与四导出 → selftest 用例 7–12；接口冻结 12/18 09:00，演示 12/22 18:00。",
        "类型识别 P0–P4（12/17–12/25）：词表与分类器 → 界面自动模式与导出 meta → 补样例校准与盲测 → 回归用例。"
        "评测集与治理：历史已审合同建 golden set；要点包走草稿→合规官审批→发布→版本冻结，意见与要点包版本绑定。",
    ], size=7.9, gap=1.5)

    # ---------------- 12 ----------------
    d.h1("12", "附录")
    d.h2("A. 状态与置信度默认值汇总")
    d.table(["判定路径", "状态", "置信度"], ANCHOR_PATHS, widths=[2.35, 1.95, 1.0], size=7.0, first_bold=True)
    d.h2("B. 批注版视觉编码")
    d.table(["维度", "取值"], [
        ["等级色（框、便签、文字）", "红线 (0.85,0.12,0.13) 红；高 (0.93,0.45,0.05) 橙；中 (0.82,0.60,0.02) 黄；提示 (0.20,0.45,0.75) 蓝"],
        ["状态线型", "不合规 实线 1.6pt；疑似缺失 虚线 [4,2] 1.3pt；需人工确认 点线 [2,2] 1.15pt；通过 实线 1.0pt（默认不批注）"],
        ["相关条款 related", "点划线 [5,2,1.2,2] 1.1pt；标题带「·相关」，subject 前缀「相关条款｜」"],
        ["便签图标 / 注释类型", "不合规 Comment、疑似缺失 Help、需人工确认 Note；Square（框，只描边）+ Text（页边便签）"],
        ["摘要页", "页面同原件首页，左右边距 56pt；标题「预审批注摘要」；分区「问题清单」「需人工确认」；页码「原件P<n>」或「全文」"],
    ], widths=[1.15, 4.15], size=6.9, first_bold=True)
    d.h2("C. 术语表")
    d.table(["术语", "含义"], GLOSSARY, widths=[1.05, 4.25], size=6.9, first_bold=True)
    d.callout([
        ("文档说明", True),
        ("本 PDF 与 docs/系统技术文档_v1.0.md 同源，由 tools/make_tech_doc_pdf.py 生成；内容基于 2026-12-17 仓库代码与 data/*.yaml 实际读取。"
         "数字口径如与后续版本不一致，以 python tools/validate_packs.py 与 python tools/selftest.py 的运行结果为准。", False),
    ], size=7.7)

    d.save(path)


def main():
    out = os.path.join(ROOT, "docs", OUT_NAME)
    build(out)
    doc = fitz.open(out)
    print(f"[ok] {out}  pages={doc.page_count}")
    doc.close()


if __name__ == "__main__":
    main()
