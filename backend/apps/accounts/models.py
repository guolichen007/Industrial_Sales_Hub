from django.contrib.auth.models import AbstractUser
from django.db import models

from apps.common.roles import ROLE_CHOICES, SALES


class User(AbstractUser):
    """内部员工账号。支持多角色：role 为兼容主角色，additional_roles 为附加角色列表。"""

    role = models.CharField("角色", max_length=16, choices=ROLE_CHOICES, default=SALES)
    additional_roles = models.JSONField("附加角色", default=list, blank=True)
    display_name = models.CharField("姓名", max_length=50, blank=True)
    phone = models.CharField("电话", max_length=30, blank=True)

    class Meta:
        verbose_name = "用户"
        ordering = ["id"]

    @property
    def name(self):
        return self.display_name or self.username
