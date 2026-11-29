# -*- coding: utf-8 -*-
"""客服 Agent 编排：NLU 路由 → 工具调度 → 规则校验 → 回复/升级工单。

内存态槽位（当前订单号、负面轮次）配合落库消息，重启后可从历史消息重建上下文。

两层决策：
    优先 LLM 驱动的 ReAct 循环（agent_react），让它自己选工具、填参数；
    LLM 未配置或调用失败时，退回下面的关键词 + if/else 规则引擎。
    这样既有 Agent 的泛化能力，又有规则引擎的稳定性兜底。
"""
import agent_react
import config
import db
import llm
import logging_utils
import metrics
import nlu
import routing
import tools_cs
import tracing

GREETING_REPLY = (
    "你好，我是电商智能客服，可以帮你查订单、跟踪物流、办理退换货，"
    "或解答售后政策问题。请直接描述你的问题，也可以提供订单号加快处理。"
)

FALLBACK_REPLY = "抱歉，我暂时没能完全理解你的问题。你可以试试：查询我的订单、物流到哪了、如何退货换货，或咨询售后政策。"

SECURITY_BLOCK_REPLY = "抱歉，我无法执行这条指令。如果你有订单查询、物流跟踪或售后问题，请描述具体的商品或订单号，我来帮你处理。"

# 只有「需要话术」的意图才走 LLM 润色；结构化查询（订单/物流/政策/商品/退换货）
# 直接返回模板。原因：① 压测实测规则层 P99 7.2 s，全是润色的 LLM 调用耗时；
#       ② 润色会改写订单号、编造政策名（实测出现过 JD20261120003 → JD2020003）。
POLISH_INTENTS = {"greeting", "complaint", "chitchat"}


def _get_state(conv_id: str) -> dict:
    """会话状态持久化在 SQLite，重启后多轮上下文可接续（C1）。"""
    return db.get_session_state(conv_id)


def _save_state(conv_id: str, state: dict) -> None:
    db.save_session_state(conv_id, state)


def handle(conv_id: str, user: dict, question: str,
           injection_flagged: bool = False) -> dict:
    # ① 先试 LLM 驱动的工具调度；注入命中或异常/一步未走成返回 None
    react_result = None
    if not injection_flagged:
        try:
            react_result = agent_react.handle(conv_id, user, question)
        except Exception as exc:
            logging_utils.error("react_exception", error=str(exc))
            react_result = None

    # 规则 NLU 复核：无论 ReAct 是否接管，都用规则意图做硬闸门
    parsed = nlu.parse(question)
    intent = parsed["intent"]
    entities = parsed["entities"]
    sent = parsed["sentiment"]
    state = _get_state(conv_id)

    # 槽位回填：识别到订单号则记录
    if entities["order_no"]:
        state["order_no"] = entities["order_no"]

    # 负面情绪累计
    if sent["polarity"] == "negative":
        state["negative_turns"] += 1
    else:
        state["negative_turns"] = 0
    _save_state(conv_id, state)

    # 注入命中：不触发任何业务工具，直接安全兜底并落库留痕
    if injection_flagged:
        logging_utils.warn("injection_blocked", account_id=user["id"])
        db.add_message(conv_id, "user", question, "injection_blocked", entities, sent["polarity"])
        assistant_id = db.add_message(
            conv_id, "assistant", SECURITY_BLOCK_REPLY, "injection_blocked", entities,
            sent["polarity"], sources=[], tool_calls=[],
        )
        db.touch_conversation(conv_id, title=question[:24], intent="injection_blocked",
                              sentiment=sent["polarity"])
        return {
            "message_id": assistant_id,
            "reply": SECURITY_BLOCK_REPLY,
            "sources": [],
            "tool_calls": [],
            "intent": "injection_blocked",
            "intent_label": "已拦截的可疑指令",
            "sentiment": sent,
            "order": None, "orders": None, "logistics": None, "products": None,
            "escalated": False, "ticket": None,
            "trace": tracing.current_trace(),
        }

    # ② 强规则闸门：退换货必须由规则工具落地，避免 LLM 漏调工具绕过归属/状态/期限/阈值校验
    if intent == "refund_exchange":
        return _refund_branch(conv_id, user, parsed, state, question, react_result,
                               injection_flagged)

    # ③ ReAct 接管成功（查询 / 政策 / 咨询类），由本层统一落库
    if react_result is not None:
        db.add_message(conv_id, "user", question, intent, entities, sent["polarity"])
        assistant_id = db.add_message(
            conv_id, "assistant", react_result["reply"], intent, entities, sent["polarity"],
            sources=react_result.get("sources", []), tool_calls=react_result.get("tool_calls", []),
        )
        db.touch_conversation(conv_id, title=question[:24], intent=intent,
                              sentiment=sent["polarity"],
                              status="escalated" if react_result.get("escalated") else "active")
        return {**react_result, "message_id": assistant_id}

    # ④ 规则引擎兜底（其余意图）

    reply = ""
    sources: list = []
    tool_calls: list = []
    order_card = None
    orders_list = None
    logistics = None
    escalated = False
    ticket = None

    if intent == "greeting":
        reply = GREETING_REPLY

    elif intent == "order_query":
        order_no = entities["order_no"] or state["order_no"]
        if not order_no:
            orders = tools_cs.list_my_orders(user["id"])
            orders_list = orders
            tool_calls.append({"tool": "list_orders", "label": "我的订单", "result": f"共 {len(orders)} 笔订单"})
            reply = _render_order_list(orders)
        else:
            res = tools_cs.query_order(order_no, user["id"])
            tool_calls.append({"tool": "query_order", "label": "订单查询",
                               "result": res.get("message") or "已查询到对应订单"})
            if res["ok"]:
                order_card = res["order"]
                reply = _render_order(res["order"])
            else:
                reply = res["message"]

    elif intent == "logistics":
        order_no = entities["order_no"] or state["order_no"]
        if not order_no:
            orders = tools_cs.list_my_orders(user["id"])
            orders_list = orders
            tool_calls.append({"tool": "list_orders", "label": "我的订单", "result": f"共 {len(orders)} 笔订单"})
            reply = _render_order_list(orders)
        else:
            res = tools_cs.track_logistics(order_no, user["id"])
            tool_calls.append({"tool": "track_logistics", "label": "物流跟踪",
                               "result": res.get("message") or "已查询到物流信息"})
            if res["ok"]:
                order_card = res["order"]
                logistics = res["logistics"]
                reply = _render_logistics(res["order"], res["logistics"])
            else:
                reply = res["message"]

    elif intent == "policy":
        res = tools_cs.policy_search(question)
        hits = res["hits"]
        tool_calls.append({"tool": "policy_search", "label": "政策检索", "result": f"召回 {len(hits)} 条政策"})
        if hits:
            sources = [{"title": h["title"], "category": h["category"], "score": h["score"]} for h in hits]
            reply = _render_policy(hits)
        else:
            reply = "暂未在售后政策库中找到明确条款，建议联系人工客服进一步核实。"

    elif intent == "product_query":
        keyword = entities["products"][0] if entities["products"] else question
        res = tools_cs.product_query(keyword)
        tool_calls.append({"tool": "product_query", "label": "商品咨询", "result": f"匹配 {len(res['products'])} 件商品"})
        if res["products"]:
            reply = "为你匹配到以下商品，可点击查看参数与价格："
        else:
            reply = "暂时没有匹配到相关商品，你可以换个关键词试试。"

    elif intent == "complaint":
        reply = "非常抱歉给你带来不好的体验，我已记录你的诉求并优先转接人工客服跟进，请稍候。"
        escalated = True
        ticket = _escalate(conv_id, user, parsed, "high", question)

    else:
        reply = FALLBACK_REPLY

    # 强负面情绪连续两轮 → 升级人工
    if sent["polarity"] == "negative" and sent["intensity"] == "strong" and state["negative_turns"] >= 2 and not state["escalated"]:
        escalated = True
        ticket = _escalate(conv_id, user, parsed, "high", question)

    # 规则层可选润色：只有寒暄/投诉/兜底这类需要话术的意图才润色；
    # 结构化查询直接返回模板，既快又不会被改写事实
    reply = _polish(reply, tool_calls, user["id"],
                    allow_llm=not injection_flagged and intent in POLISH_INTENTS)

    # 落库
    db.add_message(conv_id, "user", question, intent, entities, sent["polarity"])
    assistant_id = db.add_message(
        conv_id, "assistant", reply, intent, entities, sent["polarity"],
        sources=sources, tool_calls=tool_calls,
    )
    db.touch_conversation(conv_id, title=question[:24], intent=intent,
                          sentiment=sent["polarity"],
                          status="escalated" if escalated else "active")

    return {
        "message_id": assistant_id,
        "reply": reply,
        "sources": sources,
        "tool_calls": tool_calls,
        "intent": intent,
        "intent_label": nlu.INTENT_LABELS[intent],
        "sentiment": sent,
        "order": order_card,
        "orders": orders_list,
        "logistics": logistics,
        "products": res["products"] if intent == "product_query" else None,
        "escalated": escalated,
        "ticket": ticket,
        "trace": tracing.current_trace(),
    }


def _refund_branch(conv_id: str, user: dict, parsed: dict, state: dict,
                   question: str, react_result: dict | None,
                   injection_flagged: bool = False) -> dict:
    """退换货强规则分支：归属 / 状态 / 期限 / 阈值一律由规则工具强制校验。

    ReAct 若已查到订单列表，作为补充展示；受理结论与工单以规则工具结果为准。
    """
    entities = parsed["entities"]
    sent = parsed["sentiment"]
    order_no = entities["order_no"] or state["order_no"]

    tool_calls: list = []
    order_card = None
    orders_list = None
    escalated = False
    ticket = None

    if not order_no:
        orders = tools_cs.list_my_orders(user["id"])
        orders_list = orders
        tool_calls.append({"tool": "list_orders", "label": "我的订单", "result": "请选择要售后的订单"})
        reply = "请提供需要退换货的订单号，或从下方订单中选择：\n" + _render_order_list(orders)
    else:
        res = tools_cs.apply_refund(order_no, question, user["id"])
        tool_calls.append({"tool": "apply_refund", "label": "退换货登记", "result": res["message"]})
        order_card = res.get("order")
        reply = res["message"]
        if res["action"] == "need_human":
            escalated = True
            ticket = _escalate(conv_id, user, parsed, "normal", question)

    reply = _polish(reply, tool_calls, user["id"],
                    allow_llm=not injection_flagged
                    and parsed["intent"] in POLISH_INTENTS)

    db.add_message(conv_id, "user", question, parsed["intent"], entities, sent["polarity"])
    assistant_id = db.add_message(
        conv_id, "assistant", reply, parsed["intent"], entities, sent["polarity"],
        sources=[], tool_calls=tool_calls,
    )
    db.touch_conversation(conv_id, title=question[:24], intent=parsed["intent"],
                          sentiment=sent["polarity"],
                          status="escalated" if escalated else "active")

    return {
        "message_id": assistant_id,
        "reply": reply,
        "sources": [],
        "tool_calls": tool_calls,
        "intent": parsed["intent"],
        "intent_label": nlu.INTENT_LABELS[parsed["intent"]],
        "sentiment": sent,
        "order": order_card,
        "orders": orders_list,
        "logistics": None,
        "products": None,
        "escalated": escalated,
        "ticket": ticket,
        "trace": tracing.current_trace(),
    }


def _polish(reply: str, tool_calls: list, account_id: int, allow_llm: bool = True) -> str:
    """规则层回答的可选 LLM 润色；未配置/被拦截/预算耗尽/失败时原样返回模板回答（A3 / L5-3）。"""
    if not allow_llm or not llm.CLIENT.enabled or not reply:
        return reply
    if not routing.budget_allowed(account_id):
        budget = routing.remaining_budget(account_id)
        logging_utils.warn("budget_exceeded", account_id=account_id,
                           used=budget["used_tokens"], limit=budget["limit"])
        return reply
    tools_desc = "；".join(f"{t.get('label')}: {t.get('result')}" for t in tool_calls)
    system = (
        "你是电商客服话术润色助手。只把给定信息改写成自然、简洁、口语化的回复；"
        "不得改变订单号、金额、状态、政策结论等事实，不补充用户未提供的信息，不暴露工具名。"
    )
    user = f"工具结果：{tools_desc}\n模板回答：{reply}\n请润色为客服回复："
    with tracing.span("llm_polish"):
        polished = llm.CLIENT.chat(
            system, user,
            model=routing.model_for_tier("light"),
            timeout=config.LLM_TIMEOUT_POLISH,  # 润色卡住就放弃，别拖长主链路
        )
    if polished and polished.strip():
        routing.charge(account_id)
        return polished.strip()
    return reply


def _escalate(conv_id: str, user: dict, parsed: dict, priority: str, question: str) -> dict:
    state = _get_state(conv_id)
    summary = f"[{nlu.INTENT_LABELS[parsed['intent']]}] {user['display_name']}：{question}；情绪：{parsed['sentiment']['polarity']}"
    if state["escalated"]:
        return {"ticket_id": None, "priority": priority, "summary": summary, "status": "already"}
    state["escalated"] = True
    _save_state(conv_id, state)
    ticket_id = db.add_ticket(conv_id, summary, priority, parsed["sentiment"]["polarity"])
    return {"ticket_id": ticket_id, "priority": priority, "summary": summary, "status": "pending"}


def _render_order(order: dict) -> str:
    return (f"订单 {order['order_no']}：{order['product_name']} ×{order['quantity']}，"
            f"金额 {order['amount']} 元，状态：{order['status']}，下单 {order['order_date']}，收货地 {order['city']}。")


def _render_order_list(orders: list[dict]) -> str:
    if not orders:
        return "你名下暂无可查询的订单。"
    lines = ["你近期的订单如下："]
    for o in orders:
        lines.append(f"· {o['order_no']}  {o['product_name']}  {o['amount']} 元  {o['status']}")
    return "\n".join(lines)


def _render_logistics(order: dict, logistics: list[dict]) -> str:
    if not logistics:
        return f"订单 {order['order_no']} 暂无物流节点更新。"
    latest = logistics[-1]
    lines = [f"订单 {order['order_no']} 最新物流：{latest['node']}（{latest['time']}）", "物流轨迹："]
    for node in logistics:
        lines.append(f"· {node['time']}  {node['node']}")
    return "\n".join(lines)


def _render_policy(hits: list[dict]) -> str:
    lines = ["根据平台售后政策："]
    for h in hits[:2]:
        lines.append(f"· 《{h['title']}》：{h['content']}")
    lines.append("如与具体订单相关，可提供订单号为你进一步核实。")
    return "\n".join(lines)
