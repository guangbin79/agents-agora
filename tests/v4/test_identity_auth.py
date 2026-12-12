"""Req: F320 — token 认证与绑定前辅助能力测试。

authenticate bearer 认证面（root 不钉 session／非 root 需
credential.session==传入==binding.session 且 binding active、恰五键
零 token 明文）、GitStore 摘要/会话查表（live/active 语义＋歧义
StorageError）、read_pointer 非消费读取（共用校验、指针保留、consume
语义不变）。
"""
import hashlib
import json
import secrets
import unittest

from agorad.access.credential_files_v4 import (POINTER_FILE,
                                               SecretFileError, TOKEN_FILE,
                                               consume_pointer, issue_secret,
                                               read_pointer)
from agorad.application.identity import IdentityService, IdentityStore
from agorad.application.operation import OperationService
from agorad.gitstore import CredentialV4, GitStore, StorageError
from tests import v3_harness as harness

BOOT = "pr-root-bootstrap"


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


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

    def _issue(self, pid="pr-d1", sid="ses-1", op="op-i"):
        return self.svc.issue_dispatcher(BOOT, "root", pid, sid, op)

    def _token_of(self, view) -> str:
        return (self.home.path / view.token_file).read_text(encoding="utf-8")

    def _bind(self, pid="pr-d1", sid="ses-1", version=1, active=True):
        with self.store.uow():
            self.store.put_session_binding(pid, sid, version, active=active)


class TestAuthenticate(_Base):
    def test_root_token_passes_and_session_not_pinned(self):  # Req: F320
        root = self.svc.bootstrap_root()
        token = self._token_of(root)
        for sid in (None, "ses-1", "ses-other"):  # root 不钉 session
            out = self.svc.authenticate(token, sid)
            self.assertEqual(out, {"principal_id": root.principal_id,
                                   "role": "root", "session_id": None,
                                   "version": root.version,
                                   "created_at_ms": root.created_at_ms})

    def test_nonroot_token_passes_with_matching_binding(self):  # Req: F320
        v = self._issue()
        self._bind()
        out = self.svc.authenticate(self._token_of(v), "ses-1")
        self.assertEqual(out, {"principal_id": "pr-d1", "role": "dispatcher",
                               "session_id": "ses-1", "version": v.version,
                               "created_at_ms": self.now})

    def test_nonroot_rejections(self):  # Req: F320
        v = self._issue()
        token = self._token_of(v)
        self._bind()
        self.assertIsNone(self.svc.authenticate(token, "ses-2"))  # session 不匹配
        self._bind(sid="ses-2", version=2)  # binding session 漂移
        self.assertIsNone(self.svc.authenticate(token, "ses-1"))

    def test_nonroot_no_binding_or_inactive_rejected(self):  # Req: F320
        v = self._issue()
        token = self._token_of(v)
        self.assertIsNone(self.svc.authenticate(token, "ses-1"))  # 无 binding
        self._bind(active=False)
        self.assertIsNone(self.svc.authenticate(token, "ses-1"))  # inactive

    def test_empty_unknown_revoked_rejected(self):  # Req: F320
        root = self.svc.bootstrap_root()
        v = self._issue()
        self._bind()
        token = self._token_of(v)
        self.assertIsNone(self.svc.authenticate("", "ses-1"))  # 空 token
        self.assertIsNone(self.svc.authenticate(None, "ses-1"))  # 非 str
        self.assertIsNone(self.svc.authenticate(b"x", "ses-1"))
        self.assertIsNone(self.svc.authenticate(secrets.token_urlsafe(32),
                                                "ses-1"))  # 未知 token
        self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root", "op-r1")
        self.assertIsNone(self.svc.authenticate(token, "ses-1"))  # revoked
        root_token = self._token_of(root)
        self.svc.revoke_session(BOOT, None, BOOT, "root", "op-r2")
        self.assertIsNone(self.svc.authenticate(root_token, None))  # root revoked

    def test_success_dict_exact_keys_no_token(self):  # Req: F320
        v = self._issue()
        self._bind()
        out = self.svc.authenticate(self._token_of(v), "ses-1")
        self.assertEqual(set(out), {"principal_id", "role", "session_id",
                                    "version", "created_at_ms"})
        self.assertNotIn("token", out)
        self.assertNotIn(self._token_of(v), json.dumps(out))  # 零明文
        root = self.svc.bootstrap_root()
        rout = self.svc.authenticate(self._token_of(root), None)
        self.assertEqual(set(rout), {"principal_id", "role", "session_id",
                                     "version", "created_at_ms"})

    def test_protocol_declarations(self):  # Req: F320
        self.assertTrue(callable(getattr(IdentityStore,
                                         "credential_v4_for_token", None)))
        self.assertTrue(callable(getattr(IdentityStore,
                                         "get_session_binding", None)))
        self.assertIsInstance(self.store, IdentityStore)


class TestStoreScan(_Base):
    def test_credential_v4_for_token_live_only(self):  # Req: F320
        v1 = self._issue(op="op-1")
        v2 = self._issue(pid=None, sid="ses-2", op="op-2")  # 生成新主体
        sha1, sha2 = _sha(self._token_of(v1)), _sha(self._token_of(v2))
        got = self.store.credential_v4_for_token(sha1)
        self.assertIsInstance(got, CredentialV4)
        self.assertEqual((got.principal_id, got.session_id, got.role,
                          got.token_sha256),
                         ("pr-d1", "ses-1", "dispatcher", sha1))
        self.assertIsNone(self.store.credential_v4_for_token("f" * 64))
        self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root", "op-r1")
        self.assertIsNone(self.store.credential_v4_for_token(sha1))  # revoked 不返
        self.assertIsNotNone(self.store.credential_v4_for_token(sha2))

    def test_credential_v4_for_token_multi_live_conflict(self):  # Req: F320
        sha = hashlib.sha256(b"dup").hexdigest()
        with self.store.uow():
            self.store.put_credential_v4(CredentialV4(
                principal_id="pr-a", session_id="ses-1", role="dispatcher",
                token_sha256=sha, created_at_ms=self.now))
            self.store.put_credential_v4(CredentialV4(
                principal_id="pr-b", session_id="ses-1", role="dispatcher",
                token_sha256=sha, created_at_ms=self.now))
        with self.assertRaises(StorageError):  # 多 live 命中禁猜
            self.store.credential_v4_for_token(sha)
        self.svc.revoke_session("pr-a", "ses-1", BOOT, "root", "op-r")
        self.assertEqual(  # 撤一个→单 live 恢复正常返回
            self.store.credential_v4_for_token(sha).principal_id, "pr-b")

    def test_session_binding_for_session_active_only(self):  # Req: F320
        self.assertIsNone(self.store.session_binding_for_session("ses-x"))
        self._bind()
        self.assertEqual(self.store.session_binding_for_session("ses-1"),
                         {"principal_id": "pr-d1", "session_id": "ses-1",
                          "version": 1, "active": True})
        self._bind(version=2, active=False)
        self.assertIsNone(self.store.session_binding_for_session("ses-1"))

    def test_session_binding_multi_active_conflict(self):  # Req: F320
        with self.store.uow():
            self.store.put_principal("pr-x", "dispatcher")
            self.store.put_session_binding("pr-d1", "ses-1", 1)
            self.store.put_session_binding("pr-x", "ses-1", 1)
        with self.assertRaises(StorageError):  # 违反唯一占用禁猜
            self.store.session_binding_for_session("ses-1")

    def test_lookup_input_shape_guard(self):  # Req: F320
        with self.assertRaises(StorageError):
            self.store.credential_v4_for_token("xyz")
        with self.assertRaises(StorageError):
            self.store.session_binding_for_session(None)


class TestReadPointer(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.far = 9_999_999_999_999  # 远未来（_validated_pointer 用真实钟）
        self.issue = issue_secret(self.home.path, "pr-1", "ses-1",
                                  "dispatcher", self.far)
        self.pointer = self.home.path / POINTER_FILE

    def _read(self, pid="pr-1", sid="ses-1", pointer=POINTER_FILE):
        return read_pointer(self.home.path, pointer, pid, sid)

    def test_read_returns_issue_keeps_pointer(self):  # Req: F320
        got = self._read()
        self.assertEqual((got.token, got.token_sha256),
                         (self.issue.token, self.issue.token_sha256))
        self.assertEqual((got.token_file, got.pointer_file),
                         (TOKEN_FILE, POINTER_FILE))
        self.assertTrue(self.pointer.exists())  # 指针保留
        self.assertEqual(self._read().token, self.issue.token)  # 可重复读

    def test_consume_still_single_shot(self):  # Req: F320
        got = consume_pointer(self.home.path, POINTER_FILE, "pr-1", "ses-1")
        self.assertEqual(got.token, self.issue.token)
        self.assertFalse(self.pointer.exists())  # 消费即删
        for fn in (lambda: consume_pointer(self.home.path, POINTER_FILE,
                                           "pr-1", "ses-1"),
                   self._read):
            with self.assertRaises(SecretFileError) as ctx:
                fn()
            self.assertEqual(ctx.exception.code, "pointer_missing")

    def test_error_codes_shared(self):  # Req: F320
        with self.assertRaises(SecretFileError) as ctx:  # 归属不符
            self._read(pid="pr-2")
        self.assertEqual(ctx.exception.code, "identity_mismatch")
        self.assertTrue(self.pointer.exists())  # 拒路径不消费
        issue_secret(self.home.path, "pr-2", "ses-2", "dispatcher", 1)
        with self.assertRaises(SecretFileError) as ctx:  # 过期
            self._read(pid="pr-2", sid="ses-2")
        self.assertEqual(ctx.exception.code, "pointer_expired")
        self.pointer.unlink()
        with self.assertRaises(SecretFileError) as ctx:  # 缺席
            self._read()
        self.assertEqual(ctx.exception.code, "pointer_missing")
        for bad in ("/abs/credential.json", "../escape.json"):
            with self.assertRaises(SecretFileError) as ctx:
                self._read(pointer=bad)
            self.assertEqual(ctx.exception.code, "pointer_forbidden")

    def test_pointer_shape_and_whitelist(self):  # Req: F320
        base = {"version": 1, "principal_id": "pr-1", "session_id": "ses-1",
                "expires_at_ms": self.far}
        self.pointer.write_bytes(json.dumps(
            dict(base, token_file="other.token")).encode())  # 越白名单
        with self.assertRaises(SecretFileError) as ctx:
            self._read()
        self.assertEqual(ctx.exception.code, "pointer_forbidden")
        self.pointer.write_bytes(json.dumps(
            {k: v for k, v in base.items() if k != "expires_at_ms"} |
            {"token_file": TOKEN_FILE}).encode())  # 缺键
        with self.assertRaises(SecretFileError) as ctx:
            self._read()
        self.assertEqual(ctx.exception.code, "pointer_invalid")
        self.pointer.write_bytes(b"{not-json")
        with self.assertRaises(SecretFileError) as ctx:
            self._read()
        self.assertEqual(ctx.exception.code, "pointer_invalid")


if __name__ == "__main__":
    unittest.main()
