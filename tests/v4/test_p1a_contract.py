"""Req: F332/F382 — P1A 出口契约：catalog 合流（identity∪task 恰 19、
dispatch 叠加入册）、文档分流（两仓文档逐字再生、渲染器资源互斥、probe
归属目标面、版本/hash 随新动作变化）、MCP 通用代理（无 task 特判/第二
路由/第二错误表、tools/list 完整、structuredContent 端到端）。"""
import os
import pathlib
import subprocess
import sys
import unittest

from agorad.api.catalog import (render_identity_markdown,
                                render_task_markdown)
from tests.v4.test_identity_transport import EXPECTED
from tests.v4.test_mcp_v4 import _McpProc
from tests.v4.test_task_transport import TASK_EXPECTED, _Base

MCP_PATH = (os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))) + "/agora_mcp_v4.py")
DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "api"
TASK_TOOLS = {r + "_" + a for r, a in TASK_EXPECTED}
ALL_TOOLS = {r + "_" + a for r, a in list(EXPECTED) + list(TASK_EXPECTED)}


class TestP1aContract(_Base):
    def test_merged_catalog_exact_with_dispatch(self):  # Req: F382（取代 F332「dispatch 不入面」边界——正向入册）
        doc = self.app.catalog_document()
        got = {(a["resource"], a["action"]) for a in doc["actions"]}
        self.assertEqual(got, set(EXPECTED) | set(TASK_EXPECTED))
        self.assertEqual(len(got), 19)  # 10 身份＋task8＋dispatch
        self.assertIn(("task", "dispatch"), got)

    def test_doc_split_regen_exact(self):  # Req: F332——两仓文档逐字再生
        doc = self.app.catalog_document()
        identity = render_identity_markdown(doc)
        task = render_task_markdown(doc)
        self.assertEqual(identity,
                         (DOCS / "v4-identity.md").read_text(encoding="utf-8"))
        self.assertEqual(task,
                         (DOCS / "v4-task.md").read_text(encoding="utf-8"))
        for ln in identity.splitlines():  # identity 渲染器仅身份资源
            if ln.startswith("| "):
                self.assertFalse(ln.split("|")[1].strip().startswith("task."),
                                 ln)
        for res in ("credential", "session", "system"):  # task 渲染器仅 task
            self.assertNotIn(f"| {res}.", task)

    def test_probe_scoped_to_face_resource(self):  # Req: F332——防静态模板
        from agorad.api import ActionSpec, ApiCatalog

        def cat_with(resource, action):
            cat = ApiCatalog()
            cat.register(ActionSpec(resource=resource, action=action,
                                    entry=resource, mutation=False,
                                    roles=("root",)))
            return render_identity_markdown(cat.catalog_document()), \
                render_task_markdown(cat.catalog_document())

        identity, task = cat_with("task", "probe")  # 负向 probe 归属目标面
        self.assertIn("| task.probe |", task)
        self.assertNotIn("| task.probe |", identity)
        self.assertNotEqual(task, (DOCS / "v4-task.md").read_text("utf-8"))
        identity, task = cat_with("credential", "probe")
        self.assertIn("| credential.probe |", identity)
        self.assertNotIn("| credential.probe |", task)
        self.assertNotEqual(identity, (DOCS
                                       / "v4-identity.md").read_text("utf-8"))
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="task", action="probe", entry="t",
                                mutation=False, roles=("root",)))
        first = render_task_markdown(cat.catalog_document())
        cat.register(ActionSpec(resource="task", action="pong", entry="t",
                                mutation=False, roles=("root",)))
        self.assertNotEqual(render_task_markdown(cat.catalog_document()),
                            first)  # 注册即变文

    def test_version_hash_moved_with_task_actions(self):  # Req: F332
        doc = self.app.catalog_document()
        identity = (DOCS / "v4-identity.md").read_text(encoding="utf-8")
        self.assertEqual(doc["catalog_version"], 19)  # 10 身份＋8 task＋dispatch
        self.assertIn("catalog_version: 10", identity)  # identity 冻结子集版
        old = next(ln for ln in identity.splitlines()
                   if ln.startswith("- content_hash"))
        self.assertNotEqual(doc["content_hash"], old.split(": ")[1])

    def test_mcp_proxy_generic_single_face(self):  # Req: F332
        src = pathlib.Path(MCP_PATH).read_text(encoding="utf-8")
        for word in ("task", "credential"):  # 无 task 特判（零资源词）
            self.assertNotIn(word, src)
        self.assertEqual(src.count("/api/v4/"), 2)  # catalog＋通用模板＝无第二路由
        self.assertIn("from agorad.api.errors import ERROR_MCP", src)
        self.assertNotIn("-32009", src)  # 无第二错误表（壳仅 -32000 传输层）

    def test_mcp_task_tools_and_call_end_to_end(self):  # Req: F332
        env = dict(os.environ)
        env["AGORAD_URL"] = self.base
        mcp = _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))
        self.addCleanup(mcp.close)
        mcp.rpc("initialize")
        tools = {t["name"] for t in mcp.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(tools, ALL_TOOLS)
        self.assertTrue(TASK_TOOLS <= tools)  # tools/list 完整
        params = {"goal": "mcp-goal", "title": "mcp-t",
                  "execution": {"model": "prov/m",
                                "project_dir": str(self.home.path),
                                "harness": "opencode"},
                  "verify": {"cmd": "true"},
                  "delivery": {"deliverable": "managed"}}
        out = mcp.call("task_create", {"_meta": {"agora": {
            "token": self.root_token}}, "operation_id": "op-mcp-1", **params})
        env1 = out["result"]["structuredContent"]
        self.assertEqual((env1["ok"], env1["result"]["goal"]), (True,
                                                                "mcp-goal"))
        tid = env1["result"]["id"]
        out = mcp.call("task_get", {"_meta": {"agora": {
            "token": self.root_token}}, "task_id": tid})
        self.assertEqual(out["result"]["structuredContent"]["result"]["id"],
                         tid)
        out = mcp.call("task_get", {"_meta": {"agora": {
            "token": self.root_token}}, "task_id": "ag-nope"})
        self.assertEqual(out["error"]["code"], -32004)  # ERROR_MCP 单源映射
        out = mcp.call("task_dispatch", {"_meta": {"agora": {
            "token": self.root_token}}})
        self.assertEqual(out["error"]["code"], -32602)  # 缺必填（schema 严检）


if __name__ == "__main__":
    unittest.main()
