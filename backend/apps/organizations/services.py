"""R03.2：公司正式报价/主体配置变更申请服务（候选草稿→提交→真实PDF预览→原子审批自动签收）。"""
import copy
import io

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.common.errors import BusinessError
from apps.common.pdfkit import canonical_json, sha256_bytes, store_private
from apps.common.roles import can

from .models import LegalEntity, LegalEntityChangeRequest, TemplateSignoff, validate_layout_config

# 允许在变更申请中编辑的主体字段（以 SIGNOFF_FIELDS 与 CONTRACT_SIGNOFF_FIELDS 为权威来源，排除不可变的 code 与需专用接口上传的 logo 字段）
DIRECT_SIGN_PROTECTED_FIELDS = (set(LegalEntity.SIGNOFF_FIELDS) | set(LegalEntity.CONTRACT_SIGNOFF_FIELDS) | {"layout_config"}) - {"code"}
EDITABLE_CHANGE_FIELDS = DIRECT_SIGN_PROTECTED_FIELDS - {"logo_sha256"}
SNAPSHOT_CHANGE_FIELDS = sorted(EDITABLE_CHANGE_FIELDS | {"logo_key", "logo_sha256"})

FIELD_LABELS = {
    "template_key": "报价模板版式",
    "price_basis": "单价口径",
    "show_tax_columns": "显示税率/税额列",
    "name": "公司全称（中文）",
    "short_name": "简称",
    "name_en": "英文全称",
    "address": "地址（中文）",
    "address_en": "英文地址",
    "phone": "电话",
    "fax": "传真",
    "email": "邮箱",
    "website": "网址",
    "tax_no": "税号",
    "bank_name": "开户行",
    "bank_account": "银行账号",
    "currency_label": "币种说明",
    "quote_title": "报价单标题",
    "intro_text": "开头语",
    "default_terms": "默认商务条款",
    "default_valid_days": "默认有效期(天)",
    "default_delivery_terms": "默认交货期",
    "default_payment_terms": "默认付款方式",
    "default_warranty": "默认质保期",
    "footer_note": "页脚说明",
    "quote_prefix": "报价编号前缀",
    "default_sender_name": "默认发件人姓名",
    "default_sender_phone": "默认发件人电话",
    "default_sender_email": "默认发件人邮箱",
    "layout_config": "PDF版式配置",
    "logo_sha256": "公司Logo",
}

TEMPLATE_KEY_CHOICES = {"A", "B", "C"}
PRICE_BASIS_CHOICES = {"NET", "GROSS"}


def entity_snapshot_payload(entity: LegalEntity) -> dict:
    """将当前正式 LegalEntity 配置提取为候选快照 dict。"""
    out = {}
    for k in SNAPSHOT_CHANGE_FIELDS:
        val = getattr(entity, k)
        if k == "layout_config":
            val = copy.deepcopy(val or {})
        out[k] = val
    return out


def change_request_payload_sha256(payload: dict) -> str:
    return sha256_bytes(canonical_json(payload or {}))


def validate_change_updates(updates: dict, entity: LegalEntity) -> dict:
    """校验变更申请中的字段更新，拒绝非白名单字段、非法枚举、必填空白与 Logo 字段直接注入。"""
    if not isinstance(updates, dict):
        raise BusinessError("候选配置格式错误。", code="bad_payload", http_status=400)
    if "code" in updates:
        raise BusinessError("公司主体代码（code）创建后不可修改。", code="code_immutable", http_status=400)
    forbidden = sorted(set(updates.keys()) - EDITABLE_CHANGE_FIELDS)
    if forbidden:
        raise BusinessError(f"包含不允许直接变更的字段：{', '.join(forbidden)}", code="forbidden_fields", http_status=400)
    clean = {}
    for k, v in updates.items():
        if k == "layout_config":
            clean[k] = validate_layout_config(v)
        elif k == "template_key":
            if v not in TEMPLATE_KEY_CHOICES:
                raise BusinessError("template_key 仅支持 A / B / C。", code="bad_field", http_status=400)
            clean[k] = v
        elif k == "price_basis":
            if v not in PRICE_BASIS_CHOICES:
                raise BusinessError("price_basis 仅支持 NET / GROSS。", code="bad_field", http_status=400)
            clean[k] = v
        elif k == "show_tax_columns":
            if not isinstance(v, bool):
                raise BusinessError("show_tax_columns 必须为布尔值。", code="bad_field", http_status=400)
            clean[k] = v
        elif k == "default_valid_days":
            if isinstance(v, bool) or not isinstance(v, int):
                try:
                    if isinstance(v, bool):
                        raise ValueError()
                    v = int(v)
                except (TypeError, ValueError):
                    raise BusinessError("默认有效期必须为整数（1～365 天）。", code="bad_field", http_status=400)
            if not (1 <= v <= 365):
                raise BusinessError("默认有效期应在 1～365 天之间。", code="bad_field", http_status=400)
            clean[k] = v
        elif k == "quote_prefix":
            s = (str(v).strip() if v is not None else "")
            if s == "":
                clean[k] = None
            else:
                if len(s) > 10:
                    raise BusinessError("报价编号前缀最多 10 个字符。", code="bad_field", http_status=400)
                if LegalEntity.objects.filter(quote_prefix=s).exclude(pk=entity.pk).exists():
                    raise BusinessError("该报价编号前缀已被其他主体使用。", code="duplicate_prefix", http_status=400)
                clean[k] = s
        else:
            field_obj = LegalEntity._meta.get_field(k)
            required_non_blank = not getattr(field_obj, "blank", True)
            if v is None:
                if required_non_blank:
                    raise BusinessError(f"字段「{FIELD_LABELS.get(k, k)}」为必填项，不能为空。", code="required_field", http_status=400)
                clean[k] = ""
            elif not isinstance(v, str):
                raise BusinessError(f"字段 {k} 必须为文本。", code="bad_field", http_status=400)
            else:
                if required_non_blank and not v.strip():
                    raise BusinessError(f"字段「{FIELD_LABELS.get(k, k)}」为必填项，不能为空或纯空格。", code="required_field", http_status=400)
                max_len = getattr(field_obj, "max_length", None)
                if max_len and len(v) > max_len:
                    raise BusinessError(f"字段 {FIELD_LABELS.get(k, k)} 超过最大长度 {max_len}。", code="bad_field", http_status=400)
                clean[k] = v.strip() if required_non_blank else v
    return clean


def validate_full_change_payload(payload: dict, entity: LegalEntity) -> dict:
    """提交和审批前对完整候选 payload 做完整性校验（必填字段非空 + 合法枚举 + 长度）。"""
    if not isinstance(payload, dict):
        raise BusinessError("候选配置格式错误。", code="bad_payload", http_status=400)
    non_logo = {k: v for k, v in payload.items() if k in EDITABLE_CHANGE_FIELDS}
    # 强制核查所有必填字段（blank=False）存在于 payload 中且非空
    for k in EDITABLE_CHANGE_FIELDS:
        field_obj = LegalEntity._meta.get_field(k)
        if not getattr(field_obj, "blank", True) and k not in non_logo:
            non_logo[k] = getattr(entity, k)
    return validate_change_updates(non_logo, entity)


def _assert_cr_readable(cr: LegalEntityChangeRequest, user):
    """对象级权限：负责人（template.publish）可读全部，其他提案角色仅可读自己创建或提交的申请。"""
    if can(user, "template.publish"):
        return
    if can(user, "template.propose") and (cr.created_by_id == user.id or cr.submitted_by_id == user.id):
        return
    raise PermissionDenied("无权访问他人的公司配置变更申请")


def compute_entity_diff(entity: LegalEntity, payload: dict) -> list[dict]:
    """计算当前正式主体与候选 payload 的逐字段差异（不暴露内部 storage key）。"""
    diffs = []
    cur = entity_snapshot_payload(entity)
    for k in sorted(DIRECT_SIGN_PROTECTED_FIELDS):
        old_v = cur.get(k)
        new_v = payload.get(k, old_v)
        if old_v != new_v:
            diffs.append({
                "field": k,
                "label": FIELD_LABELS.get(k, k),
                "before": old_v,
                "after": new_v,
                "affects_contract": k in LegalEntity.CONTRACT_SIGNOFF_FIELDS,
            })
    return diffs


@transaction.atomic
def create_change_request(entity_id: int, user, initial_updates: dict = None, change_note: str = "") -> LegalEntityChangeRequest:
    if not can(user, "template.propose"):
        raise PermissionDenied("无权发起公司模板配置变更申请")
    entity = LegalEntity.objects.select_for_update().get(pk=entity_id)
    payload = entity_snapshot_payload(entity)
    if initial_updates:
        payload.update(validate_change_updates(initial_updates, entity))
    max_ver = LegalEntityChangeRequest.objects.select_for_update().filter(legal_entity=entity).aggregate(m=Max("version"))["m"] or 0
    return LegalEntityChangeRequest.objects.create(
        legal_entity=entity,
        version=max_ver + 1,
        payload=payload,
        change_note=(change_note or "").strip()[:300],
        base_quote_config_sha256=entity.signoff_config_sha256(),
        base_contract_config_sha256=entity.contract_signoff_config_sha256(),
        payload_sha256=change_request_payload_sha256(payload),
        status=LegalEntityChangeRequest.DRAFT,
        created_by=user,
    )


@transaction.atomic
def update_change_request(cr_id: int, updates: dict, user, change_note=None) -> LegalEntityChangeRequest:
    cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
    if cr.status != LegalEntityChangeRequest.DRAFT:
        raise BusinessError("仅草稿状态的变更申请允许修改；提交后内容已冻结。", code="not_draft", http_status=409)
    if cr.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅申请创建人或部门负责人可编辑该草稿")
    payload = copy.deepcopy(cr.payload or {})
    if updates:
        payload.update(validate_change_updates(updates, cr.legal_entity))
    cr.payload = payload
    cr.payload_sha256 = change_request_payload_sha256(payload)
    if change_note is not None:
        cr.change_note = str(change_note).strip()[:300]
    # 修改候选内容后强制清空旧预览（报价 + 合同），要求负责人重新预览与确认
    cr.preview_payload_sha256 = ""
    cr.preview_pdf_sha256 = ""
    cr.preview_template_version = ""
    cr.preview_source_revision = None
    cr.previewed_by = None
    cr.previewed_at = None
    cr.contract_preview_payload_sha256 = ""
    cr.contract_preview_pdf_sha256 = ""
    cr.contract_preview_template_version = ""
    cr.contract_previewed_by = None
    cr.contract_previewed_at = None
    cr.save(update_fields=[
        "payload", "payload_sha256", "change_note",
        "preview_payload_sha256", "preview_pdf_sha256", "preview_template_version", "preview_source_revision",
        "previewed_by", "previewed_at",
        "contract_preview_payload_sha256", "contract_preview_pdf_sha256", "contract_preview_template_version",
        "contract_previewed_by", "contract_previewed_at", "updated_at",
    ])
    return cr


@transaction.atomic
def upload_change_request_logo(cr_id: int, file_obj, user) -> LegalEntityChangeRequest:
    """上传候选 Logo 到变更申请（Pillow 校验 + PNG 重编码存私有存储，绝不覆盖正式 Logo）。"""
    cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
    if cr.status != LegalEntityChangeRequest.DRAFT:
        raise BusinessError("仅草稿状态的变更申请可上传候选 Logo。", code="not_draft", http_status=409)
    if cr.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅申请创建人或部门负责人可上传候选 Logo")
    if not file_obj or file_obj.size > 1024 * 1024:
        raise BusinessError("请选择不超过 1 MB 的 PNG/JPG 图片", code="bad_logo", http_status=400)
    try:
        from PIL import Image

        im = Image.open(file_obj)
        if im.format not in ("PNG", "JPEG"):
            raise ValueError(im.format)
        im.load()
        out = io.BytesIO()
        (im.convert("RGBA") if im.mode in ("P", "LA") else im).save(out, "PNG")
        data = out.getvalue()
    except Exception:  # noqa: BLE001
        raise BusinessError("图片无法识别，请使用 PNG 或 JPG", code="bad_logo", http_status=400)
    key = store_private("logos", data, ".png")
    sha = sha256_bytes(data)
    payload = copy.deepcopy(cr.payload or {})
    payload["logo_key"] = key
    payload["logo_sha256"] = sha
    cr.payload = payload
    cr.payload_sha256 = change_request_payload_sha256(payload)
    cr.preview_payload_sha256 = ""
    cr.preview_pdf_sha256 = ""
    cr.preview_template_version = ""
    cr.preview_source_revision = None
    cr.previewed_by = None
    cr.previewed_at = None
    cr.contract_preview_payload_sha256 = ""
    cr.contract_preview_pdf_sha256 = ""
    cr.contract_preview_template_version = ""
    cr.contract_previewed_by = None
    cr.contract_previewed_at = None
    cr.save(update_fields=[
        "payload", "payload_sha256",
        "preview_payload_sha256", "preview_pdf_sha256", "preview_template_version", "preview_source_revision",
        "previewed_by", "previewed_at",
        "contract_preview_payload_sha256", "contract_preview_pdf_sha256", "contract_preview_template_version",
        "contract_previewed_by", "contract_previewed_at", "updated_at",
    ])
    return cr


@transaction.atomic
def submit_change_request(cr_id: int, user, change_note: str = "") -> LegalEntityChangeRequest:
    if not can(user, "template.propose"):
        raise PermissionDenied("无权提交公司配置变更申请")
    cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
    entity = LegalEntity.objects.select_for_update().get(pk=cr.legal_entity_id)
    if cr.status != LegalEntityChangeRequest.DRAFT:
        raise BusinessError("仅草稿状态的变更申请可以提交审核。", code="invalid_status", http_status=409)
    if cr.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅申请创建人或部门负责人可提交该草稿")
    if LegalEntityChangeRequest.objects.select_for_update().filter(
        legal_entity=entity, status=LegalEntityChangeRequest.PENDING
    ).exclude(pk=cr.pk).exists():
        raise BusinessError("该公司已有一个待审核的变更申请，请待审批完成或撤回后再提交。", code="pending_exists", http_status=409)
    # 提交前对完整候选 payload 做完整性校验，并拒绝无任何实际变更的空申请
    validate_full_change_payload(cr.payload or {}, entity)
    if not compute_entity_diff(entity, cr.payload or {}):
        raise BusinessError("未检测到任何配置变更，无需提交审批申请；如需对当前正式配置签收，请直接使用模板签收入口。", code="no_changes", http_status=400)
    if change_note:
        cr.change_note = change_note.strip()[:300]
    cr.payload_sha256 = change_request_payload_sha256(cr.payload)
    cr.status = LegalEntityChangeRequest.PENDING
    cr.submitted_by = user
    cr.submitted_at = timezone.now()
    cr.save(update_fields=["change_note", "payload_sha256", "status", "submitted_by", "submitted_at", "updated_at"])
    return cr


def _sample_snapshot_for_entity(entity: LegalEntity) -> dict:
    """当公司尚无已冻结非试用历史报价时，构造固定审批样张快照（明确标注模板审批样张，非正式报价）。"""
    from apps.quotations.pdf import TEMPLATE_VERSION

    return {
        "schema": 4,
        "code": f"{entity.quote_prefix or entity.code}-SAMPLE-001",
        "version": 1,
        "template_key": entity.template_key,
        "template_version": TEMPLATE_VERSION,
        "trial": False,
        "signoff": None,
        "price_basis": entity.price_basis,
        "pricing_policy": "GROSS_FINAL_V1",
        "show_tax_breakdown": bool(entity.show_tax_columns),
        "legal_entity": {
            k: getattr(entity, k)
            for k in [
                "code", "name", "short_name", "name_en", "address", "address_en", "website", "phone", "fax",
                "email", "tax_no", "bank_name", "bank_account", "footer_note", "quote_title", "intro_text",
                "show_tax_columns", "currency_label", "logo_key", "logo_sha256",
            ]
        },
        "layout_config": copy.deepcopy(entity.layout_config or {}),
        "recipient": {"id": 0, "name": "模板审批样张客户（非正式报价）"},
        "recipient_contact": {"name": "张工", "position": "采购工程师", "mobile": "13800000000", "phone": "", "email": "sample@example.com"},
        "sender": {
            "name": entity.default_sender_name or "业务代表",
            "phone": entity.default_sender_phone or entity.phone or "",
            "mobile": entity.default_sender_phone or entity.phone or "",
            "email": entity.default_sender_email or entity.email or "",
        },
        "project": {"id": None, "code": "SAMPLE", "name": "模板审批样张项目（非正式报价）"},
        "title": "模板审批样张（非正式报价）",
        "quote_date": timezone.localdate().isoformat(),
        "valid_days": entity.default_valid_days or 30,
        "delivery_terms": entity.default_delivery_terms or "合同生效后 30 天",
        "payment_terms": entity.default_payment_terms or "预付 30%，发货前付清",
        "warranty": entity.default_warranty or "质保 12 个月",
        "terms": entity.default_terms or "1. 本页仅作模板审批样张预览，非正式报价。",
        "remark": "",
        "reference": {"copper": "", "fx": "", "valid_until": "", "note": ""},
        "brand_summary": "Bolenteck",
        "host_qty": 1,
        "host_label": "台",
        "show_upper_amount": entity.template_key != "A",
        "prepared_by": "系统样张",
        "lines": [
            {
                "model": "LUB-320",
                "part_location": "行走机构",
                "name": "集中润滑系统（模板审批样张）",
                "brand": "Bolenteck",
                "description": "模板审批样张，非正式报价",
                "supply_type": "润滑系统",
                "price_confirmed": True,
                "params_shown": [{"key": "p1", "label": "工作压力", "value": "25", "unit": "MPa"}],
                "unit": "套",
                "qty": "2.000",
                "multiplier": "1.000",
                "qty_total": "2",
                "unit_price": "38000.00",
                "tax_rate": "0.1300",
                "discount_rate": "0.0000",
                "line_net": "67256.64",
                "line_tax": "8743.36",
                "line_gross": "76000.00",
                "amount": "76000.00",
                "remark": "审批样张",
                "note": "审批样张",
                "product_id": None,
            }
        ],
        "totals": {
            "set_net": "67256.64",
            "set_tax": "8743.36",
            "set_gross": "76000.00",
            "net": "67256.64",
            "tax": "8743.36",
            "gross": "76000.00",
        },
    }


@transaction.atomic
def preview_change_request_pdf(cr_id: int, user, source_revision_id=None) -> tuple[bytes, LegalEntityChangeRequest]:
    """生成候选配置 PDF 预览（带模板审核水印），不改写任何 QuoteRevision。
    R03.2-QA-FIX：
    1) 以候选 payload 为最终配置来源，完整覆盖 terms/sender/price_basis/show_tax_breakdown/quote_prefix/layout_config 与所有主体字段；
    2) 预览生成与负责人确认分离：此处仅记录 preview_payload_sha256 与 preview_pdf_sha256，不直接写入 previewed_by/previewed_at。"""
    from apps.quotations.models import QuoteRevision
    from apps.quotations.pdf import TEMPLATE_VERSION, render_quote_pdf

    cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
    _assert_cr_readable(cr, user)
    entity = cr.legal_entity
    src_rev = None
    if source_revision_id is not None:
        if not can(user, "quote.access"):
            raise PermissionDenied("无权读取历史报价作为预览样张")
        src_rev = QuoteRevision.objects.select_related("quote").filter(pk=source_revision_id).first()
        if not src_rev or src_rev.quote.legal_entity_id != entity.id:
            raise BusinessError("指定的历史报价版本不存在或不属于当前公司主体。", code="bad_source_revision", http_status=400)
        if src_rev.status != QuoteRevision.GENERATED or src_rev.is_trial or not src_rev.snapshot:
            raise BusinessError("预览样张必须选择已冻结且非试用的正式历史报价版本。", code="bad_source_revision", http_status=400)
        if src_rev.pricing_policy != QuoteRevision.PRICING_GROSS_FINAL:
            raise BusinessError("所选历史报价属于旧计价口径（LEGACY），不能直接套用新版含税口径预览；请使用默认标准样张或选择 GROSS_FINAL_V1 报价。", code="legacy_pricing_policy", http_status=400)
        snap = copy.deepcopy(src_rev.snapshot)
    else:
        # R03.2-FINAL-CLOSURE：默认使用无客户交易数据的固定标准样张，避免历史 LEGACY 计价或敏感客户字段干扰
        snap = _sample_snapshot_for_entity(entity)

    payload = cr.payload or {}
    cand_template_key = payload.get("template_key", entity.template_key)
    cand_price_basis = payload.get("price_basis", entity.price_basis)
    cand_show_tax = bool(payload.get("show_tax_columns", entity.show_tax_columns))
    cand_terms = payload["default_terms"] if "default_terms" in payload else entity.default_terms
    cand_valid_days = payload["default_valid_days"] if "default_valid_days" in payload else (entity.default_valid_days or 30)
    cand_delivery_terms = payload["default_delivery_terms"] if "default_delivery_terms" in payload else entity.default_delivery_terms
    cand_payment_terms = payload["default_payment_terms"] if "default_payment_terms" in payload else entity.default_payment_terms
    cand_warranty = payload["default_warranty"] if "default_warranty" in payload else entity.default_warranty
    cand_prefix = (payload.get("quote_prefix") if "quote_prefix" in payload else entity.quote_prefix) or entity.code
    cand_sender_name = (payload["default_sender_name"] if "default_sender_name" in payload else entity.default_sender_name) or ""
    cand_sender_phone = (payload["default_sender_phone"] if "default_sender_phone" in payload else entity.default_sender_phone) or ""
    cand_sender_email = (payload["default_sender_email"] if "default_sender_email" in payload else entity.default_sender_email) or ""

    # 覆盖模板与计价/税列展示配置
    snap["template_key"] = cand_template_key
    snap["template_version"] = TEMPLATE_VERSION
    snap["watermark"] = "CHANGE_PREVIEW"
    snap["layout_config"] = copy.deepcopy(payload.get("layout_config") or {})
    snap["price_basis"] = cand_price_basis
    gross_basis = snap.get("pricing_policy") == "GROSS_FINAL_V1" or cand_price_basis == "GROSS"
    snap["show_tax_breakdown"] = (not gross_basis) or cand_show_tax
    snap["show_upper_amount"] = cand_template_key != "A"

    # 候选默认商务条款与默认商务字段完整覆盖快照（确保预览体现候选配置而非旧报价）
    snap["terms"] = cand_terms or ""
    snap["valid_days"] = int(cand_valid_days or 30)
    if cand_delivery_terms:
        snap["delivery_terms"] = cand_delivery_terms
    elif "default_delivery_terms" in payload:
        snap["delivery_terms"] = ""
    if cand_payment_terms:
        snap["payment_terms"] = cand_payment_terms
    elif "default_payment_terms" in payload:
        snap["payment_terms"] = ""
    if cand_warranty:
        snap["warranty"] = cand_warranty
    elif "default_warranty" in payload:
        snap["warranty"] = ""

    # 候选默认发件人覆盖快照 sender；缺省时按新报价创建逻辑回退至当前用户，绝不沿用历史报价旧发件人
    fallback_name = getattr(user, "name", "") if user else ""
    fallback_phone = getattr(user, "phone", "") if user else ""
    fallback_email = getattr(user, "email", "") if user else ""
    eff_phone = cand_sender_phone or fallback_phone
    snap["sender"] = {
        "name": cand_sender_name or fallback_name,
        "phone": eff_phone,
        "mobile": eff_phone,
        "email": cand_sender_email or fallback_email,
    }

    # 候选报价编号前缀体现在审批样张编号中
    old_code = str(snap.get("code") or "")
    if old_code and "-" in old_code:
        snap["code"] = f"{cand_prefix}-{old_code.split('-', 1)[1]}"
    else:
        snap["code"] = f"{cand_prefix}-PREVIEW-001"

    le_snap = dict(snap.get("legal_entity") or {})
    for k in [
        "name", "short_name", "name_en", "address", "address_en", "website", "phone", "fax",
        "email", "tax_no", "bank_name", "bank_account", "footer_note", "quote_title", "intro_text",
        "show_tax_columns", "currency_label", "logo_key", "logo_sha256", "default_terms",
        "default_valid_days", "default_delivery_terms", "default_payment_terms", "default_warranty",
        "quote_prefix", "default_sender_name", "default_sender_phone", "default_sender_email",
    ]:
        if k in payload:
            le_snap[k] = payload[k]
    le_snap["layout_config"] = snap["layout_config"]
    snap["legal_entity"] = le_snap

    pdf_bytes = render_quote_pdf(snap)
    pdf_sha = sha256_bytes(pdf_bytes)
    update_fields = ["preview_payload_sha256", "preview_pdf_sha256", "preview_template_version", "preview_source_revision", "updated_at"]
    if cr.preview_payload_sha256 != cr.payload_sha256 or cr.preview_pdf_sha256 != pdf_sha or cr.preview_template_version != TEMPLATE_VERSION:
        # 预览内容或渲染器版本变化时清空旧确认，需负责人重新确认
        cr.previewed_by = None
        cr.previewed_at = None
        update_fields.extend(["previewed_by", "previewed_at"])
    cr.preview_payload_sha256 = cr.payload_sha256
    cr.preview_pdf_sha256 = pdf_sha
    cr.preview_template_version = TEMPLATE_VERSION
    cr.preview_source_revision = src_rev
    cr.save(update_fields=update_fields)
    return pdf_bytes, cr


@transaction.atomic
def confirm_change_request_preview(cr_id: int, user, preview_pdf_sha256: str = "") -> LegalEntityChangeRequest:
    """R03.2-QA-FIX / FINAL-CLOSURE：负责人查看内嵌候选 PDF 后明确确认已核对当前渲染版本，才写入 previewed_by/previewed_at。"""
    from apps.quotations.pdf import TEMPLATE_VERSION

    if not can(user, "template.publish"):
        raise PermissionDenied("仅部门负责人可确认候选 PDF 预览")
    provided_sha = preview_pdf_sha256.strip() if isinstance(preview_pdf_sha256, str) else ""
    if not provided_sha:
        raise BusinessError("必须提供当前展示的预览 PDF 哈希（preview_pdf_sha256）。", code="preview_sha_required", http_status=400)
    cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
    if cr.status != LegalEntityChangeRequest.PENDING:
        raise BusinessError("仅待审核状态的变更申请可执行预览确认。", code="invalid_status", http_status=409)
    if not cr.preview_pdf_sha256 or cr.preview_payload_sha256 != cr.payload_sha256:
        raise BusinessError("请先加载当前候选版本的 PDF 预览，再点击确认核对。", code="preview_required", http_status=409)
    if cr.preview_template_version != TEMPLATE_VERSION:
        raise BusinessError(
            f"当前预览对应的报价模板版本（{cr.preview_template_version or '未记录'}）与当前版本（{TEMPLATE_VERSION}）不一致，请重新加载预览。",
            code="preview_version_mismatch",
            http_status=409,
        )
    if provided_sha != cr.preview_pdf_sha256:
        raise BusinessError("当前展示的预览 PDF 与最新候选版本不一致，请重新加载预览。", code="preview_mismatch", http_status=409)
    cr.previewed_by = user
    cr.previewed_at = timezone.now()
    cr.save(update_fields=["previewed_by", "previewed_at", "updated_at"])
    return cr


def preview_change_request_contract_pdf(cr_id: int, user) -> tuple[bytes, LegalEntityChangeRequest]:
    """R03.2-UAT-FINAL：涉及合同主体字段时，渲染候选合同样张 PDF（含草稿水印与候选主体开票/地址/账户信息），记录候选合同预览哈希。"""
    from decimal import Decimal
    from types import SimpleNamespace
    from apps.contracts.models import ContractRevision
    from apps.contracts.pdf import render_contract_pdf

    cr = LegalEntityChangeRequest.objects.select_related("legal_entity").get(pk=cr_id)
    _assert_cr_readable(cr, user)
    entity = cr.legal_entity
    payload = cr.payload or {}

    cand_ent = SimpleNamespace(
        code=entity.code,
        name=payload.get("name", entity.name),
        short_name=payload.get("short_name", entity.short_name),
        address=payload.get("address", entity.address),
        phone=payload.get("phone", entity.phone),
        tax_no=payload.get("tax_no", entity.tax_no),
        bank_name=payload.get("bank_name", entity.bank_name),
        bank_account=payload.get("bank_account", entity.bank_account),
    )
    sample_line = SimpleNamespace(
        name="电动干油润滑泵站（候选合同样张）",
        model="DRB-P16-25MPa",
        spec="工作压力 25MPa，流量 16L/min",
        unit="台",
        qty=Decimal("1"),
        unit_price=Decimal("11300.00"),
        tax_rate=Decimal("0.13"),
        line_net=Decimal("10000.00"),
        line_tax=Decimal("1300.00"),
        line_gross=Decimal("11300.00"),
    )
    cand_info_summary = (
        f"【候选合同主体核对】卖方全称：{cand_ent.name}；简称：{cand_ent.short_name}；"
        f"地址：{cand_ent.address or '—'}；电话：{cand_ent.phone or '—'}；"
        f"税号：{cand_ent.tax_no or '—'}；开户行：{cand_ent.bank_name or '—'}；账号：{cand_ent.bank_account or '—'}。"
    )
    fake_doc = SimpleNamespace(
        legal_entity=cand_ent,
        title="工业产品购销合同（候选主体审批预览样张）",
        internal_code=f"PREVIEW-CTR-{cand_ent.code}-V{cr.version}",
        customer=SimpleNamespace(name="示例买方有限公司（审批样张）"),
        project=SimpleNamespace(name="合同模板主体核对样张项目（非正式合同）"),
        signed_on=None,
    )
    fake_rev = SimpleNamespace(
        document=fake_doc,
        lines=SimpleNamespace(all=lambda: [sample_line]),
        signed_place="北京",
        delivery_terms="以正式合同约定为准",
        delivery_place="买方指定地点",
        transport_terms="汽运",
        quality_terms="符合国家及行业标准",
        acceptance_terms="到货开箱验收",
        warranty_terms="交货后18个月或投运后12个月",
        after_sales_terms="响应时间24小时",
        payment_terms="预付30%，发货前付清余款",
        retention_terms="无",
        invoice_terms="13%增值税专用发票",
        breach_terms="按双方签署正式合同条款执行",
        dispute_terms="友好协商解决",
        other_terms=cand_info_summary,
        template_version=ContractRevision.TEMPLATE_VERSION,
    )
    pdf_bytes = render_contract_pdf(fake_rev, watermark=True)
    pdf_sha = sha256_bytes(pdf_bytes)
    update_fields = ["contract_preview_payload_sha256", "contract_preview_pdf_sha256", "contract_preview_template_version", "updated_at"]
    if (
        cr.contract_preview_payload_sha256 != cr.payload_sha256
        or cr.contract_preview_pdf_sha256 != pdf_sha
        or cr.contract_preview_template_version != ContractRevision.TEMPLATE_VERSION
    ):
        cr.contract_previewed_by = None
        cr.contract_previewed_at = None
        update_fields.extend(["contract_previewed_by", "contract_previewed_at"])
    cr.contract_preview_payload_sha256 = cr.payload_sha256
    cr.contract_preview_pdf_sha256 = pdf_sha
    cr.contract_preview_template_version = ContractRevision.TEMPLATE_VERSION
    cr.save(update_fields=update_fields)
    return pdf_bytes, cr


@transaction.atomic
def confirm_change_request_contract_preview(cr_id: int, user, preview_pdf_sha256: str = "") -> LegalEntityChangeRequest:
    """R03.2-UAT-FINAL / FINAL-CLOSURE：负责人查看候选合同预览 PDF 后明确确认已核对当前合同渲染版本，才写入 contract_previewed_by/at。"""
    from apps.contracts.models import ContractRevision

    if not can(user, "template.publish"):
        raise PermissionDenied("仅部门负责人可确认候选合同预览")
    provided_sha = preview_pdf_sha256.strip() if isinstance(preview_pdf_sha256, str) else ""
    if not provided_sha:
        raise BusinessError("必须提供当前展示的合同预览 PDF 哈希（preview_pdf_sha256）。", code="preview_sha_required", http_status=400)
    cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
    if cr.status != LegalEntityChangeRequest.PENDING:
        raise BusinessError("仅待审核状态的变更申请可执行合同预览确认。", code="invalid_status", http_status=409)
    if not cr.contract_preview_pdf_sha256 or cr.contract_preview_payload_sha256 != cr.payload_sha256:
        raise BusinessError("请先加载当前候选版本的合同预览 PDF，再点击确认核对。", code="contract_preview_required", http_status=409)
    if cr.contract_preview_template_version != ContractRevision.TEMPLATE_VERSION:
        raise BusinessError(
            f"当前合同预览版本（{cr.contract_preview_template_version or '未记录'}）与当前版本（{ContractRevision.TEMPLATE_VERSION}）不一致，请重新加载预览。",
            code="preview_version_mismatch",
            http_status=409,
        )
    if provided_sha != cr.contract_preview_pdf_sha256:
        raise BusinessError("当前展示的合同预览 PDF 与最新候选版本不一致，请重新加载预览。", code="preview_mismatch", http_status=409)
    cr.contract_previewed_by = user
    cr.contract_previewed_at = timezone.now()
    cr.save(update_fields=["contract_previewed_by", "contract_previewed_at", "updated_at"])
    return cr


def approve_legal_entity_change_request(cr_id: int, user, review_note: str) -> LegalEntityChangeRequest:
    """R03.2：原子审批公司配置变更申请：锁主体与申请→校验状态/基线哈希/预览/字段→更新主体→自动形成报价/合同签收。"""
    from apps.contracts.models import ContractRevision
    from apps.quotations.pdf import TEMPLATE_VERSION

    if not can(user, "template.publish"):
        raise PermissionDenied("仅部门负责人可审批公司正式配置变更申请")
    note = (review_note or "").strip()
    if len(note) < 6:
        raise BusinessError("审批意见必填，且至少 6 个有效字符。", code="note_required", http_status=400)

    stale_hit = False
    with transaction.atomic():
        cr = LegalEntityChangeRequest.objects.select_for_update(of=("self",)).select_related("legal_entity").get(pk=cr_id)
        entity = LegalEntity.objects.select_for_update().get(pk=cr.legal_entity_id)
        if cr.status != LegalEntityChangeRequest.PENDING:
            raise BusinessError("仅待审核状态的变更申请可以批准。", code="invalid_status", http_status=409)
        if entity.signoff_config_sha256() != cr.base_quote_config_sha256 or entity.contract_signoff_config_sha256() != cr.base_contract_config_sha256:
            cr.status = LegalEntityChangeRequest.STALE
            cr.save(update_fields=["status", "updated_at"])
            stale_hit = True
        else:
            if cr.payload_sha256 != change_request_payload_sha256(cr.payload):
                raise BusinessError("候选配置内容哈希校验失败，禁止批准。", code="hash_mismatch", http_status=409)
            if not cr.preview_pdf_sha256 or cr.preview_payload_sha256 != cr.payload_sha256 or cr.previewed_by_id != user.id or not cr.previewed_at:
                raise BusinessError("请先由当前审批负责人打开并明确确认核对当前候选版本的报价 PDF 预览，再执行批准。", code="preview_required", http_status=409)
            if cr.preview_template_version != TEMPLATE_VERSION:
                raise BusinessError(
                    f"已确认的报价预览对应旧版模板（{cr.preview_template_version or '未记录'}），当前模板已更新为 {TEMPLATE_VERSION}，请重新加载预览并确认后再批准。",
                    code="preview_version_mismatch",
                    http_status=409,
                )

            payload = cr.payload or {}
            # 审批前再次对完整候选 payload 做必填与合法性校验
            clean = validate_full_change_payload(payload, entity)
            diffs = compute_entity_diff(entity, payload)
            affects_contract = any(d["affects_contract"] for d in diffs)
            if affects_contract:
                if (
                    not cr.contract_preview_pdf_sha256
                    or cr.contract_preview_payload_sha256 != cr.payload_sha256
                    or cr.contract_previewed_by_id != user.id
                    or not cr.contract_previewed_at
                ):
                    raise BusinessError(
                        "本次变更涉及合同主体字段，请先加载并确认核对候选合同预览 PDF，再执行批准（不能仅凭报价预览自动批准合同模板）。",
                        code="contract_preview_required",
                        http_status=409,
                    )
                if cr.contract_preview_template_version != ContractRevision.TEMPLATE_VERSION:
                    raise BusinessError(
                        f"已确认的合同预览对应旧版模板（{cr.contract_preview_template_version or '未记录'}），当前合同模板为 {ContractRevision.TEMPLATE_VERSION}，请重新预览并确认。",
                        code="preview_version_mismatch",
                        http_status=409,
                    )

            before_q_sha = entity.signoff_config_sha256()
            before_c_sha = entity.contract_signoff_config_sha256()
            had_quote_signoff = entity.current_signoff(TEMPLATE_VERSION) is not None

            for k, v in clean.items():
                setattr(entity, k, v)
            if "logo_key" in payload and "logo_sha256" in payload:
                entity.logo_key = payload["logo_key"] or ""
                entity.logo_sha256 = payload["logo_sha256"] or ""
            entity.save()

            after_q_sha = entity.signoff_config_sha256()
            after_c_sha = entity.contract_signoff_config_sha256()

            q_so = None
            if after_q_sha != before_q_sha or not had_quote_signoff:
                q_cfg = {k: getattr(entity, k) for k in entity.SIGNOFF_FIELDS}
                q_so = TemplateSignoff.objects.create(
                    entity=entity,
                    template_key=entity.template_key,
                    template_version=TEMPLATE_VERSION,
                    config_sha256=after_q_sha,
                    config=q_cfg,
                    note=f"变更申请 V{cr.version} 审批通过自动签收：{note}"[:300],
                    signed_by=user,
                    change_request=cr,
                )

            c_so = None
            if after_c_sha != before_c_sha:
                c_cfg = {k: getattr(entity, k) for k in entity.CONTRACT_SIGNOFF_FIELDS}
                c_so = TemplateSignoff.objects.create(
                    entity=entity,
                    template_key="CONTRACT",
                    template_version=ContractRevision.TEMPLATE_VERSION,
                    config_sha256=after_c_sha,
                    config=c_cfg,
                    note=f"变更申请 V{cr.version} 审批通过（已核对合同预览）自动批准合同主体：{note}"[:300],
                    signed_by=user,
                    change_request=cr,
                )

            cr.approved_quote_signoff = q_so
            cr.approved_contract_signoff = c_so
            cr.status = LegalEntityChangeRequest.APPROVED
            cr.reviewed_by = user
            cr.reviewed_at = timezone.now()
            cr.review_note = note[:300]
            cr.save(update_fields=[
                "approved_quote_signoff", "approved_contract_signoff",
                "status", "reviewed_by", "reviewed_at", "review_note", "updated_at",
            ])
            return cr, False

    if stale_hit:
        return cr, True
    return cr, False


@transaction.atomic
def reject_change_request(cr_id: int, user, review_note: str) -> LegalEntityChangeRequest:
    if not can(user, "template.publish"):
        raise PermissionDenied("仅部门负责人可退回公司配置变更申请")
    note = (review_note or "").strip()
    if len(note) < 6:
        raise BusinessError("退回原因必填，且至少 6 个有效字符。", code="note_required", http_status=400)
    cr = LegalEntityChangeRequest.objects.select_for_update().get(pk=cr_id)
    if cr.status != LegalEntityChangeRequest.PENDING:
        raise BusinessError("仅待审核状态的变更申请可以退回。", code="invalid_status", http_status=409)
    cr.status = LegalEntityChangeRequest.REJECTED
    cr.reviewed_by = user
    cr.reviewed_at = timezone.now()
    cr.review_note = note[:300]
    cr.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note", "updated_at"])
    return cr


@transaction.atomic
def withdraw_change_request(cr_id: int, user, note: str = "") -> LegalEntityChangeRequest:
    cr = LegalEntityChangeRequest.objects.select_for_update().get(pk=cr_id)
    if cr.status != LegalEntityChangeRequest.PENDING:
        raise BusinessError("仅待审核状态的变更申请可以撤回。", code="invalid_status", http_status=409)
    if cr.submitted_by_id != user.id and cr.created_by_id != user.id and not can(user, "template.publish"):
        raise PermissionDenied("仅提交人或部门负责人可撤回该申请")
    cr.status = LegalEntityChangeRequest.WITHDRAWN
    if note:
        cr.review_note = str(note).strip()[:300]
    cr.save(update_fields=["status", "review_note", "updated_at"])
    return cr


def _build_direct_contract_preview_pdf(entity: LegalEntity) -> bytes:
    """用当前正式 LegalEntity 配置渲染合同预览 PDF（带草稿水印），供首次/重签合同模板核对。"""
    from decimal import Decimal
    from types import SimpleNamespace
    from apps.contracts.models import ContractRevision
    from apps.contracts.pdf import render_contract_pdf

    sample_line = SimpleNamespace(
        name="电动干油润滑泵站（合同签收核对样张）",
        model="DRB-P16-25MPa",
        spec="工作压力 25MPa，流量 16L/min",
        unit="台",
        qty=Decimal("1"),
        unit_price=Decimal("11300.00"),
        tax_rate=Decimal("0.13"),
        line_net=Decimal("10000.00"),
        line_tax=Decimal("1300.00"),
        line_gross=Decimal("11300.00"),
    )
    info_summary = (
        f"【合同主体核对】卖方全称：{entity.name}；简称：{entity.short_name}；"
        f"地址：{entity.address or '—'}；电话：{entity.phone or '—'}；"
        f"税号：{entity.tax_no or '—'}；开户行：{entity.bank_name or '—'}；账号：{entity.bank_account or '—'}。"
    )
    fake_doc = SimpleNamespace(
        legal_entity=entity,
        title="工业产品购销合同（正式签收核对样张）",
        internal_code=f"SIGNOFF-CTR-{entity.code}",
        customer=SimpleNamespace(name="示例买方有限公司（签收核对样张）"),
        project=SimpleNamespace(name="合同模板签收核对样张项目（非正式合同）"),
        signed_on=None,
    )
    fake_rev = SimpleNamespace(
        document=fake_doc,
        lines=SimpleNamespace(all=lambda: [sample_line]),
        signed_place="北京",
        delivery_terms="以正式合同约定为准",
        delivery_place="买方指定地点",
        transport_terms="汽运",
        quality_terms="符合国家及行业标准",
        acceptance_terms="到货开箱验收",
        warranty_terms="交货后18个月或投运后12个月",
        after_sales_terms="响应时间24小时",
        payment_terms="预付30%，发货前付清余款",
        retention_terms="无",
        invoice_terms="13%增值税专用发票",
        breach_terms="按双方签署正式合同条款执行",
        dispute_terms="友好协商解决",
        other_terms=info_summary,
        template_version=ContractRevision.TEMPLATE_VERSION,
    )
    return render_contract_pdf(fake_rev, watermark=True)


def preview_direct_signoff_pdf(entity: LegalEntity, kind: str, user) -> tuple[bytes, "TemplateSignoffPreview"]:
    """R03.2-FINAL-CLOSURE：为当前正式配置生成签收核对样张 PDF（不自动确认，仅记录待核对哈希）。"""
    from apps.contracts.models import ContractRevision
    from apps.quotations.pdf import TEMPLATE_VERSION, render_quote_pdf

    from .models import TemplateSignoffPreview

    if not can(user, "template.signoff") and not can(user, "template.propose"):
        raise PermissionDenied("无权预览模板签收样张")
    if kind == TemplateSignoffPreview.CONTRACT:
        tpl_key = "CONTRACT"
        tpl_ver = ContractRevision.TEMPLATE_VERSION
        cfg_sha = entity.contract_signoff_config_sha256()
        pdf_bytes = _build_direct_contract_preview_pdf(entity)
    else:
        kind = TemplateSignoffPreview.QUOTE
        tpl_key = entity.template_key
        tpl_ver = TEMPLATE_VERSION
        cfg_sha = entity.signoff_config_sha256()
        snap = _sample_snapshot_for_entity(entity)
        snap["watermark"] = "SAMPLE"
        pdf_bytes = render_quote_pdf(snap)

    pdf_sha = sha256_bytes(pdf_bytes)
    rec = TemplateSignoffPreview.objects.create(
        entity=entity,
        kind=kind,
        template_key=tpl_key,
        template_version=tpl_ver,
        config_sha256=cfg_sha,
        preview_pdf_sha256=pdf_sha,
    )
    return pdf_bytes, rec


@transaction.atomic
def confirm_direct_signoff_preview(entity: LegalEntity, kind: str, user, preview_pdf_sha256: str = "") -> "TemplateSignoffPreview":
    """R03.2-FINAL-CLOSURE：负责人核对当前正式配置样张 PDF 后显式确认（必填 preview_pdf_sha256）。"""
    from apps.contracts.models import ContractRevision
    from apps.quotations.pdf import TEMPLATE_VERSION

    from .models import TemplateSignoffPreview

    if not can(user, "template.signoff"):
        raise PermissionDenied("仅部门负责人可确认模板签收样张预览")
    provided_sha = preview_pdf_sha256.strip() if isinstance(preview_pdf_sha256, str) else ""
    if not provided_sha:
        raise BusinessError("必须提供当前展示的预览 PDF 哈希（preview_pdf_sha256）。", code="preview_sha_required", http_status=400)

    if kind == TemplateSignoffPreview.CONTRACT:
        tpl_key = "CONTRACT"
        tpl_ver = ContractRevision.TEMPLATE_VERSION
        cfg_sha = entity.contract_signoff_config_sha256()
    else:
        kind = TemplateSignoffPreview.QUOTE
        tpl_key = entity.template_key
        tpl_ver = TEMPLATE_VERSION
        cfg_sha = entity.signoff_config_sha256()

    latest = (
        TemplateSignoffPreview.objects.select_for_update()
        .filter(entity=entity, kind=kind, template_key=tpl_key, template_version=tpl_ver, config_sha256=cfg_sha)
        .order_by("-created_at", "-id")
        .first()
    )
    if not latest:
        raise BusinessError("请先加载当前版本与配置的样张 PDF 预览，再点击确认核对。", code="preview_required", http_status=409)
    if provided_sha != latest.preview_pdf_sha256:
        raise BusinessError("当前展示的预览 PDF 与最新正式配置不一致，请重新加载预览。", code="preview_mismatch", http_status=409)

    latest.confirmed_by = user
    latest.confirmed_at = timezone.now()
    latest.save(update_fields=["confirmed_by", "confirmed_at"])
    return latest


def assert_direct_signoff_preview_confirmed(entity: LegalEntity, kind: str, user, preview_pdf_sha256: str = "") -> "TemplateSignoffPreview":
    """签收门禁：严格校验当前主体、当前版本、当前正式配置哈希与当前负责人的样张预览确认记录。"""
    from apps.contracts.models import ContractRevision
    from apps.quotations.pdf import TEMPLATE_VERSION

    from .models import TemplateSignoffPreview

    if kind == TemplateSignoffPreview.CONTRACT:
        tpl_key = "CONTRACT"
        tpl_ver = ContractRevision.TEMPLATE_VERSION
        cfg_sha = entity.contract_signoff_config_sha256()
        label = "合同模板"
    else:
        kind = TemplateSignoffPreview.QUOTE
        tpl_key = entity.template_key
        tpl_ver = TEMPLATE_VERSION
        cfg_sha = entity.signoff_config_sha256()
        label = "报价模板"

    qs = TemplateSignoffPreview.objects.filter(
        entity=entity,
        kind=kind,
        template_key=tpl_key,
        template_version=tpl_ver,
        config_sha256=cfg_sha,
        confirmed_by=user,
        confirmed_at__isnull=False,
    ).order_by("-confirmed_at", "-id")
    rec = qs.first()
    if not rec:
        raise BusinessError(
            f"请先由当前负责人在页面内加载并确认核对当前版本（{tpl_ver}）的{label}样张 PDF，再执行签收。",
            code="preview_required",
            http_status=409,
        )
    if preview_pdf_sha256 and preview_pdf_sha256.strip() != rec.preview_pdf_sha256:
        raise BusinessError("提交的预览 PDF 哈希与当前确认记录不一致，请重新核对预览。", code="preview_mismatch", http_status=409)
    return rec


QUOTE_SIGNOFF_CHECKLIST = (
    "公司抬头（中英文名称、地址、联系方式）",
    "Logo 显示位置与清晰度",
    "税率与含税/未税金额计算及大写",
    "默认商务条款与页脚说明",
    "多行分页效果与页码显示",
)

CONTRACT_SIGNOFF_CHECKLIST = (
    "合同主体信息（卖方名称、税号、开户行/账号）",
    "产品明细与含税总额、大写金额",
    "交货与验收条款、付款与质保金条款",
    "违约责任、争议解决及其他约定",
    "双方签字盖章栏与页脚版本信息",
)


def validate_signoff_checklist(checklist, kind: str) -> list[str]:
    """服务端校验初始/重签核对清单：必须完整勾选全部必需项，不接受空清单或残缺清单。"""
    from .models import TemplateSignoffPreview

    required = CONTRACT_SIGNOFF_CHECKLIST if kind == TemplateSignoffPreview.CONTRACT else QUOTE_SIGNOFF_CHECKLIST
    if isinstance(checklist, list):
        checked = {str(x).strip() for x in checklist if isinstance(x, str) and str(x).strip()}
    elif isinstance(checklist, dict):
        checked = {str(k).strip() for k, v in checklist.items() if v}
    else:
        checked = set()
    missing = [item for item in required if item not in checked]
    if missing:
        raise BusinessError(
            f"请完整勾选全部核对清单项后再签收（尚缺 {len(missing)} 项：{missing[0]}）。",
            code="checklist_incomplete",
            http_status=400,
        )
    return list(required)
