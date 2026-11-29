# -*- coding: utf-8 -*-
"""NLU：意图分类、实体抽取、情感倾向（规则引擎，可替换为 LLM 零样本分类）。"""
import re

import db

# 意图关键词（按优先级从上到下匹配）
INTENT_RULES = [
    ("complaint", ["投诉", "举报", "差评", "骗人", "垃圾", "失望", "恼火", "无语", "坑人", "太差", "态度"]),
    ("refund_exchange", ["退货", "换货", "退换", "退款", "退钱", "申请售后", "售后申请", "退掉"]),
    ("logistics", ["物流", "快递", "到货", "派送", "到哪", "签收", "包裹", "什么时候到", "发货了吗", "运单"]),
    ("order_query", ["订单", "我的订单", "单号", "下单", "买到", "付款", "待发货", "订单号"]),
    ("policy", ["规则", "政策", "几天", "运费", "发票", "价保", "质保", "规定", "保修", "能不能退", "支持退", "怎么退", "补偿"]),
    ("product_query", ["商品", "型号", "参数", "价格", "多少钱", "库存", "推荐", "对比", "哪款", "性价比", "牌子", "规格"]),
    ("greeting", ["你好", "在吗", "在不在", "hi", "hello", "您好", "哈喽"]),
]

# 纯政策咨询词：命中即优先归 policy，避免被“退货”动作词抢走
POLICY_CONSULT = ["运费", "谁承担", "几天", "规则", "政策", "规定", "质保", "保修",
                  "价保", "发票", "条件", "补偿", "能不能退", "怎么退", "支持退", "举证", "鉴定"]
# 明确售后动作词
REFUND_ACTION = ["换货", "退款", "退钱", "申请售后", "售后申请", "退掉", "我想退", "帮我退", "退货申请", "退吗", "能退"]

INTENT_LABELS = {
    "greeting": "问候",
    "complaint": "投诉建议",
    "refund_exchange": "退换货",
    "logistics": "物流跟踪",
    "order_query": "订单查询",
    "policy": "政策咨询",
    "product_query": "商品咨询",
    "chitchat": "其他",
}

STRONG_NEG = ["骗人", "垃圾", "投诉", "举报", "太差", "坑人", "恼火", "失望", "破损", "漏发", "发错"]
WEAK_NEG = ["慢", "坏", "差", "退货", "不满意", "问题", "故障", "损坏", "无语", "后悔", "纠结"]
POS_WORDS = ["满意", "不错", "谢谢", "点赞", "喜欢", "好评", "好用", "很好"]

ORDER_NO_RE = re.compile(r"(JD)?\d{10,}")


# 指代型表达：关键词匹配抓不到「那个东西 / 上次那个」这类省略说法，
# 在兜底 chitchat 之前用「指代词 + 动作词」组合再推断一轮（P1-6）。
REFER_WORDS = ("那个", "这个", "上次", "刚才", "之前", "东西", "那款", "那台", "这台")
COMPLAINT_STRONG = ("投诉", "举报", "骗人", "骗子", "太差", "恼火", "不满", "生气", "差评")
REFUND_WORDS = ("退", "换", "售后", "坏了", "坏", "不太行", "不行", "质量问题", "破损")
ORDER_WORDS = ("看看", "查", "到哪", "怎么样", "订单")
# 指向平台/商家的「有问题」归投诉；说自己买到的东西有问题走售后
COMPLAINT_SUBJECTS = ("你们", "平台", "商家", "店铺", "店家")


def _infer_by_refer(question: str) -> str | None:
    """指代词 + 动作词组合推断；证据不足返回 None，交回 chitchat 兜底。"""
    q = question.lower()
    if not any(w in q for w in REFER_WORDS):
        return None
    if any(w in q for w in COMPLAINT_STRONG):
        return "complaint"
    if "有问题" in q and any(w in q for w in COMPLAINT_SUBJECTS):
        return "complaint"
    if any(w in q for w in REFUND_WORDS):
        return "refund_exchange"
    if "有问题" in q:
        return "refund_exchange"
    if any(w in q for w in ORDER_WORDS):
        return "order_query"
    return None


def classify(question: str) -> str:
    q = question.strip().lower()
    # 投诉优先
    if any(k in q for k in INTENT_RULES[0][1]):
        return "complaint"
    # 政策咨询优先于售后动作（如“退货运费谁承担”“几天内可退”）
    if any(k in q for k in POLICY_CONSULT):
        return "policy"
    # 明确售后动作
    if any(k in q for k in REFUND_ACTION) or "退货" in q:
        return "refund_exchange"
    for intent, keywords in INTENT_RULES[2:]:
        if any(k in q for k in keywords):
            return intent
    # 兜底前：指代 + 动作词组合推断，抓省略口语表达
    return _infer_by_refer(q) or "chitchat"


def extract_entities(question: str) -> dict:
    entities: dict = {"order_no": None, "products": [], "time": None}

    m = ORDER_NO_RE.search(question)
    if m:
        entities["order_no"] = m.group(0)

    for p in db.list_products():
        if (p["name"] in question or p["category"] in question
                or any(tag in question for tag in p["tags"])):
            entities["products"].append(p["name"])
    entities["products"] = list(dict.fromkeys(entities["products"]))

    for time_word in ["上周", "昨天", "前天", "今天", "最近", "本周"]:
        if time_word in question:
            entities["time"] = time_word
            break
    return entities


def sentiment(question: str) -> dict:
    strong = sum(1 for w in STRONG_NEG if w in question)
    weak = sum(1 for w in WEAK_NEG if w in question)
    pos = sum(1 for w in POS_WORDS if w in question)

    if strong >= 1 or weak >= 2:
        return {"polarity": "negative", "intensity": "strong", "score": min(strong + weak, 5)}
    if weak == 1:
        return {"polarity": "negative", "intensity": "normal", "score": 2}
    if pos >= 1:
        return {"polarity": "positive", "intensity": "normal", "score": 4}
    return {"polarity": "neutral", "intensity": "normal", "score": 3}


def parse(question: str) -> dict:
    intent = classify(question)
    entities = extract_entities(question)
    sent = sentiment(question)
    return {"intent": intent, "entities": entities, "sentiment": sent}
