import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, del, dt, get, money, patch, post, qs } from "../api";
import { useAuth } from "../auth";
import { QUOTE_STATUS } from "../options";
import { Chip, Field, Loading, Modal, PageHead, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";
import { QuickAccountForm, QuickContactForm, QuickProjectForm, newRequestId } from "../QuickForms";

function NewQuote({
  projectId,
  preset,
  sourceRevision,
  lockedEntityId,
  onClose,
}: {
  projectId?: number;
  preset?: any;
  sourceRevision?: any;
  lockedEntityId?: number;
  onClose: () => void;
}) {
  const nav = useNavigate();
  const { fail } = useToast();
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const [entity, setEntity] = useState<number | "">(lockedEntityId || preset?.legal_entity || sourceRevision?.legal_entity || "");
  const [recipient, setRecipient] = useState<number | "">("");
  const [recipientObj, setRecipientObj] = useState<any>(null);
  const [contact, setContact] = useState<number | "">("");
  const [contactObj, setContactObj] = useState<any>(null);
  const [project, setProject] = useState<number | "">(projectId || "");
  const [projectObj, setProjectObj] = useState<any>(null);
  const [partyHint, setPartyHint] = useState<string>("");
  const [title, setTitle] = useState("");
  const [pickedRev, setPickedRev] = useState<any>(sourceRevision || null);
  const [copyPrices, setCopyPrices] = useState<boolean>(true);
  const [quick, setQuick] = useState<null | "account" | "contact" | "project">(null);
  const [busy, setBusy] = useState(false);
  const ridRef = useRef("");
  const ridSigRef = useRef("");

  useEffect(() => {
    if (projectId && project !== projectId) setProject(projectId);
  }, [projectId]);

  useEffect(() => {
    if (!project) {
      setPartyHint("");
      return;
    }
    let cancelled = false;
    get(`/projects/${project}/`).then((p: any) => {
      if (cancelled) return;
      setProjectObj(p);
      // R03.2-FINAL-CLOSURE：仅当项目存在唯一明确「客户」参与方时才自动建议接收客户，绝不把主机厂/业主/投资方冒充客户
      if (!recipient && Array.isArray(p?.parties)) {
        const clients = p.parties.filter((x: any) => x.party_role === "客户");
        const primaryClients = clients.filter((x: any) => x.is_primary);
        const picked = clients.length === 1 ? clients[0] : (primaryClients.length === 1 ? primaryClients[0] : null);
        if (picked?.account) {
          setRecipient(picked.account);
          setRecipientObj({ id: picked.account, name: picked.account_name });
          setPartyHint(`已根据项目唯一客户建议「${picked.account_name}」，可手动修改`);
          // 仅存在唯一明确关联联系人时提供默认建议
          get<any>("/contacts/options/" + qs({ account: String(picked.account) })).then((res) => {
            if (cancelled) return;
            const rows = Array.isArray(res) ? res : res?.results || [];
            if (rows.length === 1) {
              setContact(rows[0].id);
              setContactObj(rows[0]);
            }
          }).catch(() => null);
        } else if (clients.length > 1) {
          setPartyHint("该项目关联了多个客户，请手动确认本次报价的接收客户");
        } else {
          setPartyHint("");
        }
      }
    }).catch(() => null);
    return () => { cancelled = true; };
  }, [project]);

  const originEntityId = preset?.legal_entity || pickedRev?.legal_entity || null;
  const isCrossEntity = Boolean(originEntityId && entity && Number(originEntityId) !== Number(entity));
  useEffect(() => {
    if (isCrossEntity) setCopyPrices(false);
    else setCopyPrices(true);
  }, [isCrossEntity]);

  const mode = preset ? "preset" : sourceRevision !== undefined ? "history" : "blank";

  const presetEffectiveVer = preset ? (preset.effective_version ?? preset.published_version ?? preset.current_version) : null;

  // 仅当有效请求内容（含模板版本、公司、客户、项目、标题、是否继承价格）变化时才分配新 request_id；
  // 网络超时、断线、响应丢失等不确定失败下重试必须复用原 request_id，确保服务端幂等去重、不重复建单或重复计次。
  const reqSig = JSON.stringify({
    mode,
    presetId: preset?.id ?? null,
    version: presetEffectiveVer,
    revId: pickedRev?.id ?? null,
    entity,
    recipient,
    contact: contact || null,
    project: project || null,
    title,
    copyPrices,
  });
  if (!ridRef.current || ridSigRef.current !== reqSig) {
    ridRef.current = newRequestId();
    ridSigRef.current = reqSig;
  }

  const create = async () => {
    if (busy) return;
    setBusy(true);
    try {
      let q: any;
      if (mode === "preset") {
        q = await post(`/quote-presets/${preset.id}/apply/`, {
          legal_entity: entity,
          recipient,
          recipient_contact: contact || null,
          project: project || null,
          title,
          copy_prices: copyPrices,
          version: presetEffectiveVer,
          request_id: ridRef.current,
        });
      } else if (mode === "history") {
        if (!pickedRev?.id) return;
        q = await post("/quotations/copy-from-revision/", {
          source_revision_id: pickedRev.id,
          legal_entity: entity,
          recipient,
          recipient_contact: contact || null,
          project: project || null,
          title,
          copy_prices: copyPrices,
          request_id: ridRef.current,
        });
      } else {
        q = await post("/quotations/", {
          project: project || null,
          legal_entity: entity,
          recipient,
          recipient_contact: contact || null,
          title,
          request_id: ridRef.current,
        });
      }
      nav(`/quotes/${q.id}`);
    } catch (e) {
      // 网络超时/响应丢失/5xx 绝不更换 request_id，同内容重试沿用原 ID 触发幂等重放；
      // 版本冲突或参数错误由用户刷新/修改内容后通过 reqSig 变化自动生成新 ID。
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const pickRecipient = (id: number | "", o?: any) => {
    setRecipient(id);
    setRecipientObj(id === "" ? null : o || null);
    if (contact !== "" && contactObj?.account !== id) {
      setContact("");
      setContactObj(null);
    }
  };

  const modalTitle =
    mode === "preset"
      ? `应用常用模板 · ${preset.name}（${preset.scope === "SHARED" ? "正式 " : "个人 "}V${presetEffectiveVer}）`
      : mode === "history"
        ? "从历史冻结报价复制新建"
        : "新建空白报价 · 出具公司与接收客户";

  return (
    <Modal
      wide
      title={modalTitle}
      onClose={onClose}
      foot={
        <>
          <button className="btn" onClick={onClose}>取消</button>
          <button className="btn primary" disabled={busy || !entity || !recipient || (mode === "history" && !pickedRev?.id)} onClick={create}>
            {busy ? "创建中…" : "创建并编辑明细 →"}
          </button>
        </>
      }
    >
      <div className="steps">
        <span className="step current">① 主体与客户</span>
        <span className="step">② 产品与参数</span>
        <span className="step">③ 价格与条款</span>
        <span className="step">④ 预览与生成</span>
      </div>
      {mode === "history" && (
        <Field label="来源历史报价（仅已冻结正式版本）*" full hint="支持搜索历史报价编号、客户名或项目名">
          <SearchSelect
            endpoint="/quotations/options/"
            value={pickedRev?.id || ""}
            selected={pickedRev}
            onChange={(id, o) => {
              setPickedRev(id === "" ? null : o || null);
              if (o?.legal_entity && !entity) setEntity(o.legal_entity);
            }}
            rowLabel={(r) => `${r.code} · ${r.legal_entity_name} · ${r.customer_name}${r.project_name ? ` · ${r.project_name}` : ""} · ${money(r.total_gross)}`}
            placeholder="搜索历史报价编号、客户、项目…"
          />
        </Field>
      )}
      <Field label="出具公司（决定模板与编号前缀）*">
        <div className="grid cols3">
          {(ents || []).filter((e) => e.active).map((e) => (
            <div key={e.id} className={"choice" + (Number(entity) === e.id ? " selected" : "")} onClick={() => setEntity(e.id)} style={{ cursor: "pointer" }}>
              <h3>{e.short_name}</h3>
              <small>{e.name}<br />模板 {e.template_key}{e.template_ready ? "" : "（未签收）"}</small>
            </div>
          ))}
        </div>
      </Field>
      {(mode === "preset" || mode === "history") && (
        <div className="notice" style={{ marginTop: 10 }}>
          <div className="micro" style={{ marginBottom: 4 }}>
            {mode === "preset"
              ? `价格与明细来源：常用模板「${preset.name}」（${preset.scope === "SHARED" ? "正式 " : "个人 "}V${presetEffectiveVer}）`
              : pickedRev
                ? `价格与明细来源：历史冻结报价 ${pickedRev.code}（${pickedRev.legal_entity_name}）`
                : "请先选择来源历史冻结报价"}
          </div>
          <label className="chk">
            <input type="checkbox" checked={copyPrices} onChange={(e) => setCopyPrices(e.target.checked)} />
            继承来源单价{isCrossEntity ? "（当前为跨公司复制，默认不继承；取消勾选后新行单价待人工确认）" : "（同公司默认继承；取消勾选则新行单价待人工确认）"}
          </label>
        </div>
      )}
      <div className="fieldset" style={{ marginTop: 14 }}>
        <Field label="接收客户 *" full hint={partyHint || "报价必须明确接收客户；客户与联系人不会从模板/历史报价自动带入"}>
          <SearchSelect
            endpoint="/accounts/options/"
            value={recipient}
            selected={recipientObj}
            onChange={pickRecipient}
            rowLabel={(a) => a.name}
            placeholder="搜索客户名称（输入即搜）…"
            onCreateLabel="+ 新增客户"
            onCreate={() => setQuick("account")}
          />
        </Field>
        <Field label="联系人（选填）" full hint={recipient ? "仅列出当前客户名下的联系人" : "先选择接收客户"}>
          <SearchSelect
            endpoint="/contacts/options/"
            params={recipient ? { account: String(recipient) } : undefined}
            value={contact}
            selected={contactObj}
            onChange={(id, o) => (setContact(id), setContactObj(id === "" ? null : o || null))}
            rowLabel={(c) => `${c.name}${c.position ? ` · ${c.position}` : ""}`}
            placeholder="搜索联系人…"
            disabled={!recipient}
            onCreateLabel="+ 新增联系人"
            onCreate={() => setQuick("contact")}
          />
        </Field>
        <Field label="所属项目（选填，可无项目报价）" full hint="没有项目名称也可以报价，正式 PDF 的项目栏留空">
          <SearchSelect
            endpoint="/projects/options/"
            value={project}
            selected={projectObj}
            onChange={(id, o) => (setProject(id), setProjectObj(id === "" ? null : o || null))}
            rowLabel={(p) => `${p.code} · ${p.name}`}
            placeholder="搜索项目编号/名称…"
            onCreateLabel="+ 新增项目"
            onCreate={() => setQuick("project")}
          />
        </Field>
        <Field label="报价标题（选填）"><input className="input" value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      </div>
      {quick === "account" && <QuickAccountForm onSaved={(o) => (setRecipient(o.id), setRecipientObj(o), setContact(""), setContactObj(null))} onClose={() => setQuick(null)} />}
      {quick === "contact" && recipient ? <QuickContactForm account={recipient} accountName={recipientObj?.name} onSaved={(o) => (setContact(o.id), setContactObj(o))} onClose={() => setQuick(null)} /> : null}
      {quick === "project" && <QuickProjectForm onSaved={(o) => (setProject(o.id), setProjectObj(o))} onClose={() => setQuick(null)} />}
    </Modal>
  );
}

function PresetVersionsModal({ presetId, onClose, onChanged }: { presetId: number; onClose: () => void; onChanged: () => void }) {
  const { notify, fail } = useToast();
  const { can } = useAuth();
  const [detail, reload, loading, err] = useLoad(() => get<any>(`/quote-presets/${presetId}/`), [presetId]);
  const [busy, setBusy] = useState(false);

  const submitVer = async (ver: number) => {
    const note = prompt("请输入提交审核说明（选填）：") || "";
    setBusy(true);
    try {
      await post(`/quote-presets/${presetId}/versions/${ver}/submit/`, { change_note: note });
      notify(`V${ver} 已提交部门负责人审核`);
      reload();
      onChanged();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const cloneToDraft = async (ver: number) => {
    const note = prompt("请输入新草稿修改说明（选填）：") || "";
    setBusy(true);
    try {
      await post(`/quote-presets/${presetId}/versions/`, { copy_from_version: ver, change_note: note });
      notify(`已基于 V${ver} 生成新草稿版本`);
      reload();
      onChanged();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal wide title={detail ? `模板版本历史 · ${detail.name}` : "模板版本历史"} onClose={onClose} foot={<button className="btn" onClick={onClose}>关闭</button>}>
      {loading && !detail ? <Loading err={err} /> : detail && (
        <>
          <div className="notice" style={{ marginBottom: 12 }}>
            范围：<b>{detail.scope_label}</b> · 当前正式发布版本：<b>{detail.published_version ? `V${detail.published_version}` : detail.scope === "PERSONAL" ? `V${detail.current_version}（个人私有）` : "尚未发布"}</b>
          </div>
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>版本</th><th>状态</th><th>基于</th><th>创建/提交人</th><th>修改说明</th><th>审核意见</th><th /></tr></thead>
              <tbody>
                {(detail.versions || []).map((v: any) => (
                  <tr key={v.id}>
                    <td><b>V{v.version}</b></td>
                    <td><Chip s={v.status_label} cls={v.status === "APPROVED" || v.status === "LEGACY_PUBLISHED" || v.status === "PRIVATE" ? "" : v.status === "REJECTED" ? "red" : "amber"} /></td>
                    <td className="micro">{v.base_version ? `V${v.base_version}` : "—"}</td>
                    <td className="micro">{v.submitted_by_name || v.created_by_name}<br />{dt(v.submitted_at || v.created_at, true)}</td>
                    <td className="micro" style={{ whiteSpace: "normal", maxWidth: 200 }}>{v.change_note || "—"}</td>
                    <td className="micro" style={{ whiteSpace: "normal", maxWidth: 220 }}>{v.review_note ? `${v.reviewed_by_name}：${v.review_note}` : "—"}</td>
                    <td className="rowactions">
                      {detail.scope === "SHARED" && v.status === "DRAFT" && can("template.propose") && (
                        <button className="btn mini primary" disabled={busy} onClick={() => submitVer(v.version)}>提交审核</button>
                      )}
                      {detail.scope === "SHARED" && v.status === "REJECTED" && can("template.propose") && (
                        <button className="btn mini soft" disabled={busy} onClick={() => cloneToDraft(v.version)}>复制为新草稿</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Modal>
  );
}

export function PresetLibrary({
  ents,
  defaultEntityId,
  onApply,
  pickerMode = false,
  onPickHistory,
  onPickBlank,
}: {
  ents: any[];
  defaultEntityId?: number;
  onApply: (preset: any) => void;
  pickerMode?: boolean;
  onPickHistory?: () => void;
  onPickBlank?: () => void;
}) {
  const { notify, fail } = useToast();
  const { can, me } = useAuth();
  const [q, setQ] = useState("");
  const [scope, setScope] = useState("");
  const [status, setStatus] = useState("");
  const [sort, setSort] = useState("usage");
  const [entity, setEntity] = useState(defaultEntityId ? String(defaultEntityId) : "");
  useEffect(() => {
    if (defaultEntityId) setEntity(String(defaultEntityId));
  }, [defaultEntityId]);
  const [supplyType, setSupplyType] = useState("");
  const [active, setActive] = useState("1");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [usedFrom, setUsedFrom] = useState("");
  const [usedTo, setUsedTo] = useState("");
  const [viewId, setViewId] = useState<number | null>(null);
  const [supplyTypes] = useLoad(() => get<any[]>("/business-options/?kind=SUPPLY_TYPE"), []);
  const [list, reload, loading, err] = useLoad(
    () =>
      get<any[]>(
        "/quote-presets/" +
          qs({
            q,
            scope,
            status: pickerMode ? "" : status,
            sort,
            legal_entity: entity,
            supply_type: supplyType,
            active: pickerMode ? "1" : active,
            usable_only: pickerMode ? "1" : "",
            date_from: dateFrom,
            date_to: dateTo,
            used_from: usedFrom,
            used_to: usedTo,
          }),
      ),
    [q, scope, status, sort, entity, supplyType, active, pickerMode, dateFrom, dateTo, usedFrom, usedTo],
  );
  const clearFilters = () => {
    setQ("");
    setScope("");
    setStatus("");
    setSort("usage");
    setEntity("");
    setSupplyType("");
    setActive("1");
    setDateFrom("");
    setDateTo("");
    setUsedFrom("");
    setUsedTo("");
  };
  const toggleActive = async (p: any) => {
    try {
      await patch(`/quote-presets/${p.id}/`, { active: !p.active });
      notify(p.active ? "模板已停用" : "模板已启用");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  const removePreset = async (p: any) => {
    if (!confirm(`确定删除报价模板「${p.name}」？此操作不可撤销。`)) return;
    try {
      await del(`/quote-presets/${p.id}/`);
      notify("报价模板已删除");
      reload();
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <div className="toolbar" style={{ flexWrap: "wrap" }}>
        <input className="input" placeholder="搜索模板名称、产品名、型号、品牌…" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" value={scope} onChange={(e) => setScope(e.target.value)}>
          <option value="">全部范围（个人 + 团队）</option>
          <option value="PERSONAL">我的个人模板</option>
          <option value="SHARED">团队共享模板</option>
        </select>
        {!pickerMode && (
          <select className="select" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">全部审批状态</option>
            <option value="PUBLISHED">已正式发布</option>
            <option value="PENDING">待审核</option>
            <option value="REJECTED">已退回</option>
            <option value="DRAFT">草稿</option>
          </select>
        )}
        <select className="select" value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="usage">按使用次数排序</option>
          <option value="recent">按最近使用排序</option>
          <option value="created">按创建时间排序</option>
        </select>
        <select className="select" value={entity} onChange={(e) => setEntity(e.target.value)}><option value="">全部公司</option>{ents.map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>
        <select className="select" value={supplyType} onChange={(e) => setSupplyType(e.target.value)}><option value="">全部产品类型</option>{(supplyTypes || []).map((o: any) => <option key={o.id} value={o.name}>{o.name}</option>)}</select>
        {!pickerMode && <select className="select" value={active} onChange={(e) => setActive(e.target.value)}><option value="1">启用中</option><option value="0">已停用</option><option value="">全部</option></select>}
        <input className="input" style={{ width: 138 }} type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} title="模板创建日期起" />
        <input className="input" style={{ width: 138 }} type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} title="模板创建日期止" />
        <input className="input" style={{ width: 138 }} type="date" value={usedFrom} onChange={(e) => setUsedFrom(e.target.value)} title="最近使用日期起" />
        <input className="input" style={{ width: 138 }} type="date" value={usedTo} onChange={(e) => setUsedTo(e.target.value)} title="最近使用日期止" />
        <button className="btn mini" type="button" onClick={clearFilters}>清除筛选</button>
      </div>
      <div className="card">
        {loading && !list ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>模板名称</th><th>范围 / 类型</th><th>所属公司</th><th>产品/型号概览</th><th>可用版本</th><th className="right">使用次数</th><th>创建 / 最近使用</th><th /></tr></thead>
              <tbody>
                {(list || []).map((p) => {
                  const canToggle = p.scope === "PERSONAL" ? p.created_by === me?.id : can("template.publish");
                  const effVer = p.effective_version ?? p.published_version ?? p.current_version;
                  return (
                    <tr key={p.id}>
                      <td>
                        <b>{p.name}</b>
                        {!p.active && <span className="chip gray" style={{ marginLeft: 6 }}>已停用</span>}
                        {!pickerMode && p.latest_review_note && p.latest_status === "REJECTED" && <div className="micro" style={{ color: "#b4453f" }}>退回原因：{p.latest_review_note}</div>}
                      </td>
                      <td>
                        <Chip s={p.scope_label} cls={p.scope === "PERSONAL" ? "gray" : ""} />{" "}
                        <Chip s={p.kind_label} cls={p.kind === "FULL" ? "" : "gray"} />
                      </td>
                      <td>{p.legal_entity_name}</td>
                      <td className="micro" style={{ whiteSpace: "normal", maxWidth: 260 }}>
                        {p.kind === "TERMS_ONLY" ? "仅商务条款" : `${p.line_count} 行${p.supply_types?.length ? ` · ${p.supply_types.join("、")}` : ""}${p.brands?.length ? ` · ${p.brands.join("/")}` : ""}${p.models?.length ? `（${p.models.join(", ")}）` : ""}`}
                      </td>
                      <td className="micro">
                        {p.scope === "PERSONAL" ? (
                          <span>个人 V{effVer}</span>
                        ) : (
                          <>
                            <div>正式：{p.published_version ? `V${p.published_version}` : <span style={{ color: "#a96336" }}>未发布</span>}</div>
                            {!pickerMode && p.latest_version !== p.published_version && (
                              <div>最新：V{p.latest_version}（{p.latest_status_label}）</div>
                            )}
                          </>
                        )}
                      </td>
                      <td className="right num">{p.usage_count}</td>
                      <td className="micro">创建：{dt(p.created_at)}<br />使用：{p.last_used_at ? dt(p.last_used_at, true) : "—"}</td>
                      <td className="rowactions">
                        {p.usable && <button className="btn mini primary" onClick={() => onApply(p)}>{pickerMode ? "选择此模板 →" : "用此模板新建"}</button>}
                        {!pickerMode && <button className="btn mini" onClick={() => setViewId(p.id)}>版本</button>}
                        {!pickerMode && canToggle && <button className="btn mini" onClick={() => toggleActive(p)}>{p.active ? "停用" : "启用"}</button>}
                        {!pickerMode && (can("preset.delete") || (p.scope === "PERSONAL" && p.created_by === me?.id)) && (
                          <button className="btn mini warn" onClick={() => removePreset(p)}>删除</button>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {list && list.length === 0 && (
                  <tr>
                    <td colSpan={8} className="empty-cell">
                      <div>暂无符合条件的可用报价模板。{!pickerMode && "可在任意报价编辑页点击“另存为常用模板”创建。"}</div>
                      {pickerMode && (
                        <div className="actions" style={{ justifyContent: "center", marginTop: 10 }}>
                          {onPickHistory && <button className="btn mini" onClick={onPickHistory}>从历史冻结报价复制 →</button>}
                          {onPickBlank && <button className="btn mini primary" onClick={onPickBlank}>直接创建空白报价 →</button>}
                        </div>
                      )}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {!pickerMode && viewId !== null && <PresetVersionsModal presetId={viewId} onClose={() => setViewId(null)} onChanged={reload} />}
    </>
  );
}

function NewQuoteSourceModal({
  ents,
  projectId,
  onSelectPreset,
  onSelectHistory,
  onSelectBlank,
  onClose,
}: {
  ents: any[];
  projectId?: number;
  onSelectPreset: (preset: any) => void;
  onSelectHistory: () => void;
  onSelectBlank: () => void;
  onClose: () => void;
}) {
  return (
    <Modal
      wide
      title={`新建报价 · 选择创建来源${projectId ? `（关联项目 #${projectId}）` : ""}`}
      onClose={onClose}
      foot={
        <>
          <button className="btn" onClick={onClose}>取消（不创建空白报价）</button>
          <button className="btn" onClick={onSelectHistory}>从历史冻结报价复制 →</button>
          <button className="btn primary" onClick={onSelectBlank}>直接创建空白报价 →</button>
        </>
      }
    >
      <div className="notice" style={{ marginBottom: 12 }}>
        推荐优先从下方「常用模板」复用产品与条款；如需参考往期报价可点「从历史冻结报价复制」，如需从零录入可点「直接创建空白报价」。取消不会生成空报价或占用编号。
      </div>
      <PresetLibrary
        ents={ents}
        pickerMode
        onApply={onSelectPreset}
        onPickHistory={onSelectHistory}
        onPickBlank={onSelectBlank}
      />
    </Modal>
  );
}

function PriceHistory({ ents, lockedEntityId }: { ents: any[]; lockedEntityId?: number }) {
  const [f, setF] = useState({ model: "", legal_entity: lockedEntityId ? String(lockedEntityId) : "", date_from: "", date_to: "", recipient_name: "" });
  useEffect(() => {
    if (lockedEntityId) setF((prev) => ({ ...prev, legal_entity: String(lockedEntityId) }));
  }, [lockedEntityId]);
  const [accs] = useLoad(() => get<any>("/accounts/" + qs({ q: f.recipient_name })), [f.recipient_name]);
  const accList = Array.isArray(accs) ? accs : accs?.results || [];
  const [recipient, setRecipient] = useState("");
  const [rows, , loading, err] = useLoad(() => get<any[]>("/quote-lines/history/" + qs({ model: f.model, legal_entity: lockedEntityId ? String(lockedEntityId) : f.legal_entity, recipient, date_from: f.date_from, date_to: f.date_to })),
    [f.model, f.legal_entity, lockedEntityId, recipient, f.date_from, f.date_to]);
  return (
    <>
      <div className="toolbar">
        <input className="input" placeholder="产品型号或名称" value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })} />
        <input className="input" style={{ width: 140 }} placeholder="客户名称筛选" value={f.recipient_name} onChange={(e) => setF({ ...f, recipient_name: e.target.value })} />
        <select className="select" value={recipient} onChange={(e) => setRecipient(e.target.value)}><option value="">全部客户</option>{accList.map((a: any) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
        {!lockedEntityId && <select className="select" value={f.legal_entity} onChange={(e) => setF({ ...f, legal_entity: e.target.value })}><option value="">全部出具公司</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>}
        <input className="input" style={{ width: 150 }} type="date" value={f.date_from} onChange={(e) => setF({ ...f, date_from: e.target.value })} title="报价日期起" />
        <input className="input" style={{ width: 150 }} type="date" value={f.date_to} onChange={(e) => setF({ ...f, date_to: e.target.value })} title="报价日期止" />
      </div>
      <div className="card">
        {loading && !rows ? <Loading err={err} /> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>报价日期</th><th>报价</th><th>客户</th><th>出具公司</th><th>型号 / 名称</th><th className="right">数量</th><th className="right">单价</th><th>口径</th><th className="right">折扣</th><th className="right">行含税</th><th>报价状态</th></tr></thead>
              <tbody>
                {(rows || []).map((r, i) => (
                  <tr key={i}>
                    <td>{dt(r.quote_date)}</td><td><Link className="link" to={`/quotes/${r.quote_id}`}>{r.code}</Link></td><td>{r.recipient_name}</td><td>{r.legal_entity_name}</td>
                    <td><b>{r.model}</b><div className="micro">{r.name}</div></td><td className="right num">{Number(r.qty)}{Number(r.multiplier) !== 1 ? `×${Number(r.multiplier)}` : ""} {r.unit}</td>
                    <td className="right num">{money(r.unit_price)}</td><td className="micro">{r.price_basis === "GROSS" ? "含税" : "未税"}</td><td className="right">{Number(r.discount_rate) ? `${Number(r.discount_rate) * 100}%` : "—"}</td>
                    <td className="right num">{money(r.line_gross)}</td><td><Chip s={r.quote_status} /></td>
                  </tr>
                ))}
                {rows && rows.length === 0 && <tr><td colSpan={11} className="empty-cell">没有符合条件的已生成报价行（不含草稿与试用报价）</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}

const ENTITY_DISPLAY: Record<string, { title: string; label: string }> = {
  A: { title: "博恩特 · 报价中心", label: "博恩特" },
  B: { title: "孚尔德 · 报价中心", label: "孚尔德" },
  C: { title: "科莱德 · 报价中心", label: "科莱德" },
};

/** 历史报价直观预览弹窗：一键直接查看最终 PDF（含各版本切换 + 线下归档 PDF 切换），不必先进入编辑表单。 */
function QuoteQuickViewModal({ quote, onClose }: { quote: any; onClose: () => void }) {
  const nav = useNavigate();
  const revs: any[] = quote.revisions || [];
  const defaultRev = revs[revs.length - 1];
  const [revId, setRevId] = useState<number | null>(defaultRev?.id ?? null);
  const curRev = revs.find((r) => r.id === revId) || defaultRev;
  const [atts] = useLoad(
    () => get<any[]>(`/attachments/?owner_type=quote&owner_id=${quote.id}`),
    [quote.id],
  );
  const offlinePdfs = (atts || []).filter((a) => String(a.filename || "").toLowerCase().endsWith(".pdf"));
  const [activeSrc, setActiveSrc] = useState<"system" | number>("system");
  const isGenerated = curRev?.status === "GENERATED";
  const pdfSrc =
    activeSrc === "system"
      ? curRev
        ? isGenerated
          ? `/api/quote-revisions/${curRev.id}/pdf/?inline=1`
          : `/api/quote-revisions/${curRev.id}/preview/?t=${curRev.id}`
        : ""
      : `/api/attachments/${activeSrc}/download/?inline=1`;

  return (
    <Modal
      wide
      title={`报价单直观预览 · ${quote.code}（${quote.legal_entity_name}）`}
      onClose={onClose}
      foot={
        <>
          {curRev && (
            <>
              <a className="btn" href={isGenerated ? `/api/quote-revisions/${curRev.id}/pdf/` : `/api/quote-revisions/${curRev.id}/preview/`}>下载 PDF</a>
              <a className="btn" href={`/api/quote-revisions/${curRev.id}/xlsx/`}>下载 Excel</a>
            </>
          )}
          <button className="btn primary" onClick={() => { onClose(); nav(`/quotes/${quote.id}`); }}>进入报价编辑页 →</button>
          <button className="btn" onClick={onClose}>关闭</button>
        </>
      }
    >
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 10 }}>
        <div className="micro">
          接收客户：<b>{quote.recipient_name}</b>
          {quote.project_name && <> ｜ 项目：<b>{quote.project_name}</b></>}
          {" ｜ "}最新含税总计：<b className="num" style={{ color: "#0b7d74" }}>{money(curRev?.total_gross ?? quote.latest?.total_gross)}</b>
        </div>
        <div className="rowactions">
          {revs.map((r) => (
            <button
              key={r.id}
              type="button"
              className={"btn mini " + (activeSrc === "system" && curRev?.id === r.id ? "primary" : "")}
              onClick={() => { setRevId(r.id); setActiveSrc("system"); }}
            >
              V{r.version} {r.status === "GENERATED" ? (r.is_trial ? "试用" : "正式") : "草稿"}
            </button>
          ))}
          {offlinePdfs.map((a) => (
            <button
              key={a.id}
              type="button"
              className={"btn mini " + (activeSrc === a.id ? "primary" : "soft")}
              onClick={() => setActiveSrc(a.id)}
              title={`查看线下归档 PDF：${a.filename}`}
            >
              线下归档：{a.filename.length > 18 ? a.filename.slice(0, 18) + "…" : a.filename}
            </button>
          ))}
        </div>
      </div>
      {pdfSrc ? (
        <iframe className="pdfframe" src={pdfSrc} title={`报价单 ${quote.code}`} />
      ) : (
        <div className="empty">暂无可预览的报价版本</div>
      )}
    </Modal>
  );
}

export default function Quotes({ entityKey }: { entityKey?: "A" | "B" | "C" }) {
  const { can } = useAuth();
  const { notify, fail } = useToast();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const [presetProject, setPresetProject] = useState<number | undefined>(() => Number(sp.get("project")) || undefined);
  const [modal, setModal] = useState<null | { kind: "choose" } | { kind: "blank" } | { kind: "history"; rev?: any } | { kind: "preset"; preset: any }>(null);
  useEffect(() => {
    if (sp.get("new") === "1") {
      const params = new URLSearchParams();
      if (sp.get("project")) params.set("project", sp.get("project")!);
      if (sp.get("source")) params.set("source", sp.get("source")!);
      if (sp.get("preset")) params.set("preset", sp.get("preset")!);
      const qstr = params.toString();
      nav(`/quotes/new/template${qstr ? `?${qstr}` : ""}`, { replace: true });
    }
  }, [sp, setSp, nav]);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [entity, setEntity] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [unlinked, setUnlinked] = useState(false);
  const [ents] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const lockedEnt = entityKey ? (ents || []).find((e) => e.template_key === entityKey) : null;
  const effectiveEntity = entityKey ? (lockedEnt ? String(lockedEnt.id) : "__PENDING__") : entity;
  const [list, reloadList, loading, err] = useLoad(
    () =>
      effectiveEntity === "__PENDING__"
        ? Promise.resolve([])
        : get<any[]>("/quotations/" + qs({ q, status, legal_entity: effectiveEntity, date_from: from, date_to: to, unlinked: unlinked ? "1" : "" })),
    [q, status, effectiveEntity, from, to, unlinked],
  );
  const [view, setView] = useState<"list" | "presets" | "history">("list");
  const [quickViewQuote, setQuickViewQuote] = useState<any>(null);

  const removeQuote = async (x: any) => {
    if (!confirm(`确定删除报价「${x.code}」（${x.recipient_name}）？此操作不可撤销。`)) return;
    try {
      await del(`/quotations/${x.id}/`);
      notify(`已删除报价 ${x.code}`);
      reloadList();
    } catch (e) {
      if (e instanceof ApiError && e.code === "protected_forceable") {
        if (confirm(`${e.message}\n\n确认强制解除关联并删除该报价吗？`)) {
          try {
            await del(`/quotations/${x.id}/?force=1`);
            notify(`已强制删除报价 ${x.code}`);
            reloadList();
          } catch (e2) {
            fail(e2);
          }
        }
        return;
      }
      fail(e);
    }
  };

  const headTitle = entityKey ? (ENTITY_DISPLAY[entityKey]?.title || "报价中心") : "报价中心（全部公司）";
  const headSub = lockedEnt
    ? `${lockedEnt.name}（模板 ${lockedEnt.template_key}）· 独立报价列表、常用模板与历史价格，互不串单`
    : "按公司分设独立报价空间 · 支持模板、历史报价复用与冻结版本";

  return (
    <>
      <PageHead k={entityKey ? `QUOTATION · ${entityKey}` : "QUOTATION CENTER"} title={headTitle} sub={headSub}>
        {can("product.write") && <Link className="btn" to="/products">产品库</Link>}
        {can("account.read") && <Link className="btn" to="/customers">客户库</Link>}
        {lockedEnt ? (
          <>
            <button className="btn" onClick={() => setModal({ kind: "history" })}>历史复制</button>
            <button className="btn primary" onClick={() => setModal({ kind: "blank" })}>+ 新建{ENTITY_DISPLAY[entityKey!]?.label || ""}报价</button>
          </>
        ) : (
          <>
            <button className="btn primary" onClick={() => nav("/quotes/new/template")}>+ 新建报价</button>
            <button className="btn" onClick={() => nav("/quotes/new/template?source=blank")}>+ 空白报价</button>
            <button className="btn" onClick={() => nav("/quotes/new/template?source=history")}>历史报价复用</button>
          </>
        )}
      </PageHead>
      <div className="tabbar" style={{ marginBottom: 10 }}>
        <button className={view === "list" ? "active" : ""} onClick={() => setView("list")}>报价单</button>
        <button className={view === "presets" ? "active" : ""} onClick={() => setView("presets")}>常用模板库</button>
        <button className={view === "history" ? "active" : ""} onClick={() => setView("history")}>历史价格查询</button>
      </div>
      {view === "presets" ? (
        <PresetLibrary ents={ents || []} defaultEntityId={lockedEnt?.id} onApply={(p) => setModal({ kind: "preset", preset: p })} />
      ) : view === "history" ? (
        <PriceHistory ents={ents || []} lockedEntityId={lockedEnt?.id} />
      ) : (
        <>
          <div className="toolbar">
            <input className="input" placeholder="搜索编号、项目、接收客户、产品型号" value={q} onChange={(e) => setQ(e.target.value)} />
            {!entityKey && <select className="select" value={entity} onChange={(e) => setEntity(e.target.value)}><option value="">全部出具公司</option>{(ents || []).map((e) => <option key={e.id} value={e.id}>{e.short_name}</option>)}</select>}
            <select className="select" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部状态</option>{Object.entries(QUOTE_STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
            <input className="input" style={{ width: 150 }} type="date" value={from} onChange={(e) => setFrom(e.target.value)} title="创建日期起" />
            <input className="input" style={{ width: 150 }} type="date" value={to} onChange={(e) => setTo(e.target.value)} title="创建日期止" />
            <label className="chk"><input type="checkbox" checked={unlinked} onChange={(e) => setUnlinked(e.target.checked)} />仅看未关联项目</label>
          </div>
          <div className="card">
            {loading && !list ? <Loading err={err} /> : (
              <div className="tablewrap">
                <table className="data">
                  <thead><tr><th>报价编号</th><th>项目</th><th>接收客户</th><th>出具公司</th><th>版本</th><th className="right">最新含税合计</th><th>状态</th><th>报价人</th><th>创建</th><th /></tr></thead>
                  <tbody>
                    {(list || []).map((x) => (
                      <tr key={x.id}>
                        <td><Link className="link" to={`/quotes/${x.id}`}>{x.code}</Link>{x.title && <div className="micro">{x.title}</div>}</td>
                        <td>{x.project ? <Link to={`/projects/${x.project}`}>{x.project_name}</Link> : <span className="chip gray" title="独立报价，未关联项目">未关联项目</span>}{x.project && <div className="micro">{x.project_code}</div>}</td>
                        <td>{x.recipient_name}</td><td>{x.legal_entity_name}</td>
                        <td>{x.revisions.map((r: any) => <span key={r.id} className={"chip " + (r.status === "GENERATED" ? (r.is_trial ? "amber" : "") : "gray")} style={{ marginRight: 3 }} title={r.is_trial ? "试用报价（模板未签收）" : ""}>V{r.version}{r.is_trial ? "试" : ""}</span>)}</td>
                        <td className="right num">{money(x.latest?.total_gross)}</td>
                        <td><Chip s={x.status_label} /></td><td>{x.owner_name}</td><td className="micro">{dt(x.created_at)}</td>
                        <td className="rowactions">
                          <button className="btn mini primary" onClick={() => setQuickViewQuote(x)}>查看报价单</button>
                          <Link className="btn mini" to={`/quotes/${x.id}`}>编辑</Link>
                          {can("quote.delete") && <button className="btn mini warn" onClick={() => removeQuote(x)}>删除</button>}
                        </td>
                      </tr>
                    ))}
                    {list && list.length === 0 && <tr><td colSpan={10} className="empty-cell">暂无报价</td></tr>}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
      {modal?.kind === "choose" && (
        <NewQuoteSourceModal
          ents={ents || []}
          projectId={presetProject}
          onSelectPreset={(p) => setModal({ kind: "preset", preset: p })}
          onSelectHistory={() => setModal({ kind: "history" })}
          onSelectBlank={() => setModal({ kind: "blank" })}
          onClose={() => (setModal(null), setPresetProject(undefined))}
        />
      )}
      {modal?.kind === "blank" && <NewQuote projectId={presetProject} lockedEntityId={lockedEnt?.id} onClose={() => (setModal(null), setPresetProject(undefined))} />}
      {modal?.kind === "preset" && <NewQuote projectId={presetProject} lockedEntityId={lockedEnt?.id} preset={modal.preset} onClose={() => (setModal(null), setPresetProject(undefined))} />}
      {modal?.kind === "history" && <NewQuote projectId={presetProject} lockedEntityId={lockedEnt?.id} sourceRevision={modal.rev || null} onClose={() => (setModal(null), setPresetProject(undefined))} />}
      {quickViewQuote && <QuoteQuickViewModal quote={quickViewQuote} onClose={() => setQuickViewQuote(null)} />}
    </>
  );
}
