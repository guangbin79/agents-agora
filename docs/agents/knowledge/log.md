# Knowledge Log

## [2026-11-10] ingest | knowledge-index
- Added F70 stalled worker self-check prompt to architecture decisions.
## [2026-11-11] ingest | knowledge-index
- Added F73 board manual worker prompt to architecture decisions.
## [2026-11-11] ingest | agora-dispatch-routing
- 记录 F75 CLI 派发错址修复与补交语义
- Types: Decision/Bug
## [2026-11-12] ingest | stability-performance
- 记录 F84-F93 写闸双路径、凭据/消息并发、账本热读缓存与 e2e 裸拉 MCP 的 HOME 沙箱坑位
- Types: Decision/Bug/Strategy
## [2026-11-12] ingest | knowledge-index
- 记录 F97 根级未跟踪隐藏目录自动豁免边界与名册/clean-ignore 通道分工
- Types: Decision
## [2026-11-12] ingest | knowledge-index
- Added F99 verify command hygiene gate to architecture decisions.
- Types: Decision
## [2026-11-13] ingest | knowledge-index
- Added delivery-authority split (F98/F100/F101/F102): remote authority with origin, local CAS authority without origin, external dispatcher authority for external_branch, instance-owned cleanup; e2e proof at tests/e2e/multi_instance_delivery.py.
- Types: Decision
## [2026-11-13] ingest | knowledge-index
- Added F104 CLI cancel root channel: dispatcher-card cross-pool cancel denied by design (ownership invariant); operator channel is agora cancel <tid> [--force] with exit 0/1/2 contract; CLI becomes dispatch/cancel dual write surface.
- Types: Decision
## [2026-11-21] ingest | knowledge-index
- Added F147 GitStore vertical slice (bare journal, UoW overlay+CAS single commit, canonical immutable objects, fail-closed replay, verb allowlist confinement) and F148 main cherry-pick linear integration to architecture decisions.
- Types: Decision
## [2026-11-23] ingest | knowledge-index
- Added BOOT pinned-command dual criteria (ag-345dcb): channel availability (mcp-shell whitelist vs native shell) and ownership-scope consistency (host-global pgrep vs env-local ownership) for self-check command examples in BOOT discipline text; reinject short-boot coverage gap noted.
- Types: Strategy/Bug
## [2026-11-29] ingest | multi-harness
- 全弧归档 F176-F191 十单（ag-c224b0，Req: F195）：modules/multi-harness.md 新页（三段式落地法/共享核心契约/双桥先例/容器配方/坑位八条）＋index 模块列表登记——素材逐字引用 19 处
- Types: Decision/Strategy/Bug/Module Info
## [2026-11-29] ingest | knowledge-index
- Added F222 default deliverable single-point service derivation: contracts drops edge default (absent=None→managed at tasksvc, F94), two faces converge, adapter compensation hack removed; lessons: wrong "v2 语义" comment silently swallows delivery (ag-75f78a/F220), edge-forced default false-trips worker matrix (403); client_key cross-version 409 note.
- Types: Decision/Bug
## [2026-11-30] ingest | session-lifecycle
- 会话生命周期弧线归档（Req: F233，ag-510835）：modules/session-lifecycle.md 新页——三段式（机制层判据直可复用/判例逐字引 20 处/复用点），覆盖四杀弹道、八误报三查取证法、40min 慢恢复时序图、F232 自被误报闭环例；index 模块列表登记
- Types: Decision/Strategy/Bug/Module Info

## [2026-11-30] ingest | ag-419ad3
- 关键模式新增「聚合计数与逐条过滤必须同源单点」：board_tui 失败桶口径漂移修复（272cdb9）提炼——计数/过滤双路径改口径必两侧同 diff，探针须 base 红判别
- Types: Bug/Strategy

## [2026-12-01] ingest | installer
- installer 知识页新建（ag-3ee03d 沉淀，18e7e63）：agorad 生命周期 v2（service 不入自启＋path 监听 service.json 拉起）、守卫三则（service 不覆盖/agorad.env 旋钮模板不覆盖〔承袭 a0a8133〕/二装幂等）、bash 套件复合断言 grep 结构锚判别力、F218 legacy 分支保留裁定；index 模块行登记＋session-lifecycle See also
- Types: Decision/Strategy

## [2026-12-02] ingest | session-lifecycle
- F239 zombie 残值保底（probe→anchor→note）＋门端环境不对称教训（AGORA_MAIL_TERMINAL 泄漏→测试气密钉）落 session-lifecycle §5；索引架构决策补一行
- Types: Decision/Bug Experience

## [2026-12-05] ingest | dispatcher-orch-cli
- 编排计划助手九单归档（Req: F251，ag-9f9642）：modules/dispatcher-orch-cli.md 新页——机制（orch 族零写账本／apply 顶层唯一建单入口＋after 回读核对／briefing 只读／关系三值失败语义／幂等键＋after 建后不可补／输出预算 60 行 6000 字节）、架构决策（路线 A＋设计 §10＋实现后修订）、失败经验六条（F249/F250/F248/F111 出处）、运维要点（部署重跑 install.sh／apply 仓解析／模型提醒依据 doctor.models）；index 架构决策登记一行；设计文档同步实现后对齐（状态行＋§5.2/5.3/5.5/5.6/5.7/5.9/5.13 标注＋文末「实现后修订（F249–F250）」小节）
- Types: Decision/Bug/Module Info
## [2026-12-06] ingest | dispatcher-orch-cli
- 测试桩线程泄漏（Req: F254 补记，修复见 Req: F253 提交 f722129）：`WikiStub` 只调 `server_close` 不调 `shutdown`，服务循环在已关闭端口上空转，全量测试由约 9 分钟涨到约 46 分钟；修法为 `close()` 三步加两道守卫；四条教训落 modules/dispatcher-orch-cli.md 失败经验第 7 条
- Types: Bug Experience

## [2026-12-10] ingest | interface-surfaces
- 接口审计收尾沉淀（Req: F273，ag-1e5497）：modules/interface-surfaces.md 新页——接口面清单（MCP 25 工具＝22 canonical＋3 别名、HTTP 三面、CLI 16 动词、TUI、插件与 shim、文件与配置面、能力可达矩阵）、正交/闭合/自洽三标尺取证法、Bug 经验 19 条（F259–F272＋F274/F276–F279，症状/根因/修法/预防）、决策 5 条（F259/F260/F264/F268/F271 派发方裁定）、低优先 13 条＋执行期缺口 5 条（以部署为生效前提）；index 冲突标记两处（12+1 工具面、维护者 enforce 通道）＋模块行登记；三个模块页加 See also
- Types: Module Info/Strategy/Bug Experience/Decision
- [2026-12-10] fix | interface-surfaces
- 断点续作「唤醒即被拒」烧预算退避递增落地（Req: F280，ag-aa2c9b）：healthsvc _resume_scan 续作账记注入时刻＋_progress_since 产出探针——注入后零成功产出的新错误尾不再重臂（尝试照算退避续走，仅前移错误尾；闩后零产出同样不重臂），有进展才重置预算回首档，耗尽销账落闩回落既有梯子；interface-surfaces.md 该缺口条目标注已修复（待部署生效）＋「生效前提」按派发方更正 x1b 改为已核实部署事实（18:57 重启，service.json started=18:57:46、载荷 mtime 18:57:36）
- Types: Bug Experience
- [2026-12-10] deploy | interface-surfaces
- 部署事实刷新（Req: F281，ag-9e8e7e）：「生效前提」追加 2026-12-10 23:38 部署事实三条（install.sh 23:36 退出 0；agorad 新进程 23:38:43 启动；来源＝service.json started 23:38:46＋载荷写入 23:36:13），F268/F270/F272/F279/F280 组 bullet 由「已合并主干、尚未部署」改为「已于 2026-12-10 23:38 部署生效」；执行期缺口第 1 条改「已由 F280 修复，已部署生效（2026-12-10 23:38）」
- Types: Module Info
- [2026-12-11] deploy | approvals
- 审批失配对照部署生效（Req: F282）：approvalsvc.check match=false 回 detail（tool 双名/键集/值不一致键名；值不回传防探针）＋四模式分流（registered_spec_missing/incoming_spec_malformed/task_mismatch/spec_mismatch）；插件 approvalDenyHint 渲染对照（旧服务回退原文案）；APPROVAL_HINT 点名 tool 须为工具真名（如 shell_execute）。install.sh 12:33 退出 0，agorad 新进程 12:33:14 启动（service.json pid 1270706），部署载荷含 _spec_diff，briefing/approval_check 面核验正常；重启窗口＝全池在飞 0（ag-894a48/ag-b447b9 出终态后）
- Types: Strategy

## [2026-12-11] ingest | interface-surfaces
- 接口二审弧知识沉淀（Req: F293，ag-f06939）：modules/interface-surfaces.md——页首刷 2026-12-11、面清单复核（MCP 25＝21 服务端＋sleep＋3 旧名、CLI 16 动词不变）、策略补「审计取证四件」、Bug 经验补四条（F285 after 链停链接线丢失／F286 愈合漏 todo／F287 doctor 读投影断链／F288 审批文案缺 task，各含症状根因修法预防＋Source）、未收口清单按「审计发现与处置对照」重写（已修写 F 号、低优先 13 条与二审遗留逐条保留、F285 链式取消裁定）、部署与推送事实标派发方实测；modules/dispatcher-orch-cli.md——失败经验补第 8 条（同仓并行 pkill 误伤门内 verify，F292）、运维要点补同仓串行过门看门狗超时条、关系语义行标 F285 恢复；knowledge-index.md——架构决策补二审弧一行、BOOT 钉死命令条旧覆盖缺口注标已收口（F292）、12+1 工具面标记口径复核、模块行两条更新
- Types: Module Info/Strategy/Bug Experience
## [2026-12-12] ingest | dispatch-decomposition
- Added dispatch decomposition rebalance module (Req: F308): single-layer flat dispatch, orch hard discipline with regress takeover line (F307), quick lane retired (F306), goal-writing restraint plus contract delegation, acceptance-command left shift (F294/F305), verify layering with read-only done closing; 443-task ledger evidence table and five lessons.
- Types: Decision/Strategy

## [2026-12-12] ingest | interface-surfaces
- 遗留项处置弧收尾沉淀（Req: F310，ag-44480f）：modules/interface-surfaces.md——页首刷 2026-12-12、面清单逐项更新（task_nudge 冻结三态 not_active、status 服务端判读、enforce/rotate-root 审计归会话、READ_HINT 指 message_pull、MCP 壳非对象 arguments 回 -32602、首派凭据指针 kind=credential、会话牌 30 天回收与插件缓存 1h 惰性逐出、unpublished 按（仓，分支，根派发方）聚合封顶 3 次）、未收口清单按编排单现状重写（第一档第二档已修标 F295–F300 号，余死代码 15 处＋审批死态死入口、重注入 BOOT 缺行、domain.py credential 注释过时与正交类备查）、Bug 经验补四条（F296 首派指针信封门不匹配／F298 缓存逐出丢环境位与抬权／F299 unpublished 逐任务刷屏／F300 改绑沿用旧 created_ms 误删活牌，各含症状根因修法预防＋Source）、生效前提补派发方实测部署事实（2026-12-12 05:43 push e78d479..199e8ef 24 提交、install.sh 载荷 199e8efe5eeb、agorad pid 95230 就绪、首次启动会话牌回收删 0 枚）；modules/dispatcher-orch-cli.md——失败经验补三条（paths 表漏列连带测试文件两次、created_ms 全写路径刷新核查与独立终审兜底、在飞需求号撞车处置四步）；knowledge-index.md——架构决策补遗留项处置弧一行、unpublished 逐任务升级描述标过时（F299）、模块行两条更新
- Types: Module Info/Bug Experience/Decision

## [2026-12-13] ingest | interface-surfaces
- API v4 P0 身份地基沉淀（Req: F325，ag-d86a40）：modules/interface-surfaces.md 新增「API v4 P0 身份地基」节——边界声明（P0 仅实现身份地基未接生产、task/plan/workflow 等后续能力未实现、v3 历史未收口项不由本弧收口）、八组实现事实（F313 canonical envelope/catalog／F314 principal/session 纯模型／F318 独立 root principal 牌／F317 UoW 内 operation 权威复核／F319 secret digest 目录／F320 pointer 读取与消费分离／F321/F322 bind 活性＋摘要复核／F323/F324 identity HTTP/MCP 薄接入）、Bug 经验五条（F316 created_at_ms 写入/重放同闸、F317 UoW 内二次查重、F319 store 版本与 secret 目录解耦、F322 锁内活性复核、F321/F323 首绑双证）；knowledge-index.md 架构决策补 P0 一行、interface-surfaces 模块行更新；tests/v4/test_p0_knowledge_f325.py 机械断言互锁（事实行要点＋代码落点存在性＋边界区分）
- Types: Module Info/Decision/Bug Experience

## [2026-12-13] ingest | interface-surfaces
- API v4 P1 task/mailbox ingest 沉淀（Req: F338，ag-5529c6）：modules/interface-surfaces.md 新增「API v4 P1 task/mailbox」节——边界声明（P0/P1 均未接生产、task/message 已实现而 plan/workflow/P2+ 未实现、v3 历史未收口项不由本弧收口）、task 实现事实七条（F326 纯 task 域模型／F327 全版本快照存储／F328 TaskService 创建读取更新内部派发／F329 update 与创建面同校验／F330 显式 start/cancel／F331 统一 TaskProjection＋history/diff／F332 task HTTP 8 动作与 v4-task.md 文档分流）、mailbox 实现事实五条（F333 全局 sequence＋cursor／F334 四通道 ACL／F335 纯 pull 与单调 ack／F336 独立墓碑保留族＋message HTTP 5 动作／F337 P1B 跨层契约与 v4-mailbox.md）、HTTP/MCP 23 动作单链叠加与文档分流专行、根因证据四条（F329 update 同校验、F328 auto req_id 锚点＋UoW 复核、F335 ack 快路径先于 execute、F336 墓碑独立族过滤分责）；P0 节边界行同步修正（task 已由 P1 实现仍未接生产）；knowledge-index.md 架构决策补 P1 一行＋P0 决策行同步修正＋interface-surfaces 模块行更新；tests/v4/test_p1_knowledge_f338.py 机械断言互锁（事实行要点＋根因证据＋边界区分＋P0 边界修正＋代码落点存在性＋23 动作计数）
- Types: Module Info/Decision/Bug Experience

## [2026-12-15] ingest | interface-surfaces
- API v4 P2 协作面＋P3 plan/read-model 知识沉淀（Req: F370，ag-2aaaa8）：modules/interface-surfaces.md 新增三节——P2 Workflow/Review/Completion/Collaboration（实现事实＋P2 终门证据 26 新传输测试/tests/v4 798/全量 Python 2606/bun 129，未接生产）、P3 Plan and Read Model（F366–F369 implemented：单 UoW 原子 apply/prepare_create 单源/identity 三元组/确定性 Kahn/strict 闭包/per-label op id 单射/update 重放序/纯投影 read model/task.list 统一形状＋peer 五键；F369 引 659a5a7＋115/904 证据）、P3 Operations Boundaries（planned, not yet implemented——wiki/artifact/event/ledger/system 边界＋68 动作终目标，不写成 implemented）；P0/P1 节「plan/workflow 未实现」两条过时边界行加 F370 标记；knowledge-index.md 架构决策补 P2/P3 两行＋模块行更新；tests/v4/test_p3_plan_contract.py 机械断言互锁（边界区分＋零 F369 planned 残留＋operations 保持 planned＋代码落点存在性）
- Types: Module Info/Decision/Bug Experience/Strategy

## [2026-12-15] ingest | interface-surfaces
- P3 运维出口知识落稿（Req: F378，ag-68daf0）：modules/interface-surfaces.md——P3 Plan and Read Model 节标 F366–F370 implemented（补 F370 transport 25949bc＋四门证据）；P3 Operations Boundaries 节 planned→implemented：F371–F377 服务事实逐条落稿（F375 迁号 F374→F375——add/add 撞号归无关 mail 改动，迁号后门证据随迁）、F378 三加固边界（wiki replace/append 守卫先于状态判定不泄漏 absent、artifact meta.json 1MiB st_size 读前闸、ledger.switch 自指 resolve==home invalid_argument 零 manifest/零 FS/零 operation）、F378 transport（P3OpsHttpV4 叠 16 动作、catalog 终态 68、status_provider 缺省 SystemService.status、repo.get/list 内部读不造 scope）与出口证据按真实结果更新；knowledge-index.md 架构决策 P3 行更新＋模块行更新；tests/v4/test_p3_operations_contract.py 机械断言互锁（ops 事实行＋迁号证据＋出口证据＋零 F37x planned 残留＋代码落点 68）
- Types: Module Info/Decision/Bug Experience/Strategy

## [2026-12-16] ingest | interface-surfaces
- P4A-4a task.dispatch 路由＋bind_pointer 缝知识落稿（Req: F382，ag-0bbf7f）：modules/interface-surfaces.md P3 Operations 节追加 2026-12-16 update——catalog 68→69（TaskHttpV4 叠加表 task.dispatch entry=workflow 不入 _TASK_SPECS、服务闸权威 root/task owner、重放同 run/键漂移 conflict、dispatch=None invalid_argument）＋IdentityService.bind_pointer 缝闭合（expected CAS＝现 binding 版本、operation_id 派生 pointer 摘要段防 canonical 死锁、_JoinUowStore join 单事务真件例 run succeeded）；assign worker-principal 存在闸为 dispatch 前置（fixture 预置，生产链归 identity effect 落户）；tests/v4/test_dispatch_transport.py 新建＋计数翻面清单在 docs/reqs/entries/F382.md（68→69/18→19/35→36/46→47/52→53/任务子集 8→9，tests/v4 外零文件）
- Types: Module Info/Decision/Bug Experience/Strategy

## [2026-12-16] ingest | dispatcher-orch-cli
- CLI 在线动词迁 v4 知识落稿（Req: F400，ag-58e6c9）：agora 在线动词全部改走 agorad.client_v4 动作（dispatch＝task.get 取 version→task.dispatch，自愈重试复用同一 operation_id 且跨任务唯一——派发方 note #7193；watch＝task.get 轮询，出口集＝v4 终态集＋blocked；status＝task.get＋doctor，classification 服务端单源、客户端推导整段删；cancel＝task.cancel，queued/cancelled→0、服务端 state_conflict→2 显 code+message；reverify/enforce/rotate-root/revoke/briefing 各映射其 v4 动作，briefing 视角 sid 经 session.list 反查 principal——两 id 域不相交）；orch 在线动词 fail-fast（离线校验面与纯函数素材保留为重建素材），agora 脚本零 /v3/ 字面量；F140「在线动词纯 stdlib」边界由 F400 取代（test_architecture 白名单＋agorad.client_v4）。Bug 经验：v4 credential.rotate_root 清旧 credential 目录而 root.json 不随轮换重写——轮换后 discover 面全断（服务端既有缺口，CLI 改经响应 token_file＋_safe_rel 过闸回读新牌，descriptor 重写归后续服务端单，见 modules/dispatcher-orch-cli.md #12）。测试：tests/test_cli_v4.py 真栈 45 例＋test_agora_orch 拆分（WikiStub 在线用例退役、离线/纯函数保留）＋test_agora_wait/test_cancel_queued/test_root_channel/test_cred_ops 退役；全量 2929 绿。
  - 勘误（Req: F400 终审，ag-153b45 补记）：合并后 HEAD（25fb0c1）的全仓真值为 2957 passed＋1267 subtests；2929＋1272 是评审环修复前的中间态计数。
- Types: Module Info/Decision/Bug Experience

## [2026-12-17] ingest | session-lifecycle
- env 身份稳定与终态回收知识落稿（Req: F410，ag-16fb6e）：§6 三判据——①复用优先读面 recorded_env（dispatch＋recovery 记录按运行新近度取一，重建后读新路径；env_on_disk 在盘复用），路径稳定即 F409 暂存键前提；②remove_env 非幂等（分支已删 branch -D 抛）→回收面确定性 oid probe-first＋reclaim_failed error 入 result 不入 payload（canonical 稳定）；③记录路径不可信校验闸（leaf 命名/parent 同级/非符号链接/非主检出）＋remove_env 恒 UoW 外（F403 教训）。坑位：bind 在 run 在飞期，fail-closed 暂存闸用 succeeded-only 读面会整链误杀 F409 暂存（规则＝有权威记录且发散才拒、无记录放行）；鸭子网关无 head 面→with_base 参数隔离，health_tick 逐任务隔离吞 AttributeError 成 skipped 假绿。测试：tests/v4/test_env_reclaim.py 16 例；全量 tests/v4 1283 绿（终测数以 done 说明为准）。
- 更正（2026-12-17，ag-259215 F411 终审代录）：上条「全量 tests/v4 1283 绿」数字不可复现——可复现口径为 1269；且 test_gate_rejects_out_of_convention 当时空转（越规 env 不在盘，remove_env 兜底失败同样落 reclaim_failed，断言照绿），F411 起夹具改真实在盘 worktree 并补 parent 拒/非 ff 保留两钉（tests/v4/test_env_reclaim.py 18 例）。
- Types: Decision/Bug Experience
## [2026-12-17] ingest | F418 OffGuard kill nail（ag-3a9bee）
- Recorded F418 reusable pits: POSIX sh (dash) rejects bash-only `${@:2}` — delayed-exec test shims must inline via shlex.quote; SIGKILLed-unreaped zombies keep `os.killpg(pgid,0)` alive — reap via poll() before asserting group-empty; kill-nail discriminator trio (real delayed shim + phase machine holding post-expiry continuation + time anchor past the escapee deletion point).
- Types: Bug/Strategy
