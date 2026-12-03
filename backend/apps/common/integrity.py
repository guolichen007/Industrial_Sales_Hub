"""P4.1-B：备份/恢复/完整性校验共享的数据事实采集（从 ish_backup 上收至 common，单一来源）。

table_counts 为备份清单（ish_backup）与恢复后校验（verify_integrity）共用的行数口径：
两者必须逐字节一致，否则恢复演练比对失真。
"""


def table_counts() -> dict:
    """业务表行数清单（{app_label.ModelName: count}）。白名单应用与备份/校验历史口径一致。"""
    from django.apps import apps

    out = {}
    for m in apps.get_models():
        if m._meta.app_label in ("accounts", "organizations", "products", "projects", "quotations", "contracts", "performances", "files", "audit", "imports"):
            out[m._meta.label] = m.objects.count()
    return out
