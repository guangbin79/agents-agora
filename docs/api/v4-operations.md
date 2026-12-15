# Agora API v4 运维面（生成文档）

> 由 `agorad.api.catalog.render_operations_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「P3 运维边界语义」为静态规范段（非目录生成）。

## 版本

- api_version: 4；catalog_version: 16（每次注册 +1，单调）
- content_hash: 293c03e699e5e6a540ab5aa5f10f6f55ff1782f4447379fff4accee784e34149

## 信封（静态规范）

- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。
- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。

## 动作表

| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| artifact.get | root, dispatcher, worker | own | artifact | False（可省） | False | False | artifact_id | artifact_id:string（必填）；tail_bytes:integer（可选） |
| artifact.list | root, dispatcher, worker | own | artifact | False（可省） | False | False | （无） | task_id:string（可选）；phase:string（可选）；result:string（可选）；page_token:string（可选）；limit:integer（可选） |
| event.list | root, dispatcher, worker | own | event | False（可省） | False | False | （无） | task_id:string（可选）；actor:string（可选）；kind:string（可选）；cursor:integer（可选）；limit:integer（可选） |
| event.report | root, dispatcher, worker | own | event | True（operation_id 必填） | False | False | kind, body | kind:string（必填）；body:string（必填）；task_id:string（可选）；metadata:object（可选） |
| ledger.export | root | own | ledger | True（operation_id 必填） | False | False | expected_head, out | expected_head:string（必填）；out:string（必填） |
| ledger.get | root, dispatcher, worker | own | ledger | False（可省） | False | False | （无） | （无参数） |
| ledger.rollback | root | own | ledger | True（operation_id 必填） | False | False | expected_head, new_home | expected_head:string（必填）；new_home:string（必填） |
| ledger.switch | root | own | ledger | True（operation_id 必填） | False | False | expected_head, new_home | expected_head:string（必填）；new_home:string（必填） |
| repo.get | root, dispatcher, worker | own | repo | False（可省） | False | False | path | path:string（必填） |
| repo.list | root, dispatcher, worker | own | repo | False（可省） | False | False | （无） | page_token:string（可选）；limit:integer（可选） |
| repo.set_dormant | root | own | repo | True（operation_id 必填） | False | False | path, dormant, expected_version | path:string（必填）；dormant:boolean（必填）；expected_version:integer（必填） |
| system.set_enforce | root | own | system | True（operation_id 必填） | False | False | on, expected_version | on:boolean（必填）；expected_version:integer（必填） |
| wiki.delete | root, dispatcher, worker | own | wiki | True（operation_id 必填） | False | False | path, expected_version | path:string（必填）；expected_version:integer（必填） |
| wiki.get | root, dispatcher, worker | own | wiki | False（可省） | False | False | path | path:string（必填） |
| wiki.list | root, dispatcher, worker | own | wiki | False（可省） | False | False | （无） | prefix:string（可选）；page_token:string（可选）；limit:integer（可选） |
| wiki.write | root, dispatcher, worker | own | wiki | True（operation_id 必填） | False | False | path, mode, content, expected_version | path:string（必填）；mode:string（必填）；content:string（必填）；expected_version:integer（必填） |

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

## P3 运维边界语义（静态规范）

- wiki 版本化 CAS（Req: F371）：write 必填 mode=create|replace|append（未知 mode invalid_argument，handler 同服务面分发）＋required int expected_version（bool 拒；create 仅零版本 ev=0，replace/append 用当前版本，tombstone 版本即重建路径）；delete＝下一版本 tombstone（content=""、hash 空串摘要）不物理抹史；content_sha256 服务端算；同 op 重放首结果；get 缺席/已删 not_found，list 排 tombstone id 升序 keyset（token=末 id wp-16hex）prefix 归一化过滤 limit 1..50；读全角色无 scope。
- wiki 权限（守卫先于状态判定——Req: F378 加固不泄漏 absent/deleted）：保护段 tasks/knowledge/system 全角色禁写删（含 root，仅服务内部 write_service_owned 可入且无 service delete）；worker 写删仅 handoff/ 内；root/dispatcher 公共段；wiki/tasks 是可重建导出物永非任务真源。
- repo（Req: F372）：get/list 为服务内部读——服务无 actor/role 参数，transport 仅鉴权后直调不在传输面造 scope；get 缺记录 null 不抛 not_found；list＝registry ∪ 任务 project_dir 并集每行恰 path/dormant/active_tasks 三键，(path,id) 升序 keyset（token=末行 path）；set_dormant root-only＋required int expected_version（CAS 漂移 409），同值/缺记录 set false 零写零 bump 仅审计；休眠位精确 canonical 路径匹配，worktree 不继承主仓。
- artifact（Req: F373）：仅收格式校验 art-16hex（路径/目录名一律 invalid_argument）；get 可带 tail_bytes（int 0..1MiB bool 拒，缺省 65536）读 output.log 尾部，0＝仅 metadata；metadata/tail 双层脱敏（键删除＋值级 scrub）；未知 id/foreign/scope 外/meta 损形同形 null（不漏存在性）；list 过滤先于分页 (task_id,relative_run_dir) 升序 keyset，anomalies 独立不混 items 不阻断；除 meta.json/output.log 零文件读取，meta.json 超 1MiB 读前体积闸零读记账（Req: F378 加固——get/list 同闸 tail 不受影响）。
- event（Req: F375）：list 只读 scope 单源复用 task 可见性（task_id=None 事件非 root 不可见），task/actor/kind 过滤→sequence keyset（cursor 非负 int）limit 1..50；report mutation=True 仅 operation_id 无 expected_version——actor 恒取认证 principal 防伪，kind 限机器词表 gate_deny|auth_denied|plugin_error（限流 60/min per principal+kind，拒 unavailable），携 task_id 须在 scope；业务事件 record_internal 不入目录（服务内部通道）。
- ledger（Req: F376）：get 全角色只读缓存快照（backend/schema_version/head/view_lag，view_lag 非 dict→None 禁伪造 0）；export/switch/rollback root-only mutation=True 仅 operation_id——绑定 expected_head（40 位小写 hex）不借用 expected_version：漂移 409 version_conflict；export dest=<out>/<operation_id> 已在走清单锚恢复不重备；switch 互换前 fresh 探锚、互换后审计落新账＋重锚 rollback 清单，自指 new_home（resolve==home）invalid_argument 零 manifest/零 FS/零 operation（Req: F378 加固）；filesystem 先于审计的崩窗经 manifest 证据采纳不盲重执行；rollback 只能回退已完成的 switch。
- system.set_enforce（Req: F377）：root-only、on 严格 bool、required int expected_version（CAS 漂移 409；同值含缺记录 set false 零写零 bump 仅审计；异值 v+1 且 enforce.version==config_version 同计数器）；system.status（完整 P3 16 键形状）留身份面不入本文档；doctor 只纯组合诊断读面零持久状态。
