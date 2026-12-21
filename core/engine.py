"""审查引擎：规则优先 + 大模型语义复核，逐要点产出可锚定、可回溯的意见。

大模型的使用方式（"充分使用"但不放任）：
1. 语义类要点（method: llm）逐条判定，要求返回逐字原文证据，系统再回填坐标框；
2. 规则引擎未检出的数值/关键词类要点，由模型在原文中核对是否以其他表述约定
   （数值须在原文中回验，模型不得自行计算或编造法条）；
3. 需人工确认/疑似缺失且没有原文锚点的要点，由模型从候选条款中挑出最相关的原文，
   供批注版在原件上框出；模型不可用时退回关键词检索定位相关条款。
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

try:
    import pymupdf as fitz
except Exception:  # pragma: no cover
    import fitz  # type: ignore

from . import batch as batch_mod
from .anchor import is_anchored
from .clause import Clause
from .llm import LLMClient
from .loader import Document

LEVEL_ORDER = {"红线": 0, "高": 1, "中": 2, "提示": 3}
STATUS_ORDER = {"不合规": 0, "疑似缺失": 1, "需人工确认": 2, "通过": 3, "不适用": 4}

ST_FAIL = "不合规"
ST_MISSING = "疑似缺失"
ST_REVIEW = "需人工确认"
ST_PASS = "通过"
ST_NA = "不适用"

NEG_PREFIX = ("不", "无", "非", "未", "免")

_LOOSE_PUNCT = re.compile(r"[\s，。；：、,.;:!?！？\"'“”‘’（）()《》〈〉【】\[\]{}·—\-…~|/\\]+")
_AUTO_STOP = {"是否", "的", "与", "和", "及", "或", "以及", "明确", "清晰", "约定", "条款", "合同",
              "保险", "规定", "要求", "存在", "载明", "列明", "是否明确",
              # 比较/量度类泛词：单独命中（如“超过30mmHg”）不能作为相关条款锚点
              "超过", "不超过", "低于", "高于", "不足", "不少于", "不多于", "以上", "以下", "以内",
              "最长", "最短", "上限", "下限"}
# 纯数字/量词（“30”“30日”“30%”“30元”）不作相关条款检索词，避免数字巧合产生弱锚点
_NUM_ONLY_KW = re.compile(r"^[\d０-９.．,，%％元日天年月个岁周倍份小时]+$")


def norm(s: str) -> str:
    """去空白 + 全角转半角，用于可靠匹配（OCR 常插入空格）。"""
    if not s:
        return ""
    s = s.replace("\u3000", "").replace(" ", "").replace("\t", "")
    out = []
    for ch in s:
        code = ord(ch)
        if code == 0x3000:
            continue
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def norm_loose(s: str) -> str:
    """更宽松的匹配口径：去空白、去中英文标点、转小写（用于模型引文回填坐标）。"""
    return _LOOSE_PUNCT.sub("", norm(s or "")).lower()


def _norm_with_map(s: str) -> Tuple[str, List[int]]:
    """与 norm() 同口径，同时返回规范化字符 → 原串下标（DOCX 字符锚点回填用）。"""
    if not s:
        return "", []
    out: List[str] = []
    idx: List[int] = []
    for i, ch in enumerate(s):
        if ch in (" ", "\t", "\u3000"):
            continue
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
        idx.append(i)
    return "".join(out), idx


def _loose_with_map(s: str) -> Tuple[str, List[int]]:
    """与 norm_loose() 同口径，同时返回宽松文本字符 → 原串下标。"""
    ns, nm = _norm_with_map(s)
    out: List[str] = []
    idx: List[int] = []
    for ch, raw_i in zip(ns, nm):
        if _LOOSE_PUNCT.fullmatch(ch):
            continue
        out.append(ch.lower())
        idx.append(raw_i)
    return "".join(out), idx


_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _to_number(s: str) -> Optional[float]:
    """阿拉伯数字或中文数字（三十、十五、一百八十）转数值；无法解析返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    if any(ch not in _CN_DIGIT and ch not in "十百" for ch in s):
        return None
    total, num = 0, 0
    for ch in s:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
        elif ch == "十":
            total += (num or 1) * 10
            num = 0
        elif ch == "百":
            total += (num or 1) * 100
            num = 0
    return float(total + num)


def _cn_numeral(n: float) -> str:
    """整数转中文数字（0–999），用于回验模型引文中的中文数字写法。"""
    if n != int(n) or not (0 <= int(n) <= 999):
        return ""
    n = int(n)
    digits = "零一二三四五六七八九"
    if n < 10:
        return digits[n]
    if n < 100:
        tens, ones = divmod(n, 10)
        return ("" if tens == 1 else digits[tens]) + "十" + (digits[ones] if ones else "")
    hundreds, rest = divmod(n, 100)
    head = digits[hundreds] + "百"
    if rest == 0:
        return head
    if rest < 10:
        return head + "零" + digits[rest]
    return head + _cn_numeral(rest)


_CN_NUM_CHARS = set(_CN_DIGIT) | set("十百")
_CN_NUM_UNITS = ("个工作日", "工作日", "小时", "个月", "周岁", "日", "天", "月", "年", "%", "％")


def _numeric_shadow(text: str) -> Tuple[str, List[int]]:
    """生成“中文数字 → 阿拉伯数字”的匹配影子文本，并返回影子字符 → 原串下标。

    只转换后接计量单位的中文数字（三十日→30日、十五日→15日、二十四小时→24小时、两日→2日），
    且要求能规范往返（排除“二〇二〇年”这类年份写法）。原文、引文与锚点保持不变：
    命中区间用映射换回原串切片，保证证据仍回指中文原文。
    """
    if not text:
        return "", []
    out: List[str] = []
    omap: List[int] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch not in _CN_NUM_CHARS:
            out.append(ch)
            omap.append(i)
            i += 1
            continue
        j = i
        while j < n and text[j] in _CN_NUM_CHARS:
            j += 1
        run = text[i:j]
        rest = text[j:]
        unit_hit = any(rest.startswith(u) for u in _CN_NUM_UNITS)
        val = _to_number(run) if (unit_hit and len(run) <= 6) else None
        converted = None
        if val is not None and 0 < val <= 999 and val == int(val):
            if _cn_numeral(val) == run.replace("两", "二"):
                converted = str(int(val))
        if converted is None:
            for k in range(i, j):
                out.append(text[k])
                omap.append(k)
        else:
            for k, c in enumerate(converted):
                out.append(c)
                omap.append(i if k == 0 else min(i + k, j - 1))
        i = j
    return "".join(out), omap


def _bigrams(s: str) -> set:
    if len(s) < 2:
        return set(s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


@dataclass
class Finding:
    cid: str
    title: str
    level: str
    category: str
    status: str
    method: str
    pack: str
    requirement: str = ""
    suggestion: str = ""
    detail: str = ""
    confidence: float = 0.0
    evidence: List[dict] = field(default_factory=list)
    basis: List[dict] = field(default_factory=list)
    anchor_kind: str = ""       # direct=规则/模型直接命中原文；related=最相关条款（供人工核对）
    llm_assisted: bool = False  # 该条是否经过大模型判定/复核/定位
    ai_reviewed: bool = False   # 规则结论经过“AI 复核规则结论”复核（维持或改判）
    ai_overturned: bool = False # 规则结论被 AI 复核改判（误报降级）
    merged_into: str = ""       # 跨包同一事实去重：被合并到的要点编号（此时 status=不适用）
    ai_upgraded: bool = False   # 规则判“通过”，经 AI 反查升级为问题（防漏报）
    ai_advised: bool = False    # 需人工确认项已生成 AI 预审建议（尚未采纳）
    ai_advice: Dict = field(default_factory=dict)  # {suggested_status, confidence, quote, reason, evidence}
    advice_applied: bool = False  # 界面已采纳 AI 预审建议
    advice_rejected: bool = False  # 界面已驳回 AI 预审建议
    llm_red_pending: bool = False  # 红线 + AI 初判不合规：已降级为需人工确认（不得直接计红线不合规）
    llm_suppressed: bool = False   # 过报敏感要点 + AI 不合规：按口径转需人工确认
    scope_gated: str = ""          # 范围门控标记（如 material=材料分册口径），用于跳过后置模型复核/定位
    llm_quote_unverified: bool = False  # LLM 引文回验失败（已重试 1 次）→ 转人工，保留模型参考结论
    retrieval_partial: bool = False     # T3 长文档：结论仅基于检索到的条款片段（未覆盖全文）

    @property
    def is_problem(self) -> bool:
        return self.status in (ST_FAIL, ST_MISSING)

    def sort_key(self):
        return (LEVEL_ORDER.get(self.level, 9), STATUS_ORDER.get(self.status, 9), self.cid)

    def to_dict(self) -> dict:
        return {
            "要点编号": self.cid,
            "审查要点": self.title,
            "风险等级": self.level,
            "结论": self.status,
            "类别": self.category,
            "要点包": self.pack,
            "标准要求": self.requirement,
            "问题说明": self.detail,
            "修改建议": self.suggestion,
            "置信度": round(self.confidence, 2),
            "锚点类型": self.anchor_kind,
            "大模型参与": "是" if self.llm_assisted else "否",
            "命中依据": "；".join(b["citation"] for b in self.basis),
            "依据明细": self.basis,
            "原文锚点": self.evidence,
        }


_PROD_PACK_TAGS = {
    "critical_illness": ("重疾险",), "medical": ("医疗险",), "accident": ("意外险",),
    "life": ("寿险",), "annuity": ("年金险",), "auto": ("车险",),
}
_BANK_PACK_TAGS = {
    "bank_loan": "借款合同", "bank_guarantee": "担保合同",
    "bank_creditcard": "信用卡合同", "bank_general": "银行合同",
}


def _infer_doc_types(doc) -> Optional[Tuple[str, set]]:
    """推断文档的产品/合同类型标签（用于 applies_to 适用性判定），返回 (domain, tags)。

    复杂子类型按名称区/正文特征细化：年金险细分分红/万能/投连；财产险 vs 责任险；
    银行借款细分银团/固定资产/流动资金贷款。返回 None = 无法可靠判定 → 不做适用性过滤。
    """
    try:
        from .classify import classify_document
        res = classify_document(doc)
    except Exception:
        return None
    dom = getattr(res, "domain", "") or ""
    if dom not in ("保险", "银行"):
        return None
    packs: List[str] = []
    for p in list(getattr(res, "packs", None) or []) + list(getattr(res, "business_packs", None) or []):
        pid = os.path.splitext(os.path.basename(str(p)))[0]
        if pid and pid not in packs:
            packs.append(pid)
    raw = "\n".join(l.text for l in doc.lines if not l.is_toc)
    full = norm(raw)
    zone = full[:1500]
    tags: set = set()
    if dom == "保险":
        for pid in packs:
            if pid in _PROD_PACK_TAGS:
                tags.update(_PROD_PACK_TAGS[pid])
            if pid == "property_liability":
                is_prop = bool(re.search(r"财产(?:一切|基本|综合)险|企业财产保险|家庭财产保险|财产损失保险", zone))
                is_liab = bool(re.search(r"责任保险|责任险|公众责任|雇主责任|产品责任", zone))
                if is_liab and not is_prop:
                    tags.add("责任险")
                elif is_prop and not is_liab:
                    tags.add("财产险")
                else:
                    tags.update({"财产险", "责任险"})
            if pid == "annuity":
                if "年金" in full:
                    tags.add("年金险")
                if re.search(r"分红型|分红保险|分红险|现金红利|红利", full):
                    tags.add("分红险")
                if re.search(r"万能型|万能保险|万能险|万能账户|结算利率|最低保证利率", full):
                    tags.add("万能险")
                if re.search(r"投资连结|投连险|投连|投资账户|单位价格", full):
                    tags.add("投连险")
    else:
        tags.add("银行合同")
        for pid in packs:
            if pid in _BANK_PACK_TAGS:
                tags.add(_BANK_PACK_TAGS[pid])
        if "银团" in full:
            tags.add("银团贷款")
        if "固定资产贷款" in full or "项目融资" in full:
            tags.add("固定资产贷款")
        if "流动资金贷款" in full:
            tags.add("流动资金贷款")
    if not tags:
        return None
    return dom, tags


def _material_gate(cp: dict, params: dict, ctx: Context) -> Tuple[bool, str, str]:
    """材料分册门控：仅提供单一分册（领用合约/分期细则）时，申请材料类要素不计疑似缺失。

    返回 (是否门控, 转换后的状态, 说明)。配置在 params.material_gate：
      doc_kinds      文档正文/文件名出现即认定为该类单一分册
      exclude_docs   文件名或开头名称区出现即视为完整材料包/章程，不门控
      missing_materials  缺少的通常承载材料（写入说明）
      status         转换后的结论（默认 需人工确认）
    """
    gate = params.get("material_gate") or {}
    if not isinstance(gate, dict):
        return False, "", ""
    kinds = [norm(str(x)) for x in (gate.get("doc_kinds") or []) if str(x).strip()]
    excls = [norm(str(x)) for x in (gate.get("exclude_docs") or []) if str(x).strip()]
    if not kinds:
        return False, "", ""
    fname = norm(os.path.basename(getattr(ctx.doc, "filename", "") or ""))
    head = ctx.full[:220]
    if any(x and x in fname for x in excls):
        return False, "", ""
    hit = next((k for k in kinds if k and (k in fname or k in head)), "")
    if not hit:
        return False, "", ""
    want = str(gate.get("status") or ST_REVIEW).strip()
    if want not in (ST_REVIEW, ST_NA, ST_PASS):
        want = ST_REVIEW
    miss = str(gate.get("missing_materials") or "申请表、信用卡章程、重要提示、收费价目表（费率表）").strip()
    note = str(gate.get("note") or (
        f"该要点所核要素分布于信用卡申请材料分册（{miss}）；本次仅提供单一分册（{hit}），"
        f"未见完整申请材料，无法据此认定缺失，按材料分册口径转{('不适用' if want == ST_NA else '需人工确认')}；请补充材料核对。"))
    return True, want, note


def _detect_clause_year(doc, full: str) -> List[int]:
    """识别条款/合同文本中的备案年度、版本年度（如“新华保险[2015]疾病保险032号”“〔2020〕”“2024版”）。

    仅用于“新旧规时点”提示：条款标注年度早于现行规则生效年度的，不直接判不合规，转人工确认适用时点。
    """
    txt = (getattr(doc, "filename", "") or "")[:80] + "\n" + (full or "")[:3000]
    ys = set()
    for pat in (r"[〔\[【（(]\s*(20[0-2]\d)\s*[〕\]】）)]", r"(20[0-2]\d)\s*年\s*(?:修订|修订版|版次)",
                r"(20[0-2]\d)\s*版"):
        for m in re.finditer(pat, txt):
            try:
                ys.add(int(m.group(1)))
            except Exception:
                continue
    return sorted(ys)


def _checkpoint_applicability(cp: dict, ctx: "Context") -> Tuple[bool, str]:
    """按要点 applies_to 与文档类型标签判断本要点是否适用；无法判定类型时不过滤。"""
    if not ctx.doc_tags:
        return True, ""
    ap = [str(x).strip() for x in (cp.get("applies_to") or []) if str(x).strip()]
    if not ap:
        return True, ""
    cp_domain = str(cp.get("_domain") or "")
    if "通用" in ap and cp_domain and cp_domain == ctx.doc_domain:
        return True, ""
    if set(ap) & ctx.doc_tags:
        return True, ""
    label = "、".join(sorted(ctx.doc_tags))
    return False, (f"该要点适用范围为「{'/'.join(ap)}」，本合同识别为「{label or ctx.doc_domain}」，"
                   f"按合同/产品类型判不适用。")


class Context:
    def __init__(self, doc: Document, clauses: List[Clause], llm: Optional[LLMClient], use_llm: bool,
                 skip_map: Optional[Dict[str, str]] = None, batch_cfg: Optional[object] = None):
        self.doc = doc
        self.clauses = clauses
        self.llm = llm
        self.use_llm = use_llm
        # T3 长文档上下文预算：文档正文 ≥ char_threshold（默认 25,000 字）才启用；
        # 低于阈值 use_batch=False，完全走旧检索路径（S4-01/S4-02/S4-06 均不触发）。
        self.batch_cfg = batch_mod.BatchConfig.from_any(batch_cfg, llm=llm)
        self.doc_chars = batch_mod.doc_text_chars(doc)
        self.use_batch = bool(self.batch_cfg.enabled
                              and self.doc_chars >= int(self.batch_cfg.char_threshold))
        self.clause_index = batch_mod.ClauseIndex(clauses) if self.use_batch else None
        self.prompt_budget = self.batch_cfg.prompt_budget_chars(llm) if self.use_batch else 0
        self.batch_retrievals = 0
        self.batch_truncated = 0
        inferred = _infer_doc_types(doc)
        self.doc_domain: str = inferred[0] if inferred else ""
        self.doc_tags: Optional[set] = inferred[1] if inferred else None
        # AI 选包时判定“因产品形态/险种不适用”的要点：{cid: reason} → 直接记为不适用（可审计）
        self.skip_map: Dict[str, str] = dict(skip_map or {})
        # DOCX 文档：证据用段落号+字符区间（Anchor kind="docx"），PDF 用页码+坐标框
        self.is_docx = getattr(doc, "kind", "") == "docx"
        # 只认正文行：目录页的“第X条 标题 …… 页码”不能作为命中依据/锚点
        self.lines = doc.body_lines
        # 逐行规范文本直接首尾相接（不留换行）：PDF 常在词中间折行（如“保险金/额”），
        # 留换行会导致关键词类要点漏检。
        body_text = "\n".join(l.text for l in self.lines)
        self.full = ""
        self._full_spans: List[Tuple[int, int, object]] = []
        self._full_pos = 0
        for _ln in self.lines:
            _t = norm(_ln.text)
            if not _t:
                continue
            self._full_spans.append((self._full_pos, self._full_pos + len(_t), _ln))
            self._full_pos += len(_t)
        self.full = "".join(norm(l.text) for l in self.lines)
        self.full_raw = body_text
        self.clause_year: List[int] = _detect_clause_year(doc, self.full)
        self.last_retrieval_partial: bool = False
        # 预建宽松索引，供多线程并行调用 anchor_quote 时只读访问
        self._loose_lines: List[Tuple[object, str]] = [(ln, norm_loose(ln.text)) for ln in self.lines]
        self._loose_clauses: List[Tuple[Clause, str, List[Tuple[int, int, object]]]] = []
        for c in self.clauses:
            spans, pos, pieces = [], 0, []
            for ln in c.lines:
                piece = norm_loose(ln.text)
                spans.append((pos, pos + len(piece), ln))
                pieces.append(piece)
                pos += len(piece)
            self._loose_clauses.append((c, "".join(pieces), spans))

    # ------------------------------------------------------------ T3 上下文预算
    def single_context_chars(self, wanted: int = 12000, overhead: int = 0) -> int:
        """单次 LLM 调用可用的上下文字符数：旧路径原样返回 wanted；长文档按 prompt 预算收紧。"""
        wanted = max(120, int(wanted or 0))
        if not self.use_batch:
            return wanted
        avail = int(self.prompt_budget) - max(0, int(overhead or 0))
        cap = min(wanted, int(self.batch_cfg.max_chars or wanted))
        return max(240, min(cap, avail))

    def review_chunk_size(self, system_chars: int = 0, max_n: int = 5,
                          block_overhead: int = 1500, min_context: int = 420) -> int:
        """长文档模式下按 prompt 预算决定每批复核条数（旧路径固定 max_n=5）。"""
        max_n = max(1, int(max_n))
        if not self.use_batch:
            return max_n
        avail = int(self.prompt_budget) - max(0, int(system_chars)) - 300
        per = max(1, int(block_overhead) + int(min_context))
        return max(1, min(max_n, avail // per))

    def review_block_chars(self, n_blocks: int, system_chars: int = 0,
                           block_overhead: int = 1500) -> int:
        """长文档模式下每个复核块可用的条款上下文字符数（旧路径固定 2600）。"""
        n = max(1, int(n_blocks))
        if not self.use_batch:
            return 2600
        avail = (int(self.prompt_budget) - max(0, int(system_chars)) - 300
                 - n * max(0, int(block_overhead)))
        return max(260, min(2600, avail // n))

    # ------------------------------------------------------------ 精确/否定匹配
    def locate(self, fragment: str) -> Tuple[Optional[int], Optional[Clause]]:
        f = norm(fragment)
        if not f:
            return None, None
        for c in self.clauses:
            if f in norm(c.text):
                return c.page, c
        for ln in self.lines:
            if f in norm(ln.text):
                page, clause = ln.page, None
                for c in self.clauses:
                    if c.page == ln.page:
                        clause = c
                        break
                return page, clause
        return None, None

    def hits(self, phrase: str, limit: int = 3) -> List[dict]:
        f = norm(phrase)
        if not f:
            return []
        out = []
        for ln in self.lines:
            if f in norm(ln.text):
                page, clause = self.locate(ln.text)
                out.append({
                    "page": ln.page,
                    "clause": clause.label if clause else "",
                    "text": ln.text,
                    "bbox": [round(float(v), 1) for v in ln.bbox],
                })
                if len(out) >= limit:
                    break
        return out

    def positive(self, phrase: str) -> bool:
        """否定感知的命中判断："不保证续保"不应判为出现"保证续保"。"""
        p = norm(phrase)
        if not p:
            return False
        start = 0
        while True:
            i = self.full.find(p, start)
            if i < 0:
                return False
            prev = self.full[max(0, i - 1): i]
            if prev not in NEG_PREFIX:
                return True
            start = i + 1

    def clause_for_line(self, line) -> Optional[Clause]:
        """按对象身份找该行所属条款（避免按文本 locate 误命中同文的其它条款）。"""
        for c in self.clauses:
            if any(l is line for l in c.lines):
                return c
        return None

    def _docx_span(self, line, a: int, b: int, loose: bool = False) -> Tuple[int, int]:
        """行内规范化（或宽松）文本区间 [a,b) → Line.text 内原串区间（DOCX 锚点回填）。"""
        _, idx = (_loose_with_map if loose else _norm_with_map)(line.text)
        base = line.char_start or 0
        if not idx:
            return base, base
        a = max(0, min(a, len(idx)))
        b = max(a, min(b, len(idx)))
        if a >= len(idx):
            return base + len(line.text), base + len(line.text)
        return base + idx[a], base + (idx[b - 1] + 1 if b > a else idx[a])

    def _docx_ev(self, first, last=None, cs: Optional[int] = None, ce: Optional[int] = None,
                 ce_last: Optional[int] = None, related: bool = False, quote: str = "",
                 text: str = "", approx: bool = False) -> dict:
        """构造 DOCX 证据：para_idx + 段内 [char_start, char_end)（+ 表格 block / 跨段 para_end）。"""
        c = self.clause_for_line(first)
        ev = {
            "kind": "docx",
            "para_idx": first.para_idx,
            "block": first.block,
            "char_start": (first.char_start or 0) if cs is None else int(cs),
            "char_end": (first.char_end if first.char_end is not None else len(first.text))
            if ce is None else int(ce),
            "clause": c.label if c else "",
            "text": text or first.text,
            "related": bool(related),
        }
        if quote:
            ev["quote"] = quote
        if last is not None and last.para_idx != first.para_idx:
            ev["para_end"] = last.para_idx
            if ce_last is not None:
                ev["char_end_last"] = int(ce_last)
        if approx:
            ev["approx"] = True
        return ev

    def _docx_span_ev(self, spans, i: int, e: int, related: bool = False, quote: str = "",
                      loose: bool = False, text: str = "") -> Optional[dict]:
        """匹配区间 [i,e) 落在多行（DOCX 多段）上时，换算成首段/末段的原串偏移。"""
        covered = [(a, b, ln) for (a, b, ln) in spans
                   if b > i and a < e and getattr(ln, "para_idx", None) is not None]
        if not covered:
            return None
        fa, fb, first = covered[0]
        cs, ce = self._docx_span(first, max(i, fa) - fa, min(e, fb) - fa, loose=loose)
        la, lb, last = covered[-1]
        if last is first:
            return self._docx_ev(first, None, cs, ce, related=related, quote=quote, text=text)
        _, ce_last = self._docx_span(last, max(i, la) - la, min(e, lb) - la, loose=loose)
        return self._docx_ev(first, last, cs, ce, ce_last, related=related, quote=quote, text=text)

    def line_anchor(self, line, related: bool = False) -> dict:
        c = self.clause_for_line(line)
        if self.is_docx and getattr(line, "para_idx", None) is not None:
            return self._docx_ev(line, related=related)
        return {
            "page": line.page,
            "clause": c.label if c else "",
            "text": line.text,
            "bbox": [round(float(v), 1) for v in line.bbox],
            "related": bool(related),
        }

    def range_anchor(self, start: int, end: int, related: bool = False, max_chars: int = 300) -> Optional[dict]:
        """把 ctx.full 的规范化区间 [start, end) 映射回原文行并生成证据（PDF 合并同页行框；DOCX 取首段）。"""
        cov = [(a, b, ln) for (a, b, ln) in self._full_spans if b > start and a < end]
        if not cov:
            return None
        text = "".join(str(ln.text or "").strip() for _, _, ln in cov)[:max_chars]
        if self.is_docx:
            first = cov[0][2]
            if getattr(first, "para_idx", None) is None:
                return None
            ev = self._docx_ev(first, related=related)
            ev["text"] = text or ev.get("text", "")
            return ev
        page = cov[0][2].page
        grp = [ln for _, _, ln in cov if ln.page == page]
        if not grp:
            return None
        r = fitz.Rect(grp[0].bbox)
        for ln in grp[1:]:
            r |= fitz.Rect(ln.bbox)
        c = self.clause_for_line(grp[0])
        return {
            "page": page,
            "clause": c.label if c else "",
            "text": text,
            "bbox": [round(float(v), 1) for v in (r.x0, r.y0, r.x1, r.y1)],
            "related": bool(related),
        }

    def find_positive_lines(self, phrase: str, limit: int = 3) -> List[dict]:
        """在条款内按行拼接的规范文本中查找短语（支持跨行折词），回填覆盖行的合并坐标框。"""
        p = norm(phrase)
        if not p:
            return []
        out: List[dict] = []
        for c in self.clauses:
            ls = [l for l in c.lines if norm(l.text)]
            if not ls:
                continue
            pieces = [norm(l.text) for l in ls]
            joined = "".join(pieces)
            spans, pos = [], 0
            for l, piece in zip(ls, pieces):
                spans.append((pos, pos + len(piece), l))
                pos += len(piece)
            start = 0
            while len(out) < limit:
                i = joined.find(p, start)
                if i < 0:
                    break
                if joined[max(0, i - 1): i] in NEG_PREFIX:
                    start = i + 1
                    continue
                e = i + len(p)
                covered = [l for (a, b, l) in spans if b > i and a < e]
                if self.is_docx:
                    ev = self._docx_span_ev(spans, i, e, related=False,
                                            text="".join(l.text.strip() for l in covered))
                    if ev is not None:
                        out.append(ev)
                    start = i + max(1, len(p) // 2)
                    continue
                r = fitz.Rect(covered[0].bbox)
                for l in covered[1:]:
                    r |= fitz.Rect(l.bbox)
                out.append({
                    "page": covered[0].page,
                    "clause": c.label,
                    "text": "".join(l.text.strip() for l in covered),
                    "bbox": [round(float(v), 1) for v in (r.x0, r.y0, r.x1, r.y1)],
                    "related": False,
                })
                start = i + max(1, len(p) // 2)
            if len(out) >= limit:
                break
        if out:
            return out[:limit]
        # 兜底：不在任何条款内的正文行（如封面、无编号段落）
        for ln in self.lines:
            t = norm(ln.text)
            if p not in t:
                continue
            i = t.find(p)
            if t[max(0, i - 1): i] in NEG_PREFIX:
                continue
            out.append(self.line_anchor(ln))
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------ 模型引文 → 坐标框
    def anchor_quote(self, quote: str, related: bool = False) -> Optional[dict]:
        """把模型/规则给出的原文片段定位到具体页面与行，并回填 bbox。

        1. 先按条款内逐行拼接的宽松文本做子串定位（允许跨行、忽略标点空格差异）；
        2. 子串找不到时，退回按字符二元组重合度选最相近的一行（≥0.55），
           并标记 approx，避免模型轻微改写导致整条证据丢失。
        """
        raw = (quote or "").strip()
        q = norm_loose(raw)
        if len(q) < 2:
            return None
        for c, joined, spans in self._loose_clauses:
            idx = joined.find(q)
            if idx < 0:
                continue
            s, e = idx, idx + len(q)
            covered = [ln for (a, b, ln) in spans if b > s and a < e]
            if not covered:
                continue
            if self.is_docx:
                ev = self._docx_span_ev(spans, s, e, related=related, quote=raw, loose=True,
                                        text=raw if len(raw) <= 300 else covered[0].text)
                if ev is not None:
                    return ev
                continue
            r = fitz.Rect(covered[0].bbox)
            for ln in covered[1:]:
                r |= fitz.Rect(ln.bbox)
            return {
                "page": covered[0].page,
                "clause": c.label,
                "text": raw if len(raw) <= 300 else covered[0].text,
                "quote": raw,
                "bbox": [round(float(v), 1) for v in (r.x0, r.y0, r.x1, r.y1)],
                "related": bool(related),
            }
        qb = _bigrams(q)
        best, best_score = None, 0.0
        for ln, lt in self._loose_lines:
            if not lt:
                continue
            lb = _bigrams(lt)
            score = len(qb & lb) / max(len(qb), 1)
            if score > best_score:
                best, best_score = ln, score
        if best is not None and best_score >= 0.55:
            if self.is_docx and getattr(best, "para_idx", None) is not None:
                return self._docx_ev(best, related=True, quote=raw,
                                     text=raw if len(raw) <= 300 else best.text, approx=True)
            return {
                "page": best.page,
                "clause": self.clause_label_for_line(best),
                "text": raw if len(raw) <= 300 else best.text,
                "quote": raw,
                "bbox": [round(float(v), 1) for v in best.bbox],
                "related": True,
                "approx": True,
            }
        return None

    def clause_label_for_line(self, line) -> str:
        for c in self.clauses:
            if any(l is line for l in c.lines):
                return c.label
        return ""

    # ------------------------------------------------------------ 相关条款兜底锚点
    def related_anchor(self, keywords: Sequence[str]) -> Optional[dict]:
        """没有原文命中时，找与要点最相关的条款原文行作为人工核对锚点。

        裸数字/量词（30、日、%、元、天…）不作检索词：只凭数字巧合命中的原文（如
        “30mmHg”“30%”“工资/30×天数”）是弱锚点，宁可不框、只把便签挂在摘要页。
        """
        kws: List[str] = []
        for k in keywords or []:
            for v in str(k).split("|"):
                v = norm_loose(v)
                if len(v) < 2 or _NUM_ONLY_KW.fullmatch(v):
                    continue
                if v not in kws:
                    kws.append(v)
        if not kws:
            return None
        best = None
        best_key = (0, 0)
        for c in self.clauses:
            hits = []
            for i, ln in enumerate(c.lines):
                lt = norm_loose(ln.text)
                if not lt:
                    continue
                sc = sum(2 if kw in lt else 0 for kw in kws)
                if sc:
                    hits.append((sc, i, ln))
            if not hits:
                continue
            title_sc = sum(2 for kw in kws if kw in norm_loose(c.title))
            total = sum(h[0] for h in hits) + title_sc
            # 优先：命中多；其次：条款靠前
            key = (total, -c.page)
            if key > best_key:
                best_key = key
                best = (hits, c)
        if not best:
            return None
        hits, c = best
        _, _, ln = max(hits, key=lambda h: (h[0], -h[1]))
        if self.is_docx and getattr(ln, "para_idx", None) is not None:
            return self._docx_ev(ln, related=True)
        return {
            "page": ln.page,
            "clause": c.label,
            "text": ln.text,
            "bbox": [round(float(v), 1) for v in ln.bbox],
            "related": True,
        }


# --------------------------------------------------------------------- 检索
def _auto_keywords(cp: dict) -> List[str]:
    text = f"{cp.get('title', '')} {cp.get('category', '')}"
    parts = re.split(r"[是否的与和及或、，。；：\s/（）()]+", text)
    out = []
    for p in parts:
        p = p.strip()
        if len(p) >= 2 and p not in _AUTO_STOP and p not in out:
            out.append(p)
        elif len(p) > 4:
            # 长短语再拆成 2 字切片，避免整句匹配不到任何条款
            for i in range(0, len(p) - 1, 2):
                g = p[i:i + 2]
                if g not in _AUTO_STOP and g not in out:
                    out.append(g)
    return out[:10]


def _clause_excerpt(text: str, kws: List[str], budget: int) -> str:
    """超长条款只节选与检索词相关的窗口（首/中/末出现处），避免单条巨型条款挤爆上下文。"""
    text = (text or "").strip()
    if len(text) <= budget:
        return text
    win = max(180, min(360, budget // 3))
    pos: List[int] = []
    for kw in kws:
        raw = kw.strip()
        if len(raw) < 2:
            continue
        occ = [m.start() for m in re.finditer(re.escape(raw), text)]
        if occ:
            pos.extend([occ[0], occ[len(occ) // 2], occ[-1]])
    if not pos:
        return text[:budget] + "……"
    pos.sort()
    spans: List[List[int]] = []
    for p in pos:
        a, b = max(0, p - win // 2), min(len(text), p + win // 2)
        if spans and a <= spans[-1][1] + 20:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    out, used = [], 0
    for a, b in spans:
        seg = text[a:b].replace("\n", " ")
        if used + len(seg) > budget:
            seg = seg[: max(0, budget - used)]
        if not seg:
            break
        out.append(("……" if a > 0 else "") + seg + ("……" if b < len(text) else ""))
        used += len(seg)
        if used >= budget:
            break
    return "".join(out) if out else text[:budget] + "……"


def _retrieve_clauses(ctx: Context, keywords: List[str], max_clauses: int = 25,
                      max_chars: int = 12000, *, prompt_overhead: int = 0) -> Tuple[str, List[Clause]]:
    # T3：长文档走条款索引 + Top-K 路由 + prompt 预算裁剪；低于阈值保持原逻辑逐字不变
    if getattr(ctx, "use_batch", False) and getattr(ctx, "clause_index", None) is not None:
        eff = ctx.single_context_chars(max_chars, prompt_overhead)
        context, picked, st = batch_mod.build_context(
            ctx.clauses, keywords, index=ctx.clause_index, cfg=ctx.batch_cfg,
            max_clauses=max_clauses, max_chars=eff,
        )
        ctx.batch_retrievals += 1
        if st.get("truncated"):
            ctx.batch_truncated += 1
        try:
            ctx.last_retrieval_partial = bool(st.get("truncated")) or (len(picked) < len(ctx.clauses))
        except Exception:
            ctx.last_retrieval_partial = True
        return context, picked
    norm_kws = []
    for k in (keywords or []):
        nk = norm(k)
        if nk and nk not in norm_kws:
            norm_kws.append(nk)
    scored = []
    for i, c in enumerate(ctx.clauses):
        t = norm(c.text) + norm(c.title)
        score = sum(2 if k in norm(c.title) else (1 if k in t else 0) for k in norm_kws)
        if score:
            scored.append((score, -i, c))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    picked = [c for _, _, c in scored[:max_clauses]]
    if not picked:
        picked = ctx.clauses[:max_clauses]
    # 单条节选预算：按实际入选条款数摊分，保证上下文里有多条条款而非一条巨型条款
    n_budget = max(4, min(len(picked), 14))
    per = int(max(520, min(1800, max_chars // n_budget)))
    buf, used = [], 0
    for c in picked:
        excerpt = _clause_excerpt(c.text, keywords or [], per)
        loc = f"第{c.page}页" if c.page else c.loc
        block = f"〔{c.label}{'｜' + loc if loc else ''}〕\n{excerpt.strip()}"
        if used + len(block) > max_chars:
            if buf:
                continue  # 放不下就跳过，继续尝试更短的条款
            block = block[:max_chars]
        buf.append(block)
        used += len(block) + 1
        if used >= max_chars * 0.97:
            break
    return "\n\n".join(buf), picked


def _evidence_from_quotes(ctx: Context, quotes: List[str], related: bool = False) -> List[dict]:
    ev = []
    for q in quotes or []:
        q = (q or "").strip()
        if len(q) < 4:
            continue
        a = ctx.anchor_quote(q, related=related)
        if a:
            ev.append(a)
    return ev


# --------------------------------------------------------------------- 判定入口
def _anchor_keywords(cp: dict) -> List[str]:
    params = cp.get("params") or {}
    out: List[str] = []
    for key in ("locate", "keywords", "phrases", "retrieve"):
        v = params.get(key)
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, (list, tuple)):
            out.extend(str(x) for x in v)
    for key in ("a", "b"):
        v = params.get(key)
        if isinstance(v, (list, tuple)):
            out.extend(str(x) for x in v)
    # 相关条款兜底关键词（未检出必要内容时，用这些语义近邻词定位最相关条款作为人工核对锚点）
    rk = params.get("related_keywords")
    if isinstance(rk, str):
        out.append(rk)
    elif isinstance(rk, (list, tuple)):
        out.extend(str(x) for x in rk)
    out.extend(_auto_keywords(cp))
    return out


def _has_bbox(f: Finding) -> bool:
    """是否已有可回到原文的锚点（PDF：bbox；DOCX：para_idx）。见 core.anchor.is_anchored。"""
    return any(is_anchored(e) for e in (f.evidence or []))


def _has_direct(f: Finding) -> bool:
    return any(is_anchored(e) and not e.get("related") for e in (f.evidence or []))


def evaluate(cp: dict, ctx: Context) -> Finding:
    f = Finding(
        cid=cp.get("id", ""),
        title=cp.get("title", ""),
        level=cp.get("level", "提示"),
        category=cp.get("category", ""),
        status=ST_REVIEW,
        method=cp.get("method", ""),
        pack=cp.get("_pack", ""),
        requirement=(cp.get("requirement") or "").strip(),
        suggestion=(cp.get("suggestion") or "").strip(),
        basis=cp.get("_basis", []),
    )
    params = cp.get("params") or {}
    method = f.method

    # 适用性：按要点 applies_to 与合同/产品类型标签过滤（如分红年金不查万能/投连要点、
    # 责任险不查财产险专属要点、非借款合同不查借款要点）
    ok, why = _checkpoint_applicability(cp, ctx)
    if not ok:
        f.status = ST_NA
        f.detail = why
        f.confidence = 0.95
        return f

    # AI 选包阶段判定“产品形态/险种不适用”的要点：不计入问题项，原因随意见书/台账保留
    if f.cid in ctx.skip_map:
        f.status = ST_NA
        f.detail = f"AI 判定该要点不适用于本合同：{ctx.skip_map[f.cid]}"
        f.confidence = 0.6
        f.anchor_kind = ""
        f.llm_assisted = True
        return f

    skip_if = cp.get("skip_if") or []
    for s in skip_if:
        if norm(s) and norm(s) in ctx.full:
            f.status = ST_NA
            f.detail = f"本文件出现“{s}”，该要点在本产品形态下不适用。"
            f.confidence = 1.0
            return f

    # 条款未出现某类责任时判定不适用（如仅报销医疗费、无伤残给付责任的意外医疗险）
    skip_absent = params.get("skip_if_absent") or []
    if skip_absent:
        if not any(ctx.positive(s) for s in skip_absent):
            f.status = ST_NA
            f.detail = f"条款未出现“{'、'.join(skip_absent[:3])}”相关表述，该要点在本产品形态下不适用。"
            f.confidence = 0.9
            return f

    # 按条款表述判定是否适用（如一年期短期健康险不适用长期险 15 天犹豫期规则）
    skip_re = params.get("skip_if_regex") or []
    unless_re = params.get("skip_if_regex_unless") or []
    if skip_re:
        try:
            hit_skip = any(re.search(p, ctx.full) for p in skip_re)
            hit_unless = any(re.search(p, ctx.full) for p in unless_re)
        except re.error:
            hit_skip = hit_unless = False
        if hit_skip and not hit_unless:
            f.status = ST_NA
            f.detail = params.get("skip_detail") or "按条款表述判定为短期产品（非保证续保），不适用长期险的该项要求。"
            f.confidence = 0.9
            return f

    try:
        if method == "numeric":
            _eval_numeric(cp, params, ctx, f)
        elif method == "keyword_absent":
            _eval_keyword_absent(cp, params, ctx, f)
        elif method == "keyword_present":
            _eval_keyword_present(cp, params, ctx, f)
        elif method == "highlight":
            _eval_highlight(cp, params, ctx, f)
        elif method == "pair_conflict":
            _eval_pair_conflict(cp, params, ctx, f)
        elif method == "pattern_flag":
            _eval_pattern_flag(cp, params, ctx, f)
        elif method == "definition_scan":
            _eval_definition_scan(cp, params, ctx, f)
        elif method == "statute_limitation":
            _eval_statute_limitation(cp, params, ctx, f)
        elif method == "llm":
            _eval_llm(cp, params, ctx, f)
        else:
            f.status = ST_REVIEW
            f.detail = f"未实现的审查方法：{method}"
            f.confidence = 0.0
    except Exception as exc:  # 单条要点异常不影响整体
        f.status = ST_REVIEW
        f.detail = f"审查执行异常：{type(exc).__name__}: {exc}"
        f.confidence = 0.0

    # 新旧规时点：条款备案/版本年度早于现行规则生效年度 → 不合规降为需人工确认并说明
    _ry_raw = params.get("rule_effective_year")
    if f.status == ST_FAIL and _ry_raw and getattr(ctx, "clause_year", None):
        try:
            _ry = int(_ry_raw)
        except (TypeError, ValueError):
            _ry = 0
        if _ry and max(ctx.clause_year) < _ry:
            f.status = ST_REVIEW
            f.confidence = 0.45
            _rname = str(params.get("rule_name") or "").strip()
            f.detail = (f.detail.rstrip() + f"（时点提示：条款标注年度 {max(ctx.clause_year)} 早于现行规则"
                        + (f"『{_rname}』" if _rname else "")
                        + f"生效年度 {_ry}；备案时点适用的旧规则可能为较宽口径，"
                        + "是否构成违规须按签署/备案时点适用规则人工核对，故不直接判不合规。）")
    # 材料分册门控：单一分册（领用合约/分期细则）不满足申请材料类要点的缺失判定条件
    if f.status == ST_MISSING:
        gated, gst, gnote = _material_gate(cp, params, ctx)
        if gated:
            orig_detail = f.detail
            f.status = gst
            f.detail = gnote + f"（原规则结论：疑似缺失——{orig_detail[:160]}）"
            f.confidence = 0.45
            f.scope_gated = "material"
            if gst in (ST_PASS, ST_NA):
                f.evidence = []
                f.anchor_kind = ""

    # 需人工确认 / 疑似缺失 / 无锚点：用关键词检索找最相关条款先占位（模型复核随后替换）
    if f.status in (ST_FAIL, ST_MISSING, ST_REVIEW) and not _has_bbox(f):
        ev = ctx.related_anchor(_anchor_keywords(cp))
        if ev:
            f.evidence = [ev]
            f.anchor_kind = "related"
    return f


# --------------------------------------------------------------------- 各方法
def _numeric_patterns(params: dict) -> List[str]:
    pats: List[str] = []
    for key in ("pattern", "pattern_alt", "pattern_alt2"):
        if params.get(key):
            pats.append(params[key])
    for p in params.get("patterns") or []:
        if p and p not in pats:
            pats.append(p)
    return pats


def _match_units(ctx: Context):
    """(条款内按行拼接的规范化文本, 行列表)。跨行句式（数字在前、'为等待期'在后）也能匹配。"""
    seen = set()
    for c in ctx.clauses:
        ls = [l for l in c.lines if l.text.strip()]
        if not ls:
            continue
        for l in ls:
            seen.add(id(l))
        yield "".join(norm(l.text) for l in ls), ls
    rest = [l for l in ctx.lines if id(l) not in seen and l.text.strip()]
    if rest:
        yield "".join(norm(l.text) for l in rest), rest


def _line_at(lines: Sequence, pos: int):
    acc = 0
    for l in lines:
        n = len(norm(l.text))
        if pos < acc + n:
            return l
        acc += n
    return lines[-1] if lines else None


def _eval_numeric(cp, params, ctx: Context, f: Finding):
    pats = _numeric_patterns(params)
    op = params.get("op", "le")
    limit = float(params.get("limit", 0))
    unit = params.get("unit", "")
    units = list(_match_units(ctx))
    found = []
    for pat_src in pats:
        if not pat_src:
            continue
        pat = re.compile(pat_src, re.IGNORECASE)
        for unit_text, ls in units:
            shadow, omap = _numeric_shadow(unit_text)
            for m in pat.finditer(shadow):
                val = None
                for g in m.groups():
                    val = _to_number(str(g)) if g else None
                    if val is not None:
                        break
                if val is None:
                    continue
                if not omap:
                    continue
                o_start = omap[m.start()]
                o_end = omap[min(m.end() - 1, len(omap) - 1)] + 1
                quote = unit_text[o_start:o_end] or m.group(0)
                ln = _line_at(ls, o_start)
                if ln is not None:
                    found.append((ln, val, quote))
        if found:
            break
    if not found:
        # 口径治理：法定默认不重述（未约定即适用法定→通过）；无该项约定（如不设等待期）→通过；
        # 条款提及但未检出明确数值→需人工确认，不再直接判“疑似缺失”。
        absent_kws = [str(x) for x in (params.get("absent_keywords") or []) if str(x).strip()]
        absent_st = str(params.get("absent_status") or "").strip()
        if absent_kws:
            hit_kw = any(ctx.positive(k) or norm(k) in ctx.full for k in absent_kws)
            if not hit_kw:
                st = absent_st if absent_st in (ST_PASS, ST_REVIEW, ST_NA, ST_MISSING) else ST_PASS
                f.status = st
                f.detail = params.get("absent_detail") or "条款未约定该事项（含不设该期限等更有利安排），不构成违规。"
                f.confidence = 0.8 if st == ST_PASS else 0.55
                return
            f.status = ST_REVIEW
            f.detail = params.get("unparsed_detail") or (
                "条款提及该事项但未检出明确数值/天数，请人工确认其具体约定及是否满足法定上限。")
            f.confidence = 0.5
            return
        if absent_st == ST_PASS:
            f.status = ST_PASS
            f.detail = params.get("absent_detail") or (
                "条款未另行约定该事项，适用法定规则（未约定不构成对投保人不利，不计为疑似缺失）。")
            f.confidence = 0.78
            return
        f.status = ST_MISSING
        f.detail = "全文未检出该要点所需的明确数值约定，请人工确认是否以其他表述方式约定（如按年、按月折算计）。"
        f.confidence = 0.55
        return

    def ok(v: float) -> bool:
        return {"le": v <= limit, "lt": v < limit, "ge": v >= limit,
                "gt": v > limit, "eq": v == limit}.get(op, True)

    bad = [(ln, v, s) for ln, v, s in found if not ok(v)]
    for ln, v, s in (bad or found)[:3]:
        f.evidence.append(ctx.line_anchor(ln))
    if bad:
        ln, v, s = bad[0]
        f.status = ST_FAIL
        f.detail = (f"条款约定为 {v:g}{unit}（原文：{s}），"
                    f"不满足『{'≤' if op == 'le' else '≥'}{limit:g}{unit}』的监管要求。")
        f.confidence = 1.0
    else:
        ln, v, s = found[0]
        f.status = ST_PASS
        f.detail = f"条款约定为 {v:g}{unit}（原文：{s}），符合要求。"
        f.confidence = 1.0
    f.anchor_kind = "direct"


def _eval_keyword_absent(cp, params, ctx: Context, f: Finding):
    phrases = params.get("phrases") or []
    hit_phrases, ev = [], []
    for p in phrases:
        if ctx.positive(p):
            hit_phrases.append(p)
            ev.extend(ctx.find_positive_lines(p, limit=1))
    if hit_phrases:
        f.status = ST_FAIL
        f.detail = "条款中出现违规表述：" + "、".join(f"“{p}”" for p in hit_phrases)
        f.evidence = ev[:3]
        f.anchor_kind = "direct"
        f.confidence = 0.95
    else:
        f.status = ST_PASS
        f.detail = ("未检出该类违规表述（已检索：" + "、".join(phrases[:4])
                    + ("等" if len(phrases) > 4 else "") + "）。")
        f.confidence = 0.9


def _keyword_found(ctx: Context, keyword: str) -> bool:
    """支持用 | 表示同义写法，如「赔付比例|给付比例」。"""
    for variant in str(keyword).split("|"):
        if ctx.positive(variant.strip()):
            return True
    return False


def _eval_keyword_present(cp, params, ctx: Context, f: Finding):
    keywords = params.get("keywords") or []
    mode = params.get("mode", "any")
    present = [k for k in keywords if _keyword_found(ctx, k)]
    missing = [k for k in keywords if k not in present]
    satisfied = (len(present) == len(keywords)) if mode == "all" else bool(present)
    hit_status = str(params.get("hit_status") or "").strip()
    if satisfied and hit_status in (ST_REVIEW, ST_FAIL, ST_NA):
        # 命中即转人工复核/提示（如“凭密码交易视为本人”等需结合场景判断的表述）
        f.status = hit_status
        f.detail = str(params.get("hit_detail") or params.get("missing_detail") or "") or (
            "命中需人工核对的表述：" + "、".join(present) + "。")
        for k in present[:2]:
            for variant in str(k).split("|"):
                hits = ctx.find_positive_lines(variant.strip(), limit=1)
                if hits:
                    f.evidence.extend(hits)
                    break
        if f.evidence:
            f.anchor_kind = "related" if hit_status == ST_REVIEW else "direct"
        f.confidence = 0.6
        return
    if satisfied:
        f.status = ST_PASS
        f.detail = "已覆盖：" + "、".join(present) + "。"
        for k in present[:2]:
            for variant in str(k).split("|"):
                hits = ctx.find_positive_lines(variant.strip(), limit=1)
                if hits:
                    f.evidence.extend(hits)
                    break
        f.anchor_kind = "direct" if f.evidence else ""
        f.confidence = 0.9
    else:
        # 未命中时可声明为“通过（适用法定默认）”或“需人工确认”（如条款正文通常不含的投保人声明）
        want = str(params.get("missing_status") or "").strip()
        if want == ST_PASS:
            f.status = ST_PASS
            f.detail = str(params.get("missing_detail") or params.get("missing_note") or "") or (
                "条款未重复约定该事项，适用法定规则，不计为条款缺失。")
            f.confidence = 0.78
            f.anchor_kind = ""
            return
        f.status = want if want in (ST_MISSING, ST_REVIEW, ST_NA) else ST_MISSING
        base = ("未检出必要内容：" + "、".join(missing) + "。") if f.status == ST_MISSING else (
            "条款正文未检出：" + "、".join(missing) + "。")
        note = str(params.get("missing_detail") or params.get("missing_note") or "").strip()
        f.detail = base + ((" " + note) if note else "")
        f.confidence = 0.6 if f.status == ST_REVIEW else 0.7


def _body_baseline(lines) -> Tuple[Optional[str], Optional[float]]:
    """正文基线字体（按字符数最多的字体）与中位字号，用于判断免责条款排版是否与正文有区别。"""
    font_chars: Dict[str, int] = {}
    sizes: List[float] = []
    for l in lines:
        if l.is_toc:
            continue
        n = len(norm(l.text))
        if n < 10:
            continue
        if getattr(l, "font", None):
            font_chars[l.font] = font_chars.get(l.font, 0) + n
        if l.size:
            sizes.append(float(l.size))
    base_font = max(font_chars.items(), key=lambda kv: kv[1])[0] if font_chars else None
    base_size = None
    if sizes:
        sizes.sort()
        base_size = sizes[len(sizes) // 2]
    return base_font, base_size


def _eval_highlight(cp, params, ctx: Context, f: Finding):
    from .clause import RE_ARTICLE, RE_CHAPTER

    keywords = params.get("keywords") or []
    window = int(params.get("window", 60))
    min_ratio = float(params.get("min_bold_ratio", 0.5))
    strict = bool(params.get("strict", False))
    kws = [norm(k) for k in keywords if norm(k)]
    strong = [k for k in kws if "责任免除" in k or "除外责任" in k]
    lines = ctx.lines

    def head_score(t: str) -> int:
        n = norm(t)
        if not n or len(n) > 44:
            return 0
        core = re.sub(r"^第[一二三四五六七八九十百零〇\d]{1,4}[章节条]", "", n)
        bare = re.sub(r"^\d{1,2}(?:\.\d{1,2}){0,2}", "", core)
        for k in (strong or kws):
            if bare.startswith(k):
                return 3
        for k in kws:
            if n.startswith(k):
                return 2
            if k in n and len(n) <= 30 and not n.endswith("。"):
                return 1
        return 0

    idx, best = None, 0
    for i, ln in enumerate(lines):
        sc = head_score(ln.text)
        if sc > best:
            idx, best = i, sc
            if sc == 3:
                break
    kw_label = "/".join(kws[:2]) if kws else "责任免除/除外责任"
    if idx is None:
        # 信用卡合约等常无独立“责任免除”章节，而以“除外/不承担责任”等散见表述出现：
        # 不直接判“疑似缺失”，转为人工核对是否已作显著提示。（等待期等其他 highlight 要点同理）
        inline_hits = []
        inline_kws = []
        for l in lines:
            n = norm(l.text)
            for k in kws:
                if k and k in n and k not in inline_kws:
                    inline_kws.append(k)
                    if l not in inline_hits:
                        inline_hits.append(l)
        if inline_hits:
            f.status = ST_REVIEW
            f.detail = (f"未找到“{kw_label}”独立章节/条款标题，但正文存在相关表述（"
                        + "、".join(f"“{k}”" for k in inline_kws[:3])
                        + "）；是否已以显著方式提示需人工核对。")
            f.confidence = 0.3
            f.evidence = [ctx.line_anchor(inline_hits[0])]
            f.anchor_kind = "direct"
            return
        _mst = str(params.get("missing_status") or ST_MISSING).strip()
        if _mst not in (ST_MISSING, ST_REVIEW, ST_NA, ST_PASS):
            _mst = ST_MISSING
        f.status = _mst
        f.detail = str(params.get("missing_detail") or f"未找到“{kw_label}”章节标题，条款结构可能不完整，请人工确认。")
        f.confidence = 0.6
        return

    head_txt = norm(lines[idx].text)
    is_chapter = bool(RE_CHAPTER.match(head_txt))
    depth = 0
    nm = re.match(r"^(\d{1,2}(?:\.\d{1,2})+)", head_txt)
    if nm:
        depth = nm.group(1).count(".") + 1
    elif idx > 0:
        pm = re.fullmatch(r"\d{1,2}(?:\.\d{1,2})+", norm(lines[idx - 1].text))
        if pm:
            depth = pm.group(0).count(".") + 1

    end = min(len(lines), idx + window)
    for j in range(idx + 1, end):
        t = norm(lines[j].text)
        if RE_ARTICLE.match(t) and len(t) <= 40:
            end = j
            break
        if RE_CHAPTER.match(t) and len(t) <= 30:
            end = j
            break
        if depth and j > idx + 1:
            m2 = re.match(r"^(\d{1,2}(?:\.\d{1,2})+)", t)
            if m2 and m2.group(1).count(".") + 1 <= depth:
                end = j
                break

    region = lines[idx:end]
    styled = [l for l in region if l.bold is not None or l.shaded is not None]
    if not styled:
        f.status = ST_REVIEW
        f.detail = ("本文件为扫描件（OCR 结果不含字体/底纹信息），无法自动判断免责条款是否显著提示，"
                    "已转为人工确认项。建议人工核对原件中“责任免除”章节是否加粗、加框、变色或加底纹。")
        f.confidence = 0.0
        f.evidence = [ctx.line_anchor(region[0])]
        f.anchor_kind = "direct"
        return

    def marked(l) -> bool:
        return bool(l.bold) or bool(l.shaded)

    title_line = region[0]
    title_marked = marked(title_line)
    body = [
        l for l in region[1:]
        if (l.bold is not None or l.shaded is not None) and len(norm(l.text)) > 8
        and not RE_ARTICLE.match(norm(l.text)) and not RE_CHAPTER.match(norm(l.text))
    ]
    # 排除字号明显更小的脚注/释义行（如平安条款末尾 9pt 的名词注释），
    # 它们不属于免责条款正文，混入分母会稀释显著标注比例。
    if title_line.size:
        body = [l for l in body if not (l.size and abs(float(l.size) - float(title_line.size)) > 1.2)]
    ratio = (sum(1 for l in body if marked(l)) / len(body)) if body else 0.0
    bold_n = sum(1 for l in body if l.bold)
    shade_n = sum(1 for l in body if l.shaded)
    highlighted = (title_marked and ratio >= min_ratio) if strict else (title_marked or ratio >= min_ratio)

    f.evidence = [ctx.line_anchor(title_line)]
    for l in [x for x in body if not marked(x)][:3]:
        f.evidence.append(ctx.line_anchor(l))
    f.anchor_kind = "direct"

    if highlighted:
        f.status = ST_PASS
        f.detail = (
            f"免责章节标题{'已' if title_marked else '未'}显著标注，正文显著标注比例 {ratio:.0%}"
            f"（加粗 {bold_n} 行、底纹 {shade_n} 行），形式上已具备“足以引起注意”的标识"
            f"（实质明确说明义务仍须人工确认并留存证据）。"
        )
        f.confidence = 0.85
        return

    # 未检出加粗/底纹时，再看字体族、字号与居中排版：
    # 司法解释二第十一条把“字体、字号、颜色等明显区别”也列为显著标志，
    # 只查加粗/底纹会把“独立字体 + 居中标题”的免责章误判为完全未提示。
    base_font, base_size = _body_baseline(ctx.lines)
    n_body = len(body)
    font_diff = [l for l in body if base_font and l.font and l.font != base_font]
    size_diff = [l for l in body if base_size and l.size and abs(float(l.size) - base_size) > 0.8]
    diff_idx = {id(l) for l in font_diff} | {id(l) for l in size_diff}
    diff_ratio = (len(diff_idx) / n_body) if n_body else 0.0
    title_font_diff = bool(base_font and title_line.font and title_line.font != base_font)
    title_size_diff = bool(base_size and title_line.size and float(title_line.size) > base_size + 0.8)
    title_centered = bool(title_line.centered)
    if diff_ratio >= 0.5 or (n_body == 0 and (title_font_diff or title_size_diff or title_centered)):
        bits: List[str] = []
        fonts = sorted({l.font for l in font_diff if l.font})
        if fonts:
            bits.append("独立字体 " + "、".join(fonts[:2]))
        sizes = sorted({float(l.size) for l in size_diff if l.size})
        if sizes:
            bits.append("字号 " + "、".join(f"{s:g}pt" for s in sizes[:2]))
        if title_centered:
            bits.append("标题居中")
        if title_font_diff and not fonts:
            bits.append("标题字体与正文不同")
        if not bits:
            bits.append("正文字体/字号与正文不同")
        f.status = ST_REVIEW
        f.detail = (
            f"免责章节未检出加粗/底纹（显著标注比例 {ratio:.0%}，阈值 {min_ratio:.0%}），"
            f"但排版与正文有明显区别（{'、'.join(bits)}；正文字体/字号基线 {base_font or '未知'}/"
            f"{f'{base_size:g}pt' if base_size else '未知'}）。按司法解释二第十一条，字体、字号、"
            "颜色等明显区别也可能构成“足以引起注意”的提示，是否达到标准需人工核对。"
        )
        f.confidence = 0.4
        return

    f.status = ST_FAIL
    f.detail = (
        f"免责章节标题与正文均未显著标注，显著标注比例仅 {ratio:.0%}（阈值 {min_ratio:.0%}，"
        "已检查加粗、底纹、字体族、字号与居中排版）。提示义务在形式上未达标，该免责条款存在被认定"
        "“不产生效力”的风险（保险法第十七条、司法解释二第十一条）。"
    )
    f.confidence = 0.88


def _eval_pair_conflict(cp, params, ctx: Context, f: Finding):
    a = [p for p in (params.get("a") or []) if ctx.positive(p)]
    b = [p for p in (params.get("b") or []) if ctx.positive(p)]
    if a and b:
        f.status = ST_FAIL
        f.detail = params.get("conflict_message") or f"同时出现互斥表述：{a[0]} / {b[0]}"
        for p in (a[:1] + b[:1]):
            f.evidence.extend(ctx.find_positive_lines(p, limit=1))
        f.anchor_kind = "direct"
        f.confidence = 0.9
    elif a:
        f.status = ST_REVIEW
        f.detail = f"出现“{a[0]}”表述，但未检出保险期间，无法判定是否属短期产品，请人工确认。"
        f.evidence = ctx.find_positive_lines(a[0], limit=1)
        f.anchor_kind = "direct" if f.evidence else ""
        f.confidence = 0.5
    else:
        f.status = ST_PASS
        f.detail = "未检出该互斥表述组合。"
        f.confidence = 0.85


def _eval_pattern_flag(cp, params, ctx: Context, f: Finding):
    """邻近共现规则：anchor 词附近 window 字内出现 flag_patterns 正则 → 命中并转人工确认/不合规。

    用于“等待期内出险 → 同时约定合同终止/仅退现金价值”这类必须同段共现才成立的判断，
    避免全篇分别出现即误命中。params：anchor[]（支持 | 同义）、flag_patterns[]、window、hit_status、hit_detail、miss_detail。
    """
    anchors = [str(x) for x in (params.get("anchor") or []) if str(x).strip()]
    pats = [str(x) for x in (params.get("flag_patterns") or []) if str(x).strip()]
    if not anchors or not pats:
        f.status = ST_REVIEW
        f.detail = "pattern_flag 缺少 anchor / flag_patterns 配置。"
        f.confidence = 0.0
        return
    window = max(20, int(params.get("window") or 220))
    hit_st = str(params.get("hit_status") or ST_REVIEW).strip()
    if hit_st not in (ST_REVIEW, ST_FAIL):
        hit_st = ST_REVIEW
    flags = []
    for p in pats:
        try:
            flags.append(re.compile(p))
        except re.error:
            continue
    full = ctx.full
    found: List[Tuple[int, int, str, str]] = []  # (norm_start, norm_end, snippet, match)
    for a in anchors:
        for av in a.split("|"):
            avn = norm(av)
            if len(avn) < 2:
                continue
            start = 0
            while True:
                i = full.find(avn, start)
                if i < 0:
                    break
                a0, a1 = max(0, i - window), min(len(full), i + len(avn) + window)
                seg = full[a0:a1]
                for rg in flags:
                    m = rg.search(seg)
                    if not m:
                        continue
                    g0, g1 = a0 + m.start(), a0 + m.end()
                    s0, s1 = min(i, g0), max(i + len(avn), g1)
                    if any(abs(s0 - x[0]) < 160 and abs(s1 - x[1]) < 160 for x in found):
                        continue
                    lo = max(a0, min(i, g0) - 30)
                    hi = min(a1, max(i + len(avn), g1) + 30)
                    found.append((s0, s1, full[lo:hi], m.group(0)))
                    break
                start = i + max(1, len(avn))
                if len(found) >= 6:
                    break
            if len(found) >= 6:
                break
        if len(found) >= 6:
            break
    if not found:
        f.status = ST_PASS
        f.detail = str(params.get("miss_detail") or "未检出该共现条款组合。")
        f.confidence = 0.75
        return
    ev = []
    for s0, s1, _snip, _mt in found[:3]:
        e = ctx.range_anchor(s0, s1, related=(hit_st == ST_REVIEW), max_chars=280)
        if e:
            ev.append(e)
    f.status = hit_st
    f.detail = str(params.get("hit_detail") or "检出需人工核对的共现约定，请结合具体情形判断。") + (
        "（命中原文：" + "；".join(f"“…{x[2].strip()[:70]}…”" for x in found[:2]) + "）")
    f.evidence = ev[:3]
    f.anchor_kind = "related" if hit_st == ST_REVIEW else "direct"
    f.confidence = 0.55 if hit_st == ST_REVIEW else 0.75


_DEF_MARKER_RE = re.compile(r"须(?:满足|同时符合)下列(?:全部|至少一项|至少两项|一项|两项)?条件")
_DEF_STRONG_RE = re.compile(r"ICD[-\s]?10|世界卫生组织[^。；]{0,30}分类|疾病和有关健康问题的国际统计分类")
_DEF_TIME_RE = re.compile(r"(?:持续|至少|满|达)\s*(?:至少)?\s*(?:180|90)\s*天")
_DEF_TIME_STRICT_RE = re.compile(r"持续至少\s*(?:180|90)\s*天")
_DEF_ATLEAST_RE = re.compile(r"至少一项|至少两项")
_DEF_HOSP_RE = re.compile(r"本公司认可的(?:医院|医疗机构)|本公司认可医院")
_DEF_NEG_RE = re.compile(r"不在保障范围内")
_DEF_CONGENITAL_RE = re.compile(r"先天性畸形|染色体异常|遗传性疾病")


def _eval_definition_scan(cp, params, ctx: Context, f: Finding):
    """重疾/疾病定义限定条件扫描：找出定义中可能实质缩小保障范围的附加条件并检查显著标识。

    扫描口径（可被 params 覆盖）：
      - “须满足下列(全部/至少一项)条件”类限定 + 期限（持续至少 180/90 天）/认可医院/不在保障范围 等；
      - ICD-10、世界卫生组织分类、国际统计分类 等外部分类标准 + 先天/遗传类定义。
    命中不直接判违规：返回“需人工确认”，并给出限定片段、加粗/底纹占比与依据。
    """
    try:
        marker = re.compile(str(params.get("marker_regex") or _DEF_MARKER_RE.pattern))
    except re.error:
        marker = _DEF_MARKER_RE
    try:
        strong = re.compile(str(params.get("strong_regex") or _DEF_STRONG_RE.pattern))
    except re.error:
        strong = _DEF_STRONG_RE
    full = ctx.full
    if len(full) < 60:
        f.status = ST_REVIEW
        f.detail = "文本过短，无法扫描疾病定义。"
        f.confidence = 0.3
        return
    positions: List[int] = [m.start() for m in marker.finditer(full)]
    positions += [m.start() for m in strong.finditer(full)]
    scored: List[Tuple[int, int]] = []
    for p in positions:
        a0, a1 = max(0, p - 280), min(len(full), p + 340)
        seg = full[a0:a1]
        sc = 0
        if marker.search(seg):
            sc += 2
        if _DEF_ATLEAST_RE.search(seg):
            sc += 1
        # ICD-10/WHO 分类本身是 2020 规范恶性肿瘤等标准定义的通行写法，仅在先天/遗传类语境下作为缩小保障的强信号
        if strong.search(seg) and _DEF_CONGENITAL_RE.search(seg):
            sc += 4
        if _DEF_TIME_STRICT_RE.search(seg):
            sc += 2
        elif _DEF_TIME_RE.search(seg):
            sc += 1
        if _DEF_HOSP_RE.search(seg):
            sc += 1
        if _DEF_NEG_RE.search(seg):
            sc += 1
        if _DEF_CONGENITAL_RE.search(seg):
            sc += 1
        if re.search(r"出生时就具有|依照.{0,24}确定", seg):
            sc += 1
        if sc >= 3:
            scored.append((sc, p))
    if not scored:
        f.status = ST_PASS
        f.detail = "未检出带附加限定条件的疾病定义（如“须满足下列至少一项条件”+期限/认可医院、ICD-10 分类等）。"
        f.confidence = 0.72
        return
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen: List[Tuple[int, int]] = []
    for sc, p in scored:
        if all(abs(p - q) > 360 for _, q in chosen):
            chosen.append((sc, p))
    best_score, best_p = chosen[0]
    s0, s1 = max(0, best_p - 280), min(len(full), best_p + 340)
    cov = [(a, b, ln) for (a, b, ln) in ctx._full_spans if b > s0 and a < s1]
    known = [ln for _, _, ln in cov if getattr(ln, "bold", None) is not None]
    tot = sum(len(norm(ln.text)) for ln in known)
    bch = sum(len(norm(ln.text)) for ln in known if getattr(ln, "bold", None))
    ratio = (bch / tot) if tot else None
    shaded = any(bool(getattr(ln, "shaded", None)) for _, _, ln in cov)
    if ratio is None:
        hl_txt = "该段无字体/加粗信息（可能为扫描件），无法判断是否显著标识"
    elif ratio >= 0.5 or shaded:
        hl_txt = f"该段加粗占比 {ratio * 100:.0f}%{'、存在底纹' if shaded else ''}，已有一定显著标识"
    else:
        hl_txt = f"该段加粗占比 {ratio * 100:.0f}%{'、无底纹' if not shaded else ''}（限定条件文字未被单独加粗突出）"
    snip = full[max(0, best_p - 90): min(len(full), best_p + 160)]
    evs: List[dict] = []
    repr_txt: List[str] = []
    for _sc, _p in chosen[:5]:
        _e = ctx.range_anchor(max(0, _p - 280), min(len(full), _p + 340), related=True, max_chars=260)
        if _e:
            evs.append(_e)
            repr_txt.append(f"第{_e['page']}页「{(_e.get('text') or '')[:50]}…」")
    f.status = ST_REVIEW
    f.evidence = evs[:3]
    f.anchor_kind = "related" if evs else ""
    f.detail = (
        f"疾病定义扫描：共检出 {len(chosen)} 处带附加限定条件的病种释义（最高分 {best_score}，"
        f"如“须满足下列…条件”+期限/认可医院、ICD-10/WHO 分类等），可能实质缩小保障范围而属免除或减轻保险人责任的条款；"
        f"最典型片段：“{snip}…”。代表候选（按评分列出前 {min(5, len(chosen))} 处）：" + "；".join(repr_txt) + f"。{hl_txt}。"
        f"请人工对照《重大疾病保险的疾病定义使用规范（2020年修订版）》通行定义与投保提示/说明留痕，"
        f"判断该限定是否超出通行标准、是否已显著提示并明确说明。"
    )
    f.confidence = 0.55 if (ratio is None or ratio < 0.5) else 0.45


def _eval_statute_limitation(cp, params, ctx: Context, f: Finding):
    """保险金请求权诉讼时效的规则化判定（《保险法》第二十六条）——替代原 LLM 自由定级。

    口径：人寿保险（doc_tags 含“寿险”等）5 年；人寿保险以外的其他保险 2 年；均自知道或应当知道
    保险事故发生之日起算。约定 2 年且属人寿保险 → 不合规；其余（未约定 / 约定 5 年 / 非人寿保险约定 2 年）→ 通过。
    """
    def _pats(key: str):
        out = []
        for p in (params.get(key) or []):
            try:
                out.append(re.compile(str(p)))
            except re.error:
                continue
        return out

    full = ctx.full
    m2 = None
    for rg in _pats("two_year_patterns"):
        m2 = rg.search(full)
        if m2:
            break
    m5 = None
    for rg in _pats("five_year_patterns"):
        m5 = rg.search(full)
        if m5:
            break
    tags = set(getattr(ctx, "doc_tags", None) or set())
    life_tags = set(str(x) for x in (params.get("life_tags") or ["寿险"]))
    is_life = bool(tags & life_tags)

    def _hit_ev(m):
        if not m:
            return []
        ev = ctx.anchor_quote(m.group(0), related=True)
        return [ev] if ev else []

    if m5 and not m2:
        f.status = ST_PASS
        f.detail = "条款约定保险金请求权诉讼时效为五年，符合《保险法》第二十六条关于人寿保险五年时效的规定。"
        f.evidence = _hit_ev(m5)
        f.anchor_kind = "direct" if f.evidence else ""
        f.confidence = 0.8
        return
    if not m2 and not m5:
        f.status = ST_PASS
        f.detail = ("条款未另行约定保险金请求权诉讼时效；依《保险法》第二十六条适用法定时效（人寿保险五年、"
                    "其他保险二年，自知道或者应当知道保险事故发生之日起计算），未约定不构成对投保人不利。")
        f.confidence = 0.75
        return

    ev = _hit_ev(m2)
    if is_life:
        f.status = ST_FAIL
        f.detail = ("条款约定保险金请求权诉讼时效为二年，但本产品属人寿保险（" + "、".join(sorted(tags & life_tags))
                    + "）；《保险法》第二十六条规定人寿保险的诉讼时效为五年，该约定短于法定时效，可能被认定无效。")
        f.confidence = 0.8
    elif tags:
        f.status = ST_PASS
        f.detail = ("条款约定保险金请求权诉讼时效为二年；本产品识别为「" + "、".join(sorted(tags))
                    + "」，适用《保险法》第二十六条“人寿保险以外的其他保险”二年时效，合规。"
                    "（若该合同含身故给付等被认定为包含人寿保险责任，时效为五年，请结合险种备案口径核对）")
        f.confidence = 0.72
    else:
        f.status = ST_PASS
        f.detail = ("条款约定保险金请求权诉讼时效为二年，与《保险法》第二十六条“人寿保险以外的其他保险”二年时效一致；"
                    "未能自动识别险种（本文件为附加险/条款片段），如属人寿保险则应为五年，请人工核对险种后再定。")
        f.confidence = 0.6
    f.evidence = ev
    f.anchor_kind = "direct" if ev else ""


def _eval_llm(cp, params, ctx: Context, f: Finding):
    if not (ctx.use_llm and ctx.llm and ctx.llm.enabled):
        f.status = ST_REVIEW
        f.detail = "该要点需语义判定，当前未启用大模型，已转为人工确认项（批注版会标出最相关条款）。"
        f.confidence = 0.0
        return
    kws = params.get("retrieve") or _auto_keywords(cp)
    context, _picked = _retrieve_clauses(ctx, kws, int(params.get("max_clauses", 25)), 12000,
                                         prompt_overhead=2600)
    if getattr(ctx, "last_retrieval_partial", False):
        f.retrieval_partial = True
    if not context:
        f.status = ST_REVIEW
        f.detail = "未检索到相关条款，请人工确认。"
        return
    result = ctx.llm.judge(cp, context, ctx.doc.filename)
    if not isinstance(result, dict):
        f.status = ST_REVIEW
        if ctx.llm.last_error == "模型引文未通过原文回验":
            f.llm_quote_unverified = True
            _rej = getattr(ctx.llm, "last_rejected", None) or {}
            _rv = str(_rej.get("verdict") or "").strip()
            _rr = str(_rej.get("reason") or "").strip()
            f.detail = ("大模型返回的引文未能逐字定位（已自动重试 1 次），无法自动采信，已转为人工确认。"
                        + (f"模型参考结论：{_rv}" if _rv else "")
                        + (f"｜{_rr[:180]}" if _rr else ""))
        else:
            f.detail = f"大模型调用失败或返回格式异常（{ctx.llm.last_error or '未知错误'}），已转为人工确认。"
        f.evidence = []  # 让后续关键词锚点兜底生效
        f.confidence = 0.0
        return
    f.llm_assisted = True
    verdict = str(result.get("verdict", "")).strip()
    f.detail = str(result.get("reason", "")).strip()
    ai_sug = str(result.get("suggestion", "")).strip()

    if verdict.startswith("不合规"):
        if f.level == "红线":
            # 红线风险不得由大模型单独定级：先降为“需人工确认”（仍保留红线等级与引文/依据），人工确认后方可计红线不合规
            f.status = ST_REVIEW
            f.confidence = 0.55
            f.llm_red_pending = True
            f.detail = ("【红线风险·AI 初判，需人工确认】" + f.detail +
                        "（红线等级须人工复核并确认引文/依据后方可计入“红线不合规”；AI 不得单独定红线不合规。）")
        elif f.cid in _LLM_REVIEW_ONLY_CIDS:
            # 过报敏感要点：LLM 判不合规不直接生效，转需人工确认并保留引文
            f.status = ST_REVIEW
            f.confidence = 0.5
            f.llm_suppressed = True
            f.detail = ("【AI 初判不合规·过报敏感要点，按口径转需人工确认】" + f.detail +
                        "（该要点属语义判断易过报类型，须人工核对具体不合理要件与提示说明留痕，不直接判不合规。）")
        else:
            f.status = ST_FAIL
            f.confidence = 0.78
    elif verdict.startswith("合规"):
        f.status = ST_PASS
        f.confidence = 0.72
    else:
        f.status = ST_REVIEW
        f.confidence = 0.45

    # 模型引文 → 原文坐标框（需人工确认项标为 related：最相关条款供核对）
    ev = _evidence_from_quotes(ctx, result.get("evidence") or [], related=(f.status == ST_REVIEW))
    if ev:
        f.evidence = ev[:4]
        f.anchor_kind = "related" if f.status == ST_REVIEW else "direct"
    if ai_sug:
        f.suggestion = (f.suggestion + " ｜ 模型补充：" + ai_sug).strip(" ｜")
    if f.status == ST_FAIL and not ev:
        # 无原文锚点的结论不可直接作为不合规意见输出
        f.status = ST_REVIEW
        f.detail += "（模型未能给出可定位的原文锚点，已降级为人工确认）"
        f.anchor_kind = ""
    if getattr(f, "retrieval_partial", False):
        f.detail = f.detail.rstrip() + "（长文档分批检索：本条结论基于检索到的条款片段，可能未覆盖全文，请以原件核对。）"


# --------------------------------------------------------------------- 大模型后处理
def _llm_post(ctx: Context, kind: str, cp: dict, f: Finding) -> None:
    """规则缺失项的模型复核 + 无锚点项的相关条款定位（在并发线程中执行）。"""
    params = cp.get("params") or {}
    kws = params.get("retrieve") or _anchor_keywords(cp)
    context, _ = _retrieve_clauses(ctx, kws, 16, 9000, prompt_overhead=2400)
    if not context:
        return
    if kind == "recheck":
        want_value = (cp.get("method") == "numeric")
        res = ctx.llm.recheck(cp, context, ctx.doc.filename, missing_desc=f.detail, want_value=want_value)
        if not isinstance(res, dict):
            return
        quote = str(res.get("quote") or "").strip()
        ev = ctx.anchor_quote(quote, related=True) if len(quote) >= 4 else None
        exists = res.get("exists")
        reason = str(res.get("reason") or "").strip()

        if want_value:
            val = res.get("value")
            num: Optional[float] = None
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                num = float(val)
            elif isinstance(val, str):
                num = _to_number(val)
            if num is not None and ev:
                # 回验：数值必须真实出现在模型摘录的原文里（阿拉伯或中文数字），防止模型算错/编造
                cn = _cn_numeral(num)
                nq = norm(quote) + norm(ev.get("text", ""))
                if f"{num:g}" in nq or (cn and cn in nq):
                    unit = params.get("unit", "")
                    op = params.get("op", "le")
                    limit = float(params.get("limit", 0))
                    ok = {"le": num <= limit, "lt": num < limit, "ge": num >= limit,
                          "gt": num > limit, "eq": num == limit}.get(op, True)
                    f.status = ST_PASS if ok else ST_FAIL
                    f.detail = (f"规则未直接匹配该句式，经大模型在原文定位：{quote}"
                                f"（{num:g}{unit}，{'符合' if ok else '不满足'}要求）。" + (
                                    f" {reason}" if reason else ""))
                    f.evidence = [dict(ev, related=False)]
                    f.anchor_kind = "direct"
                    f.llm_assisted = True
                    f.confidence = 0.72
                    return
            if ev:
                f.status = ST_REVIEW
                f.detail = ("规则未检出明确数值；大模型定位到相关条款但未能确认具体数值，请人工确认："
                            + (reason or "条款可能授权另行约定") + f"（原文：{quote[:120]}）")
                f.evidence = [ev]
                f.anchor_kind = "related"
                f.llm_assisted = True
                f.confidence = 0.45
            return

        # keyword_present 类：模型确认“以其他表述实际包含”
        if exists is True and ev:
            f.status = ST_REVIEW
            f.detail = ("规则未匹配到关键词，大模型在原文中找到疑似等价表述，请人工确认："
                        + (reason or "") + f"（原文：{quote[:120]}）")
            f.evidence = [ev]
            f.anchor_kind = "related"
            f.llm_assisted = True
            f.confidence = 0.5
        elif ev:
            f.evidence = [ev]
            f.anchor_kind = "related"
            f.llm_assisted = True
        elif exists is False:
            # 模型复核确认条款确未以其他表述约定：保留疑似缺失，并记录已用大模型二次核对
            f.detail = (f.detail + " 经大模型在原文中复核，未发现近义或替代表述"
                        + (f"（{reason[:60]}）" if reason else "") + "。")
            f.llm_assisted = True
            f.confidence = max(f.confidence, 0.68)
        return

    # kind == "anchor"：让模型从候选条款中挑最相关原文（含需人工确认的语义要点）
    res = ctx.llm.find_anchor(cp, context, ctx.doc.filename)
    if not isinstance(res, dict):
        return
    evs = _evidence_from_quotes(ctx, res.get("quotes") or [], related=True)
    if not evs:
        return

    def _ev_key(e: dict):
        return (e.get("page"), e.get("para_idx"), e.get("block"), e.get("char_start"),
                tuple(e.get("bbox") or ()))

    old = [e for e in (f.evidence or []) if is_anchored(e)]
    seen = {_ev_key(e) for e in evs}
    merged = evs[:3] + [e for e in old if _ev_key(e) not in seen][:2]
    f.evidence = merged
    f.anchor_kind = "related"
    f.llm_assisted = True


# --------------------------------------------------------------------- AI 复核规则结论（可选项）
_RULE_METHODS = ("numeric", "keyword_present", "keyword_absent", "highlight", "pair_conflict",
                 "pattern_flag", "definition_scan")
# 过报敏感要点：大模型判“不合规”不直接生效，按口径转“需人工确认”（须具体不合理要件+提示说明留痕）
_LLM_REVIEW_ONLY_CIDS = {"PROP-011", "GEN-010", "CI-003"}

_AI_REVIEW_SYSTEM = (
    "你是保险合同与银行合同条款合规审查的复核专家。规则引擎已给出若干“不合规/疑似缺失”的初审结论，"
    "请逐条对照【要点要求】【规则结论】【条款原文】复核该结论是否成立（是否为误报）。\n"
    "判定口径：\n"
    "1. verdict=\"维持\"：规则结论成立（条款确实违规，或确实未约定该事项）。\n"
    "2. verdict=\"误报\"：规则结论不成立。仅在下列情形改判：\n"
    "   a) 原文以其他表述、同义措辞或中文数字已经满足要求，规则只是没匹配到；\n"
    "   b) 该要点因产品形态/险种/合同性质不适用于本合同（须说明原因并在 quote 中摘录能证明产品形态的原文）；\n"
    "   c) 规则命中的对象/上下文被误读（如否定、引用、释义、与要点无关的段落）。\n"
    "3. 判“误报”时必须同时给出 suggested_status（通过 / 不适用 / 需人工确认）、quote（逐字摘自【条款原文】，"
    "不得改写、不得拼接）与 reason（不超过80字）。证据不足、无法从原文确认时一律“维持”，不要臆测。\n"
    "4. method=numeric 时：若原文已约定具体数值，请在 value 中填纯数字（如 90、15、60、30），"
    "且该数值必须出现在 quote 中；无法确认数值时 value=null（系统会按原文回验数值后重新计算是否满足要求）。\n"
    "5. method=highlight 时：仅根据文字无法确认字体/底纹/排版显著性的，一律“维持”，不得假设已加粗。\n"
    "6. method=pair_conflict 时：注意产品形态豁免（如保证续保的长期健康保险不适用“一年期产品不得保证续保”）。\n"
    "7. method=keyword_absent 时：只有上下文表明该表述是引用、否定或并非该违规含义时才可改判。\n"
    "8. 输出严格 JSON：{\"items\":[{\"cid\":\"\",\"verdict\":\"维持|误报\",\"suggested_status\":\"\","
    "\"value\":null,\"quote\":\"\",\"reason\":\"\"}]}"
)


def _ev_key(e: dict):
    return (e.get("page"), e.get("para_idx"), e.get("block"), e.get("char_start"),
            tuple(e.get("bbox") or ()))


def _merge_review_evidence(old: List[dict], ev: dict) -> List[dict]:
    """复核引文锚点置前，保留原规则证据（去重，最多 3 条）。"""
    k = _ev_key(ev)
    rest = [e for e in (old or []) if _ev_key(e) != k]
    return [ev] + rest[:2]


def _review_block(idx: int, cp: dict, f: Finding, ctx: Context, context_chars: int = 2600) -> str:
    params = cp.get("params") or {}
    facts = []
    if f.method == "numeric":
        facts.append(f"数值规则：op={params.get('op', 'le')} limit={params.get('limit')} unit={params.get('unit', '')}")
    elif f.method == "keyword_present":
        facts.append("应检出关键词：" + "、".join(str(x) for x in (params.get("keywords") or []))
                     + f"（mode={params.get('mode', 'any')}）")
    elif f.method == "keyword_absent":
        facts.append("禁止出现表述：" + "、".join(str(x) for x in (params.get("phrases") or [])))
    elif f.method == "highlight":
        facts.append("显著性规则：按加粗/底纹占比统计（统计值为 0 表示两者皆未检出，不代表字体/字号/居中排版未作区分）")
    elif f.method == "pair_conflict":
        facts.append("互斥组合 A：" + "、".join(str(x) for x in (params.get("a") or []))
                     + "；B：" + "、".join(str(x) for x in (params.get("b") or [])))
    kws = params.get("retrieve") or _anchor_keywords(cp)
    context, _ = _retrieve_clauses(ctx, kws, 10, int(context_chars))
    ev_txt = "；".join(str(e.get("text") or "")[:160] for e in (f.evidence or [])[:3] if e.get("text"))
    lines = [f"### [{idx}] {f.cid}｜{f.title}（{f.level}｜{f.method}）",
             f"标准要求：{re.sub(chr(10), ' ', cp.get('requirement') or '')[:280]}"]
    if facts:
        lines.append("；".join(facts))
    lines.append(f"规则结论：{f.status}｜{f.detail[:220]}")
    lines.append(f"规则命中/关联原文：{ev_txt or '（无）'}")
    lines.append("【条款原文节选】\n" + (context or "（未检索到相关条款）"))
    return "\n".join(lines)


def _apply_review_item(ctx: Context, cp: dict, f: Finding, it: dict) -> None:
    """校验并应用一条模型复核结果。任何校验失败都保持规则结论不变。"""
    verdict = str(it.get("verdict") or "").strip()
    if not verdict:
        return
    if "维持" in verdict or verdict.lower() in ("keep", "agree", "uphold"):
        f.ai_reviewed = True
        f.llm_assisted = True
        return
    if "误报" not in verdict and verdict.lower() not in ("overturn", "false_positive", "dismiss"):
        return
    sug_raw = str(it.get("suggested_status") or "").strip()
    sug = {"通过": ST_PASS, "不适用": ST_NA, "需人工确认": ST_REVIEW,
           "pass": ST_PASS, "na": ST_NA, "review": ST_REVIEW}.get(sug_raw, "")
    if not sug:
        sug = ST_REVIEW  # 未给出合法改判目标时，保守降级为人工确认
    quote = str(it.get("quote") or "").strip()
    reason = str(it.get("reason") or "").strip()[:160]
    if len(norm(quote)) < 4:
        return
    # 引文回验：必须能在原文中逐字（宽松口径）定位；bigram 近似召回（approx）不算逐字，视为编造
    ev = ctx.anchor_quote(quote, related=(sug == ST_REVIEW))
    if not ev or ev.get("approx"):
        return
    anchored_text = str(ev.get("text") or quote)

    # numeric：模型给出的数值必须能在原文回验，并由系统按 op/limit 重算
    extra = ""
    if f.method == "numeric" and sug == ST_PASS:
        params = cp.get("params") or {}
        val = it.get("value")
        num: Optional[float] = None
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            num = float(val)
        elif isinstance(val, str):
            num = _to_number(val)
        if num is None:
            sug = ST_REVIEW
            reason = (reason + "（模型未给出具体数值，未采信为通过）").strip()
        else:
            cn = _cn_numeral(num)
            nq = norm(quote) + norm(anchored_text)
            if f"{num:g}" not in nq and not (cn and cn in nq):
                sug = ST_REVIEW
                reason = (reason + f"（模型给出的数值 {num:g} 未在原文中出现，未采信）").strip()
            else:
                op = params.get("op", "le")
                limit = float(params.get("limit", 0))
                unit = params.get("unit", "")
                ok = {"le": num <= limit, "lt": num < limit, "ge": num >= limit,
                      "gt": num > limit, "eq": num == limit}.get(op, True)
                if not ok:
                    orig = f.detail
                    f.status = ST_FAIL
                    f.detail = (f"AI 复核：原文约定 {num:g}{unit}（原文：{quote[:120]}），"
                                f"不满足『≤{limit:g}{unit}』要求，改判不合规。原规则结论：{orig}")
                    f.confidence = 0.8
                    f.evidence = _merge_review_evidence(f.evidence, ev)
                    f.anchor_kind = "direct"
                    f.llm_assisted = True
                    f.ai_reviewed = True
                    f.ai_overturned = True
                    return
                extra = f"（原文约定 {num:g}{unit}）"

    orig_status, orig_detail = f.status, f.detail
    f.status = sug
    f.confidence = {ST_PASS: 0.75, ST_NA: 0.75, ST_REVIEW: 0.45}[sug]
    f.detail = (f"AI 复核改判为{sug}：{reason or '规则结论不适用'}{extra}（原文：{quote[:120]}）。"
                f"原规则结论（{orig_status}）：{orig_detail}")
    f.evidence = _merge_review_evidence(f.evidence, ev)
    f.anchor_kind = "related" if sug == ST_REVIEW else "direct"
    f.llm_assisted = True
    f.ai_reviewed = True
    f.ai_overturned = True


def _ai_review_rule_findings(ctx: Context, cp_by_id: Dict[str, dict], findings: List[Finding]) -> None:
    """对规则引擎判出的“不合规/疑似缺失”再做一次大模型复核（分批并发，降低规则误报）。"""
    cands = [f for f in findings
             if f.method in _RULE_METHODS and f.status in (ST_FAIL, ST_MISSING) and not f.llm_assisted]
    if not cands:
        return
    _sys_n = len(_AI_REVIEW_SYSTEM)
    _cn = ctx.review_chunk_size(_sys_n) if getattr(ctx, "use_batch", False) else 5
    chunks = [cands[i:i + _cn] for i in range(0, len(cands), _cn)]

    def work(chunk: List[Finding]) -> None:
        _per = ctx.review_block_chars(len(chunk), _sys_n) if getattr(ctx, "use_batch", False) else 2600
        blocks = [_review_block(j + 1, cp_by_id.get(f.cid) or {}, f, ctx, _per) for j, f in enumerate(chunk)]
        user = "请逐条复核以下规则初审结论，输出 JSON。\n\n" + "\n\n".join(blocks)
        try:
            if hasattr(ctx.llm, "review_findings"):
                res = ctx.llm.review_findings(_AI_REVIEW_SYSTEM, user)
            elif hasattr(ctx.llm, "_chat"):
                raw = ctx.llm._chat(_AI_REVIEW_SYSTEM, user)
                res = ctx.llm._parse_json(raw) if hasattr(ctx.llm, "_parse_json") else None
            else:
                res = None
        except Exception:
            res = None
        if not isinstance(res, dict) or not isinstance(res.get("items"), list):
            return
        by_cid = {str(it.get("cid") or "").strip(): it for it in res["items"] if isinstance(it, dict)}
        for f in chunk:
            it = by_cid.get(f.cid)
            if it:
                _apply_review_item(ctx, cp_by_id.get(f.cid) or {}, f, it)

    with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as ex:
        list(ex.map(work, chunks))


# ------------------------------------------------------------ AI 反向复核：规则判“通过”的红线/高等级要点
_PASS_RECHECK_METHODS = ("numeric", "keyword_absent", "pair_conflict")

_AI_RECHECK_PASS_SYSTEM = (
    "你是合同条款合规审查的反查助手。规则引擎初审判定若干“红线/高”风险要点“通过”，"
    "请对照【要点要求】【规则通过依据】【条款原文】判断是否存在规则漏掉的问题（漏报反查）。\n"
    "原则：宁可维持，不要臆测。只有原文存在明确、可直接逐字引用的相反证据时才判“问题”。\n"
    "1. verdict=\"问题\"：必须给出 suggested_status（不合规/疑似缺失）、quote（逐字摘自【条款原文】，"
    "不得改写、不得拼接）与 reason（不超过80字）；证据不足一律 verdict=\"维持\"。\n"
    "2. verdict=\"维持\"：未发现相反证据，规则通过结论成立。\n"
    "3. 系统只受理可机检的方法，并按下列口径复核；不满足一律不采信：\n"
    "   - numeric：请在 value 中填纯数字，且该数值必须出现在 quote 中；系统按 op/limit 重算，只有确实不满足要求才升级；\n"
    "   - keyword_absent：quote 中必须出现被禁止的表述（同义改写不算，须为原词）；\n"
    "   - pair_conflict：quote 中必须同时出现互斥组合 A、B 两方的原词。\n"
    "4. 其他方法（关键词语义、排版显著性等）不在本次反查范围，不要输出。\n"
    "5. 输出严格 JSON：{\"items\":[{\"cid\":\"\",\"verdict\":\"维持|问题\",\"suggested_status\":\"不合规|疑似缺失\","
    "\"value\":null,\"quote\":\"\",\"reason\":\"\"}]}"
)


def _phrase_positive_in(phrase: str, text: str) -> bool:
    """短语在文本中正向出现（紧邻前缀是否定词“不/无/非/未/免”时不认为是正向命中）。"""
    p, t = norm(phrase), norm(text)
    if not p or p not in t:
        return False
    idx = t.find(p)
    prefix = t[max(0, idx - 2):idx]
    return not any(prefix.endswith(neg) for neg in NEG_PREFIX)


def _apply_pass_recheck_item(ctx: Context, cp: dict, f: Finding, it: dict) -> None:
    """应用一条“通过项反查”结果：只有逐字引文回验 + 方法对应的要件校验通过才升级。"""
    verdict = str(it.get("verdict") or "").strip()
    if not verdict or ("问题" not in verdict and verdict.lower() not in ("problem", "overturn", "violation")):
        return
    params = cp.get("params") or {}
    method = f.method
    if method not in _PASS_RECHECK_METHODS:
        return
    quote = str(it.get("quote") or "").strip()
    reason = str(it.get("reason") or "").strip()[:160]
    if len(norm(quote)) < 4:
        return
    ev = ctx.anchor_quote(quote, related=False)
    if not ev or ev.get("approx"):
        return
    atext = str(ev.get("text") or quote)
    nq, na = norm(quote), norm(atext)
    if method == "numeric":
        op = params.get("op", "le")
        limit = float(params.get("limit", 0))
        unit = params.get("unit", "")
        val = it.get("value")
        num: Optional[float] = None
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            num = float(val)
        elif isinstance(val, str):
            num = _to_number(val)
        if num is None:
            return
        cn = _cn_numeral(num)
        if f"{num:g}" not in nq + na and not (cn and cn in nq + na):
            return
        ok = {"le": num <= limit, "lt": num < limit, "ge": num >= limit,
              "gt": num > limit, "eq": num == limit}.get(op, True)
        if ok:
            return
        detail = (f"原文约定 {num:g}{unit}（原文：{quote[:120]}），不满足『{op} {limit:g}{unit}』要求；"
                  f"{reason or '规则通过结论不成立'}")
    elif method == "keyword_absent":
        phrases = params.get("phrases") or []
        hit = next((p for p in phrases
                    if any(_phrase_positive_in(v, quote) for v in str(p).split("|"))), "")
        if not hit:
            return
        detail = f"原文出现禁止/违规表述“{hit}”（原文：{quote[:120]}）；{reason or '规则未检出该表述'}"
    else:  # pair_conflict
        a = [p for p in (params.get("a") or []) if _phrase_positive_in(p, quote)]
        b = [p for p in (params.get("b") or []) if _phrase_positive_in(p, quote)]
        if not (a and b):
            return
        detail = (f"原文同时出现互斥表述“{a[0]}”与“{b[0]}”（原文：{quote[:120]}）；"
                  f"{reason or '规则未检出该互斥组合'}")
    ev_old = list(f.evidence or [])
    f.evidence = _merge_review_evidence(ev_old, ev)
    f.llm_assisted = True
    f.ai_reviewed = True
    f.ai_upgraded = True
    if f.level == "红线":
        f.status = ST_REVIEW
        f.detail = (f"AI 反查发现红线风险，改判需人工确认（原规则结论：通过）：{detail}")
        f.confidence = 0.5
    else:
        f.status = ST_FAIL
        f.detail = (f"AI 反查改判（原规则结论：通过）：{detail}。需复核确认。")
        f.confidence = 0.7
    # 记录原规则结论到 detail（红线/非红线统一附加）
    if "原规则结论：通过" not in f.detail:
        f.detail += "（原规则结论：通过）"
    f.anchor_kind = "direct"


def _ai_recheck_pass(ctx: Context, cp_by_id: Dict[str, dict], findings: List[Finding]) -> None:
    """对红线/高等级且规则判“通过”的可机检要点做反向复核（防漏报）。"""
    cands = [f for f in findings
             if f.status == ST_PASS and f.level in ("红线", "高")
             and f.method in _PASS_RECHECK_METHODS and not f.llm_assisted]
    cands.sort(key=lambda f: (LEVEL_ORDER.get(f.level, 9), f.cid))
    cands = cands[:30]
    if not cands:
        return
    _sys_n = len(_AI_RECHECK_PASS_SYSTEM)
    _cn = ctx.review_chunk_size(_sys_n) if getattr(ctx, "use_batch", False) else 5
    chunks = [cands[i:i + _cn] for i in range(0, len(cands), _cn)]

    def work(chunk: List[Finding]) -> None:
        _per = ctx.review_block_chars(len(chunk), _sys_n) if getattr(ctx, "use_batch", False) else 2600
        blocks = [_review_block(j + 1, cp_by_id.get(f.cid) or {}, f, ctx, _per) for j, f in enumerate(chunk)]
        user = ("请对以下规则判“通过”的要点做漏报反查，只输出有原文证据的问题项；"
                "无问题也请逐条返回 verdict=维持。\n\n" + "\n\n".join(blocks))
        try:
            if hasattr(ctx.llm, "review_findings"):
                res = ctx.llm.review_findings(_AI_RECHECK_PASS_SYSTEM, user)
            else:
                res = None
        except Exception:
            res = None
        if not isinstance(res, dict) or not isinstance(res.get("items"), list):
            return
        by_cid = {str(it.get("cid") or "").strip(): it for it in res["items"] if isinstance(it, dict)}
        for f in chunk:
            it = by_cid.get(f.cid)
            if it:
                _apply_pass_recheck_item(ctx, cp_by_id.get(f.cid) or {}, f, it)

    with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as ex:
        list(ex.map(work, chunks))


# ------------------------------------------------------------ AI 预审：给“需人工确认”项生成建议（不自动生效）
_ADVICE_SKIP_METHODS = ("highlight", "numeric")

_AI_ADVICE_SYSTEM = (
    "你是合同条款合规审查的人审辅助助手。规则引擎对下列要点给出“需人工确认”（规则无法自动判定），"
    "请在【条款原文】中查找依据，为审查人员给出一条参考建议（不会自动生效，须人工采纳）。\n"
    "1. suggested_status 只能取：通过 / 不合规 / 疑似缺失 / 不适用 / 需人工确认。\n"
    "   证据不足、含义模糊或需结合投保单/销售环节判断的，一律返回“需人工确认”。\n"
    "2. 必须给出 confidence（0–1，表示你对该建议的把握）与 quote（逐字摘自【条款原文】，不得改写、不得拼接）；"
    "返回“需人工确认”时 quote 可为空。\n"
    "3. 仅在原文确有以下依据时改判：\n"
    "   - 通过：原文已明确约定要点要求的事项（给出约定原文）；\n"
    "   - 不合规：原文存在与要点相冲突/违反的明确表述（keyword_absent 须引文含被禁原词；"
    "pair_conflict 须引文同时含互斥 A、B 两方原词）；\n"
    "   - 疑似缺失：全文确实未约定该事项（quote 为空或给出最相关条款供参考）；\n"
    "   - 不适用：该要点因产品形态/合同性质不适用于本合同（quote 摘录能证明产品形态/性质的原文）。\n"
    "4. 不臆测、不编造；没有把握就返回“需人工确认”。\n"
    "5. 输出严格 JSON：{\"items\":[{\"cid\":\"\",\"suggested_status\":\"\",\"confidence\":0.0,"
    "\"quote\":\"\",\"reason\":\"\"}]}"
)


def _apply_advice_item(ctx: Context, cp: dict, f: Finding, it: dict) -> None:
    """校验并保存一条 AI 预审建议（只写 ai_advice，不改结论）。"""
    sug_raw = str(it.get("suggested_status") or "").strip()
    sug = {"通过": ST_PASS, "不合规": ST_FAIL, "疑似缺失": ST_MISSING, "不适用": ST_NA,
           "需人工确认": ST_REVIEW, "维持": ST_REVIEW}.get(sug_raw, "")
    if not sug:
        return
    try:
        conf = max(0.0, min(1.0, float(it.get("confidence", 0))))
    except Exception:
        conf = 0.0
    quote = str(it.get("quote") or "").strip()[:300]
    reason = str(it.get("reason") or "").strip()[:160]
    if sug == ST_REVIEW:
        ev = ctx.anchor_quote(quote, related=True) if len(norm(quote)) >= 4 else None
        f.ai_advice = {"suggested_status": ST_REVIEW, "confidence": round(conf, 2), "quote": quote,
                       "reason": reason, "evidence": ev or {}, "anchor_kind": "related" if ev else ""}
        f.ai_advised = True
        return
    if sug in (ST_PASS, ST_FAIL, ST_NA) and len(norm(quote)) < 4:
        return
    ev = ctx.anchor_quote(quote, related=(sug == ST_NA)) if len(norm(quote)) >= 4 else None
    if sug in (ST_PASS, ST_FAIL) and (not ev or ev.get("approx")):
        return
    # 需逐字引用式的建议：再按方法校验要件，防止模型凭语义猜结论
    params = cp.get("params") or {}
    if sug == ST_FAIL and f.method == "keyword_absent":
        phrases = params.get("phrases") or []
        if not any(_phrase_positive_in(v, quote) for p in phrases for v in str(p).split("|")):
            return
    if sug == ST_FAIL and f.method == "pair_conflict":
        if not (any(_phrase_positive_in(x, quote) for x in (params.get("a") or []))
                and any(_phrase_positive_in(x, quote) for x in (params.get("b") or []))):
            return
    f.ai_advice = {
        "suggested_status": sug, "confidence": round(conf, 2), "quote": quote[:200], "reason": reason,
        "evidence": ev or {}, "anchor_kind": "direct" if sug in (ST_PASS, ST_FAIL) else "related",
    }
    f.ai_advised = True


def _ai_advice_reviews(ctx: Context, cp_by_id: Dict[str, dict], findings: List[Finding]) -> None:
    """对最终仍为“需人工确认”的要点生成 AI 预审建议（仅建议，界面上由人采纳/驳回）。"""
    cands = [f for f in findings
             if f.status == ST_REVIEW and f.method not in _ADVICE_SKIP_METHODS
             and not f.merged_into and not f.ai_advised and not f.ai_upgraded]
    cands.sort(key=lambda f: (LEVEL_ORDER.get(f.level, 9), f.cid))
    cands = cands[:20]
    if not cands:
        return
    _sys_n = len(_AI_ADVICE_SYSTEM)
    _cn = ctx.review_chunk_size(_sys_n) if getattr(ctx, "use_batch", False) else 5
    chunks = [cands[i:i + _cn] for i in range(0, len(cands), _cn)]

    def work(chunk: List[Finding]) -> None:
        _per = ctx.review_block_chars(len(chunk), _sys_n) if getattr(ctx, "use_batch", False) else 2600
        blocks = [_review_block(j + 1, cp_by_id.get(f.cid) or {}, f, ctx, _per) for j, f in enumerate(chunk)]
        user = ("请对以下“需人工确认”要点逐条给出预审建议（供人工采纳/驳回），"
                "没有把握就返回 需人工确认。\n\n" + "\n\n".join(blocks))
        try:
            if hasattr(ctx.llm, "review_findings"):
                res = ctx.llm.review_findings(_AI_ADVICE_SYSTEM, user)
            else:
                res = None
        except Exception:
            res = None
        if not isinstance(res, dict) or not isinstance(res.get("items"), list):
            return
        by_cid = {str(it.get("cid") or "").strip(): it for it in res["items"] if isinstance(it, dict)}
        for f in chunk:
            it = by_cid.get(f.cid)
            if it:
                _apply_advice_item(ctx, cp_by_id.get(f.cid) or {}, f, it)

    with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as ex:
        list(ex.map(work, chunks))


def _ev_box(ev):
    """证据的 (page, x0, y0, x1, y1)；无法定位返回 None。"""
    if not isinstance(ev, dict):
        return None
    b = ev.get("bbox")
    if not b or len(b) != 4:
        return None
    try:
        return (int(ev.get("page") or 0), float(b[0]), float(b[1]), float(b[2]), float(b[3]))
    except Exception:
        return None


def _box_overlap_ratio(a, b) -> float:
    ix0, iy0 = max(a[1], b[1]), max(a[2], b[2])
    ix1, iy1 = min(a[3], b[3]), min(a[4], b[4])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max((a[3] - a[1]) * (a[4] - a[2]), 1e-6)
    area_b = max((b[3] - b[1]) * (b[4] - b[2]), 1e-6)
    return inter / min(area_a, area_b)


def _dedupe_highlight(findings: List[Finding]) -> None:
    """跨包同一事实去重：不同要点包对同页同一区域都判“未显著提示”时只保留高优先级一条。

    典型：通用包 GEN-001 与财产险包 PROP-005 都查免责章显著提示，同一标题行会被同时命中。
    被合并条目记为“不适用”（写 merged_into），总数不变、问题项不重复计数。
    """
    cands = []
    for f in findings:
        if f.method != "highlight" or f.status not in (ST_FAIL, ST_REVIEW, ST_MISSING):
            continue
        if not f.evidence:
            continue
        box = _ev_box(f.evidence[0])
        if box is not None:
            cands.append((f, box))
    used = set()
    for i, (f1, b1) in enumerate(cands):
        if id(f1) in used:
            continue
        group = [(f1, b1)]
        for f2, b2 in cands[i + 1:]:
            if id(f2) in used or f2.pack == f1.pack or b2[0] != b1[0]:
                continue
            if _box_overlap_ratio(b1, b2) >= 0.7:
                group.append((f2, b2))
        if len(group) < 2:
            continue
        group.sort(key=lambda fb: (LEVEL_ORDER.get(fb[0].level, 9), STATUS_ORDER.get(fb[0].status, 9), fb[0].cid))
        keep = group[0][0]
        used.add(id(keep))
        merges = []
        for f2, _ in group[1:]:
            old_status = f2.status
            f2.status = ST_NA
            f2.merged_into = keep.cid
            f2.detail = (f"与 {keep.cid}（{keep.title}）指向同一事实且原文区域相同，已合并去重，"
                         f"不重复计入问题项。原结论：{old_status}。")
            f2.confidence = 0.0
            f2.evidence = []
            merges.append(f2.cid)
            used.add(id(f2))
        if merges:
            keep.detail = (keep.detail or "") + f"（注：{'、'.join(merges)} 与本条为同一事实，已合并去重）"


def _apply_optional_doc_gate(ctx: Context, findings: List[Finding]) -> None:
    """附加险《利益条款》单独文本完整性门控。

    国寿等公司的附加险常单独提供《利益条款》（正文援引《个人保险基本条款》但未附该基本条款），
    犹豫期、事故通知、争议处理等通用条款载于基本条款 → 相关疑似缺失为“材料不全”，转需人工确认并提示补齐。
    """
    full = ctx.full
    if "利益条款" not in full:
        return
    if "基本条款" not in full:
        return
    if "犹豫期" in full and "争议处理" in full:
        return
    note = ("本文件为附加险《利益条款》单独文本（正文援引《个人保险基本条款》但未附该基本条款），"
            "犹豫期、保险事故通知、争议处理等通用条款通常载于基本条款；本次不判缺失，转需人工确认，"
            "请补充主险条款/个人保险基本条款核对。")
    for f in findings:
        if f.status == ST_MISSING:
            f.detail = note + f"（原规则结论：疑似缺失——{(f.detail or '')[:120]}）"
            f.status = ST_REVIEW
            f.confidence = 0.45
            f.scope_gated = "material_full"


def run_audit(doc: Document, clauses: List[Clause], checkpoints: List[dict],
              llm: Optional[LLMClient], use_llm: bool, *,
              ai_review: bool = False, ai_recheck_pass: bool = False, ai_advice: bool = False,
              skip_map: Optional[Dict[str, str]] = None,
              batch: Optional[object] = None) -> List[Finding]:
    # batch：T3 长文档上下文预算配置（dict 或 BatchConfig；None=默认配置）。仅当正文 ≥25,000 字时生效。
    ctx = Context(doc, clauses, llm, use_llm, skip_map=skip_map, batch_cfg=batch)
    active = bool(use_llm and llm and llm.enabled)
    if active and hasattr(llm, "begin_run"):
        try:
            llm.begin_run()  # 单份合同整体预算（默认 180s）：到点后续调用快速失败→需人工确认
        except Exception:
            pass
    cp_by_id = {cp.get("id"): cp for cp in checkpoints}
    rule_cps = [cp for cp in checkpoints if (cp.get("method") or "") != "llm"]
    sem_cps = [cp for cp in checkpoints if (cp.get("method") or "") == "llm"]

    findings: List[Finding] = [evaluate(cp, ctx) for cp in rule_cps]
    if sem_cps:
        if active:
            with ThreadPoolExecutor(max_workers=min(6, len(sem_cps))) as ex:
                findings.extend(list(ex.map(lambda cp: evaluate(cp, ctx), sem_cps)))
        else:
            findings.extend(evaluate(cp, ctx) for cp in sem_cps)

    # 附加险《利益条款》单独文本（未附基本条款）：缺失类要点转需人工确认（材料不全，不判缺失）
    _apply_optional_doc_gate(ctx, findings)

    # 跨包同一事实去重（如通用包 GEN-001 与财产险包 PROP-005 都判免责章未显著提示）
    _dedupe_highlight(findings)

    if active:
        jobs = []
        for f in findings:
            if f.status not in (ST_MISSING, ST_REVIEW):
                continue
            if getattr(f, "scope_gated", ""):
                continue  # 材料分册门控项：无需再让模型复核/定位
            cp = cp_by_id.get(f.cid) or {}
            m = cp.get("method") or ""
            if m == "llm":
                # 模型判定需人工确认但没给出可定位的引文：再让模型单独定位一次相关条款
                if not _has_bbox(f) and not f.llm_red_pending and not f.llm_suppressed:
                    jobs.append(("anchor", cp, f))
            elif m in ("definition_scan", "pattern_flag"):
                # 规则已给出相关条款锚点；仅在完全无锚点时尝试模型定位
                if not _has_bbox(f):
                    jobs.append(("anchor", cp, f))
            elif not _has_direct(f):
                if m in ("numeric", "keyword_present"):
                    jobs.append(("recheck", cp, f))
                else:
                    jobs.append(("anchor", cp, f))
        if jobs:
            with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as ex:
                list(ex.map(lambda job: _llm_post(ctx, job[0], job[1], job[2]), jobs))

    if active and ai_review:
        _ai_review_rule_findings(ctx, cp_by_id, findings)
    if active and ai_recheck_pass:
        _ai_recheck_pass(ctx, cp_by_id, findings)
    if active and ai_advice:
        _ai_advice_reviews(ctx, cp_by_id, findings)

    findings.sort(key=lambda f: f.sort_key())
    return findings


def summarize(findings: List[Finding]) -> Dict[str, int]:
    s = {"总要点数": len(findings), "不合规": 0, "疑似缺失": 0, "需人工确认": 0, "通过": 0, "红线不合规": 0}
    for f in findings:
        s[f.status] = s.get(f.status, 0) + 1
        if f.status == ST_FAIL and f.level == "红线":
            s["红线不合规"] += 1
    return s
