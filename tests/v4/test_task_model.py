"""纯 task 域模型契约（Req: F326）。先红后绿；AST 锁纯度——仅许 stdlib＋agorad.api，禁 I/O。"""
import ast
import sys
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.model import (
    TaskCreateSpec, TaskResource, TaskState, can_update_field,
    transition_task, validate_after,
)

ROOT = Path(__file__).resolve().parent.parent.parent

STATES = ("todo", "dispatched", "running", "done", "verify_failed",
          "reopened", "blocked", "merged", "closed", "cancelled")

EDGES = {  # Req: F326 合法迁移矩阵（closed/cancelled 无出边）
    "todo": {"dispatched", "cancelled"},
    "blocked": {"dispatched", "cancelled"},
    "dispatched": {"running", "blocked", "cancelled"},  # blocked 边 Req: F341
    "running": {"done", "cancelled"},
    "verify_failed": {"running", "blocked", "cancelled"},
    "reopened": {"running", "blocked", "cancelled"},
    "done": {"verify_failed", "reopened", "blocked", "merged", "cancelled"},
    "merged": {"closed"},
    "closed": set(), "cancelled": set(),
}


def _task(state=TaskState.TODO, **kw):
    fields = dict(id="t1", version=0, title="T1", goal="g",
                  owner_principal_id="p1")
    fields.update(kw)
    return TaskResource(state=state, **fields)


class TestShapes(unittest.TestCase):
    def test_resource_frozen_and_defaults(self):  # Req: F326
        self.assertTrue(TaskResource.__dataclass_params__.frozen)
        self.assertEqual({s.name: s.value for s in TaskState},
                         {s.upper(): s for s in STATES})  # 词汇表钉死
        t = _task()
        self.assertEqual((t.assignee_principal_id, t.after, t.project_dir,
                          t.target_branch, t.model, t.group),
                         (None, (), None, None, None, None))
        self.assertEqual(t.review_policy,
                         {"mode": "verify_only", "policy_version": 1})
        self.assertEqual((t.verify, t.delivery, t.created_at_ms,
                          t.updated_at_ms), ({}, {}, 0, 0))
        with self.assertRaises(AttributeError):
            t.title = "x"  # frozen 不可变
        b = _task()
        t.verify["cmd"] = t.delivery["sha"] = "x"  # dict 默认不共享
        t.review_policy["mode"] = "reviewed"
        self.assertEqual((b.verify, b.delivery, b.review_policy),
                         ({}, {}, {"mode": "verify_only", "policy_version": 1}))

    def test_timestamp_type_strict(self):  # Req: F326 — int 且拒 bool
        for field, bad in (("created_at_ms", True), ("created_at_ms", 1.0), ("created_at_ms", "7"),
                           ("updated_at_ms", False), ("updated_at_ms", 2.5)):
            with self.assertRaises(ApiError) as cm:
                _task(**{field: bad})
            self.assertEqual(cm.exception.code, "invalid_argument")
        t = _task(created_at_ms=7, updated_at_ms=9)
        self.assertEqual((t.created_at_ms, t.updated_at_ms), (7, 9))

    def test_create_spec_frozen_and_defaults(self):  # Req: F326
        spec = TaskCreateSpec(goal="g")
        self.assertEqual((spec.goal, spec.title, spec.group), ("g", "", None))
        self.assertEqual((spec.execution, spec.verify, spec.delivery), ({}, {}, {}))
        self.assertTrue(TaskCreateSpec.__dataclass_params__.frozen)
        with self.assertRaises(AttributeError):
            spec.goal = "x"
        a, b = TaskCreateSpec(goal="g"), TaskCreateSpec(goal="g")
        a.verify["cmd"] = "pytest"
        self.assertEqual(b.verify, {})  # dict 默认不共享


class TestTransition(unittest.TestCase):
    def test_matrix_and_strictness(self):  # Req: F326 — 逐边合法＋全对逐格非法＋参数严
        t0 = _task()
        for bad in (True, False, 1.0, "7", None):  # now_ms 严格 int 拒 bool
            with self.assertRaises(ApiError) as cm:
                transition_task(t0, TaskState.DISPATCHED, bad)
            self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual((t0.version, t0.state.value), (0, "todo"))  # 失败无痕
        with self.assertRaises(ApiError) as cm:  # to 必须是 TaskState
            transition_task(t0, "done", 1)
        self.assertEqual(cm.exception.code, "invalid_argument")
        for src in STATES:
            for dst in STATES:
                t = _task(state=TaskState(src), version=5)
                if dst in EDGES[src]:
                    t = transition_task(t, TaskState(dst), 1234)
                    self.assertEqual((t.version, t.state.value,
                                      t.updated_at_ms, t.created_at_ms),
                                     (6, dst, 1234, 0), msg=f"{src}→{dst}")
                else:
                    with self.assertRaises(ApiError) as cm:
                        transition_task(t, TaskState(dst), 1234)
                    self.assertEqual(cm.exception.code, "state_conflict")
                    self.assertEqual((t.version, t.state.value), (5, src))


class TestValidateAfter(unittest.TestCase):
    @staticmethod
    def _existing(after_map):
        return {tid: _task(id=tid, after=aft) for tid, aft in after_map.items()}

    def test_allowed_single_and_cap(self):  # Req: F326 — None/空/单前驱放行；>1 拒
        self.assertEqual(validate_after("t", None, {}), ())
        self.assertEqual(validate_after("t", (), {}), ())
        self.assertEqual(
            validate_after("t", ("a",), self._existing({"a": ()})), ("a",))
        with self.assertRaises(ApiError) as cm:
            validate_after("t", ("a", "b"),
                           self._existing({"a": (), "b": ()}))
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_missing_predecessor_not_found(self):  # Req: F326
        with self.assertRaises(ApiError) as cm:
            validate_after("t", ("ghost",), {})
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(ApiError) as cm:  # 链深处缺失同样 not_found
            validate_after("t", ("a",), self._existing({"a": ("ghost",)}))
        self.assertEqual(cm.exception.code, "not_found")

    def test_cycle_and_diamond(self):  # Req: F326 — 自身/沿链回环/死链拒；菱形汇合放行
        with self.assertRaises(ApiError) as cm:
            validate_after("t", ("t",), {})
        self.assertEqual(cm.exception.code, "state_conflict")
        for after_map in ({"a": ("b",), "b": ("t",)},  # 沿链回指 t
                          {"a": ("b",), "b": ("a",)}):  # a↔b 死链拒接入
            with self.assertRaises(ApiError) as cm:
                validate_after("t", ("a",), self._existing(after_map))
            self.assertEqual(cm.exception.code, "state_conflict")
        ex = self._existing({"a": ("x", "y"), "x": ("z",), "y": ("z",), "z": ()})
        self.assertEqual(validate_after("t", ("a",), ex), ("a",))

    def test_long_chain_explicit_stack(self):  # Req: F326 — 禁递归
        n = 3000  # > 默认递归限 1000
        chain = {f"a{i}": (f"a{i + 1}",) for i in range(n)}
        chain[f"a{n}"] = ()
        self.assertEqual(
            validate_after("t", ("a0",), self._existing(chain)), ("a0",))
        chain[f"a{n}"] = ("t",)  # 链尾回指 t
        with self.assertRaises(ApiError) as cm:
            validate_after("t", ("a0",), self._existing(chain))
        self.assertEqual(cm.exception.code, "state_conflict")


class TestCanUpdateField(unittest.TestCase):
    PLAN = ("title", "group", "goal", "execution", "verify", "delivery")
    GATE = ("verify.cmd", "verify.timeout_ms", "review_cmd")
    IMMUTABLE = ("id", "owner_principal_id", "created_at_ms", "waiting_on")
    TERMINAL = ("merged", "closed", "cancelled")

    def _expect(self, name, state, in_gate):  # Req: F326 契约逐格期望
        if state in self.TERMINAL or in_gate:
            return False
        if name in self.IMMUTABLE:
            return False
        if name == "after" or name in self.PLAN:
            return state == "todo"
        if name in self.GATE:
            return True  # 非冻结（非终态）且非 in_gate
        return False  # 未列名（review_policy/state/version 等）不可变

    def test_full_matrix(self):  # Req: F326 — 字段×状态×in_gate 逐格
        names = (*self.PLAN, *self.GATE, "after", *self.IMMUTABLE,
                 "review_policy", "state")
        for name in names:
            for state in STATES:
                for in_gate in (False, True):
                    self.assertEqual(
                        can_update_field(name, TaskState(state), in_gate),
                        self._expect(name, state, in_gate),
                        msg=f"{name}@{state},in_gate={in_gate}")
        self.assertEqual(TaskCreateSpec(goal="g", group="grp").group, "grp")
        self.assertEqual(_task(group="grp").group, "grp")  # group 独立存在


class TestPurity(unittest.TestCase):
    def test_purity(self):  # Req: F326 — import 面与 I/O 字样双锁
        allowed = {"agorad/model/task.py": {"agorad.api"},
                   "agorad/model/__init__.py": {"agorad.model", "agorad.api"}}
        for rel, ok in allowed.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(text)):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                for name in names:
                    self.assertTrue(name.split(".")[0] in sys.stdlib_module_names
                                    or any(name == p or name.startswith(p + ".")
                                           for p in ok),
                                    f"{rel}: 非法 import {name}")
            for marker in ("subprocess", "socket", "urllib", "sqlite3",
                           "requests", "urlopen", "open(", "Path("):
                self.assertNotIn(marker, text, f"{rel}: 禁 I/O 字样 {marker}")


if __name__ == "__main__":
    unittest.main()
