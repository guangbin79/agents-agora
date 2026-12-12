"""Req: F323 — 身份 API v4 HTTP 传输测试（信封/授权/目录/legacy 404）。

仅起测试服务器：统一信封＋request_id 回显、表驱动 ActionSpec 目录、
bearer＋X-Agora-Session-Id 鉴权（worker 首绑 pointer 自证/root delegated/
target root state_conflict）、scope 过滤零 token 明文、_token/_sid 入
params 400、legacy 路由 404。夹具复用 test_identity_bind._Base。
"""
import json
import pathlib
import unittest

from agorad.transport.http_v4 import IdentityHttpV4, make_test_server
from tests.v4.test_identity_bind import _Base as _BindBase

BOOT = "pr-root-bootstrap"
# (resource, action) → (mutation, telemetry)——目标目录形状
EXPECTED = {
    ("credential", "issue"): (True, False),
    ("credential", "get"): (False, False),
    ("credential", "list"): (False, False),
    ("credential", "rotate_root"): (True, False),
    ("session", "bind"): (True, False),
    ("session", "get"): (False, False),
    ("session", "list"): (False, False),
    ("session", "revoke"): (True, False),
    ("session", "heartbeat"): (False, True),
    ("system", "status"): (False, False),
}


class _Base(_BindBase):
    def setUp(self):
        super().setUp()
        self.app = IdentityHttpV4(self.svc, store=self.store,
                                  home=self.home.path)
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.root_token = self._token_of(self.svc.bootstrap_root())

    def _token_of(self, view) -> str:  # 兼容 view/dict 两形（覆盖父类）
        name = getattr(view, "token_file", None) or view["token_file"]
        return (self.home.path / name).read_text(encoding="utf-8")

    def _call(self, method, path, body=None, *, token=None, session=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if session:
            headers["X-Agora-Session-Id"] = session
        data = json.dumps(body).encode() if body is not None else None
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + path, data=data,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def _action(self, resource, action, params, *, token=None, session=None,
                request_id="rq-1", operation_id=None, raw=None):
        if raw is None:
            raw = {"request_id": request_id, "params": params}
            if operation_id is not None:
                raw["operation_id"] = operation_id
        return self._call("POST", f"/api/v4/{resource}/{action}", raw,
                          token=token, session=session)

    def _issue_dispatcher(self, pid="pr-d1", sid="ses-1", op="op-d"):
        st, env = self._action(
            "credential", "issue",
            {"role": "dispatcher", "principal_id": pid, "session_id": sid},
            token=self.root_token, operation_id=op)
        self.assertEqual(st, 200, env)
        return env["result"]

    def _bind_http(self, pid, sid, pointer_file, *, token=None, session=None,
                   op="op-b"):
        return self._action(
            "session", "bind",
            {"principal_id": pid, "session_id": sid,
             "expected_binding_version": 0, "pointer_file": pointer_file},
            token=token, session=session, operation_id=op)

    def _bound_dispatcher(self):
        view = self._issue_dispatcher()
        st, _ = self._bind_http("pr-d1", "ses-1", view["pointer_file"],
                                token=self.root_token, op="op-d1")
        self.assertEqual(st, 200)
        return self._token_of(view)


class TestCatalog(_Base):
    def test_catalog_public_complete_versioned(self):  # Req: F323
        st, doc = self._call("GET", "/api/v4/catalog")  # 公开：零 bearer
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED))
        for key, (mutation, telemetry) in EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"]),
                             (key[0], mutation, telemetry))
            self.assertTrue(a["roles"] and a["scope"], key)
            self.assertIn("properties", a["request_schema"])
        self.assertEqual(doc["catalog_version"], len(EXPECTED))
        from agorad.api import ActionSpec
        self.app.catalog.register(ActionSpec(resource="extra", action="probe",
                                             entry="extra", mutation=False,
                                             roles=("root",)))
        _, doc2 = self._call("GET", "/api/v4/catalog")
        self.assertEqual(doc2["catalog_version"],
                         doc["catalog_version"] + 1)
        self.assertNotEqual(doc2["content_hash"], doc["content_hash"])

    def test_routes_and_legacy_paths_404(self):  # Req: F323——路由均在 catalog
        for method, path, body in (("GET", "/health", None),
                                   ("GET", "/view", None),
                                   ("POST", "/cred_for_sid", {}),
                                   ("POST", "/v3/tools", {}),
                                   ("POST", "/api/v4/nope/nope", {}),
                                   ("POST", "/api/v4/credential/nope", {})):
            st, env = self._call(method, path, body)
            self.assertEqual((st, env["error"]["code"]),
                             (404, "not_found"), (method, path))

    def test_bad_content_length_rejected(self):  # Req: F323——B 册 F1 不钉线程
        import socket
        s = socket.create_connection(
            ("127.0.0.1", self.server.server_address[1]), timeout=5)
        s.sendall(b"POST /api/v4/system/status HTTP/1.0\r\n"
                  b"Content-Length: -1\r\n\r\n{}")
        data = s.recv(4096)
        s.close()
        self.assertIn(b"400", data.split(b"\r\n")[0])


class TestRootLifecycle(_Base):
    def test_issue_delegate_get_list_zero_token(self):  # Req: F323
        view = self._issue_dispatcher()  # 委派既有 pr-d1（root bearer）
        self.assertEqual(view["role"], "dispatcher")
        self.assertFalse({"token", "token_sha256"} & set(view))
        dispatcher_token = self._token_of(view)
        self.assertNotIn(dispatcher_token, json.dumps(view))
        st, env = self._action("credential", "get",
                               {"principal_id": "pr-d1",
                                "session_id": "ses-1"},
                               token=self.root_token)
        self.assertEqual(st, 200)
        meta = env["result"]
        self.assertEqual((meta["principal_id"], meta["role"]),
                         ("pr-d1", "dispatcher"))
        self.assertNotIn("token_sha256", meta)
        st, env = self._action("credential", "list", {},
                               token=self.root_token)
        self.assertEqual(st, 200)
        self.assertEqual({r["principal_id"]
                          for r in env["result"]["credentials"]},
                         {BOOT, "pr-d1"})
        st, env = self._action("credential", "list",
                               {"principal_id": "pr-d1"},
                               token=self.root_token)
        self.assertEqual(st, 200)
        self.assertEqual([r["principal_id"]
                          for r in env["result"]["credentials"]], ["pr-d1"])
        for p in pathlib.Path(self.home.state).rglob("*"):  # journal 零明文
            if p.is_file():
                self.assertNotIn(dispatcher_token.encode(), p.read_bytes(),
                                 f"journal 明文泄漏: {p}")

    def test_rotate_root_a_does_not_touch_b(self):  # Req: F323
        st, env = self._action("credential", "issue", {"role": "root"},
                               token=self.root_token, operation_id="op-rb")
        self.assertEqual(st, 200, env)
        b_token = self._token_of(env["result"])
        st, env = self._action("credential", "rotate_root", {},
                               token=self.root_token, operation_id="op-ra")
        self.assertEqual(st, 200, env)
        new_a = self._token_of(env["result"])
        st, _ = self._action("system", "status", {},
                             token=self.root_token)  # 旧 A 牌已轮换
        self.assertEqual(st, 401)
        for tok in (new_a, b_token):  # 新 A 与 B 均不受对方轮换影响
            st, _ = self._action("system", "status", {}, token=tok)
            self.assertEqual(st, 200)


class TestBindAuthorization(_Base):
    def test_worker_first_bind_heartbeat_rebind(self):  # Req: F323
        worker = self.svc.create_worker_identity("ag-9", "ses-w1")
        st, env = self._bind_http(worker.principal_id, "ses-w1",
                                  worker.pointer_file, op="op-w1")  # 零 bearer
        self.assertEqual(st, 200, env)
        self.assertTrue(env["result"]["active"])
        self.assertTrue(env["result"]["pointer_consumed"])
        token = self._token_of(worker)
        st, env = self._action("session", "heartbeat", {}, token=token,
                               session="ses-w1")
        self.assertEqual(st, 200, env)
        self.assertEqual(env["result"]["principal_id"], worker.principal_id)
        self.assertGreater(env["result"]["last_contact"], 0)
        self.sessions.alive_set = {"ses-w2"}  # 旧号已死、新号活
        out = self.svc.redispatch_worker_identity("ag-9", "ses-w2")
        st, _ = self._action("session", "heartbeat", {}, token=token,
                             session="ses-w1")
        self.assertEqual(st, 401)  # 换绑后旧 token 失效
        st, _ = self._action("session", "heartbeat", {},
                             token=self._token_of(out["credential"]),
                             session="ses-w2")
        self.assertEqual(st, 200)

    def test_dispatcher_first_bind_requires_root_bearer(self):  # Req: F323
        with self.store.uow():
            self.store.put_principal("pr-d2", "dispatcher")
        view = self._issue_dispatcher(pid="pr-d2", sid="ses-9", op="op-d2")
        st, env = self._bind_http("pr-d2", "ses-9", view["pointer_file"],
                                  op="op-b2")  # 零 bearer
        self.assertEqual((st, env["error"]["code"]),
                         (401, "unauthenticated"))
        worker = self.svc.create_worker_identity("ag-b", "ses-w1")
        self.sessions.alive_set = {"ses-w1"}
        self.svc.bind(worker.principal_id, "ses-w1", 0, worker.pointer_file,
                      worker.principal_id, "worker", "op-wb")
        st, env = self._bind_http("pr-d2", "ses-9", view["pointer_file"],
                                  token=self._token_of(worker),
                                  session="ses-w1", op="op-b3")  # 非 root
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))

    def test_root_delegated_bind_target_root_bad_pointer(self):  # Req: F323
        view = self._issue_dispatcher()  # pr-d1/ses-1
        st, env = self._bind_http("pr-d1", "ses-1", view["pointer_file"],
                                  token=self.root_token, op="op-d1")
        self.assertEqual(st, 200, env)  # root delegated：须有效 root bearer
        st, env = self._bind_http(BOOT, "ses-x",
                                  "bootstrap/x/credential.json",
                                  token=self.root_token, op="op-rb")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "state_conflict"))  # target root 一律冲突
        st, env = self._bind_http("pr-d1", "ses-2",
                                  "../escape/credential.json",
                                  token=self.root_token, op="op-bad")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))
        st, env = self._bind_http("pr-nope-x", "ses-z",
                                  "nope/credential.json", op="op-orc")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 缺席 principal 零
        # bearer 与 worker 坏 pointer 同流——不泄漏存在性预言机（C 册）


class TestScopeAndErrors(_Base):
    def test_nonroot_scope_and_escalation_403(self):  # Req: F323
        token = self._bound_dispatcher()
        kw = {"token": token, "session": "ses-1"}
        st, env = self._action("credential", "list", {}, **kw)
        self.assertEqual(st, 200)
        self.assertEqual({r["principal_id"]
                          for r in env["result"]["credentials"]}, {"pr-d1"})
        st, env = self._action("session", "get", {"principal_id": "pr-d1"},
                               **kw)
        self.assertEqual((st, env["result"]["session_id"]), (200, "ses-1"))
        forbidden = [  # (resource, action, params)——非 root 越权全 403
            ("credential", "list", {"principal_id": BOOT}),
            ("credential", "get", {"principal_id": BOOT,
                                   "session_id": None}),
            ("session", "get", {"principal_id": BOOT}),
            ("session", "list", {"principal_id": BOOT}),
            ("credential", "issue", {"role": "dispatcher"}),
            ("credential", "rotate_root", {}),
            ("session", "revoke", {"principal_id": BOOT}),
        ]
        for i, (resource, action, params) in enumerate(forbidden):
            mutation = EXPECTED[(resource, action)][0]
            st, env = self._action(resource, action, params,
                                   operation_id=f"op-x{i}" if mutation
                                   else None, **kw)
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), action)

    def test_missing_and_bad_token_401(self):  # Req: F323
        st, env = self._action("system", "status", {})
        self.assertEqual((st, env["error"]["code"]), (401, "unauthenticated"))
        self.assertEqual(env["meta"]["request_id"], "rq-1")  # request_id 不丢
        for token in (None, "garbage"):
            st, env = self._action("credential", "list", {}, token=token)
            self.assertEqual(st, 401)

    def test_envelope_validation_and_echo(self):  # Req: F323
        root = self.root_token
        cases = [  # (resource, action, params, kwargs, want_status, want_code)
            ("credential", "get", {"principal_id": "pr-d1",
                                   "session_id": "nope"},
             {"token": root, "request_id": "rq-404"}, 404, "not_found"),
            ("session", "bind", {"principal_id": "pr-d1",
                                 "session_id": "s",
                                 "expected_binding_version": "x",
                                 "pointer_file": "p"},
             {"token": root, "operation_id": "op-v"}, 400, "invalid_argument"),
            ("credential", "issue", {"role": "worker"},
             {"token": root, "operation_id": "op-wk"}, 400,
             "invalid_argument"),
            ("credential", "issue", {"role": "boss"},
             {"token": root, "operation_id": "op-w2"}, 400, None),
            ("system", "status", {"_token": "x"},
             {"token": root}, 400, "invalid_argument"),
            ("system", "status", {"_sid": "ses-x"}, {"token": root}, 400,
             None),
            ("credential", "rotate_root", {}, {"token": root}, 400, None),
        ]
        for resource, action, params, kw, want, want_code in cases:
            st, env = self._action(resource, action, params, **kw)
            self.assertEqual(st, want, (resource, action))
            if want_code:
                self.assertEqual(env["error"]["code"], want_code)
        st, env = self._action("credential", "get",
                               {"principal_id": "pr-d1",
                                "session_id": "nope"},
                               token=root, request_id="rq-404")
        self.assertEqual(env["meta"]["request_id"], "rq-404")  # 合法不丢
        st, env = self._action("system", "status", {"_token": "x"},
                               token=root)
        self.assertEqual(env["meta"]["request_id"], "rq-1")
        st, env = self._action("system", "status", {},  # 缺 request_id
                               raw={"params": {}}, token=root)
        self.assertEqual((st, env["meta"]["request_id"]),
                         (400, None))  # 解析失败 meta None

    def test_revoke_self_and_root(self):  # Req: F323
        worker = self.svc.create_worker_identity("ag-r", "ses-w1")
        st, _ = self._bind_http(worker.principal_id, "ses-w1",
                                worker.pointer_file, op="op-w1")
        self.assertEqual(st, 200)
        token = self._token_of(worker)
        st, env = self._action("session", "revoke",
                               {"principal_id": worker.principal_id,
                                "session_id": "ses-w1"},
                               token=token, session="ses-w1",
                               operation_id="op-rv")
        self.assertEqual((st, env["result"]["revoked"]), (200, True))
        st, _ = self._action("session", "heartbeat", {}, token=token,
                             session="ses-w1")
        self.assertEqual(st, 401)  # 撤销后 heartbeat 失效
        st, env = self._action("session", "revoke",
                               {"principal_id": worker.principal_id,
                                "session_id": "ses-w1"},
                               token=self.root_token, operation_id="op-rv2")
        self.assertEqual((st, env["result"]["revoked"]), (200, False))

    def test_status_shape_and_provider(self):  # Req: F323
        st, env = self._action("system", "status", {}, token=self.root_token)
        self.assertEqual(st, 200)
        r = env["result"]
        self.assertEqual((r["config_version"], r["review_mode"],
                          r["enforce_on"], r["health"], r["ok"],
                          r["api_version"], r["catalog_version"],
                          r["home"]),
                         (1, "verify_only", False, "ok", True, 4,
                          len(EXPECTED), str(self.home.path)))
        self.app.status_provider = lambda: {
            "config_version": 7, "review_mode": "enforce",
            "enforce_on": True, "health": "degraded"}
        st, env = self._action("system", "status", {},
                               token=self.root_token)
        self.assertEqual((env["result"]["config_version"],
                          env["result"]["enforce_on"],
                          env["result"]["health"]), (7, True, "degraded"))


if __name__ == "__main__":
    unittest.main()
