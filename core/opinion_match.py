# -*- coding: utf-8 -*-
"""意见匹配与批注回写（模型能力/规则检索能力）。

输入任意审查意见文本（历史批注、人工复核意见、外部检查意见等），将其匹配到合同最相关的条款与原文行，
给出定位锚点，并可转换成批注版 PDF / DOCX（复用于 core.annotate / core.annotate_docx 的批注回写能力）。
纯本地算法，不依赖大模型（可用作模型输出的定位兜底）。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Sequence

from .annotate import annotate_bytes
from .annotate_docx import annotate_docx
from .clause import parse_clauses
from .engine import ST_REVIEW, Context, Finding, norm_loose
from .loader import load_document

# 领域关键词组（任一成员出现在意见中即激活该组；原文行出现任一成员即算命中）
GROUPS: List[tuple] = [
    ("犹豫期",), ("等待期", "观察期"), ("保证续保", "续保"), ("免责", "责任免除", "除外责任"),
    ("免赔额", "免赔"), ("违约金",), ("手续费", "分期手续费"), ("利息", "利率", "罚息"),
    ("年化",), ("提前还款", "提前结清"), ("退保", "解除合同"), ("现金价值",), ("宽限期",),
    ("复效", "恢复效力"), ("自动续费", "自动扣费", "自动续保"), ("默认勾选", "默认同意"),
    ("捆绑", "搭售"), ("个人信息", "授权", "隐私"), ("催收",), ("冻结", "止付", "中止服务"),
    ("管辖", "仲裁", "争议解决"), ("通知",), ("抵押", "质押", "担保"), ("保证期间",),
    ("赔偿限额", "责任限额"), ("保险金额", "保额", "保险价值"), ("保险责任", "责任范围"),
    ("如实告知", "健康告知"), ("就诊医院", "医院"), ("医保", "社会医疗保险"), ("免赔",),
    ("保费", "保险费"), ("利率调整", "调整利率"), ("抵押物", "抵押财产"), ("最高额",),
]
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:日|天|年|个月|月|%|元|万元|倍)")


def _bigrams(s: str) -> set:
    if len(s) < 2:
        return set(s) if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _parse_opinions(opinions: Any) -> List[str]:
    if isinstance(opinions, str):
        items = re.split(r"[\r\n]+", opinions)
    else:
        items = list(opinions or [])
    out = []
    for it in items:
        t = str(it or "").strip()
        t = re.sub(r"^\s*(?:\d+[.、)）]|[-*•·])\s*", "", t).strip()
        if t:
            out.append(t)
    return out


def match_opinions(opinions: Any, doc=None, clauses: Optional[Sequence] = None,
                   path: Optional[str] = None, min_score: float = 0.12) -> List[Dict[str, Any]]:
    """将意见逐条匹配到合同条款/原文行。返回每条：opinion/matched/score/clause/snippet/evidence/terms。"""
    if doc is None:
        if not path:
            raise ValueError("需要传入已加载的 doc 或文件路径 path")
        doc = load_document(path)
    if clauses is None:
        clauses = parse_clauses(doc)
    ctx = Context(doc, clauses, None, False)
    lines = [ln for ln in ctx.lines if norm_loose(getattr(ln, "text", "") or "")]
    line_data = []
    for ln in lines:
        lt = norm_loose(ln.text)
        line_data.append((ln, lt, _bigrams(lt)))

    results: List[Dict[str, Any]] = []
    for op in _parse_opinions(opinions):
        q = norm_loose(op)
        qb = _bigrams(q)
        active_groups = [g for g in GROUPS if any(t in q for t in g)]
        nums = [re.sub(r"\s+", "", x) for x in _NUM_RE.findall(op)]
        best = None
        for ln, lt, lb in line_data:
            inter = len(qb & lb)
            if not inter:
                continue
            cov = inter / max(1, len(qb))
            grp_hits = [g for g in active_groups if any(t in lt for t in g)]
            grp_cov = (len(grp_hits) / len(active_groups)) if active_groups else 0.0
            num_hits = [n for n in nums if n in lt]
            num_cov = (len(num_hits) / len(nums)) if nums else 0.0
            score = 0.55 * cov + 0.35 * grp_cov + 0.10 * num_cov
            if not (inter >= 2 or (grp_hits and inter >= 1) or cov >= 0.2):
                continue
            if best is None or score > best[0]:
                best = (score, ln, lt, cov, inter, [g[0] for g in grp_hits], num_hits)
        if best is None or best[0] < min_score:
            results.append({"opinion": op, "matched": False, "score": 0.0,
                            "clause": "", "snippet": "", "evidence": None,
                            "terms": [], "reason": "未找到足够相关的条款原文"})
            continue
        score, ln, lt, cov, inter, grp_hits, num_hits = best
        c = ctx.clause_for_line(ln)
        ev = ctx.line_anchor(ln)
        ev["text"] = str(ev.get("text") or ln.text)[:300]
        results.append({
            "opinion": op, "matched": True, "score": round(float(score), 3),
            "clause": c.label if c else "", "snippet": str(ln.text or "").strip()[:200],
            "evidence": ev, "terms": list(dict.fromkeys(grp_hits + num_hits)),
            "reason": "",
        })
    return results


def findings_from_matches(matches: Sequence[Dict[str, Any]], prefix: str = "OP") -> List[Finding]:
    """把匹配结果转成 Finding（供批注回写复用）。仅 matched=True 的生成。"""
    out: List[Finding] = []
    for i, m in enumerate(matches, 1):
        if not m.get("matched") or not m.get("evidence"):
            continue
        op = str(m.get("opinion") or "")
        title = f"外部意见：{op[:26]}" if len(op) > 26 else f"外部意见：{op}"
        out.append(Finding(
            cid=f"{prefix}-{i:02d}", title=title, level="提示", category="外部意见",
            status=ST_REVIEW, method="opinion_match", pack="外部意见",
            detail=op, confidence=float(m.get("score") or 0.0),
            evidence=[dict(m["evidence"])], anchor_kind="direct",
        ))
    return out


def annotate_matched(path: str, matches: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """把匹配到的意见回写为批注版副本：PDF → 框选+便签；DOCX → 标准 Word 批注。返回 {data,stat,kind,name,n}。"""
    findings = findings_from_matches(matches)
    if not findings:
        raise ValueError("没有可回写的匹配意见（全部未匹配或为空）")
    stem = os.path.splitext(os.path.basename(path))[0]
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        data, stat = annotate_docx(path, findings, statuses=(ST_REVIEW,),
                                   author="预审助手", initials="IA")
        return {"data": data, "stat": stat, "kind": "docx",
                "name": f"{stem}_意见批注版.docx", "n": len(findings)}
    summary = {"总要点数": len(findings), "红线不合规": 0, "不合规": 0, "疑似缺失": 0,
               "需人工确认": len(findings), "通过": 0, "不适用": 0}
    data, stat = annotate_bytes(path, findings, statuses=(ST_REVIEW,), summary=summary,
                                meta={"packs": "外部意见匹配", "use_llm": "否"})
    return {"data": data, "stat": stat, "kind": "pdf",
            "name": f"{stem}_意见批注版.pdf", "n": len(findings)}
