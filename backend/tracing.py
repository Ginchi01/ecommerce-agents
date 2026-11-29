# -*- coding: utf-8 -*-
"""轻量内存 trace（P1-7）：串联一次请求内的 LLM 调用与工具调用耗时。

不引入 OpenTelemetry；用 contextvars 隔离并发请求，spans 存进程内内存，
随响应返回前端 / 评测收口。trace_id 复用 request_id，保证结构化日志与链路同号。
原型边界：进程内计数，生产应换 trace 服务（OTLP / Jaeger / 云厂商 APM）。
"""
import contextvars
import time
from collections import deque

import logging_utils

_spans_ctx: contextvars.ContextVar[list] = contextvars.ContextVar("trace_spans", default=[])
_trace_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")
_started_ctx: contextvars.ContextVar[float] = contextvars.ContextVar("trace_start", default=0.0)

# 最近 50 条请求的内存环形缓存：进程内兜底，重启即清；便于事后回看慢请求链路
_RECENT: deque = deque(maxlen=50)
_STORED: set[str] = set()


def start_trace() -> str:
    """开启一次新 trace；复用 request_id 作为 trace_id。"""
    tid = logging_utils.new_request_id()
    _trace_id_ctx.set(tid)
    _spans_ctx.set([])
    _started_ctx.set(time.time())
    return tid


def current_trace() -> dict:
    """汇总当前链路：trace_id、总耗时与各 span（LLM / 工具调用）。"""
    started = _started_ctx.get()
    return {
        "trace_id": _trace_id_ctx.get(),
        "elapsed_ms": round((time.time() - started) * 1000, 1) if started else 0,
        "spans": list(_spans_ctx.get()),
    }


def store_current() -> None:
    """请求收口时把当前 trace 存一份到环形缓存；同一 trace_id 只存一次。"""
    t = current_trace()
    rid = t.get("trace_id")
    if rid and rid not in _STORED:
        _RECENT.append(t)
        _STORED.add(rid)


def recent_traces(limit: int = 20) -> list[dict]:
    """返回最近记录的若干条 trace（新的在后）。"""
    return list(_RECENT)[-limit:]


class span:
    """上下文管理器：记录一个 LLM 调用或工具调用的耗时与属性。"""

    def __init__(self, name: str, **attrs):
        self.name = name
        self.attrs = attrs
        self.span: dict = {}

    def __enter__(self):
        self._t0 = time.time()
        return self

    def __exit__(self, exc_type, exc, tb):
        spans = _spans_ctx.get()
        self.span = {
            "name": self.name,
            "duration_ms": round((time.time() - self._t0) * 1000, 1),
            "ok": exc_type is None,
            **self.attrs,
        }
        spans.append(self.span)
        _spans_ctx.set(spans)
        return False
