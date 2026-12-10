# Interface surfaces（接口面全貌与 2026-12-10 审计弧）

> Last updated: 2026-12-10
> 收尾沉淀（Req: F273，ag-1e5497）：2026-12-10 全接口审计的修复单 F259–F272 与执行期单 F274/F276–F279 全部合并后的主干状态。素材真源＝plaza `wiki/orch/interface-audit-fix-20261210.md`（20 张单背景／裁定／留痕）、`./docs/reqs/entries/F259.md`–`F272.md` 与 `F274/F276/F277/F278/F279.md`、经验记录 `~/.agent-experiences/experiences/20261210-101919-0950.md`。
- **生效前提**（2026-12-10 派发方更正 x1b，已核实部署事实）：
  - 2026-12-10 18:57 广场收干自动化执行 `./install.sh` 并重启 agorad（`systemctl --user restart agorad`，新进程 18:57:43）；部署目录载荷（`$AGORA_HOME/.agora/agorad/`）写入时刻 18:57:36，`$AGORA_HOME/.agora/service.json` 所记进程 started＝18:57:46。
  - 2026-12-10 23:36 派发方执行 `./install.sh`，退出 0。
  - 2026-12-10 23:38 重启 agorad（`systemctl --user restart agorad`），新进程 23:38:43 启动。
  - 来源：`$AGORA_HOME/.agora/service.json` 所记进程 started＝23:38:46；部署目录载荷（`$AGORA_HOME/.agora/agorad/`）写入时刻 23:36:13。
  - 已在运行代码里：18:57 之前合并的全部——审计修复 F259–F267 与同弧 F269/F271、执行期单 F274（断点续作）、F276（完工后冻结）、F277、F278（指针守卫），以及另一条线的 F275。
  - 已于 2026-12-10 23:38 部署生效：F268（root 凭据生命周期）、F270（终态集单源）、F272（schema）、F279（会话归属）、F280（续作被拒烧预算）。
- Key files: ./agorad/、./agora、./board_tui.py、./agora-plugin/、./dsh-shim/、./pi-shim/
- See also: [multi-harness](multi-harness.md)（危险工具门三宿主接线）、[session-lifecycle](session-lifecycle.md)（续修态重建与断点续作）、[dispatcher-orch-cli](dispatcher-orch-cli.md)（编排面与 CLI 通道）、[installer](installer.md)（部署＝生效开关）

## 模块信息：接口面清单（主干现状，2026-12-10 实测）

- **Id:** interface-surfaces/surface-inventory
- **Source:** ./agorad/serverv3.py（`v3_mcp_tools()` 实测 25）＋./agora --help＋./board_tui.py＋./agorad/contracts.py CATALOG
- MCP 面＝25 工具：./agorad/contracts.py CATALOG 22 canonical＋3 旧名别名（check_mail/post/reverify 混入 tools/list；F275 落地 staff_board 后由审计时 24 变 25）
- HTTP 面 1＝/v3：POST /v3/<tool> 角色矩阵鉴权＋GET /v3/tools 公开 schema 目录（回环单用户模型，无密钥面）
- HTTP 面 2＝legacy 根路由：v2 兼容形状（扁平 task_create 等）＋root-only 内部端点（task_nudge、task_alarm、cred_for_sid、gate_deny、approval_check、approval_execute＋F260/F268 新增 /root_rotate、/cred_revoke）
- HTTP 面 3＝GET 三端：/view（HTML 视图，board 同级鉴权）、/health（doctor 同级鉴权）、/v3/tools（公开）
- CLI 面＝./agora 单文件 16 动词（--help 实测）：dispatch、watch、status、cancel、reverify、enforce、rotate-root、revoke、apply、briefing、export、backup、switch、rollback、ledger、orch；root-only 能力自此经 CLI 可达（F260/F268）
- TUI 面＝agora-board（./board_tui.py，安装拷贝件，不 import agorad）：失控高亮类 _KINDS 与 ./agorad/domain.py `DeliveryPolicy.ESCALATES` 10 类逐项互锁（F269），字面量靠测试互锁
- 插件与 shim 面＝./agora-plugin/（opencode：写闸＋危险门＋附牌钩子）；./dsh-shim/ 与 ./pi-shim/ 源级复用 agora-plugin/core 判定（F263）；BOOT 审批工具名按宿主分流（opencode agora_approval_request；dsh/pi mcp__agora__approval_request）
- 文件与配置面＝$AGORA_HOME：state/journal.git 账本、view/ 派生树、wiki/（tasks/ 服务独占〔F259 起真有写者〕、handoff/ worker 专属〔F264〕、orch|why|reported 派发方）、credentials/ 角色牌；宿主 ~/.agora-home 单行指针；agorad.env 旋钮；仓内 .agora/dangerous-tools 名册（F225）
- 能力可达矩阵要点：enforce／rotate-root／revoke＝CLI 专有（enforce 在 MCP 面 roles=root，主会话经 MCP 恒 403）；换号愈合＝root 牌＋X-Agora-Sid 头对六任务工具公共前置（F260）；worker 写面＝wiki 仅 handoff/＋env 工作树（写闸与危险门辖）；读面投影＝board 明细带 group、cancel_reason、blocked_reason、pending_cancel、approvals、timers（F266）；断点续作与席位唯一＝healthsvc 自动面非工具面（F274/F279）

## 策略：审计三标尺

- **Id:** interface-surfaces/audit-rulers
- **Source:** plaza `wiki/orch/interface-audit-fix-20261210.md`（goals 与留痕节）
- 正交＝一个能力一个入口、一个概念一种表示；取证＝「能力乘面」矩阵清点，每类能力列出全部可达面
- 闭合＝每个状态有出口、每个资源有读有写有撤销、每个面在真实接线下可达、目录覆盖全部端点；取证＝状态机逐态找出口＋实机目录核（审计时 $AGORA_HOME/wiki/tasks 缺席＝任务页死面）＋定义点 grep 调用方（零生产调用方＝死面）
- 自洽＝文档与代码一致、副本常量之间一致、同一响应内约定一致；取证＝文档写法过真实校验器实测（validate_task_create 实拒扁平体）、副本字面量全集比对、实机账本 kind 计数取证
- 核心教训：面的可达性必须在真实接线下核——测试里 root 牌可达不等于生产可达（插件只附会话牌，root-only MCP 工具在生产接线下自相矛盾）；「服务独占」命名空间要核有没有写者；被指向的产物先查目录再查调用点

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
- Tradeoff：GET /v3/tools 计数不反映凭据运维面（工具面≠能力全集）；dispatcher 牌自动回收仍无（另案）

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
- 4. 6 个端点不在 CATALOG（task_nudge、task_alarm、cred_for_sid、gate_deny、approval_check、approval_execute），校验与角色判定手写；其中 4 个无鉴权，approval_execute 是写面且 actor 取自请求体；README 的 Safety Model 未披露；GET /view 无消费者。
- 5. 被拒信号两种风格（done 拒收是 400，verify 预检拒与 worker_busy 是 200 加标志位）；返回键与入参不对称（timer 对 timer_id、approval 对 approval_id、message 对 peer 的 id）；retryable 字段无人消费。
- 6. 幂等键同名异称（client_key 对 approval_key），三套命名空间；task_create 的幂等比对不含 after、quick、timeout、group。
- 7. 建后不可变字段没有修改面（after、group、goal、project_dir、target_branch、review_cmd、quick）；task_update 名实不符，只能登记 verify。
- 8. MCP 壳：ping 回 -32601；arguments 非对象抛 AttributeError 后回 id 为 null 的应答；错误码表与 contracts 是两份字面量。
- 9. CLI 退出码 1 多义；dispatch 把 blocked 与 cancelled 也算退出 0。
- 10. 文档陈旧引用若干：技能注引已删的 agorad/core 路径、名册热载的说法与 scope.ts 相反、READ_HINT 仍提 tasks.jsonl 与 events.jsonl、doctor 分组描述过时、marks 零文档、README 配置表缺 7 个旋钮。
- 11. BOOT 双源：reinject BOOT 缺危险工具行与协作行，且不内联 goal。
- 12. worker 可见的拒因指向它无权调用的 board。
- 13. 名册修改没有工具或 CLI 面，doctor 不显示休眠仓。

### 执行期已知缺口（2026-12-10 飞行中发现，未收口）

- 断点续作的预算与退避只在 worker 无响应时生效——「唤醒后被供应商再次拒绝且其间无产出」按新 episode 重置预算回首档，持续限流下无限续作且不升级；续修单待用户裁定是否建。**已由 F280 修复，已部署生效（2026-12-10 23:38）**（注入时刻起零成功产出的新错误尾不再重臂，尝试烧预算退避递增）。Source: ./docs/reqs/entries/F274.md（编排单留痕 17:42）；修复条目 Source: ./docs/reqs/entries/F280.md
- 指针守卫只挡「新 home 非现存目录」——AGORA_HOME 指向真实存在的临时目录、宿主直拉 MCP 壳仍会覆盖指针。Source: ./docs/reqs/entries/F278.md
- 巡检 20 分钟僵态判定不识别「挂起定时器的等待」（x4 被误报一次）；「复活」以会话记录新鲜度（20min 窗）判定——重启后未被恢复的会话被误认一次，恢复回落僵态梯子（延迟不丢任务）。Source: ./docs/reqs/entries/F279.md（编排单留痕 16:38、18:41）
- 需求号预留没有跨线可见的登记面——两线各自查主干当时无撞号仍相撞（F275 撞号、x2 改号 F279 即实例）。Source: ./docs/reqs/entries/F279.md（编排单留痕 18:53）
- 停手提示对每个（任务，旧会话）只注入一次且为内存态——服务重启清零，对不服从的会话无二次提醒，需派发方人工处置。Source: ./docs/reqs/entries/F279.md（编排单留痕 18:41）
