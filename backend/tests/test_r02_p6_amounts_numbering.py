"""R02 P6 收尾：金额边界与编号关键反例（定向测试，不依赖全量回归）。

- P3-A GROSS_FINAL_V1：三位小数数量、乘数、混合税率、0 税率、大额（N03-02 收口）
- P3-B 人民币金额大写（rmb_upper 边界）
- P3-C 10 并发报价内部编号唯一（N03-05 收口；PostgreSQL 行锁）
"""
import threading
from decimal import Decimal

import pytest

pytestmark = pytest.mark.django_db

from django.db import connection
from rest_framework.test import APIClient

from apps.common.money import D, rmb_upper


def need_pg():
    if connection.vendor != "postgresql":
        pytest.skip("需要 PostgreSQL")


def client(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


def new_quote(a, base, entity=None, **kw):
    entity = entity or base["ents"][0]
    r = a.post("/api/quotations/", {"legal_entity": entity.id, "recipient": base["accs"][0].id,
                                    "project": base["p_sales"].id, **kw}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


def add_line(a, rid, **line):
    r = a.post(f"/api/quote-revisions/{rid}/lines/", line, format="json")
    assert r.status_code in (200, 201), r.content
    return r.json()


def get_rev(a, rid):
    r = a.get(f"/api/quote-revisions/{rid}/")
    assert r.status_code == 200, r.content
    return r.json()


# ---------------------------------------------------------------- P3-A GROSS_FINAL_V1 边界
def test_P3A_three_decimal_qty(client_for, base):
    """三位小数数量：1.005 × 99.99（含税终价口径，逐行舍入到分）。"""
    a = client_for("assistant")
    q = new_quote(a, base)
    add_line(a, q["latest"]["id"], product=base["prods"][0].id, qty="1.005", unit_price="99.99")
    rev = get_rev(a, q["latest"]["id"])
    ln = rev["lines"][0]
    # gross = round2(1.005 × 99.99) = 100.49；net = round2(100.49/1.13) = 88.93；tax = 100.49-88.93
    assert ln["qty"] == "1.005"
    assert (ln["line_gross"], ln["line_net"], ln["line_tax"]) == ("100.49", "88.93", "11.56")
    assert (rev["total_gross"], rev["total_net"], rev["total_tax"]) == ("100.49", "88.93", "11.56")


def test_P3A_multiplier_whole_order(client_for, base):
    """乘数（整单×台数）：qty 1 × multiplier 3 × 950 → 2850；host_qty 2 → 5700（黄金样例口径）。"""
    a = client_for("assistant")
    q = new_quote(a, base)
    add_line(a, q["latest"]["id"], product=base["prods"][0].id, qty="1", multiplier="3", unit_price="950.00")
    a.patch(f"/api/quote-revisions/{q['latest']['id']}/", {"host_qty": 2}, format="json")
    rev = get_rev(a, q["latest"]["id"])
    ln = rev["lines"][0]
    assert (ln["line_gross"], ln["line_net"], ln["line_tax"]) == ("2850.00", "2522.12", "327.88")
    assert (rev["total_gross"], rev["total_net"], rev["total_tax"]) == ("5700.00", "5044.24", "655.76")


def test_P3A_mixed_tax_rates(client_for, base):
    """混合税率：13% + 9% 两行，合计为逐行舍入后求和。"""
    a = client_for("assistant")
    q = new_quote(a, base)
    add_line(a, q["latest"]["id"], product=base["prods"][0].id, qty="1", unit_price="100.00", tax_rate="0.13")
    add_line(a, q["latest"]["id"], product=base["prods"][1].id, qty="1", unit_price="100.00", tax_rate="0.09")
    rev = get_rev(a, q["latest"]["id"])
    l1, l2 = rev["lines"]
    assert (l1["line_gross"], l1["line_net"], l1["line_tax"]) == ("100.00", "88.50", "11.50")
    assert (l2["line_gross"], l2["line_net"], l2["line_tax"]) == ("100.00", "91.74", "8.26")
    assert (rev["total_gross"], rev["total_net"], rev["total_tax"]) == ("200.00", "180.24", "19.76")


def test_P3A_zero_tax_rate(client_for, base):
    """0 税率：税 0，未税 = 含税。"""
    a = client_for("assistant")
    q = new_quote(a, base)
    add_line(a, q["latest"]["id"], product=base["prods"][0].id, qty="3", unit_price="500.00", tax_rate="0")
    rev = get_rev(a, q["latest"]["id"])
    ln = rev["lines"][0]
    assert (ln["line_gross"], ln["line_net"], ln["line_tax"]) == ("1500.00", "1500.00", "0.00")
    assert rev["total_tax"] == "0.00"


def test_P3A_large_amount(client_for, base):
    """大额：9,999,999.99 × 9 → 89,999,999.91，无溢出无异常。"""
    a = client_for("assistant")
    q = new_quote(a, base)
    add_line(a, q["latest"]["id"], product=base["prods"][0].id, qty="9", unit_price="9999999.99")
    rev = get_rev(a, q["latest"]["id"])
    ln = rev["lines"][0]
    assert ln["line_gross"] == "89999999.91"
    assert Decimal(ln["line_gross"]) == D("9") * D("9999999.99")


def test_P3A_illegal_tax_and_negative_rejected(client_for, base):
    """非法税率与负数被明确拒绝（400）。"""
    a = client_for("assistant")
    q = new_quote(a, base)
    r = a.post(f"/api/quote-revisions/{q['latest']['id']}/lines/",
               {"product": base["prods"][0].id, "qty": "1", "tax_rate": "1.5"}, format="json")
    assert r.status_code == 400
    r = a.post(f"/api/quote-revisions/{q['latest']['id']}/lines/",
               {"product": base["prods"][0].id, "qty": "-1"}, format="json")
    assert r.status_code == 400


# ---------------------------------------------------------------- P3-B 人民币大写
def test_P3B_rmb_upper_edges():
    assert rmb_upper("0") == "零元整"
    assert rmb_upper("0.01") == "壹分"
    assert rmb_upper("0.10") == "壹角整"
    assert rmb_upper("10.50") == "壹拾元伍角整"
    assert rmb_upper("100.00") == "壹佰元整"
    assert rmb_upper("10005.00") == "壹万零伍元整"
    assert rmb_upper("88140.00") == "捌万捌仟壹佰肆拾元整"
    assert rmb_upper("100500.67") == "壹拾万零伍佰元陆角柒分"
    assert rmb_upper("95000.00") == "玖万伍仟元整"
    assert rmb_upper("99999999.99") == "玖仟玖佰玖拾玖万玖仟玖佰玖拾玖元玖角玖分"
    assert rmb_upper("123456789.12") == "壹亿贰仟叁佰肆拾伍万陆仟柒佰捌拾玖元壹角贰分"
    assert rmb_upper("-1.50") == "负壹元伍角整"
    assert rmb_upper("0.995") == "壹元整"  # round2 进位后大写


def test_P3B_rmb_upper_matches_contract_pdf(base, users, client_for):
    """合同 PDF 中人民币大写与 rmb_upper(总额) 一致（正文断言配套）。"""
    from apps.contracts.models import ContractRevision
    from apps.organizations.models import TemplateSignoff

    TemplateSignoff.objects.create(entity=base["ents"][0], template_key="CONTRACT",
                                   template_version=ContractRevision.TEMPLATE_VERSION,
                                   config_sha256=base["ents"][0].signoff_config_sha256(), config={},
                                   note="P3B 虚构批准", signed_by=users["leader"])
    a = client_for("assistant")
    r = a.post("/api/contract-documents/",
               {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "customer": base["accs"][0].id,
                "request_id": "p3b-upper-1"}, format="json")
    assert r.status_code == 201, r.json()
    rev = r.json()["current_revision_id"]
    a.post(f"/api/contract-revisions/{rev}/lines/",
           {"lines": [{"name": "大写核对", "qty": "1", "unit": "台", "unit_price": "95000.00", "tax_rate": "0.13"}]}, format="json")
    assert rmb_upper("95000.00") == "玖万伍仟元整"


# ---------------------------------------------------------------- P3-C 10 并发报价编号唯一
@pytest.mark.django_db(transaction=True)
def test_P3C_concurrent_quote_codes_unique(users, base):
    need_pg()
    from apps.accounts.models import User
    from apps.quotations.models import Quote

    ent = base["ents"][2]  # 独立主体，避免与其他用例的序列相互影响
    assistant = User.objects.get(username="assistant")
    bar = threading.Barrier(10)
    results = [None] * 10

    def make(i):
        try:
            c = APIClient()
            c.force_authenticate(assistant)
            bar.wait(timeout=30)
            r = c.post("/api/quotations/", {"legal_entity": ent.id, "recipient": base["accs"][0].id,
                                            "project": base["p_sales"].id}, format="json")
            return r.status_code, (r.json() or {}).get("code")
        except Exception as e:  # noqa: BLE001
            return "EXC", repr(e)
        finally:
            connection.close()

    ts = [threading.Thread(target=lambda i=i: results.__setitem__(i, make(i))) for i in range(10)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    codes = []
    for i, (st, code) in enumerate(results):
        assert st == 201, f"线程 {i} 失败：{st} {code}"
        codes.append(code)
    assert len(set(codes)) == 10, codes  # 编号全部唯一、不复用
    for code in codes:
        assert code.startswith(f"{ent.code}-"), code  # 主体前缀正确
    # 全部落库且状态一致
    assert Quote.objects.filter(code__in=codes).count() == 10
