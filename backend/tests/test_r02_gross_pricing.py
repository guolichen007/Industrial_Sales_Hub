"""R02-03：最终含税口径（GROSS_FINAL_V1）黄金样例、折扣工具、发件人、主体编号。"""
import re

import pytest

pytestmark = pytest.mark.django_db


def _mk_quote(client_for, base, entity_idx=0, **extra):
    body = {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][entity_idx].id, **extra}
    r = client_for("assistant").post("/api/quotations/", body, format="json")
    assert r.status_code == 201, r.json()
    return r.json()


def _add(client_for, rid, product, qty="1", unit_price=None, tax_rate=None, **kw):
    body = {"product": product.id, "qty": qty, **kw}
    if unit_price is not None:
        body["unit_price"] = unit_price
    if tax_rate is not None:
        body["tax_rate"] = tax_rate
    return client_for("assistant").post(f"/api/quote-revisions/{rid}/lines/", body, format="json")


def test_R02_03_golden_gross_final_pipeline(client_for, base):
    a = client_for("assistant")
    q = _mk_quote(client_for, base)
    rid = q["latest"]["id"]
    assert q["latest"]["total_gross"] == "0.00"
    # 1000 × 3 × 13%：gross 3000.00，net 2654.87，tax 345.13（先数量后税率倒算）
    r = _add(client_for, rid, base["prods"][0], qty="3", unit_price="1000.00", tax_rate="0.13")
    rev = r.json()
    assert rev["pricing_policy"] == "GROSS_FINAL_V1"
    assert rev["lines"][0]["unit_price"] == "1000.00" and rev["lines"][0]["discount_rate"] == "0.0000"
    assert rev["total_gross"] == "3000.00" and rev["total_net"] == "2654.87" and rev["total_tax"] == "345.13"
    # 批量折扣 5%：U=950.00；行金额 2850.00；未税 2522.12；税 327.88
    r2 = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [rev["lines"][0]["id"]], "rate": "0.05", "expected_version": rev["lock_version"], "request_id": "rk-disc-1"}, format="json")
    assert r2.status_code == 200, r2.json()
    rev2 = r2.json()
    assert rev2["lines"][0]["unit_price"] == "950.00"
    assert rev2["total_gross"] == "2850.00" and rev2["total_net"] == "2522.12" and rev2["total_tax"] == "327.88"
    # 整单 2 台：单套 × 台数（保留既有语义）：gross 5700.00，net 5044.24，tax 655.76
    r3 = a.patch(f"/api/quote-revisions/{rid}/", {"host_qty": 2, "host_label": "台", "expected_version": rev2["lock_version"]}, format="json")
    assert r3.status_code == 200
    assert r3.json()["total_gross"] == "5700.00" and r3.json()["total_net"] == "5044.24" and r3.json()["total_tax"] == "655.76"
    # 同请求幂等重放：不再重复折扣
    r4 = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [rev["lines"][0]["id"]], "rate": "0.05", "expected_version": rev["lock_version"], "request_id": "rk-disc-1"}, format="json")
    assert r4.status_code == 200 and r4.json()["lines"][0]["unit_price"] == "950.00"
    # 二次有意优惠 5%：902.50
    r5 = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [rev["lines"][0]["id"]], "rate": "0.05", "expected_version": rev2["lock_version"] + 1, "request_id": "rk-disc-2"}, format="json")
    assert r5.status_code == 200 and r5.json()["lines"][0]["unit_price"] == "902.50"


def test_R02_03_rounding_99_99_and_host(client_for, base):
    a = client_for("assistant")
    q = _mk_quote(client_for, base)
    rid = q["latest"]["id"]
    r = _add(client_for, rid, base["prods"][0], qty="3", unit_price="99.99", tax_rate="0.13")
    rid2 = r.json()
    r2 = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [rid2["lines"][0]["id"]], "rate": "0.05", "expected_version": rid2["lock_version"]}, format="json")
    rev = r2.json()
    assert rev["lines"][0]["unit_price"] == "94.99"  # round2(99.99×0.95)=94.99
    assert rev["total_gross"] == "284.97"            # 94.99×3=284.97（先舍入单价再行金额）


def test_R02_03_discount_validation_and_atomicity(client_for, base):
    a = client_for("assistant")
    q = _mk_quote(client_for, base)
    rid = q["latest"]["id"]
    r = _add(client_for, rid, base["prods"][0], qty="1", unit_price="1000.00")
    rev = r.json()
    lid = rev["lines"][0]["id"]
    for bad in ("1.0", "-0.1", "abc", "NaN", "Infinity"):
        rb = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [lid], "rate": bad, "expected_version": rev["lock_version"]}, format="json")
        assert rb.status_code == 400, (bad, rb.json())
    # 过期 expected_version → 409，不产生任何修改
    stale = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [lid], "rate": "0.1", "expected_version": rev["lock_version"] + 99}, format="json")
    assert stale.status_code == 409
    assert a.get(f"/api/quote-revisions/{rid}/").json()["lines"][0]["unit_price"] == "1000.00"
    # 同请求标识不同内容 → 409
    a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [lid], "rate": "0.1", "expected_version": rev["lock_version"], "request_id": "rk-x"}, format="json")
    conflict = a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [lid], "rate": "0.2", "expected_version": rev["lock_version"], "request_id": "rk-x"}, format="json")
    assert conflict.status_code == 409
    # 行编辑直接设 discount_rate 被拒
    rb2 = a.patch(f"/api/quote-revisions/{rid}/lines/{lid}/", {"discount_rate": "0.05", "expected_version": rev["lock_version"] + 1}, format="json")
    assert rb2.status_code == 400 and "discount_rate" in str(rb2.json())


def test_R02_03_sender_default_override_and_v2_inherit(client_for, base):
    from apps.organizations.models import LegalEntity

    ent = base["ents"][0]
    LegalEntity.objects.filter(pk=ent.pk).update(default_sender_name="主体默认发件人", default_sender_phone="021-00000000", default_sender_email="default@example.test")
    # 发件人/前缀属于模板签收要素：修改后需负责人先预览确认再按新版本重新签收
    from apps.organizations.services import QUOTE_SIGNOFF_CHECKLIST

    lc = client_for("leader")
    rp0 = lc.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {}, format="json")
    assert rp0.status_code == 200
    assert lc.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": rp0["X-Preview-Pdf-Sha256"]}, format="json").status_code == 200
    r0 = lc.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "R02-03 测试：核对发件人配置后重新签收", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": rp0["X-Preview-Pdf-Sha256"]}, format="json")
    assert r0.status_code in (200, 201), r0.json()
    a = client_for("assistant")
    q = _mk_quote(client_for, base)
    rev = a.get(f"/api/quote-revisions/{q['latest']['id']}/").json()
    assert rev["sender_name"] == "主体默认发件人" and rev["sender_email"] == "default@example.test"
    # 本版本覆盖
    r = a.patch(f"/api/quote-revisions/{q['latest']['id']}/", {"sender_name": "本单发件人", "expected_version": rev["lock_version"]}, format="json")
    assert r.status_code == 200 and r.json()["sender_name"] == "本单发件人"
    # 先冻结 V1（加行 + 生成），再创建 V2（draft_exists 保护要求无草稿版本）
    r1 = _add(client_for, q["latest"]["id"], base["prods"][0], qty="1", unit_price="100.00")
    assert a.post(f"/api/quote-revisions/{q['latest']['id']}/render/").status_code == 200
    # V2 继承上一版发件人
    r2 = a.post(f"/api/quotations/{q['id']}/revisions/")
    assert r2.status_code == 201, r2.json()
    assert r2.json()["sender_name"] == "本单发件人"
    # V2 快照使用继承发件人（生成后冻结）
    _add(client_for, r2.json()["id"], base["prods"][0], qty="1", unit_price="100.00")
    r3 = a.post(f"/api/quote-revisions/{r2.json()['id']}/render/")
    assert r3.status_code == 200, r3.json()
    from apps.quotations.models import QuoteRevision
    from apps.quotations.pdf import TEMPLATE_VERSION

    snap = QuoteRevision.objects.get(pk=r2.json()["id"]).snapshot
    assert snap["sender"]["name"] == "本单发件人" and snap["schema"] == 4 and snap["pricing_policy"] == "GROSS_FINAL_V1"
    assert snap["template_version"] == TEMPLATE_VERSION


def test_R02_03_entity_sequence_numbering(client_for, base):
    from apps.organizations.models import LegalEntity

    ent_a, ent_b = base["ents"][0], base["ents"][1]
    LegalEntity.objects.filter(pk=ent_a.pk).update(quote_prefix="A-QT")
    a = client_for("assistant")
    codes = set()
    for _ in range(3):
        q = _mk_quote(client_for, base, entity_idx=0)
        codes.add(q["code"])
    # 前缀 + 年度 + 五位数递增、不重复、不复用
    assert len(codes) == 3 and all(c.startswith("A-QT-") and c.endswith(("-00001", "-00002", "-00003")) and c[-5:].isdigit() for c in codes)
    # 未配置前缀的主体：回退主体 code
    qb = _mk_quote(client_for, base, entity_idx=1)
    assert qb["code"].startswith(ent_b.code + "-")


def test_R02_03_pdf_headers_and_no_discount_leak(client_for, base):
    from tests.test_rc3_g3_internal_pdf import _text

    from apps.quotations.models import QuoteRevision

    a = client_for("assistant")
    q = _mk_quote(client_for, base)
    rid = q["latest"]["id"]
    r = _add(client_for, rid, base["prods"][0], qty="3", unit_price="1000.00")
    a.post(f"/api/quote-revisions/{rid}/apply-discount/", {"line_ids": [r.json()["lines"][0]["id"]], "rate": "0.05", "expected_version": r.json()["lock_version"]}, format="json")
    rr = a.post(f"/api/quote-revisions/{rid}/render/")
    assert rr.status_code == 200, rr.json()
    rev = QuoteRevision.objects.get(pk=rid)
    data = rev.pdf_bytes if hasattr(rev, "pdf_bytes") else None
    from apps.common.pdfkit import read_private
    pdf = read_private(rev.pdf_storage_key)
    t = re.sub(r"[ \t]+", "", _text(pdf))
    # R10/R11：A 模板对齐原始 Bolenteck Excel 表头（单价/总价，无含税前缀），同时严禁泄露内部原价与折扣比例
    assert "单价" in t and "总价" in t and "950.00" in t and "2,850.00" in t
    assert "优惠" not in t and "5%" not in t  # 折扣细节不输出到客户 PDF
    assert "1000.00" not in t  # 内部原价不泄露
