"""Req: F315 — v4 身份/operation GitStore 持久化＋一次性 secret 文件测试。
四族记录 objects/v4-*、close/reopen、binding 版本递增、operation overlay/
幂等/冲突、credential revoked 不返＋tombstone；secret 0600 原子写、归属/
过期/单次消费、穿越/绝对路径/符号链接拒、清理幂等；journal blob 与 event
detail 零 token 明文；update-ref before 崩窗不可见＋解除收敛。
"""
import dataclasses
import hashlib
import json
import os
import stat
import unittest

from agorad.access.credential_files_v4 import (
    SecretFileError, SecretIssue, consume_pointer, delete_secret,
    issue_secret)
from agorad.gitstore import (CredentialV4, GitStore, IdempotencyConflict,
                             NoActiveUnitOfWork, OperationRecord,
                             StorageError)
from agorad.domain import Event
from tests import v3_harness as harness

FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _mode(p) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = harness.FaultInjector()
        for fp in FAILPOINTS:
            self.injector.register(fp)
        self.store = GitStore(self.home.state, injector=self.injector)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state, injector=self.injector)

    def v4_paths(self, family: str) -> list:
        obs = harness.GitJournalObserver(self.home.state)
        return sorted(p for p in obs.paths()
                      if p.startswith(f"objects/{family}/"))

    def all_blobs(self) -> list:
        obs = harness.GitJournalObserver(self.home.state)
        return [obs.blob(sha) for sha in obs.paths().values()]

    def _issue(self, pid="pr-1", sid="ses-1", role="worker",
               expires=9_999_999_999_999):
        return issue_secret(self.home.path, pid, sid, role, expires)

    def _reject(self, fn, code):  # 断言 SecretFileError 且 code 相符
        with self.assertRaises(SecretFileError) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code)


class TestIdentityRepository(_Base):
    def test_principal_roundtrip_dict_shape(self):  # Req: F315
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_principal("pr-1", "worker")
        with self.store.uow():
            rec = self.store.put_principal("pr-1", "dispatcher")
        self.assertEqual(rec, {"principal_id": "pr-1", "role": "dispatcher"})
        self.assertEqual(self.store.get_principal("pr-1"), rec)
        self.assertIsNone(self.store.get_principal("pr-x"))

    def test_binding_roundtrip_and_object_versions_increase(self):  # Req: F315
        with self.store.uow():
            self.store.put_session_binding("pr-1", "ses-1", 1)
        with self.store.uow():
            self.store.put_session_binding("pr-1", "ses-2", 2, active=False)
        self.assertEqual(self.store.get_session_binding("pr-1"),
                         {"principal_id": "pr-1", "session_id": "ses-2",
                          "version": 2, "active": False})
        vs = [int(p.rsplit("/", 1)[1][:20])
              for p in self.v4_paths("v4-bindings")]
        self.assertEqual((len(vs), len(set(vs))), (2, 2))  # 版本递增不重号

    def test_close_reopen_restores_all_four_and_empty_state(self):  # Req: F315
        fresh = self.reopen()  # 空状态全 None
        for get in (lambda: fresh.get_principal("p"),
                    lambda: fresh.get_session_binding("p"),
                    lambda: fresh.credential_for_session("p", "s"),
                    lambda: fresh.get_operation("p", "a", "o")):
            self.assertIsNone(get())
        with self.store.uow():
            self.store.put_principal("pr-1", "root")
            self.store.put_session_binding("pr-1", "ses-1", 1)
            self.store.put_credential_v4(CredentialV4(
                principal_id="pr-1", session_id=None, role="root",
                token_sha256=_sha("t1"), created_at_ms=111))
            self.store.put_operation(OperationRecord(
                principal_id="pr-1", action="bind", operation_id="op-1",
                payload='{"a":1}', result={"ok": True}, created_at_ms=222))
        fresh = self.reopen()
        self.assertEqual(fresh.get_principal("pr-1"),
                         {"principal_id": "pr-1", "role": "root"})
        self.assertEqual(fresh.get_session_binding("pr-1")["session_id"],
                         "ses-1")
        cred = fresh.credential_for_session("pr-1", None)
        self.assertEqual((cred.role, cred.token_sha256, cred.version),
                         ("root", _sha("t1"), 1))
        op = fresh.get_operation("pr-1", "bind", "op-1")
        self.assertEqual((op.payload, op.result, op.version),
                         ('{"a":1}', {"ok": True}, 1))


class TestCredentialV4(_Base):
    def _put(self, token="t1", pid="pr-1", sid="ses-1", role="worker",
             created=111):
        rec = CredentialV4(principal_id=pid, session_id=sid, role=role,
                           token_sha256=_sha(token), created_at_ms=created)
        return rec, self.store.put_credential_v4(rec)

    def test_versions_allocated_by_store(self):  # Req: F315
        with self.store.uow():
            rec, out = self._put()
        self.assertEqual(out.version, 1)  # 输入 0＝未分配，store 派号
        with self.assertRaises(StorageError):  # 调用方不得指定存储版本
            with self.store.uow():
                self.store.put_credential_v4(
                    dataclasses.replace(rec, version=9))

    def test_revoked_hidden_and_tombstone_history_kept(self):  # Req: F315
        with self.store.uow():
            self._put(token="t1")
        n_v1 = len(self.v4_paths("v4-credentials"))
        with self.store.uow():
            self.assertTrue(self.store.delete_credential_v4("pr-1", "ses-1",
                                                            999))
        self.assertIsNone(self.store.credential_for_session("pr-1", "ses-1"))
        self.assertEqual(len(self.v4_paths("v4-credentials")), n_v1 + 1)
        fresh = self.reopen()
        self.assertIsNone(fresh.credential_for_session("pr-1", "ses-1"))
        with fresh.uow():  # 重删幂等 False
            self.assertFalse(fresh.delete_credential_v4("pr-1", "ses-1",
                                                        1000))

    def test_root_none_session_others_require_session(self):  # Req: F315
        with self.store.uow():
            self._put(pid="pr-root", sid=None, role="root")
        self.assertIsNotNone(
            self.store.credential_for_session("pr-root", None))
        with self.assertRaises(StorageError):  # 非 root 空 session 拒
            with self.store.uow():
                self._put(pid="pr-w", sid=None, role="worker")

    def test_canonical_id_dash_kind_and_v3_family_untouched(self):  # Req: F315
        with self.store.uow():
            self._put(pid="pr-root", sid=None, role="root")
        paths = self.v4_paths("v4-credentials")
        self.assertTrue(any("pr-root:-/" in p for p in paths), paths)
        self.assertEqual(self.v4_paths("credentials"), [])  # 禁复用 v3 族
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual(blob["kind"], "v4_credential")

    def test_colon_segment_rejected_ident_injective(self):  # Req: F315
        # ':' 是 id 分隔符——'p:a'+'b' 与 'p'+'a:b' 同键＝跨主体串号（评审 C/B）
        for pid, sid in (("p:a", "b"), ("p", "a:b"), ("p", "s:x")):
            with self.assertRaises(StorageError):
                with self.store.uow():
                    self._put(pid=pid, sid=sid)
        with self.store.uow():
            self.store.put_principal("p1", "worker")
            with self.assertRaises(StorageError):  # operation 同禁
                self.store.put_operation(OperationRecord(
                    principal_id="p1", action="a:b", operation_id="o",
                    payload="{}", result={}, created_at_ms=1))


class TestOperation(_Base):
    def _op(self, op_id="op-1", payload='{"a":1}', result=None):
        return OperationRecord(principal_id="pr-1", action="bind",
                               operation_id=op_id, payload=payload,
                               result={"ok": True} if result is None
                               else result, created_at_ms=7)

    def test_overlay_read_your_writes(self):  # Req: F315
        with self.store.uow():
            out = self.store.put_operation(self._op())
            self.assertEqual(self.store.get_operation(
                "pr-1", "bind", "op-1").payload, out.payload)  # overlay 自见
            self.assertIsNone(self.reopen().get_operation(
                "pr-1", "bind", "op-1"))  # 提交前外部读者不见
        self.assertIsNotNone(self.store.get_operation("pr-1", "bind", "op-1"))

    def test_idempotent_and_conflict(self):  # Req: F315
        with self.store.uow():
            first = self.store.put_operation(self._op())
        n_tx = self.store.tx_count
        with self.store.uow():
            again = self.store.put_operation(self._op())
        self.assertEqual((again.version, again.payload),
                         (first.version, first.payload))
        self.assertEqual((self.store.tx_count,
                          len(self.v4_paths("v4-operations"))), (n_tx, 1))
        for bad in (self._op(payload='{"a":2}'),
                    self._op(result={"ok": False})):
            with self.assertRaises(IdempotencyConflict) as ctx:
                with self.store.uow():
                    self.store.put_operation(bad)
            self.assertEqual(ctx.exception.code, "idempotency_conflict")
        cur = self.store.get_operation("pr-1", "bind", "op-1")
        self.assertEqual(cur.result, {"ok": True})  # 原记录不损
        # 幂等判据跨重放稳定：list 型 result 重放后返原（JSON 往返不变）
        with self.store.uow():
            self.store.put_operation(self._op(op_id="op-2",
                                              result={"xs": [1, 2]}))
        fresh = self.reopen()
        with fresh.uow():
            out = fresh.put_operation(self._op(op_id="op-2",
                                               result={"xs": [1, 2]}))
        self.assertEqual(out.result, {"xs": [1, 2]})  # 幂等返原不误冲突
        with self.assertRaises(StorageError):  # 序列化漂移/不可序列化拒
            with fresh.uow():
                fresh.put_operation(self._op(op_id="op-3",
                                             result={"xs": (1, 2)}))

    def test_update_ref_before_invisible_then_converges(self):  # Req: F315
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            with self.store.uow():
                self.store.put_session_binding("pr-1", "ses-1", 1)
                self.store.put_operation(self._op())
        fresh = self.reopen()  # 弃单：binding/operation 均不可见
        self.assertIsNone(fresh.get_session_binding("pr-1"))
        self.assertIsNone(fresh.get_operation("pr-1", "bind", "op-1"))
        self.injector.disarm("update-ref")
        with fresh.uow():  # 解除后同操作收敛
            fresh.put_session_binding("pr-1", "ses-1", 1)
            out = fresh.put_operation(self._op())
        self.assertEqual(out.version, 1)
        again = self.reopen()
        self.assertIsNotNone(again.get_session_binding("pr-1"))
        self.assertEqual(
            again.get_operation("pr-1", "bind", "op-1").payload, '{"a":1}')


class TestOperationValidationF316(_Base):
    def test_poison_created_at_ms_rejected_before_write(self):  # Req: F316
        # 毒对象根因：put_operation 写入面漏 created_at_ms int 闸——'boom'/
        # 1.5/True 入账后重放面 _v4_op_from_data 拒收＝close/reopen 即
        # JournalCorruptionError。写入/重放同闸：写入边界拒，不提交。
        for bad in ("boom", 1.5, True):
            with self.subTest(bad=bad):
                with self.assertRaises(StorageError):
                    with self.store.uow():
                        self.store.put_operation(OperationRecord(
                            principal_id="pr-1", action="bind",
                            operation_id="op-1", payload="{}",
                            result={"ok": True}, created_at_ms=bad))
                fresh = self.reopen()  # 无毒：重放零 JournalCorruptionError
                self.assertIsNone(fresh.get_operation("pr-1", "bind", "op-1"))

    def test_colon_principal_rejected_for_principal_and_binding(self):  # Req: F316
        # principal_id 与 credential/operation 同禁 ':'（分隔符保留字符）
        for fn in (lambda s: s.put_principal("p:a", "worker"),
                   lambda s: s.put_session_binding("p:a", "ses-1", 1)):
            with self.subTest(fn=fn):
                with self.assertRaises(StorageError):
                    with self.store.uow():
                        fn(self.store)

    def test_consume_unlink_oserror_wrapped_pointer_forbidden(self):  # Req: F316
        from unittest import mock
        self._issue()
        pointer = os.path.join(self.home.path, ".agora", "credential.json")
        with mock.patch("os.unlink", side_effect=PermissionError(13, "no")):
            self._reject(lambda: consume_pointer(
                self.home.path, ".agora/credential.json", "pr-1", "ses-1"),
                "pointer_forbidden")  # 非 ENOENT unlink 错不得裸抛
        self.assertTrue(os.path.exists(pointer))  # 删除失败指针仍在
        os.unlink(pointer)
        self._reject(lambda: consume_pointer(  # ENOENT 恒 pointer_missing
            self.home.path, ".agora/credential.json", "pr-1", "ses-1"),
            "pointer_missing")


class TestSecretFiles(_Base):
    def test_issue_writes_0600_and_pointer_shape(self):  # Req: F315
        issue = self._issue()
        agora = os.path.join(self.home.path, ".agora")
        self.assertEqual((issue.token_file, issue.pointer_file),
                         (".agora/credential.token",
                          ".agora/credential.json"))
        self.assertEqual(issue.token_sha256, _sha(issue.token))
        self.assertEqual(_mode(os.path.join(agora, "credential.token")), 0o600)
        self.assertEqual(_mode(os.path.join(agora, "credential.json")), 0o600)
        with open(os.path.join(agora, "credential.json"),
                  encoding="utf-8") as f:
            pointer = json.load(f)
        self.assertEqual(set(pointer), {"version", "principal_id",
                                        "session_id", "token_file",
                                        "expires_at_ms"})
        self.assertEqual((pointer["principal_id"], pointer["session_id"],
                          pointer["token_file"]),
                         ("pr-1", "ses-1", ".agora/credential.token"))

    def test_consume_once_second_rejected_and_root_session(self):  # Req: F315
        issue = self._issue()
        got = consume_pointer(self.home.path, ".agora/credential.json",
                              "pr-1", "ses-1")
        self.assertIsInstance(got, SecretIssue)
        self.assertEqual([got.token, got.token_sha256, got.token_file,
                          got.pointer_file],
                         [issue.token, issue.token_sha256,
                          ".agora/credential.token",
                          ".agora/credential.json"])
        pointer = os.path.join(self.home.path, ".agora", "credential.json")
        self.assertFalse(os.path.exists(pointer))  # 读即删——不得重放
        self._reject(lambda: consume_pointer(
            self.home.path, ".agora/credential.json", "pr-1", "ses-1"),
            "pointer_missing")  # 单次消费——二次拒
        root = self._issue(pid="pr-root", sid=None, role="root")  # 无会话
        got = consume_pointer(self.home.path, ".agora/credential.json",
                              "pr-root", None)
        self.assertEqual(got.token_sha256, _sha(root.token))

    def test_consume_security_rejections(self):  # Req: F315
        self._issue(pid="pr-1", sid="ses-1")
        pointer = os.path.join(self.home.path, ".agora", "credential.json")
        consume = lambda p, s: consume_pointer(  # noqa: E731
            self.home.path, ".agora/credential.json", p, s)
        for pid, sid in (("pr-2", "ses-1"), ("pr-1", "ses-2")):
            self._reject(lambda pid=pid, sid=sid: consume(pid, sid),
                         "identity_mismatch")  # 归属不符
        self.assertTrue(os.path.exists(pointer))  # 拒绝路径不消费
        for bad in ("../credential.json", "/etc/passwd",
                    ".agora/../credential.json", ""):  # 穿越/绝对/折返/空
            self._reject(lambda bad=bad: consume_pointer(
                self.home.path, bad, "pr-1", "ses-1"), "pointer_forbidden")
        link = os.path.join(self.home.path, ".agora", "link.json")
        os.symlink(pointer, link)  # 符号链接指针拒（O_NOFOLLOW）
        self._reject(lambda: consume_pointer(
            self.home.path, ".agora/link.json", "pr-1", "ses-1"),
            "pointer_forbidden")
        self.assertTrue(os.path.exists(pointer))
        token = os.path.join(self.home.path, ".agora", "credential.token")
        os.rename(token, token + ".real")  # token 换符号链接：读牌拒
        os.symlink(token + ".real", token)
        self._reject(lambda: consume("pr-1", "ses-1"), "pointer_forbidden")
        self.assertTrue(os.path.exists(pointer))
        os.unlink(token)  # FIFO 挂死防御：非阻塞 open＋S_ISREG 拒（B 册）
        os.unlink(pointer)
        os.mkfifo(pointer)
        self._reject(lambda: consume("pr-1", "ses-1"), "pointer_forbidden")
        self._issue(pid="pr-x", sid="ses-9", expires=1)  # 已过期（换指针）
        self._reject(lambda: consume("pr-x", "ses-9"), "pointer_expired")

    def test_delete_secret_idempotent_and_whitelisted(self):  # Req: F315
        self._issue()
        agora = os.path.join(self.home.path, ".agora")
        delete_secret(self.home.path, ".agora/credential.json",
                      ".agora/credential.token")
        delete_secret(self.home.path, ".agora/credential.json",
                      ".agora/credential.token")  # 幂等清理（缺席不报）
        self.assertEqual(os.listdir(agora), [])
        for bad_token in ("../credential.token", "/etc/passwd",
                          "credentials/x.token"):  # 白名单外任意读删拒
            self._reject(lambda bad=bad_token: delete_secret(
                self.home.path, ".agora/credential.json", bad),
                "pointer_forbidden")


class TestNoTokenPlaintext(_Base):
    def test_journal_blobs_and_event_details_token_free(self):  # Req: F315
        issue = self._issue(pid="pr-1", sid="ses-1")
        with self.store.uow():
            self.store.put_credential_v4(CredentialV4(
                principal_id="pr-1", session_id="ses-1", role="worker",
                token_sha256=issue.token_sha256, created_at_ms=1))
            self.store.append_event(Event(seq=0, ts_ms=1, actor="t",
                                          event="cred",
                                          detail={"note": "issued"}))
        joined = b"".join(self.all_blobs()).decode("utf-8", "replace")
        self.assertNotIn(issue.token, joined)  # 全 journal blob 零明文牌
        self.assertIn(issue.token_sha256, joined)  # 只记摘要
        for ev in self.store.events_all():
            self.assertNotIn(issue.token, json.dumps(ev.detail))


if __name__ == "__main__":
    unittest.main()
