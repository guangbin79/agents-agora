"""Req: F298 — 会话牌生命周期：启动清扫回收超龄会话牌。

断言清单（任务页 ag-8ad1e3，逐条机械判定）：a 四牌样例只删超龄会话牌
（审计恰一条 count=1）；b 文件清理（删牌文件除、余牌文件留）；c 幂等
（二扫零删除零事件）；d 单项删除失败 sweep 不抛、其余清扫照常；f 会话号
正则与 tasksvc._KILL_SID_RE 互锁（同一组样例两侧判定一致）。

Req: F300 — 回收误删修正＋边界：g 改绑刷新 created_ms（回收龄＝距上次
签发/改绑）且血统保留；h 恰落 30 天截止时刻/created_ms 为空的牌不删；
i 审计事件写入失败 sweep 不抛、删除已生效、stderr 一行留痕。
"""
import contextlib
import io
import pathlib
import unittest

from agorad import authsvc
from agorad.authsvc import AuthService
from agorad.domain import Credential
from agorad.gitstore import GitStore
from agorad.tasksvc import _KILL_SID_RE
from tests import v3_harness as harness

DAY = 86_400_000


class FakeClock:
    def __init__(self, ms=1_000_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms


class TestSessionCredGc(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.auth = AuthService(self.storage, home=str(self.home.path),
                                clock=self.clock)

    def put(self, sid, token, *, task_id=None, age_ms=0):
        self.home.write_credential(task_id or sid, token)
        with self.storage.uow():
            self.storage.put_credential(Credential(
                sid=sid, token=token, task_id=task_id,
                created_ms=self.clock() - age_ms))
        return sid

    def seed_four(self):
        self.put("ses-old", "tok-old", age_ms=31 * DAY)
        self.put("ses-new", "tok-new", age_ms=29 * DAY)
        self.put("issue-agent:x", "tok-agent", age_ms=31 * DAY)
        self.put("ses-w1", "tok-w", task_id="ag-t1", age_ms=31 * DAY)

    def svc(self):
        # 生产口径（compose V3Stack.start）：清扫前新构造（签发/直写仓库后内存索引随建随新）
        return AuthService(self.storage, home=str(self.home.path),
                           clock=self.clock)

    def events(self, name):
        return [e for e in self.storage.events_all() if e.event == name]

    def test_a_only_overage_session_cred_revoked(self):
        self.seed_four()
        n = self.svc().sweep()
        creds = {c.sid for c in self.storage.credentials_all()}
        self.assertEqual(creds, {"ses-new", "issue-agent:x", "ses-w1"})
        self.assertEqual(n, 1)
        evs = self.events("session_cred_revoked")
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].detail, {"count": 1})

    def test_b_token_file_removed_only_for_revoked(self):
        self.seed_four()
        cred_dir = self.home.credentials
        self.svc().sweep()
        self.assertFalse((cred_dir / "ses-old.token").exists())
        for name in ("ses-new.token", "issue-agent:x.token", "ag-t1.token"):
            self.assertTrue((cred_dir / name).exists(), name)

    def test_c_idempotent_second_sweep_zero(self):
        self.seed_four()
        self.svc().sweep()
        before = len(self.storage.events_all())
        self.assertEqual(self.svc().sweep(), 0)
        self.assertEqual(len(self.storage.events_all()), before)

    def test_d_delete_failure_does_not_block_sweep(self):
        self.put("ses-old", "tok-old", age_ms=31 * DAY)
        self.home.write_credential("ag-junk", "tok-junk")  # 孤儿文件（无 DB 行）
        def boom(sid):
            raise RuntimeError("delete sick")
        self.storage.delete_credential = boom
        n = self.svc().sweep()  # 不抛
        self.assertEqual(n, 1)  # 其余清扫照常：孤儿文件除
        self.assertIsNotNone(self.storage.get_credential("ses-old"))
        self.assertEqual(self.events("session_cred_revoked"), [])

    def test_f_sid_regex_interlock_with_tasksvc(self):
        mine = authsvc._SESSION_SID_RE
        samples = ["ses-d9c057b11ffe9EdzNLTQKu4rly", "ses_1", "ses-A09",
                   "root", "issue-agent:x", "ses", "ses-", "ses-_x",
                   "ses x", "SES-1", "xsess-1", "ses-1 extra", "", "ses-九"]
        for s in samples:
            self.assertEqual(bool(mine.fullmatch(s)),
                             bool(_KILL_SID_RE.fullmatch(s)), repr(s))
        self.assertTrue(mine.fullmatch("ses-d9c057b11ffe9EdzNLTQKu4rly"))
        self.assertFalse(mine.fullmatch("root"))
        self.assertFalse(mine.fullmatch("issue-agent:x"))

    def test_g_rebind_refreshes_created_ms_and_keeps_lineage(self):
        # Req: F300 a——31 天前签发的会话牌 rebind 改绑后 created_ms 刷新
        # （回收龄＝距上次签发/改绑），随后 sweep 不删；血统保留在改绑后的
        # 行上（旧 sid 行被删，是血统链唯一载体）。
        self.put("ses-old", "tok-old", age_ms=31 * DAY)
        tok = self.auth.rebind("ses-old", "ses-reborn")
        self.assertEqual(tok, "tok-old")
        cred = self.storage.get_credential("ses-reborn")
        self.assertEqual(cred.created_ms, self.clock.ms)  # 距今 <1s（时钟注入）
        self.assertEqual(cred.lineage, ("ses-old",))
        self.assertIsNone(self.storage.get_credential("ses-old"))
        self.assertEqual(self.svc().sweep(), 0)  # 不删：回收龄已重置
        self.assertIsNotNone(self.storage.get_credential("ses-reborn"))
        self.assertTrue(self.svc().same_lineage("ses-reborn", "ses-old"))

    def test_gc_days_injectable(self):
        self.put("ses-old", "tok-old", age_ms=31 * DAY)
        svc = AuthService(self.storage, home=str(self.home.path),
                          clock=self.clock, gc_days=32)
        self.assertEqual(svc.sweep(), 0)  # 31 天 < 注入龄 32：不动
        self.assertIsNotNone(self.storage.get_credential("ses-old"))

    def test_h_boundary_exactly_cutoff_and_none_kept(self):
        # Req: F300 b——created_ms 恰等于 30 天截止时刻的牌不删；created_ms
        # 为空的牌不删。
        self.put("ses-edge", "tok-edge", age_ms=30 * DAY)  # = 截止时刻
        self.home.write_credential("ses-none", "tok-none")  # 先文件后记账（签发铁则）
        with self.storage.uow():
            self.storage.put_credential(
                Credential(sid="ses-none", token="tok-none"))
        self.assertEqual(self.svc().sweep(), 0)
        self.assertIsNotNone(self.storage.get_credential("ses-edge"))
        self.assertIsNotNone(self.storage.get_credential("ses-none"))

    def test_i_audit_write_failure_does_not_abort_sweep(self):
        # Req: F300 c——审计事件写入抛异常：sweep 不抛，已提交的删除生效，
        # 返回值仍是其余清扫的计数，stderr 一行留痕。
        self.put("ses-old", "tok-old", age_ms=31 * DAY)
        self.home.write_credential("ag-junk", "tok-junk")  # 孤儿文件（无 DB 行）
        def boom(ev):
            raise RuntimeError("audit sick")
        self.storage.append_event = boom
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            n = self.svc().sweep()  # 不抛
        self.assertIn("session_cred_revoked", err.getvalue())
        self.assertEqual(n, 2)  # 其余清扫计数：孤儿文件 1＋本步删除 1
        self.assertIsNone(self.storage.get_credential("ses-old"))  # 删除已生效
        self.assertEqual(self.events("session_cred_revoked"), [])

    def test_j_index_question_branch_uses_peek_role(self):
        # Req: F300 e——源码断言：index.ts 的 question 分支用原始角色查询
        # （peekCredentialRole）判角色，而不是 getCredential 直判。
        index_ts = (pathlib.Path(__file__).resolve().parent.parent
                    / "agora-plugin" / "index.ts")
        src = index_ts.read_text(encoding="utf-8")
        at = src.index('event.tool === "question"')
        branch = src[at:src.index("return;", at)]
        self.assertIn("peekCredentialRole(event.sessionID)", branch)
        self.assertNotIn("questionGate(getCredential(", branch)
