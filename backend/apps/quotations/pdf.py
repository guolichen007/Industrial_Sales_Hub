"""报价模板 2026.11-r4（RC3 定向整改）：依据三份真实样张的版式重做的三套固定模板。唯一输入：冻结快照 dict。

  A 双语规格表（参照电缆报价样张）：公司名抬头 + 右上 Logo；“报价单 / QUOTATION”；双栏双语业务字段
    （项目/发往/收件人/发件人/交货条款/修订版号/报价编号 | 铜价/品牌/货币/质保期/付款方式/有效期/报价日期）；
    明细列 项号Item / 产品名称Product / 规格型号Specification Model / 描述说明Description / 数量Qty. / 单位Unit /
    单价Unit Price / 总价Total Price；“总价：”；英文商务条款（Terms and conditions）+ 公司英文名与地址。
    铜/铝调价公式只作为条款文字展示，不做行情接口、不自动调价（D4）。
  B 中英抬头 + 参数子行（参照制动器报价样张）：Logo + 中文公司名 + 英文公司名；左栏 To/Sub/Email/Attn/Tel，
    右栏 Add/Web./Email/From/Tel./Date；开头语 + “币种：人民币（元）”；明细 序号/名称/规格、型号/数量/单位/单价/总价/备注，
    每项下方逐条打印“参数名: 参数值”子行（如 制动力矩）；合计：、人民币金额(大写)：、注：编号条款、此致 + 公司名。
  C 双语抬头 + 部位/点数 + 多台总计（参照润滑报价样张）：Logo，左英文名/地址/网址/邮箱，右中文名/地址/电话/传真；
    “报 价 单”；项目/报价单号、To/致、Tel/座机、Mobile/移动、Attn/联系人 | From/自、Tel、Mobile、Email；
    明细 序号/名称/润滑部位/单位/数量/单价/总价/备注（同名连续行合并显示名称）；合计：、“N台××总计：”、
    人民币金额(大写)：、注：编号条款；右下公司名 + 日期。

共同规则
- 金额全部来自后端 Decimal 计算（apps.common.money），模板只格式化，不做任何计算；“总计 = 合计 × 整单台数”在服务层计算后写入快照。
- 金额单行适配（F-1）：明细单价/总价、合计区、整单台数总计等金额一律单行完整显示，绝不折行、截断或省略。
  数字宽度用与渲染完全相同的嵌入字体按字号线性测量（reportlab stringWidth 与字号成正比）：先按可用宽度求所需字号，
  在 [6.0pt, 基准字号] 之间确定性缩放；明细金额列宽固定故仅缩放字号，合计区在需要时先加宽金额列（至多占 62% 页宽）
  再缩放字号。若最小可读字号 6.0pt 仍放不下，则**拒绝生成正式报价**（AmountTooWide），绝不产出不可读 PDF。
  正常金额（可单行放下）字号与列宽均与 r3 完全一致，版式不退化。
- 模板版本号写入页脚与签收门禁：本版（r4）修订单行适配后正式渲染结果变化，故提升版本号；旧版签收不授权新版本，需负责人重新签收。
- 未签收（模板 + 模板版本 + 主体关键配置未经负责人签收）时只能生成“试用报价”：每页斜向水印“试用 · 模板未签收 · 非正式报价”、
  标题前缀【试用】、页脚注明，且元数据 Subject 标记 TRIAL —— 不可能被误认为正式报价。
- 历史 PDF 永远返回存档原字节；RC1（2026.11-r2）快照由 pdf_r2 渲染，本模块不改变其输出。
"""
import io

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.common import pdfkit
from apps.common.money import D, rmb_upper
from apps.common.pdfkit import draw_mixed, make_numbered_canvas, mx, register_fonts, wrap_mixed_text

from .templates_spec import (
    DEFAULT_INTRO_B,
    assemble_terms_a,
    assemble_terms_bc,
    assemble_terms_for_template,
    c_part_location,
    sanitize_footer_note,
)

TEMPLATE_VERSION = "2026.12-r12"  # R12：CJK 局部合成粗体（2 Tr）+ C 模板表格分级外框（0.75pt/1.75pt），沿用 A=宋体 / B=黑体 / C=楷体 独立并发安全字体 Profile
TRIAL_MARK = "试用 · 模板未签收 · 非正式报价"
DRAFT_MARK = "草稿预览 · 非正式报价"
CHANGE_PREVIEW_MARK = "模板变更审批预览 · 非正式报价"
SAMPLE_MARK = "非正式验收样张 · 仅供核对"

INK = colors.HexColor("#1b1f24")
GREY = colors.HexColor("#5b6470")
LINE = colors.HexColor("#9aa3ad")
BLUE_A = colors.HexColor("#2f6db5")      # 样张 A：公司名蓝色
BAND_A = colors.HexColor("#dfe9f5")      # 样张 A：明细隔行底色
BLUE_B = colors.HexColor("#3f6fd8")      # 样张 B：公司名/网址蓝色
BLUE_C = colors.HexColor("#1e6fd0")      # 样张 C：抬头分隔线

THEME_PALETTES = {
    "blue": {"a": BLUE_A, "band_a": BAND_A, "head_a": colors.HexColor("#e8f1fb"), "b": BLUE_B, "c": BLUE_C},
    "navy": {"a": colors.HexColor("#1b365d"), "band_a": colors.HexColor("#dde4ee"), "head_a": colors.HexColor("#e6ecf4"), "b": colors.HexColor("#1b365d"), "c": colors.HexColor("#1b365d")},
    "teal": {"a": colors.HexColor("#0f6e6e"), "band_a": colors.HexColor("#d9efef"), "head_a": colors.HexColor("#e4f5f5"), "b": colors.HexColor("#0f6e6e"), "c": colors.HexColor("#0f6e6e")},
    "slate": {"a": colors.HexColor("#334155"), "band_a": colors.HexColor("#e2e8f0"), "head_a": colors.HexColor("#edf2f7"), "b": colors.HexColor("#334155"), "c": colors.HexColor("#334155")},
}


def money_fmt(v, places=2):
    return f"{D(v):,.{places}f}"


def plain(v):
    """样张 B/C 的“常规”数字格式：整数不带小数与千分位，非整数两位小数。"""
    d = D(v)
    return f"{d:.0f}" if d == d.to_integral() else f"{d:.2f}"


def qty_fmt(v):
    d = D(v).normalize()
    return format(d, "f")


# ============================================================ 金额单行适配（F-1）
_AMOUNT_FLOOR_PT = 6.0      # 金额最小可读字号：低于此值不再缩小，改为拒绝生成
_AMOUNT_SAFETY_PT = 1.0     # 测量安全余量，抵消内边距/取整误差，确保真正单行


class AmountTooWide(ValueError):
    """金额在最小可读字号下仍无法单行排入列宽：明确阻断，拒绝生成不可读的正式 PDF。"""


def _amount_font(bold, profile=None):
    """金额实际渲染所用字体（ASCII 数字/逗号/点为拉丁字体，见 pdfkit.mx 的混排）。"""
    info = pdfkit.register_fonts(profile)
    if info.get("latin"):
        return info["latin_bold"] if bold else info["latin"]
    return info["bold"] if bold else info["font"]


def _amount_width(text, size, bold, profile=None):
    return pdfmetrics.stringWidth(str(text), _amount_font(bold, profile=profile), size)


def _fit_font_size(strings, avail_pt, base_pt, bold, floor=_AMOUNT_FLOOR_PT, profile=None):
    """单行适配：返回 <= base_pt 的最大字号，使每个字符串都能在一行内放下。

    reportlab 的 stringWidth 与字号严格线性相关，故所需字号可精确求解（确定性、可复算、跨主机一致，
    字体为仓库内置固定版本）。所需字号低于下限 floor 时抛 AmountTooWide，绝不输出不可读 PDF。
    """
    widest = max((_amount_width(s, base_pt, bold, profile=profile) for s in strings), default=0.0)
    if widest <= avail_pt:
        return base_pt
    need = base_pt * avail_pt / widest
    need = int(need * 100) / 100.0  # 向下取到 0.01pt，避免向上舍入后仍溢出
    if need < floor:
        widest_s = max((str(s) for s in strings), key=lambda x: _amount_width(x, base_pt, bold, profile=profile))
        raise AmountTooWide(
            f"金额“{widest_s}”在最小可读字号 {floor}pt 下仍超宽（需 {need:.2f}pt，列可用 {avail_pt:.1f}pt）："
            "为避免生成折行/裁切而不可读的报价单，已拒绝正式生成，请改用更宽的列、拆分报价单或缩短金额位数。")
    return need


def _fit_para(ctx, text, avail_pt, base_style):
    """把一个金额字符串排入给定可用宽度：能单行放下时按基准字号（输出与 r3 完全一致），否则缩放字号。"""
    bold = base_style.fontName == ctx.FB
    size = _fit_font_size([text], avail_pt - _AMOUNT_SAFETY_PT, base_style.fontSize, bold, profile=ctx.font_profile_key)
    if abs(size - base_style.fontSize) < 1e-9:
        return ctx.p(text, base_style)
    st = ParagraphStyle(f"{base_style.name}-fit", parent=base_style, fontSize=size, leading=size + 2.6)
    return Paragraph(ctx.mx(text, bold=bold), st)


def _layout_amount_cols(W, cols, flex_idx, pad, amount_cols, base, profile=None):
    """明细表金额列单行适配：把金额列加宽到能放下其最大值，宽度从可伸缩的“描述/部位”列借用。

    - 正常金额：所需宽度不超过原列宽 → 列宽不变（正常版式完全不退化，与 r3 一致）。
    - 大额金额：从描述列借宽，金额字号仍为基准字号（可读性最好）。
    - 描述列被压到下限仍不够：只加宽能加的部分，余下由 _fit_para 缩字号（下限 6pt），再不够则阻断。
    amount_cols: {列序号: [该列将渲染的金额字符串...]}；返回 (调整后的列宽列表, {列序号: 该列加宽后宽度pt})。
    """
    fixed = sum(c for i, c in enumerate(cols) if i != flex_idx and c is not None)
    flex_base = W - fixed
    min_flex = 18 * mm   # 描述/部位列的最小可用宽度
    widths = list(cols)
    extra = {}
    for i, strs in amount_cols.items():
        need = max((_amount_width(s, base, False, profile=profile) for s in strs), default=0.0) + pad + 2
        extra[i] = max(0.0, need - widths[i])
    total_extra = sum(extra.values())
    flex_avail = max(0.0, flex_base - min_flex)
    final = {}
    if total_extra <= flex_avail + 1e-9:
        for i in amount_cols:
            widths[i] += extra[i]
            final[i] = widths[i]
        widths[flex_idx] = flex_base - total_extra
    else:
        left = flex_avail
        for i in sorted(amount_cols, key=lambda k: (-extra[k], k)):
            give = min(extra[i], left)
            left -= give
            widths[i] += give
            final[i] = widths[i]
        widths[flex_idx] = flex_base - sum(widths[i] - cols[i] for i in amount_cols)
    return widths, final


class _Ctx:
    def __init__(self, snap):
        self.snap = snap
        self.ent = snap["legal_entity"]
        tk = snap.get("template_key") if snap.get("template_key") in ("A", "B", "C") else "A"
        self.font_profile_key = tk
        f = register_fonts(self.font_profile_key)
        self.font_info = f
        self.F, self.FB = f["font"], f["bold"]
        self.trial = bool(snap.get("trial"))
        self.watermark = snap.get("watermark") or ("TRIAL" if self.trial else None)
        lc = snap.get("layout_config") or (self.ent.get("layout_config") if isinstance(self.ent, dict) else None) or {}
        theme_key = lc.get("theme") if lc.get("theme") in THEME_PALETTES else "blue"
        self.palette = THEME_PALETTES[theme_key]
        self.compact = lc.get("density") == "compact"
        self.title_align = TA_LEFT if lc.get("title_align") == "left" else TA_CENTER
        self.show_logo = lc.get("show_logo", True) is not False
        self.show_c_description = lc.get("show_c_description", False) is True
        self.font_profile = lc.get("font_profile") if lc.get("font_profile") in ("default", "classic", "modern") else "default"
        self.heading_scale = {"compact": 0.90, "normal": 1.0, "large": 1.12}.get(lc.get("heading_scale"), 1.0)
        self.logo_position = lc.get("logo_position") if lc.get("logo_position") in ("left", "right") else None
        self.logo_scale = {"sm": 0.78, "md": 1.0, "lg": 1.22}.get(lc.get("logo_size"), 1.0)
        self.amount_format = lc.get("amount_format") if lc.get("amount_format") in ("decimal2", "compact") else None
        self.product_column_label = lc.get("product_column_label") if isinstance(lc.get("product_column_label"), str) and lc.get("product_column_label") else None
        lead_delta = (-1.2 if self.compact else 0.0) + (0.8 if self.font_profile == "classic" else (-0.2 if self.font_profile == "modern" else 0.0))
        size_delta = 0.25 if self.font_profile == "modern" else (0.15 if self.font_profile == "classic" else 0.0)
        s = lambda name, **kw: ParagraphStyle(name, **{"fontName": self.F, "fontSize": 8.6 + size_delta, "leading": 11.6 + lead_delta, "textColor": INK, **kw})
        self.base = s("base")
        self.small = s("small", fontSize=7.8 + size_delta, leading=10.4 + lead_delta, textColor=GREY)
        self.cell = s("cell", fontSize=8.4 + size_delta, leading=11 + lead_delta)
        self.cell_c = s("cellc", fontSize=8.4 + size_delta, leading=11 + lead_delta, alignment=TA_CENTER)
        self.cell_r = s("cellr", fontSize=8.4 + size_delta, leading=11 + lead_delta, alignment=TA_RIGHT)
        self.head = s("head", fontSize=8.2 + size_delta, leading=10.4 + lead_delta, alignment=TA_CENTER, fontName=self.FB)
        self.bold_r = s("boldr", fontSize=9 + size_delta, leading=12 + lead_delta, alignment=TA_RIGHT, fontName=self.FB)
        self.bold = s("bold", fontSize=9 + size_delta, leading=12 + lead_delta, fontName=self.FB)

    def fmt_amount(self, v, default_compact=False):
        use_compact = (self.amount_format == "compact") if self.amount_format else default_compact
        return plain(v) if use_compact else money_fmt(v)

    def mx(self, text, bold=False, prewrapped=False):
        return mx(text, bold=bold, prewrapped=prewrapped, profile=self.font_profile_key)

    def p(self, text, style=None, bold=False):
        style = style or self.base
        return Paragraph(self.mx(text, bold=bold or style.fontName == self.FB), style)

    def p_fit(self, text, avail_pt, style=None, bold=False):
        """基于实际混排字体宽度与可用列宽预折行，保护技术表达完整且避免超长型号裁切。"""
        style = style or self.base
        is_bold = bold or style.fontName == self.FB
        wrapped = wrap_mixed_text("" if text is None else str(text), avail_pt, style.fontName, style.fontSize, bold=is_bold, profile=self.font_profile_key)
        return Paragraph(self.mx(wrapped, bold=is_bold, prewrapped=True), style)

    def fit_chunks(self, text, avail_pt, style=None, max_lines_per_chunk=8, bold=False):
        """先按真实列宽用 wrap_mixed_text 确定性折行（保护全部技术表达不拆裂），再按行边界分块为多个 Paragraph。
        绝不在 token 中间切块，确保既不拆裂技术单位、又可在 ReportLab 表格中安全跨页拆分。"""
        style = style or self.small
        is_bold = bold or style.fontName == self.FB
        wrapped = wrap_mixed_text("" if text is None else str(text), avail_pt, style.fontName, style.fontSize, bold=is_bold, profile=self.font_profile_key)
        lines = wrapped.splitlines() or [""]
        out = []
        for idx in range(0, len(lines), max_lines_per_chunk):
            chunk_txt = "\n".join(lines[idx : idx + max_lines_per_chunk])
            out.append(Paragraph(self.mx(chunk_txt, bold=is_bold, prewrapped=True), style))
        return out

    @staticmethod
    def para_height(para, avail_pt):
        _, h = para.wrap(max(avail_pt, 10.0), 100000)
        return h

    def logo(self, max_w, max_h):
        if not self.show_logo:
            return None
        key, sha = self.ent.get("logo_key"), self.ent.get("logo_sha256")
        if not key:
            return None
        from apps.common.pdfkit import read_private, sha256_bytes

        data = read_private(key)
        if sha256_bytes(data) != sha:
            raise ValueError("Logo 文件校验失败（哈希不一致）")
        ir = ImageReader(io.BytesIO(data))
        w, h = ir.getSize()
        mw, mh = max_w * self.logo_scale, max_h * self.logo_scale
        k = min(mw / w, mh / h)
        return Image(io.BytesIO(data), width=w * k, height=h * k)

    def stamp_overlay(self, x_offset=0, y_offset=0, max_size=36 * mm):
        """正式非试用报价自动在落款处叠加透明公章（试用报价严禁盖章）。"""
        if self.trial:
            return None
        key, sha = self.ent.get("stamp_key"), self.ent.get("stamp_sha256")
        if not key:
            return None
        from reportlab.platypus import Flowable
        from apps.common.pdfkit import read_private, sha256_bytes

        try:
            data = read_private(key)
        except FileNotFoundError:
            return None
        if sha and sha256_bytes(data) != sha:
            return None
        ir = ImageReader(io.BytesIO(data))
        w, h = ir.getSize()
        scale = min(max_size / w, max_size / h)
        dw, dh = w * scale, h * scale

        class _StampOverlay(Flowable):
            def __init__(self):
                super().__init__()
                self.width = 0
                self.height = 0

            def draw(self):
                self.canv.saveState()
                self.canv.drawImage(ir, x_offset, y_offset, width=dw, height=dh, mask="auto")
                self.canv.restoreState()

        return _StampOverlay()


def _title(ctx, zh, en=None, size=17):
    t = ("【试用】" if ctx.trial else "") + zh
    sz = round(size * ctx.heading_scale, 2)
    st = ParagraphStyle("t", fontName=ctx.FB, fontSize=sz, leading=sz + 4, alignment=ctx.title_align, textColor=INK)
    out = [Paragraph(ctx.mx(t, bold=True), st)]
    if en:
        out.append(Paragraph(ctx.mx(en, bold=True), ParagraphStyle("te", fontName=ctx.FB, fontSize=max(9.0, sz - 4), leading=sz, alignment=ctx.title_align, textColor=INK)))
    return out


def _reference_line(ctx, include_copper):
    """参考价（铜价/汇率/有效期/说明）：仅手工录入并印刷，不参与任何自动调价（D4）。"""
    ref = ctx.snap.get("reference") or {}
    parts = [f"参考铜价：{ref['copper']}" if include_copper and ref.get("copper") else "", f"参考汇率/Exchange rate：{ref['fx']}" if ref.get("fx") else "",
             f"参考值有效期至：{ref['valid_until']}" if ref.get("valid_until") else "", ref.get("note") or ""]
    parts = [x for x in parts if x]
    if not parts:
        return []
    return [Paragraph(ctx.mx("；".join(parts) + "。上述参考值仅作报价依据说明，价格以本报价单所列为准。"), ctx.small), Spacer(1, 2 * mm)]


def _terms(snap, header_has_commercial=False, template_key=None):
    """R10 公司模板专用条款组装器：
    - A：完整英文自由条款（General / Exchange rate / Metal Price）；
    - B / C：固定公司条款与本次报价动态交货/付款/有效期/质保字段实时组合，杜绝改了字段条款仍残留旧值。"""
    tk = template_key or snap.get("template_key") or ("A" if header_has_commercial else "B")
    return assemble_terms_for_template(snap, tk)


def _contact(snap):
    rc = snap.get("recipient_contact") or {}
    return rc


def _sender(snap):
    s = snap.get("sender") or {}
    return s.get("name") or snap.get("prepared_by") or "", s.get("phone") or "", s.get("mobile") or "", s.get("email") or ""


# ============================================================ 模板 A（双语技术规格表风格）
def _build_a(ctx, W):
    snap, ent = ctx.snap, ctx.ent
    story = []
    name_sz = round(15.5 * ctx.heading_scale, 2)
    logo_left = ctx.logo_position == "left"
    name_st = ParagraphStyle("na", fontName=ctx.FB, fontSize=name_sz, leading=name_sz + 4.5, textColor=ctx.palette["a"], alignment=TA_RIGHT if logo_left else TA_LEFT)
    logo = ctx.logo(40 * mm, 16 * mm)
    if logo_left:
        head = Table([[logo or "", Paragraph(ctx.mx(ent["name"], bold=True), name_st)]], colWidths=[45 * mm, W - 45 * mm])
        head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (0, 0), "LEFT"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    else:
        head = Table([[Paragraph(ctx.mx(ent["name"], bold=True), name_st), logo or ""]], colWidths=[W - 45 * mm, 45 * mm])
        head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [head, Spacer(1, 5 * mm)] + _title(ctx, ent.get("quote_title") or "报价单", "QUOTATION", size=18) + [Spacer(1, 3 * mm)]
    ref = snap.get("reference") or {}
    rc = _contact(snap)
    sname, sphone, smobile, _semail = _sender(snap)
    lab = ParagraphStyle("la", parent=ctx.cell, textColor=INK)
    rows = [
        ("项目名称/Project Name:", snap["project"]["name"], "铜价(人民币/吨)/Cu(CNY/Ton)：", ref.get("copper") or "—"),
        ("发往/To：", snap["recipient"]["name"], "产品品牌/Product Brand：", snap.get("brand_summary") or "—"),
        ("收件人/Attn：", " ".join(x for x in [rc.get("name"), rc.get("position")] if x) or "—", "货币/Currency：", ent.get("currency_label") or "人民币 CNY"),
        ("发件人/Sender：", "  ".join(x for x in [sname, smobile or sphone] if x) or "—", "质保期/WP：", snap.get("warranty") or "—"),
        ("交货条款/Delivery Terms：", snap.get("delivery_terms") or "—", "付款方式/Payment Terms：", snap.get("payment_terms") or "—"),
        ("修订版号/Revision No.：", f"Rev {snap['version']}.0", "报价有效期/Offer Validity Days：", f"{snap['valid_days']} 天"),
        ("报价编号/Quotation No.：", snap["code"], "报价日期/Date Of Offer：", snap["quote_date"]),
    ]
    data = [[ctx.p(a, lab), ctx.p(b, ctx.cell), ctx.p(c, lab), ctx.p(d, ctx.cell)] for a, b, c, d in rows]
    it = Table(data, colWidths=[W * 0.24, W * 0.26, W * 0.30, W * 0.20])
    it.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.8, ctx.palette["a"]), ("LINEBELOW", (0, -1), (-1, -1), 0.8, ctx.palette["a"]),
                            ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.HexColor("#d5dbe2")),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 1.4 if ctx.compact else 2.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.4 if ctx.compact else 2.2), ("LEFTPADDING", (0, 0), (-1, -1), 1)]))
    story += [it, Spacer(1, 2 * mm)] + _reference_line(ctx, include_copper=False) + [Spacer(1, 2 * mm)]
    hdr = ["项号\nItem", "产品名称\nProduct", "规格型号\nSpecification  Model", "描述说明\nDescription", "数量\nQty.", "单位\nUnit",
           "单价\nUnit Price", "总价\nTotal Price"]
    cols = [11 * mm, 30 * mm, 33 * mm, None, 16 * mm, 12 * mm, 22 * mm, 26 * mm]
    _unit_strs = [ctx.fmt_amount(ln["unit_price"], default_compact=False) for ln in snap["lines"]]
    _amt_strs = [ctx.fmt_amount(ln["amount"], default_compact=False) for ln in snap["lines"]]
    cols, _aw = _layout_amount_cols(W, cols, 3, 4, {6: _unit_strs, 7: _amt_strs}, ctx.cell_r.fontSize, profile=ctx.font_profile_key)  # 单价/总价列 2+2 内边距
    _eff_a = [c if c is not None else (W - sum(x for x in cols if x is not None)) for c in cols]
    span_w_a = sum(_eff_a[1:]) - 4
    rows = [[ctx.p(h, ctx.head) for h in hdr]]
    main_row_indices = []
    span_rows_a = []
    for i, ln in enumerate(snap["lines"], 1):
        desc = ln.get("description") or ""
        params = "；".join(f"{p['label']}：{p['value']}{p.get('unit') or ''}" for p in ln.get("params_shown", []))
        desc = "；".join(x for x in [desc, params, ln.get("note") or ""] if x)
        desc_para = ctx.p_fit(desc or "—", _eff_a[3] - 4, ctx.cell_c)
        # 依据真实列宽下的 Paragraph 实际高度判断短/长描述：短描述保持正常紧凑表格，长描述使用跨列技术说明行充分利用宽度
        use_span_desc = bool(desc) and ctx.para_height(desc_para, _eff_a[3] - 4) > 38.0
        main_r = len(rows)
        main_row_indices.append(main_r)
        rows.append([ctx.p(i, ctx.cell_c), ctx.p_fit(ln["name"], _eff_a[1] - 4, ctx.cell_c), ctx.p_fit(ln["model"], _eff_a[2] - 4, ctx.cell_c),
                     ctx.p("详见下方技术说明", ctx.small) if use_span_desc else desc_para,
                     ctx.p(ln["qty_total"], ctx.cell_c), ctx.p(ln["unit"], ctx.cell_c),
                     _fit_para(ctx, ctx.fmt_amount(ln["unit_price"], default_compact=False), _aw[6] - 4, ctx.cell_r),   # 单价列（可加宽）
                     _fit_para(ctx, ctx.fmt_amount(ln["amount"], default_compact=False), _aw[7] - 4, ctx.cell_r)])        # 总价列（可加宽）
        if use_span_desc:
            chunks = ctx.fit_chunks(desc, span_w_a, ctx.small, max_lines_per_chunk=8)
            for c_idx, ch_p in enumerate(chunks):
                sr = len(rows)
                lbl = f"[项{i}]" if c_idx == 0 else f"[项{i}续]"
                rows.append([ctx.p(lbl, ParagraphStyle("albl", parent=ctx.small, alignment=TA_CENTER)), ch_p, "", "", "", "", "", ""])
                span_rows_a.append(sr)
    lt = Table(rows, colWidths=cols, repeatRows=1)
    pad_a = 1.6 if ctx.compact else 2.8
    st = [("BACKGROUND", (0, 0), (-1, 0), ctx.palette["head_a"]), ("GRID", (0, 0), (-1, -1), 0.5, INK), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), pad_a), ("BOTTOMPADDING", (0, 0), (-1, -1), pad_a),
          ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]
    for idx_m, r in enumerate(main_row_indices):
        if idx_m % 2 == 0:
            st.append(("BACKGROUND", (0, r), (-1, r), ctx.palette["band_a"]))
    for sr in span_rows_a:
        st.append(("SPAN", (1, sr), (7, sr)))
        st.append(("VALIGN", (0, sr), (-1, sr), "TOP"))
        st.append(("BACKGROUND", (0, sr), (-1, sr), colors.HexColor("#fafbfd")))
    lt.setStyle(TableStyle(st))
    story.append(lt)
    t = snap["totals"]
    story += _totals_block(ctx, W, items=[("总价：", ctx.fmt_amount(t["gross"], default_compact=False))], show_upper=False)
    # 英文商务条款（三段英文 General / Exchange rate / Metal Price + 公司英文名与地址落款）
    tst = ParagraphStyle("tc", parent=ctx.base, fontSize=8.4, leading=11.4)
    tst_link = ParagraphStyle("tcl", parent=tst, textColor=ctx.palette["a"])
    terms_lines = assemble_terms_a(snap)
    term_paras = []
    for line in terms_lines:
        st_l = tst_link if line.lower().startswith(("http://", "https://")) else tst
        term_paras.append(Paragraph(ctx.mx(line), st_l))
    if snap.get("remark"):
        term_paras.append(Paragraph(ctx.mx("Remark / 备注：" + snap["remark"]), tst))
    tail_paras = [Paragraph(ctx.mx(x), tst) for x in [ent.get("name_en"), (("Address: " + ent["address_en"]) if ent.get("address_en") else "")] if x]
    block = [Spacer(1, 4 * mm), ctx.p("Terms and conditions:", ctx.bold)] + term_paras
    if tail_paras:
        block += [Spacer(1, 3 * mm)] + tail_paras
    stamp = ctx.stamp_overlay(x_offset=W - 44 * mm, y_offset=-4 * mm, max_size=36 * mm)
    if stamp:
        block.append(stamp)
    if len(block) <= 18:
        story.append(KeepTogether(block))
    else:
        story += block[:-3] + [KeepTogether(block[-3:])]
    return story


# ============================================================ 模板 B（经典商务函风格）
def _build_b(ctx, W):
    snap, ent = ctx.snap, ctx.ent
    story = []
    logo = ctx.logo(42 * mm, 17 * mm)
    logo_right = ctx.logo_position == "right"
    nm_sz = round(14.5 * ctx.heading_scale, 2)
    en_sz = round(9.0 * ctx.heading_scale, 2)
    nm_align = TA_LEFT if logo_right else TA_RIGHT
    nm = ParagraphStyle("nb", fontName=ctx.FB, fontSize=nm_sz, leading=nm_sz + 4.0, textColor=ctx.palette["b"], alignment=nm_align)
    en = ParagraphStyle("eb", fontName=ctx.FB, fontSize=en_sz, leading=en_sz + 2.5, textColor=ctx.palette["b"], alignment=nm_align)
    text_block = [Paragraph(ctx.mx(ent["name"], bold=True), nm)]
    if ent.get("name_en"):
        text_block.append(Paragraph(ctx.mx(ent["name_en"], bold=True), en))
    if logo_right:
        head = Table([[text_block, logo or ""]], colWidths=[W * 0.58, W * 0.42])
        head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("LINEBELOW", (0, 0), (-1, 0), 1.4, ctx.palette["b"]), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    else:
        head = Table([[logo or "", text_block]], colWidths=[W * 0.42, W * 0.58])
        head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LINEBELOW", (0, 0), (-1, 0), 1.4, ctx.palette["b"]), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story.append(head)
    if ctx.trial:
        story += [Spacer(1, 1 * mm)] + _title(ctx, ent.get("quote_title") or "报价单", size=12)
    rc = _contact(snap)
    sname, sphone, smobile, semail = _sender(snap)
    lab = ParagraphStyle("lb", parent=ctx.cell, textColor=INK)
    link = ParagraphStyle("lk", parent=ctx.cell, textColor=ctx.palette["b"])
    left = [("To:", snap["recipient"]["name"]), ("Sub:", snap["project"]["name"]), ("Email:", rc.get("email") or ""), ("Attn:", " ".join(x for x in [rc.get("name"), rc.get("position")] if x)), ("Tel:", rc.get("mobile") or rc.get("phone") or "")]
    rightc = [("Add:", ent.get("address") or ""), ("Web.:", ent.get("website") or ""), ("Email:", ent.get("email") or semail), ("From:", sname), ("Tel.:", smobile or sphone or ent.get("phone") or ""), ("Date:", snap["quote_date"])]
    n = max(len(left), len(rightc))
    left += [("", "")] * (n - len(left))
    data = [[ctx.p(a, lab), ctx.p(b, ctx.cell), ctx.p(c, lab if c != "Web.:" else link), ctx.p(d, ctx.cell)] for (a, b), (c, d) in zip(left, rightc)]
    it = Table(data, colWidths=[13 * mm, W * 0.5 - 13 * mm, 13 * mm, W * 0.5 - 13 * mm])
    it.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [Spacer(1, 1.5 * mm), it, Spacer(1, 4 * mm)]
    intro = Table([[ctx.p(ent.get("intro_text") or DEFAULT_INTRO_B), ctx.p(f"币种：{ent.get('currency_label') or '人民币（元）'}", ctx.cell_r)]], colWidths=[W * 0.7, W * 0.3])
    intro.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [intro, Spacer(1, 2 * mm)]
    hdr = ["序号", "名称", "规格、型号", "数量", "单位", "单价", "总价", "备注"]
    cols = [12 * mm, 30 * mm, None, 15 * mm, 13 * mm, 24 * mm, 27 * mm, 22 * mm]
    _unit_strs = [ctx.fmt_amount(ln["unit_price"], default_compact=True) for ln in snap["lines"]]
    _amt_strs = [ctx.fmt_amount(ln["amount"], default_compact=True) for ln in snap["lines"]]
    cols, _aw = _layout_amount_cols(W, cols, 2, 4, {5: _unit_strs, 6: _amt_strs}, ctx.cell_r.fontSize, profile=ctx.font_profile_key)  # 单价/总价列 2+2 内边距
    _eff_b = [c if c is not None else (W - sum(x for x in cols if x is not None)) for c in cols]
    span_w_b = sum(_eff_b[2:]) - 4
    rows = [[ctx.p(h, ParagraphStyle("hb", parent=ctx.head, fontSize=8.4)) for h in hdr]]
    item_groups = []
    span_rows_b_raw = []
    sa_style = ParagraphStyle("sa", parent=ctx.small, alignment=TA_RIGHT)
    for i, ln in enumerate(snap["lines"], 1):
        start_r = len(rows)
        rows.append([ctx.p(i, ctx.cell_c), ctx.p_fit(ln["name"], _eff_b[1] - 4, ctx.cell_c), ctx.p_fit(ln["model"], _eff_b[2] - 4, ctx.cell), ctx.p(ln["qty_total"], ctx.cell_c), ctx.p(ln["unit"], ctx.cell_c),
                     _fit_para(ctx, ctx.fmt_amount(ln["unit_price"], default_compact=True), _aw[5] - 4, ctx.cell_r),   # 单价列（可加宽）
                     _fit_para(ctx, ctx.fmt_amount(ln["amount"], default_compact=True), _aw[6] - 4, ctx.cell_r),        # 总价列（可加宽）
                     ctx.p_fit(ln.get("note") or "", _eff_b[7] - 4, ctx.cell_c)])
        sub_entries = []  # (label, para, use_span)
        for p in ln.get("params_shown", []):
            val_txt = f"{p['value']}{p.get('unit') or ''}"
            p_narrow = ctx.p_fit(val_txt, _eff_b[2] - 4, ctx.small)
            if ctx.para_height(p_narrow, _eff_b[2] - 4) > 24.0:
                sub_entries.append((f"{p['label']}:", ctx.p_fit(val_txt, span_w_b, ctx.small), True))
            else:
                sub_entries.append((f"{p['label']}:", p_narrow, False))
        if ln.get("description"):
            d_txt = ln["description"]
            d_narrow = ctx.p_fit(d_txt, _eff_b[2] - 4, ctx.small)
            if ctx.para_height(d_narrow, _eff_b[2] - 4) > 26.0:
                # 长说明使用跨列 2..7 宽度折行并按行边界分块，既充分利用宽度又绝不拆裂技术单位
                for d_idx, ch_p in enumerate(ctx.fit_chunks(d_txt, span_w_b, ctx.small, max_lines_per_chunk=8)):
                    sub_entries.append(("说明:" if d_idx == 0 else "说明(续):", ch_p, True))
            else:
                sub_entries.append(("说明:", d_narrow, False))
        est_sub_h = sum(ctx.para_height(p_obj, span_w_b if use_sp else (_eff_b[2] - 4)) + 4 for _, p_obj, use_sp in sub_entries)
        is_long_item = len(sub_entries) > 5 or est_sub_h > 110.0
        for s_idx, (a, p_obj, use_sp) in enumerate(sub_entries):
            label_a = f"[项{i}] {a}" if (is_long_item and s_idx > 0) else a
            sr = len(rows)
            rows.append(["", ctx.p_fit(label_a, _eff_b[1] - 4, sa_style), p_obj, "", "", "", "", ""])
            if use_sp:
                span_rows_b_raw.append(sr)
        end_r = len(rows) - 1
        item_groups.append((start_r, end_r, is_long_item))
        rows.append(None)  # 项目分隔线占位
    final, seps, nosplits, span_rows_b = [], [], [], []
    row_map = {}
    for idx_r, row in enumerate(rows):
        if row is None:
            seps.append(len(final) - 1)
            continue
        row_map[idx_r] = len(final)
        final.append(row)
    for raw_sr in span_rows_b_raw:
        span_rows_b.append(row_map[raw_sr])
    for start_r, end_r, is_long_item in item_groups:
        if end_r > start_r:
            if not is_long_item:
                nosplits.append((row_map[start_r], row_map[end_r]))
            else:
                # 超长说明可跨页拆分：仅将主行与首条说明保持同页，避免孤立主行或 LayoutError
                nosplits.append((row_map[start_r], row_map[start_r + 1]))
    lt = Table(final, colWidths=cols, repeatRows=1)
    pad_b = 1.4 if ctx.compact else 2.4
    st = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f5f7")), ("LINEABOVE", (0, 0), (-1, 0), 0.9, INK), ("LINEBELOW", (0, 0), (-1, 0), 0.9, INK), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
          ("TOPPADDING", (0, 0), (-1, -1), pad_b), ("BOTTOMPADDING", (0, 0), (-1, -1), pad_b), ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]
    for s_ in seps:
        st.append(("LINEBELOW", (0, s_), (-1, s_), 0.5, INK))
    for sr in span_rows_b:
        st.append(("SPAN", (2, sr), (7, sr)))
        st.append(("VALIGN", (0, sr), (-1, sr), "TOP"))
    for ns_a, ns_b in nosplits:
        st.append(("NOSPLIT", (0, ns_a), (-1, ns_b)))
    lt.setStyle(TableStyle(st))
    story.append(lt)
    t = snap["totals"]
    totals_flow = _totals_block(ctx, W, items=[("合计：", ctx.fmt_amount(t["gross"], default_compact=True))], show_upper=True, upper_left=True)
    notes_flow = _note_block(ctx, W, template_key="B")
    sign_block = [Spacer(1, 6 * mm), ctx.p("此致"), Spacer(1, 4 * mm), Paragraph(ctx.mx(ent["name"]), ParagraphStyle("sg", parent=ctx.base, leftIndent=12 * mm))]
    stamp = ctx.stamp_overlay(x_offset=22 * mm, y_offset=-8 * mm, max_size=36 * mm)
    if stamp:
        sign_block.append(stamp)
    if notes_flow and len(assemble_terms_bc(snap, "B")) <= 8:
        story += totals_flow + [KeepTogether(notes_flow + sign_block)]
    elif len(notes_flow) >= 2:
        story += totals_flow + notes_flow[:-2] + [KeepTogether(notes_flow[-2:] + sign_block)]
    else:
        story += totals_flow + notes_flow + [KeepTogether(sign_block)]
    return story


# ============================================================ 模板 C（工程系统总成风格）
def _build_c(ctx, W):
    snap, ent = ctx.snap, ctx.ent
    story = []
    logo = ctx.logo(36 * mm, 20 * mm)
    if logo:
        logo.hAlign = "RIGHT" if ctx.logo_position == "right" else "LEFT"
        story.append(logo)
    sm = ParagraphStyle("cs", parent=ctx.small, textColor=INK, fontSize=8.0, leading=10.6)
    left = [Paragraph(ctx.mx(ent.get("name_en") or "", bold=True), ParagraphStyle("cen", parent=sm, fontName=ctx.FB, fontSize=round(8.8 * ctx.heading_scale, 2)))]
    left += [Paragraph(ctx.mx(x), sm) for x in (ent.get("address_en") or "").splitlines() if x.strip()]
    if ent.get("website"):
        left.append(Paragraph(ctx.mx("Website: " + ent["website"]), sm))
    if ent.get("email"):
        left.append(Paragraph(ctx.mx("E-mail: " + ent["email"]), sm))
    right = [Paragraph(ctx.mx(ent["name"], bold=True), ParagraphStyle("czh", parent=sm, fontName=ctx.FB, fontSize=round(9.2 * ctx.heading_scale, 2)))]
    right += [Paragraph(ctx.mx(x), sm) for x in (ent.get("address") or "").splitlines() if x.strip()]
    if ent.get("phone"):
        right.append(Paragraph(ctx.mx("Tel.: " + ent["phone"]), sm))
    if ent.get("fax"):
        right.append(Paragraph(ctx.mx("Fax: " + ent["fax"]), sm))
    head = Table([[left, right]], colWidths=[W * 0.6, W * 0.4])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 1.8, ctx.palette["c"]), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story += [head, Spacer(1, 2 * mm)] + _title(ctx, ent.get("quote_title") or "报 价 单", size=16) + [Spacer(1, 2 * mm)]
    rc = _contact(snap)
    sname, sphone, smobile, semail = _sender(snap)
    lab = ParagraphStyle("lc", parent=ctx.cell)
    info = [
        [ctx.p("项目：", lab), ctx.p(snap["project"]["name"]), ctx.p("报价单号：", lab), ctx.p(snap["code"])],
        [ctx.p("To/致：", lab), ctx.p(snap["recipient"]["name"]), ctx.p(f"From/自：{sname}", lab), ""],
        [ctx.p("Tel/座机：", lab), ctx.p(rc.get("phone") or ""), ctx.p(f"Tel/座机：{sphone or ent.get('phone') or ''}", lab), ""],
        [ctx.p("Mobile/移动：", lab), ctx.p(rc.get("mobile") or ""), ctx.p(f"Mobile/移动：{smobile}", lab), ""],
        [ctx.p("Attn/联系人：", lab), ctx.p(" ".join(x for x in [rc.get("name"), rc.get("position")] if x)), ctx.p(f"Email/邮箱：{semail or ent.get('email') or ''}", lab), ""],
    ]
    it = Table(info, colWidths=[24 * mm, W * 0.62 - 24 * mm, 20 * mm, W * 0.38 - 20 * mm])
    it.setStyle(TableStyle([("SPAN", (2, 1), (3, 1)), ("SPAN", (2, 2), (3, 2)), ("SPAN", (2, 3), (3, 3)), ("SPAN", (2, 4), (3, 4)),
                            ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [it, Spacer(1, 3 * mm)]
    col3_label = ctx.product_column_label or (snap["part_label"] if snap.get("part_label") is not None else "润滑部位")
    hdr = ["序号", "名称", col3_label, "单位", "数量", "单价", "总价", "备注"]
    cols = [11 * mm, 32 * mm, None, 12 * mm, 18 * mm, 21 * mm, 23 * mm, 24 * mm]
    _unit_strs = [ctx.fmt_amount(ln["unit_price"], default_compact=True) for ln in snap["lines"]]
    _amt_strs = [ctx.fmt_amount(ln["amount"], default_compact=True) for ln in snap["lines"]]
    cols, _aw = _layout_amount_cols(W, cols, 2, 12, {5: _unit_strs, 6: _amt_strs}, ctx.cell_c.fontSize, profile=ctx.font_profile_key)  # 单价/总价列默认 6+6 内边距
    _eff_c = [c if c is not None else (W - sum(x for x in cols if x is not None)) for c in cols]
    span_w_c = sum(_eff_c[1:]) - 12
    rows = [[ctx.p(h, ctx.cell_c) for h in hdr]]
    pad_c = 2.6 if ctx.compact else 5
    # R03.2-FINAL-HOTFIX：依据真实可用宽度与 Paragraph 实际高度选择短备注或跨列技术说明行
    line_plans = []
    est_heights = []
    for ln in snap["lines"]:
        rmk_full = _c_remark(ln, show_desc=ctx.show_c_description)
        rmk_short = _c_remark(ln, show_desc=False)
        rmk_para = ctx.p_fit(rmk_full, _eff_c[7] - 12, ctx.cell_c)
        use_span_c = bool(rmk_full) and ctx.para_height(rmk_para, _eff_c[7] - 12) > 38.0
        name_p = ctx.p_fit(ln["name"], _eff_c[1] - 12, ctx.cell_c)
        loc_p = ctx.p_fit(c_part_location(ln), _eff_c[2] - 12, ctx.cell_c)
        if use_span_c and ctx.show_c_description and ln.get("description"):
            main_rmk_p = ctx.p_fit(rmk_short or "详见下方说明", _eff_c[7] - 12, ctx.small)
            span_text_c = ln["description"]
        elif use_span_c:
            main_rmk_p = ctx.p("详见下方说明", ctx.small)
            span_text_c = rmk_full
        else:
            main_rmk_p = rmk_para
            span_text_c = ""
        rh = max(
            ctx.para_height(name_p, _eff_c[1] - 12),
            ctx.para_height(loc_p, _eff_c[2] - 12),
            ctx.para_height(main_rmk_p, _eff_c[7] - 12),
        ) + 2 * pad_c
        span_chunks = ctx.fit_chunks(span_text_c, span_w_c, ctx.small, max_lines_per_chunk=8) if span_text_c else []
        sub_h = sum(ctx.para_height(p_obj, span_w_c) + 2 * pad_c for p_obj in span_chunks)
        est_heights.append(rh + sub_h)
        line_plans.append((name_p, loc_p, main_rmk_p, span_chunks, rh))
    # R10：长清单情况下仍应保留每组同名连续产品合并，仅对单组高度设置安全上限，不因总表长而整体取消合并
    spans, span_rows_c, prev, start, group_h = [], [], None, None, 0.0
    for i, (ln, (name_p, loc_p, main_rmk_p, span_chunks, rh)) in enumerate(zip(snap["lines"], line_plans), 1):
        r = len(rows)
        same = not span_chunks and prev is not None and ln["name"] == prev and (r - start) < 10 and (group_h + rh) <= 100 * mm
        rows.append([ctx.p(i, ctx.cell_c), "" if same else name_p, loc_p, ctx.p(ln["unit"], ctx.cell_c),
                     ctx.p(ln["qty_total"], ctx.cell_c),
                     _fit_para(ctx, ctx.fmt_amount(ln["unit_price"], default_compact=True), _aw[5] - 12, ctx.cell_c),   # 单价列（可加宽）
                     _fit_para(ctx, ctx.fmt_amount(ln["amount"], default_compact=True), _aw[6] - 12, ctx.cell_c),        # 总价列（可加宽）
                     main_rmk_p])
        if same:
            spans.append((start, r))
            group_h += rh
        else:
            start = r
            group_h = rh
        if span_chunks:
            for c_idx, ch_p in enumerate(span_chunks):
                sr = len(rows)
                lbl = f"[项{i}]" if c_idx == 0 else f"[项{i}续]"
                rows.append([ctx.p(lbl, ParagraphStyle("clbl", parent=ctx.small, alignment=TA_CENTER)), ch_p, "", "", "", "", "", ""])
                span_rows_c.append(sr)
            prev = None
        else:
            prev = ln["name"]
    lt = Table(rows, colWidths=cols, repeatRows=1)
    st = [
        ("BACKGROUND", (0, 0), (-1, 0), ctx.palette["head_a"]),
        ("GRID", (0, 0), (-1, -1), 0.75, INK),
        ("LINEABOVE", (0, 0), (-1, 0), 1.75, INK),
        ("LINEBELOW", (0, 0), (-1, 0), 1.75, INK),
        ("LINEBEFORE", (0, 0), (0, -1), 1.75, INK),
        ("LINEBELOW", (0, -1), (-1, -1), 1.75, INK),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), pad_c),
        ("BOTTOMPADDING", (0, 0), (-1, -1), pad_c),
    ]
    merged = {}
    for a, b in spans:
        merged[a] = max(merged.get(a, a), b)
    for a, b in merged.items():
        st.append(("SPAN", (1, a), (1, b)))
    for sr in span_rows_c:
        st.append(("SPAN", (1, sr), (7, sr)))
        st.append(("VALIGN", (0, sr), (-1, sr), "TOP"))
        st.append(("BACKGROUND", (0, sr), (-1, sr), colors.HexColor("#fafbfd")))
    lt.setStyle(TableStyle(st))
    story.append(lt)
    t = snap["totals"]
    hq = int(snap.get("host_qty") or 1)
    c_totals = [("合计：", ctx.fmt_amount(t["set_gross"], default_compact=True))]
    if hq > 1:
        c_totals.append((f"{hq}{snap.get('host_label') or '台'}总计：", ctx.fmt_amount(t["gross"], default_compact=True)))
    totals_flow = _totals_block(ctx, W, items=c_totals, show_upper=True, upper_left=True)
    notes_flow = _note_block(ctx, W, template_key="C")
    sign = Table([["", ctx.p(ent["name"])], ["", ctx.p(snap["quote_date"])]], colWidths=[W * 0.62, W * 0.38])
    sign.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    stamp_c = ctx.stamp_overlay(x_offset=W * 0.66, y_offset=-6 * mm, max_size=36 * mm)
    sign_tail = [Spacer(1, 6 * mm), sign] + ([stamp_c] if stamp_c else [])
    # 避免末尾仅公司名与日期孤立占满一页：常规条款整体分组；条款较多时将末 2 条与落款绑定；无条款时将合计末项与落款绑定
    if notes_flow and len(assemble_terms_bc(snap, "C")) <= 8:
        story += totals_flow + [KeepTogether(notes_flow + sign_tail)]
    elif len(notes_flow) >= 2:
        story += totals_flow + notes_flow[:-2] + [KeepTogether(notes_flow[-2:] + sign_tail)]
    elif totals_flow:
        story += totals_flow[:-1] + [KeepTogether(totals_flow[-1:] + notes_flow + sign_tail)]
    else:
        story += [KeepTogether(sign_tail)]
    return story


def _c_remark(ln, show_desc=False):
    parts = [f"{p['value']}{p.get('unit') or ''}" if p.get("label") in ("润滑点数", "点数") else f"{p['label']}{p['value']}{p.get('unit') or ''}" for p in ln.get("params_shown", [])]
    if show_desc and ln.get("description"):
        parts.append(ln["description"])
    parts += [ln.get("note") or ""]
    return "；".join(x for x in parts if x)


# ============================================================ 共用：合计、大写、注
def _totals_block(ctx, W, items, show_upper=False, upper_left=False):
    """R10：接收各公司模板明确指定的汇总项目列表 items=[(label, formatted_amount), ...]，
    不再由全局 GROSS_FINAL_V1 自动覆盖客户可见标签。保留动态列宽 + 单行字号适配（F-1）。"""
    snap = ctx.snap
    t = snap["totals"]
    spec = list(items)

    base = ctx.bold_r.fontSize
    amounts = [a for _lbl, a in spec]
    pad = 6 + 2  # 合计区表格右列：默认左内边距 6 + 显式右内边距 2
    cap = W * 0.62  # 金额列最多占 62% 页宽，保证左侧标签列仍可读
    widest_base = max((_amount_width(a, base, True, profile=ctx.font_profile_key) for a in amounts), default=0.0)
    need_w = widest_base + pad + 2
    if need_w <= cap:
        amt_w, size = max(32 * mm, need_w), base          # 加宽金额列即可单行放下，字号不变（正常金额→仍为 32mm/9pt）
    else:
        amt_w = cap
        size = _fit_font_size(amounts, (amt_w - pad) - _AMOUNT_SAFETY_PT, base, True, profile=ctx.font_profile_key)  # 极端金额再缩放字号，下限以下则拒绝
    amt_style = ctx.bold_r if abs(size - base) < 1e-9 else ParagraphStyle("amt-tot", parent=ctx.bold_r, fontSize=size, leading=size + 3)
    rows = [[ctx.p(lbl, ctx.bold_r), Paragraph(ctx.mx(a, bold=True), amt_style)] for lbl, a in spec]
    tt = Table(rows, colWidths=[W - amt_w, amt_w])
    tt.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    out = [tt]
    if show_upper:
        up = rmb_upper(t["gross"])
        if upper_left:
            u = Table([[ctx.p("人民币金额(大写)："), ctx.p(up, ctx.bold)]], colWidths=[38 * mm, W - 38 * mm])
            u.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.8, INK), ("LEFTPADDING", (0, 0), (-1, -1), 6 * mm), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            out.append(u)
        else:
            out.append(ctx.p(f"大写金额：{up}", ParagraphStyle("upr", parent=ctx.bold_r)))
    return out


def _note_block(ctx, W, template_key="B"):
    items = assemble_terms_bc(ctx.snap, template_key)
    if ctx.snap.get("remark"):
        items.append("备注：" + ctx.snap["remark"])
    rows = [[ctx.p(f"{i}", ctx.cell_c), ctx.p(x)] for i, x in enumerate(items, 1)]
    t = Table(rows, colWidths=[12 * mm, W - 12 * mm])
    t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return [Spacer(1, 1 * mm), ctx.p("注：", ctx.bold), t]


BUILDERS = {"A": _build_a, "B": _build_b, "C": _build_c}


def _mark_canvas(base_cls, font, kind, profile=None):
    if kind == "TRIAL":
        mark = TRIAL_MARK
        top = "【试用报价】模板未经负责人签收，仅供内部试用与样张比对，不得作为正式报价发送。"
    elif kind == "CHANGE_PREVIEW":
        mark = CHANGE_PREVIEW_MARK
        top = "【模板变更审批预览】候选配置样张预览，未生效，不得作为正式报价发送。"
    elif kind == "SAMPLE":
        mark = SAMPLE_MARK
        top = "【非正式验收样张】仅供企业模板核对与验收，不得作为正式报价发送。"
    else:
        mark = DRAFT_MARK
        top = "【草稿预览】尚未生成冻结版本，内容可能变化，不得发送给客户。"

    class MarkCanvas(base_cls):
        def _draw_footer(self, total):
            super()._draw_footer(total)
            w, h = self._pagesize
            self.saveState()
            self.setFillColorRGB(0.78, 0.18, 0.18, alpha=0.16)
            self.translate(w / 2, h / 2)
            self.rotate(35)
            draw_mixed(self, 0, 0, mark, font, 30, align="center", profile=profile)
            self.restoreState()
            self.saveState()
            self.setFillColorRGB(0.7, 0.1, 0.1)
            draw_mixed(self, 15 * mm, h - 7 * mm, top, font, 7.5, profile=profile)
            self.restoreState()

    return MarkCanvas


def render_quote_pdf(snap: dict) -> bytes:
    if snap.get("template_version") == "2026.11-r2":
        from .pdf_r2 import render_quote_pdf as r2

        return r2(snap)
    ctx = _Ctx(snap)
    ent = ctx.ent
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=18 * mm,
                            title=("【试用】" if ctx.trial else "") + f"报价单 {snap['code']}", author=ent["name"],
                            subject="TRIAL-未签收试用报价" if ctx.trial else "报价单", creator="Industrial Sales Hub", producer="Industrial Sales Hub", invariant=1, lang="zh-CN")
    W = A4[0] - 28 * mm
    story = BUILDERS.get(snap["template_key"], _build_a)(ctx, W)
    footer = f"{ent.get('short_name') or ent['name']} · {snap['code']} · 模板 {snap['template_key']}/{TEMPLATE_VERSION}"
    clean_footer = sanitize_footer_note(ent.get("footer_note") or "")
    footer += " · 试用（未签收）" if ctx.trial else (f" · {clean_footer}" if clean_footer else "")
    canvas_cls = make_numbered_canvas(footer, ctx.F, profile=ctx.font_profile_key)
    if ctx.watermark:
        canvas_cls = _mark_canvas(canvas_cls, ctx.F, ctx.watermark, profile=ctx.font_profile_key)
    doc.build(story, canvasmaker=canvas_cls)
    return buf.getvalue()
