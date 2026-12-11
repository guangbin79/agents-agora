# 派发分解失衡修复——设计裁定（2026-12-11/12）

> 状态：已实施（五张同仓单＋一张跨仓单，见文末执行映射）。
> 素材真源：证据页 `$AGORA_HOME/wiki/spec/dispatch-decomposition-analysis-20261211.md`；编排单 `$AGORA_HOME/wiki/orch/dispatch-decomposition-rebalance-20261211.md`。本页是裁定落盘，页内数字照证据页。

## 背景

2026-12-11 对 `$AGORA_HOME/view/` 全量 443 单（2026-11-29 至 12-11）做了「派发时需求分解是否合理」的实证分析。结论：单任务体量合理（adhoc 生产码中位 27 行），但存在六处失衡——多任务不编单、粒度两极、指挥官代写 How、嵌套车道闲置、验收命令是头号返工源、预算与门税失真；另查出 v3 平移丢失 F99/F123 登记面卫生闸（单独建单 F294）。用户裁定（2026-12-11）：base-red 前置与 verify 分层都做；退役 quick；定调单层扁平派发；契约放权与单张大单也送二审。分工原则：**worker 侧的停止条件加提问保持不变**（它是环境内事实的传感器）；**dispatcher 侧加强的是机械闸与反馈时机，同时少写**。

## 六项裁定

1. **多任务不编单 → orch 硬纪律＋全量回归承接单**。同会话同仓连发 3 张及以上必须先走 `agora orch` 编排（skills/agora-dispatch §1 升级为硬纪律）；编排单机读块新增 `regress: <label>` 行声明全量回归承接单，lint E14/E15 机械强制「承接单存在、verify 已登记、覆盖全部同仓任务」（F307）。单张直派满足任一条件（预期改动超 100 行、涉服务端或门体、verify 非现成模板）也在派发前送一次全新上下文的只读评审（agora-dispatch-gate §4 第 5 步「单张直派」）。
2. **粒度两极 → quick 车道退役＋同类小活合并**。`task_create(execution.quick=true)` 建单即拒（invalid_argument，报因含 F306）：F65/F67 的「同仓 ≥2 次 merged 唯一最高频命令」历史判定结构性无法满足（443 单只用过 1 次，16 仓里 14 仓 verify.cmd 最大重复次数为 1）。收口方向改为「同类小活合并成一张单走正规派发」；历史 quick 行的门内包络量测与 base 探针豁免保留（F306）。微任务的另一半病灶（纯文档单跑全量套件/构建）由 verify 分层裁定第 6 条收敛。
3. **指挥官代写 How → goal 写什么＋契约放权**。agora-dispatch-gate §3 增「goal 写什么」：指挥官只写目标、裁定、断言清单与边界，实现细节（成段文案、行号、内部符号名）不逐字代写，除非交付物本身就是那段文本；§6 增逐字代写 Pitfall（ag-5c38d9：19,898 字 goal 改 159 行；ag-c20be3、ag-c78c1b：worker 判逐字文本与环境事实冲突而停手）。配套 agora-dispatch §2 增「契约放权」：goal 里逐字给定的文本被评审环挑出问题时，worker 可自行修正并在最终报告逐条说明，只有修正会改变需求语义或验收断言时才停手提问——固定尾模板同步带上这半句，让 worker 读得到。
4. **嵌套车道闲置 → 单层扁平定调**。需求分解全部归 dispatcher：worker 遇到需要拆分一律 post(question) 回报上级建兄弟任务，不自拆（skills/agora-dispatch §1「单层扁平派发」）。服务端嵌套机制保留（F37 继承/回传契约不变）但不作分解手段——账本实证 443 单 chain_depth 全为 1、worker 建子任务 0 次，且 F37 子任务强制继承父 verify，拆出的子任务无法有自己的验收。
5. **验收命令是头号返工源 → 探针前移＋登记面卫生闸恢复**。base-red 探针从门内前移到派发时刻：`task_dispatch` 在刚建好的 env（干净 base 树）上、签 worker 牌前同步试跑一次 verify，上限 `AGORA_DISPATCH_PROBE_TIMEOUT`（缺省 30 秒）；红写探针缓存照常派发、绿（无判别力）当场拒派（conflict，审计 `dispatch_rejected_verify_nondiscriminating`）——派发那一刻派发方上下文最热，改一条 verify 是秒级的事（F305）。登记面预检恢复 v2 语义：create 显式 verify.cmd/review_cmd、task_update 登记均过 F99/F123 卫生闸，脏命令登记即拒、零副作用（F294）。
6. **预算与门税失真 → verify 分层＋只读收口纠偏**。多单编排的中间单只跑针对性验证，全量回归由承接单跑一次；纯文档单不跑全量套件与构建；承接单闭环前不推 origin、不部署（skills/agora-dispatch §3）。只读任务（deliverable=out_of_band）以 done(body=交付物引用) 收尾、不走 no-op 申报——两处 BOOT 按任务类型分流，noop 自动归档分支加类型守卫（F306），终结「同一类任务两种结局」（14 张里 10 张被取消、4 张正常 closed）。

## 证据表（照证据页）

| 队列 | 单数 | 闭环／取消 | 生产码中位(行) | 总变更中位(行) | 打回率 |
|---|---:|---:|---:|---:|---:|
| adhoc（主会话手工逐单派发） | 313 | 276／37 | 27 | 99 | 22.5% |
| orch（`agora orch` 编排单） | 35 | 33／2 | 21 | 205 | 9.1% |
| issue_agent（issue-agent 外部工单） | 81 | 76／4 | 48 | 325 | 46.9% |
| oob（`out_of_band` 只读） | 14 | 4／10 | 无提交 | 无提交 | 0% |

同仓受控对照（agents-agora，orch 32 单对 adhoc 54 单）：打回率 6.5% 对 23.1%；触发 worker 提问 9.4% 对 14.8%；base-red 拒收 0 对 5。

关键数字：adhoc 313 单里 247 单（79%）落在同会话同仓 4 小时隐性批拆簇（57 簇；43 簇即 75% 无 after、39 簇改重叠文件产生 26 对并发同文件修改；3 单以上批次走 orch 仅 3/17）；adhoc 闭环单 27% 总变更 ≤30 行；纯文档单 58 张里 21 张 verify 含全量套件或 C++ 构建；含「逐字落盘／原样入库」的 goal 占 adhoc 21%、orch 20%；base-red 拒收 12 单 14 次全部发生在 worker 干完之后（累计 783 分钟执行）；adhoc 46 单派发后重登记 verify（71 次）；带时间预算 93 单里 25 单超预算仅 5 单上报；agents-agora 集成 verify 中位 8.1 分钟、orch 单建单到闭环中位 158 分钟（执行仅占 37 分钟）；issue_agent 42 次门审打回里 38 次是证据审计形式性失败、零需求级发现。

## 落选方案

- **Router 按工单产出验收命令**：违背 issue-agent 的命令作者域闸（验收命令只能来自实例可信配置）。
- **树未变时跳过集成 verify**：弱化对 env 内未提交状态的防护。
- **base-red 异步前置（线程加队列）**：合规 verify 的首段在 base 上秒退，探针本就便宜，同步带上限即可。

## 执行映射

| 裁定 | 需求 | 任务 |
|---|---|---|
| 登记面卫生闸恢复 | F294 | ag-15d0a9（merged 0af6477） |
| 探针派发时前置 | F305 | ag-09dd0a（merged 8387818） |
| quick 退役＋只读收口 | F306 | ag-20daf5（merged 7fb4c5b） |
| regress 承接单声明 | F307 | ag-ba15ae（merged 346179a） |
| issue-agent 拆分门槛/零提交断言/门审证据 | （异仓，无需求号） | ag-e5d62a（issue-agent 仓，8d077f1） |
| 本页＋技能/README/知识库落盘 | F308 | ag-7a64e1 |
