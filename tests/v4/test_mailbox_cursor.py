"""Req: F335 — MailboxService 纯 pull／单调 ack CAS 与崩溃恢复测试。

先红后绿：pull＝个人 inbox 只读投影（task/direct/system to=self 且
sequence>last_ack_sequence、sequence 升序、limit 1..50、peer/staff 不入、
零写零 operation、has_more/duplicate_possible、响应丢失重拉一致性）；ack＝
类型闸、已提交最大 sequence 与跳号空洞拒、目标态快路径（reentered=True
零校验零写）、expected_cursor_version CAS（version_conflict 零副作用）、
幂等重放与 idempotency_conflict、并发双 ack 恰一次 cursor_version 推进
不 lost update、update-ref failpoint 后 cursor/operation 均不可见重试可
成功、已提交 ack 重启保持且换 session/rebind 不变。
"""
import threading
import unittest

from agorad.api import ApiError
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness

NOW = 1_700_000_000_000
FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW)
        self.mbox = MailboxService(self.store, self.ops, clock=lambda: NOW)
        with self.store.uow():
            for pid, role in (("pr-root", "root"), ("pr-d1", "dispatcher"),
                              ("pr-w1", "worker"), ("pr-w2", "worker")):
                self.store.put_principal(pid, role)

    def task(self, owner="pr-root", role="root", op="t-1", assignee=None,
             project_dir=None):
        ex = {"project_dir": project_dir} if project_dir else {}
        t = self.tasks.create(owner, role,
                              TaskCreateSpec(goal="g", execution=ex), op)
        if assignee:
            t = self.tasks.assign_for_dispatch(t.id, assignee, t.version)
        return t

    def send(self, actor="pr-root", role="root", op="m-1", **params):
        params.setdefault("channel", "task")
        params.setdefault("kind", "note")
        params.setdefault("body", "b")
        return self.mbox.create(actor, role, params, op)

    def seed(self, mid, channel="task", kind="note", to="pr-d1",
             frm="pr-root", task_id=None, body="b", tag=None):
        d = {"id": mid, "sequence": 0, "channel": channel, "kind": kind,
             "task_id": task_id, "repo": None, "from_principal_id": frm,
             "to_principal_id": to, "body": body, "tag": tag,
             "created_at_ms": NOW, "wake": False}
        with self.store.uow():
            return self.store.put_message_v4(d)

    def obj_count(self) -> int:
        obs = harness.GitJournalObserver(self.home.state)
        return len(obs.paths())

    def cursor(self, pid="pr-d1") -> dict:
        return self.store.get_inbox_cursor(pid)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")


class TestInbox(_Base):
    """pull 装置：d1←w1 在 t 上 task 消息＋root→d1 direct＋system，
    外加不入 inbox 的 peer/staff/他人消息。"""

    def setUp(self):
        super().setUp()
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-t",
                           project_dir="/ra", assignee="pr-w1")
        self.m_task = self.send("pr-w1", "worker", op="m-1",
                                task_id=self.t.id)  # w1→d1
        self.m_direct = self.send(op="m-2", channel="direct", kind="coord",
                                  to_principal_id="pr-d1")  # root→d1
        self.m_sys = self.seed("msg-sys", channel="system", kind="system",
                               to="pr-d1")
        self.m_peer = self.send("pr-w1", "worker", op="m-3", channel="peer",
                                tag="claim")  # peer 不入 inbox
        self.m_staff = self.send(op="m-4", channel="staff", repo="/rb")
        self.m_other = self.seed("msg-w1", to="pr-w1",
                                 frm="pr-d1")  # 他人 inbox

    def test_inbox_projection_order_and_shape(self):  # Req: F335
        out = self.mbox.pull("pr-d1", "dispatcher")
        self.assertEqual([i["id"] for i in out["items"]],
                         [self.m_task["id"], self.m_direct["id"],
                          self.m_sys["id"]])  # peer/staff/他人不入，升序
        self.assertEqual([i["sequence"] for i in out["items"]],
                         [self.m_task["sequence"], self.m_direct["sequence"],
                          self.m_sys["sequence"]])
        self.assertEqual(out["inbox"], {"last_ack_sequence": 0,
                                        "cursor_version": 0})
        self.assertTrue(out["duplicate_possible"])  # items 非空
        self.assertFalse(out["has_more"])
        self.assertEqual(out["items"][0], self.m_task)  # 全载荷深拷贝
        self.assertEqual(set(out), {"items", "inbox", "has_more",
                                    "duplicate_possible"})

    def test_worker_pull_system_inbox(self):  # Req: F335
        out = self.mbox.pull("pr-w1", "worker")
        self.assertEqual([i["id"] for i in out["items"]], ["msg-w1"])
        out_root = self.mbox.pull("pr-root", "root")
        self.assertEqual(out_root["items"], [])  # root 无 to=self 消息

    def test_pull_after_ack_and_limit_window(self):  # Req: F335
        s1 = self.m_task["sequence"]
        r = self.mbox.ack("pr-d1", "dispatcher", s1, 0, "a-1")
        self.assertEqual(r, {"last_ack_sequence": s1, "cursor_version": 1,
                             "reentered": False})
        out = self.mbox.pull("pr-d1", "dispatcher", limit=50)
        self.assertEqual([i["id"] for i in out["items"]],
                         [self.m_direct["id"], self.m_sys["id"]])
        self.assertEqual(out["inbox"], {"last_ack_sequence": s1,
                                        "cursor_version": 1})
        page = self.mbox.pull("pr-d1", "dispatcher", limit=1)
        self.assertEqual([i["id"] for i in page["items"]],
                         [self.m_direct["id"]])
        self.assertTrue(page["has_more"])  # 还有未确认后续
        self.assertTrue(page["duplicate_possible"])
        tail = self.mbox.pull("pr-d1", "dispatcher", limit=50)
        self.assertFalse(tail["has_more"])

    def test_pull_read_only_repeatable_zero_operation(self):  # Req: F335
        first = self.mbox.pull("pr-d1", "dispatcher", limit=2)
        before = self.obj_count()
        again = self.mbox.pull("pr-d1", "dispatcher", limit=2)
        self.assertEqual(again, first)  # 响应丢失重拉一致（无并发写前提）
        self.assertEqual(self.cursor(), {"principal_id": "pr-d1",
                                         "last_ack_sequence": 0,
                                         "cursor_version": 0})  # cursor 不动
        self.assertEqual(self.obj_count(), before)  # 零写：无对象落盘
        self.assertIsNone(self.store.get_operation("pr-d1", "mailbox_ack",
                                                   "ghost"))

    def test_pull_empty_inbox_defaults(self):  # Req: F335
        out = self.mbox.pull("pr-w2", "worker")
        self.assertEqual((out["items"], out["has_more"],
                          out["duplicate_possible"]), ([], False, False))
        self.assertEqual(out["inbox"], {"last_ack_sequence": 0,
                                        "cursor_version": 0})

    def test_pull_validation(self):  # Req: F335
        for bad in (0, 51, True, "2", 2.5, None):
            self._code(lambda b=bad: self.mbox.pull("pr-d1", "dispatcher",
                                                    limit=b),
                       "invalid_argument")
        self._code(lambda: self.mbox.pull("pr-d1", "bogus"),
                   "invalid_argument")
        self._code(lambda: self.mbox.pull("", "dispatcher"),
                   "invalid_argument")
        self._code(lambda: self.mbox.pull(7, "root"), "invalid_argument")
        self.assertEqual(self.mbox.pull("pr-d1", "dispatcher",
                                        limit=1)["inbox"],
                         {"last_ack_sequence": 0, "cursor_version": 0})


class TestAck(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-t",
                           project_dir="/ra", assignee="pr-w1")
        self.m1 = self.send("pr-w1", "worker", op="m-1", task_id=self.t.id)
        self.m2 = self.send(op="m-2", channel="direct", kind="coord",
                            to_principal_id="pr-d1")
        self.m3 = self.seed("msg-sys", channel="system", kind="system",
                            to="pr-d1")
        self.s1, self.s2, self.s3 = (self.m1["sequence"],
                                     self.m2["sequence"],
                                     self.m3["sequence"])

    def test_first_advance_persists_and_pull_skips(self):  # Req: F335
        r = self.mbox.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")
        self.assertEqual(r, {"last_ack_sequence": self.s2,
                             "cursor_version": 1, "reentered": False})
        self.assertEqual(self.cursor()["cursor_version"], 1)
        out = self.mbox.pull("pr-d1", "dispatcher")
        self.assertEqual([i["id"] for i in out["items"]], ["msg-sys"])
        fresh = GitStore(self.home.state)  # 已提交持久
        self.assertEqual(fresh.get_inbox_cursor("pr-d1")["cursor_version"], 1)

    def test_target_state_fast_path(self):  # Req: F335
        self.mbox.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")
        before = self.obj_count()
        again = self.mbox.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")
        self.assertEqual(again, {"last_ack_sequence": self.s2,
                                 "cursor_version": 1,
                                 "reentered": True})  # 目标态快路径
        other = self.mbox.ack("pr-d1", "dispatcher", self.s1, 999, "a-2")
        self.assertEqual(other["reentered"], True)  # 不校验旧 expected
        self.assertEqual(other["last_ack_sequence"], self.s2)  # 返当前游标
        zero = self.mbox.ack("pr-d1", "dispatcher", 0, 0, "a-3")
        self.assertEqual(zero, {"last_ack_sequence": self.s2,
                                "cursor_version": 1, "reentered": True})
        self.assertEqual(self.cursor()["cursor_version"], 1)  # 不增版本
        self.assertEqual(self.obj_count(), before)  # 不写 operation/对象

    def test_stale_expected_version_conflict(self):  # Req: F335
        self.mbox.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")
        before = self.obj_count()
        self._code(lambda: self.mbox.ack("pr-d1", "dispatcher", self.s3, 0,
                                         "a-2"), "version_conflict")
        self.assertEqual(self.cursor(), {"principal_id": "pr-d1",
                                         "last_ack_sequence": self.s2,
                                         "cursor_version": 1})  # 零副作用
        self.assertEqual(self.obj_count(), before)  # 无 operation 落盘
        r = self.mbox.ack("pr-d1", "dispatcher", self.s3, 1, "a-2")
        self.assertEqual(r, {"last_ack_sequence": self.s3,
                             "cursor_version": 2, "reentered": False})

    def test_through_future_and_hole_rejected(self):  # Req: F335
        self._code(lambda: self.mbox.ack("pr-d1", "dispatcher", self.s3 + 1,
                                         0, "a-f"), "invalid_argument")
        try:  # 弃单造跳号空洞：号永不复用
            with self.store.uow():
                self.store.put_message_v4(
                    {"id": "msg-hole", "sequence": 0, "channel": "system",
                     "kind": "system", "task_id": None, "repo": None,
                     "from_principal_id": "pr-root",
                     "to_principal_id": "pr-d1", "body": "x", "tag": None,
                     "created_at_ms": NOW, "wake": False})
                raise RuntimeError("abort")
        except RuntimeError:
            pass
        m4 = self.seed("msg-sys2", channel="system", kind="system",
                       to="pr-d1")
        self.assertGreater(m4["sequence"], self.s3 + 1)  # 弃单号不复用
        hole = self.s3 + 1  # 空洞内号：无消息且永不复用
        before = self.obj_count()
        self._code(lambda: self.mbox.ack("pr-d1", "dispatcher", hole, 0,
                                         "a-h"), "invalid_argument")
        self.assertEqual(self.cursor()["cursor_version"], 0)  # 零副作用
        self.assertEqual(self.obj_count(), before)
        r = self.mbox.ack("pr-d1", "dispatcher", m4["sequence"], 0, "a-ok")
        self.assertEqual(r["reentered"], False)  # 已提交最大 sequence 可过

    def test_type_and_actor_validation_zero_side_effect(self):  # Req: F335
        before = self.obj_count()
        for bad in (True, "2", -1, 1.5, None):
            self._code(lambda b=bad: self.mbox.ack("pr-d1", "dispatcher", b,
                                                   0, "a-x"),
                       "invalid_argument")
        for bad in (True, "0", -1, 1.5, None):
            self._code(lambda b=bad: self.mbox.ack("pr-d1", "dispatcher",
                                                   self.s1, b, "a-x"),
                       "invalid_argument")
        for bad in ("", 7, "a:b"):
            self._code(lambda b=bad: self.mbox.ack("pr-d1", "dispatcher",
                                                   self.s1, 0, b),
                       "invalid_argument")
        self._code(lambda: self.mbox.ack("pr-d1", "bogus", self.s1, 0,
                                         "a-x"), "invalid_argument")
        self._code(lambda: self.mbox.ack("", "dispatcher", self.s1, 0,
                                         "a-x"), "invalid_argument")
        self._code(lambda: self.mbox.ack("a:b", "root", self.s1, 0,
                                         "a-x"),
                   "invalid_argument")  # store ident 段保留 ':' 提前拒（ocr 后 B 册）
        self.assertEqual(self.cursor()["cursor_version"], 0)
        self.assertEqual(self.obj_count(), before)  # 全拒零副作用

    def test_same_operation_different_payload_conflict(self):  # Req: F335
        self.mbox.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")
        self._code(lambda: self.mbox.ack("pr-d1", "dispatcher", self.s3, 1,
                                         "a-1"), "idempotency_conflict")
        self.assertEqual(self.cursor()["last_ack_sequence"], self.s2)

    def test_committed_max_is_global(self):  # Req: F335
        # 已提交最大 sequence 取 messages_v4_all() 全局面：空 inbox 的
        # principal 也可 ack 至全局已提交号（后续自有消息号必更大，不遮蔽）
        r = self.mbox.ack("pr-w2", "worker", self.s3, 0, "a-g")
        self.assertEqual(r, {"last_ack_sequence": self.s3,
                             "cursor_version": 1, "reentered": False})
        self.assertEqual(self.mbox.pull("pr-w2", "worker")["items"], [])


class TestAckBaseline(_Base):
    """空仓基线（零消息装置）：0＝游标原点，正数越过全局 max 拒。"""

    def test_empty_store_zero_baseline(self):  # Req: F335
        r = self.mbox.ack("pr-w2", "worker", 0, 0, "a-0")
        self.assertEqual(r, {"last_ack_sequence": 0, "cursor_version": 0,
                             "reentered": True})  # 0＝游标原点非未来非空洞
        self._code(lambda: self.mbox.ack("pr-w2", "worker", 1, 0, "a-1"),
                   "invalid_argument")  # 越过已提交最大 sequence
        self._code(lambda: self.mbox.ack("pr-w2", "worker", 1, 5, "a-2"),
                   "invalid_argument")  # 未来号闸先于版本闸
        self.assertEqual(self.cursor("pr-w2")["cursor_version"], 0)


class TestAckConcurrency(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-t",
                           assignee="pr-w1")
        self.seq = [self.send("pr-w1", "worker", op=f"m-{i}",
                              task_id=self.t.id)["sequence"]
                    for i in range(4)]

    def _race(self, throughs, expected=0):
        """两线程并发 ack（不同 operation_id）；返回 (结果/异常) 列表。"""
        barrier = threading.Barrier(2)
        box = {}

        def work(through, op):
            barrier.wait(timeout=10)
            try:
                box[op] = self.mbox.ack("pr-d1", "dispatcher", through,
                                        expected, op)
            except ApiError as e:
                box[op] = e

        ts = [threading.Thread(target=work, args=(throughs[i], f"op-{i}"))
              for i in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in ts), "死锁")
        return [box[f"op-{i}"] for i in range(2)]

    @staticmethod
    def _advanced(out) -> bool:
        return isinstance(out, dict) and not out["reentered"]

    def test_concurrent_two_acks_single_version_advance(self):  # Req: F335
        outs = self._race([self.seq[1], self.seq[3]])  # 前后错开
        cur = self.cursor()
        self.assertEqual(cur["cursor_version"], 1)  # 恰一次推进
        self.assertIn(cur["last_ack_sequence"], (self.seq[1], self.seq[3]))
        advanced = [o for o in outs if self._advanced(o)]
        self.assertEqual(len(advanced), 1)  # 不能 lost update
        for o in outs:  # 另一按线程顺序 version_conflict 或目标态幂等
            if self._advanced(o):
                self.assertEqual(o["last_ack_sequence"],
                                 cur["last_ack_sequence"])
            else:
                self.assertTrue(
                    (isinstance(o, ApiError) and o.code == "version_conflict")
                    or (isinstance(o, dict) and o["reentered"]))

    def test_concurrent_same_through_idempotent_no_double_advance(self):
        outs = self._race([self.seq[1], self.seq[1]])  # Req: F335
        cur = self.cursor()
        self.assertEqual((cur["cursor_version"], cur["last_ack_sequence"]),
                         (1, self.seq[1]))  # 恰一次推进
        self.assertEqual(len([o for o in outs if self._advanced(o)]), 1)
        settles = self.mbox.ack("pr-d1", "dispatcher", self.seq[3], 1, "s-1")
        self.assertEqual(settles["reentered"], False)  # 后续 ack 可继续


class TestCrashRecovery(_Base):
    def setUp(self):
        super().setUp()
        self.injector = harness.FaultInjector()
        for fp in FAILPOINTS:  # 全量注册：未注册名 fire 即 ValueError
            self.injector.register(fp)
        self.store = GitStore(self.home.state, injector=self.injector)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW)
        self.mbox = MailboxService(self.store, self.ops, clock=lambda: NOW)
        with self.store.uow():
            for pid, role in (("pr-root", "root"), ("pr-d1", "dispatcher"),
                              ("pr-w1", "worker")):
                self.store.put_principal(pid, role)
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-t",
                           assignee="pr-w1")
        self.m1 = self.send("pr-w1", "worker", op="m-1", task_id=self.t.id)
        self.m2 = self.send("pr-w1", "worker", op="m-2", task_id=self.t.id)
        self.s1, self.s2 = self.m1["sequence"], self.m2["sequence"]

    def test_update_ref_before_cursor_operation_invisible_retry(self):
        self.injector.arm("update-ref", "before")  # Req: F335
        with self.assertRaises(harness.FaultInjected):
            self.mbox.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")
        fresh = GitStore(self.home.state)  # 弃单：cursor 与 operation 均不可见
        self.assertEqual(fresh.get_inbox_cursor("pr-d1"),
                         {"principal_id": "pr-d1", "last_ack_sequence": 0,
                          "cursor_version": 0})
        self.assertIsNone(fresh.get_operation("pr-d1", "mailbox_ack", "a-1"))
        self.assertEqual([m["id"] for m in
                          fresh.messages_v4_for_principal("pr-d1")],
                         [self.m1["id"], self.m2["id"]])  # 先前提交不受累
        self.injector.disarm("update-ref")
        retry = MailboxService(fresh,
                               OperationService(fresh, clock=lambda: NOW),
                               clock=lambda: NOW)
        r = retry.ack("pr-d1", "dispatcher", self.s2, 0, "a-1")  # 同 op 重试
        self.assertEqual(r, {"last_ack_sequence": self.s2,
                             "cursor_version": 1, "reentered": False})
        self.assertIsNotNone(
            fresh.get_operation("pr-d1", "mailbox_ack", "a-1"))

    def test_committed_ack_survives_reopen_and_rebind(self):  # Req: F335
        self.mbox.ack("pr-d1", "dispatcher", self.s1, 0, "a-1")
        with self.store.uow():  # 换 session/rebind：cursor 按 principal 键
            self.store.put_session_binding("pr-d1", "ses-a", 1)
        fresh = GitStore(self.home.state)
        self.assertEqual(fresh.get_inbox_cursor("pr-d1"),
                         {"principal_id": "pr-d1",
                          "last_ack_sequence": self.s1, "cursor_version": 1})
        svc = MailboxService(fresh,
                             OperationService(fresh, clock=lambda: NOW),
                             clock=lambda: NOW)
        out = svc.pull("pr-d1", "dispatcher")
        self.assertEqual([i["id"] for i in out["items"]], [self.m2["id"]])
        self.assertEqual(out["inbox"]["cursor_version"], 1)  # 重启保持
        with fresh.uow():  # 再 rebind 不变
            fresh.put_session_binding("pr-d1", "ses-b", 2)
        r = svc.ack("pr-d1", "dispatcher", self.s2, 1, "a-2")
        self.assertEqual(r, {"last_ack_sequence": self.s2,
                             "cursor_version": 2, "reentered": False})


if __name__ == "__main__":
    unittest.main()
