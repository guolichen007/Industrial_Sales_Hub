import { useState } from "react";
import { get, post } from "./api";
import { useAuth } from "./auth";
import ComboSelect, { refreshBusinessOptions } from "./ComboSelect";
import ParamRowsEditor, { ParamRow, cleanParamRows } from "./ParamRowsEditor";
import { Field, Modal, useForm, useLoad, useToast } from "./ui";

/** R02-02 + R12.1 报价内快速新增主数据子表单：保存后自动选中并同步刷新自动入库词典；request_id 幂等。 */

function useQuickSubmit(onSaved: (opt: any) => void, onClose: () => void) {
  const { notify, fail } = useToast();
  const [busy, setBusy] = useState(false);
  const submit = async (path: string, body: Record<string, any>) => {
    if (busy) return;
    setBusy(true);
    try {
      const o = await post<any>(path, body);
      refreshBusinessOptions();
      notify("已保存并自动选中");
      onSaved(o);
      onClose();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return { busy, submit };
}

export const newRequestId = () => (typeof crypto !== "undefined" && crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));

export function QuickAccountForm({ onSaved, onClose }: { onSaved: (o: any) => void; onClose: () => void }) {
  const { busy, submit } = useQuickSubmit(onSaved, onClose);
  const [rid] = useState(newRequestId);
  const f = useForm({ name: "", industry: "", region: "", remark: "" });
  return (
    <Modal title="新增客户" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.name.trim()} onClick={() => submit("/quotations/quick-create-account/", { ...f.v, request_id: rid })}>{busy ? "保存中…" : "保存并使用"}</button></>}>
      <div className="fieldset">
        <Field label="客户名称 *" err={f.errs.name} full hint="名称相近的已有客户会提示选择，不会重复创建"><input className="input" {...f.bind("name")} placeholder="公司全称" autoFocus /></Field>
        <Field label="行业（可选）"><ComboSelect kind="INDUSTRY" value={f.v.industry} onChange={(val) => f.setV((x) => ({ ...x, industry: val }))} placeholder="下拉选择或输入，不确定可留空" /></Field>
        <Field label="地区（可选）"><ComboSelect kind="REGION" value={f.v.region} onChange={(val) => f.setV((x) => ({ ...x, region: val }))} placeholder="下拉选择或输入，不确定可留空" /></Field>
        <Field label="备注" full><textarea className="input textarea" {...f.bind("remark")} /></Field>
      </div>
    </Modal>
  );
}

export function QuickContactForm({ account, accountName, onSaved, onClose }: { account: number; accountName?: string; onSaved: (o: any) => void; onClose: () => void }) {
  const { busy, submit } = useQuickSubmit(onSaved, onClose);
  const [rid] = useState(newRequestId);
  const f = useForm({ name: "", department: "", position: "", mobile: "", phone: "", email: "" });
  return (
    <Modal title={`新增联系人${accountName ? `（归属：${accountName}）` : ""}`} onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.name.trim()} onClick={() => submit("/quotations/quick-create-contact/", { ...f.v, account, request_id: rid })}>{busy ? "保存中…" : "保存并使用"}</button></>}>
      <div className="fieldset">
        <Field label="姓名 *" err={f.errs.name} full><input className="input" {...f.bind("name")} autoFocus /></Field>
        <Field label="部门"><input className="input" {...f.bind("department")} /></Field>
        <Field label="职位"><input className="input" {...f.bind("position")} /></Field>
        <Field label="手机"><input className="input" {...f.bind("mobile")} /></Field>
        <Field label="电话"><input className="input" {...f.bind("phone")} /></Field>
        <Field label="邮箱"><input className="input" {...f.bind("email")} /></Field>
      </div>
    </Modal>
  );
}

export function QuickProjectForm({ onSaved, onClose }: { onSaved: (o: any) => void; onClose: () => void }) {
  const { busy, submit } = useQuickSubmit(onSaved, onClose);
  const [rid] = useState(newRequestId);
  const f = useForm({ name: "", industry: "", machine_type: "", region: "" });
  return (
    <Modal title="新增项目" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.name.trim()} onClick={() => submit("/quotations/quick-create-project/", { ...f.v, request_id: rid })}>{busy ? "保存中…" : "保存并使用"}</button></>}>
      <div className="fieldset">
        <Field label="项目名称 *" err={f.errs.name} full><input className="input" {...f.bind("name")} placeholder="允许真实同名项目（按编号/客户/区域区分）" autoFocus /></Field>
        <Field label="行业（可选）" hint="下拉直选，也可输入新值自动入库；不确定可不选">
          <ComboSelect kind="INDUSTRY" value={f.v.industry} onChange={(val) => f.setV((x) => ({ ...x, industry: val }))} placeholder="选择行业（可留空）" />
        </Field>
        <Field label="主机类型（可选）" hint="下拉直选，也可输入新值自动入库；不确定可不选">
          <ComboSelect kind="MACHINE_TYPE" value={f.v.machine_type} onChange={(val) => f.setV((x) => ({ ...x, machine_type: val }))} placeholder="选择主机类型（可留空）" />
        </Field>
        <Field label="地区（可选）" full>
          <ComboSelect kind="REGION" value={f.v.region} onChange={(val) => f.setV((x) => ({ ...x, region: val }))} placeholder="选择或输入地区（可留空）" />
        </Field>
      </div>
    </Modal>
  );
}

const QUICK_PRODUCT_BRANDS = ["Field", "Bolenteck", "Kelad"];

export function QuickProductForm({ onSaved, onClose }: { onSaved: (o: any) => void; onClose: () => void }) {
  const { can } = useAuth();
  const { busy, submit } = useQuickSubmit(onSaved, onClose);
  const [rid] = useState(newRequestId);
  const [cats] = useLoad<any[]>(() => get<any[]>("/product-categories/"), []);
  const [supplyTypes] = useLoad<any[]>(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const f = useForm({ model: "", name: "", brand: "", category: "", supply_type: "", technical_desc: "" });
  const [params, setParams] = useState<ParamRow[]>([]);
  const allowFull = can("product.write");
  return (
    <Modal wide title="新增产品型号（存入型号库）" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.model.trim() || !f.v.name.trim() || !f.v.category} onClick={() => submit("/quotations/quick-create-product/", { model: f.v.model, name: f.v.name, brand: f.v.brand, category: f.v.category, supply_type: f.v.supply_type || null, ...(allowFull ? { technical_desc: f.v.technical_desc, params: cleanParamRows(params) } : {}), request_id: rid })}>{busy ? "保存中…" : "保存并加入报价"}</button></>}>
      <div className="fieldset">
        <Field label="型号 *" err={f.errs.model}><input className="input" {...f.bind("model")} autoFocus /></Field>
        <Field label="名称 *" err={f.errs.name}><input className="input" {...f.bind("name")} /></Field>
        <Field label="品牌" err={f.errs.brand}>
          <select className="select" {...f.bind("brand")}>
            <option value="">（未指定）</option>
            {QUICK_PRODUCT_BRANDS.map((b) => <option key={b} value={b}>{b}</option>)}
          </select>
        </Field>
        <Field label="类别 *" err={f.errs.category}><select className="select" {...f.bind("category")}><option value="">请选择</option>{(cats || []).map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></Field>
        <Field label="供货产品类型" full hint="加入报价后将自动带出以下默认描述与参数；含税单价请在报价行确认">
          <select className="select" {...f.bind("supply_type")}>
            <option value="">（未映射）</option>
            {(supplyTypes || []).filter((o: any) => o.active).map((o: any) => <option key={o.id} value={o.id}>{o.name}</option>)}
          </select>
        </Field>
        {allowFull && (
          <>
            <Field label="默认描述说明（可选）" full hint="A 模板打印在“描述说明 Description”列；选入报价后仍可按单修改">
              <textarea className="input textarea" style={{ minHeight: 52 }} {...f.bind("technical_desc")} placeholder="例如：动力电缆 C级阻燃 380V IP55（选填）" />
            </Field>
            <Field label="默认技术参数（可选）" full hint="选入报价自动带出并勾选显示；在报价行也可随时增改">
              <ParamRowsEditor rows={params} onChange={setParams} />
            </Field>
          </>
        )}
      </div>
    </Modal>
  );
}
