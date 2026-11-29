# -*- coding: utf-8 -*-
"""L5-3 复杂度模型路由与日预算配额（原型骨架）。

· 复杂度判据：按意图 / 订单号 / 问题长度 / 多动作词把问题分成 light / heavy 两档。
· 模型档位：heavy 走重量模型，light 走轻量模型；未单独配置时回落主模型。
  本机仅一个本地 Ollama 模型时，两档都映射到它，路由机制可先跑通。
· 预算配额：单账户单日 token 上限，超限不再调 LLM，直接降级规则层。
"""
import re

import config
import db
import llm

HEAVY_INTENTS = {"refund_exchange", "complaint", "logistics", "order_query"}
MULTI_STEP_WORDS = ("然后", "再", "接着", "之后", "对比", "还是", "哪个", "另外")
ORDER_NO_RE = re.compile(r"JD\d{8,12}")
LONG_QUESTION = 30


def classify_tier(question: str, intent: str | None = None) -> str:
    """返回 'light' 或 'heavy'。判据可解释、可被评测集验证。"""
    if intent in HEAVY_INTENTS:
        return "heavy"
    if ORDER_NO_RE.search(question or ""):
        return "heavy"
    if len(question or "") > LONG_QUESTION:
        return "heavy"
    if any(w in (question or "") for w in MULTI_STEP_WORDS):
        return "heavy"
    return "light"


def model_for_tier(tier: str) -> str | None:
    """档位对应模型名；None 表示回落客户端主模型。"""
    if tier == "heavy":
        return config.LLM_MODEL_HEAVY
    return config.LLM_MODEL_LIGHT


def budget_allowed(account_id: int) -> bool:
    """当日 token 预算是否仍允许调用 LLM；limit=0 表示不限。"""
    limit = config.DAILY_TOKEN_BUDGET
    if limit <= 0:
        return True
    used = db.get_budget(account_id)
    return (used["prompt_tokens"] + used["completion_tokens"]) < limit


def charge(account_id: int) -> None:
    """把最近一次 LLM 用量计入当日预算。"""
    pt, ct = llm.CLIENT.last_usage
    if pt or ct:
        db.add_usage(account_id, pt, ct)


def remaining_budget(account_id: int) -> dict:
    used = db.get_budget(account_id)
    limit = config.DAILY_TOKEN_BUDGET
    total = used["prompt_tokens"] + used["completion_tokens"]
    return {
        "used_tokens": total,
        "limit": limit,
        "remaining": max(0, limit - total) if limit > 0 else None,
        "calls": used["calls"],
    }
