import { Link, useNavigate } from "react-router-dom";
import { dt, get } from "../api";
import { useAuth } from "../auth";
import { Chip, Loading, PageHead, TrackStatusCell, useLoad } from "../ui";

function Kpis({ items }: { items: [string, any, string][] }) {
  return (
    <div className="grid cols4" style={{ marginBottom: 20 }}>
      {items.map(([l, v, dlt]) => (
        <div className="card kpi" key={l}>
          <div className="orb" />
          <div className="label">{l}</div>
          <div className="value">{v ?? 0}</div>
          <div className="delta">{dlt}</div>
        </div>
      ))}
    </div>
  );
}

function RecentNewProjects({ projects }: { projects: any[] }) {
  return (
    <div className="card cardpad">
      <div className="sectionhead">
        <h2>最近同事新增项目</h2>
        <Link className="btn mini" to="/projects">进入项目管理 →</Link>
      </div>
      <div className="tablewrap">
        <table className="data">
          <thead><tr><th>项目 / 编号</th><th>行业 · 主机</th><th>阶段</th><th>创建 / 负责同事</th><th>创建时间</th></tr></thead>
          <tbody>
            {(projects || []).map((p) => (
              <tr key={p.id}>
                <td><Link className="link" to={`/projects/${p.id}`}><b>{p.name}</b></Link><div className="micro">{p.code}</div></td>
                <td className="micro">{[p.industry, p.machine_type].filter(Boolean).join(" · ") || "—"}</td>
                <td><Chip s={p.presale_phase} /></td>
                <td className="micro">{p.created_by_name || p.sales_owner_name || "—"}{p.sales_owner_name && p.sales_owner_name !== p.created_by_name ? ` / 销售：${p.sales_owner_name}` : ""}</td>
                <td className="micro">{dt(p.created_at, true)}</td>
              </tr>
            ))}
            {(!projects || projects.length === 0) && <tr><td colSpan={5} className="empty-cell">暂无新增项目</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Timeline({ d }: { d: any }) {
  return (
    <div className="card cardpad">
      <div className="sectionhead"><h2>同事最新项目进展</h2><small>每 30 秒自动刷新</small></div>
      <div className="timeline">
        {(d.recent_updates || []).map((u: any) => (
          <div className="timeitem" key={u.id}>
            <div className="time">{dt(u.at, true)} · <b>{u.by || "同事"}</b> · {u.stream === "PRESALE" ? "售前进展" : "执行交付"}</div>
            <b>{u.title}</b>
            <Link className="sub" to={`/projects/${u.project_id}`}>{u.project_name}</Link>
          </div>
        ))}
        {(!d.recent_updates || d.recent_updates.length === 0) && <div className="sub">暂无最新进展</div>}
      </div>
    </div>
  );
}

function RecentQuotes({ rows }: { rows: any[] }) {
  return (
    <div className="card cardpad">
      <div className="sectionhead">
        <h2>近期三公司报价动态</h2>
        <div className="rowactions">
          <Link className="btn mini" to="/quotes/kelad">科莱德</Link>
          <Link className="btn mini" to="/quotes/field">孚尔德</Link>
          <Link className="btn mini" to="/quotes/bolenteck">博恩特</Link>
        </div>
      </div>
      <div className="tablewrap">
        <table className="data">
          <thead><tr><th>公司</th><th>报价编号</th><th>接收客户 / 项目</th><th>报价同事</th><th>状态</th></tr></thead>
          <tbody>
            {(rows || []).map((q) => (
              <tr key={q.id}>
                <td><span className="chip blue">{q.entity_name}</span></td>
                <td><Link className="link" to={`/quotes/${q.id}`}><b>{q.code}</b></Link></td>
                <td className="micro">{q.recipient_name}{q.project_name ? ` · ${q.project_name}` : ""}</td>
                <td className="micro">{q.owner_name || "—"}</td>
                <td><Chip s={q.status_label} /></td>
              </tr>
            ))}
            {(!rows || rows.length === 0) && <tr><td colSpan={5} className="empty-cell">暂无报价动态</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Todos({ d }: { d: any }) {
  return (
    <div className="card cardpad">
      <div className="sectionhead"><h2>近两周待办</h2><small>来自跟进记录的“下一步”</small></div>
      {(d.todos || []).map((t: any, i: number) => (
        <div className="designline" key={i}>
          <span className="chip amber">{dt(t.date)}</span>
          <div><Link to={`/projects/${t.project_id}`}><b style={{ fontSize: 12 }}>{t.project_name}</b></Link><div className="sub">{t.next_action}</div></div>
        </div>
      ))}
      {(!d.todos || d.todos.length === 0) && <div className="sub">暂无待办</div>}
    </div>
  );
}

function ProjectStatusList({ projects }: { projects: any[] }) {
  return (
    <div className="card cardpad">
      <div className="sectionhead"><h2>项目状态一览</h2><Link className="btn mini" to="/projects">全部项目 →</Link></div>
      <div className="tablewrap">
        <table className="data">
          <thead><tr><th>项目 / 编号</th><th>售前阶段</th><th>交付 / 资金状态</th><th>销售</th></tr></thead>
          <tbody>
            {(projects || []).slice(0, 6).map((p) => (
              <tr key={p.id}>
                <td><Link className="link" to={`/projects/${p.id}`}>{p.name}</Link><div className="micro">{p.code}</div></td>
                <td><Chip s={p.presale_phase} /></td>
                <td><TrackStatusCell s={p.status} /></td>
                <td>{p.sales_owner_name || "—"}</td>
              </tr>
            ))}
            {(!projects || projects.length === 0) && <tr><td colSpan={4} className="empty-cell">暂无项目</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function Dashboard() {
  const { me, can, isSalesRestricted } = useAuth();
  const nav = useNavigate();
  const roleKey = (me!.roles || [me!.role]).join(",") + "|" + (me!.caps || []).length;
  const hasProj = can("project.read");
  const [d, , loading, err, status] = useLoad(() => (hasProj ? get("/dashboard/") : Promise.resolve(null)), [roleKey, hasProj], 30000);
  const [projects] = useLoad(() => (hasProj ? get<any[]>("/projects/" + (isSalesRestricted ? "?mine=1" : "")) : Promise.resolve([])), [roleKey, hasProj], 30000);

  if (!hasProj) {
    return (
      <>
        <PageHead k="WORKSPACE" title="工作台" sub="当前账号尚未分配业务模块查看权限，可在系统设置中由权限管理员下发。">
          {can("user.manage") && <Link className="btn primary" to="/settings">账号与权限下发 →</Link>}
        </PageHead>
      </>
    );
  }
  if (loading && !d) return <Loading err={err} status={status} />;
  if (!d) return <Loading err={err} status={status} />;

  return (
    <>
      <PageHead k="TEAM WORKSPACE" title="团队工作台" sub="实时汇总同事新增项目、最新跟进进展、三公司报价动态与待办事项">
        {can("project.create") && <button className="btn" onClick={() => nav("/projects?new=1")}>+ 新建项目</button>}
        {can("quote.access") && <button className="btn" onClick={() => nav("/quotes/kelad")}>科莱德报价</button>}
        {can("quote.access") && <button className="btn" onClick={() => nav("/quotes/field")}>孚尔德报价</button>}
        {can("quote.access") && <button className="btn primary" onClick={() => nav("/quotes/bolenteck")}>博恩特报价</button>}
      </PageHead>

      <Kpis items={[
        ["活跃项目", d.active_projects, `中标跟踪中 ${d.tracking_projects ?? 0} 个`],
        can("quote.access")
          ? ["三公司报价", d.quote_count ?? 0, `草稿 ${d.quotes_draft ?? 0} · 待跟进 ${d.quotes_open ?? 0}`]
          : ["我的可编项目", d.my_projects ?? 0, "售前与跟踪"],
        can("order.access")
          ? ["待确认合同/订单", d.orders_pending ?? 0, can("finance.read") ? `质保到期预警 ${d.finance_retention_due ?? 0}` : "合同确认与履约"]
          : ["已确认业绩", d.performance_confirmed ?? 0, "可进入业绩展示下载"],
        ["已确认业绩", d.performance_confirmed ?? 0, d.performance_pending != null ? `待核实 ${d.performance_pending} 条` : "对外展示来源"],
      ]} />

      <div className="split" style={{ marginBottom: 18 }}>
        <RecentNewProjects projects={d.recent_projects || []} />
        <Timeline d={d} />
      </div>

      <div className="grid cols2">
        {can("quote.access") ? <RecentQuotes rows={d.recent_quotes || []} /> : <ProjectStatusList projects={projects || []} />}
        <div className="grid" style={{ alignContent: "start" }}>
          <Todos d={d} />
          <div className="card cardpad">
            <div className="sectionhead"><h2>快捷入口与提醒</h2></div>
            <div className="tagline">
              {can("performance.write") && <Link className="btn mini" to="/performance">业绩管理（录入）</Link>}
              {(can("performance.customer_export") || can("case.read")) && <Link className="btn mini primary" to="/showcase">业绩展示（销售下载）</Link>}
              {(can("finance.read") || can("order.access") || can("contract.doc")) && <Link className="btn mini" to="/finance">财务管理</Link>}
              {can("user.manage") && <Link className="btn mini soft" to="/settings">权限下发与系统设置</Link>}
              {can("template.publish") && (d.template_approvals_pending || 0) > 0 && (
                <Link className="btn mini warn" to="/template-approvals">待审批模板：{d.template_approvals_pending} 项</Link>
              )}
              {(d.milestone_alerts || []).length > 0 && (
                <Link className="btn mini warn" to="/projects">逾期执行节点：{d.milestone_alerts.length} 个</Link>
              )}
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
