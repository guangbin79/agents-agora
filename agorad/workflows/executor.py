"""agorad.workflows.executor — 确定性步骤执行器（Req: F340）。

两阶段完成：step(run_id, effect_runner) 对同一 run 持 per-run 锁串行——
finish 探测（action=workflow_finish、principal=system-agorad、
expected_version=None、payload={run_id,step,attempt,workflow_version} 稳
定不漂移）命中即重放（不重复 execute/finish）；未命中则 pending/running
先经 OperationService 提交 phase-1（action=workflow-<name>、
expected_version=run.version、operation_id=<run_id>-<step>-<attempt>，
快照 waiting＋携 plan），再按 pinned factory 重算的 plan 执行
EffectRunner.execute（空 effects 跳过），成功后 EffectRunner.finish 在
独立 UoW 记录结果并推进 next_state/next_step/attempt+1/version+1。
effect 失败保持 waiting（finish 不落），resume 可重试。并发语义限单
进程 per-run 互斥，跨进程不作保证。

phase-1 直写 waiting 快照不走 transition_run：F339 迁移矩阵冻结
（pending 仅出边 running），本单模型面仅补校验；迁移安全性由 operation
管道承担（expected_version CAS＋同 canonical 幂等重放）。
"""
import threading
import time
import weakref

from agorad.api import ApiError
from agorad.model import WorkflowRunState

from agorad.workflows.registry import (SYSTEM_PRINCIPAL, TERMINAL_STATES,
                                       plan_to_dict)

__all__ = ["WorkflowExecutor"]

_STEPPABLE = frozenset({WorkflowRunState.PENDING, WorkflowRunState.RUNNING,
                        WorkflowRunState.WAITING})


class _Gone(Exception):
    """plain 壳：frozen ApiError 不可穿 UoW contextlib CM（F317 _Reject
    同理）——mutate 内抛本壳，CM 外转真 ApiError。"""


class WorkflowExecutor:
    """run 步骤执行：finish 探测→phase-1→execute→finish，per-run 串行。"""

    def __init__(self, registry, operations, *, clock=None):
        self._registry = registry
        self._ops = operations
        self._clock = clock or (lambda: int(time.time() * 1000))
        # WeakValueDictionary：锁随 in-flight step 存活（with 持强引用），
        # step 结束即回收——per-run 锁不随累计 run 数无界增长
        self._locks = weakref.WeakValueDictionary()
        self._locks_guard = threading.Lock()

    def _lock_for(self, run_id):
        with self._locks_guard:  # per-run 锁：单进程内同 run 串行
            lock = self._locks.get(run_id)
            if lock is None:
                lock = self._locks[run_id] = threading.Lock()
            return lock

    def step(self, run_id, effect_runner) -> dict:
        with self._lock_for(run_id):
            return self._step_locked(run_id, effect_runner)

    def _step_locked(self, run_id, effect_runner) -> dict:
        run = self._registry.resume(run_id)
        step, attempt = self._probe_pos(run)
        probe = self._ops.replay(
            action="workflow_finish", principal_id=SYSTEM_PRINCIPAL,
            operation_id=self._op_id(run_id, step, attempt),
            payload={"run_id": run.id, "step": step, "attempt": attempt,
                     "workflow_version": run.workflow_version},
            expected_version=None)
        if probe is not None:  # finish 已落：重放首跑结果，不再动效果
            return {"run": self._registry.resume(run_id),
                    "effect_result": probe.result.get("effect_result", {}),
                    "replayed": True}
        if run.state not in _STEPPABLE:
            raise ApiError(code="state_conflict",
                           message=f"终态 run 无 finish 记录: "
                                   f"{run.state.value}")
        plan = self._registry.factory_for(run.name,
                                          run.workflow_version)(run)
        if run.state is WorkflowRunState.WAITING:
            # waiting 恒定视作已提交（规则 4）——但 next_state=waiting 的
            # finish 会把 run 停在新 step 的 waiting：以 phase-1 记录在案
            # 与否甄别（裸查不比 canonical——expected_version 已随提交
            # 漂移），缺席则补提交（快照 waiting→waiting）
            rec = self._registry.store.get_operation(
                SYSTEM_PRINCIPAL, f"workflow-{run.name.value}",
                self._op_id(run.id, run.step, run.attempt))
            if rec is None:
                self._commit_phase1(run, plan)
        else:  # pending/running
            self._commit_phase1(run, plan)
        effect_result = {"results": [effect_runner.execute(e)
                                     for e in plan.effects]} \
            if plan.effects else {}
        outcome = {"run_id": run.id, "step": run.step,
                   "attempt": run.attempt,
                   "workflow_version": run.workflow_version,
                   "plan": plan_to_dict(plan), "effect_result":
                       effect_result}
        effect_runner.finish(run.id, outcome)  # 独立 UoW 推进 run
        return {"run": self._registry.resume(run_id),
                "effect_result": effect_result, "replayed": False}

    def _probe_pos(self, run):
        """探测位置：终态 run 的 finish 记录在 attempt+1 前快照——取历史
        倒数第二快照的 (step, attempt)（finish 落账时位置，稳定不漂移）。"""
        if run.state in TERMINAL_STATES:
            history = self._registry.store.workflow_run_versions(run.id)
            if len(history) < 2:
                raise ApiError(code="state_conflict",
                               message=f"终态 run 缺前驱快照: {run.id}")
            return history[-2]["step"], history[-2]["attempt"]
        return run.step, run.attempt

    def _op_id(self, run_id, step, attempt):
        return f"{run_id}-{step}-{attempt}"  # ':' 为 store ident 保留符

    def _commit_phase1(self, run, plan):
        """phase-1：run waiting＋当前 step/attempt（一次提交，waiting 不重
        提交）；expected_version=run.version CAS。"""
        store = self._registry.store
        now = self._clock()

        def mutate():
            cur = store.get_workflow_run(run.id)
            if cur is None:
                raise _Gone()  # plain 壳穿 CM，CM 外转真 ApiError
            stored = store.put_workflow_run(
                {**cur, "version": 0, "state": WorkflowRunState.WAITING.value,
                 "updated_at_ms": now})
            return {"run": stored, "plan": plan_to_dict(plan)}

        try:
            self._ops.execute(
                action=f"workflow-{run.name.value}",
                principal_id=SYSTEM_PRINCIPAL,
                operation_id=self._op_id(run.id, run.step, run.attempt),
                payload={"run_id": run.id, "step": run.step,
                         "attempt": run.attempt,
                         "workflow_version": run.workflow_version},
                expected_version=run.version,
                current_version=lambda: (store.get_workflow_run(run.id)
                                         or {}).get("version"),
                mutate=mutate)
        except _Gone:
            raise ApiError(code="not_found",
                           message=f"workflow run 不存在: {run.id}") from None
