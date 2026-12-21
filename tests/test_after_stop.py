"""Req: F285 — 前驱质量连败 blocked 自动取消整条 after 后继链（v2 语义恢复）。

断言清单（真实全栈：compose 内 GateDeliveryService＋TaskService 同源接线；
先红后绿）：a 两触发点（受理锚拒三连/门体质量三连败）各覆盖一次最短路：
S cancelled＋cancel_reason=dependency_failed:<P>＋事件链含
dependency_stopped；b 两级链 P→S→G：S、G 均自动取消且 cancel_reason 均
指向触发 blocked 的起点 P（裁定 A：全链级联＋起点指针＝v2 原语义）；c
自动取消后 dispatch S、G 均 409；对 S 再 cancel 得
dependency_skip_confirmed（G 终态不恢复；确认仅对其后新建的 after=S 后继
生效）；d 交付失败 blocked（F98 显式边）不停链：S 仍 todo；e
stop_after_failed 抛异常：quality 升级消息仍在案＋恰一行审计事件。
"""
import time
from unittest import mock

from tests.test_v3_server import C, _Base


class TestAfterStopChain(_Base):
    # ---- 夹具助手 ----

    def _chain(self, n=1):
        """建 P→S(→G…) 链（task_create 带 execution.after）；P 派发至
        running，后继保持 todo。返回 ([P, S, ...], P 的 worker 牌)。"""
        p = self.mk(goal="P")
        ids = [p]
        for i in range(n):
            s, b = self.call("task_create",
                             {"goal": f"C{i}",
                              "execution": {"project_dir": "/repo",
                                            "after": ids[-1]},
                              "verify": {"cmd": "true"}},
                             self.root)
            self.assertEqual(s, 200, b)
            ids.append(b["task"])
        return ids, self.to_running(p)[1]

    def wait_streak(self, tid, n, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.stack.storage.get_task(tid)
            if t is not None and (t.fail_streak or 0) >= n:
                return
            time.sleep(0.02)
        self.fail(f"{tid} fail_streak 未达 {n}："
                  f"{self.stack.storage.get_task(tid).fail_streak}")

    def wait_event(self, tid, name, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if name in self.events(tid):
                return
            time.sleep(0.02)
        self.fail(f"{tid} 事件 {name} 未现：{self.events(tid)}")

    @staticmethod
    def _bytes(m):
        return m.body if isinstance(m.body, (bytes, bytearray)) \
            else str(m.body).encode()

    def _done_post(self, tid, wtok):
        s, b = self.call("message_post", {"task": tid, "kind": "done", "body": C},
                         wtok)
        self.assertEqual((s, b.get("result")), (200, "accepted"))

    def _anchor_blocked(self, tid, wtok):
        """受理锚拒三连最短路：head≠done sha 三投→受理连败自动 blocked。
        done 受理同步（六拒同步应答，ag-d03e0e）：拒收＝400＋连败已计。"""
        self.anchors.default = {"head": "d" * 40, "base": C, "clean": True}
        for k in range(3):
            s, b = self.call("message_post", {"task": tid, "kind": "done",
                                      "body": C}, wtok)
            self.assertEqual(s, 400, b)
            self.assertIn("anchor", b["error"])
            t = self.stack.storage.get_task(tid)
            self.assertEqual(t.fail_streak, k + 1)
        self.assertEqual(self.stack.storage.get_task(tid).state, "blocked")

    def _quality_blocked(self, tid, wtok):
        """门体质量三连败最短路：三轮 verify 红→自动 blocked。"""
        for k in range(3):
            self.runner.script = [(1, ""), (1, "FAIL")]  # 探针红＋verify 红
            self._done_post(tid, wtok)
            self.wait_streak(tid, k + 1)
        self.assertEqual(self.stack.storage.get_task(tid).state, "blocked")

    # ---- 断言清单 ----

    def test_a_anchor_denies_cancel_successor(self):  # 断言a（触发点1）
        (p, s), wtok = self._chain()
        self._anchor_blocked(p, wtok)
        self.wait_state(s, {"cancelled"})
        t = self.stack.storage.get_task(s)
        self.assertEqual(t.cancel_reason, f"dependency_failed:{p}")
        self.wait_event(s, "dependency_stopped")

    def test_a_quality_reds_cancel_successor(self):  # 断言a（触发点2）
        (p, s), wtok = self._chain()
        self._quality_blocked(p, wtok)
        self.wait_state(s, {"cancelled"})
        t = self.stack.storage.get_task(s)
        self.assertEqual(t.cancel_reason, f"dependency_failed:{p}")
        self.wait_event(s, "dependency_stopped")

    def test_b_two_level_chain_points_at_origin(self):  # 断言b（裁定A）
        # 全链级联＋起点指针＝v2 原语义（tasksvc.stop_after_failed 本体不动）
        (p, s, g), wtok = self._chain(n=2)
        self._quality_blocked(p, wtok)
        self.wait_state(g, {"cancelled"})
        self.assertEqual(self.stack.storage.get_task(s).cancel_reason,
                         f"dependency_failed:{p}")
        self.assertEqual(self.stack.storage.get_task(g).cancel_reason,
                         f"dependency_failed:{p}")

    def test_c_dispatch_gate_then_skip_confirm(self):  # 断言c（裁定A）
        (p, s, g), wtok = self._chain(n=2)
        self._quality_blocked(p, wtok)
        self.wait_state(g, {"cancelled"})
        sc, b = self.call("task_dispatch", {"task": s}, self.root)
        self.assertEqual(sc, 409)
        self.assertIn("不可派发", b["error"])  # 自动取消态派发闸仍拒
        sc, b = self.call("task_dispatch", {"task": g}, self.root)
        self.assertEqual(sc, 409)  # G 同被级联取消，同样拒
        sc, b = self.call("task_cancel", {"task": s}, self.root)
        self.assertEqual(sc, 200, b)
        self.assertEqual(b, {"cancelled": 0,
                             "reason": "dependency_skip_confirmed"})
        t = self.stack.storage.get_task(s)
        self.assertEqual(t.state, "cancelled")
        self.assertTrue(t.cancel_reason.startswith("dispatcher_confirmed:"))
        self.assertEqual(self.stack.storage.get_task(g).state, "cancelled")
        # 「二次确认跳过」唯一有意义的场景：只对其后新建的后继生效——
        # 被级联取消的 G 是终态不恢复；确认 S 后新建 after=S 的 N 可派发
        s2, b = self.call("task_create",
                          {"goal": "N",
                           "execution": {"project_dir": "/repo", "after": s},
                           "verify": {"cmd": "true"}},
                          self.root)
        self.assertEqual(s2, 200, b)
        n = b["task"]
        s2, b = self.call("task_dispatch", {"task": n}, self.root)
        self.assertEqual(s2, 200, b)

    def test_d_delivery_failure_blocked_keeps_chain(self):  # 断言d
        (p, s), _ = self._chain()
        for to in ("dispatched", "running", "done"):
            self.stack.tasks.transition(p, to)
        self.stack.tasks.transition(p, "blocked", delivery_failure=True)
        self.assertEqual(self.stack.storage.get_task(s).state, "todo")
        self.assertNotIn("dependency_stopped", self.events(s))

    def test_e_stop_failure_keeps_escalation_and_one_audit(self):  # 断言e
        (p, s), wtok = self._chain()
        self.anchors.default = {"head": "d" * 40, "base": C, "clean": True}
        with mock.patch.object(self.stack.tasks, "stop_after_failed",
                               side_effect=RuntimeError("boom")):
            for k in range(3):
                s, b = self.call("message_post", {"task": p, "kind": "done",
                                          "body": C}, wtok)
                self.assertEqual(s, 400, b)  # 锚拒同步应答（连败已计）
                self.assertIn("anchor", b["error"])
        self.assertEqual(self.stack.storage.get_task(p).state, "blocked")
        esc = [m for m in self.stack.storage.messages_for_sid("root")
               if m.kind == "escalate" and m.task_id == p
               and b"escalate[quality]" in self._bytes(m)]
        self.assertTrue(esc)  # 升级通知不被取消病吞掉
        self.assertEqual(  # 取消败恰一行审计事件
            [e for e in self.events(p) if e == "dependency_stop_failed"],
            ["dependency_stop_failed"])
