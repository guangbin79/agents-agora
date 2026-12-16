"""Req: F332/F382 — task API v4 HTTP 传输测试：9 动作 roles 矩阵/嵌套
继承/生命周期/可见性/history-diff/legacy 404。合流 app（TaskHttpV4，
dispatch 已接线）逐 action×spec.roles HTTP200+ok=true 正例；start 恰
worker（前置仅服务层 assign_for_dispatch 夹具）；worker 嵌套最小键
继承；verify 整键恒 403。"""
import http.client
import json
import unittest

from agorad.application.identity import IdentityService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.compose_v4 import _JoinUowStore
from agorad.transport.http_v4 import _MAX_BODY_BYTES, TaskHttpV4, make_test_server
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.registry import WorkflowRegistry
from tests.v4.test_identity_transport import BOOT, EXPECTED
from tests.v4.test_identity_transport import _Base as _HttpBase

_TASK_ROLES = ("root", "dispatcher", "worker")
# (resource, action) → (mutation, telemetry, roles, scope)——task 面目录形状
TASK_EXPECTED = {
    ("task", "cancel"): (True, False, _TASK_ROLES, "own"),
    ("task", "create"): (True, False, _TASK_ROLES, "own"),
    ("task", "diff"): (False, False, _TASK_ROLES, "own"),
    ("task", "dispatch"): (True, False, _TASK_ROLES, "own"),  # Req: F382
    ("task", "get"): (False, False, _TASK_ROLES, "own"),
    ("task", "history"): (False, False, _TASK_ROLES, "own"),
    ("task", "list"): (False, False, _TASK_ROLES, "own"),
    ("task", "start"): (True, False, ("worker",), "own"),
    ("task", "update"): (True, False, _TASK_ROLES, "own"),
}
MATRIX_N = sum(len(spec[2]) for spec in TASK_EXPECTED.values())  # 25 正例


class _StubGitx:
    """dispatch 网关桩：build_env 返回项目目录、head 恒定（F355 base）。"""

    def build_env(self, project_dir, task_id):
        return str(project_dir)

    def head(self, env):
        return "b" * 40


class _StubSessions:
    """dispatch 网关桩：create 出具名 sid、alive 恒真（bind 换绑闸放行）。"""

    def __init__(self):
        self.created = []

    def create(self, env, boot, model, harness):
        sid = f"ses-d{len(self.created)}"
        self.created.append(sid)
        return sid

    def alive(self, sid):
        return True


class _Base(_HttpBase):
    """合流 app（身份 10＋task 9 动作）测试服务器＋三方持牌夹具。

    dispatch 按 compose_v4 生产同款接线：identity 穿 _JoinUowStore＋
    专用 OperationService（effect uow 内 join 单事务），gitx/sessions
    注桩——矩阵 dispatch 正例与 join 真件例共用。"""

    def setUp(self):
        super().setUp()
        self.tsvc = TaskService(self.store, self.ops)
        self.registry = WorkflowRegistry(self.store)
        join = _JoinUowStore(self.store)
        self.dispatch_identity = IdentityService(
            join, OperationService(join), home=self.home.path,
            sessions=self.sessions)
        self.dispatch = DispatchWorkflow(
            self.registry, self.tsvc, self.ops, gitx=_StubGitx(),
            sessions=_StubSessions(), identity=self.dispatch_identity)
        self.app = TaskHttpV4(self.svc, self.tsvc, dispatch=self.dispatch,
                              store=self.store, home=self.home.path)
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._n = 0
        with self.store.uow():
            self.store.put_principal("pr-td", "dispatcher")
        v = self._issue_dispatcher(pid="pr-td", sid="ses-td", op="op-td")
        self.svc.bind("pr-td", "ses-td", 0, v["pointer_file"], BOOT, "root",
                      "op-tdb")
        self.d_token = self._token_of(v)
        for name, sid in (("ag-tw", "ses-tw"), ("ag-tf", "ses-tf")):
            w = self.svc.create_worker_identity(name, sid)
            self.svc.bind(w.principal_id, sid, 0, w.pointer_file,
                          w.principal_id, "worker", f"op-wb{name}")
            if name == "ag-tw":
                self.w_pid, self.w_token = w.principal_id, self._token_of(w)
            else:
                self.f_pid, self.f_token = w.principal_id, self._token_of(w)

    def _cred(self, role):
        return {"root": (self.root_token, None),
                "dispatcher": (self.d_token, "ses-td"),
                "worker": (self.w_token, "ses-tw")}[role]

    def _staff_params(self, n):
        return {"goal": f"g-{n}", "title": f"t-{n}",
                "execution": {"model": "prov/m",
                              "project_dir": str(self.home.path),
                              "harness": "opencode"},
                "verify": {"cmd": "true"},
                "delivery": {"deliverable": "managed"}}

    def _nested_params(self, parent_id, n):
        return {"goal": f"wg-{n}",
                "execution": {"parent_task_id": parent_id},
                "verify": {"cmd": "true"}}

    def _mk(self, role, params=None):
        self._n += 1
        tok, sid = self._cred(role)
        st, env = self._action("task", "create",
                               params if params is not None
                               else self._staff_params(self._n),
                               token=tok, session=sid,
                               operation_id=f"op-mk{self._n}")
        self.assertEqual(st, 200, env)
        return env["result"]

    def _owned(self, role):
        """role principal 新建 todo 任务（version=1，各正例互不串扰）。"""
        if role == "worker":
            t = self._mk("worker",
                         self._nested_params(self._mk("root")["id"], self._n))
        else:
            t = self._mk(role)
        return t["id"], t["version"]

    def _ensure_worker(self, tid):
        """assign 前置：worker principal 在案（F341 语义闸，既有 dispatch
        测试夹具同口径；生产链由 identity effect 落户）。"""
        with self.store.uow():
            self.store.put_principal(f"pr-worker-{tid}", "worker")


class TestTaskCatalog(_Base):
    def test_catalog_shape_merged(self):  # Req: F332
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED))
        self.assertEqual(doc["catalog_version"],
                         len(EXPECTED) + len(TASK_EXPECTED))
        for key, (m, t, roles, scope) in TASK_EXPECTED.items():
            a = got[key]
            entry = "workflow" if key[1] == "dispatch" else key[0]  # F382
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (entry, m, t, list(roles), scope), key)
            self.assertIn("properties", a["request_schema"])
        self.assertEqual(got[("task", "start")]["roles"], ["worker"])

    def test_dispatch_overlay_registered(self):  # Req: F382——取代 F332 边界
        actions = {a["action"]: a for a in
                   self.app.catalog_document()["actions"]
                   if a["resource"] == "task"}
        self.assertIn("dispatch", actions)  # 公共路由入册（overlay 表）
        self.assertEqual(actions["dispatch"]["entry"], "workflow")
        st, env = self._action("task", "dispatch", {}, token=self.root_token,
                               operation_id="op-x")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 缺必填非 404


class TestActionMatrix(_Base):
    def _positive(self, key, role):
        """→(params, token, session, operation_id)；每正例一次性夹具。"""
        self._n += 1
        n, op = self._n, f"op-pm{self._n}"
        tok, sid = self._cred(role)
        if key == ("task", "create"):
            if role == "worker":
                parent = self._mk("root")["id"]
                return self._nested_params(parent, n), tok, sid, op
            return self._staff_params(n), tok, sid, op
        tid, ver = self._owned(role)
        simple = {("task", "get"): {"task_id": tid},
                  ("task", "history"): {"task_id": tid},
                  ("task", "diff"): {"task_id": tid, "from_version": 1,
                                     "to_version": 1},
                  ("task", "update"): {"task_id": tid,
                                       "patch": {"title": f"u-{n}"},
                                       "expected_version": ver},
                  ("task", "cancel"): {"task_id": tid,
                                       "expected_version": ver}}
        if key == ("task", "start"):  # 仅 worker 正例；前置服务层派任
            self.tsvc.assign_for_dispatch(tid, self.w_pid, ver)
            return ({"task_id": tid, "expected_version": ver + 1},
                    tok, sid, op)
        if key == ("task", "dispatch"):  # Req: F382 三角色正例（owner 闸）
            self._ensure_worker(tid)
            return {"task_id": tid, "expected_version": ver}, tok, sid, op
        return simple.get(key, {}), tok, sid, op  # list 缺省 {}

    def test_matrix_200_ok_true_zero_token(self):  # Req: F332
        responses = []
        for a in self.app.catalog_document()["actions"]:
            key = (a["resource"], a["action"])
            if key not in TASK_EXPECTED:
                continue  # 身份面矩阵归 test_foundation_contract
            for role in a["roles"]:
                params, tok, sid, op = self._positive(key, role)
                st, env = self._action(*key, params, token=tok, session=sid,
                                       request_id=f"rq-{role}",
                                       operation_id=op)
                self.assertEqual(st, 200, (key, role, env))
                self.assertEqual(env["ok"], True, (key, role))
                self.assertEqual(env["meta"]["request_id"], f"rq-{role}")
                responses.append((f"{key[1]}:{role}",
                                  json.dumps(env, ensure_ascii=False)))
        self.assertEqual(len(responses), MATRIX_N)
        for raw in (self.root_token, self.d_token, self.w_token,
                    self.f_token):  # 响应零 token 明文
            for label, text in responses:
                self.assertNotIn(raw, text, label)


class TestCreate(_Base):
    def test_staff_full_keys_roundtrip(self):  # Req: F332——staff 全键
        params = self._staff_params(1)
        params["verify"].update({"review_cmd": "echo done",
                                 "verify_base_exempt": True,
                                 "timeout_ms": 60000})
        params["delivery"]["target_branch"] = "feat/x"
        params["group"] = "grp"
        for role in ("root", "dispatcher"):
            params["execution"]["req_id"] = f"F900{1 if role == 'root' else 2}"
            tok, sid = self._cred(role)
            st, env = self._action("task", "create", params, token=tok,
                                   session=sid, operation_id=f"op-fk{role}")
            self.assertEqual(st, 200, env)
            t = env["result"]
            self.assertEqual((t["state"], t["version"], t["goal"],
                              t["owner_principal_id"]),
                             ("todo", 1, params["goal"],
                              BOOT if role == "root" else "pr-td"))
            self.assertEqual(t["verify"]["cmd"], "true")
            self.assertEqual(t["delivery"],
                             {"deliverable": "managed",
                              "target_branch": "feat/x"})
            st2, env2 = self._action("task", "get", {"task_id": t["id"]},
                                     token=tok, session=sid)
            self.assertEqual(env2["result"], t)  # get 回读一致

    def test_worker_nested_min_keys_inheritance(self):  # Req: F332
        parent = self._mk("root")
        st, env = self._action(
            "task", "create", self._nested_params(parent["id"], 1),
            token=self.w_token, session="ses-tw", operation_id="op-wn")
        self.assertEqual(st, 200, env)
        t = env["result"]
        self.assertEqual((t["state"], t["owner_principal_id"],
                          t["parent_task_id"]),
                         ("todo", self.w_pid, parent["id"]))
        for k in ("model", "project_dir", "harness", "group"):  # 执行面继承
            self.assertEqual(t[k], parent[k])
        self.assertEqual(t["delivery"], parent["delivery"])
        self.assertEqual(t["verify"], {"cmd": "true"})  # 父无 review_cmd

    def test_worker_overrides_denied(self):  # Req: F332
        parent = self._mk("root")["id"]
        nest = {"parent_task_id": parent}
        bads = [
            {"goal": "g"},  # 缺 parent_task_id
            {"goal": "g", "execution": {**nest, "model": "a/b"}},
            {"goal": "g", "execution": {**nest, "project_dir": "/tmp"}},
            {"goal": "g", "execution": nest,
             "delivery": {"deliverable": "managed"}},
            {"goal": "g", "execution": nest, "group": "grp"},
            {"goal": "g", "execution": nest,
             "verify": {"cmd": "true", "timeout_ms": 5}},
        ]
        for i, params in enumerate(bads):
            st, env = self._action("task", "create", params,
                                   token=self.w_token, session="ses-tw",
                                   operation_id=f"op-wd{i}")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), params)


class TestStartLifecycle(_Base):
    def test_start_worker_only_and_conflicts(self):  # Req: F330/F332
        tid, ver = self._owned("root")
        kw = {"token": self.w_token, "session": "ses-tw"}
        st, env = self._action("task", "start",
                               {"task_id": tid, "expected_version": ver},
                               operation_id="op-s0", **kw)
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # 未派任 worker
        self.tsvc.assign_for_dispatch(tid, self.w_pid, ver)
        for role in ("root", "dispatcher"):  # roles 恰 worker：无正例
            tok, sid = self._cred(role)
            st, env = self._action("task", "start",
                                   {"task_id": tid,
                                    "expected_version": ver + 1},
                                   token=tok, session=sid,
                                   operation_id=f"op-sr{role}")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), role)
        st, env = self._action("task", "start",
                               {"task_id": tid, "expected_version": ver},
                               operation_id="op-s0b", **kw)
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # CAS 漂移
        st, env = self._action("task", "start",
                               {"task_id": tid, "expected_version": ver + 1},
                               operation_id="op-s1", **kw)
        self.assertEqual((st, env["result"]["state"],
                          env["result"]["version"]),
                         (200, "running", ver + 2))
        st, env = self._action("task", "start",
                               {"task_id": tid, "expected_version": ver + 2},
                               operation_id="op-s2", **kw)
        self.assertEqual((st, env["result"]["version"]),
                         (200, ver + 2))  # running 同目标幂等零增版


class TestUpdate(_Base):
    def test_worker_todo_title_goal_verify_denied(self):  # Req: F332
        tid, ver = self._owned("worker")
        kw = {"token": self.w_token, "session": "ses-tw"}
        for i, patch in enumerate(({"title": "nw"}, {"goal": "ng"})):
            st, env = self._action("task", "update",
                                   {"task_id": tid, "patch": patch,
                                    "expected_version": ver + i},
                                   operation_id=f"op-u{i}", **kw)
            self.assertEqual((st, env["result"]["version"]),
                             (200, ver + i + 1))
        st, env = self._action("task", "update",
                               {"task_id": tid,
                                "patch": {"verify": {"cmd": "x"}},
                                "expected_version": ver + 2},
                               operation_id="op-uv", **kw)
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # verify 整键恒拒
        st, env = self._action("task", "update",
                               {"task_id": tid, "patch": {"title": "late"},
                                "expected_version": ver + 2},
                               token=self.f_token, session="ses-tf",
                               operation_id="op-uf")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # foreign worker

    def test_staff_verify_cmd_running_and_cas(self):  # Req: F332
        tid, ver = self._owned("root")
        self.tsvc.assign_for_dispatch(tid, self.w_pid, ver)
        st, env = self._action("task", "start",
                               {"task_id": tid, "expected_version": ver + 1},
                               token=self.w_token, session="ses-tw",
                               operation_id="op-ur")
        self.assertEqual(st, 200, env)
        tok, sid = self._cred("root")
        st, env = self._action("task", "update",
                               {"task_id": tid,
                                "patch": {"verify.cmd": "false"},
                                "expected_version": ver + 2},
                               token=tok, session=sid,
                               operation_id="op-uc")
        self.assertEqual((st, env["result"]["verify"]),
                         (200, {"cmd": "false"}))
        st, env = self._action("task", "update",
                               {"task_id": tid,
                                "patch": {"verify.cmd": "zzz"},
                                "expected_version": ver + 2},
                               token=tok, session=sid,
                               operation_id="op-uc2")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # CAS 漂移


class TestListViews(_Base):
    def setUp(self):
        super().setUp()
        self.parent = self._mk("root")  # staff 任务（带 project_dir）
        self.nested = self._mk("worker",
                               self._nested_params(self.parent["id"], 0))

    def test_five_views_fields_repo(self):  # Req: F331/F332
        tok, sid = self._cred("root")
        lst = self._action("task", "list", {}, token=tok, session=sid)
        self.assertEqual(lst[0], 200)
        self.assertTrue(lst[1]["result"]["items"])
        self.assertIn("state", lst[1]["result"]["items"][0])
        st, env = self._action("task", "list", {"view": "detail"},
                               token=tok, session=sid)
        item = env["result"]["items"][0]
        for k in ("goal", "verify", "delivery", "classification",
                  "completion_result"):
            self.assertIn(k, item)
        st, env = self._action("task", "list", {"view": "diagnostic"},
                               token=tok, session=sid)
        self.assertIn("age_seconds", env["result"]["items"][0])
        st, env = self._action("task", "list", {"view": "marks"},
                               token=tok, session=sid)
        for item in env["result"]["items"]:  # 仅非终态恰三键
            self.assertEqual(set(item),
                             {"id", "state", "owner_principal_id"})
        st, env = self._action("task", "list",
                               {"view": "board", "fields": ["id", "state"]},
                               token=tok, session=sid)
        out = env["result"]
        self.assertIn("buckets", out["summary"])  # board 不被裁剪
        for item in out["items"]:
            self.assertEqual(set(item), {"id", "state"})
        st, env = self._action("task", "list", {"repo": str(self.home.path)},
                               token=tok, session=sid)
        ids = {t["id"] for t in env["result"]["items"]}
        self.assertTrue({self.parent["id"], self.nested["id"]} <= ids)
        st, env = self._action("task", "list", {"view": "nope"},
                               token=tok, session=sid)
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))


class TestVisibility(_Base):
    def setUp(self):
        super().setUp()
        self.d_task = self._mk("dispatcher")  # dispatcher own＋闭包夹具
        self.nested = self._mk("worker",
                               self._nested_params(self.d_task["id"], 0))

    def test_worker_foreign_and_dispatcher_closure(self):  # Req: F328/F332
        st, env = self._action("task", "get",
                               {"task_id": self.d_task["id"]},
                               token=self.w_token, session="ses-tw")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # foreign get
        st, env = self._action("task", "get", {"task_id": "ag-nope"},
                               token=self.w_token, session="ses-tw")
        self.assertEqual((st, env["error"]["code"]), (404, "not_found"))
        st, env = self._action("task", "list", {}, token=self.w_token,
                               session="ses-tw")
        self.assertEqual({t["id"] for t in env["result"]["items"]},
                         {self.nested["id"]})  # worker 仅自见
        st, env = self._action("task", "list", {}, token=self.d_token,
                               session="ses-td")
        self.assertEqual({t["id"] for t in env["result"]["items"]},
                         {self.d_task["id"], self.nested["id"]})  # 闭包
        st, env = self._action("task", "list", {}, token=self.root_token)
        ids = {t["id"] for t in env["result"]["items"]}
        self.assertTrue({self.d_task["id"], self.nested["id"]} <= ids)


class TestHistoryDiff(_Base):
    def test_real_snapshots_read_only(self):  # Req: F331/F332
        tid = self._mk("root")["id"]
        tok, sid = self.root_token, None
        st, env = self._action("task", "update",
                               {"task_id": tid,
                                "patch": {"title": "second"},
                                "expected_version": 1},
                               token=tok, session=sid, operation_id="op-h1")
        self.assertEqual(st, 200, env)
        st, env = self._action("task", "history", {"task_id": tid},
                               token=tok, session=sid)  # 只读零 operation_id
        self.assertEqual(st, 200)
        versions = env["result"]["versions"]
        self.assertEqual([v["version"] for v in versions], [1, 2])
        self.assertIsNone(env["result"]["next_page_token"])
        blob = json.dumps(env)  # 零 token 明文（脱敏面）
        for raw in (self.root_token, self.w_token, self.f_token):
            self.assertNotIn(raw, blob)
        st, env = self._action("task", "history",
                               {"task_id": tid, "limit": 1},
                               token=tok, session=sid)
        self.assertEqual(([v["version"] for v in env["result"]["versions"]],
                          env["result"]["next_page_token"]), ([1], 1))
        st, env = self._action("task", "history",
                               {"task_id": tid, "cursor": 1},
                               token=tok, session=sid)
        self.assertEqual([v["version"] for v in env["result"]["versions"]],
                         [2])
        st, env = self._action("task", "history",
                               {"task_id": tid, "limit": 0},
                               token=tok, session=sid)
        self.assertEqual(st, 400)
        st, env = self._action("task", "diff",
                               {"task_id": tid, "from_version": 1,
                                "to_version": 2},
                               token=tok, session=sid)
        d = env["result"]["diff"]
        self.assertIn("--- v1", d)
        self.assertTrue(any(ln.startswith("+") and "second" in ln
                            for ln in d.splitlines()))
        st, env = self._action("task", "diff",
                               {"task_id": tid, "from_version": 2,
                                "to_version": 1},
                               token=tok, session=sid)
        self.assertEqual(st, 400)
        st, env = self._action("task", "diff",
                               {"task_id": tid, "from_version": 1,
                                "to_version": 99},
                               token=tok, session=sid)
        self.assertEqual((st, env["error"]["code"]), (404, "not_found"))


class TestCancel(_Base):
    def test_owner_cancel_idempotent_foreign_403(self):  # Req: F330/F332
        tid, ver = self._owned("root")
        st, env = self._action("task", "cancel",
                               {"task_id": tid, "expected_version": ver},
                               token=self.root_token, operation_id="op-c1")
        self.assertEqual((st, env["result"]["state"],
                          env["result"]["version"]),
                         (200, "cancelled", ver + 1))
        st, env = self._action("task", "cancel",
                               {"task_id": tid, "expected_version": ver + 1},
                               token=self.root_token, operation_id="op-c2")
        self.assertEqual((st, env["result"]["version"]), (200, ver + 1))
        st, env = self._action("task", "cancel",
                               {"task_id": tid, "expected_version": ver + 1},
                               token=self.f_token, session="ses-tf",
                               operation_id="op-c3")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # 非 root/owner
        tid2, ver2 = self._owned("worker")
        st, env = self._action("task", "cancel",
                               {"task_id": tid2, "expected_version": ver2},
                               token=self.w_token, session="ses-tw",
                               operation_id="op-c4")
        self.assertEqual((st, env["result"]["state"]), (200, "cancelled"))


class TestErrorsAndLegacy(_Base):
    def test_auth_and_request_id_echo(self):  # Req: F332
        st, env = self._action("task", "list", {})
        self.assertEqual((st, env["error"]["code"],
                          env["meta"]["request_id"]),
                         (401, "unauthenticated", "rq-1"))
        st, env = self._action("task", "list", {}, token="garbage")
        self.assertEqual(st, 401)
        st, env = self._action("task", "get", {}, token=self.root_token)
        self.assertEqual((st, env["error"]["code"],
                          env["meta"]["request_id"]),
                         (400, "invalid_argument", "rq-1"))  # 非法参数不 null
        st, env = self._action("task", "get", {"task_id": "x"},
                               token=self.root_token,
                               raw={"params": {"task_id": "x"}})
        self.assertEqual((st, env["meta"]["request_id"]), (400, None))

    def test_legacy_paths_404(self):  # Req: F332——v3 legacy 全 404
        for method, path in (("POST", "/task_create"),
                             ("POST", "/task_dispatch"),
                             ("POST", "/task_update"),
                             ("POST", "/task_cancel"),
                             ("POST", "/board"), ("POST", "/marks"),
                             ("POST", "/doctor"), ("GET", "/board")):
            st, env = self._call(method, path, {})
            self.assertEqual((st, env["error"]["code"]),
                             (404, "not_found"), path)

    def test_early_error_closes_connection(self):  # Req: F405——读体前
        # 早错误（404/坏 CL/越界）应答即断连：未读体不得污染 keep-alive
        # 下一请求（声明长度不可信，禁排空）；新连接上请求正常。
        # 本仓 handler 缺省 HTTP/1.0（每响应即断）——缺陷只在 keep-alive
        # 语境可见（F399 容器验收同场景），故仅本测试实例开 HTTP/1.1。
        self.server.RequestHandlerClass.protocol_version = "HTTP/1.1"
        body = json.dumps({"request_id": "rq-1", "params": {}}).encode()
        poisoned = [
            ("/api/v4/nope", {"Content-Length": str(len(body))},
             (404, "not_found", "无此资源: /api/v4/nope")),
            ("/api/v4/task/list", {"Content-Length": "1x2"},
             (400, "invalid_argument", "坏 Content-Length")),
            ("/api/v4/task/list",
             {"Content-Length": str(_MAX_BODY_BYTES + 1)},
             (400, "invalid_argument", "Content-Length 越界")),
        ]
        for path, extra, want in poisoned:
            conn = http.client.HTTPConnection(
                "127.0.0.1", self.server.server_address[1], timeout=10)
            self.addCleanup(conn.close)
            conn.request("POST", path, body=body, headers={
                "Authorization": "Bearer " + self.root_token, **extra})
            resp = conn.getresponse()
            env = json.loads(resp.read().decode())
            self.assertEqual((resp.status, env["error"]["code"],
                              env["error"]["message"]), want, path)
            with self.assertRaises((OSError, http.client.HTTPException),
                                   msg=path):  # 复用已断连即失败
                conn.request("POST", "/api/v4/task/list", body=body,
                             headers={"Authorization":
                                      "Bearer " + self.root_token,
                                      "Content-Length": str(len(body))})
                conn.getresponse()
            conn.close()
            conn = http.client.HTTPConnection(
                "127.0.0.1", self.server.server_address[1], timeout=10)
            self.addCleanup(conn.close)
            conn.request("POST", "/api/v4/task/list", body=body,
                         headers={"Authorization":
                                  "Bearer " + self.root_token,
                                  "Content-Length": str(len(body))})
            resp = conn.getresponse()
            env = json.loads(resp.read().decode())
            self.assertEqual((resp.status, env.get("ok")), (200, True), path)


if __name__ == "__main__":
    unittest.main()
