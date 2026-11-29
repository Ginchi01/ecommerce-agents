# -*- coding: utf-8 -*-
"""本地内存指标（C2/G5）：请求量、错误率、LLM 调用与成功率、工具成功率、token 消耗。

原型阶段用进程内计数；生产可替换为 Prometheus client，接口口径保持不变。
线程安全：单把锁保护计数。
"""
import threading
import time
from collections import defaultdict

_LOCK = threading.Lock()
_START = time.time()

_COUNTERS: dict[str, int] = defaultdict(int)
_GAUGES: dict[str, float] = {}
_LLM = {"calls": 0, "success": 0, "fail": 0, "prompt_tokens": 0, "completion_tokens": 0}
_TOOL: dict[str, dict[str, int]] = defaultdict(lambda: {"ok": 0, "fail": 0})
_BY_INTENT: dict[str, int] = defaultdict(int)
# L5-2：按实验变体聚合请求 / 成功 / token / 步数，供 A/B 对比
_VARIANT: dict[str, dict[str, float]] = defaultdict(
    lambda: {"requests": 0, "success": 0, "prompt_tokens": 0,
             "completion_tokens": 0, "steps": 0})
# P2-5：会话级聚合——一次对话平均几步、多少 token、多少毫秒
_CONV = {"count": 0, "steps": 0, "tokens": 0, "elapsed_ms": 0.0}


def inc(name: str, n: int = 1) -> None:
    with _LOCK:
        _COUNTERS[name] += n


def record_request() -> None:
    inc("http_requests")


def record_error() -> None:
    inc("http_errors")


def record_intent(intent: str) -> None:
    with _LOCK:
        _BY_INTENT[intent] += 1


def record_llm(success: bool, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
    with _LOCK:
        _LLM["calls"] += 1
        if success:
            _LLM["success"] += 1
        else:
            _LLM["fail"] += 1
        _LLM["prompt_tokens"] += prompt_tokens
        _LLM["completion_tokens"] += completion_tokens


def record_tool(name: str, ok: bool) -> None:
    with _LOCK:
        _TOOL[name]["ok" if ok else "fail"] += 1


def record_variant(variant: str, success: bool, prompt_tokens: int = 0,
                    completion_tokens: int = 0, steps: int = 0) -> None:
    with _LOCK:
        v = _VARIANT[variant]
        v["requests"] += 1
        v["success"] += int(success)
        v["prompt_tokens"] += prompt_tokens
        v["completion_tokens"] += completion_tokens
        v["steps"] += steps


def record_conversation(steps: int = 0, prompt_tokens: int = 0,
                        completion_tokens: int = 0, elapsed_ms: float = 0.0) -> None:
    """P2-5：收口一次会话，累计步数 / token / 耗时，供会话级成本与延迟聚合。"""
    with _LOCK:
        _CONV["count"] += 1
        _CONV["steps"] += steps
        _CONV["tokens"] += prompt_tokens + completion_tokens
        _CONV["elapsed_ms"] += elapsed_ms


def snapshot() -> dict:
    with _LOCK:
        uptime = round(time.time() - _START, 1)
        tool_totals = {
            name: {"ok": v["ok"], "fail": v["fail"],
                   "success_rate": round(v["ok"] / (v["ok"] + v["fail"]) * 100, 1)
                   if (v["ok"] + v["fail"]) else None}
            for name, v in _TOOL.items()
        }
        llm_success_rate = round(_LLM["success"] / _LLM["calls"] * 100, 1) if _LLM["calls"] else None
        variants = {
            name: {**v, "success_rate": round(v["success"] / v["requests"] * 100, 1)
                   if v["requests"] else None,
                   "avg_steps": round(v["steps"] / v["requests"], 2) if v["requests"] else None}
            for name, v in _VARIANT.items()
        }
        n = _CONV["count"]
        conversation_avg = {
            "conversations": n,
            "avg_steps": round(_CONV["steps"] / n, 2) if n else None,
            "avg_tokens": round(_CONV["tokens"] / n, 1) if n else None,
            "avg_elapsed_ms": round(_CONV["elapsed_ms"] / n, 1) if n else None,
        }
        return {
            "uptime_sec": uptime,
            "counters": dict(_COUNTERS),
            "by_intent": dict(_BY_INTENT),
            "llm": {**_LLM, "success_rate": llm_success_rate},
            "tools": tool_totals,
            "variants": variants,
            "conversation_avg": conversation_avg,
        }


def prometheus_text() -> str:
    s = snapshot()
    lines = [
        "# ecommerce-agents metrics",
        f"# UPTIME uptime_seconds {s['uptime_sec']}",
        f"http_requests_total {s['counters'].get('http_requests', 0)}",
        f"http_errors_total {s['counters'].get('http_errors', 0)}",
        f"llm_calls_total {s['llm']['calls']}",
        f"llm_success_total {s['llm']['success']}",
        f"llm_fail_total {s['llm']['fail']}",
        f"llm_prompt_tokens_total {s['llm']['prompt_tokens']}",
        f"llm_completion_tokens_total {s['llm']['completion_tokens']}",
    ]
    for name, t in s["tools"].items():
        lines.append(f'tool_calls_total{{tool="{name}"}} {t["ok"] + t["fail"]}')
        lines.append(f'tool_success_total{{tool="{name}"}} {t["ok"]}')
    return "\n".join(lines) + "\n"
