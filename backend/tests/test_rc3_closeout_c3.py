"""R02-01：询价登记废止——旧入口拒绝与报价解耦。

替代原 RC3 收口 C3（D-7）询价登记单 PDF 用例（test_C3_inquiry_pdf_content_marks_and_audit、
test_C3_closed_inquiry_still_downloadable_and_roles、test_C3_whitelist_snapshot_only）：
- InquiryViewSet 与 inquiry_pdf 模块已移除 → 询价登记单 PDF 路由不存在；
- 新断言：旧 /api/inquiries* 对所有角色 404；报价提交 inquiry 参数被明确拒绝；新报价不产生询价关联。
"""
import pytest

from apps.audit.models import AuditEvent

pytestmark = pytest.mark.django_db


def test_R02_01_inquiry_routes_gone_for_all_roles(client_for, base):
    """旧入口（列表/详情/创建/修改/PDF）对所有角色一律 404——包括原 inquiry.read/write 角色。"""
    for who in ("admin", "leader", "assistant", "sales", "sales2", "finance"):
        c = client_for(who)
        assert c.get("/api/inquiries/").status_code == 404, who
        assert c.get("/api/inquiries/1/").status_code == 404, who
        assert c.post("/api/inquiries/", {"project": base["p_sales"].id, "received_on": "2026-12-01"}, format="json").status_code == 404, who
        assert c.patch("/api/inquiries/1/", {"status": "CLOSED"}, format="json").status_code == 404, who
        assert c.get("/api/inquiries/1/pdf/").status_code == 404, who


def test_R02_01_quote_rejects_inquiry_param_on_create_and_update(client_for, base):
    """提交 inquiry 参数不静默忽略：新建与修改均 400 明确拒绝；响应不再包含 inquiry 字段。"""
    a = client_for("assistant")
    r = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id, "inquiry": 1}, format="json")
    assert r.status_code == 400, r.json()
    body = r.json()
    assert "inquiry" in (body.get("field_errors") or {}) or "inquiry" in str(body)
    q = a.post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json")
    assert q.status_code == 201, q.json()
    data = q.json()
    assert "inquiry" not in data
    r2 = a.patch(f"/api/quotations/{data['id']}/", {"inquiry": 1}, format="json")
    assert r2.status_code == 400, r2.json()


def test_R02_01_no_inquiry_side_effects(client_for, base):
    """新报价不创建询价、不写询价审计；历史 Inquiry 表保留（只读封存）。"""
    from apps.quotations.models import Inquiry, Quote

    before = Inquiry.objects.count()
    q = client_for("assistant").post("/api/quotations/", {"project": base["p_sales"].id, "recipient": base["accs"][0].id, "legal_entity": base["ents"][0].id}, format="json").json()
    assert Inquiry.objects.count() == before
    assert Quote.objects.get(pk=q["id"]).inquiry_id is None
    assert not AuditEvent.objects.filter(resource="inquiry").exists()
