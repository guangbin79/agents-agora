# dispatch-decomposition（派发分解失衡收口：机制／证据／教训）

> Last updated: 2026-12-12
> 归档（Req: F308，ag-7a64e1）：2026-12-11 对 443 单账本的「派发时需求分解是否合理」实证分析收口——六处失衡经五张同仓修复单（F294/F305/F306/F307/F308）＋一张 issue-agent 跨仓单落进规则与代码。素材真源＝证据页 `$AGORA_HOME/wiki/spec/dispatch-decomposition-analysis-20261211.md`、编排单 `$AGORA_HOME/wiki/orch/dispatch-decomposition-rebalance-20261211.md`、设计 `docs/superpowers/specs/2026-12-11-dispatch-decomposition-rebalance-design.md`、需求条目 `docs/reqs/entries/F294.md`＋F305–F308。
- Key files: skills/agora-dispatch/SKILL.md、skills/agora-dispatch-gate/SKILL.md、./agora（orch lint E14/E15）、agorad/workflows/dispatch.py（派发工作流效果链）、agorad/access/completion_host.py（verify 真执行面）〔Req: F420——v3 的 tasksvc.py/gateverify.py 门体已删，此处指向 v4 落点〕
- See also: [dispatcher-orch-cli](dispatcher-orch-cli.md)（orch 机制面：regress 行/lint/apply）、[interface-surfaces](interface-surfaces.md)（MCP 工具面）

## 机制

- **单层扁平派发**：需求分解归 dispatcher；worker 遇到拆分一律 post(question) 回报上级建兄弟任务。服务端嵌套机制（F37 继承/回传）保留但不作分解手段。
- **orch 硬纪律**：同会话同仓连发 ≥3 张必先走 `agora orch`；机读块 `regress: <label>` 声明全量回归承接单，lint E14（缺行/坏格式/pending 承接单）＋E15（承接单未覆盖全同仓）机械强制（F307）。单张直派满足任一条件（预期 >100 行、涉服务端/门体、verify 非现成模板）派发前送全新上下文只读评审（gate §4「单张直派」）。
- **quick 退役**：`execution.quick=true` 建单即拒（invalid_argument，报因含 F306）；同类小活合并成一张单；历史 quick 行包络量测与 base 探针豁免不变。
- **契约放权**：goal 逐字给定文本被评审环挑错，worker 可自行修正并在报告逐条说明；改需求语义/验收断言才停手提问。反向约束＝gate §3「goal 写什么」：指挥官只写目标/裁定/断言清单/边界，不逐字代写 How。
- **验收命令左移**：登记面 F99/F123 卫生闸恢复（F294）；base-red 探针派发时前置（`AGORA_DISPATCH_PROBE_TIMEOUT` 缺省 30s；绿＝无判别力当场拒派 conflict＋审计 `dispatch_rejected_verify_nondiscriminating`，F305）。
- **verify 分层与只读收口**：中间单针对性验证、承接单跑一次全量（regress 行）；纯文档单不跑全量套件与构建；OOB 只读任务 done(body=交付物引用) 收尾、no-op 申报不自动取消（F306）。

## 证据（账本 443 单，2026-11-29 至 12-11）

| 队列 | 单数 | 闭环／取消 | 生产码中位(行) | 打回率 |
|---|---:|---:|---:|---:|
| adhoc | 313 | 276／37 | 27 | 22.5% |
| orch | 35 | 33／2 | 21 | 9.1% |
| issue_agent | 81 | 76／4 | 48 | 46.9% |
| oob | 14 | 4／10 | — | 0% |

同仓对照（agents-agora）：orch 打回率 6.5% 对 adhoc 23.1%；base-red 拒收 0 对 5。其余关键数字见设计文档证据表。

## 教训

1. **隐性批拆簇是同仓冲突之源**：adhoc 313 单里 247 单（79%）落在同会话同仓 4h 批拆簇，75% 的簇没有 after、39 簇改重叠文件——「多单不编单」不是风格问题，是 26 对并发同文件修改的事实冲突源。
2. **指挥官代写 How 代价最高**：19,898 字 goal 改 159 行（ag-5c38d9）；逐字文本与环境事实冲突时 worker 只能停手（ag-c20be3、ag-c78c1b）——代写省下的思考全变成往返。解法双向：dispatcher 少写（goal 写什么）＋worker 敢改（契约放权）。
3. **验收命令的修正越早越便宜**：12 单 base-red 拒收全部发生在 worker 干完之后（783 分钟沉没）；派发时刻派发方上下文最热——探针前移把「门里打回」变成「派发秒改」。
4. **车道设计要核对结构可行性**：quick 的「≥2 次 merged 同命令」判定在唯一 verify 纪律下结构性无法满足（443 单用 1 次）——上车道前先算账本分布，别建结构性空转的车道。
5. **worker 提问是传感器，不是噪音**：127 条提问里 36% 源于验收命令缺陷/base-red、32% 源于逐字文本与计划错——分工原则＝worker 侧停止条件＋提问不变，dispatcher 侧加强机械闸与反馈时机。
