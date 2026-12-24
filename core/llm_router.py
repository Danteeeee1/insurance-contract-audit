# -*- coding: utf-8 -*-
"""OpenAI 兼容多 provider 适配层（第四步 T4'）。

职责：
- 配置：多 provider（active / fallback / tasks / compat / headers / verify）、env 优先
  （LLM_BASE_URL / LLM_API_KEY / LLM_MODEL，兼容旧 DEEPSEEK_* 与旧 llm 单段配置）、
  LLM_MOCK=1 强制走本地 mock；
- 请求：base_url 三种写法归一化到 `/chat/completions`；content 字符串或 content-parts 数组；
  忽略 reasoning_content；finish_reason=length 视为截断失败；记录 usage（不打正文）；
- 容错：429/5xx/超时/连接失败指数退避重试；401/403/404 不重试并标 provider 不可用转 fallback；
  400 且报错提到 response_format/json → 关闭该 provider json_mode 并立即重发 1 次；
  非法 JSON 用纠错提示重试 1 次；截断重试 1 次（提高 max_tokens）；
- 缓存：key = sha1(provider.name + base_url + model + system + user + json_mode)，
  只写入通过调用方 schema/引文校验的结果（`cache_validate`）；缓存文件不存正文以外的密钥；
- 并发：每个 provider 一个 BoundedSemaphore（concurrency）；
- 预算：`begin_run()` 后可设整体预算，到点后续调用直接失败（由引擎以“需人工确认”收尾）。
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TASKS = ["judge", "anchor", "recheck"]

TASK_ALIASES = {"find_anchor": "anchor", "anchor": "anchor", "judge": "judge", "recheck": "recheck"}
TASK_MAX_TOKENS = {
    "judge": 1000,
    "anchor": 600,
    "find_anchor": 600,
    "recheck": 500,
    "compare_claims": 1500,
    "classify_contract": 300,
    "route_packs": 1200,
    "review_findings": 1600,
    "advice": 1000,
    "extract_checkpoints": 2200,
    "clause_line": 3000,
    "default": 1200,
}


class BudgetExceeded(RuntimeError):
    """单份合同模型调用超过整体时间预算。"""


def _as_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("1", "true", "yes", "on", "y"):
            return True
        if s in ("0", "false", "no", "off", "n", ""):
            return False
    return default


def normalize_endpoint(base_url: str) -> str:
    """兼容三种写法：http://host/v1、http://host/v1/chat/completions、http://host → 统一 .../chat/completions。"""
    u = str(base_url or "").strip().rstrip("/")
    if not u:
        return ""
    if u.endswith("/chat/completions"):
        return u
    return u + "/chat/completions"


def parse_json_loose(text: Optional[str]) -> Any:
    """从模型输出里解析 JSON：去 Markdown 围栏、允许前后说明文字。失败返回 None。"""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    s = re.sub(r"^```(?:json|JSON)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s).strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(s):
        if ch in "[{":
            try:
                obj, _ = dec.raw_decode(s[i:])
                return obj
            except Exception:
                continue
    return None


_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def loose_text(s: Any) -> str:
    """引文回验用宽松口径：去空白/标点、转小写。"""
    return _PUNCT_RE.sub("", str(s or "")).lower()


def quote_in_text(quote: Any, text: Any) -> bool:
    """quote 是否逐字（宽松口径）出自 text。空 quote 视为不通过，由调用方按字段语义处理。"""
    q = loose_text(quote)
    t = loose_text(text)
    return bool(q) and len(q) >= 1 and q in t


@dataclass
class ChatOutcome:
    ok: bool
    parsed: Any = None
    content: Optional[str] = None
    provider: str = ""
    error: Optional[str] = None
    cached: bool = False
    attempts: int = 0
    usage: Optional[Dict[str, Any]] = None
    status: Optional[int] = None


class Provider:
    def __init__(
        self,
        name: str,
        base_url: str = "",
        model: str = "",
        api_key: str = "",
        timeout: float = 60.0,
        max_ctx: int = 32768,
        concurrency: int = 4,
        tasks: Optional[Sequence[str]] = None,
        compat: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        verify: Any = True,
    ):
        self.name = str(name or "default").strip()
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.model = str(model or "").strip()
        self.api_key = str(api_key or "").strip()
        try:
            self.timeout = float(timeout or 60)
        except Exception:
            self.timeout = 60.0
        try:
            self.max_ctx = int(max_ctx or 32768)
        except Exception:
            self.max_ctx = 32768
        try:
            self.concurrency = max(1, int(concurrency or 1))
        except Exception:
            self.concurrency = 1
        self.tasks = [str(x).strip().lower() for x in (tasks or DEFAULT_TASKS) if str(x).strip()]
        self.compat = dict(compat or {})
        self.headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.verify = verify
        self.json_mode_state = self._initial_json_mode()
        self.available = True
        self.unavailable_reason = ""
        self.semaphore = threading.BoundedSemaphore(self.concurrency)

    def _initial_json_mode(self) -> str:
        raw = self.compat.get("json_mode", "auto")
        if raw is True:
            return "on"
        if raw is False:
            return "off"
        s = str(raw or "auto").strip().lower()
        if s in ("true", "on", "always", "yes", "1"):
            return "on"
        if s in ("false", "off", "never", "no", "0"):
            return "off"
        return "auto"

    @property
    def endpoint(self) -> str:
        return normalize_endpoint(self.base_url)

    @property
    def configured(self) -> bool:
        return bool(self.available and self.api_key and self.endpoint and self.model)

    def identity(self) -> str:
        return f"{self.name}|{self.endpoint}|{self.model}"

    def mark_unavailable(self, reason: str) -> None:
        self.available = False
        self.unavailable_reason = str(reason or "")[:160]

    def reset_runtime(self) -> None:
        self.available = True
        self.unavailable_reason = ""
        self.json_mode_state = self._initial_json_mode()

    def info(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "base_url": self.base_url,
            "endpoint": self.endpoint,
            "model": self.model,
            "configured": bool(self.api_key and self.endpoint and self.model),
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "tasks": list(self.tasks),
            "json_mode": self.json_mode_state,
            "timeout": self.timeout,
            "max_ctx": self.max_ctx,
            "concurrency": self.concurrency,
        }


def _provider_from_mapping(p: Dict[str, Any], defaults: Dict[str, Any], idx: int) -> Provider:
    name = str(p.get("name") or f"provider_{idx + 1}").strip()
    api_key = p.get("api_key")
    if not api_key and p.get("api_key_env"):
        api_key = os.environ.get(str(p["api_key_env"]), "")
    if api_key is None:
        api_key = ""
    compat = dict(defaults.get("compat") or {})
    compat.update(p.get("compat") or {})
    headers = dict(defaults.get("headers") or {})
    headers.update(p.get("headers") or {})
    verify = p.get("verify", defaults.get("verify", True))
    if isinstance(verify, str) and verify.strip().lower() in ("false", "0", "no"):
        verify = False
    tasks = p.get("tasks", defaults.get("tasks") or DEFAULT_TASKS)
    if isinstance(tasks, str):
        tasks = [x.strip() for x in tasks.split(",") if x.strip()]
    return Provider(
        name=name,
        base_url=p.get("base_url", defaults.get("base_url", "")),
        model=p.get("model", defaults.get("model", "")),
        api_key=api_key,
        timeout=p.get("timeout", defaults.get("timeout", 60)),
        max_ctx=p.get("max_ctx", defaults.get("max_ctx", 32768)),
        concurrency=p.get("concurrency", defaults.get("concurrency", 4)),
        tasks=tasks,
        compat=compat,
        headers=headers,
        verify=verify,
    )


def _mock_provider(mock_url: Optional[str] = None, timeout: float = 60.0) -> Provider:
    url = mock_url or os.environ.get("LLM_MOCK_URL") or "http://127.0.0.1:18080/v1"
    return Provider(
        name="mock",
        base_url=url,
        model=os.environ.get("LLM_MODEL") or "mock-model",
        api_key=os.environ.get("LLM_API_KEY") or "mock-key",
        timeout=timeout,
        concurrency=4,
        tasks=DEFAULT_TASKS,
        compat={"json_mode": "auto"},
    )


class LLMRouter:
    def __init__(
        self,
        providers: List[Provider],
        active: str = "",
        fallbacks: Optional[Sequence[str]] = None,
        retry_max: int = 2,
        backoff_mult: float = 1.5,
        backoff_base: float = 0.2,
        cache_enabled: bool = False,
        cache_dir: str = "",
        budget_sec: float = 180.0,
    ):
        self.providers = providers or []
        self.active = str(active or (self.providers[0].name if self.providers else ""))
        self.fallbacks = [str(x).strip() for x in (fallbacks or []) if str(x).strip()]
        self.retry_max = max(0, int(retry_max))
        self.backoff_mult = max(1.0, float(backoff_mult or 1.5))
        self.backoff_base = max(0.0, float(backoff_base if backoff_base is not None else 0.2))
        self.cache_enabled = bool(cache_enabled)
        self.cache_dir = str(cache_dir or "")
        self.budget_sec = float(budget_sec or 180.0)
        self.deadline: Optional[float] = None

    # ------------------------------------------------------------ 状态
    @property
    def usable(self) -> bool:
        return any(p.configured for p in self.providers)

    def primary_provider(self) -> Optional[Provider]:
        p = next((x for x in self.providers if x.name == self.active), None)
        if p is not None:
            return p
        return self.providers[0] if self.providers else None

    def providers_info(self) -> List[Dict[str, Any]]:
        return [p.info() for p in self.providers]

    def reset_runtime(self) -> None:
        for p in self.providers:
            p.reset_runtime()
        self.deadline = None

    def begin_run(self, seconds: Optional[float] = None) -> None:
        self.deadline = time.time() + float(self.budget_sec if seconds is None else seconds)

    def remaining(self) -> Optional[float]:
        if self.deadline is None:
            return None
        return self.deadline - time.time()

    def _active_configured(self) -> Optional[Provider]:
        p = next((x for x in self.providers if x.name == self.active), None)
        if p is not None and p.configured:
            return p
        return None

    def _chain(self, task: str) -> List[Provider]:
        t = TASK_ALIASES.get(str(task or "").lower(), str(task or "").lower())
        chain: List[Provider] = []
        if t == "judge":
            p = self._active_configured()
            if p is not None:
                chain.append(p)
        elif t in ("anchor", "recheck"):
            for p in self.providers:
                if p.configured and (not p.tasks or t in p.tasks):
                    chain.append(p)
                    break
            if not chain:
                p = self._active_configured()
                if p is not None:
                    chain.append(p)
        else:
            p = self._active_configured()
            if p is not None:
                chain.append(p)
        for fb_name in self.fallbacks:
            if fb_name == (chain[0].name if chain else ""):
                continue
            p = next((x for x in self.providers if x.name == fb_name), None)
            if p is not None and p.configured and p not in chain:
                chain.append(p)
        return chain

    def _no_provider_error(self, task: str = "") -> str:
        if not self.providers:
            return "未配置任何模型 provider"
        details = []
        for p in self.providers:
            if not p.available:
                details.append(f"{p.name}: {p.unavailable_reason or '不可用'}")
            elif not p.api_key:
                details.append(f"{p.name}: 缺少 API Key")
            elif not p.base_url:
                details.append(f"{p.name}: 缺少 Base URL")
            elif not p.model:
                details.append(f"{p.name}: 缺少模型名")
        return ("没有可用模型（" + "；".join(details)[:240] + "）") if details else "没有可用模型"

    # ------------------------------------------------------------ 缓存
    def cache_key(self, p: Provider, system: str, user: str, json_mode: bool) -> str:
        raw = "\x1f".join([
            p.name, normalize_endpoint(p.base_url), p.model,
            str(system or ""), str(user or ""), "1" if json_mode else "0",
        ])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def _cache_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, key + ".json")

    def _cache_get(self, p: Provider, system: str, user: str, json_mode: bool) -> Any:
        if not (self.cache_enabled and self.cache_dir):
            return None
        path = self._cache_path(self.cache_key(p, system, user, json_mode))
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and "parsed" in data:
                return data["parsed"]
        except Exception:
            return None
        return None

    def _cache_put(self, p: Provider, system: str, user: str, json_mode: bool, parsed: Any) -> None:
        if not (self.cache_enabled and self.cache_dir) or parsed is None:
            return
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            path = self._cache_path(self.cache_key(p, system, user, json_mode))
            tmp = path + f".{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"parsed": parsed}, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:
            pass

    # ------------------------------------------------------------ HTTP
    @staticmethod
    def _scrub(text: str, key: str) -> str:
        s = str(text or "")
        if key and len(key) >= 6:
            s = s.replace(key, "***")
        return s

    def _error_detail(self, resp, key: str) -> str:
        detail = ""
        try:
            j = resp.json()
            if isinstance(j, dict):
                err = j.get("error")
                if isinstance(err, dict):
                    detail = str(err.get("message") or err)
                elif err:
                    detail = str(err)
                else:
                    detail = str(j.get("message") or "")
            else:
                detail = str(j)
        except Exception:
            detail = str(getattr(resp, "text", "") or "")
        detail = re.sub(r"\s+", " ", detail).strip()[:240]
        return self._scrub(detail, key)

    def _sleep_backoff(self, attempt: int) -> None:
        if self.backoff_base <= 0:
            return
        delay = self.backoff_base * (self.backoff_mult ** max(0, attempt - 1))
        delay += random.uniform(0, min(0.05, self.backoff_base * 0.2))
        time.sleep(min(delay, 3.0))

    def _post(self, p: Provider, messages: List[dict], max_tokens: int,
              send_json: bool, timeout: float) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": p.model,
            "messages": messages,
            "stream": False,
        }
        if p.compat.get("temperature", True) is not False:
            payload["temperature"] = 0.1
        field_name = str(p.compat.get("max_tokens_field") or "max_tokens")
        payload[field_name] = int(max_tokens)
        if send_json:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {p.api_key}", "Content-Type": "application/json"}
        headers.update(p.headers or {})

        acquired = False
        try:
            acquired = p.semaphore.acquire(timeout=max(0.1, float(timeout)))
        except Exception:
            acquired = True
        if not acquired:
            return {"ok": False, "status": None, "error": f"等待并发槽位超时（concurrency={p.concurrency}）",
                    "retryable": True}
        try:
            resp = requests.post(
                p.endpoint, headers=headers, json=payload, timeout=float(timeout),
                verify=p.verify,
            )
        except requests.exceptions.Timeout:
            return {"ok": False, "status": None, "error": f"请求超时（>{timeout:g}s）", "retryable": True}
        except requests.exceptions.SSLError as exc:
            return {"ok": False, "status": None, "error": self._scrub(f"SSL 校验失败: {exc}", p.api_key),
                    "retryable": False}
        except requests.exceptions.ConnectionError as exc:
            return {"ok": False, "status": None, "error": self._scrub(f"连接失败: {exc}", p.api_key),
                    "retryable": True}
        except requests.exceptions.RequestException as exc:
            return {"ok": False, "status": None,
                    "error": self._scrub(f"{type(exc).__name__}: {exc}", p.api_key), "retryable": True}
        finally:
            if acquired:
                try:
                    p.semaphore.release()
                except Exception:
                    pass

        if resp.status_code != 200:
            detail = self._error_detail(resp, p.api_key)
            retryable = resp.status_code == 429 or resp.status_code >= 500
            return {"ok": False, "status": resp.status_code,
                    "error": f"HTTP {resp.status_code}: {detail}"[:400], "retryable": retryable}
        try:
            data = resp.json()
        except Exception:
            return {"ok": False, "status": 200, "error": "HTTP 200 但响应不是有效 JSON", "retryable": False}
        if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
            return {"ok": False, "status": 200,
                    "error": "HTTP 200 但响应缺少 choices（非 OpenAI 兼容格式）", "retryable": False}
        return {"ok": True, "status": 200, "data": data}

    @staticmethod
    def _content_text(message: dict) -> Optional[str]:
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: List[str] = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    txt = item.get("text")
                    if isinstance(txt, str):
                        parts.append(txt)
                    elif isinstance(txt, dict) and isinstance(txt.get("value"), str):
                        parts.append(txt["value"])
            return "".join(parts)
        return None

    def _call_provider(self, p: Provider, system: str, user: str, *, task: str,
                       max_tokens: Optional[int], json_mode: bool,
                       timeout: Optional[float]) -> ChatOutcome:
        task_key = TASK_ALIASES.get(str(task or "").lower(), str(task or "").lower())
        tok = int(max_tokens or TASK_MAX_TOKENS.get(task_key, TASK_MAX_TOKENS["default"]))
        messages: List[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        attempts = 0
        retries = 0
        trunc_retried = False
        json_retried = False
        downgrade_retried = False

        while True:
            rem = self.remaining()
            if rem is not None and rem <= 0:
                return ChatOutcome(ok=False, error="超过整体模型预算，已停止后续调用", attempts=attempts)
            attempts += 1
            ptimeout = float(timeout or p.timeout)
            if rem is not None:
                ptimeout = max(1.0, min(ptimeout, rem))
            send_json = bool(json_mode and p.json_mode_state != "off")
            res = self._post(p, messages, tok, send_json, ptimeout)
            if not res.get("ok"):
                status = res.get("status")
                err = str(res.get("error") or "")
                low = err.lower()
                if (status == 400 and send_json and not downgrade_retried
                        and ("response_format" in low or "json_object" in low or "json mode" in low)):
                    p.json_mode_state = "off"
                    downgrade_retried = True
                    continue
                if status in (401, 403, 404):
                    p.mark_unavailable(f"HTTP {status}: {err[:80]}")
                    return ChatOutcome(ok=False, error=err[:300], attempts=attempts, status=status)
                if res.get("retryable") and retries < self.retry_max:
                    retries += 1
                    self._sleep_backoff(retries)
                    continue
                return ChatOutcome(ok=False, error=err[:300], attempts=attempts, status=status)

            data = res["data"]
            try:
                choice = data["choices"][0]
                if not isinstance(choice, dict):
                    raise ValueError("choice not dict")
            except Exception:
                return ChatOutcome(ok=False, error="响应 choices[0] 格式不合法", attempts=attempts, status=200)
            finish = str(choice.get("finish_reason") or "")
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
            if finish == "length":
                if not trunc_retried:
                    trunc_retried = True
                    tok = min(max(tok + 256, int(tok * 1.5)),
                              max(256, int(p.max_ctx * 0.8)))
                    continue
                return ChatOutcome(ok=False, error="输出被截断（finish_reason=length）", attempts=attempts,
                                   status=200, usage=usage)
            message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            content = self._content_text(message)
            if content is None or (json_mode and not str(content).strip()):
                return ChatOutcome(ok=False, error="响应 message.content 为空或格式不支持",
                                   attempts=attempts, status=200, usage=usage)
            if not json_mode:
                return ChatOutcome(ok=True, content=content, parsed=None, attempts=attempts,
                                   usage=usage, status=200)
            parsed = parse_json_loose(content)
            if parsed is None:
                if not json_retried:
                    json_retried = True
                    suffix = ("\n\n【格式纠错】上一次输出不是合法 JSON。请只输出一个严格 JSON 对象或数组，"
                              "不要任何解释、前后缀或 Markdown 代码围栏。")
                    messages = [
                        {"role": "system", "content": system},
                        {"role": "user", "content": str(user) + suffix},
                    ]
                    continue
                return ChatOutcome(ok=False, error="模型输出不是合法 JSON", attempts=attempts,
                                   status=200, usage=usage)
            return ChatOutcome(ok=True, parsed=parsed, content=content, attempts=attempts,
                               usage=usage, status=200)

    # ------------------------------------------------------------ 入口
    def chat(
        self,
        system: str,
        user: str,
        *,
        task: str = "default",
        max_tokens: Optional[int] = None,
        json_mode: bool = True,
        timeout: Optional[float] = None,
        cache_validate: Optional[Callable[[Any], bool]] = None,
        use_cache: bool = True,
    ) -> ChatOutcome:
        if not self.usable:
            return ChatOutcome(ok=False, error=self._no_provider_error(task))
        task_key = TASK_ALIASES.get(str(task or "").lower(), str(task or "").lower())
        chain = self._chain(task_key)
        if not chain:
            return ChatOutcome(ok=False, error=self._no_provider_error(task_key))
        want_json = bool(json_mode)
        if want_json and self.cache_enabled and use_cache:
            for p in chain:
                got = self._cache_get(p, system, user, want_json)
                if got is not None:
                    return ChatOutcome(ok=True, parsed=got, provider=p.name, cached=True)
        total_attempts = 0
        errors: List[str] = []
        for p in chain:
            out = self._call_provider(p, system, user, task=task_key,
                                      max_tokens=max_tokens, json_mode=want_json, timeout=timeout)
            total_attempts += out.attempts
            if out.ok:
                out.provider = p.name
                out.attempts = total_attempts
                if want_json and out.parsed is not None:
                    ok_cache = True
                    if cache_validate is not None:
                        try:
                            ok_cache = bool(cache_validate(out.parsed))
                        except Exception:
                            ok_cache = False
                    if ok_cache and self.cache_enabled and use_cache:
                        self._cache_put(p, system, user, want_json, out.parsed)
                return out
            errors.append(f"{p.name}: {out.error or '失败'}")
        return ChatOutcome(ok=False, error=("；".join(errors))[:500], attempts=total_attempts)


def build_router(llm_cfg: Optional[Dict[str, Any]] = None,
                 provider: Optional[str] = None,
                 mock_url: Optional[str] = None,
                 respect_env: bool = True) -> LLMRouter:
    """由 `llm` 配置段构建路由（兼容旧单段配置；env 优先；LLM_MOCK=1 走本地 mock）。"""
    cfg: Dict[str, Any] = dict(llm_cfg or {})
    providers_cfg = cfg.get("providers") if isinstance(cfg.get("providers"), list) else []
    active = str(provider or cfg.get("active") or "").strip()
    fallback_raw = cfg.get("fallback") or []
    if isinstance(fallback_raw, str):
        fallbacks = [x.strip() for x in re.split(r"[,，]", fallback_raw) if x.strip()]
    else:
        fallbacks = [str(x).strip() for x in fallback_raw if str(x).strip()]

    if providers_cfg:
        providers = [_provider_from_mapping(p if isinstance(p, dict) else {}, cfg, i)
                     for i, p in enumerate(providers_cfg)]
        if not active:
            active = providers[0].name
        # --- env 优先：LLM_* 覆盖 active/指定 provider
        env_base = os.environ.get("LLM_BASE_URL", "").strip() if respect_env else ""
        env_key = os.environ.get("LLM_API_KEY", "").strip() if respect_env else ""
        env_model = os.environ.get("LLM_MODEL", "").strip() if respect_env else ""
        if env_base or env_key or env_model:
            target_name = active
            tgt = next((p for p in providers if p.name == target_name), None)
            if tgt is not None:
                if env_base:
                    tgt.base_url = env_base.rstrip("/")
                if env_key:
                    tgt.api_key = env_key
                if env_model:
                    tgt.model = env_model
    else:
        env_base = ""
        env_key = ""
        env_model = ""
        if respect_env:
            env_base = (os.environ.get("LLM_BASE_URL", "").strip()
                        or os.environ.get("DEEPSEEK_BASE_URL", "").strip())
            env_key = (os.environ.get("LLM_API_KEY", "").strip()
                       or os.environ.get("DEEPSEEK_API_KEY", "").strip())
            env_model = (os.environ.get("LLM_MODEL", "").strip()
                         or os.environ.get("DEEPSEEK_MODEL", "").strip())
        base = str(cfg.get("base_url") or "").strip()
        key = str(cfg.get("api_key") or "").strip()
        model = str(cfg.get("model") or "").strip()
        if env_base:
            base = env_base
        if env_key:
            key = env_key
        if env_model:
            model = env_model
        allow_cloud = _as_bool(cfg.get("allow_cloud_default"), True)
        if not base:
            base = DEFAULT_BASE if allow_cloud else ""
        if not model and base:
            model = DEFAULT_MODEL
        pname = active or "default"
        active = pname
        p = Provider(
            name=pname, base_url=base, model=model, api_key=key,
            timeout=cfg.get("timeout", 90),
            max_ctx=cfg.get("max_ctx", 32768),
            concurrency=cfg.get("concurrency", 4),
            tasks=cfg.get("tasks") or DEFAULT_TASKS,
            compat=cfg.get("compat") or {},
            headers=cfg.get("headers") or {},
            verify=cfg.get("verify", True),
        )
        providers = [p]

    if _as_bool(os.environ.get("LLM_MOCK"), False):
        providers = [_mock_provider(mock_url=mock_url, timeout=cfg.get("timeout", 60))]
        active = "mock"
        fallbacks = []

    retry_cfg = cfg.get("retry") if isinstance(cfg.get("retry"), dict) else {}
    cache_cfg = cfg.get("cache") if isinstance(cfg.get("cache"), dict) else {}
    cache_enabled = _as_bool(cache_cfg.get("enabled", False))
    cache_dir = str(cache_cfg.get("dir") or "out/llm_cache")
    if cache_enabled and cache_dir and not os.path.isabs(cache_dir):
        cache_dir = str(ROOT_DIR / cache_dir)
    return LLMRouter(
        providers=providers,
        active=active or (providers[0].name if providers else ""),
        fallbacks=fallbacks,
        retry_max=int(retry_cfg.get("max", 2)),
        backoff_mult=float(retry_cfg.get("backoff", 1.5)),
        backoff_base=float(retry_cfg.get("backoff_sec", 0.2)),
        cache_enabled=cache_enabled,
        cache_dir=cache_dir if cache_enabled else "",
        budget_sec=float(cfg.get("budget_sec", 180)),
    )


def check_provider_connectivity(client, timeout: float = 15.0) -> Dict[str, Any]:
    """便捷函数：用 LLMClient 的主 provider 做最小连通性探测（供 smoke/界面复用）。"""
    return client.test_connection(timeout=timeout)
