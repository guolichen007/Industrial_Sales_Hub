"""R10 专项测试：公司默认商务字段、part_location、A/B/C 三套 PDF/Excel 保真、长清单同名合并与 r9→r10 签收门禁。"""
import io
import re
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook

from apps.common.pdfkit import sha256_bytes, store_private
from apps.contracts.models import ContractRevision
from apps.organizations.models import LegalEntity, TemplateSignoff, TemplateSignoffPreview
from apps.quotations.models import QuoteRevision
from apps.quotations.pdf import TEMPLATE_VERSION, render_quote_pdf
from apps.quotations.xlsx import render_quote_xlsx
from tests.conftest import sign_template

pytestmark = pytest.mark.django_db


def _pdf_text(pdf_bytes: bytes) -> str:
    from tests.test_r032_legal_entity_change_request import _extract_pdf_text

    return _extract_pdf_text(pdf_bytes)


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _make_png_logo() -> tuple[str, str]:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (120, 48), (47, 109, 181, 255)).save(buf, "PNG")
    data = buf.getvalue()
    return store_private("logos", data, ".png"), sha256_bytes(data)


# ------------------------------------------------------------------ P0：默认商务字段 & 跨公司保护 & Logo 权限
def test_r10_p0_entity_commercial_defaults_signoff_and_quote_creation(client_for, base, users):
    ent_a, ent_b = base["ents"][0], base["ents"][1]
    assert {"default_valid_days", "default_delivery_terms", "default_payment_terms", "default_warranty"} <= set(LegalEntity.SIGNOFF_FIELDS)
    assert not ({"default_valid_days", "default_delivery_terms", "default_payment_terms", "default_warranty"} & set(LegalEntity.CONTRACT_SIGNOFF_FIELDS))

    # 合同签收哈希不受报价默认字段修改影响；报价签收哈希必须变化
    old_quote_sha = ent_b.signoff_config_sha256()
    old_contract_sha = ent_b.contract_signoff_config_sha256()
    ent_b.default_valid_days = 90
    ent_b.default_delivery_terms = "3个月"
    ent_b.default_payment_terms = "签订合同后一周内预付30%，余款北京发货前付清"
    ent_b.default_warranty = "交货后18个月或者投入使用后12个月，先到为准"
    ent_b.save()
    assert ent_b.signoff_config_sha256() != old_quote_sha
    assert ent_b.contract_signoff_config_sha256() == old_contract_sha
    assert ent_b.current_signoff() is None  # 报价签收因默认商务字段变化自动失效

    # 重新签收后创建空白报价：完整加载公司默认值与 company_defaults
    sign_template(ent_b, users["leader"])
    a = client_for("assistant")
    rq = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent_b.id}, format="json")
    assert rq.status_code == 201, rq.content
    rid = rq.json()["latest"]["id"]
    rev = a.get(f"/api/quote-revisions/{rid}/").json()
    assert rev["valid_days"] == 90
    assert rev["delivery_terms"] == "3个月"
    assert rev["payment_terms"] == "签订合同后一周内预付30%，余款北京发货前付清"
    assert rev["warranty"] == "交货后18个月或者投入使用后12个月，先到为准"
    assert rev["company_defaults"]["valid_days"] == 90
    assert rev["company_defaults"]["template_key"] == "B"

    # 跨公司历史复制：不得无条件继承来源公司的 valid_days=90，应使用目标公司 ent_a 默认值（45天）
    ent_a.default_valid_days = 45
    ent_a.default_delivery_terms = "DDP"
    ent_a.default_payment_terms = "预付30%，发货前付清"
    ent_a.default_warranty = "12个月"
    ent_a.save()
    sign_template(ent_a, users["leader"])

    assert a.post(f"/api/quote-revisions/{rid}/lines/", {"name": "鼓式制动器", "model": "RD400", "unit": "台", "qty": "2", "unit_price": "42500"}, format="json").status_code == 201
    assert a.post(f"/api/quote-revisions/{rid}/render/").status_code == 200

    # 同公司复制保留 90 天；跨公司复制加载 ent_a 默认 45 天 + DDP，且默认不继承价格
    r_same = a.post("/api/quotations/copy-from-revision/", {"source_revision_id": rid, "legal_entity": ent_b.id, "recipient": base["accs"][0].id}, format="json")
    assert r_same.status_code == 201, r_same.content
    rev_same = a.get(f"/api/quote-revisions/{r_same.json()['latest']['id']}/").json()
    assert rev_same["valid_days"] == 90 and rev_same["lines"][0]["price_confirmed"] is True

    r_cross = a.post("/api/quotations/copy-from-revision/", {"source_revision_id": rid, "legal_entity": ent_a.id, "recipient": base["accs"][0].id}, format="json")
    assert r_cross.status_code == 201, r_cross.content
    rev_cross = a.get(f"/api/quote-revisions/{r_cross.json()['latest']['id']}/").json()
    assert rev_cross["valid_days"] == 45
    assert rev_cross["delivery_terms"] == "DDP"
    assert rev_cross["warranty"] == "12个月"
    assert rev_cross["lines"][0]["price_confirmed"] is False


def test_r10_p0_logo_endpoint_quote_access_and_no_storage_key_leak(client_for, base):
    ent = base["ents"][0]
    key, sha = _make_png_logo()
    LegalEntity.objects.filter(pk=ent.pk).update(logo_key=key, logo_sha256=sha)

    # 具有 quote.access 的用户可只读查看 Logo 图片，销售无权限返回 404
    assert client_for("assistant").get(f"/api/legal-entities/{ent.id}/logo/image/").status_code == 200
    assert client_for("sales").get(f"/api/legal-entities/{ent.id}/logo/image/").status_code == 404
    # 公开序列化器只返回 has_logo，绝不泄露 logo_key
    pub = client_for("sales").get("/api/legal-entities/").json()[0]
    assert pub["has_logo"] is True
    assert "logo_key" not in pub


def test_r10_p0_c_part_location_required_on_formal_render_and_preserved(client_for, base, users):
    ent_c = LegalEntity.objects.get(code="C")
    sign_template(ent_c, users["leader"])
    a = client_for("assistant")

    rq = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent_c.id}, format="json")
    rid = rq.json()["latest"]["id"]
    # 草稿阶段允许 part_location 为空
    rl = a.post(f"/api/quote-revisions/{rid}/lines/", {"name": "电动润滑系统", "model": "KLD-900", "unit": "套", "qty": "1", "unit_price": "68000"}, format="json")
    assert rl.status_code == 201
    line_id = rl.json()["lines"][0]["id"]

    # 正式生成前必须填写润滑部位
    rr_fail = a.post(f"/api/quote-revisions/{rid}/render/")
    assert rr_fail.status_code == 400
    assert rr_fail.json()["code"] == "part_location_required"

    # 补填润滑部位后正式生成成功，且 PDF 输出的是 part_location（行走机构）而非 model（KLD-900）
    assert a.patch(f"/api/quote-revisions/{rid}/lines/{line_id}/", {"part_location": "行走机构"}, format="json").status_code == 200
    rr_ok = a.post(f"/api/quote-revisions/{rid}/render/")
    assert rr_ok.status_code == 200, rr_ok.content
    txt = _flat(_pdf_text(a.get(f"/api/quote-revisions/{rid}/pdf/").content))
    assert "行走机构" in txt
    assert "KLD-900" not in txt


# ------------------------------------------------------------------ P1 + P2：A/B/C 三套 PDF & Excel 保真测试
def test_r10_p1_p2_template_a_bolenteck_pdf_and_xlsx_fidelity(client_for, base, users):
    ent_a = LegalEntity.objects.get(code="A")
    key, sha = _make_png_logo()
    LegalEntity.objects.filter(pk=ent_a.pk).update(
        name="博恩特机电设备（北京）有限公司",
        short_name="博恩特",
        name_en="Bolenteck Electromechanical Equipment (Beijing) Co., Ltd.",
        address_en="Building 10, No. 15 Jingsheng South Street, Yizhuang Development Zone, Beijing, China",
        currency_label="人民币CNY",
        quote_title="报价单",
        show_tax_columns=False,
        default_terms="",
        footer_note="UAT测试演示尾注",
        logo_key=key,
        logo_sha256=sha,
    )
    ent_a.refresh_from_db()
    sign_template(ent_a, users["leader"])

    a = client_for("assistant")
    rq = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent_a.id}, format="json")
    rid = rq.json()["latest"]["id"]
    a.patch(f"/api/quote-revisions/{rid}/", {
        "ref_copper_price": "110500",
        "delivery_terms": "DDP",
        "payment_terms": "预付30%，发货前付清。",
        "warranty": "12个月",
        "valid_days": 30,
    }, format="json")
    a.post(f"/api/quote-revisions/{rid}/lines/", {
        "name": "阻燃拖令电缆", "model": "3x50mm²", "brand": "Bolenteck",
        "description": "动力电缆 C级阻燃 380V 3.5kW IP55 25MPa", "unit": "米", "qty": "610", "unit_price": "385.16",
    }, format="json")
    assert a.post(f"/api/quote-revisions/{rid}/render/").status_code == 200

    # PDF 保真
    pdf_txt = _pdf_text(a.get(f"/api/quote-revisions/{rid}/pdf/").content)
    flat = _flat(pdf_txt)
    for must in [
        "博恩特机电设备（北京）有限公司", "QUOTATION", "1.General", "2.Exchangerate",
        "http://www.boc.cn/sourcedb/whpj/", "3.MetalPrice",
        "P1=P0+(C1-C0)", "copperweight", "aluminiumweight",
        "BolenteckElectromechanicalEquipment(Beijing)Co.,Ltd.",
        "总价：234,947.60", "380V", "3.5kW", "IP55", "25MPa",
    ]:
        assert must in flat, must
    assert "含税单价" not in flat and "未税合计" not in flat and "税额" not in flat and "人民币金额(大写)" not in flat
    assert "UAT" not in flat and "演示" not in flat

    # Excel 保真
    xlsx_bytes = a.get(f"/api/quote-revisions/{rid}/xlsx/").content
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert wb.calculation.fullCalcOnLoad is True
    ws = wb["List1"]
    assert ws.print_title_rows == "$12:$13"
    assert ws.page_setup.fitToWidth == 1 and ws.page_setup.fitToHeight == 0
    assert len(ws._images) == 1
    assert ws["J14"].value == "=ROUND(G14*I14,2)"
    assert ws["J15"].value == "=SUM(J14:J14)"
    all_vals = "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "TODAY()" not in all_vals
    assert "http://www.boc.cn/sourcedb/whpj/" in all_vals
    assert "P1=P0+(C1-C0)" in all_vals
    meta = {r[0]: r[1] for r in wb["_ISH_META"].iter_rows(min_row=2, values_only=True)}
    assert meta["template_key"] == "A" and meta["template_version"] == TEMPLATE_VERSION
    assert Decimal(meta["total_gross"]) == Decimal("234947.60")


def test_r10_p1_p2_template_b_field_pdf_and_xlsx_fidelity(client_for, base, users):
    ent_b = LegalEntity.objects.get(code="B")
    key, sha = _make_png_logo()
    LegalEntity.objects.filter(pk=ent_b.pk).update(
        name="孚尔德传动技术（北京）有限公司",
        short_name="孚尔德",
        name_en="Field Transmission Technology (Beijing) Co., Ltd",
        website="www.field-international.cn",
        email="info@field-international.cn",
        currency_label="人民币（元）",
        intro_text="感谢您对我公司孚尔德产品的关注，有关报价如下：",
        show_tax_columns=False,
        default_terms="",
        default_valid_days=90,
        logo_key=key,
        logo_sha256=sha,
    )
    ent_b.refresh_from_db()
    sign_template(ent_b, users["leader"])

    a = client_for("assistant")
    rq = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent_b.id}, format="json")
    rid = rq.json()["latest"]["id"]
    # 动态修改交货期与有效期，验证条款实时同步更新
    a.patch(f"/api/quote-revisions/{rid}/", {"delivery_terms": "45天", "valid_days": 60, "ref_copper_price": "99999"}, format="json")
    a.post(f"/api/quote-revisions/{rid}/lines/", {
        "name": "鼓式制动器", "model": "RD400-TH806", "unit": "台", "qty": "4", "unit_price": "42500",
        "params": [{"key": "t", "label": "制动力矩", "value": "1610", "unit": "Nm"}],
    }, format="json")
    assert a.post(f"/api/quote-revisions/{rid}/render/").status_code == 200

    flat = _flat(_pdf_text(a.get(f"/api/quote-revisions/{rid}/pdf/").content))
    for must in [
        "感谢您对我公司孚尔德产品的关注，有关报价如下：",
        "制动力矩:", "1610Nm", "合计：170000", "人民币金额(大写)：壹拾柒万元整",
        "报价产品为英国孚尔德（FIELD）进口品牌。",
        "以上报价为含增值税专用发票，用户指定地点交货价。",
        "交货期：45天。", "报价有效期：60天。", "此报价仅对本项目有效。", "此致",
    ]:
        assert must in flat, must
    assert "99999" not in flat  # B 模板不显示铜价参考行
    assert "未税合计" not in flat and "税额" not in flat

    xlsx_bytes = a.get(f"/api/quote-revisions/{rid}/xlsx/").content
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws = wb["Quotation"]
    assert ws.print_title_rows == "$13:$13"
    assert len(ws._images) == 1
    assert ws["D13"].value is None  # 保留原始 D 间隔列
    assert ws["H14"].value == "=ROUND(G14*E14,2)"
    assert ws["B15"].value == "制动力矩:" and ws["C15"].value == "1610Nm"
    assert ws["H16"].value == "=SUM(H14:H15)"
    all_vals = "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "TODAY()" not in all_vals and "此致" in all_vals and "交货期：45天。" in all_vals
    meta = {r[0]: r[1] for r in wb["_ISH_META"].iter_rows(min_row=2, values_only=True)}
    assert meta["template_key"] == "B" and Decimal(meta["total_gross"]) == Decimal("170000.00")


def test_r10_p1_p2_template_c_kelad_pdf_xlsx_and_long_list_merge(client_for, base, users):
    ent_c = LegalEntity.objects.get(code="C")
    key, sha = _make_png_logo()
    LegalEntity.objects.filter(pk=ent_c.pk).update(
        name="科莱德工业设备（北京）有限公司",
        short_name="科莱德",
        name_en="Kelad Industrial Equipment (Beijing) Co,.Ltd.",
        website="www.kelad.cn",
        email="info@kelad.cn",
        phone="010-68886116",
        fax="010-68886116-101",
        show_tax_columns=False,
        default_terms="",
        logo_key=key,
        logo_sha256=sha,
    )
    ent_c.refresh_from_db()
    sign_template(ent_c, users["leader"])

    a = client_for("assistant")
    rq = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent_c.id}, format="json")
    rid = rq.json()["latest"]["id"]
    a.patch(f"/api/quote-revisions/{rid}/", {"host_qty": 2, "host_label": "台斗轮", "ref_copper_price": "88888"}, format="json")
    for ln in [
        {"name": "防爆单线电动润滑系统", "model": "KLD-1", "part_location": "行走机构", "unit": "套", "qty": "1", "unit_price": "68000", "params": [{"key": "p", "label": "润滑点数", "value": "48", "unit": "个润滑点"}]},
        {"name": "防爆单线电动润滑系统", "model": "KLD-2", "part_location": "回转+俯仰机构", "unit": "套", "qty": "1", "unit_price": "65000", "params": [{"key": "p", "label": "润滑点数", "value": "30", "unit": "个润滑点"}]},
        {"name": "手动润滑系统", "model": "KLD-3", "part_location": "斗轮机构", "unit": "套", "qty": "1", "unit_price": "12000", "params": [{"key": "p", "label": "润滑点数", "value": "2", "unit": "个润滑点"}]},
    ]:
        assert a.post(f"/api/quote-revisions/{rid}/lines/", ln, format="json").status_code == 201
    assert a.post(f"/api/quote-revisions/{rid}/render/").status_code == 200

    flat = _flat(_pdf_text(a.get(f"/api/quote-revisions/{rid}/pdf/").content))
    for must in [
        "润", "滑部位", "行走机构", "回转+俯仰机构", "斗轮机构",
        "48个润滑点", "30个润滑点", "2个润滑点",
        "合计：145000", "2台斗轮总计：290000", "人民币金额(大写)：贰拾玖万元整",
        "以上整套润滑装置是意大利B-systems品牌。",
        "以上报价含增值税13%专用发票。",
        "运输方式：根据客户要求，暂定陆运。",
    ]:
        assert must in flat, must
    assert flat.count("防爆单线电动润滑系统") == 1
    assert "88888" not in flat and "单套含税合计" not in flat and "2台斗轮含税总计" not in flat

    # Excel 保真：同名合并 B20:B21 + 合计 + 主机总计公式
    xlsx_bytes = a.get(f"/api/quote-revisions/{rid}/xlsx/").content
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws = wb["Sheet1"]
    assert ws.print_title_rows == "$19:$19"
    assert len(ws._images) == 1
    merges = {str(m) for m in ws.merged_cells.ranges}
    assert "B20:B21" in merges
    assert ws["G20"].value == "=ROUND(F20*E20,2)"
    assert ws["G23"].value == "=SUM(G20:G22)"
    assert ws["F24"].value == "2台斗轮总计：" and ws["G24"].value == "=G23*2"
    meta = {r[0]: r[1] for r in wb["_ISH_META"].iter_rows(min_row=2, values_only=True)}
    assert meta["template_key"] == "C" and Decimal(meta["total_gross"]) == Decimal("290000.00")

    # 长清单反例（24 行跨页）：同名连续组仍保留合并，不会因总表较长整体取消合并
    rq2 = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": ent_c.id}, format="json")
    rid2 = rq2.json()["latest"]["id"]
    for g in range(1, 13):
        for sub in ("驱动端", "非驱动端"):
            a.post(f"/api/quote-revisions/{rid2}/lines/", {
                "name": f"集中润滑分组{g:02d}", "model": f"M-{g}", "part_location": f"部位{g}-{sub}",
                "unit": "套", "qty": "1", "unit_price": "10000",
            }, format="json")
    assert a.post(f"/api/quote-revisions/{rid2}/render/").status_code == 200
    pdf2 = a.get(f"/api/quote-revisions/{rid2}/pdf/").content
    flat2 = _flat(_pdf_text(pdf2))
    assert flat2.count("集中润滑分组01") == 1
    assert flat2.count("集中润滑分组12") == 1


# ------------------------------------------------------------------ P4：r9 → r10 版本门禁与合同版本不变
def test_r10_p4_r9_signoff_and_preview_cannot_authorize_r10(client_for, base, users):
    assert TEMPLATE_VERSION == "2026.12-r12"
    assert ContractRevision.TEMPLATE_VERSION == "2026.12-r1"

    ent = base["ents"][0]
    TemplateSignoff.objects.filter(entity=ent).delete()
    TemplateSignoffPreview.objects.filter(entity=ent).delete()
    # 写入旧版 r9 签收
    TemplateSignoff.objects.create(
        entity=ent, template_key=ent.template_key, template_version="2026.12-r9",
        config_sha256=ent.signoff_config_sha256(), config={}, note="r9 历史签收", signed_by=users["leader"],
    )
    assert ent.current_signoff() is None
    assert ent.quote_signoff_status()["status"] == "VERSION_CHANGED"

    # r9 的预览确认不能授权 r10 签收
    from django.utils import timezone

    TemplateSignoffPreview.objects.create(
        entity=ent, kind=TemplateSignoffPreview.QUOTE, template_key=ent.template_key,
        template_version="2026.12-r9", config_sha256=ent.signoff_config_sha256(),
        preview_pdf_sha256="a" * 64, confirmed_by=users["leader"], confirmed_at=timezone.now(),
    )
    from apps.organizations.services import QUOTE_SIGNOFF_CHECKLIST

    l = client_for("leader")
    rs = l.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "尝试用 r9 预览直接签收 r10",
        "preview_pdf_sha256": "a" * 64,
        "checklist": list(QUOTE_SIGNOFF_CHECKLIST),
    }, format="json")
    assert rs.status_code == 409, rs.content
    assert rs.json()["code"] == "preview_required"
