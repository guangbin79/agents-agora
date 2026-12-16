"""Req: F334 — MailboxService create/get/list 与四通道 ACL 测试。

先红后绿：统一规则（from 恒取 actor/param 伪造拒、id 与派生值在 mutate 内、
幂等经 OperationService、body/tag 长度与值闸、task/direct wake 对比 peer/
staff）、task 通道单任务路由（链边互发/root 任意任务/同 group 跨链仅
note/question、group owner 与 assignee 两种成员身份、无 assignee
state_conflict）、direct（仅 root/dispatcher、目标 role 闸、携 task_id 绑
owner、coord wake）、peer（worker 专属、repo 由在任 assignee task 推导、
无在任/空 project_dir state_conflict、tag 必填）、staff（root/dispatcher、
repo 显式必填）、system channel 与系统 kind 伪造拒；get/list 三级 scope
（root 全量/dispatcher 任务闭包＋direct 自身＋staff/worker 任务 assignee/
直接 own＋direct 自身＋同仓 peer、scope 外一律 None/不出列）、过滤与
sequence 分页 next_page_token；body/tag/role 错误零副作用。
"""
import unittest

from agorad.api import ApiError
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness

NOW = 1_700_000_000_000


def spec(goal="g", group=None, execution=None):
    return TaskCreateSpec(goal=goal, group=group, execution=execution or {})


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: self.now)
        self.mbox = MailboxService(self.store, self.ops,
                                   clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-root", "root"), ("pr-d1", "dispatcher"),
                              ("pr-d2", "dispatcher"), ("pr-w1", "worker"),
                              ("pr-w2", "worker")):
                self.store.put_principal(pid, role)

    def task(self, owner="pr-root", role="root", op="t-1", group=None,
             project_dir=None, assignee=None, parent=None):
        ex = {}
        if project_dir:
            ex["project_dir"] = project_dir
        if parent:
            ex["parent_task_id"] = parent.id
        t = self.tasks.create(owner, role, spec(group=group, execution=ex),
                              op)
        if assignee:
            t = self.tasks.assign_for_dispatch(t.id, assignee, t.version)
        return t

    def send(self, actor="pr-root", role="root", op="m-1", **params):
        params.setdefault("channel", "task")
        params.setdefault("kind", "note")
        params.setdefault("body", "b")
        return self.mbox.create(actor, role, params, op)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _seed_msg(self, mid, channel="task", kind="note", to="pr-root",
                  frm="pr-d1", task_id=None, repo=None, tag=None, body="b",
                  wake=False):
        d = {"id": mid, "sequence": 0, "channel": channel, "kind": kind,
             "task_id": task_id, "repo": repo, "from_principal_id": frm,
             "to_principal_id": to, "body": body, "tag": tag,
             "created_at_ms": NOW, "wake": wake}
        with self.store.uow():
            return self.store.put_message_v4(d)

    def _ids(self, actor, role, **kw):
        return [i["id"] for i in self.mbox.list(actor, role, **kw)["items"]]


class TestCreateTaskChannel(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-t",
                           group="g1", assignee="pr-w1")

    def test_chain_edge_routing_both_ways(self):  # Req: F334
        m = self.send("pr-w1", "worker", task_id=self.t.id, body="hi")
        self.assertEqual(
            (m["channel"], m["kind"], m["task_id"], m["repo"],
             m["from_principal_id"], m["to_principal_id"], m["wake"],
             m["tag"], m["created_at_ms"]),
            ("task", "note", self.t.id, None, "pr-w1", "pr-d1", True, None,
             NOW))
        self.assertTrue(m["id"].startswith("msg-"))
        self.assertEqual(len(m["id"]), 16)  # msg- + token_hex(6)
        self.assertEqual(m["sequence"], 1)
        m2 = self.send("pr-d1", "dispatcher", op="m-2", kind="question",
                       task_id=self.t.id)
        self.assertEqual((m2["to_principal_id"], m2["sequence"], m2["wake"]),
                         ("pr-w1", 2, True))
        m3 = self.send("pr-w1", "worker", op="m-3", kind="answer",
                       task_id=self.t.id)
        self.assertEqual(m3["to_principal_id"], "pr-d1")

    def test_owner_without_assignee_state_conflict(self):  # Req: F334
        t = self.task(owner="pr-d1", role="dispatcher", op="op-t2")
        self._code(lambda: self.send("pr-d1", "dispatcher", task_id=t.id),
                   "state_conflict")
        self.assertEqual(self.store.messages_v4_all(), [])  # 零副作用

    def test_root_any_task_routing(self):  # Req: F334
        t_assigned = self.task(owner="pr-d1", role="dispatcher", op="op-ra",
                               group="g2", assignee="pr-w1")
        m = self.send("pr-root", "root", op="m-r1", task_id=t_assigned.id)
        self.assertEqual(m["to_principal_id"], "pr-w1")  # assignee 优先
        t_bare = self.task(owner="pr-d1", role="dispatcher", op="op-rb")
        m2 = self.send("pr-root", "root", op="m-r2", kind="question",
                       task_id=t_bare.id)
        self.assertEqual(m2["to_principal_id"], "pr-d1")  # 否则 owner
        t_own = self.task(owner="pr-root", role="root", op="op-rc")
        self._code(lambda: self.send("pr-root", "root", op="m-r3",
                                     task_id=t_own.id), "state_conflict")

    def test_param_rejections(self):  # Req: F334
        self._code(lambda: self.send(task_id=self.t.id,
                                     to_principal_id="pr-x"),
                   "invalid_argument")  # to 系统推导不接受指定
        self._code(lambda: self.send(task_id=self.t.id, repo="/r"),
                   "invalid_argument")
        self._code(lambda: self.send(body="b"), "invalid_argument")  # 缺 task_id
        self._code(lambda: self.send(task_id=7), "invalid_argument")
        self._code(lambda: self.send(task_id="ag-ghost"),
                   "not_found")  # 目标 task 缺席

    def test_group_membership_both_kinds_of_member(self):  # Req: F334
        self.task(owner="pr-root", role="root", op="op-g2", group="g1",
                  assignee="pr-w2")  # w2＝g1 assignee 成员
        m = self.send("pr-w2", "worker", op="m-g1", task_id=self.t.id)
        self.assertEqual(m["to_principal_id"], "pr-d1")  # worker→target.owner
        self.task(owner="pr-d2", role="dispatcher", op="op-g3",
                  group="g1")  # d2＝g1 owner 成员
        m2 = self.send("pr-d2", "dispatcher", op="m-g2", kind="question",
                       task_id=self.t.id)
        self.assertEqual(m2["to_principal_id"], "pr-w1")  # 非 worker→assignee
        self.assertTrue(m2["wake"])

    def test_group_answer_unassigned_foreign_denied(self):  # Req: F334
        self.task(owner="pr-root", role="root", op="op-g2", group="g1",
                  assignee="pr-w2")
        self._code(lambda: self.send("pr-w2", "worker", op="m-a",
                                     kind="answer", task_id=self.t.id),
                   "unauthorized")  # 跨链仅 note/question
        t_no_assignee = self.task(owner="pr-d1", role="dispatcher",
                                  op="op-g4", group="g1")
        self.task(owner="pr-d2", role="dispatcher", op="op-g3", group="g1")
        self._code(lambda: self.send("pr-d2", "dispatcher", op="m-b",
                                     task_id=t_no_assignee.id),
                   "state_conflict")  # 非 worker→assignee 缺
        t_nogroup = self.task(owner="pr-d1", role="dispatcher", op="op-g5",
                              assignee="pr-w1")
        self._code(lambda: self.send("pr-w2", "worker", op="m-c",
                                     task_id=t_nogroup.id),
                   "unauthorized")  # target.group=None 直接拒
        t_foreign = self.task(owner="pr-d1", role="dispatcher", op="op-g6",
                              group="g2", assignee="pr-w1")
        self._code(lambda: self.send("pr-w2", "worker", op="m-d",
                                     task_id=t_foreign.id),
                   "unauthorized")  # 非 group 成员


class TestCreateDirect(_Base):
    def test_coord_wake_between_root_dispatcher(self):  # Req: F334
        m = self.send(channel="direct", kind="coord",
                      to_principal_id="pr-d1")
        self.assertEqual(
            (m["channel"], m["kind"], m["to_principal_id"], m["task_id"],
             m["repo"], m["wake"]), ("direct", "coord", "pr-d1", None, None,
                                     True))
        m2 = self.send("pr-d1", "dispatcher", op="m-2", channel="direct",
                       kind="note", to_principal_id="pr-root")
        self.assertEqual((m2["to_principal_id"], m2["wake"]),
                         ("pr-root", True))

    def test_target_role_and_worker_denied(self):  # Req: F334
        self._code(lambda: self.send(channel="direct",
                                     to_principal_id="pr-w1"),
                   "unauthorized")  # 目标 role 须 root/dispatcher
        self._code(lambda: self.send(channel="direct",
                                     to_principal_id="ag-ghost"),
                   "not_found")  # 目标 principal 缺席
        self._code(lambda: self.send("pr-w1", "worker", channel="direct",
                                     to_principal_id="pr-root"),
                   "unauthorized")  # worker 禁 direct
        self._code(lambda: self.send("pr-w1", "worker", channel="direct"),
                   "unauthorized")  # worker 闸先于 to 缺席

    def test_task_binding_must_equal_owner(self):  # Req: F334
        t = self.task(owner="pr-d1", role="dispatcher", op="op-d")
        m = self.send(op="m-t1", channel="direct", to_principal_id="pr-d1",
                      task_id=t.id)
        self.assertEqual(m["task_id"], t.id)
        self._code(lambda: self.send(op="m-t2", channel="direct",
                                     to_principal_id="pr-d2",
                                     task_id=t.id), "unauthorized")
        self._code(lambda: self.send(op="m-t3", channel="direct",
                                     to_principal_id="pr-d1",
                                     task_id="ag-ghost"), "not_found")

    def test_to_required_and_repo_rejected(self):  # Req: F334
        self._code(lambda: self.send(channel="direct", kind="note"),
                   "invalid_argument")  # to 必填
        self._code(lambda: self.send(channel="direct",
                                     to_principal_id="pr-d1", repo="/r"),
                   "invalid_argument")


class TestCreatePeer(_Base):
    def test_repo_derived_from_assigned_task(self):  # Req: F334/F365
        t = self.task(owner="pr-root", op="op-p1", group="g",
                      project_dir="/ra", assignee="pr-w1")
        m = self.send("pr-w1", "worker", channel="peer", tag="claim")
        self.assertEqual(
            (m["channel"], m["kind"], m["repo"], m["task_id"],
             m["to_principal_id"], m["wake"], m["tag"]),
            ("peer", "note", "/ra", t.id, None, False, "claim"))
        m2 = self.send("pr-w1", "worker", op="m-2", channel="peer",
                       tag="fact", body="f")
        self.assertEqual(m2["repo"], "/ra")

    def test_tag_required_and_params_rejected(self):  # Req: F334
        self.task(owner="pr-root", op="op-p1", project_dir="/ra",
                  assignee="pr-w1")
        self._code(lambda: self.send("pr-w1", "worker", channel="peer"),
                   "invalid_argument")  # tag 必填
        self._code(lambda: self.send("pr-w1", "worker", channel="peer",
                                     tag="claim", repo="/x"),
                   "invalid_argument")  # repo 由系统推导
        self._code(lambda: self.send("pr-w1", "worker", channel="peer",
                                     tag="claim", task_id="ag-1"),
                   "invalid_argument")
        self._code(lambda: self.send("pr-w1", "worker", channel="peer",
                                     tag="claim",
                                     to_principal_id="pr-w2"),
                   "invalid_argument")
        self._code(lambda: self.send("pr-w1", "worker", channel="peer",
                                     tag="claim", kind="question"),
                   "unauthorized")  # kind 白名单

    def test_worker_only(self):  # Req: F334
        self._code(lambda: self.send(channel="peer", tag="claim"),
                   "unauthorized")
        self._code(lambda: self.send("pr-d1", "dispatcher", channel="peer",
                                     tag="claim"), "unauthorized")

    def test_no_assignee_or_empty_project_dir_state_conflict(self):  # Req: F334
        self._code(lambda: self.send("pr-w2", "worker", channel="peer",
                                     tag="claim"),
                   "state_conflict")  # 无在任 task
        self.task(owner="pr-root", op="op-p2", assignee="pr-w2")  # 无 project_dir
        self._code(lambda: self.send("pr-w2", "worker", op="m-x",
                                     channel="peer", tag="claim"),
                   "state_conflict")  # project_dir 为空
        self.assertEqual(self.store.messages_v4_all(), [])  # 零副作用


class TestCreateStaff(_Base):
    def test_repo_explicit_and_optional_tag(self):  # Req: F334
        m = self.send(channel="staff", repo="/rb")
        self.assertEqual(
            (m["channel"], m["kind"], m["repo"], m["to_principal_id"],
             m["task_id"], m["wake"], m["tag"]),
            ("staff", "note", "/rb", None, None, False, None))
        m2 = self.send(op="m-2", channel="staff", repo="/rb", tag="fail")
        self.assertEqual(m2["tag"], "fail")

    def test_repo_required(self):  # Req: F334
        self._code(lambda: self.send(channel="staff"), "invalid_argument")
        self._code(lambda: self.send(channel="staff", repo=None),
                   "invalid_argument")
        self._code(lambda: self.send(channel="staff", repo=""),
                   "invalid_argument")
        self._code(lambda: self.send(channel="staff", repo=5),
                   "invalid_argument")

    def test_worker_denied_and_params_rejected(self):  # Req: F334
        self._code(lambda: self.send("pr-w1", "worker", channel="staff",
                                     repo="/r"), "unauthorized")
        self._code(lambda: self.send(channel="staff", repo="/r",
                                     task_id="ag-1"), "invalid_argument")
        self._code(lambda: self.send(channel="staff", repo="/r",
                                     to_principal_id="pr-d1"),
                   "invalid_argument")
        self._code(lambda: self.send(channel="staff", repo="/r",
                                     kind="question"), "unauthorized")


class TestCreateSystemAndUnifiedRules(_Base):
    def test_system_channel_and_kinds_unauthorized(self):  # Req: F334
        self._code(lambda: self.send(channel="system", body="x"),
                   "unauthorized")
        t = self.task(op="op-s")
        for kind in ("done", "verify_reject", "timer", "approval",
                     "credential", "escalate", "system", "process", "result",
                     "cancel"):
            with self.subTest(kind):
                self._code(lambda k=kind: self.send(task_id=t.id, kind=k),
                           "unauthorized")
        self._code(lambda: self.send(channel="direct",
                                     to_principal_id="pr-d1", kind="timer"),
                   "unauthorized")

    def test_kind_channel_matrix_and_unknown_values(self):  # Req: F334
        t = self.task(op="op-k")
        self._code(lambda: self.send(task_id=t.id, kind="coord"),
                   "unauthorized")  # task 不收 coord
        self._code(lambda: self.send(task_id=t.id, channel="bogus"),
                   "invalid_argument")
        self._code(lambda: self.send(task_id=t.id, kind="bogus"),
                   "invalid_argument")

    def test_from_spoof_and_unknown_params(self):  # Req: F334
        t = self.task(op="op-f")
        self._code(lambda: self.send(task_id=t.id,
                                     from_principal_id="pr-d2"),
                   "invalid_argument")
        self._code(lambda: self.send(task_id=t.id, extra=1),
                   "invalid_argument")
        self._code(lambda: self.mbox.create("pr-root", "root", "nope",
                                            "m-x"), "invalid_argument")
        self._code(lambda: self.mbox.create("pr-root", "bogus_role",
                                            {"channel": "task", "body": "b",
                                             "task_id": t.id}, "m-y"),
                   "invalid_argument")

    def test_body_rules(self):  # Req: F334
        self.task(op="op-b", project_dir="/ra", assignee="pr-w1")  # peer 前置
        for bad in (dict(channel="task", task_id="ag-nope", body=""),
                    dict(channel="task", task_id="ag-nope", body=7),
                    dict(channel="task", task_id="ag-nope",
                         body="x" * 2001),
                    dict(channel="peer", tag="claim", body="x" * 501),
                    dict(channel="staff", repo="/r", body="x" * 501)):
            with self.subTest(f"{bad['channel']}:{len(str(bad['body']))}"):
                self._code(lambda b=bad: self.send(**b), "invalid_argument")
        # 边界值放行（500）
        self.send("pr-w1", "worker", op="m-ok1", channel="peer", tag="claim",
                  body="x" * 500)
        self.send(op="m-ok2", channel="staff", repo="/r", body="x" * 500)
        # task 2000 越过 body 闸后由目标缺席 not_found 证明 body 已过闸
        self._code(lambda: self.send(op="m-long", task_id="ag-nope",
                                     body="x" * 2000), "not_found")

    def test_tag_rules(self):  # Req: F334
        t = self.task(owner="pr-d1", role="dispatcher", op="op-tg")
        for bad in ("bogus", "", 7, True):
            self._code(lambda b=bad: self.send(task_id=t.id, tag=b),
                       "invalid_argument")
        for good in ("claim", "fail", "fact"):
            self.send(op=f"m-tg-{good}", task_id=t.id, tag=good)

    def test_unencodable_and_mixed_unknown_keys(self):  # Req: F334
        t = self.task(owner="pr-d1", role="dispatcher", op="op-u")
        self._code(lambda: self.send(task_id=t.id, body="\ud800"),
                   "invalid_argument")  # 孤代理 body
        self._code(lambda: self.send(channel="staff", repo="\ud800"),
                   "invalid_argument")  # 孤代理 repo
        self._code(lambda: self.mbox.create("pr-root", "root",
                                            {1: "x", "zz": "y"}, "m-u"),
                   "invalid_argument")  # 混合型未知键不裸 TypeError
        self.assertEqual(self.store.messages_v4_all(), [])  # 零副作用

    def test_zero_side_effects_on_rejection(self):  # Req: F334
        t = self.task(op="op-z")
        bads = (
            lambda: self.send(op="op-z1", body=""),  # body 空
            lambda: self.send(op="op-z2", tag="bogus", task_id=t.id),
            lambda: self.send("pr-w1", "worker", op="op-z3",
                              channel="direct",
                              to_principal_id="pr-root"),  # role 错
            lambda: self.send(op="op-z4", channel="system"),  # 系统通道
        )
        for fn in bads:
            with self.assertRaises(ApiError):
                fn()
        self.assertEqual(self.store.messages_v4_all(), [])
        self.assertIsNone(self.store.get_operation("pr-root",
                                                   "mailbox_create",
                                                   "op-z2"))
        self.assertIsNone(self.store.get_operation("pr-w1",
                                                   "mailbox_create",
                                                   "op-z3"))

    def test_idempotent_replay_and_conflict(self):  # Req: F334
        t = self.task(owner="pr-d1", role="dispatcher", op="op-i0")
        m = self.send(op="m-i", task_id=t.id, body="b1")
        again = self.send(op="m-i", task_id=t.id, body="b1")
        self.assertEqual(again, m)  # 全载荷幂等（含 sequence/id）
        self.assertEqual(len(self.store.messages_v4_all()), 1)
        with self.assertRaises(ApiError) as cm:
            self.send(op="m-i", task_id=t.id, body="drift")
        self.assertEqual(cm.exception.code, "idempotency_conflict")

    def test_id_and_sequence_in_mutate(self):  # Req: F334
        t = self.task(owner="pr-d1", role="dispatcher", op="op-id")
        a = self.send(op="m-a", task_id=t.id)
        b = self.send(op="m-b", task_id=t.id)
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual((a["sequence"], b["sequence"]), (1, 2))


class TestGet(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-g0",
                           group="g1", project_dir="/ra", assignee="pr-w1")
        self.task(owner="pr-root", op="op-g1", group="g1",
                  assignee="pr-w2")  # w2 的 g1 成员资格
        self.m_task = self.send("pr-w1", "worker", op="m-1",
                                task_id=self.t.id)  # w1→d1
        self.m_direct = self.send(op="m-2", channel="direct", kind="coord",
                                  to_principal_id="pr-d1")  # root→d1
        self.m_peer = self.send("pr-w1", "worker", op="m-3", channel="peer",
                                tag="claim")  # repo /ra
        self.m_staff = self.send(op="m-4", channel="staff", repo="/rb")
        self.m_cross = self.send("pr-w2", "worker", op="m-5",
                                 task_id=self.t.id)  # w2 跨链 note→d1

    def test_root_full(self):  # Req: F334
        for m in (self.m_task, self.m_direct, self.m_peer, self.m_staff,
                  self.m_cross):
            self.assertEqual(self.mbox.get("pr-root", "root", m["id"]), m)
        self._seed_msg("msg-sys", channel="system", kind="system",
                       to="pr-w1", frm="pr-d1")
        self.assertIsNotNone(self.mbox.get("pr-root", "root", "msg-sys"))

    def test_dispatcher_scope(self):  # Req: F334
        self.assertEqual(self.mbox.get("pr-d1", "dispatcher",
                                       self.m_task["id"]), self.m_task)
        self.assertEqual(self.mbox.get("pr-d1", "dispatcher",
                                       self.m_direct["id"]), self.m_direct)
        self.assertEqual(self.mbox.get("pr-d1", "dispatcher",
                                       self.m_staff["id"]), self.m_staff)
        self.assertIsNone(self.mbox.get("pr-d1", "dispatcher",
                                        self.m_peer["id"]))  # peer 不入
        self.assertIsNone(self.mbox.get("pr-d2", "dispatcher",
                                        self.m_task["id"]))  # 非本任务闭包
        d2_direct = self.send(op="m-6", actor="pr-d2", role="dispatcher",
                              channel="direct",
                              to_principal_id="pr-d1")  # d2→d1
        self.assertIsNotNone(self.mbox.get("pr-d1", "dispatcher",
                                           d2_direct["id"]))
        self.assertIsNone(self.mbox.get("pr-w1", "worker",
                                        d2_direct["id"]))

    def test_worker_scope(self):  # Req: F334
        self.assertEqual(self.mbox.get("pr-w1", "worker", self.m_task["id"]),
                         self.m_task)
        self.assertEqual(self.mbox.get("pr-w1", "worker", self.m_peer["id"]),
                         self.m_peer)
        self._code(lambda: self.send("pr-root", "root", op="m-8",
                                     channel="direct",
                                     to_principal_id="pr-w1"),
                   "unauthorized")  # direct 目标须 root/dispatcher
        root_from = self.send("pr-d1", "dispatcher", op="m-9",
                              channel="direct",
                              to_principal_id="pr-root")  # d1→root
        self.assertIsNone(self.mbox.get("pr-w1", "worker",
                                        root_from["id"]))
        self.assertIsNone(self.mbox.get("pr-w1", "worker",
                                        self.m_staff["id"]))  # staff 不入
        self.assertEqual(self.mbox.get("pr-w1", "worker",
                                       self.m_cross["id"]), self.m_cross)
        # 跨链消息落在 w1 在任任务上→assignee 可见；发件人 w2 非链边 scope 外
        self.assertIsNone(self.mbox.get("pr-w2", "worker",
                                        self.m_cross["id"]))
        self.assertIsNone(self.mbox.get("pr-w2", "worker",
                                        self.m_peer["id"]))  # 异仓 peer
        self._seed_msg("msg-sys2", channel="system", to="pr-w1")
        # Req: F357——system scope 显式 recipient 可见（旧 pin root-only 已废）
        self.assertIsNotNone(self.mbox.get("pr-w1", "worker", "msg-sys2"))
        self.assertIsNone(self.mbox.get("pr-w2", "worker", "msg-sys2"))

    def test_worker_own_task_and_direct_none(self):  # Req: F334
        parent = self.task(op="op-p")
        child = self.tasks.create("pr-w1", "worker",
                                  spec(execution={"parent_task_id":
                                                  parent.id}), "op-c")
        self.tasks.assign_for_dispatch(child.id, "pr-w2", child.version)
        m1 = self.send("pr-w1", "worker", op="m-c1", task_id=child.id)
        m2 = self.send("pr-w2", "worker", op="m-c2", task_id=child.id)
        self.assertEqual(self.mbox.get("pr-w1", "worker", m1["id"]), m1)
        self.assertEqual(self.mbox.get("pr-w1", "worker", m2["id"]), m2)
        self.assertEqual(self.mbox.get("pr-w2", "worker", m1["id"]), m1)
        self.assertIsNone(self.mbox.get("pr-w2", "worker",
                                        self.m_task["id"]))  # 非本任务

    def test_unknown_and_bad_role(self):  # Req: F334
        self.assertIsNone(self.mbox.get("pr-root", "root", "msg-none"))
        self._code(lambda: self.mbox.get("pr-root", "bogus", "msg-none"),
                   "invalid_argument")


class TestList(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.task(owner="pr-d1", role="dispatcher", op="op-l0",
                           project_dir="/ra", assignee="pr-w1")
        self.task(owner="pr-root", op="op-l1", project_dir="/rb",
                  assignee="pr-w2")
        self.m = {}
        for i in range(3):  # w1↔d1 在 t 上 3 条 task 消息（seq 1..3）
            actor, role = (("pr-w1", "worker"), ("pr-d1", "dispatcher"))[i % 2]
            self.m[f"m-t{i}"] = self.send(actor, role, op=f"m-t{i}",
                                          task_id=self.t.id)
        self.m["m-pa"] = self.send("pr-w1", "worker", op="m-pa",
                                   channel="peer", tag="claim")  # seq4 /ra
        self.m["m-pb"] = self.send("pr-w2", "worker", op="m-pb",
                                   channel="peer", tag="fact")  # seq5 /rb
        self.m["m-s"] = self.send(op="m-s", channel="staff", repo="/rc",
                                  tag="fail")  # seq6
        self.m["m-d"] = self.send(op="m-d", channel="direct", kind="coord",
                                  to_principal_id="pr-d1")  # seq7 root→d1

    def _mid(self, op):
        return self.m[op]["id"]

    def test_scope_matrix(self):  # Req: F334
        self.assertEqual(len(self._ids("pr-root", "root")), 7)
        self.assertEqual(
            set(self._ids("pr-d1", "dispatcher")),
            {self._mid(k) for k in ("m-t0", "m-t1", "m-t2", "m-s", "m-d")})
        # ↑ 任务闭包＋staff＋direct
        self.assertEqual(set(self._ids("pr-w1", "worker")),
                         {self._mid(k) for k in ("m-t0", "m-t1", "m-t2",
                                                 "m-pa")})
        self.assertEqual(self._ids("pr-w2", "worker"),
                         [self._mid("m-pb")])  # 异仓不入

    def test_filters(self):  # Req: F334
        root = "pr-root"
        self.assertEqual(set(self._ids(root, "root", channel="task")),
                         {self._mid(k) for k in ("m-t0", "m-t1", "m-t2")})
        self.assertEqual(set(self._ids(root, "root", channel="task",
                                       task_id=self.t.id)),
                         {self._mid(k) for k in ("m-t0", "m-t1", "m-t2")})
        self.assertEqual(self._ids(root, "root", task_id="ag-none"), [])
        self.assertEqual(self._ids(root, "root", repo="/ra"),
                         [self._mid("m-pa")])
        self.assertEqual(self._ids(root, "root", repo="/rc"),
                         [self._mid("m-s")])
        self.assertEqual(set(self._ids(root, "root", kind="note")),
                         {self._mid(k) for k in ("m-t0", "m-t1", "m-t2",
                                                 "m-pa", "m-pb", "m-s")})
        self.assertEqual(self._ids(root, "root", kind="coord"),
                         [self._mid("m-d")])
        self.assertEqual(self._ids(root, "root", tag="claim"),
                         [self._mid("m-pa")])
        self.assertEqual(self._ids(root, "root", tag="fail"),
                         [self._mid("m-s")])
        self.assertEqual(set(self._ids(root, "root",
                                       from_principal_id="pr-w1")),
                         {self._mid(k) for k in ("m-t0", "m-t2", "m-pa")})
        self.assertEqual(set(self._ids(root, "root",
                                       to_principal_id="pr-d1")),
                         {self._mid(k) for k in
                          ("m-t0", "m-t2", "m-d")})  # to=d1 三条
        self.assertEqual(set(self._ids(root, "root", channel="task",
                                       from_principal_id="pr-w1")),
                         {self._mid("m-t0"), self._mid("m-t2")})  # 组合过滤

    def test_filter_validation(self):  # Req: F334
        self._code(lambda: self.mbox.list("pr-root", "root",
                                          channel="bogus"),
                   "invalid_argument")
        self._code(lambda: self.mbox.list("pr-root", "root", kind="bogus"),
                   "invalid_argument")
        self._code(lambda: self.mbox.list("pr-root", "root", task_id=5),
                   "invalid_argument")
        self._code(lambda: self.mbox.list("pr-root", "root", repo=2.5),
                   "invalid_argument")
        self._code(lambda: self.mbox.list("pr-root", "root", tag=1),
                   "invalid_argument")
        self._code(lambda: self.mbox.list("pr-root", "root",
                                          from_principal_id=3),
                   "invalid_argument")

    def test_pagination(self):  # Req: F334
        root = "pr-root"
        page1 = self.mbox.list(root, "root", limit=2)
        self.assertEqual([i["sequence"] for i in page1["items"]], [1, 2])
        self.assertEqual(page1["next_page_token"], 2)
        page2 = self.mbox.list(root, "root", limit=2, page_token=2)
        self.assertEqual([i["sequence"] for i in page2["items"]], [3, 4])
        self.assertEqual(page2["next_page_token"], 4)
        page3 = self.mbox.list(root, "root", limit=2, page_token=4)
        self.assertEqual([i["sequence"] for i in page3["items"]], [5, 6])
        self.assertEqual(page3["next_page_token"], 6)
        page4 = self.mbox.list(root, "root", limit=2, page_token=6)
        self.assertEqual([i["sequence"] for i in page4["items"]], [7])
        self.assertIsNone(page4["next_page_token"])  # 末页
        page0 = self.mbox.list(root, "root", limit=50, page_token=0)
        self.assertEqual(len(page0["items"]), 7)
        self.assertIsNone(page0["next_page_token"])

    def test_limit_and_token_validation(self):  # Req: F334
        for bad in (0, 51, True, "2", 2.5, None):
            self._code(lambda b=bad: self.mbox.list("pr-root", "root",
                                                    limit=b),
                       "invalid_argument")
        for bad in (-1, True, "1", 1.5):
            self._code(lambda b=bad: self.mbox.list("pr-root", "root",
                                                    page_token=b),
                       "invalid_argument")

    def test_latest_tail_and_default_unchanged(self):  # Req: F402
        """latest=True 取匹配行尾窗（升序、next_page_token 恒 null）；
        缺省分页零变化（F334 首页语义）。"""
        root = "pr-root"
        base = self.mbox.list(root, "root", limit=50)
        self.assertEqual([i["sequence"] for i in base["items"]],
                         [1, 2, 3, 4, 5, 6, 7])
        latest = self.mbox.list(root, "root", limit=3, latest=True)
        self.assertEqual([i["sequence"] for i in latest["items"]],
                         [5, 6, 7])  # 尾窗升序
        self.assertIsNone(latest["next_page_token"])
        self.assertEqual(self.mbox.list(root, "root", limit=50), base)

    def test_latest_escalate_over_fifty(self):  # Req: F402
        """system/escalate 超 50 条后 latest 尾窗恰含最新升级（TUI 高亮
        语义）；缺省仍取最旧首页。escalate 落 system 通道（用户不可写）
        经 store 直接种子。"""
        root = "pr-root"
        with self.store.uow():
            for i in range(55):
                self.store.put_message_v4({
                    "id": f"esc-{i:02d}", "sequence": 0,
                    "channel": "system", "kind": "escalate",
                    "task_id": f"ag-{i}", "repo": None,
                    "from_principal_id": "pr-system",
                    "to_principal_id": "pr-root",
                    "body": f"escalate：任务 ag-{i} 需 owner 处置",
                    "tag": None, "created_at_ms": NOW + i, "wake": True})
        win = self.mbox.list(root, "root", channel="system",
                             kind="escalate", limit=50, latest=True)
        seqs = [i["sequence"] for i in win["items"]]
        self.assertEqual(len(seqs), 50)
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + 50)))
        self.assertEqual(win["items"][-1]["task_id"], "ag-54")  # 最新在窗内
        self.assertIsNone(win["next_page_token"])
        head = self.mbox.list(root, "root", channel="system",
                              kind="escalate", limit=50)
        self.assertEqual(head["items"][0]["id"], "esc-00")  # 缺省＝最旧首页
        self.assertIsNotNone(head["next_page_token"])

    def test_latest_validation(self):  # Req: F402
        """latest 须 bool；latest=true 与 page_token 同发即拒。"""
        for bad in ("yes", 1, 0, None, 1.5):
            self._code(lambda b=bad: self.mbox.list("pr-root", "root",
                                                    latest=b),
                       "invalid_argument")
        self._code(lambda: self.mbox.list("pr-root", "root", latest=True,
                                          page_token=1),
                   "invalid_argument")

    def test_peer_scope_empty_not_affecting_other_channels(self):  # Req: F334
        with self.store.uow():
            self.store.put_principal("pr-w3", "worker")
        self.assertEqual(self._ids("pr-w3", "worker"), [])  # 无在任 peer 空集
        t_free = self.task(owner="pr-d1", role="dispatcher", op="op-l2",
                           project_dir="/rd", assignee="pr-w3")
        m = self.send("pr-w3", "worker", op="m-w3", task_id=t_free.id)
        self.assertEqual(self._ids("pr-w3", "worker", channel="peer"),
                         [])  # peer scope 空集
        self.assertEqual(self._ids("pr-w3", "worker"), [m["id"]])  # task 不受影响


if __name__ == "__main__":
    unittest.main()
