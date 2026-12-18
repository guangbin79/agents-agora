# dispatcher-orch-cli（编排计划助手：orch 族／apply／briefing 全弧知识）

> Last updated: 2026-12-12
> 归档（Req: F251，ag-9f9642）：F242–F250 九单（2026-12-04/05）——编排单数据面与 lint（F242）、CAS 写入（F243）、plan 推演（F244）、apply 落账（F245）、briefing（F246）、status --why 与 review（F247）、计时测试加固（F248）、真实账本实测缺陷修复（F249）、残留收口（F250）。素材真源＝设计文档 `docs/superpowers/specs/2026-12-04-dispatcher-orch-cli-design.md`（文末「实现后修订」小节即本次对齐）、需求条目 `docs/reqs/entries/F242–F250.md`、`./agora`（单文件约 2500 行）、`./tests/test_agora_orch.py`。
> 2026-12-11 增补（Req: F293，ag-f06939）：失败经验补第 8 条（同仓并行单 worker 按命令串 pkill 误伤兄弟单门内 verify，F292 收口）、运维要点补同仓串行过门看门狗超时条、关系语义行标注 F285 接线恢复。
> 2026-12-12 增补（Req: F310，ag-44480f）：失败经验补第 9–11 条（paths 表漏列连带测试文件、回收类裁定核 created_ms 等时间戳全写路径刷新、在飞需求号撞车处置），源＝遗留项处置弧 F295–F300 与编排单 `orch/interface-leftovers-fix-20261211` 留痕。
- Key files: ./agora、./tests/test_agora_orch.py、./docs/superpowers/specs/2026-12-04-dispatcher-orch-cli-design.md
- See also: [installer](installer.md)（部署＝重跑 install.sh 的机制面）、[interface-surfaces](interface-surfaces.md)（2026-12-10 审计落单坑位：task_create 文档扁平漂移 F261、task_deliver 技能陈旧 F262、CLI root 通道 F260）

## 机制

- **orch 族只碰编排单，不写账本**：`new/relate/lint/plan/review/bind/note` 全族不向 `/v3/task_*` 发请求，测试守住（`tests/test_agora_orch.py` never-writes 用例，Req: F243/F247）**〔Req: F421 过时标注 2026-12-17——`/v3/task_*` 已随 F420 删 v3 栈不复存；orch 族在线调用现走 client_v4 动作面（new/relate 写编排单经 plan.create/plan.update，F401），「不发任务写动作」语义不变〕**。读页可直读 `$AGORA_HOME/wiki`；写必经服务端 CAS（F243），不直写 wiki 文件。
- **apply 是唯一建单入口**：放顶层不进 orch 族，保住「orch 族不碰账本」可测试（设计 §5.11）；`client_key＝orch:<page>:<label>`（F95 服务端幂等键，重跑不出重复任务）；缺省 dry-run，`--apply` 按依赖∪串行拓扑序逐行建单、每行建后回读 `/v3/board` 核对 `after`；失败即停，退出码 3＝已写入未干净完成（F245）。**〔Req: F421 过时标注 2026-12-17——`/v3/board` 已随 F420 删 v3 栈不复存，逐行建后回读流程亦随 F401 退役；现行 `--apply`＝v4 `plan.apply` 动作（服务端单一 UoW 原子建单：任一失败全回滚零残留、重跑 already_applied 幂等领回，旧的「首行败/部分建」退出码 3 消失，见 `./agora` run_apply）〕**
- **briefing 只读**：只读联网（board／doctor）＋view／wiki 本地面，不写任何东西（F246）。
- **关系三种取值的语义与失败语义**：依赖＝b 排在 a 后，恰一个前驱时下发服务端 `after`，前驱 blocked／三连败时服务自动级联取消后继链（`dependency_failed`）——该接线 v2→v3 平移时曾丢失（生产不可达），2026-12-11 由 F285 恢复，本页 2026-12-05 写作此句时实际尚未接线；串行＝只排在单上、不下发 `after`，无级联；独立＝可同波并行。依赖与串行的**机制**分界仍是失败语义（设计 §5.2）；串行对并行的**选择**界线是逻辑先后／预期同段改写（Req: F437——同文件异处不算串行，按独立表态并行）。
- **幂等键与「after 建后不可补」**：`task_update` 只收 `verify_cmd`／`timeout`——`after` 建单后服务端无法补写；且同 `client_key` 幂等只比九个字段，`after` 与 `verify_pending` 不在比较之列。故 apply 按拓扑序建单（前驱先建）、建后回读核对 `after` 兜底「幂等命中但单后来改过关系」（设计 §5.6、F245）。
- **输出预算**：briefing 默认硬顶 60 行／6000 字节——先逐行截 240 字节再触顶折叠、在飞细列最多 10 行、尾部提示 `--full`（`--full` 不设顶）；plan 不设行数硬顶，靠分组聚合控制体积（F246/F249）。

## 架构决策

- **路线 A 轻装 CLI**（设计 §4）：零服务端改动，全部代码落 `./agora` 单文件（stdlib＋既有 `agorad.cutover` 延迟导入），跨 harness 纯 CLI；lint／plan 的服务端规则是客户端近似（容量、放行态字面锚＋漂移守卫测试），真闸在服务端。
- **设计 §10 裁定记录**（历史，勿改写）：v2 九条——apply 放顶层不叫 `orch exec`、关系只在关系表声明（删 after/grp 列）、删 E5、串行不下发 `after`、异仓对默认独立但进评审材料、多前驱不下发 `after`、`client_key＝orch:<page>:<label>`、评审不自动启动、依赖与串行方向由 agent 定；另有第三／四／五轮实现裁定（拓扑序建单、退出码 3 语义、子波拆分确定性规则、四件只做任务管理层面等）。
- **实现后修订**（设计文末小节，F251 补记）：复盘历时起点、最近合并交付倒序、围栏跳过、升级事件终态／视角过滤、机读单绑定权威、链上传导已判、tid 正则收紧、apply 仓解析——以需求条目 F245/F248–F250 为准。

## 失败经验

共同教训：**设计文档与实现的漂移要靠真实账本复测暴露**（F249/F250 都是只读实测发现），修完要回写设计文档（本页与设计文末「实现后修订」即回写）。

1. **复盘历时最初从创建时刻起算、总历时求和**：六单同刻创建、陆续派发的真实账本上求和报 42h48m，墙钟仅约 12.5h——创建时刻含排队等待，不代表执行历时；总历时应是墙钟跨度（最晚终点−最早起点）。（F249 必修1）
2. **最近合并按任务号排序**（取桶尾＝任务号序，不是交付最近）；**围栏代码块里的示例被当成编排单**（设计文档自己的示例块被 `parse_sheet` 认成三个「未建」任务的机读单）；**升级事件未按视角过滤**（实测五行全是其他会话的任务）。（F249 必修2/3/4）
3. **留痕里的任务号被当成该单任务**（简报「在飞 1」与在飞行「无编排单」对不上）；**占位符 `ag-xxxxxx` 被当成任务号**（设计文档示例被显示成一张散文单）——真实账本 view 件名全为小写十六进制，tid 正则收紧为 `ag-[0-9a-f]{6}`。（F250 必修2/3）
4. **计时测试把门体真实耗时当成环境前提**：测试依赖「真实门体在 0.5s 内跑完」，同机另有全量测试在跑时负载一高、看门狗正当触发，误报——修法＝门体桩立返＋性质直接用 `time.monotonic` 表达，去掉裸 sleep 猜时长。（F248）
5. **worker 报 done 后继续改代码，评审锚落后，被门打回**：锚门双件（`.review-loop/.last-reviewed`==HEAD＋`.review-base` 链根）在 done 受理与合并前重验两处无条件校验，锚缺失／落后／偷提交即拒（`done_rejected`／reopened 计连败）——报 done 之后不要再改；改了就重跑评审环再报一次。（F111，`docs/review-loop.md` §1）
6. **终审并行跑全量套件挤占资源，导致验收误报**：验收门的 verify 与其他全量测试同机并行时计时类断言先红——排查误报先看同机负载；计时测试不应依赖墙钟内的真实耗时。（F248 背景）
7. **测试桩的服务线程泄漏让整套测试慢了五倍（Req: F253 修复）**：`tests/test_agora_orch.py` 的 `WikiStub` 用后台线程起 `http.server` 服务，测试收尾只调 `server_close()` 关监听端口、从未调 `shutdown()`。服务循环继续运行，在已关闭的端口上立刻得到事件、接受连接立刻失败、立刻重试，变成空转。泄漏的是 daemon 线程，不阻止进程退出，累积到 24 个，与后续测试争用 CPU 与 GIL：全量测试由约 9 分钟涨到约 46 分钟；一个审批测试单独跑 0.66 秒，接在该文件后面跑约 50 秒。验收门每单跑两遍，单任务在门内由约 22 分钟涨到约 93 分钟（门端 artifact：F252 的 verify 45 分 31 秒、integration_verify 47 分 19 秒；F253 修复后 11 分 28 秒、10 分 13 秒）。引入点是编排单写入任务的评审修正 5ec3e61（2026-12-04，意图是「监听 socket 用毕即释」），此后每个任务新增的桩都沿用了它，七次独立评审均未发现。修法见提交 f722129：`WikiStub.close()` 固定三步，先 `shutdown()`，再 `server_close()`，再等线程退出（超时必须报出、不得静默），可重复调用；全部只关端口的收尾换成它。守卫两条：`test_wikistub_close_stops_serve_thread`（关闭后线程 5 秒内退出、空闲 2 秒 CPU 增长小于 0.2 秒）与模块级 autouse fixture（进模块记线程集合，出模块断言无新增存活线程）。教训四条：①关闭端口不等于停止服务，`socketserver` 的服务循环必须先 `shutdown()` 再 `server_close()`。②新增带后台线程的测试桩，必须同时提供关停方法，并用守卫断言「跑完后线程数回到基线」。③独立评审与改坏检查只验证功能，不覆盖资源释放，也不覆盖测试之间的相互影响。④定位路径：耗时统计；最慢的测试单独跑一次，区分本身慢与被拖慢；拼接实验找出拖慢的文件；探针看跑完后的线程数与空闲 CPU；独立小程序复现机制。
8. **同仓并行单的 worker 按命令串 pkill 误伤兄弟单门内 verify（2026-12-11 飞行事故，F292 收口）**：h1 单 worker 执行 `pkill -f "pytest tests/ -q"` 清理自己的基线测试，按命令串全系统匹配命中兄弟单（ag-485141）门内正在跑的同名集成 verify（rc=-15，verify-infra 驻留），worker 自判「只杀了自己的进程」而不自知；派发方 `agora reverify` 重排后通过，并给全部在飞 worker 下发纪律。根因＝v3 两处 BOOT（首派 tasksvc._dispatch_as、重注入 compose.Recover.reinject）都丢了 v2 的「构建退净」进程归属纪律段（pgrep 只认 cmdline 命中本 env 路径的进程行，禁按命令串 pkill/killall/pgrep 后接 kill），worker 未被任何下发文本告知。修复＝F292（tasksvc 定义 BOOT_PROCESS_SCOPE 常量，两处 BOOT 同源引用，3858fc0）。教训：同机多 agent 并行时门内 verify 与 worker 进程同机同命令行，任何模式杀进程都会打到门；框架平移时纪律段是 BOOT 的一部分，逐段核对去向，不能只搬功能码。
9. **paths 表漏列被裁定连带修改的测试文件（2026-12-11/12 遗留项弧，本批犯了两次）**：改首派凭据指针消息类型连带 `tests/test_v3_server.py`（TestGroupCrossChainNote 按 kind 过滤的两处断言，不改即红——worker 自行授权，派发方事后追认）；给插件缓存条目加 cachedAt 连带 `agora-plugin/core/inject.test.ts`（12 处 toEqual 全量形状期望——worker 先问后落被追认）。定式：裁定会「改类型」或「加字段」时，先 grep 断言其全量形状的测试（toEqual 全量字面量、按 kind 过滤的用例），把这些文件直接列进 paths 表（F296/F298，Req: F310）。
10. **回收与过期类裁定要核时间戳在所有写路径上的刷新（F298 的 must-fix 由独立终审兜住，F300 返修）**：会话牌回收按 created_ms 判龄，但 `_rebind_locked` 改绑沿用旧 created_ms——30 天前签发、最近换号的活牌被回收步误删，且被删行是换号血统链唯一载体（血统补拉与血统内回席永久失效、不可重建）。测试全绿、门也通过，must-fix 是独立终审抓到的；修复＝改绑时刷 created_ms（年龄＝距上次签发或改绑）＋sweep 审计写入加容错（6825ff3，Req: F300）。教训：回收／删除／过期类裁定逐条核对「年龄依据的时间戳」在签发、重签、改绑、轮换各写路径上是否刷新；goal 里的停止条件示例是兜底，不能替代派发方建单前自己核对；应用级单 diff 再小也做独立终审（Req: F310）。
11. **在飞单需求号撞车的处置流程（F294 撞车改 F299）**：编排时未察觉 F294 已被同仓另一条线的在飞单占用——旧版 `agora apply` 不随建单下发 req_id，服务端查重被绕过。处置四步，全程不动对方在飞单：answer 通知 worker 改号；task_update 重登记验收命令；改编排单单行与 goal；经 staff_board 与对方互换号段（本线 F295–F299，对方 F305–F309）。（Req: F310；注：agora apply 现已随建单下发 req_id，撞号在 create 时即被服务端查重拦下）

12. **轮换/删除凭据必须同步重写引用它的启动时 descriptor（F400 实证）**：v4 credential.rotate_root 换新牌落新 sha 目录并清旧目录，但 root.json（serve_forever_v4 启动时写一次）不随轮换重写——CLI discover 读 stale token_file 即全断（agora rotate-root 回读恒失败）。goal 原文「经 root.json 回读」被服务端行为证伪，CLI 改经响应 token_file＋_safe_rel 过闸回读新牌（F400）；root.json 轮换后重写归后续服务端单。教训：「启动时写一次的 descriptor」凡引用可轮换/可清理的下游文件，轮换链路必须同步重写 descriptor——否则凭据轮换＝发现面自杀；任务单里对既有行为的回读路径假设，实现前先对服务端源码核一遍写路径。

## 运维要点

- **部署＝重跑 install.sh**：`agora` 与 skills 是快照拷贝（`cp -f` 到 `~/.local/bin/agora`），改后不重跑不生效（设计 §3；索引「enforce 部署缝隙」同源）。
- **apply 的仓解析规则**（F245 `resolve_repo`）：绝对路径直接用（须存在）；相对名（basename）依次试「当前目录/<repo>」「当前目录的父目录/<repo>」（同级仓拓扑），都不存在报错并提示写绝对路径——dispatcher 工作目录不在目标仓同级时必须写绝对路径。
- **派发模型提醒的依据**：plan 提醒行文案「model 不在已绑定模型清单（doctor.models），派发前自行确认可用」（F249 可选6）——doctor.models 只是配置里绑定过的模型清单，不是供应商目录全集；判定＝单上 model 列与 doctor.models 的差集，不做可用性探测。
- **同仓串行过门下派发看门狗超时（exit 1）是常态**：同仓任务过门串行，后到的单等门必超时，`agora watch` 退出 1 不代表任务失败——重挂 watch 即可（2026-12-11 二审弧实测；源＝经验 20261211-204525-88c5 Tips）。
