"""R03.1：多角色权限系统、权限并集、最后管理员/负责人保护、会话失效与审计验证。"""
import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.common.roles import ADMIN, LEADER, SALES, assigned_roles, can, effective_caps, effective_caps_for_roles, has_role

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def test_multi_role_union_and_single_admin_isolation(client_for, users, base):
    # 单角色 ADMIN 仍无报价与项目权限
    admin_c = client_for("admin")
    assert admin_c.get("/api/quotations/").status_code == 403
    assert admin_c.get("/api/projects/").status_code == 403
    me_admin = admin_c.get("/api/auth/me/").json()
    assert me_admin["roles"] == ["ADMIN"] and me_admin["role_labels"] == ["管理员"]

    # 创建 ADMIN + LEADER 双角色账号
    r = admin_c.post("/api/users/", {
        "username": "dual_admin_leader",
        "display_name": "高齐（双角色）",
        "roles": ["ADMIN", "LEADER"],
        "password": PW,
    }, format="json")
    assert r.status_code == 201, r.json()
    d = r.json()
    assert set(d["roles"]) == {"ADMIN", "LEADER"}
    assert d["role_label"] == "管理员 + 部门负责人"
    assert d["role_labels"] == ["管理员", "部门负责人"]

    u = User.objects.get(username="dual_admin_leader")
    assert assigned_roles(u) == {ADMIN, LEADER}
    assert has_role(u, ADMIN) and has_role(u, LEADER) and not has_role(u, SALES)
    expected_caps = set(effective_caps(ADMIN)) | set(effective_caps(LEADER))
    assert effective_caps_for_roles(assigned_roles(u)) == expected_caps
    assert can(u, "user.manage") and can(u, "quote.access") and can(u, "template.signoff")

    # 双角色可同时访问技术管理与业务工作区
    c = APIClient()
    assert c.post("/api/auth/login/", {"username": "dual_admin_leader", "password": PW}, format="json").status_code == 200
    assert c.get("/api/users/").status_code == 200
    assert c.get("/api/system/status/").status_code == 200
    assert c.get("/api/quotations/").status_code == 200
    dash = c.get("/api/dashboard/").json()
    assert "active_projects" in dash and dash["has_system_status"] is True

    # user-options 返回完整 roles
    opts = c.get("/api/user-options/").json()
    dual_opt = next(x for x in opts if x["id"] == u.id)
    assert set(dual_opt["roles"]) == {"ADMIN", "LEADER"}


def test_legacy_single_role_patch_clears_additional_roles_and_rejects_invalid(client_for, users):
    admin_c = client_for("admin")
    u = admin_c.post("/api/users/", {
        "username": "dual_tmp",
        "display_name": "双角色测试",
        "roles": ["LEADER", "SALES"],
        "password": PW,
    }, format="json").json()
    assert set(u["roles"]) == {"LEADER", "SALES"}

    # 旧格式仅传 role 时清空附加角色
    r = admin_c.patch(f"/api/users/{u['id']}/", {"role": "SALES"}, format="json")
    assert r.status_code == 200
    assert r.json()["roles"] == ["SALES"]
    assert User.objects.get(pk=u["id"]).additional_roles == []

    # 非法角色被拒绝
    bad = admin_c.patch(f"/api/users/{u['id']}/", {"roles": ["SUPER_BOSS"]}, format="json")
    assert bad.status_code == 400


def test_last_admin_and_last_leader_protection(client_for, users):
    admin_c = client_for("admin")
    admin_u = users["admin"]
    leader_u = users["leader"]

    # 最后一个管理员不可降级或停用
    assert admin_c.patch(f"/api/users/{admin_u.id}/", {"roles": ["SALES"]}, format="json").status_code == 409
    assert admin_c.patch(f"/api/users/{admin_u.id}/", {"is_active": False}, format="json").status_code == 409

    # 最后一个负责人不可降级或停用
    r_ld = admin_c.patch(f"/api/users/{leader_u.id}/", {"roles": ["ASSISTANT"]}, format="json")
    assert r_ld.status_code == 409 and r_ld.json()["code"] == "last_leader"
    r_ld2 = admin_c.patch(f"/api/users/{leader_u.id}/", {"is_active": False}, format="json")
    assert r_ld2.status_code == 409 and r_ld2.json()["code"] == "last_leader"

    # 新增一个 ADMIN+LEADER 双角色后，原单角色 ADMIN 与 LEADER 才可变更
    dual = admin_c.post("/api/users/", {
        "username": "dual_guard",
        "display_name": "双角色",
        "roles": ["ADMIN", "LEADER"],
        "password": PW,
    }, format="json")
    assert dual.status_code == 201
    assert admin_c.patch(f"/api/users/{leader_u.id}/", {"roles": ["ASSISTANT"]}, format="json").status_code == 200
    # 此时 dual_guard 成为最后一个 LEADER，不能再去掉 LEADER
    r_block = admin_c.patch(f"/api/users/{dual.json()['id']}/", {"roles": ["ADMIN"]}, format="json")
    assert r_block.status_code == 409 and r_block.json()["code"] == "last_leader"


def test_role_change_kills_sessions_and_audits(client_for, users):
    admin_c = client_for("admin")
    u = admin_c.post("/api/users/", {
        "username": "sess_target",
        "display_name": "会话测试",
        "roles": ["SALES"],
        "password": PW,
    }, format="json").json()

    c = APIClient()
    assert c.post("/api/auth/login/", {"username": "sess_target", "password": PW}, format="json").status_code == 200
    assert c.get("/api/auth/me/").status_code == 200

    # 修改角色后原 Session 立即失效，且写审计不含密码
    r = admin_c.patch(f"/api/users/{u['id']}/", {"roles": ["ASSISTANT", "SALES"]}, format="json")
    assert r.status_code == 200
    assert c.get("/api/auth/me/").status_code in (401, 403)

    ev = AuditEvent.objects.filter(resource="user", resource_id=str(u["id"]), action="update").order_by("-id").first()
    assert ev is not None
    assert PW not in str(ev.detail)
    assert set(ev.detail.get("roles", [])) == {"ASSISTANT", "SALES"}
