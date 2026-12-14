"""Req: F364 — P2C-4 ApprovalWorkflow 测试（TDD 先红后绿）。

reply 恢复单源：UoW1 同账 attempted_reason/UoW2 canonical 去 reason、
resume/reply 单 settle、异 reason 重放首结果、requeue 显式清 attempted、
毒行 manual_review 不阻塞；sibling 按 principal 跨 task（reject/expire，
approve 无连带）、member_ids 冻结、首批 ≤32＋cursor 续扫无漏/重/永挂、
resolving 跳过不占批位；orphan 三因优先级/root 豁免面/reason 重算/消息
不含 spec；expire 与 stale 全谓词＋持久 marker 恰一、expiry 在 stale 前；
outbox 过滤精确/probe-first/wake 在 UoW 外/crash at-least-once 消息恰一/
Timer 零混入；sweep 六相顺序与计数。
"""
import json
import unittest

from agorad.api import ApiError
from agorad.application.approval import ApprovalService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore, OperationRecord
from agorad.model.task import TaskCreateSpec
from agorad.workflows.approval import SYSTEM, ApprovalWorkflow
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, DISP2 = "pr-root", "pr-d1", "pr-d2"
WORK, WORK2 = "pr-w1", "pr-w2"
FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")
AID = "ap-" + "a" * 16
SPEC = {"tool": "bash", "input": {"command": "SECRET-CMD --rm"}}


class FakeSessions:
    """inject/alive 鸭子面：inject 记账、alive 集合可控。"""

    def __init__(self):
        self.injected = []
        self.alive_map = {}

    def inject(self, sid, text):
        self.injected.append((sid, text))
        return True

    def alive(self, sid):
        return self.alive_map.get(sid, True)


class FakeIdentity:
    """ApprovalWorkflow 身份面鸭子实现：Protocol 仅 get_principal/
    has_live_credential（orphan），唤醒另需 current_session（F344 网关）。"""

    def __init__(self, principals=None, live=(), sessions=None):
        self.principals = dict(principals or {})
        self.live = set(live)
        self.sessions = dict(sessions or {})

    def get_principal(self, pid):
        if pid not in self.principals:
            return None
        return {"principal_id": pid, "role": self.principals[pid]}

    def has_live_credential(self, pid):
        return pid in self.live

    def current_session(self, pid):
        return self.sessions.get(pid)


class _PoisonStore:
    """get_approval_v4 投毒壳：仅拦截目标 aid（其余透传）——毒行构造面
    （store/模型契约拒非法 attempted，真实存储不可达，防御分支可测）。"""

    def __init__(self, inner, aid, override):
        self._inner, self._aid, self._ov = inner, aid, override

    def get_approval_v4(self, aid):
        if aid == self._aid:
            return dict(self._ov)
        return self._inner.get_approval_v4(aid)

    def __getattr__(self, name):
        return getattr(self._inner, name)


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
        self.tasks = TaskService(self.store, self.ops,
                                 clock=lambda: self.now)
        self.appr = ApprovalService(self.store, self.ops, tasks=self.tasks,
                                    clock=lambda: self.now)
        self.sessions = FakeSessions()
        self.identity = FakeIdentity(
            principals={ROOT: "root", DISP: "dispatcher", WORK: "worker",
                        WORK2: "worker"},
            live=(ROOT, DISP, WORK, WORK2),
            sessions={ROOT: "ses-root"})
        self.wf = ApprovalWorkflow(self.store, self.ops, self.appr,
                                   identity=self.identity,
                                   sessions=self.sessions,
                                   clock=lambda: self.now)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (DISP2, "dispatcher"), (WORK, "worker"),
                              (WORK2, "worker")):
                self.store.put_principal(pid, role)
        self._n = 0
        self.tid = self.task(ROOT)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state, injector=self.injector)

    def task(self, owner=ROOT, assignee=None):
        self._n += 1
        t = self.tasks.create(owner, "root",
                              TaskCreateSpec(goal="g", execution={}),
                              f"op-t{self._n}")
        if assignee:
            t = self.tasks.assign_for_dispatch(t.id, assignee, t.version)
        return t.id

    def make(self, actor=ROOT, role="root", task=None, question="q?",
             reason=None, timeout_ms=60000, spec=None, op=None):
        self._n += 1
        return self.appr.request(actor, role, task or self.tid, question,
                                 reason=reason, timeout_ms=timeout_ms,
                                 spec=spec,
                                 operation_id=op or f"op-a{self._n}")

    def put_task(self, tid, state="dispatched", owner=ROOT, assignee=None):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": owner, "version": 0,
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        if assignee:
            d["assignee_principal_id"] = assignee
        with self.store.uow():
            self.store.put_task_v4(d)
        return tid

    def put_ap(self, aid, task="ag-9", requester=WORK, state="pending",
               deadline=NOW + 60000, metadata=None, **kw):
        d = {"id": aid, "task_id": task, "requester_principal_id": requester,
             "question": "q?", "state": state, "deadline_at_ms": deadline,
             "spec": None, "attempted_decision": None, "resolved_at_ms": None,
             "metadata": dict(metadata or {}), "version": 0,
             "create_operation_id": "op-z", "created_at_ms": NOW,
             "updated_at_ms": NOW}
        d.update(kw)
        with self.store.uow():
            return self.store.put_approval_v4(d)

    def put_msg(self, mid, kind="approval", channel="task", to=ROOT,
                wake=True):
        d = {"id": mid, "sequence": 0, "channel": channel, "kind": kind,
             "task_id": self.tid, "repo": None,
             "from_principal_id": SYSTEM, "to_principal_id": to,
             "body": f"[agora] approval {mid} requires decision",
             "tag": None, "created_at_ms": NOW, "wake": wake}
        with self.store.uow():
            return self.store.put_message_v4(d)

    def msgs(self):
        return [m for m in self.store.messages_v4_all()
                if m["kind"] == "approval"]

    def op(self, principal, action, ident):
        return self.store.get_operation(principal, action, ident)

    def settle_canonical(self, aid):
        rec = self.op(SYSTEM, "approval_settle", f"approval-settle-{aid}")
        return json.loads(rec.payload)["payload"]

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, principal, action, ident):
        self.assertIsNone(self.op(principal, action, ident),
                          f"零 operation 违例: {action}/{ident}")

    def _crash_after_uow1(self):
        """patch put_message_v4 首调抛 RuntimeError——UoW1 已提交、UoW2
        settle 消息写前崩溃窗。返回 (orig, calls)。"""
        orig = self.store.put_message_v4
        calls = {"n": 0}

        def once_fail(data):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("crash after UoW1")
            return orig(data)

        self.store.put_message_v4 = once_fail
        return orig, calls


class TestReplyRecovery(_Base):
    def test_uow1_reason_same_account_settle_drops_reason(self):  # Req: F364
        aid = self.make(op="rq", reason="r1")["id"]
        orig, _ = self._crash_after_uow1()
        try:
            with self.assertRaises(RuntimeError):
                self.appr.reply(ROOT, "root", aid, 1, "approve", "r1",
                                "rp1")
        finally:
            self.store.put_message_v4 = orig
        cur = self.store.get_approval_v4(aid)
        self.assertEqual((cur["state"], cur["attempted_decision"]),
                         ("resolving", "approved"))  # UoW1 已提交存续
        self.assertEqual(cur["metadata"].get("attempted_reason"),
                         "r1")  # attempted 与 reason 同一 mutate 落账
        # 异 reason 恢复（异 operation_id）→ settle canonical 无 reason
        # → 不冲突，重放首写者 reason
        out = self.appr.reply(ROOT, "root", aid, 1, "approve", "r2", "rp2")
        self.assertEqual(out["state"], "approved")
        self.assertEqual(self.settle_canonical(aid),
                         {"approval_id": aid, "decision": "approve"})
        body = self.msgs()[-1]["body"]
        self.assertIn("reason: r1", body)  # reason 取 metadata 首写者值
        self.assertNotIn("r2", body)
        self._no_op(ROOT, "approval_reply", "rp2")  # resolving 不再走 UoW1

    def test_resume_reply_single_settle_and_replay(self):  # Req: F364
        aid = self.put_ap(AID, state="resolving",
                          attempted_decision="rejected")["id"]
        res = self.appr.resume_reply(aid)
        self.assertEqual((res["state"], res["resumed"]), ("rejected", True))
        cur = self.store.get_approval_v4(aid)
        self.assertEqual((cur["state"], cur["resolved_at_ms"] is not None),
                         ("rejected", True))
        self.assertEqual(len(self.msgs()), 1)  # 恰一回流消息
        again = self.appr.resume_reply(aid)  # 已终态：跳过
        self.assertTrue(again.get("skipped"))
        self.assertEqual(len(self.msgs()), 1)  # 无第二消息
        # reply 的 resolving 分支与 resume 共用同一 settle op（单源）
        self.assertEqual(self.settle_canonical(aid),
                         {"approval_id": aid, "decision": "reject"})
        self.assertIsNotNone(self.op(SYSTEM, "approval_settle",
                                     f"approval-settle-{aid}"))

    def test_settle_replay_first_result_conflict_free(self):  # Req: F364
        # crash 于 settle 消息写前→settle 未落账；重发 settle canonical
        # 稳定（无 reason）→ 不 idempotency_conflict，reason 取首写者
        aid = self.put_ap(AID, state="resolving",
                          attempted_decision="approved",
                          metadata={"attempted_reason": "r1"})["id"]
        orig, calls = self._crash_after_uow1()
        try:
            with self.assertRaises(RuntimeError):
                self.appr.resume_reply(aid)
        finally:
            self.store.put_message_v4 = orig
        self.assertEqual(calls["n"], 1)  # 崩溃于首条 settle 消息
        res = self.appr.resume_reply(aid)
        self.assertEqual(res["state"], "approved")
        self.assertEqual(len(self.msgs()), 1)
        self.assertIn("reason: r1", self.msgs()[-1]["body"])

    def test_requeue_clears_attempted_explicitly(self):  # Req: F364
        aid = self.put_ap(AID, state="resolving")["id"]  # 缺 attempted
        res = self.appr.resume_reply(aid)
        self.assertEqual(res["state"], "pending")
        cur = self.store.get_approval_v4(aid)
        self.assertEqual((cur["state"], cur["attempted_decision"]),
                         ("pending", None))  # 显式清空非保持
        self.assertIsNotNone(self.op(
            SYSTEM, "approval_requeue", f"approval-requeue-{aid}-v1"))
        out = self.appr.reply(ROOT, "root", aid, 2, "approve", None, "rp9")
        self.assertEqual(out["state"], "approved")  # requeue 后可重新裁决
        self.assertEqual(len(self.msgs()), 1)  # put_ap 无请求消息——恰结算

    def test_sweep_requeue_and_poison_manual_review(self):  # Req: F364
        good = self.put_ap("ap-" + "b" * 16, task=self.tid, requester=ROOT,
                           state="resolving",
                           attempted_decision="approved")["id"]
        miss = self.put_ap("ap-" + "c" * 16, task=self.tid, requester=ROOT,
                           state="resolving")["id"]
        poison = "ap-" + "d" * 16
        poison_row = {**self.put_ap(poison, task=self.tid, requester=ROOT,
                                    state="resolving"),
                      "attempted_decision": "weird"}
        svc = ApprovalService(
            _PoisonStore(self.store, poison, poison_row), self.ops,
            tasks=self.tasks, clock=lambda: self.now)
        wf = ApprovalWorkflow(
            self.store, self.ops, svc,
            identity=self.identity, sessions=self.sessions,
            clock=lambda: self.now)
        out = wf.sweep()
        self.assertEqual(out["resumed"], [good])
        self.assertEqual(out["requeued"], [miss])
        self.assertEqual(out["manual_review"], [poison])  # 毒行不自动决
        self.assertEqual(
            self.store.get_approval_v4(poison)["state"], "resolving")
        self.assertEqual(
            self.store.get_approval_v4(good)["state"], "approved")
        self.assertEqual(
            self.store.get_approval_v4(miss)["state"], "pending")

    def test_reply_poison_still_state_conflict(self):  # Req: F364
        poison = "ap-" + "d" * 16
        row = {**self.put_ap(poison, state="resolving"),
               "attempted_decision": "weird"}
        svc = ApprovalService(
            _PoisonStore(self.store, poison, row), self.ops,
            tasks=self.tasks, clock=lambda: self.now)
        self._code(lambda: svc.reply(ROOT, "root", poison, 1, "approve",
                                     None, "rp-x"), "state_conflict")
        self._no_op(SYSTEM, "approval_settle", f"approval-settle-{poison}")

    def test_requeue_drift_raises_api_error(self):  # Req: F364
        # mutate 权威读漂移（窗内已被裁决）：壳转真 ApiError 而非内部
        # _Fail 泄漏——sweep 逐行隔离依赖此契约
        aid = self.put_ap(AID, state="resolving")["id"]
        orig = self.store.get_approval_v4
        calls = {"n": 0}

        def flaky(aid_):
            row = orig(aid_)
            calls["n"] += 1
            if aid_ == aid and calls["n"] == 2 and row is not None:
                return {**row, "state": "pending"}  # mutate 读窗内漂移
            return row

        self.store.get_approval_v4 = flaky
        try:
            self._code(lambda: self.appr.resume_reply(aid),
                       "state_conflict")
        finally:
            self.store.get_approval_v4 = orig
        self.assertEqual(self.store.get_approval_v4(aid)["state"],
                         "resolving")  # 零写回滚


class TestSiblingCascade(_Base):
    def _sibling_garden(self, count, prefix):
        """primary（真实 request）＋count 个同 requester pending 兄弟
        （put_ap 直插＋极简 task 行，单 UoW 批量落盘）。
        返回 (primary_id, sibling_ids)。"""
        tid = self.task(ROOT)
        primary = self.make(actor=ROOT, task=tid, timeout_ms=3600_000)["id"]
        sibs = []
        with self.store.uow():
            for i in range(count):
                sid = "ap-" + f"{ord(prefix):08x}{i:08x}"
                t2 = f"ag-{prefix}{i}"
                self.store.put_task_v4({
                    "id": t2, "state": "dispatched", "title": "t",
                    "goal": "g", "owner_principal_id": ROOT, "version": 0,
                    "created_at_ms": NOW, "updated_at_ms": NOW, "after": []})
                self.store.put_approval_v4({
                    "id": sid, "task_id": t2,
                    "requester_principal_id": ROOT, "question": "q?",
                    "state": "pending", "deadline_at_ms": NOW + 3600_000,
                    "spec": None, "attempted_decision": None,
                    "resolved_at_ms": None, "metadata": {}, "version": 0,
                    "create_operation_id": f"op-s{i}",
                    "created_at_ms": NOW, "updated_at_ms": NOW})
                sibs.append(sid)
        return primary, sibs

    def test_reject_cascades_principal_across_tasks(self):  # Req: F364
        primary, sibs = self._sibling_garden(2, "b")
        other = self.make(actor=DISP, role="dispatcher",
                          task=self.task(DISP))["id"]  # 异 requester
        out = self.appr.reply(ROOT, "root", primary, 1, "reject", None,
                              "rj1")
        self.assertEqual(out["state"], "rejected")
        meta = self.store.get_approval_v4(primary)["metadata"]
        self.assertEqual(meta["cascade_member_ids"], sorted(sibs))
        self.assertFalse(meta["cascade_pending"])
        self.assertIn("cascade_cursor", meta)
        for sid in sibs:
            row = self.store.get_approval_v4(sid)
            self.assertEqual(row["state"], "rejected_sibling")
            self.assertIsNotNone(row["resolved_at_ms"])
        self.assertEqual(self.store.get_approval_v4(other)["state"],
                         "pending")  # 异 principal 不连带
        for sid in sibs:  # 兄弟各自消息、首行各自 id
            hits = [m for m in self.msgs()
                    if m["body"].startswith(f"[agora] approval {sid} ")]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["to_principal_id"], ROOT)

    def test_approve_has_no_cascade(self):  # Req: F364
        primary, sibs = self._sibling_garden(1, "c")
        self.appr.reply(ROOT, "root", primary, 1, "approve", None, "ap1")
        cur = self.store.get_approval_v4(primary)
        self.assertNotIn("cascade_member_ids", cur["metadata"])
        self.assertEqual(self.store.get_approval_v4(sibs[0])["state"],
                         "pending")  # approve 无连带

    def test_member_ids_frozen_new_request_not_swallowed(self):  # Req: F364
        primary, _ = self._sibling_garden(1, "d")
        self.appr.reply(ROOT, "root", primary, 1, "reject", None, "rj2")
        fresh = self.make(actor=ROOT, task=self.task(ROOT))["id"]
        out = self.wf.sweep()  # cascade 相跑一轮
        self.assertEqual(out["cascade"], [])
        self.assertEqual(self.store.get_approval_v4(fresh)["state"],
                         "pending")  # 终态后新建请求不入列不被吞

    def test_freeze_excludes_resolving_siblings(self):  # Req: F364
        primary, sibs = self._sibling_garden(2, "e")
        rid = sibs[1]
        row = self.store.get_approval_v4(rid)
        with self.store.uow():  # 冻结前把兄弟推入 resolving
            self.store.put_approval_v4({
                **row, "state": "resolving",
                "attempted_decision": "approved", "version": 0})
        self.appr.reply(ROOT, "root", primary, 1, "reject", None, "rj3")
        members = self.store.get_approval_v4(primary)[
            "metadata"]["cascade_member_ids"]
        self.assertNotIn(rid, members)  # resolving 者不追加（F364 边界）
        res = self.appr.resume_reply(rid)
        self.assertEqual(res["state"], "approved")  # 正常结算非 sibling

    def test_batch_32_cursor_continue_no_miss_no_dup(self):  # Req: F364
        primary, sibs = self._sibling_garden(40, "f")
        self.appr.reply(ROOT, "root", primary, 1, "reject", None, "rj4")
        meta = self.store.get_approval_v4(primary)["metadata"]
        sorted_ids = sorted(sibs)
        self.assertEqual(meta["cascade_member_ids"], sorted_ids)
        self.assertTrue(meta["cascade_pending"])
        self.assertEqual(meta["cascade_cursor"],
                         max(sorted_ids[:32]))  # 首批 32
        for sid in sorted_ids[:32]:
            self.assertEqual(self.store.get_approval_v4(sid)["state"],
                             "rejected_sibling")
        for sid in sorted_ids[32:]:
            self.assertEqual(self.store.get_approval_v4(sid)["state"],
                             "pending")  # 未越批
        out = self.wf.sweep()  # continue_cascades 续扫
        self.assertEqual(len(out["cascade"]), 1)
        for sid in sorted_ids[32:]:
            self.assertEqual(self.store.get_approval_v4(sid)["state"],
                             "rejected_sibling")
        meta = self.store.get_approval_v4(primary)["metadata"]
        self.assertFalse(meta["cascade_pending"])  # 无剩余清 marker
        self.assertEqual(meta["cascade_cursor"], max(sorted_ids))
        for sid in sibs:  # 每兄弟恰一迁移恰一消息
            hits = [m for m in self.msgs()
                    if m["body"].startswith(f"[agora] approval {sid} ")]
            self.assertEqual(len(hits), 1)
        again = self.wf.sweep()  # 重扫零重
        self.assertEqual(again["cascade"], [])

    def test_continue_crash_retry_no_dup(self):  # Req: F364
        primary, sibs = self._sibling_garden(34, "g")
        self.appr.reply(ROOT, "root", primary, 1, "reject", None, "rj5")
        sorted_ids = sorted(sibs)
        orig = self.store.put_approval_v4
        calls = {"n": 0}

        def once_fail(data):
            calls["n"] += 1
            if data["id"] == sorted_ids[33]:  # 末位兄弟迁移前崩溃
                raise RuntimeError("crash in continue")
            return orig(data)

        self.store.put_approval_v4 = once_fail
        try:
            with self.assertRaises(RuntimeError):
                self.wf.sweep()
        finally:
            self.store.put_approval_v4 = orig
        self.assertEqual(self.store.get_approval_v4(
            sorted_ids[33])["state"], "pending")  # UoW 回滚零账
        out = self.wf.sweep()  # 重试续扫
        self.assertEqual(len(out["cascade"]), 1)
        self.assertFalse(self.store.get_approval_v4(primary)[
            "metadata"]["cascade_pending"])
        for sid in sibs:
            hits = [m for m in self.msgs()
                    if m["body"].startswith(f"[agora] approval {sid} ")]
            self.assertEqual(len(hits), 1)  # 恰一消息无重复

    def test_resolving_member_skipped_no_batch_slot(self):  # Req: F364
        primary, sibs = self._sibling_garden(33, "h")
        self.appr.reply(ROOT, "root", primary, 1, "reject", None, "rj6")
        last = max(sibs)
        row = self.store.get_approval_v4(last)
        with self.store.uow():  # 剩余唯一成员推入 resolving
            self.store.put_approval_v4({
                **row, "state": "resolving",
                "attempted_decision": "approved", "version": 0})
        out = self.wf.sweep()
        # reconcile 相先收口 resolving 成员（resume 单源）→ 独立结算；
        # cascade 相见其终态跳过不占批位、marker 清、无 sibling 消息
        self.assertIn(last, out["resumed"])
        cur = self.store.get_approval_v4(last)
        self.assertEqual(cur["state"], "approved")
        self.assertFalse(cur["metadata"].get("cascade_pending", False))
        hits = [m for m in self.msgs()
                if m["body"].startswith(f"[agora] approval {last} ")]
        self.assertEqual(len(hits), 1)  # 恰 settle 消息、无 sibling 消息


class TestOrphans(_Base):
    def _orphan_row(self, aid, task, requester=WORK):
        return self.put_ap(aid, task=task, requester=requester,
                           spec=SPEC)["id"]

    def test_task_cancel_priority_and_missing(self):  # Req: F364
        aid = self._orphan_row(AID, self.put_task("ag-x1", state="merged"))
        out = self.wf.sweep()
        self.assertEqual(out["orphaned"], [aid])
        row = self.store.get_approval_v4(aid)
        self.assertEqual((row["state"], row["resolved_at_ms"] is not None),
                         ("orphaned", True))
        self.assertEqual(row["metadata"]["orphan_reason"], "task_cancel")
        aid2 = self._orphan_row("ap-" + "c" * 16, "ag-missing")
        out = self.wf.sweep()
        self.assertEqual(out["orphaned"], [aid2])
        self.assertEqual(self.store.get_approval_v4(aid2)[
            "metadata"]["orphan_reason"], "task_cancel")

    def test_worker_rebind_and_owner_skip(self):  # Req: F364
        tid = self.put_task("ag-x2", assignee=WORK2)  # requester 不再在位
        aid = self._orphan_row(AID, tid)
        out = self.wf.sweep()
        self.assertEqual(out["orphaned"], [aid])
        self.assertEqual(self.store.get_approval_v4(aid)[
            "metadata"]["orphan_reason"], "worker_rebind")
        # requester 是当前 assignee：不 rebind、凭据在→不 orphan
        tid2 = self.put_task("ag-x3", owner=DISP, assignee=WORK)
        aid2 = self._orphan_row("ap-" + "c" * 16, tid2, requester=WORK)
        out = self.wf.sweep()
        self.assertEqual(out["orphaned"], [])
        self.assertEqual(self.store.get_approval_v4(aid2)["state"],
                         "pending")

    def test_session_deleted_missing_root_revoked(self):  # Req: F364
        self.identity.principals.pop(WORK2)  # principal 缺席
        self.identity.live.discard(WORK2)
        aid = self._orphan_row(AID, self.put_task("ag-x4"), requester=WORK2)
        self.identity.live.discard(ROOT)  # root 无 live credential
        aid2 = self._orphan_row("ap-" + "c" * 16, self.put_task("ag-x5"),
                                requester=ROOT)
        out = self.wf.sweep()
        self.assertEqual(sorted(out["orphaned"]), sorted([aid, aid2]))
        self.assertEqual(self.store.get_approval_v4(aid)[
            "metadata"]["orphan_reason"], "session_deleted")
        self.assertEqual(self.store.get_approval_v4(aid2)[
            "metadata"]["orphan_reason"], "session_deleted")  # root 不豁免

    def test_reason_recomputed_in_mutate(self):  # Req: F364
        tid = self.put_task("ag-x7", assignee=WORK2)
        aid = self._orphan_row(AID, tid)
        orig = self.store.get_task_v4
        calls = {"n": 0}

        def flaky(tid_):
            row = orig(tid_)
            calls["n"] += 1
            if calls["n"] == 2 and row is not None:  # mutate 权威读漂移
                row = {**row, "assignee_principal_id": WORK}
            return row

        self.store.get_task_v4 = flaky
        try:
            out = self.wf.sweep()
        finally:
            self.store.get_task_v4 = orig
        self.assertEqual(out["orphaned"], [])  # reason 重算后不成立→零写
        self.assertEqual(self.store.get_approval_v4(aid)["state"],
                         "pending")

    def test_message_carries_reason_not_spec(self):  # Req: F364
        aid = self._orphan_row(AID, self.put_task("ag-x8",
                                                  state="cancelled"))
        self.wf.sweep()
        hits = [m for m in self.msgs()
                if m["body"].startswith(f"[agora] approval {aid} ")]
        self.assertEqual(len(hits), 1)
        self.assertIn("orphaned", hits[0]["body"])
        self.assertIn("task_cancel", hits[0]["body"])
        self.assertNotIn("SECRET-CMD", hits[0]["body"])  # 消息不含 spec

    def test_identity_none_only_task_cancel(self):  # Req: F364
        wf = ApprovalWorkflow(self.store, self.ops, self.appr,
                              identity=None, sessions=None,
                              clock=lambda: self.now)
        a1 = self._orphan_row(AID, self.put_task("ag-x9", state="closed"))
        tid = self.put_task("ag-xa", assignee=WORK2)
        a2 = self._orphan_row("ap-" + "c" * 16, tid)  # rebind 不可判→跳过
        out = wf.sweep()
        self.assertEqual(out["orphaned"], [a1])
        self.assertEqual(self.store.get_approval_v4(a2)["state"], "pending")


class TestExpireStale(_Base):
    def test_expire_past_deadline_terminal_skip(self):  # Req: F364
        aid = self.make(timeout_ms=60000)["id"]
        done = self.make(timeout_ms=60000)["id"]
        self.appr.cancel(ROOT, "root", done, 1, "cx")
        self.now = NOW + 70000
        out = self.wf.sweep()
        self.assertEqual(out["expired"], [aid])
        row = self.store.get_approval_v4(aid)
        self.assertEqual((row["state"], row["resolved_at_ms"] is not None),
                         ("expired", True))
        self.assertEqual(len([m for m in self.msgs()
                              if "expired" in m["body"]]), 1)
        out = self.wf.sweep()  # 终态无出边
        self.assertEqual(out["expired"], [])

    def test_expire_sibling_then_second_primary_skips(self):  # Req: F364
        t1, t2 = self.task(ROOT), self.task(ROOT)
        a1 = self.make(task=t1, timeout_ms=60000)["id"]
        a2 = self.make(task=t2, timeout_ms=60000)["id"]
        self.now = NOW + 70000
        out = self.wf.sweep()
        first, second = sorted([a1, a2])  # (deadline,id) 升序决出 primary
        self.assertEqual(out["expired"], [first])
        self.assertEqual(self.store.get_approval_v4(first)["state"],
                         "expired")
        self.assertEqual(self.store.get_approval_v4(second)["state"],
                         "expired_sibling")  # 同 principal 连带
        self._no_op(SYSTEM, "approval_expire", f"approval-expire-{second}")
        body = [m for m in self.msgs()
                if m["body"].startswith(f"[agora] approval {a2} ")][-1]
        self.assertEqual(body["to_principal_id"], ROOT)

    def test_stale_full_predicates_marker_exactly_once(self):  # Req: F364
        aid = self.make(timeout_ms=400000)["id"]
        self.now = NOW + 200000  # created+180s<=now、deadline 未到
        out = self.wf.sweep()
        self.assertEqual(out["stale_nagged"], [aid])
        row = self.store.get_approval_v4(aid)
        self.assertEqual(row["metadata"]["stale_nagged_at_ms"], self.now)
        self.assertEqual(row["state"], "pending")  # nag 不迁移
        nag = [m for m in self.msgs()
               if m["body"].startswith(f"[agora] approval {aid} stale")]
        self.assertEqual(len(nag), 1)
        self.assertEqual(nag[0]["to_principal_id"], ROOT)  # 给 task owner
        self.assertEqual(nag[0]["channel"], "task")
        out = self.wf.sweep()  # marker 持久：恰一
        self.assertEqual(out["stale_nagged"], [])
        row = self.reopen().get_approval_v4(aid)  # reopen 后 marker 在案
        self.assertEqual(row["metadata"]["stale_nagged_at_ms"], self.now)

    def test_stale_predicates_negative_each(self):  # Req: F364
        young = self.make(timeout_ms=400000)["id"]
        self.now = NOW + 100000  # created+180s > now
        self.assertEqual(self.wf.sweep()["stale_nagged"], [])
        marked = self.make(timeout_ms=400000)["id"]
        row = self.store.get_approval_v4(marked)
        with self.store.uow():
            self.store.put_approval_v4({
                **row, "metadata": {"stale_nagged_at_ms": NOW},
                "version": 0})
        self.put_task("ag-xb", owner=DISP2)
        no_owner = self.make(task="ag-xb", timeout_ms=400000)["id"]
        with self.store.uow():  # owner 清空
            t = self.store.get_task_v4("ag-xb")
            self.store.put_task_v4({**t, "owner_principal_id": "",
                                    "version": 0})
        self.now = NOW + 200000
        out = self.wf.sweep()
        self.assertNotIn(marked, out["stale_nagged"])  # marker 在→跳过
        self.assertNotIn(no_owner, out["stale_nagged"])  # owner 空→跳过
        self.assertEqual(out["stale_nagged"], [young])  # 龄阈已达→nag

    def test_expiry_before_stale_no_double_fire(self):  # Req: F364
        aid = self.make(timeout_ms=60000)["id"]
        self.now = NOW + 200000  # 已过期（stale 谓词 deadline>now 不成立）
        out = self.wf.sweep()
        self.assertEqual(out["expired"], [aid])
        self.assertEqual(out["stale_nagged"], [])  # 同轮不双拍
        self.assertNotIn("stale_nagged_at_ms",
                         self.store.get_approval_v4(aid)["metadata"])


class TestOutbox(_Base):
    def test_filter_exact_tombstone_timer_channel_wake(self):  # Req: F364
        mid = self.put_msg("msg-ok")["id"]
        dead = self.put_msg("msg-dead")["id"]
        with self.store.uow():
            self.store.put_message_tombstone_v4(dead, NOW + 1)
        self.put_msg("msg-timer", kind="timer")  # Timer 零混入
        self.put_msg("msg-direct", channel="direct")
        self.put_msg("msg-quiet", wake=False)
        out = self.wf.sweep()
        self.assertEqual(out["woken"], [mid])
        self.assertIsNotNone(self.op(SYSTEM, "approval_wake",
                                     f"approval-wake-{mid}"))
        for other in ("msg-dead", "msg-timer", "msg-direct", "msg-quiet"):
            self._no_op(SYSTEM, "approval_wake", f"approval-wake-{other}")
        self.assertEqual(len(self.sessions.injected), 1)

    def test_probe_first_no_reinject(self):  # Req: F364
        mid = self.put_msg("msg-p1")["id"]
        canonical = json.dumps({"payload": {"message_id": mid},
                                "expected_version": None},
                               sort_keys=True, separators=(",", ":"))
        with self.store.uow():
            self.store.put_operation(OperationRecord(
                principal_id=SYSTEM, action="approval_wake",
                operation_id=f"approval-wake-{mid}", payload=canonical,
                result={"message_id": mid, "to_principal": ROOT,
                        "outcome": "woken"}, version=0, created_at_ms=NOW))
        out = self.wf.sweep()
        self.assertEqual(out["woken"], [mid])  # probe 命中即记账回放
        self.assertEqual(self.sessions.injected, [])  # 零重 inject
        rec = self.op(SYSTEM, "approval_wake", f"approval-wake-{mid}")
        self.assertEqual(rec.result["outcome"], "woken")

    def test_wake_success_no_session_and_recoverable(self):  # Req: F364
        mid = self.put_msg("msg-s1")["id"]
        out = self.wf.sweep()
        self.assertEqual(out["woken"], [mid])
        self.assertEqual(self.sessions.injected,
                         [("ses-root",
                           self.store.get_message_v4(mid)["body"])])
        rec = self.op(SYSTEM, "approval_wake", f"approval-wake-{mid}")
        self.assertEqual(rec.result,
                         {"message_id": mid, "to_principal": ROOT,
                          "outcome": "woken"})
        self.identity.sessions.clear()  # 无绑定→no_session 记账
        mid2 = self.put_msg("msg-s2", to=DISP)["id"]
        out = self.wf.sweep()
        self.assertIn(mid2, out["woken"])
        rec2 = self.op(SYSTEM, "approval_wake", f"approval-wake-{mid2}")
        self.assertEqual(rec2.result["outcome"], "no_session")
        mid3 = self.put_msg("msg-s3", to=DISP)["id"]  # 绑定不 alive
        self.identity.sessions[DISP] = "ses-d"
        self.sessions.alive_map["ses-d"] = False
        out = self.wf.sweep()
        self.assertEqual(out["wake_pending"], [mid3])
        self._no_op(SYSTEM, "approval_wake", f"approval-wake-{mid3}")
        self.sessions.alive_map["ses-d"] = True
        out = self.wf.sweep()
        self.assertIn(mid3, out["woken"])  # 恢复轮投递记账

    def test_no_config_keeps_all_pending(self):  # Req: F364
        wf = ApprovalWorkflow(self.store, self.ops, self.appr,
                              identity=None, sessions=None,
                              clock=lambda: self.now)
        mid = self.put_msg("msg-n1")["id"]
        out = wf.sweep()
        self.assertEqual(out["wake_pending"], [mid])
        self._no_op(SYSTEM, "approval_wake", f"approval-wake-{mid}")

    def test_crash_wake_before_record_at_least_once(self):  # Req: F364
        mid = self.put_msg("msg-c1")["id"]
        orig = self.store.put_operation
        calls = {"n": 0}

        def once_fail(rec):
            calls["n"] += 1
            if calls["n"] == 1:  # wake 已 inject、记账前崩溃
                raise RuntimeError("crash before record")
            return orig(rec)

        self.store.put_operation = once_fail
        try:
            with self.assertRaises(RuntimeError):
                self.wf.sweep()
        finally:
            self.store.put_operation = orig
        self.assertEqual(len(self.sessions.injected), 1)  # at-least-once
        self._no_op(SYSTEM, "approval_wake", f"approval-wake-{mid}")
        out = self.wf.sweep()
        self.assertEqual(out["woken"], [mid])
        self.assertEqual(len(self.sessions.injected), 2)  # 重试再 inject
        self.assertEqual(len([m for m in self.store.messages_v4_all()
                              if m["id"] == mid]), 1)  # 消息恰一不重建


class TestSweepShape(_Base):
    def test_empty_store_zero_everything(self):  # Req: F364
        out = self.wf.sweep()
        for key in ("resumed", "requeued", "expired", "orphaned", "cascade",
                    "stale_nagged", "woken", "wake_pending", "manual_review"):
            self.assertEqual(out[key], [])

    def test_six_phases_one_pass(self):  # Req: F364
        resumed = self.put_ap("ap-" + "b" * 16, task=self.tid,
                              requester=ROOT, state="resolving",
                              attempted_decision="approved")["id"]
        requeued = self.put_ap("ap-" + "c" * 16, task=self.tid,
                               requester=ROOT, state="resolving",
                               deadline=NOW + 400000,
                               created_at_ms=NOW + 100000)["id"]  # 未到龄
        orphan = self.put_ap("ap-" + "d" * 16, task="ag-gone")["id"]
        expired = self.make(task=self.task(ROOT, assignee=WORK),
                            actor=WORK, role="worker",
                            timeout_ms=60000)["id"]
        stale = self.make(task=self.task(DISP), actor=DISP,
                          role="dispatcher", timeout_ms=400000)["id"]
        msg = self.put_msg("msg-z1")["id"]
        self.now = NOW + 200000
        out = self.wf.sweep()
        self.assertEqual(out["resumed"], [resumed])
        self.assertEqual(out["requeued"], [requeued])
        self.assertEqual(out["orphaned"], [orphan])
        self.assertEqual(out["expired"], [expired])
        self.assertEqual(out["stale_nagged"], [stale])
        self.assertIn(msg, out["woken"])  # outbox 唤醒全部 approval 消息
        # expire 先于 cascade：expire 折叠的 marker 同轮被 continue 收口
        p1 = self.make(task=self.task(ROOT), timeout_ms=60000)["id"]
        self.put_task("ag-s1")
        s1 = self.put_ap("ap-" + "e" * 16, task="ag-s1", requester=ROOT,
                         deadline=NOW + 400000)["id"]
        self.now = NOW + 300000
        out = self.wf.sweep()
        self.assertEqual(out["expired"], [p1])
        self.assertEqual(self.store.get_approval_v4(s1)["state"],
                         "expired_sibling")  # expire UoW 内首连带
        self.assertFalse(self.store.get_approval_v4(p1)[
            "metadata"]["cascade_pending"])


if __name__ == "__main__":
    unittest.main()
