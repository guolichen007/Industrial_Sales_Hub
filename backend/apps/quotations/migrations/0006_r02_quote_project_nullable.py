# R02-02：报价可无项目（独立报价）。订单/合同/业绩仍要求真实项目；历史数据不受影响。
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("quotations", "0005_rc3_v02_inquiry_quoting"),
    ]

    operations = [
        migrations.AlterField(
            model_name="quote",
            name="project",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="quotes", to="projects.project"),
        ),
    ]
