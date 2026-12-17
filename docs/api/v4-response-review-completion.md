# Agora API v4 response/review/completion 出口面（生成文档）

> 由 `agorad.api.catalog.render_response_review_completion_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「response/review/交付出口语义」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 10（每次注册 +1，单调）
- content_hash: b75a5e269f6204a749ca067eed5e385bff6785baa1ef8ea52b176f3f695409a3

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| review.attest | root, dispatcher | own | review | True（operation_id 必填） | False | False | task_id, attestation, expected_version | task_id:string（必填）；attestation:object（必填）；expected_version:integer（必填） |
| review.get | root, dispatcher, worker | own | review | False（可省） | False | False | review_id | review_id:string（必填） |
| review.list | root, dispatcher, worker | own | review | False（可省） | False | False | task_id | task_id:string（必填）；mode:string（可选）；state:string（可选）；page_token:string（可选）；limit:integer（可选） |
| review.run | root, dispatcher | own | review | True（operation_id 必填） | False | False | task_id, head_sha, base_sha, expected_version, mode | task_id:string（必填）；head_sha:string（必填）；base_sha:string（必填）；expected_version:integer（必填）；mode:string（必填）；command:string（可选） |
| task.complete | root, worker | own | task | True（operation_id 必填） | False | False | task_id, expected_version, result | task_id:string（必填）；expected_version:integer（必填）；result:object（必填） |
| task.deliver | root, dispatcher | own | task | True（operation_id 必填） | False | False | task_id, expected_version, outcome, commit | task_id:string（必填）；expected_version:integer（必填）；outcome:string（必填）；commit:string（必填）；base:string（可选）；reason:string（可选） |
| task.escalate | root, dispatcher | own | task | True（operation_id 必填） | False | False | task_id | task_id:string（必填） |
| task.nudge | root, dispatcher | own | task | True（operation_id 必填） | False | False | task_id | task_id:string（必填） |
| task.reverify | root, dispatcher | own | task | True（operation_id 必填） | False | False | task_id, expected_version | task_id:string（必填）；expected_version:integer（必填） |
| task.wait | root, dispatcher | own | task | True（operation_id 必填） | False | False | task_id, expected_version | task_id:string（必填）；expected_version:integer（必填）；wait_on:string|null（可选） |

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

## response/review/交付出口语义（静态规范）

- response 触发与 outbox 恢复：message.create 落账（Mailbox operation/UoW 已结束）后由宿主以稳定 operation_id=response-<message_id> 驱动 ResponseWorkflow——本面 message.create 响应形状不变；peer/staff 及不可处理 kind skipped 零 run 零 operation；唤醒 RecoverableEffectError（目标 session 不 alive，outbox pending 可重试，run waiting）与 UnrecoverableEffectError（永久失败，response_fail 收口 run failed）吞为成功——inbox 已提交是成功真源，outbox/run 状态经 workflow.get/list 观察；同 message.create operation 重放经 mailbox 探针＋response 去重零重复 outbox。
- review.run 三执行模式：verify_only（稳定 operation_id review-not-required_<task_id>、expected_version 服务内派生——传输仍必传 int）；opencode/command（真实评审 checkout，协议 rc∈{0,1} findings 为准——blocker/high→failed 否则 passed；rc≥2 恒 error；true/空输出/坏 JSON/错 head/base/超时均 error 不变绿；执行恒在 operation/UoW 外）；同组合幂等重放，新 HEAD/base/policy 创建新 run 并令旧 review superseded（历史全保留）。
- review.attestation：仅 root 或任务 owner dispatcher（worker/非 owner 拒），须完整 head/base/findings/reviewer/evidence 五键——机器任务真实人工恢复，受理 review_policy.mode∈{opencode,command,attestation}，verify_only（含缺省）409。
- findings/evidence 与 secret 卫生：findings 每项含 severity/code/message/path/line/rule_id（blocker/high 阻断）；evidence 携 command/rc/session_id/error 证据；评审执行环境与任何响应、journal blob 零 token 明文、零摘要键、零 secret。
- task.complete result 判别联合：{kind: "commit", sha: 完整 40hex}（managed/external 交付，accept 前校验 current_head 与 env_base）或 {kind: "out_of_band", reference: 非空 str, summary?: str}（仅 verify_only）；accept 后 completion_result 持久不可变——同 result 重入恢复，异 result 409。
- 六 delivery actions 权限（服务为权威，transport 不复制 owner 判断）：complete＝root/assignee worker；deliver/reverify/wait/nudge/escalate＝root/任务 owner dispatcher；除 nudge/escalate 外 expected_version 必填 int（乐观 CAS）；wait_on 可选 null（清除登记）；deliver 的 base/reason 可选（non_ff 须携带 base 40hex）。
- stale review/handoff：交付前当前 head/base 的 passed 证明被外部新组合 run superseded→409 state_conflict fail-closed 零外发（attest pinned 后重入恢复）；deliver 的 commit 与在案 handoff 不符→409 state_conflict 零状态改写（stale 确认拒绝）；complete result 与持久 completion_result 不符→409。
