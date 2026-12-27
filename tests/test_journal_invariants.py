"""Req: F458 — journal 不变量体检纯函数单测（内存合成版本序列，不触真机
plaza）＋脚本路径正则与 gitstore._RE_TASK 同串互锁（F290 互锁哲学）。

脚本装载＝spec_from_file_location（tests/test_checkup.py:15-17 先例）。
"""
import importlib.util
import unittest
from pathlib import Path

from agorad import domain, gitstore

REPO = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "journal_invariants", REPO / "scripts" / "journal-invariants.py")
ji = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ji)


def _snap(state, commit=None, delivery=None):
    """合成 task 快照 data：delivery 缺省不建键（Task.delivery None 同形）。"""
    d = {"state": state}
    if commit is not None or delivery is not None:
        d["delivery"] = {"commit": commit} if delivery is None else delivery
    return d


def _chain(*states):
    """版本号 1..N 连续的合成快照序列。"""
    return [(i, _snap(s)) for i, s in enumerate(states, 1)]


class TestAuditTask(unittest.TestCase):
    """Req: F458 — audit_task 纯函数三性质＋delivery.commit 形状。"""

    def test_legal_chain_clean(self):  # Req: F458 主链全史干净
        self.assertEqual(ji.audit_task("t", _chain(
            "todo", "dispatched", "running", "done", "merged", "closed")), [])

    def test_same_state_adjacent_allowed(self):  # Req: F458 同态＝字段更新放行
        self.assertEqual(ji.audit_task("t", _chain(
            "running", "running", "running")), [])

    def test_version_gap_detected(self):  # Req: F458 版本断裂
        bad = ji.audit_task("t", [(1, _snap("todo")), (3, _snap("dispatched"))])
        self.assertEqual(len(bad), 1)
        self.assertIn("版本不连续", bad[0])
        self.assertIn("t ", bad[0])

    def test_illegal_transition(self):  # Req: F458 表外迁移逐行报
        bad = ji.audit_task("t", _chain("todo", "running"))
        self.assertEqual([b for b in bad if "非法迁移" in b],
                         ["t v2 非法迁移: todo->running"])

    def test_terminal_escape(self):  # Req: F458 终态逃逸（cancelled 有出边）
        bad = ji.audit_task("t", _chain(
            "todo", "dispatched", "cancelled", "running"))
        self.assertTrue(any("cancelled->running" in b for b in bad))

    def test_unknown_state(self):  # Req: F458 未知状态
        # 恰一条：未知态不作迁移基，无幻影非法迁移连带（OCR 修复锚）
        bad = ji.audit_task("t", _chain("todo", "flying"))
        self.assertEqual(len(bad), 1)
        self.assertIn("未知状态", bad[0])
        self.assertIn("v2", bad[0])

    def test_unhashable_state_no_crash(self):  # Req: F458 不可哈希 state 不崩
        # list/dict state 进 dict 查表即 TypeError——须归未知状态违例（B 册修复锚）
        for weird in (["todo"], {"nested": 1}):
            bad = ji.audit_task("t", [(1, {"state": weird})])
            self.assertEqual(len(bad), 1, weird)
            self.assertIn("未知状态", bad[0])

    def test_auto_edge_active_to_blocked(self):  # Req: F458 在飞态→blocked 自动边放行
        # bump_fail_streak 绕表直写（domain.py:401-409 设计内行为）；
        # verify_failed→blocked 不在 TASK_LEGAL 但账本真实存在
        self.assertEqual(ji.audit_task("t", _chain(
            "running", "done", "verify_failed", "blocked")), [])
        # 放行集＝domain.ACTIVE_TASK_STATES：todo 不在飞，todo→blocked 仍拦
        bad = ji.audit_task("t", _chain("todo", "blocked"))
        self.assertTrue(any("todo->blocked" in b for b in bad))

    def test_done_to_blocked_table_edge(self):  # Req: F458 表内边放行（旗标不可辨不校验）
        self.assertEqual(ji.audit_task("t", _chain("done", "blocked")), [])

    def test_merged_collapse_done_to_closed(self):  # Req: F458 ② merged 塌缩放行
        # 合并门三路径「merged→closed 两跳同事务」只落终态任务版本（快照
        # 全史零 merged）——frm→merged→to 均在表内即放行（单源推导）
        self.assertEqual(ji.audit_task("t", _chain("done", "closed")), [])

    def test_no_merged_edge_still_flagged(self):  # Req: F458 ② 反例锚定
        # 无到 merged 出边的态不得误放塌缩通道（verify_failed→closed 表外）
        bad = ji.audit_task("t", _chain("verify_failed", "closed"))
        self.assertTrue(any("verify_failed->closed" in b for b in bad))

    def test_done_to_cancelled_direct_settle(self):  # Req: F458 ③ F36 R2 直结取消放行
        # settle_cancel 驻留 done 直结（F36 R2；真账本实例 ag-6b2c96eb-a24398 v12）
        self.assertEqual(ji.audit_task("t", _chain("done", "cancelled")), [])

    def test_bad_commit_format(self):  # Req: F458 delivery.commit 非 None 坏格式
        bad = ji.audit_task("t", [(1, _snap("done", commit="deadbeef"))])
        self.assertEqual(len(bad), 1)
        self.assertIn("delivery.commit 非 40 位 hex", bad[0])

    def test_non_str_commit_flagged(self):  # Req: F458 非 str commit 不被掩盖
        # 40 位十进制整数经 str() 可穿透 fullmatch——非 str 一律报（OCR 修复锚）
        bad = ji.audit_task("t", [(1, _snap("done", commit=1234567890123456789012345678901234567890))])
        self.assertEqual(len(bad), 1)
        self.assertIn("非 40 位 hex 字符串", bad[0])

    def test_non_dict_delivery_flagged(self):  # Req: F458 delivery 形状异常不静默跳过
        bad = ji.audit_task("t", [(1, _snap("done", delivery="corrupt"))])
        self.assertEqual(len(bad), 1)
        self.assertIn("delivery 形状异常", bad[0])

    def test_none_commit_skipped(self):  # Req: F458 None＝未交付跳过
        self.assertEqual(ji.audit_task(
            "t", [(1, _snap("todo", commit=None)),
                  (2, _snap("todo", delivery={"status": "pending"}))]), [])

    def test_good_commit_clean(self):  # Req: F458 40 位 hex 干净
        commit = "a" * 40
        self.assertEqual(ji.audit_task(
            "t", [(1, _snap("done", commit=commit))]), [])


class TestRegexInterlock(unittest.TestCase):
    """Req: F458 — 路径正则与 gitstore._RE_TASK 同串互锁（脚本不 import
    gitstore，测试锚同串防漂移）。"""

    def test_task_path_pattern_same_string(self):  # Req: F458 同串互锁
        self.assertEqual(ji._RE_TASK.pattern, gitstore._RE_TASK.pattern)

    def test_auto_edge_whitelist_is_domain_object(self):  # Req: F458 单源引用
        # 放行集直接引用 domain.ACTIVE_TASK_STATES（禁字面量副本）
        self.assertIs(ji.domain.ACTIVE_TASK_STATES, domain.ACTIVE_TASK_STATES)


if __name__ == "__main__":
    unittest.main()
