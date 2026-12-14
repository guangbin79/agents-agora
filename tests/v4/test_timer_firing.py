"""Req: F362 — P2C-2 Timer firing/overdue 投影/崩溃对账测试（TDD 先红后绿）。

钉死：UoW1（timer_fire）firing＋timer 消息＋receipt 定形同事务、canonical
恒 {"timer_id"}；资格不符/todo/done/blocked/缺 assignee/task terminal 零
写零 operation、窗内漂移回滚零账、cancel/fire 双向竞态；wake 成功→fired、
no_session 可 fired、缺配置/Recoverable 保持 firing 不计 progress、持续失
败不回 pending；四崩溃窗各恢复一次（消息恰一条、wake 至少 at-least-once
至多不重复建消息）；clock 回拨不重发、前跳恰一次；firing＋记录缺→
requeue（op id 带 version）回 pending、firing＋记录在案→重试 wake 再
finish；ResponseWorkflow 对 timer 消息 skipped；terminal task auto-cancel
幂等（blocked 不取消）；scan 每批≤32 三相不饿死、catch_up 无进展停＋8 轮
上限＋跨轮 skip 集；overdue_rows 最僵在前不受 skip 集影响；next_wait 防忙等。
"""
import json
import unittest

from agorad.access.effect_runner import RecoverableEffectError
from agorad.api import ApiError
from agorad.application.identity import IdentityService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.application.timer import TimerService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec, WorkflowName
from agorad.workflows.registry import SYSTEM_PRINCIPAL, WorkflowRegistry
from agorad.workflows.response import ResponseWorkflow
from agorad.workflows.timer import TimerWorkflow
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, WORK = "pr-root", "pr-d1", "pr-w1"
FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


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


def _timer_dict(tid="tm-x", task_id="ag-9", state="pending", **kw):
    d = {"id": tid, "task_id": task_id, "target_role": "worker",
         "due_at_ms": NOW - 1000, "state": state, "version": 0,
         "create_operation_id": "op-z", "created_by_principal_id": ROOT,
         "body": "remind", "created_at_ms": NOW, "updated_at_ms": NOW,
         "fired_at_ms": None, "cancelled_at_ms": None}
    d.update(kw)
    return d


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
        self.timer = TimerService(self.store, self.ops, tasks=self.tasks,
                                  clock=lambda: self.now)
        self.sessions = FakeSessions()
        self.identity = IdentityService(self.store, self.ops,
                                        home=self.home.path,
                                        clock=lambda: self.now)
        self.wf = TimerWorkflow(self.store, self.ops,
                                identity=self.identity,
                                sessions=self.sessions,
                                clock=lambda: self.now)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (WORK, "worker")):
                self.store.put_principal(pid, role)
        self._n = 0

    def bind(self, pid, sid, active=True):
        cur = self.store.get_session_binding(pid)
        with self.store.uow():
            self.store.put_session_binding(
                pid, sid, (cur["version"] + 1) if cur else 1, active=active)

    def make_task(self, owner=ROOT, assignee=WORK):
        self._n += 1
        t = self.tasks.create(owner, "root",
                              TaskCreateSpec(goal="g", execution={}),
                              f"op-t{self._n}")
        if assignee:
            t = self.tasks.assign_for_dispatch(t.id, assignee, t.version)
        return t.id

    def make(self, task, target="worker", due_at_ms=None, body="remind"):
        self._n += 1
        due = self.now - 1000 if due_at_ms is None else due_at_ms
        return self.timer.create(ROOT, "root", task, target, after_ms=None,
                                 due_at_ms=due, body=body,
                                 operation_id=f"op-tm{self._n}")

    def put_task(self, tid, state="dispatched", owner=ROOT, assignee=WORK):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": owner, "version": 0,
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        if assignee:
            d["assignee_principal_id"] = assignee
        with self.store.uow():
            self.store.put_task_v4(d)
        return tid

    def put_timer(self, tid, task_id, state="pending", **kw):
        d = _timer_dict(tid=tid, task_id=task_id, state=state, **kw)
        with self.store.uow():
            return self.store.put_timer_v4(d)

    def timer_msgs(self):
        return [m for m in self.store.messages_v4_all()
                if m["kind"] == "timer"]

    def op(self, action, ident):
        return self.store.get_operation(SYSTEM_PRINCIPAL, action, ident)

    def fire_op(self, tid):
        return self.op("timer_fire", f"timer-fire-{tid}")

    def finish_op(self, tid):
        return self.op("timer_finish", f"timer-finished-{tid}")

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _drift_after_precheck(self, attr, row_mut):
        """预读后第 2 读（＝mutate 权威读）注入漂移，模拟窗内并发落账。"""
        orig = getattr(self.store, attr)
        calls = {"n": 0}

        def flaky(key):
            row = orig(key)
            calls["n"] += 1
            if calls["n"] == 2 and row is not None:
                row = row_mut(row)
            return row

        setattr(self.store, attr, flaky)
        self.addCleanup(setattr, self.store, attr, orig)


class TestFireUow1(_Base):
    def test_worker_target_uow1_message_receipt(self):  # Req: F362
        task = self.make_task()  # dispatched + assignee WORK
        t = self.make(task)
        out = self.wf.fire_one(t["id"])
        self.assertEqual(out["wake"], "no_session")  # 离线＝已尽力投递
        self.assertEqual(out["state"], "fired")
        timer = self.store.get_timer_v4(t["id"])
        self.assertEqual(
            (timer["state"], timer["version"], timer["fired_at_ms"]),
            ("fired", 3, self.now))
        rec = self.fire_op(t["id"])
        self.assertEqual(
            json.loads(rec.payload),
            {"expected_version": None, "payload": {"timer_id": t["id"]}})
        self.assertEqual(sorted(rec.result),
                         ["due_at_ms", "message_id", "timer_id",
                          "to_principal"])  # receipt 定形
        self.assertEqual((rec.result["to_principal"],
                          rec.result["due_at_ms"]),
                         (WORK, self.now - 1000))
        self.assertEqual(len(self.timer_msgs()), 1)  # 恰一条事件通知
        m = self.timer_msgs()[0]
        self.assertEqual(
            (m["channel"], m["kind"], m["from_principal_id"],
             m["to_principal_id"], m["task_id"], m["wake"], m["tag"],
             m["repo"]),
            ("task", "timer", SYSTEM_PRINCIPAL, WORK, task, True, None,
             None))
        self.assertRegex(m["id"], r"^msg-[0-9a-f]{12}$")
        self.assertEqual(m["body"].splitlines()[0],
                         f"[agora] timer {t['id']}")  # body 首行
        self.assertIn("remind", m["body"])  # ＋原 body
        fin = self.finish_op(t["id"])
        self.assertEqual(
            (json.loads(fin.payload), fin.result["state"]),
            ({"expected_version": None, "payload": {"timer_id": t["id"]}},
             "fired"))

    def test_dispatcher_target_owner_receives(self):  # Req: F362
        task = self.make_task(owner=DISP, assignee=None)  # todo + owner DISP
        t = self.make(task, target="dispatcher")
        self.bind(DISP, "s-d")
        out = self.wf.fire_one(t["id"])  # dispatcher target 非终态即可
        self.assertEqual((out["state"], out["to_principal"], out["wake"]),
                         ("fired", DISP, "woken"))
        self.assertEqual([s for s, _ in self.sessions.injected], ["s-d"])

    def test_ineligible_zero_write_zero_operation(self):  # Req: F362
        cases = [("todo", None), ("done", "pr-w1"), ("blocked", "pr-w1"),
                 ("merged", "pr-w1"), ("cancelled", "pr-w1"),
                 ("closed", "pr-w1")]
        for i, (state, assignee) in enumerate(cases):
            task = self.put_task(f"ag-{state}", state=state,
                                 assignee=assignee)
            self.put_timer(f"tm-{i:04x}", task)  # 裸种 pending（绕服务闸）
            with self.subTest(state=state):
                out = self.wf.fire_one(f"tm-{i:04x}")
                self.assertEqual(out, {"timer_id": f"tm-{i:04x}",
                                       "skipped": True, "reason": "gate"})
                self.assertIsNone(self.fire_op(f"tm-{i:04x}"))  # 零 operation
        task = self.make_task()  # dispatched 但缺 assignee
        row = self.store.get_task_v4(task)
        row.pop("assignee_principal_id")  # store 契约：键缺席＝无 assignee
        row["version"] = 0
        with self.store.uow():
            self.store.put_task_v4(row)
        t = self.make(task)
        self.assertEqual(self.wf.fire_one(t["id"])["reason"], "gate")
        self.assertEqual(self.timer_msgs(), [])  # 全程零写
        self.assertTrue(all(r["state"] == "pending"
                            for r in self.store.timers_v4_all()))
        self.assertEqual(len(self.wf.overdue_rows()), 7)  # 仍 overdue
        self.put_task("ag-noown", state="todo", owner="")  # dispatcher 面
        self.put_timer("tm-n0own", "ag-noown", target_role="dispatcher")
        self.assertEqual(  # 缺 owner 同 gate（谓词与 worker 同构）
            self.wf.fire_one("tm-n0own")["reason"], "gate")
        self.assertIsNone(self.fire_op("tm-n0own"))

    def test_uow1_drift_and_cancel_race(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self._drift_after_precheck(  # task 漂移 terminal
            "get_task_v4", lambda r: dict(r, state="cancelled"))
        out = self.wf.fire_one(t["id"])
        self.assertEqual(out, {"timer_id": t["id"], "skipped": True,
                               "reason": "drift"})  # UoW 回滚零账
        self.assertIsNone(self.fire_op(t["id"]))
        self.assertEqual((self.timer_msgs(),
                          self.store.get_timer_v4(t["id"])["state"]),
                         ([], "pending"))
        task2 = self.make_task()
        t2 = self.make(task2)
        self._drift_after_precheck(  # timer 漂移＝cancel 先提交→fire skip
            "get_timer_v4", lambda r: dict(r, state="cancelled", version=2))
        self.assertEqual(self.wf.fire_one(t2["id"])["reason"], "drift")
        self.assertIsNone(self.fire_op(t2["id"]))
        self.assertEqual(self.timer_msgs(), [])
        self.bind(WORK, "s-w")
        self.wf.fire_one(t2["id"])  # fire 先提交→firing
        self._code(lambda: self.timer.cancel(ROOT, "root", t2["id"], 1,
                                             "ucx"), "state_conflict")
        self.assertEqual((len(self.timer_msgs()),
                          self.store.get_timer_v4(t2["id"])["state"]),
                         (1, "fired"))  # 用户 cancel 被拒不受影响

    def test_response_workflow_skips_timer_message(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.bind(WORK, "s-w")
        self.wf.fire_one(t["id"])
        mid = self.timer_msgs()[0]["id"]
        wf = ResponseWorkflow(
            WorkflowRegistry(self.store, clock=lambda: self.now), self.ops,
            identity=self.identity, sessions=self.sessions,
            clock=lambda: self.now)
        self.assertEqual(wf.respond(mid, "op-r"),
                         {"skipped": True, "message_id": mid})  # 防双投递
        self.assertEqual([r for r in self.store.workflow_runs_all()
                          if r["name"] == WorkflowName.RESPONSE.value], [])
        self.assertEqual(len(self.sessions.injected), 1)  # 仅 timer wake


class TestWakeFinish(_Base):
    def test_recoverable_then_scan_recovers_follows_receipt(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        out = self.wf.fire_one(t["id"])
        self.assertEqual((out["state"], out["wake"]),
                         ("firing", "recoverable"))
        self.assertIsNotNone(self.fire_op(t["id"]))  # UoW1 已提交
        self.assertEqual(len(self.timer_msgs()), 1)  # 消息在案
        self.assertIsNone(self.finish_op(t["id"]))  # 未 finish
        self.assertEqual(self.sessions.injected, [])  # 未 inject
        row = self.store.get_task_v4(task)  # 触发后换号：跟随 receipt
        row.pop("assignee_principal_id")
        row["version"] = 0
        with self.store.uow():
            self.store.put_task_v4(row)
        self.sessions.alive_map["s-dead"] = True  # 复活后恢复
        res = self.wf.catch_up()
        self.assertEqual(res["fired"], [t["id"]])  # 恢复＝新 fired
        self.assertEqual(len(self.sessions.injected), 1)  # 重试 wake 恰一次
        self.assertIn(t["id"], self.sessions.injected[0][1])
        self.assertIn("remind", self.sessions.injected[0][1])
        self.assertEqual([s for s, _ in self.sessions.injected], ["s-dead"])
        self.assertEqual(self.store.get_timer_v4(t["id"])["version"], 3)
        self.wf.catch_up()  # 已终态：幂等零写
        self.assertEqual((len(self.sessions.injected),
                          self.store.get_timer_v4(t["id"])["version"]),
                         (1, 3))

    def test_wake_raw_fault_and_missing_message_stay_firing(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.bind(WORK, "s-1")
        self.sessions.inject = lambda sid, text: (_ for _ in ()).throw(
            RuntimeError("oc daemon connection refused"))  # 网关裸异常
        out = self.wf.fire_one(t["id"])
        self.assertEqual((out["state"], out["wake"]),
                         ("firing", "recoverable"))  # 不炸，保持 firing
        self.assertEqual(len(self.timer_msgs()), 1)
        self.sessions.inject = lambda sid, text: True  # 网关恢复
        self.assertEqual(self.wf.catch_up()["fired"], [t["id"]])
        task2 = self.make_task()
        t2 = self.make(task2)
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        self.wf.fire_one(t2["id"])  # firing＋记录在案
        orig = self.store.get_message_v4
        self.store.get_message_v4 = lambda mid: None  # 消息缺席（防御面）
        try:
            res = self.wf.catch_up()  # 不炸整轮 scan
        finally:
            self.store.get_message_v4 = orig
        self.assertEqual((res["fired"], res["wake_pending"]),
                         ([], [t2["id"]]))
        self.assertEqual(self.store.get_timer_v4(t2["id"])["state"],
                         "firing")
        self.sessions.alive_map["s-dead"] = True
        self.assertEqual(self.wf.catch_up()["fired"], [t2["id"]])  # 可恢复

    def test_no_session_and_missing_config(self):  # Req: F362
        task = self.make_task()  # WORK 无任何 binding
        t = self.make(task)
        out = self.wf.fire_one(t["id"])
        self.assertEqual((out["state"], out["wake"]),
                         ("fired", "no_session"))  # 已尽力投递可继续
        self.assertEqual(self.sessions.injected, [])
        self.assertEqual(self.finish_op(t["id"]).result["state"], "fired")
        task2 = self.make_task()
        t2 = self.make(task2)
        wf = TimerWorkflow(self.store, self.ops, clock=lambda: self.now)
        out2 = wf.fire_one(t2["id"])  # identity/sessions 未注入＝缺配置
        self.assertEqual((out2["state"], out2["wake"]),
                         ("firing", "no_config"))
        self.assertIsNotNone(self.fire_op(t2["id"]))
        for _ in range(3):
            res = wf.catch_up()  # 持续缺配置：保持 firing 不计 progress
            self.assertEqual((res["fired"], res["requeued"]), ([], []))
        self.assertEqual((self.store.get_timer_v4(t2["id"])["state"],
                          self.op("timer_requeue",
                                  f"timer-requeue-{t2['id']}-v2")),
                         ("firing", None))  # 消息已提交禁回 pending


class TestCrashWindows(_Base):
    def test_crash_before_uow1_rolls_back_zero_account(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            self.wf.fire_one(t["id"])  # UoW1 前回滚：timer/op/message 全弃
        self.injector.disarm("update-ref")
        self.assertEqual((self.store.get_timer_v4(t["id"])["state"],
                          self.fire_op(t["id"]), self.timer_msgs()),
                         ("pending", None, []))
        out = self.wf.catch_up()  # 恢复一次：完整重走
        self.assertEqual(out["fired"], [t["id"]])
        self.assertEqual((len(self.timer_msgs()),
                          self.store.get_timer_v4(t["id"])["state"]),
                         (1, "fired"))  # 消息恰一条

    def test_crash_between_wake_and_finish_recovers_once(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.bind(WORK, "s-1")
        real = self.sessions.inject

        def crash_after_inject(sid, text):
            real(sid, text)
            raise RecoverableEffectError("crash-after-inject")  # 崩溃窗

        self.sessions.inject = crash_after_inject
        out = self.wf.fire_one(t["id"])  # wake 后 UoW2 前崩溃
        self.assertEqual((out["state"], out["wake"]),
                         ("firing", "recoverable"))  # inject 已发生
        self.sessions.inject = real
        self.assertEqual((len(self.timer_msgs()),
                          self.store.get_timer_v4(t["id"])["state"]),
                         (1, "firing"))  # 消息恰一条不重建
        res = self.wf.catch_up()  # 恢复：重试 wake（at-least-once）再 finish
        self.assertEqual(res["fired"], [t["id"]])
        self.assertEqual((len(self.sessions.injected),
                          len(self.timer_msgs()),
                          self.store.get_timer_v4(t["id"])["state"]),
                         (2, 1, "fired"))  # 至多 at-least-once

    def test_uow2_failure_rolls_back_then_recovers(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        self.wf.fire_one(t["id"])  # UoW1 提交、wake 未决
        self.sessions.alive_map["s-dead"] = True
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            self.wf.catch_up()  # UoW2 失败：finish 回滚零账
        self.injector.disarm("update-ref")
        self.assertEqual((self.store.get_timer_v4(t["id"])["state"],
                          self.finish_op(t["id"])), ("firing", None))
        res = self.wf.catch_up()  # 再恢复一次
        self.assertEqual((res["fired"], len(self.timer_msgs()),
                          len(self.sessions.injected),
                          self.store.get_timer_v4(t["id"])["state"]),
                         ([t["id"]], 1, 2, "fired"))  # wake 重试计入

    def test_clock_rollback_no_refire_forward_fires_once(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.wf.fire_one(t["id"])
        self.assertEqual(len(self.timer_msgs()), 1)
        self.now -= 10 * 86_400_000  # 回拨：fired 不重发
        self.wf.scan()
        self.assertEqual(len(self.timer_msgs()), 1)
        task2 = self.make_task()
        t2 = self.make(task2, due_at_ms=NOW + 86_400_000)
        self.wf.scan()  # 未 due 不 fire
        self.assertEqual(len(self.timer_msgs()), 1)
        self.now += 12 * 86_400_000  # 前跳：恰一次（NOW-10d+12d 越 due）
        self.wf.scan()
        self.assertEqual(len(self.timer_msgs()), 2)
        self.now += 300 * 86_400_000
        self.wf.scan()
        self.assertEqual((len(self.timer_msgs()),
                          self.store.get_timer_v4(t2["id"])["state"]),
                         (2, "fired"))  # 不重发


class TestReconcile(_Base):
    def test_firing_missing_record_requeues_then_refires(self):  # Req: F362
        task = self.make_task()
        self.put_timer("tm-4a4a", task, state="firing")  # 防御分支：记录缺
        self.assertEqual(self.store.get_timer_v4("tm-4a4a")["version"], 1)
        out = self.wf.catch_up()
        self.assertEqual(out["requeued"], ["tm-4a4a"])
        self.assertEqual(self.timer_msgs(), [])  # requeue 零消息
        rec = self.op("timer_requeue", "timer-requeue-tm-4a4a-v1")
        self.assertEqual(json.loads(rec.payload),
                         {"expected_version": None,
                          "payload": {"timer_id": "tm-4a4a"}})
        self.assertEqual(self.store.get_timer_v4("tm-4a4a")["state"],
                         "pending")
        self.assertEqual(self.wf.catch_up()["fired"], ["tm-4a4a"])  # 重走
        self.assertEqual(len(self.timer_msgs()), 1)

    def test_requeue_op_id_tracks_version(self):  # Req: F362
        task = self.make_task()
        self.put_timer("tm-4a4a", task, state="firing")  # store v1
        self.wf.catch_up()  # requeue -v1 → pending v2
        self.put_timer("tm-4a4a", task, state="firing")  # 再挂＝store v3
        self.wf.catch_up()  # requeue -v3（version 进 op id 防旧记录卡死）
        for v in ("v1", "v3"):
            self.assertIsNotNone(self.op("timer_requeue",
                                         f"timer-requeue-tm-4a4a-{v}"))
        self.assertEqual(self.store.get_timer_v4("tm-4a4a")["state"],
                         "pending")

    def test_model_invalid_firing_row_skipped_zero_write(self):  # Req: F362
        self.put_timer("tmZ1", "ag-9", state="firing")  # 异形 id（模型外）
        out = self.wf.catch_up()  # 防御：零写跳过不炸 scan
        self.assertEqual((out["fired"], out["requeued"], out["skipped"]),
                         ([], [], ["tmZ1"]))
        self.assertEqual(self.store.get_timer_v4("tmZ1")["state"],
                         "firing")  # 零写零账

    def test_firing_with_record_retries_wake_never_skips(self):  # Req: F362
        task = self.make_task()
        t = self.make(task)
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        self.wf.fire_one(t["id"])  # firing＋timer_fire 在案
        for _ in range(3):
            self.wf.catch_up()  # 持续 wake 失败：不 finish 不 requeue
            self.assertEqual(self.store.get_timer_v4(t["id"])["state"],
                             "firing")
        self.assertIsNone(self.op("timer_requeue",
                                  f"timer-requeue-{t['id']}-v2"))
        self.sessions.alive_map["s-dead"] = True
        self.wf.catch_up()  # wake 恢复后必经 finish（禁跳过 wake 直接 fired）
        self.assertEqual(self.store.get_timer_v4(t["id"])["state"], "fired")


class TestScanCatchUp(_Base):
    def test_batch_cap_no_starvation(self):  # Req: F362
        task = self.make_task()
        for i in range(40):  # 40 条 due pending > 单批 32
            self.put_timer(f"tm-{i:02d}", task, due_at_ms=NOW - 1000 - i)
        out = self.wf.catch_up()
        self.assertEqual((len(out["fired"]), len(self.timer_msgs())),
                         (40, 40))  # 后行不饿死
        self.assertEqual(self.store.get_timer_v4("tm-39")["state"], "fired")

    def test_gate_out_no_block_and_no_progress_stop(self):  # Req: F362
        todo = self.put_task("ag-todo", state="todo", assignee=None)
        ok = self.make_task()
        self.put_timer("tm-a", todo, due_at_ms=NOW - 5000)  # 门控行在前
        self.put_timer("tm-b", ok, due_at_ms=NOW - 1000)
        out = self.wf.scan()
        self.assertEqual((out["fired"], out["skipped"]),
                         (["tm-b"], ["tm-a"]))  # 后行照常 fire
        self.assertEqual(self.store.get_timer_v4("tm-a")["state"],
                         "pending")
        self.assertEqual(self.store.get_timer_v4("tm-b")["state"], "fired")
        todo2 = self.put_task("ag-todo2", state="todo", assignee=None)
        self.put_timer("tm-c", todo2, due_at_ms=NOW - 1000)
        out2 = self.wf.catch_up()  # 仅门控行：无进展即停
        self.assertEqual((out2["rounds"], out2["progress"]), (1, 0))

    def test_scan_three_phases_one_pass(self):  # Req: F362
        ok = self.make_task()
        merged = self.put_task("ag-merged", state="merged")
        live = self.make_task()
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        t_live = self.make(live)
        self.wf.fire_one(t_live["id"])  # firing＋记录在案（wake 未决）
        self.sessions.alive_map["s-dead"] = True  # 复活后一轮三相全处理
        self.put_timer("tm-dead", merged, due_at_ms=NOW + 86_400_000)
        self.put_timer("tm-d00f", ok, due_at_ms=NOW - 1000)
        out = self.wf.scan()  # 一轮三相：恢复→auto-cancel→fire
        self.assertEqual(sorted(out["fired"]),
                         sorted([t_live["id"], "tm-d00f"]))
        self.assertEqual((out["auto_cancelled"], out["wake_pending"],
                          out["skipped"]), (["tm-dead"], [], []))
        self.assertEqual(self.store.get_timer_v4("tm-dead")["state"],
                         "cancelled")  # 未来 due 也 auto-cancel
        self.assertEqual(self.store.get_timer_v4(t_live["id"])["state"],
                         "fired")  # 恢复必经 finish
        self.assertEqual(len(self.sessions.injected), 2)  # 恢复 wake＋新 fire

    def test_catch_up_round_cap_8(self):  # Req: F362
        calls = {"n": 0}

        def scan(now=None, skip=None):
            calls["n"] += 1
            return {"fired": [f"tm-x{calls['n']}"], "auto_cancelled": [],
                    "requeued": [], "wake_pending": [], "skipped": [],
                    "progress": 1}

        self.wf.scan = scan
        self.assertEqual(self.wf.catch_up()["rounds"], 8)  # 防御上限
        self.assertEqual(calls["n"], 8)

    def test_catch_up_skip_set_spans_rounds(self):  # Req: F362
        todo = self.put_task("ag-todo", state="todo", assignee=None)
        ok = self.make_task()
        stuck = self.make_task()
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        t_stuck = self.make(stuck)
        self.wf.fire_one(t_stuck["id"])  # firing＋记录在案（wake 未决）
        self.put_timer("tm-a", todo, due_at_ms=NOW - 2000)  # 门控行
        self.put_timer("tm-b", ok, target_role="dispatcher",
                       due_at_ms=NOW - 1000)  # 第 1 轮有进展（ROOT 无绑定）
        reads = {"n": 0}
        orig = self.store.get_task_v4

        def counting(task_id):
            if task_id == todo:
                reads["n"] += 1
            return orig(task_id)

        self.store.get_task_v4 = counting
        try:
            out = self.wf.catch_up()
        finally:
            self.store.get_task_v4 = orig
        self.assertEqual((out["fired"], out["wake_pending"], out["skipped"]),
                         (["tm-b"], [t_stuck["id"]], ["tm-a"]))  # 分类不混
        self.assertEqual(reads["n"], 2)  # 跨轮 skip：第 2 轮零重试（第 1 轮
        # auto-cancel 预检＋fire 预检各一读）


class TestAutoCancel(_Base):
    def test_terminal_task_auto_cancel_idempotent(self):  # Req: F362
        for state, tid in (("merged", "tm-aaa1"), ("closed", "tm-bbb2"),
                           ("cancelled", "tm-ccc3")):
            task = self.put_task(f"ag-{state}", state=state)
            self.put_timer(tid, task, due_at_ms=NOW + 86_400_000)
        self.put_timer("tm-90de", "ag-missing", due_at_ms=NOW + 86_400_000)
        out = self.wf.catch_up()
        self.assertEqual(sorted(out["auto_cancelled"]),
                         ["tm-90de", "tm-aaa1", "tm-bbb2",
                          "tm-ccc3"])  # task 缺席视 terminal
        timer = self.store.get_timer_v4("tm-aaa1")
        self.assertEqual((timer["state"], timer["cancelled_at_ms"]),
                         ("cancelled", self.now))
        self.assertEqual(
            json.loads(self.op("timer_cancel",
                               "timer-cancel-tm-90de").payload),
            {"expected_version": None,
             "payload": {"timer_id": "tm-90de"}})  # system timer_cancel
        versions = {r["id"]: r["version"]
                    for r in self.store.timers_v4_all()}
        self.wf.catch_up()  # 幂等：不再写
        self.assertEqual({r["id"]: r["version"]
                          for r in self.store.timers_v4_all()}, versions)

    def test_blocked_and_nonterminal_not_cancelled(self):  # Req: F362
        blocked = self.put_task("ag-blocked", state="blocked")
        live = self.make_task()
        self.put_timer("tm-b", blocked, due_at_ms=NOW - 1000)
        self.put_timer("tm-111c", live, due_at_ms=NOW + 86_400_000)
        out = self.wf.catch_up()
        self.assertEqual((out["auto_cancelled"], out["skipped"]),
                         ([], ["tm-b"]))  # blocked 不取消（gate-out）
        self.assertEqual((self.store.get_timer_v4("tm-b")["state"],
                          self.store.get_timer_v4("tm-111c")["state"]),
                         ("pending", "pending"))  # 非终态不动

    def test_auto_cancel_user_cancel_races(self):  # Req: F362
        live1 = self.make_task()
        t1 = self.make(live1)
        self.put_task(live1, state="merged")  # 先置终态再验竞态
        self.timer.cancel(ROOT, "root", t1["id"], 1, "uc1")  # 用户先提交
        out = self.wf.auto_cancel_one(t1["id"])
        self.assertEqual(out, {"timer_id": t1["id"], "skipped": True,
                               "reason": "state"})  # 已 cancelled 零写
        live2 = self.make_task()
        t2 = self.make(live2)
        self.bind(WORK, "s-dead")
        self.sessions.alive_map["s-dead"] = False
        self.wf.fire_one(t2["id"])  # fire 先提交→firing
        self.put_task(live2, state="merged")
        out2 = self.wf.auto_cancel_one(t2["id"])
        self.assertEqual((out2["reason"],
                          self.store.get_timer_v4(t2["id"])["state"],
                          len(self.timer_msgs())),
                         ("state", "firing", 1))  # 见 firing 不动

    def test_auto_cancel_uow_drift_rollback(self):  # Req: F362
        live = self.make_task()
        t = self.make(live)
        self.put_task(live, state="merged")
        self._drift_after_precheck(  # mutate 读漂回活 task
            "get_task_v4", lambda r: dict(r, state="dispatched"))
        out = self.wf.auto_cancel_one(t["id"])
        self.assertEqual(out["reason"], "drift")  # 回滚零账
        self.assertIsNone(self.op("timer_cancel", f"timer-cancel-{t['id']}"))
        self.assertEqual(self.store.get_timer_v4(t["id"])["state"],
                         "pending")


class TestOverdueWait(_Base):
    def test_overdue_rows_projection(self):  # Req: F362
        task = self.make_task()
        todo = self.put_task("ag-todo", state="todo", assignee=None)
        self.put_timer("tm-f001e", task, due_at_ms=NOW + 1000)
        self.put_timer("tm-0f1ed", task, state="fired",
                       fired_at_ms=NOW - 100)
        self.put_timer("tm-ca7e", todo, due_at_ms=NOW - 5000)  # 最僵在前
        self.put_timer("tm-5ab1", todo, state="firing",
                       due_at_ms=NOW - 2000)  # 无记录→requeue→gate-out 驻留
        self.put_timer("tm-1d2c", task, due_at_ms=NOW - 1000)
        rows = self.wf.overdue_rows()
        self.assertEqual([r["id"] for r in rows],
                         ["tm-ca7e", "tm-5ab1", "tm-1d2c"])  # due 升序
        self.assertEqual((rows[0]["overdue_ms"], rows[-1]["overdue_ms"]),
                         (5000, 1000))
        self.wf.catch_up()  # skip 集（gate-out/requeue 未决）不影响投影
        self.assertEqual([r["id"] for r in self.wf.overdue_rows()],
                         ["tm-ca7e", "tm-5ab1"])  # 未决行仍 overdue

    def test_next_wait_seconds(self):  # Req: F362
        task = self.make_task()
        self.assertEqual(self.wf.next_wait_seconds(30), 30)  # 无 pending
        t1 = self.make(task, due_at_ms=NOW - 1000)  # overdue 在册
        self.assertEqual(self.wf.next_wait_seconds(30), 30)  # 恒 default
        cases = ((NOW + 1500, 2), (NOW + 400, 1), (NOW + 600_000, 30))
        for i, (due, expect) in enumerate(cases):
            self.timer.cancel(ROOT, "root", t1["id"], 1, f"nw{i}")
            t1 = self.make(task, due_at_ms=due)
            self.assertEqual(self.wf.next_wait_seconds(30), expect,
                             cases[i])  # ceil/max/min 逐档
        self.assertEqual(  # 全 overdue→default
            self.wf.next_wait_seconds(30, now=NOW + 3_600_000), 30)
        self._code(lambda: self.wf.next_wait_seconds(0), "invalid_argument")
        self._code(lambda: self.wf.next_wait_seconds("x"),
                   "invalid_argument")


if __name__ == "__main__":
    unittest.main()
