"""Req: F363 — P2C-3 Approval 模型/v4_approval 族/ApprovalService 测试（TDD 先红后绿）。

模型：十值词汇表/frozen/标量严格/迁移矩阵逐边（终态落时点、无 pending 直达）。
store：objects/v4-approvals 独立全版本族（不撞 v3）——派号/latest/overlay/
reopen/深拷贝/毒写入拒且不 corruption/JSON 往返/CAS 跳号。service：request
参数·权限·task 闸零 operation/deadline 重放稳定/消息恰一不含 spec；reply
两 UoW＋resolving 三恢复分支/崩溃同 op 重试恰一消息/terminal 同 decision
零 op 异 decision 冲突/worker 裁决永拒；cancel requester 换号仍可/幂等零
op/version_conflict 零账；get/list requester 独立分支/foreign null·空/
(created,id) keyset 分页；check normalize/精确比较/diff 无值泄漏/executed
后 allowed=false；execute requester·worker 永拒/不符零写 false/同 op 重放
无重复消息；task/APPROVAL 不进 ResponseWorkflow（skipped）。
"""
import dataclasses
import json
import unittest

import agorad.application.approval as aa
from agorad.api import ApiError
from agorad.application.approval import (
    ApprovalService,
    approval_to_data,
    data_to_approval,
)
from agorad.application.identity import IdentityService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore, StorageError
from agorad.model import WorkflowName
from agorad.model.approval import Approval, ApprovalState, transition_approval
from agorad.model.task import TaskCreateSpec
from agorad.workflows.registry import WorkflowRegistry
from agorad.workflows.response import ResponseWorkflow
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, DISP2 = "pr-root", "pr-d1", "pr-d2"
WORK, WORK2 = "pr-w1", "pr-w2"
FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")
EDGES = {  # Req: F363 迁移矩阵（其余七终态无出边）
    "pending": {"resolving", "cancelled", "expired", "orphaned",
                "rejected_sibling", "expired_sibling"},
    "resolving": {"pending", "approved", "rejected", "expired", "orphaned"},
    "approved": {"executed"},
}
STATES = ("pending", "resolving", "approved", "rejected", "rejected_sibling",
          "expired", "expired_sibling", "orphaned", "cancelled", "executed")
TERMINAL = tuple(s for s in STATES if s not in ("pending", "resolving"))
SPEC = {"tool": "bash", "input": {"command": "rm -rf build/"}}
AID, AID2 = "ap-" + "a" * 16, "ap-" + "c" * 16


def _ap(**kw):
    fields = dict(id="ap-" + "b" * 16, task_id="ag-1",
                  requester_principal_id="pr-1", question="ok?",
                  state=ApprovalState.PENDING, deadline_at_ms=100, spec=None,
                  attempted_decision=None, resolved_at_ms=None, metadata={},
                  version=3, create_operation_id="op-1", created_at_ms=1,
                  updated_at_ms=2)
    fields.update(kw)
    return Approval(**fields)


def _ap_dict(aid=AID, state="pending", **kw):
    d = {"id": aid, "task_id": "ag-9", "requester_principal_id": "pr-z",
         "question": "q", "state": state, "deadline_at_ms": 5, "spec": None,
         "attempted_decision": None, "resolved_at_ms": None, "metadata": {},
         "version": 0, "create_operation_id": "op-z", "created_at_ms": 1,
         "updated_at_ms": 2}
    d.update(kw)
    return d


def _v4_paths(state_path):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths if p.startswith("objects/v4-approvals/"))


def nest_obj():
    n = {}
    for _ in range(900):
        n = {"a": [n]}
    return n


class FakeSessions:
    """inject/alive 鸭子面：inject 记账（Task3 恒零注入）。"""

    def __init__(self):
        self.injected = []

    def inject(self, sid, text):
        self.injected.append((sid, text))
        return True

    def alive(self, sid):
        return True


class TestApprovalModel(unittest.TestCase):
    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def test_vocabulary_frozen_fields(self):  # Req: F363
        self.assertTrue(Approval.__dataclass_params__.frozen)
        self.assertEqual({s.name: s.value for s in ApprovalState}, {
            "PENDING": "pending", "RESOLVING": "resolving",
            "APPROVED": "approved", "REJECTED": "rejected",
            "REJECTED_SIBLING": "rejected_sibling", "EXPIRED": "expired",
            "EXPIRED_SIBLING": "expired_sibling", "ORPHANED": "orphaned",
            "CANCELLED": "cancelled", "EXECUTED": "executed"})
        self.assertEqual([f.name for f in dataclasses.fields(Approval)],
                         ["id", "task_id", "requester_principal_id",
                          "question", "state", "deadline_at_ms", "spec",
                          "attempted_decision", "resolved_at_ms", "metadata",
                          "version", "create_operation_id", "created_at_ms",
                          "updated_at_ms"])
        with self.assertRaises(AttributeError):
            _ap().question = "x"  # frozen 不可变

    def test_scalar_invariants_and_resolved_iff_terminal(self):  # Req: F363
        bads = [("id", "x-1"), ("id", "ap:1"), ("id", "ap-GHI"),
                ("task_id", ""), ("task_id", 5), ("requester_principal_id", ""),
                ("question", ""), ("question", "q" * 257), ("question", "a\nb"),
                ("question", 5), ("state", "pending"), ("state", 5),
                ("deadline_at_ms", True), ("deadline_at_ms", 1.5),
                ("version", True), ("version", -1), ("version", 1.0),
                ("create_operation_id", ""), ("spec", {"tool": "t"}),
                ("spec", {"tool": "t", "input": 5}),
                ("spec", {"tool": "", "input": {}}),
                ("spec", {"tool": "t", "input": {}, "x": 1}), ("spec", "s"),
                ("attempted_decision", "approve"), ("attempted_decision", 5),
                ("resolved_at_ms", True), ("resolved_at_ms", 1.5),
                ("metadata", []), ("metadata", None), ("created_at_ms", True),
                ("created_at_ms", 1.5), ("updated_at_ms", "x")]
        for field, bad in bads:
            with self.subTest(field=field, bad=bad):
                self._code(lambda f=field, b=bad: _ap(**{f: b}),
                           "invalid_argument")
        # resolved_at_ms 仅终态落时点（终态必有、非终态必无）
        for st, res in ((ApprovalState.PENDING, NOW),
                        (ApprovalState.RESOLVING, NOW),
                        (ApprovalState.APPROVED, None),
                        (ApprovalState.CANCELLED, None)):
            with self.subTest(st=st, res=res):
                self._code(lambda s=st, r=res: _ap(state=s, resolved_at_ms=r),
                           "invalid_argument")
        self.assertEqual(_ap(version=0).version, 0)  # 0＝待 store 分配
        self.assertEqual(_ap(spec=SPEC).spec, SPEC)  # 严格形放行
        self.assertEqual(_ap(attempted_decision="approved").attempted_decision,
                         "approved")

    def test_transition_matrix_and_stamps(self):  # Req: F363
        out = transition_approval(_ap(), ApprovalState.RESOLVING, 999,
                                  attempted_decision="approved")
        self.assertEqual((out.state.value, out.version, out.updated_at_ms,
                          out.attempted_decision),
                         ("resolving", 4, 999, "approved"))
        for src, dsts in EDGES.items():
            for dst in dsts - {"resolving"}:
                out = transition_approval(
                    _ap(state=ApprovalState(src),
                        attempted_decision="approved" if src == "resolving"
                        else None,
                        resolved_at_ms=NOW if src in TERMINAL else None),
                    ApprovalState(dst), 999)
                self.assertEqual((out.state.value, out.version), (dst, 4))
        out = transition_approval(
            _ap(state=ApprovalState.RESOLVING, attempted_decision="approved"),
            ApprovalState.APPROVED, 999)  # attempted 保持
        self.assertEqual((out.resolved_at_ms, out.attempted_decision),
                         (999, "approved"))
        for dst in TERMINAL:  # 终态迁移一律落 resolved_at_ms
            for src, dsts in EDGES.items():
                if dst in dsts:
                    out = transition_approval(
                        _ap(state=ApprovalState(src),
                            attempted_decision="approved",
                            resolved_at_ms=NOW if src in TERMINAL else None),
                        ApprovalState(dst), 555)
                    self.assertEqual(out.resolved_at_ms, 555)
        for src in STATES:  # 合法边之外全拒（终态无出边）
            for dst in set(STATES) - EDGES.get(src, set()):
                with self.subTest(src=src, dst=dst):
                    self._code(lambda s=src, d=dst: transition_approval(
                        _ap(state=ApprovalState(s),
                            resolved_at_ms=NOW if s in TERMINAL else None),
                        ApprovalState(d), 999), "state_conflict")
        self._code(lambda: transition_approval(_ap(), ApprovalState.APPROVED,
                                               999), "state_conflict")
        self._code(lambda: transition_approval(_ap(), ApprovalState.EXECUTED,
                                               999), "state_conflict")
        for to, now, att in ((ApprovalState.RESOLVING, True, None),
                             (ApprovalState.RESOLVING, 1.0, None),
                             ("resolving", 999, None),
                             (ApprovalState.RESOLVING, "x", None),
                             (ApprovalState.RESOLVING, 999, "approve"),
                             (ApprovalState.RESOLVING, 999, 5)):
            self._code(lambda t=to, n=now, a=att: transition_approval(
                _ap(), t, n, attempted_decision=a), "invalid_argument")


class TestApprovalStore(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state)

    def _put(self, **kw):
        with self.store.uow():
            return self.store.put_approval_v4(_ap_dict(**kw))

    def test_object_path_latest_and_no_v3_collision(self):  # Req: F363
        self._put()
        self._put(state="cancelled", resolved_at_ms=NOW)
        self._put(aid=AID2, state="resolving", attempted_decision="approved")
        paths = _v4_paths(self.home.state)
        self.assertEqual(len(paths), 3)  # 全版本驻留：每版本一对象
        for p in paths:
            self.assertRegex(
                p, r"^objects/v4-approvals/[0-9a-f]{2}/[0-9a-f]{2}/"
                   r"ap-(a{16}|c{16})/[0-9]{20}\.json$")
        all_paths = harness.GitJournalObserver(self.home.state).paths()
        self.assertFalse([p for p in all_paths
                          if p.startswith("objects/approvals/")])  # 不撞 v3
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["data"]["id"],
                          blob["data"]["version"]),
                         ("v4_approval", AID, AID, 1))
        rows = self.store.approvals_v4_all()
        self.assertEqual([r["id"] for r in rows], [AID, AID2])  # id 排序
        self.assertEqual([r["state"] for r in rows],
                         ["cancelled", "resolving"])  # 每 id 只最新
        fresh = self.reopen()
        self.assertEqual(fresh.get_approval_v4(AID)["state"], "cancelled")
        self.assertEqual([r["state"] for r in fresh.approvals_v4_all()],
                         ["cancelled", "resolving"])

    def test_overlay_read_your_writes(self):  # Req: F363
        fresh = self.reopen()  # 空状态
        self.assertEqual((fresh.approvals_v4_all(),
                          fresh.get_approval_v4(AID)), ([], None))
        with self.store.uow():
            self.store.put_approval_v4(_ap_dict())
            self.assertIsNotNone(self.store.get_approval_v4(AID))  # 自见
            self.assertEqual([r["id"] for r in self.store.approvals_v4_all()],
                             [AID])
            self.assertIsNone(self.reopen().get_approval_v4(AID))  # 外部不见
        self.assertIsNotNone(self.store.get_approval_v4(AID))

    def test_cas_abort_skips_version(self):  # Req: F363
        inj = harness.FaultInjector()
        for fp in FAILPOINTS:
            inj.register(fp)
        store = GitStore(self.home.state, injector=inj)
        inj.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected), store.uow():
            store.put_approval_v4(_ap_dict())
        fresh = self.reopen()  # 弃单不可见不入树
        self.assertIsNone(fresh.get_approval_v4(AID))
        self.assertEqual(_v4_paths(self.home.state), [])
        inj.disarm("update-ref")
        with store.uow():
            out = store.put_approval_v4(_ap_dict())
        self.assertEqual(out["version"], 2)  # 同实例高水位只升不降＝跳号
        self.assertEqual(self.reopen().get_approval_v4(AID)["version"], 2)

    def test_deep_copy_and_json_roundtrip(self):  # Req: F363
        self._put(spec=SPEC, metadata={"k": "v"})
        cur = self.store.get_approval_v4(AID)
        cur["spec"]["input"]["command"] = "hacked"
        cur["metadata"]["k"] = "hacked"
        row = self.store.get_approval_v4(AID)
        self.assertEqual(row["spec"], SPEC)
        self.assertEqual(row["metadata"], {"k": "v"})
        rows = self.store.approvals_v4_all()
        rows[0]["question"] = "hacked"
        self.assertEqual(self.store.approvals_v4_all()[0]["question"], "q")
        self._put(aid=AID2,
                  spec={"tool": "bash", "input": {"命令": "ls ünïcode"}})
        fresh = self.reopen().get_approval_v4(AID2)
        self.assertEqual(fresh["spec"],
                         {"tool": "bash", "input": {"命令": "ls ünïcode"}})

    def test_rejects_poison_writes_without_corruption(self):  # Req: F363
        bads = [("unknown_key", _ap_dict(extra=1)),
                ("bad_state", _ap_dict(state="zapped")),
                ("bad_attempted", _ap_dict(attempted_decision="approve")),
                ("attempted_int", _ap_dict(attempted_decision=5)),
                ("spec_shape", _ap_dict(spec={"tool": "t"})),
                ("spec_input", _ap_dict(spec={"tool": "t", "input": []})),
                ("spec_tool_empty", _ap_dict(spec={"tool": "", "input": {}})),
                ("spec_extra", _ap_dict(spec={"tool": "t", "input": {},
                                              "z": 1})),
                ("metadata_none", _ap_dict(metadata=None)),
                ("deadline_bool", _ap_dict(deadline_at_ms=True)),
                ("deadline_float", _ap_dict(deadline_at_ms=1.0)),
                ("resolved_bool", _ap_dict(resolved_at_ms=True)),
                ("created_bool", _ap_dict(created_at_ms=True)),
                ("updated_str", _ap_dict(updated_at_ms="x")),
                ("question_empty", _ap_dict(question="")),
                ("question_long", _ap_dict(question="q" * 257)),
                ("question_newline", _ap_dict(question="a\nb")),
                ("id_colon", _ap_dict(aid="ap:1")),
                ("id_empty", _ap_dict(aid="")),
                ("id_traversal", _ap_dict(aid="../etc")),
                ("task_empty", _ap_dict(task_id="")),
                ("requester_empty", _ap_dict(requester_principal_id="")),
                ("op_empty", _ap_dict(create_operation_id="")),
                ("version_nonzero", _ap_dict(version=1)),
                ("version_bool", _ap_dict(version=True)),
                ("not_dict", ["ap-x"]), ("not_dict_none", None)]
        for key in _ap_dict():  # 缺字段：逐键缺席全拒
            bads.append((f"missing_{key}",
                         {k: v for k, v in _ap_dict().items() if k != key}))
        for name, bad in bads:
            with self.subTest(name=name):
                with self.assertRaises(StorageError), self.store.uow():
                    self.store.put_approval_v4(bad)
                fresh = self.reopen()  # 拒写不落账、重放不 corruption
                self.assertIsNone(fresh.get_approval_v4(AID))
                self.assertEqual(fresh.approvals_v4_all(), [])
                self.assertEqual(_v4_paths(self.home.state), [])

    def test_model_roundtrip_through_store(self):  # Req: F363 — 全字段往返
        a = transition_approval(_ap(), ApprovalState.RESOLVING, 500,
                                attempted_decision="rejected")
        a = transition_approval(a, ApprovalState.REJECTED, 600,
                                attempted_decision="rejected")
        d = approval_to_data(a)
        self.assertEqual(d["version"], 0)  # 提交恒 0＝待分配
        with self.store.uow():
            out = self.store.put_approval_v4(d)
        self.assertEqual(out["version"], 1)
        fresh = self.reopen().get_approval_v4(a.id)
        self.assertEqual(data_to_approval(fresh),
                         dataclasses.replace(a, version=1))
        self.assertEqual((fresh["state"], fresh["attempted_decision"],
                          fresh["resolved_at_ms"], fresh["deadline_at_ms"]),
                         ("rejected", "rejected", 600, 100))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = harness.FaultInjector()
        for fp in FAILPOINTS:
            self.injector.register(fp)
        self.store = GitStore(self.home.state, injector=self.injector)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: self.now)
        self.appr = ApprovalService(self.store, self.ops, tasks=self.tasks,
                                    clock=lambda: self.now)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (DISP2, "dispatcher"), (WORK, "worker"),
                              (WORK2, "worker")):
                self.store.put_principal(pid, role)
        self._n = 0
        self.tid = self.task(ROOT, "root")

    def reopen(self) -> GitStore:
        return GitStore(self.home.state, injector=self.injector)

    def task(self, actor, role, assignee=None):
        self._n += 1
        t = self.tasks.create(actor, role,
                              TaskCreateSpec(goal="g", execution={}),
                              f"op-t{self._n}")
        if assignee:
            t = self.tasks.assign_for_dispatch(t.id, assignee, t.version)
        return t.id

    def reassign(self, tid, assignee):
        t = self.store.get_task_v4(tid)
        with self.store.uow():
            self.store.put_task_v4({**t, "assignee_principal_id": assignee,
                                    "version": 0})

    def make(self, actor=ROOT, role="root", op=None, task=None,
             question="q?", reason=None, timeout_ms=60000, spec=None):
        self._n += 1
        return self.appr.request(actor, role, task or self.tid, question,
                                 reason=reason, timeout_ms=timeout_ms,
                                 spec=spec,
                                 operation_id=op or f"op-a{self._n}")

    def put_task(self, tid, state="merged", owner=ROOT):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": owner, "version": 0, "created_at_ms": NOW,
             "updated_at_ms": NOW, "after": []}
        with self.store.uow():
            self.store.put_task_v4(d)
        return tid

    def put_ap(self, aid=AID, state="pending", task=None, **kw):
        d = {"id": aid, "task_id": task or self.tid,
             "requester_principal_id": WORK, "question": "q?", "state": state,
             "deadline_at_ms": NOW + 1, "spec": None,
             "attempted_decision": None, "resolved_at_ms": None,
             "metadata": {}, "version": 0, "create_operation_id": "op-z",
             "created_at_ms": 1, "updated_at_ms": 2}
        d.update(kw)
        with self.store.uow():
            return self.store.put_approval_v4(d)

    def msgs(self):
        return [m for m in self.store.messages_v4_all()
                if m["kind"] == "approval"]

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")


class TestApprovalRequest(_Base):
    def test_param_and_task_gates_zero_operation(self):  # Req: F363
        bads = [dict(question=""), dict(question="q" * 257),
                dict(question="a\nb"), dict(question=5),
                dict(reason="r" * 2001), dict(reason=5), dict(timeout_ms=0),
                dict(timeout_ms=True), dict(timeout_ms=1.5),
                dict(timeout_ms=86_400_001), dict(spec={"tool": "t"}),
                dict(spec="s"), dict(spec={"tool": "", "input": {}}),
                dict(spec={"tool": "t", "input": 5}),
                dict(spec={"tool": "t", "input": {"k": "a\nb"}})]
        for kw in bads:
            with self.subTest(kw=kw):
                self._code(lambda k=kw: self.make(op="bad", **k),
                           "invalid_argument")
        nest = {}
        for _ in range(900):  # 深嵌套 ~2000 字符内——深度闸拒（防
            nest = {"a": [nest]}  # RecursionError 裸逃）
        self._code(lambda: self.make(op="deep", spec={"tool": "t",
                                                      "input": {"c": nest}}),
                   "invalid_argument")
        self._code(lambda: self.make(op="nf", task="tk-none"), "not_found")
        self.put_task("tk-m", state="merged")
        self._code(lambda: self.make(op="g1", task="tk-m"), "state_conflict")
        self.put_task("tk-c", state="cancelled")
        self._code(lambda: self.make(op="g2", task="tk-c"), "state_conflict")
        self.put_task("tk-no", state="todo", owner="")
        self._code(lambda: self.make(op="g3", task="tk-no"),
                   "state_conflict")  # owner 空
        for op in ("bad", "nf", "g1", "g2", "g3"):
            self._no_op(ROOT, "approval_create", op)
        self.assertEqual(self.msgs(), [])

    def test_permissions(self):  # Req: F363 — 三分支正反例
        tid = self.task(ROOT, "root", assignee=WORK)
        self.make(WORK, "worker", op="w1", task=tid)  # worker assignee
        self._code(lambda: self.make(WORK2, "worker", op="w2", task=tid),
                   "unauthorized")  # 非 assignee worker
        self._code(lambda: self.make(DISP2, "dispatcher", op="d2", task=tid),
                   "unauthorized")  # 非 owner dispatcher
        self._no_op(WORK2, "approval_create", "w2")
        t2 = self.task(DISP, "dispatcher")
        self.make(DISP, "dispatcher", op="d1", task=t2)  # owner dispatcher
        own = self.put_task("tk-own", state="todo", owner=WORK)
        self.make(WORK, "worker", op="w4", task=own)  # worker 直接 own

    def test_success_row_and_message(self):  # Req: F363
        t = self.make(op="rq1", spec=SPEC, timeout_ms=123456, reason="because")
        self.assertRegex(t["id"], r"^ap-[0-9a-f]{16}$")
        self.assertEqual(
            (t["task_id"], t["requester_principal_id"], t["state"],
             t["deadline_at_ms"], t["spec"], t["attempted_decision"],
             t["resolved_at_ms"], t["metadata"], t["version"],
             t["create_operation_id"], t["question"]),
            (self.tid, ROOT, "pending", NOW + 123456, SPEC, None, None, {},
             1, "rq1", "q?"))
        msgs = self.msgs()
        self.assertEqual(len(msgs), 1)  # 恰一条 APPROVAL 消息
        m = msgs[0]
        self.assertEqual(
            (m["channel"], m["kind"], m["from_principal_id"],
             m["to_principal_id"], m["task_id"], m["wake"], m["tag"],
             m["created_at_ms"]),
            ("task", "approval", "system-agorad", ROOT, self.tid, True, None,
             NOW))
        self.assertRegex(m["id"], r"^msg-[0-9a-f]{16}$")
        self.assertIn(t["id"], m["body"].split("\n", 1)[0])  # 首行含 id
        self.assertNotIn("bash", m["body"])  # 不复制 spec 防泄漏
        self.assertEqual(
            [x["id"] for x in self.store.messages_v4_for_principal(ROOT)],
            [m["id"]])  # task channel pull 可见
        rec = self.store.get_operation(ROOT, "approval_create", "rq1")
        self.assertEqual(json.loads(rec.payload),
                         {"expected_version": None,
                          "payload": {"task_id": self.tid, "question": "q?",
                                      "reason": "because",
                                      "timeout_ms": 123456,
                                      "spec": SPEC}})  # 原文存审计

    def test_idempotency_deadline_stable(self):  # Req: F363
        t = self.make(op="id1", timeout_ms=1000)
        self.now = NOW + 5_000  # 时钟推进
        again = self.appr.request(ROOT, "root", self.tid, "q?", reason=None,
                                  timeout_ms=1000, spec=None,
                                  operation_id="id1")
        self.assertEqual(again["id"], t["id"])  # 同 op 重放同 id
        self.assertEqual(again["deadline_at_ms"], NOW + 1000)  # 重放不重算
        self.assertEqual(len(self.msgs()), 1)  # 无第二消息
        self._code(lambda: self.appr.request(
            ROOT, "root", self.tid, "q?", reason=None, timeout_ms=2000,
            spec=None, operation_id="id1"), "idempotency_conflict")

    def test_id_collision_fail_closed(self):  # Req: F363
        self.put_ap()  # 撞 token_hex 目标
        orig = aa.secrets.token_hex
        aa.secrets.token_hex = lambda n: "a" * (2 * n)
        try:
            self._code(lambda: self.make(op="cx"), "conflict")
        finally:
            aa.secrets.token_hex = orig
        self._no_op(ROOT, "approval_create", "cx")


class TestApprovalReply(_Base):
    def test_approve_and_reject_two_uows(self):  # Req: F363
        aid = self.make(op="rq")["id"]
        out = self.appr.reply(ROOT, "root", aid, 1, "approve", "lg", "rp1")
        self.assertEqual((out["state"], out["attempted_decision"],
                          out["resolved_at_ms"], out["version"]),
                         ("approved", "approved", NOW, 3))
        rec = self.store.get_operation(ROOT, "approval_reply", "rp1")
        self.assertEqual(json.loads(rec.payload)["payload"],
                         {"approval_id": aid, "decision": "approve",
                          "reason": "lg", "expected_version": 1})
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "approval_settle", f"approval-settle-{aid}"))
        self.assertEqual(len(self.msgs()), 2)  # request＋settle 恰一
        settle = self.msgs()[-1]
        self.assertEqual(settle["to_principal_id"], ROOT)  # requester 回流
        self.assertIn(aid, settle["body"].split("\n", 1)[0])  # 首行 id
        self.assertIn("approve", settle["body"])
        self.assertTrue(settle["wake"])
        out = self.appr.reply(ROOT, "root", self.make(op="rq2")["id"], 1,
                              "reject", None, "rj")
        self.assertEqual((out["state"], out["attempted_decision"],
                          out["resolved_at_ms"]),
                         ("rejected", "rejected", NOW))

    def test_permissions(self):  # Req: F363 — worker/nested owner 永拒
        tid = self.task(ROOT, "root", assignee=WORK)
        aid = self.make(WORK, "worker", op="wq", task=tid)["id"]
        self._code(lambda: self.appr.reply(WORK, "worker", aid, 1, "approve",
                                           None, "x1"), "unauthorized")
        self._no_op(WORK, "approval_reply", "x1")
        t2 = self.task(ROOT, "root")
        self.put_task(t2, state="todo", owner=WORK)  # nested owner worker
        aid2 = self.put_ap("ap-" + "1" * 16, task=t2)["id"]
        self._code(lambda: self.appr.reply(WORK, "worker", aid2, 1,
                                           "approve", None, "x2"),
                   "unauthorized")  # worker 即使 owner
        self._code(lambda: self.appr.reply(DISP2, "dispatcher", aid, 1,
                                           "approve", None, "x3"),
                   "unauthorized")  # 非 owner dispatcher
        self._no_op(DISP2, "approval_reply", "x3")

    def test_terminal_same_zero_op_conflict(self):  # Req: F363
        aid = self.make(op="rq")["id"]
        self.appr.reply(ROOT, "root", aid, 1, "approve", None, "rp1")
        again = self.appr.reply(ROOT, "root", aid, 2, "approve", None, "rp2")
        self.assertEqual(again["state"], "approved")  # 同 decision 零 op
        self._no_op(ROOT, "approval_reply", "rp2")
        self.assertEqual(len(self.msgs()), 2)  # 无第二 settle 消息
        self._code(lambda: self.appr.reply(ROOT, "root", aid, 2, "reject",
                                           None, "rp3"), "state_conflict")
        self._no_op(ROOT, "approval_reply", "rp3")
        aid2 = self.put_ap("ap-" + "2" * 16, state="cancelled",
                           resolved_at_ms=NOW)["id"]
        for decision in ("approve", "reject"):  # 其余终态不可裁决
            self._code(lambda d=decision: self.appr.reply(
                ROOT, "root", aid2, 1, d, None, "x"), "state_conflict")
        self._no_op(ROOT, "approval_reply", "x")

    def test_resolving_recovery_branches(self):  # Req: F363
        aid = self.put_ap("ap-" + "c" * 16, state="resolving",
                          attempted_decision="approved")["id"]
        out = self.appr.reply(ROOT, "root", aid, 1, "approve", None, "rp-sk")
        self.assertEqual(out["state"], "approved")
        self._no_op(ROOT, "approval_reply", "rp-sk")  # 跳过 UoW1 直续
        self.assertEqual(len(self.msgs()), 1)  # 仅 settle 消息
        aid2 = self.put_ap("ap-" + "d" * 16, state="resolving",
                           attempted_decision="approved")["id"]
        self._code(lambda: self.appr.reply(ROOT, "root", aid2, 1, "reject",
                                           None, "rp-x"),
                   "state_conflict")  # attempted 异 decision
        aid3 = self.put_ap("ap-" + "e" * 16, state="resolving")["id"]
        self._code(lambda: self.appr.reply(ROOT, "root", aid3, 1, "approve",
                                           None, "rp-y"),
                   "state_conflict")  # 缺 attempted（对账归 Task4）
        self._no_op("system-agorad", "approval_settle",
                    f"approval-settle-{aid3}")

    def test_uow1_crash_retry_exact_one_message(self):  # Req: F363
        aid = self.make(op="rq")["id"]
        orig = self.store.put_message_v4
        calls = {"n": 0}

        def once_fail(data):
            calls["n"] += 1
            if calls["n"] == 1:  # 首次 patched 调用＝settle 消息——注入崩溃
                raise RuntimeError("crash after UoW1")
            return orig(data)

        self.store.put_message_v4 = once_fail
        try:
            with self.assertRaises(RuntimeError):
                self.appr.reply(ROOT, "root", aid, 1, "approve", None, "rp-c")
        finally:
            self.store.put_message_v4 = orig
        cur = self.store.get_approval_v4(aid)
        self.assertEqual((cur["state"], cur["attempted_decision"]),
                         ("resolving", "approved"))  # UoW1 已提交存续
        self.assertEqual(len(self.msgs()), 1)  # 仅 request 消息
        self.appr.reply(ROOT, "root", aid, 1, "approve", None, "rp-c")
        self.assertEqual(len(self.msgs()), 2)  # 同 op 重试续 UoW2 恰一
        self.assertEqual(self.store.get_approval_v4(aid)["state"], "approved")
        self.assertEqual(calls["n"], 1)  # 无重复决议（重试走原管道）


class TestApprovalCancel(_Base):
    def test_requester_after_reassignment(self):  # Req: F363
        tid = self.task(ROOT, "root", assignee=WORK)
        aid = self.make(WORK, "worker", op="wq", task=tid)["id"]
        self.reassign(tid, WORK2)  # requester 不再在 task scope
        out = self.appr.cancel(WORK, "worker", aid, 1, "wc")
        self.assertEqual((out["state"], out["resolved_at_ms"],
                          out["version"]), ("cancelled", NOW, 2))
        self.assertEqual(len(self.msgs()), 2)  # request＋cancel 恰一
        self.assertEqual(self.msgs()[-1]["to_principal_id"], WORK)
        rec = self.store.get_operation(WORK, "approval_cancel", "wc")
        self.assertEqual(json.loads(rec.payload)["payload"],
                         {"approval_id": aid})  # payload 含 approval_id

    def test_permissions(self):  # Req: F363 — root/requester/owner 三分支
        tid = self.task(ROOT, "root", assignee=WORK)
        aid = self.make(WORK, "worker", op="wq", task=tid)["id"]
        self._code(lambda: self.appr.cancel(WORK2, "worker", aid, 1, "x1"),
                   "unauthorized")
        self._code(lambda: self.appr.cancel(DISP2, "dispatcher", aid, 1,
                                            "x2"), "unauthorized")
        self._no_op(WORK2, "approval_cancel", "x1")
        t2 = self.task(DISP, "dispatcher")
        out = self.appr.cancel(DISP, "dispatcher",
                               self.make(op="oq", task=t2)["id"], 1, "o1")
        self.assertEqual(out["state"], "cancelled")  # 当前 owner dispatcher
        aid2 = self.make(op="wq2")["id"]  # requester＝ROOT
        self.appr.cancel(ROOT, "root", aid2, 1, "x4")  # root 分支

    def test_idempotent_conflicts_and_version(self):  # Req: F363
        aid = self.make(op="c1")["id"]
        first = self.appr.cancel(ROOT, "root", aid, 1, "c2")
        self.assertEqual(first["state"], "cancelled")
        again = self.appr.cancel(ROOT, "root", aid, 1, "c3")
        self.assertEqual(again["state"], "cancelled")  # 幂等零 op 零写
        self._no_op(ROOT, "approval_cancel", "c3")
        self.assertEqual(len(self.msgs()), 2)  # 无第二 cancel 消息
        r_ = self.put_ap("ap-" + "f" * 16, state="resolving",
                         attempted_decision="approved")
        self._code(lambda: self.appr.cancel(ROOT, "root", r_["id"], 1, "c4"),
                   "state_conflict")  # resolving 拒
        app = self.put_ap("ap-" + "0" * 16, state="approved",
                          resolved_at_ms=NOW, attempted_decision="approved")
        self._code(lambda: self.appr.cancel(ROOT, "root", app["id"], 1, "c5"),
                   "state_conflict")  # 终态拒
        vaid = self.make(op="v1")["id"]
        self._code(lambda: self.appr.cancel(ROOT, "root", vaid, 99, "v2"),
                   "version_conflict")
        self.assertEqual(self.store.get_approval_v4(vaid)["version"], 1)
        self.assertEqual(len(self.msgs()), 3)  # version_conflict 零账零消息
        for op in ("c4", "v2"):
            self._no_op(ROOT, "approval_cancel", op)


class TestApprovalGetList(_Base):
    def test_scope_requester_visibility(self):  # Req: F363
        aid = self.make(op="g1")["id"]
        self.assertIsNotNone(self.appr.get(ROOT, "root", aid))
        self.assertIsNone(self.appr.get(DISP, "dispatcher", aid))  # foreign
        self.assertIsNone(self.appr.get(WORK, "worker", aid))
        self.assertEqual(self.appr.list(DISP, "dispatcher")["items"], [])
        self.assertEqual(len(self.appr.list(ROOT, "root")["items"]), 1)
        tid = self.task(ROOT, "root", assignee=WORK)
        aid2 = self.make(WORK, "worker", op="wq", task=tid)["id"]
        self.reassign(tid, WORK2)  # w1 出 task scope
        self.assertIsNotNone(self.appr.get(WORK, "worker", aid2))  # 独立分支
        self.assertIsNone(self.appr.get(DISP2, "dispatcher", aid2))
        self.assertEqual(
            [r["id"] for r in self.appr.list(WORK, "worker")["items"]], [aid2])
        self.assertEqual(self.appr.list(DISP2, "dispatcher")["items"], [])

    def test_filters_sort_pagination(self):  # Req: F363
        aids = sorted(self.make(op=f"p{i}", question=f"q{i}")["id"]
                      for i in range(5))
        self.appr.cancel(ROOT, "root", aids[0], 1, "pc")  # 终态历史默认含
        rows = self.appr.list(ROOT, "root", state="cancelled")["items"]
        self.assertEqual([r["id"] for r in rows], [aids[0]])
        self.assertEqual(
            self.appr.list(ROOT, "root", task_id="tk-none")["items"], [])
        page = self.appr.list(ROOT, "root", limit=2)
        self.assertEqual([r["id"] for r in page["items"]], aids[:2])
        self.assertEqual(page["next_page_token"], f"{NOW}:{aids[1]}")
        seen = [r["id"] for r in page["items"]]
        token = page["next_page_token"]
        while token:
            page = self.appr.list(ROOT, "root", limit=2, page_token=token)
            seen += [r["id"] for r in page["items"]]
            token = page["next_page_token"]
        self.assertEqual(seen, aids)  # (created,id) 升序 keyset 不饥饿
        for bad in ("garbage", f"{NOW}:{aids[0]}:extra", f"x:{aids[0]}",
                    f"{NOW}:", f"{NOW}:a:b"):
            self._code(lambda b=bad: self.appr.list(ROOT, "root",
                                                    page_token=b),
                       "invalid_argument")
        for kw in (dict(limit=0), dict(limit=True), dict(state="nope")):
            self._code(lambda k=kw: self.appr.list(ROOT, "root", **k),
                       "invalid_argument")


class TestApprovalCheck(_Base):
    def test_match_allowed_states(self):  # Req: F363
        tid = self.task(ROOT, "root", assignee=WORK)
        aid = self.make(WORK, "worker", op="ck", task=tid, spec=SPEC)["id"]
        out = self.appr.check(aid, tid, SPEC)
        self.assertEqual((out["state"], out["match"], out["allowed"]),
                         ("pending", True, False))  # approved 才 allowed
        self.appr.reply(ROOT, "root", aid, 1, "approve", None, "ck-r")
        out = self.appr.check(aid, tid, SPEC)
        self.assertEqual((out["state"], out["match"], out["allowed"]),
                         ("approved", True, True))
        self.assertNotIn("detail", out)
        self.appr.execute(ROOT, "root", aid, 3, tid, SPEC, "ck-x")
        out = self.appr.check(aid, tid, SPEC)
        self.assertEqual((out["state"], out["match"], out["allowed"]),
                         ("executed", True, False))  # executed 后 false

    def test_normalize(self):  # Req: F363 — 安全绑定非兼容层
        tid = self.task(ROOT, "root", assignee=WORK)
        spec = {"tool": "bash", "input": {"command": "rm -rf build/"}}
        aid = self.make(WORK, "worker", op="nk", task=tid, spec=spec)["id"]
        self.appr.reply(ROOT, "root", aid, 1, "approve", None, "nk-r")
        masked = {"tool": "bash", "input": {
            "command": f"AGORA_APPROVAL={aid} rm -rf build/", "_note": "x"}}
        self.assertTrue(self.appr.check(aid, tid, masked)["match"])
        drift = {"tool": "bash", "input": {"command": "rm -rf  build/"}}
        self.assertFalse(
            self.appr.check(aid, tid, drift)["match"])  # 字面精确

    def test_diff_degraded_and_not_found(self):  # Req: F363
        spec = {"tool": "bash", "input": {"command": "echo secret-sauce-42",
                                          "cwd": "/tmp"}}
        aid = self.make(op="dk", spec=spec)["id"]
        out = self.appr.check(aid, self.tid,
                              {"tool": "sh", "input": {"command": "echo x"}})
        self.assertFalse(out["match"])
        d = out["detail"]
        self.assertEqual((d["tool_registered"], d["tool_incoming"]),
                         ("bash", "sh"))
        self.assertEqual(d["keys_registered"], ["command", "cwd"])
        self.assertEqual(d["keys_incoming"], ["command"])
        self.assertEqual(d["value_diff_keys"], ["command"])
        blob = json.dumps(out)
        self.assertNotIn("secret-sauce-42", blob)  # 值不回传
        self.assertNotIn("/tmp", blob)
        self.assertEqual(self.appr.check(self.make(op="dg")["id"],
                                         self.tid, None)["detail"],
                         {"reason": "registered_spec_missing"})  # spec=None
        aid2 = self.make(op="dg2", spec=SPEC)["id"]
        self.assertEqual(
            self.appr.check(aid2, self.tid, "not-a-dict")["detail"],
            {"reason": "incoming_spec_malformed"})
        self.assertEqual(self.appr.check(aid2, "tk-other", SPEC)["detail"],
                         {"reason": "task_mismatch"})
        aid3 = self.make(op="dg3", spec=SPEC)["id"]
        circ = {"tool": "bash", "input": {}}
        circ["input"]["self"] = circ  # 环状
        poisons = ({"tool": "bash", "input": {"a": 1, 2: "b"}},  # 非 str 键
                   {"tool": "bash", "input": {"x": {1, 2}}},  # 不可序列化
                   circ, {"tool": "bash", "input": {"d": nest_obj()}})
        for poison in poisons:  # 毒形 incoming 一律降级 malformed 不裸崩
            out = self.appr.check(aid3, self.tid, poison)
            self.assertEqual(out["detail"],
                             {"reason": "incoming_spec_malformed"})
        self._code(lambda: self.appr.check("ap-" + "9" * 16, self.tid, SPEC),
                   "not_found")


class TestApprovalExecute(_Base):
    def _approved(self, op, owner=ROOT, assignee=WORK):
        tid = self.task(owner, "root" if owner == ROOT else "dispatcher",
                        assignee=assignee)
        aid = self.make(assignee, "worker", op=op, task=tid, spec=SPEC)["id"]
        self.appr.reply(ROOT, "root", aid, 1, "approve", None, f"{op}-r")
        return tid, aid

    def test_success_replay_then_conflict(self):  # Req: F363
        tid, aid = self._approved("eq")
        out = self.appr.execute(ROOT, "root", aid, 3, tid, SPEC, "ex")
        self.assertEqual((out["executed"], out["match"],
                          out["approval"]["state"]), (True, True, "executed"))
        self.assertEqual(out["approval"]["resolved_at_ms"], NOW)
        self.assertEqual(len(self.msgs()), 3)  # request＋settle＋outcome
        self.assertEqual(self.msgs()[-1]["to_principal_id"], WORK)
        again = self.appr.execute(ROOT, "root", aid, 3, tid, SPEC, "ex")
        self.assertEqual(again["executed"], True)  # 同 op 重放
        self.assertEqual(len(self.msgs()), 3)  # 无重复消息
        self._code(lambda: self.appr.execute(ROOT, "root", aid, 4, tid, SPEC,
                                             "e2"), "state_conflict")
        self._no_op(ROOT, "approval_execute", "e2")

    def test_permissions(self):  # Req: F363 — requester 即使 root 也拒
        tid, aid = self._approved("pq")
        self._code(lambda: self.appr.execute(WORK, "worker", aid, 3, tid,
                                             SPEC, "x1"), "unauthorized")
        self._no_op(WORK, "approval_execute", "x1")
        t2, aid2 = self._approved("pq2", owner=DISP, assignee=WORK2)
        self._code(lambda: self.appr.execute(DISP2, "dispatcher", aid2, 3,
                                             t2, SPEC, "x3"),
                   "unauthorized")  # 非 owner dispatcher
        self._no_op(DISP2, "approval_execute", "x3")
        self.appr.execute(DISP, "dispatcher", aid2, 3, t2, SPEC,
                          "x4")  # owner dispatcher 放行
        # requester 即 owner dispatcher：自批自执拒
        t3 = self.task(DISP, "dispatcher")
        aid3 = self.make(DISP, "dispatcher", op="pq3", task=t3)["id"]
        self.appr.reply(ROOT, "root", aid3, 1, "approve", None, "pq3-r")
        self._code(lambda: self.appr.execute(DISP, "dispatcher", aid3, 2, t3,
                                             None, "x5"), "unauthorized")
        # requester 即 root：自批自执拒
        aid4 = self.make(op="pq4")["id"]
        self.appr.reply(ROOT, "root", aid4, 1, "approve", None, "pq4-r")
        self._code(lambda: self.appr.execute(ROOT, "root", aid4, 2, self.tid,
                                             None, "x6"), "unauthorized")

    def test_state_and_binding_mismatch(self):  # Req: F363
        tid = self.task(ROOT, "root", assignee=WORK)
        aid = self.make(WORK, "worker", op="sq", task=tid, spec=SPEC)["id"]
        self._code(lambda: self.appr.execute(ROOT, "root", aid, 1, tid, SPEC,
                                             "s1"), "state_conflict")
        self._no_op(ROOT, "approval_execute", "s1")  # 零 operation
        self.appr.reply(ROOT, "root", aid, 1, "approve", None, "sr")
        out = self.appr.execute(ROOT, "root", aid, 3, tid,
                                {"tool": "bash", "input": {"command": "ls"}},
                                "s2")
        self.assertEqual((out["executed"], out["match"]), (False, False))
        self.assertEqual(self.store.get_approval_v4(aid)["state"],
                         "approved")  # 零写
        self._no_op(ROOT, "approval_execute", "s2")
        out = self.appr.execute(ROOT, "root", aid, 3, "tk-x", SPEC, "s3")
        self.assertEqual((out["executed"], out["match"]), (False, False))
        self._no_op(ROOT, "approval_execute", "s3")
        self._code(lambda: self.appr.execute(ROOT, "root", aid, 99, tid,
                                             SPEC, "s4"), "version_conflict")
        self.assertEqual(len(self.msgs()), 2)  # 零写零账

    def test_response_workflow_skips_approval_message(self):  # Req: F363
        self.make(op="rq-wf")
        mid = self.msgs()[0]["id"]
        identity = IdentityService(self.store, self.ops, home=self.home.path,
                                   clock=lambda: self.now)
        wf = ResponseWorkflow(
            WorkflowRegistry(self.store, clock=lambda: self.now), self.ops,
            identity=identity, sessions=FakeSessions(),
            clock=lambda: self.now)
        self.assertEqual(wf.respond(mid, "op-r"),
                         {"skipped": True, "message_id": mid})  # 不进响应流
        self.assertEqual([r for r in self.store.workflow_runs_all()
                          if r["name"] == WorkflowName.RESPONSE.value], [])


if __name__ == "__main__":
    unittest.main()
