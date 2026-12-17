"""agorad.transport.http_v4 — API v4 薄传输（Req: F323/F332/F382）。

表驱动 ActionSpec 注册（agorad.api.catalog）＋统一信封（agorad.api.envelope）
＋ERROR_HTTP 状态映射；鉴权＝Authorization: Bearer token＋X-Agora-Session-Id。
IdentityHttpV4＝身份面；TaskHttpV4（Req: F332）＝身份面＋task 8 动作＋
task.dispatch 叠加表（Req: F382，entry=workflow 不入 _TASK_SPECS，权威
闸＝DispatchWorkflow.start 服务层）；MessageHttpV4（Req: F336）＝叠加
message 5 动作；WorkflowHttpV4（Req: F343）＝TaskHttpV4 子类叠加
workflow 2 只读动作；P2BHttpV4（Req: F359）＝MessageHttpV4 子类叠加
review 4＋task 完成/交付 6＋workflow 2（终态目录恰 36 动作），可选注入
response 于 message.create 落账后触发 ResponseWorkflow（UoW 外、稳定
op 去重）；P2CHttpV4（Req: F365）＝P2BHttpV4 子类叠加 timer 4＋approval 7
（终态目录恰 47 动作）——owner/requester 判断归服务层，transport 恒
透传 authenticate actor，approval.check 强制传 actor（foreign 与缺席
同形 not_found）；PlanHttpV4（Req: F370）＝P2CHttpV4 子类叠加 plan 6
（终态目录恰 53 动作）——PlanService 全 dict 返回 plain passthrough，
task.list 仅扩 state/owner/sort/page_token/updated_since/limit 六参；
P3OpsHttpV4（Req: F378）＝PlanHttpV4 子类叠加 wiki 4＋repo 3＋artifact
2＋event 2＋ledger 4＋system.set_enforce 16（终态目录恰 69 动作）——
status_provider 缺省＝SystemService.status，repo.get/list 服务无
actor/role 参数（内部读），ledger 写面 expected_head 透传。
仅测试装配面（make_test_server）：不接生产入口、零第三方依赖。
"""
import dataclasses
import http.server
import json
import threading
import weakref

from agorad.api import (API_VERSION, ActionSpec, ApiCatalog, ApiError,
                        failure, parse_request, success)
from agorad.access.credential_files_v4 import SecretFileError
from agorad.access.effect_runner import (RecoverableEffectError,
                                         UnrecoverableEffectError)
from agorad.model import Channel, MessageKind, TaskCreateSpec, TaskState
from agorad.model.approval import ApprovalState
from agorad.model.review import ReviewState
from agorad.model.timer import TimerState

_S = {"type": "string"}
_SN = {"type": ["string", "null"]}
_I = {"type": "integer"}
_ANY = ("root", "dispatcher", "worker")
_O = {"type": "object"}  # 松检：对象/数组/bool 业务层严守（task 面）
_B = {"type": "boolean"}
_ARR = {"type": "array"}
# Req: F423 枚举 property：新建字典，共享常量 _S 零改动；值同源 model
# 枚举，view/mode 两字面量副本以 application 层为源（test_f423 守卫漂移）
_S_CHANNEL = {"type": "string", "enum": [c.value for c in Channel]}
_S_KIND = {"type": "string", "enum": [k.value for k in MessageKind]}
_S_VIEW = {"type": "string",
           "enum": ["summary", "detail", "board", "diagnostic", "marks"]}
_S_TASK_STATE = {"type": "string", "enum": [s.value for s in TaskState]}
_S_APPROVAL_STATE = {"type": "string",
                     "enum": [s.value for s in ApprovalState]}
_S_TIMER_STATE = {"type": "string", "enum": [s.value for s in TimerState]}
_S_REVIEW_MODE = {"type": "string",
                  "enum": ["verify_only", "opencode", "command",
                           "attestation"]}
_S_REVIEW_STATE = {"type": "string", "enum": [s.value for s in ReviewState]}


def _schema(*required, **props):
    return {"type": "object", "properties": props, "required": list(required)}


_SCHEMA_ISSUE = _schema("role", role=_S, principal_id=_SN, session_id=_SN)
_SCHEMA_GET_CRED = _schema("principal_id", "session_id",
                           principal_id=_S, session_id=_SN)
_SCHEMA_LIST = _schema(principal_id=_SN)
_SCHEMA_BIND = _schema("principal_id", "session_id",
                       "expected_binding_version", "pointer_file",
                       principal_id=_S, session_id=_S,
                       expected_binding_version=_I, pointer_file=_S)
_SCHEMA_GET_BIND = _schema("principal_id", principal_id=_S)
_SCHEMA_REVOKE = _schema("principal_id", principal_id=_S, session_id=_SN)
_SCHEMA_EMPTY = _schema()

# ---- task 面 schema（Req: F332）----
_TASK_ANY = _ANY
_SCHEMA_TASK_CREATE = _schema("goal", goal=_S, title=_S, group=_S,
                              execution=_O, verify=_O, delivery=_O)
_SCHEMA_TASK_GET = _schema("task_id", task_id=_S)
# Req: F369 六过滤参数（F370 传输面补齐）：state/owner/sort/page_token
# ＝str（page_token opaque "<sort_key>:<id>" 串，不复制 message int）、
# updated_since/limit＝int，全可选；handler 传参，响应＝service
# {items,next_page_token,summary?} 直返无双层。
_SCHEMA_TASK_LIST = _schema(view=_S_VIEW, fields=_ARR, repo=_S,
                            state=_S_TASK_STATE, owner=_S, sort=_S,
                            page_token=_S, updated_since=_I, limit=_I)
_SCHEMA_TASK_UPDATE = _schema("task_id", "patch", "expected_version",
                              task_id=_S, patch=_O, expected_version=_I)
_SCHEMA_TASK_START = _schema("task_id", "expected_version",
                             task_id=_S, expected_version=_I)
_SCHEMA_TASK_CANCEL = _schema("task_id", "expected_version",
                              task_id=_S, expected_version=_I, force=_B,
                              cancel_reason=_S)
_SCHEMA_TASK_HISTORY = _schema("task_id", task_id=_S, cursor=_I, limit=_I)
_SCHEMA_TASK_DIFF = _schema("task_id", "from_version", "to_version",
                            task_id=_S, from_version=_I, to_version=_I)

# (resource, action, mutation, telemetry, roles, scope, schema, handler)——
# catalog 与 handler 同源注册，「路由均在 catalog」由构造即成立。
_SPECS = (
    ("credential", "issue", True, False, ("root",), "global",
     _SCHEMA_ISSUE, "_h_credential_issue"),
    ("credential", "get", False, False, _ANY, "own",
     _SCHEMA_GET_CRED, "_h_credential_get"),
    ("credential", "list", False, False, _ANY, "own",
     _SCHEMA_LIST, "_h_credential_list"),
    ("credential", "rotate_root", True, False, ("root",), "global",
     _SCHEMA_EMPTY, "_h_credential_rotate_root"),
    ("session", "bind", True, False, _ANY, "own",
     _SCHEMA_BIND, "_h_session_bind"),
    ("session", "get", False, False, _ANY, "own",
     _SCHEMA_GET_BIND, "_h_session_get"),
    ("session", "list", False, False, _ANY, "own",
     _SCHEMA_LIST, "_h_session_list"),
    ("session", "revoke", True, False, _ANY, "own",
     _SCHEMA_REVOKE, "_h_session_revoke"),
    ("session", "heartbeat", False, True, _ANY, "own",
     _SCHEMA_EMPTY, "_h_session_heartbeat"),
    ("system", "status", False, False, _ANY, "global",
     _SCHEMA_EMPTY, "_h_system_status"),
)
_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _SPECS)

# task 8 动作（Req: F332）：roles＝owner/可见性语义面（start 恰 worker）；
# dispatch 另经 _DISPATCH_SPECS 叠加表（Req: F382）。
_TASK_SPECS = (
    ("task", "cancel", True, False, _TASK_ANY, "own",
     _SCHEMA_TASK_CANCEL, "_h_task_cancel"),
    ("task", "create", True, False, _TASK_ANY, "own",
     _SCHEMA_TASK_CREATE, "_h_task_create"),
    ("task", "diff", False, False, _TASK_ANY, "own",
     _SCHEMA_TASK_DIFF, "_h_task_diff"),
    ("task", "get", False, False, _TASK_ANY, "own",
     _SCHEMA_TASK_GET, "_h_task_get"),
    ("task", "history", False, False, _TASK_ANY, "own",
     _SCHEMA_TASK_HISTORY, "_h_task_history"),
    ("task", "list", False, False, _TASK_ANY, "own",
     _SCHEMA_TASK_LIST, "_h_task_list"),
    ("task", "start", True, False, ("worker",), "own",
     _SCHEMA_TASK_START, "_h_task_start"),
    ("task", "update", True, False, _TASK_ANY, "own",
     _SCHEMA_TASK_UPDATE, "_h_task_update"),
)
_TASK_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _TASK_SPECS)

# task.dispatch（Req: F382）：基类 TaskHttpV4 专用叠加表——禁入
# _TASK_SPECS（其 builder 恒 entry=r）；entry="workflow"（派发驱动
# DispatchWorkflow）；expected_version/operation_id 必填（后者随
# mutation 信封/MCP schema 自动补）。roles=_TASK_ANY 仅为投影：权威闸
# ＝DispatchWorkflow.start 服务层（root 或 task owner principal，
# dispatch.py 服务闸），transport 不复制 owner 判断。各子集面共享本表
# 注册——v4-task.md 单源渲染同一份，不另造 board 路由。
_SCHEMA_TASK_DISPATCH = _schema("task_id", "expected_version",
                                task_id=_S, expected_version=_I)
_DISPATCH_SPECS = (
    ("task", "dispatch", "workflow", True, False, _TASK_ANY, "own",
     _SCHEMA_TASK_DISPATCH, "_h_task_dispatch"),
)
_DISPATCH_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=e, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, e, m, t, roles, s, sch, h in _DISPATCH_SPECS)

# message 5 动作（Req: F336）：ACL 语义归 MailboxService（F334：task 链
# 边/direct root+dispatcher/peer worker/staff root+dispatcher）；retention
# 维护不入 HTTP/MCP 面。
_SCHEMA_MESSAGE_CREATE = _schema("channel", "kind", "body",
                                 channel=_S_CHANNEL, kind=_S_KIND, body=_S,
                                 tag=_S, task_id=_S, to_principal_id=_S,
                                 repo=_S)
_SCHEMA_MESSAGE_GET = _schema("message_id", message_id=_S)
# F402：latest＝尾窗读（true 与 page_token 互斥，业务层严检）
_SCHEMA_MESSAGE_LIST = _schema(channel=_S_CHANNEL, kind=_S_KIND, tag=_S,
                               task_id=_S, repo=_S,
                               from_principal_id=_S, to_principal_id=_S,
                               page_token=_I, limit=_I, latest=_B)
_SCHEMA_MESSAGE_PULL = _schema(limit=_I)
_SCHEMA_MESSAGE_ACK = _schema("through_sequence", "expected_cursor_version",
                              through_sequence=_I,
                              expected_cursor_version=_I)
_MESSAGE_SPECS = (
    ("message", "ack", True, False, _ANY, "own",
     _SCHEMA_MESSAGE_ACK, "_h_message_ack"),
    ("message", "create", True, False, _ANY, "own",
     _SCHEMA_MESSAGE_CREATE, "_h_message_create"),
    ("message", "get", False, False, _ANY, "own",
     _SCHEMA_MESSAGE_GET, "_h_message_get"),
    ("message", "list", False, False, _ANY, "own",
     _SCHEMA_MESSAGE_LIST, "_h_message_list"),
    ("message", "pull", False, False, _ANY, "own",
     _SCHEMA_MESSAGE_PULL, "_h_message_pull"),
)
_MESSAGE_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _MESSAGE_SPECS)

# workflow 2 动作（Req: F343）：只读可观测面（get 缺席/foreign result=
# null 不漏存在性；scope/可见性归 WorkflowService——run 可见性＝task）。
_SCHEMA_WORKFLOW_GET = _schema("run_id", run_id=_S)
_SCHEMA_WORKFLOW_LIST = _schema(name=_S, state=_S, page_token=_S, limit=_I)
_WORKFLOW_SPECS = (
    ("workflow", "get", False, False, _ANY, "own",
     _SCHEMA_WORKFLOW_GET, "_h_workflow_get"),
    ("workflow", "list", False, False, _ANY, "own",
     _SCHEMA_WORKFLOW_LIST, "_h_workflow_list"),
)
_WORKFLOW_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _WORKFLOW_SPECS)

# P2B 出口面 12 动作（Req: F359）：roles＝真实服务闸投影（owner 判断归
# 服务层，transport 不复制）——review.run/attest 与 deliver/reverify/
# wait/nudge/escalate＝root/任务 owner dispatcher；complete＝root/
# assignee worker；review/workflow get/list＝三角色 scope。
_ROOT_OWNER = ("root", "dispatcher")
_ROOT_WORKER = ("root", "worker")
_SCHEMA_REVIEW_RUN = _schema("task_id", "head_sha", "base_sha",
                             "expected_version", "mode", task_id=_S,
                             head_sha=_S, base_sha=_S, expected_version=_I,
                             mode=_S_REVIEW_MODE, command=_S)  # verify_only 亦须 ev int
_SCHEMA_REVIEW_GET = _schema("review_id", review_id=_S)
_SCHEMA_REVIEW_LIST = _schema("task_id", task_id=_S, mode=_S_REVIEW_MODE,
                              state=_S_REVIEW_STATE,
                              page_token=_S, limit=_I)
_SCHEMA_REVIEW_ATTEST = _schema("task_id", "attestation",
                                "expected_version", task_id=_S,
                                attestation=_O, expected_version=_I)
_SCHEMA_TASK_COMPLETE = _schema("task_id", "expected_version", "result",
                                task_id=_S, expected_version=_I, result=_O)
_SCHEMA_TASK_DELIVER = _schema("task_id", "expected_version", "outcome",
                               "commit", task_id=_S, expected_version=_I,
                               outcome=_S, commit=_S, base=_S, reason=_S)
_SCHEMA_TASK_REVERIFY = _schema("task_id", "expected_version",
                                task_id=_S, expected_version=_I)
_SCHEMA_TASK_WAIT = _schema("task_id", "expected_version", task_id=_S,
                            expected_version=_I, wait_on=_SN)
_SCHEMA_TASK_NOTIFY = _schema("task_id", task_id=_S)  # nudge/escalate
_P2B_SPECS = (
    ("review", "attest", True, False, _ROOT_OWNER, "own",
     _SCHEMA_REVIEW_ATTEST, "_h_review_attest"),
    ("review", "get", False, False, _ANY, "own",
     _SCHEMA_REVIEW_GET, "_h_review_get"),
    ("review", "list", False, False, _ANY, "own",
     _SCHEMA_REVIEW_LIST, "_h_review_list"),
    ("review", "run", True, False, _ROOT_OWNER, "own",
     _SCHEMA_REVIEW_RUN, "_h_review_run"),
    ("task", "complete", True, False, _ROOT_WORKER, "own",
     _SCHEMA_TASK_COMPLETE, "_h_task_complete"),
    ("task", "deliver", True, False, _ROOT_OWNER, "own",
     _SCHEMA_TASK_DELIVER, "_h_task_deliver"),
    ("task", "escalate", True, False, _ROOT_OWNER, "own",
     _SCHEMA_TASK_NOTIFY, "_h_task_escalate"),
    ("task", "nudge", True, False, _ROOT_OWNER, "own",
     _SCHEMA_TASK_NOTIFY, "_h_task_nudge"),
    ("task", "reverify", True, False, _ROOT_OWNER, "own",
     _SCHEMA_TASK_REVERIFY, "_h_task_reverify"),
    ("task", "wait", True, False, _ROOT_OWNER, "own",
     _SCHEMA_TASK_WAIT, "_h_task_wait"),
)
_P2B_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _P2B_SPECS)

# P2C 出口面 11 动作（Req: F365）：timer 4＋approval 7。roles＝真实服务
# 闸投影（owner/requester 判断归服务层，transport 不复制）——timer 四
# 动作与 approval create/cancel/get/list/check＝三角色；approval reply/
# execute＝root/任务 owner dispatcher。check mutation=False（无
# operation_id）；create 面无 expected_version；list page_token 均为
# 字符串 token（timer 三段/approval 二段，不复制 message.list int）。
_SCHEMA_TIMER_CREATE = _schema("task_id", "target", "body", task_id=_S,
                               target=_S, body=_S, after_ms=_I, due_at_ms=_I)
_SCHEMA_TIMER_GET = _schema("timer_id", timer_id=_S)
_SCHEMA_TIMER_LIST = _schema(task_id=_S, state=_S_TIMER_STATE,
                             page_token=_S, overdue=_B, limit=_I)
_SCHEMA_TIMER_CANCEL = _schema("timer_id", "expected_version",
                               timer_id=_S, expected_version=_I)
_SCHEMA_APPROVAL_CREATE = _schema("task_id", "question", task_id=_S,
                                  question=_S, reason=_S, timeout_ms=_I,
                                  spec=_O)
_SCHEMA_APPROVAL_GET = _schema("approval_id", approval_id=_S)
_SCHEMA_APPROVAL_LIST = _schema(task_id=_S, state=_S_APPROVAL_STATE,
                                page_token=_S, limit=_I)
_SCHEMA_APPROVAL_REPLY = _schema("approval_id", "decision",
                                 "expected_version", approval_id=_S,
                                 decision=_S, expected_version=_I, reason=_S)
_SCHEMA_APPROVAL_CANCEL = _schema("approval_id", "expected_version",
                                  approval_id=_S, expected_version=_I)
_SCHEMA_APPROVAL_CHECK = _schema("approval_id", "task_id", "spec",
                                 approval_id=_S, task_id=_S, spec=_O)
_SCHEMA_APPROVAL_EXECUTE = _schema("approval_id", "task_id", "spec",
                                   "expected_version", approval_id=_S,
                                   task_id=_S, spec=_O, expected_version=_I)
_P2C_SPECS = (
    ("approval", "cancel", True, False, _ANY, "own",
     _SCHEMA_APPROVAL_CANCEL, "_h_approval_cancel"),
    ("approval", "check", False, False, _ANY, "own",
     _SCHEMA_APPROVAL_CHECK, "_h_approval_check"),
    ("approval", "create", True, False, _ANY, "own",
     _SCHEMA_APPROVAL_CREATE, "_h_approval_create"),
    ("approval", "execute", True, False, _ROOT_OWNER, "own",
     _SCHEMA_APPROVAL_EXECUTE, "_h_approval_execute"),
    ("approval", "get", False, False, _ANY, "own",
     _SCHEMA_APPROVAL_GET, "_h_approval_get"),
    ("approval", "list", False, False, _ANY, "own",
     _SCHEMA_APPROVAL_LIST, "_h_approval_list"),
    ("approval", "reply", True, False, _ROOT_OWNER, "own",
     _SCHEMA_APPROVAL_REPLY, "_h_approval_reply"),
    ("timer", "cancel", True, False, _ANY, "own",
     _SCHEMA_TIMER_CANCEL, "_h_timer_cancel"),
    ("timer", "create", True, False, _ANY, "own",
     _SCHEMA_TIMER_CREATE, "_h_timer_create"),
    ("timer", "get", False, False, _ANY, "own",
     _SCHEMA_TIMER_GET, "_h_timer_get"),
    ("timer", "list", False, False, _ANY, "own",
     _SCHEMA_TIMER_LIST, "_h_timer_list"),
)
_P2C_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _P2C_SPECS)

# P3 plan 面 6 动作（Req: F370）：roles＝真实服务闸投影（owner 判断归
# 服务层，transport 不复制）——写动作 create/update/apply/archive＝
# root/owner dispatcher；get/list 三角色 scope（worker 由 service 返
# null/空页，不漏存在性）。create 无 expected_version；update/apply/
# archive required int；apply only 可选 array；list page_token＝末 plan
# id 字符串 token。PlanService 全 dict 返回，handler plain passthrough
# （禁新增 _plan_wire/asdict）。
_SCHEMA_PLAN_CREATE = _schema("content", content=_O)
_SCHEMA_PLAN_GET = _schema("plan_id", plan_id=_S)
_SCHEMA_PLAN_LIST = _schema(page_token=_S, limit=_I)
_SCHEMA_PLAN_UPDATE = _schema("plan_id", "patch", "expected_version",
                              plan_id=_S, patch=_O, expected_version=_I)
_SCHEMA_PLAN_APPLY = _schema("plan_id", "expected_version",
                             plan_id=_S, expected_version=_I, only=_ARR)
_SCHEMA_PLAN_ARCHIVE = _schema("plan_id", "expected_version",
                               plan_id=_S, expected_version=_I)
_PLAN_SPECS = (
    ("plan", "apply", True, False, _ROOT_OWNER, "own",
     _SCHEMA_PLAN_APPLY, "_h_plan_apply"),
    ("plan", "archive", True, False, _ROOT_OWNER, "own",
     _SCHEMA_PLAN_ARCHIVE, "_h_plan_archive"),
    ("plan", "create", True, False, _ROOT_OWNER, "own",
     _SCHEMA_PLAN_CREATE, "_h_plan_create"),
    ("plan", "get", False, False, _ANY, "own",
     _SCHEMA_PLAN_GET, "_h_plan_get"),
    ("plan", "list", False, False, _ANY, "own",
     _SCHEMA_PLAN_LIST, "_h_plan_list"),
    ("plan", "update", True, False, _ROOT_OWNER, "own",
     _SCHEMA_PLAN_UPDATE, "_h_plan_update"),
)
_PLAN_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _PLAN_SPECS)

# P3 运维面 16 动作（Req: F378）：wiki4＋repo3＋artifact2＋event2＋
# ledger4＋system.set_enforce。roles＝真实服务闸投影（transport 不造
# scope）——repo.get/list 服务无 actor/role 参数（内部读），handler 仅
# 鉴权后直调；ledger.get 全角色只读，export/switch/rollback root-only
# 且 expected_head 透传（不借用 expected_version）；wiki.write 必填
# mode=create|replace|append（dispatch 归 handler，未知 mode
# invalid_argument），write/delete required expected_version int；
# event.report mutation=True 仅 operation_id（actor 恒取认证 principal，
# record_internal 不公开）；artifact.get 可带 tail_bytes（0..1MiB，
# bool 拒——服务闸）；system.set_enforce root-only on bool＋expected_
# version 必填。全 dict 返回 plain passthrough（禁 wire/asdict）。
_SCHEMA_WIKI_WRITE = _schema("path", "mode", "content", "expected_version",
                             path=_S, mode=_S, content=_S,
                             expected_version=_I)
_SCHEMA_WIKI_DELETE = _schema("path", "expected_version", path=_S,
                              expected_version=_I)
_SCHEMA_WIKI_GET = _schema("path", path=_S)
_SCHEMA_WIKI_LIST = _schema(prefix=_S, page_token=_S, limit=_I)
_SCHEMA_REPO_GET = _schema("path", path=_S)
_SCHEMA_REPO_LIST = _schema(page_token=_S, limit=_I)
_SCHEMA_REPO_DORMANT = _schema("path", "dormant", "expected_version",
                               path=_S, dormant=_B, expected_version=_I)
_SCHEMA_ARTIFACT_GET = _schema("artifact_id", artifact_id=_S, tail_bytes=_I)
_SCHEMA_ARTIFACT_LIST = _schema(task_id=_S, phase=_S, result=_S,
                                page_token=_S, limit=_I)
_SCHEMA_EVENT_LIST = _schema(task_id=_S, actor=_S, kind=_S, cursor=_I,
                             limit=_I)
_SCHEMA_EVENT_REPORT = _schema("kind", "body", kind=_S, body=_S, task_id=_S,
                               metadata=_O)
_SCHEMA_LEDGER_GET = _schema()
_SCHEMA_LEDGER_EXPORT = _schema("expected_head", "out", expected_head=_S,
                                out=_S)
_SCHEMA_LEDGER_SWITCH = _schema("expected_head", "new_home",
                                expected_head=_S, new_home=_S)
_SCHEMA_LEDGER_ROLLBACK = _schema("expected_head", "new_home",
                                  expected_head=_S, new_home=_S)
_SCHEMA_SYSTEM_ENFORCE = _schema("on", "expected_version", on=_B,
                                 expected_version=_I)
_P3OPS_SPECS = (
    ("artifact", "get", False, False, _ANY, "own",
     _SCHEMA_ARTIFACT_GET, "_h_artifact_get"),
    ("artifact", "list", False, False, _ANY, "own",
     _SCHEMA_ARTIFACT_LIST, "_h_artifact_list"),
    ("event", "list", False, False, _ANY, "own",
     _SCHEMA_EVENT_LIST, "_h_event_list"),
    ("event", "report", True, False, _ANY, "own",
     _SCHEMA_EVENT_REPORT, "_h_event_report"),
    ("ledger", "export", True, False, ("root",), "own",
     _SCHEMA_LEDGER_EXPORT, "_h_ledger_export"),
    ("ledger", "get", False, False, _ANY, "own",
     _SCHEMA_LEDGER_GET, "_h_ledger_get"),
    ("ledger", "rollback", True, False, ("root",), "own",
     _SCHEMA_LEDGER_ROLLBACK, "_h_ledger_rollback"),
    ("ledger", "switch", True, False, ("root",), "own",
     _SCHEMA_LEDGER_SWITCH, "_h_ledger_switch"),
    ("repo", "get", False, False, _ANY, "own",
     _SCHEMA_REPO_GET, "_h_repo_get"),
    ("repo", "list", False, False, _ANY, "own",
     _SCHEMA_REPO_LIST, "_h_repo_list"),
    ("repo", "set_dormant", True, False, ("root",), "own",
     _SCHEMA_REPO_DORMANT, "_h_repo_set_dormant"),
    ("system", "set_enforce", True, False, ("root",), "own",
     _SCHEMA_SYSTEM_ENFORCE, "_h_system_set_enforce"),
    ("wiki", "delete", True, False, _ANY, "own",
     _SCHEMA_WIKI_DELETE, "_h_wiki_delete"),
    ("wiki", "get", False, False, _ANY, "own",
     _SCHEMA_WIKI_GET, "_h_wiki_get"),
    ("wiki", "list", False, False, _ANY, "own",
     _SCHEMA_WIKI_LIST, "_h_wiki_list"),
    ("wiki", "write", True, False, _ANY, "own",
     _SCHEMA_WIKI_WRITE, "_h_wiki_write"),
)
_P3OPS_ACTION_TABLE = tuple(
    (ActionSpec(resource=r, action=a, entry=r, mutation=m, telemetry=t,
                roles=roles, scope=s, request_schema=sch), h)
    for r, a, m, t, roles, s, sch, h in _P3OPS_SPECS)


def _task_wire(t):
    """TaskResource → wire dict（state 枚举转值、after 元组转列）。"""
    d = dataclasses.asdict(t)
    d["state"] = t.state.value
    d["after"] = list(t.after)
    return d


def _run_wire(r):
    """WorkflowRun → wire dict（name/state 枚举转值）。"""
    d = dataclasses.asdict(r)
    d["name"] = r.name.value
    d["state"] = r.state.value
    return d


# per-message 触发互斥（进程内；同 task.py _TASK_LOCKS 口径）——并发同 op
# message.create 经 mailbox 去重返回同 id 后，双 respond 会各自 new_run
# 产生双 outbox（终闸 B 册 F1）：锁内串行使后到者命中既有 run 去重回放。
_RESPONSE_LOCKS_GUARD = threading.Lock()
_RESPONSE_LOCKS = weakref.WeakValueDictionary()


def _response_lock(message_id):
    if not isinstance(message_id, str) or not message_id:
        raise ApiError(code="invalid_argument",
                       message="message_id 须非空 str")
    with _RESPONSE_LOCKS_GUARD:
        lock = _RESPONSE_LOCKS.get(message_id)
        if lock is None:
            lock = _RESPONSE_LOCKS[message_id] = threading.Lock()
        return lock


def _default_status():
    """缺省测试值（不伪造生产来源，真实值经构造注入）。"""
    return {"config_version": 1, "review_mode": "verify_only",
            "enforce_on": False, "health": "ok"}


def _type_ok(want, value):
    if want == "string":
        return isinstance(value, str)
    if want == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if want == "boolean":
        return isinstance(value, bool)
    if want == "null":
        return value is None
    return True  # object/array/number 不严检（业务层守）


def _validate_params(spec, params):
    """request_schema 严检：未知键/缺必填/型不符一律 invalid_argument。"""
    props = spec.request_schema.get("properties", {})
    unknown = [k for k in params if k not in props]
    if unknown:
        raise ApiError(code="invalid_argument",
                       message=f"未知 params 键: {', '.join(sorted(unknown))}")
    missing = [k for k in spec.request_schema.get("required", ())
               if k not in params]
    if missing:
        raise ApiError(code="invalid_argument",
                       message=f"缺 params 键: {', '.join(missing)}")
    for key, value in params.items():
        want = props[key].get("type", "string")
        if not any(_type_ok(t, value) for t in
                   (want if isinstance(want, list) else (want,))):
            raise ApiError(code="invalid_argument",
                           message=f"params.{key} 型不符")


def _require_auth(auth):
    if auth is None:
        raise ApiError(code="unauthenticated", message="缺 bearer 或牌无效")
    return auth


def _require_root(auth):
    auth = _require_auth(auth)
    if auth["role"] != "root":
        raise ApiError(code="unauthorized", message="仅 root 可执行")
    return auth


# Req: F425——派任 worker 首笔任务写自动开工的白名单（带 task_id 写动作）
_AUTOSTART_ACTIONS = frozenset({
    ("task", "update"), ("message", "create"),
    ("timer", "create"), ("approval", "create"),
})


class IdentityHttpV4:
    """API v4 身份面应用芯：catalog 注册＋信封分派（传输无关）。"""

    def __init__(self, service, *, store, home, status_provider=None):
        self._service = service
        self._store = store
        self._home = str(home)
        self.status_provider = status_provider or _default_status
        self.catalog = ApiCatalog()
        self._specs = {}
        self._handlers = {}
        for spec, handler in _ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    def catalog_document(self):
        return self.catalog.catalog_document()

    def handle(self, resource, action, raw, *, token=None, session_id=None):
        """路由＋统一信封：返回 (http_status, envelope)。合法 request_id
        永不丢（解析成功后任何错误路径均回显）。"""
        handler = self._handlers.get((resource, action))
        if handler is None:
            err = ApiError(code="not_found",
                           message=f"无此动作: {resource}.{action}")
            return err.http_status, failure(err)
        request_id = None
        try:
            spec = self._specs[(resource, action)]
            req = parse_request(raw, spec.mutation)
            request_id = req.request_id
            if "_token" in req.params or "_sid" in req.params:
                raise ApiError(code="invalid_argument",
                               message="_token/_sid 不得混入业务 params")
            auth = (self._service.authenticate(token, session_id)
                    if token else None)
            self._autostart(resource, action, auth, req.params)
            return 200, success(req.request_id,
                                handler(spec, auth, req, token, session_id))
        except SecretFileError as err:  # pointer 闸（缺/坏/过期/越白名单）
            err = ApiError(code="invalid_argument", message=str(err))
            return err.http_status, failure(err, request_id)
        except ApiError as err:
            return err.http_status, failure(err, request_id)
        except Exception as err:  # 兜底：带因 500，不让连接静默断
            err2 = ApiError(code="internal", message=str(err))
            return err2.http_status, failure(err2, request_id)

    # ---- 动作处理器（签名统一：spec/auth/req/token/session_id） ----

    def _autostart(self, resource, action, auth, params):
        """派任 worker 首笔任务写自动开工（Req: F425）：鉴权后、handler
        前触发；白名单写动作带 task_id 且行在案、调用者为派任 worker、
        任务处 dispatched 才试 TaskService.start——确定性 operation_id
        autostart-<id>-v<版本> 重放幂等；ApiError（权限拒/窗内漂移）吞
        掉，原调用照常走自己的闸；纯读与 task.start/cancel 本身不触发。"""
        if (resource, action) not in _AUTOSTART_ACTIONS:
            return
        if auth is None or auth.get("role") != "worker":
            return
        task_id = params.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            return
        row = self._store.get_task_v4(task_id)
        if (row is None
                or row.get("assignee_principal_id") != auth["principal_id"]
                or row.get("state") != TaskState.DISPATCHED.value):
            return
        try:  # 复用显式开工全套闸（权限/CAS/幂等账）；败而不拦原调用
            self._task.start(auth["principal_id"], auth["role"], task_id,
                             expected_version=row["version"],
                             operation_id=f"autostart-{task_id}"
                                          f"-v{row['version']}")
        except ApiError:
            pass

    def _h_credential_issue(self, spec, auth, req, token, session_id):
        actor = _require_root(auth)
        _validate_params(spec, req.params)
        role, pid = req.params.get("role"), req.params.get("principal_id")
        if role == "dispatcher":
            sid = req.params.get("session_id")
            if not sid:
                raise ApiError(code="invalid_argument",
                               message="role=dispatcher 须具名 session_id")
            view = self._service.issue_dispatcher(
                actor["principal_id"], "root", pid, sid, req.operation_id)
        elif role == "root":
            if req.params.get("session_id") is not None:  # Req: F324/L2
                raise ApiError(code="invalid_argument",
                               message="role=root 不接受 session_id"
                                       "（root 牌 session 恒 None）")
            view = self._service.issue_root(
                actor["principal_id"], "root", pid, req.operation_id)
        else:
            raise ApiError(code="invalid_argument",
                           message="role 须 dispatcher|root"
                                   "（worker 签发仅内部入口）")
        return dataclasses.asdict(view)

    def _scoped(self, spec, auth, req, fn, *keys):
        """读面公共壳：鉴权＋严检＋服务 scope 过滤委托。"""
        actor = _require_auth(auth)
        _validate_params(spec, req.params)
        return fn(actor["principal_id"], actor["role"],
                  *(req.params.get(k) for k in keys))

    def _h_credential_get(self, spec, auth, req, token, session_id):
        return self._scoped(spec, auth, req, self._service.get_credential,
                            "principal_id", "session_id")

    def _h_credential_list(self, spec, auth, req, token, session_id):
        return self._scoped(spec, auth, req, self._service.list_credentials,
                            "principal_id")

    def _h_credential_rotate_root(self, spec, auth, req, token, session_id):
        _validate_params(spec, req.params)
        actor = _require_root(auth)
        view = self._service.rotate_root(actor["principal_id"], "root",
                                         req.operation_id)
        return dataclasses.asdict(view)

    def _h_session_bind(self, spec, auth, req, token, session_id):
        _validate_params(spec, req.params)
        p = req.params
        pid = p["principal_id"]
        row = self._store.get_principal(pid)
        if row is not None and row["role"] == "root":  # 一律 state_conflict
            raise ApiError(code="state_conflict",
                           message="target role=root 不可绑定")
        if auth is not None and auth["role"] == "root":
            actor_pid, actor_role = auth["principal_id"], "root"  # delegated
        elif auth is not None:
            if auth["principal_id"] != pid:
                raise ApiError(code="unauthorized", message="非 root 仅可自绑")
            actor_pid, actor_role = auth["principal_id"], auth["role"]
        elif row is None or row["role"] == "worker":
            # 零 bearer：仅 worker 允许 pointer 自证；principal 缺席同流
            # 交给 service pointer/live 对账拒绝——不泄漏存在性预言机
            actor_pid, actor_role = pid, "worker"
        else:
            raise ApiError(code="unauthenticated",
                           message="绑定须有效 root bearer")
        return self._service.bind(pid, p["session_id"],
                                  p["expected_binding_version"],
                                  p["pointer_file"], actor_pid, actor_role,
                                  req.operation_id)

    def _h_session_get(self, spec, auth, req, token, session_id):
        return self._scoped(spec, auth, req, self._service.get_binding,
                            "principal_id")

    def _h_session_list(self, spec, auth, req, token, session_id):
        return self._scoped(spec, auth, req, self._service.list_bindings,
                            "principal_id")

    def _h_session_revoke(self, spec, auth, req, token, session_id):
        actor = _require_auth(auth)
        _validate_params(spec, req.params)
        return self._service.revoke_session(
            req.params["principal_id"], req.params.get("session_id"),
            actor["principal_id"], actor["role"], req.operation_id)

    def _h_session_heartbeat(self, spec, auth, req, token, session_id):
        actor = _require_auth(auth)
        _validate_params(spec, req.params)
        contact = self._service.heartbeat(token, session_id)
        if contact is None:
            raise ApiError(code="unauthenticated", message="缺 bearer 或牌无效")
        return {"principal_id": actor["principal_id"], "last_contact": contact}

    def _h_system_status(self, spec, auth, req, token, session_id):
        _require_auth(auth)
        _validate_params(spec, req.params)
        out = dict(self.status_provider())
        out.update({"ok": True, "api_version": API_VERSION,
                    "catalog_version":
                    self.catalog.catalog_document()["catalog_version"],
                    "home": self._home})
        return out


class TaskHttpV4(IdentityHttpV4):
    """API v4 task 面（Req: F332/F382）：身份面基类＋task 8 动作＋
    task.dispatch 叠加表同 catalog 注册（路由均在 catalog）；鉴权沿用
    身份面 authenticate；dispatch 权威闸＝DispatchWorkflow.start 服务层
    （未装配 dispatch=None 时 handler invalid_argument）。"""

    def __init__(self, service, task_service, *, store, home,
                 status_provider=None, dispatch=None):
        super().__init__(service, store=store, home=home,
                         status_provider=status_provider)
        self._task = task_service
        self._dispatch = dispatch
        for spec, handler in (_TASK_ACTION_TABLE + _DISPATCH_ACTION_TABLE):
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    @staticmethod
    def _actor(spec, req, auth):
        actor = _require_auth(auth)
        _validate_params(spec, req.params)
        return actor

    def _h_task_create(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        cs = TaskCreateSpec(goal=p["goal"], title=p.get("title") or "",
                            execution=p.get("execution") or {},
                            verify=p.get("verify") or {},
                            delivery=p.get("delivery") or {},
                            group=p.get("group"))
        return _task_wire(self._task.create(actor["principal_id"],
                                            actor["role"], cs,
                                            req.operation_id))

    def _h_task_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return _task_wire(self._task.get(actor["principal_id"],
                                         actor["role"],
                                         req.params["task_id"]))

    def _h_task_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params  # Req: F370 六过滤参数直传（read_model 服务单源）
        return self._task.list(actor["principal_id"], actor["role"],
                               view=p.get("view", "summary"),
                               fields=p.get("fields"),
                               repo=p.get("repo"), state=p.get("state"),
                               owner=p.get("owner"),
                               updated_since=p.get("updated_since"),
                               sort=p.get("sort", "id"),
                               page_token=p.get("page_token"),
                               limit=p.get("limit", 20))

    def _h_task_history(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._task.history(actor["principal_id"], actor["role"],
                                  req.params["task_id"],
                                  req.params.get("cursor"),
                                  req.params.get("limit", 20))

    def _h_task_diff(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._task.diff(actor["principal_id"], actor["role"],
                               req.params["task_id"],
                               req.params["from_version"],
                               req.params["to_version"])

    def _h_task_update(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return _task_wire(self._task.update(
            actor["principal_id"], actor["role"], req.params["task_id"],
            req.params["patch"], req.params["expected_version"],
            req.operation_id))

    def _h_task_start(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return _task_wire(self._task.start(
            actor["principal_id"], actor["role"], req.params["task_id"],
            req.params["expected_version"], req.operation_id))

    def _h_task_cancel(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return _task_wire(self._task.cancel(
            actor["principal_id"], actor["role"], req.params["task_id"],
            req.params["expected_version"], req.operation_id,
            force=req.params.get("force", False),
            cancel_reason=req.params.get("cancel_reason")))

    def _h_task_dispatch(self, spec, auth, req, token, session_id):
        if self._dispatch is None:  # Req: F382——未装配拒绝（不伪造入口）
            raise ApiError(code="invalid_argument",
                           message="dispatch 未装配（dispatch=None）")
        actor = self._actor(spec, req, auth)
        p = req.params  # 权威闸＝dispatch.start 服务层（root/task owner）
        out = self._dispatch.start(p["task_id"], actor["principal_id"],
                                   actor["role"], p["expected_version"],
                                   req.operation_id)
        return {"task": _task_wire(out["task"]),  # complete 同款无 outcome
                "run": _run_wire(out["run"])}


class MessageHttpV4(TaskHttpV4):
    """API v4 message 面（Req: F336）：TaskHttpV4 子类叠加注册 5 动作
    （既有 catalog 动作集零改动）；ACL/scope 语义归 MailboxService
    （F334）；get 对缺席/scope 外返回 result=null（不漏存在性，非 404）；
    retention 维护仅服务层不入面。"""

    def __init__(self, service, task_service, mailbox, *, store, home,
                 status_provider=None, dispatch=None):
        super().__init__(service, task_service, store=store, home=home,
                         status_provider=status_provider, dispatch=dispatch)
        self._mbox = mailbox
        for spec, handler in _MESSAGE_ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    def _h_message_create(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._mbox.create(actor["principal_id"], actor["role"],
                                 req.params, req.operation_id)

    def _h_message_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._mbox.get(actor["principal_id"], actor["role"],
                              req.params["message_id"])

    def _h_message_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._mbox.list(
            actor["principal_id"], actor["role"],
            channel=p.get("channel"), task_id=p.get("task_id"),
            repo=p.get("repo"), kind=p.get("kind"), tag=p.get("tag"),
            from_principal_id=p.get("from_principal_id"),
            to_principal_id=p.get("to_principal_id"),
            page_token=p.get("page_token"), limit=p.get("limit", 20),
            latest=p.get("latest", False))

    def _h_message_pull(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._mbox.pull(actor["principal_id"], actor["role"],
                               limit=req.params.get("limit", 50))

    def _h_message_ack(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._mbox.ack(actor["principal_id"], actor["role"],
                              req.params["through_sequence"],
                              req.params["expected_cursor_version"],
                              req.operation_id)


class WorkflowHttpV4(TaskHttpV4):
    """API v4 workflow 面（Req: F343）：TaskHttpV4 子类叠加注册 2 只读
    动作（既有 catalog 动作集零改动）；scope/可见性归 WorkflowService
    （run 可见性＝task 可见性）；get 缺席/foreign result=null 非 404。"""

    def __init__(self, service, task_service, workflow_service, *, store,
                 home, status_provider=None, dispatch=None):
        super().__init__(service, task_service, store=store, home=home,
                         status_provider=status_provider, dispatch=dispatch)
        self._wf = workflow_service
        for spec, handler in _WORKFLOW_ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    def _h_workflow_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._wf.get(actor["principal_id"], actor["role"],
                            req.params["run_id"])

    def _h_workflow_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._wf.list(actor["principal_id"], actor["role"],
                             name=p.get("name"), state=p.get("state"),
                             page_token=p.get("page_token"),
                             limit=p.get("limit", 20))


class P2BHttpV4(MessageHttpV4):
    """API v4 P2B 出口面（Req: F359）：MessageHttpV4 子类叠加 review 4＋
    task 完成/交付 6＋workflow 2 同 catalog 注册（终态目录恰 36 动作）；
    owner 闸归服务层，transport 恒透传 authenticate actor。可选注入
    response：message.create 先完成 MailboxService.create（其 operation/
    UoW 已结束），再以稳定 operation_id=response-<message_id> 驱动
    ResponseWorkflow——仅捕 Recoverable/Unrecoverable 吞为成功（inbox
    已提交是成功真源，outbox/run 经 workflow 面观察），稳定 op＋既有 run
    去重零重复 outbox；未注入 response 行为不变。"""

    def __init__(self, service, task_service, mailbox, review, completion,
                 workflow_service, *, store, home, status_provider=None,
                 response=None, dispatch=None):
        super().__init__(service, task_service, mailbox, store=store,
                         home=home, status_provider=status_provider,
                         dispatch=dispatch)
        self._review = review
        self._completion = completion
        self._wfs = workflow_service
        self._response = response
        for spec, handler in _P2B_ACTION_TABLE + _WORKFLOW_ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    def _h_message_create(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        result = self._mbox.create(actor["principal_id"], actor["role"],
                                   req.params, req.operation_id)
        if self._response is not None:  # Mailbox operation/UoW 已结束
            try:
                with _response_lock(result["id"]):  # 并发同 op 去重窗（F359）
                    self._response.respond(result["id"],
                                           f"response-{result['id']}")
            except (RecoverableEffectError,
                    UnrecoverableEffectError):  # outbox 状态经 workflow 面
                pass
        return result

    def _h_review_run(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._review.run(
            p["task_id"], p["head_sha"], p["base_sha"],
            p["expected_version"], p["mode"], req.operation_id,
            command=p.get("command"),
            actor_principal_id=actor["principal_id"],
            actor_role=actor["role"])

    def _h_review_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._review.get(actor["principal_id"], actor["role"],
                                req.params["review_id"])

    def _h_review_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._review.list(actor["principal_id"], actor["role"],
                                 p["task_id"], mode=p.get("mode"),
                                 state=p.get("state"),
                                 page_token=p.get("page_token"),
                                 limit=p.get("limit", 20))

    def _h_review_attest(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._review.attest(actor["principal_id"], actor["role"],
                                   p["task_id"], p["attestation"],
                                   p["expected_version"], req.operation_id)

    def _h_task_complete(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        out = self._completion.complete(
            actor["principal_id"], actor["role"], p["task_id"],
            p["expected_version"], p["result"], req.operation_id)
        return {"task": _task_wire(out["task"]),
                "run": _run_wire(out["run"]),
                "outcome": out["outcome"]}

    def _h_task_deliver(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return _task_wire(self._task.deliver(
            actor["principal_id"], actor["role"], p["task_id"],
            p["expected_version"], p["outcome"], commit=p["commit"],
            base=p.get("base"), reason=p.get("reason"),
            operation_id=req.operation_id))

    def _h_task_reverify(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        out = self._task.reverify(actor["principal_id"], actor["role"],
                                  p["task_id"], p["expected_version"],
                                  req.operation_id)
        return {"task": _task_wire(out["task"]),
                "run": _run_wire(out["run"]),
                "outcome": out["outcome"]}

    def _h_task_wait(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        out = self._task.wait(actor["principal_id"], actor["role"],
                              p["task_id"], p["expected_version"],
                              p.get("wait_on"), req.operation_id)
        return {"task": _task_wire(out["task"]),
                "resolved": out["resolved"]}

    def _h_task_nudge(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._task.nudge(actor["principal_id"], actor["role"],
                                req.params["task_id"], req.operation_id)

    def _h_task_escalate(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._task.escalate(actor["principal_id"], actor["role"],
                                   req.params["task_id"], req.operation_id)

    def _h_workflow_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._wfs.get(actor["principal_id"], actor["role"],
                             req.params["run_id"])

    def _h_workflow_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._wfs.list(actor["principal_id"], actor["role"],
                              name=p.get("name"), state=p.get("state"),
                              page_token=p.get("page_token"),
                              limit=p.get("limit", 20))


class P2CHttpV4(P2BHttpV4):
    """API v4 P2C 出口面（Req: F365）：P2BHttpV4 子类叠加 timer 4＋
    approval 7 同 catalog 注册（终态目录恰 47 动作）；owner/requester
    判断归服务层，transport 恒透传 authenticate actor（plain dict 原样
    返回）；approval.check 强制传 authenticate actor（foreign 与缺席同
    形 not_found——不形成已认证无 scope 的裸探针面）。"""

    def __init__(self, service, task_service, mailbox, review, completion,
                 workflow_service, timer, approval, *, store, home,
                 status_provider=None, response=None, dispatch=None):
        super().__init__(service, task_service, mailbox, review, completion,
                         workflow_service, store=store, home=home,
                         status_provider=status_provider, response=response,
                         dispatch=dispatch)
        self._timer = timer
        self._appr = approval
        for spec, handler in _P2C_ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    # ---- timer 4 动作（Req: F361/F362 服务闸投影，transport 透传） ----

    def _h_timer_create(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._timer.create(
            actor["principal_id"], actor["role"], p["task_id"], p["target"],
            after_ms=p.get("after_ms"), due_at_ms=p.get("due_at_ms"),
            body=p["body"], operation_id=req.operation_id)

    def _h_timer_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._timer.get(actor["principal_id"], actor["role"],
                               req.params["timer_id"])

    def _h_timer_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._timer.list(actor["principal_id"], actor["role"],
                                task_id=p.get("task_id"),
                                state=p.get("state"),
                                overdue=p.get("overdue"),
                                page_token=p.get("page_token"),
                                limit=p.get("limit", 20))

    def _h_timer_cancel(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._timer.cancel(actor["principal_id"], actor["role"],
                                  p["timer_id"], p["expected_version"],
                                  req.operation_id)

    # ---- approval 7 动作（Req: F363/F364 服务闸投影＋check scoped） ----

    def _h_approval_create(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)  # approval.create 映射 request
        p = req.params
        return self._appr.request(
            actor["principal_id"], actor["role"], p["task_id"],
            p["question"], reason=p.get("reason"),
            timeout_ms=p.get("timeout_ms", 1_800_000), spec=p.get("spec"),
            operation_id=req.operation_id)

    def _h_approval_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._appr.get(actor["principal_id"], actor["role"],
                              req.params["approval_id"])

    def _h_approval_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._appr.list(actor["principal_id"], actor["role"],
                               task_id=p.get("task_id"),
                               state=p.get("state"),
                               page_token=p.get("page_token"),
                               limit=p.get("limit", 20))

    def _h_approval_reply(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._appr.reply(actor["principal_id"], actor["role"],
                                p["approval_id"], p["expected_version"],
                                p["decision"], p.get("reason"),
                                req.operation_id)

    def _h_approval_cancel(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._appr.cancel(actor["principal_id"], actor["role"],
                                 p["approval_id"], p["expected_version"],
                                 req.operation_id)

    def _h_approval_check(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)  # 强制 actor：scoped 判定
        p = req.params
        return self._appr.check(p["approval_id"], p["task_id"], p["spec"],
                                actor_principal_id=actor["principal_id"],
                                actor_role=actor["role"])

    def _h_approval_execute(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._appr.execute(actor["principal_id"], actor["role"],
                                  p["approval_id"], p["expected_version"],
                                  p["task_id"], p["spec"],
                                  req.operation_id)


class PlanHttpV4(P2CHttpV4):
    """API v4 P3 plan/read-model 面（Req: F370）：P2CHttpV4 子类叠加
    plan 6 同 catalog 注册（终态目录恰 53 动作）；owner 判断归服务层，
    transport 恒透传 authenticate actor——PlanService 全 dict 返回，
    handler plain passthrough（get 缺席/foreign result=null 非 404，
    worker list 恒空页）；task.list 六过滤参数（Req: F369 服务已实现，
    本面补 schema/handler 传参，响应无双层直返）。"""

    def __init__(self, service, task_service, mailbox, review, completion,
                 workflow_service, timer, approval, plan, *, store, home,
                 status_provider=None, response=None, dispatch=None):
        super().__init__(service, task_service, mailbox, review, completion,
                         workflow_service, timer, approval, store=store,
                         home=home, status_provider=status_provider,
                         response=response, dispatch=dispatch)
        self._plan = plan
        for spec, handler in _PLAN_ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    # ---- plan 6 动作（Req: F366–F369 服务投影，transport 透传） ----

    def _h_plan_create(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._plan.create(actor["principal_id"], actor["role"],
                                 req.params["content"], req.operation_id)

    def _h_plan_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._plan.get(actor["principal_id"], actor["role"],
                              req.params["plan_id"],
                              with_application=True)

    def _h_plan_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._plan.list(actor["principal_id"], actor["role"],
                               page_token=p.get("page_token"),
                               limit=p.get("limit", 20))

    def _h_plan_update(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._plan.update(actor["principal_id"], actor["role"],
                                 p["plan_id"], p["patch"],
                                 p["expected_version"], req.operation_id)

    def _h_plan_apply(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._plan.apply(actor["principal_id"], actor["role"],
                                p["plan_id"], p["expected_version"],
                                req.operation_id, only=p.get("only"))

    def _h_plan_archive(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._plan.archive(actor["principal_id"], actor["role"],
                                  p["plan_id"], p["expected_version"],
                                  req.operation_id)


class P3OpsHttpV4(PlanHttpV4):
    """API v4 P3 运维面（Req: F378）：PlanHttpV4 子类叠加 wiki 4＋repo 3
    ＋artifact 2＋event 2＋ledger 4＋system.set_enforce 16 动作同 catalog
    注册（Plan 基类 53 不变，终态目录恰 69）；roles＝真实服务闸投影，
    transport 不造 scope——repo.get/list 服务无 actor/role 参数（内部
    读），handler 仅鉴权＋严检后直调；各服务全 dict 返回 plain
    passthrough。status_provider 缺省＝SystemService.status（完整 P3 形
    状，显式注入可覆盖）；record_internal/retention/maintain/
    write_service_owned 等内部维护面不入目录。"""

    def __init__(self, service, task_service, mailbox, review, completion,
                 workflow_service, timer, approval, plan, wiki, repo,
                 artifact, event, ledger, system, *, store, home,
                 status_provider=None, response=None, dispatch=None):
        super().__init__(service, task_service, mailbox, review, completion,
                         workflow_service, timer, approval, plan,
                         store=store, home=home,
                         status_provider=status_provider, response=response,
                         dispatch=dispatch)
        self._wiki = wiki
        self._repo = repo
        self._art = artifact
        self._events = event
        self._ledger = ledger
        self._system = system
        if status_provider is None:  # 缺省＝system.status（完整 P3 形状）
            self.status_provider = system.status
        for spec, handler in _P3OPS_ACTION_TABLE:
            self.catalog.register(spec)
            self._specs[(spec.resource, spec.action)] = spec
            self._handlers[(spec.resource, spec.action)] = getattr(self,
                                                                   handler)

    # ---- wiki 4 动作（Req: F371 服务投影；write 三 mode dispatch） ----

    def _h_wiki_write(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        kw = {"expected_version": p["expected_version"],
              "operation_id": req.operation_id}
        mode = p["mode"]
        call = {"create": self._wiki.create, "replace": self._wiki.replace,
                "append": self._wiki.append}.get(mode)
        if call is None:
            raise ApiError(code="invalid_argument",
                           message=f"未知 mode: {mode!r}"
                                   "（须 create|replace|append）")
        return call(actor["principal_id"], actor["role"], p["path"],
                    p["content"], **kw)

    def _h_wiki_delete(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._wiki.delete(actor["principal_id"], actor["role"],
                                 req.params["path"],
                                 expected_version=req.params[
                                     "expected_version"],
                                 operation_id=req.operation_id)

    def _h_wiki_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._wiki.get(actor["principal_id"], actor["role"],
                              req.params["path"])

    def _h_wiki_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._wiki.list(actor["principal_id"], actor["role"],
                               prefix=p.get("prefix"),
                               page_token=p.get("page_token"),
                               limit=p.get("limit", 20))

    # ---- repo 3 动作（Req: F372；get/list 内部读无 actor/role） ----

    def _h_repo_get(self, spec, auth, req, token, session_id):
        self._actor(spec, req, auth)  # 仅鉴权——服务无 actor/role 参数
        return self._repo.get(req.params["path"])

    def _h_repo_list(self, spec, auth, req, token, session_id):
        self._actor(spec, req, auth)  # 仅鉴权——transport 不造 scope
        p = req.params
        return self._repo.list(page_token=p.get("page_token"),
                               limit=p.get("limit", 20))

    def _h_repo_set_dormant(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._repo.set_dormant(actor["principal_id"],
                                      actor["role"], p["path"],
                                      p["dormant"],
                                      expected_version=p["expected_version"],
                                      operation_id=req.operation_id)

    # ---- artifact 2 动作（Req: F373；tail_bytes 服务闸 0..1MiB） ----

    def _h_artifact_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._art.get(actor["principal_id"], actor["role"],
                             req.params["artifact_id"],
                             req.params.get("tail_bytes", 65536))

    def _h_artifact_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._art.list(actor["principal_id"], actor["role"],
                              task_id=p.get("task_id"),
                              phase=p.get("phase"), result=p.get("result"),
                              page_token=p.get("page_token"),
                              limit=p.get("limit", 20))

    # ---- event 2 动作（Req: F375；report actor 恒取认证 principal） ----

    def _h_event_list(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._events.list(actor["principal_id"], actor["role"],
                                 task_id=p.get("task_id"),
                                 actor=p.get("actor"), kind=p.get("kind"),
                                 cursor=p.get("cursor"),
                                 limit=p.get("limit", 20))

    def _h_event_report(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._events.report(actor["principal_id"], actor["role"],
                                   req.params, req.operation_id)

    # ---- ledger 4 动作（Req: F376；expected_head 透传非 expected_version） ----

    def _h_ledger_get(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        return self._ledger.get(actor["principal_id"], actor["role"])

    def _h_ledger_export(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._ledger.export(actor["principal_id"], actor["role"],
                                   p["expected_head"], p["out"],
                                   req.operation_id)

    def _h_ledger_switch(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._ledger.switch(actor["principal_id"], actor["role"],
                                   p["expected_head"], p["new_home"],
                                   req.operation_id)

    def _h_ledger_rollback(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._ledger.rollback(actor["principal_id"], actor["role"],
                                     p["expected_head"], p["new_home"],
                                     req.operation_id)

    # ---- system.set_enforce（Req: F377；system.status 留身份面） ----

    def _h_system_set_enforce(self, spec, auth, req, token, session_id):
        actor = self._actor(spec, req, auth)
        p = req.params
        return self._system.set_enforce(actor["principal_id"],
                                        actor["role"], p["on"],
                                        expected_version=p[
                                            "expected_version"],
                                        operation_id=req.operation_id)


_MAX_BODY_BYTES = 4 * 1024 * 1024  # B 册 F1：畸形/超长 Content-Length 先闸


class _V4Handler(http.server.BaseHTTPRequestHandler):
    app = None  # make_test_server 注入
    timeout = 30  # 半截/畸形请求不无限期钉死工作线程（B 册 F1）

    def log_message(self, *args):  # 测试静默
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _bearer(self):
        value = self.headers.get("Authorization", "")
        return value[7:] if value.startswith("Bearer ") else None

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/v4/catalog":  # 公开元数据面（零鉴权）
            try:
                self._send(200, self.app.catalog_document())
            except Exception as e:  # 与 POST 兜底对称（B 册 F3）
                err = ApiError(code="internal", message=str(e))
                self._send(err.http_status, failure(err))
            return
        err = ApiError(code="not_found", message=f"无此资源: {path}")
        self._send(err.http_status, failure(err))

    def do_POST(self):
        parts = [p for p in self.path.split("?", 1)[0].split("/") if p]
        if len(parts) != 4 or parts[0] != "api" or parts[1] != "v4":
            # Req: F405——读体前早错误应答即断连：未读体污染 keep-alive 下
            # 一请求，声明长度不可信禁排空（三个早错误分支同理）
            self.close_connection = True
            err = ApiError(code="not_found",
                           message=f"无此资源: {self.path}")  # legacy 同 404
            self._send(err.http_status, failure(err))
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            self.close_connection = True
            err = ApiError(code="invalid_argument", message="坏 Content-Length")
            self._send(err.http_status, failure(err))
            return
        if n < 0 or n > _MAX_BODY_BYTES:  # read(-1)＝读到 EOF，禁（B 册 F1）
            self.close_connection = True
            err = ApiError(code="invalid_argument",
                           message="Content-Length 越界")
            self._send(err.http_status, failure(err))
            return
        try:
            raw = json.loads(self.rfile.read(n) or b"null")
        except (ValueError, OSError):
            err = ApiError(code="invalid_argument", message="坏 JSON 请求体")
            self._send(err.http_status, failure(err))
            return
        status, env = self.app.handle(
            parts[2], parts[3], raw, token=self._bearer(),
            session_id=self.headers.get("X-Agora-Session-Id") or None)
        self._send(status, env)


def make_test_server(app, host="127.0.0.1", port=0):
    """仅测试装配面（Req: F323）：ThreadingHTTPServer，零生产接线。"""
    import threading

    class Handler(_V4Handler):
        pass

    Handler.app = app
    server = http.server.ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def make_message_test_server(app, host="127.0.0.1", port=0):
    """仅测试装配面（Req: F336）：message 面独立测试服务器（与 task 面
    装配互不共享实例；同一零生产 Handler 机制）。"""
    return make_test_server(app, host, port)
