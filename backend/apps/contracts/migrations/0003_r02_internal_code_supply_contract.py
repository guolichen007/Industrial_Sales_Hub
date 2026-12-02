# R02-05/07/09：内部编号（OC-主体-年-流水，服务端唯一不可变）+ 结构化供货行 + 合同文档生命周期模型
import decimal

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def backfill_internal_codes(apps, schema_editor):
    """已存在确认记录回填内部编号；同时按（主体，年度）接续 DocumentSequence，未来编号不冲突。"""
    from django.utils import timezone

    OrderConfirmation = apps.get_model("contracts", "OrderConfirmation")
    DocumentSequence = apps.get_model("organizations", "DocumentSequence")
    groups = {}
    for o in OrderConfirmation.objects.select_related("legal_entity").order_by("id"):
        if o.internal_code:
            continue
        ent = o.legal_entity
        year = timezone.localdate(o.created_at).year
        key = (ent.id, year)
        if key not in groups:
            seq, _ = DocumentSequence.objects.get_or_create(doc_kind="ORDER", legal_entity_id=ent.id, year=year)
            groups[key] = seq
        else:
            seq = groups[key]
        seq.value += 1
        seq.save(update_fields=["value"])
        o.internal_code = f"OC-{(ent.code or 'OC').strip().upper()}-{year}-{seq.value:05d}"
        o.save(update_fields=["internal_code"])


class Migration(migrations.Migration):

    dependencies = [
        ("contracts", "0002_v21_order_ref_norm_and_revision"),
        ("organizations", "0006_r02_business_options"),
        ("products", "0002_r02_supply_type"),
        ("projects", "0001_initial"),
        ("quotations", "0007_r02_gross_sender"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="orderconfirmation",
            name="internal_code",
            field=models.CharField(blank=True, editable=False, max_length=40, null=True, unique=True, verbose_name="内部编号"),
        ),
        migrations.CreateModel(
            name="OrderSupplyLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sort", models.IntegerField(default=0)),
                ("supply_type", models.CharField(blank=True, max_length=60, verbose_name="供货产品类型")),
                ("name", models.CharField(blank=True, max_length=120, verbose_name="产品名称")),
                ("model", models.CharField(blank=True, max_length=80, verbose_name="型号")),
                ("spec", models.CharField(blank=True, max_length=200, verbose_name="规格/说明")),
                ("qty", models.DecimalField(decimal_places=3, max_digits=14, verbose_name="数量")),
                ("unit", models.CharField(default="台", max_length=10, verbose_name="单位")),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="supply_lines", to="contracts.orderconfirmation")),
                ("product", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="products.product")),
                ("supply_option", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="organizations.businessoption")),
            ],
            options={"ordering": ["sort", "id"]},
        ),
        migrations.CreateModel(
            name="ContractDocument",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("internal_code", models.CharField(editable=False, max_length=40, unique=True, verbose_name="合同编号")),
                ("title", models.CharField(default="工业产品购销合同", max_length=150, verbose_name="合同标题")),
                ("status", models.CharField(choices=[("DRAFT", "草稿"), ("GENERATED", "已生成"), ("SIGNED", "已签署"), ("CANCELLED", "已取消")], default="DRAFT", max_length=10)),
                ("external_ref", models.CharField(blank=True, max_length=60, verbose_name="外部合同号")),
                ("external_ref_norm", models.CharField(blank=True, db_index=True, editable=False, max_length=60)),
                ("signed_on", models.DateField(blank=True, null=True, verbose_name="签订日期")),
                ("signing_note", models.TextField(blank=True, verbose_name="签署依据说明")),
                ("signing_attachment_key", models.CharField(blank=True, max_length=200)),
                ("signing_attachment_name", models.CharField(blank=True, max_length=200)),
                ("signing_attachment_sha256", models.CharField(blank=True, max_length=64)),
                ("cancelled_reason", models.CharField(blank=True, max_length=300)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("customer", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="contract_documents", to="organizations.account")),
                ("legal_entity", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="contract_documents", to="organizations.legalentity")),
                ("project", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="contract_documents", to="projects.project")),
                ("recipient_contact", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="organizations.contact")),
                ("source_quote_revision", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="contract_documents", to="quotations.quoterevision")),
            ],
            options={"ordering": ["-id"]},
        ),
        migrations.CreateModel(
            name="ContractRevision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.PositiveIntegerField()),
                ("status", models.CharField(choices=[("DRAFT", "草稿"), ("GENERATED", "已生成")], default="DRAFT", max_length=10)),
                ("lock_version", models.PositiveIntegerField(default=0)),
                ("template_version", models.CharField(blank=True, max_length=20)),
                ("snapshot", models.JSONField(blank=True, default=dict)),
                ("snapshot_sha256", models.CharField(blank=True, max_length=64)),
                ("pdf_storage_key", models.CharField(blank=True, max_length=200)),
                ("pdf_sha256", models.CharField(blank=True, max_length=64)),
                ("pdf_size", models.PositiveIntegerField(default=0)),
                ("delivery_terms", models.CharField(blank=True, max_length=200, verbose_name="交货期")),
                ("delivery_place", models.CharField(blank=True, max_length=200, verbose_name="交货地点")),
                ("transport_terms", models.CharField(blank=True, max_length=200, verbose_name="运输/交付方式")),
                ("quality_terms", models.CharField(blank=True, max_length=200, verbose_name="质量标准")),
                ("acceptance_terms", models.CharField(blank=True, max_length=200, verbose_name="验收条款")),
                ("warranty_terms", models.CharField(blank=True, max_length=100, verbose_name="质保期")),
                ("after_sales_terms", models.CharField(blank=True, max_length=200, verbose_name="售后服务")),
                ("payment_terms", models.CharField(blank=True, max_length=300, verbose_name="付款安排")),
                ("retention_terms", models.CharField(blank=True, max_length=200, verbose_name="质保金条款")),
                ("invoice_terms", models.CharField(blank=True, max_length=200, verbose_name="发票条款")),
                ("breach_terms", models.TextField(blank=True, verbose_name="违约责任（公司确认后填写）")),
                ("dispute_terms", models.TextField(blank=True, verbose_name="争议解决（公司确认后填写）")),
                ("other_terms", models.TextField(blank=True, verbose_name="其他条款")),
                ("remark", models.TextField(blank=True, verbose_name="内部备注")),
                ("signed_place", models.CharField(blank=True, max_length=100, verbose_name="签订地点")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("generated_at", models.DateTimeField(blank=True, null=True)),
                ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("document", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="revisions", to="contracts.contractdocument")),
                ("generated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["version"]},
        ),
        migrations.CreateModel(
            name="ContractLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sort", models.IntegerField(default=0)),
                ("supply_type", models.CharField(blank=True, max_length=60, verbose_name="供货产品类型")),
                ("name", models.CharField(blank=True, max_length=120, verbose_name="产品名称")),
                ("model", models.CharField(blank=True, max_length=80, verbose_name="型号")),
                ("spec", models.CharField(blank=True, max_length=200, verbose_name="规格/技术说明")),
                ("unit", models.CharField(default="台", max_length=10)),
                ("qty", models.DecimalField(decimal_places=3, max_digits=14, verbose_name="数量")),
                ("unit_price", models.DecimalField(decimal_places=2, max_digits=14, verbose_name="含税单价")),
                ("tax_rate", models.DecimalField(decimal_places=4, default=decimal.Decimal("0"), max_digits=5, verbose_name="税率")),
                ("line_gross", models.DecimalField(decimal_places=2, default=decimal.Decimal("0"), max_digits=16)),
                ("line_net", models.DecimalField(decimal_places=2, default=decimal.Decimal("0"), max_digits=16)),
                ("line_tax", models.DecimalField(decimal_places=2, default=decimal.Decimal("0"), max_digits=16)),
                ("remark", models.CharField(blank=True, max_length=200)),
                ("product", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="products.product")),
                ("revision", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="lines", to="contracts.contractrevision")),
                ("supply_option", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="organizations.businessoption")),
            ],
            options={"ordering": ["sort", "id"]},
        ),
        migrations.AddField(
            model_name="contractdocument",
            name="current_revision",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="contracts.contractrevision"),
        ),
        migrations.AddField(
            model_name="orderconfirmation",
            name="contract_document",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="order_confirmations", to="contracts.contractdocument"),
        ),
        migrations.AddField(
            model_name="orderconfirmation",
            name="contract_revision",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="order_confirmations", to="contracts.contractrevision"),
        ),
        migrations.AddConstraint(
            model_name="contractdocument",
            constraint=models.UniqueConstraint(condition=models.Q(models.Q(models.Q(("status", "CANCELLED"), _negated=True), models.Q(("external_ref_norm", ""), _negated=True))), fields=("legal_entity", "external_ref_norm"), name="uniq_active_contract_external_ref"),
        ),
        migrations.AddConstraint(
            model_name="contractrevision",
            constraint=models.UniqueConstraint(fields=("document", "version"), name="uniq_contract_rev_version"),
        ),
        migrations.AddConstraint(
            model_name="orderconfirmation",
            constraint=models.UniqueConstraint(condition=models.Q(models.Q(models.Q(("status", "REVOKED"), _negated=True), ("contract_document__isnull", False))), fields=("contract_document",), name="uniq_active_order_contract_doc"),
        ),
        migrations.RunPython(backfill_internal_codes, migrations.RunPython.noop),
    ]
