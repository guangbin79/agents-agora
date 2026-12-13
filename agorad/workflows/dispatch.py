"""agorad.workflows.dispatch — 分阶段派发工作流（Req: F341）。

start(task_id, actor, role, expected_version, operation_id) -> {task, run}：
权限（root 或 task.owner）→ dispatch_start 同键重放探针（首跑 {task,run}
落账）→ todo/blocked 状态预读（非法即拒，零 operation 记录）→
assign_for_dispatch（原子 todo/blocked→dispatched，CAS 兜 TOCTOU，独立
operation）→ registry.new_run（pinned run）——两步禁嵌套 UoW，assign
失败零孤儿 pending run → WorkflowExecutor.step（F340 phase-1 waiting→
逐 effect 独立 operation 幂等执行→finish succeeded）。效果顺序冻结：
preflight→build_env→create_session→issue_identity→bind→wake；所有效果
经 EffectRunner（DispatchEffectRunner），workflow 零直接 Gitx/
SessionGateway 调用（网关仅构造注入 runner）。RecoverableEffectError：
run 保持 waiting、task 保持 dispatched，同键重试只执行未完成效果；
UnrecoverableEffectError：dispatch_fail operation（system-agorad）一次
收口 run failed＋task 经新合法迁移 dispatched→blocked＋error 入该
operation payload，不执行后续效果。blocked 重派保留 principal
（worker_principal_for_task 稳定），新 session/pointer 由
create_session/issue_identity 再生。per-task 锁串行并发同 task start：
一次环境/session 效果＋一次 dispatch_start 重放。
"""
import threading
import time
import weakref

from agorad.api import ApiError
from agorad.access.effect_runner import (DispatchEffectRunner,
                                         UnrecoverableEffectError)
from agorad.application.task import data_to_resource, resource_to_data
from agorad.model import (Role, TaskState, transition_task,
                          worker_principal_for_task, WorkflowName,
                          WorkflowRunState)
from agorad.workflows.executor import WorkflowExecutor
from agorad.workflows.registry import (Effect, EffectPlan, SYSTEM_PRINCIPAL,
                                       run_from_data)

__all__ = ["DispatchWorkflow", "DISPATCH_BOOT"]

DISPATCH_BOOT = "agora-dispatch-boot"  # create_session 首条注入（wake 不重复）
_WORKFLOW_VERSION = 1
# 效果顺序冻结＋各自 params 键位（params 最小面，入 operation payload）
_EFFECT_PARAMS = (
    ("preflight", ("task_id", "project_dir")),
    ("build_env", ("task_id", "project_dir")),
    ("create_session", ("task_id", "boot", "model", "harness")),
    ("issue_identity", ("task_id", "worker_principal_id")),
    ("bind", ("task_id", "worker_principal_id")),
    ("wake", ("task_id",)),
)
_INFLIGHT = frozenset(s.value for s in (WorkflowRunState.PENDING,
                                        WorkflowRunState.RUNNING,
                                        WorkflowRunState.WAITING))


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Shell(Exception):
    """frozen ApiError 不可穿 UoW contextlib CM——mutate 内抛本壳（存 err），
    CM 外转真 ApiError（F317 _Reject 同理）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


def _run_to_data(run) -> dict:
    return {"id": run.id, "name": run.name.value,
            "workflow_version": run.workflow_version, "version": run.version,
            "state": run.state.value, "step": run.step, "attempt": run.attempt,
            "task_id": run.task_id, "created_at_ms": run.created_at_ms,
            "updated_at_ms": run.updated_at_ms}


class DispatchWorkflow:
    """分阶段派发入口（F340 registry/executor 复用，零网关直调）。"""

    def __init__(self, registry, tasks, operations, *, gitx, sessions,
                 identity, notify=None, clock=None):
        self._registry = registry
        self._tasks = tasks
        self._store = registry.store
        self._operations = operations
        self._gitx = gitx
        self._sessions = sessions
        self._identity = identity
        self._notify = notify
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._executor = WorkflowExecutor(registry, operations,
                                          clock=self._clock)
        self._locks = weakref.WeakValueDictionary()
        self._locks_guard = threading.Lock()
        try:  # 重复装配（同 registry 双实例）幂等
            registry.register(WorkflowName.DISPATCH, _WORKFLOW_VERSION,
                              self._plan_factory)
        except ApiError as e:
            if e.code != "conflict":
                raise
        registry.activate(WorkflowName.DISPATCH, _WORKFLOW_VERSION)

    # ---- 入口 ----

    def start(self, task_id, actor_principal_id, actor_role, expected_version,
              operation_id) -> dict:
        if not isinstance(actor_principal_id, str) or not actor_principal_id:
            raise _invalid("principal_id 须非空 str")
        try:
            role = actor_role if isinstance(actor_role, Role) \
                else Role(actor_role)
        except ValueError:
            raise _invalid(f"未知 role: {actor_role!r}") from None
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:  # ':' 为 store ident 段保留符
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        with self._lock_for(task_id):  # 并发同 task 串行
            return self._start_locked(task_id, actor_principal_id, role,
                                      expected_version, operation_id)

    def _start_locked(self, task_id, actor, role, expected_version,
                      operation_id) -> dict:
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        if role is not Role.ROOT and row["owner_principal_id"] != actor:
            raise ApiError(code="unauthorized",
                           message=f"task {task_id} 仅 root/owner 可派发")
        probe = self._operations.replay(
            action="dispatch_start", principal_id=actor,
            operation_id=operation_id, payload={"task_id": task_id},
            expected_version=None)
        if probe is not None:  # 同键重放：首跑结果，零副作用
            return {"task": data_to_resource(probe.result["task"]),
                    "run": run_from_data(probe.result["run"])}
        task = data_to_resource(row)
        run = self._ensure_run(task, expected_version)
        runner = DispatchEffectRunner(
            self._gitx, self._sessions, self._identity, self._operations,
            self._store, run_id=run.id, step=run.step, attempt=run.attempt,
            task_id=run.task_id, notify=self._notify, clock=self._clock)
        try:
            self._executor.step(run.id, runner)
        except UnrecoverableEffectError as err:
            self._settle_failed(run, task_id, err)  # run failed＋task blocked
            raise
        final_task = data_to_resource(self._store.get_task_v4(task_id))
        out = self._operations.execute(
            action="dispatch_start", principal_id=actor,
            operation_id=operation_id, payload={"task_id": task_id},
            expected_version=None, current_version=lambda: None,
            mutate=lambda: {"task": resource_to_data(final_task),
                            "run": _run_to_data(
                                self._registry.resume(run.id))})
        return {"task": data_to_resource(out.result["task"]),
                "run": run_from_data(out.result["run"])}

    # ---- run 生命面 ----

    def _ensure_run(self, task, expected_version):
        """状态预读：todo/blocked 全新派发；dispatched 仅在飞 run 续跑
        （recoverable 重试/crash 恢复）；其余 state_conflict 零记录。
        assign 先行且独立——失败零孤儿 pending run。"""
        if task.state is TaskState.DISPATCHED:
            run = self._inflight_run(task.id)
            if run is not None:
                return run  # resume：只执行未完成效果
            raise ApiError(code="state_conflict",
                           message=f"start 非法起始态: {task.state.value}",
                           details={"version": task.version,
                                    "from": task.state.value})
        if task.state not in (TaskState.TODO, TaskState.BLOCKED):
            raise ApiError(code="state_conflict",
                           message=f"start 非法起始态: {task.state.value}",
                           details={"version": task.version,
                                    "from": task.state.value})
        worker_pid = worker_principal_for_task(task.id)  # 重派稳定 principal
        self._tasks.assign_for_dispatch(task.id, worker_pid, expected_version)
        return self._registry.new_run(WorkflowName.DISPATCH, task.id)

    def _inflight_run(self, task_id):
        rows = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id
                and r["name"] == WorkflowName.DISPATCH.value
                and r["state"] in _INFLIGHT]
        if not rows:
            return None
        latest = max(rows, key=lambda r: (r["updated_at_ms"], r["id"]))
        return run_from_data(latest)

    def _plan_factory(self, run) -> EffectPlan:
        """确定性 plan（task 字段 dispatched 后冻结）：同 run 同 plan；
        effects 顺序冻结，idx 入 audit 供 per-effect operation id。"""
        task = data_to_resource(self._store.get_task_v4(run.task_id))
        params = {"task_id": run.task_id,
                  "worker_principal_id": worker_principal_for_task(run.task_id),
                  "project_dir": task.project_dir, "model": task.model,
                  "harness": task.harness or "opencode",
                  "boot": DISPATCH_BOOT}
        return EffectPlan(
            tuple(Effect(action, {k: params[k] for k in keys},
                         audit={"idx": i})
                  for i, (action, keys) in enumerate(_EFFECT_PARAMS)),
            WorkflowRunState.SUCCEEDED, "done")

    def _settle_failed(self, run, task_id, err):
        """Unrecoverable 收口：run failed＋task dispatched→blocked＋error
        入 dispatch_fail operation payload（canonical 先于 mutate）。"""
        now = self._clock()
        payload = {"run_id": run.id, "task_id": task_id, "step": run.step,
                   "attempt": run.attempt,
                   "error": {"code": getattr(err, "code", None) or "internal",
                             "message": str(err)}}
        try:
            self._operations.execute(
                action="dispatch_fail", principal_id=SYSTEM_PRINCIPAL,
                operation_id=f"{run.id}-fail", payload=payload,
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._fail_mutate(run.id, task_id, now))
        except _Shell as s:
            raise s.err from None

    def _fail_mutate(self, run_id, task_id, now):
        cur = self._store.get_workflow_run(run_id)
        run_data = dict(cur)
        if cur["state"] != "failed":  # 终态直写（F340 finish 同口径）
            run_data.update(version=0, state="failed", updated_at_ms=now)
            run_data = self._store.put_workflow_run(run_data)
        row = self._store.get_task_v4(task_id)
        task = data_to_resource(row)
        if task.state is TaskState.BLOCKED:  # 重复 settle 幂等
            return {"run": run_data, "task": row}
        if task.state is not TaskState.DISPATCHED:
            raise _Shell(ApiError(
                code="state_conflict",
                message=f"dispatch_fail 非法 task 态: {task.state.value}"))
        blocked = transition_task(task, TaskState.BLOCKED, now)  # F341 新边
        return {"run": run_data,
                "task": self._store.put_task_v4(resource_to_data(blocked))}

    def _lock_for(self, task_id):
        with self._locks_guard:  # per-task 锁：单进程内同 task start 串行
            lock = self._locks.get(task_id)
            if lock is None:
                lock = self._locks[task_id] = threading.Lock()
            return lock
