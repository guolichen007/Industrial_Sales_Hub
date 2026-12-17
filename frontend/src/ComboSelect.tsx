import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { get } from "./api";

export type BusinessOptionItem = {
  id: number;
  kind: string;
  kind_label?: string;
  name: string;
  meta?: Record<string, string>;
  sort: number;
  active: boolean;
};

// 轻量共享词典缓存：任意表单保存自动入库新词条后调用 refreshBusinessOptions() 即刻同步全部下拉
let _cache: BusinessOptionItem[] | null = null;
let _inflight: Promise<BusinessOptionItem[]> | null = null;
const _listeners = new Set<(items: BusinessOptionItem[]) => void>();

async function _fetchAll(force = false): Promise<BusinessOptionItem[]> {
  if (!force && _cache) return _cache;
  if (!force && _inflight) return _inflight;
  _inflight = get<BusinessOptionItem[]>("/business-options/")
    .then((rows) => {
      _cache = Array.isArray(rows) ? rows : [];
      _listeners.forEach((fn) => fn(_cache!));
      return _cache;
    })
    .catch(() => _cache || [])
    .finally(() => {
      _inflight = null;
    });
  return _inflight;
}

export function refreshBusinessOptions() {
  void _fetchAll(true);
}

export function useBusinessOptions(kind: string): BusinessOptionItem[] {
  const [all, setAll] = useState<BusinessOptionItem[]>(_cache || []);
  useEffect(() => {
    const fn = (items: BusinessOptionItem[]) => setAll(items);
    _listeners.add(fn);
    if (_cache) setAll(_cache);
    else void _fetchAll(false);
    return () => {
      _listeners.delete(fn);
    };
  }, []);
  return useMemo(
    () => all.filter((x) => x.kind === kind && x.active).sort((a, b) => a.sort - b.sort || a.id - b.id),
    [all, kind],
  );
}

type ComboSelectProps = {
  kind?: string;
  options?: BusinessOptionItem[];
  value: string;
  onChange: (val: string) => void;
  onCommit?: (val: string) => void;
  onSelectOption?: (opt: BusinessOptionItem) => void;
  subLabel?: (opt: BusinessOptionItem) => string;
  placeholder?: string;
  disabled?: boolean;
  allowClear?: boolean;
  autoLearnHint?: boolean;
  style?: React.CSSProperties;
};

/** 通用可编辑下拉框：点击即展开全部预设选项，支持输入筛选，也支持自由输入范围外的新值并在保存后自动入库复用。 */
export default function ComboSelect({
  kind,
  options: explicitOptions,
  value,
  onChange,
  onCommit,
  onSelectOption,
  subLabel,
  placeholder,
  disabled,
  allowClear = true,
  autoLearnHint = true,
  style,
}: ComboSelectProps) {
  const loadedOptions = useBusinessOptions(kind || "__NONE__");
  const options = explicitOptions ?? loadedOptions;
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(-1);
  const [typing, setTyping] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const pickedRef = useRef(false);
  const [rect, setRect] = useState<{ left: number; top: number; width: number; maxH: number } | null>(null);

  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      const target = e.target as Node;
      if (wrapRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
      setTyping(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  useLayoutEffect(() => {
    if (!open || disabled) {
      setRect(null);
      return;
    }
    const update = () => {
      const el = wrapRef.current;
      if (!el) return;
      const r = el.getBoundingClientRect();
      const below = window.innerHeight - r.bottom - 8;
      const above = r.top - 8;
      const openUp = below < 160 && above > below;
      const maxH = Math.max(120, Math.min(230, openUp ? above : below));
      const top = openUp ? Math.max(8, r.top - maxH - 2) : r.bottom + 2;
      setRect({ left: r.left, top, width: Math.max(r.width, 160), maxH });
    };
    update();
    window.addEventListener("scroll", update, true);
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update, true);
      window.removeEventListener("resize", update);
    };
  }, [open, disabled]);

  const trimmed = (value || "").trim();
  const filtered = useMemo(() => {
    if (!typing || !trimmed) return options;
    const q = trimmed.toLowerCase();
    return options.filter((o) => {
      const sub = subLabel ? subLabel(o) : "";
      return o.name.toLowerCase().includes(q) || sub.toLowerCase().includes(q);
    });
  }, [options, typing, trimmed, subLabel]);

  const exactMatch = useMemo(
    () => Boolean(trimmed && options.some((o) => o.name.trim().toLowerCase() === trimmed.toLowerCase())),
    [options, trimmed],
  );

  const choose = (opt: BusinessOptionItem) => {
    pickedRef.current = true;
    setOpen(false);
    setTyping(false);
    onChange(opt.name);
    if (onSelectOption) onSelectOption(opt);
    else if (onCommit) onCommit(opt.name);
    setTimeout(() => {
      pickedRef.current = false;
    }, 0);
  };

  const clear = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    pickedRef.current = true;
    onChange("");
    if (onCommit) onCommit("");
    setTyping(false);
    setTimeout(() => {
      pickedRef.current = false;
    }, 0);
  };

  return (
    <div ref={wrapRef} style={{ position: "relative", width: "100%", ...style }}>
      <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
        <input
          className="input"
          value={value}
          disabled={disabled}
          placeholder={placeholder}
          style={{ paddingRight: allowClear && value && !disabled ? 44 : 26 }}
          onFocus={() => {
            if (!disabled) {
              setOpen(true);
              setTyping(false);
              setHi(-1);
            }
          }}
          onChange={(e) => {
            onChange(e.target.value);
            setTyping(true);
            setOpen(true);
            setHi(-1);
          }}
          onBlur={() => {
            setTimeout(() => {
              if (!pickedRef.current && onCommit) onCommit(value);
            }, 120);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setOpen(true);
              setHi((i) => Math.min(filtered.length - 1, i + 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setHi((i) => Math.max(-1, i - 1));
            } else if (e.key === "Enter") {
              if (open && hi >= 0 && filtered[hi]) {
                e.preventDefault();
                choose(filtered[hi]);
              } else {
                setOpen(false);
                setTyping(false);
                if (onCommit) onCommit(value);
              }
            } else if (e.key === "Escape") {
              setOpen(false);
              setTyping(false);
            }
          }}
        />
        {!disabled && allowClear && value && (
          <button
            type="button"
            tabIndex={-1}
            aria-label="清空"
            title="清空"
            onMouseDown={clear}
            style={{
              position: "absolute",
              right: 22,
              border: 0,
              background: "transparent",
              color: "#7c8b99",
              cursor: "pointer",
              padding: "0 4px",
              fontSize: 14,
              lineHeight: 1,
            }}
          >
            ×
          </button>
        )}
        {!disabled && (
          <button
            type="button"
            tabIndex={-1}
            aria-label="展开选项"
            onMouseDown={(e) => {
              e.preventDefault();
              setTyping(false);
              setOpen((o) => !o);
            }}
            style={{
              position: "absolute",
              right: 6,
              border: 0,
              background: "transparent",
              color: "#6b7c8c",
              cursor: "pointer",
              padding: "0 3px",
              fontSize: 11,
              lineHeight: 1,
            }}
          >
            ▾
          </button>
        )}
      </div>
      {open && !disabled && rect && createPortal(
        <div
          ref={menuRef}
          style={{
            position: "fixed",
            left: rect.left,
            top: rect.top,
            width: rect.width,
            zIndex: 2000,
            background: "#fff",
            border: "1px solid #cbd5e1",
            borderRadius: 8,
            boxShadow: "0 10px 24px rgba(15, 23, 42, 0.14)",
            maxHeight: rect.maxH,
            overflowY: "auto",
          }}
        >
          {filtered.map((opt, idx) => {
            const sub = subLabel ? subLabel(opt) : "";
            const active = idx === hi || opt.name === value;
            return (
              <div
                key={opt.id}
                onMouseDown={(e) => {
                  e.preventDefault();
                  choose(opt);
                }}
                onMouseEnter={() => setHi(idx)}
                style={{
                  padding: "7px 10px",
                  cursor: "pointer",
                  background: active ? "#eef7f6" : "#fff",
                  borderBottom: "1px solid #f1f5f9",
                  fontSize: 13,
                }}
              >
                <div style={{ fontWeight: opt.name === value ? 600 : 400, color: "#0f172a" }}>{opt.name}</div>
                {sub && <div style={{ fontSize: 11, color: "#64748b", marginTop: 1 }}>{sub}</div>}
              </div>
            );
          })}
          {filtered.length === 0 && !trimmed && (
            <div style={{ padding: "8px 10px", fontSize: 12, color: "#94a3b8" }}>暂无预设，可直接输入</div>
          )}
          {autoLearnHint && trimmed && !exactMatch && (
            <div
              onMouseDown={(e) => {
                e.preventDefault();
                setOpen(false);
                setTyping(false);
                if (onCommit) onCommit(value);
              }}
              style={{
                padding: "7px 10px",
                fontSize: 12,
                color: "#0b7d74",
                background: "#f4fbfa",
                cursor: "pointer",
              }}
            >
              使用自定义值「{trimmed}」（保存后自动入库，下次直接下拉选择）
            </div>
          )}
        </div>,
        document.body,
      )}
    </div>
  );
}
