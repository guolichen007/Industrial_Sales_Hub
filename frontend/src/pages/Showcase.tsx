/** 业绩展示（销售下载中心）：
 *  整合「客户业绩表自定义列导出（PDF / Excel）」与「对外案例册生成（PDF）」两大销售高频下载场景。
 *  所有数据经服务端严格白名单裁剪，不含合同金额、成本、内部备注、投资方与未授权名称。
 */
import { useEffect, useState } from "react";
import { downloadFile, get, post } from "../api";
import { useAuth } from "../auth";
import ComboSelect from "../ComboSelect";
import { Loading, PageHead, useLoad, useToast } from "../ui";
import Cases from "./Cases";

const EXPORT_COLUMNS: [string, string][] = [
  ["year", "年份"],
  ["customer_name", "客户名称（脱敏/授权）"],
  ["project_name", "项目名称（脱敏/授权）"],
  ["region", "地区"],
  ["industry", "行业"],
  ["machine_type", "主机类型"],
  ["product_name", "产品名称"],
  ["model", "产品型号"],
  ["unit", "单位"],
  ["qty", "数量"],
  ["delivery_date", "交付日期"],
];

function CustomerExportBoard() {
  const { notify, fail } = useToast();
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [entId, setEntId] = useState("");
  const [selSt, setSelSt] = useState<number[]>([]);
  const [industry, setIndustry] = useState("");
  const [machineType, setMachineType] = useState("");
  const [region, setRegion] = useState("");
  const [yearFrom, setYearFrom] = useState("");
  const [yearTo, setYearTo] = useState("");
  const [cols, setCols] = useState<string[]>(["year", "customer_name", "project_name", "region", "industry", "machine_type", "product_name", "model", "unit", "qty"]);
  const [prev, setPrev] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  const toggleSt = (id: number) => setSelSt((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));
  const toggleCol = (k: string) => setCols((p) => (p.includes(k) ? (p.length > 1 ? p.filter((x) => x !== k) : p) : [...p, k]));

  const buildPayload = () => ({
    legal_entity: entId ? Number(entId) : null,
    supply_type_ids: selSt,
    industry,
    machine_type: machineType,
    region,
    year_from: yearFrom ? Number(yearFrom) : null,
    year_to: yearTo ? Number(yearTo) : null,
    columns: cols,
  });

  const runPreview = async () => {
    setBusy(true);
    try {
      const r = await post("/performances/customer-export/preview/", buildPayload());
      setPrev(r);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void runPreview();
  }, [entId, selSt.join(","), industry, machineType, region, yearFrom, yearTo]);

  const doDownload = async (fmt: "pdf" | "xlsx") => {
    setBusy(true);
    try {
      await downloadFile(
        `/performances/customer-export/${fmt}/`,
        { method: "POST", body: buildPayload() },
        `对外业绩表.${fmt}`,
      );
      notify(`对外业绩表 ${fmt.toUpperCase()} 已开始下载`);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid">
      <div className="card cardpad">
        <div className="sectionhead">
          <h2>筛选条件与自定义输出列</h2>
          <div className="rowactions">
            <button className="btn" disabled={busy || !prev?.rows?.length} onClick={() => doDownload("xlsx")}>下载 Excel</button>
            <button className="btn primary" disabled={busy || !prev?.rows?.length} onClick={() => doDownload("pdf")}>下载 PDF</button>
          </div>
        </div>
        <div className="toolbar" style={{ flexWrap: "wrap" }}>
          <select className="select" value={entId} onChange={(e) => setEntId(e.target.value)}>
            <option value="">全部所属公司</option>
            {(ents || []).map((e: any) => <option key={e.id} value={e.id}>{e.short_name}</option>)}
          </select>
          <div style={{ width: 150 }}><ComboSelect kind="INDUSTRY" value={industry} onChange={setIndustry} placeholder="行业筛选" autoLearnHint={false} /></div>
          <div style={{ width: 150 }}><ComboSelect kind="MACHINE_TYPE" value={machineType} onChange={setMachineType} placeholder="主机类型筛选" autoLearnHint={false} /></div>
          <div style={{ width: 140 }}><ComboSelect kind="REGION" value={region} onChange={setRegion} placeholder="地区筛选" autoLearnHint={false} /></div>
          <input className="input" style={{ width: 92 }} placeholder="起始年" value={yearFrom} onChange={(e) => setYearFrom(e.target.value.replace(/\D/g, ""))} />
          <input className="input" style={{ width: 92 }} placeholder="截止年" value={yearTo} onChange={(e) => setYearTo(e.target.value.replace(/\D/g, ""))} />
          <button className="btn mini" onClick={() => { setEntId(""); setSelSt([]); setIndustry(""); setMachineType(""); setRegion(""); setYearFrom(""); setYearTo(""); }}>清空筛选</button>
        </div>
        {supplyTypes && supplyTypes.length > 0 && (
          <div className="tagline" style={{ marginBottom: 10 }}>
            <span className="micro">产品类型（多选）：</span>
            {supplyTypes.filter((x: any) => x.active).map((x: any) => (
              <button key={x.id} type="button" className={"btn mini " + (selSt.includes(x.id) ? "primary" : "")} onClick={() => toggleSt(x.id)}>{x.name}</button>
            ))}
          </div>
        )}
        <div className="tagline" style={{ marginTop: 8 }}>
          <span className="micro">导出显示列（勾选即输出）：</span>
          {EXPORT_COLUMNS.map(([k, lbl]) => (
            <label key={k} className="chk micro">
              <input type="checkbox" checked={cols.includes(k)} onChange={() => toggleCol(k)} />
              {lbl}
            </label>
          ))}
        </div>
      </div>

      <div className="card cardpad">
        <div className="sectionhead">
          <h2>可下载业绩预览（共 {prev?.rows?.length ?? 0} 行）</h2>
          <small>仅包含已确认且授权对外展示的业绩明细；未授权名称已自动脱敏</small>
        </div>
        {!prev && busy ? <Loading /> : (
          <div className="tablewrap">
            <table className="data">
              <thead>
                <tr>
                  {EXPORT_COLUMNS.filter(([k]) => cols.includes(k)).map(([k, lbl]) => <th key={k}>{lbl}</th>)}
                </tr>
              </thead>
              <tbody>
                {(prev?.rows || []).slice(0, 60).map((row: any, i: number) => (
                  <tr key={i}>
                    {EXPORT_COLUMNS.filter(([k]) => cols.includes(k)).map(([k]) => (
                      <td key={k} style={{ whiteSpace: "normal" }}>{row[k] ?? "—"}</td>
                    ))}
                  </tr>
                ))}
                {prev && prev.rows.length === 0 && (
                  <tr><td colSpan={cols.length} className="empty-cell">暂无符合条件的可对外业绩（请商务在「业绩管理」中确认并勾选允许对外展示）</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

export default function Showcase() {
  const { can } = useAuth();
  const canExport = can("performance.customer_export");
  const canCase = can("case.read");
  const [tab, setTab] = useState<"export" | "cases">(canExport ? "export" : "cases");
  return (
    <>
      <PageHead k="PERFORMANCE SHOWCASE" title="业绩展示与下载" sub="面向销售与客户的对外业绩筛选下载中心 · 自动脱敏不含金额与内部备注" />
      <div className="tabbar" style={{ marginBottom: 14 }}>
        {canExport && <button className={tab === "export" ? "active" : ""} onClick={() => setTab("export")}>客户业绩表下载（PDF / Excel）</button>}
        {canCase && <button className={tab === "cases" ? "active" : ""} onClick={() => setTab("cases")}>对外案例册（PDF）</button>}
      </div>
      {tab === "export" && canExport ? <CustomerExportBoard /> : <Cases embedded />}
    </>
  );
}
