# -*- coding: utf-8 -*-
"""NL2SQL 模板填充、时间槽位与拒答测试。"""
import nl2sql


def test_total_sales_template():
    r = nl2sql.run("总销售额多少")
    assert r["intent"] == "total_sales"
    assert "SUM(amount)" in r["sql"]
    assert len(r["rows"]) >= 1


def test_refund_rate_with_month_filter():
    """B1：退货率模板补 where 占位，带月份参数不再 500。"""
    r = nl2sql.run("11月退货率多少")
    assert r["intent"] == "refund_rate"
    assert "WHERE" in r["sql"]
    assert r["params"] == ["2026-11%"]


def test_refund_not_misrouted_to_order_count():
    """B2：问退货单数不应错走订单总量。"""
    r = nl2sql.run("退货多少单")
    assert r["intent"] == "refund_rate"


def test_relative_time_last_month():
    """B3：上个月应生成时间过滤条件。"""
    r = nl2sql.run("上个月销售额多少")
    assert r["intent"] == "total_sales"
    assert "WHERE" in r["sql"]
    assert r["params"]


def test_unknown_question_refused():
    """B4：听不懂的问题返回 unknown 并给提示，不臆造报表。"""
    r = nl2sql.run("随便说点什么")
    assert r["intent"] == "unknown"
    assert r["sql"] == ""
    assert "销售额" in r["summary"]


def test_offtopic_refused():
    r = nl2sql.run("最近电影票房排行")
    assert r["intent"] == "unknown"
