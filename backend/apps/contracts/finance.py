"""R02-08：财务执行明细（回款/开票/质保金）金额权威计算与受控冲销。

口径（任务书 §12 / R02-08）：
- 应收 = 确认合同含税金额；未录入 → “待补充”，不能视作 0；
- 实收 = Σ有效收款（含预付款/其他回款/质保金到账）− Σ有效退款/冲销；质保金到账计入总实收一次；
- 待收 = 应收 − 实收（负值 = 超收，明确提示，不静默截断）；
- 已开票 = Σ有效开票 − Σ有效冲红；开票绝不等于回款；未开票 = 基数 − 已开票（超开提示）；
- 质保金额默认 round2(基数×比例)，可填协议确定金额并记录差异原因；
- 质保未收 = 计划金额 − 已收质保（RETENTION_RECEIPT 且引用该计划）；
- 到期状态按 Asia/Shanghai 当日：已收清 / 逾期 / 今日到期 / 7日内 / 30日内 / 未到期 / 待补齐（无到期日）；
- 修改/撤销 = 追加反向凭证与原因（void 原记录 + is_reversal 新记录），不物理删除；
- 历史事实不因订单撤销自动删除；仅已确认有效订单可记录真实账目。
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.common.errors import BusinessError
from apps.common.money import D, round2

from .models import InvoiceEntry, OrderConfirmation, PaymentEntry, RetentionPlan

DUE_OVERDUE, DUE_TODAY, DUE_7D, DUE_30D, DUE_LATER, DUE_CLEARED, DUE_PENDING = ("overdue", "today", "7d", "30d", "later", "cleared", "pending")


def biz_date():
    return timezone.localdate()


def _active_payments(order):
    return order.payments.filter(void=False)


def _payment_sums(order):
    """求和口径：仅计非 void 且非反向凭证（冲销=void 原记录+追加审计用反向凭证，不双算）。"""
    plus = D("0")
    minus = D("0")
    for p in _active_payments(order):
        if p.is_reversal:
            continue  # 反向凭证仅审计展示，不参与求和（原记录已 void）
        if p.kind == PaymentEntry.KINDS[3][0]:  # REFUND
            minus += D(p.amount)
        else:
            plus += D(p.amount)
    return plus, minus


def _invoice_sums(order):
    """求和口径：仅计非 void 且非反向凭证（冲红同冲销，不双算）。"""
    plus = D("0")
    minus = D("0")
    for inv in order.invoices.filter(void=False, is_reversal=False):
        plus += D(inv.gross_amount)
    return plus, minus


def retention_due_status(plan, today=None) -> str:
    """到期状态（Asia/Shanghai 当日；无到期日=待补齐，不假装未来）。"""
    if plan.status == RetentionPlan.STATUS[1][0]:  # CLOSED
        return DUE_CLEARED
    if plan.due_on is None:
        return DUE_PENDING
    received = sum((D(r.amount) for r in plan.receipts.filter(void=False, is_reversal=False)), D("0"))
    remaining = D(plan.amount) - received
    if remaining <= 0:
        return DUE_CLEARED
    today = today or biz_date()
    days = (plan.due_on - today).days
    if days < 0:
        return DUE_OVERDUE
    if days == 0:
        return DUE_TODAY
    if days <= 7:
        return DUE_7D
    if days <= 30:
        return DUE_30D
    return DUE_LATER


def plan_received(plan):
    return sum((D(r.amount) for r in plan.receipts.filter(void=False, is_reversal=False)), D("0"))


def finance_summary(order, today=None) -> dict:
    """单合同财务汇总（金额一律后端 Decimal 权威；不含任何越权内容）。"""
    receivable = D(order.contract_amount) if order.contract_amount is not None else None
    plus, minus = _payment_sums(order)
    received = plus - minus
    inv_plus, inv_minus = _invoice_sums(order)
    invoiced = inv_plus - inv_minus
    out = {
        "order_id": order.id,
        "internal_code": order.internal_code,
        "order_ref": order.order_ref,
        "customer_name": order.customer.name if order.customer_id else "",
        "project_name": order.project.name,
        "receivable": str(receivable) if receivable is not None else None,  # None=待补充，不视作 0
        "received": str(received),
        "unreceived": str(receivable - received) if receivable is not None else None,
        "over_received": bool(receivable is not None and received > receivable),
        "invoiced": str(invoiced),
        "uninvoiced": str(receivable - invoiced) if receivable is not None else None,
        "over_invoiced": bool(receivable is not None and invoiced > receivable),
    }
    plans = []
    total_unreceived = D("0")
    for plan in order.retention_plans.filter(status__in=["ACTIVE", "CLOSED"]):
        got = plan_received(plan)
        plans.append({
            "id": plan.id,
            "version": plan.version,
            "ratio": str(plan.ratio),
            "basis_gross": str(plan.basis_gross),
            "amount": str(plan.amount),
            "manual_amount": plan.manual_amount,
            "diff_note": plan.diff_note,
            "due_on": plan.due_on.isoformat() if plan.due_on else None,
            "received": str(got),
            "unreceived": str(D(plan.amount) - got),
            "status": plan.status,
            "due_status": retention_due_status(plan, today),
        })
        if plan.status == "ACTIVE":
            total_unreceived += D(plan.amount) - got
    out["retention"] = {"plans": plans, "total_unreceived": str(total_unreceived)}
    return out


def _assert_active_confirmed(order):
    if order.status != "CONFIRMED":
        raise BusinessError("仅已确认的合同/订单可记录真实资金账目", code="order_not_confirmed", http_status=409)


def _lock_order(order):
    """P4.1：统一订单行锁——同一合同的资金/计划写操作串行化（先锁订单再动明细，
    防止并发超收、重复版本与状态穿透）。"""
    return OrderConfirmation.objects.select_for_update().get(pk=order.pk)


def _check_kind(kind, choices, what):
    """P4.1：类型白名单——未在模型 choices 中的类型一律拒绝，防止脏数据进入统计口径。"""
    valid = {k for k, _ in choices}
    if kind not in valid:
        raise BusinessError(f"{what}仅支持：{'/'.join(sorted(valid))}", code="bad_kind", http_status=400)


def record_payment(order, user, data: dict) -> PaymentEntry:
    """登记回款（预付款/其他回款/质保金到账/退款）。金额 Decimal 正数；类型白名单；未来到账日拒绝；
    同订单有效凭据号唯一；质保金到账必须引用计划且不超计划；退款不得超过实际可退款余额；
    非退款超收需明确例外说明。所有资金写在同一合同的订单行锁内串行执行。"""
    _assert_active_confirmed(order)
    kind = data["kind"]
    _check_kind(kind, PaymentEntry.KINDS, "回款类型")
    amount = D(data["amount"])
    if amount <= 0:
        raise BusinessError("回款金额必须大于 0", code="bad_amount", http_status=400)
    if data["received_on"] > biz_date():
        raise BusinessError("实际到账日期不能是未来日期", code="future_date", http_status=400)
    with transaction.atomic():
        locked = _lock_order(order)
        if kind == "REFUND":
            # P4.1：退款正确减少实收，且不得超过实际可退款余额（有效收款合计 − 已退款合计）
            plus, minus = _payment_sums(locked)
            refundable = plus - minus
            if amount > refundable:
                raise BusinessError(
                    f"退款金额 {amount} 超过实际可退款余额 {refundable}（可退款余额 = 有效收款合计 − 已退款合计）。",
                    code="refund_exceeded", http_status=409)
        plan = None
        if kind == "RETENTION_RECEIPT":
            pid = data.get("retention_plan")
            if not pid:
                raise BusinessError("质保金到账必须选择对应的质保金计划", code="plan_required", http_status=400)
            plan = locked.retention_plans.filter(pk=pid, status="ACTIVE").first()
            if not plan:
                raise BusinessError("质保金计划不存在或已失效", code="bad_plan", http_status=400)
            if plan_received(plan) + amount > D(plan.amount):
                raise BusinessError(f"该计划质保金已收 {plan_received(plan)}，本次到账后超过计划金额 {plan.amount}", code="retention_exceeded", http_status=409)
        if kind != "REFUND" and locked.contract_amount is not None:
            # 超收检查（应收存在时；退款是减少实收，不适用超收口径）
            plus, minus = _payment_sums(locked)
            received_now = plus - minus
            if received_now + amount > D(locked.contract_amount):
                if not (data.get("over_reason") or "").strip():
                    raise BusinessError(f"本次回款将超过合同应收（已实收 {received_now}，应收 {locked.contract_amount}）。确属例外请填写超收说明。", code="over_received", http_status=409)
        from .models import normalize_order_ref

        if (data.get("receipt_ref") or "").strip() and locked.payments.filter(receipt_ref_norm=normalize_order_ref(data["receipt_ref"]), void=False, is_reversal=False).exists():
            raise BusinessError(f"凭据号 {data['receipt_ref']} 在该合同下已登记，禁止重复。", code="duplicate_receipt_ref", http_status=409)
        entry = PaymentEntry.objects.create(
            order=locked, kind=kind, amount=amount, received_on=data["received_on"], receipt_ref=(data.get("receipt_ref") or "").strip(),
            note_private=data.get("note_private") or "", over_reason=(data.get("over_reason") or "").strip(),
            idempotency_key=data.get("idempotency_key"), retention_plan=plan, created_by=user,
        )
        if plan is not None and plan_received(plan) >= D(plan.amount):
            plan.status = "CLOSED"
            plan.save(update_fields=["status"])
        return entry


def record_invoice(order, user, data: dict) -> InvoiceEntry:
    """登记开票（与回款严格分开）。票据类型白名单；未来开票日拒绝；同订单有效票号唯一。"""
    _assert_active_confirmed(order)
    kind = data.get("kind") or "VAT"
    _check_kind(kind, InvoiceEntry.KINDS, "票据类型")
    gross = D(data["gross_amount"])
    if gross <= 0:
        raise BusinessError("开票金额必须大于 0", code="bad_amount", http_status=400)
    if data["issued_on"] > biz_date():
        raise BusinessError("开票日期不能是未来日期", code="future_date", http_status=400)
    from .models import normalize_order_ref

    with transaction.atomic():
        locked = _lock_order(order)
        if (data.get("invoice_number") or "").strip() and locked.invoices.filter(invoice_number_norm=normalize_order_ref(data["invoice_number"]), void=False, is_reversal=False).exists():
            raise BusinessError(f"发票/票据号 {data['invoice_number']} 在该合同下已登记，禁止重复。", code="duplicate_invoice_number", http_status=409)
        return InvoiceEntry.objects.create(
            order=locked, kind=kind, invoice_number=(data.get("invoice_number") or "").strip(),
            issued_on=data["issued_on"], gross_amount=gross, note_private=data.get("note_private") or "",
            idempotency_key=data.get("idempotency_key"), created_by=user,
        )


def set_retention_plan(order, user, data: dict) -> RetentionPlan:
    """设置/调整质保金计划：默认一合同一计划（replace=true 替代全部生效计划，保留历史）；
    多到期段可用 replace=false 追加，但生效计划合计≤应收基数。比例/金额切换明确计算基数。
    P4.1：版本号 = 该合同历史最大版本 + 1（数据库唯一约束兜底）；计划写在同一订单行锁内；
    已收质保金的计划不得被直接替代（已收金额不得静默丢失）。"""
    _assert_active_confirmed(order)
    if order.contract_amount is None:
        raise BusinessError("合同金额待补充：不能设置质保金计划（不擅自视作 0）", code="no_basis", http_status=400)
    basis = D(order.contract_amount)
    manual = bool(data.get("manual_amount"))
    if manual:
        amount = D(data["amount"])
        if amount <= 0 or amount > basis:
            raise BusinessError(f"协议质保金额应大于 0 且不超过合同应收 {basis}", code="bad_amount", http_status=400)
        if not (data.get("diff_note") or "").strip():
            raise BusinessError("协议确定金额与默认计算不一致时必须填写差异原因", code="note_required", http_status=400)
    else:
        ratio = D(data.get("ratio", "0"))
        if ratio < 0 or ratio >= 1:
            raise BusinessError("质保金比例应在 0～1 之间，例如 0.10 表示 10%", code="bad_ratio", http_status=400)
        amount = round2(basis * ratio)
    due_on = data.get("due_on")
    replace = bool(data.get("replace", True))
    with transaction.atomic():
        locked = _lock_order(order)
        actives = list(locked.retention_plans.filter(status="ACTIVE").order_by("-id"))
        others = sum((D(p.amount) for p in actives if not replace), D("0"))
        if others + amount > basis:
            raise BusinessError(f"质保金计划合计（{others + amount}）超过合同应收 {basis}", code="retention_sum_exceeded", http_status=409)
        if replace:
            # P4.1：部分收款的计划不得被静默替代——已收金额必须先明确处理（冲销对应到账或完成结清）
            received = {p.id: plan_received(p) for p in actives}
            hit = [p for p in actives if received[p.id] > 0]
            if hit:
                raise BusinessError(
                    f"计划 V{hit[0].version} 已收质保金 {received[hit[0].id]}：不能直接替代。"
                    "请先冲销对应的质保金到账记录或完成结清后再调整，避免已收金额丢失。",
                    code="retention_received_exists", http_status=409)
        # P4.1：版本号取该合同历史最大版本 + 1（含已替代/已收清计划；无生效计划时也不回退到 1）
        max_v = locked.retention_plans.aggregate(m=Max("version"))["m"] or 0
        plan = RetentionPlan.objects.create(
            order=locked, ratio=(data.get("ratio", "0") if not manual else "0"), basis_gross=basis, amount=amount,
            manual_amount=manual, diff_note=(data.get("diff_note") or "").strip(), due_on=due_on,
            version=max_v + 1, created_by=user,
        )
        if replace:
            for p in actives:
                p.status = "SUPERSEDED"
                p.superseded_by = plan
                p.save(update_fields=["status", "superseded_by"])
        return plan


def reverse_entry(kind: str, entry_id: int, user, reason: str):
    """受控冲销/冲红：void 原记录 + 追加反向凭证（is_reversal）与原由，不物理删除。
    反向凭证本身不可再冲销（撤销冲销=新登记一笔正向记录并说明）。
    P4.1：冲销质保金到账后重新计算计划状态（已收清计划回退生效并重新计未收）；
    先锁订单再锁明细，与登记侧锁序一致。"""
    if not (reason or "").strip():
        raise BusinessError("冲销/冲红必须填写原因", code="reason_required", http_status=400)
    if kind == "payments":
        entry = PaymentEntry.objects.select_related("order").get(pk=entry_id)
        _assert_active_confirmed(entry.order)
        with transaction.atomic():
            _lock_order(entry.order)
            entry = PaymentEntry.objects.select_for_update().get(pk=entry_id)
            if entry.void:
                raise BusinessError("该回款已冲销", code="already_void", http_status=409)
            if entry.is_reversal:
                raise BusinessError("反向凭证不可再次冲销；如需撤销冲销请新登记一笔正向回款并说明。", code="reversal_locked", http_status=409)
            if entry.kind == "REFUND":
                raise BusinessError("退款记录不可再次冲销；如需更正请新登记回款并说明。", code="refund_locked", http_status=409)
            entry.void = True
            entry.reverse_reason = reason[:300]
            entry.save(update_fields=["void", "reverse_reason"])
            PaymentEntry.objects.create(order=entry.order, kind=entry.kind, amount=entry.amount, currency=entry.currency,
                                        received_on=entry.received_on, receipt_ref="", note_private=(entry.note_private or ""),
                                        is_reversal=True, reversal_of=entry, reverse_reason=reason[:300], created_by=user)
            # P4.1：冲销质保金到账后重算计划状态（收清 → 生效，未收重新可见）
            if entry.retention_plan_id:
                plan = entry.retention_plan
                if plan.status == "CLOSED" and plan_received(plan) < D(plan.amount):
                    plan.status = "ACTIVE"
                    plan.save(update_fields=["status"])
        return entry
    if kind == "invoices":
        entry = InvoiceEntry.objects.select_related("order").get(pk=entry_id)
        _assert_active_confirmed(entry.order)
        with transaction.atomic():
            _lock_order(entry.order)
            entry = InvoiceEntry.objects.select_for_update().get(pk=entry_id)
            if entry.void:
                raise BusinessError("该开票已冲红", code="already_void", http_status=409)
            if entry.is_reversal:
                raise BusinessError("红字票据不可再次冲红；如需更正请新登记开票并说明。", code="reversal_locked", http_status=409)
            entry.void = True
            entry.reverse_reason = reason[:300]
            entry.save(update_fields=["void", "reverse_reason"])
            InvoiceEntry.objects.create(order=entry.order, kind=entry.kind, invoice_number="", issued_on=entry.issued_on,
                                        gross_amount=entry.gross_amount, note_private=(entry.note_private or ""),
                                        is_reversal=True, reversal_of=entry, reverse_reason=reason[:300], created_by=user)
        return entry
    raise BusinessError("未知冲销类型", code="not_found", http_status=404)
