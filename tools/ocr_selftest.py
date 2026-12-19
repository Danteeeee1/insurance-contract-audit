# -*- coding: utf-8 -*-
"""本地 OCR 防卡死健康自检（真实引擎，约 20–35 秒）。

python tools/ocr_selftest.py

检查项：
1. 引擎可用、会话已被限线程/关自旋（IA_OCR_THREADS，默认 ≤4）；
2. 单页 200 DPI 识别首次/热识别耗时与 CPU/墙钟比（自旋修复前约 26x）；
3. 渲染上限：A4@360DPI、巨页、手机原图都被压到 IA_OCR_MAX_SIDE / IA_OCR_MAX_PIXELS 内；
4. 图片通道按原始像素 1:1 OCR（不会被 200/220 DPI 放大），且 bbox 落在页面内；
5. 单页超时保护：模拟挂起引擎能在 1 秒内抛 OCRTimeout 并短路后续调用；
6. 3 页扫描件逐页进度回调、总耗时与超时标记。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pymupdf as fitz

from core import ocr
from core.loader import (
    OCR_MAX_PIXELS,
    OCR_MAX_SIDE,
    _ocr_render_plan,
    load_document,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN = os.path.join(ROOT, "data", "samples", "sample_critical_illness_scan.pdf")
fails = []


def check(cond, msg: str) -> None:
    print(("  ✔ " if cond else "  ✘ ") + msg, flush=True)
    if not cond:
        fails.append(msg)


def main() -> int:
    print("[1] 引擎初始化与线程调优")
    t0 = time.time()
    st = ocr.engine_status()
    print(f"  engine_status 耗时 {time.time() - t0:.2f}s：{ {k: st.get(k) for k in ('available', 'tuned', 'tuned_parts', 'threads', 'init_sec', 'tune_error')} }")
    check(st.get("available"), "OCR 引擎可用")
    check(bool(st.get("tuned")) and isinstance(st.get("threads"), int) and st["threads"] <= 4,
          f"三个 onnxruntime 会话已调优（{st.get('tuned_parts')}，{st.get('threads')} 线程，关自旋）")

    print("[2] 单页 200 DPI 识别耗时与 CPU 占用")
    doc0 = fitz.open(SCAN)
    pix = doc0[0].get_pixmap(dpi=200, colorspace=fitz.csGRAY)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    t0, c0 = time.time(), time.process_time()
    res1 = ocr.ocr_image(arr, timeout=60)
    cold_w, cold_c = time.time() - t0, time.process_time() - c0
    t0, c0 = time.time(), time.process_time()
    res2 = ocr.ocr_image(arr, timeout=60)
    warm_w, warm_c = time.time() - t0, time.process_time() - c0
    ratio = warm_c / max(warm_w, 0.01)
    print(f"  首次 {cold_w:.2f}s（CPU {cold_c:.1f}s）｜热识别 {warm_w:.2f}s（CPU {warm_c:.1f}s，{ratio:.1f}x）｜行数 {len(res2)}")
    check(len(res2) >= 20 and len(res1) == len(res2), "单页识别结果正常（≥20 行，两次一致）")
    check(cold_w <= 25.0, f"首次单页识别 {cold_w:.2f}s ≤ 25s（修复前约 12.5s）")
    check(warm_w <= 10.0, f"热识别单页 {warm_w:.2f}s ≤ 10s（修复前约 4.2s）")
    check(ratio <= 8.0, f"CPU/墙钟比 {ratio:.1f}x ≤ 8x（修复前约 26x，说明未再空转自旋）")

    print("[3] 渲染上限（防止超大页面/高 DPI/手机原图爆内存）")
    p200 = _ocr_render_plan(595.28, 841.89, 200)
    p360 = _ocr_render_plan(595.28, 841.89, 360)
    pbig = _ocr_render_plan(6000, 8000, 200)
    pphone = _ocr_render_plan(3000, 4000, 72)
    print(f"  A4@200→{p200['w']}x{p200['h']}｜A4@360→{p360['w']}x{p360['h']}（{p360['eff_dpi']}DPI）"
          f"｜6000x8000pt→{pbig['w']}x{pbig['h']}｜手机原图→{pphone['w']}x{pphone['h']}")
    check(not p200["capped"], "A4@200DPI 不触发上限（正常清晰度不受影响）")
    check(p360["capped"] and max(p360["w"], p360["h"]) <= OCR_MAX_SIDE, f"A4@360DPI 自动压到单边 ≤{OCR_MAX_SIDE}px")
    check(pbig["capped"] and pbig["w"] * pbig["h"] <= OCR_MAX_PIXELS, f"巨页压到 ≤{OCR_MAX_PIXELS / 1e6:.0f}MP")
    check(pphone["capped"] and pphone["w"] * pphone["h"] <= OCR_MAX_PIXELS, "手机原图受单边/总像素上限约束")

    print("[4] 图片通道：按原始像素 OCR（不放大重渲染）")
    tmpdir = tempfile.mkdtemp(prefix="ia_ocr_selftest_")
    try:
        png = os.path.join(tmpdir, "page.png")
        doc0[0].get_pixmap(dpi=100).save(png)
        t0 = time.time()
        dimg = load_document(png, dpi=220)
        img_w = time.time() - t0
        page_w, page_h = dimg.page_sizes[0]
        print(f"  {int(page_w)}x{int(page_h)} px PNG（传入 dpi=220，修复前会放大到 {int(page_w * 220 / 72)}px）→ {img_w:.2f}s，{len(dimg.lines)} 行")
        check(len(dimg.lines) >= 20, "图片 OCR 识别出 ≥20 行")
        check(abs(page_w - pix.width * 100 / 200) < 2 and abs(page_h - pix.height * 100 / 200) < 2,
              f"页面尺寸=原图像素（{int(page_w)}x{int(page_h)}）")
        check(any("人寿" in l.text for l in dimg.lines), "图片 OCR 文本正确（命中标题“人寿”）")
        inside = all(-1 <= l.bbox[0] and l.bbox[2] <= page_w + 1 and -1 <= l.bbox[1] and l.bbox[3] <= page_h + 1
                     for l in dimg.lines)
        check(inside, "图片 OCR 的 bbox 坐标落在页面范围内（批注可对齐）")
        check(img_w <= 15.0, f"图片通道耗时 {img_w:.2f}s ≤ 15s（修复前同图 15.9s，大图差距更大）")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    print("[5] 单页超时保护（模拟挂起引擎）")
    saved = (ocr._engine, ocr._error, dict(ocr._tune_info))

    class _Slow:
        def __init__(self):
            self.calls = 0
            self.release = ocr.threading.Event()

        def __call__(self, a):
            self.calls += 1
            self.release.wait(5.0)
            return (None, None)

    slow = _Slow()
    try:
        ocr._engine, ocr._error = slow, None
        ocr.reset_ocr_state()
        t0 = time.time()
        raised = False
        try:
            ocr.ocr_image(np.zeros((8, 8), dtype=np.uint8), timeout=0.2)
        except ocr.OCRTimeout:
            raised = True
        dt = time.time() - t0
        check(raised and dt < 1.0 and ocr.engine_status().get("stalled"), f"0.2s 超时即返回 OCRTimeout（{dt:.2f}s）并标记 stalled")
        t1 = time.time()
        raised2 = False
        try:
            ocr.ocr_image(np.zeros((8, 8), dtype=np.uint8))
        except ocr.OCRTimeout:
            raised2 = True
        check(raised2 and (time.time() - t1) < 0.2 and slow.calls == 1, "超时后后续调用立即短路，不再进入引擎")
        slow.release.set()
        time.sleep(0.05)
    finally:
        ocr._engine, ocr._error, ocr._tune_info = saved
        ocr.reset_ocr_state()

    print("[6] 3 页扫描件：逐页进度、总耗时、无超时")
    events = []
    t0 = time.time()
    doc = load_document(SCAN, dpi=200, progress=lambda d, n, m: events.append((d, n, m)))
    dt = time.time() - t0
    print(f"  {dt:.2f}s，{len(doc.lines)} 行，进度事件 {events}")
    check(doc.kind == "scanned" and doc.ocr_pages == 3 and not doc.ocr_timeout, "3 页均完成 OCR，未触发超时")
    check(len(doc.lines) >= 60, f"扫描件共 {len(doc.lines)} 行（≥60）")
    check(len(events) == 4 and events[0][:2] == (0, 3) and events[-1][:2] == (3, 3), "逐页进度回调 0/3→1/3→2/3→3/3")
    check(dt <= 30.0, f"3 页扫描件总耗时 {dt:.2f}s ≤ 30s（修复前约 21s，且无进度）")

    print()
    if fails:
        print(f"OCR 健康自检失败 {len(fails)} 项：")
        for f in fails:
            print("  -", f)
        return 1
    print("OCR 健康自检全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
