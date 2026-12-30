import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, del, dt, get, money, patch, post } from "../api";
import { useAuth } from "../auth";
import ComboSelect, { BusinessOptionItem, refreshBusinessOptions } from "../ComboSelect";
import { QUOTE_NEXT, QUOTE_STATUS } from "../options";
import ParamRowsEditor, { ParamRow, cleanParamRows, makeParamKey } from "../ParamRowsEditor";
import { QuickProductForm, newRequestId } from "../QuickForms";
import SearchSelect from "../SearchSelect";
import { Chip, Field, Loading, Modal, PageHead, useForm, useLoad, useToast } from "../ui";
import { Attachments } from "./common";

function LineEditor({ line, rev, editable, onChanged, onSaveProduct }: { line: any; rev: any; editable: boolean; onChanged: (rev: any) => void; onSaveProduct: (line: any) => void }) {
  const { notify, fail } = useToast();
  const { can } = useAuth();
  const revId = rev.id;
  const grossFinal = rev.pricing_policy === "GROSS_FINAL_V1";
  const tplKey = rev.company_defaults?.template_key || rev.template_key;
  const isTemplateA = tplKey === "A";
  const isTemplateC = tplKey === "C";
  // R02-03 / R03.1 / R10 / R12.1：完整支持单价确认、A 模板描述说明、C 模板润滑部位及任意行技术参数增删改
  const pick = (l: any) => ({
    qty: l.qty,
    multiplier: l.multiplier,
    unit_price: l.price_confirmed === false && Number(l.unit_price || 0) === 0 ? "" : l.unit_price,
    tax_rate: l.tax_rate,
    brand: l.brand || "",
    remark: l.remark || "",
    description: l.description || "",
    unit: l.unit || "",
    part_location: l.part_location || "",
  });
  const [v, setV] = useState(pick(line));
  const [editingParams, setEditingParams] = useState(false);
  const [draftParams, setDraftParams] = useState<ParamRow[]>([]);
  useEffect(() => {
    setV(pick(line));
  }, [line]);

  const save = async (body: any) => {
    try {
      const updated = await patch(`/quote-revisions/${revId}/lines/${line.id}/`, { ...body, expected_version: rev.lock_version });
      onChanged(updated);
      refreshBusinessOptions();
      return true;
    } catch (e) {
      fail(e);
      if (e instanceof ApiError && e.code === "stale_version") onChanged(await get(`/quote-revisions/${revId}/`));
      return false;
    }
  };
  const commit = (k: keyof typeof v, explicitVal?: string) => {
    const val = explicitVal !== undefined ? explicitVal : v[k];
    if (k === "unit_price") {
      const trimmed = String(val ?? "").trim();
      if (trimmed === "") return; // 空值不自动提交为 0
      if (trimmed !== String(line.unit_price) || line.price_confirmed === false) {
        void save({ unit_price: trimmed, price_confirmed: true });
      }
      return;
    }
    if (String(val) !== String(line[k] ?? "")) void save({ [k]: val });
  };
  const toggleParam = (key: string) => {
    const cur: string[] = line.visible_param_keys || [];
    void save({ visible_param_keys: cur.includes(key) ? cur.filter((x) => x !== key) : [...cur, key] });
  };
  const openParamEditor = (withEmptyRow = false) => {
    const existing: ParamRow[] = Array.isArray(line.params)
      ? line.params.map((p: any, i: number) => ({
          key: String(p.key || `p${i + 1}`),
          label: String(p.label || ""),
          value: String(p.value || ""),
          unit: String(p.unit || ""),
        }))
      : [];
    setDraftParams(withEmptyRow || existing.length === 0 ? [...existing, { key: makeParamKey(existing), label: "", value: "", unit: "" }] : existing);
    setEditingParams(true);
  };
  const saveParams = async () => {
    const cleaned = cleanParamRows(draftParams);
    const oldKeys = new Set((line.params || []).map((p: any) => p.key));
    const curVis = new Set<string>(line.visible_param_keys || []);
    const nextVis = cleaned.filter((p) => !oldKeys.has(p.key) || curVis.has(p.key)).map((p) => p.key);
    const ok = await save({ params: cleaned, visible_param_keys: nextVis });
    if (ok) {
      setEditingParams(false);
      notify("技术参数已更新");
    }
  };
  const remove = async () => {
    if (!confirm(`删除报价行「${line.name}」？`)) return;
    try {
      onChanged(await del(`/quote-revisions/${revId}/lines/${line.id}/`));
    } catch (e) {
      fail(e);
    }
  };
  const inp = (k: keyof typeof v, label: string, hint?: string, placeholder?: string) => (
    <div>
      <label>{label}{hint && <span className="micro"> {hint}</span>}</label>
      <input
        className="input"
        value={v[k]}
        disabled={!editable}
        placeholder={placeholder}
        onChange={(e) => setV({ ...v, [k]: e.target.value })}
        onBlur={() => commit(k)}
        onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
      />
    </div>
  );
  return (
    <div className="linebox">
      <div className="sectionhead" style={{ paddingBottom: 4 }}>
        <div>
          <b>{line.name}</b> <span className="sub">{line.model}{line.brand && ` · ${line.brand}`}{line.supply_type && ` · ${line.supply_type}`}</span>
          {line.price_confirmed === false && <span className="chip amber" style={{ marginLeft: 6 }}>单价待确认</span>}
          {isTemplateC && !String(line.part_location || "").trim() && <span className="chip amber" style={{ marginLeft: 6 }}>润滑部位待填</span>}
        </div>
        <div className="rowactions">
          <span className="num" style={{ fontWeight: 700 }}>{line.price_confirmed === false ? "待确认" : money(line.line_gross)}</span>
          {editable && line.price_confirmed === false && (
            <>
              <button
                className="btn mini soft"
                disabled={String(v.unit_price ?? "").trim() === ""}
                onClick={() => save({ unit_price: String(v.unit_price).trim(), price_confirmed: true })}
                title={String(v.unit_price ?? "").trim() === "" ? "请先填写单价；若确需零价请点击“确认零价”" : "确认已输入的单价"}
              >
                确认单价
              </button>
              <button
                className="btn mini"
                onClick={() => confirm(`确认将「${line.name}」的含税单价明确设为 0 元？`) && save({ unit_price: "0", price_confirmed: true })}
                title="仅在赠品/免收项等明确零价场景使用"
              >
                确认零价
              </button>
            </>
          )}
          {!line.product && can("product.write") && <button className="btn mini" onClick={() => onSaveProduct(line)} title="把这条手工新增的产品存入产品库，不影响本报价">存入产品库</button>}
          {editable && <button className="btn mini" onClick={remove}>删除</button>}
        </div>
      </div>

      {/* 技术参数区：无论产品是否来自 Excel 导入，均支持行内勾选、新增、编辑与删除 */}
      <div className="quote-model-params" style={{ alignItems: "center", flexWrap: "wrap", gap: 8 }}>
        <span className="micro">技术参数（勾选即在报价单中显示）：</span>
        {(line.params || []).map((p: any) => (
          <label key={p.key}>
            <input type="checkbox" disabled={!editable} checked={(line.visible_param_keys || []).includes(p.key)} onChange={() => toggleParam(p.key)} /> {p.label} {p.value}{p.unit}
          </label>
        ))}
        {(!line.params || line.params.length === 0) && <span className="micro" style={{ color: "#94a3b8" }}>暂无参数</span>}
        {editable && !editingParams && (
          <button type="button" className="btn mini" onClick={() => openParamEditor(!line.params?.length)}>
            {line.params?.length ? "编辑/加参数" : "+ 添加参数"}
          </button>
        )}
      </div>
      {editable && editingParams && (
        <div style={{ background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 8, padding: 10, marginBottom: 8 }}>
          <ParamRowsEditor rows={draftParams} onChange={setDraftParams} />
          <div className="rowactions" style={{ marginTop: 8 }}>
            <button type="button" className="btn mini primary" onClick={saveParams}>保存参数</button>
            <button type="button" className="btn mini" onClick={() => setEditingParams(false)}>取消</button>
          </div>
        </div>
      )}

      <div className="lineedit" style={{ gridTemplateColumns: "repeat(5,minmax(0,1fr))" }}>
        {inp("qty", "数量")}
        {inp("multiplier", "乘数", "如每盘米数")}
        <div>
          <label>单位</label>
          <ComboSelect
            kind="UNIT"
            value={v.unit}
            disabled={!editable}
            allowClear={false}
            placeholder="台/套/米"
            onChange={(val) => setV({ ...v, unit: val })}
            onCommit={(val) => commit("unit", val)}
          />
        </div>
        {inp("unit_price", grossFinal ? "最终含税单价" : rev.price_basis === "GROSS" ? "含税单价" : "未税单价", grossFinal ? "折扣经“批量折扣”一次性并入" : "")}
        {inp("tax_rate", "税率", "0.13=13%")}
      </div>

      <div className="lineedit" style={{ gridTemplateColumns: isTemplateC ? "1.1fr 1.3fr 2fr" : "1.1fr 2.9fr" }}>
        <div>
          <label>产品品牌{isTemplateA && <span className="micro"> A 模板抬头显示</span>}</label>
          <ComboSelect
            kind="BRAND"
            value={v.brand}
            disabled={!editable}
            placeholder="Bolenteck / Field / Kelad 或自填"
            onChange={(val) => setV({ ...v, brand: val })}
            onCommit={(val) => commit("brand", val)}
          />
        </div>
        {isTemplateC && inp("part_location", "润滑部位 *", "C模板正式生成必填", "例如：行走机构")}
        {inp(
          "description",
          isTemplateA ? "描述说明（A 模板“描述说明 Description”列）" : "描述说明（产品技术说明）",
          isTemplateA ? "直接打印在 A 模板明细表格中" : "B 模板参数下方/C 模板可选备注",
          isTemplateA ? "例如：动力电缆 C级阻燃 380V IP55" : "选填技术描述或规格补充",
        )}
      </div>

      <div className="lineedit" style={{ gridTemplateColumns: "3fr 1fr 1fr" }}>
        {inp("remark", "行备注", "打印在 B/C 模板备注列")}
        <div><label>未税金额</label><div className="num" style={{ padding: "10px 0" }}>{money(line.line_net)}</div></div>
        <div><label>税额</label><div className="num" style={{ padding: "10px 0" }}>{money(line.line_tax)}</div></div>
      </div>
    </div>
  );
}

function ProductPicker({ onPick, onQuickCreate, onClose }: { onPick: (id: number) => void; onQuickCreate: () => void; onClose: () => void }) {
  return (
    <Modal wide title="选择产品型号（服务端搜索）" onClose={onClose}>
      <SearchSelect
        endpoint="/products/options/"
        value=""
        onChange={(id) => id !== "" && onPick(Number(id))}
        rowLabel={(p) => `${p.model || p.sku} · ${p.name}${p.brand ? `（${p.brand}）` : ""}${p.supply_type_name ? ` · ${p.supply_type_name}` : ""}`}
        placeholder="搜索型号、名称、品牌或历史编码…"
        onCreateLabel="+ 新增产品型号"
        onCreate={onQuickCreate}
      />
    </Modal>
  );
}

/** 临时行/手工行表单：支持直接录入描述说明与技术参数；勾选“同时存入产品型号库”时同时保留数量/单价/参数并加入报价。 */
function CustomLineForm({ revId, lockVersion, tplKey, onSavedRev, onClose }: { revId: number; lockVersion: number; tplKey?: string; onSavedRev: (rev: any) => void; onClose: () => void }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [busy, setBusy] = useState(false);
  const [sync, setSync] = useState(false);
  const [rid] = useState(newRequestId);
  const [cats] = useLoad(() => get<any[]>("/product-categories/"), []);
  const f = useForm({ name: "", model: "", brand: tplKey === "A" ? "Bolenteck" : tplKey === "B" ? "Field" : tplKey === "C" ? "Kelad" : "", part_location: "", description: "", qty: "1", unit: "套", unit_price: "", remark: "", category: "" });
  const [params, setParams] = useState<ParamRow[]>([]);
  const isTemplateA = tplKey === "A";
  const isTemplateC = tplKey === "C";
  const save = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const cleanedParams = cleanParamRows(params);
      let productId: number | undefined;
      if (sync) {
        if (!f.v.category) {
          fail(new Error("存入产品库需要选择类别（或取消勾选作为临时行）"));
          return;
        }
        const o = await post<any>("/quotations/quick-create-product/", {
          model: f.v.model || f.v.name,
          name: f.v.name,
          brand: f.v.brand || "",
          category: Number(f.v.category),
          unit: f.v.unit || "台",
          ...(can("product.write") ? { technical_desc: f.v.description, params: cleanedParams } : {}),
          request_id: rid,
        });
        productId = o.id;
      }
      const body: any = {
        ...(productId ? { product: productId } : {}),
        name: f.v.name,
        model: f.v.model || "—",
        brand: f.v.brand || "",
        part_location: f.v.part_location || "",
        description: f.v.description || "",
        params: cleanedParams,
        qty: f.v.qty || "1",
        unit: f.v.unit || "套",
        remark: f.v.remark,
        expected_version: lockVersion,
      };
      if (f.v.unit_price !== "") body.unit_price = f.v.unit_price;
      const nextRev = await post(`/quote-revisions/${revId}/lines/`, body);
      refreshBusinessOptions();
      onSavedRev(nextRev);
      notify(sync ? "已存入产品库并加入报价（含参数与描述）" : "临时行已加入本报价（不入库）");
      onClose();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal wide title="添加报价行（临时/手工行）" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.name.trim()} onClick={save}>{busy ? "保存中…" : "加入报价"}</button></>}>
      <div className="fieldset">
        <label className="chk formfield full"><input type="checkbox" checked={sync} onChange={(e) => setSync(e.target.checked)} />同时存入产品型号库（SKU 自动生成；取消勾选 = 临时行，仅保存在本报价）</label>
        <Field label="名称 *" full><input className="input" {...f.bind("name")} autoFocus /></Field>
        {sync && (
          <Field label="类别 *" full><select className="select" {...f.bind("category")}><option value="">请选择</option>{(cats || []).map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></Field>
        )}
        <Field label="型号"><input className="input" {...f.bind("model")} /></Field>
        <Field label="产品品牌" hint={isTemplateA ? "将汇总显示在 A 模板抬头“产品品牌”栏" : undefined}>
          <ComboSelect kind="BRAND" value={f.v.brand} onChange={(val) => f.setV((x) => ({ ...x, brand: val }))} placeholder="Bolenteck / Field / Kelad 或自填" />
        </Field>
        {isTemplateC && <Field label="润滑部位" hint="科莱德模板必填"><input className="input" {...f.bind("part_location")} placeholder="例如：行走机构" /></Field>}
        <Field label="数量"><input className="input" {...f.bind("qty")} /></Field>
        <Field label="单位"><ComboSelect kind="UNIT" value={f.v.unit} allowClear={false} onChange={(val) => f.setV((x) => ({ ...x, unit: val }))} placeholder="套/台/米" /></Field>
        <Field label="含税单价（元）" hint="留空则标记为待确认单价"><input className="input" {...f.bind("unit_price")} /></Field>
        <Field label={isTemplateA ? "描述说明（A 模板“描述说明 Description”列）" : "描述说明（可选）"} full>
          <textarea className="input textarea" style={{ minHeight: 52 }} {...f.bind("description")} placeholder="产品描述或技术说明（选填）" />
        </Field>
        <Field label="技术参数（可选）" full hint="填写后默认在报价单中显示；参数名支持下拉联想并自动带出单位">
          <ParamRowsEditor rows={params} onChange={setParams} />
        </Field>
        <Field label="行备注" full><input className="input" {...f.bind("remark")} /></Field>
      </div>
    </Modal>
  );
}

/** 存入产品库类别选择弹窗（替代原生 prompt）。 */
function SaveAsProductModal({ revId, line, onClose }: { revId: number; line: any; onClose: () => void }) {
  const { notify, fail } = useToast();
  const [cats] = useLoad(() => get<any[]>("/product-categories/"), []);
  const [catId, setCatId] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (cats?.length && !catId) setCatId(String(cats[0].id));
  }, [cats, catId]);
  const save = async () => {
    if (!catId || busy) return;
    setBusy(true);
    try {
      const res = await post<any>(`/quote-revisions/${revId}/save-product/`, { line: line.id, category: Number(catId) });
      notify(`已存入产品库：${res.sku}（含描述与参数，本报价不受影响）`);
      onClose();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={`存入产品库 · ${line.name}`} onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !catId} onClick={save}>{busy ? "保存中…" : "确认入库"}</button></>}>
      <div className="fieldset">
        <Field label="产品类别 *" full hint="SKU 由系统自动生成；当前行的型号、名称、描述说明及技术参数将一并存入产品库">
          <select className="select" value={catId} onChange={(e) => setCatId(e.target.value)}>
            <option value="">请选择类别</option>
            {(cats || []).map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </Field>
      </div>
    </Modal>
  );
}

/** R03-02：另存为常用模板弹窗。 */
function SavePresetModal({ rev, onClose }: { rev: any; onClose: () => void }) {
  const { notify, fail } = useToast();
  const { can } = useAuth();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"FULL" | "TERMS_ONLY">("FULL");
  const [scope, setScope] = useState<"PERSONAL" | "SHARED">("PERSONAL");
  const [changeNote, setChangeNote] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (busy || !name.trim()) return;
    setBusy(true);
    try {
      await post("/quote-presets/", {
        name: name.trim(),
        kind,
        scope,
        source_quote_revision: rev.id,
        change_note: changeNote.trim(),
        submit_now: scope === "SHARED",
      });
      notify(scope === "SHARED" ? "已提交团队共享模板审核，部门负责人批准后全团队可用" : "已保存为我的个人模板，立即可用");
      onClose();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title="另存为报价模板" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !name.trim()} onClick={save}>{busy ? "保存中…" : scope === "SHARED" ? "保存并提交团队审核" : "保存个人模板"}</button></>}>
      <div className="fieldset">
        <Field label="模板名称 *" full><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：港口门机电缆卷筒标准报价" autoFocus /></Field>
        <Field label="内容范围" full>
          <select className="select" value={kind} onChange={(e) => setKind(e.target.value as any)}>
            <option value="FULL">完整报价模板（含产品明细、参数与商务条款）</option>
            <option value="TERMS_ONLY">仅商务条款模板（不含产品行）</option>
          </select>
        </Field>
        <Field label="可见范围" full>
          <div className="tagline">
            <label className="chk"><input type="radio" name="preset-scope" checked={scope === "PERSONAL"} onChange={() => setScope("PERSONAL")} />仅个人使用（立即可用，无需审批）</label>
            {can("template.propose") && (
              <label className="chk"><input type="radio" name="preset-scope" checked={scope === "SHARED"} onChange={() => setScope("SHARED")} />提交团队共享（需部门负责人审核发布）</label>
            )}
          </div>
        </Field>
        {scope === "SHARED" && (
          <Field label="提交说明" full hint="供负责人审核时了解适用场景与变更要点">
            <input className="input" value={changeNote} onChange={(e) => setChangeNote(e.target.value)} placeholder="例如：2026 标准港口润滑系统含税报价模板" />
          </Field>
        )}
      </div>
      <div className="micro" style={{ marginTop: 8 }}>仅保存可复用字段，绝不保存客户、联系人、项目、报价编号、银行账号或发件人信息。</div>
    </Modal>
  );
}

/** R02-03 批量折扣工具：选择行 + 优惠比例 → 一次性把最终含税单价改为 round2(旧价×(1-rate))。 */
function DiscountModal({ rev, onChanged, onClose }: { rev: any; onChanged: (rev: any) => void; onClose: () => void }) {
  const { fail } = useToast();
  const [busy, setBusy] = useState(false);
  const [rate, setRate] = useState("");
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [rid] = useState(newRequestId);
  const r = parseFloat(rate);
  const rateOk = rate !== "" && !isNaN(r) && r >= 0 && r < 1;
  const preview = (p: string) => {
    if (!rateOk || p === undefined) return null;
    const old = Number(p);
    const next = Math.round(old * (1 - r) * 100) / 100;
    return `${money(p)} → ${money(next.toFixed(2))}`;
  };
  const apply = async () => {
    if (busy || !rateOk || sel.size === 0) return;
    setBusy(true);
    try {
      onChanged(await post(`/quote-revisions/${rev.id}/apply-discount/`, { line_ids: [...sel], rate: String(r), expected_version: rev.lock_version, request_id: rid }));
      onClose();
    } catch (e) {
      fail(e);
      if (e instanceof ApiError && e.code === "stale_version") onChanged(await get(`/quote-revisions/${rev.id}/`));
    } finally {
      setBusy(false);
    }
  };
  const all = rev.lines.length > 0 && sel.size === rev.lines.length;
  return (
    <Modal title="批量折扣（一次性内部改价）" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !rateOk || sel.size === 0} onClick={apply}>{busy ? "应用中…" : "应用折扣至当前单价"}</button></>}>
      <Field label="本次优惠比例" hint="0.05 表示优惠 5%；以当前最终含税单价为基准，一次性并入单价（后端 Decimal ROUND_HALF_UP 权威计算）">
        <input className="input" value={rate} onChange={(e) => setRate(e.target.value)} placeholder="例如 0.05" autoFocus />
      </Field>
      {rateOk && <div className="hint">再次点击应用才会在已优惠价上继续优惠；重复点击/网络重试不会重复折扣（幂等）。</div>}
      <div className="tablewrap" style={{ maxHeight: 260, marginTop: 10 }}>
        <table className="data">
          <thead><tr><th style={{ width: 40 }}><input type="checkbox" checked={all} onChange={(e) => setSel(e.target.checked ? new Set(rev.lines.map((l: any) => l.id)) : new Set())} /></th><th>行</th><th className="right">当前含税单价</th><th className="right">优惠后单价（预览）</th></tr></thead>
          <tbody>
            {rev.lines.map((l: any) => (
              <tr key={l.id}>
                <td><input type="checkbox" checked={sel.has(l.id)} onChange={(e) => { const n = new Set(sel); e.target.checked ? n.add(l.id) : n.delete(l.id); setSel(n); }} /></td>
                <td>{l.model !== "—" ? `${l.model} · ` : ""}{l.name}</td>
                <td className="right num">{money(l.unit_price)}</td>
                <td className="right num">{preview(l.unit_price) ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Modal>
  );
}

/** 商务条款面板：发件人/交货期/质保期/付款方式全部支持下拉直选 + 自由编辑自动入库；选发件人联动填充电话与邮箱。 */
function CommercialTermsCard({ rev, editable, saveRev }: { rev: any; editable: boolean; saveRev: (body: any) => Promise<void> }) {
  const [senderName, setSenderName] = useState(rev.sender_name || "");
  const [senderPhone, setSenderPhone] = useState(rev.sender_phone || "");
  const [senderEmail, setSenderEmail] = useState(rev.sender_email || "");
  const [deliveryTerms, setDeliveryTerms] = useState(rev.delivery_terms || "");
  const [warranty, setWarranty] = useState(rev.warranty || "");
  const [paymentTerms, setPaymentTerms] = useState(rev.payment_terms || "");

  useEffect(() => {
    setSenderName(rev.sender_name || "");
    setSenderPhone(rev.sender_phone || "");
    setSenderEmail(rev.sender_email || "");
    setDeliveryTerms(rev.delivery_terms || "");
    setWarranty(rev.warranty || "");
    setPaymentTerms(rev.payment_terms || "");
  }, [rev.id, rev.lock_version, rev.sender_name, rev.sender_phone, rev.sender_email, rev.delivery_terms, rev.warranty, rev.payment_terms]);

  const tplKey = rev.company_defaults?.template_key || rev.template_key;
  const senderSubLabel = (o: BusinessOptionItem) => {
    const parts = [];
    if (o.meta?.template_key) parts.push(`${o.meta.template_key}公司`);
    if (o.meta?.phone) parts.push(o.meta.phone);
    if (o.meta?.email) parts.push(o.meta.email);
    return parts.join(" · ");
  };

  return (
    <div className="card cardpad" key={`terms-${rev.id}-${rev.status}-${rev.lock_version}`}>
      <div className="sectionhead">
        <h2>商务条款</h2>
        {editable && rev.company_defaults && (
          <button
            className="btn mini"
            onClick={() => {
              if (!confirm(`确认将商务条款、有效期、交货期、付款方式、质保期与发件人恢复为「${rev.company_defaults.legal_entity_short_name}」的公司默认配置？`)) return;
              const d = rev.company_defaults;
              void saveRev({
                valid_days: d.valid_days,
                delivery_terms: d.delivery_terms,
                payment_terms: d.payment_terms,
                warranty: d.warranty,
                terms: d.terms,
                sender_name: d.sender_name,
                sender_phone: d.sender_phone,
                sender_email: d.sender_email,
                show_upper_amount: d.show_upper_amount,
              });
            }}
          >
            恢复公司默认
          </button>
        )}
      </div>
      <div className="fieldset" style={{ gridTemplateColumns: "1fr 1fr" }}>
        <Field label="发件人姓名" hint="下拉直选可一键联动填充电话与邮箱；编辑新发件人保存后自动入库">
          <ComboSelect
            kind="SENDER"
            value={senderName}
            disabled={!editable}
            placeholder="选择或输入发件人"
            subLabel={senderSubLabel}
            onChange={setSenderName}
            onSelectOption={(opt) => {
              const phone = opt.meta?.phone || "";
              const email = opt.meta?.email || "";
              setSenderName(opt.name);
              setSenderPhone(phone);
              setSenderEmail(email);
              void saveRev({ sender_name: opt.name, sender_phone: phone, sender_email: email });
            }}
            onCommit={(val) => val !== (rev.sender_name || "") && void saveRev({ sender_name: val })}
          />
        </Field>
        <Field label="发件人电话">
          <input
            className="input"
            disabled={!editable}
            value={senderPhone}
            onChange={(e) => setSenderPhone(e.target.value)}
            onBlur={() => senderPhone !== (rev.sender_phone || "") && void saveRev({ sender_phone: senderPhone })}
          />
        </Field>
        <Field label="发件人邮箱" full>
          <input
            className="input"
            disabled={!editable}
            value={senderEmail}
            onChange={(e) => setSenderEmail(e.target.value)}
            onBlur={() => senderEmail !== (rev.sender_email || "") && void saveRev({ sender_email: senderEmail })}
          />
        </Field>
        <Field label="报价日期"><input className="input" type="date" disabled={!editable} defaultValue={rev.quote_date} onBlur={(e) => e.target.value !== rev.quote_date && saveRev({ quote_date: e.target.value })} /></Field>
        <Field label="有效期（天）"><input className="input" disabled={!editable} defaultValue={rev.valid_days} onBlur={(e) => e.target.value !== String(rev.valid_days) && saveRev({ valid_days: e.target.value })} /></Field>
        <Field label="交货期" full hint="可下拉直选，也可自由编辑（保存后自动入库）">
          <ComboSelect
            kind="DELIVERY_TERM"
            value={deliveryTerms}
            disabled={!editable}
            placeholder="例如：现货 / 1个月 / 2个月 / 3个月"
            onChange={setDeliveryTerms}
            onCommit={(val) => val !== (rev.delivery_terms || "") && void saveRev({ delivery_terms: val })}
          />
        </Field>
        <Field label="质保期" full hint="可下拉直选，也可自由编辑（保存后自动入库）">
          <ComboSelect
            kind="WARRANTY_TERM"
            value={warranty}
            disabled={!editable}
            placeholder="例如：12个月"
            onChange={setWarranty}
            onCommit={(val) => val !== (rev.warranty || "") && void saveRev({ warranty: val })}
          />
        </Field>
        <Field label="付款方式" full hint="可下拉直选，也可自由编辑（保存后自动入库）">
          <ComboSelect
            kind="PAYMENT_TERM"
            value={paymentTerms}
            disabled={!editable}
            placeholder="例如：30%预付款，70%提货款"
            onChange={setPaymentTerms}
            onCommit={(val) => val !== (rev.payment_terms || "") && void saveRev({ payment_terms: val })}
          />
        </Field>
        <Field label="整单台数 × 说明" full hint="明细为单台/单套时填写，如 2 台斗轮">
          <div className="rowactions">
            <input className="input" style={{ width: 80 }} disabled={!editable} defaultValue={rev.host_qty} onBlur={(e) => e.target.value !== String(rev.host_qty) && saveRev({ host_qty: e.target.value })} />
            <input className="input" disabled={!editable} defaultValue={rev.host_label} placeholder="台斗轮" onBlur={(e) => e.target.value !== rev.host_label && saveRev({ host_label: e.target.value })} />
          </div>
        </Field>
        <Field label="其他条款（每行一条）" full><textarea className="input textarea" style={{ minHeight: 110 }} disabled={!editable} defaultValue={rev.terms} onBlur={(e) => e.target.value !== rev.terms && saveRev({ terms: e.target.value })} /></Field>
        <Field label="备注" full><textarea className="input textarea" disabled={!editable} defaultValue={rev.remark} onBlur={(e) => e.target.value !== rev.remark && saveRev({ remark: e.target.value })} /></Field>
        {tplKey === "A" && (
          <>
            <Field label="参考铜价（手工录入，仅印刷）" full><input className="input" disabled={!editable} defaultValue={rev.ref_copper_price} placeholder="例如：1# 电解铜 78,500 元/吨" onBlur={(e) => e.target.value !== rev.ref_copper_price && saveRev({ ref_copper_price: e.target.value })} /></Field>
            <Field label="参考汇率"><input className="input" disabled={!editable} defaultValue={rev.ref_exchange_rate} placeholder="例如：USD/CNY 7.12" onBlur={(e) => e.target.value !== rev.ref_exchange_rate && saveRev({ ref_exchange_rate: e.target.value })} /></Field>
            <Field label="参考值有效期至"><input className="input" type="date" disabled={!editable} defaultValue={rev.ref_valid_until || ""} onBlur={(e) => e.target.value !== (rev.ref_valid_until || "") && saveRev({ ref_valid_until: e.target.value || null })} /></Field>
          </>
        )}
        {tplKey !== "A" && (
          <label className="chk formfield full"><input type="checkbox" disabled={!editable} checked={rev.show_upper_amount} onChange={(e) => saveRev({ show_upper_amount: e.target.checked })} />报价单显示大写金额</label>
        )}
      </div>
    </div>
  );
}

export default function QuoteEditor() {
  const { id } = useParams();
  const nav = useNavigate();
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [quote, reloadQuote, loading, err] = useLoad(() => get(`/quotations/${id}/`), [id]);
  const [revId, setRevId] = useState<number | null>(null);
  const [rev, setRev] = useState<any>(null);
  const [pickModal, setPickModal] = useState<null | "pick" | "quick-product" | "custom">(null);
  const [saveProdLine, setSaveProdLine] = useState<any>(null);
  const [discountOpen, setDiscountOpen] = useState(false);
  const [presetOpen, setPresetOpen] = useState(false);
  const [assignOpen, setAssignOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [previewUrl, setPreviewUrl] = useState("");
  const [unsigned, setUnsigned] = useState(false);
  useEffect(() => {
    if (quote && !revId) setRevId(quote.revisions[quote.revisions.length - 1]?.id);
  }, [quote, revId]);
  useEffect(() => {
    if (revId) get(`/quote-revisions/${revId}/`).then(setRev).catch(fail);
  }, [revId, fail]);
  if ((loading && !quote) || !quote) return <Loading err={err} />;
  if (!rev) return <Loading />;
  const editable = rev.status === "DRAFT";
  const tplKey = rev.company_defaults?.template_key || rev.template_key;
  const saveRev = async (body: any) => {
    try {
      setRev(await patch(`/quote-revisions/${rev.id}/`, { ...body, expected_version: rev.lock_version }));
      refreshBusinessOptions();
    } catch (e) {
      fail(e);
      if (e instanceof ApiError && e.code === "stale_version") setRev(await get(`/quote-revisions/${rev.id}/`));
    }
  };
  const addLine = async (pid: number) => {
    try {
      setRev(await post(`/quote-revisions/${rev.id}/lines/`, { product: pid, qty: "1", expected_version: rev.lock_version }));
      setPickModal(null);
      notify("已加入产品（已自动带出默认描述与参数），可调整数量与价格");
    } catch (e) {
      fail(e);
    }
  };
  const generate = async (trial = false) => {
    const what = trial ? "试用 PDF（带“试用·模板未签收”水印，不能作为正式报价发送）" : "正式 PDF";
    if (!confirm(`生成 ${quote.code}-V${rev.version} 的${what}？生成后此版本冻结，不可再修改。`)) return;
    setBusy(true);
    try {
      setRev(await post(`/quote-revisions/${rev.id}/render/`, trial ? { trial: true } : {}));
      reloadQuote();
      notify(trial ? "试用 PDF 已生成（版本已冻结）。模板签收后请新建版本生成正式 PDF。" : "PDF 已生成，版本已冻结");
    } catch (e) {
      if (e instanceof ApiError && e.code === "template_unsigned") setUnsigned(true);
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  const newVersion = async (sourceRevisionId?: number) => {
    try {
      const r = await post(`/quotations/${quote.id}/revisions/`, sourceRevisionId ? { source_revision_id: sourceRevisionId } : {});
      reloadQuote();
      setRevId(r.id);
      notify(`已创建 V${r.version}（${sourceRevisionId ? `复制自 V${rev.version}` : "复制自最新版本"}，可编辑）`);
    } catch (e) {
      fail(e);
    }
  };
  const setStatus = async (s: string) => {
    try {
      await post(`/quotations/${quote.id}/status/`, { status: s });
      reloadQuote();
      notify(`报价状态已更新为「${QUOTE_STATUS[s]}」`);
    } catch (e) {
      fail(e);
    }
  };
  const backTo = tplKey === "A" ? "/quotes/bolenteck" : tplKey === "B" ? "/quotes/field" : tplKey === "C" ? "/quotes/kelad" : "/quotes";
  const removeQuote = async () => {
    if (!confirm(`确定删除整份报价「${quote.code}」？此操作不可撤销。`)) return;
    try {
      await del(`/quotations/${quote.id}/`);
      notify(`已删除报价 ${quote.code}`);
      nav(backTo);
    } catch (e) {
      if (e instanceof ApiError && e.code === "protected_forceable") {
        if (confirm(`${e.message}\n\n确认强制解除关联并删除该报价吗？`)) {
          try {
            await del(`/quotations/${quote.id}/?force=1`);
            notify(`已强制删除报价 ${quote.code}`);
            nav(backTo);
          } catch (e2) {
            fail(e2);
          }
        }
        return;
      }
      fail(e);
    }
  };
  return (
    <>
      <PageHead k={`${quote.legal_entity_name} · 模板 ${tplKey}`} title={`${quote.code}`} sub={`项目：${quote.project_name || "（未关联项目）"} ｜ 接收客户：${quote.recipient_name}`}>
        <Link className="btn" to={backTo}>← 报价列表</Link>
        {rev.lines.length > 0 && (
          <button
            className="btn primary"
            onClick={() => setPreviewUrl(editable ? `/api/quote-revisions/${rev.id}/preview/?t=${Date.now()}` : `/api/quote-revisions/${rev.id}/pdf/?inline=1`)}
          >
            {editable ? "预览报价单 PDF" : "查看最终报价单 PDF"}
          </button>
        )}
        {!quote.project && <button className="btn" onClick={() => setAssignOpen(true)}>关联项目</button>}
        {QUOTE_NEXT[quote.status]?.map((s) => <button key={s} className="btn" onClick={() => setStatus(s)}>标记{QUOTE_STATUS[s]}</button>)}
        {can("quote.delete") && <button className="btn warn" onClick={removeQuote}>删除报价</button>}
      </PageHead>
      <div className="toolbar">
        <span className="sub">版本：</span>
        {quote.revisions.map((r: any) => (
          <button key={r.id} className={"btn mini " + (r.id === rev.id ? "dark" : "")} onClick={() => setRevId(r.id)}>V{r.version} {r.status === "GENERATED" ? (r.is_trial ? "试用🔒" : "🔒") : "草稿"}</button>
        ))}
        {!quote.revisions.some((r: any) => r.status === "DRAFT") && quote.status !== "CANCELLED" && (
          <>
            <button className="btn mini soft" onClick={() => newVersion()}>+ 新版本（复制最新）</button>
            {!editable && <button className="btn mini" onClick={() => newVersion(rev.id)}>复制当前 V{rev.version} 为新版本</button>}
          </>
        )}
        {!rev.is_trial && <button className="btn mini" onClick={() => setPresetOpen(true)}>另存为常用模板</button>}
        <Chip s={quote.status_label} />
        <span className="micro">{rev.pricing_policy === "GROSS_FINAL_V1" ? "单价口径：最终含税单价（折扣经“批量折扣”一次性并入，对外不显示优惠信息）" : `单价口径：${rev.price_basis === "GROSS" ? "含税单价" : "未税单价"}（历史版本）`}。报价状态仅记录商务事实，不等于业绩。</span>
      </div>
      <div className="steps">
        <span className="step">① 主体与客户 ✓</span>
        <span className={"step " + (editable ? "current" : "")}>② 产品与参数</span>
        <span className={"step " + (editable ? "current" : "")}>③ 价格与条款</span>
        <span className={"step " + (!editable ? "current" : "")}>④ 预览与生成</span>
      </div>
      {!editable && (
        <div className="notice" style={{ marginBottom: 16 }}>
          此版本已于 {dt(rev.generated_at, true)} 由 {rev.generated_by_name} 生成并冻结（模板 {rev.template_key} · {rev.template_version}）。修改请创建新版本。
          {rev.is_trial && <div className="err" style={{ marginTop: 6 }}>这是试用报价：模板生成时尚未经负责人签收，PDF 带“试用”水印；不能标记为已发送/已接受，也不能作为合同依据。</div>}
          <div className="hash">快照 SHA-256：{rev.snapshot_sha256}<br />PDF SHA-256：{rev.pdf_sha256}</div>
        </div>
      )}
      <div className="split">
        <div>
          <div className="card cardpad">
            <div className="sectionhead">
              <div>
                <h2>报价明细（{rev.lines.length} 行）</h2>
                {tplKey === "A" && (
                  <small>
                    A 模板抬头「产品品牌/Product Brand」自动汇总下方各行品牌：
                    <b>{Array.from(new Set(rev.lines.map((x: any) => x.brand).filter(Boolean))).join("、") || "尚未填写（请在下方产品行填写品牌）"}</b>
                  </small>
                )}
              </div>
              {editable && <div className="rowactions">{rev.pricing_policy === "GROSS_FINAL_V1" && <button className="btn mini" disabled={!rev.lines.length} onClick={() => setDiscountOpen(true)}>批量折扣</button>}<button className="btn mini" onClick={() => setPickModal("custom")}>+ 临时/手工行</button><button className="btn mini primary" onClick={() => setPickModal("pick")}>+ 选择产品</button></div>}
            </div>
            {rev.lines.map((l: any) => <LineEditor key={l.id} line={l} rev={rev} editable={editable} onChanged={setRev} onSaveProduct={setSaveProdLine} />)}
            {rev.lines.length === 0 && <div className="empty">尚未添加产品。点击“选择产品”从产品库加入；加入后价格与参数与产品库解耦，也可在行内随时增改描述与参数。</div>}
            <div className="totals">
              <span>未税合计</span><b className="num">{money(rev.total_net)}</b>
              <span>税额合计</span><b className="num">{money(rev.total_tax)}</b>
              <span>含税总计{rev.host_qty > 1 ? `（×${rev.host_qty}${rev.host_label || "台"}）` : ""}</span><b className="num" style={{ fontSize: 17, color: "#0b7d74" }}>{money(rev.total_gross)}</b>
              <span>大写</span><b>{rev.total_upper}</b>
            </div>
          </div>
        </div>
        <div className="grid" style={{ alignContent: "start" }}>
          <CommercialTermsCard rev={rev} editable={editable} saveRev={saveRev} />
          <div className="card cardpad">
            <div className="sectionhead"><h2>预览与生成</h2></div>
            <div className="actions">
              <button className="btn" disabled={!rev.lines.length} onClick={() => setPreviewUrl(`/api/quote-revisions/${rev.id}/preview/?t=${Date.now()}`)}>预览 PDF</button>
              <a className="btn" href={`/api/quote-revisions/${rev.id}/xlsx/`}>下载 Excel</a>
              {editable && <button className="btn primary" disabled={busy || !rev.lines.length} onClick={() => generate(false)}>{busy ? "生成中…" : "生成正式 PDF 并冻结"}</button>}
              {editable && unsigned && <button className="btn" disabled={busy || !rev.lines.length} onClick={() => generate(true)}>生成试用 PDF（带水印）</button>}
              {!editable && <a className="btn primary" href={`/api/quote-revisions/${rev.id}/pdf/`}>下载 PDF</a>}
              {!editable && <button className="btn" onClick={() => setPreviewUrl(`/api/quote-revisions/${rev.id}/pdf/?inline=1`)}>查看存档</button>}
            </div>
            {rev.last_error && <div className="err">上次生成失败：{rev.last_error}</div>}
            {unsigned && editable && (
              <div className="err">
                该公司的报价模板尚未完成首次签收。<b>提示：每家公司模板仅需在「系统设置 → 报价出具主体」签收一次，签收后今后所有报价均可直接生成正式 PDF，无需每次报价重复签收。</b>
                {can("template.signoff") && <div style={{ marginTop: 6 }}><Link className="btn mini primary" to="/settings">前往系统设置完成首次签收 →</Link></div>}
              </div>
            )}
            <div className="hint" style={{ marginTop: 10 }}>
              正式非试用 PDF 会自动加盖在「系统设置 → 报价出具主体」中上传的公司印章（试用 PDF 不盖章）；如需灵活修改日期/排版，可在线下制作完成并将正式 PDF 或修改版 Excel 上传至下方归档并随时在线预览。
            </div>
          </div>
          <div className="card cardpad">
            <Attachments
              ownerType="quote"
              ownerId={quote.id}
              purpose="QUOTE_XLSX_EDITED"
              quoteRevisionId={rev.id}
              accept=".pdf,.xlsx"
              uploadLabel="+ 上传线下正式 PDF / Excel"
              canUpload={quote.status !== "CANCELLED"}
              title={`V${rev.version} 线下正式版 / 修改版归档（PDF / Excel）`}
              emptyHint="支持上传线下做好的正式 PDF 或修改版 Excel（≤20MB），上传后可直接在线预览，便于历史核对归档。"
            />
          </div>
          <div className="card cardpad"><Attachments ownerType="quote" ownerId={quote.id} purpose="GENERAL" canUpload={quote.status !== "CANCELLED"} title="报价附件（技术方案等；仅商务与负责人可见，不并入报价 PDF）" /></div>
        </div>
      </div>
      {discountOpen && <DiscountModal rev={rev} onChanged={setRev} onClose={() => setDiscountOpen(false)} />}
      {presetOpen && <SavePresetModal rev={rev} onClose={() => setPresetOpen(false)} />}
      {saveProdLine && <SaveAsProductModal revId={rev.id} line={saveProdLine} onClose={() => setSaveProdLine(null)} />}
      {pickModal === "pick" && <ProductPicker onPick={addLine} onQuickCreate={() => setPickModal("quick-product")} onClose={() => setPickModal(null)} />}
      {pickModal === "quick-product" && <QuickProductForm onSaved={(o) => addLine(o.id)} onClose={() => setPickModal("pick")} />}
      {pickModal === "custom" && <CustomLineForm revId={rev.id} lockVersion={rev.lock_version} tplKey={tplKey} onSavedRev={setRev} onClose={() => setPickModal(null)} />}
      {assignOpen && (
        <Modal title="关联项目（补关联真实项目）" onClose={() => setAssignOpen(false)}>
          <SearchSelect
            endpoint="/projects/options/"
            value=""
            onChange={async (id) => {
              if (id === "") return;
              try {
                await post(`/quotations/${quote.id}/assign-project/`, { project: id });
                notify("已关联项目（历史快照与 PDF 不变）");
                setAssignOpen(false);
                reloadQuote();
              } catch (e) {
                fail(e);
              }
            }}
            rowLabel={(p) => `${p.code} · ${p.name}`}
            placeholder="搜索项目编号/名称…"
          />
          <div className="hint" style={{ marginTop: 8 }}>无项目报价可直接生成与发送；转合同/确认订单前必须关联真实项目。</div>
        </Modal>
      )}
      {previewUrl && (
        <Modal wide title="PDF 预览" onClose={() => setPreviewUrl("")}>
          <iframe className="pdfframe" src={previewUrl} title="PDF 预览" />
        </Modal>
      )}
    </>
  );
}
