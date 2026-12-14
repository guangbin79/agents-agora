"""agorad.model.plan — 纯 Plan/PlanApplication 域模型（Req: F366）。
零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分配。application
不可变且无 state/version（对象头 version 恒 1 由 store 侧负责）；状态
推进与校验服务（PlanService）归后续任务，本模块只定义词汇表与不变式。
"""
import re
from dataclasses import dataclass
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class PlanState(Enum):
    DRAFT = "draft"
    PARTIALLY_APPLIED = "partially_applied"
    APPLIED = "applied"
    ARCHIVED = "archived"


def derive_plan_state(task_labels, mapped_keys) -> PlanState:
    """读态派生纯 helper（Req: F367）：按已映射 task label 并集对照
    content task label 集合——0 映射 draft、非空真子集 partially_applied、
    全覆盖 applied；archived 短路归服务面（存储态仅 draft/archived）。"""
    if not mapped_keys:
        return PlanState.DRAFT
    if mapped_keys >= set(task_labels):
        return PlanState.APPLIED
    return PlanState.PARTIALLY_APPLIED


_RE_PLAN_ID = re.compile(r"pl-[0-9a-f]{16}\Z")
_RE_APP_ID = re.compile(r"pa-[0-9a-f]{16}\Z")
_RE_HASH = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Plan:
    """plan 资源：store 全版本持久化的纯数据形（业务 version 与对象
    版本一致——create/update/archive 各恰一 put、apply 零 put）。"""

    id: str
    type: str
    version: int
    state: PlanState
    content: dict
    created_by_principal_id: str
    created_at_ms: int
    updated_at_ms: int
    archived_at_ms: int | None

    def __post_init__(self):
        if self.type != "plan":
            raise _invalid("type 恒 'plan'")
        if not isinstance(self.id, str) or not _RE_PLAN_ID.fullmatch(self.id):
            raise _invalid("id 须形如 pl-<16hex>")
        if not isinstance(self.state, PlanState):
            raise _invalid("state 必须是 PlanState 枚举")
        if type(self.version) is not int or self.version < 0:
            raise _invalid("version 必须是非负 int（bool 拒）")
        if not isinstance(self.content, dict):
            raise _invalid("content 必须是 dict")
        if (not isinstance(self.created_by_principal_id, str)
                or not self.created_by_principal_id):
            raise _invalid("created_by_principal_id 必须是非空 str")
        for name in ("created_at_ms", "updated_at_ms"):
            if type(getattr(self, name)) is not int:
                raise _invalid(f"{name} 必须是 int 毫秒时间戳（bool 拒）")
        if not (self.archived_at_ms is None
                or type(self.archived_at_ms) is int):
            raise _invalid("archived_at_ms 必须 int|None（bool 拒）")


@dataclass(frozen=True)
class PlanApplication:
    """plan 应用不可变快照：无 state/version 字段（一次成形不演进），
    scope 恒严格升序去重、task_map 键 ⊆ scope。"""

    id: str
    type: str
    plan_id: str
    plan_version: int
    scope: list
    content_hash: str
    task_map: dict
    created_by_principal_id: str
    operation_id: str
    created_at_ms: int

    def __post_init__(self):
        if self.type != "plan_application":
            raise _invalid("type 恒 'plan_application'")
        if not isinstance(self.id, str) or not _RE_APP_ID.fullmatch(self.id):
            raise _invalid("id 须形如 pa-<16hex>")
        if not isinstance(self.plan_id, str) or not self.plan_id:
            raise _invalid("plan_id 必须是非空 str")
        if type(self.plan_version) is not int or self.plan_version < 1:
            raise _invalid("plan_version 必须是正 int（bool 拒）")
        if (not isinstance(self.scope, list)
                or not all(isinstance(x, str) for x in self.scope)):
            raise _invalid("scope 必须是 list[str]")
        if any(self.scope[i] >= self.scope[i + 1]
               for i in range(len(self.scope) - 1)):
            raise _invalid("scope 必须严格升序去重")
        if (not isinstance(self.content_hash, str)
                or not _RE_HASH.fullmatch(self.content_hash)):
            raise _invalid("content_hash 必须是小写 64 位 hex")
        if not isinstance(self.task_map, dict):
            raise _invalid("task_map 必须是 dict")
        for k, v in self.task_map.items():
            if not isinstance(k, str) or not k:
                raise _invalid("task_map 键必须是非空 str")
            if k not in self.scope:
                raise _invalid("task_map 键必须 ⊆ scope")
            if not isinstance(v, str) or not v:
                raise _invalid("task_map 值必须是非空 str")
        if (not isinstance(self.created_by_principal_id, str)
                or not self.created_by_principal_id):
            raise _invalid("created_by_principal_id 必须是非空 str")
        if not isinstance(self.operation_id, str) or not self.operation_id:
            raise _invalid("operation_id 必须是非空 str")
        if type(self.created_at_ms) is not int:
            raise _invalid("created_at_ms 必须是 int 毫秒时间戳（bool 拒）")
