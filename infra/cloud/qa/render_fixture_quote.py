"""固定数据报价 PDF 生成（跨平台一致性输出用，不进业务验收流程）。

在“冻结基线 venv（Windows）”与“云实例 venv”分别运行，输出报价 PDF 与 SHA256，
供项目负责人对比两侧输出（同数据、同仓库内置字体、同 reportlab 5.1.0 → 预期字节一致）。

用法（两端相同，DEMO 模式 + 临时目录，不触碰任何正式数据库）：
  cd backend && python render_fixture_quote.py <输出PDF路径>
数据与冻结基线 tests/conftest.py 的 base 夹具一致（三家主体 A/B/C、两个产品、北方重工等）。
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

DATA_DIR = Path(tempfile.mkdtemp(prefix="ish-render-"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("ISH_MODE", "DEMO")
os.environ["DATA_DIR"] = str(DATA_DIR)


def main():
    import django
    from django.conf import settings
    from django.core.management import call_command
    from django.test import Client

    django.setup()
    call_command("migrate", interactive=False, verbosity=0)

    from apps.accounts.models import User
    from apps.organizations.models import Account, Contact, LegalEntity, TemplateSignoff
    from apps.products.models import Product, ProductCategory
    from apps.projects.models import Project
    from apps.quotations.models import QuoteRevision
    from apps.quotations.pdf import TEMPLATE_VERSION

    def mkuser(name, role):
        u = User(username=name, role=role, display_name=name)
        u.set_password("Test@12345")
        u.save()
        return u

    leader = mkuser("leader", "LEADER")
    mkuser("assistant", "ASSISTANT")
    sales = mkuser("sales", "SALES")
    ents = [LegalEntity.objects.create(code=c, short_name=f"{c}公司", name=f"测试{c}有限公司",
                                        template_key=c, address="测试地址", phone="000-1",
                                        default_terms="条款一\n条款二") for c in "ABC"]
    for e in ents:
        TemplateSignoff.objects.create(entity=e, template_key=e.template_key, template_version=TEMPLATE_VERSION,
                                       config_sha256=e.signoff_config_sha256(),
                                       config={k: getattr(e, k) for k in e.SIGNOFF_FIELDS}, note="测试签收", signed_by=leader)
    cat = ProductCategory.objects.create(name="润滑系统")
    prods = [
        Product.objects.create(sku="LUB-320", model="LUB-320", name="集中润滑系统", category=cat, unit="套",
                               base_price="39000", tax_rate="0.13",
                               params=[{"key": "cap", "label": "储油量", "value": "320", "unit": "L"},
                                       {"key": "pr", "label": "工作压力", "value": "25", "unit": "MPa"}]),
        Product.objects.create(sku="BRK-600", model="BRK-600", name="安全制动器", category=cat, unit="台",
                               base_price="18200", tax_rate="0.13", params=[]),
    ]
    acc = Account.objects.create(name="北方重工设备有限公司", kinds=["主机厂"])
    Contact.objects.create(account=acc, name="陈工", position="采购经理", mobile="138")
    proj = Project.objects.create(code="PRJ-T001", name="销售1的项目", sales_owner=sales, created_by=sales)

    c = Client(enforce_csrf_checks=False)
    c.force_login(User.objects.get(username="assistant"))
    r = c.post("/api/quotations/", {"project": proj.id, "recipient": acc.id, "legal_entity": ents[0].id},
               content_type="application/json")
    assert r.status_code == 201, r.content
    rid = r.json()["latest"]["id"]
    r = c.post(f"/api/quote-revisions/{rid}/lines/", {"product": prods[0].id, "qty": "2", "discount_rate": "0"},
               content_type="application/json")
    assert r.status_code == 201, r.content
    r = c.post(f"/api/quote-revisions/{rid}/render/", content_type="application/json")
    assert r.status_code == 200, r.content
    data = r.json()
    r = c.get(f"/api/quote-revisions/{rid}/pdf/")
    assert r.status_code == 200 and r.content.startswith(b"%PDF"), r.status_code
    sha = hashlib.sha256(r.content).hexdigest()
    assert sha == data.get("pdf_sha256"), "PDF 与接口登记哈希不一致"

    out = Path(sys.argv[1])
    out.write_bytes(r.content)
    print(json.dumps({
        "pdf_sha256": sha,
        "bytes": len(r.content),
        "pdf_path": str(out),
        "template_key": ents[0].template_key,
        "font": settings.PDF_FONT_PATH or "（内置字体）",
        "mode": settings.MODE,
        "platform": sys.platform,
        "python": sys.version.split()[0],
    }, ensure_ascii=False, indent=1))
    print(f"OK {out}")


if __name__ == "__main__":
    main()
