# -*- coding: utf-8 -*-
"""L5-5 审计日志与租户隔离骨架离线测试。"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import db  # noqa: E402


def test_audit_write_and_readback():
    db.add_audit(1, 1, "message", question="我的订单", intent="order_query",
                 variant="baseline", meta={"agent_type": "cs"})
    records = db.list_audit(limit=10)
    assert records
    last = records[0]
    assert last["action"] == "message"
    assert last["meta"]["agent_type"] == "cs"
    assert last["tenant_id"] == 1


def test_default_tenant_seeded():
    tenants = db.list_tenants()
    assert any(t["id"] == 1 and t["name"] == "default" for t in tenants)


def test_conversations_isolated_between_accounts():
    other_id = db.upsert_account("tester2", "测试二号", "普通会员")
    db.create_conversation("conv_a", 1, "cs", "账号一会话")
    db.create_conversation("conv_b", other_id, "cs", "账号二会话")

    a = {c["id"] for c in db.list_conversations(1)}
    b = {c["id"] for c in db.list_conversations(other_id)}
    # 跨账户隔离：各自只能看到自己的会话（种子演示会话不参与该断言）
    assert "conv_a" in a and "conv_b" not in a
    assert "conv_b" in b and "conv_a" not in b
    assert a.isdisjoint(b)


# ---------- P0-1 跨租户隔离 ----------
def test_cross_tenant_conversation_isolation():
    tid2 = db.create_tenant("tenant-cross-b", 0)
    ua = db.upsert_account("cross_a", "跨租户甲", "普通会员", tenant_id=1)
    ub = db.upsert_account("cross_b", "跨租户乙", "普通会员", tenant_id=tid2)
    db.create_conversation("conv_cross_a", ua, "cs", "甲会话")

    # 跨租户按 tenant_id 取会话 → None；同租户可取
    assert db.get_conversation("conv_cross_a", tid2) is None
    assert db.get_conversation("conv_cross_a", 1) is not None
    # 会话列表按租户互不可见
    assert db.list_conversations(ub, tenant_id=tid2) == []
    assert any(c["id"] == "conv_cross_a" for c in db.list_conversations(ua, tenant_id=1))


def test_cross_tenant_message_isolation():
    tid2 = db.create_tenant("tenant-msg-b", 0)
    ua = db.upsert_account("msg_a", "消息甲", "普通会员", tenant_id=1)
    ub = db.upsert_account("msg_b", "消息乙", "普通会员", tenant_id=tid2)
    db.create_conversation("conv_msg_a", ua, "cs", "甲")
    mid = db.add_message("conv_msg_a", "user", "甲的问题")

    assert db.get_message(mid, tid2) is None
    assert db.get_message(mid, 1) is not None
    assert db.list_messages("conv_msg_a", tid2) == []
    assert db.list_messages("conv_msg_a", 1)


def test_cross_tenant_audit_isolation():
    tid2 = db.create_tenant("tenant-audit-b", 0)
    db.add_audit(1, 1, "message", question="租户甲记录")
    db.add_audit(2, tid2, "message", question="租户乙记录")

    rows2 = db.list_audit(tenant_id=tid2)
    assert rows2 and all(r["tenant_id"] == tid2 for r in rows2)
    assert not any(r["question"] == "租户甲记录" for r in rows2)


def test_cross_tenant_badcase_isolation():
    tid2 = db.create_tenant("tenant-bc-b", 0)
    ua = db.upsert_account("bc_a", "badcase甲", "普通会员", tenant_id=1)
    ub = db.upsert_account("bc_b", "badcase乙", "普通会员", tenant_id=tid2)
    db.add_badcase(None, ua, "甲的问题", "甲回复", "chitchat")
    db.add_badcase(None, ub, "乙的问题", "乙回复", "chitchat")

    rows2 = db.list_badcase(tenant_id=tid2)
    assert all(r["account_id"] == ub for r in rows2)
    assert not any(r["question"] == "甲的问题" for r in rows2)


def test_cross_tenant_ticket_isolation():
    tid2 = db.create_tenant("tenant-tk-b", 0)
    ua = db.upsert_account("tk_a", "工单甲", "普通会员", tenant_id=1)
    ub = db.upsert_account("tk_b", "工单乙", "普通会员", tenant_id=tid2)
    db.create_conversation("conv_tk_a", ua, "cs", "甲")
    db.create_conversation("conv_tk_b", ub, "cs", "乙")
    db.add_ticket("conv_tk_a", "甲工单", "high", "negative")
    db.add_ticket("conv_tk_b", "乙工单", "normal", "neutral")

    rows2 = db.list_tickets(tenant_id=tid2)
    assert all(t["conversation_id"] == "conv_tk_b" for t in rows2)
    assert not any(t["conversation_id"] == "conv_tk_a" for t in rows2)


def test_disabled_tenant_marked_inactive():
    tid = db.create_tenant("tenant-disabled", 0)
    assert db.get_tenant(tid)["status"] == "active"
    with db.transaction() as conn:
        conn.execute("UPDATE tenant SET status='disabled' WHERE id=?", (tid,))
    assert db.get_tenant(tid)["status"] == "disabled"
