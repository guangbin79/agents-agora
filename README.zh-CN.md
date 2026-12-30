# agents-agora

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)](https://www.python.org)

[English](README.md) | [简体中文](README.zh-CN.md)

面向 coding agents 的多 agent 委托协作层。装上即把你的主会话升级为**编排 agent**——**LLM 规划，机器验证**。每任务独立 git worktree，只有验证过的代码才会被合并。worker 就是普通的 coding-agent 会话——AGENTS.md 等仓内约定在 worker 里照常生效。

一个控制面，三种 harness：

| Harness | 角色 | worker 形态 |
|---|---|---|
| [opencode](https://opencode.ai) v2 | 原生调度面 | 本机会话 |
| dsh | 容器化 worker | docker，全链：BOOT → 凭据 → 受闸作业 → 容器内提交 → done |
| pi | 容器化 worker | docker，同款全链 |

> **Super Agent 三支柱**：本仓为「调度」支柱（Router）。另两根：[silicon-memory](https://github.com/guangbin79/silicon-memory)（存算分离：记忆/状态层）· [coding-gates](https://github.com/guangbin79/coding-gates)（质量监督门）。三仓协同构成 super agent 实现。

![Super Agent 三支柱架构](docs/img/super-agent-pillars.png)

```text
你：  "修一下 repoB 的登录 bug，跑 pytest -q，绿了就合并"
agora：  └─ 在隔离的 git worktree 里派一个 worker
           worker 修复 → 服务亲自跑 pytest → 评审绿 → ff-only 合并
你：  "进展如何？"   →   看板：✅ 已合并
```

一句话说清差异：**LLM 握方向盘，机器握刹车。** 编排权——跑什么、什么顺序、何时重排——留在对话里，运行中浮现的意图（*"把同样的修复再应用到 repoB 和 repoC"*）当场变成新调度。而这里 agent 不能给自己的作业打分：verify 命令在服务侧执行而非 worker 侧——绿＝测试真的在要合并的那个提交上跑过。

> **真实使用数据** —— 单人自用（2026-11-29 起，非基准测试）：**761 个任务**派发 · **2,391 次机器 verify/review 运行** · **66,393 条 append-only journal 事务**。

## 快速开始

前置：[opencode](https://opencode.ai) v2（`curl -fsSL https://opencode.ai/v2/install | bash`）、`git`、`python3` ≥ 3.10（仅标准库，零 pip 依赖）。派发 dsh/pi harness 任务另需 docker 与对应 worker 镜像（`dsh-shim/`／`pi-shim/` 自建）。**平台状态**：Linux 日常使用已验证；macOS 代码路径就绪（无 `setsid` 回落 `nohup`）但未真机验证；Windows 仅限 WSL。

```bash
git clone https://github.com/guangbin79/agents-agora.git
cd agents-agora && ./install.sh
```

PyPI 安装路——与上等价，无需 clone（上方 git 路保留为源码形态）：

```bash
pipx install agents-agora
agora-install
```

装完即用。安装脚本幂等（可重复跑）；注册 MCP、复制插件与 skills，root 凭据落在 `$AGORA_HOME/.agora/root.token`（0600）。

之后正常和 opencode 会话对话即可：

| 你说 | 发生什么 |
|---|---|
| *"让 agent 修 repoY 的 X，用 `pytest -q` 验证"* | 建任务，worker 派发进独立 worktree |
| *"进展如何？"* | 实时看板：五桶、依赖链、失控告警流 |
| *"停掉那个任务"* | 级联取消（带确认） |
| *"repoA 升级依赖，然后把同样的修复应用到 repoB 和 repoC"* | `after:` 依赖链——B、C 等 A；无关仓并行 |

独立仪表盘：`agora-board`（vi 键位 TUI）。更新：`git pull && ./install.sh`。

## 安装安全说明

安全扫描器标记的点，摊开说清：

- `./install.sh` **无网络请求、无需 sudo** —— 只做本地文件拷贝。仅写入：`$AGORA_HOME`（缺省 `~/.agents-agora-plaza`）、`~/.local/bin/agora`、opencode 配置目录（插件＋skills＋MCP 注册）。
- `install.sh` 里的 `rm -rf` 仅命中三个自属路径：`$AGORA_HOME/.agora/agorad`、其 `__pycache__`、被替换的旧 `agora-plugin` 目录。永不触碰 `$HOME` 与你的仓库。
- `./uninstall.sh` 按枚举足迹清单删除，前置「原样输入 home 路径」确认闸。缺省保留 `$AGORA_HOME`（root.token／任务数据不丢），且永不触碰任务 worktree 与 worker 容器。
- 本 README 唯一的 `curl | bash` 属 opencode 自家安装器；本仓安装路是 `git clone && ./install.sh`，每一行都先可读后执行。
- 服务只绑 127.0.0.1；信任模型见「安全模型」一节。

## 定位

| | LLM 主导编排 | 机器执行质量门 |
|---|:---:|:---:|
| 任务图编排器（一次规划、执行静态图） | ✗ | ✓ |
| Agent 集群框架 | ✓ | ✗（agent 自报） |
| **agents-agora** | ✓ | ✓ |

编排需要模型的灵活性——真实意图在对话中浮现，不在预先的计划里；合并质量不能信任 agent——必须在 agent 伪造不了的地方执行。多数项目只占一边；agora 押注你两者都要。

把会话变成编排器并非独此一家——子代理树也能做。开源且模型中立的栈上独有的，是**让编排者保持诚实的控制面**：verify 门、角色分权凭据、只追加审计，作为 agent 改写不了的独立服务运行。原生工具明天可能收编这些；今天这个缝是真实的。

这套控制面实际买到两件事：

- **单仓：强制 worktree 写入。** 插件闸＋会话牌把 agent 的每次编辑都钉进任务自己的 worktree——主检出永不被碰。约定升级为机制。
- **多仓：一个根 agent，兄弟仓协同。** 挂在父目录的单会话用 `after:` 编排跨仓链——下游任务经 `../` 兄弟目录看到上游仓的合并形态；无关仓并行。

## 诚实的代价

同样是你可能不选它的理由：

- 建单时 `verify.cmd` 写错会卡死任务——安全方向失败：worker 改不了 verify，最坏是卡任务、绝不是脏合并
- 主会话上下文是编排瓶颈——所以才有 `agora-board`：五桶状态一眼尽收，不烧对话窗口
- 每个调度决策都是一次模型调用——任务能预先分解成干净静态图的场景，零 token 编排器更便宜也更可复现
- 多 harness 容器 worker（dsh/pi）带生命周期负担：env 内每任务 worker home（`.dsh-worker-home`／`.pi-worker-home`）、需自建并保持 git 面新鲜的 docker 镜像、agorad 进程 env 携模型 API key（`GLM_API_KEY`）

## 工作原理

```text
人 ──▶ 主会话（skills: agora-dispatch / agora-dispatch-gate / agora-ops）
           │  MCP（22 工具）
           ▼
      agorad — localhost 上的 Python stdlib 服务
      状态权威（git journal） · verify 门 · 自动合并 · 消息路由 · 崩溃恢复 · 审计
           │
      各任务 git worktree（强制隔离；worker＝opencode 本机会话或 dsh/pi 容器）
```

任务生命周期：`创建 → 派发 → worker 干活 → verify（服务真跑）→ 自动合并（ff-only）→ 关闭`

### 架构一览

| 构件 | 职责 |
|---|---|
| `agorad/` | 内核：Python stdlib 服务，持有状态权威（只追加 git journal `state/journal.git`＋派生 `view/`）、verify/合并双门、消息路由、崩溃恢复、审计。内部：`verify_hygiene.py`＝命令预检，`gitstore.py`＝journal 引擎，`gateverify.py`/`gatedelivery.py`＝闸体，`serverv3.py`＝HTTP/MCP 面。 |
| `agora-plugin/` | opencode 会话插件：写闸＋凭据引导——worker 的每次编辑都被钉在其任务 worktree 内。 |
| `dsh-shim/` / `pi-shim/` | 容器化 worker harness（docker）：BOOT → 凭据 → 闸内干活 → 容器内提交 → done。 |
| `agora_mcp.py`、`skills/`、`board_tui.py` | 主会话接触面：MCP 工具面、派发 skills、独立看板。 |

**信任模型——单机内核。** 同机同用户：与 docker 单机引擎同一假设；边界防的是智能体幻觉与误操作，不是恶意进程（[完整信任模型](docs/verify-gate.md)；接受的风险见[安全模型](#安全模型)）。内核已保留多机扩展真正要用的语义；节点同步是未写的下一层，不是架构缺陷。

装好后，你的会话获得三个 skill（agora-dispatch / agora-dispatch-gate / agora-ops）与 22 个 MCP 工具。没有后台规划器：与你对话的模型**就是**编排者，agorad 只做状态权威——verify 执行者、合并门、消息路由、审计账本。

状态权威是 git-only 账本——只追加 git journal＋派生平铺视图供人/脚本直读；无 JSONL、无 SQLite（细节：[docs/delivery-semantics.md](docs/delivery-semantics.md)）。

## 两道质量闸

两道闸把守每次合并，都跑在 agent 伪造不了的地方：

- **verify 门**——建单登记的验收命令由服务亲自执行：任务 worktree 真跑一次，集成 worktree 试合并再复跑一次，两次全绿才推进目标支。worker 无法跳过、伪造或自报结果；红＝带输出重试，三连败转 blocked。
- **评审门**——开放标准、评审器自带：契约只有一个锚文件（`.review-loop/`）；锚绿＋verify 绿＝自动 ff-only 合并。没有锚目录？`done` 拒收并附补建指引——自治是挣来的，不是默认送的。

最小评审器约 10 行：

```bash
#!/usr/bin/env bash
# review-loop.sh <worktree> <target_branch> —— 每次提交后运行；未绿退出非 0
set -euo pipefail
cd "$1"
base=$(git merge-base HEAD "${2:?}"); sha=$(git rev-parse HEAD)
findings=$(your_reviewer "$(git diff "$base"..HEAD)")   # OCR / CodeRabbit / 人工清单
printf '%s\n' "$findings" | grep -qiE 'blocker|high' && { printf '%s\n' "$findings"; exit 1; }
mkdir -p .review-loop && printf '%s\n' "$sha" > .review-loop/.last-reviewed
[ -s .review-loop/.review-base ] || printf '%s\n' "$base" > .review-loop/.review-base  # 链根（首轮起点，续轮沿旧）
```

完整管线——verify 执行与 base-red 探针、登记期预检、产物与失败分型、评审锚契约、完整 `task_create` JSON 示例：[docs/verify-gate.md](docs/verify-gate.md)。评审环契约细节、worker 协议、威胁模型：[docs/review-loop.md](docs/review-loop.md)。

## 交付语义

提交落到哪里取决于交付模式与权威所在；每个任务行带机器可读 `delivery` 投影（`mode/status/commit/base/attempt/local_status/error`）。

- **managed 任务（缺省）**——本地权威，compare-and-swap ff-only 推进钉死的本地支 tip；服务绝不推 `origin`——origin 同步由派发方自理。
- **`external_branch` 任务**——外部管理的分支：agora 私有验证后驻留 `done`＋`awaiting_external`，外部派发方经 `task_deliver` 确认。
- **交付终局观测**——过期的 external handoff 与迟迟未出版的 merged 经 health 升级派发方；补丁等价判定交付是否已出版。
- **多实例安全**——多个 agora 实例可操作同一仓：实例成分命名的 worktree＋仓级交付锁保证并发交付线性；禁止新旧实例混写同一仓。

完整语义——CAS 机制、失败分型、`task_deliver` 握手、补丁等价：[docs/delivery-semantics.md](docs/delivery-semantics.md)。外部派发方管理的仓（issue-agent／适配器协议：只落 `issue/<iid>-fix`、禁动 `master`）：对接配方见 [docs/issue-agent-integration.md](docs/issue-agent-integration.md)。

部署注意：插件与服务载荷是拷贝不是引用——升级 agora 仓后必须重跑 `./install.sh` **并重启服务**，否则运行中的 daemon 仍是旧交付代码。

## 核心能力

- **验证过的自治**——服务真跑测试＋评审锚绿才自动合并，合并前重验锚
- **强制隔离**——插件级闸拦截无任务凭据的 git 仓写入；worker 碰不到你的主检出
- **跨仓与嵌套编排**——`after:` 依赖链；worker 可自建并管理子任务，嵌套/并发有硬上限（[细节](docs/delivery-semantics.md)）
- **运行中任务受控等待**——`task_wait` 在已运行的任务上登记受控等待，等待期间 health 僵态免判（[细节](docs/delivery-semantics.md)）
- **角色分权**——root / dispatcher / worker 会话牌；worker 只能取消自己建的子任务、永不登记 verify、看板不能经工具面读取（view 直读不在闸内——见安全模型）
- **root 牌只属 daemon 身份**——签发目标恒为 daemon 身份，永不落到客户端会话；root 牌携 `X-Agora-Sid` 的调用零改绑（[细节](docs/verify-gate.md)）
- **崩溃恢复**——任意时刻 `kill -9`；只追加状态＋worker 重启后凭原凭据重注入续跑
- **实时问责**——失控实时拍主会话；每次状态变更落只追加 git journal 审计；健康巡检兜底 dispatcher 死亡
- **同仓 peer 协同**——repo_board：同仓在飞任务摘要＋类型化留言（认领/此路不通/确认）＋认领撞车回执——作者任务已冻结终态的认领/确认留言读面隐藏（此路不通与 note 保留，F466）（[细节](docs/delivery-semantics.md)）
- **兼容 PR 工作流**——`task_create(delivery.target_branch="feature/x")` 合并进特性分支而非 main
- **req 编号服务端发放**——`task_create(execution.req_id="F34")` 登记发放并查重；生成索引由验证门服务端 regen（[细节](docs/delivery-semantics.md)）
- **quick 微任务车道退役**——`task_create(execution.quick=true)` 建单即拒：同类小改合并成一张单走正规派发（[退役判据](docs/configuration.md)）
- **轻量**——Python stdlib 服务，零 pip 依赖，只绑 localhost，无遥测

## 体检工具箱

`install.sh` 自带一套缺陷体检工具，**零调度侵入**：只装脚本与种子，绝不触碰 crontab——何时跑完全归宿主裁定。只读体检落 `$AGORA_HOME/bin/agora-checkup.py`；异常自动捕获进缺陷账本 `$AGORA_HOME/ops/defects.md`。cron 示例与周裁约定：[docs/operations.md](docs/operations.md)。

## 对比

| | 手动多会话 | Swarm 框架 | agents-agora |
|---|---|---|---|
| 每任务隔离 | 自己管 worktree | 视实现 | 强制（插件闸＋每任务 worktree） |
| "测试过了"的含义 | agent 自己说 | agent 自己说 | 服务亲自跑过命令 |
| 跨仓依赖 | 手动排序 | 有 | `after:` 链，无关仓并行 |
| 合并 | 手动 | 视实现 | 双闸绿才自动 |
| 审计链 | 无 | 部分 | 只追加 git journal，每次状态变更 |
| 安装足迹 | — | 重运行时 | python3 stdlib＋git |

## 配置

| 选项 | 缺省 | 说明 |
|---|---|---|
| `AGORA_HOME` | `~/.agents-agora-plaza` | 账本根目录（状态、消息、审计、wiki） |
| `$AGORA_HOME/.agora/inactive-repos` | 空 | agora 完全休眠的仓 |
| `AGORA_BOARD_INTERVAL` | `5` | 仪表盘轮询间隔（秒） |
| `AGORA_HEALTH_INTERVAL` | `300` | dispatcher 健康巡检（秒） |
| `AGORA_VERIFY_TIMEOUT` | `300` | 单次 verify 软顶（秒）；到点提醒、不杀 |
| `AGORA_VERIFY_CEILING` | `4× 软顶` | 硬顶：终止验证进程组 |
| `AGORA_QUICK_MAX_FILES` / `_LINES` | `3` / `30` | 历史 quick 行包络（车道已退役，仅存量行） |
| `AGORA_GATE_ARTIFACT_KEEP` | `50` | 每任务保留的 gate 产物数 |
| `AGORA_DISPATCH_PROBE_TIMEOUT` | `30` | 派发时 base-red 探针上限（秒） |
| `AGORA_GATE_MAX_CONCURRENT` | `1` | 可同时过门的异仓数上限 |
| `AGORA_VERIFY_INFRA_GRACE` | `1800` | signal 失败兜底重排前的宽限窗口 |
| `$AGORA_HOME/.agora/agorad.env` | — | 旋钮缺省文件（`KEY=VALUE`），重启不丢 |
| `$AGORA_HOME/.agora/verify-profiles.json` | 空 | 项目级 verify 预算画像 |
| `enforce` | on | 强制闸总开关（仅 root，留审计） |
| `$AGORA_HOME/.agora/email.json` | 关 | 僵态任务邮件提醒 |

完整语义——fail-fast 规则、verify 画像与校准流程、安装器注记：[docs/configuration.md](docs/configuration.md)。

## 安全模型

如实披露——哪些是机器检查，哪些是信任：

**强制**（无法绕过）：
- git 仓写入仅限任务 worktree 内（插件闸＋会话牌）
- verify 必须真跑且通过，由服务执行
- 角色矩阵：worker 不能登记 verify、拨 enforce，只能取消自己建的子任务
- 每次状态变更落只追加审计账本

**接受面**（单机信任模型）：
- worker 用裸 `bash` 可绕写闸（审计兜底）
- worker 可直读 `$AGORA_HOME/view/`（tasks、messages）与整个 wiki——读面按设计开放（wiki_read 全角色）；仅 worker 的 wiki 写面收窄到 `handoff/`
- 同用户下偷牌
- legacy 根路由上有四个无鉴权回环端点（`cred_for_sid`、`gate_deny`、`approval_check`、`approval_execute`）——同机任意进程知道某个在飞 worker 的会话 id 即可取到它的牌；agorad 只监听 127.0.0.1，仍在上述单机单用户信任模型之内
- 评审锚是流程协议不是反作弊：worker 写、服务读。真正的质量底线是 verify 门；评审加的是纪律，不是安全

## FAQ

**怎么更新？** `git pull && ./install.sh`——插件与服务载荷是拷贝不是引用，拉新后必须重跑安装脚本。

**怎么卸载？**

```bash
./uninstall.sh        # 仓路线——在仓根运行
agora-uninstall       # PyPI 路线（pipx console script）；`pipx uninstall agents-agora` 只删代码本体
```

确认闸防误跑——非交互调用须把 `AGORA_UNINSTALL_CONFIRM` 设为解析 home 的 realpath。`AGORA_HOME` 缺省保留（凭据与 worker token 副本都在）；加 `--purge-home` 连 home 一起清。移除清单、reclaimer 注意、skills 残留：[docs/operations.md](docs/operations.md)。

**没有 review-loop 能用吗？** verify 照跑照拦，但 `done` 需要锚：没有就拒收退回 worker 并附补建指引。实现[开放标准](docs/review-loop.md)即解锁自动合并。

**我的代码会被传到哪？** 哪都不去。agorad 只绑 localhost，worker 是三种 harness 之一——opencode 原生调度面的本机会话，或 dsh/pi 容器化全链 worker（BOOT→凭据→受闸作业→容器内提交→done，见顶部 harness 表），无遥测、无云端、无需给 agora 任何 API key。各 harness 配什么模型，agora 就编排什么模型。

**平台支持？** Linux（已验证）。macOS：代码路径就绪（无 `setsid` 时安装脚本回落 nohup），尚未真机验证。Windows：请在 WSL 内使用。

## 文档

| 页面 | 内容 |
|---|---|
| [docs/verify-gate.md](docs/verify-gate.md) | verify/评审门完整规范：执行、信任模型、预检、产物、`task_create` 示例 |
| [docs/delivery-semantics.md](docs/delivery-semantics.md) | 交付模式、状态权威、协同约定 |
| [docs/configuration.md](docs/configuration.md) | 完整配置参考、verify 画像、quick 车道退役 |
| [docs/operations.md](docs/operations.md) | 体检工具箱、卸载手册 |
| [docs/review-loop.md](docs/review-loop.md) | 评审环开放标准 |
| [docs/issue-agent-integration.md](docs/issue-agent-integration.md) | 外部派发方对接配方 |
| [docs/api-compat-matrix.md](docs/api-compat-matrix.md) | 下游消费方 × API 矩阵；wiki 页写语义 |
| [docs/root-credential-boundary.md](docs/root-credential-boundary.md) | root 凭据边界设计说明 |
| [docs/agorad-oomd-isolation.md](docs/agorad-oomd-isolation.md) | agorad 与 oomd 隔离分析 |
| [docs/release-1.0.md](docs/release-1.0.md) | 1.0 发布检查单（更名／PyPI） |
| [docs/f107-base-red-verify.md](docs/f107-base-red-verify.md) · [docs/f64-e2e-probe.md](docs/f64-e2e-probe.md) | 设计笔记：base-red 探针 · e2e 探针 |
| [docs/sid-reuse-evidence.md](docs/sid-reuse-evidence.md) · [docs/v4-salvage-analysis.md](docs/v4-salvage-analysis.md) · [docs/review-backlog-20261029.md](docs/review-backlog-20261029.md) | 证据与分析记录 |
| [docs/reqs/opencode-agora.md](docs/reqs/opencode-agora.md) | 需求索引（`F###` 编号来源） |

## License

MIT
