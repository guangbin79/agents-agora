"""Req: F343 — P2A 出口契约：跨层 workflow 契约与 catalog 驱动文档。

复用 F343 传输夹具（禁重复已覆盖场景）：v4-workflow.md 逐字再生＋静态
规范段＋负向 probe（workflow.probe 使文本变化且≠仓库文档、他面渲染零
混入）；identity/task/message 文档零改动；restart 后 HTTP 读同 run 最新
state/step/attempt；HTTP/MCP/journal token 零泄漏＋零 journal 写。
"""
import json
import os
import pathlib
import subprocess
import sys
import unittest

from agorad.api import ActionSpec, ApiCatalog
from agorad.api.catalog import (render_identity_markdown,
                                 render_message_markdown,
                                 render_task_markdown,
                                 render_workflow_markdown)
from agorad.application.identity import IdentityService
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.application.workflow import WorkflowService
from agorad.gitstore import GitStore
from agorad.transport.http_v4 import (MessageHttpV4, WorkflowHttpV4,
                                      make_test_server)
from tests import v3_harness as harness
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_workflow_transport import _WfHttpBase, _run

DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "api"


class TestWorkflowDoc(_WfHttpBase):
    def test_workflow_doc_regen_exact(self):  # Req: F343
        doc = self.app.catalog_document()
        self.assertEqual(
            render_workflow_markdown(doc),
            (DOCS / "v4-workflow.md").read_text(encoding="utf-8"))
        self.assertEqual(  # identity/task/message 文档零改动：子集投影再生
            render_identity_markdown(doc),
            (DOCS / "v4-identity.md").read_text(encoding="utf-8"))
        self.assertEqual(
            render_task_markdown(doc),
            (DOCS / "v4-task.md").read_text(encoding="utf-8"))
        mapp = MessageHttpV4(self.svc, self.tsvc,
                             MailboxService(self.store, self.ops),
                             store=self.store, home=self.home.path)
        self.assertEqual(
            render_message_markdown(mapp.catalog_document()),
            (DOCS / "v4-mailbox.md").read_text(encoding="utf-8"))

    def test_doc_static_semantics(self):  # Req: F343——静态规范段齐备
        text = (DOCS / "v4-workflow.md").read_text(encoding="utf-8")
        self.assertIn("catalog_version: 2", text)  # 子集投影
        for frag in ("pending→running",
                     "终态（succeeded/failed/cancelled）无出边",
                     "new_run 钉当时 active",  # 钉版规则
                     "恒按 pinned workflow_version 取 factory",
                     "不入 run 记录",  # effect/outbox 边界
                     "RecoverableEffectError", "UnrecoverableEffectError",
                     "dispatched→blocked",  # 失败状态
                     "result=null（不是 404",  # get 缺席/foreign 语义
                     "limit 1..50", "仍有余页时本页末 run id",
                     "assignee=self 或直接 own",  # scope
                     "零版本写入零 operation"):
            self.assertIn(frag, text, frag)

    def test_probe_workflow_face_dynamic(self):  # Req: F343——防静态模板
        repo = (DOCS / "v4-workflow.md").read_text(encoding="utf-8")
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="workflow", action="get",
                                entry="workflow", mutation=False,
                                roles=("root",)))
        cat.register(ActionSpec(resource="workflow", action="probe",
                                entry="workflow", mutation=False,
                                roles=("root",)))
        text = render_workflow_markdown(cat.catalog_document())
        self.assertIn("| workflow.probe |", text)
        self.assertNotEqual(text, repo)  # probe 使文本变化且≠仓库文档
        for other in (render_identity_markdown(cat.catalog_document()),
                      render_task_markdown(cat.catalog_document()),
                      render_message_markdown(cat.catalog_document())):
            self.assertNotIn("| workflow.", other)  # 零混入他面


class TestP2ARestart(_WfHttpBase):
    def _fresh_server(self):
        """同 home 重建 store/service/app/server（进程重启等价面）。"""
        store = GitStore(self.home.state)
        ops = OperationService(store)
        self.svc = IdentityService(store, ops, home=self.home.path,
                                   sessions=self.sessions)
        self.tsvc = TaskService(store, ops)
        self.app = WorkflowHttpV4(self.svc, self.tsvc,
                                  WorkflowService(store),
                                  store=store, home=self.home.path)
        server = make_test_server(self.app)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def test_restart_after_progress_latest_state(self):  # Req: F343
        t1 = self._task_of["ses-w1"].id
        with self.store.uow():  # dispatch 形版本链：pending→waiting→succeeded
            for state, step, attempt in (("pending", "start", 1),
                                         ("waiting", "create_session", 1),
                                         ("succeeded", "wake", 2)):
                self.store.put_workflow_run(_run("wr-cp", task_id=t1,
                                                 state=state, step=step,
                                                 attempt=attempt))
        self.seed("wr-cp-old", task_id=t1, workflow_version=1)  # 钉版旧 run
        self._fresh_server()  # restart：重连后读同 run 最新快照
        st, env = self._action("workflow", "get", {"run_id": "wr-cp"},
                               token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual((env["result"]["state"], env["result"]["step"],
                          env["result"]["attempt"]),
                         ("succeeded", "wake", 2))
        st, env = self._action("workflow", "get", {"run_id": "wr-cp-old"},
                               token=self.root_token)
        self.assertEqual(env["result"]["workflow_version"], 1)


class TestP2ATokenHygiene(_WfHttpBase):
    def test_http_mcp_journal_zero_token(self):  # Req: F343
        t1 = self._task_of["ses-w1"].id
        self.seed("wr-zt", task_id=t1)
        before = harness.GitJournalObserver(self.home.state).paths()
        responses = []
        for role in ("root", "dispatcher", "worker"):
            tok, sid = self._cred(role)
            for act, params in (("get", {"run_id": "wr-zt"}), ("list", {})):
                st, env = self._action("workflow", act, params, token=tok,
                                       session=sid)  # 只读零 journal 写
                self.assertEqual((st, env["ok"]), (200, True), (role, act))
                responses.append((f"{act}:{role}", json.dumps(env)))
        self.assertEqual(harness.GitJournalObserver(
            self.home.state).paths(), before)
        mcp = _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=dict(os.environ, AGORAD_URL=self.base),
            cwd=os.path.dirname(MCP_PATH)))
        self.addCleanup(mcp.close)
        out = mcp.call("workflow_list", {
            "_meta": {"agora": {"token": self.d_token,
                                "session_id": "ses-md"}}})
        self.assertTrue(out["result"]["structuredContent"]["ok"])
        responses.append(("mcp:list", json.dumps(out)))
        tokens = [p.read_bytes() for p in
                  pathlib.Path(self.home.path).rglob("credential.token")]
        self.assertGreater(len(tokens), 5)  # 扫描面非空
        for raw in tokens:
            for label, text in responses:
                self.assertNotIn(raw, text.encode(), label)  # 响应零明文
        for p in pathlib.Path(self.home.state).rglob("*"):
            if p.is_file():  # journal blob 零 token 明文
                blob = p.read_bytes()
                for raw in tokens:
                    self.assertNotIn(raw, blob, f"journal 泄漏: {p}")


if __name__ == "__main__":
    unittest.main()
