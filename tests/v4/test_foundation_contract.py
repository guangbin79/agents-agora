"""Req: F324 — P0-8 跨层契约硬化测试：restart/并发一次效果/rotate 隔离/
owner-cursor 不被扰动/request_id 永不 null/token 零泄漏/catalog 驱动
正例矩阵/文档生成探针/Task7 M1·L2。MCP 侧增补在 test_mcp_v4.py；
夹具复用 test_identity_transport._Base。
"""
import json
import pathlib
import threading
import unittest
from types import SimpleNamespace

from agorad.api.catalog import render_identity_markdown
from agorad.api.errors import ERROR_HTTP, ERROR_MCP
from agorad.application.identity import IdentityService
from agorad.application.operation import OperationService
from agorad.gitstore import GitStore
from agorad.transport.http_v4 import IdentityHttpV4, make_test_server
from tests.v4.test_identity_transport import EXPECTED, _Base

BOOT = "pr-root-bootstrap"
DOC = (pathlib.Path(__file__).resolve().parents[2] / "docs" / "api"
       / "v4-identity.md")
_SESS = {"root": None, "dispatcher": "ses-md", "worker": "ses-mw"}


class TestFoundationContract(_Base):
    def setUp(self):
        super().setUp()
        self._n = 0
        with self.store.uow():  # 委派目标 principal 常备
            for pid in ("pr-md", "pr-rb", "pr-sb",
                        "pr-cc", "pr-oc", "pr-rs"):
                self.store.put_principal(pid, "dispatcher")
        v = self._issue_dispatcher(pid="pr-md", sid="ses-md", op="op-fd")
        self.svc.bind("pr-md", "ses-md", 0, v["pointer_file"], BOOT, "root",
                      "op-fdb")  # 夹具服务层直绑（失败即抛）
        self.token_d = self._token_of(v)
        w = self.svc.create_worker_identity("ag-fc", "ses-mw")
        self.svc.bind(w.principal_id, "ses-mw", 0, w.pointer_file,
                      w.principal_id, "worker", "op-fwb")  # worker 首绑
        self.token_w, self.worker_pid = self._token_of(w), w.principal_id
        v = self._issue_dispatcher(pid="pr-sb", sid="ses-sb", op="op-fsb")
        self.token_sb, self.ptr_sb, self.sb_view = (
            self._token_of(v), v["pointer_file"], v)
        self.svc.bind("pr-sb", "ses-sb", 0, v["pointer_file"], BOOT, "root",
                      "op-fsbb")  # 已绑 v1
        self.ptr_rb = self._issue_dispatcher(
            pid="pr-rb", sid="ses-rb", op="op-frb")["pointer_file"]

    def _tok(self, role):
        return {"root": self.root_token, "dispatcher": self.token_d,
                "worker": self.token_w}[role]

    def _positive(self, key, role):
        """→(params, token, session, operation_id)；破坏性正例用一次性
        principal，防污染常备夹具。"""
        self._n += 1
        op = f"op-m{self._n}"
        if key == ("credential", "get"):
            pid, sid = {"root": (BOOT, None),
                        "dispatcher": ("pr-md", "ses-md"),
                        "worker": (self.worker_pid, "ses-mw")}[role]
            return ({"principal_id": pid, "session_id": sid},
                    self._tok(role), sid, op)
        if key == ("credential", "issue"):  # 仅 root：生成式签发
            return ({"role": "dispatcher",
                     "session_id": f"ses-ix{self._n}"},
                    self.root_token, None, op)
        if key in (("credential", "list"), ("system", "status")):
            return {}, self._tok(role), _SESS[role], op
        if key == ("credential", "rotate_root"):  # B 先签发——A 轮换不伤 B
            st, env = self._action("credential", "issue", {"role": "root"},
                                   token=self.root_token,
                                   operation_id=f"{op}b")
            self.assertEqual(st, 200, env)
            self.root_a_old, self.root_b = (self.root_token,
                                            self._token_of(env["result"]))
            return {}, self.root_token, None, op
        if key == ("session", "bind"):
            if role == "root":  # root 签发→root 代绑（delegated）
                return ({"principal_id": "pr-rb", "session_id": "ses-rb",
                         "expected_binding_version": 0,
                         "pointer_file": self.ptr_rb},
                        self.root_token, None, op)
            if role == "dispatcher":  # 持牌自绑多步夹具：root 签发→已绑 v1→
                # 持牌自绑同目标（authenticate 须活性绑定在案，幂等重绑）
                self.sessions.alive_set = {"ses-sb"}
                self._recraft_pointer(SimpleNamespace(**self.sb_view))
                return ({"principal_id": "pr-sb", "session_id": "ses-sb",
                         "expected_binding_version": 1,
                         "pointer_file": self.ptr_sb},
                        self.token_sb, "ses-sb", op)
            w = self.svc.create_worker_identity(f"ag-m{self._n}", "ses-wb")
            return ({"principal_id": w.principal_id, "session_id": "ses-wb",
                     "expected_binding_version": 0,
                     "pointer_file": w.pointer_file}, None, None, op)
        if key == ("session", "get"):
            pid = {"root": "pr-md", "dispatcher": "pr-md",
                   "worker": self.worker_pid}[role]
            return ({"principal_id": pid}, self._tok(role), _SESS[role], op)
        if key == ("session", "revoke"):  # root 撤他人；本人自撤
            if role == "root":
                return ({"principal_id": "pr-rb", "session_id": "ses-rb"},
                        self.root_token, None, op)
            if role == "dispatcher":
                return ({"principal_id": "pr-sb", "session_id": "ses-sb"},
                        self.token_sb, "ses-sb", op)
            # worker 自撤用一次性 principal（撤后 token 死，防污末位 status）
            w = self.svc.create_worker_identity(f"ag-rv{self._n}", "ses-wv")
            st, _ = self._bind_http(w.principal_id, "ses-wv", w.pointer_file,
                                    op=f"{op}v")
            self.assertEqual(st, 200)
            return ({"principal_id": w.principal_id, "session_id": "ses-wv"},
                    self._token_of(w), "ses-wv", op)
        return {}, self._tok(role), _SESS[role], op  # list/heartbeat

    def _matrix(self):
        """catalog 驱动：每动作×spec.roles 一正例（HTTP 200＋ok=true）。"""
        responses = []
        doc = self.app.catalog_document()
        self.assertEqual({(a["resource"], a["action"])
                          for a in doc["actions"]}, set(EXPECTED))
        for a in doc["actions"]:
            key = (a["resource"], a["action"])
            for role in a["roles"]:
                params, token, session, op = self._positive(key, role)
                st, env = self._action(*key, params, token=token,
                                       session=session,
                                       request_id=f"rq-{role}",
                                       operation_id=op)
                self.assertEqual(st, 200, (key, role, env))
                self.assertEqual(env["ok"], True, (key, role))
                responses.append((f"{key[0]}.{key[1]}:{role}",
                                  json.dumps(env, ensure_ascii=False)))
                if key == ("credential", "rotate_root"):  # 契约 1：不伤 B
                    self.root_token = self._token_of(env["result"])
                    self.assertEqual(self._action("system", "status", {},
                                        token=self.root_a_old)[0], 401)
                    self.assertEqual(self._action("system", "status", {},
                                         token=self.root_b)[0], 200)
        return responses

    def test_token_never_in_responses_or_journal(self):  # Req: F324
        responses = self._matrix()
        self.assertEqual(len(responses), 26)  # 10 动作×roles 全正例（契约 2）
        tokens = [p.read_bytes() for p in
                  pathlib.Path(self.home.path).rglob("credential.token")]
        self.assertGreater(len(tokens), 5)  # 扫描面非空（全量 token 文件）
        for raw in tokens:
            for label, text in responses:
                self.assertNotIn(raw, text.encode(), label)  # 响应零明文
        for p in pathlib.Path(self.home.state).rglob("*"):  # state 目录
            if p.is_file():  # 不扫 home 全树——token 文件合法存在
                blob = p.read_bytes()
                for raw in tokens:
                    self.assertNotIn(raw, blob, f"journal 泄漏: {p}")

    def test_restart_after_bind(self):  # Req: F324——重启后凭据/绑定/重放存续
        v = self._issue_dispatcher(pid="pr-rs", sid="ses-rs", op="op-rs")
        st, _ = self._bind_http("pr-rs", "ses-rs", v["pointer_file"],
                                token=self.root_token, op="op-rsb")
        self.assertEqual(st, 200)
        token = self._token_of(v)
        store2 = GitStore(self.home.state)
        svc2 = IdentityService(store2, OperationService(store2),
                               home=self.home.path, sessions=self.sessions)
        server2 = make_test_server(IdentityHttpV4(
            svc2, store=store2, home=self.home.path))
        self.addCleanup(server2.shutdown)
        self.addCleanup(server2.server_close)
        old_base, self.base = self.base, (
            f"http://127.0.0.1:{server2.server_address[1]}")
        try:
            st, env = self._action("system", "status", {}, token=token,
                                   session="ses-rs")
            self.assertEqual(st, 200, env)  # 凭据跨重启认证
            st, env = self._bind_http("pr-rs", "ses-rs", v["pointer_file"],
                                      token=self.root_token, op="op-rsb")
            # 跨重启重放：返首记账面结果（信封 replayed 恒 False——重放
            # 语义在 operation 层，指针缺席自证零文件读）
            self.assertFalse((self.home.path / v["pointer_file"]).exists())
            self.assertEqual((st, env["result"]["pointer_consumed"],
                              env["result"]["version"]), (200, False, 1))
        finally:
            self.base = old_base

    def test_concurrent_same_operation_single_effect(self):  # Req: F324
        v = self._issue_dispatcher(pid="pr-cc", sid="ses-cc", op="op-cc")
        results = []

        def fire():
            results.append(self._bind_http("pr-cc", "ses-cc",
                                           v["pointer_file"],
                                           token=self.root_token,
                                           op="op-ccb"))

        threads = [threading.Thread(target=fire) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([st for st, _ in results], [200, 200])  # 双 200
        self.assertEqual(
            sorted(env["result"]["pointer_consumed"] for _, env in results),
            [False, True])  # 恰一次消费（一次效果；重放返首记账面）
        self.assertEqual(
            self.store.get_session_binding("pr-cc")["version"], 1)

    def test_delegated_dispatcher_owner_cursor_preserved(self):  # Req: F324
        # owner＝principal 角色语义＋绑定归属；cursor＝mail cursor 记账——
        # v4 身份操作（bind/rotate）不得扰动同 store 的这两类账面
        v = self._issue_dispatcher(pid="pr-oc", sid="ses-oc", op="op-oc")
        with self.store.uow():
            self.store.upsert_cursor("ses-oc", 12345)
        self.assertEqual(self._bind_http("pr-oc", "ses-oc",
                                         v["pointer_file"],
                                         token=self.root_token,
                                         op="op-ocb")[0], 200)
        self.assertEqual(self._action("credential", "rotate_root", {},
                                      token=self.root_token,
                                      operation_id="op-ocr")[0], 200)
        self.assertEqual(self.store.get_cursor("ses-oc").last_read_ms,
                         12345)  # cursor 未被身份操作扰动
        self.assertEqual(self.store.get_principal("pr-oc")["role"],
                         "dispatcher")  # owner 角色语义不变
        b = self.store.get_session_binding("pr-oc")  # 绑定归属本人
        self.assertEqual((b["principal_id"], b["session_id"], b["active"],
                          b["version"]), ("pr-oc", "ses-oc", True, 1))

    def test_request_id_preserved_across_layers(self):  # Req: F324——契约 3
        # 参数/协议/业务拒绝的回显已由 F323 envelope 测试覆盖，此处补
        # internal 500 路径（合法 request_id 永不 null 的兜底面）
        orig = self.app.status_provider
        self.app.status_provider = lambda: 1 / 0
        try:
            st, env = self._action("system", "status", {},
                                   token=self.root_token,
                                   request_id="rq-500")
            self.assertEqual((st, env["ok"], env["meta"]["request_id"]),
                             (500, False, "rq-500"))
        finally:
            self.app.status_provider = orig

    def test_absent_principal_bad_pointer_400_not_404(self):  # Req: F324/M1
        st, env = self._bind_http("pr-absent", "ses-x",
                                  "bootstrap/x/credential.json", op="op-m1a")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 坏 pointer 400 非 404
        w = self.svc.create_worker_identity("ag-m1", "ses-m1")
        st2, env2 = self._bind_http(w.principal_id, "ses-m1",
                                    "bootstrap/y/credential.json",
                                    op="op-m1b")
        self.assertEqual((st2, env2["error"]["code"]),
                         (st, env["error"]["code"]))  # 与 worker 同流

    def test_issue_root_session_id_gate(self):  # Req: F324/L2
        root = self.root_token
        st, env = self._action("credential", "issue",
                               {"role": "root", "session_id": "ses-x"},
                               token=root, operation_id="op-l2a")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 非 null 明确拒
        st, env = self._action("credential", "issue",
                               {"role": "root", "session_id": None},
                               token=root, operation_id="op-l2b")
        self.assertEqual((st, env["result"]["session_id"]), (200, None))
        st, env = self._action("credential", "issue",  # dispatcher 非空必填
                               {"role": "dispatcher",
                                "principal_id": "pr-l2", "session_id": ""},
                               token=root, operation_id="op-l2c")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))

    def test_identity_doc_generated_from_catalog(self):  # Req: F324
        doc = self.app.catalog_document()
        text = render_identity_markdown(doc)
        self.assertEqual(text, DOC.read_text(encoding="utf-8"))  # 文件＝输出
        for a in doc["actions"]:  # 逐项：动作行 roles/scope/versioned/必填
            row = next(ln for ln in text.splitlines()
                       if ln.startswith(f"| {a['resource']}.{a['action']} |"))
            for frag in (f"| {', '.join(a['roles'])} |", f"| {a['scope']} |",
                         f"| {a['entry']} |", str(a["mutation"]),
                         f"| {a['versioned']} |",
                         "operation_id 必填" if a["mutation"] else "可省"):
                self.assertIn(frag, row, a["action"])
            for k in a["request_schema"].get("required", ()):
                self.assertIn(f"{k}:", row, a["action"])  # 必填参数在表行内
        for code, status in ERROR_HTTP.items():  # 错误映射逐码（双表合一）
            self.assertIn(f"| {code} | {status} | "
                          f"{ERROR_MCP.get(code, '-32000（MCP 壳）')} |", text)
        for head in ("## 版本", "## 信封", "## 动作表", "## 错误映射",
                     "## pointer/token 生命周期", "api_version: 4",
                     f"catalog_version: {doc['catalog_version']}"):
            self.assertIn(head, text)  # 六大节齐备

    def test_doc_generator_negative_probe(self):  # Req: F324/F332——资源分流
        from agorad.api import ActionSpec, ApiCatalog
        base = render_identity_markdown(self.app.catalog_document())
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="credential", action="probe",
                                entry="credential", mutation=False,
                                roles=("root",)))
        text = render_identity_markdown(cat.catalog_document())
        self.assertIn("| credential.probe |", text)
        self.assertNotIn("credential.get", text)  # 目录驱动非全量模板
        self.assertNotEqual(text, base)  # 换目录文本必变
        self.assertNotEqual(text, DOC.read_text(encoding="utf-8"))  # ≠仓文档
        cat.register(ActionSpec(resource="credential", action="pong",
                                entry="credential", mutation=False,
                                roles=("root",)))
        self.assertNotEqual(render_identity_markdown(cat.catalog_document()),
                            text)  # 注册即变文


if __name__ == "__main__":
    unittest.main()
