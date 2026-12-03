"""R02 P3：财务执行明细（回款/开票/质保金到期）N08 定向回归。
角色口径：finance.read/write/retention.manage = LEADER + FINANCE；ASSISTANT/SALES/ADMIN 无权。"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

pytestmark = pytest.mark.django_db

from apps.contracts.models import InvoiceEntry, OrderConfirmation, PaymentEntry, RetentionPlan
from apps.performances.models import Performance

# 业务日期固定为 2026-12-02（到期分桶/未来日期断言基于该日期；不随运行当天漂移）
BIZ_TODAY = date(2026, 12, 2)


@pytest.fixture(autouse=True)
def frozen_biz_date(monkeypatch):
    from apps.contracts import finance

    monkeypatch.setattr(finance, "biz_date", lambda: BIZ_TODAY)
    return BIZ_TODAY


def make_order(a, base, entity=None, customer=None, amount="100000.00", ref="", reason="", confirm=True):
    ent = entity or base["ents"][0]
    cust = customer or base["accs"][0]
    proj = base["p_sales"]
    r = a.post("/api/order-confirmations/", {
        "project": proj.id, "legal_entity": ent.id, "customer": cust.id, "basis": "CONTRACT",
        "order_ref": ref, "signed_on": "2026-12-01", "contract_amount": amount, "reason": reason,
        "confirm_now": confirm,
    }, format="json")
    assert r.status_code == 201, r.json()
    return r.json()


def fin(f, order_id):
    r = f.get(f"/api/orders/{order_id}/finance/")
    assert r.status_code == 200, r.json()
    return r.json()


# ============================================================ N08-01 回款/开票独立统计
def test_N08_01_advance_and_invoice_are_independent(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="F-100", reason="x")
    r = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "30000.00", "received_on": "2026-12-02", "receipt_ref": "SK-1", "request_id": "p3-n08-1a"}, format="json")
    assert r.status_code == 201, r.json()
    r = f.post(f"/api/orders/{o['id']}/invoices/", {"kind": "VAT", "invoice_number": "INV-1", "issued_on": "2026-12-02", "gross_amount": "50000.00", "request_id": "p3-n08-1b"}, format="json")
    assert r.status_code == 201, r.json()
    d = fin(f, o["id"])
    assert Decimal(d["receivable"]) == Decimal("100000.00")
    assert Decimal(d["received"]) == Decimal("30000.00") and Decimal(d["unreceived"]) == Decimal("70000.00")
    assert Decimal(d["invoiced"]) == Decimal("50000.00") and Decimal(d["uninvoiced"]) == Decimal("50000.00")
    assert not d["over_received"] and not d["over_invoiced"]
    # 开票绝不等于回款：再登记回款 20000 → 实收 50000，开票不变
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "20000.00", "received_on": "2026-12-02", "request_id": "p3-n08-1c"}, format="json")
    d = fin(f, o["id"])
    assert Decimal(d["received"]) == Decimal("50000.00") and Decimal(d["invoiced"]) == Decimal("50000.00")


def test_N08_01_pending_base_not_zero(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount=None, ref="F-NOBASE", reason="x", confirm=True)
    d = fin(f, o["id"])
    assert d["receivable"] is None and d["unreceived"] is None  # 待补充，不视作 0
    # 无基数仍可登记真实回款事实
    r = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "1000.00", "received_on": "2026-12-02", "request_id": "p3-n08-1d"}, format="json")
    assert r.status_code == 201
    d = fin(f, o["id"])
    assert Decimal(d["received"]) == Decimal("1000.00") and d["receivable"] is None
    # 无基数不能设置质保金（不伪造金额）
    r2 = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "due_on": "2027-01-15", "request_id": "p3-n08-1e"}, format="json")
    assert r2.status_code == 400 and "待补充" in str(r2.json())


# ============================================================ N08-02 质保金与到期筛选
def test_N08_02_retention_plan_and_due_buckets(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="F-R1", reason="x")
    r = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "due_on": "2026-12-05", "request_id": "p3-n08-2a"}, format="json")
    assert r.status_code == 201, r.json()
    d = fin(f, o["id"])
    plan = d["retention"]["plans"][0]
    assert Decimal(plan["amount"]) == Decimal("10000.00") and Decimal(plan["basis_gross"]) == Decimal("100000.00")
    assert plan["due_status"] == "7d"  # 2026-12-02 + 3 天
    # 分两次质保到账：计入总实收一次、计划未收归零 → 已收清
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "6000.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p3-n08-2b"}, format="json")
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "4000.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p3-n08-2c"}, format="json")
    d = fin(f, o["id"])
    plan = d["retention"]["plans"][0]
    assert Decimal(d["received"]) == Decimal("10000.00")  # 质保到账计入总实收一次
    assert Decimal(plan["received"]) == Decimal("10000.00") and Decimal(plan["unreceived"]) == Decimal("0")
    assert plan["due_status"] == "cleared" and plan["status"] == "CLOSED"
    # 已收清计划不可再质保到账（计划已关闭 → 400 计划失效）
    r = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "1.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p3-n08-2d"}, format="json")
    assert r.status_code == 400 and "计划" in str(r.json())


def test_N08_02_due_filters_overdue_today_7_30(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    today = date(2026, 12, 2)
    specs = [("F-D1", today - timedelta(days=4), "overdue"), ("F-D2", today, "today"), ("F-D3", today + timedelta(days=3), "7d"),
             ("F-D4", today + timedelta(days=18), "30d"), ("F-D5", today + timedelta(days=75), "later")]
    for ref, due, _st in specs:
        o = a.post("/api/order-confirmations/", {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "customer": base["accs"][0].id,
                                                 "basis": "CONTRACT", "order_ref": ref, "signed_on": "2026-12-01", "contract_amount": "100000.00",
                                                 "reason": "x", "confirm_now": True}, format="json").json()
        f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "due_on": due.isoformat(), "request_id": f"p3-n08-2{ref[-2:]}"}, format="json")
    d = f.get("/api/finance/retention-due/?due=all").json()
    assert d["today"] == "2026-12-02"
    rows = {r["order_ref"]: r["due_status"] for r in d["rows"]}
    assert rows == {"F-D1": "overdue", "F-D2": "today", "F-D3": "7d", "F-D4": "30d", "F-D5": "later"}, rows
    # P4.1：overdue 与 today 分开统计与筛选
    assert d["buckets"]["overdue"]["count"] == 1 and d["buckets"]["overdue"]["amount"] == "10000.00"
    assert d["buckets"]["today"]["count"] == 1 and d["buckets"]["today"]["amount"] == "10000.00"
    assert d["buckets"]["7d"]["count"] == 1 and d["buckets"]["30d"]["count"] == 1
    # 筛选
    d7 = f.get("/api/finance/retention-due/?due=7d").json()
    assert [r["order_ref"] for r in d7["rows"]] == ["F-D3"]
    ov = f.get("/api/finance/retention-due/?due=overdue").json()
    assert {r["order_ref"] for r in ov["rows"]} == {"F-D1"}
    td = f.get("/api/finance/retention-due/?due=today").json()
    assert {r["order_ref"] for r in td["rows"]} == {"F-D2"}
    # 已收清不入工作台（CLOSED 计划不在 ACTIVE 集合）
    o6 = make_order(a, base, amount="100000.00", ref="F-D6", reason="x")
    f.post(f"/api/orders/{o6['id']}/retentions/", {"ratio": "0.10", "due_on": "2027-06-01", "request_id": "p3-n08-2d6"}, format="json")
    plan = fin(f, o6["id"])["retention"]["plans"][0]
    f.post(f"/api/orders/{o6['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "10000.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p3-n08-2e6"}, format="json")
    d = f.get("/api/finance/retention-due/?q=F-D6").json()
    assert d["rows"] == [] and d["total"] == 0


# ============================================================ N08-03 冲销/重复/超收/未来日期
def test_N08_03_reversals_and_guards(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="F-RV", reason="x")
    p = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "30000.00", "received_on": "2026-12-02", "receipt_ref": "RV-1", "request_id": "p3-n08-3a"}, format="json").json()
    inv = f.post(f"/api/orders/{o['id']}/invoices/", {"invoice_number": "RV-INV", "issued_on": "2026-12-02", "gross_amount": "50000.00", "request_id": "p3-n08-3b"}, format="json").json()
    # 幂等重放
    r2 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "30000.00", "received_on": "2026-12-02", "receipt_ref": "RV-1", "request_id": "p3-n08-3a"}, format="json")
    assert r2.status_code == 200 and r2.json()["id"] == p["id"]
    # 重复凭据 409
    r3 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "1.00", "received_on": "2026-12-02", "receipt_ref": "rv-1", "request_id": "p3-n08-3c"}, format="json")
    assert r3.status_code == 409
    # 未来到账日期 400
    r4 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "1.00", "received_on": "2027-01-01", "request_id": "p3-n08-3d"}, format="json")
    assert r4.status_code == 400 and "未来" in str(r4.json())
    # 超收无说明 409；有说明 201
    r5 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "80000.00", "received_on": "2026-12-02", "request_id": "p3-n08-3e"}, format="json")
    assert r5.status_code == 409 and "超收" in str(r5.json())
    r6 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "80000.00", "received_on": "2026-12-02", "over_reason": "客户多付将退还（测试）", "request_id": "p3-n08-3f"}, format="json")
    assert r6.status_code == 201, r6.json()
    d = fin(f, o["id"])
    assert d["over_received"] and Decimal(d["unreceived"]) == Decimal("-10000.00")
    # 冲销回款：原 ADVANCE 30000 void → 实收仅剩 80000（RECEIPT）；反向凭证存在且不双算
    rv = f.post(f"/api/finance/payments/{p['id']}/reverse/", {"reason": "登记错误（测试）"}, format="json")
    assert rv.status_code == 200, rv.json()
    d = fin(f, o["id"])
    assert Decimal(d["received"]) == Decimal("80000.00") and Decimal(d["unreceived"]) == Decimal("20000.00")
    pe = PaymentEntry.objects.get(pk=p["id"])
    assert pe.void and PaymentEntry.objects.filter(reversal_of=pe, is_reversal=True).count() == 1
    # 重复冲销 409；反向凭证不可再冲销
    assert f.post(f"/api/finance/payments/{p['id']}/reverse/", {"reason": "x"}, format="json").status_code == 409
    rev_entry = PaymentEntry.objects.get(reversal_of=pe, is_reversal=True)
    assert f.post(f"/api/finance/payments/{rev_entry.id}/reverse/", {"reason": "x"}, format="json").status_code == 409
    # 冲红开票
    rv2 = f.post(f"/api/finance/invoices/{inv['id']}/reverse/", {"reason": "开票错误（测试）"}, format="json")
    assert rv2.status_code == 200
    d = fin(f, o["id"])
    assert Decimal(d["invoiced"]) == Decimal("0") and d["uninvoiced"] == "100000.00"
    assert InvoiceEntry.objects.get(pk=inv["id"]).void
    # 有资金事实的订单撤销被受控阻断（负责人也无权直接撤销）
    l = client_for("leader")
    assert l.post(f"/api/order-confirmations/{o['id']}/revoke/", {"reason": "x"}, format="json").status_code == 409


def test_N08_03_cross_contract_and_draft_guards(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o1 = make_order(a, base, amount="100000.00", ref="F-X1", reason="x")
    o2 = make_order(a, base, amount="50000.00", ref="F-X2", reason="x")
    plan1 = f.post(f"/api/orders/{o1['id']}/retentions/", {"ratio": "0.10", "request_id": "p3-n08-3x1"}, format="json").json()["finance"]["retention"]["plans"][0]
    # 跨合同计划 → 400
    r = f.post(f"/api/orders/{o2['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "1.00", "received_on": "2026-12-02", "retention_plan": plan1["id"], "request_id": "p3-n08-3x2"}, format="json")
    assert r.status_code == 400 and "计划" in str(r.json())
    # 默认替代旧计划（单计划口径）；多到期段用 replace=false 追加，合计不超过应收
    f.post(f"/api/orders/{o1['id']}/retentions/", {"ratio": "0.50", "request_id": "p3-n08-3x3"}, format="json")
    plans = fin(f, o1["id"])["retention"]["plans"]
    assert len(plans) == 1 and plans[0]["amount"] == "50000.00"  # 替代 0.10 计划
    f.post(f"/api/orders/{o1['id']}/retentions/", {"ratio": "0.50", "replace": False, "request_id": "p3-n08-3x3b"}, format="json")
    r2 = f.post(f"/api/orders/{o1['id']}/retentions/", {"ratio": "0.50", "replace": False, "request_id": "p3-n08-3x4"}, format="json")
    assert r2.status_code == 409 and "超过合同应收" in str(r2.json())
    # 调整=新版本 supersede（比例切换明确基数）
    r3 = f.post(f"/api/orders/{o2['id']}/retentions/", {"ratio": "0.10", "due_on": "2027-01-15", "request_id": "p3-n08-3x5"}, format="json")
    assert r3.status_code == 201
    plans = fin(f, o2["id"])["retention"]["plans"]
    assert len(plans) == 1 and plans[0]["amount"] == "5000.00"
    r4 = f.post(f"/api/orders/{o2['id']}/retentions/", {"ratio": "0.12", "due_on": "2027-02-01", "request_id": "p3-n08-3x6"}, format="json")
    assert r4.status_code == 201
    plans = fin(f, o2["id"])["retention"]["plans"]
    assert len(plans) == 1 and plans[0]["status"] == "ACTIVE" and plans[0]["amount"] == "6000.00"
    assert RetentionPlan.objects.filter(order_id=o2["id"], status="SUPERSEDED").count() == 1
    # 草稿订单不能记录资金
    d = a.post("/api/order-confirmations/", {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "customer": base["accs"][0].id,
                                             "basis": "CONTRACT", "order_ref": "F-DR", "contract_amount": "1000.00", "reason": "x"}, format="json").json()
    assert f.post(f"/api/orders/{d['id']}/payments/", {"kind": "RECEIPT", "amount": "1.00", "received_on": "2026-12-02", "request_id": "p3-n08-3x7"}, format="json").status_code == 409


# ============================================================ N08-04 权限矩阵与泄露反例
def test_N08_04_role_matrix(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="F-MX", reason="x")
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "30000.00", "received_on": "2026-12-02", "request_id": "p3-n08-4a"}, format="json")
    # 财务可读财务视图并登记
    d = f.get(f"/api/orders/{o['id']}/finance/")
    assert d.status_code == 200 and Decimal(d.json()["received"]) == Decimal("30000.00")
    assert f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "1000.00", "received_on": "2026-12-02", "request_id": "p3-n08-4b"}, format="json").status_code == 201
    assert f.get("/api/finance/retention-due/").status_code == 200
    assert f.get("/api/finance/orders/").status_code == 200
    assert f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "request_id": "p3-n08-4c"}, format="json").status_code == 201
    # 财务不能改合同总额（set_amount 仅 order.amount）
    assert f.post(f"/api/order-confirmations/{o['id']}/amount/", {"contract_amount": "1"}, format="json").status_code == 403
    # 财务不能设置公开授权（既有契约不退化）
    perf = Performance.objects.get(order_confirmation_id=o["id"])
    assert f.patch(f"/api/performances/{perf.id}/", {"public_customer_name_authorized": True}, format="json").status_code == 403
    # 销售/管理员/商务助理：无财务视图、无到期工作台、无登记
    for who in ("sales", "admin", "assistant"):
        c = client_for(who)
        assert c.get(f"/api/orders/{o['id']}/finance/").status_code == 403, who
        assert c.get("/api/finance/retention-due/").status_code == 403, who
        assert c.get("/api/finance/orders/").status_code == 403, who
        assert c.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "1.00", "received_on": "2026-12-02"}, format="json").status_code == 403, who
    # 序列化泄露反例：项目列表/订单列表不含资金字段（销售视图）
    s = client_for("sales")
    plist = s.get("/api/projects/").json()
    assert plist
    leak_keys = ("amount", "receivable", "received", "invoiced", "finance", "note_private")
    for row in plist:
        keys = set(row.keys()) | set((row.get("status") or {}).keys())
        assert not any(k in keys for k in leak_keys), row
    # 冲销理由必填；正常冲销
    pe = PaymentEntry.objects.filter(order_id=o["id"], void=False, is_reversal=False).first()
    assert f.post(f"/api/finance/payments/{pe.id}/reverse/", {}, format="json").status_code == 400
    assert f.post(f"/api/finance/payments/{pe.id}/reverse/", {"reason": "测试冲销"}, format="json").status_code == 200


def test_N08_04_finance_cannot_manage_contracts_or_publish(client_for, base, users):
    a = client_for("assistant")
    o = make_order(a, base, amount="100000.00", ref="F-CM", reason="x")
    f = client_for("finance")
    # 财务无合同文档/客户业绩导出/业绩确认能力
    assert f.get("/api/contract-documents/").status_code == 403
    assert f.post("/api/performances/customer-export/preview/", {}, format="json").status_code == 403
    perf = Performance.objects.get(order_confirmation_id=o["id"])
    assert f.post(f"/api/performances/{perf.id}/approve/", {}, format="json").status_code == 403
    # 财务不可撤销中标（project handoff/revert）
    assert f.post(f"/api/projects/{base['p_sales'].id}/handoff/revert/", {"reason": "x"}, format="json").status_code == 403


# ============================================================ N08-05 多合同覆盖与撤销规则
def test_N08_05_multi_order_coverage_keeps_old_rules(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o1 = make_order(a, base, amount="100000.00", ref="F-CV1", reason="x")
    o2 = make_order(a, base, amount="50000.00", ref="F-CV2", reason="x")
    p = base["p_sales"]
    p.refresh_from_db()
    assert p.presale_phase == "成交"
    # 撤销其中一笔（无资金/交付事实）→ 项目仍成交、另一笔保持
    l = client_for("leader")
    assert l.post(f"/api/order-confirmations/{o1['id']}/revoke/", {"reason": "测试撤销"}, format="json").status_code == 200
    p.refresh_from_db()
    assert p.presale_phase == "成交"
    assert OrderConfirmation.objects.get(pk=o2["id"]).status == "CONFIRMED"
    # 有资金事实的一笔撤销被阻断
    f.post(f"/api/orders/{o2['id']}/payments/", {"kind": "ADVANCE", "amount": "1000.00", "received_on": "2026-12-02", "request_id": "p3-n08-5a"}, format="json")
    assert l.post(f"/api/order-confirmations/{o2['id']}/revoke/", {"reason": "x"}, format="json").status_code == 409
    assert OrderConfirmation.objects.get(pk=o2["id"]).status == "CONFIRMED"
