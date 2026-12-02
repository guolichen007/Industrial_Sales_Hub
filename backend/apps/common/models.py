"""通用技术基础设施模型（R02）：写接口幂等记录。

quick-create 等接口接受 request_id 时使用：同 key 同 payload 返回原响应；
同 key 不同 payload 409；并发同 key 仅一个执行副作用，另一个重放或提示处理中。
"""
from django.db import models


class IdempotencyRecord(models.Model):
    PENDING, DONE = "PENDING", "DONE"

    key = models.CharField(max_length=160, unique=True)  # f"{resource}:{request_key}"
    payload_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=10, default=PENDING)
    response_json = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
