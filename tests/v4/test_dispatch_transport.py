"""Req: F382 — task.dispatch 公共路由传输契约＋join 代理真件穿通。

task.dispatch＝基类 TaskHttpV4 专用叠加表（entry=workflow、不入
_TASK_SPECS）：root 派发正例、worker-owner 派发正例、foreign worker 403；
expected_version/operation_id 必填；同 operation_id 重放返回同 run 且零
重复 assignment/run；键漂移 idempotency_conflict；dispatch=None
invalid_argument；MCP schema 含 task.dispatch（mutation 自动补必填
operation_id）。真件例：真 IdentityService 穿 _JoinUowStore＋stub
gitx/sessions 驱动 dispatch.start 至 run succeeded——证 join 代理下零
嵌套 UoW 崩溃（compose_v4 生产接线断言）。夹具复用 test_task_transport
._Base（dispatch 已接线）。
"""
import json
import os
import subprocess
import sys
import unittest
import urllib.error
import urllib.request

from agorad.transport.http_v4 import TaskHttpV4, make_test_server
from tests.v4.test_mcp_v4 import _McpProc
from tests.v4.test_task_transport import _Base

MCP_PATH = (os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))) + "/agora_mcp_v4.py")


def _post(base, path, body, token):
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + token},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


class TestDispatchRoute(_Base):
    def test_catalog_dispatch_overlay_spec(self):  # Req: F382
        doc = self.app.catalog_document()
        a = next(a for a in doc["actions"]
                 if (a["resource"], a["action"]) == ("task", "dispatch"))
        self.assertEqual(
            (a["entry"], a["mutation"], a["telemetry"], a["roles"],
             a["scope"]),
            ("workflow", True, False,
             ["root", "dispatcher", "worker"], "own"))
        self.assertEqual(a["request_schema"]["required"],
                         ["task_id", "expected_version"])
        self.assertEqual(a["request_schema"]["properties"]["task_id"],
                         {"type": "string"})
        self.assertEqual(
            a["request_schema"]["properties"]["expected_version"],
            {"type": "integer"})
        from agorad.transport import http_v4
        self.assertNotIn(  # overlay 表：_TASK_SPECS（builder 恒 entry=r）零改动
            ("task", "dispatch"),
            [(r, a) for r, a, *_ in http_v4._TASK_SPECS])

    def test_dispatch_none_invalid_argument(self):  # Req: F382
        app = TaskHttpV4(self.svc, self.tsvc, store=self.store,
                         home=self.home.path)  # dispatch 缺省 None
        server = make_test_server(app)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        st, env = _post(base, "/api/v4/task/dispatch",
                        {"request_id": "rq-1",
                         "params": {"task_id": "ag-x",
                                    "expected_version": 1}},
                        self.root_token)
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))


class TestPreregisterWorkerPrincipal(_Base):
    def test_dispatch_preregisters_worker_principal(self):  # Req: F403
        """F382 已知前置的生产接线（F403 contract 红转绿钉子）：首派零
        预置 principal——DispatchWorkflow 在 assign 前落户 worker
        principal（幂等），dispatch 全链 succeeded。"""
        tid, ver = self._owned("root")
        self.assertIsNone(self.store.get_principal(f"pr-worker-{tid}"))
        st, env = self._action("task", "dispatch",
                               {"task_id": tid, "expected_version": ver},
                               token=self.root_token,
                               operation_id="op-prereg-1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual(env["result"]["run"]["state"], "succeeded")
        self.assertEqual(
            self.store.get_principal(f"pr-worker-{tid}")["role"], "worker")


class _DispatchCalls:
    """dispatch 调用助手（assign 前置＋信封断言共用）。"""

    def _dispatch(self, tid, ver, *, token, session=None,
                  operation_id="op-dis"):
        self._ensure_worker(tid)  # assign 前置（F341 语义闸）
        return self._action("task", "dispatch",
                            {"task_id": tid, "expected_version": ver},
                            token=token, session=session,
                            operation_id=operation_id)


class TestDispatchTransport(_DispatchCalls, _Base):

    def test_root_dispatch_positive(self):  # Req: F382
        tid, ver = self._owned("root")
        st, env = self._dispatch(tid, ver, token=self.root_token,
                                 operation_id="op-dis-r")
        self.assertEqual((st, env["ok"]), (200, True), env)
        out = env["result"]
        self.assertEqual(set(out), {"task", "run"})  # complete 同款无 outcome
        self.assertEqual((out["task"]["id"], out["task"]["state"]),
                         (tid, "dispatched"))
        self.assertEqual(self.store.get_task_v4(tid)["version"], ver + 1)
        self.assertEqual((out["run"]["name"], out["run"]["state"],
                          out["run"]["task_id"]),
                         ("dispatch", "succeeded", tid))

    def test_worker_owner_dispatch_positive(self):  # Req: F382
        tid, ver = self._owned("worker")  # worker 直接 own（嵌套创建）
        st, env = self._dispatch(tid, ver, token=self.w_token,
                                 session="ses-tw", operation_id="op-dis-w")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual(env["result"]["task"]["state"], "dispatched")

    def test_foreign_worker_403(self):  # Req: F382——服务闸权威
        tid, ver = self._owned("root")
        st, env = self._dispatch(tid, ver, token=self.f_token,
                                 session="ses-tf", operation_id="op-dis-f")
        self.assertEqual((st, env["error"]["code"]), (403, "unauthorized"))
        self.assertEqual(self.store.get_task_v4(tid)["state"],
                         "todo")  # 闸在 assign 前，零状态改写

    def test_expected_version_and_operation_id_required(self):  # Req: F382
        tid, ver = self._owned("root")
        st, env = self._action("task", "dispatch", {"task_id": tid},
                               token=self.root_token,
                               operation_id="op-dis-m1")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 缺 expected_version
        st, env = self._action("task", "dispatch",
                               {"task_id": tid, "expected_version": ver},
                               token=self.root_token)  # 缺 operation_id
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # mutation 必带

    def test_replay_same_operation_returns_same_run(self):  # Req: F382
        tid, ver = self._owned("root")
        _, env = self._dispatch(tid, ver, token=self.root_token,
                                operation_id="op-rep")
        run_id = env["result"]["run"]["id"]
        st2, env2 = self._dispatch(tid, ver, token=self.root_token,
                                   operation_id="op-rep")  # 同 op 重放
        self.assertEqual((st2, env2["ok"]), (200, True), env2)
        self.assertEqual(env2["result"]["run"]["id"], run_id)  # 同 run
        runs = [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid]
        self.assertEqual(len(runs), 1)  # 零重复 run
        self.assertEqual(self.store.get_task_v4(tid)["version"], ver + 1)
        self.assertEqual(env2["result"]["task"]["state"], "dispatched")

    def test_key_drift_idempotency_conflict(self):  # Req: F382
        tid1, ver1 = self._owned("root")
        tid2, ver2 = self._owned("root")
        st, env = self._dispatch(tid1, ver1, token=self.root_token,
                                 operation_id="op-drift")
        self.assertEqual(st, 200, env)
        st2, env2 = self._dispatch(tid2, ver2, token=self.root_token,
                                   operation_id="op-drift")  # 同键异 task
        self.assertEqual((st2, env2["error"]["code"]),
                         (409, "idempotency_conflict"))


class TestDispatchJoinRealIdentity(_DispatchCalls, _Base):
    def test_real_identity_join_uow_run_succeeded(self):  # Req: F382
        """compose_v4 生产接线断言：真 IdentityService 穿 _JoinUowStore
        （_Base 已按 compose 同款接线）——effect uow 内 create_worker_
        identity/bind_pointer join 单事务，嵌套 UoW 即崩、成功即证。"""
        tid, ver = self._owned("root")
        st, env = self._dispatch(tid, ver, token=self.root_token,
                                 operation_id="op-join")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual(env["result"]["run"]["state"], "succeeded")
        pid = f"pr-worker-{tid}"
        binding = self.store.get_session_binding(pid)
        self.assertIsNotNone(binding)
        self.assertEqual((binding["session_id"], binding["active"]),
                         ("ses-d0", True))  # bind_pointer 已落账
        cred = self.store.credential_for_session(pid, binding["session_id"])
        self.assertIsNotNone(cred)  # issue_identity 同事务 live
        self.assertIsNone(cred.revoked_at_ms)
        runs = [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid]
        self.assertEqual([(r["name"], r["state"]) for r in runs],
                         [("dispatch", "succeeded")])


class TestDispatchMcpSchema(_Base):
    def test_mcp_tools_include_task_dispatch(self):  # Req: F382
        env = dict(os.environ)
        env["AGORAD_URL"] = self.base
        mcp = _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))
        self.addCleanup(mcp.close)
        mcp.rpc("initialize")
        tools = {t["name"]: t
                 for t in mcp.rpc("tools/list")["result"]["tools"]}
        self.assertIn("task_dispatch", tools)  # MCP schema 随 catalog 生成
        schema = tools["task_dispatch"]["inputSchema"]
        self.assertEqual(set(schema["required"]),
                         {"task_id", "expected_version",
                          "operation_id"})  # mutation 自动补必填
        self.assertEqual(schema["properties"]["expected_version"],
                         {"type": "integer"})


if __name__ == "__main__":
    unittest.main()
