# -*- coding: utf-8 -*-
"""LLM 驱动的客服 Agent（ReAct 循环）—— 这是把「规则编排」变成「真 Agent」的那一层。

与 agent_cs.py 的分工：
    agent_cs.py    规则引擎：关键词 → 意图 → if/else 分支。快、稳定、可离线，但泛化差。
    agent_react.py 本文件：LLM 自主决定调哪个工具、参数怎么填、失败后怎么办。
                   LLM 不可用 / 超时 / 一步未走成时返回 None，由调用方退回规则引擎。

设计要点（面试可讲）：
    1. 工具用 JSON Schema 声明，模型自己填参数 —— 不是正则提取
    2. 最多 5 步，防死循环
    3. 工具异常不让流程崩，把错误信息回填给模型，让它自己决定重试还是换路
    4. 工具产出的订单 / 物流 / 政策来源结构化回填前端卡片；工单升级与会话状态落库
    5. 规则引擎永远是兜底，保证 LLM 挂了系统还能用
"""
import json
import re
from collections import Counter
from pathlib import Path

import ab
import db
import llm
import logging_utils
import metrics
import nlu
import routing
import security
import tools_cs
import tracing

MAX_STEPS = 5
# P1-4：同一工具在本次对话内的硬调用上限（与系统提示词里的约束一致）。
# 模型不一定遵守 prompt 里的次数限制，代码层必须兜底，超限直接返回错误提示而非真调。
MAX_PER_TOOL = 2

# 规则层判定为业务意图、首轮应当走工具的类型；闲聊/商品咨询允许模型直接作答
NEEDS_TOOL_INTENTS = {"order_query", "refund_exchange", "complaint", "logistics", "policy"}

# G2：系统提示词外置到 prompts/ 模板文件，带版本号，便于回滚与 A/B
_PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / "react_system.txt"


def _load_system_prompt() -> str:
    lines = [ln for ln in _PROMPT_FILE.read_text(encoding="utf-8").splitlines()
             if not ln.strip().startswith("#")]
    return "\n".join(lines).strip()


SYSTEM = _load_system_prompt()
ORDER_NO_RE = re.compile(r"JD\d{8,12}")

# 政策类关键词：命中且未给订单号时，若模型忘记调 policy_search，则由代码补调一次。
# 原因：qwen2.5:3b 对「通用规则问题」经常直接凭参数化知识作答而不调工具，
#      导致回答没有条款来源、还可能编造政策名。用一条规则提示兜住这个分支，
#      模型仍负责最终的措辞组织。
#
# 但提示不能抢走「有具体指代」的问题，否则会把多步任务压成单步。实测过两次误伤：
#   「我的快递到哪了，还要几天」→ 因含「几天」被判定政策题，漏掉 track_logistics
#   「那台 2499 的扫地机器人还在保修吗」→ 因含「保修」被判定政策题，漏掉 list_orders
# 所以下面加了否定条件：含物流词 / 含具体指代时，一律不触发提示，交还给模型。
POLICY_HINTS = ("退货", "退款", "换货", "运费", "保修", "质保", "期限",
                "几天", "多久", "能不能退", "可以退", "政策")

# 物流类词：这类问题要先查轨迹，不是政策问答
LOGISTICS_HINTS = ("快递", "物流", "到哪", "送达", "配送", "签收", "发到", "寄到")

# 具体指代：说明用户在问某笔具体订单/某件具体商品，应由模型自己决定调用顺序
CONCRETE_HINTS = ("我的", "我买", "我下", "上礼拜", "上周", "昨天", "前天", "刚买",
                  "那台", "那款", "这个订单", "那单", "这台", "这台机器", "这次买")


# ---------- 工具声明（OpenAI function calling 格式）----------
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_orders",
            "description": "查询当前用户的所有订单，返回订单号、商品名、金额、状态、下单时间。用户没说订单号时先调这个。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_order",
            "description": "按订单号查询单个订单的详细信息",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_no": {"type": "string", "description": "订单号，形如 JD20261112002"}
                },
                "required": ["order_no"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_logistics",
            "description": "按订单号查询物流轨迹",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_no": {"type": "string", "description": "订单号"}
                },
                "required": ["order_no"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "policy_search",
            "description": "检索售后政策库，回答退换货期限、运费承担、保修等问题",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "要检索的政策关键词或问题描述"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_refund",
            "description": "为指定订单登记退换货。会自动校验订单归属、状态、15 天受理期限和 3000 元高价值阈值。",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_no": {"type": "string", "description": "要退换货的订单号"},
                    "reason": {"type": "string", "description": "用户的退换货原因原文"}
                },
                "required": ["order_no", "reason"],
            },
        },
    },
]


# ---------- 工具执行器 ----------
def _exec_tool(name: str, args: dict, user: dict) -> tuple[dict, str, dict]:
    """执行工具。返回 (给模型看的结果, 前端留痕标签, 可回填前端卡片的结构化产物)。

    异常不抛出，转成 error 回填给模型；结构化产物用于前端卡片与工单升级。
    """
    structured: dict = {"orders": None, "order": None, "logistics": None,
                        "sources": [], "action": None}
    try:
        if name == "list_orders":
            orders = tools_cs.list_my_orders(user["id"])
            structured["orders"] = orders
            return (
                {"ok": True, "count": len(orders),
                 "orders": [{k: o[k] for k in ("order_no", "product_name", "amount", "status", "order_date")}
                            for o in orders]},
                f"共 {len(orders)} 笔订单",
                structured,
            )

        if name == "query_order":
            res = tools_cs.query_order(args.get("order_no", ""), user["id"])
            structured["order"] = res.get("order")
            return (
                {"ok": res["ok"], "message": res.get("message", ""), "order": res.get("order")},
                res.get("message") or "已查询订单",
                structured,
            )

        if name == "track_logistics":
            res = tools_cs.track_logistics(args.get("order_no", ""), user["id"])
            structured["order"] = res.get("order")
            structured["logistics"] = res.get("logistics", [])
            return (
                {"ok": res["ok"], "message": res.get("message", ""), "nodes": res.get("logistics", [])},
                res.get("message") or "已查询物流",
                structured,
            )

        if name == "policy_search":
            res = tools_cs.policy_search(args.get("query", ""))
            hits = res["hits"]
            structured["sources"] = [
                {"title": h["title"], "category": h["category"], "score": h["score"]} for h in hits
            ]
            return (
                {"ok": True, "count": len(hits),
                 "policies": [{"title": h["title"], "content": h["content"]} for h in hits[:3]]},
                f"召回 {len(hits)} 条政策",
                structured,
            )

        if name == "apply_refund":
            res = tools_cs.apply_refund(args.get("order_no", ""), args.get("reason", ""), user["id"])
            structured["order"] = res.get("order")
            structured["action"] = res["action"]
            return (
                {"ok": True, "action": res["action"], "message": res["message"]},
                res["message"],
                structured,
            )

        return {"ok": False, "error": f"未知工具 {name}"}, f"未知工具 {name}", structured

    except Exception as exc:  # 工具异常回填给模型，不中断循环
        return {"ok": False, "error": str(exc)}, f"工具异常：{exc}", structured


def _escalate(conv_id: str, user: dict, question: str, action: str) -> dict:
    """高价值 / 超期等需人工场景：写工单并标记已升级，避免重复建单。"""
    state = db.get_session_state(conv_id)
    priority = "high" if action == "need_human" else "normal"
    summary = f"[LLM调度] {user['display_name']}：{question}；动作：{action}"
    if state["escalated"]:
        return {"ticket_id": None, "priority": priority, "summary": summary, "status": "already"}
    state["escalated"] = True
    db.save_session_state(conv_id, state)
    ticket_id = db.add_ticket(conv_id, summary, priority, "negative")
    return {"ticket_id": ticket_id, "priority": priority, "summary": summary, "status": "pending"}


# ---------- ReAct 主循环 ----------
def _looks_like_policy_question(question: str) -> bool:
    """判断是否为「纯通用规则问题」，才值得用规则补调 policy_search。

    三个否定条件（按出现顺序）：
      1. 问题里已有具体订单号 —— 交给模型按订单处理
      2. 涉及物流轨迹 —— 应先查 track_logistics
      3. 含具体指代（我的/上礼拜/那台…）—— 是具体订单问题，不是通用规则问答
    """
    if ORDER_NO_RE.search(question):
        return False
    if any(w in question for w in LOGISTICS_HINTS):
        return False
    if any(w in question for w in CONCRETE_HINTS):
        return False
    return any(w in question for w in POLICY_HINTS)


def handle(conv_id: str, user: dict, question: str) -> dict | None:
    """返回 None 表示「未接管」，调用方应退回规则引擎 agent_cs.handle。"""
    if not llm.CLIENT.enabled:
        return None

    # L5-3：当日预算耗尽则不再调 LLM，降级规则层
    if not routing.budget_allowed(user["id"]):
        budget = routing.remaining_budget(user["id"])
        logging_utils.warn("budget_exceeded", account_id=user["id"],
                           used=budget["used_tokens"], limit=budget["limit"])
        return None

    # L5-3：按问题复杂度选模型档位（未配置独立模型时回落主模型）
    tier = routing.classify_tier(question)
    tier_model = routing.model_for_tier(tier)
    # 规则层意图仅用于「首轮该走工具却没走」的确定性重试判断，不替代模型决策
    intent_hint = nlu.classify(question)

    # L5-2：按账户哈希分流取策略变体提示词
    system_prompt, variant = ab.get_system_prompt(user)
    state = db.get_session_state(conv_id)
    acc = {"orders": None, "order": None, "logistics": None, "sources": [],
           "escalated": False, "ticket": None}
    valid_orders: set[str] = set()
    valid_titles: set[str] = set()

    messages = [{"role": "system", "content": system_prompt}]
    # P0-2：注入会话槽位（上一轮提到的订单号），指代优先沿用，避免重复查订单列表
    if state.get("order_no"):
        messages.append({"role": "system",
                         "content": f"当前会话用户最近提到的订单号是 {state['order_no']}；"
                                    "用户用“这单/它”指代时优先沿用该订单，无需重复查询订单列表。"})
    # P0-2：拼最近 N 轮真实历史；历史回答截断 200 字，避免迅速吃满上下文
    for q, a in db.recent_turns(conv_id, limit=3):
        messages.append({"role": "user", "content": q})
        messages.append({"role": "assistant", "content": (a or "")[:200]})
    messages.append({"role": "user", "content": question})
    tool_calls_log: list = []
    tool_used: Counter = Counter()
    steps: list = []
    last_tool: str | None = None
    last_tool_message = ""
    retried_no_tool = False

    for step in range(MAX_STEPS):
        with tracing.span("llm_tool", step=step + 1, model=tier_model):
            msg = llm.CLIENT.chat_with_tools(messages, TOOLS, model=tier_model)
        if msg is not None:
            routing.charge(user["id"])
        if msg is None:
            # LLM 挂了：已经有工具结果就用规则口径回一句，一步未走成则完全退回
            if tool_calls_log:
                return _finish(conv_id, question, state, acc,
                               last_tool_message or _fallback_reply(tool_calls_log),
                               tool_calls_log, steps, variant=variant)
            return None

        calls = msg.get("tool_calls") or []

        # 规则提示（policy hint）：通用政策问题若模型没调工具，补调一次 policy_search，
        # 让回答有条款可引用。只在「还没调过任何工具」时补，避免干扰正常多步流程。
        if not calls and not tool_calls_log and _looks_like_policy_question(question):
            logging_utils.info("policy_hint_applied", question=question[:40])
            result, label, structured = _exec_tool("policy_search", {"query": question}, user)
            metrics.record_tool("policy_search", bool(result.get("ok")))
            tool_used["policy_search"] += 1
            if structured["sources"]:
                acc["sources"] = structured["sources"]
                for s in structured["sources"]:
                    valid_titles.add(s["title"])
            tool_calls_log.append({"tool": "policy_search", "label": label,
                                   "args": {"query": question}, "result": label})
            steps.append({"step": len(steps) + 1, "tool": "policy_search",
                          "args": {"query": question}, "ok": result.get("ok"), "hint": True})
            messages.append({"role": "assistant", "content": msg.get("content") or ""})
            messages.append({"role": "user",
                             "content": "（系统已为你检索到以下政策条款，请据此回答并标注政策名称）\n"
                                        + json.dumps(result, ensure_ascii=False)})
            continue

        # 确定性重试：首轮属业务意图却没调工具时，追加一条查证提醒再问一轮；
        # 只重试一次，避免闲聊被多打一次 LLM。第二轮仍不调则按模型回答收尾。
        if not calls and not tool_calls_log and not retried_no_tool and intent_hint in NEEDS_TOOL_INTENTS:
            retried_no_tool = True
            logging_utils.info("no_tool_retry", question=question[:40], intent=intent_hint)
            messages.append({"role": "assistant", "content": msg.get("content") or ""})
            messages.append({"role": "user",
                             "content": "（提醒：请先调用工具查证订单/物流/政策，不要凭印象直接回答；"
                                        "若确认只是闲聊再直接回复。）"})
            continue

        # 没有工具调用 = 模型认为可以直接回答
        if not calls:
            content = (msg.get("content") or "").strip()
            if not content:
                # 实测：Ollama 冷启动时首次调用可能返回空 content（HTTP 200 但内容为空）。
                # 此时若已经拿到工具结果，就用工具结果兜一句，不要整条链路退回规则引擎——
                # 否则同一问题会因为「是不是冷启动」得到不同的 intent。
                if tool_calls_log:
                    logging_utils.warn("empty_content_fallback",
                                       tools=[t.get("tool") for t in tool_calls_log])
                    return _finish(conv_id, question, state, acc,
                                   last_tool_message or _fallback_reply(tool_calls_log),
                                   tool_calls_log, steps, variant=variant)
                return None
            content, warnings = security.guard_reply(content, valid_orders, valid_titles)
            if warnings:
                logging_utils.warn("guard_reply", warnings=warnings)
            return _finish(conv_id, question, state, acc, content, tool_calls_log, steps,
                            variant=variant)

        messages.append({
            "role": "assistant",
            "content": msg.get("content") or "",
            "tool_calls": calls,
        })

        for call in calls:
            fn = call.get("function", {})
            name = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                args = {}

            # P1-4：同一工具本次对话达上限则不再真调，回错误兜底给模型基于已有结果作答
            structured = {"orders": None, "order": None, "logistics": None,
                          "sources": [], "action": None}
            capped = tool_used[name] >= MAX_PER_TOOL
            if capped:
                result = {"ok": False,
                          "error": f"{name} 本次对话已调用 {MAX_PER_TOOL} 次，请基于已有结果作答"}
                label = "已达调用上限"
                metrics.record_tool(name, False)
            else:
                with tracing.span("tool", tool=name, args=args):
                    result, label, structured = _exec_tool(name, args, user)
                metrics.record_tool(name, bool(result.get("ok")))
                tool_used[name] += 1

            # 结构化产物回填
            if structured["orders"] is not None:
                acc["orders"] = structured["orders"]
                for o in structured["orders"]:
                    valid_orders.add(o["order_no"])
            if structured["order"] is not None:
                acc["order"] = structured["order"]
                valid_orders.add(structured["order"]["order_no"])
            if structured["logistics"] is not None:
                acc["logistics"] = structured["logistics"]
            if structured["sources"]:
                acc["sources"] = structured["sources"]
                for s in structured["sources"]:
                    valid_titles.add(s["title"])

            # 槽位订单号落会话状态
            if args.get("order_no"):
                state["order_no"] = args["order_no"]

            # 需人工场景升级工单
            if structured["action"] == "need_human":
                acc["escalated"] = True
                acc["ticket"] = _escalate(conv_id, user, question, structured["action"])

            if not capped:
                tool_calls_log.append({"tool": name, "label": label, "args": args, "result": label})
            steps.append({"step": step + 1, "tool": name, "args": args,
                          "ok": result.get("ok"), "capped": capped})

            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", f"call_{len(tool_calls_log)}"),
                "content": json.dumps(result, ensure_ascii=False),
            })

            last_tool = name
            last_tool_message = label

    # 超过步数上限
    reply = "这个问题需要转人工同事帮你进一步处理，我已为你记录下来。" if not tool_calls_log \
        else last_tool_message or _fallback_reply(tool_calls_log)
    return _finish(conv_id, question, state, acc, reply, tool_calls_log, steps,
                   variant=variant)


def _fallback_reply(log: list) -> str:
    """LLM 中途失败时，用工具结果拼一句兜底回复。"""
    last = log[-1]["label"] if log else ""
    return f"我查到了这些信息：{last}。如需更详细的处理，可以点击转人工。"


def _finish(conv_id: str, question: str, state: dict, acc: dict, reply: str,
            tool_calls: list, steps: list, variant: str = "baseline") -> dict:
    """组装返回结构（与规则引擎返回格式一致）；消息由编排层 agent_cs 统一落库。"""
    db.save_session_state(conv_id, state)
    metrics.record_variant(variant, success=bool(reply), steps=len(steps))
    # P2-5：收口一次会话的步数 / token / 耗时，供会话级成本与延迟聚合
    prompt_tok, completion_tok = getattr(llm.CLIENT, "last_usage", (0, 0))
    metrics.record_conversation(
        steps=len(steps), prompt_tokens=prompt_tok, completion_tokens=completion_tok,
        elapsed_ms=tracing.current_trace().get("elapsed_ms", 0))
    return {
        "reply": reply,
        "sources": acc["sources"],
        "tool_calls": tool_calls,
        "intent": "react",
        "intent_label": "LLM 工具调度",
        "sentiment": {"polarity": "neutral", "intensity": "normal", "score": 3},
        "order": acc["order"],
        "orders": acc["orders"],
        "logistics": acc["logistics"],
        "products": None,
        "escalated": acc["escalated"],
        "ticket": acc["ticket"],
        "steps": steps,
        "variant": variant,
        "trace": tracing.current_trace(),
    }
