"""R10：A/B/C 三套公司脱敏版式 Excel 导出（openpyxl 3.1.5）。

唯一数据来源：
- 已冻结版本：QuoteRevision.snapshot；
- 草稿版本：build_snapshot(rev)。

公共规则：
1. 按 template_key（A=博恩特 / B=孚尔德 / C=科莱德）分别输出匹配原始工作簿列结构、样式、合并关系、公式与打印配置的 .xlsx；
2. 严禁包含任何原始业务样本中的客户、项目、联系人、报价编号、价格或硬编码 Logo；公司资料与 Logo 全部从快照与私有存储动态加载；
3. 数量列使用报价实际总数量（qty * multiplier），行金额使用 =ROUND(单价*数量, 2)，合计使用 =SUM(...)，主机总计使用 =合计单元格*host_qty；
4. 设置 Excel 自动重算（fullCalcOnLoad=True），报价日期使用快照日期（绝不使用 TODAY()）；
5. 设置 A4 竖向、fitToWidth=1 / fitToHeight=0（宽适一页、长清单纵向多页）、明确打印区域与重复表头；
6. 写入隐藏工作表 _ISH_META，包含 template_key、template_version、snapshot_sha256 及权威金额元数据。
"""
import io
import math

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from apps.common.money import D, rmb_upper

from .templates_spec import (
    DEFAULT_INTRO_B,
    assemble_terms_a,
    assemble_terms_bc,
    c_part_location,
)


def _safe_text(v) -> str:
    s = "" if v is None else str(v)
    s = "".join(ch for ch in s if ch >= " " or ch in "\r\n\t")
    if s[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _num(v) -> float:
    if v in (None, ""):
        return 0.0
    return float(D(v))


def _effective_qty(ln: dict) -> float:
    q = D(ln.get("qty") or 0)
    m = D(ln.get("multiplier") or 1)
    return float(q * m)


def _est_row_height(text: str, col_chars: float, line_h: float = 16.0, min_h: float = 20.0) -> float:
    if not text:
        return min_h
    lines = 0
    cap = max(col_chars, 8.0)
    for para in str(text).splitlines() or [""]:
        # 中文字符按约 1.8 个 ASCII 字符宽度估算
        w = sum(1.8 if ord(ch) > 127 else 1.0 for ch in para)
        lines += max(1, math.ceil(w / cap))
    return max(min_h, lines * line_h + 6.0)


def _load_logo_image(ent: dict, max_w_px: int, max_h_px: int):
    key = ent.get("logo_key")
    sha = ent.get("logo_sha256")
    if not key:
        return None
    from PIL import Image as PILImage

    from apps.common.pdfkit import read_private, sha256_bytes

    data = read_private(key)
    if sha and sha256_bytes(data) != sha:
        raise ValueError("Logo 文件校验失败（哈希不一致）")
    im = PILImage.open(io.BytesIO(data))
    w, h = im.size
    scale = min(max_w_px / max(w, 1), max_h_px / max(h, 1))
    xl_img = XLImage(io.BytesIO(data))
    xl_img.width = max(1, int(round(w * scale)))
    xl_img.height = max(1, int(round(h * scale)))
    return xl_img


def _c_remark(ln: dict, show_desc: bool = False) -> str:
    parts = [
        f"{p.get('value', '')}{p.get('unit') or ''}"
        if p.get("label") in ("润滑点数", "点数")
        else f"{p.get('label', '')}{p.get('value', '')}{p.get('unit') or ''}"
        for p in (ln.get("params_shown") or [])
    ]
    if show_desc and ln.get("description"):
        parts.append(str(ln["description"]))
    note = ln.get("note") or ln.get("remark") or ""
    if note:
        parts.append(str(note))
    return "；".join(x for x in parts if x)


def _setup_print(ws, last_col_letter: str, last_row: int, title_rows: str):
    ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_area = f"A1:{last_col_letter}{last_row}"
    ws.print_title_rows = title_rows


def _money_fmt(val) -> str:
    d = D(val)
    return "0" if d == d.to_integral() else "#,##0.00"


# ============================================================ 模板 A：Bolenteck（A:J 10列）
def _build_xlsx_a(wb: Workbook, snap: dict, status: str):
    ws = wb.active
    ws.title = "List1"

    ent = snap.get("legal_entity") or {}
    rec = snap.get("recipient") or {}
    rc = snap.get("recipient_contact") or {}
    proj = snap.get("project") or {}
    sender = snap.get("sender") or {}
    ref = snap.get("reference") or {}
    lines = snap.get("lines") or []
    is_draft = status != "GENERATED"
    is_trial = bool(snap.get("trial"))

    col_widths = {
        "A": 8.26, "B": 19.37, "C": 29.91, "D": 6.56, "E": 10.39,
        "F": 10.94, "G": 9.13, "H": 8.75, "I": 15.07, "J": 16.55,
    }
    for col_l, w in col_widths.items():
        ws.column_dimensions[col_l].width = w

    blue_brand = "2F6DB5"
    band_fill = PatternFill("solid", fgColor="DFE9F5")
    head_fill = PatternFill("solid", fgColor="E8F1FB")
    thin_black = Side(style="thin", color="1B1F24")
    thin_grey = Side(style="thin", color="D5DBE2")
    med_blue = Side(style="medium", color=blue_brand)
    grid_border = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)

    f_co = Font(name="Microsoft YaHei", size=18, bold=True, color=blue_brand)
    f_title = Font(name="SimSun", size=20, bold=True, color="000000")
    f_lbl = Font(name="SimSun", size=11, bold=False, color="000000")
    f_val = Font(name="SimSun", size=11, bold=False, color="000000")
    f_hdr = Font(name="SimSun", size=11, bold=True, color="000000")
    f_cell = Font(name="SimSun", size=11, bold=False, color="000000")
    f_amt = Font(name="Calibri", size=11, bold=True, color="000000")
    f_term = Font(name="Calibri", size=11, bold=False, color="000000")
    f_link = Font(name="Calibri", size=11, bold=False, color=blue_brand, underline="single")
    f_bold = Font(name="SimSun", size=11, bold=True, color="000000")

    # 行 1-2：中文公司名左上，Logo 右上
    ws.merge_cells("A1:H2")
    ws["A1"] = _safe_text(ent.get("name") or "")
    ws["A1"].font = f_co
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 24
    ws.row_dimensions[2].height = 22
    xl_logo = _load_logo_image(ent, 170, 56)
    if xl_logo:
        ws.add_image(xl_logo, "I1")

    # 行 3：中英双语 QUOTATION 标题
    ws.merge_cells("A3:J3")
    title_prefix = "【试用】" if is_trial else ("【草稿】" if is_draft else "")
    ws["A3"] = _safe_text(f"{title_prefix}{ent.get('quote_title') or '报价单'}\nQUOTATION")
    ws["A3"].font = f_title
    ws["A3"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[3].height = 54

    # 行 4-10：左右双栏信息
    rc_str = " ".join(x for x in [rc.get("name"), rc.get("position")] if x) or "—"
    sender_str = "  ".join(x for x in [sender.get("name"), sender.get("mobile") or sender.get("phone")] if x) or "—"
    info_rows = [
        ("项目名称/Project Name:", proj.get("name") or "", "铜价(人民币/吨)/Cu(CNY/Ton)：", ref.get("copper") or "—"),
        ("发往/To：", rec.get("name") or "", "产品品牌/Product Brand：", snap.get("brand_summary") or "—"),
        ("收件人/Attn：", rc_str, "货币/Currency：", ent.get("currency_label") or "人民币 CNY"),
        ("发件人/Sender：", sender_str, "质保期/WP：", snap.get("warranty") or "—"),
        ("交货条款/Delivery Terms：", snap.get("delivery_terms") or "—", "付款方式/Payment Terms：", snap.get("payment_terms") or "—"),
        ("修订版号/Revision No.：", f"Rev {snap.get('version', 1)}.0", "报价有效期/Offer Validity Days：", f"{snap.get('valid_days', 30)} 天"),
        ("报价编号/Quotation No.：", snap.get("code") or "", "报价日期/Date Of Offer：", snap.get("quote_date") or ""),
    ]
    for idx, (ll, lv, rl, rv) in enumerate(info_rows):
        r = 4 + idx
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
        ws.merge_cells(start_row=r, start_column=5, end_row=r, end_column=8)
        ws.merge_cells(start_row=r, start_column=9, end_row=r, end_column=10)
        ws.cell(r, 1, _safe_text(ll)).font = f_lbl
        ws.cell(r, 3, _safe_text(lv)).font = f_val
        ws.cell(r, 5, _safe_text(rl)).font = f_lbl
        ws.cell(r, 9, _safe_text(rv)).font = f_val
        ws.cell(r, 1).alignment = Alignment(horizontal="left", vertical="center")
        ws.cell(r, 3).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        ws.cell(r, 5).alignment = Alignment(horizontal="left", vertical="center")
        ws.cell(r, 9).alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
        top_b = med_blue if idx == 0 else thin_grey
        bot_b = med_blue if idx == len(info_rows) - 1 else thin_grey
        for c in range(1, 11):
            cell = ws.cell(r, c)
            cell.border = Border(top=top_b, bottom=bot_b)
            if idx % 2 == 1:
                cell.fill = band_fill
        ws.row_dimensions[r].height = 24

    ws.row_dimensions[11].height = 10

    # 行 12-13：八列表头（A..C, D:F, G, H, I, J）
    hdr_specs = [
        (1, 1, "项号\nItem"),
        (2, 2, "产品名称\nProduct"),
        (3, 3, "规格型号\nSpecification  Model"),
        (4, 6, "描述说明\nDescription"),
        (7, 7, "数量\nQty."),
        (8, 8, "单位\nUnit"),
        (9, 9, "单价\nUnit Price"),
        (10, 10, "总价\nTotal Price"),
    ]
    for c1, c2, text in hdr_specs:
        ws.merge_cells(start_row=12, start_column=c1, end_row=13, end_column=c2)
        cell = ws.cell(12, c1, text)
        cell.font = f_hdr
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for rr in (12, 13):
        ws.row_dimensions[rr].height = 18
        for c in range(1, 11):
            ws.cell(rr, c).fill = head_fill
            ws.cell(rr, c).border = grid_border

    # 明细行（从行 14 起）
    first_line_row = 14
    r = first_line_row
    for idx, ln in enumerate(lines, 1):
        ws.merge_cells(start_row=r, start_column=4, end_row=r, end_column=6)
        desc = ln.get("description") or ""
        params = "；".join(f"{p.get('label', '')}：{p.get('value', '')}{p.get('unit') or ''}" for p in (ln.get("params_shown") or []))
        desc_full = "；".join(x for x in [desc, params, ln.get("note") or ""] if x) or "—"
        ws.cell(r, 1, idx).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 2, _safe_text(ln.get("name") or "")).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(r, 3, _safe_text(ln.get("model") or "")).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(r, 4, _safe_text(desc_full)).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c_qty = ws.cell(r, 7, _effective_qty(ln))
        c_qty.number_format = "0.###"
        c_qty.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 8, _safe_text(ln.get("unit") or "台")).alignment = Alignment(horizontal="center", vertical="center")
        c_up = ws.cell(r, 9, _num(ln.get("unit_price")))
        c_up.number_format = "#,##0.00"
        c_up.alignment = Alignment(horizontal="right", vertical="center")
        c_tot = ws.cell(r, 10, f"=ROUND(G{r}*I{r},2)")
        c_tot.number_format = "#,##0.00"
        c_tot.alignment = Alignment(horizontal="right", vertical="center")
        for c in range(1, 11):
            cell = ws.cell(r, c)
            cell.font = f_amt if c == 10 else f_cell
            cell.border = grid_border
            if idx % 2 == 1:
                cell.fill = band_fill
        ws.row_dimensions[r].height = max(
            _est_row_height(ln.get("name") or "", 18, 16, 22),
            _est_row_height(ln.get("model") or "", 26, 16, 22),
            _est_row_height(desc_full, 26, 16, 22),
        )
        r += 1
    last_line_row = max(first_line_row, r - 1)

    # 汇总行：仅总价
    ws.cell(r, 9, "总价：").font = f_bold
    ws.cell(r, 9).alignment = Alignment(horizontal="right", vertical="center")
    ws.cell(r, 9).border = grid_border
    c_sum = ws.cell(r, 10, f"=SUM(J{first_line_row}:J{last_line_row})" if lines else 0.0)
    c_sum.font = f_amt
    c_sum.number_format = "#,##0.00"
    c_sum.alignment = Alignment(horizontal="right", vertical="center")
    c_sum.border = grid_border
    ws.row_dimensions[r].height = 24
    r += 1

    # 英文 Terms and conditions + 英文公司落款
    term_rows = [("Terms and conditions:", True, False)]
    for line in assemble_terms_a(snap):
        term_rows.append((line, False, line.lower().startswith(("http://", "https://"))))
    if snap.get("remark"):
        term_rows.append((f"Remark / 备注：{snap['remark']}", False, False))
    if ent.get("name_en"):
        term_rows.append((ent["name_en"], True, False))
    if ent.get("address_en"):
        term_rows.append((f"Address: {ent['address_en']}", False, False))

    for t_idx, (txt, is_b, is_url) in enumerate(term_rows):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
        cell = ws.cell(r, 1, _safe_text(txt))
        cell.font = f_link if is_url else (f_bold if is_b else f_term)
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        if t_idx % 2 == 0:
            for c in range(1, 11):
                ws.cell(r, c).fill = band_fill
        ws.row_dimensions[r].height = _est_row_height(txt, 105, 16, 22)
        r += 1

    _setup_print(ws, "J", r - 1, "12:13")


# ============================================================ 模板 B：Field（A:I 9列，D 为间隔列）
def _build_xlsx_b(wb: Workbook, snap: dict, status: str):
    ws = wb.active
    ws.title = "Quotation"

    ent = snap.get("legal_entity") or {}
    rec = snap.get("recipient") or {}
    rc = snap.get("recipient_contact") or {}
    proj = snap.get("project") or {}
    sender = snap.get("sender") or {}
    totals = snap.get("totals") or {}
    lines = snap.get("lines") or []
    host_qty = int(snap.get("host_qty") or 1)
    is_draft = status != "GENERATED"
    is_trial = bool(snap.get("trial"))

    col_widths = {
        "A": 5.5, "B": 13.5, "C": 23.0, "D": 4.25, "E": 7.0,
        "F": 7.5, "G": 12.0, "H": 14.0, "I": 14.0,
    }
    for col_l, w in col_widths.items():
        ws.column_dimensions[col_l].width = w

    blue_b = "3366FF"
    thin_black = Side(style="thin", color="1B1F24")
    med_black = Side(style="medium", color="1B1F24")
    med_blue = Side(style="medium", color=blue_b)

    f_co_zh = Font(name="Microsoft YaHei", size=16, bold=True, color=blue_b)
    f_co_en = Font(name="Calibri", size=10.5, bold=True, color=blue_b)
    f_lbl = Font(name="Microsoft YaHei", size=10, bold=False, color="000000")
    f_blue_lbl = Font(name="Microsoft YaHei", size=10, bold=False, color=blue_b)
    f_hdr = Font(name="Microsoft YaHei", size=10.5, bold=True, color="000000")
    f_cell = Font(name="Microsoft YaHei", size=10.5, bold=False, color="000000")
    f_param = Font(name="Microsoft YaHei", size=9.5, bold=False, color="333333")
    f_bold = Font(name="Microsoft YaHei", size=10.5, bold=True, color="000000")

    # 行 1-3：左侧 FIELD Logo，右侧中英文公司名，蓝色分隔线
    xl_logo = _load_logo_image(ent, 145, 58)
    if xl_logo:
        ws.add_image(xl_logo, "A1")
    ws.merge_cells("E1:I2")
    ws["E1"] = _safe_text(ent.get("name") or "")
    ws["E1"].font = f_co_zh
    ws["E1"].alignment = Alignment(horizontal="right", vertical="center")
    ws.merge_cells("E3:I3")
    ws["E3"] = _safe_text(ent.get("name_en") or "")
    ws["E3"].font = f_co_en
    ws["E3"].alignment = Alignment(horizontal="right", vertical="center")
    for rr in (1, 2, 3):
        ws.row_dimensions[rr].height = 19
    for c in range(1, 10):
        ws.cell(3, c).border = Border(bottom=med_blue)

    # 行 4-9：双栏基本信息
    rc_name = " ".join(x for x in [rc.get("name"), rc.get("position")] if x)
    left_rows = [
        ("To:", rec.get("name") or ""),
        ("Sub:", proj.get("name") or ""),
        ("Email:", rc.get("email") or ""),
        ("Attn:", rc_name),
        ("Tel:", rc.get("mobile") or rc.get("phone") or ""),
        ("", ""),
    ]
    right_rows = [
        ("Add:", ent.get("address") or ""),
        ("Web.:", ent.get("website") or ""),
        ("Email:", ent.get("email") or sender.get("email") or ""),
        ("From:", sender.get("name") or ""),
        ("Tel.:", sender.get("mobile") or sender.get("phone") or ent.get("phone") or ""),
        ("Date:", snap.get("quote_date") or ""),
    ]
    for idx, ((ll, lv), (rl, rv)) in enumerate(zip(left_rows, right_rows)):
        r = 4 + idx
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=3)
        ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=9)
        ws.cell(r, 1, ll).font = f_lbl
        ws.cell(r, 2, _safe_text(lv)).font = f_lbl
        ws.cell(r, 5, rl).font = f_blue_lbl if rl == "Web.:" else f_lbl
        ws.cell(r, 6, _safe_text(rv)).font = f_lbl
        ws.row_dimensions[r].height = 17

    # 行 11：开头语 + 币种
    ws.merge_cells("A11:G11")
    tag = "【试用】" if is_trial else ("【草稿】" if is_draft else "")
    ws["A11"] = _safe_text(f"{tag}{ent.get('intro_text') or DEFAULT_INTRO_B}")
    ws["A11"].font = f_cell
    ws.merge_cells("H11:I11")
    ws["H11"] = _safe_text(f"币种：{ent.get('currency_label') or '人民币（元）'}")
    ws["H11"].font = f_lbl
    ws["H11"].alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[11].height = 18

    # 行 13：表头（保留 D 间隔列）
    hdr_map = [(1, "序号"), (2, "名称"), (3, "规格、型号"), (5, "数量"), (6, "单位"), (7, "单价"), (8, "总价"), (9, "备注")]
    for c, h in hdr_map:
        cell = ws.cell(13, c, h)
        cell.font = f_hdr
        cell.alignment = Alignment(horizontal="left" if c == 3 else "center", vertical="center")
    for c in range(1, 10):
        ws.cell(13, c).border = Border(top=med_black, bottom=med_black)
    ws.row_dimensions[13].height = 20

    # 明细主行 + 参数子行
    first_line_row = 14
    r = first_line_row
    for idx, ln in enumerate(lines, 1):
        ws.cell(r, 1, idx).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 2, _safe_text(ln.get("name") or "")).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(r, 3, _safe_text(ln.get("model") or "")).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        c_qty = ws.cell(r, 5, _effective_qty(ln))
        c_qty.number_format = "0.###"
        c_qty.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 6, _safe_text(ln.get("unit") or "台")).alignment = Alignment(horizontal="center", vertical="center")
        c_up = ws.cell(r, 7, _num(ln.get("unit_price")))
        c_up.number_format = _money_fmt(ln.get("unit_price") or 0)
        c_up.alignment = Alignment(horizontal="center", vertical="center")
        c_tot = ws.cell(r, 8, f"=ROUND(G{r}*E{r},2)")
        c_tot.number_format = _money_fmt(ln.get("amount") or 0)
        c_tot.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 9, _safe_text(ln.get("note") or ln.get("remark") or "")).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for c in range(1, 10):
            ws.cell(r, c).font = f_cell
        ws.row_dimensions[r].height = max(
            _est_row_height(ln.get("name") or "", 12, 15, 20),
            _est_row_height(ln.get("model") or "", 20, 15, 20),
        )
        last_item_row = r
        r += 1

        # 参数子行与说明子行
        sub_rows = []
        for p in ln.get("params_shown") or []:
            sub_rows.append((f"{p.get('label', '')}:", f"{p.get('value', '')}{p.get('unit') or ''}"))
        if ln.get("description"):
            sub_rows.append(("说明:", str(ln["description"])))
        for sl, sv in sub_rows:
            ws.cell(r, 2, _safe_text(sl)).alignment = Alignment(horizontal="right", vertical="top")
            ws.cell(r, 2).font = f_param
            if len(sv) > 28:
                ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=9)
                ws.cell(r, 3, _safe_text(sv)).alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
                ws.cell(r, 3).font = f_param
                ws.row_dimensions[r].height = _est_row_height(sv, 64, 15, 18)
            else:
                ws.cell(r, 3, _safe_text(sv)).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
                ws.cell(r, 3).font = f_param
                ws.row_dimensions[r].height = 18
            last_item_row = r
            r += 1

        for c in range(1, 10):
            ws.cell(last_item_row, c).border = Border(bottom=thin_black)
    last_line_row = max(first_line_row, r - 1)

    # 合计行
    ws.cell(r, 7, "合计：").font = f_bold
    ws.cell(r, 7).alignment = Alignment(horizontal="right", vertical="center")
    sum_expr = f"=SUM(H{first_line_row}:H{last_line_row})" if lines else 0.0
    if lines and host_qty > 1:
        sum_expr = f"=SUM(H{first_line_row}:H{last_line_row})*{host_qty}"
    c_sum = ws.cell(r, 8, sum_expr)
    c_sum.font = f_bold
    c_sum.number_format = _money_fmt(totals.get("gross") or 0)
    c_sum.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[r].height = 20
    r += 1

    # 人民币金额(大写)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=9)
    ws.cell(r, 1, "人民币金额(大写)：").font = f_cell
    ws.cell(r, 1).alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(r, 3, rmb_upper(totals.get("gross") or "0")).font = f_bold
    ws.cell(r, 3).alignment = Alignment(horizontal="left", vertical="center")
    for c in range(1, 10):
        ws.cell(r, c).border = Border(bottom=med_black)
    ws.row_dimensions[r].height = 20
    r += 1

    # 注 + 七条 Field 条款
    ws.cell(r, 1, "注：").font = f_bold
    ws.row_dimensions[r].height = 18
    r += 1
    notes = assemble_terms_bc(snap, "B")
    if snap.get("remark"):
        notes.append("备注：" + str(snap["remark"]))
    for idx, text in enumerate(notes, 1):
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=9)
        ws.cell(r, 1, idx).alignment = Alignment(horizontal="center", vertical="top")
        ws.cell(r, 1).font = f_lbl
        ws.cell(r, 2, _safe_text(text)).alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        ws.cell(r, 2).font = f_lbl
        ws.row_dimensions[r].height = _est_row_height(text, 76, 15, 18)
        r += 1

    # 此致 + 公司落款
    r += 2
    ws.cell(r, 1, "此致").font = f_cell
    ws.row_dimensions[r].height = 18
    r += 2
    ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=6)
    ws.cell(r, 2, _safe_text(ent.get("name") or "")).font = Font(name="Microsoft YaHei", size=11, bold=False, color="000000")
    ws.row_dimensions[r].height = 20

    _setup_print(ws, "I", r, "13:13")


# ============================================================ 模板 C：Kelad（A:H 8列）
def _build_xlsx_c(wb: Workbook, snap: dict, status: str):
    ws = wb.active
    ws.title = "Sheet1"

    ent = snap.get("legal_entity") or {}
    rec = snap.get("recipient") or {}
    rc = snap.get("recipient_contact") or {}
    proj = snap.get("project") or {}
    sender = snap.get("sender") or {}
    totals = snap.get("totals") or {}
    lines = snap.get("lines") or []
    lc = snap.get("layout_config") or ent.get("layout_config") or {}
    show_c_desc = lc.get("show_c_description", False) is True
    col3_label = lc.get("product_column_label") or (snap.get("part_label") or "润滑部位")
    host_qty = int(snap.get("host_qty") or 1)
    host_label = snap.get("host_label") or "台"
    is_draft = status != "GENERATED"
    is_trial = bool(snap.get("trial"))

    col_widths = {
        "A": 6.5, "B": 13.5, "C": 21.0, "D": 6.2,
        "E": 7.5, "F": 10.5, "G": 12.5, "H": 20.5,
    }
    for col_l, w in col_widths.items():
        ws.column_dimensions[col_l].width = w

    blue_c = "0066CC"
    head_fill = PatternFill("solid", fgColor="E8F1FB")
    thin_black = Side(style="thin", color="1B1F24")
    med_black = Side(style="medium", color="1B1F24")
    med_blue = Side(style="medium", color=blue_c)
    grid_border = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)

    f_en_co = Font(name="Arial", size=10, bold=True, color="000000")
    f_en = Font(name="Arial", size=9.5, bold=False, color="000000")
    f_zh_co = Font(name="Microsoft YaHei", size=10, bold=True, color="000000")
    f_zh = Font(name="Microsoft YaHei", size=9.5, bold=False, color="000000")
    f_blue = Font(name="Microsoft YaHei", size=9.5, bold=True, color=blue_c)
    f_title = Font(name="Microsoft YaHei", size=18, bold=True, color="000000")
    f_cell = Font(name="Microsoft YaHei", size=10, bold=False, color="000000")
    f_rmk = Font(name="Microsoft YaHei", size=9, bold=False, color="000000")
    f_bold = Font(name="Microsoft YaHei", size=10, bold=True, color="000000")

    # 行 1-4：左上 KLD Logo
    for rr in range(1, 5):
        ws.row_dimensions[rr].height = 15
    xl_logo = _load_logo_image(ent, 95, 62)
    if xl_logo:
        ws.add_image(xl_logo, "A1")

    # 行 5-9：左英文公司信息，右中文公司信息，底蓝色横线
    en_addr_lines = [x.strip() for x in (ent.get("address_en") or "").splitlines() if x.strip()]
    zh_addr_lines = [x.strip() for x in (ent.get("address") or "").splitlines() if x.strip()]
    ws.merge_cells("A5:E5")
    ws["A5"] = _safe_text(ent.get("name_en") or "")
    ws["A5"].font = f_en_co
    ws.merge_cells("F5:H5")
    ws["F5"] = _safe_text(ent.get("name") or "")
    ws["F5"].font = f_zh_co

    ws.merge_cells("A6:E6")
    ws["A6"] = _safe_text(en_addr_lines[0] if len(en_addr_lines) > 0 else "")
    ws["A6"].font = f_en
    ws.merge_cells("F6:H6")
    ws["F6"] = _safe_text(zh_addr_lines[0] if len(zh_addr_lines) > 0 else "")
    ws["F6"].font = f_zh

    ws.merge_cells("A7:E7")
    ws["A7"] = _safe_text(" ".join(en_addr_lines[1:]) if len(en_addr_lines) > 1 else "")
    ws["A7"].font = f_en
    ws.merge_cells("F7:H7")
    ws["F7"] = _safe_text(" ".join(zh_addr_lines[1:]) if len(zh_addr_lines) > 1 else "")
    ws["F7"].font = f_zh

    ws.merge_cells("A8:E8")
    ws["A8"] = _safe_text(f"Website: {ent.get('website') or ''}" if ent.get("website") else "")
    ws["A8"].font = f_blue
    ws.merge_cells("F8:H8")
    ws["F8"] = _safe_text(f"Tel.: {ent.get('phone') or ''}" if ent.get("phone") else "")
    ws["F8"].font = f_blue

    ws.merge_cells("A9:E9")
    ws["A9"] = _safe_text(f"E-mail：{ent.get('email') or ''}" if ent.get("email") else "")
    ws["A9"].font = f_blue
    ws.merge_cells("F9:H9")
    ws["F9"] = _safe_text(f"Fax:{ent.get('fax') or ''}" if ent.get("fax") else "")
    ws["F9"].font = f_blue
    for rr in range(5, 10):
        ws.row_dimensions[rr].height = 16
    for c in range(1, 9):
        ws.cell(9, c).border = Border(bottom=med_blue)

    # 行 11-12：报价单标题
    ws.merge_cells("A11:H12")
    tag = "【试用】" if is_trial else ("【草稿】" if is_draft else "")
    ws["A11"] = _safe_text(f"{tag}{ent.get('quote_title') or '报 价 单'}")
    ws["A11"].font = f_title
    ws["A11"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[11].height = 18
    ws.row_dimensions[12].height = 18

    # 行 13-17：基本信息
    rc_name = " ".join(x for x in [rc.get("name"), rc.get("position")] if x)
    ws.cell(13, 1, "项目：").font = f_cell
    ws.cell(13, 1).alignment = Alignment(horizontal="right", vertical="center")
    ws.merge_cells("B13:F13")
    ws.cell(13, 2, _safe_text(proj.get("name") or "")).font = f_cell
    ws.cell(13, 7, "报价单号：").font = f_cell
    ws.cell(13, 7).alignment = Alignment(horizontal="right", vertical="center")
    ws.cell(13, 8, _safe_text(snap.get("code") or "")).font = f_cell

    info_c = [
        (14, "To/致：", rec.get("name") or "", f"From/自：{sender.get('name') or ''}"),
        (15, "Tel/座机：", rc.get("phone") or "", f"Tel/座机：{sender.get('phone') or ent.get('phone') or ''}"),
        (16, "Mobile/移动：", rc.get("mobile") or "", f"Mobile/移动：{sender.get('mobile') or ''}"),
        (17, "Attn/联系人：", rc_name, f"Email/邮箱：{sender.get('email') or ent.get('email') or ''}"),
    ]
    for rr, ll, lv, rtxt in info_c:
        ws.cell(rr, 1, ll).font = f_cell
        ws.merge_cells(start_row=rr, start_column=2, end_row=rr, end_column=4)
        ws.cell(rr, 2, _safe_text(lv)).font = f_cell
        ws.merge_cells(start_row=rr, start_column=5, end_row=rr, end_column=8)
        ws.cell(rr, 5, _safe_text(rtxt)).font = f_cell
        ws.row_dimensions[rr].height = 17
    ws.row_dimensions[13].height = 18
    ws.row_dimensions[18].height = 8

    # 行 19：表头 A:H
    headers = ["序号", "名称", col3_label, "单位", "数量", "单价", "总价", "备注"]
    for c, h in enumerate(headers, 1):
        cell = ws.cell(19, c, h)
        cell.font = f_bold
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = Border(left=thin_black, right=thin_black, top=med_black, bottom=med_black)
    ws.row_dimensions[19].height = 22

    # 行 20 起：明细 + 同名连续产品动态合并 B 列
    first_line_row = 20
    r = first_line_row
    merge_groups = []
    prev_name = None
    group_start = None

    for idx, ln in enumerate(lines, 1):
        nm = ln.get("name") or ""
        loc = c_part_location(ln)
        rmk = _c_remark(ln, show_desc=show_c_desc)

        ws.cell(r, 1, idx).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 2, _safe_text(nm)).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(r, 3, _safe_text(loc)).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(r, 4, _safe_text(ln.get("unit") or "套")).alignment = Alignment(horizontal="center", vertical="center")
        c_qty = ws.cell(r, 5, _effective_qty(ln))
        c_qty.number_format = "0.###"
        c_qty.alignment = Alignment(horizontal="center", vertical="center")
        c_up = ws.cell(r, 6, _num(ln.get("unit_price")))
        c_up.number_format = _money_fmt(ln.get("unit_price") or 0)
        c_up.alignment = Alignment(horizontal="center", vertical="center")
        c_tot = ws.cell(r, 7, f"=ROUND(F{r}*E{r},2)")
        c_tot.number_format = _money_fmt(ln.get("amount") or 0)
        c_tot.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r, 8, _safe_text(rmk)).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for c in range(1, 9):
            cell = ws.cell(r, c)
            cell.font = f_bold if c == 4 else (f_rmk if c == 8 else f_cell)
            cell.border = grid_border
        ws.row_dimensions[r].height = max(
            _est_row_height(nm, 12, 15, 24),
            _est_row_height(loc, 19, 15, 24),
            _est_row_height(rmk, 19, 14, 24),
        )

        if prev_name is not None and nm == prev_name:
            pass
        else:
            if group_start is not None and (r - 1) > group_start:
                merge_groups.append((group_start, r - 1))
            group_start = r
            prev_name = nm
        r += 1

    if group_start is not None and (r - 1) > group_start:
        merge_groups.append((group_start, r - 1))
    for s_row, e_row in merge_groups:
        for mr in range(s_row + 1, e_row + 1):
            ws.cell(mr, 2).value = None
        ws.merge_cells(start_row=s_row, start_column=2, end_row=e_row, end_column=2)
    last_line_row = max(first_line_row, r - 1)

    # 汇总行：合计 + （host_qty > 1 时）N台XX总计
    sum_row = r
    ws.cell(r, 6, "合计：").font = f_bold
    ws.cell(r, 6).alignment = Alignment(horizontal="right", vertical="center")
    c_set = ws.cell(r, 7, f"=SUM(G{first_line_row}:G{last_line_row})" if lines else 0.0)
    c_set.font = f_bold
    c_set.number_format = _money_fmt(totals.get("set_gross") or 0)
    c_set.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[r].height = 20
    r += 1

    if host_qty > 1:
        ws.cell(r, 6, f"{host_qty}{host_label}总计：").font = f_bold
        ws.cell(r, 6).alignment = Alignment(horizontal="right", vertical="center")
        c_all = ws.cell(r, 7, f"=G{sum_row}*{host_qty}")
        c_all.font = f_bold
        c_all.number_format = _money_fmt(totals.get("gross") or 0)
        c_all.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[r].height = 20
        r += 1

    # 人民币金额(大写)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=8)
    ws.cell(r, 1, "人民币金额(大写)：").font = f_cell
    ws.cell(r, 1).alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(r, 3, rmb_upper(totals.get("gross") or "0")).font = f_bold
    ws.cell(r, 3).alignment = Alignment(horizontal="left", vertical="center")
    for c in range(1, 9):
        ws.cell(r, c).border = Border(bottom=med_black)
    ws.row_dimensions[r].height = 20
    r += 1

    # 注 + 七条 Kelad 商务说明
    ws.cell(r, 1, "注：").font = f_bold
    ws.row_dimensions[r].height = 17
    r += 1
    notes = assemble_terms_bc(snap, "C")
    if snap.get("remark"):
        notes.append("备注：" + str(snap["remark"]))
    for idx, text in enumerate(notes, 1):
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=8)
        ws.cell(r, 1, idx).alignment = Alignment(horizontal="center", vertical="top")
        ws.cell(r, 1).font = f_cell
        ws.cell(r, 2, _safe_text(text)).alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        ws.cell(r, 2).font = f_cell
        ws.row_dimensions[r].height = _est_row_height(text, 72, 15, 17)
        r += 1

    # 右下公司名称及报价日期落款
    r += 3
    ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=8)
    ws.cell(r, 6, _safe_text(ent.get("name") or "")).font = f_cell
    ws.cell(r, 6).alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[r].height = 20
    r += 2
    ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=8)
    ws.cell(r, 6, _safe_text(snap.get("quote_date") or "")).font = f_cell
    ws.cell(r, 6).alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[r].height = 20

    _setup_print(ws, "H", r, "19:19")


_XLSX_BUILDERS = {
    "A": _build_xlsx_a,
    "B": _build_xlsx_b,
    "C": _build_xlsx_c,
}


def render_quote_xlsx(snap: dict, *, status: str = "DRAFT", snapshot_sha256: str = "") -> bytes:
    """将报价快照按公司模板（A/B/C）渲染为可线下编辑的 .xlsx 字节流。"""
    from .pdf import TEMPLATE_VERSION

    wb = Workbook()
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True

    tk = snap.get("template_key") or "A"
    builder = _XLSX_BUILDERS.get(tk, _build_xlsx_a)
    builder(wb, snap, status)

    totals = snap.get("totals") or {}
    host_qty = int(snap.get("host_qty") or 1)
    is_trial = bool(snap.get("trial"))

    # 隐藏元数据工作表 _ISH_META
    meta = wb.create_sheet(title="_ISH_META")
    meta.sheet_state = "hidden"
    meta.append(["key", "value"])
    for k, v in [
        ("quote_code", snap.get("code") or ""),
        ("version", str(snap.get("version") or 1)),
        ("template_key", tk),
        ("template_version", snap.get("template_version") or TEMPLATE_VERSION),
        ("status", status),
        ("is_trial", "1" if is_trial else "0"),
        ("pricing_policy", snap.get("pricing_policy") or ""),
        ("snapshot_sha256", snapshot_sha256),
        ("host_qty", str(host_qty)),
        ("set_gross", str(totals.get("set_gross") or "0.00")),
        ("total_net", str(totals.get("net") or "0.00")),
        ("total_tax", str(totals.get("tax") or "0.00")),
        ("total_gross", str(totals.get("gross") or "0.00")),
    ]:
        meta.append([k, v])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
