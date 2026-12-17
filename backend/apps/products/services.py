"""R03-01：统一产品创建服务与品牌常量。

所有产品创建入口（ProductViewSet.create、quick_create_product、save_line_as_product、
Excel 导入）均应通过 create_product 创建，由服务端统一生成唯一 SKU（PRD-{UUID}），
同时兼容历史显式 SKU 传入与唯一性校验。
"""
import uuid
from decimal import Decimal

from rest_framework import serializers

from apps.common.errors import BusinessError

from .models import BRANDS, Product, ProductCategory

BRAND_VALUES = [code for code, _label in BRANDS]
BRAND_SET = set(BRAND_VALUES)


def generate_sku() -> str:
    """服务端生成全库唯一 SKU，例如 PRD-A1B2C3D4E5F6。"""
    for _ in range(10):
        cand = f"PRD-{uuid.uuid4().hex[:12].upper()}"
        if not Product.objects.filter(sku__iexact=cand).exists():
            return cand
    return f"PRD-{uuid.uuid4().hex.upper()}"


def validate_brand_value(brand: str, existing_brand: str = "") -> str:
    """校验品牌：允许空或固定选项；编辑历史产品时若原值不在新选项中，允许保留原值。"""
    val = (brand or "").strip()
    if not val:
        return ""
    if val in BRAND_SET:
        return val
    if existing_brand and val == existing_brand:
        return val
    raise serializers.ValidationError({"brand": f"品牌仅支持：{' / '.join(BRAND_VALUES)}"})


def create_product(data: dict, user, *, enforce_brand: bool = False) -> Product:
    """统一产品创建入口。

    - sku 为空或未传时自动生成 `PRD-{UUID}`；
    - 传入非空 sku 时校验唯一性（409 duplicate_sku），不覆盖/不复用已有 SKU；
    - 保留模型历史字段兼容，未传时使用安全默认值。
    """
    payload = dict(data or {})
    raw_sku = str(payload.get("sku") or "").strip()
    if raw_sku:
        if len(raw_sku) > 60:
            raise serializers.ValidationError({"sku": "型号编码不超过 60 字"})
        if Product.objects.filter(sku__iexact=raw_sku).exists():
            raise BusinessError(f"型号编码 {raw_sku} 已存在", code="duplicate_sku", http_status=409)
        sku = raw_sku
    else:
        sku = generate_sku()

    model = str(payload.get("model") or "").strip()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise serializers.ValidationError({"name": "名称必填"})
    if not model:
        model = name[:80]

    cat = payload.get("category")
    if isinstance(cat, ProductCategory):
        cat_obj = cat
    elif cat not in (None, ""):
        cat_obj = ProductCategory.objects.filter(pk=cat).first()
        if not cat_obj:
            raise serializers.ValidationError({"category": "类别不存在"})
    else:
        raise serializers.ValidationError({"category": "类别必填"})

    brand = str(payload.get("brand") or "").strip()
    if enforce_brand and brand:
        brand = validate_brand_value(brand)

    supply_type = payload.get("supply_type")
    if supply_type == "":
        supply_type = None
    supply_type_id = None
    if supply_type is not None:
        if hasattr(supply_type, "pk"):
            supply_type_id = supply_type.pk
        else:
            from apps.organizations.models import BusinessOption

            opt = BusinessOption.objects.filter(pk=supply_type, kind="SUPPLY_TYPE").first()
            if not opt:
                raise serializers.ValidationError({"supply_type": "供货产品类型不存在"})
            supply_type_id = opt.id

    unit = str(payload.get("unit") or "台").strip()[:10] or "台"
    raw_tax = payload.get("tax_rate")
    tax_rate = Decimal("0.13") if raw_tax in (None, "") else Decimal(str(raw_tax))
    if not (Decimal("0") <= tax_rate < Decimal("1")):
        raise serializers.ValidationError({"tax_rate": "税率应在 0～1 之间，例如 0.13"})

    raw_price = payload.get("base_price")
    base_price = Decimal("0") if raw_price in (None, "") else Decimal(str(raw_price))
    if base_price < 0:
        raise serializers.ValidationError({"base_price": "价格不能为负"})

    params = payload.get("params")
    if params is None:
        params = []
    if not isinstance(params, list):
        raise serializers.ValidationError({"params": "参数应为列表"})
    cleaned_params, seen_keys = [], set()
    for i, p in enumerate(params[:60]):
        if not isinstance(p, dict):
            continue
        lbl = str(p.get("label", "")).strip()[:40]
        if not lbl:
            continue
        key = str(p.get("key") or f"p{i + 1}").strip()[:40] or f"p{i + 1}"
        if key in seen_keys:
            key = f"{key}_{i + 1}"[:40]
        seen_keys.add(key)
        cleaned_params.append({"key": key, "label": lbl, "value": str(p.get("value", "")).strip()[:120], "unit": str(p.get("unit", "")).strip()[:20]})

    active = payload.get("active", True)
    obj = Product.objects.create(
        sku=sku,
        model=model[:80],
        name=name[:100],
        category=cat_obj,
        brand=brand[:40],
        drawing_no=str(payload.get("drawing_no") or "")[:60],
        unit=unit,
        tax_rate=tax_rate,
        base_price=base_price,
        supply_type_id=supply_type_id,
        technical_desc=str(payload.get("technical_desc") or ""),
        params=cleaned_params,
        active=bool(active),
        created_by=user,
    )
    from apps.organizations.models import ensure_business_option

    for p in cleaned_params:
        ensure_business_option("PARAM_LABEL", p["label"], {"unit": p.get("unit") or ""})
    return obj
