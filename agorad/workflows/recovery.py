"""agorad.workflows.recovery — 死亡会话恢复工作流（Req: F342）。

recover(task_id, reason, expected_version, operation_id) -> {task, run}：
入口持 per-task 共享锁（application.task.task_lock——与
DispatchWorkflow.start／TaskService.cancel 同一把，单进程内 cancel×
start×recover 交叉写全互斥）→ recovery_start 同键重放探针（principal=
system-agorad、payload={task_id, reason}、首跑 {task, run} 落账）→
running 预读（非 running state_conflict 零效果零记录；cancelled 先以
recovery_cancel 结算在飞 run 再拒）→ expected_version 等值 CAS（fresh/
resume 同规＝当前 task.version，陈旧 version_conflict 零效果；per-task
锁内等值复核，cancel 同锁串行无窗内漂移面）→ 在飞 recovery run resume
（pinned workflow_version，重放只执行未完成效果）或 registry.new_run →
WorkflowExecutor.step（RecoveryEffectRunner 外包 CancelGuard——per-effect
cancel 复核，取消即结算 run 停后续效果）。不经过 task.dispatch、不伪转
blocked：task 全程保持 running。

效果顺序冻结：preflight→probe_session→create_session→issue_identity→
bind→wake；逐 effect 独立记账 action=recovery_effect、principal=
system-agorad（与 workflows.registry.SYSTEM_PRINCIPAL 同源）、
operation_id=<run_id>-<step>-<attempt>-<idx>、execute 前 replay 探针。
旧 sid 只在执行期经 identity.current_session 读取并写入 effect record
（不进 canonical payload）；params 只放 running 期冻结的 task 字段
（project_dir/model/harness running 不可更新）。probe：旧号在场且
alive＝ghost——零 duplicate session、零 task 修改、无新凭据，后续效果
记 skipped，wake 以 outcome=ghost_notice 审计收口（ghost 仅收停手提
示），run succeeded 终态（禁永久 waiting 环）。旧号死亡/缺席才
create_session（env 复用优先：权威记录在盘复用同一路径、不在盘才
gitx.build_env 内联重建，F410）；issue_identity
经 identity.redispatch_worker_identity 复用 principal 并 bind（旧
token 同 UoW 撤销、pointer 按 digest 路径消费）；bind 复核
current_session==新号。RecoverableEffectError（探活/绑定未就绪）：run
waiting、task 保持 running 等下轮；UnrecoverableEffectError：
recovery_fail operation（principal=system-agorad、operation_id=
<run_id>-fail、error 入 payload）run failed——task 保持 running（模型
RUNNING 无 blocked 出边，禁伪转；阻断收敛归人工/后续单，F342 边界）。
"""
import os
import time

from agorad.access.effect_runner import (RecoverableEffectError,
                                         UnrecoverableEffectError,
                                         resolve_build_env)
from agorad.access.model_rule import resolve as resolve_model
from agorad.api import ApiError
from agorad.application.task import (data_to_resource, resource_to_data,
                                     task_lock)
from agorad.model import (TaskState, WorkflowName, WorkflowRunState,
                          worker_principal_for_task)
from agorad.workflows.dispatch import (DISPATCH_BOOT, CancelGuard,
                                       RunCancelled, settle_cancelled_run)
from agorad.workflows.executor import WorkflowExecutor
from agorad.workflows.registry import (Effect, EffectPlan, SYSTEM_PRINCIPAL,
                                       run_from_data)

__all__ = ["RecoveryWorkflow", "RecoveryEffectRunner", "RECOVERY_EFFECT"]

RECOVERY_EFFECT = "recovery_effect"  # 逐 effect 记账 action
_WORKFLOW_VERSION = 1
# 效果顺序冻结＋各自 params 键位（params 只放 running 期冻结的 task 字段
# ——旧 sid 不入 plan，仅执行期经 identity.current_session 读入 record）
_EFFECT_PARAMS = (
    ("preflight", ("task_id", "project_dir")),
    ("probe_session", ("task_id", "worker_principal_id")),
    ("create_session", ("task_id", "project_dir", "boot", "model",
                        "harness")),
    ("issue_identity", ("task_id", "worker_principal_id")),
    ("bind", ("task_id", "worker_principal_id")),
    ("wake", ("task_id",)),
)
_INFLIGHT = frozenset(s.value for s in (WorkflowRunState.PENDING,
                                        WorkflowRunState.RUNNING,
                                        WorkflowRunState.WAITING))


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def _run_to_data(run) -> dict:
    return {"id": run.id, "name": run.name.value,
            "workflow_version": run.workflow_version, "version": run.version,
            "state": run.state.value, "step": run.step, "attempt": run.attempt,
            "task_id": run.task_id, "created_at_ms": run.created_at_ms,
            "updated_at_ms": run.updated_at_ms}


class RecoveryEffectRunner:
    """F340 EffectRunner 契约实现（恢复面）。run 位置（run_id/step/
    attempt）构造期钉死——每次 step 新建实例，零跨 run 共享状态（_chain
    为本轮解链缓存，由 plan 顺序回填）。ghost 判定随 probe_session 记录
    冻结：重放命中记录零重探活。"""

    def __init__(self, gitx, sessions, identity, operations, store, *,
                 run_id, step, attempt, task_id, notify=None, clock=None):
        self._gitx = gitx
        self._sessions = sessions
        self._identity = identity
        self._operations = operations
        self._store = store
        self._run_id = run_id
        self._step = step
        self._attempt = attempt
        self._task_id = task_id
        self._notify = notify
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._chain = {}  # action → 记录结果（probe 命中同样回填）

    # ---- EffectRunner 契约 ----

    def execute(self, effect) -> dict:
        idx = effect.audit["idx"]
        oid = f"{self._run_id}-{self._step}-{self._attempt}-{idx}"
        payload = {"run_id": self._run_id, "step": self._step,
                   "attempt": self._attempt, "idx": idx,
                   "action": effect.action, "params": dict(effect.params)}
        probe = self._operations.replay(RECOVERY_EFFECT, SYSTEM_PRINCIPAL,
                                        oid, payload, None)
        if probe is not None:  # 已完成效果：返回记录结果，零重执行
            return self._settle_result(effect, probe.result)
        out = self._operations.execute(
            RECOVERY_EFFECT, SYSTEM_PRINCIPAL, oid, payload,
            expected_version=None, current_version=lambda: None,
            mutate=lambda: self._mutate(effect))
        return self._settle_result(effect, out.result)

    def finish(self, run_id, outcome) -> dict:
        """独立 UoW 推进 run（F340 契约：state=next_state、step=next_step、
        attempt+1）；operation 幂等保证不重复产生资源效果。"""
        oid = f'{outcome["run_id"]}-{outcome["step"]}-{outcome["attempt"]}'

        def mutate():
            cur = self._store.get_workflow_run(outcome["run_id"])
            d = dict(cur)
            d.update(version=0, state=outcome["plan"]["next_state"],
                     step=outcome["plan"]["next_step"],
                     attempt=cur["attempt"] + 1, updated_at_ms=self._clock())
            return {**outcome, "run": self._store.put_workflow_run(d)}

        res = self._operations.execute(
            "workflow_finish", SYSTEM_PRINCIPAL, oid,
            payload={k: outcome[k] for k in
                     ("run_id", "step", "attempt", "workflow_version")},
            expected_version=None,
            current_version=lambda: (self._store.get_workflow_run(
                outcome["run_id"]) or {}).get("version"),
            mutate=mutate)
        return res.result

    # ---- 内部 ----

    def _ghost(self) -> bool:
        return bool((self._chain.get("probe_session") or {}).get("ghost"))

    def _mutate(self, effect) -> dict:
        """单 effect 执行记账：Unrecoverable 捕获入记录（重放零重执行）；
        Recoverable 让其穿 UoW（回滚零记录，重试重执行）。"""
        try:
            result = self._handle(effect)
        except UnrecoverableEffectError as e:
            return {"params": dict(effect.params),
                    "error": {"code": e.code, "message": str(e)}}
        return {"params": dict(effect.params), "result": result}

    def _settle_result(self, effect, recorded) -> dict:
        if "error" in recorded:  # 记录在案的永久失败：原样再抛（零重执行）
            raise UnrecoverableEffectError(
                recorded["error"]["message"],
                code=recorded["error"].get("code", "internal"))
        self._chain[effect.action] = recorded["result"]
        return recorded

    def _handle(self, effect) -> dict:
        return getattr(self, f"_do_{effect.action}")(effect.params)

    def _do_preflight(self, p) -> dict:
        # host 前提预检：project_dir 缺席为永久配置错（不进 waiting 环）
        if not p.get("project_dir") or not os.path.isdir(p["project_dir"]):
            raise UnrecoverableEffectError(
                f"preflight project_dir 不存在: {p.get('project_dir')!r}",
                code="invalid_argument")
        return {"ok": True, "project_dir": p["project_dir"]}

    def _do_probe_session(self, p) -> dict:
        if self._sessions is None:  # 探活/create 皆需网关——缺席永久拒绝
            raise UnrecoverableEffectError(  # （dispatch bind 闸同语义）
                "探活不可用（sessions 未注入），禁恢复",
                code="state_conflict")
        # 旧 sid 只在此读取（identity.current_session）并写入 effect record
        old = self._identity.current_session(p["worker_principal_id"])
        ghost = old is not None and self._sessions.alive(old)
        return {"old_session_id": old, "ghost": ghost}

    def _do_create_session(self, p) -> dict:
        if self._ghost():  # 旧号仍活：零 duplicate
            return {"skipped": "ghost_notice"}
        out = resolve_build_env(  # F410 复用优先（env_on_disk 判据在盘复用）
            self._gitx, self._store, p["task_id"], p["project_dir"],
            on_disk=getattr(self._gitx, "env_on_disk", None), with_base=False)
        env = out["env"]
        sid = self._sessions.create(env, p["boot"], p.get("model"),
                                    p.get("harness"))
        return {"env": env, "sid": sid}

    def _do_issue_identity(self, p) -> dict:
        if self._ghost():
            return {"skipped": "ghost_notice"}
        sid = self._chain["create_session"]["sid"]
        out = self._identity.redispatch_worker_identity(p["task_id"], sid)
        return {"principal_id": p["worker_principal_id"],
                "session_id": sid,
                "pointer_file": out["credential"].pointer_file}

    def _do_bind(self, p) -> dict:
        if self._ghost():
            return {"skipped": "ghost_notice"}
        sid = self._chain["create_session"]["sid"]
        cur = self._identity.current_session(p["worker_principal_id"])
        if cur != sid:  # redispatch 已 bind——未生效属可等瞬时面
            raise RecoverableEffectError(
                f"bind 未生效: current={cur!r} target={sid!r}")
        return {"bound": True, "session_id": sid}

    def _do_wake(self, p) -> dict:
        if self._ghost():  # ghost 只收审计停手提示——不通知、零 prompt
            old = self._chain["probe_session"]["old_session_id"]
            return {"outcome": "ghost_notice", "old_session_id": old}
        sid = self._chain["create_session"]["sid"]
        if self._notify is not None:
            self._notify(p["task_id"], sid)
        return {"outcome": "woken", "session_id": sid}


class RecoveryWorkflow:
    """死亡会话恢复入口（F340 registry/executor 复用，零网关直调）。"""

    def __init__(self, registry, tasks, operations, *, gitx, sessions,
                 identity, notify=None, model_rule=None, clock=None):
        self._registry = registry
        self._tasks = tasks
        self._store = registry.store
        self._operations = operations
        self._gitx = gitx
        self._sessions = sessions
        self._identity = identity
        self._notify = notify
        self._model_rule = model_rule  # Req: F432 落定规则（None＝未装配）
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._executor = WorkflowExecutor(registry, operations,
                                          clock=self._clock)
        try:  # 重复装配（同 registry 双实例）幂等
            registry.register(WorkflowName.RECOVERY, _WORKFLOW_VERSION,
                              self._plan_factory)
        except ApiError as e:
            if e.code != "conflict":
                raise
        registry.activate(WorkflowName.RECOVERY, _WORKFLOW_VERSION)

    # ---- 入口 ----

    def recover(self, task_id, reason, expected_version, operation_id) -> dict:
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if reason is not None and not isinstance(reason, str):
            raise _invalid("reason 须 str 或缺省")
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):
            raise _invalid("expected_version 须 int（bool 拒）")
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:  # ':' 为 store ident 段保留符
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        with task_lock(task_id):  # 共享 per-task 锁：与 start/cancel 互斥
            return self._recover_locked(task_id, reason, expected_version,
                                        operation_id)

    def _recover_locked(self, task_id, reason, expected_version,
                        operation_id) -> dict:
        probe = self._operations.replay(
            action="recovery_start", principal_id=SYSTEM_PRINCIPAL,
            operation_id=operation_id,
            payload={"task_id": task_id, "reason": reason},
            expected_version=None)
        if probe is not None:  # 同键重放：首跑结果，零副作用
            return {"task": data_to_resource(probe.result["task"]),
                    "run": run_from_data(probe.result["run"])}
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        task = data_to_resource(row)
        if task.state is not TaskState.RUNNING:  # 非 running 零效果拒
            if task.state is TaskState.CANCELLED:  # cancel×recover 互锁：
                run = self._inflight_run(task_id)  # 在飞 run 先结算再拒
                if run is not None:
                    settle_cancelled_run(self._registry, self._store,
                                         self._operations, run.id, task_id,
                                         action="recovery_cancel",
                                         clock=self._clock)
            raise ApiError(code="state_conflict",
                           message=f"recover 非法起始态: {task.state.value}",
                           details={"version": task.version,
                                    "from": task.state.value})
        run = self._ensure_run(task, expected_version)
        runner = CancelGuard(
            RecoveryEffectRunner(
                self._gitx, self._sessions, self._identity,
                self._operations, self._store, run_id=run.id,
                step=run.step, attempt=run.attempt, task_id=run.task_id,
                notify=self._notify, clock=self._clock),
            self._registry, self._store, self._operations,
            run_id=run.id, task_id=run.task_id, action="recovery_cancel",
            clock=self._clock)
        try:
            self._executor.step(run.id, runner)
        except RunCancelled:  # per-effect/finish 复核命中：run 已结算 cancelled
            raise ApiError(
                code="state_conflict",
                message="task 已取消：run 以 recovery_cancel 结算",
                details={"run_id": run.id}) from None
        except UnrecoverableEffectError as err:
            self._settle_failed(run, task_id, err)  # run failed（task 不动）
            raise
        final_task = data_to_resource(self._store.get_task_v4(task_id))
        out = self._operations.execute(
            action="recovery_start", principal_id=SYSTEM_PRINCIPAL,
            operation_id=operation_id,
            payload={"task_id": task_id, "reason": reason},
            expected_version=None, current_version=lambda: None,
            mutate=lambda: {"task": resource_to_data(final_task),
                            "run": _run_to_data(self._registry.resume(run.id))})
        return {"task": data_to_resource(out.result["task"]),
                "run": run_from_data(out.result["run"])}

    # ---- run 生命面 ----

    def _ensure_run(self, task, expected_version):
        """CAS＋run 取得：expected_version 等值当前 task.version（fresh/
        resume 同规，per-task 锁内等值复核）；在飞 recovery run resume
        （pinned workflow_version），否则 new_run。"""
        if expected_version != task.version:
            raise ApiError(code="version_conflict",
                           message="expected_version 与当前 task 版本不符",
                           details={"version": task.version,
                                    "expected": expected_version})
        run = self._inflight_run(task.id)
        if run is not None:
            return run  # resume：只执行未完成效果
        return self._registry.new_run(WorkflowName.RECOVERY, task.id)

    def _inflight_run(self, task_id):
        rows = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id
                and r["name"] == WorkflowName.RECOVERY.value
                and r["state"] in _INFLIGHT]
        if not rows:
            return None
        latest = max(rows, key=lambda r: (r["updated_at_ms"], r["id"]))
        return run_from_data(latest)

    def _plan_factory(self, run) -> EffectPlan:
        """确定性 plan：params 只放 running 期冻结的 task 字段（同 run 同
        plan）；effects 顺序冻结，idx 入 audit 供 per-effect operation id。"""
        task = data_to_resource(self._store.get_task_v4(run.task_id))
        params = {"task_id": run.task_id,
                  "worker_principal_id": worker_principal_for_task(run.task_id),
                  "project_dir": task.project_dir,
                  "model": resolve_model(task.model, task.harness,
                                         self._model_rule),
                  "harness": task.harness or "opencode",
                  "boot": DISPATCH_BOOT}
        return EffectPlan(
            tuple(Effect(action, {k: params[k] for k in keys},
                         audit={"idx": i})
                  for i, (action, keys) in enumerate(_EFFECT_PARAMS)),
            WorkflowRunState.SUCCEEDED, "done")

    def _settle_failed(self, run, task_id, err):
        """Unrecoverable 收口：run failed＋error 入 recovery_fail payload。
        task 保持 running——模型 RUNNING 无 blocked 出边（禁伪转，F342
        边界：阻断收敛归人工/后续单）。"""
        now = self._clock()
        payload = {"run_id": run.id, "task_id": task_id, "step": run.step,
                   "attempt": run.attempt,
                   "error": {"code": getattr(err, "code", None) or "internal",
                             "message": str(err)}}

        def mutate():
            cur = self._store.get_workflow_run(run.id)
            if cur["state"] != "failed":  # 终态直写（F340 finish 同口径）
                d = dict(cur)
                d.update(version=0, state="failed", updated_at_ms=now)
                return {"run": self._store.put_workflow_run(d)}
            return {"run": cur}  # 重复 settle 幂等

        self._operations.execute(
            action="recovery_fail", principal_id=SYSTEM_PRINCIPAL,
            operation_id=f"{run.id}-fail", payload=payload,
            expected_version=None, current_version=lambda: None,
            mutate=mutate)
