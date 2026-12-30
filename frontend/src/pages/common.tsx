import { useRef, useState } from "react";
import { api, del, dt, get, patch } from "../api";
import { useAuth } from "../auth";
import { Modal, useLoad, useToast } from "../ui";

const KLASS: Record<string, string> = { INTERNAL: "内部", PRESALE: "售前资料", DELIVERY: "交付/进度" };

function isPdfAttachment(a: any): boolean {
  const fn = String(a?.filename || "").toLowerCase();
  return a?.content_type === "application/pdf" || fn.endsWith(".pdf");
}

function isImageAttachment(a: any): boolean {
  const fn = String(a?.filename || "").toLowerCase();
  return String(a?.content_type || "").startsWith("image/") || /\.(png|jpe?g|webp)$/.test(fn);
}

export function Attachments({
  ownerType,
  ownerId,
  canUpload,
  title,
  purpose,
  quoteRevisionId,
  accept,
  uploadLabel,
  emptyHint,
}: {
  ownerType: string;
  ownerId: number;
  canUpload: boolean;
  title: string;
  purpose?: string;
  quoteRevisionId?: number;
  accept?: string;
  uploadLabel?: string;
  emptyHint?: string;
}) {
  const { notify, fail } = useToast();
  const query = `/attachments/?owner_type=${ownerType}&owner_id=${ownerId}${purpose ? `&purpose=${purpose}` : ""}${quoteRevisionId ? `&quote_revision=${quoteRevisionId}` : ""}`;
  const [list, reload, , err] = useLoad(() => get<any[]>(query), [query]);
  const ref = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [previewAtt, setPreviewAtt] = useState<any>(null);
  const { can, me, hasRole, isSalesRestricted } = useAuth();
  const [klass, setKlass] = useState(ownerType === "project" && !isSalesRestricted ? "INTERNAL" : "");
  const manage = can("project.edit_any");
  const canDeleteAny = hasRole("LEADER") || hasRole("ADMIN") || can("project.delete");

  const upload = async (f: File) => {
    const fd = new FormData();
    fd.append("owner_type", ownerType);
    fd.append("owner_id", String(ownerId));
    if (klass) fd.append("klass", klass);
    if (purpose) fd.append("purpose", purpose);
    if (quoteRevisionId) fd.append("quote_revision", String(quoteRevisionId));
    fd.append("file", f);
    setBusy(true);
    try {
      await api("/attachments/", { form: fd });
      notify("上传成功");
      reload();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
      if (ref.current) ref.current.value = "";
    }
  };
  return (
    <div>
      <div className="sectionhead">
        <h2>{title}</h2>
        {canUpload && (
          <>
            {ownerType === "project" && manage && <select className="select" value={klass} onChange={(e) => setKlass(e.target.value)} title="附件类别"><option value="INTERNAL">内部</option><option value="DELIVERY">交付/进度</option></select>}
            <input ref={ref} type="file" hidden accept={accept || ".pdf,.png,.jpg,.jpeg,.xlsx,.docx,.zip"} onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
            <button className="btn mini soft" disabled={busy} onClick={() => ref.current?.click()}>{busy ? "上传中…" : uploadLabel || "+ 上传附件"}</button>
          </>
        )}
      </div>
      {err ? <div className="sub">{err}</div> : (
        <div className="tablewrap">
        <table className="data">
          <thead><tr><th>文件</th><th>类别 / 用途</th><th>大小</th><th>上传人</th><th>时间</th><th /></tr></thead>
          <tbody>
            {(list || []).map((a) => {
              const previewable = isPdfAttachment(a) || isImageAttachment(a);
              const purposeLabel = a.purpose === "QUOTE_XLSX_EDITED"
                ? (isPdfAttachment(a) ? "线下正式 PDF" : "线下修改 Excel")
                : (KLASS[a.klass] || a.klass);
              return (
                <tr key={a.id}>
                  <td>{a.filename}{a.quote_revision_code && <div className="micro">版本：{a.quote_revision_code}</div>}</td>
                  <td>
                    <span className={a.purpose === "QUOTE_XLSX_EDITED" ? "chip blue" : ""}>{purposeLabel}</span>
                    {a.sales_visible && <span className="chip blue" style={{ marginLeft: 4 }}>销售可见</span>}
                  </td>
                  <td>{(a.size / 1024).toFixed(1)} KB</td><td>{a.uploaded_by_name}</td><td>{dt(a.uploaded_at, true)}</td>
                  <td className="rowactions">
                    {previewable && <button className="btn mini primary" onClick={() => setPreviewAtt(a)}>预览</button>}
                    <a className="btn mini" href={`/api/attachments/${a.id}/download/`}>下载</a>
                    {manage && a.klass === "DELIVERY" && <button className="btn mini" onClick={() => patch(`/attachments/${a.id}/`, { sales_visible: !a.sales_visible }).then(reload).catch(fail)}>{a.sales_visible ? "撤回销售可见" : "授权销售可见"}</button>}
                    {canUpload && (a.uploaded_by_name === me?.name || canDeleteAny) && <button className="btn mini warn" onClick={() => confirm(`删除附件「${a.filename}」？`) && del(`/attachments/${a.id}/`).then(reload).catch(fail)}>删除</button>}
                  </td>
                </tr>
              );
            })}
            {list && list.length === 0 && <tr><td colSpan={6} className="empty-cell">{emptyHint || "暂无附件（支持 PDF、图片、xlsx、docx、zip，≤20MB；PDF 与图片上传后支持在线预览）"}</td></tr>}
          </tbody>
        </table>
        </div>
      )}
      {previewAtt && (
        <Modal
          wide
          title={`在线预览 · ${previewAtt.filename}`}
          onClose={() => setPreviewAtt(null)}
          foot={
            <>
              <a className="btn" href={`/api/attachments/${previewAtt.id}/download/?inline=1`} target="_blank" rel="noreferrer">新窗口打开</a>
              <a className="btn primary" href={`/api/attachments/${previewAtt.id}/download/`}>下载原文件</a>
              <button className="btn" onClick={() => setPreviewAtt(null)}>关闭</button>
            </>
          }
        >
          {isPdfAttachment(previewAtt) ? (
            <iframe className="pdfframe" src={`/api/attachments/${previewAtt.id}/download/?inline=1`} title={previewAtt.filename} />
          ) : (
            <div style={{ textAlign: "center", maxHeight: "72vh", overflow: "auto" }}>
              <img src={`/api/attachments/${previewAtt.id}/download/?inline=1`} alt={previewAtt.filename} style={{ maxWidth: "100%", borderRadius: 6 }} />
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
