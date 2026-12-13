"""Req: F343 — workflow get/list 只读可观测面＋WorkflowHttpV4 传输测试。

直接 store 夹具＋HTTP 面（WorkflowHttpV4 同代码路径覆盖 service 语义）：
get/list 字段与 run store 快照一致、pinned 旧/active 新 run 都可读、
scope 三级矩阵、缺席/foreign result=null、坏参数 invalid_argument、
keyset 分页＋过滤、catalog 叠加（TaskHttpV4 零改动）；MCP structured
Content 完整、foreign/缺席非 404。
"""
import os
import subprocess
import sys
import unittest

from agorad.model import TaskCreateSpec
from agorad.transport.http_v4 import (TaskHttpV4, WorkflowHttpV4,
                                      make_test_server)
from tests.v4.test_identity_transport import EXPECTED
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_message_transport import _HttpBase
from tests.v4.test_task_transport import TASK_EXPECTED
from agorad.application.workflow import WorkflowService

NOW = 1_700_000_000_000
ANY3 = ("root", "dispatcher", "worker")
WORKFLOW_EXPECTED = {
    ("workflow", "get"): (False, False, ANY3, "own"),
    ("workflow", "list"): (False, False, ANY3, "own"),
}


def _run(rid="wr-x", **kw):
    d = {"id": rid, "name": "dispatch", "workflow_version": 1,
         "version": 0, "state": "pending", "step": "start", "attempt": 1,
         "task_id": "ag-1", "created_at_ms": NOW, "updated_at_ms": NOW}
    d.update(kw)
    return d


class _WfHttpBase(_HttpBase):
    """message 面夹具（三方持牌＋同仓三 worker/task）上换装 WorkflowHttpV4。"""

    def setUp(self):
        super().setUp()
        self.app = WorkflowHttpV4(self.svc, self.tsvc,
                                  WorkflowService(self.store),
                                  store=self.store, home=self.home.path)
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def seed(self, rid, **kw):
        with self.store.uow():
            return self.store.put_workflow_run(_run(rid, **kw))

    def ids(self, actor, role, **kw):
        return [r["id"] for r in
                WorkflowService(self.store).list(actor, role, **kw)["items"]]


class TestWorkflowCatalog(_WfHttpBase):
    def test_catalog_overlay_task_face_unchanged(self):  # Req: F343
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED)
                         | set(WORKFLOW_EXPECTED))
        self.assertEqual(doc["catalog_version"], len(EXPECTED)
                         + len(TASK_EXPECTED) + len(WORKFLOW_EXPECTED))
        for key, (m, t, roles, scope) in WORKFLOW_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (key[0], m, t, list(roles), scope), key)
        base = TaskHttpV4(self.svc, self.tsvc, store=self.store,
                          home=self.home.path)  # 叠加非改写：task 面零变化
        bdoc = base.catalog_document()
        self.assertEqual({(a["resource"], a["action"])
                          for a in bdoc["actions"]},
                         set(EXPECTED) | set(TASK_EXPECTED))
        self.assertNotEqual(bdoc["catalog_version"], doc["catalog_version"])
        self.assertNotEqual(bdoc["content_hash"], doc["content_hash"])


class TestWorkflowRead(_WfHttpBase):
    def test_get_fields_and_pinned_versions(self):  # Req: F343
        t1 = self._task_of["ses-w1"].id
        row = self.seed("wr-a", task_id=t1)
        self.seed("wr-pin1", task_id=t1, workflow_version=1)  # 旧钉版 run
        self.seed("wr-pin2", task_id=t1, workflow_version=2)  # 新钉版 run
        st, env = self._action("workflow", "get", {"run_id": "wr-a"},
                               token=self.root_token)
        self.assertEqual((st, env["ok"], env["result"]), (200, True, row))
        for role in ("root", "dispatcher", "worker"):  # 正例恰 3 角色
            tok, sid = self._cred(role)
            st, env = self._action("workflow", "get", {"run_id": "wr-a"},
                                   token=tok, session=sid)
            self.assertEqual((st, env["ok"]), (200, True), role)
            st, env = self._action("workflow", "list", {}, token=tok,
                                   session=sid)  # 只读无需 operation_id
            self.assertEqual((st, env["ok"]), (200, True), role)
        st, env = self._action("workflow", "list", {"name": "dispatch"},
                               token=self.root_token)
        self.assertEqual([(r["id"], r["workflow_version"])
                          for r in env["result"]["items"]],
                         [("wr-a", 1), ("wr-pin1", 1),
                          ("wr-pin2", 2)])  # pinned 旧/active 新都可读
        st, env = self._action("workflow", "get", {"run_id": "wr-missing"},
                               token=self.root_token)
        self.assertEqual((st, env["ok"], env["result"]), (200, True, None))

    def test_scope_over_http(self):  # Req: F343
        t1 = self._task_of["ses-w1"].id
        t2 = self._task_of["ses-w2"].id
        self.seed("wr-s1", task_id=t1)   # w1 assignee／d own
        self.seed("wr-s2", task_id=t2)   # w2 assignee（w1 foreign）
        ta = self.tsvc.create(self.d_pid, "dispatcher", TaskCreateSpec(
            goal="g", execution={"after": [t1]}), "op-ta")
        self.seed("wr-ta", task_id=ta.id)  # after 闭包面
        ch = self.tsvc.create(self.repos["ses-w1"][0], "worker",
                              TaskCreateSpec(goal="g", execution={
                                  "parent_task_id": t1},
                                  verify={"cmd": "true"}),
                              "op-ch")  # worker 直接 own 子任务
        self.seed("wr-ch", task_id=ch.id)
        self.seed("wr-f", task_id="ag-absent")  # task 缺席 fail-closed
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        tok2, sid2 = self.repos["ses-w2"][1], "ses-w2"
        self.assertEqual(sorted(self.ids("pr-root", "root")),
                         ["wr-ch", "wr-f", "wr-s1", "wr-s2", "wr-ta"])
        self.assertEqual(sorted(self.ids(self.d_pid, "dispatcher")),
                         ["wr-ch", "wr-s1", "wr-s2", "wr-ta"])  # 闭包
        self.assertEqual(sorted(self.ids(self.repos["ses-w1"][0], "worker")),
                         ["wr-ch", "wr-s1"])  # assignee=self＋直接 own
        self.assertEqual(sorted(self.ids(self.repos["ses-w2"][0], "worker")),
                         ["wr-s2"])
        st, env = self._action("workflow", "list", {}, token=self.d2_token,
                               session="ses-md2")  # 无份 dispatcher 空集
        self.assertEqual((st, env["result"]["items"]), (200, []))
        for rid in ("wr-s2", "wr-f", "wr-missing"):  # foreign/缺席同形 null
            st, env = self._action("workflow", "get", {"run_id": rid},
                                   token=tok1, session=sid1)
            self.assertEqual((st, env["ok"], env["result"]),
                             (200, True, None))

    def test_keyset_pagination_and_filters(self):  # Req: F343
        t1 = self._task_of["ses-w1"].id
        for i in range(5):
            self.seed(f"wr-p{i}", task_id=t1)
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("workflow", "list", {"limit": 2},
                               token=tok1, session=sid1)
        self.assertEqual([r["id"] for r in env["result"]["items"]],
                         ["wr-p0", "wr-p1"])
        self.assertEqual(env["result"]["next_page_token"], "wr-p1")  # 末 id
        for token, want in (("wr-p1", ["wr-p2", "wr-p3"]),
                            ("wr-p3", ["wr-p4"])):
            st, env = self._action("workflow", "list",
                                   {"limit": 2, "page_token": token},
                                   token=tok1, session=sid1)
            self.assertEqual([r["id"] for r in env["result"]["items"]], want)
        self.assertIsNone(env["result"]["next_page_token"])  # 末页无 token
        self.seed("wr-q", task_id=t1, name="recovery", state="failed")
        st, env = self._action("workflow", "list", {"page_token": "wr-zz"},
                               token=tok1, session=sid1)  # 幽灵 token 空页
        self.assertEqual((st, env["result"]["items"]), (200, []))
        for kw, want in (({"name": "recovery"}, ["wr-q"]),
                         ({"state": "failed"}, ["wr-q"]),
                         ({"name": "recovery", "state": "failed"}, ["wr-q"])):
            st, env = self._action("workflow", "list", kw, token=tok1,
                                   session=sid1)
            self.assertEqual([r["id"] for r in env["result"]["items"]],
                             want, kw)

    def test_bad_params_invalid_argument(self):  # Req: F343
        self.seed("wr-bad", task_id=self._task_of["ses-w1"].id)
        bads = ({"run_id": ""}, {"run_id": 5}, {"state": "bogus"},
                {"state": 5}, {"name": "bogus"}, {"name": True},
                {"limit": 0}, {"limit": 51}, {"limit": True},
                {"page_token": 5}, {"page_token": ""}, {"unknown": "x"})
        for n, params in enumerate(bads):
            act = "get" if "run_id" in params else "list"
            st, env = self._action("workflow", act, params,
                                   token=self.root_token)
            self.assertEqual((st, env["error"]["code"]),
                             (400, "invalid_argument"), params)


class TestWorkflowMcp(_WfHttpBase):
    def setUp(self):
        super().setUp()
        self.seed("wr-mcp", task_id=self._task_of["ses-w1"].id)
        env = dict(os.environ, AGORAD_URL=self.base)
        self.mcp = _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))
        self.addCleanup(self.mcp.close)

    def test_tools_and_structured_content(self):  # Req: F343
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        for name in ("workflow_get", "workflow_list"):
            self.assertIn(name, tools)
        self.assertNotIn("operation_id",
                         tools["workflow_get"]["inputSchema"]["required"])
        out = self.mcp.call("workflow_get", {
            "run_id": "wr-mcp",
            "_meta": {"agora": {"token": self.root_token}}})
        sc = out["result"]["structuredContent"]
        self.assertEqual((sc["ok"], sc["result"]["id"]), (True, "wr-mcp"))
        self.assertTrue(sc["meta"]["request_id"])  # request_id 非 null
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        self.seed("wr-mcp-f", task_id=self._task_of["ses-w2"].id)
        for rid in ("wr-mcp-f", "wr-missing"):  # foreign/缺席非 404
            out = self.mcp.call("workflow_get", {
                "run_id": rid,
                "_meta": {"agora": {"token": tok1, "session_id": sid1}}})
            self.assertNotIn("error", out, rid)
            sc = out["result"]["structuredContent"]
            self.assertEqual((sc["ok"], sc["result"]), (True, None))
        out = self.mcp.call("workflow_list", {
            "_meta": {"agora": {"token": tok1, "session_id": sid1}}})
        sc = out["result"]["structuredContent"]
        self.assertEqual([r["id"] for r in sc["result"]["items"]], ["wr-mcp"])


if __name__ == "__main__":
    unittest.main()
