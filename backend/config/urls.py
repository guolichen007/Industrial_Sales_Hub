from django.conf import settings
from django.http import FileResponse, Http404, JsonResponse
from django.urls import include, path, re_path
from rest_framework.routers import DefaultRouter

from apps.accounts import views as acc
from apps.audit.views import AuditViewSet
from apps.common.dashboard import DashboardView
from apps.contracts.views import (ContractDocumentViewSet, ContractLineViewSet, ContractRevisionViewSet, FinanceOrdersView, FinanceRetentionDueView,
                                      FinanceReverseView, OrderFinanceView, OrderInvoicesView, OrderPaymentsView, OrderRetentionsView, OrderViewSet)
from apps.files import views as files
from apps.imports import views as imports
from apps.organizations import views as org
from apps.performances import views as perf
from apps.products import views as prod
from apps.projects.views import ProjectViewSet, StageDefViewSet
from apps.quotations import views as quo

router = DefaultRouter(trailing_slash=True)
router.register("users", acc.UserViewSet, basename="user")
router.register("legal-entities", org.LegalEntityViewSet, basename="legal-entity")
router.register("legal-entity-change-requests", org.LegalEntityChangeRequestViewSet, basename="legal-entity-change-request")
router.register("account-categories", org.AccountCategoryViewSet, basename="account-category")
router.register("accounts", org.AccountViewSet, basename="account")
router.register("contacts", org.ContactViewSet, basename="contact")
router.register("product-categories", prod.CategoryViewSet, basename="category")
router.register("parameter-definitions", prod.ParameterDefinitionViewSet, basename="paramdef")
router.register("products", prod.ProductViewSet, basename="product")
router.register("projects", ProjectViewSet, basename="project")
router.register("stage-defs", StageDefViewSet, basename="stage-def")
router.register("business-options", org.BusinessOptionViewSet, basename="business-option")
# R02-01：询价登记已废止。旧 /api/inquiries/* 不注册，统一走 api_not_found（对所有角色 404）。
# 历史 Inquiry 表/迁移保留只读兼容，不执行 DROP 或历史迁移改写。
router.register("quotations", quo.QuoteViewSet, basename="quotation")
router.register("quote-revisions", quo.RevisionViewSet, basename="quote-revision")
router.register("quote-presets", quo.QuotePresetViewSet, basename="quote-preset")
router.register("order-confirmations", OrderViewSet, basename="order")
# R02-09：合同文档/版本/明细行（模板签收经 legal-entities/{id}/signoff-contract/）
router.register("contract-documents", ContractDocumentViewSet, basename="contract-document")
router.register("contract-revisions", ContractRevisionViewSet, basename="contract-revision")
router.register("contract-lines", ContractLineViewSet, basename="contract-line")
router.register("performances", perf.PerformanceViewSet, basename="performance")
router.register("performance-items", perf.PerformanceItemViewSet, basename="performance-item")
router.register("case-releases", perf.CaseReleaseViewSet, basename="case-release")
router.register("audit-events", AuditViewSet, basename="audit")


def health(_request):
    from django.db import connection

    with connection.cursor() as c:
        c.execute("SELECT 1")
    return JsonResponse({"status": "ok", "version": settings.APP_VERSION, "mode": settings.MODE, "maintenance": settings.MAINTENANCE_FLAG.exists()})


def spa(request, path=""):
    """生产环境由 Nginx 提供静态文件；此视图用于单机试用时直接托管前端构建产物。"""
    dist = settings.FRONTEND_DIST
    target = (dist / path).resolve() if path else None
    if target and target.is_file() and dist.resolve() in target.parents:
        return FileResponse(open(target, "rb"))
    index = dist / "index.html"
    if not index.exists():
        raise Http404("前端尚未构建：请在 frontend 目录执行 npm run build")
    return FileResponse(open(index, "rb"), content_type="text/html")


api = [
    path("auth/csrf/", acc.CsrfView.as_view()),
    path("auth/login/", acc.LoginView.as_view()),
    path("auth/logout/", acc.LogoutView.as_view()),
    path("auth/me/", acc.MeView.as_view()),
    path("public-info/", acc.PublicInfoView.as_view()),
    path("system/status/", acc.SystemStatusView.as_view()),
    path("public-cases/", perf.PublicCaseListView.as_view()),
    path("case-photos/", perf.CasePhotoView.as_view()),
    path("case-photos/<int:pk>/", perf.CasePhotoDetailView.as_view()),
    path("case-photos/<int:pk>/image/", perf.CasePhotoImageView.as_view()),
    path("auth/password/", acc.ChangePasswordView.as_view()),
    path("permissions/catalog/", acc.PermissionCatalogView.as_view()),
    path("role-policies/", acc.RolePolicyListView.as_view()),
    path("role-policies/<str:role>/", acc.RolePolicyDetailView.as_view()),
    path("role-policies/<str:role>/reset/", acc.RolePolicyDetailView.as_view()),
    path("user-options/", acc.UserOptionsView.as_view()),
    path("dashboard/", DashboardView.as_view()),
    path("template-approvals/", org.TemplateApprovalInboxView.as_view()),
    path("case-preview/", perf.CasePreviewView.as_view()),
    # R02-06：客户业绩六字段导出（preview/pdf/xlsx；权限与授权在视图内复核）
    # R02-08：财务执行明细（受控财务视图/登记/冲销/质保金到期工作台）
    path("orders/<int:pk>/finance/", OrderFinanceView.as_view()),
    path("orders/<int:pk>/payments/", OrderPaymentsView.as_view()),
    path("orders/<int:pk>/invoices/", OrderInvoicesView.as_view()),
    path("orders/<int:pk>/retentions/", OrderRetentionsView.as_view()),
    path("finance/payments/<int:pk>/reverse/", FinanceReverseView.as_view(), {"kind": "payments"}),
    path("finance/invoices/<int:pk>/reverse/", FinanceReverseView.as_view(), {"kind": "invoices"}),
    path("finance/orders/", FinanceOrdersView.as_view()),
    path("finance/retention-due/", FinanceRetentionDueView.as_view()),
    path("performances/customer-export/preview/", perf.CustomerExportView.as_view(), {"kind": "preview"}),
    path("performances/customer-export/pdf/", perf.CustomerExportView.as_view(), {"kind": "pdf"}),
    path("performances/customer-export/xlsx/", perf.CustomerExportView.as_view(), {"kind": "xlsx"}),
    path("quote-lines/history/", quo.PriceHistoryView.as_view()),
    path("attachments/", files.AttachmentListView.as_view()),
    path("attachments/<int:pk>/download/", files.AttachmentDownloadView.as_view()),
    path("attachments/<int:pk>/", files.AttachmentDetailView.as_view()),
    path("import-batches/template/<str:kind>/", imports.TemplateView.as_view()),
    path("import-batches/preview/", imports.PreviewView.as_view()),
    path("import-batches/<int:pk>/commit/", imports.CommitView.as_view()),
    path("", include(router.urls)),
]

def api_not_found(request, path=""):
    return JsonResponse({"code": "not_found", "message": "接口不存在", "field_errors": {}, "request_id": getattr(request, "request_id", "")}, status=404)


urlpatterns = [
    path("api/", include(api)),
    re_path(r"^api/(?P<path>.*)$", api_not_found),
    path("healthz", health),
    re_path(r"^(?!api/)(?P<path>.*)$", spa),
]
