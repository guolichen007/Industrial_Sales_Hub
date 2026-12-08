"""R03-01：产品型号库精简、SKU 服务端生成、固定品牌、报价行价格确认与供货类型快照。"""
import pytest

from apps.organizations.models import Account, BusinessOption, LegalEntity
from apps.products.models import BRANDS, Product, ProductCategory
from apps.quotations.models import Quote, QuoteLine, QuoteRevision

pytestmark = pytest.mark.django_db


def _seed_supply_type(name="电缆卷筒"):
    opt, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name=name, defaults={"active": True})
    return opt


def test_r03_01_brands_and_auto_sku(client_for, base):
    """三个品牌选项固定；新增产品不要求 SKU，由服务端自动生成唯一 PRD- 编码；旧产品数据保留且旧 SKU 可搜索。"""
    a = client_for("assistant")
    cat = ProductCategory.objects.first() or ProductCategory.objects.create(name="通用类")
    st = _seed_supply_type("电缆卷筒")

    # 1. 品牌选项接口
    rb = a.get("/api/products/brands/")
    assert rb.status_code == 200
    vals = [x["value"] for x in rb.json()]
    assert vals == ["Field", "Bolenteck", "Kelad"]
    assert [b[0] for b in BRANDS] == ["Field", "Bolenteck", "Kelad"]

    # 2. 产品库新建不传 SKU
    r1 = a.post("/api/products/", {"model": "CR-100", "name": "电缆卷筒", "category": cat.id, "brand": "Bolenteck", "supply_type": st.id}, format="json")
    assert r1.status_code == 201, r1.content
    p1 = r1.json()
    assert p1["sku"].startswith("PRD-")
    assert p1["brand"] == "Bolenteck"
    assert p1["supply_type"] == st.id
    assert p1["supply_type_name"] == "电缆卷筒"

    # 3. 再次新建生成不同唯一 SKU
    r2 = a.post("/api/products/", {"model": "CR-200", "name": "集电滑环", "category": cat.id, "brand": "Field"}, format="json")
    assert r2.status_code == 201
    assert r2.json()["sku"].startswith("PRD-")
    assert r2.json()["sku"] != p1["sku"]

    # 4. 非法品牌拒绝
    r_bad = a.post("/api/products/", {"model": "CR-300", "name": "非法品牌", "category": cat.id, "brand": "UnknownBrand"}, format="json")
    assert r_bad.status_code == 400

    # 5. 历史产品含旧 SKU 与旧品牌：可搜索、编辑保留原品牌且旧 SKU 不可修改
    legacy = Product.objects.create(sku="LEGACY-SKU-999", model="OLD-1", name="历史产品", category=cat, brand="OldBrand", base_price="888.00")
    rs = a.get("/api/products/?q=LEGACY-SKU-999")
    assert rs.status_code == 200
    assert any(x["id"] == legacy.id for x in rs.json())

    rp = a.patch(f"/api/products/{legacy.id}/", {"name": "历史产品更新", "brand": "OldBrand", "sku": "TRY-CHANGE"}, format="json")
    assert rp.status_code == 200, rp.content
    legacy.refresh_from_db()
    assert legacy.sku == "LEGACY-SKU-999"
    assert legacy.brand == "OldBrand"
    assert legacy.name == "历史产品更新"
    assert str(legacy.base_price) == "888.00"


def test_r03_01_three_creation_entries_use_unified_service(client_for, base):
    """ProductViewSet.create / quick-create-product / save-product 均走统一 create_product 并自动生成 SKU。"""
    a = client_for("assistant")
    cat = ProductCategory.objects.first() or ProductCategory.objects.create(name="通用类")
    st = _seed_supply_type("制动器")

    # 入口 1: ProductViewSet.create
    r1 = a.post("/api/products/", {"model": "M-1", "name": "产品1", "category": cat.id, "brand": "Kelad", "supply_type": st.id}, format="json")
    assert r1.status_code == 201 and r1.json()["sku"].startswith("PRD-")

    # 入口 2: quick-create-product（不传 SKU）
    r2 = a.post("/api/quotations/quick-create-product/", {"model": "M-2", "name": "产品2", "category": cat.id, "brand": "Field", "supply_type": st.id, "request_id": "r03-qp-1"}, format="json")
    assert r2.status_code == 201 and r2.json()["sku"].startswith("PRD-")
    assert r2.json()["supply_type"] == st.id

    # 入口 3: save-product（不传 SKU）
    ent = LegalEntity.objects.first()
    acc = Account.objects.first()
    rq = a.post("/api/quotations/", {"legal_entity": ent.id, "recipient": acc.id, "title": "存库测试"}, format="json")
    assert rq.status_code == 201
    rev_id = rq.json()["revisions"][0]["id"]
    rl = a.post(f"/api/quote-revisions/{rev_id}/lines/", {"model": "M-3", "name": "非标产品3", "brand": "Bolenteck", "supply_option": st.id, "qty": "1", "unit_price": "1200.00"}, format="json")
    assert rl.status_code == 201
    line_id = rl.json()["lines"][0]["id"]
    r3 = a.post(f"/api/quote-revisions/{rev_id}/save-product/", {"line": line_id, "category": cat.id}, format="json")
    assert r3.status_code == 201 and r3.json()["sku"].startswith("PRD-")
    p3 = Product.objects.get(pk=r3.json()["id"])
    assert p3.supply_type_id == st.id


def test_r03_01_price_confirmed_and_supply_type_snapshot(client_for, base):
    """新增产品行默认 price_confirmed=False，不采用旧 base_price，未确认禁止正式生成；确认零价或录价后可通过；供货类型快照不随产品修改漂移。"""
    a = client_for("assistant")
    leader = client_for("leader")
    cat = ProductCategory.objects.first() or ProductCategory.objects.create(name="通用类")
    st1 = _seed_supply_type("电缆卷筒")
    st2 = _seed_supply_type("集电滑环")
    ent = LegalEntity.objects.first()
    acc = Account.objects.first()

    # base fixture 已完成模板签收
    prod = Product.objects.create(sku="OLD-REF-1", model="P-10", name="卷筒", category=cat, brand="Bolenteck", base_price="9999.00", supply_type=st1)

    rq = a.post("/api/quotations/", {"legal_entity": ent.id, "recipient": acc.id, "title": "价格确认测试"}, format="json")
    assert rq.status_code == 201
    rev_id = rq.json()["revisions"][0]["id"]

    # 加入产品不传 unit_price → 默认 0 且 price_confirmed=False，不使用旧 base_price 9999
    rl = a.post(f"/api/quote-revisions/{rev_id}/lines/", {"product": prod.id, "qty": "2"}, format="json")
    assert rl.status_code == 201, rl.content
    line = rl.json()["lines"][0]
    assert line["price_confirmed"] is False
    assert line["unit_price"] == "0.00"
    assert line["supply_option"] == st1.id
    assert line["supply_type"] == "电缆卷筒"

    # 修改产品的供货类型，不影响已加入的报价行快照
    prod.supply_type = st2
    prod.save()
    ln_obj = QuoteLine.objects.get(pk=line["id"])
    assert ln_obj.supply_type == "电缆卷筒"

    # 未确认价格时正式生成 PDF → 400 unconfirmed_price
    rr_fail = a.post(f"/api/quote-revisions/{rev_id}/render/", {}, format="json")
    assert rr_fail.status_code == 400
    assert rr_fail.json()["code"] == "unconfirmed_price"

    # 明确确认零价 → 允许生成 PDF
    re_zero = a.patch(f"/api/quote-revisions/{rev_id}/lines/{line['id']}/", {"unit_price": "0.00", "price_confirmed": True, "expected_version": rl.json()["lock_version"]}, format="json")
    assert re_zero.status_code == 200
    assert re_zero.json()["lines"][0]["price_confirmed"] is True

    rr_ok = a.post(f"/api/quote-revisions/{rev_id}/render/", {}, format="json")
    assert rr_ok.status_code == 200, rr_ok.content
    rev_obj = QuoteRevision.objects.get(pk=rev_id)
    assert rev_obj.snapshot["lines"][0]["supply_type"] == "电缆卷筒"
    assert rev_obj.snapshot["lines"][0]["price_confirmed"] is True
