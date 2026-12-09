import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { dt, get, post } from "../api";
import { useAuth } from "../auth";
import { Chip, Field, Loading, PageHead, useLoad, useToast } from "../ui";

function getCsrfToken(): string {
  const m = document.cookie.match(/csrftoken=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

async function fetchPreviewPdf(crId: number, kind: "quote" | "contract" = "quote", sourceRevisionId?: number): Promise<{ url: string; pdfSha: string }> {
  const endpoint = kind === "contract" ? "contract-preview" : "preview";
  const resp = await fetch(`/api/legal-entity-change-requests/${crId}/${endpoint}/`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
    body: JSON.stringify(kind === "quote" && sourceRevisionId ? { source_revision_id: sourceRevisionId } : {}),
  });
  if (!resp.ok) {
    let msg = kind === "contract" ? "合同预览生成失败" : "预览生成失败";
    try {
      const d = await resp.json();
      msg = d.message || msg;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  const pdfSha = resp.headers.get("X-Preview-Pdf-Sha256") || "";
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  return { url, pdfSha };
}

const COMM_FIELDS: [string, string][] = [
  ["valid_days", "有效期（天）"],
  ["delivery_terms", "交货期"],
  ["payment_terms", "付款方式"],
  ["warranty", "质保期"],
  ["host_qty", "整单台数"],
  ["host_label", "整单单位"],
  ["terms", "商务条款"],
];

function PresetDiffView({ presetDetail, candidateVersion, baseVersion }: { presetDetail: any; candidateVersion: number; baseVersion: number | null }) {
  const versions: any[] = presetDetail?.versions || [];
  const cand = versions.find((v) => v.version === candidateVersion);
  const baseVerNum = baseVersion ?? (presetDetail?.published_version !== candidateVersion ? presetDetail?.published_version : null);
  const base = baseVerNum ? versions.find((v) => v.version === baseVerNum) : null;
  const candPl = cand?.payload || {};
  const basePl = base?.payload || {};
  const candComm = candPl.commercial || {};
  const baseComm = basePl.commercial || {};
  const candLines: any[] = candPl.lines || [];
  const baseLines: any[] = basePl.lines || [];

  const commDiffs = COMM_FIELDS.map(([k, label]) => {
    const before = base ? String(baseComm[k] ?? "") : "";
    const after = String(candComm[k] ?? "");
    return { key: k, label, before, after, changed: !base || before !== after };
  }).filter((d) => d.changed);

  const normParams = (p: any) => JSON.stringify(Array.isArray(p) ? p : []);
  const normKeys = (k: any) => JSON.stringify(Array.isArray(k) ? k : []);
  const fmtPrice = (ln: any) => (ln.price_confirmed === false ? "待确认" : String(ln.unit_price ?? ""));
  const fmtQty = (ln: any) => {
    const m = ln.multiplier !== undefined && ln.multiplier !== null && String(ln.multiplier) !== "1" && String(ln.multiplier) !== "1.00" ? ` × 乘数 ${ln.multiplier}` : "";
    return `${ln.qty}${m} ${ln.unit || ""}`.trim();
  };

  const lineKey = (ln: any, idx: number) => `${ln.model || ""}::${ln.name || ""}::${idx}`;
  const maxLen = Math.max(baseLines.length, candLines.length);
  const lineDiffs: { tag: string; cls: string; before?: any; after?: any; changes: string[]; key: string }[] = [];
  for (let i = 0; i < maxLen; i++) {
    const b = baseLines[i];
    const a = candLines[i];
    if (!b && a) {
      const pCount = Array.isArray(a.params) ? a.params.length : 0;
      lineDiffs.push({ tag: "新增", cls: "", after: a, changes: [`+${a.model} ${a.name} (${fmtQty(a)}) @ ${fmtPrice(a)}${pCount ? ` · 参数${pCount}项` : ""}`], key: lineKey(a, i) });
    } else if (b && !a) {
      lineDiffs.push({ tag: "删除", cls: "red", before: b, changes: [`-${b.model} ${b.name} (${fmtQty(b)}) @ ${fmtPrice(b)}`], key: lineKey(b, i) });
    } else if (b && a) {
      const ch: string[] = [];
      if (b.model !== a.model) ch.push(`型号: ${b.model} → ${a.model}`);
      if (b.name !== a.name) ch.push(`名称: ${b.name} → ${a.name}`);
      if ((b.supply_type || "") !== (a.supply_type || "")) ch.push(`供货类型: ${b.supply_type || "—"} → ${a.supply_type || "—"}`);
      if ((b.brand || "") !== (a.brand || "")) ch.push(`品牌: ${b.brand || "—"} → ${a.brand || "—"}`);
      if (String(b.qty) !== String(a.qty)) ch.push(`数量: ${b.qty} → ${a.qty}`);
      if (String(b.multiplier ?? "1") !== String(a.multiplier ?? "1")) ch.push(`乘数: ${b.multiplier ?? "1"} → ${a.multiplier ?? "1"}`);
      if (b.unit !== a.unit) ch.push(`单位: ${b.unit} → ${a.unit}`);
      if (String(b.unit_price) !== String(a.unit_price)) ch.push(`含税单价: ${b.unit_price} → ${a.unit_price}`);
      if (Boolean(b.price_confirmed ?? true) !== Boolean(a.price_confirmed ?? true)) {
        ch.push(`价格确认: ${(b.price_confirmed ?? true) ? "已确认" : "待确认"} → ${(a.price_confirmed ?? true) ? "已确认" : "待确认"}`);
      }
      if (String(b.tax_rate) !== String(a.tax_rate)) ch.push(`税率: ${b.tax_rate} → ${a.tax_rate}`);
      if ((b.description || "") !== (a.description || "")) ch.push("技术说明已变更");
      if (normParams(b.params) !== normParams(a.params)) {
        ch.push(`技术参数变更 (${(b.params || []).length}项 → ${(a.params || []).length}项)`);
      }
      if (normKeys(b.visible_param_keys) !== normKeys(a.visible_param_keys)) {
        ch.push("可见参数列配置已变更");
      }
      if (ch.length) {
        lineDiffs.push({ tag: "修改", cls: "amber", before: b, after: a, changes: ch, key: lineKey(a, i) });
      } else {
        lineDiffs.push({ tag: "未变", cls: "gray", before: b, after: a, changes: [], key: lineKey(a, i) });
      }
    }
  }

  return (
    <div style={{ marginBottom: 12 }}>
      <div className="notice" style={{ marginBottom: 10 }}>
        版本对比：基础正式版本 <b>{base ? `V${base.version}` : "无（首次发布）"}</b> → 候选版本 <b>V{candidateVersion}</b>
        {cand?.change_note && <div>变更说明：{cand.change_note}</div>}
      </div>
      <h3 style={{ fontSize: 13, marginBottom: 6 }}>商务条款差异（{commDiffs.length} 项变化）</h3>
      <div className="tablewrap" style={{ marginBottom: 10 }}>
        <table className="data">
          <thead><tr><th>商务项</th><th>基础版本（{base ? `V${base.version}` : "无"}）</th><th>候选版本（V{candidateVersion}）</th></tr></thead>
          <tbody>
            {commDiffs.map((d) => (
              <tr key={d.key}>
                <td><b>{d.label}</b></td>
                <td className="micro" style={{ whiteSpace: "pre-wrap", maxWidth: 180 }}>{d.before || "—"}</td>
                <td className="micro" style={{ whiteSpace: "pre-wrap", maxWidth: 180, color: "#1d5fa7" }}>{d.after || "—"}</td>
              </tr>
            ))}
            {commDiffs.length === 0 && <tr><td colSpan={3} className="empty-cell">商务条款与基础版本一致</td></tr>}
          </tbody>
        </table>
      </div>
      {(candLines.length > 0 || baseLines.length > 0) && (
        <>
          <h3 style={{ fontSize: 13, marginBottom: 6 }}>产品行差异（基础 {baseLines.length} 行 → 候选 {candLines.length} 行）</h3>
          <div className="tablewrap" style={{ maxHeight: 220 }}>
            <table className="data">
              <thead><tr><th>变化</th><th>型号 / 名称</th><th>数量 / 单位</th><th>含税单价 / 税率</th><th>变化详情</th></tr></thead>
              <tbody>
                {lineDiffs.map((d) => {
                  const row = d.after || d.before;
                  return (
                    <tr key={d.key}>
                      <td><Chip s={d.tag} cls={d.cls} /></td>
                      <td><b>{row.model}</b><div className="micro">{row.name}{row.supply_type ? ` · ${row.supply_type}` : ""}</div></td>
                      <td className="micro">{fmtQty(row)}</td>
                      <td className="micro">{fmtPrice(row)} / {row.tax_rate}</td>
                      <td className="micro" style={{ whiteSpace: "normal", color: d.changes.length ? "#1d5fa7" : undefined }}>{d.changes.length ? d.changes.join("；") : "无变化"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

export default function TemplateApprovals() {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [sp] = useSearchParams();
  const initScope = sp.get("scope");
  const [scope, setScope] = useState<"pending" | "mine" | "processed">(
    initScope === "mine" || initScope === "processed" ? initScope : "pending",
  );
  const [rows, reload, loading, err] = useLoad(() => get<any[]>(`/template-approvals/?scope=${scope}`), [scope]);
  const [selected, setSelected] = useState<any>(null);
  const [crDetail, setCrDetail] = useState<any>(null);
  const [presetDetail, setPresetDetail] = useState<any>(null);
  const [previewState, setPreviewState] = useState<{ crId: number; url: string; pdfSha: string } | null>(null);
  const [contractPreviewState, setContractPreviewState] = useState<{ crId: number; url: string; pdfSha: string } | null>(null);
  const [reviewNote, setReviewNote] = useState("");
  const [busy, setBusy] = useState(false);

  const activeKeyRef = useRef<string>("");
  const reqSeqRef = useRef<number>(0);

  const rowKey = (row: any) => (row ? `${row.type}-${row.id}` : "");

  const clearPreview = () => {
    setPreviewState((old) => {
      if (old?.url) URL.revokeObjectURL(old.url);
      return null;
    });
    setContractPreviewState((old) => {
      if (old?.url) URL.revokeObjectURL(old.url);
      return null;
    });
  };

  useEffect(() => () => { if (previewState?.url) URL.revokeObjectURL(previewState.url); }, [previewState?.url]);
  useEffect(() => () => { if (contractPreviewState?.url) URL.revokeObjectURL(contractPreviewState.url); }, [contractPreviewState?.url]);

  const pickRow = async (row: any) => {
    const key = rowKey(row);
    activeKeyRef.current = key;
    const seq = ++reqSeqRef.current;
    clearPreview();
    setSelected(row);
    setReviewNote("");
    setCrDetail(null);
    setPresetDetail(null);
    try {
      if (row.type === "LEGAL_ENTITY_CHANGE") {
        const d = await get(`/legal-entity-change-requests/${row.id}/`);
        if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
        setCrDetail(d);
      } else {
        const d = await get(`/quote-presets/${row.preset_id}/`);
        if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
        setPresetDetail(d);
      }
    } catch (e) {
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      fail(e);
    }
  };

  const refreshSelected = async (row: any, expectedKey: string, expectedSeq: number) => {
    reload();
    if (!row) return;
    if (row.type === "LEGAL_ENTITY_CHANGE") {
      const d = await get(`/legal-entity-change-requests/${row.id}/`).catch(() => null);
      if (activeKeyRef.current !== expectedKey || reqSeqRef.current !== expectedSeq) return;
      setCrDetail(d);
    } else {
      const d = await get(`/quote-presets/${row.preset_id}/`).catch(() => null);
      if (activeKeyRef.current !== expectedKey || reqSeqRef.current !== expectedSeq) return;
      setPresetDetail(d);
    }
  };

  const handleLoadPreview = async () => {
    if (!selected || selected.type !== "LEGAL_ENTITY_CHANGE") return;
    const targetRow = selected;
    const key = rowKey(targetRow);
    const seq = ++reqSeqRef.current;
    setBusy(true);
    try {
      setPreviewState((old) => { if (old?.url) URL.revokeObjectURL(old.url); return null; });
      const { url, pdfSha } = await fetchPreviewPdf(targetRow.id, "quote");
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) {
        URL.revokeObjectURL(url);
        return;
      }
      setPreviewState({ crId: targetRow.id, url, pdfSha });
      notify("候选报价 PDF 已在页面内加载，请核对内容后点击“确认已核对当前候选 PDF”");
      await refreshSelected(targetRow, key, seq);
    } catch (e) {
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      fail(e);
    } finally {
      if (activeKeyRef.current === key && reqSeqRef.current === seq) setBusy(false);
    }
  };

  const handleConfirmPreview = async () => {
    if (!selected || selected.type !== "LEGAL_ENTITY_CHANGE") return;
    if (!previewState || previewState.crId !== selected.id || !previewState.pdfSha) {
      fail(new Error("请先加载当前申请的候选报价 PDF 预览"));
      return;
    }
    const targetRow = selected;
    const key = rowKey(targetRow);
    const seq = ++reqSeqRef.current;
    setBusy(true);
    try {
      const updated = await post(`/legal-entity-change-requests/${targetRow.id}/preview-confirm/`, { preview_pdf_sha256: previewState.pdfSha });
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      setCrDetail(updated);
      reload();
      notify("已确认核对当前候选报价 PDF");
    } catch (e) {
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      fail(e);
    } finally {
      if (activeKeyRef.current === key && reqSeqRef.current === seq) setBusy(false);
    }
  };

  const handleLoadContractPreview = async () => {
    if (!selected || selected.type !== "LEGAL_ENTITY_CHANGE") return;
    const targetRow = selected;
    const key = rowKey(targetRow);
    const seq = ++reqSeqRef.current;
    setBusy(true);
    try {
      setContractPreviewState((old) => { if (old?.url) URL.revokeObjectURL(old.url); return null; });
      const { url, pdfSha } = await fetchPreviewPdf(targetRow.id, "contract");
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) {
        URL.revokeObjectURL(url);
        return;
      }
      setContractPreviewState({ crId: targetRow.id, url, pdfSha });
      notify("候选合同 PDF 已在页面内加载，请核对主体与账户信息后点击“确认已核对当前候选合同 PDF”");
      await refreshSelected(targetRow, key, seq);
    } catch (e) {
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      fail(e);
    } finally {
      if (activeKeyRef.current === key && reqSeqRef.current === seq) setBusy(false);
    }
  };

  const handleConfirmContractPreview = async () => {
    if (!selected || selected.type !== "LEGAL_ENTITY_CHANGE") return;
    if (!contractPreviewState || contractPreviewState.crId !== selected.id || !contractPreviewState.pdfSha) {
      fail(new Error("请先加载当前申请的候选合同 PDF 预览"));
      return;
    }
    const targetRow = selected;
    const key = rowKey(targetRow);
    const seq = ++reqSeqRef.current;
    setBusy(true);
    try {
      const updated = await post(`/legal-entity-change-requests/${targetRow.id}/contract-preview-confirm/`, { preview_pdf_sha256: contractPreviewState.pdfSha });
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      setCrDetail(updated);
      reload();
      notify("已确认核对当前候选合同 PDF");
    } catch (e) {
      if (activeKeyRef.current !== key || reqSeqRef.current !== seq) return;
      fail(e);
    } finally {
      if (activeKeyRef.current === key && reqSeqRef.current === seq) setBusy(false);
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
      clearPreview();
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
      clearPreview();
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
      clearPreview();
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
  const crMatches = selected?.type === "LEGAL_ENTITY_CHANGE" && crDetail?.id === selected.id;
  const presetMatches = selected?.type === "QUOTE_PRESET_VERSION" && presetDetail?.id === selected.preset_id;
  const activePreviewUrl = crMatches && previewState && previewState.crId === selected.id ? previewState.url : "";
  const activeContractPreviewUrl = crMatches && contractPreviewState && contractPreviewState.crId === selected.id ? contractPreviewState.url : "";
  const crPreviewConfirmed = crMatches && !!crDetail?.preview_valid_for_me;
  const crAffectsContract = crMatches && !!crDetail?.affects_contract;
  const crContractPreviewConfirmed = crMatches && !!crDetail?.contract_preview_valid_for_me;
  const crReadyToApprove = crMatches && crPreviewConfirmed && (!crAffectsContract || crContractPreviewConfirmed);

  const resetSelection = () => {
    activeKeyRef.current = "";
    reqSeqRef.current += 1;
    setSelected(null);
    setCrDetail(null);
    setPresetDetail(null);
    clearPreview();
  };

  return (
    <>
      <PageHead k="TEMPLATE APPROVALS" title="模板审批中心" sub="统一审核团队报价模板发布申请与三家公司正式模板/主体配置变更申请；负责人须在页面内预览并确认核对候选 PDF 后方可批准生效。" />
      <div className="tabbar" style={{ marginBottom: 14 }}>
        <button className={"tab" + (scope === "pending" ? " active" : "")} onClick={() => { setScope("pending"); resetSelection(); }}>待审批</button>
        <button className={"tab" + (scope === "mine" ? " active" : "")} onClick={() => { setScope("mine"); resetSelection(); }}>我的提交</button>
        <button className={"tab" + (scope === "processed" ? " active" : "")} onClick={() => { setScope("processed"); resetSelection(); }}>已处理历史</button>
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
            <div className="sub">请从左侧选择一条模板申请查看前后差异、内嵌候选 PDF 预览并执行审核。</div>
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
              {crMatches ? (
                <>
                  <h3 style={{ fontSize: 13, marginBottom: 6 }}>变更字段前后差异（共 {(crDetail.diffs || []).length} 项）</h3>
                  <div className="tablewrap" style={{ maxHeight: 220, marginBottom: 12 }}>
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
                  <div className="actions" style={{ marginBottom: 10, flexWrap: "wrap" }}>
                    <button className="btn soft" disabled={busy} onClick={handleLoadPreview}>加载内嵌候选 PDF 预览</button>
                    {activePreviewUrl && <a className="btn mini" href={activePreviewUrl} target="_blank" rel="noopener noreferrer">新窗口查看</a>}
                    {canPublish && isPending && activePreviewUrl && !crPreviewConfirmed && (
                      <button className="btn primary" disabled={busy} onClick={handleConfirmPreview}>确认已核对当前候选 PDF</button>
                    )}
                    {crPreviewConfirmed ? <span className="chip">✔ 本人已确认核对当前候选 PDF</span> : <span className="chip amber">批准前须先加载并确认核对当前候选 PDF</span>}
                  </div>
                  {activePreviewUrl && (
                    <div style={{ marginBottom: 12 }}>
                      <iframe
                        src={activePreviewUrl}
                        title="候选 PDF 预览"
                        style={{ width: "100%", height: 460, border: "1px solid #cbd5e1", borderRadius: 6 }}
                      />
                    </div>
                  )}
                  {crAffectsContract && (
                    <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px dashed #cbd5e1" }}>
                      <div className="actions" style={{ marginBottom: 10, flexWrap: "wrap" }}>
                        <button className="btn soft" disabled={busy} onClick={handleLoadContractPreview}>加载内嵌候选合同 PDF 预览</button>
                        {activeContractPreviewUrl && <a className="btn mini" href={activeContractPreviewUrl} target="_blank" rel="noopener noreferrer">新窗口查看合同</a>}
                        {canPublish && isPending && activeContractPreviewUrl && !crContractPreviewConfirmed && (
                          <button className="btn primary" disabled={busy} onClick={handleConfirmContractPreview}>确认已核对当前候选合同 PDF</button>
                        )}
                        {crContractPreviewConfirmed ? <span className="chip">✔ 本人已确认核对当前候选合同 PDF</span> : <span className="chip amber">涉及合同主体字段：批准前须同步核对候选合同 PDF</span>}
                      </div>
                      {activeContractPreviewUrl && (
                        <div style={{ marginBottom: 12 }}>
                          <iframe
                            src={activeContractPreviewUrl}
                            title="候选合同 PDF 预览"
                            style={{ width: "100%", height: 420, border: "1px solid #cbd5e1", borderRadius: 6 }}
                          />
                        </div>
                      )}
                    </div>
                  )}
                </>
              ) : (
                <div className="sub" style={{ marginBottom: 10 }}>正在加载当前申请详情…</div>
              )}
              {isPending && (
                <div style={{ borderTop: "1px solid #e4e8ee", paddingTop: 10 }}>
                  {canPublish && (
                    <>
                      <Field label="审批意见 / 退回原因（必填，至少 6 字） *" full>
                        <textarea className="input textarea" style={{ minHeight: 70 }} value={reviewNote} onChange={(e) => setReviewNote(e.target.value)} placeholder="请填写核对结果或退回原因…" />
                      </Field>
                      <div className="actions" style={{ marginTop: 8 }}>
                        <button className="btn primary" disabled={busy || !crReadyToApprove || reviewNote.trim().length < 6} onClick={handleApprove}>批准生效并自动签收</button>
                        <button className="btn warn" disabled={busy || !crMatches || reviewNote.trim().length < 6} onClick={handleReject}>退回修改</button>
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
              {presetMatches ? (
                <PresetDiffView
                  presetDetail={presetDetail}
                  candidateVersion={selected.candidate_version}
                  baseVersion={selected.base_version}
                />
              ) : (
                <div className="sub" style={{ marginBottom: 10 }}>正在加载团队模板版本对比…</div>
              )}
              {isPending && (
                <div style={{ borderTop: "1px solid #e4e8ee", paddingTop: 10 }}>
                  {canPublish && (
                    <>
                      <Field label="审批意见 / 退回原因（必填，至少 6 字） *" full>
                        <textarea className="input textarea" style={{ minHeight: 70 }} value={reviewNote} onChange={(e) => setReviewNote(e.target.value)} placeholder="请填写审核意见或退回原因…" />
                      </Field>
                      <div className="actions" style={{ marginTop: 8 }}>
                        <button className="btn primary" disabled={busy || !presetMatches || reviewNote.trim().length < 6} onClick={handleApprove}>批准并发布为正式版本</button>
                        <button className="btn warn" disabled={busy || !presetMatches || reviewNote.trim().length < 6} onClick={handleReject}>退回修改</button>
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
