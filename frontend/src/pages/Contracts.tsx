/** R02-09 合同管理：草稿 → 正式生成 → 签署登记 → 订单确认 → 履约。
 *  生成/预览/下载不创建业绩、不改项目状态、不建回款；正式签订需人工登记。 */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, del, downloadFile, dt, get, money, patch, post, qs, todayBusinessDate } from "../api";
import { useAuth } from "../auth";
import ComboSelect, { refreshBusinessOptions } from "../ComboSelect";
import { Field, Loading, Modal, PageHead, useForm, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";

type Doc = any;

function usePdfPreview(path: string | null, dep: number) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    let alive = true;
    setUrl("");
    if (!path) return;
    (async () => {
      try {
        const res = await fetch("/api" + path, { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const blob = await res.blob();
        if (alive) setUrl(URL.createObjectURL(blob));
      } catch {
        if (alive) setUrl("");
      }
    })();
    return () => {
      alive = false;
      setUrl((u) => {
        if (u) URL.revokeObjectURL(u);
        return "";
      });
    };
  }, [path, dep]);
  return url;
}

function SigningModal({ doc, onClose, onSaved }: { doc: Doc; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const f = useForm({ signed_on: doc.signed_on || todayBusinessDate(), external_ref: doc.external_ref || "", signing_note: doc.signing_note || "" });
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append("signed_on", f.v.signed_on);
      fd.append("external_ref", f.v.external_ref);
      fd.append("signing_note", f.v.signing_note);
      if (file) fd.append("attachment", file);
      await api(`/contract-documents/${doc.id}/record-signing/`, { form: fd });
      notify("已登记签署（人工记录签订日期与依据，系统不伪造签字）");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={`登记实际签署 · ${doc.internal_code}`} onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy} onClick={save}>登记签署</button></>}>
      <div className="notice" style={{ marginBottom: 14 }}>合同生成不等于合同签订。此处人工登记实际签订日期、外部合同号（可空）与签署依据；签署附件仅内部存档。</div>
      <div className="fieldset">
        <Field label="签订日期 *" err={f.errs.signed_on}><input className="input" type="date" {...f.bind("signed_on")} /></Field>
        <Field label="外部合同号（可空）" hint="留空则对外显示“无外部编号”"><input className="input" {...f.bind("external_ref")} /></Field>
        <Field label="签署依据说明 *" full err={f.errs.signing_note} hint="如：双方签字盖章扫描件、邮件确认（测试环境用虚构依据）"><textarea className="input textarea" {...f.bind("signing_note")} /></Field>
        <Field label="签署附件（可选，≤10MB）" full><input type="file" onChange={(e) => setFile(e.target.files?.[0] || null)} /></Field>
      </div>
    </Modal>
  );
}

function LineRow({ ln, editable, onChanged, onRemove }: { ln: any; editable: boolean; onChanged: () => void; onRemove?: () => void }) {
  const { notify, fail } = useToast();
  const [edit, setEdit] = useState(false);
  const f = useForm({ supply_type: ln.supply_type, name: ln.name, model: ln.model, spec: ln.spec, qty: ln.qty, unit: ln.unit, unit_price: ln.unit_price, tax_rate: String(ln.tax_rate) });
  const save = async () => {
    try {
      await patch(`/contract-lines/${ln.id}/`, { supply_type: f.v.supply_type, name: f.v.name, model: f.v.model, spec: f.v.spec, qty: f.v.qty, unit: f.v.unit, unit_price: f.v.unit_price, tax_rate: f.v.tax_rate || "0" });
      notify("明细已更新（金额由后端按含税口径重算）");
      setEdit(false);
      onChanged();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    }
  };
  if (!edit) {
    return (
      <tr>
        <td>{ln.supply_type || "—"}</td><td>{ln.name || "—"}</td><td>{ln.model || "—"}</td><td className="micro">{ln.spec || "—"}</td>
        <td className="right">{ln.qty}</td><td>{ln.unit}</td><td className="right num">{money(ln.unit_price)}</td>
        <td>{(Number(ln.tax_rate) * 100).toFixed(2)}%</td><td className="right num">{money(ln.line_gross)}</td>
        <td className="rowactions">
          {editable && <button className="btn mini" onClick={() => setEdit(true)}>编辑</button>}
          {editable && onRemove && <button className="btn mini warn" onClick={() => confirm("删除该明细行？") && onRemove()}>删</button>}
        </td>
      </tr>
    );
  }
  return (
    <tr>
      <td><input className="input" list="contract-supply-types" {...f.bind("supply_type")} /></td>
      <td><input className="input" {...f.bind("name")} /></td>
      <td><input className="input" {...f.bind("model")} /></td>
      <td><input className="input" {...f.bind("spec")} /></td>
      <td><input className="input" style={{ width: 70 }} {...f.bind("qty")} /></td>
      <td><input className="input" style={{ width: 60 }} {...f.bind("unit")} /></td>
      <td><input className="input" style={{ width: 100 }} {...f.bind("unit_price")} /></td>
      <td><input className="input" style={{ width: 60 }} {...f.bind("tax_rate")} /></td>
      <td className="right num">{money(ln.line_gross)}</td>
      <td className="rowactions"><button className="btn mini primary" onClick={save}>保存</button><button className="btn mini" onClick={() => setEdit(false)}>取消</button></td>
    </tr>
  );
}

function ContractEditor({ docId, onClose, onRefresh }: { docId: number; onClose: () => void; onRefresh: () => void }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [doc, reloadDoc] = useLoad(() => get<Doc>(`/contract-documents/${docId}/`), [docId]);
  const [rev, reloadRev, revLoading, revErr] = useLoad(() => get<any>(`/contract-revisions/${(doc as Doc)?.current_revision_id || 0}/`), [doc?.current_revision_id, doc?.current_revision_status]);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [previewTick, setPreviewTick] = useState(0);
  const pdfUrl = usePdfPreview(rev ? `/contract-revisions/${rev.id}/preview/` : null, previewTick);
  const draft = rev?.status === "DRAFT";
  const f = useForm<any>({
    delivery_terms: rev?.delivery_terms || "", delivery_place: rev?.delivery_place || "", transport_terms: rev?.transport_terms || "",
    quality_terms: rev?.quality_terms || "", acceptance_terms: rev?.acceptance_terms || "", warranty_terms: rev?.warranty_terms || "",
    after_sales_terms: rev?.after_sales_terms || "", payment_terms: rev?.payment_terms || "", retention_terms: rev?.retention_terms || "",
    invoice_terms: rev?.invoice_terms || "", breach_terms: rev?.breach_terms || "", dispute_terms: rev?.dispute_terms || "", other_terms: rev?.other_terms || "",
    signed_place: rev?.signed_place || "", remark: rev?.remark || "",
  });
  useEffect(() => {
    if (rev) f.setV((x: any) => ({ ...x, ...Object.fromEntries(Object.entries(x).map(([k]) => [k, rev[k] ?? ""])) }));
  }, [rev?.id]);
  const [busy, setBusy] = useState(false);
  const [signing, setSigning] = useState(false);
  const [newLine, setNewLine] = useState(false);
  const refresh = () => (reloadDoc(), reloadRev(), onRefresh());
  const saveTerms = async () => {
    setBusy(true);
    try {
      await patch(`/contract-revisions/${rev.id}/`, { expected_version: rev.lock_version, ...f.v });
      refreshBusinessOptions();
      notify("条款已保存");
      reloadRev();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const render = async () => {
    setBusy(true);
    try {
      await post(`/contract-revisions/${rev.id}/render/`);
      notify("已正式生成并冻结（PDF 存档；尚未签署不代表合同已签）");
      refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const newRevision = async () => {
    try {
      await post(`/contract-documents/${doc.id}/revisions/`, {});
      notify("已创建新版本草稿（旧版 PDF 不变）");
      refresh();
    } catch (e) {
      fail(e);
    }
  };
  const createOrder = async () => {
    if (!confirm(`确认依据已签署的合同 ${doc.internal_code} 登记/确认订单？将生成唯一业绩并锁定项目中标。`)) return;
    setBusy(true);
    try {
      const r = await post(`/contract-documents/${doc.id}/create-order/`, { request_id: `ctord-${doc.id}-${Date.now()}` });
      notify(r?.replayed ? "该合同已确认过订单（重复操作未生成新订单）" : "订单已确认并生成业绩，项目进入合同执行");
      refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const cancelDoc = async () => {
    const reason = prompt("取消合同的原因（必填；已确认订单的合同不能取消）");
    if (!reason) return;
    try {
      await post(`/contract-documents/${doc.id}/cancel/`, { reason });
      notify("合同已取消（未签文档；历史记录保留）");
      onClose();
      onRefresh();
    } catch (e) {
      fail(e);
    }
  };
  const addLine = async (row: any) => {
    try {
      await post(`/contract-revisions/${rev.id}/lines/`, { lines: [row] });
      notify("明细已加入");
      setNewLine(false);
      reloadRev();
    } catch (e) {
      fail(e);
    }
  };
  const removeLine = async (id: number) => {
    try {
      await del(`/contract-lines/${id}/`);
      reloadRev();
    } catch (e) {
      fail(e);
    }
  };
  if (!doc || !rev) return <Modal title="合同编辑" onClose={onClose}>{revLoading && !rev ? <Loading err={revErr} /> : null}</Modal>;
  return (
    <Modal wide title={`${doc.title} · ${doc.internal_code}`} onClose={onClose}
      foot={<>
        <button className="btn" onClick={onClose}>关闭</button>
        <button className="btn" onClick={() => setPreviewTick((n) => n + 1)} title="刷新草稿预览（不推进状态、不存档）">刷新预览</button>
        {draft && <button className="btn" disabled={busy} onClick={saveTerms}>保存条款</button>}
        {draft && <button className="btn primary" disabled={busy} onClick={render} title="正式生成需：双方/明细/必要条款齐全 + 合同模板已批准">正式生成（冻结）</button>}
        {!draft && <button className="btn" onClick={newRevision}>修订新版本</button>}
        {doc.status === "GENERATED" && <button className="btn primary" onClick={() => setSigning(true)}>登记签署</button>}
        {doc.status === "SIGNED" && <button className="btn primary" disabled={busy} onClick={createOrder}>登记/确认订单</button>}
        {doc.status !== "CANCELLED" && can("contract.doc_manage") && <button className="btn warn" onClick={cancelDoc}>取消合同</button>}
      </>}>
      <datalist id="contract-supply-types">{(supplyTypes || []).filter((o: any) => o.active).map((o: any) => <option key={o.id} value={o.name} />)}</datalist>
      <div className="contract-grid">
        <div>
          <div className="notice" style={{ marginBottom: 10 }}>
            状态：{doc.status_label}（V{rev.version}）{doc.quote_code && <> · 来自报价 {doc.quote_code}</>} · 双方：{doc.customer_name} ↔ {doc.legal_entity_name} · 项目：{doc.project_name}
            {doc.order_id && <> · 已确认订单 #<Link to="/execution">{doc.order_id}</Link></>}
            {doc.status === "CANCELLED" && <> · 取消原因：{doc.cancelled_reason}</>}
          </div>
          <div className="fieldset">
            <div className="formfield full"><label>合同明细（V{rev.version}{draft ? " · 草稿可编辑" : " · 已冻结"}）</label>
              <div className="tablewrap" style={{ maxHeight: 260 }}>
                <table className="data">
                  <thead><tr><th>产品类型</th><th>名称</th><th>型号</th><th>规格</th><th className="right">数量</th><th>单位</th><th className="right">含税单价</th><th>税率</th><th className="right">含税金额</th><th /></tr></thead>
                  <tbody>
                    {(rev.lines || []).map((ln: any) => <LineRow key={ln.id} ln={ln} editable={draft} onChanged={reloadRev} onRemove={() => removeLine(ln.id)} />)}
                    {draft && !newLine && <tr><td colSpan={10} className="empty-cell"><button className="btn mini" onClick={() => setNewLine(true)}>+ 添加明细行</button></td></tr>}
                    {draft && newLine && <NewLineRow onSave={addLine} onCancel={() => setNewLine(false)} />}
                  </tbody>
                  {rev.lines?.length > 0 && <tfoot><tr><td colSpan={8} className="right"><b>合同含税总额</b></td><td className="right num"><b>{money(rev.total_gross)}</b></td><td /></tr></tfoot>}
                </table>
              </div>
            </div>
            <Field label="交货期" err={f.errs.delivery_terms} hint={draft ? "正式生成前必填；可下拉直选或自由输入（自动入库）" : undefined}>
              <ComboSelect kind="DELIVERY_TERM" value={f.v.delivery_terms} disabled={!draft} onChange={(val) => f.setV((x: any) => ({ ...x, delivery_terms: val }))} placeholder={rev.delivery_terms || "例如：现货 / 1个月 / 3个月"} />
            </Field>
            <div className="grid2">
              <Field label="交货地点"><input className="input" {...f.bind("delivery_place")} disabled={!draft} /></Field>
              <Field label="运输/交付方式"><input className="input" {...f.bind("transport_terms")} disabled={!draft} /></Field>
              <Field label="质量标准"><input className="input" {...f.bind("quality_terms")} disabled={!draft} /></Field>
              <Field label="验收条款" err={f.errs.acceptance_terms} hint={draft ? "正式生成前必填" : undefined}><input className="input" {...f.bind("acceptance_terms")} disabled={!draft} /></Field>
              <Field label="质保期"><ComboSelect kind="WARRANTY_TERM" value={f.v.warranty_terms} disabled={!draft} onChange={(val) => f.setV((x: any) => ({ ...x, warranty_terms: val }))} placeholder="选择或输入质保期" /></Field>
              <Field label="售后服务"><input className="input" {...f.bind("after_sales_terms")} disabled={!draft} /></Field>
            </div>
            <Field label="付款安排" err={f.errs.payment_terms} hint={draft ? "正式生成前必填；可下拉直选或自由输入（自动入库）" : undefined}>
              <ComboSelect kind="PAYMENT_TERM" value={f.v.payment_terms} disabled={!draft} onChange={(val) => f.setV((x: any) => ({ ...x, payment_terms: val }))} placeholder="例如：30%预付款，70%提货款" />
            </Field>
            <div className="grid2">
              <Field label="质保金条款"><input className="input" {...f.bind("retention_terms")} disabled={!draft} /></Field>
              <Field label="发票条款"><input className="input" {...f.bind("invoice_terms")} disabled={!draft} /></Field>
            </div>
            <Field label="违约责任（公司确认后填写）" full><textarea className="input textarea" {...f.bind("breach_terms")} disabled={!draft} /></Field>
            <Field label="争议解决（公司确认后填写）" full><textarea className="input textarea" {...f.bind("dispute_terms")} disabled={!draft} /></Field>
            <Field label="其他条款" full><textarea className="input textarea" {...f.bind("other_terms")} disabled={!draft} /></Field>
            <Field label="签订地点"><input className="input" {...f.bind("signed_place")} disabled={!draft} /></Field>
            {can("performance.see_amount") && <Field label="内部备注" full><textarea className="input textarea" {...f.bind("remark")} disabled={!draft} /></Field>}
          </div>
          {doc.status === "SIGNED" && (
            <div className="notice" style={{ marginTop: 10 }}>已签署（{dt(doc.signed_on)}）{doc.external_ref ? ` · 外部号 ${doc.external_ref}` : " · 无外部编号"}。签署依据：{doc.signing_note}。签署附件：{doc.signing_attachment_name || "无"}（<a href="#" onClick={(e) => (e.preventDefault(), downloadFile(`/contract-documents/${doc.id}/signing-attachment/`))}>下载</a>）</div>
          )}
        </div>
        <div>
          <div className="formfield full"><label>文档预览（{draft ? "草稿 · 未签署 · 水印" : "正式文档 · 已冻结"})</label>
            {pdfUrl ? <iframe title="合同预览" src={pdfUrl} style={{ width: "100%", height: 560, border: "1px solid #d7dee6", borderRadius: 8 }} /> : <div className="hint">预览加载中…（刷新预览按钮可重新渲染草稿）</div>}
            {!draft && <div className="tagline" style={{ marginTop: 8 }}><button className="btn mini" onClick={() => downloadFile(`/contract-documents/${doc.id}/pdf/`, undefined, `合同-${doc.internal_code}-V${rev.version}.pdf`)}>下载正式 PDF</button>
              <span className="micro">生成时间 {dt(rev.generated_at, true)} · SHA256 {String(rev.pdf_sha256).slice(0, 12)}…</span></div>}
          </div>
        </div>
      </div>
      {signing && <SigningModal doc={doc} onClose={() => setSigning(false)} onSaved={() => (setSigning(false), refresh())} />}
    </Modal>
  );
}

function NewLineRow({ onSave, onCancel }: { onSave: (row: any) => void; onCancel: () => void }) {
  const f = useForm({ supply_type: "", name: "", model: "", spec: "", qty: "1", unit: "台", unit_price: "", tax_rate: "0.13" });
  return (
    <tr>
      <td><input className="input" list="contract-supply-types" {...f.bind("supply_type")} /></td>
      <td><input className="input" {...f.bind("name")} /></td>
      <td><input className="input" {...f.bind("model")} /></td>
      <td><input className="input" {...f.bind("spec")} /></td>
      <td><input className="input" style={{ width: 70 }} {...f.bind("qty")} /></td>
      <td><input className="input" style={{ width: 60 }} {...f.bind("unit")} /></td>
      <td><input className="input" style={{ width: 100 }} {...f.bind("unit_price")} /></td>
      <td><input className="input" style={{ width: 60 }} {...f.bind("tax_rate")} /></td>
      <td />
      <td className="rowactions"><button className="btn mini primary" disabled={!f.v.name || !f.v.unit_price} onClick={() => onSave(f.v)}>加入</button><button className="btn mini" onClick={onCancel}>取消</button></td>
    </tr>
  );
}

function NewContractModal({ onClose, onSaved }: { onClose: () => void; onSaved: (id: number) => void }) {
  const { notify, fail } = useToast();
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const f = useForm<any>({ project: "", legal_entity: "", customer: "", source_quote_revision: "", title: "" });
  const [sel, setSel] = useState<Record<string, any>>({});
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      const r = await post("/contract-documents/", {
        project: f.v.project || null, legal_entity: f.v.legal_entity || null, customer: f.v.customer || null,
        source_quote_revision: f.v.source_quote_revision || null, title: f.v.title || undefined,
        request_id: `ct-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      });
      notify("合同草稿已创建（编号由系统生成；明细与双方可编辑）");
      onSaved(r.id);
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal wide title="新建合同草稿" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.project || !f.v.legal_entity || !f.v.customer} onClick={save}>创建草稿</button></>}>
      <div className="notice" style={{ marginBottom: 14 }}>合同要求真实项目。可从已冻结的正式报价版本带入双方与明细（备件合同可无报价线下起草）。</div>
      <div className="fieldset">
        <Field label="项目 *"><SearchSelect endpoint="/projects/options/" value={f.v.project} selected={sel.project} onChange={(id, opt) => { setSel((s) => ({ ...s, project: opt })); f.setV((x: any) => ({ ...x, project: id })); }} rowLabel={(o: any) => `${o.code} · ${o.name}`} placeholder="搜索项目（服务端搜索）" /></Field>
        <Field label="出具主体 *"><select className="select" {...f.bind("legal_entity")}><option value="">请选择</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select></Field>
        <Field label="客户 *"><SearchSelect endpoint="/accounts/options/" value={f.v.customer} selected={sel.customer} onChange={(id, opt) => { setSel((s) => ({ ...s, customer: opt })); f.setV((x: any) => ({ ...x, customer: id })); }} rowLabel={(o: any) => o.name} placeholder="搜索客户（服务端搜索）" /></Field>
        <Field label="关联正式报价（可选）" hint="仅已冻结非试用版本；选择后自动带出主体/客户/明细">
          <SearchSelect endpoint="/quotations/options/" value={f.v.source_quote_revision} selected={sel.quote}
            onChange={(id, opt) => {
              setSel((s) => ({ ...s, quote: opt }));
              f.setV((x: any) => ({ ...x, source_quote_revision: id }));
              if (opt) {
                setSel((s) => ({ ...s, customer: opt.customer ? { id: opt.customer, name: opt.customer_name } : undefined, project: opt.project ? { id: opt.project, code: "", name: opt.project_name } : undefined }));
                f.setV((x: any) => ({ ...x, legal_entity: opt.legal_entity || "", customer: opt.customer || "", project: opt.project || "" }));
              }
            }}
            rowLabel={(o: any) => `${o.code} · ${o.customer_name} · ${o.project_name || "（无项目）"}`} placeholder="搜索报价编号/客户" />
        </Field>
        <Field label="合同标题" full><input className="input" {...f.bind("title")} placeholder="工业产品购销合同" /></Field>
      </div>
    </Modal>
  );
}

export default function Contracts({ embedded = false }: { embedded?: boolean }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [list, reload, loading, err] = useLoad(() => get<Doc[]>(`/contract-documents/${qs({ q, status })}`), [q, status], 30000);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);
  const [previewDoc, setPreviewDoc] = useState<Doc | null>(null);
  const removeDoc = async (d: Doc) => {
    if (!confirm(`确定删除合同文档「${d.internal_code}」？此操作不可撤销。`)) return;
    try {
      await del(`/contract-documents/${d.id}/`);
      notify(`已删除合同 ${d.internal_code}`);
      reload();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      {!embedded && (
        <PageHead k="CONTRACT MANAGEMENT" title="合同管理" sub="工业品通用合同：草稿 → 正式生成 → 人工登记签署 → 确认订单 → 履约。生成/预览不创建业绩，签署不能由系统伪造。">
          <button className="btn primary" onClick={() => setCreating(true)}>+ 新建合同</button>
        </PageHead>
      )}
      <div className="toolbar">
        <input className="input" placeholder="搜索合同编号、标题、客户、项目" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">全部状态</option><option value="DRAFT">草稿</option><option value="GENERATED">已生成</option><option value="SIGNED">已签署</option><option value="CANCELLED">已取消</option>
        </select>
        {embedded && <button className="btn primary" onClick={() => setCreating(true)}>+ 新建合同</button>}
      </div>
      <div className="card">
        {loading && !list ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>合同编号</th><th>标题</th><th>项目</th><th>客户</th><th>主体</th><th className="right">含税总额</th><th>状态</th><th>签署/外部号</th><th /></tr></thead>
              <tbody>
                {(list || []).map((d) => (
                  <tr key={d.id}>
                    <td><b>{d.internal_code}</b><div className="micro">V{d.current_revision_version || 1}{d.quote_code ? ` · 报价 ${d.quote_code}` : ""}</div></td>
                    <td>{d.title}</td>
                    <td><Link to={`/projects/${d.project}`}>{d.project_name}</Link></td>
                    <td>{d.customer_name}</td>
                    <td>{d.legal_entity_name}</td>
                    <td className="right num">{money(d.total_gross)}</td>
                    <td><span className={`chip ${d.status === "CANCELLED" ? "gray" : d.status === "SIGNED" ? "ok" : ""}`}>{d.status_label}</span></td>
                    <td className="micro">{d.signed_on ? dt(d.signed_on) : "—"}{d.external_ref ? ` · ${d.external_ref}` : ""}</td>
                    <td className="rowactions">
                      <button className="btn mini primary" onClick={() => setEditing(d.id)}>打开</button>
                      <button className="btn mini" onClick={() => setPreviewDoc(d)}>预览 PDF</button>
                      <button className="btn mini" onClick={() => downloadFile(`/contract-documents/${d.id}/pdf/`, undefined, `合同-${d.internal_code}.pdf`)}>下载 PDF</button>
                      {can("contract.delete") && <button className="btn mini warn" onClick={() => removeDoc(d)}>删除</button>}
                    </td>
                  </tr>
                ))}
                {list && list.length === 0 && <tr><td colSpan={9} className="empty-cell">暂无合同。可从报价“生成合同”或直接新建备件合同。</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {creating && <NewContractModal onClose={() => setCreating(false)} onSaved={(id) => (setCreating(false), setEditing(id), reload())} />}
      {editing && <ContractEditor docId={editing} onClose={() => setEditing(null)} onRefresh={reload} />}
      {previewDoc && (
        <Modal wide title={`合同预览 · ${previewDoc.internal_code}`} onClose={() => setPreviewDoc(null)}>
          <iframe className="pdfframe" src={`/api/contract-documents/${previewDoc.id}/pdf/?inline=1`} title={previewDoc.internal_code} />
        </Modal>
      )}
    </>
  );
}
