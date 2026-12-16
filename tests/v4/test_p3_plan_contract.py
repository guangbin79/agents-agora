"""Req: F370/F382 — P3-5 plan/read-model 传输契约：53 动作终态目录＋HTTP 信封
＋MCP 通用壳＋plan/read-model 文档＋知识落稿边界。

PlanHttpV4＝P2CHttpV4 子类叠加 plan 6（catalog 47→53，F382 task.dispatch 基类叠加），roles/mutation/
expected_version/only/page_token schema 逐动作钉死（create 无
expected_version；update/apply/archive required int；apply only 可选
array；get/list 只读、list page_token string）；PlanService 全 dict
返回 plain passthrough（get result 与 service dict 全等）；task.list
仅扩六新参数（state/owner/sort/page_token=_S、updated_since/limit=_I）
HTTP 正例＋响应无双层；MCP 通用壳零改动（53 工具、structuredContent/
request_id 往返）；docs/api/v4-plan-read-model.md 再生逐字节相等＋负向
probe＋五旧文档稳定＋v4-task.md 仅 task.list schema 增量（子集
catalog_version 仍 8）；知识落稿边界（P2/P3 plan 已实现、P3 operations
保持 planned、零 F369 planned 残留、F370.md 阶段出口）。
"""
import os
import pathlib
import re
import subprocess
import sys
import unittest

from agorad.api import ActionSpec, ApiCatalog
from agorad.api.catalog import (render_identity_markdown,
                                render_message_markdown,
                                render_plan_read_model_markdown,
                                render_response_review_completion_markdown,
                                render_task_markdown,
                                render_timer_approval_collab_markdown,
                                render_workflow_markdown)
from agorad.application.plan import PlanService
from agorad.transport.http_v4 import PlanHttpV4, make_test_server
from tests.v4.test_identity_transport import EXPECTED
from tests.v4.test_message_transport import MESSAGE_EXPECTED
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_p2b_contract import P2B_EXPECTED
from tests.v4.test_timer_approval_transport import P2C_EXPECTED, _P2CHttpBase
from tests.v4.test_task_transport import TASK_EXPECTED
from tests.v4.test_workflow_transport import WORKFLOW_EXPECTED

REPO = pathlib.Path(__file__).resolve().parents[2]
DOCS = REPO / "docs" / "api"
PAGE = REPO / "docs/agents/knowledge/modules/interface-surfaces.md"
INDEX = REPO / "docs/agents/knowledge/knowledge-index.md"
LOG = REPO / "docs/agents/knowledge/log.md"
REQ = REPO / "docs/reqs/entries/F370.md"
ANY3 = ("root", "dispatcher", "worker")
ROOT_OWNER = ("root", "dispatcher")
# (resource, action) → (mutation, roles)——P3 叠加面（telemetry 恒 False）
PLAN_EXPECTED = {
    ("plan", "apply"): (True, ROOT_OWNER),
    ("plan", "archive"): (True, ROOT_OWNER),
    ("plan", "create"): (True, ROOT_OWNER),
    ("plan", "get"): (False, ANY3),
    ("plan", "list"): (False, ANY3),
    ("plan", "update"): (True, ROOT_OWNER),
}


def _content():
    return {"tasks": [
                {"label": "t1", "goal": "g1", "title": "T1",
                 "execution": {}, "verify": {}, "delivery": {},
                 "group": "grp"},
                {"label": "t2", "goal": "g2", "title": "T2",
                 "execution": {}, "verify": {}, "delivery": {},
                 "group": "grp"}],
            "goals": [{"label": "g-1", "text": "goal"}],
            "relations": [{"type": "after", "from": "t1", "to": "t2"}],
            "regress": [], "notes": []}


class _PlanHttpBase(_P2CHttpBase):
    """P2C 全栈夹具上换装 PlanHttpV4（叠加 PlanService 注入）。"""

    def setUp(self):
        super().setUp()
        self.plans = PlanService(self.store, self.ops, tasks=self.tsvc)
        self.app = PlanHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                              self.completion, self.wfs, self.timer,
                              self.appr, self.plans, store=self.store,
                              home=self.home.path, response=self.response)
        self.server.shutdown()  # 换装后重启（P2C 预启服务器作废）
        self.server.server_close()
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _mk_plan(self, op="op-pc", content=None):
        st, env = self._action("plan", "create",
                               {"content": content or _content()},
                               token=self.root_token, operation_id=op)
        self.assertEqual((st, env["ok"]), (200, True), env)
        return env["result"]


class TestP3Catalog(_PlanHttpBase):
    def test_catalog_53_actions_terminal(self):  # Req: F370/F382
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED)
                         | set(MESSAGE_EXPECTED) | set(WORKFLOW_EXPECTED)
                         | set(P2B_EXPECTED) | set(P2C_EXPECTED)
                         | set(PLAN_EXPECTED))
        self.assertEqual(doc["catalog_version"], 53)  # 终态恰 53 动作
        for key, (m, roles) in PLAN_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (key[0], m, False, list(roles), "own"), key)
        # P2C 46 不变（逐动作投影复核）
        for key, (m, roles) in P2C_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["mutation"], a["telemetry"], a["roles"],
                              a["scope"]), (m, False, list(roles), "own"),
                             key)
        for key, (m, t, roles, scope) in P2B_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["mutation"], a["telemetry"], a["roles"],
                              a["scope"]), (m, t, list(roles), scope), key)

    def test_plan_schema_contract(self):  # Req: F370
        st, doc = self._call("GET", "/api/v4/catalog")
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        create = got[("plan", "create")]
        self.assertEqual((create["mutation"],
                          create["request_schema"]["required"]),
                         (True, ["content"]))
        self.assertNotIn("expected_version",
                         create["request_schema"]["properties"])
        upd = got[("plan", "update")]["request_schema"]
        self.assertEqual(upd["required"],
                         ["plan_id", "patch", "expected_version"])
        props = upd["properties"]
        self.assertEqual((props["plan_id"]["type"], props["patch"]["type"],
                          props["expected_version"]["type"]),
                         ("string", "object", "integer"))
        app = got[("plan", "apply")]
        self.assertEqual(app["request_schema"]["required"],
                         ["plan_id", "expected_version"])
        self.assertEqual(app["request_schema"]["properties"]["only"]["type"],
                         "array")  # only 可选 array
        self.assertEqual(got[("plan", "archive")]["request_schema"]
                         ["required"], ["plan_id", "expected_version"])
        for act in ("update", "apply", "archive"):
            self.assertEqual(got[("plan", act)]["request_schema"]
                             ["properties"]["expected_version"]["type"],
                             "integer", act)  # required int
        for act in ("get", "list"):
            self.assertEqual(got[("plan", act)]["mutation"], False, act)
        lst = got[("plan", "list")]["request_schema"]["properties"]
        self.assertEqual((lst["page_token"]["type"], lst["limit"]["type"]),
                         ("string", "integer"))  # 字符串 token

    def test_schema_negative_probes(self):  # Req: F370
        st, env = self._action("plan", "create",
                               {"content": _content(),
                                "expected_version": 1},
                               token=self.root_token, operation_id="op-x1")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # create 无该键
        st, env = self._action("plan", "update",
                               {"plan_id": "pl-" + "0" * 16,
                                "patch": {"notes": []}},
                               token=self.root_token, operation_id="op-x2")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # update 必填 ev
        row = self._mk_plan(op="op-x3a")  # 存在性先于 only 校验（404 面）
        st, env = self._action("plan", "apply",
                               {"plan_id": row["id"],
                                "expected_version": row["version"],
                                "only": "t1"},
                               token=self.root_token, operation_id="op-x3")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # only 须 array
        st, env = self._action("plan", "list", {"page_token": 1},
                               token=self.root_token)
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # token 须 str


class TestP3PlanFace(_PlanHttpBase):
    def test_create_get_plain_passthrough(self):  # Req: F370——dict 全等
        row = self._mk_plan()
        self.assertEqual((row["state"], row["version"]), ("draft", 1))
        self.assertTrue(row["id"].startswith("pl-"))
        st, env = self._action("plan", "get", {"plan_id": row["id"]},
                               token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True))
        self.assertEqual(env["result"],
                         self.plans.get("pr-root-bootstrap", "root",
                                        row["id"]))  # 与 service dict 全等
        st, env = self._action("plan", "list", {}, token=self.root_token)
        self.assertEqual(env["result"],
                         self.plans.list("pr-root-bootstrap", "root"))
        self.assertIn(row["id"],
                      [i["id"] for i in env["result"]["items"]])

    def test_worker_and_foreign_scoped(self):  # Req: F370
        row = self._mk_plan()
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("plan", "get", {"plan_id": row["id"]},
                               token=tok3, session=sid3)
        self.assertEqual(env["result"], None)  # worker 同形 null
        st, env = self._action("plan", "list", {}, token=tok3, session=sid3)
        self.assertEqual(env["result"]["items"], [])  # worker 空页
        st, env = self._action("plan", "get", {"plan_id": row["id"]},
                               token=self.d2_token, session="ses-md2")
        self.assertEqual(env["result"], None)  # foreign dispatcher null
        st, env = self._action("plan", "create", {"content": _content()},
                               token=tok3, session=sid3,
                               operation_id="op-pw1")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # worker 写恒拒
        for act, params in (("update", {"plan_id": row["id"],
                                        "patch": {"notes": []},
                                        "expected_version": 1}),
                            ("apply", {"plan_id": row["id"],
                                       "expected_version": 1}),
                            ("archive", {"plan_id": row["id"],
                                         "expected_version": 1})):
            st, env = self._action("plan", act, params, token=tok3,
                                   session=sid3, operation_id="op-pw2")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), act)

    def test_get_carries_application_after_apply(self):  # Req: F401
        row = self._mk_plan()
        st, env = self._action("plan", "get", {"plan_id": row["id"]},
                               token=self.root_token)
        self.assertNotIn("application", env["result"])  # 无 application 不带键
        st, env = self._action("plan", "apply",
                               {"plan_id": row["id"],
                                "expected_version": row["version"]},
                               token=self.root_token, operation_id="op-ga1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        app = env["result"]["application"]
        st, env = self._action("plan", "get", {"plan_id": row["id"]},
                               token=self.root_token)
        got = env["result"]["application"]
        self.assertEqual(got["task_map"], app["task_map"])  # label→task 真源
        self.assertEqual(got["applied_at"],
                         app["created_at_ms"])
        self.assertEqual(got["operation_id"], "op-ga1")
        st, env = self._action("plan", "list", {}, token=self.root_token)
        self.assertNotIn("application", env["result"]["items"][0])  # list 不带

    def test_update_apply_archive_lifecycle(self):  # Req: F370
        row = self._mk_plan()
        pid = row["id"]
        st, env = self._action("plan", "update",
                               {"plan_id": pid,
                                "patch": {"notes": [{"type": "risk",
                                                     "text": "r"}]},
                                "expected_version": 99},
                               token=self.root_token, operation_id="op-u0")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # 漂移 CAS
        st, env = self._action("plan", "update",
                               {"plan_id": pid, "patch": {"notes": []},
                                "expected_version": row["version"]},
                               token=self.root_token, operation_id="op-u1")
        self.assertEqual((st, env["ok"], env["result"]["version"]),
                         (200, True, 1))  # 逻辑无变化零 bump
        patch = {"notes": [{"type": "risk", "text": "r"}]}
        st, env = self._action("plan", "update",
                               {"plan_id": pid, "patch": patch,
                                "expected_version": 1},
                               token=self.root_token, operation_id="op-u2")
        self.assertEqual((st, env["ok"], env["result"]["version"]),
                         (200, True, 2))
        # strict 闭包：only=[t2] 缺祖先 t1 拒（零 operation）
        st, env = self._action("plan", "apply",
                               {"plan_id": pid, "expected_version": 2,
                                "only": ["t2"]},
                               token=self.root_token, operation_id="op-a0")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))
        st, env = self._action("plan", "apply",
                               {"plan_id": pid, "expected_version": 2},
                               token=self.root_token, operation_id="op-a1")
        self.assertEqual((st, env["ok"], env["result"]["already_applied"]),
                         (200, True, False))
        self.assertEqual(sorted(env["result"]["application"]["task_map"]),
                         ["t1", "t2"])  # 同 UoW 建满＋after 边
        self.assertEqual(env["result"]["plan"]["state"], "applied")
        st, env = self._action("plan", "apply",
                               {"plan_id": pid, "expected_version": 2},
                               token=self.root_token, operation_id="op-a2")
        self.assertEqual((st, env["ok"], env["result"]["already_applied"]),
                         (200, True, True))  # 同 identity 新 op
        st, env = self._action("plan", "archive",
                               {"plan_id": pid, "expected_version": 2},
                               token=self.root_token, operation_id="op-r1")
        self.assertEqual((st, env["ok"], env["result"]["state"]),
                         (200, True, "archived"))  # draft→archived bump
        self.assertEqual(env["result"]["version"], 3)
        st, env = self._action("plan", "archive",
                               {"plan_id": pid, "expected_version": 2},
                               token=self.root_token, operation_id="op-r2")
        self.assertEqual((st, env["ok"], env["result"]["version"]),
                         (200, True, 3))  # 幂等零 bump（版本不校验）
        st, env = self._action("plan", "apply",
                               {"plan_id": pid, "expected_version": 2},
                               token=self.root_token, operation_id="op-a3")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "state_conflict"))  # archived 拒
        # 归档后同 op 重放仍返首结果（update 重放先于 archived 拒）
        st, env = self._action("plan", "update",
                               {"plan_id": pid, "patch": patch,
                                "expected_version": 1},
                               token=self.root_token, operation_id="op-u2")
        self.assertEqual((st, env["ok"], env["result"]["version"]),
                         (200, True, 2))

    def test_list_pagination_string_token(self):  # Req: F370
        ids = sorted(self._mk_plan(op=f"op-pl{i}")["id"] for i in range(2))
        st, env = self._action("plan", "list", {"limit": 1},
                               token=self.root_token)
        first = env["result"]
        self.assertEqual(len(first["items"]), 1)
        self.assertIsInstance(first["next_page_token"], str)  # 字符串 token
        self.assertRegex(first["next_page_token"], r"pl-[0-9a-f]{16}")
        st, env = self._action("plan", "list",
                               {"limit": 1,
                                "page_token": first["next_page_token"]},
                               token=self.root_token)
        self.assertEqual([i["id"] for i in env["result"]["items"]],
                         [i for i in ids
                          if i != first["items"][0]["id"]])  # 不漏不重


class TestTaskListFace(_PlanHttpBase):
    """task.list 六新参数 HTTP 正例（Req: F369 服务已实现，F370 补传输面）。"""

    def test_six_filter_params_positive(self):  # Req: F370
        root = self.root_token
        st, env = self._action("task", "list", {"state": "dispatched"},
                               token=root)
        self.assertEqual((st, env["ok"]), (200, True))
        self.assertEqual(len(env["result"]["items"]), 3)  # 夹具三任务
        self.assertEqual(env["result"],
                         self.tsvc.list("pr-root-bootstrap", "root",
                                        state="dispatched"))  # 无双层直返
        st, env = self._action("task", "list", {"state": "todo"},
                               token=root)
        self.assertEqual(env["result"]["items"], [])
        st, env = self._action("task", "list", {"owner": self.d_pid},
                               token=root)
        self.assertEqual(len(env["result"]["items"]), 3)
        st, env = self._action("task", "list", {"owner": "pr-none"},
                               token=root)
        self.assertEqual(env["result"]["items"], [])
        st, env = self._action("task", "list",
                               {"updated_since": self.now},  # 夹具真实钟
                               token=root)
        self.assertEqual(len(env["result"]["items"]), 3)
        st, env = self._action("task", "list",
                               {"updated_since": self.now + 3_600_000},
                               token=root)  # tsvc 真实钟——取远未来界
        self.assertEqual(env["result"]["items"], [])
        st, env = self._action("task", "list", {"sort": "-id"}, token=root)
        got = [i["id"] for i in env["result"]["items"]]
        self.assertEqual(got, sorted(got, reverse=True))  # 降序稳定
        st, env = self._action("task", "list", {"sort": "state"},
                               token=root)
        self.assertEqual(env["ok"], True)

    def test_page_token_roundtrip_no_double_wrap(self):  # Req: F370
        root = self.root_token
        st, env = self._action("task", "list", {"limit": 1}, token=root)
        first = env["result"]
        self.assertEqual(set(first), {"items", "next_page_token"})
        self.assertIsInstance(first["next_page_token"], str)  # str token
        self.assertIn(":", first["next_page_token"])
        st, env = self._action("task", "list",
                               {"limit": 50,
                                "page_token": first["next_page_token"]},
                               token=root)
        self.assertEqual(len(env["result"]["items"]), 2)  # 翻页不漏不重
        self.assertIsNone(env["result"]["next_page_token"])
        st, env = self._action("task", "list", {"view": "board"}, token=root)
        self.assertEqual(set(env["result"]),
                         {"items", "next_page_token", "summary"})  # 无双层


class TestP3Docs(_PlanHttpBase):
    def test_doc_regen_exact_and_old_docs_stable(self):  # Req: F370
        doc = self.app.catalog_document()
        self.assertEqual(render_plan_read_model_markdown(doc),
                         (DOCS / "v4-plan-read-model.md").read_text(
                             encoding="utf-8"))
        for name, fn in (("v4-identity.md", render_identity_markdown),
                         ("v4-task.md", render_task_markdown),
                         ("v4-mailbox.md", render_message_markdown),
                         ("v4-workflow.md", render_workflow_markdown),
                         ("v4-response-review-completion.md",
                          render_response_review_completion_markdown),
                         ("v4-timer-approval-collab.md",
                          render_timer_approval_collab_markdown)):
            self.assertEqual(fn(doc), (DOCS / name).read_text(
                encoding="utf-8"), name)  # 全目录下逐字节稳定

    def test_doc_subset_and_static_semantics(self):  # Req: F370
        text = (DOCS / "v4-plan-read-model.md").read_text(encoding="utf-8")
        self.assertIn("catalog_version: 6", text)  # 子集恰 plan6
        for act in ("plan.apply", "plan.archive", "plan.create",
                    "plan.get", "plan.list", "plan.update"):
            self.assertIn(f"| {act} |", text, act)
        for act in ("task.create", "message.create", "timer.create",
                    "approval.create", "review.run", "workflow.get"):
            self.assertNotIn(f"| {act} |", text, act)  # 其他资源不混入
        for frag in ("draft/archived", "partially_applied",
                     "already_applied=true", "strict after 闭包",
                     "确定性 Kahn", ">:<label>", "expected_version"
                     "（乐观 CAS", "{items,next_page_token,summary?}",
                     "result.result 双层", "worker_env", "untrusted",
                     "纯组合", "零 heartbeat/cursor/auto-start"):
            self.assertIn(frag, text, frag)  # 静态规范段语义在案
        task_doc = (DOCS / "v4-task.md").read_text(encoding="utf-8")
        self.assertIn("catalog_version: 9", task_doc)  # 子集 task8＋dispatch
        self.assertIn("state:string（可选）；owner:string（可选）；"
                      "sort:string（可选）；page_token:string（可选）；"
                      "updated_since:integer（可选）；limit:integer"
                      "（可选）", task_doc)  # 仅 task.list schema 增量

    def test_probe_plan_face_dynamic_and_old_reject(self):  # Req: F370
        repo = (DOCS / "v4-plan-read-model.md").read_text(encoding="utf-8")
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="plan", action="get",
                                entry="plan", mutation=False,
                                roles=("root",)))
        cat.register(ActionSpec(resource="plan", action="probe",
                                entry="plan", mutation=False,
                                roles=("root",)))
        text = render_plan_read_model_markdown(cat.catalog_document())
        self.assertIn("| plan.probe |", text)  # 资源全吸收
        self.assertNotEqual(text, repo)
        for other in (render_identity_markdown(cat.catalog_document()),
                      render_task_markdown(cat.catalog_document()),
                      render_message_markdown(cat.catalog_document()),
                      render_workflow_markdown(cat.catalog_document()),
                      render_response_review_completion_markdown(
                          cat.catalog_document()),
                      render_timer_approval_collab_markdown(
                          cat.catalog_document())):
            self.assertNotIn("| plan.", other)  # 六旧 renderer 拒 plan.*


class TestP3Mcp(_PlanHttpBase):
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

    def test_tools_list_53_and_plan_roundtrip(self):  # Req: F370/F382
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(len(tools), 53)  # 通用壳零改动：恰全目录 53 工具
        for name in ("plan_create", "plan_get", "plan_list", "plan_update",
                     "plan_apply", "plan_archive"):
            self.assertIn(name, tools, name)
        self.assertNotIn("expected_version",
                         tools["plan_create"]["inputSchema"]["required"])
        out = self.mcp.call("plan_create", {
            "content": _content(), "operation_id": "op-mcp-p1",
            "_meta": {"agora": {"token": self.root_token}}})
        env = out["result"]["structuredContent"]
        self.assertEqual(env["ok"], True)
        self.assertTrue(env["meta"]["request_id"])  # request_id 往返
        pid = env["result"]["id"]
        out = self.mcp.call("plan_get", {
            "plan_id": pid,
            "_meta": {"agora": {"token": self.root_token}}})
        env = out["result"]["structuredContent"]
        self.assertEqual((env["ok"], env["result"]["id"]), (True, pid))


# ---- 知识落稿边界（Req: F370；素材＝/tmp/opencode/p3-knowledge-ingest-draft.md）----

P2_TITLE = "## API v4 P2 Workflow / Review / Completion / Collaboration"
P3_TITLE = "## API v4 P3 Plan and Read Model"
OPS_TITLE = "## API v4 P3 Operations Boundaries"
P2_FACTS = {
    "Boundary: P0–P2 are implemented":
        ["not switched into the production entry point"],
    "Workflow kernel": ["version-pinned", "pinned factory"],
    "ResponseWorkflow": ["message_id", "task_id=message_id"],
    "ReviewService": ["verify_only", "supersede"],
    "CompletionWorkflow": ["two-phase", "awaiting_external", "outbox"],
    "Timer": ["pending cap 16", "two-UoW"],
    "Approval": ["never execute", "frozen"],
    "Peer collision": ["advisory", "untrusted"],
}
P3_FACTS = {
    "Plan.apply uses one UoW": ["PlanApplication", "after relation"],
    "TaskService.prepare_create": ["create_in_uow", "(F368)"],
    "PlanApplication content identity":
        ["plan_id + plan_version", "already_applied=true"],
    "Creation order is deterministic Kahn":
        ["strict after-closed", "one merged after predecessor"],
    "per-label create_operation_id": ["operation_id:label", "injective"],
    "PlanService.update replay": ["archived", "first response"],
    "Board/briefing/doctor": ["pure projections",
                              "generated docs completed"],
    "task.list returns items + next_page_token":
        ["full filtered set", "worker_env", "membership-gated"],
}
OPS_FACTS = ["Wiki (implemented F371):", "Repo (implemented F372):",
             "Artifact (implemented F373):", "Event (implemented F375):",
             "Ledger (implemented F376):", "System (implemented F377):",
             "Final P3 catalog target: 68 actions = P2 46 + plan 6 + "
             "operations 16"]


def _section(page, title):
    start = page.index(title)
    end = page.find("\n## ", start + 1)
    return page[start:end if end != -1 else len(page)]


def _line(text, needle):
    return next((ln for ln in text.splitlines() if needle in ln), None)


class TestP3Knowledge(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.index = INDEX.read_text(encoding="utf-8")
        cls.log = LOG.read_text(encoding="utf-8")
        cls.req = REQ.read_text(encoding="utf-8")
        cls.p2 = _section(cls.page, P2_TITLE)
        cls.p3 = _section(cls.page, P3_TITLE)
        cls.ops = _section(cls.page, OPS_TITLE)

    def test_p2_facts(self):  # Req: F370
        title = self.p2.splitlines()[0]
        self.assertIn("已实现", title)
        self.assertIn("未接生产", title)
        for anchor, keys in P2_FACTS.items():
            line = _line(self.p2, anchor)
            self.assertIsNotNone(line, f"P2 节缺事实行: {anchor}")
            for k in keys:
                self.assertIn(k, line, f"{anchor} 缺要点: {k}")
        self.assertIn("2606", self.p2)  # P2 终门证据
        self.assertIn("bun 129", self.p2)

    def test_p3_plan_facts(self):  # Req: F370/F378
        title = self.p3.splitlines()[0]
        self.assertIn("F366–F370 implemented", title)
        self.assertNotIn("planned", title)
        for anchor, keys in P3_FACTS.items():
            line = _line(self.p3, anchor)
            self.assertIsNotNone(line, f"P3 节缺事实行: {anchor}")
            for k in keys:
                self.assertIn(k, line, f"{anchor} 缺要点: {k}")
        line = _line(self.p3, "task.list returns items")
        for k in ("659a5a7", "115 passed", "904 passed"):
            self.assertIn(k, line, f"F369 证据缺: {k}")  # 独立门证据

    def test_p3_operations_implemented(self):  # Req: F370/F378
        title = self.ops.splitlines()[0]
        self.assertIn("F371–F377", title)
        self.assertIn("implemented", title)
        self.assertNotIn("planned, not yet implemented", self.ops)
        for anchor in OPS_FACTS:
            self.assertIn(anchor, self.ops)

    def test_no_f369_planned_residual(self):  # Req: F370——零残留
        for line in self.page.splitlines():
            if re.search(r"F36[6-9]", line) and (
                    "planned" in line or "not yet implemented" in line):
                self.assertIn("implemented", line, line)

    def test_stale_boundary_lines_marked(self):  # Req: F370——P0/P1 过时行
        for frag in ("plan/workflow 至今未实现", "plan/workflow/P2+"):
            line = _line(self.page, frag)
            self.assertIsNotNone(line, frag)
            self.assertIn("F370 标记", line, frag)  # 过时标记已挂
            self.assertIn("已实现", line, frag)

    def test_index_and_log_registered(self):  # Req: F370/F378
        p2 = _line(self.index, "API v4 P2 Workflow/Review/Completion")
        self.assertIsNotNone(p2, "index 缺 P2 决策行")
        self.assertIn("未接生产", p2)
        p3 = _line(self.index, "API v4 P3 plan/read-model")
        self.assertIsNotNone(p3, "index 缺 P3 决策行")
        self.assertIn("68", p3)  # F378 出口后终态计数
        module = _line(self.index, "| interface-surfaces |")
        for k in ("F378", "F370", "F338", "F325"):
            self.assertIn(k, module, f"模块行缺: {k}")
        self.assertIsNotNone(
            _line(self.log, "[2026-12-15] ingest | interface-surfaces"))
        self.assertIn("F370", self.log)
        self.assertIn("F378", self.log)

    def test_f370_req_entry_phase_exit(self):  # Req: F370
        for section in ("需求", "方案", "边界", "断言", "验收", "阶段出口"):
            self.assertIn(section, self.req, f"F370.md 缺节: {section}")
        self.assertIn("52", self.req)

    def test_code_anchors_exist(self):  # Req: F370/F378——仓内真源互锁
        http = (REPO / "agorad/transport/http_v4.py").read_text(
            encoding="utf-8")
        self.assertIn("class PlanHttpV4(P2CHttpV4):", http)
        self.assertIn("class P3OpsHttpV4(PlanHttpV4):", http)
        catalog = (REPO / "agorad/api/catalog.py").read_text(
            encoding="utf-8")
        self.assertIn("def render_plan_read_model_markdown", catalog)
        self.assertIn("def render_operations_markdown", catalog)
        self.assertTrue((DOCS / "v4-plan-read-model.md").is_file())
        self.assertTrue((DOCS / "v4-operations.md").is_file())
        import agorad.transport.http_v4 as http_v4
        total = sum(len(t) for t in (
            http_v4._ACTION_TABLE, http_v4._TASK_ACTION_TABLE,
            http_v4._MESSAGE_ACTION_TABLE, http_v4._WORKFLOW_ACTION_TABLE,
            http_v4._P2B_ACTION_TABLE, http_v4._P2C_ACTION_TABLE,
            http_v4._PLAN_ACTION_TABLE, http_v4._P3OPS_ACTION_TABLE))
        self.assertEqual(total, 68)


if __name__ == "__main__":
    unittest.main()
