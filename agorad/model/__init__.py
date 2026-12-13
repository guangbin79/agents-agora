"""agorad.model — v4 纯域模型包（Req: F314）。

纯规则与纯数据，零 I/O；公开名重导出于此，供后续 v4 端点消费。
"""
from agorad.model.identity import (
    Principal,
    Role,
    SessionBinding,
    can_execute_approval,
    can_reply_approval,
    escalation_target,
    validate_bind,
    worker_principal_for_task,
)
from agorad.model.task import (
    TaskCreateSpec, TaskResource, TaskState, can_update_field,
    transition_task, validate_after,
)
from agorad.model.message import (
    Channel, InboxCursor, Message, MessageKind,
)
from agorad.model.workflow import (
    WorkflowName, WorkflowRun, WorkflowRunState, transition_run,
)

__all__ = ["Principal", "Role", "SessionBinding",
           "can_execute_approval", "can_reply_approval",
           "escalation_target", "validate_bind",
           "worker_principal_for_task",
           "TaskCreateSpec", "TaskResource", "TaskState",
           "can_update_field", "transition_task", "validate_after",
           "Channel", "InboxCursor", "Message", "MessageKind",
           "WorkflowName", "WorkflowRun", "WorkflowRunState",
           "transition_run"]
