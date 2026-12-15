"""Req: F378/F382 — P3-12 operations 传输契约：69 动作终态目录＋HTTP 信封＋
MCP 通用壳＋operations 文档＋P3 全量出口知识落稿。

P3OpsHttpV4＝PlanHttpV4 子类叠加 wiki 4＋repo 3＋artifact 2＋event 2＋
ledger 4＋system.set_enforce 16（Plan 基类 53 不变，终态恰 69，含 F382 task.dispatch 基类叠加）；
roles/mutation/schema 逐动作钉死（wiki.write 三 mode＋未知 mode 拒；
write/delete required int expected_version；repo.get/list 内部读不造
scope；artifact.get tail_bytes 0..1MiB；event.report 仅 operation_id；
ledger expected_head 透传不借用 expected_version；system.set_enforce
root-only）；status_provider 缺省＝SystemService.status（system.status
完整 P3 形状）；MCP 通用壳零改动（69 工具）；docs/api/v4-operations.md
再生逐字节相等＋负向 probe（ops 变化≠repo、identity 零改动）＋七旧文
档稳定；P3 全量出口知识（F366–F370 implemented、F371–F377 implemented、
F378 出口证据）＋F378.md 阶段出口＋代码落点 69 互锁（F382 计数翻面）。
"""
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from agorad.api import ActionSpec, ApiCatalog
from agorad.api.catalog import (
    render_identity_markdown,
    render_message_markdown,
    render_operations_markdown,
    render_plan_read_model_markdown,
    render_response_review_completion_markdown,
    render_task_markdown,
    render_timer_approval_collab_markdown,
    render_workflow_markdown,
)
from agorad.application.artifact import ArtifactService
from agorad.application.event import EventService
from agorad.application.ledger import LedgerService
from agorad.application.repo import RepoService
from agorad.application.system import SystemService
from agorad.application.wiki import WikiService
from agorad.transport.http_v4 import P3OpsHttpV4, make_test_server
from tests.v4.test_identity_transport import EXPECTED
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_message_transport import MESSAGE_EXPECTED
from tests.v4.test_p2b_contract import P2B_EXPECTED
from tests.v4.test_p3_plan_contract import PLAN_EXPECTED, _PlanHttpBase
from tests.v4.test_task_transport import TASK_EXPECTED
from tests.v4.test_timer_approval_transport import P2C_EXPECTED
from tests.v4.test_workflow_transport import WORKFLOW_EXPECTED

REPO = pathlib.Path(__file__).resolve().parents[2]
DOCS = REPO / "docs" / "api"
PAGE = REPO / "docs/agents/knowledge/modules/interface-surfaces.md"
INDEX = REPO / "docs/agents/knowledge/knowledge-index.md"
LOG = REPO / "docs/agents/knowledge/log.md"
REQ = REPO / "docs/reqs/entries/F378.md"
ANY3 = ("root", "dispatcher", "worker")
ROOT_ONLY = ("root",)
# (resource, action) → (mutation, roles)——P3 叠加面（telemetry 恒 False）
OPS_EXPECTED = {
    ("artifact", "get"): (False, ANY3),
    ("artifact", "list"): (False, ANY3),
    ("event", "list"): (False, ANY3),
    ("event", "report"): (True, ANY3),
    ("ledger", "export"): (True, ROOT_ONLY),
    ("ledger", "get"): (False, ANY3),
    ("ledger", "rollback"): (True, ROOT_ONLY),
    ("ledger", "switch"): (True, ROOT_ONLY),
    ("repo", "get"): (False, ANY3),
    ("repo", "list"): (False, ANY3),
    ("repo", "set_dormant"): (True, ROOT_ONLY),
    ("system", "set_enforce"): (True, ROOT_ONLY),
    ("wiki", "delete"): (True, ANY3),
    ("wiki", "get"): (False, ANY3),
    ("wiki", "list"): (False, ANY3),
    ("wiki", "write"): (True, ANY3),
}


def _art_id(text):
    """独立按规格公式复算（sha256[:16]）作期望向量。"""
    return "art-" + hashlib.sha256(text.encode()).hexdigest()[:16]


def _plant(root, tid, run, *, log=b"tail-line\n", meta=None):
    """种一个 gate artifact run 目录（meta.json＋output.log，同 sink 形）。"""
    d = pathlib.Path(root) / tid / run
    d.mkdir(parents=True, exist_ok=True)
    (d / "output.log").write_bytes(log)
    meta = meta or {"phase": "verify", "bytes": len(log), "rc": 0,
                    "ended_at_ms": 1234}
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


class _OpsHttpBase(_PlanHttpBase):
    """P3 plan 全栈夹具上换装 P3OpsHttpV4（叠加六运维服务注入）。"""

    def setUp(self):
        super().setUp()
        self.wiki = WikiService(self.store, self.ops)
        self.repo = RepoService(self.store, self.ops)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.art_root = pathlib.Path(self._tmp.name)
        self.art = ArtifactService(self.art_root, self.tsvc,
                                   clock=lambda: self.now)
        self.events = EventService(self.store, self.ops, tasks=self.tsvc)
        self.ledger = LedgerService(self.store, self.home.path, self.ops)
        self.system = SystemService(self.store, self.ops, None,
                                    clock=lambda: self.now)
        self.app = P3OpsHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                               self.completion, self.wfs, self.timer,
                               self.appr, self.plans, self.wiki, self.repo,
                               self.art, self.events, self.ledger,
                               self.system, store=self.store,
                               home=self.home.path, response=self.response)
        self.server.shutdown()  # 换装后重启（plan 预启服务器作废）
        self.server.server_close()
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _wcreds(self):
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        return tok, sid

    def _w1_task_id(self):
        return self._task_of["ses-w1"].id

    def _head(self):
        return self.store.head


class TestP3OpsCatalog(_OpsHttpBase):
    def test_catalog_69_actions_terminal(self):  # Req: F378/F382
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED)
                         | set(MESSAGE_EXPECTED) | set(WORKFLOW_EXPECTED)
                         | set(P2B_EXPECTED) | set(P2C_EXPECTED)
                         | set(PLAN_EXPECTED) | set(OPS_EXPECTED))
        self.assertEqual(doc["catalog_version"], 69)  # 终态恰 69 动作
        self.assertEqual(len(OPS_EXPECTED), 16)  # 恰 16 新动作
        for key, (m, roles) in OPS_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (key[0], m, False, list(roles), "own"), key)
        # P2C 46 与 plan 6 不变（逐动作投影复核——Plan 基类 52 不变）
        for table in (P2C_EXPECTED, PLAN_EXPECTED):
            for key, (m, roles) in table.items():
                a = got[key]
                self.assertEqual((a["mutation"], a["telemetry"],
                                  a["roles"], a["scope"]),
                                 (m, False, list(roles), "own"), key)
        for key, (m, t, roles, scope) in P2B_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["mutation"], a["telemetry"], a["roles"],
                              a["scope"]), (m, t, list(roles), scope), key)

    def test_ops_schema_contract(self):  # Req: F378
        _st, doc = self._call("GET", "/api/v4/catalog")
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        # wiki.write：mode/content/path/expected_version 必填
        w = got[("wiki", "write")]["request_schema"]
        self.assertEqual(w["required"],
                         ["path", "mode", "content", "expected_version"])
        self.assertEqual(w["properties"]["mode"]["type"], "string")
        self.assertEqual(w["properties"]["expected_version"]["type"],
                         "integer")
        self.assertEqual(got[("wiki", "delete")]["request_schema"]
                         ["required"], ["path", "expected_version"])
        # repo.set_dormant root-only dormant bool＋ev int
        d = got[("repo", "set_dormant")]["request_schema"]
        self.assertEqual((d["required"],
                          d["properties"]["dormant"]["type"],
                          d["properties"]["expected_version"]["type"]),
                         (["path", "dormant", "expected_version"],
                          "boolean", "integer"))
        self.assertEqual(got[("repo", "set_dormant")]["roles"], ["root"])
        # artifact.get tail_bytes 可选 int；list 只读
        ag = got[("artifact", "get")]["request_schema"]
        self.assertEqual(ag["required"], ["artifact_id"])
        self.assertEqual(ag["properties"]["tail_bytes"]["type"], "integer")
        self.assertEqual(got[("artifact", "list")]["mutation"], False)
        # event.report mutation 无 expected_version 键；list 只读
        er = got[("event", "report")]["request_schema"]
        self.assertEqual((er["required"],
                          er["properties"]["metadata"]["type"]),
                         (["kind", "body"], "object"))
        self.assertNotIn("expected_version", er["properties"])
        self.assertNotIn("operation_id", er["properties"])
        self.assertEqual(got[("event", "list")]["mutation"], False)
        # ledger 写面 expected_head/new_home/out str，无 expected_version
        for act, second in (("export", "out"), ("switch", "new_home"),
                            ("rollback", "new_home")):
            ls = got[("ledger", act)]["request_schema"]
            self.assertEqual((ls["required"],
                              ls["properties"]["expected_head"]["type"],
                              ls["properties"][second]["type"]),
                             (["expected_head", second], "string",
                              "string"), act)
            self.assertNotIn("expected_version", ls["properties"], act)
            self.assertEqual(got[("ledger", act)]["roles"], ["root"], act)
        self.assertEqual(got[("ledger", "get")]["mutation"], False)
        # system.set_enforce on bool＋ev int root-only
        se = got[("system", "set_enforce")]["request_schema"]
        self.assertEqual((se["required"],
                          se["properties"]["on"]["type"],
                          se["properties"]["expected_version"]["type"]),
                         (["on", "expected_version"], "boolean",
                          "integer"))
        self.assertEqual(got[("system", "set_enforce")]["roles"], ["root"])

    def test_schema_negative_probes(self):  # Req: F378
        root = self.root_token
        st, env = self._action("wiki", "write",
                               {"path": "a.md", "mode": "upsert",
                                "content": "x", "expected_version": 0},
                               token=root, operation_id="op-n1")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 未知 mode 拒
        st, env = self._action("wiki", "write",
                               {"path": "a.md", "mode": "create",
                                "content": "x"},
                               token=root, operation_id="op-n2")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # write 必填 ev
        st, env = self._action("wiki", "write",
                               {"path": "a.md", "mode": "create",
                                "content": "x", "expected_version": True},
                               token=root, operation_id="op-n3")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # ev bool 拒
        st, env = self._action("artifact", "get",
                               {"artifact_id": "art-" + "0" * 16,
                                "tail_bytes": True},
                               token=root)
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # tail_bytes bool 拒
        st, env = self._action("event", "report",
                               {"kind": "business", "body": "x"},
                               token=root, operation_id="op-n4")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 机器 kind 词表
        st, env = self._action("ledger", "export",
                               {"expected_head": 123, "out": "/tmp/x"},
                               token=root, operation_id="op-n5")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # head 须 str
        st, env = self._action("ledger", "switch",
                               {"expected_head": "a" * 40},
                               token=root, operation_id="op-n6")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 缺 new_home
        st, env = self._action("system", "set_enforce", {"on": True},
                               token=root, operation_id="op-n7")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 必填 ev


class TestWikiFace(_OpsHttpBase):
    def test_write_three_modes_and_unknown(self):  # Req: F378/F371
        root = self.root_token
        st, env = self._action("wiki", "write",
                               {"path": "notes/a.md", "mode": "create",
                                "content": "c1", "expected_version": 0},
                               token=root, operation_id="op-w1")
        self.assertEqual((st, env["ok"], env["result"]["version"]),
                         (200, True, 1))
        st, env = self._action("wiki", "write",
                               {"path": "notes/a.md", "mode": "append",
                                "content": "x", "expected_version": 1},
                               token=root, operation_id="op-w2")
        self.assertEqual(env["result"]["content"], "c1\nx")  # 补尾换行拼接
        st, env = self._action("wiki", "write",
                               {"path": "notes/a.md", "mode": "replace",
                                "content": "r", "expected_version": 2},
                               token=root, operation_id="op-w3")
        self.assertEqual(env["result"]["content"], "r")
        st, env = self._action("wiki", "write",
                               {"path": "notes/a.md", "mode": "upsert",
                                "content": "z", "expected_version": 3},
                               token=root, operation_id="op-w4")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 未知 mode 拒
        st, env = self._action("wiki", "delete",
                               {"path": "notes/a.md",
                                "expected_version": 3},
                               token=root, operation_id="op-w5")
        self.assertEqual((st, env["ok"], env["result"]["deleted"]),
                         (200, True, True))
        st, env = self._action("wiki", "get", {"path": "notes/a.md"},
                               token=root)
        self.assertEqual((st, env["error"]["code"]),
                         (404, "not_found"))  # tombstone get not_found

    def test_worker_scope_and_read_face(self):  # Req: F378/F371
        tok, sid = self._wcreds()
        st, env = self._action("wiki", "write",
                               {"path": "handoff/w.md", "mode": "create",
                                "content": "w", "expected_version": 0},
                               token=tok, session=sid,
                               operation_id="op-w6")
        self.assertEqual((st, env["ok"]), (200, True))  # worker handoff/ 可写
        st, env = self._action("wiki", "write",
                               {"path": "notes/pub.md", "mode": "create",
                                "content": "w", "expected_version": 0},
                               token=tok, session=sid,
                               operation_id="op-w7")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # worker 公共段拒
        st, env = self._action("wiki", "get", {"path": "handoff/w.md"},
                               token=tok, session=sid)
        self.assertEqual(env["result"]["content"], "w")  # 读全角色无 scope
        st, env = self._action("wiki", "list", {"prefix": "handoff"},
                               token=tok, session=sid)
        self.assertEqual([i["path"] for i in env["result"]["items"]],
                         ["handoff/w.md"])


class TestRepoFace(_OpsHttpBase):
    def test_internal_reads_without_scope(self):  # Req: F378/F372
        tok, sid = self._wcreds()
        st, env = self._action("repo", "get", {"path": "/repo/shared"},
                               token=tok, session=sid)
        self.assertEqual((st, env["ok"], env["result"]), (200, True, None))
        st, env = self._action("repo", "list", {}, token=tok, session=sid)
        self.assertEqual([(i["path"], i["dormant"], i["active_tasks"])
                          for i in env["result"]["items"]],
                         [("/repo/other", False, 1),
                          ("/repo/shared", False, 2)])  # worker 同读全投影
        st, env = self._action("repo", "list", {"limit": 1}, token=tok,
                               session=sid)
        self.assertIsInstance(env["result"]["next_page_token"], str)

    def test_set_dormant_root_only_cas(self):  # Req: F378/F372
        root, tok, sid = self.root_token, self._wcreds()[0], \
            self._wcreds()[1]
        st, env = self._action("repo", "set_dormant",
                               {"path": "/repo/shared", "dormant": True,
                                "expected_version": 0},
                               token=root, operation_id="op-rd1")
        self.assertEqual((st, env["ok"], env["result"]["dormant"],
                          env["result"]["version"]), (200, True, True, 1))
        st, env = self._action("repo", "set_dormant",
                               {"path": "/repo/shared", "dormant": False,
                                "expected_version": 0},
                               token=root, operation_id="op-rd2")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # CAS 漂移
        st, env = self._action("repo", "set_dormant",
                               {"path": "/repo/shared", "dormant": False,
                                "expected_version": 1},
                               token=tok, session=sid,
                               operation_id="op-rd3")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # root-only
        st, env = self._action("repo", "get", {"path": "/repo/shared"},
                               token=root)
        self.assertEqual((env["result"]["dormant"],
                          env["result"]["version"]), (True, 1))
        st, env = self._action("repo", "list", {}, token=root)
        self.assertEqual(env["result"]["items"],
                         [{"path": "/repo/other", "dormant": False,
                           "active_tasks": 1},
                          {"path": "/repo/shared", "dormant": True,
                           "active_tasks": 2}])  # 并集投影三键 (path,id) 序


class TestArtifactFace(_OpsHttpBase):
    def test_get_with_tail_and_foreign_null(self):  # Req: F378/F373
        tid = self._w1_task_id()
        rel = f"{tid}/20260101T000000-verify-0001"
        _plant(self.art_root, tid, "20260101T000000-verify-0001",
               log=b"secret=abc\nline\n")
        st, env = self._action("artifact", "get", {"artifact_id":
                                                   _art_id(rel)},
                               token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True))
        self.assertEqual(env["result"]["relative_path"], rel)
        self.assertIn("[redacted]", env["result"]["tail"])  # 值级 scrub
        st, env = self._action("artifact", "get",
                               {"artifact_id": _art_id(rel),
                                "tail_bytes": 0},
                               token=self.root_token)
        self.assertEqual(env["result"]["tail"], "")  # 0＝仅 metadata
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("artifact", "get",
                               {"artifact_id": _art_id(rel)},
                               token=tok3, session=sid3)
        self.assertEqual(env["result"], None)  # foreign 同形 null
        st, env = self._action("artifact", "get",
                               {"artifact_id": "../evil"},
                               token=self.root_token)
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 不收路径

    def test_list_filtered_keyset(self):  # Req: F378/F373
        tid = self._w1_task_id()
        runs = ("20260101T000000-verify-0001",
                "20260101T000001-verify-0002")
        for run in runs:
            _plant(self.art_root, tid, run)
        st, env = self._action("artifact", "list", {"limit": 1},
                               token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True))
        self.assertEqual(len(env["result"]["items"]), 1)
        self.assertIsInstance(env["result"]["next_page_token"], str)
        st, env = self._action("artifact", "list",
                               {"limit": 1,
                                "page_token":
                                env["result"]["next_page_token"]},
                               token=self.root_token)
        self.assertEqual(len(env["result"]["items"]), 1)  # 翻页不漏不重
        self.assertIsNone(env["result"]["next_page_token"])
        tok, sid = self._wcreds()
        st, env = self._action("artifact", "list", {},
                               token=tok, session=sid)
        self.assertEqual(len(env["result"]["items"]), 2)  # worker own scope


class TestEventFace(_OpsHttpBase):
    def test_report_actor_from_auth_machine_kinds(self):  # Req: F378/F375
        tid = self._w1_task_id()
        st, env = self._action("event", "report",
                               {"kind": "gate_deny", "body": "probe",
                                "task_id": tid, "metadata": {"k": "v"}},
                               token=self.root_token,
                               operation_id="op-ev1")
        self.assertEqual((st, env["ok"]), (200, True))
        self.assertEqual(env["result"]["actor_principal_id"],
                         "pr-root-bootstrap")  # actor 恒取认证 principal
        self.assertNotIn("expected_version", env["result"])
        st, env = self._action("event", "report",
                               {"kind": "gate_deny", "body": "x",
                                "task_id": self._task_of["ses-w3"].id},
                               token=self._wcreds()[0],
                               session=self._wcreds()[1],
                               operation_id="op-ev2")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # 携 foreign task 拒

    def test_list_scoped_and_filters(self):  # Req: F378/F375
        tid = self._w1_task_id()
        self._action("event", "report",
                     {"kind": "auth_denied", "body": "e1", "task_id": tid},
                     token=self.root_token, operation_id="op-ev3")
        tok, sid = self._wcreds()
        st, env = self._action("event", "list", {"task_id": tid},
                               token=tok, session=sid)
        self.assertEqual((st, env["ok"], len(env["result"]["items"])),
                         (200, True, 1))
        self.assertEqual(env["result"]["items"][0]["kind"], "auth_denied")
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("event", "list", {"task_id": tid},
                               token=tok3, session=sid3)
        self.assertEqual(env["result"]["items"], [])  # scope 外空页


class TestLedgerFace(_OpsHttpBase):
    def test_get_all_roles_readonly(self):  # Req: F378/F376
        tok, sid = self._wcreds()
        st, env = self._action("ledger", "get", {}, token=tok, session=sid)
        self.assertEqual((st, env["ok"]), (200, True))
        self.assertEqual(env["result"]["head"], self._head())
        self.assertIsNone(env["result"]["view_lag"])

    def test_mutations_root_only_expected_head(self):  # Req: F378/F376
        tok, sid = self._wcreds()
        for act, params in (("export", {"expected_head": "a" * 40,
                                        "out": "/tmp/f378-x"}),
                            ("switch", {"expected_head": "a" * 40,
                                        "new_home": "/tmp/f378-n"}),
                            ("rollback", {"expected_head": "a" * 40,
                                          "new_home": "/tmp/f378-n"})):
            st, env = self._action("ledger", act, dict(params),
                                   token=tok, session=sid,
                                   operation_id="op-lg1")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), act)  # root-only
        st, env = self._action("ledger", "export",
                               {"expected_head": "b" * 40,
                                "out": str(self.home.path.parent
                                           / "f378-exp")},
                               token=self.root_token,
                               operation_id="op-lg2")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # expected_head 绑定

    def test_switch_self_home_invalid_zero_side(self):  # Req: F378
        before = self.store.tx_count
        st, env = self._action("ledger", "switch",
                               {"expected_head": self._head(),
                                "new_home": str(self.home.path)},
                               token=self.root_token,
                               operation_id="op-lg3")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 自指拒
        self.assertIsNone(self.store.get_operation(
            "pr-root-bootstrap", "ledger.switch", "op-lg3"))  # 零 operation
        self.assertEqual(self.store.tx_count, before)  # 零账


class TestSystemFace(_OpsHttpBase):
    def test_status_full_p3_shape_default_provider(self):  # Req: F378/F377
        self.assertEqual(self.app.status_provider, self.system.status)
        st, env = self._action("system", "status", {},
                               token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True))
        out = env["result"]
        for key in ("health", "api_version", "catalog_version",
                    "config_version", "enforce", "quota",
                    "effective_config", "verify_profiles",
                    "verify_hygiene_findings", "view_lag",
                    "dormant_repos", "models", "storage", "env_orphans",
                    "env_activity", "ghost_summary", "ok", "home"):
            self.assertIn(key, out, key)  # 完整 P3 形状＋transport 四键
        self.assertEqual(out["enforce"],
                         {"value": False, "source": "default",
                          "restart_required": False, "version": 0})
        self.assertEqual(out["catalog_version"], 69)
        app2 = P3OpsHttpV4(  # 显式注入可覆盖
            self.svc, self.tsvc, self.mbox, self.review, self.completion,
            self.wfs, self.timer, self.appr, self.plans, self.wiki,
            self.repo, self.art, self.events, self.ledger, self.system,
            store=self.store, home=self.home.path,
            status_provider=lambda: {"health": "override"})
        self.assertEqual(app2.status_provider(), {"health": "override"})

    def test_set_enforce_root_only_cas(self):  # Req: F378/F377
        root, tok, sid = self.root_token, self._wcreds()[0], \
            self._wcreds()[1]
        st, env = self._action("system", "set_enforce",
                               {"on": True, "expected_version": 0},
                               token=root, operation_id="op-se1")
        self.assertEqual((st, env["ok"], env["result"]["enforce"],
                          env["result"]["version"]), (200, True, True, 1))
        st, env = self._action("system", "set_enforce",
                               {"on": True, "expected_version": 0},
                               token=root, operation_id="op-se2")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # CAS 漂移
        st, env = self._action("system", "set_enforce",
                               {"on": False, "expected_version": 1},
                               token=tok, session=sid,
                               operation_id="op-se3")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # root-only
        st, env = self._action("system", "set_enforce",
                               {"on": "yes", "expected_version": 1},
                               token=root, operation_id="op-se4")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # on 须 bool


class TestP3OpsDocs(_OpsHttpBase):
    def test_doc_regen_exact_and_old_docs_stable(self):  # Req: F378
        doc = self.app.catalog_document()
        self.assertEqual(render_operations_markdown(doc),
                         (DOCS / "v4-operations.md").read_text(
                             encoding="utf-8"))
        for name, fn in (("v4-identity.md", render_identity_markdown),
                         ("v4-task.md", render_task_markdown),
                         ("v4-mailbox.md", render_message_markdown),
                         ("v4-workflow.md", render_workflow_markdown),
                         ("v4-response-review-completion.md",
                          render_response_review_completion_markdown),
                         ("v4-timer-approval-collab.md",
                          render_timer_approval_collab_markdown),
                         ("v4-plan-read-model.md",
                          render_plan_read_model_markdown)):
            self.assertEqual(fn(doc), (DOCS / name).read_text(
                encoding="utf-8"), name)  # 七旧文档全目录下逐字节稳定

    def test_doc_subset_16_and_static_semantics(self):  # Req: F378
        text = (DOCS / "v4-operations.md").read_text(encoding="utf-8")
        self.assertIn("catalog_version: 16", text)  # 子集恰 16 动作
        for act in ("wiki.write", "wiki.get", "wiki.list", "wiki.delete",
                    "repo.get", "repo.list", "repo.set_dormant",
                    "artifact.get", "artifact.list", "event.list",
                    "event.report", "ledger.get", "ledger.export",
                    "ledger.switch", "ledger.rollback",
                    "system.set_enforce"):
            self.assertIn(f"| {act} |", text, act)
        for act in ("system.status", "task.create", "plan.create",
                    "message.create", "timer.create", "approval.create",
                    "review.run", "workflow.get"):
            self.assertNotIn(f"| {act} |", text, act)  # 其他面不混入
        for frag in ("mode=create|replace|append", "tombstone",
                     "handoff/", "write_service_owned",
                     "无 actor/role 参数", "art-16hex", "tail_bytes",
                     "scrub", "gate_deny|auth_denied|plugin_error",
                     "record_internal 不入目录", "expected_head",
                     "自指", "expected_version", "root-only",
                     "零 manifest/零 FS/零 operation",
                     "留身份面不入本文档"):
            self.assertIn(frag, text, frag)  # 静态规范段语义在案

    def test_probe_operations_dynamic_and_identity_stable(self):  # Req: F378
        repo = (DOCS / "v4-operations.md").read_text(encoding="utf-8")
        cat = ApiCatalog()
        for res in ("wiki", "repo", "artifact", "event", "ledger"):
            cat.register(ActionSpec(resource=res, action="probe",
                                    entry=res, mutation=False,
                                    roles=("root",)))
        cat.register(ActionSpec(resource="system", action="set_enforce",
                                entry="system", mutation=True,
                                roles=("root",)))
        doc = cat.catalog_document()
        text = render_operations_markdown(doc)
        for act in ("wiki.probe", "repo.probe", "artifact.probe",
                    "event.probe", "ledger.probe", "system.set_enforce"):
            self.assertIn(f"| {act} |", text, act)  # 资源全吸收
        self.assertNotEqual(text, repo)
        self.assertNotIn("| system.status |", text)  # deny status 恒在
        identity = render_identity_markdown(doc)
        for probe in ("| wiki.probe |", "| repo.probe |",
                      "| artifact.probe |", "| event.probe |",
                      "| ledger.probe |", "| system.set_enforce |"):
            self.assertNotIn(probe, identity)  # probe 不入身份面
        self.assertIn("catalog_version: 0", identity)  # 零吸入（有 allow
        # 闸——无闸时 system.set_enforce 会入身份面使版本 1）
        for other in (render_task_markdown(doc),
                      render_message_markdown(doc),
                      render_workflow_markdown(doc),
                      render_response_review_completion_markdown(doc),
                      render_timer_approval_collab_markdown(doc),
                      render_plan_read_model_markdown(doc)):
            for probe in ("| wiki.", "| repo.", "| artifact.", "| event.",
                          "| ledger.", "| system.set_enforce"):
                self.assertNotIn(probe, other)  # 六旧 renderer 拒 ops 资源


class TestP3OpsMcp(_OpsHttpBase):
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

    def test_tools_list_69_and_ops_roundtrip(self):  # Req: F378/F382
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(len(tools), 69)  # 通用壳零改动：恰全目录 69 工具
        for name in ("wiki_write", "wiki_delete", "repo_set_dormant",
                     "artifact_get", "artifact_list", "event_list",
                     "event_report", "ledger_get", "ledger_export",
                     "ledger_switch", "ledger_rollback",
                     "system_set_enforce"):
            self.assertIn(name, tools, name)
        self.assertIn("expected_version",
                      tools["wiki_write"]["inputSchema"]["required"])
        self.assertIn("expected_head",
                      tools["ledger_switch"]["inputSchema"]["required"])
        out = self.mcp.call("wiki_write", {
            "path": "notes/mcp.md", "mode": "create", "content": "c",
            "expected_version": 0, "operation_id": "op-mcp-o1",
            "_meta": {"agora": {"token": self.root_token}}})
        env = out["result"]["structuredContent"]
        self.assertEqual(env["ok"], True)
        self.assertTrue(env["meta"]["request_id"])  # request_id 往返
        out = self.mcp.call("wiki_get", {
            "path": "notes/mcp.md",
            "_meta": {"agora": {"token": self.root_token}}})
        env = out["result"]["structuredContent"]
        self.assertEqual((env["ok"], env["result"]["content"]), (True, "c"))


# ---- P3 全量出口（Req: F378；素材＝/tmp/opencode/p3-knowledge-ingest-draft.md）----

OPS_TITLE = "## API v4 P3 Operations Boundaries"
OPS_FACTS = {
    "Wiki (implemented F371)": ["handoff/", "service-owned"],
    "Repo (implemented F372)": ["dormant", "path-keyset"],
    "Artifact (implemented F373)": ["art IDs", "meta.json size gate"],
    "Event (implemented F375)": ["machine kinds", "record_internal"],
    "Ledger (implemented F376)": ["expected_head", "self-switch"],
    "System (implemented F377)": ["set_enforce", "root-only CAS"],
}


def _section(page, title):
    start = page.index(title)
    end = page.find("\n## ", start + 1)
    return page[start:end if end != -1 else len(page)]


def _line(text, needle):
    return next((ln for ln in text.splitlines() if needle in ln), None)


class TestP3Exit(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.index = INDEX.read_text(encoding="utf-8")
        cls.log = LOG.read_text(encoding="utf-8")
        cls.req = REQ.read_text(encoding="utf-8")
        cls.ops = _section(cls.page, OPS_TITLE)

    def test_ops_section_implemented_facts(self):  # Req: F378
        title = self.ops.splitlines()[0]
        self.assertIn("F371–F377", title)
        self.assertIn("implemented", title)
        self.assertIn("F378 transport implemented", title)
        self.assertNotIn("planned, not yet implemented", self.ops)
        for anchor, keys in OPS_FACTS.items():
            line = _line(self.ops, anchor)
            self.assertIsNotNone(line, f"ops 节缺事实行: {anchor}")
            for k in keys:
                self.assertIn(k, line, f"{anchor} 缺要点: {k}")
        self.assertIn("Final P3 catalog", self.ops)
        self.assertIn("68 actions = P2 46 + plan 6 + operations 16",
                      self.ops)

    def test_f375_renumber_evidence_recorded(self):  # Req: F378
        line = _line(self.ops, "moved from F374 to F375")
        self.assertIsNotNone(line)  # 迁号恢复证据在案（add/add 撞号）
        self.assertIn("unrelated mail", line)

    def test_f378_gate_evidence_recorded(self):  # Req: F378
        line = _line(self.ops, "F378 exit evidence")
        self.assertIsNotNone(line)  # 出口证据按真实结果落稿
        for k in ("68 actions", "catalog_version"):
            self.assertIn(k, line)

    def test_no_f37x_planned_residual(self):  # Req: F378——零残留
        import re
        for line_ in self.page.splitlines():
            if re.search(r"F37[1-7]", line_) and (
                    "planned" in line_
                    or "not yet implemented" in line_):
                self.assertIn("implemented", line_, line_)

    def test_index_and_log_registered(self):  # Req: F378
        p3 = _line(self.index, "API v4 P3 plan/read-model")
        self.assertIsNotNone(p3, "index 缺 P3 决策行")
        self.assertIn("68", p3)
        self.assertNotIn("不得标成 implemented", p3)  # 过时边界已更新
        module = _line(self.index, "| interface-surfaces |")
        for k in ("F378", "F370", "F338"):
            self.assertIn(k, module, f"模块行缺: {k}")
        self.assertIn("F378", self.log)
        self.assertIsNotNone(
            _line(self.log, "[2026-12-15] ingest | interface-surfaces"))

    def test_f378_req_entry_phase_exit(self):  # Req: F378
        for section in ("需求", "方案", "边界", "断言", "验收", "阶段出口"):
            self.assertIn(section, self.req, f"F378.md 缺节: {section}")
        self.assertIn("68", self.req)
        self.assertIn("16", self.req)
        self.assertIn("F371", self.req)  # 阶段出口实现链

    def test_code_anchors_exist(self):  # Req: F378——仓内真源互锁
        http = (REPO / "agorad/transport/http_v4.py").read_text(
            encoding="utf-8")
        self.assertIn("class P3OpsHttpV4(PlanHttpV4):", http)
        catalog = (REPO / "agorad/api/catalog.py").read_text(
            encoding="utf-8")
        self.assertIn("def render_operations_markdown", catalog)
        self.assertTrue((DOCS / "v4-operations.md").is_file())
        from agorad.transport import http_v4
        total = sum(len(t) for t in (
            http_v4._ACTION_TABLE, http_v4._TASK_ACTION_TABLE,
            http_v4._DISPATCH_ACTION_TABLE,
            http_v4._MESSAGE_ACTION_TABLE, http_v4._WORKFLOW_ACTION_TABLE,
            http_v4._P2B_ACTION_TABLE, http_v4._P2C_ACTION_TABLE,
            http_v4._PLAN_ACTION_TABLE, http_v4._P3OPS_ACTION_TABLE))
        self.assertEqual(total, 69)


if __name__ == "__main__":
    unittest.main()
