# -*- coding: utf-8 -*-
"""L5-1 负反馈 → 评测集闭环。

链路：
    用户点踩 → badcase 池（pending）
      → 人工复核确认（confirmed）并标注标准答案
      → 提升（promoted）写入 eval/extra_cases.json，纳入下一次评测回归
      → 评测集随线上负反馈增长，形成「反馈—评测—回归」闭环。

说明：评测主 cases.json 是入库基线，不被运行时改写；线上沉淀的用例进入
extra_cases.json，评测启动时合并加载，便于审阅与回滚。
"""
import json
from pathlib import Path

import db

EVAL_DIR = Path(__file__).resolve().parent / "eval"
EXTRA_CASES_PATH = EVAL_DIR / "extra_cases.json"

# 客服规则层意图（其余视为分析侧）
CS_INTENTS = {"greeting", "complaint", "refund_exchange", "logistics", "order_query",
              "policy", "product_query", "chitchat"}

VALID_CATEGORIES = {"intent_classify", "colloquial", "refusal", "multi_step"}


def load_extra_cases() -> list[dict]:
    if not EXTRA_CASES_PATH.exists():
        return []
    try:
        return json.loads(EXTRA_CASES_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []


def _save_extra_cases(cases: list[dict]) -> None:
    EXTRA_CASES_PATH.write_text(
        json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")


def next_case_id() -> int:
    existing = json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf-8"))
    return max([c["id"] for c in existing] + [c["id"] for c in load_extra_cases()] + [0]) + 1


def cluster_badcases(items: list[dict]) -> list[dict]:
    """按归一化指纹聚合相似负反馈，便于人工一次性复核同类问题。"""
    groups: dict[str, list[dict]] = {}
    for b in items:
        groups.setdefault(b.get("cluster_key") or str(b["id"]), []).append(b)
    return [{"cluster_key": k, "count": len(v), "items": v} for k, v in groups.items()]


def promote(badcase: dict, expect: str, category: str, decided_by: str,
            channel: str | None = None) -> dict:
    """把已确认 badcase 提升为评测用例。

    要求：badcase 已 confirmed；必须标注标准答案 expect 与分组 category。
    返回写入 extra_cases 的用例 dict。
    """
    if badcase.get("status") != "confirmed":
        raise ValueError("仅 confirmed 状态的 badcase 可提升")
    if category not in VALID_CATEGORIES:
        raise ValueError(f"非法分组：{category}")
    if not expect:
        raise ValueError("提升入评测集必须标注标准答案 expect")

    channel = channel or ("cs" if badcase.get("intent") in CS_INTENTS else "analytics")
    case = {
        "id": next_case_id(),
        "channel": channel,
        "category": category,
        "question": badcase["question"],
        "expect": expect,
        "note": f"来源 badcase #{badcase['id']}（负反馈闭环提升）",
        "source_badcase_id": badcase["id"],
    }
    cases = load_extra_cases()
    cases.append(case)
    _save_extra_cases(cases)
    db.decide_badcase(badcase["id"], "promoted", decided_by,
                       failure_type=badcase.get("failure_type"),
                       promoted_case_id=case["id"])
    return case
