from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.service import audit
from apps.common.errors import BusinessError
from apps.common.params import bool_param, decimal_param, int_param, str_param
from apps.common.renderers import BINARY_RENDERERS
from apps.common.roles import HasCap, can
from apps.organizations.models import ensure_business_option
from apps.projects.scope import visible_projects

from . import services
from .models import ContractDocument, ContractLine, ContractRevision, InvoiceEntry, OrderConfirmation, OrderSupplyLine, PaymentEntry, RetentionPlan, normalize_order_ref


def _set_internal_code(order, code):
    order.internal_code = code
    order.save(update_fields=["internal_code"])
    return order


def _json_safe(data):
    """幂等记录 response_json 只存 JSON 可序列化值（datetime/Decimal 转字符串）。"""
    import json
    from decimal import Decimal

    from django.core.serializers.json import DjangoJSONEncoder

    class Enc(DjangoJSONEncoder):
        def default(self, o):
            if isinstance(o, Decimal):
                return str(o)
            return super().default(o)

    return json.loads(json.dumps(data, cls=Enc))


class OrderSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source="project.name", read_only=True)
    legal_entity_name = serializers.CharField(source="legal_entity.short_name", read_only=True)
    customer_name = serializers.CharField(source="customer.name", read_only=True, default="")
    quote_code = serializers.SerializerMethodField()
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    basis_label = serializers.CharField(source="get_basis_display", read_only=True)
    confirmed_by_name = serializers.CharField(source="confirmed_by.name", read_only=True, default="")
    performance_id = serializers.SerializerMethodField()
    contract_code = serializers.CharField(source="contract_document.internal_code", read_only=True, default="")
    supply_lines = serializers.SerializerMethodField()
    supply_lines_gross_total = serializers.SerializerMethodField()
    amount_diff = serializers.SerializerMethodField()
    finance_summary = serializers.SerializerMethodField()

    class Meta:
        model = OrderConfirmation
        fields = [
            "id", "project", "project_name", "quote", "quote_revision", "quote_code",
            "legal_entity", "legal_entity_name", "customer", "customer_name",
            "basis", "basis_label", "order_ref", "internal_code", "signed_on",
            "contract_amount", "payment_terms", "delivery_terms", "shipped_on", "stock_prep_ref",
            "amount_diff_reason", "supply_lines_gross_total", "amount_diff", "finance_summary",
            "product_summary", "reason", "status", "status_label", "lock_version",
            "contract_document", "contract_code", "supply_lines",
            "confirmed_by_name", "confirmed_at", "revoke_reason", "revoked_at",
            "created_at", "updated_at", "performance_id",
        ]
        read_only_fields = ["status", "internal_code", "lock_version", "confirmed_at", "revoke_reason", "revoked_at", "updated_at"]
        extra_kwargs = {"legal_entity": {"required": False}}
        validators = []

    def _include_prices(self):
        return type(self) is OrderSerializer

    def get_quote_code(self, obj):
        if not obj.quote_id:
            return ""
        return f"{obj.quote.code}-V{obj.quote_revision.version}" if obj.quote_revision_id else obj.quote.code

    def get_performance_id(self, obj):
        p = getattr(obj, "performance", None)
        return p.id if p else None

    def get_supply_lines(self, obj):
        show_price = self._include_prices()
        out = []
        for ln in obj.supply_lines.all():
            row = {
                "id": ln.id, "product": ln.product_id, "supply_option": ln.supply_option_id,
                "supply_type": ln.supply_type, "name": ln.name, "model": ln.model,
                "spec": ln.spec, "qty": str(ln.qty), "unit": ln.unit,
            }
            if show_price:
                row.update({
                    "unit_price": str(ln.unit_price) if ln.unit_price is not None else None,
                    "tax_rate": str(ln.tax_rate) if ln.tax_rate is not None else None,
                    "line_net": str(ln.line_net) if ln.line_net is not None else None,
                    "line_tax": str(ln.line_tax) if ln.line_tax is not None else None,
                    "line_gross": str(ln.line_gross) if ln.line_gross is not None else None,
                })
            out.append(row)
        return out

    def get_supply_lines_gross_total(self, obj):
        from decimal import Decimal

        lines = list(obj.supply_lines.all())
        priced = [ln.line_gross for ln in lines if ln.line_gross is not None]
        if not priced:
            return None
        return str(sum(priced, Decimal("0.00")))

    def get_amount_diff(self, obj):
        from decimal import Decimal

        if obj.contract_amount is None:
            return None
        lines = list(obj.supply_lines.all())
        priced = [ln.line_gross for ln in lines if ln.line_gross is not None]
        if not priced or len(priced) != len(lines):
            return None
        diff = obj.contract_amount - sum(priced, Decimal("0.00"))
        return str(diff) if diff != 0 else "0.00"

    def get_finance_summary(self, obj):
        req = self.context.get("request")
        if not req or not can(req.user, "finance.read"):
            return None
        from .finance import _invoice_sums, _payment_sums
        from apps.common.money import D

        plus, minus = _payment_sums(obj)
        received = plus - minus
        inv_plus, inv_minus = _invoice_sums(obj)
        invoiced = inv_plus - inv_minus
        receivable = D(obj.contract_amount) if obj.contract_amount is not None else None
        return {
            "receivable": str(receivable) if receivable is not None else None,
            "received": str(received),
            "unreceived": str(receivable - received) if receivable is not None else None,
            "over_received": bool(receivable is not None and received > receivable),
            "invoiced": str(invoiced),
            "uninvoiced": str(receivable - invoiced) if receivable is not None else None,
            "over_invoiced": bool(receivable is not None and invoiced > receivable),
        }

    def validate(self, data):
        proj = data.get("project") or (self.instance.project if self.instance else None)
        q = data.get("quote")
        rev = data.get("quote_revision")
        if rev and not q:
            q = data["quote"] = rev.quote
        if q:
            # R02-02：报价可无项目。已关联项目的报价不得被跨项目套用；无项目报价发起订单时必须选择真实项目（order.project 必填）
            if q.project_id is not None and proj and q.project_id != proj.id:
                raise serializers.ValidationError({"quote": "报价不属于该项目"})
            if q.status == "CANCELLED":
                raise serializers.ValidationError({"quote": "报价已取消"})
            # 绑定冻结版本：未指定时取最新已生成版本；没有冻结版本的报价不能作为订单依据
            from apps.quotations.models import QuoteRevision

            if rev is None:
                rev = QuoteRevision.objects.filter(quote=q, status=QuoteRevision.GENERATED).order_by("-version").first()
                if rev is None:
                    raise serializers.ValidationError({"quote": "该报价尚无已生成（冻结）的版本"})
                data["quote_revision"] = rev
            elif rev.quote_id != q.id or rev.status != QuoteRevision.GENERATED:
                raise serializers.ValidationError({"quote_revision": "必须选择该报价已生成（冻结）的版本"})
            if data["quote_revision"].is_trial:
                raise serializers.ValidationError({"quote_revision": "试用报价（模板未签收）不能作为合同/订单依据"})
            if data.get("legal_entity") and data["legal_entity"].id != q.legal_entity_id:
                raise serializers.ValidationError({"legal_entity": "出具主体必须与报价一致"})
            if data.get("customer") and data["customer"].id != q.recipient_id:
                raise serializers.ValidationError({"customer": "客户必须与报价接收客户一致"})
            data["legal_entity"] = q.legal_entity
            data["customer"] = q.recipient
        ent = data.get("legal_entity") or (self.instance.legal_entity if self.instance else None)
        if not ent:
            raise serializers.ValidationError({"legal_entity": "请选择出具主体"})
        if data.get("contract_amount") is not None and data["contract_amount"] < 0:
            raise serializers.ValidationError({"contract_amount": "金额不能为负"})
        if data.get("contract_document"):
            doc = data["contract_document"]
            cust = data.get("customer") or (self.instance.customer if self.instance else None)
            if proj and doc.project_id != proj.id:
                raise serializers.ValidationError({"contract_document": "合同文档不属于该项目"})
            if doc.legal_entity_id != ent.id:
                raise serializers.ValidationError({"contract_document": "合同文档出具主体不一致"})
            if cust and doc.customer_id != cust.id:
                raise serializers.ValidationError({"contract_document": "合同文档客户不一致"})
        if "order_ref" in data or not self.instance:
            data["order_ref"] = (data.get("order_ref") or "").strip()
        # R02-05：外部号可空；有外部号时同主体有效编号唯一（视图层 409），无号不生成虚假合同号
        return data


class OrderSafeSerializer(OrderSerializer):
    """无报价权限且无合同金额权限的视图（RC2 口径下的财务）：无合同金额；也不暴露报价编号。"""

    class Meta(OrderSerializer.Meta):
        fields = [f for f in OrderSerializer.Meta.fields if f not in ("contract_amount", "supply_lines_gross_total", "amount_diff", "amount_diff_reason", "quote", "quote_revision", "quote_code")]


class OrderQuoteSerializer(OrderSerializer):
    """有报价权限但无合同金额权限（RC3 收口 D-2：财务）：可见关联报价编号，不见合同金额。"""

    class Meta(OrderSerializer.Meta):
        fields = [f for f in OrderSerializer.Meta.fields if f not in ("contract_amount", "supply_lines_gross_total", "amount_diff", "amount_diff_reason")]


def order_serializer_for(user):
    if can(user, "order.amount"):
        return OrderSerializer
    return OrderQuoteSerializer if can(user, "quote.access") else OrderSafeSerializer


def order_payload(o, user):
    return order_serializer_for(user)(o).data


class OrderViewSet(viewsets.ModelViewSet):
    permission_classes = [HasCap.of("order.confirm", read_cap="order.access")]
    http_method_names = ["get", "post", "patch", "delete"]

    def destroy(self, request, *a, **kw):
        if not can(request.user, "order.delete"):
            raise PermissionDenied("当前账号没有删除合同/订单确认的权限")
        from apps.performances.models import Performance

        with transaction.atomic():
            obj = OrderConfirmation.objects.select_for_update().get(pk=self.get_object().pk)
            oid, ref = obj.id, obj.order_ref or obj.internal_code or f"#{obj.id}"
            # 按外键依赖顺序清理关联财务流水与自动生成的业绩
            Performance.objects.filter(order_confirmation=obj).delete()
            PaymentEntry.objects.filter(order=obj, reversal_of__isnull=False).delete()
            PaymentEntry.objects.filter(order=obj).delete()
            InvoiceEntry.objects.filter(order=obj, reversal_of__isnull=False).delete()
            InvoiceEntry.objects.filter(order=obj).delete()
            RetentionPlan.objects.filter(order=obj).update(superseded_by=None)
            RetentionPlan.objects.filter(order=obj).delete()
            obj.supply_lines.all().delete()
            obj.delete()
            audit(request, "delete", "order", oid, f"删除合同/订单确认 {ref}")
        return Response(status=204)

    def get_serializer_class(self):
        return order_serializer_for(self.request.user)

    def get_queryset(self):
        qs = (
            OrderConfirmation.objects.select_related("project", "legal_entity", "customer", "quote", "quote_revision", "confirmed_by", "contract_document")
            .prefetch_related("supply_lines", "payments", "invoices")
            .filter(project__in=visible_projects(self.request.user))
        )
        p = self.request.query_params
        if (pid := int_param(p.get("project"), "project")) is not None:
            qs = qs.filter(project_id=pid)
        if (eid := int_param(p.get("legal_entity"), "legal_entity")) is not None:
            qs = qs.filter(legal_entity_id=eid)
        if (cid := int_param(p.get("customer"), "customer")) is not None:
            qs = qs.filter(customer_id=cid)
        if s := p.get("status"):
            qs = qs.filter(status=s)
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(
                Q(order_ref__icontains=q)
                | Q(internal_code__icontains=q)
                | Q(customer__name__icontains=q)
                | Q(project__name__icontains=q)
                | Q(stock_prep_ref__icontains=q)
                | Q(product_summary__icontains=q)
            )
        for f, lookup in (("signed_from", "signed_on__gte"), ("signed_to", "signed_on__lte")):
            if d := p.get(f):
                try:
                    from datetime import date as _date

                    qs = qs.filter(**{lookup: _date.fromisoformat(d)})
                except ValueError:
                    raise serializers.ValidationError({f: "日期格式应为 YYYY-MM-DD"})
        raw_st = p.getlist("supply_type_ids") if hasattr(p, "getlist") else ([p.get("supply_type_ids")] if p.get("supply_type_ids") else [])
        st_ids = []
        for item in raw_st:
            for part in str(item or "").split(","):
                part = part.strip()
                if part.isdigit():
                    st_ids.append(int(part))
        if st_ids:
            from apps.organizations.models import BusinessOption

            names = list(BusinessOption.objects.filter(pk__in=st_ids, kind="SUPPLY_TYPE").values_list("name", flat=True))
            qs = qs.filter(Q(supply_lines__supply_option_id__in=st_ids) | Q(supply_lines__supply_type__in=names)).distinct()
        return qs

    def _supply_lines(self, payload, user=None):
        """R02-07 / R03-04：结构化供货行入参校验（列表；qty 正数；单位必填；可选含税单价与税率）。"""
        raw = payload or []
        if not isinstance(raw, list) or len(raw) > 200:
            raise BusinessError("供货明细必须是列表（最多 200 行）", code="bad_supply_lines", http_status=400)
        allow_price = user is None or can(user, "order.amount")
        out = []
        for i, ln in enumerate(raw):
            if not isinstance(ln, dict):
                raise BusinessError(f"供货明细第 {i + 1} 行格式错误", code="bad_supply_lines", http_status=400)
            qty = decimal_param(ln.get("qty"), "qty", 14, 3, required=True)
            if qty <= 0:
                raise BusinessError(f"供货明细第 {i + 1} 行数量必须大于 0", code="bad_supply_lines", http_status=400)
            unit = str_param(ln.get("unit"), "unit", 10, required=True)
            up = ln.get("unit_price")
            if up not in (None, ""):
                if not allow_price:
                    raise PermissionDenied("当前角色不能录入供货明细单价")
                up = decimal_param(up, "unit_price", 14, 2, required=True)
                if up < 0:
                    raise BusinessError(f"供货明细第 {i + 1} 行单价不能为负", code="bad_supply_lines", http_status=400)
            else:
                up = None
            tr = ln.get("tax_rate")
            if tr not in (None, ""):
                tr = decimal_param(tr, "tax_rate", 5, 4, required=True)
                if not (0 <= tr < 1):
                    raise BusinessError(f"供货明细第 {i + 1} 行税率应在 0～1 之间", code="bad_supply_lines", http_status=400)
            else:
                tr = decimal_param("0.13", "tax_rate", 5, 4) if up is not None else None
            out.append({
                "product": ln.get("product"),
                "supply_option": ln.get("supply_option"),
                "supply_type": (ln.get("supply_type") or "")[:60],
                "name": (ln.get("name") or "")[:120],
                "model": (ln.get("model") or "")[:80],
                "spec": (ln.get("spec") or "")[:200],
                "qty": qty,
                "unit": unit,
                "unit_price": up,
                "tax_rate": tr,
            })
        return out

    def _save_supply_lines(self, order, lines):
        from apps.common.money import gross_final_line
        from apps.organizations.models import BusinessOption, normalize_name
        from apps.products.models import Product

        for i, ln in enumerate(lines):
            product = Product.objects.filter(pk=ln["product"]).first() if ln.get("product") else None
            supply_type = ln["supply_type"]
            supply_option = BusinessOption.objects.filter(pk=ln["supply_option"], kind="SUPPLY_TYPE").first() if ln.get("supply_option") else None
            if supply_option and not supply_type:
                supply_type = supply_option.name
            elif not supply_type and product and product.supply_type_id:
                supply_option = product.supply_type
                supply_type = supply_option.name
            elif supply_type and not supply_option:
                supply_option = BusinessOption.objects.filter(kind="SUPPLY_TYPE", normalized_name=normalize_name(supply_type), active=True).first()
            up, tr = ln.get("unit_price"), ln.get("tax_rate")
            if up is not None:
                l_net, l_tax, l_gross = gross_final_line(ln["qty"], up, tr if tr is not None else 0)
            else:
                l_net = l_tax = l_gross = None
            OrderSupplyLine.objects.create(
                order=order, sort=i, product=product, supply_option=supply_option, supply_type=supply_type,
                name=ln["name"] or (product.name if product else ""), model=ln["model"] or (product.model if product else ""),
                spec=ln["spec"], qty=ln["qty"], unit=ln["unit"],
                unit_price=up, tax_rate=tr, line_net=l_net, line_tax=l_tax, line_gross=l_gross,
            )

    def _check_amount_diff(self, order):
        from decimal import Decimal

        if order.contract_amount is None:
            return
        lines = list(order.supply_lines.all())
        if not lines or any(ln.line_gross is None for ln in lines):
            return
        total = sum((ln.line_gross for ln in lines), Decimal("0.00"))
        if total != order.contract_amount and not (order.amount_diff_reason or "").strip():
            raise BusinessError(
                f"供货明细含税合计（{total}）与合同头金额（{order.contract_amount}）存在差额（{order.contract_amount - total}），"
                "请填写差异原因（系统不会自动修改合同头金额）。",
                code="amount_diff_reason_required",
                http_status=400,
            )

    def create(self, request, *a, **kw):
        user = request.user
        data = dict(request.data)
        key = str_param(data.pop("idempotency_key", None) or request.headers.get("Idempotency-Key"), "idempotency_key", 64) or None
        confirm_now = bool_param(data.pop("confirm_now", False))
        supply_lines = self._supply_lines(data.pop("supply_lines", None), user=user)
        if not can(user, "order.amount") and data.get("contract_amount") not in (None, ""):
            raise PermissionDenied("当前角色不能录入合同金额（由负责人或商务维护）")
        if not can(user, "quote.access") and (data.get("quote") not in (None, "") or data.get("quote_revision") not in (None, "")):
            raise PermissionDenied("当前角色不能关联报价（无报价权限）")
        if data.get("contract_document") not in (None, "") and not can(user, "contract.doc"):
            raise PermissionDenied("当前角色不能绑定合同文档")
        s = OrderSerializer(data=data)
        s.is_valid(raise_exception=True)
        fp = services.fingerprint({**s.validated_data, "confirm_now": confirm_now, "supply_lines": supply_lines})
        if key:
            existing = OrderConfirmation.objects.filter(idempotency_key=key).first()
            if existing:
                if existing.idempotency_fingerprint != fp:
                    raise BusinessError("同一幂等键已用于内容不同的请求，请刷新页面后重新提交。", code="idempotency_conflict")
                return Response(self.get_serializer(existing).data, status=200)
        norm = normalize_order_ref(s.validated_data["order_ref"])
        if norm and OrderConfirmation.objects.filter(legal_entity=s.validated_data["legal_entity"], order_ref_norm=norm).exclude(status="REVOKED").exists():
            raise BusinessError(f"合同/订单号 {s.validated_data['order_ref']} 在该出具主体下已登记，禁止重复。", code="duplicate_order")
        try:
            with transaction.atomic():
                o = s.save(created_by=user, idempotency_key=key, idempotency_fingerprint=fp)
                from apps.common.retry import create_with_code

                code = create_with_code(lambda: services.next_order_code_for(o.legal_entity), lambda c: _set_internal_code(o, c))
                self._save_supply_lines(o, supply_lines)
                self._check_amount_diff(o)
                ensure_business_option("PAYMENT_TERM", o.payment_terms)
                ensure_business_option("DELIVERY_TERM", o.delivery_terms)
        except IntegrityError:
            # 并发：另一请求已用同一幂等键或同一订单号插入
            if key and (existing := OrderConfirmation.objects.filter(idempotency_key=key).first()):
                if existing.idempotency_fingerprint == fp:
                    return Response(self.get_serializer(existing).data, status=200)
                raise BusinessError("同一幂等键已用于内容不同的请求。", code="idempotency_conflict")
            raise BusinessError(f"合同/订单号 {s.validated_data['order_ref']} 已被同时登记，禁止重复。", code="duplicate_order")
        audit(request, "create", "order", o.id, f"登记确认依据 {o.get_basis_display()} {o.order_ref or '（无外部编号）'} 内部号 {o.internal_code}")
        similar = None
        if confirm_now:
            o = services.confirm_order(o.id, user)  # 失败则整个请求回滚（WriteTransactionMiddleware），不会留下草稿
            similar = services.similar_active_order(o)
            audit(request, "confirm", "order", o.id, "确认订单并生成业绩")
        payload = self.get_serializer(o).data
        if similar:
            payload["similar_order"] = similar.id
        return Response(payload, status=201)

    def partial_update(self, request, pk=None):
        """R03-04：草稿订单编辑（仅 DRAFT，select_for_update + expected_version 乐观锁 + 同事务替换供货行）。"""
        self.get_object()
        with transaction.atomic():
            o = OrderConfirmation.objects.select_for_update().get(pk=pk)
            if o.status != "DRAFT":
                raise BusinessError("仅待确认（DRAFT）状态的合同/订单允许直接编辑；已确认订单请走受控更正流程。", code="order_not_draft", http_status=409)
            expected = int_param(request.data.get("expected_version"), "expected_version")
            if expected is None or expected != o.lock_version:
                raise BusinessError("该合同草稿已被他人修改，请刷新后重试。", code="version_conflict", http_status=409)
            data = dict(request.data)
            data.pop("expected_version", None)
            has_lines = "supply_lines" in data
            raw_lines = data.pop("supply_lines", None)
            if not can(request.user, "order.amount") and data.get("contract_amount") not in (None, ""):
                raise PermissionDenied("当前角色不能修改合同金额")
            allowed = ("order_ref", "signed_on", "contract_amount", "payment_terms", "delivery_terms", "shipped_on", "stock_prep_ref", "amount_diff_reason", "product_summary", "reason", "customer", "legal_entity")
            patch_data = {k: v for k, v in data.items() if k in allowed}
            s = OrderSerializer(o, data=patch_data, partial=True)
            s.is_valid(raise_exception=True)
            norm = normalize_order_ref(patch_data.get("order_ref", o.order_ref))
            ent = s.validated_data.get("legal_entity", o.legal_entity)
            if norm and OrderConfirmation.objects.filter(legal_entity=ent, order_ref_norm=norm).exclude(status="REVOKED").exclude(pk=o.pk).exists():
                raise BusinessError(f"合同/订单号 {patch_data.get('order_ref')} 在该出具主体下已登记，禁止重复。", code="duplicate_order", http_status=409)
            o = s.save()
            ensure_business_option("PAYMENT_TERM", o.payment_terms)
            ensure_business_option("DELIVERY_TERM", o.delivery_terms)
            if has_lines:
                lines = self._supply_lines(raw_lines, user=request.user)
                o.supply_lines.all().delete()
                self._save_supply_lines(o, lines)
            self._check_amount_diff(o)
            o.lock_version += 1
            o.save(update_fields=["lock_version", "updated_at"])
        audit(request, "update", "order", o.id, f"编辑合同草稿 {o.internal_code}")
        return Response(self.get_serializer(self.get_queryset().get(pk=o.pk)).data)

    @action(detail=True, methods=["post"], url_path="shipping")
    def set_shipping(self, request, pk=None):
        """R03-04：登记或更新实际发货日期/备货单号（不改变合同金额、明细或状态；发货日期不等同实际交付日期）。"""
        self.get_object()
        with transaction.atomic():
            o = OrderConfirmation.objects.select_for_update().get(pk=pk)
            if o.status == "REVOKED":
                raise BusinessError("已撤销的合同不能修改发货信息", code="revoked", http_status=409)
            changed = []
            if "shipped_on" in request.data:
                v = request.data.get("shipped_on")
                if v in (None, ""):
                    o.shipped_on = None
                else:
                    try:
                        from datetime import date as _date

                        o.shipped_on = _date.fromisoformat(str(v))
                    except ValueError:
                        raise BusinessError("发货日期格式应为 YYYY-MM-DD", code="bad_date", http_status=400)
                changed.append("shipped_on")
            if "stock_prep_ref" in request.data:
                o.stock_prep_ref = str_param(request.data.get("stock_prep_ref"), "stock_prep_ref", 80) or ""
                changed.append("stock_prep_ref")
            if changed:
                o.save(update_fields=changed + ["updated_at"])
                audit(request, "update_shipping", "order", o.id, f"更新合同 {o.internal_code} 发货/备货信息")
        return Response(self.get_serializer(self.get_queryset().get(pk=o.pk)).data)

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        self.get_object()
        o = services.confirm_order(int(pk), request.user)
        audit(request, "confirm", "order", o.id, f"确认订单 {o.order_ref or '(负责人确认)'} 并生成业绩")
        return Response(self.get_serializer(o).data)

    @action(detail=True, methods=["post"], url_path="amount")
    def set_amount(self, request, pk=None):
        """负责人/商务补录或更正合同金额（财务确认时不录金额，D5）；同步订单生成的业绩金额。"""
        from apps.common.params import decimal_param
        from apps.performances.models import Performance

        if not can(request.user, "order.amount"):
            raise PermissionDenied("仅负责人或商务可维护合同金额")
        self.get_object()
        o = OrderConfirmation.objects.select_for_update().get(pk=pk)
        if o.status == "REVOKED":
            raise BusinessError("已撤销的确认记录不能修改金额", code="revoked")
        o.contract_amount = decimal_param(request.data.get("contract_amount"), "contract_amount", 16, 2, required=True)
        o.save(update_fields=["contract_amount"])
        Performance.objects.filter(order_confirmation=o, source="ORDER").exclude(status="REVOKED").update(internal_amount=o.contract_amount)
        audit(request, "set_amount", "order", o.id, "更新合同金额")
        return Response(self.get_serializer(o).data)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        if not can(request.user, "order.revoke"):
            raise PermissionDenied("仅部门负责人可撤销确认")
        self.get_object()
        o = services.revoke_order(int(pk), request.user, str_param(request.data.get("reason"), "reason", 300))
        audit(request, "revoke", "order", o.id, f"撤销确认：{o.revoke_reason}")
        return Response(self.get_serializer(o).data)


# ============================================================ R02-09 合同文档（草稿→正式生成→签署登记→订单确认→履约）
def contract_template_signed(entity):
    """合同模板批准（独立于报价签收，按当前版本与合同主体配置哈希联合校验）。"""
    return entity.current_contract_signoff() is not None


class ContractLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractLine
        fields = ["id", "supply_type", "name", "model", "spec", "unit", "qty", "unit_price", "tax_rate", "line_gross", "line_net", "line_tax", "remark"]
        extra_kwargs = {"line_gross": {"read_only": True}, "line_net": {"read_only": True}, "line_tax": {"read_only": True}}


class ContractRevisionSerializer(serializers.ModelSerializer):
    lines = ContractLineSerializer(many=True, read_only=True)
    total_gross = serializers.SerializerMethodField()
    created_by_name = serializers.CharField(source="created_by.name", read_only=True, default="")
    generated_by_name = serializers.CharField(source="generated_by.name", read_only=True, default="")

    class Meta:
        model = ContractRevision
        fields = ["id", "document", "version", "status", "lock_version", "template_version", "snapshot_sha256", "pdf_sha256", "pdf_size",
                  "delivery_terms", "delivery_place", "transport_terms", "quality_terms", "acceptance_terms", "warranty_terms",
                  "after_sales_terms", "payment_terms", "retention_terms", "invoice_terms", "breach_terms", "dispute_terms",
                  "other_terms", "remark", "signed_place", "lines", "total_gross", "created_by_name", "created_at", "generated_by_name", "generated_at"]
        read_only_fields = ["document", "version", "status", "lock_version", "template_version", "snapshot_sha256", "pdf_sha256", "pdf_size", "generated_at"]

    def get_total_gross(self, obj):
        from django.db.models import Sum

        return str(obj.lines.aggregate(s=Sum("line_gross"))["s"] or 0)


class ContractDocumentSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source="project.name", read_only=True)
    legal_entity_name = serializers.CharField(source="legal_entity.short_name", read_only=True)
    customer_name = serializers.CharField(source="customer.name", read_only=True, default="")
    quote_code = serializers.SerializerMethodField()
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    current_revision_id = serializers.IntegerField(read_only=True, default=None)
    current_revision_status = serializers.CharField(source="current_revision.status", read_only=True, default="")
    current_revision_version = serializers.IntegerField(source="current_revision.version", read_only=True, default=None)
    total_gross = serializers.SerializerMethodField()
    revisions = serializers.SerializerMethodField()
    order_id = serializers.SerializerMethodField()

    class Meta:
        model = ContractDocument
        fields = ["id", "internal_code", "project", "project_name", "legal_entity", "legal_entity_name", "customer", "customer_name",
                  "recipient_contact", "source_quote_revision", "quote_code", "title", "status", "status_label", "current_revision_id",
                  "current_revision_status", "current_revision_version", "external_ref", "signed_on", "signing_note",
                  "signing_attachment_name", "cancelled_reason", "total_gross", "revisions", "order_id", "created_at", "updated_at"]
        read_only_fields = ["internal_code", "status", "current_revision", "signed_on", "signing_note", "signing_attachment_name", "cancelled_reason"]

    def get_quote_code(self, obj):
        if not obj.source_quote_revision_id:
            return ""
        q = obj.source_quote_revision.quote
        return f"{q.code}-V{obj.source_quote_revision.version}"

    def get_total_gross(self, obj):
        rev = obj.current_revision
        if not rev:
            return "0"
        return str(sum((ln.line_gross for ln in rev.lines.all()), 0))

    def get_revisions(self, obj):
        return [{"id": r.id, "version": r.version, "status": r.status, "created_at": r.created_at} for r in obj.revisions.all()]

    def get_order_id(self, obj):
        o = obj.order_confirmations.filter(status="CONFIRMED").first()
        return o.id if o else None


def _prefill_contract_lines(revision, quote_revision):
    """R03-04：从报价冻结版本复制明细。
    - 拒绝 LEGACY 旧计价口径直接按含税单价预填；
    - 总供货数量 = qty * multiplier * host_qty；
    - 行金额严格沿用原报价逐行舍入金额 * host_qty（不重新按总数量计算，避免舍入差额）；
    - 优先继承报价行供货类型快照，旧报价缺失时兼容读取产品映射。"""
    if quote_revision.pricing_policy != "GROSS_FINAL_V1":
        raise BusinessError(
            "来源报价为历史旧计价口径（LEGACY），不能直接按含税单价预填合同明细；请人工确认含税单价后录入。",
            code="legacy_pricing_policy",
            http_status=400,
        )
    hq = int(quote_revision.host_qty or 1)
    for i, ln in enumerate(quote_revision.lines.select_related("product__supply_type").all()):
        supply_option_id = ln.supply_option_id
        supply_type = (ln.supply_type or "").strip()
        if not supply_type and ln.product_id and ln.product.supply_type_id:
            supply_option_id = ln.product.supply_type_id
            supply_type = ln.product.supply_type.name
        total_qty = ln.qty * ln.multiplier * hq
        ContractLine.objects.create(
            revision=revision, sort=i, product_id=ln.product_id, supply_option_id=supply_option_id,
            supply_type=supply_type, name=ln.name, model=ln.model, spec=(ln.description or "")[:200],
            unit=ln.unit, qty=total_qty, unit_price=ln.unit_price, tax_rate=ln.tax_rate,
            line_gross=ln.line_gross * hq, line_net=ln.line_net * hq, line_tax=ln.line_tax * hq,
        )


class ContractDocumentViewSet(viewsets.GenericViewSet):
    """合同管理：起草、预览、生成、下载、签署登记、订单确认及受控删除。"""
    permission_classes = [HasCap.of("contract.doc")]
    http_method_names = ["get", "post", "delete"]

    def destroy(self, request, pk=None):
        if not can(request.user, "contract.delete"):
            raise PermissionDenied("当前账号没有删除合同文档的权限")
        with transaction.atomic():
            doc = ContractDocument.objects.select_for_update().get(pk=self.get_object().pk)
            did, code = doc.id, doc.internal_code
            OrderConfirmation.objects.filter(contract_document=doc).update(contract_document=None, contract_revision=None)
            doc.current_revision = None
            doc.save(update_fields=["current_revision"])
            doc.delete()
            audit(request, "delete", "contract", did, f"删除合同文档 {code}")
        return Response(status=204)

    def get_queryset(self):
        return ContractDocument.objects.select_related("project", "legal_entity", "customer", "current_revision", "source_quote_revision__quote").prefetch_related("revisions").filter(project__in=visible_projects(self.request.user))

    def list(self, request):
        qs = self.get_queryset()
        p = request.query_params
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(internal_code__icontains=q) | Q(title__icontains=q) | Q(customer__name__icontains=q) | Q(project__name__icontains=q))
        if (v := int_param(p.get("project"), "project")) is not None:
            qs = qs.filter(project_id=v)
        if (v := int_param(p.get("customer"), "customer")) is not None:
            qs = qs.filter(customer_id=v)
        if s := p.get("status"):
            qs = qs.filter(status=s)
        return Response([ContractDocumentSerializer(o).data for o in qs[:500]])

    def retrieve(self, request, pk=None):
        return Response(ContractDocumentSerializer(self.get_object()).data)

    def create(self, request, *a, **kw):
        """新建合同草稿：可选已冻结正式报价版本带入（预填双方/明细）；备件合同无报价线下起草。
        合同要求真实项目；无项目报价需先关联真实项目。"""
        from apps.common.idempotency import request_id_of, run_idempotent

        data = {k: v for k, v in request.data.items() if k in ("project", "legal_entity", "customer", "recipient_contact", "source_quote_revision", "title", "external_ref")}
        req_id = request_id_of(request)

        def build():
            return _json_safe(ContractDocumentSerializer(_build_contract_document(request, data)).data)

        if req_id:
            resp, _replayed = run_idempotent("contract-document", req_id, {"data": data, "user": request.user.id}, build)
            return Response(resp, status=201 if not _replayed else 200)
        return Response(build(), status=201)

    @action(detail=True, methods=["post"])
    def revisions(self, request, pk=None):
        """修订新版本：复制上一版条款与明细为新草稿；上一版必须已冻结。已有未冻结草稿时直接返回。"""
        doc = ContractDocument.objects.select_for_update(of=("self",)).get(pk=self.get_object().pk)
        if doc.status == "CANCELLED":
            raise BusinessError("已取消的合同不能修订", code="cancelled")
        latest = doc.revisions.order_by("-version").first()
        if latest and latest.status == ContractRevision.DRAFT:
            return Response(ContractRevisionSerializer(latest).data)
        if not latest:
            raise BusinessError("合同尚无版本", code="no_revision")
        prev = doc.current_revision or latest
        new = ContractRevision.objects.create(document=doc, version=(latest.version + 1), template_version=prev.template_version,
                                              delivery_terms=prev.delivery_terms, delivery_place=prev.delivery_place, transport_terms=prev.transport_terms,
                                              quality_terms=prev.quality_terms, acceptance_terms=prev.acceptance_terms, warranty_terms=prev.warranty_terms,
                                              after_sales_terms=prev.after_sales_terms, payment_terms=prev.payment_terms, retention_terms=prev.retention_terms,
                                              invoice_terms=prev.invoice_terms, breach_terms=prev.breach_terms, dispute_terms=prev.dispute_terms,
                                              other_terms=prev.other_terms, signed_place=prev.signed_place, created_by=request.user)
        for i, ln in enumerate(prev.lines.all()):
            ContractLine.objects.create(revision=new, sort=i, product_id=ln.product_id, supply_option_id=ln.supply_option_id, supply_type=ln.supply_type,
                                        name=ln.name, model=ln.model, spec=ln.spec, unit=ln.unit, qty=ln.qty, unit_price=ln.unit_price, tax_rate=ln.tax_rate,
                                        line_gross=ln.line_gross, line_net=ln.line_net, line_tax=ln.line_tax, remark=ln.remark)
        audit(request, "create_revision", "contract", doc.id, f"合同 {doc.internal_code} 新版本 V{new.version} 草稿")
        return Response(ContractRevisionSerializer(new).data, status=201)

    @action(detail=True, methods=["post"], url_path="record-signing")
    def record_signing(self, request, pk=None):
        """人工登记实际签署：签订日期、外部合同号（可空）、签署依据说明、可选签署附件。禁止客户端直接设置 SIGNED。"""
        doc = ContractDocument.objects.select_for_update(of=("self",)).get(pk=self.get_object().pk)
        if doc.status == "SIGNED":
            return Response(ContractDocumentSerializer(doc).data)
        if doc.status == "CANCELLED":
            raise BusinessError("已取消的合同不能登记签署", code="cancelled", http_status=409)
        rev = doc.current_revision
        if not rev or rev.status != ContractRevision.GENERATED:
            raise BusinessError("请先正式生成合同文档，再登记签署。", code="not_generated", http_status=409)
        signed_on = str_param(request.data.get("signed_on"), "signed_on", 10, required=True)
        try:
            from datetime import date as _date

            _date.fromisoformat(signed_on)
        except ValueError:
            raise BusinessError("签订日期格式应为 YYYY-MM-DD", code="bad_date", http_status=400)
        note = str_param(request.data.get("signing_note"), "signing_note", 1000, required=True)
        if len(note.strip()) < 4:
            raise BusinessError("请写明签署依据（如：双方签字盖章扫描件、邮件确认）", code="note_required", http_status=400)
        ext = (request.data.get("external_ref") or "").strip()
        f = request.FILES.get("attachment")
        att_key, att_name, att_sha = "", "", ""
        if f is not None:
            from apps.common.pdfkit import sha256_bytes, store_private

            if f.size > 10 * 1024 * 1024:
                raise BusinessError("签署附件不超过 10 MB", code="bad_attachment", http_status=400)
            data = f.read()
            att_key = store_private("contract-signing", data, ".bin")
            att_name = f.name[:200]
            att_sha = sha256_bytes(data)
        doc.external_ref = ext
        doc.signed_on = signed_on
        doc.signing_note = note[:1000]
        if att_key:
            doc.signing_attachment_key, doc.signing_attachment_name, doc.signing_attachment_sha256 = att_key, att_name, att_sha
        try:
            doc.save()  # 外部号重复由唯一约束兜底
        except IntegrityError:
            raise BusinessError(f"外部合同号 {ext} 在该出具主体下已登记，禁止重复。", code="duplicate_external_ref", http_status=409)
        doc.status = "SIGNED"
        doc.save(update_fields=["status"])
        audit(request, "record_signing", "contract", doc.id, f"合同 {doc.internal_code} 登记签署（外部号：{ext or '无'}）")
        return Response(ContractDocumentSerializer(doc).data)

    @action(detail=True, methods=["post"], url_path="create-order")
    def create_order(self, request, pk=None):
        """已签署合同 → 登记/确认订单（复用既有确认逻辑：事务、Project→Order→Quote 锁次序、一对一业绩、中标锁）。
        绑定签署时的具体版本；重复点击/多标签页只生成一个 OrderConfirmation 和 Performance。"""
        from apps.common.idempotency import request_id_of, run_idempotent

        doc = ContractDocument.objects.select_related("current_revision").get(pk=self.get_object().pk)
        if doc.status != "SIGNED":
            raise BusinessError("合同尚未登记签署，不能确认订单。", code="contract_not_signed", http_status=409)
        req_id = request_id_of(request)

        def build():
            if doc.order_confirmations.filter(status="CONFIRMED").exists():
                o = doc.order_confirmations.get(status="CONFIRMED")
                return {"order": order_payload(o, request.user), "replayed": True}
            rev = doc.current_revision
            total = sum((ln.line_gross for ln in rev.lines.all()), 0)
            with transaction.atomic():
                o = OrderConfirmation.objects.create(
                    project=doc.project, legal_entity=doc.legal_entity, customer=doc.customer, basis="CONTRACT",
                    order_ref=doc.external_ref, signed_on=doc.signed_on, contract_amount=total,
                    payment_terms=rev.payment_terms or "", delivery_terms=rev.delivery_terms or "",
                    product_summary=_revision_summary(rev), reason=doc.signing_note,
                    contract_document=doc, contract_revision=rev, created_by=request.user,
                )
                from apps.common.retry import create_with_code

                create_with_code(lambda: services.next_order_code_for(doc.legal_entity), lambda c: _set_internal_code(o, c))
                for i, ln in enumerate(rev.lines.all()):
                    OrderSupplyLine.objects.create(
                        order=o, sort=i, product_id=ln.product_id, supply_option_id=ln.supply_option_id,
                        supply_type=ln.supply_type, name=ln.name, model=ln.model, spec=ln.spec,
                        qty=ln.qty, unit=ln.unit,
                        unit_price=ln.unit_price, tax_rate=ln.tax_rate,
                        line_net=ln.line_net, line_tax=ln.line_tax, line_gross=ln.line_gross,
                    )
            o = services.confirm_order(o.id, request.user)
            audit(request, "create_order", "contract", doc.id, f"合同 {doc.internal_code} 确认订单 {o.internal_code} 并生成业绩")
            return _json_safe({"order": order_payload(o, request.user), "replayed": False})

        if req_id:
            resp, _replayed = run_idempotent("contract-create-order", req_id, {"document": doc.id, "user": request.user.id}, build)
            return Response(resp, status=200 if (_replayed or resp.get("replayed")) else 201)
        resp = build()
        return Response(resp, status=200 if resp.get("replayed") else 201)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        if not can(request.user, "contract.doc_manage"):
            raise PermissionDenied("仅部门负责人可取消合同")
        doc = ContractDocument.objects.select_for_update().get(pk=self.get_object().pk)
        if doc.status == "CANCELLED":
            return Response(ContractDocumentSerializer(doc).data)
        if doc.order_confirmations.filter(status="CONFIRMED").exists():
            raise BusinessError("已确认订单的合同不能取消（订单撤销需走受控更正）", code="order_exists", http_status=409)
        reason = str_param(request.data.get("reason"), "reason", 300, required=True)
        doc.status, doc.cancelled_reason = "CANCELLED", reason
        doc.save(update_fields=["status", "cancelled_reason"])
        audit(request, "cancel", "contract", doc.id, f"取消合同 {doc.internal_code}：{reason}")
        return Response(ContractDocumentSerializer(doc).data)

    @action(detail=True, methods=["get"], renderer_classes=BINARY_RENDERERS)
    def pdf(self, request, pk=None):
        """下载当前版本 PDF：草稿→预览水印版；GENERATED/SIGNED→冻结原字节。文件私有，校验角色与哈希。"""
        doc = self.get_object()
        rev = doc.current_revision
        if not rev:
            raise BusinessError("合同尚无版本", code="no_revision", http_status=404)
        from apps.common.pdfkit import read_private, sha256_bytes

        if rev.status == ContractRevision.GENERATED:
            data = read_private(rev.pdf_storage_key)
            if sha256_bytes(data) != rev.pdf_sha256:
                raise BusinessError("文件校验失败", code="pdf_integrity", http_status=500)
        else:
            from .pdf import render_contract_pdf

            data = render_contract_pdf(rev, watermark=True)
        audit(request, "download_pdf", "contract", doc.id, f"下载合同 {doc.internal_code} V{rev.version}")
        from urllib.parse import quote as urlquote

        from django.http import HttpResponse

        resp = HttpResponse(data, content_type="application/pdf")
        fname = f"合同-{doc.internal_code}-V{rev.version}.pdf"
        disp = "inline" if request.query_params.get("inline") == "1" else "attachment"
        resp["Content-Disposition"] = f"{disp}; filename=\"contract-{doc.id}.pdf\"; filename*=UTF-8''{urlquote(fname)}"
        resp["X-Content-SHA256"] = sha256_bytes(data)
        return resp

    @action(detail=True, methods=["get"], url_path="signing-attachment", renderer_classes=BINARY_RENDERERS)
    def signing_attachment(self, request, pk=None):
        doc = self.get_object()
        if not doc.signing_attachment_key:
            raise BusinessError("无签署附件", code="not_found", http_status=404)
        from apps.common.pdfkit import read_private, sha256_bytes
        from django.http import HttpResponse
        from urllib.parse import quote as urlquote

        data = read_private(doc.signing_attachment_key)
        if sha256_bytes(data) != doc.signing_attachment_sha256:
            raise BusinessError("文件校验失败", code="integrity", http_status=500)
        audit(request, "download_signing_attachment", "contract", doc.id, f"下载合同 {doc.internal_code} 签署附件")
        resp = HttpResponse(data, content_type="application/octet-stream")
        resp["Content-Disposition"] = f"attachment; filename=\"signing-{doc.id}.bin\"; filename*=UTF-8''{urlquote(doc.signing_attachment_name)}"
        return resp


def _revision_summary(rev):
    parts = []
    for ln in rev.lines.all():
        label = (ln.supply_type or ln.name or ln.model or "").strip()
        parts.append(f"{label} {ln.qty.normalize()}{ln.unit}" if label else f"{ln.qty.normalize()}{ln.unit}")
    return "、".join(parts)[:200]


def _build_contract_document(request, data):
    from apps.common.retry import create_with_code
    from apps.projects.models import Project
    from apps.quotations.models import QuoteRevision

    user = request.user
    project = Project.objects.filter(pk=data.get("project")).first()
    if not project:
        raise BusinessError("请选择真实项目（合同要求关联项目）", code="project_required", http_status=400)
    entity = data.get("legal_entity")
    customer = data.get("customer")
    contact = data.get("recipient_contact")
    rev = None
    if data.get("source_quote_revision"):
        rev = QuoteRevision.objects.select_related("quote").filter(pk=data["source_quote_revision"]).first()
        if not rev:
            raise BusinessError("所选报价版本不存在", code="not_found", http_status=404)
        q = rev.quote
        if rev.status != QuoteRevision.GENERATED or rev.is_trial:
            raise BusinessError("只能从已生成（冻结）且非试用的正式报价版本生成合同", code="bad_quote_revision", http_status=400)
        if q.status == "CANCELLED":
            raise BusinessError("关联报价已取消", code="quote_cancelled")
        if q.project_id is not None and q.project_id != project.id:
            raise BusinessError("报价所属项目与合同项目不一致", code="project_mismatch", http_status=400)
        if entity and int(entity) != q.legal_entity_id:
            raise BusinessError("出具主体必须与报价一致", code="entity_mismatch", http_status=400)
        if customer and int(customer) != q.recipient_id:
            raise BusinessError("客户必须与报价接收客户一致", code="customer_mismatch", http_status=400)
        entity, customer = q.legal_entity, q.recipient
    from apps.organizations.models import Account, LegalEntity

    if entity is not None and not hasattr(entity, "pk"):
        entity = LegalEntity.objects.filter(pk=entity).first()
    if customer is not None and not hasattr(customer, "pk"):
        customer = Account.objects.filter(pk=customer).first()
    if not entity or not customer:
        raise BusinessError("请选择出具主体与客户", code="parties_required", http_status=400)
    title = str_param(data.get("title"), "title", 150) or "工业产品购销合同"
    ext = (data.get("external_ref") or "").strip()

    def _create(code):
        doc = ContractDocument.objects.create(
            internal_code=code, project=project, legal_entity=entity, customer=customer,
            recipient_contact_id=(int(contact) if contact else None), source_quote_revision=rev,
            title=title, external_ref=ext, created_by=user,
        )
        new_rev = ContractRevision.objects.create(document=doc, version=1, template_version=ContractRevision.TEMPLATE_VERSION,
                                                  payment_terms=(rev.payment_terms or "") if rev else "", delivery_terms=(rev.delivery_terms or "") if rev else "",
                                                  warranty_terms=(rev.warranty or "") if rev else "", created_by=user)
        if rev:
            _prefill_contract_lines(new_rev, rev)
        doc.current_revision = new_rev
        doc.save(update_fields=["current_revision"])
        return doc

    doc = create_with_code(lambda: services.next_contract_code_for(entity), _create)
    audit(request, "create", "contract", doc.id, f"新建合同 {doc.internal_code}（{entity.short_name} → {customer.name}）")
    return doc


class ContractRevisionViewSet(viewsets.GenericViewSet):
    """合同版本：DRAFT 可编辑（乐观锁）；render 冻结生成正式 PDF；preview 草稿水印预览。"""
    permission_classes = [HasCap.of("contract.doc")]
    http_method_names = ["get", "patch", "post"]

    def get_queryset(self):
        return ContractRevision.objects.select_related("document", "document__legal_entity", "document__customer", "document__project").filter(document__project__in=visible_projects(self.request.user))

    def retrieve(self, request, pk=None):
        return Response(ContractRevisionSerializer(self.get_object()).data)

    def partial_update(self, request, pk=None):
        rev = ContractRevision.objects.select_for_update().get(pk=self.get_object().pk)
        if rev.status != ContractRevision.DRAFT:
            raise BusinessError("已生成的合同版本冻结，修改需新建版本。", code="frozen", http_status=409)
        expected = int_param(request.data.get("expected_version"), "expected_version")
        if expected is None or expected != rev.lock_version:
            raise BusinessError("合同版本已被他人修改，请刷新后重试。", code="version_conflict", http_status=409)
        limits = {"breach_terms": 2000, "dispute_terms": 2000, "other_terms": 2000, "remark": 2000}
        changed = []
        for k in ("delivery_terms", "delivery_place", "transport_terms", "quality_terms", "acceptance_terms", "warranty_terms",
                  "after_sales_terms", "payment_terms", "retention_terms", "invoice_terms", "breach_terms", "dispute_terms",
                  "other_terms", "remark", "signed_place"):
            if k in request.data:
                setattr(rev, k, str_param(request.data.get(k), k, limits.get(k, 300)) or "")
                changed.append(k)
        rev.lock_version += 1
        rev.save(update_fields=changed + ["lock_version"])
        if "delivery_terms" in changed:
            ensure_business_option("DELIVERY_TERM", rev.delivery_terms)
        if "warranty_terms" in changed:
            ensure_business_option("WARRANTY_TERM", rev.warranty_terms)
        if "payment_terms" in changed:
            ensure_business_option("PAYMENT_TERM", rev.payment_terms)
        audit(request, "update", "contract_revision", rev.id, f"编辑合同 {rev.document.internal_code} V{rev.version}")
        return Response(ContractRevisionSerializer(rev).data)

    @action(detail=True, methods=["get", "post"])
    def lines(self, request, pk=None):
        rev = self._draft_revision(pk)
        if request.method == "GET":
            return Response(ContractLineSerializer(rev.lines.all(), many=True).data)
        from apps.common.money import gross_final_line

        raw = request.data.get("lines") if isinstance(request.data, dict) and "lines" in request.data else request.data
        if not isinstance(raw, list) or not raw or len(raw) > 200:
            raise BusinessError("请提交至少一行明细（最多 200 行）", code="bad_lines", http_status=400)
        from apps.organizations.models import BusinessOption
        from apps.products.models import Product

        created = []
        for i, ln in enumerate(raw):
            qty = decimal_param(ln.get("qty"), "qty", 14, 3, required=True)
            unit_price = decimal_param(ln.get("unit_price"), "unit_price", 14, 2, required=True)
            tax_rate = decimal_param(ln.get("tax_rate"), "tax_rate", 5, 4) or 0
            if qty <= 0 or unit_price < 0:
                raise BusinessError(f"第 {i + 1} 行数量/单价不合法", code="bad_lines", http_status=400)
            product = Product.objects.filter(pk=ln.get("product")).first() if ln.get("product") else None
            supply_type = str_param(ln.get("supply_type"), "supply_type", 60) or ""
            supply_option = None
            if not supply_type and product and product.supply_type_id:
                supply_option = product.supply_type
                supply_type = supply_option.name
            elif supply_type:
                from apps.organizations.models import normalize_name
                supply_option = BusinessOption.objects.filter(kind="SUPPLY_TYPE", normalized_name=normalize_name(supply_type), active=True).first()
            try:
                net, tax, gross = gross_final_line(qty, unit_price, tax_rate)
            except ValueError as e:
                raise BusinessError(f"第 {i + 1} 行金额不合法：{e}", code="bad_lines", http_status=400)
            created.append(ContractLine.objects.create(
                revision=rev, sort=i, product=product, supply_option=supply_option, supply_type=supply_type,
                name=str_param(ln.get("name"), "name", 120) or (product.name if product else ""),
                model=str_param(ln.get("model"), "model", 80) or (product.model if product else ""),
                spec=str_param(ln.get("spec"), "spec", 200) or "", unit=str_param(ln.get("unit"), "unit", 10) or "台",
                qty=qty, unit_price=unit_price, tax_rate=tax_rate, line_gross=gross, line_net=net, line_tax=tax,
                remark=str_param(ln.get("remark"), "remark", 200) or "",
            ))
        audit(request, "create_lines", "contract_revision", rev.id, f"合同 {rev.document.internal_code} V{rev.version} 明细 {len(created)} 行")
        return Response(ContractLineSerializer(rev.lines.all(), many=True).data, status=201)

    @action(detail=True, methods=["get", "post"], renderer_classes=BINARY_RENDERERS)
    def preview(self, request, pk=None):
        """草稿预览：水印“草稿 · 未签署”，不推进状态、不产生文件。"""
        from .pdf import render_contract_pdf

        rev = self.get_object()
        data = render_contract_pdf(rev, watermark=rev.status == ContractRevision.DRAFT)
        from apps.common.pdfkit import sha256_bytes
        from django.http import HttpResponse

        resp = HttpResponse(data, content_type="application/pdf")
        resp["Content-Disposition"] = "inline; filename=\"contract-preview.pdf\""
        resp["X-Content-SHA256"] = sha256_bytes(data)
        return resp

    @action(detail=True, methods=["post"])
    def render(self, request, pk=None):
        """正式生成：双方/明细/必要条款/模板签收校验 → 冻结快照 + PDF + 哈希；重试幂等（同版本已生成直接返回）。"""
        from apps.common.pdfkit import canonical_json, sha256_bytes, store_private

        from .pdf import render_contract_pdf

        rev = ContractRevision.objects.select_for_update().select_related("document", "document__legal_entity").get(pk=self.get_object().pk)
        doc = rev.document
        if rev.status == ContractRevision.GENERATED:
            return Response(ContractRevisionSerializer(rev).data)
        if doc.status == "CANCELLED":
            raise BusinessError("已取消的合同不能生成", code="cancelled", http_status=409)
        if not rev.lines.exists():
            raise BusinessError("请先录入合同明细行", code="no_lines", http_status=400)
        for f in ("delivery_terms", "payment_terms", "acceptance_terms"):
            if not (getattr(rev, f) or "").strip():
                raise BusinessError(f"正式生成前请填写“{ContractRevision._meta.get_field(f).verbose_name}”", code="clause_required", http_status=400)
        if not contract_template_signed(doc.legal_entity):
            raise BusinessError("合同模板尚未经负责人签收批准，不能正式生成。", code="template_not_signed", http_status=409)
        snap = {
            "schema": 1,
            "document": {"internal_code": doc.internal_code, "title": doc.title, "entity": doc.legal_entity.name, "entity_short": doc.legal_entity.short_name,
                         "customer": doc.customer.name, "project": doc.project.name, "external_ref": doc.external_ref},
            "terms": {k: getattr(rev, k) for k in ("delivery_terms", "delivery_place", "transport_terms", "quality_terms", "acceptance_terms", "warranty_terms",
                                                   "after_sales_terms", "payment_terms", "retention_terms", "invoice_terms", "breach_terms", "dispute_terms",
                                                   "other_terms", "signed_place")},
            "lines": [{"supply_type": ln.supply_type, "name": ln.name, "model": ln.model, "spec": ln.spec, "unit": ln.unit, "qty": str(ln.qty),
                       "unit_price": str(ln.unit_price), "tax_rate": str(ln.tax_rate), "line_gross": str(ln.line_gross), "line_net": str(ln.line_net), "line_tax": str(ln.line_tax)}
                      for ln in rev.lines.all()],
        }
        rev.snapshot = snap
        rev.snapshot_sha256 = sha256_bytes(canonical_json(snap))
        rev.template_version = ContractRevision.TEMPLATE_VERSION
        pdf = render_contract_pdf(rev, watermark=False)
        rev.pdf_storage_key = store_private("contracts", pdf)
        rev.pdf_sha256 = sha256_bytes(pdf)
        rev.pdf_size = len(pdf)
        rev.status = ContractRevision.GENERATED
        rev.generated_by = request.user
        rev.generated_at = timezone.now()
        rev.save()
        doc.current_revision = rev
        if doc.status == "DRAFT":
            doc.status = "GENERATED"
        doc.save(update_fields=["current_revision", "status", "updated_at"])
        audit(request, "render", "contract", doc.id, f"正式生成合同 {doc.internal_code} V{rev.version}（{len(pdf)} 字节）", {"pdf_sha256": rev.pdf_sha256})
        return Response(ContractRevisionSerializer(rev).data, status=201)

    def _draft_revision(self, pk):
        rev = ContractRevision.objects.select_for_update().get(pk=pk)
        if rev.status != ContractRevision.DRAFT:
            raise BusinessError("已生成的合同版本冻结。", code="frozen", http_status=409)
        return rev


class ContractLineViewSet(viewsets.GenericViewSet):
    """合同明细行：仅 DRAFT 版本可增改删；金额由后端统一计算。"""
    permission_classes = [HasCap.of("contract.doc")]
    http_method_names = ["get", "patch", "delete", "post"]

    def get_queryset(self):
        return ContractLine.objects.select_related("revision", "revision__document").filter(revision__document__project__in=visible_projects(self.request.user))

    def retrieve(self, request, pk=None):
        return Response(ContractLineSerializer(self.get_object()).data)

    def _editable(self, pk):
        ln = ContractLine.objects.select_for_update().select_related("revision").get(pk=pk)
        if ln.revision.status != ContractRevision.DRAFT:
            raise BusinessError("已生成的合同版本冻结，明细不能修改。", code="frozen", http_status=409)
        return ln

    def partial_update(self, request, pk=None):
        from apps.common.money import gross_final_line

        ln = self._editable(pk)
        if "qty" in request.data:
            ln.qty = decimal_param(request.data.get("qty"), "qty", 14, 3, required=True)
        if "unit_price" in request.data:
            ln.unit_price = decimal_param(request.data.get("unit_price"), "unit_price", 14, 2, required=True)
        if "tax_rate" in request.data:
            ln.tax_rate = decimal_param(request.data.get("tax_rate"), "tax_rate", 5, 4) or 0
        if ln.qty <= 0 or ln.unit_price < 0:
            raise BusinessError("数量/单价不合法", code="bad_line", http_status=400)
        for k, maxlen in (("supply_type", 60), ("name", 120), ("model", 80), ("spec", 200), ("unit", 10), ("remark", 200)):
            if k in request.data:
                setattr(ln, k, str_param(request.data.get(k), k, maxlen) or "")
        try:
            ln.line_net, ln.line_tax, ln.line_gross = gross_final_line(ln.qty, ln.unit_price, ln.tax_rate)
        except ValueError as e:
            raise BusinessError(f"金额不合法：{e}", code="bad_line", http_status=400)
        ln.save()
        audit(request, "update", "contract_line", ln.id, f"修改合同 {ln.revision.document.internal_code} 明细行")
        return Response(ContractLineSerializer(ln).data)

    def destroy(self, request, pk=None):
        ln = self._editable(pk)
        doc_code = ln.revision.document.internal_code
        ln.delete()
        audit(request, "delete", "contract_line", pk, f"删除合同 {doc_code} 明细行")
        return Response(status=204)


# ============================================================ R02-08 财务执行明细（回款/开票/质保金）
def _payment_row(p):
    return {"id": p.id, "kind": p.kind, "kind_label": p.get_kind_display(), "amount": str(p.amount), "currency": p.currency,
            "received_on": p.received_on.isoformat(), "receipt_ref": p.receipt_ref, "note_private": p.note_private,
            "retention_plan": p.retention_plan_id, "void": p.void, "is_reversal": p.is_reversal,
            "reverse_reason": p.reverse_reason, "created_by_name": p.created_by.name if p.created_by else "",
            "created_at": p.created_at}


def _invoice_row(i):
    return {"id": i.id, "kind": i.kind, "kind_label": i.get_kind_display(), "invoice_number": i.invoice_number,
            "issued_on": i.issued_on.isoformat(), "gross_amount": str(i.gross_amount), "note_private": i.note_private,
            "void": i.void, "is_reversal": i.is_reversal, "reverse_reason": i.reverse_reason,
            "created_by_name": i.created_by.name if i.created_by else "", "created_at": i.created_at}


def _finance_order(user, pk):
    """受控财务视图的订单获取：finance.read 能力 + 可见项目范围（服务端判定）。"""
    from apps.projects.scope import visible_projects

    order = OrderConfirmation.objects.select_related("project", "legal_entity", "customer").filter(pk=pk, project__in=visible_projects(user)).first()
    if not order:
        raise PermissionDenied("订单不存在或超出可见范围")
    return order


class OrderFinanceView(APIView):
    """orders/{id}/finance/：单合同财务专用视图（财务执行所需基数+实际资金/发票/质保金额）。"""

    permission_classes = [HasCap.of("finance.read")]

    def get(self, request, pk):
        order = _finance_order(request.user, int(pk))
        from .finance import finance_summary

        out = finance_summary(order)
        out["payments"] = [_payment_row(x) for x in order.payments.select_related("created_by")]
        out["invoices"] = [_invoice_row(x) for x in order.invoices.select_related("created_by")]
        return Response(_json_safe(out))


class OrderPaymentsView(APIView):
    """orders/{id}/payments/：登记回款（幂等 request_id；质保金到账引用计划）。"""

    permission_classes = [HasCap.of("finance.write")]

    def post(self, request, pk):
        from apps.common.idempotency import request_id_of, run_idempotent
        from apps.common.params import date_param, decimal_param

        order = _finance_order(request.user, int(pk))
        data = {
            "kind": str_param(request.data.get("kind"), "kind", 20, required=True),
            "amount": decimal_param(request.data.get("amount"), "amount", 16, 2, required=True),
            "received_on": date_param(request.data.get("received_on"), "received_on", required=True),
            "receipt_ref": str_param(request.data.get("receipt_ref"), "receipt_ref", 80) or "",
            "note_private": str_param(request.data.get("note_private"), "note_private", 1000) or "",
            "over_reason": str_param(request.data.get("over_reason"), "over_reason", 300) or "",
            "retention_plan": int_param(request.data.get("retention_plan"), "retention_plan"),
        }
        req_id = request_id_of(request)

        def build():
            from .finance import record_payment

            # P4.1：副作用（登记+审计）整体在 build 内——首次成功写审计一次，幂等重放不重复审计
            p = record_payment(order, request.user, {**data, "idempotency_key": req_id})
            audit(request, "create", "payment", p.id, f"登记回款（{order.internal_code}）{p.get_kind_display()} 凭据 {p.receipt_ref or '无'}")
            return _json_safe(_payment_row(p))

        if req_id:
            from apps.common.idempotency import payload_hash

            payload = {"order": order.id, **{k: (str(v) if hasattr(v, "isoformat") or hasattr(v, "as_tuple") else v) for k, v in data.items()}}
            resp, _replayed = run_idempotent("order-payment", req_id, payload, build)
            return Response(resp, status=200 if _replayed else 201)
        from django.db import IntegrityError

        try:
            with transaction.atomic():
                p = _save_payment(order, request.user, data)
        except IntegrityError:
            raise BusinessError("凭据号已登记，禁止重复。", code="duplicate_receipt_ref", http_status=409)
        audit(request, "create", "payment", p.id, f"登记回款（{order.internal_code}）{p.get_kind_display()} 凭据 {p.receipt_ref or '无'}")
        return Response(_payment_row(p), status=201)


class OrderInvoicesView(APIView):
    """orders/{id}/invoices/：登记开票（幂等 request_id；开票与回款分开统计）。"""

    permission_classes = [HasCap.of("finance.write")]

    def post(self, request, pk):
        from apps.common.idempotency import request_id_of, run_idempotent
        from apps.common.params import date_param, decimal_param

        order = _finance_order(request.user, int(pk))
        data = {
            "kind": str_param(request.data.get("kind"), "kind", 10) or "VAT",
            "invoice_number": str_param(request.data.get("invoice_number"), "invoice_number", 80) or "",
            "issued_on": date_param(request.data.get("issued_on"), "issued_on", required=True),
            "gross_amount": decimal_param(request.data.get("gross_amount"), "gross_amount", 16, 2, required=True),
            "note_private": str_param(request.data.get("note_private"), "note_private", 1000) or "",
        }
        req_id = request_id_of(request)

        def build():
            from .finance import record_invoice

            # P4.1：首次成功写审计一次，幂等重放不重复审计
            i = record_invoice(order, request.user, {**data, "idempotency_key": req_id})
            audit(request, "create", "invoice", i.id, f"登记开票（{order.internal_code}）票号 {i.invoice_number or '无'}")
            return _json_safe(_invoice_row(i))

        if req_id:
            payload = {"order": order.id, **{k: (str(v) if hasattr(v, "isoformat") or hasattr(v, "as_tuple") else v) for k, v in data.items()}}
            resp, _replayed = run_idempotent("order-invoice", req_id, payload, build)
            return Response(resp, status=200 if _replayed else 201)
        from django.db import IntegrityError

        try:
            with transaction.atomic():
                i = _save_invoice(order, request.user, data)
        except IntegrityError:
            raise BusinessError("发票/票据号已登记，禁止重复。", code="duplicate_invoice_number", http_status=409)
        audit(request, "create", "invoice", i.id, f"登记开票（{order.internal_code}）票号 {i.invoice_number or '无'}")
        return Response(_invoice_row(i), status=201)


class OrderRetentionsView(APIView):
    """orders/{id}/retentions/：设置/调整质保金计划（调整=新版本 supersede，保留历史）。"""

    permission_classes = [HasCap.of("finance.retention.manage")]

    def post(self, request, pk):
        from apps.common.idempotency import request_id_of, run_idempotent
        from apps.common.params import date_param, decimal_param

        order = _finance_order(request.user, int(pk))
        manual = request.data.get("manual_amount") in (True, "true", "1", 1)
        data = {
            "manual_amount": manual,
            "ratio": str(request.data.get("ratio") or "0"),
            "amount": decimal_param(request.data.get("amount"), "amount", 16, 2) if manual else None,
            "due_on": date_param(request.data.get("due_on"), "due_on"),
            "diff_note": str_param(request.data.get("diff_note"), "diff_note", 300) or "",
            "replace": request.data.get("replace", True) not in (False, "false", "0", 0),
        }
        req_id = request_id_of(request)

        def build():
            from .finance import finance_summary, set_retention_plan

            # P4.1：首次成功写审计一次，幂等重放不重复审计
            plan = set_retention_plan(order, request.user, data)
            audit(request, "create", "retention", plan.id, f"设置质保金计划（{order.internal_code}）V{plan.version} 金额 {plan.amount}")
            return _json_safe({"finance": finance_summary(order)})

        if req_id:
            payload = {"order": order.id, **{k: (str(v) if hasattr(v, "isoformat") or hasattr(v, "as_tuple") else v) for k, v in data.items()}}
            resp, _replayed = run_idempotent("order-retention", req_id, payload, build)
            return Response(resp, status=200 if _replayed else 201)
        return Response(build(), status=201)


class FinanceReverseView(APIView):
    """finance/{payments|invoices}/{id}/reverse/：受控冲销/冲红（追加反向凭证与原由，不物理删除）。"""

    permission_classes = [HasCap.of("finance.write")]

    def post(self, request, kind, pk):
        from .finance import reverse_entry

        entry = reverse_entry(kind, int(pk), request.user, str_param(request.data.get("reason"), "reason", 300))
        audit(request, "reverse", kind, entry.id, f"冲销{'回款' if kind == 'payments' else '开票'}记录（原因已记录）")
        from .finance import finance_summary

        return Response(_json_safe({"reversed": True, "finance": finance_summary(entry.order)}))


class FinanceOrdersView(APIView):
    """finance/orders/：财务工作台合同列表（已确认有效订单的应收/实收/未收/开票汇总；授权金额）。"""

    permission_classes = [HasCap.of("finance.read")]

    def get(self, request):
        from .finance import D, finance_summary

        p = request.query_params
        qs = OrderConfirmation.objects.select_related("project", "legal_entity", "customer").filter(
            status="CONFIRMED", project__in=visible_projects(request.user))
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(internal_code__icontains=q) | Q(order_ref__icontains=q) | Q(customer__name__icontains=q) | Q(project__name__icontains=q))
        if (v := int_param(p.get("legal_entity"), "legal_entity")) is not None:
            qs = qs.filter(legal_entity_id=v)
        if (v := int_param(p.get("customer"), "customer")) is not None:
            qs = qs.filter(customer_id=v)
        rows, totals = [], {"receivable": D("0"), "received": D("0"), "unreceived": D("0"), "invoiced": D("0"), "retention_unreceived": D("0")}
        for o in qs.prefetch_related("payments", "invoices", "retention_plans").order_by("-id")[:200]:
            s = finance_summary(o)
            rows.append(s)
            if s["receivable"] is not None:
                totals["receivable"] += D(s["receivable"])
                totals["unreceived"] += D(s["unreceived"])
            totals["received"] += D(s["received"])
            totals["invoiced"] += D(s["invoiced"])
            totals["retention_unreceived"] += D(s["retention"]["total_unreceived"])
        return Response(_json_safe({"rows": rows, "totals": {k: str(v) for k, v in totals.items()}}))


class FinanceRetentionDueView(APIView):
    """finance/retention-due/：质保金到期工作台（已确认有效订单的 ACTIVE 计划；授权金额）。"""

    permission_classes = [HasCap.of("finance.read")]

    def get(self, request):
        from .finance import D, DUE_7D, DUE_30D, DUE_OVERDUE, DUE_TODAY, plan_received, retention_due_status

        p = request.query_params
        plans_qs = RetentionPlan.objects.select_related("order", "order__project", "order__legal_entity", "order__customer").filter(
            order__status="CONFIRMED", order__project__in=visible_projects(request.user), status="ACTIVE")
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            plans_qs = plans_qs.filter(Q(order__internal_code__icontains=q) | Q(order__order_ref__icontains=q) | Q(order__customer__name__icontains=q) | Q(order__project__name__icontains=q))
        if (v := int_param(p.get("legal_entity"), "legal_entity")) is not None:
            plans_qs = plans_qs.filter(order__legal_entity_id=v)
        if (v := int_param(p.get("customer"), "customer")) is not None:
            plans_qs = plans_qs.filter(order__customer_id=v)
        from .finance import biz_date

        today = biz_date()  # 业务日期单一来源（Asia/Shanghai），与登记校验同口径
        rows = []
        # P4.1：overdue 与 today 分开统计与筛选（逾期≠今日到期）
        buckets = {k: {"count": 0, "amount": D("0")} for k in ("overdue", "today", "7d", "30d")}
        for plan in plans_qs:
            st = retention_due_status(plan, today)
            if st in buckets:
                buckets[st]["count"] += 1
                buckets[st]["amount"] += D(plan.amount) - plan_received(plan)
        due = p.get("due") or "all"
        if due in ("all", "overdue", "today", "7d", "30d"):
            rows_qs = list(plans_qs) if due == "all" else [x for x in plans_qs if retention_due_status(x, today) == due]
        else:
            raise BusinessError("due 只能是 all / overdue / today / 7d / 30d", code="bad_filter", http_status=400)
        for plan in rows_qs[:200]:
            got = plan_received(plan)
            rows.append({
                "plan_id": plan.id,
                "order": plan.order_id,
                "internal_code": plan.order.internal_code,
                "order_ref": plan.order.order_ref,
                "customer_name": plan.order.customer.name if plan.order.customer_id else "",
                "project_name": plan.order.project.name,
                "legal_entity_name": plan.order.legal_entity.short_name,
                "amount": str(plan.amount),
                "received": str(got),
                "unreceived": str(D(plan.amount) - got),
                "due_on": plan.due_on.isoformat() if plan.due_on else None,
                "due_status": retention_due_status(plan, today),
            })
        return Response({
            "today": today.isoformat(),
            "buckets": {k: {"count": v["count"], "amount": str(v["amount"])} for k, v in buckets.items()},
            "rows": rows,
            "total": len(rows_qs),
        })


def _save_payment(order, user, data):
    from .finance import record_payment

    return record_payment(order, user, data)


def _save_invoice(order, user, data):
    from .finance import record_invoice

    return record_invoice(order, user, data)
