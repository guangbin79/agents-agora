"""纯 principal/session 身份模型契约（Req: F314）。

先红后绿：公开形钉死于此；AST 扫描锁纯度——仅许 stdlib＋agorad.api，
禁 HTTP/SQL/subprocess/文件/宿主 I/O。
"""
import ast
import sys
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.model import (
    Principal,
    Role,
    SessionBinding,
    can_execute_approval,
    can_reply_approval,
    escalation_target,
    validate_bind,
    worker_principal_for_task,
)

ROOT = Path(__file__).resolve().parent.parent.parent


def _bind(current=None, target="p1", session="s1", version=0, **kw):
    kw.setdefault("actor_principal_id", "p1")
    kw.setdefault("actor_role", Role.DISPATCHER)
    return validate_bind(current, target, session, version, **kw)


class TestRole(unittest.TestCase):
    def test_role_values_pinned(self):  # Req: F314
        self.assertEqual({r.name: r.value for r in Role},
                         {"ROOT": "root", "DISPATCHER": "dispatcher",
                          "WORKER": "worker"})


class TestDataclasses(unittest.TestCase):
    def test_principal_frozen(self):  # Req: F314
        p = Principal(id="p1", role=Role.DISPATCHER)
        self.assertEqual((p.id, p.role), ("p1", Role.DISPATCHER))
        self.assertTrue(Principal.__dataclass_params__.frozen)
        with self.assertRaises(AttributeError):
            p.id = "p2"  # frozen 不可变

    def test_session_binding_frozen_default_active(self):  # Req: F314
        b = SessionBinding(principal_id="p1", session_id="s1", version=3)
        self.assertEqual((b.principal_id, b.session_id, b.version, b.active),
                         ("p1", "s1", 3, True))
        self.assertTrue(SessionBinding.__dataclass_params__.frozen)
        with self.assertRaises(AttributeError):
            b.version = 4


class TestWorkerPrincipal(unittest.TestCase):
    def test_generate_stable_existing_passthrough(self):  # Req: F314
        self.assertEqual(worker_principal_for_task("t1"), "pr-worker-t1")
        self.assertEqual(worker_principal_for_task("t1"),
                         worker_principal_for_task("t1"))  # 同 task 重派稳定
        self.assertNotEqual(worker_principal_for_task("t1"),
                            worker_principal_for_task("t2"))  # 不同 task 不同
        self.assertEqual(worker_principal_for_task("t1", "pr-worker-t1"),
                         "pr-worker-t1")
        self.assertEqual(worker_principal_for_task("t1", "pr-legacy"),
                         "pr-legacy")  # 非空一律原样返回

    def test_empty_inputs_rejected(self):  # Req: F314
        for task_id, existing in (("", None), ("t1", ""), ("", "pr-x")):
            with self.assertRaises(ApiError) as cm:
                worker_principal_for_task(task_id, existing)
            self.assertEqual(cm.exception.code, "invalid_argument",
                             (task_id, existing))


class TestValidateBind(unittest.TestCase):
    def test_first_bind_creates_version_one(self):  # Req: F314
        b = _bind(None, target="p1", session="s1", version=0)
        self.assertEqual(b, SessionBinding("p1", "s1", 1, True))

    def test_version_mismatch_rejected(self):  # Req: F314
        with self.assertRaises(ApiError) as cm:
            _bind(None, version=1)  # 首绑仅许 expected=0
        self.assertEqual(cm.exception.code, "version_conflict")
        cur = SessionBinding("p1", "s1", 2)
        with self.assertRaises(ApiError) as cm:
            _bind(cur, version=1)  # 续绑 version 必须相等
        self.assertEqual(cm.exception.code, "version_conflict")

    def test_current_state_invalid_rejected(self):  # Req: F314
        with self.assertRaises(ApiError) as cm:
            _bind(SessionBinding("p2", "s1", 1), target="p1", version=1)
        self.assertEqual(cm.exception.code, "state_conflict")  # 主体不匹配
        cur = SessionBinding("p1", "s1", 1, active=False)
        with self.assertRaises(ApiError) as cm:
            _bind(cur, version=1)
        self.assertEqual(cm.exception.code, "state_conflict")  # 非 active

    def test_actor_rules_root_proxy_self_bind(self):  # Req: F314
        with self.assertRaises(ApiError) as cm:
            _bind(None, target="p1", actor_principal_id="p9",
                  actor_role=Role.DISPATCHER)  # 非 root 代他人
        self.assertEqual(cm.exception.code, "unauthorized")
        b = _bind(None, target="p1", session="s9",
                  actor_principal_id="p1", actor_role=Role.WORKER)  # 自绑放行
        self.assertEqual(b.version, 1)
        b2 = _bind(None, target="p1", actor_principal_id="root-main",
                   actor_role=Role.ROOT)  # root 代绑（注册表校验归调用方）
        self.assertEqual(b2, SessionBinding("p1", "s1", 1, True))

    def test_occupying_rules(self):  # Req: F314
        for kw in ({"occupying_principal_id": "p2",
                    "occupying_principal_role": Role.DISPATCHER},
                   {"occupying_principal_id": "p2"}):  # 占用者角色缺失≠root
            with self.assertRaises(ApiError) as cm:
                _bind(None, **kw)
            self.assertEqual(cm.exception.code, "state_conflict", kw)
        b = _bind(None, occupying_principal_id="root-main",
                  occupying_principal_role=Role.ROOT)  # 占用者为 root 不占
        self.assertEqual(b.version, 1)
        b2 = _bind(None, occupying_principal_id="p1",
                   occupying_principal_role=Role.WORKER)  # 同 target 不算占用
        self.assertEqual(b2.version, 1)

    def test_idempotent_and_increment(self):  # Req: F314
        cur = SessionBinding("p1", "s1", 3)
        self.assertIs(_bind(cur, target="p1", session="s1", version=3), cur)
        b = _bind(cur, target="p1", session="s2", version=3)  # 换 session 递增
        self.assertEqual(b, SessionBinding("p1", "s2", 4, True))

    def test_empty_target_rejected(self):  # Req: F314
        for target, session in (("", "s1"), ("p1", "")):
            with self.assertRaises(ApiError) as cm:
                _bind(None, target=target, session=session)
            self.assertEqual(cm.exception.code, "invalid_argument",
                             (target, session))


class TestApprovalPredicates(unittest.TestCase):
    def test_approval_and_escalation_rules(self):  # Req: F314
        self.assertTrue(can_reply_approval("root-x", Role.ROOT, "p1"))
        self.assertTrue(can_reply_approval("p1", Role.DISPATCHER, "p1"))
        self.assertFalse(can_reply_approval("p2", Role.DISPATCHER, "p1"))
        self.assertFalse(can_reply_approval("p1", Role.WORKER, "p1"))
        self.assertFalse(can_reply_approval("p2", Role.WORKER, "p1"))
        self.assertFalse(can_execute_approval("p1", "p1"))  # 自申请自执行禁
        self.assertTrue(can_execute_approval("p1", "p2"))
        self.assertEqual(escalation_target(None, Role.DISPATCHER), "root")
        self.assertEqual(escalation_target("", Role.DISPATCHER), "root")
        self.assertEqual(escalation_target("p1", Role.WORKER), "root")
        self.assertEqual(escalation_target("p1", Role.DISPATCHER), "p1")
        self.assertEqual(escalation_target("p1", Role.ROOT), "p1")


class TestPurity(unittest.TestCase):
    def test_model_imports_stdlib_and_api_only(self):  # Req: F314
        allowed = {"agorad/model/identity.py": {"agorad.api"},
                   "agorad/model/__init__.py": {"agorad.model", "agorad.api"}}
        for rel, ok in allowed.items():
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = ([a.name for a in node.names]
                         if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom)
                         else [])
                for name in names:
                    self.assertTrue(name.split(".")[0] in sys.stdlib_module_names
                                    or any(name == p or name.startswith(p + ".")
                                           for p in ok),
                                    f"{rel}: 非法 import {name}")

    def test_model_zero_io_markers(self):  # Req: F314
        for rel in ("agorad/model/identity.py", "agorad/model/__init__.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            for marker in ("subprocess", "socket", "urllib", "sqlite3",
                           "requests", "urlopen", "open(", "Path("):
                self.assertNotIn(marker, text, f"{rel}: 禁 I/O 字样 {marker}")


if __name__ == "__main__":
    unittest.main()
