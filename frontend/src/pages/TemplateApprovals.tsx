import { useState } from "react";
import { dt, get, post } from "../api";
import { useAuth } from "../auth";
import { Chip, Field, Loading, PageHead, useLoad, useToast } from "../ui";

function getCsrfToken(): string {
  const m = document.cookie.match(/csrftoken=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

async function openPreviewPdf(crId: number, sourceRevisionId?: number) {
  const resp = await fetch(`/api/legal-entity-change-requests/${crId}/preview/`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
    body: JSON.stringify(sourceRevisionId ? { source_revision_id: sourceRevisionId } : {}),
  });
  if (!resp.ok) {
    let msg = "预览生成失败";
    try {
      const d = await resp.json();
      msg = d.message || msg;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  window.open(url, "_blank", "noopener");
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export default function TemplateApprovals() {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [scope, setScope] = useState<"pending" | "mine" | "processed">("pending");
  const [rows, reload, loading, err] = useLoad(() => get<any[]>(`/template-approvals/?scope=${scope}`), [scope]);
  const [selected, setSelected] = useState<any>(null);
  const [crDetail, setCrDetail] = useState<any>(null);
  const [presetDetail, setPresetDetail] = useState<any>(null);
  const [reviewNote, setReviewNote] = useState("");
  const [busy, setBusy] = useState(false);

  const pickRow = async (row: any) => {
    setSelected(row);
    setReviewNote("");
    setCrDetail(null);
    setPresetDetail(null);
    try {
      if (row.type === "LEGAL_ENTITY_CHANGE") {
        setCrDetail(await get(`/legal-entity-change-requests/${row.id}/`));
      } else {
        setPresetDetail(await get(`/quote-presets/${row.preset_id}/`));
      }
    } catch (e) {
      fail(e);
    }
  };

  const refreshSelected = async (row: any) => {
    reload();
    if (!row) return;
    if (row.type === "LEGAL_ENTITY_CHANGE") {
      setCrDetail(await get(`/legal-entity-change-requests/${row.id}/`).catch(() => null));
    } else {
      setPresetDetail(await get(`/quote-presets/${row.preset_id}/`).catch(() => null));
    }
  };

  const handlePreview = async () => {
    if (!selected || selected.type !== "LEGAL_ENTITY_CHANGE") return;
    setBusy(true);
    try {
      await openPreviewPdf(selected.id);
      notify("候选 PDF 预览已打开，已记录当前版本预览状态");
      await refreshSelected(selected);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = async () => {
    if (!selected) return;
    setBusy(true);
    try {
      if (selected.type === "LEGAL_ENTITY_CHANGE") {
        await post(`/legal-entity-change-requests/${selected.id}/approve/`, { review_note: reviewNote });
        notify("公司配置变更已批准生效，并自动更新有效模板签收");
      } else {
        await post(`/quote-presets/${selected.preset_id}/versions/${selected.candidate_version}/approve/`, { review_note: reviewNote });
        notify(`团队模板 V${selected.candidate_version} 已审批通过并发布`);
      }
      setReviewNote("");
      setSelected(null);
      setCrDetail(null);
      setPresetDetail(null);
      reload();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const handleReject = async () => {
    if (!selected) return;
    setBusy(true);
    try {
      if (selected.type === "LEGAL_ENTITY_CHANGE") {
        await post(`/legal-entity-change-requests/${selected.id}/reject/`, { review_note: reviewNote });
        notify("已退回公司配置变更申请");
      } else {
        await post(`/quote-presets/${selected.preset_id}/versions/${selected.candidate_version}/reject/`, { review_note: reviewNote });
        notify("已退回团队模板版本");
      }
      setReviewNote("");
      setSelected(null);
      setCrDetail(null);
      setPresetDetail(null);
      reload();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const handleWithdraw = async () => {
    if (!selected || !confirm("确认撤回该待审核申请？撤回后需重新发起或编辑草稿。")) return;
    setBusy(true);
    try {
      if (selected.type === "LEGAL_ENTITY_CHANGE") {
        await post(`/legal-entity-change-requests/${selected.id}/withdraw/`, {});
      } else {
        await post(`/quote-presets/${selected.preset_id}/versions/${selected.candidate_version}/withdraw/`, {});
      }
      notify("申请已撤回");
      setSelected(null);
      setCrDetail(null);
      setPresetDetail(null);
      reload();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const canPublish = can("template.publish");
  const isPending = selected?.status === "PENDING";
  const crPreviewReady = !!crDetail?.preview_valid_for_me;

  return (
    <>
      <PageHead k="TEMPLATE APPROVALS" title="模板审批中心" sub="统一审核团队报价模板发布申请与三家公司正式模板/主体配置变更申请；审批通过后自动发布并更新有效签收。" />
      <div className="tabbar" style={{ marginBottom: 14 }}>
        <button className={"tab" + (scope === "pending" ? " active" : "")} onClick={() => { setScope("pending"); setSelected(null); }}>待审批</button>
        <button className={"tab" + (scope === "mine" ? " active" : "")} onClick={() => { setScope("mine"); setSelected(null); }}>我的提交</button>
        <button className={"tab" + (scope === "processed" ? " active" : "")} onClick={() => { setScope("processed"); setSelected(null); }}>已处理历史</button>
      </div>

      <div className="split">
        <div className="card">
          {loading && !rows ? <Loading err={err} /> : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>类型</th><th>名称 / 版本</th><th>公司</th><th>提交人</th><th>状态</th></tr></thead>
                <tbody>
                  {(rows || []).map((r) => (
                    <tr
                      key={`${r.type}-${r.id}`}
                      onClick={() => pickRow(r)}
                      style={{ cursor: "pointer", background: selected?.type === r.type && selected?.id === r.id ? "#eef4fb" : undefined }}
                    >
                      <td><Chip s={r.type_label} cls={r.type === "LEGAL_ENTITY_CHANGE" ? "amber" : ""} /></td>
                      <td>
                        <b>{r.name}</b>
                        <div className="micro">候选 V{r.candidate_version}{r.base_version ? `（基于 V${r.base_version}）` : ""} · {r.summary}</div>
                      </td>
                      <td>{r.legal_entity_name}</td>
                      <td className="micro">{r.submitter}<br />{dt(r.submitted_at, true)}</td>
                      <td><Chip s={r.status_label} cls={r.status === "APPROVED" ? "" : r.status === "REJECTED" || r.status === "STALE" ? "red" : "amber"} /></td>
                    </tr>
                  ))}
                  {rows && rows.length === 0 && <tr><td colSpan={5} className="empty-cell">当前列表暂无审批记录</td></tr>}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="card cardpad">
          {!selected ? (
            <div className="sub">请从左侧选择一条模板申请查看前后差异、候选 PDF 预览并执行审核。</div>
          ) : selected.type === "LEGAL_ENTITY_CHANGE" ? (
            <>
              <div className="sectionhead">
                <h2>{selected.name} · V{selected.candidate_version}</h2>
                <Chip s={selected.status_label} />
              </div>
              <div className="micro" style={{ marginBottom: 10 }}>
                提交人：{selected.submitter} · {dt(selected.submitted_at, true)}<br />
                修改说明：{crDetail?.change_note || selected.summary || "—"}
              </div>
              {crDetail && (
                <>
                  <h3 style={{ fontSize: 13, marginBottom: 6 }}>变更字段前后差异（共 {(crDetail.diffs || []).length} 项）</h3>
                  <div className="tablewrap" style={{ maxHeight: 240, marginBottom: 12 }}>
                    <table className="data">
                      <thead><tr><th>字段</th><th>当前正式值</th><th>候选新值</th><th>影响合同</th></tr></thead>
                      <tbody>
                        {(crDetail.diffs || []).map((d: any) => (
                          <tr key={d.field}>
                            <td><b>{d.label}</b></td>
                            <td className="micro" style={{ whiteSpace: "pre-wrap", maxWidth: 160 }}>{typeof d.before === "object" ? JSON.stringify(d.before) : String(d.before || "—")}</td>
                            <td className="micro" style={{ whiteSpace: "pre-wrap", maxWidth: 160, color: "#1d5fa7" }}>{typeof d.after === "object" ? JSON.stringify(d.after) : String(d.after || "—")}</td>
                            <td>{d.affects_contract ? <Chip s="同步重签合同" cls="amber" /> : "—"}</td>
                          </tr>
                        ))}
                        {(crDetail.diffs || []).length === 0 && <tr><td colSpan={4} className="empty-cell">配置内容与当前正式版本一致（可用于初始签收确认）</td></tr>}
                      </tbody>
                    </table>
                  </div>
                  <div className="actions" style={{ marginBottom: 12 }}>
                    <button className="btn soft" disabled={busy} onClick={handlePreview}>预览候选 PDF（带审核水印）</button>
                    {crPreviewReady ? <span className="chip">✔ 本人已预览当前候选版本</span> : <span className="chip amber">批准前须先由负责人预览当前候选 PDF</span>}
                  </div>
                </>
              )}
              {isPending && (
                <div style={{ borderTop: "1px solid #e4e8ee", paddingTop: 10 }}>
                  {canPublish && (
                    <>
                      <Field label="审批意见 / 退回原因（必填，至少 6 字） *" full>
                        <textarea className="input textarea" style={{ minHeight: 70 }} value={reviewNote} onChange={(e) => setReviewNote(e.target.value)} placeholder="请填写核对结果或退回原因…" />
                      </Field>
                      <div className="actions" style={{ marginTop: 8 }}>
                        <button className="btn primary" disabled={busy || reviewNote.trim().length < 6 || !crPreviewReady} onClick={handleApprove}>批准生效并自动签收</button>
                        <button className="btn warn" disabled={busy || reviewNote.trim().length < 6} onClick={handleReject}>退回修改</button>
                      </div>
                    </>
                  )}
                  {(selected.available_actions || []).includes("withdraw") && (
                    <button className="btn mini" style={{ marginTop: 8 }} disabled={busy} onClick={handleWithdraw}>撤回申请</button>
                  )}
                </div>
              )}
              {!isPending && selected.review_note && (
                <div className="notice" style={{ marginTop: 10 }}>审批结果（{selected.reviewed_by} · {dt(selected.reviewed_at, true)}）：{selected.review_note}</div>
              )}
            </>
          ) : (
            <>
              <div className="sectionhead">
                <h2>{selected.name} · 候选 V{selected.candidate_version}</h2>
                <Chip s={selected.status_label} />
              </div>
              <div className="micro" style={{ marginBottom: 10 }}>
                所属公司：{selected.legal_entity_name} · 提交人：{selected.submitter} · {dt(selected.submitted_at, true)}<br />
                基于发布版本：{selected.base_version ? `V${selected.base_version}` : "首次发布"} · 修改说明：{selected.summary}
              </div>
              {presetDetail && (() => {
                const ver = (presetDetail.versions || []).find((v: any) => v.version === selected.candidate_version);
                const pl = ver?.payload || {};
                const comm = pl.commercial || {};
                const lines = pl.lines || [];
                return (
                  <div style={{ marginBottom: 12 }}>
                    <div className="kv" style={{ marginBottom: 8 }}>
                      <span>有效期</span><span>{comm.valid_days || 30} 天</span>
                      <span>交货期</span><span>{comm.delivery_terms || "—"}</span>
                      <span>付款方式</span><span>{comm.payment_terms || "—"}</span>
                      <span>质保期</span><span>{comm.warranty || "—"}</span>
                    </div>
                    {lines.length > 0 && (
                      <div className="tablewrap" style={{ maxHeight: 200 }}>
                        <table className="data">
                          <thead><tr><th>型号</th><th>产品名称</th><th>数量</th><th>含税单价</th></tr></thead>
                          <tbody>
                            {lines.map((ln: any, idx: number) => (
                              <tr key={idx}><td>{ln.model}</td><td>{ln.name}</td><td>{ln.qty} {ln.unit}</td><td>{ln.price_confirmed === false ? "待确认" : ln.unit_price}</td></tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                );
              })()}
              {isPending && (
                <div style={{ borderTop: "1px solid #e4e8ee", paddingTop: 10 }}>
                  {canPublish && (
                    <>
                      <Field label="审批意见 / 退回原因（必填，至少 6 字） *" full>
                        <textarea className="input textarea" style={{ minHeight: 70 }} value={reviewNote} onChange={(e) => setReviewNote(e.target.value)} placeholder="请填写审核意见或退回原因…" />
                      </Field>
                      <div className="actions" style={{ marginTop: 8 }}>
                        <button className="btn primary" disabled={busy || reviewNote.trim().length < 6} onClick={handleApprove}>批准并发布为正式版本</button>
                        <button className="btn warn" disabled={busy || reviewNote.trim().length < 6} onClick={handleReject}>退回修改</button>
                      </div>
                    </>
                  )}
                  {(selected.available_actions || []).includes("withdraw") && (
                    <button className="btn mini" style={{ marginTop: 8 }} disabled={busy} onClick={handleWithdraw}>撤回申请</button>
                  )}
                </div>
              )}
              {!isPending && selected.review_note && (
                <div className="notice" style={{ marginTop: 10 }}>审批结果（{selected.reviewed_by} · {dt(selected.reviewed_at, true)}）：{selected.review_note}</div>
              )}
            </>
          )}
        </div>
      </div>
    </>
  );
}
