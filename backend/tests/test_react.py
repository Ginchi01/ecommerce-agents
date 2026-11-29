# -*- coding: utf-8 -*-
"""ReAct 层的离线测试：mock LLM，不依赖真实模型。

覆盖：正常工具→回答、空 content 有工具结果兜底、LLM 一步未走成返回 None、
工具异常被兜底不中断、政策问题规则补调 policy_search。
"""
import json

import pytest

import agent_react
import db
import seed


class FakeClient:
    """替换 llm.CLIENT：按顺序吐出预设的响应。"""
    enabled = True

    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = 0
        self.last_usage = (0, 0)
        self.last_messages = []

    def chat_with_tools(self, messages, tools, **kwargs):
        self.calls += 1
        self.last_messages = messages
        return self.seq.pop(0) if self.seq else None


def msg(content="", tools=None):
    return {"content": content, "tool_calls": tools or []}


def call(name, args=None):
    return [{"id": f"call_{name}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args or {})}}]


@pytest.fixture()
def buyer(tmp_path, monkeypatch):
    db.DB_PATH = tmp_path / "t.db"
    db.init_db()
    seed.init_seed()
    db.create_conversation("conv1", 1, "cs", "t")
    return db.get_account_by_username("buyer")


def use(monkeypatch, seq):
    fake = FakeClient(seq)
    monkeypatch.setattr(agent_react.llm, "CLIENT", fake)
    return fake


def test_tool_then_answer(buyer, monkeypatch):
    """正常路径：调工具 → 回填 → 给最终回答。"""
    use(monkeypatch, [msg(tools=call("list_orders")), msg("你有 5 笔订单。")])
    r = agent_react.handle("conv1", buyer, "我的订单有哪些")
    assert r and r["intent"] == "react"
    assert [t["tool"] for t in r["tool_calls"]] == ["list_orders"]


def test_empty_content_falls_back(buyer, monkeypatch):
    """冷启动实测问题：第二轮 content 为空时，有工具结果就不能放弃接管。"""
    use(monkeypatch, [msg(tools=call("list_orders")), msg("")])
    r = agent_react.handle("conv1", buyer, "我的订单有哪些")
    assert r is not None, "有工具结果时应兜底而不是返回 None"
    assert r["intent"] == "react" and r["reply"]


def test_llm_down_returns_none(buyer, monkeypatch):
    """LLM 一步未走成就交回规则引擎。"""
    use(monkeypatch, [None])
    assert agent_react.handle("conv1", buyer, "我的订单有哪些") is None


def test_tool_exception_is_contained(buyer, monkeypatch):
    """工具抛异常：错误回填给模型，循环不中断。"""
    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(agent_react.tools_cs, "list_my_orders", boom)
    use(monkeypatch, [msg(tools=call("list_orders")), msg("查询失败，请稍后再试。")])
    r = agent_react.handle("conv1", buyer, "我的订单有哪些")
    assert r and r["intent"] == "react"


def test_policy_hint(buyer, monkeypatch):
    """政策类问题模型不调工具时，代码应补调 policy_search 并留痕。"""
    use(monkeypatch, [msg(""), msg("退货运费由买家承担。")])
    r = agent_react.handle("conv1", buyer, "退货运费谁承担")
    assert r is not None
    assert any(t["tool"] == "policy_search" for t in r["tool_calls"])
    assert any(s.get("hint") for s in r["steps"])


def test_multi_turn_uses_history(buyer, monkeypatch):
    """P0-2：有历史时第二轮不应重查订单列表，且历史问答与订单槽位被注入上下文。"""
    fake = use(monkeypatch, [
        msg(tools=call("policy_search", {"query": "退货"})),
        msg("已为您查询退货政策。"),
    ])
    # 模拟编排层已落库的上一轮问答与已定位订单号
    db.add_message("conv1", "user", "我的订单有哪些")
    db.add_message("conv1", "assistant", "你有 5 笔订单。")
    state = db.get_session_state("conv1")
    state["order_no"] = "JD20261112002"
    db.save_session_state("conv1", state)

    r = agent_react.handle("conv1", buyer, "那这单能退吗")
    assert r is not None
    tools = [t["tool"] for t in (r.get("tool_calls") or [])]
    assert "list_orders" not in tools, "有历史时不应重查订单列表"
    # 历史问答与订单槽位确实进了发给模型的上下文
    sent = fake.last_messages
    assert any(m["role"] == "user" and m["content"] == "我的订单有哪些" for m in sent)
    assert any(m["role"] == "assistant" and "5 笔订单" in m["content"] for m in sent)
    assert any("JD20261112002" in m["content"] for m in sent)


def test_same_tool_capped(buyer, monkeypatch):
    """P1-4：同一工具本次对话被请求 3 次，第三次应被代码上限拦下，不再真调。"""
    use(monkeypatch, [
        msg(tools=call("policy_search", {"query": "a"})),
        msg(tools=call("policy_search", {"query": "b"})),
        msg(tools=call("policy_search", {"query": "c"})),  # 达上限，应被拦
        msg("根据政策，7 天内可退。"),
    ])
    r = agent_react.handle("conv1", buyer, "退货运费谁承担")
    assert r is not None
    real = [t for t in r["tool_calls"] if t["tool"] == "policy_search"]
    assert len(real) <= 2  # 真实执行不超过上限
    assert any(s.get("capped") for s in r["steps"])  # 第三次被代码上限拦下并留痕
