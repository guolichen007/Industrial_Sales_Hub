"""R13 本地验证测试：
1. 权限管理员默认拥有系统全部有效权限（含全模块业务与全位置删除）。
2. 动态角色权限下发（RolePolicy）：管理员可把任意权限下发给任意角色（如把报价与删除下发给销售），且可一键恢复默认。
3. 单人权限任意下发与回收（granted_caps / revoked_caps）：突破固定角色限制，对单人即时生效。
4. 全模块删除闭环（报价、模板、项目含 force 级联、合同、订单、业绩、案例册、产品、客户、字典、账号）及审计留痕。
"""
import pytest

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.common.roles import GRANTABLE_CAPS, invalidate_role_policy_cache
from apps.contracts.models import ContractDocument, ContractRevision, OrderConfirmation
from apps.organizations.models import Account, BusinessOption
from apps.performances.models import CaseRelease, Performance, PerformanceItem
from apps.products.models import Product, ProductCategory
from apps.projects.models import Project
from apps.quotations.models import Quote, QuotePreset, QuotePresetVersion, QuoteRevision

pytestmark = pytest.mark.django_db


def test_admin_has_all_caps_and_can_delegate_arbitrarily(client_for, base, users):
    invalidate_role_policy_cache()
    admin = client_for("admin")
    sales = client_for("sales")
    assistant = client_for("assistant")

    # 1. 管理员默认拥有全部可下发权限
    me = admin.get("/api/auth/me/").json()
    assert set(me["caps"]) == set(GRANTABLE_CAPS)

    # 2. 权限目录与角色策略接口可用
    cat = admin.get("/api/permissions/catalog/")
    assert cat.status_code == 200
    assert len(cat.json()["groups"]) == 7

    pols = admin.get("/api/role-policies/")
    assert pols.status_code == 200
    assert len(pols.json()) == 5

    # 3. 动态下发给任意角色：默认销售不能访问报价，管理员将 quote.access + quote.delete 下发给 SALES 角色后立即生效
    assert sales.get("/api/quotations/").status_code == 403
    r_upd = admin.patch("/api/role-policies/SALES/", {"caps": ["project.read", "quote.access", "quote.delete"]}, format="json")
    assert r_upd.status_code == 200, r_upd.content
    assert sales.get("/api/quotations/").status_code == 200

    # 恢复默认后，销售立刻恢复无报价权
    r_rst = admin.post("/api/role-policies/SALES/reset/", {}, format="json")
    assert r_rst.status_code == 200
    assert sales.get("/api/quotations/").status_code == 403

    # 4. 单人权限任意下发与回收：给单个商务助理单独下发 quote.delete + finance.read，并回收 product.write
    asst_u = users["assistant"]
    r_u = admin.patch(
        f"/api/users/{asst_u.id}/",
        {"granted_caps": ["quote.delete", "finance.read"], "revoked_caps": ["product.write"]},
        format="json",
    )
    assert r_u.status_code == 200, r_u.content
    asst_u.refresh_from_db()
    asst_me = assistant.get("/api/auth/me/").json()
    assert "quote.delete" in asst_me["caps"]
    assert "finance.read" in asst_me["caps"]
    assert "product.write" not in asst_me["caps"]


def test_full_module_deletes_by_admin_with_audit(client_for, base, users):
    invalidate_role_policy_cache()
    admin = client_for("admin")
    ent_a = base["ents"][0]
    acc = base["accs"][0]
    proj = base["p_sales"]

    # 1. 删除报价
    qr = admin.post("/api/quotations/", {"legal_entity": ent_a.id, "recipient": acc.id, "project": proj.id}, format="json")
    assert qr.status_code == 201, qr.content
    qid = qr.json()["id"]
    assert admin.delete(f"/api/quotations/{qid}/").status_code == 204
    assert not Quote.objects.filter(pk=qid).exists()

    # 2. 删除报价模板
    preset = QuotePreset.objects.create(name="测试模板", legal_entity=ent_a, scope=QuotePreset.SHARED, created_by=users["admin"])
    QuotePresetVersion.objects.create(preset=preset, version=1, payload={}, content_sha256="a" * 64, created_by=users["admin"])
    assert admin.delete(f"/api/quote-presets/{preset.id}/").status_code == 204
    assert not QuotePreset.objects.filter(pk=preset.id).exists()

    # 3. 删除合同文档与订单确认
    doc = ContractDocument.objects.create(internal_code="HT-DEL-1", project=proj, legal_entity=ent_a, customer=acc, created_by=users["admin"])
    crev = ContractRevision.objects.create(document=doc, version=1, created_by=users["admin"])
    doc.current_revision = crev
    doc.save(update_fields=["current_revision"])
    order = OrderConfirmation.objects.create(internal_code="ORD-DEL-1", project=proj, legal_entity=ent_a, customer=acc, contract_document=doc, contract_revision=crev, created_by=users["admin"])
    assert admin.delete(f"/api/contract-documents/{doc.id}/").status_code == 204
    assert not ContractDocument.objects.filter(pk=doc.id).exists()
    assert admin.delete(f"/api/order-confirmations/{order.id}/").status_code == 204
    assert not OrderConfirmation.objects.filter(pk=order.id).exists()

    # 4. 删除业绩与案例册
    perf = Performance.objects.create(title="测试待删业绩", year=2026, legal_entity=ent_a, customer_name="测试客户", status="CONFIRMED", created_by=users["admin"])
    PerformanceItem.objects.create(performance=perf, supply_type="制动器", name="制动器", qty=1, unit="台")
    assert admin.delete(f"/api/performances/{perf.id}/").status_code == 204
    assert not Performance.objects.filter(pk=perf.id).exists()

    cr = CaseRelease.objects.create(title="测试案例册", performance_ids=[], public_snapshot={}, snapshot_sha256="b" * 64, pdf_storage_key="cases/x.pdf", pdf_sha256="c" * 64, created_by=users["admin"])
    assert admin.delete(f"/api/case-releases/{cr.id}/").status_code == 204
    assert not CaseRelease.objects.filter(pk=cr.id).exists()

    # 5. 删除产品、客户、业务字典项
    cat = ProductCategory.objects.first()
    prod = Product.objects.create(sku="DEL-SKU-1", model="DEL-1", name="待删产品", category=cat)
    assert admin.delete(f"/api/products/{prod.id}/").status_code == 204
    assert not Product.objects.filter(pk=prod.id).exists()

    acc2 = Account.objects.create(name="待删测试客户有限公司", kinds=["客户"])
    assert admin.delete(f"/api/accounts/{acc2.id}/").status_code == 204
    assert not Account.objects.filter(pk=acc2.id).exists()

    opt = BusinessOption.objects.create(kind="DELIVERY_TERM", name="测试临时交期", normalized_name="测试临时交期")
    assert admin.delete(f"/api/business-options/{opt.id}/").status_code == 204
    assert not BusinessOption.objects.filter(pk=opt.id).exists()

    # 6. 强制级联删除含关联报价的项目（先拒绝不带 force，再带 force=1 成功清理）
    p_del = Project.objects.create(code="PRJ-DEL-99", name="待删测试项目", created_by=users["admin"])
    q_sub = admin.post("/api/quotations/", {"legal_entity": ent_a.id, "recipient": acc.id, "project": p_del.id}, format="json")
    assert q_sub.status_code == 201
    r_block = admin.delete(f"/api/projects/{p_del.id}/")
    assert r_block.status_code == 409 and r_block.json()["code"] == "protected_forceable"
    assert admin.delete(f"/api/projects/{p_del.id}/?force=1").status_code == 204
    assert not Project.objects.filter(pk=p_del.id).exists()
    assert not Quote.objects.filter(pk=q_sub.json()["id"]).exists()

    # 7. 删除员工账号（不能删自己，能删普通测试账号）
    assert admin.delete(f"/api/users/{users['admin'].id}/").status_code == 409
    tmp_u = User.objects.create(username="tmp_del_user", role="SALES", display_name="临时账号")
    assert admin.delete(f"/api/users/{tmp_u.id}/").status_code == 204
    assert not User.objects.filter(pk=tmp_u.id).exists()

    # 8. 审计留痕检查
    assert AuditEvent.objects.filter(action="delete").count() >= 10
