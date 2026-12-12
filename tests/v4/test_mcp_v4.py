"""Req: F323 — agora_mcp_v4 MCP 薄代理测试（stdio JSON-RPC）。

AGORAD_URL 注入（零 service.json 零生产）、initialize/tools/list/tools/call、
_meta.agora 带外鉴权剥离、structuredContent 完整信封、非对象 arguments
=-32602 保 id、未知 action 刷新 catalog 一次再报错、ERROR_MCP 映射一致、
不可达→-32000、无 sleep/无永久缓存。夹具复用 test_identity_transport._Base
（home/store/svc/app/test server 全套）。F324 增补：ERROR_MCP 8 码端到端
（conflict 仅表级）、timeout/unavailable 壳层映射 -32000、MCP 响应与
state 目录 journal 零 token 明文。
"""
import json
import os
import pathlib
import subprocess
import sys
import threading
import unittest

from tests.v4.test_identity_transport import BOOT, _Base as _HttpBase

MCP_PATH = (os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))) + "/agora_mcp_v4.py")
TOOLS = {"credential_issue", "credential_get", "credential_list",
         "credential_rotate_root", "session_bind", "session_get",
         "session_list", "session_revoke", "session_heartbeat",
         "system_status"}


class _McpProc:
    def __init__(self, p):
        self.p = p

    def rpc(self, method, params=None, mid=1):
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        assert line, "MCP 进程无响应: " + self.p.stderr.read()
        return json.loads(line)

    def call(self, name, arguments, mid=1):
        return self.rpc("tools/call",
                        {"name": name, "arguments": arguments}, mid=mid)

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        self.p.wait(timeout=10)


class TestMcp(_HttpBase):
    def setUp(self):
        super().setUp()
        self.catalog_calls = {"n": 0}
        orig = self.app.catalog_document

        def counted():
            self.catalog_calls["n"] += 1
            return orig()

        self.app.catalog_document = counted  # 目录拉取观测（刷新语义断言）
        self.mcp = self._spawn(self.base)
        self.addCleanup(self.mcp.close)

    def _spawn(self, url):
        env = dict(os.environ)
        env["AGORAD_URL"] = url
        return _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))


class TestInitializeAndTools(TestMcp):
    def test_initialize_and_tools_list(self):  # Req: F323
        out = self.mcp.rpc("initialize", {"protocolVersion": "2024-11-05"})
        self.assertEqual(out["jsonrpc"], "2.0")
        r = out["result"]
        self.assertEqual(r["protocolVersion"], "2024-11-05")
        self.assertIn("tools", r["capabilities"])
        self.assertEqual(r["serverInfo"]["name"], "agora-mcp-v4")
        before = self.catalog_calls["n"]
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(self.catalog_calls["n"], before + 1)  # 即拉即用
        self.assertEqual(set(tools), TOOLS)
        self.assertNotIn("sleep", json.dumps(tools))  # 无 sleep 工具
        self.assertIn("_meta", tools["system_status"]["inputSchema"]
                      ["properties"])  # 带外鉴权位声明
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual(st, 200)
        for name, spec in ((a["resource"] + "_" + a["action"], a)
                           for a in doc["actions"]):
            self.assertEqual(tools[name]["inputSchema"]["properties"]
                             .keys() & set(spec["request_schema"]
                                           .get("properties", {})),
                             set(spec["request_schema"]
                                 .get("properties", {})))  # schema 来自 catalog
        mark = self.catalog_calls["n"]
        self.mcp.rpc("tools/list")
        self.assertEqual(self.catalog_calls["n"], mark + 1)  # 无永久缓存


class TestToolsCall(TestMcp):
    def test_structured_content_and_meta_stripped(self):  # Req: F323
        out = self.mcp.call("system_status", {
            "_meta": {"agora": {"token": self.root_token}}})
        # _meta 若泄漏进业务 params 会被服务端严检拒（unknown key→400）——
        # 成功即自证剥离
        env = out["result"]["structuredContent"]
        self.assertEqual(env["ok"], True)
        self.assertIn("request_id", env["meta"])
        self.assertEqual((env["result"]["api_version"],
                          env["result"]["config_version"]), (4, 1))

    def test_error_mapping_covers_8_codes_end_to_end(self):  # Req: F323/F324 L1
        from agorad.api.errors import ERROR_MCP
        self.assertEqual(ERROR_MCP["conflict"], -32009)  # 表级（无动作路径）
        root = self.root_token
        with self.store.uow():  # 委派目标 principal 常备
            for pid in ("pr-vc", "pr-ic"):
                self.store.put_principal(pid, "dispatcher")
        # version_conflict 夹具：签发（指针未消费）→MCP 首绑 expected=1≠0；
        # idempotency 夹具：同 operation_id 首发成功在先（服务层直签）
        pointer = self.svc.issue_dispatcher(
            BOOT, "root", "pr-vc", "ses-vc", "op-vc0").pointer_file
        self.svc.issue_dispatcher(BOOT, "root", "pr-ic", "ses-ic1", "op-ic")
        dispatcher = self._bound_dispatcher()  # 非 root 持牌（unauthorized 面）
        orig = self.app.status_provider
        self.app.status_provider = lambda: 1 / 0  # internal 500 路径
        self.addCleanup(setattr, self.app, "status_provider", orig)
        cases = [  # (tool, arguments) → 期望 ERROR_MCP 映射码（8 码端到端）
            ("system_status", {"_meta": {"agora": {"token": "bad"}}},
             ERROR_MCP["unauthenticated"]),
            ("credential_get", {"_meta": {"agora": {"token": root}},
                                "principal_id": "pr-nope",
                                "session_id": None},
             ERROR_MCP["not_found"]),
            ("credential_issue", {"_meta": {"agora": {"token": root}},
                                  "role": "worker", "operation_id": "op-e1"},
             ERROR_MCP["invalid_argument"]),
            ("credential_issue", {"_meta": {"agora": {
                "token": dispatcher, "session_id": "ses-1"}},
                "role": "root", "operation_id": "op-e2"},
             ERROR_MCP["unauthorized"]),
            ("session_bind", {"_meta": {"agora": {"token": root}},
                              "principal_id": BOOT, "session_id": "ses-x",
                              "expected_binding_version": 0,
                              "pointer_file":
                                  "bootstrap/pr/none/credential.json",
                              "operation_id": "op-e3"},
             ERROR_MCP["state_conflict"]),
            ("session_bind", {"_meta": {"agora": {"token": root}},
                              "principal_id": "pr-vc",
                              "session_id": "ses-vc",
                              "expected_binding_version": 1,
                              "pointer_file": pointer,
                              "operation_id": "op-e4"},
             ERROR_MCP["version_conflict"]),
            ("credential_issue", {"_meta": {"agora": {"token": root}},
                                  "role": "dispatcher",
                                  "principal_id": "pr-ic",
                                  "session_id": "ses-ic2",
                                  "operation_id": "op-ic"},
             ERROR_MCP["idempotency_conflict"]),
            ("system_status", {"_meta": {"agora": {"token": root}}},
             ERROR_MCP["internal"]),
        ]
        frames = []
        for tool, args, want in cases:
            out = self.mcp.call(tool, args)
            self.assertEqual(out["error"]["code"], want, tool)
            frames.append(json.dumps(out))
            rid = (out["error"].get("data") or {}).get("meta", {}) \
                .get("request_id")  # MCP 错误仍保 request_id（契约 3）
            self.assertTrue(rid and rid.startswith("mcp-"), tool)
        self._assert_token_free(frames)  # 帧＋state 目录零 token（契约 1）

    def test_timeout_and_unavailable_map_32000(self):  # Req: F324——壳层映射
        import http.server

        class _Stub(http.server.BaseHTTPRequestHandler):
            code = "timeout"

            def log_message(self, *a):
                pass

            def _reply(self, status, obj):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # 最小 catalog：够 tools/call 找到工具
                self._reply(200, {"api_version": 4, "catalog_version": 1,
                                  "content_hash": "x",
                                  "actions": [{"resource": "system",
                                               "action": "status"}]})

            def do_POST(self):  # 服务端 timeout/unavailable 失败信封
                self._reply(408 if self.code == "timeout" else 503, {
                    "ok": False, "error": {"code": self.code, "message":
                    "预算内未完成", "details": {}}, "meta": {
                    "request_id": "rq-t", "replayed": False}})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        mcp = self._spawn(f"http://127.0.0.1:{server.server_address[1]}")
        self.addCleanup(mcp.close)
        mcp.rpc("initialize")
        for code in ("timeout", "unavailable"):
            _Stub.code = code
            out = mcp.call("system_status", {})
            self.assertEqual(out["error"]["code"], -32000, code)

    def _assert_token_free(self, frames):  # Req: F324——契约 1
        tokens = [p.read_bytes() for p in
                  pathlib.Path(self.home.path).rglob("credential.token")]
        self.assertGreaterEqual(len(tokens), 2)  # 扫描面非空
        for raw in tokens:
            for frame in frames:
                self.assertNotIn(raw, frame.encode())  # MCP 帧零明文
        for p in pathlib.Path(self.home.state).rglob("*"):  # state 目录
            if p.is_file():
                blob = p.read_bytes()
                for raw in tokens:
                    self.assertNotIn(raw, blob, f"journal 泄漏: {p}")

    def test_non_object_arguments_rejects_with_id(self):  # Req: F323
        out = self.mcp.call("system_status", "oops", mid="id-7")
        self.assertEqual((out["id"], out["error"]["code"]),
                         ("id-7", -32602))
        out = self.mcp.rpc("tools/call", {"name": "system_status"},
                           mid=42)  # arguments 缺席同档
        self.assertEqual((out["id"], out["error"]["code"]), (42, -32602))

    def test_unknown_tool_refreshes_catalog_once(self):  # Req: F323
        before = self.catalog_calls["n"]
        out = self.mcp.call("nope_tool", {})
        self.assertEqual(out["error"]["code"], -32602)
        self.assertEqual(self.catalog_calls["n"] - before, 2)  # 查一次＋刷新一次
        from agorad.api import ActionSpec
        self.app.catalog.register(ActionSpec(resource="extra",
                                             action="probe", entry="extra",
                                             mutation=False,
                                             roles=("root",)))
        out = self.mcp.call("extra_probe", {
            "_meta": {"agora": {"token": self.root_token}}})
        # 无 handler 的目录动作由服务端 404 → ERROR_MCP not_found
        self.assertEqual(out["error"]["code"], -32004)

    def test_mutation_flow_over_mcp(self):  # Req: F323
        out = self.mcp.call("credential_issue", {
            "_meta": {"agora": {"token": self.root_token}},
            "role": "dispatcher", "principal_id": "pr-d1",
            "session_id": "ses-1", "operation_id": "op-1"})
        pointer = out["result"]["structuredContent"]["result"]["pointer_file"]
        out = self.mcp.call("session_bind", {
            "_meta": {"agora": {"token": self.root_token}},
            "principal_id": "pr-d1", "session_id": "ses-1",
            "expected_binding_version": 0, "pointer_file": pointer,
            "operation_id": "op-2"})
        self.assertEqual(
            out["result"]["structuredContent"]["result"]["active"], True)
        self._assert_token_free([json.dumps(out)])  # 成功帧同扫

    def test_transport_failure_maps_32000(self):  # Req: F323
        mcp = self._spawn("http://127.0.0.1:1")  # 关闭端口：服务不可达
        self.addCleanup(mcp.close)
        mcp.rpc("initialize")
        out = mcp.call("system_status", {})
        self.assertEqual(out["error"]["code"], -32000)

    def test_catalog_failure_surfaces_not_empty(self):  # Req: F323——B 册 F2
        mcp = self._spawn(self.base + "/wrong")  # 目录 404 失败信封
        self.addCleanup(mcp.close)
        out = mcp.rpc("tools/list")
        self.assertEqual(out["error"]["code"], -32004)  # 映射单源非空工具集


if __name__ == "__main__":
    unittest.main()
