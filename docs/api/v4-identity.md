# Agora API v4 身份面（生成文档）

> 由 `agorad.api.catalog.render_identity_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「pointer/token 生命周期」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 10（每次注册 +1，单调）
- content_hash: 2b7edbff3880893c04a32db25898fe0512a7026087565c662267354ce9e2a7c5

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| credential.get | root, dispatcher, worker | own | credential | False（可省） | False | False | principal_id, session_id | principal_id:string（必填）；session_id:string|null（必填） |
| credential.issue | root | global | credential | True（operation_id 必填） | False | False | role | role:string（必填）；principal_id:string|null（可选）；session_id:string|null（可选） |
| credential.list | root, dispatcher, worker | own | credential | False（可省） | False | False | （无） | principal_id:string|null（可选） |
| credential.rotate_root | root | global | credential | True（operation_id 必填） | False | False | （无） | （无参数） |
| session.bind | root, dispatcher, worker | own | session | True（operation_id 必填） | False | False | principal_id, session_id, expected_binding_version, pointer_file | principal_id:string（必填）；session_id:string（必填）；expected_binding_version:integer（必填）；pointer_file:string（必填） |
| session.get | root, dispatcher, worker | own | session | False（可省） | False | False | principal_id | principal_id:string（必填） |
| session.heartbeat | root, dispatcher, worker | own | session | False（可省） | True | False | （无） | （无参数） |
| session.list | root, dispatcher, worker | own | session | False（可省） | False | False | （无） | principal_id:string|null（可选） |
| session.revoke | root, dispatcher, worker | own | session | True（operation_id 必填） | False | False | principal_id | principal_id:string（必填）；session_id:string|null（可选） |
| system.status | root, dispatcher, worker | global | system | False（可省） | False | False | （无） | （无参数） |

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

## pointer/token 生命周期（静态规范）

- 签发（credential.issue/内部 create_worker_identity）在 home 的 `s<token_sha256[:16]>` 摘要目录写 `credential.json`（pointer）与 `credential.token`（token 明文，0600）；pointer 一次性消费。
- session.bind 持 pointer 先做摘要对账（无 live credential 或摘要不符一律 state_conflict 且指针保留，可重试），提交后 consume（删指针、token 文件保留）；重放零文件读；换绑经探活闸（目标 session 须 alive、旧号须不 alive），同事务删旧 credential（旧 token 即刻失效）；消费失败不回滚（pointer_consumed=False，重放安全）。
- revoke/rotate_root 撤销 credential 并清理 secret 目录；rotate 只换签发者本人，其他 root 不受影响。token 明文只存在于 token 文件：任何 HTTP/MCP 响应与 journal blob 零 token 明文、零摘要键。
