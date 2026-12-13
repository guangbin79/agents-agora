"""agorad.model.workflow — 纯 workflow run 域模型（Req: F339）。
零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分配。"""
from dataclasses import dataclass, replace
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class WorkflowName(Enum):
    DISPATCH = "dispatch"
    RESPONSE = "response"
    COMPLETION = "completion"
    RECOVERY = "recovery"
    APPROVAL = "approval"
    TIMER = "timer"


class WorkflowRunState(Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TRANSITIONS = {  # succeeded/failed/cancelled 终态无出边
    WorkflowRunState.PENDING: frozenset({WorkflowRunState.RUNNING}),
    WorkflowRunState.RUNNING: frozenset({WorkflowRunState.WAITING,
                                         WorkflowRunState.SUCCEEDED,
                                         WorkflowRunState.FAILED,
                                         WorkflowRunState.CANCELLED}),
    WorkflowRunState.WAITING: frozenset({WorkflowRunState.RUNNING,
                                         WorkflowRunState.SUCCEEDED,
                                         WorkflowRunState.FAILED,
                                         WorkflowRunState.CANCELLED}),
    WorkflowRunState.SUCCEEDED: frozenset(),
    WorkflowRunState.FAILED: frozenset(),
    WorkflowRunState.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class WorkflowRun:
    """workflow run 资源：store 全版本持久化的纯数据形。"""

    id: str
    name: WorkflowName
    workflow_version: int
    version: int
    state: WorkflowRunState
    step: str
    attempt: int
    task_id: str
    created_at_ms: int
    updated_at_ms: int

    def __post_init__(self):
        if not isinstance(self.name, WorkflowName):  # Req: F340 补校验
            raise _invalid("name 必须是 WorkflowName 枚举")
        if not isinstance(self.state, WorkflowRunState):
            raise _invalid("state 必须是 WorkflowRunState 枚举")
        for field in ("id", "step", "task_id"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value:
                raise _invalid(f"{field} 必须是非空 str")
        if type(self.workflow_version) is not int \
                or self.workflow_version < 1:
            raise _invalid("workflow_version 必须是正 int（bool 拒）")
        if type(self.version) is not int or self.version < 0:
            raise _invalid("version 必须是非负 int（0＝待 store 分配）")
        if type(self.attempt) is not int or self.attempt < 1:
            raise _invalid("attempt 必须是正 int（bool/0 拒）")
        for name in ("created_at_ms", "updated_at_ms"):
            value = getattr(self, name)
            if type(value) is not int:
                raise _invalid(f"{name} 必须是 int 毫秒时间戳")


def transition_run(resource, to, now_ms):
    """合法迁移→version+1/state=to/updated_at_ms=now_ms 新实例；非法抛
    state_conflict，原 resource 不动。"""
    if type(now_ms) is not int:
        raise _invalid("now_ms 必须是 int 毫秒时间戳")
    if not isinstance(to, WorkflowRunState):
        raise _invalid(f"to 必须是 WorkflowRunState，得到 {to!r}")
    if to not in _TRANSITIONS[resource.state]:
        raise ApiError(
            code="state_conflict",
            message=f"非法状态迁移 {resource.state.value}→{to.value}",
            details={"version": resource.version, "from": resource.state.value,
                     "to": to.value})
    return replace(resource, version=resource.version + 1, state=to,
                   updated_at_ms=now_ms)
