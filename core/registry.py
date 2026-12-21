"""要点包 / 法规库装载（兼容 schema v1 与 v2）。

schema v2（2026-12 起用于银行合同要点包）：
  包级：pack_id / pack_name / pack_type(通用|业务) / version / status / effective / owner /
        updated / changelog / domain / applies_to
  要点级：在原字段外增加 scope / source(人工|提炼) / reviewed_by
旧版（保险）要点包没有 v2 字段，装载时按文件名补默认值，行为与之前完全一致。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List

import yaml

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
REG_PATH = os.path.join(DATA_DIR, "regulations.yaml")
PACK_DIR = os.path.join(DATA_DIR, "checkpoints")

PACK_LABELS = {
    # 保险（schema v1）
    "common.yaml": "通用条款合规",
    "critical_illness.yaml": "重大疾病保险",
    "medical.yaml": "医疗保险",
    "accident.yaml": "意外伤害保险",
    "life.yaml": "人寿保险",
    "annuity.yaml": "年金/分红/万能/投连",
    "auto.yaml": "机动车辆保险",
    "property_liability.yaml": "财产险/责任险",
    # 银行（schema v2）
    "bank_general.yaml": "银行合同通用条款",
    "bank_loan.yaml": "银行借款合同",
    "bank_guarantee.yaml": "银行担保合同",
    "bank_creditcard.yaml": "银行信用卡合同",
}

VALID_METHODS = {
    "numeric", "keyword_present", "keyword_absent", "highlight",
    "pair_conflict", "pattern_flag", "definition_scan", "statute_limitation", "llm",
}
VALID_LEVELS = {"红线", "高", "中", "提示"}
VALID_PACK_TYPES = {"通用", "业务"}


@dataclass
class Regulation:
    id: str
    name: str
    article: str
    issuer: str = ""
    doc_no: str = ""
    level: str = ""
    effective: str = ""
    verified: bool = False
    verify_note: str = ""
    url: str = ""
    text: str = ""
    applies_to: List[str] = field(default_factory=list)
    key_points: List[str] = field(default_factory=list)

    @property
    def citation(self) -> str:
        if "《" in self.name:  # 名称本身含书名号（司法解释），不再套一层
            return f"{self.name} {self.article}".strip()
        return f"《{self.name}》{self.article}" if self.article else f"《{self.name}》"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "citation": self.citation,
            "name": self.name,
            "article": self.article,
            "issuer": self.issuer,
            "doc_no": self.doc_no,
            "level": self.level,
            "effective": self.effective,
            "verified": self.verified,
            "verify_note": self.verify_note,
            "url": self.url,
            "text": self.text,
        }


def load_regulations(path: str = REG_PATH) -> Dict[str, Regulation]:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    regs: Dict[str, Regulation] = {}
    for item in data.get("regulations", []):
        r = Regulation(
            id=item["id"],
            name=item.get("name", ""),
            article=item.get("article", ""),
            issuer=item.get("issuer", ""),
            doc_no=item.get("doc_no", ""),
            level=item.get("level", ""),
            effective=str(item.get("effective", "")),
            verified=bool(item.get("verified", False)),
            verify_note=item.get("verify_note", ""),
            url=item.get("url", ""),
            text=(item.get("text") or "").strip(),
            applies_to=item.get("applies_to") or [],
            key_points=item.get("key_points") or [],
        )
        regs[r.id] = r
    return regs


def _meta(fn: str, data: dict) -> dict:
    """读取要点包头；旧包缺字段时按文件名给默认值（不改变旧包含义）。"""
    stem = os.path.splitext(fn)[0]
    pack_name = data.get("pack_name") or data.get("pack") or PACK_LABELS.get(fn, fn)
    if "pack_type" in data:
        pack_type = data.get("pack_type") or "业务"
    else:
        pack_type = "通用" if stem in ("common", "bank_general") else "业务"
    return {
        "file": fn,
        "pack_id": data.get("pack_id") or stem,
        "pack": pack_name,
        "pack_name": pack_name,
        "label": PACK_LABELS.get(fn, pack_name),
        "domain": data.get("domain") or ("银行" if stem.startswith("bank_") else "保险"),
        "pack_type": pack_type,
        "version": str(data.get("version", "")),
        "status": data.get("status") or "正式",
        "effective": str(data.get("effective", "")),
        "owner": data.get("owner", ""),
        "updated": str(data.get("updated", "")),
        "changelog": data.get("changelog") or [],
        "schema": "v2" if "pack_id" in data else "v1",
        "count": len(data.get("checkpoints") or []),
        "applies_to": data.get("applies_to") or [],
        "path": os.path.join(PACK_DIR, fn),
    }


def list_packs() -> List[dict]:
    out = []
    for fn in sorted(os.listdir(PACK_DIR)):
        if not fn.endswith(".yaml"):
            continue
        with open(os.path.join(PACK_DIR, fn), "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        out.append(_meta(fn, data))
    return out


def load_checkpoints(files: List[str], regs: Dict[str, Regulation]) -> List[dict]:
    """按 pack 文件装载要点，并解析依据；依据 id 不存在时标记为断链。"""
    out: List[dict] = []
    for path in files:
        if not os.path.exists(path):
            path = os.path.join(PACK_DIR, os.path.basename(path))
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        meta = _meta(os.path.basename(path), data)
        for cp in data.get("checkpoints") or []:
            cp = dict(cp)
            cp["_pack"] = meta["pack_name"]
            cp["_pack_id"] = meta["pack_id"]
            cp["_pack_type"] = meta["pack_type"]
            cp["_pack_status"] = meta["status"]
            cp["_domain"] = meta["domain"]
            cp["_file"] = meta["file"]
            resolved, broken = [], []
            for rid in cp.get("basis") or []:
                if rid in regs:
                    resolved.append(regs[rid].to_dict())
                else:
                    broken.append(rid)
            cp["_basis"] = resolved
            cp["_basis_broken"] = broken
            out.append(cp)
    return out


def validate_pack_data(fn: str, data: dict, regs: Dict[str, Regulation],
                       seen_ids: Dict[str, str] = None, schema: str = None) -> List[str]:
    """校验单个要点包数据（dict）；返回问题列表。供 validate_packs 与草稿/审批前校验共用。"""
    problems: List[str] = []
    seen_ids = seen_ids if seen_ids is not None else {}
    if schema is None:
        schema = "v2" if isinstance(data, dict) and "pack_id" in data else "v1"
    if not isinstance(data, dict):
        return [f"{fn}: YAML 根节点必须是映射（mapping）"]
    cps = data.get("checkpoints") or []
    if not isinstance(cps, list) or not cps:
        return [f"{fn}: checkpoints 缺失或为空"]
    if schema == "v2":
        for k in ("pack_id", "pack_name", "pack_type", "version", "status", "effective", "owner", "changelog"):
            if not data.get(k):
                problems.append(f"{fn}: 缺少包级字段 {k}")
        if data.get("pack_type") not in VALID_PACK_TYPES:
            problems.append(f"{fn}: pack_type 非法（{data.get('pack_type')}）")
    for cp in cps:
        if not isinstance(cp, dict):
            problems.append(f"{fn}: 存在非映射类型的要点条目")
            continue
        cid = cp.get("id", "")
        if not cid:
            problems.append(f"{fn}: 存在无 id 的要点")
            continue
        if cid in seen_ids:
            problems.append(f"{cid}: 要点 id 重复（{seen_ids[cid]} 与 {fn}）")
        seen_ids[cid] = fn
        if cp.get("method") not in VALID_METHODS:
            problems.append(f"{cid}: method 非法（{cp.get('method')}）")
        if cp.get("level") not in VALID_LEVELS:
            problems.append(f"{cid}: level 非法（{cp.get('level')}）")
        if not cp.get("basis"):
            problems.append(f"{cid}: 未绑定依据")
        for rid in cp.get("basis") or []:
            if rid not in regs:
                problems.append(f"{cid}: basis 断链 {rid}")
        for k in ("title", "category", "requirement", "suggestion"):
            if not cp.get(k):
                problems.append(f"{cid}: 缺少字段 {k}")
        if schema == "v2":
            for k in ("scope", "source", "reviewed_by"):
                if not cp.get(k):
                    problems.append(f"{cid}: v2 要点缺少字段 {k}")
        # 方法参数最低要求
        m, params = cp.get("method"), cp.get("params") or {}
        if m == "keyword_absent" and not params.get("phrases"):
            problems.append(f"{cid}: keyword_absent 缺少 phrases")
        if m == "keyword_present" and not params.get("keywords"):
            problems.append(f"{cid}: keyword_present 缺少 keywords")
        if m == "pattern_flag" and (not params.get("anchor") or not params.get("flag_patterns")):
            problems.append(f"{cid}: pattern_flag 缺少 anchor / flag_patterns")
        if m == "statute_limitation" and not (params.get("two_year_patterns") or params.get("five_year_patterns")):
            problems.append(f"{cid}: statute_limitation 缺少 two_year_patterns / five_year_patterns")
        if m == "definition_scan":
            for key in ("marker_regex", "strong_regex"):
                if params.get(key):
                    try:
                        import re as _re
                        _re.compile(str(params[key]))
                    except _re.error as exc:
                        problems.append(f"{cid}: definition_scan {key} 正则非法（{exc}）")
        for key in ("skip_if_regex", "skip_if_regex_unless"):
            for pat in (params.get(key) or []):
                try:
                    import re as _re
                    _re.compile(str(pat))
                except _re.error as exc:
                    problems.append(f"{cid}: {key} 正则非法（{exc}）")
    return problems


def validate_packs(regs: Dict[str, Regulation] = None) -> List[str]:
    """校验全部要点包：id 唯一、basis 不断链、method/level 合法、v2 包字段齐备。
    返回问题列表（空列表 = 全部通过）。"""
    regs = regs if regs is not None else load_regulations()
    problems: List[str] = []
    seen_ids: Dict[str, str] = {}
    for p in list_packs():
        with open(p["path"], "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        problems.extend(validate_pack_data(p["file"], data, regs, seen_ids, schema=p["schema"]))
    return problems
