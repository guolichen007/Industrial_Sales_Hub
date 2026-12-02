"""R02-02 缺口修复：quick-create 稳定幂等（request_id）与 assign-project 补关联。"""
import pytest

pytestmark = pytest.mark.django_db


def test_R02_02_quick_create_idempotent_replay(client_for, base, settings):
    settings.FINANCE_QUOTE = True
    from apps.products.models import Product
    from apps.products.views import ProductSerializer  # noqa: F401  （确保导入无碍）

    cat = Product.objects.first().category
    body = {"sku": "R02-IDEM-1", "model": "IM1", "name": "幂等产品", "category": cat.id, "unit": "台"}
    a = client_for("assistant")
    r1 = a.post("/api/quotations/quick-create-product/", {**body, "request_id": "rk-product-1"}, format="json")
    assert r1.status_code == 201, r1.json()
    first = r1.json()
    # 同请求同内容重放 → 200 + 原对象（不重复创建）
    r2 = a.post("/api/quotations/quick-create-product/", {**body, "request_id": "rk-product-1"}, format="json")
    assert r2.status_code == 200 and r2.json() == first
    assert Product.objects.filter(sku="R02-IDEM-1").count() == 1
    # 同 key 不同内容 → 409
    r3 = a.post("/api/quotations/quick-create-product/", {**body, "sku": "R02-IDEM-2", "request_id": "rk-product-1"}, format="json")
    assert r3.status_code == 409
    # 不同 key 正常创建
    r4 = a.post("/api/quotations/quick-create-product/", {**body, "sku": "R02-IDEM-2", "request_id": "rk-product-2"}, format="json")
    assert r4.status_code == 201


def test_R02_02_quick_create_account_idempotent_and_duplicate(client_for, base, settings):
    settings.FINANCE_QUOTE = True
    from apps.organizations.models import Account

    f = client_for("finance")
    r1 = f.post("/api/quotations/quick-create-account/", {"name": "R02幂等客户有限公司", "request_id": "rk-acc-1"}, format="json")
    assert r1.status_code == 201
    r2 = f.post("/api/quotations/quick-create-account/", {"name": "R02幂等客户有限公司", "request_id": "rk-acc-1"}, format="json")
    assert r2.status_code == 200 and r2.json()["id"] == r1.json()["id"]
    assert Account.objects.filter(name="R02幂等客户有限公司").count() == 1
    # 无 request_id 时同名称重试 → 409（唯一约束/规范化兜底，不静默合并）
    r3 = f.post("/api/quotations/quick-create-account/", {"name": "R02幂等客户有限公司"}, format="json")
    assert r3.status_code == 409


def test_R02_02_assign_project_action(client_for, base):
    from apps.contracts.models import OrderConfirmation
    from apps.quotations.models import Quote

    a = client_for("assistant")
    q = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    # 补关联真实项目成功；快照/PDF 无涉及（尚未生成）
    r = a.post(f"/api/quotations/{q['id']}/assign-project/", {"project": base["p_sales"].id}, format="json")
    assert r.status_code == 200 and r.json()["project"] == base["p_sales"].id
    # 已关联 → 409
    r2 = a.post(f"/api/quotations/{q['id']}/assign-project/", {"project": base["p_other"].id}, format="json")
    assert r2.status_code == 409
    # 有确认订单的报价禁止补关联（构造确认订单的报价）
    q2 = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    OrderConfirmation.objects.create(project=base["p_sales"], legal_entity=base["ents"][0], customer=base["accs"][0], quote_id=q2["id"], basis="LEADER", status="CONFIRMED")
    r3 = a.post(f"/api/quotations/{q2['id']}/assign-project/", {"project": base["p_sales"].id}, format="json")
    assert r3.status_code == 409 and "has_order" in r3.json()["code"]
    # 无 quote.access 角色 403
    assert client_for("sales").post(f"/api/quotations/{q['id']}/assign-project/", {"project": base["p_sales"].id}, format="json").status_code == 403
    assert client_for("admin").post(f"/api/quotations/{q['id']}/assign-project/", {"project": base["p_sales"].id}, format="json").status_code == 403
    # 补关联后列表/详情项目信息正确
    d = a.get(f"/api/quotations/{q['id']}/").json()
    assert d["project"] == base["p_sales"].id and d["project_name"] == base["p_sales"].name