""" — v4 容器宿主面装配测试：路由器双容器面缺省构造（显式 None＝
面缺席缝）；dsh/pi create 到容器面、opencode 仍到 oc；面/容器缺席派发
run failed＋blocked 可再派发＋零残迹；回收先 terminate 后 remove
（opencode 不触 terminate）；V4Stack 无 close/stop 收口面。
"""
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from agorad.access.dsh import Dsh
from agorad.access.effect_runner import UnrecoverableEffectError
from agorad.access.pi import Pi
from agorad.compose_v4 import ROOT_PRINCIPAL_ID, V4Stack, _Spawns
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness
from tests.v4.test_compose_v4 import FakeFace, FakeGitx, FakeHost


class _Stub:
    """容器适配器替身（dsh/pi 同形）：create/terminate_env 记账。"""

    def __init__(self, order):
        self.order = order  # 与 gitx.remove_env 共享的时序账
        self.created = []
        self.terminated = []

    def create(self, env, boot, title=None, model=None):
        self.created.append((env, boot, model))
        return f"sess-{id(self)}-{len(self.created)}"  # 唯一 sid（占用闸）

    def terminate_env(self, env_dir):
        self.terminated.append(env_dir)
        self.order.append(("terminate", env_dir))
        return True


class _Gitx(FakeGitx):
    """build_env 落真目录＋head/remove_env 记账（回收时序断言）。"""

    def __init__(self, root):
        super().__init__()
        self.root = pathlib.Path(root)
        self.order = []

    def build_env(self, project_dir, tid, branch=None):
        env = self.root / f"env__wt-{tid}"
        env.mkdir(parents=True, exist_ok=True)
        self.envs.append((project_dir, tid))
        return str(env)

    def head(self, env):
        return "9" * 40

    def remove_env(self, env):
        self.order.append(("remove", env))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.face, self.host = FakeFace(), FakeHost()

    def make_stack(self, gitx=None, **kw):
        with mock.patch.dict(os.environ):
            os.environ.pop("AGORA_GATE_MAX_CONCURRENT", None)
            stack = V4Stack(self.home.path, host=self.host, oc=self.face,
                            gitx=gitx or _Gitx(self.home.path), **kw)
        stack.start()
        return stack

    def new_task(self, stack, harness_=None, tag="t"):
        proj = pathlib.Path(self.home.path, f"proj-{tag}")
        proj.mkdir(exist_ok=True)
        execution = {"project_dir": str(proj), "harness": harness_}
        t = stack.tasks.create(
            ROOT_PRINCIPAL_ID, "root",
            TaskCreateSpec(goal="g", title="T", execution=execution),
            f"op-create-{tag}")
        return stack.store.get_task_v4(t.id)

    def dispatch(self, stack, row, op):
        return stack.dispatch.start(row["id"], ROOT_PRINCIPAL_ID, "root",
                                    expected_version=row["version"],
                                    operation_id=op)

    def run_state(self, stack, tid):
        return next(r["state"] for r in stack.store.workflow_runs_all()
                    if r["task_id"] == tid and r["name"] == "dispatch")

    def assert_failed_blocked(self, stack, tid):  # 契约3 全要素
        self.assertEqual(self.run_state(stack, tid), "failed")
        row = stack.store.get_task_v4(tid)
        self.assertEqual(row["state"], "blocked")
        pid = f"pr-worker-{tid}"
        self.assertEqual((stack.identity.current_session(pid),
                          stack.store.get_session_binding(pid)),
                         (None, None))
        self.assertFalse([c for c in stack.store.credentials_v4_all()
                          if c.principal_id == pid])
        with self.assertRaises(UnrecoverableEffectError):  # 非 state_conflict
            self.dispatch(stack, row, f"op-re-{tid}")


class TestWiring(_Base):
    def test_faces_wired_and_no_lifecycle(self):  # Req: F411
        stack = self.make_stack()
        self.assertIsInstance(stack.dsh, Dsh)
        self.assertIsInstance(stack.pi, Pi)
        router = stack.sessions._inner._face._face
        self.assertIs(router._dsh, stack.dsh)
        self.assertIs(router._pi, stack.pi)
        self.assertFalse(hasattr(V4Stack, "close"))  # 契约2 fallback：
        self.assertFalse(hasattr(V4Stack, "stop"))   # V4Stack 无收口面

    def test_container_to_face_opencode_to_oc(self):  # Req: F411
        order = []
        dsh, pi = _Stub(order), _Stub(order)
        stack = self.make_stack(dsh=dsh, pi=pi)
        for h, stub in (("dsh", dsh), ("pi", pi)):
            row = self.new_task(stack, h, tag=h)
            self.dispatch(stack, row, f"op-{h}")
            self.assertEqual(self.run_state(stack, row["id"]), "succeeded")
            self.assertEqual(len(stub.created), 1)  # create 到容器面
        row = self.new_task(stack, tag="oc")  # 缺省 harness=opencode
        self.dispatch(stack, row, "op-oc")
        self.assertEqual(self.run_state(stack, row["id"]), "succeeded")
        self.assertEqual((len(dsh.created), len(pi.created)), (1, 1))
        self.assertEqual(len(self.face.calls), 1)  # opencode 仍到 oc

    def test_absent_faces_settle_failed(self):  # Req: F411——契约3
        svc = pathlib.Path(self.home.path, ".agora", "service.json")
        svc.parent.mkdir(parents=True, exist_ok=True)
        svc.write_text("{}")  # worker_home.prepare 每次重拷的源
        boom = mock.Mock(side_effect=OSError(2, "docker missing"))
        cases = (("dsh", {"dsh": None}, "未配置"),
                 ("pi", {"pi": None}, "未配置"),
                 ("dsh", {"dsh": Dsh(home=self.home.path, spawn=boom)},
                  "拉起失败"))
        with mock.patch.dict(os.environ):
            os.environ["GLM_API_KEY"] = "k"
            os.environ["AGORA_DSH_DOCKER"] = "/nonexistent-docker"
            for h, kw, msg in cases:
                with self.subTest(face=h):
                    self._absent(self.make_stack(**kw), h, msg)

    def _absent(self, stack, h, msg):
        row = self.new_task(stack, h, tag=h)
        with self.assertRaises(UnrecoverableEffectError) as cm:
            self.dispatch(stack, row, f"op-{h}")
        self.assertIn(msg, str(cm.exception))  # 适配器自有错文
        self.assert_failed_blocked(stack, row["id"])

    def test_slow_face_join_timeout_settles_failed(self):  # Req: F411——W-1
        # 慢失败（create 越 _OffGuard join 预算抛 RuntimeError）也收口：
        # Dsh.create 固有超时链 225s>180s，裸穿遗留 waiting in-flight run。
        import time

        def slow(*a, **k):
            time.sleep(0.4)
            return "sess-slow"  # helper 慢成功——调用方早已收口 failed

        slow_stub = type("S", (), {"create": staticmethod(slow),
                                   "has": lambda s, x: False})
        from agorad.compose_v4 import _OffGuard
        with mock.patch.object(_OffGuard, "_JOIN_TIMEOUT", 0.05):
            self._absent(self.make_stack(dsh=slow_stub()),
                         "dsh", "off-guard")

    def _seeded(self, h):  # 真实派发落 build_env 权威记录
        order = []
        gitx = _Gitx(self.home.path)
        gitx.order = order  # 与 stub 共账
        stub = _Stub(order)
        stack = self.make_stack(gitx=gitx, dsh=stub)
        row = self.new_task(stack, h, tag=h)
        self.dispatch(stack, row, f"op-{h}")
        return order, stub, str(gitx.root / f"env__wt-{row['id']}"), \
            stack, row["id"]

    def test_dsh_reclaim_terminates_before_remove(self):  # Req: F411
        order, stub, env, stack, tid = self._seeded("dsh")
        self.assertEqual(stack.completion._reclaimer(tid, "closed"), env)
        self.assertEqual(order, [("terminate", env), ("remove", env)])
        self.assertEqual(stub.terminated, [env])

    def test_opencode_reclaim_skips_terminate(self):  # Req: F411
        order, stub, env, stack, tid = self._seeded("opencode")
        self.assertEqual(stack.completion._reclaimer(tid, "closed"), env)
        self.assertEqual(order, [("remove", env)])  # 不触 terminate
        self.assertEqual(stub.terminated, [])

    def test_terminate_false_still_reclaims_with_trace(self):  # Req: F411——W-2
        # terminate False（daemon 不可达形）不楔正常回收，stderr 留痕。
        import contextlib
        import io

        order, stub, env, stack, tid = self._seeded("dsh")
        stub.terminate_env = lambda env_dir: False
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(
                stack.completion._reclaimer(tid, "closed"), env)  # 照常删盘
        self.assertEqual(order, [("remove", env)])
        self.assertIn("terminate failed", err.getvalue())

    def test_spawns_book_only_gitx_side_agents(self):  # Req: F418
        # 同一 spawn 簿只进三 gitx 侧代理（reclaimer/dispatch/recovery）；
        # sessions 与 terminate 不入簿——dsh/pi 的 docker 子进程与 daemon
        # 同进程组，不得 killpg（靠自身超时＋终态 terminate_env 兜底）。
        spawns = _Spawns()
        stack = self.make_stack(spawns=spawns)
        self.assertIs(stack.completion._reclaimer._gitx._spawns, spawns)
        self.assertIs(stack.dispatch._gitx._spawns, spawns)
        self.assertIs(stack.recovery._gitx._spawns, spawns)
        self.assertIsNone(stack.sessions._inner._spawns)
        # terminate 包装（_OffGuard(face).terminate_env 闭包）不经簿——
        # docker 子进程与 daemon 同进程组，不得入簿/killpg（源级边界，
        # 无属性缝可反射，评审环对照源码核）。
        plain = self.make_stack()  # 缺省 None＝向后兼容
        self.assertIsNone(plain.dispatch._gitx._spawns)
        self.assertIsNone(plain.completion._reclaimer._gitx._spawns)


class TestSpawnLedgerWiring(unittest.TestCase):
    """Req: F419——组合根进程簿接线钉：a623a8e 实测去掉 main.py 两处
    spawns 参数全量照绿（簿断线＝到期收杀空转、其余测试红不了），故
    按装配行为钉——驱动真 main() 断言 Gitx.spawn_tracker 与 V4Stack
    .spawns 是同一 _Spawns 实例。钉它，不改它。"""

    def test_main_wires_one_ledger_to_gitx_and_stack(self):  # Req: F419
        import signal

        from agorad import main as main_mod
        prior = {s: signal.getsignal(s)
                 for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        # main() 装进程级 handler＋定格 _HOME（评审环 R1 B册 warning）：
        # 测试进程不留全局污染——handler 复原、_HOME 复位
        self.addCleanup(lambda: [signal.signal(s, prior[s]) for s in prior])
        self.addCleanup(setattr, main_mod, "_HOME", main_mod._HOME)
        home = tempfile.mkdtemp(prefix="agora-spawn-pin-")
        self.addCleanup(shutil.rmtree, home, True)
        with mock.patch.dict(os.environ,
                             {"AGORA_OC_URL": "http://127.0.0.1:1",
                              "AGORA_HOME": home,
                              "PATH": os.environ["PATH"]}, clear=True), \
             mock.patch("agorad.main.Gitx") as gitx, \
             mock.patch("agorad.main.V4Stack") as stack, \
             mock.patch("agorad.main.serve_forever_v4", return_value=0):
            from agorad.main import main
            self.assertEqual(main(), 0)
        tracker = gitx.call_args.kwargs.get("spawn_tracker")
        self.assertIsInstance(tracker, _Spawns)
        self.assertIs(stack.call_args.kwargs.get("spawns"), tracker)

    def test_kill_all_continues_past_ungroupable(self):  # Req: F419
        # 一组收杀失手（EPERM 等 OSError 族）不停其余：记录替身替换
        # os.killpg——首组抛 PermissionError，断言次组仍被补杀且不外抛
        # （suppress(ProcessLookupError) 时循环中断、次组不收杀）。
        spawns = _Spawns()
        killed = []

        def flaky_killpg(pgid, sig):
            killed.append(pgid)
            if pgid == 1001:
                raise PermissionError(1, "Operation not permitted")

        with mock.patch("agorad.compose_v4.os.killpg",
                        side_effect=flaky_killpg):
            spawns.add(1001)
            spawns.add(1002)
            spawns.kill_all()  # 不外抛＝循环走完
        self.assertEqual(set(killed), {1001, 1002})  # 次组仍被补杀
