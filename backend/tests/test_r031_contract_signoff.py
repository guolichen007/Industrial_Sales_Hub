"""R03.1：合同模板独立签收、配置变化失效、旧签收不阻止重签与试用报价拦截验证。"""
import pytest

from apps.organizations.models import TemplateSignoff

pytestmark = pytest.mark.django_db


def _preview_and_confirm_contract(client, ent_id):
    rp = client.post(f"/api/legal-entities/{ent_id}/contract-signoff-preview/", {}, format="json")
    assert rp.status_code == 200 and rp.content.startswith(b"%PDF")
    sha = rp["X-Preview-Pdf-Sha256"]
    rc = client.post(f"/api/legal-entities/{ent_id}/contract-signoff-preview-confirm/", {"preview_pdf_sha256": sha}, format="json")
    assert rc.status_code == 200
    return sha


def test_contract_signoff_independent_and_config_bound(client_for, base):
    ent = base["ents"][0]
    TemplateSignoff.objects.filter(entity=ent, template_key="CONTRACT").delete()

    leader_c = client_for("leader")
    asst_c = client_for("assistant")
    admin_c = client_for("admin")

    # 1) 即使报价已签收，合同仍为 NEVER_SIGNED
    e0 = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e0["signoff"] is not None
    assert e0["contract_template_signed"] is False
    assert e0["contract_signoff_status"]["status"] == "NEVER_SIGNED"

    # ADMIN 不能批准合同模板
    assert admin_c.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {"note": "管理员尝试批准合同模板"}, format="json").status_code == 403

    from apps.organizations.services import CONTRACT_SIGNOFF_CHECKLIST

    # 2) LEADER 批准合同模板（须先完成合同样张预览确认），LegalEntitySerializer 立即返回 contract_template_signed=True
    csha1 = _preview_and_confirm_contract(leader_c, ent.id)
    r = leader_c.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {
        "note": "已核对合同主体、条款、违约责任与签署栏",
        "checklist": list(CONTRACT_SIGNOFF_CHECKLIST),
        "preview_pdf_sha256": csha1,
    }, format="json")
    assert r.status_code == 201, r.json()
    assert r.json()["contract_template_signed"] is True
    assert r.json()["contract_signoff_status"]["status"] == "SIGNED"

    # 3) 修改仅影响报价的字段（intro_text），合同批准不受影响（R03.2 直接 PATCH 需走变更申请）
    assert leader_c.patch(f"/api/legal-entities/{ent.id}/", {"intro_text": "新的报价开头语"}, format="json").status_code == 409
    ent.intro_text = "新的报价开头语"
    ent.save(update_fields=["intro_text"])
    e_after_quote_only = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e_after_quote_only["signoff"] is None  # 报价签收失效
    assert e_after_quote_only["contract_template_signed"] is True  # 合同批准仍有效

    # 4) 修改合同主体配置（bank_account），合同批准自动失效（CONFIG_CHANGED）
    ent.bank_account = "6222000011112222"
    ent.save(update_fields=["bank_account"])
    e_cfg = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e_cfg["contract_template_signed"] is False
    assert e_cfg["contract_signoff_status"]["status"] == "CONFIG_CHANGED"

    # 5) 旧配置批准不阻止重新批准，历史记录保留
    csha2 = _preview_and_confirm_contract(leader_c, ent.id)
    r_re = leader_c.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {"note": "银行账号变更后重新核对并批准合同模板", "checklist": list(CONTRACT_SIGNOFF_CHECKLIST), "preview_pdf_sha256": csha2}, format="json")
    assert r_re.status_code == 201 and r_re.json()["contract_template_signed"] is True
    hist = leader_c.get(f"/api/legal-entities/{ent.id}/signoffs/").json()
    contract_hist = [h for h in hist if h["template_key"] == "CONTRACT"]
    assert len(contract_hist) == 2

    # 6) 撤销合同批准后状态变为 REVOKED
    r_rev = leader_c.post(f"/api/legal-entities/{ent.id}/signoff-contract/revoke/", {"reason": "合同条款需法务复审"}, format="json")
    assert r_rev.status_code == 200 and r_rev.json()["contract_template_signed"] is False
    assert r_rev.json()["contract_signoff_status"]["status"] == "REVOKED"

    # 7) 试用报价不能进入正式合同
    TemplateSignoff.objects.filter(entity=base["ents"][2]).delete()
    q_trial = asst_c.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][2].id}, format="json").json()
    rid_t = q_trial["latest"]["id"]
    asst_c.post(f"/api/quote-revisions/{rid_t}/lines/", {"product": base["prods"][0].id, "qty": "1", "unit_price": "10000"}, format="json")
    assert asst_c.post(f"/api/quote-revisions/{rid_t}/render/", {"trial": True}, format="json").status_code == 200
    r_doc = asst_c.post("/api/contract-documents/", {
        "project": base["p_sales"].id,
        "legal_entity": base["ents"][2].id,
        "customer": base["accs"][0].id,
        "source_quote_revision": rid_t,
    }, format="json")
    assert r_doc.status_code in (400, 409)
