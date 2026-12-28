"""五类角色与动态权限下发策略（R13）。前端菜单只是体验，所有授权在此执行。

R13 升级：
- 权限管理员（ADMIN）默认拥有系统全部有效权限，并可将系统任意权限下发给任意角色（RolePolicy）或任意单个账号（granted_caps / revoked_caps）。
- 不再强制固定角色权限；若未配置自定义 RolePolicy，则自动沿用各角色默认权限模板。
- 全模块删除权限独立受控（quote.delete / project.delete / contract.delete / order.delete / performance.delete / product.delete / account.delete / preset.delete / case.delete / dictionary.delete / user.delete）。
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
BUSINESS = {ADMIN, LEADER, ASSISTANT, SALES, FINANCE}

# 历史已废止/关闭的能力键（不参与下发）
RETIRED_CAPS = {"project_finance.access", "inquiry.read", "inquiry.write", "project.see_scale_note"}

CAP = {
    # ---- 技术与权限管理 ----
    "user.manage": {ADMIN},
    "user.delete": {ADMIN},
    "system.status": {ADMIN, LEADER},
    "audit.read": {ADMIN, LEADER},
    "legal_entity.write": {ADMIN, LEADER, ASSISTANT},
    "template.signoff": {ADMIN, LEADER},
    "template.propose": {ADMIN, LEADER, ASSISTANT},
    "template.publish": {ADMIN, LEADER},
    # ---- 主数据 ----
    "product.write": {ADMIN, LEADER, ASSISTANT},
    "product.delete": {ADMIN, LEADER},
    "product.see_price": {ADMIN, LEADER, ASSISTANT},
    "account.read": BUSINESS,
    "account.write": {ADMIN, LEADER, ASSISTANT, SALES},
    "account.delete": {ADMIN, LEADER},
    "account.category": {ADMIN, LEADER, ASSISTANT},
    "performance.export": {ADMIN, LEADER, ASSISTANT, FINANCE, SALES},
    "performance.customer_export": {ADMIN, LEADER, ASSISTANT, SALES},
    # ---- 项目 ----
    "project.read": BUSINESS,
    "project.create": {ADMIN, LEADER, ASSISTANT, SALES},
    "project.edit": {ADMIN, LEADER, ASSISTANT, SALES},
    "project.edit_any": {ADMIN, LEADER, ASSISTANT},
    "project.delete": {ADMIN, LEADER},
    "project.see_scale_note": set(),
    "update.presale.write": {ADMIN, LEADER, ASSISTANT, SALES},
    "update.execution.write": {ADMIN, LEADER, ASSISTANT, FINANCE},
    "milestone.init": {ADMIN, LEADER, ASSISTANT},
    "project.handoff": {ADMIN, LEADER, ASSISTANT},
    "project.handoff_revert": {ADMIN, LEADER},
    # ---- 报价 ----
    "quote.access": {ADMIN, LEADER, ASSISTANT},
    "quote.delete": {ADMIN, LEADER},
    "preset.delete": {ADMIN, LEADER},
    "quote.master_create": {ADMIN, LEADER, ASSISTANT},
    # ---- 合同/订单与财务 ----
    "order.access": {ADMIN, LEADER, ASSISTANT, FINANCE},
    "order.confirm": {ADMIN, LEADER, ASSISTANT, FINANCE},
    "order.amount": {ADMIN, LEADER, ASSISTANT},
    "order.revoke": {ADMIN, LEADER},
    "order.delete": {ADMIN, LEADER},
    "contract.doc": {ADMIN, LEADER, ASSISTANT},
    "contract.doc_manage": {ADMIN, LEADER},
    "contract.delete": {ADMIN, LEADER},
    "finance.read": {ADMIN, LEADER, FINANCE},
    "finance.write": {ADMIN, LEADER, FINANCE},
    "finance.retention.manage": {ADMIN, LEADER, FINANCE},
    # ---- 业绩与案例 ----
    "performance.read": BUSINESS,
    "performance.see_all": {ADMIN, LEADER, ASSISTANT, FINANCE},
    "performance.see_amount": {ADMIN, LEADER, ASSISTANT},
    "performance.write": {ADMIN, LEADER, ASSISTANT},
    "performance.approve": {ADMIN, LEADER},
    "performance.delete": {ADMIN, LEADER},
    "case.read": {ADMIN, LEADER, ASSISTANT, SALES},
    "case.generate": {ADMIN, LEADER, ASSISTANT, SALES},
    "case.withdraw": {ADMIN, LEADER},
    "case.delete": {ADMIN, LEADER},
    # ---- 导入与字典 ----
    "import.run": {ADMIN, LEADER, ASSISTANT},
    "project_finance.access": set(),
    "inquiry.read": set(),
    "inquiry.write": set(),
    "performance.publish": {ADMIN, LEADER, ASSISTANT},
    "delivery.write": {ADMIN, LEADER, ASSISTANT},
    "payment.write": {ADMIN, LEADER, FINANCE},
    "stage.config": {ADMIN, LEADER, ASSISTANT},
    "dictionary.read": BUSINESS,
    "dictionary.write": {ADMIN, LEADER, ASSISTANT},
    "dictionary.delete": {ADMIN, LEADER},
    "attachment.classify": {ADMIN, LEADER, ASSISTANT},
}

GRANTABLE_CAPS = frozenset(k for k in CAP if k not in RETIRED_CAPS)

# 分组中文权限目录：供系统设置「权限下发矩阵」动态渲染，所有权限均可自由下发给任意角色/账号
CAP_CATALOG = [
    {
        "group": "工作台与项目管理",
        "items": [
            ("project.read", "查看项目与工作台动态"),
            ("project.create", "新建项目"),
            ("project.edit", "编辑本人/参与项目"),
            ("project.edit_any", "管理全部项目与指派成员"),
            ("update.presale.write", "填写售前跟进进展"),
            ("update.execution.write", "填写执行交付进展"),
            ("milestone.init", "维护执行节点"),
            ("delivery.write", "更新生产/交付状态"),
            ("project.handoff", "确认中标并转交商务"),
            ("project.handoff_revert", "撤销中标锁定"),
            ("stage.config", "配置交付/资金阶段字典"),
        ],
    },
    {
        "group": "报价中心（科莱德 / 孚尔德 / 博恩特）",
        "items": [
            ("quote.access", "进入报价中心（新建/编辑/生成报价）"),
            ("quote.master_create", "报价内快速新建客户/项目/产品"),
            ("product.see_price", "查看产品参考价格"),
            ("template.propose", "提交团队报价模板与公司配置变更"),
            ("template.publish", "审批发布团队模板与公司配置"),
            ("template.signoff", "签收报价与合同正式模板"),
        ],
    },
    {
        "group": "业绩管理与业绩展示",
        "items": [
            ("performance.read", "查看业绩台账"),
            ("performance.see_all", "查看全团队业绩"),
            ("performance.see_amount", "查看/填写业绩内部金额与备注"),
            ("performance.write", "新增/修改业绩与交付明细"),
            ("performance.approve", "审核确认/撤销业绩"),
            ("performance.publish", "设置业绩对外公开与名称授权"),
            ("performance.export", "导出内部业绩 Excel / PDF"),
            ("performance.customer_export", "业绩展示：下载客户业绩表 PDF / Excel"),
            ("case.read", "业绩展示：浏览可公开案例"),
            ("case.generate", "业绩展示：生成对外案例册 PDF"),
            ("case.withdraw", "撤回已发布对外案例册"),
        ],
    },
    {
        "group": "财务与合同管理",
        "items": [
            ("order.access", "查看合同一览与订单确认"),
            ("order.confirm", "新建与确认合同/订单"),
            ("order.amount", "查看与编辑合同总金额与单价"),
            ("order.revoke", "撤销已确认合同/订单"),
            ("contract.doc", "起草、生成、下载正式合同文档"),
            ("contract.doc_manage", "取消合同文档或撤回签署"),
            ("finance.read", "查看财务回款/开票/质保金明细"),
            ("finance.write", "登记/冲销回款与开票记录"),
            ("finance.retention.manage", "管理质保金计划与到期跟踪"),
            ("payment.write", "更新项目资金状态线"),
        ],
    },
    {
        "group": "主数据与基础资料",
        "items": [
            ("account.read", "查看客户与联系人"),
            ("account.write", "新增/修改客户与联系人"),
            ("account.category", "维护客户类别"),
            ("product.write", "维护产品型号库"),
            ("dictionary.read", "读取业务下拉字典"),
            ("dictionary.write", "维护业务下拉字典"),
            ("attachment.classify", "设置附件类别与销售可见授权"),
            ("import.run", "Excel 批量数据导入"),
        ],
    },
    {
        "group": "全位置删除权限",
        "items": [
            ("quote.delete", "删除报价单（含强制级联清理）"),
            ("preset.delete", "删除报价常用模板"),
            ("project.delete", "删除项目（含强制级联清理）"),
            ("contract.delete", "删除合同文档"),
            ("order.delete", "删除合同/订单确认记录"),
            ("performance.delete", "删除业绩记录"),
            ("case.delete", "删除对外案例册"),
            ("product.delete", "删除产品型号"),
            ("account.delete", "删除客户与联系人"),
            ("dictionary.delete", "删除业务字典项"),
            ("user.delete", "删除员工账号"),
        ],
    },
    {
        "group": "系统与权限管理",
        "items": [
            ("user.manage", "账号管理与权限任意下发"),
            ("legal_entity.write", "编辑三家公司主体资料与条款"),
            ("system.status", "查看系统运行状态"),
            ("audit.read", "查看操作审计日志"),
        ],
    },
]

FINANCE_BUSINESS_CAPS = {"project.create", "project.edit", "project.edit_any", "performance.write", "delivery.write", "milestone.init"}
FINANCE_QUOTE_CAPS = {"quote.access", "product.see_price", "quote.master_create"}

VALID_ROLES = {k for k, _ in ROLE_CHOICES}
ROLE_LABELS = dict(ROLE_CHOICES)
ROLE_ORDER = [ADMIN, LEADER, ASSISTANT, SALES, FINANCE]

# 角色自定义策略轻量缓存（进程内），修改 RolePolicy 时立即失效
_ROLE_POLICY_CACHE: dict[str, set[str]] | None = None


def invalidate_role_policy_cache():
    global _ROLE_POLICY_CACHE
    _ROLE_POLICY_CACHE = None


def _load_role_policies() -> dict[str, set[str]]:
    global _ROLE_POLICY_CACHE
    if _ROLE_POLICY_CACHE is not None:
        return _ROLE_POLICY_CACHE
    try:
        from apps.accounts.models import RolePolicy

        loaded = {}
        for rp in RolePolicy.objects.all():
            if rp.role in VALID_ROLES and isinstance(rp.caps, list):
                loaded[rp.role] = {c for c in rp.caps if c in GRANTABLE_CAPS}
        _ROLE_POLICY_CACHE = loaded
        return loaded
    except Exception:  # noqa: BLE001 —— 迁移尚未建表或单元测试早期安全回退默认策略
        return {}


def default_caps_for_role(role: str) -> list[str]:
    """返回角色出厂默认权限（不含数据库 RolePolicy 覆盖）。"""
    if role == ADMIN:
        return sorted(GRANTABLE_CAPS)
    out = set()
    for cap, roles in CAP.items():
        if cap in RETIRED_CAPS:
            continue
        rset = set(roles)
        if getattr(settings, "FINANCE_SCOPE", "BUSINESS") == "BUSINESS" and cap in FINANCE_BUSINESS_CAPS:
            rset.add(FINANCE)
        if getattr(settings, "FINANCE_QUOTE", False) and cap in FINANCE_QUOTE_CAPS:
            rset.add(FINANCE)
        if role in rset:
            out.add(cap)
    return sorted(out)


def effective_roles(cap):
    if cap in RETIRED_CAPS or cap not in CAP:
        return set()
    policies = _load_role_policies()
    roles = set()
    for r in VALID_ROLES:
        if r == ADMIN:
            roles.add(ADMIN)
        elif r in policies:
            if cap in policies[r]:
                roles.add(r)
        else:
            if cap in default_caps_for_role(r):
                roles.add(r)
    return roles


def effective_caps(role):
    if role == ADMIN:
        return sorted(GRANTABLE_CAPS)
    policies = _load_role_policies()
    if role in policies:
        return sorted(policies[role])
    return default_caps_for_role(role)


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
    if not (user and getattr(user, "is_authenticated", False)):
        return []
    roles = assigned_roles(user)
    caps = set(GRANTABLE_CAPS) if ADMIN in roles else effective_caps_for_roles(roles)
    granted = getattr(user, "granted_caps", None) or []
    revoked = getattr(user, "revoked_caps", None) or []
    if isinstance(granted, (list, tuple, set)):
        caps.update(c for c in granted if c in GRANTABLE_CAPS)
    if isinstance(revoked, (list, tuple, set)):
        caps.difference_update(c for c in revoked if c in GRANTABLE_CAPS)
    if ADMIN in roles:
        # 防止管理员误回收自身权限管理导致系统锁死
        caps.add("user.manage")
    return sorted(caps)


def role_of(user):
    """主角色兼容接口（不用于多角色权限判断，权限判断请使用 can() / has_role() / assigned_roles()）。"""
    return getattr(user, "role", None) if user and user.is_authenticated else None


def can(user, cap):
    if cap in RETIRED_CAPS or cap not in GRANTABLE_CAPS:
        return False
    if not (user and getattr(user, "is_authenticated", False)):
        return False
    return cap in effective_caps_for_user(user)


def is_sales_restricted(user) -> bool:
    """是否受单销售角色范围/只读/字段裁剪限制（具备 project.edit_any 如 ADMIN/LEADER/获授权者均不受限）。"""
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
