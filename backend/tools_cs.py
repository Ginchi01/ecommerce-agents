# -*- coding: utf-8 -*-
"""客服工具集：订单查询、物流跟踪、退换货登记、政策检索、商品咨询。

退换货受规则引擎约束：归属校验 → 幂等检查 → 状态分支 → 期限判断 → 高价值转人工。
阈值来自 config（F6）；关键写入包事务（B4）；同单 24h 内不重复建售后单（B3）。
"""
import datetime
import uuid

import config
import db
import rag

HIGH_VALUE_THRESHOLD = config.HIGH_VALUE_THRESHOLD
RETURN_DAYS = config.RETURN_DAYS


def query_order(order_no: str, user_id: int) -> dict:
    order = db.get_order(order_no)
    if not order:
        return {"ok": False, "message": f"未找到订单 {order_no}，请核对订单号后重试。"}
    if order["user_id"] != user_id:  # A3 横向越权校验
        return {"ok": False, "message": "该订单不属于当前账号，无法查询。"}
    return {"ok": True, "order": _order_card(order)}


def list_my_orders(user_id: int) -> list[dict]:
    return [_order_card(o) for o in db.list_orders(user_id)]


def track_logistics(order_no: str, user_id: int) -> dict:
    order = db.get_order(order_no)
    if not order:
        return {"ok": False, "message": f"未找到订单 {order_no}。"}
    if order["user_id"] != user_id:  # A3 横向越权校验
        return {"ok": False, "message": "该订单不属于当前账号。"}
    return {"ok": True, "order": _order_card(order), "logistics": order["logistics"]}


def apply_refund(order_no: str, reason: str, user_id: int) -> dict:
    """退换货登记规则校验，返回受理结论与所需动作。"""
    order = db.get_order(order_no)
    if not order:
        return {"ok": False, "action": "rejected", "message": f"未找到订单 {order_no}，请先确认订单号。"}
    if order["user_id"] != user_id:  # A3 横向越权校验
        return {"ok": False, "action": "rejected", "message": "该订单不属于当前账号，无法提交售后。"}

    # B3 幂等：24h 内已登记过售后，直接返回既有结论，不重复建单
    existing = db.find_aftersale(order_no, within_hours=24)
    if existing:
        return {
            "ok": True,
            "action": existing["action"],
            "order": _order_card(order),
            "aftersale_no": existing.get("aftersale_no"),
            "message": "该订单已在售后流程中，请勿重复提交，仓库签收后会按流程处理退款。",
        }

    status = order["status"]
    if status == "已取消":
        return {"ok": False, "action": "rejected", "order": _order_card(order),
                "message": "该订单已取消，无需再提交售后。"}
    if status == "退货中":
        return {"ok": True, "action": "self_service", "order": _order_card(order),
                "message": "该订单已在退货流程中，请等待仓库签收后退款。"}

    # 期限判断
    try:
        order_date = datetime.date.fromisoformat(order["order_date"])
        age = (datetime.date.today() - order_date).days
    except ValueError:
        age = 0
    if age > RETURN_DAYS:
        return {"ok": False, "action": "need_human", "order": _order_card(order),
                "message": f"该订单已超过 {RETURN_DAYS} 天受理期限，已为你转接人工客服核实特殊情况。"}

    # 待发货：事务内取消退款并登记售后单
    if status == "待发货":
        with db.transaction() as conn:
            conn.execute("UPDATE orders SET status='退货中' WHERE order_no=?", (order_no,))
            aftersale_no = "AS" + uuid.uuid4().hex[:10].upper()
            conn.execute(
                "INSERT INTO aftersale (order_no, account_id, action, reason, aftersale_no) "
                "VALUES (?,?,?,?,?)",
                (order_no, user_id, "self_service", reason, aftersale_no),
            )
        return {"ok": True, "action": "self_service", "aftersale_no": aftersale_no,
                "order": _order_card(db.get_order(order_no)),
                "message": "订单尚未发货，已为你提交取消退款申请，款项将原路退回。"}

    # 高价值订单转人工确认
    if order["amount"] >= HIGH_VALUE_THRESHOLD:
        return {"ok": False, "action": "need_human", "order": _order_card(order),
                "message": f"该订单金额较高（≥{HIGH_VALUE_THRESHOLD:g} 元），需人工客服核实后办理，已为你登记转接。"}

    # 普通已完成/配送中订单：事务内自助登记退货
    aftersale_no = "AS" + uuid.uuid4().hex[:10].upper()
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET status='退货中' WHERE order_no=?", (order_no,))
        conn.execute(
            "INSERT INTO aftersale (order_no, account_id, action, reason, aftersale_no) "
            "VALUES (?,?,?,?,?)",
            (order_no, user_id, "self_service", reason, aftersale_no),
        )
    return {
        "ok": True,
        "action": "self_service",
        "aftersale_no": aftersale_no,
        "order": _order_card(db.get_order(order_no)),
        "message": "退货申请已提交。请按退货地址寄回商品，仓库签收验收无误后 1-3 个工作日内退款；质量问题运费由商家承担，个人原因退货运费险按保单理赔。",
        "reason": reason,
    }


def policy_search(question: str) -> dict:
    hits = rag.search(question)
    return {"hits": hits}


def product_query(keyword: str) -> dict:
    products = db.list_products(keyword=keyword)
    return {"products": products[:6]}


def _order_card(order: dict) -> dict:
    return {
        "order_no": order["order_no"],
        "product_name": order["product_name"],
        "category": order["category"],
        "amount": order["amount"],
        "quantity": order["quantity"],
        "status": order["status"],
        "order_date": order["order_date"],
        "city": order["city"],
        "logistics": order["logistics"],
    }
