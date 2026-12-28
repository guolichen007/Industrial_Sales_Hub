from django.db import transaction
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.service import audit
from apps.common.errors import BusinessError
from apps.common.pdfkit import canonical_json, read_private, sha256_bytes, store_private
from apps.common.params import decimal_param, int_list, int_param, str_param
from apps.common.renderers import BINARY_RENDERERS
from apps.common.roles import SALES, HasCap, can, role_of
from apps.projects.scope import performances_for, visible_projects
from apps.organizations.models import BusinessOption, LegalEntity, ensure_business_option, normalize_name

from .models import CasePhoto, CaseRelease, Performance, PerformanceItem
from .pdf import render_case_pdf
from .public import public_case


class PerformanceSerializer(serializers.ModelSerializer):
    """内部完整视图（含金额），仅授权角色。"""

    title = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    project_name = serializers.CharField(source="project.name", read_only=True, default="")
    legal_entity_name = serializers.CharField(source="legal_entity.short_name", read_only=True, default="")
    sales_owner_name = serializers.CharField(source="sales_owner.name", read_only=True, default="")
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    source_label = serializers.CharField(source="get_source_display", read_only=True)
    order_ref = serializers.CharField(source="order_confirmation.order_ref", read_only=True, default="")
    contract_signed_on = serializers.SerializerMethodField()
    items_preview = serializers.SerializerMethodField()
    created_by_name = serializers.CharField(source="created_by.name", read_only=True, default="")
    updated_by_name = serializers.CharField(source="updated_by.name", read_only=True, default="")
    confirmed_by_name = serializers.CharField(source="confirmed_by.name", read_only=True, default="")

    class Meta:
        model = Performance
        fields = [
            "id", "project", "project_name", "legal_entity", "legal_entity_name",
            "order_confirmation", "order_ref", "signed_on", "contract_signed_on",
            "source", "source_label", "status", "status_label",
            "title", "year", "region", "industry", "product_summary", "machine_type", "host_maker",
            "owner_org", "investor", "sales_owner", "sales_owner_name", "internal_amount",
            "public_summary", "publishable", "public_name_authorized", "customer_name",
            "public_customer_name_authorized", "public_project_name_authorized", "remark",
            "items_preview",
            "created_by_name", "created_at", "updated_by_name", "updated_at", "confirmed_by_name", "confirmed_at",
        ]
        read_only_fields = ["order_confirmation", "source", "status", "confirmed_at"]

    def get_contract_signed_on(self, obj):
        if obj.order_confirmation_id and obj.order_confirmation.signed_on:
            return obj.order_confirmation.signed_on.isoformat()
        return obj.signed_on.isoformat() if obj.signed_on else None

    def get_items_preview(self, obj):
        out = []
        for it in obj.items.all():
            out.append({
                "id": it.id,
                "supply_type": it.supply_type,
                "name": it.name,
                "model": it.model,
                "qty": str(it.qty.normalize()),
                "unit": it.unit,
                "actual_delivery_date": it.actual_delivery_date.isoformat() if it.actual_delivery_date else None,
            })
        return out

    def validate(self, data):
        if not self.instance:
            req = self.context.get("request")
            raw_items = req.data.get("items") if (req and isinstance(req.data, dict)) else None
            has_items = isinstance(raw_items, list) and len(raw_items) > 0
            title = (data.get("title") or "").strip()
            proj = data.get("project")
            if not title and proj is not None:
                data["title"] = proj.name
                title = proj.name
            if not (title or proj or (data.get("customer_name") or "").strip() or (data.get("product_summary") or "").strip() or has_items):
                raise serializers.ValidationError({"title": "项目名称、客户名称或供货明细请至少填写一项"})
        return data


class PerformanceSafeSerializer(PerformanceSerializer):
    """安全视图（销售、财务）：不含内部金额、内部备注、合同编号（D2/D5；RC3 财务有报价权限也不含业绩金额）。"""

    class Meta(PerformanceSerializer.Meta):
        fields = [f for f in PerformanceSerializer.Meta.fields if f not in ("internal_amount", "remark", "order_ref", "order_confirmation")]


def performance_payload(p, user):
    return (PerformanceSerializer if can(user, "performance.see_amount") else PerformanceSafeSerializer)(p).data


class PerformanceViewSet(viewsets.ModelViewSet):
    permission_classes = [HasCap.of("performance.write", read_cap="performance.read")]
    http_method_names = ["get", "post", "patch", "delete"]

    def destroy(self, request, *a, **kw):
        if not can(request.user, "performance.delete"):
            raise PermissionDenied("当前账号没有删除业绩的权限")
        with transaction.atomic():
            obj = Performance.objects.select_for_update().get(pk=self.get_object().pk)
            pid, label = obj.id, obj.title or obj.customer_name or f"#{obj.id}"
            obj.items.all().delete()
            CasePhoto.objects.filter(performance=obj).delete()
            obj.delete()
            audit(request, "delete", "performance", pid, f"删除业绩 {label}")
        return Response(status=204)

    def get_serializer_class(self):
        return PerformanceSerializer if can(self.request.user, "performance.see_amount") else PerformanceSafeSerializer

    def get_queryset(self):
        return self._filtered(include_status=True)

    def _filtered(self, include_status=True):
        """可见范围 + 列表筛选。include_status=False 用于内部 PDF：导出状态只由 export_status 决定（RC3 收口 D-6）。"""
        qs = performances_for(self.request.user).select_related("project", "legal_entity", "sales_owner", "order_confirmation").prefetch_related("items")
        p = self.request.query_params
        if q := p.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(title__icontains=q) | Q(product_summary__icontains=q) | Q(region__icontains=q) | Q(host_maker__icontains=q) | Q(owner_org__icontains=q) | Q(investor__icontains=q) | Q(customer_name__icontains=q))
        if (y := int_param(p.get("year"), "year")) is not None:
            qs = qs.filter(year=y)
        if (y := int_param(p.get("year_from"), "year_from")) is not None:
            qs = qs.filter(year__gte=y)
        if (y := int_param(p.get("year_to"), "year_to")) is not None:
            qs = qs.filter(year__lte=y)
        for f in ("status", "source", "industry", "machine_type"):
            if f == "status" and not include_status:
                continue
            if v := p.get(f):
                qs = qs.filter(**{f: str_param(v, f, 40)})
        if v := p.get("region"):
            qs = qs.filter(region__icontains=str_param(v, "region", 60))
        if (v := int_param(p.get("sales_owner"), "sales_owner")) is not None:
            qs = qs.filter(sales_owner_id=v)
        if (v := int_param(p.get("project"), "project")) is not None:
            qs = qs.filter(project_id=v)
        if (v := int_param(p.get("legal_entity"), "legal_entity")) is not None:
            qs = qs.filter(legal_entity_id=v)
        st_ids = _parse_id_list(p.getlist("supply_type_ids") if hasattr(p, "getlist") else p.get("supply_type_ids"))
        if st_ids:
            names = list(BusinessOption.objects.filter(pk__in=st_ids, kind="SUPPLY_TYPE").values_list("name", flat=True))
            qs = qs.filter(Q(items__supply_option_id__in=st_ids) | Q(items__supply_type__in=names)).distinct()
        if p.get("publishable") == "1":
            qs = qs.filter(publishable=True, status="CONFIRMED")
        return qs

    @action(detail=False, methods=["get"], url_path="project-prefill")
    def project_prefill(self, request):
        """R03-05：历史业绩录入选择项目后自动带入项目资料（优先 is_primary 参与方；绝不用主机厂/业主冒充实际客户）。"""
        pid = int_param(request.query_params.get("project"), "project", required=True)
        proj = visible_projects(request.user).select_related("sales_owner").prefetch_related("parties__account").filter(pk=pid).first()
        if not proj:
            raise BusinessError("项目不存在或不在可见范围内", code="not_found", http_status=404)
        parties = list(proj.parties.all())
        parties.sort(key=lambda x: (0 if x.is_primary else 1, x.id))
        host_makers = [{"account_id": x.account_id, "name": x.account.name, "is_primary": x.is_primary} for x in parties if x.party_role == "主机厂"]
        owner_orgs = [{"account_id": x.account_id, "name": x.account.name, "is_primary": x.is_primary} for x in parties if x.party_role == "业主"]
        investors = [{"account_id": x.account_id, "name": x.account.name, "is_primary": x.is_primary} for x in parties if x.party_role == "投资方"]
        return Response({
            "project": proj.id,
            "project_code": proj.code,
            "title": proj.name,
            "industry": proj.industry,
            "machine_type": proj.machine_type,
            "region": proj.region,
            "investor": proj.investor or (investors[0]["name"] if investors else ""),
            "host_maker": host_makers[0]["name"] if host_makers else "",
            "owner_org": owner_orgs[0]["name"] if owner_orgs else "",
            "sales_owner": proj.sales_owner_id,
            "sales_owner_name": proj.sales_owner.name if proj.sales_owner_id else "",
            "host_makers": host_makers,
            "owner_orgs": owner_orgs,
            "investors": investors,
        })

    @action(detail=False, methods=["get"])
    def facets(self, request):
        """筛选下拉的候选值（仅来自本人可见范围）。"""
        qs = self.get_queryset()
        out = {}
        for f in ("industry", "machine_type", "region"):
            out[f] = sorted({v for v in qs.values_list(f, flat=True) if v})[:200]
        out["years"] = sorted({v for v in qs.values_list("year", flat=True)}, reverse=True)
        return Response(out)

    EXPORT_STATUS = {"CONFIRMED": "仅已确认", "PENDING": "仅待核实", "REVOKED": "仅已撤销", "ALL": "全部状态（含待核实/已撤销）"}

    @action(detail=False, methods=["get"], url_path="export-pdf", renderer_classes=BINARY_RENDERERS)
    def export_pdf(self, request):
        """RC3-G3 内部销售安全版 PDF：与列表相同的可见范围与筛选（服务端查询决定记录，不接受客户端传入的 ID 列表），
        固定白名单字段（无金额/合同号/内部备注），水印“公司内部资料”；写审计（筛选条件、条数、文件 SHA256）。"""
        from django.utils import timezone as tz

        from apps.common.pdfkit import sha256_bytes

        from .pdf import internal_row, render_internal_performance_pdf

        if not can(request.user, "performance.export"):
            raise PermissionDenied()
        if "ids" in request.query_params or "performance_ids" in request.query_params:
            raise BusinessError("内部业绩 PDF 只按筛选条件导出，不接受指定记录 ID", code="ids_not_allowed", http_status=400)
        # RC3 收口 D-6：导出状态由显式参数 export_status 决定，与列表筛选 status 分开；未提供 → 只导出“已确认”
        export_status = str(request.query_params.get("export_status") or "CONFIRMED").upper()
        if export_status not in self.EXPORT_STATUS:
            raise serializers.ValidationError({"export_status": "只能是 CONFIRMED / PENDING / REVOKED / ALL"})
        qs = self._filtered(include_status=False)  # 列表筛选的 status 不参与 PDF 导出
        if export_status != "ALL":
            qs = qs.filter(status=export_status)
        qs = qs.select_related("sales_owner").order_by("-year", "-id")
        n = qs.count()
        if n > 1000:
            raise BusinessError(f"筛选结果 {n} 条，超过单次导出上限 1000 条，请缩小筛选范围", code="too_many", http_status=400)
        labels = {"q": "关键字", "year": "年份", "year_from": "起始年", "year_to": "截止年", "status": "状态", "source": "来源", "industry": "行业", "machine_type": "主机类型", "region": "地区",
                  "sales_owner": "销售", "project": "项目"}
        filters = {k: str(v)[:40] for k, v in request.query_params.items() if k in labels and v and k != "status"}
        ftext = "；".join([f"导出状态={self.EXPORT_STATUS[export_status]}"] + [f"{labels[k]}={v}" for k, v in filters.items()])
        filters["export_status"] = export_status
        now = tz.localtime().strftime("%Y-%m-%d %H:%M")
        pdf = render_internal_performance_pdf([internal_row(p) for p in qs], ftext, request.user.name, now, scope_title=self.EXPORT_STATUS[export_status])
        digest = sha256_bytes(pdf)
        audit(request, "export_pdf", "performance", "", f"导出内部业绩 PDF {n} 条", {"filters": filters, "rows": n, "pdf_sha256": digest})
        from urllib.parse import quote as urlquote

        resp = HttpResponse(pdf, content_type="application/pdf")
        fname = f"内部业绩-{tz.localdate().isoformat()}.pdf"
        resp["Content-Disposition"] = f"attachment; filename=\"internal-performances.pdf\"; filename*=UTF-8''{urlquote(fname)}"
        resp["X-Content-SHA256"] = digest
        return resp

    @action(detail=False, methods=["get"], renderer_classes=BINARY_RENDERERS)
    def export(self, request):
        """内部 Excel 导出（RC2 + R12.1）：与列表相同的筛选与可见范围；含合同签订日期/所属公司/客户/项目/地区/行业/主机/产品/型号/单位/数量；列按角色裁剪。写审计。"""
        import io

        from openpyxl import Workbook

        if not can(request.user, "performance.export"):
            raise PermissionDenied()
        qs = self.get_queryset().order_by("-year", "-id")[:5000]
        see_amount = can(request.user, "performance.see_amount")
        cols = [
            ("contract_signed_on", "合同签订日期"), ("legal_entity_name", "所属公司"), ("customer_name", "客户名称"),
            ("title", "项目名称"), ("year", "年份"), ("region", "地区"), ("industry", "行业"), ("machine_type", "主机类型"),
            ("item_name", "产品名称"), ("item_model", "产品型号"), ("item_unit", "单位"), ("item_qty", "数量"),
            ("product_summary", "供货产品摘要"), ("status_label", "状态"), ("source_label", "来源"),
            ("host_maker", "主机厂"), ("owner_org", "业主"), ("investor", "投资方"), ("sales_owner_name", "销售负责人"),
            ("publishable", "允许对外展示"),
        ]
        if see_amount:
            cols += [("order_ref", "合同/订单号"), ("internal_amount", "内部金额"), ("remark", "内部备注")]
        wb = Workbook()
        ws = wb.active
        ws.title = "业绩台账"
        ws.append([c[1] for c in cols])
        ser = PerformanceSerializer if see_amount else PerformanceSafeSerializer
        n = 0
        for row in ser(qs, many=True).data:
            items = row.get("items_preview") or [None]
            for it in items:
                vals = []
                for k, _ in cols:
                    if k == "item_name":
                        v = (it.get("name") or it.get("supply_type") or "") if it else ""
                    elif k == "item_model":
                        v = (it.get("model") or "") if it else ""
                    elif k == "item_unit":
                        v = (it.get("unit") or "") if it else ""
                    elif k == "item_qty":
                        v = (it.get("qty") or "") if it else ""
                    else:
                        v = row.get(k)
                    if k == "internal_amount" and v not in (None, ""):
                        from decimal import Decimal

                        v = Decimal(v)
                    elif k == "publishable":
                        v = "是" if v else "否"
                    elif isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
                        v = "'" + v  # 防 CSV/公式注入
                    vals.append(v)
                ws.append(vals)
            n += 1
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        audit(request, "export", "performance", "", f"导出业绩 Excel {n} 条（{'含' if see_amount else '不含'}金额列）", {"filters": {k: v for k, v in request.query_params.items()}, "rows": n})
        from urllib.parse import quote as urlquote

        resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        fname = f"业绩台账-{timezone.localdate().isoformat()}.xlsx"
        resp["Content-Disposition"] = f"attachment; filename=\"performances.xlsx\"; filename*=UTF-8''{urlquote(fname)}"
        return resp

    def _guard_fields(self, s):
        """RC3-G0 字段级授权：无金额权限者不得写入金额/内部备注；无公开审批权者不得修改对外展示与名称授权。"""
        u = self.request.user
        if not can(u, "performance.see_amount"):
            for f in ("internal_amount", "remark"):
                if f in self.request.data:
                    raise PermissionDenied(f"当前角色不能写入“{f}”（金额/内部备注仅负责人与商务）")
        if not can(u, "performance.publish"):
            for f in ("publishable", "public_name_authorized", "public_customer_name_authorized", "public_project_name_authorized"):
                if f in self.request.data:
                    raise PermissionDenied("对外展示与名称公开授权属于公开审批，由负责人/商务设置")

    def _validate_nested_items(self, raw_items):
        if raw_items is None:
            return []
        if not isinstance(raw_items, list) or len(raw_items) > 200:
            raise BusinessError("交付明细必须是列表（最多 200 行）", code="bad_items", http_status=400)
        out = []
        for i, raw in enumerate(raw_items):
            if not isinstance(raw, dict):
                raise BusinessError(f"第 {i + 1} 条明细格式错误", code="bad_items", http_status=400)
            qty = decimal_param(raw.get("qty"), "qty", 14, 3, required=True)
            if qty <= 0:
                raise BusinessError(f"第 {i + 1} 条明细数量必须大于 0", code="bad_items", http_status=400)
            unit = str_param(raw.get("unit"), "unit", 10) or "台"
            delivery_date = None
            raw_date = raw.get("actual_delivery_date")
            if raw_date not in (None, ""):
                try:
                    delivery_date = _parse_date(raw_date)
                except ValueError:
                    raise BusinessError(f"第 {i + 1} 条明细交付日期格式应为 YYYY-MM-DD", code="bad_date", http_status=400)
            so = None
            supply_type = (raw.get("supply_type") or "").strip()[:60]
            if raw.get("supply_option") not in (None, ""):
                so = BusinessOption.objects.filter(pk=int_param(raw.get("supply_option"), "supply_option"), kind="SUPPLY_TYPE").first()
                if not so:
                    raise BusinessError(f"第 {i + 1} 条明细的产品类型不存在", code="bad_supply_option", http_status=400)
                if not supply_type:
                    supply_type = so.name
            elif supply_type:
                so = BusinessOption.objects.filter(kind="SUPPLY_TYPE", normalized_name=normalize_name(supply_type), active=True).first()
            name = (raw.get("name") or "").strip()[:120]
            model = (raw.get("model") or "").strip()[:80]
            spec = (raw.get("spec") or "").strip()[:200]
            if not (supply_type or name or model):
                raise BusinessError(f"第 {i + 1} 条明细至少填写产品类型、名称或型号之一", code="bad_items", http_status=400)
            out.append({
                "supply_option": so,
                "supply_type": supply_type,
                "name": name or supply_type,
                "model": model,
                "spec": spec,
                "qty": qty,
                "unit": unit,
                "actual_delivery_date": delivery_date,
                "batch_note": (raw.get("batch_note") or "").strip()[:200],
            })
        return out

    def perform_create(self, s):
        self._guard_fields(s)
        raw_items = self.request.data.get("items") if isinstance(self.request.data, dict) else None
        items = self._validate_nested_items(raw_items)
        # 手工补录：独立来源 + 待核实，父记录与明细在同一事务中原子创建
        with transaction.atomic():
            o = s.save(source="MANUAL", status="PENDING", created_by=self.request.user, updated_by=self.request.user)
            created_items = []
            for it in items:
                created_items.append(PerformanceItem.objects.create(performance=o, created_by=self.request.user, **it))
                ensure_business_option("UNIT", it.get("unit") or "")
            if created_items and not (o.product_summary or "").strip():
                parts = [f"{(x.supply_type or x.name or x.model)} {x.qty.normalize()}{x.unit}" for x in created_items]
                o.product_summary = "、".join(parts)[:200]
                o.save(update_fields=["product_summary"])
            ensure_business_option("INDUSTRY", o.industry)
            ensure_business_option("MACHINE_TYPE", o.machine_type)
            ensure_business_option("REGION", o.region)
        audit(self.request, "create", "performance", o.id, f"手工补录业绩 {o.title or o.customer_name or o.id}（待核实，明细 {len(items)} 行）")

    def perform_update(self, s):
        self._guard_fields(s)
        inst = Performance.objects.select_for_update().get(pk=s.instance.pk)
        if inst.status == "REVOKED":
            raise BusinessError("已撤销业绩不可修改", code="revoked")
        if inst.source == "ORDER" and "internal_amount" in s.validated_data and s.validated_data["internal_amount"] != inst.internal_amount:
            raise BusinessError("订单生成的业绩金额以合同/订单为准，不能在业绩台账单独修改。", code="order_amount_locked")
        s.instance = inst
        before = {k: getattr(inst, k) for k in s.validated_data}
        o = s.save(updated_by=self.request.user)
        ensure_business_option("INDUSTRY", o.industry)
        ensure_business_option("MACHINE_TYPE", o.machine_type)
        ensure_business_option("REGION", o.region)
        changed = sorted(k for k in before if before[k] != getattr(o, k))
        audit(self.request, "update", "performance", o.id, f"修改业绩 {o.title or o.customer_name or o.id}：{'、'.join(changed) or '无变化'}", {"fields": changed})

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        if not can(request.user, "performance.approve"):
            raise PermissionDenied("仅部门负责人可确认业绩")
        self.get_object()
        o = Performance.objects.select_for_update().get(pk=pk)
        if o.status != "PENDING":
            return Response(self.get_serializer(o).data)
        o.status, o.confirmed_by, o.confirmed_at = "CONFIRMED", request.user, timezone.now()
        o.save()
        audit(request, "approve", "performance", o.id, f"确认业绩 {o.title}")
        return Response(self.get_serializer(o).data)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        if not can(request.user, "performance.approve"):
            raise PermissionDenied("仅部门负责人可撤销业绩")
        self.get_object()
        o = Performance.objects.select_for_update().get(pk=pk)
        reason = str_param(request.data.get("reason"), "reason", 200)
        if not reason:
            raise BusinessError("请填写撤销原因", code="reason_required", http_status=400)
        if o.source == "ORDER" and o.order_confirmation and o.order_confirmation.status == "CONFIRMED":
            raise BusinessError("该业绩来自合同/订单确认，请在“合同/订单确认”中撤销，以保持订单与业绩一致。", code="revoke_via_order")
        if o.status == "REVOKED":
            return Response(self.get_serializer(o).data)
        o.status = "REVOKED"
        o.remark = (o.remark + f"\n[撤销 {timezone.localdate()}] {reason}").strip()
        o.save()
        audit(request, "revoke", "performance", o.id, f"撤销业绩：{reason}")
        return Response(self.get_serializer(o).data)

    @action(detail=False, methods=["get"])
    def stats(self, request):
        qs = self.get_queryset().filter(status="CONFIRMED")
        by_year = {}
        for p in qs:
            by_year.setdefault(p.year, {"count": 0})
            by_year[p.year]["count"] += 1
        data = {"confirmed": qs.count(), "pending": self.get_queryset().filter(status="PENDING").count(), "by_year": dict(sorted(by_year.items()))}
        if can(request.user, "performance.see_amount"):
            data["amount_total"] = str(qs.aggregate(s=Sum("internal_amount"))["s"] or 0)
            for y, v in data["by_year"].items():
                v["amount"] = str(qs.filter(year=y).aggregate(s=Sum("internal_amount"))["s"] or 0)
        return Response(data)


class CaseReleaseSerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source="created_by.name", read_only=True, default="")

    class Meta:
        model = CaseRelease
        fields = ["id", "title", "subtitle", "legal_entity", "performance_ids", "public_snapshot", "snapshot_sha256", "pdf_sha256", "created_by_name", "created_at", "withdrawn", "withdrawn_reason", "withdrawn_at"]
        read_only_fields = ["public_snapshot", "snapshot_sha256", "pdf_sha256"]


def build_case_snapshot(perfs, title, subtitle, entity):
    return {"schema": 1, "title": title, "subtitle": subtitle, "issuer": entity.name if entity else "", "cases": [public_case(p) for p in perfs]}


def _publishable(ids):
    perfs = {p.id: p for p in Performance.objects.filter(pk__in=ids)}
    bad = [i for i in ids if i not in perfs or perfs[i].status != "CONFIRMED" or not perfs[i].publishable]
    if bad:
        raise BusinessError(f"以下业绩未确认或未标记“允许对外展示”，不能发布：{bad}", code="not_publishable", http_status=400)
    return [perfs[i] for i in ids]


class CasePreviewView(APIView):
    """案例预览：只返回白名单字段；仅“已确认 + 允许对外展示”的业绩（共享资料）。"""

    permission_classes = [HasCap.of("case.generate", read_cap="case.read")]

    def post(self, request):
        ids = int_list(request.data.get("performance_ids") or [], "performance_ids")[:200]
        perfs = {p.id: p for p in Performance.objects.filter(pk__in=ids, status="CONFIRMED", publishable=True)}
        return Response({"cases": [public_case(perfs[i]) for i in ids if i in perfs]})


class PublicCaseListView(APIView):
    """可公开案例候选（白名单字段）：销售也可浏览与检索，不暴露内部业绩字段。"""

    permission_classes = [HasCap.of("case.generate", read_cap="case.read")]

    def get(self, request):
        qs = Performance.objects.filter(status="CONFIRMED", publishable=True).order_by("-year", "-id")
        if q := request.query_params.get("q"):
            q = str_param(q, "q", 100)
            qs = qs.filter(Q(title__icontains=q) | Q(product_summary__icontains=q) | Q(region__icontains=q) | Q(industry__icontains=q) | Q(machine_type__icontains=q))
        if (y := int_param(request.query_params.get("year"), "year")) is not None:
            qs = qs.filter(year=y)
        for f in ("industry", "machine_type", "region"):
            if v := request.query_params.get(f):
                qs = qs.filter(**{f: str_param(v, f, 60)})
        if v := request.query_params.get("product"):
            qs = qs.filter(product_summary__icontains=str_param(v, "product", 60))
        if request.query_params.get("facets") == "1":
            # 常用筛选的候选值：只来自“已确认 + 可公开”的业绩（白名单字段）
            base = Performance.objects.filter(status="CONFIRMED", publishable=True)
            return Response({f: sorted({x for x in base.values_list(f, flat=True) if x})[:200] for f in ("industry", "machine_type", "region")}
                            | {"years": sorted({x for x in base.values_list("year", flat=True)}, reverse=True)})
        return Response([{"id": p.id, **public_case(p)} for p in qs[:500]])


class CaseReleaseViewSet(viewsets.ModelViewSet):
    serializer_class = CaseReleaseSerializer
    permission_classes = [HasCap.of("case.generate", read_cap="case.read")]
    http_method_names = ["get", "post", "delete"]

    def destroy(self, request, *a, **kw):
        if not can(request.user, "case.delete"):
            raise PermissionDenied("当前账号没有删除案例册的权限")
        obj = self.get_object()
        cid, title = obj.id, obj.title
        obj.delete()
        audit(request, "delete", "case_release", cid, f"删除案例册《{title}》")
        return Response(status=204)

    def get_queryset(self):
        qs = CaseRelease.objects.select_related("created_by")
        if not can(self.request.user, "case.withdraw"):
            qs = qs.filter(withdrawn=False)
        return qs

    def create(self, request, *a, **kw):
        ids = int_list(request.data.get("performance_ids") or [], "performance_ids")
        if not ids:
            raise BusinessError("请至少选择一条业绩", code="empty_case", http_status=400)
        if len(ids) > 200:
            raise BusinessError("单册最多 200 条案例", code="too_many", http_status=400)
        perfs = _publishable(ids)
        title = str_param(request.data.get("title"), "title", 120) or "项目业绩案例"
        subtitle = str_param(request.data.get("subtitle"), "subtitle", 200)
        eid = int_param(request.data.get("legal_entity"), "legal_entity")
        entity = LegalEntity.objects.filter(pk=eid).first() if eid else None
        if eid and not entity:
            raise BusinessError("署名公司不存在", code="not_found", http_status=400)
        snap = build_case_snapshot(perfs, title, subtitle, entity)
        pdf = render_case_pdf(snap)
        cr = CaseRelease.objects.create(title=title, subtitle=subtitle, legal_entity=entity, performance_ids=ids, public_snapshot=snap,
                                        snapshot_sha256=sha256_bytes(canonical_json(snap)), pdf_storage_key=store_private("cases", pdf), pdf_sha256=sha256_bytes(pdf), created_by=request.user)
        audit(request, "publish", "case_release", cr.id, f"生成案例册《{title}》（{len(ids)} 条）", {"pdf_sha256": cr.pdf_sha256})
        return Response(CaseReleaseSerializer(cr).data, status=201)

    @action(detail=True, methods=["post"])
    def withdraw(self, request, pk=None):
        """撤回案例册：之后不可再下载；已经发出的文件无法追回（前端明示）。"""
        if not can(request.user, "case.withdraw"):
            raise PermissionDenied("仅部门负责人可撤回案例册")
        self.get_object()
        cr = CaseRelease.objects.select_for_update().get(pk=pk)
        reason = str_param(request.data.get("reason"), "reason", 200, required=True)
        cr.withdrawn, cr.withdrawn_reason, cr.withdrawn_at = True, reason, timezone.now()
        cr.save(update_fields=["withdrawn", "withdrawn_reason", "withdrawn_at"])
        audit(request, "withdraw", "case_release", cr.id, f"撤回案例册：{reason}")
        return Response(CaseReleaseSerializer(cr).data)

    @action(detail=True, methods=["get"], renderer_classes=BINARY_RENDERERS)
    def pdf(self, request, pk=None):
        cr = self.get_object()
        if cr.withdrawn:
            raise BusinessError("该案例册已撤回，不能再下载。", code="withdrawn", http_status=410)
        data = read_private(cr.pdf_storage_key)
        if sha256_bytes(data) != cr.pdf_sha256:
            raise BusinessError("文件校验失败", code="pdf_integrity", http_status=500)
        audit(request, "download_pdf", "case_release", cr.id, f"下载案例册 {cr.title}")
        from urllib.parse import quote as urlquote

        resp = HttpResponse(data, content_type="application/pdf")
        fname = f"案例册-{cr.id}.pdf"
        disp = "inline" if request.query_params.get("inline") == "1" else "attachment"
        resp["Content-Disposition"] = f"{disp}; filename=\"case-{cr.id}.pdf\"; filename*=UTF-8''{urlquote(fname)}"
        return resp


class CasePhotoView(APIView):
    """业绩照片：GET 列表（内部，performance.write）/ POST 上传（performance.write）/ PATCH 授权（仅 LEADER）/ DELETE。"""

    def get(self, request):
        if not can(request.user, "performance.write"):
            raise PermissionDenied()
        pid = int_param(request.query_params.get("performance"), "performance", required=True)
        return Response([_photo_row(x) for x in CasePhoto.objects.filter(performance_id=pid).select_related("authorized_by")])

    def post(self, request):
        import io

        from PIL import Image, ImageOps

        if not can(request.user, "performance.write"):
            raise PermissionDenied()
        perf = Performance.objects.filter(pk=int_param(request.data.get("performance"), "performance", required=True)).first()
        f = request.FILES.get("file")
        if not perf or not f or f.size > 10 * 1024 * 1024:
            raise BusinessError("请选择不超过 10 MB 的 JPG/PNG 照片", code="bad_photo", http_status=400)
        if perf.photos.count() >= 12:
            raise BusinessError("每条业绩最多 12 张照片", code="too_many", http_status=400)
        try:
            im = Image.open(f)
            if im.format not in ("JPEG", "PNG"):
                raise ValueError(im.format)
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1600, 1600))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=85)  # 重新编码：不写入任何 EXIF/GPS
            data = out.getvalue()
        except Exception:  # noqa: BLE001
            raise BusinessError("图片无法识别，请使用 JPG 或 PNG", code="bad_photo", http_status=400)
        ph = CasePhoto.objects.create(performance=perf, caption=str_param(request.data.get("caption"), "caption", 100) or "", storage_key=store_private("case-photos", data, ".jpg"),
                                      sha256=sha256_bytes(data), width=im.width, height=im.height, uploaded_by=request.user)
        audit(request, "upload", "case_photo", ph.id, f"上传业绩照片（{perf.title}）")
        return Response(_photo_row(ph), status=201)


class CasePhotoDetailView(APIView):
    def patch(self, request, pk):
        ph = CasePhoto.objects.filter(pk=pk).first()
        if not ph:
            raise PermissionDenied()
        if "authorized" in request.data:
            if not can(request.user, "case.withdraw"):  # 部门负责人
                raise PermissionDenied("只有部门负责人可以确认照片已获公开授权")
            auth = request.data.get("authorized") in (True, "true", "1", 1)
            if auth:
                note = str_param(request.data.get("authorization_note"), "authorization_note", 200, required=True)
                ph.authorized, ph.authorized_by, ph.authorized_at, ph.authorization_note = True, request.user, timezone.now(), note
            else:
                ph.authorized, ph.authorized_by, ph.authorized_at = False, None, None
        elif not can(request.user, "performance.write"):
            raise PermissionDenied()
        if "caption" in request.data:
            ph.caption = str_param(request.data.get("caption"), "caption", 100) or ""
        ph.save()
        audit(request, "authorize" if "authorized" in request.data else "update", "case_photo", ph.id, f"照片公开授权={'是' if ph.authorized else '否'}")
        return Response(_photo_row(ph))

    def delete(self, request, pk):
        ph = CasePhoto.objects.filter(pk=pk).first()
        if not ph or not can(request.user, "performance.write"):
            raise PermissionDenied()
        audit(request, "delete", "case_photo", ph.id, "删除业绩照片")
        ph.delete()
        return Response(status=204)


class CasePhotoImageView(APIView):
    """图片内容：内部（performance.write）可看全部；case.read 角色只能看“已授权 + 已确认 + 可公开”业绩的照片。"""

    renderer_classes = BINARY_RENDERERS

    def get(self, request, pk):
        ph = CasePhoto.objects.select_related("performance").filter(pk=pk).first()
        ok = ph and (can(request.user, "performance.write") or (can(request.user, "case.read") and ph.authorized and ph.performance.status == "CONFIRMED" and ph.performance.publishable))
        if not ok:
            raise PermissionDenied("无权查看该照片")
        data = read_private(ph.storage_key)
        if sha256_bytes(data) != ph.sha256:
            raise BusinessError("文件校验失败", code="integrity", http_status=500)
        return HttpResponse(data, content_type="image/jpeg")


def _photo_row(ph):
    return {"id": ph.id, "performance": ph.performance_id, "caption": ph.caption, "width": ph.width, "height": ph.height, "authorized": ph.authorized,
            "authorized_by_name": ph.authorized_by.name if ph.authorized_by else "", "authorized_at": ph.authorized_at, "authorization_note": ph.authorization_note, "uploaded_at": ph.uploaded_at}


# ============================================================ R02-06/07 交付明细 + 客户业绩六字段导出
class PerformanceItemSerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source="created_by.name", read_only=True, default="")

    class Meta:
        model = PerformanceItem
        fields = ["id", "performance", "source_order_line", "supply_option", "supply_type", "name", "model", "spec", "qty", "unit",
                  "actual_delivery_date", "batch_note", "adjust_reason", "created_by_name", "created_at", "updated_at"]
        read_only_fields = ["performance", "source_order_line", "created_at", "updated_at"]

    def validate(self, data):
        if data.get("qty") is not None and data["qty"] <= 0:
            raise serializers.ValidationError({"qty": "实际交付数量必须大于 0"})
        return data


def _scoped_performance(user, pid):
    perf = performances_for(user).filter(pk=pid).first()
    if not perf:
        raise PermissionDenied("业绩不存在或超出可见范围")
    return perf


def _item_editable_for_perf(perf) -> bool:
    """R03-05：CONFIRMED 业绩以及 MANUAL/IMPORT 来源的 PENDING 业绩允许录入/修改明细。"""
    return perf.status == "CONFIRMED" or (perf.status == "PENDING" and perf.source in ("MANUAL", "IMPORT"))


class PerformanceItemViewSet(viewsets.ModelViewSet):
    """实际交付明细：履约完成时补真实日期/数量；同源供货行多批合计不超过确认供货量（合法调整需受控理由）。"""
    permission_classes = [HasCap.of("performance.write", read_cap="performance.read")]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        return PerformanceItem.objects.select_related("performance", "performance__project", "source_order_line", "supply_option").filter(performance__in=performances_for(self.request.user))

    def list(self, request):
        if (pid := int_param(request.query_params.get("performance"), "performance")) is not None:
            return Response(PerformanceItemSerializer(self.get_queryset().filter(performance_id=pid), many=True).data)
        return Response(PerformanceItemSerializer(self.get_queryset(), many=True).data)

    def _check_qty_rule(self, item, adjust_reason):
        """多批合计不能超过确认供货量；LEADER/ASSISTANT 可凭受控理由调整。"""
        if not item.source_order_line_id:
            return
        from django.db.models import Sum

        others = PerformanceItem.objects.filter(source_order_line_id=item.source_order_line_id).exclude(pk=item.pk).aggregate(s=Sum("qty"))["s"] or 0
        limit = item.source_order_line.qty
        if others + item.qty > limit:
            if not adjust_reason and not (item.adjust_reason or "").strip():
                raise BusinessError(f"该供货行已交付 {others} {item.source_order_line.unit}，本次交付后合计超过确认供货量 {limit}。", code="qty_exceeded", http_status=409)
            if not can(self.request.user, "performance.see_amount"):
                raise PermissionDenied("超确认供货量的调整需由负责人/商务凭受控理由完成")
            item.adjust_reason = adjust_reason or item.adjust_reason

    def create(self, request, *a, **kw):
        perf = _scoped_performance(request.user, int_param(request.data.get("performance"), "performance", required=True))
        if not _item_editable_for_perf(perf):
            raise BusinessError("仅已确认业绩或手工/导入待核实业绩可登记交付明细", code="not_confirmed", http_status=409)
        if request.data.get("source_order_line"):
            source = OrderSupplyLineProxy(request.data["source_order_line"], perf)
        else:
            source = None
        s = PerformanceItemSerializer(data={k: v for k, v in request.data.items() if k in ("supply_option", "supply_type", "name", "model", "spec", "qty", "unit", "actual_delivery_date", "batch_note", "adjust_reason")})
        s.is_valid(raise_exception=True)
        so = s.validated_data.get("supply_option")
        supply_type = (s.validated_data.get("supply_type") or "").strip()
        if so and not supply_type:
            supply_type = so.name
        elif supply_type and not so:
            so = BusinessOption.objects.filter(kind="SUPPLY_TYPE", normalized_name=normalize_name(supply_type), active=True).first()
        item = PerformanceItem(
            performance=perf, source_order_line=source.source if source else None,
            supply_option=so, supply_type=supply_type,
            name=s.validated_data.get("name") or "", model=s.validated_data.get("model") or "", spec=s.validated_data.get("spec") or "",
            qty=s.validated_data.get("qty"), unit=s.validated_data.get("unit") or "台",
            actual_delivery_date=s.validated_data.get("actual_delivery_date"),
            batch_note=s.validated_data.get("batch_note") or "", adjust_reason=s.validated_data.get("adjust_reason") or "",
            created_by=request.user,
        )
        self._check_qty_rule(item, s.validated_data.get("adjust_reason") or "")
        item.save()
        ensure_business_option("UNIT", item.unit)
        audit(request, "create", "performance_item", item.id, f"登记交付明细（{perf.title or perf.customer_name or perf.id}）{item.qty} {item.unit}")
        return Response(PerformanceItemSerializer(item).data, status=201)

    def partial_update(self, request, pk=None):
        item = PerformanceItem.objects.select_for_update().select_related("performance").get(pk=pk)
        if not performances_for(request.user).filter(pk=item.performance_id).exists():
            raise PermissionDenied()
        if not _item_editable_for_perf(item.performance):
            raise BusinessError("仅已确认业绩或手工/导入待核实业绩的交付明细可修改", code="not_confirmed", http_status=409)

        if "qty" in request.data:
            item.qty = decimal_param(request.data.get("qty"), "qty", 14, 3, required=True)
        if "actual_delivery_date" in request.data:
            v = request.data.get("actual_delivery_date")
            try:
                item.actual_delivery_date = v and _parse_date(v)
            except ValueError:
                raise BusinessError("交付日期格式应为 YYYY-MM-DD", code="bad_date", http_status=400)
        if "supply_option" in request.data:
            sid = int_param(request.data.get("supply_option"), "supply_option")
            if sid is not None:
                so = BusinessOption.objects.filter(pk=sid, kind="SUPPLY_TYPE").first()
                if not so:
                    raise BusinessError("产品类型不存在", code="bad_supply_option", http_status=400)
                item.supply_option = so
                if "supply_type" not in request.data:
                    item.supply_type = so.name
            else:
                item.supply_option = None
        for k, maxlen in (("supply_type", 60), ("name", 120), ("model", 80), ("spec", 200), ("unit", 10), ("batch_note", 200)):
            if k in request.data:
                setattr(item, k, str_param(request.data.get(k), k, maxlen) or "")
        if "adjust_reason" in request.data:
            if not can(request.user, "performance.see_amount"):
                raise PermissionDenied("数量调整理由仅负责人/商务可填写")
            item.adjust_reason = str_param(request.data.get("adjust_reason"), "adjust_reason", 300) or ""
        if item.qty <= 0:
            raise BusinessError("实际交付数量必须大于 0", code="bad_qty", http_status=400)
        if item.actual_delivery_date:
            self._check_qty_rule(item, item.adjust_reason)
        item.save()
        ensure_business_option("UNIT", item.unit)
        audit(request, "update", "performance_item", item.id, f"修改交付明细 {item.performance.title or item.performance.customer_name or item.performance_id}")
        return Response(PerformanceItemSerializer(item).data)

    def destroy(self, request, pk=None):
        if not can(request.user, "performance.see_amount"):
            raise PermissionDenied("删除交付明细仅负责人/商务可执行")
        item = self.get_object()
        item.delete()
        audit(request, "delete", "performance_item", pk, f"删除交付明细（{item.performance.title}）")
        return Response(status=204)


def _parse_date(v):
    from datetime import date

    return date.fromisoformat(str(v))


class OrderSupplyLineProxy:
    """创建交付行时校验来源供货行属于同一业绩的订单。"""

    def __init__(self, line_id, perf):
        from apps.contracts.models import OrderSupplyLine

        ln = OrderSupplyLine.objects.filter(pk=line_id, order_id=perf.order_confirmation_id).first()
        if not ln:
            raise BusinessError("来源供货行不存在或不属于该业绩的订单", code="bad_source_line", http_status=400)
        self.source = ln


def _parse_id_list(raw):
    if not raw:
        return []
    out = []
    seq = raw if isinstance(raw, (list, tuple)) else [raw]
    for item in seq:
        if isinstance(item, int):
            out.append(item)
            continue
        for part in str(item or "").split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
    return list(dict.fromkeys(out))


def apply_supply_type_filter(items_qs, supply_type_ids):
    """多选产品类型 OR 筛选，同时兼容只有历史 supply_type 字符串、无 supply_option 外键的明细。"""
    names = list(BusinessOption.objects.filter(pk__in=supply_type_ids, kind="SUPPLY_TYPE").values_list("name", flat=True))
    cond = Q(supply_option_id__in=supply_type_ids)
    if names:
        cond |= Q(supply_type__in=names)
    return items_qs.filter(cond)


def _resolve_export_columns(body):
    from .pdf import CUSTOMER_EXPORT_ALLOWED, CUSTOMER_EXPORT_DEFAULT_COLS

    if "columns" not in body or body["columns"] is None:
        return list(CUSTOMER_EXPORT_DEFAULT_COLS)
    cols = body["columns"]
    if not isinstance(cols, list) or not cols:
        raise BusinessError("请至少勾选一个输出字段", code="empty_columns", http_status=400)
    out = []
    for c in cols:
        if not isinstance(c, str) or c not in CUSTOMER_EXPORT_ALLOWED:
            raise BusinessError(f"不允许的输出字段：{c}（仅支持白名单对外字段）", code="bad_columns", http_status=400)
        if c not in out:
            out.append(c)
    return out


def _export_rows(request, body):
    """R03-06：先筛选实际交付明细 PerformanceItem，再生成导出行（所有条件作用于同一条交付明细）。
    权限与资格：范围内、已确认、双名称授权、实际交付日期齐备。"""
    ids = None
    if body.get("performance_ids") is not None:
        ids = int_list(body.get("performance_ids") or [], "performance_ids")[:500]
        if not ids:
            raise BusinessError("请至少选择一条业绩", code="empty_selection", http_status=400)
    base_perfs = performances_for(request.user).filter(
        status="CONFIRMED",
        public_customer_name_authorized=True,
        public_project_name_authorized=True,
    )
    if ids:
        base_perfs = base_perfs.filter(pk__in=ids)
        if base_perfs.count() != len(set(ids)):
            raise BusinessError("所选业绩包含越权或未授权记录，请刷新后重选", code="unauthorized_row", http_status=403)

    items = PerformanceItem.objects.select_related("performance", "performance__project", "performance__legal_entity").filter(
        performance__in=base_perfs,
        actual_delivery_date__isnull=False,
    )
    p = body
    # company 仅作数据筛选条件，不与 PDF 署名公司 legal_entity 权限混用
    if (cid := int_param(p.get("company"), "company")) is not None:
        items = items.filter(performance__legal_entity_id=cid)
    if v := p.get("customer"):
        items = items.filter(performance__customer_name__icontains=str_param(v, "customer", 150))
    if (v := int_param(p.get("project"), "project")) is not None:
        items = items.filter(performance__project_id=v)
    if v := p.get("machine_type"):
        items = items.filter(performance__machine_type__icontains=str_param(v, "machine_type", 60))
    st_ids = _parse_id_list(p.get("supply_type_ids"))
    if st_ids:
        items = apply_supply_type_filter(items, st_ids)
    elif v := p.get("supply_type"):
        items = items.filter(supply_type__icontains=str_param(v, "supply_type", 60))
    if v := p.get("date_from"):
        try:
            items = items.filter(actual_delivery_date__gte=_parse_date(v))
        except ValueError:
            raise BusinessError("date_from 格式应为 YYYY-MM-DD", code="bad_date", http_status=400)
    if v := p.get("date_to"):
        try:
            items = items.filter(actual_delivery_date__lte=_parse_date(v))
        except ValueError:
            raise BusinessError("date_to 格式应为 YYYY-MM-DD", code="bad_date", http_status=400)

    items = items.order_by("-actual_delivery_date", "-performance__year", "-id")
    total_cnt = items.count()
    if total_cnt > 2000:
        raise BusinessError(f"导出行数 {total_cnt} 超过单次上限 2000，请缩小筛选范围", code="too_many", http_status=400)

    rows = []
    for it in items:
        perf = it.performance
        rows.append({
            "customer_name": perf.customer_name or "待补齐",
            "project_name": perf.project.name if perf.project_id else (perf.title or "待补齐"),
            "machine_type": perf.machine_type or "—",
            "supply_type": it.supply_type or it.name or "—",
            "qty": str(it.qty.normalize()),
            "unit": it.unit,
            "delivery_date": it.actual_delivery_date.isoformat(),
        })
    excluded = {"incomplete": base_perfs.filter(items__actual_delivery_date__isnull=True).distinct().count(), "unauthorized": 0}
    return rows, excluded


class CustomerExportView(APIView):
    """客户业绩表导出（PDF/Excel，白名单动态列 + 自动序号，无金额/报价号/合同号/联系人等内部信息）。"""
    permission_classes = [HasCap.of("performance.customer_export")]
    renderer_classes = BINARY_RENDERERS

    def post(self, request, kind):
        from apps.common.pdfkit import sha256_bytes

        body = request.data if isinstance(request.data, dict) else {}
        columns = _resolve_export_columns(body)
        rows, excluded = _export_rows(request, body)
        if kind != "preview" and not rows:
            raise BusinessError("没有可导出的合格行（记录需：已确认 + 客户/项目名称授权 + 实际交付日期齐备）", code="empty_export", http_status=400)
        entity_name = ""
        if (eid := int_param(body.get("legal_entity"), "legal_entity")) is not None:
            if not can(request.user, "performance.see_amount"):
                raise PermissionDenied("署名公司仅负责人/商务可选")
            e = LegalEntity.objects.filter(pk=eid).first()
            if not e:
                raise BusinessError("署名公司不存在", code="not_found", http_status=400)
            entity_name = e.short_name
        now = timezone.localtime().strftime("%Y-%m-%d %H:%M")
        scope_note = f"共 {len(rows)} 行；未授权或待补齐记录不包含在内。"
        if kind == "preview":
            preview_rows = []
            for idx, r in enumerate(rows[:50], 1):
                item = {"seq": idx}
                for c in columns:
                    if c == "qty":
                        item["qty"] = r["qty"]
                        item["unit"] = r["unit"]
                    else:
                        item[c] = r[c]
                preview_rows.append(item)
            return Response({"rows": preview_rows, "columns": columns, "total": len(rows), "excluded": excluded, "scope_note": scope_note})
        if kind == "pdf":
            from .pdf import render_customer_performance_pdf

            data = render_customer_performance_pdf(rows, entity_name, now, scope_note, columns=columns)
            digest = sha256_bytes(data)
            audit(request, "customer_export_pdf", "performance", "", f"导出客户业绩表 PDF {len(rows)} 行", {"rows": len(rows), "columns": columns, "pdf_sha256": digest})
            from urllib.parse import quote as urlquote

            resp = HttpResponse(data, content_type="application/pdf")
            fname = f"客户业绩表-{timezone.localdate().isoformat()}.pdf"
            resp["Content-Disposition"] = f"attachment; filename=\"customer-performances.pdf\"; filename*=UTF-8''{urlquote(fname)}"
            resp["X-Content-SHA256"] = digest
            return resp
        if kind == "xlsx":
            import io
            from datetime import date as _date

            from openpyxl import Workbook

            from .pdf import CUSTOMER_EXPORT_ALLOWED, _safe_cell

            wb = Workbook()
            ws = wb.active
            ws.title = "客户业绩表"
            ws.append(["序号"] + [CUSTOMER_EXPORT_ALLOWED[c][0] for c in columns])
            for idx, r in enumerate(rows, 1):
                vals = [idx]
                for c in columns:
                    if c == "qty":
                        vals.append(_safe_cell(f"{r['qty']} {r['unit']}"))
                    elif c == "delivery_date":
                        vals.append(_date.fromisoformat(r["delivery_date"]))
                    else:
                        vals.append(_safe_cell(r[c]))
                ws.append(vals)
            ws.freeze_panes = "A2"
            from copy import copy as _copy

            for cell in ws[1]:
                f = _copy(cell.font)
                f.bold = True
                cell.font = f
            buf = io.BytesIO()
            wb.save(buf)
            digest = sha256_bytes(buf.getvalue())
            audit(request, "customer_export_xlsx", "performance", "", f"导出客户业绩表 Excel {len(rows)} 行", {"rows": len(rows), "columns": columns, "xlsx_sha256": digest})
            from urllib.parse import quote as urlquote

            resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            fname = f"客户业绩表-{timezone.localdate().isoformat()}.xlsx"
            resp["Content-Disposition"] = f"attachment; filename=\"customer-performances.xlsx\"; filename*=UTF-8''{urlquote(fname)}"
            resp["X-Content-SHA256"] = digest
            return resp
        raise BusinessError("未知导出类型", code="not_found", http_status=404)
