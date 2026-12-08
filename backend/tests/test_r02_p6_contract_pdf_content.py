"""R02 P6 收尾：合同 PDF 正文内容断言（不只 SHA256）。

回归目标：CT 合同 PDF 中数字/编号/型号/金额曾在正文层被静默丢弃
（合同渲染未走 pdfkit.mx() 中英混排，CJK 字体不含的拉丁字符被跳过），
修复后正文必须逐项包含：合同编号、项目名称、型号、数量、含税单价、税率、
行金额、合计、含税总额（数字+人民币大写）、未税金额、税额与已填写条款。
"""
import subprocess
import tempfile
from decimal import Decimal

import pytest

pytestmark = pytest.mark.django_db

from apps.common.money import rmb_upper


def pdf_text(pdf: bytes) -> str:
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(pdf)
            path = f.name
        return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=30).stdout
    except FileNotFoundError:
        pytest.skip("需要 pdftotext")


def _compact(text: str) -> str:
    # 合并 pdftotext -layout 的列间空白，便于跨行断言（数字在表格中可能与前导标签分行）
    return "".join(text.split())


def _setup_contract(client_for, base, users):
    from apps.contracts.models import ContractRevision
    from apps.organizations.models import TemplateSignoff

    TemplateSignoff.objects.create(entity=base["ents"][0], template_key="CONTRACT",
                                   template_version=ContractRevision.TEMPLATE_VERSION,
                                   config_sha256=base["ents"][0].contract_signoff_config_sha256(), config={},
                                   note="P6 正文断言：合同模板核对批准", signed_by=users["leader"])
    a = client_for("assistant")
    r = a.post("/api/contract-documents/",
               {"project": base["p_sales"].id, "legal_entity": base["ents"][0].id, "customer": base["accs"][0].id,
                "request_id": "p6-content-1"}, format="json")
    assert r.status_code == 201, r.json()
    doc = r.json()
    rev = doc["current_revision_id"]
    r = a.post(f"/api/contract-revisions/{rev}/lines/",
               {"lines": [{"supply_type": "制动器", "name": "安全制动器", "model": "BRK-600",
                           "qty": "2", "unit": "台", "unit_price": "47500.00", "tax_rate": "0.13"}]}, format="json")
    assert r.status_code in (200, 201), r.json()
    r = a.patch(f"/api/contract-revisions/{rev}/",
                {"expected_version": 0, "delivery_terms": "合同生效后 30 天", "payment_terms": "预付 30%，到货验收后付清",
                 "acceptance_terms": "现场到货验收", "warranty_terms": "12 个月"}, format="json")
    assert r.status_code == 200, r.json()
    return a, doc, rev


def test_P6_contract_pdf_text_content_assertions(client_for, base, users):
    """正式合同 PDF 正文必须逐项包含数字与编号（修复前全部丢失）。"""
    a, doc, rev = _setup_contract(client_for, base, users)
    r = a.post(f"/api/contract-revisions/{rev}/render/")
    assert r.status_code in (200, 201), r.json()
    pdf = a.get(f"/api/contract-documents/{doc['id']}/pdf/")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    text = pdf_text(pdf.content)
    t = _compact(text)

    # 合同编号与双方/项目信息
    assert "合同编号：" in text, text[:400]
    assert doc['internal_code'] in t
    assert "北方重工设备有限公司" in text
    assert base["p_sales"].name in text
    # 明细行：型号/数量/含税单价/税率/行金额
    assert "BRK-600" in t
    assert "台2" in t          # 数量列（_qty 归一化显示，紧邻单位列）
    assert "47,500.00" in t
    assert "13.00" in t and "%" in t  # 税率（% 与数字因中英字体基线不同可能被 pdftotext 拆行，分别断言）
    assert "95,000.00" in t  # 行金额 = 2 × 47500
    # 合计与总额（数字 + 人民币大写 + 未税/税额）
    assert "95,000.00" in t
    assert rmb_upper(Decimal("95000.00")) in t
    assert "84,070.80" in t   # 未税 = 95000 / 1.13
    assert "10,929.20" in t   # 税额
    # 已填写条款原文（含数字部分）
    assert "合同生效后30天" in t
    assert "预付30%" in t
    assert "12个月" in t
    # 页脚模板版本（数字）
    assert "2026.12-r1" in t


def test_P6_contract_draft_preview_content(client_for, base, users):
    """草稿预览水印 + 正文数字同样必须存在。"""
    a, doc, rev = _setup_contract(client_for, base, users)
    prev = a.get(f"/api/contract-revisions/{rev}/preview/")
    assert prev.status_code == 200 and prev.content.startswith(b"%PDF")
    t = _compact(pdf_text(prev.content))
    assert "草稿预览" in t and "未签署" in t
    assert "BRK-600" in t and "47,500.00" in t and "95,000.00" in t


def test_P6_contract_snapshot_carries_line_amounts(client_for, base, users):
    """冻结快照行内必须含金额字段（数字字符串），供历史证据核对。"""
    from apps.contracts.models import ContractRevision

    a, doc, rev = _setup_contract(client_for, base, users)
    r = a.post(f"/api/contract-revisions/{rev}/render/")
    assert r.status_code in (200, 201), r.json()
    d = r.json()
    assert d["snapshot_sha256"] and d["pdf_sha256"]
    snap = ContractRevision.objects.get(pk=rev).snapshot
    lines = snap.get("lines", [])
    assert lines and lines[0]["unit_price"] == "47500.00"
    assert lines[0]["line_gross"] == "95000.00"
    assert lines[0]["line_net"] == "84070.80" and lines[0]["line_tax"] == "10929.20"
