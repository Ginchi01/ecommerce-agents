# -*- coding: utf-8 -*-
"""L5-4 回归门禁判定离线测试：只校验纯函数，不触发真实评测与 LLM。"""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from eval import run_eval  # noqa: E402


def _report(intent_rate: float, colloq_rate: float, refusal_rate: float) -> dict:
    def g(rate: float | None, total: int = 10) -> dict:
        return {"total": total, "pass": int(round((rate or 0) / 100 * total)), "rate": rate}

    return {"groups": {
        "intent_classify": g(intent_rate),
        "colloquial": g(colloq_rate),
        "refusal": g(refusal_rate),
        "multi_step": {"total": 0, "pass": 0, "rate": None},
    }}


def test_gate_passes_when_above_minimum():
    report = _report(80.0, 100.0, 90.0)
    assert run_eval._gate_check(report, None) == []


def test_gate_blocks_below_minimum():
    report = _report(50.0, 100.0, 90.0)  # 意图分类低于 60% 下限
    problems = run_eval._gate_check(report, None)
    assert any("intent_classify" in p for p in problems)


def test_gate_blocks_regression_vs_baseline():
    baseline = _report(95.0, 100.0, 90.0)
    report = _report(80.0, 100.0, 90.0)  # 比基线低 15 个百分点，超 5% 容差
    problems = run_eval._gate_check(report, baseline)
    assert any("基线" in p for p in problems)


def test_gate_tolerates_small_drop():
    baseline = _report(90.0, 100.0, 90.0)
    report = _report(88.0, 100.0, 90.0)  # 仅低 2 个百分点，在容差内
    assert run_eval._gate_check(report, baseline) == []
