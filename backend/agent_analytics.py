# -*- coding: utf-8 -*-
"""数据分析 Agent：自然语言查询 → 受控 SQL 模板 → 报表结果。"""
import cache
import db
import nl2sql


def handle(conv_id: str, user: dict, question: str,
           injection_flagged: bool = False) -> dict:
    cached = cache.get("analytics", question)
    if cached is None:
        result = nl2sql.run(question)
        cached = {
            "intent": result["intent"], "label": result["label"],
            "sql": result["sql"], "rows": result["rows"], "reply": result["summary"],
        }
        cache.set_("analytics", question, cached)

    columns = list(cached["rows"][0].keys()) if cached["rows"] else []
    tool_calls = [{
        "tool": "nl2sql",
        "label": cached["label"],
        "result": f"SQL 已执行，返回 {len(cached['rows'])} 行",
    }]

    db.add_message(conv_id, "user", question, cached["intent"], {}, "neutral")
    assistant_id = db.add_message(
        conv_id, "assistant", cached["reply"], cached["intent"], {}, "neutral",
        sources=[], tool_calls=tool_calls,
    )
    db.add_analytics_query(user["id"], question, cached["intent"], cached["sql"], cached["reply"])
    db.touch_conversation(conv_id, title=question[:24], intent=cached["intent"], sentiment="neutral")

    return {
        "message_id": assistant_id,
        "reply": cached["reply"],
        "intent": cached["intent"],
        "label": cached["label"],
        "sql": cached["sql"],
        "columns": columns,
        "rows": cached["rows"],
        "tool_calls": tool_calls,
    }


def dashboard(user_id: int) -> dict:
    """看板核心指标聚合。"""
    sales = db.query_orders("SELECT COALESCE(SUM(amount),0) AS v FROM orders")[0]["v"]
    orders = db.query_orders("SELECT COUNT(*) AS v FROM orders")[0]["v"]
    avg = db.query_orders("SELECT COALESCE(ROUND(AVG(amount),2),0) AS v FROM orders")[0]["v"]
    refund = db.query_orders(
        "SELECT SUM(CASE WHEN status IN ('退货中','已取消') THEN 1 ELSE 0 END) AS v FROM orders"
    )[0]["v"]
    refund_rate = round(refund / orders * 100, 1) if orders else 0
    return {
        "total_sales": sales,
        "order_count": orders,
        "avg_order": avg,
        "refund_rate": refund_rate,
    }
