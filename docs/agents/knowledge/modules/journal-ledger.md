# Journal Ledger（账本形态与设计内绕表）

> 目的：对账/审计/迁移类工作（doctor、体检脚本、外部工具）读账本前先拿到「快照缺态≠损坏」的账本真形状与三类合法绕表。动机：F458（ag-6b307c58）真账本冒烟曝 785 条 done→closed「违例」——规格漏枚举设计内绕表族，发派方裁定补放行（本页即裁定沉淀）。

## 账本形态（gitstore.py）

- 每任务每版本一个 JSON 快照：`objects/tasks/<两级2hex bucket>/<tid>/<20位零补版本号>.json`（路径正则＝`_RE_TASK`，bucket＝sha256(id/seq) 前两字节）。
- HEAD 树即全史：版本文件 append-only，gc 只 pack 不删——`git --git-dir=$AGORA_HOME/state/journal.git archive --format=tar HEAD objects/tasks` 一次取全史（gc 后 ~61M 量级）。
- 快照 JSON＝头（schema_version/epoch/kind/id/version/seq）＋`data`（Task 实体投影：state/delivery/…）。多跳迁移同事务只落一次 upsert＝一个版本文件。

## 设计内绕表三族（7 写点全量；声明面单源＝agorad/domain.py JOURNAL_BYPASS_*＋journal_bypass_ok，Req: F459 收口）

1. **merged 塌缩**：合并门四路径（`application/tasksvc_cases.py deliver_ok_window`、`gateverify_cases.py land_window`、`gatedelivery_cases.py close_out_of_band_window`、`gatedelivery_cases.py finish_delivered_window`（调用点 gatedelivery.py:787））均 task_transition 两跳同事务、单次 upsert 只落终态——merged 跳留痕在 event 日志，任务版本快照全史零 merged（899 任务核实）。对账放行推导：frm→merged 与 merged→to 均在 TASK_LEGAL（单源推导，天然只命中 done→closed）。
2. **bump_fail_streak 自动 blocked**：非终态非 blocked 连败≥3 经 `dataclasses.replace` 直写绕表（domain.py bump_fail_streak——声明面唯 1 写点）——放行集＝ACTIVE_TASK_STATES；done→blocked 旗标来源快照不可辨按表内边放行（不校验 F98/F130）。review_fail_window 同形直写属表内边 F98 旗绕过（done→blocked∈TASK_LEGAL），非 journal 绕表、不入声明面。
3. **驻留 done 直结取消**：F36 R2 矩阵有意无 done→cancelled 出边，`dataclasses.replace(…, state="cancelled")` 直写——写点 2：`tasksvc_cases.py settle_cancel_window`、`gateverify_cases.py tail_window`（调用点 gateverify.py:1410；真账本实例 ag-6b2c96eb-a24398 v12）。

## 对账工具纪律（F458 判例）

- 放行集用**表单源推导**优于字面量状态对；无可推导的合法绕表才落字面量＋注释溯源（F290 互锁哲学）。
- **两层分离**：绕表放行只进审计的 `_transition_ok`，不进 TASK_LEGAL/task_transition/图性质测试——图性质锚手工边矩阵，绕表属运行时面。
- 健壮性：坏对象/不可读一律归专用非 1 退出码（rc=1≡「有违例」，崩溃同码即事故）；未知态不作迁移基且**先 isinstance(str) 再查表**（list/dict 进 dict 查表 TypeError 崩 rc=1）；archive 失败三分辨——git 缺失（rc=127）／非 git 仓／健康空账本（`symbolic-ref HEAD` 只解析 symref 链不需提交在位，HEAD 损坏仓则败）；**整树 archive＋正则滤**优于 pathspec（journal 同仓多对象族，首笔事务可零 tasks 路径）；AGORA_HOME 发现链＝env→`~/.agora-home` 指针→缺省（跳指针步对错账本假阴性）。
- 后人再加绕表直写：须同步 domain 声明面（JOURNAL_BYPASS_*＋journal_bypass_ok）＋tests/test_journal_invariants.py 互锁锚（新增未声明写点即红、声明集漂移即红，F459 收口）。

Source: F458 / ag-6b307c58（2026-12-27）＋F459 声明面收口（同日）；脚本 scripts/journal-invariants.py、声明面 agorad/domain.py、条目 docs/reqs/entries/F458.md＋F459.md、测试 tests/test_journal_invariants.py。
