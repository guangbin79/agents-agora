# Task（v4 TaskService 与任务登记面）

> Last updated: 2026-12-18
> F429 verify 命令卫生闸 v4 复原沉淀（ag-6c189e5d1418，2026-12-18）：闸复位与登记面接线事实、行缺键坑位、已知限清单见下节；素材真源＝`./docs/reqs/entries/F429.md`（判据源 F99）＋落点代码。

## Overview
- v4 task 创建/更新/读面服务：`./agorad/application/task.py`（TaskService）；公开写经 OperationService（canonical＋版本 CAS），`prepare_create` 是创建载荷纯校验单源（F368）——create 与 create_in_uow（plan apply 经 PlanTasks 同源）共用
- Key files: ./agorad/application/task.py
- Dependencies: OperationService、GitStore（TaskStore Protocol）
- See also: [interface-surfaces](interface-surfaces.md)、[dispatch-decomposition](dispatch-decomposition.md)

## Decisions

### F429 verify 卫生闸接线 prepare_create 单源＋update 预执行（2026-12-18）
- **Id:** task/verify-hygiene-gate-placement
- **Source:** ag-6c189e5d1418（agorad/application/task.py）
- **Chosen:** 静态闸为模块级纯函数（_hygiene_findings/_reject_dirty_verify_cmd，ABSOLUTE_CD/PROJECT_PATH 两阻断类）；接线恰两点——prepare_create 末尾（worker 继承合并后）与 update applied 归一后、operation 执行前；update 侧 project_dir 取 row.get（缺键放行 PROJECT_PATH 面），同补丁联改 execution.project_dir 时取新值
- **Alternatives:** 按 v3 重建 agorad/core/verify_hygiene.py 独立模块＋assemble 注入；transport 层各自判
- **Reason:** v4 树无 core/（F420 删栈）；prepare_create 单源一处接线即盖三条建单路径（直建/UoW/plan apply），canonical 重放同闸；update 在 _operations.execute 前抛——登记即拒零副作用（零版本增量）
- **Tradeoff:** task.py 单文件增约百行纯函数；GLOBAL_STATE 告警类与 doctor verify_hygiene_findings 审计面未复原（F429 边界外另议）；混淆限（命令替换/变量间接/ANSI-C 引用/引号拼接/命令字拼接/~user/NUL 输入）沿 F99 fail-open 哲学放行并记录于 F429.md；单独换 project_dir 亦按在案 cmd 对新 dir 过闸（两步布防闭合）
- **Supersedes:** 无（F99 判据 v3 实现随 v3 栈删除，本条为 v4 复原承接）

## Bug Experience

### v4 task 行可缺键，store 原始行下标访问炸 KeyError（2026-12-18）
- **Id:** task/row-dict-optional-keys
- **Source:** ag-6c189e5d1418（tests/v4/test_task_service.py TestUpdate）
- **Symptom:** 新闸 update 接线 row["project_dir"] 对创建未带 project_dir 的任务抛 KeyError→500；全量套件 test_field_whitelist_and_state 红（1971 passed 1 failed）
- **Root cause:** project_dir ∈ _V4_TASK_STR_OPTIONAL（gitstore.py），_create_mutate 对 None 省键——store 原始行 dict 非投影面，可选键缺省合法；评审子代理与全量套件同轮独立命中同一缺陷
- **Fix:** row.get("project_dir")；终闸 B 册同轮另报同 patch 联改 project_dir+verify.cmd 按旧值判的绕闸窗——闸改取 applied 新值
- **Prevention:** store 原始行读面恒 .get（data_to_resource 投影面才保全键）；接线代码对可选字段先查 gitstore schema 键集
