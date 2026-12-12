"""Req: F318 — IdentityService 签发/委派/轮换/撤销/worker 身份测试。"""

import ast
import dataclasses
import hashlib
import json
import os
import stat
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.application.identity import (CredentialView, IdentityService,
                                          IdentityStore)
from agorad.application.operation import OperationService
from agorad.gitstore import CredentialV4, GitStore
from agorad.model import worker_principal_for_task
from tests import v3_harness as harness

ROOT = Path(__file__).resolve().parent.parent.parent
BOOT = "pr-root-bootstrap"


class _TwoPhase:
    """前 after 次照常，后走 override——模拟 pre-read↔UoW 并发窗。"""

    def __init__(self, inner, after, override):
        self._i, self._a, self._o, self._n = inner, after, override, 0

    def credential_for_session(self, pid, sid):
        self._n += 1
        return (self._o(pid, sid) if self._n > self._a
                else self._i.credential_for_session(pid, sid))

    def __getattr__(self, name):
        return getattr(self._i, name)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = 1_700_000_000_000
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.svc = IdentityService(self.store, self.ops,
                                   home=self.home.path,
                                   clock=lambda: self.now)
        with self.store.uow():  # 委派目标常备：非 root principal
            self.store.put_principal("pr-d1", "dispatcher")

    def _read(self, rel):
        return (self.home.path / rel).read_bytes()

    def _leaf_dirs(self):
        boot = self.home.path / "bootstrap"
        return sorted(str(p.relative_to(self.home.path)) for p in
                      boot.rglob("*/v*") if p.is_dir()) if boot.exists() \
            else []

    def _reject(self, fn, code, msg_part=None):
        with self.assertRaises(ApiError) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code)
        if msg_part:
            self.assertIn(msg_part, ctx.exception.message)

    def _live(self, pid, sid=None):
        return self.store.credential_for_session(pid, sid)

    def _wrap(self, after, override):
        self.svc = IdentityService(_TwoPhase(self.store, after, override),
                                   self.ops, home=self.home.path,
                                   clock=lambda: self.now)


class TestIssue(_Base):
    def test_issue_new_principal_dir_shape_and_pointer(self):  # Req: F318
        v = self.svc.issue_dispatcher(BOOT, "root", None, "ses-1", "op-i1")
        self.assertTrue(v.principal_id.startswith("pr-dispatcher-"))
        self.assertEqual((v.session_id, v.role, v.version),
                         ("ses-1", "dispatcher", 1))  # role 继承＋首版本
        self.assertIs(type(v.created_at_ms), int)
        self.assertEqual(v.created_at_ms, self.now)  # clock exact int
        d = f"bootstrap/{v.principal_id}/ses-1/v0"
        self.assertEqual((v.pointer_file, v.token_file),
                         (f"{d}/credential.json", f"{d}/credential.token"))
        self.assertEqual(sorted(os.listdir(self.home.path / d)),
                         ["credential.json", "credential.token"])
        self.assertEqual(
            stat.S_IMODE(os.stat(self.home.path / v.token_file).st_mode),
            0o600)
        self.assertEqual(self.store.get_principal(v.principal_id),
                         {"principal_id": v.principal_id,
                          "role": "dispatcher"})
        pointer = json.loads(self._read(v.pointer_file))
        self.assertEqual(set(pointer), {"version", "principal_id",
                                        "session_id", "token_file",
                                        "expires_at_ms"})
        self.assertEqual(pointer["expires_at_ms"], self.now + 3_600_000)
        token = self._read(v.token_file).decode()  # 零 token 明文外泄
        self.assertNotIn(token, self._read(v.pointer_file).decode())
        self.assertNotIn(token, json.dumps(dataclasses.asdict(v)))

    def test_actor_and_delegation_conflicts(self):  # Req: F318
        self._reject(lambda: self.svc.issue_dispatcher(  # 非 root 三入口 403
            "pr-d1", "dispatcher", None, "ses-1", "op-x"), "unauthorized")
        self._reject(lambda: self.svc.issue_root(
            "pr-d1", "dispatcher", None, "op-x"), "unauthorized")
        self._reject(lambda: self.svc.rotate_root(
            "pr-d1", "dispatcher", "op-x"), "unauthorized")
        self.assertEqual(self._leaf_dirs(), [])
        self.svc.bootstrap_root()
        v = self.svc.issue_dispatcher(  # 委派既有非 root principal
            BOOT, "root", "pr-d1", "ses-1", "op-a")
        self.assertEqual((v.principal_id, v.role), ("pr-d1", "dispatcher"))
        old = self._read(v.token_file)
        self._reject(lambda: self.svc.issue_dispatcher(  # 缺席 principal
            BOOT, "root", "pr-absent", "ses-1", "op-x"), "state_conflict")
        self._reject(lambda: self.svc.issue_dispatcher(  # root principal
            BOOT, "root", BOOT, "ses-1", "op-x"), "state_conflict")
        self._reject(lambda: self.svc.issue_dispatcher(  # live 同对
            BOOT, "root", "pr-d1", "ses-1", "op-b"), "state_conflict")
        self.assertEqual(self._leaf_dirs(),
                         ["bootstrap/pr-d1/ses-1/v0",
                          "bootstrap/pr-root-bootstrap/root/v0"])
        self.assertEqual(self._read(v.token_file), old)  # 旧 live 原样
        v = self.svc.issue_root(  # issue_root：None 新主体／live 指 rotate
            BOOT, "root", None, "op-r1")
        self.assertTrue(v.principal_id.startswith("pr-root-"))
        self.assertIsNone(v.session_id)
        self.assertEqual((v.role, v.version), ("root", 1))
        self.assertIn("/root/v0/", v.pointer_file)
        self.assertEqual(self.store.get_principal(v.principal_id)["role"],
                         "root")
        self._reject(lambda: self.svc.issue_root(  # 已有 live 指向 rotate
            BOOT, "root", BOOT, "op-x"), "state_conflict", "rotate_root")
        self._reject(lambda: self.svc.issue_root(  # 目标非 root principal
            BOOT, "root", "pr-d1", "op-x"), "state_conflict")

    def test_replay_returns_first_view_no_new_secret(self):  # Req: F318
        v1 = self.svc.issue_dispatcher(BOOT, "root", None, "ses-1", "op-r")
        token = self._read(v1.token_file)
        v2 = self.svc.issue_dispatcher(BOOT, "root", None, "ses-1", "op-r")
        self.assertEqual(v1, v2)  # 重放返回首 view
        self.assertEqual(self._read(v1.token_file), token)
        self.assertEqual(len(self._leaf_dirs()), 1)  # 零新 secret 目录
        seed = self.svc.issue_dispatcher(BOOT, "root", "pr-d1", "ses-old",
                                         "op-a")
        old = self._read(seed.token_file)
        ghost = CredentialV4(principal_id="pr-d1", session_id="ses-new",
                             role="dispatcher", token_sha256=hashlib.sha256(b"x").hexdigest(),
                             version=1, created_at_ms=self.now)
        self._wrap(1, lambda pid, sid: ghost)
        self._reject(lambda: self.svc.issue_dispatcher(
            BOOT, "root", "pr-d1", "ses-new", "op-b"), "state_conflict")
        leaves = self._leaf_dirs()
        self.assertIn("bootstrap/pr-d1/ses-old/v0", leaves)
        self.assertNotIn("bootstrap/pr-d1/ses-new/v0", leaves)  # 新目录已清
        self.assertEqual(self._read(seed.token_file), old)


class TestRotate(_Base):
    def test_bootstrap_fixed_pid_zero_resign(self):  # Req: F318
        v1 = self.svc.bootstrap_root()
        self.assertEqual((v1.principal_id, v1.session_id, v1.role),
                         (BOOT, None, "root"))
        self.assertEqual(v1.pointer_file,
                         f"bootstrap/{BOOT}/root/v0/credential.json")
        snap = {f: self._read(f) for f in (v1.token_file, v1.pointer_file)}
        v2 = self.svc.bootstrap_root()  # live 重入：零重签零文件变化
        self.assertEqual(v1, v2)
        self.assertEqual({f: self._read(f)
                          for f in (v1.token_file, v1.pointer_file)}, snap)
        self.assertEqual(len(self._leaf_dirs()), 1)
        text = (ROOT / "agorad" / "serverv3.py").read_text(encoding="utf-8")
        self.assertNotIn("bootstrap_root", text)  # 内部专用不入 HTTP 面
        self.assertNotIn("create_worker_identity", text)

    def test_rotate_caller_only_others_unaffected(self):  # Req: F318
        a = self.svc.bootstrap_root()
        old_sha = self._live(BOOT).token_sha256
        b = self.svc.issue_root(BOOT, "root", None, "op-b")
        b_before = self._live(b.principal_id)
        v = self.svc.rotate_root(BOOT, "root", "op-ra")
        self.assertGreater(v.version, a.version)  # 墓碑＋新牌双跳
        self.assertIsNone(v.session_id)
        self.assertIn("/root/v1/", v.pointer_file)
        self.assertNotEqual(self._live(BOOT).token_sha256, old_sha)  # 旧撤
        self.assertIsNotNone(self.store.get_operation(
            BOOT, "rotate_root", "op-ra"))
        self.assertFalse(os.path.exists(  # 旧目录 v0 已清
            self.home.path / f"bootstrap/{BOOT}/root/v0"))
        b_after = self._live(b.principal_id)  # 他 root 元数据不变
        self.assertEqual((b_after.version, b_after.created_at_ms),
                         (b_before.version, b_before.created_at_ms))

    def test_rotate_version_conflict_keeps_old_token(self):  # Req: F318
        a = self.svc.bootstrap_root()
        old = self._read(a.token_file)
        drifted = dataclasses.replace(self._live(BOOT),
                                      version=self._live(BOOT).version + 1)
        self._wrap(1, lambda pid, sid: drifted)  # CAS 读到漂移版本
        self._reject(lambda: self.svc.rotate_root(BOOT, "root", "op-ra"),
                     "version_conflict")
        self.assertEqual(self._read(a.token_file), old)  # 旧 live 原样
        self.assertEqual(self._leaf_dirs(), [f"bootstrap/{BOOT}/root/v0"])


class TestRevokeWorker(_Base):
    def test_revoke_root_or_self_idempotent(self):  # Req: F318
        v = self.svc.issue_dispatcher(BOOT, "root", "pr-d1", "ses-1", "op-i")
        out = self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root", "op-r")
        self.assertEqual(out, {"revoked": True})
        self._reject(lambda: self.svc.revoke_session(  # 他人 403
            "pr-d1", "ses-1", "pr-other", "worker", "op-x"), "unauthorized")
        self.assertIsNone(self._live("pr-d1", "ses-1"))  # tombstone
        self.assertFalse(os.path.exists(self.home.path / v.token_file))
        self.assertEqual(self._leaf_dirs(), [])  # 旧目录已清
        out2 = self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root",
                                       "op-r2")
        self.assertEqual(out2, {"revoked": False})  # 重撤幂等
        self.svc.bootstrap_root()  # root 牌（session=None）自撤
        self.assertEqual(self.svc.revoke_session(BOOT, None, BOOT, "root",
                                                 "op-r3"), {"revoked": True})
        self.assertIsNone(self._live(BOOT))

    def test_worker_stable_principal_new_paths(self):  # Req: F318
        v1 = self.svc.create_worker_identity("ag-1", "ses-1")
        v2 = self.svc.create_worker_identity("ag-1", "ses-2")
        self.assertEqual(v1.principal_id, worker_principal_for_task("ag-1"))
        self.assertEqual(v1.principal_id, v2.principal_id)  # 同 task 复用
        self.assertEqual((v1.role, v2.role), ("worker", "worker"))
        self.assertNotEqual(v1.pointer_file, v2.pointer_file)
        self.assertNotEqual(self._read(v1.token_file),
                            self._read(v2.token_file))
        self._reject(lambda: self.svc.create_worker_identity(  # live 同对
            "ag-1", "ses-1"), "state_conflict")

    def test_view_protocol_and_purity(self):  # Req: F318
        v = self.svc.bootstrap_root()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            v.version = 2
        self.assertEqual(set(dataclasses.asdict(v)), {
            "principal_id", "session_id", "role", "version", "created_at_ms",
            "pointer_file", "token_file"})
        self.assertFalse(hasattr(v, "token"))
        self.assertIsInstance(self.store, IdentityStore)  # Protocol 同形
        text = (ROOT / "agorad" / "application" / "identity.py").read_text(
            encoding="utf-8")
        self.assertNotIn("GitStore", text)  # 源码零具体存储类
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.ImportFrom) and node.module
                    and node.module.startswith("agorad.gitstore")):
                self.assertTrue(
                    all(a.name != "GitStore" for a in node.names))  # AST

    def test_segments_ops_and_validation(self):  # Req: F318
        self._reject(lambda: self.svc.issue_dispatcher(
            BOOT, "root", "p:a", "ses-1", "op-x"), "invalid_argument")
        self._reject(lambda: self.svc.issue_dispatcher(
            BOOT, "root", None, "ses/../1", "op-x"), "invalid_argument")
        self._reject(lambda: self.svc.issue_dispatcher(  # 保留哨兵段
            BOOT, "root", None, "root", "op-x"), "invalid_argument")
        self._reject(lambda: self.svc.revoke_session(
            "pr:x", "ses-1", BOOT, "root", "op-x"), "invalid_argument")
        self.assertEqual(self._leaf_dirs(), [])
        self.svc.issue_dispatcher(BOOT, "root", "pr-d1", "ses-1", "op-i")
        self.assertIsNotNone(self.store.get_operation(  # 键＝签发者
            BOOT, "issue_dispatcher", "op-i"))
        self.svc.revoke_session("pr-d1", "ses-1", "pr-d1", "dispatcher",
                                "op-r")
        self.assertIsNotNone(self.store.get_operation(
            "pr-d1", "revoke_session", "op-r"))


if __name__ == "__main__":
    unittest.main()
