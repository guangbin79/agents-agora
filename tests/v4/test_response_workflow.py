"""Req: F344 — ResponseWorkflow 消息路由/唤醒/outbox 恢复测试。

先红后绿：task 消息 create 时路由 owner/assignee、respond 恒按消息
to_principal 当前 active binding session 投递（不重路由）；direct coord
唤醒当前 session、离线 no_session 成功终态（pull 即投递面）且 ack cursor
零动；peer/staff skipped 零 run 零 inject；wake 成功恰一次 inject 一次
record（result 五字段、params/canonical 仅 message_id）；绑死 session
Recoverable 穿透——原消息/cursor 不变、outbox 零记录，重试（同/异
operation_id）成功不重复 inject；同 message 既有 response run 时同/异
operation_id 均只一次 outbox 效果、重放稳定（restart 后从 finish 记录
回放，在飞 run 跨实例 resume 补投）；无 wake 仅记录不 inject。
"""
import hashlib
import json
import unittest

from agorad.access.effect_runner import RecoverableEffectError
from agorad.api import ApiError
from agorad.application import OperationService
from agorad.application.identity import IdentityService
from agorad.application.mailbox import MailboxService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec, WorkflowName
from agorad.workflows.registry import SYSTEM_PRINCIPAL, WorkflowRegistry
from agorad.workflows.response import RESPONSE_EFFECT, ResponseWorkflow
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, WORK = "pr-root", "pr-disp", "pr-work"


class FakeSessions:
    """inject/alive 鸭子面：inject 记账、alive 集合可控。"""

    def __init__(self):
        self.injected = []
        self.alive_map = {}

    def inject(self, sid, text):
        self.injected.append((sid, text))
        return True

    def alive(self, sid):
        return self.alive_map.get(sid, True)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW)
        self.mbox = MailboxService(self.store, self.ops, clock=lambda: NOW)
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.sessions = FakeSessions()
        self.identity = IdentityService(self.store, self.ops,
                                        home=self.home.path,
                                        clock=lambda: NOW)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (WORK, "worker")):
                self.store.put_principal(pid, role)

    # ---- 装置 ----

    def bind(self, pid, sid, active=True):
        cur = self.store.get_session_binding(pid)
        with self.store.uow():
            self.store.put_session_binding(
                pid, sid, (cur["version"] + 1) if cur else 1, active=active)

    def make_task(self, owner=ROOT, assignee=WORK, tid="ag-t1"):
        t = self.tasks.create(owner, "root",
                              TaskCreateSpec(goal="g", execution={}), "op-t")
        if assignee:
            t = self.tasks.assign_for_dispatch(t.id, assignee, t.version)
        return t

    def send(self, actor, role, op, **params):
        params.setdefault("channel", "task")
        params.setdefault("kind", "note")
        params.setdefault("body", "b")
        return self.mbox.create(actor, role, params, op)

    def seed(self, mid, *, channel="task", kind="note", to=DISP,
             frm=ROOT, task_id=None, body="b", wake=True):
        d = {"id": mid, "sequence": 0, "channel": channel, "kind": kind,
             "task_id": task_id, "repo": None, "from_principal_id": frm,
             "to_principal_id": to, "body": body, "tag": None,
             "created_at_ms": NOW, "wake": wake}
        with self.store.uow():
            return self.store.put_message_v4(d)

    def make_wf(self):
        self.wf = ResponseWorkflow(
            self.registry, self.ops, identity=self.identity,
            sessions=self.sessions, clock=lambda: NOW)
        return self.wf

    def respond(self, mid, op="op-r", wf=None):
        return (wf or self.wf).respond(mid, op)

    def response_runs(self, mid):
        return [r for r in self.store.workflow_runs_all()
                if r["name"] == WorkflowName.RESPONSE.value
                and r["task_id"] == mid]

    def effect_op(self, run_id, idx=0):
        return self.store.get_operation(
            SYSTEM_PRINCIPAL, RESPONSE_EFFECT, f"{run_id}-start-1-{idx}")

    def start_op(self, op="op-r"):
        return self.store.get_operation(SYSTEM_PRINCIPAL, "response_start",
                                        op)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")


class TestRouting(_Base):
    def test_task_create_routes_owner_assignee_respond_uses_current(self):  # Req: F344
        t = self.make_task()  # owner=ROOT assignee=WORK
        q = self.send(WORK, "worker", "op-q", kind="question",
                      task_id=t.id)  # create 时路由→owner
        self.assertEqual(q["to_principal_id"], ROOT)
        a = self.send(ROOT, "root", "op-a", kind="answer",
                      task_id=t.id)  # create 时路由→assignee
        self.assertEqual(a["to_principal_id"], WORK)
        self.bind(ROOT, "s-1")
        self.bind(ROOT, "s-2")  # rebind 在 respond 前——投递看当前 binding
        self.make_wf()
        out = self.respond(q["id"], "op-rq")
        self.assertEqual([s for s, _ in self.sessions.injected], ["s-2"])
        self.assertIn("b", self.sessions.injected[0][1])  # 注入文本携消息体
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["run"].task_id, q["id"])  # run.task_id=message_id
        self.assertEqual(out["run"].name.value, "response")

    def test_direct_coord_wakes_current_session_offline_pull(self):  # Req: F344
        c1 = self.send(ROOT, "root", "op-c1", channel="direct", kind="coord",
                       to_principal_id=DISP)
        self.bind(DISP, "s-d")
        self.make_wf()
        out = self.respond(c1["id"], "op-r1")
        self.assertEqual(out["run"].state.value, "succeeded")
        result = self.effect_op(out["run"].id).result["result"]
        self.assertEqual(result["session_at_execution"], "s-d")
        # 离线（binding 弃 active）：no_session 成功终态，pull 即投递面
        self.bind(DISP, "s-d", active=False)
        c2 = self.send(ROOT, "root", "op-c2", channel="direct", kind="coord",
                       to_principal_id=DISP)
        out2 = self.respond(c2["id"], "op-r2")
        self.assertEqual(out2["run"].state.value, "succeeded")
        result2 = self.effect_op(out2["run"].id).result["result"]
        self.assertEqual((result2["status"], result2["session_at_execution"]),
                         ("no_session", None))
        self.assertEqual(len(self.sessions.injected), 1)  # 仅第一条真 inject
        pulled = self.mbox.pull(DISP, "dispatcher")
        self.assertEqual([i["id"] for i in pulled["items"]],
                         [c1["id"], c2["id"]])  # pull 即投递面
        self.assertEqual(pulled["inbox"], {"last_ack_sequence": 0,
                                           "cursor_version": 0})  # 零推进

    def test_peer_staff_skipped_no_run_no_inject(self):  # Req: F344
        peer = self.seed("msg-peer", channel="peer", kind="note", to=None)
        staff = self.seed("msg-staff", channel="staff", kind="note", to=None)
        self.bind(DISP, "s-1")
        self.make_wf()
        for mid in (peer["id"], staff["id"]):
            out = self.respond(mid)
            self.assertTrue(out.get("skipped"))
        self.assertEqual(self.response_runs(peer["id"]), [])
        self.assertEqual(self.response_runs(staff["id"]), [])
        self.assertEqual(self.sessions.injected, [])
        self.assertIsNone(self.start_op("op-r"))


class TestWakeOutbox(_Base):
    def test_wake_success_single_inject_single_record(self):  # Req: F344
        mid = self.seed("msg-w")["id"]  # task note wake=True to=DISP
        self.bind(DISP, "s-1")
        self.make_wf()
        out = self.respond(mid, "op-a")
        self.assertFalse(out["replayed"])
        self.assertEqual(len(self.sessions.injected), 1)  # 一次 inject
        rec = json.loads(self.effect_op(out["run"].id).payload)
        self.assertEqual(rec["payload"]["params"], {"message_id": mid})
        result = self.effect_op(out["run"].id).result["result"]
        self.assertEqual(sorted(result),
                         ["body_hash", "message_id", "session_at_execution",
                          "status", "to_principal"])  # 五字段定形
        self.assertEqual((result["message_id"], result["to_principal"],
                          result["session_at_execution"], result["status"]),
                         (mid, DISP, "s-1", "woken"))
        self.assertEqual(result["body_hash"],
                         hashlib.sha256(b"b").hexdigest())
        start = self.start_op("op-a")
        self.assertEqual(json.loads(start.payload)["payload"],
                         {"message_id": mid})  # canonical 仅 message_id
        self.assertEqual(start.result["effect_result"], out["effect_result"])

    def test_dead_session_recoverable_pending_retry_no_reinject(self):  # Req: F344
        mid = self.seed("msg-x")["id"]
        self.bind(DISP, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        self.make_wf()
        with self.assertRaises(RecoverableEffectError):
            self.respond(mid, "op-a")
        run = self.response_runs(mid)[0]
        self.assertEqual(run["state"], "waiting")  # 原地等重试
        msg = self.store.get_message_v4(mid)
        self.assertEqual((msg["body"], msg["to_principal_id"], msg["wake"]),
                         ("b", DISP, True))  # 原消息不动
        cur = self.store.get_inbox_cursor(DISP)
        self.assertEqual((cur["last_ack_sequence"], cur["cursor_version"]),
                         (0, 0))  # cursor 不动
        self.assertIsNone(self.effect_op(run["id"]))  # outbox pending 零记录
        self.assertEqual(self.sessions.injected, [])  # 未 inject
        # 重试（同/异 operation_id）：成功恰一次 inject
        self.sessions.alive_map["s-dead"] = True
        out = self.respond(mid, "op-a")
        self.assertEqual(len(self.sessions.injected), 1)
        self.assertEqual(out["run"].state.value, "succeeded")
        out2 = self.respond(mid, "op-b")
        self.assertTrue(out2["replayed"])
        self.assertEqual(out2["effect_result"], out["effect_result"])
        self.assertEqual(len(self.sessions.injected), 1)  # 不重复 inject

    def test_no_active_binding_no_session_succeeds(self):  # Req: F344
        mid = self.seed("msg-n")["id"]  # DISP 无任何 binding
        self.make_wf()
        out = self.respond(mid, "op-a")
        self.assertEqual(out["run"].state.value, "succeeded")  # 不炸
        result = self.effect_op(out["run"].id).result["result"]
        self.assertEqual((result["status"], result["session_at_execution"]),
                         ("no_session", None))
        self.assertEqual(self.sessions.injected, [])

    def test_no_wake_records_without_inject(self):  # Req: F344
        mid = self.seed("msg-quiet", wake=False)["id"]
        self.bind(DISP, "s-1")
        self.make_wf()
        out = self.respond(mid, "op-a")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["effect_result"], {})  # 空 plan 仅记录
        self.assertEqual(self.sessions.injected, [])
        self.assertIsNotNone(self.start_op("op-a"))


class TestDedupReplay(_Base):
    def test_rebind_keeps_canonical_replay_stable(self):  # Req: F344
        mid = self.seed("msg-r")["id"]
        self.bind(DISP, "s-1")
        self.make_wf()
        first = self.respond(mid, "op-a")
        self.bind(DISP, "s-2")  # rebind 改变 to session
        again = self.respond(mid, "op-b")  # 异 operation_id 命中既有 run
        self.assertTrue(again["replayed"])
        self.assertEqual(again["run"].id, first["run"].id)
        self.assertEqual(again["effect_result"], first["effect_result"])
        self.assertEqual([s for s, _ in self.sessions.injected], ["s-1"])
        self.assertEqual(len(self.response_runs(mid)), 1)  # 不建新 run
        rec = json.loads(self.start_op("op-a").payload)["payload"]
        self.assertEqual(rec, {"message_id": mid})  # canonical 无 to/session
        self.assertTrue(self.respond(mid, "op-a")["replayed"])  # 同 op 同形

    def test_restart_replays_finish_and_resumes_inflight(self):  # Req: F344
        mid = self.seed("msg-z")["id"]
        self.bind(DISP, "s-1")
        self.make_wf()
        first = self.respond(mid, "op-a")
        # restart：全新 registry/workflow 实例（同 store）
        wf2 = ResponseWorkflow(WorkflowRegistry(self.store, clock=lambda: NOW),
                               self.ops, identity=self.identity,
                               sessions=self.sessions, clock=lambda: NOW)
        out = self.respond(mid, "op-z", wf=wf2)
        self.assertTrue(out["replayed"])  # 完成后 replay 返回首 result
        self.assertEqual(out["effect_result"], first["effect_result"])
        self.assertEqual(len(self.sessions.injected), 1)  # 不重复 inject
        # 在飞跨 restart：死亡 session 留 waiting，新实例 resume 补投
        mid2 = self.seed("msg-y")["id"]
        self.bind(DISP, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        with self.assertRaises(RecoverableEffectError):
            self.respond(mid2, "op-p")
        self.sessions.alive_map["s-dead"] = True
        wf3 = ResponseWorkflow(WorkflowRegistry(self.store, clock=lambda: NOW),
                               self.ops, identity=self.identity,
                               sessions=self.sessions, clock=lambda: NOW)
        out3 = self.respond(mid2, "op-q", wf=wf3)
        self.assertEqual(out3["run"].state.value, "succeeded")
        self.assertEqual(len(self.sessions.injected), 2)  # resume 恰补一次

    def test_input_gates_zero_side_effects(self):  # Req: F344
        self.make_wf()
        self._code(lambda: self.respond("", "op-r"), "invalid_argument")
        self._code(lambda: self.respond("msg-x", ""), "invalid_argument")
        self._code(lambda: self.respond("msg-x", "a:b"), "invalid_argument")
        self._code(lambda: self.respond("msg-missing", "op-r"), "not_found")
        self.assertEqual(self.store.workflow_runs_all(), [])  # 零 run
        self.assertIsNone(self.start_op("op-r"))
