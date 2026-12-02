# R02-03：最终含税定价策略 + 对外发件人。
# 新记录默认 GROSS_FINAL_V1；历史版本全部标 LEGACY（旧快照原样读取，不重算）。
from django.db import migrations, models


def backfill_legacy(apps, schema_editor):
    apps.get_model("quotations", "QuoteRevision").objects.all().update(pricing_policy="LEGACY")


class Migration(migrations.Migration):

    dependencies = [
        ("quotations", "0006_r02_quote_project_nullable"),
    ]

    operations = [
        migrations.AddField(
            model_name="quoterevision",
            name="pricing_policy",
            field=models.CharField(default="GROSS_FINAL_V1", max_length=16),
        ),
        migrations.RunPython(backfill_legacy, migrations.RunPython.noop),
        migrations.AddField(
            model_name="quoterevision",
            name="sender_email",
            field=models.CharField(blank=True, max_length=100, verbose_name="发件人邮箱"),
        ),
        migrations.AddField(
            model_name="quoterevision",
            name="sender_name",
            field=models.CharField(blank=True, max_length=50, verbose_name="发件人姓名"),
        ),
        migrations.AddField(
            model_name="quoterevision",
            name="sender_phone",
            field=models.CharField(blank=True, max_length=60, verbose_name="发件人电话"),
        ),
    ]
