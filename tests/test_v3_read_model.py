"""Req: F266 — 读模型三缺口补齐（真实服务夹具，先红后绿）。

断言清单（任务页 ag-2ab939，逐条机械判定）：
a 带 group 的任务：裸面 board(task) 的 task.group 等于建单值。
b cancel 后明细含 cancel_reason 原文；no-op 归档后含 noop_confirmed
  前缀的原因；blocked 任务同理露出 blocked_reason。
c 门内排队取消后明细 pending_cancel 为 true；从未进门的行不含该键
  （与 in_gate 同规则）。
d approval_request 后裸面 board(task).approvals 列出该审批（id、
  status=pending、deadline_ms）；approval_reply 后 status=approved。
e legacy /board 单任务响应键集不变（无 timers/approvals 注入）。
f golden 键集锚（v3_contract_golden.json board_detail_view）：恒在键
  含 group/cancel_reason/blocked_reason，门体键含 pending_cancel。
g ./agora 模块 docstring 不再含「零直读状态文件」且含 view/（源级锚）。
"""
import dataclasses
import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from agorad import httpface, approvalsvc, compose, domain, serverv3
from agorad.domain import GateState, Task
from tests import v3_harness as harness
from tests.test_v3_server import BRANCH, C, AnchorStub, GitxStub, RunnerStub

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads(
    (ROOT / "tests" / "fixtures" / "v3_contract_golden.json").read_text(
        encoding="utf-8"))


class FakeClock:
    def __init__(self, ms=1_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, delta_ms):
        self.ms += delta_ms


class OcStub:
    def __init__(self):
        self.injects = []

    def create(self, env, boot, title=None, model=None):
        return "ses-w1"

    def inject(self, sid, text, model=None):
        self.injects.append(("wake", sid, text))
        return True

    def inject_silent(self, sid, text):
        self.injects.append(("silent", sid, text))
        return True

    def inject_notify(self, sid, text):
        self.injects.append(("notify", sid, text))
        return True

    def session(self, sid):
        return {"time": {"updated": 0, "idle": 0}}

    def alive(self, sid):
        return True

    def probe(self):
        return {"oc_version": "stub-oc"}

    def models(self):
        return ["prov/a"]


class _HttpBase(unittest.TestCase):
    """真实服务夹具（test_v3_timers._HttpBase 同款压缩装配）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.runner = RunnerStub()
        self.gitx = GitxStub()
        self.anchors = AnchorStub()
        self.stack = compose.V3Stack(
            self.home.path, oc=self.oc, gitx=self.gitx, runner=self.runner,
            anchor_reader=self.anchors, clock=self.clock)
        self.runner.storage = self.stack.storage
        self.stack.start()
        self.addCleanup(self.stack.close)
        self.server = serverv3.make_server_v3(self.stack)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.addCleanup(self._shutdown)
        self.root = self.stack.root_token

    def _shutdown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, path, body=None, token=None, method="POST"):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Agora-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/{path}",
            data=json.dumps(body or {}).encode() if method == "POST" else None,
            headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def mk(self, goal="g", group=None):
        body = {"goal": goal, "execution": {"project_dir": "/repo"},
                "verify": {"cmd": "true"}}
        if group is not None:
            body["group"] = group
        s, b = self.call("task_create", body, self.root)
        self.assertEqual(s, 200, b)
        return b["task"]

    def to_running(self, tid):
        s, b = self.call("task_dispatch", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)
        row = self.stack.storage.get_task(tid)
        s, b = self.call("cred_for_sid", {"sid": row.worker_sid})
        self.assertEqual(s, 200, b)
        wtok = b["token"]
        s, b = self.call("message_post", {"task": tid, "kind": "question",
                                          "body": "开工"}, wtok)
        self.assertEqual(s, 200, b)
        return wtok

    def detail(self, tid):
        s, b = self.call("board", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)
        return b


class TestReadModelF266(_HttpBase):
    def test_a_group_projected(self):  # Req: F266 (a)
        tid = self.mk(group="ops")
        self.assertEqual(self.detail(tid)["task"]["group"], "ops")

    def test_b_cancel_blocked_reasons(self):  # Req: F266 (b)
        tid = self.mk()
        self.stack.tasks.cancel(tid, "root", "root", reason="不需要了")
        self.assertEqual(self.detail(tid)["task"]["cancel_reason"], "不需要了")
        # no-op 归档：原因带 noop_confirmed 前缀（F174 seam 原文透传）
        tid2 = self.mk()
        wtok = self.to_running(tid2)
        self.gitx.contained.add((C, BRANCH))  # 目标支已含 env HEAD＝零提交
        s, b = self.call("message_post",
                         {"task": tid2, "kind": "question",
                          "body": "no-op: 上游已修"}, wtok)
        self.assertEqual(b.get("auto_cancelled"), True, b)
        self.assertEqual(self.detail(tid2)["task"]["cancel_reason"],
                         "noop_confirmed:no-op: 上游已修")
        # blocked 归因露出
        with self.stack.storage.uow():
            self.stack.storage.upsert_task(Task(
                id="ag-blk", state="blocked", title="t", goal="g",
                project_dir="/repo",
                blocked_reason="verify_infra_exhausted:3 连败"))
        self.assertEqual(
            self.detail("ag-blk")["task"]["blocked_reason"],
            "verify_infra_exhausted:3 连败")

    def test_c_pending_cancel_gated_only(self):  # Req: F266 (c)
        tid = self.mk()
        self.to_running(tid)
        with self.stack.storage.uow():  # seed 门内态（门体流转非本单面）
            row = self.stack.storage.get_task(tid)
            self.stack.storage.upsert_task(dataclasses.replace(
                row, state="done", gate=GateState(in_gate=True)))
        s, b = self.call("task_cancel", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)
        d = self.detail(tid)["task"]
        self.assertIs(d["pending_cancel"], True)
        self.assertIs(d["in_gate"], True)
        fresh = self.mk()  # 从未进门：键缺席（与 in_gate 同规则）
        d = self.detail(fresh)["task"]
        self.assertNotIn("pending_cancel", d)
        self.assertNotIn("in_gate", d)

    def test_d_approvals_projection(self):  # Req: F266 (d)
        tid = self.mk()
        self.to_running(tid)
        s, b = self.call("approval_request",
                         {"task": tid, "business_action": "deploy-prod",
                          "reason": "上生产"}, self.root)
        self.assertEqual(s, 200, b)
        aid, deadline = b["approval"], b["deadline_ms"]
        ap = self.detail(tid)["approvals"]
        self.assertEqual(ap["pending"], [{"id": aid, "status": "pending",
                                          "deadline_ms": deadline}])
        s, b = self.call("approval_reply",
                         {"approval_id": aid, "decision": "approve"},
                         self.root)
        self.assertEqual(s, 200, b)
        ap = self.detail(tid)["approvals"]
        self.assertEqual(ap["pending"], [])
        self.assertEqual(ap["recent"][0]["id"], aid)
        self.assertEqual(ap["recent"][0]["status"], "approved")

    def test_bare_face_projection_migrated(self):  # Req: F266 (e) 阶段 3 翻转
        # 单面化阶段 3：/v3 面删除，timers/approvals 投影迁共享分发（裸面在键）
        tid = self.mk()
        self.to_running(tid)
        s, b = self.call("board", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)
        self.assertEqual(sorted(b),
                         ["approvals", "classification", "done_body",
                          "events", "task", "timers"])
        self.assertIn("pending", b["timers"])
        self.assertIn("pending", b["approvals"])


class TestGoldenDetailKeys(unittest.TestCase):
    """Req: F266 (f) — golden 键集锚驱动明细行投影（只增键，不改既有键）。"""

    def test_base_keys_always_in_and_f266_keys_none_default(self):
        row = httpface.task_row_detail(domain.Task(id="ag-9"))
        self.assertEqual(sorted(row),
                         GOLDEN["board_detail_view"]["base_keys"])
        self.assertIsNone(row["group"])
        self.assertIsNone(row["cancel_reason"])
        self.assertIsNone(row["blocked_reason"])

    def test_gated_keys_include_pending_cancel(self):
        row = httpface.task_row_detail(domain.Task(
            id="ag-8", state="done",
            gate=GateState(in_gate=True, pending_cancel=True)))
        self.assertEqual(
            sorted(row),
            sorted(GOLDEN["board_detail_view"]["base_keys"]
                   + GOLDEN["board_detail_view"]["gated_keys"]))
        self.assertIs(row["pending_cancel"], True)
        self.assertIs(row["in_gate"], True)


class TestFullRowAfterCancelReason(unittest.TestCase):
    """full 板行 after/cancel_reason 两键投影（ready 单源取数面）：after＝
    域全列表投影（与明细面 after[0] 单值形态分叉）；cancel_reason 恒在键，
    None 表无（F266 明细面同口径）。"""

    def test_after_list_projection_and_cancel_reason_key(self):
        row = httpface.task_row(domain.Task(id="ag-7", after=("ag-1", "ag-2")))
        self.assertEqual(row["after"], ["ag-1", "ag-2"])
        self.assertIn("cancel_reason", row)
        self.assertIsNone(row["cancel_reason"])
        self.assertEqual(httpface.task_row(
            domain.Task(id="ag-6", cancel_reason="manual"))["cancel_reason"],
            "manual")


class TestProjectionResolvingWindow(unittest.TestCase):
    """Req: F266 — reply 崩窗 RESOLVING 行两列表皆不入（pending＝未决、
    recent＝已决，中缀态不冒充任一；ocr 评审轮 finding 修复锚）。"""

    def test_resolving_in_neither_list(self):
        class _Store:
            def approvals_all(self):
                return [domain.Approval(
                    id="ap-1", task_id="ag-1",
                    state=domain.ApprovalState.RESOLVING, created_ms=1)]

        out = approvalsvc.ApprovalService(_Store(), None).projection("ag-1")
        self.assertEqual(out, {"pending": [], "recent": []})


class TestCliDocstringF266(unittest.TestCase):
    def test_agora_docstring_matches_reality(self):  # Req: F266 (g)
        text = (ROOT / "agora").read_text(encoding="utf-8")
        doc = text.split('"""', 2)[1]
        self.assertNotIn("零直读状态文件", doc)
        self.assertIn("view/", doc)


if __name__ == "__main__":
    unittest.main()
