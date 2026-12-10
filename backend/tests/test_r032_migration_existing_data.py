"""R03.2：R03.1 → R03.2 历史数据连续迁移验证（QuotePreset LEGACY_PUBLISHED + LegalEntity.layout_config + 历史 PDF 哈希不变）。"""
import hashlib
from datetime import date
from decimal import Decimal

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.common.pdfkit import read_private, store_private

pytestmark = pytest.mark.django_db(transaction=True)

R031_TARGETS = [
    ("accounts", "0002_r031_user_additional_roles"),
    ("organizations", "0006_r02_business_options"),
    ("quotations", "0008_r03_presets_and_line_fields"),
]

R032_TARGETS = [
    ("organizations", "0009_r032_direct_signoff_preview"),
    ("quotations", "0010_r032_qa_archived_legacy_versions"),
]


def test_r031_to_r032_migration_preserves_legacy_presets_and_quotes():
    executor = MigrationExecutor(connection)
    executor.migrate(R031_TARGETS)
    old_apps = executor.loader.project_state(R031_TARGETS).apps

    User = old_apps.get_model("accounts", "User")
    LegalEntity = old_apps.get_model("organizations", "LegalEntity")
    Account = old_apps.get_model("organizations", "Account")
    Quote = old_apps.get_model("quotations", "Quote")
    QuoteRevision = old_apps.get_model("quotations", "QuoteRevision")
    QuotePreset = old_apps.get_model("quotations", "QuotePreset")
    QuotePresetVersion = old_apps.get_model("quotations", "QuotePresetVersion")
    QuotePresetUse = old_apps.get_model("quotations", "QuotePresetUse")

    try:
        u = User.objects.create(username="r032_mig_user", display_name="老商务", role="ASSISTANT", is_active=True)
        ent = LegalEntity.objects.create(code="M2", name="老主体二", short_name="老主体二", template_key="A", price_basis="GROSS")
        acc = Account.objects.create(name="老客户M2", normalized_name="老客户m2", kinds=["主机厂"])

        pdf_bytes = b"%PDF-1.4\n%R031-LEGACY-PDF\n%%EOF\n"
        pdf_key = store_private("quotes", pdf_bytes, ".pdf")
        pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

        q = Quote.objects.create(code="M2-2026-0001", legal_entity=ent, recipient=acc, status="SENT")
        rev = QuoteRevision.objects.create(
            quote=q, version=1, status="GENERATED", quote_date=date(2026, 1, 10),
            pricing_policy="GROSS_FINAL_V1", price_basis="GROSS",
            total_net=Decimal("8849.56"), total_tax=Decimal("1150.44"), total_gross=Decimal("10000.00"),
            pdf_storage_key=pdf_key, pdf_sha256=pdf_sha, snapshot={"legacy": True}, snapshot_sha256="d" * 64,
            created_by=u,
        )

        preset = QuotePreset.objects.create(
            name="R03.1 历史常用模板", legal_entity=ent, kind="TERMS_ONLY",
            active=True, current_version=2, usage_count=5, created_by=u,
        )
        pv1 = QuotePresetVersion.objects.create(preset=preset, version=1, payload={"commercial": {"valid_days": 30}, "lines": []}, created_by=u)
        pv2 = QuotePresetVersion.objects.create(preset=preset, version=2, payload={"commercial": {"valid_days": 45}, "lines": []}, created_by=u)
        use = QuotePresetUse.objects.create(preset_version=pv2, target_quote=q, target_revision=rev, used_by=u, request_id="legacy-use-1")

        # 执行 R03.2 及后续增量迁移至最新 Schema（不遗留旧 Schema 给后续测试）
        exec_up = MigrationExecutor(connection)
        exec_up.migrate(exec_up.loader.graph.leaf_nodes())

        from apps.organizations.models import LegalEntity as NewEntity
        from apps.quotations.models import QuotePreset as NewPreset, QuotePresetUse as NewUse, QuotePresetVersion as NewVer, QuoteRevision as NewRev

        np = NewPreset.objects.get(pk=preset.pk)
        assert np.scope == NewPreset.SHARED
        assert np.published_version_id == pv2.pk
        assert np.usage_count == 5
        assert NewUse.objects.filter(pk=use.pk).exists()

        nv1 = NewVer.objects.get(pk=pv1.pk)
        assert nv1.status == NewVer.ARCHIVED
        assert nv1.reviewed_by_id is None and nv1.reviewed_at is None
        assert NewVer.ARCHIVED not in NewVer.PUBLISHED_STATUSES

        nv2 = NewVer.objects.get(pk=pv2.pk)
        assert nv2.status == NewVer.LEGACY_PUBLISHED
        assert nv2.reviewed_by_id is None and nv2.reviewed_at is None
        assert len(nv2.content_sha256) == 64

        ne = NewEntity.objects.get(pk=ent.pk)
        assert ne.layout_config == {}

        nrev = NewRev.objects.get(pk=rev.pk)
        assert nrev.pdf_sha256 == pdf_sha
        assert hashlib.sha256(read_private(nrev.pdf_storage_key)).hexdigest() == pdf_sha
    finally:
        exec_fin = MigrationExecutor(connection)
        exec_fin.migrate(exec_fin.loader.graph.leaf_nodes())
