import ipaddress
import json
import re
import uuid

from django.core.exceptions import ImproperlyConfigured
from django.conf import settings
from django.http import HttpResponse

_RID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class TrustedProxyMiddleware:
    """CLOUD（ISH-CLOUD-R01）：只信任受信反向代理（ISH_TRUSTED_PROXY_IPS，CLOUD 默认仅回环）写入的转发头。

    - 仅当直接对端 REMOTE_ADDR 是受信代理时，才采用其 X-Real-IP（取第一个值并校验为合法 IP）覆盖 REMOTE_ADDR，
      使登录限速/审计按真实客户端 IP 计；客户端伪造的头在非受信对端一律无效。
    - 该中间件必须位于 MIDDLEWARE 首位（后续所有中间件读取的 REMOTE_ADDR 已修正）。
    - LAN/DEMO 默认 ISH_TRUSTED_PROXY_IPS 为空 → 完全透明，行为与冻结基线一致。
    """

    def __init__(self, get_response):
        self.get_response = get_response
        trusted = set()
        for raw in settings.TRUSTED_PROXY_IPS:
            try:
                if "/" in raw:
                    net = ipaddress.ip_network(raw, strict=False)
                    if net.prefixlen == 0:
                        raise ValueError("全量网段")
                    trusted.add(net)
                else:
                    trusted.add(ipaddress.ip_address(raw))
            except ValueError as e:
                raise ImproperlyConfigured(f"ISH_TRUSTED_PROXY_IPS 含非法地址 {raw!r}：{e}") from e
        self.trusted = trusted

    def __call__(self, request):
        if self.trusted:
            try:
                peer = ipaddress.ip_address(request.META.get("REMOTE_ADDR", ""))
            except ValueError:
                peer = None
            if peer is not None and any(peer == t or (isinstance(t, (ipaddress.IPv4Network, ipaddress.IPv6Network)) and peer in t) for t in self.trusted):
                real = request.META.get("HTTP_X_REAL_IP", "")
                if "," not in real:  # X-Real-IP 应为单一 IP；多值视为不可信（可能是未覆盖的注入），保持 REMOTE_ADDR 不变
                    try:
                        request.META["REMOTE_ADDR"] = str(ipaddress.ip_address(real.strip()))
                    except ValueError:
                        pass  # 代理写入的值非法：保持 REMOTE_ADDR 不变
        return self.get_response(request)


class RequestIdMiddleware:
    """为每个请求分配 request_id；只接受安全字符的外部 ID，避免日志注入。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        rid = request.headers.get("X-Request-Id", "")
        request.request_id = rid if _RID.match(rid) else uuid.uuid4().hex[:16]
        response = self.get_response(request)
        response["X-Request-Id"] = request.request_id
        return response


class MaintenanceMiddleware:
    """备份/升级维护窗口：存在 DATA_DIR/MAINTENANCE 标志文件时拒绝写请求（503），读请求照常。

    备份脚本流程：创建标志 → 获取 PostgreSQL advisory lock（等待进行中的写事务结束）→ pg_dump + 文件快照 → 删除标志。
    写请求同时持有同一 advisory lock 的共享锁（见 apps.common.maintenance），保证不存在“标志创建前已进入”的写事务漏网。
    """

    SAFE = {"GET", "HEAD", "OPTIONS"}
    ALLOW_PATHS = ("/api/auth/login/", "/api/auth/logout/", "/api/auth/csrf/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in self.SAFE and request.path.startswith("/api/") and not request.path.startswith(self.ALLOW_PATHS):
            if settings.MAINTENANCE_FLAG.exists():
                body = {"code": "maintenance", "message": "系统正在备份或维护，暂时只读，请稍后重试。", "field_errors": {}, "request_id": getattr(request, "request_id", "")}
                resp = HttpResponse(json.dumps(body, ensure_ascii=False), status=503, content_type="application/json")
                resp["Retry-After"] = "60"
                return resp
        return self.get_response(request)


class SecurityHeadersMiddleware:
    CSP = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; frame-src 'self' blob:; object-src 'none'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'"
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Content-Security-Policy", self.CSP)
        response.setdefault("Referrer-Policy", "same-origin")
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.setdefault("X-ISH-Version", settings.APP_VERSION)
        if request.path.startswith("/api/"):
            response.setdefault("Cache-Control", "no-store")
        return response
