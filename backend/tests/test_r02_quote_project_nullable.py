"""R02-02：报价可无项目（独立报价）——创建/列表/补关联/快照/订单反例。"""
import pytest

pytestmark = pytest.mark.django_db


def test_R02_02_create_quote_without_project(client_for, base):
    a = client_for("assistant")
    r = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json")
    assert r.status_code == 201, r.json()
    d = r.json()
    assert d["project"] is None and d["project_name"] == "" and d["project_code"] == ""
    # unlinked=1 筛选命中；按项目筛选不命中
    assert any(x["id"] == d["id"] for x in a.get("/api/quotations/?unlinked=1").json())
    assert all(x["id"] != d["id"] for x in a.get(f"/api/quotations/?project={base['p_sales'].id}").json())


def test_R02_02_quote_project_assignable_before_frozen(client_for, base):
    a = client_for("assistant")
    q = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    r = a.patch(f"/api/quotations/{q['id']}/", {"project": base["p_sales"].id}, format="json")
    assert r.status_code == 200 and r.json()["project"] == base["p_sales"].id
    r2 = a.patch(f"/api/quotations/{q['id']}/", {"project": None}, format="json")
    assert r2.status_code == 200 and r2.json()["project"] is None


def test_R02_02_snapshot_project_shape_when_unlinked(client_for, base):
    """无项目报价生成后，快照 project 保持兼容 shape（id=null/code=''/name=''，对外不出现 None 文本）。"""
    from apps.quotations.models import QuoteRevision

    a = client_for("assistant")
    q = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    rid = q["latest"]["id"]
    a.post(f"/api/quote-revisions/{rid}/lines/", {"product": base["prods"][0].id, "qty": "1", "unit_price": "39000"}, format="json")
    assert a.post(f"/api/quote-revisions/{rid}/render/").status_code == 200
    snap = QuoteRevision.objects.get(pk=rid).snapshot
    assert snap["project"] == {"id": None, "code": "", "name": ""}


def test_R02_02_order_from_unlinked_quote_requires_real_project(client_for, base):
    """无项目报价发起订单：必须选择真实项目（order.project 必填），卡点不在项目校验；
    已关联项目的报价不得跨项目套用。"""
    a = client_for("assistant")
    q = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    r = a.post("/api/order-confirmations/", {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "quote": q["id"], "basis": "LEADER", "contract_amount": "1000"}, format="json")
    assert r.status_code in (400, 409), r.json()  # 无冻结版本被拒（项目校验已通过）
    q2 = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    r2 = a.post("/api/order-confirmations/", {"project": base["p_other"].id, "legal_entity": base["ents"][0].id, "quote": q2["id"], "basis": "LEADER", "contract_amount": "1"}, format="json")
    assert r2.status_code == 400 and "报价不属于该项目" in str(r2.json())
