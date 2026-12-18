"""Req: F355 — CompletionWorkflow 完成工作流测试。

三全绿路径（managed commit、OOB verify_only）＋external 全绿驻留
awaiting_external（Req: F357：零 deliver 外发、notify crash/重放恰一次、
awaiting 重入/取消面）；result 形状/
权限/类型匹配/zero-commit/非法状态零副作用；completion_result 持久
不可变；accept↔run、verify↔outcome、delivery↔outcome、closed↔notify
各 crash 窗重放零重复 verify/delivery/notify；review 分流
（required/passed/failed/error/attestation/head_changed）；env/
integration 失败与 infra error；delivery recoverable/终局失败；cancel
queued 安全点收口、零 delivery/notify、delivery×cancel 互斥；同 op
重放/异载荷、terminal 重入、restart pinned workflow_version。
"""
import threading
import unittest

from agorad.api import ApiError
from agorad.access.completion_gate import (CompletionGate,
                                           RecoverableGateError)
from agorad.application import OperationService
from agorad.application.review import ReviewService
from agorad.application.task import (TaskService, data_to_resource,
                                     resource_to_data)
from agorad.gitstore import GitStore
from agorad.model import TaskState, worker_principal_for_task
from agorad.workflows.completion import (CANCELLED_OUTCOME, DELIVERED,
                                         CompletionWorkflow)
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.registry import WorkflowRegistry, run_from_data
from tests import v3_harness as harness

NOW = 1_700_000_000_000
WORKER = "pr-worker-ag-c1"
HEAD = "a" * 40
HEAD2 = "b" * 40
BASE = "c" * 40
COMMIT = {"kind": "commit", "sha": HEAD}
OOB = {"kind": "out_of_band", "reference": "ticket-42", "summary": "外发"}


class FakeGitx:
    """dispatch build_env＋completion live head 读面。"""

    def __init__(self):
        self.heads = {}

    def build_env(self, project_dir, tid, branch=None):
        return f"/envs/{tid}-env"

    def head(self, env):
        return self.heads.get(env, BASE)


class FakeSessions:
    def __init__(self):
        self.created = []

    def create(self, env, boot, model, harness_):
        self.created.append((env, boot))
        return f"sess-{len(self.created)}"


class FakeIdentity:
    class _View:
        pointer_file = "/ptr"

    def create_worker_identity(self, task_id, session_id):
        return self._View()

    def current_session(self, principal_id):
        return None

    def bind_pointer(self, principal_id, session_id, pointer_file):
        return {"bound": True}


class FakeHost:
    """gate 宿主效果端口替身：调用全记录＋一次性 recoverable 注入。"""

    def __init__(self):
        self.calls = []
        self.verify_env_outcome = "passed"
        self.integration_outcome = "passed"
        self.integration_files = None  # F430 conflict 相位清单
        self.deliver_outcome = "delivered"
        self.fail = None

    def _maybe_fail(self, label):
        if self.fail == label:
            self.fail = None
            raise RecoverableGateError(f"{label} 瞬时失败")

    def verify_env(self, task_id, *, head, base, effect_id):
        self.calls.append(("verify_env", head, base, effect_id))
        self._maybe_fail("verify_env")
        return {"outcome": self.verify_env_outcome}

    def verify_integration(self, task_id, *, head, base, effect_id):
        self.calls.append(("verify_integration", head, base, effect_id))
        self._maybe_fail("verify_integration")
        return {"outcome": self.integration_outcome,
                "conflict_files": self.integration_files}

    def deliver(self, task_id, *, head, base, effect_id, integration_sha=None):
        self.calls.append(("deliver", head, base, effect_id))
        self._maybe_fail("deliver")
        return {"outcome": self.deliver_outcome}

    def notify(self, task_id, *, effect_id):
        self.calls.append(("notify", effect_id))
        self._maybe_fail("notify")
        return {"sent": True}


class FakeMachineReview:
    """opencode/command 分支替身：同组合幂等（行落真 store 供 proof 扫描）、
    canned 终态；run 调用全记录（断言 run(attestation) 恒不发生）。"""

    def __init__(self, store, outcome="passed"):
        self.store = store
        self.outcome = outcome
        self.run_calls = []

    def run(self, task_id, head_sha, base_sha, expected_version, mode,
            operation_id, command=None):
        self.run_calls.append((task_id, head_sha, base_sha, mode))
        for row in self.store.reviews_v4_all():
            if (row["task_id"] == task_id and row["head_sha"] == head_sha
                    and row["base_sha"] == base_sha and row["mode"] == mode):
                return row  # 组合幂等（F345 口径替身）
        rid = f"rv-{len(self.run_calls):04x}"
        row = {"id": rid, "task_id": task_id, "head_sha": head_sha,
               "base_sha": base_sha, "mode": mode, "state": self.outcome,
               "version": 0, "findings": [],
               "reviewer": {"principal_id": "pr-fake"},
               "evidence": ({"error": "boom"} if self.outcome == "error"
                            else {}),
               "policy_version": 1, "created_at_ms": NOW,
               "updated_at_ms": NOW}
        with self.store.uow():
            self.store.put_review_v4(row)
        return row


def _attest_row(rid, tid):
    """passed attestation review 行（store 直置——创建侧 policy 闸归 F345）。"""
    return {"id": rid, "task_id": tid, "head_sha": HEAD, "base_sha": BASE,
            "mode": "attestation", "state": "passed", "version": 0,
            "findings": [], "reviewer": {"principal_id": "pr-root"},
            "evidence": {}, "policy_version": 1, "created_at_ms": NOW,
            "updated_at_ms": NOW}


def accept_done(store, tid, result, now=NOW):
    """accept 语义替身：running→done＋completion_result 落账（模拟 crash
    在 accept 提交后、ensure_run 前）。"""
    import dataclasses
    from agorad.model.task import transition_task
    done = transition_task(data_to_resource(store.get_task_v4(tid)),
                           TaskState.DONE, now)
    done = dataclasses.replace(done, completion_result=dict(result))
    with store.uow():
        store.put_task_v4(resource_to_data(done))
    return done.version


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.machine = None
        self.registry_harness()

    def registry_harness(self):
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.gitx, self.host = FakeGitx(), FakeHost()
        self.review = ReviewService(self.store, self.ops, clock=lambda: NOW)
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                                   host=self.host, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                                 gate_state=self.gate.in_gate)
        self.dispatch = DispatchWorkflow(
            self.registry, self.tasks, self.ops, gitx=self.gitx,
            sessions=FakeSessions(), identity=FakeIdentity(), notify=None,
            clock=lambda: NOW)

    def make_wf(self, review=None):
        self.wf = CompletionWorkflow(
            self.registry, self.ops, review or self.review, self.gate,
            clock=lambda: NOW)
        return self.wf

    def new_task(self, tid="ag-c1", owner="pr-root", state="todo",
                 review_policy=None, delivery=None, **extra):
        d = {"id": tid, "version": 0, "state": state, "title": "t",
             "goal": "g", "owner_principal_id": owner,
             "project_dir": str(self.home.path),
             "review_policy": review_policy or
             {"mode": "verify_only", "policy_version": 1},
             "delivery": delivery or {"deliverable": "managed"},
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        d.update(extra)
        with self.store.uow():
            self.store.put_task_v4(d)
        return d

    def dispatch_task(self, tid="ag-c1", worker=None, delivery=None,
                      review_policy=None):
        """真实派发链（产 build_env effect 记录＝env_base 权威）→running。"""
        worker = worker or worker_principal_for_task(tid)
        with self.store.uow():
            self.store.put_principal("pr-root", "root")
            self.store.put_principal(worker, "worker")
        self.new_task(tid=tid, delivery=delivery,
                      review_policy=review_policy)
        self.dispatch.start(tid, "pr-root", "root", 1, f"op-disp-{tid}")
        self.tasks.start(worker, "worker", tid, 2, f"op-start-{tid}")
        self.gitx.heads[f"/envs/{tid}-env"] = HEAD  # worker 已提交

    def complete(self, tid="ag-c1", actor=None, role="worker", ver=3,
                 result=COMMIT, op="op-c1", wf=None):
        if actor is None:
            actor = worker_principal_for_task(tid)
        return (wf or self.wf).complete(actor, role, tid, ver, result, op)

    def effect_id(self, run_id, step, attempt, idx=0):
        return f"{run_id}-{step}-{attempt}-{idx}"

    def run_rows(self, tid="ag-c1"):
        return [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid and r["name"] == "completion"]

    def host_labels(self):
        return [c[0] for c in self.host.calls]

    def assert_zero_host(self):
        self.assertEqual(self.host.calls, [])


class TestGreenPaths(_Base):
    def test_managed_commit_full_loop(self):  # Req: F355
        self.dispatch_task()
        wf = self.make_wf()
        out = self.complete()
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"],
                         {"outcome": DELIVERED, "notify": "sent"})
        self.assertEqual(out["task"].completion_result, COMMIT)
        # 效果链与稳定 effect_id（<run_id>-<step>-<attempt>-<idx>）
        run_id = out["run"].id
        self.assertEqual(self.host.calls, [
            ("verify_env", HEAD, BASE, self.effect_id(run_id, "start", 1)),
            ("verify_integration", HEAD, BASE,
             self.effect_id(run_id, "integration", 3)),
            ("deliver", HEAD, BASE, self.effect_id(run_id, "delivery", 4)),
            ("notify", f"{run_id}-notify-1-0"),
        ])
        # verify_only 经 ReviewService 稳定记 review_not_required 恰一次
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "review_not_required",
            "review-not-required_ag-c1"))
        # done→merged→closed 两跳同 UoW：历史无 merged 中间窗
        states = [v["state"] for v in self.store.task_v4_versions("ag-c1")]
        self.assertNotIn("merged", states)
        self.assertEqual(states[-1], "closed")
        # completion_result 持久可读：task.get＋projection detail
        detail = self.tasks.list("pr-root", "root", view="detail")
        row = next(x for x in detail["items"] if x["id"] == "ag-c1")
        self.assertEqual(row["completion_result"], COMMIT)
        self.assertEqual(self.tasks.get("pr-root", "root",
                                        "ag-c1").completion_result, COMMIT)

    def test_external_commit_awaits_handoff(self):  # Req: F357
        self.dispatch_task(tid="ag-ext",
                           delivery={"deliverable": "external_branch"})
        self.make_wf()
        out = self.complete(tid="ag-ext")
        # external 全绿驻留 done+awaiting_external（零 gate.deliver 外发）
        self.assertEqual(out["task"].state.value, "done")
        self.assertEqual(out["task"].version, 5)  # accept(4) 后 settle +1
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "awaiting_external")
        self.assertEqual(out["outcome"]["notify"], "sent")
        d = out["task"].delivery
        self.assertEqual(d["status"], "awaiting_external")
        self.assertEqual(d["commit"], HEAD)
        self.assertGreaterEqual(d["handoff_at"], NOW)
        self.assertEqual(d["deliverable"], "external_branch")
        run_id = out["run"].id
        self.assertEqual(self.host.calls, [  # 零 deliver；notify effect 固定
            ("verify_env", HEAD, BASE, self.effect_id(run_id, "start", 1)),
            ("verify_integration", HEAD, BASE,
             self.effect_id(run_id, "integration", 3)),
            ("notify", f"{run_id}-notify-await-0"),
        ])

    def test_external_notify_crash_replay_exactly_once(self):  # Req: F357
        self.dispatch_task(tid="ag-ext2",
                           delivery={"deliverable": "external_branch"})
        self.make_wf()
        self.host.fail = "notify"  # notify 瞬时失败→pending（零抛出）
        out = self.complete(tid="ag-ext2", op="op-1")
        self.assertEqual(out["outcome"], {"outcome": "awaiting_external",
                                          "notify": "pending"})
        task = self.tasks.get("pr-root", "root", "ag-ext2")
        self.assertEqual(task.state.value, "done")  # settle 已提交
        self.assertEqual(task.delivery["status"], "awaiting_external")
        before = list(self.host.calls)
        out = self.complete(tid="ag-ext2", ver=task.version, op="op-2")
        self.assertEqual(out["outcome"], {"outcome": "awaiting_external",
                                          "notify": "sent"})
        after = self.host.calls[len(before):]
        self.assertEqual([c[0] for c in after], ["notify"])  # 只补通知
        # 重放零重复：第三次重入 state_conflict 且零新宿主调用
        n = len(self.host.calls)
        with self.assertRaises(ApiError) as cm:
            self.complete(tid="ag-ext2", ver=task.version, op="op-3")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(len(self.host.calls), n)

    def test_external_awaiting_forbids_new_run_and_rereview(self):  # Req: F357
        self.dispatch_task(tid="ag-ext3",
                           delivery={"deliverable": "external_branch"})
        self.make_wf()
        out = self.complete(tid="ag-ext3", op="op-1")
        runs = self.run_rows("ag-ext3")
        n = len(self.host.calls)
        out2 = self.complete(tid="ag-ext3", op="op-1")  # 同 op 重放
        self.assertEqual(out2["outcome"], out["outcome"])
        with self.assertRaises(ApiError) as cm:  # 异 op 异 result
            self.complete(tid="ag-ext3", op="op-4",
                          result={"kind": "commit", "sha": HEAD2})
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.run_rows("ag-ext3"), runs)  # 禁新 run
        self.assertEqual(len(self.host.calls), n)  # 禁重跑 review verify

    def test_external_awaiting_cancel_direct(self):  # Req: F357
        self.dispatch_task(tid="ag-ext4",
                           delivery={"deliverable": "external_branch"})
        self.make_wf()
        self.complete(tid="ag-ext4")
        task = self.tasks.get("pr-root", "root", "ag-ext4")
        cancelled = self.tasks.cancel("pr-root", "root", "ag-ext4",
                                      expected_version=task.version,
                                      operation_id="op-cancel")
        self.assertEqual(cancelled.state.value, "cancelled")  # 直接收口
        self.assertIsNone(cancelled.cancel_state)

    def test_external_settle_drive_replay_zero_notify(self):  # Req: F357
        self.dispatch_task(tid="ag-ext5",
                           delivery={"deliverable": "external_branch"})
        self.make_wf()
        out = self.complete(tid="ag-ext5", op="op-1")
        n = len(self.host.calls)
        out2 = self.wf.drive("ag-ext5", out["run"].id)  # 终态 drive 重放
        self.assertEqual(out2["outcome"], {"outcome": "awaiting_external",
                                           "notify": "sent"})
        self.assertEqual(len(self.host.calls), n)  # probe 命中零重复

    def test_oob_verify_only_full_loop(self):  # Req: F355
        self.dispatch_task(tid="ag-oob",
                           delivery={"deliverable": "out_of_band"})
        self.make_wf()
        out = self.complete(tid="ag-oob", result=OOB)
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(out["outcome"]["outcome"], DELIVERED)
        # OOB：gate 收 head/base=None
        self.assertEqual([(c[0], c[1], c[2]) for c in self.host.calls
                          if len(c) == 4],
                         [("verify_env", None, None),
                          ("verify_integration", None, None),
                          ("deliver", None, None)])
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "review_not_required",
            "review-not-required_ag-oob"))


class TestGates(_Base):
    def test_permission_root_or_assignee_worker_only(self):  # Req: F355
        self.dispatch_task()
        self.make_wf()
        with self.store.uow():
            self.store.put_principal("pr-disp", "dispatcher")
        for actor, role in (("pr-disp", "dispatcher"),  # 非同权角色
                            ("pr-root", "dispatcher"),  # 角色错
                            ("pr-root", "worker")):     # worker 非 assignee
            with self.subTest(actor=actor, role=role):
                with self.assertRaises(ApiError) as cm:
                    self.complete(actor=actor, role=role, op=f"op-{actor}")
                self.assertEqual(cm.exception.code, "unauthorized")
        self.assert_zero_host()
        self.assertEqual(self.run_rows(), [])  # 零 run 零副作用

    def test_result_shape_validation_invalid_argument(self):  # Req: F355
        self.dispatch_task()
        self.make_wf()
        bads = (
            {"kind": "commit"},                        # 缺 sha
            {"kind": "commit", "sha": HEAD, "x": 1},   # 多键
            {"kind": "oob", "reference": "r"},         # 未知 kind
            {"kind": "commit", "sha": "zz"},           # 非 40hex
            {"kind": "commit", "sha": 5},              # 非串
            {"kind": "out_of_band"},                   # 缺 reference
            {"kind": "out_of_band", "reference": ""},  # 空串
            {"kind": "out_of_band", "reference": "r", "x": 1},
            "commit",
        )
        for i, bad in enumerate(bads):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as cm:
                    self.complete(result=bad, op=f"op-bad{i}")
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assert_zero_host()
        self.assertEqual(self.run_rows(), [])
        # 40hex 大写小写归一
        out = self.complete(result={"kind": "commit", "sha": HEAD.upper()})
        self.assertEqual(out["task"].completion_result,
                         {"kind": "commit", "sha": HEAD})
        self.assertEqual(out["task"].state.value, "closed")

    def test_kind_delivery_mismatch_state_conflict(self):  # Req: F355
        self.dispatch_task(tid="ag-mis")
        self.make_wf()
        # managed 零 commit → 可行动 no-op 错误且零 operation
        with self.assertRaises(ApiError) as cm:
            self.complete(tid="ag-mis", result=OOB, op="op-m1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertIn("commit", cm.exception.message)
        self.assert_zero_host()
        # out_of_band 交付给 commit → state_conflict
        self.dispatch_task(tid="ag-mis2",
                           delivery={"deliverable": "out_of_band"})
        with self.assertRaises(ApiError) as cm:
            self.complete(tid="ag-mis2", result=COMMIT, op="op-m2")
        self.assertEqual(cm.exception.code, "state_conflict")
        # OOB＋非 verify_only review mode → state_conflict 零交付
        self.dispatch_task(tid="ag-mis3",
                           delivery={"deliverable": "out_of_band"},
                           review_policy={"mode": "opencode",
                                          "policy_version": 1})
        with self.assertRaises(ApiError) as cm:
            self.complete(tid="ag-mis3", result=OOB, op="op-m3")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.run_rows("ag-mis3"), [])

    def test_invalid_state_zero_side_effects(self):  # Req: F355
        self.make_wf()
        for state in ("todo", "dispatched", "verify_failed", "reopened",
                      "blocked", "merged", "cancelled"):
            tid = f"ag-st-{state.replace('_', '')}"
            with self.store.uow():
                self.store.put_principal(worker_principal_for_task(tid),
                                         "worker")
            self.new_task(tid=tid, state=state,
                          assignee_principal_id=worker_principal_for_task(tid))
            with self.subTest(state=state):
                with self.assertRaises(ApiError) as cm:
                    self.complete(tid=tid, op=f"op-{state}")
                self.assertEqual(cm.exception.code, "state_conflict")
        self.assert_zero_host()
        self.assertEqual(self.store.workflow_runs_all(), [])

    def test_commit_head_mismatch_rejected(self):  # Req: F355
        self.dispatch_task(tid="ag-hm")
        self.gitx.heads["/envs/ag-hm-env"] = HEAD2  # live HEAD 漂移
        self.make_wf()
        with self.assertRaises(ApiError) as cm:
            self.complete(tid="ag-hm", result=COMMIT)
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assert_zero_host()
        self.assertEqual(self.run_rows("ag-hm"), [])

    def test_env_base_missing_fail_closed(self):  # Req: F355
        # 无 dispatch run（无 build_env 记录）→ commit complete fail-closed
        worker = worker_principal_for_task("ag-nod")
        with self.store.uow():
            self.store.put_principal("pr-root", "root")
            self.store.put_principal(worker, "worker")
        self.new_task(tid="ag-nod", state="running",
                      assignee_principal_id=worker)
        self.make_wf()
        with self.assertRaises(ApiError) as cm:
            self.complete(tid="ag-nod")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assert_zero_host()


class TestReviewBranches(_Base):
    def _machine_task(self, tid="ag-mr", outcome="passed"):
        self.dispatch_task(tid=tid,
                           review_policy={"mode": "opencode",
                                          "policy_version": 1})
        self.machine = FakeMachineReview(self.store, outcome=outcome)
        return self.make_wf(review=self.machine)

    def test_opencode_passed_proceeds(self):  # Req: F355
        wf = self._machine_task(tid="ag-mr1")
        out = self.complete(tid="ag-mr1", wf=wf)
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(self.machine.run_calls,
                         [("ag-mr1", HEAD, BASE, "opencode")])  # head/base 钉

    def test_review_failed_reopened_run_succeeded(self):  # Req: F355
        wf = self._machine_task(tid="ag-mr2", outcome="failed")
        out = self.complete(tid="ag-mr2", wf=wf)
        self.assertEqual(out["task"].state.value, "reopened")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "review_failed")
        self.assertEqual(self.host_labels(),
                         ["verify_env"])  # review 止步：零 integration/delivery

    def test_review_error_done_run_failed_evidence_kept(self):  # Req: F355
        wf = self._machine_task(tid="ag-mr3", outcome="error")
        out = self.complete(tid="ag-mr3", wf=wf)
        self.assertEqual(out["task"].state.value, "done")
        self.assertEqual(out["run"].state.value, "failed")
        self.assertEqual(out["outcome"]["outcome"], "review_error")
        self.assertEqual(out["outcome"]["error"], "boom")  # 证据保留

    def test_attestation_required_no_run_attest(self):  # Req: F355
        self.dispatch_task(tid="ag-att",
                           review_policy={"mode": "attestation",
                                          "policy_version": 1})
        self.machine = FakeMachineReview(self.store)
        wf = self.make_wf(review=self.machine)
        out = self.complete(tid="ag-att", wf=wf)
        self.assertEqual(out["task"].state.value, "done")
        self.assertEqual(out["run"].state.value, "failed")
        self.assertEqual(out["outcome"]["outcome"], "review_required")
        self.assertEqual(self.machine.run_calls, [])  # 禁 run(attestation)
        self.assertEqual(self.host_labels(), ["verify_env"])  # review 止步

    def test_attestation_passed_proof_proceeds(self):  # Req: F355
        self.dispatch_task(tid="ag-att2",
                           review_policy={"mode": "attestation",
                                          "policy_version": 1})
        with self.store.uow():
            self.store.put_review_v4(_attest_row("rv-at1", "ag-att2"))
        self.make_wf()
        out = self.complete(tid="ag-att2")
        self.assertEqual(out["task"].state.value, "closed")

    def test_attestation_disposes_machine_review_error(self):  # Req: F355
        # 机器 review error→done/FAILED；同 head/base passed attestation
        # 在案 → 再次 complete 继续（无 waiting 环、零自动重试）
        wf = self._machine_task(tid="ag-mr4", outcome="error")
        out1 = self.complete(tid="ag-mr4", wf=wf)
        self.assertEqual(out1["outcome"]["outcome"], "review_error")
        with self.store.uow():
            self.store.put_review_v4(_attest_row("rv-at2", "ag-mr4"))
        out2 = self.complete(tid="ag-mr4", ver=4, op="op-retry", wf=wf)
        self.assertEqual(out2["task"].state.value, "closed")
        self.assertNotEqual(out2["run"].id, out1["run"].id)  # 新 run 继续

    def test_superseded_proof_not_counted(self):  # Req: F355
        # 旧 superseded review 不算当前证明——仍走机器 run；组合命中返回
        # superseded 态按 review_error 收口（fail-closed，非静默绿）
        self.dispatch_task(tid="ag-sup",
                           review_policy={"mode": "opencode",
                                          "policy_version": 1})
        row = dict(_attest_row("rv-sup", "ag-sup"), mode="opencode",
                  state="superseded")
        with self.store.uow():
            self.store.put_review_v4(row)
        self.machine = FakeMachineReview(self.store)
        wf = self.make_wf(review=self.machine)
        out = self.complete(tid="ag-sup", wf=wf)
        self.assertEqual(self.machine.run_calls,
                         [("ag-sup", HEAD, BASE, "opencode")])
        self.assertEqual(out["outcome"]["outcome"], "review_error")
        self.assertEqual(out["task"].state.value, "done")

    def test_verify_only_once_across_cycles(self):  # Req: F355
        # integration 失败 reopened→start→同 result 重入（新 run）→
        # review_not_required 仍恰一次（稳定 operation id）
        self.dispatch_task(tid="ag-vo")
        self.make_wf()
        self.host.integration_outcome = "failed"
        out1 = self.complete(tid="ag-vo", op="op-1")
        self.assertEqual(out1["outcome"]["outcome"], "integration_failed")
        self.tasks.start(worker_principal_for_task("ag-vo"), "worker",
                         "ag-vo", out1["task"].version, "op-restart")
        ver = accept_done(self.store, "ag-vo", COMMIT)  # 同 result 再 accept
        self.host.integration_outcome = "passed"
        out2 = self.complete(tid="ag-vo", ver=ver, op="op-2")
        self.assertEqual(out2["task"].state.value, "closed")
        self.assertNotEqual(out2["run"].id, out1["run"].id)
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "review_not_required",
            "review-not-required_ag-vo"))  # 单键单记录＝恰一次


class TestVerifyIntegrationBranches(_Base):
    def test_env_verify_failed(self):  # Req: F355
        self.dispatch_task(tid="ag-ev")
        self.make_wf()
        self.host.verify_env_outcome = "failed"
        out = self.complete(tid="ag-ev")
        self.assertEqual(out["task"].state.value, "verify_failed")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "env_verify_failed")
        self.assertEqual(self.host_labels(), ["verify_env"])

    def test_integration_failed_reopened(self):  # Req: F355
        self.dispatch_task(tid="ag-if")
        self.make_wf()
        self.host.integration_outcome = "failed"
        out = self.complete(tid="ag-if")
        self.assertEqual(out["task"].state.value, "reopened")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "integration_failed")
        self.assertEqual(self.host_labels(),
                         ["verify_env", "verify_integration"])  # 零 delivery

    def test_infra_error_done_run_failed_no_waiting(self):  # Req: F355
        for attr, outcome in (("verify_env_outcome",
                               "env_verify_infra_error"),
                              ("integration_outcome",
                               "integration_infra_error")):
            tid = f"ag-ie-{'v' if attr.startswith('verify') else 'i'}"
            self.dispatch_task(tid=tid)
            self.make_wf()
            setattr(self.host, attr, "infra_error")
            with self.subTest(outcome=outcome):
                out = self.complete(tid=tid, op=f"op-{tid}")
                self.assertEqual(out["task"].state.value, "done")
                self.assertEqual(out["run"].state.value, "failed")
                self.assertEqual(out["outcome"]["outcome"], outcome)
            self.registry_harness()  # 下一子用例重置面

    def test_recoverable_waiting_then_resume(self):  # Req: F355
        self.dispatch_task(tid="ag-rec")
        self.make_wf()
        self.host.fail = "verify_env"
        with self.assertRaises(RecoverableGateError):
            self.complete(tid="ag-rec", op="op-1")
        run = self.run_rows("ag-rec")[0]
        self.assertEqual(run["state"], "waiting")
        self.assertEqual(
            self.tasks.get("pr-root", "root", "ag-rec").state.value, "done")
        task = self.tasks.get("pr-root", "root", "ag-rec")
        out = self.complete(tid="ag-rec", ver=task.version, op="op-1")
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(len([c for c in self.host.calls
                              if c[0] == "verify_env"]), 2)  # 失败重执行一次


class TestDeliveryBranches(_Base):
    def test_delivery_terminal_failed_blocked(self):  # Req: F355
        self.dispatch_task(tid="ag-df")
        self.make_wf()
        self.host.deliver_outcome = "failed"
        out = self.complete(tid="ag-df")
        self.assertEqual(out["task"].state.value, "blocked")
        self.assertEqual(out["run"].state.value, "failed")
        self.assertEqual(out["outcome"]["outcome"], "delivery_failed")
        self.assertEqual(self.host_labels()[-1], "deliver")  # 零 notify

    def test_delivery_recoverable_waiting(self):  # Req: F355
        self.dispatch_task(tid="ag-dr")
        self.make_wf()
        self.host.fail = "deliver"
        with self.assertRaises(RecoverableGateError):
            self.complete(tid="ag-dr", op="op-1")
        run = self.run_rows("ag-dr")[0]
        self.assertEqual(run["state"], "waiting")
        self.assertEqual(
            self.tasks.get("pr-root", "root", "ag-dr").state.value, "done")

    def test_head_changed_at_delivery_reopened_zero_delivery(self):  # Req: F355
        self.dispatch_task(tid="ag-hc")
        self.make_wf()
        # accept 后 live HEAD 再漂移（verify 后搬移，delivery 复核命中）
        orig = self.host.verify_env

        def drift_after_verify(task_id, *, head, base, effect_id):
            res = orig(task_id, head=head, base=base, effect_id=effect_id)
            self.gitx.heads["/envs/ag-hc-env"] = HEAD2
            return res

        self.host.verify_env = drift_after_verify
        out = self.complete(tid="ag-hc")
        self.assertEqual(out["task"].state.value, "reopened")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "head_changed")
        self.assertNotIn("deliver", self.host_labels())


class TestHeadChangedBranches(_Base):  # Req: F430
    def test_integration_conflict_maps_head_changed_with_files(self):
        # 宿主 rebase 冲突（outcome=conflict）→reopened/succeeded 零交付
        self.dispatch_task(tid="ag-ic")
        self.make_wf()
        self.host.integration_outcome = "conflict"
        self.host.integration_files = ["a.txt", "b/c.txt"]
        out = self.complete(tid="ag-ic")
        self.assertEqual(out["task"].state.value, "reopened")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"],
                         {"outcome": "head_changed",
                          "conflict_files": ["a.txt", "b/c.txt"]})
        self.assertNotIn("deliver", self.host_labels())  # 零交付零 notify
        self.assertNotIn("notify", self.host_labels())

    def test_delivery_head_changed_maps_reopened_zero_notify(self):
        # 交付相位 non-ff（宿主 outcome=head_changed）→同一 reopened 收口
        # （completion_settle 直写终态，无 finish 记录——F355 既有语义）
        self.dispatch_task(tid="ag-dh")
        self.make_wf()
        self.host.deliver_outcome = "head_changed"
        out = self.complete(tid="ag-dh")
        self.assertEqual(out["task"].state.value, "reopened")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "head_changed")
        self.assertNotIn("notify", self.host_labels())

    def test_plan_factory_missing_integration_record_yields_none(self):
        # 终闸 R2 ocr 锚：delivery 位缺集成效果记录＝integ_sha None（宿主
        # fail-closed integration_missing）——工厂禁 AttributeError 楔死
        self.dispatch_task(tid="ag-pf")
        self.make_wf()
        d = {"id": "wr-f430pf", "name": "completion", "workflow_version": 1,
             "version": 0, "state": "waiting", "step": "delivery",
             "attempt": 4, "task_id": "ag-pf", "created_at_ms": NOW,
             "updated_at_ms": NOW}
        with self.store.uow():
            self.store.put_workflow_run(d)
        plan = self.wf._plan_factory(run_from_data(d))
        self.assertIsNone(plan.effects[0].params["integration_sha"])
        self.assertEqual(plan.effects[0].action, "deliver")


class TestCrashWindows(_Base):
    def test_accept_run_window_resume_same_and_diff_op(self):  # Req: F355
        self.dispatch_task(tid="ag-cw1")
        self.make_wf()
        ver = accept_done(self.store, "ag-cw1", COMMIT)  # crash 后重试
        out = self.complete(tid="ag-cw1", ver=ver, op="op-x")
        self.assertEqual(out["task"].state.value, "closed")
        # 异 operation 同 result 亦按持久 result 恢复
        self.dispatch_task(tid="ag-cw2")
        ver2 = accept_done(self.store, "ag-cw2", COMMIT)
        out2 = self.complete(tid="ag-cw2", ver=ver2, op="op-y")
        self.assertEqual(out2["task"].state.value, "closed")

    def test_resume_different_result_state_conflict(self):  # Req: F355
        self.dispatch_task(tid="ag-cw3")
        self.make_wf()
        self.host.integration_outcome = "failed"
        out1 = self.complete(tid="ag-cw3", op="op-1")  # reopened（result 钉）
        self.tasks.start(worker_principal_for_task("ag-cw3"), "worker",
                         "ag-cw3", out1["task"].version, "op-re")
        ver = accept_done(self.store, "ag-cw3",
                          {"kind": "commit", "sha": HEAD2})  # 新 accept 周期
        self.host.integration_outcome = "passed"
        with self.assertRaises(ApiError) as cm:  # 异 result 拒（不可变面）
            self.complete(tid="ag-cw3", ver=ver, result=COMMIT, op="op-2")
        self.assertEqual(cm.exception.code, "state_conflict")

    def test_verify_outcome_window_replay_no_reverify(self):  # Req: F355
        # finish 已落账后重放（probe 命中）→ 零重复 verify/delivery/notify
        self.dispatch_task(tid="ag-cw4")
        wf = self.make_wf()
        out = self.complete(tid="ag-cw4", op="op-1")
        self.assertEqual(out["task"].state.value, "closed")
        n = len(self.host.calls)
        out2 = wf.drive("ag-cw4", out["run"].id)  # 直接再驱动同 run
        self.assertEqual(out2["task"].state.value, "closed")
        self.assertEqual(len(self.host.calls), n)  # 零新效果

    def test_closed_reentry_after_notify_conflict(self):  # Req: F355
        self.dispatch_task(tid="ag-cw5")
        self.make_wf()
        self.complete(tid="ag-cw5", op="op-1")
        n = len(self.host.calls)
        with self.assertRaises(ApiError) as cm:  # terminal 重入
            self.complete(tid="ag-cw5", op="op-2")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(len(self.host.calls), n)

    def test_closed_notify_window_pure_notify_resume(self):  # Req: F355
        # closed 落账后 notify 未发：complete 纯通知恢复，零 verify/deliver
        self.dispatch_task(tid="ag-cw6")
        self.make_wf()
        self.host.fail = "notify"
        try:
            self.complete(tid="ag-cw6", op="op-1")
        except RecoverableGateError:
            pass
        self.assertEqual(
            self.tasks.get("pr-root", "root", "ag-cw6").state.value, "closed")
        before = list(self.host.calls)
        ver = self.tasks.get("pr-root", "root", "ag-cw6").version
        out = self.complete(tid="ag-cw6", ver=ver, op="op-2")
        self.assertEqual(out["outcome"], {"outcome": DELIVERED,
                                          "notify": "sent"})
        after = self.host.calls[len(before):]
        self.assertEqual([c[0] for c in after], ["notify"])  # 只补通知
        self.assertNotIn("verify_env", [c[0] for c in after])
        self.assertNotIn("deliver", [c[0] for c in after])

    def test_same_op_replay_and_payload_conflict(self):  # Req: F355
        self.dispatch_task(tid="ag-cw7")
        self.make_wf()
        out1 = self.complete(tid="ag-cw7", op="op-r")
        out2 = self.complete(tid="ag-cw7", op="op-r")  # 同键重放
        self.assertEqual(out1["outcome"], out2["outcome"])
        self.assertEqual(out1["task"].version, out2["task"].version)
        self.assertEqual(len(self.host.calls), 4)  # 零新效果
        with self.assertRaises(ApiError) as cm:  # 同键异载荷
            self.complete(tid="ag-cw7", op="op-r",
                          result={"kind": "commit", "sha": HEAD2})
        self.assertEqual(cm.exception.code, "idempotency_conflict")


class TestCancelInterlock(_Base):
    def test_cancel_queued_settled_at_next_safe_point(self):  # Req: F355
        self.dispatch_task(tid="ag-cc1")
        wf = self.make_wf()
        # integration 处挂起 → cancel 排队 → resume 下一安全点收口
        self.host.fail = "verify_integration"
        with self.assertRaises(RecoverableGateError):
            self.complete(tid="ag-cc1", op="op-1")
        task = self.tasks.get("pr-root", "root", "ag-cc1")
        self.assertEqual(task.state.value, "done")
        cancelled = self.tasks.cancel("pr-root", "root", "ag-cc1",
                                      expected_version=task.version,
                                      operation_id="op-cancel")
        self.assertEqual(cancelled.cancel_state, "queued")  # 门内排队
        out = self.complete(tid="ag-cc1", ver=cancelled.version, op="op-1")
        self.assertEqual(out["task"].state.value, "cancelled")
        self.assertEqual(out["run"].state.value, "cancelled")
        self.assertEqual(out["outcome"]["outcome"], CANCELLED_OUTCOME)
        self.assertEqual(out["outcome"]["suppressed_by_cancel"], True)
        # verify 为幂等读允许重执行（失败一次＋resume 一次）；零 delivery/notify
        self.assertEqual(self.host_labels().count("verify_integration"), 2)
        self.assertNotIn("deliver", self.host_labels())
        self.assertNotIn("notify", self.host_labels())
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "completion_cancel",
            f"{out['run'].id}-cancel"))

    def test_cancel_queued_before_delivery_zero_send(self):  # Req: F355
        # run 挂在 delivery 位（phase-1 已提交）→ cancel 排队 → resume：
        # delivery 入口见 queued → 零外发，收口 cancelled
        self.dispatch_task(tid="ag-cc2")
        self.make_wf()
        self.host.fail = "deliver"
        with self.assertRaises(RecoverableGateError):
            self.complete(tid="ag-cc2", op="op-1")
        run = self.run_rows("ag-cc2")[0]
        self.assertEqual(run["state"], "waiting")
        task = self.tasks.get("pr-root", "root", "ag-cc2")
        cancelled = self.tasks.cancel("pr-root", "root", "ag-cc2",
                                      expected_version=task.version,
                                      operation_id="op-cancel")
        self.assertEqual(cancelled.cancel_state, "queued")
        out = self.complete(tid="ag-cc2", ver=cancelled.version, op="op-1")
        self.assertEqual(out["task"].state.value, "cancelled")
        self.assertEqual(self.host_labels().count("deliver"), 1)  # 仅首跑失败那次
        self.assertNotIn("notify", self.host_labels())  # 零成功外发/通知

    def test_delivery_success_wins_cancel_refused_on_closed(self):  # Req: F355
        # cancel 等锁期间 delivery 成功 → closed 后 cancel 拒（终态不可取消）
        self.dispatch_task(tid="ag-cc3")
        self.make_wf()
        entered, release = threading.Event(), threading.Event()

        def slow_deliver(task_id, *, head, base, effect_id,
                         integration_sha=None):
            entered.set()  # 外发中（drive 持 task_lock）
            release.wait(timeout=10)
            return {"outcome": "delivered"}

        self.host.deliver = slow_deliver
        ver = self.tasks.get("pr-root", "root", "ag-cc3").version
        box = {}

        def work():
            box["complete"] = self.complete(tid="ag-cc3", op="op-1")

        t = threading.Thread(target=work)
        t.start()
        self.assertTrue(entered.wait(timeout=10))
        cbox = {}

        def cancel_work():
            try:
                cbox["r"] = self.tasks.cancel(
                    "pr-root", "root", "ag-cc3", expected_version=ver,
                    operation_id="op-cancel")
            except ApiError as e:
                cbox["err"] = e

        ct = threading.Thread(target=cancel_work)
        ct.start()
        ct.join(timeout=0.3)  # 锁被 drive 持有：cancel 必仍在等待
        self.assertTrue(ct.is_alive())  # 互斥：cancel 未在交付期落账
        release.set()
        t.join(timeout=10)
        ct.join(timeout=10)
        self.assertFalse(t.is_alive() or ct.is_alive(), "死锁")
        self.assertEqual(box["complete"]["task"].state.value, "closed")
        self.assertIsInstance(cbox.get("err"), ApiError)  # closed 拒 cancel
        self.assertEqual(cbox["err"].code, "state_conflict")


class TestIdempotencyAndRestart(_Base):
    def test_restart_pinned_workflow_version(self):  # Req: F355
        self.dispatch_task(tid="ag-rs")
        wf = self.make_wf()
        self.host.fail = "verify_env"
        with self.assertRaises(RecoverableGateError):
            self.complete(tid="ag-rs", op="op-1")
        run_id = self.run_rows("ag-rs")[0]["id"]
        task = self.tasks.get("pr-root", "root", "ag-rs")
        # 重启：全新 registry/workflow 实例（同 store），resume 不漂移
        heads = dict(self.gitx.heads)  # 真件 gitx 读同仓，head 不漂移
        self.registry_harness()
        self.gitx.heads.update(heads)
        wf2 = self.make_wf()
        out = self.complete(tid="ag-rs", ver=task.version, op="op-1", wf=wf2)
        self.assertEqual(out["run"].id, run_id)
        self.assertEqual(out["run"].workflow_version, 1)
        self.assertEqual(out["task"].state.value, "closed")


if __name__ == "__main__":
    unittest.main()
