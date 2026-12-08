"""R03-03：报价单 Excel 导出（openpyxl）。

唯一数据来源：
- 已冻结版本：QuoteRevision.snapshot；
- 草稿版本：build_snapshot(rev)。

公式严格遵守 R02 GROSS_FINAL_V1 舍入口径：
- 每行单套含税金额 = ROUND(数量 * 乘数 * 含税单价, 2)
- 整单含税总额 = SUM(单套行金额) * 整单台数
同时写入隐藏元数据表 _ISH_META 记录报价编号、版本、状态与来源快照 SHA256。
"""
import io
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from apps.common.money import D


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


def render_quote_xlsx(snap: dict, *, status: str = "DRAFT", snapshot_sha256: str = "") -> bytes:
    """将报价快照渲染为可线下编辑的 .xlsx 字节流。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "报价单"

    ent = snap.get("legal_entity") or {}
    rec = snap.get("recipient") or {}
    rc = snap.get("recipient_contact") or {}
    proj = snap.get("project") or {}
    sender = snap.get("sender") or {}
    totals = snap.get("totals") or {}
    lines = snap.get("lines") or []
    host_qty = int(snap.get("host_qty") or 1)
    host_label = snap.get("host_label") or "台"
    is_draft = status != "GENERATED"
    is_trial = bool(snap.get("trial"))
    gross_final = snap.get("pricing_policy") == "GROSS_FINAL_V1"

    thin = Side(style="thin", color="C9D1D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor="10263B")
    sub_fill = PatternFill("solid", fgColor="EDF2F7")
    title_font = Font(name="Microsoft YaHei", size=14, bold=True, color="10263B")
    bold_font = Font(name="Microsoft YaHei", size=10, bold=True)
    hdr_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    norm_font = Font(name="Microsoft YaHei", size=10)
    warn_font = Font(name="Microsoft YaHei", size=10, bold=True, color="B03030")

    # 1. 抬头与状态标识
    ws.merge_cells("A1:K1")
    ws["A1"] = _safe_text(ent.get("name") or "")
    ws["A1"].font = title_font
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 24

    status_tag = "【草稿 · 非正式报价】" if is_draft else ("【试用 · 模板未签收】" if is_trial else f"【已冻结版本 V{snap.get('version', 1)}】")
    ws.merge_cells("A2:K2")
    ws["A2"] = _safe_text(f"{ent.get('quote_title') or '报价单'}  {status_tag}")
    ws["A2"].font = warn_font if (is_draft or is_trial) else bold_font
    ws["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    # 2. 基本信息区
    meta_rows = [
        ("报价编号", snap.get("code") or "", "版本", f"V{snap.get('version', 1)}", "报价日期", snap.get("quote_date") or ""),
        ("接收客户", rec.get("name") or "", "联系人", " ".join(x for x in [rc.get("name"), rc.get("position")] if x), "有效期", f"{snap.get('valid_days', 30)} 天"),
        ("项目名称", proj.get("name") or "", "项目编号", proj.get("code") or "", "币种", ent.get("currency_label") or "人民币 CNY"),
        ("发件人", sender.get("name") or "", "联系电话", sender.get("phone") or sender.get("mobile") or ent.get("phone") or "", "发件邮箱", sender.get("email") or ent.get("email") or ""),
        ("交货期", snap.get("delivery_terms") or "", "付款方式", snap.get("payment_terms") or "", "质保期", snap.get("warranty") or ""),
    ]
    r = 4
    for a, b, c, d, e, f_val in meta_rows:
        ws.cell(r, 1, a).font = bold_font
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
        ws.cell(r, 2, _safe_text(b)).font = norm_font
        ws.cell(r, 5, c).font = bold_font
        ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=7)
        ws.cell(r, 6, _safe_text(d)).font = norm_font
        ws.cell(r, 8, e).font = bold_font
        ws.merge_cells(start_row=r, start_column=9, end_row=r, end_column=11)
        ws.cell(r, 9, _safe_text(f_val)).font = norm_font
        for col in range(1, 12):
            ws.cell(r, col).border = border
        r += 1

    # 3. 明细表头
    r += 1
    headers = [
        "项号", "产品型号", "产品名称", "技术规格与参数", "数量", "乘数", "单位",
        "含税单价" if gross_final else "单价",
        "税率",
        "单套含税金额" if gross_final else "单套行金额",
        "备注",
    ]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(r, col, h)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    ws.row_dimensions[r].height = 22
    header_row = r
    first_line_row = r + 1

    for idx, ln in enumerate(lines, 1):
        r += 1
        params = "；".join(f"{p.get('label', '')}：{p.get('value', '')}{p.get('unit') or ''}" for p in (ln.get("params_shown") or []))
        spec = "；".join(x for x in [ln.get("description") or "", params] if x)
        ws.cell(r, 1, idx).alignment = Alignment(horizontal="center")
        ws.cell(r, 2, _safe_text(ln.get("model") or ""))
        ws.cell(r, 3, _safe_text(ln.get("name") or ""))
        ws.cell(r, 4, _safe_text(spec))
        ws.cell(r, 5, _num(ln.get("qty"))).number_format = "0.###"
        ws.cell(r, 6, _num(ln.get("multiplier") or 1)).number_format = "0.###"
        ws.cell(r, 7, _safe_text(ln.get("unit") or "台")).alignment = Alignment(horizontal="center")
        ws.cell(r, 8, _num(ln.get("unit_price"))).number_format = "#,##0.00"
        ws.cell(r, 9, _num(ln.get("tax_rate"))).number_format = "0.00%"
        if gross_final:
            # 严格遵循 R02 GROSS_FINAL_V1：先舍入单套含税行金额到分
            ws.cell(r, 10, f"=ROUND(E{r}*F{r}*H{r},2)").number_format = "#,##0.00"
        else:
            ws.cell(r, 10, _num(ln.get("amount"))).number_format = "#,##0.00"
        ws.cell(r, 11, _safe_text(ln.get("note") or ln.get("remark") or ""))
        for col in range(1, 12):
            c = ws.cell(r, col)
            c.font = norm_font
            c.border = border

    last_line_row = r

    # 4. 合计区（含整单台数）
    r += 1
    set_sum_row = r
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
    ws.cell(r, 1, "单套含税合计" if gross_final else "单套合计").alignment = Alignment(horizontal="right")
    ws.cell(r, 1).font = bold_font
    if lines and gross_final:
        ws.cell(r, 10, f"=SUM(J{first_line_row}:J{last_line_row})").number_format = "#,##0.00"
    else:
        ws.cell(r, 10, _num(totals.get("set_gross"))).number_format = "#,##0.00"
    ws.cell(r, 10).font = bold_font
    for col in range(1, 12):
        ws.cell(r, col).fill = sub_fill
        ws.cell(r, col).border = border

    r += 1
    hq_row = r
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
    ws.cell(r, 1, f"整单台数（{host_label}）").alignment = Alignment(horizontal="right")
    ws.cell(r, 1).font = bold_font
    ws.cell(r, 10, host_qty).number_format = "0"
    ws.cell(r, 10).font = bold_font
    for col in range(1, 12):
        ws.cell(r, col).border = border

    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
    ws.cell(r, 1, "整单未税合计（后端权威值）").alignment = Alignment(horizontal="right")
    ws.cell(r, 1).font = norm_font
    ws.cell(r, 10, _num(totals.get("net"))).number_format = "#,##0.00"
    ws.cell(r, 10).font = norm_font
    for col in range(1, 12):
        ws.cell(r, col).border = border

    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
    ws.cell(r, 1, "整单税额（后端权威值）").alignment = Alignment(horizontal="right")
    ws.cell(r, 1).font = norm_font
    ws.cell(r, 10, _num(totals.get("tax"))).number_format = "#,##0.00"
    ws.cell(r, 10).font = norm_font
    for col in range(1, 12):
        ws.cell(r, col).border = border

    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
    ws.cell(r, 1, "整单含税总额").alignment = Alignment(horizontal="right")
    ws.cell(r, 1).font = bold_font
    if lines and gross_final:
        ws.cell(r, 10, f"=J{set_sum_row}*J{hq_row}").number_format = "#,##0.00"
    else:
        ws.cell(r, 10, _num(totals.get("gross"))).number_format = "#,##0.00"
    ws.cell(r, 10).font = bold_font
    for col in range(1, 12):
        ws.cell(r, col).fill = sub_fill
        ws.cell(r, col).border = border

    # 5. 商务条款
    r += 2
    ws.cell(r, 1, "商务条款与备注").font = bold_font
    terms_lines = [x.strip() for x in (snap.get("terms") or "").splitlines() if x.strip()]
    if snap.get("remark"):
        terms_lines.append("备注：" + str(snap["remark"]))
    for tline in terms_lines:
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=11)
        ws.cell(r, 1, _safe_text(tline)).font = norm_font

    # 列宽与冻结
    widths = [8, 18, 22, 34, 10, 10, 8, 14, 10, 16, 20]
    for idx, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.freeze_panes = f"A{header_row + 1}"

    # 6. 隐藏元数据工作表
    meta = wb.create_sheet(title="_ISH_META")
    meta.sheet_state = "hidden"
    meta.append(["key", "value"])
    for k, v in [
        ("quote_code", snap.get("code") or ""),
        ("version", str(snap.get("version") or 1)),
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
