"""Req: F458 — TASK_LEGAL 状态机图性质测试（表即 enforcement 的机器可查锚）。

历史事故溯源：ag-aa8798——done 驻留门临界段 13h＝缺「到终态路径」活性性质；
ag-0e6ca3——盲区输入类致升级环永不停止。四性质：
P1 可达性：todo 出发可达全部表内状态（死态检测）；
P2 活性：任意非终态存在到终态路径（状态环合法，活性即蕴含每环有终态
   出口，环的有界终止归运行时面）；
P3 终态封闭：TERMINAL_TASK_STATES 零出边；
P4 冻结面：FROZEN_TASK_STATES 出边 ⊆ {merged→closed} 文档化白名单。
"""
import unittest

from agorad import domain


def _reachable(start, table):
    """start 出发沿 table 可达状态集（BFS）。"""
    seen, frontier = {start}, [start]
    while frontier:
        cur = frontier.pop()
        for nxt in table.get(cur, frozenset()):
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    return seen


class TestStateMachineGraph(unittest.TestCase):
    """Req: F458 — domain.TASK_LEGAL 四性质（历史事故 ag-aa8798 图性质锚）。"""

    def test_todo_reaches_all_states(self):  # Req: F458 P1 可达性（死态检测）
        self.assertEqual(_reachable("todo", domain.TASK_LEGAL),
                         set(domain.TASK_LEGAL),
                         "存在 todo 不可达的死态（表内僵尸状态）")

    def test_nonterminal_has_path_to_terminal(self):  # Req: F458 P2 活性
        # ag-aa8798：done 驻留 13h＝缺此性质；环合法——活性蕴含每环有终态出口
        for state in domain.TASK_LEGAL:
            if state in domain.TERMINAL_TASK_STATES:
                continue
            self.assertTrue(
                domain.TERMINAL_TASK_STATES & _reachable(state, domain.TASK_LEGAL),
                f"{state} 无到终态路径（活性破坏）")

    def test_terminal_states_zero_out_edges(self):  # Req: F458 P3 终态封闭
        for state in domain.TERMINAL_TASK_STATES:
            self.assertIn(state, domain.TASK_LEGAL)
            self.assertEqual(domain.TASK_LEGAL[state], frozenset(),
                             f"终态 {state} 有出边（终态可逃逸）")

    def test_frozen_edges_whitelisted(self):  # Req: F458 P4 冻结面白名单
        for state in domain.FROZEN_TASK_STATES:
            for nxt in domain.TASK_LEGAL.get(state, frozenset()):
                self.assertEqual((state, nxt), ("merged", "closed"),
                                 f"冻结态出边越白名单：{state}->{nxt}")


if __name__ == "__main__":
    unittest.main()
