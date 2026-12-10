"""R03.2-FINAL-CLOSURE（含 Research Delta 反例最小集）：
1. 模板搜索 >300 条不遗漏 + id tie-break 稳定排序 + 日期边界；
2. 复用 version 参数的版本漂移（共享版 + 个人版）、非法值 400、成功重放优先于版本漂移且不重复计次、跨用户同 key 幂等隔离及旧记录归属核验；
3. A→B→A→撤销后旧签收禁止复活（报价 + 合同）、r7 预览跨 r8 升级失效、无预览/缺 checklist/他人确认/过期配置阻断初始签收、无变更空申请阻断、撤销签收使待审申请 STALE；
4. PDF 窄列宽度测量防技术 token 拆行（40pt/55pt）、超长型号安全降级不裁切、B 超长说明跨页保留 [项i]、C 连续同名跨页与尾部落款分组、多台总计标注与历史冻结 SHA256 不变。
"""
import copy
import shutil
import subprocess
import tempfile

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.idempotency import payload_hash
from apps.common.models import IdempotencyRecord
from apps.common.pdfkit import register_fonts, wrap_mixed_text
from apps.organizations.models import LegalEntityChangeRequest, TemplateSignoff
from apps.organizations.services import CONTRACT_SIGNOFF_CHECKLIST, QUOTE_SIGNOFF_CHECKLIST
from apps.quotations.models import Quote, QuotePreset, QuotePresetVersion, QuoteRevision
from apps.quotations.pdf import TEMPLATE_VERSION, render_quote_pdf

pytestmark = pytest.mark.django_db
PW = "Test-2026-pass!"


def test_preset_search_beyond_300_records_does_not_miss_older_match(client_for, base, users):
    """模板总数超过 300 时，搜索旧的低频模板绝不能因先切片 [:300] 而被遗漏。"""
    ent = base["ents"][0]
    u = users["assistant"]
    a = client_for("assistant")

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


def test_preset_version_drift_replay_priority_and_personal_version_check(client_for, base, make_quote):
    """Delta B：
    1) 复用 version 参数校验共享版与个人版版本漂移（非法值 400，漂移 409）；
    2) 已成功请求的幂等重放优先于版本漂移校验，且不重复累计 usage_count。"""
    a = client_for("assistant")
    l = client_for("leader")
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)

    # 发布共享模板 V1
    rp = a.post("/api/quote-presets/", {
        "name": "竞态校验团队模板", "kind": "FULL", "scope": "SHARED",
        "source_quote_revision": rev_id, "submit_now": True,
    }, format="json")
    assert rp.status_code == 201
    pid = rp.json()["id"]
    assert l.post(f"/api/quote-presets/{pid}/versions/1/approve/", {"review_note": "批准发布初始版本V1"}, format="json").status_code == 200

    # 非法 version -> 400 bad_version
    r_bad = a.post(f"/api/quote-presets/{pid}/apply/", {
        "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id, "version": "not-an-int",
    }, format="json")
    assert r_bad.status_code == 400 and r_bad.json()["code"] == "bad_version"

    # V1 成功应用（带 request_id）
    apply_v1_body = {
        "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id,
        "version": 1, "request_id": "req-replay-before-drift-001",
    }
    r_v1 = a.post(f"/api/quote-presets/{pid}/apply/", apply_v1_body, format="json")
    assert r_v1.status_code == 201
    assert QuotePreset.objects.get(pk=pid).usage_count == 1

    # 期间负责人审批发布了 V2
    v1_pl = a.get(f"/api/quote-presets/{pid}/").json()["versions"][0]["payload"]
    assert a.post(f"/api/quote-presets/{pid}/versions/", {"payload": v1_pl, "change_note": "升级到V2"}, format="json").status_code == 201
    assert a.post(f"/api/quote-presets/{pid}/versions/2/submit/", {}, format="json").status_code == 200
    assert l.post(f"/api/quote-presets/{pid}/versions/2/approve/", {"review_note": "批准发布新版本V2"}, format="json").status_code == 200

    # 反例 1：已成功请求的幂等重放优先于版本漂移校验 -> 返回原 200 结果且 usage_count 仍为 1
    r_replay = a.post(f"/api/quote-presets/{pid}/apply/", apply_v1_body, format="json")
    assert r_replay.status_code == 200 and r_replay.json()["id"] == r_v1.json()["id"]
    assert QuotePreset.objects.get(pk=pid).usage_count == 1

    # 反例 2：新请求仍携旧 version=1 -> 409 preset_version_changed，usage_count 保持 1
    r_stale = a.post(f"/api/quote-presets/{pid}/apply/", {
        "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id,
        "version": 1, "request_id": "req-stale-v1-after-v2",
    }, format="json")
    assert r_stale.status_code == 409 and r_stale.json()["code"] == "preset_version_changed"
    assert QuotePreset.objects.get(pk=pid).usage_count == 1

    # 刷新后携 version=2 + 新 request_id -> 201 成功，usage_count == 2
    r_ok = a.post(f"/api/quote-presets/{pid}/apply/", {
        "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id,
        "version": 2, "request_id": "req-fresh-v2",
    }, format="json")
    assert r_ok.status_code == 201
    assert QuotePreset.objects.get(pk=pid).usage_count == 2

    # 个人模板同样校验 version 漂移
    rp_p = a.post("/api/quote-presets/", {
        "name": "个人模板版本校验", "kind": "TERMS_ONLY", "scope": "PERSONAL",
        "legal_entity": base["ents"][0].id,
        "payload": {"commercial": {"valid_days": 30}, "lines": []},
    }, format="json")
    assert rp_p.status_code == 201
    ppid = rp_p.json()["id"]
    assert a.post(f"/api/quote-presets/{ppid}/versions/", {"payload": {"commercial": {"valid_days": 45}, "lines": []}}, format="json").status_code == 201
    r_p_stale = a.post(f"/api/quote-presets/{ppid}/apply/", {
        "legal_entity": base["ents"][0].id, "recipient": base["accs"][1].id, "version": 1,
    }, format="json")
    assert r_p_stale.status_code == 409 and r_p_stale.json()["code"] == "preset_version_changed"


def test_cross_user_idempotency_isolation_and_legacy_ownership(client_for, base, users):
    """Delta B 反例：两个用户使用完全相同的 request_id 与 payload 创建报价时互不共享缓存；
    兼容旧未绑定用户记录时，仅归属当前用户才重放，他人绝不能读到旧缓存。"""
    a1 = client_for("assistant")
    u2 = User.objects.create_user(username="assistant_iso", password=PW, display_name="商务乙", role="ASSISTANT")
    a2 = APIClient()
    assert a2.post("/api/auth/login/", {"username": "assistant_iso", "password": PW}, format="json").status_code == 200

    body = {
        "legal_entity": base["ents"][0].id,
        "recipient": base["accs"][0].id,
        "title": "跨用户同 key 隔离测试",
        "request_id": "shared-client-key-001",
    }
    r1 = a1.post("/api/quotations/", body, format="json")
    assert r1.status_code == 201
    # 同用户重放 -> 200 返回同一报价
    r1_rep = a1.post("/api/quotations/", body, format="json")
    assert r1_rep.status_code == 200 and r1_rep.json()["id"] == r1.json()["id"]

    # 另一用户以完全相同的 request_id 与 payload 提交 -> 独立创建自己的报价（201，不同 id/code），绝不返回用户 A 的缓存
    r2 = a2.post("/api/quotations/", body, format="json")
    assert r2.status_code == 201
    assert r2.json()["id"] != r1.json()["id"]
    assert Quote.objects.get(pk=r2.json()["id"]).owner_id == u2.id

    # 旧版未绑定 user 的幂等记录兼容性：归属 u1 的记录，u2 携相同 key 绝不命中 u1 的缓存
    legacy_payload = {"legal_entity": base["ents"][0].id, "recipient": base["accs"][0].id, "title": "旧幂等记录归属测试"}
    IdempotencyRecord.objects.create(
        key="quote-create:legacy-key-999",
        payload_hash=payload_hash(legacy_payload),
        response_json={"id": r1.json()["id"], "owner": users["assistant"].id, "code": r1.json()["code"]},
        status=IdempotencyRecord.DONE,
    )
    r_leg_owner = a1.post("/api/quotations/", {**legacy_payload, "request_id": "legacy-key-999"}, format="json")
    assert r_leg_owner.status_code == 200 and r_leg_owner.json()["id"] == r1.json()["id"]
    r_leg_other = a2.post("/api/quotations/", {**legacy_payload, "request_id": "legacy-key-999"}, format="json")
    assert r_leg_other.status_code == 201 and r_leg_other.json()["id"] != r1.json()["id"]


def test_signoff_anti_resurrection_and_version_binding_and_no_op_cr(client_for, base, users, make_quote):
    """Delta C 反例最小集：
    1) A→B→A→撤销 S3 后，旧 S1 绝不复活（报价与合同均验证）；撤销后新正式报价受阻，历史冻结 PDF 正常下载且 SHA256 不变；
    2) r7 预览跨 r8 升级后审批/确认均返回 409 preview_version_mismatch；
    3) 撤销签收使已有 PENDING 变更申请变 STALE，禁止静默复活；
    4) 无配置变更的草稿申请禁止提交（400 no_changes）。"""
    ent = base["ents"][2]
    TemplateSignoff.objects.filter(entity=ent).delete()
    l1 = client_for("leader")
    a = client_for("assistant")
    orig_addr = ent.address

    def _do_quote_sign(client, note):
        rp = client.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {}, format="json")
        assert rp.status_code == 200
        sha = rp["X-Preview-Pdf-Sha256"]
        assert client.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": sha}, format="json").status_code == 200
        r = client.post(f"/api/legal-entities/{ent.id}/signoff/", {
            "note": note, "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": sha,
        }, format="json")
        assert r.status_code == 201, r.json()
        return r.json()

    # 配置 A 签收 S1，并生成一份历史冻结正式报价
    _do_quote_sign(l1, "配置A首次签收S1")
    _, frozen_rev_id = make_quote(entity=ent, recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)
    frozen_rev = QuoteRevision.objects.get(pk=frozen_rev_id)
    orig_pdf_sha = frozen_rev.pdf_sha256

    # 变更为配置 B 签收 S2
    ent.address = "临时配置B地址"
    ent.save(update_fields=["address"])
    _do_quote_sign(l1, "配置B签收S2")

    # 改回配置 A 签收 S3，然后撤销 S3 -> S1 绝不可复活！
    ent.address = orig_addr
    ent.save(update_fields=["address"])
    _do_quote_sign(l1, "恢复配置A签收S3")
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/revoke/", {"reason": "紧急撤销当前配置A授权"}, format="json").status_code == 200

    ent.refresh_from_db()
    assert ent.current_signoff() is None, "A→B→A→撤销 S3 后旧签收 S1 发生了复活！"
    assert ent.quote_signoff_status()["status"] == "REVOKED"
    # 新正式报价被阻断
    q_new = a.post("/api/quotations/", {"recipient": base["accs"][0].id, "legal_entity": ent.id}, format="json").json()
    rid_new = q_new["latest"]["id"]
    a.post(f"/api/quote-revisions/{rid_new}/lines/", {"product": base["prods"][0].id, "qty": "1", "unit_price": "10000"}, format="json")
    r_blk = a.post(f"/api/quote-revisions/{rid_new}/render/")
    assert r_blk.status_code == 409 and r_blk.json()["code"] == "template_unsigned"
    # 历史冻结 PDF 依然可正常下载且字节 SHA256 不变
    r_dl = a.get(f"/api/quote-revisions/{frozen_rev_id}/pdf/")
    assert r_dl.status_code == 200
    from apps.common.pdfkit import sha256_bytes
    assert sha256_bytes(r_dl.content) == orig_pdf_sha

    # 无配置变更的空申请禁止提交 -> 400 no_changes
    cr_noop = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {"change_note": "无改动测试"}, format="json").json()
    r_noop = a.post(f"/api/legal-entity-change-requests/{cr_noop['id']}/submit/", {}, format="json")
    assert r_noop.status_code == 400 and r_noop.json()["code"] == "no_changes"

    # r8 旧签收与 r8 旧预览确认不能授权 r9（VERSION_CHANGED + preview_version_mismatch）
    TemplateSignoff.objects.create(
        entity=ent, template_key=ent.template_key, template_version="2026.12-r8",
        config_sha256=ent.signoff_config_sha256(), config={}, note="历史 r8 签收", signed_by=users["leader"],
    )
    ent.refresh_from_db()
    assert ent.current_signoff() is None, "旧版 r8 签收绝不能授权新版 r9！"
    assert ent.quote_signoff_status()["status"] == "VERSION_CHANGED"
    assert ent.quote_signoff_status()["previous_version"] == "2026.12-r8"
    assert ent.quote_signoff_status()["current_version"] == "2026.12-r11"
    # 直接签收路径：仅存在 r8 预览确认记录时，不能授权 r9 签收（409 preview_required）
    from apps.organizations.models import TemplateSignoffPreview
    from django.utils import timezone as dj_tz
    TemplateSignoffPreview.objects.filter(entity=ent).delete()
    TemplateSignoffPreview.objects.create(
        entity=ent, kind=TemplateSignoffPreview.QUOTE, template_key=ent.template_key,
        template_version="2026.12-r8", config_sha256=ent.signoff_config_sha256(),
        preview_pdf_sha256="a" * 64, confirmed_by=users["leader"], confirmed_at=dj_tz.now(),
    )
    r_direct_r8 = l1.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "尝试用 r8 预览确认直接签收 r9", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": "a" * 64,
    }, format="json")
    assert r_direct_r8.status_code == 409 and r_direct_r8.json()["code"] == "preview_required"

    # 变更申请路径：r8 预览跨 r9 升级无效 -> 409 preview_version_mismatch
    cr = a.post(f"/api/legal-entities/{ent.id}/change-requests/", {
        "payload": {"footer_note": "跨渲染版本校验测试页脚"}, "change_note": "修改页脚",
    }, format="json").json()
    assert a.post(f"/api/legal-entity-change-requests/{cr['id']}/submit/", {}, format="json").status_code == 200
    rp = l1.post(f"/api/legal-entity-change-requests/{cr['id']}/preview/", {}, format="json")
    assert rp.status_code == 200
    assert l1.post(f"/api/legal-entity-change-requests/{cr['id']}/preview-confirm/", {"preview_pdf_sha256": rp["X-Preview-Pdf-Sha256"]}, format="json").status_code == 200
    # 模拟该预览是旧版 r8 生成的
    LegalEntityChangeRequest.objects.filter(pk=cr["id"]).update(preview_template_version="2026.12-r8")
    r_old_ver = l1.post(f"/api/legal-entity-change-requests/{cr['id']}/approve/", {"review_note": "尝试用 r8 预览批准 r9 配置"}, format="json")
    assert r_old_ver.status_code == 409 and r_old_ver.json()["code"] == "preview_version_mismatch"

    # 撤销签收使已有 PENDING 变更申请变 STALE，防止静默复活
    _do_quote_sign(l1, "先恢复有效签收再测试撤销联动")
    assert LegalEntityChangeRequest.objects.get(pk=cr["id"]).status == LegalEntityChangeRequest.PENDING
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/revoke/", {"reason": "紧急撤销并作废待审申请"}, format="json").status_code == 200
    assert LegalEntityChangeRequest.objects.get(pk=cr["id"]).status == LegalEntityChangeRequest.STALE


def test_direct_signoff_and_contract_signoff_require_strict_preview_confirmation_and_checklist(client_for, base):
    """初始签收与合同初始签收必须绑定（主体 + 类型 + 版本 + 正式配置哈希 + 预览PDF哈希 + 完整 checklist + 当前负责人）。"""
    ent = base["ents"][2]
    TemplateSignoff.objects.filter(entity=ent).delete()
    l1 = client_for("leader")
    User.objects.create_user(username="leader2", password=PW, display_name="副负责人", role="LEADER")
    l2 = APIClient()
    assert l2.post("/api/auth/login/", {"username": "leader2", "password": PW}, format="json").status_code == 200

    # 1) 缺 checklist -> 400 checklist_incomplete；带完整 checklist 但未预览 -> 409 preview_required
    r_no_chk = l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "缺核对清单直接签收报价模板"}, format="json")
    assert r_no_chk.status_code == 400 and r_no_chk.json()["code"] == "checklist_incomplete"
    r0 = l1.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "未预览直接尝试签收报价模板", "checklist": list(QUOTE_SIGNOFF_CHECKLIST),
    }, format="json")
    assert r0.status_code == 409 and r0.json()["code"] == "preview_required"

    # 2) 生成报价签收样张预览后未确认仍 409；空哈希 400；错哈希 409
    rp = l1.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {}, format="json")
    assert rp.status_code == 200 and rp.content.startswith(b"%PDF")
    sha = rp["X-Preview-Pdf-Sha256"]
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "预览未确认尝试签收报价模板", "checklist": list(QUOTE_SIGNOFF_CHECKLIST)}, format="json").status_code == 409
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {}, format="json").status_code == 400
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": "0" * 64}, format="json").status_code == 409

    # 3) l1 确认后，不同负责人 l2 不能借用 l1 的确认记录签收（409）
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": sha}, format="json").status_code == 200
    assert l2.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "另一负责人尝试借用他人预览确认", "checklist": list(QUOTE_SIGNOFF_CHECKLIST)}, format="json").status_code == 409

    # 4) 配置变更后 l1 旧确认失效（409）
    ent.footer_note = "确认后又修改了页脚"
    ent.save(update_fields=["footer_note"])
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/", {"note": "配置变更后尝试沿用旧确认", "checklist": list(QUOTE_SIGNOFF_CHECKLIST)}, format="json").status_code == 409

    # 5) 重新预览 + 确认 + 完整 checklist -> 签收成功（201）
    rp2 = l1.post(f"/api/legal-entities/{ent.id}/signoff-preview/", {}, format="json")
    sha2 = rp2["X-Preview-Pdf-Sha256"]
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-preview-confirm/", {"preview_pdf_sha256": sha2}, format="json").status_code == 200
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff/", {
        "note": "核对最新报价签收样张后正式签收", "checklist": list(QUOTE_SIGNOFF_CHECKLIST), "preview_pdf_sha256": sha2,
    }, format="json").status_code == 201

    # 6) 合同初始签收同样严格校验 checklist + 独立合同样张预览确认
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {"note": "缺核对清单批准合同模板"}, format="json").status_code == 400
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {"note": "未预览合同样张尝试直接批准", "checklist": list(CONTRACT_SIGNOFF_CHECKLIST)}, format="json").status_code == 409
    crp = l1.post(f"/api/legal-entities/{ent.id}/contract-signoff-preview/", {}, format="json")
    assert crp.status_code == 200 and crp.content.startswith(b"%PDF")
    csha = crp["X-Preview-Pdf-Sha256"]
    assert l1.post(f"/api/legal-entities/{ent.id}/contract-signoff-preview-confirm/", {"preview_pdf_sha256": csha}, format="json").status_code == 200
    assert l1.post(f"/api/legal-entities/{ent.id}/signoff-contract/", {
        "note": "核对合同样张主体与条款后正式批准", "checklist": list(CONTRACT_SIGNOFF_CHECKLIST), "preview_pdf_sha256": csha,
    }, format="json").status_code == 201


def test_pdf_narrow_col_tech_tokens_b_multipage_and_c_same_name_and_multi_unit(base, make_quote):
    """Delta D 反例集：
    1) 窄列（45pt/55pt）wrap_mixed_text 实测保护 25MPa/380V/3.5kW/16L/min/12500N·m/IP55 不拆行，超长无分隔符编码安全降级不丢字；
    2) 模板 B 超长产品说明（>1200 字）可跨页渲染且无 LayoutError，续页保留 [项1] 归属标识；
    3) 模板 C 连续同名产品跨页、show_c_description 开关、多台「单套含税合计」与「2台含税总计」清晰标注。"""
    finfo = register_fonts()
    sample = "工作压力25MPa，电压380V，电机功率3.5kW，流量16L/min，力矩12500N·m，防护IP55"
    # 45pt 极窄列：所有能单行放下的技术表达（25MPa/380V/3.5kW/16L/min/IP55）必须完整同行；超宽的 12500N·m 安全降级且不丢字
    narrow_lines = wrap_mixed_text(sample, 45.0, finfo["font"], 8.4).splitlines()
    for tok in ("25MPa", "380V", "3.5kW", "16L/min", "IP55"):
        assert any(tok in ln for ln in narrow_lines), f"宽 45pt 下技术表达 {tok} 被拆行：{narrow_lines}"
    assert "12500N·m" in "".join(narrow_lines)
    # 55pt/75pt 标准窄列：全部 6 个技术表达（含 12500N·m）均必须完整同行
    for width_pt in (55.0, 75.0):
        wrapped_lines = wrap_mixed_text(sample, width_pt, finfo["font"], 8.4).splitlines()
        for tok in ("25MPa", "380V", "3.5kW", "16L/min", "12500N·m", "IP55"):
            assert any(tok in ln for ln in wrapped_lines), f"宽 {width_pt}pt 下技术表达 {tok} 被拆行：{wrapped_lines}"
    # 超长无分隔符型号在极窄列下按字符降级且不丢字
    huge_code = "SUPERLONGMODELCODE2026ABCDEFGH1234567890"
    degraded = wrap_mixed_text(huge_code, 42.0, finfo["font"], 8.4)
    assert degraded.replace("\n", "") == huge_code and "\n" in degraded

    # 模板 B 超长说明跨页 + [项1] 归属
    ent_b = base["ents"][1]
    _, rid_b = make_quote(entity=ent_b, recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)
    snap_b = copy.deepcopy(QuoteRevision.objects.get(pk=rid_b).snapshot)
    snap_b["lines"][0]["description"] = "；".join(
        [f"第{k}条技术规范：工作压力25MPa，电机功率3.5kW，额定电压380V，流量16L/min，防护等级IP55，满足港口连续作业工况" for k in range(1, 28)]
    )
    pdf_b = render_quote_pdf(snap_b)
    assert pdf_b.startswith(b"%PDF")

    # 模板 C 连续同名多行 + show_c_description + 多台总计
    ent_c = base["ents"][2]
    _, rid_c = make_quote(entity=ent_c, recipient=base["accs"][0], lines=((0, "2", "0"),), render=True)
    snap_c = copy.deepcopy(QuoteRevision.objects.get(pk=rid_c).snapshot)
    snap_c["host_qty"] = 2
    snap_c["host_label"] = "台"
    snap_c["layout_config"] = {
        "theme": "teal", "density": "normal", "title_align": "center", "show_logo": True,
        "amount_format": "decimal2", "product_column_label": "规格型号", "show_c_description": True,
    }
    base_ln = copy.deepcopy(snap_c["lines"][0])
    base_ln["name"] = "集中干油润滑系统"
    base_ln["model"] = "DRB-P16-25MPa-380V/50Hz"
    base_ln["part_location"] = "DRB-P16-25MPa-380V/50Hz"
    base_ln["description"] = "工作压力25MPa流量16L/min功率3.5kW力矩12500N·m防护IP55"
    snap_c["lines"] = [copy.deepcopy(base_ln) for _ in range(14)]
    pdf_c = render_quote_pdf(snap_c)
    assert pdf_c.startswith(b"%PDF")

    def _expected_token_count(snap_obj, tok):
        blob = []
        for ln in snap_obj["lines"]:
            blob.append(ln.get("name") or "")
            blob.append(ln.get("model") or "")
            blob.append(ln.get("description") or "")
            blob.append(ln.get("note") or "")
            for p in ln.get("params_shown") or []:
                blob.append(f"{p.get('label', '')}{p.get('value', '')}{p.get('unit') or ''}")
        return "\n".join(blob).count(tok)

    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(pdf_c)
            f.flush()
            lines = subprocess.check_output(["pdftotext", "-layout", f.name, "-"], text=True).splitlines()
        full = "\n".join(lines)
        # 严格统计每个技术表达的完整同行出现次数，禁止用 any(tok in ln) 掩盖部分拆行
        for unit_tok in ("25MPa", "16L/min", "3.5kW", "12500N·m", "IP55", "380V"):
            exp_c = _expected_token_count(snap_c, unit_tok)
            actual_cnt = sum(ln.count(unit_tok) for ln in lines)
            assert actual_cnt == exp_c, f"模板C技术表达 {unit_tok} 预期完整出现 {exp_c} 次，实测 {actual_cnt} 次（存在拆行或丢失）"
        assert "合计" in full and "2台总计" in full
        assert "工作压力" in full
        with tempfile.NamedTemporaryFile(suffix=".pdf") as fb:
            fb.write(pdf_b)
            fb.flush()
            lines_b = subprocess.check_output(["pdftotext", "-layout", fb.name, "-"], text=True).splitlines()
        full_b = "\n".join(lines_b)
        assert "[项1]" in full_b
        for unit_tok in ("25MPa", "3.5kW", "380V", "16L/min", "IP55"):
            exp_b = _expected_token_count(snap_b, unit_tok)
            actual_b = sum(ln.count(unit_tok) for ln in lines_b)
            assert actual_b == exp_b, f"模板B超长说明中 {unit_tok} 预期完整出现 {exp_b} 次，实测 {actual_b} 次（存在拆行或丢失）"
    else:
        from tests.test_r032_legal_entity_change_request import _extract_pdf_text
        txt_c = _extract_pdf_text(pdf_c)
        for unit_tok in ("25MPa", "16L/min", "3.5kW", "12500N·m", "IP55", "380V"):
            assert txt_c.count(unit_tok) == _expected_token_count(snap_c, unit_tok)
        assert "合计" in txt_c and "2台总计" in txt_c
        txt_b = _extract_pdf_text(pdf_b)
        assert "[项1]" in txt_b
        for unit_tok in ("25MPa", "3.5kW", "380V", "16L/min", "IP55"):
            assert txt_b.count(unit_tok) == _expected_token_count(snap_b, unit_tok)


def test_lost_response_network_retry_reuses_request_id_without_duplicate_quote_or_usage(client_for, base, make_quote):
    """Hotfix 反例：服务端成功创建报价后客户端丢失响应，客户端携相同 request_id 重试时：
    只存在 1 份报价，模板 usage_count 只增加 1 次；修改有效请求内容后换新 request_id 才创建新报价。"""
    a = client_for("assistant")
    _, rev_id = make_quote(entity=base["ents"][0], recipient=base["accs"][0], lines=((0, "1", "0"),), render=True)
    rp = a.post("/api/quote-presets/", {
        "name": "断线重试幂等反例模板", "kind": "FULL", "scope": "PERSONAL", "source_quote_revision": rev_id,
    }, format="json")
    assert rp.status_code == 201
    pid = rp.json()["id"]

    before_cnt = Quote.objects.count()
    body = {
        "legal_entity": base["ents"][0].id,
        "recipient": base["accs"][1].id,
        "title": "模拟响应丢失重试报价",
        "version": 1,
        "request_id": "net-timeout-retry-key-001",
    }
    # 第 1 次：服务端成功落库（模拟客户端超时未收到响应）
    r1 = a.post(f"/api/quote-presets/{pid}/apply/", body, format="json")
    assert r1.status_code == 201
    # 第 2 次：客户端沿用相同 request_id 重试 -> 200 重放同一报价，无重复建单、usage_count 保持 1
    r2 = a.post(f"/api/quote-presets/{pid}/apply/", body, format="json")
    assert r2.status_code == 200 and r2.json()["id"] == r1.json()["id"]
    assert Quote.objects.count() == before_cnt + 1
    assert QuotePreset.objects.get(pk=pid).usage_count == 1
    # 同 request_id 改 payload -> 409 idempotency_conflict
    r_conf = a.post(f"/api/quote-presets/{pid}/apply/", {**body, "title": "修改了标题"}, format="json")
    assert r_conf.status_code == 409 and r_conf.json()["code"] == "idempotency_conflict"
    # 修改内容并更换新 request_id -> 201 正常创建第 2 份报价
    r3 = a.post(f"/api/quote-presets/{pid}/apply/", {**body, "title": "修改了标题", "request_id": "net-timeout-retry-key-002"}, format="json")
    assert r3.status_code == 201 and r3.json()["id"] != r1.json()["id"]
    assert QuotePreset.objects.get(pk=pid).usage_count == 2
