import ComboSelect from "./ComboSelect";

export type ParamRow = {
  key: string;
  label: string;
  value: string;
  unit: string;
};

export function makeParamKey(existing: ParamRow[]): string {
  const used = new Set(existing.map((p) => p.key));
  let i = existing.length + 1;
  while (used.has(`p${i}`)) i += 1;
  return `p${i}`;
}

export function cleanParamRows(rows: ParamRow[]): ParamRow[] {
  const out: ParamRow[] = [];
  const used = new Set<string>();
  rows.forEach((r, idx) => {
    const label = (r.label || "").trim();
    if (!label) return;
    let key = (r.key || `p${idx + 1}`).trim();
    if (!key || used.has(key)) key = `p${idx + 1}_${out.length + 1}`;
    used.add(key);
    out.push({ key, label, value: (r.value || "").trim(), unit: (r.unit || "").trim() });
  });
  return out;
}

/** 轻量级技术参数键值对编辑器：支持从 PARAM_LABEL 常用参数下拉联想并自动带出单位，也支持自由输入并自动入库。 */
export default function ParamRowsEditor({
  rows,
  onChange,
  disabled,
  addLabel = "+ 添加参数",
}: {
  rows: ParamRow[];
  onChange: (next: ParamRow[]) => void;
  disabled?: boolean;
  addLabel?: string;
}) {
  const update = (idx: number, patchObj: Partial<ParamRow>) => {
    onChange(rows.map((r, i) => (i === idx ? { ...r, ...patchObj } : r)));
  };
  const remove = (idx: number) => onChange(rows.filter((_, i) => i !== idx));
  const add = () => onChange([...rows, { key: makeParamKey(rows), label: "", value: "", unit: "" }]);

  return (
    <div style={{ display: "grid", gap: 6 }}>
      {rows.map((r, idx) => (
        <div key={r.key || idx} style={{ display: "grid", gridTemplateColumns: "1.4fr 1.2fr 0.8fr auto", gap: 6, alignItems: "center" }}>
          <ComboSelect
            kind="PARAM_LABEL"
            value={r.label}
            disabled={disabled}
            placeholder="参数名（如：制动力矩）"
            subLabel={(o) => (o.meta?.unit ? `默认单位：${o.meta.unit}` : "")}
            onChange={(val) => update(idx, { label: val })}
            onSelectOption={(opt) => update(idx, { label: opt.name, unit: r.unit || opt.meta?.unit || "" })}
          />
          <input
            className="input"
            disabled={disabled}
            value={r.value}
            placeholder="参数值（如：940）"
            onChange={(e) => update(idx, { value: e.target.value })}
          />
          <input
            className="input"
            disabled={disabled}
            value={r.unit}
            placeholder="单位（如：Nm）"
            onChange={(e) => update(idx, { unit: e.target.value })}
          />
          {!disabled && (
            <button type="button" className="btn mini warn" onClick={() => remove(idx)}>
              删
            </button>
          )}
        </div>
      ))}
      {!disabled && (
        <div>
          <button type="button" className="btn mini" onClick={add}>
            {addLabel}
          </button>
        </div>
      )}
    </div>
  );
}
