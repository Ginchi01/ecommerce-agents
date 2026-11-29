# -*- coding: utf-8 -*-
"""L5-3 复杂度路由与预算配额离线测试。"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
import db  # noqa: E402
import routing  # noqa: E402


@pytest.mark.parametrize("question,intent,expected", [
    ("你好", "greeting", "light"),
    ("保修多长时间", "policy", "light"),
    ("我想退货", "refund_exchange", "heavy"),
    ("我要投诉你们", "complaint", "heavy"),
    ("JD20261112002 到哪了", None, "heavy"),
    ("这个问题我想先查下订单然后再看看能不能退另外运费怎么算", None, "heavy"),
])
def test_classify_tier(question, intent, expected):
    assert routing.classify_tier(question, intent) == expected


def test_model_falls_back_when_unconfigured(monkeypatch):
    monkeypatch.setattr(config, "LLM_MODEL_LIGHT", None)
    monkeypatch.setattr(config, "LLM_MODEL_HEAVY", None)
    assert routing.model_for_tier("light") is None
    assert routing.model_for_tier("heavy") is None


def test_budget_unlimited_by_default(monkeypatch):
    monkeypatch.setattr(config, "DAILY_TOKEN_BUDGET", 0)
    assert routing.budget_allowed(999) is True


def test_budget_blocks_after_exhaustion(monkeypatch):
    monkeypatch.setattr(config, "DAILY_TOKEN_BUDGET", 100)
    db.add_usage(998, 90, 20)  # 合计 110，超限
    assert routing.budget_allowed(998) is False


def test_charge_records_usage():
    db.add_usage(997, 10, 5)
    used = db.get_budget(997)
    assert used["prompt_tokens"] == 10
    assert used["completion_tokens"] == 5
