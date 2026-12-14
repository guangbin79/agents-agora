"""agorad.model.timer — 纯 timer 域模型（Req: F361，P2C-1 Task1）。
零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分配。firing 边
本单只定义不执行（firing workflow 与 auto-cancel 归 Task2）；fired_at_ms
本单服务恒 None（仅 fired 迁移落点）。"""
import re
from dataclasses import dataclass, replace
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class TimerState(Enum):
    PENDING = "pending"
    FIRING = "firing"
    FIRED = "fired"
    CANCELLED = "cancelled"


TARGET_ROLES = ("worker", "dispatcher")  # 只存角色不解析 principal
_RE_ID = re.compile(r"tm-[0-9a-f]+\Z")

_TRANSITIONS = {  # fired/cancelled 终态无出边；firing→pending 回退边
    TimerState.PENDING: frozenset({TimerState.FIRING,
                                   TimerState.CANCELLED}),
    TimerState.FIRING: frozenset({TimerState.PENDING, TimerState.FIRED}),
    TimerState.FIRED: frozenset(),
    TimerState.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class Timer:
    """timer 资源：store 全版本持久化的纯数据形（version 0＝待分配）。"""

    id: str
    task_id: str
    target_role: str
    due_at_ms: int
    state: TimerState
    version: int
    create_operation_id: str
    created_by_principal_id: str
    body: str
    created_at_ms: int
    updated_at_ms: int
    fired_at_ms: int | None = None
    cancelled_at_ms: int | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not _RE_ID.fullmatch(self.id):
            raise _invalid(f"id 须 tm-<hex>: {self.id!r}")
        for f in ("task_id", "create_operation_id",
                  "created_by_principal_id"):
            v = getattr(self, f)
            if not isinstance(v, str) or not v:
                raise _invalid(f"{f} 须非空 str")
        if self.target_role not in TARGET_ROLES:
            raise _invalid(f"target_role 须 worker|dispatcher: "
                           f"{self.target_role!r}")
        if not isinstance(self.state, TimerState):
            raise _invalid(f"state 须 TimerState，得到 {self.state!r}")
        for f in ("due_at_ms", "version", "created_at_ms", "updated_at_ms"):
            if type(getattr(self, f)) is not int:
                raise _invalid(f"{f} 须 int 毫秒时间戳（bool 拒）")
        if self.version < 0:
            raise _invalid("version 须非负 int（0＝待 store 分配）")
        if not isinstance(self.body, str) or not 1 <= len(self.body) <= 2000 \
                or not self.body.isprintable():
            raise _invalid("body 须 1..2000 可打印非空 str")
        for f in ("fired_at_ms", "cancelled_at_ms"):
            v = getattr(self, f)
            if v is not None and type(v) is not int:
                raise _invalid(f"{f} 须 int 毫秒时间戳或 None")


def transition_timer(resource, to, now_ms):
    """合法迁移→version+1/state=to/updated_at_ms=now_ms 新实例；
    fired/cancelled 迁移同时落 fired_at_ms/cancelled_at_ms 时点；非法抛
    state_conflict，原 resource 不动。"""
    if type(now_ms) is not int:
        raise _invalid("now_ms 须 int 毫秒时间戳（bool 拒）")
    if not isinstance(to, TimerState):
        raise _invalid(f"to 须 TimerState，得到 {to!r}")
    if to not in _TRANSITIONS[resource.state]:
        raise ApiError(
            code="state_conflict",
            message=f"非法状态迁移 {resource.state.value}→{to.value}",
            details={"version": resource.version,
                     "from": resource.state.value, "to": to.value})
    kw = {"version": resource.version + 1, "state": to,
          "updated_at_ms": now_ms}
    if to is TimerState.FIRED:
        kw["fired_at_ms"] = now_ms
    elif to is TimerState.CANCELLED:
        kw["cancelled_at_ms"] = now_ms
    return replace(resource, **kw)
