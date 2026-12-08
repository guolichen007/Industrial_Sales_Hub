"""R03-06：业绩多条件组合筛选、按明细精确导出（杜绝跨明细误匹配）与动态输出列白名单。"""
import io
from datetime import date

import pytest
from openpyxl import load_workbook

from apps.organizations.models import BusinessOption
from apps.performances.models import Performance, PerformanceItem

pytestmark = pytest.mark.django_db


def test_r03_06_item_level_filter_and_dynamic_columns(client_for, base, users):
    """验证任务书 10.5 重点场景：
    制动器 2025-02-01 + 电缆卷筒 2026-01-10 + 集电滑环 2026-06-12（均属 Bolenteck 对应主体，挂在同一业绩下）
    选 公司=ent0 + 产品=电缆卷筒+集电滑环 + 日期=2026-01-01..2026-12-31 → 只输出后两条，绝不输出制动器！
    且验证：未勾选列绝不进入 PDF/Excel，敏感字段被白名单拒绝。"""
    a = client_for("assistant")
    ent_b = base["ents"][0]
    ent_other = base["ents"][1]
    opt_brake, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="制动器", defaults={"active": True})
    opt_reel, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="电缆卷筒", defaults={"active": True})
    opt_slip, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="集电滑环", defaults={"active": True})

    # 同一已确认+双授权业绩下同时挂三条明细（检验是否按单条明细联合筛选！）
    perf1 = Performance.objects.create(
        project=base["p_sales"], legal_entity=ent_b, source="MANUAL", status="CONFIRMED",
        title="联合筛选测试项目", year=2026, machine_type="门座式起重机", customer_name="华东港务客户",
        internal_amount="999999.00", remark="高度机密内部备注",
        public_customer_name_authorized=True, public_project_name_authorized=True, created_by=users["assistant"],
    )
    # 明细 1：制动器 2025-02-01（不符合产品也不符合 2026 日期）
    PerformanceItem.objects.create(performance=perf1, supply_option=opt_brake, supply_type="制动器", name="制动器", qty="4", unit="台", actual_delivery_date=date(2025, 2, 1))
    # 明细 2：电缆卷筒 2026-01-10（符合）
    PerformanceItem.objects.create(performance=perf1, supply_option=opt_reel, supply_type="电缆卷筒", name="电缆卷筒", qty="2", unit="台", actual_delivery_date=date(2026, 1, 10))
    # 明细 3：集电滑环 2026-06-12（仅历史字符串无 supply_option 外键，验证历史兼容！）
    PerformanceItem.objects.create(performance=perf1, supply_option=None, supply_type="集电滑环", name="集电滑环", qty="3", unit="套", actual_delivery_date=date(2026, 6, 12))
    # 明细 4：无交付日期（不得导出）
    PerformanceItem.objects.create(performance=perf1, supply_option=opt_reel, supply_type="电缆卷筒", name="未交付卷筒", qty="1", unit="台", actual_delivery_date=None)

    # 反例：另一公司同日期同产品（必须被 company 过滤掉）
    perf_other_ent = Performance.objects.create(
        project=base["p_other"], legal_entity=ent_other, source="MANUAL", status="CONFIRMED",
        title="其他公司项目", year=2026, customer_name="其他客户",
        public_customer_name_authorized=True, public_project_name_authorized=True, created_by=users["assistant"],
    )
    PerformanceItem.objects.create(performance=perf_other_ent, supply_option=opt_reel, supply_type="电缆卷筒", name="电缆卷筒", qty="1", unit="台", actual_delivery_date=date(2026, 3, 1))

    # 反例：PENDING 业绩（不得导出）
    perf_pending = Performance.objects.create(
        project=base["p_sales"], legal_entity=ent_b, source="MANUAL", status="PENDING",
        title="待核实项目", year=2026, customer_name="待核实客户",
        public_customer_name_authorized=True, public_project_name_authorized=True, created_by=users["assistant"],
    )
    PerformanceItem.objects.create(performance=perf_pending, supply_option=opt_reel, supply_type="电缆卷筒", name="电缆卷筒", qty="1", unit="台", actual_delivery_date=date(2026, 4, 1))

    # 反例：未授权名称（不得导出）
    perf_unauth = Performance.objects.create(
        project=base["p_sales"], legal_entity=ent_b, source="MANUAL", status="CONFIRMED",
        title="未授权项目", year=2026, customer_name="未授权客户",
        public_customer_name_authorized=False, public_project_name_authorized=True, created_by=users["assistant"],
    )
    PerformanceItem.objects.create(performance=perf_unauth, supply_option=opt_reel, supply_type="电缆卷筒", name="电缆卷筒", qty="1", unit="台", actual_delivery_date=date(2026, 4, 1))

    # 1. 列表多条件筛选（company AND (reel OR slip)）
    rl = a.get(f"/api/performances/?legal_entity={ent_b.id}&supply_type_ids={opt_reel.id},{opt_slip.id}")
    assert rl.status_code == 200
    assert all(x["legal_entity"] == ent_b.id for x in rl.json())
    assert any(x["id"] == perf1.id for x in rl.json())

    # 2. 外部业绩预览：只返回后两条（电缆卷筒 + 集电滑环），绝不含制动器；且只返回勾选列（不含 qty）
    cols = ["customer_name", "project_name", "machine_type", "supply_type", "delivery_date"]
    body = {
        "company": ent_b.id,
        "supply_type_ids": [opt_reel.id, opt_slip.id],
        "date_from": "2026-01-01",
        "date_to": "2026-12-31",
        "columns": cols,
    }
    rp = a.post("/api/performances/customer-export/preview/", body, format="json")
    assert rp.status_code == 200, rp.content
    pdata = rp.json()
    assert pdata["total"] == 2
    types = {r["supply_type"] for r in pdata["rows"]}
    assert types == {"电缆卷筒", "集电滑环"}
    for r in pdata["rows"]:
        assert "qty" not in r
        assert "internal_amount" not in r
        assert "remark" not in r

    # 3. 导出 Excel：只含 序号 + 5 个勾选列，不含 数量、内部金额、备注
    rx = a.post("/api/performances/customer-export/xlsx/", body, format="json")
    assert rx.status_code == 200, rx.content
    wb = load_workbook(io.BytesIO(rx.content))
    ws = wb.active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert headers == ["序号", "客户名称", "项目名称", "主机类型", "产品类型", "交付日期"]
    assert ws.max_row == 3  # 1 表头 + 2 数据行
    assert ws.cell(2, 1).value == 1
    assert ws.cell(3, 1).value == 2
    # 交付日期列为真实 Excel 日期类型
    assert isinstance(ws.cell(2, 6).value, date) or hasattr(ws.cell(2, 6).value, "year")

    # 4. 导出 PDF 成功且为有效 PDF
    rpdf = a.post("/api/performances/customer-export/pdf/", body, format="json")
    assert rpdf.status_code == 200
    assert rpdf.content.startswith(b"%PDF")

    # 5. 非法敏感列与空列被拒绝
    assert a.post("/api/performances/customer-export/preview/", {**body, "columns": []}, format="json").status_code == 400
    assert a.post("/api/performances/customer-export/preview/", {**body, "columns": ["customer_name", "internal_amount"]}, format="json").status_code == 400
    assert a.post("/api/performances/customer-export/preview/", {**body, "columns": ["order_ref"]}, format="json").status_code == 400
