# Agora API v4 plan/read-model 面（生成文档）

> 由 `agorad.api.catalog.render_plan_read_model_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「plan/read-model 语义」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 6（每次注册 +1，单调）
- content_hash: c8dec61dbec42d5338e54663ad0b80a693ba953f43cfc3dbc1004626d0b5f2fd

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| plan.apply | root, dispatcher | own | plan | True（operation_id 必填） | False | False | plan_id, expected_version | plan_id:string（必填）；expected_version:integer（必填）；only:array（可选） |
| plan.archive | root, dispatcher | own | plan | True（operation_id 必填） | False | False | plan_id, expected_version | plan_id:string（必填）；expected_version:integer（必填） |
| plan.create | root, dispatcher | own | plan | True（operation_id 必填） | False | False | content | content:object（必填） |
| plan.get | root, dispatcher, worker | own | plan | False（可省） | False | False | plan_id | plan_id:string（必填） |
| plan.list | root, dispatcher, worker | own | plan | False（可省） | False | False | （无） | page_token:string（可选）；limit:integer（可选） |
| plan.update | root, dispatcher | own | plan | True（operation_id 必填） | False | False | plan_id, patch, expected_version | plan_id:string（必填）；patch:object（必填）；expected_version:integer（必填） |

## 错误映射（ERROR_HTTP / ERROR_MCP 单源；timeout/unavailable 不入 ERROR_MCP——MCP 壳按传输层故障统一映射 -32000，HTTP 侧 408/503）

| code | http | mcp |
| --- | --- | --- |
| invalid_argument | 400 | -32602 |
| unauthenticated | 401 | -32001 |
| unauthorized | 403 | -32003 |
| not_found | 404 | -32004 |
| timeout | 408 | -32000（MCP 壳） |
| conflict | 409 | -32009 |
| version_conflict | 409 | -32009 |
| idempotency_conflict | 409 | -32009 |
| state_conflict | 409 | -32009 |
| unavailable | 503 | -32000（MCP 壳） |
| internal | 500 | -32603 |

## plan/read-model 语义（静态规范）

- plan 状态机（Req: F366/F367）：存储态仅 draft/archived——create/update 写 draft、archive 写 archived（archived_at_ms 落值）；读态派生（零映射 draft、非空真子集 partially_applied、全覆盖 applied，archived 短路）——archived 终态 update/apply 恒 409 state_conflict，重复 archive 幂等 200 零写零版本。
- plan 权限与 schema（owner 判断归服务层，transport 只透传 actor）：create/update/apply/archive＝root/owner dispatcher（worker/foreign dispatcher 403）；get/list＝三角色 scope（root 全量/dispatcher 仅 own/worker 恒 result=null/空页——不漏存在性）；create 无 expected_version；update/apply/archive 必填 int expected_version（乐观 CAS，漂移 409 version_conflict）；apply only 可选 array（缺省全量 scope）；plan.list page_token＝末 plan id（pl-<16hex> 字符串 token，limit 1..50）。
- apply 原子性（Req: F368）：单一 plan_apply UoW 同事务落 PlanApplication＋全部缺失 task（create_in_uow）＋after 边——任一失败全回滚零残留，重试全量恰一次；content identity＝(plan_id,plan_version,normalize sorted scope,content_hash)，同 identity 新 operation 零新任务返 already_applied=true，重叠 scope 复用既有 label 只建缺失；apply 不写 plan 不 bump。
- 闭包与确定性（Req: F368）：每 task 至多一个合并 after 前驱（relations.after ∪ execution.after 同源 union，合并入度>1 拒）；scope strict after 闭包（缺祖先拒，无已 apply 豁免）；创建顺序＝确定性 Kahn（ready 按 label 排序）；per-label create_operation_id＝"<operation_id>:<label>"（':' 两侧皆非法——(op,label) 单射，非幂等本体）。
- 重放与版本（Req: F367/F368）：公开写全走 OperationService（幂等 canonical＋版本 CAS＋UoW 内复核，漂移回滚零账）；update 重放先于 archived 拒/无变化短路——归档后同 op 重放仍返首结果；逻辑无变化零 operation 零写；archive 幂等返当前资源。
- read-model（Req: F369）：task.list 统一形状恒 {items,next_page_token,summary?}——board 附 summary 且分页前对全过滤集计算，消除 result.result 双层；过滤 state/owner/repo/updated_since→排序 sort（id|updated_at_ms|state|owner_principal_id，可前缀 - 降序，恒 (sort_key,id) 稳定）→keyset 分页（page_token opaque "<sort_key>:<id>" 字符串）；五 view 共用一管线，fields 只裁 items 不裁 summary。
- worker collab（Req: F369）：仅 worker＋view=summary＋显式 repo 生效——成员闸先行（repo 不在自己 assignee 任务 project_dir 集内空页，禁枚举他仓）；扩域仅同仓他人 in-flight（dispatched/running/verify_failed/reopened）；peer 行恰 id/title/state/project_dir/worker_env 五键（不受 fields 裁剪、不含 goal/messages/events/verify 细节）；worker_env 派生自 succeeded dispatch run build_env 记录（untrusted 不验存在不作权威，记录缺席/非 str→None）。
- 查询 purity（Req: F369）：本面读动作（plan.get/list/task.list/task.get/history/diff）零写零 operation；Briefing/Doctor 纯组合只投影既有查询（Briefing＝task.list/plan.list/message.list/system.status 四源；Doctor＝classification/age_rank←task.list(diagnostic) 逐页收拢＋timers_overdue←timer.list(overdue=true)＋system）——零持久 board/briefing 状态、零 heartbeat/cursor/auto-start。
