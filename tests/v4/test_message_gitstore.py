"""Req: F333 — v4 message/inbox cursor 模型与 GitStore 持久化测试：
严格类型模型、全局 sequence 独立高水位（弃单不复用）、不可变深拷贝、id
幂等/冲突、个人 inbox 通道过滤、cursor 缺省/单调/重启保持、非法写入即拒
且重开不 corruption、对象路径 v4 族禁复用 v3、恒 dict 不漏模型类型。"""
import dataclasses
import unittest

from agorad.api import ApiError
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model import Channel, InboxCursor, Message, MessageKind
from tests import v3_harness as harness


def _msg(seq=0, mid="msg-a", channel="task", kind="note", to="pr-1",
         frm="pr-0", body="b", created=111, **over):
    d = {"id": mid, "sequence": seq, "channel": channel, "kind": kind,
         "task_id": "ag-1", "repo": None, "from_principal_id": frm,
         "to_principal_id": to, "body": body, "tag": None,
         "created_at_ms": created, "wake": False}
    d.update(over)
    return d


class TestMessageModel(unittest.TestCase):
    """纯模型严格类型面（零 I/O）。"""

    BASE = dict(id="msg-1", sequence=0, channel=Channel.TASK,
                kind=MessageKind.NOTE, task_id=None, repo=None,
                from_principal_id="pr-1", to_principal_id="pr-2",
                body="b", tag=None, created_at_ms=1)

    def test_strict_types(self):  # Req: F333
        m = Message(**self.BASE)  # 合法基线
        self.assertFalse(m.wake)  # 仅 wake 缺省
        with self.assertRaises(dataclasses.FrozenInstanceError):
            m.body = "x"
        for field, bad in (
                ("id", ""), ("id", 1), ("id", None),
                ("sequence", True), ("sequence", -1), ("sequence", "0"),
                ("channel", "task"), ("kind", "note"),
                ("task_id", 5), ("repo", 2.5), ("to_principal_id", ["x"]),
                ("tag", 0),
                ("from_principal_id", ""), ("from_principal_id", None),
                ("body", None), ("body", 3),
                ("created_at_ms", True), ("created_at_ms", "1"),
                ("wake", 1), ("wake", None)):
            over = dict(self.BASE)
            over[field] = bad
            with self.assertRaises(ApiError):
                Message(**over)

    def test_inbox_cursor_defaults_and_types(self):  # Req: F333
        self.assertEqual((InboxCursor("pr-1").last_ack_sequence,
                          InboxCursor("pr-1").cursor_version), (0, 0))
        self.assertEqual(InboxCursor("pr-1", 5, 2).last_ack_sequence, 5)
        for last, ver in ((True, 0), (0, True), (-1, 0), (0, -1),
                          ("1", 0), (0, 1.5)):
            with self.assertRaises(ApiError):
                InboxCursor("pr-1", last, ver)
        with self.assertRaises(ApiError):
            InboxCursor("")
        with self.assertRaises(ApiError):
            InboxCursor(7)

    def test_to_data_from_data_roundtrip(self):  # Req: F333
        m = Message(id="msg-h", sequence=0, channel=Channel.PEER,
                    kind=MessageKind.RESULT, task_id="ag-1", repo="r",
                    from_principal_id="a", to_principal_id=None,
                    body="", tag="t", created_at_ms=9, wake=True)
        d = m.to_data()
        self.assertEqual(set(d), {"id", "sequence", "channel", "kind",
                                  "task_id", "repo", "from_principal_id",
                                  "to_principal_id", "body", "tag",
                                  "created_at_ms", "wake"})
        self.assertEqual(Message.from_data(d), m)
        d["channel"] = ["bogus"]  # 非法值＋unhashable（Py≤3.11 TypeError 面）
        with self.assertRaises(ApiError):
            Message.from_data(d)
        d["channel"] = "peer"
        d["extra"] = 1
        with self.assertRaises(ApiError):
            Message.from_data(d)
        del d["extra"]
        d.pop("tag")
        with self.assertRaises(ApiError):
            Message.from_data(d)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state)

    def paths(self, prefix) -> list:
        obs = harness.GitJournalObserver(self.home.state)
        return sorted(p for p in obs.paths() if p.startswith(prefix))

    def put(self, **over) -> dict:
        with self.store.uow():
            return self.store.put_message_v4(_msg(**over))

    def ack(self, pid="pr-1", last=1, store=None) -> dict:
        st = store or self.store
        with st.uow():
            return st.upsert_inbox_cursor(pid, last)


class TestMessageRepository(_Base):
    def test_sequence_assigned_strictly_increasing(self):  # Req: F333
        a = self.put(mid="msg-a")
        b = self.put(mid="msg-b")
        self.assertEqual((a["sequence"], b["sequence"]), (1, 2))
        self.assertEqual(self.store.get_message_v4("msg-a")["sequence"], 1)
        self.assertIsNone(self.store.get_message_v4("msg-x"))
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_message_v4(_msg(mid="msg-c"))

    def test_immutable_deep_copies_and_replay_order(self):  # Req: F333
        for i in range(3):
            self.put(mid=f"msg-{i}")
        got = self.store.messages_v4_all()
        self.assertEqual([r["id"] for r in got],
                         ["msg-0", "msg-1", "msg-2"])  # sequence 升序
        got[0]["body"] = "tampered"  # 深拷贝：外部改动不入账
        got[0]["id"] = "hack"
        self.assertEqual(self.store.get_message_v4("msg-0")["body"], "b")
        fresh = self.reopen()
        again = fresh.messages_v4_all()
        self.assertEqual([r["id"] for r in again],  # 回放保留顺序
                         ["msg-0", "msg-1", "msg-2"])
        again[1]["sequence"] = 99
        self.assertEqual(fresh.get_message_v4("msg-1")["sequence"], 2)

    def test_abandoned_uow_sequence_not_reused(self):  # Req: F333
        with self.assertRaises(RuntimeError):
            with self.store.uow():
                lost = self.store.put_message_v4(_msg(mid="msg-lost"))
                raise RuntimeError("abort")
        rec = self.put(mid="msg-next")
        self.assertGreater(rec["sequence"], lost["sequence"])  # 弃单不复用
        self.assertEqual([m["id"] for m in self.store.messages_v4_all()],
                         ["msg-next"])  # 弃单消息不可见
        nxt = self.reopen()
        with nxt.uow():
            later = nxt.put_message_v4(_msg(mid="msg-later"))
        self.assertGreater(later["sequence"], rec["sequence"])  # 重启续增

    def test_id_idempotent_and_conflict(self):  # Req: F333
        first = self.put(mid="msg-dup", body="b1")
        again = self.put(mid="msg-dup", body="b1")  # 同载荷幂等返原
        self.assertEqual(again["sequence"], first["sequence"])
        self.assertEqual(len(self.paths("objects/v4-messages/")), 1)
        with self.assertRaises(StorageError):  # 同 id 异载荷冲突
            self.put(mid="msg-dup", body="b2")
        self.assertEqual(self.store.get_message_v4("msg-dup")["body"], "b1")

    def test_inbox_channels_filter_and_after_sequence(self):  # Req: F333
        self.put(mid="m-task", channel="task")
        self.put(mid="m-direct", channel="direct")
        self.put(mid="m-peer", channel="peer")
        self.put(mid="m-staff", channel="staff")
        self.put(mid="m-sys", channel="system")
        self.put(mid="m-other", channel="task", to="pr-2")
        self.put(mid="m-bcast", channel="system", to=None)
        inbox = self.store.messages_v4_for_principal("pr-1")
        self.assertEqual([m["id"] for m in inbox],
                         ["m-task", "m-direct", "m-sys"])  # peer/staff 不混入
        self.assertEqual([m["sequence"] for m in inbox], [1, 2, 5])
        self.assertEqual([m["id"] for m in self.store.messages_v4_for_principal(
            "pr-1", after_sequence=2)], ["m-sys"])  # after 过滤
        self.assertEqual(
            [m["id"] for m in self.store.messages_v4_for_principal("pr-2")],
            ["m-other"])
        self.assertEqual(self.store.messages_v4_for_principal("pr-x"), [])

    def test_overlay_read_your_writes_and_empty_state(self):  # Req: F333
        self.assertEqual(self.store.messages_v4_all(), [])  # 空状态
        self.assertEqual(self.store.get_inbox_cursor("pr-1"),
                         {"principal_id": "pr-1", "last_ack_sequence": 0,
                          "cursor_version": 0})
        with self.store.uow():
            rec = self.store.put_message_v4(_msg(mid="msg-ov"))
            self.assertEqual(self.store.get_message_v4("msg-ov"), rec)
            self.assertEqual([m["id"] for m in
                              self.store.messages_v4_for_principal("pr-1")],
                             ["msg-ov"])
            self.store.upsert_inbox_cursor("pr-1", rec["sequence"])
            self.assertEqual(
                self.store.get_inbox_cursor("pr-1")["last_ack_sequence"],
                rec["sequence"])
        self.assertEqual(self.store.get_message_v4("msg-ov")["sequence"], 1)

    def test_invalid_write_rejected_and_reopen_clean(self):  # Req: F333
        self.put(mid="ok")
        for bad in ({"channel": "bogus"}, {"kind": "bogus"},
                    {"created_at_ms": True}, {"created_at_ms": "1"},
                    {"sequence": 7}, {"sequence": True}, {"body": 5},
                    {"wake": 1}, {"task_id": 5}, {"id": "msg-bad", "extra": 1},
                    {"to_principal_id": 9}):
            with self.assertRaises(StorageError):
                self.put(**bad)
        fresh = self.reopen()  # 拒写零动土：重开不 corruption
        self.assertEqual([m["id"] for m in fresh.messages_v4_all()], ["ok"])

    def test_v4_sequence_hwm_independent_from_v3(self):  # Req: F333
        with self.store.uow():
            self.store.insert_message(ts_ms=1, task_id="t", kind="note",
                                      from_sid="s", to_sid="d", body="b")
            v4 = self.store.put_message_v4(_msg(mid="msg-v4"))
        self.assertEqual(v4["sequence"], 1)  # 独立键勿复用 v3 message 高水位
        self.assertEqual(len(self.store.messages_all()), 1)  # 旧存储不回归

    def test_object_paths_v4_families_not_v3(self):  # Req: F333
        self.put(mid="msg-p", channel="direct")
        self.ack()
        v4msg = self.paths("objects/v4-messages/")
        self.assertEqual(len(v4msg), 1)
        self.assertTrue(v4msg[0].endswith("/00000000000000000001.json"))
        curs = self.paths("objects/v4-mail-cursors/")
        self.assertEqual(len(curs), 1)
        self.assertEqual(self.paths("objects/messages/"), [])  # 禁复用 v3 族
        self.assertEqual(self.paths("objects/mail-cursors/"), [])


class TestInboxCursorRepository(_Base):
    def test_default_monotonic_and_restart_persist(self):  # Req: F333
        self.assertEqual(self.store.get_inbox_cursor("pr-1"),
                         {"principal_id": "pr-1", "last_ack_sequence": 0,
                          "cursor_version": 0})  # 缺省全 0
        c1 = self.ack(last=3)
        self.assertEqual(c1, {"principal_id": "pr-1", "last_ack_sequence": 3,
                              "cursor_version": 1})
        c2 = self.ack(last=5)
        c3 = self.ack(last=5)  # >= 旧值允许（同值不回退）
        self.assertEqual((c2["cursor_version"], c3["cursor_version"]), (2, 3))
        with self.assertRaises(StorageError):  # 回退拒
            self.ack(last=4)
        self.assertEqual(self.store.get_inbox_cursor("pr-1"),
                         {"principal_id": "pr-1", "last_ack_sequence": 5,
                          "cursor_version": 3})
        fresh = self.reopen()
        self.assertEqual(fresh.get_inbox_cursor("pr-1")["cursor_version"], 3)
        c4 = self.ack(last=6, store=fresh)  # 重启保持递增
        self.assertEqual(c4["cursor_version"], 4)

    def test_strict_types_and_no_model_type_leak(self):  # Req: F333
        for bad in (True, "5", None, 1.5):
            with self.assertRaises(StorageError):
                self.ack(last=bad)
        rec = self.ack(last=1)
        self.assertIsInstance(rec, dict)  # GitStore 恒返 dict——不漏模型类型
        self.assertNotIsInstance(rec, InboxCursor)
        for bad_pid in (None, "", 7):
            with self.assertRaises(StorageError):
                self.store.get_inbox_cursor(bad_pid)
        with self.assertRaises(StorageError):  # W2：upsert 同闸不静默强转
            self.ack(pid=None, last=3)

    def test_cursor_overlay_view_and_empty_default(self):  # Req: F333
        default = {"principal_id": "pr-1", "last_ack_sequence": 0,
                   "cursor_version": 0}
        with self.store.uow():
            self.assertEqual(self.store.get_inbox_cursor("pr-1"), default)
            self.assertEqual(self.store.upsert_inbox_cursor("pr-1", 2),
                             {**default, "last_ack_sequence": 2,
                              "cursor_version": 1})  # 读己之写＋返回形
        self.assertEqual(self.store.get_inbox_cursor("pr-2"),
                         {**default, "principal_id": "pr-2"})


class TestModelPackageSurface(_Base):
    def test_reexports_keep_old_names(self):  # Req: F333
        import agorad.model as pkg
        for name in ("Channel", "MessageKind", "Message", "InboxCursor",
                     "Principal", "Role", "SessionBinding", "TaskState",
                     "TaskResource", "TaskCreateSpec", "transition_task",
                     "can_update_field", "validate_after", "validate_bind",
                     "can_execute_approval", "can_reply_approval",
                     "escalation_target", "worker_principal_for_task"):
            self.assertTrue(hasattr(pkg, name), name)


if __name__ == "__main__":
    unittest.main()
