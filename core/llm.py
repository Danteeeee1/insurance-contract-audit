"""OpenAI 兼容大模型客户端（第四步 T4' 升级；旧构造与调用签名保持兼容）。

设计原则：
1. 规则引擎优先。数值型、关键词型判断不经过模型，离线可用、结果可复现。
2. 模型只做"语义判断"与"措辞"，且必须返回结构化 JSON；
3. 模型不得自行引用法条 —— 依据由要点包固定注入，避免条号编造；
4. 传输层委托给 core.llm_router.LLMRouter（多 provider / 重试 / fallback / json_mode 降级 /
   缓存 / 并发 / 预算 / LLM_MOCK=1），本模块保留领域 prompt、schema 校验与引文回验。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from .llm_router import (
    DEFAULT_BASE,
    DEFAULT_MODEL,
    TASK_MAX_TOKENS,
    ChatOutcome,
    LLMRouter,
    build_router,
    loose_text,
    normalize_endpoint,
    parse_json_loose,
    quote_in_text,
)


def _schema_items(p: Any) -> bool:
    return (isinstance(p, dict) and isinstance(p.get("items"), list)
            and all(isinstance(x, dict) for x in p.get("items") or []))


def provider_problems(client: "LLMClient") -> List[str]:
    """列出一个已构造客户端里不可用 provider 的具体缺项（用于界面/CLI 诊断）。"""
    out: List[str] = []
    try:
        infos = client.providers_info()
    except Exception:
        return out
    for p in infos:
        if p.get("configured"):
            continue
        name = p.get("name") or "?"
        if not p.get("available"):
            out.append(f"{name} 不可用（{p.get('unavailable_reason') or '原因未知'}）")
            continue
        miss = []
        if not p.get("endpoint"):
            miss.append("Base URL")
        if not p.get("model"):
            miss.append("模型名")
        if not miss:
            miss.append("API Key（或 api_key_env 指向的环境变量未设置）")
        out.append(f"{name} 缺少 " + "、".join(miss))
    return out


class LLMClient:
    """兼容旧构造：LLMClient(api_key=, base_url=, model=, timeout=)；
    新增：LLMClient.from_config(llm_cfg) / LLMClient(config=llm_cfg, provider="bank_llm")。
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = DEFAULT_BASE,
        model: str = DEFAULT_MODEL,
        timeout: int = 90,
        config: Optional[Dict[str, Any]] = None,
        provider: Optional[str] = None,
    ):
        if config is not None:
            cfg: Dict[str, Any] = dict(config or {})
            has_providers = isinstance(cfg.get("providers"), list) and bool(cfg.get("providers"))
            if not has_providers:
                if api_key:
                    cfg["api_key"] = api_key
                if base_url and (base_url != DEFAULT_BASE or not cfg.get("base_url")):
                    cfg["base_url"] = base_url
                if model and (model != DEFAULT_MODEL or not cfg.get("model")):
                    cfg["model"] = model
                if cfg.get("timeout") is None:
                    cfg["timeout"] = timeout
            self.router: LLMRouter = build_router(cfg, provider=provider)
        else:
            cfg = {
                "providers": [{
                    "name": provider or "default",
                    "base_url": base_url,
                    "model": model,
                    "api_key": api_key,
                    "timeout": timeout,
                    "tasks": ["judge", "anchor", "recheck"],
                }],
            }
            # 直接构造：显式参数优先；仍允许 LLM_MOCK=1 覆盖
            self.router = build_router(cfg, provider=provider, respect_env=False)

        p = self.router.primary_provider()
        self.api_key = p.api_key if p is not None else ""
        self.base_url = p.base_url if p is not None else ""
        self.model = p.model if p is not None else ""
        self.timeout = p.timeout if p is not None else float(timeout)
        self.last_error: Optional[str] = None
        self.last_provider: str = ""
        self.last_usage: Optional[Dict[str, Any]] = None
        self.last_cached: bool = False
        self.last_attempts: int = 0
        self.last_rejected: Optional[Dict[str, Any]] = None  # 引文回验失败被拒的模型输出（供参考）

    @classmethod
    def from_config(cls, llm_cfg: Optional[Dict[str, Any]] = None, *,
                    provider: Optional[str] = None, timeout: int = 90) -> "LLMClient":
        """按配置段构建（支持多 provider、LLM_* env 优先、LLM_MOCK=1）。"""
        return cls(config=llm_cfg or {}, provider=provider, timeout=timeout)

    @classmethod
    def from_ui_or_providers(cls, llm_cfg: Optional[Dict[str, Any]] = None,
                             api_key: str = "", base_url: str = "", model: str = ""
                             ) -> Tuple[Optional["LLMClient"], Dict[str, Any]]:
        """构造客户端并返回诊断信息：llm.providers 不可用时，用界面填写的 API Key 兜底为单段配置。

        规则（界面/CLI 共用）：
        1. llm.providers 存在且至少一个可用 → 使用 providers（界面字段不参与）；
        2. providers 存在但都不可用（示例占位符 / api_key_env 未设置等）且界面填了 API Key →
           用界面 API Key、Base URL、模型名按单段配置兜底；info["fallback"]=True，diag 说明原因；
        3. providers 存在、都不可用、界面也没填 Key → (None, info)，diag 写明各 provider 缺项，
           并说明「存在 providers 时界面 Key 不生效」及修复方式；
        4. 无 providers → 使用界面字段构造单段客户端（原行为）。
        返回 (client|None, info)；info 字段：mode(providers|ui_fallback|single|none)、fallback、
        providers_present、problems、diag。
        """
        info: Dict[str, Any] = {"mode": "none", "fallback": False, "providers_present": False,
                                "problems": [], "diag": ""}
        cfg = dict(llm_cfg or {})
        prov_list = cfg.get("providers")
        has_providers = isinstance(prov_list, list) and any(bool(x) for x in prov_list)
        info["providers_present"] = has_providers
        ui_key = str(api_key or "").strip()
        ui_base = str(base_url or "").strip()
        ui_model = str(model or "").strip()

        if has_providers:
            cli: Optional["LLMClient"] = None
            try:
                cli = cls.from_config(cfg)
            except Exception as exc:
                info["problems"].append(f"providers 配置解析失败：{type(exc).__name__}: {exc}")
            if cli is not None and cli.enabled:
                info["mode"] = "providers"
                return cli, info
            problems = list(info["problems"])
            if cli is not None and not problems:
                problems = provider_problems(cli)
            info["problems"] = problems
            prob_txt = "；".join(problems) or "没有可用 provider"

            if ui_key:
                fb = {k: v for k, v in cfg.items() if k not in ("providers", "fallback")}
                fb["api_key"] = ui_key
                if ui_base:
                    fb["base_url"] = ui_base
                if ui_model:
                    fb["model"] = ui_model
                fb["active"] = "ui_fallback"
                try:
                    cli2 = cls.from_config(fb)
                except Exception as exc:
                    info["diag"] = (f"config.yaml 的 llm.providers 无可用端点（{prob_txt}），"
                                    f"界面 API Key 兜底失败：{type(exc).__name__}: {exc}")
                    return None, info
                if cli2 is not None and cli2.enabled:
                    info["mode"] = "ui_fallback"
                    info["fallback"] = True
                    info["diag"] = (
                        f"config.yaml 的 llm.providers 无可用端点（{prob_txt}）；"
                        f"已改用界面填写的 API Key（Base URL：{cli2.base_url}，模型：{cli2.model}）按单段配置兜底运行。"
                        "如需固定生效，请删除 config.yaml 中 llm.providers 整段（改为单段 api_key/base_url/model），"
                        "或在 providers 中配置真实可用端点与实际密钥/环境变量。"
                    )
                    return cli2, info
                info["diag"] = (f"config.yaml 的 llm.providers 无可用端点（{prob_txt}），"
                                "界面 API Key 兜底仍不可用（请检查 Base URL 与模型名）。")
                return None, info

            info["diag"] = (
                f"config.yaml 的 llm.providers 无可用端点（{prob_txt}），界面也未填写 API Key。"
                "存在 llm.providers 时程序优先读 providers，界面 API Key 不会生效；"
                "请在界面填写 API Key 后重试（将自动走界面 Key 兜底），或删除 config.yaml 中 llm.providers 整段改为单段配置，"
                "或在 providers 中配置真实密钥 / 设置对应 api_key_env 环境变量。"
            )
            return None, info

        # 无 providers：界面单段字段（原行为）
        cli3: Optional["LLMClient"] = None
        try:
            cli3 = cls(api_key=ui_key, base_url=base_url or "", model=model or "")
        except Exception:
            cli3 = None
        if cli3 is not None and cli3.enabled:
            info["mode"] = "single"
            return cli3, info
        return None, info

    # ------------------------------------------------------------------ 状态/探测
    @property
    def enabled(self) -> bool:
        return bool(self.router.usable)

    def identity(self) -> str:
        """用于界面缓存 key：所有已配置 provider 的 name|endpoint|model。"""
        parts = [p.identity() for p in self.router.providers if p.configured]
        return "+".join(parts) if parts else "none"

    def providers_info(self) -> List[Dict[str, Any]]:
        return self.router.providers_info()

    def begin_run(self, seconds: Optional[float] = None) -> None:
        """开始一份合同的整体预算计时（默认 180s）。"""
        self.router.begin_run(seconds)

    def reset_runtime(self) -> None:
        self.router.reset_runtime()

    def test_connection(self, timeout: float = 15.0) -> Dict:
        """测试 API 连接（最小请求）：验证 Base URL、API Key 与模型名是否可用。

        返回 {ok, latency_ms, message, status, model, endpoint}；不发送任何业务/合同数据，max_tokens=5。
        供界面「测试 API 连接」按钮、tools/llm_smoke.py 及部署前自检调用。
        """
        endpoint = normalize_endpoint(self.base_url)
        t0 = time.perf_counter()

        def _fail(msg: str, status: Optional[int] = None) -> Dict:
            return {"ok": False, "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "message": msg, "status": status, "model": self.model, "endpoint": endpoint}

        if not self.enabled:
            return _fail(self.router._no_provider_error("judge") if self.router.providers else "未配置 API Key")
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": "请只回复：OK"}],
            "temperature": 0,
            "max_tokens": 5,
            "stream": False,
        }
        try:
            resp = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            )
        except requests.exceptions.Timeout:
            return _fail(f"连接超时（>{timeout:g}s）：请检查 Base URL、网络或代理设置")
        except requests.exceptions.SSLError as exc:
            return _fail(f"SSL 证书校验失败：{exc}")
        except requests.exceptions.ConnectionError as exc:
            return _fail(f"无法连接 API 地址（请确认 Base URL 可访问且不是本机代理地址）：{str(exc)[:120]}")
        except Exception as exc:
            return _fail(f"{type(exc).__name__}: {exc}")
        ms = int((time.perf_counter() - t0) * 1000)
        if resp.status_code == 200:
            try:
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
            except Exception:
                return _fail("HTTP 200 但响应不是有效的对话补全格式，请检查 Base URL 是否为 OpenAI 兼容端点", 200)
            reply = re.sub(r"\s+", " ", str(content or "")).strip()[:40]
            return {"ok": True, "latency_ms": ms, "message": f"连接成功（模型回复：{reply or '空'}）",
                    "status": 200, "model": data.get("model") or self.model, "endpoint": endpoint}
        detail = ""
        try:
            j = resp.json()
            err = j.get("error") if isinstance(j, dict) else None
            if isinstance(err, dict):
                detail = str(err.get("message") or err)
            elif err:
                detail = str(err)
            elif isinstance(j, dict):
                detail = str(j.get("message") or "")
        except Exception:
            detail = (resp.text or "")
        detail = re.sub(r"\s+", " ", str(detail)).strip()
        if self.api_key:
            detail = detail.replace(self.api_key, "***")
        detail = detail[:200]
        hints = {
            401: "API Key 无效或未授权，请检查 Key 是否正确/已过期",
            402: "账户余额不足或额度受限，请充值或更换 Key",
            403: "无权访问该模型或接口，请检查账号权限",
            404: "接口或模型不存在，请检查 Base URL 与模型名",
            429: "请求过于频繁或额度受限，请稍后重试",
        }
        hint = hints.get(resp.status_code, "请求失败，请检查 Base URL 与模型名")
        return _fail(f"HTTP {resp.status_code}：{hint}" + (f"（{detail}）" if detail else ""), resp.status_code)

    # ------------------------------------------------------------------ 传输封装
    def _chat(self, system: str, user: str, json_mode: bool = True,
              timeout: Optional[float] = None, task: str = "default",
              max_tokens: Optional[int] = None) -> Optional[str]:
        """旧接口：返回原始回复文本（调用方自行解析 JSON）。"""
        out = self.router.chat(
            system, user, task=task, max_tokens=max_tokens or TASK_MAX_TOKENS.get(task, 1200),
            json_mode=json_mode, timeout=timeout,
            cache_validate=(lambda p: isinstance(p, (dict, list))) if json_mode else None,
        )
        self.last_provider = out.provider
        self.last_usage = out.usage
        self.last_cached = out.cached
        self.last_attempts = out.attempts
        if not out.ok:
            self.last_error = out.error or "模型调用失败"
            return None
        self.last_error = None
        return out.content

    def _call_json(
        self,
        system: str,
        user: str,
        *,
        task: str,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        json_mode: bool = True,
        schema: Optional[Callable[[Any], bool]] = None,
        accept: Optional[Callable[[Any], bool]] = None,
        cache_check: Optional[Callable[[Any], bool]] = None,
    ) -> Any:
        """统一 JSON 调用：router 负责传输/容错/缓存，client 负责 schema 与引文回验。"""

        def _validator(parsed: Any) -> bool:
            if cache_check is not None:
                return bool(cache_check(parsed))
            if accept is not None:
                return bool(accept(parsed))
            if schema is not None:
                return bool(schema(parsed))
            return isinstance(parsed, (dict, list))

        out = self.router.chat(
            system, user, task=task, max_tokens=max_tokens or TASK_MAX_TOKENS.get(task, 1200),
            json_mode=json_mode, timeout=timeout, cache_validate=_validator,
        )
        self.last_provider = out.provider
        self.last_usage = out.usage
        self.last_cached = out.cached
        self.last_attempts = out.attempts
        self.last_rejected = None
        if not out.ok:
            self.last_error = out.error or "模型调用失败"
            return None
        parsed = out.parsed
        if schema is not None and not schema(parsed):
            self.last_error = "模型输出结构不符合任务 schema"
            return None
        if accept is not None and not accept(parsed):
            self.last_rejected = parsed
            self.last_error = "模型引文未通过原文回验"
            return None
        self.last_error = None
        return parsed

    @staticmethod
    def _parse_json(text: Optional[str]):
        return parse_json_loose(text)

    # ------------------------------------------------------------------ 任务方法
    def classify_contract(self, system: str, user: str) -> Optional[Dict]:
        """低置信合同类型复核（core.classify.llm_refine 调用；单次、8 秒超时）。"""
        def _ok(p: Any) -> bool:
            return isinstance(p, dict) and "primary" in p and isinstance(p.get("additional") or [], list)

        return self._call_json(system, user, task="classify_contract", max_tokens=300,
                               timeout=8, schema=_ok)

    def route_packs(self, system: str, user: str) -> Optional[Dict]:
        """AI 参与选包与适用性判断（core.classify.ai_route 调用；单次，45 秒超时）。"""
        def _ok(p: Any) -> bool:
            return (isinstance(p, dict) and "gate" in p and isinstance(p.get("packs"), list))

        return self._call_json(system, user, task="route_packs", max_tokens=1200,
                               timeout=45, schema=_ok)

    def review_findings(self, system: str, user: str) -> Optional[Dict]:
        """规则结论复核 / 通过项反查 / 人工项预审（返回 {items:[...]}）。"""
        def _quote_ok(p: Any) -> bool:
            if not _schema_items(p):
                return False
            allowed = str(user or "")
            for it in p.get("items") or []:
                q = it.get("quote")
                if isinstance(q, str) and q.strip() and not quote_in_text(q, allowed):
                    return False
            return True

        return self._call_json(system, user, task="review_findings", max_tokens=1600,
                               timeout=90, schema=_schema_items, cache_check=_quote_ok)

    def judge(self, checkpoint: dict, context: str, doc_name: str) -> Optional[Dict]:
        """对单个要点做语义判定。返回 {verdict, reason, evidence:[原文片段], suggestion}"""
        ask = (checkpoint.get("params") or {}).get("ask") or checkpoint.get("requirement", "")
        basis_txt = "\n".join(
            f"- {b['citation']}：{re.sub(chr(10), ' ', b['text'])[:300]}"
            for b in checkpoint.get("_basis", [])
        )
        dom = str(checkpoint.get("_domain") or "")
        who = "银行合同" if "银行" in dom else ("保险合同" if dom else "保险合同与银行合同")
        system = (
            f"你是{who}条款合规审查专家。你的任务是对照给定的审查要点，判断合同条款是否合规。\n"
            "硬性规则：\n"
            "1. 只依据【条款原文】作答，不得引用你记忆中的法条或案例；依据由系统提供，不要自行添加。\n"
            "2. evidence 必须逐字摘自【条款原文】，不得改写、不得拼接不存在的句子；找不到原文时 evidence 为空数组。\n"
            "3. verdict 只能取：不合规 / 需人工确认 / 合规。证据不足或条款未涉及该事项时选 需人工确认。\n"
            "4. verdict 为“需人工确认”时，也必须在 evidence 中逐字摘录与该要点最相关的 1–2 句条款原文，"
            "供系统在原件上标出、供人工核对；只有整份条款完全未涉及该事项时才返回空数组。\n"
            "5. verdict 为“不合规”或“合规”时，evidence 必须给出支撑该结论的原文句子，否则不得下结论。\n"
            "6. 输出严格 JSON：{\"verdict\":\"\",\"reason\":\"不超过120字\",\"evidence\":[\"...\"],\"suggestion\":\"不超过80字\"}"
        )
        user = (
            f"【合同名称】{doc_name}\n"
            f"【审查要点】{checkpoint.get('title')}\n"
            f"【标准要求】{re.sub(chr(10), ' ', checkpoint.get('requirement', ''))}\n"
            f"【判定任务】{re.sub(chr(10), ' ', ask)}\n"
            f"【依据（仅供理解，不要引用）】\n{basis_txt or '（无）'}\n\n"
            f"【条款原文】\n{context}\n\n请输出 JSON。"
        )

        def _schema(p: Any) -> bool:
            if not isinstance(p, dict):
                return False
            v = str(p.get("verdict") or "").strip()
            if v not in ("不合规", "合规", "需人工确认"):
                return False
            ev = p.get("evidence")
            return isinstance(ev, list) and all(isinstance(x, str) for x in ev)

        def _accept(p: Any) -> bool:
            if not _schema(p):
                return False
            ev = [x.strip() for x in p.get("evidence") or [] if isinstance(x, str) and x.strip()]
            valid = [x for x in ev if quote_in_text(x, context)]
            if ev and len(valid) < len(ev):
                return False  # 引文回验失败：只要含编造/无法定位引文即不采信（不改写，保证重复校验一致）
            p["evidence"] = valid
            v = str(p.get("verdict") or "").strip()
            if v in ("不合规", "合规"):
                return bool(valid)
            return True

        res = self._call_json(system, user, task="judge", max_tokens=TASK_MAX_TOKENS["judge"],
                              schema=_schema, accept=_accept, cache_check=_accept)
        if res is None and self.last_error == "模型引文未通过原文回验":
            # 引文回验失败自动重试 1 次：提示模型逐字复制原文原句（宁少勿错），system 变化使缓存不命中
            system_retry = system + (
                "\n7. 重要：上一轮 evidence 中出现了无法在【条款原文】逐字定位的句子。本次 evidence 的每一句都必须是"
                "【条款原文】里连续出现的原句（可整句截取，不得改写、拼接、增删字词或使用省略号）；"
                "如无法逐字引用，请将 evidence 置为空数组并把 verdict 设为“需人工确认”。"
            )
            res = self._call_json(system_retry, user, task="judge", max_tokens=TASK_MAX_TOKENS["judge"],
                                  schema=_schema, accept=_accept, cache_check=_accept)
        return res

    def find_anchor(self, checkpoint: dict, context: str, doc_name: str) -> Optional[Dict]:
        """规则类/语义类要点没有可定位锚点时，让模型在候选条款中挑出最相关的原文。"""
        system = (
            "你是合同条款检索助手。给定审查要点与【候选条款原文】，请找出与该要点最相关的 1–3 句原文。\n"
            "硬性规则：\n"
            "1. quotes 只能从【候选条款原文】逐字摘录，不得改写、不得总结、不得跨句拼接；\n"
            "2. 即使条款没有直接约定该事项，也要摘录最可能相关（如释义、除外、申请材料、解除合同）的原文；\n"
            "3. 完全没有相关表述时 quotes 返回空数组。\n"
            "输出 JSON：{\"quotes\":[\"...\"]}"
        )
        user = (
            f"【合同名称】{doc_name}\n"
            f"【审查要点】{checkpoint.get('title')}\n"
            f"【标准要求】{re.sub(chr(10), ' ', checkpoint.get('requirement', ''))[:300]}\n"
            f"【候选条款原文】\n{context}\n\n请输出 JSON。"
        )

        def _schema(p: Any) -> bool:
            return isinstance(p, dict) and isinstance(p.get("quotes"), list)

        def _accept(p: Any) -> bool:
            if not _schema(p):
                return False
            qs = [str(x).strip() for x in p.get("quotes") or [] if isinstance(x, str) and str(x).strip()]
            valid = [x for x in qs if quote_in_text(x, context)]
            p["quotes"] = valid
            return bool(valid) or not qs

        return self._call_json(system, user, task="find_anchor", max_tokens=TASK_MAX_TOKENS["anchor"],
                               schema=_schema, accept=_accept, cache_check=_accept)

    def recheck(self, checkpoint: dict, context: str, doc_name: str,
                missing_desc: str = "", want_value: bool = False) -> Optional[Dict]:
        """规则引擎未检出时，让模型核对条款是否以其他表述约定了该事项。

        返回 {exists: true/false|null, value: number|null, quote: "逐字原文", reason: "..."}。
        value 只允许 model 给出纯数字，系统会用正则回验 quote 中确实出现该数字，防止编造。
        """
        system = (
            "你是保险合同与银行合同条款核查助手。规则引擎未能在条款中识别到某个审查要点，请你核对【条款原文】：\n"
            "1. 若条款以另一种表述实际包含了该要求：exists 填 true，并在 quote 中逐字摘录对应原文；\n"
            "2. 若条款只写了“由投保时约定/以保单载明为准”或表述含糊导致无法确定：exists 填 null，"
            "quote 逐字摘录该处原文，reason 说明原因；\n"
            "3. 若条款完全未涉及该事项：exists 填 false，quote 为空字符串；\n"
            "4. quote 必须逐字摘自【条款原文】，不得改写或拼接；\n"
            + ("5. 若原文明确给出了所需的具体数值，请在 value 中填纯数字（如 30、90、180），"
               "没有明确数值时 value 填 null。\n" if want_value else
               "5. value 固定填 null。\n")
            + "输出严格 JSON：{\"exists\":true,\"value\":null,\"quote\":\"\",\"reason\":\"不超过80字\"}"
        )
        user = (
            f"【合同名称】{doc_name}\n"
            f"【审查要点】{checkpoint.get('title')}\n"
            f"【标准要求】{re.sub(chr(10), ' ', checkpoint.get('requirement', ''))[:300]}\n"
            f"【规则引擎说明】{missing_desc[:200]}\n"
            f"【条款原文】\n{context}\n\n请输出 JSON。"
        )

        def _schema(p: Any) -> bool:
            if not isinstance(p, dict):
                return False
            if p.get("exists") not in (True, False, None):
                return False
            v = p.get("value")
            return v is None or isinstance(v, (int, float))

        def _accept(p: Any) -> bool:
            if not _schema(p):
                return False
            q = str(p.get("quote") or "").strip()
            if q and not quote_in_text(q, context):
                p["quote"] = ""
                q = ""
            if p.get("exists") is True and not q:
                return False
            return True

        return self._call_json(system, user, task="recheck", max_tokens=TASK_MAX_TOKENS["recheck"],
                               schema=_schema, accept=_accept, cache_check=_accept)

    def compare_claims(self, claims: List[str], context: str, doc_name: str) -> Optional[Dict]:
        """销售口径核查：把业务员的话术与条款逐条比对，四分类。"""
        system = (
            "你是保险销售行为合规审查专家。给定业务员的话术主张与保险合同条款原文，"
            "逐条判断每条主张在条款中是否有依据。\n"
            "分类只能取以下四种：\n"
            "A_条款明确支持：条款有对应约定且无条件限制；\n"
            "B_需附加条件但话术未说明：条款支持但附有期限、条件、限额、比例等限制；\n"
            "C_与条款矛盾：话术表述与条款约定不一致或条款明确排除；\n"
            "D_条款未提及：条款中找不到对应约定。\n"
            "硬性规则：quote 字段必须逐字摘录条款原文（D 类可为空）；不得编造条款内容。\n"
            "输出 JSON：{\"items\":[{\"claim\":\"原始主张\",\"category\":\"A_...\",\"quote\":\"\",\"page_hint\":\"\","
            "\"risk\":\"红线|高|中|提示\",\"advice\":\"不超过80字\"}]}"
        )
        claim_txt = "\n".join(f"{i+1}. {c}" for i, c in enumerate(claims))
        user = (
            f"【合同名称】{doc_name}\n【业务员主张】\n{claim_txt}\n\n【条款原文】\n{context}\n\n请输出 JSON。"
        )

        def _schema(p: Any) -> bool:
            if not _schema_items(p):
                return False
            for it in p.get("items") or []:
                if not isinstance(it.get("category"), str):
                    return False
            return True

        def _quote_ok(p: Any) -> bool:
            if not _schema(p):
                return False
            for it in p.get("items") or []:
                q = it.get("quote")
                if isinstance(q, str) and q.strip() and not quote_in_text(q, context):
                    return False
            return True

        def _accept(p: Any) -> bool:
            if not _schema(p):
                return False
            for it in p.get("items") or []:
                q = it.get("quote")
                if isinstance(q, str) and q.strip() and not quote_in_text(q, context):
                    it["quote"] = ""
            return True

        return self._call_json(system, user, task="compare_claims",
                               max_tokens=TASK_MAX_TOKENS["compare_claims"],
                               schema=_schema, accept=_accept, cache_check=_quote_ok)


    def classify_clause_lines(self, system: str, user: str, ids: List[int]) -> Optional[Dict]:
        """条款识别逐行标注：对一批行返回 {i, role, clause_no, title}。

        校验：每条 i 属于本批、不重复；role 在合法集合内。缺失行由调用方补问/兜底。
        """
        allowed = {"chapter", "section", "clause_head", "title_cont", "body", "noise"}
        id_set = set(int(x) for x in ids)

        def _schema(p: Any) -> bool:
            if not isinstance(p, dict) or not isinstance(p.get("lines"), list):
                return False
            seen = set()
            for it in p.get("lines") or []:
                if not isinstance(it, dict):
                    return False
                try:
                    i = int(it.get("i"))
                except (TypeError, ValueError):
                    return False
                if i not in id_set or i in seen:
                    return False
                role = str(it.get("role") or "").strip().lower()
                if role not in allowed:
                    return False
                seen.add(i)
            return bool(seen)

        return self._call_json(system, user, task="clause_line",
                               max_tokens=TASK_MAX_TOKENS["clause_line"],
                               schema=_schema, accept=_schema, cache_check=_schema)

    def extract_checkpoints(self, system: str, user: str, source_text: str) -> Optional[Dict]:
        """审查要点提炼：从法规/监管条文提炼要点草案（evidence 必须逐字来自给定原文）。"""
        def _schema(p: Any) -> bool:
            if not isinstance(p, dict):
                return False
            cps = p.get("checkpoints")
            if not isinstance(cps, list) or not (1 <= len(cps) <= 5):
                return False
            for c in cps:
                if not isinstance(c, dict):
                    return False
                for k in ("title", "requirement", "suggestion", "method", "level"):
                    if not isinstance(c.get(k), str) or not c.get(k).strip():
                        return False
                if not isinstance(c.get("params"), dict):
                    return False
                ev = c.get("evidence")
                if not (isinstance(ev, list) and 1 <= len(ev) <= 3 and all(isinstance(x, str) and x.strip() for x in ev)):
                    return False
            return True

        def _accept(p: Any) -> bool:
            if not _schema(p):
                return False
            for c in p["checkpoints"]:
                for q in c.get("evidence") or []:
                    if not quote_in_text(q, source_text):
                        return False
            return True

        return self._call_json(system, user, task="extract_checkpoints",
                               max_tokens=TASK_MAX_TOKENS["extract_checkpoints"],
                               schema=_schema, accept=_accept, cache_check=_accept)
