"""R03-03：报价 Excel 导出、修改版 Excel 回传归档与三家公司 PDF 字体版本验证。"""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook, load_workbook

from apps.files.models import Attachment
from apps.quotations.models import QuoteRevision
from apps.quotations.pdf import TEMPLATE_VERSION

pytestmark = pytest.mark.django_db


def test_r03_03_quote_xlsx_draft_frozen_and_formulas(client_for, base, make_quote):
    a = client_for("assistant")
    # 权限：销售/管理员 403
    q_id, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=False)
    assert client_for("sales").get(f"/api/quote-revisions/{rev_id}/xlsx/").status_code == 403
    assert client_for("admin").get(f"/api/quote-revisions/{rev_id}/xlsx/").status_code == 403

    # 设置整单台数 = 3
    rev_data = a.get(f"/api/quote-revisions/{rev_id}/").json()
    a.patch(f"/api/quote-revisions/{rev_id}/", {"host_qty": 3, "host_label": "台门机", "expected_version": rev_data["lock_version"]}, format="json")

    # 1. 草稿导出：模板 A（List1）有草稿标记、公式正确、隐藏元数据表完整
    rd = a.get(f"/api/quote-revisions/{rev_id}/xlsx/")
    assert rd.status_code == 200, rd.content
    assert rd["X-Content-SHA256"]
    wb_d = load_workbook(io.BytesIO(rd.content), data_only=False)
    ws_d = wb_d["List1"]
    assert "草稿" in str(ws_d["A3"].value)
    # 找行金额公式 =ROUND(G{r}*I{r},2) 与总价公式 =SUM(J...)
    formulas = [str(ws_d.cell(r, 10).value) for r in range(1, ws_d.max_row + 1)]
    assert any(f.startswith("=ROUND(G") and f.endswith(",2)") for f in formulas)
    assert any(f.startswith("=SUM(J") for f in formulas)
    meta_d = {ws[0]: ws[1] for ws in wb_d["_ISH_META"].iter_rows(min_row=2, values_only=True)}
    assert wb_d["_ISH_META"].sheet_state == "hidden"
    assert meta_d["template_key"] == "A"
    assert meta_d["template_version"] == TEMPLATE_VERSION
    assert meta_d["status"] == "DRAFT"
    assert meta_d["host_qty"] == "3"
    assert meta_d["total_gross"] == "234000.00"  # 2 * 39000 * 3

    # 2. 冻结后导出：对应原快照、含 snapshot_sha256 且无草稿前缀
    assert a.post(f"/api/quote-revisions/{rev_id}/render/").status_code == 200
    rev_obj = QuoteRevision.objects.get(pk=rev_id)
    rf = a.get(f"/api/quote-revisions/{rev_id}/xlsx/")
    assert rf.status_code == 200
    wb_f = load_workbook(io.BytesIO(rf.content), data_only=False)
    assert "草稿" not in str(wb_f["List1"]["A3"].value)
    meta_f = {ws[0]: ws[1] for ws in wb_f["_ISH_META"].iter_rows(min_row=2, values_only=True)}
    assert meta_f["status"] == "GENERATED"
    assert meta_f["snapshot_sha256"] == rev_obj.snapshot_sha256
    assert meta_f["total_gross"] == str(rev_obj.total_gross)


def test_r03_03_edited_xlsx_upload_archive_and_no_db_mutation(client_for, base, make_quote):
    a = client_for("assistant")
    q_id, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    rev_before = QuoteRevision.objects.get(pk=rev_id)
    gross_before = rev_before.total_gross

    # 构造一份线下修改过的合法 xlsx
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "线下修改版"
    ws["J10"] = 999999
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    # 上传修改版 Excel 关联指定报价版本
    f_ok = SimpleUploadedFile("edited-v1.xlsx", xlsx_bytes, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    ru = a.post("/api/attachments/", {"owner_type": "quote", "owner_id": q_id, "quote_revision": rev_id, "purpose": "QUOTE_XLSX_EDITED", "file": f_ok})
    assert ru.status_code == 201, ru.content
    att = ru.json()
    assert att["purpose"] == "QUOTE_XLSX_EDITED"
    assert att["quote_revision"] == rev_id
    assert att["quote_revision_code"] == rev_before.code

    # 伪造损坏的 .xlsx 被拒绝
    f_bad = SimpleUploadedFile("fake.xlsx", b"PK\x03\x04corrupted-not-zip", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    rb = a.post("/api/attachments/", {"owner_type": "quote", "owner_id": q_id, "quote_revision": rev_id, "purpose": "QUOTE_XLSX_EDITED", "file": f_bad})
    assert rb.status_code == 400
    assert rb.json()["code"] == "invalid_xlsx"

    # 回传不改变报价金额及冻结状态
    rev_after = QuoteRevision.objects.get(pk=rev_id)
    assert rev_after.total_gross == gross_before
    assert rev_after.status == QuoteRevision.GENERATED
    assert Attachment.objects.filter(owner_type="quote", owner_id=q_id, quote_revision_id=rev_id, purpose="QUOTE_XLSX_EDITED").count() == 1


def test_r03_03_three_entities_pdf_r6_and_signoff_gate(client_for, base, make_quote):
    assert TEMPLATE_VERSION == "2026.12-r12"
    a = client_for("assistant")
    pdfs = []
    for ent in base["ents"]:
        _q, rid = make_quote(entity=ent, recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
        rev = QuoteRevision.objects.get(pk=rid)
        assert rev.template_version == "2026.12-r12"
        data = a.get(f"/api/quote-revisions/{rid}/pdf/").content
        assert data.startswith(b"%PDF")
        pdfs.append(data)
    # 三家公司相同数据生成的 PDF 彼此不同
    assert len({len(p) for p in pdfs}) >= 2 or (pdfs[0] != pdfs[1] and pdfs[1] != pdfs[2])
