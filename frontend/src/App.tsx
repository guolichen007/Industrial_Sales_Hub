import { useEffect, useState, type FormEvent } from "react";
import { Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "./auth";
import { ApiError, get, onConn, pingServer } from "./api";
import { Loading } from "./ui";
import Dashboard from "./pages/Dashboard";
import Projects from "./pages/Projects";
import ProjectDetail from "./pages/ProjectDetail";
import Customers from "./pages/Customers";
import Products from "./pages/Products";
import Quotes from "./pages/Quotes";
import QuoteEditor from "./pages/QuoteEditor";
import QuoteTemplateSelect from "./pages/QuoteTemplateSelect";
import Execution from "./pages/Execution";
import Contracts from "./pages/Contracts";
import Performance from "./pages/Performance";
import Showcase from "./pages/Showcase";
import FinanceHub from "./pages/FinanceHub";
import Cases from "./pages/Cases";
import Settings from "./pages/Settings";
import TemplateApprovals from "./pages/TemplateApprovals";

type NavItem = { to: string; label: string; glyph: string; cap?: string; anyCaps?: string[]; sub?: boolean };

const CORE_NAV: NavItem[] = [
  { to: "/", label: "工作台", glyph: "◈" },
];

// 报价中心拆分为三个独立公司入口（科莱德 / 孚尔德 / 波恩特，各做各的）
const QUOTE_COMPANY_NAV: NavItem[] = [
  { to: "/quotes/kelad", label: "科莱德报价", glyph: "◇", cap: "quote.access", sub: true },
  { to: "/quotes/field", label: "孚尔德报价", glyph: "◇", cap: "quote.access", sub: true },
  { to: "/quotes/bolenteck", label: "博恩特报价", glyph: "◇", cap: "quote.access", sub: true },
];

const MODULE_NAV: NavItem[] = [
  { to: "/projects", label: "项目管理", glyph: "▦", cap: "project.read" },
  { to: "/performance", label: "业绩管理", glyph: "▥", cap: "performance.write" },
  { to: "/showcase", label: "业绩展示", glyph: "▧", anyCaps: ["performance.customer_export", "case.read"] },
  { to: "/finance", label: "财务管理", glyph: "▨", anyCaps: ["finance.read", "order.access", "contract.doc"] },
];

const TECH_NAV: NavItem[] = [{ to: "/settings", label: "系统设置", glyph: "⚙" }];

const ALL_NAV: NavItem[] = [
  ...CORE_NAV,
  ...QUOTE_COMPANY_NAV,
  ...MODULE_NAV,
  { to: "/quotes", label: "报价中心", glyph: "▣" },
  { to: "/customers", label: "客户资料库", glyph: "♧" },
  { to: "/products", label: "产品型号库", glyph: "▤" },
  { to: "/contracts", label: "合同管理", glyph: "▨" },
  { to: "/execution", label: "财务管理", glyph: "◷" },
  { to: "/cases", label: "业绩展示", glyph: "▧" },
  { to: "/template-approvals", label: "模板审批", glyph: "☑" },
  ...TECH_NAV,
];

function ConnBadge() {
  const [c, setC] = useState({ online: true, maintenance: false, checkedAt: 0 });
  useEffect(() => {
    const off = onConn(setC);
    pingServer();
    const t = setInterval(pingServer, 30000);
    return () => {
      off();
      clearInterval(t);
    };
  }, []);
  if (!c.online) return <div style={{ color: "#ff9b8f" }}><span className="statusdot" style={{ background: "#ef6b5f" }} />服务器连接已断开</div>;
  if (c.maintenance) return <div style={{ color: "#f5c66b" }}><span className="statusdot" style={{ background: "#f5c66b" }} />系统维护/备份中（只读）</div>;
  return <div><span className="statusdot" />共享数据 · 连接正常</div>;
}

function Login({ expired }: { expired: boolean }) {
  const { login } = useAuth();
  const [info, setInfo] = useState<{ mode: string; https: boolean; initialized: boolean; version: string; maintenance: boolean } | null>(null);
  useEffect(() => {
    get("/public-info/").then(setInfo).catch(() => setInfo(null));
  }, []);
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const doLogin = async (user: string, pwd: string) => {
    setBusy(true);
    setErr("");
    try {
      await login(user, pwd);
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : "无法连接服务器");
    } finally {
      setBusy(false);
    }
  };
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    await doLogin(u, p);
  };
  return (
    <div className="login portal">
      <section className="portal-hero" aria-hidden="true">
        <img className="portal-hero-img" src="/brand/login-hero.webp" alt="" width={1920} height={700} decoding="async" />
        <div className="portal-hero-shade" />
        <div className="portal-hero-copy">
          <img className="portal-lockup" src="/brand/bolenteck-brand-lockup.webp" alt="" width={700} height={70} />
          <h2>工业销售管理系统</h2>
          <p>工作台 · 三公司独立报价 · 项目 · 业绩 · 财务</p>
        </div>
      </section>
      <section className="portal-panel">
        <form className="loginbox" onSubmit={submit} aria-label="博恩特企业登录">
          <img className="portal-mark" src="/brand/bolenteck-brand-mark.webp" alt="BOLENTECK TECHNIK" width={170} height={70} />
          <h1>企业登录</h1>
          <div className="sub">博恩特机电设备（北京）有限公司 · 内部系统，仅限授权员工使用</div>
          {expired && <div className="warnnote" role="status" style={{ marginTop: 14 }}>登录已失效或已退出，请重新登录。</div>}
          <div className="formfield">
            <label htmlFor="u">用户名</label>
            <input id="u" className="input" value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" autoFocus />
          </div>
          <div className="formfield">
            <label htmlFor="p">密码</label>
            <input id="p" className="input" type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" />
          </div>
          {err && <div className="err" role="alert">{err}</div>}
          <button className="btn primary" disabled={busy || !u || !p}>{busy ? "登录中…" : "登录"}</button>
          {info && info.mode === "DEMO" && (
            <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px dashed #d7e0e8" }}>
              <div className="micro" style={{ marginBottom: 6, color: "#4d5966" }}>本地体验快捷登录（DEMO 模式专用）：</div>
              <div className="tagline">
                <button type="button" className="btn mini primary" disabled={busy} onClick={() => doLogin("owner", "Owner@2026")}>万能账号 owner</button>
                <button type="button" className="btn mini" disabled={busy} onClick={() => doLogin("assistant", "Demo@2026")}>商务助理</button>
                <button type="button" className="btn mini" disabled={busy} onClick={() => doLogin("sales", "Demo@2026")}>销售</button>
                <button type="button" className="btn mini" disabled={busy} onClick={() => doLogin("finance", "Demo@2026")}>财务</button>
              </div>
            </div>
          )}
          {info && !info.initialized && <div className="warnnote" style={{ marginTop: 14 }}>系统尚未初始化管理员。请联系系统管理员完成初始化。</div>}
          {info && info.mode === "LAN" && !info.https && <div className="hint" style={{ marginTop: 12 }}>提示：当前为局域网 HTTP 试用连接，传输未加密，请勿在公共网络中使用。</div>}
          {info && info.mode === "DEMO" && <div className="hint" style={{ marginTop: 12 }}>本地体验模式：仅本机可访问，支持全功能预览与权限下发演示。</div>}
          {info && info.maintenance && <div className="hint" style={{ marginTop: 12 }}>系统正在备份/维护，暂时只读。</div>}
          <div className="portal-foot">
            {info && <span>版本 {info.version}</span>}
            <span>忘记密码请联系系统管理员重置</span>
          </div>
        </form>
      </section>
    </div>
  );
}

function Guard({ cap, anyCaps, children }: { cap?: string; anyCaps?: string[]; children: JSX.Element }) {
  const { can } = useAuth();
  if (cap && !can(cap)) return <div className="container"><div className="warnnote">当前账号无权访问该模块（可联系权限管理员在「系统设置」中下发对应权限）。</div></div>;
  if (anyCaps && !anyCaps.some((c) => can(c))) return <div className="container"><div className="warnnote">当前账号无权访问该模块（可联系权限管理员在「系统设置」中下发对应权限）。</div></div>;
  return children;
}

export default function App() {
  const { me, loading, logout, can, expired } = useAuth();
  const loc = useLocation();
  const nav = useNavigate();
  if (loading) return <Loading />;
  if (!me) return <Login expired={expired} />;
  const current = ALL_NAV.find((n) => (n.to === "/" ? loc.pathname === "/" : loc.pathname.startsWith(n.to)));

  const allowed = (n: NavItem) => {
    if (n.cap) return can(n.cap);
    if (n.anyCaps) return n.anyCaps.some((c) => can(c));
    return true;
  };
  const link = (n: NavItem) => (
    <NavLink
      key={n.to + n.label}
      to={n.to}
      end={n.to === "/"}
      className={({ isActive }) => "navitem" + (isActive ? " active" : "")}
      style={n.sub ? { paddingLeft: 26, fontSize: 13 } : undefined}
    >
      <span className="glyph">{n.glyph}</span>
      <span className="text">{n.label}</span>
    </NavLink>
  );

  const showQuotes = can("quote.access");
  const moduleItems = MODULE_NAV.filter(allowed);

  return (
    <>
      <aside>
        <div className="brand">
          <img className="brand-mark-img" src="/brand/bolenteck-brand-mark.webp" alt="BOLENTECK" width={86} height={35} />
          <div>
            <strong>工业销售管理</strong>
            <small>BOLENTECK · SALES HUB</small>
          </div>
        </div>
        <div className="aside-title">工作台</div>
        <nav className="nav">{CORE_NAV.map(link)}</nav>

        {showQuotes && (
          <>
            <div className="aside-title">报价中心（分司独立）</div>
            <nav className="nav">{QUOTE_COMPANY_NAV.map(link)}</nav>
          </>
        )}

        {moduleItems.length > 0 && (
          <>
            <div className="aside-title">业务中心</div>
            <nav className="nav">{moduleItems.map(link)}</nav>
          </>
        )}

        <div className="aside-title">权限与系统</div>
        <nav className="nav">{TECH_NAV.map(link)}</nav>

        <div className="sidebar-bottom">
          <ConnBadge />
          <div>{me.name} · {me.role_label}</div>
          <button onClick={() => logout().finally(() => nav("/", { replace: true }))}>退出登录</button>
        </div>
      </aside>
      <main>
        <div className="topbar">
          <div>
            <div className="crumb">工业销售管理系统 / {current?.label ?? "详情"}</div>
            <div className="top-name">{current?.label ?? "工作台"}</div>
          </div>
          <div className="top-right">
            <div className="rolebox">当前身份 <b style={{ color: "#19344a" }}>{me.role_label}</b></div>
            <div className="user-icon" title={me.name}>{me.name.slice(0, 1)}</div>
          </div>
        </div>
        <div className="container">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/quotes/kelad" element={<Guard cap="quote.access"><Quotes entityKey="C" /></Guard>} />
            <Route path="/quotes/field" element={<Guard cap="quote.access"><Quotes entityKey="B" /></Guard>} />
            <Route path="/quotes/bolenteck" element={<Guard cap="quote.access"><Quotes entityKey="A" /></Guard>} />
            <Route path="/quotes" element={<Guard cap="quote.access"><Quotes /></Guard>} />
            <Route path="/quotes/new/template" element={<Guard cap="quote.access"><QuoteTemplateSelect /></Guard>} />
            <Route path="/quotes/:id" element={<Guard cap="quote.access"><QuoteEditor /></Guard>} />
            <Route path="/projects" element={<Guard cap="project.read"><Projects /></Guard>} />
            <Route path="/projects/:id" element={<Guard cap="project.read"><ProjectDetail /></Guard>} />
            <Route path="/customers" element={<Guard cap="project.read"><Customers /></Guard>} />
            <Route path="/products" element={<Guard cap="product.write"><Products /></Guard>} />
            <Route path="/performance" element={<Guard cap="performance.read"><Performance /></Guard>} />
            <Route path="/showcase" element={<Guard anyCaps={["performance.customer_export", "case.read"]}><Showcase /></Guard>} />
            <Route path="/finance" element={<Guard anyCaps={["finance.read", "order.access", "contract.doc"]}><FinanceHub /></Guard>} />
            <Route path="/execution" element={<Guard cap="project.read"><Execution /></Guard>} />
            <Route path="/contracts" element={<Guard cap="contract.doc"><Contracts /></Guard>} />
            <Route path="/cases" element={<Guard cap="case.read"><Cases /></Guard>} />
            <Route path="/template-approvals" element={<Guard cap="template.propose"><TemplateApprovals /></Guard>} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/inquiries" element={<Navigate to="/quotes/bolenteck" replace />} />
            <Route path="*" element={<div className="warnnote">页面不存在。<a href="/">返回工作台</a></div>} />
          </Routes>
        </div>
      </main>
    </>
  );
}
