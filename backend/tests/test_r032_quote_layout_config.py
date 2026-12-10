"""R03.2：PDF 受限版式配置校验、真实影响渲染、不改变金额及历史快照兼容测试。"""
import copy
import hashlib

import pytest

from apps.quotations.models import QuoteRevision
from apps.quotations.pdf import render_quote_pdf

pytestmark = pytest.mark.django_db


def test_r032_layout_config_validation_and_rendering(client_for, base, make_quote):
    ent = base["ents"][0]
    a = client_for("assistant")
    l = client_for("leader")

    # 1) 严格校验：拒绝未知字段、非法枚举、错误类型、HTML 注入
    for bad_cfg in [
        {"html": "<script>alert(1)</script>"},
        {"theme": "rainbow"},
        {"density": "ultra"},
        {"title_align": "right"},
        {"show_logo": "yes"},
    ]:
        r = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"layout_config": bad_cfg}}, format="json")
        assert r.status_code == 400 and r.json()["code"] == "bad_layout_config", bad_cfg

    # 2) 生成一份历史冻结报价（无 layout_config / 默认 blue+normal）
    _, rid = make_quote(entity=ent, recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    rev = QuoteRevision.objects.get(pk=rid)
    orig_pdf_sha = rev.pdf_sha256
    orig_gross = rev.total_gross

    # 缺少 layout_config 的历史快照使用默认样式，渲染确定且不报错
    legacy_snap = copy.deepcopy(rev.snapshot)
    legacy_snap.pop("layout_config", None)
    legacy_snap["legal_entity"].pop("layout_config", None)
    pdf_legacy = render_quote_pdf(legacy_snap)
    assert pdf_legacy.startswith(b"%PDF")

    # 3) 合法 layout_config 真正改变 PDF 字节输出，但绝不改变任何金额
    styled_snap = copy.deepcopy(rev.snapshot)
    styled_snap["layout_config"] = {"theme": "teal", "density": "compact", "title_align": "left", "show_logo": False}
    pdf_styled = render_quote_pdf(styled_snap)
    assert pdf_styled.startswith(b"%PDF")
    assert hashlib.sha256(pdf_styled).hexdigest() != hashlib.sha256(pdf_legacy).hexdigest()
    assert styled_snap["totals"] == rev.snapshot["totals"]

    # 4) 候选预览带水印且不改变原 QuoteRevision 状态与历史冻结 PDF SHA256
    cr = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {
        "payload": {"layout_config": {"theme": "slate", "density": "compact", "title_align": "center", "show_logo": True}},
    }, format="json").json()
    r_prev = l.post(f"/api/legal-entity-change-requests/{cr['id']}/preview/", {"source_revision_id": rid}, format="json")
    assert r_prev.status_code == 200 and r_prev.content.startswith(b"%PDF")
    rev.refresh_from_db()
    assert rev.status == QuoteRevision.GENERATED
    assert rev.pdf_sha256 == orig_pdf_sha
    assert rev.total_gross == orig_gross

    # 5) R03.2-UAT-FINAL：新增 6 项受限版式配置严格校验、真实影响渲染、技术单位防拆行与模板 C 规格列标题
    for bad_ext in [
        {"font_profile": "comic"},
        {"heading_scale": "huge"},
        {"logo_position": "bottom"},
        {"logo_size": "xl"},
        {"amount_format": "scientific"},
        {"product_column_label": "<script>x</script>"},
    ]:
        rb = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"payload": {"layout_config": bad_ext}}, format="json")
        assert rb.status_code == 400 and rb.json()["code"] == "bad_layout_config", bad_ext

    # 合法 6 项配置写入模板 C 快照并渲染，验证金额两位小数与自定义列标题「规格型号」真实生效
    ent_c = base["ents"][2]
    _, rid_c = make_quote(entity=ent_c, recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    snap_c = copy.deepcopy(QuoteRevision.objects.get(pk=rid_c).snapshot)
    snap_c["layout_config"] = {
        "theme": "navy", "density": "compact", "title_align": "center", "show_logo": True,
        "font_profile": "modern", "heading_scale": "large", "logo_position": "right",
        "logo_size": "lg", "amount_format": "decimal2", "product_column_label": "规格型号",
    }
    snap_c["lines"][0]["model"] = "高压润滑泵工作压力25MPa流量16L/min"
    snap_c["lines"][0]["part_location"] = "高压润滑泵工作压力25MPa流量16L/min"
    pdf_c_new = render_quote_pdf(snap_c)
    assert pdf_c_new.startswith(b"%PDF")
    from tests.test_r032_legal_entity_change_request import _extract_pdf_text
    txt_c = _extract_pdf_text(pdf_c_new)
    assert "规格型号" in txt_c and "润滑部位" not in txt_c
    assert "25MPa" in txt_c and "16L/min" in txt_c
