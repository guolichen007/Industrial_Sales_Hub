from decimal import Decimal
from urllib.parse import quote as urlquote

from django.db import transaction
from django.db.models import F, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.service import audit
from apps.common.errors import BusinessError
from apps.common.money import apply_discount, rmb_upper
from apps.common.params import int_param, str_param
from apps.common.renderers import BINARY_RENDERERS
from apps.common.roles import FINANCE, HasCap, can, has_role, role_of
from apps.organizations.models import default_sender_for_entity, ensure_business_option
from apps.products.models import Product

from . import services
from .models import Quote, QuoteLine, QuotePreset, QuotePresetVersion, QuoteRevision

STATUS_FLOW = {
    "DRAFT": {"CANCELLED"},
    "GENERATED": {"SENT", "CANCELLED", "ACCEPTED", "LOST"},
    "SENT": {"ACCEPTED", "LOST", "CANCELLED"},
    "ACCEPTED": {"SENT"},
    "LOST": {"SENT"},
    "CANCELLED": set(),
}
STATUS_LABELS = dict(Quote._meta.get_field("status").choices)


class QuoteLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuoteLine
        fields = ["id", "sort", "product", "supply_option", "supply_type", "model", "part_location", "name", "brand", "description", "params", "visible_param_keys", "unit", "qty", "multiplier", "unit_price", "price_confirmed", "tax_rate", "discount_rate", "line_net", "line_tax", "line_gross", "remark"]
        read_only_fields = ["line_net", "line_tax", "line_gross", "product"]

    def validate(self, data):
        for f, msg in [("qty", "数量"), ("unit_price", "单价")]:
            if f in data and data[f] < 0:
                raise serializers.ValidationError({f: f"{msg}不能为负"})
        if "multiplier" in data and data["multiplier"] <= 0:
            raise serializers.ValidationError({"multiplier": "乘数必须大于 0"})
        if "tax_rate" in data and not (0 <= data["tax_rate"] < 1):
            raise serializers.ValidationError({"tax_rate": "税率应在 0～1 之间"})
        if "discount_rate" in data and not (0 <= data["discount_rate"] < 1):
            raise serializers.ValidationError({"discount_rate": "折扣率应在 0～1 之间"})
        if "params" in data:
            if not isinstance(data["params"], list) or not all(isinstance(p, dict) for p in data["params"]):
                raise serializers.ValidationError({"params": "参数格式错误"})
            cleaned, seen_keys = [], set()
            for i, p in enumerate(data["params"][:60]):
                lbl = str(p.get("label", "")).strip()[:40]
                if not lbl:
                    continue
                key = str(p.get("key") or f"p{i + 1}").strip()[:40] or f"p{i + 1}"
                if key in seen_keys:
                    key = f"{key}_{i + 1}"[:40]
                seen_keys.add(key)
                cleaned.append({"key": key, "label": lbl, "value": str(p.get("value", "")).strip()[:120], "unit": str(p.get("unit", "")).strip()[:20]})
            data["params"] = cleaned
            if self.instance is None and "visible_param_keys" not in data:
                data["visible_param_keys"] = [p["key"] for p in cleaned]
        if "visible_param_keys" in data:
            v = data["visible_param_keys"]
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise serializers.ValidationError({"visible_param_keys": "格式错误"})
        return data


class RevisionSerializer(serializers.ModelSerializer):
    lines = serializers.SerializerMethodField()
    code = serializers.CharField(read_only=True)
    total_upper = serializers.SerializerMethodField()
    generated_by_name = serializers.CharField(source="generated_by.name", read_only=True, default="")
    company_defaults = serializers.SerializerMethodField()

    class Meta:
        model = QuoteRevision
        fields = ["id", "quote", "version", "code", "status", "is_trial", "quote_date", "valid_days", "delivery_terms", "payment_terms", "warranty", "host_qty", "host_label", "terms", "remark", "show_upper_amount",
                  "ref_copper_price", "ref_exchange_rate", "ref_valid_until", "ref_note", "price_basis", "pricing_policy", "sender_name", "sender_phone", "sender_email", "lock_version",
                  "total_net", "total_tax", "total_gross", "total_upper", "snapshot_sha256", "template_key", "template_version", "pdf_sha256", "pdf_size", "last_error", "generated_by_name", "generated_at", "created_at", "company_defaults", "lines"]
        read_only_fields = ["quote", "version", "status", "is_trial", "price_basis", "pricing_policy", "lock_version", "total_net", "total_tax", "total_gross", "snapshot_sha256", "template_key", "template_version", "pdf_sha256", "pdf_size", "last_error", "generated_at"]

    def validate_sender_name(self, v):
        return str(v).strip()[:50]

    def validate_sender_phone(self, v):
        return str(v).strip()[:60]

    def validate_sender_email(self, v):
        return str(v).strip()[:100]

    def get_lines(self, obj):
        return QuoteLineSerializer(QuoteLine.objects.filter(revision_id=obj.pk).order_by("sort", "id"), many=True).data

    def get_total_upper(self, obj):
        return rmb_upper(obj.total_gross)

    def get_company_defaults(self, obj):
        ent = obj.quote.legal_entity
        s_name, s_phone, s_email = default_sender_for_entity(ent)
        return {
            "legal_entity_id": ent.id,
            "template_key": ent.template_key,
            "legal_entity_name": ent.name,
            "legal_entity_short_name": ent.short_name,
            "valid_days": ent.default_valid_days or 30,
            "delivery_terms": ent.default_delivery_terms or "",
            "payment_terms": ent.default_payment_terms or "",
            "warranty": ent.default_warranty or "",
            "terms": ent.default_terms or "",
            "sender_name": s_name,
            "sender_phone": s_phone,
            "sender_email": s_email,
            "show_upper_amount": ent.template_key != "A",
        }

    def validate_quote_date(self, v):
        import datetime

        if not (datetime.date(2000, 1, 1) <= v <= datetime.date(2100, 12, 31)):
            raise serializers.ValidationError("报价日期超出范围")
        return v

    def validate_ref_valid_until(self, v):
        import datetime

        if v and not (datetime.date(2000, 1, 1) <= v <= datetime.date(2100, 12, 31)):
            raise serializers.ValidationError("日期超出范围")
        return v

    def validate_host_qty(self, v):
        if not (1 <= v <= 999):
            raise serializers.ValidationError("整单台数应在 1～999")
        return v

    def validate_valid_days(self, v):
        if not (1 <= v <= 365):
            raise serializers.ValidationError("有效期应在 1～365 天")
        return v


class QuoteSerializer(serializers.ModelSerializer):
    # R02-02：项目可空——改用 MethodField 显式返回空串，避免空外键序列化异常
    project_name = serializers.SerializerMethodField()
    project_code = serializers.SerializerMethodField()
    recipient_name = serializers.CharField(source="recipient.name", read_only=True)
    legal_entity_name = serializers.CharField(source="legal_entity.short_name", read_only=True)
    owner_name = serializers.CharField(source="owner.name", read_only=True, default="")
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    latest = serializers.SerializerMethodField()
    revisions = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        # R02-01：不再暴露/接受 inquiry 字段（历史值仅库内封存；提交 inquiry 参数在视图层显式拒绝）
        fields = ["id", "code", "project", "project_name", "project_code", "recipient", "recipient_name", "recipient_contact", "legal_entity", "legal_entity_name", "title", "status", "status_label", "owner_name", "created_at", "updated_at", "latest", "revisions"]
        read_only_fields = ["code", "status"]

    def get_project_name(self, obj):
        return obj.project.name if obj.project_id else ""

    def get_project_code(self, obj):
        return obj.project.code if obj.project_id else ""

    def get_latest(self, obj):
        r = obj.revisions.order_by("-version").first()
        if not r:
            return None
        valid_until = r.quote_date + timezone.timedelta(days=r.valid_days)
        return {"id": r.id, "version": r.version, "status": r.status, "total_gross": str(r.total_gross), "quote_date": r.quote_date, "valid_until": valid_until}

    def get_revisions(self, obj):
        return [{"id": r.id, "version": r.version, "status": r.status, "is_trial": r.is_trial, "total_gross": str(r.total_gross), "pdf_sha256": r.pdf_sha256, "generated_at": r.generated_at} for r in obj.revisions.order_by("version")]

    def validate(self, data):
        rc = data.get("recipient_contact")
        rec = data.get("recipient") or (self.instance and self.instance.recipient)
        if rc and rec and rc.account_id != rec.id:
            raise serializers.ValidationError({"recipient_contact": "联系人不属于接收客户"})
        ent = data.get("legal_entity")
        if ent and not ent.active:
            raise serializers.ValidationError({"legal_entity": "出具主体已停用"})
        return data


class QuoteViewSet(viewsets.ModelViewSet):
    """报价中心：受 quote.access 权限控制；具备 quote.delete 权限者可删除报价。"""

    serializer_class = QuoteSerializer
    permission_classes = [HasCap.of("quote.access")]
    http_method_names = ["get", "post", "patch", "delete"]

    def destroy(self, request, *a, **kw):
        if not can(request.user, "quote.delete"):
            raise PermissionDenied("当前账号没有删除报价的权限")
        from apps.contracts.models import ContractDocument, OrderConfirmation
        from apps.quotations.models import QuotePresetUse

        with transaction.atomic():
            obj = Quote.objects.select_for_update().get(pk=self.get_object().pk)
            force = request.query_params.get("force") == "1"
            linked_contracts = ContractDocument.objects.filter(source_quote_revision__quote=obj)
            linked_orders = OrderConfirmation.objects.filter(Q(quote=obj) | Q(quote_revision__quote=obj))
            if (linked_contracts.exists() or linked_orders.exists()) and not force:
                raise BusinessError(
                    f"该报价已关联合同（{linked_contracts.count()}）或订单（{linked_orders.count()}），请勾选强制删除以解除关联并删除该报价。",
                    code="protected_forceable",
                )
            linked_contracts.update(source_quote_revision=None)
            linked_orders.update(quote=None, quote_revision=None)
            QuotePresetUse.objects.filter(Q(target_quote=obj) | Q(target_revision__quote=obj)).delete()
            code, qid = obj.code, obj.id
            obj.delete()
            audit(request, "delete", "quote", qid, f"删除报价 {code}" + ("（解除合同/订单关联）" if force else ""))
        return Response(status=204)

    def get_queryset(self):
        qs = Quote.objects.select_related("project", "recipient", "legal_entity", "owner").prefetch_related("revisions")
        p = self.request.query_params
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(code__icontains=q) | Q(project__name__icontains=q) | Q(recipient__name__icontains=q) | Q(revisions__lines__model__icontains=q) | Q(revisions__lines__name__icontains=q)).distinct()
        for f in ("project", "recipient", "legal_entity"):
            if (v := int_param(p.get(f), f)) is not None:
                qs = qs.filter(**{f: v})
        # R02-02：列表“未关联项目”筛选（unlinked=1）
        if p.get("unlinked") == "1":
            qs = qs.filter(project__isnull=True)
        if (st := p.get("status")) and st in STATUS_FLOW:
            qs = qs.filter(status=st)
        for f, lookup in (("date_from", "created_at__date__gte"), ("date_to", "created_at__date__lte")):
            if d := p.get(f):
                try:
                    qs = qs.filter(**{lookup: timezone.datetime.fromisoformat(d).date()})
                except ValueError:
                    raise serializers.ValidationError({f: "日期格式应为 YYYY-MM-DD"})
        return qs

    def create(self, request, *a, **kw):
        # R02-01：询价登记已废止。旧客户端提交 inquiry 参数时明确拒绝，不静默忽略。
        if "inquiry" in (request.data or {}):
            raise serializers.ValidationError({"inquiry": "询价登记已废止：请直接新建报价，无需关联询价。"})
        from apps.common.idempotency import request_id_of

        if request_id_of(request):
            payload = {k: v for k, v in request.data.items() if k in ("project", "legal_entity", "recipient", "recipient_contact", "title")}

            def _build():
                s = self.get_serializer(data=request.data)
                s.is_valid(raise_exception=True)
                self.perform_create(s)
                return _json_safe(s.data)

            return _idempotent(request, "quote-create", payload, _build, user_scoped=True)
        return super().create(request, *a, **kw)

    def perform_create(self, s):
        from apps.common.retry import create_with_code

        ent = s.validated_data["legal_entity"]

        def _create(code):
            q = s.save(code=code, owner=self.request.user)
            s_name, s_phone, s_email = default_sender_for_entity(ent)
            # R02-03 + R10 P0 + R12.1：新报价 = 最终含税口径（GROSS_FINAL_V1）+ 完整加载主体默认商务条款与默认发件人
            QuoteRevision.objects.create(
                quote=q,
                version=1,
                quote_date=timezone.localdate(),
                valid_days=ent.default_valid_days or 30,
                delivery_terms=ent.default_delivery_terms or "",
                payment_terms=ent.default_payment_terms or "",
                warranty=ent.default_warranty or "",
                terms=ent.default_terms or "",
                show_upper_amount=(ent.template_key != "A"),
                price_basis=ent.price_basis,
                pricing_policy=QuoteRevision.PRICING_GROSS_FINAL,
                sender_name=s_name,
                sender_phone=s_phone,
                sender_email=s_email,
                created_by=self.request.user,
            )
            return q

        q = create_with_code(lambda: services.next_quote_code_for(ent), _create, serializer=s)
        audit(self.request, "create", "quote", q.id, f"新建报价 {q.code}（{q.legal_entity.short_name} → {q.recipient.name}）")

    # ---------- R02-02 报价内快速新增主数据（专用入口：字段白名单 + 领域校验复用 + 幂等/唯一约束兜底） ----------
    @action(detail=False, methods=["get"], url_path="options")
    def quotation_options(self, request):
        """R02-05：关联报价搜索（合同/订单确认选择冻结正式版本）。
        仅返回可作依据的已冻结版本：GENERATED、非试用、报价未取消；不默认漂移到最新。
        过滤：project / legal_entity / customer(接收客户) / q（编号或客户名）。"""
        from .models import QuoteRevision

        qs = QuoteRevision.objects.select_related("quote", "quote__legal_entity", "quote__recipient", "quote__project").filter(
            status=QuoteRevision.GENERATED, is_trial=False).exclude(quote__status="CANCELLED")
        p = request.query_params
        if (v := int_param(p.get("project"), "project")) is not None:
            qs = qs.filter(quote__project_id=v)
        if (v := int_param(p.get("legal_entity"), "legal_entity")) is not None:
            qs = qs.filter(quote__legal_entity_id=v)
        if (v := int_param(p.get("customer"), "customer")) is not None:
            qs = qs.filter(quote__recipient_id=v)
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(quote__code__icontains=q) | Q(quote__recipient__name__icontains=q) | Q(quote__project__name__icontains=q))
        rows = []
        for r in qs.order_by("-quote_id", "-version")[:100]:
            rows.append({
                "id": r.id,
                "quote": r.quote_id,
                "quote_code": r.quote.code,
                "version": r.version,
                "code": f"{r.quote.code}-V{r.version}",
                "legal_entity": r.quote.legal_entity_id,
                "legal_entity_name": r.quote.legal_entity.short_name,
                "customer": r.quote.recipient_id,
                "customer_name": r.quote.recipient.name,
                "project": r.quote.project_id,
                "project_name": r.quote.project.name if r.quote.project_id else "",
                "quote_date": r.quote_date,
                "quote_status": r.quote.status,
                "total_gross": r.total_gross,
            })
        # 与 SearchSelect/既有 options 端点一致的有限分页信封（服务端排序稳定，最多 100 条）
        return Response({"results": rows, "page": 1, "page_size": 20, "has_more": False})

    @action(detail=False, methods=["post"], url_path="quick-create-project")
    def quick_create_project(self, request):
        if not can(request.user, "project.create"):
            raise PermissionDenied()
        from apps.common.retry import create_with_code
        from apps.projects.views import ProjectSerializer, next_project_code

        data = {k: v for k, v in request.data.items() if k in ("name", "industry", "machine_type", "region")}

        def _build():
            s = ProjectSerializer(data=data, context={"request": request})
            s.is_valid(raise_exception=True)
            p = create_with_code(next_project_code, lambda code: s.save(code=code, created_by=request.user), serializer=s)
            ensure_business_option("INDUSTRY", p.industry)
            ensure_business_option("MACHINE_TYPE", p.machine_type)
            ensure_business_option("REGION", p.region)
            audit(request, "create", "project", p.id, f"报价内快速新增项目 {p.code}（{p.name}）")
            return {"id": p.id, "code": p.code, "name": p.name}

        return _idempotent(request, "quick-create-project", data, _build)

    @action(detail=False, methods=["post"], url_path="quick-create-account")
    def quick_create_account(self, request):
        if not can(request.user, "quote.master_create"):
            raise PermissionDenied()
        from apps.organizations.models import Account, normalize_name
        from apps.organizations.views import AccountSerializer

        data = {k: v for k, v in request.data.items() if k in ("name", "kinds", "categories", "industry", "region", "address", "remark")}

        def _build():
            s = AccountSerializer(data=data)
            s.is_valid(raise_exception=True)
            name = str(s.validated_data.get("name", "")).strip()
            norm = normalize_name(name)
            if Account.objects.filter(normalized_name=norm).exists():
                dup = Account.objects.filter(normalized_name=norm).first()
                raise BusinessError(f"已存在名称相近的客户「{dup.name}」（#{dup.id}），禁止重复新建；请在搜索框选择该客户。", code="duplicate_account", http_status=409)
            a = s.save(created_by=request.user)
            ensure_business_option("INDUSTRY", a.industry)
            ensure_business_option("REGION", a.region)
            audit(request, "create", "account", a.id, f"报价内快速新增客户 {a.name}")
            return {"id": a.id, "name": a.name}

        return _idempotent(request, "quick-create-account", data, _build)

    @action(detail=False, methods=["post"], url_path="quick-create-contact")
    def quick_create_contact(self, request):
        if not can(request.user, "quote.master_create"):
            raise PermissionDenied()
        from apps.organizations.views import ContactSerializer

        data = {k: v for k, v in request.data.items() if k in ("account", "name", "department", "position", "mobile", "phone", "email", "remark")}

        def _build():
            s = ContactSerializer(data=data)
            s.is_valid(raise_exception=True)
            c = s.save()
            audit(request, "create", "contact", c.id, f"报价内快速新增联系人 {c.name}（{c.account.name}）")
            return {"id": c.id, "name": c.name, "account": c.account_id}

        return _idempotent(request, "quick-create-contact", data, _build)

    @action(detail=False, methods=["post"], url_path="quick-create-product")
    def quick_create_product(self, request):
        # 财务：仅限必要字段的新增（不获得产品停用/参数编辑/批量导入等主数据管理权）
        if not can(request.user, "quote.access"):
            raise PermissionDenied()
        full = can(request.user, "product.write")
        finance = has_role(request.user, FINANCE) and not full
        if not (full or finance):
            raise PermissionDenied()
        from apps.products.services import create_product

        keys = ("sku", "model", "name", "brand", "supply_type", "drawing_no", "unit", "tax_rate", "base_price", "technical_desc", "params", "category") if full else ("sku", "model", "name", "brand", "supply_type", "unit", "tax_rate", "base_price", "category")
        data = {k: v for k, v in request.data.items() if k in keys}

        def _build():
            p = create_product(data, request.user, enforce_brand=True)
            audit(request, "create", "product", p.id, f"报价内快速新增产品 {p.sku}" + ("（财务受限口径）" if finance else ""))
            return {
                "id": p.id, "sku": p.sku, "model": p.model, "name": p.name, "brand": p.brand,
                "category": p.category_id, "supply_type": p.supply_type_id,
                "supply_type_name": p.supply_type.name if p.supply_type_id else "",
            }

        return _idempotent(request, "quick-create-product", data, _build)

    @action(detail=True, methods=["post"], url_path="assign-project")
    def assign_project(self, request, pk=None):
        """R02-02：无项目报价补关联真实项目（专用受控动作）。不改变历史冻结快照/PDF；已有确认订单禁止改关联。"""
        from apps.projects.models import Project

        if not can(request.user, "quote.access") or not can(request.user, "project.create"):
            raise PermissionDenied()
        q = Quote.objects.select_for_update().get(pk=pk)
        if q.project_id is not None:
            raise BusinessError("该报价已关联项目；如需更换请取消草稿后重新创建。", code="already_linked", http_status=409)
        if q.orders.filter(status="CONFIRMED").exists():
            raise BusinessError("该报价已有确认的合同/订单，禁止补关联项目。", code="has_order", http_status=409)
        pid = int_param(request.data.get("project"), "project", required=True)
        proj = Project.objects.filter(pk=pid).first()
        if proj is None:
            raise BusinessError("项目不存在", code="not_found", http_status=404)
        q.project = proj
        q.save(update_fields=["project", "updated_at"])
        audit(request, "assign_project", "quote", q.id, f"报价 {q.code} 补关联项目 {proj.code}（{proj.name}）；历史快照与 PDF 不变")
        return Response(QuoteSerializer(q).data)

    def update(self, request, *a, **kw):
        # R02-01：询价登记已废止。历史报价的 inquiry 关联保留只读，不接受修改。
        if "inquiry" in (request.data or {}):
            raise serializers.ValidationError({"inquiry": "询价登记已废止：不能再关联或修改询价。"})
        partial = kw.pop("partial", False)
        self.get_object()
        q = Quote.objects.select_for_update().get(pk=kw.get("pk") or self.kwargs["pk"])
        s = self.get_serializer(q, data=request.data, partial=partial)
        s.is_valid(raise_exception=True)
        frozen = QuoteRevision.objects.filter(quote=q).exclude(status=QuoteRevision.DRAFT).exists()
        if frozen and any(k in s.validated_data and s.validated_data[k] != getattr(q, k) for k in ("project", "recipient", "legal_entity")):
            raise BusinessError("报价已有冻结版本，不能更换项目/接收客户/出具公司；请新建报价。", code="revision_frozen")
        q = s.save()
        if "legal_entity" in s.validated_data:
            QuoteRevision.objects.filter(quote=q, status=QuoteRevision.DRAFT).update(price_basis=q.legal_entity.price_basis)
        audit(request, "update", "quote", q.id, f"修改报价 {q.code}")
        return Response(self.get_serializer(q).data)

    @action(detail=True, methods=["post"])
    def status(self, request, pk=None):
        self.get_object()
        q = Quote.objects.select_for_update().get(pk=pk)
        new = request.data.get("status")
        if not isinstance(new, str) or new not in STATUS_FLOW.get(q.status, set()):
            raise BusinessError(f"不能从「{q.get_status_display()}」变更为「{STATUS_LABELS.get(new, new) if isinstance(new, str) else '无效状态'}」", code="bad_transition")
        if new in ("SENT", "ACCEPTED"):
            latest = q.revisions.filter(status=QuoteRevision.GENERATED).order_by("-version").first()
            if latest is None or latest.is_trial:
                raise BusinessError("最新生成的版本是“试用报价”（模板未签收），不能标记为已发送/已接受。请在模板签收后生成正式版本。", code="trial_quote")
        if q.status == "ACCEPTED" and q.orders.filter(status="CONFIRMED").exists():
            raise BusinessError("该报价已有有效的合同/订单确认，不能改回其他状态；请先撤销确认。", code="has_order")
        old = q.get_status_display()
        q.status = new
        if new == "SENT" and q.sent_at is None:
            q.sent_at = timezone.now()
        q.save(update_fields=["status", "sent_at", "updated_at"])
        services.sync_inquiry_status(q.inquiry)  # R02-01：仅为历史遗留关联的询价做状态维护（新报价无询价）
        audit(request, "status", "quote", q.id, f"报价 {q.code}：{old} → {q.get_status_display()}（报价状态不等于业绩）")
        return Response(QuoteSerializer(q).data)

    @action(detail=True, methods=["post"])
    def revisions(self, request, pk=None):
        q = self.get_object()
        src_id = int_param(request.data.get("source_revision_id"), "source_revision_id") if isinstance(request.data, dict) else None
        rev = services.create_next_revision(q, request.user, source_revision_id=src_id)
        audit(request, "new_revision", "quote", q.id, f"创建新版本 {rev.code}" + (f"（复制自版本 #{src_id}）" if src_id else ""))
        return Response(RevisionSerializer(rev).data, status=201)

    @action(detail=False, methods=["post"], url_path="copy-from-revision")
    def copy_from_revision(self, request):
        """R03-02：从历史已冻结报价版本创建全新报价（新编号、V1 草稿、幂等）。"""
        src_id = int_param(request.data.get("source_revision_id"), "source_revision_id", required=True)
        payload = {k: v for k, v in request.data.items() if k in ("source_revision_id", "legal_entity", "recipient", "recipient_contact", "project", "title", "copy_prices")}

        def _build():
            q = services.copy_quote_from_revision(src_id, payload, request.user)
            audit(request, "copy_from_revision", "quote", q.id, f"从历史报价版本 #{src_id} 复制新建报价 {q.code}")
            return _json_safe(QuoteSerializer(q).data)

        return _idempotent(request, "quote-copy-from-revision", payload, _build, user_scoped=True)


def _json_safe(data):
    import json

    from django.core.serializers.json import DjangoJSONEncoder

    class Enc(DjangoJSONEncoder):
        def default(self, o):
            if isinstance(o, Decimal):
                return str(o)
            return super().default(o)

    return json.loads(json.dumps(data, cls=Enc))


def _fresh(rev_id):
    return QuoteRevision.objects.select_related("quote").get(pk=rev_id)


def _quote_legacy_owner_check(user):
    def _check(rec):
        body = rec.response_json if isinstance(rec.response_json, dict) else {}
        if body.get("owner") == user.id:
            return True
        qid = body.get("id")
        if qid:
            return Quote.objects.filter(pk=qid, owner_id=user.id).exists()
        return False

    return _check


def _idempotent(request, resource, payload, build, *, user_scoped=False):
    """稳定幂等包装：有 request_id 时启用幂等记录（同内容重放/不同内容 409）；
    user_scoped=True 时按当前用户隔离幂等键，跨用户不共享缓存，兼容旧记录时核实归属。"""
    from apps.common.idempotency import request_id_of, run_idempotent

    rid = request_id_of(request)
    if rid:
        kw = {"user_id": request.user.id, "legacy_owner_check": _quote_legacy_owner_check(request.user)} if user_scoped else {}
        body, replayed = run_idempotent(resource, rid, payload, build, **kw)
        return Response(body, status=200 if replayed else 201)
    return Response(build(), status=201)


class RevisionViewSet(viewsets.GenericViewSet):
    queryset = QuoteRevision.objects.select_related("quote__legal_entity", "quote__recipient", "quote__project")
    serializer_class = RevisionSerializer
    permission_classes = [HasCap.of("quote.access")]

    def _expected(self, request):
        v = request.data.get("expected_version", request.headers.get("If-Match"))
        return int_param(v, "expected_version")

    def retrieve(self, request, pk=None):
        return Response(RevisionSerializer(self.get_object()).data)

    def partial_update(self, request, pk=None):
        self.get_object()
        rev = services.lock_revision_for_edit(int(pk), self._expected(request))
        s = RevisionSerializer(rev, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        # R12.1：商务条款与发件人自由编辑后自动入库，下次直接下拉选择
        if "delivery_terms" in s.validated_data:
            ensure_business_option("DELIVERY_TERM", rev.delivery_terms)
        if "warranty" in s.validated_data:
            ensure_business_option("WARRANTY_TERM", rev.warranty)
        if "payment_terms" in s.validated_data:
            ensure_business_option("PAYMENT_TERM", rev.payment_terms)
        if any(k in s.validated_data for k in ("sender_name", "sender_phone", "sender_email")) and (rev.sender_name or "").strip():
            ensure_business_option("SENDER", rev.sender_name, {"phone": rev.sender_phone or "", "email": rev.sender_email or ""})
        services.recalc_revision(rev)  # R02-03：条款（含整单台数）修改后立即重算权威金额
        services.bump(rev)
        # RC3-G4：与业务修改同一事务写审计；只记字段名（值可能含价格，由审计脱敏规则处理）
        audit(request, "update_revision", "quote_revision", rev.id, f"修改报价条款 {rev.code}", {"fields": sorted(s.validated_data), "quote_id": rev.quote_id})
        return Response(RevisionSerializer(_fresh(rev.pk)).data)

    @action(detail=True, methods=["post"], url_path="lines")
    def add_line(self, request, pk=None):
        self.get_object()
        rev = services.lock_revision_for_edit(int(pk), self._expected(request))
        data = {k: v for k, v in request.data.items() if k not in ("expected_version", "product")}
        # R02-03：新口径行编辑只接收最终含税单价，禁止经旧 discount_rate 参数绕过策略
        if rev.pricing_policy == QuoteRevision.PRICING_GROSS_FINAL and "discount_rate" in data:
            raise serializers.ValidationError({"discount_rate": "含税口径下折扣通过“批量折扣”工具一次性改价，不能直接设置折扣率。"})
        has_price = "unit_price" in request.data and request.data.get("unit_price") not in (None, "")
        explicit_confirmed = request.data.get("price_confirmed")
        pid = int_param(request.data.get("product"), "product")
        if pid is not None:
            prod = Product.objects.select_related("supply_type").filter(pk=pid).first()
            if not prod:
                raise BusinessError("产品不存在", code="not_found", http_status=404)
            if not prod.active:
                raise BusinessError("产品已停用，不能加入新报价", code="inactive_product")
            # 从产品库复制，之后与产品库解耦；R03-01：复制供货类型快照，且新 GROSS_FINAL_V1 不把旧参考价当权威单价
            norm_params = []
            for p in (prod.params or []):
                if not isinstance(p, dict):
                    continue
                lbl = str(p.get("label") or p.get("key") or "").strip()
                k = str(p.get("key") or lbl).strip()
                if not k:
                    continue
                norm_params.append({"key": k, "label": lbl or k, "value": str(p.get("value") or "").strip(), "unit": str(p.get("unit") or "").strip()})
            defaults = {
                "model": prod.model, "name": prod.name, "brand": prod.brand, "description": prod.technical_desc,
                "params": norm_params, "visible_param_keys": [p["key"] for p in norm_params],
                "unit": prod.unit, "tax_rate": str(prod.tax_rate),
                "supply_option": prod.supply_type_id,
                "supply_type": prod.supply_type.name if prod.supply_type_id else "",
            }
            for k, v in defaults.items():
                if data.get(k) in (None, ""):
                    data[k] = v
            if rev.pricing_policy == QuoteRevision.PRICING_GROSS_FINAL:
                if not has_price:
                    data["unit_price"] = "0"
                    data["price_confirmed"] = explicit_confirmed in (True, "true", "1", 1)
                else:
                    data["price_confirmed"] = False if explicit_confirmed in (False, "false", "0", 0) else True
            else:
                if not has_price:
                    data["unit_price"] = str(prod.base_price)
                data.setdefault("price_confirmed", True)
        else:
            if not str(data.get("name", "")).strip():
                raise serializers.ValidationError({"name": "非标项需填写名称"})
            data.setdefault("model", "—")
            if not has_price:
                data["unit_price"] = "0"
                data["price_confirmed"] = explicit_confirmed in (True, "true", "1", 1)
            else:
                data["price_confirmed"] = False if explicit_confirmed in (False, "false", "0", 0) else True
            if data.get("supply_option") and not data.get("supply_type"):
                from apps.organizations.models import BusinessOption

                opt = BusinessOption.objects.filter(pk=data["supply_option"], kind="SUPPLY_TYPE").first()
                if opt:
                    data["supply_type"] = opt.name
        data.setdefault("qty", "1")
        if "visible_param_keys" not in data and isinstance(data.get("params"), list):
            # 手工行：默认显示全部填写的参数（与从产品库加入的行一致）
            data["visible_param_keys"] = [str(p.get("key") or f"p{i + 1}")[:40] for i, p in enumerate(data["params"]) if isinstance(p, dict)]
        if QuoteLine.objects.filter(revision=rev).count() >= 300:
            raise BusinessError("单份报价最多 300 行", code="too_many_lines")
        data.setdefault("sort", QuoteLine.objects.filter(revision=rev).count() + 1)
        s = QuoteLineSerializer(data=data)
        s.is_valid(raise_exception=True)
        ln = s.save(revision=rev, product_id=pid)
        ensure_business_option("UNIT", ln.unit)
        ensure_business_option("BRAND", ln.brand)
        for p in ln.params or []:
            if isinstance(p, dict) and p.get("label"):
                ensure_business_option("PARAM_LABEL", p["label"], {"unit": p.get("unit") or ""})
        services.recalc_revision(rev)
        services.bump(rev)
        audit(request, "add_line", "quote_revision", rev.id, f"新增报价行 {ln.model} {ln.name}（{rev.code}）", {"line_id": ln.id, "quote_id": rev.quote_id})
        return Response(RevisionSerializer(_fresh(rev.pk)).data, status=201)

    @action(detail=True, methods=["patch", "delete"], url_path=r"lines/(?P<line_id>\d+)")
    def edit_line(self, request, pk=None, line_id=None):
        self.get_object()
        rev = services.lock_revision_for_edit(int(pk), self._expected(request))
        ln = QuoteLine.objects.select_for_update().filter(revision=rev, pk=int(line_id)).first()
        if not ln:
            raise BusinessError("报价行不存在", code="not_found", http_status=404)
        if request.method == "DELETE":
            audit(request, "delete_line", "quote_revision", rev.id, f"删除报价行 {ln.model} {ln.name}（{rev.code}）", {"line_id": ln.id, "quote_id": rev.quote_id})
            ln.delete()
        else:
            if rev.pricing_policy == QuoteRevision.PRICING_GROSS_FINAL and "discount_rate" in request.data:
                raise serializers.ValidationError({"discount_rate": "含税口径下折扣通过“批量折扣”工具一次性改价，不能直接设置折扣率。"})
            before = {f: str(getattr(ln, f)) for f in ("qty", "multiplier", "unit_price", "price_confirmed", "supply_type", "tax_rate", "discount_rate", "unit", "brand", "description", "part_location", "name", "model", "remark", "visible_param_keys", "params")}
            payload = {k: v for k, v in request.data.items() if k != "expected_version"}
            # R12.1：行内新增参数且未显式传 visible_param_keys 时，保留已有勾选并自动勾选新加参数
            if "params" in payload and "visible_param_keys" not in payload and isinstance(payload["params"], list):
                old_keys = {str(p.get("key") or "") for p in (ln.params or []) if isinstance(p, dict)}
                cur_vis = list(ln.visible_param_keys or [])
                new_keys = []
                for i, p in enumerate(payload["params"][:60]):
                    if isinstance(p, dict) and str(p.get("label", "")).strip():
                        k = str(p.get("key") or f"p{i + 1}").strip()[:40] or f"p{i + 1}"
                        new_keys.append(k)
                        if k not in old_keys and k not in cur_vis:
                            cur_vis.append(k)
                payload["visible_param_keys"] = [k for k in cur_vis if k in set(new_keys)]
            # R03-01：用户明确录入单价时自动置 price_confirmed=True（除非显式传 False）
            if "unit_price" in payload and payload["unit_price"] not in (None, "") and "price_confirmed" not in payload:
                payload["price_confirmed"] = True
            if payload.get("supply_option") and "supply_type" not in payload:
                from apps.organizations.models import BusinessOption

                opt = BusinessOption.objects.filter(pk=payload["supply_option"], kind="SUPPLY_TYPE").first()
                if opt:
                    payload["supply_type"] = opt.name
            s = QuoteLineSerializer(ln, data=payload, partial=True)
            s.is_valid(raise_exception=True)
            s.save()
            if "unit" in s.validated_data:
                ensure_business_option("UNIT", ln.unit)
            if "brand" in s.validated_data:
                ensure_business_option("BRAND", ln.brand)
            if "params" in s.validated_data:
                for p in ln.params or []:
                    if isinstance(p, dict) and p.get("label"):
                        ensure_business_option("PARAM_LABEL", p["label"], {"unit": p.get("unit") or ""})
            changed = sorted(k for k in s.validated_data if before.get(k, None) != str(getattr(ln, k)))
            audit(request, "edit_line", "quote_revision", rev.id, f"修改报价行 {ln.model}（{rev.code}）：{'、'.join(changed) or '无变化'}",
                  {"line_id": ln.id, "quote_id": rev.quote_id, "fields": changed})
        services.recalc_revision(rev)
        services.bump(rev)
        return Response(RevisionSerializer(_fresh(rev.pk)).data)

    @action(detail=True, methods=["post"], url_path="save-product")
    def save_line_as_product(self, request, pk=None):
        """把报价中的手工新增行存入产品库（商务/负责人）。不修改任何已有报价。"""
        if not can(request.user, "product.write"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied()
        rev = self.get_object()
        ln = QuoteLine.objects.filter(revision=rev, pk=int_param(request.data.get("line"), "line", required=True)).first()
        if not ln:
            raise BusinessError("报价行不存在", code="not_found", http_status=404)
        sku = str_param(request.data.get("sku"), "sku", 60) or ""
        cat = int_param(request.data.get("category"), "category", required=True)
        from apps.products.services import create_product

        p = create_product(
            {
                "sku": sku,
                "model": ln.model,
                "name": ln.name,
                "brand": ln.brand,
                "category": cat,
                "supply_type": ln.supply_option_id,
                "unit": ln.unit,
                "tax_rate": ln.tax_rate,
                "base_price": ln.unit_price,
                "technical_desc": ln.description,
                "params": ln.params,
            },
            request.user,
        )
        audit(request, "create", "product", p.id, f"由报价行新增产品 {p.sku}")
        return Response({"id": p.id, "sku": p.sku}, status=201)

    @action(detail=True, methods=["post"], url_path="apply-discount")
    def apply_discount(self, request, pk=None):
        """R02-03：批量折扣 = 一次性内部改价工具。以当前最终含税单价为基准：
        new = round2(old × (1 − rate))；rate=0.05 表示优惠 5%。全成功或全回滚；
        expected_version + request_id 防重复点击/网络重试；逐行审计（原价/比率/新价，不输出到客户 PDF）。"""
        from apps.common.idempotency import lookup_done, request_id_of, run_idempotent

        self.get_object()
        try:
            rate = Decimal(str(request.data.get("rate", "")).strip())
        except Exception:
            raise serializers.ValidationError({"rate": "折扣率应为数字，如 0.05 表示优惠 5%"})
        if not rate.is_finite() or not (Decimal(0) <= rate < Decimal(1)):
            raise serializers.ValidationError({"rate": "折扣率应在 0～1 之间，例如 0.05 表示优惠 5%（0 表示不变）"})
        line_ids = request.data.get("line_ids")
        if not isinstance(line_ids, list) or not line_ids or not all(str(x).isdigit() for x in line_ids):
            raise serializers.ValidationError({"line_ids": "请选择要应用折扣的报价行"})
        payload = {"revision": int(pk), "line_ids": sorted(int(x) for x in line_ids), "rate": format(rate, "f")}
        # 幂等重放预检：先于加锁/乐观校验，保证同请求重试（含旧 expected_version）返回原结果
        rid = request_id_of(request)
        if rid:
            replayed = lookup_done("apply-discount", rid, payload)
            if replayed is not None:
                return Response(replayed)
        rev = services.lock_revision_for_edit(int(pk), self._expected(request))
        if rev.pricing_policy != QuoteRevision.PRICING_GROSS_FINAL:
            raise BusinessError("旧口径草稿不支持折扣工具；请新建版本（新含税口径）。", code="legacy_policy", http_status=409)
        rate_str = format((rate * 100).normalize(), "f")

        def _build():
            lines = list(QuoteLine.objects.select_for_update().filter(revision=rev, pk__in=payload["line_ids"]).order_by("sort", "id"))
            if len(lines) != len(payload["line_ids"]):
                raise BusinessError("部分报价行不存在，请刷新后重试。", code="not_found", http_status=404)
            for ln in lines:
                old = ln.unit_price
                ln.unit_price = apply_discount(ln.unit_price, rate)
                ln.discount_rate = Decimal("0")  # 旧模型兼容字段保持 0，不二次扣除
                ln.save(update_fields=["unit_price", "discount_rate"])
                audit(request, "apply_discount", "quote_revision", rev.id, f"行 {ln.model} {ln.name}：{old} → {ln.unit_price}（优惠 {rate_str}%）",
                      {"line_id": ln.id, "old_price": str(old), "new_price": str(ln.unit_price), "rate": format(rate, "f"), "quote_id": rev.quote_id})
            services.recalc_revision(rev)
            services.bump(rev)
            return RevisionSerializer(_fresh(rev.pk)).data

        if rid:
            body, _replayed = run_idempotent("apply-discount", rid, payload, _build)
            return Response(body)
        return Response(_build())

    @action(detail=True, methods=["post"])
    def render(self, request, pk=None):
        """生成并冻结。模板未签收时必须显式 trial=true，生成带水印的试用报价；否则 409 template_unsigned。"""
        self.get_object()
        trial = request.data.get("trial") in (True, "true", "1", 1)
        try:
            rev = services.generate_revision(int(pk), request.user, trial=trial)
        except services.PdfFailed as e:
            audit(request, "generate_pdf_failed", "quote_revision", pk, f"报价 PDF 生成失败：{e.message[:120]}")
            resp = Response({"code": "pdf_failed", "message": f"PDF 生成失败，草稿已保留，可修正后重试：{e.message}", "field_errors": {}, "request_id": getattr(request, "request_id", "")}, status=500)
            resp._ish_commit = True  # 提交 last_error 与审计记录（草稿内容未改变）
            return resp
        audit(request, "generate_pdf", "quote_revision", rev.id, f"生成{'试用' if rev.is_trial else '正式'}报价 PDF {rev.code}", {"pdf_sha256": rev.pdf_sha256, "snapshot_sha256": rev.snapshot_sha256, "trial": rev.is_trial})
        return Response(RevisionSerializer(_fresh(rev.pk)).data)

    @action(detail=True, methods=["get"], renderer_classes=BINARY_RENDERERS)
    def preview(self, request, pk=None):
        """草稿预览：直接渲染（不存档）。已冻结版本返回存档原字节。"""
        from .pdf import render_quote_pdf

        rev = self.get_object()
        if rev.status == QuoteRevision.GENERATED:
            pdf = services.read_revision_pdf(rev)
        else:
            services.recalc_revision(rev, save=False)
            signed, _so = services.signoff_state(rev.quote.legal_entity)
            snap = services.build_snapshot(rev)
            snap["trial"] = not signed
            snap["watermark"] = "DRAFT" if signed else "TRIAL"  # 草稿预览永远带水印
            pdf = render_quote_pdf(snap)
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="preview-{rev.id}.pdf"'
        return resp

    @action(detail=True, methods=["get"], renderer_classes=BINARY_RENDERERS)
    def pdf(self, request, pk=None):
        rev = self.get_object()
        if rev.status != QuoteRevision.GENERATED:
            raise BusinessError("该版本尚未生成 PDF", code="not_generated", http_status=404)
        data = services.read_revision_pdf(rev)  # 正式下载永远返回存档原字节（不重渲染）
        audit(request, "download_pdf", "quote_revision", rev.id, f"下载报价 PDF {rev.code}")
        resp = HttpResponse(data, content_type="application/pdf")
        disp = "inline" if request.query_params.get("inline") == "1" else "attachment"
        fname = f"{'试用-' if rev.is_trial else ''}{rev.code}.pdf"
        ascii_name = f"{'TRIAL-' if rev.is_trial else ''}{rev.code}.pdf"
        resp["Content-Disposition"] = f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{urlquote(fname)}"
        resp["X-Quote-Trial"] = "1" if rev.is_trial else "0"
        resp["X-Content-SHA256"] = rev.pdf_sha256
        return resp

    @action(detail=True, methods=["get"], renderer_classes=BINARY_RENDERERS)
    def xlsx(self, request, pk=None):
        """R03-03：导出报价单 Excel（已冻结版本用 snapshot；草稿用 build_snapshot）。"""
        from apps.common.pdfkit import canonical_json, sha256_bytes

        from .xlsx import render_quote_xlsx

        rev = self.get_object()
        if rev.status == QuoteRevision.GENERATED and rev.snapshot:
            snap = rev.snapshot
            snap_sha = rev.snapshot_sha256 or sha256_bytes(canonical_json(snap))
        else:
            services.recalc_revision(rev, save=False)
            signed, _so = services.signoff_state(rev.quote.legal_entity)
            snap = services.build_snapshot(rev)
            snap["trial"] = not signed
            snap_sha = sha256_bytes(canonical_json(snap))
        data = render_quote_xlsx(snap, status=rev.status, snapshot_sha256=snap_sha)
        digest = sha256_bytes(data)
        audit(request, "download_xlsx", "quote_revision", rev.id, f"导出报价 Excel {rev.code}", {"xlsx_sha256": digest, "status": rev.status})
        resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        prefix = "草稿-" if rev.status != QuoteRevision.GENERATED else ("试用-" if rev.is_trial else "")
        ascii_prefix = "DRAFT-" if rev.status != QuoteRevision.GENERATED else ("TRIAL-" if rev.is_trial else "")
        fname = f"{prefix}{rev.code}.xlsx"
        ascii_name = f"{ascii_prefix}{rev.code}.xlsx"
        resp["Content-Disposition"] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{urlquote(fname)}'
        resp["X-Content-SHA256"] = digest
        return resp


def quote_summary_for(user, project):
    """项目详情中的报价摘要：仅报价权限角色（D2：销售/财务/管理员一律空列表）。"""
    if not can(user, "quote.access"):
        return []
    qs = project.quotes.select_related("recipient", "legal_entity").prefetch_related("revisions")
    out = []
    for q in qs:
        r = q.revisions.order_by("-version").first()
        out.append({"id": q.id, "code": q.code, "recipient_name": q.recipient.name, "legal_entity_name": q.legal_entity.short_name, "status": q.status, "status_label": q.get_status_display(),
                    "latest_version": r.version if r else None, "total_gross": str(r.total_gross) if r else None,
                    "frozen_revisions": [{"id": x.id, "version": x.version} for x in q.revisions.order_by("version") if x.status == QuoteRevision.GENERATED], "updated_at": q.updated_at})
    return out


class PriceHistoryView(APIView):
    """历史价格组合查询（RC2）：只查已生成（冻结）且非试用的报价行；按型号/名称、客户、出具主体、项目、日期区间组合筛选。
    仅 LEADER/ASSISTANT（D2：销售、财务、管理员 403）。"""

    permission_classes = [HasCap.of("quote.access")]

    def get(self, request):
        p = request.query_params
        qs = QuoteLine.objects.filter(revision__status=QuoteRevision.GENERATED, revision__is_trial=False).select_related("revision__quote__recipient", "revision__quote__legal_entity", "revision__quote__project")
        if v := p.get("model"):
            v = str_param(v, "model", 80)
            qs = qs.filter(Q(model__icontains=v) | Q(name__icontains=v))
        if (v := int_param(p.get("product"), "product")) is not None:
            qs = qs.filter(product_id=v)
        for f, lookup in (("recipient", "revision__quote__recipient_id"), ("legal_entity", "revision__quote__legal_entity_id"), ("project", "revision__quote__project_id")):
            if (v := int_param(p.get(f), f)) is not None:
                qs = qs.filter(**{lookup: v})
        for f, lookup in (("date_from", "revision__quote_date__gte"), ("date_to", "revision__quote_date__lte")):
            if d := p.get(f):
                try:
                    qs = qs.filter(**{lookup: timezone.datetime.fromisoformat(d).date()})
                except ValueError:
                    raise serializers.ValidationError({f: "日期格式应为 YYYY-MM-DD"})
        rows = []
        for ln in qs.order_by("-revision__quote_date", "-id")[:500]:
            r = ln.revision
            rows.append({"quote_id": r.quote_id, "code": r.code, "quote_date": r.quote_date, "quote_status": r.quote.get_status_display(), "recipient_name": r.quote.recipient.name,
                         "legal_entity_name": r.quote.legal_entity.short_name, "project_name": r.quote.project.name if r.quote.project_id else "", "model": ln.model, "name": ln.name, "unit": ln.unit,
                         "qty": str(ln.qty), "multiplier": str(ln.multiplier), "unit_price": str(ln.unit_price), "price_basis": r.price_basis, "tax_rate": str(ln.tax_rate),
                         "discount_rate": str(ln.discount_rate), "line_net": str(ln.line_net), "line_gross": str(ln.line_gross)})
        return Response(rows)


class QuotePresetViewSet(viewsets.GenericViewSet):
    """R03-02 / R03.2：报价模板中心（个人模板 PERSONAL / 团队共享模板 SHARED + 版本审批发布）。"""

    permission_classes = [HasCap.of("quote.access")]
    http_method_names = ["get", "post", "patch", "delete"]

    def destroy(self, request, pk=None):
        with transaction.atomic():
            obj = QuotePreset.objects.select_for_update().get(pk=self.get_object().pk)
            is_own_personal = obj.scope == QuotePreset.PERSONAL and obj.created_by_id == request.user.id
            if not (can(request.user, "preset.delete") or is_own_personal):
                raise PermissionDenied("当前账号没有删除该报价模板的权限")
            name, pid = obj.name, obj.id
            obj.published_version = None
            obj.save(update_fields=["published_version"])
            obj.versions.all().update(base_version=None)
            obj.delete()
            audit(request, "delete", "quote_preset", pid, f"删除报价模板 {name}")
        return Response(status=204)

    def get_queryset(self):
        u = self.request.user
        qs = QuotePreset.objects.select_related(
            "legal_entity", "created_by", "published_version"
        ).prefetch_related(
            "versions__created_by", "versions__submitted_by", "versions__reviewed_by", "versions__base_version"
        )
        # PERSONAL 模板仅创建者可见；SHARED 模板对有发布/提案权者可见全部，其他报价用户仅见已发布版本
        if can(u, "template.publish") or can(u, "template.propose"):
            return qs.filter(Q(scope=QuotePreset.SHARED) | Q(scope=QuotePreset.PERSONAL, created_by=u))
        return qs.filter(
            Q(scope=QuotePreset.PERSONAL, created_by=u)
            | Q(scope=QuotePreset.SHARED, published_version__isnull=False)
        )

    def _serialize_version(self, v):
        return {
            "id": v.id,
            "version": v.version,
            "schema_version": v.schema_version,
            "status": v.status,
            "status_label": v.get_status_display(),
            "base_version": v.base_version.version if v.base_version_id else None,
            "content_sha256": v.content_sha256,
            "change_note": v.change_note,
            "source_quote_revision": v.source_quote_revision_id,
            "created_by": v.created_by_id,
            "created_by_name": v.created_by.name if v.created_by else "",
            "created_at": v.created_at,
            "submitted_by_name": v.submitted_by.name if v.submitted_by else "",
            "submitted_at": v.submitted_at,
            "reviewed_by_name": v.reviewed_by.name if v.reviewed_by else "",
            "reviewed_at": v.reviewed_at,
            "review_note": v.review_note,
            "payload": v.payload,
        }

    def _serialize(self, preset, include_versions=False):
        u = self.request.user
        can_see_unpub = can(u, "template.propose") or can(u, "template.publish")
        versions = list(preset.versions.all())
        pub = preset.published_version
        if preset.scope == QuotePreset.SHARED and not can_see_unpub:
            # R03.2-QA-FIX：非提案/审批角色（如 FINANCE）绝不暴露 DRAFT/PENDING/REJECTED/WITHDRAWN/ARCHIVED 等未发布版本
            latest = pub
            pending = None
            visible_versions = [pub] if pub else []
        else:
            latest = next((v for v in versions if v.version == preset.current_version), None) or (versions[0] if versions else None)
            pending = next((v for v in versions if v.status == QuotePresetVersion.PENDING), None)
            visible_versions = versions
        active_ver = latest if preset.scope == QuotePreset.PERSONAL else (pub or latest)
        payload = active_ver.payload if active_ver else {}
        lines = payload.get("lines") or []
        usable = bool(preset.active and (
            (preset.scope == QuotePreset.PERSONAL and latest and latest.status == QuotePresetVersion.PRIVATE)
            or (preset.scope == QuotePreset.SHARED and pub and pub.status in QuotePresetVersion.PUBLISHED_STATUSES)
        ))
        effective_ver = (
            latest.version
            if (preset.scope == QuotePreset.PERSONAL and latest and latest.status == QuotePresetVersion.PRIVATE)
            else (pub.version if (pub and pub.status in QuotePresetVersion.PUBLISHED_STATUSES) else None)
        )
        out = {
            "id": preset.id,
            "name": preset.name,
            "legal_entity": preset.legal_entity_id,
            "legal_entity_name": preset.legal_entity.short_name,
            "kind": preset.kind,
            "kind_label": preset.get_kind_display(),
            "scope": preset.scope,
            "scope_label": preset.get_scope_display(),
            "active": preset.active,
            "usable": usable,
            "effective_version": effective_ver,
            "current_version": (pub.version if (preset.scope == QuotePreset.SHARED and not can_see_unpub and pub) else preset.current_version),
            "published_version": pub.version if pub else None,
            "published_status": pub.status if pub else None,
            "latest_version": latest.version if latest else None,
            "latest_status": latest.status if latest else None,
            "latest_status_label": latest.get_status_display() if latest else "",
            "latest_review_note": latest.review_note if (latest and can_see_unpub) else "",
            "latest_change_note": latest.change_note if (latest and can_see_unpub) else "",
            "pending_version": pending.version if pending else None,
            "usage_count": preset.usage_count,
            "last_used_at": preset.last_used_at,
            "created_by": preset.created_by_id,
            "created_by_name": preset.created_by.name if preset.created_by else "",
            "created_at": preset.created_at,
            "updated_at": preset.updated_at,
            "line_count": len(lines),
            "supply_types": list(dict.fromkeys(ln.get("supply_type") for ln in lines if ln.get("supply_type"))),
            "brands": list(dict.fromkeys(ln.get("brand") for ln in lines if ln.get("brand"))),
            "models": [ln.get("model") for ln in lines[:6] if ln.get("model")],
            "payload": payload,
        }
        if include_versions:
            out["versions"] = [self._serialize_version(v) for v in visible_versions]
        return out

    def list(self, request):
        qs = self.get_queryset()
        p = request.query_params
        if (sc := p.get("scope")) in (QuotePreset.PERSONAL, QuotePreset.SHARED):
            qs = qs.filter(scope=sc)
        if (v := int_param(p.get("legal_entity"), "legal_entity")) is not None:
            qs = qs.filter(legal_entity_id=v)
        if (k := p.get("kind")) in (QuotePreset.FULL, QuotePreset.TERMS_ONLY):
            qs = qs.filter(kind=k)
        if p.get("active") in ("0", "1"):
            qs = qs.filter(active=p["active"] == "1")
        for f, lookup in (
            ("date_from", "created_at__date__gte"),
            ("date_to", "created_at__date__lte"),
            ("used_from", "last_used_at__date__gte"),
            ("used_to", "last_used_at__date__lte"),
        ):
            if d := p.get(f):
                try:
                    qs = qs.filter(**{lookup: timezone.datetime.fromisoformat(d).date()})
                except ValueError:
                    raise serializers.ValidationError({f: "日期格式应为 YYYY-MM-DD"})
        sort_by = p.get("sort") or "usage"
        if sort_by == "recent":
            qs = qs.order_by(F("last_used_at").desc(nulls_last=True), "-updated_at", "-id")
        elif sort_by == "created":
            qs = qs.order_by("-created_at", "-id")
        else:
            qs = qs.order_by("-usage_count", F("last_used_at").desc(nulls_last=True), "-updated_at", "-id")
        q_kw = (str_param(p.get("q"), "q", 100) or "").lower()
        st_kw = (str_param(p.get("supply_type"), "supply_type", 60) or "").lower()
        status_filter = (p.get("status") or "").strip().upper()
        usable_only = p.get("usable_only") in ("1", "true", "True")
        if usable_only:
            qs = qs.filter(active=True)
        out = []
        # R03.2-FINAL-CLOSURE：分批迭代先过滤再截断（最多返回 300 条），id tie-break 保证顺序稳定、>300 不漏项
        batch_size = 200
        offset = 0
        while len(out) < 300:
            batch = list(qs[offset : offset + batch_size])
            if not batch:
                break
            offset += len(batch)
            for preset in batch:
                item = self._serialize(preset)
                if usable_only and not item["usable"]:
                    continue
                if status_filter == "PUBLISHED":
                    if not item["published_version"] and item["scope"] == QuotePreset.SHARED:
                        continue
                elif status_filter in (QuotePresetVersion.PENDING, QuotePresetVersion.REJECTED, QuotePresetVersion.DRAFT, QuotePresetVersion.PRIVATE):
                    if item["latest_status"] != status_filter and not (status_filter == QuotePresetVersion.PENDING and item["pending_version"]):
                        continue
                lines = (item.get("payload") or {}).get("lines") or []
                if st_kw:
                    if not any(st_kw in (ln.get("supply_type") or "").lower() for ln in lines):
                        continue
                if q_kw:
                    hay = " ".join(
                        [item["name"], item["legal_entity_name"]]
                        + [f"{ln.get('name', '')} {ln.get('model', '')} {ln.get('brand', '')} {ln.get('supply_type', '')}" for ln in lines]
                    ).lower()
                    if q_kw not in hay:
                        continue
                out.append(item)
                if len(out) >= 300:
                    break
            if len(batch) < batch_size:
                break
        return Response(out)

    def retrieve(self, request, pk=None):
        return Response(self._serialize(self.get_object(), include_versions=True))

    def create(self, request):
        from apps.organizations.models import LegalEntity

        name = str_param(request.data.get("name"), "name", 120, required=True)
        kind = str(request.data.get("kind") or QuotePreset.FULL)
        if kind not in (QuotePreset.FULL, QuotePreset.TERMS_ONLY):
            raise BusinessError("模板类型仅支持 FULL 或 TERMS_ONLY。", code="bad_kind", http_status=400)
        scope = str(request.data.get("scope") or QuotePreset.PERSONAL).upper()
        if scope not in (QuotePreset.PERSONAL, QuotePreset.SHARED):
            raise BusinessError("模板范围仅支持 PERSONAL 或 SHARED。", code="bad_scope", http_status=400)
        if scope == QuotePreset.SHARED and not can(request.user, "template.propose"):
            raise PermissionDenied("无权创建团队共享模板")
        src_rev_id = int_param(request.data.get("source_quote_revision"), "source_quote_revision")
        src_rev = None
        if src_rev_id is not None:
            src_rev = QuoteRevision.objects.select_related("quote__legal_entity").filter(pk=src_rev_id).first()
            if not src_rev:
                raise BusinessError("来源报价版本不存在。", code="not_found", http_status=404)
            ent = src_rev.quote.legal_entity
            payload = services.build_preset_payload_from_revision(src_rev, kind)
        else:
            ent_id = int_param(request.data.get("legal_entity"), "legal_entity", required=True)
            ent = LegalEntity.objects.filter(pk=ent_id, active=True).first()
            if not ent:
                raise BusinessError("出具公司不存在或已停用。", code="entity_required", http_status=400)
            payload = services.validate_preset_payload(request.data.get("payload") or {}, kind)
        change_note = str_param(request.data.get("change_note"), "change_note", 300)
        submit_now = request.data.get("submit_now") in (True, "true", "1", 1)
        preset = QuotePreset.objects.create(name=name, legal_entity=ent, kind=kind, scope=scope, created_by=request.user)
        pv = services.create_preset_version(preset, payload, request.user, source_rev=src_rev, change_note=change_note)
        if scope == QuotePreset.SHARED and submit_now:
            services.submit_preset_version(preset.id, pv.version, request.user, change_note=change_note)
        preset.refresh_from_db()
        audit(request, "create_preset", "quote_preset", preset.id, f"新建{preset.get_scope_display()} {preset.name}（{preset.get_kind_display()}）")
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True), status=201)

    def partial_update(self, request, pk=None):
        preset = QuotePreset.objects.select_for_update().get(pk=self.get_object().pk)
        if preset.scope == QuotePreset.PERSONAL:
            if preset.created_by_id != request.user.id:
                raise PermissionDenied("个人模板仅创建者可以修改")
        else:
            if "active" in request.data and not can(request.user, "template.publish"):
                raise PermissionDenied("仅部门负责人可停用或启用团队共享模板")
            if "name" in request.data and not can(request.user, "template.propose"):
                raise PermissionDenied("无权修改团队共享模板名称")
        changed = []
        if "name" in request.data:
            preset.name = str_param(request.data.get("name"), "name", 120, required=True)
            changed.append("name")
        if "active" in request.data:
            preset.active = request.data.get("active") in (True, "true", "1", 1)
            changed.append("active")
        if changed:
            preset.save(update_fields=changed + ["updated_at"])
            audit(request, "update_preset", "quote_preset", preset.id, f"更新报价模板 {preset.name}：{'、'.join(changed)}")
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True))

    @action(detail=True, methods=["post"], url_path="versions")
    def add_version(self, request, pk=None):
        """新增版本（PERSONAL → PRIVATE；SHARED → DRAFT，可从历史/被退回版本复制内容生成新草稿）。"""
        preset = self.get_object()
        src_rev_id = int_param(request.data.get("source_quote_revision"), "source_quote_revision")
        src_ver_num = int_param(request.data.get("copy_from_version"), "copy_from_version")
        src_rev = None
        if src_rev_id is not None:
            src_rev = QuoteRevision.objects.select_related("quote__legal_entity").filter(pk=src_rev_id).first()
            if not src_rev:
                raise BusinessError("来源报价版本不存在。", code="not_found", http_status=404)
            payload = services.build_preset_payload_from_revision(src_rev, preset.kind)
        elif src_ver_num is not None:
            src_pv = QuotePresetVersion.objects.filter(preset=preset, version=src_ver_num).first()
            if not src_pv:
                raise BusinessError("来源模板版本不存在。", code="not_found", http_status=404)
            payload = services.validate_preset_payload(request.data.get("payload") or src_pv.payload, preset.kind)
        else:
            payload = services.validate_preset_payload(request.data.get("payload") or {}, preset.kind)
        change_note = str_param(request.data.get("change_note"), "change_note", 300)
        pv = services.create_preset_version(preset, payload, request.user, source_rev=src_rev, change_note=change_note)
        audit(request, "new_preset_version", "quote_preset", preset.id, f"报价模板 {preset.name} 新增版本 V{pv.version}（{pv.get_status_display()}）")
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True), status=201)

    @action(detail=True, methods=["patch"], url_path=r"versions/(?P<version>\d+)")
    def edit_version(self, request, pk=None, version=None):
        preset = self.get_object()
        payload = request.data.get("payload")
        if payload is None:
            pv0 = QuotePresetVersion.objects.filter(preset=preset, version=int(version)).first()
            payload = pv0.payload if pv0 else {}
        change_note = request.data.get("change_note")
        pv = services.update_preset_draft_version(preset.id, int(version), payload, request.user, change_note=change_note)
        audit(request, "edit_preset_version", "quote_preset", preset.id, f"修改团队模板 {preset.name} 草稿 V{pv.version}")
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True))

    @action(detail=True, methods=["post"], url_path=r"versions/(?P<version>\d+)/submit")
    def submit_version(self, request, pk=None, version=None):
        preset = self.get_object()
        change_note = str_param(request.data.get("change_note"), "change_note", 300)
        pv = services.submit_preset_version(preset.id, int(version), request.user, change_note=change_note)
        audit(request, "submit_preset_version", "quote_preset", preset.id, f"提交团队模板 {preset.name} V{pv.version} 审核")
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True))

    @action(detail=True, methods=["post"], url_path=r"versions/(?P<version>\d+)/approve")
    def approve_version(self, request, pk=None, version=None):
        preset = self.get_object()
        review_note = str_param(request.data.get("review_note") or request.data.get("note"), "review_note", 300)
        pv = services.approve_preset_version(preset.id, int(version), request.user, review_note=review_note)
        audit(request, "approve_preset_version", "quote_preset", preset.id, f"审批通过并发布团队模板 {preset.name} V{pv.version}", {"review_note": pv.review_note})
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True))

    @action(detail=True, methods=["post"], url_path=r"versions/(?P<version>\d+)/reject")
    def reject_version(self, request, pk=None, version=None):
        preset = self.get_object()
        review_note = str_param(request.data.get("review_note") or request.data.get("note"), "review_note", 300)
        pv = services.reject_preset_version(preset.id, int(version), request.user, review_note=review_note)
        audit(request, "reject_preset_version", "quote_preset", preset.id, f"退回团队模板 {preset.name} V{pv.version}", {"review_note": pv.review_note})
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True))

    @action(detail=True, methods=["post"], url_path=r"versions/(?P<version>\d+)/withdraw")
    def withdraw_version(self, request, pk=None, version=None):
        preset = self.get_object()
        note = str_param(request.data.get("note") or request.data.get("reason"), "note", 300)
        pv = services.withdraw_preset_version(preset.id, int(version), request.user, note=note)
        audit(request, "withdraw_preset_version", "quote_preset", preset.id, f"撤回团队模板 {preset.name} V{pv.version}")
        return Response(self._serialize(self.get_queryset().get(pk=preset.pk), include_versions=True))

    @action(detail=True, methods=["post"], url_path="apply")
    def apply(self, request, pk=None):
        """应用模板创建全新报价（按用户隔离幂等、复用 version 行锁校验、原子累加 usage_count）。"""
        preset = self.get_object()
        payload = {k: v for k, v in request.data.items() if k in ("version", "legal_entity", "recipient", "recipient_contact", "project", "title", "copy_prices")}
        payload["preset_id"] = preset.id

        def _build():
            from apps.common.idempotency import request_id_of

            q = services.apply_preset(preset.id, payload, request.user, request_id=request_id_of(request) or "")
            audit(request, "apply_preset", "quote", q.id, f"应用模板「{preset.name}」创建报价 {q.code}")
            return _json_safe(QuoteSerializer(q).data)

        return _idempotent(request, f"quote-preset-apply:{preset.id}", payload, _build, user_scoped=True)


# R02-01：InquirySerializer / InquiryViewSet 已移除（询价登记废止）。
# 历史 Inquiry 表与迁移保留只读兼容；services.inquiry_status_for / sync_inquiry_status 保留仅用于
# 历史已关联询价的报价在状态变更时的遗留状态维护（见 services.py 注释）。
