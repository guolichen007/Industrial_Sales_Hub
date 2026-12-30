"""Excel 标准模板导入：先预检（不写库）→ 再提交（事务、防重复）。不执行任何宏/公式。

R13.1：
- 业绩导入模板对齐「业绩台账」呈现字段（合同签订日期/所属公司/客户名称/项目名称/地区/行业/主机/产品名称/产品型号/单位/数量/内部金额/实际交付日期/公开简介），
  导入时自动生成对应 PerformanceItem 明细、匹配所属公司并收录下拉字典；
- 同时完整向后兼容旧版 12 列历史业绩模板（业绩名称*/年份*/地区/行业/供货产品/主机类型/主机厂/业主/投资方/内部金额/公开简介/合同/订单号）。
"""
import datetime
import hashlib
import io
import re
from decimal import Decimal, InvalidOperation

from openpyxl import Workbook, load_workbook

LEGACY_PERF_TEMPLATE = [
    "业绩名称*", "年份*", "地区", "行业", "供货产品", "主机类型", "主机厂", "业主", "投资方", "内部金额", "公开简介", "合同/订单号",
]

TEMPLATES = {
    "products": ["型号编码*", "型号*", "名称*", "类别*", "品牌", "单位", "税率", "参考未税单价", "技术说明", "参数(名称=值;…)"],
    "accounts": ["客户名称*", "业务身份(用、分隔)", "行业", "地区", "地址", "联系人", "部门", "职务", "手机"],
    "performances": [
        "合同签订日期", "所属公司", "客户名称", "项目名称", "地区", "行业", "主机",
        "产品名称", "产品型号", "单位", "数量", "内部金额", "实际交付日期", "公开简介",
    ],
}


def template_xlsx(kind) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = kind
    ws.append(TEMPLATES[kind])
    for i, _ in enumerate(TEMPLATES[kind], 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = 16
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        return v.date().isoformat()
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _parse_date_or_year(raw: str):
    """支持 YYYY-MM-DD / YYYY/M/D / YYYY.M.D / YYYY-MM / YYYY，返回 (year: int|None, date|None)。"""
    s = (raw or "").strip()
    if not s:
        return None, None
    s = s.replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-").replace(".", "-").strip("-")
    if re.fullmatch(r"\d{4}", s):
        y = int(s)
        return (y if 1990 <= y <= 2100 else None), None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        if not (1990 <= y <= 2100):
            return None, None
        try:
            dt_val = datetime.date(y, mo, d) if m.group(3) else None
            return y, dt_val
        except ValueError:
            return None, None
    return None, None


def _is_legacy_perf_header(header):
    norm = [h.rstrip("*") for h in header[: len(LEGACY_PERF_TEMPLATE)]]
    return norm == [h.rstrip("*") for h in LEGACY_PERF_TEMPLATE]


def _match_entity(raw_name: str, entities):
    s = (raw_name or "").strip().lower()
    if not s:
        return None
    def _cands(e):
        cands = [e.code, e.template_key, e.short_name, e.name]
        if e.template_key == "A":
            cands += ["博恩特", "波恩特", "bolenteck"]
        elif e.template_key == "B":
            cands += ["孚尔德", "field"]
        elif e.template_key == "C":
            cands += ["科莱德", "科莱徳", "kelad"]
        return [(c or "").strip().lower() for c in cands if (c or "").strip()]

    for e in entities:
        if s in _cands(e):
            return e
    if len(s) >= 2:
        for e in entities:
            if any(s in c or c in s for c in _cands(e) if len(c) >= 2):
                return e
    return None


def read_rows(kind, data: bytes):
    # data_only=True：只读缓存值，不计算公式；read_only 模式下不加载 VBA
    import zipfile

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError, TypeError) as e:
        raise ValueError(f"无法读取该 xlsx 文件（文件损坏或不是标准 Excel）：{type(e).__name__}")
    if not wb.worksheets:
        raise ValueError("工作簿中没有工作表")
    ws = wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    header = [_cell(x) for x in next(it, [])]

    expected = TEMPLATES[kind]
    is_legacy_perf = False
    if kind == "performances" and _is_legacy_perf_header(header):
        expected = LEGACY_PERF_TEMPLATE
        is_legacy_perf = True
    elif kind == "performances":
        # 允许简洁版 12 列（不含末尾可选“实际交付日期/公开简介”）或完整 14 列
        min_cols = 12
        norm_hdr = [h.rstrip("*") for h in header]
        norm_exp = [h.rstrip("*") for h in expected]
        if len(norm_hdr) < min_cols or norm_hdr[:min_cols] != norm_exp[:min_cols]:
            raise ValueError("表头与标准模板不一致，请下载最新模板。期望：" + " | ".join(expected))
    else:
        if [h.rstrip("*") for h in header[: len(expected)]] != [h.rstrip("*") for h in expected]:
            raise ValueError("表头与标准模板不一致，请下载最新模板。期望：" + " | ".join(expected))

    rows = []
    for idx, r in enumerate(it, start=2):
        vals = [_cell(x) for x in list(r)[: len(expected)]]
        vals += [""] * (len(expected) - len(vals))
        if not any(vals):
            continue
        item = {"row": idx, "values": vals}
        if is_legacy_perf:
            item["legacy"] = True
        rows.append(item)
        if len(rows) > 5000:
            raise ValueError("单次最多导入 5000 行")
    return rows


def _dec(s, field, errs, default=None, max_value=Decimal("999999999999.99")):
    if s == "":
        return default
    try:
        d = Decimal(s.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip())
    except InvalidOperation:
        errs.append(f"{field} 不是有效数字")
        return default
    if not d.is_finite() or d < 0 or d > max_value:
        errs.append(f"{field} 数值无效或超出范围")
        return default
    return d


def validate(kind, rows):
    """返回带行号的预检结果：status ∈ new / duplicate / error"""
    from apps.organizations.models import Account, LegalEntity, normalize_name
    from apps.performances.models import Performance
    from apps.products.models import Product

    entities = list(LegalEntity.objects.all()) if kind == "performances" else []
    seen = set()
    out = []
    for r in rows:
        v, errs, key = r["values"], [], None
        if kind == "products":
            sku, model, name, cat = v[0], v[1], v[2], v[3]
            for f, x in [("型号编码", sku), ("型号", model), ("名称", name), ("类别", cat)]:
                if not x:
                    errs.append(f"{f} 必填")
            tax = _dec(v[6], "税率", errs, Decimal("0.13"), max_value=Decimal("100"))
            if tax is not None and tax >= 1:
                tax = tax / 100
            if tax is not None and tax >= 1:
                errs.append("税率 超出范围")
            _dec(v[7], "参考未税单价", errs, Decimal("0"))
            for i, lim in ((0, 60), (1, 80), (2, 100), (3, 40), (4, 40), (5, 10)):
                if len(v[i]) > lim:
                    errs.append(f"第 {i + 1} 列超过 {lim} 字")
            key = sku.lower()
            dup = Product.objects.filter(sku__iexact=sku).exists() if sku else False
        elif kind == "accounts":
            if not v[0]:
                errs.append("客户名称 必填")
            if len(v[0]) > 150:
                errs.append("客户名称 超过 150 字")
            key = normalize_name(v[0])
            dup = Account.objects.filter(normalized_name=key).exists() if key else False
        elif r.get("legacy") or len(v) == len(LEGACY_PERF_TEMPLATE):
            if not v[0]:
                errs.append("业绩名称 必填")
            if not v[1].isdigit() or not (1990 <= int(v[1] or 0) <= 2100):
                errs.append("年份 应为四位数字")
            _dec(v[9], "内部金额", errs)
            if len(v[0]) > 150:
                errs.append("业绩名称 超过 150 字")
            key = "|".join([v[0], v[1], v[11]]).lower()
            dup = Performance.objects.filter(import_key=hashlib.sha1(key.encode()).hexdigest()).exists()
        else:
            # R13.1 新版台账对齐模板：
            # 0合同签订日期, 1所属公司, 2客户名称, 3项目名称, 4地区, 5行业, 6主机, 7产品名称, 8产品型号, 9单位, 10数量, 11内部金额, 12实际交付日期, 13公开简介
            v = list(v) + [""] * max(0, 14 - len(v))
            signed_raw, comp, cust, proj, region, ind, mach, prod_name, prod_model, unit, qty_s, amt_s, deliv_raw, _pub = v[:14]
            if not any([cust, proj, prod_name]):
                errs.append("客户名称、项目名称、产品名称至少填写一项")
            if signed_raw:
                yr, _dt = _parse_date_or_year(signed_raw)
                if yr is None:
                    errs.append("合同签订日期格式应为 YYYY-MM-DD 或四位年份")
            if comp and not _match_entity(comp, entities):
                errs.append(f"未识别所属公司「{comp}」（支持博恩特/孚尔德/FIELD/科莱德）")
            if qty_s:
                q_val = _dec(qty_s, "数量", errs)
                if q_val is not None and q_val <= 0:
                    errs.append("数量 必须大于 0")
            _dec(amt_s, "内部金额", errs)
            if deliv_raw:
                _, d_dt = _parse_date_or_year(deliv_raw)
                if d_dt is None:
                    errs.append("实际交付日期格式应为 YYYY-MM-DD")
            if len(proj) > 150:
                errs.append("项目名称 超过 150 字")
            key = "|".join(["v2", signed_raw, comp, cust, proj, prod_name, prod_model, qty_s, amt_s]).lower()
            dup = Performance.objects.filter(import_key=hashlib.sha1(key.encode()).hexdigest()).exists()
        if key and key in seen:
            errs.append("与本文件前面的行重复")
        seen.add(key)
        status = "error" if errs else ("duplicate" if dup else "new")
        out.append({**r, "status": status, "errors": errs})
    summary = {s: sum(1 for x in out if x["status"] == s) for s in ("new", "duplicate", "error")}
    summary["total"] = len(out)
    return out, summary


def commit(kind, rows, user):
    from django.utils import timezone

    from apps.organizations.models import Account, BusinessOption, Contact, LegalEntity, ensure_business_option, normalize_name
    from apps.performances.models import Performance, PerformanceItem
    from apps.products.models import Product, ProductCategory

    entities = list(LegalEntity.objects.all()) if kind == "performances" else []
    supply_opts = list(BusinessOption.objects.filter(kind="SUPPLY_TYPE", active=True)) if kind == "performances" else []
    created = skipped = 0
    for r in rows:
        if r["status"] != "new":
            skipped += 1
            continue
        v = r["values"]
        if kind == "products":
            from apps.products.services import create_product

            if v[0] and Product.objects.filter(sku__iexact=v[0]).exists():
                skipped += 1
                continue
            cat, _ = ProductCategory.objects.get_or_create(name=v[3])
            tax = Decimal(v[6].replace(",", "")) if v[6] else Decimal("0.13")
            if tax >= 1:
                tax = tax / 100
            params = []
            for i, kv in enumerate(x for x in v[9].replace("；", ";").split(";") if x.strip()):
                k, _, val = kv.partition("=")
                params.append({"key": f"p{i + 1}", "label": k.strip()[:40], "value": val.strip()[:120], "unit": ""})
            create_product(
                {
                    "sku": v[0], "model": v[1], "name": v[2], "category": cat, "brand": v[4],
                    "unit": v[5] or "台", "tax_rate": tax,
                    "base_price": Decimal(v[7].replace(",", "")) if v[7] else Decimal("0"),
                    "technical_desc": v[8], "params": params,
                },
                user,
            )
            if v[4]:
                ensure_business_option("BRAND", v[4])
        elif kind == "accounts":
            if Account.objects.filter(normalized_name=normalize_name(v[0])).exists():
                skipped += 1
                continue
            a = Account.objects.create(name=v[0], kinds=[x for x in v[1].replace("/", "、").split("、") if x], industry=v[2], region=v[3], address=v[4], created_by=user)
            ensure_business_option("INDUSTRY", v[2])
            ensure_business_option("REGION", v[3])
            if v[5]:
                Contact.objects.create(account=a, name=v[5], department=v[6], position=v[7], mobile=v[8])
        elif r.get("legacy") or len(v) == len(LEGACY_PERF_TEMPLATE):
            ik = hashlib.sha1("|".join([v[0], v[1], v[11]]).lower().encode()).hexdigest()
            if Performance.objects.filter(import_key=ik).exists():
                skipped += 1
                continue
            Performance.objects.create(
                source="IMPORT", status="PENDING", title=v[0], year=int(v[1]), region=v[2], industry=v[3],
                product_summary=v[4], machine_type=v[5], host_maker=v[6], owner_org=v[7], investor=v[8],
                internal_amount=Decimal(v[9].replace(",", "")) if v[9] else None,
                public_summary=v[10], remark=f"导入；合同/订单号：{v[11]}" if v[11] else "导入",
                import_key=ik, created_by=user,
            )
        else:
            v = list(v) + [""] * max(0, 14 - len(v))
            signed_raw, comp, cust, proj, region, ind, mach, prod_name, prod_model, unit, qty_s, amt_s, deliv_raw, pub = v[:14]
            ik = hashlib.sha1("|".join(["v2", signed_raw, comp, cust, proj, prod_name, prod_model, qty_s, amt_s]).lower().encode()).hexdigest()
            if Performance.objects.filter(import_key=ik).exists():
                skipped += 1
                continue
            yr, signed_dt = _parse_date_or_year(signed_raw)
            if yr is None:
                yr = timezone.localdate().year
            _, deliv_dt = _parse_date_or_year(deliv_raw)
            ent = _match_entity(comp, entities)
            amt = Decimal(amt_s.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip()) if amt_s else None
            summary_prod = " ".join(x for x in [prod_name, prod_model] if x)[:300]
            perf = Performance.objects.create(
                source="IMPORT", status="PENDING",
                title=proj[:150], year=yr, signed_on=signed_dt,
                legal_entity=ent, customer_name=cust[:150],
                region=region[:60], industry=ind[:60], machine_type=mach[:60],
                product_summary=summary_prod, internal_amount=amt,
                public_summary=pub, remark="Excel 导入", import_key=ik, created_by=user,
            )
            if prod_name or prod_model:
                qty_val = Decimal(qty_s.replace(",", "").replace("，", "").strip()) if qty_s else Decimal("1")
                unit_val = (unit or "台")[:20]
                matched_so = next((o for o in supply_opts if o.name in prod_name or prod_name in o.name), None)
                PerformanceItem.objects.create(
                    performance=perf,
                    supply_option=matched_so,
                    supply_type=matched_so.name if matched_so else prod_name[:40],
                    name=(prod_name or prod_model)[:120],
                    model=prod_model[:120],
                    qty=qty_val,
                    unit=unit_val,
                    actual_delivery_date=deliv_dt,
                    created_by=user,
                )
                ensure_business_option("UNIT", unit_val)
            ensure_business_option("REGION", region)
            ensure_business_option("INDUSTRY", ind)
            ensure_business_option("MACHINE_TYPE", mach)
        created += 1
    return {"created": created, "skipped": skipped}
