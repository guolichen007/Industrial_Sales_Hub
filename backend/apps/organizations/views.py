from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.service import audit
from apps.common.params import int_param, str_param
from apps.common.renderers import BINARY_RENDERERS
from apps.common.roles import HasCap, can

from .models import Account, AccountCategory, BusinessOption, Contact, LegalEntity, LegalEntityChangeRequest, ensure_business_option, normalize_name
from . import services as org_services


class LegalEntitySerializer(serializers.ModelSerializer):
    signoff = serializers.SerializerMethodField()
    signoff_status = serializers.SerializerMethodField()
    template_version = serializers.SerializerMethodField()
    contract_template_version = serializers.SerializerMethodField()
    contract_template_signed = serializers.SerializerMethodField()
    contract_signoff = serializers.SerializerMethodField()
    contract_signoff_status = serializers.SerializerMethodField()
    has_logo = serializers.SerializerMethodField()
    has_stamp = serializers.SerializerMethodField()

    class Meta:
        model = LegalEntity
        exclude = ["template_verified"]
        read_only_fields = ["code", "logo_key", "logo_sha256", "stamp_key", "stamp_sha256"]

    def get_template_version(self, obj):
        from apps.quotations.pdf import TEMPLATE_VERSION

        return TEMPLATE_VERSION

    def get_contract_template_version(self, obj):
        from apps.contracts.models import ContractRevision

        return ContractRevision.TEMPLATE_VERSION

    def get_signoff(self, obj):
        so = obj.current_signoff()
        if not so:
            return None
        return {"id": so.id, "template_key": so.template_key, "template_version": so.template_version, "signed_by": so.signed_by.name, "signed_at": so.signed_at, "note": so.note}

    def get_signoff_status(self, obj):
        return obj.quote_signoff_status()

    def get_contract_template_signed(self, obj):
        return obj.current_contract_signoff() is not None

    def get_contract_signoff(self, obj):
        so = obj.current_contract_signoff()
        if not so:
            return None
        return {"id": so.id, "template_key": so.template_key, "template_version": so.template_version, "signed_by": so.signed_by.name, "signed_at": so.signed_at, "note": so.note}

    def get_contract_signoff_status(self, obj):
        return obj.contract_signoff_status()

    def get_has_logo(self, obj):
        return bool(obj.logo_key)

    def get_has_stamp(self, obj):
        return bool(obj.stamp_key)


class LegalEntityPublicSerializer(serializers.ModelSerializer):
    """无报价/配置权限的角色只看到公司名称与模板标识（用于订单登记、案例署名下拉）。
    R02-02：增加 template_ready 布尔（模板是否已签收），修复 R01 压测中财务列表无 signoff 字段的交互缺口——
    不暴露签收人/时间等管理字段，也不暴露私有 storage key。"""

    template_ready = serializers.SerializerMethodField()
    contract_template_signed = serializers.SerializerMethodField()
    has_logo = serializers.SerializerMethodField()
    has_stamp = serializers.SerializerMethodField()
    template_version = serializers.SerializerMethodField()

    class Meta:
        model = LegalEntity
        fields = [
            "id", "code", "name", "short_name", "name_en", "template_key", "active",
            "template_ready", "contract_template_signed", "has_logo", "has_stamp", "template_version",
        ]

    def get_contract_template_signed(self, obj):
        return obj.current_contract_signoff() is not None

    def get_template_ready(self, obj):
        return obj.current_signoff() is not None

    def get_has_logo(self, obj):
        return bool(obj.logo_key)

    def get_has_stamp(self, obj):
        return bool(obj.stamp_key)

    def get_template_version(self, obj):
        from apps.quotations.pdf import TEMPLATE_VERSION

        return TEMPLATE_VERSION


class BusinessOptionSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source="get_kind_display", read_only=True)

    class Meta:
        model = BusinessOption
        fields = ["id", "kind", "kind_label", "name", "meta", "sort", "active", "created_at"]
        read_only_fields = ["created_at"]

    def validate_kind(self, v):
        if v not in dict(BusinessOption.KINDS):
            raise serializers.ValidationError("未知字典类型")
        return v

    def validate_meta(self, v):
        if v in (None, ""):
            return {}
        if not isinstance(v, dict):
            raise serializers.ValidationError("meta 应为对象")
        return {str(k)[:40]: str(val).strip()[:160] for k, val in v.items() if isinstance(k, str) and val not in (None, "")}

    def validate(self, data):
        # 唯一约束兜底前显式校验（normalize_name 去后缀/空白，与主数据重复检查同口径）
        kind = data.get("kind", getattr(self.instance, "kind", None))
        name = data.get("name")
        if name is not None and kind is not None:
            qs = BusinessOption.objects.filter(kind=kind, normalized_name=normalize_name(name))
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({"name": "同名字典项已存在"})
        return data


class BusinessOptionViewSet(viewsets.ModelViewSet):
    """R02-04/07 + R12.1/R13 统一业务字典：业务角色可读；维护与受控删除按权限下发控制。"""

    serializer_class = BusinessOptionSerializer
    permission_classes = [HasCap.of("dictionary.write", read_cap="dictionary.read")]
    http_method_names = ["get", "post", "patch", "delete"]

    def destroy(self, request, *a, **kw):
        if not can(request.user, "dictionary.delete"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("当前账号没有删除字典项的权限")
        from apps.contracts.models import ContractLine, OrderSupplyLine
        from apps.performances.models import PerformanceItem
        from apps.products.models import Product
        from apps.quotations.models import QuoteLine

        with transaction.atomic():
            obj = BusinessOption.objects.select_for_update().get(pk=self.get_object().pk)
            oid, kind_lbl, name = obj.id, obj.get_kind_display(), obj.name
            Product.objects.filter(supply_type=obj).update(supply_type=None)
            QuoteLine.objects.filter(supply_option=obj).update(supply_option=None)
            ContractLine.objects.filter(supply_option=obj).update(supply_option=None)
            OrderSupplyLine.objects.filter(supply_option=obj).update(supply_option=None)
            PerformanceItem.objects.filter(supply_option=obj).update(supply_option=None)
            obj.delete()
            audit(request, "delete", "business_option", oid, f"删除字典项 {kind_lbl}：{name}")
        return Response(status=204)

    def get_queryset(self):
        qs = BusinessOption.objects.all()
        if (k := self.request.query_params.get("kind")) in dict(BusinessOption.KINDS):
            qs = qs.filter(kind=k)
        return qs

    @action(detail=False, methods=["get"], url_path="kinds")
    def kinds(self, request):
        return Response([{"kind": k, "label": lbl} for k, lbl in BusinessOption.KINDS])

    def perform_create(self, s):
        o = s.save()
        audit(self.request, "create", "business_option", o.id, f"新增字典项 {o.get_kind_display()}：{o.name}")

    def perform_update(self, s):
        o = s.save()
        audit(self.request, "update", "business_option", o.id, f"修改字典项 {o.get_kind_display()}：{o.name}", {"fields": sorted(s.validated_data)})


class LegalEntityViewSet(viewsets.ModelViewSet):
    queryset = LegalEntity.objects.all()

    def get_serializer_class(self):
        return LegalEntitySerializer if can(self.request.user, "legal_entity.write") else LegalEntityPublicSerializer
    permission_classes = [HasCap.of("legal_entity.write", read_cap="*")]
    http_method_names = ["get", "post", "patch"]

    def partial_update(self, request, *args, **kwargs):
        """R03.2-QA-FIX：彻底封闭 LegalEntity.code 修改入口；禁止绕过变更申请直接修改签收受保护字段。"""
        from apps.common.errors import BusinessError

        if "code" in request.data:
            raise BusinessError("公司主体代码（code）创建后不可修改。", code="code_immutable", http_status=400)
        touched = set(request.data.keys()) & org_services.DIRECT_SIGN_PROTECTED_FIELDS
        if touched:
            raise BusinessError(
                "公司正式模板与主体配置变更须通过变更申请（change-requests）预览并经部门负责人审批生效，不允许直接修改。",
                code="change_request_required",
                http_status=409,
            )
        return super().partial_update(request, *args, **kwargs)

    def perform_update(self, s):
        e = s.save()
        audit(self.request, "update", "legal_entity", e.id, f"修改出具主体 {e.short_name}")

    @action(detail=True, methods=["get", "post"], url_path="change-requests")
    def change_requests(self, request, pk=None):
        """R03.2：获取某公司主体的配置变更申请列表（按对象权限隔离），或发起新的候选变更草稿。"""
        entity = self.get_object()
        if request.method == "GET":
            if not (can(request.user, "template.propose") or can(request.user, "template.publish")):
                from rest_framework.exceptions import PermissionDenied

                raise PermissionDenied()
            qs = LegalEntityChangeRequest.objects.filter(legal_entity=entity).select_related(
                "legal_entity", "created_by", "submitted_by", "reviewed_by", "previewed_by", "preview_source_revision__quote"
            )
            if not can(request.user, "template.publish"):
                qs = qs.filter(Q(created_by=request.user) | Q(submitted_by=request.user))
            return Response([_serialize_change_request(x, request.user) for x in qs[:100]])
        updates = request.data.get("payload") if isinstance(request.data.get("payload"), dict) else None
        change_note = str_param(request.data.get("change_note"), "change_note", 300)
        cr = org_services.create_change_request(entity.id, request.user, initial_updates=updates, change_note=change_note)
        audit(request, "create_change_request", "legal_entity_change_request", cr.id, f"发起 {entity.short_name} 配置变更申请 V{cr.version}")
        return Response(_serialize_change_request(cr, request.user), status=201)

    @action(detail=True, methods=["post"], url_path="signoff-preview", renderer_classes=BINARY_RENDERERS)
    def signoff_preview(self, request, pk=None):
        """R03.2-FINAL-CLOSURE：生成当前正式配置报价模板签收核对样张 PDF（带非正式样张水印）。"""
        from django.http import HttpResponse
        from .models import TemplateSignoffPreview

        e = self.get_object()
        pdf_bytes, rec = org_services.preview_direct_signoff_pdf(e, TemplateSignoffPreview.QUOTE, request.user)
        audit(request, "signoff_preview", "legal_entity", e.id, f"预览报价模板签收样张 {e.short_name} · {rec.template_key}/{rec.template_version}", {"pdf_sha256": rec.preview_pdf_sha256})
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="signoff-{e.code}-{rec.template_version}-preview.pdf"'
        resp["X-Preview-Pdf-Sha256"] = rec.preview_pdf_sha256
        resp["X-Config-Sha256"] = rec.config_sha256
        return resp

    @action(detail=True, methods=["post"], url_path="signoff-preview-confirm")
    def signoff_preview_confirm(self, request, pk=None):
        """R03.2-FINAL-CLOSURE：负责人核对当前报价模板签收样张后显式确认。"""
        from .models import TemplateSignoffPreview

        e = self.get_object()
        pdf_sha = str_param(request.data.get("preview_pdf_sha256"), "preview_pdf_sha256", 64)
        rec = org_services.confirm_direct_signoff_preview(e, TemplateSignoffPreview.QUOTE, request.user, preview_pdf_sha256=pdf_sha)
        audit(request, "signoff_preview_confirm", "legal_entity", e.id, f"确认已核对报价模板签收样张 {e.short_name} · {rec.template_version}", {"pdf_sha256": rec.preview_pdf_sha256})
        return Response({
            "confirmed": True,
            "template_version": rec.template_version,
            "config_sha256": rec.config_sha256,
            "preview_pdf_sha256": rec.preview_pdf_sha256,
            "confirmed_at": rec.confirmed_at,
        })

    @action(detail=True, methods=["post"])
    def signoff(self, request, pk=None):
        """负责人签收当前模板版本 + 当前主体关键配置。仅 LEADER；必须先完成当前版本与配置的样张预览确认并填写签收说明。"""
        from apps.common.errors import BusinessError
        from apps.quotations.pdf import TEMPLATE_VERSION

        from .models import TemplateSignoff, TemplateSignoffPreview

        if not can(request.user, "template.signoff"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可签收报价模板")
        e = LegalEntity.objects.select_for_update().get(pk=self.get_object().pk)
        note = str_param(request.data.get("note"), "note", 300, required=True)
        if len(note.strip()) < 6:
            raise BusinessError("请写明签收依据（例如：已核对公司抬头、Logo、税率金额、商务条款与分页效果）", code="note_required")
        if e.current_signoff(TEMPLATE_VERSION):
            raise BusinessError("当前模板版本与配置已签收", code="already_signed")
        pdf_sha = str_param(request.data.get("preview_pdf_sha256"), "preview_pdf_sha256", 64) or ""
        checked_items = org_services.validate_signoff_checklist(request.data.get("checklist"), TemplateSignoffPreview.QUOTE)
        prev_rec = org_services.assert_direct_signoff_preview_confirmed(e, TemplateSignoffPreview.QUOTE, request.user, preview_pdf_sha256=pdf_sha)
        cfg = {k: getattr(e, k) for k in e.SIGNOFF_FIELDS}
        cfg["_checklist"] = checked_items
        cfg["_preview_confirmation"] = {
            "preview_pdf_sha256": prev_rec.preview_pdf_sha256,
            "template_version": TEMPLATE_VERSION,
            "confirmed_by": request.user.name,
            "confirmed_at": prev_rec.confirmed_at.isoformat() if prev_rec.confirmed_at else "",
        }
        so = TemplateSignoff.objects.create(
            entity=e, template_key=e.template_key, template_version=TEMPLATE_VERSION,
            config_sha256=e.signoff_config_sha256(), config=cfg, note=note, signed_by=request.user,
        )
        audit(request, "signoff", "legal_entity", e.id, f"签收报价模板 {e.short_name} · {e.template_key}/{TEMPLATE_VERSION}", {"signoff_id": so.id, "note": note, "preview_pdf_sha256": prev_rec.preview_pdf_sha256})
        return Response(LegalEntitySerializer(e, context={"request": request}).data, status=201)

    @action(detail=True, methods=["post"], url_path="signoff/revoke")
    def revoke_signoff(self, request, pk=None):
        from django.utils import timezone

        from apps.common.errors import BusinessError

        if not can(request.user, "template.signoff"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可撤销签收")
        e = self.get_object()
        e = LegalEntity.objects.select_for_update().get(pk=e.pk)
        so = e.current_signoff()
        if not so:
            raise BusinessError("当前没有有效签收", code="not_signed")
        so.revoked_by, so.revoked_at, so.revoke_reason = request.user, timezone.now(), str_param(request.data.get("reason"), "reason", 300) or ""
        so.save()
        # R03.2-FINAL-CLOSURE：撤销签收后，将该主体已有待审批变更申请标记 STALE，禁止旧申请审批后静默复活授权
        staled = LegalEntityChangeRequest.objects.select_for_update().filter(
            legal_entity=e, status=LegalEntityChangeRequest.PENDING
        ).update(status=LegalEntityChangeRequest.STALE)
        audit(request, "signoff_revoke", "legal_entity", e.id, f"撤销报价模板签收 {e.short_name}", {"signoff_id": so.id, "staled_change_requests": staled})
        return Response(LegalEntitySerializer(e, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="contract-signoff-preview", renderer_classes=BINARY_RENDERERS)
    def contract_signoff_preview(self, request, pk=None):
        """R03.2-FINAL-CLOSURE：生成当前正式配置合同模板签收核对样张 PDF（带草稿水印）。"""
        from django.http import HttpResponse
        from .models import TemplateSignoffPreview

        e = self.get_object()
        pdf_bytes, rec = org_services.preview_direct_signoff_pdf(e, TemplateSignoffPreview.CONTRACT, request.user)
        audit(request, "contract_signoff_preview", "legal_entity", e.id, f"预览合同模板签收样张 {e.short_name} · CONTRACT/{rec.template_version}", {"pdf_sha256": rec.preview_pdf_sha256})
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="contract-signoff-{e.code}-{rec.template_version}-preview.pdf"'
        resp["X-Preview-Pdf-Sha256"] = rec.preview_pdf_sha256
        resp["X-Config-Sha256"] = rec.config_sha256
        return resp

    @action(detail=True, methods=["post"], url_path="contract-signoff-preview-confirm")
    def contract_signoff_preview_confirm(self, request, pk=None):
        """R03.2-FINAL-CLOSURE：负责人核对当前合同模板签收样张后显式确认。"""
        from .models import TemplateSignoffPreview

        e = self.get_object()
        pdf_sha = str_param(request.data.get("preview_pdf_sha256"), "preview_pdf_sha256", 64)
        rec = org_services.confirm_direct_signoff_preview(e, TemplateSignoffPreview.CONTRACT, request.user, preview_pdf_sha256=pdf_sha)
        audit(request, "contract_signoff_preview_confirm", "legal_entity", e.id, f"确认已核对合同模板签收样张 {e.short_name} · {rec.template_version}", {"pdf_sha256": rec.preview_pdf_sha256})
        return Response({
            "confirmed": True,
            "template_version": rec.template_version,
            "config_sha256": rec.config_sha256,
            "preview_pdf_sha256": rec.preview_pdf_sha256,
            "confirmed_at": rec.confirmed_at,
        })

    @action(detail=True, methods=["post"], url_path="signoff-contract")
    def signoff_contract(self, request, pk=None):
        """R02-09 / R03.1 / R03.2-FINAL：负责人批准合同模板（必须先完成当前版本与合同主体配置的样张预览确认）。"""
        from apps.common.errors import BusinessError
        from apps.contracts.models import ContractRevision

        from .models import TemplateSignoff, TemplateSignoffPreview

        if not can(request.user, "template.signoff"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可批准合同模板")
        e = LegalEntity.objects.select_for_update().get(pk=self.get_object().pk)
        note = str_param(request.data.get("note"), "note", 300, required=True)
        if len(note.strip()) < 6:
            raise BusinessError("请写明批准依据（例如：已核对合同主体信息、交货付款条款、违约责任与签署栏）", code="note_required")
        if e.current_contract_signoff(ContractRevision.TEMPLATE_VERSION):
            raise BusinessError("当前合同模板版本与主体配置已批准", code="already_signed")
        pdf_sha = str_param(request.data.get("preview_pdf_sha256"), "preview_pdf_sha256", 64) or ""
        checked_items = org_services.validate_signoff_checklist(request.data.get("checklist"), TemplateSignoffPreview.CONTRACT)
        prev_rec = org_services.assert_direct_signoff_preview_confirmed(e, TemplateSignoffPreview.CONTRACT, request.user, preview_pdf_sha256=pdf_sha)
        cfg = {k: getattr(e, k) for k in e.CONTRACT_SIGNOFF_FIELDS}
        cfg["_checklist"] = checked_items
        cfg["_preview_confirmation"] = {
            "preview_pdf_sha256": prev_rec.preview_pdf_sha256,
            "template_version": ContractRevision.TEMPLATE_VERSION,
            "confirmed_by": request.user.name,
            "confirmed_at": prev_rec.confirmed_at.isoformat() if prev_rec.confirmed_at else "",
        }
        so = TemplateSignoff.objects.create(
            entity=e, template_key="CONTRACT", template_version=ContractRevision.TEMPLATE_VERSION,
            config_sha256=e.contract_signoff_config_sha256(), config=cfg,
            note=note, signed_by=request.user,
        )
        audit(request, "signoff_contract", "legal_entity", e.id, f"批准合同模板 {e.short_name} · CONTRACT/{ContractRevision.TEMPLATE_VERSION}", {"signoff_id": so.id, "preview_pdf_sha256": prev_rec.preview_pdf_sha256})
        return Response(LegalEntitySerializer(e, context={"request": request}).data, status=201)

    @action(detail=True, methods=["post"], url_path="signoff-contract/revoke")
    def revoke_contract_signoff(self, request, pk=None):
        from django.utils import timezone

        from apps.common.errors import BusinessError

        if not can(request.user, "template.signoff"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可撤销合同模板批准")
        e = LegalEntity.objects.select_for_update().get(pk=self.get_object().pk)
        so = e.current_contract_signoff()
        if not so:
            raise BusinessError("当前没有有效的合同模板批准", code="not_signed")
        so.revoked_by, so.revoked_at, so.revoke_reason = request.user, timezone.now(), str_param(request.data.get("reason"), "reason", 300) or ""
        so.save()
        staled = LegalEntityChangeRequest.objects.select_for_update().filter(
            legal_entity=e, status=LegalEntityChangeRequest.PENDING
        ).update(status=LegalEntityChangeRequest.STALE)
        audit(request, "signoff_contract_revoke", "legal_entity", e.id, f"撤销合同模板批准 {e.short_name}", {"signoff_id": so.id, "staled_change_requests": staled})
        return Response(LegalEntitySerializer(e, context={"request": request}).data)

    @action(detail=True, methods=["get"], url_path="signoffs")
    def signoffs(self, request, pk=None):
        if not can(request.user, "legal_entity.write"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied()
        e = self.get_object()
        return Response([{"id": x.id, "template_key": x.template_key, "template_version": x.template_version, "note": x.note, "signed_by": x.signed_by.name, "signed_at": x.signed_at,
                          "revoked_at": x.revoked_at, "revoke_reason": x.revoke_reason, "config": x.config} for x in e.signoffs.select_related("signed_by")])

    @action(detail=True, methods=["post"], url_path="logo")
    def logo(self, request, pk=None):
        """R03.2：禁止直接覆盖正式 Logo；须通过变更申请上传候选 Logo 并经负责人预览审批生效。"""
        from apps.common.errors import BusinessError

        raise BusinessError(
            "公司正式 Logo 须通过变更申请（POST /api/legal-entity-change-requests/{id}/logo/）上传候选文件并经部门负责人预览审批生效。",
            code="change_request_required",
            http_status=409,
        )

    @action(detail=True, methods=["get"], url_path="logo/image", renderer_classes=BINARY_RENDERERS)
    def logo_image(self, request, pk=None):
        from django.http import HttpResponse

        from apps.common.pdfkit import read_private

        e = self.get_object()
        if not e.logo_key or not (can(request.user, "legal_entity.write") or can(request.user, "quote.access")):
            from rest_framework.exceptions import NotFound

            raise NotFound()
        return HttpResponse(read_private(e.logo_key), content_type="image/png")

    @action(detail=True, methods=["post"], url_path="stamp")
    def stamp(self, request, pk=None):
        """R13.1：上传或移除公司正式报价/合同电子印章（推荐透明底 PNG；自动重编码保留透明通道，正式非试用 PDF 自动加盖）。"""
        import io
        from PIL import Image, UnidentifiedImageError
        from apps.common.errors import BusinessError
        from apps.common.pdfkit import sha256_bytes, store_private

        e = self.get_object()
        if str(request.data.get("clear") or "").lower() in ("1", "true", "yes"):
            e.stamp_key = ""
            e.stamp_sha256 = ""
            e.save(update_fields=["stamp_key", "stamp_sha256"])
            audit(request, "delete_stamp", "legal_entity", e.id, f"移除 {e.short_name} 正式印章")
            return Response(LegalEntitySerializer(e).data)

        f = request.FILES.get("file")
        if not f:
            raise BusinessError("请选择印章图片（推荐透明底 PNG，≤2MB）", code="no_file", http_status=400)
        if f.size > 2 * 1024 * 1024:
            raise BusinessError("印章图片不能超过 2MB", code="too_large", http_status=400)
        raw = f.read()
        try:
            im = Image.open(io.BytesIO(raw))
            im.verify()
            im = Image.open(io.BytesIO(raw)).convert("RGBA")
        except (UnidentifiedImageError, OSError, ValueError):
            raise BusinessError("无法识别图片文件，请上传 PNG / JPG / WebP 格式印章", code="bad_image", http_status=400)
        if im.width > 1200 or im.height > 1200:
            im.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        key = store_private("stamps", png_bytes, ".png")
        sha = sha256_bytes(png_bytes)
        e.stamp_key = key
        e.stamp_sha256 = sha
        e.save(update_fields=["stamp_key", "stamp_sha256"])
        audit(request, "upload_stamp", "legal_entity", e.id, f"更新 {e.short_name} 正式印章", {"sha256": sha})
        return Response(LegalEntitySerializer(e).data)

    @action(detail=True, methods=["get"], url_path="stamp/image", renderer_classes=BINARY_RENDERERS)
    def stamp_image(self, request, pk=None):
        from django.http import HttpResponse
        from apps.common.pdfkit import read_private

        e = self.get_object()
        if not e.stamp_key or not (can(request.user, "legal_entity.write") or can(request.user, "quote.access")):
            from rest_framework.exceptions import NotFound

            raise NotFound()
        return HttpResponse(read_private(e.stamp_key), content_type="image/png")


class ContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contact
        fields = ["id", "account", "name", "department", "position", "mobile", "phone", "email", "remark"]


class AccountCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = AccountCategory
        fields = ["id", "name", "sort", "active"]


class AccountCategoryViewSet(viewsets.ModelViewSet):
    """客户类别字典：业务角色可读，负责人/商务维护（RC2，原型“可编辑客户分类”）。"""

    queryset = AccountCategory.objects.all()
    serializer_class = AccountCategorySerializer
    permission_classes = [HasCap.of("account.category", read_cap="account.read")]
    http_method_names = ["get", "post", "patch"]

    def perform_create(self, s):
        o = s.save()
        audit(self.request, "create", "account_category", o.id, f"新增客户类别 {o.name}")

    def perform_update(self, s):
        o = s.save()
        audit(self.request, "update", "account_category", o.id, f"修改客户类别 {o.name}")


class AccountSerializer(serializers.ModelSerializer):
    contacts = ContactSerializer(many=True, read_only=True)
    project_count = serializers.IntegerField(read_only=True)
    categories = serializers.PrimaryKeyRelatedField(many=True, queryset=AccountCategory.objects.filter(active=True), required=False)
    category_names = serializers.SerializerMethodField()

    class Meta:
        model = Account
        fields = ["id", "name", "kinds", "categories", "category_names", "industry", "region", "address", "remark", "active", "contacts", "project_count", "created_at"]

    def get_category_names(self, obj):
        return [c.name for c in obj.categories.all()]

    def validate_kinds(self, v):
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise serializers.ValidationError("业务身份应为文字列表")
        return list(dict.fromkeys(x.strip() for x in v))[:8]


class AccountViewSet(viewsets.ModelViewSet):
    serializer_class = AccountSerializer
    permission_classes = [HasCap.of("account.write", read_cap="account.read")]

    def get_queryset(self):
        from apps.projects.scope import visible_projects

        vis = visible_projects(self.request.user)
        qs = Account.objects.prefetch_related("contacts").annotate(project_count=Count("project_parties__project", filter=Q(project_parties__project__in=vis), distinct=True))
        if self.action != "list":
            return qs  # 列表筛选参数（q/kind/category…）只作用于列表；详情与子资源（如 projects?q=）不受影响
        p = self.request.query_params
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(name__icontains=q) | Q(contacts__name__icontains=q) | Q(region__icontains=q)).distinct()
        if k := p.get("kind"):
            # JSON 包含查询在 SQLite/PG 间行为不同，这里用文本匹配保证兼容
            qs = qs.filter(kinds__icontains=k)
        if p.get("active") in ("0", "1"):
            qs = qs.filter(active=p["active"] == "1")
        if (cat := int_param(p.get("category"), "category")) is not None:
            qs = qs.filter(categories=cat)
        return qs.prefetch_related("categories")

    @action(detail=False, methods=["get"], url_path="options")
    def options(self, request):
        """R02-02：客户搜索（报价内选择/新增）。权限过滤（account.read）先于搜索。"""
        from apps.common.options import option_page

        qs = self.get_queryset()
        return Response(option_page(request, qs, ["name", "region"], ["name"], lambda a: {"id": a.id, "name": a.name}))

    def destroy(self, request, *a, **kw):
        if not can(request.user, "account.delete"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("当前账号没有删除客户的权限")
        from django.db.models.deletion import ProtectedError

        obj = self.get_object()
        aid, name = obj.id, obj.name
        try:
            obj.delete()
        except ProtectedError:
            raise BusinessError("该客户已被报价、合同或项目引用，请先删除或解除相关单据后再删除。", code="protected")
        audit(request, "delete", "account", aid, f"删除客户 {name}")
        return Response(status=204)

    def perform_create(self, s):
        a = s.save(created_by=self.request.user)
        ensure_business_option("INDUSTRY", a.industry)
        ensure_business_option("REGION", a.region)
        audit(self.request, "create", "account", a.id, f"新建客户 {a.name}")

    def perform_update(self, s):
        a = s.save()
        ensure_business_option("INDUSTRY", a.industry)
        ensure_business_option("REGION", a.region)
        audit(self.request, "update", "account", a.id, f"修改客户 {a.name}")

    @action(detail=False, methods=["get"], url_path="check-duplicate")
    def check_duplicate(self, request):
        name = str_param(request.query_params.get("name", ""), "name", 150)
        exclude = int_param(request.query_params.get("exclude"), "exclude")
        n = normalize_name(name)
        if len(n) < 2:
            return Response([])
        qs = Account.objects.filter(Q(normalized_name=n) | Q(normalized_name__contains=n) if len(n) >= 4 else Q(normalized_name=n))
        if exclude:
            qs = qs.exclude(pk=exclude)
        return Response([{"id": a.id, "name": a.name} for a in qs[:5]])

    @action(detail=True, methods=["get"])
    def projects(self, request, pk=None):
        from apps.projects.scope import visible_projects

        acc = self.get_object()
        qs = visible_projects(request.user).filter(parties__account=acc).distinct().select_related("sales_owner")
        p = request.query_params
        if v := p.get("presale_phase"):
            qs = qs.filter(presale_phase=str_param(v, "presale_phase", 20))
        if v := p.get("execution_phase"):
            qs = qs.filter(execution_phase=str_param(v, "execution_phase", 20))
        if v := p.get("role"):
            qs = qs.filter(parties__account=acc, parties__party_role=str_param(v, "role", 20))
        if v := p.get("q"):
            v = str_param(v, "q", 100)
            qs = qs.filter(Q(name__icontains=v) | Q(code__icontains=v))
        return Response([
            {"id": x.id, "code": x.code, "name": x.name, "presale_phase": x.presale_phase, "execution_phase": x.execution_phase,
             "sales_owner_name": x.sales_owner.name if x.sales_owner else "", "updated_at": x.updated_at,
             "roles": sorted({y.party_role for y in x.parties.all() if y.account_id == acc.id})}
            for x in qs.prefetch_related("parties").order_by("-updated_at")
        ])


class ContactViewSet(viewsets.ModelViewSet):
    queryset = Contact.objects.select_related("account")
    serializer_class = ContactSerializer
    permission_classes = [HasCap.of("account.write", read_cap="account.read")]

    def get_queryset(self):
        qs = super().get_queryset()
        if (a := int_param(self.request.query_params.get("account"), "account")) is not None:
            qs = qs.filter(account_id=a)
        return qs

    @action(detail=False, methods=["get"], url_path="options")
    def options(self, request):
        """R02-02：联系人搜索（报价内选择）。归属过滤先于搜索：account 参数缺失时返回空。"""
        from apps.common.options import option_page

        qs = super().get_queryset()
        if (v := int_param(request.query_params.get("account"), "account")) is not None:
            qs = qs.filter(account_id=v)
        else:
            qs = qs.none()
        return Response(option_page(request, qs, ["name", "position", "department"], ["name"], lambda c: {"id": c.id, "name": c.name, "position": c.position, "account": c.account_id}))

    def perform_create(self, s):
        c = s.save()
        audit(self.request, "create", "contact", c.id, f"新增联系人 {c.name}（{c.account.name}）")

    def perform_update(self, s):
        before = {k: getattr(s.instance, k) for k in s.validated_data}
        c = s.save()
        changed = sorted(k for k in before if before[k] != getattr(c, k))
        audit(self.request, "update", "contact", c.id, f"修改联系人 {c.name}（{c.account.name}）：{'、'.join(changed) or '无变化'}", {"fields": changed, "account_id": c.account_id})

    def destroy(self, request, *a, **kw):
        if not can(request.user, "account.delete"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可删除联系人")
        obj = self.get_object()
        audit(request, "delete", "contact", obj.id, f"删除联系人 {obj.name}")
        return super().destroy(request, *a, **kw)


# ============================================================ R03.2 公司配置变更申请与统一模板审批中心
def _serialize_change_request(cr: LegalEntityChangeRequest, user) -> dict:
    payload_public = {k: v for k, v in (cr.payload or {}).items() if k != "logo_key"}
    payload_public["has_logo"] = bool((cr.payload or {}).get("logo_key"))
    diffs = org_services.compute_entity_diff(cr.legal_entity, cr.payload or {})
    preview_generated = bool(cr.preview_pdf_sha256 and cr.preview_payload_sha256 == cr.payload_sha256)
    preview_valid = bool(preview_generated and cr.previewed_by_id == user.id and cr.previewed_at is not None)
    affects_contract = any(d["affects_contract"] for d in diffs)
    contract_preview_generated = bool(cr.contract_preview_pdf_sha256 and cr.contract_preview_payload_sha256 == cr.payload_sha256)
    contract_preview_valid = bool(contract_preview_generated and cr.contract_previewed_by_id == user.id and cr.contract_previewed_at is not None)
    return {
        "id": cr.id,
        "legal_entity": cr.legal_entity_id,
        "legal_entity_name": cr.legal_entity.short_name,
        "version": cr.version,
        "status": cr.status,
        "status_label": cr.get_status_display(),
        "change_note": cr.change_note,
        "payload": payload_public,
        "diffs": diffs,
        "payload_sha256": cr.payload_sha256,
        "base_quote_config_sha256": cr.base_quote_config_sha256,
        "base_contract_config_sha256": cr.base_contract_config_sha256,
        "created_by": cr.created_by_id,
        "created_by_name": cr.created_by.name if cr.created_by else "",
        "submitted_by_name": cr.submitted_by.name if cr.submitted_by else "",
        "submitted_at": cr.submitted_at,
        "reviewed_by_name": cr.reviewed_by.name if cr.reviewed_by else "",
        "reviewed_at": cr.reviewed_at,
        "review_note": cr.review_note,
        "preview_payload_sha256": cr.preview_payload_sha256,
        "preview_pdf_sha256": cr.preview_pdf_sha256,
        "preview_source_revision": cr.preview_source_revision_id,
        "preview_source_code": cr.preview_source_revision.code if cr.preview_source_revision_id else "",
        "previewed_by": cr.previewed_by_id,
        "previewed_by_name": cr.previewed_by.name if cr.previewed_by else "",
        "previewed_at": cr.previewed_at,
        "preview_generated_for_current": preview_generated,
        "preview_valid_for_me": preview_valid,
        "affects_contract": affects_contract,
        "contract_preview_payload_sha256": cr.contract_preview_payload_sha256,
        "contract_preview_pdf_sha256": cr.contract_preview_pdf_sha256,
        "contract_previewed_by": cr.contract_previewed_by_id,
        "contract_previewed_by_name": cr.contract_previewed_by.name if cr.contract_previewed_by else "",
        "contract_previewed_at": cr.contract_previewed_at,
        "contract_preview_generated_for_current": contract_preview_generated,
        "contract_preview_valid_for_me": contract_preview_valid,
        "approved_quote_signoff": cr.approved_quote_signoff_id,
        "approved_contract_signoff": cr.approved_contract_signoff_id,
        "created_at": cr.created_at,
        "updated_at": cr.updated_at,
    }


class LegalEntityChangeRequestViewSet(viewsets.GenericViewSet):
    """R03.2：公司正式模板与主体配置变更申请（编辑草稿/上传候选Logo/提交/真实PDF预览/审批/退回/撤回）。"""

    permission_classes = [HasCap.of("template.propose", read_cap="template.propose")]
    http_method_names = ["get", "patch", "post"]

    def get_queryset(self):
        qs = LegalEntityChangeRequest.objects.select_related(
            "legal_entity", "created_by", "submitted_by", "reviewed_by",
            "previewed_by", "contract_previewed_by", "preview_source_revision__quote"
        )
        u = self.request.user
        if not can(u, "template.publish"):
            qs = qs.filter(Q(created_by=u) | Q(submitted_by=u))
        return qs

    def retrieve(self, request, pk=None):
        return Response(_serialize_change_request(self.get_object(), request.user))

    def partial_update(self, request, pk=None):
        cr = self.get_object()
        updates = request.data.get("payload") if isinstance(request.data.get("payload"), dict) else {
            k: v for k, v in request.data.items() if k != "change_note"
        }
        change_note = request.data.get("change_note")
        cr = org_services.update_change_request(cr.id, updates, request.user, change_note=change_note)
        audit(request, "update_change_request", "legal_entity_change_request", cr.id, f"修改 {cr.legal_entity.short_name} 配置变更草稿 V{cr.version}")
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["post"], url_path="logo")
    def upload_logo(self, request, pk=None):
        cr = self.get_object()
        cr = org_services.upload_change_request_logo(cr.id, request.FILES.get("file"), request.user)
        audit(request, "upload_change_request_logo", "legal_entity_change_request", cr.id, f"上传 {cr.legal_entity.short_name} 变更申请 V{cr.version} 候选 Logo")
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["get"], url_path="logo/image", renderer_classes=BINARY_RENDERERS)
    def logo_image(self, request, pk=None):
        from django.http import HttpResponse
        from rest_framework.exceptions import NotFound

        from apps.common.pdfkit import read_private

        cr = self.get_object()
        key = (cr.payload or {}).get("logo_key")
        if not key:
            raise NotFound()
        return HttpResponse(read_private(key), content_type="image/png")

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        cr = self.get_object()
        change_note = str_param(request.data.get("change_note"), "change_note", 300)
        cr = org_services.submit_change_request(cr.id, request.user, change_note=change_note)
        audit(request, "submit_change_request", "legal_entity_change_request", cr.id, f"提交 {cr.legal_entity.short_name} 配置变更申请 V{cr.version} 审核")
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["post"], renderer_classes=BINARY_RENDERERS)
    def preview(self, request, pk=None):
        from django.http import HttpResponse

        cr = self.get_object()
        src_rev_id = int_param(request.data.get("source_revision_id"), "source_revision_id")
        pdf_bytes, cr = org_services.preview_change_request_pdf(cr.id, request.user, source_revision_id=src_rev_id)
        audit(request, "preview_change_request", "legal_entity_change_request", cr.id, f"预览 {cr.legal_entity.short_name} 配置变更 V{cr.version} PDF", {"pdf_sha256": cr.preview_pdf_sha256})
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="change-request-{cr.legal_entity.code}-V{cr.version}-preview.pdf"'
        resp["X-Preview-Payload-Sha256"] = cr.preview_payload_sha256
        resp["X-Preview-Pdf-Sha256"] = cr.preview_pdf_sha256
        return resp

    @action(detail=True, methods=["post"], url_path="preview-confirm")
    def preview_confirm(self, request, pk=None):
        """R03.2-QA-FIX：负责人查看内嵌候选 PDF 后明确确认已核对当前候选版本。"""
        cr = self.get_object()
        pdf_sha = str_param(request.data.get("preview_pdf_sha256"), "preview_pdf_sha256", 64)
        cr = org_services.confirm_change_request_preview(cr.id, request.user, preview_pdf_sha256=pdf_sha)
        audit(request, "confirm_preview_change_request", "legal_entity_change_request", cr.id, f"确认已核对 {cr.legal_entity.short_name} 配置变更 V{cr.version} 候选 PDF", {"pdf_sha256": cr.preview_pdf_sha256})
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["post"], url_path="contract-preview", renderer_classes=BINARY_RENDERERS)
    def contract_preview(self, request, pk=None):
        """R03.2-UAT-FINAL：涉及合同主体字段变更时，渲染候选合同预览 PDF（带水印）。"""
        from django.http import HttpResponse

        cr = self.get_object()
        pdf_bytes, cr = org_services.preview_change_request_contract_pdf(cr.id, request.user)
        audit(request, "preview_contract_change_request", "legal_entity_change_request", cr.id, f"预览 {cr.legal_entity.short_name} 配置变更 V{cr.version} 候选合同 PDF", {"pdf_sha256": cr.contract_preview_pdf_sha256})
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="change-request-{cr.legal_entity.code}-V{cr.version}-contract-preview.pdf"'
        resp["X-Preview-Payload-Sha256"] = cr.contract_preview_payload_sha256
        resp["X-Preview-Pdf-Sha256"] = cr.contract_preview_pdf_sha256
        return resp

    @action(detail=True, methods=["post"], url_path="contract-preview-confirm")
    def contract_preview_confirm(self, request, pk=None):
        """R03.2-UAT-FINAL：负责人核对候选合同预览 PDF 后显式确认。"""
        cr = self.get_object()
        pdf_sha = str_param(request.data.get("preview_pdf_sha256"), "preview_pdf_sha256", 64)
        cr = org_services.confirm_change_request_contract_preview(cr.id, request.user, preview_pdf_sha256=pdf_sha)
        audit(request, "confirm_contract_preview_change_request", "legal_entity_change_request", cr.id, f"确认已核对 {cr.legal_entity.short_name} 配置变更 V{cr.version} 候选合同 PDF", {"pdf_sha256": cr.contract_preview_pdf_sha256})
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        cr = self.get_object()
        review_note = str_param(request.data.get("review_note") or request.data.get("note"), "review_note", 300)
        cr, stale = org_services.approve_legal_entity_change_request(cr.id, request.user, review_note=review_note)
        if stale:
            audit(request, "stale_change_request", "legal_entity_change_request", cr.id, f"{cr.legal_entity.short_name} 配置变更 V{cr.version} 基线冲突，已标记 STALE")
            resp = Response(
                {
                    "code": "stale_base_config",
                    "message": "基础正式配置已被其他变更更新，当前申请已标记为 STALE（过期冲突），请基于最新配置重新发起申请。",
                    "field_errors": {},
                    "request_id": getattr(request, "request_id", ""),
                },
                status=409,
            )
            resp._ish_commit = True
            return resp
        audit(request, "approve_change_request", "legal_entity_change_request", cr.id, f"批准 {cr.legal_entity.short_name} 配置变更 V{cr.version} 并自动更新签收", {"review_note": cr.review_note})
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        cr = self.get_object()
        review_note = str_param(request.data.get("review_note") or request.data.get("note"), "review_note", 300)
        cr = org_services.reject_change_request(cr.id, request.user, review_note=review_note)
        audit(request, "reject_change_request", "legal_entity_change_request", cr.id, f"退回 {cr.legal_entity.short_name} 配置变更 V{cr.version}", {"review_note": cr.review_note})
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))

    @action(detail=True, methods=["post"])
    def withdraw(self, request, pk=None):
        cr = self.get_object()
        note = str_param(request.data.get("note") or request.data.get("reason"), "note", 300)
        cr = org_services.withdraw_change_request(cr.id, request.user, note=note)
        audit(request, "withdraw_change_request", "legal_entity_change_request", cr.id, f"撤回 {cr.legal_entity.short_name} 配置变更 V{cr.version}")
        return Response(_serialize_change_request(self.get_queryset().get(pk=cr.pk), request.user))


class TemplateApprovalInboxView(APIView):
    """R03.2：统一只读模板审批中心（聚合 QuotePresetVersion 与 LegalEntityChangeRequest，无通用写入接口）。"""

    permission_classes = [HasCap.of("template.propose", read_cap="template.propose")]

    def get(self, request):
        from apps.quotations.models import QuotePreset, QuotePresetVersion

        scope = (request.query_params.get("scope") or "pending").strip().lower()
        if scope not in ("pending", "mine", "processed"):
            from apps.common.errors import BusinessError

            raise BusinessError("scope 仅支持 pending / mine / processed。", code="bad_scope", http_status=400)
        user = request.user
        is_pub = can(user, "template.publish")
        rows = []

        # 1) 团队报价模板版本审批项
        pv_qs = QuotePresetVersion.objects.filter(preset__scope=QuotePreset.SHARED).select_related(
            "preset__legal_entity", "preset__published_version", "base_version", "created_by", "submitted_by", "reviewed_by"
        )
        if scope == "pending":
            pv_qs = pv_qs.filter(status=QuotePresetVersion.PENDING)
            if not is_pub:
                pv_qs = pv_qs.filter(Q(submitted_by=user) | Q(created_by=user))
        elif scope == "mine":
            pv_qs = pv_qs.filter(Q(submitted_by=user) | Q(created_by=user))
        else:
            pv_qs = pv_qs.filter(status__in=[QuotePresetVersion.APPROVED, QuotePresetVersion.REJECTED, QuotePresetVersion.WITHDRAWN])
            if not is_pub:
                pv_qs = pv_qs.filter(Q(submitted_by=user) | Q(created_by=user))

        for pv in pv_qs.order_by("-submitted_at", "-created_at")[:150]:
            actions = []
            if pv.status == QuotePresetVersion.PENDING:
                if is_pub:
                    actions.extend(["approve", "reject"])
                if pv.submitted_by_id == user.id or pv.created_by_id == user.id or is_pub:
                    actions.append("withdraw")
            rows.append({
                "id": pv.id,
                "preset_id": pv.preset_id,
                "type": "QUOTE_PRESET_VERSION",
                "type_label": "团队报价模板",
                "name": pv.preset.name,
                "legal_entity": pv.preset.legal_entity_id,
                "legal_entity_name": pv.preset.legal_entity.short_name,
                "submitter": pv.submitted_by.name if pv.submitted_by else (pv.created_by.name if pv.created_by else ""),
                "submitted_at": pv.submitted_at or pv.created_at,
                "status": pv.status,
                "status_label": pv.get_status_display(),
                "base_version": pv.base_version.version if pv.base_version_id else None,
                "candidate_version": pv.version,
                "summary": pv.change_note or f"{pv.preset.get_kind_display()} · {len((pv.payload or {}).get('lines') or [])} 条明细",
                "review_note": pv.review_note,
                "reviewed_by": pv.reviewed_by.name if pv.reviewed_by else "",
                "reviewed_at": pv.reviewed_at,
                "available_actions": actions,
            })

        # 2) 公司正式配置变更申请项
        cr_qs = LegalEntityChangeRequest.objects.select_related(
            "legal_entity", "created_by", "submitted_by", "reviewed_by", "previewed_by"
        )
        if scope == "pending":
            cr_qs = cr_qs.filter(status=LegalEntityChangeRequest.PENDING)
            if not is_pub:
                cr_qs = cr_qs.filter(Q(submitted_by=user) | Q(created_by=user))
        elif scope == "mine":
            cr_qs = cr_qs.filter(Q(submitted_by=user) | Q(created_by=user))
        else:
            cr_qs = cr_qs.filter(status__in=[LegalEntityChangeRequest.APPROVED, LegalEntityChangeRequest.REJECTED, LegalEntityChangeRequest.WITHDRAWN, LegalEntityChangeRequest.STALE])
            if not is_pub:
                cr_qs = cr_qs.filter(Q(submitted_by=user) | Q(created_by=user))

        for cr in cr_qs.order_by("-submitted_at", "-created_at")[:150]:
            diffs = org_services.compute_entity_diff(cr.legal_entity, cr.payload or {})
            actions = []
            if cr.status == LegalEntityChangeRequest.PENDING:
                actions.append("preview")
                if is_pub:
                    actions.extend(["approve", "reject"])
                if cr.submitted_by_id == user.id or cr.created_by_id == user.id or is_pub:
                    actions.append("withdraw")
            diff_labels = "、".join(d["label"] for d in diffs[:4]) + ("等" if len(diffs) > 4 else "")
            rows.append({
                "id": cr.id,
                "type": "LEGAL_ENTITY_CHANGE",
                "type_label": "公司正式配置变更",
                "name": f"{cr.legal_entity.short_name} · 正式模板与主体配置",
                "legal_entity": cr.legal_entity_id,
                "legal_entity_name": cr.legal_entity.short_name,
                "submitter": cr.submitted_by.name if cr.submitted_by else (cr.created_by.name if cr.created_by else ""),
                "submitted_at": cr.submitted_at or cr.created_at,
                "status": cr.status,
                "status_label": cr.get_status_display(),
                "base_version": None,
                "candidate_version": cr.version,
                "summary": cr.change_note or (f"变更字段：{diff_labels}" if diff_labels else "配置核对与签收"),
                "review_note": cr.review_note,
                "reviewed_by": cr.reviewed_by.name if cr.reviewed_by else "",
                "reviewed_at": cr.reviewed_at,
                "preview_valid_for_me": bool(cr.preview_pdf_sha256 and cr.preview_payload_sha256 == cr.payload_sha256 and cr.previewed_by_id == user.id),
                "available_actions": actions,
            })

        rows.sort(key=lambda x: x["submitted_at"] or timezone.now(), reverse=True)
        return Response(rows)
