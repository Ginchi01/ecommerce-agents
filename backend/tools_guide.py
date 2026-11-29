# -*- coding: utf-8 -*-
"""导购工具：商品检索、双品参数对比、预算/用途推荐。

推荐兜底原则：筛选为空时保留用户要的类目，显式给出最接近的一款，
不静默换成其他类目商品（B5）。
"""
import re

import db

PRICE_RANGE_RE = re.compile(r"(\d+)\s*[-~到至]\s*(\d+)\s*元")
PRICE_MAX_RE = re.compile(r"(\d+)\s*元(以下|以内|左右)")

# 类目词典：用于从整句里抽取类目词，避免把整句当 SQL 关键词（B6）
CATEGORY_WORDS = [
    "耳机", "显示器", "键盘", "空调", "洗衣机", "笔记本", "扫地机器人", "扫地机",
    "冲锋衣", "跑步鞋", "跑鞋", "坚果", "咖啡豆", "充电宝", "外设", "食品",
]

# 类目词典 → 商品表 category 字段的归一映射
CATEGORY_ALIAS = {
    "扫地机": "清洁电器",
    "扫地机器人": "清洁电器",
    "跑鞋": "服饰",
    "跑步鞋": "服饰",
    "坚果": "食品",
    "咖啡豆": "食品",
    "键盘": "外设",
}


def extract_budget(question: str) -> tuple[float | None, float | None]:
    m = PRICE_RANGE_RE.search(question)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = PRICE_MAX_RE.search(question)
    if m:
        return None, float(m.group(1))
    if "几百" in question:
        return None, 500
    if "几千" in question:
        return 1000, None
    return None, None


def extract_category(question: str, entities: list[str] = None) -> str | None:
    """从问题里抽取类目词；优先实体命中，其次类目词典。返回商品表 category 口径。"""
    entities = entities or []
    for ent in entities:
        for w in CATEGORY_WORDS:
            if w in ent:
                return CATEGORY_ALIAS.get(w, w)
    for w in CATEGORY_WORDS:
        if w in question:
            return CATEGORY_ALIAS.get(w, w)
    return None


def search_products(keyword: str = None, category: str = None,
                    min_price: float = None, max_price: float = None) -> list[dict]:
    return db.list_products(category=category, keyword=keyword,
                            min_price=min_price, max_price=max_price)


def compare_products(names: list[str]) -> dict:
    products = []
    for name in names:
        for p in db.list_products():
            if p["name"] == name or name in p["name"]:
                products.append(p)
                break
    products = products[:2]
    if len(products) < 2:
        return {"ok": False, "message": "需要指定两款商品才能对比。", "products": products}

    spec_keys = sorted({k for p in products for k in p["specs"].keys()})
    table = []
    for key in spec_keys:
        table.append({"key": key, "values": [p["specs"].get(key, "—") for p in products]})
    return {"ok": True, "products": products, "table": table}


def _score(p: dict, max_sales: int) -> float:
    rating_part = p["rating"] / 5 * 0.6
    sales_part = p["sales"] / max_sales * 0.4
    return round(rating_part + sales_part, 4)


def recommend(category: str, min_price: float = None, max_price: float = None, top: int = 3) -> dict:
    """按类目 + 价格打分推荐。

    返回 {"products": [...], "nearest": 最接近款或 None, "category": 类目词}。
    价格区间内无货时，不在全库静默换类目；改从同类目里取评分销量最高的一款作为最接近建议。
    """
    candidates = db.list_products(category=category, min_price=min_price, max_price=max_price)
    nearest = None

    if not candidates and category:
        same_cat = db.list_products(category=category)
        if same_cat:
            max_sales_all = max((p["sales"] for p in same_cat), default=1) or 1
            nearest = sorted(same_cat, key=lambda p: _score(p, max_sales_all), reverse=True)[0]

    max_sales = max((p["sales"] for p in candidates), default=1) or 1
    ranked = sorted(candidates, key=lambda p: _score(p, max_sales), reverse=True)
    for p in ranked:
        p["recommend_score"] = _score(p, max_sales)

    return {"products": ranked[:top], "nearest": nearest, "category": category}
