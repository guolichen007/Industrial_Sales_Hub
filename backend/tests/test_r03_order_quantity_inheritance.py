"""R03-04：整单台数继承、逐行舍入边界、供货类型快照继承与 LEGACY 报价保护。"""
from decimal import Decimal

import pytest

from apps.contracts.models import ContractDocument, OrderConfirmation
from apps.organizations.models import BusinessOption, TemplateSignoff
from apps.products.models import Product, ProductCategory
from apps.quotations.models import QuoteRevision

pytestmark = pytest.mark.django_db


def test_r03_04_host_qty_inheritance_quote_to_contract_and_order(client_for, base, users):
    """重点场景：qty=2, multiplier=1, host_qty=3, unit_price=47500 → 合同/订单数量=6，含税金额=285000.00。"""
    a = client_for("assistant")
    ent = base["ents"][0]
    acc = base["accs"][0]
    proj = base["p_sales"]
    st1, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="电缆卷筒", defaults={"active": True})
    st2, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="制动器", defaults={"active": True})
    cat = ProductCategory.objects.first()
    prod = Product.objects.create(sku="R03-CR-01", model="CR-47500", name="电缆卷筒", category=cat, brand="Bolenteck", supply_type=st1)

    # 1. 创建报价、设置 host_qty=3、单台 qty=2、含税单价 47500
    rq = a.post("/api/quotations/", {"project": proj.id, "legal_entity": ent.id, "recipient": acc.id}, format="json")
    assert rq.status_code == 201
    rev_id = rq.json()["latest"]["id"]
    rl = a.post(f"/api/quote-revisions/{rev_id}/lines/", {"product": prod.id, "qty": "2", "multiplier": "1", "unit_price": "47500.00"}, format="json")
    assert rl.status_code == 201
    rp = a.patch(f"/api/quote-revisions/{rev_id}/", {"host_qty": 3, "host_label": "台门机", "payment_terms": "预付30%", "delivery_terms": "45天", "expected_version": rl.json()["lock_version"]}, format="json")
    assert rp.status_code == 200
    assert rp.json()["total_gross"] == "285000.00"
    assert a.post(f"/api/quote-revisions/{rev_id}/render/").status_code == 200

    # 修改产品库供货类型，验证后续合同/订单继承的是报价行快照而非变更后的产品库
    prod.supply_type = st2
    prod.save()

    # 2. 报价转合同文档（ContractDocument）
    rc = a.post("/api/contract-documents/", {"project": proj.id, "source_quote_revision": rev_id}, format="json")
    assert rc.status_code == 201, rc.content
    doc_id = rc.json()["id"]
    crev_id = rc.json()["current_revision_id"]
    crev = a.get(f"/api/contract-revisions/{crev_id}/").json()
    assert len(crev["lines"]) == 1
    assert Decimal(crev["lines"][0]["qty"]) == Decimal("6")
    assert Decimal(crev["lines"][0]["line_gross"]) == Decimal("285000.00")
    assert crev["lines"][0]["supply_type"] == "电缆卷筒"

    # 3. 签收合同模板 → 生成合同 → 登记签署 → create-order → 验证 OrderConfirmation 与 OrderSupplyLine
    TemplateSignoff.objects.create(entity=ent, template_key="CONTRACT", template_version="2026.12-r1", config_sha256=ent.contract_signoff_config_sha256(), config={}, note="合同模板核对批准", signed_by=users["leader"])
    # 补齐必要条款
    a.patch(f"/api/contract-revisions/{crev_id}/", {"acceptance_terms": "到货验收", "expected_version": crev["lock_version"]}, format="json")
    assert a.post(f"/api/contract-revisions/{crev_id}/render/").status_code in (200, 201)
    assert a.post(f"/api/contract-documents/{doc_id}/record-signing/", {"signed_on": "2026-12-01", "signing_note": "双方盖章扫描件"}, format="json").status_code == 200
    ro = a.post(f"/api/contract-documents/{doc_id}/create-order/", {}, format="json")
    assert ro.status_code == 201, ro.content
    order_data = ro.json()["order"]
    assert Decimal(order_data["contract_amount"]) == Decimal("285000.00")
    assert order_data["payment_terms"] == "预付30%"
    assert order_data["delivery_terms"] == "45天"
    assert Decimal(order_data["supply_lines"][0]["qty"]) == Decimal("6")
    assert Decimal(order_data["supply_lines"][0]["line_gross"]) == Decimal("285000.00")
    assert order_data["supply_lines"][0]["supply_type"] == "电缆卷筒"


def test_r03_04_rounding_boundary_and_direct_order_copy_and_legacy_reject(client_for, base):
    """非整值舍入边界：单套行金额先舍入到分再乘 host_qty，绝不因总数量重算产生 1 分差额；LEGACY 拒绝预填合同。"""
    a = client_for("assistant")
    ent = base["ents"][0]
    acc = base["accs"][0]
    proj = base["p_other"]

    # 单套 qty=0.333, unit_price=10.00 → 单套行含税 = ROUND(3.33, 2) = 3.33
    # host_qty=3 → 按逐行舍入继承应为 3.33 * 3 = 9.99；若错误用总数量 0.999 * 10 = 9.99；
    # 换一组会产生真实舍入差异的值：qty=1.005, unit_price=1.00 → ROUND(1.005,2)=1.01，×3 = 3.03（直接 3.015×1 = 3.02！）
    rq = a.post("/api/quotations/", {"project": proj.id, "legal_entity": ent.id, "recipient": acc.id}, format="json")
    rev_id = rq.json()["latest"]["id"]
    rl = a.post(f"/api/quote-revisions/{rev_id}/lines/", {"name": "特种电缆", "model": "C-1", "qty": "1.005", "multiplier": "1", "unit": "米", "unit_price": "1.00"}, format="json")
    assert rl.status_code == 201
    rp = a.patch(f"/api/quote-revisions/{rev_id}/", {"host_qty": 3, "expected_version": rl.json()["lock_version"]}, format="json")
    assert rp.json()["total_gross"] == "3.03"
    assert a.post(f"/api/quote-revisions/{rev_id}/render/").status_code == 200

    # 直接由报价确认订单（copy_supply_lines_from_revision）
    ro = a.post(
        "/api/order-confirmations/",
        {"project": proj.id, "quote_revision": rev_id, "basis": "ORDER", "order_ref": "ORD-ROUND-1", "contract_amount": "3.03", "confirm_now": True},
        format="json",
    )
    assert ro.status_code == 201, ro.content
    ln = ro.json()["supply_lines"][0]
    assert Decimal(ln["qty"]) == Decimal("3.015")
    assert Decimal(ln["line_gross"]) == Decimal("3.03")  # 严格等于报价总额 3.03，而不是 3.02！

    # LEGACY 报价拒绝直接预填合同文档
    QuoteRevision.objects.filter(pk=rev_id).update(pricing_policy=QuoteRevision.PRICING_LEGACY)
    rc_leg = a.post("/api/contract-documents/", {"project": proj.id, "source_quote_revision": rev_id}, format="json")
    assert rc_leg.status_code == 400
    assert rc_leg.json()["code"] == "legacy_pricing_policy"
