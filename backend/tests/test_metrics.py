# -*- coding: utf-8 -*-
"""指标模块离线测试：会话级成本 / 延迟聚合口径。"""
import metrics


def test_conversation_avg():
    # 白盒重置会话累计，避免受其他测试进程内计数影响
    metrics._CONV.update({"count": 0, "steps": 0, "tokens": 0, "elapsed_ms": 0.0})

    metrics.record_conversation(steps=2, prompt_tokens=100, completion_tokens=50, elapsed_ms=300)
    metrics.record_conversation(steps=4, prompt_tokens=200, completion_tokens=100, elapsed_ms=500)

    avg = metrics.snapshot()["conversation_avg"]
    assert avg["conversations"] == 2
    assert avg["avg_steps"] == 3.0
    assert avg["avg_tokens"] == 225.0  # (150 + 300) / 2
    assert avg["avg_elapsed_ms"] == 400.0
