"""Req: F358 — reverify 基线恢复＋nudge/escalate 收件人事务内复核测试。

reverify ①bump 在 task_lock＋operation mutate 内采集调用前全部 completion
run id 为 baseline_run_ids 入该 operation result；恢复按「当前 run 集－
baseline」差分：settle→final 窗同 op 重试重放终态 run 零第三 run、零重复
verify/notify；bump→建 run 前窗真实恢复恰新建一个；baseline 缺失/非法
fail-closed；cancel 先收口拒。nudge/escalate 窗内 assignee/owner/terminal
漂移 _Fail 回滚零消息零 operation，同 op 干净重试；正常路径与 probe-first
不回退。
"""
import unittest

from agorad.api import ApiError
from agorad.access.completion_gate import CompletionGate
from agorad.application import OperationService
from agorad.application.review import ReviewService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import worker_principal_for_task
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.registry import WorkflowRegistry
from tests import v3_harness as harness
from tests.v4.test_completion_workflow import (COMMIT, FakeGitx, FakeHost,
                                               FakeIdentity, FakeSessions,
                                               NOW)

ROOT, OWNER = "pr-root", "pr-owner"
WORKER, WORK2 = "pr-worker", "pr-worker2"


def put_task(store, **kw):
    """store 直置任务夹具（make_task 同形；version 由 store 派号）。"""
    d = {"id": kw["id"], "version": 0, "state": kw.get("state", "running"),
         "title": "t", "goal": "g", "owner_principal_id": kw.get(
             "owner", OWNER),
         "review_policy": {"mode": "verify_only", "policy_version": 1},
         "delivery": {}, "created_at_ms": NOW, "updated_at_ms": NOW,
         "after": []}
    if kw.get("assignee") is not None:
        d["assignee_principal_id"] = kw["assignee"]
    with store.uow():
        store.put_task_v4(d)
    return d


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.gitx, self.host = FakeGitx(), FakeHost()
        self.review = ReviewService(self.store, self.ops, clock=lambda: NOW)
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                                   host=self.host, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                                 gate_state=self.gate.in_gate,
                                 root_principal_id=ROOT)
        self.dispatch = DispatchWorkflow(
            self.registry, self.tasks, self.ops, gitx=self.gitx,
            sessions=FakeSessions(), identity=FakeIdentity(), notify=None,
            clock=lambda: NOW)
        self.wf = None

    def seed_principals(self):
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (OWNER, "dispatcher"),
                              (WORKER, "worker"), (WORK2, "worker")):
                self.store.put_principal(pid, role)

    def make_completion(self):
        self.wf = CompletionWorkflow(self.registry, self.ops, self.review,
                                     self.gate, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                                 gate_state=self.gate.in_gate,
                                 completion=self.wf, root_principal_id=ROOT)
        return self.wf

    def dispatch_task(self, tid, delivery=None, owner=ROOT):
        self.seed_principals()
        self.make_completion()
        d = {"id": tid, "version": 0, "state": "todo", "title": "t",
             "goal": "g", "owner_principal_id": owner,
             "project_dir": str(self.home.path),
             "review_policy": {"mode": "verify_only", "policy_version": 1},
             "delivery": delivery or {"deliverable": "managed"},
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        with self.store.uow():
            self.store.put_principal(worker_principal_for_task(tid), "worker")
            self.store.put_task_v4(d)
        self.dispatch.start(tid, owner, "root", 1, f"op-disp-{tid}")
        worker = worker_principal_for_task(tid)
        self.tasks.start(worker, "worker", tid, 2, f"op-start-{tid}")
        self.gitx.heads[f"/envs/{tid}-env"] = COMMIT["sha"]
        return worker

    def done_failed(self, tid, delivery=None):
        """complete infra_error→done 驻留＋终态 FAILED run（reverify 起点）。"""
        worker = self.dispatch_task(tid, delivery=delivery)
        self.host.verify_env_outcome = "infra_error"
        done = self.wf.complete(worker, "worker", tid,
                                self.store.get_task_v4(tid)["version"],
                                COMMIT, f"op-c-{tid}")
        self.assertEqual(done["task"].state.value, "done")
        self.assertEqual(done["run"].state.value, "failed")
        return done

    def runs(self, tid):
        return [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid and r["name"] == "completion"]

    def calls(self, label):
        return [c for c in self.host.calls if c[0] == label]

    def msgs(self, tid):
        return [m for m in self.store.messages_v4_all()
                if m["task_id"] == tid]


class TestReverifyBaselineRecovery(_Base):
    def test_external_settle_final_window_same_op_retry(self):  # Req: F358
        tid = "ag-x1"
        done = self.done_failed(tid, delivery={"deliverable":
                                               "external_branch"})
        ver, run1 = done["task"].version, done["run"].id
        self.host.verify_env_outcome = "passed"
        orig_drive = self.wf.drive
        box = {}

        def drive_then_retry(task_id, run_id):
            self.wf.drive = orig_drive  # 仅首 settle 触发一次重试
            out = orig_drive(task_id, run_id)  # awaiting settle＋notify sent
            box["retry"] = self.tasks.reverify(ROOT, "root", task_id, ver,
                                               "op-rv1")
            return out

        self.wf.drive = drive_then_retry
        out = self.tasks.reverify(ROOT, "root", tid, ver, "op-rv1")
        runs = self.runs(tid)
        self.assertEqual(len(runs), 2)  # 零第三 run
        rid = next(r["id"] for r in runs if r["id"] != run1)
        self.assertEqual(out["run"].id, rid)  # run id 一致
        self.assertEqual(box["retry"]["run"].id, rid)
        self.assertEqual([c[3].rsplit("-", 3)[0]
                          for c in self.calls("verify_env")],
                         [run1, rid])  # verify 不重复：每 run 恰一次
        self.assertEqual(self.calls("notify"),
                         [("notify", f"{rid}-notify-await-0")])  # 恰一次
        row = self.store.get_task_v4(tid)
        self.assertEqual(row["version"], ver + 2)  # version 不额外推进
        self.assertEqual(row["delivery"]["status"], "awaiting_external")
        self.assertEqual(row["delivery"]["commit"], COMMIT["sha"])
        self.assertEqual(row["delivery"]["handoff_at"], NOW)  # handoff 单写

    def test_managed_infra_window_same_op_retry(self):  # Req: F358
        tid = "ag-m1"
        done = self.done_failed(tid)
        ver, run1 = done["task"].version, done["run"].id
        orig_drive = self.wf.drive
        box = {}

        def drive_then_retry(task_id, run_id):
            self.wf.drive = orig_drive  # reverify 仍 infra→done/FAILED
            out = orig_drive(task_id, run_id)
            box["retry"] = self.tasks.reverify(ROOT, "root", task_id, ver,
                                               "op-rv2")
            return out

        self.wf.drive = drive_then_retry
        out = self.tasks.reverify(ROOT, "root", tid, ver, "op-rv2")
        runs = self.runs(tid)
        self.assertEqual(len(runs), 2)  # 零第三 run
        rid = next(r["id"] for r in runs if r["id"] != run1)
        self.assertEqual(out["run"].id, rid)
        self.assertEqual(box["retry"]["run"].id, rid)
        self.assertEqual([c[3].rsplit("-", 3)[0]
                          for c in self.calls("verify_env")],
                         [run1, rid])  # 每 run 恰一次零重复
        self.assertEqual(out["task"].state.value, "done")
        self.assertEqual(sorted(r["state"] for r in runs),
                         ["failed", "failed"])  # 原终态不被误认新 run

    def test_bump_run_creation_crash_recovers_exactly_one(self):  # Req: F358
        tid = "ag-m2"
        done = self.done_failed(tid)
        ver, run1 = done["task"].version, done["run"].id
        self.host.verify_env_outcome = "passed"
        orig_ensure = self.wf._ensure_run

        def crash_ensure(task_id):
            raise RuntimeError("crash between bump and run creation")

        self.wf._ensure_run = crash_ensure
        with self.assertRaises(RuntimeError):
            self.tasks.reverify(ROOT, "root", tid, ver, "op-rv3")
        self.wf._ensure_run = orig_ensure
        out = self.tasks.reverify(ROOT, "root", tid, ver, "op-rv3")  # 同 op
        runs = self.runs(tid)
        self.assertEqual(len(runs), 2)  # 恰新建一个
        rid = next(r["id"] for r in runs if r["id"] != run1)
        self.assertEqual(out["run"].id, rid)  # 新 run 完成重验
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual([c[3].rsplit("-", 3)[0]
                          for c in self.calls("verify_env")],
                         [run1, rid])  # 旧终态不复用：新 run 真重验

    def test_baseline_missing_or_invalid_fail_closed(self):  # Req: F358
        tid = "ag-m3"
        done = self.done_failed(tid)
        ver, run1 = done["task"].version, done["run"].id
        bads = ({"task": {}}, {"baseline_run_ids": None},
                {"baseline_run_ids": "run-x"},
                {"baseline_run_ids": [run1, 1]})
        for i, result in enumerate(bads):
            self.ops.execute("task_reverify", ROOT, f"op-bl{i}",
                             payload={"task_id": tid}, expected_version=ver,
                             current_version=lambda: ver,
                             mutate=lambda result=result: result)
            with self.subTest(i=i):
                with self.assertRaises(ApiError) as cm:
                    self.tasks.reverify(ROOT, "root", tid, ver, f"op-bl{i}")
                self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(len(self.runs(tid)), 1)  # 零 run 派生
        self.assertEqual(self.store.get_task_v4(tid)["version"], ver)  # 零账

    def test_cancel_first_no_replay_and_refused(self):  # Req: F358
        tid = "ag-m4"
        done = self.done_failed(tid)
        ver = done["task"].version
        orig_ensure = self.wf._ensure_run

        def crash_ensure(task_id):
            raise RuntimeError("crash after bump")

        self.wf._ensure_run = crash_ensure
        with self.assertRaises(RuntimeError):
            self.tasks.reverify(ROOT, "root", tid, ver, "op-rv4")  # bump 在案
        self.wf._ensure_run = orig_ensure
        cancelled = self.tasks.cancel(ROOT, "root", tid, ver + 1, "op-cx")
        self.assertEqual(cancelled.state.value, "cancelled")
        with self.assertRaises(ApiError) as cm:  # 同 op：CANCELLED 先收口拒
            self.tasks.reverify(ROOT, "root", tid, ver, "op-rv4")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(len(self.runs(tid)), 1)  # 不重放也不新建 run
        with self.assertRaises(ApiError) as cm:  # 异 op：gates 拒
            self.tasks.reverify(ROOT, "root", tid, ver + 2, "op-rv5")
        self.assertEqual(cm.exception.code, "state_conflict")

    def test_managed_settle_window_regression_kept_green(self):  # Req: F358
        # managed closed settle→final 窗（F357 B册 finding 1）回归：同 op
        # 重试返首响应零新 run——基线差分不回退该语义
        tid = "ag-m5"
        worker = self.dispatch_task(tid)
        self.host.verify_env_outcome = "infra_error"
        done = self.wf.complete(worker, "worker", tid,
                                self.store.get_task_v4(tid)["version"],
                                COMMIT, "op-c5")
        ver = done["task"].version
        self.host.verify_env_outcome = "passed"
        orig_drive = self.wf.drive
        box = {}

        def drive_then_retry(task_id, run_id):
            self.wf.drive = orig_drive
            out = orig_drive(task_id, run_id)  # 结算 closed（final 未落账）
            box["retry"] = self.tasks.reverify(ROOT, "root", task_id, ver,
                                               "op-rv6")
            return out

        self.wf.drive = drive_then_retry
        out = self.tasks.reverify(ROOT, "root", tid, ver, "op-rv6")
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(box["retry"]["run"].id, out["run"].id)
        self.assertEqual(len(self.runs(tid)), 2)


class TestNudgeEscalateTransactional(_Base):
    def _drift_on(self, action, fn):
        """execute 前注入窗内漂移（并发写者替身，独立 UoW 落账）。"""
        orig_execute = self.ops.execute

        def patched(*a, **kw):
            if (a and a[0] == action) or kw.get("action") == action:
                fn()
            return orig_execute(*a, **kw)

        self.ops.execute = patched
        self.addCleanup(lambda: setattr(self.ops, "execute", orig_execute))

    def test_nudge_assignee_drift_zero_msg_then_clean_retry(self):  # F358
        self.seed_principals()
        put_task(self.store, id="ag-nd1", assignee=WORKER)

        def drift():
            row = self.store.get_task_v4("ag-nd1")
            row["assignee_principal_id"] = WORK2
            row["version"] = 0
            with self.store.uow():
                self.store.put_task_v4(row)

        self._drift_on("task_nudge", drift)
        with self.assertRaises(ApiError) as cm:
            self.tasks.nudge(ROOT, "root", "ag-nd1", "op-nd1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.msgs("ag-nd1"), [])  # 零消息零 operation
        out = self.tasks.nudge(ROOT, "root", "ag-nd1", "op-nd1")  # 同 op 重试
        self.assertEqual(out, {"nudged": True, "to": WORK2})
        (m,) = self.msgs("ag-nd1")
        self.assertEqual(m["to_principal_id"], WORK2)  # 收件人按现值

    def test_nudge_terminal_drift_zero_msg_then_early_exit(self):  # Req: F358
        self.seed_principals()
        put_task(self.store, id="ag-nd2", assignee=WORKER)

        def drift():
            row = self.store.get_task_v4("ag-nd2")
            row["state"] = "closed"
            row["version"] = 0
            with self.store.uow():
                self.store.put_task_v4(row)

        self._drift_on("task_nudge", drift)
        with self.assertRaises(ApiError) as cm:
            self.tasks.nudge(ROOT, "root", "ag-nd2", "op-nd2")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.msgs("ag-nd2"), [])
        out = self.tasks.nudge(ROOT, "root", "ag-nd2", "op-nd2")
        self.assertEqual(out, {"nudged": False, "reason": "terminal_closed"})

    def test_escalate_owner_drift_zero_msg_then_clean_retry(self):  # F358
        self.seed_principals()
        put_task(self.store, id="ag-ed1", assignee=None)

        def drift():
            with self.store.uow():
                self.store.put_principal(OWNER, "worker")  # owner role 漂移

        self._drift_on("task_escalate", drift)
        with self.assertRaises(ApiError) as cm:
            self.tasks.escalate(ROOT, "root", "ag-ed1", "op-ed1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.msgs("ag-ed1"), [])  # 零消息零 operation
        out = self.tasks.escalate(ROOT, "root", "ag-ed1", "op-ed1")
        self.assertEqual(out, {"escalated": True, "to": ROOT})  # 重算收 root
        (m,) = self.msgs("ag-ed1")
        self.assertEqual(m["to_principal_id"], ROOT)

    def test_nudge_probe_first_precedes_early_exit(self):  # Req: F358
        self.seed_principals()
        put_task(self.store, id="ag-nd3", assignee=WORKER)
        out = self.tasks.nudge(ROOT, "root", "ag-nd3", "op-nd3")
        self.assertEqual(out, {"nudged": True, "to": WORKER})
        row = self.store.get_task_v4("ag-nd3")
        del row["assignee_principal_id"]  # 窗后无 assignee
        row["version"] = 0
        with self.store.uow():
            self.store.put_task_v4(row)
        again = self.tasks.nudge(ROOT, "root", "ag-nd3", "op-nd3")
        self.assertEqual(again, {"nudged": True, "to": WORKER})  # probe 先行
        self.assertEqual(len(self.msgs("ag-nd3")), 1)  # 零重复


if __name__ == "__main__":
    unittest.main()
