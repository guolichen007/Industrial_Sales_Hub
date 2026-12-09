"""R03.2：QuotePreset 个人模板与团队共享模板审批发布全生命周期测试。"""
import json

import pytest
from django.test import override_settings

from apps.quotations.models import QuotePreset, QuotePresetUse, QuotePresetVersion, QuoteRevision

pytestmark = pytest.mark.django_db


def test_r032_personal_preset_isolation_and_immediate_use(client_for, base, make_quote):
    a = client_for("assistant")
    l = client_for("leader")
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)

    # 个人模板：创建后状态 PRIVATE，无需审批立即可用
    rp = a.post("/api/quote-presets/", {"name": "助理个人常用模板", "kind": "FULL", "scope": "PERSONAL", "source_quote_revision": rev_id}, format="json")
    assert rp.status_code == 201, rp.json()
    p = rp.json()
    assert p["scope"] == "PERSONAL" and p["usable"] is True and p["versions"][0]["status"] == "PRIVATE"

    # 仅创建者可见可用，其他角色（含负责人）列表不可见、应用 404/403
    assert all(x["id"] != p["id"] for x in l.get("/api/quote-presets/").json())
    assert l.post(f"/api/quote-presets/{p['id']}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code in (403, 404)

    # 创建者本人立即可应用
    ra = a.post(f"/api/quote-presets/{p['id']}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json")
    assert ra.status_code == 201


def test_r032_shared_preset_approval_publish_reject_withdraw_and_conflict(client_for, base, make_quote, users):
    a = client_for("assistant")
    l = client_for("leader")
    f = client_for("finance")
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)

    # 1) 创建 SHARED 模板：首次创建无 published_version，状态 DRAFT，不可被应用
    rp = a.post("/api/quote-presets/", {"name": "团队港口润滑模板", "kind": "FULL", "scope": "SHARED", "source_quote_revision": rev_id}, format="json")
    assert rp.status_code == 201, rp.json()
    pid = rp.json()["id"]
    assert rp.json()["published_version"] is None and rp.json()["latest_status"] == "DRAFT" and rp.json()["usable"] is False

    # DRAFT 不可应用（409 preset_unpublished）
    assert a.post(f"/api/quote-presets/{pid}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code == 409
    assert f.post(f"/api/quote-presets/{pid}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code in (403, 404, 409)

    # DRAFT 可原地修改
    v1_payload = rp.json()["versions"][0]["payload"]
    v1_edit = {**v1_payload, "commercial": {**v1_payload["commercial"], "valid_days": 45}}
    assert a.patch(f"/api/quote-presets/{pid}/versions/1/", {"payload": v1_edit, "change_note": "调整有效期为45天"}, format="json").status_code == 200

    # 2) 提交审核进入 PENDING：提交后内容不可改、仍不可被应用
    rs = a.post(f"/api/quote-presets/{pid}/versions/1/submit/", {"change_note": "首次提交团队模板"}, format="json")
    assert rs.status_code == 200 and rs.json()["latest_status"] == "PENDING"
    assert a.patch(f"/api/quote-presets/{pid}/versions/1/", {"payload": v1_payload}, format="json").status_code == 409
    assert a.post(f"/api/quote-presets/{pid}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code == 409

    # 3) 权限校验：Assistant/Finance 不能审批（403）；退回必须填写 ≥6 字理由（400）
    assert a.post(f"/api/quote-presets/{pid}/versions/1/approve/", {"review_note": "助理尝试自审通过"}, format="json").status_code == 403
    assert f.post(f"/api/quote-presets/{pid}/versions/1/approve/", {"review_note": "财务尝试审批通过"}, format="json").status_code in (403, 404)
    assert l.post(f"/api/quote-presets/{pid}/versions/1/reject/", {"review_note": "太短"}, format="json").status_code == 400

    # 4) 负责人退回 V1：退回后不可原地修改，应复制生成新 DRAFT V2
    rr = l.post(f"/api/quote-presets/{pid}/versions/1/reject/", {"review_note": "请补充质保期条款后再提交"}, format="json")
    assert rr.status_code == 200 and rr.json()["latest_status"] == "REJECTED"
    assert a.patch(f"/api/quote-presets/{pid}/versions/1/", {"payload": v1_payload}, format="json").status_code == 409

    # 5) 复制退回版本 V1 生成 V2 草稿 → 提交 → 撤回 → 撤回后不可继续审批
    r_v2 = a.post(f"/api/quote-presets/{pid}/versions/", {"copy_from_version": 1, "change_note": "补充质保条款"}, format="json")
    assert r_v2.status_code == 201 and r_v2.json()["current_version"] == 2
    assert a.post(f"/api/quote-presets/{pid}/versions/2/submit/", {}, format="json").status_code == 200
    assert a.post(f"/api/quote-presets/{pid}/versions/2/withdraw/", {"note": "需再核对单价"}, format="json").status_code == 200
    assert l.post(f"/api/quote-presets/{pid}/versions/2/approve/", {"review_note": "尝试审批已撤回版本"}, format="json").status_code == 409

    # 6) 新建 V3 提交 → 负责人审批通过 → published_version 切换为 V3，团队可用
    r_v3 = a.post(f"/api/quote-presets/{pid}/versions/", {"copy_from_version": 2, "change_note": "核对完毕正式提交"}, format="json")
    assert r_v3.status_code == 201 and r_v3.json()["current_version"] == 3
    assert a.post(f"/api/quote-presets/{pid}/versions/3/submit/", {}, format="json").status_code == 200
    r_ok = l.post(f"/api/quote-presets/{pid}/versions/3/approve/", {"review_note": "核对条款与单价无误同意发布"}, format="json")
    assert r_ok.status_code == 200 and r_ok.json()["published_version"] == 3 and r_ok.json()["usable"] is True

    # 7) 应用发布版本 V3（幂等不重计 usage_count，不允许指定历史 V1 绕过 published_version）
    assert a.post(f"/api/quote-presets/{pid}/apply/", {"version": 1, "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code == 409
    body = {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id, "request_id": "r032-shared-apply-1"}
    q1 = a.post(f"/api/quote-presets/{pid}/apply/", body, format="json")
    assert q1.status_code == 201
    q2 = a.post(f"/api/quote-presets/{pid}/apply/", body, format="json")
    assert q2.status_code == 200 and q2.json()["id"] == q1.json()["id"]
    assert QuotePreset.objects.get(pk=pid).usage_count == 1
    assert QuotePresetUse.objects.filter(preset_version__preset_id=pid).count() == 1

    # 8) 跨公司应用默认不继承单价
    q_cross = a.post(f"/api/quote-presets/{pid}/apply/", {"legal_entity": base["ents"][1].id, "recipient": base["accs"][1].id}, format="json")
    assert q_cross.status_code == 201
    ln = QuoteRevision.objects.get(pk=q_cross.json()["latest"]["id"]).lines.first()
    assert str(ln.unit_price) == "0.00" and ln.price_confirmed is False

    # 9) base_version 冲突防护：两个基于 V3 的草稿 V4、V5，V4 先发布后，V5 审批必须 409 base_version_conflict
    assert a.post(f"/api/quote-presets/{pid}/versions/", {"copy_from_version": 3, "change_note": "候选4"}, format="json").status_code == 201
    assert a.post(f"/api/quote-presets/{pid}/versions/", {"copy_from_version": 3, "change_note": "候选5"}, format="json").status_code == 201
    assert a.post(f"/api/quote-presets/{pid}/versions/4/submit/", {}, format="json").status_code == 200
    assert l.post(f"/api/quote-presets/{pid}/versions/4/approve/", {"review_note": "先发布候选版本4"}, format="json").status_code == 200
    assert a.post(f"/api/quote-presets/{pid}/versions/5/submit/", {}, format="json").status_code == 200
    r_conf = l.post(f"/api/quote-presets/{pid}/versions/5/approve/", {"review_note": "尝试覆盖已发布版本4"}, format="json")
    assert r_conf.status_code == 409 and r_conf.json()["code"] == "base_version_conflict"

    # 10) LEGACY_PUBLISHED 兼容模板可正常应用
    leg = QuotePreset.objects.create(name="历史兼容模板", legal_entity=base["ents"][0], kind="TERMS_ONLY", scope="SHARED", current_version=1, created_by=users["assistant"])
    leg_v = QuotePresetVersion.objects.create(preset=leg, version=1, status="LEGACY_PUBLISHED", payload={"schema_version": 1, "kind": "TERMS_ONLY", "commercial": {"valid_days": 30}, "lines": []}, created_by=users["assistant"])
    leg.published_version = leg_v
    leg.save(update_fields=["published_version"])
    assert a.post(f"/api/quote-presets/{leg.id}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code == 201


@override_settings(FINANCE_QUOTE=True)
def test_r032_qa_finance_cannot_read_unpublished_preset_versions(client_for, base, make_quote):
    """P1：FINANCE_QUOTE 开启时，财务只能读取已发布版本，严禁泄露未发布 DRAFT/PENDING 版本的 payload 与价格。"""
    a = client_for("assistant")
    l = client_for("leader")
    f = client_for("finance")
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)

    # 发布 V1
    rp = a.post("/api/quote-presets/", {
        "name": "财务隔离验证模板", "kind": "FULL", "scope": "SHARED",
        "source_quote_revision": rev_id, "submit_now": True,
    }, format="json")
    assert rp.status_code == 201
    pid = rp.json()["id"]
    assert l.post(f"/api/quote-presets/{pid}/versions/1/approve/", {"review_note": "批准正式发布V1版本"}, format="json").status_code == 200

    # 创建未发布 V2（含机密调价与未发布备注），提交至 PENDING
    v1_payload = l.get(f"/api/quote-presets/{pid}/").json()["versions"][0]["payload"]
    v2_payload = {
        **v1_payload,
        "lines": [{**v1_payload["lines"][0], "unit_price": "88888.88"}],
    }
    assert a.post(f"/api/quote-presets/{pid}/versions/", {"payload": v2_payload, "change_note": "机密未发布调价V2"}, format="json").status_code == 201
    assert a.post(f"/api/quote-presets/{pid}/versions/2/submit/", {}, format="json").status_code == 200

    # 财务读取详情：只能看到已发布 V1，严禁包含 V2 payload / 机密价格 / 变更说明
    rf = f.get(f"/api/quote-presets/{pid}/")
    assert rf.status_code == 200
    fd = rf.json()
    assert fd["published_version"] == 1
    assert [v["version"] for v in fd["versions"]] == [1]
    raw_f = json.dumps(fd, ensure_ascii=False)
    assert "88888.88" not in raw_f
    assert "机密未发布调价V2" not in raw_f

    # 财务仍可正常应用已发布 V1
    assert f.post(f"/api/quote-presets/{pid}/apply/", {"legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id}, format="json").status_code == 201

    # Assistant 与 Leader 仍可完整查看 V1 + V2 历史
    assert [v["version"] for v in a.get(f"/api/quote-presets/{pid}/").json()["versions"]] == [2, 1]
    assert [v["version"] for v in l.get(f"/api/quote-presets/{pid}/").json()["versions"]] == [2, 1]
