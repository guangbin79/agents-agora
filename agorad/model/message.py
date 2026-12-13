"""agorad.model.message — 纯消息/inbox cursor 域模型（Req: F333）。零 I/O，仅 stdlib＋agorad.api。"""
from dataclasses import dataclass, fields
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class Channel(Enum):
    TASK = "task"
    DIRECT = "direct"
    PEER = "peer"
    STAFF = "staff"
    SYSTEM = "system"


class MessageKind(Enum):
    NOTE = "note"
    QUESTION = "question"
    ANSWER = "answer"
    COORD = "coord"
    SYSTEM = "system"
    DONE = "done"
    VERIFY_REJECT = "verify_reject"
    TIMER = "timer"
    APPROVAL = "approval"
    CREDENTIAL = "credential"
    ESCALATE = "escalate"
    PROCESS = "process"
    RESULT = "result"
    CANCEL = "cancel"


@dataclass(frozen=True)
class Message:
    """v4 消息：id 不透明（application 生成 msg-<hex>），sequence 全局
    单调（store 派号，输入 0＝待分配）；标量类型严格——created_at_ms 须
    int 且 bool 拒，channel/kind 须枚举实例。"""

    id: str
    sequence: int
    channel: Channel
    kind: MessageKind
    task_id: str | None
    repo: str | None
    from_principal_id: str
    to_principal_id: str | None
    body: str
    tag: str | None
    created_at_ms: int
    wake: bool = False

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id:
            raise _invalid("id 必须是非空 str")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence,
                                                             int) \
                or self.sequence < 0:
            raise _invalid("sequence 必须是非负 int（0＝待分配，bool 拒）")
        if not isinstance(self.channel, Channel):
            raise _invalid(f"channel 必须是 Channel，得到 {self.channel!r}")
        if not isinstance(self.kind, MessageKind):
            raise _invalid(f"kind 必须是 MessageKind，得到 {self.kind!r}")
        for name in ("task_id", "repo", "to_principal_id", "tag"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise _invalid(f"{name} 必须是 str 或 None")
        if not isinstance(self.from_principal_id, str) \
                or not self.from_principal_id:
            raise _invalid("from_principal_id 必须是非空 str")
        if not isinstance(self.body, str):
            raise _invalid("body 必须是 str")
        if isinstance(self.created_at_ms, bool) \
                or not isinstance(self.created_at_ms, int):
            raise _invalid("created_at_ms 必须是 int 毫秒时间戳（bool 拒）")
        if not isinstance(self.wake, bool):
            raise _invalid("wake 必须是 bool")

    def to_data(self) -> dict:
        """→ canonical dict（sequence 原样——0＝待分配由 store 覆盖）。"""
        return {"id": self.id, "sequence": self.sequence,
                "channel": self.channel.value, "kind": self.kind.value,
                "task_id": self.task_id, "repo": self.repo,
                "from_principal_id": self.from_principal_id,
                "to_principal_id": self.to_principal_id, "body": self.body,
                "tag": self.tag, "created_at_ms": self.created_at_ms,
                "wake": self.wake}

    @classmethod
    def from_data(cls, data: dict) -> "Message":
        """canonical dict → Message（形状/枚举值非法即拒）。"""
        if not isinstance(data, dict) \
                or set(data) != {f.name for f in fields(cls)}:
            raise _invalid("message data 字段不符（必填缺席或未知键）")
        try:
            channel, kind = Channel(data["channel"]), MessageKind(data["kind"])
        except (TypeError, ValueError):  # TypeError=Py≤3.11 unhashable 面
            raise _invalid("channel/kind 枚举值非法") from None
        return cls(**{**data, "channel": channel, "kind": kind})


@dataclass(frozen=True)
class InboxCursor:
    """个人 inbox 消费进度：仅供模型/application 转换——GitStore 恒返
    dict，不得返回本类型（F333）。"""

    principal_id: str
    last_ack_sequence: int = 0
    cursor_version: int = 0

    def __post_init__(self):
        if not isinstance(self.principal_id, str) or not self.principal_id:
            raise _invalid("principal_id 必须是非空 str")
        for name in ("last_ack_sequence", "cursor_version"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 0:
                raise _invalid(f"{name} 必须是非负 int（bool 拒）")
