# R02-03：主体编号前缀/默认发件人 + 单据编号事务序列（DocumentSequence）。
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("organizations", "0004_rc2_r3"),
    ]

    operations = [
        migrations.AddField(
            model_name="legalentity",
            name="quote_prefix",
            field=models.CharField(blank=True, max_length=10, null=True, unique=True, verbose_name="报价编号前缀"),
        ),
        migrations.AddField(
            model_name="legalentity",
            name="default_sender_email",
            field=models.CharField(blank=True, max_length=100, verbose_name="默认发件人邮箱"),
        ),
        migrations.AddField(
            model_name="legalentity",
            name="default_sender_name",
            field=models.CharField(blank=True, max_length=50, verbose_name="默认发件人姓名"),
        ),
        migrations.AddField(
            model_name="legalentity",
            name="default_sender_phone",
            field=models.CharField(blank=True, max_length=60, verbose_name="默认发件人电话"),
        ),
        migrations.CreateModel(
            name="DocumentSequence",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("doc_kind", models.CharField(max_length=20)),
                ("year", models.PositiveIntegerField()),
                ("value", models.PositiveIntegerField(default=0)),
                ("legal_entity", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="doc_sequences", to="organizations.legalentity")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("doc_kind", "legal_entity", "year"), name="uniq_docseq_kind_entity_year")],
            },
        ),
    ]
