# R02-08：财务执行明细（回款/开票/质保金计划）+ 冲销反向凭证
import decimal

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("contracts", "0003_r02_internal_code_supply_contract"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RetentionPlan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("ratio", models.DecimalField(decimal_places=4, default=decimal.Decimal("0"), max_digits=5, verbose_name="质保金比例")),
                ("basis_gross", models.DecimalField(decimal_places=2, max_digits=16, verbose_name="计算基数（合同含税金额）")),
                ("amount", models.DecimalField(decimal_places=2, max_digits=16, verbose_name="计划质保金额")),
                ("manual_amount", models.BooleanField(default=False, verbose_name="协议确定金额")),
                ("diff_note", models.CharField(blank=True, max_length=300, verbose_name="差异原因")),
                ("due_on", models.DateField(blank=True, null=True, verbose_name="到期日")),
                ("status", models.CharField(choices=[("ACTIVE", "生效中"), ("CLOSED", "已收清"), ("SUPERSEDED", "已被新计划替代")], default="ACTIVE", max_length=12)),
                ("version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="retention_plans", to="contracts.orderconfirmation")),
                ("superseded_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="contracts.retentionplan")),
            ],
            options={"ordering": ["-id"]},
        ),
        migrations.CreateModel(
            name="PaymentEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("ADVANCE", "预付款"), ("RECEIPT", "其他回款"), ("RETENTION_RECEIPT", "质保金到账"), ("REFUND", "退款")], max_length=20, verbose_name="类型")),
                ("amount", models.DecimalField(decimal_places=2, max_digits=16, verbose_name="金额")),
                ("currency", models.CharField(default="CNY", max_length=8, verbose_name="币种")),
                ("received_on", models.DateField(verbose_name="实际到账日期")),
                ("receipt_ref", models.CharField(blank=True, max_length=80, verbose_name="凭据号")),
                ("receipt_ref_norm", models.CharField(blank=True, db_index=True, editable=False, max_length=80)),
                ("note_private", models.TextField(blank=True, verbose_name="内部备注")),
                ("over_reason", models.CharField(blank=True, max_length=300, verbose_name="超收例外说明")),
                ("idempotency_key", models.CharField(blank=True, max_length=64, null=True, unique=True)),
                ("void", models.BooleanField(default=False, verbose_name="已冲销")),
                ("is_reversal", models.BooleanField(default=False, verbose_name="反向凭证")),
                ("reverse_reason", models.CharField(blank=True, max_length=300, verbose_name="冲销原因")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payments", to="contracts.orderconfirmation")),
                ("retention_plan", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="receipts", to="contracts.retentionplan")),
                ("reversal_of", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="reversals", to="contracts.paymententry")),
            ],
            options={"ordering": ["-received_on", "-id"]},
        ),
        migrations.CreateModel(
            name="InvoiceEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("VAT", "增值税发票"), ("OTHER", "其他票据")], max_length=10, verbose_name="票据类型")),
                ("invoice_number", models.CharField(blank=True, max_length=80, verbose_name="发票/票据号")),
                ("invoice_number_norm", models.CharField(blank=True, db_index=True, editable=False, max_length=80)),
                ("issued_on", models.DateField(verbose_name="开票日期")),
                ("gross_amount", models.DecimalField(decimal_places=2, max_digits=16, verbose_name="开票金额")),
                ("note_private", models.TextField(blank=True, verbose_name="内部备注")),
                ("idempotency_key", models.CharField(blank=True, max_length=64, null=True, unique=True)),
                ("void", models.BooleanField(default=False, verbose_name="已冲红")),
                ("is_reversal", models.BooleanField(default=False, verbose_name="红字票据")),
                ("reverse_reason", models.CharField(blank=True, max_length=300, verbose_name="冲红原因")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoices", to="contracts.orderconfirmation")),
                ("reversal_of", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="reversals", to="contracts.invoiceentry")),
            ],
            options={"ordering": ["-issued_on", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="paymententry",
            constraint=models.UniqueConstraint(condition=models.Q(models.Q(models.Q(("void", True), _negated=True), models.Q(("receipt_ref_norm", ""), _negated=True), ("is_reversal", False))), fields=("order", "receipt_ref_norm"), name="uniq_active_payment_receipt_ref"),
        ),
        migrations.AddConstraint(
            model_name="invoiceentry",
            constraint=models.UniqueConstraint(condition=models.Q(models.Q(models.Q(("void", True), _negated=True), models.Q(("invoice_number_norm", ""), _negated=True), ("is_reversal", False))), fields=("order", "invoice_number_norm"), name="uniq_active_invoice_number"),
        ),
    ]
