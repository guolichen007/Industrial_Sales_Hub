"""五类角色与授权策略的唯一来源（V2.1-LAN）。前端菜单隐藏只是体验，所有授权在此执行。

V2.1 变更（见 docs/decisions/V2.1-LAN-决策记录.md）：
- D2：销售无任何报价/价格/合同金额能力。
- D5：财务只维护合同确认状态与执行进度，无金额读写；独立财务台账关闭。
- D7：项目可见范围（visible）与可编辑范围（editable）、业绩范围相互独立。
- 管理员为技术角色：账号、基础配置、诊断；不默认拥有报价、金额、业绩等业务敏感能力。
"""
from django.conf import settings
from rest_framework.permissions import SAFE_METHODS, BasePermission

ADMIN, LEADER, ASSISTANT, SALES, FINANCE = "ADMIN", "LEADER", "ASSISTANT", "SALES", "FINANCE"
ROLE_CHOICES = [
    (ADMIN, "管理员"),
    (LEADER, "部门负责人"),
    (ASSISTANT, "商务助理"),
    (SALES, "销售人员"),
    (FINANCE, "财务人员"),
]
ALL = {ADMIN, LEADER, ASSISTANT, SALES, FINANCE}
BUSINESS = {LEADER, ASSISTANT, SALES, FINANCE}

CAP = {
    # ---- 技术管理 ----
    "user.manage": {ADMIN},
    "system.status": {ADMIN, LEADER},
    "audit.read": {ADMIN, LEADER},
    "legal_entity.write": {ADMIN, LEADER, ASSISTANT},
    "template.signoff": {LEADER},  # RC2：报价/合同模板签收仅部门负责人
    "template.propose": {LEADER, ASSISTANT},  # R03.2：团队模板提案与公司配置变更申请
    "template.publish": {LEADER},  # R03.2：团队模板审批发布、停用及公司配置变更审批
    # ---- 主数据 ----
    "product.write": {LEADER, ASSISTANT},
    "product.see_price": {LEADER, ASSISTANT},
    "account.read": BUSINESS,
    "account.write": {LEADER, ASSISTANT, SALES},
    "account.delete": {LEADER},
    "account.category": {LEADER, ASSISTANT},  # RC2：客户自定义类别字典
    "performance.export": {LEADER, ASSISTANT, FINANCE, SALES},  # RC2：按各自可见范围与字段白名单导出内部 Excel
    "performance.customer_export": {LEADER, ASSISTANT, SALES},  # R02-06：客户业绩六字段导出（LEADER/ASSISTANT 授权行；SALES 仅本人范围内已授权行；FINANCE 不扩权）
    # ---- 项目 ----
    "project.read": BUSINESS,  # 管理员（技术角色）默认不浏览业务项目
    "project.create": {LEADER, ASSISTANT, SALES},
    "project.edit": {LEADER, ASSISTANT, SALES},  # SALES 仅限 editable_projects
    "project.edit_any": {LEADER, ASSISTANT},  # 可编辑全部项目、指派负责人与成员、设置“成交”
    "project.delete": {LEADER},
    "project.see_scale_note": {LEADER, ASSISTANT},  # R02-04：预计规模已从 API 移除；保留键作历史拒绝标记
    "update.presale.write": {LEADER, ASSISTANT, SALES},
    "update.execution.write": {LEADER, ASSISTANT, FINANCE},
    "milestone.init": {LEADER, ASSISTANT},
    "project.handoff": {LEADER, ASSISTANT},  # RC3-G1：中标确认/转交商务（锁定销售写入）
    "project.handoff_revert": {LEADER},  # 撤销中标（误操作或失标）仅负责人，必须填原因
    # ---- 报价（销售/管理员任何口径均无；财务见 FINANCE_QUOTE_CAPS） ----
    "quote.access": {LEADER, ASSISTANT},
    # R02-02：报价内快速新增主数据（专用入口，复用领域校验；FINANCE 经 FINANCE_QUOTE 获得，
    # 仅限必要字段——不获得客户删除/批量导入/产品停用/项目指派等全局主数据管理权）
    "quote.master_create": {LEADER, ASSISTANT},
    # ---- 合同/订单（D5：财务可确认，不可见/写金额） ----
    "order.access": {LEADER, ASSISTANT, FINANCE},
    "order.confirm": {LEADER, ASSISTANT, FINANCE},
    "order.amount": {LEADER, ASSISTANT},
    "order.revoke": {LEADER},
    # R02-09：合同文档（草稿/生成/下载/签署登记：负责人与商务助理；取消/重要撤销仅负责人；财务无全文访问）
    "contract.doc": {LEADER, ASSISTANT},
    "contract.doc_manage": {LEADER},
    # R02-08：财务执行明细（最小权限扩展，明确待业务签收）：负责人与财务。
    # 财务只读合同应收基数并读写实际资金/发票/质保金额；不获得 order.amount 编辑、业绩内部金额、
    # 公开授权、中标撤销或模板签收；ASSISTANT/SALES/ADMIN 不获得任何真实资金明细。
    "finance.read": {LEADER, FINANCE},
    "finance.write": {LEADER, FINANCE},
    "finance.retention.manage": {LEADER, FINANCE},
    # ---- 业绩与案例 ----
    "performance.read": BUSINESS,
    "performance.see_all": {LEADER, ASSISTANT, FINANCE},
    "performance.see_amount": {LEADER, ASSISTANT},
    "performance.write": {LEADER, ASSISTANT},
    "performance.approve": {LEADER},
    "case.read": {LEADER, ASSISTANT, SALES},
    "case.generate": {LEADER, ASSISTANT, SALES},  # 服务端白名单，销售不获得内部编辑权
    "case.withdraw": {LEADER},
    # ---- 导入 ----
    "import.run": {LEADER, ASSISTANT},
    # ---- 已关闭能力（D5）：独立财务台账。保留键以便代码明确拒绝 ----
    "project_finance.access": set(),
    # ---- R02-01：询价登记已废止（保留键 = 显式拒绝，effective_caps 不含任何角色；旧数据只读封存）----
    "inquiry.read": set(),
    "inquiry.write": set(),
    "performance.publish": {LEADER, ASSISTANT},  # 修改“允许对外展示/业主名称授权”（公开审批相关），财务不可
    "delivery.write": {LEADER, ASSISTANT},  # 生产/交付状态线
    "payment.write": {LEADER, FINANCE},  # 资金状态线（仅状态枚举，不含金额）
    "stage.config": {LEADER, ASSISTANT},  # 阶段展示名/排序/停用
    # ---- R02-04/07：统一业务字典（行业/主机类型/供货产品类型）----
    "dictionary.read": BUSINESS,
    "dictionary.write": {LEADER, ASSISTANT},
    "attachment.classify": {LEADER, ASSISTANT},  # 附件类别与“销售可见”授权（财务不获得，即使 BUSINESS 口径）
}

# RC3-G0 业务口径（docs/RC3-业务角色与字段矩阵.md）：财务纳入商务板块。
#   ISH_FINANCE_SCOPE=BUSINESS（默认）：财务可建/改项目资料、登记询价、录入/更新业绩（不含金额与公开授权）、维护交付与资金状态；
#                    RC2：恢复 V2.1 D5（财务只做合同确认与执行节点）。
#   ISH_FINANCE_QUOTE（RC3 收口 D-2，默认随 BUSINESS 口径开启）：财务使用完整报价中心——新建/编辑/生成/下载报价、历史价格、
#                    产品库单价（报价选型需要）。**只**授予 FINANCE_QUOTE_CAPS 两项；合同金额（order.amount）与业绩内部金额
#                    （performance.see_amount）不随之授予，任何开关都不会给财务这两项。设 0 可关闭财务报价。
#   任何口径下：销售无报价/价格/合同金额；财务不能审批业绩、不能签收模板、不能修改公开授权、不能看“预计规模”自由文本、不能撤销中标。
FINANCE_BUSINESS_CAPS = {"project.create", "project.edit", "project.edit_any", "performance.write", "delivery.write", "milestone.init"}  # R02-01：移除 inquiry.read/write
FINANCE_QUOTE_CAPS = {"quote.access", "product.see_price", "quote.master_create"}


def effective_roles(cap):
    roles = set(CAP[cap])
    if getattr(settings, "FINANCE_SCOPE", "BUSINESS") == "BUSINESS" and cap in FINANCE_BUSINESS_CAPS:
        roles.add(FINANCE)
    if getattr(settings, "FINANCE_QUOTE", False) and cap in FINANCE_QUOTE_CAPS:
        roles.add(FINANCE)
    return roles


def effective_caps(role):
    return sorted(k for k in CAP if role in effective_roles(k))


VALID_ROLES = {k for k, _ in ROLE_CHOICES}
ROLE_LABELS = dict(ROLE_CHOICES)
ROLE_ORDER = [ADMIN, LEADER, ASSISTANT, SALES, FINANCE]


def assigned_roles(user) -> set[str]:
    """返回用户拥有的全部有效角色集合（主角色 + additional_roles，去重且仅接受 ROLE_CHOICES）。"""
    if not (user and getattr(user, "is_authenticated", False)):
        return set()
    out = set()
    primary = getattr(user, "role", None)
    if primary in VALID_ROLES:
        out.add(primary)
    extra = getattr(user, "additional_roles", None) or []
    if isinstance(extra, (list, tuple, set)):
        for r in extra:
            if r in VALID_ROLES:
                out.add(r)
    return out


def assigned_roles_list(user) -> list[str]:
    """返回稳定排序的用户角色列表（按 ROLE_ORDER 排列）。"""
    roles = assigned_roles(user)
    return [r for r in ROLE_ORDER if r in roles]


def has_role(user, role: str) -> bool:
    return role in assigned_roles(user)


def effective_caps_for_roles(roles) -> set[str]:
    caps: set[str] = set()
    for r in roles or ():
        if r in VALID_ROLES:
            caps.update(effective_caps(r))
    return caps


def effective_caps_for_user(user) -> list[str]:
    return sorted(effective_caps_for_roles(assigned_roles(user)))


def role_of(user):
    """主角色兼容接口（不用于多角色权限判断，权限判断请使用 can() / has_role() / assigned_roles()）。"""
    return getattr(user, "role", None) if user and user.is_authenticated else None


def can(user, cap):
    return bool(assigned_roles(user) & effective_roles(cap))


def is_sales_restricted(user) -> bool:
    """是否受单销售角色范围/只读/字段裁剪限制（具备 project.edit_any 如 LEADER+SALES 则不受限）。"""
    return has_role(user, SALES) and not can(user, "project.edit_any")


def sales_project_scope_own():
    """D7：销售项目可见范围是否仅本人（ISH_PROJECT_VISIBILITY=OWN）。"""
    return settings.PROJECT_VISIBILITY == "OWN"


class HasCap(BasePermission):
    """用法：permission_classes = [HasCap.of("quote.access")]；可分别指定读/写能力。"""

    read_cap = None
    write_cap = None

    @classmethod
    def of(cls, write_cap, read_cap=None):
        return type("HasCap_" + write_cap.replace(".", "_"), (cls,), {"write_cap": write_cap, "read_cap": read_cap})

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated and request.user.is_active):
            return False
        if request.method in SAFE_METHODS:
            cap = self.read_cap or self.write_cap
            return cap == "*" or can(request.user, cap)
        return can(request.user, self.write_cap)
