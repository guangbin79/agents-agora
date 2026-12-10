"""Req: F279 — worker 席位唯一且可恢复（opencode 重启复活 × 换牌回席）。

断言清单（任务页 ag-fd1288，逐条机械判定）：
a. 判死时 worker 会话已现恢复活动（record updated 新鲜）⇒ 不重建、
   worker_sid 不变、worker_gen 认回当前世代＋worker_revived 审计。
b. 血统旧持牌会话仍活（宿主重启复活形）⇒ 注入停手提示＋
   worker_ghost_stopped 审计，账本 worker_sid 保持唯一；二轮不重复注入。
c. 任务在验证门（done）时多余会话同样被停手。
d. 调用方在 worker 牌血统内且持换牌所得 dispatcher 牌 ⇒ bind_worker 改绑
   成功、其 dispatcher 牌被吊销、落 worker_rebound 审计。
e. 调用方不在血统内且持牌 ⇒ 仍拒绑，零改写。
f. 既有 bind_worker/bind_dispatcher 守卫不回归（在 test_v3_health_auth
   TestBindWorker/TestBindDispatcher 全数在案，验收命令整文件跑）。
g. 记录不在／残 record 陈旧（真死不复活）的会话仍按现状被重建
   （reinjected 审计＋worker_sid 换新＋世代落行）。
"""
import unittest

from agorad.authsvc import AuthService
from agorad.compose import Recover
from agorad.domain import Credential, Task, VerifySpec
from agorad.gitstore import GitStore
from agorad.healthsvc import HealthService
from agorad.messaging import MessagingService
from agorad.tasksvc import TaskService
from tests import v3_harness as harness

DISPATCHER, WORKER, GHOST, OTHER = ("ses-d1", "ses-ow1", "ses-ghost1",
                                    "ses-other1")
MIN = 60_000


class OcStub:
    """oc 桩：世代＋判死探针＋session/alive。record 在＝宿主重启后残记录
    （updated 新鲜＝复活活动形；陈旧＝F231 懒加载假象形）。"""

    def __init__(self, gen="g1"):
        self.gen = gen
        self.sessions = {}   # sid -> record | 不在（真死）
        self.created = []    # (sid, env, boot)
        self.injects = []    # (sid, text)

    def generation(self):
        return self.gen

    def confirmed_dead(self, harness, worker_gen=None, env_dir=None):
        return bool(self.gen) and bool(worker_gen) and self.gen != worker_gen

    def session(self, sid):
        return self.sessions.get(sid)

    def alive(self, sid):
        return self.sessions.get(sid) is not None

    def create(self, env, boot, title=None, model=None, harness=None):
        sid = f"ses-w{len(self.created) + 1}"
        self.created.append((sid, env, boot))
        return sid

    def inject(self, sid, text):
        self.injects.append((sid, text))
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True


class FakeClock:
    def __init__(self, ms=1_000_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.messaging = MessagingService(self.storage, self.oc,
                                          home=str(self.home.path),
                                          clock=self.clock)
        self.auth = AuthService(self.storage, home=str(self.home.path),
                                clock=self.clock, oc=self.oc)
        self.health = HealthService(
            self.storage, self.oc, self.messaging, clock=self.clock,
            recover=self.recover(), tasks=self.tasksvc(), emailer=None,
            gitx=self._gitx_stub())

    def tasksvc(self):
        return TaskService(self.storage, self._gitx_stub(), self.oc,
                           messaging=self.messaging,
                           home=str(self.home.path), clock=self.clock)

    def recover(self):
        return Recover(self.storage, self.oc, self._gitx_stub(), self.auth,
                       self.messaging, home=str(self.home.path),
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
        row = dict(id=tid, state="running", title=tid, goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   chain_depth=1, created_ms=self.clock.ms,
                   updated_ms=self.clock.ms,
                   env_dir=f"/tmp/envs/{tid}",
                   worker_sid=WORKER, worker_gen="g1",
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        row.update(over)
        with self.storage.uow():
            self.storage.upsert_task(Task(**row))
        return tid

    def put_cred(self, sid, token, task_id=None, lineage=()):
        self.home.write_credential(task_id or sid, token)
        with self.storage.uow():
            self.storage.put_credential(Credential(
                sid=sid, token=token, task_id=task_id, lineage=lineage,
                created_ms=self.clock.ms))

    def events(self, tid, name):
        return [e for e in self.storage.events_for_task(tid)
                if e.event == name]


class TestRevival(_Base):  # 断言 a/g
    def test_a_revived_session_recognized_not_rebuilt(self):  # Req: F279
        """判死证据（世代失配）与复活活动（record 新鲜）并存＝原会话已被
        宿主恢复：不重建，worker_sid 不变，行世代认回当前世代。"""
        tid = self.seed("ag-a1")
        self.put_cred(WORKER, "seat-token", task_id=tid)
        self.oc.gen = "g2"
        self.oc.sessions[WORKER] = {"time": {"created": 1,
                                             "updated": self.clock.ms - MIN,
                                             "idle": 0}}
        self.health.tick()
        self.assertEqual(self.oc.created, [])  # 不重建
        t = self.storage.get_task(tid)
        self.assertEqual(t.worker_sid, WORKER)  # 席位未动
        self.assertEqual(t.worker_gen, "g2")  # 世代认回（快道不再逐轮误判）
        revived = self.events(tid, "worker_revived")
        self.assertEqual(len(revived), 1)
        self.assertEqual(revived[0].detail.get("worker"), WORKER)
        self.assertEqual(self.events(tid, "reinjected"), [])

    def test_g_gone_session_still_rebuilt(self):  # Req: F279
        """记录不在（真死不复活）＝现状口径：照常重建。"""
        tid = self.seed("ag-g1")
        self.put_cred(WORKER, "seat-token", task_id=tid)
        self.oc.gen = "g2"  # sessions 无 WORKER：记录不在
        self.health.tick()
        self.assertEqual(len(self.oc.created), 1)
        t = self.storage.get_task(tid)
        self.assertEqual(t.worker_sid, self.oc.created[0][0])
        self.assertEqual(t.worker_gen, "g2")
        self.assertEqual(len(self.events(tid, "reinjected")), 1)

    def test_g_stale_record_illusion_still_rebuilt(self):  # Req: F279
        """残 record 陈旧（F231 懒加载假象，无复活活动）＝现状口径：照常
        重建（宽窗只让「有复活活动」的会话免于替换）。"""
        tid = self.seed("ag-g2")
        self.put_cred(WORKER, "seat-token", task_id=tid)
        self.oc.gen = "g2"
        self.oc.sessions[WORKER] = {"time": {"created": 1, "updated": 999,
                                             "idle": 0}}
        self.health.tick()
        self.assertEqual(len(self.oc.created), 1)
        self.assertNotEqual(self.storage.get_task(tid).worker_sid, WORKER)
        self.assertEqual(self.events(tid, "worker_revived"), [])


class TestGhostStop(_Base):  # 断言 b/c
    def _two_sessions(self, tid, state="running"):
        self.oc.gen = "g2"  # 同世代：判死车道静默（本组只测 ghost 停手面）
        self.seed(tid, state=state, worker_gen="g2")
        self.put_cred(WORKER, "seat-token", task_id=tid, lineage=(GHOST,))
        for sid in (WORKER, GHOST):  # 两会话都活在宿主（复活形）
            self.oc.sessions[sid] = {"time": {"created": 1, "updated": 1,
                                              "idle": 2}}
        return tid

    def test_b_ghost_told_ledger_unique(self):  # Req: F279
        tid = self._two_sessions("ag-b1")
        self.health.tick()
        self.assertEqual([s for s, _ in self.oc.injects], [GHOST])
        self.assertIn("停手", self.oc.injects[0][1])
        self.assertIn("不要报完工", self.oc.injects[0][1])
        stopped = self.events(tid, "worker_ghost_stopped")
        self.assertEqual(len(stopped), 1)
        self.assertEqual(stopped[0].detail.get("ghost"), GHOST)
        self.assertEqual(stopped[0].detail.get("worker"), WORKER)
        self.assertEqual(self.storage.get_task(tid).worker_sid, WORKER)
        self.health.tick()  # 边沿册：二轮不重复注入
        self.assertEqual(len(self.oc.injects), 1)

    def test_c_ghost_told_at_verify_gate(self):  # Req: F279
        tid = self._two_sessions("ag-c1", state="done")  # 已报完工进验证门
        self.health.tick()
        self.assertEqual([s for s, _ in self.oc.injects], [GHOST])
        self.assertEqual(len(self.events(tid, "worker_ghost_stopped")), 1)
        self.assertEqual(self.storage.get_task(tid).worker_sid, WORKER)


class TestSeatReclaim(_Base):  # 断言 d/e/f
    def test_d_lineage_caller_reclaims_seat(self):  # Req: F279
        tid = self.seed("ag-d1", worker_gen="g2")
        self.put_cred(WORKER, "seat-token", task_id=tid, lineage=(GHOST,))
        self.put_cred(GHOST, "ghost-token")  # 换牌所得 dispatcher 牌
        self.assertEqual(self.auth.bind_worker(WORKER, GHOST), GHOST)
        t = self.storage.get_task(tid)
        self.assertEqual(t.worker_sid, GHOST)
        self.assertIsNone(self.storage.get_credential(WORKER))  # 席牌已迁
        rebound = self.events(tid, "worker_rebound")
        self.assertTrue(any(
            e.detail.get("from") == WORKER and e.detail.get("to") == GHOST
            for e in rebound))

    def test_d_exchanged_badge_revoked(self):  # Req: F279
        tid = self.seed("ag-d2", worker_gen="g2")
        self.put_cred(WORKER, "seat-token", task_id=tid, lineage=(GHOST,))
        self.put_cred(GHOST, "ghost-token")
        self.auth.bind_worker(WORKER, GHOST)
        self.assertNotEqual(self.storage.get_credential(GHOST).token,
                            "ghost-token")  # 旧 dispatcher 牌已吊销
        self.assertEqual(  # GHOST 名下唯一牌＝席位牌
            self.storage.get_credential(GHOST).token, "seat-token")

    def test_e_out_of_lineage_holder_rejected_zero_write(self):  # Req: F279
        tid = self.seed("ag-e1", worker_gen="g2")
        self.put_cred(WORKER, "seat-token", task_id=tid)  # OTHER 不在血统
        self.put_cred(OTHER, "other-token")
        self.assertEqual(self.auth.bind_worker(WORKER, OTHER), WORKER)
        self.assertEqual(self.storage.get_task(tid).worker_sid, WORKER)
        self.assertEqual(self.storage.get_credential(WORKER).token,
                         "seat-token")  # 零改写
        self.assertEqual(self.storage.get_credential(OTHER).token,
                         "other-token")
        self.assertEqual(self.events(tid, "worker_rebound"), [])

    def test_e_lineage_absent_seat_rejected(self):  # Req: F279
        """席位凭据不在册（异常态）＝血统不可证：持牌 caller 照旧拒绑。"""
        tid = self.seed("ag-e2", worker_gen="g2")
        self.put_cred(GHOST, "ghost-token")  # 只有 caller 牌，无席牌
        self.assertEqual(self.auth.bind_worker(WORKER, GHOST), WORKER)
        self.assertEqual(self.storage.get_task(tid).worker_sid, WORKER)
        self.assertEqual(self.storage.get_credential(GHOST).token,
                         "ghost-token")


if __name__ == "__main__":
    unittest.main()
