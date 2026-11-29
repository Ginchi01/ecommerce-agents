# -*- coding: utf-8 -*-
"""种子数据初始化：账号、商品、政策切片、演示订单与平台历史报表订单。"""
import json
import datetime
from pathlib import Path

import db
import rag

DATA_DIR = Path(__file__).resolve().parent / "data"

CITIES = ["北京", "上海", "广州", "深圳", "成都", "重庆"]
STATUS_CYCLE = ["已完成", "已完成", "已完成", "已完成", "已完成",
                "已完成", "配送中", "待发货", "退货中", "已取消"]


def init_seed() -> None:
    if db.list_products():
        return

    # 账号
    accounts = json.loads((DATA_DIR / "seed_accounts.json").read_text(encoding="utf-8"))
    buyer_id = None
    for acc in accounts:
        aid = db.upsert_account(acc["username"], acc["display_name"], acc["level"],
                                tenant_id=acc.get("tenant_id", 1))
        if acc["username"] == "buyer":
            buyer_id = aid

    # 商品
    products = json.loads((DATA_DIR / "seed_products.json").read_text(encoding="utf-8"))
    for p in products:
        db.add_product(p["name"], p["category"], p["price"], p["rating"], p["stock"],
                        p["sales"], p["tags"], p["specs"], p["description"])

    # 政策切片索引
    rag.index_seed_policies()

    # 演示订单（绑定买家账号）
    demo_orders = json.loads((DATA_DIR / "seed_orders_demo.json").read_text(encoding="utf-8"))
    for o in demo_orders:
        db.add_order(o["order_no"], buyer_id, o["product_name"], o["category"], o["amount"],
                     o["quantity"], o["status"], o["order_date"], o["city"], o["logistics"])

    # 平台历史报表订单（确定性生成，user_id=0 表示平台演示数据）
    _generate_history_orders(products)

    # 演示客服会话与售后工单（便于演示工单台账视图，状态：pending/processing/resolved）
    demo_tickets = [
        ("cs-demo-001", "耳机收到后无法开机，要求退货并赔付", "high", "pending", "negative"),
        ("cs-demo-002", "订单物流多日未更新，催促核实并跟进", "normal", "processing", "neutral"),
    ]
    for conv_id, summary, priority, status, sentiment in demo_tickets:
        db.create_conversation(conv_id, buyer_id, "cs", summary[:24])
        ticket_id = db.add_ticket(conv_id, summary, priority, sentiment)
        if status != "pending":
            db.update_ticket(ticket_id, status)


def _generate_history_orders(products: list[dict]) -> None:
    start = datetime.date(2026, 10, 1)
    for i in range(40):
        p = products[i % len(products)]
        day = start + datetime.timedelta(days=i % 57)
        quantity = 1 if i % 2 == 0 else 2
        status = STATUS_CYCLE[i % len(STATUS_CYCLE)]
        amount = round(p["price"] * quantity, 2)
        order_no = f"JD2026{1000 + i:06d}"
        db.add_order(
            order_no, 0, p["name"], p["category"], amount, quantity,
            status, day.isoformat(), CITIES[i % len(CITIES)],
            [{"time": f"{day.isoformat()} 10:00", "node": "历史订单记录"}],
        )
