# -*- coding: utf-8 -*-
"""合同类型识别 → 要点包自动选择（P0 实现）。

依据 docs/合同类型识别与知识库自动选择方案_v1.0.md：
    门控(gate) → 判域(domain) → 名称区优先 + 正文佐证 + 融合决策 → 可选 LLM 兜底复核

设计约束：
- 词表、阈值、域映射全部来自 data/contract_types.yaml；改词表不改代码。
- 无全局可变状态（仅有进程内 LLM 复核缓存，可 clear_llm_cache()）；
  不 import core.engine / app，CLI、批处理、界面、评测共用同一入口。
- 不硬猜：低置信 / 非合同 / 混合 / 未知 → 不预选业务包（needs_confirm=True），交人工确认。
- 可审计：命中规则码、名称命中词、正文得分、域特征词都写入 evidence。
"""
from __future__ import annotations

import copy
import hashlib
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import yaml

from .registry import DATA_DIR, PACK_DIR, list_packs

TYPES_PATH = os.path.join(DATA_DIR, "contract_types.yaml")
PROMPT_VERSION = "classify-v1"

_NORM_RE = re.compile(r"[\s\u3000\uf000-\uf0ff．.·•…⋯]+")
_CFG_CACHE: Dict[tuple, dict] = {}
_LLM_CACHE: Dict[str, dict] = {}


# ------------------------------------------------------------------ 数据结构
@dataclass
class ClassifyResult:
    domain: str = "未知"                    # 保险 | 银行 | 混合 | 未知
    gate: str = "合同"                      # 合同 | 非合同 | 文本不足 | 存疑
    business_packs: List[str] = field(default_factory=list)  # 业务包 id（主类型在前）
    packs: List[str] = field(default_factory=list)           # 通用包 + 业务包（文件名）
    primary: str = ""                       # 主业务包 id
    confidence: str = "低"                  # 高 | 中 | 低
    evidence: dict = field(default_factory=dict)
    alternatives: List[dict] = field(default_factory=list)   # [{pack, score, source, reason}]
    gate_metrics: dict = field(default_factory=dict)
    source: str = "rule"                    # rule | rule+llm | manual
    needs_confirm: bool = False             # True = 低置信/追加包/非合同：须人工确认后才能审查

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def is_auto(self) -> bool:
        """高/中置信且无需人工确认 → 可直接预选。"""
        return (self.gate == "合同" and bool(self.packs)
                and self.confidence in ("高", "中") and not self.needs_confirm)


# ------------------------------------------------------------------ 配置装载
def _get_cfg(path: str = TYPES_PATH) -> Optional[dict]:
    """按 mtime 缓存加载 contract_types.yaml；失败返回 None（由调用方降级）。"""
    try:
        key = (os.path.abspath(path), os.path.getmtime(path))
        if key not in _CFG_CACHE:
            with open(path, "r", encoding="utf-8") as f:
                _CFG_CACHE[key] = yaml.safe_load(f) or {}
        return _CFG_CACHE[key]
    except Exception:
        return None


def clear_llm_cache() -> None:
    _LLM_CACHE.clear()


def _pack_id(p: str) -> str:
    return os.path.splitext(os.path.basename(str(p)))[0]


def _pack_file(p: str) -> str:
    b = os.path.basename(str(p))
    return b if b.endswith(".yaml") else b + ".yaml"


def _type_maps(cfg: dict) -> Tuple[Dict[str, dict], List[str]]:
    by_pid: Dict[str, dict] = {}
    order: List[str] = []
    for t in cfg.get("types") or []:
        pid = _pack_id(t.get("pack", ""))
        if not pid:
            continue
        by_pid[pid] = t
        order.append(pid)
    return by_pid, order


# ------------------------------------------------------------------ 预处理
def _norm(text: str) -> str:
    """去空白、全角空格、点线引导符与私用区字形（与预演脚本口径一致）。"""
    return _NORM_RE.sub("", text or "")


def _make_zone(raw: str, cfg: dict) -> str:
    """名称区：归一化 → 剥离机构名 → 前 N 字。"""
    g = cfg.get("gate") or {}
    s = _norm(raw)
    for pat in g.get("strip_patterns") or []:
        try:
            s = re.sub(pat, "", s)
        except re.error:
            continue
    return s[: int(g.get("zone_chars", 300))]


def _gate(full: str, cfg: dict) -> Tuple[str, dict]:
    g = cfg.get("gate") or {}
    n = len(full)
    self_ref = g.get("self_ref") or []
    non_contract = g.get("non_contract") or []
    sr = len(re.findall("|".join(re.escape(w) for w in self_ref), full)) if self_ref and n else 0
    ng = len(re.findall("|".join(re.escape(w) for w in non_contract), full)) if non_contract and n else 0
    density = (sr / n * 1000.0) if n else 0.0
    ratio = sr / (sr + ng + 0.1)
    metrics = {
        "chars": n,
        "self_ref": sr,
        "non_contract": ng,
        "self_ref_density": round(density, 2),
        "ratio": round(ratio, 2),
    }
    if n < int(g.get("min_chars", 300)):
        return "文本不足", metrics
    if density >= float(g.get("min_density", 0.5)) and ratio >= float(g.get("min_ratio", 0.5)):
        return "合同", metrics
    return "非合同", metrics


# ------------------------------------------------------------------ 名称通道
def _title_hits_in(text: str, cfg: dict) -> List[dict]:
    """各类型名称模式在给定文本中的命中；每个类型取最靠右一次匹配，按匹配结束位置升序。"""
    hits: List[dict] = []
    for t in cfg.get("types") or []:
        pid = _pack_id(t.get("pack", ""))
        best = None  # (end, start, term)
        for pat in t.get("title_patterns") or []:
            try:
                for m in re.finditer(pat, text):
                    cand = (m.end(), m.start(), m.group(0))
                    if best is None or cand[:2] > best[:2]:
                        best = cand
            except re.error:
                continue
        if best:
            hits.append({
                "pack": pid,
                "label": t.get("label", pid),
                "term": best[2],
                "start": best[1],
                "end": best[0],
            })
    hits.sort(key=lambda h: (h["end"], h["start"]))
    return hits


def _title_hits(zone: str, cfg: dict) -> List[dict]:
    """名称窗优先：先在首页前 title_window 字（标题带）找；无命中再退回整段名称区。

    防止把首页正文里的交叉引用（如保证合同第一条提到《个人经营类循环贷款合同》）
    当成合同自身名称，从而把“最高额保证合同”误判成借款合同。
    """
    win = int((cfg.get("decision") or {}).get("title_window", 60))
    head = zone[:win] if win > 0 else zone
    hits = _title_hits_in(head, cfg)
    if not hits and len(zone) > len(head):
        hits = _title_hits_in(zone, cfg)
    return hits


# ------------------------------------------------------------------ 正文通道
def _domain_strong(full: str, cfg: dict) -> Tuple[Dict[str, int], Dict[str, List[str]]]:
    counts: Dict[str, int] = {}
    hits: Dict[str, List[str]] = {}
    for dom, dcfg in (cfg.get("domains") or {}).items():
        terms = list(dict.fromkeys(dcfg.get("strong_terms") or []))
        h = [w for w in terms if w in full]
        counts[dom] = len(h)
        hits[dom] = h
    return counts, hits


def _content_scores(full: str, cfg: dict) -> Dict[str, float]:
    """正文词频分：2×强特征种类 + 1×核心特征种类 + 0.5×首屏加权 + 0.25×覆盖加权 − 1.5×互斥词。"""
    c = cfg.get("content") or {}
    w = c.get("weights") or {}
    sw, cw = float(w.get("strong", 2.0)), float(w.get("core", 1.0))
    hw, fw, aw = float(w.get("head", 0.5)), float(w.get("freq", 0.25)), float(w.get("anti", 1.5))
    head = full[: int(c.get("head_chars", 900))]
    out: Dict[str, float] = {}
    for t in cfg.get("types") or []:
        pid = _pack_id(t.get("pack", ""))
        strong = [x for x in dict.fromkeys(t.get("strong_terms") or []) if x in full]
        core = [x for x in dict.fromkeys(t.get("core_terms") or []) if x in full]
        anti = [x for x in dict.fromkeys(t.get("anti_terms") or []) if x in full]
        hs = sum(2 if x in head else 1 for x in strong)
        hc = sum(2 if x in head else 1 for x in core)
        out[pid] = round(sw * len(strong) + cw * len(core) + hw * hs + fw * hc - aw * len(anti), 1)
    return out


def _has_chapter(raw: str, patterns: Iterable[str]) -> bool:
    for pat in patterns:
        try:
            if re.search(pat, raw or ""):
                return True
        except re.error:
            continue
    return False


def _count_strong(full: str, tmeta: dict) -> int:
    return len({w for w in (tmeta.get("strong_terms") or []) if w in full})


# ------------------------------------------------------------------ 主流程
def _degraded(msg: str) -> ClassifyResult:
    return ClassifyResult(
        domain="未知", gate="存疑", confidence="低", needs_confirm=True,
        evidence={
            "zone": "", "title_hits": [], "strong": {}, "rules": ["E-01"],
            "notes": ["类型识别词表不可用，已跳过自动选包；请手动选择要点包。"],
            "error": msg,
        },
    )


def _classify_raw(text: str, zone_raw: str, cfg: dict) -> ClassifyResult:
    full = _norm(text)
    zone = _make_zone(zone_raw if zone_raw else (text or "")[:1500], cfg)
    gate, metrics = _gate(full, cfg)
    ev: dict = {"zone": zone, "title_hits": [], "strong": {}, "rules": [], "notes": [], "scores": {}}
    res = ClassifyResult(gate=gate, gate_metrics=metrics, evidence=ev, confidence="低", needs_confirm=True)

    if gate != "合同":
        ev["rules"].append("G-01" if gate == "文本不足" else "G-03")
        ev["notes"].append("疑似非合同或文本不足，不推荐任何要点包；请核验文件或手动选包。")
        return res
    ev["rules"].append("G-02")

    by_pid, order = _type_maps(cfg)
    dec = cfg.get("decision") or {}

    # ---- L1 判域
    hits = _title_hits(zone, cfg)
    ev["title_hits"] = hits
    hit_domains = list(dict.fromkeys(by_pid[h["pack"]].get("domain", "") for h in hits if h["pack"] in by_pid))
    dcounts, dhits = _domain_strong(full, cfg)
    ev["strong"] = {k: v for k, v in dhits.items() if v}
    domain = "未知"
    if len(hit_domains) >= 2:
        domain = "混合"
        ev["rules"].append("D-03")
    elif len(hit_domains) == 1:
        domain = hit_domains[0]
        ev["rules"].append("D-01")
    else:
        ranked_doms = sorted(dcounts.items(), key=lambda kv: -kv[1])
        top_dom, top_n = ranked_doms[0] if ranked_doms else ("", 0)
        second_n = ranked_doms[1][1] if len(ranked_doms) > 1 else 0
        min_hits = int(dec.get("domain_min_hits", 3))
        if top_n >= min_hits and top_n >= float(dec.get("domain_ratio", 2.0)) * second_n:
            domain = top_dom
            ev["rules"].append("D-02")
        elif top_n >= min_hits and second_n >= min_hits:
            domain = "混合"
            ev["rules"].append("D-03")
        else:
            ev["rules"].append("D-04")
        ev["notes"].append("名称区未命中类型模式；域特征词命中：" + "、".join(f"{k} {v} 种" for k, v in dcounts.items()))
    res.domain = domain

    scores = _content_scores(full, cfg)
    ev["scores"] = scores
    order_idx = {p: i for i, p in enumerate(order)}

    def ranked(pids: List[str]) -> List[str]:
        return sorted(pids, key=lambda p: (-scores.get(p, 0.0), order_idx.get(p, 999)))

    def alt(p: str, source: str, reason: str) -> dict:
        return {"pack": p, "score": scores.get(p, 0.0), "source": source, "reason": reason,
                "label": by_pid.get(p, {}).get("label", p)}

    def hint_missing() -> None:
        ev["notes"].append("未匹配到业务包，仅带通用包；请手动选择业务包。")

    # ---- L2 名称通道
    if hits:
        ordered_ids: List[str] = []
        for h in reversed(hits):  # 最靠右 = 中心词 = 主类型
            if h["pack"] not in ordered_ids:
                ordered_ids.append(h["pack"])
        primary_t = ordered_ids[0]
        if domain == "混合":
            res.primary = primary_t
            ev["rules"].append("T-07")
            ev["notes"].append("名称区同时命中保险与银行两域：不自动组合，请指定主合同归属后手动选包。")
            res.alternatives = [alt(p, "title", f"名称命中「{next(h['term'] for h in hits if h['pack'] == p)}」")
                                for p in ordered_ids]
            res.business_packs = []
            return _finish(res, cfg)

        dom_pids = [p for p in order if by_pid[p].get("domain") == domain]
        rk = ranked(dom_pids)
        ct = rk[0] if rk else ""
        s_primary = scores.get(primary_t, 0.0)
        s_ct = scores.get(ct, 0.0)
        conflict = bool(ct) and ct != primary_t and s_ct >= max(
            float(dec.get("conflict_min", 20)), float(dec.get("conflict_ratio", 1.8)) * s_primary)
        if conflict:
            res.primary = primary_t
            ev["rules"].append("T-02")
            ev["notes"].append(
                f"名称命中「{by_pid[primary_t]['label']}」但正文最高为「{by_pid[ct]['label']}」"
                f"（{s_ct} ≥ max({dec.get('conflict_min', 20)}, {dec.get('conflict_ratio', 1.8)}×{s_primary})），"
                f"存在冲突，不预选，必须人工点选。")
            alts: List[dict] = []
            seen = set()
            for h in reversed(hits):
                if h["pack"] in seen:
                    continue
                seen.add(h["pack"])
                alts.append(alt(h["pack"], "title", f"名称命中「{h['term']}」"))
            if ct not in seen:
                alts.append(alt(ct, "content", "正文词频最高"))
            res.alternatives = alts
            res.business_packs = []
        else:
            res.primary = primary_t
            res.business_packs = ordered_ids
            res.confidence = "高"
            res.needs_confirm = False
            ev["rules"].append("T-01")
            if len(ordered_ids) > 1:
                ev["notes"].append("名称区多标签：" + " + ".join(by_pid[p]["label"] for p in ordered_ids)
                                   + "（最右为中心词，各包都会带上，可人工去掉）。")
            # 追加规则：借款合同 + 独立担保专章 + 担保强特征 ≥ N 种
            for rule in cfg.get("append_rules") or []:
                if _pack_id(rule.get("when_primary", "")) != primary_t:
                    continue
                app = _pack_id(rule.get("append", ""))
                if not app or app in res.business_packs or app not in by_pid:
                    continue
                if _has_chapter(text, rule.get("chapter_patterns") or []) and \
                        _count_strong(full, by_pid[app]) >= int(rule.get("min_strong", 4)):
                    res.business_packs.append(app)
                    res.confidence = str(rule.get("confidence", "中"))
                    res.needs_confirm = True
                    ev["rules"].append("T-06")
                    ev["append"] = {"pack": app, "rule": "T-06"}
                    ev["notes"].append(
                        f"正文含独立担保专章且担保强特征 ≥{rule.get('min_strong', 4)} 种，"
                        f"追加「{by_pid[app]['label']}」（中置信，请确认）。")
        return _finish(res, cfg)

    # ---- L2 正文通道兜底（名称区无命中）
    if domain == "混合":
        ev["rules"].append("T-07")
        ev["notes"].append("未命中名称模式，但正文同时具备保险与银行特征：不自动组合，请人工点选。")
        top = [p for p in ranked(order) if scores.get(p, 0.0) > 0][:4]
        res.alternatives = [alt(p, "content", "正文词频候选") for p in top]
        return _finish(res, cfg)

    if domain == "未知":
        ev["rules"].append("D-04")
        ev["notes"].append("未识别合同大类，不自动选包；请手动选包，或启用模型后由模型复核。")
        top = [p for p in ranked(order) if scores.get(p, 0.0) > 0][:3]
        res.alternatives = [alt(p, "content", "正文词频候选") for p in top]
        return _finish(res, cfg)

    dom_pids = [p for p in order if by_pid[p].get("domain") == domain]
    rk = ranked(dom_pids)
    top1 = rk[0] if rk else ""
    top2 = rk[1] if len(rk) > 1 else ""
    s1, s2 = scores.get(top1, 0.0), scores.get(top2, 0.0)
    mid_min = float(dec.get("mid_min", 15))
    mid_ratio = float(dec.get("mid_ratio", 1.3))
    cand_min = float(dec.get("candidate_min", 8))

    if top1 and s1 >= mid_min and s1 >= mid_ratio * s2:
        res.primary = top1
        res.business_packs = [top1]
        res.confidence = "中"
        res.needs_confirm = False
        ev["rules"].append("T-03")
        ev["notes"].append(
            f"名称区无命中，按正文词频判定为「{by_pid[top1]['label']}」"
            f"（{s1} 分；次高 {by_pid.get(top2, {}).get('label', '—')} {s2} 分），建议确认。")
    elif s1 >= cand_min and s2 >= cand_min and s1 < mid_ratio * s2:
        res.confidence = "低"
        res.needs_confirm = True
        ev["rules"].append("T-04")
        ev["notes"].append("名称区无命中，正文两个候选分差不足 1.3 倍：不预选，请人工确认。")
        res.alternatives = [alt(top1, "content", "正文词频候选 1"), alt(top2, "content", "正文词频候选 2")]
    elif s1 >= cand_min:
        res.confidence = "低"
        res.needs_confirm = True
        ev["rules"].append("T-05")
        ev["notes"].append("名称区无命中，正文仅弱命中单一候选：不预选，请人工确认。")
        res.alternatives = [alt(top1, "content", "正文词频候选")]
        if s2 >= cand_min:
            res.alternatives.append(alt(top2, "content", "正文词频候选 2"))
    else:
        res.confidence = "中"
        res.needs_confirm = False
        ev["rules"].append("T-08")
        hint_missing()
    return _finish(res, cfg)


def _finish(res: ClassifyResult, cfg: dict) -> ClassifyResult:
    res.packs = resolve_packs(res, cfg=cfg)
    return res


# ------------------------------------------------------------------ 对外入口
def classify_document(doc, cfg: Optional[dict] = None) -> ClassifyResult:
    """对 load_document() 得到的 Document 做类型识别。"""
    try:
        cfg = cfg if cfg is not None else _get_cfg()
        if not cfg:
            return _degraded("contract_types.yaml 缺失或无法解析")
        page1 = "".join(l.text for l in doc.lines if l.page == 1)
        body_raw = "\n".join(l.text for l in doc.lines if not l.is_toc)
        return _classify_raw(body_raw, page1, cfg)
    except Exception as exc:  # 分类失败不能阻断主流程
        return _degraded(f"{type(exc).__name__}: {exc}")


def classify_text(text: str, zone: str = "", cfg: Optional[dict] = None) -> ClassifyResult:
    """纯文本入口（单测 / 离线评测 / CLI）。zone 为空时取正文开头近似首页。"""
    try:
        cfg = cfg if cfg is not None else _get_cfg()
        if not cfg:
            return _degraded("contract_types.yaml 缺失或无法解析")
        return _classify_raw(text or "", zone or "", cfg)
    except Exception as exc:
        return _degraded(f"{type(exc).__name__}: {exc}")


def resolve_packs(result: ClassifyResult, packs=None, cfg: Optional[dict] = None) -> List[str]:
    """结果 → 要点包文件列表：通用包（随域自动带）+ 业务包；只返回实际存在的包文件。"""
    if result.gate != "合同":
        return []
    cfg = cfg if cfg is not None else (_get_cfg() or {})
    if packs is None:
        avail = {p["file"] for p in list_packs()}
    else:
        avail = {p["file"] if isinstance(p, dict) else os.path.basename(str(p)) for p in packs}
    files: List[str] = []
    dcfg = (cfg.get("domains") or {}).get(result.domain)
    if dcfg:
        gp = dcfg.get("general_pack")
        if gp and gp in avail:
            files.append(gp)
    for b in result.business_packs or []:
        f = _pack_file(b)
        if f not in files and f in avail:
            files.append(f)
    return files


def suggested_packs_for(pack: str, cfg: Optional[dict] = None, packs=None) -> List[str]:
    """候选按钮用：某个业务包 id/文件 → [该域通用包, 业务包]（存在才给）。"""
    cfg = cfg if cfg is not None else (_get_cfg() or {})
    by_pid, _ = _type_maps(cfg)
    pid = _pack_id(pack)
    out: List[str] = []
    t = by_pid.get(pid)
    if t:
        gp = ((cfg.get("domains") or {}).get(t.get("domain")) or {}).get("general_pack")
        if gp:
            out.append(gp)
    f = _pack_file(pid)
    if f not in out:
        out.append(f)
    r = ClassifyResult(gate="合同", domain=t.get("domain", "未知") if t else "未知",
                       business_packs=[pid], packs=out)
    return resolve_packs(r, packs=packs, cfg=cfg)


def general_pack_of(domain: str, cfg: Optional[dict] = None) -> str:
    cfg = cfg if cfg is not None else (_get_cfg() or {})
    return str(((cfg.get("domains") or {}).get(domain) or {}).get("general_pack", ""))


def pack_meta(pack: str, cfg: Optional[dict] = None) -> dict:
    """业务包 id/文件 → {pack, domain, label, definition, ...}。"""
    cfg = cfg if cfg is not None else (_get_cfg() or {})
    by_pid, _ = _type_maps(cfg)
    t = by_pid.get(_pack_id(pack), {})
    return {"pack": _pack_id(pack), "file": _pack_file(pack), "domain": t.get("domain", ""),
            "label": t.get("label", _pack_id(pack)), "definition": t.get("definition", "")}


# ------------------------------------------------------------------ LLM 兜底复核
def _parse_json_loose(text: Optional[str]):
    if not text:
        return None
    s = str(text).strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.MULTILINE).strip()
    try:
        import json
        return json.loads(s)
    except Exception:
        import json
        m = re.search(r"\{[\s\S]*\}", s)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except Exception:
            return None


def _llm_prompt(result: ClassifyResult, zone: str, cands: List[str], cfg: dict) -> Tuple[str, str]:
    by_pid, _ = _type_maps(cfg)
    lines = []
    for pid in cands:
        t = by_pid[pid]
        pats = "、".join((t.get("title_patterns") or [])[:4])
        lines.append(f"- {pid}｜{t.get('label', pid)}：{t.get('definition', '')}（名称特征：{pats}）")
    system = (
        "你是银行与保险合同类型识别助手。请只根据【名称区文本】（合同首页标题区域）在候选类型中选出最匹配的主类型，"
        "确有必要时可加 1 个附加类型。\n"
        "硬性规则：\n"
        "1. primary 与 additional 只能从【候选类型】的英文 id 中选择；primary 必填；additional 可为空数组。\n"
        "2. evidence 必须逐字摘自【名称区文本】，不得改写、不得编造；无法判断时 primary 填空字符串。\n"
        "3. domain 只能是：保险 / 银行 / 混合 / 未知。\n"
        "4. 输出严格 JSON：{\"domain\":\"\",\"primary\":\"\",\"additional\":[],\"reason\":\"不超过60字\",\"evidence\":\"\"}"
    )
    user = (
        f"【候选类型】\n" + "\n".join(lines) +
        f"\n\n【名称区文本】\n{zone}\n\n请输出 JSON。"
    )
    return system, user


def llm_refine(result: ClassifyResult, zone: str, llm, only_if: str = "低",
               cfg: Optional[dict] = None) -> ClassifyResult:
    """低置信结果 → 一次受约束的模型复核。

    - 只在 gate=合同 且 confidence==only_if 时触发；不改写高置信结论。
    - 校验：primary/additional 必须在候选内且同域；evidence 必须逐字出现在名称区文本里。
    - 任一失败（模型关闭 / 异常 / 非法 JSON / 越界 / 引文回验失败）→ 原样返回规则结果。
    - 采纳后 confidence=中、needs_confirm=True、source="rule+llm"（仍由人工确认后才审查）。
    """
    if result.gate != "合同" or result.confidence != only_if:
        return result
    if llm is None or not getattr(llm, "enabled", False):
        return result
    try:
        cfg = cfg if cfg is not None else _get_cfg()
        if not cfg:
            return result
        by_pid, order = _type_maps(cfg)
        cands: List[str] = []
        for a in result.alternatives or []:
            p = _pack_id(a.get("pack", ""))
            if p in by_pid and p not in cands:
                cands.append(p)
        if not cands:
            if result.business_packs:
                cands = [p for p in result.business_packs if p in by_pid]
            elif result.domain in (cfg.get("domains") or {}):
                cands = [p for p in order if by_pid[p].get("domain") == result.domain]
            else:
                cands = list(order)
        if not cands:
            return result
        zone_raw = zone or (result.evidence or {}).get("zone", "")
        zone_n = _norm(zone_raw)
        if len(zone_n) < 2:
            return result
        key = hashlib.sha1((PROMPT_VERSION + "|" + zone_n + "|" + ",".join(cands)).encode("utf-8")).hexdigest()

        parsed = _LLM_CACHE.get(key)
        if parsed is None:
            system, user = _llm_prompt(result, zone_raw, cands, cfg)
            try:
                if hasattr(llm, "classify_contract"):
                    parsed = llm.classify_contract(system, user)
                elif hasattr(llm, "_chat"):
                    parsed = _parse_json_loose(llm._chat(system, user))
                else:
                    parsed = None
            except Exception:
                parsed = None
        if not isinstance(parsed, dict):
            return result

        primary = str(parsed.get("primary") or "").strip()
        if primary not in cands:
            return result
        add_raw = parsed.get("additional") or []
        if not isinstance(add_raw, list):
            return result
        dom_p = by_pid[primary].get("domain")
        additional: List[str] = []
        for x in add_raw:
            p = str(x).strip()
            if p and p != primary and p in cands and p not in additional and by_pid[p].get("domain") == dom_p:
                additional.append(p)
        ev_raw = str(parsed.get("evidence") or "").strip()
        if len(_norm(ev_raw)) < 2 or _norm(ev_raw) not in zone_n:
            return result

        _LLM_CACHE[key] = parsed
        chosen = [primary] + additional
        new = copy.deepcopy(result)
        new.business_packs = chosen
        new.primary = primary
        doms = {by_pid[p].get("domain") for p in chosen}
        if len(doms) == 1:
            new.domain = next(iter(doms))
        new.confidence = "中"
        new.needs_confirm = True
        new.source = "rule+llm"
        new.alternatives = []
        new.evidence = dict(result.evidence or {})
        new.evidence["rules"] = list(new.evidence.get("rules") or []) + ["L-01"]
        new.evidence["llm"] = {
            "primary": primary, "additional": additional,
            "reason": str(parsed.get("reason", ""))[:120], "evidence": ev_raw[:120],
        }
        new.packs = resolve_packs(new, cfg=cfg)
        return new
    except Exception:
        return result


# ------------------------------------------------------------------ 配置校验
def validate_contract_types(cfg: Optional[dict] = None, pack_list=None) -> Tuple[List[str], List[str]]:
    """校验 contract_types.yaml：返回 (problems, warnings)。业务包缺词表条目只告警不失败。"""
    problems: List[str] = []
    warnings: List[str] = []
    if cfg is None:
        path = TYPES_PATH
        if not os.path.exists(path):
            return ["contract_types.yaml 不存在"], []
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        except Exception as exc:
            return [f"contract_types.yaml 无法解析：{type(exc).__name__}: {exc}"], []
    plist = pack_list if pack_list is not None else list_packs()
    pmeta = {p["file"]: p for p in plist}
    if not cfg.get("version"):
        problems.append("contract_types: 缺少 version")

    g = cfg.get("gate") or {}
    for k in ("min_chars", "min_density", "min_ratio"):
        if not isinstance(g.get(k), (int, float)):
            problems.append(f"contract_types.gate: {k} 缺失或非数值")
    if not g.get("self_ref"):
        problems.append("contract_types.gate: 缺少 self_ref 词表")
    if not g.get("non_contract"):
        problems.append("contract_types.gate: 缺少 non_contract 词表")
    for pat in g.get("strip_patterns") or []:
        try:
            re.compile(pat)
        except re.error as exc:
            problems.append(f"contract_types.gate.strip_patterns 正则非法：{pat}（{exc}）")

    domains = cfg.get("domains") or {}
    if not domains:
        problems.append("contract_types: 缺少 domains")
    for dom, d in domains.items():
        gp = d.get("general_pack")
        if not gp or gp not in pmeta:
            problems.append(f"contract_types.domains.{dom}: general_pack 不存在（{gp}）")
        elif pmeta[gp].get("pack_type") != "通用":
            problems.append(f"contract_types.domains.{dom}: general_pack 不是通用包（{gp}）")
        if not d.get("strong_terms"):
            problems.append(f"contract_types.domains.{dom}: 缺少 strong_terms")

    types = cfg.get("types") or []
    if not types:
        problems.append("contract_types: 缺少 types")
    seen = set()
    for i, t in enumerate(types):
        pack = _pack_file(t.get("pack", ""))
        name = f"contract_types.types[{i}]({pack})"
        if not pack or pack not in pmeta:
            problems.append(f"{name}: pack 不存在于要点包目录")
            continue
        if pack in seen:
            problems.append(f"{name}: pack 重复配置")
        seen.add(pack)
        if t.get("domain") not in domains:
            problems.append(f"{name}: domain 不在 domains 中（{t.get('domain')}）")
        if pmeta[pack].get("domain") and t.get("domain") != pmeta[pack]["domain"]:
            problems.append(f"{name}: domain 与包元数据不一致（{t.get('domain')} vs {pmeta[pack]['domain']}）")
        if pmeta[pack].get("pack_type") != "业务":
            problems.append(f"{name}: 类型条目只能引用业务包（{pmeta[pack].get('pack_type')}）")
        if not t.get("label"):
            problems.append(f"{name}: 缺少 label")
        pats = t.get("title_patterns") or []
        if not pats:
            problems.append(f"{name}: 缺少 title_patterns")
        for pat in pats:
            try:
                re.compile(pat)
            except re.error as exc:
                problems.append(f"{name}: title_patterns 正则非法：{pat}（{exc}）")
        if len(set(t.get("strong_terms") or [])) < 3:
            problems.append(f"{name}: strong_terms 少于 3 个")
        if not t.get("core_terms"):
            problems.append(f"{name}: 缺少 core_terms")

    for j, r in enumerate(cfg.get("append_rules") or []):
        wp, ap = _pack_file(r.get("when_primary", "")), _pack_file(r.get("append", ""))
        if wp not in pmeta or ap not in pmeta:
            problems.append(f"contract_types.append_rules[{j}]: when_primary/append 指向不存在的包")
        if not (r.get("chapter_patterns") or []):
            problems.append(f"contract_types.append_rules[{j}]: 缺少 chapter_patterns")
        for pat in r.get("chapter_patterns") or []:
            try:
                re.compile(pat)
            except re.error as exc:
                problems.append(f"contract_types.append_rules[{j}]: 正则非法：{pat}（{exc}）")

    for p in plist:
        if p.get("pack_type") == "业务" and p["file"] not in seen:
            warnings.append(f"{p['file']}（{p['label']}）为业务包但未配置 contract_types 词表，不参与自动推荐（仍可手动勾选）")
    return problems, warnings
