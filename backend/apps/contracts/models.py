from django.conf import settings
from django.db import models
from django.db.models import Q


def normalize_order_ref(ref: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFKC", ref or "")
    return "".join(s.split()).upper()


class OrderConfirmation(models.Model):
    """合同/订单确认记录：业绩归集的唯一受控入口。DRAFT → CONFIRMED → REVOKED"""

    BASIS = [("CONTRACT", "合同"), ("ORDER", "订单"), ("LEADER", "负责人确认")]
    STATUS = [("DRAFT", "待确认"), ("CONFIRMED", "已确认"), ("REVOKED", "已撤销")]

    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="orders")
    quote = models.ForeignKey("quotations.Quote", null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    quote_revision = models.ForeignKey("quotations.QuoteRevision", null=True, blank=True, on_delete=models.PROTECT, related_name="orders")  # 绑定已冻结版本
    legal_entity = models.ForeignKey("organizations.LegalEntity", on_delete=models.PROTECT, related_name="orders")
    customer = models.ForeignKey("organizations.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    basis = models.CharField("确认依据", max_length=10, choices=BASIS)
    order_ref = models.CharField("合同/订单号", max_length=60, blank=True)  # R02-05：外部号可空；空显示“无外部编号”，不生成虚假合同号
    order_ref_norm = models.CharField(max_length=60, blank=True, editable=False, db_index=True)  # 去空白/全半角/大小写后的唯一键
    internal_code = models.CharField("内部编号", max_length=40, unique=True, null=True, blank=True, editable=False)  # R02-05：OC-主体-年-流水，服务端生成、不可变
    idempotency_fingerprint = models.CharField(max_length=64, blank=True, editable=False)
    signed_on = models.DateField("签订日期", null=True, blank=True)
    contract_amount = models.DecimalField("合同金额(含税)", max_digits=16, decimal_places=2, null=True, blank=True)
    # R03-04：合同一览表增量字段（付款方式/交货期/实际发货日期/备货单号/差额说明/草稿乐观锁）
    payment_terms = models.TextField("付款方式", blank=True)
    delivery_terms = models.CharField("交货期", max_length=200, blank=True)
    shipped_on = models.DateField("实际发货日期", null=True, blank=True)
    stock_prep_ref = models.CharField("备货单号", max_length=80, blank=True)
    amount_diff_reason = models.CharField("明细与合同额差异原因", max_length=300, blank=True)
    lock_version = models.PositiveIntegerField(default=0)
    product_summary = models.CharField("供货产品", max_length=200, blank=True)
    reason = models.TextField("确认说明/理由", blank=True)  # R02-05：无号单据必填依据说明（纸质合同/邮件订单/负责人确认）
    status = models.CharField(max_length=10, choices=STATUS, default="DRAFT")
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    # R02-09：合同文档确认绑定（一对零/一；一个合同文档只能确认一次；绑定签署时的具体版本）
    contract_document = models.ForeignKey("contracts.ContractDocument", null=True, blank=True, on_delete=models.SET_NULL, related_name="order_confirmations")
    contract_revision = models.ForeignKey("contracts.ContractRevision", null=True, blank=True, on_delete=models.SET_NULL, related_name="order_confirmations")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            # 同一出具主体下，未撤销的合同/订单号不得重复
            models.UniqueConstraint(
                fields=["legal_entity", "order_ref_norm"],
                condition=Q(~Q(status="REVOKED") & ~Q(order_ref_norm="")),
                name="uniq_active_order_ref_norm",
            ),
            # R02-09：一个合同文档只能确认一次（撤销后合同取消保护由服务层判定）
            models.UniqueConstraint(
                fields=["contract_document"],
                condition=Q(~Q(status="REVOKED") & Q(contract_document__isnull=False)),
                name="uniq_active_order_contract_doc",
            ),
        ]

    def save(self, *a, **kw):
        self.order_ref = (self.order_ref or "").strip()
        self.order_ref_norm = normalize_order_ref(self.order_ref)
        super().save(*a, **kw)


class OrderSupplyLine(models.Model):
    """R02-07：订单结构化供货行（类型/型号/名称快照 + 数量 + 单位）。
    与报价行解耦：确认时复制或手工录入；字典改名不重写历史快照。"""

    order = models.ForeignKey(OrderConfirmation, on_delete=models.CASCADE, related_name="supply_lines")
    sort = models.IntegerField(default=0)
    product = models.ForeignKey("products.Product", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    supply_option = models.ForeignKey("organizations.BusinessOption", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # 字典关联（可选）
    supply_type = models.CharField("供货产品类型", max_length=60, blank=True)  # 快照名称
    name = models.CharField("产品名称", max_length=120, blank=True)
    model = models.CharField("型号", max_length=80, blank=True)
    spec = models.CharField("规格/说明", max_length=200, blank=True)
    qty = models.DecimalField("数量", max_digits=14, decimal_places=3)
    unit = models.CharField("单位", max_length=10, default="台")
    # R03-04：供货行价格快照（最终含税单价；历史记录保持 NULL，不填 0）
    unit_price = models.DecimalField("含税单价", max_digits=14, decimal_places=2, null=True, blank=True)
    tax_rate = models.DecimalField("税率", max_digits=5, decimal_places=4, null=True, blank=True)
    line_net = models.DecimalField("未税金额", max_digits=16, decimal_places=2, null=True, blank=True)
    line_tax = models.DecimalField("税额", max_digits=16, decimal_places=2, null=True, blank=True)
    line_gross = models.DecimalField("含税金额", max_digits=16, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["sort", "id"]


class PaymentEntry(models.Model):
    """R02-08：实际回款（预付款/其他回款/质保金到账/退款）。仅已确认有效订单可记录；
    修改/撤销追加反向凭证与原由，不物理删除；同订单凭据号唯一。"""

    KINDS = [("ADVANCE", "预付款"), ("RECEIPT", "其他回款"), ("RETENTION_RECEIPT", "质保金到账"), ("REFUND", "退款")]

    order = models.ForeignKey(OrderConfirmation, on_delete=models.PROTECT, related_name="payments")
    kind = models.CharField("类型", max_length=20, choices=KINDS)
    amount = models.DecimalField("金额", max_digits=16, decimal_places=2)
    currency = models.CharField("币种", max_length=8, default="CNY")
    received_on = models.DateField("实际到账日期")
    receipt_ref = models.CharField("凭据号", max_length=80, blank=True)
    receipt_ref_norm = models.CharField(max_length=80, blank=True, editable=False, db_index=True)
    note_private = models.TextField("内部备注", blank=True)
    over_reason = models.CharField("超收例外说明", max_length=300, blank=True)
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    retention_plan = models.ForeignKey("contracts.RetentionPlan", null=True, blank=True, on_delete=models.SET_NULL, related_name="receipts")
    void = models.BooleanField("已冲销", default=False)
    is_reversal = models.BooleanField("反向凭证", default=False)
    reversal_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="reversals")
    reverse_reason = models.CharField("冲销原因", max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **kw):
        self.receipt_ref_norm = normalize_order_ref(self.receipt_ref)
        super().save(*a, **kw)

    class Meta:
        ordering = ["-received_on", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "receipt_ref_norm"],
                condition=Q(~Q(void=True) & ~Q(receipt_ref_norm="") & Q(is_reversal=False)),
                name="uniq_active_payment_receipt_ref",
            )
        ]


class InvoiceEntry(models.Model):
    """R02-08：开票记录（与回款严格分开统计；冲红=追加反向凭证，不物理删除）。"""

    KINDS = [("VAT", "增值税发票"), ("OTHER", "其他票据")]

    order = models.ForeignKey(OrderConfirmation, on_delete=models.PROTECT, related_name="invoices")
    kind = models.CharField("票据类型", max_length=10, choices=KINDS)
    invoice_number = models.CharField("发票/票据号", max_length=80, blank=True)
    invoice_number_norm = models.CharField(max_length=80, blank=True, editable=False, db_index=True)
    issued_on = models.DateField("开票日期")
    gross_amount = models.DecimalField("开票金额", max_digits=16, decimal_places=2)
    note_private = models.TextField("内部备注", blank=True)
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    void = models.BooleanField("已冲红", default=False)
    is_reversal = models.BooleanField("红字票据", default=False)
    reversal_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="reversals")
    reverse_reason = models.CharField("冲红原因", max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **kw):
        self.invoice_number_norm = normalize_order_ref(self.invoice_number)
        super().save(*a, **kw)

    class Meta:
        ordering = ["-issued_on", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "invoice_number_norm"],
                condition=Q(~Q(void=True) & ~Q(invoice_number_norm="") & Q(is_reversal=False)),
                name="uniq_active_invoice_number",
            )
        ]


class RetentionPlan(models.Model):
    """R02-08：质保金计划。默认一合同一计划；多计划（多到期段）合计不超过应收基数；
    合同金额变更不静默重写历史计划——调整=新增版本并 supersede 旧计划（保留历史与原因）。"""

    STATUS = [("ACTIVE", "生效中"), ("CLOSED", "已收清"), ("SUPERSEDED", "已被新计划替代")]

    order = models.ForeignKey(OrderConfirmation, on_delete=models.PROTECT, related_name="retention_plans")
    ratio = models.DecimalField("质保金比例", max_digits=5, decimal_places=4, default=0)
    basis_gross = models.DecimalField("计算基数（合同含税金额）", max_digits=16, decimal_places=2)
    amount = models.DecimalField("计划质保金额", max_digits=16, decimal_places=2)
    manual_amount = models.BooleanField("协议确定金额", default=False)
    diff_note = models.CharField("差异原因", max_length=300, blank=True)
    due_on = models.DateField("到期日", null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="ACTIVE")
    version = models.PositiveIntegerField(default=1)
    superseded_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            # P4.1：同一合同的计划版本号唯一（版本号 = 历史最大 + 1，约束兜底并发）
            models.UniqueConstraint(fields=["order", "version"], name="uniq_retention_plan_version"),
        ]


class ContractDocument(models.Model):
    """R02-09：工业品通用合同文档（草稿 → 正式生成 → 签署登记 → 订单确认 → 履约）。
    生成/预览/下载不创建业绩、不改项目状态、不建回款；正式签订需人工登记。"""

    STATUS = [("DRAFT", "草稿"), ("GENERATED", "已生成"), ("SIGNED", "已签署"), ("CANCELLED", "已取消")]

    internal_code = models.CharField("合同编号", max_length=40, unique=True, editable=False)  # CT-主体-年-流水
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="contract_documents")  # 合同要求真实项目
    legal_entity = models.ForeignKey("organizations.LegalEntity", on_delete=models.PROTECT, related_name="contract_documents")
    customer = models.ForeignKey("organizations.Account", on_delete=models.PROTECT, related_name="contract_documents")
    recipient_contact = models.ForeignKey("organizations.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    source_quote_revision = models.ForeignKey("quotations.QuoteRevision", null=True, blank=True, on_delete=models.SET_NULL, related_name="contract_documents")  # 可选冻结正式报价版本
    title = models.CharField("合同标题", max_length=150, default="工业产品购销合同")
    status = models.CharField(max_length=10, choices=STATUS, default="DRAFT")
    current_revision = models.ForeignKey("contracts.ContractRevision", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    external_ref = models.CharField("外部合同号", max_length=60, blank=True)  # 可空
    external_ref_norm = models.CharField(max_length=60, blank=True, editable=False, db_index=True)
    signed_on = models.DateField("签订日期", null=True, blank=True)
    signing_note = models.TextField("签署依据说明", blank=True)  # 实际签署文件或合法依据（测试用虚构）
    signing_attachment_key = models.CharField(max_length=200, blank=True)
    signing_attachment_name = models.CharField(max_length=200, blank=True)
    signing_attachment_sha256 = models.CharField(max_length=64, blank=True)
    cancelled_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            # 同一主体下未取消文档的外部合同号不得重复（空号不参与去重）
            models.UniqueConstraint(
                fields=["legal_entity", "external_ref_norm"],
                condition=Q(~Q(status="CANCELLED") & ~Q(external_ref_norm="")),
                name="uniq_active_contract_external_ref",
            )
        ]

    def save(self, *a, **kw):
        self.external_ref = (self.external_ref or "").strip()
        self.external_ref_norm = normalize_order_ref(self.external_ref)
        super().save(*a, **kw)


class ContractRevision(models.Model):
    """合同版本：DRAFT 可编辑；GENERATED 冻结（快照+PDF+哈希）。签署后修改需新版本。"""

    DRAFT, GENERATED = "DRAFT", "GENERATED"
    TEMPLATE_VERSION = "2026.12-r1"

    document = models.ForeignKey(ContractDocument, on_delete=models.CASCADE, related_name="revisions")
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=[(DRAFT, "草稿"), (GENERATED, "已生成")], default=DRAFT)
    lock_version = models.PositiveIntegerField(default=0)  # 乐观锁
    template_version = models.CharField(max_length=20, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)  # 冻结快照（schema 1）
    snapshot_sha256 = models.CharField(max_length=64, blank=True)
    pdf_storage_key = models.CharField(max_length=200, blank=True)
    pdf_sha256 = models.CharField(max_length=64, blank=True)
    pdf_size = models.PositiveIntegerField(default=0)
    # 通用商务条款（可编辑、可复用经批准模板；真实法律条款由公司授权人员确认）
    delivery_terms = models.CharField("交货期", max_length=200, blank=True)
    delivery_place = models.CharField("交货地点", max_length=200, blank=True)
    transport_terms = models.CharField("运输/交付方式", max_length=200, blank=True)
    quality_terms = models.CharField("质量标准", max_length=200, blank=True)
    acceptance_terms = models.CharField("验收条款", max_length=200, blank=True)
    warranty_terms = models.CharField("质保期", max_length=100, blank=True)
    after_sales_terms = models.CharField("售后服务", max_length=200, blank=True)
    payment_terms = models.CharField("付款安排", max_length=300, blank=True)
    retention_terms = models.CharField("质保金条款", max_length=200, blank=True)
    invoice_terms = models.CharField("发票条款", max_length=200, blank=True)
    breach_terms = models.TextField("违约责任（公司确认后填写）", blank=True)
    dispute_terms = models.TextField("争议解决（公司确认后填写）", blank=True)
    other_terms = models.TextField("其他条款", blank=True)
    remark = models.TextField("内部备注", blank=True)
    signed_place = models.CharField("签订地点", max_length=100, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    generated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    generated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["version"]
        constraints = [models.UniqueConstraint(fields=["document", "version"], name="uniq_contract_rev_version")]


class ContractLine(models.Model):
    """合同明细行：产品信息加入时复制（与产品库/报价解耦）；金额由后端统一计算。"""

    revision = models.ForeignKey(ContractRevision, on_delete=models.CASCADE, related_name="lines")
    sort = models.IntegerField(default=0)
    product = models.ForeignKey("products.Product", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    supply_option = models.ForeignKey("organizations.BusinessOption", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    supply_type = models.CharField("供货产品类型", max_length=60, blank=True)
    name = models.CharField("产品名称", max_length=120, blank=True)
    model = models.CharField("型号", max_length=80, blank=True)
    spec = models.CharField("规格/技术说明", max_length=200, blank=True)
    unit = models.CharField(max_length=10, default="台")
    qty = models.DecimalField("数量", max_digits=14, decimal_places=3)
    unit_price = models.DecimalField("含税单价", max_digits=14, decimal_places=2)  # GROSS_FINAL_V1：最终含税单价
    tax_rate = models.DecimalField("税率", max_digits=5, decimal_places=4, default=0)
    line_gross = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    line_net = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    line_tax = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    remark = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["sort", "id"]
