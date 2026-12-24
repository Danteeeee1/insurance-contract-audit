# -*- coding: utf-8 -*-
"""OpenAI 兼容 mock server（第四步 T4'；仅监听 127.0.0.1，只用标准库）。

用法：
  python tools/mock_openai_server.py --port 18080
  LLM_MOCK=1 python tools/llm_smoke.py --mock          # 或自测进程内 start_mock_server()

端点：
  POST /v1/chat/completions    按提示词任务类型返回确定性合法 JSON（引文逐字摘自请求里的上下文）
  GET  /__stats                计数与最近请求信息（不打 key / 正文）
  POST /__config               注入故障：fail_next / status / reject_json_mode / invalid_json /
                               invalid_json_next / truncate / truncate_next / delay_ms
  POST /__reset                重置计数与故障配置
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Tuple


_DEFAULT_FAULTS = {
    "fail_next": 0,
    "status": 500,
    "reject_json_mode": False,
    "invalid_json": False,
    "invalid_json_next": 0,
    "truncate": False,
    "truncate_next": 0,
    "delay_ms": 0,
    "bad_quote": False,
    "bad_quote_next": 0,
}


def _section(user: str, marker: str) -> str:
    i = (user or "").find(marker)
    if i < 0:
        return ""
    rest = user[i + len(marker):]
    for stop in ("\n\n请输出", "\n### ", "\n【"):
        j = rest.find(stop)
        if j >= 0:
            rest = rest[:j]
    return rest.strip()


def _first_line(text: str, limit: int = 120) -> str:
    for ln in (text or "").splitlines():
        s = ln.strip()
        if len(s) >= 4:
            return s[:limit]
    return ""


def _items_for_review(user: str) -> list:
    cids = re.findall(r"###\s*\[\d+\]\s*([A-Za-z0-9]+-\d+)", user or "")
    items = []
    for cid in dict.fromkeys(cids):
        items.append({
            "cid": cid,
            "verdict": "维持",
            "suggested_status": "",
            "value": None,
            "quote": "",
            "reason": "mock 环境：维持规则结论",
        })
    return items


def build_mock_response(system: str, user: str) -> Any:
    """根据提示词类型返回确定性、可过 schema/引文回验的 JSON 对象。"""
    sys_txt = system or ""
    usr = user or ""

    # 0) 条款识别逐行标注（LLM 逐行参与条款切分：每行一个 role）
    if "条款识别逐行标注助手" in sys_txt:
        rows = re.findall(r"^\[(\d+)\]\s?(.*)$", usr, flags=re.M)
        out = []
        for sid, text in rows:
            t = (text or "").strip()
            role, cno, title = "body", "", ""
            m_ch = re.match(r"^第\s*[一二三四五六七八九十百零〇两\d]{1,4}\s*[章篇编]", t)
            m_sec = re.match(r"^第\s*[一二三四五六七八九十百零〇两\d]{1,4}\s*节", t)
            m_art = re.match(r"^第\s*([一二三四五六七八九十百零〇两\d]{1,4})\s*条", t)
            m_num = re.match(r"^(\d{1,2}[.．]\d{1,2})[\s　]+(\S.{0,30})$", t)
            if m_ch and len(t) <= 40:
                role = "chapter"
            elif m_sec and len(t) <= 40:
                role = "section"
            elif m_art and len(t) <= 60:
                role = "clause_head"
                cno = m_art.group(0).replace(" ", "")
                rest = t[m_art.end():].strip(" 　、.．:：")
                title = rest[:24] if rest and not any(c in rest for c in "。；;，,：:！!？?") else ""
            elif m_num and len(t) <= 40 and not any(c in t for c in "。；;，,：:！!？?"):
                role = "clause_head"
                cno = m_num.group(1)
                title = m_num.group(2).strip()[:24]
            else:
                role = "body"
            item = {"i": int(sid), "role": role}
            if cno:
                item["clause_no"] = cno
            if title:
                item["title"] = title
            out.append(item)
        return {"lines": out}

    # 1) 规则结论复核 / 通过项反查 / 人工项预审（共用 review_findings）
    if "人审辅助助手" in sys_txt:
        cids = re.findall(r"###\s*\[\d+\]\s*([A-Za-z0-9]+-\d+)", usr)
        return {"items": [{"cid": c, "suggested_status": "需人工确认", "confidence": 0.5,
                           "quote": "", "reason": "mock 环境：请人工确认"} for c in dict.fromkeys(cids)]}
    if "反查助手" in sys_txt:
        return {"items": _items_for_review(usr)}
    if "复核专家" in sys_txt:
        return {"items": _items_for_review(usr)}

    # 1.5) LLM 通读合同内容选包（classify.llm_select_packs）
    if "合同内容选包助手" in sys_txt:
        content = ""
        m = re.search(r"【合同内容】[^\n]*\n(.+?)(?:\n\n|\Z)", usr, flags=re.S)
        if m:
            content = m.group(1)
        else:
            m2 = re.search(r"【分段通读结果】[^\n]*\n(.+?)(?:\n\n|\Z)", usr, flags=re.S)
            content = m2.group(1) if m2 else usr
        quote = ""
        for ln in content.splitlines():
            t2 = ln.strip()
            if len(t2) >= 4 and not t2.startswith("[第"):
                q = re.sub(r"^(?:\d+[.、．]\s*)?", "", t2)
                if len(q) >= 4:
                    quote = q[:80]
                    break
        if not quote and m2:
            mq = re.search(r"引文：([^；\n]+)", content)
            if mq and len(mq.group(1).strip()) >= 4:
                quote = mq.group(1).strip()[:80]
        if not quote:
            quote = _first_line(content, 80) or "合同"
        domain, packs = "保险", []
        if "信用卡" in content:
            domain, packs = "银行", ["bank_creditcard"]
        elif any(k in content for k in ("借记卡", "开户及综合服务", "账户管理协议")):
            domain, packs = "银行", []
        elif any(k in content for k in ("借款合同", "贷款合同", "借款金额", "贷款人", "借款人")):
            domain, packs = "银行", ["bank_loan"]
        elif any(k in content for k in ("重大疾病保险", "重大疾病保险条款")):
            domain, packs = "保险", ["critical_illness"]
        elif any(k in content for k in ("医疗保险", "百万医疗", "医疗费用保险")):
            domain, packs = "保险", ["medical"]
        elif any(k in content for k in ("意外伤害保险", "意外险")):
            domain, packs = "保险", ["accident"]
        elif any(k in content for k in ("终身寿险", "定期寿险", "人寿保险")):
            domain, packs = "保险", ["life"]
        elif "机动车辆" in content or "车险" in content:
            domain, packs = "保险", ["auto"]
        elif "年金" in content:
            domain, packs = "保险", ["annuity"]
        return {"gate": "合同", "domain": domain, "packs": packs, "skip_checkpoints": [],
                "reason": "mock 环境：通读合同内容后选包", "evidence": quote}

    # 2) 类型识别 / 要点包选择
    if "合同类型识别助手" in sys_txt:
        m = re.search(r"\n-\s*([A-Za-z0-9_]+)｜", usr)
        zone = _section(usr, "【名称区文本】")
        quote = _first_line(zone)
        cand = m.group(1) if m else ""
        dom = "保险"
        if any(k in zone for k in ("银行", "贷款", "借款", "信用卡")):
            dom = "银行"
        return {"domain": dom, "primary": cand, "additional": [], "reason": "mock 环境",
                "evidence": quote}
    if "要点包选择助手" in sys_txt:
        zone = _section(usr, "【名称区（合同开头）】") or _section(usr, "【正文摘录】")
        quote = _first_line(zone) or _first_line(_section(usr, "【正文摘录】"))
        return {"gate": "合同", "domain": "保险", "packs": [], "skip_checkpoints": [],
                "reason": "mock 环境", "evidence": quote}

    # 2.5) 审查要点提炼（模型能力：从法规/监管原文提炼要点草案）
    if "提炼成可机器审查" in sys_txt or "审查要点提炼" in sys_txt:
        src = _section(usr, "【待提炼原文】")
        quote = _first_line(src, 80)
        m = re.search(r"-\s*([A-Z0-9][A-Z0-9-]+)｜", usr)
        basis = [m.group(1)] if m else []
        return {"checkpoints": [{
            "title": "mock 提炼：核对条款是否落实监管原文要求",
            "level": "中", "category": "条款效力", "method": "llm",
            "params": {"ask": "逐条核对条款是否满足给定原文的合规要求，并引用原文。",
                       "retrieve": ["合规", "要求", "说明", "告知"]},
            "requirement": quote or "按监管原文要求约定并履行说明义务。",
            "suggestion": "按监管原文修改条款表述，并在投保/签约环节留存说明记录。",
            "basis": basis, "applies_to": ["通用"],
            "evidence": [quote] if quote else [],
            "rationale": "mock 环境：提炼要点草案",
        }]}

    # 3) 语义判定
    if "条款合规审查专家" in sys_txt:
        quote = _first_line(_section(usr, "【条款原文】"))
        return {"verdict": "需人工确认", "reason": "mock 环境：需人工复核",
                "evidence": [quote] if quote else [], "suggestion": "请人工核对原文"}
    if "条款检索助手" in sys_txt:
        quote = _first_line(_section(usr, "【候选条款原文】"))
        return {"quotes": [quote] if quote else []}
    if "条款核查助手" in sys_txt:
        quote = _first_line(_section(usr, "【条款原文】"))
        return {"exists": None, "value": None, "quote": quote, "reason": "mock 环境：需人工复核"}
    if "销售行为合规审查专家" in sys_txt:
        ctx = _section(usr, "【条款原文】")
        quote = _first_line(ctx)
        claims = re.findall(r"^\s*\d+\.\s*(.+)$", _section(usr, "【业务员主张】"), flags=re.M)
        items = []
        for c in claims:
            items.append({"claim": c.strip(), "category": "D_条款未提及",
                          "quote": "", "page_hint": "", "risk": "提示",
                          "advice": "mock 环境"})
        if not items:
            items = [{"claim": "mock", "category": "D_条款未提及", "quote": quote,
                      "page_hint": "", "risk": "提示", "advice": "mock 环境"}]
        return {"items": items}

    # 4) 通用最小对话
    return {"ok": True, "note": "mock"}


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.requests = 0
            self.by_task: Dict[str, int] = {}
            self.last: Dict[str, Any] = {}
            self.faults: Dict[str, Any] = dict(_DEFAULT_FAULTS)
            self.max_prompt_chars = 0
            self.max_prompt_chars_task = ""
            self.max_user_chars = 0
            self.prompt_chars_by_task: Dict[str, int] = {}


class _Handler(BaseHTTPRequestHandler):
    server_version = "IA-MockOpenAI/1.0"

    def log_message(self, fmt, *args):  # 静默日志（避免污染自测输出）
        pass

    @property
    def state(self) -> MockState:
        return self.server.state  # type: ignore[attr-defined]

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except Exception:
            pass

    def _read_json(self) -> Dict[str, Any]:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n > 0 else b"{}"
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/__stats":
            data = self.state.stats()
            self._send_json(200, data)
            return
        self._send_json(404, {"error": {"message": "not found", "type": "invalid_request_error"}})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/__reset":
            self.state.reset()
            self._send_json(200, {"ok": True})
            return
        if path == "/__config":
            body = self._read_json()
            with self.state.lock:
                for k, v in body.items():
                    if k in _DEFAULT_FAULTS:
                        self.state.faults[k] = v
                cur = dict(self.state.faults)
            self._send_json(200, {"ok": True, "faults": cur})
            return
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_json(404, {"error": {"message": "not found", "type": "invalid_request_error"}})
            return

        body = self._read_json()
        messages = body.get("messages") if isinstance(body.get("messages"), list) else []
        system = ""
        user = ""
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            content = m.get("content")
            if isinstance(content, list):
                content = "".join(str(x.get("text") or "") if isinstance(x, dict) else str(x) for x in content)
            if role == "system":
                system += str(content or "")
            elif role == "user":
                user += str(content or "")

        if "条款识别逐行标注助手" in system:
            task = "clause_line"
        elif "人审辅助" in system:
            task = "advice"
        elif "反查助手" in system:
            task = "recheck_pass"
        elif "复核专家" in system:
            task = "review"
        elif "合同类型识别助手" in system:
            task = "classify"
        elif "合同内容选包助手" in system:
            task = "llm_select"
        elif "要点包选择助手" in system:
            task = "route"
        elif "条款合规审查专家" in system:
            task = "judge"
        elif "条款检索助手" in system:
            task = "anchor"
        elif "条款核查助手" in system:
            task = "recheck"
        elif "销售行为合规审查专家" in system:
            task = "claims"
        else:
            task = "chat"

        prompt_chars = len(system) + len(user)
        with self.state.lock:
            self.state.requests += 1
            self.state.by_task[task] = self.state.by_task.get(task, 0) + 1
            if prompt_chars > self.state.max_prompt_chars:
                self.state.max_prompt_chars = prompt_chars
                self.state.max_prompt_chars_task = task
            if len(user) > self.state.max_user_chars:
                self.state.max_user_chars = len(user)
            prev = int(self.state.prompt_chars_by_task.get(task) or 0)
            if prompt_chars > prev:
                self.state.prompt_chars_by_task[task] = prompt_chars
            self.state.last = {
                "task": task,
                "model": body.get("model"),
                "response_format": "response_format" in body,
                "max_tokens": body.get("max_tokens", body.get("max_completion_tokens")),
                "has_messages": bool(messages),
            }
            faults = dict(self.state.faults)

        delay = faults.get("delay_ms") or 0
        if isinstance(delay, (int, float)) and delay > 0:
            time.sleep(min(float(delay) / 1000.0, 10.0))

        # 注入 HTTP 故障
        with self.state.lock:
            fail_next = int(self.state.faults.get("fail_next") or 0)
            if fail_next > 0:
                self.state.faults["fail_next"] = fail_next - 1
                status = int(self.state.faults.get("status") or 500)
        if fail_next > 0:
            msg = f"mock injected HTTP {status} failure"
            if status == 400:
                msg = "response_format is not supported by this mock provider"
            self._send_json(status, {"error": {"message": msg, "type": "mock_error"}})
            return

        # 不支持 response_format 的 provider 模拟
        if faults.get("reject_json_mode") and "response_format" in body:
            self._send_json(400, {"error": {
                "message": "response_format is not supported by this mock provider",
                "type": "invalid_request_error",
            }})
            return

        # 非法 JSON / 截断注入
        invalid = bool(faults.get("invalid_json"))
        trunc = bool(faults.get("truncate"))
        with self.state.lock:
            n_inv = int(self.state.faults.get("invalid_json_next") or 0)
            if n_inv > 0:
                self.state.faults["invalid_json_next"] = n_inv - 1
                invalid = True
            n_tr = int(self.state.faults.get("truncate_next") or 0)
            if n_tr > 0:
                self.state.faults["truncate_next"] = n_tr - 1
                trunc = True

        if invalid:
            content = "这不是合法 JSON {oops"
            finish = "stop"
        elif trunc:
            content = '{"partial": "truncated'
            finish = "length"
        else:
            payload_obj = build_mock_response(system, user)
            bad_q = bool(faults.get("bad_quote"))
            with self.state.lock:
                n_bq = int(self.state.faults.get("bad_quote_next") or 0)
                if n_bq > 0:
                    self.state.faults["bad_quote_next"] = n_bq - 1
                    bad_q = True
            if bad_q and isinstance(payload_obj, dict) and isinstance(payload_obj.get("evidence"), list):
                payload_obj["evidence"] = ["这句话并不存在于条款原文中（mock 编造引文）"]
            content = json.dumps(payload_obj, ensure_ascii=False)
            finish = "stop"

        self._send_json(200, {
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "model": body.get("model") or "mock-model",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish,
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        })


class MockServerHandle:
    def __init__(self, httpd: ThreadingHTTPServer):
        self.httpd = httpd
        self.port = int(httpd.server_address[1])
        self.host = str(httpd.server_address[0])
        self.base_url = f"http://{self.host}:{self.port}/v1"
        self.thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                       name="ia-mock-openai", daemon=True)

    def start(self) -> "MockServerHandle":
        self.thread.start()
        return self

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        try:
            self.thread.join(timeout=2)
        except Exception:
            pass

    def stats(self) -> Dict[str, Any]:
        return self.httpd.state.stats()  # type: ignore[attr-defined]

    def set_faults(self, **faults: Any) -> None:
        self.httpd.state.set_faults(**faults)  # type: ignore[attr-defined]

    def reset(self) -> None:
        self.httpd.state.reset()  # type: ignore[attr-defined]


def _state_stats(self: MockState) -> Dict[str, Any]:
    with self.lock:
        return {"requests": self.requests, "by_task": dict(self.by_task),
                "last": dict(self.last), "faults": dict(self.faults),
                "max_prompt_chars": self.max_prompt_chars,
                "max_prompt_chars_task": self.max_prompt_chars_task,
                "max_user_chars": self.max_user_chars,
                "prompt_chars_by_task": dict(self.prompt_chars_by_task)}


def _state_set_faults(self: MockState, **faults: Any) -> None:
    with self.lock:
        for k, v in faults.items():
            if k in _DEFAULT_FAULTS:
                self.faults[k] = v


MockState.stats = _state_stats  # type: ignore[attr-defined]
MockState.set_faults = _state_set_faults  # type: ignore[attr-defined]


def start_mock_server(port: int = 0) -> MockServerHandle:
    """启动仅本机可达的 mock server（port=0 自动选空闲端口），返回可 stop() 的句柄。"""
    httpd = ThreadingHTTPServer(("127.0.0.1", int(port)), _Handler)
    httpd.daemon_threads = True
    httpd.state = MockState()  # type: ignore[attr-defined]
    return MockServerHandle(httpd).start()


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenAI 兼容 mock server（仅 127.0.0.1）")
    ap.add_argument("--port", type=int, default=18080)
    args = ap.parse_args()
    httpd = ThreadingHTTPServer(("127.0.0.1", int(args.port)), _Handler)
    httpd.daemon_threads = True
    httpd.state = MockState()  # type: ignore[attr-defined]
    print(f"[mock] listening on http://127.0.0.1:{httpd.server_address[1]}/v1", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
