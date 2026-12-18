"""Req: F410 — env 身份稳定与终态回收测试。

复用优先（recovery _do_create_session 与重派 _do_build_env 共用 access
解析器——权威记录 env 在盘复用、不在盘才 build_env）；completion_host
读面回退 recovery create_session 记录（重建后解析新路径、deliver 快进
新分支）；closed／取消直迁／门尾 queued cancel 三挂点回收
（verify_failed/blocked 保留 env 钉）；回收失败落 reclaim_failed 永不
触碰任务状态；校验闸四查（命名约定外／parent 非主检出同级／符号链接／
等于主检出，四查全钉）；worker
home 暂存随行清扫＋发散注册行 fail-closed 不暂存 token。
"""
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from agorad.access import worker_home
from agorad.access.completion_gate import CompletionGate
from agorad.access.completion_host import ProductionCompletionHost
from agorad.access.effect_runner import EFFECT_PRINCIPAL
from agorad.access.env_reclaim import SYSTEM_PRINCIPAL, EnvReclaimer
from agorad.access.gitx import Gitx
from agorad.application import OperationService
from agorad.application.review import ReviewService
from agorad.application.task import TaskService
from agorad.compose_v4 import _OffGuard, _Spawns, _WorkerHomeIdentityFace
from agorad.gitstore import GitStore, OperationRecord
from agorad.model import WorkflowName
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.recovery import RecoveryEffectRunner
from agorad.workflows.registry import WorkflowRegistry

NOW = 1_700_000_000_000


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True)


def _init_repo(path):
    path.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=path)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit",
         "--allow-empty", "-q", "-m", "init", cwd=path)


class SpyGitx(Gitx):
    """真 Gitx＋build_env 调用记录（复用断言＝零新建）。"""

    def __init__(self):
        super().__init__()
        self.build_calls = []

    def build_env(self, project_dir, tid, branch=None):
        self.build_calls.append((project_dir, tid))
        return super().build_env(project_dir, tid, branch)


class FakeSessions:
    def __init__(self):
        self.envs = []

    def create(self, env, boot, model=None, harness=None):
        self.envs.append(env)
        return f"s-{len(self.envs)}"


class FakeIdentity:
    """dispatch/recovery identity 鸭子面最小替身。"""

    class _View:
        pointer_file = "/ptr"

    def create_worker_identity(self, task_id, session_id):
        return self._View()

    def current_session(self, principal_id):
        return None

    def bind_pointer(self, principal_id, session_id, pointer_file):
        return {"bound": True}

    def redispatch_worker_identity(self, task_id, new_session_id):
        return {"credential": self._View()}


class FakeHost:
    """gate 宿主替身：效果结果可配（保留钉走 failed 路由）。"""

    def __init__(self, verify="passed", integration="passed",
                 deliver="delivered"):
        self.verify_outcome = verify
        self.integration_outcome = integration
        self.deliver_outcome = deliver

    def verify_env(self, task_id, *, head, base, effect_id):
        return {"outcome": self.verify_outcome}

    def verify_integration(self, task_id, *, head, base, effect_id):
        return {"outcome": self.integration_outcome}

    def deliver(self, task_id, *, head, base, effect_id, integration_sha=None):
        return {"outcome": self.deliver_outcome}

    def notify(self, task_id, *, effect_id):
        return {"sent": True}


class _NonFfHost(FakeHost):
    """deliver 按 completion_host 真形回 non_ff（completion_host.py:284）。"""

    def deliver(self, task_id, *, head, base, effect_id, integration_sha=None):
        return {"outcome": "failed", "error": "non_ff"}


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, task_id, site):
        self.calls.append((task_id, site))


class _SessStub:
    def env_of(self, sid):
        return None


class _Base(unittest.TestCase):
    def setUp(self):
        self.fix = pathlib.Path(tempfile.mkdtemp(prefix="agora-f410-"))
        self.addCleanup(shutil.rmtree, self.fix, True)
        self.repo = self.fix / "repo"
        _init_repo(self.repo)
        (self.fix / "sibling-keep").mkdir()  # 同级无关目录（不动钉）
        self.store = GitStore(self.fix / "state")
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.gitx = SpyGitx()
        self.home = self.fix / "agorahome"
        self.home.mkdir()
        self.reclaimer = EnvReclaimer(self.gitx, self.store, self.ops,
                                      home=str(self.home))

    # ---- 种子 ----

    def put_task(self, tid="ag-t1", state="running", **extra):
        d = {"id": tid, "version": 0, "state": state, "title": "t",
             "goal": "g", "owner_principal_id": "pr-root",
             "assignee_principal_id": f"pr-worker-{tid}",
             "project_dir": str(self.repo), "created_at_ms": NOW,
             "updated_at_ms": NOW, "after": []}
        d.update(extra)
        with self.store.uow():
            self.store.put_task_v4(d)

    def put_run(self, run_id, name, tid, updated=NOW, state="succeeded",
                step="start", attempt=1):
        with self.store.uow():
            self.store.put_workflow_run(
                {"id": run_id, "name": name, "workflow_version": 1,
                 "version": 0, "state": state, "step": step,
                 "attempt": attempt, "task_id": tid, "created_at_ms": NOW,
                 "updated_at_ms": updated})

    def put_effect(self, action, oid, result, principal=EFFECT_PRINCIPAL):
        with self.store.uow():
            self.store.put_operation(OperationRecord(
                principal_id=principal, action=action, operation_id=oid,
                payload=json.dumps({"payload": {}, "expected_version": None},
                                   sort_keys=True, separators=(",", ":")),
                result={"params": {}, "result": result}, version=0,
                created_at_ms=NOW))

    def seed_dispatch(self, tid="ag-t1", run_id="run-d1", env=None,
                      updated=NOW):
        """succeeded dispatch run＋build_env effect 记录（env 权威）。"""
        if env is None:
            env = self.gitx.build_env(str(self.repo), tid)
            base = self.gitx.head(env)
        else:
            base = self.gitx.head(env)
        self.put_run(run_id, "dispatch", tid, updated)
        self.put_effect("dispatch_effect", f"{run_id}-start-1-1",
                        {"env": env, "base": base})
        return env, base

    def seed_recovery(self, tid, env, sid, run_id="run-r1", updated=NOW):
        self.put_run(run_id, "recovery", tid, updated)
        self.put_effect("recovery_effect", f"{run_id}-start-1-2",
                        {"env": env, "sid": sid})

    def envs_on_disk(self, tid):
        return [p for p in self.fix.iterdir()
                if p.is_dir() and f"__wt-{tid}__" in p.name]

    def op(self, action, oid):
        return self.store.get_operation(SYSTEM_PRINCIPAL, action, oid)

    def recovery_runner(self, tid, sessions=None):
        return RecoveryEffectRunner(self.gitx, sessions or FakeSessions(),
                                    FakeIdentity(), self.ops, self.store,
                                    run_id="rr", step="start", attempt=1,
                                    task_id=tid)

    def _create_params(self, tid):
        return {"task_id": tid, "project_dir": str(self.repo), "boot": "b",
                "model": None, "harness": "opencode"}


class TestReclaimClosed(_Base):
    def test_closed_reclaims_env_worktree_branch(self):  # Req: F410
        tid = "ag-c1"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        out = self.reclaimer(tid, "closed")
        self.assertEqual(out, env)
        self.assertFalse(pathlib.Path(env).exists())  # 目录消失
        listing = _git("worktree", "list", "--porcelain",
                       cwd=self.repo).stdout
        self.assertNotIn(env, listing)  # worktree 注册摘除
        self.assertEqual(
            _git("branch", "--list", pathlib.Path(env).name,
                 cwd=self.repo).stdout.strip(), "")  # 分支删净
        self.assertTrue((self.fix / "sibling-keep").is_dir())  # 无关目录不动
        rec = self.op("env_removed",
                      f"{tid}-env-reclaim-{pathlib.Path(env).name}")
        self.assertIsNotNone(rec)  # 确定性 oid 在案
        self.assertEqual(rec.principal_id, "system-agorad")
        self.assertEqual(json.loads(rec.payload)["payload"],
                         {"task_id": tid, "env": env, "site": "closed"})

    def test_reclaim_idempotent_second_noop(self):  # Req: F410
        tid = "ag-i1"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        self.assertEqual(self.reclaimer(tid, "closed"), env)
        self.assertIsNone(self.reclaimer(tid, "closed"))  # 重放零重执行
        self.assertEqual(self.envs_on_disk(tid), [])
        self.assertIsNone(self.op("reclaim_failed",
                                  f"{tid}-env-reclaim-"
                                  f"{pathlib.Path(env).name}"))

    def test_reclaim_removes_integration_checkout(self):  # Req: F430 A册
        # cancel 窗留盘的 <env>__gate 集成检出随终态回收摘除（目录＋
        # worktree 注册）；缺席幂等（回收不炸）。
        tid = "ag-gate"
        self.put_task(tid)
        env, base = self.seed_dispatch(tid)
        integ = f"{env}__gate"
        self.gitx.build_integration_at(str(self.repo), integ, base)
        self.assertTrue(pathlib.Path(integ).exists())
        self.assertEqual(self.reclaimer(tid, "gate_cancel"), env)
        self.assertFalse(pathlib.Path(integ).exists())  # 检出摘除
        listing = _git("worktree", "list", "--porcelain",
                       cwd=self.repo).stdout
        self.assertNotIn(integ, listing)  # 注册摘除
        # 残留检出（重建收敛失效形态）随行幂等：第二次回收零炸
        self.gitx.build_integration_at(str(self.repo), integ, base)
        self.assertIsNone(self.reclaimer(tid, "gate_cancel"))  # 重放零重执行
        self.gitx.remove_integration(integ, str(self.repo))


class TestReuse(_Base):
    def test_recovery_twice_single_env_same_path(self):  # Req: F410
        tid = "ag-r2"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        seeded = len(self.gitx.build_calls)  # 种子建 env 的调用不计复用断言
        sessions = FakeSessions()
        runner = self.recovery_runner(tid, sessions)
        p = self._create_params(tid)
        o1 = runner._do_create_session(p)
        o2 = runner._do_create_session(p)
        self.assertEqual((o1["env"], o2["env"]), (env, env))  # 路径不变
        self.assertEqual(sessions.envs, [env, env])  # 零重建
        self.assertEqual(len(self.gitx.build_calls), seeded)  # 零新建
        self.assertEqual(len(self.envs_on_disk(tid)), 1)  # 恰一个 env
        # 暂存键稳定（F409 暂存键依赖 env 路径稳定）
        worker_home.record_session(str(self.home), env, o1["sid"])
        worker_home.record_session(str(self.home), o2["env"], o2["sid"])
        self.assertEqual(worker_home.env_key(env),
                         worker_home.env_key(o2["env"]))
        self.assertTrue(
            worker_home.staged_dir(str(self.home), env).parent.is_dir())

    def test_rebuild_resolves_new_path_and_delivers_new_branch(self):
        tid = "ag-rb"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        shutil.rmtree(env)  # 预删记录里的 env
        sessions = FakeSessions()
        out = self.recovery_runner(tid, sessions)._do_create_session(
            self._create_params(tid))
        env2 = out["env"]
        self.assertNotEqual(env2, env)  # 重建换路径
        self.seed_recovery(tid, env2, out["sid"], updated=NOW + 1000)
        host = ProductionCompletionHost(self.gitx, None, None,
                                        store=self.store)
        resolved, err = host._resolve_env(tid)  # 读面回退 recovery 记录
        self.assertIsNone(err)
        self.assertEqual(resolved, env2)  # 解析到新路径
        _git("commit", "--allow-empty", "-q", "-m", "wip", cwd=env2)
        head2 = self.gitx.head(env2)
        out = host.deliver(tid, head=head2, base="a" * 40, effect_id="e",
                           integration_sha=head2)
        self.assertEqual(out, {"outcome": "delivered"})  # 快进新分支
        self.assertEqual(self.gitx.head(str(self.repo)), head2)
        self.assertFalse(pathlib.Path(env).exists())
        self.assertTrue(pathlib.Path(env2).exists())

    def test_ghost_recovery_run_does_not_erase_rebuild(self):  # Req: F410
        tid = "ag-gh"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)  # D1: env A
        shutil.rmtree(env)  # A 消失
        sessions = FakeSessions()
        out = self.recovery_runner(tid, sessions)._do_create_session(
            self._create_params(tid))
        env2 = out["env"]  # R1 重建 env B
        self.seed_recovery(tid, env2, out["sid"], run_id="run-r1",
                           updated=NOW + 1000)
        self.put_run("run-r2", "recovery", tid, updated=NOW + 2000)
        self.put_effect("recovery_effect", "run-r2-start-1-2",
                        {"skipped": "ghost_notice"})  # R2 ghost：零重建
        host = ProductionCompletionHost(self.gitx, None, None,
                                        store=self.store)
        resolved, err = host._resolve_env(tid)
        self.assertIsNone(err)
        self.assertEqual(resolved, env2)  # ghost 不抹重建记忆（仍解析 B）

    def test_redispatch_reuses_on_disk_env(self):  # Req: F410
        tid = "ag-rd"
        self.put_task(tid, state="blocked")
        env, _ = self.seed_dispatch(tid)
        seeded = len(self.gitx.build_calls)
        registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        wf = DispatchWorkflow(registry, TaskService(self.store, self.ops),
                              self.ops, gitx=self.gitx,
                              sessions=FakeSessions(),
                              identity=FakeIdentity(), clock=lambda: NOW)
        ver = self.store.get_task_v4(tid)["version"]
        out = wf.start(tid, "pr-root", "root", expected_version=ver,
                       operation_id="op-d2")
        self.assertEqual(len(self.gitx.build_calls), seeded)  # 在盘复用零新建
        rec = self.store.get_operation(
            EFFECT_PRINCIPAL, "dispatch_effect",
            f'{out["run"].id}-start-1-1')
        self.assertEqual(rec.result["result"]["env"], env)  # 落进新 run 记录


class TestRetain(_Base):
    def drive_wf(self, host):
        gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                              host=host)
        registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        wf = CompletionWorkflow(registry, self.ops,
                                ReviewService(self.store, self.ops), gate,
                                reclaimer=Recorder(), clock=lambda: NOW)
        return wf, registry

    def test_verify_failed_and_blocked_keep_env(self):  # Req: F410
        tid = "ag-vf"
        self.put_task(tid, state="done",
                      completion_result={"kind": "commit", "sha": "a" * 40})
        env, base = self.seed_dispatch(tid)
        wf, registry = self.drive_wf(FakeHost(verify="failed"))
        out = wf.drive(tid, registry.new_run(
            WorkflowName.COMPLETION, tid).id)
        self.assertEqual(out["outcome"]["outcome"], "env_verify_failed")
        row = self.store.get_task_v4(tid)
        self.assertEqual(row["state"], "verify_failed")
        self.assertTrue(pathlib.Path(env).exists())  # env 保留
        tid2 = "ag-bl"
        self.put_task(tid2, state="done",
                      completion_result={"kind": "commit", "sha": base})
        env2, _ = self.seed_dispatch(tid2, run_id="run-d2")
        wf2, registry2 = self.drive_wf(FakeHost(deliver="failed"))
        out2 = wf2.drive(tid2, registry2.new_run(
            WorkflowName.COMPLETION, tid2).id)
        self.assertEqual(out2["outcome"]["outcome"], "delivery_failed")
        self.assertEqual(self.store.get_task_v4(tid2)["state"], "blocked")
        self.assertTrue(pathlib.Path(env2).exists())  # env 保留

    def test_non_ff_and_failed_delivery_keep_env(self):  # Req: F410——终审钉
        # 结构性保证钉：回收只在 CLOSED/取消挂点——non_ff（真 merge 判定
        # ＋workflow 收口两端）与 delivery failed 保留 env、回收器零调用。
        tid = "ag-nf"
        env, base = self.seed_dispatch(tid)
        _git("commit", "--allow-empty", "-q", "-m", "main-advance",
             cwd=self.repo)  # 主干超前
        _git("commit", "--allow-empty", "-q", "-m", "env-diverge", cwd=env)
        head = self.gitx.head(env)
        self.put_task(tid, state="done",
                      completion_result={"kind": "commit", "sha": head})
        host = ProductionCompletionHost(self.gitx, None, None,
                                        store=self.store)
        self.assertEqual(
            host.deliver(tid, head=self.gitx.head(env), base=base,
                         effect_id="e", integration_sha=head),
            {"outcome": "head_changed",
             "error": "non_ff"})  # F430 有意翻转：non-ff＝主支前移→head_changed
        wf, registry = self.drive_wf(_NonFfHost())
        out = wf.drive(tid, registry.new_run(
            WorkflowName.COMPLETION, tid).id)
        self.assertEqual(out["outcome"]["outcome"], "delivery_failed")
        self.assertEqual(out["outcome"].get("error"), "non_ff")
        self.assertEqual(self.store.get_task_v4(tid)["state"], "blocked")
        self.assertTrue(pathlib.Path(env).exists())  # env 保留
        self.assertEqual(wf._reclaimer.calls, [])  # 回收器零调用
        tid2 = "ag-nf2"
        env2, base2 = self.seed_dispatch(tid2, run_id="run-d2")
        self.put_task(tid2, state="done",
                      completion_result={"kind": "commit", "sha": base2})
        wf2, registry2 = self.drive_wf(FakeHost(deliver="failed"))
        out2 = wf2.drive(tid2, registry2.new_run(
            WorkflowName.COMPLETION, tid2).id)
        self.assertEqual(out2["outcome"]["outcome"], "delivery_failed")
        self.assertTrue(pathlib.Path(env2).exists())  # env 保留
        self.assertEqual(wf2._reclaimer.calls, [])  # 回收器零调用


class TestCancel(_Base):
    def test_cancel_direct_reclaims_env(self):  # Req: F410
        tid = "ag-cc"
        self.put_task(tid)
        self.seed_dispatch(tid)
        tasks = TaskService(self.store, self.ops, reclaimer=self.reclaimer)
        ver = self.store.get_task_v4(tid)["version"]
        task = tasks.cancel("pr-root", "root", tid, expected_version=ver,
                            operation_id="op-c")
        self.assertEqual(task.state.value, "cancelled")
        self.assertEqual(self.envs_on_disk(tid), [])  # env 消失

    def test_gate_queued_cancel_reclaims_after_settle(self):  # Req: F410
        tid = "ag-qc"
        self.put_task(tid, state="done")
        self.seed_dispatch(tid)
        tasks = TaskService(self.store, self.ops,
                            gate_state=lambda tid: True,
                            reclaimer=self.reclaimer)
        ver = self.store.get_task_v4(tid)["version"]
        task = tasks.cancel("pr-root", "root", tid, expected_version=ver,
                            operation_id="op-q")
        self.assertEqual(task.cancel_state, "queued")
        self.assertEqual(len(self.envs_on_disk(tid)), 1)  # 结算前不消失
        gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                              host=FakeHost())
        registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        wf = CompletionWorkflow(registry, self.ops,
                                ReviewService(self.store, self.ops), gate,
                                reclaimer=self.reclaimer, clock=lambda: NOW)
        out = wf._settle_cancel(registry.new_run(WorkflowName.COMPLETION,
                                                 tid), tid)
        self.assertEqual(out["task"].state.value, "cancelled")
        self.assertEqual(self.envs_on_disk(tid), [])  # 门尾结算后消失

    def test_external_deliver_confirm_reclaims_env(self):  # Req: F410
        tid = "ag-ex"
        self.put_task(tid, state="done",
                      delivery={"deliverable": "external_branch",
                                "status": "awaiting_external",
                                "commit": "b" * 40})
        self.seed_dispatch(tid)
        tasks = TaskService(self.store, self.ops, reclaimer=self.reclaimer)
        ver = self.store.get_task_v4(tid)["version"]
        task = tasks.deliver("pr-root", "root", tid, ver, "delivered",
                             commit="b" * 40, operation_id="op-ex")
        self.assertEqual(task.state.value, "closed")
        self.assertEqual(self.envs_on_disk(tid), [])  # 外部确认终局回收


class TestFailureSemantics(_Base):
    def test_remove_env_failure_reclaim_failed_task_untouched(self):
        tid = "ag-f1"
        self.put_task(tid, state="closed")
        env, _ = self.seed_dispatch(tid)

        class Boom(Gitx):
            def remove_env(self, env_dir):
                raise RuntimeError("boom")

        r = EnvReclaimer(Boom(), self.store, self.ops, home=str(self.home))
        self.assertIsNone(r(tid, "closed"))
        self.assertTrue(pathlib.Path(env).exists())  # 目录未动
        self.assertEqual(self.store.get_task_v4(tid)["state"], "closed")
        rec = self.op("reclaim_failed",
                      f"{tid}-env-reclaim-{pathlib.Path(env).name}")
        self.assertIsNotNone(rec)  # reclaim_failed 在案
        self.assertIn("boom", (rec.result or {}).get("error", ""))

    def test_gate_rejects_out_of_convention(self):  # Req: F410 校验闸
        # 越规 env 须真实在盘且是登记在册的 worktree——否则禁掉命名拒绝后
        # remove_env 会以「主仓定位失败」兜底落 reclaim_failed，钉子空转
        # （F410 终审破坏试验）。
        tid = "ag-g1"
        self.put_task(tid)
        rogue = self.fix / "rogue-not-wt"  # leaf 不含 __wt-<tid>
        _git("worktree", "add", "-b", rogue.name, str(rogue), "HEAD",
             cwd=self.repo)
        self.put_run("run-x", "dispatch", tid)
        self.put_effect("dispatch_effect", "run-x-start-1-1",
                        {"env": str(rogue), "base": "0" * 40})
        self.assertIsNone(self.reclaimer(tid, "closed"))
        self.assertTrue(rogue.is_dir())  # 拒删
        self.assertIsNotNone(self.op("reclaim_failed",
                                     f"{tid}-env-reclaim-{rogue.name}"))
        self.assertIsNone(self.op("env_removed",
                                  f"{tid}-env-reclaim-{rogue.name}"))

    def test_gate_rejects_foreign_parent(self):  # Req: F410 校验闸 parent 拒
        # leaf 合规、在盘、但 parent 非主检出同级——在他仓下登记真 worktree：
        # 禁掉 parent 拒绝时 remove_env 经 .git 指针定位到他仓、真删成功，
        # 断言即红（删掉的就是 gate 要保的「非本任务同级目录」）。
        tid = "ag-g4"
        self.put_task(tid)
        other = self.fix / "nested" / "other"
        _init_repo(other)  # 自带 mkdir——他仓主检出
        rogue = other.parent / f"other__wt-{tid}__x"
        _git("worktree", "add", "-b", rogue.name, str(rogue), "HEAD",
             cwd=other)
        self.seed_dispatch(tid, env=str(rogue))
        self.assertIsNone(self.reclaimer(tid, "closed"))
        self.assertTrue(rogue.is_dir())  # 拒删
        rec = self.op("reclaim_failed", f"{tid}-env-reclaim-{rogue.name}")
        self.assertIsNotNone(rec)
        self.assertIn("非主检出同级", (rec.result or {}).get("error", ""))

    def test_gate_rejects_symlink(self):  # Req: F410 校验闸
        tid = "ag-g2"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        link = self.fix / f"{self.repo.name}__wt-{tid}__l"
        os.symlink(env, link)
        self.seed_dispatch(tid, run_id="run-l", env=str(link))
        self.assertIsNone(self.reclaimer(tid, "closed"))
        self.assertTrue(pathlib.Path(env).exists())  # 目标未动
        self.assertTrue(link.is_symlink())

    def test_gate_rejects_main_checkout(self):  # Req: F410 校验闸
        tid = "ag-g3"
        main = self.fix / f"repo__wt-{tid}__main"
        _init_repo(main)
        self.put_task(tid, project_dir=str(main))
        self.seed_dispatch(tid, env=str(main))
        self.assertIsNone(self.reclaimer(tid, "closed"))
        self.assertTrue(main.is_dir())  # 主检出未动
        self.assertIsNotNone(self.op("reclaim_failed",
                                     f"{tid}-env-reclaim-{main.name}"))


class TestWorkerHome(_Base):
    def test_reclaim_sweeps_staged_home_and_registry(self):  # Req: F410
        tid = "ag-w1"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        worker_home.record_session(str(self.home), env, "s-9")
        staged = worker_home.staged_dir(str(self.home), env)
        (staged / "bootstrap").mkdir(parents=True)
        self.assertEqual(self.reclaimer(tid, "closed"), env)
        self.assertFalse(staged.exists())  # 暂存子树随行清扫
        self.assertIsNone(worker_home.session_env(str(self.home), "s-9"))

    def test_divergent_registry_row_fail_closed(self):  # Req: F410/F409
        tid = "ag-x"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        pid, sid = f"pr-worker-{tid}", "s-div"
        src = self.home / "bootstrap" / pid / sid / "s1"
        src.mkdir(parents=True)
        (src / "credential.token").write_text("tok")
        other = self.fix / f"other__wt-{tid}__0000"
        other.mkdir()
        face = _WorkerHomeIdentityFace(FakeIdentity(), str(self.home),
                                       _SessStub(), self.store)
        worker_home.record_session(str(self.home), other, sid)  # 发散行
        face.bind_pointer(pid, sid, "/ptr")
        self.assertFalse((worker_home.staged_dir(str(self.home), other)
                          / "bootstrap").exists())  # fail-closed 不暂存
        worker_home.staged_dir(str(self.home), env).mkdir(parents=True)
        worker_home.record_session(str(self.home), env, sid)  # 一致行
        face.bind_pointer(pid, sid, "/ptr")
        tok = (worker_home.staged_dir(str(self.home), env) / "bootstrap"
               / pid / sid / "s1" / "credential.token")
        self.assertEqual(tok.read_text(), "tok")  # 一致面照常暂存


class _TrackedSpyGitx(SpyGitx):
    """真 Gitx＋spawn_tracker 接线（钉 B：走真 _git 的 pgid 登记/摘除路径）。"""

    def __init__(self, tracker):
        Gitx.__init__(self, spawn_tracker=tracker)


class TestSlowBranchExpiry(_Base):
    """钉 B（Req: F418）：回收的 branch -d 越 _OffGuard 预算——到期收杀真
    git 子进程组，落 reclaim_failed；重试收敛 env_removed＝账面等于磁盘。
    收杀若落在分支删除之后，重试会再落一次 reclaim_failed（remove_env
    容忍已删目录/残留注册、不容忍已删分支）——窄窗注记见 compose_v4
    _Spawns，本钉按住收杀绿侧（升级 -D 壳拖住不删，收尾清理）。"""

    def test_expiry_kill_then_retry_converges(self):  # Req: F418
        tid = "ag-s1"
        self.put_task(tid)
        env, _ = self.seed_dispatch(tid)
        branch = pathlib.Path(env).name
        oid = f"{tid}-env-reclaim-{branch}"
        spawns = _Spawns()
        reclaimer = EnvReclaimer(_OffGuard(_TrackedSpyGitx(spawns), spawns),
                                 self.store, self.ops, home=str(self.home))
        # 余量：sleep 0.5 ≫ 预算 0.2——收杀必落在分支删除生效之前（绿侧）
        state = {"phase": 0}
        held = []
        real_popen = subprocess.Popen

        def slow_popen(cmd, *a, **kw):
            wrap = None
            if cmd[1:3] == ["branch", "-d"] and state["phase"] == 0:
                state["phase"] = 1  # 钉腿：预算到期收杀此组（真壳，git 未及跑）
                wrap = "0.5"
            elif cmd[1:3] == ["branch", "-D"] and state["phase"] == 1:
                state["phase"] = 2  # 到期后 helper 续跑升级 -D——按住不删
                wrap = "30"
            if wrap:  # POSIX 安全内联（dash 无 ${@:2}）——真 git 延迟落地
                inner = " ".join(shlex.quote(a) for a in cmd[1:])
                cmd = ["/bin/sh", "-c", f"sleep {wrap}; exec git {inner}"]
            proc = real_popen(cmd, *a, **kw)
            if wrap:
                held.append(proc)
            return proc

        self.addCleanup(self._reap_held, held)
        with mock.patch.object(_OffGuard, "_JOIN_TIMEOUT", 0.2), \
                mock.patch.object(subprocess, "Popen", slow_popen):
            self.assertIsNone(reclaimer(tid, "closed"))  # 第一次：落账不开回收
            self.assertIsNotNone(self.op("reclaim_failed", oid))
            time.sleep(0.7)  # 越过无收杀时逃逸 -d 的删除点（0.5s）——锚成判别器
            self.assertEqual(  # 绿侧锚：收杀早于删除——分支仍在盘
                _git("branch", "--list", branch, cwd=self.repo).stdout.strip(),
                branch)
            self.assertEqual(reclaimer(tid, "closed"), env)  # 第二次：重试收敛
        self.assertIsNotNone(self.op("env_removed", oid))  # 账面在案
        self.assertFalse(pathlib.Path(env).exists())  # 目录不在盘
        self.assertEqual(  # 分支不在盘——账面等于磁盘
            _git("branch", "--list", branch, cwd=self.repo).stdout.strip(), "")

    @staticmethod
    def _reap_held(held):
        for p in held:
            if p.poll() is None:
                p.kill()  # 杀壳即断 exec 链——真 git 永不落地，sleep 孤儿自灭
            p.wait()


if __name__ == "__main__":
    unittest.main()
