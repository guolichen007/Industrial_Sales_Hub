# R02-06/07：客户业绩表（实际客户快照 + 客户/项目名称公开授权）+ 实际交付明细行
import decimal

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("performances", "0004_rc3_g4_updated_by"),
        ("contracts", "0003_r02_internal_code_supply_contract"),
        ("organizations", "0006_r02_business_options"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="performance",
            name="customer_name",
            field=models.CharField(blank=True, max_length=150, verbose_name="实际客户名称"),
        ),
        migrations.AddField(
            model_name="performance",
            name="public_customer_name_authorized",
            field=models.BooleanField(default=False, verbose_name="客户名称已获授权公开"),
        ),
        migrations.AddField(
            model_name="performance",
            name="public_project_name_authorized",
            field=models.BooleanField(default=False, verbose_name="项目名称已获授权公开"),
        ),
        migrations.CreateModel(
            name="PerformanceItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("supply_type", models.CharField(blank=True, max_length=60, verbose_name="供货产品类型")),
                ("name", models.CharField(blank=True, max_length=120, verbose_name="产品名称")),
                ("model", models.CharField(blank=True, max_length=80, verbose_name="型号")),
                ("spec", models.CharField(blank=True, max_length=200, verbose_name="规格/说明")),
                ("qty", models.DecimalField(decimal_places=3, max_digits=14, verbose_name="实际交付数量")),
                ("unit", models.CharField(default="台", max_length=10, verbose_name="单位")),
                ("actual_delivery_date", models.DateField(blank=True, null=True, verbose_name="实际交付日期")),
                ("batch_note", models.CharField(blank=True, max_length=200, verbose_name="批次说明")),
                ("adjust_reason", models.CharField(blank=True, max_length=300, verbose_name="数量调整理由")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("performance", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="items", to="performances.performance")),
                ("source_order_line", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="performance_items", to="contracts.ordersupplyline")),
                ("supply_option", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="organizations.businessoption")),
            ],
            options={"ordering": ["actual_delivery_date", "id"]},
        ),
    ]
