"""Req: F464 — RECEIPT_LEGAL 状态机图性质＋receipt_transition 纯函数＋
写点↔表 AST 互锁锚（F458/F460 同款跨全表性质层；表即 enforcement）。

历史事故溯源：ag-b594a6 通知滞留 6h+＝receipt 路径卡死类，图性质锚防
回归。分工纪律：场景断言（投递成功/OC 败回 pending/lease 过期等
characterization）归 tests/test_v3_outbox.py TestReceiptLifecycle——
本文件只做跨全表图性质层＋纯函数形状＋AST 互锁，勿复述场景。
"""
import ast
import unittest
from pathlib import Path

from agorad.domain import (
    RECEIPT_LEGAL,
    DeliveryReceipt,
    InvalidTransition,
    receipt_transition,
)

REPO = Path(__file__).resolve().parent.parent


def _reachable(start, table):
    """start 出发沿 table 可达状态集（BFS；F458 helper 同款）。"""
    seen, frontier = {start}, [start]
    while frontier:
        cur = frontier.pop()
        for nxt in table.get(cur, frozenset()):
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    return seen


class TestReceiptMachineGraph(unittest.TestCase):
    """Req: F464 — RECEIPT_LEGAL 三性质（F458 TASK_LEGAL 同款）。"""

    def test_pending_reaches_all_states(self):  # Req: F464 P1 可达性（创建点初始态出发无死态）
        self.assertEqual(_reachable("pending", RECEIPT_LEGAL),
                         set(RECEIPT_LEGAL),
                         "存在 pending 不可达的死态（表内僵尸状态）")

    def test_nonterminal_has_path_to_delivered(self):  # Req: F464 P2 活性（通知必达 F207 执行面——任意非终态可到终局）
        for state in RECEIPT_LEGAL:
            if state == "delivered":
                continue
            self.assertIn("delivered", _reachable(state, RECEIPT_LEGAL),
                          f"{state} 无到 delivered 路径（活性破坏）")

    def test_delivered_zero_out_edges(self):  # Req: F464 P3 终态封闭（timer 款显式空集键直写）
        self.assertIn("delivered", RECEIPT_LEGAL)
        self.assertEqual(RECEIPT_LEGAL["delivered"], frozenset(),
                         "终态 delivered 有出边（终态可逃逸）")

    def test_inflight_self_loop_table_legal(self):  # Req: F464 自环 inflight→inflight＝重租真实边进表
        self.assertIn("inflight", RECEIPT_LEGAL["inflight"])


class TestReceiptTransition(unittest.TestCase):
    """Req: F464 — receipt_transition 纯函数（task_transition 同款克隆）。"""

    def _rc(self, status="pending"):
        return DeliveryReceipt(message_id=1, status=status)

    def test_all_table_edges_stamped(self):  # Req: F464 ∀状态×∀表内迁移对：盖章 status/updated_ms、frozen 零原体变更
        for frm, outs in RECEIPT_LEGAL.items():
            for to in outs:
                r = self._rc(frm)
                r2 = receipt_transition(r, to, now_ms=42)
                self.assertEqual((r2.status, r2.updated_ms), (to, 42))
                self.assertEqual(r2.message_id, 1)
                self.assertEqual(r.status, frm)  # frozen 实体天然零变更

    def test_table_function_exhaustive_consistency(self):  # Req: F464 表键↔函数零漂移（表外对全称拒绝）
        for frm in RECEIPT_LEGAL:
            for to in ("pending", "inflight", "delivered", "failed"):
                if to in RECEIPT_LEGAL[frm]:
                    receipt_transition(self._rc(frm), to)  # 不抛即表内
                else:
                    with self.assertRaises(InvalidTransition):
                        receipt_transition(self._rc(frm), to)

    def test_unknown_current_state_rejected(self):  # Req: F464 未知现状态纵深防御（服务层守卫在先，raise 实际不可达）
        with self.assertRaises(InvalidTransition):
            receipt_transition(self._rc("failed"), "pending")

    def test_creation_point_initial_state_in_table(self):  # Req: F464 创建点初始态 pending∈表（record 声明锚）
        r = DeliveryReceipt(message_id=9)
        self.assertEqual((r.status, r.attempts), ("pending", 0))
        self.assertIn(r.status, RECEIPT_LEGAL)


# ---- 写点↔表 AST 互锁锚（F459 先例：rglob 全树扫，防第六写点绕表）----

_RECEIPT_WRITE_POINTS = {"_lease", "pull_window", "deliver_window",
                         "expire_leases_window", "flush_delivered"}
_CREATION_POINT = "record"  # 创建点走构造器非迁移，同入漏斗声明


def _fn_name(tree, node):
    """node 所属最小跨度函数名（test_journal_invariants._fn_name 同款）。"""
    cands = [fn for fn in ast.walk(tree)
             if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
             and fn.lineno <= node.lineno <= fn.end_lineno]
    return (min(cands, key=lambda f: f.end_lineno - f.lineno).name
            if cands else None)


def _scan(path):
    """单文件 receipt 写点 AST：upsert_receipt 调用点 → 函数名集。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {_fn_name(tree, n) for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "upsert_receipt"}


class TestWritePointInterlock(unittest.TestCase):
    """Req: F464 — 写点↔表互锁锚（五写点函数名声明集）：receipt 写入漏斗
    ＝store.upsert_receipt，调用点函数名恰为声明六点（五写点＋创建点）——
    第六写点绕表即红；五写点须消费 receipt_transition——回退裸 replace
    即红。"""

    def test_upsert_funnel_matches_declaration(self):  # Req: F464 漏斗锚
        fns = set()
        for py in sorted((REPO / "agorad").rglob("*.py")):
            fns |= _scan(py)
        self.assertEqual(fns, _RECEIPT_WRITE_POINTS | {_CREATION_POINT}, fns)

    def test_write_points_consume_table(self):  # Req: F464 表消费锚
        consumers = set()
        for py in sorted((REPO / "agorad").rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"))
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if any(isinstance(n, ast.Call)
                       and isinstance(n.func, ast.Name)
                       and n.func.id == "receipt_transition"
                       for n in ast.walk(fn)):
                    consumers.add(fn.name)
        self.assertEqual(consumers, _RECEIPT_WRITE_POINTS, consumers)


if __name__ == "__main__":
    unittest.main()
