"""R03-04：合同一览表筛选、外部合同直接登记与附件、草稿编辑乐观锁、金额差额校验、财务权限隔离。"""
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.contracts.models import OrderConfirmation
from apps.organizations.models import BusinessOption

pytestmark = pytest.mark.django_db


def test_r03_04_external_order_draft_edit_diff_check_and_permissions(client_for, base):
    a = client_for("assistant")
    leader = client_for("leader")
    fin = client_for("finance")
    sales = client_for("sales")
    ent = base["ents"][0]
    acc = base["accs"][0]
    proj = base["p_sales"]
    st, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="集电滑环", defaults={"active": True})

    # 1. 明细合计与合同头金额不一致且无差异原因 → 拒绝
    r_bad = a.post(
        "/api/order-confirmations/",
        {
            "project": proj.id,
            "legal_entity": ent.id,
            "customer": acc.id,
            "basis": "CONTRACT",
            "order_ref": "EXT-2026-001",
            "signed_on": "2026-11-15",
            "contract_amount": "100000.00",
            "payment_terms": "预付30%，发货前70%",
            "delivery_terms": "30天",
            "supply_lines": [{"supply_option": st.id, "name": "滑环", "model": "SR-1", "qty": "2", "unit": "台", "unit_price": "45000.00"}],
        },
        format="json",
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["code"] == "amount_diff_reason_required"

    # 2. 填写差异原因后允许登记（不自动修改合同头金额）
    r_ok = a.post(
        "/api/order-confirmations/",
        {
            "project": proj.id,
            "legal_entity": ent.id,
            "customer": acc.id,
            "basis": "CONTRACT",
            "order_ref": "EXT-2026-001",
            "signed_on": "2026-11-15",
            "contract_amount": "100000.00",
            "amount_diff_reason": "含 10000 元现场调试服务费",
            "payment_terms": "预付30%，发货前70%",
            "delivery_terms": "30天",
            "stock_prep_ref": "BH-001",
            "supply_lines": [{"supply_option": st.id, "name": "滑环", "model": "SR-1", "qty": "2", "unit_price": "45000.00", "unit": "台"}],
        },
        format="json",
    )
    assert r_ok.status_code == 201, r_ok.content
    ord_data = r_ok.json()
    oid = ord_data["id"]
    assert Decimal(ord_data["contract_amount"]) == Decimal("100000.00")
    assert Decimal(ord_data["supply_lines_gross_total"]) == Decimal("90000.00")
    assert Decimal(ord_data["amount_diff"]) == Decimal("10000.00")
    assert ord_data["lock_version"] == 0

    # 3. 外部合同附件上传（Attachment owner_type="order"）
    pdf_file = SimpleUploadedFile("ext-contract.pdf", b"%PDF-1.4\n%test\n", content_type="application/pdf")
    ratt = a.post("/api/attachments/", {"owner_type": "order", "owner_id": oid, "file": pdf_file})
    assert ratt.status_code == 201, ratt.content

    # 4. 草稿编辑（PATCH）+ 乐观锁校验
    r_stale = a.patch(f"/api/order-confirmations/{oid}/", {"expected_version": 99, "delivery_terms": "40天"}, format="json")
    assert r_stale.status_code == 409
    assert r_stale.json()["code"] == "version_conflict"

    r_patch = a.patch(
        f"/api/order-confirmations/{oid}/",
        {"expected_version": 0, "delivery_terms": "40天", "shipped_on": "2026-11-28"},
        format="json",
    )
    assert r_patch.status_code == 200, r_patch.content
    assert r_patch.json()["lock_version"] == 1
    assert r_patch.json()["delivery_terms"] == "40天"
    assert r_patch.json()["shipped_on"] == "2026-11-28"

    # 5. 确认订单后，禁止直接 PATCH 编辑；允许通过受控 shipping 接口更新发货日期/备货单号
    assert a.post(f"/api/order-confirmations/{oid}/confirm/").status_code == 200
    r_locked = a.patch(f"/api/order-confirmations/{oid}/", {"expected_version": 1, "delivery_terms": "改不动"}, format="json")
    assert r_locked.status_code == 409
    assert r_locked.json()["code"] == "order_not_draft"

    r_ship = a.post(f"/api/order-confirmations/{oid}/shipping/", {"shipped_on": "2026-12-01", "stock_prep_ref": "BH-002"}, format="json")
    assert r_ship.status_code == 200
    assert r_ship.json()["shipped_on"] == "2026-12-01"
    assert r_ship.json()["stock_prep_ref"] == "BH-002"

    # 6. 财务回款与开票分开统计 + 权限隔离：
    # - 财务/负责人可见 finance_summary；
    # - 商务助理（无 finance.read）finance_summary 必须为 None；
    # - 财务（无 order.amount）不见 contract_amount 与 supply_lines.unit_price；
    # - 销售 403。
    assert fin.post(f"/api/orders/{oid}/payments/", {"kind": "ADVANCE", "amount": "30000.00", "received_on": "2026-12-01"}, format="json").status_code == 201
    assert fin.post(f"/api/orders/{oid}/invoices/", {"kind": "VAT", "gross_amount": "50000.00", "issued_on": "2026-12-01"}, format="json").status_code == 201

    assert sales.get("/api/order-confirmations/").status_code == 403

    ldr_row = [x for x in leader.get(f"/api/order-confirmations/?supply_type_ids={st.id}&legal_entity={ent.id}").json() if x["id"] == oid][0]
    assert ldr_row["finance_summary"]["received"] == "30000.00"
    assert ldr_row["finance_summary"]["invoiced"] == "50000.00"
    assert ldr_row["contract_amount"] == "100000.00"

    asst_row = [x for x in a.get("/api/order-confirmations/").json() if x["id"] == oid][0]
    assert asst_row["finance_summary"] is None
    assert asst_row["contract_amount"] == "100000.00"

    fin_row = [x for x in fin.get("/api/order-confirmations/").json() if x["id"] == oid][0]
    assert "contract_amount" not in fin_row
    assert "unit_price" not in fin_row["supply_lines"][0]
    assert fin_row["finance_summary"]["received"] == "30000.00"
    assert fin_row["finance_summary"]["invoiced"] == "50000.00"
