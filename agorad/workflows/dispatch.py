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
SessionGateway 调用（网关仅构造注入 runner；例外＝_settle_failed 收口
时对遗留启动会话的 terminate＋bootstrap 牌撤销清理，Req: F430）。RecoverableEffectError：
run 保持 waiting、task 保持 dispatched，同键重试只执行未完成效果；
UnrecoverableEffectError：dispatch_fail operation（system-agorad）一次
收口 run failed＋task 经新合法迁移 dispatched→blocked＋error 入该
operation payload，不执行后续效果。blocked 重派保留 principal
（worker_principal_for_task 稳定），新 session/pointer 由
create_session/issue_identity 再生。首派前 worker principal 预落户
（F382 已知前置的生产接线，Req: F403——assign 语义闸要求在案而
issue_identity effect 在 assign 后）。per-task 锁（application.task.
task_lock 模块级共享，Req: F342）串行并发同 task start/cancel/recover：
一次环境/session 效果＋一次 dispatch_start 重放。

F342 增量：expected_version 须 int（bool 拒）；resume（dispatched 在飞
run 续跑）CAS＝expected_version 等值当前 task.version（post-assign 版
本），陈旧 version_conflict 零效果；task 已 cancelled 时 _ensure_run 先
以 dispatch_cancel operation（principal=system-agorad、operation_id=
<run_id>-cancel、expected_version=run.version CAS）结算 waiting run 再
state_conflict；CancelGuard 每 effect 前复核 task 未 cancelled——cancelled
即结算 run 并停止后续效果（跨进程 cancel 兜底），零取消后 env/session/
token。
"""
import contextlib
import sys
import time

from agorad.api import ApiError
from agorad.access.effect_runner import (EFFECT_ACTION, EFFECT_PRINCIPAL,
                                         DispatchEffectRunner,
                                         UnrecoverableEffectError)
from agorad.access.model_rule import resolve as resolve_model
from agorad.application.task import (data_to_resource, resource_to_data,
                                     task_lock)
from agorad.model import (Role, TaskState, transition_task,
                          worker_principal_for_task, WorkflowName,
                          WorkflowRunState)
from agorad.workflows.executor import WorkflowExecutor
from agorad.workflows.registry import (Effect, EffectPlan, SYSTEM_PRINCIPAL,
                                       run_from_data)

__all__ = ["DispatchWorkflow", "DISPATCH_BOOT", "CancelGuard",
           "RunCancelled", "settle_cancelled_run"]

DISPATCH_BOOT = "agora-dispatch-boot"  # create_session 首条注入（wake 不重复）
_CREATE_SESSION_IDX = 2  # 效果序：preflight(0)→build_env(1)→create_session(2)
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


class RunCancelled(Exception):
    """task 已取消壳（plain——不穿 UoW；workflow 层转 ApiError
    state_conflict，F342 cancel 互锁）。"""


def settle_cancelled_run(registry, store, operations, run_id, task_id, *,
                         action, clock=None):
    """in-flight run 结算 cancelled（Req: F342）：cancel 类 operation
    （principal=system-agorad、operation_id=<run_id>-cancel、
    expected_version=run.version CAS）；终态直写（F340 finish 同口径），
    已 cancelled 幂等，succeeded/failed 终态 state_conflict fail-closed
    （跨进程竞态不覆盖既有终态）。"""
    now = (clock or (lambda: int(time.time() * 1000)))()
    run = registry.resume(run_id)
    payload = {"run_id": run_id, "task_id": task_id, "step": run.step,
               "attempt": run.attempt}

    def mutate():
        cur = store.get_workflow_run(run_id)
        if cur is None:
            raise _Shell(ApiError(code="not_found",
                                  message=f"workflow run 不存在: {run_id}"))
        if cur["state"] == "cancelled":  # 重复结算幂等
            return {"run": cur}
        if cur["state"] in ("succeeded", "failed"):
            raise _Shell(ApiError(
                code="state_conflict",
                message=f"run 已终态 {cur['state']}，禁 cancel 结算"))
        d = dict(cur)
        d.update(version=0, state="cancelled", updated_at_ms=now)
        return {"run": store.put_workflow_run(d)}

    try:
        operations.execute(
            action=action, principal_id=SYSTEM_PRINCIPAL,
            operation_id=f"{run_id}-cancel", payload=payload,
            expected_version=run.version,
            current_version=lambda: (store.get_workflow_run(run_id)
                                     or {}).get("version"),
            mutate=mutate)
    except _Shell as s:
        raise s.err from None


class CancelGuard:
    """per-effect cancel 复核壳（Req: F342）：EffectRunner 装饰面——每个
    effect 前复核 task 未 cancelled；cancelled 即结算 run（action 指定
    dispatch_cancel/recovery_cancel）并停 RunCancelled，不产生取消后的
    环境/session/token。单进程内 start/recover 与 cancel 同 per-task 锁
    互斥、本复核恒通过；跨进程 cancel（无共享锁）漏网面由此兜底。finish
    同复核（尾窗：cancel 落在末 effect 与 finish 之间禁覆写 cancelled）。"""

    def __init__(self, inner, registry, store, operations, *, run_id,
                 task_id, action, clock=None):
        self._inner = inner
        self._registry = registry
        self._store = store
        self._operations = operations
        self._run_id = run_id
        self._task_id = task_id
        self._action = action
        self._clock = clock or (lambda: int(time.time() * 1000))

    def execute(self, effect) -> dict:
        self._check()
        return self._inner.execute(effect)

    def finish(self, run_id, outcome) -> dict:
        self._check()  # 尾窗复核：cancel 落在末 effect 后禁 finish 覆写终态
        return self._inner.finish(run_id, outcome)

    def _check(self):
        row = self._store.get_task_v4(self._task_id)
        if row is not None and row.get("state") == "cancelled":
            settle_cancelled_run(self._registry, self._store,
                                 self._operations, self._run_id,
                                 self._task_id, action=self._action,
                                 clock=self._clock)
            raise RunCancelled()


def _run_to_data(run) -> dict:
    return {"id": run.id, "name": run.name.value,
            "workflow_version": run.workflow_version, "version": run.version,
            "state": run.state.value, "step": run.step, "attempt": run.attempt,
            "task_id": run.task_id, "created_at_ms": run.created_at_ms,
            "updated_at_ms": run.updated_at_ms}


class DispatchWorkflow:
    """分阶段派发入口（F340 registry/executor 复用，零网关直调）。"""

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
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):  # Req: F342
            raise _invalid("expected_version 须 int（bool 拒）")
        with task_lock(task_id):  # 模块级共享锁：与 cancel/recover 互斥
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
        runner = CancelGuard(
            DispatchEffectRunner(
                self._gitx, self._sessions, self._identity, self._operations,
                self._store, run_id=run.id, step=run.step,
                attempt=run.attempt, task_id=run.task_id,
                notify=self._notify, clock=self._clock),
            self._registry, self._store, self._operations,
            run_id=run.id, task_id=run.task_id, action="dispatch_cancel",
            clock=self._clock)
        try:
            self._executor.step(run.id, runner)
        except RunCancelled:  # per-effect 复核命中：run 已结算 cancelled
            raise ApiError(
                code="state_conflict",
                message="task 已取消：run 以 dispatch_cancel 结算",
                details={"run_id": run.id}) from None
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
        （recoverable 重试/crash 恢复，CAS＝post-assign task.version 等值
        ——Req: F342，陈旧 version_conflict 零效果）；其余 state_conflict
        零记录。cancel 已提交而 run 仍 in-flight：先 dispatch_cancel 结算
        再拒（同键重试同拒）。assign 先行且独立——失败零孤儿 pending run。"""
        if task.state is TaskState.CANCELLED:
            run = self._inflight_run(task.id)
            if run is not None:
                settle_cancelled_run(self._registry, self._store,
                                     self._operations, run.id, task.id,
                                     action="dispatch_cancel",
                                     clock=self._clock)
            raise ApiError(code="state_conflict",
                           message=f"start 非法起始态: {task.state.value}",
                           details={"version": task.version,
                                    "from": task.state.value})
        if task.state is TaskState.DISPATCHED:
            run = self._inflight_run(task.id)
            if run is not None:
                if expected_version != task.version:  # 锁内等值 CAS
                    raise ApiError(
                        code="version_conflict",
                        message="expected_version 与当前 task 版本不符",
                        details={"version": task.version,
                                 "expected": expected_version})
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
        if self._store.get_principal(worker_pid) is None:
            # F382 已知前置的生产接线（Req: F403）：assign 语义闸要求
            # principal 在案，而 issue_identity effect 在 assign 之后——
            # 首派在此预落户（幂等；UoW 独立提交）
            with self._store.uow():
                self._store.put_principal(worker_pid, "worker")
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
        """Unrecoverable 收口：run failed＋task dispatched→blocked＋error
        入 dispatch_fail operation payload（canonical 先于 mutate）。F430：
        create_session 已留会话则尽力而为 terminate＋revoke_session 撤其
        bootstrap 牌（连 credential.json/token 文件）——防无身份会话带
        shell 滞留读面。网关/撤销病放弃——重派侧 bind 接管闸兜底。"""
        self._cleanup_created_session(task_id, run.id)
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

    def _cleanup_created_session(self, task_id, run_id):
        """F430：读取 create_session 效果记录（单步工作流恒 start/1 位）
        的 sid，尽力而为 terminate 遗留启动会话＋revoke_session 撤销该
        会话 bootstrap 牌（文件面 credential.json/token 连目录清；worker
        自名义过权限闸）。撤销病/删除病一律放弃（重派接管闸兜底）。"""
        rec = self._store.get_operation(
            EFFECT_PRINCIPAL, EFFECT_ACTION,
            f"{run_id}-start-1-{_CREATE_SESSION_IDX}")
        sid = ((rec.result or {}).get("result") or {}).get("sid") \
            if rec is not None else None
        if not (isinstance(sid, str) and sid):
            return
        terminate = getattr(self._sessions, "terminate", None)
        if callable(terminate):
            try:
                terminate(sid)
            except Exception as e:  # noqa: BLE001 ——删除病/面缺失留痕降级
                print(f"agorad-v4 session terminate failed on {sid!r}: {e}",
                      file=sys.stderr, flush=True)
        revoke = getattr(self._identity, "revoke_session", None)
        if callable(revoke):
            pid = worker_principal_for_task(task_id)
            with contextlib.suppress(Exception):  # 同键幂等；CAS 病放弃
                revoke(pid, sid, pid, "worker",
                       f"{run_id}-identity-cleanup")
