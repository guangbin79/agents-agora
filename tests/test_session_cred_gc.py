"""Req: F298 — 会话牌生命周期：启动清扫回收超龄会话牌。

断言清单（任务页 ag-8ad1e3，逐条机械判定）：a 四牌样例只删超龄会话牌
（审计恰一条 count=1）；b 文件清理（删牌文件除、余牌文件留）；c 幂等
（二扫零删除零事件）；d 单项删除失败 sweep 不抛、其余清扫照常；f 会话号
正则与 tasksvc._KILL_SID_RE 互锁（同一组样例两侧判定一致）。
"""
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

    def test_gc_days_injectable(self):
        self.put("ses-old", "tok-old", age_ms=31 * DAY)
        svc = AuthService(self.storage, home=str(self.home.path),
                          clock=self.clock, gc_days=32)
        self.assertEqual(svc.sweep(), 0)  # 31 天 < 注入龄 32：不动
        self.assertIsNotNone(self.storage.get_credential("ses-old"))
