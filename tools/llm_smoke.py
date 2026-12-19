# -*- coding: utf-8 -*-
"""OpenAI 格式端点三步冒烟（第四步 T4'）。

用法：
  python tools/llm_smoke.py --provider bank_llm     # 按 config.yaml 的 provider 探测
  python tools/llm_smoke.py                          # 用 active provider / 旧 llm 单段配置 / env
  python tools/llm_smoke.py --mock                   # 自启进程内 mock server 自测（无需外网/Key）

三步：① 基础连通（最小 chat）→ ② JSON 能力（json_object 协商，不支持自动降级重试）
→ ③ 任务样例（一条要点 + 一段条款，验证 schema 与引文回验）。
不打印 API Key 与合同全文；全部通过退出码 0，否则 2。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any, Dict, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import yaml

from core.llm import LLMClient
from core.llm_router import loose_text, quote_in_text

DEFAULT_CONFIG = os.path.join(ROOT, "config.yaml")


def _load_cfg(path: str) -> Dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data if isinstance(data, dict) else {}


def _print_step(idx: int, title: str, ok: bool, detail: str) -> None:
    print(f"[{idx}/3] {title}: {'PASS' if ok else 'FAIL'} | {detail}", flush=True)


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="OpenAI 格式端点三步冒烟（不打印 Key 与合同全文）")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="配置文件路径（默认仓库根 config.yaml）")
    ap.add_argument("--provider", default="", help="指定 provider 名称（须在 llm.providers 中）")
    ap.add_argument("--mock", action="store_true", help="自启进程内 mock server（127.0.0.1 随机端口）")
    ap.add_argument("--timeout", type=float, default=30.0, help="单步请求超时秒数")
    args = ap.parse_args(argv)

    mock_handle = None
    try:
        if args.mock:
            from tools.mock_openai_server import start_mock_server
            mock_handle = start_mock_server(0)
            llm_cfg = {
                "providers": [{
                    "name": "mock",
                    "base_url": mock_handle.base_url,
                    "model": "mock-model",
                    "api_key": "mock-key",
                    "timeout": args.timeout,
                    "tasks": ["judge", "anchor", "recheck"],
                    "compat": {"json_mode": "auto"},
                }],
                "active": "mock",
                "cache": {"enabled": False},
            }
            provider_name = "mock"
            print(f"[cfg] mock server: {mock_handle.base_url}", flush=True)
        else:
            data = _load_cfg(args.config)
            llm_cfg = data.get("llm") or {}
            if args.provider:
                names = [p.get("name") for p in (llm_cfg.get("providers") or []) if isinstance(p, dict)]
                if names and args.provider not in names:
                    print(f"[cfg] provider {args.provider!r} 不存在；可选：{names}", file=sys.stderr)
                    return 2
                provider_name = args.provider
            else:
                provider_name = str(llm_cfg.get("active") or "")
            if not llm_cfg and not (os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")):
                print(f"[cfg] 未找到配置 {args.config}，且未设置 LLM_API_KEY / DEEPSEEK_API_KEY；"
                      "可用 --mock 自测", file=sys.stderr)
                return 2

        client = LLMClient.from_config(llm_cfg, provider=provider_name or None, timeout=int(args.timeout))
        client.router.cache_enabled = False  # 冒烟必须打到真实端点
        if not client.enabled:
            print(f"[cfg] 模型未启用：{client.router._no_provider_error()}", file=sys.stderr)
            return 2
        p = client.router.primary_provider()
        print(f"[cfg] provider={p.name if p else '-'} model={client.model} endpoint={client.router.primary_provider().endpoint if p else '-'}",
              flush=True)

        # ---- 步骤 1：基础连通（不要求 JSON）
        t0 = time.perf_counter()
        out1 = client.router.chat(
            "你是连通性探测助手。", "请只回复：OK", task="default", max_tokens=8,
            json_mode=False, timeout=args.timeout, use_cache=False,
        )
        ms1 = int((time.perf_counter() - t0) * 1000)
        reply = (out1.content or "").strip().replace("\n", " ")[:30]
        ok1 = bool(out1.ok and reply)
        _print_step(1, "基础连通", ok1,
                    f"{ms1} ms · provider={out1.provider or '-'} · 回复={reply or '空'}" if ok1
                    else f"{ms1} ms · {out1.error or '无回复'}")
        if not ok1:
            return 2

        # ---- 步骤 2：JSON 能力（json_object 协商/降级）
        t0 = time.perf_counter()
        out2 = client.router.chat(
            "你是 JSON 输出测试助手，只输出严格 JSON 对象，不要解释。",
            '请输出 JSON：{"ok": true, "msg": "pong"}',
            task="default", max_tokens=40, json_mode=True, timeout=args.timeout,
            cache_validate=lambda x: isinstance(x, dict), use_cache=False,
        )
        ms2 = int((time.perf_counter() - t0) * 1000)
        prov2 = next((x for x in client.router.providers if x.name == out2.provider), None)
        json_state = prov2.json_mode_state if prov2 is not None else "?"
        ok2 = bool(out2.ok and isinstance(out2.parsed, dict))
        if ok2:
            note = "json_object 正常" if json_state != "off" else "不支持 response_format，已自动降级重试成功"
            _print_step(2, "JSON 能力", True, f"{ms2} ms · {note} · json_mode={json_state}")
        else:
            _print_step(2, "JSON 能力", False, f"{ms2} ms · {out2.error or '返回非 JSON 对象'}")
            return 2

        # ---- 步骤 3：任务样例（schema + 引文回验）
        cp = {
            "cid": "SMOKE-001",
            "title": "保险期间应明确载明",
            "requirement": "合同应当明确约定保险期间及其起止。",
            "_basis": [],
            "_domain": "保险",
        }
        context = "第一条 保险期间\n本合同的保险期间为一年，自本合同生效之日起计算。"
        t0 = time.perf_counter()
        res = client.judge(cp, context, "公开样例_保险条款")
        ms3 = int((time.perf_counter() - t0) * 1000)
        schema_ok = (isinstance(res, dict) and str(res.get("verdict") or "") in ("合规", "不合规", "需人工确认")
                     and isinstance(res.get("evidence"), list))
        quotes_ok = bool(schema_ok and all(quote_in_text(q, context) for q in (res.get("evidence") or [])))
        ok3 = bool(schema_ok and quotes_ok)
        if ok3:
            ev_n = len(res.get("evidence") or [])
            _print_step(3, "任务样例", True,
                        f"{ms3} ms · verdict={res.get('verdict')} · evidence={ev_n} 条（引文回验通过）"
                        f" · provider={client.last_provider or '-'} · cached={client.last_cached}")
        else:
            _print_step(3, "任务样例", False,
                        f"{ms3} ms · {client.last_error or 'schema/引文回验未通过'}")
            return 2

        print("冒烟通过：连通 / JSON 能力 / 任务样例全部 OK。", flush=True)
        return 0
    finally:
        if mock_handle is not None:
            mock_handle.stop()


if __name__ == "__main__":
    raise SystemExit(main())
