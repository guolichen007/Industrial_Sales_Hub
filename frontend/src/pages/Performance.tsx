import { useState } from "react";
import { Link } from "react-router-dom";
import { api, del, downloadFile, dt, get, money, patch, post, qs } from "../api";
import { useAuth } from "../auth";
import { Chip, Field, Loading, Modal, PageHead, useForm, useLoad, useToast } from "../ui";
import { ImportModal } from "./Settings";
import { Attachments } from "./common";

function CasePhotos({ perf }: { perf: any }) {
  const { notify, fail } = useToast();
  const { can } = useAuth();
  const [list, reload] = useLoad(() => get<any[]>(`/case-photos/?performance=${perf.id}`), [perf.id]);
  const up = async (file?: File) => {
    if (!file) return;
    const fd = new FormData();
    fd.append("performance", String(perf.id));
    fd.append("caption", prompt("对外图片说明（可留空）") || "");
    fd.append("file", file);
    try {
      await api("/case-photos/", { form: fd });
      notify("已上传（已去除拍摄位置等元数据）；需负责人确认公开授权后才会出现在对外案例中");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const authorize = async (ph: any, on: boolean) => {
    const note = on ? prompt("公开授权依据（如：业主 2026-11 书面同意）") : "";
    if (on && !note) return;
    try {
      await patch(`/case-photos/${ph.id}/`, { authorized: on, authorization_note: note });
      reload();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <div className="formfield full">
      <label>案例照片（默认内部；负责人确认授权后才进入对外案例）</label>
      <div className="tagline">
        {(list || []).map((ph) => (
          <div key={ph.id} style={{ textAlign: "center" }}>
            <img src={`/api/case-photos/${ph.id}/image/`} alt={ph.caption} style={{ height: 64, borderRadius: 6 }} />
            <div className="micro">{ph.caption || "—"} · {ph.authorized ? `已授权（${ph.authorized_by_name}）` : "未授权"}</div>
            {can("case.withdraw") && <button className="btn mini" onClick={() => authorize(ph, !ph.authorized)}>{ph.authorized ? "撤销授权" : "确认公开授权"}</button>}
            <button className="btn mini" onClick={() => confirm("删除这张照片？") && del(`/case-photos/${ph.id}/`).then(reload).catch(fail)}>删除</button>
          </div>
        ))}
        <input type="file" accept="image/jpeg,image/png" onChange={(e) => up(e.target.files?.[0])} />
      </div>
    </div>
  );
}

function PerfForm({ initial, onClose, onSaved }: { initial?: any; onClose: () => void; onSaved: () => void }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const f = useForm({
    title: initial?.title || "", year: initial?.year || new Date().getFullYear(), region: initial?.region || "", industry: initial?.industry || "",
    product_summary: initial?.product_summary || "", machine_type: initial?.machine_type || "", host_maker: initial?.host_maker || "", owner_org: initial?.owner_org || "",
    investor: initial?.investor || "", internal_amount: initial?.internal_amount || "", public_summary: initial?.public_summary || "", remark: initial?.remark || "", customer_name: initial?.customer_name || "",
  });
  const [flags, setFlags] = useState({ publishable: !!initial?.publishable, public_name_authorized: !!initial?.public_name_authorized, public_customer_name_authorized: !!initial?.public_customer_name_authorized, public_project_name_authorized: !!initial?.public_project_name_authorized });
  const save = async () => {
    try {
      const body: any = { ...f.v, ...flags, internal_amount: f.v.internal_amount || null };
      if (!can("performance.see_amount") || initial?.source === "ORDER") delete body.internal_amount;
      if (initial) await patch(`/performances/${initial.id}/`, body);
      else await post("/performances/", body);
      notify(initial ? "已保存" : "已补录，状态为“待核实”，需负责人确认");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    }
  };
  return (
    <Modal wide title={initial ? "编辑业绩" : "手工补录历史业绩"} onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={!f.v.title} onClick={save}>保存</button></>}>
      <div className="fieldset">
        <Field label="业绩名称 *" full err={f.errs.title}><input className="input" {...f.bind("title")} /></Field>
        <Field label="年份 *" err={f.errs.year}><input className="input" {...f.bind("year")} /></Field>
        <Field label="地区"><input className="input" {...f.bind("region")} /></Field>
        <Field label="行业"><input className="input" {...f.bind("industry")} /></Field>
        <Field label="主机类型"><input className="input" {...f.bind("machine_type")} /></Field>
        <Field label="供货产品" full><input className="input" {...f.bind("product_summary")} /></Field>
        <Field label="主机厂（内部）"><input className="input" {...f.bind("host_maker")} /></Field>
        <Field label="业主"><input className="input" {...f.bind("owner_org")} /></Field>
        <Field label="投资方（内部）"><input className="input" {...f.bind("investor")} /></Field>
        {can("performance.see_amount") && <Field label="内部金额" err={f.errs.internal_amount} hint={initial?.source === "ORDER" ? "以合同/订单为准，不可在此修改" : undefined}><input className="input" {...f.bind("internal_amount")} disabled={initial?.source === "ORDER"} /></Field>}
        <Field label="公开简介（用于对外案例）" full><textarea className="input textarea" {...f.bind("public_summary")} /></Field>
        <Field label="实际客户名称（客户业绩表用）" full hint="订单业绩自动取自合同客户；手工补录请填真实值，不得用主机厂/业主冒充"><input className="input" {...f.bind("customer_name")} /></Field>
        <Field label="对外展示" full>
          <div className="tagline">
            <label className="chk"><input type="checkbox" checked={flags.publishable} onChange={(e) => setFlags({ ...flags, publishable: e.target.checked })} />允许作为对外案例</label>
            <label className="chk"><input type="checkbox" checked={flags.public_name_authorized} onChange={(e) => setFlags({ ...flags, public_name_authorized: e.target.checked })} />业主名称已获授权公开</label>
            <label className="chk"><input type="checkbox" checked={flags.public_customer_name_authorized} onChange={(e) => setFlags({ ...flags, public_customer_name_authorized: e.target.checked })} />客户名称已授权公开（客户业绩表）</label>
            <label className="chk"><input type="checkbox" checked={flags.public_project_name_authorized} onChange={(e) => setFlags({ ...flags, public_project_name_authorized: e.target.checked })} />项目名称已授权公开（客户业绩表）</label>
          </div>
        </Field>
        {can("performance.see_amount") && <Field label="内部备注" full><textarea className="input textarea" {...f.bind("remark")} /></Field>}
        {initial && initial.status === "CONFIRMED" && <DeliveryItems perf={initial} />}
        {initial && <CasePhotos perf={initial} />}
        {initial && can("performance.write") && <div className="formfield full"><Attachments ownerType="performance" ownerId={initial.id} canUpload title="业绩证明文件（内部，仅商务与负责人）" /></div>}
      </div>
    </Modal>
  );
}

export default function Performance() {
  const { can, me } = useAuth();
  const { notify, fail } = useToast();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [year, setYear] = useState("");
  const [exportStatus, setExportStatus] = useState("CONFIRMED"); // RC3 收口 D-6：内部 PDF 导出状态显式选择，默认仅已确认
  const [fx, setFx] = useState({ industry: "", machine_type: "", region: "", source: "", year_from: "", year_to: "" });
  const filters = { q, status, year, ...fx };
  const [facets] = useLoad(() => get<any>("/performances/facets/"), []);
  const [list, reload, loading, err, st] = useLoad(() => get<any[]>("/performances/" + qs(filters)), [q, status, year, fx.industry, fx.machine_type, fx.region, fx.source, fx.year_from, fx.year_to]);
  const [stats, reloadStats] = useLoad(() => get("/performances/stats/"), []);
  const [modal, setModal] = useState<any>(null);
  const refresh = () => (reload(), reloadStats());
  const act = async (p: any, a: "approve" | "revoke") => {
    let body = {};
    if (a === "revoke") {
      const reason = prompt("撤销原因（必填）");
      if (!reason) return;
      body = { reason };
    }
    try {
      await post(`/performances/${p.id}/${a}/`, body);
      notify(a === "approve" ? "业绩已确认" : "业绩已撤销（保留记录）");
      refresh();
    } catch (e) {
      fail(e);
    }
  };
  const seeAmt = can("performance.see_amount");
  return (
    <>
      <PageHead k="PERFORMANCE LEDGER" title="业绩台账" sub={seeAmt ? "订单确认自动生成 + 历史手工补录/导入（待核实→负责人确认）" : me!.role === "SALES" ? "我的业绩（按负责/参与归属授权，不含内部金额）" : "业绩安全视图（不含内部金额）"}>
        {can("performance.export") && <a className="btn" href={"/api/performances/export/" + qs(filters)} title={seeAmt ? "按当前筛选导出（含内部金额，导出写审计）" : "按当前筛选导出（不含内部金额）"}>导出 Excel</a>}
        {can("performance.export") && (
          <span className="rowactions">
            <select className="select" value={exportStatus} onChange={(e) => setExportStatus(e.target.value)} title="内部 PDF 导出哪些状态（与列表筛选分开）">
              <option value="CONFIRMED">PDF：仅已确认（默认）</option><option value="PENDING">PDF：仅待核实</option><option value="REVOKED">PDF：仅已撤销</option><option value="ALL">PDF：全部状态（含待核实/已撤销）</option>
            </select>
            <a className="btn" href={"/api/performances/export-pdf/" + qs({ ...filters, status: "", export_status: exportStatus })} title="按当前筛选（不含列表“状态”）+ 所选导出状态导出内部安全版 PDF（无金额/合同号/内部备注，带“禁止外发”水印；不是对外案例）">导出内部 PDF</a>
          </span>
        )}
        {can("import.run") && <button className="btn" onClick={() => setModal("import")}>Excel 导入历史业绩</button>}
        {can("performance.customer_export") && <button className="btn" onClick={() => setModal("customer-export")} title="对外六字段（客户/项目/主机类型/产品类型/数量/交付时间）PDF 与 Excel；仅已授权且交付完整的记录">客户业绩表导出</button>}
        {can("performance.write") && <button className="btn primary" onClick={() => setModal("new")}>+ 手工补录</button>}
      </PageHead>
      {stats && (
        <div className="grid cols4" style={{ marginBottom: 18 }}>
          <div className="card kpi"><div className="orb" /><div className="label">已确认业绩</div><div className="value">{stats.confirmed}</div></div>
          <div className="card kpi"><div className="orb" /><div className="label">待核实</div><div className="value">{stats.pending}</div></div>
          {seeAmt && <div className="card kpi"><div className="orb" /><div className="label">已确认金额合计</div><div className="value" style={{ fontSize: 22 }}>{money(stats.amount_total)}</div><div className="delta">内部数据 · 不进入对外案例</div></div>}
          <div className="card kpi"><div className="orb" /><div className="label">年度分布</div><div className="micro" style={{ marginTop: 10 }}>{Object.entries(stats.by_year).map(([y, v]: any) => `${y}: ${v.count}`).join("　") || "—"}</div></div>
        </div>
      )}
      <div className="toolbar">
        <input className="input" placeholder="搜索名称、产品、地区、主机厂、业主" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部状态</option><option value="PENDING">待核实</option><option value="CONFIRMED">已确认</option><option value="REVOKED">已撤销</option></select>
        <input className="input" style={{ width: 90 }} placeholder="年份" value={year} onChange={(e) => setYear(e.target.value)} />
        <input className="input" style={{ width: 90 }} placeholder="起始年" value={fx.year_from} onChange={(e) => setFx({ ...fx, year_from: e.target.value.replace(/\D/g, "") })} />
        <input className="input" style={{ width: 90 }} placeholder="截止年" value={fx.year_to} onChange={(e) => setFx({ ...fx, year_to: e.target.value.replace(/\D/g, "") })} />
        <select className="select" value={fx.industry} onChange={(e) => setFx({ ...fx, industry: e.target.value })}><option value="">全部行业</option>{(facets?.industry || []).map((x: string) => <option key={x}>{x}</option>)}</select>
        <select className="select" value={fx.machine_type} onChange={(e) => setFx({ ...fx, machine_type: e.target.value })}><option value="">全部主机类型</option>{(facets?.machine_type || []).map((x: string) => <option key={x}>{x}</option>)}</select>
        <select className="select" value={fx.region} onChange={(e) => setFx({ ...fx, region: e.target.value })}><option value="">全部地区</option>{(facets?.region || []).map((x: string) => <option key={x}>{x}</option>)}</select>
        <select className="select" value={fx.source} onChange={(e) => setFx({ ...fx, source: e.target.value })}><option value="">全部来源</option><option value="ORDER">订单确认</option><option value="MANUAL">手工补录</option><option value="IMPORT">Excel 导入</option></select>
      </div>
      <div className="card">
        {loading && !list ? <Loading err={err} status={st} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>业绩名称</th><th>年份</th><th>地区 · 行业</th><th>供货产品</th><th>主机</th><th>来源</th>{seeAmt && <th className="right">内部金额</th>}<th>状态</th><th>对外</th><th /></tr></thead>
              <tbody>
                {(list || []).map((p) => (
                  <tr key={p.id}>
                    <td><b>{p.title}</b>{p.project && <div className="micro"><Link to={`/projects/${p.project}`}>{p.project_name}</Link></div>}
                      <div className="micro">{p.created_by_name && `录入：${p.created_by_name} ${dt(p.created_at, true)}`}{p.updated_by_name && ` ｜ 修改：${p.updated_by_name} ${dt(p.updated_at, true)}`}</div></td>
                    <td>{p.year}</td><td>{[p.region, p.industry].filter(Boolean).join(" · ") || "—"}</td><td>{p.product_summary || "—"}</td><td>{p.machine_type || "—"}</td>
                    <td className="micro">{p.source_label}{p.order_ref && <div>{p.order_ref}</div>}</td>
                    {seeAmt && <td className="right num">{money(p.internal_amount)}</td>}
                    <td><Chip s={p.status_label} /></td>
                    <td>{p.publishable ? <span className="chip">可公开</span> : <span className="chip gray">内部</span>}</td>
                    <td className="rowactions">
                      {can("performance.write") && p.status !== "REVOKED" && <button className="btn mini" onClick={() => setModal(p)}>编辑</button>}
                      {p.source === "ORDER" && p.status === "CONFIRMED" && can("performance.approve") && <span className="micro" title="订单业绩请在“项目执行 → 合同/订单确认”中撤销">经订单撤销</span>}
                      {can("performance.approve") && p.status === "PENDING" && <button className="btn mini primary" onClick={() => act(p, "approve")}>确认</button>}
                      {can("performance.approve") && p.status === "CONFIRMED" && p.source !== "ORDER" && <button className="btn mini warn" onClick={() => act(p, "revoke")}>撤销</button>}
                    </td>
                  </tr>
                ))}
                {list && list.length === 0 && <tr><td colSpan={10} className="empty-cell">暂无业绩</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {modal === "import" && <ImportModal kind="performances" onClose={() => setModal(null)} onDone={refresh} />}
      {modal === "customer-export" && <CustomerExportModal onClose={() => setModal(null)} />}
      {modal && modal !== "import" && modal !== "customer-export" && <PerfForm initial={modal === "new" ? undefined : modal} onClose={() => setModal(null)} onSaved={() => (setModal(null), refresh())} />}
    </>
  );
}

function DeliveryItems({ perf }: { perf: any }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [items, reload, loading, err] = useLoad(() => get<any[]>(`/performance-items/?performance=${perf.id}`), [perf.id]);
  const [adding, setAdding] = useState(false);
  const nf = useForm({ supply_type: "", name: "", qty: "1", unit: "台", actual_delivery_date: "" });
  const add = async () => {
    try {
      await post("/performance-items/", { performance: perf.id, supply_type: nf.v.supply_type, name: nf.v.name, qty: nf.v.qty, unit: nf.v.unit, actual_delivery_date: nf.v.actual_delivery_date || null });
      notify("交付明细已登记");
      setAdding(false);
      reload();
    } catch (e) {
      nf.catchErr(e);
      fail(e);
    }
  };
  const upd = async (it: any, field: string, value: string) => {
    try {
      await patch(`/performance-items/${it.id}/`, { [field]: value });
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const upQty = async (it: any) => {
    const v = prompt(`实际交付数量（确认供货 ${it.source_qty || "—"}${it.unit}；超出需受控理由）`, it.qty);
    if (v === null) return;
    try {
      await patch(`/performance-items/${it.id}/`, { qty: v });
      notify("数量已更新");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const remove = async (it: any) => {
    if (!confirm("删除该交付行？")) return;
    try {
      await del(`/performance-items/${it.id}/`);
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const editable = can("performance.write");
  return (
    <div className="formfield full">
      <label>实际交付明细（客户业绩表六字段来源；交付日期在履约完成时补录）</label>
      {loading && !items ? <Loading err={err} /> : (
        <div className="tablewrap" style={{ maxHeight: 220 }}>
          <table className="data">
            <thead><tr><th>产品类型</th><th>名称/型号</th><th className="right">数量</th><th>单位</th><th>实际交付日期</th><th /></tr></thead>
            <tbody>
              {(items || []).map((it: any) => (
                <tr key={it.id}>
                  <td>{it.supply_type || "—"}</td><td className="micro">{it.name || "—"}{it.model ? ` / ${it.model}` : ""}</td>
                  <td className="right">{it.qty}</td><td>{it.unit}</td>
                  <td>{editable && perf.status === "CONFIRMED" ? <input className="input" type="date" value={it.actual_delivery_date || ""} onChange={(e) => upd(it, "actual_delivery_date", e.target.value)} /> : (it.actual_delivery_date ? dt(it.actual_delivery_date) : <span className="micro" style={{ color: "#b55c5c" }}>待补齐</span>)}</td>
                  <td className="rowactions">
                    {editable && perf.status === "CONFIRMED" && <button className="btn mini" onClick={() => upQty(it)}>改数量</button>}
                    {editable && can("performance.see_amount") && <button className="btn mini warn" onClick={() => remove(it)}>删</button>}
                  </td>
                </tr>
              ))}
              {editable && perf.status === "CONFIRMED" && (adding ? (
                <tr>
                  <td><input className="input" {...nf.bind("supply_type")} placeholder="产品类型" /></td>
                  <td><input className="input" {...nf.bind("name")} placeholder="名称" /></td>
                  <td><input className="input" style={{ width: 70 }} {...nf.bind("qty")} /></td>
                  <td><input className="input" style={{ width: 60 }} {...nf.bind("unit")} /></td>
                  <td><input className="input" type="date" {...nf.bind("actual_delivery_date")} /></td>
                  <td className="rowactions"><button className="btn mini primary" disabled={!nf.v.name} onClick={add}>保存</button><button className="btn mini" onClick={() => setAdding(false)}>取消</button></td>
                </tr>
              ) : <tr><td colSpan={6}><button className="btn mini" onClick={() => setAdding(true)}>+ 登记交付行</button></td></tr>)}
              {items && items.length === 0 && <tr><td colSpan={6} className="empty-cell">暂无交付明细（订单确认自动复制供货行，交付日期待补录）</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CustomerExportModal({ onClose }: { onClose: () => void }) {
  const { notify, fail } = useToast();
  const [rows, setRows] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const f = useForm({ customer: "", project: "", machine_type: "", supply_type: "", date_from: "", date_to: "" });
  const preview = async () => {
    setBusy(true);
    try {
      const r = await post("/performances/customer-export/preview/", { ...f.v, project: f.v.project || undefined });
      setRows(r);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const export_ = async (kind: "pdf" | "xlsx") => {
    setBusy(true);
    try {
      await downloadFile(`/performances/customer-export/${kind}/`, { ...f.v, project: f.v.project || undefined }, `客户业绩表-${kind === "pdf" ? "pdf" : "xlsx"}`);
      notify("已导出（固定六字段：客户/项目/主机类型/产品类型/数量/交付时间，无金额与内部信息）");
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal wide title="客户业绩表导出（对外六字段）" onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>关闭</button>
        <button className="btn" disabled={busy} onClick={preview}>预览合格行</button>
        <button className="btn primary" disabled={busy} onClick={() => export_("pdf")}>导出 PDF</button>
        <button className="btn primary" disabled={busy} onClick={() => export_("xlsx")}>导出 Excel</button></>}>
      <div className="notice" style={{ marginBottom: 14 }}>
        仅导出「已确认 + 客户/项目名称均已授权公开 + 实际交付日期齐备」的记录；未授权或待补齐记录不进入对外文件。数量为实际交付数量，交付时间为实际交付日期。
      </div>
      <div className="fieldset">
        <div className="grid2">
          <Field label="客户（含）"><input className="input" {...f.bind("customer")} /></Field>
          <Field label="主机类型（含）"><input className="input" {...f.bind("machine_type")} /></Field>
          <Field label="产品类型（含）"><input className="input" {...f.bind("supply_type")} /></Field>
          <Field label="项目 ID（可选）"><input className="input" {...f.bind("project")} /></Field>
          <Field label="交付日期起"><input className="input" type="date" {...f.bind("date_from")} /></Field>
          <Field label="交付日期止"><input className="input" type="date" {...f.bind("date_to")} /></Field>
        </div>
      </div>
      {rows && (
        <div className="tablewrap" style={{ maxHeight: 300 }}>
          <div className="micro" style={{ marginBottom: 6 }}>{rows.scope_note}（预览最多 50 行）</div>
          <table className="data">
            <thead><tr><th>客户名称</th><th>项目名称</th><th>主机类型</th><th>产品类型</th><th>数量</th><th>交付时间</th></tr></thead>
            <tbody>
              {rows.rows.map((r: any, i: number) => <tr key={i}><td>{r.customer_name}</td><td>{r.project_name}</td><td>{r.machine_type}</td><td>{r.supply_type}</td><td>{r.qty} {r.unit}</td><td>{r.delivery_date}</td></tr>)}
              {rows.rows.length === 0 && <tr><td colSpan={6} className="empty-cell">暂无合格行</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </Modal>
  );
}
