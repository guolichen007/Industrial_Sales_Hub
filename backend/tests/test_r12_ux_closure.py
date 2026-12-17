"""R12 真实用户反馈闭环与触类旁通回归测试：
1. 全部二进制导出/预览接口兼容严格 Accept 头（彻底消除 HTTP 406 无法满足 Accept 头错误）。
2. 业务下拉字典 10 类预置（含 A/B/C 默认发件人、交货期、质保期、付款方式、单位、常用参数项）与保存自动入库复用。
3. 产品目录、快速建产品、手工行、报价行编辑的描述说明与技术参数全链路闭环及 PDF 呈现。
4. 业绩台账项目名称可选、合同签订日期与明细预览展示、内部 Excel 导出 11 列完整覆盖。
"""
import io

import openpyxl
import pytest

from apps.organizations.models import BusinessOption, LegalEntity
from apps.performances.models import Performance, PerformanceItem
from apps.products.models import Product, ProductCategory

pytestmark = pytest.mark.django_db

STRICT_EXPORT_ACCEPT = "application/pdf,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_binary_endpoints_accept_strict_export_header_no_406(client_for, base, users):
    """复现并彻底修复反馈第 5 页：携带严格 Accept 头导出 PDF/Excel 不得返回 HTTP 406。"""
    leader = client_for("leader")
    assistant = client_for("assistant")
    ent_a = base["ents"][0]
    acc = base["accs"][0]

    # 创建一条已确认且允许外部导出的业绩与交付明细
    perf = Performance.objects.create(
        title="港口卸船机项目",
        year=2026,
        signed_on="2026-06-15",
        legal_entity=ent_a,
        customer_name="测试港口集团",
        region="山东",
        industry="港口",
        machine_type="卸船机",
        product_summary="卷筒电缆",
        status="CONFIRMED",
        publishable=True,
        public_customer_name_authorized=True,
        public_project_name_authorized=True,
        created_by=users["leader"],
    )
    PerformanceItem.objects.create(
        performance=perf,
        supply_type="卷筒电缆",
        name="中压卷筒电缆",
        model="PROTOLON-3x35",
        qty=2,
        unit="套",
        actual_delivery_date="2026-08-01",
    )

    payload = {
        "legal_entity": ent_a.id,
    }
    # 1. 外部业绩表 PDF / Excel（之前触发 406 的原发点）
    r_pdf = leader.post(
        "/api/performances/customer-export/pdf/",
        payload,
        format="json",
        HTTP_ACCEPT=STRICT_EXPORT_ACCEPT,
    )
    assert r_pdf.status_code == 200, r_pdf.content[:200]
    assert r_pdf.content.startswith(b"%PDF")

    r_xlsx = leader.post(
        "/api/performances/customer-export/xlsx/",
        payload,
        format="json",
        HTTP_ACCEPT=STRICT_EXPORT_ACCEPT,
    )
    assert r_xlsx.status_code == 200, r_xlsx.content[:200]
    assert r_xlsx.content[:2] == b"PK"

    # 2. 内部业绩表 Excel / PDF
    r_int_xlsx = leader.get("/api/performances/export/", HTTP_ACCEPT=STRICT_EXPORT_ACCEPT)
    assert r_int_xlsx.status_code == 200
    assert r_int_xlsx.content[:2] == b"PK"

    r_int_pdf = leader.get("/api/performances/export-pdf/", HTTP_ACCEPT=STRICT_EXPORT_ACCEPT)
    assert r_int_pdf.status_code == 200
    assert r_int_pdf.content.startswith(b"%PDF")

    # 3. 触类旁通：报价预览 PDF 同样支持严格 Accept 头
    q = assistant.post(
        "/api/quotations/",
        {"legal_entity": ent_a.id, "recipient": acc.id},
        format="json",
    )
    assert q.status_code == 201, q.content
    rev_id = q.json()["latest"]["id"]
    r_qprev = assistant.get(f"/api/quote-revisions/{rev_id}/preview/", HTTP_ACCEPT=STRICT_EXPORT_ACCEPT)
    assert r_qprev.status_code == 200, r_qprev.content[:200]
    assert r_qprev.content.startswith(b"%PDF")


def test_business_options_seeded_and_auto_learn_across_modules(client_for, base):
    """验证 10 类预置业务字典、A/B/C 默认发件人回退、以及各模块保存时自动收录新值。"""
    assistant = client_for("assistant")
    leader = client_for("leader")
    ent_a = base["ents"][0]
    acc = base["accs"][0]

    # 1. kinds 接口覆盖全部 10 类
    rk = assistant.get("/api/business-options/kinds/")
    assert rk.status_code == 200
    kinds = {x["kind"] for x in rk.json()}
    assert {
        "INDUSTRY",
        "MACHINE_TYPE",
        "SUPPLY_TYPE",
        "REGION",
        "DELIVERY_TERM",
        "WARRANTY_TERM",
        "PAYMENT_TERM",
        "SENDER",
        "UNIT",
        "PARAM_LABEL",
    }.issubset(kinds)

    # 2. 核对反馈中要求的全部预设词条
    senders = {x["name"]: x["meta"] for x in assistant.get("/api/business-options/?kind=SENDER").json()}
    assert senders["刘洋"]["phone"] == "15313020177"
    assert senders["刘洋"]["email"] == "info@bolenteck.com"
    assert senders["高齐"]["phone"] == "17600677889"
    assert senders["高齐"]["email"] == "info@field-international.cn"
    assert senders["谭莉"]["phone"] == "13716636678"
    assert senders["谭莉"]["email"] == "tan.li@kelad.cn"

    deliveries = {x["name"] for x in assistant.get("/api/business-options/?kind=DELIVERY_TERM").json()}
    assert {"现货", "1个月", "2个月", "3个月"}.issubset(deliveries)

    warranties = {x["name"] for x in assistant.get("/api/business-options/?kind=WARRANTY_TERM").json()}
    assert {"交货后18个月或者投入使用后12个月，先到为准。", "12个月", "24个月"}.issubset(warranties)

    payments = {x["name"] for x in assistant.get("/api/business-options/?kind=PAYMENT_TERM").json()}
    assert {"30%预付款，70%提货款", "100%提货款", "100%到货款", "20%预付款，80%到货款"}.issubset(payments)

    # 3. 权限隔离不回归：销售/财务/管理员仍不可直接写字典接口
    for who in ("sales", "finance", "admin"):
        assert client_for(who).post("/api/business-options/", {"kind": "DELIVERY_TERM", "name": "6个月"}, format="json").status_code == 403

    # 4. 公司未显式设置 default_sender_name 时，自动按 A/B/C 匹配对应默认发件人
    ent_a = LegalEntity.objects.get(pk=ent_a.id)
    ent_a.default_sender_name = ""
    ent_a.default_sender_phone = ""
    ent_a.default_sender_email = ""
    ent_a.save(update_fields=["default_sender_name", "default_sender_phone", "default_sender_email"])

    q = assistant.post(
        "/api/quotations/",
        {"legal_entity": ent_a.id, "recipient": acc.id},
        format="json",
    )
    assert q.status_code == 201, q.content
    rev_id = q.json()["latest"]["id"]
    rev = assistant.get(f"/api/quote-revisions/{rev_id}/").json()
    assert rev["sender_name"] == "刘洋"
    assert rev["sender_phone"] == "15313020177"
    assert rev["sender_email"] == "info@bolenteck.com"

    # 5. 在报价中保存自定义条款/发件人 → 自动入库 BusinessOption，下次直接下拉可见
    upd = assistant.patch(
        f"/api/quote-revisions/{rev['id']}/",
        {
            "expected_version": rev["lock_version"],
            "delivery_terms": "45天内分批交货",
            "warranty": "验收合格后15个月",
            "payment_terms": "40%预付款，60%发货前",
            "sender_name": "赵工",
            "sender_phone": "13800009999",
            "sender_email": "zhao@example.com",
        },
        format="json",
    )
    assert upd.status_code == 200, upd.content
    assert BusinessOption.objects.filter(kind="DELIVERY_TERM", name="45天内分批交货").exists()
    assert BusinessOption.objects.filter(kind="WARRANTY_TERM", name="验收合格后15个月").exists()
    assert BusinessOption.objects.filter(kind="PAYMENT_TERM", name="40%预付款，60%发货前").exists()
    zhao = BusinessOption.objects.get(kind="SENDER", name="赵工")
    assert zhao.meta.get("phone") == "13800009999"
    assert zhao.meta.get("email") == "zhao@example.com"

    # 6. 在项目快速创建中输入自定义行业、主机、地区 → 自动入库复用
    rp = assistant.post(
        "/api/quotations/quick-create-project/",
        {"name": "海工新项目", "industry": "海洋工程", "machine_type": "浮吊", "region": "海南"},
        format="json",
    )
    assert rp.status_code == 201, rp.content
    assert BusinessOption.objects.filter(kind="INDUSTRY", name="海洋工程").exists()
    assert BusinessOption.objects.filter(kind="MACHINE_TYPE", name="浮吊").exists()
    assert BusinessOption.objects.filter(kind="REGION", name="海南").exists()

    # 7. 产品参数自动入库 PARAM_LABEL
    cat = ProductCategory.objects.first()
    rprod = leader.post(
        "/api/products/",
        {
            "sku": "FB-800-UX",
            "brand": "Field",
            "category": cat.id,
            "name": "防爆盘式制动器",
            "model": "FB-800",
            "technical_desc": "适用于高湿防爆港口环境",
            "params": [{"label": "防爆等级", "value": "Ex d IIB T4", "unit": ""}],
        },
        format="json",
    )
    assert rprod.status_code == 201, rprod.content
    assert BusinessOption.objects.filter(kind="PARAM_LABEL", name="防爆等级").exists()


def test_product_and_quote_line_params_description_full_roundtrip(client_for, base):
    """验证产品默认描述/参数继承到报价行、报价行新增参数自动勾选展示、以及模板 A PDF 输出。"""
    assistant = client_for("assistant")
    leader = client_for("leader")
    ent_a = base["ents"][0]
    acc = base["accs"][0]
    cat = ProductCategory.objects.first()

    prod = Product.objects.create(
        sku="B-FLEX-3X25",
        brand="Bolenteck",
        category=cat,
        name="耐弯曲卷筒电缆",
        model="B-FLEX-3x25",
        technical_desc="PUR外护套耐拖拽",
        params=[{"label": "额定电压", "value": "0.6/1", "unit": "kV"}],
    )
    q = assistant.post(
        "/api/quotations/",
        {"legal_entity": ent_a.id, "recipient": acc.id},
        format="json",
    )
    assert q.status_code == 201, q.content
    rev = q.json()["latest"]

    # 1. 从产品库加行：自动继承 technical_desc 与 params
    add_r = assistant.post(
        f"/api/quote-revisions/{rev['id']}/lines/",
        {"product": prod.id, "qty": "2", "unit": "米", "unit_price": "180"},
        format="json",
    )
    assert add_r.status_code == 201, add_r.content
    line = add_r.json()["lines"][-1]
    assert line["description"] == "PUR外护套耐拖拽"
    assert line["params"] == [{"key": "额定电压", "label": "额定电压", "value": "0.6/1", "unit": "kV"}]
    assert "额定电压" in line["visible_param_keys"]

    # 2. 在报价行编辑描述并新增一条参数 → 新参数自动加入 visible_param_keys 且自动入库 PARAM_LABEL
    edit_r = assistant.patch(
        f"/api/quote-revisions/{rev['id']}/lines/{line['id']}/",
        {
            "description": "升级版PUR外护套耐低温-40℃",
            "params": [
                {"label": "额定电压", "value": "0.6/1", "unit": "kV"},
                {"label": "弯曲半径", "value": "6D", "unit": ""},
            ],
            "unit": "卷",
        },
        format="json",
    )
    assert edit_r.status_code == 200, edit_r.content
    edited = next(x for x in edit_r.json()["lines"] if x["id"] == line["id"])
    assert edited["description"] == "升级版PUR外护套耐低温-40℃"
    param_by_label = {p["label"]: p["key"] for p in edited["params"]}
    assert "弯曲半径" in param_by_label
    assert param_by_label["弯曲半径"] in edited["visible_param_keys"]
    assert BusinessOption.objects.filter(kind="PARAM_LABEL", name="弯曲半径").exists()
    assert BusinessOption.objects.filter(kind="UNIT", name="卷").exists()

    # 3. 手工行同样支持描述说明 + 技术参数
    manual_r = assistant.post(
        f"/api/quote-revisions/{rev['id']}/lines/",
        {
            "name": "配套防水接头",
            "model": "GL-M40",
            "description": "316L不锈钢材质",
            "params": [{"label": "防护等级", "value": "IP68", "unit": ""}],
            "qty": "4",
            "unit": "只",
            "unit_price": "120",
        },
        format="json",
    )
    assert manual_r.status_code == 201, manual_r.content
    mline = manual_r.json()["lines"][-1]
    assert mline["description"] == "316L不锈钢材质"
    m_by_label = {p["label"]: p["key"] for p in mline["params"]}
    assert m_by_label["防护等级"] in mline["visible_param_keys"]

    # 4. 预览模板 A PDF 成功渲染（不崩溃、返回有效 PDF）
    prev = leader.get(f"/api/quote-revisions/{rev['id']}/preview/")
    assert prev.status_code == 200, prev.content[:200]
    assert prev.content.startswith(b"%PDF")


def test_performance_optional_project_name_and_ledger_columns(client_for, base):
    """验证反馈第 4/5 页：项目名称可留空、合同签订日期与明细预览展示、内部 Excel 导出含全部 11 列。"""
    leader = client_for("leader")
    ent_b = base["ents"][1]

    # 1. 完全空白（无项目名称/客户/产品/明细）应被拒绝
    bad = leader.post("/api/performances/", {"year": 2026}, format="json")
    assert bad.status_code == 400

    # 2. 不填项目名称，仅填客户 + 合同签订日期 + 供货明细 → 成功创建
    ok = leader.post(
        "/api/performances/",
        {
            "title": "",
            "year": 2026,
            "signed_on": "2026-05-20",
            "legal_entity": ent_b.id,
            "customer_name": "华能某发电有限公司",
            "region": "江苏",
            "industry": "电力",
            "machine_type": "翻车机",
            "items": [
                {
                    "supply_type": "制动器",
                    "name": "电力液压盘式制动器",
                    "model": "YPZ2-III",
                    "qty": "3",
                    "unit": "套",
                }
            ],
        },
        format="json",
    )
    assert ok.status_code == 201, ok.content
    data = ok.json()
    assert data["title"] == ""
    assert data["contract_signed_on"] == "2026-05-20"
    assert len(data["items_preview"]) == 1
    assert data["items_preview"][0]["name"] == "电力液压盘式制动器"
    assert data["items_preview"][0]["model"] == "YPZ2-III"
    assert data["items_preview"][0]["unit"] == "套"

    # 3. 内部 Excel 导出包含全部 11 个指定字段
    exp = leader.get("/api/performances/export/")
    assert exp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp.content))
    ws = wb.active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    for expected in ("合同签订日期", "所属公司", "客户名称", "项目名称", "地区", "行业", "主机类型", "产品名称", "产品型号", "单位", "数量"):
        assert expected in headers, headers
