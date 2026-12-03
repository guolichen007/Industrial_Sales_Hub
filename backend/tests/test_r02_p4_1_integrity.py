"""R02 P4.1-B：备份/完整性闭环 —— table_counts 单一来源 + 财务/合同关联一致性的反例测试（P41B-xx）。"""
from datetime import date
from decimal import Decimal

import pytest

pytestmark = pytest.mark.django_db

from django.core.management import call_command
from django.core.management.base import CommandError

from apps.contracts.models import OrderConfirmation, PaymentEntry, RetentionPlan

from .test_r02_p3_finance import BIZ_TODAY, fin, make_order


@pytest.fixture(autouse=True)
def frozen_biz_date(monkeypatch):
    from apps.contracts import finance

    monkeypatch.setattr(finance, "biz_date", lambda: BIZ_TODAY)
    return BIZ_TODAY


def _verify_ok():
    call_command("verify_integrity")


def _plan(f, order_id, rid):
    r = f.post(f"/api/orders/{order_id}/retentions/", {"ratio": "0.10", "due_on": "2027-03-01", "request_id": rid}, format="json")
    assert r.status_code == 201, r.json()
    return fin(f, order_id)["retention"]["plans"][0]


def test_P41B_01_table_counts_single_source(client_for, base):
    from apps.accounts.management.commands.ish_backup import table_counts as via_backup
    from apps.common.integrity import table_counts as via_common

    assert via_backup is via_common  # P4.1-B：单一来源（备份与校验共用同一口径）
    tc = via_common()
    assert "accounts.User" in tc and tc["accounts.User"] >= 6


def test_P41B_02_integrity_passes_on_clean_finance_data(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41B-CLN", reason="x")
    plan = _plan(f, o["id"], "p41b-2p")
    p = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "4000.00", "received_on": "2026-12-02", "retention_plan": plan["id"], "request_id": "p41b-1"}, format="json").json()
    f.post(f"/api/finance/payments/{p['id']}/reverse/", {"reason": "反例数据"}, format="json")
    _verify_ok()  # 正常链路数据（含反向凭证）校验通过


def test_P41B_03_cross_order_retention_link_rejected(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o1 = make_order(a, base, amount="100000.00", ref="P41B-X1", reason="x")
    o2 = make_order(a, base, amount="100000.00", ref="P41B-X2", reason="x")
    plan2 = _plan(f, o2["id"], "p41b-3p")
    # 服务层已拒绝跨合同计划（400）
    r = f.post(f"/api/orders/{o1['id']}/payments/", {"kind": "RETENTION_RECEIPT", "amount": "4000.00", "received_on": "2026-12-02", "retention_plan": plan2["id"], "request_id": "p41b-2"}, format="json")
    assert r.status_code == 400
    # 直接 ORM 篡改跨合同引用 → verify_integrity 必须检出
    PaymentEntry.objects.create(order=OrderConfirmation.objects.get(pk=o1["id"]), kind="RETENTION_RECEIPT", amount=Decimal("1.00"),
                                received_on=date(2026, 12, 2), retention_plan=RetentionPlan.objects.get(pk=plan2["id"]))
    with pytest.raises(CommandError) as ei:
        _verify_ok()
    assert "质保计划不属于同一合同" in str(ei.value)


def test_P41B_04_tampered_reversal_link_rejected(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o = make_order(a, base, amount="100000.00", ref="P41B-RV", reason="x")
    original = f.post(f"/api/orders/{o['id']}/payments/", {"kind": "ADVANCE", "amount": "1000.00", "received_on": "2026-12-02", "request_id": "p41b-3"}, format="json").json()
    # 篡改：反向凭证指向未冲销的原记录
    PaymentEntry.objects.create(order=OrderConfirmation.objects.get(pk=o["id"]), kind="ADVANCE", amount=Decimal("1000.00"),
                                received_on=date(2026, 12, 2), is_reversal=True,
                                reversal_of=PaymentEntry.objects.get(pk=original["id"]))
    with pytest.raises(CommandError) as ei:
        _verify_ok()
    assert "原记录未冲销" in str(ei.value)
    # 反向凭证缺原记录引用
    PaymentEntry.objects.get(is_reversal=True).delete()
    PaymentEntry.objects.create(order=OrderConfirmation.objects.get(pk=o["id"]), kind="ADVANCE", amount=Decimal("1000.00"),
                                received_on=date(2026, 12, 2), is_reversal=True, reversal_of=None)
    with pytest.raises(CommandError) as ei:
        _verify_ok()
    assert "缺少原记录引用" in str(ei.value)


def test_P41B_05_cross_order_supersede_chain_rejected(client_for, base):
    a = client_for("assistant")
    f = client_for("finance")
    o1 = make_order(a, base, amount="100000.00", ref="P41B-S1", reason="x")
    o2 = make_order(a, base, amount="100000.00", ref="P41B-S2", reason="x")
    f.post(f"/api/orders/{o1['id']}/retentions/", {"ratio": "0.05", "due_on": "2027-01-01", "request_id": "p41b-4"}, format="json")
    f.post(f"/api/orders/{o2['id']}/retentions/", {"ratio": "0.05", "due_on": "2027-01-01", "request_id": "p41b-5"}, format="json")
    p1 = RetentionPlan.objects.get(order_id=o1["id"])
    p2 = RetentionPlan.objects.get(order_id=o2["id"])
    p1.superseded_by = p2
    p1.save(update_fields=["superseded_by"])
    with pytest.raises(CommandError) as ei:
        _verify_ok()
    assert "替代链跨合同" in str(ei.value)
