# R13.1：主体正式印章（stamp_key/stamp_sha256）+ 产品品牌字典（BRAND）预置。
from django.db import migrations, models


def seed_brands(apps, schema_editor):
    BusinessOption = apps.get_model("organizations", "BusinessOption")
    for idx, name in enumerate(["Bolenteck", "Field", "Kelad"], 1):
        BusinessOption.objects.get_or_create(
            kind="BRAND",
            normalized_name=name.lower(),
            defaults={"name": name, "meta": {}, "sort": idx, "active": True},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("organizations", "0012_r12_ux_business_options"),
    ]

    operations = [
        migrations.AddField(
            model_name="legalentity",
            name="stamp_key",
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name="legalentity",
            name="stamp_sha256",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AlterField(
            model_name="businessoption",
            name="kind",
            field=models.CharField(
                choices=[
                    ("INDUSTRY", "行业"),
                    ("MACHINE_TYPE", "主机类型"),
                    ("SUPPLY_TYPE", "供货产品类型"),
                    ("REGION", "地区"),
                    ("DELIVERY_TERM", "交货期"),
                    ("WARRANTY_TERM", "质保期"),
                    ("PAYMENT_TERM", "付款方式"),
                    ("SENDER", "发件人"),
                    ("UNIT", "常用单位"),
                    ("PARAM_LABEL", "常用参数"),
                    ("BRAND", "产品品牌"),
                ],
                db_index=True,
                max_length=20,
            ),
        ),
        migrations.RunPython(seed_brands, migrations.RunPython.noop),
    ]
