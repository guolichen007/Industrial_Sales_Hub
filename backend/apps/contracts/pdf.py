"""R02-09 工业品通用合同 PDF（ReportLab，模板 2026.12-r1）。

原则：
- 金额全部来自后端 Decimal（apps.common.money），模板只格式化不计算；
- 草稿预览带斜向水印“草稿 · 未签署”，不推进状态；正式生成（GENERATED）不带水印；
- 双方信息、明细（名称/型号/规格/单位/数量/含税单价/税率/含税金额）、合计含税与大写、
  条款区（无信息显示“待补充”）、签字盖章栏（留空，不伪造盖章签字）；
- 真实违约责任/争议解决/商业条件由公司授权人员确认后填写，系统不擅自确定；
- R02-P6 修复：所有文本一律经 pdfkit.mx() 中英混排（CJK 字体不含的拉丁/数字/符号用拉丁后备字体），
  否则数字/编号/型号在正文层被静默丢弃（见 test_r02_p6_contract_pdf_content.py 正文断言）。
"""
import io

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.common.money import D, rmb_upper
from apps.common.pdfkit import FONT, FONT_BOLD, make_numbered_canvas, mx, register_fonts

TEMPLATE_VERSION = "2026.12-r1"
DRAFT_MARK = "草稿 · 未签署"

INK = colors.HexColor("#1b1f24")
GREY = colors.HexColor("#5b6470")
LINE = colors.HexColor("#9aa3ad")
BAND = colors.HexColor("#eef2f7")

PAGE_W, PAGE_H = A4
M = 18 * mm


def _fmt(v, places=2):
    return f"{D(v):,.{places}f}"


def _qty(v):
    d = D(v).normalize()
    return format(d, "f")


def _watermark(canvas, doc):
    from apps.common.pdfkit import draw_mixed

    canvas.saveState()
    canvas.setFillColorRGB(0.7, 0.15, 0.15, alpha=0.14)
    canvas.translate(PAGE_W / 2, PAGE_H / 2)
    canvas.rotate(28)
    draw_mixed(canvas, 0, 0, DRAFT_MARK, FONT, 34, align="center")
    canvas.restoreState()


def render_contract_pdf(revision, watermark=False) -> bytes:
    """渲染合同版本 PDF。watermark=True → 草稿预览水印。"""
    register_fonts()
    doc = revision.document
    entity = doc.legal_entity
    lines = list(revision.lines.all())
    total_gross = sum((D(ln.line_gross) for ln in lines), D("0"))
    total_net = sum((D(ln.line_net) for ln in lines), D("0"))
    total_tax = sum((D(ln.line_tax) for ln in lines), D("0"))

    def st(name, size=10, leading=15, color=INK, align=TA_LEFT, bold=False, space=0):
        return ParagraphStyle(name, fontName=FONT_BOLD if bold else FONT, fontSize=size, leading=leading,
                              textColor=color, alignment=align, spaceBefore=space, wordWrap="CJK")

    def p(text, style, bold=False):
        return Paragraph(mx(text, bold=bold), style)

    story = []
    if watermark:
        story.append(p("【草稿预览 · 未签署 · 非正式合同】", st("wm", 11, 15, colors.HexColor("#b02a2a"), TA_CENTER, bold=True), bold=True))
        story.append(Spacer(1, 1 * mm))
    story.append(p(entity.name, st("ent", 13, 18, INK, TA_CENTER, bold=True), bold=True))
    story.append(Spacer(1, 2 * mm))
    story.append(p(doc.title, st("t", 20, 28, INK, TA_CENTER, bold=True), bold=True))
    story.append(Spacer(1, 1 * mm))
    story.append(p(f"合同编号：{doc.internal_code}", st("code", 10, 14, GREY, TA_CENTER)))
    story.append(Spacer(1, 6 * mm))

    pc_l = st("pc_l", 10, 14, INK, bold=True)
    pc_v = st("pc_v", 10, 14, INK)
    party_rows = [
        [p("买方（甲方）", pc_l, bold=True), p(doc.customer.name, pc_v)],
        [p("卖方（乙方）", pc_l, bold=True), p(entity.name, pc_v)],
        [p("项目名称", pc_l, bold=True), p(doc.project.name, pc_v)],
        [p("签订地点 / 日期", pc_l, bold=True), p(f"{revision.signed_place or '　'}　/　{doc.signed_on.isoformat() if doc.signed_on else '＿＿＿＿年＿＿月＿＿日'}", pc_v)],
    ]
    pt = Table(party_rows, colWidths=[38 * mm, PAGE_W - 2 * M - 38 * mm])
    pt.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, LINE), ("BACKGROUND", (0, 0), (0, -1), BAND),
    ]))
    story.append(pt)
    story.append(Spacer(1, 6 * mm))

    story.append(p("一、产品明细", st("h", 12, 17, INK, bold=True), bold=True))
    story.append(Spacer(1, 2 * mm))
    head = ["序号", "产品名称", "型号", "规格/技术说明", "单位", "数量", "含税单价", "税率", "含税金额"]
    c_l = st("cl", 8.5, 11, INK)
    c_r = st("cr", 8.5, 11, INK, TA_RIGHT)
    c_c = st("cc", 8.5, 11, INK, TA_CENTER)
    h_l = st("hl", 8.5, 11, INK, TA_LEFT, bold=True)
    h_r = st("hr", 8.5, 11, INK, TA_RIGHT, bold=True)
    h_c = st("hc", 8.5, 11, INK, TA_CENTER, bold=True)
    head_aligns = [h_c, h_l, h_l, h_l, h_c, h_r, h_r, h_r, h_r]
    rows = [[p(h, sty, bold=True) for h, sty in zip(head, head_aligns)]]
    for i, ln in enumerate(lines, 1):
        rows.append([p(str(i), c_c), p(ln.name or "—", c_l), p(ln.model or "—", c_l), p(ln.spec or "—", c_l),
                     p(ln.unit, c_c), p(_qty(ln.qty), c_r), p(_fmt(ln.unit_price), c_r),
                     p(f"{D(ln.tax_rate) * 100:.2f}%", c_r), p(_fmt(ln.line_gross), c_r)])
    rows.append([p("", c_l), p("合计", c_l, bold=True), p("", c_l), p("", c_l), p("", c_l), p("", c_r), p("", c_r),
                 p("", c_r), p(_fmt(total_gross), c_r, bold=True)])
    widths = [10 * mm, 26 * mm, 21 * mm, 30 * mm, 11 * mm, 14 * mm, 20 * mm, 15 * mm, 25 * mm]  # 合计 172mm ≤ 版心 174mm（旧 188mm 超出，末列被页面裁切）
    tbl = Table(rows, colWidths=widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dfe6ee")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -2), 0.4, LINE), ("LINEBELOW", (0, -1), (-1, -1), 0.8, INK),
        ("BACKGROUND", (0, -1), (-1, -1), BAND),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(tbl)
    story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(
        mx("合同含税总额：") + mx(f"¥ {_fmt(total_gross)}", bold=True)
        + mx(f"（人民币大写：{rmb_upper(total_gross)}）；其中不含税金额 ¥ {_fmt(total_net)}，税额 ¥ {_fmt(total_tax)}。"),
        st("sum", 10, 15)))
    story.append(Spacer(1, 6 * mm))

    def clause(title, text):
        story.append(Paragraph(mx(title, bold=True) + "　" + mx(text or "待补充"), st("c", 10, 16)))

    story.append(p("二、交货与验收", st("h", 12, 17, INK, bold=True), bold=True))
    clause("1. 交货期：", revision.delivery_terms)
    clause("2. 交货地点：", revision.delivery_place)
    clause("3. 运输/交付方式：", revision.transport_terms)
    clause("4. 质量与技术标准：", revision.quality_terms)
    clause("5. 验收：", revision.acceptance_terms)
    clause("6. 质保期：", revision.warranty_terms)
    clause("7. 售后服务：", revision.after_sales_terms)
    story.append(Spacer(1, 4 * mm))

    story.append(p("三、付款、发票与质保金", st("h", 12, 17, INK, bold=True), bold=True))
    clause("1. 付款安排：", revision.payment_terms)
    clause("2. 质保金：", revision.retention_terms)
    clause("3. 发票：", revision.invoice_terms)
    story.append(Spacer(1, 4 * mm))

    story.append(p("四、其他条款", st("h", 12, 17, INK, bold=True), bold=True))
    clause("1. 违约责任：", (revision.breach_terms or "").replace("\n", "；"))
    clause("2. 争议解决：", (revision.dispute_terms or "").replace("\n", "；"))
    clause("3. 其他约定：", (revision.other_terms or "").replace("\n", "；"))
    story.append(Spacer(1, 6 * mm))

    story.append(p("本合同一式两份，双方各执一份，自双方签字盖章之日起生效。", st("c", 10, 15)))
    story.append(Spacer(1, 10 * mm))
    sg = st("sg", 10, 14, INK)
    sign = Table([
        [p("甲方（盖章）：", sg), p("乙方（盖章）：", sg)],
        [p("授权代表（签字）：", sg), p("授权代表（签字）：", sg)],
        [p(f"日期：{doc.signed_on.isoformat() if doc.signed_on else '＿＿＿＿年＿＿月＿＿日'}", sg), p("日期：＿＿＿＿年＿＿月＿＿日", sg)],
    ], colWidths=[(PAGE_W - 2 * M) / 2] * 2)
    sign.setStyle(TableStyle([
        ("TOPPADDING", (0, 0), (-1, -1), 12), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(sign)

    buf = io.BytesIO()

    def on_page(canvas, doc_):
        if watermark:
            _watermark(canvas, doc_)

    footer = f"{entity.short_name} · 合同模板 {revision.template_version or TEMPLATE_VERSION}"
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=M, rightMargin=M, topMargin=14 * mm, bottomMargin=16 * mm,
                            title=f"合同 {doc.internal_code}", author=entity.short_name,
                            subject=f"{'DRAFT' if watermark else 'CONTRACT'} {doc.internal_code}")
    pdf.build(story, canvasmaker=make_numbered_canvas(footer_left=footer, font=FONT), onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
