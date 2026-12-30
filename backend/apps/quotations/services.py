"""报价领域服务：金额计算、快照冻结、PDF 生成、新版本复制。

并发规则（V2.1，L2-1）：
- 所有写操作都在请求级事务内（WriteTransactionMiddleware），并按固定顺序加锁：Quote → QuoteRevision；
- 加锁后重新读取状态并校验 DRAFT，杜绝“先检查后写入”的竞态；
- 草稿携带 lock_version，客户端可传 expected_version 做乐观并发防覆盖；
- 生成 PDF：至多成功一次；失败时整个事务回滚，草稿保持原样，并在独立事务记录 last_error。
"""
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.common.errors import BusinessError
from apps.common.money import D, gross_final_line, line_amounts, totals
from apps.common.pdfkit import canonical_json, read_private, sha256_bytes, store_private

from .models import Quote, QuoteLine, QuotePreset, QuotePresetUse, QuotePresetVersion, QuoteRevision
from .pdf import TEMPLATE_VERSION, render_quote_pdf

SNAPSHOT_SCHEMA = 4  # R02-03：最终含税口径（旧 schema 3 快照原样读取，不重算）


def compute_totals(lines, host_qty=1):
    """单套（明细）合计与整单总计。整单总计 = 单套合计 × 整单台数（单套金额已逐行舍入到分，乘以整数台数不产生新的舍入）。

    返回 dict：set_net/set_tax/set_gross（单套）、net/tax/gross（整单）。舍入口径待财务签收（见模板签收文档）。
    """
    set_net, set_tax, set_gross = totals([{"line_net": l.line_net, "line_tax": l.line_tax} for l in lines])
    hq = int(host_qty or 1)
    if hq < 1:
        raise BusinessError("整单台数至少为 1", code="bad_host_qty")
    return {"set_net": set_net, "set_tax": set_tax, "set_gross": set_gross, "net": set_net * hq, "tax": set_tax * hq, "gross": set_gross * hq}


def inquiry_status_for(quotes):
    """R02-01 遗留兼容：询价登记已废止，本函数仅为历史已关联询价的报价做状态维护（迁移 0005 复用）。"""
    live = [q for q in quotes if q.status != "CANCELLED"]
    if any(q.sent_at or q.status in ("SENT", "ACCEPTED") for q in live):
        return "QUOTED"
    return "QUOTING" if live else "OPEN"


def sync_inquiry_status(inquiry):
    """按关联报价重算询价状态；人工“已关闭”的询价保持不变。"""
    if inquiry is None or inquiry.status == "CLOSED":
        return
    new = inquiry_status_for(list(inquiry.quotes.all()))
    if new != inquiry.status:
        inquiry.status = new
        inquiry.save(update_fields=["status", "updated_at"])


def next_quote_code_for(entity):
    """R02-03：PREFIX-YYYY-NNNNN（主体独立事务序列；前缀空时回退主体 code）。
    行锁 + 唯一约束防并发重复编号；允许间断、不复用已取消编号。"""
    from apps.organizations.models import DocumentSequence

    prefix = (entity.quote_prefix or entity.code or "QT").strip().upper()
    year = timezone.localdate().year
    for _ in range(3):
        try:
            with transaction.atomic():
                seq, _created = DocumentSequence.objects.select_for_update().get_or_create(doc_kind="QUOTE", legal_entity_id=entity.id, year=year)
                seq.value += 1
                seq.save(update_fields=["value"])
            return f"{prefix}-{year}-{seq.value:05d}"
        except IntegrityError:
            continue
    raise BusinessError("编号生成冲突，请重试。", code="code_conflict")


def next_quote_code():
    """历史兼容入口（迁移/旧测试）：全局 QT-年-流水。新报价统一走 next_quote_code_for。"""
    year = timezone.localdate().year
    prefix = f"QT-{year}-"
    last = Quote.objects.filter(code__startswith=prefix).order_by("-code").values_list("code", flat=True).first()
    n = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


def recalc_line(line: QuoteLine, price_basis="NET", pricing_policy=None):
    if pricing_policy == QuoteRevision.PRICING_GROSS_FINAL:
        # R02-03：最终含税单价（折扣已一次性并入）；旧 discount_rate 字段保持 0，不二次扣除
        qty = D(line.qty) * D(line.multiplier or 1)
        line.line_net, line.line_tax, line.line_gross = gross_final_line(qty, line.unit_price, line.tax_rate)
        return
    qty = D(line.qty) * D(line.multiplier or 1)
    line.line_net, line.line_tax, line.line_gross = line_amounts(qty, line.unit_price, line.tax_rate, line.discount_rate, price_basis=price_basis)


def recalc_revision(rev: QuoteRevision, save=True):
    lines = list(QuoteLine.objects.filter(revision_id=rev.pk).order_by("sort", "id"))
    for ln in lines:
        recalc_line(ln, rev.price_basis, rev.pricing_policy)
        if save:
            ln.save(update_fields=["line_net", "line_tax", "line_gross"])
    t = compute_totals(lines, rev.host_qty)
    rev.total_net, rev.total_tax, rev.total_gross = t["net"], t["tax"], t["gross"]
    if save:
        rev.save(update_fields=["total_net", "total_tax", "total_gross"])
    return rev


def ensure_editable(rev: QuoteRevision):
    if rev.status != QuoteRevision.DRAFT:
        raise BusinessError("该版本已生成并冻结，不能修改；请创建新版本。", code="revision_frozen")


def lock_revision_for_edit(rev_id: int, expected_version=None) -> QuoteRevision:
    """固定锁顺序 Quote → Revision；加锁后校验草稿状态与乐观并发版本。"""
    quote_id = QuoteRevision.objects.filter(pk=rev_id).values_list("quote_id", flat=True).first()
    if quote_id is None:
        raise BusinessError("报价版本不存在", code="not_found", http_status=404)
    quote = Quote.objects.select_for_update().get(pk=quote_id)
    rev = QuoteRevision.objects.select_for_update(of=("self",)).select_related("quote__legal_entity").get(pk=rev_id)
    ensure_editable(rev)
    if quote.status == "CANCELLED":
        raise BusinessError("报价已取消，不能再修改或生成。", code="cancelled")
    if expected_version not in (None, "") and int(expected_version) != rev.lock_version:
        raise BusinessError("该草稿已被其他人修改，请刷新后再保存。", code="stale_version")
    return rev


def bump(rev: QuoteRevision):
    QuoteRevision.objects.filter(pk=rev.pk).update(lock_version=rev.lock_version + 1)
    rev.lock_version += 1


def _s(v):
    return format(v, "f") if v is not None else None


def build_snapshot(rev: QuoteRevision) -> dict:
    lines = list(QuoteLine.objects.filter(revision_id=rev.pk).order_by("sort", "id"))
    for ln in lines:
        recalc_line(ln, rev.price_basis, rev.pricing_policy)
    return build_snapshot_from(rev, lines)


def _qty_text(ln):
    q = format(D(ln.qty).normalize(), "f")
    if ln.multiplier and D(ln.multiplier) != 1:
        return f"{q}×{format(D(ln.multiplier).normalize(), 'f')}"
    return q


def build_snapshot_from(rev: QuoteRevision, line_objs, trial=False, signoff=None) -> dict:
    """冻结快照（schema 4，R02-03）：PDF 的唯一输入。金额全部为后端 Decimal 结果的字符串；模板只排版。"""
    q = rev.quote
    ent = q.legal_entity
    gross_final = rev.pricing_policy == QuoteRevision.PRICING_GROSS_FINAL
    gross_basis = gross_final or rev.price_basis == "GROSS"
    lines = []
    line_objs = list(line_objs)
    for ln in line_objs:
        visible = set(ln.visible_param_keys or [])
        shown = [{"key": p.get("key"), "label": p.get("label"), "value": p.get("value"), "unit": p.get("unit", "")} for p in (ln.params or []) if p.get("key") in visible]
        note = ln.remark or ""
        # R02-03：新口径不附加“优惠 X%”与内部原价——折扣是一次性内部改价，对外只见最终含税单价
        if not gross_final and D(ln.discount_rate or 0) > 0:
            pct = format((D(ln.discount_rate) * 100).normalize(), "f")
            note = "；".join(x for x in [note, f"优惠：{pct}%"] if x)
        lines.append({
            "model": ln.model, "part_location": ln.part_location or "", "name": ln.name, "brand": ln.brand, "description": ln.description,
            "supply_option_id": ln.supply_option_id, "supply_type": ln.supply_type or "",
            "price_confirmed": bool(ln.price_confirmed),
            "params_shown": shown, "unit": ln.unit, "qty": _s(ln.qty), "multiplier": _s(ln.multiplier), "qty_total": _qty_text(ln), "unit_price": _s(ln.unit_price),
            "tax_rate": _s(ln.tax_rate), "discount_rate": _s(ln.discount_rate),
            "line_net": _s(ln.line_net), "line_tax": _s(ln.line_tax), "line_gross": _s(ln.line_gross),
            # 明细“总价”列显示的金额：含税单价口径为含税额；未税单价口径为未税额（合计区另列税额与含税合计）
            "amount": _s(ln.line_gross if gross_basis else ln.line_net),
            "remark": ln.remark, "note": note, "product_id": ln.product_id,
        })
    t = compute_totals(line_objs, rev.host_qty)
    c = q.recipient_contact
    u = rev.created_by
    brands = list(dict.fromkeys(ln.brand for ln in line_objs if ln.brand))
    return {
        "schema": SNAPSHOT_SCHEMA,
        "code": rev.code,
        "version": rev.version,
        "template_key": ent.template_key,
        "template_version": TEMPLATE_VERSION,
        "trial": bool(trial),
        "signoff": signoff,
        "price_basis": rev.price_basis,
        "pricing_policy": rev.pricing_policy,
        "show_tax_breakdown": (not gross_basis) or bool(ent.show_tax_columns),
        "legal_entity": {k: getattr(ent, k) for k in ["code", "name", "short_name", "name_en", "address", "address_en", "website", "phone", "fax", "email", "tax_no", "bank_name", "bank_account",
                                                       "footer_note", "quote_title", "intro_text", "show_tax_columns", "currency_label", "logo_key", "logo_sha256", "stamp_key", "stamp_sha256", "layout_config",
                                                       "default_terms", "default_valid_days", "default_delivery_terms", "default_payment_terms", "default_warranty"]},
        "layout_config": dict(ent.layout_config or {}),
        "recipient": {"id": q.recipient_id, "name": q.recipient.name},
        "recipient_contact": {"name": c.name, "position": c.position, "mobile": c.mobile, "phone": c.phone, "email": c.email} if c else None,
        # R02-03：对外发件人 = 本版本覆盖值 → 主体默认 → （历史兼容）创建者；与实际操作者审计字段分离
        "sender": {"name": rev.sender_name or ent.default_sender_name or (u.name if u else ""),
                   "phone": rev.sender_phone or ent.default_sender_phone or (u.phone if u else ""),
                   "mobile": rev.sender_phone or ent.default_sender_phone or (u.phone if u else ""),
                   "email": rev.sender_email or ent.default_sender_email or (u.email if u else "")},
        # R02-02：项目可空——快照保持兼容 shape（模板打印空白，不出现 None/“未关联项目”对外文本）
        "project": {"id": q.project_id, "code": q.project.code if q.project_id else "", "name": q.project.name if q.project_id else ""},
        "title": q.title,
        "quote_date": rev.quote_date.isoformat(),
        "valid_days": rev.valid_days,
        "delivery_terms": rev.delivery_terms,
        "payment_terms": rev.payment_terms,
        "warranty": rev.warranty,
        "terms": rev.terms,
        "remark": rev.remark,
        "reference": {"copper": rev.ref_copper_price, "fx": rev.ref_exchange_rate, "valid_until": rev.ref_valid_until.isoformat() if rev.ref_valid_until else "", "note": rev.ref_note},
        "brand_summary": "、".join(brands),
        "host_qty": rev.host_qty,
        "host_label": rev.host_label,
        "show_upper_amount": rev.show_upper_amount,
        "prepared_by": (u.name if u else ""),
        "lines": lines,
        "totals": {k: _s(v) for k, v in t.items()},
    }


class PdfFailed(Exception):
    def __init__(self, rev_id, message):
        super().__init__(message)
        self.rev_id = rev_id
        self.message = message


def signoff_state(ent):
    """(是否已签收, 签收摘要)。按“模板 + 模板版本 + 主体关键配置”判断。"""
    so = ent.current_signoff(TEMPLATE_VERSION)
    if not so:
        return False, None
    return True, {"id": so.id, "by": so.signed_by.name, "at": so.signed_at.isoformat(timespec="seconds"), "template_version": so.template_version}


def generate_revision(rev_id: int, user, trial: bool = False) -> QuoteRevision:
    """生成 PDF 并冻结版本：至多成功一次；失败不留下半状态。

    顺序：加锁 → 内存中重算并构建快照（不写库）→ 渲染 PDF → 成功后才写入行金额、快照、文件与状态。
    渲染失败：只在同一事务里记录 last_error 并抛出 PdfFailed，由视图返回 500 并提交这条错误记录（草稿内容不变）。
    （不能用第二个数据库连接去写同一行：该行已被本事务 FOR UPDATE 锁住，会无限等待。）
    """
    failed = None
    with transaction.atomic():
        rev = lock_revision_for_edit(rev_id)
        rev = QuoteRevision.objects.select_related("quote__legal_entity", "quote__recipient", "quote__project", "quote__recipient_contact", "created_by").get(pk=rev.pk)
        lines_mem = list(QuoteLine.objects.filter(revision_id=rev.pk).order_by("sort", "id"))
        if not lines_mem:
            raise BusinessError("报价至少需要一行产品。", code="empty_quote")
        from apps.organizations.models import LegalEntity

        ent = LegalEntity.objects.select_for_update().get(pk=rev.quote.legal_entity_id)  # 与签收/撤销互斥（P2：避免撤销瞬间生成正式版本）
        signed, so = signoff_state(ent)
        if not signed and not trial:
            raise BusinessError("该出具主体的报价模板（当前模板版本）尚未经部门负责人签收：只能生成带“试用”水印的试用报价。", code="template_unsigned", http_status=409)
        if signed and trial:
            raise BusinessError("该模板已签收，请直接生成正式 PDF（不再提供试用生成）。", code="already_signed")
        is_trial = not signed
        if not is_trial:
            unconfirmed = [i for i, ln in enumerate(lines_mem, 1) if not ln.price_confirmed]
            if unconfirmed:
                raise BusinessError(
                    f"第 {', '.join(map(str, unconfirmed))} 行尚未确认单价：请录入最终含税单价或明确确认零价后再生成正式 PDF。",
                    code="unconfirmed_price",
                    http_status=400,
                )
            if ent.template_key == "C":
                missing_loc = [i for i, ln in enumerate(lines_mem, 1) if not (ln.part_location or "").strip()]
                if missing_loc:
                    raise BusinessError(
                        f"科莱德模板（C）第 {', '.join(map(str, missing_loc))} 行尚未填写润滑部位，请补充后再生成正式 PDF。",
                        code="part_location_required",
                        http_status=400,
                    )
        for ln in lines_mem:
            recalc_line(ln, rev.price_basis, rev.pricing_policy)
        t = compute_totals(lines_mem, rev.host_qty)
        rev.total_net, rev.total_tax, rev.total_gross = t["net"], t["tax"], t["gross"]
        snap = build_snapshot_from(rev, lines_mem, trial=is_trial, signoff=so)
        try:
            pdf = render_quote_pdf(snap)
        except Exception as e:  # noqa: BLE001
            failed = str(e)[:300] or type(e).__name__
            QuoteRevision.objects.filter(pk=rev.pk).update(last_error=failed)
        if failed is None:
            for ln in lines_mem:
                ln.save(update_fields=["line_net", "line_tax", "line_gross"])
            key = store_private("quotes", pdf)
            rev.snapshot = snap
            rev.snapshot_sha256 = sha256_bytes(canonical_json(snap))
            rev.template_key = snap["template_key"]
            rev.template_version = snap["template_version"]
            rev.pdf_storage_key = key
            rev.pdf_sha256 = sha256_bytes(pdf)
            rev.pdf_size = len(pdf)
            rev.status = QuoteRevision.GENERATED
            rev.is_trial = is_trial
            rev.generated_by = user
            rev.generated_at = timezone.now()
            rev.last_error = ""
            rev.lock_version += 1
            rev.save()
            q = rev.quote
            if q.status == "DRAFT":
                q.status = "GENERATED"
                q.save(update_fields=["status", "updated_at"])
    if failed is not None:
        raise PdfFailed(rev_id, failed)
    return rev


def rerender_frozen(rev: QuoteRevision) -> bytes:
    """仅用于工程验证（同模板/字体版本下）；正式下载始终返回存档原字节。"""
    if not rev.snapshot:
        raise BusinessError("该版本尚未生成")
    return render_quote_pdf(rev.snapshot)


def read_revision_pdf(rev: QuoteRevision) -> bytes:
    data = read_private(rev.pdf_storage_key)
    if sha256_bytes(data) != rev.pdf_sha256:
        raise BusinessError("PDF 文件校验失败（哈希不一致），请联系管理员。", code="pdf_integrity", http_status=500)
    return data


@transaction.atomic
def create_next_revision(quote: Quote, user, source_revision_id=None) -> QuoteRevision:
    """复制指定已冻结版本（或默认最新版本）为新草稿；旧版本保持不变。"""
    quote = Quote.objects.select_for_update().get(pk=quote.pk)
    if quote.status == "CANCELLED":
        raise BusinessError("已取消的报价不能新建版本。", code="cancelled")
    latest = QuoteRevision.objects.select_for_update().filter(quote=quote).order_by("-version").first()
    if latest and latest.status == QuoteRevision.DRAFT:
        raise BusinessError(f"V{latest.version} 仍是草稿，可直接编辑，无需新建版本。", code="draft_exists")
    if source_revision_id is not None:
        source = QuoteRevision.objects.select_for_update().filter(quote=quote, pk=source_revision_id).first()
        if source is None:
            raise BusinessError("指定的历史版本不存在或不属于当前报价。", code="not_found", http_status=404)
        if source.status != QuoteRevision.GENERATED:
            raise BusinessError("只能从已冻结（已生成）的历史版本复制。", code="not_frozen", http_status=400)
    else:
        source = latest
    ent = quote.legal_entity
    new = QuoteRevision.objects.create(
        quote=quote,
        version=(latest.version + 1) if latest else 1,
        quote_date=timezone.localdate(),
        valid_days=source.valid_days if source else (ent.default_valid_days or 30),
        delivery_terms=source.delivery_terms if source else (ent.default_delivery_terms or ""),
        payment_terms=source.payment_terms if source else (ent.default_payment_terms or ""),
        terms=source.terms if source else ent.default_terms,
        remark=source.remark if source else "",
        show_upper_amount=source.show_upper_amount if source else (ent.template_key != "A"),
        ref_copper_price=source.ref_copper_price if source else "",
        ref_exchange_rate=source.ref_exchange_rate if source else "",
        ref_valid_until=source.ref_valid_until if source else None,
        ref_note=source.ref_note if source else "",
        warranty=source.warranty if source else (ent.default_warranty or ""),
        host_qty=source.host_qty if source else 1,
        host_label=source.host_label if source else "",
        price_basis=ent.price_basis,
        # R02-03：新版本继承来源发件人（可再改）与定价策略
        pricing_policy=source.pricing_policy if source else QuoteRevision.PRICING_GROSS_FINAL,
        sender_name=source.sender_name if source else ent.default_sender_name,
        sender_phone=source.sender_phone if source else ent.default_sender_phone,
        sender_email=source.sender_email if source else ent.default_sender_email,
        created_by=user,
    )
    if source:
        for ln in QuoteLine.objects.filter(revision=source).order_by("sort", "id"):
            ln.pk = None
            ln.id = None
            ln.revision = new
            ln.save()
        recalc_revision(new)
    quote.save(update_fields=["updated_at"])
    return new


# ============================================================ R03-02 报价模板库与历史报价复制
def _clean_preset_line(raw: dict) -> dict:
    """规范化单条模板明细（仅保留可复用业务字段，金额与数量为 Decimal 字符串）。"""
    qty = D(raw.get("qty", "1"))
    mult = D(raw.get("multiplier", "1"))
    price = D(raw.get("unit_price", "0"))
    tax = D(raw.get("tax_rate", "0.13"))
    if qty < 0 or mult <= 0 or price < 0 or not (D("0") <= tax < D("1")):
        raise BusinessError("模板明细的数量/乘数/单价/税率不合法。", code="bad_preset_line", http_status=400)
    params = raw.get("params") if isinstance(raw.get("params"), list) else []
    vis = raw.get("visible_param_keys") if isinstance(raw.get("visible_param_keys"), list) else []
    return {
        "product_id": raw.get("product_id"),
        "supply_option_id": raw.get("supply_option_id"),
        "supply_type": str(raw.get("supply_type") or "")[:60],
        "model": str(raw.get("model") or "—")[:80],
        "part_location": str(raw.get("part_location") or "")[:120],
        "name": str(raw.get("name") or "")[:100],
        "brand": str(raw.get("brand") or "")[:40],
        "description": str(raw.get("description") or ""),
        "params": params[:60],
        "visible_param_keys": [str(x) for x in vis],
        "qty": _s(qty),
        "multiplier": _s(mult),
        "unit": str(raw.get("unit") or "台")[:10],
        "unit_price": _s(price),
        "tax_rate": _s(tax),
        "price_confirmed": bool(raw.get("price_confirmed", True)),
    }


def validate_preset_payload(raw: dict, kind: str) -> dict:
    """校验并清洗模板快照，确保绝不混入客户/项目/编号/发件人/银行账号等非复用数据。"""
    if not isinstance(raw, dict):
        raise BusinessError("模板内容格式错误。", code="bad_payload", http_status=400)
    if kind not in (QuotePreset.FULL, QuotePreset.TERMS_ONLY):
        raise BusinessError("模板类型仅支持 FULL 或 TERMS_ONLY。", code="bad_kind", http_status=400)
    comm = raw.get("commercial") if isinstance(raw.get("commercial"), dict) else {}
    valid_days = int(comm.get("valid_days") or 30)
    host_qty = int(comm.get("host_qty") or 1)
    if not (1 <= valid_days <= 365) or not (1 <= host_qty <= 999):
        raise BusinessError("模板有效期或整单台数超出允许范围。", code="bad_commercial", http_status=400)
    lines = []
    if kind == QuotePreset.FULL:
        raw_lines = raw.get("lines") or []
        if not isinstance(raw_lines, list) or len(raw_lines) > 300:
            raise BusinessError("模板明细应为列表（最多 300 行）。", code="bad_preset_line", http_status=400)
        lines = [_clean_preset_line(x) for x in raw_lines if isinstance(x, dict)]
    return {
        "schema_version": 1,
        "kind": kind,
        "pricing_policy": QuoteRevision.PRICING_GROSS_FINAL,
        "commercial": {
            "valid_days": valid_days,
            "delivery_terms": str(comm.get("delivery_terms") or "")[:200],
            "payment_terms": str(comm.get("payment_terms") or "")[:200],
            "warranty": str(comm.get("warranty") or "")[:100],
            "terms": str(comm.get("terms") or ""),
            "host_qty": host_qty,
            "host_label": str(comm.get("host_label") or "")[:20],
        },
        "lines": lines,
    }


def build_preset_payload_from_revision(rev: QuoteRevision, kind: str) -> dict:
    """从报价版本提取不可变模板快照（GENERATED 读冻结 snapshot；DRAFT 读当前草稿）。"""
    if rev.is_trial:
        raise BusinessError("试用报价（模板未签收）不能作为常用模板来源。", code="trial_quote", http_status=400)
    if kind == QuotePreset.FULL and rev.pricing_policy != QuoteRevision.PRICING_GROSS_FINAL:
        raise BusinessError("历史旧口径报价不能直接保存为含价完整模板；请保存为仅商务条款模板或先转为新含税口径。", code="legacy_pricing_policy", http_status=400)
    if rev.status == QuoteRevision.GENERATED and rev.snapshot:
        snap = rev.snapshot
        commercial = {
            "valid_days": snap.get("valid_days", rev.valid_days),
            "delivery_terms": snap.get("delivery_terms", ""),
            "payment_terms": snap.get("payment_terms", ""),
            "warranty": snap.get("warranty", ""),
            "terms": snap.get("terms", ""),
            "host_qty": snap.get("host_qty", 1),
            "host_label": snap.get("host_label", ""),
        }
        lines = []
        if kind == QuotePreset.FULL:
            # 冻结快照中的 params_shown / lines 补齐来自数据库不可变行的完整 params（快照与冻结行均为只读）
            db_lines = list(QuoteLine.objects.filter(revision=rev).order_by("sort", "id"))
            snap_lines = snap.get("lines") or []
            for idx, sl in enumerate(snap_lines):
                dl = db_lines[idx] if idx < len(db_lines) else None
                lines.append({
                    "product_id": sl.get("product_id"),
                    "supply_option_id": sl.get("supply_option_id") if "supply_option_id" in sl else (dl.supply_option_id if dl else None),
                    "supply_type": sl.get("supply_type") if "supply_type" in sl else (dl.supply_type if dl else ""),
                    "model": sl.get("model", "—"),
                    "part_location": sl.get("part_location") if "part_location" in sl else (dl.part_location if dl else ""),
                    "name": sl.get("name", ""),
                    "brand": sl.get("brand", ""),
                    "description": sl.get("description", ""),
                    "params": dl.params if dl else sl.get("params_shown", []),
                    "visible_param_keys": dl.visible_param_keys if dl else [p.get("key") for p in sl.get("params_shown", []) if p.get("key")],
                    "qty": sl.get("qty", "1"),
                    "multiplier": sl.get("multiplier", "1"),
                    "unit": sl.get("unit", "台"),
                    "unit_price": sl.get("unit_price", "0"),
                    "tax_rate": sl.get("tax_rate", "0.13"),
                    "price_confirmed": sl.get("price_confirmed", True),
                })
    else:
        commercial = {
            "valid_days": rev.valid_days,
            "delivery_terms": rev.delivery_terms,
            "payment_terms": rev.payment_terms,
            "warranty": rev.warranty,
            "terms": rev.terms,
            "host_qty": rev.host_qty,
            "host_label": rev.host_label,
        }
        lines = []
        if kind == QuotePreset.FULL:
            for ln in QuoteLine.objects.filter(revision=rev).order_by("sort", "id"):
                lines.append({
                    "product_id": ln.product_id,
                    "supply_option_id": ln.supply_option_id,
                    "supply_type": ln.supply_type,
                    "model": ln.model,
                    "part_location": ln.part_location or "",
                    "name": ln.name,
                    "brand": ln.brand,
                    "description": ln.description,
                    "params": ln.params,
                    "visible_param_keys": ln.visible_param_keys,
                    "qty": _s(ln.qty),
                    "multiplier": _s(ln.multiplier),
                    "unit": ln.unit,
                    "unit_price": _s(ln.unit_price),
                    "tax_rate": _s(ln.tax_rate),
                    "price_confirmed": bool(ln.price_confirmed),
                })
    return validate_preset_payload({"commercial": commercial, "lines": lines}, kind)


def _preset_content_sha256(payload: dict) -> str:
    return sha256_bytes(canonical_json(payload or {}))


@transaction.atomic
def create_preset_version(preset: QuotePreset, payload: dict, user, source_rev=None, change_note: str = "") -> QuotePresetVersion:
    """R03.2：在行锁下为模板分配新版本号。
    - PERSONAL：仅创建者可建版本，状态为 PRIVATE，立即生效；
    - SHARED：需 template.propose 权限，状态为 DRAFT，绑定当前 published_version 作为 base_version。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.roles import can

    locked = QuotePreset.objects.select_for_update().get(pk=preset.pk)
    if locked.scope == QuotePreset.PERSONAL:
        if locked.created_by_id != user.id:
            raise PermissionDenied("个人模板仅创建者可以修改")
        status = QuotePresetVersion.PRIVATE
        base_ver = None
    else:
        if not can(user, "template.propose"):
            raise PermissionDenied("无权维护团队共享模板")
        status = QuotePresetVersion.DRAFT
        base_ver = locked.published_version

    clean = validate_preset_payload(payload, locked.kind)
    ver = locked.current_version + 1
    pv = QuotePresetVersion.objects.create(
        preset=locked,
        version=ver,
        schema_version=clean.get("schema_version", 1),
        status=status,
        base_version=base_ver,
        content_sha256=_preset_content_sha256(clean),
        change_note=(change_note or "").strip()[:300],
        payload=clean,
        source_quote_revision=source_rev,
        created_by=user,
    )
    locked.current_version = ver
    locked.save(update_fields=["current_version", "updated_at"])
    return pv


@transaction.atomic
def update_preset_draft_version(preset_id: int, version_num: int, payload: dict, user, change_note=None) -> QuotePresetVersion:
    """R03.2：仅允许修改 SHARED 模板的 DRAFT 版本；已提交/已发布/已退回/已撤回版本一律不可原地修改。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.roles import can

    preset = QuotePreset.objects.select_for_update().get(pk=preset_id)
    pv = QuotePresetVersion.objects.select_for_update().filter(preset=preset, version=version_num).first()
    if not pv:
        raise BusinessError("模板版本不存在。", code="not_found", http_status=404)
    if preset.scope != QuotePreset.SHARED or pv.status != QuotePresetVersion.DRAFT:
        raise BusinessError("仅团队共享模板的草稿版本允许原地修改；已提交、已发布或已退回版本请新建草稿。", code="version_immutable", http_status=409)
    if pv.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅草稿创建人或部门负责人可编辑该草稿")
    clean = validate_preset_payload(payload, preset.kind)
    pv.payload = clean
    pv.content_sha256 = _preset_content_sha256(clean)
    if change_note is not None:
        pv.change_note = str(change_note).strip()[:300]
    pv.save(update_fields=["payload", "content_sha256", "change_note"])
    preset.save(update_fields=["updated_at"])
    return pv


@transaction.atomic
def submit_preset_version(preset_id: int, version_num: int, user, change_note: str = "") -> QuotePresetVersion:
    """R03.2：提交团队模板 DRAFT 进入 PENDING 审核。提交后内容冻结。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.roles import can

    if not can(user, "template.propose"):
        raise PermissionDenied("无权提交团队模板审核")
    preset = QuotePreset.objects.select_for_update().get(pk=preset_id)
    if preset.scope != QuotePreset.SHARED:
        raise BusinessError("个人模板无需提交审批。", code="personal_no_approval", http_status=400)
    pv = QuotePresetVersion.objects.select_for_update().filter(preset=preset, version=version_num).first()
    if not pv:
        raise BusinessError("模板版本不存在。", code="not_found", http_status=404)
    if pv.status != QuotePresetVersion.DRAFT:
        raise BusinessError("只有草稿版本可以提交审核。", code="invalid_status", http_status=409)
    if pv.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅草稿创建人或部门负责人可提交该草稿")
    if QuotePresetVersion.objects.select_for_update().filter(preset=preset, status=QuotePresetVersion.PENDING).exclude(pk=pv.pk).exists():
        raise BusinessError("该模板已有待审核版本，请等待审核完成或撤回后再提交。", code="pending_exists", http_status=409)
    if change_note:
        pv.change_note = change_note.strip()[:300]
    pv.content_sha256 = _preset_content_sha256(pv.payload)
    pv.status = QuotePresetVersion.PENDING
    pv.submitted_by = user
    pv.submitted_at = timezone.now()
    pv.save(update_fields=["change_note", "content_sha256", "status", "submitted_by", "submitted_at"])
    preset.save(update_fields=["updated_at"])
    return pv


@transaction.atomic
def approve_preset_version(preset_id: int, version_num: int, user, review_note: str) -> QuotePresetVersion:
    """R03.2：负责人审批通过团队模板版本并原子切换 published_version。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.roles import can

    if not can(user, "template.publish"):
        raise PermissionDenied("仅部门负责人可审批发布团队模板")
    note = (review_note or "").strip()
    if len(note) < 6:
        raise BusinessError("审核意见必填，且至少 6 个有效字符。", code="note_required", http_status=400)
    preset = QuotePreset.objects.select_for_update().get(pk=preset_id)
    pv = QuotePresetVersion.objects.select_for_update().filter(preset=preset, version=version_num).first()
    if not pv:
        raise BusinessError("模板版本不存在。", code="not_found", http_status=404)
    if pv.status != QuotePresetVersion.PENDING:
        raise BusinessError("仅待审核状态的版本可以审批通过。", code="invalid_status", http_status=409)
    if pv.content_sha256 != _preset_content_sha256(pv.payload):
        raise BusinessError("模板内容哈希校验失败，禁止发布。", code="hash_mismatch", http_status=409)
    if pv.base_version_id != preset.published_version_id:
        raise BusinessError("该申请基于旧的正式发布版本，当前已有更新版本发布，请基于最新正式版本重新创建草稿。", code="base_version_conflict", http_status=409)
    pv.status = QuotePresetVersion.APPROVED
    pv.reviewed_by = user
    pv.reviewed_at = timezone.now()
    pv.review_note = note[:300]
    pv.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note"])
    preset.published_version = pv
    preset.save(update_fields=["published_version", "updated_at"])
    return pv


@transaction.atomic
def reject_preset_version(preset_id: int, version_num: int, user, review_note: str) -> QuotePresetVersion:
    """R03.2：负责人退回团队模板版本（必须填写审核意见；退回后不可原地修改，需新建草稿）。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.roles import can

    if not can(user, "template.publish"):
        raise PermissionDenied("仅部门负责人可退回团队模板")
    note = (review_note or "").strip()
    if len(note) < 6:
        raise BusinessError("退回原因必填，且至少 6 个有效字符。", code="note_required", http_status=400)
    preset = QuotePreset.objects.select_for_update().get(pk=preset_id)
    pv = QuotePresetVersion.objects.select_for_update().filter(preset=preset, version=version_num).first()
    if not pv:
        raise BusinessError("模板版本不存在。", code="not_found", http_status=404)
    if pv.status != QuotePresetVersion.PENDING:
        raise BusinessError("仅待审核状态的版本可以退回。", code="invalid_status", http_status=409)
    pv.status = QuotePresetVersion.REJECTED
    pv.reviewed_by = user
    pv.reviewed_at = timezone.now()
    pv.review_note = note[:300]
    pv.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note"])
    preset.save(update_fields=["updated_at"])
    return pv


@transaction.atomic
def withdraw_preset_version(preset_id: int, version_num: int, user, note: str = "") -> QuotePresetVersion:
    """R03.2：提交人（或负责人）撤回待审核团队模板版本；撤回后不可继续审批。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.roles import can

    preset = QuotePreset.objects.select_for_update().get(pk=preset_id)
    pv = QuotePresetVersion.objects.select_for_update().filter(preset=preset, version=version_num).first()
    if not pv:
        raise BusinessError("模板版本不存在。", code="not_found", http_status=404)
    if pv.status != QuotePresetVersion.PENDING:
        raise BusinessError("仅待审核状态的版本可以撤回。", code="invalid_status", http_status=409)
    if pv.submitted_by_id != user.id and pv.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅提交人或部门负责人可撤回该申请")
    pv.status = QuotePresetVersion.WITHDRAWN
    if note:
        pv.review_note = str(note).strip()[:300]
    pv.save(update_fields=["status", "review_note"])
    preset.save(update_fields=["updated_at"])
    return pv


def _validate_target_quote_parties(data: dict):
    from apps.organizations.models import Account, Contact, LegalEntity
    from apps.projects.models import Project

    ent = LegalEntity.objects.filter(pk=data.get("legal_entity")).first()
    if not ent:
        raise BusinessError("请选择出具公司。", code="entity_required", http_status=400)
    if not ent.active:
        raise BusinessError("出具公司已停用。", code="entity_inactive", http_status=400)
    rec = Account.objects.filter(pk=data.get("recipient")).first()
    if not rec:
        raise BusinessError("请选择接收客户。", code="recipient_required", http_status=400)
    contact = None
    if data.get("recipient_contact"):
        contact = Contact.objects.filter(pk=data["recipient_contact"]).first()
        if not contact or contact.account_id != rec.id:
            raise BusinessError("联系人不属于所选接收客户。", code="bad_contact", http_status=400)
    proj = None
    if data.get("project"):
        proj = Project.objects.filter(pk=data["project"]).first()
        if not proj:
            raise BusinessError("所选项目不存在。", code="not_found", http_status=404)
    title = str(data.get("title") or "")[:150]
    return ent, rec, contact, proj, title


@transaction.atomic
def apply_preset(preset_id: int, data: dict, user, request_id: str = "") -> Quote:
    """使用模板创建全新报价（V1 草稿）并原子累计使用次数。
    - PERSONAL：仅创建者可使用自己的最新 PRIVATE 版本；
    - SHARED：严格使用已发布版本 published_version（APPROVED / LEGACY_PUBLISHED），不允许传入历史版本绕过。"""
    from rest_framework.exceptions import PermissionDenied

    from apps.common.retry import create_with_code

    preset = QuotePreset.objects.select_for_update(of=("self",)).select_related("published_version").get(pk=preset_id)
    if not preset.active:
        raise BusinessError("该报价模板已停用，不能使用。", code="preset_inactive", http_status=400)
    if preset.scope == QuotePreset.PERSONAL:
        if preset.created_by_id != user.id:
            raise PermissionDenied("个人模板仅创建者可以使用")
        pv = QuotePresetVersion.objects.filter(preset=preset, status=QuotePresetVersion.PRIVATE).order_by("-version").first()
        if not pv:
            raise BusinessError("个人模板尚无可用版本。", code="not_found", http_status=404)
    else:
        pv = preset.published_version
        if not pv or pv.status not in QuotePresetVersion.PUBLISHED_STATUSES:
            raise BusinessError("该团队模板尚未审批发布，暂不能使用。", code="preset_unpublished", http_status=409)

    # R03.2-FINAL-CLOSURE：复用 version 参数在行锁内校验版本一致性（共享版与个人版统一校验，非法值 400，版本漂移 409）
    req_ver = data.get("version")
    if req_ver is not None and str(req_ver) != "":
        if isinstance(req_ver, bool):
            raise BusinessError("version 应为正整数版本号。", code="bad_version", http_status=400)
        try:
            req_ver_int = int(req_ver)
        except (TypeError, ValueError):
            raise BusinessError("version 应为正整数版本号。", code="bad_version", http_status=400)
        if req_ver_int <= 0:
            raise BusinessError("version 应为正整数版本号。", code="bad_version", http_status=400)
        if req_ver_int != pv.version:
            if preset.scope == QuotePreset.SHARED:
                raise BusinessError(
                    f"团队模板当前正式发布版本为 V{pv.version}（您提交的是 V{req_ver_int}），不允许使用历史或未发布版本，请刷新模板列表重新确认。",
                    code="preset_version_changed",
                    http_status=409,
                )
            raise BusinessError(
                f"个人模板当前最新版本为 V{pv.version}（您提交的是 V{req_ver_int}），请刷新模板列表重新确认。",
                code="preset_version_changed",
                http_status=409,
            )

    ent, rec, contact, proj, title = _validate_target_quote_parties(data)
    same_entity = ent.id == preset.legal_entity_id
    # 跨公司默认不继承价格，必须显式 copy_prices=True
    if "copy_prices" in data and data["copy_prices"] is not None:
        copy_prices = data["copy_prices"] in (True, "true", "1", 1)
    else:
        copy_prices = same_entity

    payload = pv.payload or {}
    comm = payload.get("commercial") or {}
    if same_entity:
        eff_valid_days = int(comm.get("valid_days") or ent.default_valid_days or 30)
        eff_delivery = comm.get("delivery_terms") if comm.get("delivery_terms") is not None else (ent.default_delivery_terms or "")
        eff_payment = comm.get("payment_terms") if comm.get("payment_terms") is not None else (ent.default_payment_terms or "")
        eff_warranty = comm.get("warranty") if comm.get("warranty") is not None else (ent.default_warranty or "")
        terms_text = comm.get("terms") or ""
    else:
        # R10 P0：跨公司使用业务模板时，不静默继承来源公司的商务条款与商务默认值，统一加载目标公司默认值
        eff_valid_days = int(ent.default_valid_days or 30)
        eff_delivery = ent.default_delivery_terms or ""
        eff_payment = ent.default_payment_terms or ""
        eff_warranty = ent.default_warranty or ""
        terms_text = ent.default_terms or ""

    def _create(code):
        q = Quote.objects.create(
            code=code, project=proj, recipient=rec, recipient_contact=contact,
            legal_entity=ent, title=title, owner=user,
        )
        rev = QuoteRevision.objects.create(
            quote=q, version=1, quote_date=timezone.localdate(),
            valid_days=eff_valid_days,
            delivery_terms=eff_delivery,
            payment_terms=eff_payment,
            warranty=eff_warranty,
            terms=terms_text,
            host_qty=int(comm.get("host_qty") or 1),
            host_label=comm.get("host_label") or "",
            show_upper_amount=(ent.template_key != "A"),
            price_basis=ent.price_basis,
            pricing_policy=QuoteRevision.PRICING_GROSS_FINAL,
            sender_name=ent.default_sender_name,
            sender_phone=ent.default_sender_phone,
            sender_email=ent.default_sender_email,
            created_by=user,
        )
        if preset.kind == QuotePreset.FULL:
            from apps.organizations.models import BusinessOption
            from apps.products.models import Product

            for idx, ln in enumerate(payload.get("lines") or [], 1):
                pid = ln.get("product_id")
                if pid and not Product.objects.filter(pk=pid).exists():
                    pid = None
                soid = ln.get("supply_option_id")
                if soid and not BusinessOption.objects.filter(pk=soid).exists():
                    soid = None
                if copy_prices:
                    unit_price = D(ln.get("unit_price", "0"))
                    price_confirmed = bool(ln.get("price_confirmed", True))
                else:
                    unit_price = D("0")
                    price_confirmed = False
                QuoteLine.objects.create(
                    revision=rev, sort=idx, product_id=pid,
                    supply_option_id=soid, supply_type=ln.get("supply_type") or "",
                    model=ln.get("model") or "—", part_location=ln.get("part_location") or "", name=ln.get("name") or "",
                    brand=ln.get("brand") or "", description=ln.get("description") or "",
                    params=ln.get("params") or [], visible_param_keys=ln.get("visible_param_keys") or [],
                    unit=ln.get("unit") or "台", qty=D(ln.get("qty", "1")),
                    multiplier=D(ln.get("multiplier", "1")), unit_price=unit_price,
                    price_confirmed=price_confirmed, tax_rate=D(ln.get("tax_rate", "0.13")),
                )
            recalc_revision(rev)
        QuotePresetUse.objects.create(
            preset_version=pv, target_quote=q, target_revision=rev,
            used_by=user, request_id=(request_id or "")[:80],
        )
        QuotePreset.objects.filter(pk=preset.pk).update(
            usage_count=F("usage_count") + 1,
            last_used_at=timezone.now(),
        )
        return q

    return create_with_code(lambda: next_quote_code_for(ent), _create)


@transaction.atomic
def copy_quote_from_revision(source_rev_id: int, data: dict, user) -> Quote:
    """从指定历史已冻结报价版本创建全新报价（新编号、V1 草稿）。"""
    from apps.common.retry import create_with_code

    src = QuoteRevision.objects.select_related("quote__legal_entity").filter(pk=source_rev_id).first()
    if not src:
        raise BusinessError("来源报价版本不存在。", code="not_found", http_status=404)
    if src.status != QuoteRevision.GENERATED:
        raise BusinessError("只能从已生成（冻结）的历史报价版本复制。", code="not_frozen", http_status=400)
    if src.is_trial:
        raise BusinessError("试用报价（模板未签收）不能作为历史复制来源。", code="trial_quote", http_status=400)
    if src.quote.status == "CANCELLED":
        raise BusinessError("已取消的报价不能复制。", code="cancelled", http_status=400)

    ent, rec, contact, proj, title = _validate_target_quote_parties(data)
    same_entity = ent.id == src.quote.legal_entity_id
    if "copy_prices" in data and data["copy_prices"] is not None:
        copy_prices = data["copy_prices"] in (True, "true", "1", 1)
    else:
        copy_prices = same_entity

    if copy_prices and src.pricing_policy != QuoteRevision.PRICING_GROSS_FINAL:
        raise BusinessError(
            "来源版本为历史旧计价口径（LEGACY），不能直接静默转换为最终含税单价；请取消勾选继承价格（copy_prices=false）后人工确认含税单价。",
            code="legacy_pricing_policy",
            http_status=400,
        )

    def _create(code):
        q = Quote.objects.create(
            code=code, project=proj, recipient=rec, recipient_contact=contact,
            legal_entity=ent, title=title or src.quote.title, owner=user,
        )
        rev = QuoteRevision.objects.create(
            quote=q, version=1, quote_date=timezone.localdate(),
            valid_days=src.valid_days if same_entity else (ent.default_valid_days or 30),
            delivery_terms=src.delivery_terms if same_entity else (ent.default_delivery_terms or ""),
            payment_terms=src.payment_terms if same_entity else (ent.default_payment_terms or ""),
            warranty=src.warranty if same_entity else (ent.default_warranty or ""),
            terms=src.terms if same_entity else (ent.default_terms or ""),
            host_qty=src.host_qty,
            host_label=src.host_label,
            show_upper_amount=src.show_upper_amount if same_entity else (ent.template_key != "A"),
            price_basis=ent.price_basis,
            pricing_policy=QuoteRevision.PRICING_GROSS_FINAL,
            sender_name=(src.sender_name or ent.default_sender_name) if same_entity else ent.default_sender_name,
            sender_phone=(src.sender_phone or ent.default_sender_phone) if same_entity else ent.default_sender_phone,
            sender_email=(src.sender_email or ent.default_sender_email) if same_entity else ent.default_sender_email,
            created_by=user,
        )
        for idx, ln in enumerate(QuoteLine.objects.filter(revision=src).order_by("sort", "id"), 1):
            if copy_prices:
                unit_price = ln.unit_price
                price_confirmed = bool(ln.price_confirmed)
            else:
                unit_price = D("0")
                price_confirmed = False
            QuoteLine.objects.create(
                revision=rev, sort=idx, product_id=ln.product_id,
                supply_option_id=ln.supply_option_id, supply_type=ln.supply_type,
                model=ln.model, part_location=ln.part_location or "", name=ln.name, brand=ln.brand, description=ln.description,
                params=ln.params, visible_param_keys=ln.visible_param_keys,
                unit=ln.unit, qty=ln.qty, multiplier=ln.multiplier,
                unit_price=unit_price, price_confirmed=price_confirmed,
                tax_rate=ln.tax_rate, remark=ln.remark,
            )
        recalc_revision(rev)
        return q

    return create_with_code(lambda: next_quote_code_for(ent), _create)
