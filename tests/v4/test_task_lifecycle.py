"""Req: F330 — 显式 start/cancel：busy/force 与门内 queued（先红后绿）。
"""
import unittest

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.task import GateState, TaskService, WorkerBusy
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec, TaskResource, TaskState
from tests import v3_harness as harness

NOW = 1_700_000_000_000


class _Base(unittest.TestCase):

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.svc = self._service()
        with self.store.uow():
            self.store.put_principal("pr-w1", "worker")
            self.store.put_principal("pr-w2", "worker")
            self.store.put_principal("pr-d1", "dispatcher")

    def _service(self, **kw):
        return TaskService(self.store, self.ops, clock=lambda: self.now, **kw)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_record(self, actor, op):
        self.assertIsNone(self.store.get_operation(actor, "task_cancel", op))

    def _put_raw(self, tid, state="dispatched", **kw):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": kw.pop("owner", "pr-root"),
             "updated_at_ms": kw.pop("updated_at_ms", NOW), "version": 0}
        d.update(kw)
        with self.store.uow():
            self.store.put_task_v4(d)
        return self.svc.get("pr-root", "root", tid)

    def _dispatched(self, tid="ag-t1", worker="pr-w1"):
        """todo 建单→内部派发：真实 dispatched＋assignee 面走全管道。"""
        t = self.svc.create("pr-root", "root", TaskCreateSpec(goal="g"),
                            f"op-create-{tid}")
        return self.svc.assign_for_dispatch(t.id, worker, 1)


class TestStart(_Base):
    def test_assignee_worker_only(self):  # Req: F330
        t = self._dispatched()
        self._code(lambda: self.svc.start("pr-root", "root", t.id, 2, "s1"),
                   "unauthorized")
        self._code(lambda: self.svc.start("pr-d1", "dispatcher", t.id, 2,
                                          "s2"), "unauthorized")
        self._code(lambda: self.svc.start("pr-w2", "worker", t.id, 2, "s3"),
                   "unauthorized")  # 其他 worker 非 assignee
        self._code(lambda: self.svc.start("pr-w1", "dispatcher", t.id, 2,
                                          "s4"), "unauthorized")  # role 错
        self._code(lambda: self.svc.start("pr-w1", "worker", "ag-nope", 1,
                                          "s5"), "not_found")
        # direct owner 非 assignee 亦拒（start 权限仅认 assignee＋worker）
        t2 = self._put_raw("ag-o", state="dispatched", owner="pr-w1")
        self._code(lambda: self.svc.start("pr-w1", "worker", t2.id, 1, "s0"),
                   "unauthorized")

    def test_three_legal_start_states(self):  # Req: F330
        for i, state in enumerate(("dispatched", "verify_failed",
                                   "reopened")):
            with self.subTest(state):
                t = self._put_raw(f"ag-s{i}", state=state,
                                  assignee_principal_id="pr-w1")
                out = self.svc.start("pr-w1", "worker", t.id, 1, f"op-{i}")
                self.assertEqual((out.state, out.version),
                                 (TaskState.RUNNING, 2))

    def test_running_idempotent_no_version_bump(self):  # Req: F330
        t = self._dispatched()
        first = self.svc.start("pr-w1", "worker", t.id, 2, "op-run")
        self.assertEqual((first.state, first.version, first.updated_at_ms),
                         (TaskState.RUNNING, 3, NOW))  # 全管道成功面
        again = self.svc.start("pr-w1", "worker", t.id, 2, "op-run")
        self.assertEqual(again, first)  # 同键重放
        other = self.svc.start("pr-w1", "worker", t.id, 3, "op-run2")
        self.assertEqual(other, first)  # 预读幂等：当前 resource 不增版
        self.assertIsNone(self.store.get_operation("pr-w1", "task_start",
                                                   "op-run2"))  # 零记录
        self.assertEqual(len(self.store.task_v4_versions(t.id)), 3)

    def test_illegal_states_zero_side_effect(self):  # Req: F330
        for i, state in enumerate(("todo", "done", "blocked", "merged",
                                   "closed", "cancelled")):
            with self.subTest(state):
                t = self._put_raw(f"ag-x{i}", state=state,
                                  assignee_principal_id="pr-w1")
                self._code(lambda tid=t.id: self.svc.start(
                    "pr-w1", "worker", tid, 1, "op-bad"), "state_conflict")
                self.assertIsNone(self.store.get_operation(
                    "pr-w1", "task_start", "op-bad"))
                self.assertEqual(len(self.store.task_v4_versions(t.id)), 1)

    def test_permission_gate_precedes_state(self):  # Req: F330
        # 权限闸先于状态预读：无 assignee 终态任务报 unauthorized
        t = self._put_raw("ag-m", state="merged")
        self._code(lambda: self.svc.start("pr-w2", "worker", t.id, 1,
                                          "op-bad"), "unauthorized")
        self.assertIsNone(self.store.get_operation("pr-w2", "task_start",
                                                   "op-bad"))


class TestCancel(_Base):
    def test_root_and_owner_can_cancel(self):  # Req: F330
        t = self._put_raw("ag-r1", state="running", owner="pr-d1",
                          assignee_principal_id="pr-w1")
        out = self.svc.cancel("pr-d1", "dispatcher", t.id, 1, "op-cd")
        self.assertEqual(out.state, TaskState.CANCELLED)  # dispatcher owner
        t2 = self._put_raw("ag-r2", state="running", owner="pr-d1",
                           assignee_principal_id="pr-w1")
        out = self.svc.cancel("pr-root", "root", t2.id, 1, "op-cr")
        self.assertEqual(out.state, TaskState.CANCELLED)  # root 全量可取消

    def test_worker_direct_owner_ok_foreign_assignee_rejected(self):  # Req: F330
        parent = self.svc.create("pr-root", "root", TaskCreateSpec(goal="p"),
                                 "op-p")
        own = self.svc.create("pr-w1", "worker",
                              TaskCreateSpec(goal="c", execution={
                                  "parent_task_id": parent.id}), "op-own")
        out = self.svc.cancel("pr-w1", "worker", own.id, 1, "op-w1")
        self.assertEqual(out.state, TaskState.CANCELLED)  # worker direct owner
        foreign = self._put_raw("ag-f", state="running", owner="pr-root",
                                assignee_principal_id="pr-w1")
        self._code(lambda: self.svc.cancel("pr-w1", "worker", foreign.id, 1,
                                           "op-bad"), "unauthorized")
        self._code(lambda: self.svc.cancel("pr-d1", "dispatcher", foreign.id,
                                           1, "op-bad2"), "unauthorized")
        self._no_record("pr-w1", "op-bad")

    def test_busy_reject_force_breaks_and_audits(self):  # Req: F330
        seen = []

        def busy(task):
            seen.append(task)
            return True

        svc = self._service(worker_busy=busy)
        t = self._put_raw("ag-b", state="running", owner="pr-root",
                          assignee_principal_id="pr-w1")
        with self.assertRaises(ApiError) as cm:
            svc.cancel("pr-root", "root", t.id, 1, "op-bad")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(cm.exception.details, {"reason": "worker_busy"})
        self.assertEqual(seen[0].id, t.id)  # 注入面收到 TaskResource
        self.assertEqual(svc.get("pr-root", "root", t.id).version, 1)
        self._no_record("pr-root", "op-bad")  # 零副作用零记录
        out = svc.cancel("pr-root", "root", t.id, 1, "op-force", force=True)
        self.assertEqual(out.state, TaskState.CANCELLED)
        rec = self.store.get_operation("pr-root", "task_cancel", "op-force")
        self.assertIn('"force":true', rec.payload)  # forced 入账审计

    def test_terminal_conflict_and_cancelled_idempotent(self):  # Req: F330
        for i, state in enumerate(("merged", "closed")):
            with self.subTest(state):
                t = self._put_raw(f"ag-t{i}", state=state)
                self._code(lambda tid=t.id: self.svc.cancel(
                    "pr-root", "root", tid, 1, "op-bad"), "state_conflict")
                self._no_record("pr-root", "op-bad")
        t = self._put_raw("ag-q", state="running")
        first = self.svc.cancel("pr-root", "root", t.id, 1, "op-q1")
        self.assertEqual(first.state, TaskState.CANCELLED)
        again = self.svc.cancel("pr-root", "root", t.id, 1, "op-q2")
        self.assertEqual(again, first)  # 目标态幂等：当前 resource 不增版
        self.assertEqual(len(self.store.task_v4_versions(t.id)), 2)
        self._no_record("pr-root", "op-q2")

    def test_nonterminal_states_cancelled(self):  # Req: F330
        for i, state in enumerate(("todo", "dispatched", "running",
                                   "verify_failed", "reopened", "blocked")):
            with self.subTest(state):
                t = self._put_raw(f"ag-n{i}", state=state,
                                  assignee_principal_id="pr-w1")
                out = self.svc.cancel("pr-root", "root", t.id, 1, f"op-n{i}")
                self.assertEqual((out.state, out.version),
                                 (TaskState.CANCELLED, 2))

    def test_done_in_gate_queued_idempotent(self):  # Req: F330
        svc = self._service(gate_state=lambda task_id: True)
        t = self._put_raw("ag-g1", state="done", owner="pr-root")
        out = svc.cancel("pr-root", "root", t.id, 1, "op-g1",
                         cancel_reason="gate cancel")
        self.assertEqual((out.state, out.cancel_state, out.version),
                         (TaskState.DONE, "queued", 2))
        self.assertEqual(out.cancel_reason, "gate cancel")
        again = svc.cancel("pr-root", "root", t.id, 1, "op-g2")
        self.assertEqual(again, out)  # 重复 queued：幂等不重复写
        self.assertEqual(len(self.store.task_v4_versions(t.id)), 2)
        self._no_record("pr-root", "op-g2")
        t2 = self._put_raw("ag-g2", state="done", owner="pr-root")
        out = svc.cancel("pr-root", "root", t2.id, 1, "op-gf", force=True)
        self.assertEqual((out.state, out.cancel_state),
                         (TaskState.DONE, "queued"))  # force 仅作用 busy 闸

    def test_queued_settles_after_gate_exit(self):  # Req: F330
        # queued→门退→再取消：结算清 queued 面，reason 缺席保留已入账值
        svc = self._service(gate_state=lambda task_id: True)
        t = self._put_raw("ag-gs", state="done", owner="pr-root")
        svc.cancel("pr-root", "root", t.id, 1, "op-q", cancel_reason="hold")
        out = self._service().cancel("pr-root", "root", t.id, 2, "op-settle")
        self.assertEqual((out.state, out.cancel_state, out.version),
                         (TaskState.CANCELLED, None, 3))
        self.assertEqual(out.cancel_reason, "hold")  # 缺席不覆写

    def test_done_out_of_gate_cancelled(self):  # Req: F330
        t = self._put_raw("ag-g3", state="done", owner="pr-root")
        out = self.svc.cancel("pr-root", "root", t.id, 1, "op-g3")
        self.assertEqual((out.state, out.cancel_state, out.version),
                         (TaskState.CANCELLED, None, 2))

    def test_busy_not_consulted_on_gate_queued_path(self):  # Req: F330
        # 门内 queued＝排队面不打断 worker：busy 不拦、force 无关（§4）
        svc = self._service(worker_busy=lambda task: True,
                            gate_state=lambda task_id: True)
        t = self._put_raw("ag-g4", state="done", owner="pr-root")
        out = svc.cancel("pr-root", "root", t.id, 1, "op-g4")
        self.assertEqual((out.state, out.cancel_state),
                         (TaskState.DONE, "queued"))

    def test_cancel_reason_validation_and_roundtrip(self):  # Req: F330
        t = self._put_raw("ag-cr", state="running", owner="pr-root")
        self._code(lambda: self.svc.cancel("pr-root", "root", t.id, 1,
                                           "op-bad", cancel_reason=7),
                   "invalid_argument")
        out = self.svc.cancel("pr-root", "root", t.id, 1, "op-cr",
                              cancel_reason="no longer needed")
        self.assertEqual(out.cancel_reason, "no longer needed")
        row = GitStore(self.home.state).get_task_v4(t.id)  # store 回放不丢
        self.assertEqual((row["state"], row["cancel_reason"]),
                         ("cancelled", "no longer needed"))
        self.assertNotIn("cancel_state", row)

    def test_queued_fields_survive_store_replay(self):  # Req: F330
        svc = self._service(gate_state=lambda task_id: True)
        t = self._put_raw("ag-qr", state="done", owner="pr-root")
        out = svc.cancel("pr-root", "root", t.id, 1, "op-qr",
                         cancel_reason="wait gate")
        self.assertEqual((out.state, out.cancel_state), (TaskState.DONE,
                                                         "queued"))
        fresh = GitStore(self.home.state)
        row = fresh.get_task_v4(t.id)  # 新 store 实例回放不丢
        self.assertEqual((row["state"], row["cancel_state"],
                          row["cancel_reason"]),
                         ("done", "queued", "wait gate"))
        self.assertEqual(self.svc.get("pr-root", "root", t.id).cancel_state,
                         "queued")

    def test_argument_validations(self):  # Req: F330
        t = self._put_raw("ag-v", state="running", owner="pr-root",
                          assignee_principal_id="pr-w1")
        bads = [
            lambda: self.svc.start("pr-w1", "worker", t.id, True, "op-b"),
            lambda: self.svc.start("pr-w1", "worker", t.id, "1", "op-b"),
            lambda: self.svc.start("pr-w1", "worker", "", 1, "op-b"),
            lambda: self.svc.start("pr-w1", "worker", t.id, 1, "a:b"),
            lambda: self.svc.start("pr-w1", "boss", t.id, 1, "op-b"),
            lambda: self.svc.cancel("pr-root", "root", t.id, 1, "op-b", force=1),
            lambda: self.svc.cancel("pr-root", "root", t.id, 1.0, "op-b"),
            lambda: self.svc.cancel("pr-root", "root", t.id, 1, "a:b"),
            lambda: self.svc.cancel("pr-root", "root", "", 1, "op-b"),
            lambda: self.svc.cancel("pr-root", "boss", t.id, 1, "op-b"),
        ]
        for fn in bads:
            self._code(fn, "invalid_argument")
        self._code(lambda: self.svc.cancel("pr-root", "root", "ag-nope", 1,
                                           "op-b"), "not_found")


class TestModelAndInjection(unittest.TestCase):
    def test_protocols_and_model_defaults(self):  # Req: F330
        self.assertTrue(isinstance(lambda task: False, WorkerBusy))
        gate = type("G", (), {"in_gate": staticmethod(lambda tid: False)})()
        self.assertTrue(isinstance(gate, GateState))
        d = TaskResource(id="t", version=1, state=TaskState.TODO, title="t",
                         goal="g", owner_principal_id="p")
        self.assertEqual((d.cancel_state, d.cancel_reason), (None, None))


if __name__ == "__main__":
    unittest.main()
