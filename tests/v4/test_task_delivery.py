"""Req: F357 — external handoff/deliver、reverify、受控 wait、nudge/escalate
与依赖自动解除测试：deliver 三 outcome 与闸（零账/重放/互锁）、reverify
委托、wait 登记/清除/环/立即 resolved、resolve_waiters 四接线面、
nudge/escalate 消息与权限、waiting_on 往返、system scope 可见性。
"""
import pathlib
import subprocess
import unittest

from agorad.access.completion_gate import CompletionGate, RecoverableGateError
from agorad.access.gitx import Gitx
from agorad.api import ApiError
from agorad.application import OperationService
from agorad.application.mailbox import MailboxService
from agorad.application.review import ReviewService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import worker_principal_for_task
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.registry import WorkflowRegistry
from tests import v3_harness as harness
from tests.v4.test_completion_workflow import (
    BASE,
    COMMIT,
    NOW,
    FakeGitx,
    FakeHost,
    FakeIdentity,
    FakeSessions,
)

OWNER = "pr-owner"
WORKER = "pr-worker"


class FakeAncestry:
    """ancestry(project_dir, base, commit)->bool 替身（可编程返回/抛错）。"""

    def __init__(self, result=True, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def __call__(self, project_dir, base, commit):
        self.calls.append((project_dir, base, commit))
        if self.exc is not None:
            raise self.exc
        return self.result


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
        self.ancestry = FakeAncestry(result=False)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                                 gate_state=self.gate.in_gate,
                                 ancestry=self.ancestry,
                                 root_principal_id="pr-root")
        self.dispatch = DispatchWorkflow(
            self.registry, self.tasks, self.ops, gitx=self.gitx,
            sessions=FakeSessions(), identity=FakeIdentity(), notify=None,
            clock=lambda: NOW)
        self.wf = None

    def make_completion(self):
        self.wf = CompletionWorkflow(self.registry, self.ops, self.review,
                                     self.gate, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                                 gate_state=self.gate.in_gate,
                                 completion=self.wf, ancestry=self.ancestry,
                                 root_principal_id="pr-root")
        return self.wf

    def seed_principals(self):
        with self.store.uow():
            self.store.put_principal("pr-root", "root")
            self.store.put_principal(OWNER, "dispatcher")
            self.store.put_principal(WORKER, "worker")

    def make_task(self, tid="ag-d1", state="running", owner=OWNER,
                  assignee=WORKER, delivery=None, waiting_on=None, **extra):
        worker = worker_principal_for_task(tid)
        d = {"id": tid, "version": 0, "state": state, "title": "t",
             "goal": "g", "owner_principal_id": owner,
             "project_dir": str(self.home.path),
             "review_policy": {"mode": "verify_only", "policy_version": 1},
             "delivery": delivery or {"deliverable": "managed"},
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        if assignee is not None:
            d["assignee_principal_id"] = assignee
        d.update(extra)
        if waiting_on:
            d["waiting_on"] = waiting_on
        with self.store.uow():
            self.store.put_principal(worker, "worker")
            self.store.put_task_v4(d)
        return d

    def external_full(self, tid="ag-e1"):
        """建单→真实派发链→complete 全绿→done+awaiting_external。"""
        self.seed_principals()
        self.make_completion()
        self.make_task(tid=tid, state="todo", owner="pr-root",
                       delivery={"deliverable": "external_branch"})
        self.dispatch.start(tid, "pr-root", "root", 1, f"op-disp-{tid}")
        worker = worker_principal_for_task(tid)
        self.tasks.start(worker, "worker", tid, 2, f"op-start-{tid}")
        self.gitx.heads[f"/envs/{tid}-env"] = COMMIT["sha"]
        return self.wf.complete(worker, "worker", tid, 3, COMMIT,
                                f"op-c-{tid}")

    def awaiting_task(self, tid="ag-e1"):
        """store 直置 done+awaiting_external。"""
        self.make_task(tid=tid, state="done",
                       delivery={"deliverable": "external_branch",
                                 "status": "awaiting_external",
                                 "commit": COMMIT["sha"],
                                 "handoff_at": NOW})
        return self.store.get_task_v4(tid)

    def msg_rows(self):
        return self.store.messages_v4_all()

    def dispatch_running(self, tid, owner="pr-root"):
        """todo 建单→派发链→running。"""
        self.make_task(tid, state="todo", owner=owner)
        self.dispatch.start(tid, "pr-root", "root", 1, f"op-disp-{tid}")
        worker = worker_principal_for_task(tid)
        self.tasks.start(worker, "worker", tid, 2, f"op-start-{tid}")
        self.gitx.heads[f"/envs/{tid}-env"] = COMMIT["sha"]
        return worker

    def completion_runs(self, tid):
        return [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid and r["name"] == "completion"]

    def mail(self):
        return MailboxService(self.store, self.ops, clock=lambda: NOW)


class TestDeliver(_Base):
    def test_delivered_two_hop_closed_version2(self):  # Req: F357
        self.awaiting_task("ag-dl1")
        task = self.tasks.deliver("pr-root", "root", "ag-dl1", 1, "delivered",
                                  commit=COMMIT["sha"], operation_id="op-dl1")
        self.assertEqual(task.state.value, "closed")
        self.assertEqual(task.version, 3)  # 两跳单写 version+2
        d = task.delivery
        self.assertEqual(d["status"], "delivered")
        self.assertIsNone(d["error"])
        self.assertEqual(d["commit"], COMMIT["sha"])  # handoff 字段保留
        self.assertEqual(d["deliverable"], "external_branch")
        # done→merged→closed 同 UoW 两跳两版（version+2）
        states = [v["state"] for v in self.store.task_v4_versions("ag-dl1")]
        self.assertEqual(states[-2:], ["merged", "closed"])
        self.assertEqual(states[-1], "closed")

    def test_delivered_owner_dispatcher_ok_worker_refused(self):  # Req: F357
        self.awaiting_task("ag-dl2")
        task = self.tasks.deliver(OWNER, "dispatcher", "ag-dl2", 1,
                                  "delivered", commit=COMMIT["sha"],
                                  operation_id="op-dl2")
        self.assertEqual(task.state.value, "closed")
        with self.store.uow():
            self.store.put_principal("pr-other", "dispatcher")
        for actor, role, ver in ((WORKER, "worker", 3),
                                 ("pr-other", "dispatcher", 3)):
            with self.subTest(actor=actor):
                with self.assertRaises(ApiError) as cm:
                    self.tasks.deliver(actor, role, "ag-dl2", ver, "delivered",
                                       commit=COMMIT["sha"],
                                       operation_id=f"op-dl-{actor}")
                self.assertEqual(cm.exception.code, "unauthorized")

    def test_param_gates_zero_operation(self):  # Req: F357
        self.awaiting_task("ag-dl5")
        bads = (("failed", {"commit": "zz"}),        # 非 40hex
                ("failed", {"commit": 5}),           # 非串
                ("bogus", {"commit": COMMIT["sha"]}),  # outcome 非法
                ("non_ff", {"commit": COMMIT["sha"]}),  # 缺 base
                ("non_ff", {"commit": COMMIT["sha"], "base": "ab"}))
        for i, (outcome, kw) in enumerate(bads):
            with self.subTest(i=i):
                with self.assertRaises(ApiError) as cm:
                    self.tasks.deliver("pr-root", "root", "ag-dl5", 1,
                                       outcome, operation_id=f"op-p{i}", **kw)
                self.assertEqual(cm.exception.code, "invalid_argument")
        # 大写归一
        task = self.tasks.deliver("pr-root", "root", "ag-dl5", 1, "failed",
                                  commit=COMMIT["sha"].upper(),
                                  operation_id="op-upper")
        self.assertEqual(task.state.value, "blocked")
        # ancestry 未注入的 non_ff → state_conflict 零账
        self.make_task("ag-dl6", state="done",
                       delivery={"deliverable": "external_branch",
                                 "status": "awaiting_external",
                                 "commit": COMMIT["sha"]})
        bare = TaskService(self.store, self.ops, clock=lambda: NOW)
        with self.assertRaises(ApiError) as cm:
            bare.deliver("pr-root", "root", "ag-dl6", 1, "non_ff",
                         commit=COMMIT["sha"], base=BASE,
                         operation_id="op-nf0")
        self.assertEqual(cm.exception.code, "state_conflict")

    def test_state_gates_zero_operation(self):  # Req: F357
        self.make_task("ag-s1", state="running")
        with self.assertRaises(ApiError) as cm:
            self.tasks.deliver("pr-root", "root", "ag-s1", 1, "delivered",
                               commit=COMMIT["sha"], operation_id="op-s1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.make_task("ag-s2", state="done")  # managed 非 awaiting
        with self.assertRaises(ApiError) as cm:
            self.tasks.deliver("pr-root", "root", "ag-s2", 1, "delivered",
                               commit=COMMIT["sha"], operation_id="op-s2")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.awaiting_task("ag-s3")
        with self.assertRaises(ApiError) as cm:  # stale commit（在案不符）
            self.tasks.deliver("pr-root", "root", "ag-s3", 1, "delivered",
                               commit="f" * 40, operation_id="op-s3")
        self.assertEqual(cm.exception.code, "state_conflict")
        for tid in ("ag-s1", "ag-s2", "ag-s3"):
            self.assertEqual(self.store.get_task_v4(tid)["version"], 1)
        self.assertEqual([r for r in self.msg_rows()
                          if r["channel"] == "task"], [])

    def test_failed_blocked_reason_default(self):  # Req: F357
        self.awaiting_task("ag-f1")
        task = self.tasks.deliver("pr-root", "root", "ag-f1", 1, "failed",
                                  commit=COMMIT["sha"], operation_id="op-f1")
        self.assertEqual(task.state.value, "blocked")
        self.assertEqual(task.delivery["status"], "failed")
        self.assertEqual(task.delivery["reason"], "external_delivery_failed")
        self.awaiting_task("ag-f2")
        task2 = self.tasks.deliver("pr-root", "root", "ag-f2", 1, "failed",
                                   commit=COMMIT["sha"], reason="host 5xx",
                                   operation_id="op-f2")
        self.assertEqual(task2.delivery["reason"], "host 5xx")

    def test_non_ff_three_branches(self):  # Req: F357
        self.awaiting_task("ag-n1")
        # ancestry False → diverged＋base 入账
        task = self.tasks.deliver("pr-root", "root", "ag-n1", 1, "non_ff",
                                  commit=COMMIT["sha"], base=BASE,
                                  operation_id="op-n1")
        self.assertEqual(task.state.value, "blocked")
        self.assertEqual(task.delivery["error"], "diverged")
        self.assertEqual(task.delivery["base"], BASE)
        self.assertEqual(self.ancestry.calls[-1],
                         (str(self.home.path), BASE, COMMIT["sha"]))
        # ancestry True → 协议矛盾 state_conflict 零改写
        self.awaiting_task("ag-n2")
        self.ancestry.result = True
        with self.assertRaises(ApiError) as cm:
            self.tasks.deliver("pr-root", "root", "ag-n2", 1, "non_ff",
                               commit=COMMIT["sha"], base=BASE,
                               operation_id="op-n2")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.store.get_task_v4("ag-n2")["version"], 1)
        # port 异常 → blocked＋external_base
        self.awaiting_task("ag-n3")
        self.ancestry.exc = RuntimeError("git boom")
        self.ancestry.result = False
        task = self.tasks.deliver("pr-root", "root", "ag-n3", 1, "non_ff",
                                  commit=COMMIT["sha"], base=BASE,
                                  operation_id="op-n3")
        self.assertEqual(task.state.value, "blocked")
        self.assertEqual(task.delivery["error"], "external_base")

    def test_non_ff_real_gitx_diverged(self):  # Req: F431
        # 真 gitx 接线：base 与 commit 真分叉（orphan root commit）→
        # diverged＋base 入账。既往：探测在写事务内跑 git 子进程被守卫
        # 拦成 UnitOfWorkViolation、宽 except 吞成 external_base——
        # diverged 生产不可达。
        repo = pathlib.Path(str(self.home.path))

        def git(*args):
            return subprocess.run(["git", *args], cwd=str(repo), check=True,
                                  capture_output=True, text=True)

        git("init", "-q", "-b", "main")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "--allow-empty", "-q", "-m", "base")
        base = git("rev-parse", "refs/heads/main").stdout.strip()
        git("checkout", "-q", "--orphan", "diverged")
        (repo / "x.txt").write_text("x\n")
        git("add", "x.txt")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "diverged")
        commit = git("rev-parse", "refs/heads/diverged").stdout.strip()
        gitx = Gitx()
        self.assertFalse(gitx.is_ancestor(str(repo), base, commit))  # 真分叉
        self.make_task("ag-ng", state="done",
                       delivery={"deliverable": "external_branch",
                                 "status": "awaiting_external",
                                 "commit": commit, "handoff_at": NOW})
        tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                            gate_state=self.gate.in_gate,
                            ancestry=gitx.is_ancestor,
                            root_principal_id="pr-root")
        task = tasks.deliver("pr-root", "root", "ag-ng", 1, "non_ff",
                             commit=commit, base=base, operation_id="op-ng")
        self.assertEqual(task.state.value, "blocked")
        self.assertEqual(task.delivery["error"], "diverged")
        self.assertEqual(task.delivery["base"], base)

    def test_same_op_replay_first_response(self):  # Req: F357
        self.awaiting_task("ag-r1")
        out1 = self.tasks.deliver("pr-root", "root", "ag-r1", 1, "delivered",
                                  commit=COMMIT["sha"], operation_id="op-r1")
        out2 = self.tasks.deliver("pr-root", "root", "ag-r1", 1, "delivered",
                                  commit=COMMIT["sha"], operation_id="op-r1")
        self.assertEqual(out1.version, out2.version)
        self.assertEqual(out1.state, out2.state)
        self.assertEqual(self.store.get_task_v4("ag-r1")["version"], 3)
        # 异载荷同键拒
        with self.assertRaises(ApiError) as cm:
            self.tasks.deliver("pr-root", "root", "ag-r1", 1, "failed",
                               commit=COMMIT["sha"], operation_id="op-r1")
        self.assertEqual(cm.exception.code, "idempotency_conflict")

    def test_cancel_first_lands_deliver_zero_mutation(self):  # Req: F357
        self.awaiting_task("ag-cc")
        cancelled = self.tasks.cancel("pr-root", "root", "ag-cc", 1,
                                      operation_id="op-cancel")
        self.assertEqual(cancelled.state.value, "cancelled")
        with self.assertRaises(ApiError) as cm:
            self.tasks.deliver("pr-root", "root", "ag-cc", 2, "delivered",
                               commit=COMMIT["sha"], operation_id="op-dl")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.store.get_task_v4("ag-cc")["version"], 2)
        # deliver 先 closed 后 cancel 拒
        self.awaiting_task("ag-cd")
        self.tasks.deliver("pr-root", "root", "ag-cd", 1, "delivered",
                           commit=COMMIT["sha"], operation_id="op-cd")
        with self.assertRaises(ApiError) as cm:
            self.tasks.cancel("pr-root", "root", "ag-cd", 3,
                              operation_id="op-cd2")
        self.assertEqual(cm.exception.code, "state_conflict")


class TestReverifyDelegation(_Base):
    def test_reverify_done_new_run_recloses(self):  # Req: F357
        self.seed_principals()
        self.make_completion()
        worker = self.dispatch_running("ag-rv2")
        # infra error→done 驻留＋终态 FAILED run（reverify 起点）
        self.host.verify_env_outcome = "infra_error"
        done = self.wf.complete(worker, "worker", "ag-rv2", 3, COMMIT,
                                "op-c2")
        self.assertEqual(done["task"].state.value, "done")
        n = len(self.host.calls)
        self.host.verify_env_outcome = "passed"
        out = self.tasks.reverify("pr-root", "root", "ag-rv2",
                                  done["task"].version, "op-rv")
        self.assertEqual(out["task"].state.value, "closed")
        self.assertNotEqual(out["run"].id, done["run"].id)  # 新 run 新 effect
        self.assertGreater(len(self.host.calls), n)  # verify 重跑
        # 同 op 重放稳定零第二个 run（completion run 恰两个）
        again = self.tasks.reverify("pr-root", "root", "ag-rv2",
                                    done["task"].version, "op-rv")
        self.assertEqual(again["run"].id, out["run"].id)
        self.assertEqual(len(self.completion_runs("ag-rv2")), 2)

    def test_reverify_retry_in_settle_window(self):  # Req: F357
        # settle 完成→final 未落账窗内的同 op 重试：返首响应零新 run
        # （非 state_conflict——B册 finding 1 回归）
        self.seed_principals()
        self.make_completion()
        worker = self.dispatch_running("ag-rw1")
        self.host.verify_env_outcome = "infra_error"  # done 驻留起点
        done = self.wf.complete(worker, "worker", "ag-rw1", 3, COMMIT,
                                "op-cw1")
        self.assertEqual(done["task"].state.value, "done")
        ver = done["task"].version
        self.host.verify_env_outcome = "passed"
        orig_drive = self.wf.drive
        box = {}

        def drive_with_retry(task_id, run_id):
            self.wf.drive = orig_drive  # 还原：仅首 settle 触发一次重试
            out = orig_drive(task_id, run_id)  # 结算 closed（final 未落账）
            box["retry"] = self.tasks.reverify("pr-root", "root", task_id,
                                               ver, "op-rw")
            return out

        self.wf.drive = drive_with_retry
        out = self.tasks.reverify("pr-root", "root", "ag-rw1", ver, "op-rw")
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(box["retry"]["task"].state.value, "closed")
        self.assertEqual(out["run"].id, box["retry"]["run"].id)
        self.assertEqual(len(self.completion_runs("ag-rw1")), 2)  # 零新 run

    def test_reverify_gates(self):  # Req: F357
        self.external_full("ag-rv3")  # awaiting
        with self.assertRaises(ApiError) as cm:  # awaiting 拒且不改 handoff
            self.tasks.reverify("pr-root", "root", "ag-rv3", 5, "op-g1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.make_task("ag-rv4", state="running")
        with self.assertRaises(ApiError) as cm:  # 非 done 拒
            self.tasks.reverify("pr-root", "root", "ag-rv4", 1, "op-g2")
        self.assertEqual(cm.exception.code, "state_conflict")
        with self.assertRaises(ApiError) as cm:  # worker 拒
            self.tasks.reverify(WORKER, "worker", "ag-rv3", 5, "op-g3")
        self.assertEqual(cm.exception.code, "unauthorized")
        self.make_task("ag-rv8", state="closed")
        with self.assertRaises(ApiError) as cm:  # 终态拒
            self.tasks.reverify("pr-root", "root", "ag-rv8", 1, "op-g5")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.make_task("ag-rv9", state="done", cancel_state="queued")
        with self.assertRaises(ApiError) as cm:  # cancel queued 拒
            self.tasks.reverify("pr-root", "root", "ag-rv9", 1, "op-g6")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.make_task("ag-rv5", state="done")
        bare = TaskService(self.store, self.ops, clock=lambda: NOW)
        with self.assertRaises(ApiError) as cm:  # 缺注入≠裸 AttributeError
            bare.reverify("pr-root", "root", "ag-rv5", 1, "op-g4")
        self.assertEqual(cm.exception.code, "state_conflict")

    def completion_runs(self, tid):
        return [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid and r["name"] == "completion"]

    def test_reverify_inflight_reuse_no_orphan(self):  # Req: F357
        self.seed_principals()
        self.make_completion()
        worker = self.dispatch_running("ag-rv6")
        self.host.verify_env_outcome = "infra_error"  # done＋终态 FAILED run
        out = self.wf.complete(worker, "worker", "ag-rv6", 3, COMMIT,
                               "op-c6")
        self.assertEqual(out["task"].state.value, "done")
        ver = out["task"].version
        self.host.verify_env_outcome = "passed"
        self.host.fail = "verify_env"  # reverify drive 挂 waiting（crash 面）
        with self.assertRaises(RecoverableGateError):
            self.tasks.reverify("pr-root", "root", "ag-rv6", ver, "op-rv6")
        bumped = self.tasks.get("pr-root", "root", "ag-rv6")
        self.assertEqual(bumped.version, ver + 1)  # ①bump：done version+1
        self.assertEqual(bumped.state.value, "done")
        with self.assertRaises(ApiError) as cm:  # 异 op：in-flight＝门内拒
            self.tasks.reverify("pr-root", "root", "ag-rv6", ver, "op-rv7")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.host.fail = None
        # 同 op 重入：恢复复用自建 in-flight run，零孤儿 run
        out2 = self.tasks.reverify("pr-root", "root", "ag-rv6", ver,
                                   "op-rv6")
        self.assertEqual(out2["task"].state.value, "closed")
        runs = self.completion_runs("ag-rv6")
        self.assertEqual(len(runs), 2)  # complete＋reverify 各一
        self.assertNotEqual(out2["run"].id, out["run"].id)  # 老终态不复用


class TestWait(_Base):
    def test_register_and_clear(self):  # Req: F357
        self.make_task("ag-w1", state="running")
        self.make_task("ag-dep1", state="running", owner="pr-root")
        out = self.tasks.wait("pr-root", "root", "ag-w1", 1, "ag-dep1",
                              operation_id="op-w1")
        self.assertFalse(out["resolved"])
        self.assertEqual(out["task"].waiting_on, "ag-dep1")
        self.assertEqual(out["task"].version, 2)
        same = self.tasks.wait("pr-root", "root", "ag-w1", 2, "ag-dep1",
                               operation_id="op-w2")  # 同值重入零 bump
        self.assertEqual(same["task"].version, 2)
        self.assertEqual(self.store.get_task_v4("ag-w1")["version"], 2)
        out = self.tasks.wait("pr-root", "root", "ag-w1", 2, None,
                              operation_id="op-w3")  # 清除 version+1
        self.assertIsNone(out["task"].waiting_on)
        self.assertEqual(out["task"].version, 3)
        out = self.tasks.wait("pr-root", "root", "ag-w1", 3, None,
                              operation_id="op-w4")  # 已 None 再清零 operation
        self.assertEqual(out["task"].version, 3)
        with self.assertRaises(ApiError) as cm:  # task.update 禁改
            self.tasks.update("pr-root", "root", "ag-w1",
                              {"waiting_on": "ag-dep1"}, 3, "op-w5")
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_wait_gates(self):  # Req: F357
        self.make_task("ag-w2", state="done")
        self.make_task("ag-dep2", state="running", owner="pr-root")
        with self.assertRaises(ApiError) as cm:  # 仅 running
            self.tasks.wait("pr-root", "root", "ag-w2", 1, "ag-dep2",
                            operation_id="op-x1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.make_task("ag-w3", state="running")
        with self.assertRaises(ApiError) as cm:  # 依赖不存在
            self.tasks.wait("pr-root", "root", "ag-w3", 1, "ag-nope",
                            operation_id="op-x2")
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(ApiError) as cm:  # 自环
            self.tasks.wait("pr-root", "root", "ag-w3", 1, "ag-w3",
                            operation_id="op-x3")
        self.assertEqual(cm.exception.code, "state_conflict")
        with self.assertRaises(ApiError) as cm:  # worker 拒
            self.tasks.wait(WORKER, "worker", "ag-w3", 1, "ag-dep2",
                            operation_id="op-x4")
        self.assertEqual(cm.exception.code, "unauthorized")

    def test_waiting_on_after_bilateral_cycle(self):  # Req: F357
        # ag-a1 after=ag-dep3；ag-dep3 waiting_on=ag-a1 → 成环
        self.make_task("ag-a1", state="running", after=["ag-dep3"])
        self.make_task("ag-dep3", state="running", owner="pr-root",
                       waiting_on="ag-a1")
        with self.assertRaises(ApiError) as cm:
            self.tasks.wait("pr-root", "root", "ag-a1", 1, "ag-dep3",
                            operation_id="op-cy1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertIn("环", cm.exception.message)

    def test_immediate_resolved_dual_notify(self):  # Req: F357
        self.make_task("ag-w4", state="running", assignee=WORKER)
        self.make_task("ag-dep4", state="closed", owner="pr-root")
        out = self.tasks.wait("pr-root", "root", "ag-w4", 1, "ag-dep4",
                              operation_id="op-i1")
        self.assertTrue(out["resolved"])
        self.assertIsNone(out["task"].waiting_on)
        self.assertEqual(out["task"].version, 1)  # 零 bump
        msgs = [m for m in self.msg_rows() if m["task_id"] == "ag-w4"]
        self.assertEqual(sorted(m["to_principal_id"] for m in msgs),
                         [OWNER, WORKER])  # assignee＋owner 双通知
        for m in msgs:
            self.assertEqual(m["channel"], "task")
            self.assertEqual(m["kind"], "note")
            self.assertTrue(m["wake"])
        # 重放零重复消息（重放后重查 store——禁对旧列表引用做无效断言）
        self.tasks.wait("pr-root", "root", "ag-w4", 1, "ag-dep4",
                        operation_id="op-i1")
        self.assertEqual(len([m for m in self.msg_rows()
                              if m["task_id"] == "ag-w4"]), 2)  # Req: F358


class TestResolveWaitersWiring(_Base):
    def test_direct_cancel_resolves_waiter(self):  # Req: F357
        self.make_task("ag-z1", state="running", waiting_on="ag-z0")
        self.make_task("ag-z2", state="running", waiting_on="ag-z9")
        self.make_task("ag-z0", state="running", owner="pr-root")
        task = self.tasks.cancel("pr-root", "root", "ag-z0", 1,
                                 operation_id="op-z0")
        self.assertEqual(task.state.value, "cancelled")
        waiter = self.tasks.get("pr-root", "root", "ag-z1")
        self.assertIsNone(waiter.waiting_on)  # dep waiter 解除
        self.assertEqual(waiter.version, 2)
        self.assertEqual(self.tasks.get("pr-root", "root",
                                        "ag-z2").waiting_on, "ag-z9")
        tos = sorted(m["to_principal_id"] for m in self.msg_rows()
                     if m["task_id"] == "ag-z1")
        self.assertEqual(tos, [OWNER, WORKER])  # owner＋assignee 各一条

    def test_completion_closed_and_blocked_resolve(self):  # Req: F357
        # managed 全绿 closed → waiter 解除
        self.seed_principals()
        self.make_completion()
        self.make_task("ag-wait1", state="running", waiting_on="ag-m1")
        worker = self.dispatch_running("ag-m1")
        out = self.wf.complete(worker, "worker", "ag-m1", 3, COMMIT,
                               "op-cm1")
        self.assertEqual(out["task"].state.value, "closed")
        waiter = self.store.get_task_v4("ag-wait1")
        self.assertIsNone(waiter.get("waiting_on"))
        self.assertEqual(waiter["version"], 2)
        n_msgs = len([m for m in self.msg_rows()
                      if m["task_id"] == "ag-wait1"])
        self.wf.drive("ag-m1", out["run"].id)  # 结算重放零重复消息
        self.assertEqual(len([m for m in self.msg_rows()
                              if m["task_id"] == "ag-wait1"]), n_msgs)
        # delivery blocked → waiter 解除（dep_state=blocked）
        self.make_task("ag-wait2", state="running", waiting_on="ag-m2")
        worker = self.dispatch_running("ag-m2")
        self.host.deliver_outcome = "failed"
        out = self.wf.complete(worker, "worker", "ag-m2", 3, COMMIT,
                               "op-cm2")
        self.assertEqual(out["task"].state.value, "blocked")
        waiter = self.store.get_task_v4("ag-wait2")
        self.assertIsNone(waiter.get("waiting_on"))
        self.assertEqual(waiter["version"], 2)

    def test_completion_cancel_and_deliver_resolve(self):  # Req: F357
        # completion cancel 收口 → waiter 解除
        self.seed_principals()
        self.make_completion()
        self.make_task("ag-wait3", state="running", waiting_on="ag-k1")
        worker = self.dispatch_running("ag-k1")
        self.host.fail = "verify_env"
        with self.assertRaises(RecoverableGateError):
            self.wf.complete(worker, "worker", "ag-k1", 3, COMMIT, "op-ck1")
        done = self.tasks.get("pr-root", "root", "ag-k1")
        cancelled = self.tasks.cancel("pr-root", "root", "ag-k1",
                                      expected_version=done.version,
                                      operation_id="op-ck1c")
        self.assertEqual(cancelled.cancel_state, "queued")
        self.wf.complete(worker, "worker", "ag-k1", cancelled.version,
                         COMMIT, "op-ck1")
        self.assertEqual(self.store.get_task_v4("ag-k1")["state"],
                         "cancelled")
        waiter = self.store.get_task_v4("ag-wait3")
        self.assertIsNone(waiter.get("waiting_on"))
        # external deliver closed → waiter 解除
        self.external_full("ag-e9")
        self.make_task("ag-wait4", state="running", waiting_on="ag-e9")
        self.tasks.deliver("pr-root", "root", "ag-e9", 5, "delivered",
                           commit=COMMIT["sha"], operation_id="op-e9")
        waiter = self.store.get_task_v4("ag-wait4")
        self.assertIsNone(waiter.get("waiting_on"))
        self.assertEqual(waiter["version"], 2)


class TestNudgeEscalate(_Base):
    def test_nudge_to_assignee(self):  # Req: F357
        self.make_task("ag-nn1", state="running", assignee=WORKER)
        ver = self.store.get_task_v4("ag-nn1")["version"]
        out = self.tasks.nudge("pr-root", "root", "ag-nn1", "op-nn1")
        self.assertEqual(out, {"nudged": True, "to": WORKER})
        self.assertEqual(self.store.get_task_v4("ag-nn1")["version"], ver)
        (m,) = [x for x in self.msg_rows() if x["task_id"] == "ag-nn1"]
        self.assertEqual(m["channel"], "task")
        self.assertEqual(m["kind"], "note")
        self.assertTrue(m["wake"])
        self.assertEqual(m["to_principal_id"], WORKER)
        # 重放零重复
        self.tasks.nudge("pr-root", "root", "ag-nn1", "op-nn1")
        self.assertEqual(len([x for x in self.msg_rows()
                              if x["task_id"] == "ag-nn1"]), 1)

    def test_nudge_negative_zero_operation(self):  # Req: F357
        self.make_task("ag-nn2", state="running", assignee=None)
        out = self.tasks.nudge("pr-root", "root", "ag-nn2", "op-nn2")
        self.assertEqual(out, {"nudged": False, "reason": "no_assignee"})
        self.make_task("ag-nn3", state="closed", assignee=WORKER)
        out = self.tasks.nudge("pr-root", "root", "ag-nn3", "op-nn3")
        self.assertFalse(out["nudged"])
        self.assertEqual(self.msg_rows(), [])
        with self.assertRaises(ApiError) as cm:  # worker 拒
            self.tasks.nudge(WORKER, "worker", "ag-nn3", "op-nn4")
        self.assertEqual(cm.exception.code, "unauthorized")

    def test_escalate_to_owner_or_root(self):  # Req: F357
        self.seed_principals()
        self.make_task("ag-es1", state="running", owner=OWNER)
        out = self.tasks.escalate("pr-root", "root", "ag-es1", "op-es1")
        self.assertEqual(out, {"escalated": True, "to": OWNER})
        (m,) = [x for x in self.msg_rows() if x["task_id"] == "ag-es1"]
        self.assertEqual((m["channel"], m["kind"], m["wake"],
                          m["from_principal_id"], m["to_principal_id"]),
                         ("system", "escalate", True, "system-agorad",
                          OWNER))
        # owner 缺失（principal 不存在）→ 注入 root_principal_id
        self.make_task("ag-es2", state="running", owner="pr-gone")
        out = self.tasks.escalate("pr-root", "root", "ag-es2", "op-es2")
        self.assertEqual(out, {"escalated": True, "to": "pr-root"})
        # owner role=worker → root_principal_id
        with self.store.uow():
            self.store.put_principal("pr-wowner", "worker")
        self.make_task("ag-es3", state="running", owner="pr-wowner")
        out = self.tasks.escalate("pr-root", "root", "ag-es3", "op-es3")
        self.assertEqual(out["to"], "pr-root")
        # 重放零重复
        self.tasks.escalate("pr-root", "root", "ag-es3", "op-es3")
        self.assertEqual(len([x for x in self.msg_rows()
                              if x["task_id"] == "ag-es3"]), 1)
        with self.assertRaises(ApiError) as cm:  # worker 拒
            self.tasks.escalate(WORKER, "worker", "ag-es1", "op-es4")
        self.assertEqual(cm.exception.code, "unauthorized")


class TestWaitingOnPersistence(_Base):
    def test_store_projection_roundtrip(self):  # Req: F357
        self.make_task("ag-p1", state="running", waiting_on="ag-dep9")
        self.assertEqual(self.tasks.get("pr-root", "root",
                                        "ag-p1").waiting_on, "ag-dep9")
        items = self.tasks.list("pr-root", "root", view="summary")["items"]
        self.assertEqual(next(x for x in items
                              if x["id"] == "ag-p1")["waiting_on"],
                         "ag-dep9")  # summary 从 row 读
        # 既有任务（无键）读 None
        self.make_task("ag-p2", state="running")
        self.assertIsNone(self.tasks.get("pr-root", "root",
                                         "ag-p2").waiting_on)
        items = self.tasks.list("pr-root", "root", view="summary")["items"]
        self.assertIsNone(next(x for x in items
                               if x["id"] == "ag-p2")["waiting_on"])


class TestSystemScope(_Base):
    def test_system_recipient_visibility(self):  # Req: F357
        self.seed_principals()
        self.make_task("ag-sc1", state="running", owner=OWNER)
        self.tasks.escalate("pr-root", "root", "ag-sc1", "op-sc1")
        (mid,) = [m["id"] for m in self.msg_rows()
                  if m["task_id"] == "ag-sc1"]
        mail = self.mail()
        # 显式 recipient 可见（get/list/pull 一致）
        self.assertIsNotNone(mail.get(OWNER, "dispatcher", mid))
        rows = mail.list(OWNER, "dispatcher", channel="system")["items"]
        self.assertEqual([m["id"] for m in rows], [mid])
        with self.store.uow():
            self.store.upsert_inbox_cursor(OWNER, 0)
        pulled = mail.pull(OWNER, "dispatcher")["items"]
        self.assertEqual([m["id"] for m in pulled], [mid])
        # foreign 不可见
        self.assertIsNone(mail.get(WORKER, "worker", mid))
        self.assertEqual(mail.list(WORKER, "worker",
                                   channel="system")["items"], [])
        with self.store.uow():
            self.store.put_principal("pr-disp2", "dispatcher")
        self.assertIsNone(mail.get("pr-disp2", "dispatcher", mid))
        # root 全量不变
        self.assertIsNotNone(mail.get("pr-root", "root", mid))
        # 公共 message.create 伪造 system/escalate 仍拒
        with self.assertRaises(ApiError) as cm:
            mail.create("pr-root", "root",
                        {"channel": "system", "kind": "escalate",
                         "body": "forge", "to_principal_id": OWNER},
                        "op-forge")
        self.assertEqual(cm.exception.code, "unauthorized")


if __name__ == "__main__":
    unittest.main()
