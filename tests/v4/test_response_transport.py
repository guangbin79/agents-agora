"""Req: F359 — P2B message.create response 触发传输语义测试。

P2BHttpV4 可选注入 response：message.create 先完成 MailboxService.create
（operation/UoW 已结束）再以稳定 operation_id=response-<message_id> 驱动
ResponseWorkflow——响应形状不变；peer/staff skipped 零 run；Recoverable/
Unrecoverable 吞为成功（inbox 已提交是成功真源），outbox/run 状态经
workflow.get/list 观察；同 message.create op 重放经 mailbox probe＋
response 去重零重复 outbox；未注入 response 行为不变；run 可读。
"""
import json
import unittest

from agorad.access.completion_gate import CompletionGate
from agorad.application.identity import IdentityService
from agorad.application.review import ReviewService
from agorad.application.task import TaskService
from agorad.application.workflow import WorkflowService
from agorad.gitstore import OperationRecord
from agorad.model import TaskCreateSpec
from agorad.transport.http_v4 import P2BHttpV4, make_test_server
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.registry import WorkflowRegistry
from agorad.workflows.response import ResponseWorkflow
from tests.v4.test_completion_workflow import FakeGitx, FakeHost
from tests.v4.test_message_transport import _HttpBase

NOW = 1_700_000_000_000
HEAD = "a" * 40
HEAD2 = "b" * 40
BASE = "c" * 40


class _Sessions:
    """alive/inject 双面探活桩（F344 wake_session 鸭子面）。"""

    def __init__(self, alive=()):
        self.alive_set = set(alive)
        self.injected = []

    def alive(self, session_id):
        return session_id in self.alive_set

    def inject(self, session_id, text):
        self.injected.append((session_id, text))


class _P2BHttpBase(_HttpBase):
    """message 面夹具（三方持牌＋同仓三 worker/task）上换装 P2BHttpV4
    （completion/review/response 全栈注入；tsvc 重挂 completion）。"""

    def setUp(self):
        super().setUp()
        self.sessions = _Sessions(alive={"ses-md", "ses-md2", "ses-w1",
                                         "ses-w2", "ses-w3"})
        self.svc = IdentityService(self.store, self.ops,
                                   home=self.home.path, clock=lambda: self.now,
                                   sessions=self.sessions)
        self.review = ReviewService(self.store, self.ops)
        self.gitx, self.host = FakeGitx(), FakeHost()
        gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                              host=self.host)
        self.registry = WorkflowRegistry(self.store)
        self.completion = CompletionWorkflow(self.registry, self.ops,
                                             self.review, gate)
        self.tsvc = TaskService(self.store, self.ops,
                                completion=self.completion,
                                gate_state=gate.in_gate)
        self.wfs = WorkflowService(self.store)
        self.response = ResponseWorkflow(self.registry, self.ops,
                                         identity=self.svc,
                                         sessions=self.sessions)
        self.app = P2BHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                             self.completion, self.wfs, store=self.store,
                             home=self.home.path, response=self.response)
        self.server = make_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def oob_task(self, op="op-oob", sid="ses-w1"):
        """out_of_band 交付 running 任务（review_policy 缺省 verify_only）。"""
        pid = self.repos[sid][0]
        t = self.tsvc.create(self.d_pid, "dispatcher", TaskCreateSpec(
            goal="g", execution={"project_dir": "/repo/shared"},
            delivery={"deliverable": "out_of_band"}), op)
        self.tsvc.assign_for_dispatch(t.id, pid, t.version)
        self.tsvc.start(pid, "worker", t.id, t.version + 1, op + "-s")
        return t

    def ext_task(self, tid="ag-ext", commit=HEAD, awaiting=True):
        """external done 驻留直置＋dispatch build_env 权威记录（env_base
        读取面）。awaiting=True 写 awaiting_external（交付确认面）；
        False 仅 external 分支驻留（reverify 重排面——drive 落
        awaiting）。"""
        with self.store.uow():
            delivery = {"deliverable": "external_branch"}
            if awaiting:
                delivery.update({"status": "awaiting_external",
                                 "commit": commit, "handoff_at": NOW})
            self.store.put_task_v4({
                "id": tid, "version": 0, "state": "done", "title": "t",
                "goal": "g", "owner_principal_id": self.d_pid,
                "assignee_principal_id": self.repos["ses-w1"][0],
                "review_policy": {"mode": "verify_only",
                                  "policy_version": 1},
                "delivery": delivery,
                "completion_result": {"kind": "commit", "sha": commit},
                "created_at_ms": NOW, "updated_at_ms": NOW, "after": []})
            self.store.put_workflow_run({
                "id": f"wr-disp-{tid}", "name": "dispatch",
                "workflow_version": 1, "version": 0, "state": "succeeded",
                "step": "start", "attempt": 1, "task_id": tid,
                "created_at_ms": NOW, "updated_at_ms": NOW})
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr-disp-{tid}-start-1-1", payload="{}",
                result={"params": {},
                        "result": {"env": f"/envs/{tid}-env",
                                   "base": BASE}},
                created_at_ms=NOW))
        return self.store.get_task_v4(tid)["version"]

    def response_runs(self, mid):
        return [r for r in self.store.workflow_runs_all()
                if r["name"] == "response" and r["task_id"] == mid]

    def op_paths(self):
        from tests import v3_harness as harness
        obs = harness.GitJournalObserver(self.home.state)
        return sorted(p for p in obs.paths()
                      if p.startswith("objects/v4-operations/"))


class TestResponseTrigger(_P2BHttpBase):
    def test_task_message_triggers_response_run(self):  # Req: F359
        t = self._task_of["ses-w1"]
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "progress", "task_id": t.id},
                               token=tok, session=sid,
                               operation_id="op-resp1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        m = env["result"]  # message.create 响应形状不变
        self.assertEqual((m["channel"], m["to_principal_id"], m["wake"]),
                         ("task", self.d_pid, True))
        rows = self.response_runs(m["id"])
        self.assertEqual(len(rows), 1)
        rid = rows[0]["id"]
        self.assertEqual(rows[0]["state"], "succeeded")
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "response_effect", f"{rid}-start-1-0"))
        st, env = self._action("workflow", "get", {"run_id": rid},
                               token=self.root_token)
        self.assertEqual((st, env["ok"], env["result"]["name"],
                          env["result"]["state"]),
                         (200, True, "response", "succeeded"), env)
        st, env = self._action("workflow", "list", {"name": "response"},
                               token=self.root_token)
        self.assertIn(rid, [r["id"] for r in env["result"]["items"]])
        self.assertEqual(self.sessions.injected[0][0], "ses-md")  # 真唤醒

    def test_peer_message_skipped_zero_run(self):  # Req: F359
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("message", "create",
                               {"channel": "peer", "kind": "note",
                                "body": "claim", "tag": "claim"},
                               token=tok, session=sid,
                               operation_id="op-peer1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual(self.response_runs(env["result"]["id"]), [])

    def test_recoverable_swallowed_inbox_success(self):  # Req: F359
        self.sessions.alive_set.discard("ses-md")  # 绑定在但不 alive
        st, env = self._action("message", "create",
                               {"channel": "direct", "kind": "note",
                                "body": "wake-fail",
                                "to_principal_id": self.d_pid},
                               token=self.root_token,
                               operation_id="op-rec1")
        self.assertEqual((st, env["ok"]), (200, True), env)  # inbox 成功
        rows = self.response_runs(env["result"]["id"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "waiting")  # outbox pending
        st, env = self._action("workflow", "get",
                               {"run_id": rows[0]["id"]},
                               token=self.root_token)
        self.assertEqual(env["result"]["state"], "waiting")
        self.assertEqual(self.sessions.injected, [])  # 零投递

    def test_unrecoverable_swallowed_api_error_not(self):  # Req: F359
        class _Raising:  # respond 注入鸭子面：异常直穿 transport 闸
            def __init__(self, exc):
                self.exc = exc
            def respond(self, message_id, operation_id):
                raise self.exc
        from agorad.access.effect_runner import UnrecoverableEffectError
        from agorad.api import ApiError
        raw = {"request_id": "rq-u1", "operation_id": "op-unrec1",
               "params": {"channel": "direct", "kind": "note",
                          "body": "dead", "to_principal_id": self.d_pid}}
        app2 = P2BHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                         self.completion, self.wfs, store=self.store,
                         home=self.home.path,
                         response=_Raising(UnrecoverableEffectError(
                             "permanent", code="state_conflict")))
        st, env = app2.handle("message", "create", dict(raw),
                              token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True), env)  # inbox 仍成功
        self.assertEqual(env["result"]["channel"], "direct")  # 原结果
        app3 = P2BHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                         self.completion, self.wfs, store=self.store,
                         home=self.home.path,
                         response=_Raising(ApiError(
                             code="state_conflict", message="no")))
        st, env = app3.handle("message", "create", dict(raw),
                              token=self.root_token)
        self.assertEqual((st, env["error"]["code"]),
                         (409, "state_conflict"))  # ApiError 不裸吞
        app4 = P2BHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                         self.completion, self.wfs, store=self.store,
                         home=self.home.path,
                         response=_Raising(RuntimeError("boom")))
        st, env = app4.handle("message", "create", dict(raw),
                              token=self.root_token)
        self.assertEqual((st, env["error"]["code"]), (500, "internal"))

    def test_no_response_injection_unchanged(self):  # Req: F359
        app3 = P2BHttpV4(self.svc, self.tsvc, self.mbox, self.review,
                         self.completion, self.wfs, store=self.store,
                         home=self.home.path, response=None)
        st, env = app3.handle(
            "message", "create",
            {"request_id": "rq-n1", "operation_id": "op-none1",
             "params": {"channel": "direct", "kind": "note",
                        "body": "quiet", "to_principal_id": self.d_pid}},
            token=self.root_token)
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual(self.response_runs(env["result"]["id"]), [])

    def test_same_op_replay_zero_duplicate_outbox(self):  # Req: F359
        raw = {"request_id": "rq-r1", "operation_id": "op-dup",
               "params": {"channel": "direct", "kind": "note",
                          "body": "hi", "to_principal_id": self.d_pid}}
        st1, env1 = self.app.handle("message", "create", raw,
                                    token=self.root_token)
        self.assertEqual((st1, env1["ok"]), (200, True), env1)
        paths1 = self.op_paths()
        st2, env2 = self.app.handle("message", "create", raw,
                                    token=self.root_token)
        self.assertEqual(env2, env1)  # mailbox probe＋response 去重
        mid = env1["result"]["id"]
        self.assertEqual(len(self.response_runs(mid)), 1)
        self.assertEqual(self.op_paths(), paths1)  # 零重复 outbox/零新账

    def test_concurrent_same_op_single_run(self):  # Req: F359 并发去重窗
        import threading
        raw = {"request_id": "rq-cc", "operation_id": "op-conc",
               "params": {"channel": "direct", "kind": "note",
                          "body": "race", "to_principal_id": self.d_pid}}
        barrier = threading.Barrier(2)
        results = []

        def go():
            barrier.wait()
            results.append(self.app.handle("message", "create", dict(raw),
                                           token=self.root_token))

        ts = [threading.Thread(target=go) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual([st for st, _ in results], [200, 200])
        mids = {env["result"]["id"] for _, env in results}
        self.assertEqual(len(mids), 1)  # mailbox 去重同 id
        self.assertEqual(len(self.response_runs(mids.pop())), 1)  # 恰一 run


class TestP2BTaskFace(_P2BHttpBase):
    def test_complete_wire_and_internal_system_call(self):  # Req: F359
        t = self.oob_task()
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action(
            "task", "complete",
            {"task_id": t.id, "expected_version": 3,
             "result": {"kind": "out_of_band", "reference": "ticket-42"}},
            token=tok, session=sid, operation_id="op-cmp1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        wire = json.loads(json.dumps(env["result"]))  # JSON 可序列化
        self.assertEqual(wire["task"]["state"], "closed")  # 枚举转值
        self.assertEqual(wire["run"]["name"], "completion")
        self.assertEqual(wire["run"]["state"], "succeeded")
        self.assertEqual(wire["outcome"],
                         {"outcome": "delivered", "notify": "sent"})
        # Completion 内部 verify_only 调用回归：principal 恒 system-agorad
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "review_not_required",
            f"review-not-required_{t.id}"))

    def test_deliver_reverify_wait_wire(self):  # Req: F359
        ev = self.ext_task(awaiting=False)
        st, env = self._action("task", "reverify",
                               {"task_id": "ag-ext",
                                "expected_version": ev},
                               token=self.root_token,
                               operation_id="op-rv1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        wire = json.loads(json.dumps(env["result"]))
        self.assertEqual((wire["task"]["state"],
                          wire["task"]["delivery"]["status"],
                          wire["run"]["state"]),
                         ("done", "awaiting_external", "succeeded"))
        self.assertEqual(wire["outcome"]["outcome"], "awaiting_external")
        ev = wire["task"]["version"]
        st, env = self._action("task", "deliver",
                               {"task_id": "ag-ext",
                                "expected_version": ev,
                                "outcome": "delivered", "commit": HEAD2},
                               token=self.root_token,
                               request_id="rq-409",
                               operation_id="op-dl0")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "state_conflict"))  # stale handoff
        self.assertEqual(self.store.get_task_v4("ag-ext")["state"], "done")
        st, env = self._action("task", "deliver",
                               {"task_id": "ag-ext",
                                "expected_version": ev,
                                "outcome": "delivered", "commit": HEAD},
                               token=self.root_token,
                               operation_id="op-dl1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual(env["result"]["state"], "closed")  # 两跳单写
        # wait＝running 任务面：worker foreign 403、root 登记/清除 wire
        t = self.oob_task()
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("task", "wait",
                               {"task_id": t.id,
                                "expected_version": 3, "wait_on": None},
                               token=tok3, session=sid3,
                               request_id="rq-w403",
                               operation_id="op-w1")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # worker 非 owner
        st, env = self._action("task", "wait",
                               {"task_id": t.id,
                                "expected_version": 3, "wait_on": None},
                               token=self.root_token,
                               operation_id="op-w2")
        self.assertEqual((st, env["ok"], env["result"]["resolved"]),
                         (200, True, False), env)
        self.assertEqual(env["result"]["task"]["state"], "running")
        # nudge/escalate 纯 dict 原样（派任任务：assignee 在场非终态）
        tid = self._task_of["ses-w1"].id
        st, env = self._action("task", "nudge", {"task_id": tid},
                               token=self.root_token,
                               operation_id="op-nd1")
        self.assertEqual(env["result"],
                         {"nudged": True,
                          "to": self.repos["ses-w1"][0]}, env)
        st, env = self._action("task", "escalate", {"task_id": tid},
                               token=self.root_token,
                               operation_id="op-es1")
        self.assertEqual(env["result"], {"escalated": True,
                                         "to": self.d_pid}, env)


if __name__ == "__main__":
    unittest.main()
