# -*- coding: utf-8 -*-
"""条款识别 · LLM 逐行参与（每一行都由模型判定角色）。

设计：
- 输入是 `doc.body_lines`（已剔除目录页/目录条目）的全部非空行；**每一行都必须拿到模型标签**，
  模型按批提交（默认 45 行/批、1800 字符/批，避免单次请求过大），每行都有唯一行号；
- 标签只能是：chapter / section / clause_head / title_cont / body / noise（见 SYSTEM）；
- 输出逐行校验：行号必须属于本批且不重复；缺失行自动补问（最多补问 2 轮）；
  仍失败/模型不可用时该行退回规则启发式标签并记 `rule_fallback`（统计写回 doc.clause_info）；
- 标签写回 `Line.llm_role / llm_clause_no / llm_title / llm_role_source`，
  由 `core.clause.parse_clauses(..., llm_every_line=True)` 组装成章—条结构；
- 失败不阻断审查：所有异常捕获后按规则回退，`clause_llm_error` 写入统计供报告说明。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

ROLES = ("chapter", "section", "clause_head", "title_cont", "body", "noise")
ROLE_LABEL = {
    "chapter": "章/编/篇标题",
    "section": "节标题",
    "clause_head": "条款起始标题",
    "title_cont": "条款标题折行",
    "body": "条款正文",
    "noise": "非正文",
}

CN_NUM = "一二三四五六七八九十百零〇两"
_RE_CHAPTER = re.compile(rf"^第\s*[{CN_NUM}\d]{{1,4}}\s*[章篇编]")
_RE_SECTION = re.compile(rf"^第\s*[{CN_NUM}\d]{{1,4}}\s*[节]")
_RE_ARTICLE = re.compile(rf"^第\s*[{CN_NUM}\d]{{1,4}}\s*条")
_RE_NUM_HEAD = re.compile(r"^\d{1,2}[.．]\d{1,2}[\s　]+\S")
_TITLE_BAD = set("。；;，,：:！!？?")

SYSTEM = (
    "你是合同条款识别逐行标注助手。系统把合同按行切分，需要你对给出的【每一行】逐一判定角色，"
    "用于后续把行组装成“章—条”结构。硬性要求：\n"
    "1. 不得跳过任何行，不得合并行；输入有多少行，输出 lines 就有多少条，每条的 i 与输入行号一一对应。\n"
    "2. role 只能取以下之一：\n"
    "   - chapter：章/编/篇标题（如“第一章 总则”“第一编 保险合同构成”）；\n"
    "   - section：节标题（如“第一节 保险责任”）；\n"
    "   - clause_head：条款级起始标题行（如“第三条 保险责任”“1.1 保险金额”“第3条”）；"
    "款/项/目编号（如“（一）”“1.”“①”“3.1.1”）不是 clause_head，应判为 body；\n"
    "   - title_cont：紧接 clause_head 的条款标题折行延续（短词、无句末标点，通常与标题同列/同字号）；\n"
    "   - body：条款正文（含款/项/目、列表项、定义、说明等）；\n"
    "   - noise：非合同正文（目录条目、页眉页脚、页码、批注摘要、签署页、空白噪声等）。\n"
    "3. 只依据给定行文本判定，不改写原文；不确定时根据条款编号体例与句读判断。\n"
    "4. 输出严格 JSON：{\"lines\":[{\"i\":行号,\"role\":\"以上之一\",\"clause_no\":\"条号或编号，可省略\",\"title\":\"标题，可省略\"}]}；"
    "clause_no / title 只在 clause_head / title_cont 时尽量给出，其余行可省略或置空。"
)


def _clean_text(t: str, limit: int = 300) -> str:
    s = re.sub(r"\s+", " ", str(t or "")).strip()
    return s if len(s) <= limit else s[:limit] + "…"


def _fallback_role(text: str) -> str:
    """模型不可用/补问仍缺时的规则兜底标签（与规则解析口径一致）。"""
    t = (text or "").strip()
    if not t:
        return "noise"
    if _RE_CHAPTER.match(t) and len(t) <= 40:
        return "chapter"
    if _RE_SECTION.match(t) and len(t) <= 40:
        return "section"
    if _RE_ARTICLE.match(t) and len(t) <= 60:
        return "clause_head"
    if _RE_NUM_HEAD.match(t):
        rest = _RE_NUM_HEAD.sub("", t).strip()
        if 2 <= len(t) <= 40 and rest and not any(c in _TITLE_BAD for c in t):
            return "clause_head"
    return "body"


def _chunks(rows: List[Tuple[int, Any, str]], max_lines: int, max_chars: int):
    cur: List[Tuple[int, Any, str]] = []
    used = 0
    for row in rows:
        add = len(row[2]) + 12
        if cur and (len(cur) >= max_lines or used + add > max_chars):
            yield cur
            cur, used = [], 0
        cur.append(row)
        used += add
    if cur:
        yield cur


def _build_user(doc, chunk: List[Tuple[int, Any, str]], reminder: str = "") -> str:
    lines_txt = "\n".join(f"[{idx}] {txt}" for idx, _, txt in chunk)
    head = (f"【文件】{getattr(doc, 'filename', '') or '（未命名）'}\n"
            f"【任务】逐行判定下列 {len(chunk)} 行的角色；必须为每一行输出一条记录。")
    if reminder:
        head += "\n" + reminder
    return f"{head}\n【行】\n{lines_txt}"


def _cfg_batch_lines(default: int = 45) -> int:
    """读取 config.yaml 的 clause.llm_batch_lines（或环境变量 IA_CLAUSE_BATCH_LINES）。"""
    import os
    env = os.environ.get("IA_CLAUSE_BATCH_LINES", "").strip()
    if env:
        try:
            return max(5, min(80, int(env)))
        except ValueError:
            pass
    try:
        import yaml
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = os.path.join(root, "config.yaml")
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            v = (cfg.get("clause") or {}).get("llm_batch_lines", default)
            return max(5, min(80, int(v)))
    except Exception:
        pass
    return default


def annotate_lines_llm(doc, llm, *, batch_lines: Optional[int] = None,
                       batch_chars: int = 1800) -> Dict[str, Any]:
    """对文档正文每一行调用 LLM 判定角色，写回 Line.llm_* 字段，返回统计信息。

    注意：调用方需保证 llm 已启用；本函数不抛异常（失败写入 stats），逐行兜底。
    """
    all_lines = [l for l in (doc.body_lines if hasattr(doc, "body_lines") else getattr(doc, "lines", []))
                 if (getattr(l, "text", "") or "").strip()]
    stats: Dict[str, Any] = {
        "mode": "llm_every_line", "lines": len(all_lines), "llm_labeled": 0,
        "fallback_lines": 0, "batches": 0, "calls": 0,
        "llm_error": None, "role_counts": {}, "batches_planned": 0,
    }
    if not all_lines:
        return stats
    if batch_lines is None:
        batch_lines = _cfg_batch_lines(45)
    rows = [(i, l, _clean_text(l.text)) for i, l in enumerate(all_lines)]
    chunks = list(_chunks(rows, max(5, min(80, int(batch_lines))), max(600, int(batch_chars or 1800))))
    stats["batches_planned"] = len(chunks)
    role_counts: Dict[str, int] = {}

    def _apply(line, item: Dict[str, Any]) -> bool:
        role = str(item.get("role") or "").strip().lower()
        if role not in ROLES:
            return False
        line.llm_role = role
        line.llm_clause_no = str(item.get("clause_no") or "").strip()[:32] or None
        line.llm_title = str(item.get("title") or "").strip()[:64] or None
        line.llm_role_source = "llm"
        role_counts[role] = role_counts.get(role, 0) + 1
        return True

    for chunk in chunks:
        stats["batches"] += 1
        pending = list(chunk)
        for attempt in range(3):
            if not pending:
                break
            ids = [idx for idx, _, _ in pending]
            reminder = "" if attempt == 0 else (
                "注意：上一轮存在遗漏或无法解析的行，本轮必须补全下列每一行（行号必须原样返回）。"
            )
            user = _build_user(doc, pending, reminder)
            try:
                res = llm.classify_clause_lines(SYSTEM, user, ids)
            except Exception as exc:  # 单批失败不阻断整份文档
                stats["llm_error"] = f"{type(exc).__name__}: {exc}"
                res = None
            stats["calls"] += 1
            if not res or not isinstance(res.get("lines"), list):
                if llm is not None and getattr(llm, "last_error", None):
                    stats["llm_error"] = str(getattr(llm, "last_error"))
                break
            got = set()
            for item in res.get("lines") or []:
                if not isinstance(item, dict):
                    continue
                try:
                    i = int(item.get("i"))
                except (TypeError, ValueError):
                    continue
                if i not in ids:
                    continue
                row = next((r for r in pending if r[0] == i), None)
                if row is None:
                    continue
                if _apply(row[1], item):
                    got.add(i)
            pending = [r for r in pending if r[0] not in got]
        # 补问后仍缺：逐行规则兜底（明确标记 rule_fallback）
        for idx, line, _txt in pending:
            role = _fallback_role(line.text)
            line.llm_role = role
            line.llm_clause_no = None
            line.llm_title = None
            line.llm_role_source = "rule_fallback"
            role_counts[role] = role_counts.get(role, 0) + 1
            stats["fallback_lines"] += 1

    stats["llm_labeled"] = sum(1 for l in all_lines if getattr(l, "llm_role_source", "") == "llm")
    stats["role_counts"] = role_counts
    return stats
