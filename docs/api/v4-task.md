# Agora API v4 task 面（生成文档）

> 由 `agorad.api.catalog.render_task_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「task 状态与 after」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 9（每次注册 +1，单调）
- content_hash: 81b65b5ffae466c812d02653d560a4ee0af28baad50a9977f19035f189204df7

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| task.cancel | root, dispatcher, worker | own | task | True（operation_id 必填） | False | False | task_id, expected_version | task_id:string（必填）；expected_version:integer（必填）；force:boolean（可选）；cancel_reason:string（可选） |
| task.create | root, dispatcher, worker | own | task | True（operation_id 必填） | False | False | goal | goal:string（必填）；title:string（可选）；group:string（可选）；execution:object（可选）；verify:object（可选）；delivery:object（可选） |
| task.diff | root, dispatcher, worker | own | task | False（可省） | False | False | task_id, from_version, to_version | task_id:string（必填）；from_version:integer（必填）；to_version:integer（必填） |
| task.dispatch | root, dispatcher, worker | own | workflow | True（operation_id 必填） | False | False | task_id, expected_version | task_id:string（必填）；expected_version:integer（必填） |
| task.get | root, dispatcher, worker | own | task | False（可省） | False | False | task_id | task_id:string（必填） |
| task.history | root, dispatcher, worker | own | task | False（可省） | False | False | task_id | task_id:string（必填）；cursor:integer（可选）；limit:integer（可选） |
| task.list | root, dispatcher, worker | own | task | False（可省） | False | False | （无） | view:string（可选）；fields:array（可选）；repo:string（可选）；state:string（可选）；owner:string（可选）；sort:string（可选）；page_token:string（可选）；updated_since:integer（可选）；limit:integer（可选） |
| task.start | worker | own | task | True（operation_id 必填） | False | False | task_id, expected_version | task_id:string（必填）；expected_version:integer（必填） |
| task.update | root, dispatcher, worker | own | task | True（operation_id 必填） | False | False | task_id, patch, expected_version | task_id:string（必填）；patch:object（必填）；expected_version:integer（必填） |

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

## task 状态与 after（静态规范）

- 状态机：todo→dispatched→running→done→verify_failed/reopened/blocked→merged→closed，cancelled 终态无出边；task.start 仅派任 worker，自 dispatched/verify_failed/reopened 起步（running 同目标幂等零副作用），其余起始态 409 state_conflict；服务端在派任 worker 首笔任务写时自动完成 dispatched→running，显式 start 保留幂等。
- task.cancel：root/owner；worker 忙须 force=true 破闸；done 且验证门内置 cancel_state=queued（排队直构不迁移状态）；merged/closed 恒拒（409）；已 cancelled 重复取消幂等 200 不增版。
- 可见性（owner 语义）：root 全量；dispatcher own＋parent/after 后代闭包；worker assignee=self 或直接 owner；越权 403，任务/版本缺席 404。
- 嵌套创建（worker）：正例恰 goal＋execution.parent_task_id＋verify.cmd——model/project_dir/harness/group/delivery 与 verify.review_cmd/verify_base_exempt 自父任务继承，显式覆盖一律 403；staff（root/dispatcher）可用 goal/title/execution/verify/delivery/group 全键。
- task.update 乐观锁：expected_version 漂移 409 version_conflict；worker 仅 todo 态 title/goal（verify 整键等权限面恒 403）；终态与恒不可变字段（id/owner/created_at_ms 等）拒改。
- after：至多 1 前驱；前驱缺失 404 not_found；自身直指或沿链成环 409 state_conflict；仅作依赖/可见闭包语义，非森林边。
- history/diff 只读快照面：无需 operation_id、零版本写入；history＝真实版本族（cursor/limit 1..50 分页＋next_page_token），diff＝两快照 canonical JSON unified diff；响应一律递归脱敏（零 token 明文）。
- task.dispatch（Req: F382）：公共派发路由（基类叠加表注册，entry=workflow 不入 task8 builder 表）——root 或任务 owner principal 可派发（权威闸＝DispatchWorkflow.start 服务层，transport 不复制 owner 判断，roles 三角色仅为投影）；expected_version/operation_id 必填（乐观 CAS：dispatched 在飞续跑＝post-assign 版本等值）；同 operation_id 重放返回同 run（零重复 assignment/run），同键异载荷 409 idempotency_conflict；todo/blocked 派发、其余起始态 409 state_conflict、Unrecoverable 收口 blocked 均归服务层状态机；响应恰 {"task","run"} 无 outcome 键。
