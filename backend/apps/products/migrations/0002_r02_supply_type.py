# R02-07：产品可选映射统一供货产品类型字典（SUPPLY_TYPE BusinessOption）
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0001_initial"),
        ("organizations", "0006_r02_business_options"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="supply_type",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="products", to="organizations.businessoption"),
        ),
    ]
