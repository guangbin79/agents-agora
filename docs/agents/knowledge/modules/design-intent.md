# Design Intent（先读这个）

> 目的：让 agent 第一遍阅读就拿到设计结论，而不是每次从代码逆向。动机：2026-12 两篇外部 AI 评测暴露三类首读失败——信任模型被当多租户误读、架构结论靠逆向工程重付、F 编号被当设计术语。本文把这三个结论前置。

## 心智模型（3 行）

- LLM 握方向盘，机器握刹车：编排决策留在主会话，验证执行归 agorad 服务——worker 无法自报测试结果。
- 状态权威是只追加 git journal（`state/journal.git`，gitstore.py），`$AGORA_HOME/view/` 只是派生只读视图。
- 验证门＝服务在任务 worktree 真跑 verify → detached 集成树试合并复跑 → 两次全绿才 CAS ff-only 推进目标支。

## 定位与信任模型（防误读）

- **单机内核**：同一用户、同一台机器。写闸/会话牌/仅回环端点防的是智能体幻觉与误操作，不是恶意进程——README Safety Model 的 "accepted risks" 是如实声明而非待办。把它当多租户系统评审安全边界是错位的；多用户隔离、跨机协作不在目标面内。
- **类比 docker 单机引擎**：内核语义为节点化预留了路（见下节），但同步/发现层尚未编写——是未写的下一层，不是架构缺陷。
- 生态薄弱（低 star/单人开发/F 编号满篇）是成熟度问题，不是设计问题。

## 分层地图（首次阅读顺序）

1. `agorad/serverv3.py` —— HTTP/MCP 面与路由（入口）
2. `agorad/tasksvc.py` · `gateverify.py` · `gatedelivery.py` —— 任务服务与两道闸体（verify 门/交付门）
3. `agorad/gitstore.py` —— journal 引擎（UoW、CAS update-ref、启动 fail-closed 重放）
4. `agorad/verify_hygiene.py` —— F99/F123 命令预检（词法＋`/bin/sh -n`，只解析不执行）
5. `agorad/access/` —— opencode API 客户端与账本存储
6. `agora-plugin/` —— opencode 会话插件：写闸＋凭据引导（worker 编辑钉在任务 worktree）
7. `dsh-shim/` · `pi-shim/` —— 容器化 worker harness（docker）
8. `agora_mcp.py` · `board_tui.py` · `skills/` —— 主会话 MCP 工具面/看板/skills

## F 编号（不阻塞阅读）

- `F###` ＝ `docs/reqs/` 需求号（索引 `docs/reqs/opencode-agora.md`；服务端经 `task_create(execution.req_id=...)` 发号去重）。
- 是可追溯性标记不是设计术语；只想理解设计可整段跳过。

## 内核已预留的节点化抽象（分布式评审对照面）

- **journal 可复制权威**：append-only、可 push/pull、启动重放校验——天然可同步状态源；但节点间权威仲裁（Raft/leader election）未定义。
- **三级凭据**：root 绑 daemon 身份、dispatcher/worker 会话牌角色矩阵——跨节点委托链未做。
- **交付握手**：`external_branch` ＋ `done`/`awaiting_external` ＋ `task_deliver` 确认——即节点间交付协议原型；当前对端是外部派发方（人或脚本），无节点注册/心跳/能力宣告。
- **多实例并发**：F96 实例属主 env 命名＋仓级交付锁（flock，git common dir）＋CAS ff-only 推进——同仓多实例线性化已具备，是共享仓多节点的前置条件。
