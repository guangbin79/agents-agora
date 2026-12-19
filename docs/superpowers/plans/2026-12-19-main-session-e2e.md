# 主会话驱动 e2e 测试矩阵 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> 本环境执行形态：实现经 agora 派发（worker 于任务 env 持凭据作业）；主会话直改本仓被闸拦。

**Goal:** 补齐 v3 真机 e2e 两块缺口——真 LLM 主会话驱动核心链（M1-M4，含跨项目双仓）＋脚本驱动跨项目矩阵（X1-X4，v2 multi_instance 9 场景的 v3 移植）。

**Architecture:** 两个新 e2e 脚本 `import v3_git_real_oc` 复用 `E2E` scaffolding（boot/cleanup/stage/wait_state/wait_event/http/git）；共享根因修一处（serve env 缺 `AGORA_HOME`）；M 组经 opencode API 驱动真主会话（派发后结束回合靠门尾通知拍醒），X 组脚本扮 dispatcher 走 HTTP。

**Tech Stack:** Python3 stdlib（urllib/subprocess/threading）＋真 opencode serve＋真 agorad v3+git＋真模型凭据（宿主沙箱注入）。

**Spec:** `/tmp/opencode/2026-12-19-main-session-e2e-design.md`（批准版，含 builder check 四裁定＋只读评审八发现回填）。

## Global Constraints

- 凭据：宿主凭据仅复制入沙箱 XDG（serve 进程内消费），禁打印禁落报告；无凭据 SKIP exit 3（F213 同口径）。
- 隔离：沙箱 HOME/XDG_*/AGORA_HOME 全独立，绝不触本机会话与生产 plaza；零网络外呼（模型 API 除外）。
- 断言铁律：不依赖模型自述——状态驱动收敛＋服务侧 journal 事件族＋git merge-base 事实；不与模型自发性竞速；不缩短生产阈。
- transcript/session API 数据一律诊断留档，不作断言（形态未探针实证，假红风险）。
- 报告新鲜度：三份 e2e 报告 `meta.started` 必须晚于任务 base commit 时刻（防陈旧报告假绿）；报告 JSON 随 commit 入仓（F213 先例：v3_git_real_out/e2e-report.json 已 tracked）。
- 风格沿 F213：module-level 常量、`stage()` 逐段隔离失败留痕续跑、报告增量落盘、非绿留现场绿后清沙箱。
- e2e 文件 pytest 不收集；两新文件头带 `Req: F443`／`Req: F444` 锚。
- commit 带 `Req:` trailer；同一 commit 触多个 Req 时 trailer 列全（如 `Req: F443, F444`）。
- 预算：真机全程 ≤6h（含部分跑＋全量跑＋重试）；单场景真机重试 ≤2 次，两轮红即停上报；新增 diff ≤800 行。

## Review Focus

1. **boot 修复破坏 F213 worker 注入链**（AGORA_HOME 进 serve env 后 pullEnforce 从 unreachable→读真值 false）——期望 S1/S2/S4 行为零变化；钉住：Task 2 重跑 `--scenarios s1,s2,s4` 全绿＋报告入 commit。
2. **主会话首个 idle 被误当收敛**（idle→wake→idle 多循环）——期望以服务侧 closed 为准；钉住：Task 3 M1 断言 wait_state closed＋merge-base is-ancestor 双闸（transcript 只诊断）。
3. **approval_request 时序 409**（未派发拒）——期望先派发再挂起；钉住：Task 5 M3 步骤顺序＋409 负断言落报告键 `ancestor_409` 同源。
4. **报告目录互踩覆盖 F213 报告**——期望各套件独立目录；钉住：Task 3/6 入口覆写 `OUT` 断言路径 `main_session_out/`／`matrix_v3_out/`。
5. **X4 busy 腿时序竞速误报**——期望 busy 拒仅 worker 回合中；钉住：Task 7 容忍断言（`cancel_rejected_busy` 事件或腿跳过留痕）＋force 腿确定性。
6. **陈旧报告假绿**（SKIP 路径不写报告、旧报告留存）——期望报告必产自本次任务；钉住：Task 8 verify 报告 `meta.started` ≥ base commit 时刻。

---

### Task 1: 文档与 Req 条目入仓

**Files:**
- Create: `docs/superpowers/specs/2026-12-19-main-session-e2e-design.md`（内容＝/tmp/opencode 同名批准版）
- Create: `docs/superpowers/plans/2026-12-19-main-session-e2e.md`（内容＝本计划）
- Create: `docs/reqs/entries/F443.md`、`docs/reqs/entries/F444.md`
- Regenerate: `docs/reqs/opencode-agora.md` 索引区——**禁手抄**，跑 `python3 reqs_index.py regen docs/reqs`（F443/F444 插 F428 与 F442 之间，机械幂等）

**Interfaces:**
- Produces: F443＝主会话驱动 e2e（M 组）；F444＝脚本矩阵补齐（X 组）——后续任务测试锚引用此编号。

- [ ] **Step 1**: 按上述 Files 落盘；F443/F444 条目含现状/裁定/落点/验收四节（格式照抄 F213.md），验收节写明各自场景清单与 Review Focus 对应断言。
- [ ] **Step 2**: `python3 -m pytest tests/test_reqs_entries.py tests/test_docs_contract.py -q` → PASS；`python3 reqs_index.py regen docs/reqs` 后 `git diff --stat docs/reqs/opencode-agora.md` 零漂移。
- [ ] **Step 3**: `git add docs/ && git commit -m "docs: F443/F444 主会话驱动 e2e 设计与计划" -m "Req: F443, F444"`。

### Task 2: 共享 boot 根因修（serve env AGORA_HOME）＋F213 回归

**Files:**
- Modify: `tests/e2e/v3_git_real_oc.py` `boot_oc()` 内 serve `Popen` 的 `env`（现 :192-197 dict 字面量）——追加 `"AGORA_HOME": str(self.plaza)`，加一行 why 注释（「serve 进程内插件 agoraHome 仅信 env（hook.ts 禁指针回退）——缺它主会话换牌 -32001」）
- Modify: `tests/e2e/v3_git_real_out/e2e-report.json`（回归证据，随 commit 入仓）

**Interfaces:**
- Consumes: 无。
- Produces: `v3_git_real_oc.E2E.boot_oc` 对 M 组可用（serve 进程插件可解 plaza、读 root 牌、为新 sid 换 dispatcher 牌）；Tasks 3-7 `import v3_git_real_oc` 直接受惠。

- [ ] **Step 1**: 改 env dict（一行＋注释），不动其余。
- [ ] **Step 2**: 回归真机跑 `python3 tests/e2e/v3_git_real_oc.py --scenarios s1,s2,s4`（跳 s3 真时钟 45min；enforce 断言不在 S 组）→ 报告 `stages` 全 `ok:true`。
- [ ] **Step 3**: 报告一并提交：`git add tests/e2e/v3_git_real_oc.py tests/e2e/v3_git_real_out/e2e-report.json && git commit -m "fix(e2e): serve env 补 AGORA_HOME——主会话换牌前置" -m "Req: F443"`。

### Task 3: main_session_oc.py scaffolding ＋ M1 单仓全链

**Files:**
- Create: `tests/e2e/main_session_oc.py`（头注释 Req: F443；结构照 F213：argparse --scenarios、OUT 覆写 `Path(__file__).parent/"main_session_out"`、`main()` guard）
- Create: `tests/e2e/main_session_out/e2e-report.json`（报告入仓）

**Interfaces:**
- Consumes: `v3_git_real_oc` 的 `E2E/check/http/git/wait_state/wait_event/stage/_ROUND_TIMEOUT/OC_BIN/REPO_ROOT`（import 即得，签名同源文件）。
- Produces:
  - `drive_main(e, goal, converged, timeout_s=_ROUND_TIMEOUT) -> dict`——POST `/api/session`（body `{cwd: str(e.work)}`）建会话 → POST `/api/session/{sid}/prompt` `{text: goal}` → 轮询循环（间隔 2s）：`converged()` 为真即返；GET `/session/active` absent 连续 ≥3 拍记一次 idle_cycle 但**不中断**（容忍 wake）；超时抛 AssertionError；返回 `{"sid":…, "idle_cycles":…, "transcript": <尽力留诊断，不作断言>}`。
  - 场景函数形态 `fn(e) -> dict`，返回键即报告证据键（Task 4/5 同形）。

- [ ] **Step 0（探针实证）**: boot 后先最小探针：`POST /api/session`＋`POST /prompt`＋`GET /session/active` 形态各验一次（oc_probe.ts 记录形态参照）——任一不符即停上报，不烧场景重试预算。
- [ ] **Step 1**: scaffolding＋`m1_single_repo(e)`：mk_repo → goal（窄化：明示「用 agora MCP 工具完成：task_create 建单 goal＝在 env 仓建 hello.txt 内容 f443-m1 并 commit，task_dispatch 派发，然后结束回合等通知；收到 merged 通知后用 board 确认 closed 并汇报完整 commit sha」；`converged`＝board 该任务 closed＋`git merge-base --is-ancestor <sha> main`）→ 断言 journal 事件族 dispatched/done/merged/closed＋delivery delivered/synced。**返回键** `{"task": tid, "commit": sha}`。
- [ ] **Step 2**: 真机跑 `python3 tests/e2e/main_session_oc.py --scenarios m1` → PASS，报告落 `main_session_out/`。
- [ ] **Step 3**: `git add tests/e2e/main_session_oc.py tests/e2e/main_session_out/ && git commit -m "feat(e2e): 真主会话驱动 M1 单仓全链" -m "Req: F443"`。

### Task 4: M2 跨项目双仓

**Files:**
- Modify: `tests/e2e/main_session_oc.py`（追加场景函数＋main() 场景表注册 `m2`）＋报告

**Interfaces:**
- Consumes: Task 3 的 `drive_main`/`mk_repo`/`wait_state` 全套。

- [ ] **Step 1**: `m2_cross_repo(e)`：mk_repo ×2（`m2a`/`m2b`）→ goal 明示「分别给两个项目各派一单（m2a 仓建 a.txt 内容 f443-m2a 并 commit；m2b 仓建 b.txt 内容 f443-m2b 并 commit），两单都 closed 后汇报两个完整 sha」→ `converged`＝两任务均 closed＋两仓各含交付 commit → 断言两事件族各自齐＋两 delivery 投影 delivered。**返回键** `{"task_a":…, "sha_a":…, "task_b":…, "sha_b":…}`。
- [ ] **Step 2**: 真机跑 `--scenarios m2` → PASS。
- [ ] **Step 3**: commit（`Req: F443` trailer，消息「M2 跨项目双仓」，报告一并）。

### Task 5: M3 审批闭环 ＋ M4 自派自消

**Files:**
- Modify: `tests/e2e/main_session_oc.py`（追加 `m3_approval`/`m4_self_cancel`＋场景表注册）＋报告

**Interfaces:**
- Consumes: Task 3 全套；MCP 面 approval_request/approval_reply（contracts.py:224/242）。

- [ ] **Step 1**: `m3_approval`：主会话建单派发（idle worker 目标仿 F213 S4：「收到指令只发开工 note 后保持空闲」）→ 负断言：脚本侧对**未派发**新任务调 `/v3/approval_request` 必 409（结果入报告键）→ goal 第二段指令主会话对已派发任务 approval_request → WAKE 到达（message 面含 approval）→ 主会话 approval_reply approve → 断言 approval_created/approval_decided 事件族＋任务收尾 force cancel。**返回键** `{"task":…, "approval":…, "ancestor_409": true}`。
- [ ] **Step 2**: `m4_self_cancel`：主会话派单（静默目标）→ goal 指令「确认派发成功后用 task_cancel 取消它」→ 断言 cancelled 事件＋worker 消息面 kind=cancel＋cancel actor 为主会话 sid（adapter.py:296 events 带 actor）。**返回键** `{"task":…, "actor":…}`。
- [ ] **Step 3**: 真机跑 `--scenarios m3,m4` → PASS。
- [ ] **Step 4**: commit（`Req: F443` trailer，消息「M3 审批闭环＋M4 自派自消」，报告一并）。

### Task 6: matrix_v3_oc.py scaffolding ＋ X1 多实例同仓 ＋ X2 client_key 幂等

**Files:**
- Create: `tests/e2e/matrix_v3_oc.py`（头注释 Req: F444；OUT 覆写 `matrix_v3_out/`；结构同 F213）＋报告

**Interfaces:**
- Consumes: `v3_git_real_oc` 全套（含 Task 2 修复）；F213 的 `WORK_GOAL` 文案模式（改名换内容仿写）。
- Produces: 场景函数 `x1_same_repo(e)`/`x2_client_key(e)`（Task 7 同形）。

- [ ] **Step 1**: scaffolding＋`x1_same_repo`：单 repo → 两 task_create（同 project_dir，goal 各建不同文件 `x1a.txt`/`x1b.txt`）→ 双双 dispatch → 仓级交付锁下串行收敛 → 断言两任务均 closed＋**两 commit 均** is-ancestor main（互不删除）＋各事件族齐。**返回键** `{"task_a":…, "sha_a":…, "task_b":…, "sha_b":…}`。
- [ ] **Step 2**: `x2_client_key`：同 client_key 两次 task_create → 响应同一 task id（幂等）→ dispatch 一次 → closed → 断言 worker 会话单一（board worker_sid 单值）。**返回键** `{"task":…, "worker_sid":…}`。
- [ ] **Step 3**: 真机跑 `--scenarios x1,x2` → PASS。
- [ ] **Step 4**: commit（`Req: F444` trailer，报告一并）。

### Task 7: X3 external_branch 两支 ＋ X4 cancel 族

**Files:**
- Modify: `tests/e2e/matrix_v3_oc.py`（追加 `x3_external`/`x4_cancel`＋场景表注册）＋报告

**Interfaces:**
- Consumes: Task 6 全套；`/task_deliver` HTTP 端点（tasksvc.py:1275-1290 现语义）。

- [ ] **Step 1**: `x3_external`：external_branch 建单（delivery mode external_branch＋钉死本地支）→ 派发真作业（worker 在钉死支建文件 commit）→ 门绿 awaiting_external → **X3a**：task_deliver delivered → merged → closed 全链；新开一单复达 awaiting_external 后 **X3b**：先携祖先 base 确认必 409 零状态改写，再携非祖先 base 确认 → failed/diverged → blocked 终态（零重排）。**返回键** `{"delivered": {"task":…, "commit":…}, "ancestor_409": true, "diverged": {"task":…, "final_state": "blocked"}}`。
- [ ] **Step 2**: `x4_cancel`：worker 首条 note（开工证据）后立即无 force task_cancel → 断言二选一容忍：`reason=worker_busy`＋**`event=cancel_rejected_busy`**（tasksvc.py:80 实名）在案，或该腿跳过并留痕（时序未入回合）→ 随即 force cancel → cancelled＋kind=cancel 消息面。**返回键** `{"busy_evidence":…, "cancelled": true}`。
- [ ] **Step 3**: 真机跑 `--scenarios x3,x4` → PASS。
- [ ] **Step 4**: commit（`Req: F444` trailer，消息「X3 external handoff＋X4 cancel 族」，报告一并）。

### Task 8: 全量回归与收尾

**Files:**
- Modify: `docs/reqs/entries/F443.md`/`F444.md`（验收节补实测数字：场景 PASS 清单＋耗时）＋三份报告终版

- [ ] **Step 1**: 全套真机跑 `python3 tests/e2e/main_session_oc.py`（m1-m4 全绿）＋`python3 tests/e2e/matrix_v3_oc.py`（x1-x4 全绿）；两报告 `all_ok:true`。
- [ ] **Step 2**: `python3 -m pytest tests/ -q` 全绿＋仓库 req-check 闸 rc0（AGENTS.md「合并前双绿」现行入口）。
- [ ] **Step 3**: 验收节补数字 → commit（trailer 列全触到的 Req，消息「F443/F444 验收收口」）。

## Self-Review 记录（含只读评审八发现处置）

- 覆盖：M1-M4/X1-X4 ↔ Tasks 3-7；builder 四裁定 ↔ Task 2/3/5/7；评审八发现：①报告新鲜度→Global Constraints＋Review Focus 6＋verify 编译；②返回键→Tasks 3-7 逐场景钉键；③transcript 两说→统一诊断不作断言；④事件名→cancel_rejected_busy；⑤tracked 报告→Task 2 Step 3 入 commit（gitignore 逃生门删除）；⑥diff 基准→断言清单第 8 条钉 merge-base..HEAD ≤2 行；⑦req-check＋regen→Task 1/8＋断言清单第 3 条；⑧预算→6h；小项①trailer 列全→Global Constraints；小项②→Task 3 Step 0 探针。
- 步骤扫描：断言值均已入测试步骤（事件族成员、409、is-ancestor、worker_busy、cancel_rejected_busy、返回键）；无 TBD；无函数体转录。
- 类型一致：drive_main/converged/fn(e) 形态 Tasks 3-7 统一；返回键全 JSON 可序列化入报告；OUT 覆写两文件一致。
- 比例：计划 ≈ spec 1.8 倍，场景细节引 spec 不复读。
