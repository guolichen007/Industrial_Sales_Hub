"""R11 专项测试：A=宋体 / B=黑体 / C=楷体 独立并发安全字体 Profile、PDF 字体嵌入、Excel 逐单元格中文字体检查、缺失阻断与 r10→r11 签收门禁。"""
import concurrent.futures
import io
import re

import pytest
from django.utils import timezone
from openpyxl import load_workbook

from apps.common import pdfkit
from apps.common.pdfkit import FontUnavailableError, register_fonts
from apps.contracts.models import ContractRevision
from apps.organizations.models import LegalEntity, TemplateSignoff, TemplateSignoffPreview
from apps.organizations.services import QUOTE_SIGNOFF_CHECKLIST
from apps.quotations.pdf import TEMPLATE_VERSION, render_quote_pdf
from apps.quotations.templates_spec import DEFAULT_INTRO_B, DEFAULT_TERMS_BY_KEY
from apps.quotations.xlsx import render_quote_xlsx

pytestmark = pytest.mark.django_db


def _sample_snap(tk: str) -> dict:
    return {
        "schema": 4,
        "code": f"{tk}-2026-R11-001",
        "version": 1,
        "template_key": tk,
        "template_version": TEMPLATE_VERSION,
        "trial": False,
        "signoff": None,
        "price_basis": "GROSS",
        "pricing_policy": "GROSS_FINAL_V1",
        "show_tax_breakdown": False,
        "legal_entity": {
            "code": tk,
            "name": {"A": "博恩特机电设备（北京）有限公司", "B": "孚尔德传动技术（北京）有限公司", "C": "科莱德工业设备（北京）有限公司"}[tk],
            "short_name": {"A": "博恩特", "B": "孚尔德", "C": "科莱德"}[tk],
            "name_en": {"A": "Bolenteck Co., Ltd.", "B": "Field Co., Ltd.", "C": "Kelad Co., Ltd."}[tk],
            "address": "北京市经济技术开发区",
            "address_en": "Beijing, China",
            "website": "www.example.cn",
            "phone": "010-68880000",
            "fax": "010-68880001",
            "email": "info@example.cn",
            "tax_no": "",
            "bank_name": "",
            "bank_account": "",
            "footer_note": "",
            "quote_title": "报 价 单" if tk == "C" else "报价单",
            "intro_text": DEFAULT_INTRO_B if tk == "B" else "",
            "show_tax_columns": False,
            "currency_label": "人民币CNY" if tk == "A" else "人民币（元）",
            "logo_key": "",
            "logo_sha256": "",
            "layout_config": {},
        },
        "layout_config": {},
        "recipient": {"id": 1, "name": "示例重工装备股份有限公司"},
        "recipient_contact": {"name": "王工", "position": "经理", "mobile": "13800000000", "phone": "", "email": "buyer@example.com"},
        "sender": {"name": "业务代表", "phone": "010-68880000", "mobile": "13900000000", "email": "sales@example.com"},
        "project": {"id": 1, "code": "PRJ-R11", "name": "示例港口配套项目"},
        "title": f"R11-{tk}",
        "quote_date": "2026-12-10",
        "valid_days": 90 if tk == "B" else 30,
        "delivery_terms": "DDP" if tk == "A" else "3个月",
        "payment_terms": "预付30%，发货前付清。",
        "warranty": "12个月",
        "terms": DEFAULT_TERMS_BY_KEY[tk],
        "remark": "",
        "reference": {"copper": "110500" if tk == "A" else "", "fx": "", "valid_until": "", "note": ""},
        "brand_summary": "Bolenteck",
        "host_qty": 2 if tk == "C" else 1,
        "host_label": "台斗轮" if tk == "C" else "台",
        "show_upper_amount": tk != "A",
        "prepared_by": "测试员",
        "lines": [
            {
                "model": "RD400-25MPa-380V-3.5kW",
                "part_location": "行走机构",
                "name": "防爆单线电动润滑系统",
                "brand": "Bolenteck",
                "description": "工作压力25MPa 功率3.5kW 电压380V 防护IP55",
                "supply_type": "",
                "price_confirmed": True,
                "params_shown": [{"key": "p1", "label": "润滑点数", "value": "48", "unit": "个润滑点"}],
                "unit": "套",
                "qty": "2",
                "multiplier": "1",
                "qty_total": "2",
                "unit_price": "47500.00",
                "tax_rate": "0.1300",
                "discount_rate": "0.0000",
                "line_net": "84070.80",
                "line_tax": "10929.20",
                "line_gross": "95000.00",
                "amount": "95000.00",
                "remark": "",
                "note": "",
                "product_id": None,
            }
        ],
        "totals": {
            "set_net": "84070.80",
            "set_tax": "10929.20",
            "set_gross": "95000.00",
            "net": "168141.60" if tk == "C" else "84070.80",
            "tax": "21858.40" if tk == "C" else "10929.20",
            "gross": "190000.00" if tk == "C" else "95000.00",
        },
    }


def _pdf_font_names(pdf_bytes: bytes) -> set[str]:
    return set(m.decode("latin1") for m in re.findall(rb"/BaseFont\s*/([^\s/\[\]<>()]+)", pdf_bytes))


def test_r11_three_distinct_embedded_pdf_fonts_and_no_droid_fallback():
    """验证 A=宋体(AR PL SungtiL GB) / B=黑体(WenQuanYi Micro Hei) / C=楷体(AR PL KaitiM GB) 各自独立嵌入，不含 DroidSansFallback。"""
    pa = register_fonts("A")
    pb = register_fonts("B")
    pc = register_fonts("C")
    assert pa["path"] == "gbsn00lp.ttf" and pa["font"] == "CJK-Songti"
    assert pb["path"] == "wqy-microhei.ttc" and pb["font"] == "CJK-Heiti"
    assert pc["path"] == "gkai00mp.ttf" and pc["font"] == "CJK-Kaiti"

    fonts_a = _pdf_font_names(render_quote_pdf(_sample_snap("A")))
    fonts_b = _pdf_font_names(render_quote_pdf(_sample_snap("B")))
    fonts_c = _pdf_font_names(render_quote_pdf(_sample_snap("C")))

    # 三份 PDF 均不含 DroidSansFallback，且均包含 DejaVuSans 英文混排
    for fn_set in (fonts_a, fonts_b, fonts_c):
        assert not any("DroidSans" in f for f in fn_set), fn_set
        assert any("DejaVuSans" in f for f in fn_set), fn_set

    # 三份 PDF 内部实际嵌入的 CJK 字体各不相同（AR PL SungtiL GB=BousungEG-Light-GB / WenQuanYiMicroHei / AR PL KaitiM GB=GBZenKai-Medium）
    assert any("BousungEG-Light-GB" in f for f in fonts_a), fonts_a
    assert any("WenQuanYiMicroHei" in f for f in fonts_b), fonts_b
    assert any("GBZenKai-Medium" in f for f in fonts_c), fonts_c
    assert fonts_a != fonts_b and fonts_b != fonts_c and fonts_a != fonts_c


def test_r11_concurrent_abc_pdf_rendering_has_no_font_race():
    """多用户并发同时渲染 A/B/C 报价单，每份 PDF 均严格保持各自专属字体，绝无并发竞争污染。"""
    tasks = [("A", _sample_snap("A")), ("B", _sample_snap("B")), ("C", _sample_snap("C"))] * 4

    def _run(item):
        tk, snap = item
        return tk, _pdf_font_names(render_quote_pdf(snap))

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(_run, tasks))

    for tk, fn_set in results:
        assert not any("DroidSans" in f for f in fn_set), (tk, fn_set)
        if tk == "A":
            assert any("BousungEG-Light-GB" in f for f in fn_set) and not any("GBZenKai-Medium" in f for f in fn_set)
        elif tk == "B":
            assert any("WenQuanYiMicroHei" in f for f in fn_set) and not any("BousungEG-Light-GB" in f for f in fn_set) and not any("GBZenKai-Medium" in f for f in fn_set)
        else:
            assert any("GBZenKai-Medium" in f for f in fn_set) and not any("BousungEG-Light-GB" in f for f in fn_set)


def test_r11_missing_font_raises_explicit_error_no_silent_fallback(monkeypatch, tmp_path):
    """字体资产缺失时必须明确抛出 FontUnavailableError，绝不静默退回 DroidSansFallback。"""
    monkeypatch.setattr(pdfkit, "BUNDLED_DIR", tmp_path)
    saved = dict(pdfkit._profiles)
    try:
        pdfkit._profiles.pop("A", None)
        with pytest.raises(FontUnavailableError):
            pdfkit.register_fonts("A")
    finally:
        pdfkit._profiles.clear()
        pdfkit._profiles.update(saved)


def test_r11_excel_chinese_fonts_per_company():
    """逐单元格验证 Excel 中文字体配置：A=宋体、B=黑体、C=楷体，绝不混入 Microsoft YaHei。"""
    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    expected = {"A": "宋体", "B": "黑体", "C": "楷体"}

    for tk, want_font in expected.items():
        data = render_quote_xlsx(_sample_snap(tk), status="GENERATED", snapshot_sha256="f" * 64)
        wb = load_workbook(io.BytesIO(data), data_only=False)
        ws = wb.active
        cjk_cells = 0
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None and cjk_re.search(str(cell.value)):
                    cjk_cells += 1
                    assert cell.font.name == want_font, f"模板 {tk} 单元格 {cell.coordinate} ({cell.value!r}) 字体为 {cell.font.name!r}，预期 {want_font!r}"
        assert cjk_cells >= 10


def test_r11_r10_signoff_and_preview_cannot_authorize_r11(client_for, base, users):
    """模板升至 2026.12-r12，合同版本保持 2026.12-r1，r11 签收和 r11 预览确认不能授权 r12。"""
    assert TEMPLATE_VERSION == "2026.12-r12"
    assert ContractRevision.TEMPLATE_VERSION == "2026.12-r1"

    ent = base["ents"][0]
    TemplateSignoff.objects.filter(entity=ent).delete()
    TemplateSignoffPreview.objects.filter(entity=ent).delete()
    TemplateSignoff.objects.create(
        entity=ent, template_key=ent.template_key, template_version="2026.12-r11",
        config_sha256=ent.signoff_config_sha256(), config={}, note="r11 历史签收", signed_by=users["leader"],
    )
    assert ent.current_signoff() is None
    assert ent.quote_signoff_status()["status"] == "VERSION_CHANGED"

    TemplateSignoffPreview.objects.create(
        entity=ent, kind=TemplateSignoffPreview.QUOTE, template_key=ent.template_key,
        template_version="2026.12-r11", config_sha256=ent.signoff_config_sha256(),
        preview_pdf_sha256="b" * 64, confirmed_by=users["leader"], confirmed_at=timezone.now(),
    )
    l = client_for("leader")
    rs = l.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "尝试用 r11 预览直接签收 r12",
        "preview_pdf_sha256": "b" * 64,
        "checklist": list(QUOTE_SIGNOFF_CHECKLIST),
    }, format="json")
    assert rs.status_code == 409 and rs.json()["code"] == "preview_required"
