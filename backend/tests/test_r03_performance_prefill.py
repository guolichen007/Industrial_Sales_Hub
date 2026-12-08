"""R03-05：历史业绩公司归属、项目资料自动带入、嵌套明细原子创建与 PENDING 明细补录。"""
import pytest

from apps.performances.models import Performance, PerformanceItem
from apps.projects.models import ProjectParty

pytestmark = pytest.mark.django_db


def test_r03_05_project_prefill_and_nested_items_atomic(client_for, base):
    a = client_for("assistant")
    leader = client_for("leader")
    proj = base["p_sales"]
    proj.industry = "港口"
    proj.machine_type = "门座式起重机"
    proj.region = "华东"
    proj.investor = "某港务投资集团"
    proj.save()

    # 多个主机厂参与方：is_primary=True 优先
    ProjectParty.objects.create(project=proj, account=base["accs"][1], party_role="主机厂", is_primary=False)
    ProjectParty.objects.create(project=proj, account=base["accs"][0], party_role="主机厂", is_primary=True)
    ProjectParty.objects.create(project=proj, account=base["accs"][2], party_role="业主", is_primary=True)

    # 1. 项目自动带入接口
    rp = a.get(f"/api/performances/project-prefill/?project={proj.id}")
    assert rp.status_code == 200, rp.content
    pf = rp.json()
    assert pf["title"] == proj.name
    assert pf["industry"] == "港口"
    assert pf["machine_type"] == "门座式起重机"
    assert pf["region"] == "华东"
    assert pf["host_maker"] == base["accs"][0].name  # is_primary 优先
    assert len(pf["host_makers"]) == 2
    assert pf["owner_org"] == base["accs"][2].name
    assert "customer_name" not in pf  # 绝不把主机厂/业主冒充客户

    # 2. 嵌套明细校验失败 → 整笔事务回滚（父业绩也不落库）
    before_cnt = Performance.objects.count()
    r_fail = a.post(
        "/api/performances/",
        {
            "project": proj.id,
            "legal_entity": base["ents"][0].id,
            "title": "应回滚的业绩",
            "year": 2024,
            "items": [{"name": "非法数量", "qty": "-5", "unit": "台"}],
        },
        format="json",
    )
    assert r_fail.status_code == 400
    assert Performance.objects.count() == before_cnt

    # 3. 一次原子创建历史业绩 + 明细（交付日期允许为空，绝不自动补为今天）
    r_ok = a.post(
        "/api/performances/",
        {
            "project": proj.id,
            "legal_entity": base["ents"][0].id,
            "title": "历史补录业绩A",
            "year": 2024,
            "region": "华东",
            "industry": "港口",
            "machine_type": "门座式起重机",
            "customer_name": "真实历史客户",
            "items": [
                {"supply_type": "电缆卷筒", "name": "电缆卷筒", "model": "M-1", "qty": "2", "unit": "台", "actual_delivery_date": None},
            ],
        },
        format="json",
    )
    assert r_ok.status_code == 201, r_ok.content
    pid = r_ok.json()["id"]
    assert r_ok.json()["status"] == "PENDING"
    assert r_ok.json()["legal_entity"] == base["ents"][0].id
    items = list(PerformanceItem.objects.filter(performance_id=pid))
    assert len(items) == 1
    assert items[0].actual_delivery_date is None

    # 4. MANUAL 来源的 PENDING 业绩允许继续增补/修改明细，但 PENDING 不进入统计与导出
    ri = a.post("/api/performance-items/", {"performance": pid, "supply_type": "集电滑环", "name": "集电滑环", "qty": "3", "unit": "套", "actual_delivery_date": "2024-06-12"}, format="json")
    assert ri.status_code == 201, ri.content
    assert PerformanceItem.objects.filter(performance_id=pid).count() == 2

    # 负责人确认后才进入已确认状态
    assert leader.post(f"/api/performances/{pid}/approve/").status_code == 200
    assert Performance.objects.get(pk=pid).status == "CONFIRMED"
