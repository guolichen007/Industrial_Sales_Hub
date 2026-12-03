"""R02 P4.1-A：财务状态机/退款/质保计划/幂等修复的 PG16 反例与并发测试（P41-xx）。

覆盖任务书 P4.1 财务修复项：
- 类型白名单（回款/开票未知类型 400）
- REFUND 正确减少实收、退款不得超过可退款余额、退款不可冲销
- 到期分桶 overdue/today 分开（旧用例 N08-02 同步更新）
- replace=True 替代全部生效计划；已收计划替代 409 拒绝且金额不丢失
- 版本号 = 历史最大 + 1（无生效计划时不回退）；(order, version) 唯一约束
- 冲销质保金到账 → 收清计划回退生效、未收重新可见
- 幂等首写审计一次、重放不重复审计
- 并发：同合同并发回款仅一笔超收成功；并发计划版本号唯一
"""
import threading
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, connections, transaction

pytestmark = pytest.mark.django_db

from apps.audit.models import AuditEvent
from apps.contracts.models import OrderConfirmation, RetentionPlan

from .test_r02_p3_finance import BIZ_TODAY, fin, make_order


@pytest.fixture(autouse=True)
def frozen_biz_date(monkeypatch):
    from apps.contracts import finance

    monkeypatch.setattr(finance, "biz_date", lambda: BIZ_TODAY)  # 业务日期固定 2026-12-02，断言不随运行当天漂移
    return BIZ_TODAY


def _new_client(client_for, name):
    return client_for(name)


# ============================================================ P41-01 类型白名单
def test_P41_01_kind_whitelist(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-K1", reason="x")
    r = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "FOO", "amount": "1.00", "received_on": "2026-12-02", "request_id": "p41-k1a"}, format="json")
    assert r.status_code == 400 and "bad_kind" in str(r.json())
    r2 = f.post(f"/api/orders/{o['id']}/invoices/", {"kind": "FAKE", "gross_amount": "1.00", "issued_on": "2026-12-02", "request_id": "p41-k1b"}, format="json")
    assert r2.status_code == 400 and "bad_kind" in str(r2.json())
    # 大小写不匹配同样拒绝（白名单精确匹配）
    r3 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "advance", "amount": "1.00", "received_on": "2026-12-02", "request_id": "p41-k1c"}, format="json")
    assert r3.status_code == 400
    d = fin(f, o["id"])
    assert Decimal(d["received"]) == 0 and Decimal(d["invoiced"]) == 0  # 脏数据未写入


# ============================================================ P41-02/03 退款余额控制
def test_P41_02_refund_reduces_received_and_guards_balance(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-RF", reason="x")
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "30000.00", "received_on": "2026-12-02", "request_id": "p41-rf1"}, format="json")
    r = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "REFUND", "amount": "8000.00", "received_on": "2026-12-02", "receipt_ref": "TK-1", "request_id": "p41-rf2"}, format="json")
    assert r.status_code == 201, r.json()
    d = fin(f, o["id"])
    assert Decimal(d["received"]) == Decimal("22000.00")  # 30000 − 8000
    # 超出可退款余额 409（当前余额 22000），且不改变实收
    r2 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "REFUND", "amount": "22000.01", "received_on": "2026-12-02", "request_id": "p41-rf3"}, format="json")
    assert r2.status_code == 409 and "refund_exceeded" in str(r2.json())
    assert Decimal(fin(f, o["id"])["received"]) == Decimal("22000.00")
    # 退款不需要“超收说明”（退款是减少实收，不适用超收口径）
    r3 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "REFUND", "amount": "22000.00", "received_on": "2026-12-02", "request_id": "p41-rf4"}, format="json")
    assert r3.status_code == 201
    assert Decimal(fin(f, o["id"])["received"]) == Decimal("0.00")  # 不得为负
    # 余额为 0 时再退款 409
    r4 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "REFUND", "amount": "0.01", "received_on": "2026-12-02", "request_id": "p41-rf5"}, format="json")
    assert r4.status_code == 409


def test_P41_03_refund_cannot_be_reversed(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-RV", reason="x")
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "1000.00", "received_on": "2026-12-02", "request_id": "p41-rv1"}, format="json")
    p = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "REFUND", "amount": "500.00", "received_on": "2026-12-02", "request_id": "p41-rv2"}, format="json").json()
    r = f.post(f"/api/finance/payments/{p['id']}/reverse/", {"reason": "尝试冲销退款"}, format="json")
    assert r.status_code == 409 and "refund_locked" in str(r.json())
    # 更正路径：新登记一笔正向回款（不通过冲销退款）
    r2 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RECEIPT", "amount": "500.00", "received_on": "2026-12-02", "request_id": "p41-rv3"}, format="json")
    assert r2.status_code == 201
    assert Decimal(fin(f, o["id"])["received"]) == Decimal("1000.00")  # 1000 − 500 + 500


# ============================================================ P41-04/05 计划替代与已收保护
def test_P41_04_replace_supersedes_all_active_plans(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-RP", reason="x")
    # 两个生效计划（分段）
    f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.05", "due_on": "2027-01-01", "request_id": "p41-rp1"}, format="json")
    f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.05", "due_on": "2027-02-01", "replace": False, "request_id": "p41-rp2"}, format="json")
    d = fin(f, o["id"])
    assert len(d["retention"]["plans"]) == 2 and all(x["status"] == "ACTIVE" for x in d["retention"]["plans"])
    # replace=True 必须替代全部生效计划（此前只替代最新一条，旧计划残留生效）
    r = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.08", "due_on": "2027-03-01", "request_id": "p41-rp3"}, format="json")
    assert r.status_code == 201, r.json()
    d = fin(f, o["id"])
    assert len(d["retention"]["plans"]) == 1
    assert d["retention"]["plans"][0]["status"] == "ACTIVE" and Decimal(d["retention"]["plans"][0]["amount"]) == Decimal("8000.00")
    assert RetentionPlan.objects.filter(order_id=o["id"], status="SUPERSEDED").count() == 2
    assert RetentionPlan.objects.filter(order_id=o["id"], status="ACTIVE").count() == 1


def test_P41_05_replace_blocked_with_received_and_amount_not_lost(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-RG", reason="x")
    r = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "due_on": "2027-01-01", "request_id": "p41-rg1"}, format="json")
    plan_id = fin(f, o["id"])["retention"]["plans"][0]["id"]
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "4000.00", "received_on": "2026-12-02", "retention_plan": plan_id, "request_id": "p41-rg2"}, format="json")
    # 已收 4000 的计划不得被静默替代
    r2 = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.12", "due_on": "2027-02-01", "request_id": "p41-rg3"}, format="json")
    assert r2.status_code == 409 and "retention_received_exists" in str(r2.json())
    d = fin(f, o["id"])
    assert d["retention"]["plans"][0]["status"] == "ACTIVE"
    assert Decimal(d["retention"]["plans"][0]["received"]) == Decimal("4000.00")  # 已收金额未丢失
    # 明确处理（冲销该到账）后可替代
    entry = [x for x in f.get(f"/api/orders/{o['id']}/finance/").json()["payments"] if x["kind"] == "RETENTION_RECEIPT" and not x["void"]][0]
    f.post(f"/api/finance/payments/{entry['id']}/reverse/", {"reason": "冲销后调整计划"}, format="json")
    r3 = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.12", "due_on": "2027-02-01", "request_id": "p41-rg4"}, format="json")
    assert r3.status_code == 201, r3.json()
    d = fin(f, o["id"])
    assert d["retention"]["plans"][0]["version"] == 2  # 历史最大 + 1


# ============================================================ P41-06 版本号与唯一约束
def test_P41_06_version_continues_after_close_and_unique(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-VR", reason="x")
    f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "due_on": "2027-03-01", "request_id": "p41-vr1"}, format="json")
    plan = fin(f, o["id"])["retention"]["plans"][0]
    f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "10000.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p41-vr2"}, format="json")
    assert fin(f, o["id"])["retention"]["plans"][0]["status"] == "CLOSED"
    # 无生效计划时新计划版本不得回退到 1（历史最大 + 1）
    r = f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.02", "due_on": "2027-05-01", "request_id": "p41-vr3"}, format="json")
    assert r.status_code == 201, r.json()
    d = fin(f, o["id"])
    assert [p["version"] for p in d["retention"]["plans"]] == [2, 1]  # 新 V2 生效 + 旧 V1 已收清
    # 数据库唯一约束兜底：同合同重复版本直接 IntegrityError
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            RetentionPlan.objects.create(order=OrderConfirmation.objects.get(pk=o["id"]), ratio="0", basis_gross=Decimal("100000.00"),
                                         amount=Decimal("1.00"), due_on=None, version=2)


# ============================================================ P41-07 冲销质保到账重开计划
def test_P41_07_reversal_of_retention_receipt_reopens_plan(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-RO", reason="x")
    f.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.10", "due_on": "2027-03-01", "request_id": "p41-ro1"}, format="json")
    plan = fin(f, o["id"])["retention"]["plans"][0]
    p = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "10000.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p41-ro2"}, format="json").json()
    d = fin(f, o["id"])
    assert d["retention"]["plans"][0]["status"] == "CLOSED" and d["retention"]["plans"][0]["due_status"] == "cleared"
    # 冲销该质保到账：计划回退生效、未收重新可见、到期状态重算、总实收同步减少
    r = f.post(f"/api/finance/payments/{p['id']}/reverse/", {"reason": "冲销重测"}, format="json")
    assert r.status_code == 200, r.json()
    d = fin(f, o["id"])
    pl = d["retention"]["plans"][0]
    assert pl["status"] == "ACTIVE"
    assert Decimal(pl["received"]) == 0 and Decimal(pl["unreceived"]) == Decimal("10000.00")
    assert pl["due_status"] == "later"  # 2027-03-01 相对 2026-12-02
    assert Decimal(d["received"]) == Decimal("0.00")
    # 回到到期工作台可见
    due = f.get("/api/finance/retention-due/?q=P41-RO").json()
    assert len(due["rows"]) == 1 and due["rows"][0]["plan_id"] == plan["id"]


# ============================================================ P41-08 幂等首写审计一次
def test_P41_08_idempotent_first_write_audits_once(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-AU", reason="x")
    before_p = AuditEvent.objects.filter(action="create", resource="payment").count()
    before_i = AuditEvent.objects.filter(action="create", resource="invoice").count()
    r1 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "5000.00", "received_on": "2026-12-02", "request_id": "p41-au1"}, format="json")
    assert r1.status_code == 201
    r2 = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "5000.00", "received_on": "2026-12-02", "request_id": "p41-au1"}, format="json")
    assert r2.status_code == 200 and r2.json()["id"] == r1.json()["id"]  # 幂等重放
    r3 = f.post(f"/api/orders/{o['id']}/invoices/", {"gross_amount": "5000.00", "issued_on": "2026-12-02", "request_id": "p41-au2"}, format="json")
    assert r3.status_code == 201
    f.post(f"/api/orders/{o['id']}/invoices/", {"gross_amount": "5000.00", "issued_on": "2026-12-02", "request_id": "p41-au2"}, format="json")
    # 首次成功各写一条审计；重放不重复审计
    assert AuditEvent.objects.filter(action="create", resource="payment").count() == before_p + 1
    assert AuditEvent.objects.filter(action="create", resource="invoice").count() == before_i + 1


# ============================================================ P41-09/10 并发（订单行锁）
@pytest.mark.django_db(transaction=True)
def test_P41_09_concurrent_over_receive_only_one_succeeds(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41-CC", reason="x")
    results = []
    barrier = threading.Barrier(2)

    def post():
        connections.close_all()
        barrier.wait()
        try:
            c = _new_client(client_for, "finance")
            r = c.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "60000.00", "received_on": "2026-12-02", "request_id": f"p41-cc-{threading.get_ident()}"}, format="json")
            results.append(r.status_code)
        finally:
            connections.close_all()

    ts = [threading.Thread(target=post) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(results) == [201, 409], results  # 行锁串行化：一笔成功，一笔超收被拒
    assert Decimal(fin(f, o["id"])["received"]) == Decimal("60000.00")
    assert fin(f, o["id"])["over_received"] is False


@pytest.mark.django_db(transaction=True)
def test_P41_10_concurrent_retention_plans_unique_versions(client_for, base):
    a = client_for("assistant")
    o = make_order(a, base, amount="100000.00", ref="P41-CP", reason="x")
    results = []
    barrier = threading.Barrier(2)

    def post():
        connections.close_all()
        barrier.wait()
        try:
            c = _new_client(client_for, "finance")
            r = c.post(f"/api/orders/{o['id']}/retentions/", {"ratio": "0.05", "due_on": "2027-02-01", "request_id": f"p41-cp-{threading.get_ident()}"}, format="json")
            results.append(r.status_code)
        finally:
            connections.close_all()

    ts = [threading.Thread(target=post) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert results == [201, 201], results  # 串行化后第二笔替代第一笔
    plans = list(RetentionPlan.objects.filter(order_id=o["id"]).order_by("version"))
    versions = [p.version for p in plans]
    assert versions == [1, 2] and len(versions) == len(set(versions))  # 版本号唯一且连续
    assert [p.status for p in plans] == ["SUPERSEDED", "ACTIVE"]
