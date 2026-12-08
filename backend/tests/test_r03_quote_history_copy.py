"""R03-02：指定历史版本复制（如 V1 → V3）与从历史冻结报价复制新建全新报价。"""
import pytest

from apps.quotations.models import QuoteRevision

pytestmark = pytest.mark.django_db


def test_r03_02_copy_specific_revision_v1_to_v3(client_for, base, make_quote):
    a = client_for("assistant")
    q_id, v1_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    v1_pdf_before = a.get(f"/api/quote-revisions/{v1_id}/pdf/").content

    # 默认不传 source_revision_id → 从最新 V1 复制为 V2，修改数量并冻结
    r_v2 = a.post(f"/api/quotations/{q_id}/revisions/", {}, format="json")
    assert r_v2.status_code == 201
    v2 = r_v2.json()
    assert v2["version"] == 2
    ln2 = v2["lines"][0]
    a.patch(f"/api/quote-revisions/{v2['id']}/lines/{ln2['id']}/", {"qty": "5", "expected_version": v2["lock_version"]}, format="json")
    assert a.post(f"/api/quote-revisions/{v2['id']}/render/").status_code == 200

    # 指定 V1 复制为 V3：版本号为 3，内容继承自 V1（qty=2）而非 V2（qty=5）
    r_v3 = a.post(f"/api/quotations/{q_id}/revisions/", {"source_revision_id": v1_id}, format="json")
    assert r_v3.status_code == 201, r_v3.content
    v3 = r_v3.json()
    assert v3["version"] == 3
    assert v3["status"] == "DRAFT"
    assert float(v3["lines"][0]["qty"]) == 2.0

    # 已有 DRAFT 时再次复制 → 返回 draft_exists
    r_dup = a.post(f"/api/quotations/{q_id}/revisions/", {"source_revision_id": v1_id}, format="json")
    assert r_dup.status_code == 409
    assert r_dup.json()["code"] == "draft_exists"

    # 旧冻结 PDF 字节完全不变
    assert a.get(f"/api/quote-revisions/{v1_id}/pdf/").content == v1_pdf_before


def test_r03_02_copy_from_revision_new_quote_and_legacy_guard(client_for, base, make_quote):
    a = client_for("assistant")
    q_id, v1_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)

    # 同公司复制新建报价：新编号、V1 草稿、默认继承价格、新客户
    rc = a.post(
        "/api/quotations/copy-from-revision/",
        {
            "source_revision_id": v1_id,
            "legal_entity": base["ents"][0].id,
            "recipient": base["accs"][1].id,
            "project": base["p_other"].id,
            "request_id": "copy-rev-same-1",
        },
        format="json",
    )
    assert rc.status_code == 201, rc.content
    q_new = rc.json()
    assert q_new["id"] != q_id
    assert q_new["recipient"] == base["accs"][1].id
    rev_new = QuoteRevision.objects.get(pk=q_new["latest"]["id"])
    assert rev_new.version == 1
    assert str(rev_new.lines.first().unit_price) == "39000.00"
    assert rev_new.lines.first().price_confirmed is True

    # 跨公司复制：默认不继承价格
    rc_cross = a.post(
        "/api/quotations/copy-from-revision/",
        {
            "source_revision_id": v1_id,
            "legal_entity": base["ents"][1].id,
            "recipient": base["accs"][1].id,
            "request_id": "copy-rev-cross-1",
        },
        format="json",
    )
    assert rc_cross.status_code == 201, rc_cross.content
    rev_cross = QuoteRevision.objects.get(pk=rc_cross.json()["latest"]["id"])
    assert str(rev_cross.lines.first().unit_price) == "0.00"
    assert rev_cross.lines.first().price_confirmed is False

    # LEGACY 价格口径版本：不允许静默继承价格，但允许 copy_prices=False 复制结构后人工录价
    QuoteRevision.objects.filter(pk=v1_id).update(pricing_policy=QuoteRevision.PRICING_LEGACY)
    rc_leg_fail = a.post(
        "/api/quotations/copy-from-revision/",
        {"source_revision_id": v1_id, "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id, "copy_prices": True},
        format="json",
    )
    assert rc_leg_fail.status_code == 400
    assert rc_leg_fail.json()["code"] == "legacy_pricing_policy"

    rc_leg_ok = a.post(
        "/api/quotations/copy-from-revision/",
        {"source_revision_id": v1_id, "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id, "copy_prices": False},
        format="json",
    )
    assert rc_leg_ok.status_code == 201
    rev_leg = QuoteRevision.objects.get(pk=rc_leg_ok.json()["latest"]["id"])
    assert rev_leg.lines.first().price_confirmed is False
