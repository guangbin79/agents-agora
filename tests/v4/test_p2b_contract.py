"""Req: F359/F382 — P2B 出口契约：36 动作终态目录＋生成文档＋MCP 通用壳。

P2BHttpV4 catalog＝identity10＋task8＋message5＋workflow2＋P2B10（review
4＋task 完成/交付 6）恰 36 动作（含 F382 task.dispatch 叠加），roles/mutation/expected_version schema
逐动作钉死；docs/api/v4-response-review-completion.md 由 renderer 再生
逐字节相等＋负向 probe（review.* 使新文档变化、四旧文档零改动、task6
不吸入旧 v4-task.md）；MCP 通用壳 catalog 驱动零改动（36 工具、
structuredContent/request_id 完整、ERROR_MCP 单源）；403/409 信封样本
与响应零 token 明文。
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
                                 render_response_review_completion_markdown,
                                 render_task_markdown,
                                 render_workflow_markdown)
from agorad.api.errors import ERROR_MCP
from tests.v4.test_identity_transport import EXPECTED
from tests.v4.test_message_transport import MESSAGE_EXPECTED, _HttpBase
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_response_transport import (BASE, HEAD, HEAD2,
                                              _P2BHttpBase)
from tests.v4.test_task_transport import TASK_EXPECTED
from tests.v4.test_workflow_transport import WORKFLOW_EXPECTED

DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "api"
ANY3 = ("root", "dispatcher", "worker")
ROOT_OWNER = ("root", "dispatcher")
ROOT_WORKER = ("root", "worker")
# (resource, action) → (mutation, telemetry, roles, scope)——P2B 叠加面
P2B_EXPECTED = {
    ("review", "attest"): (True, False, ROOT_OWNER, "own"),
    ("review", "get"): (False, False, ANY3, "own"),
    ("review", "list"): (False, False, ANY3, "own"),
    ("review", "run"): (True, False, ROOT_OWNER, "own"),
    ("task", "complete"): (True, False, ROOT_WORKER, "own"),
    ("task", "deliver"): (True, False, ROOT_OWNER, "own"),
    ("task", "escalate"): (True, False, ROOT_OWNER, "own"),
    ("task", "nudge"): (True, False, ROOT_OWNER, "own"),
    ("task", "reverify"): (True, False, ROOT_OWNER, "own"),
    ("task", "wait"): (True, False, ROOT_OWNER, "own"),
    ("workflow", "get"): (False, False, ANY3, "own"),
    ("workflow", "list"): (False, False, ANY3, "own"),
}
_TASK6 = ("complete", "deliver", "escalate", "nudge", "reverify", "wait")


class TestP2BCatalog(_P2BHttpBase):
    def test_catalog_35_actions_terminal(self):  # Req: F359
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED)
                         | set(MESSAGE_EXPECTED) | set(WORKFLOW_EXPECTED)
                         | set(P2B_EXPECTED))
        self.assertEqual(doc["catalog_version"], 36)  # 终态恰 36 动作
        for key, (m, t, roles, scope) in P2B_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (key[0], m, t, list(roles), scope), key)
        self.assertEqual(got[("review", "run")]["request_schema"]["required"],
                         ["task_id", "head_sha", "base_sha",
                          "expected_version", "mode"])
        for key in (("task", "complete"), ("task", "deliver"),
                    ("task", "reverify"), ("task", "wait"),
                    ("review", "attest")):
            self.assertIn("expected_version",
                          got[key]["request_schema"]["required"], key)
            self.assertEqual(got[key]["request_schema"]["properties"]
                             ["expected_version"]["type"], "integer", key)
        for key in (("task", "nudge"), ("task", "escalate")):
            self.assertNotIn("expected_version",
                             got[key]["request_schema"]["properties"], key)
        self.assertEqual(got[("task", "wait")]["request_schema"]
                         ["properties"]["wait_on"]["type"],
                         ["string", "null"])
        self.assertEqual(got[("review", "run")]["request_schema"]
                         ["properties"]["command"]["type"], "string")
        self.assertEqual(got[("task", "deliver")]["request_schema"]
                         ["properties"]["commit"]["type"], "string")

    def test_schema_negative_probes(self):  # Req: F359
        tid = self._task_of["ses-w1"].id
        st, env = self._action("review", "run",
                               {"task_id": tid, "head_sha": HEAD,
                                "base_sha": BASE, "mode": "verify_only"},
                               token=self.root_token,
                               operation_id="op-x1")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 缺 expected_version
        st, env = self._action("task", "nudge",
                               {"task_id": tid, "expected_version": 1},
                               token=self.root_token,
                               operation_id="op-x2")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # nudge 无该键


class TestP2BReviewAuth(_P2BHttpBase):
    def test_review_run_actor_gate_matrix(self):  # Req: F359
        tid = self._task_of["ses-w1"].id
        params = {"task_id": tid, "head_sha": HEAD, "base_sha": BASE,
                  "expected_version": self._task_of["ses-w1"].version,
                  "mode": "verify_only"}
        for tok, sid, label in ((self.root_token, None, "root"),
                                (self.d_token, "ses-md", "owner")):
            st, env = self._action("review", "run", params, token=tok,
                                   session=sid,
                                   operation_id=f"op-rr-{label}")
            self.assertEqual((st, env["ok"]), (200, True), (label, env))
            self.assertEqual(env["result"],
                             {"status": "review_not_required",
                              "task_id": tid, "mode": "verify_only"})
        for tok, sid, label in ((self.repos["ses-w1"][1], "ses-w1",
                                 "worker"),
                                (self.d2_token, "ses-md2", "non-owner")):
            st, env = self._action("review", "run", params, token=tok,
                                   session=sid,
                                   operation_id="op-rr-bad")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), label)

    def test_attest_and_read_face(self):  # Req: F359
        with self.store.uow():
            self.store.put_task_v4({
                "id": "ag-pol", "version": 0, "state": "todo", "title": "t",
                "goal": "g", "owner_principal_id": self.d_pid,
                "assignee_principal_id": self.repos["ses-w1"][0],
                "review_policy": {"mode": "opencode", "policy_version": 1},
                "delivery": {"deliverable": "managed"},
                "created_at_ms": 1_700_000_000_000,
                "updated_at_ms": 1_700_000_000_000, "after": []})
        att = {"head_sha": HEAD, "base_sha": BASE, "findings": [],
               "reviewer": {"principal_id": "pr-root", "role": "root"},
               "evidence": {"note": "manual-restore"}}
        st, env = self._action("review", "attest",
                               {"task_id": "ag-pol", "attestation": att,
                                "expected_version": 1},
                               token=self.root_token,
                               operation_id="op-at1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        row = env["result"]  # review store dict 原样（枚举已是 str 值）
        self.assertEqual((row["mode"], row["state"], row["task_id"]),
                         ("attestation", "passed", "ag-pol"))
        rid = row["id"]
        st, env = self._action("review", "get", {"review_id": rid},
                               token=self.root_token)
        self.assertEqual(env["result"]["id"], rid)
        st, env = self._action("review", "list", {"task_id": "ag-pol"},
                               token=self.root_token)
        self.assertEqual([r["id"] for r in env["result"]["items"]], [rid])
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("review", "get", {"review_id": rid},
                               token=tok3, session=sid3)
        self.assertEqual((st, env["ok"], env["result"]), (200, True, None))
        st, env = self._action("review", "list", {"task_id": "ag-pol"},
                               token=tok3, session=sid3)
        self.assertEqual(env["result"]["items"], [])
        st, env = self._action("review", "attest",
                               {"task_id": "ag-pol", "attestation": att,
                                "expected_version": 1},
                               token=tok3, session=sid3,
                               operation_id="op-at2")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # worker 恒拒


class TestP2BDocs(_P2BHttpBase):
    def test_doc_regen_exact_and_old_docs_stable(self):  # Req: F359
        doc = self.app.catalog_document()
        self.assertEqual(
            render_response_review_completion_markdown(doc),
            (DOCS / "v4-response-review-completion.md").read_text(
                encoding="utf-8"))
        for name, fn in (("v4-identity.md", render_identity_markdown),
                         ("v4-task.md", render_task_markdown),
                         ("v4-mailbox.md", render_message_markdown),
                         ("v4-workflow.md", render_workflow_markdown)):
            self.assertEqual(fn(doc), (DOCS / name).read_text(
                encoding="utf-8"), name)  # P2B 全目录下逐字节稳定

    def test_doc_subset_and_static_semantics(self):  # Req: F359
        text = (DOCS / "v4-response-review-completion.md").read_text(
            encoding="utf-8")
        self.assertIn("catalog_version: 10", text)  # 子集恰 review4＋task6
        for act in ("review.run", "review.attest", "task.complete",
                    "task.deliver", "task.reverify", "task.wait",
                    "task.nudge", "task.escalate"):
            self.assertIn(f"| {act} |", text, act)
        for act in ("task.cancel", "task.create", "task.start",
                    "task.update"):
            self.assertNotIn(f"| {act} |", text, act)  # task8 不混入
        for frag in ("response-<message_id>", "RecoverableEffectError",
                     "UnrecoverableEffectError", "review-not-required_",
                     "rc≥2 恒 error", "superseded", "out_of_band",
                     "root/assignee worker", "root/任务 owner dispatcher",
                     "零 token", "零重复 outbox", "state_conflict fail-"
                     "closed 零外发"):
            self.assertIn(frag, text, frag)
        task_text = render_task_markdown(self.app.catalog_document())
        self.assertIn("catalog_version: 9", task_text)  # task8＋dispatch
        for act in _TASK6:
            self.assertNotIn(f"| task.{act} |", task_text, act)

    def test_probe_review_face_dynamic(self):  # Req: F359——防静态模板
        repo = (DOCS / "v4-response-review-completion.md").read_text(
            encoding="utf-8")
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="review", action="get",
                                entry="review", mutation=False,
                                roles=("root",)))
        cat.register(ActionSpec(resource="review", action="probe",
                                entry="review", mutation=False,
                                roles=("root",)))
        text = render_response_review_completion_markdown(
            cat.catalog_document())
        self.assertIn("| review.probe |", text)  # review.* 全吸收
        self.assertNotEqual(text, repo)
        for other in (render_identity_markdown(cat.catalog_document()),
                      render_task_markdown(cat.catalog_document()),
                      render_message_markdown(cat.catalog_document()),
                      render_workflow_markdown(cat.catalog_document())):
            self.assertNotIn("| review.", other)  # 四旧文档零混入


class TestP2BEnvelopes(_P2BHttpBase):
    def test_forbidden_and_stale_envelopes_no_secret(self):  # Req: F359
        self.ext_task()
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("task", "deliver",
                               {"task_id": "ag-ext", "expected_version": 1,
                                "outcome": "delivered", "commit": HEAD},
                               token=tok3, session=sid3,
                               request_id="rq-403", operation_id="op-e403")
        self.assertEqual((st, env["ok"], env["error"]["code"]),
                         (403, False, "unauthorized"))
        self.assertEqual(env["meta"]["request_id"], "rq-403")  # 信封回显
        self.assertEqual(env["meta"]["replayed"], False)
        st, env = self._action("task", "deliver",
                               {"task_id": "ag-ext", "expected_version": 1,
                                "outcome": "delivered", "commit": HEAD2},
                               token=self.root_token,
                               request_id="rq-409", operation_id="op-e409")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "state_conflict"))  # stale handoff
        self.assertEqual(env["meta"]["request_id"], "rq-409")
        self.assertEqual(self.store.get_task_v4("ag-ext")["state"], "done")
        # 响应零 token 明文（P2B 面 wire/review/错误全链）
        t = self.oob_task()
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        raws = []
        for res, act, params, tok2, sid2, op in (
                ("task", "complete",
                 {"task_id": t.id, "expected_version": 3,
                  "result": {"kind": "out_of_band",
                             "reference": "ticket-42"}},
                 tok, sid, "op-ns1"),
                ("review", "run",
                 {"task_id": t.id, "head_sha": HEAD, "base_sha": BASE,
                  "expected_version": 4, "mode": "verify_only"},
                 self.root_token, None, "op-ns2"),
                ("task", "deliver",
                 {"task_id": t.id, "expected_version": 99,
                  "outcome": "delivered", "commit": HEAD},
                 self.root_token, None, "op-ns3")):
            st, env = self._action(res, act, params, token=tok2,
                                   session=sid2, operation_id=op)
            raws.append(json.dumps(env, ensure_ascii=False))
        for raw in (self.root_token, self.d_token, tok, tok3):
            for raw_env in raws:
                self.assertNotIn(raw, raw_env)  # 零 secret


class TestP2BMcp(_P2BHttpBase):
    def setUp(self):
        super().setUp()
        self.mcp = self._spawn(self.base)
        self.addCleanup(self.mcp.close)

    def _spawn(self, url):
        env = dict(os.environ)
        env["AGORAD_URL"] = url
        return _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))

    def test_tools_list_p2b_face(self):  # Req: F359——通用壳 catalog 驱动
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(len(tools), 36)  # 通用壳零改动：恰全目录 36 工具
        for name in ("review_run", "review_get", "review_list",
                     "review_attest", "task_complete", "task_deliver",
                     "task_reverify", "task_wait", "task_nudge",
                     "task_escalate", "workflow_get", "workflow_list"):
            self.assertIn(name, tools, name)
        self.assertIn("operation_id",
                      tools["review_run"]["inputSchema"]["required"])
        self.assertNotIn("expected_version",
                         tools["task_nudge"]["inputSchema"]["properties"])

    def test_call_structured_content_and_error_mapping(self):  # Req: F359
        tid = self._task_of["ses-w1"].id
        out = self.mcp.call("review_run", {
            "task_id": tid, "head_sha": HEAD, "base_sha": BASE,
            "expected_version": self._task_of["ses-w1"].version,
            "mode": "verify_only", "operation_id": "op-mcp1",
            "_meta": {"agora": {"token": self.root_token}}})
        env = out["result"]["structuredContent"]
        self.assertEqual(env["ok"], True)
        self.assertTrue(env["meta"]["request_id"])  # request_id 非 null
        self.assertEqual(env["result"]["status"], "review_not_required")
        out = self.mcp.call("task_wait", {
            "task_id": tid, "expected_version": 1,
            "operation_id": "op-mcp2",
            "_meta": {"agora": {"token": self.repos["ses-w3"][1],
                                "session_id": "ses-w3"}}})
        self.assertEqual(out["error"]["code"], ERROR_MCP["unauthorized"])
        self.assertEqual(out["error"]["data"]["error"]["code"],
                         "unauthorized")  # 单源映射零第二错误表


if __name__ == "__main__":
    unittest.main()
