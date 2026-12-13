"""agorad.transport.http_v4 — API v4 HTTP 薄传输（Req: F323/F332）。

表驱动 ActionSpec 注册（agorad.api.catalog）＋统一信封（agorad.api.envelope）
＋ERROR_HTTP 状态映射；鉴权＝Authorization: Bearer token＋X-Agora-Session-Id。
IdentityHttpV4＝身份面；TaskHttpV4（Req: F332）＝身份面＋task 8 动作
（dispatch 不入 HTTP/MCP 面）；MessageHttpV4（Req: F336）＝叠加 message 5
动作；WorkflowHttpV4（Req: F343）＝TaskHttpV4 子类叠加 workflow 2 只读
动作。仅测试装配面（make_test_server）：不接生产入口、零第三方依赖。
"""
import dataclasses
import http.server
import json

from agorad.api import (API_VERSION, ActionSpec, ApiCatalog, ApiError,
                        failure, parse_request, success)
from agorad.access.credential_files_v4 import SecretFileError
from agorad.model import TaskCreateSpec

_S = {"type": "string"}
_SN = {"type": ["string", "null"]}
_I = {"type": "integer"}
_ANY = ("root", "dispatcher", "worker")
_O = {"type": "object"}  # 松检：对象/数组/bool 业务层严守（task 面）
_B = {"type": "boolean"}
_ARR = {"type": "array"}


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
_SCHEMA_TASK_LIST = _schema(view=_S, fields=_ARR, repo=_S)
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

# task 8 动作（Req: F332）：dispatch 不入 HTTP/MCP 面（start 前置走服务层
# assign_for_dispatch）；roles＝owner/可见性语义面（start 恰 worker）。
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

# message 5 动作（Req: F336）：ACL 语义归 MailboxService（F334：task 链
# 边/direct root+dispatcher/peer worker/staff root+dispatcher）；retention
# 维护不入 HTTP/MCP 面。
_SCHEMA_MESSAGE_CREATE = _schema("channel", "kind", "body", channel=_S,
                                 kind=_S, body=_S, tag=_S, task_id=_S,
                                 to_principal_id=_S, repo=_S)
_SCHEMA_MESSAGE_GET = _schema("message_id", message_id=_S)
_SCHEMA_MESSAGE_LIST = _schema(channel=_S, kind=_S, tag=_S, task_id=_S,
                               repo=_S, from_principal_id=_S,
                               to_principal_id=_S, page_token=_I, limit=_I)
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


def _task_wire(t):
    """TaskResource → wire dict（state 枚举转值、after 元组转列）。"""
    d = dataclasses.asdict(t)
    d["state"] = t.state.value
    d["after"] = list(t.after)
    return d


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
    """API v4 task 面（Req: F332）：身份面基类＋task 8 动作同 catalog 注册
    （路由均在 catalog）；鉴权沿用身份面 authenticate；dispatch 不入面
    （start 前置走服务层 assign_for_dispatch）。"""

    def __init__(self, service, task_service, *, store, home,
                 status_provider=None):
        super().__init__(service, store=store, home=home,
                         status_provider=status_provider)
        self._task = task_service
        for spec, handler in _TASK_ACTION_TABLE:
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
        return self._task.list(actor["principal_id"], actor["role"],
                               view=req.params.get("view", "summary"),
                               fields=req.params.get("fields"),
                               repo=req.params.get("repo"))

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


class MessageHttpV4(TaskHttpV4):
    """API v4 message 面（Req: F336）：TaskHttpV4 子类叠加注册 5 动作
    （既有 catalog 动作集零改动）；ACL/scope 语义归 MailboxService
    （F334）；get 对缺席/scope 外返回 result=null（不漏存在性，非 404）；
    retention 维护仅服务层不入面。"""

    def __init__(self, service, task_service, mailbox, *, store, home,
                 status_provider=None):
        super().__init__(service, task_service, store=store, home=home,
                         status_provider=status_provider)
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
            page_token=p.get("page_token"), limit=p.get("limit", 20))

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
                 home, status_provider=None):
        super().__init__(service, task_service, store=store, home=home,
                         status_provider=status_provider)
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
            err = ApiError(code="not_found",
                           message=f"无此资源: {self.path}")  # legacy 同 404
            self._send(err.http_status, failure(err))
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            err = ApiError(code="invalid_argument", message="坏 Content-Length")
            self._send(err.http_status, failure(err))
            return
        if n < 0 or n > _MAX_BODY_BYTES:  # read(-1)＝读到 EOF，禁（B 册 F1）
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
