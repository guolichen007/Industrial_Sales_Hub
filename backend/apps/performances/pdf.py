"""客户案例册 PDF：只接受白名单快照。"""
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.common.pdfkit import make_numbered_canvas, mx, read_private, register_fonts

from .public import PUBLIC_FIELDS


def _photo_strip(photos, width, style):
    """已授权照片缩略图（最多 3 张一行）。按快照中的 sha256 读取并校验，内容不一致则拒绝生成。"""
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image

    from apps.common.pdfkit import sha256_bytes
    from apps.performances.models import CasePhoto

    cells = []
    for ph in photos[:3]:
        obj = CasePhoto.objects.filter(pk=ph["id"], sha256=ph["sha256"], authorized=True).first()
        if not obj:
            raise ValueError("案例照片未授权或已变化")
        data = read_private(obj.storage_key)
        if sha256_bytes(data) != ph["sha256"]:
            raise ValueError("案例照片校验失败")
        w, h = ImageReader(io.BytesIO(data)).getSize()
        k = min((width / 3 - 4 * mm) / w, 38 * mm / h)
        cells.append([Image(io.BytesIO(data), width=w * k, height=h * k), Paragraph(mx(ph.get("caption") or ""), style)])
    t = Table([[c[0] for c in cells], [c[1] for c in cells]], colWidths=[width / 3] * len(cells), hAlign="LEFT")
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 2)]))
    return t


def render_case_pdf(snap: dict) -> bytes:
    for c in snap["cases"]:
        extra = set(c) - set(PUBLIC_FIELDS)
        if extra:
            raise ValueError(f"案例快照包含非白名单字段：{extra}")
    f = register_fonts()
    F, FB = f["font"], f["bold"]
    navy, teal = colors.HexColor("#10263b"), colors.HexColor("#0b948b")
    base = ParagraphStyle("b", fontName=F, fontSize=9, leading=13.5, textColor=colors.HexColor("#25323f"))
    small = ParagraphStyle("s", parent=base, fontSize=8, leading=11, textColor=colors.HexColor("#5b6772"))
    h1 = ParagraphStyle("h1", parent=base, fontName=FB, fontSize=22, leading=28, textColor=navy)
    h2 = ParagraphStyle("h2", parent=base, fontName=FB, fontSize=11.5, leading=15, textColor=navy)
    tag = ParagraphStyle("t", parent=small, textColor=teal, fontName=FB)

    buf = io.BytesIO()
    issuer = snap.get("issuer") or ""
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm, topMargin=16 * mm, bottomMargin=20 * mm,
                            title=snap["title"], author=issuer or "Industrial Sales Hub", subject="项目案例", creator="Industrial Sales Hub", producer="Industrial Sales Hub", invariant=1)
    W = A4[0] - 34 * mm
    story = []
    band = Table([[Paragraph(f"<font color='white'>{mx(snap['title'], True)}</font>", ParagraphStyle("bt", parent=h1, textColor=colors.white))],
                  [Paragraph(f"<font color='#cfe0ea'>{mx((snap.get('subtitle') or '') + '　' + issuer)}</font>", small)]], colWidths=[W])
    band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("LEFTPADDING", (0, 0), (-1, -1), 12), ("TOPPADDING", (0, 0), (-1, 0), 14), ("BOTTOMPADDING", (0, -1), (-1, -1), 12)]))
    story += [band, Spacer(1, 6 * mm), Paragraph(mx(f"共收录 {len(snap['cases'])} 个项目案例"), small), Spacer(1, 4 * mm)]

    for i, c in enumerate(snap["cases"], 1):
        meta = "　·　".join(x for x in [str(c["year"]), c["region"], c["industry"], c["machine_type"]] if x)
        rows = [
            [Paragraph(mx(f"{i:02d}", True), ParagraphStyle("n", parent=h2, textColor=teal)), Paragraph(mx(c["title"], True), h2)],
            ["", Paragraph(mx(meta, True), tag)],
            ["", Paragraph(mx("供货产品：" + (c["product_summary"] or "—")), base)],
        ]
        if c.get("owner_display"):
            rows.append(["", Paragraph(mx("项目业主：" + c["owner_display"]), base)])
        if c.get("public_summary"):
            rows.append(["", Paragraph(mx(c["public_summary"]), small)])
        if c.get("photos"):
            rows.append(["", _photo_strip(c["photos"], W - 12 * mm, small)])
        t = Table(rows, colWidths=[12 * mm, W - 12 * mm])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEABOVE", (0, 0), (-1, 0), 0.6, colors.HexColor("#d9e3ea")), ("TOPPADDING", (0, 0), (-1, 0), 8), ("TOPPADDING", (0, 1), (-1, -1), 1.5), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        story += [KeepTogether([t]), Spacer(1, 3 * mm)]

    doc.build(story, canvasmaker=make_numbered_canvas(" · ".join(x for x in [issuer, "项目案例", "内容已经过公开字段审核"] if x), F))
    return buf.getvalue()


# ====================== RC3-G3 内部销售业绩 PDF（不是对外案例） ======================
INTERNAL_FIELDS = ("title", "year", "region", "industry", "product_summary", "machine_type", "host_maker", "owner_org", "sales_owner_name", "status_label")
INTERNAL_MARK = "公司内部资料 · 禁止外发"


def internal_row(p) -> dict:
    """内部安全版字段白名单：不含金额、合同/订单号、内部备注、公开授权状态。"""
    return {
        "title": p.title, "year": p.year, "region": p.region, "industry": p.industry, "product_summary": p.product_summary, "machine_type": p.machine_type,
        "host_maker": p.host_maker, "owner_org": p.owner_org, "sales_owner_name": p.sales_owner.name if p.sales_owner else "", "status_label": p.get_status_display(),
    }


def render_internal_performance_pdf(rows, filters_text: str, generator: str, generated_at: str, scope_title: str = "仅已确认") -> bytes:
    for r in rows:
        extra = set(r) - set(INTERNAL_FIELDS)
        if extra:
            raise ValueError(f"内部业绩 PDF 含非白名单字段：{extra}")
    from reportlab.lib.pagesizes import landscape

    f = register_fonts()
    F, FB = f["font"], f["bold"]
    base = ParagraphStyle("b", fontName=F, fontSize=8, leading=10.5)
    small = ParagraphStyle("s", parent=base, fontSize=7.5, leading=10, textColor=colors.HexColor("#5b6772"))
    head = ParagraphStyle("h", parent=base, fontName=FB, textColor=colors.white)
    h1 = ParagraphStyle("h1", parent=base, fontName=FB, fontSize=16, leading=20, textColor=colors.HexColor("#10263b"))
    buf = io.BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=14 * mm, bottomMargin=16 * mm,
                            title="内部业绩查询结果（禁止外发）", author=generator, subject="INTERNAL-内部业绩", creator="Industrial Sales Hub", producer="Industrial Sales Hub", invariant=1)
    W = page[0] - 24 * mm
    story = [Paragraph(mx(f"内部业绩查询结果（{scope_title}）", True), h1), Spacer(1, 2 * mm),
             Paragraph(mx(f"【{INTERNAL_MARK}】本文件为内部销售参考，不是对外案例；对外使用请通过“对外案例”生成经公开审批的案例册。"), ParagraphStyle("w", parent=base, textColor=colors.HexColor("#b03030"))),
             Spacer(1, 1.5 * mm), Paragraph(mx(f"筛选条件：{filters_text or '（无）'}"), small),
             Paragraph(mx(f"生成人：{generator}　生成时间：{generated_at}　共 {len(rows)} 条"), small), Spacer(1, 3 * mm)]
    hdr = ["序号", "业绩名称", "年份", "地区", "行业", "供货产品", "主机类型", "主机厂", "业主", "销售", "状态"]
    cols = [10 * mm, None, 12 * mm, 20 * mm, 20 * mm, 40 * mm, 22 * mm, 32 * mm, 32 * mm, 18 * mm, 15 * mm]
    cols[1] = W - sum(c for c in cols if c)
    data = [[Paragraph(mx(h, True), head) for h in hdr]]
    for i, r in enumerate(rows, 1):
        data.append([Paragraph(mx(str(x if x is not None else "")), base) for x in
                     [i, r["title"], r["year"], r["region"], r["industry"], r["product_summary"], r["machine_type"], r["host_maker"], r["owner_org"], r["sales_owner_name"], r["status_label"]]])
    t = Table(data, colWidths=cols, repeatRows=1)
    st = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#10263b")), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c9d1d9")), ("VALIGN", (0, 0), (-1, -1), "TOP")]
    for r in range(2, len(data), 2):
        st.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#f1f4f7")))
    t.setStyle(TableStyle(st))
    story.append(t)
    base_canvas = make_numbered_canvas(f"内部业绩 · {generator} · {generated_at} · {INTERNAL_MARK}", F)

    class Watermark(base_canvas):
        def _draw_footer(self, total):
            super()._draw_footer(total)
            from apps.common.pdfkit import draw_mixed

            w, h = self._pagesize
            self.saveState()
            self.setFillColorRGB(0.7, 0.15, 0.15, alpha=0.12)
            self.translate(w / 2, h / 2)
            self.rotate(28)
            draw_mixed(self, 0, 0, INTERNAL_MARK, F, 34, align="center")
            self.restoreState()

    doc.build(story, canvasmaker=Watermark)
    return buf.getvalue()


CUSTOMER_EXPORT_COLS = ["客户名称", "项目名称", "主机类型", "产品类型", "数量", "交付时间"]
CUSTOMER_EXPORT_FIELD_DEFS = [
    ("customer_name", "客户名称", 44),
    ("project_name", "项目名称", 52),
    ("machine_type", "主机类型", 32),
    ("supply_type", "产品类型", 32),
    ("qty", "数量", 26),
    ("delivery_date", "交付日期", 30),
]
CUSTOMER_EXPORT_ALLOWED = {k: (lbl, w) for k, lbl, w in CUSTOMER_EXPORT_FIELD_DEFS}
CUSTOMER_EXPORT_DEFAULT_COLS = ["customer_name", "project_name", "machine_type", "supply_type", "qty", "delivery_date"]


def _safe_cell(v):
    """对外文本安全：防公式注入前缀 + 去除控制字符。"""
    s = str(v if v is not None else "")
    s = "".join(ch for ch in s if ch >= " " or ch in "\r\n\t")
    if s[:1] in ("=", "+", "-", "@"):
        s = "'" + s
    return s


def render_customer_performance_pdf(rows, entity_name: str, generated_at: str, scope_note: str = "", columns=None) -> bytes:
    """R02-06 / R03-06 客户业绩表（横向 A4，序号始终自动生成 + 白名单动态列，重复表头，分页；页脚仅出具公司与页码）。"""
    from reportlab.lib.pagesizes import A4, landscape

    cols = list(columns) if columns else list(CUSTOMER_EXPORT_DEFAULT_COLS)
    for c in cols:
        if c not in CUSTOMER_EXPORT_ALLOWED:
            raise ValueError(f"不允许的输出列：{c}")

    register_fonts()
    from apps.common.pdfkit import FONT, FONT_BOLD

    W, H = landscape(A4)
    M = 14 * mm
    avail_w = W - 2 * M

    def st(name, size, leading, color=colors.HexColor("#1b1f24"), bold=False, align=0):
        return ParagraphStyle(name, fontName=FONT_BOLD if bold else FONT, fontSize=size, leading=leading, textColor=color, alignment=align, wordWrap="CJK")

    story = []
    story.append(Paragraph("工业产品供货业绩表", st("t", 18, 24, bold=True, align=1)))
    if entity_name:
        story.append(Paragraph(f"{entity_name}", st("e", 11, 16, color=colors.HexColor("#5b6470"), align=1)))
    story.append(Spacer(1, 4 * mm))
    hdr_labels = ["序号"] + [CUSTOMER_EXPORT_ALLOWED[c][0] for c in cols]
    head = [Paragraph(mx(h, True), st("h", 9.5, 13, color=colors.white)) for h in hdr_labels]
    data = [head]
    for idx, r in enumerate(rows, 1):
        cells = [Paragraph(mx(str(idx)), st("c", 9, 13, align=1))]
        for c in cols:
            val = f"{r['qty']} {r['unit']}" if c == "qty" else r.get(c, "")
            cells.append(Paragraph(mx(_safe_cell(val)), st("c", 9, 13)))
        data.append(cells)
    seq_w = 12 * mm
    raw_weights = [CUSTOMER_EXPORT_ALLOWED[c][1] for c in cols]
    total_weight = sum(raw_weights) or 1
    widths = [seq_w] + [(avail_w - seq_w) * (w / total_weight) for w in raw_weights]
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#10263b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c9d1d9")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(t)
    story.append(Spacer(1, 4 * mm))
    if scope_note:
        story.append(Paragraph(f"说明：{scope_note}", st("n", 8.5, 12, color=colors.HexColor("#5b6470"))))
    buf = io.BytesIO()
    footer = f"{entity_name or '供货业绩'} · 对外业绩资料 · {generated_at}"
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=M, rightMargin=M, topMargin=12 * mm, bottomMargin=15 * mm,
                            title="客户业绩表", author=entity_name or "")
    doc.build(story, canvasmaker=make_numbered_canvas(footer, FONT))
    return buf.getvalue()
