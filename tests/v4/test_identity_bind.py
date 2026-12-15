"""Req: F321 — session.bind/heartbeat/redispatch 与 digest pointer 路径兼容测试。

bind 绑定管线（replay 幂等探针→read_pointer 摘要对账→探活闸→CAS＋
validate→提交后消费）、heartbeat 5 秒合并易失记录、redispatch 同 task
principal 复用；_validated_pointer digest 路径兼容（token_file＝指针同
目录 credential.token 逐字白名单，.agora 与 digest 两形均可用）。
"""
import hashlib
import json
import os
import secrets
import time
import unittest

from agorad.access.credential_files_v4 import (POINTER_FILE,
                                               SecretFileError, TOKEN_FILE,
                                               consume_pointer, issue_secret,
                                               read_pointer)
from agorad.application.identity import (IdentityService, IdentityStore,
                                         SessionGateway)
from agorad.application.operation import OperationService
from agorad.gitstore import GitStore
from agorad.model import worker_principal_for_task
from tests import v3_harness as harness

BOOT = "pr-root-bootstrap"
FAR = 9_999_999_999_999  # 远未来（pointer 过期闸不触发）


class _Gateway:
    """SessionGateway 最小桩：alive 集合注入。"""

    def __init__(self, alive=()):
        self.alive_set = set(alive)

    def alive(self, session_id):
        return session_id in self.alive_set


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = int(time.time() * 1000)  # 近真实钟——_validated_pointer
        # 过期闸用真实钟，签发 expires=now+1h 须有效（heartbeat 断言仅相对）
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.sessions = _Gateway()
        self.svc = IdentityService(self.store, self.ops,
                                   home=self.home.path,
                                   clock=lambda: self.now,
                                   sessions=self.sessions)
        with self.store.uow():  # 委派目标常备：非 root principal
            self.store.put_principal("pr-d1", "dispatcher")

    def _no_sessions(self):
        return IdentityService(self.store, self.ops, home=self.home.path,
                               clock=lambda: self.now)  # sessions=None

    def _issue(self, pid="pr-d1", sid="ses-1", op="op-i"):
        return self.svc.issue_dispatcher(BOOT, "root", pid, sid, op)

    def _token_of(self, view) -> str:
        return (self.home.path / view.token_file).read_text(encoding="utf-8")

    def _bind_row(self, pid="pr-d1", sid="ses-1", version=1, active=True):
        with self.store.uow():
            self.store.put_session_binding(pid, sid, version, active=active)

    def _bind(self, pid, sid, expected, view, op, actor=None, role=None):
        return self.svc.bind(pid, sid, expected, view.pointer_file,
                             actor or pid, role or "dispatcher", op)

    def _reject(self, fn, code):
        with self.assertRaises(Exception) as ctx:
            fn()
        self.assertEqual(getattr(ctx.exception, "code", None), code)
        return ctx.exception

    def _write_pair(self, dir_rel, pid, sid, token=b"forged-token"):
        """伪造一对 secret 文件（token 明文自定义）——对账失败面用。"""
        d = self.home.path / dir_rel
        d.mkdir(parents=True, exist_ok=True)
        (d / "credential.token").write_bytes(token)
        (d / "credential.json").write_bytes(json.dumps(
            {"version": 1, "principal_id": pid, "session_id": sid,
             "token_file": f"{dir_rel}/credential.token",
             "expires_at_ms": FAR}, sort_keys=True).encode())
        return f"{dir_rel}/credential.json"

    def _recraft_pointer(self, view):
        """在原 digest 指针位重写指针（token 文件仍在——消费仅删指针）。"""
        (self.home.path / view.pointer_file).write_text(json.dumps(
            {"version": 1, "principal_id": view.principal_id,
             "session_id": view.session_id, "token_file": view.token_file,
             "expires_at_ms": FAR}, sort_keys=True), encoding="utf-8")


class TestPointerCompat(_Base):
    def test_digest_pointer_read_and_consume(self):  # Req: F321
        v = self._issue()
        issue = read_pointer(self.home.path, v.pointer_file,
                             v.principal_id, v.session_id)
        self.assertEqual(issue.token, self._token_of(v))
        self.assertEqual(issue.token_sha256,
                         hashlib.sha256(issue.token.encode()).hexdigest())
        self.assertEqual(issue.token_file, v.token_file)  # 回填 digest 键位
        self.assertTrue((self.home.path / v.pointer_file).exists())  # 保留
        got = consume_pointer(self.home.path, v.pointer_file,
                              v.principal_id, v.session_id)
        self.assertEqual(got.token, issue.token)
        self.assertFalse((self.home.path / v.pointer_file).exists())  # 删指针
        self.assertTrue((self.home.path / v.token_file).exists())  # token 保留

    def test_agora_pointer_still_reads(self):  # Req: F321
        base = issue_secret(self.home.path, "pr-d1", "ses-2", "dispatcher",
                            FAR)
        got = read_pointer(self.home.path, POINTER_FILE, "pr-d1", "ses-2")
        self.assertEqual((got.token, got.token_file),
                         (base.token, TOKEN_FILE))
        self.assertTrue((self.home.path / POINTER_FILE).exists())

    def test_token_file_whitelist_variants(self):  # Req: F321
        v = self._issue()
        dir_rel = "/".join(v.pointer_file.split("/")[:-1])
        good = json.loads((self.home.path / v.pointer_file).read_text())
        bads = ("/etc/passwd", "../escape/credential.token",
                f"{dir_rel}/credential2.token",  # 同目录他名
                TOKEN_FILE,  # 跨目录（指针在 digest 目录）
                f"bootstrap/pr-x/ses-9/{'a' * 16}/credential.token")
        for bad in bads:
            (self.home.path / v.pointer_file).write_text(json.dumps(
                dict(good, token_file=bad)), encoding="utf-8")
            with self.assertRaises(SecretFileError) as ctx:
                read_pointer(self.home.path, v.pointer_file,
                             v.principal_id, v.session_id)
            self.assertEqual(ctx.exception.code, "pointer_forbidden")
            self.assertTrue((self.home.path / v.pointer_file).exists())


class TestBindFirst(_Base):
    def test_first_bind_authenticates_and_consumes(self):  # Req: F321
        v = self._issue()
        out = self._bind("pr-d1", "ses-1", 0, v, "op-b1")
        self.assertEqual(out, {"principal_id": "pr-d1", "session_id": "ses-1",
                               "version": 1, "active": True,
                               "pointer_consumed": True})
        self.assertEqual(set(out), {"principal_id", "session_id", "version",
                                    "active", "pointer_consumed"})
        self.assertFalse((self.home.path / v.pointer_file).exists())  # 已消费
        auth = self.svc.authenticate(self._token_of(v), "ses-1")
        self.assertEqual((auth["principal_id"], auth["role"]),
                         ("pr-d1", "dispatcher"))

    def test_replay_after_consume_no_file_read(self):  # Req: F321
        v = self._issue()
        self._bind("pr-d1", "ses-1", 0, v, "op-b1")
        again = self._bind("pr-d1", "ses-1", 0, v, "op-b1")  # 指针已删
        # 返首（记账面）结果：读文件必 pointer_missing——成功即证未读
        self.assertEqual((again["principal_id"], again["session_id"],
                          again["version"], again["active"]),
                         ("pr-d1", "ses-1", 1, True))
        self.assertEqual(again["pointer_consumed"], False)  # 记账面结果
        self.assertFalse((self.home.path / v.pointer_file).exists())  # 不重删
        self.assertEqual(self.store.get_session_binding("pr-d1")["version"], 1)

    def test_no_live_credential_conflict_keeps_pointer(self):  # Req: F321
        pointer = self._write_pair("x/ses-9", "pr-d1", "ses-9")
        self._reject(lambda: self.svc.bind(
            "pr-d1", "ses-9", 0, pointer, "pr-d1", "dispatcher", "op-b1"),
            "state_conflict")  # 无 live credential 对账
        self.assertTrue((self.home.path / pointer).exists())  # 指针保留可重试

    def test_digest_mismatch_conflict_keeps_pointer(self):  # Req: F321
        self._issue()
        pointer = self._write_pair("y/ses-1", "pr-d1", "ses-1")  # 伪造 token
        self._reject(lambda: self.svc.bind(
            "pr-d1", "ses-1", 0, pointer, "pr-d1", "dispatcher", "op-b1"),
            "state_conflict")  # 摘要与 live credential 不符
        self.assertTrue((self.home.path / pointer).exists())


class TestBindGuards(_Base):
    def test_version_conflict_keeps_pointer_retryable(self):  # Req: F321
        v = self._issue()
        self._reject(lambda: self._bind("pr-d1", "ses-1", 3, v, "op-bad"),
                     "version_conflict")
        self.assertTrue((self.home.path / v.pointer_file).exists())
        out = self._bind("pr-d1", "ses-1", 0, v, "op-ok")  # 可重试
        self.assertEqual(out["version"], 1)

    def test_occupation_rejected_then_ok(self):  # Req: F321
        v = self._issue()
        with self.store.uow():
            self.store.put_principal("pr-x", "dispatcher")
            self.store.put_session_binding("pr-x", "ses-1", 1)
        self._reject(lambda: self._bind("pr-d1", "ses-1", 0, v, "op-b1"),
                     "state_conflict")  # 占用非 root 他人拒
        self.assertTrue((self.home.path / v.pointer_file).exists())
        with self.store.uow():  # 让位（置 inactive）后可重试
            self.store.put_session_binding("pr-x", "ses-1", 2, active=False)
        self.assertEqual(
            self._bind("pr-d1", "ses-1", 0, v, "op-b2")["version"], 1)

    def test_root_occupier_exempt(self):  # Req: F321
        v = self._issue()
        with self.store.uow():
            self.store.put_principal("pr-r", "root")
            self.store.put_session_binding("pr-r", "ses-1", 1)
        out = self._bind("pr-d1", "ses-1", 0, v, "op-b1")  # root 会话豁免
        self.assertEqual(out["version"], 1)

    def test_nonroot_proxy_rejected_root_proxy_ok(self):  # Req: F321
        v = self._issue()
        self._reject(lambda: self.svc.bind(
            "pr-d1", "ses-1", 0, v.pointer_file, "pr-x", "dispatcher",
            "op-b1"), "unauthorized")  # 非 root 代绑拒
        self.assertTrue((self.home.path / v.pointer_file).exists())
        out = self.svc.bind("pr-d1", "ses-1", 0, v.pointer_file, BOOT,
                            "root", "op-b2")  # root 代绑成功
        self.assertEqual(out["version"], 1)

    def test_unknown_actor_role_rejected(self):  # Req: F321
        v = self._issue()
        self._reject(lambda: self.svc.bind(
            "pr-d1", "ses-1", 0, v.pointer_file, "pr-d1", "nope", "op-b1"),
            "invalid_argument")


class TestBindRebind(_Base):
    def _rebind_setup(self):
        v1 = self._issue(sid="ses-1", op="op-i1")
        self._bind("pr-d1", "ses-1", 0, v1, "op-b1")
        v2 = self._issue(sid="ses-2", op="op-i2")
        return v1, v2

    def test_rebind_moves_binding_revokes_old_token(self):  # Req: F321
        v1, v2 = self._rebind_setup()
        self.sessions.alive_set = {"ses-2"}  # 目标 alive、旧号 ses-1 不 alive
        out = self._bind("pr-d1", "ses-2", 1, v2, "op-b2")
        self.assertEqual(out, {"principal_id": "pr-d1", "session_id": "ses-2",
                               "version": 2, "active": True,
                               "pointer_consumed": True})
        self.assertIsNone(self.store.session_binding_for_session("ses-1"))
        self.assertIsNone(  # 旧 token 失效
            self.svc.authenticate(self._token_of(v1), "ses-1"))
        self.assertEqual(  # 新 token 通过
            self.svc.authenticate(self._token_of(v2), "ses-2")["version"],
            v2.version)

    def test_rebind_requires_target_alive(self):  # Req: F321
        v1, v2 = self._rebind_setup()
        self.sessions.alive_set = set()  # 目标 ses-2 不 alive
        self._reject(lambda: self._bind("pr-d1", "ses-2", 1, v2, "op-b2"),
                     "state_conflict")
        self.assertTrue((self.home.path / v2.pointer_file).exists())

    def test_rebind_requires_old_dead(self):  # Req: F321
        v1, v2 = self._rebind_setup()
        self.sessions.alive_set = {"ses-1", "ses-2"}  # 旧号仍 alive
        self._reject(lambda: self._bind("pr-d1", "ses-2", 1, v2, "op-b2"),
                     "state_conflict")
        self.assertTrue((self.home.path / v2.pointer_file).exists())

    def test_rebind_without_sessions_conflict(self):  # Req: F321
        v1, v2 = self._rebind_setup()
        svc2 = self._no_sessions()
        self._reject(lambda: svc2.bind(
            "pr-d1", "ses-2", 1, v2.pointer_file, "pr-d1", "dispatcher",
            "op-b2"), "state_conflict")  # 探活不可用禁换绑

    def test_first_bind_skips_liveness(self):  # Req: F321
        v = self._issue()
        self.sessions.alive_set = set()  # 无任何 alive session
        out = self._bind("pr-d1", "ses-1", 0, v, "op-b1")  # 首绑零探活
        self.assertEqual(out["version"], 1)

    def test_idempotent_same_target_active(self):  # Req: F321
        v = self._issue()
        self._bind("pr-d1", "ses-1", 0, v, "op-b1")
        self.sessions.alive_set = {"ses-1"}
        self._recraft_pointer(v)  # 重写指针（token 文件仍在）
        out = self._bind("pr-d1", "ses-1", 1, v, "op-b2")  # 同目标幂等
        self.assertEqual(out["version"], 1)  # 版本不递增
        self.assertEqual(out["pointer_consumed"], True)
        self.assertEqual(self.store.get_session_binding("pr-d1")["version"], 1)

    def test_cas_single_winner(self):  # Req: F321
        v = self._issue()
        win = self._bind("pr-d1", "ses-1", 0, v, "op-w1")
        self.assertEqual(win["version"], 1)
        self.sessions.alive_set = {"ses-1"}  # 竞态同起点：目标 alive
        self._recraft_pointer(v)  # 胜者已消费指针——败者另持同 digest 指针
        self._reject(lambda: self._bind("pr-d1", "ses-1", 0, v, "op-w2"),
                     "version_conflict")  # 同版本并发败者 CAS 拒
        self._recraft_pointer(v)  # 败者指针仍在、携新版本重试
        self.assertEqual(
            self._bind("pr-d1", "ses-1", 1, v, "op-w3")["version"], 1)


class TestBindConsumeFailure(_Base):
    def test_consume_failure_committed_and_replay_safe(self):  # Req: F321
        v = self._issue()
        d = (self.home.path / v.pointer_file).parent
        os.chmod(d, 0o500)  # 目录只读：unlink 失败
        self.addCleanup(os.chmod, d, 0o700)
        out = self._bind("pr-d1", "ses-1", 0, v, "op-b1")
        self.assertEqual(out["pointer_consumed"], False)  # 消费败不谎报
        self.assertEqual(self.store.get_session_binding("pr-d1")["version"],
                         1)  # 绑定已提交（不回滚）
        self.assertTrue((self.home.path / v.pointer_file).exists())
        again = self._bind("pr-d1", "ses-1", 0, v, "op-b1")  # 重放安全
        self.assertEqual(again["pointer_consumed"], False)  # 记账面结果
        self.assertEqual(again["version"], 1)
        self.assertTrue((self.home.path / v.pointer_file).exists())  # 不重删
        os.chmod(d, 0o700)
        self.sessions.alive_set = {"ses-1"}  # current 在即换绑面：目标须 alive
        rec = self._bind("pr-d1", "ses-1", 1, v, "op-b2")  # 换 op 补消费
        self.assertEqual(rec["pointer_consumed"], True)
        self.assertEqual(rec["version"], 1)  # 幂等不递增


class TestHeartbeat(_Base):
    def _ready(self):
        v = self._issue()
        self._bind("pr-d1", "ses-1", 0, v, "op-b1")
        return self._token_of(v)

    def test_heartbeat_records_and_merges_5s(self):  # Req: F321
        token = self._ready()
        t0 = self.svc.heartbeat(token, "ses-1")
        self.assertEqual(t0, self.now)
        self.assertEqual(self.svc.last_contact("pr-d1"), t0)
        self.now += 4_000
        self.assertEqual(self.svc.heartbeat(token, "ses-1"), t0)  # 5s 内合并
        self.assertEqual(self.svc.last_contact("pr-d1"), t0)
        self.now += 1_000  # 距上次恰 5s
        self.assertEqual(self.svc.heartbeat(token, "ses-1"), self.now)
        self.assertEqual(self.svc.last_contact("pr-d1"), self.now)

    def test_heartbeat_auth_required(self):  # Req: F321
        token = self._ready()
        self.assertIsNone(self.svc.heartbeat(secrets.token_urlsafe(32),
                                             "ses-1"))  # 未知 token
        self.assertIsNone(self.svc.heartbeat(token, "ses-2"))  # session 不符
        self.assertIsNone(self.svc.heartbeat("", "ses-1"))
        self.assertIsNone(self.svc.last_contact("pr-d1"))  # 未记录

    def test_heartbeat_no_operation_record(self):  # Req: F321
        token = self._ready()
        self.svc.heartbeat(token, "ses-1")
        self.svc.heartbeat(token, "ses-1")
        self.assertIsNone(self.ops.replay("heartbeat", "pr-d1", "any", {},
                                          None))  # 零 operation 记录

    def test_heartbeat_volatile(self):  # Req: F321
        token = self._ready()
        self.svc.heartbeat(token, "ses-1")
        self.assertIsNone(  # 易失：新实例不继承
            self._no_sessions().last_contact("pr-d1"))


class TestRedispatch(_Base):
    def test_fresh_redispatch_binds_new_session(self):  # Req: F321
        out = self.svc.redispatch_worker_identity("t9", "ses-a")
        cred, binding = out["credential"], out["binding"]
        self.assertEqual(cred.principal_id, worker_principal_for_task("t9"))
        self.assertEqual((cred.session_id, cred.role), ("ses-a", "worker"))
        self.assertEqual(binding, {"principal_id": cred.principal_id,
                                   "session_id": "ses-a", "version": 1,
                                   "active": True})
        self.assertNotIn("token", out)  # 无 token 明文
        auth = self.svc.authenticate(self._token_of(cred), "ses-a")
        self.assertEqual(auth["principal_id"], cred.principal_id)
        self.assertFalse((self.home.path / cred.pointer_file).exists())

    def test_principal_stable_old_token_revoked(self):  # Req: F321
        r1 = self.svc.redispatch_worker_identity("t9", "ses-a")
        token_a = self._token_of(r1["credential"])
        self.sessions.alive_set = {"ses-b"}  # 目标 alive、旧号不 alive
        r2 = self.svc.redispatch_worker_identity("t9", "ses-b")
        self.assertEqual(r2["credential"].principal_id,
                         r1["credential"].principal_id)  # 同 task 复用
        self.assertEqual(r2["binding"]["version"], 2)
        self.assertIsNone(self.svc.authenticate(token_a, "ses-a"))  # 旧失效
        self.assertIsNotNone(self.svc.authenticate(
            self._token_of(r2["credential"]), "ses-b"))  # 新有效

    def test_idempotent_same_session_active(self):  # Req: F321
        r1 = self.svc.redispatch_worker_identity("t9", "ses-a")
        r2 = self.svc.redispatch_worker_identity("t9", "ses-a")  # 已绑 active
        self.assertEqual(r2["credential"].pointer_file,
                         r1["credential"].pointer_file)
        self.assertEqual(r2["binding"], r1["binding"])  # 幂等不递增

    def test_live_unbound_reuses_view(self):  # Req: F321
        v = self.svc.create_worker_identity("t8", "ses-c")  # live 未绑
        out = self.svc.redispatch_worker_identity("t8", "ses-c")  # 复用不重签
        self.assertEqual(out["credential"].pointer_file, v.pointer_file)
        self.assertEqual(out["binding"]["version"], 1)

    def test_rebind_without_sessions_conflict(self):  # Req: F321
        svc2 = self._no_sessions()
        svc2.redispatch_worker_identity("t7", "s1")  # 首绑放行
        self._reject(lambda: svc2.redispatch_worker_identity("t7", "s2"),
                     "state_conflict")  # 换绑探活不可用

    def test_create_state_conflict_semantics_unchanged(self):  # Req: F321
        self.svc.redispatch_worker_identity("t9", "ses-a")
        self._reject(lambda: self.svc.create_worker_identity("t9", "ses-a"),
                     "state_conflict")  # 原 state_conflict 语义不变


class _LieOnceStore(GitStore):
    """pre-check 后 UoW 内现占用者——模拟并发竞争（首次查表谎报无占用）。"""

    def __init__(self, state):
        super().__init__(state)
        self._lied = False

    def session_binding_for_session(self, session_id):
        row = super().session_binding_for_session(session_id)
        if not self._lied and row is not None:
            self._lied = True
            return None  # 仅骗过 bind 的 pre-check（mutate 内现真）
        return row


class _RaceOnceStore:
    """bind 预检 credential 读后注入并发动作——F322 竞窗复现；其余全委托
    内层 store（与 ops 同实例，UoW 亲缘不破）；动作锁外/UoW 外完成。"""

    def __init__(self, inner, fire, pid, sid):
        self._inner, self._fire = inner, fire
        self._pid, self._sid, self._fired = pid, sid, False
        self.cred_reads = 0

    def credential_for_session(self, principal_id, session_id):
        self.cred_reads += 1
        row = self._inner.credential_for_session(principal_id, session_id)
        if (not self._fired and row is not None
                and (principal_id, session_id) == (self._pid, self._sid)):
            self._fired = True
            self._fire()  # 预检已见 live——竞窗内并发动作（UoW 外）
        return row  # 预检持旧视图放行，竞态如实复现

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _CountCredReadsStore:
    """credential_for_session 读计数——replay 不重读 credential 的取证面。"""

    def __init__(self, inner):
        self._inner = inner
        self.cred_reads = 0

    def credential_for_session(self, principal_id, session_id):
        self.cred_reads += 1
        return self._inner.credential_for_session(principal_id, session_id)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestBindMutateReject(_Base):
    def test_mutate_revalidate_reject_is_api_error(self):  # Req: F321
        v = self._issue()
        with self.store.uow():  # 占用者已在线——pre-check 被 _LieOnceStore 骗过
            self.store.put_principal("pr-x", "dispatcher")
            self.store.put_session_binding("pr-x", "ses-1", 1)
        racing = IdentityService(
            _LieOnceStore(self.home.state), self.ops, home=self.home.path,
            clock=lambda: self.now, sessions=self.sessions)
        self._reject(lambda: racing.bind(
            "pr-d1", "ses-1", 0, v.pointer_file, "pr-d1", "dispatcher",
            "op-b1"), "state_conflict")  # UoW 内复核拒（非 FrozenInstanceError）
        self.assertIsNone(self.store.get_session_binding("pr-d1"))  # 已回滚
        self.assertTrue((self.home.path / v.pointer_file).exists())


class TestBindRevokeRaceF322(_Base):
    """Req: F322 — bind 预检后并发 revoke 竞窗：UoW 内活性＋摘要复核。"""

    def _racing(self, fire):
        """竞窗 bind 面：预检读后（UoW 外）注入 fire 动作。"""
        return IdentityService(
            _RaceOnceStore(self.store, fire, "pr-d1", "ses-1"),
            self.ops, home=self.home.path, clock=lambda: self.now,
            sessions=self.sessions)

    def test_revoke_between_precheck_and_execute_conflict(self):  # Req: F322
        v = self._issue()
        # 指针置 .agora 形（F321 兼容位）——revoke 清 digest 目录连指针，
        # 此处隔离清理面，专测 bind 拒绝自身不消费指针。
        pointer = self._write_pair(".agora", "pr-d1", "ses-1",
                                   token=self._token_of(v).encode("utf-8"))
        racing = self._racing(lambda: self.svc.revoke_session(
            "pr-d1", "ses-1", BOOT, "root", "op-race"))  # 锁外 revoke
        self._reject(lambda: racing.bind(
            "pr-d1", "ses-1", 0, pointer, "pr-d1", "dispatcher",
            "op-b1"), "state_conflict")  # UoW 内活性复核拒
        self.assertIsNone(self.store.get_session_binding("pr-d1"))  # 零绑定
        self.assertTrue((self.home.path / pointer).exists())  # 指针保留可重试


    def test_revoke_reissue_digest_race_not_existence_only(self):  # Req: F322
        v = self._issue()
        pointer = self._write_pair(".agora", "pr-d1", "ses-1",
                                   token=self._token_of(v).encode("utf-8"))

        def fire():  # 预检后 revoke＋重签不同 token——存在性复核挡不住
            self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root", "op-race")
            self.svc.issue_dispatcher(BOOT, "root", "pr-d1", "ses-1", "op-re")

        self._reject(lambda: self._racing(fire).bind(
            "pr-d1", "ses-1", 0, pointer, "pr-d1", "dispatcher",
            "op-b1"), "state_conflict")  # 旧指针摘要≠新 live，须摘要复核拒
        self.assertIsNone(self.store.get_session_binding("pr-d1"))
        self.assertTrue((self.home.path / pointer).exists())  # 指针保留


    def test_stale_pointer_rejected_after_revoke_reissue(self):  # Req: F322
        v1 = self._issue(op="op-i1")
        old_token = self._token_of(v1)
        self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root", "op-r1")
        v2 = self._issue(op="op-i2")  # 重签不同 token
        self.assertNotEqual(self._token_of(v2), old_token)
        stale = self._write_pair("stale/ses-1", "pr-d1", "ses-1",
                                 token=old_token.encode("utf-8"))  # 残持旧指针
        self._reject(lambda: self.svc.bind(
            "pr-d1", "ses-1", 0, stale, "pr-d1", "dispatcher", "op-b1"),
            "state_conflict")  # 旧指针不得通过
        self.assertTrue((self.home.path / stale).exists())
        out = self._bind("pr-d1", "ses-1", 0, v2, "op-b2")  # 新指针完成绑定
        self.assertEqual(out["version"], 1)
        self.assertIsNone(self.svc.authenticate(old_token, "ses-1"))  # 旧失效
        self.assertIsNotNone(
            self.svc.authenticate(self._token_of(v2), "ses-1"))  # 新有效

    def test_replay_after_revoke_returns_first_result(self):  # Req: F322
        v = self._issue()
        first = self._bind("pr-d1", "ses-1", 0, v, "op-b1")
        self.assertTrue(first["pointer_consumed"])
        self.svc.revoke_session("pr-d1", "ses-1", BOOT, "root", "op-r1")
        counting = _CountCredReadsStore(self.store)
        replay_svc = IdentityService(counting, self.ops,
                                     home=self.home.path,
                                     clock=lambda: self.now,
                                     sessions=self.sessions)
        again = replay_svc.bind("pr-d1", "ses-1", 0, v.pointer_file,
                                "pr-d1", "dispatcher", "op-b1")
        self.assertEqual((again["principal_id"], again["session_id"],
                          again["version"], again["active"]),
                         ("pr-d1", "ses-1", 1, True))  # 返首次结果
        self.assertEqual(again["pointer_consumed"], False)  # 记账面（F321 语义）
        self.assertEqual(counting.cred_reads, 0)  # 不重读 credential


class TestBindPointer(_Base):
    """Req: F382 — bind_pointer 内部挂钩（dispatch bind 效果缝合口，
    effect_runner F341 鸭子面）：expected CAS＝现 binding 版本（None→0）、
    operation_id 派生 pointer 摘要段（同 pointer 单一键）、worker 自名义。"""

    def _worker(self, tid="t9", sid="ses-a"):
        v = self.svc.create_worker_identity(tid, sid)
        return worker_principal_for_task(tid), v

    def test_first_bind_v0_consumes_and_authenticates(self):  # Req: F382
        pid, v = self._worker()
        out = self.svc.bind_pointer(pid, "ses-a", v.pointer_file)
        self.assertEqual(out, {"principal_id": pid, "session_id": "ses-a",
                               "version": 1, "active": True,
                               "pointer_consumed": True})  # 首绑 v0→v1
        row = self.store.get_session_binding(pid)
        self.assertEqual((row["version"], row["session_id"], row["active"]),
                         (1, "ses-a", True))
        auth = self.svc.authenticate(self._token_of(v), "ses-a")
        self.assertEqual(auth["principal_id"], pid)  # 绑定即活

    def test_pointer_consumed_token_file_kept(self):  # Req: F382
        pid, v = self._worker()
        self.svc.bind_pointer(pid, "ses-a", v.pointer_file)
        self.assertFalse((self.home.path / v.pointer_file).exists())
        self.assertTrue((self.home.path / v.token_file).exists())  # 保留

    def test_replay_same_key_zero_file_read(self):  # Req: F382
        # 同 pointer 单一 operation 键；绑定版本未漂移（同目标 active 幂等
        # 不递增）→ 同键重放返首结果、零 credential 读（F321/F322 记账面）
        pid, v = self._worker()
        with self.store.uow():  # 预置同目标 active 绑定 v1（零漂移面）
            self.store.put_session_binding(pid, "ses-a", 1)
        self.sessions.alive_set = {"ses-a"}  # current 在案：换绑面探活
        first = self.svc.bind_pointer(pid, "ses-a", v.pointer_file)
        self.assertEqual(first["version"], 1)  # 同目标幂等不递增
        counting = _CountCredReadsStore(self.store)
        replay_svc = IdentityService(counting, self.ops,
                                     home=self.home.path,
                                     clock=lambda: self.now,
                                     sessions=self.sessions)
        again = replay_svc.bind_pointer(pid, "ses-a", v.pointer_file)
        self.assertEqual((again["principal_id"], again["version"],
                          again["active"]), (pid, 1, True))
        self.assertEqual(counting.cred_reads, 0)  # 重放零文件对账
        self.assertEqual(
            self.store.get_session_binding(pid)["version"], 1)

    def test_forged_pointer_conflict_keeps_pointer(self):  # Req: F382
        pid, _v = self._worker()  # live credential 在案——摘要不符路径
        pointer = self._write_pair("z/ses-a", pid, "ses-a",
                                   token=b"forged-token")
        self._reject(lambda: self.svc.bind_pointer(pid, "ses-a", pointer),
                     "state_conflict")  # 摘要≠live credential（坏形）
        self.assertTrue((self.home.path / pointer).exists())  # 指针保留

    def test_revoke_reissue_new_pointer_new_key(self):  # Req: F382
        # digest 派生键的理据：revoke/重签生新 pointer 即新 operation 键
        # ——确定性裸键会 canonical 漂移 idempotency_conflict 死锁（B册R1）
        pid, v1 = self._worker()
        self.svc.bind_pointer(pid, "ses-a", v1.pointer_file)
        self.svc.revoke_session(pid, "ses-a", BOOT, "root", "op-r1")
        self.sessions.alive_set = {"ses-a"}  # binding 在案：目标须 alive
        v2 = self.svc.create_worker_identity("t9", "ses-a")  # 重签同 session
        out = self.svc.bind_pointer(pid, "ses-a", v2.pointer_file)
        self.assertEqual(out["pointer_consumed"], True)  # 新键零死锁
        self.assertIsNotNone(
            self.svc.authenticate(self._token_of(v2), "ses-a"))

    def test_shape_gates(self):  # Req: F382——principal/session/pointer 校验
        pid, v = self._worker()
        self._reject(lambda: self.svc.bind_pointer(pid, None,
                                                   v.pointer_file),
                     "invalid_argument")
        self._reject(lambda: self.svc.bind_pointer("", "ses-a",
                                                   v.pointer_file),
                     "invalid_argument")
        self._reject(lambda: self.svc.bind_pointer(pid, "ses-a", ""),
                     "invalid_argument")

    def _join_svc(self):
        """compose 生产同款：identity 走 join 代理＋专用 OperationService。"""
        from agorad.compose_v4 import _JoinUowStore

        join = _JoinUowStore(self.store)
        return IdentityService(join, OperationService(join),
                               home=self.home.path, clock=lambda: self.now,
                               sessions=self.sessions)

    def test_semantic_reject_crosses_effect_uow(self):  # Req: F382 评审环R1
        # frozen ApiError 不可穿 effect 的裸 store UoW CM（F317）——
        # bind_pointer 统一转 UnrecoverableEffectError(code=api code)
        from agorad.access.effect_runner import UnrecoverableEffectError

        pid, v = self._worker()
        pointer = self._write_pair("z/ses-a", pid, "ses-a",
                                   token=b"forged-token")
        jsvc = self._join_svc()
        with self.store.uow():  # 模拟 effect UoW 在栈（裸 store CM）
            with self.assertRaises(UnrecoverableEffectError) as ctx:
                jsvc.bind_pointer(pid, "ses-a", pointer)
            self.assertEqual(ctx.exception.code, "state_conflict")
        self.assertTrue((self.home.path / pointer).exists())  # 指针保留

    def test_consume_lost_commit_retry_converges(self):  # Req: F382 评审环R1
        # join 面「消费先于外层提交」崩窗：指针已删、绑定/记账零落——
        # 重试经 pointer_digest 对账 live credential 收敛（不楔死）
        pid, v = self._worker()
        jsvc = self._join_svc()
        try:
            with self.store.uow():  # 模拟 effect UoW：bind 在事务内
                jsvc.bind_pointer(pid, "ses-a", v.pointer_file)
                raise RuntimeError("commit 前崩溃")  # 触发自然回滚
        except RuntimeError:
            pass
        self.assertFalse((self.home.path / v.pointer_file).exists())  # 已消费
        self.assertIsNone(self.store.get_session_binding(pid))  # 零绑定
        out = jsvc.bind_pointer(pid, "ses-a", v.pointer_file)  # 重试收敛
        self.assertEqual((out["version"], out["active"]), (1, True))
        self.assertEqual(out["pointer_consumed"], False)  # 记账面（缺席自证）
        self.assertEqual(
            self.store.get_session_binding(pid)["session_id"], "ses-a")
        auth = self.svc.authenticate(self._token_of(v), "ses-a")
        self.assertIsNotNone(auth)  # 绑定即活

    def test_liveness_conflict_maps_recoverable(self):  # Req: F382 评审环R2
        # 可等拒绝（目标 session 不 alive）→Recoverable（run waiting 口径，
        # F341「新建 session 或在启动：可等」），不误判 permanent blocked
        from agorad.access.effect_runner import RecoverableEffectError

        pid, v1 = self._worker(tid="t7", sid="ses-a")
        self.svc.bind_pointer(pid, "ses-a", v1.pointer_file)  # 首绑 v1
        v2 = self.svc.create_worker_identity("t7", "ses-b")  # 换绑新 pointer
        self.sessions.alive_set = set()  # 目标 ses-b 不 alive（旧号已死）
        with self.assertRaises(RecoverableEffectError):
            self.svc.bind_pointer(pid, "ses-b", v2.pointer_file)
        self.assertTrue((self.home.path / v2.pointer_file).exists())

    def test_expired_pointer_maps_unrecoverable(self):  # Req: F382 评审环R2
        # 指针专属永久事实（SecretFileError 不入 ApiError 转换面）——
        # 同壳转 Unrecoverable，effect 管道落账不楔 500 循环
        from agorad.access.effect_runner import UnrecoverableEffectError

        pid, v = self._worker()
        pointer = self._write_pair("z/ses-a", pid, "ses-a",
                                   token=self._token_of(v).encode("utf-8"))
        (self.home.path / pointer).write_text(json.dumps(
            {"version": 1, "principal_id": pid, "session_id": "ses-a",
             "token_file": f"{pointer.rsplit('/', 1)[0]}/credential.token",
             "expires_at_ms": 1}, sort_keys=True), encoding="utf-8")
        with self.assertRaises(UnrecoverableEffectError) as ctx:
            self.svc.bind_pointer(pid, "ses-a", pointer)
        self.assertEqual(ctx.exception.code, "pointer_expired")


class TestSessionShapeGate(_Base):
    def test_bind_rejects_none_and_non_str_session(self):  # Req: F321
        v = self._issue()
        for bad in (None, 123):
            self._reject(lambda b=bad: self.svc.bind(
                "pr-d1", b, 0, v.pointer_file, "pr-d1", "dispatcher",
                "op-bad"), "invalid_argument")  # 非 StorageError 直漏
        self._reject(lambda: self.svc.bind(
            "pr-d1", "root", 0, v.pointer_file, "pr-d1", "dispatcher",
            "op-bad"), "invalid_argument")  # 哨兵段

    def test_redispatch_rejects_none_session(self):  # Req: F321
        self._reject(lambda: self.svc.redispatch_worker_identity("t9", None),
                     "invalid_argument")  # 非 StorageError 直漏


class TestRedispatchRecovery(_Base):
    def test_redispatch_same_session_after_revoke(self):  # Req: F321
        r1 = self.svc.redispatch_worker_identity("t9", "ses-a")
        pid = r1["credential"].principal_id
        self.svc.revoke_session(pid, "ses-a", BOOT, "root", "op-r1")
        self.sessions.alive_set = {"ses-a"}  # binding 仍在案：目标须 alive
        r2 = self.svc.redispatch_worker_identity("t9", "ses-a")  # 重签＋重绑
        self.assertIsNotNone(  # 新 credential 摘要对账通过（不撞旧 operation）
            self.store.credential_for_session(pid, "ses-a"))
        self.assertEqual(r2["binding"]["version"], 1)  # 幂等不递增
        self.assertIsNotNone(self.svc.authenticate(
            self._token_of(r2["credential"]), "ses-a"))

    def test_return_to_previous_session(self):  # Req: F321
        self.svc.redispatch_worker_identity("t9", "ses-a")
        self.sessions.alive_set = {"ses-b"}
        r2 = self.svc.redispatch_worker_identity("t9", "ses-b")  # 换绑 v2
        self.assertEqual(r2["binding"]["version"], 2)
        self.sessions.alive_set = {"ses-a"}  # 旧号 ses-b 已死、目标 alive
        r3 = self.svc.redispatch_worker_identity("t9", "ses-a")  # 回派重签
        self.assertEqual(r3["binding"]["version"], 3)
        self.assertIsNone(self.store.session_binding_for_session("ses-b"))
        self.assertIsNotNone(self.svc.authenticate(
            self._token_of(r3["credential"]), "ses-a"))


class TestProtocols(_Base):
    def test_protocol_declarations(self):  # Req: F321
        self.assertIsInstance(_Gateway(), SessionGateway)
        self.assertIsInstance(self.store, IdentityStore)
        for name in ("put_session_binding", "session_binding_for_session"):
            self.assertTrue(callable(getattr(IdentityStore, name, None)))


if __name__ == "__main__":
    unittest.main()
