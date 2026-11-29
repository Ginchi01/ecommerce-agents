# -*- coding: utf-8 -*-
"""导购推荐价格过滤与类目保留测试。"""
import tools_guide


def test_recommend_price_filter():
    """500 元以内的耳机，推荐结果全部不超预算。"""
    res = tools_guide.recommend("耳机", max_price=500, top=3)
    assert res["products"], "应有 500 元内耳机"
    for p in res["products"]:
        assert p["price"] <= 500


def test_recommend_keeps_category_when_empty():
    """B5：预算内无货时不静默换类目，同类目取最接近款。"""
    res = tools_guide.recommend("耳机", min_price=1200, max_price=1400)
    # 该价位无耳机；若有最接近款，必须仍是耳机类目
    if res["nearest"]:
        assert res["nearest"]["category"] == "耳机"
    assert all(p["category"] == "耳机" for p in res["products"])


def test_search_price_range():
    products = tools_guide.search_products(category="外设", max_price=300)
    assert products
    for p in products:
        assert p["price"] <= 300
        assert p["category"] == "外设"


def test_extract_category_from_question():
    assert tools_guide.extract_category("推荐一款降噪耳机") == "耳机"
    assert tools_guide.extract_category("看看机械键盘") == "外设"
    assert tools_guide.extract_category("扫地机器人怎么样") == "清洁电器"
