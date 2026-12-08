import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { dt, get, money, patch, post, qs } from "../api";
import { QUOTE_STATUS } from "../options";
import { Chip, Field, Loading, Modal, PageHead, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";
import { QuickAccountForm, QuickContactForm, QuickProjectForm, newRequestId } from "../QuickForms";

function NewQuote({
  projectId,
  preset,
  sourceRevision,
  onClose,
}: {
  projectId?: number;
  preset?: any;
  sourceRevision?: any;
  onClose: () => void;
}) {
  const nav = useNavigate();
  const { fail } = useToast();
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [entity, setEntity] = useState<number | "">(preset?.legal_entity || sourceRevision?.legal_entity || "");
  const [recipient, setRecipient] = useState<number | "">("");
  const [recipientObj, setRecipientObj] = useState<any>(null);
  const [contact, setContact] = useState<number | "">("");
  const [contactObj, setContactObj] = useState<any>(null);
  const [project, setProject] = useState<number | "">(projectId || "");
  const [projectObj, setProjectObj] = useState<any>(null);
  const [title, setTitle] = useState("");
  const [pickedRev, setPickedRev] = useState<any>(sourceRevision || null);
  const [copyPrices, setCopyPrices] = useState<boolean>(true);
  const [quick, setQuick] = useState<null | "account" | "contact" | "project">(null);
  const [busy, setBusy] = useState(false);
  const ridRef = useRef("");
  if (!ridRef.current) ridRef.current = newRequestId();

  useEffect(() => {
    if (ents && !entity) setEntity(ents.filter((e) => e.active)[0]?.id || "");
  }, [ents, entity]);

  useEffect(() => {
    if (projectId && !projectObj) get(`/projects/${projectId}/`).then((p) => setProjectObj(p)).catch(() => null);
  }, [projectId, projectObj]);

  const originEntityId = preset?.legal_entity || pickedRev?.legal_entity || null;
  const isCrossEntity = Boolean(originEntityId && entity && Number(originEntityId) !== Number(entity));
  useEffect(() => {
    if (isCrossEntity) setCopyPrices(false);
    else setCopyPrices(true);
  }, [isCrossEntity]);

  const mode = preset ? "preset" : sourceRevision !== undefined ? "history" : "blank";

  const create = async () => {
    if (busy) return;
    setBusy(true);
    try {
      let q: any;
      if (mode === "preset") {
        q = await post(`/quote-presets/${preset.id}/apply/`, {
          legal_entity: entity,
          recipient,
          recipient_contact: contact || null,
          project: project || null,
          title,
          copy_prices: copyPrices,
          request_id: ridRef.current,
        });
      } else if (mode === "history") {
        if (!pickedRev?.id) return;
        q = await post("/quotations/copy-from-revision/", {
          source_revision_id: pickedRev.id,
          legal_entity: entity,
          recipient,
          recipient_contact: contact || null,
          project: project || null,
          title,
          copy_prices: copyPrices,
          request_id: ridRef.current,
        });
      } else {
        q = await post("/quotations/", {
          project: project || null,
          legal_entity: entity,
          recipient,
          recipient_contact: contact || null,
          title,
          request_id: ridRef.current,
        });
      }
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
      setContact("");
      setContactObj(null);
    }
  };

  const modalTitle =
    mode === "preset"
      ? `应用常用模板 · ${preset.name}（V${preset.current_version}）`
      : mode === "history"
        ? "从历史冻结报价复制新建"
        : "新建空白报价 · 出具公司与接收客户";

  return (
    <Modal
      wide
      title={modalTitle}
      onClose={onClose}
      foot={
        <>
          <button className="btn" onClick={onClose}>取消</button>
          <button className="btn primary" disabled={busy || !entity || !recipient || (mode === "history" && !pickedRev?.id)} onClick={create}>
            {busy ? "创建中…" : "创建并编辑明细 →"}
          </button>
        </>
      }
    >
      <div className="steps">
        <span className="step current">① 主体与客户</span>
        <span className="step">② 产品与参数</span>
        <span className="step">③ 价格与条款</span>
        <span className="step">④ 预览与生成</span>
      </div>
      {mode === "history" && (
        <Field label="来源历史报价（仅已冻结正式版本）*" full hint="支持搜索历史报价编号、客户名或项目名">
          <SearchSelect
            endpoint="/quotations/options/"
            value={pickedRev?.id || ""}
            selected={pickedRev}
            onChange={(id, o) => {
              setPickedRev(id === "" ? null : o || null);
              if (o?.legal_entity && !entity) setEntity(o.legal_entity);
            }}
            rowLabel={(r) => `${r.code} · ${r.legal_entity_name} · ${r.customer_name}${r.project_name ? ` · ${r.project_name}` : ""} · ${money(r.total_gross)}`}
            placeholder="搜索历史报价编号、客户、项目…"
          />
        </Field>
      )}
      <Field label="出具公司（决定模板与编号前缀）*">
        <div className="grid cols3">
          {(ents || []).filter((e) => e.active).map((e) => (
            <div key={e.id} className={"choice" + (Number(entity) === e.id ? " selected" : "")} onClick={() => setEntity(e.id)} style={{ cursor: "pointer" }}>
              <h3>{e.short_name}</h3>
              <small>{e.name}<br />模板 {e.template_key}{e.template_ready ? "" : "（未签收）"}</small>
            </div>
          ))}
        </div>
      </Field>
      {(mode === "preset" || mode === "history") && (
        <div className="notice" style={{ marginTop: 10 }}>
          <label className="chk">
            <input type="checkbox" checked={copyPrices} onChange={(e) => setCopyPrices(e.target.checked)} />
            继承来源单价{isCrossEntity ? "（当前为跨公司复制，默认不继承；取消勾选后新行单价待人工确认）" : "（同公司默认继承；取消勾选则新行单价待人工确认）"}
          </label>
        </div>
      )}
      <div className="fieldset" style={{ marginTop: 14 }}>
        <Field label="接收客户 *" full hint="报价必须明确接收客户；客户与联系人不会从模板/历史报价自动带入">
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

function PresetLibrary({ ents, onApply }: { ents: any[]; onApply: (preset: any) => void }) {
  const { notify, fail } = useToast();
  const [q, setQ] = useState("");
  const [entity, setEntity] = useState("");
  const [supplyType, setSupplyType] = useState("");
  const [active, setActive] = useState("1");
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [list, reload, loading, err] = useLoad(
    () => get<any[]>("/quote-presets/" + qs({ q, legal_entity: entity, supply_type: supplyType, active })),
    [q, entity, supplyType, active],
  );
  const toggleActive = async (p: any) => {
    try {
      await patch(`/quote-presets/${p.id}/`, { active: !p.active });
      notify(p.active ? "模板已停用" : "模板已启用");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <div className="toolbar">
        <input className="input" placeholder="搜索模板名称、产品名、型号、品牌…" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={entity} onChange={(e) => setEntity(e.target.value)}><option value="">全部公司</option>{ents.map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        <select className="select" value={supplyType} onChange={(e) => setSupplyType(e.target.value)}><option value="">全部产品类型</option>{(supplyTypes || []).map((o: any) => <option key={o.id} value={o.name}>{o.name}</option>)}</select>
        <select className="select" value={active} onChange={(e) => setActive(e.target.value)}><option value="1">启用中</option><option value="0">已停用</option><option value="">全部</option></select>
      </div>
      <div className="card">
        {loading && !list ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>模板名称</th><th>类型</th><th>所属公司</th><th>产品/型号概览</th><th>版本</th><th className="right">使用次数</th><th>最近使用</th><th>状态</th><th /></tr></thead>
              <tbody>
                {(list || []).map((p) => (
                  <tr key={p.id}>
                    <td><b>{p.name}</b></td>
                    <td><Chip s={p.kind_label} cls={p.kind === "FULL" ? "" : "gray"} /></td>
                    <td>{p.legal_entity_name}</td>
                    <td className="micro" style={{ whiteSpace: "normal", maxWidth: 280 }}>
                      {p.kind === "TERMS_ONLY" ? "仅商务条款" : `${p.line_count} 行${p.supply_types?.length ? ` · ${p.supply_types.join("、")}` : ""}${p.models?.length ? `（${p.models.join(", ")}）` : ""}`}
                    </td>
                    <td>V{p.current_version}</td>
                    <td className="right num">{p.usage_count}</td>
                    <td className="micro">{dt(p.last_used_at, true)}</td>
                    <td><Chip s={p.active ? "启用" : "停用"} cls={p.active ? "" : "gray"} /></td>
                    <td className="rowactions">
                      {p.active && <button className="btn mini primary" onClick={() => onApply(p)}>用此模板新建</button>}
                      <button className="btn mini" onClick={() => toggleActive(p)}>{p.active ? "停用" : "启用"}</button>
                    </td>
                  </tr>
                ))}
                {list && list.length === 0 && <tr><td colSpan={9} className="empty-cell">暂无常用模板。可在任意报价编辑页点击“另存为常用模板”创建。</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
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
  const [modal, setModal] = useState<null | { kind: "blank" } | { kind: "history"; rev?: any } | { kind: "preset"; preset: any }>(sp.get("new") === "1" ? { kind: "blank" } : null);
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
  const [view, setView] = useState<"list" | "presets" | "history">("list");
  return (
    <>
      <PageHead k="QUOTATION CENTER" title="报价中心" sub="常用模板复用 · 历史报价复制 · 三公司固定模板 · 生成即冻结版本">
        <button className="btn" onClick={() => setView("presets")}>常用模板</button>
        <button className="btn" onClick={() => setModal({ kind: "history" })}>历史报价复用</button>
        <button className="btn primary" onClick={() => setModal({ kind: "blank" })}>+ 空白报价</button>
      </PageHead>
      <div className="tabbar" style={{ marginBottom: 10 }}>
        <button className={view === "list" ? "active" : ""} onClick={() => setView("list")}>报价单</button>
        <button className={view === "presets" ? "active" : ""} onClick={() => setView("presets")}>常用模板库</button>
        <button className={view === "history" ? "active" : ""} onClick={() => setView("history")}>历史价格查询</button>
      </div>
      {view === "presets" ? (
        <PresetLibrary ents={ents || []} onApply={(p) => setModal({ kind: "preset", preset: p })} />
      ) : view === "history" ? (
        <PriceHistory ents={ents || []} />
      ) : (
        <>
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
        </>
      )}
      {modal?.kind === "blank" && <NewQuote projectId={presetProject} onClose={() => setModal(null)} />}
      {modal?.kind === "preset" && <NewQuote projectId={presetProject} preset={modal.preset} onClose={() => setModal(null)} />}
      {modal?.kind === "history" && <NewQuote projectId={presetProject} sourceRevision={modal.rev || null} onClose={() => setModal(null)} />}
    </>
  );
}
