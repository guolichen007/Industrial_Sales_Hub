# R13：动态权限下发（RolePolicy 角色自定义权限 + User.granted_caps/revoked_caps 单人权限微调）。
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_r031_user_additional_roles"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="granted_caps",
            field=models.JSONField(blank=True, default=list, verbose_name="单独下发权限"),
        ),
        migrations.AddField(
            model_name="user",
            name="revoked_caps",
            field=models.JSONField(blank=True, default=list, verbose_name="单独回收权限"),
        ),
        migrations.CreateModel(
            name="RolePolicy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("role", models.CharField(choices=[("ADMIN", "管理员"), ("LEADER", "部门负责人"), ("ASSISTANT", "商务助理"), ("SALES", "销售人员"), ("FINANCE", "财务人员")], max_length=16, unique=True, verbose_name="角色")),
                ("caps", models.JSONField(blank=True, default=list, verbose_name="权限列表")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("updated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "verbose_name": "角色权限策略",
                "ordering": ["role"],
            },
        ),
    ]
