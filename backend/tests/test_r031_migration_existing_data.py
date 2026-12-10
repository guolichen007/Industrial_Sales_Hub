"""R03.1：真实 R02 历史数据增量迁移到 R03.1 验证测试。

在 R02 基线 schema 上构造完整业务数据（管理员、负责人、两客户、两项目、冻结报价与 PDF、已确认订单、
供货明细、付款、发票、业绩与交付明细、附件），再执行全部 R03 + R03.1 迁移，逐项核验：
- 原记录数、主键 ID、外键关系不变；
- OrderConfirmation.updated_at 用历史 created_at 回填而非统一当前时间；
- 历史金额、PDF 字节哈希、附件字节哈希不变；
- 原用户可登录且原角色能力不变；
- 新字段默认值正确（QuoteLine.price_confirmed=True、OrderSupplyLine 价格列 NULL、
  Performance.legal_entity 仅订单来源回填、User.additional_roles=[]）；
- 新增 QuotePreset 表可正常读写。
"""
import hashlib
from datetime import date, datetime, timezone as dt_tz
from decimal import Decimal

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from apps.common.pdfkit import read_private, store_private

pytestmark = pytest.mark.django_db(transaction=True)

R02_BASELINE_TARGETS = [
    ("accounts", "0001_initial"),
    ("contracts", "0005_r02_p41_retention_version"),
    ("files", "0002_rc2_r3"),
    ("performances", "0005_r02_customer_performance_items"),
    ("quotations", "0007_r02_gross_sender"),
]

LATEST_TARGETS = [
    ("accounts", "0002_r031_user_additional_roles"),
    ("contracts", "0006_r03_order_fields_and_line_prices"),
    ("files", "0003_r03_attachment_quote_revision_purpose"),
    ("organizations", "0009_r032_direct_signoff_preview"),
    ("performances", "0006_r03_performance_legal_entity"),
    ("quotations", "0010_r032_qa_archived_legacy_versions"),
]


def test_r02_existing_data_migrates_safely_to_r031():
    executor = MigrationExecutor(connection)
    # 1) 回退到 R02 基线 schema
    executor.migrate(R02_BASELINE_TARGETS)
    old_apps = executor.loader.project_state(R02_BASELINE_TARGETS).apps

    User = old_apps.get_model("accounts", "User")
    LegalEntity = old_apps.get_model("organizations", "LegalEntity")
    Account = old_apps.get_model("organizations", "Account")
    ProductCategory = old_apps.get_model("products", "ProductCategory")
    Product = old_apps.get_model("products", "Product")
    Project = old_apps.get_model("projects", "Project")
    Quote = old_apps.get_model("quotations", "Quote")
    QuoteRevision = old_apps.get_model("quotations", "QuoteRevision")
    QuoteLine = old_apps.get_model("quotations", "QuoteLine")
    OrderConfirmation = old_apps.get_model("contracts", "OrderConfirmation")
    OrderSupplyLine = old_apps.get_model("contracts", "OrderSupplyLine")
    PaymentEntry = old_apps.get_model("contracts", "PaymentEntry")
    InvoiceEntry = old_apps.get_model("contracts", "InvoiceEntry")
    Performance = old_apps.get_model("performances", "Performance")
    PerformanceItem = old_apps.get_model("performances", "PerformanceItem")
    Attachment = old_apps.get_model("files", "Attachment")

    try:
        # 2) 在 R02 schema 上写入完整历史数据
        from django.contrib.auth.hashers import make_password

        pw = "Mig-2026-pass!"
        u_admin = User.objects.create(username="mig_admin", display_name="老管理员", role="ADMIN", password=make_password(pw), is_active=True)
        u_leader = User.objects.create(username="mig_leader", display_name="老负责人", role="LEADER", password=make_password(pw), is_active=True)

        ent = LegalEntity.objects.create(code="MA", name="迁移甲公司", short_name="迁移甲", template_key="A", price_basis="GROSS")
        acc1 = Account.objects.create(name="老客户一", normalized_name="老客户一", kinds=["主机厂"])
        acc2 = Account.objects.create(name="老客户二", normalized_name="老客户二", kinds=["业主"])
        cat = ProductCategory.objects.create(name="润滑设备")
        prod = Product.objects.create(sku="OLD-SKU-001", model="OLD-M1", name="老型号润滑泵", category=cat, unit="台", base_price=Decimal("10000.00"))

        p1 = Project.objects.create(code="PRJ-2025-0001", name="老项目一", created_by=u_leader, sales_owner=u_leader)
        p2 = Project.objects.create(code="PRJ-2025-0002", name="老项目二", created_by=u_leader, sales_owner=u_leader)

        pdf_bytes = b"%PDF-1.4\n%R02-HISTORICAL-QUOTE-BYTES\n%%EOF\n"
        pdf_key = store_private("quotes", pdf_bytes, ".pdf")
        pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

        q = Quote.objects.create(code="MA-2025-0001", project=p1, legal_entity=ent, recipient=acc1, status="SENT")
        rev = QuoteRevision.objects.create(
            quote=q, version=1, status="GENERATED", quote_date=date(2025, 6, 1),
            pricing_policy="GROSS_FINAL_V1", price_basis="GROSS",
            total_net=Decimal("17699.12"), total_tax=Decimal("2300.88"), total_gross=Decimal("20000.00"),
            pdf_storage_key=pdf_key, pdf_sha256=pdf_sha, snapshot={"legacy": True}, snapshot_sha256="c" * 64,
            created_by=u_leader,
        )
        qline = QuoteLine.objects.create(
            revision=rev, product=prod, name=prod.name, model=prod.model, unit="台",
            qty=Decimal("2"), multiplier=Decimal("1"), unit_price=Decimal("10000.00"),
            tax_rate=Decimal("0.13"), line_net=Decimal("17699.12"), line_tax=Decimal("2300.88"), line_gross=Decimal("20000.00"),
        )

        hist_ts = datetime(2025, 6, 15, 9, 30, 0, tzinfo=dt_tz.utc)
        order = OrderConfirmation.objects.create(
            internal_code="OC-MA-2025-00001", project=p1, quote=q, quote_revision=rev,
            legal_entity=ent, customer=acc1, basis="CONTRACT", order_ref="HT-OLD-001", order_ref_norm="htold001",
            signed_on=date(2025, 6, 15), contract_amount=Decimal("20000.00"), status="CONFIRMED",
            confirmed_by=u_leader, confirmed_at=hist_ts,
        )
        # 显式将 created_at 写为历史时间，验证 updated_at 回填严格取 created_at
        OrderConfirmation.objects.filter(pk=order.pk).update(created_at=hist_ts)
        order.refresh_from_db()

        sline = OrderSupplyLine.objects.create(order=order, product=prod, supply_type="润滑系统", name=prod.name, model=prod.model, qty=Decimal("2"), unit="台")
        pay = PaymentEntry.objects.create(order=order, kind="RECEIPT", received_on=date(2025, 7, 1), amount=Decimal("6000.00"), created_by=u_leader)
        inv = InvoiceEntry.objects.create(order=order, kind="VAT", issued_on=date(2025, 7, 2), gross_amount=Decimal("20000.00"), invoice_number="INV-OLD-001", created_by=u_leader)

        perf_order = Performance.objects.create(
            source="ORDER", order_confirmation=order, project=p1, title="订单历史业绩", year=2025,
            customer_name=acc1.name, internal_amount=Decimal("20000.00"), status="CONFIRMED", created_by=u_leader,
        )
        perf_manual = Performance.objects.create(
            source="MANUAL", project=p2, title="手工历史业绩", year=2024,
            customer_name=acc2.name, internal_amount=Decimal("88000.00"), status="PENDING", created_by=u_leader,
        )
        pitem = PerformanceItem.objects.create(
            performance=perf_order, source_order_line=sline, supply_type="润滑系统",
            name=prod.name, model=prod.model, qty=Decimal("2"), unit="台", actual_delivery_date=date(2025, 8, 10),
        )

        att_bytes = b"\x89PNG\r\n\x1a\n" + b"R02-ATT-CONTENT"
        att_key = store_private("attachments", att_bytes, ".png")
        att_sha = hashlib.sha256(att_bytes).hexdigest()
        att = Attachment.objects.create(
            owner_type="project", owner_id=p1.id, filename="old_doc.png", content_type="image/png",
            size=len(att_bytes), sha256=att_sha, storage_key=att_key, klass="INTERNAL", uploaded_by=u_leader,
        )

        # 3) 执行完整连续增量迁移至当前最新 Schema（覆盖 R02 → R03.1 → R03.2 → R10/R11）
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

        # 4) 使用最新 ORM 模型全面验证数据完整性
        from apps.accounts.models import User as NewUser
        from apps.contracts.models import InvoiceEntry as NewInv, OrderConfirmation as NewOrder, OrderSupplyLine as NewSLine, PaymentEntry as NewPay
        from apps.files.models import Attachment as NewAtt
        from apps.performances.models import Performance as NewPerf, PerformanceItem as NewPItem
        from apps.quotations.models import QuoteLine as NewQLine, QuotePreset, QuoteRevision as NewRev

        # 用户与多角色默认值
        nu_admin = NewUser.objects.get(pk=u_admin.pk)
        nu_leader = NewUser.objects.get(pk=u_leader.pk)
        assert nu_admin.role == "ADMIN" and nu_admin.additional_roles == []
        assert nu_leader.role == "LEADER" and nu_leader.additional_roles == []

        # 原用户可正常登录且原能力不变
        c = APIClient()
        r_login = c.post("/api/auth/login/", {"username": "mig_leader", "password": pw}, format="json")
        assert r_login.status_code == 200 and r_login.json()["roles"] == ["LEADER"]

        # 历史报价行 price_confirmed 默认 True，PDF 字节哈希不变
        nrev = NewRev.objects.get(pk=rev.pk)
        assert nrev.pdf_sha256 == pdf_sha
        assert hashlib.sha256(read_private(nrev.pdf_storage_key)).hexdigest() == pdf_sha
        nqline = NewQLine.objects.get(pk=qline.pk)
        assert nqline.price_confirmed is True and nqline.unit_price == Decimal("10000.00")

        # 历史订单金额不变，updated_at 精确等于历史 created_at
        norder = NewOrder.objects.get(pk=order.pk)
        assert norder.contract_amount == Decimal("20000.00")
        assert norder.updated_at == norder.created_at == hist_ts
        nsline = NewSLine.objects.get(pk=sline.pk)
        assert nsline.unit_price is None and nsline.line_gross is None and nsline.line_net is None
        assert NewPay.objects.get(pk=pay.pk).amount == Decimal("6000.00")
        assert NewInv.objects.get(pk=inv.pk).gross_amount == Decimal("20000.00")

        # 业绩公司归属：仅订单来源回填，手工来源保持 NULL
        nperf_o = NewPerf.objects.get(pk=perf_order.pk)
        nperf_m = NewPerf.objects.get(pk=perf_manual.pk)
        assert nperf_o.legal_entity_id == ent.id and nperf_o.internal_amount == Decimal("20000.00")
        assert nperf_m.legal_entity_id is None and nperf_m.internal_amount == Decimal("88000.00")
        assert NewPItem.objects.get(pk=pitem.pk).actual_delivery_date == date(2025, 8, 10)

        # 附件原字节哈希与默认用途不变
        natt = NewAtt.objects.get(pk=att.pk)
        assert natt.purpose == "GENERAL" and natt.quote_revision_id is None
        assert hashlib.sha256(read_private(natt.storage_key)).hexdigest() == att_sha

        # 新增模板表可正常写入
        preset = QuotePreset.objects.create(name="迁移后新建模板", legal_entity_id=ent.id, kind="TERMS_ONLY", created_by=nu_leader)
        assert preset.pk is not None
    finally:
        # 无论测试是否异常，确保测试库迁移状态回到当前最新 Schema（leaf_nodes），绝不污染后续测试
        exec_fin = MigrationExecutor(connection)
        exec_fin.migrate(exec_fin.loader.graph.leaf_nodes())
