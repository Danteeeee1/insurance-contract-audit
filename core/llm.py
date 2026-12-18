"""DeepSeek 大模型客户端（可选能力）。

设计原则：
1. 规则引擎优先。数值型、关键词型判断不经过模型，离线可用、结果可复现。
2. 模型只做"语义判断"与"措辞"，且必须返回结构化 JSON；
3. 模型不得自行引用法条 —— 依据由要点包固定注入，避免条号编造。
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

import requests

DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class LLMClient:
    def __init__(
        self,
        api_key: str = "",
        base_url: str = DEFAULT_BASE,
        model: str = DEFAULT_MODEL,
        timeout: int = 90,
    ):
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or DEFAULT_BASE).rstrip("/")
        self.model = model or DEFAULT_MODEL
        self.timeout = timeout
        self.last_error: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _chat(self, system: str, user: str, json_mode: bool = True,
              timeout: Optional[float] = None) -> Optional[str]:
        if not self.enabled:
            self.last_error = "未配置 API Key"
            return None
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.1,
            "max_tokens": 2000,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout or self.timeout,
            )
            if resp.status_code != 200:
                self.last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                return None
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    @staticmethod
    def _parse_json(text: Optional[str]):
        if not text:
            return None
        text = text.strip()
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
        try:
            return json.loads(text)
        except Exception:
            pass
        m = re.search(r"\{[\s\S]*\}|\[[\s\S]*\]", text)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return None
        return None

    # ------------------------------------------------------------------
    def classify_contract(self, system: str, user: str) -> Optional[Dict]:
        """低置信合同类型复核（core.classify.llm_refine 调用；单次、8 秒超时）。"""
        return self._parse_json(self._chat(system, user, json_mode=True, timeout=8))

    def judge(self, checkpoint: dict, context: str, doc_name: str) -> Optional[Dict]:
        """对单个要点做语义判定。返回 {verdict, reason, evidence:[原文片段], suggestion}"""
        ask = (checkpoint.get("params") or {}).get("ask") or checkpoint.get("requirement", "")
        basis_txt = "\n".join(
            f"- {b['citation']}：{re.sub(chr(10), ' ', b['text'])[:300]}"
            for b in checkpoint.get("_basis", [])
        )
        system = (
            "你是人身险/财产险条款合规审查专家。你的任务是对照给定的审查要点，判断合同条款是否合规。\n"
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
        return self._parse_json(self._chat(system, user))

    def find_anchor(self, checkpoint: dict, context: str, doc_name: str) -> Optional[Dict]:
        """规则类/语义类要点没有可定位锚点时，让模型在候选条款中挑出最相关的原文。"""
        system = (
            "你是保险条款检索助手。给定审查要点与【候选条款原文】，请找出与该要点最相关的 1–3 句原文。\n"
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
        return self._parse_json(self._chat(system, user))

    def recheck(self, checkpoint: dict, context: str, doc_name: str,
                missing_desc: str = "", want_value: bool = False) -> Optional[Dict]:
        """规则引擎未检出时，让模型核对条款是否以其他表述约定了该事项。

        返回 {exists: true/false|null, value: number|null, quote: "逐字原文", reason: "..."}。
        value 只允许 model 给出纯数字，系统会用正则回验 quote 中确实出现该数字，防止编造。
        """
        system = (
            "你是保险条款核查助手。规则引擎未能在条款中识别到某个审查要点，请你核对【条款原文】：\n"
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
        return self._parse_json(self._chat(system, user))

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
        return self._parse_json(self._chat(system, user, json_mode=True))
