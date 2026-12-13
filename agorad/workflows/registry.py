"""agorad.workflows.registry — 纯 EffectPlan registry（Req: F340）。

Effect/EffectPlan 词汇（frozen）、EffectRunner Protocol（宿主效果执行
面）与 WorkflowRegistry：register/activate 管理 (name, version)→factory，
new_run 钉当时 active version 持久化 pending，resume 恒按 pinned
workflow_version 取 factory（不取最新版），retirement_safe 仅当该
(name, workflow_version) 全部 run 终态（无 run vacuous true）。
零 I/O 实现：存储经注入实例的 duck-typed v4 workflow run 全版本面
（put/get/workflow_runs_all，同 agorad.gitstore 形状子集）。
"""
import dataclasses
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.model import (WorkflowName, WorkflowRun, WorkflowRunState)

__all__ = ["Effect", "EffectPlan", "EffectRunner", "WorkflowRegistry",
           "INITIAL_STEP", "SYSTEM_PRINCIPAL", "TERMINAL_STATES",
           "plan_to_dict"]

INITIAL_STEP = "start"  # new_run 初始 step（factory 按此产出首 plan）
# store ident 段禁 ':'（_v4_seg 分隔符保留），goal 字面 system:agorad /
# workflow:<name> / run_id:step:attempt 的 ':' 统一改 '-'（Req: F340）
SYSTEM_PRINCIPAL = "system-agorad"
TERMINAL_STATES = frozenset({WorkflowRunState.SUCCEEDED,
                             WorkflowRunState.FAILED,
                             WorkflowRunState.CANCELLED})
_TERMINAL_VALUES = frozenset(s.value for s in TERMINAL_STATES)


class _Collision(Exception):
    """plain 壳：frozen ApiError 不可穿 UoW contextlib CM（__exit__ 平赋
    __traceback__ 触发 FrozenInstanceError，F317 _Reject 同理）——CM 内
    抛本壳，CM 外转真 ApiError。"""


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


@dataclasses.dataclass(frozen=True)
class Effect:
    """一次宿主/文件效果的确定性描述（不入 run 记录，仅随 plan/operation
    result 存续）。"""

    action: str
    params: dict
    due_at_ms: int | None = None
    audit: dict = dataclasses.field(default_factory=dict)
    outbox: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class EffectPlan:
    """单步计划：effects 按序执行，finish 后推进 next_state/next_step。
    不入 run 记录——由 pinned factory 从 run 确定性重算（同 step/attempt
    同 plan）。"""

    effects: tuple
    next_state: WorkflowRunState
    next_step: str


def plan_to_dict(plan: EffectPlan) -> dict:
    """plan → JSON 形（operation result 携带面；非入 run 记录）。"""
    return {"effects": [{"action": e.action, "params": dict(e.params),
                         "due_at_ms": e.due_at_ms, "audit": dict(e.audit),
                         "outbox": dict(e.outbox)} for e in plan.effects],
            "next_state": plan.next_state.value,
            "next_step": plan.next_step}


@runtime_checkable
class EffectRunner(Protocol):
    """宿主效果执行面。execute 产生资源效果（宿主须幂等，崩溃重试会重
    调）；finish 在独立 UoW 记录 workflow_finish operation 并推进 run
    （state=plan.next_state、step=next_step、attempt+1、version+1），
    不得重复产生同一资源效果（operation 幂等保证）。"""

    def execute(self, effect: Effect) -> dict: ...

    def finish(self, run_id: str, outcome: dict) -> dict: ...


class WorkflowRegistry:
    """(name, version)→factory 名册＋run 生命周期面。factory 契约：
    factory(run) -> EffectPlan，且须确定性——同 run 状态同 plan。"""

    def __init__(self, store, *, clock=None):
        self.store = store
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._factories = {}  # (WorkflowName, version) -> factory
        self._active = {}  # WorkflowName -> version

    @staticmethod
    def _name(value) -> WorkflowName:
        if isinstance(value, WorkflowName):
            return value
        if isinstance(value, str):
            try:
                return WorkflowName(value)
            except ValueError:
                pass
        raise _invalid(f"name 非法: {value!r}")

    def register(self, name, version, factory):
        name = self._name(name)
        if type(version) is not int or version < 1:
            raise _invalid("version 必须是正 int（bool 拒）")
        if not callable(factory):
            raise _invalid("factory 必须可调用")
        if (name, version) in self._factories:
            raise ApiError(code="conflict",
                           message=f"{name.value} v{version} 已注册")
        self._factories[(name, version)] = factory

    def activate(self, name, version):
        name = self._name(name)
        if type(version) is not int or (name, version) not in self._factories:
            raise ApiError(code="not_found",
                           message=f"{name.value} v{version} 未注册")
        self._active[name] = version

    def factory_for(self, name, workflow_version):
        name = self._name(name)  # str 入参同型归一（与兄弟方法一致）
        if type(workflow_version) is not int or workflow_version < 1:
            raise _invalid("workflow_version 必须是正 int（bool 拒）")
        try:
            return self._factories[(name, workflow_version)]
        except KeyError:
            raise ApiError(code="not_found",
                           message=f"{name.value} v{workflow_version} "
                                   f"factory 未注册") from None

    def new_run(self, name, task_id) -> WorkflowRun:
        name = self._name(name)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 必须是非空 str")
        version = self._active.get(name)
        if version is None:
            raise ApiError(code="conflict",
                           message=f"{name.value} 无 active version")
        now = self._clock()
        new_id = "wr-" + secrets.token_hex(6)
        try:
            with self.store.uow():
                if self.store.get_workflow_run(new_id) is not None:
                    raise _Collision(new_id)  # 撞既有 fail-closed
                stored = self.store.put_workflow_run({
                    "id": new_id, "name": name.value,
                    "workflow_version": version, "version": 0,
                    "state": WorkflowRunState.PENDING.value,
                    "step": INITIAL_STEP, "attempt": 1,
                    "task_id": task_id, "created_at_ms": now,
                    "updated_at_ms": now})
        except _Collision as c:
            raise ApiError(code="conflict",
                           message=f"run id 撞既有 run: {c.args[0]}") from None
        return run_from_data(stored)

    def resume(self, run_id) -> WorkflowRun:
        if not isinstance(run_id, str) or not run_id:
            raise _invalid("run_id 必须是非空 str")
        data = self.store.get_workflow_run(run_id)
        if data is None:
            raise ApiError(code="not_found",
                           message=f"workflow run 不存在: {run_id}")
        return run_from_data(data)

    def retirement_safe(self, name, workflow_version) -> bool:
        name = self._name(name)
        if type(workflow_version) is not int or workflow_version < 1:
            raise _invalid("workflow_version 必须是正 int（bool 拒）")
        for row in self.store.workflow_runs_all():
            if (row["name"] == name.value
                    and row["workflow_version"] == workflow_version
                    and row["state"] not in _TERMINAL_VALUES):
                return False
        return True  # 无 run vacuous true


def run_from_data(data: dict) -> WorkflowRun:
    """store 快照 → WorkflowRun 模型（非法数据 ApiError 而非 KeyError）。"""
    try:
        return WorkflowRun(
            id=data["id"], name=WorkflowName(data["name"]),
            workflow_version=data["workflow_version"],
            version=data["version"], state=WorkflowRunState(data["state"]),
            step=data["step"], attempt=data["attempt"],
            task_id=data["task_id"], created_at_ms=data["created_at_ms"],
            updated_at_ms=data["updated_at_ms"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid(f"workflow run 数据非法: {exc}") from exc
