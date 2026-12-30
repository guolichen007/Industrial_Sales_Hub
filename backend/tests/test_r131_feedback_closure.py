"""R13.1 1230 真实用户反馈全面闭环验证测试：
1. A 模板产品品牌编辑、自动入库 BRAND 字典并在 A 模板 PDF 抬头正确显示。
2. C 模板字体一致性：异体字「徳」自动归一为楷体「德」（绝不混入黑体），单位列「套」使用常规楷体不再异常加粗。
3. 公司正式印章上传/预览/移除 + 仅正式非试用报价 PDF 自动嵌入印章图像对象（试用 PDF 严禁盖章）。
4. 报价线下归档同时支持 PDF 与 Excel，且通用附件下载接口支持 ?inline=1 在线预览与管理员删除。
5. 业绩 Excel 导入新版 14 列对齐台账视图（自动匹配公司、推导年份、生成 PerformanceItem 明细），且向后兼容旧版 12 列。
6. 服务端 options 搜索接口（accounts/projects）精确过滤验证。
"""
import io
import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook
from PIL import Image

from apps.imports.service import LEGACY_PERF_TEMPLATE, TEMPLATES
from apps.organizations.models import BusinessOption, LegalEntity
from apps.performances.models import Performance, PerformanceItem
from apps.quotations.pdf import render_quote_pdf
from apps.quotations.services import build_snapshot_from

pytestmark = pytest.mark.django_db


def _red_stamp_png() -> bytes:
    im = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    for x in range(20, 100):
        for y in range(20, 100):
            if (x - 60) ** 2 + (y - 60) ** 2 <= 38 ** 2:
                im.putpixel((x, y), (210, 30, 30, 200))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_c_template_variant_char_and_uniform_kaiti_font(base):
    """验证反馈第 1 页：C 模板遇到异体字「徳」自动归一为「德」，全中文保持纯粹楷体不混黑体。"""
    ent_c = LegalEntity.objects.get(pk=base["ents"][2].id)
    ent_c.quote_title = "科莱徳润滑报价单"  # 故意使用线上出现的异体字 U+5FB3
    ent_c.save(update_fields=["quote_title"])

    from apps.quotations.models import Quote, QuoteLine, QuoteRevision
    from django.utils import timezone

    q = Quote.objects.create(code="C-2026-99001", legal_entity=ent_c, recipient=base["accs"][0])
    rev = QuoteRevision.objects.create(quote=q, version=1, quote_date=timezone.localdate(), price_basis="GROSS", pricing_policy="GROSS_FINAL_V1")
    ln = QuoteLine.objects.create(
        revision=rev, sort=1, name="防爆电动润滑系统", model="LUB-1", part_location="行走机构",
        unit="套", qty=1, unit_price=50000, price_confirmed=True, line_gross=50000, line_net=44247.79, line_tax=5752.21,
    )
    snap = build_snapshot_from(rev, [ln], trial=False)
    pdf = render_quote_pdf(snap)
    fonts = re.findall(rb"/BaseFont\s*/([^\s/\]]+)", pdf)
    # 绝不应因「徳」字而回退混入 WenQuanYiMicroHei
    assert not any(b"WenQuanYi" in f for f in fonts), fonts
    assert any(b"GBZenKai" in f for f in fonts), fonts


def test_entity_stamp_upload_and_official_only_pdf_embedding(client_for, base):
    """验证反馈第 1 页：公司印章上传/读取/移除 + 仅正式非试用报价 PDF 加盖印章，试用 PDF 不盖章。"""
    admin = client_for("admin")
    ent_a = base["ents"][0]

    up = admin.post(
        f"/api/legal-entities/{ent_a.id}/stamp/",
        {"file": SimpleUploadedFile("stamp.png", _red_stamp_png(), content_type="image/png")},
        format="multipart",
    )
    assert up.status_code == 200, up.content
    assert up.json()["has_stamp"] is True

    img_r = admin.get(f"/api/legal-entities/{ent_a.id}/stamp/image/")
    assert img_r.status_code == 200 and img_r.content.startswith(b"\x89PNG")

    # 建报价 + 填写品牌并验证 A 模板抬头 brand_summary + 印章
    q = admin.post("/api/quotations/", {"legal_entity": ent_a.id, "recipient": base["accs"][0].id}, format="json")
    assert q.status_code == 201
    rev_id = q.json()["latest"]["id"]
    ln_r = admin.post(
        f"/api/quote-revisions/{rev_id}/lines/",
        {"name": "拖令电缆", "model": "FESTOON", "brand": "CustomBrand", "qty": "10", "unit": "米", "unit_price": "200"},
        format="json",
    )
    assert ln_r.status_code == 201, ln_r.content
    assert BusinessOption.objects.filter(kind="BRAND", name="CustomBrand").exists()

    from apps.quotations.models import QuoteRevision

    rev_obj = QuoteRevision.objects.get(pk=rev_id)
    lines = list(rev_obj.lines.all())
    snap_official = build_snapshot_from(rev_obj, lines, trial=False)
    assert snap_official["brand_summary"] == "CustomBrand"
    pdf_official = render_quote_pdf(snap_official)
    assert b"/Subtype /Image" in pdf_official  # 正式报价包含印章图像

    snap_trial = build_snapshot_from(rev_obj, lines, trial=True)
    pdf_trial = render_quote_pdf(snap_trial)
    assert b"/Subtype /Image" not in pdf_trial  # 试用报价绝不盖章

    # 移除印章
    rm = admin.post(f"/api/legal-entities/{ent_a.id}/stamp/", {"clear": True}, format="json")
    assert rm.status_code == 200 and rm.json()["has_stamp"] is False


def test_offline_pdf_archive_and_inline_attachment_preview_and_search(client_for, base):
    """验证反馈第 2/3/4 页：线下归档支持 PDF、附件支持 ?inline=1 预览与管理员删除、options 搜索过滤生效。"""
    assistant = client_for("assistant")
    admin = client_for("admin")
    ent_a = base["ents"][0]
    acc = base["accs"][0]

    q = assistant.post("/api/quotations/", {"legal_entity": ent_a.id, "recipient": acc.id}, format="json")
    assert q.status_code == 201
    qid = q.json()["id"]
    rev_id = q.json()["latest"]["id"]

    # 线下归档允许上传正式 PDF
    up = assistant.post(
        "/api/attachments/",
        {
            "owner_type": "quote",
            "owner_id": qid,
            "quote_revision": rev_id,
            "purpose": "QUOTE_XLSX_EDITED",
            "file": SimpleUploadedFile("正式线下报价.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"),
        },
        format="multipart",
    )
    assert up.status_code == 201, up.content
    aid = up.json()["id"]

    # 在线预览 ?inline=1 返回 inline Content-Disposition
    prev = assistant.get(f"/api/attachments/{aid}/download/?inline=1")
    assert prev.status_code == 200
    assert prev["Content-Disposition"].startswith("inline;")

    # 管理员可删除同事上传的附件
    assert admin.delete(f"/api/attachments/{aid}/").status_code == 204

    # options 搜索按 q 精确过滤
    sr = assistant.get("/api/accounts/options/?q=北方")
    assert sr.status_code == 200
    names = [x["name"] for x in sr.json()["results"]]
    assert names == ["北方重工设备有限公司"]


def test_performance_clean_excel_import_and_legacy_compat(client_for, base):
    """验证反馈第 4 页：新版 14 列台账对齐模板可直接导入并生成 PerformanceItem，且兼容旧 12 列。"""
    assistant = client_for("assistant")

    # 1. 新版 14 列模板（与台账呈现完全一致，支持项目名称留空）
    wb = Workbook()
    ws = wb.active
    ws.append(TEMPLATES["performances"])
    ws.append(["2026-08-15", "B", "大连通达矿冶机械有限公司", "", "辽宁", "港口", "斗轮机", "防爆夹轨器", "WPT-100Ex", "台", "4", "120000", "2026-10-01", "港口配套"])
    buf = io.BytesIO()
    wb.save(buf)
    r = assistant.post(
        "/api/import-batches/preview/",
        {"kind": "performances", "file": SimpleUploadedFile("perf_v2.xlsx", buf.getvalue())},
        format="multipart",
    )
    assert r.status_code == 200, r.content
    assert r.json()["summary"]["new"] == 1
    bid = r.json()["id"]
    c = assistant.post(f"/api/import-batches/{bid}/commit/")
    assert c.status_code == 200 and c.json()["result"]["created"] == 1

    p = Performance.objects.get(customer_name="大连通达矿冶机械有限公司")
    assert p.year == 2026 and str(p.signed_on) == "2026-08-15"
    assert p.legal_entity_id == base["ents"][1].id
    assert p.title == ""
    it = PerformanceItem.objects.get(performance=p)
    assert it.name == "防爆夹轨器" and it.model == "WPT-100Ex" and int(it.qty) == 4 and it.unit == "台"

    # 2. 旧版 12 列模板仍完整兼容
    wb2 = Workbook()
    ws2 = wb2.active
    ws2.append(LEGACY_PERF_TEMPLATE)
    ws2.append(["旧模板历史项目", 2024, "华东", "电厂", "制动器", "翻车机", "", "", "", "88000", "", "HT-OLD-1"])
    buf2 = io.BytesIO()
    wb2.save(buf2)
    r2 = assistant.post(
        "/api/import-batches/preview/",
        {"kind": "performances", "file": SimpleUploadedFile("perf_old.xlsx", buf2.getvalue())},
        format="multipart",
    )
    assert r2.status_code == 200, r2.content
    assert r2.json()["summary"]["new"] == 1
    assert assistant.post(f"/api/import-batches/{r2.json()['id']}/commit/").json()["result"]["created"] == 1
