"""订单确认 → 业绩：受控、幂等、可撤销留痕（V2.1 + R02-05/07/09）。"""
import hashlib
import json

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common.errors import BusinessError
from apps.common.roles import can
from apps.performances.models import Performance
from apps.projects.models import Project, ProjectUpdate
from apps.projects.views import init_milestones, refresh_execution_phase

from .models import OrderConfirmation, OrderSupplyLine, normalize_order_ref

FINGERPRINT_FIELDS = (
    "project", "quote", "quote_revision", "legal_entity", "customer", "basis", "order_ref", "signed_on",
    "contract_amount", "payment_terms", "delivery_terms", "shipped_on", "stock_prep_ref", "amount_diff_reason",
    "product_summary", "reason", "confirm_now", "supply_lines", "contract_document", "contract_revision",
)


def _norm_supply_lines(lines) -> list:
    """供货行规范化（进入幂等指纹与相似提示）：排序后取确定字段（含价格快照）。"""
    out = []
    for i, ln in enumerate(lines or []):
        if hasattr(ln, "pk") or isinstance(ln, OrderSupplyLine):
            ln = {
                "supply_type": ln.supply_type, "name": ln.name, "model": ln.model, "spec": ln.spec,
                "qty": str(ln.qty), "unit": ln.unit,
                "unit_price": "" if ln.unit_price is None else str(ln.unit_price),
                "tax_rate": "" if ln.tax_rate is None else str(ln.tax_rate),
            }
        if not isinstance(ln, dict):
            continue
        out.append({
            "supply_type": (ln.get("supply_type") or "").strip(),
            "name": (ln.get("name") or "").strip(),
            "model": (ln.get("model") or "").strip(),
            "spec": (ln.get("spec") or "").strip(),
            "qty": "" if ln.get("qty") in (None, "") else str(ln.get("qty")),
            "unit": (ln.get("unit") or "").strip(),
            "unit_price": "" if ln.get("unit_price") in (None, "") else str(ln.get("unit_price")),
            "tax_rate": "" if ln.get("tax_rate") in (None, "") else str(ln.get("tax_rate")),
        })
    return sorted(out, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))


def fingerprint(data: dict) -> str:
    """幂等请求指纹：同一 idempotency_key 必须对应同一请求内容（含结构化供货行）。"""
    norm = {}
    for k in FINGERPRINT_FIELDS:
        v = data.get(k)
        if hasattr(v, "pk"):
            v = v.pk
        if k == "order_ref":
            v = normalize_order_ref(v or "")
        norm[k] = "" if v in (None, "") else str(v)
    norm["supply_lines"] = _norm_supply_lines(data.get("supply_lines"))
    return hashlib.sha256(json.dumps(norm, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def next_order_code_for(entity):
    """R02-05：内部编号 OC-主体代码-年-流水（事务序列 + 唯一约束；不可变、不复用）。"""
    from apps.organizations.models import DocumentSequence

    year = timezone.localdate().year
    for _ in range(3):
        try:
            with transaction.atomic():
                seq, _created = DocumentSequence.objects.select_for_update().get_or_create(doc_kind="ORDER", legal_entity_id=entity.id, year=year)
                seq.value += 1
                seq.save(update_fields=["value"])
            return f"OC-{(entity.code or 'OC').strip().upper()}-{year}-{seq.value:05d}"
        except IntegrityError:
            continue
    raise BusinessError("编号生成冲突，请重试。", code="code_conflict")


def next_contract_code_for(entity):
    """R02-09：合同编号 CT-主体代码-年-流水（与报价/订单共享序列表，doc_kind 分开）。"""
    from apps.organizations.models import DocumentSequence

    year = timezone.localdate().year
    for _ in range(3):
        try:
            with transaction.atomic():
                seq, _created = DocumentSequence.objects.select_for_update().get_or_create(doc_kind="CONTRACT", legal_entity_id=entity.id, year=year)
                seq.value += 1
                seq.save(update_fields=["value"])
            return f"CT-{(entity.code or 'CT').strip().upper()}-{year}-{seq.value:05d}"
        except IntegrityError:
            continue
    raise BusinessError("编号生成冲突，请重试。", code="code_conflict")


def copy_supply_lines_from_revision(order: OrderConfirmation) -> int:
    """R02-07 / R03-04：确认时把报价冻结版本明细复制为结构化供货行。
    - 优先继承报价行供货类型快照（不因产品库后续改名漂移）；
    - 总供货数量 = qty * multiplier * host_qty；
    - 行金额严格继承原报价逐行舍入金额 * host_qty（不重新按总数量计算避免舍入差额）；
    - 已有供货行时不覆盖（手工录入优先）。返回复制行数。"""
    if order.supply_lines.exists() or not order.quote_revision_id:
        return 0
    qrev = order.quote_revision
    hq = int(qrev.host_qty or 1)
    gross_final = qrev.pricing_policy == "GROSS_FINAL_V1"
    n = 0
    for i, ln in enumerate(qrev.lines.select_related("product__supply_type").all()):
        supply_option_id = ln.supply_option_id
        supply_type = (ln.supply_type or "").strip()
        if not supply_type and ln.product_id and ln.product.supply_type_id:
            supply_option_id = ln.product.supply_type_id
            supply_type = ln.product.supply_type.name
        total_qty = ln.qty * ln.multiplier * hq
        OrderSupplyLine.objects.create(
            order=order, sort=i, product_id=ln.product_id,
            supply_option_id=supply_option_id,
            supply_type=supply_type, name=ln.name, model=ln.model,
            spec=(ln.description or "")[:200], qty=total_qty, unit=ln.unit,
            unit_price=ln.unit_price if gross_final else None,
            tax_rate=ln.tax_rate if gross_final else None,
            line_net=(ln.line_net * hq) if gross_final else None,
            line_tax=(ln.line_tax * hq) if gross_final else None,
            line_gross=(ln.line_gross * hq) if gross_final else None,
        )
        n += 1
    return n


def supply_summary(order: OrderConfirmation) -> str:
    """结构化供货行生成安全摘要（不替代明细；多单位不相加）。"""
    parts = []
    for ln in order.supply_lines.all():
        label = (ln.supply_type or ln.name or ln.model or "").strip()
        parts.append(f"{label} {ln.qty.normalize()}{ln.unit}" if label else f"{ln.qty.normalize()}{ln.unit}")
    return "、".join(parts)[:200]


def similar_active_order(order: OrderConfirmation) -> OrderConfirmation:
    """R02-05：同项目/客户/日期/金额/明细高度相同且无外部编号 → 提示可能重复（不强行合并）。"""
    qs = OrderConfirmation.objects.filter(project_id=order.project_id, customer_id=order.customer_id, status="CONFIRMED").exclude(pk=order.pk)
    if order.signed_on:
        qs = qs.filter(signed_on=order.signed_on)
    else:
        qs = qs.filter(signed_on__isnull=True)
    if order.contract_amount is not None:
        qs = qs.filter(contract_amount=order.contract_amount)
    else:
        qs = qs.filter(contract_amount__isnull=True)
    for cand in qs:
        if _norm_supply_lines(cand.supply_lines.all()) == _norm_supply_lines(order.supply_lines.all()) and not cand.order_ref_norm:
            return cand
    return None


def _performance_from_order(order: OrderConfirmation, user) -> Performance:
    from apps.performances.models import PerformanceItem

    p = order.project
    host = next((x.account.name for x in p.parties.select_related("account") if x.party_role == "主机厂"), "")
    owner = next((x.account.name for x in p.parties.select_related("account") if x.party_role == "业主"), "")
    summary = supply_summary(order) or order.product_summary
    perf = Performance.objects.create(
        project=p,
        order_confirmation=order,
        legal_entity=order.legal_entity,
        source="ORDER",
        status="CONFIRMED",
        title=p.name,  # 不含合同编号：标题会进入销售视图与对外案例
        year=(order.signed_on or timezone.localdate()).year,
        region=p.region,
        industry=p.industry,
        product_summary=summary,
        machine_type=p.machine_type,
        host_maker=host,
        owner_org=owner,
        investor=p.investor,
        sales_owner=p.sales_owner,
        internal_amount=order.contract_amount,
        customer_name=order.customer.name if order.customer_id else "",  # R02-06：实际合同/接收客户，不是主机厂/业主
        created_by=user,
        confirmed_by=user,
        confirmed_at=timezone.now(),
    )
    # R02-07：确认时复制供货行为实际交付行（交付日期由履约完成时补录；未补日期不进对外导出）
    for ln in order.supply_lines.all():
        PerformanceItem.objects.create(
            performance=perf, source_order_line=ln, supply_option_id=ln.supply_option_id, supply_type=ln.supply_type,
            name=ln.name, model=ln.model, spec=ln.spec, qty=ln.qty, unit=ln.unit, created_by=user,
        )
    return perf


def confirm_order(order_id: int, user) -> OrderConfirmation:
    """确认订单。并发/重复安全：锁顺序 Project → Order；已确认直接返回（幂等）；OneToOne 约束兜底。"""
    with transaction.atomic():
        project_id = OrderConfirmation.objects.filter(pk=order_id).values_list("project_id", flat=True).first()
        if project_id is None:
            raise BusinessError("确认记录不存在", code="not_found", http_status=404)
        project = Project.objects.select_for_update().get(pk=project_id)
        order = OrderConfirmation.objects.select_for_update(of=("self",)).select_related("quote", "quote_revision").get(pk=order_id)
        if order.status == "CONFIRMED":
            return order
        if order.status == "REVOKED":
            raise BusinessError("已撤销的确认记录不能再次确认，请新建。", code="revoked")
        mode = settings.PERFORMANCE_CONFIRM_MODE
        if order.basis == "LEADER":
            if not can(user, "performance.approve"):
                raise BusinessError("“负责人确认”方式只能由部门负责人确认。", code="leader_required", http_status=403)
            if not order.reason.strip():
                raise BusinessError("负责人确认（无合同/订单号）必须填写确认理由。", code="reason_required", http_status=400)
        else:
            # R02-05：外部号可空——无号单据（纸质合同/邮件订单）允许，但确认前必填依据说明
            if not order.order_ref_norm and not order.reason.strip():
                raise BusinessError("无合同/订单号时必须在“确认说明”中写明依据（如：无编号纸质合同、邮件订单、负责人确认）。", code="reason_required", http_status=400)
            if mode == "AND" and not can(user, "performance.approve"):
                raise BusinessError("当前规则为“合同/订单 且 负责人确认”，需由负责人完成确认。", code="leader_required", http_status=403)
        if order.contract_document_id:
            doc = order.contract_document
            if doc.status != "SIGNED":
                raise BusinessError("合同文档尚未登记签署，不能确认订单。", code="contract_not_signed", http_status=409)
            if doc.project_id != order.project_id or doc.legal_entity_id != order.legal_entity_id or doc.customer_id != order.customer_id:
                raise BusinessError("合同文档的项目/主体/客户与确认记录不一致。", code="contract_mismatch")
        if order.quote_id:
            from apps.quotations.models import Quote

            q = Quote.objects.select_for_update().get(pk=order.quote_id)
            if q.status == "CANCELLED":
                raise BusinessError("关联报价已取消，不能确认。", code="quote_cancelled")
        if order.order_ref_norm and OrderConfirmation.objects.filter(legal_entity=order.legal_entity, order_ref_norm=order.order_ref_norm, status="CONFIRMED").exclude(pk=order.pk).exists():
            raise BusinessError(f"合同/订单号 {order.order_ref} 在该出具主体下已确认，禁止重复归集业绩。", code="duplicate_order")
        order.status = "CONFIRMED"
        order.confirmed_by = user
        order.confirmed_at = timezone.now()
        try:
            with transaction.atomic():
                order.save()
                copy_supply_lines_from_revision(order)  # R02-07：确认时复制冻结版本明细为结构化供货行（已有手工行不覆盖）
                _performance_from_order(order, user)
        except IntegrityError as e:
            raise BusinessError("重复确认：该订单号已存在或已生成业绩。", code="duplicate_order") from e
        project.presale_phase = "成交"
        fields = ["presale_phase", "updated_at"]
        if not project.sales_locked_at:  # RC3-G1：合同/订单确认意味着已中标；未经单独中标确认的项目在此补记并锁定销售写入
            now = timezone.now()
            project.won_at, project.won_by, project.sales_locked_at = now, user, now
            project.won_note = "合同/订单确认时自动记录中标"
            fields += ["won_at", "won_by", "sales_locked_at", "won_note"]
        project.save(update_fields=fields)
        if order.quote_id:
            from apps.quotations.models import Quote

            q = Quote.objects.select_for_update().get(pk=order.quote_id)
            latest = q.revisions.filter(status="GENERATED").order_by("-version").first()
            # 最新生成版本为试用报价时不改报价状态（订单本身绑定的是已冻结的正式版本）
            if q.status in ("GENERATED", "SENT", "LOST") and latest is not None and not latest.is_trial:
                q.status = "ACCEPTED"
                q.save(update_fields=["status", "updated_at"])
        if project.execution_phase == "暂停":
            project.execution_phase = "执行中"  # 撤销后重新确认：恢复执行
            project.save(update_fields=["execution_phase", "updated_at"])
        init_milestones(project, user)
        ProjectUpdate.objects.create(project=project, stream=ProjectUpdate.EXECUTION, title=f"合同/订单已确认（{order.get_basis_display()}）",
                                     content=order.product_summary, happened_at=timezone.now(), created_by=user)
        return order


def revoke_order(order_id: int, user, reason: str) -> OrderConfirmation:
    """撤销确认：保留记录与执行历史；若项目已无其他有效订单，售前阶段回到“结果待定”，执行阶段标记暂停。"""
    if not reason.strip():
        raise BusinessError("撤销必须填写原因", code="reason_required", http_status=400)
    with transaction.atomic():
        project_id = OrderConfirmation.objects.filter(pk=order_id).values_list("project_id", flat=True).first()
        if project_id is None:
            raise BusinessError("确认记录不存在", code="not_found", http_status=404)
        project = Project.objects.select_for_update().get(pk=project_id)
        order = OrderConfirmation.objects.select_for_update(of=("self",)).get(pk=order_id)
        if order.status == "REVOKED":
            return order
        # R02-06/07/08：已存在实际交付/资金事实时撤销需受控更正（历史不丢失）；本版显式阻断
        if getattr(order, "performance", None) and order.performance.items.filter(actual_delivery_date__isnull=False).exists():
            raise BusinessError("该订单业绩已登记实际交付明细，撤销需先经负责人受控更正交付记录。", code="delivery_exists", http_status=409)
        if order.payments.filter(void=False).exists() or order.invoices.filter(void=False).exists():
            raise BusinessError("该订单已登记回款/开票事实，撤销需先经受控冲销与更正（历史不丢失）。", code="finance_exists", http_status=409)
        was_confirmed = order.status == "CONFIRMED"
        order.status = "REVOKED"
        order.revoked_by = user
        order.revoked_at = timezone.now()
        order.revoke_reason = reason[:300]
        order.save()
        Performance.objects.filter(order_confirmation=order).update(status="REVOKED")
        if was_confirmed:
            others = project.orders.filter(status="CONFIRMED").exists()
            if not others:
                # 最后一笔有效订单被撤销：保留真实执行节点和历史，项目暂停执行。
                # RC3-G1：中标转交状态不随之自动解除（避免销售因订单撤销而重新获得写权限）；如确属失标，由负责人“撤销中标”
                if not project.sales_locked_at:
                    project.presale_phase = "结果待定"
                if project.milestones.exists():
                    project.execution_phase = "暂停"
                project.save(update_fields=["presale_phase", "execution_phase", "updated_at"])
            else:
                refresh_execution_phase(project)
            if order.quote_id:
                from apps.quotations.models import Quote

                q = Quote.objects.select_for_update().get(pk=order.quote_id)
                if q.status == "ACCEPTED" and not q.orders.filter(status="CONFIRMED").exists():
                    q.status = "SENT"
                    q.save(update_fields=["status", "updated_at"])
            ProjectUpdate.objects.create(project=project, stream=ProjectUpdate.EXECUTION, title="撤销一笔合同/订单确认",
                                         content="撤销原因已记录在合同/订单确认中" + ("" if others else "；项目已无有效订单，执行暂停"), happened_at=timezone.now(), created_by=user)
        return order
