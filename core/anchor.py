# -*- coding: utf-8 -*-
"""统一锚点 Anchor：PDF 与 DOCX 共用的“回到原文某段某句话”抽象。

- PDF：kind="pdf"，用 page（1-based）+ bbox=(x0,y0,x1,y1)；
- DOCX：kind="docx"，用 para_idx（body 顺序段落序号）+ 段内字符区间 [char_start, char_end)；
  表格内段落用 block 记录块地址 "tbl:表序:行:列"，para_idx 为 body 中该段落（虚拟段落）的顺序号。

上层（报告 / 界面 / 评测）只认 Anchor；是否已锚定用 `anchored`：
  PDF 需 page 与 bbox，DOCX 需 para_idx（bbox 允许为 None）。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional, Tuple


@dataclass
class Anchor:
    kind: str = "pdf"                                    # "pdf" | "docx"
    page: Optional[int] = None                           # PDF：1-based 页码
    bbox: Optional[Tuple[float, float, float, float]] = None  # PDF：(x0, y0, x1, y1)
    para_idx: Optional[int] = None                       # DOCX：body 顺序段落序号
    char_start: Optional[int] = None                     # DOCX：段内起始偏移（含）
    char_end: Optional[int] = None                       # DOCX：段内结束偏移（不含）
    clause_label: Optional[str] = None                   # 所属条款，如 "第十五条"
    block: Optional[str] = None                          # DOCX 表格内段落："tbl:表序:行:列"

    # ------------------------------------------------------------------ 构造
    @classmethod
    def from_pdf(cls, page: int, bbox, clause_label: Optional[str] = None) -> "Anchor":
        bb = tuple(float(v) for v in bbox) if bbox is not None else None
        return cls(kind="pdf", page=int(page) if page else None,
                   bbox=bb if bb and len(bb) == 4 else None, clause_label=clause_label)

    @classmethod
    def from_docx(cls, para_idx: int, char_start: Optional[int] = None, char_end: Optional[int] = None,
                  clause_label: Optional[str] = None, block: Optional[str] = None) -> "Anchor":
        return cls(kind="docx", para_idx=int(para_idx), char_start=char_start, char_end=char_end,
                   clause_label=clause_label, block=block)

    # ------------------------------------------------------------------ 判定
    @property
    def anchored(self) -> bool:
        """能否回到原文：PDF 需 page + 4 元 bbox；DOCX 需 para_idx。"""
        if self.kind == "pdf":
            return bool(self.page) and self.bbox is not None and len(self.bbox) == 4
        if self.kind == "docx":
            return self.para_idx is not None
        return False

    def span(self):
        """DOCX 段内区间 (start, end)；缺省时返回 (None, None)。"""
        if self.para_idx is None:
            return (None, None)
        s = 0 if self.char_start is None else int(self.char_start)
        e = s if self.char_end is None else int(self.char_end)
        return (s, e)

    # ------------------------------------------------------------------ 序列化
    def to_dict(self) -> dict:
        d = asdict(self)
        if self.bbox is not None:
            d["bbox"] = list(self.bbox)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Anchor":
        bbox = d.get("bbox")
        return cls(
            kind=d.get("kind", "pdf"),
            page=d.get("page"),
            bbox=tuple(bbox) if bbox is not None and len(bbox) == 4 else None,
            para_idx=d.get("para_idx"),
            char_start=d.get("char_start"),
            char_end=d.get("char_end"),
            clause_label=d.get("clause_label"),
            block=d.get("block"),
        )


def is_anchored(ev: dict) -> bool:
    """Finding.evidence 兼容判断：bbox 或 para_idx 至少有一个即视为已锚定。"""
    bb = ev.get("bbox")
    return bool((bb is not None and len(bb) == 4) or ev.get("para_idx") is not None)
