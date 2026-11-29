# -*- coding: utf-8 -*-
"""L5-2 策略版本化与 A/B 分流离线测试。"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import ab  # noqa: E402
import db  # noqa: E402


@pytest.fixture(autouse=True)
def _baseline():
    ab.ensure_baseline()
    yield


def test_bucket_is_stable_and_binary():
    for uid in range(1, 30):
        b1 = ab.bucket_for(uid)
        b2 = ab.bucket_for(uid)
        assert b1 == b2
        assert b1 in (0, 1)


def test_assign_records_variant():
    account = {"id": 1, "username": "buyer"}
    variant = ab.assign(account)
    assert variant in ("baseline", "experiment")
    assignments = db.list_assignments(ab.EXPERIMENT_KEY)
    assert assignments[-1]["variant"] == variant


def test_prompt_falls_back_to_baseline_without_experiment():
    # 先把实验版本全部回滚，模拟「无 experiment 版本」的兜底场景
    for v in db.list_policy_versions("prompt"):
        if v["status"] == "experiment":
            db.set_policy_version_status(v["id"], "rolled_back")
    account = {"id": 1, "username": "buyer"}
    prompt, variant = ab.get_system_prompt(account)
    assert prompt
    # 无 experiment 版本时，即使分到实验桶也回退基线内容
    active = db.get_active_policy("prompt")
    assert prompt == active["content"]


def test_dual_versions_registered():
    """ensure_baseline 应同时登记 v1.1 基线与当前线上实验版。"""
    versions = db.list_policy_versions("prompt")
    by_status = {v["status"]: v for v in versions}
    assert "baseline" in by_status and "experiment" in by_status
    assert by_status["baseline"]["version"] == "v1.1"


def test_adopt_rolls_back_other_experiments():
    v1 = db.add_policy_version("prompt", "exp-a", "变体 A", status="experiment")
    v2 = db.add_policy_version("prompt", "exp-b", "变体 B", status="experiment")
    assert ab.adopt(v1)
    by_id = {v["id"]: v["status"] for v in db.list_policy_versions("prompt")}
    assert by_id[v1] == "accepted"
    assert by_id[v2] == "rolled_back"


def test_compare_shape():
    account = {"id": 2, "username": "buyer"}
    ab.assign(account)
    result = ab.compare()
    assert result["experiment_key"] == ab.EXPERIMENT_KEY
    assert "metrics" in result and "assigned" in result


def test_rollback_unknown_version_returns_false():
    assert not ab.rollback(999999)
