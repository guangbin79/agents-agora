# v4 抢救清单——哪些值得引入 v3（2026-12-18）

v5 定位：**持续优化态，不订目标**。本文把 v4 分支（f428cb2，F379–F440）逐条判定「引入 v3 / 不引入」：P0 适配器原生化已落地（F428 单，main 707af72），其余条目为后续逐单落 main 的候选池，现状以总表为准。依据＝各条目 `docs/reqs/entries/` 原文＋对 main（v3）工作树的实核。池内 F 号＝v4 分支账本（f428cb2）溯源引用，实现单在 main 账本立新号——两账本并行编过号（main F425＝插件 options 自读面≠v4 F425）。

## 总表

| 项 | 优先级 | 状态 | 落点 | 溯源号 |
|---|---|---|---|---|
| ① dsh/pi 适配器原生化 | P0 | 已落地（F428 单，main 707af72） | access/dsh.py pi.py＋serverv3 env_dir＋宿主 yml | v4 F409/F417 撤销、内核并入 |
| ② action API 单源三步 | P1 | 已落地（第 1 步描述单源＝4071ae4/ca51304；第 2/3 步被单面化改造替代吸收——裸面正名全集＋MCP 壳/CLI 换道裸正名，4b43e12/4b5eb10/430a967） | contracts.py CATALOG＋serverv3＋CLI | §六① |
| ③ 分层＋事务逻辑层逐服务收口 | P1～P2 | 已落地（F450 serverv3 首单＋F451 服务层 114 窗全量；2026-12-21 操作者新裁「范本在案直接全迁」推翻机会主义条款） | agorad/application/ | §六② |
| ④ 模型规则 | — | 已退役（宿主半＝插件 options 面已落地 F423/F425；daemon 端判冗余；残段兜底常量见 P2 备注） | — | v4 F432 |
| ⑤ 技能清单（缩围） | P1 | 已落地（#3 串行定义修正＋#1 盘点节＋client_key 注脚；#2 已由 reconcile/F64/client_key 覆盖不搬；#4 前提不成立并入 #3 半句） | skills/agora-ops＋agora-dispatch | v4 F434/F437 |
| ⑥ 部署简化包 | P2 | 已落地（F452 install.sh 加固 @41a3138＋F453 卸载器＋F415 确认闸 @ed94bac＋F454 release harness 承接回归 @b8fae6f；三单 ag-e4434f/ag-dd7508/ag-828a3c，2026-12-22 编排收口） | install.sh＋agorad/uninstaller.py＋tests/release/ | v4 F413/F414/F415/F416 |
| ⑦ 枚举报错带可选值 | P2 | 已落地（F456 单） | 各校验点 | v4 F423 |
| ⑧ v2 legacy 路由面退役 | P2 | 已退役完成——MCP 别名段＋HTTP 裸路径/翻译层段＋issue-agent 迁移全部落地，生产实证单面运行；观察窗终值 legacy_route_hits＝marks 22616／board 2396／check_mail 600（git 史留档） | adapter.LEGACY_ROUTES＋旧 MCP 名三件 | — |
| ⑨ F433 pi-shim 夹具卫生核对 | P3 | 防御核对（产品弃 docker 后重定性；适用则摘 53b2342 hunk） | pi-shim | v4 F433 |
| ⑩ keep-alive 早错误断连 | P3 | 防御核对 | serverv3 | v4 F405 |
| ⑪ OffGuard 预算收杀 | P3 | 防御核对（原生化后孤儿进程面重核） | access 两文件 | v4 F418 |
| ⑫ rotate_root 发现断 | P3 | 防御核对 | — | v4 F404 |
| ⑬ 安装残留拒装语义 | P3 | 已落地（F452② 吸收） | install.sh | v4 F413 半条 |
| ⑭ F438 liveness 概念 | — | 待评估（v3 化） | — | v4 F438 |
| ⑮ F425 自动开工 | — | 已成立（serverv3:336-341 更宽，无需平移；可选负例钉测试） | serverv3 | v4 F425 |
| ⑯ 容器挂载收窄 | — | 已撤销（产品弃 docker，内核并入①） | — | v4 F409/F417 |
| ⑰ 知识线 | — | 已落地（F442 原号＋F443，main de07370） | root-credential-boundary.md＋knowledge-index | v4 F442/F426 |

## 排序原则

安全（P0 已落地）＞零代码（技能）＞结构收益（①②③架构项：随被 touch 服务顺路收口＋行为面金锚＋负例钉住，防二次大爆炸）＞卫生体验（P2）＞防御核对（P3）。

## 判定记录（原文存档）

以下为 2026-12-18/19 增量判定原文存档，现状以总表为准。

### 一、值得引入（按优先级）

#### P0——dsh/pi 适配器原生化：产品执行路径弃 docker
- **撤销注**：原「容器挂载收窄＋root 牌拒绝闸（F409+F417）」不再引入——修的是产品不用的 docker 路径（2026-12-18 用户裁定：产品不用 docker，开发测试可用 docker 仅限测试夹具）；F417 思想内核（原生 worker 不碰 root 牌）并入本项。
- **运行形态**：产品＝系统安装原生进程，产品执行路径零 docker。
- **create 面**：弃 `docker run -i` 改宿主直拉（现状 agorad/access/dsh.py:3／pi.py:3 均 docker run -i 形态，F181/F182/F185/F189 链）。
- **探活/收割**：docker inspect/rm（F231）换进程形态探针。
- **shim 载荷安装面**：给原生形态；pi-shim/Dockerfile 归测试夹具。
- **凭据面**：回 F43 自牌落盘 0600＋指针注入（opencode harness 同款）；root 牌拒绝闸内核保留。
- **落点/定级注**：v3 的 access/dsh.py＋pi.py；安全内核保留＋结构改造，落单按架构闸走（逐适配器收口＋行为面零扰动——金锚表征 test_v3_characterization.py＋负例钉住）。

#### P0 可靠性——F425：派任 worker 首笔写自动开工
- **撤销注**：不再引入——main serverv3.py:336-341 早有更宽实现：被派 worker 任意过鉴权调用，在 dispatched/verify_failed/reopened 三态自动转 running；仅 dispatched 一态＋四动作白名单的 v4 F425 反而是收窄。判据误判缘由＝关键词 grep 零命中不等于行为缺失。可选后续＝负例测试钉住现行为（现仅 test_v3_server.py:1460 一个正例锚）。

#### P1 已裁定——F432：模型规则可改可查
- **撤销注（2026-12-19）**：本项改判退役。实核依据三点：①宿主半已由 main F423（两档回填）＋F425（options 自读面）以插件配置落地——opencode.json 本插件 entry options.model 两档，agora-plugin/core/model.ts resolveModelFill 仅 harness=opencode 填；②容器/原生 worker 真模型配置位＝worker 侧 dsh-shim/cordis.worker.yml（pi 同构 models.json），本就可改；③daemon 端 model-rule.json/model_rule.py 从未落地且零消费（~/.agora/model-rule.json 不存在），判冗余。残段兜底常量归属 P2 备注（见「P2 低成本」节末）。以下为原文存档，一行不丢。
- 2026-12-18 操作者已裁定平移。规则文件 `$AGORA_HOME/.agora/model-rule.json`（selection 按 host 分档＋providers 名片），daemon 只读启动装载。
- v3 落点：宿主半新建（v3 无落点）；容器半接 access/dsh.py、pi.py 的 `_DEFAULT_MODEL` 消费位。

#### P1 零代码——F434+F437：技能清单五条
- **缩围注（2026-12-19）**：逐条实核结论——#2 换载体判据（reconcile 纪律＋F64＋client_key 幂等，原文 operation_id 在 v3 对应 client_key）、#4 前提不成立判据（门内 rebase 自愈在位 SKILL.md:27）；本节属原文存档只增不改。
- main 的 skills/agora-ops、agora-dispatch 均无这些条目（grep 零命中）。直接搬 v4 文本：①切换前盘点常驻调用方；②写请求超时是未知不是失败；③串行关系收紧（同文件异处不算串行＋门内自愈缺席须写明缺席项与作废时点）。

#### P2 低成本
- **F423 枚举报错带可选值**：v3 报错无「可选: a|b|c」（grep 零命中）。调用方是模型，句末带合法值集省试错轮次。落 v3 各校验点。
- **F414 无复活卸载器**：main 无 uninstall.sh。v3 部署面缺对称卸载；顺序防复活设计（先 disable path）可整体平移，指向改 v3 单元/载荷名。
- **F433 pi-shim 预置败前置夭折**：main 有 pi-shim/，`mk_pi_home` 败即夭折（缺件挂载源不流入 docker）需核对是否适用，适用则摘 53b2342 对应 hunk。随产品弃 docker 重定性为测试夹具卫生核对。
- **v2 legacy 路由面退役**：v2 栈本体已随 F218（7ec0240）删除，现存兼容面仅 legacy 路由（agorad/adapter.py LEGACY_ROUTES＋旧 MCP 名三件 post/check_mail/reverify＋LEGACY_TO_V3 映射）；前置＝常驻调用方盘点（F434 教训：hxnativeapp 只会说旧接口、切换后每 15 秒失败的先例），逐个判活后再删。
- **F432 残段备注**：dsh.py:67／pi.py:72 `_DEFAULT_MODEL` 兜底常量（task.model 缺席时的路由/上报值；worker 真模型在 cordis.worker.yml／pi models.json）——换供应商时才需要，env var 一行面即可覆盖，暂不立单。

#### P3 防御性核对（先证伪再动）
- **F405 keep-alive 早错误断连**：v3 serverv3.py `close_connection` 零命中；先证 v3 客户端是否 keep-alive 复用，是则补读体前早错误断连。
- **F418 OffGuard 预算收杀**：v3 门体有看门狗（run_guarded P0-1）但容器 create 链无预算收杀概念；核对 dsh/pi create 失败路径是否留孤儿进程/目录。
- **F404 rotate_root 后发现断**：v3 root 面是 legacy root.token 形态，轮换后客户端发现是否断需实测。
- **F413 残留拒装**：v3 install.sh 已有残留清理（2 处），「非本版形状拒装」语义是否齐需核对。

### 二、不需要引入（v3 架构上已成立）

| 条目 | 判据 |
|---|---|
| F429 verify 卫生闸复原 | v3 从未丢——tasksvc/adapter 集成在案，F429 修的是 v4 cutover 自伤 |
| F431 命令相位挪出写事务 | v3 门闩 UoW 在 verify 命令前已关（gateverify._run:777 结构实证），锁内只记账 |
| F430 门 recovery（主支前移 rebase 重放） | v3 F224 已有 rebase_onto＋regen 解冲突弹回 worker，不判死 |
| F440 简报截断 | v3 briefing 走 fetch_full_board（F48 全量面），非 task.list 首页——实现时复核一次 |
| F425 自动开工 | main serverv3.py:336-341 已成立且更宽 |

### 三、明确不引入（大爆炸架构件——回滚根因载体）

git-only journal 单一权威、/api/v4 action-only 面、纯 stdlib client_v4、nested task body、V4Stack/compose_v4 组合根、F420 删公共面。v5 持续优化态不搬这些；v4 分支保留不切不删。架构级优点经 §六 评估渐进引入——不搬的是大爆炸切换形态，不是思想本身。

### 四、五条未合并线处置

| 线 | 内容 | 建议 |
|---|---|---|
| F442（1cc5fd4） | root 凭据边界设计说明（245 行 docs） | 摘 docs 入 main——与 P0 安全项直接配套 |
| F426（50f577d） | knowledge ingest（身份决策＋operation_id CAS 死锁坑位） | 纯知识，摘入 main |
| F438（acb36d3） | liveness 心跳/可见性（v4 task.py 面） | 代码不搬；概念（活性投影＋worker_sid 可见性闸）留待后续 v3 化评估 |
| F427（a30e981） | clean_env 归档测试 records | 留 v4 分支，不搬 |
| F433（53b2342） | model_rule 形状闸＋pi-shim 夭折 | 前者随 F432 平移一并考虑；后者入 P2 核对 |

### 五、排序原则（不订目标，只定相对顺序）

安全（P0 适配器原生化）＞ 已裁定（P1 模型规则）＞ 零代码（P1 技能）＞ 体验/卫生（P2）＞ 防御性（P3）。每单走既有纪律：Req id＋测试先行＋评审环，行为面零扰动（金锚表征 test_v3_characterization.py＋负例钉住）。架构级两条（action 单源、事务层）排在 P0 行为单之后启动，按服务逐个收口＋行为面零扰动为硬闸，防二次大爆炸。

### 六、架构级优点三条——渐进引入评估（2026-12-18 补，操作者点名）

#### P1——基于资源的 action API 单源
- **v4 形态**：resource.action 一套 registry 生成 schema/HTTP/MCP/CLI/docs，全正交。
- **v3 现状（实核）**：contracts.py CATALOG（460 行）已是动作 schema 单源，但同源不彻底——MCP 描述靠 serverv3.py `_TOOL_DESC` 手抄表（71 行起）、/v3 HTTP 路由靠 do_POST 手写分发（207 行起）＋adapter.LEGACY_ROUTES 适配、CLI 动词各自维护；F423（报错可选值与 request_schema enum 同源）正是这类缺口。
- **渐进路径**：①`_TOOL_DESC` 并入 CATALOG（描述随 spec 走）②/v3 路由声明化（名字→spec 驱动，LEGACY_ROUTES 适配层保持）③CLI 动词消费同源 enum/文案；每步独立可验、行为面零扰动。
- **不搬**：删 legacy 面切 /api/v4（§三维持）。

#### P1～P2——分层＋事务逻辑层
- **v4 形态**：application 层持 UoW 边界。
- **v3 现状（实核）**：扁平服务（tasksvc/gateverify/timersvc 等）各自 `with self._store.uow()` 开事务，边界散在调用点；F431 类（外动作入写事务）与记账旁路类缺陷靠评审环把守；main 的 agorad/application/ 目录空壳只剩 v4 时代 pycache 残留。
- **渐进路径**：立 agorad/application/ 收口 UoW，按服务逐个收口（谁被实现单 touch 到谁收口），禁一次性大迁移；收口完成判据＝「外动作在写事务内」结构上不可能。
- **不搬**：v4 application 层整层照搬的一次性迁移。

#### P2 包——开源部署简化
- **v4 形态**：去 bun（F413）＋wheel/pipx 生命周期（F416）＋无复活卸载（F414）＋残留拒装（F413）＋模型配置收敛（F432）。
- **v3 现状（实核）**：install.sh 仍断言 bun（59 行）、无卸载器、模型散在 access/dsh.py 与 pi.py 的 `_DEFAULT_MODEL` 硬编码。
- **渐进路径**：池内 F413/F414/F416/F432 四条＋「install.sh 去 bun 盘点」打包成「部署简化」主题逐单落。
- **不搬**：v4 打包形态一次切换；逐单落不动整体结构。

## 留痕

- 2026-12-19 重排：总表导航＋排序原则定稿＋判定记录六章原文存档（一行不丢），判定语义零改动。
- 2026-12-19 ④模型规则改判退役（宿主半 F423/F425 插件面已落地、daemon 端冗余、残段入 P2 备注）。
- 2026-12-19 ⑤技能清单缩围落地（#3 修正＋#1 新增＋client_key 注脚；#2/#4 不搬，判定见零代码节缩围注）。
- 2026-12-21 ③ 全量收口落地（F450＝ag-4d8ced serverv3 五窗首单 merged 1563544；F451＝ag-e4a4cd 服务层 114 窗全量上移 application 九件 *_cases＋SerialRepo 窗机制迁 gitstore＋守卫收严终态，merged 855a385）：操作者裁定「范本在案，直接全迁」推翻 §五 机会主义逐单条款；终态规则＝.uow( 全 agorad 仅 gitstore.py＋application/。
- 2026-12-22 ⑥ 部署简化包落地（三单编排 deploy-simplify-20261222，总历时 4h45m）：F452 去 bun＋残留拒装＋注册后置＋安装探针＋systemd 守卫（installer.py 判据单源）；F453 agora-uninstall 无复活卸载器＋F415 确认闸平移（二审拦下闸缺位）；F454 wheel/pipx 干净环境全链 harness 兼全量回归承接（RECORD 对账＋脱敏归档，out/ 入库系设计）。溯源号修正＝v4 F415（确认闸）随 F453 一并引入。
- 2026-12-22 ⑦ 枚举报错带可选值落地（F456 单）：盘点实核单源面/存量散点已合规，真缺口唯链边拒因一处补值集；⑬ 残留拒装改判已落地（F452②吸收，总表行滞后修正）。
