import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, del, dt, get, patch, post } from "../api";
import { useAuth } from "../auth";
import { refreshBusinessOptions } from "../ComboSelect";
import { ROLE_LABEL } from "../options";
import { Chip, Field, Modal, PageHead, useForm, useLoad, useToast } from "../ui";

export function ImportModal({ kind, onClose, onDone }: { kind: "products" | "accounts" | "performances"; onClose: () => void; onDone: () => void }) {
  const { notify, fail } = useToast();
  const ref = useRef<HTMLInputElement>(null);
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const label = { products: "产品", accounts: "客户", performances: "历史业绩" }[kind];
  const preview = async (f: File) => {
    const fd = new FormData();
    fd.append("kind", kind);
    fd.append("file", f);
    setBusy(true);
    try {
      setRes(await api("/import-batches/preview/", { form: fd }));
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const commit = async () => {
    setBusy(true);
    try {
      const r = await post(`/import-batches/${res.id}/commit/`);
      notify(`导入完成：新增 ${r.result.created}，跳过 ${r.result.skipped}`);
      onDone();
      onClose();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal wide title={`Excel 导入 · ${label}`} onClose={onClose}
      foot={<><button className="btn" onClick={onClose}>关闭</button>{res && <button className="btn primary" disabled={busy || !res.summary.new} onClick={commit}>确认导入 {res.summary.new} 条新数据</button>}</>}>
      <div className="notice" style={{ marginBottom: 12 }}>
        步骤：① 下载标准模板填写 → ② 上传预检（不写入数据库，逐行提示错误与重复）→ ③ 确认导入。仅接受 .xlsx，不执行宏或公式。{kind === "performances" && "导入的业绩为“待核实”状态，需负责人确认。"}
      </div>
      <div className="actions">
        <a className="btn" href={`/api/import-batches/template/${kind}/`}>下载模板</a>
        <input ref={ref} type="file" accept=".xlsx" hidden onChange={(e) => e.target.files?.[0] && preview(e.target.files[0])} />
        <button className="btn soft" disabled={busy} onClick={() => ref.current?.click()}>{busy ? "处理中…" : "选择文件并预检"}</button>
      </div>
      {res && (
        <>
          <div className="mini-cells">
            <div className="mini"><small>可新增</small><strong>{res.summary.new}</strong></div>
            <div className="mini"><small>已存在（跳过）</small><strong>{res.summary.duplicate}</strong></div>
            <div className="mini"><small>错误</small><strong style={{ color: res.summary.error ? "#b4453f" : undefined }}>{res.summary.error}</strong></div>
          </div>
          <div className="tablewrap" style={{ maxHeight: "40vh" }}>
            <table className="data">
              <thead><tr><th>行号</th><th>结果</th><th>{res.template[0]}</th><th>{res.template[1]}</th><th>问题</th></tr></thead>
              <tbody>
                {res.rows.filter((r: any) => r.status !== "new").concat(res.rows.filter((r: any) => r.status === "new").slice(0, 20)).map((r: any) => (
                  <tr key={r.row}><td>{r.row}</td><td><Chip s={{ new: "新增", duplicate: "重复", error: "错误" }[r.status as string]} cls={{ new: "", duplicate: "gray", error: "red" }[r.status as string]} /></td>
                    <td>{r.values[0]}</td><td>{r.values[1]}</td><td className="fielderr">{r.errors.join("；")}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Modal>
  );
}

function UserForm({ initial, onClose, onSaved }: { initial?: any; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const f = useForm({ username: initial?.username || "", display_name: initial?.display_name || "", phone: initial?.phone || "", email: initial?.email || "", password: "" });
  const initRoles: string[] = initial?.roles?.length ? initial.roles : initial?.role ? [initial.role] : ["SALES"];
  const [roles, setRoles] = useState<string[]>(initRoles);
  const toggleRole = (code: string) => {
    setRoles((prev) => (prev.includes(code) ? prev.filter((x) => x !== code) : [...prev, code]));
  };
  const save = async () => {
    if (!roles.length) {
      fail("请至少选择一个角色");
      return;
    }
    try {
      const body: any = { ...f.v, roles };
      if (!body.password) delete body.password;
      if (initial) await patch(`/users/${initial.id}/`, body);
      else await post("/users/", body);
      notify("账号已保存");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    }
  };
  return (
    <Modal title={initial ? `编辑账号 ${initial.username}` : "新建账号"} onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={!roles.length} onClick={save}>保存</button></>}>
      <div className="fieldset">
        <Field label="用户名 *" err={f.errs.username}><input className="input" {...f.bind("username")} disabled={!!initial} /></Field>
        <Field label="姓名"><input className="input" {...f.bind("display_name")} /></Field>
        <Field label="角色（可多选，权限取并集） *" full err={f.errs.roles} hint="例如可同时勾选「管理员 + 部门负责人」；修改角色后原登录会话立即失效">
          <div className="tagline">
            {Object.entries(ROLE_LABEL).map(([k, v]) => (
              <label key={k} className="chk">
                <input type="checkbox" checked={roles.includes(k)} onChange={() => toggleRole(k)} />
                {v}
              </label>
            ))}
          </div>
        </Field>
        <Field label="电话"><input className="input" {...f.bind("phone")} /></Field>
        <Field label={initial ? "重置密码（留空不改）" : "初始密码 *"} err={f.errs.password} hint="至少 8 位，不能为纯数字或常见密码"><input className="input" type="password" {...f.bind("password")} autoComplete="new-password" /></Field>
        <Field label="邮箱"><input className="input" {...f.bind("email")} /></Field>
      </div>
    </Modal>
  );
}

function EntityForm({ e, onClose, onSaved }: { e: any; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const { can } = useAuth();
  const keys = ["name", "short_name", "name_en", "address", "address_en", "phone", "fax", "email", "website", "tax_no", "bank_name", "bank_account", "currency_label", "quote_title", "intro_text", "footer_note", "default_valid_days", "default_delivery_terms", "default_payment_terms", "default_warranty", "default_terms", "quote_prefix", "default_sender_name", "default_sender_phone", "default_sender_email"] as const;
  const [reqs, reloadReqs] = useLoad(() => get<any[]>(`/legal-entities/${e.id}/change-requests/`), [e.id]);
  const [activeCr, setActiveCr] = useState<any>(null);
  const [fvals, setFvals] = useState<Record<string, string>>(Object.fromEntries(keys.map((k) => [k, e[k] || ""])));
  const [basis, setBasis] = useState(e.price_basis || "NET");
  const [taxCols, setTaxCols] = useState(!!e.show_tax_columns);
  const [tpl, setTpl] = useState(e.template_key || "A");
  const [layout, setLayout] = useState<{
    theme: string; density: string; title_align: string; show_logo: boolean; show_c_description: boolean;
    font_profile: string; heading_scale: string; logo_position: string; logo_size: string; amount_format: string; product_column_label: string;
  }>({
    theme: e.layout_config?.theme || "blue",
    density: e.layout_config?.density || "normal",
    title_align: e.layout_config?.title_align || "center",
    show_logo: e.layout_config?.show_logo !== false,
    show_c_description: e.layout_config?.show_c_description === true,
    font_profile: e.layout_config?.font_profile || "default",
    heading_scale: e.layout_config?.heading_scale || "normal",
    logo_position: e.layout_config?.logo_position || (e.template_key === "A" ? "right" : "left"),
    logo_size: e.layout_config?.logo_size || "md",
    amount_format: e.layout_config?.amount_format || "decimal2",
    product_column_label: e.layout_config?.product_column_label || "规格型号",
  });
  const [changeNote, setChangeNote] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const [busy, setBusy] = useState(false);

  const loadDraftIntoForm = (cr: any) => {
    setActiveCr(cr);
    const pl = cr.payload || {};
    setFvals(Object.fromEntries(keys.map((k) => [k, pl[k] ?? e[k] ?? ""])));
    setBasis(pl.price_basis || e.price_basis || "NET");
    setTaxCols(pl.show_tax_columns !== undefined ? !!pl.show_tax_columns : !!e.show_tax_columns);
    const targetTpl = pl.template_key || e.template_key || "A";
    setTpl(targetTpl);
    setLayout({
      theme: pl.layout_config?.theme || "blue",
      density: pl.layout_config?.density || "normal",
      title_align: pl.layout_config?.title_align || "center",
      show_logo: pl.layout_config?.show_logo !== false,
      show_c_description: pl.layout_config?.show_c_description === true,
      font_profile: pl.layout_config?.font_profile || "default",
      heading_scale: pl.layout_config?.heading_scale || "normal",
      logo_position: pl.layout_config?.logo_position || (targetTpl === "A" ? "right" : "left"),
      logo_size: pl.layout_config?.logo_size || "md",
      amount_format: pl.layout_config?.amount_format || "decimal2",
      product_column_label: pl.layout_config?.product_column_label || "规格型号",
    });
    setChangeNote(cr.change_note || "");
  };

  const buildPayload = () => ({
    ...fvals,
    price_basis: basis,
    show_tax_columns: taxCols,
    template_key: tpl,
    layout_config: layout,
  });

  const saveDraft = async (): Promise<any | null> => {
    setBusy(true);
    try {
      let cr;
      if (activeCr && activeCr.status === "DRAFT") {
        cr = await patch(`/legal-entity-change-requests/${activeCr.id}/`, { payload: buildPayload(), change_note: changeNote });
      } else {
        cr = await post(`/legal-entities/${e.id}/change-requests/`, { payload: buildPayload(), change_note: changeNote });
      }
      setActiveCr(cr);
      reloadReqs();
      notify(`候选变更草稿 V${cr.version} 已保存（未影响正式配置）`);
      return cr;
    } catch (x) {
      fail(x);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const uploadLogo = async (file: File | undefined) => {
    if (!file) return;
    const cr = activeCr && activeCr.status === "DRAFT" ? activeCr : await saveDraft();
    if (!cr) return;
    const fd = new FormData();
    fd.append("file", file);
    setBusy(true);
    try {
      const updated = await api(`/legal-entity-change-requests/${cr.id}/logo/`, { form: fd });
      setActiveCr(updated);
      reloadReqs();
      notify("候选 Logo 已上传到变更申请（审批通过后才替换正式 Logo）");
    } catch (x) {
      fail(x);
    } finally {
      setBusy(false);
    }
  };

  const previewDraft = async () => {
    const cr = activeCr && activeCr.status === "DRAFT" ? await saveDraft() : activeCr;
    if (!cr) return;
    setBusy(true);
    try {
      const m = document.cookie.match(/csrftoken=([^;]+)/);
      const r = await fetch(`/api/legal-entity-change-requests/${cr.id}/preview/`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": m ? decodeURIComponent(m[1]) : "" },
        body: JSON.stringify({}),
      });
      if (!r.ok) throw new Error("候选 PDF 预览生成失败");
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      setPreviewUrl((old) => {
        if (old) URL.revokeObjectURL(old);
        return url;
      });
      notify("候选 PDF 预览已加载至下方");
      reloadReqs();
    } catch (x) {
      fail(x);
    } finally {
      setBusy(false);
    }
  };

  const submitForApproval = async () => {
    const cr = activeCr && activeCr.status === "DRAFT" ? await saveDraft() : activeCr;
    if (!cr) return;
    setBusy(true);
    try {
      const submitted = await post(`/legal-entity-change-requests/${cr.id}/submit/`, { change_note: changeNote });
      setActiveCr(submitted);
      reloadReqs();
      notify(`候选变更 V${submitted.version} 已提交部门负责人审核（请前往「模板审批」查看进度）`);
      onSaved();
    } catch (x) {
      fail(x);
    } finally {
      setBusy(false);
    }
  };

  const L: Record<string, string> = { name: "公司全称（中文）", short_name: "简称", name_en: "英文全称", address: "地址（中文，可多行）", address_en: "英文地址（可多行）", phone: "电话", fax: "传真", email: "邮箱", website: "网址",
    tax_no: "税号", bank_name: "开户行", bank_account: "账号", currency_label: "币种说明", quote_title: "报价单标题", intro_text: "开头语", footer_note: "页脚说明",
    default_valid_days: "默认有效期（天）", default_delivery_terms: "默认交货期", default_payment_terms: "默认付款方式", default_warranty: "默认质保期",
    default_terms: "默认商务条款（每行一条）",
    quote_prefix: "报价编号前缀", default_sender_name: "默认发件人姓名", default_sender_phone: "默认发件人电话", default_sender_email: "默认发件人邮箱" };
  const multi = new Set(["default_terms", "address", "address_en"]);
  const editable = !activeCr || activeCr.status === "DRAFT";

  return (
    <Modal wide title={`出具主体候选变更申请 · ${e.short_name}${activeCr ? `（V${activeCr.version} · ${activeCr.status_label}）` : "（新建候选草稿）"}`} onClose={onClose}
      foot={<>
        <button className="btn" onClick={onClose}>关闭</button>
        {can("template.propose") && editable && <button className="btn" disabled={busy} onClick={saveDraft}>保存候选草稿</button>}
        <button className="btn soft" disabled={busy} onClick={previewDraft}>预览候选 PDF</button>
        {can("template.propose") && editable && <button className="btn primary" disabled={busy} onClick={submitForApproval}>提交负责人审核</button>}
      </>}>
      <div className="notice" style={{ marginBottom: 12 }}>
        R03.2 审批机制：修改公司抬头、条款、Logo 或 PDF 版式不会直接覆盖当前正式配置；须先保存候选草稿、预览样张并提交部门负责人审批，批准后自动生效并更新签收。
      </div>
      {(reqs || []).length > 0 && (
        <div style={{ marginBottom: 12 }}>
          <div className="micro" style={{ marginBottom: 4 }}>已有变更申请记录（点击可切换查看/继续编辑草稿）：</div>
          <div className="tagline">
            <button type="button" className={"btn mini" + (!activeCr ? " primary" : "")} onClick={() => setActiveCr(null)}>+ 基于当前正式配置新建</button>
            {(reqs || []).slice(0, 8).map((r) => (
              <button key={r.id} type="button" className={"btn mini" + (activeCr?.id === r.id ? " primary" : "")} onClick={() => loadDraftIntoForm(r)}>
                V{r.version} · {r.status_label}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="fieldset">
        <Field label="修改说明（供负责人审核）" full>
          <input className="input" disabled={!editable} value={changeNote} onChange={(x) => setChangeNote(x.target.value)} placeholder="例如：更新公司开户行、联系方式及采用海军蓝紧凑版式" />
        </Field>
        <Field label="报价模板版式" full hint="三套固定版式依据三份真实样张设计">
          <select className="select" disabled={!editable} value={tpl} onChange={(x) => setTpl(x.target.value)}>
            <option value="A">A · 双语规格表（型号/描述/米数，铜价参考，英文条款）</option>
            <option value="B">B · 中英抬头 + 参数子行（如制动力矩）+ 大写</option>
            <option value="C">C · 双语抬头 + 部位/点数 + 多台总计</option>
          </select>
        </Field>
        <Field label="PDF 主题色（受限版式配置）">
          <select className="select" disabled={!editable} value={layout.theme} onChange={(x) => setLayout({ ...layout, theme: x.target.value })}>
            <option value="blue">标准蓝（blue）</option>
            <option value="navy">深海蓝（navy）</option>
            <option value="teal">青绿色（teal）</option>
            <option value="slate">石板灰（slate）</option>
          </select>
        </Field>
        <Field label="PDF 表格密度">
          <select className="select" disabled={!editable} value={layout.density} onChange={(x) => setLayout({ ...layout, density: x.target.value })}>
            <option value="normal">标准行距（normal）</option>
            <option value="compact">紧凑行距（compact）</option>
          </select>
        </Field>
        <Field label="标题对齐（模板 A/C）">
          <select className="select" disabled={!editable || tpl === "B"} value={layout.title_align} onChange={(x) => setLayout({ ...layout, title_align: x.target.value })}>
            <option value="center">居中（center）</option>
            <option value="left">左对齐（left）</option>
          </select>
        </Field>
        <Field label="Logo 显示">
          <label className="chk"><input type="checkbox" disabled={!editable} checked={layout.show_logo} onChange={(x) => setLayout({ ...layout, show_logo: x.target.checked })} />在报价单抬头显示公司 Logo</label>
        </Field>
        <Field label="预设字体方案">
          <select className="select" disabled={!editable} value={layout.font_profile} onChange={(x) => setLayout({ ...layout, font_profile: x.target.value })}>
            <option value="default">标准（default）</option>
            <option value="classic">经典舒展（classic）</option>
            <option value="modern">现代紧凑（modern）</option>
          </select>
        </Field>
        <Field label="标题字号级别">
          <select className="select" disabled={!editable} value={layout.heading_scale} onChange={(x) => setLayout({ ...layout, heading_scale: x.target.value })}>
            <option value="compact">偏小（compact）</option>
            <option value="normal">标准（normal）</option>
            <option value="large">大号（large）</option>
          </select>
        </Field>
        <Field label="Logo 位置">
          <select className="select" disabled={!editable} value={layout.logo_position} onChange={(x) => setLayout({ ...layout, logo_position: x.target.value })}>
            <option value="left">居左（left）</option>
            <option value="right">居右（right）</option>
          </select>
        </Field>
        <Field label="Logo 尺寸">
          <select className="select" disabled={!editable} value={layout.logo_size} onChange={(x) => setLayout({ ...layout, logo_size: x.target.value })}>
            <option value="sm">小（sm）</option>
            <option value="md">中（md）</option>
            <option value="lg">大（lg）</option>
          </select>
        </Field>
        <Field label="金额显示格式">
          <select className="select" disabled={!editable} value={layout.amount_format} onChange={(x) => setLayout({ ...layout, amount_format: x.target.value })}>
            <option value="decimal2">两位小数千分位（推荐，如 12,345.00）</option>
            <option value="compact">整数省略小数（如 12345）</option>
          </select>
        </Field>
        {tpl === "C" && (
          <>
            <Field label="规格列标题（模板 C）">
              <select className="select" disabled={!editable} value={layout.product_column_label} onChange={(x) => setLayout({ ...layout, product_column_label: x.target.value })}>
                <option value="规格型号">规格型号</option>
                <option value="润滑部位">润滑部位</option>
                <option value="技术规格">技术规格</option>
                <option value="配置说明">配置说明</option>
              </select>
            </Field>
            <Field label="产品描述显示（模板 C）">
              <label className="chk"><input type="checkbox" disabled={!editable} checked={layout.show_c_description} onChange={(x) => setLayout({ ...layout, show_c_description: x.target.checked })} />在备注列同时显示产品技术描述</label>
            </Field>
          </>
        )}
        {keys.map((k) => (
          <Field key={k} label={L[k]} full={multi.has(k) || k === "name" || k === "name_en"}>
            {multi.has(k) ? (
              <textarea className="input textarea" disabled={!editable} style={{ minHeight: k === "default_terms" ? 110 : 56 }} value={fvals[k] || ""} onChange={(x) => setFvals({ ...fvals, [k]: x.target.value })} />
            ) : (
              <input className="input" disabled={!editable} value={fvals[k] || ""} onChange={(x) => setFvals({ ...fvals, [k]: x.target.value })} />
            )}
          </Field>
        ))}
        <Field label="单价口径">
          <select className="select" disabled={!editable} value={basis} onChange={(x) => setBasis(x.target.value)}><option value="NET">未税单价，逐行计税</option><option value="GROSS">含税单价，倒算税额</option></select>
        </Field>
        <Field label="合计区"><label className="chk"><input type="checkbox" disabled={!editable} checked={taxCols} onChange={(x) => setTaxCols(x.target.checked)} />含税口径下也列出未税合计与税额</label></Field>
        {can("template.propose") && editable && (
          <Field label="候选 Logo（PNG/JPG，≤1 MB）" full hint="上传至当前变更申请，审批通过后才替换正式 Logo">
            <div className="rowactions">
              {activeCr?.payload?.has_logo ? <img src={`/api/legal-entity-change-requests/${activeCr.id}/logo/image/`} alt="candidate-logo" style={{ maxHeight: 40 }} /> : e.logo_key && <img src={`/api/legal-entities/${e.id}/logo/image/`} alt="logo" style={{ maxHeight: 40 }} />}
              <input type="file" accept="image/png,image/jpeg" onChange={(x) => uploadLogo(x.target.files?.[0])} />
            </div>
          </Field>
        )}
      </div>
      {previewUrl && (
        <div style={{ marginTop: 14 }}>
          <div className="sectionhead" style={{ paddingBottom: 6 }}>
            <h3 style={{ fontSize: 13 }}>候选 PDF 预览（带审批水印，未生效）</h3>
            <a className="btn mini" href={previewUrl} target="_blank" rel="noopener noreferrer">新窗口打开</a>
          </div>
          <iframe src={previewUrl} title="候选 PDF 预览" style={{ width: "100%", height: 420, border: "1px solid #cbd5e1", borderRadius: 6 }} />
        </div>
      )}
    </Modal>
  );
}

const SIGNOFF_STATUS_META: Record<string, { label: string; cls: string }> = {
  SIGNED: { label: "已签收", cls: "" },
  NEVER_SIGNED: { label: "未签收", cls: "amber" },
  VERSION_CHANGED: { label: "版本已更新，待重签", cls: "amber" },
  CONFIG_CHANGED: { label: "配置已变更，待重签", cls: "red" },
  REVOKED: { label: "已撤销，待重签", cls: "red" },
};

const QUOTE_CHECKLIST_ITEMS = [
  "公司抬头（中英文名称、地址、联系方式）",
  "Logo 显示位置与清晰度",
  "税率与含税/未税金额计算及大写",
  "默认商务条款与页脚说明",
  "多行分页效果与页码显示",
];

const CONTRACT_CHECKLIST_ITEMS = [
  "合同主体信息（卖方名称、税号、开户行/账号）",
  "产品明细与含税总额、大写金额",
  "交货与验收条款、付款与质保金条款",
  "违约责任、争议解决及其他约定",
  "双方签字盖章栏与页脚版本信息",
];

function SignoffPanel({ e, onChanged }: { e: any; onChanged: () => void }) {
  const { notify, fail } = useToast();
  const { can } = useAuth();
  const [note, setNote] = useState("");
  const [cNote, setCNote] = useState("");
  const [qChecks, setQChecks] = useState<string[]>([]);
  const [cChecks, setCChecks] = useState<string[]>([]);
  const [hist, setHist] = useState<any[] | null>(null);
  const [qPrevUrl, setQPrevUrl] = useState("");
  const [qPrevSha, setQPrevSha] = useState("");
  const [qPrevConfirmed, setQPrevConfirmed] = useState(false);
  const [cPrevUrl, setCPrevUrl] = useState("");
  const [cPrevSha, setCPrevSha] = useState("");
  const [cPrevConfirmed, setCPrevConfirmed] = useState(false);
  const [prevBusy, setPrevBusy] = useState(false);
  const qs = e.signoff_status || { status: e.signoff ? "SIGNED" : "NEVER_SIGNED", current_version: e.template_version, reason: "" };
  const cs = e.contract_signoff_status || { status: e.contract_template_signed ? "SIGNED" : "NEVER_SIGNED", current_version: e.contract_template_version || "2026.12-r1", reason: "" };
  const qMeta = SIGNOFF_STATUS_META[qs.status] || { label: qs.status, cls: "gray" };
  const cMeta = SIGNOFF_STATUS_META[cs.status] || { label: cs.status, cls: "gray" };

  const toggle = (list: string[], setList: (v: string[]) => void, item: string) => {
    setList(list.includes(item) ? list.filter((x) => x !== item) : [...list, item]);
  };

  const loadSignoffPreview = async (kind: "quote" | "contract") => {
    setPrevBusy(true);
    try {
      const m = document.cookie.match(/csrftoken=([^;]+)/);
      const endpoint = kind === "contract" ? "contract-signoff-preview" : "signoff-preview";
      const r = await fetch(`/api/legal-entities/${e.id}/${endpoint}/`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": m ? decodeURIComponent(m[1]) : "" },
        body: JSON.stringify({}),
      });
      if (!r.ok) throw new Error("签收样张 PDF 预览生成失败");
      const sha = r.headers.get("X-Preview-Pdf-Sha256") || "";
      const url = URL.createObjectURL(await r.blob());
      if (kind === "quote") {
        setQPrevUrl((old) => { if (old) URL.revokeObjectURL(old); return url; });
        setQPrevSha(sha);
        setQPrevConfirmed(false);
      } else {
        setCPrevUrl((old) => { if (old) URL.revokeObjectURL(old); return url; });
        setCPrevSha(sha);
        setCPrevConfirmed(false);
      }
      notify("签收样张 PDF 已加载至下方，请核对后点击确认");
    } catch (x) {
      fail(x);
    } finally {
      setPrevBusy(false);
    }
  };

  const confirmSignoffPreview = async (kind: "quote" | "contract") => {
    const sha = kind === "quote" ? qPrevSha : cPrevSha;
    if (!sha) return;
    setPrevBusy(true);
    try {
      const endpoint = kind === "contract" ? "contract-signoff-preview-confirm" : "signoff-preview-confirm";
      await post(`/legal-entities/${e.id}/${endpoint}/`, { preview_pdf_sha256: sha });
      if (kind === "quote") setQPrevConfirmed(true);
      else setCPrevConfirmed(true);
      notify("已确认核对当前签收样张 PDF，现在可执行正式签收");
    } catch (x) {
      fail(x);
    } finally {
      setPrevBusy(false);
    }
  };

  const sign = async () => {
    try {
      await post(`/legal-entities/${e.id}/signoff/`, { note, checklist: qChecks, preview_pdf_sha256: qPrevSha });
      notify("报价模板已签收：该主体可生成正式报价 PDF");
      setNote("");
      setQChecks([]);
      setQPrevConfirmed(false);
      setQPrevSha("");
      setQPrevUrl((old) => { if (old) URL.revokeObjectURL(old); return ""; });
      onChanged();
    } catch (x) {
      fail(x);
    }
  };
  const revoke = async () => {
    const reason = prompt("撤销报价模板签收的原因（必填）");
    if (!reason) return;
    try {
      await post(`/legal-entities/${e.id}/signoff/revoke/`, { reason });
      notify("已撤销报价模板签收：之后只能生成试用报价");
      onChanged();
    } catch (x) {
      fail(x);
    }
  };
  const signContract = async () => {
    try {
      await post(`/legal-entities/${e.id}/signoff-contract/`, { note: cNote, checklist: cChecks, preview_pdf_sha256: cPrevSha });
      notify("合同模板已批准：该主体可正式生成合同文档");
      setCNote("");
      setCChecks([]);
      setCPrevConfirmed(false);
      setCPrevSha("");
      setCPrevUrl((old) => { if (old) URL.revokeObjectURL(old); return ""; });
      onChanged();
    } catch (x) {
      fail(x);
    }
  };
  const revokeContract = async () => {
    const reason = prompt("撤销合同模板批准的原因（必填）");
    if (!reason) return;
    try {
      await post(`/legal-entities/${e.id}/signoff-contract/revoke/`, { reason });
      notify("已撤销合同模板批准：之后仅可保存草稿与预览");
      onChanged();
    } catch (x) {
      fail(x);
    }
  };

  const so = e.signoff;
  const cso = e.contract_signoff;
  const contractSigned = !!e.contract_template_signed;

  return (
    <div style={{ marginTop: 10, display: "grid", gap: 10 }}>
      {/* 报价模板验收区 */}
      <div style={{ borderTop: "1px solid #e4e8ee", paddingTop: 8 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, marginBottom: 4 }}>
          <b style={{ fontSize: 12 }}>报价模板验收 · {e.template_key}/{qs.current_version}</b>
          <Chip s={qMeta.label} cls={qMeta.cls} />
        </div>
        {so ? (
          <div className="micro">
            ✔ 签收人：{so.signed_by} · {dt(so.signed_at, true)}<br />
            说明：{so.note}
          </div>
        ) : (
          <div className="micro" style={{ color: "#a96336" }}>
            {qs.reason || `模板 ${e.template_key}/${e.template_version} 未签收，仅可生成试用报价。`}
            {qs.previous_version && <div>上次签收版本：{qs.previous_version} → 当前版本：{qs.current_version}</div>}
            {qs.last_signoff && <div>最近记录：{qs.last_signoff.signed_by} · {dt(qs.last_signoff.signed_at, true)}（{qs.last_signoff.template_key}/{qs.last_signoff.template_version}）</div>}
            {!can("template.signoff") && <div style={{ marginTop: 2 }}>需要「{qs.required_role || "部门负责人（LEADER）"}」角色完成签收。</div>}
          </div>
        )}
        {can("template.signoff") && !so && (
          <div style={{ marginTop: 6 }}>
            <div className="micro" style={{ marginBottom: 4, color: "#4d5966" }}>样张核对清单（勾选已核对项）：</div>
            <div style={{ display: "grid", gap: 2, marginBottom: 6 }}>
              {QUOTE_CHECKLIST_ITEMS.map((item) => (
                <label key={item} className="chk micro">
                  <input type="checkbox" checked={qChecks.includes(item)} onChange={() => toggle(qChecks, setQChecks, item)} />
                  {item}
                </label>
              ))}
            </div>
            <div className="actions" style={{ marginBottom: 6, flexWrap: "wrap" }}>
              <button className="btn mini soft" disabled={prevBusy} onClick={() => loadSignoffPreview("quote")}>加载报价签收样张 PDF</button>
              {qPrevUrl && !qPrevConfirmed && <button className="btn mini primary" disabled={prevBusy} onClick={() => confirmSignoffPreview("quote")}>确认已核对当前报价样张</button>}
              {qPrevConfirmed && <span className="chip">✔ 已确认核对报价样张</span>}
            </div>
            {qPrevUrl && (
              <div style={{ marginBottom: 8 }}>
                <iframe src={qPrevUrl} title="报价签收样张 PDF 预览" style={{ width: "100%", height: 320, border: "1px solid #cbd5e1", borderRadius: 6 }} />
              </div>
            )}
            <div className="inline-form">
              <input className="input" placeholder="请由验收人填写实际核对说明（至少 6 字）" value={note} onChange={(x) => setNote(x.target.value)} style={{ minWidth: 220, flex: 1 }} />
              <button className="btn mini primary" disabled={!qPrevConfirmed || qChecks.length < QUOTE_CHECKLIST_ITEMS.length || note.trim().length < 6} onClick={sign}>负责人签收</button>
            </div>
          </div>
        )}
        {can("template.signoff") && so && <button className="btn mini" style={{ marginTop: 6 }} onClick={revoke}>撤销报价签收</button>}
      </div>

      {/* 合同模板验收区（独立于报价签收） */}
      <div style={{ borderTop: "1px solid #e4e8ee", paddingTop: 8 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, marginBottom: 4 }}>
          <b style={{ fontSize: 12 }}>合同模板验收 · 工业品通用合同 {cs.current_version}</b>
          <Chip s={cMeta.label} cls={cMeta.cls} />
        </div>
        {contractSigned && cso ? (
          <div className="micro">
            ✔ 批准人：{cso.signed_by} · {dt(cso.signed_at, true)}<br />
            说明：{cso.note}
          </div>
        ) : (
          <div className="micro" style={{ color: "#a96336" }}>
            {cs.reason || `合同模板 ${cs.current_version} 未批准，仅可保存草稿与预览。`}
            {cs.last_signoff && <div>最近记录：{cs.last_signoff.signed_by} · {dt(cs.last_signoff.signed_at, true)}（{cs.last_signoff.template_version}）</div>}
            {!can("template.signoff") && <div style={{ marginTop: 2 }}>需要「{cs.required_role || "部门负责人（LEADER）"}」角色完成批准。</div>}
          </div>
        )}
        {can("template.signoff") && !contractSigned && (
          <div style={{ marginTop: 6 }}>
            <div className="micro" style={{ marginBottom: 4, color: "#4d5966" }}>合同核对清单（勾选已核对项）：</div>
            <div style={{ display: "grid", gap: 2, marginBottom: 6 }}>
              {CONTRACT_CHECKLIST_ITEMS.map((item) => (
                <label key={item} className="chk micro">
                  <input type="checkbox" checked={cChecks.includes(item)} onChange={() => toggle(cChecks, setCChecks, item)} />
                  {item}
                </label>
              ))}
            </div>
            <div className="actions" style={{ marginBottom: 6, flexWrap: "wrap" }}>
              <button className="btn mini soft" disabled={prevBusy} onClick={() => loadSignoffPreview("contract")}>加载合同签收样张 PDF</button>
              {cPrevUrl && !cPrevConfirmed && <button className="btn mini primary" disabled={prevBusy} onClick={() => confirmSignoffPreview("contract")}>确认已核对当前合同样张</button>}
              {cPrevConfirmed && <span className="chip">✔ 已确认核对合同样张</span>}
            </div>
            {cPrevUrl && (
              <div style={{ marginBottom: 8 }}>
                <iframe src={cPrevUrl} title="合同签收样张 PDF 预览" style={{ width: "100%", height: 320, border: "1px solid #cbd5e1", borderRadius: 6 }} />
              </div>
            )}
            <div className="inline-form">
              <input className="input" placeholder="请由审批人填写合同条款核对说明（至少 6 字）" value={cNote} onChange={(x) => setCNote(x.target.value)} style={{ minWidth: 220, flex: 1 }} />
              <button className="btn mini primary" disabled={!cPrevConfirmed || cChecks.length < CONTRACT_CHECKLIST_ITEMS.length || cNote.trim().length < 6} onClick={signContract}>批准合同模板</button>
            </div>
          </div>
        )}
        {can("template.signoff") && contractSigned && <button className="btn mini" style={{ marginTop: 6 }} onClick={revokeContract}>撤销合同批准</button>}
      </div>

      {/* 历史签收/批准记录 */}
      {can("legal_entity.write") && (
        <div>
          <button className="btn mini" onClick={() => get<any[]>(`/legal-entities/${e.id}/signoffs/`).then(setHist).catch(fail)}>
            {hist ? "刷新签收/批准历史" : "查看签收/批准历史"}
          </button>
          {hist && (
            <ul className="micro" style={{ marginTop: 6 }}>
              {hist.length === 0 && <li>暂无历史记录</li>}
              {hist.map((h) => (
                <li key={h.id}>
                  [{h.template_key === "CONTRACT" ? "合同" : `报价 ${h.template_key}`}/{h.template_version}] {h.signed_by} · {dt(h.signed_at, true)} · {h.note}
                  {h.revoked_at ? `（已撤销：${h.revoke_reason || "无原因"}）` : ""}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function ChangePassword() {
  const { notify, fail } = useToast();
  const f = useForm({ old_password: "", new_password: "" });
  const save = async () => {
    try {
      await post("/auth/password/", f.v);
      notify("密码已修改");
      f.setV({ old_password: "", new_password: "" });
    } catch (e) {
      f.catchErr(e);
      fail(e);
    }
  };
  return (
    <div className="inline-form">
      <Field label="原密码"><input className="input" type="password" {...f.bind("old_password")} autoComplete="current-password" /></Field>
      <Field label="新密码" err={f.errs.new_password}><input className="input" type="password" {...f.bind("new_password")} autoComplete="new-password" /></Field>
      <button className="btn primary" disabled={!f.v.old_password || !f.v.new_password} onClick={save}>修改密码</button>
    </div>
  );
}

function StageConfig() {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [list, reload] = useLoad(() => get<any[]>("/stage-defs/"), []);
  const edit = can("stage.config");
  const save = async (d: any, body: any) => {
    try {
      await patch(`/stage-defs/${d.id}/`, body);
      notify("已保存（历史记录不受影响）");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const add = async (track: string) => {
    const label = prompt("新阶段展示名称：");
    if (!label) return;
    const code = prompt("阶段代码（大写字母/数字/下划线，创建后不可修改），例如 QC_CHECK：");
    if (!code) return;
    try {
      await post("/stage-defs/", { track, code, label, sort: 999 });
      reload();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <div className="card cardpad">
      <div className="sectionhead"><h2>交付/资金阶段配置</h2><small>只改展示名称、顺序与停用；阶段代码不变，已用过的阶段不能删除</small></div>
      {["DELIVERY", "PAYMENT"].map((tr) => (
        <div key={tr} style={{ marginBottom: 12 }}>
          <div className="sectionhead"><h2 style={{ fontSize: 14 }}>{tr === "DELIVERY" ? "生产/交付" : "资金状态"}</h2>{edit && <button className="btn mini soft" onClick={() => add(tr)}>+ 新增阶段</button>}</div>
          <div className="tablewrap"><table className="data"><thead><tr><th>顺序</th><th>代码</th><th>展示名称</th><th title="完结阶段为固定业务语义，不能在此修改">完结（固定）</th><th>状态</th><th>最后修改</th></tr></thead>
            <tbody>{(list || []).filter((d) => d.track === tr).map((d) => (
              <tr key={d.id}>
                <td>{edit ? <input className="input" style={{ width: 64 }} defaultValue={d.sort} onBlur={(e) => e.target.value !== String(d.sort) && save(d, { sort: e.target.value })} /> : d.sort}</td>
                <td className="micro">{d.code}{d.used && " · 已使用"}</td>
                <td>{edit ? <input className="input" defaultValue={d.label} onBlur={(e) => e.target.value !== d.label && save(d, { label: e.target.value })} /> : d.label}</td>
                <td>{d.is_final ? "是" : ""}</td>
                <td>{edit ? <button className="btn mini" onClick={() => save(d, { active: !d.active })}>{d.active ? "启用中（点击停用）" : "已停用（点击启用）"}</button> : d.active ? "启用" : "停用"}</td>
                <td className="micro">{d.updated_by_name} {dt(d.updated_at, true)}</td>
              </tr>
            ))}</tbody></table></div>
        </div>
      ))}
    </div>
  );
}

function BusinessOptionConfig() {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [kinds] = useLoad(() => get<{ kind: string; label: string }[]>("/business-options/kinds/"), []);
  const [kind, setKind] = useState("SENDER");
  const [items, reload] = useLoad(() => get<any[]>(`/business-options/?kind=${encodeURIComponent(kind)}`), [kind]);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [tplKey, setTplKey] = useState("");
  const [defUnit, setDefUnit] = useState("");
  const [busy, setBusy] = useState(false);

  const add = async () => {
    const clean = name.trim();
    if (!clean) return;
    setBusy(true);
    try {
      const meta: Record<string, string> = {};
      if (kind === "SENDER") {
        if (phone.trim()) meta.phone = phone.trim();
        if (email.trim()) meta.email = email.trim();
        if (tplKey) meta.template_key = tplKey;
      } else if (kind === "PARAM_LABEL" && defUnit.trim()) {
        meta.unit = defUnit.trim();
      }
      await post("/business-options/", { kind, name: clean, meta });
      setName("");
      setPhone("");
      setEmail("");
      setTplKey("");
      setDefUnit("");
      refreshBusinessOptions();
      reload();
      notify("字典项已添加");
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const upd = async (it: any, body: any) => {
    try {
      await patch(`/business-options/${it.id}/`, body);
      refreshBusinessOptions();
      reload();
      notify("字典项已更新");
    } catch (e) {
      fail(e);
    }
  };

  return (
    <div className="card cardpad">
      <div className="sectionhead">
        <h2>业务下拉字典管理</h2>
        <small>发件人、商务条款、行业、主机、地区、单位与常用参数；页面手动输入新值也会自动收录于此，可随时停用或修正</small>
      </div>
      <div className="tagline" style={{ marginBottom: 10, flexWrap: "wrap" }}>
        {(kinds || []).map((k) => (
          <button
            key={k.kind}
            type="button"
            className={"btn mini " + (kind === k.kind ? "primary" : "")}
            onClick={() => setKind(k.kind)}
          >
            {k.label}
          </button>
        ))}
      </div>
      <div className="inline-form" style={{ marginBottom: 10, flexWrap: "wrap" }}>
        <input
          className="input"
          style={{ minWidth: 180, flex: 1 }}
          placeholder={kind === "SENDER" ? "发件人姓名" : kind === "PARAM_LABEL" ? "参数名称（如 工作压力）" : "新增下拉选项内容"}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        {kind === "SENDER" && (
          <>
            <input className="input" style={{ width: 130 }} placeholder="电话" value={phone} onChange={(e) => setPhone(e.target.value)} />
            <input className="input" style={{ width: 190 }} placeholder="邮箱" value={email} onChange={(e) => setEmail(e.target.value)} />
            <select className="select" style={{ width: 110 }} value={tplKey} onChange={(e) => setTplKey(e.target.value)}>
              <option value="">通用公司</option>
              <option value="A">A 博恩特</option>
              <option value="B">B 孚尔德</option>
              <option value="C">C 科莱德</option>
            </select>
          </>
        )}
        {kind === "PARAM_LABEL" && (
          <input className="input" style={{ width: 100 }} placeholder="默认单位" value={defUnit} onChange={(e) => setDefUnit(e.target.value)} />
        )}
        <button type="button" className="btn mini primary" disabled={busy || !name.trim()} onClick={add}>+ 新增选项</button>
      </div>
      <div className="tablewrap" style={{ maxHeight: 280 }}>
        <table className="data">
          <thead>
            <tr>
              <th>选项名称</th>
              {kind === "SENDER" && <th>电话 / 邮箱 / 对应模板</th>}
              {kind === "PARAM_LABEL" && <th>默认单位</th>}
              <th>状态</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(items || []).map((it) => (
              <tr key={it.id} style={it.active ? undefined : { opacity: 0.6 }}>
                <td>
                  <input
                    className="input"
                    defaultValue={it.name}
                    key={`${it.id}-${it.name}`}
                    onBlur={(e) => {
                      const nv = e.target.value.trim();
                      if (nv && nv !== it.name) upd(it, { name: nv });
                    }}
                  />
                </td>
                {kind === "SENDER" && (
                  <td className="micro">
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      <input
                        className="input"
                        style={{ width: 120 }}
                        placeholder="电话"
                        defaultValue={it.meta?.phone || ""}
                        key={`${it.id}-p-${it.meta?.phone || ""}`}
                        onBlur={(e) => {
                          const v = e.target.value.trim();
                          if (v !== (it.meta?.phone || "")) upd(it, { meta: { ...(it.meta || {}), phone: v } });
                        }}
                      />
                      <input
                        className="input"
                        style={{ width: 185 }}
                        placeholder="邮箱"
                        defaultValue={it.meta?.email || ""}
                        key={`${it.id}-e-${it.meta?.email || ""}`}
                        onBlur={(e) => {
                          const v = e.target.value.trim();
                          if (v !== (it.meta?.email || "")) upd(it, { meta: { ...(it.meta || {}), email: v } });
                        }}
                      />
                      <select
                        className="select"
                        style={{ width: 98 }}
                        value={it.meta?.template_key || ""}
                        onChange={(e) => upd(it, { meta: { ...(it.meta || {}), template_key: e.target.value } })}
                      >
                        <option value="">通用</option>
                        <option value="A">A 博恩特</option>
                        <option value="B">B 孚尔德</option>
                        <option value="C">C 科莱德</option>
                      </select>
                    </div>
                  </td>
                )}
                {kind === "PARAM_LABEL" && (
                  <td>
                    <input
                      className="input"
                      style={{ width: 90 }}
                      placeholder="单位"
                      defaultValue={it.meta?.unit || ""}
                      key={`${it.id}-u-${it.meta?.unit || ""}`}
                      onBlur={(e) => {
                        const v = e.target.value.trim();
                        if (v !== (it.meta?.unit || "")) upd(it, { meta: { ...(it.meta || {}), unit: v } });
                      }}
                    />
                  </td>
                )}
                <td><Chip s={it.active ? "启用" : "停用"} cls={it.active ? "" : "red"} /></td>
                <td className="rowactions">
                  <button type="button" className="btn mini" onClick={() => upd(it, { active: !it.active })}>
                    {it.active ? "停用" : "启用"}
                  </button>
                  {can("dictionary.delete") && (
                    <button
                      type="button"
                      className="btn mini warn"
                      onClick={async () => {
                        if (!confirm(`确定删除字典项「${it.name}」？`)) return;
                        try {
                          await del(`/business-options/${it.id}/`);
                          refreshBusinessOptions();
                          reload();
                          notify("字典项已删除");
                        } catch (e) {
                          fail(e);
                        }
                      }}
                    >
                      删除
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {items && items.length === 0 && (
              <tr><td colSpan={kind === "SENDER" || kind === "PARAM_LABEL" ? 4 : 3} className="empty-cell">暂无选项</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function RolePolicyMatrix() {
  const { notify, fail } = useToast();
  const [catalog] = useLoad(() => get<any>("/permissions/catalog/"), []);
  const [policies, reloadPolicies] = useLoad(() => get<any[]>("/role-policies/"), []);
  const [role, setRole] = useState("ASSISTANT");
  const [checked, setChecked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  const cur = (policies || []).find((p) => p.role === role);
  useEffect(() => {
    if (cur) setChecked(cur.caps || []);
  }, [cur?.role, JSON.stringify(cur?.caps || [])]);

  const toggle = (cap: string) => {
    if (cur && !cur.editable) return;
    setChecked((prev) => (prev.includes(cap) ? prev.filter((x) => x !== cap) : [...prev, cap]));
  };

  const toggleGroup = (items: { cap: string }[]) => {
    if (cur && !cur.editable) return;
    const caps = items.map((x) => x.cap);
    const allIn = caps.every((c) => checked.includes(c));
    setChecked((prev) => (allIn ? prev.filter((x) => !caps.includes(x)) : Array.from(new Set([...prev, ...caps]))));
  };

  const allCaps = (catalog?.groups || []).flatMap((g: any) => g.items.map((i: any) => i.cap));

  const save = async () => {
    setBusy(true);
    try {
      await patch(`/role-policies/${role}/`, { caps: checked });
      notify(`角色「${cur?.label}」权限已实时生效（共 ${checked.length} 项）`);
      reloadPolicies();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    if (!confirm(`恢复角色「${cur?.label}」为出厂默认权限？`)) return;
    setBusy(true);
    try {
      await post(`/role-policies/${role}/reset/`, {});
      notify(`已恢复角色「${cur?.label}」默认权限`);
      reloadPolicies();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card cardpad">
      <div className="sectionhead">
        <div>
          <h2>动态权限下发中心（按角色自由配置）</h2>
          <small>权限管理员默认拥有全部权限；可自由向任意角色下发或回收系统内所有权限，不受固定角色限制，保存后即时生效</small>
        </div>
        {cur?.editable && (
          <div className="rowactions">
            <button type="button" className="btn mini" disabled={busy} onClick={() => setChecked(allCaps)}>全选全部权限</button>
            <button type="button" className="btn mini" disabled={busy} onClick={() => setChecked([])}>清空</button>
            {cur.is_custom && <button type="button" className="btn mini" disabled={busy} onClick={reset}>恢复默认</button>}
            <button type="button" className="btn mini primary" disabled={busy} onClick={save}>保存下发（{checked.length} 项）</button>
          </div>
        )}
      </div>
      <div className="tagline" style={{ marginBottom: 12 }}>
        {(policies || []).map((p) => (
          <button
            key={p.role}
            type="button"
            className={"btn mini " + (role === p.role ? "primary" : "")}
            onClick={() => setRole(p.role)}
          >
            {p.label}（{p.caps.length}）{p.is_custom ? " · 自定义" : ""}
          </button>
        ))}
      </div>
      {cur && !cur.editable && (
        <div className="notice" style={{ marginBottom: 12 }}>
          「管理员」固定拥有系统全部有效权限（含所有模块浏览、编辑、删除与权限下发），无需裁剪。请点击上方其他角色进行自由下发配置。
        </div>
      )}
      <div className="grid cols2">
        {(catalog?.groups || []).map((g: any) => {
          const cnt = g.items.filter((x: any) => checked.includes(x.cap)).length;
          return (
            <div key={g.group} style={{ border: "1px solid #e2e8f0", borderRadius: 8, padding: 10, background: "#fafcfd" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                <b style={{ fontSize: 13 }}>{g.group}（{cnt}/{g.items.length}）</b>
                {cur?.editable && (
                  <button type="button" className="btn mini" onClick={() => toggleGroup(g.items)}>
                    {cnt === g.items.length ? "取消本组" : "全选本组"}
                  </button>
                )}
              </div>
              <div style={{ display: "grid", gap: 4 }}>
                {g.items.map((it: any) => (
                  <label key={it.cap} className="chk micro" style={{ opacity: cur?.editable ? 1 : 0.75 }}>
                    <input
                      type="checkbox"
                      disabled={!cur?.editable}
                      checked={checked.includes(it.cap)}
                      onChange={() => toggle(it.cap)}
                    />
                    <span>{it.label}</span>
                  </label>
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function UserPermModal({ user, onClose, onSaved }: { user: any; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const [catalog] = useLoad(() => get<any>("/permissions/catalog/"), []);
  const [policies] = useLoad(() => get<any[]>("/role-policies/"), []);
  const [effective, setEffective] = useState<string[]>(user.effective_caps || []);
  const [busy, setBusy] = useState(false);

  const roleBase = new Set<string>();
  const uRoles: string[] = user.roles?.length ? user.roles : [user.role];
  for (const r of uRoles) {
    const p = (policies || []).find((x) => x.role === r);
    for (const c of (p?.caps || [])) roleBase.add(c);
  }
  const allCaps: string[] = (catalog?.groups || []).flatMap((g: any) => g.items.map((i: any) => i.cap));

  const toggle = (cap: string) => {
    setEffective((prev) => (prev.includes(cap) ? prev.filter((x) => x !== cap) : [...prev, cap]));
  };

  const save = async () => {
    setBusy(true);
    try {
      const granted = effective.filter((c) => !roleBase.has(c));
      const revoked = Array.from(roleBase).filter((c) => !effective.includes(c));
      await patch(`/users/${user.id}/`, { granted_caps: granted, revoked_caps: revoked });
      notify(`已更新「${user.display_name || user.username}」个人权限（实时生效）`);
      onSaved();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      wide
      title={`个人权限任意下发 · ${user.display_name || user.username}（${user.role_label}）`}
      onClose={onClose}
      foot={
        <>
          <button className="btn" onClick={() => setEffective(Array.from(roleBase))}>重置为角色默认</button>
          <button className="btn" onClick={() => setEffective(allCaps)}>授予全部权限</button>
          <button className="btn" onClick={onClose}>取消</button>
          <button className="btn primary" disabled={busy} onClick={save}>保存生效（{effective.length} 项）</button>
        </>
      }
    >
      <div className="notice" style={{ marginBottom: 12 }}>
        可突破岗位限制，为该同事单独勾选任意额外权限，或取消其角色默认权限。保存后即刻生效。
      </div>
      <div className="grid cols2" style={{ maxHeight: "55vh", overflowY: "auto" }}>
        {(catalog?.groups || []).map((g: any) => (
          <div key={g.group} style={{ border: "1px solid #e2e8f0", borderRadius: 8, padding: 10 }}>
            <b style={{ fontSize: 13, display: "block", marginBottom: 6 }}>{g.group}</b>
            <div style={{ display: "grid", gap: 4 }}>
              {g.items.map((it: any) => {
                const on = effective.includes(it.cap);
                const isExtra = on && !roleBase.has(it.cap);
                const isRevoked = !on && roleBase.has(it.cap);
                return (
                  <label key={it.cap} className="chk micro">
                    <input type="checkbox" checked={on} onChange={() => toggle(it.cap)} />
                    <span>
                      {it.label}
                      {isExtra && <span className="chip" style={{ marginLeft: 4 }}>+额外下发</span>}
                      {isRevoked && <span className="chip red" style={{ marginLeft: 4 }}>-已回收</span>}
                    </span>
                  </label>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </Modal>
  );
}

function EntityStampControl({ e, onChanged }: { e: any; onChanged: () => void }) {
  const { notify, fail } = useToast();
  const ref = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);
  const upload = async (f: File) => {
    const fd = new FormData();
    fd.append("file", f);
    setBusy(true);
    try {
      await api(`/legal-entities/${e.id}/stamp/`, { form: fd });
      notify(`${e.short_name} 正式印章已更新（正式报价 PDF 将自动加盖）`);
      setTick((x) => x + 1);
      onChanged();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
      if (ref.current) ref.current.value = "";
    }
  };
  const remove = async () => {
    if (!confirm(`确定移除「${e.short_name}」的正式印章？`)) return;
    setBusy(true);
    try {
      await post(`/legal-entities/${e.id}/stamp/`, { clear: true });
      notify("已移除正式印章");
      onChanged();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px dashed #dde4ec" }}>
      <div className="micro" style={{ marginBottom: 4 }}>
        <b>正式报价印章</b>（仅正式非试用 PDF 自动加盖；推荐透明底 PNG）
      </div>
      {e.has_stamp && (
        <div style={{ marginBottom: 6 }}>
          <img
            src={`/api/legal-entities/${e.id}/stamp/image/?t=${e.stamp_sha256 || tick}`}
            alt={`${e.short_name} 印章`}
            style={{ height: 58, width: 58, objectFit: "contain", border: "1px solid #e2e8f0", borderRadius: 6, background: "#fff", padding: 3 }}
          />
        </div>
      )}
      <input ref={ref} type="file" hidden accept=".png,.jpg,.jpeg,.webp" onChange={(ev) => ev.target.files?.[0] && upload(ev.target.files[0])} />
      <div className="rowactions">
        <button type="button" className="btn mini soft" disabled={busy} onClick={() => ref.current?.click()}>
          {busy ? "上传中…" : e.has_stamp ? "更换印章" : "+ 上传公司印章"}
        </button>
        {e.has_stamp && <button type="button" className="btn mini warn" disabled={busy} onClick={remove}>移除</button>}
      </div>
    </div>
  );
}

export default function Settings() {
  const { me, can } = useAuth();
  const { notify, fail } = useToast();
  const [users, reloadUsers] = useLoad(() => (can("user.manage") ? get<any[]>("/users/") : Promise.resolve([])), []);
  const [ents, reloadEnts] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [audit] = useLoad(() => (can("audit.read") ? get("/audit-events/") : Promise.resolve({ results: [] })), []);
  const [last, setLast] = useState("");
  const [modal, setModal] = useState<any>(null);
  const removeUser = async (u: any) => {
    if (!confirm(`确定删除账号「${u.username}」（${u.display_name || "无姓名"}）？`)) return;
    try {
      await del(`/users/${u.id}/`);
      notify(`已删除账号 ${u.username}`);
      reloadUsers();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <PageHead k="SETTINGS" title="系统设置与权限下发" sub="账号角色、动态权限下发矩阵、三公司主体模板、业务字典、数据导入与操作审计">
        {can("template.propose") && <Link className="btn" to="/template-approvals">模板审批待办 →</Link>}
      </PageHead>
      <div className="grid">
        <div className="card cardpad">
          <div className="sectionhead"><h2>我的账号</h2><small>{me!.name} · {me!.role_label}</small></div>
          <ChangePassword />
        </div>
        {can("user.manage") && (
          <div className="card cardpad">
            <div className="sectionhead"><h2>账号与角色</h2><button className="btn mini primary" onClick={() => setModal({ t: "user" })}>+ 新建账号</button></div>
            <div className="notice" style={{ marginBottom: 10 }}>权限管理员拥有系统全部权限，可任意为任何角色或单个账号下发、回收任意功能与删除权限。</div>
            {last && <div className="err">{last}</div>}
            <div className="tablewrap">
            <table className="data">
              <thead><tr><th>用户名</th><th>姓名</th><th>角色</th><th>有效权限数</th><th>状态</th><th>最近登录</th><th /></tr></thead>
              <tbody>{(users || []).map((u) => (
                <tr key={u.id}>
                  <td>{u.username}</td>
                  <td>{u.display_name}</td>
                  <td>{u.role_label}</td>
                  <td className="micro">
                    {(u.effective_caps || []).length} 项
                    {(u.granted_caps?.length || 0) > 0 && <span className="chip" style={{ marginLeft: 4 }}>+{u.granted_caps.length}</span>}
                    {(u.revoked_caps?.length || 0) > 0 && <span className="chip red" style={{ marginLeft: 4 }}>-{u.revoked_caps.length}</span>}
                  </td>
                  <td><Chip s={u.is_active ? "启用" : "停用"} cls={u.is_active ? "" : "red"} /></td>
                  <td>{dt(u.last_login, true)}</td>
                  <td className="rowactions">
                    <button className="btn mini" onClick={() => setModal({ t: "user", u })}>编辑</button>
                    <button className="btn mini primary" onClick={() => setModal({ t: "perm", u })}>权限下发</button>
                    {u.id !== me!.id && <button className="btn mini" onClick={() => patch(`/users/${u.id}/`, { is_active: !u.is_active }).then(reloadUsers).catch((e) => setLast(e.message))}>{u.is_active ? "停用" : "启用"}</button>}
                    {u.id !== me!.id && can("user.delete") && <button className="btn mini warn" onClick={() => removeUser(u)}>删除</button>}
                  </td>
                </tr>
              ))}</tbody>
            </table>
            </div>
          </div>
        )}
        {can("user.manage") && <RolePolicyMatrix />}
        {can("project.read") && <StageConfig />}
        {can("dictionary.write") && <BusinessOptionConfig />}
        <div className="card cardpad">
          <div className="sectionhead"><h2>报价出具主体（三公司固定模板）</h2><small>数据共享，仅模板与抬头区分</small></div>
          <div className="grid cols3">
            {(ents || []).map((e) => (
              <div className="choice" key={e.id}>
                <h3>{e.short_name} · 模板 {e.template_key}</h3>
                <small>{e.name}<br />{e.address}<br />{e.phone}<br />口径：{e.price_basis === "GROSS" ? "含税单价" : "未税单价"} · {e.signoff ? "模板已签收" : <b style={{ color: "#a96336" }}>模板未签收</b>}</small>
                {can("legal_entity.write") && <div style={{ marginTop: 8 }}><button className="btn mini" onClick={() => setModal({ t: "ent", e })}>编辑信息与条款</button></div>}
                {can("legal_entity.write") && <EntityStampControl e={e} onChanged={reloadEnts} />}
                {e.template_version !== undefined && <SignoffPanel e={e} onChanged={reloadEnts} />}
              </div>
            ))}
          </div>
        </div>
        {can("import.run") && (
          <div className="card cardpad">
            <div className="sectionhead"><h2>数据导入</h2><small>先预检，再提交；重复导入不会产生重复数据</small></div>
            <div className="actions">
              <button className="btn" onClick={() => setModal({ t: "imp", k: "products" })}>导入产品</button>
              <button className="btn" onClick={() => setModal({ t: "imp", k: "accounts" })}>导入客户</button>
              <button className="btn" onClick={() => setModal({ t: "imp", k: "performances" })}>导入历史业绩</button>
            </div>
          </div>
        )}
        {can("audit.read") && (
          <div className="card cardpad">
            <div className="sectionhead"><h2>操作审计（最近 50 条）</h2></div>
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>摘要</th></tr></thead>
                <tbody>{(audit?.results || []).map((a: any) => <tr key={a.id}><td>{dt(a.at, true)}</td><td>{a.actor_name || "—"}</td><td>{a.action}</td><td>{a.resource}#{a.resource_id}</td><td style={{ whiteSpace: "normal" }}>{a.summary}</td></tr>)}</tbody>
              </table>
            </div>
          </div>
        )}
      </div>
      {modal?.t === "user" && <UserForm initial={modal.u} onClose={() => setModal(null)} onSaved={() => (setModal(null), reloadUsers())} />}
      {modal?.t === "perm" && <UserPermModal user={modal.u} onClose={() => setModal(null)} onSaved={() => (setModal(null), reloadUsers())} />}
      {modal?.t === "ent" && <EntityForm e={modal.e} onClose={() => setModal(null)} onSaved={() => (setModal(null), reloadEnts())} />}
      {modal?.t === "imp" && <ImportModal kind={modal.k} onClose={() => setModal(null)} onDone={() => {}} />}
    </>
  );
}
