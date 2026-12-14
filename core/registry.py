"""要点包 / 法规库装载。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List

import yaml

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
REG_PATH = os.path.join(DATA_DIR, "regulations.yaml")
PACK_DIR = os.path.join(DATA_DIR, "checkpoints")

PACK_LABELS = {
    "common.yaml": "通用条款合规",
    "critical_illness.yaml": "重大疾病保险",
    "medical.yaml": "医疗保险",
    "accident.yaml": "意外伤害保险",
    "life.yaml": "人寿保险",
    "annuity.yaml": "年金/分红/万能/投连",
    "auto.yaml": "机动车辆保险",
    "property_liability.yaml": "财产险/责任险",
}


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


def list_packs() -> List[dict]:
    out = []
    for fn in sorted(os.listdir(PACK_DIR)):
        if not fn.endswith(".yaml"):
            continue
        with open(os.path.join(PACK_DIR, fn), "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        cps = data.get("checkpoints") or []
        out.append(
            {
                "file": fn,
                "pack": data.get("pack") or PACK_LABELS.get(fn, fn),
                "label": PACK_LABELS.get(fn, data.get("pack", fn)),
                "version": data.get("version", ""),
                "count": len(cps),
                "applies_to": data.get("applies_to") or [],
                "path": os.path.join(PACK_DIR, fn),
            }
        )
    return out


def load_checkpoints(files: List[str], regs: Dict[str, Regulation]) -> List[dict]:
    """按 pack 文件装载要点，并解析依据；依据 id 不存在时标记为断链。"""
    out: List[dict] = []
    for path in files:
        if not os.path.exists(path):
            path = os.path.join(PACK_DIR, os.path.basename(path))
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        pack_name = data.get("pack", os.path.basename(path))
        for cp in data.get("checkpoints") or []:
            cp = dict(cp)
            cp["_pack"] = pack_name
            cp["_file"] = os.path.basename(path)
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
