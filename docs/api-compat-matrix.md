# API 兼容矩阵——下游消费方 × agora 调用面

盘点 2026-12-19（任务 ag-ce2e42，只读扫描）。扫描对象：`/home/guangbin/coding-gates` @ 376c371592be81f781951e9f17438e2a3f419bd9（2026-12-18）、`/home/guangbin/issue-agent` @ 92f96e454d606d30bb8a855748378786fe15a583（2026-12-18）。判定基线：⑧＝MCP 旧名退役（HTTP 面保留）；②＝路由收敛（legacy 裸路径→/v3 正名）。服务端别名单源：`agorad/contracts.py:364` `LEGACY_TO_V3 = {reverify→task_reverify, post→message_post, check_mail→message_pull}`；legacy 面＝16 路由（3 旧名＋13 同名，`agorad/adapter.py:25-28`）＋无鉴权面 cred_for_sid 等（`agorad/serverv3.py:225-250`）。

## coding-gates——零程序化消费

| 调用面 | 命中 | 判定 |
|---|---|---|
| MCP 工具名 | 全仓 `mcp__agora__`／旧名三件零命中 | ⑧ 无影响 |
| HTTP 路由 | 无 /v3 或 legacy 路由调用 | ② 无影响 |
| CLI 动词 | 无 agora CLI 调用 | 无影响 |
| 凭据发现 | 不读 service.json/root.token，无 token 环境变量 | 无影响 |

引用 agora 处均为文档/注释级，非 API 调用：`ocr-queue-gate/ocr-queue-gate.ts:3`（僵态梯注释）；`review-loop/e2e/review-loop-e2e.sh:544-545,732`（e2e 沙箱**剥离** agora MCP——反向排除）；`goal-gate/opencode/SKILL.md:18-19,28`（引 agora-dispatch/agora-dispatch-gate skill，文档级组合）；`README.md:9,33`（仓链接＋F111 契约描述）。概念耦合一条（方向相反，非消费）：review-loop 产 `.review-loop/.last-reviewed`＋`.review-base`（`review-loop/module/review-loop.md:61`），由 agora done 门（F111）读取——agora 依赖 gates 的输出，gates 不调 agora。

## issue-agent——HTTP 单通道重度消费

消费形态：`agora_client.py` 服务发现（`<home>/.agora/service.json` 端口＋`root.token`，`agora_client.py:3-5,93-111`）→ `http://127.0.0.1:<port>`＋裸路径 POST＋`X-Agora-Token` 头（`:147-153`）；root 牌经 `/cred_for_sid` 换 dispatcher 牌进程内缓存（`:121-136`）。全部 13 条路由走 legacy 面（裸路径无 /v3 前缀）。MCP 工具名两仓零命中；CLI 零 subprocess 调用（`DEPLOY.md:218` 仅 curl /doctor 自检示例）。

| legacy 路由 | v3 正名 | 客户端证据（agora_client.py） | 业务调用点 | ⑧ | ② |
|---|---|---|---|---|---|
| /post | message_post | :287 | agora_monitor.py:677、orchestrator.py:1553 | 无影响（HTTP 保留） | **受影响** |
| /check_mail | message_pull | :293（message_pull 包装） | agora_monitor.py:1604 | 无影响 | **受影响** |
| /reverify | task_reverify | :284 | agora_monitor.py:1084 | 无影响 | **受影响** |
| /board | 同名 | :271 | agora_monitor.py:1532、orchestrator.py:1427,1594,1612,1667、health_digest.py:183 | 无影响 | **受影响** |
| /doctor | 同名 | :308 | orchestrator.py:1767、health_digest.py:179、DEPLOY.md:218 | 无影响 | **受影响** |
| /wiki_write | 同名 | :305 | orchestrator.py:1361 | 无影响 | **受影响** |
| /task_create | 同名 | :231 | orchestrator.py:1875 | 无影响 | **受影响** |
| /task_dispatch | 同名 | :239 | orchestrator.py:1321,1475、agora_monitor.py:782 | 无影响 | **受影响** |
| /task_update | 同名 | :245,253 | orchestrator.py（root 牌直连变体 :248-253） | 无影响 | **受影响** |
| /task_nudge | 同名 | :259 | agora_monitor.py:757 | 无影响 | **受影响** |
| /task_cancel | 同名 | :268 | orchestrator.py:1477,1623,1626,1695 | 无影响 | **受影响** |
| /task_deliver | 同名 | :278 | external_branch 交付通道（tests/test_agora_client.py:192） | 无影响 | **受影响** |
| /cred_for_sid | 同名 | :125 | 插件拉取面先于鉴权（serverv3.py:229） | 无影响 | **受影响** |

凭据发现：service.json（端口）＋root.token 双形（v2 明文／v3 authsvc JSON `{"token":...}`，F160；`agora_client.py:41-57,102-110`）；`health_digest.py:162` 复用 `parse_root_token` 同读；无 token 环境变量（`AGORA_HOME` 仅 `DEPLOY.md:218` 运维文档引用）。反向契约一条：`agora-review-audit`（bash）由 agora 门注入 `AGORA_REVIEW_BASE` 执行（脚本头 :6-11）——agora 调 issue-agent 的脚本，方向相反，不受 ⑧/② 影响。

## 判定

1. **旧名 MCP 零依赖**：两仓 `mcp__agora__` 前缀与 post/check_mail/reverify 的 MCP 名调用零命中（全量 grep，含源码/配置/脚本/测试）→ **⑧ MCP 旧名退役可删**，不破任何下游。
2. **旧名 HTTP 裸路径有真实依赖**：issue-agent 全部 13 条路由走 legacy 裸路径面（客户端＋monitor＋orchestrator＋health_digest＋tests），其中 /post、/check_mail、/reverify 是旧名三件的 HTTP 形 → **② 路由收敛受影响面＝上表 13 条**；收敛须保留 legacy 面或先迁移 issue-agent 改打 `/v3/<正名>`，删任一裸路径即断 issue-agent 全链（建单/派发/收件/交付/门审回排）。

## Wiki 页写语义——CAS、原子追加与路径规则

（自 README「工作原理」节收编的调用面语义，供下游消费方对照。）`$AGORA_HOME/wiki/` 下的 wiki 页（`tasks/` 服务独占前缀之外）经 `wiki_write`/`wiki_read` 开放。缺省写＝整页覆写；`mode:"append"`＝服务端原子追加（存储写锁内读-拼-写，原文无尾换行先补 `\n`）；`wiki_read` 返回页文本与 `hash`（sha256）——作 `expected_hash` 回传即得 CAS 防覆写：不匹配 409 拒写并回实况哈希，页面零改动（F180）。客户端「整页读→拼→写回」竞态（F106 事故形态）由服务端收口。wiki_write 的 path 以 wiki 根为基——勿带 `wiki/` 前缀（此类写被服务端拒收；带前缀会双层嵌套落 `wiki/wiki/`，F219）。
