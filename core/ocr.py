"""本地离线 OCR（RapidOCR / onnxruntime）。

模型随 rapidocr_onnxruntime 包一起安装在本地，首次调用不下载任何文件，
断网可用。若包未安装，engine 返回 None，上层降级为"仅处理文本型 PDF"。

防卡死设计（见 tools/ocr_selftest.py）：
- onnxruntime 默认按逻辑核数开线程且空转自旋（32 核机器上 26x CPU / wall），
  这里把会话限制为 4 线程（可用环境变量 IA_OCR_THREADS 覆盖）、关自旋；
- 引擎初始化与单页识别都放在后台线程里等待，分别有 IA_OCR_INIT_TIMEOUT（默认 45s）
  与 IA_OCR_TIMEOUT（默认 60s）超时；一旦超时即标记 stalled，后续页直接短路跳过，
  由 core.loader 退回文本层并写入说明，不再无限阻塞界面。
"""
from __future__ import annotations

import os
import queue
import threading
import time
from typing import Dict, List, Optional, Tuple

_engine = None
_lock = threading.Lock()
_run_lock = threading.Lock()      # 同一时刻只允许一个 OCR 推理（避免并发互相拖慢/踩踏）
_error: Optional[str] = None
_stalled = False                  # 超时挂起标记：置位后不再向引擎派发新任务
_stall_reason = ""
_last_error: Optional[str] = None
_last_elapsed: float = 0.0
_tune_info: Dict[str, object] = {}


class OCRTimeout(RuntimeError):
    """OCR 单页识别或引擎初始化超时（很可能已挂起）。"""


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return default


def _init_timeout() -> float:
    return _env_float("IA_OCR_INIT_TIMEOUT", 45.0)


def _page_timeout() -> float:
    return _env_float("IA_OCR_TIMEOUT", 60.0)


def _target_threads() -> int:
    raw = os.environ.get("IA_OCR_THREADS", "").strip()
    if raw:
        try:
            n = int(raw)
            if n > 0:
                return n
        except ValueError:
            pass
    cpu = os.cpu_count() or 2
    return max(1, min(4, cpu))


def _tune_engine(eng, threads: int) -> Dict[str, object]:
    """重建三个 onnxruntime 会话：限制 intra 线程数、关闭线程自旋。

    这是性能/防卡死的关键（RapidOCR 1.x 未暴露线程参数）；任何一步不兼容都保留原引擎，
    不影响可用性。
    """
    info: Dict[str, object] = {"ok": False, "threads": threads, "replaced": [], "error": None}
    try:
        import onnxruntime as ort
        from onnxruntime import GraphOptimizationLevel, SessionOptions
        try:
            import rapidocr_onnxruntime.utils as ru
            cfg = ru.concat_model_path(ru.read_yaml(str(ru.root_dir / "config.yaml")))
        except Exception:
            cfg = {}
        targets = (
            ("Det", ("text_detector", "infer")),
            ("Cls", ("text_cls", "infer")),
            ("Rec", ("text_recognizer", "session")),
        )
        for part, attrs in targets:
            wrapper = eng
            for attr in attrs:
                wrapper = getattr(wrapper, attr, None)
                if wrapper is None:
                    break
            if wrapper is None or getattr(wrapper, "session", None) is None:
                continue
            model_path = str(((cfg.get(part) or {}).get("model_path")) or "")
            if not model_path or not os.path.exists(model_path):
                continue
            so = SessionOptions()
            so.log_severity_level = 4
            so.enable_cpu_mem_arena = False
            so.graph_optimization_level = GraphOptimizationLevel.ORT_ENABLE_ALL
            so.intra_op_num_threads = int(threads)
            so.inter_op_num_threads = 1
            for key in ("session.intra_op.allow_spinning", "session.inter_op.allow_spinning"):
                try:
                    so.add_session_config_entry(key, "0")
                except Exception:
                    pass
            wrapper.session = ort.InferenceSession(
                model_path, sess_options=so, providers=["CPUExecutionProvider"])
            info["replaced"].append(part)
        info["ok"] = bool(info["replaced"])
    except Exception as exc:  # 版本差异/环境异常：退回默认引擎（仍能识别，只是慢一些）
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


def _build_engine():
    from rapidocr_onnxruntime import RapidOCR

    t0 = time.time()
    eng = RapidOCR()
    info = _tune_engine(eng, _target_threads())
    info["init_sec"] = round(time.time() - t0, 2)
    return eng, info


def _init_with_timeout(timeout: float):
    """在后台线程里构建引擎并限时等待，防止 import/模型加载卡住时永久占用初始化锁。"""
    q: "queue.Queue" = queue.Queue(maxsize=1)

    def _target() -> None:
        try:
            q.put(("ok", _build_engine()))
        except BaseException as exc:  # pragma: no cover - 环境缺失时降级
            try:
                q.put(("err", exc))
            except Exception:
                pass

    th = threading.Thread(target=_target, name="ocr-init", daemon=True)
    th.start()
    try:
        kind, payload = q.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError(f"OCR 引擎初始化超过 {timeout:.0f}s 未完成（已放弃本次 OCR）")
    if kind == "err":
        raise payload
    return payload


def get_engine():
    """惰性加载 OCR 引擎（单例，线程安全，带初始化超时）。"""
    global _engine, _error, _tune_info
    if _engine is not None or _error is not None:
        return _engine
    with _lock:
        if _engine is None and _error is None:
            try:
                eng, info = _init_with_timeout(_init_timeout())
                _engine = eng
                _tune_info = dict(info or {})
            except Exception as exc:  # pragma: no cover - 环境缺失时降级
                _error = f"{type(exc).__name__}: {exc}"
    return _engine


def engine_status() -> dict:
    eng = get_engine()
    return {
        "available": eng is not None,
        "backend": "RapidOCR (onnxruntime, 本地离线)",
        "error": _error,
        "threads": _tune_info.get("threads"),
        "tuned": bool(_tune_info.get("ok")),
        "tuned_parts": list(_tune_info.get("replaced") or []),
        "tune_error": _tune_info.get("error"),
        "init_sec": _tune_info.get("init_sec"),
        "timeout_sec": _page_timeout(),
        "stalled": _stalled,
        "last_error": _last_error or _stall_reason or None,
    }


def reset_ocr_state() -> None:
    """清除超时/挂起状态（测试与显式重试用；生产路径不会自动重试已挂起的引擎）。"""
    global _stalled, _stall_reason, _last_error, _last_elapsed
    _stalled = False
    _stall_reason = ""
    _last_error = None
    _last_elapsed = 0.0


def _call_with_timeout(eng, img_array, timeout: float):
    """后台线程调用引擎并限时等待；超时抛 OCRTimeout，并永久标记 stalled。"""
    global _stalled, _stall_reason, _last_error

    q: "queue.Queue" = queue.Queue(maxsize=1)

    def _work() -> None:
        try:
            with _run_lock:
                if _stalled:
                    q.put(("stalled", None))
                    return
                res = eng(img_array)
            q.put(("ok", res))
        except BaseException as exc:
            try:
                q.put(("err", exc))
            except Exception:
                pass

    th = threading.Thread(target=_work, name="ocr-infer", daemon=True)
    th.start()
    try:
        kind, payload = q.get(timeout=timeout)
    except queue.Empty:
        _stalled = True
        _stall_reason = f"单页 OCR 超过 {timeout:.0f}s 未返回，已判定挂起并跳过后续 OCR"
        _last_error = _stall_reason
        raise OCRTimeout(_stall_reason)
    if kind == "stalled":
        raise OCRTimeout(_stall_reason or "OCR 引擎此前已超时挂起")
    if kind == "err":
        _last_error = f"{type(payload).__name__}: {payload}"
        return None
    return payload


def ocr_image(img_array, timeout: Optional[float] = None) -> List[Tuple[str, list]]:
    """识别单张图片，返回 [(文本行, 四点坐标)]，按阅读顺序排列。

    :param timeout: 单页识别超时秒数（默认 60s，可用 IA_OCR_TIMEOUT 覆盖）
    :raises OCRTimeout: 识别超时/引擎已挂起。上层应捕获并跳过后续页面 OCR。
    """
    global _last_elapsed
    eng = get_engine()
    if eng is None:
        return []
    if _stalled:
        raise OCRTimeout(_stall_reason or "OCR 引擎此前已超时挂起")

    lim = _page_timeout() if timeout is None else max(0.05, float(timeout))
    t0 = time.time()
    payload = _call_with_timeout(eng, img_array, lim)
    if payload is None:
        return []
    result = payload[0] if isinstance(payload, tuple) and len(payload) == 2 else payload
    _last_elapsed = round(time.time() - t0, 2)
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
