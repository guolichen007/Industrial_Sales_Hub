import { useState } from "react";
import { Link } from "react-router-dom";
import { dt, get, money, post, qs, todayBusinessDate } from "../api";
import { useAuth } from "../auth";
import { EXECUTION_PHASES, msLabel } from "../options";
import { Chip, Field, Loading, Modal, PageHead, TrackStatusCell, useForm, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";

export function OrderForm({ project, onClose, onSaved }: { project: any; quotes?: any[]; onClose: () => void; onSaved: () => void }) {
  const { can, me } = useAuth();
  const { notify, fail } = useToast();
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [key] = useState(() => `ord-${project.id}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`);
  const f = useForm<any>({ basis: "CONTRACT", quote: "", quote_revision: "", legal_entity: "", order_ref: "", signed_on: todayBusinessDate(), contract_amount: "", product_summary: "", reason: "" });
  const [lines, setLines] = useState<any[]>([{ supply_type: "", name: "", qty: "1", unit: "台" }]);
  const [busy, setBusy] = useState(false);
  const leaderOnly = f.v.basis === "LEADER" || me!.flags.performance_confirm_mode === "AND";
  const canConfirmNow = !leaderOnly || can("performance.approve");
  const noRef = f.v.basis !== "LEADER" && !f.v.order_ref.trim();
  const setLine = (i: number, k: string, v: string) => setLines((ls) => ls.map((l, j) => (j === i ? { ...l, [k]: v } : l)));
  const save = async (confirmNow: boolean) => {
    setBusy(true);
    try {
      const cleanLines = lines.filter((l) => (l.name || l.supply_type) && Number(l.qty) > 0).map((l) => ({ supply_type: l.supply_type, name: l.name, qty: String(l.qty), unit: l.unit }));
      await post("/order-confirmations/", {
        project: project.id, basis: f.v.basis, quote: f.v.quote || null, quote_revision: f.v.quote_revision || null, legal_entity: f.v.legal_entity || undefined, order_ref: f.v.order_ref,
        signed_on: f.v.signed_on || null, ...(can("order.amount") ? { contract_amount: f.v.contract_amount || null } : {}), product_summary: f.v.product_summary, reason: f.v.reason,
        supply_lines: cleanLines, idempotency_key: key, confirm_now: confirmNow,
      });
      notify(confirmNow ? "已确认：业绩已生成，项目进入合同执行" : "已登记，待确认");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal wide title={`登记合同 / 订单确认 · ${project.name}`} onClose={onClose}
      foot={<>
        <button className="btn" onClick={onClose}>取消</button>
        <button className="btn" disabled={busy} onClick={() => save(false)}>仅登记</button>
        <button className="btn primary" disabled={busy || !canConfirmNow} onClick={() => save(true)} title={canConfirmNow ? "" : "需由部门负责人确认"}>登记并确认业绩</button>
      </>}>
      <div className="notice" style={{ marginBottom: 14 }}>
        业绩确认规则（{me!.flags.performance_confirm_mode === "AND" ? "合同/订单 且 负责人确认" : "合同/订单 或 负责人确认"}）。外部合同/订单号可空（无号时须在说明中写明依据）；同一出具主体下有效编号不能重复；重复提交不会生成两条业绩。
      </div>
      <div className="fieldset">
        <Field label="确认依据 *">
          <select className="select" {...f.bind("basis")}><option value="CONTRACT">合同</option><option value="ORDER">订单</option><option value="LEADER">负责人确认（无合同/订单号）</option></select>
        </Field>
        <Field label="关联报价（可选，固定版本）" hint="搜索本项目已冻结正式报价版本；选择后自动带出出具主体与客户">
          <SearchSelect endpoint="/quotations/options/" params={{ project: String(project.id) }}
            value={f.v.quote_revision}
            onChange={(id, opt) => f.setV((x: any) => ({ ...x, quote_revision: id, quote: opt?.quote || "", legal_entity: opt?.legal_entity || "" }))}
            rowLabel={(o: any) => `${o.code} · ${o.customer_name} · ${o.quote_date}`}
            placeholder="搜索报价编号/客户（服务端搜索）" />
        </Field>
        {!f.v.quote && (
          <Field label="出具主体 *" err={f.errs.legal_entity}>
            <select className="select" {...f.bind("legal_entity")}><option value="">请选择</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
          </Field>
        )}
        {f.v.basis !== "LEADER" && <Field label="合同/订单号（可空）" err={f.errs.order_ref} hint={noRef ? "留空需在说明中写明依据（纸质合同/邮件订单/负责人确认）" : undefined}><input className="input" {...f.bind("order_ref")} /></Field>}
        <Field label="签订日期"><input className="input" type="date" {...f.bind("signed_on")} /></Field>
        {can("order.amount") ? <Field label="合同金额（含税）" err={f.errs.contract_amount}><input className="input" {...f.bind("contract_amount")} inputMode="decimal" /></Field>
          : <Field label="合同金额"><div className="hint" style={{ paddingTop: 8 }}>由负责人或商务录入（财务本期不维护金额）</div></Field>}
        <Field label="结构化供货明细（产品类型为统一字典）" full>
          <datalist id="supply-type-list">{(supplyTypes || []).filter((o: any) => o.active).map((o: any) => <option key={o.id} value={o.name} />)}</datalist>
          <div className="tablewrap" style={{ maxHeight: 200 }}>
            <table className="data">
              <thead><tr><th>产品类型</th><th>名称/型号</th><th>数量</th><th>单位</th><th /></tr></thead>
              <tbody>
                {lines.map((l, i) => (
                  <tr key={i}>
                    <td><input className="input" list="supply-type-list" value={l.supply_type} onChange={(e) => setLine(i, "supply_type", e.target.value)} /></td>
                    <td><input className="input" placeholder="名称 / 型号" value={l.name} onChange={(e) => setLine(i, "name", e.target.value)} /></td>
                    <td><input className="input" style={{ width: 80 }} inputMode="decimal" value={l.qty} onChange={(e) => setLine(i, "qty", e.target.value)} /></td>
                    <td><input className="input" style={{ width: 70 }} value={l.unit} onChange={(e) => setLine(i, "unit", e.target.value)} /></td>
                    <td><button className="btn mini warn" disabled={lines.length <= 1} onClick={() => setLines((ls) => ls.filter((_, j) => j !== i))}>删</button></td>
                  </tr>
                ))}
                <tr><td colSpan={5}><button className="btn mini" onClick={() => setLines((ls) => [...ls, { supply_type: "", name: "", qty: "1", unit: "台" }])}>+ 添加供货行</button>
                  <span className="micro" style={{ marginLeft: 10 }}>从报价确认时未填则自动复制该报价版本明细</span></td></tr>
              </tbody>
            </table>
          </div>
        </Field>
        <Field label="供货产品（摘要，可选）" full><input className="input" {...f.bind("product_summary")} placeholder="留空时由结构化供货行自动生成" /></Field>
        <Field label={f.v.basis === "LEADER" ? "确认理由 *" : noRef ? "依据说明 *（无外部编号必填）" : "说明"} full err={f.errs.reason}><textarea className="input textarea" {...f.bind("reason")} /></Field>
      </div>
    </Modal>
  );
}

export default function Execution() {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  // 5753b5f 审查 R76-P1-01：默认“中标跟踪中”（已中标或已签约、未全部完结），可切换“含已完结”；旧执行阶段保留为高级筛选
  const [scope, setScope] = useState("1");
  const [exec, setExec] = useState("");
  const [projects, , loading, err] = useLoad(() => get<any[]>("/projects/" + qs({ tracking: scope, execution_phase: exec })), [scope, exec], 30000);
  const [orders, reloadOrders] = useLoad(() => (can("order.access") ? get<any[]>("/order-confirmations/") : Promise.resolve([])), [], 30000);
  const confirm_ = async (o: any) => {
    try {
      await post(`/order-confirmations/${o.id}/confirm/`);
      notify("已确认并生成业绩");
      reloadOrders();
    } catch (e) {
      fail(e);
    }
  };
  const setAmount = async (o: any) => {
    const v = prompt(`合同 ${o.order_ref || "（负责人确认）"} 的含税金额`, o.contract_amount || "");
    if (v === null || v === "") return;
    try {
      await post(`/order-confirmations/${o.id}/amount/`, { contract_amount: v });
      notify("合同金额已更新，订单业绩金额已同步");
      reloadOrders();
    } catch (e) {
      fail(e);
    }
  };
  const revoke = async (o: any) => {
    const reason = prompt("撤销原因（必填，将保留记录）");
    if (!reason) return;
    try {
      await post(`/order-confirmations/${o.id}/revoke/`, { reason });
      notify("已撤销，关联业绩标记为已撤销");
      reloadOrders();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <PageHead k="PROJECT EXECUTION" title="项目执行" sub={can("update.execution.write") ? "中标后的执行进度由商务助理与财务更新；销售可随时查看。页面每 30 秒自动刷新。" : "查看已签约项目的执行进度（安全摘要，不含金额）。页面每 30 秒自动刷新。"} />
      <div className="toolbar">
        <select className="select" value={scope} onChange={(e) => setScope(e.target.value)} title="项目范围">
          <option value="1">中标跟踪中（默认）</option><option value="all">全部已中标/已签约（含已完结）</option>
        </select>
        <select className="select" value={exec} onChange={(e) => setExec(e.target.value)} title="旧执行阶段（高级筛选）"><option value="">执行阶段：不限</option>{EXECUTION_PHASES.map((x) => <option key={x}>{x}</option>)}</select>
      </div>
      <div className="grid">
        {loading && !projects ? <Loading err={err} /> : (projects || []).map((p) => <ExecCard key={p.id} p={p} />)}
        {projects && projects.length === 0 && <div className="card"><div className="empty">没有符合条件的项目</div></div>}
      </div>
      {can("finance.read") && <FinancePanel />}
      {can("order.access") && (
        <div className="card cardpad" style={{ marginTop: 20 }}>
          <div className="sectionhead"><h2>合同 / 订单确认记录</h2><small>业绩归集的唯一受控入口 · 状态机 待确认 → 已确认 → 已撤销</small></div>
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>项目</th><th>依据</th><th>编号</th><th>内部编号</th><th>出具主体</th><th>客户</th>{can("order.amount") && <th>报价版本</th>}{can("order.amount") && <th className="right">合同金额</th>}<th>状态</th><th>确认</th><th /></tr></thead>
              <tbody>
                {(orders || []).map((o) => (
                  <tr key={o.id}>
                    <td><Link to={`/projects/${o.project}`}>{o.project_name}</Link></td><td>{o.basis_label}</td><td>{o.order_ref || "无外部编号"}</td><td className="micro">{o.internal_code || "—"}{o.contract_code && <div>合同 {o.contract_code}</div>}</td><td>{o.legal_entity_name}</td><td>{o.customer_name || "—"}</td>
                    {can("order.amount") && <td className="micro">{o.quote_code || "—"}</td>}
                    {can("order.amount") && <td className="right num">{o.contract_amount ? Number(o.contract_amount).toLocaleString("zh-CN", { minimumFractionDigits: 2 }) : "—"}</td>}
                    <td><Chip s={o.status_label} /></td><td className="micro">{o.confirmed_by_name}{o.revoke_reason && <div>撤销：{o.revoke_reason}</div>}</td>
                    <td className="rowactions">
                      {o.status === "DRAFT" && can("order.confirm") && <button className="btn mini primary" onClick={() => confirm_(o)}>确认</button>}
                      {o.status !== "REVOKED" && can("order.amount") && <button className="btn mini" onClick={() => setAmount(o)}>{o.contract_amount ? "改金额" : "补录金额"}</button>}
                      {o.status === "CONFIRMED" && can("order.revoke") && <button className="btn mini warn" onClick={() => revoke(o)}>撤销</button>}
                    </td>
                  </tr>
                ))}
                {orders && orders.length === 0 && <tr><td colSpan={9} className="empty-cell">暂无记录。请在项目详情中“登记合同/订单”。</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}

function ExecCard({ p }: { p: any }) {
  // acc7198 审查 R77-P2-04：状态摘要与多合同/需重新确认标识直接取列表数据；只有存在旧执行节点的卡片才请求详情（节点进度条），减少每 30 秒的逐卡请求
  const hasMs = (p.milestone_total || 0) > 0;
  const [d] = useLoad(() => (hasMs ? get(`/projects/${p.id}/`) : Promise.resolve(null)), [p.id, hasMs], 30000);
  const st = p.status || {};
  return (
    <div className="card cardpad">
      <div className="sectionhead">
        <div><Link className="link" to={`/projects/${p.id}`} style={{ fontWeight: 750 }}>{p.name}</Link> <span className="micro">{p.code} · {p.sales_owner_name}</span></div>
        <span><Chip s={p.execution_phase} /></span>
      </div>
      {p.status && (p.status.delivery || p.status.payment) ? <TrackStatusCell s={p.status} /> : <div className="micro">交付/资金尚未录入</div>}
      {st.needs_reconfirmation && <div className="micro" style={{ marginBottom: 6 }}><b style={{ color: "#b55c5c" }}>完结需重新确认（合同变化或缺少覆盖确认）</b></div>}
      {!hasMs ? <div className="sub">尚未建立执行节点</div> : d ? (d.milestones.length ? (
        <div className="progress-rail">
          {d.milestones.map((m: any) => <div key={m.id} className={"progress-tile " + (m.state === "DONE" ? "done" : m.state === "IN_PROGRESS" || m.state === "DELAYED" ? "current" : "")} title={m.note}>{m.stage}<br />{msLabel(m.state)}</div>)}
        </div>
      ) : <div className="sub">尚未建立执行节点</div>) : <div className="sub">加载中…</div>}
    </div>
  );
}

function PayModal({ order, onClose, onSaved }: { order: any; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const f = useForm<any>({ kind: "ADVANCE", amount: "", received_on: todayBusinessDate(), receipt_ref: "", note_private: "", over_reason: "", retention_plan: "" });
  const [busy, setBusy] = useState(false);
  // P4.1：request_id 在弹窗生命周期内保持稳定——网络重试复用同一标识，服务端幂等去重
  const [rid] = useState(() => `pay-${order.id}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`);
  const save = async () => {
    setBusy(true);
    try {
      await post(`/orders/${order.id}/payments/`, { ...f.v, retention_plan: f.v.kind === "RETENTION_RECEIPT" ? f.v.retention_plan || null : null, request_id: rid });
      notify("回款已登记（金额由后端权威计算）");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={`登记回款 · ${order.internal_code || order.order_ref || "合同"}`} onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.amount} onClick={save}>登记</button></>}>
      <div className="notice" style={{ marginBottom: 12 }}>发票与回款分开统计：开具发票不等于实际到账。质保金到账需选择对应质保金计划并计入总实收；退款将冲减实收，且不得超过可退款余额。</div>
      <div className="fieldset">
        <Field label="类型 *"><select className="select" {...f.bind("kind")}>
          <option value="ADVANCE">预付款</option><option value="RECEIPT">其他回款</option><option value="RETENTION_RECEIPT">质保金到账</option><option value="REFUND">退款</option>
        </select></Field>
        {f.v.kind === "RETENTION_RECEIPT" && (
          <Field label="质保金计划 *" err={f.errs.retention_plan}>
            <select className="select" {...f.bind("retention_plan")}>
              <option value="">请选择</option>{(order.retention?.plans || []).filter((x: any) => x.status === "ACTIVE").map((x: any) => (
                <option key={x.id} value={x.id}>V{x.version} · 计划 {money(x.amount)} · 未收 {money(x.unreceived)} · 到期 {x.due_on || "待补齐"}</option>))}
            </select>
          </Field>
        )}
        <Field label="金额 *" err={f.errs.amount}><input className="input" {...f.bind("amount")} inputMode="decimal" /></Field>
        <Field label="实际到账日期 *" err={f.errs.received_on}><input className="input" type="date" {...f.bind("received_on")} /></Field>
        <Field label="凭据号" hint="同一合同下有效凭据号不能重复"><input className="input" {...f.bind("receipt_ref")} /></Field>
        <Field label="超收例外说明" full hint="回款将超过合同应收时必填（确属多付/代付等例外）"><input className="input" {...f.bind("over_reason")} /></Field>
        <Field label="内部备注（不进入销售视图）" full><textarea className="input textarea" {...f.bind("note_private")} /></Field>
      </div>
    </Modal>
  );
}

function InvoiceModal({ order, onClose, onSaved }: { order: any; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const f = useForm({ kind: "VAT", invoice_number: "", issued_on: todayBusinessDate(), gross_amount: "", note_private: "" });
  const [busy, setBusy] = useState(false);
  // P4.1：request_id 弹窗内稳定，重试复用同一标识
  const [rid] = useState(() => `inv-${order.id}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`);
  const save = async () => {
    setBusy(true);
    try {
      await post(`/orders/${order.id}/invoices/`, { ...f.v, request_id: rid });
      notify("开票已登记（与回款分开统计）");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={`登记开票 · ${order.internal_code || order.order_ref || "合同"}`} onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.gross_amount} onClick={save}>登记</button></>}>
      <div className="fieldset">
        <Field label="票据类型"><select className="select" {...f.bind("kind")}><option value="VAT">增值税发票</option><option value="OTHER">其他票据</option></select></Field>
        <Field label="发票/票据号" hint="同一合同下有效票号不能重复"><input className="input" {...f.bind("invoice_number")} /></Field>
        <Field label="开票日期 *"><input className="input" type="date" {...f.bind("issued_on")} /></Field>
        <Field label="开票金额 *" err={f.errs.gross_amount}><input className="input" {...f.bind("gross_amount")} inputMode="decimal" /></Field>
        <Field label="内部备注" full><textarea className="input textarea" {...f.bind("note_private")} /></Field>
      </div>
    </Modal>
  );
}

function RetentionModal({ order, onClose, onSaved }: { order: any; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const f = useForm({ mode: "ratio", ratio: "0.10", amount: "", due_on: "", diff_note: "" });
  const [busy, setBusy] = useState(false);
  // P4.1：request_id 弹窗内稳定，重试复用同一标识
  const [rid] = useState(() => `ret-${order.id}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`);
  const save = async () => {
    setBusy(true);
    try {
      await post(`/orders/${order.id}/retentions/`, {
        manual_amount: f.v.mode === "manual",
        ratio: f.v.mode === "ratio" ? f.v.ratio : "0",
        amount: f.v.mode === "manual" ? f.v.amount : undefined,
        due_on: f.v.due_on || null, diff_note: f.v.diff_note,
        request_id: rid,
      });
      notify("质保金计划已设置（调整会生成新版本并保留历史）");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={`设置/调整质保金 · ${order.internal_code || order.order_ref || "合同"}`} onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy} onClick={save}>保存计划</button></>}>
      <div className="notice" style={{ marginBottom: 12 }}>默认金额 = 合同含税金额 × 比例（后端舍入）；协议确定金额需填写差异原因。调整 = 新版本替代旧计划，历史不丢失。</div>
      <div className="fieldset">
        <Field label="金额方式">
          <select className="select" {...f.bind("mode")}><option value="ratio">按比例计算</option><option value="manual">协议确定金额</option></select>
        </Field>
        {f.v.mode === "ratio" ? <Field label="质保金比例" hint="0.10 表示 10%"><input className="input" {...f.bind("ratio")} /></Field>
          : <Field label="协议金额 *" err={f.errs.amount}><input className="input" {...f.bind("amount")} inputMode="decimal" /></Field>}
        <Field label="到期日" hint="留空 = 待补齐（不假装未来）"><input className="input" type="date" {...f.bind("due_on")} /></Field>
        {f.v.mode === "manual" && <Field label="差异原因 *" full><input className="input" {...f.bind("diff_note")} /></Field>}
      </div>
    </Modal>
  );
}

function FinancePanel() {
  const { notify, fail } = useToast();
  const [tab, setTab] = useState("payments");
  const [q, setQ] = useState("");
  const [data, reload] = useLoad(() => get<any>(`/finance/orders/${qs({ q })}`), [q], 30000);
  const [due, setDue] = useState("all");
  const [dueData, reloadDue] = useLoad(() => get<any>(`/finance/retention-due/${qs({ due })}`), [due], 30000);
  const [modal, setModal] = useState<any>(null);
  const [detail, setDetail] = useState<any>(null);
  const [payments, setPayments] = useState<any[]>([]);
  const [invoices, setInvoices] = useState<any[]>([]);
  const refresh = () => (reload(), reloadDue());
  const openDetail = (o: any) => {
    get<any>(`/orders/${o.order_id}/finance/`).then((d) => {
      setDetail(d);
      setPayments(d.payments || []);
      setInvoices(d.invoices || []);
    }).catch(fail);
  };
  const reverse = async (kind: "payments" | "invoices", id: number) => {
    const reason = prompt("冲销/冲红原因（必填，将追加反向凭证并保留历史）");
    if (!reason) return;
    try {
      await post(`/finance/${kind}/${id}/reverse/`, { reason });
      notify("已冲销（追加反向凭证，原记录保留）");
      refresh();
      if (detail) openDetail({ order_id: detail.order_id });
    } catch (e) {
      fail(e);
    }
  };
  const dueLabel: Record<string, string> = { overdue: "已逾期", today: "今日到期", "7d": "7天内到期", "30d": "30天内到期", later: "未到期", cleared: "已收清", pending: "待补齐" };
  return (
    <div className="card cardpad" style={{ marginTop: 20 }}>
      <div className="sectionhead"><h2>财务执行（回款明细 / 质保金到期）</h2><small>仅负责人与财务可见 · 金额由后端权威计算 · 发票与回款分开统计</small></div>
      {data && (
        <div className="grid cols4" style={{ margin: "10px 0" }}>
          <div className="card kpi"><div className="orb" /><div className="label">应收合计（待补充不计 0）</div><div className="value" style={{ fontSize: 20 }}>{data.totals.receivable ? money(data.totals.receivable) : "待补充"}</div></div>
          <div className="card kpi"><div className="orb" /><div className="label">待收合计</div><div className="value" style={{ fontSize: 20 }}>{money(data.totals.unreceived)}</div></div>
          <div className="card kpi"><div className="orb" /><div className="label">已实收 / 已开票</div><div className="value" style={{ fontSize: 20 }}>{money(data.totals.received)} / {money(data.totals.invoiced)}</div></div>
          <div className="card kpi"><div className="orb" /><div className="label">质保金未收合计</div><div className="value" style={{ fontSize: 20 }}>{money(data.totals.retention_unreceived)}</div></div>
        </div>
      )}
      <div className="toolbar">
        <div className="tagline">
          <button className={`btn mini ${tab === "payments" ? "primary" : ""}`} onClick={() => setTab("payments")}>回款明细</button>
          <button className={`btn mini ${tab === "retention" ? "primary" : ""}`} onClick={() => setTab("retention")}>质保金到期</button>
        </div>
        {tab === "payments" && <input className="input" placeholder="搜索合同编号/客户/项目" value={q} onChange={(e) => setQ(e.target.value)} />}
        {tab === "retention" && (
          <select className="select" value={due} onChange={(e) => setDue(e.target.value)}>
            <option value="all">全部</option><option value="overdue">已逾期</option><option value="today">今日到期</option><option value="7d">7天内</option><option value="30d">30天内</option>
          </select>
        )}
      </div>
      {tab === "payments" && (
        <div className="tablewrap">
          <table className="data">
            <thead><tr><th>合同</th><th>客户 / 项目</th><th className="right">应收</th><th className="right">实收</th><th className="right">未收</th><th className="right">已开票</th><th className="right">质保未收</th><th /></tr></thead>
            <tbody>
              {(data?.rows || []).map((o: any) => (
                <tr key={o.order_id}>
                  <td><b>{o.internal_code}</b>{o.order_ref && <div className="micro">{o.order_ref}</div>}</td>
                  <td className="micro">{o.customer_name}<div>{o.project_name}</div></td>
                  <td className="right num">{o.receivable ? money(o.receivable) : <span className="micro" style={{ color: "#b55c5c" }}>待补充</span>}</td>
                  <td className="right num">{money(o.received)}</td>
                  <td className="right num" style={o.over_received ? { color: "#b55c5c" } : undefined}>{o.unreceived !== null ? money(o.unreceived) : "—"}{o.over_received && " 超收"}</td>
                  <td className="right num">{money(o.invoiced)}</td>
                  <td className="right num">{money(o.retention.total_unreceived)}</td>
                  <td className="rowactions">
                    <button className="btn mini" onClick={() => setModal({ kind: "pay", order: { id: o.order_id, ...o } })}>登记回款</button>
                    <button className="btn mini" onClick={() => setModal({ kind: "invoice", order: { id: o.order_id, ...o } })}>登记开票</button>
                    <button className="btn mini" onClick={() => setModal({ kind: "retention", order: { id: o.order_id, ...o } })}>设置质保金</button>
                    <button className="btn mini" onClick={() => openDetail(o)}>明细/冲销</button>
                  </td>
                </tr>
              ))}
              {data && data.rows.length === 0 && <tr><td colSpan={8} className="empty-cell">暂无已确认合同（无真实基数显示“待补充”，不伪造金额）</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {tab === "retention" && (
        <div className="tablewrap">
          {dueData && (
            <div className="grid cols4" style={{ marginBottom: 10 }}>
              <div className="card kpi"><div className="orb" /><div className="label">已逾期</div><div className="value" style={{ fontSize: 18 }}>{dueData.buckets.overdue.count} 项 {money(dueData.buckets.overdue.amount)}</div></div>
              <div className="card kpi"><div className="orb" /><div className="label">今日到期</div><div className="value" style={{ fontSize: 18 }}>{dueData.buckets.today.count} 项 {money(dueData.buckets.today.amount)}</div></div>
              <div className="card kpi"><div className="orb" /><div className="label">7天内到期</div><div className="value" style={{ fontSize: 18 }}>{dueData.buckets["7d"].count} 项 {money(dueData.buckets["7d"].amount)}</div></div>
              <div className="card kpi"><div className="orb" /><div className="label">30天内到期</div><div className="value" style={{ fontSize: 18 }}>{dueData.buckets["30d"].count} 项 {money(dueData.buckets["30d"].amount)}</div></div>
            </div>
          )}
          <table className="data">
            <thead><tr><th>合同</th><th>客户 / 项目</th><th>到期日</th><th>状态</th><th className="right">计划质保金</th><th className="right">已收</th><th className="right">未收</th></tr></thead>
            <tbody>
              {(dueData?.rows || []).map((r: any) => (
                <tr key={r.plan_id}>
                  <td><b>{r.internal_code}</b></td>
                  <td className="micro">{r.customer_name}<div>{r.project_name}</div></td>
                  <td>{r.due_on ? dt(r.due_on) : <span className="micro" style={{ color: "#b55c5c" }}>待补齐</span>}</td>
                  <td><span className={`chip ${(r.due_status === "overdue" || r.due_status === "today") ? "warn" : ""}`}>{dueLabel[r.due_status] || r.due_status}</span></td>
                  <td className="right num">{money(r.amount)}</td>
                  <td className="right num">{money(r.received)}</td>
                  <td className="right num">{money(r.unreceived)}</td>
                </tr>
              ))}
              {dueData && dueData.rows.length === 0 && <tr><td colSpan={7} className="empty-cell">暂无符合条件的质保金计划</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {detail && (
        <Modal title={`财务明细与冲销 · ${detail.internal_code}`} onClose={() => setDetail(null)}
          foot={<button className="btn" onClick={() => setDetail(null)}>关闭</button>}>
          <div className="fieldset">
            <div className="formfield full"><label>回款记录（冲销 = 追加反向凭证，不物理删除）</label>
              <div className="tablewrap" style={{ maxHeight: 220 }}>
                <table className="data"><thead><tr><th>类型</th><th className="right">金额</th><th>到账日</th><th>凭据</th><th>状态</th><th /></tr></thead><tbody>
                  {(payments || []).map((x: any) => (
                    <tr key={x.id}><td>{x.kind_label}</td><td className="right num">{money(x.amount)}</td><td>{x.received_on}</td><td>{x.receipt_ref || "—"}</td>
                      <td>{x.void ? "已冲销" : x.is_reversal ? "反向凭证" : "有效"}</td>
                      <td>{!x.void && !x.is_reversal && x.kind !== "REFUND" && <button className="btn mini warn" onClick={() => reverse("payments", x.id)}>冲销</button>}</td></tr>
                  ))}
                  {payments.length === 0 && <tr><td colSpan={6} className="empty-cell">暂无回款</td></tr>}
                </tbody></table>
              </div>
            </div>
            <div className="formfield full"><label>开票记录（冲红 = 红字票据，开票不算回款）</label>
              <div className="tablewrap" style={{ maxHeight: 180 }}>
                <table className="data"><thead><tr><th>类型</th><th>票号</th><th className="right">金额</th><th>开票日</th><th>状态</th><th /></tr></thead><tbody>
                  {(invoices || []).map((x: any) => (
                    <tr key={x.id}><td>{x.kind_label}</td><td>{x.invoice_number || "—"}</td><td className="right num">{money(x.gross_amount)}</td><td>{x.issued_on}</td>
                      <td>{x.void ? "已冲红" : x.is_reversal ? "红字票据" : "有效"}</td>
                      <td>{!x.void && !x.is_reversal && <button className="btn mini warn" onClick={() => reverse("invoices", x.id)}>冲红</button>}</td></tr>
                  ))}
                  {invoices.length === 0 && <tr><td colSpan={6} className="empty-cell">暂无开票</td></tr>}
                </tbody></table>
              </div>
            </div>
          </div>
        </Modal>
      )}
      {modal?.kind === "pay" && <PayModal order={modal.order} onClose={() => setModal(null)} onSaved={() => (setModal(null), refresh())} />}
      {modal?.kind === "invoice" && <InvoiceModal order={modal.order} onClose={() => setModal(null)} onSaved={() => (setModal(null), refresh())} />}
      {modal?.kind === "retention" && <RetentionModal order={modal.order} onClose={() => setModal(null)} onSaved={() => (setModal(null), refresh())} />}
    </div>
  );
}
