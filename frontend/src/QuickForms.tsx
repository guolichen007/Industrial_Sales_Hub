import { useState } from "react";
import { get, post } from "./api";
import { Field, Modal, useForm, useLoad, useToast } from "./ui";

/** R02-02 报价内快速新增主数据子表单：保存后自动选中；request_id 幂等（重试同键同内容返回原对象）。 */

function useQuickSubmit(onSaved: (opt: any) => void, onClose: () => void) {
  const { notify, fail } = useToast();
  const [busy, setBusy] = useState(false);
  const submit = async (path: string, body: Record<string, any>) => {
    if (busy) return;
    setBusy(true);
    try {
      const o = await post<any>(path, body);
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
        <Field label="行业"><input className="input" {...f.bind("industry")} /></Field>
        <Field label="地区"><input className="input" {...f.bind("region")} /></Field>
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
        <Field label="行业"><input className="input" {...f.bind("industry")} placeholder="港口、电厂、钢厂…" /></Field>
        <Field label="主机类型"><input className="input" {...f.bind("machine_type")} placeholder="斗轮机、皮带输送机…" /></Field>
        <Field label="地区"><input className="input" {...f.bind("region")} /></Field>
      </div>
    </Modal>
  );
}

export function QuickProductForm({ onSaved, onClose }: { onSaved: (o: any) => void; onClose: () => void }) {
  const { busy, submit } = useQuickSubmit(onSaved, onClose);
  const [rid] = useState(newRequestId);
  const [cats] = useLoad<any[]>(() => get<any[]>("/product-categories/"), []);
  const f = useForm({ sku: "", model: "", name: "", brand: "", unit: "台", tax_rate: "0.13", base_price: "", category: "" });
  return (
    <Modal wide title="新增产品型号（存入型号库）" onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={busy || !f.v.sku.trim() || !f.v.name.trim() || !f.v.category} onClick={() => submit("/quotations/quick-create-product/", { ...f.v, request_id: rid })}>{busy ? "保存中…" : "保存并加入报价"}</button></>}>
      <div className="fieldset">
        <Field label="型号编码（SKU）*" err={f.errs.sku} hint="全库唯一"><input className="input" {...f.bind("sku")} autoFocus /></Field>
        <Field label="型号" err={f.errs.model}><input className="input" {...f.bind("model")} /></Field>
        <Field label="名称 *" err={f.errs.name}><input className="input" {...f.bind("name")} /></Field>
        <Field label="品牌"><input className="input" {...f.bind("brand")} /></Field>
        <Field label="类别 *" err={f.errs.category}><select className="select" {...f.bind("category")}><option value="">请选择</option>{(cats || []).map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></Field>
        <Field label="单位"><input className="input" {...f.bind("unit")} /></Field>
        <Field label="税率" hint="0.13 = 13%"><input className="input" {...f.bind("tax_rate")} /></Field>
        <Field label="参考价（元）" hint="新录入的含税参考价，仅作报价选型参考"><input className="input" {...f.bind("base_price")} /></Field>
      </div>
    </Modal>
  );
}
