# Agora API v4 mailbox 面（生成文档）

> 由 `agorad.api.catalog.render_message_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「message 通道与游标语义」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 5（每次注册 +1，单调）
- content_hash: c34dd9a8b99315f212e353b1756f99b230ff9c9df2beae904e5f6a0784c22c26

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| message.ack | root, dispatcher, worker | own | message | True（operation_id 必填） | False | False | through_sequence, expected_cursor_version | through_sequence:integer（必填）；expected_cursor_version:integer（必填） |
| message.create | root, dispatcher, worker | own | message | True（operation_id 必填） | False | False | channel, kind, body | channel:string（必填）；kind:string（必填）；body:string（必填）；tag:string（可选）；task_id:string（可选）；to_principal_id:string（可选）；repo:string（可选） |
| message.get | root, dispatcher, worker | own | message | False（可省） | False | False | message_id | message_id:string（必填） |
| message.list | root, dispatcher, worker | own | message | False（可省） | False | False | （无） | channel:string（可选）；kind:string（可选）；tag:string（可选）；task_id:string（可选）；repo:string（可选）；from_principal_id:string（可选）；to_principal_id:string（可选）；page_token:integer（可选）；limit:integer（可选）；latest:boolean（可选） |
| message.pull | root, dispatcher, worker | own | message | False（可省） | False | False | （无） | limit:integer（可选） |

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

## message 通道与游标语义（静态规范）

- 通道 ACL（create 写面）：task＝链边 owner/assignee 互发＋root 任意任务＋同 group 跨链仅 note/question；direct＝root/dispatcher 互发（携 task_id 须绑 task.owner）；peer＝worker 同仓广播（repo 由在任 assignee 任务推导，同仓共享读）；staff＝root/dispatcher 显式 repo 广播；system channel 与系统 kind 用户一律 403 unauthorized（伪造拒绝）。
- 通道×kind：task＝note/question/answer；direct＝note/question/answer/coord；peer/staff＝note。body 上限 task/direct 2000、peer/staff 500；tag 限 claim/fail/fact。
- 读面 scope（get/list）：root 全量；dispatcher 任务 own＋parent/after 后代闭包＋direct to/from self＋staff；worker 任务 assignee/直接 own＋direct to/from self＋同仓 peer；scope 外不返回——message.get 缺席或 foreign 一律 HTTP 200＋ok=true、result=null（不是 404，不漏存在性）。
- pull/ack 游标：pull＝个人 inbox 只读投影（task/direct/system to=self 且 sequence>last_ack_sequence 升序，limit 1..50，peer/staff 不入，零写零 operation）；cursor 按 principal 键而非 session——换 session/rebind/进程重启游标保持；ack＝单调游标 CAS（expected_cursor_version 漂移 409 version_conflict、未来号/跳号空洞 400 invalid_argument、同 operation 重放幂等）；响应丢失重拉一致（duplicate_possible）。
- 保留策略：仅 peer/staff 过期——created_at_ms<now-30 天或每 (repo, channel) 超最新 200 条淘汰，以 expired_at_ms 墓碑写独立对象族（原文零改写，task/direct/system 永不过期）；维护仅服务层不入 HTTP/MCP 面，get/list 过期过滤在 application 层，二次维护零新增墓碑。
