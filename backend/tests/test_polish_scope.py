# -*- coding: utf-8 -*-
"""润色范围收窄测试：结构化查询直出模板，仅话术类意图才走 LLM 润色。"""
import agent_react
import agent_cs
import db
import llm


def _force_rule_path(monkeypatch):
    """强制 ReAct 不接管，落到规则兜底路径。"""
    monkeypatch.setattr(agent_react, "handle", lambda *a, **k: None)


def test_polish_intents_are_speech_only():
    """只有寒暄 / 投诉 / 兜底话术在润色白名单内。"""
    assert agent_cs.POLISH_INTENTS == {"greeting", "complaint", "chitchat"}
    for intent in ["order_query", "logistics", "policy", "product_query", "refund_exchange"]:
        assert intent not in agent_cs.POLISH_INTENTS


def test_order_query_skips_polish(monkeypatch):
    """订单查询走规则兜底时不触发润色 LLM 调用（避免改写订单号）。"""
    _force_rule_path(monkeypatch)
    calls = []
    monkeypatch.setattr(llm.CLIENT, "chat", lambda *a, **k: calls.append(k) or None)

    buyer = db.get_account_by_username("buyer")
    r = agent_cs.handle("conv-polish-order", buyer, "我的订单有哪些")

    assert r["intent"] == "order_query"
    assert calls == []


def test_policy_query_skips_polish(monkeypatch):
    """政策咨询直出模板，不触发润色（避免编造政策名）。"""
    _force_rule_path(monkeypatch)
    calls = []
    monkeypatch.setattr(llm.CLIENT, "chat", lambda *a, **k: calls.append(k) or None)

    buyer = db.get_account_by_username("buyer")
    r = agent_cs.handle("conv-polish-policy", buyer, "退货运费谁承担")

    assert r["intent"] == "policy"
    assert calls == []
