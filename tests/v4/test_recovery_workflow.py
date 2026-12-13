"""Req: F342 — RecoveryWorkflow 死亡会话恢复＋ghost 防护＋cancel 互锁测试。

running confirmed_dead 创建 RecoveryWorkflow 绑定新 session（principal 不
变、task 保持 running、旧 token 撤销）；旧 session 存活＝ghost——零
duplicate 零状态变化、只收审计停手提示、run 以 ghost_notice 成功终态；
cancel×recover 交叉不给已取消任务造 session/token；restart 后按 pinned
workflow_version 恢复、重放不重复建 session/effect；第二次 recover 在
current_session 已是新活号时天然 no-op；effect principal 与 system
principal 一致；IdentityService.current_session 真件单元面。
"""
import json
import time
import unittest
import unittest.mock

from agorad.api import ApiError
from agorad.access.effect_runner import (RecoverableEffectError,
                                         UnrecoverableEffectError)
from agorad.application import OperationService
from agorad.application.identity import IdentityService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import worker_principal_for_task
from agorad.workflows import EffectRunner, WorkflowRegistry
from agorad.workflows.dispatch import CancelGuard, RunCancelled
from agorad.workflows.recovery import (RECOVERY_EFFECT,
                                       RecoveryEffectRunner, RecoveryWorkflow)
from agorad.workflows.registry import SYSTEM_PRINCIPAL
from agorad.model import WorkflowName
from tests import v3_harness as harness

NOW = 1_700_000_000_000
WORKER = "pr-worker-ag-t1"  # worker_principal_for_task 派生形
OLD = "sess-old"


class _FailOnce:
    """fail="recoverable"/"unrecoverable"——注入一次消费一次。"""
    fail = None

    def _maybe_fail(self, label):
        if self.fail:
            mode, self.fail = self.fail, None
            if mode == "recoverable":
                raise RecoverableEffectError(f"{label} 瞬时失败")
            raise UnrecoverableEffectError(f"{label} 永久失败")


class FakeGitx(_FailOnce):
    def __init__(self):
        self.calls = []

    def build_env(self, project_dir, tid, branch=None):
        self.calls.append(("build_env", project_dir, tid))
        self._maybe_fail("build_env")
        return f"/envs/{tid}-env"


class FakeSessions(_FailOnce):
    def __init__(self):
        self.calls = []
        self.alive_map = {}
        self.alive_calls = []

    def create(self, env, boot, model, harness):
        self.calls.append(("create", env, boot, model, harness))
        self._maybe_fail("create_session")
        return f"sess-{len(self.calls)}"

    def alive(self, sid):
        self.alive_calls.append(sid)
        return self.alive_map.get(sid, True)


class FakeIdentity(_FailOnce):
    """redispatch_worker_identity 鸭子面：换绑撤销旧 token（F321 同 UoW
    口径的 fake 投影）、binding 翻新。"""

    def __init__(self):
        self.redispatches = []
        self.revoked = []
        self.current = {}

    class _View:
        def __init__(self, pointer):
            self.pointer_file = pointer

    def current_session(self, principal_id):
        return self.current.get(principal_id)

    def redispatch_worker_identity(self, task_id, new_session_id):
        self.redispatches.append((task_id, new_session_id))
        self._maybe_fail("issue_identity")
        pid = worker_principal_for_task(task_id)
        old = self.current.get(pid)
        if old is not None and old != new_session_id:
            self.revoked.append(old)  # 旧 token 同 UoW 撤销
        self.current[pid] = new_session_id
        return {"credential": self._View(
                    f"/ptr/{task_id}/{new_session_id}.pointer"),
                "binding": {"session_id": new_session_id, "active": True}}


class FakeNotify:
    def __init__(self):
        self.calls = []

    def __call__(self, task_id, session_id):
        self.calls.append(("wake", task_id, session_id))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW)
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.gitx, self.sessions = FakeGitx(), FakeSessions()
        self.identity, self.notify = FakeIdentity(), FakeNotify()
        with self.store.uow():
            for pid, role in (("pr-root", "root"), (WORKER, "worker")):
                self.store.put_principal(pid, role)

    def make_workflow(self):
        self.wf = RecoveryWorkflow(
            self.registry, self.tasks, self.ops, gitx=self.gitx,
            sessions=self.sessions, identity=self.identity,
            notify=self.notify, clock=lambda: NOW)
        return self.wf

    def new_running_task(self, tid="ag-t1", owner="pr-root", **extra):
        d = {"id": tid, "version": 0, "state": "running", "title": "t",
             "goal": "g", "owner_principal_id": owner,
             "assignee_principal_id": WORKER,
             "project_dir": str(self.home.path),
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        d.update(extra)
        with self.store.uow():
            self.store.put_task_v4(d)
        return self.tasks.get("pr-root", "root", tid)

    def cancel(self, tid="ag-t1", op="op-cancel"):
        task = self.tasks.get("pr-root", "root", tid)
        return self.tasks.cancel("pr-root", "root", tid,
                                 expected_version=task.version,
                                 operation_id=op)

    _UNSET = object()

    def recover(self, tid="ag-t1", reason="confirmed_dead", ver=_UNSET,
                op="op-rec", wf=None):
        if ver is self._UNSET:
            ver = self.tasks.get("pr-root", "root", tid).version
        return (wf or self.wf).recover(tid, reason, ver, op)

    def effect_op(self, run_id, idx):
        return self.store.get_operation(SYSTEM_PRINCIPAL, RECOVERY_EFFECT,
                                        f"{run_id}-start-1-{idx}")

    def effect_actions(self, run_id):
        return [json.loads(self.effect_op(run_id, i).payload)["payload"]
                ["action"] for i in range(6)]

    def zero_resources(self):
        self.assertEqual((self.sessions.calls, self.identity.redispatches,
                          self.identity.revoked, self.notify.calls),
                         ([], [], [], []))

    def zero_effects(self):
        self.assertEqual((self.gitx.calls, self.sessions.calls,
                          self.identity.redispatches, self.identity.revoked,
                          self.notify.calls), ([], [], [], [], []))


class TestRecover(_Base):
    def test_confirmed_dead_binds_new_session_keeps_running(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False  # confirmed_dead
        out = self.recover()
        run, task = out["run"], out["task"]
        self.assertEqual((run.state.value, run.step, run.workflow_version),
                         ("succeeded", "done", 1))
        self.assertEqual(task.state.value, "running")  # 不伪转 blocked
        self.assertEqual(task.assignee_principal_id, WORKER)  # principal 不变
        self.assertEqual(self.tasks.get("pr-root", "root",
                                        "ag-t1").version, 1)  # 零版本漂移
        # 效果顺序冻结＋逐 effect 独立 operation（principal=system-agorad）
        self.assertEqual(self.effect_actions(run.id),
                         ["preflight", "probe_session", "create_session",
                          "issue_identity", "bind", "wake"])
        self.assertEqual(self.sessions.calls,
                         [("create", "/envs/ag-t1-env", "agora-dispatch-boot",
                           None, "opencode")])
        self.assertEqual(self.identity.redispatches, [("ag-t1", "sess-1")])
        self.assertEqual(self.identity.revoked, [OLD])  # 旧 token 撤销
        self.assertEqual(self.identity.current[WORKER], "sess-1")  # 新绑定
        self.assertEqual(self.notify.calls, [("wake", "ag-t1", "sess-1")])
        # 旧 sid 只入 effect record 不进 canonical payload
        probe = json.loads(self.effect_op(run.id, 1).payload)["payload"]
        self.assertNotIn(OLD, json.dumps(probe["params"]))
        rec = self.effect_op(run.id, 1).result["result"]
        self.assertEqual(rec["old_session_id"], OLD)
        self.assertIsNotNone(
            self.store.get_operation(SYSTEM_PRINCIPAL, "recovery_start",
                                     "op-rec"))  # 入口幂等账

    def test_effect_principal_is_system_principal(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        run = self.recover()["run"]
        for i in range(6):  # 逐 effect 记账 principal 与 system 一致
            op = self.store.get_operation(SYSTEM_PRINCIPAL, RECOVERY_EFFECT,
                                          f"{run.id}-start-1-{i}")
            self.assertIsNotNone(op)
        self.assertIsNone(  # 他 principal 名下无此账
            self.store.get_operation("pr-root", RECOVERY_EFFECT,
                                     f"{run.id}-start-1-0"))


class TestGhost(_Base):
    def test_old_alive_zero_duplicate_ghost_notice_terminal(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = True  # ghost：旧号仍活
        ver = self.tasks.get("pr-root", "root", "ag-t1").version
        out = self.recover()
        run = out["run"]
        task = self.tasks.get("pr-root", "root", "ag-t1")
        self.assertEqual(run.state.value, "succeeded")  # 成功终态禁 waiting 环
        self.assertEqual((task.state.value, task.version),
                         ("running", ver))  # 零状态变化零版本漂移
        self.zero_resources()  # 零 duplicate session/credential/通知
        wake = self.effect_op(run.id, 5).result["result"]
        self.assertEqual(wake["outcome"], "ghost_notice")  # 只收审计停手提示
        probe = self.effect_op(run.id, 1).result["result"]
        self.assertEqual((probe["ghost"], probe["old_session_id"]),
                         (True, OLD))
        for i in (2, 3, 4):  # 后续效果记 skipped，零资源效果
            self.assertEqual(self.effect_op(run.id, i).result["result"],
                             {"skipped": "ghost_notice"})

    def test_ghost_keeps_owner_and_binding(self):  # Req: F342
        # ghost 不能 owner/complete：owner/assignee/binding 原样，无新凭据面
        self.new_running_task()
        self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.recover()
        task = self.tasks.get("pr-root", "root", "ag-t1")
        self.assertEqual((task.owner_principal_id, task.assignee_principal_id),
                         ("pr-root", WORKER))
        self.assertEqual(self.identity.current[WORKER], OLD)  # 绑定未动


class TestCancelInterlock(_Base):
    def test_cancel_before_recover_state_conflict_zero_effects(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        self.cancel()
        with self.assertRaises(ApiError) as cm:
            self.recover()
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()  # 已取消任务零 session/token
        self.assertIsNone(self.store.get_operation(SYSTEM_PRINCIPAL,
                                                   "recovery_start", "op-rec"))

    def test_cancel_settles_waiting_recovery_run_then_rejects(self):  # Req: F342
        self.new_running_task()
        wf = self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False  # confirmed_dead
        self.sessions.fail = "recoverable"
        with self.assertRaises(RecoverableEffectError):
            self.recover()
        run_id = self.store.workflow_runs_all()[0]["id"]
        self.assertEqual(self.store.get_workflow_run(run_id)["state"],
                         "waiting")
        before = (len(self.gitx.calls), len(self.sessions.calls),
                  len(self.identity.redispatches), len(self.identity.revoked),
                  len(self.notify.calls))
        self.cancel()  # cancel×recover：run waiting 时取消 task
        with self.assertRaises(ApiError) as cm:
            self.recover(op="op-rec")  # 同键重试
        self.assertEqual(cm.exception.code, "state_conflict")
        run = self.store.get_workflow_run(run_id)
        self.assertEqual(run["state"], "cancelled")  # 独立 recovery_cancel 结算
        op = self.store.get_operation(SYSTEM_PRINCIPAL, "recovery_cancel",
                                      f"{run_id}-cancel")
        self.assertIsNotNone(op)
        with self.assertRaises(ApiError) as cm:  # 再次重试仍拒
            self.recover(op="op-rec2")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls),
                          len(self.identity.redispatches),
                          len(self.identity.revoked), len(self.notify.calls)),
                         before)  # 取消后零新 session/token


class TestCancelGuardMidEffect(_Base):
    """跨进程 cancel 兜底面（Req: F342）：guard 复核命中（他进程 cancel
    提交语义）——RunCancelled 转 ApiError state_conflict；finish 尾窗复
    核禁覆写 cancelled 终态。"""

    def test_runcancelled_converts_to_state_conflict(self):  # Req: F342
        # 他进程 cancel 在 effect 间命中 guard（同锁不可进程内复现——
        # mock 注入 RunCancelled，settle 已由 guard._check 先行完成）
        self.new_running_task()
        wf = self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        with unittest.mock.patch.object(CancelGuard, "execute",
                                        side_effect=RunCancelled()):
            with self.assertRaises(ApiError) as cm:
                self.recover()
        self.assertEqual(cm.exception.code, "state_conflict")

    def test_finish_recheck_blocks_succeeded_overwrite(self):  # Req: F342
        self.new_running_task(state="cancelled")
        self.make_workflow()  # 注册＋激活 recovery v1
        run = self.registry.new_run(WorkflowName.RECOVERY, "ag-t1")
        inner = RecoveryEffectRunner(
            self.gitx, self.sessions, self.identity, self.ops, self.store,
            run_id=run.id, step="start", attempt=1, task_id="ag-t1",
            clock=lambda: NOW)
        guard = CancelGuard(inner, self.registry, self.store, self.ops,
                            run_id=run.id, task_id="ag-t1",
                            action="recovery_cancel", clock=lambda: NOW)
        outcome = {"run_id": run.id, "step": "start", "attempt": 1,
                   "workflow_version": 1,
                   "plan": {"next_state": "succeeded", "next_step": "done",
                            "effects": []},
                   "effect_result": {"results": []}}
        with self.assertRaises(RunCancelled):
            guard.finish(run.id, outcome)  # 尾窗复核拦截
        self.assertEqual(self.store.get_workflow_run(run.id)["state"],
                         "cancelled")  # 未被 succeeded 覆写
        self.assertEqual(self.sessions.calls, [])


class TestResume(_Base):
    def test_recoverable_waiting_then_resume_no_double_probe(self):  # Req: F342
        self.new_running_task()
        wf = self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        self.sessions.fail = "recoverable"
        with self.assertRaises(RecoverableEffectError):
            self.recover()
        run_id = self.store.workflow_runs_all()[0]["id"]
        self.assertEqual(self.store.get_workflow_run(run_id)["state"],
                         "waiting")
        self.assertEqual(len(self.sessions.alive_calls), 1)  # probe 已记账
        out = self.recover()  # 同键续跑：只执行未完成效果
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(len(self.sessions.alive_calls), 1)  # probe 零重探
        self.assertEqual(len(self.sessions.calls), 2)  # 失败效果重执行一次

    def test_restart_resume_pinned_version_no_duplicate(self):  # Req: F342
        self.new_running_task()
        wf = self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        self.sessions.fail = "recoverable"
        with self.assertRaises(RecoverableEffectError):
            self.recover()
        run_id = self.store.workflow_runs_all()[0]["id"]
        # restart：新 registry（factory 名册易失）＋新 workflow 实例
        registry2 = WorkflowRegistry(self.store, clock=lambda: NOW)
        wf2 = RecoveryWorkflow(registry2, self.tasks, self.ops,
                               gitx=self.gitx, sessions=self.sessions,
                               identity=self.identity, notify=self.notify,
                               clock=lambda: NOW)
        out = self.recover(wf=wf2)
        self.assertEqual(out["run"].id, run_id)  # 同 run resume 非 new_run
        self.assertEqual((out["run"].state.value, out["run"].workflow_version),
                         ("succeeded", 1))  # pinned version 恢复
        self.assertEqual(len(self.sessions.calls), 2)  # 零 duplicate session

    def test_second_recover_noop_when_current_new_alive(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        first = self.recover()
        self.sessions.alive_map["sess-1"] = True  # 新号已活
        # 同键重放：返回首跑记录，零新 run
        again = self.recover()
        self.assertEqual(again["run"].id, first["run"].id)
        self.assertEqual(len(self.store.workflow_runs_all()), 1)
        # 新键：current_session 已是新活号→ghost 面天然 no-op
        second = self.recover(op="op-rec2")
        self.assertEqual(second["run"].state.value, "succeeded")
        self.assertEqual(len(self.store.workflow_runs_all()), 2)
        self.assertEqual((len(self.sessions.calls),
                          len(self.identity.redispatches),
                          len(self.notify.calls)), (1, 1, 1))  # 零新增
        wake = self.effect_op(second["run"].id, 5).result["result"]
        self.assertEqual(wake["outcome"], "ghost_notice")


class TestGates(_Base):
    def test_non_running_rejected_zero_records(self):  # Req: F342
        self.make_workflow()
        for state in ("todo", "dispatched", "blocked", "done", "cancelled"):
            tid = f"ag-nr-{state}"
            d = {"id": tid, "version": 0, "state": state, "title": "t",
                 "goal": "g", "owner_principal_id": "pr-root",
                 "project_dir": str(self.home.path), "created_at_ms": NOW,
                 "updated_at_ms": NOW, "after": []}
            with self.store.uow():
                self.store.put_task_v4(d)
            with self.subTest(state=state):
                with self.assertRaises(ApiError) as cm:
                    self.recover(tid=tid)
                self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()

    def test_stale_version_conflict_zero_effects(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        ver = self.tasks.get("pr-root", "root", "ag-t1").version
        with self.assertRaises(ApiError) as cm:
            self.recover(ver=ver + 5)
        self.assertEqual(cm.exception.code, "version_conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()
        self.assertIsNone(self.store.get_operation(SYSTEM_PRINCIPAL,
                                                   "recovery_start", "op-rec"))

    def test_sessions_none_fail_closed_unrecoverable(self):  # Req: F342
        # sessions 网关缺席＝装配面永久拒绝（probe fail-closed，不裸崩）
        self.new_running_task()
        wf = RecoveryWorkflow(self.registry, self.tasks, self.ops,
                              gitx=self.gitx, sessions=None,
                              identity=self.identity, notify=self.notify,
                              clock=lambda: NOW)
        with self.assertRaises(UnrecoverableEffectError):
            self.recover(wf=wf)
        run = self.store.workflow_runs_all()[0]
        self.assertEqual(run["state"], "failed")
        rec = self.store.get_operation(SYSTEM_PRINCIPAL, "recovery_fail",
                                       f"{run['id']}-fail")
        err = json.loads(rec.payload)["payload"]["error"]
        self.assertIn("sessions", err["message"])

    def test_version_param_type_checked(self):  # Req: F342
        self.new_running_task()
        self.make_workflow()
        for bad in (True, "1", None, 1.0):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as cm:
                    self.recover(ver=bad)
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()

    def test_unrecoverable_run_failed_task_stays_running(self):  # Req: F342
        self.new_running_task(project_dir="/nonexistent-xyz-f342")
        self.make_workflow()
        with self.assertRaises(UnrecoverableEffectError):
            self.recover()
        run = self.store.workflow_runs_all()[0]
        self.assertEqual(run["state"], "failed")
        # RUNNING 无 blocked 出边（禁伪转）：task 保持 running，阻断归人工
        self.assertEqual(self.tasks.get("pr-root", "root",
                                        "ag-t1").state.value, "running")
        rec = self.store.get_operation(SYSTEM_PRINCIPAL, "recovery_fail",
                                       f"{run['id']}-fail")
        self.assertIsNotNone(rec)
        err = json.loads(rec.payload)["payload"]["error"]
        self.assertIn("preflight", err["message"])  # error 入 payload


class _Gateway:
    def __init__(self, alive=()):
        self.alive_set = set(alive)

    def alive(self, session_id):
        return session_id in self.alive_set


class TestCurrentSessionUnit(unittest.TestCase):
    """IdentityService.current_session 真件单元面（Req: F342）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        # 近真实钟：_validated_pointer 过期闸用真实钟（test_identity_bind 同款）
        self.now = int(time.time() * 1000)
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.gw = _Gateway()
        self.svc = IdentityService(self.store, self.ops,
                                   home=self.home.path,
                                   clock=lambda: self.now, sessions=self.gw)

    def test_binding_lifecycle(self):  # Req: F342
        out = self.svc.redispatch_worker_identity("ag-t1", "ses-1")  # 首绑
        self.assertEqual(self.svc.current_session(WORKER), "ses-1")
        self.gw.alive_set = {"ses-2"}  # 换绑闸：目标活、旧死
        old_token = (self.home.path
                     / out["credential"].token_file).read_text()
        self.svc.redispatch_worker_identity("ag-t1", "ses-2")
        self.assertEqual(self.svc.current_session(WORKER), "ses-2")
        self.assertIsNone(self.svc.authenticate(old_token, "ses-1"))  # 旧失效
        with self.store.uow():  # 绑定 inactive→None
            self.store.put_session_binding(WORKER, "ses-2", 2, active=False)
        self.assertIsNone(self.svc.current_session(WORKER))
        self.assertIsNone(self.svc.current_session("pr-unknown"))  # 无绑定


class TestRunnerProtocol(_Base):
    def test_recovery_runner_satisfies_protocol(self):  # Req: F342
        runner = RecoveryEffectRunner(
            self.gitx, self.sessions, self.identity, self.ops, self.store,
            run_id="wr-1", step="start", attempt=1, task_id="ag-t1",
            clock=lambda: NOW)
        self.assertIsInstance(runner, EffectRunner)


if __name__ == "__main__":
    unittest.main()
