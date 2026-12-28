import { useState } from "react";
import { del, get, patch, post, qs } from "../api";
import { useAuth } from "../auth";
import { refreshBusinessOptions } from "../ComboSelect";
import ParamRowsEditor, { ParamRow, cleanParamRows } from "../ParamRowsEditor";
import { Chip, Field, Loading, Modal, PageHead, useForm, useLoad, useToast } from "../ui";
import { ImportModal } from "./Settings";

export const PRODUCT_BRANDS = ["Field", "Bolenteck", "Kelad"];

function ProductForm({ initial, cats, supplyTypes, onClose, onSaved }: { initial?: any; cats: any[]; supplyTypes: any[]; onClose: () => void; onSaved: () => void }) {
  const { notify, fail } = useToast();
  const f = useForm({
    model: initial?.model || "",
    name: initial?.name || "",
    category: initial?.category || cats[0]?.id || "",
    brand: initial?.brand || "",
    supply_type: initial?.supply_type || "",
    technical_desc: initial?.technical_desc || "",
    active: initial ? Boolean(initial.active) : true,
  });
  const [params, setParams] = useState<ParamRow[]>(
    Array.isArray(initial?.params)
      ? initial.params.map((p: any, i: number) => ({
          key: String(p.key || `p${i + 1}`),
          label: String(p.label || ""),
          value: String(p.value || ""),
          unit: String(p.unit || ""),
        }))
      : [],
  );
  const brandOptions = initial?.brand && !PRODUCT_BRANDS.includes(initial.brand) ? [initial.brand, ...PRODUCT_BRANDS] : PRODUCT_BRANDS;
  const save = async () => {
    try {
      const body = {
        model: f.v.model,
        name: f.v.name,
        category: f.v.category,
        brand: f.v.brand,
        supply_type: f.v.supply_type || null,
        technical_desc: f.v.technical_desc,
        params: cleanParamRows(params),
        active: f.v.active,
      };
      if (initial) await patch(`/products/${initial.id}/`, body);
      else await post("/products/", body);
      refreshBusinessOptions();
      notify("产品已保存（加入报价时将自动带出默认描述与技术参数）");
      onSaved();
    } catch (e) {
      f.catchErr(e);
      fail(e);
    }
  };
  return (
    <Modal wide title={initial ? `编辑产品 ${initial.model || initial.name}` : "新增产品型号"} onClose={onClose} foot={<><button className="btn" onClick={onClose}>取消</button><button className="btn primary" disabled={!f.v.model.trim() || !f.v.name.trim() || !f.v.category} onClick={save}>保存</button></>}>
      <div className="fieldset">
        <Field label="型号 *" err={f.errs.model}><input className="input" {...f.bind("model")} autoFocus /></Field>
        <Field label="名称 *" err={f.errs.name}><input className="input" {...f.bind("name")} /></Field>
        <Field label="类别 *" err={f.errs.category}><select className="select" {...f.bind("category")}>{cats.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></Field>
        <Field label="品牌" err={f.errs.brand} hint="产品品牌与合同出具主体相互独立">
          <select className="select" {...f.bind("brand")}>
            <option value="">（未指定）</option>
            {brandOptions.map((b) => <option key={b} value={b}>{b}{!PRODUCT_BRANDS.includes(b) ? "（历史保留）" : ""}</option>)}
          </select>
        </Field>
        <Field label="供货产品类型" hint="关联统一 SUPPLY_TYPE 字典，报价与合同将自动继承快照" full>
          <select className="select" {...f.bind("supply_type")}>
            <option value="">（未映射）</option>
            {supplyTypes.filter((o: any) => o.active || o.id === Number(f.v.supply_type)).map((o: any) => <option key={o.id} value={o.id}>{o.name}</option>)}
          </select>
        </Field>
        <Field label="默认描述说明（可选）" hint="选入报价时自动带出，打印在 A 模板“描述说明 Description”列或作为产品说明；在报价行中可随时修改" full>
          <textarea className="input textarea" style={{ minHeight: 56 }} {...f.bind("technical_desc")} placeholder="例如：动力电缆 C级阻燃 380V IP55（选填）" />
        </Field>
        <Field label="默认技术参数（可选）" hint="选入报价时自动带出并默认勾选显示；常用参数名支持下拉选择并自动带出单位，也可自由输入并自动入库" full>
          <ParamRowsEditor rows={params} onChange={setParams} />
        </Field>
        {initial && (
          <Field label="状态">
            <select className="select" value={f.v.active ? "1" : "0"} onChange={(e) => f.setV((x) => ({ ...x, active: e.target.value === "1" }))}>
              <option value="1">启用</option>
              <option value="0">停用</option>
            </select>
          </Field>
        )}
      </div>
      <div className="micro" style={{ marginTop: 8 }}>SKU 由系统自动生成；含税单价请在报价行中维护，产品库不保存固定参考价。</div>
    </Modal>
  );
}

export default function Products() {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("");
  const [active, setActive] = useState("1");
  const [cats, reloadCats] = useLoad(() => get<any[]>("/product-categories/"), []);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [list, reload, loading, err] = useLoad(() => get<any[]>("/products/" + qs({ q, category: cat, active })), [q, cat, active]);
  const [modal, setModal] = useState<any>(null);
  const toggle = async (p: any) => {
    try {
      await patch(`/products/${p.id}/`, { active: !p.active });
      notify(p.active ? "已停用（历史报价不受影响）" : "已启用");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const removeProduct = async (p: any) => {
    if (!confirm(`确定删除产品「${p.model} ${p.name}」？已生成历史报价中的快照文本不受影响。`)) return;
    try {
      await del(`/products/${p.id}/`);
      notify("产品已删除");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const addCat = async () => {
    const name = prompt("新类别名称");
    if (!name) return;
    try {
      await post("/product-categories/", { name });
      reloadCats();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <PageHead k="PRODUCT CATALOG" title="产品型号库" sub="维护基础身份信息与默认描述/技术参数（加入报价时自动带出）；含税单价在报价行维护">
        <button className="btn" onClick={addCat}>+ 类别</button>
        <button className="btn" onClick={() => setModal("import")}>Excel 导入</button>
        <button className="btn primary" disabled={!cats?.length} onClick={() => setModal("new")}>+ 新增产品</button>
      </PageHead>
      <div className="toolbar">
        <input className="input" placeholder="搜索型号、名称、品牌或历史编码" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={cat} onChange={(e) => setCat(e.target.value)}><option value="">全部类别</option>{(cats || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>
        <select className="select" value={active} onChange={(e) => setActive(e.target.value)}><option value="1">启用中</option><option value="0">已停用</option><option value="">全部</option></select>
      </div>
      <div className="card">
        {loading && !list ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>型号</th><th>名称</th><th>类别</th><th>品牌</th><th>供货产品类型</th><th>默认参数 / 描述</th><th>状态</th><th /></tr></thead>
              <tbody>
                {(list || []).map((p) => {
                  const pList = Array.isArray(p.params) ? p.params : [];
                  const paramSummary = pList.slice(0, 2).map((x: any) => `${x.label} ${x.value}${x.unit || ""}`).join("；") + (pList.length > 2 ? ` 等${pList.length}项` : "");
                  return (
                    <tr key={p.id}>
                      <td><b>{p.model}</b></td>
                      <td>{p.name}</td>
                      <td>{p.category_name}</td>
                      <td>{p.brand || "—"}</td>
                      <td>{p.supply_type_name || "—"}</td>
                      <td style={{ whiteSpace: "normal", maxWidth: 260 }} className="micro">
                        {paramSummary && <div>{paramSummary}</div>}
                        {p.technical_desc && <div style={{ color: "#64748b" }}>{p.technical_desc.slice(0, 60)}{p.technical_desc.length > 60 ? "…" : ""}</div>}
                        {!paramSummary && !p.technical_desc && "—"}
                      </td>
                      <td><Chip s={p.active ? "启用" : "停用"} cls={p.active ? "" : "gray"} /></td>
                      <td className="rowactions">
                        <button className="btn mini" onClick={() => setModal(p)}>编辑</button>
                        <button className="btn mini" onClick={() => toggle(p)}>{p.active ? "停用" : "启用"}</button>
                        {can("product.delete") && <button className="btn mini warn" onClick={() => removeProduct(p)}>删除</button>}
                      </td>
                    </tr>
                  );
                })}
                {list && list.length === 0 && <tr><td colSpan={8} className="empty-cell">暂无产品</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {modal === "import" && <ImportModal kind="products" onClose={() => setModal(null)} onDone={reload} />}
      {modal && modal !== "import" && cats && <ProductForm initial={modal === "new" ? undefined : modal} cats={cats} supplyTypes={supplyTypes || []} onClose={() => setModal(null)} onSaved={() => (setModal(null), reload())} />}
    </>
  );
}
