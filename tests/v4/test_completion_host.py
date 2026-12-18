"""Req: F380 — ProductionCompletionHost 生产完成宿主测试。

四效果结果矩阵（verify rc!=0/超时→failed＋artifact、spawn OSError/env
缺/cmd 缺→infra_error 带 error、notify 注入瞬断→RecoverableGateError、
OOB head=None 跳 git→delivered）；managed merge_ff 幂等（FakeGitx 映射
＋真 git already-up-to-date 复推）；artifact extra 携 effect_id；
gate_resources 每效果独立取放；真 CompletionGate＋真 subprocess verify
在 OperationService UoW 内跑通（UoW 守卫实证 _off_guard 必要——主线程
direct subprocess 即 UnitOfWorkViolation，helper 线程放行）；ambient
notifier 落当前事务零嵌套 UoW、确定性消息 id 重放零重复。
"""

import json
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest

from agorad.access import completion_host
from agorad.access.completion_gate import CompletionGate, RecoverableGateError
from agorad.access.completion_host import AmbientNotifier, ProductionCompletionHost
from agorad.access.effect_runner import EFFECT_ACTION, EFFECT_PRINCIPAL
from agorad.access.gate_resources import GateResources
from agorad.access.gitx import Gitx
from agorad.application import OperationService
from agorad.application.review import ReviewService
from agorad.gateverify import DiskArtifactSink
from agorad.gitstore import GitStore, OperationRecord, UnitOfWorkViolation
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.registry import WorkflowRegistry

NOW = 1_700_000_000_000
ROOT = "pr-root-bootstrap"
WORKER = "pr-worker-1"
OOB = {"kind": "out_of_band", "reference": "ticket-42"}


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True)


def _init_repo(path):
    _git("init", "-q", "-b", "main", cwd=path)
    _git("-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "--allow-empty", "-q", "-m", "init", cwd=path)


class FakeMergeGitx:
    """deliver 效果映射探针：ff_sha 全调用记录，canned 返回/异常。"""

    def __init__(self, outcome="ok", error=None):
        self.calls = []
        self.outcome = outcome
        self.error = error

    def ff_sha(self, target, sha, branch=None):
        self.calls.append((target, sha, branch))
        if self.error is not None:
            raise self.error
        return self.outcome


class SinkProbe:
    """真 DiskArtifactSink 外包记录（鸭子面消费＋meta 断言两得）。"""

    def __init__(self, root):
        self.sink = DiskArtifactSink(root)
        self.metas = []

    def record(self, *args, **kwargs):
        meta = self.sink.record(*args, **kwargs)
        self.metas.append(meta)
        return meta


class ResourcesProbe:
    """真 GateResources 外包取放记录（repo 锁真 flock）。"""

    def __init__(self, home):
        self.res = GateResources(home, 1)
        self.calls = []

    @property
    def max_concurrent(self):
        return self.res.max_concurrent

    def acquire(self, repo_dir):
        self.calls.append(("acquire", repo_dir))
        handle = self.res.acquire(repo_dir)
        probe = self

        class _Handle:
            def release(self2):
                probe.calls.append(("release", repo_dir))
                return handle.release()

        return _Handle()


class FlakyInjectSessions:
    """inject 一次性失败桩（notify 瞬断矩阵）。"""

    def __init__(self):
        self.injected = []
        self.fail_next = False

    def inject(self, sid, text):
        if self.fail_next:
            self.fail_next = False
            raise OSError("oc 瞬断")
        self.injected.append((sid, text))


class _Base(unittest.TestCase):
    def setUp(self):
        self.fix = pathlib.Path(tempfile.mkdtemp(prefix="agora-chost-"))
        self.addCleanup(shutil.rmtree, self.fix, True)
        self.home = self.fix / "home"
        self.repo = self.fix / "repo"
        self.repo.mkdir()
        _init_repo(self.repo)
        self.gitx = Gitx()
        self.store = GitStore(str(self.home / "state"), clock=lambda: NOW)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.sink = SinkProbe(self.home / "state" / "gate-artifacts")
        self.sessions = FlakyInjectSessions()
        self.host = ProductionCompletionHost(
            self.gitx, self.sink, AmbientNotifier(clock=lambda: NOW),
            store=self.store, verify_timeout=5, sessions=self.sessions,
            clock=lambda: NOW)
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                                   host=self.host, clock=lambda: NOW)
        self.wf = CompletionWorkflow(self.registry, self.ops,
                                     ReviewService(self.store, self.ops,
                                                   clock=lambda: NOW),
                                     self.gate, clock=lambda: NOW)

    # ---- 夹具 ----

    def seed_task(self, tid="ag-h1", delivery=None, verify_cmd="true",
                  state="running", target_branch=None):
        d = {"id": tid, "version": 0, "state": state, "title": "t",
             "goal": "g", "owner_principal_id": ROOT,
             "assignee_principal_id": WORKER,
             "project_dir": str(self.repo),
             "review_policy": {"mode": "verify_only", "policy_version": 1},
             "verify": {"cmd": verify_cmd} if verify_cmd else {},
             "delivery": delivery or {"deliverable": "managed"},
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        if target_branch:
            d["target_branch"] = target_branch
        with self.store.uow():
            self.store.put_principal(ROOT, "root")
            self.store.put_principal(WORKER, "worker")
            self.store.put_task_v4(d)

    def seed_dispatch(self, tid, run_id="run-1", env=None, base=None):
        """裸 store.uow() 写 succeeded dispatch run＋build_env effect
        记录（env/base 指真 worktree，解析位 <run_id>-start-1-1）。"""
        if env is None:
            env = self.gitx.build_env(str(self.repo), tid)
            base = self.gitx.head(env)
        with self.store.uow():
            self.store.put_workflow_run(
                {"id": run_id, "name": "dispatch", "workflow_version": 1,
                 "version": 0, "state": "succeeded", "step": "start",
                 "attempt": 2, "task_id": tid, "created_at_ms": NOW,
                 "updated_at_ms": NOW})
            self.store.put_operation(
                OperationRecord(
                    principal_id=EFFECT_PRINCIPAL, action=EFFECT_ACTION,
                    operation_id=f"{run_id}-start-1-1",
                    payload=json.dumps(
                        {"payload": {"action": "build_env"},
                         "expected_version": None},
                        sort_keys=True, separators=(",", ":")),
                    result={"params": {"project_dir": str(self.repo)},
                            "result": {"env": env, "base": base}},
                    version=0, created_at_ms=NOW))
        return env, base

    def messages(self):
        return self.store.messages_v4_all()


class TestVerifyMatrix(_Base):
    def test_pass_records_artifact_with_effect_id(self):  # Req: F380
        self.seed_task(verify_cmd="echo verify-ok")
        env, _ = self.seed_dispatch("ag-h1")
        out = self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                                   effect_id="run-1-start-1-0")
        self.assertEqual(out, {"outcome": "passed"})
        self.assertEqual(len(self.sink.metas), 1)
        meta = self.sink.metas[0]
        self.assertEqual((meta["phase"], meta["rc"], meta["extra"]
                          ["effect_id"]), ("verify_env", 0,
                                           "run-1-start-1-0"))
        self.assertEqual(meta["cwd"], env)  # verify 真跑在 env worktree

    def test_rc_nonzero_failed_and_recorded(self):  # Req: F380
        self.seed_task(verify_cmd="false")
        self.seed_dispatch("ag-h1")
        out = self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                                   effect_id="run-1-start-1-0")
        self.assertEqual(out, {"outcome": "failed"})
        self.assertEqual(self.sink.metas[0]["rc"], 1)

    def test_timeout_failed_and_recorded(self):  # Req: F380
        self.host.verify_timeout = 0.3
        self.seed_task(verify_cmd="sleep 5")
        self.seed_dispatch("ag-h1")
        t0 = time.monotonic()
        out = self.host.verify_integration("ag-h1", head="a" * 40,
                                           base="b" * 40,
                                           effect_id="run-1-integration-3-0")
        self.assertLess(time.monotonic() - t0, 3)  # killpg 及时收杀
        self.assertEqual(out["outcome"], "failed")  # 超时＝质量败
        self.assertEqual(self.sink.metas[0]["rc"], 124)  # overrun 惯例位
        self.assertEqual(self.sink.metas[0]["phase"], "verify_integration")

    def test_spawn_oserror_infra_error(self):  # Req: F380
        self.seed_task(verify_cmd="true")
        env, _ = self.seed_dispatch("ag-h1")
        self.gitx.remove_env(env)  # env 缺席：spawn cwd 病
        out = self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                                   effect_id="run-1-start-1-0")
        self.assertEqual(out["outcome"], "infra_error")
        self.assertTrue(out["error"])
        self.assertEqual(self.sink.metas[0]["rc"], None)

    def test_missing_dispatch_record_infra_error(self):  # Req: F380
        self.seed_task()
        out = self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                                   effect_id="run-1-start-1-0")
        self.assertEqual(out["outcome"], "infra_error")
        self.assertIn("dispatch", out["error"])

    def test_missing_build_env_record_infra_error(self):  # Req: F380
        self.seed_task()
        with self.store.uow():
            self.store.put_workflow_run(
                {"id": "run-x", "name": "dispatch", "workflow_version": 1,
                 "version": 0, "state": "succeeded", "step": "start",
                 "attempt": 2, "task_id": "ag-h1", "created_at_ms": NOW,
                 "updated_at_ms": NOW})  # effect 记录缺失
        out = self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                                   effect_id="run-x-start-1-0")
        self.assertEqual(out["outcome"], "infra_error")
        self.assertIn("build_env", out["error"])

    def test_missing_cmd_infra_error(self):  # Req: F380
        self.seed_task(verify_cmd=None)
        self.seed_dispatch("ag-h1")
        out = self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                                   effect_id="run-1-start-1-0")
        self.assertEqual(out["outcome"], "infra_error")
        self.assertIn("cmd", out["error"])

    def test_task_missing_infra_error(self):  # Req: F380
        out = self.host.verify_env("ag-none", head="a" * 40, base="b" * 40,
                                   effect_id="run-1-start-1-0")
        self.assertEqual(out["outcome"], "infra_error")


class TestDeliverMatrix(_Base):
    def test_oob_skips_git_returns_delivered(self):  # Req: F380
        merge = FakeMergeGitx()
        self.host.gitx = merge
        self.seed_task(delivery={"deliverable": "out_of_band"})
        self.seed_dispatch("ag-h1")
        out = self.host.deliver("ag-h1", head=None, base=None,
                                effect_id="run-1-delivery-4-0")
        self.assertEqual(out, {"outcome": "delivered"})
        self.assertEqual(merge.calls, [])  # OOB 零 git 面

    def test_managed_ff_ok_delivered(self):  # Req: F380/F430
        merge = FakeMergeGitx(outcome="ok")
        self.host.gitx = merge
        self.seed_task(delivery={"deliverable": "managed"},
                       target_branch="main")
        self.seed_dispatch("ag-h1")
        out = self.host.deliver("ag-h1", head="a" * 40, base="b" * 40,
                                effect_id="run-1-delivery-4-0",
                                integration_sha="f" * 40)
        self.assertEqual(out, {"outcome": "delivered"})
        # 交付源＝账面重放 tip（worker 不可写），ff 到目标支
        self.assertEqual(merge.calls, [(str(self.repo), "f" * 40, "main")])

    def test_managed_missing_integration_record_fail_closed(self):  # 终闸C1
        # 交付源只能来自验证记录——缺失/非法 fail-closed，绝不回退 env
        # 直并（盘面 worker 同 uid 可写：检出可挪可删、env 分支可改写）
        self.host.gitx = FakeMergeGitx(outcome="ok")
        self.seed_task(delivery={"deliverable": "managed"})
        self.seed_dispatch("ag-h1")
        for sha in (None, "short", "g" * 40):
            out = self.host.deliver("ag-h1", head="a" * 40, base="b" * 40,
                                    effect_id="run-1-delivery-4-0",
                                    integration_sha=sha)
            self.assertEqual(out, {"outcome": "failed",
                                   "error": "integration_missing"})
        self.assertEqual(self.host.gitx.calls, [])  # 零 git 面

    def test_managed_ff_non_ff_head_changed(self):  # Req: F430 有意翻转
        # F380 原钉 non-ff→failed；F430 起 non-ff＝主支前移，改回可判别
        # head_changed（workflow 映射 reopened 退 worker，零 blocked 判死）
        self.host.gitx = FakeMergeGitx(outcome="non-ff")
        self.seed_task()
        self.seed_dispatch("ag-h1")
        out = self.host.deliver("ag-h1", head="a" * 40, base="b" * 40,
                                effect_id="run-1-delivery-4-0",
                                integration_sha="f" * 40)
        self.assertEqual(out, {"outcome": "head_changed", "error": "non_ff"})

    def test_managed_git_sickness_infra_error(self):  # Req: F380
        self.host.gitx = FakeMergeGitx(error=RuntimeError("git boom"))
        self.seed_task()
        self.seed_dispatch("ag-h1")
        out = self.host.deliver("ag-h1", head="a" * 40, base="b" * 40,
                                effect_id="run-1-delivery-4-0",
                                integration_sha="f" * 40)
        self.assertEqual(out["outcome"], "infra_error")
        self.assertIn("git boom", out["error"])

    def test_managed_delivered_replay_idempotent_real_git(self):  # Req: F380
        # 真 git：ff_sha 推进后重放＝already-up-to-date 幂等零状态漂移
        self.seed_task(delivery={"deliverable": "managed"},
                       target_branch="main")
        self.seed_dispatch("ag-h1")
        _git("-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "--allow-empty", "-q", "-m", "feat", cwd=self.repo)
        r = _git("rev-parse", "refs/heads/main", cwd=self.repo) \
            .stdout.strip()  # 账面重放 tip（此处以 main 自身提交代形）
        out1 = self.host.deliver("ag-h1", head="a" * 40, base="b" * 40,
                                 effect_id="run-1-delivery-4-0",
                                 integration_sha=r)
        self.assertEqual(out1, {"outcome": "delivered"})
        self.assertEqual(_git("rev-parse", "refs/heads/main",
                              cwd=self.repo).stdout.strip(), r)
        out2 = self.host.deliver("ag-h1", head="a" * 40, base="b" * 40,
                                 effect_id="run-1-delivery-4-1",
                                 integration_sha=r)
        self.assertEqual(out2, {"outcome": "delivered"})  # 幂等复推
        self.assertEqual(_git("rev-parse", "refs/heads/main",
                              cwd=self.repo).stdout.strip(), r)


class TestIntegrationDelivery(_Base):
    """F430 集成一步真 git 面：主支前移（重放干净/冲突/验证后再动）。

    (a) 干净→交付成功，main 含重放提交、env 分支不动、历史线性、集成验证
    cwd＝集成检出、检出回收；(b) 冲突→reopened＋零合并＋清单经 post+inject
    到 worker；(c) 验证与交付之间主支又动→reopened 不判死。
    """

    def _seed_worker_commit(self, tid, name="feature.txt", body="feat\n"):
        env, _ = self.seed_dispatch(tid)
        p = pathlib.Path(env) / name
        p.write_text(body)
        _git("add", name, cwd=env)
        _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
             "-m", f"feat {name}", cwd=env)
        return env, self.gitx.head(env)

    def _advance_main(self, name="other.txt", body="main\n"):
        (self.repo / name).write_text(body)
        _git("add", name, cwd=self.repo)
        _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
             "-m", f"main {name}", cwd=self.repo)
        return _git("rev-parse", "refs/heads/main", cwd=self.repo) \
            .stdout.strip()

    def test_replay_clean_delivers_replayed_tip(self):  # Req: F430 (a)
        self.seed_task(tid="ag-it", verify_cmd="cat feature.txt",
                       target_branch="main")
        env, sha = self._seed_worker_commit("ag-it")
        t1 = self._advance_main()
        out = self.wf.complete(ROOT, "root", "ag-it", 1,
                               {"kind": "commit", "sha": sha}, "op-it")
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(out["run"].state.value, "succeeded")
        main = _git("rev-parse", "refs/heads/main",
                    cwd=self.repo).stdout.strip()
        self.assertNotEqual(main, t1)  # 快进到重放 tip
        self.assertNotEqual(main, sha)
        self.assertIn("feat", (self.repo / "feature.txt").read_text())
        self.assertIn("main", (self.repo / "other.txt").read_text())
        self.assertEqual(
            _git("rev-list", "--merges", "main", cwd=self.repo).stdout,
            "")  # 历史线性（零 merge commit）
        self.assertEqual(  # env 分支不被改写
            _git("rev-parse", f"refs/heads/{pathlib.Path(env).name}",
                 cwd=self.repo).stdout.strip(), sha)
        integ = pathlib.Path(f"{env}__gate")
        self.assertFalse(integ.exists())  # 交付后回收集成检出
        phases = [(m["phase"], m["cwd"]) for m in self.sink.metas]
        self.assertIn(("verify_integration", str(integ)), phases)  # 新锚：cwd=集成检出
        self.assertIn(("verify_env", env), phases)  # verify_env 相位 cwd 不变

    def test_replay_conflict_reopens_and_notifies_files(self):  # Req: F430 (b)
        self.seed_task(tid="ag-ic", verify_cmd="true", target_branch="main")
        env, sha = self._seed_worker_commit("ag-ic", "shared.txt", "worker\n")
        t1 = self._advance_main("shared.txt", "main\n")
        with self.store.uow():  # 预置 worker 活绑定（inject 路由）
            self.store.put_session_binding(WORKER, "ses-1", 1, True)
        out = self.wf.complete(ROOT, "root", "ag-ic", 1,
                               {"kind": "commit", "sha": sha}, "op-ic")
        self.assertEqual(out["task"].state.value, "reopened")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "head_changed")
        self.assertEqual(out["outcome"]["conflict_files"], ["shared.txt"])
        self.assertEqual(  # 零合并：main 仍在自己的 tip
            _git("rev-parse", "refs/heads/main", cwd=self.repo)
            .stdout.strip(), t1)
        self.assertEqual(  # env 分支不动
            _git("rev-parse", f"refs/heads/{pathlib.Path(env).name}",
                 cwd=self.repo).stdout.strip(), sha)
        rows = self.messages()
        self.assertEqual(len(rows), 1)  # post 落账恰一
        self.assertIn("冲突文件: shared.txt", rows[0]["body"])
        self.assertEqual(self.sessions.injected, [("ses-1", rows[0]["body"])])
        self.assertFalse(pathlib.Path(f"{env}__gate").exists())  # 冲突回收

    def test_main_moved_between_verify_and_deliver_reopens(self):  # (c)
        self.seed_task(tid="ag-im", verify_cmd="true", target_branch="main")
        env, sha = self._seed_worker_commit("ag-im")
        orig = self.host.verify_integration

        def advance_after(task_id, *, head, base, effect_id):
            res = orig(task_id, head=head, base=base, effect_id=effect_id)
            # 主支推进是 git 子进程：UoW 属主线程禁 subprocess——借宿主
            # helper 线程（与生产效果同通道）
            self.host._off_guard(lambda: self._advance_main("late.txt"),
                                 self.host._join_budget())
            return res

        self.host.verify_integration = advance_after
        out = self.wf.complete(ROOT, "root", "ag-im", 1,
                               {"kind": "commit", "sha": sha}, "op-im")
        self.assertEqual(out["task"].state.value, "reopened")  # 不判死
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"]["outcome"], "head_changed")
        self.assertEqual(  # 零合并：main 停在 gate 外的那次推进
            _git("rev-parse", "refs/heads/main", cwd=self.repo).stdout.strip(),
            self._gitx_head_main())

    def _gitx_head_main(self):
        return _git("rev-parse", "refs/heads/main",
                    cwd=self.repo).stdout.strip()


class TestNotifyMatrix(_Base):
    def test_notify_writes_task_message_in_current_tx(self):  # Req: F380
        self.seed_task(state="closed")
        self.seed_dispatch("ag-h1")
        out = self.gate.notify("ag-h1", "run-1-notify-1-0")
        self.assertEqual(out, {"sent": True})
        rows = self.messages()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["channel"], rows[0]["kind"],
                          rows[0]["to_principal_id"],
                          rows[0]["from_principal_id"]),
                         ("task", "result", WORKER, "system-agorad"))
        self.assertEqual(self.sessions.injected, [])  # 无绑定零注入

    def test_notify_replay_zero_duplicate(self):  # Req: F380
        self.seed_task(state="closed")
        self.seed_dispatch("ag-h1")
        self.gate.notify("ag-h1", "run-1-notify-1-0")
        self.gate.notify("ag-h1", "run-1-notify-1-0")  # probe-first 回放
        self.assertEqual(len(self.messages()), 1)

    def test_notify_inject_transient_recoverable(self):  # Req: F380
        self.seed_task(state="closed")
        self.seed_dispatch("ag-h1")
        with self.store.uow():  # 预置 worker 活绑定（notify 路由 inject）
            self.store.put_session_binding(WORKER, "ses-1", 1, True)
        self.sessions.fail_next = True
        with self.assertRaises(RecoverableGateError):
            self.gate.notify("ag-h1", "run-1-notify-1-0")
        self.assertEqual(self.messages(), [])  # Recoverable 穿 UoW 回滚
        out = self.gate.notify("ag-h1", "run-1-notify-1-0")  # 重试恰一次
        self.assertEqual(out, {"sent": True})
        self.assertEqual(len(self.messages()), 1)
        self.assertEqual(self.sessions.injected,
                         [("ses-1", self.messages()[0]["body"])])

    def test_notify_awaiting_body_mentions_handoff(self):  # Req: F380
        self.seed_task(state="done",
                       delivery={"deliverable": "external_branch",
                                 "status": "awaiting_external"})
        self.seed_dispatch("ag-h1")
        self.gate.notify("ag-h1", "run-1-notify-await-0")
        self.assertIn("awaiting_external", self.messages()[0]["body"])


class TestGateResourcesAndUow(_Base):
    def test_gate_resources_acquired_released_per_effect(self):  # Req: F380
        probe = ResourcesProbe(str(self.home))
        self.host.gate_resources = probe
        self.seed_task(verify_cmd="true")
        self.seed_dispatch("ag-h1")
        self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                             effect_id="run-1-start-1-0")
        self.host.deliver("ag-h1", head=None, base=None,
                          effect_id="run-1-delivery-4-0")  # OOB 零锁
        self.assertEqual(probe.calls, [("acquire", str(self.repo)),
                                       ("release", str(self.repo))])

    def test_uow_guard_blocks_direct_subprocess(self):  # Req: F380
        # 守卫实证：GitStore 锁线程 subprocess 即违规——_off_guard 非装饰
        with self.store.uow(), self.assertRaises(UnitOfWorkViolation):
            subprocess.run(["true"], check=False, capture_output=True)

    def test_off_guard_join_timeout_lets_go(self):  # Req: F380 B册R1
        # join 无界＝底层挂死楔死 store 单写者锁——逾预算让位 Recoverable
        with self.assertRaises(RecoverableGateError):
            self.host._off_guard(lambda: time.sleep(1), 0.2)

    def test_verify_discards_live_pgid(self):  # Req: F380 B册R1
        # 退出收杀登记簿：run 结束即除籍（daemon 存续期在册面由 atexit 收）
        self.seed_task(verify_cmd="true")
        self.seed_dispatch("ag-h1")
        self.host.verify_env("ag-h1", head="a" * 40, base="b" * 40,
                             effect_id="run-1-start-1-0")
        self.assertEqual(completion_host._LIVE_PGIDS, set())

    def test_full_loop_real_gate_real_subprocess_in_uow(self):  # Req: F380
        # 真 CompletionGate＋真 subprocess verify 在 UoW 内跑通全链：
        # verify cwd 真 env worktree（marker 探针）＋closed 两跳＋notify
        probe = ResourcesProbe(str(self.home))
        self.host.gate_resources = probe
        self.seed_task(tid="ag-loop",
                       delivery={"deliverable": "out_of_band"},
                       verify_cmd="cat marker-in-env.txt")
        env, _base = self.seed_dispatch("ag-loop", run_id="run-loop")
        (pathlib.Path(env) / "marker-in-env.txt").write_text("ok\n")
        out = self.wf.complete(ROOT, "root", "ag-loop", 1, OOB, "op-loop")
        self.assertEqual(out["task"].state.value, "closed")
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(out["outcome"],
                         {"outcome": "delivered", "notify": "sent"})
        run_id = out["run"].id
        phases = [(m["phase"], m["extra"]["effect_id"])
                  for m in self.sink.metas]
        self.assertEqual(phases, [("verify_env", f"{run_id}-start-1-0"),
                                  ("verify_integration",
                                   f"{run_id}-integration-3-0")])
        self.assertEqual([c[0] for c in probe.calls],
                         ["acquire", "release", "acquire", "release"])
        self.assertEqual([m["from_principal_id"] for m in self.messages()],
                         ["system-agorad"])


if __name__ == "__main__":
    unittest.main()
