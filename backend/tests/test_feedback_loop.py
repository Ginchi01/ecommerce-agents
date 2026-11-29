# -*- coding: utf-8 -*-
"""L5-1 负反馈 → 评测集闭环离线测试。"""
import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import db  # noqa: E402
import feedback_loop  # noqa: E402


@pytest.fixture
def isolated_extra(tmp_path, monkeypatch):
    path = tmp_path / "extra_cases.json"
    monkeypatch.setattr(feedback_loop, "EXTRA_CASES_PATH", path)
    return path


def _add(question="我那个东西不太行", intent="chitchat"):
    return db.add_badcase(None, 1, question, "", intent, failure_type="MISS_INTENT")


def test_promote_confirmed_badcase_into_extra_cases(isolated_extra):
    bid = _add()
    db.decide_badcase(bid, "confirmed", "tester")

    case = feedback_loop.promote(
        db.list_badcase()[0], expect="refund_exchange",
        category="intent_classify", decided_by="tester")

    assert case["source_badcase_id"] == bid
    assert case["question"] == "我那个东西不太行"
    saved = json.loads(isolated_extra.read_text(encoding="utf-8"))
    assert saved[-1]["expect"] == "refund_exchange"

    promoted = db.list_badcase()[0]
    assert promoted["status"] == "promoted"
    assert promoted["promoted_case_id"] == case["id"]


def test_cannot_promote_unconfirmed(isolated_extra):
    bid = _add()
    badcase = db.list_badcase()[0]
    with pytest.raises(ValueError, match="confirmed"):
        feedback_loop.promote(badcase, expect="x", category="refusal", decided_by="t")


def test_promote_requires_expect(isolated_extra):
    bid = _add()
    db.decide_badcase(bid, "confirmed", "t")
    badcase = db.list_badcase()[0]
    with pytest.raises(ValueError, match="expect"):
        feedback_loop.promote(badcase, expect="", category="refusal", decided_by="t")


def test_last_user_message_backfill():
    db.create_conversation("conv_u", 1, "cs", "t")
    db.add_message("conv_u", "user", "我的订单到哪了", "logistics", {}, "neutral")
    aid = db.add_message("conv_u", "assistant", "查询到物流轨迹", "logistics", {}, "neutral")
    last = db.get_last_user_message("conv_u")
    assert last["content"] == "我的订单到哪了"
    assert db.get_message(aid)["role"] == "assistant"


def test_cluster_groups_similar_questions():
    db.add_badcase(None, 1, "耳机怎么退货", "", "policy")
    db.add_badcase(None, 1, "耳机 怎么退货！", "", "policy")
    groups = feedback_loop.cluster_badcases(db.list_badcase(limit=10))
    paired = [g for g in groups if g["count"] == 2]
    assert paired, "相似问题应被归到同一指纹簇"
