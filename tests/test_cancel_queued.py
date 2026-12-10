"""Req: F267 — 门内排队取消响应与终态 noop 区分（reason=queued）。

断言清单（任务页 ag-f121b6，逐条机械判定）：a done 且 in_gate 的
task_cancel 得 HTTP 200、body 恰为 {"cancelled": 0, "reason": "queued"}，
行上 pending_cancel=true、门尾仍由服务结算；b 终态任务 task_cancel 仍是
{"cancelled": 0} 无 reason；c worker_busy 与 dependency_skip_confirmed
两形逐字不变；d `agora cancel` 对 queued 打印 queued＋门走完由服务结算
并退出 0，终态 noop 仍退出 1，worker_busy 仍退出 1 带 hint。服务面真实
夹具（v3 栈＋GitStore），CLI 用取数缝桩（_CancelSrv）。门尾消费语义
（T9/F-4）不回归由既有 tests/test_v3_gate_port.py 排队消费测试守。
"""
import shutil
import unittest

from agorad.domain import GateState, Task, VerifySpec
from tests import test_v3_server
from tests import test_v3_task_service
from tests.test_agora_wait import _CancelSrv, _dead_port, mkhome, run_cli
from tests.test_v3_task_service import DISPATCHER

_VERIFY = VerifySpec(cmd="true", state="registered",
                     registered_by=DISPATCHER, registered_at_ms=1)


def _seed(stack, tid, **over):
    row = dict(id=tid, state="done", title=tid, goal="g",
               project_dir="/repo", target_branch="v3-runtime",
               dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
               chain_depth=1, created_ms=1, updated_ms=1,
               verify=_VERIFY, gate=GateState(in_gate=True))
    row.update(over)
    with stack.storage.uow():
        stack.storage.upsert_task(Task(**row))
    return tid


class TestCancelQueuedHttp(test_v3_server._Base):  # 断言 a/b
    def test_in_gate_cancel_returns_queued(self):  # Req: F267 断言a
        tid = _seed(self.stack, "ag-q7")  # 栈启动后落种：done 且 in_gate
        s, b = self.call("task_cancel", {"task": tid}, self.root)
        self.assertEqual(s, 200)
        self.assertEqual(b, {"cancelled": 0, "reason": "queued"})
        t = self.stack.storage.get_task(tid)
        self.assertEqual(t.state, "done")  # 终态由门尾结算，受理即排队
        self.assertTrue(t.gate.pending_cancel)

    def test_terminal_cancel_stays_noop(self):  # Req: F267 断言b
        tid = _seed(self.stack, "ag-q8", state="cancelled",
                    gate=GateState())
        s, b = self.call("task_cancel", {"task": tid}, self.root)
        self.assertEqual((s, b), (200, {"cancelled": 0}))


class TestCancelQueuedSvc(test_v3_task_service._Base):  # 断言 a(服务形)/c
    def test_svc_cancel_in_gate_queued(self):  # Req: F267 断言a 服务面
        tid = self.seed("ag-q9", state="done", gate=GateState(in_gate=True))
        self.assertEqual(self.svc.cancel(tid, DISPATCHER, "dispatcher"),
                         {"cancelled": 0, "reason": "queued"})
        self.assertTrue(self.storage.get_task(tid).gate.pending_cancel)

    def test_queued_audit_note(self):  # Req: F267 审计行排队标注（A册锚）
        tid = self.seed("ag-q12", state="done", gate=GateState(in_gate=True))
        self.svc.cancel(tid, DISPATCHER, "dispatcher")
        notes = [e.detail.get("note")
                 for e in self.storage.events_for_task(tid)
                 if e.event == "cancelled"]
        self.assertIn("queued", notes)

    def test_dependency_skip_confirmed_shape_unchanged(self):  # Req: F267 断言c
        tid = self.seed("ag-q10", state="cancelled",
                        cancel_reason="dependency_failed:ag-x")
        self.assertEqual(
            self.svc.cancel(tid, DISPATCHER, "dispatcher"),
            {"cancelled": 0, "reason": "dependency_skip_confirmed"})

    def test_worker_busy_shape_unchanged(self):  # Req: F267 断言c
        tid = self.seed("ag-q11", state="dispatched", worker_sid="ses-w1")
        self.oc.detail["ses-w1"] = {"time": {"updated": 100.0, "idle": 50.0}}
        self.assertEqual(
            self.svc.cancel(tid, DISPATCHER, "dispatcher"),
            {"cancelled": 0, "reason": "worker_busy",
             "hint": "worker 会话回合进行中——确认强杀请携 force:true 重试"})


class TestCancelQueuedCli(unittest.TestCase):  # 断言 d（取数缝桩）
    def setUp(self):
        self.homes = []

    def tearDown(self):
        for h in self.homes:
            shutil.rmtree(h, ignore_errors=True)

    def home(self, srv):
        port = srv.srv.server_address[1] if srv else _dead_port()
        h = mkhome(port, "tok")
        self.homes.append(h)
        return h

    def test_queued_exit_zero(self):  # Req: F267 断言d
        srv = _CancelSrv({"cancelled": 0, "reason": "queued"})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("queued", p.stdout)
        self.assertIn("门走完由服务结算", p.stdout)

    def test_terminal_noop_still_exit_one(self):  # Req: F267 断言d
        srv = _CancelSrv({"cancelled": 0})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 1)

    def test_worker_busy_still_exit_one_with_hint(self):  # Req: F267 断言d
        srv = _CancelSrv({"cancelled": 0, "reason": "worker_busy",
                          "hint": "加 --force 重试"})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 1)
        self.assertIn("worker_busy", p.stdout)
        self.assertIn("加 --force 重试", p.stdout)

    def test_help_epilog_mentions_queued(self):  # Req: F267 帮助 epilog 同步
        p = run_cli(["cancel", "--help"], self.home(None))
        self.assertEqual(p.returncode, 0)
        self.assertIn("queued", p.stdout)
        self.assertIn("门走完由服务结算", p.stdout)


if __name__ == "__main__":
    unittest.main()
