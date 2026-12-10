"""R03.1：报价模板签收全场景验证（权限、配置哈希失效、换版失效、撤销、历史保留）。"""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.organizations.models import TemplateSignoff

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def _make_png(color=(20, 60, 120)):
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(buf, "PNG")
    return SimpleUploadedFile("logo.png", buf.getvalue(), content_type="image/png")


def _preview_and_confirm_quote(client, ent_id):
    rp = client.post(f"/api/legal-entities/{ent_id}/signoff-preview/", {}, format="json")
    assert rp.status_code == 200 and rp.content.startswith(b"%PDF")
    sha = rp["X-Preview-Pdf-Sha256"]
    rc = client.post(f"/api/legal-entities/{ent_id}/signoff-preview-confirm/", {"preview_pdf_sha256": sha}, format="json")
    assert rc.status_code == 200
    return sha


def test_quote_signoff_permissions_invalidation_and_history(client_for, base, users):
    # 使用未签收的主体 ents[2]（先清空其已有签收以确保干净起点）
    ent = base["ents"][2]
    TemplateSignoff.objects.filter(entity=ent).delete()

    admin_c = client_for("admin")
    leader_c = client_for("leader")
    asst_c = client_for("assistant")

    # 初始状态：NEVER_SIGNED
    e0 = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e0["signoff"] is None
    assert e0["signoff_status"]["status"] == "NEVER_SIGNED"
    assert e0["signoff_status"]["previous_version"] is None

    # 1) ADMIN 单角色不能签收
    assert admin_c.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "管理员尝试签收报价模板"}, format="json").status_code == 403

    from apps.organizations.services import QUOTE_SIGNOFF_CHECKLIST

    # 2) LEADER 可以签收（须先预览并确认样张，携带完整核对清单）
    sha1 = _preview_and_confirm_quote(leader_c, ent.id)
    r_sign = leader_c.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "已核对公司抬头、Logo、税率金额与商务条款样张",
        "checklist": list(QUOTE_SIGNOFF_CHECKLIST),
        "preview_pdf_sha256": sha1,
    }, format="json")
    assert r_sign.status_code == 201, r_sign.json()
    assert r_sign.json()["signoff_status"]["status"] == "SIGNED"

    # 3) 签收后正式报价成功
    q = asst_c.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent.id}, format="json").json()
    rid = q["latest"]["id"]
    asst_c.post(f"/api/quote-revisions/{rid}/lines/", {"product": base["prods"][0].id, "qty": "1", "unit_price": "10000", "part_location": "行走机构"}, format="json")
    assert asst_c.post(f"/api/quote-revisions/{rid}/render/").status_code == 200

    # 4) 修改地址后旧签收失效（CONFIG_CHANGED），且旧签收不阻止重新签收（R03.2 直接 PATCH 返回 409 change_request_required）
    assert leader_c.patch(f"/api/legal-entities/{ent.id}/", {"address": "北京市朝阳区新地址 88 号"}, format="json").status_code == 409
    ent.address = "北京市朝阳区新地址 88 号"
    ent.save(update_fields=["address"])
    e_addr = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e_addr["signoff"] is None
    assert e_addr["signoff_status"]["status"] == "CONFIG_CHANGED"

    # 5) ADMIN + LEADER 双角色可以重新签收
    User.objects.create_user(username="dual_sign", password=PW, display_name="高齐", role="ADMIN", additional_roles=["LEADER"])
    dual_c = APIClient()
    assert dual_c.post("/api/auth/login/", {"username": "dual_sign", "password": PW}, format="json").status_code == 200
    sha2 = _preview_and_confirm_quote(dual_c, ent.id)
    r_re = dual_c.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "地址变更后重新核对样张并签收", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": sha2}, format="json")
    assert r_re.status_code == 201 and r_re.json()["signoff_status"]["status"] == "SIGNED"

    # 6) 修改默认商务条款后旧签收失效
    ent.default_terms = "1. 货到验收付款\n2. 质保 18 个月"
    ent.save(update_fields=["default_terms"])
    assert leader_c.get(f"/api/legal-entities/{ent.id}/").json()["signoff_status"]["status"] == "CONFIG_CHANGED"
    sha3 = _preview_and_confirm_quote(dual_c, ent.id)
    assert dual_c.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "条款变更后重新核对样张并签收", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": sha3}, format="json").status_code == 201

    # 7) 更换 Logo 后旧签收失效（R03.2 直接上传正式 Logo 返回 409 change_request_required）
    assert leader_c.post(f"/api/legal-entities/{ent.id}/logo/", {"file": _make_png((10, 90, 200))}, format="multipart").status_code == 409
    ent.logo_sha256 = "f" * 64
    ent.save(update_fields=["logo_sha256"])
    assert leader_c.get(f"/api/legal-entities/{ent.id}/").json()["signoff_status"]["status"] == "CONFIG_CHANGED"
    sha4 = _preview_and_confirm_quote(dual_c, ent.id)
    assert dual_c.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "更换 Logo 后重新核对样张并签收", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": sha4}, format="json").status_code == 201

    # 8) 撤销签收后状态 REVOKED，只能生成试用报价
    assert dual_c.post(f"/api/legal-entities/{ent.id}/signoff/revoke/", {"reason": "发现页眉字号需微调"}, format="json").status_code == 200
    e_rev = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e_rev["signoff"] is None and e_rev["signoff_status"]["status"] == "REVOKED"
    q2 = asst_c.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent.id}, format="json").json()
    rid2 = q2["latest"]["id"]
    asst_c.post(f"/api/quote-revisions/{rid2}/lines/", {"product": base["prods"][0].id, "qty": "1", "unit_price": "10000"}, format="json")
    r_formal = asst_c.post(f"/api/quote-revisions/{rid2}/render/")
    assert r_formal.status_code == 409 and r_formal.json()["code"] == "template_unsigned"
    r_trial = asst_c.post(f"/api/quote-revisions/{rid2}/render/", {"trial": True}, format="json")
    assert r_trial.status_code == 200 and r_trial.json()["is_trial"] is True

    # 9) r5 签收不能授权 r6（VERSION_CHANGED）
    TemplateSignoff.objects.filter(entity=ent).delete()
    ent.refresh_from_db()
    TemplateSignoff.objects.create(
        entity=ent, template_key=ent.template_key, template_version="2026.12-r5",
        config_sha256=ent.signoff_config_sha256(), config={}, note="历史 r5 签收", signed_by=users["leader"],
    )
    e_ver = leader_c.get(f"/api/legal-entities/{ent.id}/").json()
    assert e_ver["signoff"] is None
    assert e_ver["signoff_status"]["status"] == "VERSION_CHANGED"
    assert e_ver["signoff_status"]["previous_version"] == "2026.12-r5"
    assert e_ver["signoff_status"]["current_version"] == "2026.12-r10"
    # 重签 r9 成功且保留 r5 历史记录
    sha5 = _preview_and_confirm_quote(dual_c, ent.id)
    assert dual_c.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "升级 r9 后重新核对签收", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": sha5}, format="json").status_code == 201
    hist = leader_c.get(f"/api/legal-entities/{ent.id}/signoffs/").json()
    assert {h["template_version"] for h in hist} >= {"2026.12-r5", "2026.12-r10"}
