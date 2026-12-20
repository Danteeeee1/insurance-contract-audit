# -*- coding: utf-8 -*-
"""T3 长文档上下文预算：条款索引 + Top-K 路由 + 窗口节选 + prompt 预算。

设计约束（docs/第四步工程MVP推进方案_v1.1.md）：
- 仅当文档正文（去空白字符数）≥ ``char_threshold``（默认 25,000 字）时启用新路径；
  低于阈值完全走 engine 原有 ``_retrieve_clauses`` 逻辑（S4-01 约 1.8 万字、S4-02/S4-06 不触发）。
- 单次 prompt 估算 ≤ ``max_ctx × prompt_ratio``（默认 0.8；1 字符按 1 token 保守估算）：
  ``max_ctx`` 优先取 LLM provider 配置（可用 provider 中的最小值），否则 32768。
- 锚点不截断：节选只影响送给模型的上下文；证据/坐标始终在完整原文上由 engine 回填。
- 长条款（如 S4-06 第二条 8,102 字）按关键词首/中/末出现位置开窗，支持全角/空白归一后的
  位置映射（命中词不会被窗口截断），无命中时退回首段。

本模块不依赖 engine（避免循环导入）、不依赖 Streamlit，可单独测试或被平台插件复用。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_CHAR_THRESHOLD = 25000
DEFAULT_TOP_K = 8
DEFAULT_NEIGHBOR = 1
DEFAULT_MAX_CLAUSES = 25
DEFAULT_MAX_CHARS = 12000
DEFAULT_PROMPT_RATIO = 0.8
DEFAULT_MAX_CTX = 32768

MIN_CLAUSE_CHARS = 520
MAX_CLAUSE_CHARS = 1800
SMALL_BUDGET_MIN_CLAUSE = 160


# --------------------------------------------------------------------------- 归一化
def norm(s: str) -> str:
    """与 engine.norm 同口径：去空白 + 全角转半角（用于关键词匹配）。"""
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


def _norm_with_map(s: str) -> Tuple[str, List[int]]:
    """norm() 同口径，同时返回规范化字符 → 原串下标（用于把归一化命中映射回原文窗口）。"""
    out: List[str] = []
    idx: List[int] = []
    for i, ch in enumerate(s or ""):
        if ch in (" ", "\t", "\u3000"):
            continue
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
        idx.append(i)
    return "".join(out), idx


def split_keywords(keywords: Iterable[str]) -> List[str]:
    """关键词展开：支持 ``"保险金申请|保险金的申请"`` 这类 | 备选写法，去重并去掉过短项。"""
    out: List[str] = []
    for k in keywords or []:
        for v in str(k).split("|"):
            v = v.strip()
            if len(v) < 2:
                continue
            if v not in out:
                out.append(v)
    return out


# --------------------------------------------------------------------------- 配置
@dataclass
class BatchConfig:
    """长文档上下文预算配置（与 config.yaml 的 batch: 段对应；缺省即默认值）。"""

    enabled: bool = True
    char_threshold: int = DEFAULT_CHAR_THRESHOLD
    top_k: int = DEFAULT_TOP_K
    neighbor: int = DEFAULT_NEIGHBOR
    max_clauses: int = DEFAULT_MAX_CLAUSES
    max_chars: int = DEFAULT_MAX_CHARS
    prompt_ratio: float = DEFAULT_PROMPT_RATIO
    max_ctx: int = 0                 # 0 = 从 LLM provider 读取；>0 时覆盖（测试/特殊网关用）

    @classmethod
    def from_any(cls, raw: Any = None, llm: Any = None) -> "BatchConfig":
        cfg = cls()
        if isinstance(raw, BatchConfig):
            return raw
        if isinstance(raw, dict):
            def _int(name: str, default: int) -> int:
                try:
                    return int(raw[name])
                except Exception:
                    return default

            def _float(name: str, default: float) -> float:
                try:
                    return float(raw[name])
                except Exception:
                    return default

            if "enabled" in raw:
                cfg.enabled = bool(raw.get("enabled"))
            cfg.char_threshold = max(1, _int("char_threshold", cfg.char_threshold))
            cfg.top_k = max(1, _int("top_k", cfg.top_k))
            cfg.neighbor = max(0, _int("neighbor", cfg.neighbor))
            cfg.max_clauses = max(1, _int("max_clauses", cfg.max_clauses))
            cfg.max_chars = max(200, _int("max_chars", cfg.max_chars))
            cfg.prompt_ratio = min(0.95, max(0.2, _float("prompt_ratio", cfg.prompt_ratio)))
            cfg.max_ctx = max(0, _int("max_ctx", cfg.max_ctx))
        return cfg

    def effective_max_ctx(self, llm: Any = None) -> int:
        if self.max_ctx > 0:
            return int(self.max_ctx)
        return llm_max_ctx(llm)

    def prompt_budget_chars(self, llm: Any = None) -> int:
        """单次 prompt 的字符预算 = max_ctx × prompt_ratio（1 字符按 1 token 保守估算）。"""
        max_ctx = self.effective_max_ctx(llm)
        return max(1200, int(max_ctx * self.prompt_ratio))


def llm_max_ctx(llm: Any = None) -> int:
    """取 LLM 可用 provider 的 max_ctx 最小值（拿不到时退回 32768）。"""
    if llm is None:
        return DEFAULT_MAX_CTX
    router = getattr(llm, "router", None)
    if router is not None:
        try:
            provs = [p for p in getattr(router, "providers", []) if getattr(p, "available", True)]
            vals = [int(getattr(p, "max_ctx", 0) or 0) for p in provs]
            vals = [v for v in vals if v > 0]
            if vals:
                return min(vals)
            p = router.primary_provider()
            v = int(getattr(p, "max_ctx", 0) or 0)
            if v > 0:
                return v
        except Exception:
            pass
    try:
        v = int(getattr(llm, "max_ctx", 0) or 0)
        if v > 0:
            return v
    except Exception:
        pass
    return DEFAULT_MAX_CTX


def estimate_prompt_chars(system: str, user: str) -> int:
    """prompt 估算：system + user 的字符数（中文 1 字≈1 token 的保守上界）。"""
    return len(system or "") + len(user or "")


# --------------------------------------------------------------------------- 文档规模
def doc_text_chars(doc: Any) -> int:
    """正文有效字符数（去空白；目录页不计）。用于判定是否进入长文档预算路径。"""
    lines = getattr(doc, "body_lines", None)
    if lines is None:
        lines = getattr(doc, "lines", []) or []
    total = 0
    for ln in lines:
        total += len(re.sub(r"\s+", "", getattr(ln, "text", "") or ""))
    return total


def should_batch(doc: Any, cfg: Optional[BatchConfig] = None) -> bool:
    c = cfg or BatchConfig()
    return bool(c.enabled and doc_text_chars(doc) >= int(c.char_threshold))


# --------------------------------------------------------------------------- 超长条款节选
def _match_spans(text: str, keywords: Iterable[str]) -> List[Tuple[int, int]]:
    """在归一化文本中找关键词首/中/末出现，并映射回原串 (start, end) 区间。"""
    raw_kws = split_keywords(keywords)
    if not raw_kws or not text:
        return []
    ntext, nmap = _norm_with_map(text)
    if not ntext:
        return []
    spans: List[Tuple[int, int]] = []
    for kw in raw_kws:
        nk = norm(kw)
        if len(nk) < 2:
            continue
        occ = [m.start() for m in re.finditer(re.escape(nk), ntext)]
        if not occ:
            continue
        for k in (occ[0], occ[len(occ) // 2], occ[-1]):
            a = nmap[k]
            b = nmap[min(k + len(nk) - 1, len(nmap) - 1)] + 1
            spans.append((a, b))
    spans.sort()
    return spans


def clause_excerpt(text: str, keywords: Iterable[str], budget: int) -> str:
    """超长条款窗口节选：围绕关键词命中位置开窗，窗口不截断命中词；总长 ≤ budget。

    - 命中位置按归一化文本查找再映射回原串，避免全角/空白差异导致漏窗；
    - 多个命中窗口相距 ≤ 20 字则合并；
    - 完全没有命中时退回文本首段（与旧逻辑一致）。
    """
    text = (text or "").strip()
    budget = max(80, int(budget))
    if len(text) <= budget:
        return text
    spans = _match_spans(text, keywords)
    if not spans:
        return text[:budget] + "……"
    win = max(180, min(360, budget // 3))
    windows: List[List[int]] = []
    for a, b in spans:
        length = max(win, b - a + 40)
        center = (a + b) // 2
        s = max(0, center - length // 2)
        e = min(len(text), s + length)
        if e - s < length:
            s = max(0, e - length)
        if windows and s <= windows[-1][1] + 20:
            windows[-1][1] = max(windows[-1][1], e)
        else:
            windows.append([s, e])
    out: List[str] = []
    used = 0
    for a, b in windows:
        seg = text[a:b].replace("\n", " ")
        remain = budget - used
        if remain <= 0:
            break
        if len(seg) > remain:
            seg = seg[:remain]
        if not seg:
            continue
        out.append(("……" if a > 0 else "") + seg + ("……" if b < len(text) and len(seg) >= b - a else ""))
        used += len(seg)
    return "".join(out) if out else text[:budget] + "……"


# --------------------------------------------------------------------------- 条款索引
class ClauseIndex:
    """一次性建立条款规范化索引；线程安全只读（多个 LLM 要点并发检索复用）。"""

    def __init__(self, clauses: Sequence[Any]):
        self.clauses = list(clauses or [])
        self._titles = [norm(getattr(c, "title", "") or "") for c in self.clauses]
        self._bodies = [norm(getattr(c, "text", "") or "") for c in self.clauses]

    def __len__(self) -> int:
        return len(self.clauses)

    def route(self, keywords: Iterable[str], *, top_k: Optional[int] = None,
              neighbor: Optional[int] = None, max_clauses: Optional[int] = None,
              cfg: Optional[BatchConfig] = None) -> List[Any]:
        """Top-K 词面路由 + 前后邻居条款，按文档顺序返回。"""
        c = cfg or BatchConfig()
        tk = max(1, int(top_k or c.top_k))
        nb = max(0, int(neighbor if neighbor is not None else c.neighbor))
        mc = max(1, int(max_clauses or c.max_clauses))
        kws = [norm(k) for k in split_keywords(keywords)]
        kws = [k for k in kws if k]
        scored: List[Tuple[int, int]] = []
        if kws:
            for i, (tn, bn) in enumerate(zip(self._titles, self._bodies)):
                score = 0
                for k in kws:
                    if k in tn:
                        score += 2
                    elif k in bn:
                        score += 1
                if score:
                    scored.append((score, i))
        if scored:
            scored.sort(key=lambda x: (-x[0], x[1]))
            top = [i for _, i in scored[:tk]]
        else:
            top = list(range(min(len(self.clauses), mc)))
        picked = set(top)
        for i in top:
            for d in range(1, nb + 1):
                if i - d >= 0:
                    picked.add(i - d)
                if i + d < len(self.clauses):
                    picked.add(i + d)
        order = sorted(picked)
        if len(order) > mc:
            # 保留前 mc 条：优先保留命中得分最高者及其邻域（按原 top 优先级装填）
            keep: List[int] = []
            for j in top + order:
                if j in picked and j not in keep:
                    keep.append(j)
                if len(keep) >= mc:
                    break
            order = sorted(keep[:mc])
        return [self.clauses[i] for i in order]


def build_context(clauses: Sequence[Any], keywords: Iterable[str], *,
                  index: Optional[ClauseIndex] = None,
                  cfg: Optional[BatchConfig] = None,
                  max_clauses: int = DEFAULT_MAX_CLAUSES,
                  max_chars: int = DEFAULT_MAX_CHARS) -> Tuple[str, List[Any], Dict[str, Any]]:
    """按预算构建送给 LLM 的条款上下文：Top-K 路由 + 单条节选 + 总量裁剪。

    返回 (context_text, picked_clauses, stats)。上下文格式与 engine 旧路径一致：
    ``〔条款标签｜定位〕\\n节选``，块间空行分隔。保证 len(context_text) ≤ max_chars。
    """
    c = cfg or BatchConfig()
    idx = index if index is not None else ClauseIndex(clauses)
    mc = max(1, min(int(max_clauses or c.max_clauses), int(c.max_clauses)))
    budget = max(120, int(min(max_chars or c.max_chars, c.max_chars)))
    kws = list(keywords or [])
    picked = idx.route(kws, cfg=c, max_clauses=mc)
    if not picked:
        return "", [], {"chars": 0, "blocks": 0, "routed": 0, "budget": budget, "truncated": False}
    n_budget = max(4, min(len(picked), 14))
    floor = SMALL_BUDGET_MIN_CLAUSE if budget < MIN_CLAUSE_CHARS * 2 else MIN_CLAUSE_CHARS
    per = int(max(floor, min(MAX_CLAUSE_CHARS, budget // n_budget)))
    if per > budget:
        per = budget
    buf: List[str] = []
    used = 0
    truncated = False
    for cl in picked:
        text = getattr(cl, "text", "") or ""
        excerpt = clause_excerpt(text, kws, per)
        try:
            page = int(getattr(cl, "page", 0) or 0)
        except Exception:
            page = 0
        loc = f"第{page}页" if page else str(getattr(cl, "loc", "") or "")
        label = str(getattr(cl, "label", "") or "")
        block = f"〔{label}{'｜' + loc if loc else ''}〕\n{excerpt.strip()}"
        if used + len(block) > budget:
            if buf:
                truncated = True
                continue  # 放不下就跳过，继续尝试更短的条款
            block = block[:budget]
            truncated = True
        buf.append(block)
        used += len(block) + 1
        if used >= budget * 0.97:
            if len(buf) < len(picked):
                truncated = True
            break
    context = "\n\n".join(buf)
    if len(context) > budget:
        context = context[:budget]
        truncated = True
    return context, picked, {
        "chars": len(context),
        "blocks": len(buf),
        "routed": len(picked),
        "budget": budget,
        "truncated": truncated,
    }
