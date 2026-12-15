"""agorad.model.event — 纯 EventRecord 域模型（Req: F375，P3-9 Task9）。

零 I/O，依赖仅 stdlib＋agorad.api；不可变追加事件（无 state/version
——append-only，无迁移面）。sequence 0＝待 store 派号（v4_event 独立
高水位）；机器 kind 词表归服务层闸（模型开放业务 kind）。规则全录
docs/reqs/entries/F375.md。
"""
import copy
import re
from dataclasses import dataclass

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


EVENT_TYPE = "event"
EVENT_FIELDS = ("id", "type", "sequence", "task_id", "actor_principal_id",
                "kind", "body", "metadata", "created_at_ms")
EVENT_ID_RE = re.compile(r"ev-[0-9a-f]{12}\Z")
# report 机器 kind 白名单（模型只定义词表，闸在服务层）
MACHINE_KINDS = frozenset(("gate_deny", "auth_denied", "plugin_error"))


@dataclass(frozen=True)
class EventRecord:
    """append-only 事件：store v4-events 追加族持久化的纯数据形。"""

    id: str
    type: str
    sequence: int
    task_id: str | None
    actor_principal_id: str
    kind: str
    body: str
    metadata: dict
    created_at_ms: int

    def __post_init__(self):
        if self.type != EVENT_TYPE:
            raise _invalid(f"type 恒 '{EVENT_TYPE}'")
        if not isinstance(self.id, str) \
                or not EVENT_ID_RE.fullmatch(self.id):
            raise _invalid("id 须形如 ev-<12hex>")
        if type(self.sequence) is not int or self.sequence < 0:
            raise _invalid("sequence 须非负 int（0＝待 store 派号，bool 拒）")
        if not (self.task_id is None
                or (isinstance(self.task_id, str) and self.task_id)):
            raise _invalid("task_id 须非空 str 或 None")
        for name in ("actor_principal_id", "kind", "body"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise _invalid(f"{name} 须非空 str")
        if not isinstance(self.metadata, dict):
            raise _invalid("metadata 须 dict")
        for key in self.metadata:
            if not isinstance(key, str):
                raise _invalid("metadata 键须 str")
        # frozen 只冻结字段绑定，dict 按引用共享可事后致变：
        # 深拷贝快照固化构造时不变量（frozen 内赋值须 object.__setattr__）
        object.__setattr__(self, "metadata", copy.deepcopy(self.metadata))
        if type(self.created_at_ms) is not int:
            raise _invalid("created_at_ms 须 int 毫秒时间戳（bool 拒）")
