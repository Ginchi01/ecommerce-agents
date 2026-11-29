# -*- coding: utf-8 -*-
"""P1-7 内存 trace 收集器离线测试：链路同号、span 耗时与成败标记、重置隔离。"""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import logging_utils  # noqa: E402
import tracing  # noqa: E402


def test_trace_id_matches_request_id():
    tid = tracing.start_trace()
    assert tid == logging_utils.get_request_id()
    assert tracing.current_trace()["trace_id"] == tid


def test_spans_record_name_duration_and_attrs():
    tracing.start_trace()
    with tracing.span("llm_tool", step=1):
        pass
    with tracing.span("tool", tool="list_orders"):
        pass
    trace = tracing.current_trace()
    assert [s["name"] for s in trace["spans"]] == ["llm_tool", "tool"]
    assert trace["spans"][1]["tool"] == "list_orders"
    assert all(s["ok"] for s in trace["spans"])
    assert all(s["duration_ms"] >= 0 for s in trace["spans"])


def test_span_marks_error_on_exception():
    tracing.start_trace()
    try:
        with tracing.span("tool"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert tracing.current_trace()["spans"][0]["ok"] is False


def test_fresh_trace_resets_spans():
    tracing.start_trace()
    with tracing.span("a"):
        pass
    tracing.start_trace()
    assert tracing.current_trace()["spans"] == []


def test_recent_traces_store_once_and_limit():
    """环形缓存：同一 trace 只存一次；recent_traces 支持限量返回。"""
    tracing._RECENT.clear()
    tracing._STORED.clear()
    tracing.start_trace()
    tracing.store_current()
    tracing.store_current()  # 重复收口不重复入缓存
    assert len(tracing.recent_traces()) == 1
    for _ in range(3):
        tracing.start_trace()
        tracing.store_current()
    assert len(tracing.recent_traces(limit=2)) == 2
