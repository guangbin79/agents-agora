"""Req: F361 — P2C-1 Timer 模型/v4_timer 存储族/TimerService 测试（TDD 先红后绿）。

模型：词汇表钉死/frozen/标量严格（bool 拒）/迁移矩阵（pending→firing/cancelled、
firing→pending/fired，fired/cancelled 无出边，fired/cancelled 落时点）。
store：objects/v4-timers 独立全版本族（与 v3 objects/timers 零碰撞）——store
派号、latest 投影、overlay 读己之写、CAS 跳号、深拷贝、契约写前拒且重开不
corruption、JSON 往返。
service：create 参数闸（互斥/±30d/after 上限/bool/type/body/target）零
operation、terminal task 拒零 operation、同 op 重放跨时钟推进同 id/due、
异载荷 idempotency_conflict、16 cap 在 UoW 内且 16 满重放成功、并发不击穿、
get/list 三级 scope（foreign null/空、dispatcher 闭包、worker 直接 own）、
state/overdue/task_id 过滤、(due,id) 排序、二元 keyset 分页不饥饿、cancel
三分支权限（creator 改派后仍可）、cancelled 幂等不增版、firing/fired
conflict 零 operation、version_conflict 零账、终态 task 的 pending timer
可手工 cancel；Task1 服务只写 pending→cancelled（树内无 firing 边产物）。
"""
import dataclasses
import json
import unittest
from concurrent.futures import ThreadPoolExecutor

import agorad.application.timer as at
from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.application.timer import TimerService, data_to_timer, timer_to_data
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model.task import TaskCreateSpec
from agorad.model.timer import Timer, TimerState, transition_timer
from tests import v3_harness as harness

NOW = 1_700_000_000_000
DAY = 86_400_000
SPAN = 30 * DAY
FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")
EDGES = {  # Req: F361 迁移矩阵（fired/cancelled 终态无出边）
    "pending": {"firing", "cancelled"},
    "firing": {"pending", "fired"},
    "fired": set(), "cancelled": set(),
}
STATES = ("pending", "firing", "fired", "cancelled")


def spec(goal="g", execution=None):
    return TaskCreateSpec(goal=goal, execution=execution or {})


def _tm(**kw):
    fields = dict(id="tm-" + "a" * 12, task_id="ag-1", target_role="worker",
                  due_at_ms=100, state=TimerState.PENDING, version=3,
                  create_operation_id="op-1",
                  created_by_principal_id="pr-1", body="hi",
                  created_at_ms=1, updated_at_ms=2, fired_at_ms=None,
                  cancelled_at_ms=None)
    fields.update(kw)
    return Timer(**fields)


def _timer_dict(tid="tm-x", state="pending", **kw):
    d = {"id": tid, "task_id": "ag-9", "target_role": "dispatcher",
         "due_at_ms": 5, "state": state, "version": 0,
         "create_operation_id": "op-z", "created_by_principal_id": "pr-z",
         "body": "b", "created_at_ms": 1, "updated_at_ms": 2,
         "fired_at_ms": None, "cancelled_at_ms": None}
    d.update(kw)
    return d


def _v4_paths(state_path):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths if p.startswith("objects/v4-timers/"))


class TestTimerModel(unittest.TestCase):
    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def test_vocabulary_frozen_fields(self):  # Req: F361
        self.assertTrue(Timer.__dataclass_params__.frozen)
        self.assertEqual({s.name: s.value for s in TimerState},
                         {"PENDING": "pending", "FIRING": "firing",
                          "FIRED": "fired", "CANCELLED": "cancelled"})
        self.assertEqual(
            [f.name for f in dataclasses.fields(Timer)],
            ["id", "task_id", "target_role", "due_at_ms", "state", "version",
             "create_operation_id", "created_by_principal_id", "body",
             "created_at_ms", "updated_at_ms", "fired_at_ms",
             "cancelled_at_ms"])
        with self.assertRaises(AttributeError):
            _tm().body = "x"  # frozen 不可变

    def test_scalar_invariants(self):  # Req: F361 — bool/错型/形状全拒
        bads = [("id", "x-1"), ("id", "tm:1"), ("id", ""), ("id", "tm-GHI"),
                ("task_id", ""), ("task_id", 5),
                ("target_role", "master"), ("target_role", 5),
                ("state", "pending"), ("state", 5),
                ("due_at_ms", True), ("due_at_ms", 1.5), ("due_at_ms", "x"),
                ("version", True), ("version", -1), ("version", 1.0),
                ("create_operation_id", ""),
                ("created_by_principal_id", ""),
                ("body", ""), ("body", "x" * 2001), ("body", "a\nb"),
                ("body", 5),
                ("created_at_ms", True), ("created_at_ms", 1.5),
                ("updated_at_ms", False), ("updated_at_ms", "x"),
                ("fired_at_ms", True), ("fired_at_ms", 1.5),
                ("cancelled_at_ms", True), ("cancelled_at_ms", "x")]
        for field, bad in bads:
            with self.subTest(field=field, bad=bad):
                self._code(lambda f=field, b=bad: _tm(**{f: b}),
                           "invalid_argument")
        self.assertEqual(_tm(version=0).version, 0)  # 0＝待 store 分配

    def test_transition_matrix_and_strictness(self):  # Req: F361
        for src, dsts in EDGES.items():
            for dst in dsts:
                out = transition_timer(_tm(state=TimerState(src)),
                                       TimerState(dst), 999)
                self.assertEqual((out.state.value, out.version,
                                  out.updated_at_ms), (dst, 4, 999))
        out = transition_timer(_tm(state=TimerState.FIRING),
                               TimerState.FIRED, 999)
        self.assertEqual(out.fired_at_ms, 999)  # fired 迁移落时点
        out = transition_timer(_tm(), TimerState.CANCELLED, 999)
        self.assertEqual(out.cancelled_at_ms, 999)
        back = transition_timer(_tm(state=TimerState.FIRING),
                                TimerState.PENDING, 999)  # firing→pending
        self.assertEqual((back.fired_at_ms, back.cancelled_at_ms),
                         (None, None))
        for src in STATES:  # 合法边之外全拒（终态无出边）
            for dst in set(STATES) - EDGES[src]:
                with self.subTest(src=src, dst=dst):
                    self._code(lambda s=src, d=dst: transition_timer(
                        _tm(state=TimerState(s)), TimerState(d), 999),
                        "state_conflict")
        for to, now in ((TimerState.FIRING, True), (TimerState.FIRING, 1.0),
                        ("firing", 999), (TimerState.FIRING, "x")):
            self._code(lambda t=to, n=now: transition_timer(_tm(), t, n),
                       "invalid_argument")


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
        self.tsvc = TaskService(self.store, self.ops, clock=lambda: self.now)
        self.timer = TimerService(self.store, self.ops, tasks=self.tsvc,
                                  clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-w1", "worker"), ("pr-w2", "worker"),
                              ("pr-d1", "dispatcher"), ("pr-d2", "dispatcher")):
                self.store.put_principal(pid, role)
        self.tid = self.task("pr-root", "root", "tk-root")
        self.dtid = self.task("pr-d1", "dispatcher", "tk-d1")

    def reopen(self) -> GitStore:
        return GitStore(self.home.state, injector=self.injector)

    def task(self, actor, role, op, execution=None):
        return self.tsvc.create(actor, role, spec(execution=execution),
                                op).id

    def make(self, actor="pr-root", role="root", op="tm-op", task=None,
             target="worker", after_ms=1000, due_at_ms=None, body="remind"):
        return self.timer.create(actor, role, task or self.tid, target,
                                 after_ms=after_ms, due_at_ms=due_at_ms,
                                 body=body, operation_id=op)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")

    def _put_task(self, tid, state="merged"):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": "pr-root", "version": 0,
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        with self.store.uow():
            self.store.put_task_v4(d)

    def _put_timer(self, state="firing", tid="tm-x", **kw):
        d = _timer_dict(tid=tid, state=state, task_id=self.tid)
        d.update(kw)
        with self.store.uow():
            return self.store.put_timer_v4(d)

    def pending_count(self, task_id=None):
        return sum(1 for r in self.store.timers_v4_all()
                   if r["state"] == "pending"
                   and (task_id is None or r["task_id"] == task_id))


class TestTimerStore(_Base):
    def test_put_allocates_versions_input_untouched(self):  # Req: F361
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_timer_v4(_timer_dict())
        d = _timer_dict()
        with self.store.uow():
            out = self.store.put_timer_v4(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        self.assertEqual(self.store.get_timer_v4("tm-x")["version"], 1)
        with self.store.uow():
            out = self.store.put_timer_v4(
                _timer_dict(state="cancelled", cancelled_at_ms=9))
        self.assertEqual(out["version"], 2)  # 同 id 递增
        self.assertEqual(self.store.get_timer_v4("tm-x")["state"],
                         "cancelled")  # get 取最新版本
        self.assertIsNone(self.store.get_timer_v4("tm-nope"))

    def test_object_path_kind_and_no_v3_collision(self):  # Req: F361
        self._put_timer(tid="tm-p1")
        self._put_timer(tid="tm-p1", state="cancelled", cancelled_at_ms=NOW)
        paths = _v4_paths(self.home.state)
        self.assertEqual(len(paths), 2)  # 全版本驻留：每版本一对象
        for p in paths:
            self.assertRegex(
                p, r"^objects/v4-timers/[0-9a-f]{2}/[0-9a-f]{2}/tm-p1/"
                   r"[0-9]{20}\.json$")
        all_paths = harness.GitJournalObserver(self.home.state).paths()
        self.assertFalse([p for p in all_paths
                          if p.startswith("objects/timers/")])  # 不撞 v3 族
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["data"]["id"],
                          blob["data"]["version"]),
                         ("v4_timer", "tm-p1", "tm-p1", 1))

    def test_all_latest_projection_sorted(self):  # Req: F361
        self._put_timer(tid="tm-b", state="firing")
        self._put_timer(tid="tm-a")
        self._put_timer(tid="tm-a", state="cancelled", cancelled_at_ms=NOW)
        rows = self.store.timers_v4_all()
        self.assertEqual([r["id"] for r in rows], ["tm-a", "tm-b"])  # id 排序
        self.assertEqual([r["state"] for r in rows],
                         ["cancelled", "firing"])  # 每 id 只最新
        self.assertEqual(len(_v4_paths(self.home.state)), 3)  # 全版本在树

    def test_overlay_read_your_writes(self):  # Req: F361
        with self.store.uow():
            self.store.put_timer_v4(_timer_dict())
            self.assertIsNotNone(self.store.get_timer_v4("tm-x"))  # 自见
            self.assertEqual([r["id"] for r in
                              self.store.timers_v4_all()], ["tm-x"])
            self.assertIsNone(
                self.reopen().get_timer_v4("tm-x"))  # 外部不见
        self.assertIsNotNone(self.store.get_timer_v4("tm-x"))

    def test_close_reopen_restores_latest(self):  # Req: F361
        fresh = self.reopen()  # 空状态
        self.assertEqual((fresh.timers_v4_all(),
                          fresh.get_timer_v4("tm-x")), ([], None))
        self._put_timer()
        self._put_timer(state="cancelled", cancelled_at_ms=NOW)
        fresh = self.reopen()
        self.assertEqual(fresh.get_timer_v4("tm-x")["state"], "cancelled")
        self.assertEqual([r["state"] for r in fresh.timers_v4_all()],
                         ["cancelled"])

    def test_cas_abort_skips_version(self):  # Req: F361
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            self._put_timer()
        fresh = self.reopen()  # 弃单不可见不入树
        self.assertIsNone(fresh.get_timer_v4("tm-x"))
        self.assertEqual(_v4_paths(self.home.state), [])
        self.injector.disarm("update-ref")
        out = self._put_timer()
        self.assertEqual(out["version"], 2)  # 同实例高水位只升不降＝跳号
        fresh = self.reopen()
        self.assertEqual(fresh.get_timer_v4("tm-x")["version"], 2)

    def test_deep_copy_isolation(self):  # Req: F361
        self._put_timer()
        cur = self.store.get_timer_v4("tm-x")
        cur["body"] = "hacked"
        self.assertEqual(self.store.get_timer_v4("tm-x")["body"], "b")
        rows = self.store.timers_v4_all()
        rows[0]["body"] = "hacked"
        self.assertEqual(self.store.timers_v4_all()[0]["body"], "b")

    def test_rejects_poison_writes_without_corruption(self):  # Req: F361
        bads = [("unknown_key", _timer_dict(extra=1)),
                ("bad_state", _timer_dict(state="zapped")),
                ("bad_target", _timer_dict(target_role="boss")),
                ("due_bool", _timer_dict(due_at_ms=True)),
                ("due_float", _timer_dict(due_at_ms=1.0)),
                ("created_bool", _timer_dict(created_at_ms=True)),
                ("updated_str", _timer_dict(updated_at_ms="x")),
                ("fired_bool", _timer_dict(fired_at_ms=True)),
                ("cancelled_float", _timer_dict(cancelled_at_ms=1.2)),
                ("body_empty", _timer_dict(body="")),
                ("body_long", _timer_dict(body="x" * 2001)),
                ("body_newline", _timer_dict(body="a\nb")),
                ("id_colon", _timer_dict(tid="tm:1")),
                ("id_empty", _timer_dict(tid="")),
                ("id_traversal", _timer_dict(tid="../etc")),
                ("task_empty", _timer_dict(task_id="")),
                ("op_empty", _timer_dict(create_operation_id="")),
                ("creator_empty", _timer_dict(created_by_principal_id="")),
                ("version_nonzero", _timer_dict(version=1)),
                ("version_bool", _timer_dict(version=True)),
                ("not_dict", ["tm-x"]), ("not_dict_none", None)]
        for key in _timer_dict():  # 缺字段：逐键缺席全拒
            bads.append((f"missing_{key}",
                         {k: v for k, v in _timer_dict().items() if k != key}))
        for name, bad in bads:
            with self.subTest(name=name):
                with self.assertRaises(StorageError), self.store.uow():
                    self.store.put_timer_v4(bad)
                fresh = self.reopen()  # 拒写不落账、重放不 corruption
                self.assertIsNone(fresh.get_timer_v4("tm-x"))
                self.assertEqual(fresh.timers_v4_all(), [])
                self.assertEqual(_v4_paths(self.home.state), [])

    def test_model_roundtrip_through_store(self):  # Req: F361 — 全字段往返
        t = transition_timer(_tm(), TimerState.CANCELLED, 500)
        d = timer_to_data(t)
        self.assertEqual(d["version"], 0)  # 提交恒 0＝待分配
        with self.store.uow():
            out = self.store.put_timer_v4(d)
        self.assertEqual(out["version"], 1)
        fresh = self.reopen().get_timer_v4(t.id)
        self.assertEqual(data_to_timer(fresh),
                         dataclasses.replace(t, version=1))
        self.assertEqual((fresh["state"], fresh["cancelled_at_ms"],
                          fresh["due_at_ms"], fresh["fired_at_ms"]),
                         ("cancelled", 500, 100, None))


class TestTimerCreate(_Base):
    def test_happy_fields_and_canonical_payload(self):  # Req: F361
        t = self.make(op="h1", after_ms=1000, target="dispatcher")
        self.assertRegex(t["id"], r"^tm-[0-9a-f]{12}$")
        self.assertEqual(
            (t["task_id"], t["target_role"], t["state"], t["due_at_ms"],
             t["version"], t["create_operation_id"],
             t["created_by_principal_id"], t["body"], t["created_at_ms"],
             t["updated_at_ms"], t["fired_at_ms"], t["cancelled_at_ms"]),
            (self.tid, "dispatcher", "pending", NOW + 1000, 1, "h1",
             "pr-root", "remind", NOW, NOW, None, None))
        rec = self.store.get_operation("pr-root", "timer_create", "h1")
        self.assertEqual(json.loads(rec.payload),
                         {"expected_version": None,
                          "payload": {"task_id": self.tid,
                                      "target": "dispatcher",
                                      "after_ms": 1000, "due_at_ms": None,
                                      "body": "remind"}})  # None 也入、
        # 不含 actor/operation_id
        self.assertEqual(rec.result["id"], t["id"])

    def test_param_gate_zero_operation(self):  # Req: F361
        bads = [("both", dict(after_ms=100, due_at_ms=NOW)),
                ("neither", dict(after_ms=None)),
                ("after_zero", dict(after_ms=0)),
                ("after_neg", dict(after_ms=-5)),
                ("after_bool", dict(after_ms=True)),
                ("after_float", dict(after_ms=1.5)),
                ("after_over", dict(after_ms=SPAN + 1)),
                ("due_bool", dict(after_ms=None, due_at_ms=True)),
                ("due_str", dict(after_ms=None, due_at_ms="x")),
                ("body_empty", dict(body="")),
                ("body_long", dict(body="x" * 2001)),
                ("body_newline", dict(body="a\nb")),
                ("body_type", dict(body=5)),
                ("target_bad", dict(target="master")),
                ("target_none", dict(target=None))]
        for name, kw in bads:
            with self.subTest(name=name):
                self._code(lambda k=kw: self.make(op="bad", **k),
                           "invalid_argument")
                self._no_op("pr-root", "timer_create", "bad")
        self._code(lambda: self.make(op="a:b"),
                   "invalid_argument")  # operation_id 含 ':'
        self.assertEqual(self.store.timers_v4_all(), [])  # 零 timer
        self.assertEqual(self.store.timers_v4_all(), [])
        self._code(lambda: self.timer.create("pr-root", "root", "ag-nope",
                                             "worker", after_ms=100,
                                             body="b", operation_id="nt"),
                   "not_found")  # task 缺席
        self._no_op("pr-root", "timer_create", "nt")

    def test_due_window_in_mutate_and_boundary(self):  # Req: F361
        for name, due in (("future_over", NOW + SPAN + 2000),
                          ("past_over", NOW - SPAN - 2000)):
            with self.subTest(name=name):  # ±30d 窗口在 mutate（零 operation）
                self._code(lambda d=due: self.make(op="far", after_ms=None,
                                                   due_at_ms=d),
                           "invalid_argument")
                self._no_op("pr-root", "timer_create", "far")
        for name, due in (("future_edge", NOW + SPAN),
                          ("past_edge", NOW - SPAN)):
            with self.subTest(name=name):  # 边界恰 30 天合法
                t = self.make(op=f"ok-{name}", after_ms=None, due_at_ms=due)
                self.assertEqual(t["due_at_ms"], due)
        t = self.make(op="ok-after", after_ms=SPAN)  # after 上限恰 30 天
        self.assertEqual(t["due_at_ms"], NOW + SPAN)

    def test_due_past_legal_and_overdue(self):  # Req: F361
        t = self.make(op="past", after_ms=None, due_at_ms=NOW - DAY)
        self.assertEqual((t["state"], t["due_at_ms"]), ("pending", NOW - DAY))
        self.assertEqual([r["id"] for r in self.timer.list(
            "pr-root", "root", overdue=True)["items"]],
            [t["id"]])  # 建即 overdue

    def test_terminal_task_rejected_zero_operation(self):  # Req: F361
        for state in ("merged", "closed", "cancelled"):
            tid = f"tk-{state}"
            self._put_task(tid, state=state)
            with self.subTest(state=state):
                self._code(lambda t=tid: self.make(task=t, op="tt"),
                           "state_conflict")
                self._no_op("pr-root", "timer_create", "tt")
        self.assertEqual(self.store.timers_v4_all(), [])

    def test_permission_branches(self):  # Req: F361
        self._code(lambda: self.make(actor="pr-w1", role="worker", op="p1"),
                   "unauthorized")  # worker 无关
        self._no_op("pr-w1", "timer_create", "p1")
        self._code(lambda: self.make(actor="pr-d2", role="dispatcher", op="p2"),
                   "unauthorized")  # dispatcher 非 owner
        self._no_op("pr-d2", "timer_create", "p2")
        t = self.make(actor="pr-d1", role="dispatcher",
                      task=self.dtid, op="p3")  # owner dispatcher OK
        self.assertEqual(t["created_by_principal_id"], "pr-d1")
        rid = self.task("pr-root", "root", "tk-r")
        self.tsvc.assign_for_dispatch(rid, "pr-w1", 1)
        t2 = self.make(actor="pr-w1", role="worker", task=rid,
                       op="p4")  # worker assignee OK
        self.assertEqual(t2["created_by_principal_id"], "pr-w1")
        n = self.task("pr-w1", "worker", "tk-n",
                      execution={"parent_task_id": self.dtid})
        t3 = self.make(actor="pr-w1", role="worker", task=n,
                       op="p5")  # worker 直接 own OK
        self.assertEqual(t3["task_id"], n)

    def test_id_collision_fail_closed(self):  # Req: F361
        self._put_timer(tid="tm-" + "a" * 12)  # 撞 token_hex 目标
        orig = at.secrets.token_hex
        at.secrets.token_hex = lambda n: "a" * (2 * n)
        try:
            self._code(lambda: self.make(op="clash"), "conflict")
        finally:
            at.secrets.token_hex = orig
        self._no_op("pr-root", "timer_create", "clash")

    def test_replay_across_clock_and_payload_conflict(self):  # Req: F361
        t1 = self.make(op="rp")
        self.now += 40 * DAY  # 时钟推进跨窗：重放不重算 due、不失效
        t2 = self.make(op="rp")
        self.assertEqual(t2, t1)  # 同 id/due/全字段
        self.assertEqual(len(self.store.timers_v4_all()), 1)  # 不进 mutate
        out = self.ops.replay("timer_create", "pr-root", "rp",
                              {"task_id": self.tid, "target": "worker",
                               "after_ms": 1000, "due_at_ms": None,
                               "body": "remind"}, None)
        self.assertTrue(out.replayed)
        self.assertEqual(out.result["due_at_ms"], NOW + 1000)
        self._code(lambda: self.make(op="rp", body="other"),
                   "idempotency_conflict")  # 异载荷
        self.assertEqual(len(self.store.timers_v4_all()), 1)


class TestTimerCap(_Base):
    def test_cap16_replay_and_rebuild(self):  # Req: F361
        made = [self.make(op=f"c{i}") for i in range(16)]
        self.assertEqual(self.pending_count(self.tid), 16)  # cap 在 UoW 内
        again = self.make(op="c15")  # 16 满重放仍返原 timer
        self.assertEqual(again, made[15])
        self.assertEqual(self.pending_count(self.tid), 16)
        self._code(lambda: self.make(op="c16"), "state_conflict")  # 第 17 拒
        self._no_op("pr-root", "timer_create", "c16")
        self.timer.cancel("pr-root", "root", made[0]["id"], 1, "cx")
        self.make(op="c17")  # 腾位后可再建
        self.assertEqual(self.pending_count(self.tid), 16)

    def test_concurrent_cap_not_exceeded(self):  # Req: F361
        def one(i):
            try:
                self.make(op=f"p{i}")
                return 1
            except ApiError:
                return 0
        with ThreadPoolExecutor(max_workers=8) as ex:
            ok = sum(ex.map(one, range(24)))
        self.assertEqual(self.pending_count(self.tid), 16)  # 并发不击穿
        self.assertEqual(ok, 16)
        self.assertEqual(len(self.store.timers_v4_all()), 16)


class TestTimerGetList(_Base):
    def test_visible_task_ids_shapes(self):  # Req: F361 — task.py 只读新面
        self.assertIsNone(self.tsvc.visible_task_ids("pr-root", "root"))
        vis = self.tsvc.visible_task_ids("pr-d1", "dispatcher")
        self.assertIn(self.dtid, vis)
        self.assertNotIn(self.tid, vis)
        n = self.task("pr-w1", "worker", "tk-vn",
                      execution={"parent_task_id": self.dtid})
        self.assertIn(n, self.tsvc.visible_task_ids("pr-w1", "worker"))
        self._code(lambda: self.tsvc.visible_task_ids("pr-x", "boss"),
                   "invalid_argument")

    def test_get_scopes_foreign_null(self):  # Req: F361
        t = self.make(task=self.dtid, op="g1")
        self.assertEqual(self.timer.get("pr-root", "root", t["id"])["id"],
                         t["id"])
        self.assertEqual(
            self.timer.get("pr-d1", "dispatcher", t["id"])["id"], t["id"])
        self.assertIsNone(self.timer.get("pr-d2", "dispatcher", t["id"]))
        self.assertIsNone(self.timer.get("pr-w1", "worker", t["id"]))
        self.assertIsNone(self.timer.get("pr-root", "root", "tm-nope"))

    def test_list_scope_closure_and_worker_own(self):  # Req: F361
        ta = self.make(actor="pr-d1", role="dispatcher", task=self.dtid,
                       op="la")
        b = self.task("pr-root", "root", "tk-b",
                      execution={"parent_task_id": self.dtid})
        c = self.task("pr-root", "root", "tk-c",
                      execution={"after": [self.dtid]})
        tb = self.make(task=b, op="lb")
        tc = self.make(task=c, op="lc")
        td = self.make(task=self.tid, op="ld")
        n = self.task("pr-w1", "worker", "tk-n",
                      execution={"parent_task_id": self.dtid})
        tn = self.make(actor="pr-w1", role="worker", task=n, op="ln")
        rid = self.task("pr-root", "root", "tk-r")
        self.tsvc.assign_for_dispatch(rid, "pr-w1", 1)
        tr = self.make(actor="pr-w1", role="worker", task=rid, op="lr")
        ids = sorted(r["id"] for r in
                     self.timer.list("pr-d1", "dispatcher")["items"])
        self.assertEqual(ids,
                         sorted([ta["id"], tb["id"], tc["id"], tn["id"]]))
        self.assertEqual(  # dispatcher 闭包含 parent/after 后代与嵌套 own
            self.timer.get("pr-d1", "dispatcher", tb["id"])["id"], tb["id"])
        self.assertEqual(self.timer.get("pr-d1", "dispatcher", td["id"]), None)
        ids = sorted(r["id"] for r in self.timer.list("pr-w1", "worker")
                     ["items"])  # worker＝assignee＋直接 own
        self.assertEqual(ids, sorted([tn["id"], tr["id"]]))
        self.assertEqual(len(self.timer.list("pr-root", "root")["items"]), 6)
        self.assertEqual(self.timer.list("pr-w2", "worker")["items"], [])  # 空

    def test_filters_sort_overdue(self):  # Req: F361
        t1 = self.make(op="f1", after_ms=3000)
        t2 = self.make(op="f2", after_ms=1000)
        t3 = self.make(op="f3", after_ms=None, due_at_ms=NOW - DAY)
        t4 = self.make(op="f4", after_ms=2000)
        tf = self._put_timer(tid="tm-fire", state="firing", due_at_ms=NOW,
                             task_id=self.dtid)  # 过滤含 firing（异 task 种子）
        self.timer.cancel("pr-root", "root", t4["id"], 1, "fx")
        items = self.timer.list("pr-root", "root")["items"]  # 全历史默认
        self.assertEqual([r["due_at_ms"] for r in items],
                         [NOW - DAY, NOW, NOW + 1000, NOW + 2000,
                          NOW + 3000])  # (due,id) 升序含 firing
        self.assertEqual([r["id"] for r in self.timer.list(
            "pr-root", "root", state="pending")["items"]],
            [t3["id"], t2["id"], t1["id"]])
        self.assertEqual([r["id"] for r in self.timer.list(
            "pr-root", "root", state="cancelled")["items"]], [t4["id"]])
        self.assertEqual([r["id"] for r in self.timer.list(
            "pr-root", "root", state="firing")["items"]], ["tm-fire"])
        self.assertEqual([r["id"] for r in self.timer.list(
            "pr-root", "root", overdue=True)["items"]],
            [t3["id"], "tm-fire"])  # pending/firing 且 due<=now
        no = self.timer.list("pr-root", "root", overdue=False)["items"]
        self.assertEqual([r["state"] for r in no],
                         ["pending", "cancelled", "pending"])
        # overdue 派生不改 state；firing 且 due<=now 计 overdue
        self.assertEqual(self.timer.list(
            "pr-root", "root", task_id="ag-nope")["items"], [])
        self.assertEqual(
            sorted(r["id"] for r in self.timer.list(
                "pr-root", "root", task_id=self.tid)["items"]),
            sorted([t1["id"], t2["id"], t3["id"], t4["id"]]))
        for kw in (dict(state="zap"), dict(overdue="yes"), dict(overdue=1),
                   dict(limit=0), dict(limit=51), dict(limit=True),
                   dict(limit="3")):
            with self.subTest(kw=kw):
                self._code(lambda k=kw: self.timer.list("pr-root", "root",
                                                        **k),
                           "invalid_argument")

    def test_pagination_keyset_stable(self):  # Req: F361
        made = [self.make(op=f"pg{i}", after_ms=(i + 1) * 1000)
                for i in range(7)]
        seen, token = [], None
        for _ in range(4):
            page = self.timer.list("pr-root", "root", page_token=token,
                                   limit=3)
            seen.extend(r["id"] for r in page["items"])
            token = page["next_page_token"]
            if token is None:
                break
        self.assertEqual(sorted(seen), sorted(r["id"] for r in made))
        self.assertEqual(len(set(seen)), 7)  # 不饥饿不重复
        page = self.timer.list("pr-root", "root", limit=3)
        self.assertRegex(page["next_page_token"],
                         r"^\d+:tm-[0-9a-f]{12}:\d+$")  # 三段组串
        self.timer.cancel("pr-root", "root", made[0]["id"], 1, "pgx")
        seen, token = [], None
        while True:  # 过滤后分页（state=pending 6 条，limit 2）
            page = self.timer.list("pr-root", "root", state="pending",
                                   page_token=token, limit=2)
            seen.extend(r["id"] for r in page["items"])
            if page["next_page_token"] is None:
                break
            token = page["next_page_token"]
        self.assertEqual(len(seen), 6)
        self.assertEqual(len(set(seen)), 6)
        # 负 due（store 直播形态）token 往返：自产 token 必被自家收
        self._put_timer(tid="tm-neg", state="pending", due_at_ms=-5000)
        self.make(op="pgpos", after_ms=1000)
        page = self.timer.list("pr-root", "root", limit=1)
        self.assertEqual(page["items"][0]["id"], "tm-neg")
        self.assertEqual(page["next_page_token"],
                         f"-5000:tm-neg:{self.now}")  # 三段（含采样钟）
        page2 = self.timer.list("pr-root", "root", limit=3,
                                page_token=page["next_page_token"])
        self.assertNotIn("tm-neg", [r["id"] for r in page2["items"]])
        for bad in ("x", ":tm-1", "5:", True, 5, "²:tm-1",
                    "9" * 5000 + ":tm-1", "--5:tm-1", "1_0:tm-1",
                    "1:2:3:4", "1:tm-1:-5", "1::5", "1:tm-1:"):  # Req: F362
            # 三段化后 "1:2:3" 合法（id 无 ':' 即收）；四段/负采样/空段拒
            self._code(lambda b=bad: self.timer.list("pr-root", "root",
                                                     page_token=b),
                       "invalid_argument")  # isdigit 过而 int 拒形态亦拒

    def test_pagination_token_samples_clock(self):  # Req: F362
        """token 在手 overdue 谓词用采样钟：跨页移钟一致不漏不混。"""
        a = self.make(op="sa", after_ms=None, due_at_ms=NOW - 2000)
        b = self.make(op="sb", after_ms=None, due_at_ms=NOW - 1000)
        c = self.make(op="sc", after_ms=None, due_at_ms=NOW + 1000)
        page1 = self.timer.list("pr-root", "root", overdue=True, limit=1)
        self.assertEqual([r["id"] for r in page1["items"]], [a["id"]])
        token = page1["next_page_token"]
        self.assertEqual(token, f"{NOW - 2000}:{a['id']}:{self.now}")
        self.now += 5000  # 跨页移钟：c 新晋 overdue（due 早于游标）
        page2 = self.timer.list("pr-root", "root", overdue=True, limit=10,
                                page_token=token)
        self.assertEqual([r["id"] for r in page2["items"]],
                         [b["id"]])  # 采样钟下 c 不混入本轮
        self.assertEqual(page2["next_page_token"], None)
        page1b = self.timer.list("pr-root", "root", overdue=True, limit=1)
        token_b = page1b["next_page_token"]  # 新采样 NOW+5000
        self.now -= 6000  # 回拨：采样钟防跨页丢已过游标行
        page2b = self.timer.list("pr-root", "root", overdue=True, limit=10,
                                 page_token=token_b)
        self.assertEqual(sorted(r["id"] for r in page2b["items"]),
                         sorted([b["id"], c["id"]]))  # 采样集完整不漏
        self.assertEqual(  # 严格三段（id 段无 ':'）宽松收：keyset 后全量
            [r["id"] for r in self.timer.list("pr-root", "root",
                                              page_token="1:2:3")["items"]],
            [a["id"], b["id"], c["id"]])


class TestTimerCancel(_Base):
    def test_cancel_lifecycle_only_pending_to_cancelled(self):  # Req: F361
        t = self.make(op="c1")
        out = self.timer.cancel("pr-root", "root", t["id"], 1, "cx1")
        self.assertEqual((out["state"], out["version"],
                          out["cancelled_at_ms"], out["fired_at_ms"]),
                         ("cancelled", 2, self.now, None))
        again = self.timer.cancel("pr-root", "root", t["id"], 1, "cx2")
        self.assertEqual((again["version"], again["state"]),
                         (2, "cancelled"))  # 幂等不增版
        self._no_op("pr-root", "timer_cancel", "cx2")  # 零 operation 零写
        self.assertEqual(len(_v4_paths(self.home.state)), 2)  # 树内恰两版本
        obs = harness.GitJournalObserver(self.home.state)
        states = [json.loads(obs.blob(sha).decode())["data"]["state"]
                  for p, sha in obs.paths().items()
                  if p.startswith("objects/v4-timers/")]
        self.assertEqual(sorted(states), ["cancelled", "pending"])
        # Task1 服务只写 pending→cancelled（树内零 firing 产物）

    def test_cancel_firing_fired_conflict_zero_op(self):  # Req: F361
        self._put_timer(tid="tm-f", state="firing")
        self._code(lambda: self.timer.cancel("pr-root", "root", "tm-f", 1,
                                             "cf"), "state_conflict")
        self._no_op("pr-root", "timer_cancel", "cf")
        self._put_timer(tid="tm-x", state="fired", fired_at_ms=NOW)
        self._code(lambda: self.timer.cancel("pr-root", "root", "tm-x", 1,
                                             "cg"), "state_conflict")
        self._no_op("pr-root", "timer_cancel", "cg")
        self._code(lambda: self.timer.cancel("pr-root", "root", "tm-no", 1,
                                             "ch"), "not_found")
        self._no_op("pr-root", "timer_cancel", "ch")

    def test_cancel_version_conflict_and_new_op(self):  # Req: F361
        t = self.make(op="c1")
        self._code(lambda: self.timer.cancel("pr-root", "root", t["id"], 5,
                                             "cv"), "version_conflict")
        self._no_op("pr-root", "timer_cancel", "cv")  # 零账
        self.assertEqual(self.store.get_timer_v4(t["id"])["state"], "pending")
        out = self.timer.cancel("pr-root", "root", t["id"], 1, "cw")
        self.assertEqual(out["state"], "cancelled")
        self._code(lambda: self.ops.replay("timer_cancel", "pr-root", "cw",
                                           {"timer_id": t["id"]}, 9),
                   "idempotency_conflict")  # 同 op 异 expected_version
        t2 = self.make(op="c2")
        self._code(lambda: self.timer.cancel("pr-root", "root", t2["id"], 1,
                                             "cw"),
                   "idempotency_conflict")  # 同 op 异 timer＝异载荷

    def test_cancel_permission_branches(self):  # Req: F361
        t = self.make(task=self.dtid, op="cp1")  # created_by root
        out = self.timer.cancel("pr-d1", "dispatcher", t["id"], 1,
                                "cpx")  # task owner dispatcher 分支
        self.assertEqual(out["state"], "cancelled")
        rid = self.task("pr-root", "root", "tk-r")
        self.tsvc.assign_for_dispatch(rid, "pr-w1", 1)
        t2 = self.make(actor="pr-w1", role="worker", task=rid, op="cp2")
        self._code(lambda: self.timer.cancel("pr-w2", "worker", t2["id"], 1,
                                             "cpy"),
                   "unauthorized")  # assignee 非 creator 拒
        self._no_op("pr-w2", "timer_cancel", "cpy")
        self._code(lambda: self.timer.cancel("pr-d2", "dispatcher", t2["id"],
                                             1, "cpz"), "unauthorized")
        row = self.store.get_task_v4(rid)  # 改派：assignee 换 w2
        row["assignee_principal_id"] = "pr-w2"
        row["version"] = 0
        with self.store.uow():
            self.store.put_task_v4(row)
        out = self.timer.cancel("pr-w1", "worker", t2["id"], 1,
                                "cpw")  # creator 改派后仍可取消
        self.assertEqual(out["state"], "cancelled")
        t3 = self.make(actor="pr-w2", role="worker", task=rid, op="cp3")
        self._code(lambda: self.timer.cancel("pr-w1", "worker", t3["id"], 1,
                                             "cpv"),
                   "unauthorized")  # 其他 creator 拒

    def test_cancel_on_terminal_task(self):  # Req: F361
        t = self.make(op="ct")  # 建时 task 活
        self._put_task(self.tid, state="merged")
        out = self.timer.cancel("pr-root", "root", t["id"], 1, "ctx")
        self.assertEqual(out["state"], "cancelled")  # 终态 task 可手工 cancel

    def test_cancel_model_drift_fail_closed(self):  # Req: F361 — 评审环
        # B 册：store 播种过 store 契约但违模型 id 形的 timer，cancel 的
        # mutate 内裸 ApiError 必须壳化（禁 FrozenInstanceError 外逃）
        d = _timer_dict(tid="tmZ1", state="pending", task_id=self.tid)
        with self.store.uow():
            self.store.put_timer_v4(d)
        with self.assertRaises(ApiError) as cm:
            out = self.timer.cancel("pr-root", "root", "tmZ1", 1, "cdx")
        self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(self.store.get_timer_v4("tmZ1")["state"], "pending")
        self._no_op("pr-root", "timer_cancel", "cdx")  # 回滚零账


if __name__ == "__main__":
    unittest.main()
