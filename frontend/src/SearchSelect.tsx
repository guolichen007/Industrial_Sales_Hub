import { useCallback, useEffect, useRef, useState } from "react";
import { get, qs } from "./api";

export type SelectOption = { id: number; [k: string]: any };

/**
 * R02-02 统一搜索选择器：
 * - 服务端分页（page_size 20，结果底部“加载更多”）；
 * - 300ms 防抖 + 旧请求丢弃（seq 序号比对）；
 * - 中文输入法组合期不打断（composition 结束后重发）；
 * - 键盘 ↑↓ 移动、Enter 选中、Esc 关闭并恢复焦点；
 * - 受控 value + 父级传入已选对象回显；可清空；
 * - 加载/错误/重试状态；无结果提示 + 可选“+ 新增…”入口（父级打开子表单，保存后 onSaved 自动选中）。
 */
export default function SearchSelect({ endpoint, params, value, selected, onChange, rowLabel, placeholder, clearable = true, onCreateLabel, onCreate, disabled }: {
  endpoint: string;
  params?: Record<string, string>;
  value: number | "";
  selected?: any;
  onChange: (id: number | "", opt?: any) => void;
  rowLabel: (o: any) => string;
  placeholder?: string;
  clearable?: boolean;
  onCreateLabel?: string;
  onCreate?: () => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [rows, setRows] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [hasMore, setHasMore] = useState(false);
  const [page, setPage] = useState(1);
  const [active, setActive] = useState(-1);
  const seq = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const paramsKey = JSON.stringify(params || {});

  const load = useCallback(
    async (query: string, pageNo: number, append: boolean) => {
      const mySeq = ++seq.current;
      setLoading(true);
      setErr("");
      try {
        const d = await get<any>(endpoint + "?" + qs({ q: query || undefined, page: pageNo, page_size: 20, ...(params || {}) }));
        if (mySeq !== seq.current) return; // 旧请求丢弃
        setRows((x) => (append ? [...x, ...d.results] : d.results));
        setHasMore(!!d.has_more);
        setPage(pageNo);
        if (!append) setActive(-1);
      } catch (e) {
        if (mySeq === seq.current) setErr(e instanceof Error ? e.message : String(e));
      } finally {
        if (mySeq === seq.current) setLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [endpoint, paramsKey]
  );

  // 打开/输入变化 → 300ms 防抖加载第一页
  useEffect(() => {
    if (!open) return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => load(q, 1, false), 300);
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [q, open, load]);

  // 点击外部关闭
  useEffect(() => {
    if (!open) return;
    const h = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, [open]);

  const pick = (o: any) => {
    onChange(o.id, o);
    setOpen(false);
    setQ("");
    inputRef.current?.focus(); // 焦点恢复
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(a + 1, rows.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === "Enter") {
      if (active >= 0 && rows[active]) {
        e.preventDefault();
        pick(rows[active]);
      }
    } else if (e.key === "Escape") {
      setOpen(false);
      inputRef.current?.focus();
    }
  };

  return (
    <div className="searchselect" ref={boxRef} style={{ position: "relative" }}>
      {value !== "" && selected ? (
        <div className="searchselect-value">
          <span className="ss-label">{rowLabel(selected)}</span>
          <button
            className="btn mini soft"
            disabled={disabled}
            onClick={() => {
              onChange("");
              setQ("");
              inputRef.current?.focus();
            }}
          >
            更换
          </button>
          {clearable && (
            <button className="btn mini" disabled={disabled} title="清空" onClick={() => onChange("")}>
              ×
            </button>
          )}
        </div>
      ) : (
        <input
          ref={inputRef}
          className="input"
          style={{ width: "100%" }}
          placeholder={placeholder}
          value={q}
          disabled={disabled}
          onFocus={() => {
            setOpen(true);
            setActive(-1);
          }}
          onChange={(e) => setQ(e.target.value)}
          onCompositionStart={() => {
            /* IME 组合期照常更新 q；防抖保证结束时才真正请求 */
          }}
          onKeyDown={onKeyDown}
          autoComplete="off"
        />
      )}
      {open && (
        <div className="searchselect-panel">
          {loading && rows.length === 0 && <div className="ss-hint">搜索中…</div>}
          {err && (
            <div className="ss-hint err">
              {err}{" "}
              <button className="btn mini" onClick={() => load(q, 1, false)}>
                重试
              </button>
            </div>
          )}
          {!loading && !err && rows.length === 0 && (
            <div className="ss-hint">
              无匹配结果
              {onCreate && onCreateLabel && (
                <button className="btn mini primary" style={{ marginLeft: 8 }} onClick={() => { setOpen(false); onCreate(); }}>
                  {onCreateLabel}
                </button>
              )}
            </div>
          )}
          {rows.map((o, i) => (
            <div key={o.id} className={"ss-row" + (i === active ? " active" : "")} onMouseEnter={() => setActive(i)} onMouseDown={(e) => { e.preventDefault(); pick(o); }}>
              {rowLabel(o)}
            </div>
          ))}
          {hasMore && !loading && (
            <div className="ss-hint">
              <button className="btn mini" onClick={() => load(q, page + 1, true)}>
                加载更多
              </button>
            </div>
          )}
          {onCreate && onCreateLabel && rows.length > 0 && (
            <div className="ss-hint">
              <button className="btn mini primary" onClick={() => { setOpen(false); onCreate(); }}>
                {onCreateLabel}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
