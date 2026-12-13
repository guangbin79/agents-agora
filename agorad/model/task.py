"""agorad.model.task — 纯 task 域模型（Req: F326）。零 I/O，依赖仅 stdlib＋agorad.api。"""
from dataclasses import dataclass, field, replace
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class TaskState(Enum):
    TODO = "todo"
    DISPATCHED = "dispatched"
    RUNNING = "running"
    DONE = "done"
    VERIFY_FAILED = "verify_failed"
    REOPENED = "reopened"
    BLOCKED = "blocked"
    MERGED = "merged"
    CLOSED = "closed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class TaskResource:
    """task 资源：乐观锁 version＋纯数据形；时间戳严格 int 毫秒。"""

    id: str
    version: int
    state: TaskState
    title: str
    goal: str
    owner_principal_id: str
    assignee_principal_id: str | None = None
    after: tuple[str, ...] = ()
    project_dir: str | None = None
    target_branch: str | None = None
    model: str | None = None
    group: str | None = None
    review_policy: dict = field(
        default_factory=lambda: {"mode": "verify_only", "policy_version": 1})
    verify: dict = field(default_factory=dict)
    delivery: dict = field(default_factory=dict)
    created_at_ms: int = 0
    updated_at_ms: int = 0
    harness: str | None = None
    req_id: str | None = None
    parent_task_id: str | None = None
    create_operation_id: str | None = None
    # Req: F330——门内取消排队面（"queued"）与取消原因；非取消路径恒 None
    cancel_state: str | None = None
    cancel_reason: str | None = None
    # Req: F355——完成结果（{kind: commit, sha}／{kind: out_of_band, …}）；
    # accept 后 done 期内不可变，仅新一轮 running→done accept 可替换
    completion_result: dict | None = None
    # Req: F357——受控等待依赖（仅 TaskService.wait 面写入，update 恒禁改）
    waiting_on: str | None = None

    def __post_init__(self):
        for name in ("created_at_ms", "updated_at_ms"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise _invalid(f"{name} 必须是 int 毫秒时间戳")


@dataclass(frozen=True)
class TaskCreateSpec:
    goal: str
    title: str = ""
    execution: dict = field(default_factory=dict)
    verify: dict = field(default_factory=dict)
    delivery: dict = field(default_factory=dict)
    group: str | None = None


_TRANSITIONS = {  # closed/cancelled 无出边
    TaskState.TODO: frozenset({TaskState.DISPATCHED, TaskState.CANCELLED}),
    TaskState.BLOCKED: frozenset({TaskState.DISPATCHED, TaskState.CANCELLED}),
    TaskState.DISPATCHED: frozenset({TaskState.RUNNING, TaskState.BLOCKED, TaskState.CANCELLED}),  # blocked 边 Req: F341
    TaskState.RUNNING: frozenset({TaskState.DONE, TaskState.CANCELLED}),
    TaskState.VERIFY_FAILED: frozenset({TaskState.RUNNING, TaskState.BLOCKED, TaskState.CANCELLED}),
    TaskState.REOPENED: frozenset({TaskState.RUNNING, TaskState.BLOCKED, TaskState.CANCELLED}),
    TaskState.DONE: frozenset({TaskState.VERIFY_FAILED, TaskState.REOPENED,
                               TaskState.BLOCKED, TaskState.MERGED, TaskState.CANCELLED}),
    TaskState.MERGED: frozenset({TaskState.CLOSED}),
    TaskState.CLOSED: frozenset(), TaskState.CANCELLED: frozenset(),
}


def transition_task(resource, to, now_ms):
    """合法迁移→version+1/state=to/updated_at_ms=now_ms 的新 TaskResource；非法抛 state_conflict，原 resource 不动。"""
    if isinstance(now_ms, bool) or not isinstance(now_ms, int):
        raise _invalid("now_ms 必须是 int 毫秒时间戳")
    if not isinstance(to, TaskState):
        raise _invalid(f"to 必须是 TaskState，得到 {to!r}")
    if to not in _TRANSITIONS[resource.state]:
        raise ApiError(
            code="state_conflict",
            message=f"非法状态迁移 {resource.state.value}→{to.value}",
            details={"version": resource.version, "from": resource.state.value,
                     "to": to.value})
    return replace(resource, version=resource.version + 1, state=to,
                   updated_at_ms=now_ms)


def validate_after(task_id, after, existing_tasks):
    """after 前驱校验：None/空放行；至多 1 前驱；缺失抛 not_found；自身或沿链成环抛 state_conflict（显式栈＋visited，禁递归）；返回归一化 tuple。"""
    if after is None:
        after = ()
    elif isinstance(after, str):
        raise _invalid("after 不能是单个 id 字符串")
    else:
        try:
            after = tuple(after)
        except TypeError:
            raise _invalid("after 必须是前驱 id 序列") from None
    if len(after) > 1:
        raise _invalid("after 最多 1 个前驱")
    stack = [(pid, 0) for pid in reversed(after)]  # 0＝入栈检查，1＝出栈收尾
    on_path, done = set(), set()
    while stack:
        pid, phase = stack.pop()
        if phase:  # 出栈：离开当前路径
            on_path.discard(pid)
            done.add(pid)
            continue
        if pid == task_id or pid in on_path:  # 自身直指或沿链回环
            raise ApiError(code="state_conflict", message=f"after 链成环: {pid}",
                           details={"task_id": task_id})
        if pid in done:  # 菱形汇合非环
            continue
        if pid not in existing_tasks:
            raise ApiError(code="not_found", message=f"前驱不存在: {pid}",
                           details={"task_id": task_id, "predecessor": pid})
        on_path.add(pid)
        stack.append((pid, 1))
        nxt = existing_tasks[pid].after or ()
        stack.extend((p, 0) for p in reversed(nxt))
    return after


_IMMUTABLE_FIELDS = frozenset({"id", "owner_principal_id", "created_at_ms", "waiting_on"})
_TODO_FIELDS = frozenset({"title", "group", "goal", "execution", "verify", "delivery"})
_RUN_FIELDS = frozenset({"verify.cmd", "verify.timeout_ms", "review_cmd"})
_TERMINAL_STATES = frozenset({TaskState.MERGED, TaskState.CLOSED, TaskState.CANCELLED})


def can_update_field(name, state, in_gate=False):
    """todo 允许规划字段与 after；verify.*/review_cmd 非冻结（非终态）且非 in_gate 可改；恒不可变字段与终态全拒；未列名一律拒。"""
    if not isinstance(state, TaskState):
        raise _invalid(f"state 必须是 TaskState，得到 {state!r}")
    if state in _TERMINAL_STATES:
        return False
    if name in _IMMUTABLE_FIELDS or in_gate:
        return False
    if name == "after" or name in _TODO_FIELDS:
        return state is TaskState.TODO
    return name in _RUN_FIELDS
