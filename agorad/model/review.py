"""agorad.model.review — 纯 review 域模型（Req: F345）。
零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分派号。
head/base 恒归一为完整 40 位小写 hex；findings 六键定形、severity
四级（blocker/high/medium/low）。cancelled/superseded 无出边；
task.cancel 工作流负责 cancelled，无公开 review.cancel。
"""
import re
from dataclasses import dataclass, field, replace
from enum import Enum

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class ReviewState(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"


_TRANSITIONS = {  # cancelled/superseded 终态无出边
    ReviewState.QUEUED: frozenset({ReviewState.RUNNING,
                                   ReviewState.CANCELLED,
                                   ReviewState.SUPERSEDED}),
    ReviewState.RUNNING: frozenset({ReviewState.PASSED, ReviewState.FAILED,
                                    ReviewState.ERROR, ReviewState.CANCELLED,
                                    ReviewState.SUPERSEDED}),
    ReviewState.PASSED: frozenset({ReviewState.SUPERSEDED}),
    ReviewState.FAILED: frozenset({ReviewState.SUPERSEDED}),
    ReviewState.ERROR: frozenset({ReviewState.SUPERSEDED}),
    ReviewState.CANCELLED: frozenset(),
    ReviewState.SUPERSEDED: frozenset(),
}

RE_SHA = re.compile(r"[0-9a-f]{40}\Z")
SEVERITIES = ("blocker", "high", "medium", "low")
FINDING_KEYS = ("severity", "code", "message", "path", "line", "rule_id")


def validate_findings(findings):
    """findings 形状闸：list[dict] 恰六键、severity 四级、line int
    （bool 拒）；返回浅拷贝列表，原输入零改写。"""
    if not isinstance(findings, list):
        raise _invalid("findings 须 list[dict]")
    out = []
    for f in findings:
        if not isinstance(f, dict) or set(f) != set(FINDING_KEYS):
            raise _invalid(f"finding 键不符（恰六键）: {f!r}")
        if f["severity"] not in SEVERITIES:
            raise _invalid(f"finding severity 非法: {f['severity']!r}")
        for k in ("code", "message", "path", "rule_id"):
            if not isinstance(f[k], str):
                raise _invalid(f"finding {k} 须 str")
        if isinstance(f["line"], bool) or not isinstance(f["line"], int):
            raise _invalid("finding line 须 int（bool 拒）")
        out.append(dict(f))
    return out


@dataclass(frozen=True)
class Review:
    """review 资源：store 全版本持久化的纯数据形（version 0＝待分配）。"""

    id: str
    task_id: str
    head_sha: str
    base_sha: str
    mode: str
    state: ReviewState
    version: int = 0
    findings: list = field(default_factory=list)
    reviewer: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    policy_version: int = 1
    created_at_ms: int = 0
    updated_at_ms: int = 0

    def __post_init__(self):
        for f in ("id", "task_id"):
            if not isinstance(getattr(self, f), str) or not getattr(self, f):
                raise _invalid(f"{f} 须非空 str")
        for f in ("head_sha", "base_sha"):  # 完整 40 位 hex，小写归一
            v = getattr(self, f)
            if not isinstance(v, str) or not re.fullmatch(
                    r"[0-9A-Fa-f]{40}", v):
                raise _invalid(f"{f} 须完整 40 位 hex")
            object.__setattr__(self, f, v.lower())
        if self.mode not in ("verify_only", "opencode", "command",
                             "attestation"):
            raise _invalid(f"mode 非法: {self.mode!r}")
        if not isinstance(self.state, ReviewState):
            raise _invalid(f"state 须 ReviewState，得到 {self.state!r}")
        if isinstance(self.version, bool) or not isinstance(self.version,
                                                            int) \
                or self.version < 0:
            raise _invalid("version 须非负 int（0＝待 store 分配）")
        if isinstance(self.policy_version, bool) \
                or not isinstance(self.policy_version, int) \
                or self.policy_version < 1:
            raise _invalid("policy_version 须正 int（bool 拒）")
        for f in ("created_at_ms", "updated_at_ms"):
            v = getattr(self, f)
            if isinstance(v, bool) or not isinstance(v, int):
                raise _invalid(f"{f} 须 int 毫秒时间戳")
        object.__setattr__(self, "findings", validate_findings(self.findings))
        for f in ("reviewer", "evidence"):
            if not isinstance(getattr(self, f), dict):
                raise _invalid(f"{f} 须 dict")


def transition_review(resource, to, now_ms):
    """合法迁移→version+1/state=to/updated_at_ms=now_ms 新实例；非法抛
    state_conflict，原 resource 不动。"""
    if isinstance(now_ms, bool) or not isinstance(now_ms, int):
        raise _invalid("now_ms 须 int 毫秒时间戳")
    if not isinstance(to, ReviewState):
        raise _invalid(f"to 须 ReviewState，得到 {to!r}")
    if to not in _TRANSITIONS[resource.state]:
        raise ApiError(
            code="state_conflict",
            message=f"非法状态迁移 {resource.state.value}→{to.value}",
            details={"version": resource.version,
                     "from": resource.state.value, "to": to.value})
    return replace(resource, version=resource.version + 1, state=to,
                   updated_at_ms=now_ms)
