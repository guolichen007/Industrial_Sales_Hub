"""写入本地体验演示数据（含全权限万能账号 owner + 三家公司独立报价/项目/合同/业绩样例）。

用法：python manage.py seed_demo [--password 演示密码] [--owner-password 万能账号密码]
"""
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.contracts.models import ContractDocument, ContractLine, ContractRevision, OrderConfirmation, OrderSupplyLine, PaymentEntry
from apps.organizations.models import Account, Contact, LegalEntity, TemplateSignoff
from apps.performances.models import Performance, PerformanceItem
from apps.products.models import ParameterDefinition, Product, ProductCategory
from apps.projects.models import Project, ProjectParty, ProjectUpdate
from apps.quotations.models import Quote, QuoteLine, QuoteRevision
from apps.quotations.pdf import TEMPLATE_VERSION

TERMS_A = "1. Prices are inclusive of 13% VAT.\n2. Delivery: 2 months after receipt of advance payment.\n3. Warranty: 18 months after delivery or 12 months after commissioning, whichever comes first."
TERMS_BC = "1. 报价含 13% 增值税专用发票。\n2. 交货期：收到预付款后 2 个月。\n3. 质保期：交货后 18 个月或者投入使用后 12 个月，先到为准。"


class Command(BaseCommand):
    help = "写入本地演示数据（含 owner 全权限万能账号及三家公司样板单据）"

    def add_arguments(self, parser):
        parser.add_argument("--password", default="Demo@2026")
        parser.add_argument("--owner-password", default="Owner@2026")

    @transaction.atomic
    def handle(self, *args, password, owner_password, **kw):
        from django.conf import settings
        from django.core.management.base import CommandError

        if not settings.DEMO_SEED_ALLOWED:
            raise CommandError(f"当前为 {settings.MODE} 模式：禁止写入演示数据与演示账号。")

        # 始终确保 owner 全权限万能账号存在（本地体验专用）
        owner, created = User.objects.get_or_create(
            username="owner",
            defaults={
                "display_name": "总管理员·Owner",
                "role": "ADMIN",
                "additional_roles": ["LEADER", "ASSISTANT", "SALES", "FINANCE"],
                "is_staff": True,
                "is_superuser": True,
                "is_active": True,
            },
        )
        owner.role = "ADMIN"
        owner.additional_roles = ["LEADER", "ASSISTANT", "SALES", "FINANCE"]
        owner.is_staff = True
        owner.is_superuser = True
        owner.is_active = True
        owner.set_password(owner_password)
        owner.save()

        if User.objects.filter(username="leader").exists():
            self.stdout.write(self.style.SUCCESS(f"已刷新本地万能账号 owner（密码：{owner_password}），其余演示数据已存在。"))
            return

        users = {"owner": owner}
        for un, name, role in [
            ("admin", "权限管理员", "ADMIN"),
            ("leader", "张经理", "LEADER"),
            ("assistant", "商务·刘敏", "ASSISTANT"),
            ("sales", "销售·李工", "SALES"),
            ("sales2", "销售·王工", "SALES"),
            ("finance", "财务·陈静", "FINANCE"),
        ]:
            u = User(username=un, display_name=name, role=role, is_staff=(role == "ADMIN"))
            u.set_password(password)
            u.save()
            users[un] = u

        ents = [
            LegalEntity.objects.create(
                code="A", short_name="博恩特", name="博恩特机电设备（北京）有限公司", name_en="Bolenteck Technik (Beijing) Co., Ltd.",
                template_key="A", quote_prefix="BT", address="北京市朝阳区演示路 1 号", phone="15313020177", email="info@bolenteck.com",
                default_sender_name="刘洋", default_sender_phone="15313020177", default_sender_email="info@bolenteck.com",
                default_delivery_terms="2个月", default_payment_terms="30%预付款，70%提货款",
                default_warranty="交货后18个月或者投入使用后12个月，先到为准。", default_terms=TERMS_A,
                price_basis="GROSS", show_tax_columns=False,
            ),
            LegalEntity.objects.create(
                code="B", short_name="孚尔德", name="孚尔德工业技术（北京）有限公司", name_en="FIELD Industrial Technology Co., Ltd.",
                template_key="B", quote_prefix="FD", address="北京市亦庄经开区演示大道 88 号", phone="17600677889", email="info@field-international.cn",
                default_sender_name="高齐", default_sender_phone="17600677889", default_sender_email="info@field-international.cn",
                default_delivery_terms="1个月", default_payment_terms="30%预付款，70%提货款",
                default_warranty="交货后18个月或者投入使用后12个月，先到为准。", default_terms=TERMS_BC,
                price_basis="GROSS", show_tax_columns=False,
            ),
            LegalEntity.objects.create(
                code="C", short_name="科莱德", name="科莱德电气科技（北京）有限公司", name_en="Kelad Electrical Technology Co., Ltd.",
                template_key="C", quote_prefix="KL", address="北京市顺义区港区物流园 6 号", phone="13716636678", email="tan.li@kelad.cn",
                default_sender_name="谭莉", default_sender_phone="13716636678", default_sender_email="tan.li@kelad.cn",
                default_delivery_terms="2个月", default_payment_terms="20%预付款，80%到货款",
                default_warranty="交货后18个月或者投入使用后12个月，先到为准。", default_terms=TERMS_BC,
                price_basis="GROSS", show_tax_columns=False,
            ),
        ]
        # 为本地演示环境预签收三家模板，方便直接体验正式 PDF 渲染
        for e in ents:
            TemplateSignoff.objects.create(
                entity=e, template_key=e.template_key, template_version=TEMPLATE_VERSION,
                config_sha256=e.signoff_config_sha256(),
                config={k: getattr(e, k) for k in e.SIGNOFF_FIELDS},
                note="本地演示环境默认样张核对", signed_by=owner,
            )
            TemplateSignoff.objects.create(
                entity=e, template_key="CONTRACT", template_version=ContractRevision.TEMPLATE_VERSION,
                config_sha256=e.contract_signoff_config_sha256(),
                config={k: getattr(e, k) for k in e.CONTRACT_SIGNOFF_FIELDS},
                note="本地演示环境默认合同核对", signed_by=owner,
            )

        cats = {}
        for i, (cname, params) in enumerate([
            ("润滑系统", [("capacity", "储油量", "L"), ("control", "控制方式", ""), ("pressure", "工作压力", "MPa"), ("power", "油泵功率", "kW")]),
            ("制动器", [("torque", "制动力矩", "N·m"), ("release", "释放方式", ""), ("env", "适用环境", "")]),
            ("电缆卷筒", [("diameter", "卷筒直径", "mm"), ("length", "电缆长度", "m"), ("drive", "驱动形式", "")]),
            ("电缆", [("voltage", "额定电压", "kV"), ("section", "截面", "mm²"), ("sheath", "护套", "")]),
        ]):
            c = ProductCategory.objects.create(name=cname, sort=i)
            for j, (k, l, unit) in enumerate(params):
                ParameterDefinition.objects.create(category=c, key=k, label=l, unit=unit, sort=j)
            cats[cname] = c

        def P(k, l, v, u=""):
            return {"key": k, "label": l, "value": v, "unit": u}

        prods = [
            Product.objects.create(sku="LUB-320", model="LUB-320", name="集中润滑系统", category=cats["润滑系统"], brand="Kelad", unit="套", base_price=Decimal("39000"),
                                   params=[P("capacity", "储油量", "320", "L"), P("pressure", "工作压力", "25", "MPa"), P("power", "油泵功率", "2.2", "kW")], technical_desc="含主站、分配器及管路附件，防爆 IP65。"),
            Product.objects.create(sku="BRK-600", model="BRK-600", name="安全盘式制动器", category=cats["制动器"], brand="Field", unit="台", base_price=Decimal("18200"),
                                   params=[P("torque", "制动力矩", "6000", "N·m"), P("release", "释放方式", "液压释放")], technical_desc="适用于高湿盐雾港口机械，带磨损报警开关。"),
            Product.objects.create(sku="CRL-80", model="CRL-80", name="变频电缆卷筒", category=cats["电缆卷筒"], brand="Bolenteck", unit="套", base_price=Decimal("28600"),
                                   params=[P("diameter", "卷筒直径", "800", "mm"), P("length", "电缆长度", "120", "m")], technical_desc="磁滞/变频恒张力驱动，配集电滑环。"),
            Product.objects.create(sku="CAB-3x35", model="CAB-3×35", name="耐弯曲卷筒电缆", category=cats["电缆"], brand="Bolenteck", unit="米", base_price=Decimal("126"),
                                   params=[P("voltage", "额定电压", "0.6/1", "kV"), P("section", "截面", "3×35", "mm²")], technical_desc="PUR外护套耐拖拽、耐油耐寒 -40℃。"),
        ]

        accs = {}
        for name, kinds, region, industry, contacts in [
            ("北方重工设备有限公司", ["客户", "主机厂"], "辽宁", "港口", [("陈工", "采购部", "采购经理", "13800000101"), ("刘工", "技术部", "工程师", "13900000212")]),
            ("华东港口产业集团", ["客户", "业主"], "江苏", "港口", [("赵经理", "设备部", "项目经理", "13700000880")]),
            ("远达能源工程有限公司", ["客户", "总包单位"], "山西", "电厂", [("王工", "项目部", "负责人", "13500000122")]),
            ("南方港机制造股份有限公司", ["客户", "主机厂"], "广东", "港口", [("黄工", "技术中心", "主任工程师", "13300000456")]),
        ]:
            a = Account.objects.create(name=name, kinds=kinds, region=region, industry=industry, created_by=users["assistant"])
            for cn, d, pos, m in contacts:
                Contact.objects.create(account=a, name=cn, department=d, position=pos, mobile=m)
            accs[name] = a

        now = timezone.now()
        today = timezone.localdate()
        specs = [
            ("PRJ-26001", "滨海煤码头堆取料机改造", "港口", "斗轮机", "江苏", "投标中", "sales", [("华东港口产业集团", "客户"), ("北方重工设备有限公司", "主机厂")], "港口能源集团"),
            ("PRJ-26002", "东部电厂输煤系统更新", "电厂", "皮带输送机", "山西", "报价中", "sales2", [("远达能源工程有限公司", "客户")], "能源集团"),
            ("PRJ-26003", "南方港口岸桥制动器配套", "港口", "卸船机", "广东", "技术交流", "sales", [("南方港机制造股份有限公司", "客户")], ""),
        ]
        projects = []
        for code, name, ind, mach, reg, phase, owner_key, parties, inv in specs:
            p = Project.objects.create(
                code=code, name=name, industry=ind, machine_type=mach, region=reg, presale_phase=phase,
                sales_owner=users[owner_key], investor=inv, description=f"{name}（本地体验演示项目）", created_by=users[owner_key],
            )
            for an, role in parties:
                ProjectParty.objects.create(project=p, account=accs[an], party_role=role, is_primary=(role == "客户"))
            projects.append(p)

        ProjectUpdate.objects.create(
            project=projects[0], stream="PRESALE", title="主机厂技术澄清完成，已确认接口尺寸",
            content="技术答疑已提交，等待发第二版正式报价。", phase="投标中", contact_name="陈工",
            next_action="出具博恩特卷筒与电缆联合报价", next_action_date=today + timedelta(days=2),
            happened_at=now - timedelta(hours=3), created_by=users["sales"],
        )
        ProjectUpdate.objects.create(
            project=projects[1], stream="PRESALE", title="现场踏勘与工况确认",
            content="确认润滑点数 48 点，工作压力 25MPa，准备科莱德报价。", phase="报价中", contact_name="王工",
            next_action="发送科莱德润滑系统报价单", next_action_date=today + timedelta(days=4),
            happened_at=now - timedelta(hours=8), created_by=users["sales2"],
        )
        ProjectUpdate.objects.create(
            project=projects[2], stream="EXECUTION", title="商务已对接制动器型号与交货期",
            content="客户倾向孚尔德 BRK-600 液压盘式制动器。", phase="技术交流", contact_name="黄工",
            next_action="确认最终采购数量", next_action_date=today + timedelta(days=5),
            happened_at=now - timedelta(days=1), created_by=users["assistant"],
        )

        # 三家公司各建一份演示报价（可直接体验分司独立报价中心 + 删除功能）
        quote_specs = [
            (ents[0], "BT-2026-001", projects[0], accs["华东港口产业集团"], prods[2], Decimal("2"), Decimal("28600"), ""),
            (ents[1], "FD-2026-001", projects[2], accs["南方港机制造股份有限公司"], prods[1], Decimal("4"), Decimal("18200"), ""),
            (ents[2], "KL-2026-001", projects[1], accs["远达能源工程有限公司"], prods[0], Decimal("1"), Decimal("39000"), "行走机构"),
        ]
        for ent, qcode, proj, rec, prod, qty, price, part_loc in quote_specs:
            q = Quote.objects.create(
                code=qcode, project=proj, legal_entity=ent, recipient=rec,
                title=f"{proj.name}报价", owner=users["assistant"], status="DRAFT",
            )
            rev = QuoteRevision.objects.create(
                quote=q, version=1, status="DRAFT", quote_date=today, valid_days=30,
                delivery_terms=ent.default_delivery_terms, payment_terms=ent.default_payment_terms,
                warranty=ent.default_warranty, terms=ent.default_terms,
                sender_name=ent.default_sender_name, sender_phone=ent.default_sender_phone, sender_email=ent.default_sender_email,
                price_basis="GROSS", pricing_policy=QuoteRevision.PRICING_GROSS_FINAL,
                total_gross=qty * price, total_net=(qty * price / Decimal("1.13")).quantize(Decimal("0.01")),
                total_tax=(qty * price - (qty * price / Decimal("1.13")).quantize(Decimal("0.01"))),
            )
            QuoteLine.objects.create(
                revision=rev, sort=1, product=prod, model=prod.model, name=prod.name, brand=prod.brand,
                part_location=part_loc, description=prod.technical_desc, params=prod.params,
                visible_param_keys=[p["key"] for p in prod.params], unit=prod.unit, qty=qty,
                unit_price=price, price_confirmed=True, tax_rate=Decimal("0.13"),
                line_gross=qty * price,
                line_net=(qty * price / Decimal("1.13")).quantize(Decimal("0.01")),
                line_tax=(qty * price - (qty * price / Decimal("1.13")).quantize(Decimal("0.01"))),
            )

        # 合同文档 + 已确认订单 + 回款样例（方便体验财务管理 + 删除）
        cdoc = ContractDocument.objects.create(
            internal_code="HT-BT-2026-001", project=projects[0], legal_entity=ents[0],
            customer=accs["华东港口产业集团"], title="工业产品购销合同（滨海煤码头）",
            status="DRAFT", created_by=users["assistant"],
        )
        crev = ContractRevision.objects.create(
            document=cdoc, version=1, template_version=ContractRevision.TEMPLATE_VERSION,
            payment_terms="30%预付款，70%提货款", delivery_terms="2个月", warranty_terms="12个月",
            created_by=users["assistant"],
        )
        ContractLine.objects.create(
            revision=crev, sort=1, product=prods[2], supply_type="电缆卷筒",
            name="变频电缆卷筒", model="CRL-80", spec="磁滞/变频恒张力驱动",
            unit="套", qty=Decimal("2"), unit_price=Decimal("28600.00"), tax_rate=Decimal("0.13"),
            line_gross=Decimal("57200.00"), line_net=Decimal("50619.47"), line_tax=Decimal("6580.53"),
        )
        cdoc.current_revision = crev
        cdoc.save(update_fields=["current_revision"])

        ord1 = OrderConfirmation.objects.create(
            internal_code="ORD-2026-001", order_ref="PO-HD-2026008", project=projects[0],
            legal_entity=ents[0], customer=accs["华东港口产业集团"], contract_document=cdoc, contract_revision=crev,
            signed_on=today - timedelta(days=15), contract_amount=Decimal("57200.00"),
            payment_terms="30%预付款，70%提货款", delivery_terms="2个月",
            product_summary="变频电缆卷筒 CRL-80 ×2套", status="CONFIRMED",
            confirmed_by=users["finance"], confirmed_at=now - timedelta(days=14), created_by=users["assistant"],
        )
        OrderSupplyLine.objects.create(
            order=ord1, sort=1, supply_type="电缆卷筒", name="变频电缆卷筒", model="CRL-80",
            unit="套", qty=Decimal("2"), unit_price=Decimal("28600.00"), line_gross=Decimal("57200.00"),
        )
        PaymentEntry.objects.create(
            order=ord1, kind="ADVANCE", amount=Decimal("17160.00"), received_on=today - timedelta(days=10),
            receipt_ref="BANK-20261218-01", created_by=users["finance"],
        )

        # 业绩管理 & 业绩展示样板（1 条已确认可对外下载 + 1 条待核实）
        perf1 = Performance.objects.create(
            title="滨海煤码头堆取料机改造项目", year=2026, signed_on=today - timedelta(days=15),
            project=projects[0], legal_entity=ents[0], customer_name="华东港口产业集团",
            region="江苏", industry="港口", machine_type="斗轮机", product_summary="变频电缆卷筒 CRL-80",
            internal_amount=Decimal("57200.00"), status="CONFIRMED", source="ORDER", order_confirmation=ord1,
            publishable=True, public_name_authorized=True, public_customer_name_authorized=True, public_project_name_authorized=True,
            public_summary="为滨海煤码头提供变频恒张力电缆卷筒系统，稳定运行于高盐雾港口工况。",
            sales_owner=users["sales"], created_by=users["assistant"], confirmed_by=owner, confirmed_at=now - timedelta(days=14),
        )
        PerformanceItem.objects.create(
            performance=perf1, supply_type="电缆卷筒", name="变频电缆卷筒", model="CRL-80",
            qty=Decimal("2"), unit="套", actual_delivery_date=today - timedelta(days=2), created_by=users["assistant"],
        )

        perf2 = Performance.objects.create(
            title="", year=2025, signed_on=today - timedelta(days=180),
            legal_entity=ents[2], customer_name="远达能源工程有限公司",
            region="山西", industry="电厂", machine_type="皮带输送机", product_summary="集中润滑系统 LUB-320",
            internal_amount=Decimal("39000.00"), status="CONFIRMED", source="MANUAL",
            publishable=True, public_customer_name_authorized=True, public_project_name_authorized=False,
            public_summary="电厂输煤皮带机防爆集中润滑系统成套供货。",
            sales_owner=users["sales2"], created_by=users["assistant"], confirmed_by=owner, confirmed_at=now - timedelta(days=120),
        )
        PerformanceItem.objects.create(
            performance=perf2, supply_type="润滑系统", name="集中润滑系统", model="LUB-320",
            qty=Decimal("1"), unit="套", actual_delivery_date=today - timedelta(days=150), created_by=users["assistant"],
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"本地体验演示数据写入完成！万能账号：owner / {owner_password}；岗位账号：assistant/sales/finance / {password}"
            )
        )
