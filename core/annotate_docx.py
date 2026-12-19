# -*- coding: utf-8 -*-
"""DOCX 批注版输出（第四步 T2）。

- 输入：原始 .docx + core.engine.Finding 列表（证据锚点 = para_idx + char_start..char_end，
  表格内段落同样适用；跨段证据带 para_end/char_end_last）；
- 批注文字固定四行（≤ ~260 字）：
    【高风险·BLOAN-001】审查要点标题
    结论：疑似缺失——问题说明…
    依据：《…》第…条（CODE）
    建议：修改建议（或 —）
- 锚点：把 Line.text 的 char 区间映射回段内原始 w:t 文本（扣除 numbering.xml 自动编号前缀），
  在边界处拆分 run（clone 保留 rPr）后调用 python-docx 1.2 的 Document.add_comment；
- 安全：只输出副本（不改原件），拒绝文件名含“_批注版”或已含批注的输入，防止二次批注；
- 统计：n_comment == 可锚定命中数；未锚定项不写批注，计入 n_unresolved / unanchored_ids；
- 回读：extract_comment_ranges() 可直接读取批注覆盖的原文范围文本（自测/WPS 核对用）。
"""
from __future__ import annotations

import copy
import io
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import loader_docx as ld
from .engine import ST_FAIL, ST_MISSING, ST_PASS, ST_REVIEW, Finding

try:
    from docx import Document as DocxDocument
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from docx.text.run import Run
    HAS_DOCX = True
except Exception:  # pragma: no cover
    DocxDocument = None  # type: ignore
    OxmlElement = None  # type: ignore
    qn = None  # type: ignore
    Table = None  # type: ignore
    Paragraph = None  # type: ignore
    Run = None  # type: ignore
    HAS_DOCX = False

DEFAULT_STATUSES = (ST_FAIL, ST_MISSING)
AUTHOR = "预审助手"
INITIALS = "IA"
_LEVEL_HEADER = {"红线": "红线风险", "高": "高风险", "中": "中风险", "提示": "提示"}


def _clip(text: Any, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)].rstrip() + "…"


def comment_text(f: Finding) -> str:
    """固定四行批注正文。"""
    lvl = _LEVEL_HEADER.get(str(f.level or ""), str(f.level or "提示"))
    title = _clip(f.title, 52)
    head = f"【{lvl}·{f.cid}】{title}"
    detail = _clip(f.detail, 110)
    concl = f"结论：{f.status}" + (f"——{detail}" if detail else "")
    basis_bits = []
    for b in (f.basis or [])[:2]:
        if not isinstance(b, dict):
            continue
        cit = str(b.get("citation") or "").strip()
        bid = str(b.get("id") or "").strip()
        if cit:
            basis_bits.append(f"{cit}（{bid}）" if bid else cit)
    basis = "；".join(basis_bits) or "—"
    basis_line = "依据：" + _clip(basis, 76)
    sugg = _clip(f.suggestion, 64) if f.suggestion else "—"
    return "\n".join([head, concl, basis_line, "建议：" + sugg])


# =========================================================================== 段落遍历（与 loader_docx._Walker 同序）
def _collect_paragraphs(doc) -> Dict[int, Dict[str, Any]]:
    """按 body 顺序映射 para_idx → {el, block, num, raw, line_text}，并同步推进编号计数器。"""
    result: Dict[int, Dict[str, Any]] = {}
    try:
        num_map = ld._load_numbering(doc)
        styles = ld._Styles(doc)
    except Exception:
        num_map, styles = {}, None
    counters: Dict[str, Any] = {}
    idx = 0
    tbl_no = 0

    def walk(container, block: Optional[str] = None) -> None:
        nonlocal idx, tbl_no
        for child in container.iterchildren():
            tag = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
            if tag == "p":
                cur = idx
                idx += 1
                raw = ""
                num = ""
                try:
                    p = Paragraph(child, doc)
                    raw = ld._para_text(p)
                    if styles is not None:
                        num = ld._num_text(ld._para_numpr(p, styles), num_map, counters) or ""
                except Exception:
                    raw, num = "", ""
                line_text = (num + " " + raw).strip() if num else raw
                result[cur] = {"el": child, "block": block, "num": num, "raw": raw,
                               "line_text": line_text}
            elif tag == "tbl":
                tbl_no += 1
                tno = tbl_no
                try:
                    tbl = Table(child, doc)
                    rows = tbl.rows
                except Exception:
                    continue
                for ri, row in enumerate(rows):
                    seen = set()
                    try:
                        cells = list(row.cells)
                    except Exception:
                        continue
                    for ci, cell in enumerate(cells):
                        try:
                            key = id(cell._tc)
                        except Exception:
                            key = id(cell)
                        if key in seen:
                            continue
                        seen.add(key)
                        walk(cell._tc, f"tbl:{tno}:{ri}:{ci}")
            elif tag == "sdt":
                content = child.find(qn("w:sdtContent"))
                if content is not None:
                    walk(content, block)

    walk(doc.element.body)
    return result


def _line_to_raw(meta: Dict[str, Any], cs: int, ce: int) -> Tuple[int, int]:
    """Line.text 区间 [cs,ce) → 段内原始 w:t 文本区间；自动编号前缀不计入 run 文本。"""
    raw = meta.get("raw") or ""
    num = meta.get("num") or ""
    if not num:
        return max(0, cs), min(len(raw), ce)
    core = num + " " + raw
    lead = len(core) - len(core.lstrip())
    shift = len(num) + 1 - lead
    return max(0, cs - shift), min(len(raw), ce - shift)


# =========================================================================== run 拆分与定位
def _run_text(r_el) -> str:
    return "".join((t.text or "") for t in r_el.iter(qn("w:t")))


def _set_run_text(r_el, text: str) -> None:
    ts = list(r_el.iter(qn("w:t")))
    if ts:
        first = ts[0]
        first.text = text
        try:
            first.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        except Exception:
            pass
        for extra in ts[1:]:
            try:
                extra.getparent().remove(extra)
            except Exception:
                pass
    else:
        t = OxmlElement("w:t")
        t.text = text
        try:
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        except Exception:
            pass
        r_el.append(t)


def _split_runs_for_range(p_el, para_obj, cs: int, ce: int) -> Tuple[List[Any], int]:
    """在 cs/ce 处拆分 run（clone 保留 rPr），返回覆盖 [cs,ce) 的 Run 列表与段内总字符数。"""
    runs_info: List[Tuple[Any, int, int, str]] = []
    pos = 0
    for r_el in list(p_el.iter(qn("w:r"))):
        t = _run_text(r_el)
        if not t:
            continue
        runs_info.append((r_el, pos, pos + len(t), t))
        pos += len(t)
    total = pos
    if not runs_info or ce <= cs or cs < 0 or ce > total:
        return [], total
    cuts = sorted({c for c in (cs, ce) if 0 < c < total})
    new_runs: List[Tuple[Any, int, int, str]] = []
    for r_el, s, e, t in runs_info:
        inner = [c for c in cuts if s < c < e]
        if not inner:
            new_runs.append((r_el, s, e, t))
            continue
        pieces: List[str] = []
        last = 0
        for c in inner + [e]:
            local = c - s
            if local > last:
                pieces.append(t[last:local])
            last = local
        parent = r_el.getparent()
        at = parent.index(r_el)
        try:
            parent.remove(r_el)
        except Exception:
            new_runs.append((r_el, s, e, t))
            continue
        cur = s
        for off, piece in enumerate(pieces):
            clone = copy.deepcopy(r_el)
            _set_run_text(clone, piece)
            parent.insert(at + off, clone)
            new_runs.append((clone, cur, cur + len(piece), piece))
            cur += len(piece)
    new_runs.sort(key=lambda x: x[1])
    picked = [Run(r_el, para_obj) for r_el, s, e, _t in new_runs if s < ce and e > cs]
    return picked, total


def _resolve_evidence_runs(doc, meta_map: Dict[int, Dict[str, Any]], ev: Any):
    """把一条 DOCX 证据换算为 (runs_for_add_comment, 实际覆盖文本)；失败返回 (None, "")。"""
    if not isinstance(ev, dict):
        return None, ""
    if ev.get("kind") not in (None, "docx"):
        return None, ""
    pi = ev.get("para_idx")
    if pi is None:
        return None, ""
    try:
        pi = int(pi)
    except Exception:
        return None, ""
    meta = meta_map.get(pi)
    if meta is None:
        return None, ""
    raw = meta.get("raw") or ""
    cs_raw, ce_raw = ev.get("char_start"), ev.get("char_end")
    if cs_raw is None or ce_raw is None:
        cs, ce = 0, len(raw)
    else:
        try:
            cs, ce = _line_to_raw(meta, int(cs_raw), int(ce_raw))
        except Exception:
            cs, ce = 0, len(raw)
    if ce <= cs:
        # 整段命中但偏移无效（如 char 0..0）/ related 段落级：尽量锚整段，否则视为未锚定
        if (int(ce_raw or 0) == 0 and int(cs_raw or 0) == 0 and raw) or ev.get("related"):
            cs, ce = 0, len(raw)
        else:
            return None, ""
    para_obj = Paragraph(meta["el"], doc)
    para_end = ev.get("para_end")
    if para_end is not None and str(para_end).strip() and int(para_end) != pi:
        end_meta = meta_map.get(int(para_end))
        if end_meta is None:
            return None, ""
        first_runs, _ = _split_runs_for_range(meta["el"], para_obj, cs, len(raw))
        end_raw = end_meta.get("raw") or ""
        ce_last = ev.get("char_end_last")
        if ce_last is None:
            e_s, e_e = 0, len(end_raw)
        else:
            e_s, e_e = _line_to_raw(end_meta, 0, int(ce_last))
        if e_e <= e_s and end_raw:
            e_s, e_e = 0, len(end_raw)
        last_para = Paragraph(end_meta["el"], doc)
        last_runs, _ = _split_runs_for_range(end_meta["el"], last_para, e_s, e_e)
        if not first_runs or not last_runs:
            return None, ""
        first_text = "".join(_run_text(r._r) for r in first_runs)
        last_text = "".join(_run_text(r._r) for r in last_runs)
        return [first_runs[0], last_runs[-1]], first_text + last_text
    runs, _total = _split_runs_for_range(meta["el"], para_obj, cs, ce)
    if not runs:
        return None, ""
    actual = "".join(_run_text(r._r) for r in runs)
    expected = raw[cs:ce]
    if actual != expected and actual.strip() != expected.strip():
        return None, actual
    return runs, actual


# =========================================================================== 回读
def _load_docx(src):
    if isinstance(src, (bytes, bytearray)):
        return DocxDocument(io.BytesIO(bytes(src)))
    return DocxDocument(src)


def extract_comment_ranges(src) -> Dict[Any, str]:
    """回读 DOCX（路径或 bytes），返回 {comment_id: 批注范围覆盖的原文文本}。"""
    if not HAS_DOCX:
        raise ImportError("未安装 python-docx，无法回读 DOCX 批注")
    d = _load_docx(src)
    active: Dict[str, List[str]] = {}
    out: Dict[Any, str] = {}
    for el in d.element.body.iter():
        tag = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
        if tag == "commentRangeStart":
            cid = el.get(qn("w:id"))
            if cid is not None:
                active[str(cid)] = []
        elif tag == "commentRangeEnd":
            cid = el.get(qn("w:id"))
            if cid is not None and str(cid) in active:
                key: Any = int(cid) if str(cid).isdigit() else cid
                out[key] = "".join(active.pop(str(cid)))
        elif tag == "t" and active:
            txt = el.text or ""
            if txt:
                for cid in list(active):
                    active[cid].append(txt)
    return out


def read_comments(src) -> List[Dict[str, Any]]:
    """回读批注对象列表：[{id, author, initials, text}]。"""
    if not HAS_DOCX:
        raise ImportError("未安装 python-docx，无法回读 DOCX 批注")
    d = _load_docx(src)
    out = []
    try:
        for c in d.comments:
            out.append({
                "id": c.comment_id,
                "author": c.author or "",
                "initials": c.initials or "",
                "text": c.text or "",
            })
    except Exception:
        return []
    return out


# =========================================================================== 主入口
def annotate_docx(
    src: str,
    findings: Sequence[Finding],
    out_path: str = "",
    *,
    statuses: Iterable[str] = DEFAULT_STATUSES,
    include_passed: bool = False,
    author: str = AUTHOR,
    initials: str = INITIALS,
) -> Tuple[bytes, Dict[str, Any]]:
    """生成批注版 DOCX，返回 (docx_bytes, stat)。不修改原件；out_path 非空时同步落盘。"""
    if not HAS_DOCX:
        raise ImportError("未安装 python-docx，无法生成批注版 DOCX；请执行：pip install python-docx")
    src_abs = os.path.abspath(src)
    if not os.path.exists(src_abs):
        raise FileNotFoundError(src_abs)
    stem = os.path.splitext(os.path.basename(src_abs))[0]
    if "_批注版" in stem or "批注版" in stem:
        raise ValueError("输入已是批注版 DOCX（文件名含“批注版”），请上传原件以避免二次批注。")
    out_abs = os.path.abspath(out_path) if out_path else ""
    if out_abs and out_abs == src_abs:
        raise ValueError("目标路径与原件相同；本功能只输出副本，不修改原件。")

    doc = DocxDocument(src_abs)
    try:
        existing = len(doc.comments)
    except Exception:
        existing = 0
    if existing:
        raise ValueError(f"输入 DOCX 已包含 {existing} 条批注（疑似批注版），请上传原件以避免二次批注。")

    sts = set(statuses or ())
    if include_passed:
        sts.add(ST_PASS)
    selected = [f for f in findings if getattr(f, "status", "") in sts]

    meta_map = _collect_paragraphs(doc)
    n_comment = 0
    anchored_ids = set()
    unanchored_ids: List[str] = []
    errors: List[str] = []

    for f in sorted(selected, key=lambda x: x.sort_key()):
        target = None
        for ev in (f.evidence or []):
            runs, _actual = _resolve_evidence_runs(doc, meta_map, ev)
            if runs:
                target = runs
                break
        if not target:
            unanchored_ids.append(f.cid)
            continue
        try:
            doc.add_comment(target, text=comment_text(f), author=author, initials=initials)
            n_comment += 1
            anchored_ids.add(f.cid)
        except Exception as exc:
            unanchored_ids.append(f.cid)
            errors.append(f"{f.cid}: {type(exc).__name__}: {exc}")

    bio = io.BytesIO()
    doc.save(bio)
    data = bio.getvalue()
    if out_abs:
        parent = os.path.dirname(out_abs)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_abs, "wb") as fh:
            fh.write(data)

    n_missing = sum(1 for f in selected if f.status == ST_MISSING)
    n_review = sum(1 for f in selected if f.status == ST_REVIEW)
    stat: Dict[str, Any] = {
        "kind": "docx",
        "n_comment": n_comment,
        "n_anchored": n_comment,
        "n_unresolved": len(unanchored_ids),
        "n_finding": len(selected),
        "anchored_missing": sum(1 for f in selected if f.status == ST_MISSING and f.cid in anchored_ids),
        "total_missing": n_missing,
        "anchored_review": sum(1 for f in selected if f.status == ST_REVIEW and f.cid in anchored_ids),
        "total_review": n_review,
        "unanchored_ids": unanchored_ids,
        "errors": errors,
        "size": len(data),
        "statuses": sorted(sts),
    }
    return data, stat
