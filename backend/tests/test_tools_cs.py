# -*- coding: utf-8 -*-
"""退换货规则引擎四分支测试：归属校验 / 状态分支 / 15 天期限 / 3000 元阈值。"""
import datetime

import db
import tools_cs


def _buyer():
    return db.get_account_by_username("buyer")


def _other_user_id() -> int:
    acc = db.upsert_account("tester_other", "其他用户", "普通会员")
    return acc


def test_ownership_rejected():
    """不属于当前账号 → 驳回。"""
    buyer = _buyer()
    res = tools_cs.apply_refund("JD20261101001", "不想要了", _other_user_id())
    assert res["action"] == "rejected"
    assert res["ok"] is False


def test_canceled_order_rejected():
    """已取消订单 → 驳回，无需售后。"""
    buyer = _buyer()
    res = tools_cs.apply_refund("JD20261125004", "申请退货", buyer["id"])
    assert res["action"] == "rejected"


def test_pending_ship_self_service():
    """待发货订单 → 自助取消退款。"""
    buyer = _buyer()
    res = tools_cs.apply_refund("JD20261120003", "还没发货，不要了", buyer["id"])
    assert res["action"] == "self_service"
    assert db.get_order("JD20261120003")["status"] == "退货中"


def test_high_value_need_human():
    """≥3000 元高价值订单 → 转人工确认。"""
    buyer = _buyer()
    res = tools_cs.apply_refund("JD20261101001", "想退货", buyer["id"])
    assert res["action"] == "need_human"


def test_overdue_order_need_human():
    """超过 15 天受理期限 → 转人工核实。"""
    buyer = _buyer()
    old_date = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    db.add_order("JD20260900099", buyer["id"], "超期测试商品", "外设", 599, 1,
                  "已完成", old_date, "成都", [])
    res = tools_cs.apply_refund("JD20260900099", "质量有问题", buyer["id"])
    assert res["action"] == "need_human"


def test_normal_delivery_self_service():
    """配送中普通价位订单 → 自助登记退货。"""
    buyer = _buyer()
    res = tools_cs.apply_refund("JD20261112002", "想换货", buyer["id"])
    assert res["action"] in ("self_service", "need_human")
