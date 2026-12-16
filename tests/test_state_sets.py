"""Req: F290 — 在飞/判僵/等待终态三组状态集＋20 分钟判僵阈 domain 单源；
Req: F400——CLI 半边改钉 v4（TERMINAL＝v4 终态集＋blocked，stdlib 半边退役）。

A. 对象同一性：在飞六态五副本、判僵五态两副本、等待终态三副本、
   可重建态同值异名（timersvc.WORKER_FIRE_STATES）——全部改引
   domain 单一对象（引用而非值副本）。
B. 源级守卫（AST）：agorad/ 下不再出现元素恰为在飞六态的容器字面量
   （domain.py 定义处豁免）。
C. 阈值互锁：毫秒副本同值；秒制副本（adapter）换算互锁。
D. CLI 互锁：./agora TERMINAL＝v4 服务端终态集＋blocked（F400 取代
   F290(d) 的 WAIT_DONE_STATES 互锁——v3 domain 半边随 CLI 迁 v4 退役）。
"""
import ast
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

from agorad import adapter, authsvc, domain, healthsvc, serverv3, tasksvc
from agorad import timersvc

from tests.test_terminal_sets import _assign_value_lines

ROOT = Path(__file__).resolve().parent.parent
_ACTIVE = {"dispatched", "running", "done", "verify_failed",
           "reopened", "blocked"}


# ---- B. 源级守卫 ----

def _active_containers(py):
    """AST 扫描：元素恰为在飞六态的容器字面量（set/tuple/list，
    frozenset({...}) 的内层 Set 一并命中）。返回 (相对路径, 行号) 列表。"""
    tree = ast.parse(py.read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
            vals = [e.value for e in node.elts if isinstance(e, ast.Constant)]
            if len(node.elts) == len(vals) == 6 and set(vals) == _ACTIVE:
                hits.append((str(py.relative_to(ROOT)), node.lineno))
    return hits


class TestSourceGuard(unittest.TestCase):
    """Req: F290 (b)——在飞六态字面量零副本（domain 定义处除外）。"""

    def test_no_active_literal_copies(self):  # Req: F290 (b)
        # domain 定义处豁免（按赋值行号动态定位，不硬编码行号）
        exempt = {("agorad/domain.py", ln)
                  for ln in _assign_value_lines(
                      ROOT / "agorad" / "domain.py", "ACTIVE_TASK_STATES")}
        hits = []
        for py in sorted((ROOT / "agorad").rglob("*.py")):
            hits.extend(_active_containers(py))
        leftover = [hit for hit in hits if hit not in exempt]
        self.assertEqual(leftover, [],
                         "在飞六态字面量副本（应引用 domain.ACTIVE_TASK_STATES）:\n"
                         + "\n".join(f"{f}:{ln}" for f, ln in leftover))


# ---- A. 对象同一性 ----

class TestSingleSource(unittest.TestCase):
    """Req: F290 (a)——各副本＝domain 单源同一对象（引用而非值副本）。"""

    def test_active_states_reference_domain(self):  # Req: F290 (a)
        for name, value in (
                ("tasksvc._ACTIVE", tasksvc._ACTIVE),
                ("authsvc._ACTIVE", authsvc._ACTIVE),
                ("healthsvc._ACTIVE", healthsvc._ACTIVE),
                ("serverv3._PULL_STATES", serverv3._PULL_STATES),
                ("serverv3._ACTIVE", serverv3._ACTIVE)):
            self.assertIs(value, domain.ACTIVE_TASK_STATES, name)

    def test_stale_states_same_object(self):  # Req: F290 (a)
        self.assertIs(adapter._STALE_STATES, domain.STALE_TASK_STATES)
        self.assertIs(healthsvc._STALE_STATES, domain.STALE_TASK_STATES)

    def test_wait_done_states_same_object(self):  # Req: F290 (a)
        for name, value in (
                ("tasksvc._WAIT_DONE", tasksvc._WAIT_DONE),
                ("tasksvc._TERMINAL_NOTIFY", tasksvc._TERMINAL_NOTIFY),
                ("healthsvc._WAIT_DONE", healthsvc._WAIT_DONE)):
            self.assertIs(value, domain.WAIT_DONE_STATES, name)

    def test_worker_fire_states_reference_rebuildable(self):  # Req: F290 (a)
        self.assertIs(timersvc.WORKER_FIRE_STATES,
                      domain.REBUILDABLE_TASK_STATES)


# ---- C. 阈值互锁 ----

class TestStaleThreshold(unittest.TestCase):
    """Req: F290 (c)——20 分钟判僵阈单源 domain.STALE_AFTER_MS；
    秒制副本换算互锁（v2 镜像与仅 stdlib 面不 import agorad）。"""

    def test_ms_copies_equal_domain(self):  # Req: F290 (c)
        self.assertEqual(healthsvc.STALE_AFTER_MS, domain.STALE_AFTER_MS)
        self.assertEqual(tasksvc._STALE_AFTER_MS, domain.STALE_AFTER_MS)

    def test_second_copies_convert(self):  # Req: F290 (c)
        self.assertEqual(adapter._STALE_AFTER, domain.STALE_AFTER_MS // 1000)


# ---- D. CLI 互锁（./agora 字面锚；F400 起 agora 可 import agorad.client_v4，
# 「仅 stdlib 禁 import agorad」半边由 F400 取代退役） ----

_loader = importlib.machinery.SourceFileLoader("agora_cli_f290",
                                               str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli_f290", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)


class TestCliInterlock(unittest.TestCase):
    """Req: F400——./agora TERMINAL＝v4 服务端终态集＋blocked（出口集：
    worker 提问唤醒派发方的方式，派发方契约与服务端终态集不同）；
    _STALE_AFTER 随客户端判僵删除而退役（F400：classification 服务端
    doctor() 单源）。"""

    def test_cli_terminal_matches_v4_terminal_plus_blocked(self):  # Req: F400
        from agorad.model import TaskState
        server_terminal = {s.value for s in TaskState
                           if s.value in ("merged", "closed", "cancelled")}
        self.assertEqual(set(agora.TERMINAL), server_terminal | {"blocked"})


if __name__ == "__main__":
    unittest.main()
