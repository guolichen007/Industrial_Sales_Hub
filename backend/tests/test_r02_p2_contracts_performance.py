"""R02 P2：合同/订单/供货/业绩（N05/N07/N09/N06 定向回归）。"""
import io
import subprocess
import tempfile
from decimal import Decimal

import pytest

pytestmark = pytest.mark.django_db

from apps.contracts.models import ContractDocument, ContractRevision, OrderConfirmation
from apps.organizations.models import BusinessOption, TemplateSignoff
from apps.performances.models import Performance, PerformanceItem


def pdf_text(pdf: bytes) -> str:
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(pdf)
            path = f.name
        return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=30).stdout
    except FileNotFoundError:
        pytest.skip("需要 pdftotext")


def sign_contract_template(entity, leader):
    return TemplateSignoff.objects.create(entity=entity, template_key="CONTRACT", template_version=ContractRevision.TEMPLATE_VERSION,
                                          config_sha256=entity.contract_signoff_config_sha256(), config={}, note="合同模板核对后批准", signed_by=leader)


def make_frozen_quote(make_quote, project=None, entity=None, lines=((0, "2", "0"),)):
    qid, rid = make_quote(project=project, entity=entity, lines=lines)
    return qid, rid


def _order_payload(client, project, entity, customer, **kw):
    data = {"project": project.id, "legal_entity": entity.id, "customer": customer.id, "basis": "CONTRACT",
            "order_ref": "", "signed_on": "2026-12-02", "contract_amount": "1000.00", **kw}
    return client.post("/api/order-confirmations/", data, format="json")


# ============================================================ N05 关联报价搜索 / 外部号可空 / 内部编号
def test_N05_01_quotation_options_frozen_only_and_filters(client_for, base, make_quote):
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote)
    rows = a.get(f"/api/quotations/options/?project={base['p_sales'].id}").json()["results"]
    assert any(r["id"] == rid and r["quote"] == qid for r in rows), rows
    hit = next(r for r in rows if r["id"] == rid)
    assert hit["code"].endswith("-V1") and hit["customer"] == base["accs"][0].id and hit["legal_entity"] == base["ents"][0].id
    # 项目过滤：其他项目无结果
    assert all(r["quote"] != qid for r in a.get(f"/api/quotations/options/?project={base['p_other'].id}").json()["results"])
    # q 搜索命中编号
    assert any(r["quote"] == qid for r in a.get(f"/api/quotations/options/?q={hit['quote_code']}").json()["results"])
    # 草稿版本不出现：创建新报价未 render
    q2 = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    assert all(r["quote"] != q2["id"] for r in a.get(f"/api/quotations/options/?project={base['p_sales'].id}").json()["results"])


def test_N05_01_options_exclude_trial_and_cancelled(client_for, base, make_quote):
    a = client_for("assistant")
    # 试用报价：撤销主体模板签收后 render → is_trial
    from django.utils import timezone

    so = base["ents"][0].current_signoff()
    so.revoked_at = timezone.now()
    so.save()
    q = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    rid = q["latest"]["id"]
    a.post(f"/api/quote-revisions/{rid}/lines/", {"product": base["prods"][0].id, "qty": "1"}, format="json")
    assert a.post(f"/api/quote-revisions/{rid}/render/", {"trial": True}, format="json").status_code == 200
    assert all(r["quote"] != q["id"] for r in a.get(f"/api/quotations/options/?project={base['p_sales'].id}").json()["results"])
    # 恢复签收
    from apps.accounts.models import User
    from apps.quotations.pdf import TEMPLATE_VERSION

    TemplateSignoff.objects.create(entity=base["ents"][0], template_key=base["ents"][0].template_key, template_version=TEMPLATE_VERSION,
                                   config_sha256=base["ents"][0].signoff_config_sha256(), config={}, note="恢复签收", signed_by=User.objects.get(username="leader"))
    # 取消的报价不出现
    from apps.quotations.models import Quote

    qid2, rid2 = make_frozen_quote(make_quote)
    Quote.objects.filter(pk=qid2).update(status="CANCELLED")
    assert all(r["quote"] != qid2 for r in a.get(f"/api/quotations/options/").json()["results"])


def test_N05_02_order_without_ref_requires_reason_then_confirms(client_for, base):
    a = client_for("assistant")
    # 无号 + 无依据说明 → 确认时 400
    r = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], confirm_now=True)
    assert r.status_code == 400 and "依据" in str(r.json()), r.json()
    # 无号 + 依据说明 → 201，内部编号 OC-主体-年-流水，order_ref 空
    r = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], reason="无编号纸质合同，采购已邮件确认", confirm_now=True)
    assert r.status_code == 201, r.json()
    d = r.json()
    assert d["order_ref"] == "" and d["internal_code"].startswith(f"OC-{base['ents'][0].code}-") and d["status"] == "CONFIRMED"
    assert OrderConfirmation.objects.get(pk=d["id"]).internal_code == d["internal_code"]


def test_N05_02_duplicate_ref_idempotency_and_similar_hint(client_for, base, make_quote):
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote)
    # 外部号规范 + 有效唯一：重复 409
    r1 = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="  xc-2026-001 ", signed_on="2026-12-01", reason="邮件订单", confirm_now=True)
    assert r1.status_code == 201, r1.json()
    assert r1.json()["order_ref"] == "xc-2026-001"  # 展示保留输入；唯一性按规范化值（大写/去空白）判定
    r2 = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="xc-2026-001", signed_on="2026-12-01", reason="重复", confirm_now=True)
    assert r2.status_code == 409 and "duplicate_order" in str(r2.json())
    # 幂等：同键同内容 200 返回同记录；同键不同内容 409
    payload = {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "customer": base["accs"][0].id, "basis": "CONTRACT",
               "order_ref": "", "signed_on": "2026-12-03", "contract_amount": "888.00", "reason": "无编号订单", "confirm_now": True,
               "idempotency_key": "r02-n05-key1",
               "supply_lines": [{"supply_type": "制动器", "name": "安全制动器", "qty": "2", "unit": "台"}]}
    ra = a.post("/api/order-confirmations/", payload, format="json")
    assert ra.status_code == 201, ra.json()
    rb = a.post("/api/order-confirmations/", payload, format="json")
    assert rb.status_code == 200 and rb.json()["id"] == ra.json()["id"]
    payload2 = dict(payload, supply_lines=[{"supply_type": "制动器", "name": "安全制动器", "qty": "3", "unit": "台"}])
    rc = a.post("/api/order-confirmations/", payload2, format="json")
    assert rc.status_code == 409 and "idempotency" in str(rc.json())
    # 高度相似（同项目/客户/日期/金额/明细、无外部号）→ 提示可能重复
    rd = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], signed_on="2026-12-03", contract_amount="888.00",
                        reason="补充订单", confirm_now=True, supply_lines=[{"supply_type": "制动器", "name": "安全制动器", "qty": "2", "unit": "台"}])
    assert rd.status_code == 201 and rd.json().get("similar_order") == ra.json()["id"], rd.json()


def test_N05_02_revision_binding_fixed_not_drift(client_for, base, make_quote):
    """绑定 Vn 固定具体版本；V2 生成后不漂移。"""
    a = client_for("assistant")
    qid, rid1 = make_frozen_quote(make_quote)
    v2 = a.post(f"/api/quotations/{qid}/revisions/", {}, format="json")
    assert v2.status_code == 201
    rid2 = v2.json()["id"]
    a.post(f"/api/quote-revisions/{rid2}/lines/", {"product": base["prods"][0].id, "qty": "5", "unit_price": "39000.00"}, format="json")
    a.post(f"/api/quote-revisions/{rid2}/render/")
    r = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, quote_revision=rid1, order_ref="FIX-REV-01", signed_on="2026-12-01", reason="x", confirm_now=True)
    assert r.status_code == 201 and r.json()["quote_revision"] == rid1
    # 未指定版本时默认取最新冻结版本（V2）
    r2 = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="FIX-REV-02", signed_on="2026-12-01", reason="x", confirm_now=True)
    assert r2.status_code == 201 and r2.json()["quote_revision"] == rid2


# ============================================================ N07 结构化供货行
def test_N07_01_supply_lines_copied_on_confirm(client_for, base, make_quote):
    from apps.organizations.models import normalize_name

    a = client_for("assistant")
    opt, _ = BusinessOption.objects.get_or_create(kind="SUPPLY_TYPE", name="制动器")
    base["prods"][0].supply_type = opt
    base["prods"][0].save()
    qid, rid = make_frozen_quote(make_quote, lines=((0, "2", "0"),))
    r = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="SUP-01", signed_on="2026-12-01", reason="x", confirm_now=True)
    assert r.status_code == 201, r.json()
    o = OrderConfirmation.objects.get(pk=r.json()["id"])
    lines = list(o.supply_lines.all())
    assert len(lines) == 1 and lines[0].supply_type == "制动器" and lines[0].qty == Decimal("2") and lines[0].unit == base["prods"][0].unit
    assert r.json()["supply_lines"][0]["supply_type"] == "制动器"
    # 业绩 product_summary 由结构化行生成
    perf = Performance.objects.get(order_confirmation=o)
    assert "制动器" in perf.product_summary
    # 业绩自动复制交付行（无实际日期）
    assert PerformanceItem.objects.filter(performance=perf, actual_delivery_date__isnull=True).count() == 1


def test_N07_01_manual_supply_lines_without_quote(client_for, base):
    a = client_for("assistant")
    r = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], order_ref="MAN-01", signed_on="2026-12-01", reason="线下订单", confirm_now=True,
                       supply_lines=[{"supply_type": "电缆卷筒", "name": "卷筒", "qty": "3", "unit": "套"}, {"supply_type": "备件", "name": "密封件", "qty": "100", "unit": "件"}])
    assert r.status_code == 201, r.json()
    lines = r.json()["supply_lines"]
    assert len(lines) == 2 and {l["supply_type"] for l in lines} == {"电缆卷筒", "备件"}


def test_N07_01_bad_supply_lines_rejected(client_for, base):
    a = client_for("assistant")
    r = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], order_ref="BAD-01", reason="x", confirm_now=True, supply_lines=[{"supply_type": "制动器", "qty": "0", "unit": "台"}])
    assert r.status_code == 400, r.json()
    r2 = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], order_ref="BAD-02", reason="x", confirm_now=True, supply_lines=[{"supply_type": "制动器", "qty": "-1", "unit": "台"}])
    assert r2.status_code == 400


# ============================================================ N09 合同文档生命周期
def _contract_payload(base, **kw):
    return {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "customer": base["accs"][0].id, **kw}


def _fill_clauses(a, rev):
    return a.patch(f"/api/contract-revisions/{rev}/", {"expected_version": 0, "delivery_terms": "合同生效后30天", "payment_terms": "预付30%，货到付清", "acceptance_terms": "到货验收", "warranty_terms": "12个月"}, format="json")


def test_N09_01_contract_from_frozen_quote_prefill(client_for, base, make_quote, users):
    sign_contract_template(base["ents"][0], users["leader"])
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote, lines=((0, "2", "0"),))
    r = a.post("/api/contract-documents/", {**_contract_payload(base), "source_quote_revision": rid}, format="json")
    assert r.status_code == 201, r.json()
    d = r.json()
    assert d["internal_code"].startswith(f"CT-{base['ents'][0].code}-") and d["status"] == "DRAFT"
    rev = d["current_revision_id"]
    lines = a.get(f"/api/contract-revisions/{rev}/lines/").json()
    assert len(lines) == 1 and lines[0]["qty"] == "2.000"
    # 明细金额后端权威：行含税金额 = 数量 × 含税单价（产品0基价 39000 → 78000.00）
    assert Decimal(lines[0]["line_gross"]) == Decimal(lines[0]["qty"]) * Decimal(lines[0]["unit_price"]) == Decimal("78000.00")
    # 无项目报价→合同必须选真实项目；主体/客户与报价不一致被拒
    r2 = a.post("/api/contract-documents/", {**_contract_payload(base, project=base["p_other"].id), "source_quote_revision": rid}, format="json")
    assert r2.status_code == 400 and "项目" in str(r2.json())
    r3 = a.post("/api/contract-documents/", {**_contract_payload(base, customer=base["accs"][1].id), "source_quote_revision": rid}, format="json")
    assert r3.status_code == 400 and "客户" in str(r3.json())


def test_N09_01_offline_contract_without_quote(client_for, base, users):
    sign_contract_template(base["ents"][0], users["leader"])
    a = client_for("assistant")
    r = a.post("/api/contract-documents/", _contract_payload(base, title="备件采购合同", request_id="r02-n09-offline-1"), format="json")
    assert r.status_code == 201, r.json()
    d = r.json()
    assert d["source_quote_revision"] is None and d["title"] == "备件采购合同"
    rev = d["current_revision_id"]
    # 幂等重放
    r2 = a.post("/api/contract-documents/", _contract_payload(base, title="备件采购合同", request_id="r02-n09-offline-1"), format="json")
    assert r2.status_code == 200 and r2.json()["id"] == d["id"]


def test_N09_02_draft_preview_watermark_and_render_freezes(client_for, base, users):
    sign_contract_template(base["ents"][0], users["leader"])
    a = client_for("assistant")
    doc = a.post("/api/contract-documents/", _contract_payload(base), format="json").json()
    rev = doc["current_revision_id"]
    a.post(f"/api/contract-revisions/{rev}/lines/", {"lines": [{"supply_type": "制动器", "name": "安全制动器", "qty": "2", "unit": "台", "unit_price": "1000.00", "tax_rate": "0.13"}]}, format="json")
    # 必要条款缺失 → render 400
    r = a.post(f"/api/contract-revisions/{rev}/render/")
    assert r.status_code == 400 and "请填写" in str(r.json())
    # 草稿预览水印
    prev = a.get(f"/api/contract-revisions/{rev}/preview/")
    assert prev.status_code == 200 and prev["Content-Type"] == "application/pdf"
    text = pdf_text(prev.content)
    assert "草稿预览" in text and "未签署" in text  # 页首非旋转红字说明（斜向水印文本抽取顺序不稳定，以页首说明与元数据为准）
    assert "含税" in text  # 明细含税表头
    # 补条款 → render 201：冻结、快照、哈希
    assert _fill_clauses(a, rev).status_code == 200
    r = a.post(f"/api/contract-revisions/{rev}/render/")
    assert r.status_code == 201, r.json()
    d = r.json()
    assert d["status"] == "GENERATED" and d["pdf_sha256"] and d["snapshot_sha256"]
    # 冻结后 PATCH / 明细修改 → 409
    assert a.patch(f"/api/contract-revisions/{rev}/", {"expected_version": 1, "payment_terms": "x"}, format="json").status_code == 409
    assert a.post(f"/api/contract-revisions/{rev}/lines/", {"lines": [{"name": "x", "qty": "1", "unit_price": "1"}]}, format="json").status_code == 409
    # 正式 PDF 下载与哈希校验
    dl = a.get(f"/api/contract-documents/{doc['id']}/pdf/")
    assert dl.status_code == 200 and dl["X-Content-SHA256"] == d["pdf_sha256"]


def test_N09_02_render_requires_signed_template_and_v2_preserves_v1(client_for, base, users):
    a = client_for("assistant")
    doc = a.post("/api/contract-documents/", _contract_payload(base), format="json").json()
    rev = doc["current_revision_id"]
    a.post(f"/api/contract-revisions/{rev}/lines/", {"lines": [{"supply_type": "制动器", "name": "制动器", "qty": "1", "unit": "台", "unit_price": "100.00"}]}, format="json")
    _fill_clauses(a, rev)
    r = a.post(f"/api/contract-revisions/{rev}/render/")
    assert r.status_code == 409 and "签收" in str(r.json())  # 模板未批准
    sign_contract_template(base["ents"][0], users["leader"])
    r = a.post(f"/api/contract-revisions/{rev}/render/")
    assert r.status_code == 201, r.json()
    v1_sha = r.json()["pdf_sha256"]
    # 新版本 V2 草稿；V1 文件 hash 不变
    v2 = a.post(f"/api/contract-documents/{doc['id']}/revisions/", {}, format="json")
    assert v2.status_code == 201 and v2.json()["version"] == 2 and v2.json()["status"] == "DRAFT"
    assert ContractRevision.objects.get(pk=rev).pdf_sha256 == v1_sha
    # 已有 DRAFT 时重复请求 revisions 返回同一草稿
    v2b = a.post(f"/api/contract-documents/{doc['id']}/revisions/", {}, format="json")
    assert v2b.json()["id"] == v2.json()["id"]


def test_N09_03_signing_then_order_confirms_and_locks(client_for, base, users):
    sign_contract_template(base["ents"][0], users["leader"])
    a = client_for("assistant")
    doc = a.post("/api/contract-documents/", _contract_payload(base), format="json").json()
    rev = doc["current_revision_id"]
    a.post(f"/api/contract-revisions/{rev}/lines/", {"lines": [{"supply_type": "制动器", "name": "安全制动器", "qty": "2", "unit": "台", "unit_price": "1000.00", "tax_rate": "0.13"}]}, format="json")
    _fill_clauses(a, rev)
    a.post(f"/api/contract-revisions/{rev}/render/")
    # 未生成→签署 409（生成前）；未签署→确认订单 409
    doc2 = a.post("/api/contract-documents/", _contract_payload(base), format="json").json()
    assert a.post(f"/api/contract-documents/{doc2['id']}/record-signing/", {"signed_on": "2026-12-02", "signing_note": "虚构签署依据"}, format="json").status_code == 409
    assert a.post(f"/api/contract-documents/{doc['id']}/create-order/", {}, format="json").status_code == 409
    # 登记签署（无外部号）
    r = a.post(f"/api/contract-documents/{doc['id']}/record-signing/", {"signed_on": "2026-12-02", "signing_note": "双方签字扫描件（测试虚构）", "external_ref": ""}, format="json")
    assert r.status_code == 200, r.json()
    assert r.json()["status"] == "SIGNED" and r.json()["signed_on"] == "2026-12-02"
    # 确认订单：合同基数=明细合计 2260.00；唯一业绩；项目中标锁
    r = a.post(f"/api/contract-documents/{doc['id']}/create-order/", {"request_id": "r02-n09-order-1"}, format="json")
    assert r.status_code == 201, r.json()
    oid = r.json()["order"]["id"]
    o = OrderConfirmation.objects.get(pk=oid)
    assert o.status == "CONFIRMED" and o.contract_document_id == doc["id"] and o.contract_revision_id == rev
    assert Decimal(o.contract_amount) == Decimal("2000.00")
    assert o.internal_code.startswith("OC-")
    assert Performance.objects.filter(order_confirmation=o).count() == 1
    p = base["p_sales"]
    p.refresh_from_db()
    assert p.presale_phase == "成交" and p.sales_locked_at is not None
    # 重复确认：同文档只能一单；重放返回同订单
    r2 = a.post(f"/api/contract-documents/{doc['id']}/create-order/", {"request_id": "r02-n09-order-1"}, format="json")
    assert r2.status_code == 200 and r2.json()["order"]["id"] == oid
    r3 = a.post(f"/api/contract-documents/{doc['id']}/create-order/", {"request_id": "r02-n09-order-2"}, format="json")
    assert r3.status_code == 200 and r3.json()["order"]["id"] == oid
    # 销售中标后写锁（既有规则未退化）
    s = client_for("sales")
    assert s.patch(f"/api/projects/{p.id}/", {"presale_phase": "跟进中"}, format="json").status_code == 403


def test_N09_04_cancel_rules_and_role_denials(client_for, base, users):
    sign_contract_template(base["ents"][0], users["leader"])
    a = client_for("assistant")
    doc = a.post("/api/contract-documents/", _contract_payload(base), format="json").json()
    # 商务不能取消（负责人专属）；负责人可取消未签文档
    assert a.post(f"/api/contract-documents/{doc['id']}/cancel/", {"reason": "x"}, format="json").status_code == 403
    l = client_for("leader")
    assert l.post(f"/api/contract-documents/{doc['id']}/cancel/", {"reason": "客户取消（测试）"}, format="json").status_code == 200
    # 已取消合同：修订/渲染拒绝
    assert a.post(f"/api/contract-documents/{doc['id']}/revisions/", {}, format="json").status_code == 409
    # 已确认订单的合同不能取消
    doc2 = a.post("/api/contract-documents/", _contract_payload(base), format="json").json()
    rev = doc2["current_revision_id"]
    a.post(f"/api/contract-revisions/{rev}/lines/", {"lines": [{"supply_type": "制动器", "name": "制动器", "qty": "1", "unit": "台", "unit_price": "100.00"}]}, format="json")
    _fill_clauses(a, rev)
    a.post(f"/api/contract-revisions/{rev}/render/")
    a.post(f"/api/contract-documents/{doc2['id']}/record-signing/", {"signed_on": "2026-12-02", "signing_note": "虚构签署依据"}, format="json")
    a.post(f"/api/contract-documents/{doc2['id']}/create-order/", {}, format="json")
    assert l.post(f"/api/contract-documents/{doc2['id']}/cancel/", {"reason": "x"}, format="json").status_code == 409
    # 角色矩阵：销售/财务/管理员无合同文档权限；财务不能确认合同文档订单（无 contract.doc）
    for who in ("sales", "finance", "admin"):
        c = client_for(who)
        assert c.get("/api/contract-documents/").status_code == 403
        assert c.get(f"/api/contract-revisions/{rev}/").status_code == 403
    assert client_for("finance").post(f"/api/contract-documents/{doc2['id']}/create-order/", {}, format="json").status_code == 403


def test_N09_01_contract_creation_idempotency_conflict(client_for, base):
    a = client_for("assistant")
    r1 = a.post("/api/contract-documents/", _contract_payload(base, request_id="r02-ct-key-x"), format="json")
    r2 = a.post("/api/contract-documents/", _contract_payload(base, title="不同内容", request_id="r02-ct-key-x"), format="json")
    assert r1.status_code == 201
    assert r2.status_code == 409 and "不同内容" in str(r2.json())


# ============================================================ N06 客户业绩表
def _deliver_performance(a, perf_id, line_id, qty="2", date="2026-12-05"):
    return a.patch(f"/api/performance-items/{line_id}/", {"qty": qty, "actual_delivery_date": date}, format="json")


def test_N06_01_delivery_items_and_qty_rule(client_for, base, make_quote):
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote, lines=((0, "2", "0"),))
    o = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="D-01", reason="x", confirm_now=True).json()
    perf = Performance.objects.get(order_confirmation_id=o["id"])
    items = a.get(f"/api/performance-items/?performance={perf.id}").json()
    assert len(items) == 1 and items[0]["actual_delivery_date"] is None
    # 补实际交付日期与数量（2 台确认量，先交 2 台）
    r = _deliver_performance(a, perf.id, items[0]["id"], qty="2", date="2026-12-05")
    assert r.status_code == 200 and r.json()["actual_delivery_date"] == "2026-12-05"
    # 再补一批 1 台 → 超过确认供货量 409；负责人/商务凭受控理由可调整
    r2 = a.post("/api/performance-items/", {"performance": perf.id, "source_order_line": items[0]["source_order_line"], "supply_type": "制动器", "name": "安全制动器", "qty": "1", "unit": "台", "actual_delivery_date": "2026-12-08"}, format="json")
    assert r2.status_code == 409, r2.json()
    r3 = a.post("/api/performance-items/", {"performance": perf.id, "source_order_line": items[0]["source_order_line"], "supply_type": "制动器", "name": "安全制动器", "qty": "1", "unit": "台", "actual_delivery_date": "2026-12-08", "adjust_reason": "客户补订确认（测试）"}, format="json")
    assert r3.status_code == 201, r3.json()
    # 销售不能改明细（仅读）
    s = client_for("sales")
    assert s.post("/api/performance-items/", {"performance": perf.id, "qty": "1", "unit": "台"}, format="json").status_code == 403
    # R03-05：手工待核实业绩允许先录入明细（但未确认不进入导出）；已撤销业绩禁止登记明细
    mp = a.post("/api/performances/", {"project": base["p_sales"].id, "title": "待核实业绩", "year": 2026}, format="json").json()
    assert a.post("/api/performance-items/", {"performance": mp["id"], "qty": "1", "unit": "台"}, format="json").status_code == 201
    Performance.objects.filter(pk=mp["id"]).update(status="REVOKED")
    assert a.post("/api/performance-items/", {"performance": mp["id"], "qty": "1", "unit": "台"}, format="json").status_code == 409


def test_N06_02_authorized_export_preview_pdf_xlsx(client_for, base, make_quote, users):
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote, lines=((0, "2", "0"),))
    o = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="X-01", reason="x", confirm_now=True).json()
    perf = Performance.objects.get(order_confirmation_id=o["id"])
    items = a.get(f"/api/performance-items/?performance={perf.id}").json()
    _deliver_performance(a, perf.id, items[0]["id"], qty="2", date="2026-12-05")
    # 未授权 → 无合格行
    r = a.post("/api/performances/customer-export/preview/", {"performance_ids": [perf.id]}, format="json")
    assert r.status_code == 403, r.json()  # ids 中含未授权行 → 明确拒绝
    # 授权客户与项目名称（公开审批）
    assert a.patch(f"/api/performances/{perf.id}/", {"public_customer_name_authorized": True, "public_project_name_authorized": True}, format="json").status_code == 200
    r = a.post("/api/performances/customer-export/preview/", {"performance_ids": [perf.id]}, format="json")
    assert r.status_code == 200, r.json()
    assert r.json()["total"] == 1
    row = r.json()["rows"][0]
    assert row["customer_name"] == base["accs"][0].name and row["project_name"] == base["p_sales"].name
    assert row["supply_type"] and row["delivery_date"] == "2026-12-05" and row["qty"] == "2" and row["unit"]
    # PDF：序号 + 六列表头 + 客户名/项目名；无内部字段（R03-06：序号自动生成，交付日期列）
    pdf = a.post("/api/performances/customer-export/pdf/", {"performance_ids": [perf.id], "legal_entity": base["ents"][0].id}, format="json")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    text = pdf_text(pdf.content)
    for h in ("序号", "客户名称", "项目名称", "主机类型", "产品类型", "数量", "交付日期"):
        assert h in text, h
    assert base["accs"][0].name in text
    assert "1000" not in text and "OC-" not in text  # 无金额/内部编号
    # Excel：序号 + 六列表头、日期列类型、防公式注入
    xlsx = a.post("/api/performances/customer-export/xlsx/", {"performance_ids": [perf.id]}, format="json")
    assert xlsx.status_code == 200
    from openpyxl import load_workbook
    from datetime import date as _date

    wb = load_workbook(io.BytesIO(xlsx.content))
    ws = wb.active
    assert [c.value for c in ws[1]] == ["序号", "客户名称", "项目名称", "主机类型", "产品类型", "数量", "交付日期"]
    assert ws["G2"].value.date() == _date(2026, 12, 5)  # 交付日期为日期类型
    assert isinstance(ws["G2"].value, _date)
    # 防公式注入：客户名以 = 开头
    perf2 = Performance.objects.get(pk=perf.id)
    perf2.customer_name = "=cmd()客户"
    perf2.save(update_fields=["customer_name"])
    xlsx2 = a.post("/api/performances/customer-export/xlsx/", {"performance_ids": [perf.id]}, format="json")
    wb2 = load_workbook(io.BytesIO(xlsx2.content))
    assert str(wb2.active["B2"].value).startswith("'")


def test_N06_02_incomplete_rows_excluded(client_for, base, make_quote):
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote, lines=((0, "2", "0"),))
    o = _order_payload(a, base["p_sales"], base["ents"][0], base["accs"][0], quote=qid, order_ref="X-02", reason="x", confirm_now=True).json()
    perf = Performance.objects.get(order_confirmation_id=o["id"])
    a.patch(f"/api/performances/{perf.id}/", {"public_customer_name_authorized": True, "public_project_name_authorized": True}, format="json")
    # 无实际交付日期 → 待补齐，不进入导出（preview 返回排除统计；pdf/xlsx 明确拒绝）
    r = a.post("/api/performances/customer-export/preview/", {"performance_ids": [perf.id]}, format="json")
    assert r.status_code == 200 and r.json()["total"] == 0 and r.json()["excluded"]["incomplete"] == 1
    r3 = a.post("/api/performances/customer-export/pdf/", {"performance_ids": [perf.id]}, format="json")
    assert r3.status_code == 400  # 无合格行明确拒绝


def test_N06_03_sales_scope_and_finance_denials(client_for, base, make_quote):
    a = client_for("assistant")
    qid, rid = make_frozen_quote(make_quote, project=base["p_other"])
    o = _order_payload(a, base["p_other"], base["ents"][0], base["accs"][0], quote=qid, order_ref="S-01", reason="x", confirm_now=True).json()
    perf = Performance.objects.get(order_confirmation_id=o["id"])
    items = a.get(f"/api/performance-items/?performance={perf.id}").json()
    _deliver_performance(a, perf.id, items[0]["id"], qty="2", date="2026-12-05")
    a.patch(f"/api/performances/{perf.id}/", {"public_customer_name_authorized": True, "public_project_name_authorized": True}, format="json")
    # 销售1：业绩不在其范围（p_other 属于销售2）→ 按 ids 导出被拒
    s1 = client_for("sales")
    r = s1.post("/api/performances/customer-export/preview/", {"performance_ids": [perf.id]}, format="json")
    assert r.status_code == 403
    # 销售2：范围内已授权行可预览/导出；不能修改授权
    s2 = client_for("sales2")
    r = s2.post("/api/performances/customer-export/preview/", {"performance_ids": [perf.id]}, format="json")
    assert r.status_code == 200 and r.json()["total"] == 1
    assert s2.patch(f"/api/performances/{perf.id}/", {"public_customer_name_authorized": False}, format="json").status_code == 403
    # 财务：无导出能力；不能设置公开授权
    f = client_for("finance")
    assert f.post("/api/performances/customer-export/preview/", {"performance_ids": [perf.id]}, format="json").status_code == 403
    assert f.patch(f"/api/performances/{perf.id}/", {"public_customer_name_authorized": True}, format="json").status_code == 403


def test_N06_01_manual_performance_items_and_summary(client_for, base):
    a = client_for("assistant")
    mp = a.post("/api/performances/", {"project": base["p_sales"].id, "title": "手工补录业绩", "year": 2026, "customer_name": "北方重工设备有限公司"}, format="json")
    assert mp.status_code == 201, mp.json()
    perf = mp.json()
    assert a.post(f"/api/performances/{perf['id']}/approve/", {}, format="json").status_code == 403  # 仅负责人可确认业绩
    assert client_for("leader").post(f"/api/performances/{perf['id']}/approve/", {}, format="json").status_code == 200
