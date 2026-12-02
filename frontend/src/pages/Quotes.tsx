import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { dt, get, money, post, qs } from "../api";
import { QUOTE_STATUS } from "../options";
import { Chip, Field, Loading, Modal, PageHead, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";
import { QuickAccountForm, QuickContactForm, QuickProjectForm } from "../QuickForms";

function NewQuote({ projectId, onClose }: { projectId?: number; onClose: () => void }) {
  const nav = useNavigate();
  const { fail } = useToast();
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [entity, setEntity] = useState<number | "">("");
  const [recipient, setRecipient] = useState<number | "">("");
  const [recipientObj, setRecipientObj] = useState<any>(null);
  const [contact, setContact] = useState<number | "">("");
  const [contactObj, setContactObj] = useState<any>(null);
  const [project, setProject] = useState<number | "">(projectId || "");
  const [projectObj, setProjectObj] = useState<any>(null);
  const [title, setTitle] = useState("");
  const [quick, setQuick] = useState<null | "account" | "contact" | "project">(null);
  const [busy, setBusy] = useState(false);
  const ridRef = useRef("");
  if (!ridRef.current) ridRef.current = (typeof crypto !== "undefined" && crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));
  useEffect(() => {
    if (ents && !entity) setEntity(ents.filter((e) => e.active)[0]?.id || "");
  }, [ents, entity]);
  // 从项目详情“新建报价”进入：回显项目
  useEffect(() => {
    if (projectId && !projectObj) get(`/projects/${projectId}/`).then((p) => setProjectObj(p)).catch(() => null);
  }, [projectId, projectObj]);
  const create = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const q = await post("/quotations/", { project: project || null, legal_entity: entity, recipient, recipient_contact: contact || null, title, request_id: ridRef.current });
      nav(`/quotes/${q.id}`);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const pickRecipient = (id: number | "", o?: any) => {
    setRecipient(id);
    setRecipientObj(id === "" ? null : o || null);
    if (contact !== "" && contactObj?.account !== id) {
      // 切换客户：清除不属于该客户的联系人（R02-02）
      setContact("");
      setContactObj(null);
    }
  };
  return (
    <Modal wide title="新建报价 · 出具公司与接收客户" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !entity || !recipient} onClick={create}>{busy ? "创建中…" : "创建并编辑明细 →"}</button></>}>
      <div className="steps"><span className="step current">① 主体与客户</span><span className="step">② 产品与参数</span><span className="step">③ 价格与条款</span><span className="step">④ 预览与生成</span></div>
      <Field label="出具公司（决定模板）*">
        <div className="grid cols3">
          {(ents || []).filter((e) => e.active).map((e) => (
            <div key={e.id} className={"choice" + (entity === e.id ? " selected" : "")} onClick={() => setEntity(e.id)} style={{ cursor: "pointer" }}>
              <h3>{e.short_name}</h3><small>{e.name}<br />模板 {e.template_key}{e.template_ready ? "" : "（未签收）"}</small>
            </div>
          ))}
        </div>
      </Field>
      <div className="fieldset" style={{ marginTop: 14 }}>
        <Field label="接收客户 *" full hint="报价必须明确接收客户；选择不会改变项目归属">
          <SearchSelect
            endpoint="/accounts/options/"
            value={recipient}
            selected={recipientObj}
            onChange={pickRecipient}
            rowLabel={(a) => a.name}
            placeholder="搜索客户名称（输入即搜）…"
            onCreateLabel="+ 新增客户"
            onCreate={() => setQuick("account")}
          />
        </Field>
        <Field label="联系人（选填）" full hint={recipient ? "仅列出当前客户名下的联系人" : "先选择接收客户"}>
          <SearchSelect
            endpoint="/contacts/options/"
            params={recipient ? { account: String(recipient) } : undefined}
            value={contact}
            selected={contactObj}
            onChange={(id, o) => (setContact(id), setContactObj(id === "" ? null : o || null))}
            rowLabel={(c) => `${c.name}${c.position ? ` · ${c.position}` : ""}`}
            placeholder="搜索联系人…"
            disabled={!recipient}
            onCreateLabel="+ 新增联系人"
            onCreate={() => setQuick("contact")}
          />
        </Field>
        <Field label="所属项目（选填，可无项目报价）" full hint="没有项目名称也可以报价，正式 PDF 的项目栏留空">
          <SearchSelect
            endpoint="/projects/options/"
            value={project}
            selected={projectObj}
            onChange={(id, o) => (setProject(id), setProjectObj(id === "" ? null : o || null))}
            rowLabel={(p) => `${p.code} · ${p.name}`}
            placeholder="搜索项目编号/名称…"
            onCreateLabel="+ 新增项目"
            onCreate={() => setQuick("project")}
          />
        </Field>
        <Field label="报价标题（选填）"><input className="input" value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      </div>
      {quick === "account" && <QuickAccountForm onSaved={(o) => (setRecipient(o.id), setRecipientObj(o), setContact(""), setContactObj(null))} onClose={() => setQuick(null)} />}
      {quick === "contact" && recipient ? <QuickContactForm account={recipient} accountName={recipientObj?.name} onSaved={(o) => (setContact(o.id), setContactObj(o))} onClose={() => setQuick(null)} /> : null}
      {quick === "project" && <QuickProjectForm onSaved={(o) => (setProject(o.id), setProjectObj(o))} onClose={() => setQuick(null)} />}
    </Modal>
  );
}

function PriceHistory({ ents }: { ents: any[] }) {
  const [f, setF] = useState({ model: "", legal_entity: "", date_from: "", date_to: "", recipient_name: "" });
  const [accs] = useLoad(() => get<any>("/accounts/" + qs({ q: f.recipient_name })), [f.recipient_name]);
  const accList = Array.isArray(accs) ? accs : accs?.results || [];
  const [recipient, setRecipient] = useState("");
  const [rows, , loading, err] = useLoad(() => get<any[]>("/quote-lines/history/" + qs({ model: f.model, legal_entity: f.legal_entity, recipient, date_from: f.date_from, date_to: f.date_to })),
    [f.model, f.legal_entity, recipient, f.date_from, f.date_to]);
  return (
    <>
      <div className="toolbar">
        <input className="input" placeholder="产品型号或名称" value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })} />
        <input className="input" style={{ width: 140 }} placeholder="客户名称筛选" value={f.recipient_name} onChange={(e) => setF({ ...f, recipient_name: e.target.value })} />
        <select className="select" value={recipient} onChange={(e) => setRecipient(e.target.value)}><option value="">全部客户</option>{accList.map((a: any) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
        <select className="select" value={f.legal_entity} onChange={(e) => setF({ ...f, legal_entity: e.target.value })}><option value="">全部出具公司</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        <input className="input" style={{ width: 150 }} type="date" value={f.date_from} onChange={(e) => setF({ ...f, date_from: e.target.value })} title="报价日期起" />
        <input className="input" style={{ width: 150 }} type="date" value={f.date_to} onChange={(e) => setF({ ...f, date_to: e.target.value })} title="报价日期止" />
      </div>
      <div className="card">
        {loading && !rows ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>报价日期</th><th>报价</th><th>客户</th><th>出具公司</th><th>型号 / 名称</th><th className="right">数量</th><th className="right">单价</th><th>口径</th><th className="right">折扣</th><th className="right">行含税</th><th>报价状态</th></tr></thead>
              <tbody>
                {(rows || []).map((r, i) => (
                  <tr key={i}>
                    <td>{dt(r.quote_date)}</td><td><Link className="link" to={`/quotes/${r.quote_id}`}>{r.code}</Link></td><td>{r.recipient_name}</td><td>{r.legal_entity_name}</td>
                    <td><b>{r.model}</b><div className="micro">{r.name}</div></td><td className="right num">{Number(r.qty)}{Number(r.multiplier) !== 1 ? `×${Number(r.multiplier)}` : ""} {r.unit}</td>
                    <td className="right num">{money(r.unit_price)}</td><td className="micro">{r.price_basis === "GROSS" ? "含税" : "未税"}</td><td className="right">{Number(r.discount_rate) ? `${Number(r.discount_rate) * 100}%` : "—"}</td>
                    <td className="right num">{money(r.line_gross)}</td><td><Chip s={r.quote_status} /></td>
                  </tr>
                ))}
                {rows && rows.length === 0 && <tr><td colSpan={11} className="empty-cell">没有符合条件的已生成报价行（不含草稿与试用报价）</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}

export default function Quotes() {
  const [sp, setSp] = useSearchParams();
  const [creating, setCreating] = useState(sp.get("new") === "1");
  const presetProject = Number(sp.get("project")) || undefined;
  useEffect(() => {
    if (sp.get("new")) setSp({}, { replace: true });
  }, [sp, setSp]);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [entity, setEntity] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [unlinked, setUnlinked] = useState(false);
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [list, , loading, err] = useLoad(() => get<any[]>("/quotations/" + qs({ q, status, legal_entity: entity, date_from: from, date_to: to, unlinked: unlinked ? "1" : "" })), [q, status, entity, from, to, unlinked]);
  const [view, setView] = useState<"list" | "history">("list");
  return (
    <>
      <PageHead k="QUOTATION CENTER" title="报价中心" sub="三公司固定模板 · 后端 Decimal 计算 · 生成即冻结版本（负责人、商务、财务可用；销售不可见）">
        <button className="btn primary" onClick={() => setCreating(true)}>+ 新建报价</button>
      </PageHead>
      <div className="tabbar" style={{ marginBottom: 10 }}>
        <button className={view === "list" ? "active" : ""} onClick={() => setView("list")}>报价单</button>
        <button className={view === "history" ? "active" : ""} onClick={() => setView("history")}>历史价格查询</button>
      </div>
      {view === "history" ? <PriceHistory ents={ents || []} /> : <>
      <div className="toolbar">
        <input className="input" placeholder="搜索编号、项目、接收客户、产品型号" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={entity} onChange={(e) => setEntity(e.target.value)}><option value="">全部出具公司</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        <select className="select" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部状态</option>{Object.entries(QUOTE_STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
        <input className="input" style={{ width: 150 }} type="date" value={from} onChange={(e) => setFrom(e.target.value)} title="创建日期起" />
        <input className="input" style={{ width: 150 }} type="date" value={to} onChange={(e) => setTo(e.target.value)} title="创建日期止" />
        <label className="chk"><input type="checkbox" checked={unlinked} onChange={(e) => setUnlinked(e.target.checked)} />仅看未关联项目</label>
      </div>
      <div className="card">
        {loading && !list ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>报价编号</th><th>项目</th><th>接收客户</th><th>出具公司</th><th>版本</th><th className="right">最新含税合计</th><th>状态</th><th>报价人</th><th>创建</th></tr></thead>
              <tbody>
                {(list || []).map((x) => (
                  <tr key={x.id}>
                    <td><Link className="link" to={`/quotes/${x.id}`}>{x.code}</Link>{x.title && <div className="micro">{x.title}</div>}</td>
                    <td>{x.project ? <Link to={`/projects/${x.project}`}>{x.project_name}</Link> : <span className="chip gray" title="独立报价，未关联项目">未关联项目</span>}{x.project && <div className="micro">{x.project_code}</div>}</td>
                    <td>{x.recipient_name}</td><td>{x.legal_entity_name}</td>
                    <td>{x.revisions.map((r: any) => <span key={r.id} className={"chip " + (r.status === "GENERATED" ? (r.is_trial ? "amber" : "") : "gray")} style={{ marginRight: 3 }} title={r.is_trial ? "试用报价（模板未签收）" : ""}>V{r.version}{r.is_trial ? "试" : ""}</span>)}</td>
                    <td className="right num">{money(x.latest?.total_gross)}</td>
                    <td><Chip s={x.status_label} /></td><td>{x.owner_name}</td><td className="micro">{dt(x.created_at)}</td>
                  </tr>
                ))}
                {list && list.length === 0 && <tr><td colSpan={9} className="empty-cell">暂无报价</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
      </>}
      {creating && <NewQuote projectId={presetProject} onClose={() => setCreating(false)} />}
    </>
  );
}
