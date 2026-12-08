from django.db.models import Count, Q
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.service import audit
from apps.common.params import int_param, str_param
from apps.common.roles import HasCap, can

from .models import Account, AccountCategory, BusinessOption, Contact, LegalEntity, normalize_name


class LegalEntitySerializer(serializers.ModelSerializer):
    signoff = serializers.SerializerMethodField()
    signoff_status = serializers.SerializerMethodField()
    template_version = serializers.SerializerMethodField()
    contract_template_version = serializers.SerializerMethodField()
    contract_template_signed = serializers.SerializerMethodField()
    contract_signoff = serializers.SerializerMethodField()
    contract_signoff_status = serializers.SerializerMethodField()

    class Meta:
        model = LegalEntity
        exclude = ["template_verified"]
        read_only_fields = ["logo_key", "logo_sha256"]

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


class LegalEntityPublicSerializer(serializers.ModelSerializer):
    """无报价/配置权限的角色只看到公司名称与模板标识（用于订单登记、案例署名下拉）。
    R02-02：增加 template_ready 布尔（模板是否已签收），修复 R01 压测中财务列表无 signoff 字段的交互缺口——
    不暴露签收人/时间等管理字段。"""

    template_ready = serializers.SerializerMethodField()
    contract_template_signed = serializers.SerializerMethodField()

    class Meta:
        model = LegalEntity
        fields = ["id", "code", "name", "short_name", "template_key", "active", "template_ready", "contract_template_signed"]

    def get_contract_template_signed(self, obj):
        return obj.current_contract_signoff() is not None

    def get_template_ready(self, obj):
        return obj.current_signoff() is not None


class BusinessOptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessOption
        fields = ["id", "kind", "name", "sort", "active", "created_at"]
        read_only_fields = ["created_at"]

    def validate_kind(self, v):
        if v not in dict(BusinessOption.KINDS):
            raise serializers.ValidationError("未知字典类型")
        return v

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
    """R02-04/07 统一业务字典（行业/主机类型/供货产品类型）：业务角色可读；LEADER/ASSISTANT 维护
    （新增/改名/排序/停用）。不提供硬删除——被历史记录引用的选项停用即可，历史快照保持旧名。"""

    serializer_class = BusinessOptionSerializer
    permission_classes = [HasCap.of("dictionary.write", read_cap="dictionary.read")]
    http_method_names = ["get", "post", "patch"]

    def get_queryset(self):
        qs = BusinessOption.objects.all()
        if (k := self.request.query_params.get("kind")) in dict(BusinessOption.KINDS):
            qs = qs.filter(kind=k)
        return qs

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

    def perform_update(self, s):
        before_q = s.instance.signoff_config_sha256()
        before_c = s.instance.contract_signoff_config_sha256()
        e = s.save()
        changed_q = e.signoff_config_sha256() != before_q
        changed_c = e.contract_signoff_config_sha256() != before_c
        notes = []
        if changed_q:
            notes.append("报价模板配置变化：原报价签收失效")
        if changed_c:
            notes.append("合同主体配置变化：原合同批准失效")
        suffix = f"（{'；'.join(notes)}，需负责人重新签收）" if notes else ""
        audit(self.request, "update", "legal_entity", e.id, f"修改出具主体 {e.short_name}{suffix}")

    @action(detail=True, methods=["post"])
    def signoff(self, request, pk=None):
        """负责人签收当前模板版本 + 当前主体关键配置。仅 LEADER；必须填写签收说明（核对了哪些样张/黄金用例）。"""
        from apps.common.errors import BusinessError
        from apps.quotations.pdf import TEMPLATE_VERSION

        from .models import TemplateSignoff

        if not can(request.user, "template.signoff"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可签收报价模板")
        e = LegalEntity.objects.select_for_update().get(pk=self.get_object().pk)
        note = str_param(request.data.get("note"), "note", 300, required=True)
        if len(note.strip()) < 6:
            raise BusinessError("请写明签收依据（例如：已核对公司抬头、Logo、税率金额、商务条款与分页效果）", code="note_required")
        if e.current_signoff(TEMPLATE_VERSION):
            raise BusinessError("当前模板版本与配置已签收", code="already_signed")
        cfg = {k: getattr(e, k) for k in e.SIGNOFF_FIELDS}
        if isinstance(request.data.get("checklist"), (dict, list)):
            cfg["_checklist"] = request.data["checklist"]
        so = TemplateSignoff.objects.create(
            entity=e, template_key=e.template_key, template_version=TEMPLATE_VERSION,
            config_sha256=e.signoff_config_sha256(), config=cfg, note=note, signed_by=request.user,
        )
        audit(request, "signoff", "legal_entity", e.id, f"签收报价模板 {e.short_name} · {e.template_key}/{TEMPLATE_VERSION}", {"signoff_id": so.id, "note": note})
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
        audit(request, "signoff_revoke", "legal_entity", e.id, f"撤销报价模板签收 {e.short_name}", {"signoff_id": so.id})
        return Response(LegalEntitySerializer(e, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="signoff-contract")
    def signoff_contract(self, request, pk=None):
        """R02-09 / R03.1：负责人批准合同模板（独立于报价签收，按合同版本 + 合同主体配置哈希校验；旧版本/旧配置签收不阻止重新批准）。"""
        from apps.common.errors import BusinessError
        from apps.contracts.models import ContractRevision

        from .models import TemplateSignoff

        if not can(request.user, "template.signoff"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("仅部门负责人可批准合同模板")
        e = LegalEntity.objects.select_for_update().get(pk=self.get_object().pk)
        note = str_param(request.data.get("note"), "note", 300, required=True)
        if len(note.strip()) < 6:
            raise BusinessError("请写明批准依据（例如：已核对合同主体信息、交货付款条款、违约责任与签署栏）", code="note_required")
        if e.current_contract_signoff(ContractRevision.TEMPLATE_VERSION):
            raise BusinessError("当前合同模板版本与主体配置已批准", code="already_signed")
        cfg = {k: getattr(e, k) for k in e.CONTRACT_SIGNOFF_FIELDS}
        if isinstance(request.data.get("checklist"), (dict, list)):
            cfg["_checklist"] = request.data["checklist"]
        so = TemplateSignoff.objects.create(
            entity=e, template_key="CONTRACT", template_version=ContractRevision.TEMPLATE_VERSION,
            config_sha256=e.contract_signoff_config_sha256(), config=cfg,
            note=note, signed_by=request.user,
        )
        audit(request, "signoff_contract", "legal_entity", e.id, f"批准合同模板 {e.short_name} · CONTRACT/{ContractRevision.TEMPLATE_VERSION}", {"signoff_id": so.id})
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
        audit(request, "signoff_contract_revoke", "legal_entity", e.id, f"撤销合同模板批准 {e.short_name}", {"signoff_id": so.id})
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
        """上传主体 Logo（PNG/JPG，≤1 MB）；用 Pillow 重新编码为 PNG（去除元数据）。更换 Logo 会使签收失效。"""
        import io

        from apps.common.errors import BusinessError
        from apps.common.pdfkit import sha256_bytes, store_private

        if not can(request.user, "legal_entity.write"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied()
        e = self.get_object()
        f = request.FILES.get("file")
        if not f or f.size > 1024 * 1024:
            raise BusinessError("请选择不超过 1 MB 的 PNG/JPG 图片", code="bad_logo", http_status=400)
        try:
            from PIL import Image

            im = Image.open(f)
            if im.format not in ("PNG", "JPEG"):
                raise ValueError(im.format)
            im.load()
            out = io.BytesIO()
            (im.convert("RGBA") if im.mode in ("P", "LA") else im).save(out, "PNG")
            data = out.getvalue()
        except Exception:  # noqa: BLE001
            raise BusinessError("图片无法识别，请使用 PNG 或 JPG", code="bad_logo", http_status=400)
        e.logo_key, e.logo_sha256 = store_private("logos", data, ".png"), sha256_bytes(data)
        e.save(update_fields=["logo_key", "logo_sha256"])
        audit(request, "update", "legal_entity", e.id, f"更换出具主体 Logo {e.short_name}（签收需重新确认）")
        return Response(LegalEntitySerializer(e, context={"request": request}).data)

    @action(detail=True, methods=["get"], url_path="logo/image")
    def logo_image(self, request, pk=None):
        from django.http import HttpResponse

        from apps.common.pdfkit import read_private

        e = self.get_object()
        if not e.logo_key or not can(request.user, "legal_entity.write"):
            from rest_framework.exceptions import NotFound

            raise NotFound()
        return HttpResponse(read_private(e.logo_key), content_type="image/png")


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

            raise PermissionDenied("仅部门负责人可删除客户；被项目或报价引用的客户只能停用")
        obj = self.get_object()
        audit(request, "delete", "account", obj.id, f"删除客户 {obj.name}")
        return super().destroy(request, *a, **kw)

    def perform_create(self, s):
        a = s.save(created_by=self.request.user)
        audit(self.request, "create", "account", a.id, f"新建客户 {a.name}")

    def perform_update(self, s):
        a = s.save()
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
