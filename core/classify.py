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
AI_ROUTE_VERSION = "llm-select-v1"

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
    source: str = "rule"                    # rule | rule+llm | rule+ai | manual
    needs_confirm: bool = False             # True = 低置信/追加包/非合同：须人工确认后才能审查
    # AI 适用性判断：因产品形态/险种不适用而跳过的要点 [{id, reason, pack}]（仅 ai_route 填写）
    skip_checkpoints: List[dict] = field(default_factory=list)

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
    # 复合名称包含泛化词（如“机动车第三者责任保险”中含“责任保险”）：被更长名称命中完整包含的
    # 短命中不再算独立命中，避免泛化类型（财产/责任险）借子串抢占主类型。
    kept = [
        h for h in hits
        if not any(o is not h and o["pack"] != h["pack"]
                   and o["start"] <= h["start"] and h["end"] <= o["end"]
                   and (o["end"] - o["start"]) > (h["end"] - h["start"]) for o in hits)
    ]
    kept.sort(key=lambda h: (h["end"], h["start"]))
    return kept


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

    # ---- L0 通用类合同（只带通用包）：借记卡章程、个人开户/综合服务/结算账户协议等。
    # 这类文件不是信用卡领用合约，也不是借款/担保合同；按名称区关键词直接判域，不套业务包。
    for dom_name, dcfg in (cfg.get("domains") or {}).items():
        kw = next((k for k in (dcfg.get("general_only_keywords") or []) if k in zone), None)
        if kw:
            res.domain = dom_name
            res.primary = ""
            res.business_packs = []
            res.confidence = "高"
            res.needs_confirm = False
            ev["rules"].append("D-05")
            ev["notes"].append(f"名称区命中通用类合同特征「{kw}」：仅带{dom_name}通用包，不套业务包。")
            return _finish(res, cfg)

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
        p1_lines = [l.text for l in doc.lines if l.page == 1]
        if not "".join(p1_lines).strip() and doc.lines:
            first = min(l.page for l in doc.lines if not l.is_toc) if any(not l.is_toc for l in doc.lines) else doc.lines[0].page
            p1_lines = [l.text for l in doc.lines if l.page == first]
        page1 = "".join(p1_lines)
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


# ------------------------------------------------------------------ 按文件内容筛选要点包
def content_pack_filter(doc, pack_files: Iterable[str], cfg: Optional[dict] = None
                        ) -> Tuple[List[str], List[dict], dict]:
    """按**文件内容**筛选要点包：剔除与文件内容明显不符的包（错域 / 类型无内容支持）。

    判定直接复用 classify_document(doc) 的内容结论（门控 → 判域 → 名称命中 / 正文词频）：
    - 通用包：只保留与文件所属领域一致的通用包（银行合同剔除保险通用包 `common.yaml`，保险合同剔除
      `bank_general.yaml`；混合领域两者均保留）；
    - 业务包：只保留分类器按内容选中的业务包（business_packs）与正文候选（alternatives，弱支持）；
      其余同域业务包剔除并在原因中给出正文词频得分（T-08「正文无类型线索、仅通用包」时尊重人工所选同域业务包）；
    - 错域业务包一律剔除；
    - 非合同 / 文本不足 / 领域未知 / 识别降级：内容不足以判断，原样保留不剔除；
    - 不在 contract_types.yaml / 要点包目录中的未知包文件：不拦截。

    :return: (kept 保留文件列表（保持传入顺序）, dropped 剔除信息 [{file,pack,label,domain,reason}], info 判定摘要)
    """
    cfg = cfg if cfg is not None else (_get_cfg() or {})
    files: List[str] = []
    for f in pack_files or []:
        ff = _pack_file(f)
        if ff and ff not in files:
            files.append(ff)
    info = {"applied": False, "gate": "", "domain": "", "primary": "", "confidence": "",
            "rules": [], "note": "", "kept": list(files), "dropped": []}
    if not files or not cfg:
        info["note"] = "无可筛选的要点包或类型词表不可用"
        return list(files), [], info
    res = classify_document(doc, cfg)
    ev = res.evidence or {}
    rules = list(ev.get("rules") or [])
    info.update({"gate": res.gate, "domain": res.domain, "primary": res.primary,
                 "confidence": res.confidence, "rules": rules})
    if res.gate != "合同" or res.domain not in ("保险", "银行", "混合"):
        info["note"] = (f"文件内容未形成可判定的合同类型（门控={res.gate}，领域={res.domain}），"
                        "不做内容筛选，按所选要点包审查")
        return list(files), [], info

    by_pid, _ = _type_maps(cfg)
    plist = {p["file"]: p for p in list_packs()}
    domains = list(cfg.get("domains") or {})
    gen_dom = {str((cfg["domains"].get(d) or {}).get("general_pack") or ""): d
               for d in domains if (cfg["domains"].get(d) or {}).get("general_pack")}
    allowed_doms = ["保险", "银行"] if res.domain == "混合" else [res.domain]
    gen_ok = {f for f, d in gen_dom.items() if d in allowed_doms}
    chosen = set(res.business_packs or [])
    alt = {str(a.get("pack") or "") for a in (res.alternatives or []) if a.get("pack")}
    has_biz_evidence = bool(chosen or alt)
    t08_no_clue = ("T-08" in rules) and not has_biz_evidence  # 正文无类型线索：同域业务包尊重人工选择
    scores = ev.get("scores") or {}

    # 内容依据说明（写进剔除原因）
    bits = []
    th = ev.get("title_hits") or []
    terms = [h.get("term") for h in th if h.get("term")]
    if terms:
        bits.append("名称/正文命中「" + "、".join(dict.fromkeys(terms)) + "」")
    strong = ev.get("strong") or {}
    st = "、".join(f"{k}特征词 {len(v)} 种" for k, v in strong.items() if v)
    if st:
        bits.append(st)
    ev_txt = "，".join(bits) or "无显著领域特征"

    def _label(f: str) -> str:
        pid = _pack_id(f)
        return (by_pid.get(pid) or {}).get("label") or (plist.get(f) or {}).get("label") or pid

    def _domain(f: str) -> str:
        pid = _pack_id(f)
        if f in gen_dom:
            return gen_dom[f]
        t = by_pid.get(pid)
        if t:
            return str(t.get("domain") or "")
        return str((plist.get(f) or {}).get("domain") or "")

    kept: List[str] = []
    dropped: List[dict] = []
    for f in files:
        pid = _pack_id(f)
        lab, pdom = _label(f), _domain(f)
        if f in gen_dom:  # 通用包：按领域
            if f in gen_ok:
                kept.append(f)
            else:
                dropped.append({"file": f, "pack": pid, "label": lab, "domain": pdom,
                                "reason": f"文件内容判定为{res.domain}合同（{ev_txt}），不适用{pdom}通用包"})
            continue
        if pid in by_pid:  # 业务包
            if pid in chosen or pid in alt:
                kept.append(f)
            elif pdom not in allowed_doms:
                dropped.append({"file": f, "pack": pid, "label": lab, "domain": pdom,
                                "reason": f"文件内容判定为{res.domain}合同（{ev_txt}），不适用{pdom}业务包"})
            elif t08_no_clue:
                kept.append(f)
            else:
                sc = float(scores.get(pid, 0.0) or 0.0)
                dropped.append({"file": f, "pack": pid, "label": lab, "domain": pdom,
                                "reason": f"文件内容未体现该类型特征（名称未命中，正文词频 {sc} 分且不在识别候选内）"})
            continue
        kept.append(f)  # 未知包不拦截
    info.update({"applied": True, "kept": list(kept), "dropped": dropped})
    if t08_no_clue:
        info["note"] = "正文无具体类型线索（T-08）：仅校验领域，同域业务包按人工选择保留"
    return kept, dropped, info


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


# ------------------------------------------------------------------ AI 参与选包与适用性判断（可选项）
_CATALOG_CACHE: Dict[tuple, dict] = {}
_LOOSE_RE = re.compile(r"[\s，。；：、,.;:!?！？\"'“”‘’（）()《》〈〉【】\[\]{}·—\-…~|/\\]+")


def _loose_norm(s: str) -> str:
    return _LOOSE_RE.sub("", _norm(s)).lower()


def pack_catalog(cfg: Optional[dict] = None) -> Dict[str, dict]:
    """要点包目录（供 AI 选包/适用性判断）：{file: {id,label,domain,pack_type,definition,checkpoints}}。

    横跨文件按 mtime 缓存；词表/要点包改动后自动失效。
    """
    cfg = cfg if cfg is not None else (_get_cfg() or {})
    try:
        files = sorted(f for f in os.listdir(PACK_DIR) if f.endswith(".yaml"))
        key = (
            tuple((f, os.path.getmtime(os.path.join(PACK_DIR, f))) for f in files),
            os.path.getmtime(TYPES_PATH) if os.path.exists(TYPES_PATH) else 0.0,
        )
    except Exception:
        return {}
    if key in _CATALOG_CACHE:
        return _CATALOG_CACHE[key]
    by_pid, _ = _type_maps(cfg)
    try:
        plist = {p["file"]: p for p in list_packs()}
    except Exception:
        plist = {}
    cat: Dict[str, dict] = {}
    for f in files:
        meta = plist.get(f) or {}
        try:
            with open(os.path.join(PACK_DIR, f), "r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
        except Exception:
            continue
        pid = _pack_id(f)
        t = by_pid.get(pid, {})
        ptype = meta.get("pack_type") or ("通用" if pid in ("common", "bank_general") else "业务")
        cps = []
        for c in data.get("checkpoints") or []:
            cid = str(c.get("id") or "").strip()
            if cid:
                cps.append({
                    "id": cid,
                    "title": str(c.get("title") or "").strip(),
                    "level": str(c.get("level") or ""),
                    "method": str(c.get("method") or ""),
                })
        cat[f] = {
            "id": pid,
            "file": f,
            "label": t.get("label") or meta.get("label") or pid,
            "domain": t.get("domain") or meta.get("domain") or "",
            "pack_type": ptype,
            "definition": t.get("definition") or ("通用审查要点（适用该领域所有合同）" if ptype == "通用" else ""),
            "checkpoints": cps,
        }
    _CATALOG_CACHE[key] = cat
    return cat


def _doc_excerpts(doc, zone_chars: int = 900, body_chars: int = 3200) -> Tuple[str, str]:
    """给模型看的名称区（首页/开头）+ 正文摘录（去目录页）。"""
    lines = [l for l in (getattr(doc, "lines", None) or [])
             if not getattr(l, "is_toc", False) and str(getattr(l, "text", "") or "").strip()]
    if not lines:
        return "", ""
    if getattr(doc, "kind", "") == "docx":
        zone = "\n".join(l.text for l in lines[:14])[:zone_chars]
    else:
        zone = "\n".join(l.text for l in lines if l.page == 1)[:zone_chars] or "\n".join(l.text for l in lines[:14])[:zone_chars]
    body = "\n".join(l.text for l in lines)[:body_chars]
    return zone, body


def _route_prompt(result: ClassifyResult, zone: str, body: str, cat: dict) -> Tuple[str, str]:
    system = (
        "你是银行与保险合同审查的要点包选择助手。你的任务：根据合同名称区与正文摘录，从【要点包清单】中选出"
        "真正适用于本合同的业务包（0–3 个），并指出已选包（含该领域通用包）中因产品形态/险种不同而不适用的个别要点。\n"
        "硬性规则：\n"
        "1. packs 只能从【要点包清单】里“业务包”的英文 id（文件名去掉 .yaml）中选择；通用包由系统按领域自动带，"
        "不要在 packs 里写 common / bank_general。宁缺毋滥：只选合同自身性质确实对应的业务包，不得因“可能相关”多选。\n"
        "2. 判断必须依据合同自身内容（标题、险种/产品名称、责任结构、当事人角色），不要被文件名或规则推荐误导。"
        "例如：机动车辆保险只选 auto，不要再带 property_liability；银行借记卡章程/个人开户及综合服务协议属于银行通用类合同，"
        "packs 为空（由系统带 bank_general）；只有信用卡领用合约/章程才选 bank_creditcard；借款合同只有在正文含独立担保专章/"
        "担保条款时才追加 bank_guarantee。\n"
        "3. skip_checkpoints 只能列出“最终选中包（packs + 该领域通用包）”内的要点 id，且仅当该要点明确因产品形态/险种"
        "不适用（如分红型不适用万能险最低保证利率、投资连结险投资风险提示；财产险的保险价值/施救费/重复保险不适用于"
        "雇主责任险等责任险；非贷款合同不适用年化利率要点；驾乘意外险不查职业类别）。只是条款缺失、拿不准或可能有争议的"
        "不要列入（缺失由后续审查处理）。\n"
        "4. evidence 必须逐字摘自【名称区】或【正文摘录】，不得改写、不得编造；即使 packs 为空也要摘录能说明合同性质的原文。\n"
        "5. gate 只能是：合同（正式合同/条款/章程/协议等）| 非合同（判例、监管文书、公告、费率表等）。\n"
        "6. 输出严格 JSON：{\"gate\":\"合同|非合同\",\"domain\":\"保险|银行|混合|未知\",\"packs\":[\"auto\"],"
        "\"skip_checkpoints\":[{\"id\":\"ANN-002\",\"reason\":\"不超过40字\"}],\"reason\":\"不超过80字\",\"evidence\":\"逐字原文\"}"
    )
    parts = [
        "【规则识别参考（仅供参考，可以纠正）】",
        f"门控：{result.gate}；领域：{result.domain}；置信度：{result.confidence}；"
        f"规则推荐业务包：{'、'.join(result.business_packs or []) or '无'}",
    ]
    notes = [str(x) for x in ((result.evidence or {}).get("notes") or [])[:3]]
    if notes:
        parts.append("规则说明：" + "；".join(notes))
    parts.append("\n【要点包清单】")
    generals = [v for v in cat.values() if v["pack_type"] == "通用"]
    business = [v for v in cat.values() if v["pack_type"] != "通用"]
    for title, group in (("通用包（系统按领域自动带，不要在 packs 中选择）", generals),
                         ("业务包（packs 只能从以下 id 中选择）", business)):
        parts.append("■ " + title)
        for v in group:
            cps_txt = "；".join(f"{c['id']} {c['title']}" for c in v["checkpoints"])
            parts.append(f"- {v['id']}［{v['domain']}］{v['label']}：{v['definition']}\n  要点：{cps_txt}")
    parts.append("\n【名称区（合同开头）】\n" + (zone or "（空）"))
    parts.append("\n【正文摘录】\n" + (body or "（空）"))
    parts.append("\n请输出 JSON。")
    return system, "\n".join(parts)


def _match_source_quote(raw: str, src_norm: str, src_loose: str) -> str:
    """引文回验：整句或分句必须能在全文中逐字找到；返回命中的片段，失败返回空串。

    容忍模型引文首尾多带的引号/书名号/括号，以及标点/空白差异（宽松口径）；分句时整句、句号分句
    按 4 字、逗号/顿号分句按 8 字起判，避免仅凭通用短词通过。
    """
    raw = (raw or "").strip().strip("“”\"'‘’《》〈〉()（）[]【】 \t\n")
    if not raw:
        return ""

    def _hit(frag: str, min_n: int) -> bool:
        f = frag.strip("“”\"'‘’《》〈〉()（）[]【】 \t\n")
        fn = _norm(f)
        return len(fn) >= min_n and (fn in src_norm or (len(fn) >= max(min_n, 6) and _loose_norm(f) in src_loose))

    # 省略号拼接引文（如“甲……乙……”）：要求每个片段均逐字存在于原文，才视为通过
    ell = [x.strip() for x in re.split(r"[…⋯]+|\.{3,}", raw) if x.strip()]
    if len(ell) >= 2:
        if all(_hit(x, 4) for x in ell):
            return "……".join(ell)[:200]
    cands = [(raw, 4)]
    cands += [(x.strip(), 4) for x in re.split(r"[；;。\n]", raw) if x.strip()]
    cands += [(x.strip(), 8) for x in re.split(r"[，,、：:]", raw) if x.strip()]
    for frag, min_n in cands:
        frag = frag.strip("“”\"'‘’《》〈〉()（）[]【】 \t\n")
        fn = _norm(frag)
        if len(fn) >= min_n and (fn in src_norm or (len(fn) >= max(min_n, 6) and _loose_norm(frag) in src_loose)):
            return frag
    return ""


def _ai_meta(result: ClassifyResult, info: dict) -> ClassifyResult:
    """AI 选包未被采纳（调用失败/输出非法/引文回验失败）→ 规则结果原样保留，仅记录原因。"""
    new = copy.deepcopy(result)
    ev = dict(result.evidence or {})
    ev["ai"] = info
    new.evidence = ev
    return new


def ai_route(doc, result: ClassifyResult, llm, cfg: Optional[dict] = None) -> ClassifyResult:
    """AI 参与选包与适用性判断（侧栏可选项；在规则结果基础上复核，可纠正错选/漏选/多选）。

    - 输入：合同名称区 + 正文摘录 + 全部要点包目录（业务包定义与要点标题）+ 规则参考；
    - 输出校验：packs 必须是目录内业务包 id；skip_checkpoints 必须属于最终选中包（含领域通用包）；
      evidence 必须逐字来自名称区/正文摘录；任一关键项失败/模型不可用 → 退回规则结果（evidence.ai.ok=False）。
    - 与规则一致：保留原置信度与确认状态，source=rule+ai；
      与规则不一致（含非合同→合同、空包→业务包）：置信度中、needs_confirm=True、source=rule+ai（仍由人工确认）。
    """
    if llm is None or not getattr(llm, "enabled", False):
        return result
    try:
        if result.gate == "文本不足":
            return result
        cfg = cfg if cfg is not None else _get_cfg()
        if not cfg:
            return result
        zone, body = _doc_excerpts(doc)
        # 短文档（≤9000 字）直接给全文摘录，避免引文落在未给模型的段落；回验始终以全文为准
        full_txt = "\n".join(
            str(l.text) for l in (getattr(doc, "lines", None) or [])
            if not getattr(l, "is_toc", False) and str(getattr(l, "text", "") or "").strip())
        if 0 < len(_norm(full_txt)) <= 9000:
            body = full_txt[:9000]
        src = full_txt or ((zone or "") + "\n" + (body or ""))
        src_norm = _norm(src)
        if len(src_norm) < 30:
            return result
        cat = pack_catalog(cfg)
        if not cat:
            return result
        system, user = _route_prompt(result, zone, body, cat)
        key = "route|" + AI_ROUTE_VERSION + "|" + hashlib.sha1(
            (system + "||" + user).encode("utf-8")).hexdigest()
        parsed = _LLM_CACHE.get(key)
        if parsed is None:
            try:
                if hasattr(llm, "route_packs"):
                    parsed = llm.route_packs(system, user)
                elif hasattr(llm, "_chat"):
                    parsed = _parse_json_loose(llm._chat(system, user))
                else:
                    parsed = None
            except Exception as exc:
                parsed = None
                err = f"{type(exc).__name__}: {exc}"
            else:
                err = str(getattr(llm, "last_error", "") or "")
            if isinstance(parsed, dict):
                _LLM_CACHE[key] = parsed
            if not isinstance(parsed, dict):
                return _ai_meta(result, {"ok": False, "error": (err or "模型未返回有效 JSON")[:160]})
        else:
            err = ""

        # ---- gate / domain / packs 校验
        gate_raw = str(parsed.get("gate") or "").strip()
        if gate_raw not in ("合同", "非合同"):
            return _ai_meta(result, {"ok": False, "error": f"gate 非法（{gate_raw[:20]}），已退回规则结果"})
        gate = gate_raw
        if "packs" not in parsed or not isinstance(parsed.get("packs"), list):
            return _ai_meta(result, {"ok": False, "error": "缺少 packs 数组，已退回规则结果"})
        chosen: List[str] = []
        if gate == "合同":
            for x in parsed.get("packs") or []:
                pid = _pack_id(str(x or "").strip())
                meta = cat.get(_pack_file(pid))
                if meta and meta["pack_type"] != "通用" and pid not in chosen:
                    chosen.append(pid)
            chosen = chosen[:3]
            if chosen:
                dom0 = cat[_pack_file(chosen[0])]["domain"]
                chosen = [p for p in chosen if cat[_pack_file(p)]["domain"] == dom0]
                domain = dom0
            else:
                dom_raw = str(parsed.get("domain") or "").strip()
                if dom_raw in (cfg.get("domains") or {}):
                    domain = dom_raw
                elif result.domain in (cfg.get("domains") or {}):
                    domain = result.domain
                else:
                    return _ai_meta(result, {"ok": False,
                                             "error": f"gate=合同 但 domain 非法（{dom_raw[:12]}）且无业务包，已退回规则结果"})
        else:
            chosen = []
            domain = "未知"

        # ---- 引文回验
        ev_raw = str(parsed.get("evidence") or "").strip()
        ev_hit = _match_source_quote(ev_raw, src_norm, _loose_norm(src))
        if not ev_hit:
            return _ai_meta(result, {"ok": False, "error": "引文回验未通过（evidence 并非名称区/正文原文），已退回规则结果"})

        # ---- skip_checkpoints 校验（只能是最终选中包 + 该领域通用包的要点）
        allowed_files: List[str] = []
        if gate == "合同":
            allowed_files = [_pack_file(p) for p in chosen]
            gp = ((cfg.get("domains") or {}).get(domain) or {}).get("general_pack")
            if gp and gp not in allowed_files:
                allowed_files.append(gp)
        skip_out: List[dict] = []
        seen_skip = set()
        for item in parsed.get("skip_checkpoints") or []:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id") or "").strip()
            reason = str(item.get("reason") or "").strip()[:80]
            if not cid or not reason or cid in seen_skip:
                continue
            hit = next((f for f in allowed_files
                        if any(c["id"] == cid for c in cat.get(f, {}).get("checkpoints", []))), "")
            if not hit:
                continue
            skip_out.append({"id": cid, "reason": reason, "pack": hit})
            seen_skip.add(cid)
            if len(skip_out) >= 20:
                break

        # ---- 融合：与规则一致则保留原置信度；不一致则降为“中置信、须人工确认”
        rule_b = list(result.business_packs or [])
        same = (gate == result.gate and domain == result.domain and set(chosen) == set(rule_b))
        new = copy.deepcopy(result)
        new.gate = gate
        new.domain = domain
        new.business_packs = chosen if gate == "合同" else []
        new.primary = new.business_packs[0] if new.business_packs else ""
        new.skip_checkpoints = skip_out if gate == "合同" else []
        new.packs = resolve_packs(new, cfg=cfg)
        changed = not same
        if changed:
            new.confidence = "中"
            new.needs_confirm = True
        new.source = "rule+ai"
        ev = dict(result.evidence or {})
        ev["rules"] = list(ev.get("rules") or []) + (["A-02"] if changed else ["A-01"])
        reason = str(parsed.get("reason") or "").strip()[:160]
        ev["ai"] = {
            "ok": True, "gate": gate_raw, "domain": str(parsed.get("domain") or ""),
            "packs": list(chosen), "skip_checkpoints": skip_out, "reason": reason,
            "evidence": ev_hit[:160], "changed": changed,
            "rule_gate": result.gate, "rule_domain": result.domain, "rule_packs": rule_b,
        }
        notes = list(ev.get("notes") or [])
        by_label = {v["id"]: v["label"] for v in cat.values()}
        if changed:
            old_label = "、".join(by_label.get(p, p) for p in rule_b) or ("非合同/未识别" if result.gate != "合同" else "仅通用包")
            new_label = "、".join(by_label.get(p, p) for p in new.business_packs) or (
                "仅通用包" if new.packs else "无要点包")
            notes.append(f"AI 调整选包：{old_label} → {new_label}（{reason or '模型判断'}；置信度降为中，须人工确认）。")
        else:
            notes.append(f"AI 复核选包：与规则一致（{reason or '模型确认'}）。")
        if skip_out:
            notes.append("AI 判定不适用要点：" + "、".join(f"{x['id']}（{x['reason']}）" for x in skip_out[:6])
                         + ("…" if len(skip_out) > 6 else ""))
        ev["notes"] = notes
        new.evidence = ev
        # AI 把业务包清空时，把规则原选作为一键回退候选
        if changed and rule_b and not new.business_packs:
            alts = list(result.alternatives or [])
            pid = result.primary or rule_b[0]
            if not any(_pack_id(a.get("pack", "")) == pid for a in alts):
                alts.insert(0, {"pack": pid, "score": 0.0, "source": "rule", "reason": "规则原推荐",
                                "label": by_label.get(pid, pid)})
            new.alternatives = alts
        return new
    except Exception as exc:
        return _ai_meta(result, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]})


# ------------------------------------------------------------------ LLM 通读全文选包（唯一自动选包路径）
LLM_SELECT_SYSTEM = (
    "你是银行与保险合同审查的合同内容选包助手。请通读给出的合同正文内容，判断它是否属于正式合同、所属领域，"
    "并从【要点包清单】中选择真正适用于本合同的业务包（0–3 个），同时可列出因产品形态/险种不同而不适用的个别要点。\n"
    "硬性规则：\n"
    "1. 必须依据合同正文本身判断（标题、当事人、权利义务、保险责任/借款/信用卡条款、产品名称与条款结构等），"
    "不得依据文件名或猜测；不要假设未在正文出现的内容。\n"
    "2. packs 只能从【要点包清单】里“业务包”的英文 id（文件名去掉 .yaml）中选择；通用包（common / bank_general）"
    "由系统随领域自动附带，不要写进 packs。宁缺毋滥：只选正文确实对应的业务包，最多 3 个；同一合同只能选同一领域业务包。\n"
    "   示例：机动车辆保险只选 auto，不要再选 property_liability；银行借记卡章程/个人开户及综合服务协议/借记卡章程等"
    "属于银行通用合同，packs 可为空（由系统带 bank_general）；只有信用卡领用合约/信用卡章程才选 bank_creditcard；"
    "借款合同仅在正文有独立担保专章/担保条款时才追加 bank_guarantee。\n"
    "3. gate 只能是“合同”或“非合同”（判例、监管处罚文书、公告、费率表等为非合同）。gate=合同 时 domain 必须是"
    "配置中的领域（保险 / 银行）；gate=非合同 时 domain 填“未知”且 packs 为空数组。\n"
    "4. skip_checkpoints 只能列出最终选中包（packs + 该领域通用包）内的要点 id，且仅在明确因产品形态/险种不适用时"
    "填写（只是条款缺失、拿不准或有争议的不要写，交后续审查）。\n"
    "5. evidence 必须逐字摘自【合同内容】原文（可摘 1–2 句，合计不超过 160 字），不得改写、拼接、编造；"
    "即使 gate=非合同 或 packs 为空，也必须给出能说明合同性质/产品类型/非合同属性的原文。\n"
    "6. 输出严格 JSON：{\"gate\":\"合同|非合同\",\"domain\":\"保险|银行|混合|未知\",\"packs\":[\"auto\"],"
    "\"skip_checkpoints\":[{\"id\":\"GEN-006\",\"reason\":\"不超过40字\"}],\"reason\":\"不超过100字\",\"evidence\":\"逐字原文\"}"
)

_LLM_SELECT_CACHE_PREFIX = "llmselect|"


def _full_contract_content(doc) -> str:
    """合同正文全文（剔除目录页/目录行与置顶摘要页，保留条款正文顺序）。"""
    try:
        lines = list(doc.body_lines)
    except Exception:
        lines = [l for l in (getattr(doc, "lines", None) or []) if not getattr(l, "is_toc", False)]
    return "\n".join(str(getattr(l, "text", "") or "") for l in lines
                     if str(getattr(l, "text", "") or "").strip())


def _select_catalog_text(cat: dict) -> str:
    generals = [v for v in cat.values() if v["pack_type"] == "通用"]
    business = [v for v in cat.values() if v["pack_type"] != "通用"]
    parts = []
    for title, group in (("通用包（系统按领域自动带，不要在 packs 中选择）", generals),
                         ("业务包（packs 只能从以下 id 中选择）", business)):
        parts.append("■ " + title)
        for v in group:
            cps_txt = "；".join(f"{c['id']} {c['title']}" for c in v["checkpoints"])
            parts.append(f"- {v['id']}［{v['domain']}］{v['label']}：{v['definition']}\n  要点：{cps_txt}")
    return "\n".join(parts)


def _llm_max_ctx(llm) -> int:
    try:
        router = getattr(llm, "router", None)
        p = router.primary_provider() if router is not None and hasattr(router, "primary_provider") else None
        mc = int(getattr(p, "max_ctx", 0) or 0) if p is not None else 0
        return mc if mc > 512 else 32768
    except Exception:
        return 32768


def _split_contract_chunks(text: str, max_chars: int) -> List[str]:
    """按行边界把合同正文切成不超过 max_chars 字符的片段（保序、尽量不拆行）。"""
    max_chars = max(1200, int(max_chars))
    out: List[str] = []
    cur: List[str] = []
    used = 0
    for line in text.splitlines():
        ln = line
        while len(ln) > max_chars:
            if cur:
                out.append("\n".join(cur)); cur, used = [], 0
            out.append(ln[:max_chars])
            ln = ln[max_chars:]
        add = len(ln) + 1
        if cur and used + add > max_chars:
            out.append("\n".join(cur)); cur, used = [], 0
        cur.append(ln); used += add
    if cur:
        out.append("\n".join(cur))
    return out or [""]


def _call_llm_route_cached(llm, system: str, user: str) -> Tuple[Optional[Dict], str]:
    """调用模型选包接口（带进程内缓存）；返回 (dict|None, error)。"""
    key = _LLM_SELECT_CACHE_PREFIX + AI_ROUTE_VERSION + "|" + hashlib.sha1(
        (system + "||" + user).encode("utf-8")).hexdigest()
    if key in _LLM_CACHE:
        return _LLM_CACHE[key], ""
    err = ""
    parsed = None
    try:
        if hasattr(llm, "route_packs"):
            parsed = llm.route_packs(system, user)
        elif hasattr(llm, "_chat"):
            parsed = _parse_json_loose(llm._chat(system, user))
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    else:
        err = str(getattr(llm, "last_error", "") or "")
    if isinstance(parsed, dict):
        _LLM_CACHE[key] = parsed
        return parsed, ""
    return None, (err or "模型未返回有效 JSON")


def _llm_select_fail(doc, msg: str, gate: str = "存疑") -> ClassifyResult:
    """LLM 选包失败：不退回离线规则匹配；返回失败结果要求重试或人工选包。"""
    note = f"大模型选包失败：{msg}；未回退到离线词表/词频匹配，请重试或改用手动指定要点包。"
    return ClassifyResult(
        domain="未知", gate=gate, business_packs=[], packs=[], primary="",
        confidence="低", needs_confirm=True, source="llm",
        evidence={"ai": {"ok": False, "error": msg},
                  "rules": [], "notes": [note]},
    )


def llm_select_packs(doc, llm, cfg: Optional[dict] = None, *,
                     content_override: Optional[str] = None) -> ClassifyResult:
    """让大模型通读合同内容选择要点包（不使用离线词表/词频匹配，失败也不回退规则结果）。

    - 输入：合同正文全文（剔除目录/置顶摘要）+ 12 个要点包目录；
      文本超过模型上下文预算时，先按段逐段通读（每段均由模型阅读并给出判断/引文），
      再汇总分段结果做最终选包（仍以全文原文做引文回验）；
    - 校验：gate/domain/packs 合法、业务包落在一级目录内、引文逐字出自合同正文、skip 要点白名单；
    - 返回：source="llm"（界面/CLI 显示「大模型选包」），evidence.ai 记录 ok/mode/chunks/reason/evidence；
      失败时 gate="存疑"（文本过短为"文本不足"）、无要点包、needs_confirm=True，由人工重试或手选。
    """
    try:
        if cfg is None:
            cfg = _get_cfg()
        if not cfg:
            return _llm_select_fail(doc, "类型配置 contract_types.yaml 不可用")
        if llm is None or not getattr(llm, "enabled", False):
            return _llm_select_fail(doc, "未启用大模型（请启用大模型并开启“由模型读取合同内容选包”，或切换手动指定）")
        full = content_override if content_override is not None else _full_contract_content(doc)
        src_norm_base = _norm(full)
        if len(src_norm_base) < 30:
            return _llm_select_fail(doc, "合同正文文本不足（少于 30 个有效字符），无法选包", gate="文本不足")
        cat = pack_catalog(cfg)
        if not cat:
            return _llm_select_fail(doc, "要点包目录为空")
        cat_text = _select_catalog_text(cat)
        max_ctx = _llm_max_ctx(llm)
        budget = max(1800, int(max_ctx * 0.8) - len(LLM_SELECT_SYSTEM) - len(cat_text) - 1400)
        mode, parsed, err = "fulltext", None, ""
        n_chunks = 1
        if len(full) <= budget:
            user = (f"【要点包清单】\n{cat_text}\n\n"
                    f"【合同内容】（正文全文，共 {len(full)} 字）\n{full}\n\n"
                    "请通读合同内容后输出 JSON（packs 只能选业务包 id；evidence 必须逐字来自合同内容）。")
            parsed, err = _call_llm_route_cached(llm, LLM_SELECT_SYSTEM, user)
        else:
            mode = "chunked"
            chunk_budget = max(2500, int(max_ctx * 0.55) - len(LLM_SELECT_SYSTEM) - 900)
            chunks = _split_contract_chunks(full, chunk_budget)
            n_chunks = len(chunks)
            notes_parts: List[str] = []
            chunk_fail = ""
            for ci, ch in enumerate(chunks, start=1):
                c_sys = (
                    "你是合同内容选包助手。本次读取的是合同正文全文的第 " + str(ci) + "/" + str(n_chunks) +
                    " 段；请只通读本段内容，输出 JSON：{\"gate\":\"合同|非合同\",\"domain\":\"保险|银行|混合|未知\","
                    "\"packs\":[\"本段可判断出的业务包 id，可空\"],\"skip_checkpoints\":[],"
                    "\"reason\":\"本段体现的合同性质/产品类型/险种线索摘要（不超过80字）\","
                    "\"evidence\":\"本段逐字原文引文（不超过120字）\"}。\n"
                    "evidence 必须逐字摘自本段原文；packs 无把握可给空数组；最终选择由后续综合全文决定。"
                )
                c_user = (f"【合同内容】（第 {ci}/{n_chunks} 段，共 {len(ch)} 字）\n{ch}\n\n"
                          "请通读本段后输出 JSON。")
                cp, cerr = _call_llm_route_cached(llm, c_sys, c_user)
                if not isinstance(cp, dict):
                    chunk_fail = f"第 {ci}/{n_chunks} 段通读失败：{cerr or '模型无有效响应'}"
                    break
                cq = str(cp.get("evidence") or "").strip()
                cq_ok = _match_source_quote(cq, src_norm_base, _loose_norm(full))
                notes_parts.append(
                    f"[第 {ci}/{n_chunks} 段] gate={cp.get('gate') or '—'} domain={cp.get('domain') or '—'} "
                    f"packs={'、'.join(str(x) for x in (cp.get('packs') or []) if str(x).strip()) or '无'}；"
                    f"摘要：{str(cp.get('reason') or '').strip()[:160]}；"
                    f"引文：{cq_ok or '（本段引文未通过逐字回验，仅作参考）'}")
                if n_chunks > 8 and ci == 8:
                    notes_parts.append(f"（其余 {n_chunks - 8} 段已通读，略）")
            if chunk_fail:
                return _llm_select_fail(doc, chunk_fail)
            final_user = (f"【要点包清单】\n{cat_text}\n\n"
                          f"【分段通读结果】（模型已逐段通读合同全文共 {n_chunks} 段，以下为各段判断与原文引文）\n"
                          + "\n".join(notes_parts) +
                          "\n\n请综合以上全文分段通读结果，最终选择适用于本合同的业务包；"
                          "evidence 必须逐字摘自合同原文（可引用上文任一段引文或合同原句），输出 JSON。")
            parsed, err = _call_llm_route_cached(llm, LLM_SELECT_SYSTEM, final_user)
        if not isinstance(parsed, dict):
            return _llm_select_fail(doc, err or "模型未返回有效 JSON")

        # ---------------- 校验 gate / domain / packs / 引文 / skip
        gate_raw = str(parsed.get("gate") or "").strip()
        if gate_raw not in ("合同", "非合同"):
            return _llm_select_fail(doc, f"gate 非法（{gate_raw[:20] or '空'}）")
        gate = gate_raw
        chosen: List[str] = []
        if gate == "合同":
            if not isinstance(parsed.get("packs"), list):
                return _llm_select_fail(doc, "gate=合同 但缺少 packs 数组")
            for x in parsed.get("packs") or []:
                pid = _pack_id(str(x or "").strip())
                meta = cat.get(_pack_file(pid))
                if meta and meta["pack_type"] != "通用" and pid not in chosen:
                    chosen.append(pid)
            chosen = chosen[:3]
            if chosen:
                dom0 = cat[_pack_file(chosen[0])]["domain"]
                chosen = [p for p in chosen if cat[_pack_file(p)]["domain"] == dom0]
                domain = dom0
            else:
                d_raw = str(parsed.get("domain") or "").strip()
                valid_doms = list((cfg.get("domains") or {}).keys())
                if d_raw in valid_doms:
                    domain = d_raw
                else:
                    return _llm_select_fail(
                        doc, f"gate=合同 且 packs 为空时 domain 必须是 {'/'.join(valid_doms)}（模型返回：{d_raw[:12] or '空'}）")
        else:
            chosen = []
            domain = "未知"

        ev_raw = str(parsed.get("evidence") or "").strip()
        ev_hit = _match_source_quote(ev_raw, src_norm_base, _loose_norm(full))
        if not ev_hit:
            # 引文回验失败：重试一次（附提醒，缓存键不同）
            if mode == "fulltext":
                retry_user = (f"【要点包清单】\n{cat_text}\n\n【合同内容】（正文全文，共 {len(full)} 字）\n{full}\n\n"
                              "上一轮 evidence 未能逐字在【合同内容】中定位；本次 evidence 必须原样连续摘录合同原文"
                              "（不得改写、拼接、省略或加省略号），输出 JSON。")
                parsed2, err2 = _call_llm_route_cached(llm, LLM_SELECT_SYSTEM, retry_user)
                if isinstance(parsed2, dict):
                    ev_hit = _match_source_quote(str(parsed2.get("evidence") or "").strip(),
                                                 src_norm_base, _loose_norm(full))
                    if ev_hit:
                        parsed = parsed2
            if not ev_hit:
                return _llm_select_fail(doc, "evidence 引文回验未通过（并非合同正文逐字原文）")

        allowed_files: List[str] = []
        if gate == "合同":
            allowed_files = [_pack_file(p) for p in chosen]
            gp = ((cfg.get("domains") or {}).get(domain) or {}).get("general_pack")
            if gp and gp not in allowed_files:
                allowed_files.append(gp)
        skip_out: List[dict] = []
        seen = set()
        for item in parsed.get("skip_checkpoints") or []:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id") or "").strip()
            reason = str(item.get("reason") or "").strip()[:80]
            if not cid or not reason or cid in seen:
                continue
            hit = next((f for f in allowed_files
                        if any(c["id"] == cid for c in cat.get(f, {}).get("checkpoints", []))), "")
            if not hit:
                continue
            skip_out.append({"id": cid, "reason": reason, "pack": hit})
            seen.add(cid)
            if len(skip_out) >= 20:
                break

        res = ClassifyResult(
            domain=domain, gate=gate,
            business_packs=chosen if gate == "合同" else [],
            primary=(chosen[0] if chosen and gate == "合同" else ""),
            confidence=("高" if gate == "合同" else "低"),
            needs_confirm=(gate != "合同"),
            source="llm",
            skip_checkpoints=skip_out if gate == "合同" else [],
        )
        res.packs = resolve_packs(res, cfg=cfg)
        reason = str(parsed.get("reason") or "").strip()[:160]
        notes = [
            f"要点包由大模型通读合同内容后选择（{'分段全文通读 ' + str(n_chunks) + ' 段' if mode == 'chunked' else '正文全文'}，"
            "未使用离线词表/词频匹配）。"
            + (f" 选包理由：{reason}" if reason else "")
        ]
        if skip_out:
            notes.append("模型判定不适用要点：" + "、".join(f"{x['id']}（{x['reason']}）" for x in skip_out[:6])
                         + ("…" if len(skip_out) > 6 else ""))
        res.evidence = {
            "ai": {
                "ok": True, "mode": mode, "chunks": n_chunks, "gate": gate, "domain": domain,
                "packs": list(res.business_packs), "skip_checkpoints": skip_out,
                "reason": reason, "evidence": ev_hit[:200], "changed": False,
                "source": "llm_full_contract",
            },
            "llm_select": {"content_chars": len(full), "chunked": mode == "chunked", "chunks": n_chunks},
            "rules": [],
            "notes": notes,
        }
        return res
    except Exception as exc:
        return _llm_select_fail(doc, f"{type(exc).__name__}: {exc}")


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
