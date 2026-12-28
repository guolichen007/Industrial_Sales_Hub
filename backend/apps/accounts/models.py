from django.contrib.auth.models import AbstractUser
from django.db import models

from apps.common.roles import ROLE_CHOICES, SALES


class User(AbstractUser):
    """内部员工账号。支持多角色 + 任意单点权限下发/回收。"""

    role = models.CharField("角色", max_length=16, choices=ROLE_CHOICES, default=SALES)
    additional_roles = models.JSONField("附加角色", default=list, blank=True)
    granted_caps = models.JSONField("单独下发权限", default=list, blank=True)
    revoked_caps = models.JSONField("单独回收权限", default=list, blank=True)
    display_name = models.CharField("姓名", max_length=50, blank=True)
    phone = models.CharField("电话", max_length=30, blank=True)

    class Meta:
        verbose_name = "用户"
        ordering = ["id"]

    @property
    def name(self):
        return self.display_name or self.username


class RolePolicy(models.Model):
    """角色动态权限配置：权限管理员可自由调整任意角色的权限集合，不再受写死角色限制。"""

    role = models.CharField("角色", max_length=16, choices=ROLE_CHOICES, unique=True)
    caps = models.JSONField("权限列表", default=list, blank=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "角色权限策略"
        ordering = ["role"]
