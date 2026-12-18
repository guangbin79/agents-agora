"""Req: F341 — DispatchWorkflow 分阶段派发＋效果幂等＋失败恢复测试。

合法 root/dispatcher-owner/worker-owner 派发效果顺序完整（preflight→
build_env→create_session→issue_identity→bind→wake，逐 effect 独立
operation）；assign 与 run 创建不嵌套（assign 失败零 pending run）；
各效果失败 run/task 状态正确、已提交效果不重执行；Unrecoverable 后
task blocked 且 error 在 dispatch_fail payload；blocked 重派 principal
稳定、session/pointer 更新；todo/blocked 外状态 state_conflict 零副作用；
并发同 task start 一次环境/session 效果＋一次 dispatch_start 重放。
F342 增量：resume CAS＝post-assign task.version 等值（bool/非 int 拒）；
cancel×start 互锁——cancel 先提交 start 锁入口拒、run waiting 时后续
start 以 dispatch_cancel 结算后拒、per-effect cancel 复核壳停效果。
"""
import json
import threading
import unittest
import unittest.mock

from agorad.api import ApiError
from agorad.access.effect_runner import (EFFECT_ACTION, EFFECT_PRINCIPAL,
                                         DispatchEffectRunner,
                                         RecoverableEffectError,
                                         UnrecoverableEffectError)
from agorad.application import OperationService
from agorad.application.task import TaskService, task_lock
from agorad.gitstore import GitStore
from agorad.model import worker_principal_for_task, WorkflowName
from agorad.workflows import Effect, EffectRunner, WorkflowRegistry
from agorad.workflows.dispatch import (DISPATCH_BOOT, CancelGuard,
                                       DispatchWorkflow, RunCancelled)
from agorad.workflows.registry import run_from_data
from tests import v3_harness as harness

NOW = 1_700_000_000_000
WORKER = "pr-worker-ag-t1"  # worker_principal_for_task 派生形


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
        self.head_calls = []

    def build_env(self, project_dir, tid, branch=None):
        self.calls.append(("build_env", project_dir, tid))
        self._maybe_fail("build_env")
        return f"/envs/{tid}-env"

    def head(self, env):  # Req: F355——build_env 记录 base 权威面
        self.head_calls.append(env)
        return "9" * 40


class FakeSessions(_FailOnce):
    def __init__(self):
        self.calls = []
        self.alive_map = {}
        self.terminate_fails = False  # F430「删除后仍查得到」未实证形态注入

    def create(self, env, boot, model, harness):
        self.calls.append(("create", env, boot, model, harness))
        self._maybe_fail("create_session")
        return f"sess-{len(self.calls)}"

    def alive(self, sid):
        return self.alive_map.get(sid, True)

    def terminate(self, sid):
        # F430：删除即查不到（真 oc 语义）；terminate_fails＝删除病形态
        self.calls.append(("terminate", sid))
        if not self.terminate_fails:
            self.alive_map[sid] = False
        return not self.terminate_fails


class FakeIdentity(_FailOnce):
    def __init__(self):
        self.created = []
        self.binds = []
        self.current = {}  # principal_id -> 旧 session
        self.revoked = []  # F430 cleanup 撤牌记录

    class _View:
        def __init__(self, pointer):
            self.pointer_file = pointer

    def create_worker_identity(self, task_id, session_id):
        self.created.append((task_id, session_id))
        self._maybe_fail("issue_identity")
        return self._View(f"/ptr/{task_id}/{session_id}.pointer")

    def current_session(self, principal_id):
        return self.current.get(principal_id)

    def bind_pointer(self, principal_id, session_id, pointer_file):
        self.binds.append((principal_id, session_id, pointer_file))
        self.current[principal_id] = session_id
        return {"bound": True}

    def revoke_session(self, principal_id, session_id, actor_principal_id,
                       actor_role, operation_id):  # F430 失败收口撤牌面
        self.revoked.append((principal_id, session_id, operation_id))
        if self.current.get(principal_id) == session_id:
            self.current.pop(principal_id, None)
        return {"revoked": True}


class FakeNotify(_FailOnce):
    def __init__(self):
        self.calls = []

    def __call__(self, task_id, session_id):
        self.calls.append(("wake", task_id, session_id))
        self._maybe_fail("wake")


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
            for pid, role in (("pr-root", "root"), ("pr-disp", "dispatcher"),
                              ("pr-owner-w", "worker"), (WORKER, "worker")):
                self.store.put_principal(pid, role)

    def make_workflow(self, sessions="default", notify="default"):
        self.wf = DispatchWorkflow(
            self.registry, self.tasks, self.ops, gitx=self.gitx,
            sessions=self.sessions if sessions == "default" else sessions,
            identity=self.identity,
            notify=self.notify if notify == "default" else notify,
            clock=lambda: NOW)
        return self.wf

    def new_task(self, tid="ag-t1", owner="pr-root", project_dir=None,
                 state="todo", **extra):
        d = {"id": tid, "version": 0, "state": state, "title": "t",
             "goal": "g", "owner_principal_id": owner,
             "project_dir": project_dir or str(self.home.path),
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        d.update(extra)
        with self.store.uow():
            self.store.put_task_v4(d)
        return self.tasks.get("pr-root", "root", tid)

    def start(self, tid="ag-t1", actor="pr-root", role="root", ver=1,
              op="op-d1", wf=None):
        return (wf or getattr(self, "wf", None)).start(tid, actor, role, ver,
                                                       op)

    def effect_op(self, run_id, idx):
        return self.store.get_operation(EFFECT_PRINCIPAL, EFFECT_ACTION,
                                        f"{run_id}-start-1-{idx}")

    def effect_actions(self, run_id):
        return [json.loads(self.effect_op(run_id, i).payload)["payload"]
                ["action"] for i in range(6)]

    def zero_effects(self):
        self.assertEqual((self.gitx.calls, self.sessions.calls,
                          self.identity.created, self.identity.binds,
                          self.notify.calls), ([], [], [], [], []))

    def runner_for(self, run_id, task_id="ag-t1", sessions=None,
                   identity=None):
        return DispatchEffectRunner(
            self.gitx, self.sessions if sessions is None else sessions,
            self.identity if identity is None else identity, self.ops,
            self.store, run_id=run_id, step="start", attempt=1,
            task_id=task_id, clock=lambda: NOW)


class TestHappyPath(_Base):
    def test_owner_dispatch_effect_order_and_states(self):  # Req: F341
        for i, (owner, actor, role, model, harness_) in enumerate((
                ("pr-root", "pr-root", "root", None, "opencode"),
                ("pr-disp", "pr-disp", "dispatcher", None, "opencode"),
                ("pr-owner-w", "pr-owner-w", "worker", None, "opencode"),
                ("pr-root", "pr-root", "root", "prov/m", "dsh"))):
            tid = f"ag-hp{i}"
            with self.store.uow():
                self.store.put_principal(worker_principal_for_task(tid),
                                         "worker")
            self.gitx, self.sessions = FakeGitx(), FakeSessions()
            self.identity, self.notify = FakeIdentity(), FakeNotify()
            extra = {} if model is None else {"model": model,
                                              "harness": harness_}
            self.new_task(tid=tid, owner=owner, **extra)
            wf = self.make_workflow()
            out = self.start(tid=tid, actor=actor, role=role, op=f"op-{tid}")
            run = out["run"]
            self.assertEqual((run.state.value, run.step, run.attempt,
                              run.workflow_version),
                             ("succeeded", "done", 2, 1))
            self.assertEqual(out["task"].state.value, "dispatched")
            self.assertEqual(out["task"].assignee_principal_id,
                             worker_principal_for_task(tid))
            # 效果顺序冻结＋逐 effect 独立 operation（idx 入 op id）
            self.assertEqual(self.effect_actions(run.id),
                             ["preflight", "build_env", "create_session",
                              "issue_identity", "bind", "wake"])
            # 输出链 env→sid→pointer 全部来自上游记录结果
            self.assertEqual(self.gitx.calls,
                             [("build_env", str(self.home.path), tid)])
            self.assertEqual(self.gitx.head_calls,
                             [f"/envs/{tid}-env"])  # base＝记录权威（F355）
            self.assertEqual(  # build_env effect 记录携 env_base（F355）
                self.effect_op(run.id, 1).result["result"]["base"],
                "9" * 40)
            self.assertEqual(self.sessions.calls,
                             [("create", f"/envs/{tid}-env", DISPATCH_BOOT,
                               model, harness_)])
            self.assertEqual(self.identity.created, [(tid, "sess-1")])
            self.assertEqual(self.identity.binds,
                             [(worker_principal_for_task(tid), "sess-1",
                               f"/ptr/{tid}/sess-1.pointer")])
            self.assertEqual(self.notify.calls,
                             [("wake", tid, "sess-1")])  # 只记录不重复 prompt
            # workflow 无直接网关调用：宿主网关调用数＝宿主效果记录数（4）
            host = len(self.gitx.calls) + len(self.sessions.calls) \
                + len(self.identity.created) + len(self.identity.binds)
            self.assertEqual(host, 4)
            self.assertIsNotNone(
                self.store.get_operation(actor, "dispatch_start",
                                         f"op-{tid}"))  # start 全链幂等账


class TestGates(_Base):
    def test_permission_gates_zero_side_effects(self):  # Req: F341
        self.new_task(owner="pr-root")
        self.make_workflow()
        for actor, role in (("pr-disp", "dispatcher"),
                            ("pr-owner-w", "worker")):
            with self.subTest(actor=actor):
                with self.assertRaises(ApiError) as cm:
                    self.start(actor=actor, role=role, op=f"op-{actor}")
                self.assertEqual(cm.exception.code, "unauthorized")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()

    def test_non_todo_blocked_states_state_conflict(self):  # Req: F341
        self.make_workflow()
        states = ("running", "done", "verify_failed", "cancelled",
                  "merged", "closed", "reopened", "dispatched")  # dispatched 无在飞 run 同拒
        for state in states:
            tid = f"ag-s-{state.replace('_', '')}"
            self.new_task(tid=tid, state=state,
                          assignee_principal_id=WORKER)
            with self.subTest(state=state):
                with self.assertRaises(ApiError) as cm:
                    self.start(tid=tid, op=f"op-{state}")
                self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()

    def test_assign_failure_leaves_no_pending_run(self):  # Req: F341
        self.new_task()
        self.make_workflow()
        with self.assertRaises(ApiError) as cm:  # CAS 失守：版本陈旧
            self.start(ver=999)
        self.assertEqual(cm.exception.code, "version_conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])  # 零孤儿 run
        self.zero_effects()

    def test_new_run_failure_after_assign_no_orphan_run(self):  # Req: F341
        self.new_task()
        self.make_workflow()
        with unittest.mock.patch.object(
                self.registry, "new_run",
                side_effect=ApiError(code="conflict", message="boom")):
            with self.assertRaises(ApiError) as cm:
                self.start()
        self.assertEqual(cm.exception.code, "conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])
        task = self.tasks.get("pr-root", "root", "ag-t1")
        self.assertEqual(task.state.value, "dispatched")  # assign 已原子提交


class TestRecoverable(_Base):
    def _resume_case(self, label, arm, broken_idx):
        """注入可恢复失败→waiting/dispatched→同键重试只执行未完成效果
        （resume CAS＝post-assign task.version，Req: F342）。"""
        wf = self.make_workflow()
        self.new_task()
        arm()
        with self.assertRaises(RecoverableEffectError):
            self.start(op="op-r", wf=wf)
        run = self.store.workflow_runs_all()[0]
        self.assertEqual((run["state"],
                          self.tasks.get("pr-root", "root",
                                         "ag-t1").state.value),
                         ("waiting", "dispatched"))
        if broken_idx > 0:  # 前序效果已记账
            self.assertIsNotNone(self.effect_op(run["id"], broken_idx - 1))
        self.assertIsNone(self.effect_op(run["id"], broken_idx))  # 失败零记录
        ver = self.tasks.get("pr-root", "root", "ag-t1").version
        out = self.start(ver=ver, op="op-r", wf=wf)  # 同键重试：只执行未完成效果
        self.assertEqual(out["run"].state.value, "succeeded")
        return run["id"]

    def test_build_env_failure_waiting_then_resume(self):  # Req: F341
        self._resume_case("build_env", lambda: setattr(self.gitx, "fail",
                                                       "recoverable"), 1)
        self.assertEqual(len(self.gitx.calls), 2)  # 失败效果重执行
        self.assertEqual(self.sessions.calls,
                         [("create", "/envs/ag-t1-env", DISPATCH_BOOT, None,
                           "opencode")])  # 上游成功部分零重复

    def test_create_session_failure_resume_no_double_env(self):  # Req: F341
        self._resume_case("create_session",
                          lambda: setattr(self.sessions, "fail",
                                          "recoverable"), 2)
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls)),
                         (1, 2))  # build_env 不重复

    def test_issue_identity_failure_resume(self):  # Req: F341
        self._resume_case("issue_identity",
                          lambda: setattr(self.identity, "fail",
                                          "recoverable"), 3)
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls),
                          len(self.identity.created)), (1, 1, 2))

    def test_wake_failure_resume(self):  # Req: F341
        self._resume_case("wake", lambda: setattr(self.notify, "fail",
                                                  "recoverable"), 5)
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls),
                          len(self.identity.created), len(self.notify.calls)),
                         (1, 1, 1, 2))

    def test_bind_target_not_alive_recoverable_on_redispatch(self):  # Req: F341
        # 重派换绑面：旧已死、新 session 启动未完（不 alive）→可等 recoverable
        self.new_task()
        wf = self.make_workflow()
        self.sessions.fail = "unrecoverable"
        with self.assertRaises(UnrecoverableEffectError):
            self.start(op="op-1", wf=wf)
        ver = self.tasks.get("pr-root", "root", "ag-t1").version
        self.identity.current[WORKER] = "sess-old"  # 上一轮绑定残留
        self.sessions.alive_map["sess-old"] = False  # 旧已死（过旧号探活）
        self.sessions.alive_map["sess-2"] = False  # 新 session 未就绪
        with self.assertRaises(RecoverableEffectError):
            self.start(ver=ver, op="op-2", wf=wf)
        run = [r for r in self.store.workflow_runs_all()
               if r["state"] == "waiting"][0]
        self.assertIsNone(self.effect_op(run["id"], 4))  # bind 零记录
        self.assertEqual(
            self.tasks.get("pr-root", "root", "ag-t1").state.value,
            "dispatched")
        ver = self.tasks.get("pr-root", "root", "ag-t1").version  # post-assign（Req: F342 resume CAS）
        self.sessions.alive_map["sess-2"] = True  # session 就绪
        out = self.start(ver=ver, op="op-2", wf=wf)  # 同键续跑
        self.assertEqual(out["run"].state.value, "succeeded")
        self.assertEqual(len(self.identity.binds), 1)  # 只绑一次


class TestUnrecoverable(_Base):
    def _fail_and_assert(self, label, arm, broken_idx, tid="ag-t1"):
        """永久失败→run failed＋task blocked＋error 入 payload＋零重执行。"""
        wf = self.make_workflow()
        with self.store.uow():
            self.store.put_principal(worker_principal_for_task(tid), "worker")
        self.new_task(tid=tid)
        with self.subTest(label=label):
            arm(tid)
            with self.assertRaises(UnrecoverableEffectError):
                self.start(tid=tid, op=f"op-{label}", wf=wf)
            run = [r for r in self.store.workflow_runs_all()
                   if r["task_id"] == tid][0]
            self.assertEqual(run["state"], "failed")
            self.assertEqual(
                self.tasks.get("pr-root", "root", tid).state.value,
                "blocked")  # dispatched→blocked
            rec = self.store.get_operation("system-agorad", "dispatch_fail",
                                           f"{run['id']}-fail")
            self.assertIsNotNone(rec)
            err = json.loads(rec.payload)["payload"]["error"]
            self.assertIn(label, err["message"])  # error 在 operation payload
            broken = self.effect_op(run["id"], broken_idx)
            self.assertIsNotNone(broken)  # 失败效果已记账（重放不重执行）
            self.assertIsNotNone(broken.result.get("error"))  # 记录携 error
            before = (len(self.gitx.calls), len(self.sessions.calls),
                      len(self.identity.created), len(self.identity.binds))
            # crash 窗重放：同 run 位新 runner 重执行该 effect——probe 命中
            # 记录原样再抛，零网关重执行
            plan = wf._plan_factory(run_from_data(run))
            runner2 = self.runner_for(run["id"], tid)
            with self.assertRaises(UnrecoverableEffectError):
                runner2.execute(plan.effects[broken_idx])
            self.assertEqual((len(self.gitx.calls), len(self.sessions.calls),
                              len(self.identity.created),
                              len(self.identity.binds)), before)  # 零重执行
            # blocked 后同键重试＝显式重派面：陈旧版本 CAS 先拒，零效果漂移
            with self.assertRaises(ApiError) as cm:
                self.start(tid=tid, op=f"op-{label}", wf=wf, ver=999)
            self.assertEqual(cm.exception.code, "version_conflict")
            self.assertEqual(
                self.tasks.get("pr-root", "root", tid).state.value, "blocked")
        return wf

    def test_effect_unrecoverable_matrix_blocks(self):  # Req: F341
        cases = (  # (label, arm(tid), broken_idx, 事后断言(tid))
            ("build_env", lambda tid: setattr(self.gitx, "fail",
                                              "unrecoverable"),
             1, lambda tid: self.assertEqual(self.sessions.calls, [])),
            ("create_session",
             lambda tid: setattr(self.sessions, "fail", "unrecoverable"),
             2, lambda tid: self.assertEqual(len(self.gitx.calls), 1)),
            ("issue_identity",
             lambda tid: setattr(self.identity, "fail", "unrecoverable"),
             3, lambda tid: self.assertEqual(len(self.sessions.calls), 2)),
            # F430 有意翻转（原「旧 session alive→blocked」，禁永久等待环
            # 语义保留在复核位）：删除病形态（terminate 后仍查得到）才永久拒
            ("bind", lambda tid: (self.identity.current.__setitem__(
                worker_principal_for_task(tid), "sess-old"),
                self.sessions.alive_map.__setitem__("sess-old", True),
                setattr(self.sessions, "terminate_fails", True)),
             4, lambda tid: self.assertEqual(
                 [(p, s) for p, s, _op in self.identity.revoked],
                 [(worker_principal_for_task(tid), "sess-1")])),
            ("wake", lambda tid: setattr(self.notify, "fail",
                                         "unrecoverable"),
             5, lambda tid: self.assertEqual(len(self.identity.binds), 1)),
        )
        for label, arm, idx, after in cases:
            self.gitx, self.sessions = FakeGitx(), FakeSessions()
            self.identity, self.notify = FakeIdentity(), FakeNotify()
            tid = f"ag-{label}"
            self._fail_and_assert(label, lambda tid: arm(tid), idx, tid=tid)
            after(tid)

    def test_preflight_missing_project_dir_unrecoverable(self):  # Req: F341
        self.new_task(project_dir="/nonexistent-xyz-f341")
        self.make_workflow()
        with self.assertRaises(UnrecoverableEffectError):
            self.start(op="op-pf")
        run = self.store.workflow_runs_all()[0]
        self.assertEqual(run["state"], "failed")
        self.assertEqual(
            self.tasks.get("pr-root", "root", "ag-t1").state.value, "blocked")
        self.assertEqual(self.gitx.calls, [])

    def test_failed_run_cleans_session_and_credential(self):  # Req: F430
        # create 成功后 issue_identity 永久败：run failed 收口清启动遗留——
        # 会话 terminate＋bootstrap 牌 revoke（文件面 credential.json/token
        # 由 identity._cleanup_dir 连目录清；防无身份会话带 shell 滞留）。
        wf = self.make_workflow()
        self.new_task()
        self.identity.fail = "unrecoverable"
        with self.assertRaises(UnrecoverableEffectError):
            self.start(op="op-f430e", wf=wf)
        run = self.store.workflow_runs_all()[0]
        self.assertEqual(
            self.sessions.calls,
            [("create", "/envs/ag-t1-env", DISPATCH_BOOT, None, "opencode"),
             ("terminate", "sess-1")])  # 遗留启动会话被删
        self.assertEqual(
            self.identity.revoked,
            [(WORKER, "sess-1", f"{run['id']}-identity-cleanup")])


class TestRedispatch(_Base):
    def test_blocked_redispatch_keeps_principal_new_session(self):  # Req: F341
        self.new_task()
        wf = self.make_workflow()
        self.sessions.fail = "unrecoverable"
        with self.assertRaises(UnrecoverableEffectError):
            self.start(op="op-1", wf=wf)
        task = self.tasks.get("pr-root", "root", "ag-t1")
        self.assertEqual(task.state.value, "blocked")
        first_assignee = task.assignee_principal_id
        out = self.start(ver=task.version, op="op-2", wf=wf)  # blocked 重派
        task2 = out["task"]
        self.assertEqual(task2.state.value, "dispatched")
        self.assertEqual(task2.assignee_principal_id,
                         first_assignee)  # principal 稳定
        run2 = out["run"]
        all_runs = self.store.workflow_runs_all()
        self.assertEqual(len(all_runs), 2)  # 新 run 非复用
        self.assertTrue(all(r["id"] != run2.id or r["state"] == "succeeded"
                            for r in all_runs))
        self.assertEqual(len(self.sessions.calls), 2)  # 首轮失败一次＋重派一次
        # 首轮 create_session 永久失败：issue_identity 未执行；重派全新链
        self.assertEqual(self.identity.created, [("ag-t1", "sess-2")])
        self.assertEqual(self.identity.binds,
                         [(WORKER, "sess-2",
                           "/ptr/ag-t1/sess-2.pointer")])  # 新 session＋新 pointer
        self.assertEqual(run2.state.value, "succeeded")

    def test_redispatch_terminates_alive_old_session(self):  # Req: F430
        # blocked 重派遇旧会话仍 alive：先尽力而为 terminate（删除即查不到
        # 即接管成功——对跑回合会话删除后是否查得到未对真件实证，F430.md
        # 如实标注）→复核通过→新绑定成立，至多新建一个会话。
        self.new_task(state="blocked", assignee_principal_id=WORKER)
        wf = self.make_workflow()
        self.identity.current[WORKER] = "sess-old"  # blocked 前派发残留
        self.sessions.alive_map["sess-old"] = True
        out = self.start(ver=1, op="op-rd", wf=wf)
        self.assertEqual(out["task"].state.value, "dispatched")
        self.assertEqual(
            self.sessions.calls,
            [("create", "/envs/ag-t1-env", DISPATCH_BOOT, None, "opencode"),
             ("terminate", "sess-old")])  # 旧会话接管删除，至多一个新会话
        self.assertEqual(self.identity.current[WORKER], "sess-1")  # 新绑定
        self.assertFalse(self.sessions.alive_map["sess-old"])
        self.assertEqual(self.identity.revoked, [])  # 接管成功零撤牌


class TestConcurrency(_Base):
    def test_concurrent_same_task_start_one_effect_one_replay(self):  # Req: F341
        self.new_task()
        wf = self.make_workflow()
        box, start = {}, threading.Barrier(2)

        def work():
            start.wait(timeout=10)
            box[id(threading.current_thread())] = self.start(op="op-c", wf=wf)

        threads = [threading.Thread(target=work) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads), "死锁")
        # 一次环境/session 效果＋一次 dispatch_start 记录＋一次重放
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls),
                          len(self.identity.created), len(self.identity.binds)),
                         (1, 1, 1, 1))
        self.assertIsNotNone(self.store.get_operation("pr-root",
                                                      "dispatch_start",
                                                      "op-c"))
        outs = list(box.values())
        self.assertEqual(outs[0]["run"].id, outs[1]["run"].id)
        self.assertEqual(outs[0]["task"].version, outs[1]["task"].version)
        for o in outs:
            self.assertEqual(o["run"].state.value, "succeeded")
        again = self.start(op="op-c", wf=wf)  # 同键重放：返回记录结果零新效果
        self.assertEqual((again["run"].id, again["run"].state.value,
                          again["task"].state.value),
                         (outs[0]["run"].id, "succeeded", "dispatched"))
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls)),
                         (1, 1))


class TestResumeCas(_Base):
    """resume CAS（Req: F342）：陈旧版本拒零效果；版本参数 type int。"""

    def test_resume_stale_version_rejected_zero_effects(self):  # Req: F342
        self.new_task()
        wf = self.make_workflow()
        self.sessions.fail = "recoverable"
        with self.assertRaises(RecoverableEffectError):
            self.start(op="op-1", wf=wf)
        before = (len(self.gitx.calls), len(self.sessions.calls))
        with self.assertRaises(ApiError) as cm:  # 陈旧版本 resume 拒
            self.start(ver=1, op="op-1", wf=wf)
        self.assertEqual(cm.exception.code, "version_conflict")
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls)),
                         before)  # 零后续效果
        run = self.store.workflow_runs_all()[0]
        self.assertEqual(run["state"], "waiting")  # run 不受拒影响
        ver = self.tasks.get("pr-root", "root", "ag-t1").version
        out = self.start(ver=ver, op="op-1", wf=wf)  # post-assign 版本续跑
        self.assertEqual(out["run"].state.value, "succeeded")

    def test_expected_version_type_checked(self):  # Req: F342
        self.new_task()
        self.make_workflow()
        for bad in (True, "1", None, 1.0):  # fresh 面：bool/非 int 拒
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as cm:
                    self.start(ver=bad, op="op-bad")
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()
        self.start(op="op-1")  # 成功派发→dispatched
        before = (len(self.gitx.calls), len(self.sessions.calls))
        with self.assertRaises(ApiError) as cm:  # dispatched：拒在类型闸（bool 拒）
            self.start(ver=True, op="op-2", wf=self.wf)
        self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls)),
                         before)  # 零效果


class TestCancelInterlock(_Base):
    """cancel×start 互锁（Req: F342）：同把 per-task 锁——cancel 先提交
    start 锁入口拒零效果；run waiting 时后续 start dispatch_cancel 结算后
    拒；per-effect 复核壳停效果；start 先完成则 cancel 等锁后取消。"""

    def test_cancel_before_start_state_conflict_zero_effects(self):  # Req: F342
        self.new_task()
        self.make_workflow()
        self.tasks.cancel("pr-root", "root", "ag-t1", expected_version=1,
                          operation_id="op-cancel")
        with self.assertRaises(ApiError) as cm:
            self.start(op="op-d1")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual(self.store.workflow_runs_all(), [])
        self.zero_effects()

    def test_cancel_settles_waiting_run_via_next_start(self):  # Req: F342
        self.new_task()
        wf = self.make_workflow()
        self.sessions.fail = "recoverable"
        with self.assertRaises(RecoverableEffectError):
            self.start(op="op-1", wf=wf)
        run_id = self.store.workflow_runs_all()[0]["id"]
        task = self.tasks.get("pr-root", "root", "ag-t1")
        self.tasks.cancel("pr-root", "root", "ag-t1",
                          expected_version=task.version,
                          operation_id="op-cancel")  # cancel 不动 run
        before = (len(self.gitx.calls), len(self.sessions.calls))
        with self.assertRaises(ApiError) as cm:  # 后续 start：先结算后拒
            self.start(ver=task.version, op="op-1", wf=wf)
        self.assertEqual(cm.exception.code, "state_conflict")
        run = self.store.get_workflow_run(run_id)
        self.assertEqual(run["state"], "cancelled")  # 独立 dispatch_cancel 结算
        op = self.store.get_operation("system-agorad", "dispatch_cancel",
                                      f"{run_id}-cancel")
        self.assertIsNotNone(op)
        self.assertEqual(
            json.loads(op.payload)["payload"]["task_id"], "ag-t1")
        with self.assertRaises(ApiError) as cm:  # 同键重试仍 state_conflict
            self.start(ver=task.version, op="op-1", wf=wf)
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertEqual((len(self.gitx.calls), len(self.sessions.calls)),
                         before)  # 取消后零环境/session 效果

    def test_cancel_guard_unit_stops_effects_and_settles(self):  # Req: F342
        self.new_task(state="cancelled")
        wf = self.make_workflow()
        run = self.registry.new_run(WorkflowName.DISPATCH, "ag-t1")
        guard = CancelGuard(self.runner_for(run.id), self.registry,
                            self.store, self.ops, run_id=run.id,
                            task_id="ag-t1", action="dispatch_cancel",
                            clock=lambda: NOW)
        plan = wf._plan_factory(run)
        with self.assertRaises(RunCancelled):
            guard.execute(plan.effects[0])  # effect 前复核即停
        self.zero_effects()  # 取消后零效果
        self.assertEqual(self.store.get_workflow_run(run.id)["state"],
                         "cancelled")
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "dispatch_cancel", f"{run.id}-cancel"))

    def test_start_completes_then_cancel_waits_lock(self):  # Req: F342
        # start 先完成则 cancel 等待后取消：全程一次 session 效果，
        # cancel 提交落在 start 释放 per-task 锁之后
        self.new_task()
        wf = self.make_workflow()
        gate, started = threading.Event(), threading.Event()
        orig = self.sessions.create
        box = {}

        def slow_create(env, boot, model, harness):
            started.set()
            gate.wait(timeout=10)
            return orig(env, boot, model, harness)

        self.sessions.create = slow_create

        def work():
            box["start"] = self.start(op="op-s", wf=wf)

        t = threading.Thread(target=work)
        t.start()
        self.assertTrue(started.wait(timeout=10))
        task = self.tasks.get("pr-root", "root", "ag-t1")
        box["cancel"] = self.tasks.cancel(  # 阻塞等 per-task 锁
            "pr-root", "root", "ag-t1", expected_version=task.version,
            operation_id="op-cancel")
        gate.set()
        t.join(timeout=10)
        self.assertFalse(t.is_alive(), "死锁")
        self.assertEqual(box["start"]["task"].state.value, "dispatched")
        self.assertEqual(box["cancel"].state.value, "cancelled")
        self.assertEqual(len(self.sessions.calls), 1)  # 取消后零新效果
        self.assertEqual(len(self.identity.binds), 1)


class TestBindGateUnit(_Base):
    """bind 换绑闸（sessions.alive 注入）单元面：目标 alive／旧不 alive／
    sessions=None 拒 state_conflict（access 本地错误类）。"""

    def _exec(self, sessions, identity, run_id="wr-1"):
        runner = self.runner_for(run_id, sessions=sessions, identity=identity)
        runner._chain = {"create_session": {"sid": "sess-new"},
                         "issue_identity": {"pointer_file": "/ptr/new"}}
        return runner.execute(
            Effect("bind", {"task_id": "ag-t1",
                            "worker_principal_id": WORKER},
                   audit={"idx": 4}))

    def _exec_raw(self, sessions, identity, run_id="wr-1"):
        """sessions 显式传 None（runner_for 的 None＝用缺省替身）。"""
        runner = DispatchEffectRunner(
            self.gitx, sessions, identity, self.ops, self.store,
            run_id=run_id, step="start", attempt=1, task_id="ag-t1",
            clock=lambda: NOW)
        runner._chain = {"create_session": {"sid": "sess-new"},
                         "issue_identity": {"pointer_file": "/ptr/new"}}
        return runner.execute(
            Effect("bind", {"task_id": "ag-t1",
                            "worker_principal_id": WORKER},
                   audit={"idx": 4}))

    def test_sessions_none_rebind_rejected_state_conflict(self):  # Req: F341
        ident = FakeIdentity()
        ident.current[WORKER] = "sess-old"  # 换绑面
        with self.assertRaises(UnrecoverableEffectError) as cm:
            self._exec_raw(None, ident)  # 真 None 网关（runner_for None＝缺省）
        self.assertEqual(cm.exception.code, "state_conflict")

    def test_old_alive_takeover_then_reject_on_delete_disease(self):  # Req: F430
        # 有意翻转（F341 原语义＝旧 alive 即拒）：删除即查不到→接管放行；
        # 删除病（terminate 后仍查得到）才沿用永久拒（禁永久等待环保留）。
        sessions, ident = FakeSessions(), FakeIdentity()
        ident.current[WORKER] = "sess-old"
        sessions.alive_map["sess-old"] = True
        out = self._exec(sessions, ident)  # 接管成功：新绑定成立
        self.assertEqual(out["result"]["session_id"], "sess-new")
        self.assertEqual(sessions.calls, [("terminate", "sess-old")])
        self.assertFalse(sessions.alive_map["sess-old"])
        sessions2, ident2 = FakeSessions(), FakeIdentity()
        ident2.current[WORKER] = "sess-old"
        sessions2.alive_map["sess-old"] = True
        sessions2.terminate_fails = True
        with self.assertRaises(UnrecoverableEffectError) as cm:
            self._exec(sessions2, ident2, run_id="wr-2")
        self.assertEqual(cm.exception.code, "state_conflict")
        sessions2.alive_map["sess-old"] = False  # 旧已死：换绑放行
        out2 = self._exec(sessions2, ident2, run_id="wr-3")  # 新 run 位防 probe 撞
        self.assertEqual(out2["result"]["session_id"], "sess-new")

    def test_target_not_alive_recoverable(self):  # Req: F341
        # 换绑面才探活（首绑零探活，同 IdentityService._liveness_gate）
        sessions, ident = FakeSessions(), FakeIdentity()
        ident.current[WORKER] = "sess-old"
        sessions.alive_map["sess-old"] = False  # 旧已死：进入目标探活
        sessions.alive_map["sess-new"] = False  # 目标不 alive→可等：recoverable
        with self.assertRaises(RecoverableEffectError):
            self._exec(sessions, ident)

    def test_runner_satisfies_effect_runner_protocol(self):  # Req: F341
        self.assertIsInstance(self.runner_for("wr-1"), EffectRunner)


if __name__ == "__main__":
    unittest.main()
