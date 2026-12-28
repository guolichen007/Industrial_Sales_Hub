# API 一览（RC3，2.1.0-rc3）

所有接口前缀 `/api/`，同源 Session + CSRF（写操作需带 `X-CSRFToken` 头）。错误统一为：

```json
{"code": "permission_denied", "message": "当前角色无权执行此操作", "field_errors": {}, "request_id": "a1b2c3…"}
```

角色缩写：AD=管理员（技术角色，不浏览业务）LE=部门负责人 AS=商务助理 SA=销售 FI=财务。“读/写”为服务端实际授权
（唯一来源 `backend/apps/common/roles.py` 的 CAP 表与各视图的行级范围；本表由 `tests/test_rc2_api_doc.py` 检查与路由一致）。
常见状态码：401/403 未登录或无权；404 不存在或不在范围；409 业务冲突（版本冻结、模板未签收、试用报价、并发修改）；
503 维护中（备份/恢复/升级窗口，写请求被拒，`Retry-After: 60`）。

| 方法 | 路径 | 读 | 写 | 说明 |
|---|---|---|---|---|
| GET | `auth/csrf/` | 匿名 | — | 下发 CSRF Cookie |
| POST | `auth/login/` `auth/logout/` | — | 匿名/登录 | 登录限速；维护窗口内仍可登录（见一致性边界） |
| GET | `auth/me/` | 登录 | — | 当前用户、角色能力 caps |
| GET | `public-info/` | 匿名 | — | 登录页所需的非敏感信息（版本、模式、HTTP 试用提示、维护状态） |
| POST | `auth/password/` | — | 登录 | 修改本人密码 |
| GET/POST/PATCH | `users/` | AD | AD | 停用/改角色立即清除会话；最后一个管理员不可停用 |
| GET | `user-options/` | 业务角色 | — | 下拉框（姓名与角色） |
| GET | `system/status/` | AD LE | — | 运行模式、备份状态、维护状态 |
| GET | `dashboard/` | 全部 | — | 按角色裁剪；SA/FI 无报价与金额；LE/AS 含到期与“过期仍已发送”报价提醒 |
| GET/POST/PATCH | `legal-entities/` | 全部（无写权限者只见名称/模板键） | AD LE AS | 出具主体；关键配置变化使签收失效 |
| POST | `legal-entities/{id}/signoff/` | — | LE | RC2：签收“模板+模板版本+主体关键配置”，必填依据 |
| POST | `legal-entities/{id}/signoff/revoke/` | — | LE | 撤销签收（之后只能生成试用报价） |
| GET | `legal-entities/{id}/signoffs/` | AD LE AS | — | 签收记录 |
| POST | `legal-entities/{id}/logo/` | — | AD LE AS | Logo（PNG/JPG≤1MB，重编码） |
| GET | `legal-entities/{id}/logo/image/` | AD LE AS | — | |
| GET/POST/PATCH | `account-categories/` | LE AS SA FI | LE AS | RC2：客户自定义类别字典 |
| GET/POST/PATCH/DELETE | `accounts/` | LE AS SA FI | LE AS SA（删除仅 LE） | `?q=&kind=&category=&active=`；被引用的客户不可删除 |
| GET | `accounts/check-duplicate/?name=` | LE AS SA FI | — | 名称标准化后的重复提示 |
| GET | `accounts/{id}/projects/` | LE AS SA FI | — | 受可见范围限制；`?q=&role=&presale_phase=&execution_phase=` |
| GET/POST/PATCH/DELETE | `contacts/` | LE AS SA FI | LE AS SA | |
| GET/POST/PATCH | `product-categories/` `parameter-definitions/` `products/` | 业务角色（SA/FI 不含价格） | LE AS | 无删除，停用代替 |
| GET | `projects/?tracking=1` / `?tracking=all` | LE AS SA FI | — | RC3 R76：已中标或已有有效合同、且两条状态线未全部完结（`1`）/ 含已完结（`all`）的项目；列表每项含 `status`（交付/资金阶段、发生日期、记录人、系统时间、完结/需重新确认标识；无说明文字与金额）与 `updated_by_name`；其他值 400 |
| GET/POST/PATCH/DELETE | `projects/` | LE AS SA FI（SA 可见≠可编辑） | LE AS FI SA（SA 仅本人/参与且未中标；成员仅 LE AS 指派） | 删除仅 LE；RC3 FI 写入随 `ISH_FINANCE_SCOPE=BUSINESS` |
| GET/POST/DELETE | `projects/{id}/parties/…` | 同上 | 同上 | 参与方，同项目同组织同身份去重 |
| GET/POST | `projects/{id}/updates/` | 同上 | 售前：LE AS SA；执行：LE AS FI | |
| GET/POST/PATCH | `projects/{id}/milestones/…` | 同上 | LE AS FI | 延期须填原因 |
| GET | `projects/{id}/related/` | 同上 | — | 关联报价/订单/业绩，按角色裁剪 |
| GET/POST/PATCH | `inquiries/` | LE AS FI | LE AS FI | RC3：询价登记（不含价格；明细中价格/金额键被拒绝）；返回关联报价编号。状态 待报价/报价中/已报价 由关联报价自动计算（已报价 = 关联报价已标记发送），人工只能 `OPEN`（重新打开）/`CLOSED` |
| GET | `inquiries/{id}/pdf/` | LE AS FI | — | RC3 收口 D-7：内部《项目询价登记单》PDF（只读该询价记录，不含价格；已关闭可下载；`?inline=1` 预览；写审计含 SHA256） |
| POST | `projects/{id}/handoff/` `projects/{id}/handoff/revert/` | — | LE AS / 仅 LE | RC3：中标确认转交（锁定销售写入）/ 撤销中标 |
| GET/POST | `projects/{id}/tracks/` | 业务角色（SA 无 private_note） | 交付线 LE AS FI；资金线 LE FI | RC3：生产交付/资金两条状态线，不含金额。摘要含 `scope=PROJECT`、`active_order_count`、`multi_order`、`needs_reconfirmation`（各线 `coverage_stale`：完结记录后有效合同/订单集合变化）；事件 `label` 为记录时名称、`current_label` 为现名；有 ≥2 张有效合同/订单、或该线原完结确认已失效（合同集合任何变化，含 1→0、1→另一张）时，记录完结类阶段须 `confirm_all_covered=true`，否则 409 `confirm_coverage_required`（D-5）。失效判定：完结后合同集合变化，或记录当时 ≥2 张却未确认覆盖（含迁移前旧数据） |
| POST | `projects/{id}/tracks/{eid}/revert/` | — | 同上 | 撤销录错的状态事件（只标记不删除） |
| GET/POST/PATCH | `stage-defs/` | 业务角色 | LE AS | RC3：阶段展示名/排序/停用；code、track、`is_final`（完结属性）不可改——显式提交不同的 `is_final` 返回 400，新增阶段一律非完结；同一状态线展示名（忽略空白/全半角/大小写）不得重复（400）；无删除 |
| GET/POST/PATCH | `quotations/` | LE AS FI（RC3 D-2；`ISH_FINANCE_QUOTE=0` 或 RC2 口径时不含 FI） | 同左 | SA/AD 一律 403；FI 的报价权限**不含**合同金额与业绩内部金额 |
| POST | `quotations/{id}/status/` | — | LE AS FI | 试用版本不能标记已发送/已接受（409 trial_quote） |
| POST | `quotations/{id}/revisions/` | — | LE AS FI | 复制最新版本为新草稿 |
| GET/PATCH | `quote-revisions/{id}/` | LE AS FI | LE AS FI | 冻结版本修改 409；`host_qty/host_label/warranty` |
| POST/PATCH/DELETE | `quote-revisions/{id}/lines/…` | — | LE AS FI | 后端 Decimal 重算 |
| POST | `quote-revisions/{id}/save-product/` | — | LE AS | 报价行存入产品库 |
| GET | `quote-revisions/{id}/preview/` | LE AS FI | — | 草稿预览永远带水印（草稿/试用） |
| POST | `quote-revisions/{id}/render/` | — | LE AS FI | 未签收 409 template_unsigned；`{"trial": true}` 生成试用 PDF |
| GET | `quote-revisions/{id}/pdf/` | LE AS FI | — | 存档原字节；`X-Quote-Trial` |
| GET | `quote-lines/history/` | LE AS FI | — | RC2：历史价格组合查询（仅冻结且非试用） |
| GET/POST | `order-confirmations/` | LE AS FI | LE AS FI | FI 无 `contract_amount`（读不返回、写 403），可见/可关联报价编号（RC3 D-2）；试用报价不能作为依据 |
| POST | `order-confirmations/{id}/confirm/` `…/revoke/` `…/amount/` | — | 见 D3 / LE / LE AS | |
| GET/POST/PATCH | `performances/` | LE AS FI SA（SA 仅本人；SA/FI 无金额） | LE AS；FI（RC3，金额/内部备注/公开授权 403） | 筛选：q/year/year_from/year_to/status/source/industry/machine_type/region/sales_owner/project |
| POST | `performances/{id}/approve/` `…/revoke/` | — | LE | |
| GET | `performances/stats/` `performances/facets/` | 同列表 | — | |
| GET | `performances/export/` | LE AS FI SA | — | RC2：内部 Excel，按范围与字段白名单裁剪，写审计 |
| GET | `performances/export-pdf/` | LE AS FI SA | — | RC3：内部安全版 PDF（同列表范围与筛选，**列表 `status` 不参与**；`export_status`=CONFIRMED（默认）/PENDING/REVOKED/ALL，其他值 400；标题与筛选摘要注明导出状态；拒绝 `ids`；≤1000 条；无金额/合同号/内部备注；写审计含 SHA256 与导出状态） |
| GET | `projects/{id}/activity/` | LE AS SA FI | — | RC3：项目操作记录；SA 仅动作/操作人/时间，报价动作仅有报价权限者可见 |
| GET | `public-cases/` | LE AS SA | — | 白名单字段；`?industry=&machine_type=&region=&product=&facets=1` |
| POST | `case-preview/` | LE AS SA | — | 白名单字段（含已授权照片） |
| GET/POST | `case-releases/` | LE AS SA | LE AS SA | 仅已确认且允许公开的业绩 |
| GET | `case-releases/{id}/pdf/` | LE AS SA | — | 撤回后 410 |
| POST | `case-releases/{id}/withdraw/` | — | LE | |
| GET/POST | `case-photos/` | LE AS | LE AS | RC2：业绩照片（重编码去 EXIF） |
| PATCH/DELETE | `case-photos/{id}/` | — | 授权仅 LE；其他 LE AS | |
| GET | `case-photos/{id}/image/` | LE AS；SA 仅已授权可公开 | — | |
| GET/POST | `attachments/?owner_type=&owner_id=` | 跟随所属对象；SA 对可见不可编辑项目只得到已授权交付附件 | 跟随所属对象 | owner_type：project/order/performance/quote |
| GET | `attachments/{id}/download/` | 同上 | — | |
| PATCH/DELETE | `attachments/{id}/` | — | 类别/销售可见：LE AS；删除：上传人或 LE | RC2 |
| GET | `import-batches/template/{kind}/` | LE AS | — | products / accounts / performances |

## R02 新增（P1–P3；权限以 roles.py 唯一来源为准）

| 方法 | 路径 | 读 | 写 | 说明 |
|---|---|---|---|---|
| GET/POST/PATCH | `business-options/` | BUSINESS | LE AS | 统一业务字典（INDUSTRY/MACHINE_TYPE/SUPPLY_TYPE）；名称规范化唯一；无硬删除 |
| GET | `quotations/options/` | LE AS（FI 随报价口径） | — | R02-05 关联报价搜索：仅冻结（GENERATED、非试用、未取消）版本；project/legal_entity/customer/q 过滤；results 信封 |
| GET/POST | `contract-documents/` | LE AS | LE AS | R02-09 合同文档：CT-主体-年-流水；草稿→正式生成（冻结）→人工登记签署→确认订单；`revisions/` 修订新版本、`record-signing/`、`create-order/`（幂等 request_id）、`cancel/`（仅负责人）、`pdf/`（哈希校验下载）、`signing-attachment/` |
| GET/PATCH/POST | `contract-revisions/{id}/` | LE AS | LE AS | 草稿乐观锁编辑（expected_version）；`lines/` 明细增查；`preview/` 水印预览；`render/` 正式生成（必要条款+合同模板批准，冻结快照+PDF 哈希） |
| GET/PATCH/DELETE | `contract-lines/` | LE AS | LE AS | 仅 DRAFT 版本可改；金额后端 Decimal 权威计算 |
| GET/POST | `order-confirmations/` 补充 | 同左 | 同左 | R02-05：`internal_code`（OC-主体-年-流水，只读）、`supply_lines`（结构化供货行，确认时复制报价冻结版本）、`quote_revision` 固定绑定不漂移、外部号可空（无号必填依据说明）、`contract_document/contract_revision` 合同文档绑定；相似无号订单返回 `similar_order` |
| GET | `orders/{id}/finance/` | LE FI | — | R02-08 单合同财务汇总+明细（应收/实收/未收/开票/质保；无基数=待补充） |
| POST | `orders/{id}/payments/` `…/invoices/` `…/retentions/` | — | LE FI | 回款/开票/质保金计划（幂等 request_id）；质保到账引计划；超收需例外说明；未来日期 400 |
| POST | `finance/payments/{id}/reverse/` `finance/invoices/{id}/reverse/` | — | LE FI | 冲销/冲红：void+反向凭证（不物理删除、不双算、不可再冲） |
| GET | `finance/orders/` `finance/retention-due/` | LE FI | — | 财务工作台列表+合计；质保到期分桶与筛选（overdue/today/7d/30d/all，P4.1 起逾期与今日分开） |
| GET/POST/PATCH/DELETE | `performance-items/` | BUSINESS | LE AS（FI 随商务口径） | R02-06 实际交付明细；多批合计≤确认供货量（受控理由可调整） |
| POST | `performances/customer-export/{preview,pdf,xlsx}/` | LE AS SA | — | R02-06/R03 客户业绩动态列导出：仅已确认+双名称授权+交付日期齐备行；支持 `company`、多选 `supply_type_ids`、`date_from/date_to` 及白名单 `columns`；PDF 横向 A4 重复表头；Excel 冻结表头/公式注入防护 |

## R03 新增（报价复用、Excel 双格式、合同扩展与业绩自动带入）

| 方法 | 路径 | 读 | 写 | 说明 |
|---|---|---|---|---|
| GET | `products/brands/` | 业务角色 | — | 固定产品品牌下拉选项（Field/Bolenteck/Kelad） |
| GET/POST/PATCH | `quote-presets/` | LE AS（FI 随报价口径） | 同左 | 报价模板库（FULL/TERMS_ONLY）；`versions/` 创建不可变新版本、`apply/` 按幂等键应用模板创建报价（跨公司默认不继承单价） |
| POST | `quotations/copy-from-revision/` | — | LE AS（FI 随报价口径） | 从指定历史冻结报价版本复制新建报价（拒绝 LEGACY 口径静默转含税） |
| POST | `quotations/{id}/revisions/` 补充 | — | LE AS（FI 随报价口径） | 支持可选 `source_revision_id` 复制指定历史版本为新草稿 |
| GET | `quote-revisions/{id}/xlsx/` | LE AS（FI 随报价口径） | — | 导出报价 Excel（含公式与隐藏 `_ISH_META` 元数据表） |
| POST | `attachments/` 补充 | 跟随所属对象 | 跟随所属对象 | 支持 `quote_revision` 与 `purpose=QUOTE_XLSX_EDITED` 回传修改后报价 Excel 归档（不改写报价库） |
| PATCH/POST | `order-confirmations/{id}/` `…/shipping/` | LE AS FI | LE AS / FI（shipping） | DRAFT 合同乐观锁编辑；发货日期与备货单号登记；支持 `legal_entity/customer/q/signed_from/signed_to/supply_type_ids` 筛选 |
| GET | `performances/project-prefill/?project=` | LE AS（FI 随商务口径） | — | 按项目自动带入历史业绩基础资料（不伪造客户名与日期） |

## R03.2 新增（业务模板中心、版本发布与轻量审批闭环）

| 方法 | 路径 | 读 | 写 | 说明 |
|---|---|---|---|---|
| PATCH/POST | `quote-presets/{id}/versions/{v}/` `…/submit/` `…/approve/` `…/reject/` `…/withdraw/` | LE AS（个人模板仅创建者） | 提交/编辑草稿：LE AS；审批/退回/停用共享：LE | 个人模板 PRIVATE 立即可用；团队模板 DRAFT→PENDING→APPROVED/REJECTED/WITHDRAWN；`apply/` 严格走 `published_version` |
| GET/POST | `legal-entities/{id}/change-requests/` `…/signoff-preview/` `…/signoff-preview-confirm/` `…/contract-signoff-preview/` `…/contract-signoff-preview-confirm/` | LE AS | LE AS（确认签收预览仅 LE） | 发起/查看公司配置变更候选申请，或为当前正式配置生成并确认报价/合同初始签收样张 PDF（直接 PATCH 签收字段与旧 Logo 接口返回 409 `change_request_required`） |
| GET/PATCH/POST | `legal-entity-change-requests/{id}/` `…/logo/` `…/submit/` `…/preview/` `…/preview-confirm/` `…/contract-preview/` `…/contract-preview-confirm/` `…/approve/` `…/reject/` `…/withdraw/` | LE AS（AS 仅本人） | 提案/预览：LE AS；确认预览/审批/退回：LE | 候选编辑（含受限 `layout_config` 与必填校验）→ 内嵌候选报价/合同 PDF 预览（带审核水印）→ 负责人确认核对（必填 `preview_pdf_sha256`）→ 批准原子更新主体并自动生成报价/合同有效签收；基线冲突标记 `STALE` 返回 409 |
| GET | `template-approvals/?scope=pending\|mine\|processed` | LE AS | — | 只读统一模板审批中心（聚合团队报价模板版本与公司配置变更申请） |

## R13 新增（动态权限任意下发与全模块删除）

| 方法 | 路径 | 读 | 写 | 说明 |
|---|---|---|---|---|
| GET | `permissions/catalog/` | AD | — | 返回 7 大组全部可下发细粒度权限目录与默认角色模板 |
| GET/PATCH/POST | `role-policies/` `role-policies/{role}/` `role-policies/{role}/reset/` | AD | AD | 动态修改任意角色权限并即时生效，支持恢复出厂默认 |
| PATCH/DELETE | `users/{id}/` | AD | AD | 支持 `granted_caps` / `revoked_caps` 单人任意权限下发/回收，以及受控删除测试账号（保护本人与最后启用管理员） |
| DELETE | `quotations/{id}/` `quote-presets/{id}/` `projects/{id}/` `contract-documents/{id}/` `order-confirmations/{id}/` `performances/{id}/` `case-releases/{id}/` `products/{id}/` `accounts/{id}/` `business-options/{id}/` | — | 按对应 `*.delete` 权限 | 全模块受控删除（报价/项目支持 `?force=1` 强制解绑或连带清理测试单据），全量写审计日志 |

| POST | `import-batches/preview/` `import-batches/{id}/commit/` | — | LE AS | |
| GET | `audit-events/` | AD LE | — | 只读 |
| GET | `/healthz` | 匿名 | — | 版本、模式、维护状态 |

已关闭（D5）：`projects/{id}/finance/` 独立财务台账——任何角色 403，表结构保留。
