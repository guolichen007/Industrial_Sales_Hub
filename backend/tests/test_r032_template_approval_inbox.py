"""R03.2：统一模板审批中心（聚合 QuotePresetVersion + LegalEntityChangeRequest）与工作台权限隔离测试。"""
import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def test_r032_template_approval_inbox_and_permissions(client_for, base, make_quote):
    a = client_for("assistant")
    l = client_for("leader")
    s = client_for("sales")
    f = client_for("finance")
    adm = client_for("admin")

    # 权限隔离：SALES / FINANCE / 单 ADMIN 均无权访问模板审批中心（403）
    for c in (s, f, adm):
        assert c.get("/api/template-approvals/?scope=pending").status_code == 403

    # 构造 1 条共享模板待审 + 1 条公司配置变更待审
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)
    p = a.post("/api/quote-presets/", {
        "name": "审批中心测试模板", "kind": "FULL", "scope": "SHARED",
        "source_quote_revision": rev_id, "submit_now": True,
    }, format="json").json()
    cr = a.post(f"/api/legal-entities/{base['ents'][0].id}/change-requests/", {"payload": {"footer_note": "审批中心页脚测试"}}, format="json").json()
    a.post(f"/api/legal-entity-change-requests/{cr['id']}/submit/", {}, format="json")

    # 负责人可见两条待审，且可用动作含 approve/reject
    pending_l = l.get("/api/template-approvals/?scope=pending").json()
    types = {x["type"] for x in pending_l}
    assert types == {"QUOTE_PRESET_VERSION", "LEGAL_ENTITY_CHANGE"}
    assert all("approve" in x["available_actions"] for x in pending_l)

    # 助理可见自己提交的两条，但不含 approve 动作
    mine_a = a.get("/api/template-approvals/?scope=mine").json()
    assert len(mine_a) == 2
    assert all("approve" not in x["available_actions"] and "withdraw" in x["available_actions"] for x in mine_a)

    # 工作台待办汇总：负责人看到 template_approvals_pending == 2；销售/财务看不到敏感审批计数
    dash_l = l.get("/api/dashboard/").json()
    assert dash_l["template_approvals_pending"] == 2
    assert "template_approvals_pending" not in s.get("/api/dashboard/").json()
    assert "template_approvals_pending" not in f.get("/api/dashboard/").json()

    # ADMIN + LEADER 双角色可完整访问审批中心并审批
    User.objects.create_user(username="dual_inbox", password=PW, display_name="高齐", role="ADMIN", additional_roles=["LEADER"])
    dual = APIClient()
    assert dual.post("/api/auth/login/", {"username": "dual_inbox", "password": PW}, format="json").status_code == 200
    assert len(dual.get("/api/template-approvals/?scope=pending").json()) == 2
    assert dual.post(f"/api/quote-presets/{p['id']}/versions/1/approve/", {"review_note": "双角色负责人审批通过"}, format="json").status_code == 200
    assert len(dual.get("/api/template-approvals/?scope=processed").json()) >= 1
