# R02-04/07：统一业务字典 + 初始种子（行业/主机类型建议值；供货产品类型 11 项为需求原文固定词）。
from django.db import migrations, models

SEED = {
    "INDUSTRY": ["港口", "电厂", "钢厂", "矿山", "水泥", "其他"],
    "MACHINE_TYPE": ["斗轮机", "皮带输送机", "圆堆", "堆取料机", "卸船机", "起重机", "其他"],
    "SUPPLY_TYPE": ["制动器", "夹轨器", "夹轮器", "电缆卷筒", "卷筒电缆", "托令系统", "拖链系统", "托令电缆", "拖链电缆", "集电滑环", "备件"],
}


def normalize(name):
    return (name or "").strip()


def seed(apps, schema_editor):
    BusinessOption = apps.get_model("organizations", "BusinessOption")
    for kind, names in SEED.items():
        for i, name in enumerate(names):
            BusinessOption.objects.get_or_create(kind=kind, normalized_name=normalize(name), defaults={"name": name, "sort": i + 1})


class Migration(migrations.Migration):

    dependencies = [
        ("organizations", "0005_r02_prefix_sender_docseq"),
    ]

    operations = [
        migrations.CreateModel(
            name="BusinessOption",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("INDUSTRY", "行业"), ("MACHINE_TYPE", "主机类型"), ("SUPPLY_TYPE", "供货产品类型")], db_index=True, max_length=20)),
                ("name", models.CharField(max_length=60)),
                ("normalized_name", models.CharField(db_index=True, editable=False, max_length=60)),
                ("sort", models.IntegerField(default=0)),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["kind", "sort", "id"]},
        ),
        migrations.AddConstraint(
            model_name="businessoption",
            constraint=models.UniqueConstraint(fields=("kind", "normalized_name"), name="uniq_bizopt_kind_name"),
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
