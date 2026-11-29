# -*- coding: utf-8 -*-
"""LLM 客户端：OpenAI 兼容接口。

能力：
    chat()              —— 普通对话（生成回答 / 规则层润色）
    chat_with_tools()   —— 带 function calling 的对话（Agent 决策）

容错（B5/G4）：
    · 分级超时：普通对话与工具调度分别配置超时
    · 一次重试：偶发网络抖动重试 1 次
    · 熔断器：连续失败达阈值后开路冷却期，期间直接回退规则引擎，不再打满超时
    · token 消耗与成功失败计入 metrics（G5）

未配置时 enabled 为 False，调用方应退回规则引擎。
"""
import json
import os
import time
import urllib.request

import config
import logging_utils
import metrics
from dotenv import load_dotenv

load_dotenv()


class CircuitBreaker:
    """简单熔断器：连续失败 N 次后开路冷却，避免对不健康后端反复超时。"""

    def __init__(self, fail_threshold: int, cooldown_sec: int):
        self.fail_threshold = fail_threshold
        self.cooldown_sec = cooldown_sec
        self._fails = 0
        self._open_until = 0.0

    def allow(self) -> bool:
        return time.time() >= self._open_until

    def record(self, ok: bool) -> None:
        if ok:
            self._fails = 0
            self._open_until = 0.0
        else:
            self._fails += 1
            if self._fails >= self.fail_threshold:
                self._open_until = time.time() + self.cooldown_sec
                logging_utils.warn("llm_circuit_open", fails=self._fails,
                                   cooldown=self.cooldown_sec)

    def state(self) -> str:
        if time.time() < self._open_until:
            return "open"
        return "closed"


class LLMClient:
    def __init__(self):
        self.base_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
        self.api_key = os.getenv("LLM_API_KEY", "").strip()
        self.model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip()
        self.breaker = CircuitBreaker(config.LLM_CIRCUIT_FAILS, config.LLM_CIRCUIT_COOLDOWN_SEC)
        self.last_usage: tuple[int, int] = (0, 0)

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.api_key)

    # ---------- 内部请求（带一次重试）----------
    def _post(self, payload: dict, timeout: int) -> dict:
        last_exc: Exception | None = None
        for attempt in range(config.LLM_MAX_RETRIES + 1):
            if not self.breaker.allow():
                raise RuntimeError("LLM 熔断器开路中")
            req = urllib.request.Request(
                url=f"{self.base_url}/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.breaker.record(True)
                return data
            except Exception as exc:  # 网络/HTTP/解析异常
                last_exc = exc
                self.breaker.record(False)
                logging_utils.warn("llm_request_fail", attempt=attempt + 1, error=str(exc))
                if attempt < config.LLM_MAX_RETRIES:
                    time.sleep(0.5)
        raise last_exc  # type: ignore[misc]

    @staticmethod
    def _usage(data: dict) -> tuple[int, int]:
        usage = data.get("usage") or {}
        return usage.get("prompt_tokens", 0) or 0, usage.get("completion_tokens", 0) or 0

    # ---------- 普通对话 ----------
    def chat(self, system: str, user: str, model: str | None = None,
             timeout: int | None = None) -> str | None:
        if not self.enabled:
            return None
        payload = {
            "model": model or self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.3,
        }
        try:
            data = self._post(payload, timeout=timeout or config.LLM_TIMEOUT_CHAT)
            pt, ct = self._usage(data)
            self.last_usage = (pt, ct)
            metrics.record_llm(True, pt, ct)
            return data["choices"][0]["message"].get("content")
        except Exception as exc:
            metrics.record_llm(False)
            logging_utils.error("llm_chat_fail", error=str(exc))
            return None

    # ---------- function calling ----------
    def chat_with_tools(self, messages: list, tools: list,
                        timeout: int | None = None, model: str | None = None) -> dict | None:
        """返回 assistant message dict（可能含 tool_calls），失败返回 None。"""
        if not self.enabled:
            return None
        payload = {
            "model": model or self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            # 工具调度要求确定性：同一条消息稳定走到同一工具链，温度取 0 降低多轮方差
            "temperature": 0,
        }
        try:
            data = self._post(payload, timeout=timeout or config.LLM_TIMEOUT_TOOLS)
            pt, ct = self._usage(data)
            self.last_usage = (pt, ct)
            metrics.record_llm(True, pt, ct)
            return data["choices"][0]["message"]
        except Exception as exc:
            metrics.record_llm(False)
            logging_utils.error("llm_toolcall_fail", error=str(exc))
            return None


# 全局单例：各 Agent 共用同一个配置与熔断器
CLIENT = LLMClient()
