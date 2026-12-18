"""Req: F356 — attestation 真实恢复＋Completion 确定性配置错终态化测试。

ReviewService.attest 对 opencode/command policy 任务放行（root/owner
dispatcher），机器任务真实人工恢复替代 store 直写伪造；verify_only
（含缺省）仍 state_conflict；policy_version 继承＋正 int 严格闸（bool
拒）；组合键 mode 固定 attestation、command 分量 None 与机器组合隔离；
run('attestation') 仍 invalid_argument；attestation policy 原路径不变。
Completion：机器 review error→done/FAILED 后真实 attest pinned 坐标→
再次 complete 恢复 delivery（零 store 直写冒充）；门内 passed 证明被
外部 new head/base run supersede 后 fail-closed（零 delivery、错误坐标
不变绿），attest pinned 后恢复，旧历史保留；确定性 invalid_argument/
state_conflict 结算 done/FAILED outcome=review_error 不留 waiting；非
queued version_conflict/not_found 仍穿出。
"""
import json
import unittest

from agorad.api import ApiError
from agorad.access.completion_gate import (CompletionGate,
                                           RecoverableGateError)
from agorad.application import OperationService
from agorad.application.review import ReviewService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec, worker_principal_for_task
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.registry import WorkflowRegistry
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, DISP2, WORK = "pr-root", "pr-disp", "pr-disp2", "pr-work"
HEAD = "a" * 40
HEAD2 = "b" * 40
BASE = "c" * 40
COMMIT = {"kind": "commit", "sha": HEAD}
CMD = "python review_tool.py"


def rep(head, base, findings=None):
    return json.dumps({"head": head, "base": base,
                       "findings": findings or []})


class FakeGitx:
    def __init__(self):
        self.heads = {}

    def build_env(self, project_dir, tid, branch=None):
        return f"/envs/{tid}-env"

    def head(self, env):
        return self.heads.get(env, BASE)


class FakeEnvBuilder:
    def build_env_at(self, project_dir, task_id, base_sha):
        return f"/co-{task_id}"


class FakeRunner:
    def __init__(self, result):
        self.result = result

    def run_review(self, command, cwd, env, timeout_ms):
        return dict(self.result)


class FakeSessions:
    """Req: F354 契约面替身——session 定闲＋末条 assistant 携可配报文。"""

    def __init__(self, report=""):
        self.report = report
        self.created = []

    def create(self, env, boot, title=None, model=None, harness=None):
        self.created.append((env, boot))
        return "sid-1"

    def session(self, sid):
        return {"id": "sid-1", "time": {"updated": NOW, "idle": NOW + 1}}

    def messages(self, sid):
        return [{"type": "user", "role": "user",
                 "content": [{"type": "text", "text": "[agora] boot"}],
                 "time": {"created": NOW}},
                {"type": "assistant", "role": "assistant",
                 "content": [{"type": "text", "text": self.report}],
                 "time": {"created": NOW + 1000}},
                {"type": "idle", "time": {"created": NOW + 2000}}]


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
    def __init__(self):
        self.calls = []
        self.fail = None

    def _maybe_fail(self, label):
        if self.fail == label:
            self.fail = None
            raise RecoverableGateError(f"{label} 瞬时失败")

    def verify_env(self, task_id, *, head, base, effect_id):
        self.calls.append(("verify_env", head, base, effect_id))
        return {"outcome": "passed"}

    def verify_integration(self, task_id, *, head, base, effect_id):
        self.calls.append(("verify_integration", head, base, effect_id))
        self._maybe_fail("verify_integration")
        return {"outcome": "passed"}

    def deliver(self, task_id, *, head, base, effect_id, integration_sha=None):
        self.calls.append(("deliver", head, base, effect_id))
        self._maybe_fail("deliver")
        return {"outcome": "delivered"}

    def notify(self, task_id, *, effect_id):
        self.calls.append(("notify", effect_id))
        return {"sent": True}


def att_for(head=HEAD, base=BASE, actor=ROOT, role="root", evidence=None):
    return {"head_sha": head, "base_sha": base, "findings": [],
            "reviewer": {"principal_id": actor, "role": role},
            "evidence": evidence if evidence is not None
            else {"note": "人工复核通过"}}


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (DISP2, "dispatcher"), (WORK, "worker")):
                self.store.put_principal(pid, role)
        self.gitx, self.host = FakeGitx(), FakeHost()
        self.review = self.make_review()
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                                   host=self.host, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW,
                                 gate_state=self.gate.in_gate)
        self.dispatch = DispatchWorkflow(
            self.registry, self.tasks, self.ops, gitx=self.gitx,
            sessions=FakeSessions(), identity=FakeIdentity(), notify=None,
            clock=lambda: NOW)

    def make_review(self, **deps):
        return ReviewService(self.store, self.ops, clock=lambda: NOW, **deps)

    def make_task(self, tid="ag-t1", owner=DISP, policy=None):
        """TaskService 真建单（id 服务端配，tid 仅 op 后缀）；review_policy
        无通路——store 直写夹具。"""
        t = self.tasks.create(owner, "root", TaskCreateSpec(
            goal="g", execution={"model": "prov/m-1",
                                 "project_dir": str(self.home.path)}),
            f"op-ct-{tid}")
        t = self.tasks.assign_for_dispatch(t.id, WORK, t.version)
        if policy:
            with self.store.uow():
                row = self.store.get_task_v4(t.id)
                row["review_policy"] = policy
                row["version"] = 0
                row["updated_at_ms"] = NOW
                self.store.put_task_v4(row)
        return self.store.get_task_v4(t.id)

    def attest(self, tid, actor=ROOT, role="root", att=None, op="op-a"):
        row = self.store.get_task_v4(tid)
        return self.review.attest(actor, role, tid,
                                  att or att_for(actor=actor, role=role),
                                  row["version"], op)

    def dispatch_task(self, tid="ag-c1", review_policy=None, **extra):
        worker = worker_principal_for_task(tid)
        with self.store.uow():
            self.store.put_principal(worker, "worker")
        d = {"id": tid, "version": 0, "state": "todo", "title": "t",
             "goal": "g", "owner_principal_id": ROOT,
             "project_dir": str(self.home.path),
             "review_policy": review_policy or
             {"mode": "verify_only", "policy_version": 1},
             "delivery": {"deliverable": "managed"},
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        d.update(extra)
        with self.store.uow():
            self.store.put_task_v4(d)
        self.dispatch.start(tid, ROOT, "root", 1, f"op-disp-{tid}")
        self.tasks.start(worker, "worker", tid, 2, f"op-start-{tid}")
        self.gitx.heads[f"/envs/{tid}-env"] = HEAD  # worker 已提交

    def make_wf(self, review=None):
        return CompletionWorkflow(self.registry, self.ops,
                                  review or self.review, self.gate,
                                  clock=lambda: NOW)

    def complete(self, tid="ag-c1", actor=None, role="worker", ver=None,
                 result=COMMIT, op="op-c1", wf=None):
        if actor is None:
            actor = worker_principal_for_task(tid)
        if ver is None:
            ver = self.store.get_task_v4(tid)["version"]
        return (wf or self.wf).complete(actor, role, tid, ver, result, op)

    def machine_review(self, report, runner=None):
        """带真实 checkout/session/runner 依赖的 ReviewService（机器 run
        可真跑——禁 store 直写伪造证明）。"""
        deps = {"env_builder": FakeEnvBuilder()}
        if runner is not None:
            deps["command_runner"] = runner
        else:
            deps["sessions"] = FakeSessions(report=report)
        return self.make_review(**deps)

    def reviews(self, tid):
        return sorted((r for r in self.store.reviews_v4_all()
                       if r["task_id"] == tid), key=lambda r: r["id"])

    def run_rows(self, tid):
        return [r for r in self.store.workflow_runs_all()
                if r["task_id"] == tid and r["name"] == "completion"]

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code)


class TestAttestMachinePolicy(_Base):
    """attest 对机器 policy 放行（Req: F356 修复要求 1/2）。"""

    def test_opencode_and_command_policy_attest_pass(self):  # Req: F356
        t = self.make_task(tid="ag-oc", owner=DISP,
                           policy={"mode": "opencode", "policy_version": 7})
        out = self.attest(t["id"], actor=DISP, role="dispatcher", op="op-m1")
        self.assertEqual((out["state"], out["mode"], out["policy_version"]),
                         ("passed", "attestation", 7))  # pv 继承 policy
        self.assertEqual((out["head_sha"], out["base_sha"]), (HEAD, BASE))
        t2 = self.make_task(tid="ag-cmd",
                            policy={"mode": "command", "policy_version": 2})
        out2 = self.attest(t2["id"], op="op-m2")
        self.assertEqual((out2["state"], out2["policy_version"]),
                         ("passed", 2))

    def test_worker_and_non_owner_rejected(self):  # Req: F356——权限集不变
        t = self.make_task(tid="ag-perm", owner=DISP,
                           policy={"mode": "opencode", "policy_version": 1})
        self._code(lambda: self.attest(t["id"], actor=WORK, role="worker",
                                       op="op-p1"), "unauthorized")
        self._code(lambda: self.attest(t["id"], actor=DISP2,
                                       role="dispatcher", op="op-p2"),
                   "unauthorized")  # 非 owner dispatcher
        self._code(lambda: self.attest(t["id"], att={"head_sha": HEAD},
                                       op="op-p3"),
                   "invalid_argument")  # 五键校验不变

    def test_verify_only_and_default_state_conflict(self):  # Req: F356
        t = self.make_task(tid="ag-vdef", policy=None)  # 缺省 verify_only
        self._code(lambda: self.attest(t["id"], op="op-v1"),
                   "state_conflict")
        t2 = self.make_task(tid="ag-vex",
                            policy={"mode": "verify_only",
                                    "policy_version": 1})
        self._code(lambda: self.attest(t2["id"], op="op-v2"),
                   "state_conflict")

    def test_policy_version_strict(self):  # Req: F356——正 int 严格闸
        for i, pv in ((0, True), (1, 0), (2, -1), (3, 1.0)):
            t = self.make_task(
                tid=f"ag-pv{i}",
                policy={"mode": "opencode", "policy_version": pv})
            self._code(lambda t=t, i=i: self.attest(t["id"],
                                                    op=f"op-pv{i}"),
                       "invalid_argument")
        t = self.make_task(tid="ag-pvok", policy={"mode": "opencode"})
        out = self.attest(t["id"], op="op-pv-ok")  # 缺省 pv=1
        self.assertEqual(out["policy_version"], 1)

    def test_attestation_policy_unchanged_and_run_still_rejects(self):  # F356
        t = self.make_task(tid="ag-att",
                           policy={"mode": "attestation",
                                   "policy_version": 3})
        out = self.attest(t["id"], op="op-a1")  # 原路径不变
        self.assertEqual((out["state"], out["mode"], out["policy_version"]),
                         ("passed", "attestation", 3))
        t2 = self.make_task(tid="ag-oc2",
                            policy={"mode": "opencode", "policy_version": 1})
        self._code(lambda: self.review.run(  # attestation policy：专面拒
            t["id"], HEAD, BASE, self.store.get_task_v4(t["id"])["version"],
            "attestation", "op-ra"), "invalid_argument")
        self._code(lambda: self.review.run(  # 机器 policy：policy 闸拒
            t2["id"], HEAD, BASE, self.store.get_task_v4(t2["id"])["version"],
            "attestation", "op-ra2"), "state_conflict")

    def test_combo_isolated_from_machine_and_replay(self):  # Req: F356
        t = self.make_task(tid="ag-iso",
                           policy={"mode": "command", "policy_version": 2})
        att = att_for(evidence={"command": CMD})  # evidence 含 command 键
        r1 = self.attest(t["id"], att=att, op="op-i1")
        r2 = self.attest(t["id"], att=att, op="op-i2")  # 同组合异 op 重放
        self.assertEqual(r1["id"], r2["id"])
        machine = self.machine_review(  # command 走 runner（真实链）
            None, runner=FakeRunner({"rc": 0, "report": rep(HEAD, BASE),
                                     "error": None}))
        r3 = machine.run(t["id"], HEAD, BASE,
                         self.store.get_task_v4(t["id"])["version"],
                         "command", "op-i3", command=CMD)
        self.assertNotEqual(r3["id"], r1["id"])  # 与机器组合隔离
        self.assertEqual((r3["mode"], r3["state"]), ("command", "passed"))
        self.assertEqual(self.store.get_review_v4(r1["id"])["state"],
                         "superseded")  # 新 run 压栈旧 attestation（历史保留）


class TestCompletionAttestRecovery(_Base):
    """真实 attest 恢复 completion（Req: F356 修复要求 3——禁 store 直写）。"""

    def test_machine_error_then_real_attest_delivers(self):  # Req: F356
        tid = "ag-rec1"
        self.dispatch_task(tid=tid,
                           review_policy={"mode": "opencode",
                                          "policy_version": 1})
        self.review = self.machine_review("{nope")  # 机器 review error
        self.wf = self.make_wf()
        out1 = self.complete(tid=tid, wf=self.wf)
        self.assertEqual(out1["task"].state.value, "done")
        self.assertEqual(out1["run"].state.value, "failed")
        self.assertEqual(out1["outcome"]["outcome"], "review_error")
        # 真实 attest pinned 坐标（root——非 store 直写）
        att = self.review.attest(ROOT, "root", tid,
                                 att_for(), out1["task"].version, "op-att")
        self.assertEqual((att["state"], att["mode"], att["head_sha"],
                          att["base_sha"]),
                         ("passed", "attestation", HEAD, BASE))
        out2 = self.complete(tid=tid, op="op-retry", wf=self.wf)
        self.assertEqual(out2["task"].state.value, "closed")
        self.assertEqual(out2["outcome"]["outcome"], "delivered")
        self.assertNotEqual(out2["run"].id, out1["run"].id)  # 新 run 继续
        rows = self.reviews(tid)
        self.assertEqual(sorted(r["state"] for r in rows),
                         ["passed", "superseded"])  # error 压栈历史保留
        self.assertEqual(next(r for r in rows
                              if r["state"] == "passed")["mode"],
                         "attestation")

    def test_superseded_gate_proof_fail_closed_then_attest(self):  # Req: F356
        tid = "ag-sup1"
        self.dispatch_task(tid=tid,
                           review_policy={"mode": "opencode",
                                          "policy_version": 1})
        self.review = self.machine_review(rep(HEAD, BASE))
        self.wf = self.make_wf()
        self.host.fail = "deliver"  # 冻结在 delivery：门内证明已在案
        with self.assertRaises(RecoverableGateError):
            self.complete(tid=tid, wf=self.wf)
        run = self.run_rows(tid)[0]
        self.assertEqual(run["state"], "waiting")
        proof = next(r for r in self.reviews(tid) if r["state"] == "passed")
        # 外部新 head/base run supersede 门内证明（无坐标闸——原语义）
        ext = self.machine_review(rep(HEAD2, BASE))
        r2 = ext.run(tid, HEAD2, BASE, self.store.get_task_v4(tid)["version"],
                     "opencode", "op-ext")
        self.assertEqual(r2["state"], "passed")
        self.assertEqual(self.store.get_review_v4(proof["id"])["state"],
                         "superseded")
        # 再 complete：delivery 复核无 pinned 证明 → fail-closed 零外发
        n_deliver = len([c for c in self.host.calls if c[0] == "deliver"])
        with self.assertRaises(ApiError) as cm:
            self.complete(tid=tid, op="op-retry", wf=self.wf)
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.run_rows(tid)[0]["state"], "waiting")
        self.assertEqual(self.store.get_task_v4(tid)["state"], "done")
        self.assertEqual(len([c for c in self.host.calls
                              if c[0] == "deliver"]), n_deliver)  # 零新外发
        self.assertNotIn("notify", [c[0] for c in self.host.calls])
        # 真实 attest pinned head/base → 恢复 delivery；错误坐标不变绿
        cur = self.store.get_task_v4(tid)
        att = self.review.attest(ROOT, "root", tid, att_for(),
                                 cur["version"], "op-att2")
        self.assertEqual(att["state"], "passed")
        self.assertEqual(self.store.get_review_v4(r2["id"])["state"],
                         "superseded")  # 外部 run 被压栈——历史保留
        for r in self.reviews(tid):  # HEAD2 无任何 passed（不变绿错误坐标）
            if r["head_sha"] == HEAD2:
                self.assertNotEqual(r["state"], "passed")
        out = self.complete(tid=tid, op="op-retry2", wf=self.wf)
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(out["run"].id, run["id"])  # 同 run 恢复 delivery
        self.assertEqual(out["outcome"]["outcome"], "delivered")


class _RaiseReview:
    """确定性异常注入替身（version_conflict/not_found 原路径探针）。"""

    def __init__(self, code):
        self.code = code

    def run(self, *args, **kwargs):
        raise ApiError(code=self.code, message=f"raised {self.code}")


class TestCompletionConfigErrors(_Base):
    """确定性配置错→done/FAILED review_error 不 waiting（Req: F356 要求 4）。"""

    def _settle(self, tid, review, op):
        self.dispatch_task(tid=tid, review_policy=self._policy)
        self.wf = self.make_wf(review=review)
        out = self.complete(tid=tid, op=op, wf=self.wf)
        self.assertEqual(out["task"].state.value, "done")  # 不留 waiting
        self.assertEqual(out["run"].state.value, "failed")
        self.assertEqual(out["outcome"]["outcome"], "review_error")
        self.assertIsNone(out["outcome"]["review_id"])
        return out

    def test_command_missing_review_cmd_invalid_argument(self):  # Req: F356
        self._policy = {"mode": "command", "policy_version": 1}
        out = self._settle("ag-cc1",
                           self.machine_review(None, runner=FakeRunner(
                               {"rc": 0, "report": rep(HEAD, BASE),
                                "error": None})), "op-e1")
        self.assertEqual(out["outcome"]["error"], "command 须非空 str")

    def test_missing_env_builder_and_sessions_state_conflict(self):  # F356
        for tid, kwargs, frag in (
                ("ag-cc2", {}, "env_builder"),
                ("ag-cc3", {"env_builder": FakeEnvBuilder()}, "sessions")):
            self._policy = {"mode": "opencode", "policy_version": 1}
            out = self._settle(tid, self.make_review(**kwargs), f"op-{tid}")
            self.assertIn(frag, out["outcome"]["error"])

    def test_non_queued_version_conflict_and_not_found_reraise(self):  # F356
        for code in ("version_conflict", "not_found"):
            tid = f"ag-cc-{code[:3]}"
            self.dispatch_task(tid=tid,
                               review_policy={"mode": "opencode",
                                              "policy_version": 1})
            self.wf = self.make_wf(review=_RaiseReview(code))
            with self.assertRaises(ApiError) as cm:
                self.complete(tid=tid, op=f"op-{tid}", wf=self.wf)
            self.assertEqual(cm.exception.code, code)  # 原路径穿出
            run = self.run_rows(tid)[0]
            self.assertEqual(run["state"], "waiting")  # 未被结算吞掉
            self.assertEqual(self.store.get_task_v4(tid)["state"], "done")


if __name__ == "__main__":
    unittest.main()
