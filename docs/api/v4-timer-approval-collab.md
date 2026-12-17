# Agora API v4 timer/approval 协作面（生成文档）

> 由 `agorad.api.catalog.render_timer_approval_collab_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「timer/approval 协作语义」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 11（每次注册 +1，单调）
- content_hash: 30302252e3f4f4bcd0e173a5cbbc6b2f49ccebc7e75911e5782377fc4f638a07

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| approval.cancel | root, dispatcher, worker | own | approval | True（operation_id 必填） | False | False | approval_id, expected_version | approval_id:string（必填）；expected_version:integer（必填） |
| approval.check | root, dispatcher, worker | own | approval | False（可省） | False | False | approval_id, task_id, spec | approval_id:string（必填）；task_id:string（必填）；spec:object（必填） |
| approval.create | root, dispatcher, worker | own | approval | True（operation_id 必填） | False | False | task_id, question | task_id:string（必填）；question:string（必填）；reason:string（可选）；timeout_ms:integer（可选）；spec:object（可选） |
| approval.execute | root, dispatcher | own | approval | True（operation_id 必填） | False | False | approval_id, task_id, spec, expected_version | approval_id:string（必填）；task_id:string（必填）；spec:object（必填）；expected_version:integer（必填） |
| approval.get | root, dispatcher, worker | own | approval | False（可省） | False | False | approval_id | approval_id:string（必填） |
| approval.list | root, dispatcher, worker | own | approval | False（可省） | False | False | （无） | task_id:string（可选）；state:string（可选）；page_token:string（可选）；limit:integer（可选） |
| approval.reply | root, dispatcher | own | approval | True（operation_id 必填） | False | False | approval_id, decision, expected_version | approval_id:string（必填）；decision:string（必填）；expected_version:integer（必填）；reason:string（可选） |
| timer.cancel | root, dispatcher, worker | own | timer | True（operation_id 必填） | False | False | timer_id, expected_version | timer_id:string（必填）；expected_version:integer（必填） |
| timer.create | root, dispatcher, worker | own | timer | True（operation_id 必填） | False | False | task_id, target, body | task_id:string（必填）；target:string（必填）；body:string（必填）；after_ms:integer（可选）；due_at_ms:integer（可选） |
| timer.get | root, dispatcher, worker | own | timer | False（可省） | False | False | timer_id | timer_id:string（必填） |
| timer.list | root, dispatcher, worker | own | timer | False（可省） | False | False | （无） | task_id:string（可选）；state:string（可选）；page_token:string（可选）；overdue:boolean（可选）；limit:integer（可选） |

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

## timer/approval 协作语义（静态规范）

- timer 状态机（Req: F361/F362）：pending→firing→fired，pending→cancelled；firing/fired/cancelled 终态不可取消（409 state_conflict），cancelled 重复取消幂等 200 零写；due_at_ms 仅首算一次（after_ms/due_at_ms 恰传其一，±30 天窗、after_ms ≤30 天），per-task pending 上限 16；firing 边只定义不执行（TimerWorkflow 由门内流程驱动，不入本目录）。
- timer.list 分页：page_token＝三段 "<due_at_ms>:<id>:<sampled_at_ms>" 字符串 token（keyset 仍比较 (due,id) 二元；token 在手 overdue 谓词用采样钟——跨页一致不漏项，其余过滤恒 live）；limit 1..50（缺省 20）；overdue 为派生过滤（state∈pending/firing 且 due_at_ms<=now，不改 state）。
- approval 状态机（Req: F363/F364）：pending→resolving→approved/rejected/expired/orphaned/cancelled（七终态无出边）；approved→executed；rejected/expired 附 principal 级 sibling 连带（rejected_sibling/expired_sibling——同 requester 其余 pending 冻结成员集级联，首批 ≤32 同 UoW）；resolving 崩溃经 resume/requeue 恢复（内部系统面，不入本目录）。
- approval 权限（owner/requester 判断归服务层，transport 只透传 actor）：create/cancel/get/list/check＝root/task owner dispatcher/worker assignee 或直接 own 三角色；reply/execute＝root/任务 owner dispatcher（worker 永拒）；execute requester 恒拒（即使 root/owner）。create 无 expected_version；reply/cancel/execute 必填 int expected_version（乐观 CAS）；reply 必填 decision∈approve|reject。
- sibling/orphan：reject/expiry 的 principal 级 sibling 级联各兄弟独立消息（首行各自 approval id）；task 终态后遗留 pending 经 sweep 归 orphaned——均由门内 ApprovalWorkflow 驱动，不入本目录。
- peer collision（advisory 非闸）：peer claim 落账后同 mutate 只读扫描同仓他人 claim 同 path（作者 task 非终态且 assignee 未变）——命中仅在 message.create 返回值附 outcome.collision={with_task_id,path,author_env,untrusted:true}，绝不拒写不回滚；author_env＝作者 task 最新 succeeded dispatch run 的 build_env effect 记录 env 指针（untrusted——只读参考、勿写、勿依赖存续、合并门终裁）；同 operation 重放恒返首 collision 不随后续认领/作者终态漂移。peer/staff 保留策略（30 天窗＋每 (repo,channel) 最新 200 条，message 面墓碑）不受本面影响。
- approval.check scoped 语义（Req: F365）：HTTP/MCP 面强制 authenticate actor（未认证 401 unauthenticated）——提供 actor 时复用 get/list 可见性（root 全量/dispatcher 闭包/worker task scope 或 requester），foreign 与缺席同形 404 not_found（不形成已认证无 scope 的裸探针面）；内部调用（无 actor）保持原语义。mutation=False 无 operation_id；比较＝normalize 双面同规＋canonical JSON 精确匹配，失配只回键名级 diff——响应零 spec 值零 secret。
