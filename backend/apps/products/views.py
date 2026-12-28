from django.db.models import Q
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.service import audit
from apps.common.params import int_param, str_param
from apps.common.roles import HasCap, can

from . import services
from .models import BRANDS, ParameterDefinition, Product, ProductCategory


class ParameterDefinitionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ParameterDefinition
        fields = ["id", "category", "key", "label", "unit", "sort"]


class CategorySerializer(serializers.ModelSerializer):
    parameters = ParameterDefinitionSerializer(many=True, read_only=True)

    class Meta:
        model = ProductCategory
        fields = ["id", "name", "sort", "parameters"]


class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    supply_type_name = serializers.CharField(source="supply_type.name", read_only=True, default="")
    sku = serializers.CharField(max_length=60, required=False, allow_blank=True)

    class Meta:
        model = Product
        fields = ["id", "sku", "model", "name", "category", "category_name", "brand", "drawing_no", "unit", "tax_rate", "base_price", "supply_type", "supply_type_name", "technical_desc", "params", "active", "updated_at"]

    def validate_brand(self, v):
        existing = self.instance.brand if self.instance else ""
        return services.validate_brand_value(v, existing_brand=existing)

    def validate_params(self, v):
        if not isinstance(v, list):
            raise serializers.ValidationError("参数应为列表")
        out, seen = [], set()
        for i, p in enumerate(v):
            if not isinstance(p, dict) or not str(p.get("label", "")).strip():
                raise serializers.ValidationError(f"第 {i + 1} 个参数缺少名称")
            key = str(p.get("key") or f"p{i + 1}").strip()[:40]
            if key in seen:
                key = f"{key}_{i + 1}"
            seen.add(key)
            out.append({"key": key, "label": str(p["label"]).strip()[:40], "value": str(p.get("value", "")).strip()[:120], "unit": str(p.get("unit", "")).strip()[:20]})
        return out

    def validate_tax_rate(self, v):
        if not (0 <= v < 1):
            raise serializers.ValidationError("税率应在 0～1 之间，例如 0.13")
        return v

    def validate_base_price(self, v):
        if v < 0:
            raise serializers.ValidationError("价格不能为负")
        return v

    def update(self, instance, validated_data):
        # R03-01：旧 SKU 不修改、不复用
        validated_data.pop("sku", None)
        return super().update(instance, validated_data)


class ProductPublicSerializer(ProductSerializer):
    """无报价权限的角色看到的产品信息：不含参考价格。"""

    class Meta(ProductSerializer.Meta):
        fields = [f for f in ProductSerializer.Meta.fields if f != "base_price"]


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = ProductCategory.objects.prefetch_related("parameters")
    serializer_class = CategorySerializer
    permission_classes = [HasCap.of("product.write", read_cap="*")]


class ParameterDefinitionViewSet(viewsets.ModelViewSet):
    queryset = ParameterDefinition.objects.all()
    serializer_class = ParameterDefinitionSerializer
    permission_classes = [HasCap.of("product.write", read_cap="*")]


class ProductViewSet(viewsets.ModelViewSet):
    permission_classes = [HasCap.of("product.write", read_cap="*")]
    http_method_names = ["get", "post", "patch", "delete"]

    def destroy(self, request, *a, **kw):
        if not can(request.user, "product.delete"):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("当前账号没有删除产品的权限")
        from django.db import transaction

        from apps.contracts.models import ContractLine
        from apps.quotations.models import QuoteLine

        with transaction.atomic():
            obj = Product.objects.select_for_update().get(pk=self.get_object().pk)
            pid, label = obj.id, f"{obj.model} {obj.name}".strip()
            # 解除明细行外键，历史快照文本保持完整不变
            QuoteLine.objects.filter(product=obj).update(product=None)
            ContractLine.objects.filter(product=obj).update(product=None)
            obj.delete()
            audit(request, "delete", "product", pid, f"删除产品 {label}")
        return Response(status=204)

    def get_serializer_class(self):
        return ProductSerializer if can(self.request.user, "product.see_price") else ProductPublicSerializer

    def get_queryset(self):
        qs = Product.objects.select_related("category", "supply_type")
        p = self.request.query_params
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(sku__icontains=q) | Q(model__icontains=q) | Q(name__icontains=q) | Q(brand__icontains=q))
        if (c := int_param(p.get("category"), "category")) is not None:
            qs = qs.filter(category_id=c)
        if p.get("active") in ("0", "1"):
            qs = qs.filter(active=p["active"] == "1")
        return qs

    @action(detail=False, methods=["get"], url_path="brands")
    def brands(self, request):
        """R03-01：固定品牌下拉选项。"""
        return Response([{"value": v, "label": lbl} for v, lbl in BRANDS])

    @action(detail=False, methods=["get"], url_path="options")
    def options(self, request):
        """R02-02：产品型号搜索（报价内选择）。仅启用产品；无价格读权角色拿不到参考价。"""
        from apps.common.options import option_page

        show_price = can(request.user, "product.see_price")

        def row(p):
            d = {
                "id": p.id, "sku": p.sku, "model": p.model, "name": p.name, "brand": p.brand, "unit": p.unit,
                "category": p.category_id, "category_name": p.category.name if p.category_id else "",
                "supply_type": p.supply_type_id, "supply_type_name": p.supply_type.name if p.supply_type_id else "",
            }
            if show_price:
                d["base_price"] = str(p.base_price)
            return d

        return Response(option_page(request, Product.objects.select_related("category", "supply_type").filter(active=True), ["sku", "model", "name", "brand"], ["sku"], row))

    def perform_create(self, s):
        o = services.create_product(s.validated_data, self.request.user, enforce_brand=True)
        s.instance = o
        audit(self.request, "create", "product", o.id, f"新增产品 {o.sku}")

    def perform_update(self, s):
        from apps.organizations.models import ensure_business_option

        o = s.save()
        if "params" in s.validated_data:
            for p in o.params or []:
                if isinstance(p, dict) and p.get("label"):
                    ensure_business_option("PARAM_LABEL", p["label"], {"unit": p.get("unit") or ""})
        audit(self.request, "update", "product", o.id, f"修改产品 {o.sku}", {k: str(v) for k, v in s.validated_data.items() if k not in ("params", "base_price")})
