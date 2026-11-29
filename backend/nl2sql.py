# -*- coding: utf-8 -*-
"""NL2SQL：自然语言映射到预定义只读 SQL 模板，槽位受控填充，禁止拼接用户原文。

预置分析口径：总销售额、订单量、类目分布、热销商品、每日趋势、城市分布、退货占比、客单价。
未识别问题返回 unknown，由上层给出口径提示，不臆造报表。
"""
import datetime
import re

import db

# 模板：{where} 由受控时间条件填充
TEMPLATES = {
    "total_sales": {
        "label": "总销售额",
        "sql": "SELECT COALESCE(SUM(amount), 0) AS value FROM orders {where}",
        "unit": "元",
    },
    "order_count": {
        "label": "订单总量",
        "sql": "SELECT COUNT(*) AS value FROM orders {where}",
        "unit": "单",
    },
    "category_sales": {
        "label": "类目销售分布",
        "sql": "SELECT category AS 类目, COUNT(*) AS 订单量, SUM(amount) AS 销售额 FROM orders {where} GROUP BY category ORDER BY 销售额 DESC",
    },
    "top_products": {
        "label": "热销商品 Top",
        "sql": "SELECT product_name AS 商品, SUM(quantity) AS 销量, SUM(amount) AS 销售额 FROM orders {where} GROUP BY product_name ORDER BY 销售额 DESC LIMIT 5",
    },
    "daily_trend": {
        "label": "每日销售趋势",
        "sql": "SELECT order_date AS 日期, COUNT(*) AS 订单量, SUM(amount) AS 销售额 FROM orders {where} GROUP BY order_date ORDER BY order_date",
    },
    "city_distribution": {
        "label": "城市订单分布",
        "sql": "SELECT city AS 城市, COUNT(*) AS 订单量, SUM(amount) AS 销售额 FROM orders {where} GROUP BY city ORDER BY 订单量 DESC",
    },
    "refund_rate": {
        "label": "退货/取消占比",
        "sql": "SELECT SUM(CASE WHEN status IN ('退货中','已取消') THEN 1 ELSE 0 END) AS 退款单, COUNT(*) AS 总单量 FROM orders {where}",
    },
    "avg_order": {
        "label": "客单价",
        "sql": "SELECT ROUND(AVG(amount), 2) AS value FROM orders {where}",
        "unit": "元",
    },
}

# 顺序与权重：退货类专属词前置，避免被通用量词（多少单）抢走；
# 检测时再按“命中关键词最长优先”二次仲裁。
INTENT_KEYWORDS = [
    ("refund_rate", ["退货率", "退款率", "售后比例", "退货单", "退款单", "退货", "退款", "取消"]),
    ("total_sales", ["销售额", "营业额", "gmv", "卖了多少", "营收", "流水"]),
    ("order_count", ["订单量", "订单数", "成交单量", "下单数"]),
    ("category_sales", ["类目", "品类", "分类", "哪类卖", "品类分布"]),
    ("top_products", ["热销", "畅销", "top", "最好卖", "排行", "爆款", "卖得最好", "最赚钱", "哪个商品", "哪款商品"]),
    ("daily_trend", ["趋势", "每天", "走势", "按天", "近期变化", "日销"]),
    ("city_distribution", ["城市", "地区", "哪里", "地域", "省份"]),
    ("avg_order", ["客单价", "平均每单", "单笔均价", "人均消费"]),
]

MONTH_RE = re.compile(r"(\d{1,2})\s*月")
RECENT_DAYS_RE = re.compile(r"最近\s*(\d+)\s*天")

# 明显离题领域词：命中直接拒答，不套经营报表模板
OFFTOPIC_WORDS = ["电影", "股票", "天气", "笑话", "诗", "机票", "航班", "彩票", "汇率", "球赛", "综艺"]

UNKNOWN_HINT = (
    "我目前可以回答这几类经营问题：总销售额、订单量、类目销售分布、热销商品排行、"
    "每日销售趋势、城市订单分布、退货/取消占比、客单价。换个相关的问法试试。"
)


def detect_intent(question: str) -> str | None:
    """最长关键词优先；未命中返回 None（unknown），不再兜底到类目分布。"""
    q = question.lower()
    if any(w in q for w in OFFTOPIC_WORDS):
        return None
    best_intent: str | None = None
    best_len = 0
    for intent, keywords in INTENT_KEYWORDS:
        for k in keywords:
            if k in q and len(k) > best_len:
                best_intent, best_len = intent, len(k)
    return best_intent


def _where_clause(question: str) -> tuple[str, list]:
    """受控时间过滤：数字月份 / 上个月 / 最近 N 天 / 今年，全部参数化，不拼接原文。"""
    today = datetime.date.today()

    m = RECENT_DAYS_RE.search(question)
    if m:
        days = int(m.group(1))
        start = (today - datetime.timedelta(days=days)).isoformat()
        return "WHERE order_date >= ?", [start]

    if "今年" in question:
        return "WHERE order_date LIKE ?", [f"{today.year}-%"]

    if "上个月" in question or "上月" in question:
        first_this = today.replace(day=1)
        last_month = first_this - datetime.timedelta(days=1)
        month_prefix = last_month.strftime("%Y-%m")
        return "WHERE order_date LIKE ?", [f"{month_prefix}%"]

    m = MONTH_RE.search(question)
    if m:
        month = int(m.group(1))
        prefix = f"{today.year}-{month:02d}"
        return "WHERE order_date LIKE ?", [f"{prefix}%"]

    return "", []


def run(question: str) -> dict:
    intent = detect_intent(question)

    # 未识别：不执行 SQL，回提示话术，避免无中生有
    if intent is None:
        return {
            "intent": "unknown",
            "label": "未识别",
            "sql": "",
            "params": [],
            "rows": [],
            "summary": UNKNOWN_HINT,
        }

    tpl = TEMPLATES[intent]
    where, params = _where_clause(question)
    sql = tpl["sql"].format(where=where)
    rows = db.query_orders(sql, params)

    summary = _summarize(intent, tpl, rows)
    return {
        "intent": intent,
        "label": tpl["label"],
        "sql": sql,
        "params": params,
        "rows": rows,
        "summary": summary,
    }


def _summarize(intent: str, tpl: dict, rows: list[dict]) -> str:
    if not rows:
        return "当前条件下暂无数据。"
    if "unit" in tpl:
        value = rows[0].get("value", 0)
        return f"{tpl['label']}：{value} {tpl['unit']}"
    if intent == "refund_rate":
        r = rows[0]
        total = r.get("总单量", 0)
        refunded = r.get("退款单", 0)
        rate = round(refunded / total * 100, 1) if total else 0
        return f"退款/取消 {refunded} 单，共 {total} 单，占比 {rate}%"
    head = rows[:3]
    parts = []
    for r in head:
        name = next(iter(r.values()))
        parts.append(str(name))
    return f"{tpl['label']}：共 {len(rows)} 个分组，前列为 {', '.join(parts)}。"
