"""Req: F270 — 冻结/终态状态集 domain 单源＋cancelled 空转邮件消除。

A. 源级守卫：agorad/ 下不再出现元素恰为 {merged, closed, cancelled} 的
   容器字面量；显式豁免各带因——domain.FROZEN_TASK_STATES（定义处）、
   tasksvc._AFTER_OK（语义＝前驱放行态，F270 停止条件保留字面量）、
   serverv3.py no-op 归档同值元组（本单 paths 未含 serverv3.py，越界未
   批——待后续单收编）。
B. 六处模块常量与 domain.FROZEN_TASK_STATES 同一对象（引用而非副本）；
   终态邮件集同源（messaging.TERMINAL_MAIL 与
   DeliveryPolicy.TERMINAL_EMAIL_STATES 均引用 domain.TERMINAL_MAIL_STATES
   ——cancelled 死成员已删）。
C. cancelled 结算零邮件零调用（F241 后 TERMINAL_MAIL 无 cancelled，
   F270 调用点收闸不再空转）；merged 与 blocked 仍恰一封（零行为变化锚）。
D. ./agora 与 domain/tasksvc 对应集互锁；board_tui._bucket ↔
   adapter.buckets 已有 tests/test_board_tui 守卫（不重复）。
"""
import ast
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

from agorad import adapter, approvalsvc, authsvc, compose, domain, messaging
from agorad import tasksvc, timersvc
from agorad.tasksvc import TaskService
from tests.test_v3_mail import _Base, _GitxStub

ROOT = Path(__file__).resolve().parent.parent
_FROZEN = {"merged", "closed", "cancelled"}


# ---- A. 源级守卫 ----

def _triple_containers(py):
    """AST 扫描：元素恰为冻结三态的容器字面量（set/tuple/list，
    frozenset({...}) 的内层 Set 一并命中）。返回 (相对路径, 行号) 列表。"""
    tree = ast.parse(py.read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
            vals = [e.value for e in node.elts if isinstance(e, ast.Constant)]
            if len(node.elts) == len(vals) == 3 and set(vals) == _FROZEN:
                hits.append((str(py.relative_to(ROOT)), node.lineno))
    return hits


def _assign_value_lines(py, name):
    """模块内 target==name 的赋值语句值子树行号集（定义处豁免用）。"""
    tree = ast.parse(py.read_text(encoding="utf-8"))
    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name
                for t in node.targets):
            lines.update(sub.lineno for sub in ast.walk(node.value)
                         if hasattr(sub, "lineno"))
    return lines


def _state_notin_triples(py):
    """行级豁免锚：文件内形如 `<name>.state not in (<冻结三态>)` 的
    Compare 比较元组行号集。只锚既有同形位点（结构定位，抗行漂移）；
    折算收编后此集自然清空，同文件新增位点不入豁免（守卫照抓）。"""
    tree = ast.parse(py.read_text(encoding="utf-8"))
    out = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Compare) and len(node.ops) == 1
                and isinstance(node.ops[0], ast.NotIn)):
            continue
        if not (isinstance(node.left, ast.Attribute)
                and node.left.attr == "state"):
            continue
        for comp in node.comparators:
            if not isinstance(comp, (ast.Tuple, ast.Set, ast.List)):
                continue
            vals = [e.value for e in comp.elts
                    if isinstance(e, ast.Constant)]
            if len(comp.elts) == len(vals) == 3 and set(vals) == _FROZEN:
                out.add(comp.lineno)
    return out


class TestSourceGuard(unittest.TestCase):
    """Req: F270 (a)——冻结三态字面量零副本（定义处＋显式豁免除外）。"""

    def test_no_frozen_literal_copies(self):
        # domain 定义处豁免（按赋值行号动态定位，不硬编码行号）
        exempt = {("agorad/domain.py", ln)
                  for ln in _assign_value_lines(
                      ROOT / "agorad" / "domain.py", "FROZEN_TASK_STATES")}
        # F270 停止条件：_AFTER_OK 语义＝前驱放行态（cancelled 须非
        # dependency_failed），非冻结集——字面量保留，commit 点名
        exempt |= {("agorad/tasksvc.py", ln)
                   for ln in _assign_value_lines(
                       ROOT / "agorad" / "tasksvc.py", "_AFTER_OK")}
        # F270 边界：serverv3.py no-op 归档同值元组——paths 未含
        # serverv3.py，越界未批；行级精确豁免只锚既有位点（结构定位），
        # 收编前同文件其他新增位点不入豁免（守卫照抓）
        exempt |= {("agorad/serverv3.py", ln)
                   for ln in _state_notin_triples(
                       ROOT / "agorad" / "serverv3.py")}
        hits = []
        for py in sorted((ROOT / "agorad").rglob("*.py")):
            hits.extend(_triple_containers(py))
        leftover = [hit for hit in hits if hit not in exempt]
        self.assertEqual(leftover, [],
                         "冻结三态字面量副本（应引用 domain.FROZEN_TASK_STATES）:\n"
                         + "\n".join(f"{f}:{ln}" for f, ln in leftover))


class TestSingleSource(unittest.TestCase):
    """Req: F270 (b)——六处模块常量＝domain 冻结集同一对象（引用）。"""

    def test_module_constants_reference_domain(self):
        for name, value in (
                ("tasksvc._FROZEN", tasksvc._FROZEN),
                ("authsvc._FROZEN", authsvc._FROZEN),
                ("timersvc.TASK_TERMINAL", timersvc.TASK_TERMINAL),
                ("approvalsvc.TASK_TERMINAL", approvalsvc.TASK_TERMINAL),
                ("compose.PeerBoard._TERMINAL", compose.PeerBoard._TERMINAL),
                ("adapter._MARKS_SKIP", adapter._MARKS_SKIP)):
            self.assertIs(value, domain.FROZEN_TASK_STATES, name)

    def test_terminal_mail_set_single_source(self):
        # Req: F270 裁定2——终态邮件集单源：F241 后 cancelled 零邮件，
        # TERMINAL_EMAIL_STATES 死成员已删（选择：删除而非改 decision 分支
        # ——生产 decision 不传 task_state，零行为变化）
        self.assertIs(messaging.TERMINAL_MAIL, domain.TERMINAL_MAIL_STATES)
        self.assertIs(domain.DeliveryPolicy.TERMINAL_EMAIL_STATES,
                      domain.TERMINAL_MAIL_STATES)
        self.assertEqual(set(domain.TERMINAL_MAIL_STATES),
                         {"merged", "blocked"})  # Req: F374 closed 除名

    def test_after_ok_same_values_distinct_semantics(self):
        # Req: F270 裁定3——_AFTER_OK（前驱放行态）与冻结集同值不同义：
        # 相等断言=巧合互锁，冻结集演化时强制重审而非静默连坐
        self.assertEqual(set(tasksvc._AFTER_OK), _FROZEN)
        self.assertIsNot(tasksvc._AFTER_OK, domain.FROZEN_TASK_STATES)


# ---- C. cancelled 零空转邮件调用（真 TaskService 终态路径） ----

class TestCancelledNoIdleMail(_Base):
    """Req: F270 (c)——cancelled 结算 mail_transition 零调用、mailer 桩
    零封；merged 与 blocked 仍恰一封。"""

    def _ts(self, mail_svc):
        return TaskService(self.storage, _GitxStub(), self.oc,
                           messaging=mail_svc, home=str(self.home.path),
                           clock=self.clock)

    def _spied_svc(self):
        svc = self._svc()
        calls = []
        real = svc.mail_transition

        def spy(tid, to, text, task):
            calls.append(to)
            return real(tid, to, text, task)
        svc.mail_transition = spy
        return svc, calls

    def test_cancelled_zero_mail_transition_calls(self):  # Req: F270 (c)
        svc, calls = self._spied_svc()
        self._ts(svc).cancel(self.TID, "ses-d1", "dispatcher")
        self.assertEqual(calls, [])  # 空转调用已除（此前恒早退）
        self.assertEqual(self.mailed, [])  # F241 口径不变：零封

    def test_merged_and_blocked_still_exactly_one_mail(self):  # Req: F270 (c)
        svc, calls = self._spied_svc()
        ts = self._ts(svc)
        self.assertEqual(ts.transition(self.TID, "merged"),
                         {"ok": True, "state": "merged"})
        self.assertEqual(calls, ["merged"])
        self.assertEqual(len(self.mailed), 1)  # 恰一封
        with self.storage.uow():
            self.storage.upsert_task(self._task(id="ag-t14"))
        self.assertEqual(ts.transition("ag-t14", "blocked",
                                       delivery_failure=True),
                         {"ok": True, "state": "blocked"})
        self.assertEqual(calls, ["merged", "blocked"])
        self.assertEqual(len(self.mailed), 2)  # 仍各恰一封


# ---- D. CLI 互锁（board_tui._bucket 已有 test_board_tui 守卫，不重复） ----

_loader = importlib.machinery.SourceFileLoader("agora_cli_f270",
                                               str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli_f270", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)


class TestCliInterlock(unittest.TestCase):
    """Req: F270 (d)——./agora 仅 stdlib 禁 import agorad：字面量保留，
    测试互锁防漂移（F246 同款）。"""

    def test_cli_after_ok_matches_domain_frozen(self):  # Req: F270 (d)
        self.assertEqual(set(agora._AFTER_OK), set(domain.FROZEN_TASK_STATES))

    def test_cli_live_matches_tasksvc_active(self):  # Req: F270 (d)
        self.assertEqual(set(agora._LIVE), set(tasksvc._ACTIVE))


if __name__ == "__main__":
    unittest.main()
