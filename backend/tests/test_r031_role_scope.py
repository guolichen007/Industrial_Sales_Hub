"""R03.1：多角色范围清理（visible_projects、is_sales_restricted、CaseRelease、项目创建同事务参与方）。"""
import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.performances.models import CaseRelease, Performance
from apps.projects.models import Project

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def _login_user(username, roles):
    u = User.objects.create_user(username=username, password=PW, display_name=username, role=roles[0], additional_roles=roles[1:])
    c = APIClient()
    assert c.post("/api/auth/login/", {"username": username, "password": PW}, format="json").status_code == 200
    return u, c


def test_admin_leader_visible_projects_and_audit_not_blocked(base, users):
    _, c_dual = _login_user("dual_scope", ["ADMIN", "LEADER"])
    projs = c_dual.get("/api/projects/").json()
    assert len(projs) >= 2
    # 双角色可见项目详情与编辑权
    detail = c_dual.get(f"/api/projects/{base['p_sales'].id}/").json()
    assert detail["can_edit"] is True
    # 双角色可修改项目阶段为成交
    r = c_dual.patch(f"/api/projects/{base['p_sales'].id}/", {"presale_phase": "成交"}, format="json")
    assert r.status_code == 200


def test_leader_sales_not_restricted_by_sales_single_role(base, users):
    u_ls, c_ls = _login_user("leader_sales", ["SALES", "LEADER"])
    # 具备 LEADER 能力：不受单 SALES 限制，可创建指定他人的项目、可设置成交、可查看全部项目和内部跟进
    r = c_ls.post("/api/projects/", {
        "name": "多角色项目",
        "sales_owner": users["sales"].id,
        "presale_phase": "成交",
    }, format="json")
    assert r.status_code == 201, r.json()
    assert r.json()["presale_phase"] == "成交"
    assert r.json()["sales_owner"] == users["sales"].id


def test_case_release_withdrawn_visibility_by_capability(base, users, client_for):
    perf = Performance.objects.create(
        project=base["p_sales"], title="案例测试业绩", year=2026,
        status="CONFIRMED", publishable=True, public_summary="公开摘要",
        sales_owner=users["sales"],
    )
    cr = CaseRelease.objects.create(
        title="已撤回案例", performance_ids=[perf.id], public_snapshot={},
        snapshot_sha256="a" * 64, pdf_storage_key="cases/x.pdf", pdf_sha256="b" * 64,
        created_by=users["leader"], withdrawn=True,
    )
    # 纯销售无 case.withdraw → 不可见已撤回案例
    assert all(x["id"] != cr.id for x in client_for("sales").get("/api/case-releases/").json())
    # ADMIN+LEADER 具备 case.withdraw → 可见已撤回案例
    _, c_dual = _login_user("dual_case", ["ADMIN", "LEADER"])
    assert any(x["id"] == cr.id for x in c_dual.get("/api/case-releases/").json())


def test_project_create_with_initial_parties_atomic(base, client_for):
    s = client_for("sales")
    r = s.post("/api/projects/", {
        "name": "销售建项带参与方",
        "initial_parties": [
            {"account": base["accs"][0].id, "party_role": "主机厂", "is_primary": True},
            {"account": base["accs"][1].id, "party_role": "业主", "is_primary": False},
        ],
    }, format="json")
    assert r.status_code == 201, r.json()
    pid = r.json()["id"]
    detail = s.get(f"/api/projects/{pid}/").json()
    assert len(detail["parties"]) == 2
    assert any(p["party_role"] == "主机厂" and p["is_primary"] is True for p in detail["parties"])

    # 销售仍然不能直接设置成交
    r_bad = s.post("/api/projects/", {"name": "违规成交", "presale_phase": "成交"}, format="json")
    assert r_bad.status_code in (400, 403)
    assert not Project.objects.filter(name="违规成交").exists()
