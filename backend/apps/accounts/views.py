from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import serializers, viewsets
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditEvent
from apps.audit.service import audit
from apps.common.errors import BusinessError
from apps.common.params import str_param
from apps.common.roles import (
    ADMIN,
    CAP_CATALOG,
    GRANTABLE_CAPS,
    LEADER,
    ROLE_LABELS,
    ROLE_ORDER,
    SALES,
    VALID_ROLES,
    HasCap,
    assigned_roles,
    assigned_roles_list,
    can,
    default_caps_for_role,
    effective_caps,
    effective_caps_for_user,
    has_role,
    invalidate_role_policy_cache,
    role_of,
)

from .models import RolePolicy, User

LOGIN_MAX_FAILS = 8
LOGIN_WINDOW = timedelta(minutes=15)


def me_payload(user):
    role = role_of(user)
    roles = assigned_roles_list(user)
    labels = [ROLE_LABELS[r] for r in roles]
    return {
        "id": user.id,
        "username": user.username,
        "name": user.name,
        "role": role,
        "roles": roles,
        "role_label": " + ".join(labels) if labels else user.get_role_display(),
        "role_labels": labels,
        "caps": effective_caps_for_user(user),
        "flags": {
            "performance_confirm_mode": settings.PERFORMANCE_CONFIRM_MODE,
            "project_visibility": settings.PROJECT_VISIBILITY,
            "mode": settings.MODE,
            "https": settings.HTTPS_ENABLED,
        },
        "version": settings.APP_VERSION,
    }


def kill_sessions(user_id):
    """使某用户全部会话失效（停用、改密码、改角色时调用）。"""
    for sess in Session.objects.filter(expire_date__gt=timezone.now()):
        try:
            if str(sess.get_decoded().get("_auth_user_id")) == str(user_id):
                sess.delete()
        except Exception:  # noqa: BLE001 —— 损坏的会话直接删除
            sess.delete()


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"csrfToken": get_token(request)})


class PublicInfoView(APIView):
    """未登录也可读取的系统信息（登录页显示模式、是否已初始化、HTTP 试用提示）。不含任何业务数据。"""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            "version": settings.APP_VERSION,
            "mode": settings.MODE,
            "https": settings.HTTPS_ENABLED,
            "initialized": any(has_role(u, ADMIN) for u in User.objects.filter(is_active=True)),
            "maintenance": settings.MAINTENANCE_FLAG.exists(),
        })


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    """登录。失败限速基于数据库审计记录（多线程/多进程一致），按“用户名”与“来源地址+用户名”双维度。

    RC2：登录也强制 CSRF（DRF 只对已认证会话检查 CSRF，未登录的登录请求原本豁免，存在“登录 CSRF”风险：
    第三方页面可把用户登录到攻击者账号）。前端每次写请求都会先获取 csrftoken 并携带 X-CSRFToken。"""

    permission_classes = [AllowAny]

    def post(self, request):
        username = str_param(request.data.get("username"), "username", 150)
        password = request.data.get("password")
        if not isinstance(password, str) or not username:
            raise BusinessError("请输入用户名和密码", code="invalid_credentials", http_status=400)
        ip = request.META.get("REMOTE_ADDR", "")
        since = timezone.now() - LOGIN_WINDOW
        fails = AuditEvent.objects.filter(action="login_failed", resource_id=username.lower()[:40], at__gte=since)
        if fails.filter(ip=ip).count() >= LOGIN_MAX_FAILS or fails.count() >= LOGIN_MAX_FAILS * 3:
            raise BusinessError("失败次数过多，请 15 分钟后再试，或联系管理员。", code="rate_limited", http_status=429)
        user = authenticate(request, username=username, password=password)
        if not user or not user.is_active:
            audit(request, "login_failed", "user", username.lower()[:40], "登录失败")
            raise BusinessError("用户名或密码错误", code="invalid_credentials", http_status=400)
        login(request, user)
        audit(request, "login", "user", user.id, "登录")
        return Response(me_payload(user))


class LogoutView(APIView):
    def post(self, request):
        audit(request, "logout", "user", request.user.id, "退出")
        logout(request)
        return Response({"ok": True})


class MeView(APIView):
    def get(self, request):
        return Response(me_payload(request.user))


class ChangePasswordView(APIView):
    def post(self, request):
        old, new = request.data.get("old_password"), request.data.get("new_password")
        if not isinstance(old, str) or not isinstance(new, str):
            raise BusinessError("请填写原密码和新密码", code="invalid_password", http_status=400)
        if not request.user.check_password(old):
            raise BusinessError("原密码不正确", code="invalid_password", http_status=400)
        try:
            validate_password(new, request.user)
        except DjangoValidationError as e:
            raise serializers.ValidationError({"new_password": list(e.messages)})
        request.user.set_password(new)
        request.user.save()
        update_session_auth_hash(request, request.user)
        audit(request, "password_change", "user", request.user.id, "修改密码")
        return Response({"ok": True})


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True, trim_whitespace=False)
    role_label = serializers.SerializerMethodField()
    roles = serializers.ListField(child=serializers.CharField(), required=False)
    role_labels = serializers.SerializerMethodField()
    granted_caps = serializers.ListField(child=serializers.CharField(), required=False)
    revoked_caps = serializers.ListField(child=serializers.CharField(), required=False)
    effective_caps = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id", "username", "display_name", "phone", "email",
            "role", "roles", "role_label", "role_labels",
            "granted_caps", "revoked_caps", "effective_caps",
            "is_active", "last_login", "password",
        ]
        read_only_fields = ["last_login", "effective_caps"]

    def get_role_label(self, obj):
        labels = [ROLE_LABELS[r] for r in assigned_roles_list(obj)]
        return " + ".join(labels) if labels else obj.get_role_display()

    def get_role_labels(self, obj):
        return [ROLE_LABELS[r] for r in assigned_roles_list(obj)]

    def get_effective_caps(self, obj):
        return effective_caps_for_user(obj)

    def to_representation(self, obj):
        d = super().to_representation(obj)
        d["roles"] = assigned_roles_list(obj)
        d["granted_caps"] = [c for c in (obj.granted_caps or []) if c in GRANTABLE_CAPS]
        d["revoked_caps"] = [c for c in (obj.revoked_caps or []) if c in GRANTABLE_CAPS]
        return d

    def _validate_cap_list(self, value, field_name):
        if not isinstance(value, list):
            raise serializers.ValidationError("权限列表格式错误")
        cleaned = []
        for c in value:
            if c not in GRANTABLE_CAPS:
                raise serializers.ValidationError(f"无效或不可下发的权限：{c}")
            if c not in cleaned:
                cleaned.append(c)
        return cleaned

    def validate_granted_caps(self, value):
        return self._validate_cap_list(value, "granted_caps")

    def validate_revoked_caps(self, value):
        return self._validate_cap_list(value, "revoked_caps")

    def validate_roles(self, value):
        if not isinstance(value, list) or not value:
            raise serializers.ValidationError("至少选择一个角色")
        cleaned = []
        for r in value:
            if r not in VALID_ROLES:
                raise serializers.ValidationError(f"无效的角色：{r}")
            if r not in cleaned:
                cleaned.append(r)
        return cleaned

    def validate(self, data):
        pwd = data.get("password")
        if pwd:
            probe = User(username=data.get("username") or (self.instance.username if self.instance else ""), display_name=data.get("display_name", ""), email=data.get("email", ""))
            try:
                validate_password(pwd, probe)
            except DjangoValidationError as e:
                raise serializers.ValidationError({"password": list(e.messages)})
        if self.instance and "username" in data and data["username"] != self.instance.username:
            raise serializers.ValidationError({"username": "用户名创建后不可修改"})

        # R03.1：规范化 role 与 additional_roles
        if "roles" in data:
            req_roles = data.pop("roles")
            ordered = [r for r in ROLE_ORDER if r in req_roles]
            req_primary = data.get("role")
            primary = req_primary if req_primary in ordered else ordered[0]
            data["role"] = primary
            data["additional_roles"] = [r for r in ordered if r != primary]
        elif "role" in data:
            # 兼容旧单角色请求：清空附加角色，避免意外残留
            data["additional_roles"] = []
        return data

    def create(self, data):
        pwd = data.pop("password", None)
        if not pwd:
            raise serializers.ValidationError({"password": "新建账号必须设置初始密码"})
        data.setdefault("role", SALES)
        data.setdefault("additional_roles", [])
        u = User(**data)
        u.set_password(pwd)
        u.save()
        return u

    def update(self, inst, data):
        pwd = data.pop("password", None)
        for k, v in data.items():
            setattr(inst, k, v)
        if pwd:
            inst.set_password(pwd)
        inst.save()
        return inst


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [HasCap.of("user.manage")]
    http_method_names = ["get", "post", "patch", "delete"]

    def perform_create(self, s):
        u = s.save()
        labels = " + ".join(ROLE_LABELS[r] for r in assigned_roles_list(u))
        audit(self.request, "create", "user", u.id, f"新建账号 {u.username}（{labels}）")

    def destroy(self, request, *a, **kw):
        if not can(request.user, "user.delete"):
            raise BusinessError("当前账号没有删除用户权限", code="forbidden", http_status=403)
        with transaction.atomic():
            active_users = list(User.objects.select_for_update().filter(is_active=True).order_by("id"))
            inst = User.objects.select_for_update().get(pk=self.get_object().pk)
            if inst.id == request.user.id:
                raise BusinessError("不能删除当前登录账号", code="self_delete")
            if inst.is_active and has_role(inst, ADMIN):
                if sum(1 for u in active_users if has_role(u, ADMIN)) <= 1:
                    raise BusinessError("不能删除最后一个启用管理员", code="last_admin")
            uname = inst.username
            uid = inst.id
            kill_sessions(uid)
            try:
                inst.delete()
            except Exception as e:  # noqa: BLE001
                raise BusinessError(f"该账号存在历史关联记录，请先停用账号或清理关联记录：{e}", code="user_in_use")
            audit(request, "delete", "user", uid, f"删除账号 {uname}")
        return Response(status=204)

    def perform_update(self, s):
        # 固定锁顺序避免死锁：按 id 顺序锁住全部启用用户与目标行，保证并发下最后管理员/最后负责人保护严格生效
        with transaction.atomic():
            active_users = list(User.objects.select_for_update().filter(is_active=True).order_by("id"))
            inst = User.objects.select_for_update().get(pk=s.instance.pk)
            old_roles = assigned_roles(inst)
            new_role = s.validated_data.get("role", inst.role)
            new_extra = s.validated_data.get("additional_roles", inst.additional_roles)
            new_roles = {r for r in ([new_role] + list(new_extra or [])) if r in VALID_ROLES}
            new_active = s.validated_data.get("is_active", inst.is_active)

            if inst.is_active and ADMIN in old_roles and (ADMIN not in new_roles or not new_active):
                admin_count = sum(1 for u in active_users if has_role(u, ADMIN))
                if admin_count <= 1:
                    raise BusinessError("不能停用或降级最后一个管理员，请先创建另一个管理员。", code="last_admin")
            if inst.is_active and LEADER in old_roles and (LEADER not in new_roles or not new_active):
                leader_count = sum(1 for u in active_users if has_role(u, LEADER))
                if leader_count <= 1:
                    raise BusinessError("不能停用或降级最后一个部门负责人，请先创建另一个部门负责人。", code="last_leader")

            role_changed = new_roles != old_roles or new_role != inst.role
            s.instance = inst
            u = s.save()
            if not u.is_active or role_changed or s.validated_data.get("password"):
                kill_sessions(u.id)  # 停用、改角色、重置密码后立即失效
            changed = {k: v for k, v in s.validated_data.items() if k != "password"}
            if role_changed:
                changed["roles"] = assigned_roles_list(u)
            if s.validated_data.get("password"):
                changed["password"] = "(已重置)"
            audit(self.request, "update", "user", u.id, f"修改账号 {u.username}", changed)


class PermissionCatalogView(APIView):
    """返回系统全部可下发权限目录（分组+中文标签），供权限管理员自由配置。"""

    permission_classes = [HasCap.of("user.manage", read_cap="user.manage")]

    def get(self, request):
        return Response({
            "groups": [
                {"group": g["group"], "items": [{"cap": k, "label": lbl} for k, lbl in g["items"]]}
                for g in CAP_CATALOG
            ],
            "roles": [{"role": r, "label": ROLE_LABELS[r], "default_caps": default_caps_for_role(r)} for r in ROLE_ORDER],
        })


class RolePolicyListView(APIView):
    """查看与调整各角色的动态权限下发策略（管理员可任意给任何角色增减任意权限）。"""

    permission_classes = [HasCap.of("user.manage", read_cap="user.manage")]

    def get(self, request):
        custom = {rp.role: rp for rp in RolePolicy.objects.select_related("updated_by").all()}
        out = []
        for r in ROLE_ORDER:
            rp = custom.get(r)
            out.append({
                "role": r,
                "label": ROLE_LABELS[r],
                "caps": effective_caps(r),
                "default_caps": default_caps_for_role(r),
                "is_custom": rp is not None,
                "editable": r != ADMIN,
                "updated_at": rp.updated_at if rp else None,
                "updated_by_name": rp.updated_by.name if (rp and rp.updated_by) else "",
            })
        return Response(out)


class RolePolicyDetailView(APIView):
    permission_classes = [HasCap.of("user.manage")]

    def patch(self, request, role):
        role = str(role or "").upper()
        if role not in VALID_ROLES:
            raise BusinessError("无效角色", code="bad_role", http_status=400)
        if role == ADMIN:
            raise BusinessError("权限管理员固定拥有全部权限，无需裁剪", code="admin_all_caps", http_status=400)
        raw = request.data.get("caps")
        if not isinstance(raw, list):
            raise serializers.ValidationError({"caps": "请传入权限列表"})
        cleaned = []
        for c in raw:
            if c not in GRANTABLE_CAPS:
                raise serializers.ValidationError({"caps": f"无效权限：{c}"})
            if c not in cleaned:
                cleaned.append(c)
        rp, _ = RolePolicy.objects.update_or_create(
            role=role,
            defaults={"caps": sorted(cleaned), "updated_by": request.user},
        )
        invalidate_role_policy_cache()
        audit(request, "update", "role_policy", role, f"更新角色「{ROLE_LABELS[role]}」动态权限（共 {len(cleaned)} 项）", {"caps_count": len(cleaned)})
        return Response({
            "role": role,
            "label": ROLE_LABELS[role],
            "caps": effective_caps(role),
            "default_caps": default_caps_for_role(role),
            "is_custom": True,
            "editable": True,
            "updated_at": rp.updated_at,
            "updated_by_name": request.user.name,
        })

    def post(self, request, role):
        """恢复角色出厂默认权限。"""
        role = str(role or "").upper()
        if role not in VALID_ROLES:
            raise BusinessError("无效角色", code="bad_role", http_status=400)
        RolePolicy.objects.filter(role=role).delete()
        invalidate_role_policy_cache()
        audit(request, "reset", "role_policy", role, f"恢复角色「{ROLE_LABELS[role]}」默认权限")
        return Response({
            "role": role,
            "label": ROLE_LABELS[role],
            "caps": effective_caps(role),
            "default_caps": default_caps_for_role(role),
            "is_custom": False,
            "editable": role != ADMIN,
        })


class UserOptionsView(APIView):
    """供负责人/成员下拉框使用，所有登录用户可读，返回姓名、主角色与完整角色列表。"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response([
            {"id": u.id, "name": u.name, "role": u.role, "roles": assigned_roles_list(u)}
            for u in User.objects.filter(is_active=True)
        ])


class SystemStatusView(APIView):
    """系统诊断（管理员/负责人）：版本、模式、数据库、备份状态、磁盘。不提供任何命令执行能力。"""

    permission_classes = [HasCap.of("system.status", read_cap="system.status")]

    def get(self, request):
        import json
        import shutil

        from django.db import connection

        with connection.cursor() as c:
            c.execute("SELECT version()" if connection.vendor == "postgresql" else "SELECT sqlite_version()")
            dbv = c.fetchone()[0]
        try:
            backup = json.loads(settings.BACKUP_STATUS_FILE.read_text(encoding="utf-8")) if settings.BACKUP_STATUS_FILE.exists() else None
        except (OSError, ValueError):
            backup = {"error": "备份状态文件无法读取"}
        du = shutil.disk_usage(settings.DATA_DIR)
        return Response({
            "version": settings.APP_VERSION,
            "mode": settings.MODE,
            "https": settings.HTTPS_ENABLED,
            "debug": settings.DEBUG,
            "database": {"vendor": connection.vendor, "version": dbv.split(",")[0]},
            "allowed_hosts": settings.ALLOWED_HOSTS,
            "project_visibility": settings.PROJECT_VISIBILITY,
            "performance_confirm_mode": settings.PERFORMANCE_CONFIRM_MODE,
            "maintenance": settings.MAINTENANCE_FLAG.exists(),
            "backup": backup,
            "disk": {"total_gb": round(du.total / 2**30, 1), "free_gb": round(du.free / 2**30, 1)},
            "users": {
                "total": User.objects.count(),
                "active": User.objects.filter(is_active=True).count(),
                "admins": sum(1 for u in User.objects.filter(is_active=True) if has_role(u, ADMIN)),
                "leaders": sum(1 for u in User.objects.filter(is_active=True) if has_role(u, LEADER)),
            },
        })


__all__ = ["transaction"]
