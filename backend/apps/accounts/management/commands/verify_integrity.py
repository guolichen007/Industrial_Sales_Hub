"""完整性校验（恢复演练/升级后使用）：用户角色、表行数、报价快照/PDF 哈希、案例 PDF、附件、项目多参与方。

python manage.py verify_integrity [--expect-manifest <备份 manifest.json>]
"""
import json

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.common.pdfkit import canonical_json, read_private, sha256_bytes
from apps.files.models import Attachment
from apps.performances.models import CaseRelease
from apps.projects.models import ProjectParty
from apps.quotations.models import QuoteRevision


class Command(BaseCommand):
    help = "校验数据与私有文件一致性"

    def add_arguments(self, parser):
        parser.add_argument("--expect-manifest", default=None)
        parser.add_argument("--private-dir", default=None, help="在指定私有目录（例如恢复 staging 目录）上校验文件")
        parser.add_argument("--ignore-tables", default="", help="不参与行数比对的数据库表（逗号分隔；仅限迁移新建的表）")
        parser.add_argument("--allow-growth-tables", default="", help="允许因前向迁移预置种子而只增不减的字典表（逗号分隔）")

    def handle(self, *args, expect_manifest=None, private_dir=None, ignore_tables="", allow_growth_tables="", **kw):
        from pathlib import Path

        from django.conf import settings

        if private_dir:
            settings.PRIVATE_STORAGE_DIR = Path(private_dir)
        errors = []
        revs = QuoteRevision.objects.filter(status="GENERATED")
        for r in revs:
            if sha256_bytes(canonical_json(r.snapshot)) != r.snapshot_sha256:
                errors.append(f"报价快照哈希不一致 {r.id}")
            try:
                if sha256_bytes(read_private(r.pdf_storage_key)) != r.pdf_sha256:
                    errors.append(f"报价 PDF 哈希不一致 {r.id}")
            except FileNotFoundError:
                errors.append(f"报价 PDF 缺失 {r.id}")
        for c in CaseRelease.objects.all():
            try:
                if sha256_bytes(read_private(c.pdf_storage_key)) != c.pdf_sha256:
                    errors.append(f"案例 PDF 哈希不一致 {c.id}")
            except FileNotFoundError:
                errors.append(f"案例 PDF 缺失 {c.id}")
        from apps.performances.models import CasePhoto

        for ph in CasePhoto.objects.all():
            try:
                if sha256_bytes(read_private(ph.storage_key)) != ph.sha256:
                    errors.append(f"案例照片哈希不一致 {ph.id}")
            except FileNotFoundError:
                errors.append(f"案例照片缺失 {ph.id}")
        from apps.organizations.models import LegalEntity

        for e in LegalEntity.objects.exclude(logo_key=""):
            try:
                if sha256_bytes(read_private(e.logo_key)) != e.logo_sha256:
                    errors.append(f"主体 Logo 哈希不一致 {e.id}")
            except FileNotFoundError:
                errors.append(f"主体 Logo 缺失 {e.id}")
        for e in LegalEntity.objects.exclude(stamp_key=""):
            try:
                if sha256_bytes(read_private(e.stamp_key)) != e.stamp_sha256:
                    errors.append(f"主体印章哈希不一致 {e.id}")
            except FileNotFoundError:
                errors.append(f"主体印章缺失 {e.id}")
        for a in Attachment.objects.all():
            try:
                if sha256_bytes(read_private(a.storage_key)) != a.sha256:
                    errors.append(f"附件哈希不一致 {a.id}")
            except FileNotFoundError:
                errors.append(f"附件缺失 {a.id}")
        # R02-09：合同文档 PDF（冻结版本）+ 签署附件纳入完整性校验（哈希/状态一致）
        from apps.contracts.models import ContractDocument, ContractRevision

        for cr in ContractRevision.objects.filter(status=ContractRevision.GENERATED):
            if sha256_bytes(canonical_json(cr.snapshot)) != cr.snapshot_sha256:
                errors.append(f"合同快照哈希不一致 {cr.id}")
            try:
                if sha256_bytes(read_private(cr.pdf_storage_key)) != cr.pdf_sha256:
                    errors.append(f"合同 PDF 哈希不一致 {cr.id}")
            except FileNotFoundError:
                errors.append(f"合同 PDF 缺失 {cr.id}")
        for cd in ContractDocument.objects.exclude(signing_attachment_key=""):
            try:
                if sha256_bytes(read_private(cd.signing_attachment_key)) != cd.signing_attachment_sha256:
                    errors.append(f"合同签署附件哈希不一致 {cd.id}")
            except FileNotFoundError:
                errors.append(f"合同签署附件缺失 {cd.id}")
        # P4.1-B：合同文档/修订/订单绑定/资金记录/质保计划 关联一致性（恢复后全链路可达）
        from django.db.models import Q

        from apps.contracts.models import InvoiceEntry, OrderConfirmation, PaymentEntry, RetentionPlan

        for cd in ContractDocument.objects.select_related("current_revision").exclude(current_revision=None):
            if cd.current_revision.document_id != cd.id:
                errors.append(f"合同文档 current_revision 指向其他文档 {cd.id}")
        for o in OrderConfirmation.objects.select_related("contract_document", "contract_revision").exclude(Q(contract_document=None) & Q(contract_revision=None)):
            if o.contract_document_id is None or o.contract_revision_id is None or o.contract_revision.document_id != o.contract_document_id:
                errors.append(f"订单合同绑定缺文档/修订或修订不属于该文档 {o.id}")
        for p in PaymentEntry.objects.select_related("retention_plan", "reversal_of").all():
            if p.retention_plan_id and p.retention_plan.order_id != p.order_id:
                errors.append(f"回款引用的质保计划不属于同一合同 {p.id}")
            if p.reversal_of_id:
                if not p.is_reversal:
                    errors.append(f"反向凭证标记缺失 {p.id}")
                if not p.reversal_of.void:
                    errors.append(f"反向凭证对应的原记录未冲销 {p.id}")
            if p.is_reversal and not p.reversal_of_id:
                errors.append(f"反向凭证缺少原记录引用 {p.id}")
        for i in InvoiceEntry.objects.select_related("reversal_of").all():
            if i.reversal_of_id:
                if not i.is_reversal:
                    errors.append(f"红字票据标记缺失 {i.id}")
                if not i.reversal_of.void:
                    errors.append(f"红字票据对应的原票据未冲红 {i.id}")
            if i.is_reversal and not i.reversal_of_id:
                errors.append(f"红字票据缺少原票据引用 {i.id}")
        for rp in RetentionPlan.objects.select_related("superseded_by").exclude(superseded_by=None):
            if rp.superseded_by.order_id != rp.order_id:
                errors.append(f"质保计划替代链跨合同 {rp.id}")
        if expect_manifest:
            from apps.accounts.management.commands.ish_backup import sha256_file
            from apps.common.integrity import table_counts  # P4.1-B：行数口径单一来源（与备份共用）

            man = json.loads(open(expect_manifest, encoding="utf-8").read())
            now = table_counts()
            from django.apps import apps as _apps

            skip_tables = {t.strip() for t in (ignore_tables or "").split(",") if t.strip()}
            skip_labels = {m._meta.label for m in _apps.get_models() if m._meta.db_table in skip_tables}
            growth_tables = {t.strip() for t in (allow_growth_tables or "").split(",") if t.strip()}
            growth_labels = {m._meta.label for m in _apps.get_models() if m._meta.db_table in growth_tables}
            for label, n in man.get("table_counts", {}).items():
                if label in skip_labels:
                    continue
                actual = now.get(label)
                if label in growth_labels:
                    if actual is None or actual < n:
                        errors.append(f"表行数与备份清单不一致：{label} 期望至少 {n} 实际 {actual}")
                elif actual != n:
                    errors.append(f"表行数与备份清单不一致：{label} 期望 {n} 实际 {actual}")
            # 私有目录必须与备份清单逐文件一致（不多不少，哈希相同）
            root = settings.PRIVATE_STORAGE_DIR
            want = {f["path"]: f["sha256"] for f in man.get("files", [])}
            have = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} if root.exists() else set()
            for rel in sorted(set(want) - have)[:20]:
                errors.append(f"私有文件缺失：{rel}")
            for rel in sorted(have - set(want))[:20]:
                errors.append(f"私有目录含备份清单之外的文件：{rel}")
            for rel in sorted(set(want) & have):
                if sha256_file(root / rel) != want[rel]:
                    errors.append(f"私有文件哈希不一致：{rel}")
        roles = sorted(set(User.objects.values_list("role", flat=True)))
        self.stdout.write(f"用户 {User.objects.count()}（角色：{roles}）")
        from apps.contracts.models import ContractDocument, ContractRevision

        self.stdout.write(f"已生成报价版本 {revs.count()}，合同文档 {ContractDocument.objects.count()}（冻结版本 {ContractRevision.objects.filter(status=ContractRevision.GENERATED).count()}），案例册 {CaseRelease.objects.count()}，附件 {Attachment.objects.count()}，项目参与关系 {ProjectParty.objects.count()}")
        if errors:
            raise CommandError("完整性校验失败：\n" + "\n".join(errors[:50]))
        self.stdout.write(self.style.SUCCESS("完整性校验通过"))
