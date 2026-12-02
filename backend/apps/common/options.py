"""R02-02：统一 options 搜索——服务端权限过滤先于搜索/分页；稳定排序；分页上限 50。

排序规则：精确匹配（iexact）优先，前缀（istartswith）其次，包含（icontains）最后；
第二排序键为调用方传入的 default_order（如 code/name）。
无 q：返回默认排序的第一页（前端用于“初始最近/常用”）。
响应 shape：{"results": [...], "page": n, "page_size": n, "has_more": bool}
"""
from django.db.models import Case, IntegerField, Q, Value, When

from apps.common.params import int_param, str_param


def option_page(request, qs, search_fields, default_order, build_row):
    """qs 必须是已经过权限/范围过滤的 QuerySet。"""
    p = request.query_params
    q = p.get("q")
    if q is not None:
        q = str_param(q, "q", 100)
    if q:
        cond = Q()
        whens = []
        for f in search_fields:
            cond |= Q(**{f"{f}__icontains": q})
            whens += [When(**{f"{f}__iexact": q}, then=Value(0)), When(**{f"{f}__istartswith": q}, then=Value(1))]
        qs = qs.filter(cond).annotate(_r2_rank=Case(*whens, default=Value(2), output_field=IntegerField())).order_by("_r2_rank", *default_order)
    else:
        qs = qs.order_by(*default_order)
    page = max(int_param(p.get("page"), "page") or 1, 1)
    page_size = min(max(int_param(p.get("page_size"), "page_size") or 20, 1), 50)
    total = qs.count()
    start = (page - 1) * page_size
    rows = list(qs[start:start + page_size])
    return {"results": [build_row(r) for r in rows], "page": page, "page_size": page_size, "has_more": (start + len(rows)) < total}
