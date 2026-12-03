# P4.1：质保金计划版本唯一约束。
# 数据迁移：仅对存在版本冲突的合同，按创建顺序（id）重排该合同全部计划版本号（保留相对先后），
# 随后添加 (order, version) 唯一约束。无冲突数据保持不变。
from django.db import migrations, models


def dedupe_versions(apps, schema_editor):
    RetentionPlan = apps.get_model("contracts", "RetentionPlan")
    for order_id in RetentionPlan.objects.values_list("order_id", flat=True).distinct():
        plans = list(RetentionPlan.objects.filter(order_id=order_id).order_by("id"))
        seen = set()
        dup = False
        for p in plans:
            if p.version in seen:
                dup = True
                break
            seen.add(p.version)
        if not dup:
            continue
        for i, p in enumerate(plans, 1):
            if p.version != i:
                RetentionPlan.objects.filter(pk=p.pk).update(version=i)


class Migration(migrations.Migration):

    dependencies = [
        ("contracts", "0004_r02_finance"),
    ]

    operations = [
        migrations.RunPython(dedupe_versions, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="retentionplan",
            constraint=models.UniqueConstraint(fields=["order", "version"], name="uniq_retention_plan_version"),
        ),
    ]
