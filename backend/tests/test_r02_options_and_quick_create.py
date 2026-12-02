"""R02-02：options 搜索接口 + 报价内快速新增主数据（白名单/权限/幂等）。"""
import pytest

pytestmark = pytest.mark.django_db


def test_R02_02_options_endpoints_and_pagination(client_for, base):
    a = client_for("assistant")
    for path in ("/api/projects/options/", "/api/accounts/options/", "/api/products/options/", "/api/contacts/options/?account=1"):
        r = a.get(path)
        assert r.status_code == 200, (path, r.content)
        d = r.json()
        assert isinstance(d["results"], list) and "has_more" in d and d["page_size"] <= 50
    # 分页上限 50 强制
    r = a.get("/api/projects/options/?page_size=999")
    assert r.json()["page_size"] == 50
    # contacts 无 account → 空
    assert a.get("/api/contacts/options/").json()["results"] == []


def test_R02_02_options_ranking_and_no_price_leak(client_for, base, settings):
    from apps.products.models import Product, ProductCategory

    settings.FINANCE_QUOTE = True
    cat = ProductCategory.objects.create(name="测试类别R02")
    Product.objects.create(sku="R02-A-1", model="A1", name="含税测试品A", category=cat, base_price="123.45")
    Product.objects.create(sku="R02-A-2", model="A2", name="测试品A前缀", category=cat, base_price="99")
    # 精确 sku 匹配排最前
    a = client_for("assistant")
    rows = a.get("/api/products/options/?q=R02-A-1").json()["results"]
    assert rows and rows[0]["sku"] == "R02-A-1"
    # 财务（FINANCE_QUOTE 基线授予 product.see_price）可见参考价；销售/管理员可见目录但无价格
    f = client_for("finance")
    r = f.get("/api/products/options/?q=R02-A-1").json()["results"]
    assert r and r[0].get("base_price") == "123.45"
    for who in ("sales", "admin"):
        rows = client_for(who).get("/api/products/options/?q=R02-A-1").json()["results"]
        assert rows and "base_price" not in rows[0], who


def test_R02_02_quick_create_product_roles_and_whitelist(client_for, base, settings):
    settings.FINANCE_QUOTE = True
    from apps.products.models import Product, ProductCategory

    cat = ProductCategory.objects.create(name="R02快速新增类别")
    # 财务受限新建：technical_desc 被白名单忽略；sku 唯一
    f = client_for("finance")
    r = f.post("/api/quotations/quick-create-product/", {"sku": "R02-FIN-1", "model": "FM1", "name": "财务新增品", "category": cat.id, "unit": "台", "tax_rate": "0.13", "base_price": "100.00", "technical_desc": "不应入库"}, format="json")
    assert r.status_code == 201, r.json()
    p = Product.objects.get(sku="R02-FIN-1")
    assert p.technical_desc == ""  # 白名单外字段被丢弃
    # 重复 sku → 409
    r2 = f.post("/api/quotations/quick-create-product/", {"sku": "R02-FIN-1", "model": "FM1", "name": "重复", "category": cat.id}, format="json")
    assert r2.status_code == 409
    # 商务可建全字段
    r3 = client_for("assistant").post("/api/quotations/quick-create-product/", {"sku": "R02-AS-1", "model": "AM1", "name": "商务新增品", "category": cat.id, "technical_desc": "技术说明", "params": []}, format="json")
    assert r3.status_code == 201 and Product.objects.get(sku="R02-AS-1").technical_desc == "技术说明"
    # 销售/管理员 403
    assert client_for("sales").post("/api/quotations/quick-create-product/", {"sku": "R02-S-1", "model": "x", "name": "x", "category": cat.id}, format="json").status_code == 403
    assert client_for("admin").post("/api/quotations/quick-create-product/", {"sku": "R02-AD-1", "model": "x", "name": "x", "category": cat.id}, format="json").status_code == 403


def test_R02_02_quick_create_account_duplicate_and_roles(client_for, base, settings):
    settings.FINANCE_QUOTE = True
    from apps.organizations.models import Account

    f = client_for("finance")
    r = f.post("/api/quotations/quick-create-account/", {"name": "R02测试客户（上海）有限公司"}, format="json")
    assert r.status_code == 201, r.json()
    aid = r.json()["id"]
    # 同名/名称相近 → 409（normalize_name 去后缀）
    r2 = f.post("/api/quotations/quick-create-account/", {"name": "R02测试客户（上海）有限公司"}, format="json")
    assert r2.status_code == 409 and str(aid) in r2.json()["message"]
    # 销售 403（无 quote.master_create）
    assert client_for("sales").post("/api/quotations/quick-create-account/", {"name": "销售不该建"}, format="json").status_code == 403
    # 联系人归属校验：account 必须存在
    r3 = f.post("/api/quotations/quick-create-contact/", {"account": aid, "name": "R02联系人", "mobile": "13800000000"}, format="json")
    assert r3.status_code == 201 and r3.json()["account"] == aid
    assert client_for("sales").post("/api/quotations/quick-create-contact/", {"account": aid, "name": "x"}, format="json").status_code == 403


def test_R02_02_quick_create_project_and_visibility(client_for, base, settings):
    settings.FINANCE_QUOTE = True
    from apps.projects.models import Project

    a = client_for("assistant")
    r = a.post("/api/quotations/quick-create-project/", {"name": "R02快速项目", "industry": "港口", "machine_type": "斗轮机"}, format="json")
    assert r.status_code == 201, r.json()
    p = Project.objects.get(pk=r.json()["id"])
    assert p.code and p.name == "R02快速项目" and p.industry == "港口"
    # 财务（BUSINESS 口径）可快速建项目；销售无报价入口 403
    assert client_for("finance").post("/api/quotations/quick-create-project/", {"name": "R02财务项目"}, format="json").status_code == 201
    assert client_for("sales").post("/api/quotations/quick-create-project/", {"name": "x"}, format="json").status_code == 403
    # 新项目出现在项目 options 中
    rows = a.get("/api/projects/options/?q=R02快速项目").json()["results"]
    assert any(x["id"] == p.id for x in rows)


def test_R02_02_legal_entities_template_ready_for_finance(client_for, base, settings):
    settings.FINANCE_QUOTE = True
    f = client_for("finance")
    rows = f.get("/api/legal-entities/").json()
    assert rows and all("template_ready" in r and isinstance(r["template_ready"], bool) for r in rows)
    assert all("signoff" not in r for r in rows)  # 不暴露签收管理详情
