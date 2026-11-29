# -*- coding: utf-8 -*-
"""导购 Agent：商品检索、参数对比、预算推荐。"""
import cache
import db
import nlu
import tools_guide

COMPARE_WORDS = ["对比", "区别", "哪个好", "相比", "差异", "和", "跟"]
RECOMMEND_WORDS = ["推荐", "性价比", "预算", "适合", "买哪个", "排行", "口碑", "值得买", "选哪款"]


def _intent(question: str) -> str:
    if any(w in question for w in COMPARE_WORDS):
        return "compare"
    if any(w in question for w in RECOMMEND_WORDS):
        return "recommend"
    return "search"


def _produce(question: str) -> dict:
    """纯计算产物（不含 message_id），便于缓存复用。"""
    intent = _intent(question)
    entities = nlu.extract_entities(question)
    min_p, max_p = tools_guide.extract_budget(question)
    category = tools_guide.extract_category(question, entities["products"])

    products: list[dict] = []
    compare = None
    tool_calls: list = []
    reply = ""
    nearest = None

    if intent == "compare" and len(entities["products"]) >= 2:
        res = tools_guide.compare_products(entities["products"])
        tool_calls.append({"tool": "compare", "label": "参数对比", "result": f"对比 {len(res['products'])} 款商品"})
        if res["ok"]:
            compare = res
            products = res["products"]
            reply = "已为你对比这两款商品，参数差异见下表："
        else:
            reply = res["message"]
    elif intent == "recommend":
        res = tools_guide.recommend(category, min_p, max_p, top=3)
        products = res["products"]
        nearest = res["nearest"]
        tool_calls.append({"tool": "recommend", "label": "智能推荐", "result": f"推荐 {len(products)} 款"})
        if products:
            reply = _render_recommend(products)
        elif nearest:
            price_desc = f"{min_p:g}-{max_p:g} 元" if min_p else (f"{max_p:g} 元以内" if max_p else "当前条件")
            reply = (f"{price_desc}暂无合适的{category or '商品'}，最接近的是 {nearest['name']}"
                     f"（{nearest['price']} 元，评分 {nearest['rating']}），要看看吗？")
        else:
            reply = "当前条件范围内暂无合适商品，可放宽预算或换个用途关键词。"
    else:
        products = tools_guide.search_products(category=category, min_price=min_p, max_price=max_p)
        if not products and entities["products"]:
            products = tools_guide.search_products(keyword=entities["products"][0], min_price=min_p, max_price=max_p)
        tool_calls.append({"tool": "search", "label": "商品检索", "result": f"匹配 {len(products)} 款"})
        reply = f"为你找到 {len(products)} 款相关商品：" if products else "暂时没有匹配到相关商品。"

    return {"intent": intent, "entities": entities, "reply": reply, "products": products,
            "nearest": nearest, "compare": compare, "tool_calls": tool_calls}


def handle(conv_id: str, user: dict, question: str,
           injection_flagged: bool = False) -> dict:
    cached = cache.get("guide", question)
    if cached is None:
        cached = _produce(question)
        cache.set_("guide", question, cached)

    db.add_message(conv_id, "user", question, cached["intent"], cached["entities"], "neutral")
    assistant_id = db.add_message(
        conv_id, "assistant", cached["reply"], cached["intent"], cached["entities"], "neutral",
        sources=[], tool_calls=cached["tool_calls"],
    )
    db.touch_conversation(conv_id, title=question[:24], intent=cached["intent"], sentiment="neutral")

    return {
        "message_id": assistant_id,
        "reply": cached["reply"],
        "intent": cached["intent"],
        "products": cached["products"],
        "nearest": cached["nearest"],
        "compare": cached["compare"],
        "tool_calls": cached["tool_calls"],
    }


def _render_recommend(products: list[dict]) -> str:
    lines = ["结合评分、销量与口碑，为你推荐以下商品："]
    for i, p in enumerate(products, 1):
        reason = "、".join(p["tags"][:3])
        lines.append(f"{i}. {p['name']} — {p['price']} 元，评分 {p['rating']}，销量 {p['sales']}（{reason}）")
    return "\n".join(lines)
