"""R03.2-FINAL-CLOSURE：模板搜索 >300 条不遗漏、发布竞态 expected_version、PDF 技术单位同行保护/B分组/C落款与描述开关、初始签收预览确认门禁。"""
import copy
import shutil
import subprocess
import tempfile

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.organizations.models import TemplateSignoff
from apps.quotations.models import QuotePreset, QuotePresetVersion, QuoteRevision
from apps.quotations.pdf import render_quote_pdf

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def test_preset_search_beyond_300_records_does_not_miss_older_match(client_for, base, users):
    """模板总数超过 300 时，搜索旧的低频模板绝不能因先切片 [:300] 而被遗漏。"""
    ent = base["ents"][0]
    u = users["assistant"]
    a = client_for("assistant")

    # 创建 305 个高频/普通个人模板 + 1 个使用次数为 0 的目标旧模板
    target = QuotePreset.objects.create(
        name="目标古老特殊模板-NEEDLE-306", legal_entity=ent, kind="TERMS_ONLY",
        scope="PERSONAL", active=True, current_version=1, usage_count=0, created_by=u,
    )
    QuotePresetVersion.objects.create(
        preset=target, version=1, status=QuotePresetVersion.PRIVATE,
        payload={"schema_version": 1, "kind": "TERMS_ONLY", "commercial": {"valid_days": 30}, "lines": []},
        created_by=u,
    )
    bulk_presets = [
        QuotePreset(
            name=f"高频普通模板-{i:03d}", legal_entity=ent, kind="TERMS_ONLY",
            scope="PERSONAL", active=True, current_version=1, usage_count=100 + i, created_by=u,
        )
        for i in range(305)
    ]
    created = QuotePreset.objects.bulk_create(bulk_presets)
    QuotePresetVersion.objects.bulk_create([
        QuotePresetVersion(
            preset=p, version=1, status=QuotePresetVersion.PRIVATE,
            payload={"schema_version": 1, "kind": "TERMS_ONLY", "commercial": {"valid_days": 30}, "lines": []},
            created_by=u,
        )
        for p in created
    ])

    r = a.get("/api/quote-presets/?q=NEEDLE-306&usable_only=1")
    assert r.status_code == 200
    ids = [x["id"] for x in r.json()]
    assert target.id in ids, "超过 300 条模板时，搜索遗漏了低频目标模板"


def test_preset_publish_race_expected_version_blocks_stale_apply(client_for, base, make_quote):
    """发布竞态：员工查看 V1 期间负责人发布 V2，员工携 expected_version=1 应用必须返回 409 preset_version_changed 且不累计次数。"""
    a = client_for("assistant")
    l = client_for("leader")
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)

    # 发布 V1
    rp = a.post("/api/quote-presets/", {
        "name": "竞态校验团队模板", "kind": "FULL", "scope": "SHARED",
        "source_quote_revision": rev_id, "submit_now": True,
    }, format="json")
    assert rp.status_code == 201
    pid = rp.json()["id"]
    assert l.post(f"/api/quote-presets/{pid}/versions/1/approve/", {"review_note": "批准发布初始版本V1"}, format="json").status_code == 200

    # 员工此时在列表中看到 effective_version == 1
    row_v1 = next(x for x in a.get("/api/quote-presets/?usable_only=1").json() if x["id"] == pid)
    assert row_v1["effective_version"] == 1 and row_v1["published_version"] == 1

    # 期间负责人审批发布了 V2
    v1_pl = a.get(f"/api/quote-presets/{pid}/").json()["versions"][0]["payload"]
    assert a.post(f"/api/quote-presets/{pid}/versions/", {"payload": v1_pl, "change_note": "升级到V2"}, format="json").status_code == 201
    assert a.post(f"/api/quote-presets/{pid}/versions/2/submit/", {}, format="json").status_code == 200
    assert l.post(f"/api/quote-presets/{pid}/versions/2/approve/", {"review_note": "批准发布新版本V2"}, format="json").status_code == 200

    # 员工仍以旧的 expected_version=1 提交应用 → 必须 409 preset_version_changed，usage_count 保持 0
    r_stale = a.post(f"/api/quote-presets/{pid}/apply/", {
        "legal_entity": base["ents"][0].id,
        "recipient": base["accs"][1].id,
        "expected_version": 1,
    }, format="json")
    assert r_stale.status_code == 409 and r_stale.json()["code"] == "preset_version_changed"
    assert QuotePreset.objects.get(pk=pid).usage_count == 0

    # 员工刷新拿到 effective_version=2 后再次应用 → 201 成功，usage_count == 1
    r_ok = a.post(f"/api/quote-presets/{pid}/apply/", {
        "legal_entity": base["ents"][0].id,
        "recipient": base["accs"][1].id,
        "expected_version": 2,
    }, format="json")
    assert r_ok.status_code == 201
    assert QuotePreset.objects.get(pk=pid).usage_count == 1


def test_direct_signoff_and_contract_signoff_require_strict_preview_confirmation(client_for, base):
    """初始签收与合同初始签收必须绑定（主体 + 类型 + 版本 + 正式配置哈希 + 预览PDF哈希 + 当前负责人）。"""
    ent = base["ents"][2]
    TemplateSignoff.objects.filter(entity=ent).delete()
    l1 = client_for("leader")
    User.objects.create_user(username="leader2", password=PW, display_name="副负责人", role="LEADER")
    l2 = APIClient()
    assert l2.post("/api/auth/login/", {"username": "leader2", "password": PW}, format="json").status_code == 200

    # 1) 未预览确认直接签收报价模板 → 409 preview_required
    r0 = l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "未预览直接尝试签收报价模板"}, format="json")
    assert r0.status_code == 409 and r0.json()["code"] == "preview_required"

    # 2) 生成报价签收样张预览后未确认仍 409；空哈希 400；错哈希 409
    rp = l1.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {}, format="json")
    assert rp.status_code == 200 and rp.content.startswith(b"%PDF")
    sha = rp["X-Preview-Pdf-Sha256"]
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "预览未确认尝试签收报价模板"}, format="json").status_code == 409
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {}, format="json").status_code == 400
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": "0" * 64}, format="json").status_code == 409

    # 3) l1 确认后，不同负责人 l2 不能借用 l1 的确认记录签收（409）
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": sha}, format="json").status_code == 200
    assert l2.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "另一负责人尝试借用他人预览确认"}, format="json").status_code == 409

    # 4) 配置变更后 l1 旧确认失效（409）
    ent.footer_note = "确认后又修改了页脚"
    ent.save(update_fields=["footer_note"])
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "配置变更后尝试沿用旧确认"}, format="json").status_code == 409

    # 5) 重新预览 + 确认 → 签收成功（201）
    rp2 = l1.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {}, format="json")
    sha2 = rp2["X-Preview-Pdf-Sha256"]
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": sha2}, format="json").status_code == 200
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "核对最新报价签收样张后正式签收", "preview_pdf_sha256": sha2}, format="json").status_code == 201

    # 6) 合同初始签收同样严格校验独立合同样张预览确认
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {"note": "未预览合同样张尝试直接批准"}, format="json").status_code == 409
    crp = l1.post(f"/api/legal-entities/{ent.id}/contract-signoff-preview/", {}, format="json")
    assert crp.status_code == 200 and crp.content.startswith(b"%PDF")
    csha = crp["X-Preview-Pdf-Sha256"]
    assert l1.post(f"/api/legal-entities/{ent.id}/contract-signoff-preview-confirm/", {"preview_pdf_sha256": csha}, format="json").status_code == 200
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {"note": "核对合同样张主体与条款后正式批准", "preview_pdf_sha256": csha}, format="json").status_code == 201


def test_pdf_tech_units_stay_on_same_line_and_c_description_and_multi_unit_labels(base, make_quote):
    """验证技术单位不跨行拆裂、C 模板 show_c_description 开关、以及多台报价「单套含税合计」与「2台含税总计」清晰标注。"""
    ent_c = base["ents"][2]
    _, rid_c = make_quote(entity=ent_c, recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    snap = copy.deepcopy(QuoteRevision.objects.get(pk=rid_c).snapshot)
    snap["host_qty"] = 2
    snap["host_label"] = "台"
    snap["layout_config"] = {
        "theme": "teal", "density": "normal", "title_align": "center", "show_logo": True,
        "amount_format": "decimal2", "product_column_label": "规格型号", "show_c_description": True,
    }
    snap["lines"][0]["model"] = "DRB-P16-25MPa-380V/50Hz"
    snap["lines"][0]["description"] = "工作压力25MPa流量16L/min功率3.5kW力矩12500N·m防护IP55"
    pdf_bytes = render_quote_pdf(snap)
    assert pdf_bytes.startswith(b"%PDF")

    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(pdf_bytes)
            f.flush()
            lines = subprocess.check_output(["pdftotext", "-layout", f.name, "-"], text=True).splitlines()
        full = "\n".join(lines)
        for unit_tok in ("25MPa", "16L/min", "3.5kW", "12500N·m", "IP55", "380V"):
            assert any(unit_tok in ln for ln in lines), f"技术表达 {unit_tok} 被拆到不同行！"
        assert "单套含税合计" in full and "2台含税总计" in full
        assert "工作压力" in full  # show_c_description=True 生效
    else:
        from tests.test_r032_legal_entity_change_request import _extract_pdf_text
        txt = _extract_pdf_text(pdf_bytes)
        for unit_tok in ("25MPa", "16L/min", "3.5kW", "12500N·m", "IP55", "380V"):
            assert unit_tok in txt
        assert "单套含税合计" in txt and "2台含税总计" in txt
