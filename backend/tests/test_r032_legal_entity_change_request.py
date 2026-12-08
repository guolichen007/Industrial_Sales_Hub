"""R03.2：LegalEntity 公司正式模板变更申请、禁止绕过审批、候选预览、原子自动签收与 STALE 冲突测试。"""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.organizations.models import LegalEntity, LegalEntityChangeRequest, TemplateSignoff

pytestmark = pytest.mark.django_db


def _png_file(color=(15, 70, 140)):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, "PNG")
    return SimpleUploadedFile("candidate_logo.png", buf.getvalue(), content_type="image/png")


def test_r032_direct_patch_and_logo_blocked_and_full_change_request_flow(client_for, base, make_quote):
    ent = base["ents"][0]
    a = client_for("assistant")
    l = client_for("leader")
    adm = client_for("admin")

    # 1) 禁止绕过审批：直接 PATCH 签收字段或上传正式 Logo 一律 409 change_request_required
    r_direct = a.patch(f"/api/legal-entities/{ent.id}/", {"address": "绕过审批新地址"}, format="json")
    assert r_direct.status_code == 409 and r_direct.json()["code"] == "change_request_required"
    r_logo = a.post(f"/api/legal-entities/{ent.id}/logo/", {"file": _png_file()}, format="multipart")
    assert r_logo.status_code == 409 and r_logo.json()["code"] == "change_request_required"

    # 2) Assistant 发起候选变更草稿并上传候选 Logo（不改动正式主体）
    old_addr = ent.address
    old_bank = ent.bank_account
    old_logo_sha = ent.logo_sha256
    old_signoff_count = TemplateSignoff.objects.filter(entity=ent).count()

    rc = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {
        "payload": {"address": "北京市经济技术开发区新址 66 号", "bank_account": "6228480099998888", "layout_config": {"theme": "navy", "density": "compact", "title_align": "left", "show_logo": True}},
        "change_note": "更新公司地址、开户账号并启用深海蓝紧凑版式",
    }, format="json")
    assert rc.status_code == 201, rc.json()
    cr_id = rc.json()["id"]
    assert rc.json()["status"] == "DRAFT"

    # 上传候选 Logo：仅保存在申请中，不改变正式 LegalEntity
    rl = a.post(f"/api/legal-entity-change-requests/{cr_id}/logo/", {"file": _png_file((20, 80, 160))}, format="multipart")
    assert rl.status_code == 200
    ent.refresh_from_db()
    assert ent.address == old_addr and ent.bank_account == old_bank and ent.logo_sha256 == old_logo_sha

    # 3) 提交审核：提交后不可修改，且不影响旧正式模板继续出正式报价
    rs = a.post(f"/api/legal-entity-change-requests/{cr_id}/submit/", {}, format="json")
    assert rs.status_code == 200 and rs.json()["status"] == "PENDING"
    assert a.patch(f"/api/legal-entity-change-requests/{cr_id}/", {"payload": {"address": "提交后改"}}, format="json").status_code == 409
    qid, rid = make_quote(entity=ent, recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)
    assert rid is not None  # PENDING 期间旧正式模板仍正常出正式报价

    # 每家公司最多一个 PENDING
    rc2 = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"footer_note": "并发申请"}}, format="json").json()
    assert a.post(f"/api/legal-entity-change-requests/{rc2['id']}/submit/", {}, format="json").status_code == 409

    # 4) 权限与预览门禁：单 ADMIN 403；负责人未预览不得批准（409 preview_required）
    assert adm.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "单管理员尝试审批"}, format="json").status_code == 403
    r_noprev = l.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "未预览直接尝试批准"}, format="json")
    assert r_noprev.status_code == 409 and r_noprev.json()["code"] == "preview_required"

    # 5) 负责人预览候选 PDF（带审核水印，返回有效 PDF，不改变来源 QuoteRevision）
    r_prev = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview/", {"source_revision_id": rid}, format="json")
    assert r_prev.status_code == 200 and r_prev.content.startswith(b"%PDF")
    assert r_prev["X-Preview-Pdf-Sha256"]

    # 6) 负责人批准生效：原子更新主体 + 自动生成有效报价签收 + 涉及合同字段(bank_account/address)自动生成有效合同签收
    r_app = l.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "已核对候选PDF抬头、版式、账号与Logo，同意生效"}, format="json")
    assert r_app.status_code == 200, r_app.json()
    d = r_app.json()
    assert d["status"] == "APPROVED"
    assert d["approved_quote_signoff"] is not None
    assert d["approved_contract_signoff"] is not None

    ent.refresh_from_db()
    assert ent.address == "北京市经济技术开发区新址 66 号"
    assert ent.bank_account == "6228480099998888"
    assert ent.layout_config["theme"] == "navy"
    assert ent.current_signoff() is not None and ent.current_signoff().change_request_id == cr_id
    assert ent.current_contract_signoff() is not None and ent.current_contract_signoff().change_request_id == cr_id
    # 旧签收历史完整保留
    assert TemplateSignoff.objects.filter(entity=ent).count() == old_signoff_count + 2

    # 7) 基础哈希冲突：rc2 基于旧配置，提交后负责人预览再批准必须标记 STALE 并返回 409
    assert a.post(f"/api/legal-entity-change-requests/{rc2['id']}/submit/", {}, format="json").status_code == 200
    assert l.post(f"/api/legal-entity-change-requests/{rc2['id']}/preview/", {}, format="json").status_code == 200
    r_stale = l.post(f"/api/legal-entity-change-requests/{rc2['id']}/approve/", {"review_note": "尝试批准基于旧基线的申请"}, format="json")
    assert r_stale.status_code == 409 and r_stale.json()["code"] == "stale_base_config"
    assert LegalEntityChangeRequest.objects.get(pk=rc2["id"]).status == LegalEntityChangeRequest.STALE


def test_r032_change_request_edit_invalidates_preview_and_reject_keeps_formal(client_for, base):
    ent = base["ents"][1]
    a = client_for("assistant")
    l = client_for("leader")
    old_footer = ent.footer_note

    cr = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"footer_note": "页脚候选1"}}, format="json").json()
    assert l.post(f"/api/legal-entity-change-requests/{cr['id']}/preview/", {}, format="json").status_code == 200
    assert l.get(f"/api/legal-entity-change-requests/{cr['id']}/").json()["preview_valid_for_me"] is True

    # 修改候选内容后旧预览立即失效
    assert a.patch(f"/api/legal-entity-change-requests/{cr['id']}/", {"payload": {"footer_note": "页脚候选2"}}, format="json").status_code == 200
    assert l.get(f"/api/legal-entity-change-requests/{cr['id']}/").json()["preview_valid_for_me"] is False

    # 提交后退回：不改变正式配置
    assert a.post(f"/api/legal-entity-change-requests/{cr['id']}/submit/", {}, format="json").status_code == 200
    r_rej = l.post(f"/api/legal-entity-change-requests/{cr['id']}/reject/", {"review_note": "页脚措辞不符合规范，请修改"}, format="json")
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "REJECTED"
    ent.refresh_from_db()
    assert ent.footer_note == old_footer
