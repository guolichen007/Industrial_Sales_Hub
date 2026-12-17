# R12.1：业绩项目名称允许留空（非必选）+ 新增合同签订日期字段（用于手工/导入历史业绩台账展示）。
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("performances", "0006_r03_performance_legal_entity"),
    ]

    operations = [
        migrations.AlterField(
            model_name="performance",
            name="title",
            field=models.CharField(blank=True, default="", max_length=150, verbose_name="项目名称"),
        ),
        migrations.AddField(
            model_name="performance",
            name="signed_on",
            field=models.DateField(blank=True, null=True, verbose_name="合同签订日期"),
        ),
    ]
