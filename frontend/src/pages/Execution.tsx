import { useState } from "react";
import { Link } from "react-router-dom";
import { get, post, qs, todayBusinessDate } from "../api";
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
