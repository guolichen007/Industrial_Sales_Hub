import { useState } from "react";
import { Link } from "react-router-dom";
import { api, del, downloadFile, dt, get, money, patch, post, qs } from "../api";
import { useAuth } from "../auth";
import ComboSelect, { refreshBusinessOptions } from "../ComboSelect";
import { Chip, Field, Loading, Modal, PageHead, useForm, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";
import { ImportModal } from "./Settings";
import { Attachments } from "./common";

const EXPORT_COL_OPTIONS = [
  { key: "customer_name", label: "客户名称" },
  { key: "project_name", label: "项目名称" },
  { key: "machine_type", label: "主机类型" },
  { key: "supply_type", label: "产品类型" },
  { key: "qty", label: "数量" },
  { key: "delivery_date", label: "交付日期" },
];
const DEFAULT_EXPORT_COLS = ["customer_name", "project_name", "machine_type", "supply_type", "delivery_date"];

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
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [pickedProj, setPickedProj] = useState<any>(initial?.project ? { id: initial.project, name: initial.project_name } : null);
  const [partyCands, setPartyCands] = useState<{ host_makers: any[]; owner_orgs: any[]; investors: any[] }>({ host_makers: [], owner_orgs: [], investors: [] });
  const f = useForm<any>({
    project: initial?.project || "",
    legal_entity: initial?.legal_entity || "",
    title: initial?.title || initial?.project_name || "",
    signed_on: initial?.signed_on || initial?.contract_signed_on || "",
    year: initial?.year || new Date().getFullYear(),
    region: initial?.region || "",
    industry: initial?.industry || "",
    product_summary: initial?.product_summary || "",
    machine_type: initial?.machine_type || "",
    host_maker: initial?.host_maker || "",
    owner_org: initial?.owner_org || "",
    investor: initial?.investor || "",
    sales_owner: initial?.sales_owner || "",
    internal_amount: initial?.internal_amount || "",
    public_summary: initial?.public_summary || "",
    remark: initial?.remark || "",
    customer_name: initial?.customer_name || "",
  });
  const [flags, setFlags] = useState({
    publishable: !!initial?.publishable,
    public_name_authorized: !!initial?.public_name_authorized,
    public_customer_name_authorized: !!initial?.public_customer_name_authorized,
    public_project_name_authorized: !!initial?.public_project_name_authorized,
  });
  const [nestedItems, setNestedItems] = useState<any[]>([
    { supply_option: "", supply_type: "", name: "", model: "", qty: "1", unit: "台", actual_delivery_date: "" },
  ]);
  const [busy, setBusy] = useState(false);

  const pickProject = async (id: number | "", opt?: any) => {
    setPickedProj(id === "" ? null : opt || null);
    f.setV((x: any) => ({ ...x, project: id || "" }));
    if (!id) {
      setPartyCands({ host_makers: [], owner_orgs: [], investors: [] });
      return;
    }
    try {
      const pf = await get<any>(`/performances/project-prefill/?project=${id}`);
      setPartyCands({ host_makers: pf.host_makers || [], owner_orgs: pf.owner_orgs || [], investors: pf.investors || [] });
      f.setV((x: any) => ({
        ...x,
        project: id,
        title: pf.title || x.title,
        industry: pf.industry || x.industry,
        machine_type: pf.machine_type || x.machine_type,
        region: pf.region || x.region,
        investor: pf.investor || x.investor,
        host_maker: pf.host_maker || x.host_maker,
        owner_org: pf.owner_org || x.owner_org,
        sales_owner: pf.sales_owner || x.sales_owner,
      }));
      notify("已自动带入项目资料（实际客户名称请单独确认，修改不会覆盖项目主数据）");
    } catch (e) {
      fail(e);
    }
  };

  const setItem = (i: number, k: string, v: string) => {
    setNestedItems((prev) =>
      prev.map((it, j) => {
        if (j !== i) return it;
        if (k === "supply_option") {
          const opt = (supplyTypes || []).find((o: any) => String(o.id) === v);
          return { ...it, supply_option: v, supply_type: opt ? opt.name : it.supply_type, name: it.name || (opt ? opt.name : "") };
        }
        return { ...it, [k]: v };
      }),
    );
  };

  const save = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const body: any = {
        ...f.v,
        ...flags,
        project: f.v.project || null,
        legal_entity: f.v.legal_entity || null,
        signed_on: f.v.signed_on || null,
        sales_owner: f.v.sales_owner || null,
        internal_amount: f.v.internal_amount || null,
      };
      if (initial?.source === "ORDER") delete body.signed_on;
      if (!can("performance.see_amount") || initial?.source === "ORDER") delete body.internal_amount;
      if (!can("performance.publish")) {
        delete body.publishable;
        delete body.public_name_authorized;
        delete body.public_customer_name_authorized;
        delete body.public_project_name_authorized;
      }
      if (initial) {
        await patch(`/performances/${initial.id}/`, body);
      } else {
        const cleanItems = nestedItems
          .filter((it) => (it.supply_option || it.supply_type || it.name || it.model) && Number(it.qty) > 0)
          .map((it) => ({
            supply_option: it.supply_option ? Number(it.supply_option) : null,
            supply_type: it.supply_type,
            name: it.name,
            model: it.model,
            qty: String(it.qty),
            unit: it.unit || "台",
            actual_delivery_date: it.actual_delivery_date || null,
          }));
        if (cleanItems.length) body.items = cleanItems;
        await post("/performances/", body);
      }
      refreshBusinessOptions();
      notify(initial ? "已保存" : "已补录（含交付明细），状态为“待核实”，需负责人确认");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const itemsEditable = initial && (initial.status === "CONFIRMED" || (initial.status === "PENDING" && (initial.source === "MANUAL" || initial.source === "IMPORT")));
  const hasAnyIdent = Boolean(
    initial ||
      f.v.title.trim() ||
      f.v.project ||
      f.v.customer_name.trim() ||
      f.v.product_summary.trim() ||
      nestedItems.some((it) => (it.supply_option || it.supply_type || it.name || it.model) && Number(it.qty) > 0),
  );

  return (
    <Modal wide title={initial ? "编辑业绩" : "手工补录历史业绩（选择项目自动带入）"} onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.year || !hasAnyIdent} onClick={save}>{busy ? "保存中…" : "保存"}</button></>}>
      <div className="fieldset">
        <Field label="项目名称（可选：从已有项目带入，或下方手填；无项目名称可留空）" full err={f.errs.title}>
          <div style={{ display: "grid", gap: 6 }}>
            <SearchSelect endpoint="/projects/options/" value={pickedProj?.id || ""} selected={pickedProj} onChange={pickProject} rowLabel={(p) => `${p.code} · ${p.name}`} placeholder="可选：搜索历史项目编号或名称自动带入行业/主机/地区/参与方…" />
            <input className="input" {...f.bind("title")} placeholder="项目名称（选填；无项目名称时可留空）" />
          </div>
        </Field>
        <Field label="合同签订日期" hint={initial?.source === "ORDER" ? "以合同/订单签订日期为准" : "未知请留空"}>
          <input className="input" type="date" disabled={initial?.source === "ORDER"} {...f.bind("signed_on")} />
        </Field>
        <Field label="所属公司（合同出具主体）" hint="历史无法确认可留空；禁止由品牌推断">
          <select className="select" {...f.bind("legal_entity")}><option value="">（未确认 / 留空）</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        </Field>
        <Field label="年份 *" err={f.errs.year}><input className="input" {...f.bind("year")} /></Field>
        <Field label="地区"><ComboSelect kind="REGION" value={f.v.region} onChange={(val) => f.setV((x: any) => ({ ...x, region: val }))} placeholder="选择或输入地区（自动入库）" /></Field>
        <Field label="行业"><ComboSelect kind="INDUSTRY" value={f.v.industry} onChange={(val) => f.setV((x: any) => ({ ...x, industry: val }))} placeholder="选择或输入行业（自动入库）" /></Field>
        <Field label="主机类型"><ComboSelect kind="MACHINE_TYPE" value={f.v.machine_type} onChange={(val) => f.setV((x: any) => ({ ...x, machine_type: val }))} placeholder="选择或输入主机类型（自动入库）" /></Field>
        <Field label="实际客户名称（合同/接收客户）" full hint="不得拿主机厂或业主冒充；可通过下方搜索或手工填写">
          <div style={{ display: "grid", gap: 6 }}>
            <SearchSelect endpoint="/accounts/options/" value="" onChange={(_id, o) => o && f.setV((x: any) => ({ ...x, customer_name: o.name }))} rowLabel={(a) => a.name} placeholder="搜索客户快速填入…" />
            <input className="input" {...f.bind("customer_name")} placeholder="实际客户全称" />
          </div>
        </Field>
        <Field label="主机厂（内部）">
          <input className="input" {...f.bind("host_maker")} />
          {partyCands.host_makers.length > 1 && (
            <div className="tagline" style={{ marginTop: 4 }}>
              {partyCands.host_makers.map((c) => <button key={c.account_id} type="button" className="btn mini" onClick={() => f.setV((x: any) => ({ ...x, host_maker: c.name }))}>{c.name}{c.is_primary ? "★" : ""}</button>)}
            </div>
          )}
        </Field>
        <Field label="业主">
          <input className="input" {...f.bind("owner_org")} />
          {partyCands.owner_orgs.length > 1 && (
            <div className="tagline" style={{ marginTop: 4 }}>
              {partyCands.owner_orgs.map((c) => <button key={c.account_id} type="button" className="btn mini" onClick={() => f.setV((x: any) => ({ ...x, owner_org: c.name }))}>{c.name}{c.is_primary ? "★" : ""}</button>)}
            </div>
          )}
        </Field>
        <Field label="投资方（内部）"><input className="input" {...f.bind("investor")} /></Field>
        {can("performance.see_amount") && <Field label="内部金额" err={f.errs.internal_amount} hint={initial?.source === "ORDER" ? "以合同/订单为准，不可在此修改" : undefined}><input className="input" {...f.bind("internal_amount")} disabled={initial?.source === "ORDER"} /></Field>}
        <Field label="供货产品摘要" full><input className="input" {...f.bind("product_summary")} placeholder="新建时留空可由下方明细自动生成" /></Field>
        {!initial && (
          <Field label="供货与交付明细（随业绩一次原子保存；交付日期未知请留空）" full>
            <div className="tablewrap" style={{ maxHeight: 220 }}>
              <table className="data">
                <thead><tr><th>产品类型</th><th>名称</th><th>型号</th><th>数量</th><th>单位</th><th>实际交付日期</th><th /></tr></thead>
                <tbody>
                  {nestedItems.map((it, i) => (
                    <tr key={i}>
                      <td>
                        <select className="select" value={it.supply_option} onChange={(e) => setItem(i, "supply_option", e.target.value)}>
                          <option value="">请选择</option>
                          {(supplyTypes || []).filter((o: any) => o.active).map((o: any) => <option key={o.id} value={o.id}>{o.name}</option>)}
                        </select>
                      </td>
                      <td><input className="input" value={it.name} onChange={(e) => setItem(i, "name", e.target.value)} placeholder="产品名称" /></td>
                      <td><input className="input" value={it.model} onChange={(e) => setItem(i, "model", e.target.value)} placeholder="型号" /></td>
                      <td><input className="input" style={{ width: 70 }} value={it.qty} onChange={(e) => setItem(i, "qty", e.target.value)} /></td>
                      <td style={{ minWidth: 76 }}><ComboSelect kind="UNIT" value={it.unit} onChange={(v) => setItem(i, "unit", v)} placeholder="台" /></td>
                      <td><input className="input" type="date" value={it.actual_delivery_date} onChange={(e) => setItem(i, "actual_delivery_date", e.target.value)} /></td>
                      <td><button type="button" className="btn mini warn" disabled={nestedItems.length <= 1} onClick={() => setNestedItems((prev) => prev.filter((_, j) => j !== i))}>删</button></td>
                    </tr>
                  ))}
                  <tr>
                    <td colSpan={7}>
                      <div className="rowactions">
                        <button type="button" className="btn mini" onClick={() => setNestedItems((prev) => [...prev, { supply_option: "", supply_type: "", name: "", model: "", qty: "1", unit: "台", actual_delivery_date: "" }])}>+ 添加供货明细</button>
                        {nestedItems.length > 0 && (
                          <button type="button" className="btn mini soft" onClick={() => setNestedItems((prev) => [...prev, { ...prev[prev.length - 1] }])}>复制上一条明细</button>
                        )}
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </Field>
        )}
        <Field label="公开简介（用于对外案例）" full><textarea className="input textarea" {...f.bind("public_summary")} /></Field>
        {can("performance.publish") && (
          <Field label="对外展示与名称公开授权" full>
            <div className="tagline">
              <label className="chk"><input type="checkbox" checked={flags.publishable} onChange={(e) => setFlags({ ...flags, publishable: e.target.checked })} />允许作为对外案例</label>
              <label className="chk"><input type="checkbox" checked={flags.public_name_authorized} onChange={(e) => setFlags({ ...flags, public_name_authorized: e.target.checked })} />业主名称已获授权公开</label>
              <label className="chk"><input type="checkbox" checked={flags.public_customer_name_authorized} onChange={(e) => setFlags({ ...flags, public_customer_name_authorized: e.target.checked })} />客户名称已授权公开（客户业绩表）</label>
              <label className="chk"><input type="checkbox" checked={flags.public_project_name_authorized} onChange={(e) => setFlags({ ...flags, public_project_name_authorized: e.target.checked })} />项目名称已授权公开（客户业绩表）</label>
            </div>
          </Field>
        )}
        {can("performance.see_amount") && <Field label="内部备注" full><textarea className="input textarea" {...f.bind("remark")} /></Field>}
        {itemsEditable && <DeliveryItems perf={initial} supplyTypes={supplyTypes || []} />}
        {initial && <CasePhotos perf={initial} />}
        {initial && can("performance.write") && <div className="formfield full"><Attachments ownerType="performance" ownerId={initial.id} canUpload title="业绩证明文件（内部，仅商务与负责人）" /></div>}
      </div>
    </Modal>
  );
}

export default function Performance() {
  const { can, isSalesRestricted } = useAuth();
  const { notify, fail } = useToast();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [year, setYear] = useState("");
  const [exportStatus, setExportStatus] = useState("CONFIRMED");
  const [fx, setFx] = useState({ industry: "", machine_type: "", region: "", source: "", year_from: "", year_to: "", legal_entity: "" });
  const [selSt, setSelSt] = useState<number[]>([]);
  const filters = { q, status, year, ...fx, supply_type_ids: selSt.length ? selSt.join(",") : "" };
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [facets] = useLoad(() => get<any>("/performances/facets/"), []);
  const [list, reload, loading, err, st] = useLoad(
    () => get<any[]>("/performances/" + qs(filters)),
    [q, status, year, fx.industry, fx.machine_type, fx.region, fx.source, fx.year_from, fx.year_to, fx.legal_entity, selSt.join(",")],
  );
  const [stats, reloadStats] = useLoad(() => get("/performances/stats/"), []);
  const [modal, setModal] = useState<any>(null);
  const refresh = () => (reload(), reloadStats());
  const toggleSt = (id: number) => setSelSt((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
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
  const removePerf = async (p: any) => {
    if (!confirm(`确定删除业绩「${p.title || p.customer_name || `#${p.id}`}」及其交付明细？此操作不可撤销。`)) return;
    try {
      await del(`/performances/${p.id}/`);
      notify("业绩已删除");
      refresh();
    } catch (e) {
      fail(e);
    }
  };
  const seeAmt = can("performance.see_amount");
  return (
    <>
      <PageHead k="PERFORMANCE LEDGER" title="业绩台账" sub={seeAmt ? "订单确认自动生成 + 历史项目联动补录（待核实→负责人确认）" : isSalesRestricted ? "我的业绩（按负责/参与归属授权，不含内部金额）" : "业绩安全视图（不含内部金额）"}>
        {can("performance.export") && <a className="btn" href={"/api/performances/export/" + qs(filters)}>导出 Excel</a>}
        {can("performance.export") && (
          <span className="rowactions">
            <select className="select" value={exportStatus} onChange={(e) => setExportStatus(e.target.value)} title="内部 PDF 导出状态">
              <option value="CONFIRMED">PDF：仅已确认（默认）</option><option value="PENDING">PDF：仅待核实</option><option value="REVOKED">PDF：仅已撤销</option><option value="ALL">PDF：全部状态</option>
            </select>
            <a className="btn" href={"/api/performances/export-pdf/" + qs({ ...filters, status: "", export_status: exportStatus })}>导出内部 PDF</a>
          </span>
        )}
        {can("import.run") && <button className="btn" onClick={() => setModal("import")}>Excel 导入</button>}
        {can("performance.customer_export") && <button className="btn" onClick={() => setModal("customer-export")}>外部业绩表导出</button>}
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
        <input className="input" placeholder="搜索名称、客户、产品、地区、主机厂、业主" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={fx.legal_entity} onChange={(e) => setFx({ ...fx, legal_entity: e.target.value })}><option value="">全部所属公司</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        <select className="select" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部状态</option><option value="PENDING">待核实</option><option value="CONFIRMED">已确认</option><option value="REVOKED">已撤销</option></select>
        <input className="input" style={{ width: 85 }} placeholder="年份" value={year} onChange={(e) => setYear(e.target.value)} />
        <input className="input" style={{ width: 85 }} placeholder="起始年" value={fx.year_from} onChange={(e) => setFx({ ...fx, year_from: e.target.value.replace(/\D/g, "") })} />
        <input className="input" style={{ width: 85 }} placeholder="截止年" value={fx.year_to} onChange={(e) => setFx({ ...fx, year_to: e.target.value.replace(/\D/g, "") })} />
        <select className="select" value={fx.industry} onChange={(e) => setFx({ ...fx, industry: e.target.value })}><option value="">全部行业</option>{(facets?.industry || []).map((x: string) => <option key={x}>{x}</option>)}</select>
        <select className="select" value={fx.machine_type} onChange={(e) => setFx({ ...fx, machine_type: e.target.value })}><option value="">全部主机类型</option>{(facets?.machine_type || []).map((x: string) => <option key={x}>{x}</option>)}</select>
        <select className="select" value={fx.region} onChange={(e) => setFx({ ...fx, region: e.target.value })}><option value="">全部地区</option>{(facets?.region || []).map((x: string) => <option key={x}>{x}</option>)}</select>
        <select className="select" value={fx.source} onChange={(e) => setFx({ ...fx, source: e.target.value })}><option value="">全部来源</option><option value="ORDER">订单确认</option><option value="MANUAL">手工补录</option><option value="IMPORT">Excel 导入</option></select>
      </div>
      {supplyTypes && supplyTypes.length > 0 && (
        <div className="tagline" style={{ marginBottom: 10 }}>
          <span className="micro">产品类型（多选 OR）：</span>
          {supplyTypes.filter((x: any) => x.active).map((x: any) => (
            <button key={x.id} className={"btn mini " + (selSt.includes(x.id) ? "primary" : "")} onClick={() => toggleSt(x.id)}>{x.name}</button>
          ))}
          {selSt.length > 0 && <button className="btn mini" onClick={() => setSelSt([])}>清空</button>}
        </div>
      )}
      <div className="card">
        {loading && !list ? <Loading err={err} status={st} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead>
                <tr>
                  <th>合同签订日期</th>
                  <th>所属公司</th>
                  <th>客户名称</th>
                  <th>项目名称</th>
                  <th>地区</th>
                  <th>行业</th>
                  <th>主机</th>
                  <th>产品名称</th>
                  <th>产品型号</th>
                  <th>单位</th>
                  <th className="right">数量</th>
                  {seeAmt && <th className="right">内部金额</th>}
                  <th>状态 / 对外</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {(list || []).map((p) => {
                  const items = Array.isArray(p.items_preview) ? p.items_preview : [];
                  const projDisplay = p.title || p.project_name || "—";
                  return (
                    <tr key={p.id}>
                      <td className="micro" style={{ whiteSpace: "nowrap" }}>
                        {p.contract_signed_on ? dt(p.contract_signed_on) : <span style={{ color: "#94a3b8" }}>{p.year}年</span>}
                      </td>
                      <td>{p.legal_entity_name || "—"}</td>
                      <td style={{ whiteSpace: "normal", minWidth: 130 }}>{p.customer_name || "—"}</td>
                      <td style={{ whiteSpace: "normal", minWidth: 150 }}>
                        {p.project ? <Link className="link" to={`/projects/${p.project}`}><b>{projDisplay}</b></Link> : <b>{projDisplay}</b>}
                        <div className="micro">{p.source_label}{p.order_ref ? ` · ${p.order_ref}` : ""}</div>
                        <div className="micro">{p.created_by_name && `录入：${p.created_by_name} ${dt(p.created_at, true)}`}</div>
                      </td>
                      <td>{p.region || "—"}</td>
                      <td>{p.industry || "—"}</td>
                      <td>{p.machine_type || "—"}</td>
                      <td style={{ whiteSpace: "normal", minWidth: 110 }}>
                        {items.length > 0 ? items.map((it: any) => <div key={it.id}>{it.name || it.supply_type || "—"}</div>) : (p.product_summary || "—")}
                      </td>
                      <td style={{ whiteSpace: "normal", minWidth: 90 }} className="micro">
                        {items.length > 0 ? items.map((it: any) => <div key={it.id}>{it.model || "—"}</div>) : "—"}
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        {items.length > 0 ? items.map((it: any) => <div key={it.id}>{it.unit || "—"}</div>) : "—"}
                      </td>
                      <td className="right num" style={{ whiteSpace: "nowrap" }}>
                        {items.length > 0 ? items.map((it: any) => <div key={it.id}>{it.qty}</div>) : "—"}
                      </td>
                      {seeAmt && <td className="right num">{money(p.internal_amount)}</td>}
                      <td>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          <Chip s={p.status_label} />
                          {p.publishable ? <span className="chip">可公开</span> : <span className="chip gray">内部</span>}
                        </div>
                      </td>
                      <td className="rowactions">
                        {can("performance.write") && p.status !== "REVOKED" && <button className="btn mini" onClick={() => setModal(p)}>编辑</button>}
                        {p.source === "ORDER" && p.status === "CONFIRMED" && can("performance.approve") && <span className="micro" title="订单业绩请在“项目执行 → 合同一览”中撤销">经订单撤销</span>}
                        {can("performance.approve") && p.status === "PENDING" && <button className="btn mini primary" onClick={() => act(p, "approve")}>确认</button>}
                        {can("performance.approve") && p.status === "CONFIRMED" && p.source !== "ORDER" && <button className="btn mini warn" onClick={() => act(p, "revoke")}>撤销</button>}
                        {can("performance.delete") && <button className="btn mini warn" onClick={() => removePerf(p)}>删除</button>}
                      </td>
                    </tr>
                  );
                })}
                {list && list.length === 0 && <tr><td colSpan={seeAmt ? 14 : 13} className="empty-cell">暂无业绩</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {modal === "import" && <ImportModal kind="performances" onClose={() => setModal(null)} onDone={refresh} />}
      {modal === "customer-export" && <CustomerExportModal ents={ents || []} supplyTypes={supplyTypes || []} onClose={() => setModal(null)} />}
      {modal && modal !== "import" && modal !== "customer-export" && <PerfForm initial={modal === "new" ? undefined : modal} onClose={() => setModal(null)} onSaved={() => (setModal(null), refresh())} />}
    </>
  );
}

function DeliveryItems({ perf, supplyTypes }: { perf: any; supplyTypes: any[] }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [items, reload, loading, err] = useLoad(() => get<any[]>(`/performance-items/?performance=${perf.id}`), [perf.id]);
  const [adding, setAdding] = useState(false);
  const nf = useForm({ supply_option: "", supply_type: "", name: "", model: "", qty: "1", unit: "台", actual_delivery_date: "" });
  const canEdit = can("performance.write") && (perf.status === "CONFIRMED" || (perf.status === "PENDING" && (perf.source === "MANUAL" || perf.source === "IMPORT")));
  const add = async () => {
    try {
      await post("/performance-items/", {
        performance: perf.id,
        supply_option: nf.v.supply_option ? Number(nf.v.supply_option) : null,
        supply_type: nf.v.supply_type,
        name: nf.v.name,
        model: nf.v.model,
        qty: nf.v.qty,
        unit: nf.v.unit,
        actual_delivery_date: nf.v.actual_delivery_date || null,
      });
      refreshBusinessOptions();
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
      await patch(`/performance-items/${it.id}/`, { [field]: value || null });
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
  return (
    <div className="formfield full">
      <label>实际交付明细（外部业绩表唯一来源；手工/导入待核实业绩也可先维护明细，确认后参与导出）</label>
      {loading && !items ? <Loading err={err} /> : (
        <div className="tablewrap" style={{ maxHeight: 220 }}>
          <table className="data">
            <thead><tr><th>产品类型</th><th>名称/型号</th><th className="right">数量</th><th>单位</th><th>实际交付日期</th><th /></tr></thead>
            <tbody>
              {(items || []).map((it: any) => (
                <tr key={it.id}>
                  <td>{it.supply_type || "—"}</td><td className="micro">{it.name || "—"}{it.model ? ` / ${it.model}` : ""}</td>
                  <td className="right">{it.qty}</td><td>{it.unit}</td>
                  <td>{canEdit ? <input className="input" type="date" value={it.actual_delivery_date || ""} onChange={(e) => upd(it, "actual_delivery_date", e.target.value)} /> : (it.actual_delivery_date ? dt(it.actual_delivery_date) : <span className="micro" style={{ color: "#b55c5c" }}>待补齐</span>)}</td>
                  <td className="rowactions">
                    {canEdit && <button className="btn mini" onClick={() => upQty(it)}>改数量</button>}
                    {canEdit && can("performance.see_amount") && <button className="btn mini warn" onClick={() => remove(it)}>删</button>}
                  </td>
                </tr>
              ))}
              {canEdit && (adding ? (
                <tr>
                  <td>
                    <select className="select" value={nf.v.supply_option} onChange={(e) => {
                      const o = supplyTypes.find((x: any) => String(x.id) === e.target.value);
                      nf.setV((x: any) => ({ ...x, supply_option: e.target.value, supply_type: o ? o.name : x.supply_type, name: x.name || (o ? o.name : "") }));
                    }}>
                      <option value="">请选择</option>
                      {supplyTypes.filter((x: any) => x.active).map((x: any) => <option key={x.id} value={x.id}>{x.name}</option>)}
                    </select>
                  </td>
                  <td>
                    <div style={{ display: "flex", gap: 4 }}>
                      <input className="input" {...nf.bind("name")} placeholder="产品名称" style={{ flex: 1, minWidth: 90 }} />
                      <input className="input" {...nf.bind("model")} placeholder="型号" style={{ width: 90 }} />
                    </div>
                  </td>
                  <td><input className="input" style={{ width: 70 }} {...nf.bind("qty")} /></td>
                  <td style={{ minWidth: 76 }}><ComboSelect kind="UNIT" value={nf.v.unit} onChange={(v) => nf.setV((x: any) => ({ ...x, unit: v }))} placeholder="台" /></td>
                  <td><input className="input" type="date" {...nf.bind("actual_delivery_date")} /></td>
                  <td className="rowactions"><button className="btn mini primary" disabled={!nf.v.name && !nf.v.supply_type} onClick={add}>保存</button><button className="btn mini" onClick={() => setAdding(false)}>取消</button></td>
                </tr>
              ) : <tr><td colSpan={6}><button className="btn mini" onClick={() => setAdding(true)}>+ 登记交付行</button></td></tr>)}
              {items && items.length === 0 && <tr><td colSpan={6} className="empty-cell">暂无交付明细</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CustomerExportModal({ ents, supplyTypes, onClose }: { ents: any[]; supplyTypes: any[]; onClose: () => void }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [rows, setRows] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [selSt, setSelSt] = useState<number[]>([]);
  const [cols, setCols] = useState<string[]>(DEFAULT_EXPORT_COLS);
  const f = useForm({ company: "", legal_entity: "", customer: "", project: "", machine_type: "", date_from: "", date_to: "" });

  const toggleSt = (id: number) => setSelSt((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  const toggleCol = (k: string) => setCols((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : EXPORT_COL_OPTIONS.map((o) => o.key).filter((x) => x === k || prev.includes(x))));

  const buildPayload = () => ({
    company: f.v.company ? Number(f.v.company) : undefined,
    legal_entity: can("performance.see_amount") && f.v.legal_entity ? Number(f.v.legal_entity) : undefined,
    supply_type_ids: selSt.length ? selSt : undefined,
    customer: f.v.customer || undefined,
    project: f.v.project ? Number(f.v.project) : undefined,
    machine_type: f.v.machine_type || undefined,
    date_from: f.v.date_from || undefined,
    date_to: f.v.date_to || undefined,
    columns: cols,
  });

  const preview = async () => {
    setBusy(true);
    try {
      const r = await post("/performances/customer-export/preview/", buildPayload());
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
      await downloadFile(`/performances/customer-export/${kind}/`, buildPayload(), `客户业绩表.${kind}`);
      notify("已按所选条件与勾选字段导出（仅白名单对外字段，不含金额与内部信息）");
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const colLabel = (k: string) => EXPORT_COL_OPTIONS.find((x) => x.key === k)?.label || k;
  return (
    <Modal wide title="外部业绩表导出（组合筛选 · 动态勾选输出列）" onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>关闭</button>
        <button className="btn" disabled={busy || cols.length === 0} onClick={preview}>预览合格行</button>
        <button className="btn primary" disabled={busy || cols.length === 0} onClick={() => export_("pdf")}>导出 PDF</button>
        <button className="btn primary" disabled={busy || cols.length === 0} onClick={() => export_("xlsx")}>导出 Excel</button></>}>
      <div className="notice" style={{ marginBottom: 14 }}>
        所有筛选条件作用于同一条实际交付明细：仅导出「已确认 + 客户/项目名称均已授权公开 + 实际交付日期齐备」的明细；序号自动生成，未勾选字段不输出。
      </div>
      <div className="fieldset">
        <Field label="所属公司（数据筛选）">
          <select className="select" {...f.bind("company")}><option value="">全部公司</option>{ents.map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        </Field>
        {can("performance.see_amount") && (
          <Field label="PDF 署名公司（可选，独立于数据筛选）">
            <select className="select" {...f.bind("legal_entity")}><option value="">不指定署名</option>{ents.map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
          </Field>
        )}
        <Field label="客户（含）"><input className="input" {...f.bind("customer")} /></Field>
        <Field label="主机类型（含）"><ComboSelect kind="MACHINE_TYPE" value={f.v.machine_type} onChange={(val) => f.setV((x) => ({ ...x, machine_type: val }))} autoLearnHint={false} placeholder="选择或输入主机类型" /></Field>
        <Field label="交付日期起"><input className="input" type="date" {...f.bind("date_from")} /></Field>
        <Field label="交付日期止"><input className="input" type="date" {...f.bind("date_to")} /></Field>
        <Field label="产品类型（多选 OR；不同维度之间 AND）" full>
          <div className="tagline">
            {supplyTypes.filter((x: any) => x.active).map((x: any) => (
              <button key={x.id} type="button" className={"btn mini " + (selSt.includes(x.id) ? "primary" : "")} onClick={() => toggleSt(x.id)}>{x.name}</button>
            ))}
            {selSt.length > 0 && <button type="button" className="btn mini" onClick={() => setSelSt([])}>清空</button>}
          </div>
        </Field>
        <Field label="勾选输出字段（序号自动生成；至少选一项）" full>
          <div className="tagline">
            {EXPORT_COL_OPTIONS.map((o) => (
              <label key={o.key} className="chk"><input type="checkbox" checked={cols.includes(o.key)} onChange={() => toggleCol(o.key)} />{o.label}</label>
            ))}
          </div>
        </Field>
      </div>
      {rows && (
        <div className="tablewrap" style={{ maxHeight: 300, marginTop: 10 }}>
          <div className="micro" style={{ marginBottom: 6 }}>{rows.scope_note}（预览最多 50 行）</div>
          <table className="data">
            <thead><tr><th>序号</th>{(rows.columns || cols).map((k: string) => <th key={k}>{colLabel(k)}</th>)}</tr></thead>
            <tbody>
              {rows.rows.map((r: any, i: number) => (
                <tr key={i}>
                  <td>{r.seq ?? i + 1}</td>
                  {(rows.columns || cols).map((k: string) => <td key={k}>{k === "qty" ? `${r.qty} ${r.unit || ""}`.trim() : r[k]}</td>)}
                </tr>
              ))}
              {rows.rows.length === 0 && <tr><td colSpan={(rows.columns || cols).length + 1} className="empty-cell">暂无合格行</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </Modal>
  );
}
