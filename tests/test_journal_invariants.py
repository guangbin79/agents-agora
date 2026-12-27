"""Req: F458 — journal 不变量体检纯函数单测（内存合成版本序列，不触真机
plaza）＋脚本路径正则与 gitstore._RE_TASK 同串互锁（F290 互锁哲学）。

脚本装载＝spec_from_file_location（tests/test_checkup.py:15-17 先例）。
"""
import ast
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


# ---- Req: F459 声明面单测＋互锁锚 ----

_STATE_NAMES = (set(domain.TASK_LEGAL)
                | {s for outs in domain.TASK_LEGAL.values() for s in outs})
_SCRIPT_TREE = ast.parse(
    (REPO / "scripts" / "journal-invariants.py").read_text(encoding="utf-8"))


def _fn_name(tree, node):
    """node 所属最小跨度函数名（模块级＝None；动态定位不硬编码行号）。"""
    cands = [fn for fn in ast.walk(tree)
             if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
             and fn.lineno <= node.lineno <= fn.end_lineno]
    return (min(cands, key=lambda f: f.end_lineno - f.lineno).name
            if cands else None)


def _scan_file(path):
    """单文件绕表写点 AST：dataclasses.replace(..., state=<字面量>) 与
    task_transition(x, "merged", …) → [(kind, 函数名, 状态值)]。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (isinstance(f, ast.Attribute) and f.attr == "replace"
                and isinstance(f.value, ast.Name)
                and f.value.id == "dataclasses"):
            for kw in node.keywords:
                if kw.arg == "state" and isinstance(kw.value, ast.Constant):
                    hits.append(("replace", _fn_name(tree, node),
                                 kw.value.value))
        elif (isinstance(f, ast.Name) and f.id == "task_transition"
                and any(isinstance(a, ast.Constant) and a.value == "merged"
                        for a in node.args)):
            hits.append(("merged", _fn_name(tree, node), None))
    return hits


class TestJournalBypassDeclaration(unittest.TestCase):
    """Req: F459 — 声明面谓词真值＋7 写点常量集（与脚本原三支同构）。"""

    def test_predicate_truth_table(self):  # Req: F459 三族谓词
        ok = domain.journal_bypass_ok
        # ① 在飞态→blocked（放行集＝ACTIVE_TASK_STATES；todo 不在飞不放）
        for frm in ("dispatched", "running", "done", "verify_failed",
                    "reopened"):
            self.assertTrue(ok(frm, "blocked"), frm)
        self.assertFalse(ok("todo", "blocked"))
        # ② 塌缩＝纯表单源推导；③ F36 R2 驻留 done 直结取消（反例各一）
        self.assertTrue(ok("done", "closed"))
        self.assertFalse(ok("verify_failed", "closed"))
        self.assertTrue(ok("done", "cancelled"))
        self.assertFalse(ok("running", "cancelled"))

    def test_source_constants(self):  # Req: F459 7 写点函数名声明集
        self.assertEqual(domain.JOURNAL_BYPASS_BLOCKED_SOURCES,
                         {"bump_fail_streak"})
        self.assertEqual(domain.JOURNAL_BYPASS_MERGED_SOURCES,
                         {"deliver_ok_window", "land_window",
                          "close_out_of_band_window",
                          "finish_delivered_window"})
        self.assertEqual(domain.JOURNAL_BYPASS_CANCEL_SOURCES,
                         {"settle_cancel_window", "tail_window"})


class TestBypassWritePointAnchor(unittest.TestCase):
    """Req: F459 — 绕表写点 AST 互锁锚（test_state_sets.py 源级守卫先例，
    rglob 扫 agorad/ 全树含 application/）：写点计数/函数名对齐声明面——
    新增未声明写点即红、声明集漂移即红。已知例外：review_fail_window
    直写 done→blocked＝表内边（TASK_LEGAL 有该边，F98 旗仅
    task_transition 校验，journal 按表放行），非 journal 绕表不入声明面。"""

    def test_write_points_match_declaration(self):  # Req: F459 三族锚
        blocked, cancelled, merged = [], [], []
        for py in sorted((REPO / "agorad").rglob("*.py")):
            for kind, fn, state in _scan_file(py):
                if kind == "merged":
                    merged.append(fn)
                elif state == "blocked":
                    blocked.append(fn)
                elif state == "cancelled":
                    cancelled.append(fn)
        self.assertEqual(len(blocked), 2, blocked)  # ①族恰 2（含下例外）
        self.assertEqual(set(blocked) - domain.JOURNAL_BYPASS_BLOCKED_SOURCES,
                         {"review_fail_window"})
        self.assertEqual(len(cancelled), 2, cancelled)  # ③族恰 2
        self.assertEqual(set(cancelled),
                         set(domain.JOURNAL_BYPASS_CANCEL_SOURCES))
        self.assertEqual(len(merged), 4, merged)  # ②族恰 4
        self.assertEqual(set(merged),
                         set(domain.JOURNAL_BYPASS_MERGED_SOURCES))


class TestScriptConsumesDeclaration(unittest.TestCase):
    """Req: F459 — 断言2 常驻：零状态字面量＋_transition_ok 引声明面。"""

    def test_script_consumes_declaration(self):  # Req: F459 双口径
        body = _SCRIPT_TREE.body[0]
        doc = (body.value if isinstance(body, ast.Expr)
               and isinstance(body.value, ast.Constant) else None)
        self.assertEqual(
            [n.lineno for n in ast.walk(_SCRIPT_TREE)
             if isinstance(n, ast.Constant) and n is not doc
             and isinstance(n.value, str) and n.value in _STATE_NAMES], [])
        fn = next(n for n in ast.walk(_SCRIPT_TREE)
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "_transition_ok")
        self.assertTrue(any(isinstance(n, ast.Attribute)
                            and n.attr == "journal_bypass_ok"
                            for n in ast.walk(fn)))


if __name__ == "__main__":
    unittest.main()
