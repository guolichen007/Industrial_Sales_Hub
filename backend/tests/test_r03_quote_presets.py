"""R03-02：报价常用模板库（完整模板/条款模板、版本不可变、使用次数、幂等、跨公司价格保护）。"""
import pytest

from apps.quotations.models import Quote, QuotePreset, QuotePresetUse, QuotePresetVersion, QuoteRevision

pytestmark = pytest.mark.django_db


def test_r03_02_preset_full_and_terms_only_and_versioning(client_for, base, make_quote):
    a = client_for("assistant")
    # 权限：销售/管理员 403
    assert client_for("sales").get("/api/quote-presets/").status_code == 403
    assert client_for("admin").get("/api/quote-presets/").status_code == 403

    q_id, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    # 另存为完整报价模板
    rp = a.post("/api/quote-presets/", {"name": "港口润滑标准报价", "kind": "FULL", "source_quote_revision": rev_id}, format="json")
    assert rp.status_code == 201, rp.content
    preset = rp.json()
    assert preset["current_version"] == 1
    assert preset["usage_count"] == 0
    assert preset["line_count"] == 1
    # 模板快照绝不保存客户、项目、编号、银行账号、发件人
    payload_str = str(preset["payload"])
    assert base["accs"][0].name not in payload_str
    assert "bank_account" not in payload_str
    assert "sender" not in payload_str

    # 更新模板内容必须生成新版本，V1 不可变
    v1_payload_before = dict(QuotePresetVersion.objects.get(preset_id=preset["id"], version=1).payload)
    new_payload = {
        "commercial": {**preset["payload"]["commercial"], "valid_days": 45, "payment_terms": "预付30%"},
        "lines": preset["payload"]["lines"],
    }
    rv2 = a.post(f"/api/quote-presets/{preset['id']}/versions/", {"payload": new_payload}, format="json")
    assert rv2.status_code == 201, rv2.content
    assert rv2.json()["current_version"] == 2
    assert QuotePresetVersion.objects.get(preset_id=preset["id"], version=1).payload == v1_payload_before

    # 应用完整模板（给不同客户，验证不继承旧客户 + 幂等）
    body = {
        "legal_entity": base["ents"][0].id,
        "recipient": base["accs"][1].id,
        "project": base["p_other"].id,
        "title": "新客户应用模板",
        "request_id": "preset-apply-1",
    }
    ra1 = a.post(f"/api/quote-presets/{preset['id']}/apply/", body, format="json")
    assert ra1.status_code == 201, ra1.content
    q_new = ra1.json()
    assert q_new["recipient"] == base["accs"][1].id
    assert q_new["code"] != Quote.objects.get(pk=q_id).code
    assert QuotePreset.objects.get(pk=preset["id"]).usage_count == 1
    assert QuotePresetUse.objects.filter(preset_version__preset_id=preset["id"]).count() == 1

    # 同 request_id 同内容重试 → 200 重放，不重复创建、usage_count 不增加
    ra2 = a.post(f"/api/quote-presets/{preset['id']}/apply/", body, format="json")
    assert ra2.status_code == 200
    assert ra2.json()["id"] == q_new["id"]
    assert QuotePreset.objects.get(pk=preset["id"]).usage_count == 1

    # 同 request_id 不同内容 → 409
    ra3 = a.post(f"/api/quote-presets/{preset['id']}/apply/", {**body, "title": "冲突内容"}, format="json")
    assert ra3.status_code == 409

    # 跨公司应用模板：默认不继承价格（unit_price=0, price_confirmed=False）
    ra_cross = a.post(
        f"/api/quote-presets/{preset['id']}/apply/",
        {"legal_entity": base["ents"][1].id, "recipient": base["accs"][1].id, "request_id": "preset-cross-1"},
        format="json",
    )
    assert ra_cross.status_code == 201, ra_cross.content
    cross_rev = QuoteRevision.objects.get(pk=ra_cross.json()["latest"]["id"])
    cross_ln = cross_rev.lines.first()
    assert str(cross_ln.unit_price) == "0.00"
    assert cross_ln.price_confirmed is False

    # 仅商务条款模板：不带产品行
    rt = a.post("/api/quote-presets/", {"name": "通用商务条款", "kind": "TERMS_ONLY", "source_quote_revision": rev_id}, format="json")
    assert rt.status_code == 201
    assert rt.json()["line_count"] == 0
    rt_apply = a.post(
        f"/api/quote-presets/{rt.json()['id']}/apply/",
        {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id},
        format="json",
    )
    assert rt_apply.status_code == 201
    assert QuoteRevision.objects.get(pk=rt_apply.json()["latest"]["id"]).lines.count() == 0

    # 列表排序：按使用次数降序（港口润滑标准报价 usage=2 在 通用商务条款 usage=1 之前）
    rl = a.get("/api/quote-presets/").json()
    assert rl[0]["id"] == preset["id"]
    assert rl[0]["usage_count"] == 2
