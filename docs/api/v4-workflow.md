# Agora API v4 workflow 面（生成文档）

> 由 `agorad.api.catalog.render_workflow_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「workflow run 可观测语义」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 2（每次注册 +1，单调）
- content_hash: c7f955e66c5cc2da57afcce50245b1ab4abc8ba71e159f7a5d1cb58f00a3c901

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| workflow.get | root, dispatcher, worker | own | workflow | False（可省） | False | False | run_id | run_id:string（必填） |
| workflow.list | root, dispatcher, worker | own | workflow | False（可省） | False | False | （无） | name:string（可选）；state:string（可选）；page_token:string（可选）；limit:integer（可选） |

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

## workflow run 可观测语义（静态规范）

- run 字段（store 最新版本快照，get/list 直读十字段全量）：id（wr-<hex>）、name（六工作流词汇 dispatch/response/completion/recovery/approval/timer）、workflow_version（创建时钉版）、version（store 全版本族号）、state（六态）、step、attempt、task_id、created_at_ms、updated_at_ms；run 记录无 token/credential 字段。
- run 状态机：pending→running、running↔waiting、running/waiting→succeeded/failed/cancelled；终态（succeeded/failed/cancelled）无出边，非法迁移 state_conflict（写入面不入本目录，由门内 workflow 服务层驱动）。
- 钉版规则：new_run 钉当时 active (name, version) 持久化 workflow_version；resume/step 恒按 pinned workflow_version 取 factory（不取最新版）——旧 run 恒旧版 factory，新版发布与重启不漂移；retirement_safe 仅当该 (name, workflow_version) 全 run 终态（无 run vacuous true）。
- effect/outbox 边界：Effect（action/params/due_at_ms/audit/outbox）与 EffectPlan 不入 run 记录，仅随 plan/operation result 存续——get/list 永不返回 plan/effect_result；execute 由宿主幂等执行（崩溃重试重调），finish 独立 UoW 推进 run（state/step/attempt+1/version+1）；效果逐 effect 独立 operation 记账（execute 前 replay 探针，已完成零重执行）。
- 失败状态：RecoverableEffectError——run 保持 waiting、finish 不落，同键重试只执行未完成效果；UnrecoverableEffectError——dispatch_fail/recovery_fail operation 一次收口 run failed（终态），dispatch 收口另经合法迁移 task dispatched→blocked；error 只入 operation payload，不入 run 记录。
- scope（run 可见性＝task 可见性，owner 语义）：root 全量；dispatcher own＋parent/after 后代闭包；worker task assignee=self 或直接 own；task 缺席 fail-closed 不可见。scope 外不返回——get 缺席/foreign 一律 HTTP 200＋ok=true、result=null（不是 404，不漏存在性），list 空集。
- 分页与只读面：list limit 1..50（缺省 20），page_token＝本页末 run id（keyset），next_page_token＝仍有余页时本页末 run id、否则 None，items 按 run id 升序、每 run 仅最新版本一条；mutation=False、无需 operation_id、零版本写入零 operation；派发/恢复/取消等写面不入 HTTP/MCP 目录（DispatchWorkflow/RecoveryWorkflow 由门内流程驱动）。
