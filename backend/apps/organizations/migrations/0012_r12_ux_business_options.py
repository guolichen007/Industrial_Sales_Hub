# R12.1：扩展统一业务字典（支持交货期/质保期/付款方式/发件人/地区/常用单位/常用参数 + 自动入库 + 初始种子）。
import re
from django.db import migrations, models


def _normalize_name(name: str) -> str:
    s = (name or "").strip().lower()
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    for suffix in ["股份有限公司", "有限责任公司", "有限公司", "集团公司", "公司"]:
        if s.endswith(suffix) and len(s) > len(suffix) + 1:
            s = s[: -len(suffix)]
            break
    return s[:200]


SEED_OPTIONS = {
    "DELIVERY_TERM": [
        ("现货", {}),
        ("1个月", {}),
        ("2个月", {}),
        ("3个月", {}),
    ],
    "WARRANTY_TERM": [
        ("交货后18个月或者投入使用后12个月，先到为准。", {}),
        ("12个月", {}),
        ("24个月", {}),
    ],
    "PAYMENT_TERM": [
        ("30%预付款，70%提货款", {}),
        ("100%提货款", {}),
        ("100%到货款", {}),
        ("20%预付款，80%到货款", {}),
    ],
    "SENDER": [
        ("刘洋", {"phone": "15313020177", "email": "info@bolenteck.com", "template_key": "A"}),
        ("高齐", {"phone": "17600677889", "email": "info@field-international.cn", "template_key": "B"}),
        ("谭莉", {"phone": "13716636678", "email": "tan.li@kelad.cn", "template_key": "C"}),
    ],
    "UNIT": [
        ("台", {}),
        ("套", {}),
        ("米", {}),
        ("件", {}),
        ("根", {}),
        ("组", {}),
        ("项", {}),
    ],
    "PARAM_LABEL": [
        ("制动力矩", {"unit": "Nm"}),
        ("润滑点数", {"unit": "个润滑点"}),
        ("工作压力", {"unit": "MPa"}),
        ("额定电压", {"unit": "V"}),
        ("电机功率", {"unit": "kW"}),
        ("防护等级", {"unit": ""}),
        ("流量", {"unit": "L/min"}),
        ("储油量", {"unit": "L"}),
    ],
}


def seed_new_options(apps, schema_editor):
    BusinessOption = apps.get_model("organizations", "BusinessOption")
    for kind, items in SEED_OPTIONS.items():
        for i, (name, meta) in enumerate(items, 1):
            norm = _normalize_name(name)
            BusinessOption.objects.get_or_create(
                kind=kind,
                normalized_name=norm,
                defaults={"name": name, "meta": meta, "sort": i, "active": True},
            )


class Migration(migrations.Migration):

    dependencies = [
        ("organizations", "0011_r10_entity_commercial_defaults"),
    ]

    operations = [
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
                ],
                db_index=True,
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="businessoption",
            name="name",
            field=models.CharField(max_length=200),
        ),
        migrations.AlterField(
            model_name="businessoption",
            name="normalized_name",
            field=models.CharField(db_index=True, editable=False, max_length=200),
        ),
        migrations.AddField(
            model_name="businessoption",
            name="meta",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(seed_new_options, migrations.RunPython.noop),
    ]
