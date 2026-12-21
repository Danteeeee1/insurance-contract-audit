# -*- coding: utf-8 -*-
"""要点包治理：维护（草稿）→ 提交审批 → 审批发布/驳回 → 版本归档与历史查询 → 回滚。

设计要点：
- 生效文件仍是 data/checkpoints/<pack>.yaml（引擎只读这里，保证审查口径稳定）；
- 维护编辑写入 data/pack_drafts/<pack>.yaml，不直接影响线上审查；草稿保存时自动升版本号（minor）并更新日期；
- 审批通过时才把草稿写入生效文件，同时把旧版本快照归档到 data/checkpoints_history/<pack>/<ver>.yaml；
- 所有提交/审批/发布/回滚记录写入 data/pack_governance.yaml（含 SHA256、操作人、时间、意见），供历史查询与审计；
- 校验复用 core.registry.validate_pack_data；任何非法 YAML/断链依据/缺字段都会被拒绝保存或审批。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import yaml

from . import registry
from .registry import DATA_DIR, PACK_DIR, PACK_LABELS, load_regulations, validate_pack_data

DRAFT_DIR = os.path.join(DATA_DIR, "pack_drafts")
HIST_DIR = os.path.join(DATA_DIR, "checkpoints_history")
GOV_PATH = os.path.join(DATA_DIR, "pack_governance.yaml")

STATUS_PUBLISHED = "已发布"
STATUS_DRAFT = "草稿"
STATUS_PENDING = "待审批"
STATUS_REJECTED = "已驳回"


class PackValidationError(ValueError):
    """草稿/审批前校验失败；problems 含逐条原因。"""

    def __init__(self, problems: List[str]):
        self.problems = list(problems)
        super().__init__("；".join(self.problems))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stem(fn: str) -> str:
    return os.path.splitext(os.path.basename(fn))[0]


def pack_path(fn: str) -> str:
    return os.path.join(PACK_DIR, fn)


def draft_path(fn: str) -> str:
    return os.path.join(DRAFT_DIR, _stem(fn) + ".yaml")


def history_path(fn: str, version: str) -> str:
    return os.path.join(HIST_DIR, _stem(fn), f"{version}.yaml")


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _pack_files() -> List[str]:
    if not os.path.isdir(PACK_DIR):
        return []
    return sorted(f for f in os.listdir(PACK_DIR)
                  if f.endswith(".yaml") and os.path.isfile(os.path.join(PACK_DIR, f)))


def _load_pack_yaml(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# =========================================================================== 治理台账
def _default_gov() -> dict:
    return {"meta": {"version": 1, "updated": _today()}, "packs": {}}


def load_gov() -> dict:
    if os.path.exists(GOV_PATH):
        with open(GOV_PATH, "r", encoding="utf-8") as f:
            gov = yaml.safe_load(f) or {}
        gov.setdefault("meta", {"version": 1, "updated": _today()})
        gov.setdefault("packs", {})
        return gov
    return _default_gov()


def save_gov(gov: dict) -> None:
    gov.setdefault("meta", {})["updated"] = _today()
    _write_text(GOV_PATH, yaml.safe_dump(gov, allow_unicode=True, sort_keys=False))


def _archive(fn: str, text: str, version: str) -> str:
    hp = history_path(fn, version)
    if not os.path.exists(hp) or _sha(_read_text(hp)) != _sha(text):
        _write_text(hp, text)
    return hp


def ensure_gov(regs: Optional[dict] = None) -> dict:
    """建立/修复治理台账：新包归档基线；检测生效文件被外部改动时补记；清理孤立草稿状态。"""
    gov = load_gov()
    changed = False
    for fn in _pack_files():
        path = pack_path(fn)
        data = _load_pack_yaml(path)
        version = str(data.get("version") or "")
        text = _read_text(path)
        sha = _sha(text)
        st = gov["packs"].get(fn)
        if st is None:
            hp = _archive(fn, text, version or "0.0.0")
            gov["packs"][fn] = {
                "published_version": version,
                "published_sha": sha,
                "status": STATUS_PUBLISHED,
                "draft": None,
                "history": [{
                    "version": version, "date": str(data.get("updated") or _today()),
                    "actor": "系统迁移", "action": "基线归档",
                    "note": "要点包治理功能上线时建立基线", "sha256": sha,
                    "count": len(data.get("checkpoints") or []),
                    "file": os.path.relpath(hp, DATA_DIR).replace("\\", "/"),
                }],
                "approvals": [{
                    "version": version, "status": "已通过",
                    "submitted_by": "系统迁移", "submitted_at": str(data.get("updated") or _today()),
                    "reviewer": "合规部", "reviewed_at": str(data.get("updated") or _today()),
                    "comment": "初始基线（迁移建立）",
                }],
            }
            changed = True
            continue
        if sha != st.get("published_sha"):
            # 生效文件被外部直接修改：记录为一次外部更新，保证历史可追溯
            hp = _archive(fn, text, version or st.get("published_version") or "0.0.0")
            st["published_sha"] = sha
            st["published_version"] = version
            hist = st.setdefault("history", [])
            if not any(h.get("sha256") == sha for h in hist):
                hist.append({
                    "version": version, "date": _today(), "actor": "外部更新",
                    "action": "检测到生效文件变更", "note": "非治理流程直接修改了 data/checkpoints 文件",
                    "sha256": sha, "count": len(data.get("checkpoints") or []),
                    "file": os.path.relpath(hp, DATA_DIR).replace("\\", "/"),
                })
            changed = True
        # 孤立草稿：草稿文件不存在但状态仍标记为草稿/待审批/已驳回 → 复位
        draft_md = st.get("draft")
        if draft_md and not os.path.exists(draft_path(fn)):
            st["draft"] = None
            st["status"] = STATUS_PUBLISHED
            changed = True
    if changed or not os.path.exists(GOV_PATH):
        save_gov(gov)
    return gov


def pack_state(fn: str, gov: Optional[dict] = None) -> dict:
    gov = gov if gov is not None else ensure_gov()
    return dict(gov["packs"].get(fn) or {})


def overview() -> List[dict]:
    """给界面用的包治理状态总表（合并 list_packs 元数据与治理状态）。"""
    gov = ensure_gov()
    rows = []
    for p in registry.list_packs():
        st = gov["packs"].get(p["file"], {})
        draft = st.get("draft") or {}
        rows.append({
            "file": p["file"], "label": p["label"], "domain": p["domain"],
            "pack_type": p["pack_type"], "version": p["version"], "count": p["count"],
            "status": st.get("status", STATUS_PUBLISHED),
            "published_version": st.get("published_version", p["version"]),
            "draft_version": draft.get("version", ""),
            "draft_status": draft.get("status", ""),
            "updated": p["updated"], "owner": p.get("owner", ""),
        })
    return rows


# =========================================================================== 版本与文本
def bump_minor(version: str) -> str:
    """minor 位 +1、patch 归零：0.5.0 → 0.6.0；1.2.0 → 1.3.0。"""
    m = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?", str(version or "0.0.0"))
    if not m:
        return "0.1.0"
    return f"{int(m.group(1))}.{int(m.group(2)) + 1}.0"


def apply_version_headers(text: str, version: str, date: Optional[str] = None) -> str:
    """替换 YAML 顶层 version/updated/effective 字段（仅顶层，不动条目内容）。"""
    date = date or _today()
    out = re.sub(r"(?m)^version:\s*.*$", f"version: {version}", text, count=1)
    out = re.sub(r"(?m)^updated:\s*.*$", f'updated: "{date}"', out, count=1)
    if re.search(r"(?m)^effective:\s*.*$", out):
        out = re.sub(r"(?m)^effective:\s*.*$", f'effective: "{date}"', out, count=1)
    return out


def validate_text(fn: str, text: str, regs: Optional[dict] = None) -> List[str]:
    """校验单个要点包 YAML 文本（语法 + 字段/依据/方法规则）。返回问题列表。"""
    regs = regs if regs is not None else load_regulations()
    try:
        data = yaml.safe_load(text)
    except Exception as exc:
        return [f"{fn}: YAML 解析失败（{type(exc).__name__}: {exc}）"]
    if not isinstance(data, dict):
        return [f"{fn}: YAML 根节点必须是映射（mapping）"]
    return validate_pack_data(fn, data, regs)


def draft_text(fn: str) -> Optional[str]:
    p = draft_path(fn)
    return _read_text(p) if os.path.exists(p) else None


def current_text(fn: str) -> str:
    return _read_text(pack_path(fn))


# =========================================================================== 维护：草稿
def save_draft(fn: str, text: str, actor: str = "", note: str = "",
               regs: Optional[dict] = None, version: Optional[str] = None) -> dict:
    """保存草稿（不影响生效文件）。自动升版本（若已有草稿则沿用其版本）并更新日期；校验不通过抛 PackValidationError。"""
    ensure_gov()
    if fn not in _pack_files():
        raise ValueError(f"未知要点包：{fn}")
    regs = regs if regs is not None else load_regulations()
    gov = load_gov()
    st = gov["packs"][fn]
    old_draft = st.get("draft") or {}
    ver = version or old_draft.get("version") or bump_minor(st.get("published_version") or "0.0.0")
    new_text = apply_version_headers(text, ver)
    problems = validate_text(fn, new_text, regs)
    if problems:
        raise PackValidationError(problems)
    _write_text(draft_path(fn), new_text)
    st["status"] = STATUS_DRAFT
    st["draft"] = {
        "version": ver, "actor": actor or "未署名", "saved_at": _now(),
        "note": note or "", "submitted_by": "", "submitted_at": "", "status": STATUS_DRAFT,
        "sha256": _sha(new_text),
    }
    save_gov(gov)
    return dict(st["draft"])


def append_to_draft(fn: str, yaml_append: str, actor: str = "", note: str = "",
                    regs: Optional[dict] = None) -> dict:
    """把一段 YAML 要点块（形如 `  - id: XXX-001`）追加到现有草稿或当前版本，再保存草稿。"""
    base = draft_text(fn) or current_text(fn)
    block = (yaml_append or "").strip("\n")
    if not block.strip():
        raise ValueError("追加内容为空")
    return save_draft(fn, base.rstrip() + "\n\n" + block + "\n", actor=actor, note=note, regs=regs)


def discard_draft(fn: str, actor: str = "") -> None:
    """放弃草稿：删除草稿文件，生效文件不变。"""
    gov = ensure_gov()
    st = gov["packs"].get(fn)
    if not st:
        raise ValueError(f"未知要点包：{fn}")
    p = draft_path(fn)
    if os.path.exists(p):
        os.remove(p)
    st["draft"] = None
    st["status"] = STATUS_PUBLISHED
    save_gov(gov)


# =========================================================================== 审批
def submit_draft(fn: str, actor: str = "", note: str = "", regs: Optional[dict] = None) -> dict:
    """提交审批：草稿 → 待审批。"""
    gov = ensure_gov()
    st = gov["packs"].get(fn)
    if not st:
        raise ValueError(f"未知要点包：{fn}")
    dt = draft_text(fn)
    if dt is None:
        raise ValueError("没有草稿可提交，请先保存草稿")
    problems = validate_text(fn, dt, regs)
    if problems:
        raise PackValidationError(problems)
    d = st.get("draft") or {}
    ver = d.get("version") or bump_minor(st.get("published_version") or "0.0.0")
    d.update({"status": STATUS_PENDING, "submitted_by": actor or d.get("actor") or "未署名",
              "submitted_at": _now(), "note": note or d.get("note") or ""})
    st["draft"] = d
    st["status"] = STATUS_PENDING
    approvals = st.setdefault("approvals", [])
    # 同一版本重复提交时替换待审批记录
    for a in approvals:
        if a.get("version") == ver and a.get("status") in (STATUS_PENDING, STATUS_REJECTED):
            a.update({"status": STATUS_PENDING, "submitted_by": d["submitted_by"],
                      "submitted_at": d["submitted_at"], "note": d.get("note", ""),
                      "reviewer": "", "reviewed_at": "", "comment": ""})
            break
    else:
        approvals.append({"version": ver, "status": STATUS_PENDING,
                          "submitted_by": d["submitted_by"], "submitted_at": d["submitted_at"],
                          "note": d.get("note", ""), "reviewer": "", "reviewed_at": "", "comment": ""})
    save_gov(gov)
    return dict(d)


def approve_draft(fn: str, reviewer: str = "", comment: str = "",
                  regs: Optional[dict] = None) -> dict:
    """审批通过并发布：草稿写入生效文件，旧版本归档，记录审批结果。"""
    gov = ensure_gov()
    st = gov["packs"].get(fn)
    if not st:
        raise ValueError(f"未知要点包：{fn}")
    dt = draft_text(fn)
    if dt is None:
        raise ValueError("没有草稿可审批")
    d = st.get("draft") or {}
    if d.get("status") != STATUS_PENDING:
        raise ValueError("草稿尚未提交审批；请先“提交审批”")
    if not (reviewer or "").strip():
        raise ValueError("审批人不能为空")
    regs = regs if regs is not None else load_regulations()
    problems = validate_text(fn, dt, regs)
    if problems:
        raise PackValidationError(problems)
    new_data = yaml.safe_load(dt) or {}
    new_ver = str(new_data.get("version") or d.get("version") or "")
    # 归档当前生效版本（若尚未归档）
    cur_text = current_text(fn)
    cur_data = yaml.safe_load(cur_text) or {}
    cur_ver = str(cur_data.get("version") or st.get("published_version") or "")
    hist = st.setdefault("history", [])
    if not any(h.get("sha256") == _sha(cur_text) for h in hist):
        hp = _archive(fn, cur_text, cur_ver or "0.0.0")
        hist.append({"version": cur_ver, "date": _today(), "actor": "系统归档",
                     "action": "审批前归档", "note": "发布新版本前自动归档上一生效版本",
                     "sha256": _sha(cur_text), "count": len(cur_data.get("checkpoints") or []),
                     "file": os.path.relpath(hp, DATA_DIR).replace("\\", "/")})
    # 发布：草稿覆盖生效文件
    _write_text(pack_path(fn), dt)
    hp_new = _archive(fn, dt, new_ver or "0.0.0")
    hist.append({"version": new_ver, "date": _today(), "actor": reviewer.strip(),
                 "action": "审批发布", "note": comment or d.get("note") or "",
                 "sha256": _sha(dt), "count": len(new_data.get("checkpoints") or []),
                 "file": os.path.relpath(hp_new, DATA_DIR).replace("\\", "/")})
    approvals = st.setdefault("approvals", [])
    for a in reversed(approvals):
        if a.get("version") == new_ver and a.get("status") == STATUS_PENDING:
            a.update({"status": "已通过", "reviewer": reviewer.strip(), "reviewed_at": _now(),
                      "comment": comment or ""})
            break
    else:
        approvals.append({"version": new_ver, "status": "已通过",
                          "submitted_by": d.get("submitted_by", ""), "submitted_at": d.get("submitted_at", ""),
                          "reviewer": reviewer.strip(), "reviewed_at": _now(),
                          "comment": comment or "", "note": d.get("note", "")})
    p = draft_path(fn)
    if os.path.exists(p):
        os.remove(p)
    st["published_version"] = new_ver
    st["published_sha"] = _sha(dt)
    st["draft"] = None
    st["status"] = STATUS_PUBLISHED
    save_gov(gov)
    return {"version": new_ver, "count": len(new_data.get("checkpoints") or []), "sha256": _sha(dt)}


def reject_draft(fn: str, reviewer: str = "", comment: str = "") -> dict:
    """驳回草稿：保留草稿供修改，生效文件不变。"""
    gov = ensure_gov()
    st = gov["packs"].get(fn)
    if not st:
        raise ValueError(f"未知要点包：{fn}")
    dt = draft_text(fn)
    if dt is None:
        raise ValueError("没有草稿可驳回")
    d = st.get("draft") or {}
    if d.get("status") != STATUS_PENDING:
        raise ValueError("只有“待审批”的草稿可以驳回")
    if not (reviewer or "").strip():
        raise ValueError("审批人不能为空")
    if not (comment or "").strip():
        raise ValueError("驳回必须填写审批意见")
    ver = d.get("version", "")
    d["status"] = STATUS_REJECTED
    st["draft"] = d
    st["status"] = STATUS_REJECTED
    for a in reversed(st.setdefault("approvals", [])):
        if a.get("version") == ver and a.get("status") == STATUS_PENDING:
            a.update({"status": STATUS_REJECTED, "reviewer": reviewer.strip(),
                      "reviewed_at": _now(), "comment": comment.strip()})
            break
    save_gov(gov)
    return dict(d)


# =========================================================================== 历史与回滚
def history(fn: str) -> List[dict]:
    gov = ensure_gov()
    st = gov["packs"].get(fn) or {}
    return list(st.get("history") or [])


def approvals(fn: str) -> List[dict]:
    gov = ensure_gov()
    st = gov["packs"].get(fn) or {}
    return list(st.get("approvals") or [])


def get_history_text(fn: str, version: str) -> Optional[str]:
    """读取某历史版本快照文本；优先按 history 记录 file 字段，找不到再按版本号路径。"""
    for h in history(fn):
        if str(h.get("version")) == str(version):
            rel = h.get("file") or ""
            p = os.path.join(DATA_DIR, rel) if rel else history_path(fn, version)
            if os.path.exists(p):
                return _read_text(p)
    p = history_path(fn, version)
    return _read_text(p) if os.path.exists(p) else None


def rollback_to(fn: str, version: str, actor: str = "", note: str = "",
                regs: Optional[dict] = None) -> dict:
    """把某个历史版本内容生成为新草稿（版本号从当前生效版本 minor +1），提交审批后才生效。"""
    ensure_gov()
    if draft_text(fn) is not None:
        raise ValueError("当前已有未完成草稿，请先审批或放弃后再回滚")
    text = get_history_text(fn, version)
    if text is None:
        raise ValueError(f"找不到历史版本 v{version}")
    msg = f"回滚至 v{version}" + (f"：{note}" if note else "")
    return save_draft(fn, text, actor=actor, note=msg, regs=regs)


def summarize_diff(old_text: str, new_text: str) -> dict:
    """比较两个要点包文本：新增/删除/变更（仅列关键字段变化）。"""
    def _cps(t: str) -> List[dict]:
        try:
            d = yaml.safe_load(t) or {}
        except Exception:
            return []
        return [c for c in (d.get("checkpoints") or []) if isinstance(c, dict) and c.get("id")]

    a = {c["id"]: c for c in _cps(old_text)}
    b = {c["id"]: c for c in _cps(new_text)}
    fields = ("title", "level", "method", "requirement", "suggestion", "basis", "params", "applies_to")
    added = [{"id": k, "title": b[k].get("title", "")} for k in b if k not in a]
    removed = [{"id": k, "title": a[k].get("title", "")} for k in a if k not in b]
    changed = []
    for k in a:
        if k not in b:
            continue
        diff_fields = []
        for f in fields:
            va, vb = a[k].get(f), b[k].get(f)
            if f == "params":
                va, vb = json.dumps(va or {}, ensure_ascii=False, sort_keys=True), json.dumps(vb or {}, ensure_ascii=False, sort_keys=True)
            if va != vb:
                diff_fields.append(f)
        if diff_fields:
            changed.append({"id": k, "title": b[k].get("title", ""), "fields": diff_fields})
    return {"old_count": len(a), "new_count": len(b), "added": added, "removed": removed, "changed": changed}
