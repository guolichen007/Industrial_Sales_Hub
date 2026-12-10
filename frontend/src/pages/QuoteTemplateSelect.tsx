import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { get, money, post, qs } from "../api";
import { Chip, Field, Loading, PageHead, useLoad, useToast } from "../ui";
import SearchSelect from "../SearchSelect";
import { QuickAccountForm, QuickContactForm, QuickProjectForm, newRequestId } from "../QuickForms";
import { PresetLibrary } from "./Quotes";

const TEMPLATE_META: Record<string, { badge: string; title: string; features: string[]; accent: string }> = {
  A: {
    badge: "模板 A · 双语规格表",
    title: "博恩特 Bolenteck 版式",
    features: ["中英双语 QUOTATION 抬头", "八列规格表 · 蓝色隔行", "铜价参考 · 英文三段 Terms", "仅显示总价（无大写/无税拆）"],
    accent: "#2f6db5",
  },
  B: {
    badge: "模板 B · 蓝色商务函",
    title: "孚尔德 Field 版式",
    features: ["左侧 Logo · 右侧中英蓝色抬头", "产品主行 + 独立参数子行", "合计 + 人民币大写", "七条 Field 商务说明与「此致」落款"],
    accent: "#3f6fd8",
  },
  C: {
    badge: "模板 C · 工程润滑表",
    title: "科莱德 Kelad 版式",
    features: ["左英右中双语抬头 · 蓝色横线", "独立「润滑部位」列 · 同名连续合并", "点数备注 · 合计 + N台主机总计", "七条 Kelad 说明与公司日期落款"],
    accent: "#1e6fd0",
  },
};

/** 脱敏版式 SVG 缩略图：直观展示 A/B/C 三套公司版式结构差异，不含任何真实客户或价格数据。 */
function TemplateThumbnail({ templateKey, accent }: { templateKey: string; accent: string }) {
  if (templateKey === "A") {
    return (
      <svg viewBox="0 0 220 132" style={{ width: "100%", height: 120, background: "#fff", border: "1px solid #d9e2ec", borderRadius: 6 }} aria-label="模板 A 版式缩略图">
        <rect x="10" y="10" width="96" height="8" rx="2" fill={accent} />
        <rect x="172" y="8" width="38" height="14" rx="2" fill="#e8f1fb" stroke={accent} strokeWidth="1" />
        <text x="110" y="31" textAnchor="middle" fontSize="8" fontWeight="700" fill="#1b1f24">报价单 / QUOTATION</text>
        <line x1="10" y1="36" x2="210" y2="36" stroke={accent} strokeWidth="1.2" />
        <rect x="10" y="38" width="200" height="7" fill="#f1f5f9" />
        <rect x="10" y="45" width="200" height="7" fill="#fff" />
        <rect x="10" y="52" width="200" height="7" fill="#f1f5f9" />
        <line x1="10" y1="60" x2="210" y2="60" stroke={accent} strokeWidth="1.2" />
        <rect x="10" y="65" width="200" height="9" fill="#e8f1fb" stroke="#9aa3ad" strokeWidth="0.5" />
        <rect x="10" y="74" width="200" height="8" fill="#dfe9f5" stroke="#9aa3ad" strokeWidth="0.5" />
        <rect x="10" y="82" width="200" height="8" fill="#fff" stroke="#9aa3ad" strokeWidth="0.5" />
        <rect x="155" y="92" width="55" height="7" fill="#f8fafc" stroke="#9aa3ad" strokeWidth="0.5" />
        <text x="12" y="108" fontSize="6" fontWeight="700" fill="#334155">Terms: 1.General / 2.Exchange / 3.Metal Price</text>
        <rect x="12" y="113" width="160" height="4" rx="1" fill="#cbd5e1" />
        <rect x="12" y="120" width="120" height="4" rx="1" fill="#cbd5e1" />
      </svg>
    );
  }
  if (templateKey === "B") {
    return (
      <svg viewBox="0 0 220 132" style={{ width: "100%", height: 120, background: "#fff", border: "1px solid #d9e2ec", borderRadius: 6 }} aria-label="模板 B 版式缩略图">
        <rect x="10" y="8" width="44" height="16" rx="2" fill="#e8f1fb" stroke={accent} strokeWidth="1" />
        <rect x="112" y="9" width="98" height="7" rx="2" fill={accent} />
        <rect x="128" y="19" width="82" height="4" rx="1" fill={accent} opacity="0.7" />
        <line x1="10" y1="28" x2="210" y2="28" stroke={accent} strokeWidth="1.5" />
        <rect x="10" y="33" width="88" height="18" rx="2" fill="#f8fafc" />
        <rect x="112" y="33" width="98" height="18" rx="2" fill="#f8fafc" />
        <line x1="10" y1="56" x2="210" y2="56" stroke="#1b1f24" strokeWidth="1.2" />
        <rect x="10" y="57" width="200" height="8" fill="#f3f5f7" />
        <line x1="10" y1="65" x2="210" y2="65" stroke="#1b1f24" strokeWidth="1.2" />
        <rect x="10" y="67" width="200" height="7" fill="#fff" />
        <rect x="38" y="75" width="90" height="5" rx="1" fill="#cbd5e1" />
        <line x1="10" y1="83" x2="210" y2="83" stroke="#9aa3ad" strokeWidth="0.6" />
        <text x="150" y="92" fontSize="6.5" fontWeight="700" fill="#1b1f24">合计 · 人民币大写</text>
        <text x="12" y="105" fontSize="6" fill="#475569">注：1~7 Field 商务条款</text>
        <text x="12" y="118" fontSize="6" fill="#475569">此致</text>
        <rect x="28" y="122" width="76" height="4" rx="1" fill="#94a3b8" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 220 132" style={{ width: "100%", height: 120, background: "#fff", border: "1px solid #d9e2ec", borderRadius: 6 }} aria-label="模板 C 版式缩略图">
      <rect x="10" y="7" width="24" height="16" rx="3" fill="#e8f1fb" stroke={accent} strokeWidth="1" />
      <rect x="10" y="25" width="96" height="4" rx="1" fill="#334155" />
      <rect x="10" y="31" width="78" height="3.5" rx="1" fill={accent} />
      <rect x="130" y="12" width="80" height="5" rx="1" fill="#1b1f24" />
      <rect x="130" y="20" width="70" height="3.5" rx="1" fill="#64748b" />
      <rect x="130" y="27" width="60" height="3.5" rx="1" fill={accent} />
      <line x1="10" y1="38" x2="210" y2="38" stroke={accent} strokeWidth="1.6" />
      <text x="110" y="48" textAnchor="middle" fontSize="8" fontWeight="700" fill="#1b1f24">报 价 单</text>
      <rect x="10" y="53" width="200" height="8" fill="#e8f1fb" stroke="#1b1f24" strokeWidth="0.5" />
      <rect x="10" y="61" width="44" height="16" fill="#fff" stroke="#9aa3ad" strokeWidth="0.5" />
      <rect x="54" y="61" width="156" height="8" fill="#fff" stroke="#9aa3ad" strokeWidth="0.5" />
      <rect x="54" y="69" width="156" height="8" fill="#fff" stroke="#9aa3ad" strokeWidth="0.5" />
      <text x="132" y="88" fontSize="6.5" fontWeight="700" fill="#1b1f24">合计 / N台主机总计</text>
      <text x="12" y="99" fontSize="6" fill="#475569">人民币金额(大写) · 注：1~7 Kelad 条款</text>
      <rect x="136" y="114" width="72" height="4" rx="1" fill="#64748b" />
      <rect x="136" y="121" width="42" height="3.5" rx="1" fill="#94a3b8" />
    </svg>
  );
}

function EntityLogoBox({ entity }: { entity: any }) {
  const [broken, setBroken] = useState(false);
  const meta = TEMPLATE_META[entity.template_key] || TEMPLATE_META.A;
  if (entity.has_logo && !broken) {
    return (
      <img
        src={`/api/legal-entities/${entity.id}/logo/image/`}
        alt={entity.short_name}
        onError={() => setBroken(true)}
        style={{ maxHeight: 36, maxWidth: 120, objectFit: "contain", display: "block" }}
      />
    );
  }
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        height: 32,
        padding: "0 10px",
        borderRadius: 6,
        background: "#f1f5f9",
        color: meta.accent,
        fontWeight: 700,
        fontSize: 13,
      }}
    >
      {entity.short_name}
    </span>
  );
}

export default function QuoteTemplateSelect() {
  const nav = useNavigate();
  const [sp] = useSearchParams();
  const { fail } = useToast();

  const initialProjectId = Number(sp.get("project")) || undefined;
  const initialSource = sp.get("source") === "blank" ? "blank" : sp.get("source") === "history" ? "history" : "preset";
  const initialPresetId = Number(sp.get("preset")) || undefined;

  const [ents, , loadingEnts, errEnts] = useLoad(() => get<any[]>("/legal-entities/"), []);
  const activeEnts = (ents || []).filter((e) => e.active);

  // 第一步：必须由用户显式点击选择公司版式模板，绝不自动选择第一家公司
  const [selectedEntity, setSelectedEntity] = useState<any>(null);
  const [sourceTab, setSourceTab] = useState<"preset" | "history" | "blank">(initialSource);
  const [pickedPreset, setPickedPreset] = useState<any>(null);
  const [pickedRev, setPickedRev] = useState<any>(null);

  // 交易主体状态（更换公司模板时完整保留，不静默丢失已填内容）
  const [recipient, setRecipient] = useState<number | "">("");
  const [recipientObj, setRecipientObj] = useState<any>(null);
  const [contact, setContact] = useState<number | "">("");
  const [contactObj, setContactObj] = useState<any>(null);
  const [project, setProject] = useState<number | "">(initialProjectId || "");
  const [projectObj, setProjectObj] = useState<any>(null);
  const [partyHint, setPartyHint] = useState<string>("");
  const [title, setTitle] = useState("");
  const [copyPrices, setCopyPrices] = useState<boolean>(true);
  const [quick, setQuick] = useState<null | "account" | "contact" | "project">(null);
  const [busy, setBusy] = useState(false);

  const ridRef = useRef("");
  const ridSigRef = useRef("");

  // 若 URL 指定了 preset 参数，预加载该模板（仍需明确进入第二步）
  useEffect(() => {
    if (!initialPresetId || !ents?.length) return;
    get<any>(`/quote-presets/${initialPresetId}/`)
      .then((p) => {
        if (p?.usable) {
          setPickedPreset(p);
          setSourceTab("preset");
          const matched = ents.find((e) => e.id === p.legal_entity && e.active);
          if (matched) setSelectedEntity(matched);
        }
      })
      .catch(() => null);
  }, [initialPresetId, ents]);

  // 项目上下文自动带入唯一明确客户与唯一联系人
  useEffect(() => {
    if (!project) {
      setPartyHint("");
      return;
    }
    let cancelled = false;
    get(`/projects/${project}/`)
      .then((p: any) => {
        if (cancelled) return;
        setProjectObj(p);
        if (!recipient && Array.isArray(p?.parties)) {
          const clients = p.parties.filter((x: any) => x.party_role === "客户");
          const primaryClients = clients.filter((x: any) => x.is_primary);
          const picked = clients.length === 1 ? clients[0] : primaryClients.length === 1 ? primaryClients[0] : null;
          if (picked?.account) {
            setRecipient(picked.account);
            setRecipientObj({ id: picked.account, name: picked.account_name });
            setPartyHint(`已根据项目唯一客户建议「${picked.account_name}」，可手动修改`);
            get<any>("/contacts/options/" + qs({ account: String(picked.account) }))
              .then((res) => {
                if (cancelled) return;
                const rows = Array.isArray(res) ? res : res?.results || [];
                if (rows.length === 1) {
                  setContact(rows[0].id);
                  setContactObj(rows[0]);
                }
              })
              .catch(() => null);
          } else if (clients.length > 1) {
            setPartyHint("该项目关联了多个客户，请手动确认本次报价的接收客户");
          } else {
            setPartyHint("");
          }
        }
      })
      .catch(() => null);
    return () => {
      cancelled = true;
    };
  }, [project]);

  const originEntityId = sourceTab === "preset" ? pickedPreset?.legal_entity : sourceTab === "history" ? pickedRev?.legal_entity : null;
  const isCrossEntity = Boolean(originEntityId && selectedEntity?.id && Number(originEntityId) !== Number(selectedEntity.id));
  useEffect(() => {
    if (isCrossEntity) setCopyPrices(false);
    else setCopyPrices(true);
  }, [isCrossEntity]);

  const presetEffectiveVer = pickedPreset ? pickedPreset.effective_version ?? pickedPreset.published_version ?? pickedPreset.current_version : null;

  // 幂等 request_id：同请求内容网络超时重试时严格复用原 ID
  const reqSig = JSON.stringify({
    sourceTab,
    presetId: sourceTab === "preset" ? pickedPreset?.id ?? null : null,
    version: sourceTab === "preset" ? presetEffectiveVer : null,
    revId: sourceTab === "history" ? pickedRev?.id ?? null : null,
    entity: selectedEntity?.id ?? null,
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

  const pickRecipient = (id: number | "", o?: any) => {
    setRecipient(id);
    setRecipientObj(id === "" ? null : o || null);
    if (contact !== "" && contactObj?.account !== id) {
      setContact("");
      setContactObj(null);
    }
  };

  const canCreate =
    !busy &&
    Boolean(selectedEntity?.id) &&
    Boolean(recipient) &&
    (sourceTab === "blank" || (sourceTab === "preset" && Boolean(pickedPreset?.id)) || (sourceTab === "history" && Boolean(pickedRev?.id)));

  const handleCreate = async () => {
    if (!canCreate) return;
    setBusy(true);
    try {
      let q: any;
      if (sourceTab === "preset" && pickedPreset) {
        q = await post(`/quote-presets/${pickedPreset.id}/apply/`, {
          legal_entity: selectedEntity.id,
          recipient,
          recipient_contact: contact || null,
          project: project || null,
          title,
          copy_prices: copyPrices,
          version: presetEffectiveVer,
          request_id: ridRef.current,
        });
      } else if (sourceTab === "history" && pickedRev) {
        q = await post("/quotations/copy-from-revision/", {
          source_revision_id: pickedRev.id,
          legal_entity: selectedEntity.id,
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
          legal_entity: selectedEntity.id,
          recipient,
          recipient_contact: contact || null,
          title,
          request_id: ridRef.current,
        });
      }
      nav(`/quotes/${q.id}`);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const cancelTarget = initialProjectId ? `/projects/${initialProjectId}` : "/quotes";

  return (
    <>
      <PageHead
        k="NEW QUOTATION · TEMPLATE FIRST"
        title={selectedEntity ? `新建报价 · ${selectedEntity.short_name}` : "新建报价 · 第一步：选择公司报价模板"}
        sub={
          selectedEntity
            ? "已选定公司版式模板，请选择业务内容来源并确认接收客户与项目（取消不会生成报价或占用编号）"
            : "公司版式模板决定 PDF/Excel 抬头、列结构、条款与落款；请先明确选择出具公司模板"
        }
      >
        <Link className="btn" to={cancelTarget}>← 返回</Link>
      </PageHead>

      <div className="steps" style={{ marginBottom: 16 }}>
        <span className={"step " + (!selectedEntity ? "current" : "")}>① 选择公司版式模板 {selectedEntity ? "✓" : ""}</span>
        <span className={"step " + (selectedEntity ? "current" : "")}>② 内容来源与接收客户</span>
        <span className="step">③ 产品明细与条款</span>
        <span className="step">④ 预览与冻结</span>
      </div>

      {!selectedEntity ? (
        loadingEnts && !ents ? (
          <Loading err={errEnts} />
        ) : (
          <>
            {projectObj && (
              <div className="notice" style={{ marginBottom: 14 }}>
                当前关联项目：<b>{projectObj.code} · {projectObj.name}</b>（选定公司模板后将自动保留此项目上下文）
              </div>
            )}
            <div className="grid cols3" style={{ gap: 16 }}>
              {activeEnts.map((e) => {
                const meta = TEMPLATE_META[e.template_key] || TEMPLATE_META.A;
                const signed = Boolean(e.signoff || e.template_ready);
                return (
                  <div
                    key={e.id}
                    className="card cardpad"
                    data-template-card={e.template_key}
                    style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: 12, borderTop: `3px solid ${meta.accent}` }}
                  >
                    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                        <EntityLogoBox entity={e} />
                        <Chip s={signed ? "已签收" : "待签收"} cls={signed ? "" : "amber"} />
                      </div>
                      <div>
                        <div style={{ fontWeight: 700, fontSize: 15, color: "#10263b" }}>{e.name}</div>
                        <div className="micro" style={{ marginTop: 2 }}>
                          {meta.badge} · 版本 {e.template_version || "最新"}
                        </div>
                      </div>
                      <TemplateThumbnail templateKey={e.template_key} accent={meta.accent} />
                      <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12.5, color: "#334155", lineHeight: 1.7 }}>
                        {meta.features.map((ft) => (
                          <li key={ft}>{ft}</li>
                        ))}
                      </ul>
                    </div>
                    <button
                      className="btn primary"
                      style={{ width: "100%" }}
                      onClick={() => setSelectedEntity(e)}
                    >
                      使用此模板（{e.short_name}）→
                    </button>
                  </div>
                );
              })}
            </div>
          </>
        )
      ) : (
        <div className="grid" style={{ gap: 16 }}>
          {/* 已选公司版式模板条幅 */}
          <div className="card cardpad" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 12, borderLeft: `4px solid ${(TEMPLATE_META[selectedEntity.template_key] || TEMPLATE_META.A).accent}` }}>
            <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
              <EntityLogoBox entity={selectedEntity} />
              <div>
                <div style={{ fontWeight: 700, fontSize: 15 }}>
                  已选公司版式模板：{selectedEntity.name}
                </div>
                <div className="micro">
                  {(TEMPLATE_META[selectedEntity.template_key] || TEMPLATE_META.A).badge} · 版本 {selectedEntity.template_version || "最新"} ·{" "}
                  {selectedEntity.signoff || selectedEntity.template_ready ? "已签收（可生成正式 PDF）" : "待签收（仅可生成试用 PDF）"}
                </div>
              </div>
            </div>
            <button
              className="btn"
              onClick={() => setSelectedEntity(null)}
              title="切换公司版式模板，已填写的客户、联系人、项目与标题将保留"
            >
              更换公司模板
            </button>
          </div>

          {/* 业务内容来源选择 */}
          <div className="card cardpad">
            <div className="sectionhead" style={{ marginBottom: 10 }}>
              <h2>业务内容来源（与上方公司版式独立）</h2>
              <div className="tabbar">
                <button className={sourceTab === "preset" ? "active" : ""} onClick={() => setSourceTab("preset")}>常用业务模板</button>
                <button className={sourceTab === "history" ? "active" : ""} onClick={() => setSourceTab("history")}>历史冻结报价复制</button>
                <button className={sourceTab === "blank" ? "active" : ""} onClick={() => setSourceTab("blank")}>空白报价</button>
              </div>
            </div>

            {sourceTab === "preset" && (
              <>
                {pickedPreset ? (
                  <div className="notice" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                    <div>
                      已选常用业务模板：<b>{pickedPreset.name}</b>（{pickedPreset.scope === "SHARED" ? "正式 " : "个人 "}V{presetEffectiveVer} · {pickedPreset.legal_entity_name}）
                      {isCrossEntity && (
                        <div className="micro" style={{ color: "#9a3412", marginTop: 2 }}>
                          跨公司应用：商务条款与默认值将自动使用目标公司「{selectedEntity.short_name}」，单价默认不继承。
                        </div>
                      )}
                    </div>
                    <button className="btn mini" onClick={() => setPickedPreset(null)}>重新选择业务模板</button>
                  </div>
                ) : (
                  <PresetLibrary
                    ents={ents || []}
                    defaultEntityId={selectedEntity.id}
                    pickerMode
                    onApply={(p) => setPickedPreset(p)}
                    onPickHistory={() => setSourceTab("history")}
                    onPickBlank={() => setSourceTab("blank")}
                  />
                )}
              </>
            )}

            {sourceTab === "history" && (
              <Field label="来源历史报价（仅已冻结正式版本）*" full hint="支持搜索历史报价编号、客户名或项目名">
                <SearchSelect
                  endpoint="/quotations/options/"
                  value={pickedRev?.id || ""}
                  selected={pickedRev}
                  onChange={(id, o) => setPickedRev(id === "" ? null : o || null)}
                  rowLabel={(r) => `${r.code} · ${r.legal_entity_name} · ${r.customer_name}${r.project_name ? ` · ${r.project_name}` : ""} · ${money(r.total_gross)}`}
                  placeholder="搜索历史报价编号、客户、项目…"
                />
              </Field>
            )}

            {sourceTab === "blank" && (
              <div className="notice">
                将使用「<b>{selectedEntity.name}</b>」的默认商务条款、有效期、交货期、付款方式、质保期与发件人信息创建空白 V1 草稿。
              </div>
            )}

            {((sourceTab === "preset" && pickedPreset) || (sourceTab === "history" && pickedRev)) && (
              <div style={{ marginTop: 10 }}>
                <label className="chk">
                  <input type="checkbox" checked={copyPrices} onChange={(e) => setCopyPrices(e.target.checked)} />
                  继承来源单价
                  {isCrossEntity
                    ? "（跨公司复制默认不继承，且商务条款/有效期将自动加载目标公司默认值）"
                    : "（同公司默认继承；取消勾选则新行单价待人工确认）"}
                </label>
              </div>
            )}
          </div>

          {/* 接收客户与项目信息 */}
          <div className="card cardpad">
            <div className="sectionhead"><h2>接收客户与项目信息</h2></div>
            <div className="fieldset">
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
                  onCreateLabel={recipient ? "+ 新增联系人" : undefined}
                  onCreate={recipient ? () => setQuick("contact") : undefined}
                />
              </Field>
              <Field label="关联项目（选填，转合同时必须关联）" full hint="独立报价可不选项目；有项目时报价列表与项目详情联动">
                <SearchSelect
                  endpoint="/projects/options/"
                  value={project}
                  selected={projectObj}
                  onChange={(id, o) => (setProject(id), setProjectObj(id === "" ? null : o || null))}
                  rowLabel={(p) => `${p.code} · ${p.name}`}
                  placeholder="搜索项目编号或名称…"
                  onCreateLabel="+ 新增项目"
                  onCreate={() => setQuick("project")}
                />
              </Field>
              <Field label="报价标题（选填）" full>
                <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="例如：3# 堆取料机电缆卷筒报价" />
              </Field>
            </div>
            <div className="actions" style={{ marginTop: 16, justifyContent: "flex-end" }}>
              <Link className="btn" to={cancelTarget}>取消</Link>
              <button className="btn primary" disabled={!canCreate} onClick={handleCreate}>
                {busy ? "创建中…" : "创建并编辑明细 →"}
              </button>
            </div>
          </div>
        </div>
      )}

      {quick === "account" && (
        <QuickAccountForm
          onSaved={(a) => {
            pickRecipient(a.id, a);
            setQuick(null);
          }}
          onClose={() => setQuick(null)}
        />
      )}
      {quick === "contact" && recipient && (
        <QuickContactForm
          account={Number(recipient)}
          accountName={recipientObj?.name || ""}
          onSaved={(c) => {
            setContact(c.id);
            setContactObj(c);
            setQuick(null);
          }}
          onClose={() => setQuick(null)}
        />
      )}
      {quick === "project" && (
        <QuickProjectForm
          onSaved={(p) => {
            setProject(p.id);
            setProjectObj(p);
            setQuick(null);
          }}
          onClose={() => setQuick(null)}
        />
      )}
    </>
  );
}
