"""Req: F305 — base-red 探针前移到派发时刻（task_dispatch env 物化后、
签 worker 牌前同步试跑 verify，带上限）。

断言清单（任务页 ag-09dd0a）：a 桩红→派发成功＋probe 缓存（结果/命令/base）
正确＋随后进门时门内探针零执行（执行面零调用、零建树）；b 桩绿→拒派
conflict（报因含「判别力」＋输出尾部）＋审计 dispatch_rejected_verify_
nondiscriminating＋零残留（todo/无牌/无会话/env 回收）；c 桩不确定→派发
成功＋缓存不写＋审计行标记不确定；d 五种跳过面（verify_base_exempt/verify
未登记/无 env_base/quick 行/env 已在盘重派）执行面零调用；e 拒派后重登记
verify 再派：探针用新命令重跑；f 旋钮 AGORA_DISPATCH_PROBE_TIMEOUT 读取
（未设 30/设 "5" 得 5/"0"/"-1"/"abc"/"2.5" 抛 ValueError 含变量名）；
g 真执行面：sleep 30 上限 1 秒→进程组被杀按不确定处理、无遗留子进程。
gitx/oc 沿用 tests/test_v3_task_service.py 桩约定；探针执行面可编程桩。
既有派发用例零回归（断言 h）由验收命令全量跑覆盖，本文件不动既有测试。
"""
import dataclasses
import os
import pathlib
import shutil
import tempfile
import time
import unittest
from unittest import mock

from agorad.contracts import ContractError
from agorad.domain import BaseProbe, Task, VerifySpec
from agorad.gateverify import GateVerifyService, dispatch_base_probe
from agorad.gitstore import GitStore
from agorad.main import dispatch_probe_timeout_from_env
from agorad.tasksvc import TaskService
from tests import v3_harness as harness
from tests.test_v3_task_service import (DISPATCHER, FakeClock, GitxStub,
                                        OcStub, make_task_spec)

BASE = "e" * 40


class ProbeStub:
    """探针执行面可编程桩：脚本化 (status, tail)（status=Exception 则抛）。"""

    def __init__(self, status="red", tail="RED-TAIL-MARKER"):
        self.status, self.tail = status, tail
        self.calls = []

    def __call__(self, env_dir, cmd, timeout=None):
        self.calls.append((env_dir, cmd, timeout))
        if isinstance(self.status, Exception):
            raise self.status
        return self.status, self.tail


class _Gitx(GitxStub):
    """补 head 可编程（无 env_base 面）与门体集成树面（门内免跑断言）。"""

    def __init__(self):
        super().__init__()
        self.head_value = BASE

    def head(self, env):
        return self.head_value

    def build_integration_at(self, target_dir, integration_dir, base_sha=None):
        self.calls.append(("build_integration_at", integration_dir, base_sha))
        return integration_dir

    def remove_integration(self, integration_dir, target_dir):
        self.calls.append(("remove_integration", integration_dir))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.gitx = _Gitx()
        self.oc = OcStub()
        self.probe = ProbeStub()
        self.svc = TaskService(self.storage, self.gitx, self.oc,
                               home=str(self.home.path), clock=self.clock,
                               base_probe=self.probe,  # Req: F305
                               probe_timeout=30)

    def mk(self, **kw):
        return self.svc.create(DISPATCHER, "dispatcher", make_task_spec(**kw))

    def seed(self, tid, **over):
        row = dict(id=tid, state="todo", title=tid, goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   chain_depth=1, created_ms=1, updated_ms=1,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        row.update(over)
        with self.storage.uow():
            self.storage.upsert_task(Task(**row))
        return tid

    def events(self, tid):
        return [e.event for e in self.storage.events_for_task(tid)]


class TestDispatchProbe(_Base):  # 断言 a–e
    def test_red_dispatches_caches_and_gate_skips(self):  # a
        tid = self.mk(verify={"cmd": "pytest -q"})
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe.calls,
                         [(f"/tmp/envs/{tid}", "pytest -q", 30)])
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "dispatched")  # 照常派发
        self.assertEqual(t.probe, BaseProbe(result="red", cmd="pytest -q",
                                            base=BASE,
                                            ran_at_ms=self.clock.ms))
        self.assertEqual(len(self.oc.created), 1)  # 会话照建
        # 随后进门：门内探针命中缓存不重跑——执行面零调用、零建树
        fresh = self.storage.get_task(tid)
        with self.storage.uow():
            self.storage.upsert_task(dataclasses.replace(
                fresh, state="done", commit="f" * 40))
        seen = []
        gate = GateVerifyService(
            self.storage, self.gitx,
            lambda e, cmd, **kw: seen.append((e, cmd)) or (1, "verify red"))
        self.assertEqual(gate.run(tid), "verify_failed")  # 直接走 env verify
        self.assertEqual(seen, [(f"/tmp/envs/{tid}", "pytest -q")])
        self.assertNotIn("build_integration_at",
                         [c[0] for c in self.gitx.calls])

    def test_green_rejects_with_zero_residue(self):  # b
        self.probe.status, self.probe.tail = "green", "ALL GREEN 42"
        tid = self.mk(verify={"cmd": "grep -q F305 docs/reqs/x.md"})
        with self.assertRaises(ContractError) as cm:
            self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertIn("判别力", cm.exception.message)
        self.assertIn("ALL GREEN 42", cm.exception.message)  # 输出尾部
        self.assertIn("豁免", cm.exception.message)  # 处置配方
        self.assertIn("dispatch_rejected_verify_nondiscriminating",
                      self.events(tid))
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "todo")  # 零残留：任务仍在 todo
        self.assertIsNone(t.probe)  # 缓存未写
        self.assertEqual(self.oc.created, [])  # 未建会话
        self.assertIsNone(self.storage.get_credential("ses-w1"))  # 未签牌
        self.assertIn(("remove_env", f"/tmp/envs/{tid}"),
                      self.gitx.calls)  # env 已回收

    def test_uncertain_dispatches_with_audit_only(self):  # c
        tid = self.mk(verify={"cmd": "pytest -q"})
        self.probe.status, self.probe.tail = "uncertain", "probe overrun"
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "dispatched")
        self.assertIsNone(t.probe)  # 缓存不写
        self.assertIn("dispatch_probe_uncertain", self.events(tid))
        tid2 = self.mk(verify={"cmd": "make check"})  # 执行面异常同不确定
        self.probe.status = RuntimeError("boom")
        self.svc.dispatch(tid2, DISPATCHER, "dispatcher")
        self.assertEqual(self.storage.get_task(tid2).state, "dispatched")
        self.assertIsNone(self.storage.get_task(tid2).probe)
        self.assertIn("dispatch_probe_uncertain", self.events(tid2))

    def test_skip_surfaces_zero_calls(self):  # d
        tid = self.mk(verify={"cmd": "x", "verify_base_exempt": True})
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe.calls, [])
        tid = self.mk(verify={"verify_pending": True})  # verify 未登记
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe.calls, [])
        self.gitx.head_value = ""  # 无 env_base
        tid = self.mk(verify={"cmd": "x"})
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe.calls, [])
        self.gitx.head_value = BASE
        reg = dict(state="registered", registered_by="x", registered_at_ms=1)
        self.seed("ag-h1", state="merged", commit="c" * 40,
                  verify=VerifySpec(cmd="pytest -q", **reg))
        self.seed("ag-h2", state="merged", commit="d" * 40,
                  verify=VerifySpec(cmd="pytest -q", **reg))
        # Req: F306 quick 车道退役后仅存量历史行保留豁免——storage 级 seed
        tid = self.seed("ag-hq", quick=True)
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe.calls, [])
        tid = self.seed("ag-redo", env_dir="/tmp/envs/ag-redo")  # env 在盘
        self.gitx.built.add("/tmp/envs/ag-redo")
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.probe.calls, [])

    def test_reregister_then_redispatch_uses_new_cmd(self):  # e
        self.probe.status = "green"
        tid = self.mk(verify={"cmd": "old"})
        with self.assertRaises(ContractError):
            self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.probe.status = "red"
        self.svc.update_verify(tid, DISPATCHER, "dispatcher", "new")
        self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual([c[1] for c in self.probe.calls], ["old", "new"])
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.probe.cmd, t.probe.base),
                         ("dispatched", "new", BASE))


class TestProbeKnob(unittest.TestCase):  # f
    VAR = "AGORA_DISPATCH_PROBE_TIMEOUT"

    def test_knob_reading(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(self.VAR, None)
            self.assertEqual(dispatch_probe_timeout_from_env(), 30)
        for raw, want in (("5", 5), ("30", 30)):
            with mock.patch.dict(os.environ, {self.VAR: raw}):
                self.assertEqual(dispatch_probe_timeout_from_env(), want)
        for bad in ("0", "-1", "abc", "2.5"):
            with mock.patch.dict(os.environ, {self.VAR: bad}):
                with self.assertRaises(ValueError) as cm:
                    dispatch_probe_timeout_from_env()
                self.assertIn(self.VAR, str(cm.exception))


class TestRealProbe(unittest.TestCase):  # g
    def test_real_executor_kills_group_no_leftover(self):
        d = tempfile.mkdtemp(prefix="ag-f305-")

        def sleep_pids():  # /proc 精确匹配（同机多任务不误判他人 sleep）
            out = set()
            for p in pathlib.Path("/proc").iterdir():
                if not p.name.isdigit():
                    continue
                try:
                    argv = (p / "cmdline").read_bytes().split(b"\0")[:2]
                except OSError:
                    continue
                if argv == [b"sleep", b"12345"]:
                    out.add(p.name)
            return out

        try:
            before = sleep_pids()
            status, tail = dispatch_base_probe(d, "sleep 12345", 1)
            self.assertEqual(status, "uncertain")  # 超上限＝不确定
            self.assertIn("overrun", tail)
            deadline = time.time() + 5
            while time.time() < deadline and sleep_pids() - before:
                time.sleep(0.1)  # 组杀已发：等 reap 落地
            self.assertFalse(sleep_pids() - before)  # 不遗留子进程
            self.assertEqual(dispatch_base_probe(d, "false", 5)[0], "red")
            self.assertEqual(dispatch_base_probe(d, "true", 5)[0], "green")
            with mock.patch.dict(os.environ, {"AGORA_OC_PASSWORD": "x"}):
                _, tail = dispatch_base_probe(
                    d, 'printf %s "${AGORA_OC_PASSWORD:-unset}"', 5)
            self.assertEqual(tail, "unset")  # env 剥离：daemon 凭据不进探针面
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
