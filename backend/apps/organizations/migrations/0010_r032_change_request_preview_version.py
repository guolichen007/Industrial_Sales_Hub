from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0009_r032_direct_signoff_preview"),
    ]

    operations = [
        migrations.AddField(
            model_name="legalentitychangerequest",
            name="preview_template_version",
            field=models.CharField(blank=True, default="", max_length=32, verbose_name="报价预览模板版本"),
        ),
        migrations.AddField(
            model_name="legalentitychangerequest",
            name="contract_preview_template_version",
            field=models.CharField(blank=True, default="", max_length=32, verbose_name="合同预览模板版本"),
        ),
    ]
