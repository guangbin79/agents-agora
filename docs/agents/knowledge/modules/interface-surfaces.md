# Interface surfaces（接口面全貌与 2026-12-10/11/12 三次审计弧＋API v4 P0 身份地基＋API v4 P1 task/mailbox＋P2 协作面＋P3 plan/read-model）

> Last updated: 2026-12-15
> API v4 P2 协作面＋P3 plan/read-model 知识沉淀（Req: F370，ag-2aaaa8，2026-12-15）：P2 实现事实与终门证据、P3 plan/read-model（F366–F369 已实现）与 P3 operations 批准计划边界（保持 planned 不写成 implemented）见文末三节；素材真源＝/tmp/opencode/p3-knowledge-ingest-draft.md＋`./docs/reqs/entries/F359.md`–`F369.md`＋落点代码。
> API v4 P1 task/mailbox 沉淀（Req: F338，ag-5529c6，2026-12-13）：F326–F337 实现事实与边界声明见文末「API v4 P1 task/mailbox」节；素材真源＝`./docs/reqs/entries/F326.md`–`F337.md`＋落点代码。
> API v4 P0 身份地基沉淀（Req: F325，ag-d86a40，2026-12-13）：F313–F324 实现事实与边界声明见文末「API v4 P0 身份地基」节；素材真源＝`./docs/reqs/entries/F313.md`–`F324.md`＋落点代码。
> 收尾沉淀（Req: F273，ag-1e5497）：2026-12-10 全接口审计的修复单 F259–F272 与执行期单 F274/F276–F279 全部合并后的主干状态。素材真源＝plaza `wiki/orch/interface-audit-fix-20261210.md`（20 张单背景／裁定／留痕）、`./docs/reqs/entries/F259.md`–`F272.md` 与 `F274/F276/F277/F278/F279.md`、经验记录 `~/.agent-experiences/experiences/20261210-101919-0950.md`。
> 2026-12-11 二审弧沉淀（Req: F293，ag-f06939）：修复单 F285–F292 全部合并后的主干状态。素材真源＝plaza `wiki/orch/interface-audit2-fix-20261211.md`（「审计发现与处置对照」／goals／留痕）、`./docs/reqs/entries/F285.md`–`F292.md`、经验记录 `~/.agent-experiences/experiences/20261211-204525-5531.md`、`20261211-204525-88c5.md`、`20261211-175011-1057.md`。
> 2026-12-12 遗留项处置弧沉淀（Req: F310，ag-44480f）：修复单 F295–F300 全部合并后的主干状态。素材真源＝plaza `wiki/orch/interface-leftovers-fix-20261211.md`（goals／留痕）、`./docs/reqs/entries/F295.md`–`F300.md`、经验记录 `~/.agent-experiences/experiences/20261212-015516-e898.md`、`20261211-204525-88c5.md`。
- **生效前提**（2026-12-10 派发方更正 x1b，已核实部署事实）：
  - 2026-12-10 18:57 广场收干自动化执行 `./install.sh` 并重启 agorad（`systemctl --user restart agorad`，新进程 18:57:43）；部署目录载荷（`$AGORA_HOME/.agora/agorad/`）写入时刻 18:57:36，`$AGORA_HOME/.agora/service.json` 所记进程 started＝18:57:46。
  - 2026-12-10 23:36 派发方执行 `./install.sh`，退出 0。
  - 2026-12-10 23:38 重启 agorad（`systemctl --user restart agorad`），新进程 23:38:43 启动。
  - 来源：`$AGORA_HOME/.agora/service.json` 所记进程 started＝23:38:46；部署目录载荷（`$AGORA_HOME/.agora/agorad/`）写入时刻 23:36:13。
  - 已在运行代码里：18:57 之前合并的全部——审计修复 F259–F267 与同弧 F269/F271、执行期单 F274（断点续作）、F276（完工后冻结）、F277、F278（指针守卫），以及另一条线的 F275。
  - 已于 2026-12-10 23:38 部署生效：F268（root 凭据生命周期）、F270（终态集单源）、F272（schema）、F279（会话归属）、F280（续作被拒烧预算）。
  - 2026-12-11 部署与推送（派发方实测）：20:57 `./install.sh` 退出 0，部署位载荷 PAYLOAD_VERSION＝efb5540 与源仓 HEAD 一致（agorad 目录 diff 零差异，插件与 CLI 同步）；20:57:59 `systemctl --user restart agorad`，新进程 pid 778016 于 20:58:01 就绪（journal 无版本漂移告警），/health ok；20:57:39 `git push origin main`（d6c8c34..efb5540）。
  - 已于 2026-12-11 20:58 部署生效：二审修复八单 F285–F292。部署后实机：gate-artifacts 1467 个产物目录无一任务超过 50，首次启动剪枝删除 0 个（F291 生效实测）。
  - 2026-12-12 部署与推送（派发方实测）：05:43 `git push origin main`（e78d479..199e8ef，24 个提交，含另一条线提交），推送后本地与 origin 一致；05:43 `./install.sh` 退出 0，部署位载荷 PAYLOAD_VERSION＝199e8efe5eeb 与源仓 HEAD 一致（agorad 目录 diff 零差异，插件与 CLI 同步）；05:43:58 `systemctl --user restart agorad`，新进程 pid 95230 于 05:43:59 就绪（journal 无版本漂移告警），/health ok。
  - 已于 2026-12-12 05:43 部署生效：遗留项处置弧六单 F295–F300。部署后实机：会话牌回收首次启动删除 0 枚——部署前清点会话牌 274 枚、最老 12.4 天，启动后账本无 session_cred_revoked 事件（F298 判据按预期未命中超龄牌）。
- Key files: ./agorad/、./agora、./board_tui.py、./agora-plugin/、./dsh-shim/、./pi-shim/
- See also: [multi-harness](multi-harness.md)（危险工具门三宿主接线）、[session-lifecycle](session-lifecycle.md)（续修态重建与断点续作）、[dispatcher-orch-cli](dispatcher-orch-cli.md)（编排面与 CLI 通道）、[installer](installer.md)（部署＝生效开关）

## 模块信息：接口面清单（主干现状，2026-12-17 F420 v3 栈删除后复核）

- **Id:** interface-surfaces/surface-inventory
- **Source:** ./agorad/transport/http_v4.py 动作表（69 动作实测）＋GET /api/v4/catalog＋./agora --help＋./board_tui.py（Req: F420——v3 面清点已随栈删除退役）
- MCP 面＝69 工具＝v4 动作一一映射（resource_action 形，如 task_create/message_post/system_set_enforce；agora_mcp_v4 动态自 /api/v4/catalog 生成；无 sleep、无 v2 旧名——壳层休眠归 agent 自身能力，旧名收口于 v3 栈删除）
- HTTP 面＝/api/v4：POST /api/v4/<resource>.<action> Bearer 凭据鉴权＋GET /api/v4/catalog（目录文档面）。v3 的 POST /v3/<tool>、GET /v3/tools、legacy 根路由（扁平形态与 cred_for_sid 等回环端点）、/view、/health 均已随 F420 删除——读面替代＝system_status 动作与 task_list(view=board)
- CLI 面＝./agora 单文件 16 动词（dispatch、watch、status、cancel、reverify、enforce、rotate-root、revoke、apply、briefing、export、backup、switch、rollback、ledger、orch）；在线动词走 client_v4（F400），离运动词（ledger/export/backup/switch/rollback）零路由离线
- TUI 面＝agora-board（./board_tui.py，安装拷贝件，不 import agorad）：失控高亮类 _KINDS 与 ./agorad/domain.py `DeliveryPolicy.ESCALATES` 10 类逐项互锁（F269），字面量靠测试互锁
- 插件与 shim 面＝./agora-plugin/（opencode：写闸＋危险门＋附牌钩子）；./dsh-shim/ 与 ./pi-shim/ 源级复用 agora-plugin/core 判定（F263），W-1 拒因宿主改写（agora_approval_request→mcp__agora__approval_request replaceAll）在 shim 侧；BOOT 文本＝workflows/dispatch 派发效果链注入（DISPATCH_BOOT 首条），v3 服务端 BOOT 文案构建面已随 F420 删除；worker 读闸拒因（READ_HINT）指向 message_pull 与 wiki_read（F296）；MCP 壳 tools/call 对非对象 arguments 回带原请求 id 的 -32602（F296）
- 文件与配置面＝$AGORA_HOME：state/journal.git 账本、view/ 派生树、wiki/（tasks/ 服务独占、handoff/ worker 专属〔F264〕、orch|why|reported 派发方）、bootstrap/ 凭据（v4 principal 族，root.json＋credential.token 0600〔F380〕）；宿主 ~/.agora-home 单行指针；agorad.env 旋钮；仓内 .agora/dangerous-tools 名册（F225）
- 能力可达矩阵要点：enforce（system_set_enforce）＝MCP root-only（主会话经 MCP 恒 403，治理归 CLI enforce 或 root 面）；rotate-root/revoke＝v4 credential 动作与 CLI 同达；换号愈合＝v4 凭据族（credential_for_session＋bind）；worker 写面＝wiki 仅 handoff/＋env 工作树（写闸与危险门辖）；读面投影＝board 明细归 task_list(view=board)（F266 键随行）；unpublished 升级聚合（F299）归读模型
- 注：下方 2026-12-10/11/12 三次审计弧、Bug 经验与策略节为 v3 时代历史记录，原文保留（Req: F420 纪律——历史不动）；其中提及的 /v3、serverv3、tasksvc 等面在 4.0.0 已不存在，判读时以本节为准。

## 策略：审计三标尺

- **Id:** interface-surfaces/audit-rulers
- **Source:** plaza `wiki/orch/interface-audit-fix-20261210.md`（goals 与留痕节）
- 正交＝一个能力一个入口、一个概念一种表示；取证＝「能力乘面」矩阵清点，每类能力列出全部可达面
- 闭合＝每个状态有出口、每个资源有读有写有撤销、每个面在真实接线下可达、目录覆盖全部端点；取证＝状态机逐态找出口＋实机目录核（审计时 $AGORA_HOME/wiki/tasks 缺席＝任务页死面）＋定义点 grep 调用方（零生产调用方＝死面）
- 自洽＝文档与代码一致、副本常量之间一致、同一响应内约定一致；取证＝文档写法过真实校验器实测（validate_task_create 实拒扁平体）、副本字面量全集比对、实机账本 kind 计数取证
- 核心教训：面的可达性必须在真实接线下核——测试里 root 牌可达不等于生产可达（插件只附会话牌，root-only MCP 工具在生产接线下自相矛盾）；「服务独占」命名空间要核有没有写者；被指向的产物先查目录再查调用点

## 策略：审计取证四件（2026-12-11 二审）

- **Id:** interface-surfaces/audit-forensics-4
- **Source:** plaza `wiki/orch/interface-audit2-fix-20261211.md`（goals 节）＋经验 `~/.agent-experiences/experiences/20261211-204525-88c5.md`
- AST 零调用方扫描须剥 `#` 注释与 docstring 行再数引用——纯 grep 把注释提及当调用（stop_after_failed「grep 4 命中、剥注释后零调用」）
- 每条疑似死面用真实夹具（tests.test_v3_server._Base、真实 GateDeliveryService）跑成可观察事实，再决定立不立单
- 找「何时丢的」用 git 考古：`git log -S'<符号>'` 定位删旧栈提交，`git show <commit>^:` 读平移前接线
- 测试全绿不作面可达证据——单测直调死函数套件照样绿（stop_after_failed、ensure_clean 合计 18 处测试引用）

## Bug 经验

- **Id:** interface-surfaces/task-page-dead-link
- **Source:** ./docs/reqs/entries/F259.md（cfa494b）
- 症状：崩溃重建的 worker 拿不到 goal（reinject BOOT 不内联）、通知 page= 死指针、tasks/ 命名空间锁死无人写
- 根因：v2→v3 平移丢了 write_task_page 调用点——页面有四处依赖却零生产写者
- 修法：TaskPages 挂 GitStore on_commit 提交钩单一渲染路径（tid 去重队列＋后台写线程，失败留痕不回滚），启动为非终态任务补渲染
- 预防：「服务独占」命名空间核写者；被指向的产物先查目录再查调用点

- **Id:** interface-surfaces/root-only-unreachable
- **Source:** ./docs/reqs/entries/F260.md（3e627ba）
- 症状：enforce 经 MCP 恒 403 且 CLI 无动词；换会话后 dispatcher 对旧任务全 403（F21 换号愈合不可触发）
- 根因：插件附牌只回会话牌（exchangeCredential 换回 dispatcher 牌，root 牌不入缓存）——roles=root 的 MCP 面生产不可达；bind_dispatcher 唯一调用点要求 root 而 MCP 永非 root
- 修法：CLI 作 root 通道（agora enforce）；六任务工具携 X-Agora-Sid 时愈合判定前置；六调用点让 bind_dispatcher 并发竞态首次生产可达，同单修复（_rebind_locked 返 None 零覆写早退）
- 预防：root-only 面逐一核「真实接线谁能持 root 牌」；既有守卫面被新调用点生产可达时重审竞态

- **Id:** interface-surfaces/create-docs-flat-drift
- **Source:** ./docs/reqs/entries/F261.md（912752f）
- 症状：README 与技能教扁平 task_create 写法，实测被拒 unknown fields
- 根因：MCP 与 /v3 只收 nested（TASK_CREATE_GROUPS），文档停留在 legacy 扁平形状
- 修法：文档就代码统一 nested 写法；tests/test_docs_contract.py 扫扁平键＋「组.键」真路径＋nested 示例块送真校验器
- 预防：文档写法用真实校验器实测，不凭阅读判断

- **Id:** interface-surfaces/deliver-skill-stale
- **Source:** ./docs/reqs/entries/F262.md（f6b7639）
- 症状：两技能描述 F110 已废除的 non_ff 换基重排／三次尝试协议
- 根因：协议废除时技能剧本未随改（真源在 README 与 docs/issue-agent-integration.md）
- 修法：照 README 口径改写两节；一致性用例钉「diverged」「external_base」两要点词同有同无
- 预防：废除协议时 grep 技能与文档全部转述面；防单边漂移用成对要点词互锁测试

- **Id:** interface-surfaces/danger-gate-shim-gap
- **Source:** ./docs/reqs/entries/F263.md（0573281）
- 症状：容器 worker 可直接 git push／rm，opencode worker 却须审批；BOOT 对 dsh/pi 写错审批工具名
- 根因：危险门判定只在 agora-plugin/core 被 opencode index.ts 接线，两 shim 零接线；BOOT 工具名不按宿主分流
- 修法：两 shim 源级复用 core（禁拷贝逻辑），接线序同 index.ts（写闸拒因优先→危险门→/approval_check 核验），BOOT 按 harness 取名
- 预防：宿主级安全面必须逐宿主核接线；BOOT 下发的工具名按宿主分流并钉测试

- **Id:** interface-surfaces/wiki-write-open
- **Source:** ./docs/reqs/entries/F264.md（ad3d612）
- 症状：worker 可覆写派发方 orch/*.md（apply 的输入）、why/、reported.md；README「never read the board」与实情不符
- 根因：wiki_write 三角色全开、只拒 wiki/ 与 tasks/ 前缀；view/ 读面不在插件读闸
- 修法：worker 写面收窄 handoff/（resolve 后首段判，防 x/../orch 绕过）；读面不收紧、README Accepted risks 如实披露
- 预防：写面按角色最小化；「读面开放」要写进信任模型，不能只宣传收紧面

- **Id:** interface-surfaces/rework-no-recovery
- **Source:** ./docs/reqs/entries/F265.md（440dadf）
- 症状：verify_failed／reopened 任务在 worker 会话死亡后永久滞留，只剩 cancel
- 根因：三条出口都只收特定状态——health 只重注入 dispatched/running、task_dispatch 不收续修态、task_reverify 只收 done
- 修法：./agorad/domain.py 定义可重建状态集命名常量（dispatched/running/verify_failed/reopened），Recover 与 health 共引消除双份状态集；重建 BOOT 加状态行＋check_mail 提示
- 预防：状态集字面量多副本必漂移——单一命名常量＋互锁测试；加状态时同步核「状态×出口」全矩阵

- **Id:** interface-surfaces/read-model-gaps
- **Source:** ./docs/reqs/entries/F266.md（56b61a8）
- 症状：group 可写不可读；门内排队取消后调用方无从得知；审批状态只能从事件链反推；CLI docstring 自称零直读却直读 view/
- 根因：写面与读面不同步增长（读模型投影缺失），docstring 与实现漂移
- 修法：task_row_detail 增 group/cancel_reason/blocked_reason/pending_cancel 四键（只增不改，golden 键集随之）＋/v3 明细挂 approvals 投影（timers 同位同风格，legacy 面零变化）＋docstring 照实改写
- 预防：加可写字段时同步投影到读面；docstring 声明与实际读路径互测

- **Id:** interface-surfaces/cancel-queued-ambiguous
- **Source:** ./docs/reqs/entries/F267.md（b419f32）
- 症状：门内排队取消与终态 noop 响应逐字同形（cancelled=0），CLI 退出 1 无提示——「稍后生效」被误读「未取消」
- 根因：响应形没有随门内排队语义扩展
- 修法：排队受理回 {"cancelled":0,"reason":"queued"}（仅此形带 reason，既有三形逐字不变）；CLI 打印 queued 行退出 0
- 预防：同形不同义的响应必须可区分；改响应形时先枚举既有全部形状钉不变

- **Id:** interface-surfaces/cred-lifecycle-noops
- **Source:** ./docs/reqs/entries/F268.md（62fbf2a）
- 症状：root 牌泄露无法轮换、会话牌无法吊销；实机 credentials/ 227 个会话牌零任务牌、永不出局
- 根因：rotate_root／revoke_session 零生产调用方——服务能力没有接口面
- 修法：legacy 根路由两内部端点（/root_rotate 响应不回牌、/cred_revoke 收 sid）＋CLI rotate-root/revoke，均仅 root 并落审计
- 预防：定义了的写面要有调用方与撤销面；凭据类操作响应体不带秘密

- **Id:** interface-surfaces/tui-kinds-drift
- **Source:** ./docs/reqs/entries/F269.md（ec9c55d）
- 症状：实机 70 条 unpublished、2 条 external-stale 失控消息 TUI 不高亮
- 根因：_KINDS 8 类字面量自称「与 core/health 对齐」——缺 F110/F160 新增三类、多一个零生产者 gatefiles
- 修法：删 ESCALATES 死成员 gatefiles；_KINDS 与 ESCALATES 逐项互锁（测试断言集合相等）
- 预防：「对齐」注释靠不住——副本字面量全集比对＋互锁测试；新失控 kind 上线时 TUI 高亮面入验收

- **Id:** interface-surfaces/terminal-set-copies
- **Source:** ./docs/reqs/entries/F270.md（ca93a72）
- 症状：cancelled 迁移仍调 mail_transition（首行即返的空转调用）；冻结集六模块各抄一份字面量
- 根因：多种「终态」定义并存且用途不同，字面量副本漂移
- 修法：./agorad/domain.py 单源化冻结集（merged/closed/cancelled，六处副本＋gateverify 内联元组改引）；邮件调用条件与 TERMINAL_MAIL 同源；语义不同的集合（CLI TERMINAL 含 blocked 等）不硬并、注释点名
- 预防：等形集合先辨语义再合并；空转调用＝调用条件与被调方判据不同源的症状

- **Id:** interface-surfaces/time-unit-mix
- **Source:** ./docs/reqs/entries/F271.md（bab27f3）
- 症状：同一 /v3 board(task) 响应里 task.created 是秒浮点、timers[].due_ms 是毫秒整数；MailCursor.last_read_ms 名带 _ms 实存消息 id
- 根因：三套时间表示并存且无成文约定；游标字段历史命名
- 修法：只声明四条约定＋tests/test_time_units.py 每约定一测（断言取真实产出不自证）；last_read_ms 加行内注释「实存消息 id 勿按毫秒解读」
- 预防：改形状是破坏性变更时用「声明＋钉测」替代统一；新时间键必须带 _ms 后缀入约定

- **Id:** interface-surfaces/mcp-schema-blind
- **Source:** ./docs/reqs/entries/F272.md（f303981）
- 症状：68 个参数仅 1 个带描述；约束只活在服务层报错里；未知扁平键报错不指点 nested 路径；approval_request.task 在 CATALOG 可选而服务层必填
- 根因：task_create schema 不走 _input_schema 通道丢 desc；可静态判定约束未进 schema；CATALOG 与服务层两套可选性口径
- 修法：CATALOG 全字段补 desc；minimum/maximum/pattern/required 进 schema（与服务层常量同源钉测防漂移）；V2_TASK_CREATE_MAP 命中即报「应为 组.键」；task 改必填
- 预防：schema 是第一道提示不是唯一防线（服务层校验保持）；工具可选性两处口径必须一处裁定

- **Id:** interface-surfaces/rate-limit-idle-tail
- **Source:** ./docs/reqs/entries/F274.md（0396491）
- 症状：限流打断后会话空闲 18 分钟无人续作——临时看门狗只看尾条是否带 error，判成正常运行
- 根因：opencode 限流打断连写多行记录——带错 idle 后 6ms 可再落一条干净 idle，尾条不一定带 error
- 修法：判据改「回合内出现过 provider.* error＋其后无 assistant 产出＋回合进度尾（非 user 记录按 created 取 max，同毫秒并列须全为 idle）为 idle」——只用 max＋并列集合，不依赖端点/seq 序
- 预防：对「尾条」下判据前先核写入是否可能多行连写；判定无序化

- **Id:** interface-surfaces/boot-done-freeze
- **Source:** ./docs/reqs/entries/F276.md（8c32632）
- 症状：worker 报 done、任务合并关闭后评审环再注入一轮，worker 续改续提交（69a5dd7 落在被回收的分支未进 main，靠补落单 cherry-pick）
- 根因：BOOT 未写明完工后冻结语义——「报完工」与「门内锚复核」之间有续改窗
- 修法：两处 BOOT 加同源一句（BOOT_DONE_FREEZE 常量防漂移）：done 后工作树冻结，评审环续轮直接结束回合，增量发现 note 报备由派发方裁定
- 预防：行为规约随 BOOT 下发不靠 worker 试错；双源文案用常量同源

- **Id:** interface-surfaces/codemode-sandbox
- **Source:** ./docs/reqs/entries/F277.md（c31ae34）
- 症状：评审质疑 pi 代码模式脚本可 child_process 起子进程绕过工具钩子（危险门写闸都不覆盖）
- 根因：钩子面只辖工具调用，脚本执行面能否达子进程未经实测
- 修法：容器级实测（pi-shim/verify.sh v7 阶段）：pi 1.7.0 codemode 三条 child_process 加载路径全拒载（import 两形态＋require 不在沙箱），诱饵未删、push 未落——所测路径内不可达
- 预防：「沙箱封闭」是上游实现细节非本仓契约——升级 pi 必复跑 v7；结论限定所测路径不外推

- **Id:** interface-surfaces/pointer-poisoning
- **Source:** ./docs/reqs/entries/F278.md（95a5f80、ff0f368）
- 症状：他任务 worker 宿主直拉 agora_mcp.py（AGORA_HOME=/nonexist）无条件覆写 ~/.agora-home，污染窗内另一任务验证门 4 用例 FileNotFoundError 误判失败（跨任务干扰）
- 根因：write_pointer 无条件写；orch 测试 4 用例不桩 discover、依赖宿主指针回退；此坑知识库已载两处仍复发
- 修法：守卫＝新 home 非现存目录且现指针首行指向现存目录→不写保留原值（不破坏「home 尚不存在也写指针」契约）；4 用例改密闭＋无 AGORA_HOME 空 HOME 回归用例钉密闭性
- 预防：文档载明的坑仍复发→升格代码约束；e2e 直拉壳必同时沙箱 HOME 与 AGORA_HOME；验证误报先查跨任务干扰（对照窗口期他任务事件）

- **Id:** interface-surfaces/seat-uniqueness
- **Source:** ./docs/reqs/entries/F279.md（1af17a9）
- 症状：opencode 重启三次内同单三会话并存、两会话同一工作树动手；已进验证门的任务，重建会话仍在改评审环文件
- 根因：tick 判死→reinject 重建不复核原会话会被宿主恢复；换牌语义下持 dispatcher 牌的原会话被 bind_worker「已持牌拒绑」挡在席位外
- 修法：重建前复核 record 新鲜度（F232 同窗 20min）＝复活认回世代不重建；ghost 扫描向血统里多余活会话注入停手提示＋审计；bind_worker 血统回席子句（先吊销换牌所得牌再改绑）
- 预防：「会话死亡」在可复活宿主上是瞬时判断，判死与重建之间留复核；多写者面以账本为权威择一＋停手提示留审计

- **Id:** interface-surfaces/after-stop-unwired
- **Source:** ./docs/reqs/entries/F285.md
- 症状：前驱质量 blocked 后 after 后继停 todo、零事件零通知；派发后继得 409；cancel 的 dependency_failed 二次确认分支不可达
- 根因：stop_after_failed 本体在 v3 但调用点丢失——v2 接线 `on_blocked=task.stop_after_failed` 随 7ec0240（F218 删 v2）一起删除，v3 门体无对应钩子
- 修法：门体两处质量连败点（_deny_anchor、质量三连败）收成 _quality_blocked——先照旧 _escalate 再调 stop_after_failed（取消单独 try/except，败落 dependency_stop_failed 审计）；只挂质量连败一条，评审分歧、交付失败、gate_overrun、verify_infra 耗尽四类 blocked 不挂（v2 亦未挂）
- 预防：删旧栈平移时对旧栈每个生产调用点逐个核去向；「函数在、调用零」＝接线丢失的标准像

- **Id:** interface-surfaces/heal-miss-todo
- **Source:** ./docs/reqs/entries/F286.md
- 症状：旧会话建 todo 单后死亡，新会话派发成功但 dispatcher_sid 不改绑、无 dispatcher_rebind 事件——worker 的提问与结果投给死会话，新派发方 task_update 得 403
- 根因：bind_dispatcher 三处状态判据用 _ACTIVE（在飞六态）漏 todo；注释写「终态不触发改绑」，实际把非终态 todo 也排除了
- 修法：三处判据换 _NESTED_OPEN（在飞六态∪todo）；冻结三态仍不覆写，其余守卫不动
- 预防：「终态的对立集」要全枚举非终态，不能拿现成 _ACTIVE 凑；注释语义与集合成员须对账

- **Id:** interface-surfaces/doctor-projections-unwired
- **Source:** ./docs/reqs/entries/F287.md
- 症状：verify_hygiene_findings 两面恒 []（检查器直调却能报 ABSOLUTE_CD）；timers_overdue 只挂 /v3 面、TUI 读 legacy 且不渲染——超期 timer 在 TUI 不可见；排队取消被 TUI 渲染成「拒 queued」
- 根因：读投影装配断链——doctor_view 没传 verify_hygiene（装配层有检查器但只有 _verify_precheck 在用）；读面消费者与数据面不同源（TUI 取 legacy 面）；响应新形状（reason=queued）TUI 未跟上
- 修法：serverv3 doctor 分支补传 verify_hygiene；TUI 取数改走 /v3/doctor 并增 overdue/hygiene 两段；try_cancel 对 queued 输出「门走完由服务结算」
- 预防：读投影要核端到端「装配有值→面有值→消费者看到」；加响应形状时同步枚举全部消费面

- **Id:** interface-surfaces/approval-hint-missing-task
- **Source:** ./docs/reqs/entries/F288.md
- 症状：worker 照下发文案登记审批直接吃 400 missing required field: task
- 根因：F272 把 approval_request.task 设为契约必填，但教调用的文案（BOOT 危险工具行与 APPROVAL_HINT）只教 business_action 与 spec——契约必填项与教学文案两处口径
- 修法：两处源文案第①步统一补 task=（BOOT 填真实 tid，APPROVAL_HINT 填占位描述）；shim 按 replaceAll 派生自动跟上不改
- 预防：契约加必填项时同步 grep 全部下发文案（BOOT、拒因 hint、派生 shim）；下发文案是协议的一部分，须随契约变更走

- **Id:** interface-surfaces/first-dispatch-cred-kind-mismatch
- **Source:** ./docs/reqs/entries/F296.md（6dc1ecf）
- 症状：首派凭据指针在生产从不生效，「指针读牌」全靠 /cred_for_sid 拉取兜底（重注入路径能过闸）
- 根因：首派落库 kind=process、插件信封门只认 credential——同一指针两种 kind，发送侧与解析侧各按自己的惯例写死（跨语言双绿假象同型：两侧测试各自 stub 自证）
- 修法：首派指针与重注入同形（kind=credential，两种 kind 投递决策同为 WAKE，投递行为零变化）；同步调整断言该 kind 的测试
- 预防：跨面消息的 kind/信封契约一处裁定两侧同源；改消息类型先 grep 按 kind 过滤的测试（本例连带 tests/test_v3_server.py 两处过滤——paths 表漏列被追认，教训见 dispatcher-orch-cli 失败经验 9）

- **Id:** interface-surfaces/cred-cache-evict-gaps
- **Source:** ./docs/reqs/entries/F298.md（6bca3e6；两缺口在裁定评审中暴露并随单修复）
- 症状：缓存逐出后 worker 写闸永久拒绝且不触发重拉（丢环境位）；任务终态后仍存活的 worker 会话逐出重拉被换到 dispatcher 牌（角色抬权）
- 根因：逐出后 prev 为空——inject.ts 靠 prev?.envDir 续环境位，合并缺失即写入无 envDir 条目；404 重拉不查旧角色，一律走 exchangeCredential
- 修法：cacheCredential 合并写入（新条目 envDir/tid 缺席沿用 Map 既有值）；404 时旧条目角色为 worker 不换牌；逐出改惰性（条目留 Map、超 1 小时返回 undefined 走拉取路径）
- 预防：「惰性逐出」要与读缓存的所有调用方逐个核——二审抓两处、终审又抓 question 闸过期边界放行一次（F300 改 peekCredentialRole fail-closed）

- **Id:** interface-surfaces/unpublished-per-task-flood
- **Source:** ./docs/reqs/entries/F299.md（fa37b82）
- 症状：2026-12-11 推送被卡两个半小时里，8 张已合并单产生 13 条 unpublished 升级，每条唤醒派发会话
- 根因：逐任务记退避账、无次数上限、无静音——同分支欠账本是同一件事（一次推送全清），提醒数却随已合并单数线性增长
- 修法：按（仓，分支，根派发方）三元组键聚合一条序列，同批至多拍 3 次；ahead 变化（又有新合并）不等退避立即重拍并重置计数；推送后停拍出账
- 预防：提醒类升级先问「同一事件会不会被 N 张单重复表达」；「是否未出版」逐任务判定不变，聚合只发生在升级序列层

- **Id:** interface-surfaces/cred-rebind-stale-created-ms
- **Source:** ./docs/reqs/entries/F300.md（6825ff3）
- 症状：30 天前签发、最近才换号改绑的活牌被 F298 回收步误删；被删行是换号血统链唯一载体，血统补拉与血统内回席永久失效且不可重建
- 根因：_rebind_locked 改绑沿用旧 created_ms（仅 issue 重签刷新）——「年龄」在改绑写路径上不刷新，回收判据把活牌读成死牌；测试全绿＋门通过，只有独立终审抓到（must-fix）
- 修法：改绑时 created_ms 刷为当前时间（年龄＝距上次签发或改绑），回收判据不动；sweep 审计写入加 try/except（失败只写 stderr，不中止 daemon 启动）
- 预防：回收与过期类裁定逐条核对「年龄依据的时间戳」在签发、重签、改绑、轮换各写路径上是否刷新；应用级单 diff 再小也做独立终审

## 决策（带「派发方裁定」的五张单）

- **Id:** interface-surfaces/task-page-render-restore
- **Source:** ./docs/reqs/entries/F259.md
- Chosen：恢复服务端渲染——提交钩单路径渲染，页面为非权威派生件（账本现值、失败留痕不回滚记账）
- Alternatives：退役页面、依赖处改指 view/tasks
- Reason：四处依赖悬空且 reinject BOOT 不内联 goal——退役要改四处还丢「崩溃重建拿得到 goal」
- Tradeoff：页面最终一致（渲染失败靠下次变更或重启补渲染自愈）；渲染线程不入 UoW 事务

- **Id:** interface-surfaces/root-channel-cli
- **Source:** ./docs/reqs/entries/F260.md
- Chosen：CLI 是 root 通道——agora enforce on|off；换号愈合经 root 牌＋X-Agora-Sid 在服务端任务类工具公共前置判定
- Alternatives：放宽插件到 root 附牌
- Reason：不改信任模型（dispatcher 牌不得愈合他人任务；hook 缓存从不存 root 牌是既有防线）
- Tradeoff：enforce 经 MCP 对主会话恒 403（文档如实写「经 CLI」）；愈合判定前置让六调用点生产可达，bind_dispatcher 竞态须同单修

- **Id:** interface-surfaces/wiki-write-handoff
- **Source:** ./docs/reqs/entries/F264.md
- Chosen：worker wiki_write 只受理 handoff/ 首段（resolve 后判）；读面不收紧、README 如实披露
- Alternatives：保持全开只在 README 披露
- Reason：worker 可覆写 orch/*.md＝apply 输入是投毒面；既有合法用途（wiki 交接页）恰在 handoff/
- Tradeoff：bash 本就不拦，只收 read 工具面是增摩擦不增安全——以披露替代假防线

- **Id:** interface-surfaces/cred-ops-legacy
- **Source:** ./docs/reqs/entries/F268.md
- Chosen：/root_rotate、/cred_revoke 走 legacy 根路由内部端点＋CLI rotate-root/revoke，不扩 CATALOG
- Alternatives：进 CATALOG（MCP 面计数 25→27）
- Reason：内部端点先例（task_nudge/task_alarm 同判据：仅 root、落审计、不动工具目录）
- Tradeoff：GET /v3/tools 计数不反映凭据运维面（工具面≠能力全集）；会话牌自动回收当时仍无（另案）——已由 F298 落地（30 天启动清扫回收，见上文面清单）

- **Id:** interface-surfaces/time-units-declare
- **Source:** ./docs/reqs/entries/F271.md
- Chosen：四条时间约定成文＋每条钉测；last_read_ms 行内注释
- Alternatives：统一时间形状（全部毫秒整数）
- Reason：v2 兼容面有 golden 锚、CLI 两形都认——改形状是破坏性变更，另案
- Tradeoff：同一响应内秒/毫秒混用持续存在，靠 docstring＋测试压住；新面时间键必须带 _ms 入约定

## 未收口清单

### 低优先项（审计未入单，13 条；是否立项由人裁，本页只记事实）

- Source（节）：plaza `wiki/orch/interface-audit-fix-20261210.md` 页末「低优先项」节；行号基准 a87da2e，漂移以符号名为准
- 1. legacy HTTP 面与 /v3 并存但已无外部消费者：同名工具两套错误形与参数形，CLI 新旧动词各走一面；MCP 错误 message 是 dict 的 repr。
- 2. 审计时 24 件工具（现 25）里 3 件是旧名别名（post、check_mail、reverify）；BOOT 与 README 只教旧名。
- 3. 注入 worker 的通道有四条（task_nudge、message_post、timer_create、health 自动 nudge）；task_nudge 的内容不入账只记 chars=N，且仅 TUI 与裸 HTTP 可达。
- 4. 6 个端点不在 CATALOG（task_nudge、task_alarm、cred_for_sid、gate_deny、approval_check、approval_execute），校验与角色判定手写；其中 4 个无鉴权，approval_execute 是写面且 actor 取自请求体（README 双语已随 F297 披露这四个回环端点，无鉴权本身属同机单用户信任模型保留）；GET /view 无消费者。（2026-12-11 复核：不在 CATALOG 的端点 6 个变 8 个，F268 增 /root_rotate、/cred_revoke）
- 5. 被拒信号两种风格（done 拒收是 400，verify 预检拒与 worker_busy 是 200 加标志位）；返回键与入参不对称（timer 对 timer_id、approval 对 approval_id、message 对 peer 的 id）；retryable 字段无人消费。
- 6. 幂等键同名异称（client_key 对 approval_key），三套命名空间；task_create 的幂等比对不含 after、quick、timeout、group。
- 7. 建后不可变字段没有修改面（after、group、goal、project_dir、target_branch、review_cmd、quick）；task_update 名实不符，只能登记 verify。
- 8. MCP 壳：ping 回 -32601；arguments 非对象**已修**（F296：回带原请求 id 的 -32602，不再 AttributeError 回 id=null）；错误码表与 contracts 是两份字面量。
- 9. CLI 退出码 1 多义；dispatch 把 blocked 与 cancelled 也算退出 0。
- 10. 文档陈旧引用若干：技能注引已删的 agorad/core 路径、名册热载的说法与 scope.ts 相反、READ_HINT 仍提 tasks.jsonl 与 events.jsonl（**已修** F296：改指 message_pull 与 wiki_read）、doctor 分组描述过时、marks 零文档、README 配置表缺 7 个旋钮。（其中两个幻影旋钮已清：AGORA_GATE_ARTIFACT_KEEP 随 F291 实现、AGORA_CLEAN_IGNORE 随 F289 删除，余 5 个；agorad/core 注引与 doctor 分组已随 F289 改齐）
- 11. BOOT 双源：reinject BOOT 缺危险工具行与协作行，且不内联 goal。
- 12. worker 可见的拒因指向它无权调用的 board。**已修**（F296：READ_HINT 改指 message_pull 与 wiki_read）。
- 13. 名册修改没有工具或 CLI 面，doctor 不显示休眠仓。

### 执行期已知缺口（2026-12-10 飞行中发现，未收口）

- 断点续作的预算与退避只在 worker 无响应时生效——「唤醒后被供应商再次拒绝且其间无产出」按新 episode 重置预算回首档，持续限流下无限续作且不升级；续修单待用户裁定是否建。**已由 F280 修复，已部署生效（2026-12-10 23:38）**（注入时刻起零成功产出的新错误尾不再重臂，尝试烧预算退避递增）。Source: ./docs/reqs/entries/F274.md（编排单留痕 17:42）；修复条目 Source: ./docs/reqs/entries/F280.md
- 指针守卫只挡「新 home 非现存目录」——AGORA_HOME 指向真实存在的临时目录、宿主直拉 MCP 壳仍会覆盖指针。Source: ./docs/reqs/entries/F278.md
- 巡检 20 分钟僵态判定不识别「挂起定时器的等待」（x4 被误报一次）；「复活」以会话记录新鲜度（20min 窗）判定——重启后未被恢复的会话被误认一次，恢复回落僵态梯子（延迟不丢任务）。Source: ./docs/reqs/entries/F279.md（编排单留痕 16:38、18:41）
- 需求号预留没有跨线可见的登记面——两线各自查主干当时无撞号仍相撞（F275 撞号、x2 改号 F279 即实例）。Source: ./docs/reqs/entries/F279.md（编排单留痕 18:53）
- 停手提示对每个（任务，旧会话）只注入一次且为内存态——服务重启清零，对不服从的会话无二次提醒，需派发方人工处置。Source: ./docs/reqs/entries/F279.md（编排单留痕 18:41）

### 2026-12-11 二审弧收口（基准 d6c8c34；修复 F285–F292 已合并，2026-12-11 20:58 部署生效）

- Source（节）：plaza `wiki/orch/interface-audit2-fix-20261211.md`「审计发现与处置对照」；对照与需求条目或代码冲突时以代码与需求条目为准
- 已修：after 链自动停链不可达→F285；换号愈合漏 todo 态→F286；doctor.verify_hygiene_findings 恒空→F287；timers_overdue 零消费者→F287（TUI doctor 页可见；`agora status` 仍不展示，部分修）；审批协议下发文案缺必填 task→F288；文档与代码相左 8 组→F289；工具计数漂移 11 处→F289（8 处）＋F287（serverv3 3 处）；TUI 排队取消误显「拒 queued」→F287；状态集与 20 分钟阈值 15 处副本→F290（`_AFTER_OK`、`_MERGED`、`_PAGE_FROZEN`、`_VERIFY_HYGIENE_STATES` 语义不同，有意不动）；AGORA_GATE_ARTIFACT_KEEP 幻影旋钮→F291；BOOT 缺进程归属纪律→F292
- 遗留（闭合类）：~~首派凭据指针被插件信封门丢弃~~**已修 F296**；~~审批状态机两个死态（CANCELLED、RESOLVED_EXTERNAL）与死入口 ApprovalService.orphan（oc_restart、backend_unavailable 两原因不可达）~~**已修 F311**；worker 对自建 timer、approval 可写不可读（唯一读投影挂 staff-only board）；~~会话牌只增不减~~**已修 F298**（30 天启动清扫回收）；staff 留言软限无出清面；~~task_nudge 无终态闸~~**已修 F295**；~~死代码 15 处~~**已修 F311**（其中 stop_after_failed 已由 F285 接线，其余 12 函数＋DirtyWorktree 等随 F311 删除）；消息双份落盘（state/messages 与 view/messages）；~~wheel 的 data-files 少装 agora-dispatch-gate 技能~~**已修 F297**
- 遗留（自洽类）：~~root 通道审计 actor 不一致~~**已修 F295**（enforce、rotate_root 归操作者会话）；「任务派发方」判定两套（严格相等对血统）
- 遗留（正交类）：~~三态判读多处实现（`agora status` 自己重算且缺 queued）~~**已修 F295**（status 优先服务端 classification，客户端推导保留为旧 daemon 回退）；同键多义（task＝id 对明细字典、message＝int 对对象、author＝任务 id 对会话 id；timer 与 approval 的 id 各有三种键名）；同能力多入口语义不同（cancel 三处 TUI 恒 force、doctor 两面、CLI 动词分走两面、3 对别名并存）；三宿主 parity（opencode 附牌不查归属、写闸多目标只有 dsh 处理、enforce 旗缓存各宿主不同）
- 飞行期独立评审遗留：DiskArtifactSink 序号 `int()` 对 Unicode 数字字符未设防（改动前已存在，外层有兜底）；外部往产物目录写入合规名字的目录可能挤掉保留名额
- 飞行期事故与裁定：pkill 误杀门内 verify 事故与 BOOT 纪律修复见 [dispatcher-orch-cli](dispatcher-orch-cli.md) 失败经验 8；F285 断言按 v2 原语义修订——stop_after_failed 整条链级联、reason 指向触发 blocked 的起点，cancelled 为终态不恢复，二次确认跳过只对其后新建的后继生效

### 2026-12-12 遗留项处置弧收口（基准 e78d479；修复 F295–F300 已合并，2026-12-12 05:43 部署生效）

- Source（节）：plaza `wiki/orch/interface-leftovers-fix-20261211.md` goals 与留痕；对照与需求条目或代码冲突时以代码与需求条目为准
- 已修（第一档两项，用户裁定按推荐）：会话牌按年龄回收（30 天、只清会话号形态；终审返修补齐改绑刷新 created_ms／sweep 审计容错／插件 question 闸 fail-closed）→F298＋F300；unpublished 升级改按（仓，分支，根派发方）一条序列、同批欠账至多 3 次→F299
- 已修（第二档八个小修）：task_nudge 冻结三态闸、enforce/rotate_root 审计 actor 归操作者会话、agora status 服务端判读→F295；首派凭据指针 credential 化、worker 读闸拒因指 message_pull/wiki_read、MCP 壳非对象 arguments 回 -32602→F296；wheel 数据清单补第三技能、README 双语披露 legacy 回环端点、工具计数笔误 10→11→F297
- 仍未处理（第三档与「可以不解决」项，是否立项由人裁，本页只记事实）：~~死代码 15 处＋审批状态机死态（CANCELLED、RESOLVED_EXTERNAL）与死入口 ApprovalService.orphan~~**已修 F311**（审计时点 15 处里 stop_after_failed 已由 F285 接线）；重注入 BOOT 缺危险工具行与协作行（且不内联 goal）；domain.py credential=reinject 兜底注释过时（首派现也用 credential）；正交类与闭合类备查项（同键多义、同能力多入口、三宿主 parity、「任务派发方」判定两套、worker 对自建 timer/approval 可写不可读、staff 留言软限无出清面、消息双份落盘）——见上文二审弧遗留各行未标「已修」部分
- 需求号撞车偏离：s2 单原编号 F294 已被另一条线在飞单占用（旧版 apply 不下发 req_id，服务端查重被绕过），在飞改号 F299 并经 staff_board 互换号段；处置流程见 [dispatcher-orch-cli](dispatcher-orch-cli.md) 失败经验 11

## API v4 P0 身份地基（F313–F324 已实现；未接生产）

> 2026-12-13 ingest（Req: F325，ag-d86a40）。Source：`./docs/reqs/entries/F313.md`–`F324.md`＋落点代码；本节只记仓内可证事实。

- **边界声明**：P0 仅实现身份地基，未接生产入口（HTTP 仅测试装配 `make_test_server`，MCP 壳零 service.json 零生产回退）；task/plan/workflow 等后续能力 P0 时点均未实现——task 已由 P1 实现见下节（仍未接生产），plan/workflow 至今未实现（规划属编排单外部，仓内无真源）〔过时 2026-12-15，F370 标记：plan/workflow 已实现——workflow 由 P2、plan 由 P3 plan/read-model 面（详见文末 P2/P3 节），仍均未接生产；P3 operations 仍 planned〕。v3 历史未收口项（上文低优先清单与正交/闭合遗留）不由本弧收口，「已修」标号仍以上文各条为准。
- **八组实现事实**（F 号→要点）：
  - F313 canonical envelope/catalog：`agorad/api/` 三模块——errors 11 码 ERROR_HTTP→HTTP 状态（v4 独立词汇，不绑 v3 golden）、envelope Request/success/failure 统一信封、catalog 动作注册目录（stdlib-only 可版本化）
  - F314 principal/session 纯模型：`agorad/model/identity.py`（Role/Principal/SessionBinding、validate_bind、worker_principal_for_task；零存储零传输）
  - F318 独立 root principal 牌：issue_root/rotate_root 牌恒 session=None（与 dispatcher/worker 牌族独立）；rotate 仅轮换调用者 root、他 root 不受影响；bootstrap_root 固定 pr-root-bootstrap 且不入公开 HTTP 面
  - F317 UoW 内 operation 权威复核：`agorad/application/operation.py`——外层 get_operation 仅快速 replay，并发双写收敛靠进 store.uow 后二次 get_operation 复核 canonical，再 CAS 比较 expected_version，mutate 恰一次、effect 一次 effect_count 记账
  - F319 secret digest 目录：`$HOME/bootstrap/<principal>/<session-or-root>/s<token_sha256[:16]>/`——目录由 token 摘要派生，与 store 版本/墓碑数解耦；token 只记 sha256 摘要进 Git 对象，明文 0600 文件不进 journal
  - F320 pointer 读取与消费分离：`credential_files_v4.read_pointer`（保留读、可重复读）与 `consume_pointer`（读后删指针、token 文件保留）共用 `_validated_pointer` 校验（O_NOFOLLOW/归属/过期/token_file 同目录白名单，F321 起 digest 目录与 .agora 两形均合法）
  - F321/F322 bind 活性＋摘要复核：换绑探活闸（目标 session 须 alive、旧 session 须不 alive；sessions=None 仅许首绑）；UoW mutate 内复核 live credential 且 token_sha256 与指针摘要一致
  - F323/F324 identity HTTP/MCP 薄接入：`agorad/transport/http_v4.py` 表驱动 10 动作（Authorization: Bearer＋X-Agora-Session-Id 带外鉴权，路由集==catalog 动作集）；仓库根 `agora_mcp_v4.py` stdio 薄代理（tools/list 即拉 catalog、_meta 带外剥离、服务端错误码经 ERROR_MCP 单源映射，timeout/unavailable→-32000）；动作表与错误映射由 catalog 单源生成 `docs/api/v4-identity.md`（F324 跨层契约＋生成契约负向探针互锁）
- **根因与修复证据**（Bug 经验五条）：
  - F316 created_at_ms 写入/重放同闸：put_operation 写入边界漏 int 闸，毒对象入库后 reopen 重放即 JournalCorruptionError（库不可开）；修＝写入与重放双闸对齐、事务不落（fail-closed）
  - F317 并发双写需 UoW 内二次查重：外层快速读与并发交错有窗，一次效果一次 replay 的不变量由 uow 内二次 canonical 复核保证；frozen ApiError 不可穿 UoW CM——CM 内抛 `_Fail` 壳、CM 外转真 ApiError（F318 同款）
  - F319 store 版本与 secret 目录解耦：初版目录按「store 版本 N↔v(N-1)」推导，rotate 同 UoW delete→put 双跳后漂移——清理 miss 死目录滞留、重签 O_EXCL 相撞；修＝展示/清理一律按 old.token_sha256 精确推导，废除版本推导
  - F322 bind 预检后 revoke 需锁内活性复核：预检（credential_for_session）与 execute 的 CAS 面（binding 版本）不同，预检后并发 revoke 插窗成「死绑定」且指针被消费无从重试；修＝mutate 内重新读取并复核 live＋摘要（摘要复核兼防 revoke 后重签不同 token 的「只查存在性」漏判）
  - F321/F323 首绑双证：worker 首绑 pointer 自证（零 bearer 时与缺席 principal 同流、交 pointer/live 对账拒绝，无存在性预言机——坏 pointer 400 非 404）；dispatcher 首绑 root bearer（root 签发→代绑 v1）；bind 特殊序 R1 终态（root bearer＝delegated、有效非 root 仅自绑）
- **验证数字**（2026-12-13 本机实测）：`python3 -m pytest tests/v4/ -q` 183 passed＋13 subtests passed（25.8s）；`python3 -m pytest tests/v4/test_p0_knowledge_f325.py tests/test_docs_contract.py tests/test_architecture.py -q` 46 passed（F325 验收命令）。

## API v4 P1 task/mailbox（F326–F337 已实现；未接生产）

> 2026-12-13 ingest（Req: F338，ag-5529c6）。Source：`./docs/reqs/entries/F326.md`–`F337.md`＋落点代码；本节只记仓内可证事实。

- **边界声明**：P0/P1 均未接生产入口（HTTP 仅测试装配 `make_test_server`/`make_message_test_server`，MCP 壳零 service.json 零生产回退，v3 面仍是唯一生产入口）；task/message 已实现，plan/workflow/P2+ 至今未实现（规划属编排单外部，仓内无真源）〔过时 2026-12-15，F370 标记：workflow/P2+ 已由 P2 实现、plan 已由 P3 plan/read-model 面实现（详见文末三节），仍均未接生产〕；v3 历史未收口项（上文低优先清单与正交/闭合遗留）不由本弧收口。
- **task 实现事实**（F 号→要点）：
  - F326 纯 task 域模型：`agorad/model`——TaskResource/TaskState 10 态/TaskCreateSpec 与 can_update_field/transition_task/validate_after（零存储零传输）
  - F327 task 全版本快照存储：`agorad/gitstore.py` v4-tasks 族 objects/v4-tasks/&lt;bucket&gt;/&lt;task_id&gt;/&lt;version&gt;.json——内存 task_id→{store_version:data} 全版本驻留（非最新胜出折叠，_publish 按 per-task 版本合并）、put_task_v4 版本 store 派号、最新视图 max(version) 派生，task_v4_versions/task_v4_at_version 精确历史（写入/重放同闸 fail-closed）
  - F328 TaskService 创建/读取/更新/内部派发：公开写全走 OperationService（幂等 canonical＋版本 CAS）；req_id 显式 ^F\d+$ 查重、auto 以 create_operation_id==operation_id 的既有任务为 canonical 锚点保证重放稳定；ownership 三级可见面（root 全量/dispatcher own＋parent-after 后代闭包/worker assignee-own）；worker 建单继承父任务执行面（显式覆盖即拒）
  - F329 update 与创建面同校验：`_norm_execution_values` 单源（model 正则/绝对路径/harness 枚举）创建/更新共用——update 执行面不再绕过创建面校验；req_id/harness/parent_task_id 恒不可变；worker 权限闸先于值校验
  - F330 显式 start/cancel：start 仅 assignee worker（三起始态→running，running 幂等不增版）；cancel root/owner（worker busy 闸 force 可破；done 门内 cancel_state=queued replace 直构不走 transition；merged/closed 拒、cancelled 幂等）——WorkerBusy/GateState Protocol 构造注入，v4 不虚构 gate 状态
  - F331 统一 TaskProjection 与 history/diff：`application/task_projection.py` 拆分（classify 单源，summary/detail/board/diagnostic/marks 五视图＋board_summary/forest 共用）；history＝真实 task_v4_versions 快照分页（limit 1..50）、diff＝两版本 canonical JSON unified diff——只读零 operation，响应经 redact 递归脱敏
  - F332 task HTTP 8 动作：`TaskHttpV4(IdentityHttpV4)` 表驱动叠加注册 task.create/get/list/update/start/cancel/history/diff（dispatch 不入 HTTP/MCP 面，start 前置走服务层 assign_for_dispatch；start 恰 roles=("worker",)）；catalog 文档分流 render_task_markdown→docs/api/v4-task.md（v4-identity.md 零改动逐字节再生校验）
- **mailbox 实现事实**（F 号→要点）：
  - F333 全局 sequence：objects/v4-messages 不可变追加族——store 以独立高水位键 "v4_message" 分配全局递增 sequence（弃单/CAS 跳号不复用，输入 sequence=0 待分配）；个人 inbox cursor objects/v4-mail-cursors 按 principal 持久化
  - F334 四通道 ACL：task＝链边 owner/assignee 互发＋root 任意任务＋同 group 跨链仅 note/question；direct＝root/dispatcher 互发（携 task_id 须绑 task.owner，worker 禁）；peer＝worker 同仓广播（repo 由在任 assignee task 推导，须 tag）；staff＝root/dispatcher 显式 repo 广播；system channel 用户不可写仅 root 可读，done/timer/approval 等系统 kind 伪造即拒；get/list scope 三级（get 缺席与 scope 外同形 None 不漏存在性）
  - F335 纯 pull／单调 ack：pull＝个人 inbox 只读投影（task/direct/system 且 to=self 且 sequence&gt;last_ack_sequence 升序，零写零 operation，peer/staff 不进个人 inbox，duplicate_possible＝at-least-once）；ack＝单调游标 CAS——目标态快路径（last_ack&gt;=through）在 OperationService.execute 前返回 reentered=True（零写零版本零 operation），否则 UoW 内权威版本复核后 upsert_inbox_cursor＋operation 同事务提交
  - F336 独立墓碑保留族：peer/staff 保留策略（created_at_ms&lt;now-30天 或超每 (repo,channel) 最新 200 条即淘汰；task/direct/system 永不过期不计数），过期以 expired_at_ms 墓碑写独立对象族 objects/v4-message-tombstones——原消息不可变对象与 sequence 零改写；message HTTP/MCP 五动作（MessageHttpV4 叠加注册 create/get/list/pull/ack），maintain_retention 仅服务层不入 HTTP/MCP 面
  - F337 P1B 跨层契约与 mailbox 文档：restart 后 bind/ack 复合、cursor 随 principal 非 session、token 零泄漏 HTTP/MCP/journal、二次维护零新增墓碑；render_message_markdown→docs/api/v4-mailbox.md（分流文档在合流 23 动作 catalog 下逐字节稳定）
- **HTTP/MCP 叠加与文档分流**：IdentityHttpV4（credential/session/system 10 动作）→TaskHttpV4（＋task 8 动作）→MessageHttpV4（＋message 5 动作）单链继承叠加注册，catalog 合流恰 23 动作；v4-identity.md/v4-task.md/v4-mailbox.md 三文档 catalog 单源生成，子集投影 version/hash 在全目录下逐字节稳定；agora_mcp_v4.py 零特判——catalog 驱动通用代理自动覆盖新增工具
- **根因与修复证据**（Bug 经验四条）：
  - F329 update 执行面须与创建面同校验：初版 update execution 绕过 model 正则/绝对路径/harness 枚举校验且可经 execution 整体改写 req_id 锚定语义；修＝`_norm_execution_values` 创建/更新共用单源＋req_id/harness/parent_task_id 恒不可变＋worker 权限闸先于值校验
  - F328 auto req_id 需重放锚点＋UoW 复核：auto 分配 max+1 在并发/重放下漂移——修＝create_operation_id==operation_id 的既有任务作 canonical 锚点复用既有 req_id，UoW mutate 内候选冲突复核（占用即 conflict，调用方以 auto 重试禁止双发）
  - F335 ack 目标态快路径须在 execute 前：同 op 重放若先过 OperationService 版本闸会把幂等重试误判版本冲突——修＝last_ack&gt;=through 在 execute 前返回 reentered=True（不校验旧 expected、不增版本、不写 operation）
  - F336 保留墓碑须独立族且 store 与 application 过滤分责：原地改写 objects/v4-messages 或复用同 id 新 sequence 都破坏 sequence 已提交面（ack 判据）与不可变追加族不变量；store 若过滤过期行则维护看不见候选、ack 的 max sequence 判据被破坏——修＝独立 tombstone 族（latest-wins 折叠）＋store 合并墓碑零过滤、application get/list 过期过滤
- **验证数字**（2026-12-13 本机实测）：`python3 -m pytest tests/v4/ -q` 417 passed＋132 subtests passed（98.2s）；`python3 -m pytest tests/v4/test_p1_knowledge_f338.py tests/test_docs_contract.py tests/test_architecture.py -q` 49 passed（F338 验收命令）。

## API v4 P2 Workflow / Review / Completion / Collaboration（已实现；未接生产）

> 2026-12-15 ingest（Req: F370，ag-2aaaa8）。Source：commits 523ffe2, 0d82bbe, cf02424, b5f42bb, 00fe2cb, 167aaf9, 019f693, 405db5a, 8776568, 7ca1a27, 5badefd, 0234760, 86b868f, 500ad23, 95de430；P2 final gate commit 95de430de99891a5719e22b6e2e2acc37aa0ce46；本节按批准稿逐条落稿。

- Boundary: P0–P2 are implemented and independently reviewed but are not switched into the production entry point. P3/P4 and v3 historical cleanup are separate work.
- Workflow kernel: version-pinned runs, deterministic effect plans, per-effect operation replay, and per-task cancel interlock. New runs select the active version; restarted runs keep their pinned factory.
- ResponseWorkflow: message_id is the stable canonical input; response runs use task_id=message_id for cross-operation dedup. Session IDs and delivery results stay in effect records, not canonical payloads.
- ReviewService: verify_only is the default and records only review_not_required. opencode/command/attestation are optional. Reviews bind exact head/base; failed means blocker/high findings, while error means infrastructure/protocol failure. New combinations supersede old proofs without deleting history.
- OpenCode review gateway: use session.time.updated/idle for turn completion and messages() for the last assistant. alive means existence, not completion; a trailing idle record must not hide the report.
- CompletionWorkflow: commit/OOB result union, accept operation plus pinned completion run, two-phase review/verify/integration/delivery/notify, external awaiting_external handoff, cancel-safe delivery, and outbox recovery.
- Delivery actions: deliver/reverify/wait/nudge/escalate are resource actions. waiting_on and automatic waiter resolution are durable; nudge/escalate append messages without bumping task version.
- Timer: principal-based created_by ownership, pending cap 16, derived overdue, two-UoW firing plus message/receipt, outbox recovery, and auto-cancel on frozen tasks.
- Approval: requester can never execute; worker cannot reply/execute even as nested owner. Reply has two UoWs and recovers attempted decisions. Sibling membership is frozen at primary terminal time and paginated with a persistent cursor.
- Peer collision: advisory outcome only. The claim is written first; malformed scan/env data omits the outcome instead of rejecting or rolling back the write. author_env is an untrusted pointer, never an authority.
- P2 final evidence: 26 new transport tests, tests/v4 798 passed, full Python 2606 passed, bun 129 pass.

## API v4 P3 Plan and Read Model (F366–F370 implemented)

> 2026-12-15 ingest（Req: F370，ag-2aaaa8；F370 出口标注 Req: F378，ag-68daf0）。Source：approved plans /tmp/opencode/agora-v4-p3-plan-read-model.md and /tmp/opencode/agora-v4-p3-operations-resources.md; implemented commits 73a3121 (F366), 4059e20 (F367), 3a45192 (F368), 659a5a7 (F369), 25949bc (F370); independent F370 four gates 127 passed + 251 subtests, tests/v4 925 passed + 858 subtests, full Python 2733 passed + 952 subtests, bun 129 pass; session ses_d97a2a1b7ffey2PIXdRy5S5cIR.

- Plan.apply uses one UoW for PlanApplication, every task, and every after relation. Existing TaskService.create opens its own operation/UoW and is not called directly from apply.
- TaskService.prepare_create is the only pure validation/payload builder; create_in_uow performs the inner authoritative write. Existing task.create calls the same helper inside its own operation (F368).
- PlanApplication content identity is plan_id + plan_version + normalized sorted scope + content hash. New operation IDs for the same identity return already_applied=true without new tasks; overlapping scopes reuse existing labels and create only missing ones (F368).
- Creation order is deterministic Kahn with ready labels sorted. Only scopes are strict after-closed with no applied-dependency exemption. Each task supports at most one merged after predecessor (F368).
- per-label create_operation_id is operation_id:label. Both fields forbid ':', making the pair injective; it supports req_id anchoring, not apply idempotency itself (F368 OCR 2c035c4).
- PlanService.update replay runs after permission and before archived/no-op shortcuts, so archived and derived-state-moved retries still return the first response (F368).
- Board/briefing/doctor are pure projections over task/plan/message/timer/system reads. No persisted board/briefing state, heartbeat, cursor, or auto-start writes are allowed (F369 implemented; F370 HTTP/MCP transport and generated docs completed, commit 25949bc).
- task.list returns items + next_page_token, with board summary computed over the full filtered set rather than the current page. Worker same-repo collaboration is membership-gated and limited to id/title/state/project_dir/worker_env; peer rows cannot expose goals, messages, events, or verification details (F369 implemented, commit 659a5a7, independent gate 115 passed + tests/v4 904 passed).
- PlanHttpV4 adds plan.create/get/list/update/apply/archive, taking the P2C catalog from 46 to 52 actions without changing the MCP shell. Plan write actions are root/dispatcher; reads use service scope. New plan documentation and the task.list schema increment are catalog-generated (F370, commit 25949bc).

## API v4 P3 Operations Boundaries (F371–F377 services implemented; F378 transport implemented)

> 2026-12-15 ingest（Req: F370/F378，ag-2aaaa8/ag-68daf0）。Source：approved operations plan /tmp/opencode/agora-v4-p3-operations-resources.md; implemented commits b0be009 (F371 wiki), ec9dff0 (F372 repo), 315b1b4 (F373 artifact), 5a07c0e (F375 event recovery; F374 belongs to the unrelated mail change), 03f4f41 (F376 ledger), db0bff2 (F377 system), F378 transport/docs/exit by ag-68daf0; F378 exit evidence: final catalog_version 68 actions = P2 46 + plan 6 + operations 16, four gates all green (113 passed + 130 subtests targeted, tests/v4 1125 passed + 1191 subtests, full Python 2934 passed + 1285 subtests, bun 129 pass).

- Wiki (implemented F371): versioned CAS pages; worker writes/deletes only handoff/; tasks/knowledge/system namespaces are service-owned; wiki/tasks is rebuildable export, never task truth. F378 hardening: replace/append run the namespace guard before absent/deleted checks (same order as delete), so an unauthorized probe of a protected-segment page never leaks absence.
- Repo (implemented F372): normalized path identity, task-derived repository union, dormant state CAS/audit, and path-keyset pagination. F378 keeps get/list as internal reads without actor/role parameters; the transport authenticates but fabricates no scope.
- Artifact (implemented F373): deterministic art IDs only for registered gate output directories; bounded tail reads; no arbitrary file access; metadata and tail are secret-redacted. F378 adds the meta.json size gate: over 1MiB is rejected by st_size before any read (get/list same gate, tail unaffected).
- Event (implemented F375): append-only global sequence; public report only for machine kinds and actor comes from authentication; business events use record_internal. The event entry moved from F374 to F375 after an add/add collision with the unrelated mail F374, and the renumbered F375 gate carries the recovery evidence.
- Ledger (implemented F376): export/switch/rollback bind expected_head and completed manifests; root-only mutations; filesystem success before operation record is recovered by manifest, not repeated blindly. F378 adds the self-switch rejection: a new_home resolving to the current home is invalid_argument before replay with zero manifest, zero filesystem, zero operation.
- System (implemented F377): effective config value/source/restart_required without secrets; set_enforce is root-only CAS and idempotent; doctor only composes diagnostic task.list, overdue timer.list, and system.status.
- F378 transport: P3OpsHttpV4(PlanHttpV4) overlays 16 operations actions (wiki4+repo3+artifact2+event2+ledger4+system.set_enforce) taking the catalog to its final 68; status_provider defaults to SystemService.status so system.status returns the full P3 shape; the generated operations document denies system.status, keeping it byte-stable in the identity document.
- Final P3 catalog target: 68 actions = P2 46 + plan 6 + operations 16.
- 2026-12-16 update（Req: F382，ag-0bbf7f）：catalog 68→69——TaskHttpV4 专用叠加表注册 task.dispatch（entry=workflow、mutation=True、expected_version/operation_id 必填；不入 _TASK_SPECS，各子集面渲染同一份 v4-task.md）；派发资格权威＝DispatchWorkflow.start 服务闸（root/task owner，transport roles 三角色仅为投影，foreign worker 403）；同 operation_id 重放同 run、键漂移 idempotency_conflict；dispatch=None invalid_argument。IdentityService.bind_pointer 缝闭合（compose_v4 F379 报备断言）：expected CAS＝现 binding 版本（None→0）、operation_id 派生 pointer 摘要段（bind-pointer-<s<sha16>，revoke/重签新键零死锁）；identity 走 _JoinUowStore join effect 单事务（真件例 run succeeded 证零嵌套 UoW）。计数翻面清单与 assign worker-principal 前置边界见 docs/reqs/entries/F382.md。
- 2026-12-18 update（Req: F423，ag-7bf55b4fc032）：request_schema 的 string property 可带 enum 键（http_v4._S_* 系新建字典——_S 等共享常量被多张 schema 按引用共引，禁就地加 enum）；值同源 model 枚举推导，view/review-mode 两字面量副本由 test_f423_names_valid_values 的 catalog 对账钉漂移。传输校验不读 enum（闸在应用层）；docs/api 渲染产物首部 content_hash 覆盖全 catalog schema——改 property 即哈希漂移，七个 doc_regen_exact 契约测试红，须以渲染器再生文档（勿手改）。
