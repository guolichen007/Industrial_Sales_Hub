"""R03.2：LegalEntity 公司正式模板变更申请、禁止绕过审批、候选预览、原子自动签收与 STALE 冲突测试。"""
import base64
import io
import re
import shutil
import subprocess
import tempfile
import zlib

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.pdfkit import read_private
from apps.organizations.models import LegalEntity, LegalEntityChangeRequest, TemplateSignoff
from apps.quotations.models import QuoteRevision

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def _png_file(color=(15, 70, 140)):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, "PNG")
    return SimpleUploadedFile("candidate_logo.png", buf.getvalue(), content_type="image/png")


def _decode_pdf_literal(s: str) -> bytes:
    out = bytearray()
    i, n = 0, len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if "0" <= nxt <= "7":
                j = i + 1
                while j < min(n, i + 4) and "0" <= s[j] <= "7":
                    j += 1
                out.append(int(s[i + 1:j], 8) & 0xFF)
                i = j
                continue
            out.append({"n": 10, "r": 13, "t": 9, "b": 8, "f": 12}.get(nxt, ord(nxt)))
            i += 2
        else:
            out.append(ord(s[i]) & 0xFF)
            i += 1
    return bytes(out)


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    """优先使用 pdftotext 提取真实文字；无 pdftotext 时按每字体 ToUnicode CMap 解码，确保跨平台始终执行真实文字断言。"""
    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(pdf_bytes)
            f.flush()
            res = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=30)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout

    objs = {}
    for m in re.finditer(rb"(\d+)\s+0\s+obj\b(.*?)endobj", pdf_bytes, re.S):
        objs[int(m.group(1))] = m.group(2)

    def _stream(body: bytes) -> bytes:
        sm = re.search(rb"stream\r?\n(.*?)endstream", body, re.S)
        if not sm:
            return b""
        raw = sm.group(1).strip()
        if raw.endswith(b"~>"):
            try:
                return zlib.decompress(base64.a85decode(raw[:-2], ignorechars=b" \t\r\n"))
            except Exception:
                pass
        try:
            return zlib.decompress(sm.group(1))
        except Exception:
            return sm.group(1)

    def _parse_cmap(data: bytes) -> dict:
        mp = {}
        txt = data.decode("latin1", "ignore")
        for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", txt):
            try:
                mp[int(a, 16)] = bytes.fromhex(b).decode("utf-16-be", "ignore")
            except Exception:
                pass
        return mp

    font_cmaps = {}
    for body in objs.values():
        for fname, ref in re.findall(rb"/(F\d+(?:\+\d+)?)\s+(\d+)\s+0\s+R", body):
            fbody = objs.get(int(ref), b"")
            um = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", fbody)
            if um:
                font_cmaps[fname.decode("latin1")] = _parse_cmap(_stream(objs.get(int(um.group(1)), b"")))

    parts = []
    for body in objs.values():
        d = _stream(body)
        if b"BT" not in d or b"ET" not in d:
            continue
        txt = d.decode("latin1", "ignore")
        cur_font = ""
        for tok in re.finditer(r"/(F\d+(?:\+\d+)?)\s+[\d.]+\s+Tf|\((?:\\.|[^\\()])*\)", txt):
            if tok.group(1):
                cur_font = tok.group(1)
            else:
                raw_b = _decode_pdf_literal(tok.group(0)[1:-1])
                mp = font_cmaps.get(cur_font)
                if mp:
                    parts.append("".join(mp.get(b, chr(b) if 32 <= b < 127 else "") for b in raw_b))
                else:
                    parts.append(raw_b.decode("latin1", "ignore"))
    return "".join(parts)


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
    prev_sha = r_prev["X-Preview-Pdf-Sha256"]
    assert prev_sha

    # 仅生成预览但未显式确认核对前，仍禁止批准（409 preview_required）
    r_unconf = l.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "生成预览但未确认核对"}, format="json")
    assert r_unconf.status_code == 409 and r_unconf.json()["code"] == "preview_required"

    # 负责人显式确认已核对当前候选报价 PDF
    r_conf = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {"preview_pdf_sha256": prev_sha}, format="json")
    assert r_conf.status_code == 200 and r_conf.json()["preview_valid_for_me"] is True
    assert r_conf.json()["affects_contract"] is True

    # 涉及合同主体字段（address/bank_account）时，仅核对报价预览不得自动批准合同模板（409 contract_preview_required）
    r_no_ctr = l.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "未核对合同预览尝试批准"}, format="json")
    assert r_no_ctr.status_code == 409 and r_no_ctr.json()["code"] == "contract_preview_required"

    # 负责人加载并确认候选合同 PDF 预览
    r_cprev = l.post(f"/api/legal-entity-change-requests/{cr_id}/contract-preview/", {}, format="json")
    assert r_cprev.status_code == 200 and r_cprev.content.startswith(b"%PDF")
    cprev_sha = r_cprev["X-Preview-Pdf-Sha256"]
    assert len(cprev_sha) == 64
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/contract-preview-confirm/", {}, format="json").status_code == 400
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/contract-preview-confirm/", {"preview_pdf_sha256": "0" * 64}, format="json").status_code == 409
    r_cconf = l.post(f"/api/legal-entity-change-requests/{cr_id}/contract-preview-confirm/", {"preview_pdf_sha256": cprev_sha}, format="json")
    assert r_cconf.status_code == 200 and r_cconf.json()["contract_preview_valid_for_me"] is True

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

    # 7) 基础哈希冲突：rc2 基于旧配置，提交后负责人预览+确认再批准必须标记 STALE 并返回 409
    assert a.post(f"/api/legal-entity-change-requests/{rc2['id']}/submit/", {}, format="json").status_code == 200
    rp2 = l.post(f"/api/legal-entity-change-requests/{rc2['id']}/preview/", {}, format="json")
    assert rp2.status_code == 200
    assert l.post(f"/api/legal-entity-change-requests/{rc2['id']}/preview-confirm/", {"preview_pdf_sha256": rp2["X-Preview-Pdf-Sha256"]}, format="json").status_code == 200
    r_stale = l.post(f"/api/legal-entity-change-requests/{rc2['id']}/approve/", {"review_note": "尝试批准基于旧基线的申请"}, format="json")
    assert r_stale.status_code == 409 and r_stale.json()["code"] == "stale_base_config"
    assert LegalEntityChangeRequest.objects.get(pk=rc2["id"]).status == LegalEntityChangeRequest.STALE


def test_r032_change_request_edit_invalidates_preview_and_reject_keeps_formal(client_for, base):
    ent = base["ents"][1]
    a = client_for("assistant")
    l = client_for("leader")
    old_footer = ent.footer_note

    cr = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"footer_note": "页脚候选1"}}, format="json").json()
    rp = l.post(f"/api/legal-entity-change-requests/{cr['id']}/preview/", {}, format="json")
    assert rp.status_code == 200
    detail = l.get(f"/api/legal-entity-change-requests/{cr['id']}/").json()
    assert detail["preview_generated_for_current"] is True
    assert detail["preview_valid_for_me"] is False  # 仅预览未确认

    # 修改候选内容后旧预览立即失效
    assert a.patch(f"/api/legal-entity-change-requests/{cr['id']}/", {"payload": {"footer_note": "页脚候选2"}}, format="json").status_code == 200
    detail2 = l.get(f"/api/legal-entity-change-requests/{cr['id']}/").json()
    assert detail2["preview_generated_for_current"] is False
    assert detail2["preview_valid_for_me"] is False

    # 提交后退回：不改变正式配置
    assert a.post(f"/api/legal-entity-change-requests/{cr['id']}/submit/", {}, format="json").status_code == 200
    r_rej = l.post(f"/api/legal-entity-change-requests/{cr['id']}/reject/", {"review_note": "页脚措辞不符合规范，请修改"}, format="json")
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "REJECTED"
    ent.refresh_from_db()
    assert ent.footer_note == old_footer


def test_r032_qa_candidate_pdf_text_matches_candidate_payload_not_stale_quote(client_for, base, users, make_quote):
    """P0：候选 PDF 必须真实反映候选 default_terms / default_sender_* / quote_prefix，不被历史报价旧值覆盖，且不污染历史冻结 PDF。"""
    # 使用模板 C（主体 2），其版式同时完整渲染发件人姓名、电话与邮箱以及商务条款和编号
    ent = base["ents"][2]
    LegalEntity.objects.filter(pk=ent.pk).update(
        default_terms="旧正式商务条款OLD-TERM-001",
        default_sender_name="旧发件人张三",
        default_sender_phone="13800000001",
        default_sender_email="old_sender@legacy.example",
        quote_prefix="OLDQ",
    )
    ent.refresh_from_db()
    from apps.quotations.pdf import TEMPLATE_VERSION

    # 刷新签收以允许生成一份历史冻结报价
    TemplateSignoff.objects.create(
        entity=ent, template_key=ent.template_key, template_version=TEMPLATE_VERSION,
        config_sha256=ent.signoff_config_sha256(), signed_by=users["leader"], note="历史基线签收",
    )
    _, rid = make_quote(entity=ent, recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    rev = QuoteRevision.objects.get(pk=rid)
    orig_pdf_sha = rev.pdf_sha256
    orig_pdf_bytes = read_private(rev.pdf_storage_key)

    a = client_for("assistant")
    l = client_for("leader")
    rc = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {
        "payload": {
            "default_terms": "全新候选条款CAND-TERM-999",
            "default_sender_name": "新发件人李四",
            "default_sender_phone": "13988887777",
            "default_sender_email": "new_sender@cand.example",
            "quote_prefix": "NEWQ",
            "price_basis": "NET",
            "show_tax_columns": True,
        },
        "change_note": "更新默认条款、发件人与报价编号前缀",
    }, format="json")
    assert rc.status_code == 201, rc.json()
    cr_id = rc.json()["id"]
    assert a.post(f"/api/legal-entity-change-requests/{cr_id}/submit/", {}, format="json").status_code == 200

    # 生成候选预览 PDF 并提取真实文本
    r_prev = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview/", {"source_revision_id": rid}, format="json")
    assert r_prev.status_code == 200 and r_prev.content.startswith(b"%PDF")
    text = _extract_pdf_text(r_prev.content)
    compact = re.sub(r"\s+", "", text)

    assert "全新候选条款CAND-TERM-999" in compact, f"候选 default_terms 未出现在预览 PDF: {compact[:500]}"
    assert "旧正式商务条款OLD-TERM-001" not in compact, "旧 default_terms 泄露到候选预览 PDF"
    assert "新发件人李四" in compact, "候选 default_sender_name 未出现在预览 PDF"
    assert "13988887777" in compact, "候选 default_sender_phone 未出现在预览 PDF"
    assert "new_sender@cand.example" in compact, "候选 default_sender_email 未出现在预览 PDF"
    assert "旧发件人张三" not in compact, "历史报价旧发件人覆盖了候选配置"
    assert "old_sender@legacy.example" not in compact
    assert "NEWQ-" in compact, "候选 quote_prefix 未体现在预览样张编号中"

    # 审批前正式配置与历史冻结报价 PDF 严格保持原样
    ent.refresh_from_db()
    assert ent.default_terms == "旧正式商务条款OLD-TERM-001"
    assert ent.default_sender_name == "旧发件人张三"
    rev.refresh_from_db()
    assert rev.pdf_sha256 == orig_pdf_sha
    assert read_private(rev.pdf_storage_key) == orig_pdf_bytes

    # 候选发件人清空时：回退到当前用户而非沿用历史报价旧发件人
    rc_empty = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {
        "payload": {"default_sender_name": "", "default_sender_phone": "", "default_sender_email": ""},
        "change_note": "清空默认发件人回退当前用户",
    }, format="json")
    assert rc_empty.status_code == 201
    r_prev2 = a.post(f"/api/legal-entity-change-requests/{rc_empty.json()['id']}/preview/", {"source_revision_id": rid}, format="json")
    assert r_prev2.status_code == 200
    compact2 = re.sub(r"\s+", "", _extract_pdf_text(r_prev2.content))
    assert "旧发件人张三" not in compact2 and "old_sender@legacy.example" not in compact2


def test_r032_qa_legal_entity_code_immutable(client_for, base):
    """P1：彻底封闭 LegalEntity.code 修改入口（直接 PATCH 与变更申请均拒绝，合同签收不受影响）。"""
    ent = base["ents"][0]
    orig_code = ent.code
    a = client_for("assistant")
    l = client_for("leader")
    adm = client_for("admin")

    r_a = a.patch(f"/api/legal-entities/{ent.id}/", {"code": "HACK"}, format="json")
    assert r_a.status_code == 400 and r_a.json()["code"] == "code_immutable"
    r_l = l.patch(f"/api/legal-entities/{ent.id}/", {"code": "HACK"}, format="json")
    assert r_l.status_code == 400 and r_l.json()["code"] == "code_immutable"
    r_adm = adm.patch(f"/api/legal-entities/{ent.id}/", {"code": "HACK"}, format="json")
    assert r_adm.status_code in (400, 403)
    if r_adm.status_code == 400:
        assert r_adm.json()["code"] == "code_immutable"

    r_cr = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"code": "HACK"}}, format="json")
    assert r_cr.status_code == 400 and r_cr.json()["code"] == "code_immutable"

    ent.refresh_from_db()
    assert ent.code == orig_code


def test_r032_qa_change_request_cross_assistant_isolation(client_for, base):
    """P1：Assistant B 不能读取、下载候选 Logo、预览、修改或撤回 Assistant A 的公司变更申请；Leader 可完整查看审批。"""
    ent = base["ents"][0]
    a = client_for("assistant")
    l = client_for("leader")
    User.objects.create_user(username="assistant_b", password=PW, display_name="商务助理B", role="ASSISTANT")
    b = APIClient()
    assert b.post("/api/auth/login/", {"username": "assistant_b", "password": PW}, format="json").status_code == 200

    rc = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"footer_note": "助理A私有草稿"}}, format="json")
    assert rc.status_code == 201
    cr_id = rc.json()["id"]
    assert a.post(f"/api/legal-entity-change-requests/{cr_id}/logo/", {"file": _png_file((80, 20, 20))}, format="multipart").status_code == 200

    # B 在列表、审批中心、详情、候选 Logo、预览、PATCH、撤回上全部隔离
    assert all(x["id"] != cr_id for x in b.get(f"/api/legal-entities/{ent.id}/change-requests/").json())
    assert all(x["id"] != cr_id for x in b.get("/api/template-approvals/?scope=mine").json())
    assert b.get(f"/api/legal-entity-change-requests/{cr_id}/").status_code == 404
    assert b.get(f"/api/legal-entity-change-requests/{cr_id}/logo/image/").status_code == 404
    assert b.post(f"/api/legal-entity-change-requests/{cr_id}/preview/", {}, format="json").status_code == 404
    assert b.patch(f"/api/legal-entity-change-requests/{cr_id}/", {"payload": {"footer_note": "越权修改"}}, format="json").status_code == 404
    assert b.post(f"/api/legal-entity-change-requests/{cr_id}/withdraw/", {}, format="json").status_code == 404

    # Leader 可正常查看、读取候选 Logo、预览、确认并批准
    assert a.post(f"/api/legal-entity-change-requests/{cr_id}/submit/", {}, format="json").status_code == 200
    assert l.get(f"/api/legal-entity-change-requests/{cr_id}/").status_code == 200
    assert l.get(f"/api/legal-entity-change-requests/{cr_id}/logo/image/").status_code == 200
    rp = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview/", {}, format="json")
    assert rp.status_code == 200
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {"preview_pdf_sha256": rp["X-Preview-Pdf-Sha256"]}, format="json").status_code == 200
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "负责人核对助理A申请通过"}, format="json").status_code == 200


def test_r032_qa_required_fields_validation_and_preview_confirm_guards(client_for, base):
    """P1：必填字段空白/None 校验 + preview-confirm 严格门禁。"""
    ent = base["ents"][1]
    a = client_for("assistant")
    l = client_for("leader")

    # 必填字符串不能为空、纯空格或 None
    for bad in ({"name": ""}, {"short_name": ""}, {"name": "   \t  "}, {"short_name": None}):
        r = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": bad}, format="json")
        assert r.status_code == 400 and r.json()["code"] == "required_field", bad

    # 允许为空的可选字段（default_terms、name_en）合法为空，且可完整提交审批
    rc = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {
        "payload": {"default_terms": "", "name_en": ""},
        "change_note": "清空可选英文名与默认条款",
    }, format="json")
    assert rc.status_code == 201, rc.json()
    cr_id = rc.json()["id"]
    assert a.post(f"/api/legal-entity-change-requests/{cr_id}/submit/", {}, format="json").status_code == 200

    # 缺失/空值/纯空格 preview_pdf_sha256 必须拒绝（400 preview_sha_required）
    for bad_body in ({}, {"preview_pdf_sha256": ""}, {"preview_pdf_sha256": "   "}, {"preview_pdf_sha256": None}):
        r_miss = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", bad_body, format="json")
        assert r_miss.status_code == 400 and r_miss.json()["code"] == "preview_sha_required", bad_body
    # 未生成预览前即使传入哈希也不能确认（409 preview_required）；非负责人不能确认（403）
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {"preview_pdf_sha256": "a" * 64}, format="json").status_code == 409
    assert a.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {"preview_pdf_sha256": "a" * 64}, format="json").status_code == 403
    rp = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview/", {}, format="json")
    assert rp.status_code == 200
    # 预览生成后，缺失/空值/错误哈希仍一律拒绝
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {}, format="json").status_code == 400
    r_bad_sha = l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {"preview_pdf_sha256": "0" * 64}, format="json")
    assert r_bad_sha.status_code == 409 and r_bad_sha.json()["code"] == "preview_mismatch"
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/preview-confirm/", {"preview_pdf_sha256": rp["X-Preview-Pdf-Sha256"]}, format="json").status_code == 200
    assert l.post(f"/api/legal-entity-change-requests/{cr_id}/approve/", {"review_note": "确认可选字段清空无误"}, format="json").status_code == 200
