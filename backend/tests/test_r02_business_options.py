"""R02-04/07：统一业务字典（行业/主机/供货 11 类）、预计规模移除、售前阶段权限回归。"""
import pytest

pytestmark = pytest.mark.django_db

SUPPLY_11 = ["制动器", "夹轨器", "夹轮器", "电缆卷筒", "卷筒电缆", "托令系统", "拖链系统", "托令电缆", "拖链电缆", "集电滑环", "备件"]


def _list(client_for, who, kind=None):
    return client_for(who).get("/api/business-options/" + (f"?kind={kind}" if kind else "")).json()


def test_R02_04_seed_and_roles(client_for, base):
    # 迁移种子：供货 11 项 + 行业/主机建议值
    names = [x["name"] for x in _list(client_for, "assistant", "SUPPLY_TYPE")]
    assert all(n in names for n in SUPPLY_11), names
    assert len([x for x in _list(client_for, "assistant", "INDUSTRY") if x["name"] == "港口"]) == 1
    # 角色：业务角色可读；销售/财务不可写；LEADER/ASSISTANT 可维护
    for who in ("leader", "assistant", "sales", "finance"):
        assert client_for(who).get("/api/business-options/").status_code == 200, who
    for who in ("sales", "finance", "admin"):
        assert client_for(who).post("/api/business-options/", {"kind": "INDUSTRY", "name": "乱建行业"}, format="json").status_code == 403, who
    assert client_for("assistant").post("/api/business-options/", {"kind": "INDUSTRY", "name": "风电"}, format="json").status_code == 201


def test_R02_04_duplicate_rename_deactivate_no_delete(client_for, base):
    a = client_for("assistant")
    # 重名（含规范化去后缀/空白）→ 400
    r1 = a.post("/api/business-options/", {"kind": "SUPPLY_TYPE", "name": "制动器"}, format="json")
    assert r1.status_code == 400
    r2 = a.post("/api/business-options/", {"kind": "SUPPLY_TYPE", "name": " 新型工装 "}, format="json")
    assert r2.status_code == 201
    oid = r2.json()["id"]
    # 改名/排序/停用
    assert a.patch(f"/api/business-options/{oid}/", {"name": "新型工装B", "sort": 99, "active": False}, format="json").status_code == 200
    assert a.patch(f"/api/business-options/{oid}/", {"name": "制动器"}, format="json").status_code == 400  # 撞已存在名
    # 不提供硬删除（405）
    assert client_for("leader").delete(f"/api/business-options/{oid}/").status_code == 405


def test_R02_04_expected_scale_removed(client_for, base):
    from apps.projects.models import Project

    # 任何角色提交 expected_amount_note 都不再写入（字段从 API 移除，旧数据封存）
    r = client_for("leader").post("/api/projects/", {"name": "无预计规模项目", "expected_amount_note": "约 500 万"}, format="json")
    assert r.status_code == 201 and "expected_amount_note" not in r.json()
    assert Project.objects.get(pk=r.json()["id"]).expected_amount_note == ""
    d = client_for("leader").get(f"/api/projects/{r.json()['id']}/").json()
    assert "expected_amount_note" not in d
    # 旧数据仍封存于库（兼容读不通过 API 暴露）
    Project.objects.filter(pk=r.json()["id"]).update(expected_amount_note="历史值")
    d2 = client_for("leader").get(f"/api/projects/{r.json()['id']}/").json()
    assert "expected_amount_note" not in d2


def test_R02_04_presale_phase_rules_regression(client_for, base):
    """R02-04：销售本人售前可改阶段；不能直接成交/解锁；其他销售跨项目拒绝（既有规则回归）。"""
    from apps.projects.models import Project

    pid = base["p_sales"].id
    s1, s2 = client_for("sales"), client_for("sales2")
    assert s1.patch(f"/api/projects/{pid}/", {"presale_phase": "投标中"}, format="json").status_code == 200
    assert s1.patch(f"/api/projects/{pid}/", {"presale_phase": "成交"}, format="json").status_code == 400  # 成交由订单确认产生
    assert s2.patch(f"/api/projects/{pid}/", {"presale_phase": "技术交流"}, format="json").status_code == 403  # 跨项目
    # 中标锁定后销售写入被拒（handoff 由负责人执行）
    assert client_for("leader").post(f"/api/projects/{pid}/handoff/", {}, format="json").status_code == 200
    assert s1.patch(f"/api/projects/{pid}/", {"presale_phase": "投标中"}, format="json").status_code == 403
