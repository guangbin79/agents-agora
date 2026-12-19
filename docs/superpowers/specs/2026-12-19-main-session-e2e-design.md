# 主会话驱动 e2e 测试矩阵设计（真 LLM 主会话＋跨项目派发）

> 2026-12-19。需求源头：用户提出「建立完整测试用例，包括跨项目测试用例，
> 实际驱动 agent 采用主会话方式完成各种派发任务测试」。

## 意图与 why

现状 v3 真机 e2e（`tests/e2e/v3_git_real_oc.py`＝F213 载体，`t3_chain.sh`）
全是**脚本扮 dispatcher 直打 agorad HTTP**——主会话这一层（真人目标→主
会话用 agora MCP 自主拆解、建单、派发、等待、收结果）零覆盖；跨项目矩阵
（v2 时代 `multi_instance_delivery.py` 9 场景 F94-F110）随 v2 删除后未移植。
本设计补这两块：真 LLM 主会话驱动核心链＋脚本驱动补齐长尾矩阵。

## 目标

1. **真 LLM 主会话驱动 e2e**（新文件 `tests/e2e/main_session_oc.py`）：
   沙箱内真 opencode serve 挂 agora MCP，脚本经 opencode API 建主会话
   （POST /api/session，cwd 绑工作区）＋发自然语言目标（POST
   /api/session/{sid}/prompt），主会话自己调 MCP 工具完成派发全链。
   场景：
   - **M1 单仓全链**：主会话派一单（建文件＋commit）→ worker 真作业 →
     门绿 merge → closed；断言 journal 事件族＋git 事实（commit 在 main）；
     transcript 仅诊断留档不作断言（服务侧事实足证）。
   - **M2 跨项目双仓**：repoA＋repoB，目标明示「各派一单，两单都 closed
     后汇总」；断言两单各自 closed＋两仓 git 事实。跨项目核心场景。
   - **M3 审批闭环**（builder Q4 修正：approval_request 要求任务已派发，
     approvalsvc.py:294-297 未派发 409）：主会话建单→派发（idle worker
     目标，仿 F213 S4）→ approval_request 挂起 → WAKE → 主会话自己
     approval_reply 批准 → approval_decided 落账（approval 工具在 MCP 面，
     contracts.py:224/242）。
   - **M4 自派自消**：主会话派单后 task_cancel 自己的单；断言 cancelled
     ＋worker kind=cancel 通知。
2. **脚本驱动矩阵补齐**（新文件 `tests/e2e/matrix_v3_oc.py`，脚本扮
   dispatcher，worker 真模型——F202 计划内移植）：
   - **X1 多实例同仓**（F96）：两单同仓并发派发，仓级交付锁下双双 merged
     不互删。
   - **X2 client_key 幂等**（F95）：同 client_key 重复建单 → 单 worker。
   - **X3 external_branch handoff**（builder Q2 修正：F110 已废除 base
     轮转重排，tasksvc.py:1275-1287 现语义 non_ff 永不重排）拆两支：
     X3a delivered 全链——external_branch 建单 → 门绿 awaiting_external →
     task_deliver delivered → merged → closed；X3b non_ff 终局面——
     携非祖先 base 确认 → failed/diverged → blocked 终态（零重排零
     verify）；祖先 base → 409 conflict 零状态改写一并断言。
   - **X4 cancel 族**：busy 拒取消＋force 强杀收尾。

## 非目标 / 反目标

- 非目标：CI 集成、多机、模型输出质量评审、新服务端能力。
- 反目标：断言依赖模型自述（沿用 t3/F213 铁律：状态驱动收敛＋服务侧/git
  事实）；为跑得快缩短生产阈（僵死梯真时钟语义不复制——F213 S3 已覆盖）。

## 约束

- 凭据纪律同 F213：宿主凭据仅入沙箱 XDG，无凭据 SKIP exit 3；禁打印禁落
  报告。
- 隔离同 F213：沙箱 HOME/XDG/AGORA_HOME 全独立，绝不触本机会话与生产
  plaza。
- 成本：M 组真模型双层 ≈40-60min；X 组 ≈30-45min。逐段隔离：单场景失败
  留痕续跑，报告增量落盘（F213 同法）。
- 需求纪律：立 Req 条目（**F443** 主会话驱动 e2e＋**F444** 矩阵补齐；
  F309 空号但游离于 F442 头部之外不取，F310/F311 已占），测试带 `Req:`
  锚，先红后绿。

## 方案取舍（已与用户对齐，选 C）

- A 全真（每场景真主会话）：保真最高但全矩阵小时级、主会话自主性引入
  不稳定——弃。
- B 脚本走 MCP 面：快而稳但「主会话方式」只剩协议层，不测自主拆解——弃。
- **C 分层（选定）**：M1-M4 真主会话驱动，X1-X4 脚本驱动骨架。保真花在
  刀刃，覆盖靠确定性。

## 实现要点

- **复用 scaffolding**：`matrix_v3_oc.py` 与 `main_session_oc.py` 均
  `import v3_git_real_oc`（同目录，module-level 仅常量＋类定义，
  `__main__` guard 安全）复用 `E2E` 类 boot/cleanup、`http/git/wait_state/
  wait_event/stage` 全套。
- **主会话驱动机制**：boot_oc 后 `POST /api/session`（cwd 绑 `work/`）
  建 M 会话 → prompt 发窄化目标（goal 即指令，含明确「用 agora MCP 的
  task_create/task_dispatch/…完成」引导行）→ 轮询会话 idle＋服务侧状态
  收敛双闸。tool 调用面经 session transcript API 仅作诊断留档，不作断言
  依赖（服务侧事实足证主会话驱动——目标只有主会话知道）。
- **断言基线**：journal 事件族（dispatched/done/merged/closed、approval_*、
  cancelled）＋git 事实（merge-base is-ancestor）＋board delivery 投影。
- **留档**：报告目录恒保留（`*_out/`），失败现场可查；绿后清沙箱。

## 留给 builder

1. ~~F309/F310 编号占用核对~~——已定 F443/F444（F310/F311 已占）。
2. ~~M3 WAKE 沙箱可达性~~——builder 判读 WAKE 注入应可达，回退方案保留
   为保险非必需。
3. ~~opencode 会话 idle 判定~~——探针实证 GET /session/active，
   absent=idle，与设计一致。

## builder check 回填（2026-12-19，四问全收敛，无用户分叉）

- **Q1 boot 缺 AGORA_HOME（阻塞 M 组）**：`boot_oc` 的 serve 进程 env 缺
  `AGORA_HOME` → 插件 agoraHome 解析错 → 主会话换不到 dispatcher 牌 →
  MCP 全 -32001。**裁定（我的 call）**：共享根因修——`v3_git_real_oc.py`
  boot_oc 补一行 `AGORA_HOME=str(self.plaza)`（F213 worker 靠 BOOT 注入
  不受影响），修后重跑 S1-S4 作无回归证据。不采用子类复制 boot（重复
  ~40 行且分叉 boot 逻辑）。注意 pullEnforce 将从 unreachable→读真值
  false，S 组断言须核对无翻转。
- **Q2 M1/M2 等待模式**：`task_wait` 需 waiter 有任务行且 running——主
  会话无任务行不可用。**裁定（我的 call）**：走生产真实形态＝派发后主
  会话结束回合，门尾 merged/closed 通知经 dispatcher_sid 注入拍醒
  （gatedelivery.py:797/853）；驱动脚本轮询服务侧收敛，idle 轮询容忍
  多次 idle→wake→idle 循环（首个 idle 不锁结果）；目标文案明示「派发后
  等通知，收到 merged 通知后再汇报」。
- **Q3 报告目录互踩**：`E2E.OUT` 为模块常量——两个新套件入口处覆写各自
  报告目录（`main_session_out/`、`matrix_v3_out/`），不动 F213 载体。
- **Q4 X4 busy 拒取消时序**：busy 拒＝HTTP 200＋reason=worker_busy＋
  cancel_rejected_busy 事件（tasksvc.py:80 实名，非错误），仅 worker 回合
  中触发。**裁定（我的 call）**：
  busy 腿以 worker 首条 note 为开工证据立即无 force cancel（F213 S3 模式），
  断言容忍时序差（busy 证据在案或腿跳过并留痕），force 腿确定性强杀收尾。
