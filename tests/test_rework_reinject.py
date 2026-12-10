"""Req: F265 — 续修态（verify_failed/reopened）死会话自动重建续作。

断言清单（任务页 ag-ff0a49，逐条机械判定）：
a. verify_failed 任务、worker 会话已死（探活桩返回死）⇒ tick 后
   oc.create 被调、worker_sid 改绑新会话、状态仍 verify_failed、
   落 reinjected 审计。
b. reopened 同上。
c. 会话仍活的 verify_failed 任务零重建（「续修中勿扰」语义不变）。
d. oc 不可达 ⇒ 本轮免判、零动作。
e. 重建 BOOT 文本含状态名与 check_mail 提示。
f. done、blocked、todo 与终态任务的死会话仍不重建。
g. Recover._REINJECTABLE 与 health 的可重建集是同一个常量对象（漂移守卫）。
"""
import unittest

from agorad import domain, healthsvc
from agorad.authsvc import AuthService
from agorad.compose import Recover
from agorad.domain import Task, VerifySpec
from agorad.gitstore import GitStore
from agorad.healthsvc import HealthService
from agorad.messaging import MessagingService
from agorad.tasksvc import TaskService
from tests import v3_harness as harness

DISPATCHER, WORKER = "ses-d1", "ses-ow1"


class OcStub:
    """oc 桩：sessions[sid]=None＝死（探活返回死）；create/alive 可记录。"""

    def __init__(self, gen="g1"):
        self.gen = gen
        self.sessions = {}   # sid -> dict | None(死)
        self.created = []    # (sid, env, boot)
        self.injects = []

    def generation(self):
        return self.gen

    def alive(self, sid):
        return self.sessions.get(sid) is not None

    def create(self, env, boot, title=None, model=None, harness=None):
        sid = f"ses-w{len(self.created) + 1}"
        self.created.append((sid, env, boot))
        self.sessions[sid] = {"time": {"created": 1, "updated": 1, "idle": 0}}
        return sid

    def session(self, sid):
        return self.sessions.get(sid)

    def inject(self, sid, text, model=None):
        self.injects.append((sid, text))
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True

    def terminate(self, sid):
        return False

    def messages(self, sid):
        return []


class DownOc(OcStub):
    """oc 不可达形：session/alive 一律抛（≠会话死，本轮免判）。"""

    def session(self, sid):
        raise RuntimeError("oc down")

    def alive(self, sid):
        raise RuntimeError("oc down")


class RecoverStub:
    """reinject 决策桩：记录调用；result 可预置 True/None/False。"""

    def __init__(self, result=True):
        self.result, self.calls = result, []

    def reinject(self, tid, expect_wsid=None):
        self.calls.append((tid, expect_wsid))
        return self.result


class FakeClock:
    def __init__(self, ms=1_000_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = (harness.FaultInjector()
                         .register("uow").register("dispatch")
                         .register("write-object").register("write-tree")
                         .register("commit-tree").register("update-ref")
                         .register("memory-publish"))
        self.storage = GitStore(self.home.state, injector=self.injector)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.messaging = MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, injector=self.injector)
        self.tasksvc = TaskService(
            self.storage, self._gitx_stub(), self.oc,
            messaging=self.messaging, home=str(self.home.path),
            clock=self.clock)

    @staticmethod
    def _gitx_stub():
        class _G:
            def env_on_disk(self, env):
                return True

            def head(self, env, branch=None):
                return "b" * 40
        return _G()

    def seed(self, tid, **over):
        row = dict(id=tid, state="todo", title=tid, goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   chain_depth=1, created_ms=self.clock.ms,
                   updated_ms=self.clock.ms,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        row.update(over)
        with self.storage.uow():
            self.storage.upsert_task(Task(**row))
        return tid

    def real_recover(self):
        auth = AuthService(self.storage, home=str(self.home.path),
                           clock=self.clock, oc=self.oc)
        return Recover(self.storage, self.oc, self._gitx_stub(), auth,
                       self.messaging, home=str(self.home.path),
                       clock=self.clock)

    def health_with(self, oc=None, recover=None):
        return HealthService(
            self.storage, oc or self.oc, self.messaging, clock=self.clock,
            recover=recover, tasks=self.tasksvc, emailer=None, gitx=None)

    def events(self, tid, name):
        return [e for e in self.storage.events_for_task(tid)
                if e.event == name]

    def escalate_kinds(self, tid):
        return [e.detail.get("kind") for e in
                self.storage.events_for_task(tid) if e.event == "escalate"]

    def dead_rework_task(self, tid, state):
        """断言 a/b 公共铺垫：续修态任务＋死 worker 会话（探活桩返回死）。"""
        self.seed(tid, state=state, worker_sid=WORKER,
                  env_dir=f"/tmp/envs/{tid}")
        self.oc.sessions[WORKER] = None
        return tid


class TestReworkRebuild(_Base):  # 断言 a/b/e
    def _tick_and_pin(self, tid, state):
        self.health_with(recover=self.real_recover()).tick()
        t = self.storage.get_task(tid)
        self.assertEqual(len(self.oc.created), 1)  # oc.create 被调
        self.assertEqual(t.worker_sid, self.oc.created[0][0])  # 改绑新会话
        self.assertNotEqual(t.worker_sid, WORKER)
        self.assertEqual(t.state, state)  # 状态不迁移
        self.assertEqual(len(self.events(tid, "reinjected")), 1)  # 审计落行
        self.assertEqual(self.escalate_kinds(tid), [])  # 自愈零拍人

    def test_a_verify_failed_dead_session_rebuilt_in_place(self):  # Req: F265
        self._tick_and_pin(self.dead_rework_task("ag-a1", "verify_failed"),
                           "verify_failed")

    def test_b_reopened_dead_session_rebuilt_in_place(self):  # Req: F265
        self._tick_and_pin(self.dead_rework_task("ag-b1", "reopened"),
                           "reopened")

    def test_e_boot_names_state_and_check_mail_hint(self):  # Req: F265
        tid = self.dead_rework_task("ag-e1", "verify_failed")
        self.health_with(recover=self.real_recover()).tick()
        boot = self.oc.created[0][2]
        self.assertIn("verify_failed", boot)  # 说明当前状态
        self.assertIn("check_mail", boot)  # 提示补拉验证输出
        self.assertIn("补拉验证输出", boot)


class TestReworkUntouched(_Base):  # 断言 c/d/f
    def test_c_alive_verify_failed_zero_rebuild(self):  # Req: F265
        tid = self.seed("ag-c1", state="verify_failed", worker_sid=WORKER,
                        env_dir="/tmp/envs/ag-c1")
        self.oc.sessions[WORKER] = {"time": {"updated": 999, "idle": 0}}
        self.health_with(recover=self.real_recover()).tick()
        self.assertEqual(self.oc.created, [])  # 零重建
        self.assertEqual(self.storage.get_task(tid).worker_sid, WORKER)
        self.assertEqual(self.events(tid, "reinjected"), [])

    def test_d_oc_down_round_wholly_exempt(self):  # Req: F265
        tid = self.seed("ag-d1", state="verify_failed", worker_sid=WORKER,
                        env_dir="/tmp/envs/ag-d1")
        stub = RecoverStub(True)
        self.health_with(oc=DownOc(), recover=stub).tick()
        self.assertEqual(stub.calls, [])  # 决策未被咨询（免判）
        self.assertEqual(self.storage.get_task(tid).state, "verify_failed")

    def test_f_non_rebuildable_dead_sessions_untouched(self):  # Req: F265
        states = ["done", "blocked", "todo", "cancelled", "closed"]
        for i, st in enumerate(states):
            self.seed(f"ag-f{i}", state=st, worker_sid=f"ses-old{i}",
                      env_dir=f"/tmp/envs/ag-f{i}")
            self.oc.sessions[f"ses-old{i}"] = None
        self.health_with(recover=self.real_recover()).tick()
        self.assertEqual(self.oc.created, [])  # 死会话仍不重建
        for i, st in enumerate(states):
            tid = f"ag-f{i}"
            self.assertEqual(self.storage.get_task(tid).state, st)
            self.assertEqual(self.events(tid, "reinjected"), [])


class TestDriftGuard(unittest.TestCase):  # 断言 g
    def test_g_rebuildable_set_is_single_constant(self):  # Req: F265
        self.assertIs(Recover._REINJECTABLE, domain.REBUILDABLE_TASK_STATES)
        self.assertIs(healthsvc.REBUILDABLE_TASK_STATES,
                      domain.REBUILDABLE_TASK_STATES)


if __name__ == "__main__":
    unittest.main()
