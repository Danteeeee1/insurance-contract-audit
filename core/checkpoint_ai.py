# -*- coding: utf-8 -*-
"""审查要点提炼（模型能力）：从法规条文/监管要求提炼可机器审查的要点草案。

输出草案不直接生效：先经本模块规则校验（方法/字段/依据/引文回验/编号），
再由 core.pack_admin 追加到要点包草稿 → 提交审批 → 审批通过后发布。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .llm_router import quote_in_text
from .registry import PACK_DIR, VALID_LEVELS, VALID_METHODS, load_regulations

PACK_PREFIX = {
    "common.yaml": "GEN", "critical_illness.yaml": "CI", "medical.yaml": "MED",
    "accident.yaml": "ACC", "life.yaml": "LIFE", "annuity.yaml": "ANN",
    "auto.yaml": "AUTO", "property_liability.yaml": "PROP",
    "bank_general.yaml": "BGEN", "bank_loan.yaml": "BLOAN",
    "bank_guarantee.yaml": "BGUA", "bank_creditcard.yaml": "BCC",
}

SYS_PROMPT = (
    "你是保险与银行合同条款合规审查专家，负责把法规/监管要求提炼成可机器审查的“审查要点”。\n"
    "只输出 JSON，不要解释。输出结构：\n"
    '{"checkpoints":[{"title":"审查要点标题（≤30字，疑问/判断式）",'
    '"level":"红线|高|中|提示","category":"责任范围|期限条款|条款效力|息费披露|消费者权益|...",'
    '"method":"numeric|keyword_present|keyword_absent|highlight|pair_conflict|pattern_flag|definition_scan|statute_limitation|llm",'
    '"params":{...},"requirement":"标准要求（引用给定依据原文要点）",'
    '"suggestion":"修改建议（可操作、≤120字）","basis":["给定依据id，可多个"],'
    '"applies_to":["通用"或具体险种/合同类型],"evidence":["逐字摘自给定原文的句子"],'
    '"rationale":"提炼思路（≤60字）"}]}\n'
    "硬性规则：\n"
    "1. 只依据给定原文与给定法规依据，不得编造法条或事实；basis 只能从给定依据 id 中选择。\n"
    "2. evidence 必须逐字摘自【待提炼原文】，不得改写或拼接不存在的句子。\n"
    "3. 能用确定性规则的优先用规则方法：\n"
    "   - keyword_present: params 需 keywords([\"必备词\"], 可用 A|B 表变体), mode(all|any)；\n"
    "   - keyword_absent: params 需 phrases([\"违规表述\"]);\n"
    "   - highlight: params 需 keywords([\"免责条款标题词\"]), window(默认60), min_bold_ratio(默认0.5);\n"
    "   - numeric: params 需 pattern(含一个捕获数值分组的正则), op(ge|le|eq), limit(数值), unit(日|天|年|%)；\n"
    "   - 其余语义/公平性/提示说明判断用 llm: params 需 ask(明确判定步骤与结论条件), retrieve([检索关键词]);\n"
    "4. 每条要点必须包含修改建议；红线仅用于可能导致条款无效或严重损害消费者权益的情形。\n"
    "5. 最多提炼 max_items 条，宁缺毋滥。"
)


def _load_pack_data(pack_file: str) -> dict:
    import os
    p = os.path.join(PACK_DIR, pack_file)
    if not os.path.exists(p):
        return {}
    with open(p, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def existing_ids(pack_file: str) -> List[str]:
    d = _load_pack_data(pack_file)
    return [str(c.get("id")) for c in (d.get("checkpoints") or []) if c.get("id")]


def next_id(pack_file: str, ids: Optional[List[str]] = None, prefix: Optional[str] = None) -> str:
    ids = list(ids) if ids is not None else existing_ids(pack_file)
    pre = prefix or PACK_PREFIX.get(pack_file, "GEN")
    nums = []
    for i in ids:
        m = re.match(re.escape(pre) + r"-(\d+)$", str(i))
        if m:
            nums.append(int(m.group(1)))
    return f"{pre}-{max(nums, default=0) + 1:03d}"


def _basis_snippet(regs: dict, rid: str, limit: int = 320) -> str:
    r = regs.get(rid)
    if r is None:
        return ""
    citation = r.citation if hasattr(r, "citation") else f"{regs[rid]}"
    text = getattr(r, "text", "") or ""
    return f"- {rid}｜{citation}：{text.replace(chr(10), ' ')[:limit]}"


def build_prompt(pack_file: str, source_text: str, basis_ids: List[str], regs: dict,
                 ids: List[str], max_items: int) -> Tuple[str, str]:
    pre = PACK_PREFIX.get(pack_file, "GEN")
    reg_lines = "\n".join(x for x in (_basis_snippet(regs, rid) for rid in basis_ids) if x)
    nxt = next_id(pack_file, ids, pre)
    user = (
        f"【目标要点包】{pack_file}（编号前缀 {pre}，下一个可用编号 {nxt}）\n"
        f"【最多提炼条数】{max_items}\n"
        f"【给定法规依据（basis 只能从中选择）】\n{reg_lines}\n\n"
        f"【待提炼原文】\n{source_text.strip()[:8000]}\n\n"
        "请输出 JSON。"
    )
    return SYS_PROMPT, user


def _check_params(method: str, params: dict) -> Tuple[dict, str]:
    """规范化/校验方法参数；返回 (params, 错误原因)。"""
    p = dict(params or {})
    if method == "keyword_present":
        kw = p.get("keywords")
        if isinstance(kw, str):
            kw = [kw]
        if not isinstance(kw, list) or not [x for x in kw if str(x).strip()]:
            return p, "keyword_present 缺少 keywords"
        p["keywords"] = [str(x) for x in kw if str(x).strip()]
        p.setdefault("mode", "all")
        p["mode"] = "any" if str(p.get("mode")).lower() == "any" else "all"
    elif method == "keyword_absent":
        ph = p.get("phrases")
        if isinstance(ph, str):
            ph = [ph]
        if not isinstance(ph, list) or not [x for x in ph if str(x).strip()]:
            return p, "keyword_absent 缺少 phrases"
        p["phrases"] = [str(x) for x in ph if str(x).strip()]
    elif method == "highlight":
        kw = p.get("keywords")
        if isinstance(kw, str):
            kw = [kw]
        if not isinstance(kw, list) or not [x for x in kw if str(x).strip()]:
            return p, "highlight 缺少 keywords"
        p["keywords"] = [str(x) for x in kw if str(x).strip()]
        p.setdefault("window", 60)
        p.setdefault("min_bold_ratio", 0.5)
    elif method == "numeric":
        if not str(p.get("pattern") or "").strip():
            return p, "numeric 缺少 pattern"
        if str(p.get("op") or "") not in ("ge", "le", "eq"):
            return p, "numeric op 须为 ge/le/eq"
        if p.get("limit") is None:
            return p, "numeric 缺少 limit"
        p.setdefault("unit", "日")
        try:
            re.compile(str(p["pattern"]))
        except re.error as exc:
            return p, f"numeric pattern 正则非法（{exc}）"
    elif method == "pair_conflict":
        for k in ("a", "b"):
            v = p.get(k)
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list) or not v:
                return p, f"pair_conflict 缺少 {k}"
            p[k] = [str(x) for x in v]
    elif method == "pattern_flag":
        for k in ("anchor", "flag_patterns"):
            v = p.get(k)
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list) or not v:
                return p, f"pattern_flag 缺少 {k}"
            p[k] = [str(x) for x in v]
        p.setdefault("window", 260)
    elif method == "statute_limitation":
        if not (p.get("two_year_patterns") or p.get("five_year_patterns")):
            return p, "statute_limitation 缺少 two_year_patterns/five_year_patterns"
    elif method == "definition_scan":
        pass
    elif method == "llm":
        if not str(p.get("ask") or "").strip():
            return p, "llm 缺少 ask"
        if not p.get("retrieve"):
            p["retrieve"] = []
        p.setdefault("max_clauses", 20)
    return p, ""


def extract_checkpoints(llm: Any, source_text: str, basis_ids: List[str], pack_file: str,
                        regs: Optional[dict] = None, max_items: int = 2,
                        existing_ids_list: Optional[List[str]] = None) -> Dict[str, Any]:
    """调用模型从原文提炼要点草案，并做依据/方法/引文/编号校验。

    返回 {"drafts": [...], "rejected": [{"title","reason"}], "model": identity}
    - drafts 元素已带新 id、补齐 v2 字段（银行包 scope/source/reviewed_by），并带 _evidence/_rationale；
    - 不写入任何文件（由调用方决定是否追加到草稿/导出 YAML）。
    """
    if not llm or not getattr(llm, "enabled", False):
        raise ValueError("未启用大模型：请在侧栏开启“启用语义审查”并配置可用模型后再提炼要点。")
    source_text = (source_text or "").strip()
    if len(source_text) < 20:
        raise ValueError("原文过短（至少 20 字）")
    regs = regs if regs is not None else load_regulations()
    basis_ids = [b for b in (basis_ids or []) if b in regs]
    if not basis_ids:
        raise ValueError("至少选择一个有效的法规依据（basis 必须来自法规库）")
    if pack_file not in PACK_PREFIX:
        raise ValueError(f"未知目标要点包：{pack_file}")
    max_items = max(1, min(3, int(max_items or 2)))
    ids = list(existing_ids_list) if existing_ids_list is not None else existing_ids(pack_file)
    system, user = build_prompt(pack_file, source_text, basis_ids, regs, ids, max_items)
    if hasattr(llm, "extract_checkpoints"):
        res = llm.extract_checkpoints(system, user, source_text)
    else:  # 兼容测试桩：直接实现 _call_json 的对象
        res = llm._call_json(system, user, task="extract_checkpoints")
    if not isinstance(res, dict) or not isinstance(res.get("checkpoints"), list):
        err = getattr(llm, "last_error", "") or "模型未返回有效 JSON"
        raise ValueError(f"要点提炼失败：{err}")

    is_v2 = str(pack_file).startswith("bank_")
    cap = max_items
    drafts: List[dict] = []
    rejected: List[dict] = []
    for raw in res.get("checkpoints")[: max(1, cap + 2)]:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if len(drafts) >= cap:
            break
        try:
            if not title:
                rejected.append({"title": "(无标题)", "reason": "缺少 title"})
                continue
            level = str(raw.get("level") or "").strip()
            if level not in VALID_LEVELS:
                rejected.append({"title": title, "reason": f"level 非法（{level}）"})
                continue
            method = str(raw.get("method") or "").strip()
            if method not in VALID_METHODS:
                rejected.append({"title": title, "reason": f"method 非法（{method}）"})
                continue
            req = str(raw.get("requirement") or "").strip()
            sug = str(raw.get("suggestion") or "").strip()
            if not req or not sug:
                rejected.append({"title": title, "reason": "requirement / suggestion 不能为空"})
                continue
            basis = [b for b in (raw.get("basis") or []) if isinstance(b, str) and b in basis_ids]
            basis = list(dict.fromkeys(basis))
            if not basis:
                rejected.append({"title": title, "reason": "basis 未落在给定法规依据内"})
                continue
            ev = raw.get("evidence")
            if isinstance(ev, str):
                ev = [ev]
            ev = [str(x).strip() for x in (ev or []) if isinstance(x, str) and str(x).strip()]
            if not ev:
                rejected.append({"title": title, "reason": "缺少原文引文 evidence"})
                continue
            bad_ev = [q for q in ev if not quote_in_text(q, source_text)]
            if bad_ev:
                rejected.append({"title": title, "reason": "引文未能逐字回验原文"})
                continue
            params, perr = _check_params(method, raw.get("params") or {})
            if perr:
                rejected.append({"title": title, "reason": perr})
                continue
            applies = raw.get("applies_to")
            if isinstance(applies, str):
                applies = [applies]
            if not isinstance(applies, list) or not [x for x in applies if str(x).strip()]:
                applies = ["通用"]
            applies = [str(x) for x in applies if str(x).strip()]
            cp = {
                "id": next_id(pack_file, ids),
                "title": title,
                "level": level,
                "category": str(raw.get("category") or "待分类").strip(),
                "method": method,
                "params": params,
                "requirement": req,
                "suggestion": sug,
                "basis": basis,
                "applies_to": applies,
            }
            if is_v2:
                cp.update({"scope": str(raw.get("scope") or cp["category"]).strip(),
                           "source": "AI提炼", "reviewed_by": "要点组初稿，待法务复核"})
            ids.append(cp["id"])
            cp["_evidence"] = ev
            cp["_rationale"] = str(raw.get("rationale") or "").strip()
            drafts.append(cp)
        except Exception as exc:  # 单条异常不影响其他草案
            rejected.append({"title": title or "(异常)", "reason": f"{type(exc).__name__}: {exc}"})
    if not drafts:
        reason = rejected[0]["reason"] if rejected else "模型未产出可用要点"
        raise ValueError(f"要点提炼失败（未通过校验）：{reason}")
    identity = llm.identity() if hasattr(llm, "identity") else "unknown"
    return {"drafts": drafts, "rejected": rejected, "model": identity}


def render_draft_yaml(drafts: List[dict], with_comments: bool = True) -> str:
    """把草案渲染为可追加到要点包末尾的 YAML 片段（2 空格缩进的列表项）。"""
    out: List[str] = []
    for c in drafts or []:
        body = {k: v for k, v in c.items() if not str(k).startswith("_") and k != "evidence"}
        txt = yaml.safe_dump([body], allow_unicode=True, sort_keys=False, width=1000,
                             default_flow_style=False)
        if with_comments and (c.get("_rationale") or c.get("_evidence")):
            bits = []
            if c.get("_rationale"):
                bits.append(str(c["_rationale"]).replace("\n", " "))
            out.append(f"  # 提炼说明：{'；'.join(bits)}\n")
        for ln in txt.splitlines(True):
            out.append("  " + ln if ln.strip() else ln)
    return "".join(out).rstrip("\n") + "\n" if out else ""
