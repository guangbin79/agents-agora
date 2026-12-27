"""Req: F460 — approval/timer 两机图性质测试（F458 task 机推广，跨全表层）。

分工：本文件只做跨全表图性质层（可达/活性/终态封闭＋域语义盖章性质），
复用 F458 的 BFS helper；枚举形状/场景断言（终态零出边穷举、orphan_reason
样例、resolved_ms 时点等）归 tests/test_v3_domain.py（approval 238-288、
timer 221-236），勿复述。P4 冻结白名单不适用两机（无冻结集概念）。
"""
import unittest

from agorad import domain
from tests.test_state_machine_graph import _reachable


def _timer(state=domain.TimerState.PENDING):
    return domain.Timer(id="tm-f460", state=state)


def _approval(state=domain.ApprovalState.PENDING):
    return domain.Approval(id="ap-f460", state=state)


class TestApprovalMachineGraph(unittest.TestCase):
    """Req: F460 — APPROVAL_LEGAL 图性质（终态非表键，get 缺省空集语义）。"""

    def test_pending_reaches_all_states(self):  # Req: F460 P1 可达性（死态检测）
        self.assertEqual(
            _reachable(domain.ApprovalState.PENDING, domain.APPROVAL_LEGAL),
            set(domain.ApprovalState),
            "存在 pending 不可达的死态（表内僵尸状态）")

    def test_nonterminal_has_path_to_terminal(self):  # Req: F460 P2 活性
        for state in domain.ApprovalState:
            if state in domain.TERMINAL_APPROVAL_STATES:
                continue
            self.assertTrue(
                domain.TERMINAL_APPROVAL_STATES
                & _reachable(state, domain.APPROVAL_LEGAL),
                f"{state.value} 无到终态路径（活性破坏）")

    def test_terminal_states_zero_out_edges(self):  # Req: F460 P3 终态封闭
        for state in domain.TERMINAL_APPROVAL_STATES:
            # 终态非表键：.get 缺省空集语义判定，勿 assertIn 表键
            self.assertEqual(domain.APPROVAL_LEGAL.get(state, frozenset()),
                             frozenset(), f"终态 {state.value} 有出边（可逃逸）")

    def test_orphaned_edge_requires_reason(self):  # Req: F460 域语义：∀入 ORPHANED 边
        for frm, outs in domain.APPROVAL_LEGAL.items():
            if domain.ApprovalState.ORPHANED not in outs:
                continue
            with self.assertRaises(ValueError,
                                   msg=f"{frm.value}->orphaned 缺 reason 须拒"):
                domain.approval_transition(_approval(state=frm),
                                           domain.ApprovalState.ORPHANED)
            lost = domain.approval_transition(
                _approval(state=frm), domain.ApprovalState.ORPHANED,
                orphan_reason="task_cancel")
            self.assertEqual(lost.orphan_reason, "task_cancel")

    def test_resolved_ms_stamped_only_on_terminal_edges(self):  # Req: F460 域语义
        for frm, outs in domain.APPROVAL_LEGAL.items():
            for to in outs:
                a = domain.approval_transition(
                    _approval(state=frm), to, now_ms=5,
                    orphan_reason="task_cancel"
                    if to is domain.ApprovalState.ORPHANED else None)
                self.assertEqual(a.resolved_ms is not None,
                                 to in domain.TERMINAL_APPROVAL_STATES,
                                 f"{frm.value}->{to.value} resolved_ms 盖章面")


class TestTimerMachineGraph(unittest.TestCase):
    """Req: F460 — TIMER_LEGAL 图性质（FIRED/CANCELLED 显式空集键）。"""

    def test_pending_reaches_all_states(self):  # Req: F460 P1 可达性（死态检测）
        self.assertEqual(
            _reachable(domain.TimerState.PENDING, domain.TIMER_LEGAL),
            set(domain.TimerState),
            "存在 pending 不可达的死态（表内僵尸状态）")

    def test_nonterminal_has_path_to_terminal(self):  # Req: F460 P2 活性
        terminal = frozenset({domain.TimerState.FIRED,
                              domain.TimerState.CANCELLED})
        for state in domain.TimerState:
            if state in terminal:
                continue
            self.assertTrue(terminal & _reachable(state, domain.TIMER_LEGAL),
                            f"{state.value} 无到终态路径（活性破坏）")

    def test_terminal_states_zero_out_edges(self):  # Req: F460 P3 终态封闭
        for state in (domain.TimerState.FIRED, domain.TimerState.CANCELLED):
            self.assertEqual(domain.TIMER_LEGAL[state], frozenset(),
                             f"终态 {state.value} 有出边（可逃逸）")

    def test_fired_ms_stamped_only_on_fired_edges(self):  # Req: F460 域语义
        for frm, outs in domain.TIMER_LEGAL.items():
            for to in outs:
                t = domain.timer_transition(_timer(state=frm), to, now_ms=5)
                self.assertEqual(t.fired_ms is not None,
                                 to is domain.TimerState.FIRED,
                                 f"{frm.value}->{to.value} fired_ms 盖章面")


if __name__ == "__main__":
    unittest.main()
