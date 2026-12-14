"""本地离线 OCR（RapidOCR / onnxruntime）。

模型随 rapidocr_onnxruntime 包一起安装在本地，首次调用不下载任何文件，
断网可用。若包未安装，engine 返回 None，上层降级为"仅处理文本型 PDF"。
"""
from __future__ import annotations

import threading
from typing import List, Optional, Tuple

_engine = None
_lock = threading.Lock()
_error: Optional[str] = None


def get_engine():
    """惰性加载 OCR 引擎（单例，线程安全）。"""
    global _engine, _error
    if _engine is not None or _error is not None:
        return _engine
    with _lock:
        if _engine is None and _error is None:
            try:
                from rapidocr_onnxruntime import RapidOCR

                _engine = RapidOCR()
            except Exception as exc:  # pragma: no cover - 环境缺失时降级
                _error = f"{type(exc).__name__}: {exc}"
    return _engine


def engine_status() -> dict:
    eng = get_engine()
    return {
        "available": eng is not None,
        "backend": "RapidOCR (onnxruntime, 本地离线)",
        "error": _error,
    }


def ocr_image(img_array) -> List[Tuple[str, list]]:
    """识别单张图片，返回 [(文本行, 四点坐标)]，按阅读顺序排列。"""
    eng = get_engine()
    if eng is None:
        return []
    try:
        result, _ = eng(img_array)
    except Exception:
        return []
    if not result:
        return []

    items = []
    for box, text, score in result:
        if text is None or str(text).strip() == "":
            continue
        if score is not None and float(score) < 0.5:
            continue
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append(
            {
                "text": str(text).strip(),
                "box": [[float(p[0]), float(p[1])] for p in box],
                "x": min(xs),
                "y": sum(ys) / len(ys),
                "h": max(ys) - min(ys),
            }
        )

    # 按行聚类：y 中心相差小于行高 60% 视为同一行
    items.sort(key=lambda d: (d["y"], d["x"]))
    lines: List[dict] = []
    for it in items:
        if lines:
            cur = lines[-1]
            tol = max(cur["h"], it["h"]) * 0.6 or 10
            if abs(it["y"] - cur["y"]) <= tol:
                cur["parts"].append(it)
                cur["y"] = (cur["y"] * len(cur["parts"]) + it["y"]) / (len(cur["parts"]) + 1)
                continue
        lines.append({"y": it["y"], "h": it["h"], "parts": [it]})

    out: List[Tuple[str, list]] = []
    for ln in lines:
        parts = sorted(ln["parts"], key=lambda d: d["x"])
        text = "".join(p["text"] for p in parts)
        xs = [p["box"][0][0] for p in parts] + [p["box"][2][0] for p in parts]
        ys = [p["box"][0][1] for p in parts] + [p["box"][2][1] for p in parts]
        out.append((text, [min(xs), min(ys), max(xs), max(ys)]))
    return out
