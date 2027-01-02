"""tasksvc 守卫参数化（ag-6b3841bd）：① AGORA_QUOTA 池配额旋钮（main 于
load_env_file() 后经 quota_from_env 读取，compose 透传既有 quota 管线）；
② F305 base 探针进程内缓存（键 (project_dir, env_base, sha256(verify_cmd))，
值 (probe_row, 存入 ms)，TTL 600_000ms age<TTL 命中，容量阈触发过期清扫）。
K1–K5 断言口径见用例内注释；K1 直读 quota_from_env（沿 TestProbeKnob 先例），
K2–K5 桩/假时钟沿 test_dispatch_probe._Base（head 恒 BASE＝同 base 面）。"""
import os
import unittest
from unittest import mock

from agorad.contracts import ContractError
from agorad.gitstore import GitStore
from agorad.main import quota_from_env
from agorad.tasksvc import TaskService
from tests import v3_harness as harness
from tests.test_dispatch_probe import ProbeStub
from tests.test_v3_task_service import (
    DISPATCHER,
    FakeClock,
    GitxStub,
    OcStub,
    make_task_spec,
)


class TestQuotaKnob(unittest.TestCase):  # K1
    VAR = "AGORA_QUOTA"

    def test_quota_env_knob(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(self.VAR, None)
            self.assertEqual(quota_from_env(), 6)  # absent→缺省
        for raw, want in (("", 6), ("   ", 6), ("1", 1), ("6", 6), ("32", 32)):
            with mock.patch.dict(os.environ, {self.VAR: raw}):
                self.assertEqual(quota_from_env(), want)  # 空→缺省；界内原值
        for bad in ("33", "0", "-1", "abc", "2.5"):
            with mock.patch.dict(os.environ, {self.VAR: bad}):
                with self.assertRaises(ValueError) as cm:
                    quota_from_env()
                self.assertIn(self.VAR, str(cm.exception))  # 含变量名


class _Svc(unittest.TestCase):
    """tasksvc 夹具（test_dispatch_probe._Base 同款最小面；QUOTA 子类可调）。"""

    QUOTA = None  # None＝不传（tasksvc 缺省管线，_QUOTA 单源）

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.gitx = GitxStub()
        self.oc = OcStub()
        self.probe = ProbeStub()
        kw = {"home": str(self.home.path), "clock": self.clock,
              "base_probe": self.probe, "probe_timeout": 30}
        if self.QUOTA is not None:
            kw["quota"] = self.QUOTA
        self.svc = TaskService(self.storage, self.gitx, self.oc, **kw)

    def mk(self, **kw):
        return self.svc.create(DISPATCHER, "dispatcher", make_task_spec(**kw))


class TestQuotaGate(_Svc):  # K2
    QUOTA = 1

    def test_quota_gate_rejects_second_dispatch(self):
        t1 = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(t1, DISPATCHER, "dispatcher")
        self.assertEqual(self.storage.get_task(t1).state, "dispatched")
        t2 = self.mk(verify={"cmd": "pytest -q"})
        with self.assertRaises(ContractError) as cm:
            self.svc.dispatch(t2, DISPATCHER, "dispatcher")
        self.assertIn(f"quota[{DISPATCHER}]: 活动任务 1>=1", str(cm.exception))  # quota[池] 字面
        self.assertEqual(self.storage.get_task(t2).state, "todo")  # 零副作用


class TestProbeCache(_Svc):  # K3/K4/K5

    def test_probe_cache_hit_reuse(self):  # K3
        t1 = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(t1, DISPATCHER, "dispatcher")
        t2 = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(t2, DISPATCHER, "dispatcher")
        self.assertEqual(len(self.probe.calls), 1)  # 探针命令只跑 1 次
        r1, r2 = (self.storage.get_task(t) for t in (t1, t2))
        self.assertEqual([r.state for r in (r1, r2)],
                         ["dispatched", "dispatched"])  # 两单照常派发
        self.assertEqual(r1.probe, r2.probe)  # task 行 probe 一致
        self.assertEqual(r1.probe.result, "red")

    def test_cache_key_includes_cmd(self):  # K4
        t1 = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(t1, DISPATCHER, "dispatcher")
        t2 = self.mk(verify={"cmd": "pytest -q -x"})
        self.svc.dispatch(t2, DISPATCHER, "dispatcher")
        self.assertEqual(len(self.probe.calls), 2)  # 异 cmd＝miss
        self.assertEqual([c[1] for c in self.probe.calls], ["pytest -q", "pytest -q -x"])

    def test_cache_ttl_expiry(self):  # K5
        t1 = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(t1, DISPATCHER, "dispatcher")
        self.clock.advance(600_000)  # ＝TTL 整点即过期（命中口径 age<TTL，K3 覆盖 <TTL 面）
        t2 = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(t2, DISPATCHER, "dispatcher")
        self.assertEqual(len(self.probe.calls), 2)  # 过期＝miss 重跑
