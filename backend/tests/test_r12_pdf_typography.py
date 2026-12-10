"""R12 专项测试：PDF 中文局部合成粗体（2 Tr）、混排字重映射、科莱德 C 模板表格分级边框与 r11→r12 签收门禁。"""
import base64
import concurrent.futures
import io
import os
import re
import shutil
import subprocess
import tempfile
import zlib

import pytest
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.textobject import PDFTextObject
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

from apps.common import pdfkit
from apps.common.pdfkit import (
    _CJK_BOLD_FONTS,
    _SyntheticBoldTextObject,
    _font_for_role,
    make_numbered_canvas,
    mixed_width,
    mx,
    register_fonts,
)
from apps.contracts.models import ContractRevision
from apps.organizations.models import TemplateSignoff, TemplateSignoffPreview
from apps.organizations.services import QUOTE_SIGNOFF_CHECKLIST
from apps.quotations.pdf import BLUE_A, INK, TEMPLATE_VERSION, _Ctx, _build_c, render_quote_pdf
from tests.test_r032_legal_entity_change_request import _extract_pdf_text
from tests.test_r11_font_profiles import _pdf_font_names, _sample_snap

pytestmark = pytest.mark.django_db


def _all_page_streams(pdf_bytes: bytes) -> str:
    """解压 PDF 中所有页面内容流（不依赖第三方 PDF 解析库）。"""
    chunks = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.S):
        raw_full = m.group(1)
        raw = raw_full.strip()
        data = None
        if raw.endswith(b"~>"):
            try:
                data = zlib.decompress(base64.a85decode(raw[:-2], ignorechars=b" \t\r\n"))
            except Exception:
                data = None
        if data is None:
            try:
                data = zlib.decompress(raw_full)
            except Exception:
                data = raw_full
        txt = data.decode("latin1", errors="ignore")
        if "BT" in txt or " w\n" in txt or " w " in txt:
            chunks.append(txt)
    return "\n".join(chunks)


def _extract_all_text(pdf_bytes: bytes) -> str:
    return _extract_pdf_text(pdf_bytes)


def _extract_raw_pdf_text(pdf_bytes: bytes) -> str:
    """按内容流顺序提取文字（Poppler 可用时用 pdftotext -raw，避免 -layout 窄列水平交错；不可用时回退 ToUnicode CMap 解码）。"""
    if shutil.which("pdftotext"):
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
                f.write(pdf_bytes)
                tmp_path = f.name
            res = subprocess.run(["pdftotext", "-raw", tmp_path, "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
    return _extract_pdf_text(pdf_bytes)


def _render_single_para(markup: str, style: ParagraphStyle, profile: str) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=18 * mm, invariant=1)
    prof = register_fonts(profile)
    canvas_cls = make_numbered_canvas("footer", prof["font"], profile=profile)
    doc.build([Paragraph(markup, style)], canvasmaker=canvas_cls)
    return buf.getvalue()


def test_r12_font_for_role_and_mx_bold_mapping():
    """验证 A/B/C 的 CJK、fallback、Latin 在 bold/regular 下的字体映射完全一致。"""
    for tk in ("A", "B", "C"):
        prof = register_fonts(tk)
        assert prof["bold"] in _CJK_BOLD_FONTS
        assert _font_for_role(prof, "cjk", prof["font"], True) == prof["bold"]
        assert _font_for_role(prof, "cjk", prof["font"], False) == prof["font"]
        assert _font_for_role(prof, "latin", prof["font"], True) == "LatinSans-Bold"
        assert _font_for_role(prof, "latin", prof["font"], False) == "LatinSans"
        if tk != "B":
            assert _font_for_role(prof, "fallback", prof["font"], True) == "CJK-Heiti-Bold"
            assert _font_for_role(prof, "fallback", prof["font"], False) == "CJK-Heiti"

        m_bold = mx("报价单 ABC", bold=True, profile=tk)
        assert f"<font name='{prof['bold']}'>报价单 </font>" in m_bold or f"<font name='{prof['bold']}'>报价单</font>" in m_bold
        assert "<font name='LatinSans-Bold'>ABC</font>" in m_bold

        m_reg = mx("报价单 ABC", bold=False, profile=tk)
        assert prof["bold"] not in m_reg
        assert "<font name='LatinSans'>ABC</font>" in m_reg


def test_r12_pdf_stream_has_tr2_for_bold_tr0_for_regular_and_matching_stroke_color():
    """验证 PDF 内容流中粗体中文使用 2 Tr、普通文本使用 0 Tr，且描边颜色与填充颜色一致。"""
    for tk in ("A", "B", "C"):
        pdf_bytes = render_quote_pdf(_sample_snap(tk))
        stream = _all_page_streams(pdf_bytes)
        assert " 2 Tr" in stream or "\n2 Tr" in stream, f"模板 {tk} 缺少 2 Tr 合成粗体指令"
        assert " 0 Tr" in stream or "\n0 Tr" in stream, f"模板 {tk} 缺少 0 Tr 普通填充指令"

    # 验证彩色中文粗体（Template A 公司名 BLUE_A）描边色 RG 与填充色 rg 一致
    prof_a = register_fonts("A")
    st_blue_bold = ParagraphStyle("blue_bold", fontName=prof_a["bold"], fontSize=15.5, leading=20, textColor=BLUE_A)
    pdf_blue = _render_single_para(mx("博恩特机电设备（北京）有限公司", bold=True, profile="A"), st_blue_bold, "A")
    stream_blue = _all_page_streams(pdf_blue)
    r, g, b = BLUE_A.red, BLUE_A.green, BLUE_A.blue
    rg_matches = re.findall(r"([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+rg", stream_blue)
    RG_matches = re.findall(r"([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+RG", stream_blue)
    assert any(abs(float(x) - r) < 1e-3 and abs(float(y) - g) < 1e-3 and abs(float(z) - b) < 1e-3 for x, y, z in rg_matches)
    assert any(abs(float(x) - r) < 1e-3 and abs(float(y) - g) < 1e-3 and abs(float(z) - b) < 1e-3 for x, y, z in RG_matches)
    assert "2 Tr" in stream_blue


def test_r12_regular_body_text_not_accidentally_bolded():
    """验证纯普通正文段落绝不会触发 2 Tr。"""
    for tk in ("A", "B", "C"):
        prof = register_fonts(tk)
        st_reg = ParagraphStyle("reg", fontName=prof["font"], fontSize=9, leading=12, textColor=INK)
        pdf_reg = _render_single_para(mx("普通正文内容测试 25MPa 380V", bold=False, profile=tk), st_reg, tk)
        stream = _all_page_streams(pdf_reg)
        assert "2 Tr" not in stream, f"模板 {tk} 普通正文意外触发 2 Tr"
        assert "0 Tr" in stream


def test_r12_regular_and_bold_cjk_width_identical():
    """验证合成描边不改变 CJK Regular 与 Bold 的字符宽度测量结果。"""
    sample = "防爆单线电动润滑系统报价单合计总价人民币"
    for tk in ("A", "B", "C"):
        prof = register_fonts(tk)
        w_reg = mixed_width(sample, prof["font"], 10.5, bold=False, profile=tk)
        w_bold = mixed_width(sample, prof["bold"], 10.5, bold=True, profile=tk)
        assert w_reg == pytest.approx(w_bold, abs=1e-6)


def test_r12_latin_bold_uses_dejavu_bold_without_synthetic_stroke():
    """验证英文粗体继续使用 DejaVuSans-Bold 且不触发 2 Tr 合成描边。"""
    for tk in ("A", "B", "C"):
        prof = register_fonts(tk)
        st_bold = ParagraphStyle("lat_bold", fontName=prof["bold"], fontSize=12, leading=15, textColor=INK)
        pdf_lat = _render_single_para(mx("QUOTATION 2026-12-10", bold=True, profile=tk), st_bold, tk)
        fonts = _pdf_font_names(pdf_lat)
        assert any("DejaVuSans-Bold" in f for f in fonts), fonts
        stream = _all_page_streams(pdf_lat)
        assert "2 Tr" not in stream, f"模板 {tk} 纯英文粗体不应触发 2 Tr"


def test_r12_rare_cjk_fallback_bold_uses_heiti_bold_and_tr2():
    """验证 GB2312 之外的生僻汉字 fallback 在 bold=True 下进入 CJK-Heiti-Bold 并触发 2 Tr，且字符完整保留。"""
    prof_a = register_fonts("A")
    prof_b = register_fonts("B")
    rare_candidates = [chr(cp) for cp in sorted(prof_b["cmap"] - prof_a["cmap"]) if 0x4E00 <= cp <= 0x9FFF]
    assert rare_candidates, "预期 WenQuanYi Micro Hei 包含超出 GB2312 的扩展汉字"
    rare_ch = next((c for c in ("镕", "喆", "堃", "淼", "犇") if c in rare_candidates), rare_candidates[0])

    m_bold = mx(f"测试{rare_ch}项", bold=True, profile="A")
    assert f"<font name='CJK-Heiti-Bold'>{rare_ch}</font>" in m_bold
    m_reg = mx(f"测试{rare_ch}项", bold=False, profile="A")
    assert f"<font name='CJK-Heiti'>{rare_ch}</font>" in m_reg

    st_bold = ParagraphStyle("rare_bold", fontName=prof_a["bold"], fontSize=11, leading=14, textColor=INK)
    pdf_bytes = _render_single_para(m_bold, st_bold, "A")
    stream = _all_page_streams(pdf_bytes)
    assert "2 Tr" in stream
    fonts = _pdf_font_names(pdf_bytes)
    assert any("BousungEG-Light-GB" in f for f in fonts)
    assert any("WenQuanYiMicroHei" in f for f in fonts)
    assert rare_ch in _extract_all_text(pdf_bytes)


def test_r12_concurrent_abc_rendering_no_font_pollution_and_text_intact():
    """多线程并发生成 A/B/C 报价单，验证字体隔离、2 Tr 存在、字符完整且无污染。"""
    tasks = [("A", _sample_snap("A")), ("B", _sample_snap("B")), ("C", _sample_snap("C"))] * 4

    def _run(item):
        tk, snap = item
        data = render_quote_pdf(snap)
        return tk, _pdf_font_names(data), _all_page_streams(data), _extract_raw_pdf_text(data)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(_run, tasks))

    for tk, fn_set, stream, txt in results:
        compact_txt = re.sub(r"\s+", "", txt)
        assert "2 Tr" in stream and "0 Tr" in stream
        assert not any("DroidSans" in f for f in fn_set)
        expected_entity = {
            "A": "博恩特机电设备（北京）有限公司",
            "B": "孚尔德传动技术（北京）有限公司",
            "C": "科莱德工业设备（北京）有限公司",
        }[tk]
        assert expected_entity in compact_txt
        assert "防爆单线电动润滑系统" in compact_txt
        if tk in ("A", "B"):
            assert "25MPa" in txt
        else:
            assert "行走机构" in compact_txt and "48个润滑点" in compact_txt
        if tk == "A":
            assert any("BousungEG-Light-GB" in f for f in fn_set)
            assert not any("GBZenKai-Medium" in f for f in fn_set)
        elif tk == "B":
            assert any("WenQuanYiMicroHei" in f for f in fn_set)
            assert not any("BousungEG-Light-GB" in f for f in fn_set)
            assert not any("GBZenKai-Medium" in f for f in fn_set)
        else:
            assert any("GBZenKai-Medium" in f for f in fn_set)
            assert not any("BousungEG-Light-GB" in f for f in fn_set)


def test_r12_kelad_c_table_borders_075_internal_and_175_outer_except_right():
    """验证科莱德 C 模板明细表内部网格 0.75pt，顶/表头下/左/底外框 1.75pt，右侧外框保持 0.75pt，蓝线保持 1.8pt。"""
    snap = _sample_snap("C")
    ctx = _Ctx(snap)
    W = A4[0] - 28 * mm
    story = _build_c(ctx, W)
    tables = [f for f in story if isinstance(f, Table)]
    # 第 1 个为抬头表，第 2 个为客户信息表，第 3 个为明细表
    head_tbl, line_tbl = tables[0], tables[2]

    head_cmds = head_tbl._bkgrndcmds + head_tbl._linecmds
    assert any(cmd[0] == "LINEBELOW" and cmd[3] == 1.8 for cmd in head_cmds)

    line_cmds = [cmd[:5] for cmd in line_tbl._linecmds]
    assert ("GRID", (0, 0), (-1, -1), 0.75, INK) in line_cmds
    assert ("LINEABOVE", (0, 0), (-1, 0), 1.75, INK) in line_cmds
    assert ("LINEBELOW", (0, 0), (-1, 0), 1.75, INK) in line_cmds
    assert ("LINEBEFORE", (0, 0), (0, -1), 1.75, INK) in line_cmds
    assert ("LINEBELOW", (0, -1), (-1, -1), 1.75, INK) in line_cmds
    # 严禁使用 BOX 1.75 覆盖右边框，也不应有 LINEAFTER 1.75
    assert not any(cmd[0] == "BOX" for cmd in line_cmds)
    assert not any(cmd[0] == "LINEAFTER" for cmd in line_cmds)

    # 实际渲染的 PDF 内容流中也应包含 0.75 w（ReportLab fp_str 输出 .75 w）、1.75 w 和 1.8 w
    stream = _all_page_streams(render_quote_pdf(snap))
    assert re.search(r"(?:^|\s)0?\.75\s+w\b", stream)
    assert re.search(r"(?:^|\s)1\.75\s+w\b", stream)
    assert re.search(r"(?:^|\s)1\.8\s+w\b", stream)


def test_r12_default_profile_canvas_unchanged():
    """验证 DEFAULT Profile 不启用 _SyntheticBoldTextObject，合同 pdf_r2 等不受影响。"""
    prof_def = register_fonts("DEFAULT")
    cls_def = make_numbered_canvas("footer", prof_def["font"], profile="DEFAULT")
    c_def = cls_def(io.BytesIO(), pagesize=A4)
    tx_def = c_def.beginText(10, 10)
    assert type(tx_def) is PDFTextObject

    prof_a = register_fonts("A")
    cls_a = make_numbered_canvas("footer", prof_a["font"], profile="A")
    c_a = cls_a(io.BytesIO(), pagesize=A4)
    tx_a = c_a.beginText(10, 10)
    assert isinstance(tx_a, _SyntheticBoldTextObject)


def test_r12_r11_signoff_cannot_authorize_r12_and_new_signoff_preserves_history(client_for, base, users):
    """验证 R11 签收与预览不能授权 R12；重新预览确认并签收 R12 后，历史 R11 签收记录完整保留。"""
    assert TEMPLATE_VERSION == "2026.12-r12"
    assert ContractRevision.TEMPLATE_VERSION == "2026.12-r1"

    ent = base["ents"][0]
    TemplateSignoff.objects.filter(entity=ent).delete()
    TemplateSignoffPreview.objects.filter(entity=ent).delete()

    hist_r11 = TemplateSignoff.objects.create(
        entity=ent,
        template_key=ent.template_key,
        template_version="2026.12-r11",
        config_sha256=ent.signoff_config_sha256(),
        config={},
        note="r11 历史签收",
        signed_by=users["leader"],
    )
    TemplateSignoffPreview.objects.create(
        entity=ent,
        kind=TemplateSignoffPreview.QUOTE,
        template_key=ent.template_key,
        template_version="2026.12-r11",
        config_sha256=ent.signoff_config_sha256(),
        preview_pdf_sha256="c" * 64,
        confirmed_by=users["leader"],
        confirmed_at=timezone.now(),
    )

    assert ent.current_signoff() is None
    assert ent.quote_signoff_status()["status"] == "VERSION_CHANGED"

    l = client_for("leader")
    rs_bad = l.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "尝试用 r11 预览直接签收 r12",
        "preview_pdf_sha256": "c" * 64,
        "checklist": list(QUOTE_SIGNOFF_CHECKLIST),
    }, format="json")
    assert rs_bad.status_code == 409 and rs_bad.json()["code"] == "preview_required"

    # 完成 R12 重新预览 -> 确认 -> 签收
    rp = l.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {"kind": "QUOTE"}, format="json")
    assert rp.status_code == 200
    pdf_sha = rp["X-Preview-PDF-SHA256"]
    assert len(pdf_sha) == 64

    rc = l.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {
        "kind": "QUOTE",
        "preview_pdf_sha256": pdf_sha,
    }, format="json")
    assert rc.status_code == 200

    rs_ok = l.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "已核对 R12 字体加粗与表格边框样张",
        "preview_pdf_sha256": pdf_sha,
        "checklist": list(QUOTE_SIGNOFF_CHECKLIST),
    }, format="json")
    assert rs_ok.status_code == 201
    assert ent.current_signoff().template_version == "2026.12-r12"
    # 历史 R11 签收记录未被删除
    assert TemplateSignoff.objects.filter(id=hist_r11.id, template_version="2026.12-r11").exists()
