"""ag-6b38507f — workdir 锚定：D1 wire/D2 宿主/D3 派发 cwd＋boot/D4 缺失拒＋回收/D5 门 verify cwd/D6 无锚不变（并入 D3）/D7 reinject/D8 探针缓存键（桩沿 test_v3_task_service）；ag-6b385e08 I1 集成相 verify cwd 锚定。"""
import shutil
import unittest
from pathlib import Path

from agorad import contracts, httpface
from agorad.authsvc import AuthService
from agorad.compose import Recover
from agorad.domain import Task, VerifySpec
from agorad.gateverify import GateVerifyService
from agorad.gitstore import GitStore
from agorad.messaging import MessagingService
from agorad.tasksvc import TaskService
from tests import v3_harness as harness
from tests.test_boot_process_scope import _HeadGitx
from tests.test_v3_task_service import (DISPATCHER, FakeClock, GitxStub,
                                        OcStub, make_task_spec)

WD = "src/foo"


def _seed(storage, tid, **over):
    row = {"id": tid, "project_dir": "/repo", "target_branch": "v3-runtime",
           "dispatcher_sid": DISPATCHER, "root_sid": DISPATCHER,
           "env_dir": f"/tmp/envs/{tid}", "verify": VerifySpec(
               cmd="true", state="registered", registered_by=DISPATCHER,
               registered_at_ms=1), **over}
    with storage.uow():
        storage.upsert_task(Task(**row))


class _IntegrationGitx(GitxStub):  # I1 桩面：基桩缺集成相三法
    def build_integration(self, target, integration, branch):
        self.calls.append(("build_integration", integration, branch))

    def merge_ff(self, env, integration):
        return "ok"

    def remove_integration(self, integration, target):
        self.calls.append(("remove_integration", integration))


class TestWorkdirAnchor(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock, self.gitx, self.oc = FakeClock(), GitxStub(), OcStub()
        self.probe_calls = []
        probe = lambda e, c, timeout=None: self.probe_calls.append(e) or ("red", "RED")
        self.svc = TaskService(self.storage, self.gitx, self.oc, home=str(self.home.path), clock=self.clock, base_probe=probe)

    def mk(self, **over):
        return self.svc.create(DISPATCHER, "dispatcher", make_task_spec(**over))

    def mkdir(self, tid, rel=WD):
        (Path(f"/tmp/envs/{tid}") / rel).mkdir(parents=True)
        self.addCleanup(shutil.rmtree, f"/tmp/envs/{tid}", ignore_errors=True)

    def test_d1_wire_validation(self):
        f = lambda wd: contracts.validate_task_create({"goal": "g", "execution": {"workdir": wd}})["execution"]["workdir"]
        for bad in ("/abs", "a/../b", "src\\foo"):
            with self.assertRaises(contracts.ContractError) as cm:
                contracts.validate_task_create({"goal": "g", "execution": {"workdir": bad}})
            self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(f("src/foo/"), "src/foo")  # 剥尾斜杠
        for empty in ("", "  ", None):  # 空/None→None
            self.assertIsNone(f(empty))

    def test_d2_container_host_reject(self):  # D2
        for host in ("dsh", "pi"):
            with self.assertRaises(contracts.ContractError) as cm:
                self.svc.create(DISPATCHER, "dispatcher", make_task_spec(
                    execution={"harness": host, "workdir": WD}))
            self.assertEqual(cm.exception.code, "invalid_argument")

    def test_workdir_dispatch_cwd_anchor(self):  # D3＋D6（无锚行为面不变）
        tid = self.mk(execution={"workdir": WD}, verify={"cmd": "true"})
        self.mkdir(tid)
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        _, cwd, _, _ = self.oc.created[-1]
        self.assertEqual(cwd, f"/tmp/envs/{tid}/{WD}")  # worker cwd＝env/<workdir>
        self.assertIn("工作锚: src/foo", self.oc.boots[-1])  # boot 锚行
        t6 = self.mk(verify={"cmd": "true"})  # D6：无锚任务 cwd＝env 根、boot 无锚行
        self.svc.dispatch(t6, DISPATCHER, "dispatcher")
        self.assertEqual(self.oc.created[-1][1], f"/tmp/envs/{t6}")
        self.assertNotIn("工作锚", self.oc.boots[-1])

    def test_workdir_missing_reject(self):  # D4
        tid = self.mk(execution={"workdir": WD}, verify={"cmd": "true"})
        with self.assertRaises(contracts.ContractError) as cm:
            self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertIn("workdir", cm.exception.message)  # 拒因含 workdir
        self.assertIn(("remove_env", f"/tmp/envs/{tid}"), self.gitx.calls)  # env 回收

    def test_workdir_probe_cache_key(self):  # D8
        mk3 = [(self.mk(execution={"workdir": w}, verify={"cmd": "pytest -q"}), w)
               for w in (WD, WD, "src/bar")]
        for tid, w in mk3:
            self.mkdir(tid, w)
            self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe_calls,  # 第二张同锚键命中缓存不重跑
                         [f"/tmp/envs/{mk3[0][0]}/{WD}", f"/tmp/envs/{mk3[2][0]}/src/bar"])
        self.assertEqual(httpface.task_row(
            self.storage.get_task(mk3[0][0]))["workdir"], WD)  # 投影恒在键

    def test_d5_gate_verify_cwd(self):  # D5
        _seed(self.storage, "t5", state="done", env_base="e" * 40,
              workdir="src/sub", verify_base_exempt=True)
        rec = []
        gate = GateVerifyService(self.storage, self.gitx,
                                 lambda env, cmd, **kw: rec.append(env) or (1, "boom"),
                                 messaging=MessagingService(self.storage, self.oc, home=str(self.home.path), clock=self.clock),
                                 anchors=lambda env: {"head": "c" * 40, "base": "e" * 40, "clean": True},
                                 home=str(self.home.path), clock=self.clock)
        gate._run("t5", self.storage.get_task("t5"))
        self.assertEqual(rec, ["/tmp/envs/t5/src/sub"])  # verify cwd 共面

    def test_d7_reinject_second_create_anchor(self):  # D7
        _seed(self.storage, "t7", state="dispatched", worker_sid="ses-old",
              workdir="src/deep")
        auth = AuthService(self.storage, home=str(self.home.path), clock=self.clock, oc=self.oc)
        recover = Recover(self.storage, self.oc, _HeadGitx(), auth,
                          MessagingService(self.storage, self.oc, home=str(self.home.path), clock=self.clock),
                          home=str(self.home.path), clock=self.clock)
        self.assertTrue(recover.reinject("t7"))
        cwd, boot = self.oc.created[-1][1], self.oc.boots[-1]
        self.assertEqual(cwd, "/tmp/envs/t7/src/deep")  # 第二建会话点同锚
        self.assertIn("工作锚: src/deep", boot)

    def test_integration_verify_workdir_cwd(self):  # I1（ag-6b385e08）
        gitx = _IntegrationGitx()
        _seed(self.storage, "ti", state="done", env_base="e" * 40,
              workdir="src/sub", commit="c" * 40, verify_base_exempt=True)
        rec = []

        def run(env, cmd, **kw):  # env 相绿放行→集成相红短路落账链
            rec.append(env)
            return (0, "ok") if len(rec) == 1 else (1, "boom")

        gate = GateVerifyService(self.storage, gitx, run,
                                 messaging=MessagingService(self.storage, self.oc, home=str(self.home.path), clock=self.clock),
                                 anchors=lambda env: {"head": "c" * 40, "base": "e" * 40, "clean": True},
                                 home=str(self.home.path), clock=self.clock)
        outcome = gate._run("ti", self.storage.get_task("ti"))
        self.assertEqual(rec, ["/tmp/envs/ti/src/sub",  # env 相（D5 同面）
                               "/tmp/envs/ti__gate/src/sub"])  # 集成相＝__gate 树/<workdir>
        self.assertEqual(outcome, "reopened")  # 集成相红路由＝真到达集成段
        self.assertIn(("remove_integration", "/tmp/envs/ti__gate"), gitx.calls)
