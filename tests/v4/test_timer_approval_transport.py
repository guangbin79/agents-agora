"""Req: F365/F382 — P2C timer/approval 传输契约：47 动作终态目录＋HTTP 信封
＋MCP 通用壳＋协作面文档。

P2CHttpV4＝P2BHttpV4 子类叠加 timer 4＋approval 7（catalog 36→47，F382 task.dispatch 基类叠加），
roles/mutation/required/token schema 逐动作钉死（timer/approval list
page_token＝字符串 token，不复制 message.list int）；approval.check
强制 actor（未认证 401/foreign 与缺席同形 not_found/requester 正例/
响应零 spec 值/无 operation_id）；timer/approval 服务 plain dict 原样
返回；MCP 通用壳 catalog 驱动零改动（47 工具、structuredContent/
request_id 完整）；docs/api/v4-timer-approval-collab.md 再生逐字节
相等＋负向 probe＋五旧文档在全目录下逐字节稳定。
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
                                render_timer_approval_collab_markdown,
                                render_workflow_markdown)
from agorad.application.approval import ApprovalService
from agorad.application.timer import TimerService
from agorad.gitstore import OperationRecord
from agorad.transport.http_v4 import P2CHttpV4, make_test_server
from tests.v4.test_identity_transport import EXPECTED
from tests.v4.test_message_transport import MESSAGE_EXPECTED
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_p2b_contract import P2B_EXPECTED
from tests.v4.test_response_transport import BASE, HEAD, _P2BHttpBase
from tests.v4.test_task_transport import TASK_EXPECTED
from tests.v4.test_workflow_transport import WORKFLOW_EXPECTED

DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "api"
ANY3 = ("root", "dispatcher", "worker")
ROOT_OWNER = ("root", "dispatcher")
# (resource, action) → (mutation, roles)——P2C 叠加面（telemetry 恒 False）
P2C_EXPECTED = {
    ("approval", "cancel"): (True, ANY3),
    ("approval", "check"): (False, ANY3),
    ("approval", "create"): (True, ANY3),
    ("approval", "execute"): (True, ROOT_OWNER),
    ("approval", "get"): (False, ANY3),
    ("approval", "list"): (False, ANY3),
    ("approval", "reply"): (True, ROOT_OWNER),
    ("timer", "cancel"): (True, ANY3),
    ("timer", "create"): (True, ANY3),
    ("timer", "get"): (False, ANY3),
    ("timer", "list"): (False, ANY3),
}


class _P2CHttpBase(_P2BHttpBase):
    """P2B 全栈夹具上换装 P2CHttpV4（叠加 timer/approval 服务注入）。"""

    def setUp(self):
        super().setUp()
        self.timer = TimerService(self.store, self.ops, tasks=self.tsvc)
        self.appr = ApprovalService(self.store, self.ops, tasks=self.tsvc)
        self.app = P2CHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                             self.completion, self.wfs, self.timer,
                             self.appr, store=self.store,
                             home=self.home.path, response=self.response)
        self.server.shutdown()  # 换装后重启（P2B 预启服务器作废）
        self.server.server_close()
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _mk_timer(self, tid=None, op="op-tc", target="dispatcher",
                  after_ms=1_000):
        tid = tid or self._task_of["ses-w1"].id
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("timer", "create",
                               {"task_id": tid, "target": target,
                                "after_ms": after_ms, "body": "ping"},
                               token=tok, session=sid, operation_id=op)
        self.assertEqual((st, env["ok"]), (200, True), env)
        return env["result"]

    def _mk_approval(self, spec=None, op="op-ac"):
        tid = self._task_of["ses-w1"].id
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("approval", "create",
                               {"task_id": tid, "question": "允许重启?",
                                "spec": spec or {"tool": "bash", "input": {
                                    "command": "secret-cmd-42"}}},
                               token=tok, session=sid, operation_id=op)
        self.assertEqual((st, env["ok"]), (200, True), env)
        return env["result"]


class TestP2CCatalog(_P2CHttpBase):
    def test_catalog_46_actions_terminal(self):  # Req: F365
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED)
                         | set(MESSAGE_EXPECTED) | set(WORKFLOW_EXPECTED)
                         | set(P2B_EXPECTED) | set(P2C_EXPECTED))
        self.assertEqual(doc["catalog_version"], 47)  # 终态恰 47 动作
        for key, (m, roles) in P2C_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (key[0], m, False, list(roles), "own"), key)
        # P2B 36 不变（逐动作投影复核）
        for key, (m, t, roles, scope) in P2B_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["mutation"], a["telemetry"], a["roles"],
                              a["scope"]), (m, t, list(roles), scope), key)

    def test_required_and_optional_schema(self):  # Req: F365
        st, doc = self._call("GET", "/api/v4/catalog")
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(got[("approval", "create")]["request_schema"]
                         ["required"], ["task_id", "question"])
        self.assertNotIn("expected_version",
                         got[("approval", "create")]["request_schema"]
                         ["properties"])
        self.assertEqual(got[("approval", "reply")]["request_schema"]
                         ["required"],
                         ["approval_id", "decision", "expected_version"])
        self.assertEqual(got[("approval", "reply")]["request_schema"]
                         ["properties"]["reason"]["type"], "string")
        self.assertEqual(got[("approval", "execute")]["request_schema"]
                         ["required"],
                         ["approval_id", "task_id", "spec",
                          "expected_version"])
        self.assertEqual(got[("approval", "cancel")]["request_schema"]
                         ["required"], ["approval_id", "expected_version"])
        chk = got[("approval", "check")]
        self.assertEqual((chk["mutation"], chk["request_schema"]["required"]),
                         (False, ["approval_id", "task_id", "spec"]))
        self.assertNotIn("expected_version", chk["request_schema"]
                         ["properties"])  # check 无 operation_id 亦无 ev
        self.assertEqual(got[("timer", "create")]["request_schema"]
                         ["required"], ["task_id", "target", "body"])
        self.assertNotIn("expected_version",
                         got[("timer", "create")]["request_schema"]
                         ["properties"])
        self.assertEqual(got[("timer", "cancel")]["request_schema"]
                         ["required"], ["timer_id", "expected_version"])
        tlist = got[("timer", "list")]["request_schema"]["properties"]
        self.assertEqual((tlist["task_id"]["type"], tlist["state"]["type"],
                          tlist["page_token"]["type"],
                          tlist["overdue"]["type"], tlist["limit"]["type"]),
                         ("string", "string", "string", "boolean",
                          "integer"))  # 三段字符串 token＋_B overdue
        self.assertEqual(got[("approval", "list")]["request_schema"]
                         ["properties"]["page_token"]["type"], "string")
        mlist = got[("message", "list")]["request_schema"]["properties"]
        self.assertEqual(mlist["page_token"]["type"], "integer")  # 不复制

    def test_schema_negative_probes(self):  # Req: F365
        tid = self._task_of["ses-w1"].id
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("timer", "create",
                               {"task_id": tid, "target": "dispatcher",
                                "after_ms": 1_000, "body": "b",
                                "expected_version": 1},
                               token=tok, session=sid, operation_id="op-x1")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # create 无该键
        st, env = self._action("timer", "cancel", {"timer_id": "tm-x"},
                               token=self.root_token, operation_id="op-x2")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # cancel 必填 ev
        st, env = self._action("approval", "reply",
                               {"approval_id": "ap-x", "decision": "ok",
                                "expected_version": 1},
                               token=self.root_token, operation_id="op-x3")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # decision 词汇服务闸


class TestP2CTimerFace(_P2CHttpBase):
    def test_create_get_list_cancel_plain_dict(self):  # Req: F365
        tid = self._task_of["ses-w1"].id
        row = self._mk_timer()
        self.assertEqual(row["state"], "pending")  # plain dict 原样
        self.assertTrue(row["id"].startswith("tm-"))
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("timer", "get", {"timer_id": row["id"]},
                               token=tok, session=sid)
        self.assertEqual(env["result"]["id"], row["id"])
        st, env = self._action("timer", "list", {"task_id": tid},
                               token=tok, session=sid)
        self.assertIn(row["id"], [i["id"] for i in env["result"]["items"]])
        # ev 缺失→400；正确 ev 取消→cancelled；目标态幂等零写
        st, env = self._action("timer", "cancel", {"timer_id": row["id"]},
                               token=tok, session=sid, operation_id="op-tz0")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))
        st, env = self._action("timer", "cancel",
                               {"timer_id": row["id"],
                                "expected_version": row["version"]},
                               token=tok, session=sid, operation_id="op-tz1")
        self.assertEqual((st, env["result"]["state"]), (200, "cancelled"))

    def test_worker_foreign_scoped(self):  # Req: F365
        row = self._mk_timer()  # w1 的任务
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("timer", "get", {"timer_id": row["id"]},
                               token=tok3, session=sid3)
        self.assertEqual(env["result"], None)  # foreign 同形 null
        st, env = self._action("timer", "list", {"task_id": row["task_id"]},
                               token=tok3, session=sid3)
        self.assertEqual(env["result"]["items"], [])  # foreign 空页
        st, env = self._action("timer", "cancel",
                               {"timer_id": row["id"],
                                "expected_version": row["version"]},
                               token=tok3, session=sid3, operation_id="op-tz2")
        self.assertEqual((st, env["error"]["code"]), (403, "unauthorized"))


class TestP2CApprovalFace(_P2CHttpBase):
    def test_check_scoped_matrix(self):  # Req: F365——401/同形 404/正例
        row = self._mk_approval()
        aid, tid = row["id"], row["task_id"]
        spec = {"tool": "bash", "input": {"command": "secret-cmd-42"}}
        st, env = self._action("approval", "check",
                               {"approval_id": aid, "task_id": tid,
                                "spec": spec})
        self.assertEqual((st, env["error"]["code"]),
                         (401, "unauthenticated"))  # 未认证
        st, env = self._action("approval", "check",
                               {"approval_id": aid, "task_id": tid,
                                "spec": spec},
                               token=self.repos["ses-w3"][1],
                               session="ses-w3", request_id="rq-ck1")
        self.assertEqual((st, env["ok"], env["error"]["code"]),
                         (404, False, "not_found"))  # foreign（缺 request_id
        # 亦同形 404——不漏存在性）
        st, env = self._action("approval", "check",
                               {"approval_id": "ap-" + "9" * 16,
                                "task_id": tid, "spec": spec},
                               token=self.repos["ses-w3"][1],
                               session="ses-w3")
        self.assertEqual((st, env["error"]["code"]), (404, "not_found"))
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("approval", "check",
                               {"approval_id": aid, "task_id": tid,
                                "spec": spec},
                               token=tok1, session=sid1,
                               request_id="rq-ck2")  # 无 operation_id 可用
        self.assertEqual((st, env["ok"]), (200, True))
        out = env["result"]
        self.assertEqual((out["approval"], out["match"], out["allowed"],
                          out["state"]), (aid, True, False, "pending"))
        self.assertNotIn("secret-cmd-42",
                         json.dumps(env, ensure_ascii=False))  # 零 spec 值
        st, env = self._action("approval", "check",
                               {"approval_id": aid, "task_id": tid,
                                "spec": {"tool": "bash",
                                         "input": {"command": "drift"}}},
                               token=self.d_token, session="ses-md")
        self.assertEqual((st, env["ok"], env["result"]["match"]),
                         (200, True, False))  # owner dispatcher 正例（失配形）
        self.assertEqual(env["result"]["detail"]["value_diff_keys"],
                         ["command"])  # 失配只回键名

    def test_reply_execute_roles_and_zero_spec(self):  # Req: F365
        row = self._mk_approval()
        aid, tid, ev = row["id"], row["task_id"], row["version"]
        spec = {"tool": "bash", "input": {"command": "secret-cmd-42"}}
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("approval", "reply",
                               {"approval_id": aid, "decision": "approve",
                                "expected_version": ev},
                               token=tok1, session=sid1,
                               operation_id="op-ar-w")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # worker 恒拒
        st, env = self._action("approval", "execute",
                               {"approval_id": aid, "task_id": tid,
                                "spec": spec, "expected_version": ev},
                               token=self.repos["ses-w2"][1],
                               session="ses-w2", operation_id="op-ae-w")
        self.assertEqual((st, env["error"]["code"]), (403, "unauthorized"))
        st, env = self._action("approval", "reply",
                               {"approval_id": aid, "decision": "approve",
                                "expected_version": ev, "reason": "ok"},
                               token=self.root_token,
                               operation_id="op-ar-root")
        self.assertEqual((st, env["result"]["state"]), (200, "approved"))
        st, env = self._action("approval", "check",
                               {"approval_id": aid, "task_id": tid,
                                "spec": spec},
                               token=self.repos["ses-w1"][1],
                               session="ses-w1")
        self.assertEqual(env["result"]["allowed"], True)  # approved∧match
        st, env = self._action("approval", "execute",
                               {"approval_id": aid, "task_id": tid,
                                "spec": spec,
                                "expected_version": self.store.
                                get_approval_v4(aid)["version"]},
                               token=self.root_token,
                               request_id="rq-ae", operation_id="op-ae-root")
        self.assertEqual((st, env["ok"], env["result"]["executed"]),
                         (200, True, True))
        # execute 响应携在案 approval 行（F363 契约，服务测试钉死）；
        # 零 spec 值断言归 check 面（上方 check 流已验）

    def test_list_pagination_two_segment_token(self):  # Req: F365
        tid = self._task_of["ses-w1"].id
        ids = [self._mk_approval(op=f"op-al{i}")["id"] for i in range(2)]
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("approval", "list", {"task_id": tid,
                                                    "limit": 1},
                               token=tok1, session=sid1)
        self.assertEqual((st, env["ok"]), (200, True))
        first = env["result"]
        self.assertEqual(len(first["items"]), 1)
        self.assertIn(first["items"][0]["id"], ids)
        self.assertIsInstance(first["next_page_token"], str)  # 二段 token
        self.assertIn(":", first["next_page_token"])
        st, env = self._action("approval", "list",
                               {"task_id": tid, "limit": 1,
                                "page_token": first["next_page_token"]},
                               token=tok1, session=sid1)
        self.assertEqual([i["id"] for i in env["result"]["items"]],
                         [i for i in ids
                          if i != first["items"][0]["id"]])

    def test_list_pagination_three_segment_token(self):  # Req: F365
        tid = self._task_of["ses-w1"].id
        self._mk_timer(op="op-tl1")
        self._mk_timer(op="op-tl2", after_ms=2_000)
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("timer", "list", {"task_id": tid, "limit": 1},
                               token=tok1, session=sid1)
        first = env["result"]
        self.assertEqual(len(first["items"]), 1)
        self.assertIsInstance(first["next_page_token"], str)  # 三段 token
        self.assertEqual(first["next_page_token"].count(":"), 2)
        st, env = self._action("timer", "list",
                               {"task_id": tid, "limit": 1,
                                "page_token": first["next_page_token"]},
                               token=tok1, session=sid1)
        self.assertEqual(len(env["result"]["items"]), 1)  # 翻页不漏不重
        self.assertNotEqual(env["result"]["items"][0]["id"],
                            first["items"][0]["id"])


class TestP2CDocs(_P2CHttpBase):
    def test_doc_regen_exact_and_old_docs_stable(self):  # Req: F365
        doc = self.app.catalog_document()
        self.assertEqual(render_timer_approval_collab_markdown(doc),
                         (DOCS / "v4-timer-approval-collab.md").read_text(
                             encoding="utf-8"))
        for name, fn in (("v4-identity.md", render_identity_markdown),
                         ("v4-task.md", render_task_markdown),
                         ("v4-mailbox.md", render_message_markdown),
                         ("v4-workflow.md", render_workflow_markdown),
                         ("v4-response-review-completion.md",
                          render_response_review_completion_markdown)):
            self.assertEqual(fn(doc), (DOCS / name).read_text(
                encoding="utf-8"), name)  # P2C 全目录下逐字节稳定

    def test_doc_subset_and_static_semantics(self):  # Req: F365
        text = (DOCS / "v4-timer-approval-collab.md").read_text(
            encoding="utf-8")
        self.assertIn("catalog_version: 11", text)  # 子集恰 timer4＋approval7
        for act in ("timer.create", "timer.get", "timer.list",
                    "timer.cancel", "approval.create", "approval.get",
                    "approval.list", "approval.reply", "approval.cancel",
                    "approval.check", "approval.execute"):
            self.assertIn(f"| {act} |", text, act)
        for act in ("task.create", "message.create", "review.run",
                    "workflow.get", "task.complete"):
            self.assertNotIn(f"| {act} |", text, act)  # 其他资源不混入
        for frag in ("pending→firing→fired", "pending→resolving",
                     "rejected_sibling", "orphaned", "collision",
                     "untrusted", "build_env", "30 天", "200 条",
                     "401 unauthenticated", "404 not_found", "零 spec 值",
                     "root/任务 owner dispatcher", "<due_at_ms>:<id>:"
                     "<sampled_at_ms>"):
            self.assertIn(frag, text, frag)  # 静态规范段语义在案

    def test_probe_timer_approval_face_dynamic(self):  # Req: F365——防静态
        repo = (DOCS / "v4-timer-approval-collab.md").read_text(
            encoding="utf-8")
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="timer", action="get",
                                entry="timer", mutation=False,
                                roles=("root",)))
        cat.register(ActionSpec(resource="timer", action="probe",
                                entry="timer", mutation=False,
                                roles=("root",)))
        cat.register(ActionSpec(resource="approval", action="probe",
                                entry="approval", mutation=False,
                                roles=("root",)))
        text = render_timer_approval_collab_markdown(
            cat.catalog_document())
        self.assertIn("| timer.probe |", text)
        self.assertIn("| approval.probe |", text)  # 资源全吸收
        self.assertNotEqual(text, repo)
        for other in (render_identity_markdown(cat.catalog_document()),
                      render_task_markdown(cat.catalog_document()),
                      render_message_markdown(cat.catalog_document()),
                      render_workflow_markdown(cat.catalog_document()),
                      render_response_review_completion_markdown(
                          cat.catalog_document())):
            self.assertNotIn("| timer.", other)
            self.assertNotIn("| approval.", other)  # 五旧文档零混入


class TestP2CCollisionEnvelope(_P2CHttpBase):
    def seed_peer_env(self, tid, env):
        with self.store.uow():
            self.store.put_workflow_run({
                "id": f"wr-disp-{tid}", "name": "dispatch",
                "workflow_version": 1, "version": 0, "state": "succeeded",
                "step": "start", "attempt": 1, "task_id": tid,
                "created_at_ms": 1_700_000_000_000,
                "updated_at_ms": 1_700_000_000_000})
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr-disp-{tid}-start-1-1", payload="{}",
                result={"params": {},
                        "result": {"env": env, "base": BASE}},
                created_at_ms=1_700_000_000_000))

    def test_peer_claim_collision_envelope(self):  # Req: F365
        self.seed_peer_env(self._task_of["ses-w2"].id, "/envs/http-env")
        params = {"channel": "peer", "kind": "note", "tag": "claim",
                  "body": "src/x.py"}
        tok2, sid2 = self.repos["ses-w2"][1], "ses-w2"
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("message", "create", params, token=tok2,
                               session=sid2, operation_id="op-pe1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertNotIn("outcome", env["result"])  # 先到无撞
        st, env = self._action("message", "create", params, token=tok1,
                               session=sid1, operation_id="op-pe2")
        self.assertEqual((st, env["ok"]), (200, True), env)
        c = env["result"]["outcome"]["collision"]
        self.assertEqual((c["with_task_id"], c["path"], c["author_env"],
                          c["untrusted"]),
                         (self._task_of["ses-w2"].id, "src/x.py",
                          "/envs/http-env", True))


class TestP2CMcp(_P2CHttpBase):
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

    def test_tools_list_p2c_face(self):  # Req: F365——通用壳 catalog 驱动
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(len(tools), 47)  # 通用壳零改动：恰全目录 47 工具
        for name in ("timer_create", "timer_get", "timer_list",
                     "timer_cancel", "approval_create", "approval_get",
                     "approval_list", "approval_reply", "approval_cancel",
                     "approval_check", "approval_execute"):
            self.assertIn(name, tools, name)
        self.assertIn("expected_version",
                      tools["approval_reply"]["inputSchema"]["required"])
        self.assertNotIn("operation_id",
                         tools["approval_check"]["inputSchema"]["required"])

    def test_call_structured_content_and_error_mapping(self):  # Req: F365
        tid = self._task_of["ses-w1"].id
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        out = self.mcp.call("timer_create", {
            "task_id": tid, "target": "dispatcher", "after_ms": 1_000,
            "body": "ping", "operation_id": "op-mcp-t1",
            "_meta": {"agora": {"token": tok, "session_id": sid}}})
        env = out["result"]["structuredContent"]
        self.assertEqual(env["ok"], True)
        self.assertTrue(env["meta"]["request_id"])  # request_id 非 null
        self.assertEqual(env["result"]["state"], "pending")
        out = self.mcp.call("approval_check", {
            "approval_id": "ap-" + "0" * 16, "task_id": tid,
            "spec": {"tool": "bash", "input": {"command": "x"}},
            "_meta": {"agora": {}}})  # 零 token→未认证
        self.assertEqual(out["error"]["code"],  # ERROR_MCP 单源映射
                         -32001)
