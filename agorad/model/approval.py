"""agorad.model.approval — 纯 approval 域模型（Req: F363，P2C-3 Task3）。
零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分派号。迁移矩
阵全边只定义，Task3 服务只写 pending→resolving→approved/rejected、
pending→cancelled、approved→executed（siblings 回退/expiry/orphan 归
Task4）。无 pending→approved/executed 直达、无 auto-approve；
resolved_at_ms 仅终态落时点（终态必有非终态必无）；attempted_decision
存 approved/rejected 终态词汇。"""
import re
from dataclasses import dataclass, replace
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class ApprovalState(Enum):
    PENDING = "pending"
    RESOLVING = "resolving"
    APPROVED = "approved"
    REJECTED = "rejected"
    REJECTED_SIBLING = "rejected_sibling"
    EXPIRED = "expired"
    EXPIRED_SIBLING = "expired_sibling"
    ORPHANED = "orphaned"
    CANCELLED = "cancelled"
    EXECUTED = "executed"


_RE_ID = re.compile(r"ap-[0-9a-f]+\Z")  # ap-<token_hex(8)>＝16 hex

_TRANSITIONS = {  # 七终态（rejected 及以下）无出边；Task4 边只定义
    ApprovalState.PENDING: frozenset({
        ApprovalState.RESOLVING, ApprovalState.CANCELLED,
        ApprovalState.EXPIRED, ApprovalState.ORPHANED,
        ApprovalState.REJECTED_SIBLING, ApprovalState.EXPIRED_SIBLING}),
    ApprovalState.RESOLVING: frozenset({
        ApprovalState.PENDING, ApprovalState.APPROVED,
        ApprovalState.REJECTED, ApprovalState.EXPIRED,
        ApprovalState.ORPHANED}),
    ApprovalState.APPROVED: frozenset({ApprovalState.EXECUTED}),
    ApprovalState.REJECTED: frozenset(),
    ApprovalState.REJECTED_SIBLING: frozenset(),
    ApprovalState.EXPIRED: frozenset(),
    ApprovalState.EXPIRED_SIBLING: frozenset(),
    ApprovalState.ORPHANED: frozenset(),
    ApprovalState.CANCELLED: frozenset(),
    ApprovalState.EXECUTED: frozenset(),
}

_TERMINAL_STATES = frozenset(
    set(ApprovalState) - {ApprovalState.PENDING, ApprovalState.RESOLVING})
_DECISIONS = ("approved", "rejected")  # attempted_decision 词汇


@dataclass(frozen=True)
class Approval:
    """approval 资源：store 全版本持久化的纯数据形（version 0＝待分配）。
    requester 存 principal 非 session；attempted_decision 仅在
    resolving/settle 迁移由显式参数推进；resolved_at_ms 仅终态落时点。"""

    id: str
    task_id: str
    requester_principal_id: str
    question: str
    state: ApprovalState
    deadline_at_ms: int
    spec: dict | None
    attempted_decision: str | None
    resolved_at_ms: int | None
    metadata: dict
    version: int
    create_operation_id: str
    created_at_ms: int
    updated_at_ms: int

    def __post_init__(self):
        if not isinstance(self.id, str) or not _RE_ID.fullmatch(self.id):
            raise _invalid(f"id 须 ap-<hex>: {self.id!r}")
        for f in ("task_id", "requester_principal_id",
                  "create_operation_id"):
            v = getattr(self, f)
            if not isinstance(v, str) or not v:
                raise _invalid(f"{f} 须非空 str")
        if not isinstance(self.question, str) \
                or not 1 <= len(self.question) <= 256 \
                or not self.question.isprintable():
            raise _invalid("question 须 1..256 可打印非空 str")
        if not isinstance(self.state, ApprovalState):
            raise _invalid(f"state 须 ApprovalState，得到 {self.state!r}")
        for f in ("deadline_at_ms", "version", "created_at_ms",
                  "updated_at_ms"):
            if type(getattr(self, f)) is not int:
                raise _invalid(f"{f} 须 int 毫秒时间戳（bool 拒）")
        if self.version < 0:
            raise _invalid("version 须非负 int（0＝待 store 分配）")
        if self.spec is not None:
            if not isinstance(self.spec, dict) \
                    or set(self.spec) != {"tool", "input"}:
                raise _invalid("spec 须 None 或严格 {tool, input}")
            if not isinstance(self.spec["tool"], str) \
                    or not self.spec["tool"]:
                raise _invalid("spec.tool 须非空 str")
            if not isinstance(self.spec["input"], dict):
                raise _invalid("spec.input 须 dict")
        if self.attempted_decision is not None \
                and self.attempted_decision not in _DECISIONS:
            raise _invalid("attempted_decision 须 approved|rejected|None")
        if self.resolved_at_ms is not None \
                and type(self.resolved_at_ms) is not int:
            raise _invalid("resolved_at_ms 须 int 毫秒时间戳或 None")
        if (self.state in _TERMINAL_STATES) \
                != (self.resolved_at_ms is not None):
            raise _invalid("resolved_at_ms 仅终态落时点"
                           "（终态必有、非终态必无）")
        if not isinstance(self.metadata, dict):
            raise _invalid("metadata 须 dict")


def transition_approval(resource, to, now_ms, *, attempted_decision=None):
    """合法迁移→version+1/state=to/updated_at_ms=now_ms 新实例；终态迁移
    一律落 resolved_at_ms=now_ms；attempted 缺省 None＝保持原值（Task4
    resolving→pending 回退届时显式清空）；非法抛 state_conflict。"""
    if type(now_ms) is not int:
        raise _invalid("now_ms 须 int 毫秒时间戳（bool 拒）")
    if not isinstance(to, ApprovalState):
        raise _invalid(f"to 须 ApprovalState，得到 {to!r}")
    if attempted_decision is not None \
            and attempted_decision not in _DECISIONS:
        raise _invalid("attempted_decision 须 approved|rejected|None")
    if to not in _TRANSITIONS[resource.state]:
        raise ApiError(
            code="state_conflict",
            message=f"非法状态迁移 {resource.state.value}→{to.value}",
            details={"version": resource.version,
                     "from": resource.state.value, "to": to.value})
    kw = {"version": resource.version + 1, "state": to,
          "updated_at_ms": now_ms}
    if attempted_decision is not None:
        kw["attempted_decision"] = attempted_decision
    if to in _TERMINAL_STATES:
        kw["resolved_at_ms"] = now_ms
    return replace(resource, **kw)
