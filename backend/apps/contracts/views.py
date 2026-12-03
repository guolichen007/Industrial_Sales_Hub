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
from apps.common.roles import HasCap, can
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

    class Meta:
        model = OrderConfirmation
        fields = ["id", "project", "project_name", "quote", "quote_revision", "quote_code", "legal_entity", "legal_entity_name", "customer", "customer_name", "basis", "basis_label", "order_ref", "internal_code", "signed_on", "contract_amount", "product_summary", "reason", "status", "status_label", "contract_document", "contract_code", "supply_lines", "confirmed_by_name", "confirmed_at", "revoke_reason", "revoked_at", "created_at", "performance_id"]
        read_only_fields = ["status", "internal_code", "confirmed_at", "revoke_reason", "revoked_at"]
        extra_kwargs = {"legal_entity": {"required": False}}
        validators = []

    def get_quote_code(self, obj):
        if not obj.quote_id:
            return ""
        return f"{obj.quote.code}-V{obj.quote_revision.version}" if obj.quote_revision_id else obj.quote.code

    def get_performance_id(self, obj):
        p = getattr(obj, "performance", None)
        return p.id if p else None

    def get_supply_lines(self, obj):
        return [{"id": ln.id, "supply_type": ln.supply_type, "name": ln.name, "model": ln.model, "spec": ln.spec, "qty": str(ln.qty), "unit": ln.unit}
                for ln in obj.supply_lines.all()]

    def validate(self, data):
        q = data.get("quote")
        rev = data.get("quote_revision")
        if rev and not q:
            q = data["quote"] = rev.quote
        if q:
            # R02-02：报价可无项目。已关联项目的报价不得被跨项目套用；无项目报价发起订单时必须选择真实项目（order.project 必填）
            if q.project_id is not None and q.project_id != data["project"].id:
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
        if not data.get("legal_entity"):
            raise serializers.ValidationError({"legal_entity": "请选择出具主体"})
        if data.get("contract_amount") is not None and data["contract_amount"] < 0:
            raise serializers.ValidationError({"contract_amount": "金额不能为负"})
        if data.get("contract_document"):
            doc = data["contract_document"]
            if doc.project_id != data["project"].id:
                raise serializers.ValidationError({"contract_document": "合同文档不属于该项目"})
            if doc.legal_entity_id != data["legal_entity"].id:
                raise serializers.ValidationError({"contract_document": "合同文档出具主体不一致"})
            if doc.customer_id != data["customer"].id:
                raise serializers.ValidationError({"contract_document": "合同文档客户不一致"})
        data["order_ref"] = (data.get("order_ref") or "").strip()
        # R02-05：外部号可空；有外部号时同主体有效编号唯一（视图层 409），无号不生成虚假合同号
        return data


class OrderSafeSerializer(OrderSerializer):
    """无报价权限且无合同金额权限的视图（RC2 口径下的财务）：无合同金额；也不暴露报价编号。"""

    class Meta(OrderSerializer.Meta):
        fields = [f for f in OrderSerializer.Meta.fields if f not in ("contract_amount", "quote", "quote_revision", "quote_code")]


class OrderQuoteSerializer(OrderSerializer):
    """有报价权限但无合同金额权限（RC3 收口 D-2：财务）：可见关联报价编号，不见合同金额。"""

    class Meta(OrderSerializer.Meta):
        fields = [f for f in OrderSerializer.Meta.fields if f != "contract_amount"]


def order_serializer_for(user):
    if can(user, "order.amount"):
        return OrderSerializer
    return OrderQuoteSerializer if can(user, "quote.access") else OrderSafeSerializer


def order_payload(o, user):
    return order_serializer_for(user)(o).data


class OrderViewSet(viewsets.ModelViewSet):
    permission_classes = [HasCap.of("order.confirm", read_cap="order.access")]
    http_method_names = ["get", "post"]

    def get_serializer_class(self):
        return order_serializer_for(self.request.user)

    def get_queryset(self):
        qs = OrderConfirmation.objects.select_related("project", "legal_entity", "customer", "quote", "quote_revision", "confirmed_by").filter(project__in=visible_projects(self.request.user))
        if (p := int_param(self.request.query_params.get("project"), "project")) is not None:
            qs = qs.filter(project_id=p)
        if s := self.request.query_params.get("status"):
            qs = qs.filter(status=s)
        return qs

    def _supply_lines(self, payload):
        """R02-07：结构化供货行入参校验（列表；qty 正数；单位必填）。"""
        raw = payload or []
        if not isinstance(raw, list) or len(raw) > 200:
            raise BusinessError("供货明细必须是列表（最多 200 行）", code="bad_supply_lines", http_status=400)
        out = []
        for i, ln in enumerate(raw):
            if not isinstance(ln, dict):
                raise BusinessError(f"供货明细第 {i + 1} 行格式错误", code="bad_supply_lines", http_status=400)
            qty = decimal_param(ln.get("qty"), "qty", 14, 3, required=True)
            if qty <= 0:
                raise BusinessError(f"供货明细第 {i + 1} 行数量必须大于 0", code="bad_supply_lines", http_status=400)
            unit = str_param(ln.get("unit"), "unit", 10, required=True)
            out.append({
                "product": ln.get("product"),
                "supply_type": (ln.get("supply_type") or "")[:60],
                "name": (ln.get("name") or "")[:120],
                "model": (ln.get("model") or "")[:80],
                "spec": (ln.get("spec") or "")[:200],
                "qty": qty,
                "unit": unit,
            })
        return out

    def _save_supply_lines(self, order, lines):
        from apps.organizations.models import BusinessOption
        from apps.products.models import Product

        for i, ln in enumerate(lines):
            product = Product.objects.filter(pk=ln["product"]).first() if ln.get("product") else None
            supply_type = ln["supply_type"]
            supply_option = None
            if not supply_type and product and product.supply_type_id:
                supply_option = product.supply_type
                supply_type = supply_option.name
            elif supply_type:
                from apps.organizations.models import normalize_name
                supply_option = BusinessOption.objects.filter(kind="SUPPLY_TYPE", normalized_name=normalize_name(supply_type), active=True).first()
            OrderSupplyLine.objects.create(
                order=order, sort=i, product=product, supply_option=supply_option, supply_type=supply_type,
                name=ln["name"] or (product.name if product else ""), model=ln["model"] or (product.model if product else ""),
                spec=ln["spec"], qty=ln["qty"], unit=ln["unit"],
            )

    def create(self, request, *a, **kw):
        user = request.user
        data = dict(request.data)
        key = str_param(data.pop("idempotency_key", None) or request.headers.get("Idempotency-Key"), "idempotency_key", 64) or None
        confirm_now = bool_param(data.pop("confirm_now", False))
        supply_lines = self._supply_lines(data.pop("supply_lines", None))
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
    """合同模板签收（与报价签收分开；测试用虚构批准，生产不默认签收）。"""
    from apps.organizations.models import TemplateSignoff

    return TemplateSignoff.objects.filter(entity=entity, template_key="CONTRACT", template_version=ContractRevision.TEMPLATE_VERSION,
                                          revoked_at__isnull=True).exists()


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
    """从报价冻结版本复制明细（含税单价/税率/金额按 GROSS_FINAL_V1 口径；类型带产品映射）。"""
    from apps.common.money import gross_final_line

    for i, ln in enumerate(quote_revision.lines.all()):
        supply_type = ""
        if ln.product_id and ln.product.supply_type_id:
            supply_type = ln.product.supply_type.name
        net, tax, gross = gross_final_line(ln.qty * ln.multiplier, ln.unit_price, ln.tax_rate)
        ContractLine.objects.create(
            revision=revision, sort=i, product_id=ln.product_id, supply_option_id=(ln.product.supply_type_id if ln.product_id else None),
            supply_type=supply_type, name=ln.name, model=ln.model, spec=(ln.description or "")[:200],
            unit=ln.unit, qty=ln.qty * ln.multiplier, unit_price=ln.unit_price, tax_rate=ln.tax_rate,
            line_gross=gross, line_net=net, line_tax=tax,
        )


class ContractDocumentViewSet(viewsets.GenericViewSet):
    """合同管理：负责人/商务助理起草、预览、生成、下载；签署登记与订单确认显式动作。"""
    permission_classes = [HasCap.of("contract.doc")]
    http_method_names = ["get", "post"]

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
                    product_summary=_revision_summary(rev), reason=doc.signing_note,
                    contract_document=doc, contract_revision=rev, created_by=request.user,
                )
                from apps.common.retry import create_with_code

                create_with_code(lambda: services.next_order_code_for(doc.legal_entity), lambda c: _set_internal_code(o, c))
                for i, ln in enumerate(rev.lines.all()):
                    OrderSupplyLine.objects.create(order=o, sort=i, product_id=ln.product_id, supply_option_id=ln.supply_option_id,
                                                   supply_type=ln.supply_type, name=ln.name, model=ln.model, spec=ln.spec,
                                                   qty=ln.qty, unit=ln.unit)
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

    @action(detail=True, methods=["get"])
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
        resp["Content-Disposition"] = f"attachment; filename=\"contract-{doc.id}.pdf\"; filename*=UTF-8''{urlquote(fname)}"
        resp["X-Content-SHA256"] = sha256_bytes(data)
        return resp

    @action(detail=True, methods=["get"], url_path="signing-attachment")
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

    @action(detail=True, methods=["get", "post"])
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
